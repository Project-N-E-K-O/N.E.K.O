"""Independent-ASR transport connection, restart, watchdog, warmup, and recovery helpers.

Internal helper module for ``main_logic.asr_client.runtime``.
Patchable symbols on ``runtime`` are resolved lazily through function-local
``from . import runtime as _rt`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import time
from dataclasses import replace
from main_logic.voice_turn.contracts import (
    AsrLifecycleNotification,
    AsrStatusEvent,
    AsrSubmitResult,
    AsrSubmitStatus,
    SpeechActivityEvent,
)
from .lifecycle import VoiceLifecycleEvent, VoiceLifecycleState
from .recovery import FailureSource, RecoveryDisposition, classify_failure

if TYPE_CHECKING:
    import asyncio
    from typing import Any
    from main_logic.voice_turn.audio_input import ProcessedVoiceFrame
    from .endpointing.detector_runtime import SmartTurnLease
    from .lifecycle import VoiceIngressToken, VoiceInputLifecycleController, VoiceTransportToken
    from .runtime import _AsrConnectOperation, _AsrRecoveryOperation, _AsrRuntimeIdentity


def _ensure_transport_restart_task(
    self, *, max_attempts: int | None = None,
) -> asyncio.Task[None]:
    from . import runtime as _rt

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
            _rt.logger.info("[%s] ASR connect joined operation=%s",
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
    operation = _rt._AsrConnectOperation(
        sequence=sequence,
        deadline=time.monotonic() + attempts * _rt._READY_TIMEOUT_SECONDS + backoff,
        max_attempts=attempts,
        request_identity=self._capture_runtime_identity(),
        recovery=recovery,
    )
    if recovery is not None:
        operation.deadline = min(operation.deadline, recovery.deadline)
        operation.max_attempts = min(operation.max_attempts, 2)
    task = _rt.asyncio.create_task(
        self._run_transport_connect_operation(operation),
        name="independent-asr-transport-restart",
    )
    task.add_done_callback(self._log_asr_background_task_failure)
    operation.task = task
    self._asr_transport_task = task
    operation.identity = self._capture_runtime_identity()
    operation.original_identity = operation.identity
    self._asr_connect_operation = operation
    _rt.logger.info("[%s] ASR connect started operation=%s attempts=%s epoch=%s",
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
    from . import runtime as _rt

    async def notify_waiting() -> None:
        try:
            await _rt.asyncio.wait_for(_rt.asyncio.Event().wait(), timeout=1.0)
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
    notification = _rt.asyncio.create_task(notify_waiting())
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
        done, _ = await _rt.asyncio.wait(
            {notification}, timeout=_rt._CONNECT_CLEANUP_TIMEOUT_SECONDS,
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
    from . import runtime as _rt

    task = _rt.asyncio.create_task(candidate.close())
    self._track_connect_cleanup_task(task)
    task.add_done_callback(self._log_asr_background_task_failure)
    done, _ = await _rt.asyncio.wait({task}, timeout=_rt._CONNECT_CLEANUP_TIMEOUT_SECONDS)
    if not done:
        task.cancel()
        return False
    if task.cancelled():
        return False
    return task.exception() is None


async def _connect_candidate(
    self, candidate: Any, operation: _AsrConnectOperation,
) -> None:
    from . import runtime as _rt

    pending = self._connect_cleanup_tasks_for_epoch()
    task = _rt.asyncio.create_task(candidate.connect())
    try:
        done, _ = await _rt.asyncio.wait(
            {task}, timeout=max(0.0, min(
                _rt._READY_TIMEOUT_SECONDS, operation.deadline - time.monotonic(),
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
                    cleanup = _rt.asyncio.create_task(candidate.close())
                    self._track_connect_cleanup_task(cleanup, pending=pending)
                    cleanup.add_done_callback(self._log_asr_background_task_failure)
                pending.discard(completed)

            task.add_done_callback(close_late_connection)


def _log_asr_background_task_failure(self, task: asyncio.Task[None]) -> None:
    from . import runtime as _rt

    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        _rt.logger.error(
            "[%s] independent ASR background task %s failed",
            self.display_name,
            task.get_name(),
            exc_info=(type(error), error, error.__traceback__),
        )


async def _restart_transport(self, *, max_attempts: int | None = None) -> None:
    from . import runtime as _rt

    if max_attempts is not None and max_attempts <= 0:
        raise ValueError("max_attempts must be positive")
    operation = getattr(self, "_asr_connect_operation", None)
    owner = self._asr_transport_task
    if (operation is not None and operation.task is owner
            and owner is not None and not owner.done()):
        await _rt.asyncio.shield(owner)
        return
    session = self._asr_session
    if session is not None and getattr(session, "is_ready", True):
        return
    task = self._ensure_transport_restart_task(max_attempts=max_attempts)
    await _rt.asyncio.shield(task)


async def _execute_transport_restart(self, operation: _AsrConnectOperation) -> None:
    from . import runtime as _rt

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
                _rt.logger.info("[%s] ASR connect adopted operation=%s attempt=%s epoch=%s "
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
            except _rt.asyncio.CancelledError:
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
                _rt.logger.info(
                    "[voice-recovery] transport_failed attempt=%s "
                    "session_epoch=%s reason=ASR_INDEPENDENT_FAILED",
                    attempt + 1,
                    identity.session_epoch,
                )
                last_failure_reason = _rt._provider_failure_reason(str(exc))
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
                    await _rt.asyncio.sleep(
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
    from . import runtime as _rt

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
        await _rt.asyncio.wait(tasks, timeout=max(0.0, timeout))
    finally:
        pending = {task for task in tasks if not task.done()}
        for task in pending:
            task.cancel()
        if pending:
            _, remaining = await _rt.asyncio.wait(pending, timeout=0.1)
            for task in remaining:
                # A provider may use its first cancellation to unwind a
                # close handshake. Do not await a second unbounded join.
                task.cancel()
                _rt.logger.warning(
                    "[%s] detached ASR cleanup resisted cancellation: %s",
                    self.display_name,
                    task.get_name(),
                )


async def _close_transport_only(self) -> None:
    """Enter deep sleep while preserving microphone detection."""
    from . import runtime as _rt


    epoch = self._asr_session_epoch
    provider = self._asr_provider or "unknown"
    warm_task = self._asr_warm_expiry_task
    if warm_task is not None and warm_task is not _rt.asyncio.current_task():
        warm_task.cancel()
    self._asr_warm_expiry_task = None
    asr_session, self._asr_session = self._asr_session, None
    session_close_task = None
    if asr_session is not None:
        async def close_transport() -> None:
            try:
                await asr_session.close()
            except Exception:
                _rt.logger.warning(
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
        await _rt.asyncio.shield(session_close_task)


def _schedule_transport_warm_expiry(
    self,
    epoch: int,
    *,
    expected_state: VoiceLifecycleState,
) -> None:
    from . import runtime as _rt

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
            await _rt.asyncio.sleep(ttl_ms / 1_000)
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
        except _rt.asyncio.CancelledError:
            return
        finally:
            if self._asr_warm_expiry_task is _rt.asyncio.current_task():
                self._asr_warm_expiry_task = None

    warm_task = _rt.asyncio.create_task(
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
    from . import runtime as _rt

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
                await _rt.asyncio.sleep(max(0.0, deadline - time.monotonic()))
                if is_stale():
                    return
                if warmup_timeout_s <= 0:
                    break
                # One-off provider preparation (a local model loading or
                # downloading) is not recognition time: wait it out within
                # its own budget, then count the final timeout from the
                # moment the provider became ready.
                warmup_pending, completed_at = _rt._provider_warmup_snapshot(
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
                        now + _rt._PROVIDER_WARMUP_POLL_SECONDS,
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
        except _rt.asyncio.CancelledError:
            return

    watchdog_task = _rt.asyncio.create_task(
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
    from . import runtime as _rt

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
    except _rt.asyncio.CancelledError:
        raise
    except Exception as exc:
        expected = isinstance(exc, RuntimeError) and str(exc) in {
            "ASR_ACTIVITY_HINT_BACKPRESSURE",
            "ASR_SESSION_NOT_READY: session is not ready",
        }
        _rt.logger.warning(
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
    from . import runtime as _rt

    _rt.logger.warning(
        "ASR candidate audio rejected epoch=%s turn=%s reason=%s "
        "requested_start=%s requested_end=%s sealed_turn_boundary=%s ranges=%s",
        self._asr_session_epoch, lifecycle.snapshot.turn_id,
        lifecycle.admission_failure_reason, start_sample, end_sample,
        self._asr_committed_sample_end, lifecycle.admission_range_diagnostics,
    )


async def _close_asr_session(self, asr_session: Any) -> None:
    from . import runtime as _rt

    try:
        await asr_session.close()
    except Exception:
        _rt.logger.warning(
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
    from . import runtime as _rt


    if not _rt._provider_warmup_snapshot(asr_session)[0]:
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
        reason=_rt._provider_warmup_reason(asr_session),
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
    from . import runtime as _rt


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
            while _rt._provider_warmup_snapshot(asr_session)[0]:
                await _rt.asyncio.sleep(_rt._PROVIDER_WARMUP_POLL_SECONDS)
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
        except _rt.asyncio.CancelledError:
            return
        finally:
            if self._asr_warmup_watch_task is _rt.asyncio.current_task():
                self._asr_warmup_watch_task = None

    task = _rt.asyncio.create_task(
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
    from . import runtime as _rt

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
    _rt.logger.info("[asr-recovery] recovery_id=%s session_epoch=%s failure_code=%s "
                "status=%s attempt=%s",
                operation.sequence, operation.ingress.session_epoch,
                operation.failure_code, code, self._asr_recovery_budget.attempts_used)
    try:
        async with _rt.asyncio.timeout(1.0):
            await self._callbacks.on_status(event)
    except Exception:
        _rt.logger.warning("[asr-recovery] recovery_id=%s status_delivery_failed=true", operation.sequence)


def _stop_recovery_input(self, operation: _AsrRecoveryOperation) -> None:
    from . import runtime as _rt

    operation.failed = True
    operation.connect_allowed = False
    self._asr_audio_dispatcher.abort()
    connect = getattr(self, "_asr_connect_operation", None)
    if connect is not None and connect.recovery is operation:
        if connect.task is not None and connect.task is not _rt.asyncio.current_task():
            connect.task.cancel()


async def _begin_asr_recovery(
    self, epoch: int, provider: str, code: str,
    expected_identity: _AsrRuntimeIdentity | None,
    source: FailureSource,
) -> bool:
    from . import runtime as _rt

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
        async with _rt.asyncio.timeout(max(0.0, deadline - time.monotonic())):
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
    from . import runtime as _rt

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
        operation = _rt._AsrRecoveryOperation(
            sequence=self._asr_recovery_sequence,
            identity=self._capture_runtime_identity(ingress_token=ingress),
            ingress=ingress, old_session=self._asr_session,
            deadline=deadline,
            failure_code=code, quiet=_rt.asyncio.Event(), input_ready=_rt.asyncio.Event(),
        )
        self._asr_recovery_budget.begin(deadline - self._asr_recovery_budget.total_seconds)
        self._asr_recovery = operation
        _rt.logger.info("[asr-recovery] recovery_id=%s failure_code=%s failure_stage=%s "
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
            if task is not None and task is not _rt.asyncio.current_task():
                task.cancel()
        if getattr(self._asr_detector, "recovery_boundary_ready", False):
            operation.quiet.set()
        operation.task = _rt.asyncio.create_task(
            self._run_asr_recovery(operation), name="independent-asr-fault-recovery",
        )
        operation.task.add_done_callback(self._log_asr_background_task_failure)
        return True


async def _observe_recovery_input(
    self, operation: _AsrRecoveryOperation, frame: ProcessedVoiceFrame,
    ingress: VoiceIngressToken,
) -> AsrSubmitResult:
    from . import runtime as _rt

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
        async with _rt.asyncio.timeout(max(0.0, operation.deadline - time.monotonic())):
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
    from . import runtime as _rt

    started = time.monotonic()
    old_closed = False
    try:
        async with _rt.asyncio.timeout(max(0.0, operation.deadline - time.monotonic())):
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
            await _rt.asyncio.shield(connect_task)
            if not self._recovery_is_current(operation):
                return
            if self._asr_session is None or not getattr(self._asr_session, "is_ready", False):
                raise RuntimeError("ASR_RECOVERY_NOT_READY")
            await self._emit_recovery_status(operation, "ASR_RECOVERY_READY")
            if not self._recovery_is_current(operation):
                return
            _rt.logger.info("[asr-recovery] recovery_id=%s attempt=%s elapsed_ms=%s result=ready",
                        operation.sequence, self._asr_recovery_budget.attempts_used,
                        int((time.monotonic() - started) * 1000))
            operation.completed = True
            self._asr_recovery = None
    except _rt.asyncio.CancelledError:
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
    from . import runtime as _rt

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
        _rt.logger.debug(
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
    from . import runtime as _rt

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
        _rt.logger.debug(
            "[%s] ASR lifecycle status delivery failed",
            self.display_name,
        )
    return self._runtime_identity_matches(expected_identity)
