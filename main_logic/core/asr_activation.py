"""Core ASR voice-identity interception and voice-session activation helpers.

Owner submodule for ``main_logic.core.asr_runtime`` (outside the mixin MRO).
Patched symbols on ``asr_runtime`` and ``main_logic.core`` are resolved lazily
via function-local ``from . import asr_runtime as _asr_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import asyncio
import json
from dataclasses import replace
from main_logic.asr_client import VoiceIdentityActivationResult
from main_logic.voice_input.activation import (
    ActivationDecision,
    ActivationGeneration,
    ActivationState,
    OutputCommit,
    OutputOrigin,
)
from main_logic.voice_input.wake_word.transcript import _WakeNameCorrection
from main_logic.voice_turn.contracts import PreserveUnsentPrefix
from main_logic.voice_input.activation.wiring import VoiceSessionActivationRouteContext
from main_logic.voice_input.interception import (
    InterceptionDecision,
    InterceptionInstallationState,
    InterceptionResult,
    InterceptionOutputKind,
    InterceptionDeliveryReceipt,
    InterceptionDeliveryStage,
)
from main_logic.voice_turn.audio_delivery import (
    AudioDeliveryTag,
    AudioDeliverySpan,
    observe_delivery_spans,
    notify_delivery_observers,
)

if TYPE_CHECKING:
    from typing import Any, Literal
    from main_logic.asr_client.runtime import SpeakerShadowFactory
    from main_logic.voice_input.activation import AudioFrame
    from main_logic.voice_turn.contracts import VoiceIngressToken
    from main_logic.voice_input.activation.wiring import (
        VoiceSessionActivationFactory,
        VoiceSessionActivationRuntime,
    )
    from main_logic.voice_input.interception import (
        ActiveSessionInterceptionBridge,
        ActiveSessionInterceptionFactory,
        InterceptionInstallation,
    )
    from .asr_runtime import _VoiceActivationHandoff


async def _handle_voice_identity_control(self, message: dict, *, connection_id: str) -> dict:
    from . import asr_runtime as _asr_facade

    self._ensure_asr_runtime_state()
    return await _asr_facade.VoiceReadinessControl.handle(self, message, connection_id=connection_id)


async def set_voice_input_suppressed(
    self,
    reason: str,
    *,
    suppressed: bool,
) -> None:
    """Apply an application-level PCM gate without becoming a consumer."""

    normalized = str(reason or "").strip()
    if not normalized:
        raise ValueError("suppression reason must be non-empty")
    if type(suppressed) is not bool:
        raise TypeError("suppressed must be bool")
    reasons = getattr(self, "_voice_input_external_suppressions", None)
    if reasons is None:
        reasons = set()
        self._voice_input_external_suppressions = reasons
    changed = False
    if suppressed:
        if normalized not in reasons:
            reasons.add(normalized)
            changed = True
    elif normalized in reasons:
        reasons.discard(normalized)
        changed = True
    if not changed:
        return
    self._invalidate_voice_pcm_sync(normalized)
    if suppressed:
        if getattr(self, "_asr_route_mode", "blocked") == "native":
            await self._reset_native_audio_turn(normalized)
        else:
            await self._abort_independent_asr(normalized)


async def set_speaker_verifier_factory(
    self,
    factory: SpeakerShadowFactory | None,
    *,
    activation_generation: str,
) -> bool | VoiceIdentityActivationResult:
    """Update future and active independent-ASR speaker verification."""

    try:
        updated = await self._asr_runtime.set_speaker_verifier_factory(
            factory,
            activation_generation=activation_generation,
        )
    except asyncio.CancelledError:
        if factory is None:
            self._speaker_shadow_factory = None
        raise
    if updated or factory is None:
        self._speaker_shadow_factory = factory
    if updated:
        if (
            factory is not None
            and getattr(self, "_asr_route_mode", "blocked") != "independent"
        ):
            return VoiceIdentityActivationResult.UNSUPPORTED_ASR_ROUTE
        return VoiceIdentityActivationResult.READY
    close = getattr(factory, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass
    return False


async def set_active_session_interception_factory(
    self,
    factory: ActiveSessionInterceptionFactory | None,
    *,
    interception_required: bool = True,
    installation: InterceptionInstallation | None = None,
) -> bool:
    """Install the fail-closed ACTIVE-session PCM interception bridge.

    The factory is deliberately separate from Owner activation and from
    endpointing's advisory speaker shadow.  A configured bridge is the
    only path that may release ACTIVE PCM to either ASR route.  Replacing
    it retires the previous session runtime before the new factory can
    observe audio.
    """

    if type(interception_required) is not bool:
        raise TypeError("interception_required must be bool")
    revision = self._begin_active_session_interception_retirement("factory_replaced", required=True)
    self._active_session_interception_installation = installation
    if not await self._wait_active_session_interception_retirement():
        return False
    if revision != self._active_session_interception_revision:
        return False
    self._active_session_interception_required = interception_required
    if factory is None:
        if installation is not None:
            installation.state = InterceptionInstallationState.INSTALLED
        return True
    try:
        from . import asr_runtime as _asr_facade

        self._active_session_interception_bridge = _asr_facade.ActiveSessionInterceptionBridge(
            factory,
            required=interception_required,
            # Once ASR delivery owns a capture, failures end that capture;
            # only its lifecycle owner may authorize another generation.
            terminal_on_unavailable=True,
        )
    except Exception:
        self._active_session_interception_required = True
        return False
    if installation is not None:
        installation.state = InterceptionInstallationState.INSTALLED
    return True


def require_active_session_interception(self) -> int:
    """Synchronously revoke the current interception authority.

    App lifecycle code calls this before replacing profile/model
    authority.  Clearing the bridge and setting the policy bit happen
    before the next audio frame can be accepted; retirement of the old
    session runtime is scheduled separately and therefore cannot reopen
    the raw outlet while an async close is pending.
    """

    self._ensure_asr_runtime_state()
    self._active_session_interception_policy_revision += 1
    return self._begin_active_session_interception_retirement("authority_revoked", required=True)


def active_session_interception_policy_token(self) -> int:
    """Read the explicit revocation fence, separate from runtime retirement.

    Bridge replacement and temporary route invalidation do not grant or
    revoke application authority. Both synchronous authority-require
    interfaces advance this token before they revoke output.
    """
    self._ensure_asr_runtime_state()
    return self._active_session_interception_policy_revision


async def _intercept_active_session_frame(
    self,
    frame: AudioFrame,
    generation: ActivationGeneration,
    context: VoiceSessionActivationRouteContext,
) -> InterceptionResult | None:
    """Return the model's explicit result for the common ASR outlet.

    ``None`` means required interception has no installed bridge. Disabled
    interception wraps original PCM in a legacy KEEP result. With a bridge,
    preserve its events and decision; unavailable models never fall back
    to the original mixed input.
    """

    bridge = self._active_session_interception_bridge
    if bridge is None:
        if self._active_session_interception_required:
            return None
        return InterceptionResult(InterceptionDecision.KEEP, pcm16=frame.pcm)
    if (self._asr_route_mode != "independent"
            or not self._asr_runtime.supports_interception_delivery):
        # Ordinary native input remains available without interception.
        # Reject unsupported routes before model output or local admission;
        # session.stream_audio keeps its independent dispatch-time guard.
        await bridge.retire("interception_delivery_unsupported")
        return InterceptionResult(
            InterceptionDecision.UNAVAILABLE, reason="interception_delivery_unsupported",
        )
    result = await bridge.process(
        frame.pcm,
        sample_rate_hz=frame.sample_rate,
        generation=generation,
        ingress_token=context.ingress_token,
        # A current activation lease can replay bounded, already captured
        # audio. Its processing budget starts at interception admission;
        # capture age still applies to live input. Keep original capture
        # metadata on frame/context for ordering and the downstream turn.
        captured_at=(
            None if frame.output_origin is OutputOrigin.REPLAY
            else context.captured_at
        ),
    )
    return result


def require_voice_session_activation(
    self,
    *,
    activation_generation: str,
) -> int:
    """Synchronously close microphone output while authority is replaced.

    This operation only tightens the common PCM gate.  It deliberately has
    no await so a newer required policy can invalidate an older factory
    replacement even while that replacement is waiting on a session lock.
    Reopening the route remains the responsibility of the serialized async
    setter below.
    """
    from . import asr_runtime as _asr_facade


    if type(activation_generation) is not str or not activation_generation.strip():
        raise ValueError("activation_generation must be a non-empty string")
    self._ensure_asr_runtime_state()
    previous_factory = self._voice_session_activation_factory
    self._voice_session_activation_degraded = True
    self._voice_session_activation_required = True
    self._voice_session_activation_factory = None
    self._voice_session_activation_authority_generation = activation_generation
    self._voice_session_activation_policy_revision += 1
    self._voice_session_activation_profile_revision += 1
    self._voice_session_activation_permission_revision += 1
    self._voice_session_activation_sequence = 0
    self._voice_session_activation_sample_cursor = 0
    self._voice_session_activation_status = None
    self._active_session_interception_policy_revision += 1
    self._invalidate_active_session_interception_now(
        "voice_session_activation_authority_revoke"
    )
    self._invalidate_voice_pcm_sync("voice_session_activation_authority_revoke")
    if previous_factory is not None:
        try:
            previous_factory.close()
        except Exception:
            _asr_facade.logger.warning(
                "[%s] revoked voice-session activation factory close failed",
                self.lanlan_name,
            )
    return self._voice_session_activation_policy_revision


def voice_session_activation_policy_token(self) -> int:
    """Return the synchronous fence required by an async authority write."""

    self._ensure_asr_runtime_state()
    return self._voice_session_activation_policy_revision


async def set_voice_session_activation_factory(
    self,
    factory: VoiceSessionActivationFactory | None,
    *,
    activation_generation: str,
    activation_required: bool = False,
    expected_policy_revision: int | None = None,
) -> VoiceIdentityActivationResult:
    """Replace the Owner activation authority for future microphone PCM."""
    from . import asr_runtime as _asr_facade


    if type(activation_generation) is not str or not activation_generation.strip():
        raise ValueError("activation_generation must be a non-empty string")
    if type(activation_required) is not bool:
        raise TypeError("activation_required must be bool")
    if expected_policy_revision is not None and (
        type(expected_policy_revision) is not int or expected_policy_revision < 0
    ):
        raise TypeError("expected_policy_revision must be a non-negative int or None")
    if factory is not None and (
        getattr(factory, "activation_generation", None) != activation_generation
    ):
        raise ValueError("activation factory generation does not match authority")
    self._ensure_asr_runtime_state()
    policy_revision = (
        self._voice_session_activation_policy_revision
        if expected_policy_revision is None
        else expected_policy_revision
    )
    session_swap_lock = self._core_voice_session_swap_lock
    try:
        await asyncio.wait_for(
            session_swap_lock.acquire(),
            timeout=self._core_voice_session_swap_barrier_timeout_s,
        )
    except asyncio.TimeoutError:
        _asr_facade.logger.warning(
            "[%s] voice-session activation authority replacement timed out "
            "waiting for the Core session barrier",
            self.lanlan_name,
        )
        return VoiceIdentityActivationResult.RUNTIME_DEGRADED
    try:
        if policy_revision != self._voice_session_activation_policy_revision:
            return VoiceIdentityActivationResult.RUNTIME_DEGRADED
        if (
            factory is self._voice_session_activation_factory
            and activation_generation
            == self._voice_session_activation_authority_generation
            and activation_required
            is self._voice_session_activation_required
            and not self._voice_session_activation_degraded
        ):
            return VoiceIdentityActivationResult.READY
        if self._speaker_shadow_factory is not None:
            # The component revokes its old logical authority before it
            # awaits detector replacement. Close the common PCM gate for
            # that entire transaction so no frame can slip through the
            # factory-none branch while neither verifier is authoritative.
            self._voice_session_activation_degraded = True
            try:
                detached = await self._asr_runtime.set_speaker_verifier_factory(
                    None,
                    activation_generation=activation_generation,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            if policy_revision != self._voice_session_activation_policy_revision:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            if not detached:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            self._speaker_shadow_factory = None
        async with self._voice_session_activation_lock:
            if policy_revision != self._voice_session_activation_policy_revision:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            retired_generation = (
                self._capture_voice_session_activation_generation()
            )
            retired_idle_identity = (
                self._native_activation_idle_reconnect_identity
            )
            session_ref = getattr(self, "session", None)
            connection_generation = getattr(
                session_ref,
                "_connection_generation",
                None,
            )
            previous_factory = self._voice_session_activation_factory
            previous_runtime = self._voice_session_activation_runtime
            self._voice_session_activation_factory = factory
            self._voice_session_activation_required = activation_required
            self._voice_session_activation_authority_generation = (
                activation_generation
                if factory is not None or activation_required
                else ""
            )
            self._voice_session_activation_runtime = None
            self._voice_session_activation_profile_revision += 1
            self._voice_session_activation_permission_revision += 1
            self._voice_session_activation_sequence = 0
            self._voice_session_activation_sample_cursor = 0
            self._voice_session_activation_degraded = False
            self._voice_session_activation_status = None
            if (
                getattr(self, "session_closed_by_server", False)
                and self.session is session_ref
                and retired_idle_identity
                == (retired_generation, connection_generation)
            ):
                self._native_activation_idle_reconnect_identity = (
                    self._capture_voice_session_activation_generation(),
                    connection_generation,
                )
            else:
                self._native_activation_idle_reconnect_identity = None
            prefix_entry = getattr(self, "_voice_activation_delivery_prefix", None)
            if prefix_entry is not None:
                self._revoke_voice_activation_prefix(
                    prefix_entry[0], "voice_session_activation_factory_replaced",
                    notify_failure=False,
                )
            prefix_cleanup = getattr(self, "_voice_activation_prefix_cleanup", None)
            if (prefix_cleanup is not None and prefix_cleanup[1].done()
                    and not prefix_cleanup[1].cancelled()
                    and prefix_cleanup[1].exception() is None
                    and prefix_cleanup[1].result() is None):
                # An existing authoritative abort already superseded the
                # scheduled quiet close; it owns recovery and its own fences.
                self._voice_activation_prefix_cleanup = None
                prefix_cleanup = None
            if prefix_cleanup is not None:
                self._voice_session_activation_degraded = True
                reopen_profile_revision = self._voice_session_activation_profile_revision
                reopen_permission_revision = self._voice_session_activation_permission_revision
                reopen_core_identity = self._capture_core_asr_operation_identity()
    finally:
        session_swap_lock.release()
    if previous_factory is not None and previous_factory is not factory:
        try:
            previous_factory.close()
        except Exception:
            _asr_facade.logger.warning(
                "[%s] retired voice-session activation factory close failed",
                self.lanlan_name,
            )
    if previous_runtime is not None:
        _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            previous_runtime.close(),
            name="voice-session-activation-retire",
        )
    if prefix_cleanup is not None:
        receiver, cleanup_task = prefix_cleanup
        try:
            async with asyncio.timeout(2.0):
                retired = await asyncio.shield(cleanup_task)
        except TimeoutError:
            return VoiceIdentityActivationResult.RUNTIME_DEGRADED
        current_core_identity = self._capture_core_asr_operation_identity()
        expected_core_identity = (
            *reopen_core_identity[:8],
            replace(reopen_core_identity[8],
                    audio_generation=(retired.audio_generation if retired else -1)),
            *reopen_core_identity[9:],
        )
        if (
            retired is None or self._asr_runtime is not receiver
            or not receiver._runtime_identity_matches(retired)
            or self._voice_activation_prefix_cleanup is not prefix_cleanup
            or self._voice_session_activation_policy_revision != policy_revision
            or self._voice_session_activation_factory is not factory
            or self._voice_session_activation_profile_revision != reopen_profile_revision
            or self._voice_session_activation_permission_revision != reopen_permission_revision
            or current_core_identity != expected_core_identity
            or receiver._asr_session is not None
        ):
            return VoiceIdentityActivationResult.RUNTIME_DEGRADED
        if factory is not None or not activation_required:
            self._voice_session_activation_degraded = False
            self._voice_activation_prefix_cleanup = None
    return VoiceIdentityActivationResult.READY


def _capture_voice_session_activation_generation(
    self,
) -> ActivationGeneration:
    ingress = self._capture_ingress_token()
    session = getattr(self, "session", None)
    bound = self._voice_activation_bound_session
    anchor = id(session)
    ticket = self._voice_activation_handoff
    # Arbitrary replacement still retires authority. Only an explicit,
    # current handoff can preserve the local identity across promotion.
    if session is bound:
        anchor = self._voice_activation_session_anchor or id(session)
    elif (
        ticket is not None
        and not ticket.consumed
        and session is ticket.target_session
        and bound is ticket.source_session
        and self._voice_activation_handoff_context() == ticket.context
        and asyncio.get_running_loop().time() < ticket.deadline
    ):
        anchor = self._voice_activation_session_anchor or id(bound)
    return ActivationGeneration(
        session_id=(
            f"{self._voice_lease_connection_id}:"
            f"{anchor}:"
            f"{ingress.session_epoch}:{ingress.audio_generation}:"
            f"{self._voice_lease_generation}:"
            f"{self._voice_session_activation_policy_revision}:"
            f"{id(self._voice_input_audio_pipeline)}"
        ),
        microphone=self._audio_stream_epoch,
        route=self._microphone_route_generation,
        profile=self._voice_session_activation_profile_revision,
        permission=self._voice_session_activation_permission_revision,
        input_owner=self._voice_lease_owner,
    )


def _voice_activation_handoff_context(self) -> tuple[object, ...]:
    return (
        self._capture_ingress_token(),
        self._audio_stream_epoch,
        self._voice_lease_owner,
        self._voice_lease_hard_muted,
        self._voice_lease_focus_suppressed,
        self._voice_session_activation_factory,
        self._voice_session_activation_policy_revision,
        self._voice_session_activation_profile_revision,
        self._voice_session_activation_permission_revision,
        self._voice_input_audio_pipeline,
        self._asr_route_mode,
        self._asr_route_operation_generation,
        self._independent_asr_provider,
    )


def _voice_activation_handoff_is_current(
    self, ticket: _VoiceActivationHandoff, *, allow_promoted: bool = False
) -> bool:
    from . import asr_runtime as _asr_facade

    if not isinstance(ticket, _asr_facade._VoiceActivationHandoff):
        return False
    session = getattr(self, "session", None)
    return bool(
        self._voice_activation_handoff is ticket
        and not ticket.consumed
        and asyncio.get_running_loop().time() < ticket.deadline
        and self._voice_session_activation_runtime is ticket.runtime
        and self._voice_activation_handoff_context() == ticket.context
        and self._voice_input_accepts_pcm()
        and (
            session is ticket.source_session
            or (allow_promoted and session is ticket.target_session)
        )
    )


async def _begin_voice_activation_handoff(
    self, target_session: object
) -> _VoiceActivationHandoff | Literal[False] | None:
    from . import asr_runtime as _asr_facade

    if self._voice_session_activation_factory is None:
        return None
    runtime = self._voice_session_activation_runtime
    if runtime is None or runtime.state in {
        ActivationState.UNAVAILABLE,
        ActivationState.CLOSED,
        ActivationState.DISABLED,
    }:
        # There is no live grant or output to carry. Normal lifecycle may
        # still replace its connection; it must not manufacture ACTIVE.
        return None
    source = getattr(self, "session", None)
    if (
        source is None
        or target_session is None
        or source is target_session
        or self._voice_activation_handoff is not None
        or self._voice_session_activation_degraded
        or not self._voice_input_accepts_pcm()
        or runtime.generation != self._capture_voice_session_activation_generation()
    ):
        return False
    if self._asr_route_mode == "native":
        boundary = getattr(source, "can_handoff_voice_input", None)
        if not callable(boundary) or boundary() is not True:
            return False
        if (
            runtime.state is ActivationState.REPLAYING
            and runtime.pending_output_bytes
        ):
            return False
    ticket = _asr_facade._VoiceActivationHandoff(
        source_session=source,
        target_session=target_session,
        generation=runtime.generation,
        runtime=runtime,
        deadline=asyncio.get_running_loop().time() + 5.0,
        context=self._voice_activation_handoff_context(),
        sequence=self._hot_swap_ingress_sequence,
    )
    self._voice_activation_handoff = ticket
    try:
        paused = await runtime.pause_output(ticket, deadline=ticket.deadline)
        ticket.settled = paused
        if not paused or not self._voice_activation_handoff_is_current(ticket):
            await self._abort_voice_activation_handoff(
                ticket, reason="handoff_not_settled"
            )
            return False
        if (
            self._asr_route_mode == "native"
            and source.can_handoff_voice_input() is not True
        ):
            await self._abort_voice_activation_handoff(
                ticket, reason="native_input_open"
            )
            return False
        ticket.watchdog = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            self._expire_voice_activation_handoff(ticket),
            name="voice-activation-handoff-deadline",
        )
        _asr_facade.logger.info(
            "Voice activation handoff begin sequence=%d source=%s target=%s "
            "route=%s state=%s idle_deadline=%s pending_bytes=%d",
            ticket.sequence,
            id(source),
            id(target_session),
            self._asr_route_mode,
            runtime.state.value,
            runtime.idle_deadline,
            runtime.pending_output_bytes,
        )
        return ticket
    except BaseException:
        await self._abort_voice_activation_handoff(
            ticket, reason="handoff_begin_failed"
        )
        raise


async def _expire_voice_activation_handoff(
    self, ticket: _VoiceActivationHandoff
) -> None:
    await asyncio.sleep(
        max(0.0, ticket.deadline - asyncio.get_running_loop().time())
    )
    await self._abort_voice_activation_handoff(ticket, reason="handoff_timeout")


def _mark_voice_activation_handoff_irreversible(
    self, ticket: _VoiceActivationHandoff
) -> bool:
    if not self._voice_activation_handoff_is_current(ticket) or not ticket.settled:
        return False
    ticket.irreversible = True
    return True


async def _commit_voice_activation_handoff(
    self, ticket: _VoiceActivationHandoff
) -> bool:
    from . import asr_runtime as _asr_facade

    if (
        not self._voice_activation_handoff_is_current(ticket, allow_promoted=True)
        or self.session is not ticket.target_session
        or not ticket.settled
        or ticket.runtime.state
        in {ActivationState.UNAVAILABLE, ActivationState.CLOSED}
    ):
        await self._abort_voice_activation_handoff(
            ticket, reason="handoff_commit_rejected"
        )
        return False
    # Install the approved transport binding before resuming its writer.
    # The local anchor, scorer, capture sequence and idle clock survive.
    self._voice_activation_bound_session = ticket.target_session
    self._voice_activation_delivery_revision += 1
    self._preserve_wake_name_correction_after_delivery_revision()
    try:
        resumed = await ticket.runtime.resume_output(ticket)
    except BaseException:
        await self._abort_voice_activation_handoff(
            ticket, reason="handoff_resume_failed"
        )
        raise
    if not resumed or not self._voice_activation_handoff_is_current(
        ticket, allow_promoted=True
    ):
        await self._abort_voice_activation_handoff(
            ticket, reason="handoff_resume_stale"
        )
        return False
    ticket.consumed = True
    self._voice_activation_handoff = None
    if ticket.watchdog is not None:
        ticket.watchdog.cancel()
    ticket.runtime.complete_output_handoff(ticket)
    _asr_facade.logger.info(
        "Voice activation handoff complete sequence=%d source=%s target=%s "
        "state=%s resumed=%s idle_deadline=%s pending_bytes=%d",
        ticket.sequence,
        id(ticket.source_session),
        id(ticket.target_session),
        ticket.runtime.state.value,
        resumed,
        ticket.runtime.idle_deadline,
        ticket.runtime.pending_output_bytes,
    )
    return resumed


async def _abort_voice_activation_handoff(
    self, ticket: _VoiceActivationHandoff, *, reason: str
) -> None:
    from . import asr_runtime as _asr_facade

    if self._voice_activation_handoff is not ticket or ticket.consumed:
        return
    can_restore = bool(
        not ticket.irreversible
        and ticket.settled
        and getattr(self, "session", None) is ticket.source_session
        and self._voice_session_activation_runtime is ticket.runtime
        and self._voice_activation_handoff_context() == ticket.context
        and self._voice_input_accepts_pcm()
    )
    ticket.consumed = True
    self._voice_activation_handoff = None
    if (
        ticket.watchdog is not None
        and ticket.watchdog is not asyncio.current_task()
    ):
        ticket.watchdog.cancel()
    if not can_restore and self._voice_session_activation_runtime is ticket.runtime:
        self._voice_session_activation_degraded = True
    # A cancellation of lifecycle cleanup must not strand the sole writer
    # after its owner ticket has been consumed. The tracked operation owns
    # only this runtime, never a replacement read after an await.
    cleanup = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
        self,
        self._settle_voice_activation_abort(
            ticket, restore=can_restore, reason=reason
        ),
        name="voice-activation-handoff-abort",
    )
    await asyncio.shield(cleanup)
    _asr_facade.logger.warning(
        "Voice activation handoff aborted sequence=%d reason=%s restored=%s",
        ticket.sequence,
        reason,
        can_restore,
    )


async def _settle_voice_activation_abort(
    self, ticket: _VoiceActivationHandoff, *, restore: bool, reason: str
) -> None:
    if (
        restore
        and self._voice_session_activation_runtime is ticket.runtime
        and getattr(self, "session", None) is ticket.source_session
        and self._voice_activation_handoff_context() == ticket.context
        and self._voice_input_accepts_pcm()
    ):
        if await ticket.runtime.resume_output(ticket):
            ticket.runtime.complete_output_handoff(ticket)
    else:
        await ticket.runtime.fail_output(ticket, reason)
        if not ticket.settled:
            await self._retire_unsafe_voice_activation_transport(
                ticket, reason=reason
            )


async def _retire_unsafe_voice_activation_transport(
    self, ticket: _VoiceActivationHandoff, *, reason: str
) -> None:
    """An uncertain write cannot leave a reusable partial input behind."""
    from . import asr_runtime as _asr_facade

    if (
        getattr(self, "session", None) is not ticket.source_session
        or self._voice_session_activation_runtime is not ticket.runtime
        or self._voice_activation_handoff_context() != ticket.context
    ):
        return
    if self._asr_route_mode == "native":
        identity = self._voice_activation_native_output_identity
        if (
            identity is None
            or identity[0] != ticket.runtime.generation
            or identity[1] is not ticket.source_session
        ):
            return
        retirement = self._retire_native_voice_activation_session(
            identity[1], connection_generation=identity[2]
        )
        if retirement is not None:
            await asyncio.shield(retirement)
    elif self._asr_route_mode == "independent":
        # abort() revokes the captured ASR transport before its first I/O
        # await; the blocked route also protects activation-disabled input.
        receiver = self._asr_runtime
        self._set_microphone_route("blocked")
        operation_identity = self._capture_core_asr_operation_identity()
        receiver_identity = receiver._capture_runtime_identity()

        async def abort_captured_receiver() -> None:
            if (
                self._asr_runtime is receiver
                and self._capture_core_asr_operation_identity()
                == operation_identity
                and receiver._runtime_identity_matches(receiver_identity)
            ):
                await receiver.abort(reason, cleanup_timeout=1.0)

        abort_task = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            abort_captured_receiver(),
            name="voice-activation-unsafe-independent-abort",
        )
        done, _ = await asyncio.wait({abort_task}, timeout=1.0)
        if not done:
            abort_task.cancel()


def _retire_native_voice_activation_session(
    self, source: object, *, connection_generation: int | None
) -> asyncio.Task[Any] | None:
    """Fence reuse synchronously, then retire only the captured connection."""
    from . import asr_runtime as _asr_facade

    def connection_is_current() -> bool:
        return bool(
            source is not None
            and getattr(self, "session", None) is source
            and getattr(source, "_connection_generation", None) == connection_generation
        )

    if not connection_is_current():
        return None
    retirement = self._voice_activation_native_retirement
    if (
        retirement is not None
        and retirement[0] is source
        and retirement[1] == connection_generation
    ):
        return retirement[2]
    self.session_closed_by_server = True
    # A failed write is never eligible for idle-timeout replay recovery.
    self._native_activation_idle_reconnect_identity = None

    async def retire() -> None:
        if not connection_is_current():
            return
        close = getattr(source, "close", None)
        if callable(close):
            async def close_captured_connection() -> None:
                # Scheduling close is another handoff: a reconnect may win
                # before this task starts running.
                if connection_is_current():
                    await close()

            close_task = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
                self, close_captured_connection(), name="voice-activation-unsafe-native-close"
            )
            done, _ = await asyncio.wait({close_task}, timeout=1.0)
            if not done:
                close_task.cancel()
        recover = getattr(self, "handle_connection_error", None)
        if (
            callable(recover)
            and connection_is_current()
        ):
            # Existing lifecycle recovery owns listener/TTS teardown. Its
            # generation check also rejects a same-object reconnect while
            # the callback is waiting for the manager lock.
            _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                recover(
                    json.dumps({
                        "code": "CHARACTER_DISCONNECTED",
                        "details": {"connection_generation": connection_generation},
                    }),
                    expected_session=source,
                ),
                name="voice-activation-unsafe-native-recovery",
            )

    task = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
        self, retire(), name="voice-activation-unsafe-native-retire"
    )
    self._voice_activation_native_retirement = (source, connection_generation, task)
    return task


def _voice_activation_capture_watermark(self) -> float | None:
    return min(self._voice_activation_pending_capture.values(), default=None)


async def _prepare_voice_session_activation_runtime(
    self,
    runtime: VoiceSessionActivationRuntime,
    generation: ActivationGeneration,
) -> None:
    from . import asr_runtime as _asr_facade

    try:
        await runtime.prepare()
    except asyncio.CancelledError:
        raise
    except Exception:
        _asr_facade.logger.warning(
            "[%s] voice-session activation preparation failed",
            self.lanlan_name,
        )
        try:
            await runtime.mark_unavailable("prepare_failed")
        finally:
            if (
                self._voice_session_activation_runtime is runtime
                and self._capture_voice_session_activation_generation()
                == generation
            ):
                # Detach before close so CLOSED cannot supersede the
                # terminal UNAVAILABLE decision or trigger an immediate
                # retry on the next microphone frame.
                self._voice_session_activation_runtime = None
                self._voice_session_activation_degraded = True
                await runtime.close()
            else:
                await runtime.close()
        return
    if (
        self._voice_session_activation_runtime is not runtime
        or self._capture_voice_session_activation_generation() != generation
    ):
        await runtime.close()


def _on_voice_session_activation_status(
    self,
    generation: ActivationGeneration,
    decision: ActivationDecision,
) -> None:
    from . import asr_runtime as _asr_facade

    if (
        self._voice_session_activation_runtime is None
        or self._capture_voice_session_activation_generation() != generation
    ):
        return
    self._voice_session_activation_degraded = (
        decision.state is ActivationState.UNAVAILABLE
    )
    status = (generation, decision.state, decision.reason)
    if (
        decision.reason == "wake_word_detected"
        and decision.state is ActivationState.REPLAYING
        and self._asr_route_mode == "independent"
        and status != self._voice_session_activation_status
    ):
        self._wake_name_correction = _WakeNameCorrection(
            generation=generation,
            runtime=self._voice_session_activation_runtime,
            delivery_revision=self._voice_activation_delivery_revision,
        )
    elif (
        decision.reason == "owner_confirmed"
        or decision.state not in {ActivationState.REPLAYING, ActivationState.ACTIVE}
    ):
        self._wake_name_correction = None
    if decision.reason in {"owner_confirmed", "wake_word_detected"}:
        self._voice_activation_delivery_batch = (
            getattr(self, "_voice_activation_delivery_batch", 0) + 1
        )
    if decision.state is ActivationState.UNAVAILABLE:
        self._revoke_voice_activation_prefix(generation, decision.reason)
        if self._asr_route_mode == "native" and decision.reason.startswith("output_"):
            # Local output was dropped or its send outcome is unknown.
            # The provider may still own an incomplete utterance; disabling
            # activation must not reopen that same contaminated connection.
            identity = self._voice_activation_native_output_identity
            if identity is not None and identity[0] == generation:
                self._retire_native_voice_activation_session(
                    identity[1], connection_generation=identity[2]
                )
    status = (generation, decision.state, decision.reason)
    if status == self._voice_session_activation_status:
        return
    previous_status = self._voice_session_activation_status
    if previous_status is None or previous_status[:2] != status[:2]:
        log_status = (
            _asr_facade.logger.warning
            if decision.state is ActivationState.UNAVAILABLE
            else _asr_facade.logger.info
        )
        log_status(
            "Voice activation state=%s reason=%s microphone=%s route=%s",
            decision.state.value,
            decision.reason,
            generation.microphone,
            generation.route,
        )
    self._voice_session_activation_status = status
    session = getattr(self, "session", None)
    if (
        decision.state in (ActivationState.WAITING, ActivationState.UNAVAILABLE)
        and getattr(session, "supports_activation_standby", False) is True
        and not session.waiting_for_voice_activation
    ):
        from .live_activation import park_live

        _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            park_live(self, session, generation, self._voice_session_activation_runtime,
                      session._connection_generation),
            name="voice-session-live-standby",
        )
    self._voice_session_activation_status_revision += 1
    status_revision = self._voice_session_activation_status_revision
    _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
        self,
        self._send_voice_session_activation_status(
            generation,
            decision,
            status_revision,
        ),
        name="voice-session-activation-status",
    )


def _revoke_voice_activation_prefix(
    self,
    generation: ActivationGeneration,
    reason: str,
    *,
    notify_failure: bool = True,
) -> None:
    """Stop downstream admission before scheduling asynchronous cleanup."""
    from . import asr_runtime as _asr_facade

    entry = getattr(self, "_voice_activation_delivery_prefix", None)
    if entry is None or entry[0] != generation:
        return
    receiver = self._asr_runtime
    prefix = entry[2]
    session = receiver._asr_session
    write_attempted = getattr(session, "transport_write_attempted", None)
    failure_code = (
        "ASR_INPUT_DELIVERY_UNCERTAIN"
        if session is not None and write_attempted is not False
        else "ASR_INPUT_DELIVERY_FAILED"
    )
    if not receiver.invalidate_protected_prefix(prefix, stop=notify_failure):
        return
    if notify_failure:
        self._set_microphone_route("blocked")
    operation_identity = self._capture_core_asr_operation_identity()
    expected_operation_identity = operation_identity
    receiver_identity = receiver._capture_runtime_identity()
    source_runtime = self._voice_session_activation_runtime

    def still_current() -> bool:
        return (
            self._asr_runtime is receiver
            and self._voice_session_activation_runtime is source_runtime
            and self._capture_core_asr_operation_identity() == expected_operation_identity
        )

    async def finish_revoke() -> Any:
        nonlocal expected_operation_identity
        if not still_current() or not receiver._runtime_identity_matches(
            receiver_identity
        ):
            return None
        # Our abort advances the receiver's audio generation once. Rebase
        # only that expected mutation; every external authority stays fenced.
        ingress = _asr_facade.AsrRuntimeMixin._core_asr_identity_ingress_token(operation_identity)
        expected_operation_identity = (
            *operation_identity[:8],
            replace(ingress, audio_generation=ingress.audio_generation + 1),
            *operation_identity[9:],
        )
        await receiver.abort(reason, cleanup_timeout=1.0)
        owned_after_abort = (
            still_current()
            and receiver._asr_start_generation == receiver_identity.start_generation + 1
            and receiver._asr_lifecycle is receiver_identity.lifecycle
            and receiver._asr_detector is receiver_identity.detector
            and receiver._asr_session is None
        )
        if notify_failure and owned_after_abort:
            await self._send_voice_control_status(
                json.dumps({"code": failure_code}),
                still_current=still_current,
            )
        return receiver._capture_runtime_identity() if owned_after_abort else None

    cleanup = _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
        self,
        finish_revoke(),
        name="voice-activation-prefix-revoke",
    )
    if not notify_failure:
        self._voice_activation_prefix_cleanup = (receiver, cleanup)


async def _send_voice_session_activation_status(
    self,
    generation: ActivationGeneration,
    decision: ActivationDecision,
    status_revision: int,
) -> None:
    if (
        self._capture_voice_session_activation_generation() != generation
        or self._voice_session_activation_status_revision != status_revision
    ):
        return
    await self._send_voice_control_status(
        json.dumps(
            {
                "code": "VOICE_SESSION_ACTIVATION_STATE",
                "details": {
                    "state": decision.state.value,
                    "reason": decision.reason,
                    "session_id": generation.session_id,
                    "microphone_generation": generation.microphone,
                    "route_generation": generation.route,
                    "profile_revision": generation.profile,
                    "permission_revision": generation.permission,
                    "revision": status_revision,
                },
            }
        ),
        still_current=(
            lambda: self._capture_voice_session_activation_generation()
            == generation
            and self._voice_session_activation_status_revision == status_revision
        ),
    )


async def _route_voice_session_activation_output(
    self,
    frame: AudioFrame,
    generation: ActivationGeneration,
) -> OutputCommit:
    from . import asr_runtime as _asr_facade

    if (
        _asr_facade.preview_isolation_registry.is_manager_isolated(self)
        or frame.generation != generation
        or self._capture_voice_session_activation_generation() != generation
    ):
        return OutputCommit.NOT_SENT
    self._recover_interception_capture(generation)
    if (self._interception_capture_is_terminal(generation)
            or self._voice_session_activation_degraded):
        return OutputCommit.NOT_SENT
    context = frame.context
    if not isinstance(context, VoiceSessionActivationRouteContext):
        return OutputCommit.NOT_SENT
    ticket = self._voice_activation_handoff
    if ticket is not None and ticket.settled:
        return OutputCommit.NOT_SENT
    interception_bridge = self._active_session_interception_bridge
    output_identity = self._capture_core_asr_operation_identity()
    delivery_revision = self._voice_activation_delivery_revision
    interception_result = await self._intercept_active_session_frame(
        frame,
        generation,
        context,
    )
    if interception_result is not None and interception_result.events:
        # The batch has already left its model owner. The event sink must
        # settle its exact intervals even when authority changed during
        # extraction; returning NOT_SENT here would replay original PCM.
        return await self._route_interception_events(
            interception_result, generation, context, interception_bridge,
        )
    if (
        self._capture_voice_session_activation_generation() != generation
        or self._active_session_interception_bridge is not interception_bridge
        or not self._core_asr_operation_identity_matches(output_identity)
        or self._voice_activation_delivery_revision != delivery_revision
    ):
        return OutputCommit.NOT_SENT
    if (interception_result is not None
            and interception_result.decision is InterceptionDecision.UNAVAILABLE):
        # A model failure terminates this capture. LOCAL_ACCEPTED would
        # hide it and permit the same source axis to be rebuilt implicitly.
        decision = ActivationDecision(
            ActivationState.UNAVAILABLE,
            f"interception_unavailable:{interception_result.reason}",
        )
        owns_degraded = not self._voice_session_activation_degraded
        self._voice_session_activation_degraded = True
        if owns_degraded:
            self._interception_degraded_generation = generation
        self._interception_failure_generation = generation
        self._voice_activation_delivery_revision += 1
        self._voice_session_activation_status = (generation, decision.state, decision.reason)
        self._voice_session_activation_status_revision += 1
        _asr_facade.AsrRuntimeMixin._schedule_core_asr_cleanup(
            self, self._send_voice_session_activation_status(
                generation, decision, self._voice_session_activation_status_revision,
            ), name="voice-session-interception-unavailable",
        )
        return OutputCommit.UNKNOWN
    filtered_pcm = (
        interception_result.pcm16
        if interception_result is not None and interception_result.decision is InterceptionDecision.KEEP
        else None
    )
    if filtered_pcm is None:
        # The local interception owner consumed this original input.  A
        # pending interval is retained there; a terminal gap is discarded
        # there. NOT_SENT would make activation retry the same frame and
        # break the sample axis, so acknowledge only local consumption.
        return (
            OutputCommit.NOT_SENT
            if interception_bridge is None
            else OutputCommit.LOCAL_ACCEPTED
        )
    prefix = None
    if self._asr_route_mode == "independent":
        ingress = context.ingress_token or self._capture_ingress_token()
        batch = getattr(self, "_voice_activation_delivery_batch", 0)
        entry = getattr(self, "_voice_activation_delivery_prefix", None)
        if (
            entry is None
            or entry[:2] != (generation, batch)
            or entry[2].ingress != ingress
        ):
            prefix = PreserveUnsentPrefix(
                ingress=ingress,
                batch_id=(
                    f"activation-{generation.microphone}-{generation.route}-"
                    f"{generation.profile}-{generation.permission}-{batch}-"
                    f"{frame.sequence}"
                ),
                start_sequence=frame.sequence,
            )
            self._voice_activation_delivery_prefix = (generation, batch, prefix)
        else:
            prefix = entry[2]
    if (
        self._asr_route_mode == "native"
        and getattr(self, "session_closed_by_server", False)
        and not await self._reconnect_native_voice_session_for_activation(
            generation,
            context.ingress_token,
        )
    ):
        return OutputCommit.NOT_SENT
    if self._asr_route_mode == "native":
        # The activation sink has one writer. Retain its actual transport
        # identity through completion/cancellation and backlog overflow;
        # a later status callback must never sample a successor connection.
        # Capture after the supported idle reconnect, before the send await.
        source = self.session
        self._voice_activation_native_output_identity = (
            (generation, source, getattr(source, "_connection_generation", None))
            if source is not None
            else None
        )
    committed = await self._route_microphone_audio_unfiltered(
        filtered_pcm,
        sample_rate_hz=frame.sample_rate,
        speech_probability=context.speech_probability,
        rnnoise_available=context.rnnoise_available,
        rnnoise_evidence=context.rnnoise_evidence,
        ingress_token=context.ingress_token,
        captured_at=context.captured_at,
        preserve_prefix=prefix,
        require_output_commit=True,
        interception_bridge=interception_bridge,
    )
    if (
        self._capture_voice_session_activation_generation() != generation
        or self._voice_activation_delivery_revision != delivery_revision
    ):
        return (
            OutputCommit.UNKNOWN
            if committed is not OutputCommit.NOT_SENT
            else committed
        )
    return committed


def _recover_interception_capture(self, generation: ActivationGeneration) -> None:
    failed = self._interception_failure_generation
    if (failed is None or failed == generation
            or self._capture_voice_session_activation_generation() != generation):
        return
    self._interception_failure_generation = None
    if self._interception_degraded_generation == failed:
        self._voice_session_activation_degraded = False


def _interception_capture_is_terminal(self, generation: ActivationGeneration) -> bool:
    failed = self._interception_failure_generation
    return failed is not None and failed == generation


async def _route_interception_events(
    self, result: InterceptionResult, generation: ActivationGeneration,
    context: VoiceSessionActivationRouteContext,
    bridge: ActiveSessionInterceptionBridge,
) -> OutputCommit:
    """Deliver ordered intervals once, retaining their true delivery owner."""
    from . import asr_runtime as _asr_facade

    callback = bridge.delivery_callback(
        result, generation=generation, ingress_token=context.ingress_token,
    )
    operation = self._capture_core_asr_operation_identity()
    revision = self._voice_activation_delivery_revision
    output_state = self._interception_output_state
    owner = (bridge, generation)

    def current() -> bool:
        return bool(
            self._active_session_interception_bridge is bridge
            and self._capture_voice_session_activation_generation() == generation
            and self._interception_failure_generation != generation
            and not self._voice_session_activation_degraded
            and self._core_asr_operation_identity_matches(operation)
            and self._voice_activation_delivery_revision == revision
        )

    remaining = list(result.events)
    try:
        if self._asr_route_mode != "independent":
            return OutputCommit.UNKNOWN
        for event in result.events:
            def report(stage, event=event):
                callback(InterceptionDeliveryReceipt(event, stage, _asr_facade.time.monotonic()))

            if not current() or not output_state.accept_event(owner, event):
                notify_delivery_observers((lambda: report(InterceptionDeliveryStage.NOT_SENT),),
                                          context="interception stale output")
                return OutputCommit.UNKNOWN
            if notify_delivery_observers((lambda: report(InterceptionDeliveryStage.LOCAL_ACCEPTED),),
                                         context="interception admission") is not None:
                return OutputCommit.UNKNOWN
            remaining.pop(0)
            if event.kind is InterceptionOutputKind.AUDIO:
                tag = AudioDeliveryTag(event.end_sample - event.start_sample, report)
                spans = (AudioDeliverySpan(tag, 0, tag.sample_count),)
                try:
                    committed = await self._route_microphone_audio_unfiltered(
                        event.pcm16, sample_rate_hz=event.sample_rate_hz,
                        speech_probability=context.speech_probability,
                        rnnoise_available=context.rnnoise_available,
                        rnnoise_evidence=context.rnnoise_evidence,
                        ingress_token=context.ingress_token, captured_at=context.captured_at,
                        require_output_commit=True, interception_bridge=bridge,
                        delivery=tag,
                    )
                except BaseException:
                    observe_delivery_spans(spans, InterceptionDeliveryStage.UNKNOWN,
                                           context="interception output failure")
                    raise
                if committed is OutputCommit.NOT_SENT:
                    observe_delivery_spans(spans, InterceptionDeliveryStage.NOT_SENT,
                                           context="interception output refusal")
                    # The original frame was already consumed by interception;
                    # NOT_SENT here would retry it and duplicate the sample axis.
                    return OutputCommit.UNKNOWN
                if committed is OutputCommit.UNKNOWN or not current():
                    observe_delivery_spans(spans, InterceptionDeliveryStage.UNKNOWN,
                                           context="interception output uncertainty")
                    return OutputCommit.UNKNOWN
                output_state.mark_audio_accepted(owner)
            else:
                if output_state.has_open_segment(owner):
                    if self._asr_route_mode != "independent":
                        notify_delivery_observers((lambda: report(InterceptionDeliveryStage.NOT_SENT),),
                                                  context="interception boundary refusal")
                        # Native providers without an explicit, proven boundary
                        # cannot safely append audio across an interception hole.
                        await bridge.retire("interception_native_boundary_unsupported")
                        return OutputCommit.UNKNOWN
                    try:
                        await self._asr_runtime.discontinue_input(
                            ingress_token=context.ingress_token or self._capture_ingress_token(),
                            deadline=asyncio.get_running_loop().time() + 1.0,
                        )
                    except asyncio.CancelledError:
                        notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                  context="interception boundary cancellation")
                        raise
                    except Exception:
                        notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                  context="interception boundary failure")
                        await bridge.retire("interception_segment_boundary_failed")
                        return OutputCommit.UNKNOWN
                    if not current():
                        notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                  context="interception stale boundary")
                        return OutputCommit.UNKNOWN
                    output_state.mark_boundary_applied(owner)
                # A control boundary is locally applied; never pretend that a
                # provider confirmed a PCM item or invented silence.
                if notify_delivery_observers((lambda: report(InterceptionDeliveryStage.QUEUED),),
                                             context="interception boundary admission") is not None:
                    return OutputCommit.UNKNOWN
    finally:
        # These intervals were handed out by the original interception
        # owner but never attempted downstream. Settle that exact batch,
        # even if cancellation or authority replacement stopped its prefix.
        notify_delivery_observers((
            lambda unsent=unsent: callback(InterceptionDeliveryReceipt(
                    unsent, InterceptionDeliveryStage.NOT_SENT, _asr_facade.time.monotonic(),
                ))
            for unsent in remaining if unsent.kind is InterceptionOutputKind.AUDIO
        ), context="interception remaining output")
    return OutputCommit.LOCAL_ACCEPTED


async def finish_active_session_interception(
    self, *, generation: ActivationGeneration,
    context: VoiceSessionActivationRouteContext,
) -> OutputCommit:
    """Explicit normal capture end, before permission/route revocation.

    The caller first stops capture and drains the activation writer. Mute,
    cancellation and authority replacement use immediate retirement instead.
    """
    bridge = self._active_session_interception_bridge
    if (bridge is None or self._capture_voice_session_activation_generation() != generation
            or self._voice_session_activation_degraded):
        return OutputCommit.NOT_SENT
    result = await bridge.finish(generation=generation, ingress_token=context.ingress_token)
    if result.events:
        return await self._route_interception_events(result, generation, context, bridge)
    if (self._active_session_interception_bridge is not bridge
            or self._capture_voice_session_activation_generation() != generation):
        return OutputCommit.UNKNOWN
    if result.decision is InterceptionDecision.DROP and result.reason == "capture_finished":
        return OutputCommit.LOCAL_ACCEPTED
    return OutputCommit.UNKNOWN


async def _finish_normal_microphone_capture(self) -> bool:
    """Drain the real stop control before a following lease/pause revokes it."""
    bridge = self._active_session_interception_bridge
    if bridge is None:
        return True
    if self._normal_capture_end_owner is not None:
        return False
    owner = object()
    self._normal_capture_end_owner = owner
    generation = self._capture_voice_session_activation_generation()
    ingress = self._capture_ingress_token()
    operation = self._capture_core_asr_operation_identity()
    deadline = asyncio.get_running_loop().time() + 2.0

    def current() -> bool:
        return bool(
            self._normal_capture_end_owner is owner
            and self._active_session_interception_bridge is bridge
            and self._capture_voice_session_activation_generation() == generation
            and self._core_asr_operation_identity_matches(operation)
        )

    activation = None
    succeeded = False
    try:
        async with asyncio.timeout_at(deadline):
            await self._audio_stream_queue.join()
            if not current():
                return False
            latest = self._last_microphone_dsp_context
            if latest is None or latest[1] != ingress:
                return False
            pipeline, _, probability, rnnoise, evidence, captured = latest
            if pipeline is not self._voice_input_audio_pipeline:
                return False
            tail = await pipeline.finalize_stream()
            if not current():
                return False
            if tail:
                await self._route_microphone_audio(
                    tail, sample_rate_hz=16_000, speech_probability=probability,
                    rnnoise_available=rnnoise, rnnoise_evidence=evidence,
                    ingress_token=ingress, captured_at=captured,
                )
            activation = self._voice_session_activation_runtime
            if activation is None or not current():
                return False
            # Capture is now fenced, so this bounded join cannot be extended
            # by new microphone frames. It includes first-activation replay.
            while (activation.output_inflight or activation.pending_output_bytes
                   or activation.verification_inflight):
                await asyncio.sleep(0.005)
                if not current() or self._voice_session_activation_runtime is not activation:
                    return False
            if not await activation.pause_output(owner, deadline=deadline) or not current():
                return False
            committed = await self.finish_active_session_interception(
                generation=generation,
                context=VoiceSessionActivationRouteContext(
                    probability, rnnoise, evidence, ingress, captured,
                ),
            )
            if committed not in {OutputCommit.LOCAL_ACCEPTED, OutputCommit.TRANSPORT_WRITTEN}:
                return False
            if self._asr_route_mode == "independent":
                await self._asr_runtime.wait_input_settled(ingress_token=ingress, deadline=deadline)
            succeeded = current()
            return succeeded
    except asyncio.CancelledError:
        if current():
            await bridge.retire("normal_capture_end_cancelled")
        raise
    except Exception:
        return False
    finally:
        # A normal stop never reopens capture. The subsequent lease change
        # owns cleanup; a failed end is explicitly fail closed here.
        if current() and activation is not None:
            await activation.fail_output(owner, "capture_ended")
        if current() and not succeeded:
            await bridge.retire("normal_capture_end_failed")


async def _reconnect_native_voice_session_for_activation(
    self,
    generation: ActivationGeneration,
    ingress_token: VoiceIngressToken | None,
) -> bool:
    """Reconnect one idle native Provider before authorized replay.

    The idle marker is installed only by the classified lifecycle callback.
    Ordinary disconnects remain fail-closed. The activation writer is the
    sole caller, while the Core session-swap lock excludes replacement of
    the same Provider during the in-place reconnect.
    """
    from . import asr_runtime as _asr_facade


    session_ref = getattr(self, "session", None)
    token = ingress_token or self._capture_native_ingress_token()
    idle_identity = getattr(
        self,
        "_native_activation_idle_reconnect_identity",
        None,
    )

    def operation_is_current(*, require_idle_generation: bool = True) -> bool:
        if not (
            self._capture_voice_session_activation_generation() == generation
            and self.session is session_ref
            and self._asr_route_mode == "native"
            and token == self._capture_native_ingress_token()
            and self._voice_lease_owner == "core"
            and self._voice_input_accepts_pcm()
        ):
            return False
        if not require_idle_generation:
            return True
        return bool(
            idle_identity
            == (
                generation,
                getattr(session_ref, "_connection_generation", None),
            )
            and getattr(self, "session_closed_by_server", False)
        )

    connect = getattr(session_ref, "connect", None)
    restart_listener = getattr(
        self,
        "_restart_message_handler_after_session_reconnect",
        None,
    )
    if (
        session_ref is None
        or not callable(connect)
        or not callable(restart_listener)
        or not operation_is_current()
    ):
        return False

    session_swap_lock = self._core_voice_session_swap_lock
    try:
        await asyncio.wait_for(
            session_swap_lock.acquire(),
            timeout=self._core_voice_session_swap_barrier_timeout_s,
        )
    except asyncio.TimeoutError:
        _asr_facade.logger.warning(
            "[%s] native activation reconnect timed out waiting for the "
            "Core session barrier",
            self.lanlan_name,
        )
        return False

    try:
        if not operation_is_current():
            return False

        # The idle callback runs inside the old receive loop. It returns
        # before OmniRealtimeClient closes that socket, so wait for the
        # loop to finish its own bounded close before attaching a successor.
        previous_listener = getattr(self, "message_handler_task", None)
        if (
            previous_listener is not None
            and previous_listener is not asyncio.current_task()
            and not previous_listener.done()
        ):
            done, _pending = await asyncio.wait(
                {previous_listener},
                timeout=getattr(
                    self,
                    "_core_voice_listener_cancel_timeout_s",
                    2.0,
                ),
            )
            if not done or not operation_is_current():
                return False

        try:
            await asyncio.wait_for(
                connect(
                    str(getattr(session_ref, "instructions", "") or ""),
                    native_audio=True,
                ),
                timeout=getattr(
                    self,
                    "_native_activation_reconnect_timeout_s",
                    10.0,
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _asr_facade.logger.warning(
                "[%s] native activation reconnect failed: %s",
                self.lanlan_name,
                exc,
            )
            if operation_is_current(require_idle_generation=False):
                close = getattr(session_ref, "close", None)
                if callable(close):
                    try:
                        await asyncio.wait_for(
                            close(),
                            timeout=getattr(
                                self,
                                "_core_voice_listener_cancel_timeout_s",
                                2.0,
                            ),
                        )
                    except Exception:
                        pass
                self.session_closed_by_server = True
                self._native_activation_idle_reconnect_identity = (
                    generation,
                    getattr(session_ref, "_connection_generation", None),
                )
            return False

        if not operation_is_current(require_idle_generation=False):
            return False

        # Lower the old idle latch before the replacement listener can
        # publish a newer disconnect. A newer callback will install its own
        # generation-stamped marker and raise the latch again.
        if (
            getattr(self, "_native_activation_idle_reconnect_identity", None)
            == idle_identity
        ):
            self._native_activation_idle_reconnect_identity = None
        self.session_closed_by_server = False
        if not await restart_listener(session_ref):
            if operation_is_current(require_idle_generation=False):
                self.session_closed_by_server = True
                self._native_activation_idle_reconnect_identity = (
                    generation,
                    getattr(session_ref, "_connection_generation", None),
                )
            return False
        return operation_is_current(require_idle_generation=False)
    finally:
        session_swap_lock.release()
