"""Core ASR microphone queue, PCM ingress, routing, and voice-lease helpers.

Owner submodule for ``main_logic.core.asr_runtime`` (outside the mixin MRO).
Patched symbols on ``asr_runtime`` and ``main_logic.core`` are resolved lazily
via function-local ``from . import asr_runtime as _asr_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import asyncio
import json
import os
import struct
from dataclasses import replace
from websockets import exceptions as web_exceptions
from config.ws_events import WsEventType
from main_logic.voice_input.activation import ActivationDecision, ActivationState, AudioFrame, OutputCommit
from main_logic.voice_turn.contracts import AsrStatusEvent, AsrSubmitStatus
from main_logic.voice_turn.audio_input import ProcessedVoiceFrame
from main_logic.voice_input.activation.wiring import VoiceSessionActivationRouteContext
from main_logic.voice_input.interception import InterceptionDeliveryStage

if TYPE_CHECKING:
    from typing import Callable, Collection
    from main_logic.voice_turn.audio_input import VoiceInputAudioPipeline
    from main_logic.voice_turn.contracts import PreserveUnsentPrefix, VoiceIngressToken, VoiceTurnToken
    from main_logic.voice_turn.activity_evidence import RnnoiseEvidence
    from main_logic.voice_input.interception import ActiveSessionInterceptionBridge
    from main_logic.voice_turn.audio_delivery import AudioDeliveryTag
    from .asr_runtime import _QueuedMicFrame, _VoiceInputPipelineFailure


def _ensure_audio_stream_worker(self) -> None:
    task = self._audio_stream_worker_task
    if task is not None and not task.done():
        return
    self._audio_stream_worker_task = self._fire_task(
        self._audio_stream_worker_loop()
    )


def _clear_audio_stream_queue(self, reason: str) -> None:
    from . import asr_runtime as _asr_facade

    dropped = 0
    while True:
        try:
            frame = self._audio_stream_queue.get_nowait()
            self._audio_stream_queue.task_done()
            self._complete_hot_swap_ingress_sequence(frame.ingress_sequence)
            dropped += 1
        except asyncio.QueueEmpty:
            break
    if dropped:
        self._audio_stream_dropped_total += dropped
        _asr_facade.logger.info(
            "[%s] audio stream queue cleared reason=%s dropped=%d total_dropped=%d",
            self.lanlan_name,
            reason,
            dropped,
            self._audio_stream_dropped_total,
        )


def _cancel_audio_stream_worker(self, reason: str) -> None:
    from . import asr_runtime as _asr_facade

    task = self._audio_stream_worker_task
    if task is None:
        return
    if task.done():
        self._audio_stream_worker_task = None
        return
    if task is asyncio.current_task():
        return
    task.cancel()
    self._audio_stream_worker_task = None
    _asr_facade.logger.debug(
        "[%s] audio stream worker cancelled reason=%s",
        self.lanlan_name,
        reason,
    )


async def _send_voice_control_status(
    self,
    message: str,
    *,
    progress: tuple[object, set[str]] | None = None,
    still_current: Callable[[], bool] | None = None,
) -> tuple[bool, bool]:
    """Send a mic control-plane status to the current AND voice sockets.

    ``self.websocket`` is the newest socket, which is not necessarily the
    one holding the hardware microphone: this PR deliberately supports a
    recorder superseded by a newer chat window. Lifecycle transitions,
    lease resync requests and blocked-route notices act on the microphone,
    so they must also reach its owner or the teardown never runs there.

    The extra delivery is getattr-guarded rather than folded into
    ``send_status``: that signature is doubled by a large number of focused
    tests, and narrow manager doubles do not carry the notify mixin at all.
    The returned pair records each plane independently so episode retries
    can skip a plane that already accepted this exact status.

    ``still_current`` is re-evaluated between the two planes. The display
    send is an await, and a microphone takeover completing inside it makes
    the voice-owner lookup below resolve the SUCCESSOR's socket -- which
    would hand the new active recorder a notice about the episode it just
    replaced. The post-send episode check at the call sites cannot help:
    it only withholds the ledger commit, and a delivered status cannot be
    retracted.
    """

    if progress is None:
        progress = (None, set())
    delivered_planes = progress[1]
    if "display_delivered" not in delivered_planes:
        if await self.send_status(message):
            delivered_planes.add("display_delivered")
    if "voice_owner_settled" in delivered_planes:
        return "display_delivered" in delivered_planes, True
    if still_current is not None and not still_current():
        # Do not settle the voice plane either: this episode is over, and
        # the caller drops its ledger rather than committing it.
        return "display_delivered" in delivered_planes, False
    voice_owner_resolver = getattr(self, "_voice_owner_socket", None)
    voice_owner_socket = (
        voice_owner_resolver() if callable(voice_owner_resolver) else None
    )
    send_to_voice_owner = getattr(self, "_send_to_voice_owner", None)
    if voice_owner_socket is None or not callable(send_to_voice_owner):
        delivered_planes.add("voice_owner_settled")
        return "display_delivered" in delivered_planes, True
    delivered_socket = await send_to_voice_owner(
        WsEventType.STATUS.frame(message=message)
    )
    if delivered_socket is voice_owner_socket:
        delivered_planes.add("voice_owner_settled")
    return (
        "display_delivered" in delivered_planes,
        "voice_owner_settled" in delivered_planes,
    )


async def _maybe_signal_voice_lease_resync(self) -> None:
    """Nudge a client whose PCM is dropped only because no lease is set.

    Deliberate suppression (hard mute, focus suppression, game owner)
    must stay silent; only an unsynchronized lease or an installed
    ``none`` owner means the sender lost a lease it still believes it
    holds. One signal per connection and lease state keeps the channel
    quiet while every later lease change re-arms it.
    """

    async with self._asr_notification_lock:
        signal_state = self._voice_lease_resync_episode()
        if signal_state is None:
            self._voice_lease_resync_delivery_state = None
            return
        if signal_state == self._voice_lease_resync_signal_state:
            return
        progress = self._voice_lease_resync_delivery_state
        if progress is None or progress[0] != signal_state:
            progress = (signal_state, set())
            self._voice_lease_resync_delivery_state = progress
        await self._send_voice_control_status(
            still_current=(
                lambda: self._voice_lease_resync_episode() == signal_state
            ),
            message=json.dumps(
                {
                    "code": "VOICE_INPUT_LEASE_RESYNC_REQUIRED",
                    "details": {
                        "reason": (
                            "lease_unsynchronized"
                            if not signal_state[2]
                            else "owner_none"
                        ),
                    }
                }
            ),
            progress=progress,
        )
        if self._voice_lease_resync_episode() != signal_state:
            return
        if {
            "display_delivered",
            "voice_owner_settled",
        }.issubset(progress[1]):
            self._voice_lease_resync_signal_state = signal_state
            self._voice_lease_resync_delivery_state = None


def _voice_lease_resync_episode(
    self,
) -> tuple[str, int, bool, str, int] | None:
    if self._voice_lease_resync_suppressed:
        # The backend revoked this lease on purpose (fail-closed route, or
        # a text session took over). Asking the client to resync would make
        # a still-recording window re-send its snapshot and re-establish
        # exactly the lease we just dropped -- a revoke/resync ping-pong.
        # Deliberately not keyed on route == "blocked": blocked is also the
        # legitimate cold-start placeholder, where the signal IS wanted.
        return None
    if (
        self._voice_lease_hard_muted
        or self._voice_lease_focus_suppressed
        or self._voice_lease_owner == "game"
    ):
        return None
    if self._voice_lease_synchronized and self._voice_lease_owner != "none":
        return None
    return (
        self._voice_lease_connection_id,
        self._voice_lease_generation,
        self._voice_lease_synchronized,
        self._voice_lease_owner,
        self._microphone_route_generation,
    )


async def _maybe_signal_blocked_text_mode_microphone(self) -> None:
    """Tell a client that is still recording into a text-mode session.

    The microphone lease belongs to the frontend and no session-lifecycle
    path resets it, while a text-mode session pins the route to
    ``blocked`` (``_start_independent_asr_if_enabled`` returns early for a
    non-audio ``input_mode``). A client that keeps uploading therefore has
    every frame accepted at ingress and dropped here. The current frontend
    stops the microphone itself on ``session_started(input_mode='text')``;
    this covers older and third-party clients, which would otherwise get
    no signal at all. One status per text-mode episode: the flag is
    cleared whenever the route leaves ``blocked``.
    """

    async with self._asr_notification_lock:
        signal_state = self._blocked_text_mode_microphone_episode()
        if signal_state is None:
            self._blocked_text_mode_microphone_delivery_state = None
            return
        if signal_state == self._blocked_text_mode_microphone_signal_state:
            return
        progress = self._blocked_text_mode_microphone_delivery_state
        if progress is None or progress[0] != signal_state:
            progress = (signal_state, set())
            self._blocked_text_mode_microphone_delivery_state = progress
        await self._send_voice_control_status(
            message=json.dumps(
                {
                    "code": "VOICE_INPUT_BLOCKED_TEXT_SESSION",
                    "details": {"reason": "text_session_active"},
                }
            ),
            progress=progress,
            still_current=(
                lambda: self._blocked_text_mode_microphone_episode()
                == signal_state
            ),
        )
        if self._blocked_text_mode_microphone_episode() != signal_state:
            return
        if {
            "display_delivered",
            "voice_owner_settled",
        }.issubset(progress[1]):
            self._blocked_text_mode_microphone_signal_state = signal_state
            self._blocked_text_mode_microphone_delivery_state = None


def _blocked_text_mode_microphone_episode(
    self,
) -> tuple[int, str, int, int, object] | None:
    if (
        str(getattr(self, "input_mode", "audio") or "audio") != "text"
        or self._asr_route_mode != "blocked"
    ):
        return None
    return (
        self._asr_route_operation_generation,
        self._voice_lease_connection_id,
        self._voice_lease_generation,
        self._microphone_route_generation,
        getattr(self, "session", None),
    )


def _note_queued_native_realtime_ingress_activity(
    self,
    frame: _QueuedMicFrame,
) -> None:
    """Expose one accepted 16 kHz Core-native frame to arbitration.

    Only the ordinary Core-owned native route publishes early. 48 kHz
    desktop PCM still waits for Core DSP and is classified by the existing
    realtime transport path, so this signal never bypasses preprocessing.
    """
    from . import asr_runtime as _asr_facade

    if (
        frame.source_rate_hz != 16_000
        or frame.audio_stream_epoch != self._audio_stream_epoch
        or frame.token != self._capture_native_ingress_token()
        or self._asr_route_mode != "native"
        or self._voice_lease_owner != "core"
        or not getattr(self, "is_active", False)
        or not self._voice_input_accepts_pcm()
        or self._voice_session_activation_required
        or self._voice_session_activation_degraded
        or self._voice_session_activation_factory is not None
        or getattr(self, "_active_session_interception_required", False)
        or getattr(self, "_active_session_interception_bridge", None) is not None
        or getattr(self, "_normal_capture_end_owner", None) is not None
        or self._voice_input_pipeline_failed
        or getattr(self, "_voice_input_pipeline_failure_token", None) is not None
        or getattr(self, "session_closed_by_server", False)
    ):
        return
    session = getattr(self, "session", None)
    if (
        not isinstance(session, _asr_facade._core_facade.OmniRealtimeClient)
        or getattr(session, "_fatal_error_occurred", False)
        or not callable(getattr(session, "stream_audio", None))
    ):
        return
    session.note_pcm16_ingress_activity(frame.pcm16)


async def _enqueue_audio_stream_data(self, message: dict) -> None:
    from . import asr_runtime as _asr_facade

    self._ensure_asr_runtime_state()
    if self._normal_capture_end_owner is not None:
        return
    if (
        self._voice_session_activation_required
        and self._voice_session_activation_factory is None
    ):
        # Revoked/unavailable authority cannot collect input for a future
        # factory (or a later explicit disable) to adopt from this queue.
        return
    if (
        self._voice_input_pipeline_failed
        # The same latch the ingress worker checks, one step earlier.
        # Nothing below this line closes during the failure notice on a
        # NATIVE route: that route never reaches _abort_independent_asr,
        # so the voice PCM sync is never invalidated, and
        # _voice_input_accepts_pcm is lease-only -- it reads neither the
        # route mode nor this latch. So while a backpressured status send
        # holds the failure open, the client's PCM kept filling the
        # bounded queue, and overflowing it takes the QueueFull path,
        # which aborts the run all over again.
        or getattr(self, "_voice_input_pipeline_failure_token", None)
        is not None
    ):
        return
    if not self._voice_input_accepts_pcm():
        await self._maybe_signal_voice_lease_resync()
        return
    token = self._capture_ingress_token()
    activation_guarded = self._voice_session_activation_factory is not None
    ingress_sequence = self._reserve_hot_swap_ingress_sequence()
    sequence_owned = True
    try:
        frame = _asr_facade._QueuedMicFrame.from_message(
            message,
            token=token,
            audio_stream_epoch=self._audio_stream_epoch,
            ingress_sequence=ingress_sequence,
        )
    except ValueError:
        self._complete_hot_swap_ingress_sequence(ingress_sequence)
        _asr_facade.logger.warning(
            "[%s] invalid microphone ingress frame route=%s",
            self.lanlan_name,
            self._asr_route_mode,
        )
        return
    self._voice_activation_pending_capture[ingress_sequence] = frame.received_at
    self._ensure_audio_stream_worker()
    try:
        self._audio_stream_queue.put_nowait(frame)
        sequence_owned = False
        self._note_queued_native_realtime_ingress_activity(frame)
    except asyncio.QueueFull:
        try:
            await asyncio.sleep(0)
            if not self._ingress_token_matches(frame.token):
                # Activation authority is bound to the route that
                # captured the PCM. QueueFull yields once, so a hot swap
                # can replace that route before this retry; never rebind
                # such a frame across either side of an activation
                # factory transition.
                if (
                    activation_guarded
                    or self._voice_session_activation_factory is not None
                ):
                    self._audio_stream_dropped_total += 1
                    return
                rebound = self._rebind_hot_swap_ingress_token(
                    frame.token,
                    audio_stream_epoch=frame.audio_stream_epoch,
                )
                if rebound is None:
                    return
                frame = replace(frame, token=rebound)
            try:
                self._audio_stream_queue.put_nowait(frame)
                sequence_owned = False
                self._note_queued_native_realtime_ingress_activity(frame)
            except asyncio.QueueFull:
                self._clear_audio_stream_queue("ingress_backpressure")
                self._audio_stream_dropped_total += 1
                # Keep the slow provider teardown off the websocket
                # receive path: run the abort as a tracked task and yield
                # once so its synchronous prefix (the generation bumps and
                # lifecycle invalidation ``IndependentAsrRuntime.abort``
                # performs before its first await) still executes before
                # this coroutine resumes and any later frame is accepted.
                # The abort task is created HERE, not inside the
                # wrapper: one extra scheduling layer would let this
                # coroutine resume before the abort's synchronous prefix
                # runs, breaking the ordering the comment above promises.
                abort = self._fire_task(
                    self._abort_independent_asr("ingress_backpressure")
                )
                self._fire_task(
                    self._invalidate_interrupted_voice_turn(
                        "ingress_backpressure",
                        abort=abort,
                    )
                )
                await asyncio.sleep(0)
                return
        finally:
            if sequence_owned:
                self._complete_hot_swap_ingress_sequence(ingress_sequence)
    now = _asr_facade.time.time()
    queued_duration_us = self._audio_stream_queue.duration_us
    if (
        queued_duration_us >= 1_500_000
        and now - self._last_audio_stream_backlog_log_time >= 2.0
    ):
        self._last_audio_stream_backlog_log_time = now
        _asr_facade.logger.warning(
            "[%s] audio stream queue backlog qsize=%d duration_ms=%d "
            "max_duration_ms=%d total_dropped=%d",
            self.lanlan_name,
            self._audio_stream_queue.qsize(),
            queued_duration_us // 1_000,
            self._audio_stream_queue.capacity_us // 1_000,
            self._audio_stream_dropped_total,
        )


async def _audio_stream_worker_loop(self) -> None:
    from . import asr_runtime as _asr_facade

    while True:
        frame = await self._audio_stream_queue.get()
        try:
            token = frame.token
            if not self._ingress_token_matches(token):
                # Voice-session activation authority is tied to the
                # capture route. Audio queued before a hot swap must not
                # be rebound and used to authorize the replacement route.
                if self._voice_session_activation_factory is not None:
                    self._audio_stream_dropped_total += 1
                    continue
                rebound = self._rebind_hot_swap_ingress_token(
                    token,
                    audio_stream_epoch=frame.audio_stream_epoch,
                )
                if rebound is None:
                    self._audio_stream_dropped_total += 1
                    continue
                token = rebound
            await self._process_microphone_stream_data(
                frame.message,
                ingress_token=token,
                audio_stream_epoch=frame.audio_stream_epoch,
                ingress_sequence=frame.ingress_sequence,
                received_at=frame.received_at,
                captured_at=frame.captured_at,
                validated_pcm16=frame.pcm16,
                validated_source_rate_hz=frame.source_rate_hz,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _asr_facade.logger.error(
                "[%s] audio stream worker error: %s",
                self.lanlan_name,
                error,
            )
        finally:
            self._audio_stream_queue.task_done()
            self._complete_hot_swap_ingress_sequence(frame.ingress_sequence)


def _reserve_hot_swap_ingress_sequence(self) -> int:
    from . import asr_runtime as _asr_facade

    self._hot_swap_ingress_sequence += 1
    sequence = self._hot_swap_ingress_sequence
    self._hot_swap_pending_sequences.add(sequence)
    self._voice_activation_pending_capture[sequence] = _asr_facade.time.monotonic()
    self._hot_swap_sequence_progress.clear()
    return sequence


def _complete_hot_swap_ingress_sequence(self, sequence: int) -> None:
    if sequence <= 0:
        return
    self._hot_swap_pending_sequences.discard(sequence)
    self._voice_activation_pending_capture.pop(sequence, None)
    self._hot_swap_sequence_progress.set()


def _hot_swap_cutoff_complete(self, cutoff: int) -> bool:
    return not any(
        sequence <= cutoff for sequence in self._hot_swap_pending_sequences
    )


def _rebind_hot_swap_ingress_token(
    self,
    token: VoiceIngressToken,
    *,
    audio_stream_epoch: int,
) -> VoiceIngressToken | None:
    if not (self.is_hot_swap_imminent or self.is_flushing_hot_swap_cache):
        return None
    current = self._capture_ingress_token()
    if (
        token.session_epoch != current.session_epoch
        or token.audio_generation != current.audio_generation
        or audio_stream_epoch != self._audio_stream_epoch
        or token.connection_id != current.connection_id
        or token.lease_generation != current.lease_generation
        or token.route_generation == current.route_generation
        or self._voice_lease_owner != "core"
        or not self._voice_input_accepts_pcm()
    ):
        return None
    return current


async def _fail_voice_input_pipeline(
    self,
    *,
    ingress_token: VoiceIngressToken,
    session_ref: object,
    audio_epoch: int,
    pipeline_ref: VoiceInputAudioPipeline,
) -> None:
    """Commit the failure under the lock, notify and revoke outside it.

    The lock is shared with session start, independent-ASR close and the
    noise-reduction toggle, and the notify/revoke phase below ends in
    ``_fail_closed_voice_route`` -- which writes to the frontend socket.
    A backpressured client would otherwise hold every one of those
    recovery operations behind an unrelated write.

    What the lock still has to cover is the COMMIT: validating that this
    failure is the live state and stamping it, so two failures cannot both
    decide they own the route. Everything after that is fenced by the
    stamp instead, which is why it can leave the lock -- see
    ``_voice_input_pipeline_failure_token``.
    """

    async with self._voice_input_pipeline_transition_lock:
        committed = self._commit_voice_input_pipeline_failure(
            ingress_token=ingress_token,
            session_ref=session_ref,
            audio_epoch=audio_epoch,
            pipeline_ref=pipeline_ref,
        )
    if committed is None:
        return
    await self._finish_voice_input_pipeline_failure(committed)


async def _fail_voice_input_pipeline_locked(
    self,
    *,
    ingress_token: VoiceIngressToken,
    session_ref: object,
    audio_epoch: int,
    pipeline_ref: VoiceInputAudioPipeline,
) -> None:
    """Caller already holds the transition lock; commit and finish here.

    Kept as the locked-caller entry point. The finish phase runs with the
    lock still held, so a caller that needs the whole failure serialized
    against its own pipeline work still gets that.
    """

    committed = self._commit_voice_input_pipeline_failure(
        ingress_token=ingress_token,
        session_ref=session_ref,
        audio_epoch=audio_epoch,
        pipeline_ref=pipeline_ref,
    )
    if committed is None:
        return
    await self._finish_voice_input_pipeline_failure(committed)


def _commit_voice_input_pipeline_failure(
    self,
    *,
    ingress_token: VoiceIngressToken,
    session_ref: object,
    audio_epoch: int,
    pipeline_ref: VoiceInputAudioPipeline,
) -> _VoiceInputPipelineFailure | None:
    """Validate and stamp one pipeline failure. Synchronous on purpose.

    No await between the validation above and the writes below, so this
    whole step is atomic against the event loop and the lock only has to
    span the call itself.
    """
    from . import asr_runtime as _asr_facade


    if (
        self._voice_input_pipeline_failed
        or ingress_token != self._capture_ingress_token()
        or self.session is not session_ref
        or self._audio_stream_epoch != audio_epoch
        or self._voice_input_audio_pipeline is not pipeline_ref
        or not self.is_active
    ):
        return None
    source_session_epoch = ingress_token.session_epoch
    source_connection_id = ingress_token.connection_id
    source_lease_generation = ingress_token.lease_generation
    voice_transition_generation = self._voice_input_transition_generation
    route_operation_generation = self._asr_route_operation_generation
    source_session_ref = session_ref
    source_audio_epoch = audio_epoch
    source_route_mode = self._asr_route_mode
    self._voice_input_pipeline_failed = True
    # The commit's own identity. `_voice_input_pipeline_failed` says
    # "frames are being dropped right now" and ANY pipeline replacement
    # clears it -- including a noise-reduction toggle, which does not end
    # the blocked route or revoke anything. Testing that flag in the
    # predicate below is what made the notify/revoke phase unable to leave
    # the lock: a toggle landing in the middle cleared it, the predicate
    # went False, the revoke was skipped, and the route stayed blocked
    # with the lease never revoked (commit 94c26715). The token is cleared
    # by nothing except a NEWER commit, so the predicate can ask about
    # this failure instead of about the world.
    failure_token = object()
    self._voice_input_pipeline_failure_token = failure_token
    independent_route = source_route_mode == "independent"
    source_provider = (
        self._independent_asr_provider
        or self._independent_asr_route_key
        or "unknown"
    )
    self._set_microphone_route("blocked")
    self._clear_audio_stream_queue("audio_preprocessing_failed")
    self.hot_swap_audio_cache.clear()
    return _asr_facade._VoiceInputPipelineFailure(
        failure_token=failure_token,
        independent_route=independent_route,
        provider=source_provider,
        session_epoch=source_session_epoch,
        connection_id=source_connection_id,
        lease_generation=source_lease_generation,
        transition_generation=voice_transition_generation,
        route_operation_generation=route_operation_generation,
        session_ref=source_session_ref,
        audio_epoch=source_audio_epoch,
    )


async def _finish_voice_input_pipeline_failure(
    self,
    failure: "_VoiceInputPipelineFailure",
) -> None:
    """Abort the ASR run, tell the client, revoke the lease.

    Runs outside the pipeline transition lock. Everything here is fenced
    on ``failure.failure_token`` instead, so a concurrent session restart
    or noise-reduction toggle is free to take the lock while a
    backpressured frontend socket is still absorbing the status send.
    """

    if failure.independent_route:
        await self._abort_independent_asr(
            "audio_preprocessing_failed",
            # This phase runs without the pipeline transition lock, so a
            # restart can install a newer route while the abort is in
            # flight; its audio is not this failure's to clear.
            still_current=lambda: self._asr_route_operation_matches(
                failure.route_operation_generation
            ),
        )

    def preprocessing_failure_is_current() -> bool:
        # The route-operation generation is deliberately NOT repeated here:
        # _fail_closed_voice_route fences on it already, with the identical
        # comparison, and re-checks it after the status send too.
        #
        # The pipeline REF is not repeated either, for the same reason the
        # failure flag is not: a noise-reduction toggle replaces the
        # pipeline without ending the blocked route, and treating that as
        # "someone else owns this now" is precisely how the revoke went
        # missing. A start or a close does replace the pipeline and DOES
        # invalidate this failure -- both advance the route operation
        # generation, which _fail_closed_voice_route already checks.
        return not (
            self._voice_input_pipeline_failure_token
            is not failure.failure_token
            or self._voice_lease_connection_id != failure.connection_id
            or self._voice_lease_generation != failure.lease_generation
            or (
                self._voice_input_transition_generation
                != failure.transition_generation
            )
            or self._capture_ingress_token().session_epoch
            != failure.session_epoch
            or self.session is not failure.session_ref
            or self._audio_stream_epoch != failure.audio_epoch
            or not self.is_active
            or self._asr_route_mode != "blocked"
            or (
                self._independent_asr_provider
                or self._independent_asr_route_key
                or "unknown"
            )
            != failure.provider
        )

    # Ingress backstop. _voice_input_pipeline_failed already drops frames,
    # but only after _enqueue_audio_stream_data has parsed and queued them:
    # _voice_input_accepts_pcm is lease-only and never consults the route.
    # The revoke lands strictly AFTER the status send -- revoking first
    # would clear the voice socket and leave the notice with no target.
    await self._fail_closed_voice_route(
        "audio_preprocessing_failed",
        operation_generation=failure.route_operation_generation,
        still_current=preprocessing_failure_is_current,
        status=AsrStatusEvent(
            code="ASR_AUDIO_PREPROCESSING_FAILED",
            provider=failure.provider,
            session_epoch=failure.session_epoch,
        ),
    )


async def _process_microphone_stream_data(
    self,
    message: dict,
    *,
    ingress_token: VoiceIngressToken,
    audio_stream_epoch: int | None = None,
    ingress_sequence: int | None = None,
    received_at: float | None = None,
    captured_at: float | None = None,
    validated_pcm16: bytes | None = None,
    validated_source_rate_hz: int | None = None,
) -> None:
    from . import asr_runtime as _asr_facade

    audio_received_at = (
        float(received_at)
        if isinstance(received_at, (int, float)) and received_at >= 0
        else _asr_facade.time.monotonic()
    )
    sequence_owned = ingress_sequence is None
    if ingress_sequence is None:
        ingress_sequence = self._reserve_hot_swap_ingress_sequence()
    self._voice_activation_pending_capture[ingress_sequence] = audio_received_at
    if audio_stream_epoch is None:
        audio_stream_epoch = self._audio_stream_epoch
    if (
        self._voice_input_pipeline_failed
        # The flag alone stopped being the whole answer once the notify
        # phase left the transition lock. ANY pipeline replacement clears
        # it -- a noise-reduction toggle included -- and a toggle can now
        # land while a backpressured status send is still in flight, i.e.
        # while this failure still owns a blocked route whose lease has
        # not been revoked yet. Frames would then be parsed, queued and
        # run through the replacement DSP until _route_microphone_audio
        # discards them, refilling the bounded queue and tripping ingress
        # backpressure during what must stay a fail-closed interval.
        # The token is cleared only when the route is live again.
        or getattr(self, "_voice_input_pipeline_failure_token", None)
        is not None
    ):
        if sequence_owned:
            self._complete_hot_swap_ingress_sequence(ingress_sequence)
        return
    if not self._ingress_token_matches(ingress_token):
        if self._voice_session_activation_factory is not None:
            if sequence_owned:
                self._complete_hot_swap_ingress_sequence(ingress_sequence)
            return
        rebound = self._rebind_hot_swap_ingress_token(
            ingress_token,
            audio_stream_epoch=audio_stream_epoch,
        )
        if rebound is None:
            if sequence_owned:
                self._complete_hot_swap_ingress_sequence(ingress_sequence)
            return
        ingress_token = rebound
    data = message.get("data")
    session_ref = self.session
    audio_epoch = audio_stream_epoch
    pipeline_ref = self._voice_input_audio_pipeline
    voice_owner = self._voice_lease_owner
    activation_generation = (
        self._capture_voice_session_activation_generation()
        if self._voice_session_activation_factory is not None
        else None
    )
    try:
        if validated_pcm16 is not None:
            if validated_source_rate_hz not in {16_000, 48_000}:
                _asr_facade.logger.error(
                    "Microphone input rejected: invalid prevalidated sample rate %r route=%s",
                    validated_source_rate_hz,
                    self._asr_route_mode,
                )
                return
            audio_bytes = validated_pcm16
            source_rate_hz = int(validated_source_rate_hz)
        else:
            if not isinstance(data, list):
                _asr_facade.logger.error(
                    "Microphone input rejected: expected a PCM sample list route=%s",
                    self._asr_route_mode,
                )
                return
            audio_bytes = struct.pack(f"<{len(data)}h", *data)
            declared_rate_hz = message.get("sample_rate_hz")
            if declared_rate_hz is None:
                source_rate_hz = 48_000 if len(data) == 480 else 16_000
            elif declared_rate_hz in {16_000, 48_000}:
                source_rate_hz = int(declared_rate_hz)
            else:
                _asr_facade.logger.error(
                    "Microphone input rejected: unsupported sample rate %r route=%s",
                    declared_rate_hz,
                    self._asr_route_mode,
                )
                return
        try:
            processed_frame = await pipeline_ref.process(
                audio_bytes,
                sample_rate_hz=source_rate_hz,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._fail_voice_input_pipeline(
                ingress_token=ingress_token,
                session_ref=session_ref,
                audio_epoch=audio_epoch,
                pipeline_ref=pipeline_ref,
            )
            return
        if not processed_frame.pcm16:
            return
        audio_captured_at = (
            float(captured_at)
            if isinstance(captured_at, (int, float)) and captured_at > 0
            else _asr_facade.time.time()
        )
        if (
            not self.is_active
            or self._audio_stream_epoch != audio_epoch
            or self._voice_lease_owner != voice_owner
            or not self._voice_input_accepts_pcm()
        ):
            return
        if not self._ingress_token_matches(ingress_token):
            if self._voice_session_activation_factory is not None:
                return
            rebound = self._rebind_hot_swap_ingress_token(
                ingress_token,
                audio_stream_epoch=audio_epoch,
            )
            if rebound is None:
                return
            ingress_token = rebound
        refs_changed = (
            self.session is not session_ref
            or self._voice_input_audio_pipeline is not pipeline_ref
        )
        activation_guarded = self._voice_session_activation_factory is not None
        self._last_microphone_dsp_context = (
            pipeline_ref, ingress_token, processed_frame.speech_probability,
            processed_frame.rnnoise_available, processed_frame.rnnoise_evidence,
            audio_captured_at,
        )
        if activation_guarded:
            # Keep local activity/idle decisions alive while the transport
            # writer is paused. There is only one PCM owner in this mode:
            # the activation queue, never the legacy hot-swap replay cache.
            if self._voice_input_audio_pipeline is not pipeline_ref:
                return
            if self.session is not session_ref:
                if (
                    activation_generation
                    != self._capture_voice_session_activation_generation()
                ):
                    return
            await self._route_microphone_audio(
                processed_frame.pcm16,
                sample_rate_hz=processed_frame.sample_rate_hz,
                speech_probability=processed_frame.speech_probability,
                rnnoise_available=processed_frame.rnnoise_available,
                rnnoise_evidence=processed_frame.rnnoise_evidence,
                ingress_token=ingress_token,
                received_at=audio_received_at,
                captured_at=audio_captured_at,
            )
            return
        cache_for_hot_swap = False
        async with self.hot_swap_cache_lock:
            hot_swap_barrier = (
                self.is_hot_swap_imminent or self.is_flushing_hot_swap_cache
            )
            if refs_changed and not hot_swap_barrier:
                return
            if hot_swap_barrier:
                cache_for_hot_swap = True
                accepted = self.hot_swap_audio_cache.append(
                    _asr_facade._HotSwapAudioFrame(
                        pcm16=processed_frame.pcm16,
                        token=ingress_token,
                        speech_probability=processed_frame.speech_probability,
                        rnnoise_available=processed_frame.rnnoise_available,
                        rnnoise_evidence=processed_frame.rnnoise_evidence,
                        audio_stream_epoch=audio_epoch,
                        ingress_sequence=ingress_sequence,
                        received_at=audio_received_at,
                        captured_at=audio_captured_at,
                    )
                )
        if cache_for_hot_swap:
            if not accepted:
                # Weakest of the three sites: the hot-swap barrier is up, so
                # self.session may still be the pre-swap session being torn
                # down (clearing that buffer is a no-op) and the hole's real
                # damage lands in the post-swap session, which the flush
                # path below covers. Load-bearing only when the hot swap is
                # aborted and the same session resumes.
                await self._invalidate_interrupted_voice_turn(
                    "ingress_backpressure"
                )
            return
        if not self._ingress_token_matches(ingress_token):
            return
        await self._route_microphone_audio(
            processed_frame.pcm16,
            sample_rate_hz=processed_frame.sample_rate_hz,
            speech_probability=processed_frame.speech_probability,
            rnnoise_available=processed_frame.rnnoise_available,
            rnnoise_evidence=processed_frame.rnnoise_evidence,
            ingress_token=ingress_token,
            received_at=audio_received_at,
            captured_at=audio_captured_at,
        )
    except struct.error:
        _asr_facade.logger.error(
            "Microphone input rejected: invalid PCM samples route=%s",
            self._asr_route_mode,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        _asr_facade.logger.error(
            "Microphone preprocessing or ASR routing failed route=%s",
            self._asr_route_mode,
        )
    finally:
        if sequence_owned:
            self._complete_hot_swap_ingress_sequence(ingress_sequence)


async def _route_microphone_audio(
    self,
    pcm16: bytes,
    *,
    sample_rate_hz: int,
    speech_probability: float | None = None,
    rnnoise_available: bool | None = None,
    rnnoise_evidence: RnnoiseEvidence | None = None,
    ingress_token: VoiceIngressToken | None = None,
    received_at: float | None = None,
    captured_at: float | None = None,
) -> bool:
    from . import asr_runtime as _asr_facade

    if _asr_facade.preview_isolation_registry.is_manager_isolated(self):
        return True
    if os.environ.get("NEKO_VOICE_REGRESSION_TRACE") == "1":
        self._voice_regression_trace_frames = (
            getattr(self, "_voice_regression_trace_frames", 0) + 1
        )
        if self._voice_regression_trace_frames % 100 == 0:
            _asr_facade.logger.info(
                "[%s] voice-regression-trace frames=%d route=%s "
                "voice_factory=%s voice_required=%s independent=%s "
                "session_closed=%s",
                self.lanlan_name,
                self._voice_regression_trace_frames,
                self._asr_route_mode,
                self._voice_session_activation_factory is not None,
                self._voice_session_activation_required,
                self._asr_route_mode == "independent",
                bool(getattr(self, "session_closed_by_server", False)),
            )
    self._recover_interception_capture(self._capture_voice_session_activation_generation())
    if self._voice_session_activation_degraded:
        return True
    factory = self._voice_session_activation_factory
    if factory is None or getattr(factory, "enforce", True) is False:
        # Shadow is observational: use ordinary delivery without creating
        # an activation writer, protected prefix, or replay retry policy.
        if factory is None and self._voice_session_activation_required:
            # Requested protection without a usable authority is a
            # deliberate fail-closed state.  Consuming the local frame here
            # prevents both native and independent-ASR downstream sends.
            return True
        if (
            self._asr_route_mode == "native"
            and getattr(self, "session_closed_by_server", False)
        ):
            generation = self._capture_voice_session_activation_generation()
            idle_identity = getattr(
                self,
                "_native_activation_idle_reconnect_identity",
                None,
            )
            token = ingress_token or self._capture_native_ingress_token()
            if idle_identity is not None and idle_identity[0] == generation:
                reconnected = (
                    await self._reconnect_native_voice_session_for_activation(
                        generation,
                        token,
                    )
                )
                if (
                    not reconnected
                    or self._voice_session_activation_factory is not factory
                    or self._capture_voice_session_activation_generation()
                    != generation
                ):
                    return True
        await self._route_microphone_audio_unfiltered(
            pcm16,
            sample_rate_hz=sample_rate_hz,
            speech_probability=speech_probability,
            rnnoise_available=rnnoise_available,
            rnnoise_evidence=rnnoise_evidence,
            ingress_token=ingress_token,
            captured_at=captured_at,
        )
        return True

    expected_noise_reduction = getattr(
        factory,
        "noise_reduction_enabled",
        None,
    )
    if (
        expected_noise_reduction is not None
        and self._voice_input_noise_reduction_enabled
        is not expected_noise_reduction
    ):
        # A factory may be installed while an inactive manager still has
        # its construction-time pipeline.  Session start/settings owns the
        # DSP write; until that exact contract lands, both ASR routes stay
        # closed and no candidate/replay runtime is created.
        return True

    if expected_noise_reduction is True and rnnoise_available is not True:
        # The configured flag alone cannot prove that native RNNoise ran.
        # Revoke even an active/in-flight verifier before accepting fallback
        # PCM into a profile enrolled in the denoised domain. Explicit
        # retry/factory replacement owns recovery from this degraded state.
        self._voice_session_activation_degraded = True
        runtime = self._voice_session_activation_runtime
        identity = self._voice_activation_native_output_identity
        if (
            self._asr_route_mode == "native"
            and runtime is not None
            and runtime.output_inflight
            and identity is not None
            and identity[0] == self._capture_voice_session_activation_generation()
        ):
            # Invalidation cancels the writer and clears its identity. Fence
            # the captured connection first: disabling activation must not
            # append ordinary PCM to an unsettled native utterance.
            self._retire_native_voice_activation_session(
                identity[1], connection_generation=identity[2],
            )
        self._invalidate_voice_pcm_sync("audio_processing_unavailable")
        generation = self._capture_voice_session_activation_generation()
        decision = ActivationDecision(
            ActivationState.UNAVAILABLE, "audio_processing_unavailable",
        )
        self._voice_session_activation_status = (
            generation, decision.state, decision.reason,
        )
        self._voice_session_activation_status_revision += 1
        # DSP loss invalidated the runtime above. Bind retirement to the new
        # generation and the exact still-attached connection.
        from .live_activation import schedule_live_standby

        schedule_live_standby(self, getattr(self, "session", None))
        _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            self._send_voice_session_activation_status(
                generation, decision,
                self._voice_session_activation_status_revision,
            ),
            name="voice-session-activation-dsp-unavailable",
        )
        return True

    async with self._voice_session_activation_lock:
        if (
            self._voice_session_activation_degraded
            or factory is not self._voice_session_activation_factory
        ):
            return True
        generation = self._capture_voice_session_activation_generation()
        runtime = self._voice_session_activation_runtime
        if runtime is None or runtime.generation != generation:
            if runtime is not None:
                _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
                    self,
                    runtime.close(),
                    name="voice-session-activation-generation-retire",
                )

            self._voice_activation_bound_session = getattr(self, "session", None)
            self._voice_activation_session_anchor = id(self._voice_activation_bound_session)
            generation = self._capture_voice_session_activation_generation()

            async def output(frame: AudioFrame) -> OutputCommit:
                return await self._route_voice_session_activation_output(
                    frame,
                    generation,
                )

            try:
                runtime = factory.create(
                    generation,
                    output,
                    status_callback=lambda decision: (
                        self._on_voice_session_activation_status(
                            generation,
                            decision,
                        )
                    ),
                )
            except Exception:
                from .asr_activation import detach_failed_activation

                detach_failed_activation(self)
                _asr_facade.logger.warning(
                    "[%s] voice-session activation runtime creation failed",
                    self.lanlan_name,
                )
                decision = ActivationDecision(
                    ActivationState.UNAVAILABLE,
                    "runtime_creation_failed",
                )
                self._voice_session_activation_status = (
                    generation,
                    decision.state,
                    decision.reason,
                )
                self._voice_session_activation_status_revision += 1
                _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
                    self,
                    self._send_voice_session_activation_status(
                        generation,
                        decision,
                        self._voice_session_activation_status_revision,
                    ),
                    name="voice-session-activation-runtime-unavailable",
                )
                return True
            self._voice_session_activation_runtime = runtime
            set_progress = getattr(runtime, "set_capture_progress_provider", None)
            if callable(set_progress):
                set_progress(self._voice_activation_capture_watermark)
            self._voice_session_activation_sequence = 0
            self._voice_session_activation_sample_cursor = 0
            _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                self._prepare_voice_session_activation_runtime(runtime, generation),
                name="voice-session-activation-prepare",
            )

        sample_count = len(pcm16) // 2
        sequence = self._voice_session_activation_sequence
        sample_start = self._voice_session_activation_sample_cursor
        self._voice_session_activation_sequence += 1
        self._voice_session_activation_sample_cursor += sample_count
        frame = AudioFrame(
            sequence=sequence,
            sample_start=sample_start,
            sample_end=sample_start + sample_count,
            captured_at=(
                float(received_at)
                if isinstance(received_at, (int, float)) and received_at >= 0
                else _asr_facade.time.monotonic()
            ),
            sample_rate=sample_rate_hz,
            pcm=pcm16,
            generation=generation,
            context=VoiceSessionActivationRouteContext(
                speech_probability=speech_probability,
                rnnoise_available=rnnoise_available,
                rnnoise_evidence=rnnoise_evidence,
                ingress_token=ingress_token,
                captured_at=captured_at,
            ),
        )
        await runtime.feed(
            frame,
            voice_activity=self._voice_session_activation_has_speech(
                pcm16,
                speech_probability=speech_probability,
                rnnoise_available=rnnoise_available,
                rnnoise_evidence=rnnoise_evidence,
            ),
        )
    return True


async def _route_microphone_audio_unfiltered(
    self,
    pcm16: bytes,
    *,
    sample_rate_hz: int,
    speech_probability: float | None = None,
    rnnoise_available: bool | None = None,
    rnnoise_evidence: RnnoiseEvidence | None = None,
    ingress_token: VoiceIngressToken | None = None,
    captured_at: float | None = None,
    preserve_prefix: PreserveUnsentPrefix | None = None,
    require_output_commit: bool = False,
    interception_bridge: ActiveSessionInterceptionBridge | None = None,
    delivery: AudioDeliveryTag | None = None,
) -> OutputCommit:
    from . import asr_runtime as _asr_facade

    if self._active_session_interception_required or self._active_session_interception_bridge is not None:
        # Only the authorized ACTIVE output callback carries the current
        # bridge identity.  Factory preparation failure, a disabled
        # activation writer or an old callback cannot reach the ordinary
        # raw outlet while interception is requested.
        if (
            interception_bridge is None
            or interception_bridge is not self._active_session_interception_bridge
        ):
            return OutputCommit.NOT_SENT
    route_mode = self._asr_route_mode
    if not self._voice_input_accepts_pcm():
        return OutputCommit.NOT_SENT
    session_ref = getattr(self, "session", None)
    # The gate can reopen during a handoff before the promoted socket
    # actually parks. Its first authorized PCM must still flush deferred cues.
    if (
        getattr(session_ref, "waiting_for_voice_activation", False) is True
        or getattr(session_ref, "pending_passive_wake", False) is True
    ):
        from .live_activation import resume_live

        if not await resume_live(self, session_ref, ingress_token):
            return OutputCommit.NOT_SENT
    if route_mode == "native":
        if getattr(self, "session_closed_by_server", False):
            return OutputCommit.NOT_SENT
        token = ingress_token or self._capture_native_ingress_token()
        session_ref = self.session
        connection_generation = getattr(session_ref, "_connection_generation", None)
        duplex = getattr(session_ref, "_is_gemini_duplex", False) is True
        duplex_owner = getattr(session_ref, "ws", None) if duplex else None

        def native_send_is_current() -> bool:
            return bool(
                self.session is session_ref
                and getattr(session_ref, "_connection_generation", None)
                == connection_generation
                and (not duplex or getattr(session_ref, "ws", None) is duplex_owner)
                and self._asr_route_mode == "native"
                and token == self._capture_native_ingress_token()
                and self._voice_lease_owner == "core"
                and self._voice_input_accepts_pcm()
            )

        if not native_send_is_current():
            return OutputCommit.NOT_SENT
        stream_audio = getattr(session_ref, "stream_audio", None)
        if not callable(stream_audio):
            return OutputCommit.NOT_SENT
        if getattr(session_ref, "_fatal_error_occurred", False):
            # After an Omni fatal error (1011 / response timeout) the
            # session is doomed; stop feeding it microphone PCM, with
            # rate-limited logging (parity with the legacy streaming.py
            # audio-branch guard).
            now = _asr_facade.time.monotonic()
            if now - getattr(
                self, "last_audio_send_error_time", 0.0
            ) > getattr(self, "audio_error_log_interval", 2.0):
                _asr_facade.logger.warning(
                    "[%s] Omni session fatal error, skipping microphone audio",
                    self.lanlan_name,
                )
                self.last_audio_send_error_time = now
            return OutputCommit.NOT_SENT
        try:
            if isinstance(session_ref, _asr_facade._core_facade.OmniRealtimeClient):
                # Duplex can still own local playback after the provider has
                # closed input. Don't count a rejected frame as delivered.
                if require_output_commit or duplex:
                    written = await stream_audio(
                        pcm16,
                        captured_at=captured_at,
                        raise_on_error=require_output_commit,
                        require_output_commit=True,
                        **({"send_guard": native_send_is_current} if duplex else {}),
                    )
                else:
                    await stream_audio(
                        pcm16,
                        captured_at=captured_at,
                    )
                    written = None
            else:
                await stream_audio(pcm16)
                written = None
            if written is False:
                return OutputCommit.NOT_SENT
            # A socket may retire during send(), even before its client
            # advances the connection generation. Never retry that frame.
            if not native_send_is_current() or (duplex_owner is not None and not duplex_owner.current()):
                return OutputCommit.UNKNOWN
            if require_output_commit and written is None:
                if delivery is not None:
                    delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.LOCAL_ACCEPTED)
                return OutputCommit.LOCAL_ACCEPTED
            self._record_omni_microphone_audio(len(pcm16))
            if delivery is not None:
                delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.TRANSPORT_WRITTEN)
                delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.TRANSPORT_OWNED)
            return OutputCommit.TRANSPORT_WRITTEN
        except asyncio.CancelledError:
            raise
        except web_exceptions.ConnectionClosedOK:
            activation_factory = getattr(
                self, "_voice_session_activation_factory", None
            )
            if (
                native_send_is_current()
                and (
                    activation_factory is None
                    or getattr(activation_factory, "enforce", True)
                )
            ):
                self.session_closed_by_server = True
            return OutputCommit.UNKNOWN
        except (web_exceptions.ConnectionClosed, AttributeError) as exc:
            if not native_send_is_current():
                return OutputCommit.UNKNOWN
            self.session_closed_by_server = True
            now = _asr_facade.time.monotonic()
            if now - getattr(self, "last_audio_send_error_time", 0.0) > getattr(
                self, "audio_error_log_interval", 2.0
            ):
                _asr_facade.logger.warning(
                    "[%s] Omni native microphone connection closed: %s",
                    self.lanlan_name,
                    exc,
                )
                self.last_audio_send_error_time = now
            return OutputCommit.UNKNOWN
        except Exception as exc:
            if not native_send_is_current():
                return OutputCommit.UNKNOWN
            message = str(exc).lower()
            if "no close frame" in message or "connection closed" in message:
                self.session_closed_by_server = True
            now = _asr_facade.time.monotonic()
            if now - getattr(self, "last_audio_send_error_time", 0.0) > getattr(
                self, "audio_error_log_interval", 2.0
            ):
                _asr_facade.logger.error(
                    "[%s] Omni native microphone routing failed: %s",
                    self.lanlan_name,
                    exc,
                )
                self.last_audio_send_error_time = now
            return OutputCommit.UNKNOWN
    if route_mode != "independent":
        self._set_microphone_route("blocked")
        await self._maybe_signal_blocked_text_mode_microphone()
        return OutputCommit.NOT_SENT
    token = ingress_token or self._capture_ingress_token()
    if not self._ingress_token_matches(token):
        return OutputCommit.NOT_SENT
    route_mode = self._asr_route_mode
    voice_transition_generation = self._voice_input_transition_generation
    route_operation_generation = self._asr_route_operation_generation
    provider = self._independent_asr_provider
    owner = self._voice_lease_owner
    submit_options = (
        {"preserve_prefix": preserve_prefix} if preserve_prefix is not None else {}
    )
    result = await self._asr_runtime.submit(
        ProcessedVoiceFrame(
            pcm16=pcm16,
            sample_rate_hz=sample_rate_hz,
            speech_probability=speech_probability,
            rnnoise_available=bool(rnnoise_available),
            rnnoise_evidence=rnnoise_evidence,
            delivery=delivery,
        ),
        ingress_token=token,
        **submit_options,
    )
    submit_is_current = bool(
        token == self._capture_ingress_token()
        and route_mode == "independent"
        and self._asr_route_mode == "independent"
        and (route_operation_generation == self._asr_route_operation_generation)
        and (voice_transition_generation == self._voice_input_transition_generation)
        and owner == self._voice_lease_owner
        and self._voice_input_accepts_pcm()
        and self._independent_asr_provider == provider
    )
    if not submit_is_current:
        return OutputCommit.UNKNOWN
    if result.status is AsrSubmitStatus.UNAVAILABLE:
        self._set_microphone_route("blocked")
        self._clear_audio_stream_queue("independent_asr_unavailable")
        self.hot_swap_audio_cache.clear()
        return OutputCommit.NOT_SENT
    if result.status is AsrSubmitStatus.STALE:
        return OutputCommit.NOT_SENT
    return OutputCommit.LOCAL_ACCEPTED


def _record_omni_microphone_audio(self, byte_count: int) -> None:
    byte_count = int(byte_count)
    if byte_count <= 0:
        return
    if self._asr_route_mode != "native":
        raise RuntimeError("OMNI_MICROPHONE_ROUTE_FORBIDDEN")
    self._omni_mic_audio_bytes += byte_count


def _invalidate_voice_pcm_sync(
    self,
    reason: str,
    *,
    keep_turns: Collection[VoiceTurnToken] = (),
) -> None:
    from . import asr_runtime as _asr_facade

    correction = self._current_wake_name_correction()
    if correction is not None and correction.turn_token in keep_turns:
        # The activation may close, but this pinned final still owns its
        # one-shot correction. Never transfer it to the next turn.
        correction.preserved_final = True
    else:
        self._wake_name_correction = None
    self._voice_input_registry.invalidate_utterance(
        reason=reason, keep=keep_turns,
    )
    self._clear_audio_stream_queue(reason)
    self.hot_swap_audio_cache.clear()
    self._native_activation_idle_reconnect_identity = None
    self._voice_activation_pending_capture.clear()
    ticket = self._voice_activation_handoff
    if ticket is not None:
        ticket.consumed = True
        self._voice_activation_handoff = None
        if ticket.watchdog is not None:
            ticket.watchdog.cancel()
    self._voice_activation_bound_session = None
    self._voice_activation_session_anchor = None
    self._voice_activation_native_output_identity = None
    self._voice_activation_delivery_revision += 1
    activation_runtime = self._voice_session_activation_runtime
    if activation_runtime is not None:
        self._voice_session_activation_runtime = None
        self._voice_session_activation_permission_revision += 1
        self._voice_session_activation_sequence = 0
        self._voice_session_activation_sample_cursor = 0
        self._voice_session_activation_status = None
        _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            activation_runtime.close(),
            name=f"voice-session-activation-invalidate-{reason}",
        )
    prefix_entry = getattr(self, "_voice_activation_delivery_prefix", None)
    if prefix_entry is not None:
        self._revoke_voice_activation_prefix(
            prefix_entry[0], reason, notify_failure=False,
        )


async def _apply_voice_lease_state(
    self,
    *,
    owner: str,
    hard_muted: bool,
    focus_suppressed: bool,
    reason: str,
    force_abort: bool,
) -> None:
    from . import asr_runtime as _asr_facade

    self._ensure_asr_runtime_state()
    self._voice_input_transition_generation += 1
    transition_snapshot = self._voice_input_transition_generation
    previous = (
        self._voice_lease_owner,
        self._voice_lease_hard_muted,
        self._voice_lease_focus_suppressed,
    )
    self._voice_lease_owner = owner
    self._voice_lease_hard_muted = hard_muted
    self._voice_lease_focus_suppressed = focus_suppressed
    previous_owner = previous[0]
    if owner != previous_owner:
        if owner == "game":
            self._voice_input_registry.activate(
                self._game_voice_input_registration.handle,
            )
        elif owner == "core":
            self._voice_input_registry.activate(
                self._core_chat_voice_input_registration.handle,
            )
    reasons: set[str] = set()
    if owner == "none":
        reasons.add("owner_none")
    elif (
        owner == "game"
        and not self._voice_input_registry.active_accepts_input
    ):
        reasons.add("game")
    if hard_muted:
        reasons.add("hard_mute")
    if focus_suppressed:
        reasons.add("focus")
    self._voice_input_suppression_reasons = reasons
    self._voice_input_suppressed = bool(reasons)
    current = (owner, hard_muted, focus_suppressed)
    if previous != current and (
        owner != "core" or hard_muted or focus_suppressed
    ):
        self._invalidate_active_session_interception_now(
            f"voice_lease_{reason}", recoverable=True,
        )
    self._invalidate_voice_pcm_sync(reason)
    if (
        owner == "core"
        and not hard_muted
        and not focus_suppressed
        and (previous[1] or previous[2])
        and reason in {"hard_unmute", "focus_resume", "lease_sync"}
        and self._asr_route_mode == "independent"
        and self._voice_input_transition_generation == transition_snapshot
        and self._voice_lease_owner == "core"
        and not self._voice_lease_hard_muted
        and not self._voice_lease_focus_suppressed
    ):
        _asr_facade.logger.info(
            "[voice-recovery] unmute_requested owner=%s route=%s "
            "lease_generation=%s route_generation=%s session_epoch=%s",
            owner,
            self._asr_route_mode,
            self._voice_lease_generation,
            self._microphone_route_generation,
            getattr(self._asr_runtime, "_asr_session_epoch", -1),
        )
    should_abort = (
        force_abort or self._voice_lease_requires_abort or previous != current
    )
    self._voice_lease_requires_abort = False
    if owner == "game" and not self._voice_input_registry.active_accepts_input:
        await self._asr_runtime.suspend(reason)
        await self._voice_input_registry.wait_idle()
    elif reason == "game_release":
        if should_abort:
            route_operation_snapshot = self._asr_route_operation_generation
            await self._asr_runtime.abort(reason)
            await self._voice_input_registry.wait_idle()
            if (
                self._asr_route_operation_generation != route_operation_snapshot
                or self._voice_lease_owner != "core"
            ):
                return
        if self._voice_lease_owner != "core":
            return
        # Resume the lifecycle even while hard-muted or focus-suppressed:
        # those states gate PCM at ingress, and no later unmute path calls
        # resume, so skipping here would leave the runtime SUSPENDED for
        # the rest of the session.
        await self._asr_runtime.resume(reason)
    elif should_abort:
        await self._asr_runtime.abort(reason)
        await self._voice_input_registry.wait_idle()
        # Hard mute deliberately aborts the old transport.  The matching
        # unmute transition must explicitly resume the independent ASR
        # lifecycle; otherwise the frontend remains in recovery forever
        # because no new transport can emit a ready status.
        if (
            owner == "core"
            and not hard_muted
            and not focus_suppressed
            and (previous[1] or previous[2])
            and reason in {"hard_unmute", "focus_resume", "lease_sync"}
            and self._asr_route_mode == "independent"
            and self._voice_input_transition_generation == transition_snapshot
            and self._voice_lease_owner == "core"
            and not self._voice_lease_hard_muted
            and not self._voice_lease_focus_suppressed
        ):
            _asr_facade.logger.info("[voice-recovery] restart_requested reason=%s lease_generation=%s", reason, self._voice_lease_generation)
            restart = getattr(self._asr_runtime, "_ensure_transport_restart_task", None)
            if callable(restart):
                restart()


async def _suspend_independent_voice_input_for_game(self) -> None:
    await self._apply_voice_lease_state(
        owner="game",
        hard_muted=self._voice_lease_hard_muted,
        focus_suppressed=self._voice_lease_focus_suppressed,
        reason="game_takeover",
        force_abort=True,
    )


async def _resume_independent_voice_input_after_game(self) -> None:
    await self._apply_voice_lease_state(
        owner="core",
        hard_muted=self._voice_lease_hard_muted,
        focus_suppressed=self._voice_lease_focus_suppressed,
        reason="game_release",
        force_abort=False,
    )


async def _handle_voice_input_control(
    self,
    event: str,
    lease_generation: int,
    *,
    owner: str | None = None,
    hard_muted: bool | None = None,
    focus_suppressed: bool | None = None,
) -> bool:
    self._ensure_asr_runtime_state()
    self._voice_lease_control_seen = True
    try:
        generation = int(lease_generation)
    except (TypeError, ValueError):
        return False
    if generation <= self._voice_lease_generation:
        return False
    normalized_event = str(event or "").strip().lower()
    if normalized_event not in {
        "capture_end",
        "lease_sync",
        "hard_mute",
        "hard_unmute",
        "focus_suppress",
        "focus_resume",
        "game_takeover",
        "game_release",
    }:
        return False
    if normalized_event == "capture_end":
        return await self._finish_normal_microphone_capture()
    self._normal_capture_end_owner = None
    if normalized_event == "lease_sync":
        normalized_owner = str(owner or "").strip().lower()
        if normalized_owner not in {"none", "core", "game"}:
            return False
        if not isinstance(hard_muted, bool) or not isinstance(
            focus_suppressed,
            bool,
        ):
            return False
        next_owner = normalized_owner
        next_hard_muted = hard_muted
        next_focus_suppressed = focus_suppressed
    else:
        next_owner = self._voice_lease_owner
        next_hard_muted = self._voice_lease_hard_muted
        next_focus_suppressed = self._voice_lease_focus_suppressed
        if normalized_event == "hard_mute":
            next_hard_muted = True
        elif normalized_event == "hard_unmute":
            next_hard_muted = False
        elif normalized_event == "focus_suppress":
            next_focus_suppressed = True
        elif normalized_event == "focus_resume":
            next_focus_suppressed = False
        elif normalized_event == "game_takeover":
            next_owner = "game"
        elif normalized_event == "game_release":
            next_owner = "core"
    self._voice_lease_generation = generation
    self._voice_lease_synchronized = True
    await self._apply_voice_lease_state(
        owner=next_owner,
        hard_muted=next_hard_muted,
        focus_suppressed=next_focus_suppressed,
        reason=normalized_event,
        force_abort=True,
    )
    return True
