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
"""ASR routing and recovery for a single microphone owner.

Ingress, activation, multimodal sampling and transcript dispatch exchange the
same per-manager objects through the compatibility properties in asr_runtime.
The provider runtime, voice lease and route setter stay on their original
boundaries. A pending connect must still fail closed if its generation changed.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Callable, Literal

from config.ws_events import WsEventType
from main_logic import core as _core_facade
from main_logic.voice_turn.contracts import AsrStatusEvent

from ._collaborator import SessionCollaborator
from ._shared import logger

if TYPE_CHECKING:
    from main_logic.voice_input import VoiceInputRegistry
    from main_logic.voice_input.activation.wiring import VoiceSessionActivationRuntime
    from main_logic.voice_turn.audio_input import VoiceInputAudioPipeline
    from .asr_runtime import _AudioDurationQueue
    from .multimodal_turn import _CoreMultimodalTurnRecord


def _independent_asr_required(slot_active, supports_independent, handshake, settings):
    # The ASR slot takes priority even if the panel toggle is off.
    if slot_active:
        return True
    if not supports_independent:
        return False
    if handshake is not None:
        return handshake
    return bool(settings.get("independentAsrEnabled", False))


async def reject_duplicate_voice_start(websocket, request_id, *, incompatible):
    """A losing start must not reset another window's microphone UI."""
    failed = WsEventType.SESSION_FAILED.frame(input_mode="audio")
    if request_id:
        failed["request_id"] = request_id
    await websocket.send_text(json.dumps(failed))
    if incompatible:
        await websocket.send_text(json.dumps(WsEventType.STATUS.frame(
            message=json.dumps({"code": "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED"}),
        )))


async def notify_duplex_asr_conflict(host, *, still_current):
    """Explain the rejection on both surfaces, never to a successor lease."""
    operation = getattr(host, "_start_operation", None)
    connection_id = host._voice_lease_connection_id
    generation = host._voice_lease_generation

    def same_lease():
        return (
            still_current() and getattr(host, "_start_operation", None) is operation
            and (operation is None or operation.valid)
            and host._voice_lease_connection_id == connection_id
            and host._voice_lease_generation == generation
        )

    if same_lease():
        await host._send_voice_control_status(
            json.dumps({"code": "GEMINI_DUPLEX_NATIVE_ASR_REQUIRED"}), still_current=same_lease,
        )


async def duplex_asr_conflict(host, handshake, settings=None):
    """Use the same slot, handshake and persisted choice before connect or handoff."""
    from . import asr_runtime as bridge

    try:
        config = await asyncio.to_thread(host._read_asr_config)
    except Exception:
        config = bridge.AsrConfigRead(config=None)
    core = str(getattr(host, "core_api_type", "") or "").strip().lower()
    capabilities = bridge.get_asr_core_capabilities(core)
    supported = capabilities is None or capabilities.supports_independent_asr
    if settings is None and not config.slot_may_override and supported and handshake is None:
        # Older windows need the persisted choice. An unreadable choice must
        # not displace a working recorder by assuming native audio.
        try:
            settings = await _core_facade.aload_global_conversation_settings(strict=True)
        except Exception:
            return True
    return _independent_asr_required(config.slot_may_override, supported, handshake, settings or {})


class AsrPipelineCoordinator(SessionCollaborator):
    """Voice input routing, shared turn state and ASR recovery."""

    __slots__ = (
        "ingress_queue",
        "audio_pipeline",
        "activation_runtime",
        "turns",
        "registry",
    )
    _slot = "_voice_pipeline"

    # Initialized by _init_asr_runtime_state in the same order as before.
    # Keep slots unset until then. Legacy partial managers use hasattr()
    # to decide which resources must be built without replacing live ones.
    ingress_queue: _AudioDurationQueue
    audio_pipeline: VoiceInputAudioPipeline
    activation_runtime: VoiceSessionActivationRuntime | None
    turns: dict[str, _CoreMultimodalTurnRecord]
    registry: VoiceInputRegistry

    async def _start_independent_asr_if_enabled(
        self,
        input_mode: str,
        *,
        preserve_hot_swap_audio: bool = False,
        handshake_override=...,
        resource_optimization_override=...,
        provider_preference_override=...,
        connect_budget_seconds: float | None = None,
    ) -> bool | None:
        """Resolve the microphone route for one session start.

        ``handshake_override`` carries the start_session handshake belonging to
        THIS start operation, snapshotted by ``start_session`` before its first
        await. Ellipsis means "not supplied" — the internal re-entry paths
        (hot-swap, device change) have no request of their own and reuse the
        accepted live session's optimization choice.

        ``connect_budget_seconds`` bounds only the PROVIDER CONNECT. A caller
        working against a deadline (the dedupe reroute) passes what is left of
        it; when that cannot cover a whole connect-and-retry phase this returns
        with the route on its blocked placeholder rather than produce a verdict
        nobody is still listening for. Checked here rather than at the call site
        on purpose: the cheap outcomes -- independent ASR disabled by handshake
        or by the persisted setting, or a Core that owns recognition natively --
        settle on ``native`` without connecting to anything, and gating those on
        a connect budget would strand a microphone that had nothing to wait for
        (Codex P2).
        """
        from . import asr_runtime as bridge

        host = self._host
        host._ensure_asr_runtime_state()
        if input_mode == "audio" and bridge.preview_isolation_registry.is_manager_isolated(host):
            await host._send_voice_control_status(json.dumps({
                "code": "VOICE_INPUT_PREVIEW_BUSY", "details": {"reason": "preview_busy"}}))
            return
        operation_generation = host._begin_asr_route_operation()
        await host._close_independent_asr(
            next_route_mode="blocked",
            preserve_hot_swap_audio=preserve_hot_swap_audio,
            operation_generation=operation_generation,
        )
        if not host._asr_route_operation_matches(operation_generation):
            return
        host._omni_mic_audio_bytes = 0
        core_type = str(getattr(host, "core_api_type", "") or "").strip().lower()
        core_asr_capabilities = bridge.get_asr_core_capabilities(core_type)
        supports_independent_asr = bool(
            core_asr_capabilities is None
            or core_asr_capabilities.supports_independent_asr
        )
        host._independent_asr_route_key = core_type
        session_epoch = host._capture_ingress_token().session_epoch
        start_connection_id = host._voice_lease_connection_id
        start_session_ref = getattr(host, "session", None)

        def route_operation_unclaimed() -> bool:
            # No competing route operation has run or completed: the route is
            # still the blocked placeholder this start installed.
            return bool(
                host._asr_route_operation_matches(operation_generation)
                and host._asr_route_mode == "blocked"
                and host._independent_asr_route_key == core_type
                and host._independent_asr_provider is None
                and str(getattr(host, "core_api_type", "") or "").strip().lower()
                == core_type
                and getattr(host, "session", None) is start_session_ref
            )

        def core_start_is_current() -> bool:
            # Route setup is fenced on competing route operations and on
            # websocket replacement. Lease state (owner/mute/focus) gates PCM
            # at ingress, not routing: the frontend flips owner to "core"
            # only after session_started, so a lease-state gate here would
            # permanently block every cold start.
            return bool(
                route_operation_unclaimed()
                and host._voice_lease_connection_id == start_connection_id
            )

        if input_mode != "audio":
            host._set_microphone_route("blocked")
            # A text session blocks the route for its whole life, so revoke the
            # lease rather than let a client that missed session_started keep
            # uploading into it -- but deliver the mic-stop ack to the lease
            # holder first, and re-fence in between. The chokepoint owns that
            # order; the notice is the only thing specific to this exit.
            await host._fail_closed_voice_route(
                "text_session_active",
                operation_generation=operation_generation,
                voice_owner_notice=(
                    WsEventType.SESSION_STARTED.frame(input_mode="text")
                    if input_mode == "text"
                    else None
                ),
            )
            return
        # The speech-recognition slot (API settings) overrides the Core's ASR
        # on every Core, the free Core included, and does not depend on the
        # microphone panel's independent-ASR toggle: configuring it is the
        # user's choice to route the microphone through it.
        try:
            asr_config = await asyncio.to_thread(host._read_asr_config)
        except Exception:
            asr_config = bridge.AsrConfigRead(config=None)
        # Unknown is not "unset": while the config cannot be read a configured
        # slot may exist, so treat it as active and never pick the native
        # route. The same read goes to the provider resolver, which owns what
        # may run then (only a route that keeps the audio on this machine)
        # and fails the start otherwise; it never re-reads and finds "no slot".
        asr_slot_active = asr_config.slot_may_override
        if not core_start_is_current():
            return
        try:
            # strict=True or this except branch is unreachable for the failure
            # it exists to catch: the plain read swallows every IO/JSON error
            # and returns the SAME empty dict as a file that simply has no
            # settings yet, so an unreadable or malformed user_preferences.json
            # fell through to `enabled = False` below and quietly selected the
            # native Omni route -- overriding a persisted choice that required
            # independent ASR, which is the opposite of fail-closed. An absent
            # file still returns {} under strict, so a genuine first run keeps
            # defaulting normally.
            settings = await _core_facade.aload_global_conversation_settings(strict=True)
        except Exception:
            if asr_slot_active:
                # Routing an active slot does not depend on these preferences
                # (it ignores the panel toggle and the local-ASR choice), so
                # start it rather than taking the microphone away. Noise
                # reduction still shapes the audio contract, so keep the DSP
                # as it is: a default here could contradict the installed
                # activation contract and close both routes.
                settings = {
                    "noiseReductionEnabled": host._voice_input_noise_reduction_enabled,
                }
            else:
                # Fail-closed is only the safe answer for a user who WANTS
                # independent ASR: for them the persisted read is the authority and
                # falling back to native would override their choice. A user whose
                # frontend handshake says the feature is OFF has no such choice to
                # protect, and this path runs for EVERY audio session -- so
                # revoking here would kill the microphone of someone who never
                # enabled the feature, over a settings file they may not even know
                # exists. Before this PR that case simply used the native route;
                # keep it that way. The handshake is read early because the
                # unreadable settings cannot answer the question at all.
                unreadable_handshake = (
                    host._independent_asr_handshake_override
                    if handshake_override is ...
                    else handshake_override
                )
                if not supports_independent_asr or unreadable_handshake is False:
                    if not core_start_is_current():
                        return
                    # Same landing as the ordinary `not enabled` path below.
                    host._set_microphone_route("native")
                    await host._send_core_asr_status(
                        bridge.AsrStatusEvent(
                            code="ASR_INDEPENDENT_DISABLED",
                            provider=core_type or "unknown",
                            session_epoch=session_epoch,
                        )
                    )
                    return
                # The persisted choice cannot be read, but the handshake still
                # requires independent ASR. Fail closed for raw visual delivery
                # before any later failure handling or callback can run.
                if not core_start_is_current():
                    return
                host._visual_route_mode = "independent"
                host._sync_realtime_visual_delivery_mode("independent")
                await host._fail_closed_voice_route(
                    "asr_settings_unreadable",
                    operation_generation=operation_generation,
                    still_current=core_start_is_current,
                    status=bridge.AsrStatusEvent(
                        code="ASR_INDEPENDENT_FAILED",
                        provider=core_type or "unknown",
                        session_epoch=session_epoch,
                    ),
                )
                return
        if not core_start_is_current():
            return
        nr_enabled = settings.get("noiseReductionEnabled", True) is not False
        pipeline_cleanup = None
        async with host._voice_input_pipeline_transition_lock:
            if not core_start_is_current():
                return
            if host._voice_input_audio_pipeline.nr_enabled != nr_enabled:
                pipeline_cleanup = bridge.AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                    host,
                    nr_enabled=nr_enabled,
                )
            # Publish the DSP contract only after replacement succeeds. A
            # constructor failure leaves both the old pipeline and its contract.
            host._voice_input_noise_reduction_enabled = nr_enabled
        if pipeline_cleanup is not None:
            await asyncio.shield(pipeline_cleanup)
            if not core_start_is_current():
                return
        # Prefer this operation's own snapshot; a concurrent start_session can
        # have replaced or cleared the shared field during the awaits above.
        handshake_enabled = (
            host._independent_asr_handshake_override
            if handshake_override is ...
            else handshake_override
        )
        enabled = _independent_asr_required(
            asr_slot_active, supports_independent_asr, handshake_enabled, settings,
        )
        optimization_handshake = resource_optimization_override
        if resource_optimization_override is ...:
            optimization_handshake = getattr(
                host,
                "_voice_input_resource_optimization_session_value",
                None,
            )
            if optimization_handshake is None:
                optimization_handshake = getattr(
                    host,
                    "_voice_input_resource_optimization_handshake_override",
                    None,
                )
        optimization_value = (
            optimization_handshake
            if optimization_handshake is not None
            else settings.get("voiceInputResourceOptimizationEnabled", True)
        )
        resolved_optimization_value = optimization_value is not False
        if resource_optimization_override is not ...:
            # Only an accepted start_session call supplies this argument.
            # Losing/deduplicated requests may still overwrite the manager-level
            # handshake field, so internal provider restarts must use this
            # session-owned snapshot instead.
            host._voice_input_resource_optimization_session_value = (
                resolved_optimization_value
            )
        # Same precedence as the resource-optimization choice: this start's own
        # handshake snapshot, else the accepted session value (internal
        # re-entries such as hot swap), else the shared handshake field, else
        # the persisted setting. The handshake wins because the persisted value
        # is stale while the settings POST is still in flight or has failed.
        if provider_preference_override is ...:
            provider_preference_handshake = getattr(
                host,
                "_independent_asr_provider_preference_session_value",
                None,
            )
            if provider_preference_handshake is None:
                provider_preference_handshake = getattr(
                    host,
                    "_independent_asr_provider_preference_handshake_override",
                    None,
                )
        else:
            provider_preference_handshake = (
                bridge.normalize_independent_asr_provider_preference_handshake(
                    provider_preference_override
                )
            )
        provider_preference = (
            provider_preference_handshake
            if provider_preference_handshake is not None
            else bridge.normalize_independent_asr_provider_preference_handshake(
                settings.get("independentAsrProviderPreference", "auto")
            )
        )
        if provider_preference_override is not ...:
            # Only an accepted start_session supplies this argument; internal
            # provider restarts reuse its resolved value instead of the shared
            # field that a losing or deduplicated request may have overwritten.
            host._independent_asr_provider_preference_session_value = (
                provider_preference
            )
        if enabled and getattr(start_session_ref, "_is_gemini_duplex", False) is True:
            # A configuration mismatch is an explicit rejection. Keep the
            # microphone closed; neither native fallback nor a retry can fix it.
            await notify_duplex_asr_conflict(host, still_current=core_start_is_current)
            return False
        if not enabled:
            host._set_microphone_route("native")
            await host._send_core_asr_status(
                bridge.AsrStatusEvent(
                    code="ASR_INDEPENDENT_DISABLED",
                    provider=core_type or "unknown",
                    session_epoch=session_epoch,
                )
            )
            return
        # Close the raw-image path as soon as the independent-ASR choice is
        # authoritative. Provider connection may take seconds or fail; neither
        # window may let screen/camera or callback images reach Realtime raw.
        host._visual_route_mode = "independent"
        host._sync_realtime_visual_delivery_mode("independent")
        if (
            connect_budget_seconds is not None
            and connect_budget_seconds < bridge.ASR_CONNECT_TOTAL_BUDGET_SECONDS
        ):
            # Out of budget: leave the route on the blocked placeholder installed
            # above, which is exactly the state the caller would have re-acked
            # without re-deciding at all.
            logger.info(
                "[%s] independent ASR connect skipped: %.2fs of budget left,"
                " under the %.1fs connect ceiling",
                host.lanlan_name,
                connect_budget_seconds,
                bridge.ASR_CONNECT_TOTAL_BUDGET_SECONDS,
            )
            return
        start_kwargs: dict[str, object] = {
            "route_key": core_type,
            "resource_optimization_enabled": resolved_optimization_value,
            # Session language follows the Core-tracked user language; the
            # asr_client factory maps it per provider and falls back to
            # automatic detection when it is unset or unsupported.
            "user_language": getattr(host, "user_language", None),
            # Provider choice ("auto" follows the Core route): handshake first,
            # persisted setting as the fallback. The route capability check
            # above already ran, so a Core without independent-ASR support
            # never reaches this preference.
            "provider_preference": provider_preference,
            # The read the slot decision above was made on.
            "asr_config": asr_config,
        }
        if host._speaker_shadow_factory is not None:
            start_kwargs["speaker_shadow_factory"] = host._speaker_shadow_factory
        result = await host._asr_runtime.start(**start_kwargs)
        current_epoch = host._capture_ingress_token().session_epoch
        if not core_start_is_current():
            route_fields_still_ours = bool(
                host._asr_route_operation_matches(operation_generation)
                and host._asr_route_mode == "blocked"
                and host._independent_asr_route_key == core_type
                and host._independent_asr_provider is None
            )
            if route_fields_still_ours:
                # Websocket replacement or session swap without a competing
                # route operation: nobody else owns the runtime, so close the
                # candidate and clear the route key so a later reconcile
                # retries.
                await host._abort_independent_asr("stale_core_start")
                # Re-check after the abort await: a competing start may have
                # installed its own blocked placeholder meanwhile, and
                # clearing that key would silently kill it before it even
                # reaches the native fallback.
                if (
                    host._asr_route_operation_matches(operation_generation)
                    and host._independent_asr_route_key == core_type
                ):
                    host._independent_asr_route_key = None
            return
        if result.failure_code == "ASR_START_STALE":
            # Runtime-level invalidation (e.g. a new websocket connection)
            # without a competing route operation: clear the route key so a
            # later reconcile retries instead of treating the route as done.
            host._independent_asr_route_key = None
            return
        if result.session_epoch != current_epoch:
            host._independent_asr_route_key = None
            return
        host._independent_asr_provider = result.provider
        if result.status is bridge.AsrStartStatus.READY:
            host._set_microphone_route("independent")
        else:
            # Independent ASR was ENABLED and failed to start (provider connect,
            # credentials, config). Unlike a runtime failure this emits no
            # BLOCKED lifecycle event -- IndependentAsrRuntime.start can never
            # reach _handle_independent_asr_error, the only emitter -- so the
            # client sees a toast and nothing else. Revoke after the route is
            # pinned: _set_microphone_route re-arms the resync suppression for
            # every non-blocked mode.
            host._set_microphone_route("blocked")
            # Generation-only fence on purpose: core_start_is_current() cannot
            # be reused here because _independent_asr_provider was just
            # assigned from the result above, so route_operation_unclaimed()'s
            # "provider is None" clause is deliberately false by now. Nothing
            # awaits between the check above and this call, so the generation
            # is exactly as strong as the original inline revoke.
            await host._fail_closed_voice_route(
                "asr_start_failed",
                operation_generation=operation_generation,
            )

    async def _rerun_route_for_deduped_start(
        self,
        input_mode: str,
        *,
        lease_connection_id: str,
        remaining_deadline_seconds: float,
        handshake_override=...,
        resource_optimization_override=...,
        provider_preference_override=...,
    ) -> bool | None:
        """Re-decide the microphone route for a deduplicated same-mode start.

        A same-mode start that collides with an in-flight one starts nothing of
        its own and only re-acks, so it inherits the in-flight start's verdict.
        That verdict can already be void for THIS requester: a second window
        claims the voice lease (websocket_router does it synchronously before
        firing start_session), which invalidates the in-flight ASR start. That
        start then returns ASR_START_STALE and returns early, leaving the route
        on the "blocked" placeholder its own teardown installed -- and emitting
        no status at all, since the stale exit is upstream of every emitter.
        The ack carries that placeholder, so both windows latch fail-closed and
        the microphone never opens for the session that did start, with nothing
        on screen to explain it. Nothing re-decides in-session either: the only
        other entry is the core-change reconcile.

        Runs while no start is in flight (the caller waits for the count to
        reach 0), so the fence inside ``_start_independent_asr_if_enabled`` sees
        a settled, self-consistent state -- and the handshake passed down is
        this request's own snapshot rather than whatever the shared field holds
        by now.

        Only reconfigure blocked routes. A settled provider stays up even
        when a duplicate requests independent ASR on native-only Duplex.
        Reject that request without acknowledging an incompatible route.

        ``lease_connection_id`` is the caller's pre-wait snapshot: the wait is
        seconds long, and a THIRD audio start claiming the microphone during it
        would otherwise get its route configured from this superseded window's
        handshake (Codex P2). The new holder runs this same path with a snapshot
        that does match, so skipping here loses nothing.

        ``remaining_deadline_seconds`` is what is left of the frontend's start
        deadline, handed down as the connect budget. A connect-and-retry phase
        can run to ASR_CONNECT_TOTAL_BUDGET_SECONDS, so starting one without room
        for it would push the re-ack past the point where the client gives up --
        and its timeout fires end_session, tearing down the session that did
        start (Codex P2). Out of budget the bare re-ack is the better trade: it
        is the pre-existing behaviour, and it still reaches the requester in
        time. The budget stops the CONNECT only, never the cheap native
        outcomes -- see _start_independent_asr_if_enabled.
        """
        host = self._host
        if input_mode != "audio":
            return
        host._ensure_asr_runtime_state()
        if host._voice_lease_connection_id != lease_connection_id:
            logger.info(
                "[%s] dedupe reroute skipped: voice lease moved on during the wait",
                host.lanlan_name,
            )
            return
        # The in-flight start's OWN mode is the authority, not this request's:
        # the dedupe branch treats a missing ``_starting_input_mode`` as a match,
        # so an audio request can land here against an in-flight text start. Its
        # route is legitimately blocked for the text session's whole life, and
        # re-deciding would hand a live microphone to a session that has no
        # audio path at all.
        if str(getattr(host, "input_mode", "") or "") != "audio":
            return
        if host._asr_route_mode != "blocked":
            return
        return await host._start_independent_asr_if_enabled(
            input_mode,
            handshake_override=handshake_override,
            resource_optimization_override=resource_optimization_override,
            provider_preference_override=provider_preference_override,
            connect_budget_seconds=remaining_deadline_seconds,
        )

    async def _abort_independent_asr(
        self,
        reason: str,
        *,
        still_current: Callable[[], bool] | None = None,
    ) -> None:
        """Abort the independent run and drop the audio that belonged to it.

        ``still_current`` is for callers that no longer hold the pipeline
        transition lock across this: ``host._asr_runtime.abort`` is an await,
        and a session restart or route replacement landing inside it installs
        a NEW route. Invalidating afterwards would then clear the successor's
        queued and hot-swap audio and drop its microphone input. Re-checked
        after the await for exactly that reason -- checking only on entry
        would leave the window this argument exists to close.
        """
        host = self._host

        if still_current is not None and not still_current():
            return
        correction = host._current_wake_name_correction()
        keep_turns = await host._asr_runtime.abort(reason)
        if still_current is not None and not still_current():
            return
        if (
            correction is not None
            and host._wake_name_correction is correction
            and correction.turn_token in keep_turns
        ):
            # abort may advance audio generation before Core tears down the
            # activation. Preserve eligibility captured before that await.
            correction.preserved_final = True
        host._invalidate_voice_pcm_sync(reason, keep_turns=keep_turns)
        await host._voice_input_registry.wait_idle()

    async def _reset_native_audio_turn(
        self,
        reason: str,
        *,
        route_mode: str | None = None,
    ) -> None:
        """Discard the native provider's pending input audio after a PCM hole.

        A native turn is segmented by the provider's server VAD over one
        continuously appended input buffer, so microphone PCM dropped
        mid-utterance is invisible to it: speech from both sides of the hole
        gets concatenated into a single incorrect transcript. Clearing the
        server-side input buffer drops the pre-hole partial utterance
        instead -- the native-route equivalent of invalidating the whole
        candidate turn on the independent route. No-op for sessions without
        an input-buffer clear (text sessions, Gemini).
        """
        host = self._host

        if (route_mode or host._asr_route_mode) != "native":
            return
        session_ref = getattr(host, "session", None)
        if getattr(session_ref, "_fatal_error_occurred", False):
            return
        clear_buffer = getattr(session_ref, "clear_audio_buffer", None)
        if not callable(clear_buffer):
            return
        try:
            await clear_buffer()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "[%s] native audio turn reset failed reason=%s",
                host.lanlan_name,
                reason,
            )

    async def _invalidate_interrupted_voice_turn(
        self,
        reason: str,
        *,
        abort: "asyncio.Future[None] | None" = None,
    ) -> None:
        """Invalidate whichever route owns a turn broken by dropped PCM.

        The independent abort runs first on purpose: its synchronous prefix
        bumps the audio generation, so a pre-hole frame still in flight in
        the worker fails its ingress-token check instead of being appended
        after the buffer clear. The clear must not simply await the abort to
        completion, though: the abort's first real suspension is a frontend
        status send, under exactly the congestion that caused the overflow.
        So the abort is scheduled, given one loop tick to run its prefix, and
        only re-joined at the end.

        ``abort`` lets a caller that dispatches this method with
        ``_fire_task`` create the abort task itself. That is load-bearing, not
        cosmetic: creating it inside this coroutine puts it one task-
        scheduling layer deeper than the caller, so the caller resumes before
        the abort's first step ever runs and the ordering above is silently
        lost (CodeRabbit). Callers that ``await`` this method directly can
        leave it None.
        """
        host = self._host

        owns_abort = abort is None
        if abort is None:
            abort = asyncio.ensure_future(host._abort_independent_asr(reason))
        try:
            if owns_abort:
                await asyncio.sleep(0)
            await host._reset_native_audio_turn(reason)
        finally:
            await abort

    async def _suspend_independent_asr(self, reason: str) -> None:
        host = self._host
        await host._asr_runtime.suspend(reason)
        host._invalidate_voice_pcm_sync(reason)
        await host._voice_input_registry.wait_idle()

    async def _close_independent_asr(
        self,
        *,
        next_route_mode: Literal["blocked"],
        preserve_hot_swap_audio: bool = False,
        operation_generation: int | None = None,
    ) -> None:
        from . import asr_runtime as bridge

        host = self._host
        host._ensure_asr_runtime_state()
        if operation_generation is None:
            operation_generation = host._begin_asr_route_operation()
        elif not host._asr_route_operation_matches(operation_generation):
            return
        del next_route_mode
        provider = host._independent_asr_provider
        omni_audio_bytes = host._omni_mic_audio_bytes
        host._set_microphone_route("blocked")
        if not preserve_hot_swap_audio:
            host._invalidate_voice_pcm_sync("independent_asr_close")
        else:
            host._voice_input_registry.invalidate_utterance(
                reason="independent_asr_close",
            )
        async def finish_close() -> None:
            async with host._voice_input_pipeline_transition_lock:
                if not host._asr_route_operation_matches(operation_generation):
                    return
                pipeline_cleanup = (
                    bridge.AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                        host,
                        nr_enabled=host._voice_input_noise_reduction_enabled,
                    )
                )
            host._independent_asr_provider = None
            host._independent_asr_route_key = None
            await host._voice_input_registry.wait_idle()
            # A successor start advances the route generation and installs its
            # own cancellation-safe close before its first suspension. Once
            # that happens, this retired operation must not re-read the shared
            # runtime and close the successor it no longer owns.
            if host._asr_route_operation_matches(operation_generation):
                await host._asr_runtime.close()
            await asyncio.shield(pipeline_cleanup)
            if omni_audio_bytes:
                logger.info(
                    "[%s] microphone route metrics provider=%s omni_mic_audio_bytes=%d",
                    host.lanlan_name,
                    provider or "blocked",
                    omni_audio_bytes,
                )

        close_cleanup = host._schedule_core_asr_cleanup(
            finish_close(),
            name="core-independent-asr-close",
        )
        # Original images in this speech window belong only to this route. Previously cleanup waited for the next
        # _begin_core_multimodal_turn; ending an episode with sharing active before speech
        # could retain eight full-size base64 images on the persistent character manager, and
        # next episode's ASR buffers mixed in old frames, displacing its own opening frames.
        # Route-identity boundaries end their lifecycle.
        #
        # Clear synchronously: no await from operation_generation check above to here,
        # and create_task has not yielded, so no identity recheck is needed. Provider/route_key
        # clearing, _asr_runtime.close(), pipeline shutdown, and metrics belong to main's
        # finish_close(), whose transition lock and operation_generation fence distinguish
        # successor turns on the same connection more precisely than duplicated checks here.
        host._prerecord_visual_frames = []
        host._latest_independent_visual_frame = None
        await asyncio.shield(close_cleanup)

    async def apply_voice_input_noise_reduction(self, enabled: bool) -> bool:
        """Make a mid-session noise-reduction toggle reach the live microphone.

        The settings endpoint used to update only
        ``OmniRealtimeClient._audio_processor``, but every microphone frame now
        passes through this Core-owned :class:`VoiceInputAudioPipeline` FIRST,
        and that pipeline is built once per session start. It also downsamples
        PC audio to 16 kHz, so the Omni processor downstream sees 16 kHz and
        skips RNNoise entirely -- and independent-ASR routes never reach the
        Omni processor at all. The toggle therefore did nothing at all until
        some later session rebuilt this pipeline, while the endpoint reported
        success (Codex P2).

        Replacing rather than mutating is deliberate and already the house
        pattern here: session start does exactly this when the persisted value
        differs, and the PCM ingress paths guard on
        ``host._voice_input_audio_pipeline is not pipeline_ref``, so frames
        in flight against the old processor are discarded instead of being
        mixed with the new one. A DSP stage being switched on or off mid-stream
        is precisely when dropping the in-flight frame is what you want.

        Returns True when the pipeline was actually rebuilt.
        """
        from . import asr_runtime as bridge

        host = self._host

        host._ensure_asr_runtime_state()
        nr_enabled = bool(enabled)
        transition_lock = getattr(
            host,
            "_voice_input_pipeline_transition_lock",
            None,
        )
        if transition_lock is None:
            transition_lock = asyncio.Lock()
            host._voice_input_pipeline_transition_lock = transition_lock

        async def transition() -> bool:
            async with transition_lock:
                if host._voice_input_audio_pipeline.nr_enabled == nr_enabled:
                    host._voice_input_noise_reduction_enabled = nr_enabled
                    return False
                pipeline_cleanup = (
                    bridge.AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                        host,
                        nr_enabled=nr_enabled,
                    )
                )
                # Registry/PCM gates read this field as the installed contract,
                # never as intent. Keep the old value if construction fails.
                host._voice_input_noise_reduction_enabled = nr_enabled
            await asyncio.shield(pipeline_cleanup)
            return True

        transition_task = bridge.AsrRuntimeMixin._schedule_core_asr_cleanup(
            host,
            transition(),
            name="core-voice-input-pipeline-transition",
        )
        return await asyncio.shield(transition_task)

    async def _reconcile_independent_asr_after_core_change(self) -> None:
        host = self._host
        host._ensure_asr_runtime_state()
        core_type = str(getattr(host, "core_api_type", "") or "").strip().lower()
        if core_type == host._independent_asr_route_key:
            # A same-provider hot swap can promote a fresh Realtime session
            # while the microphone route key remains unchanged. Reapply the
            # current abstract route so the replacement inherits the visual
            # delivery policy without restarting ASR or touching PCM routing.
            host._set_microphone_route(host._asr_route_mode)
            return
        await host._start_independent_asr_if_enabled(
            str(getattr(host, "input_mode", "audio") or "audio"),
            preserve_hot_swap_audio=True,
        )

    def _asr_recovery_notice_is_current(self, event) -> bool:
        """Recovery notices retain their captured lease, including after failure."""
        host = self._host
        return event.recovery_id is None or (
            event.lease_generation is not None
            and event.lease_generation == host._voice_lease_generation
            and event.route_generation is not None
            and event.route_generation == host._capture_ingress_token().route_generation
            and host._voice_lease_owner == "core"
            and not host._voice_lease_hard_muted
        )

    @staticmethod
    def _asr_recovery_notice_details(event) -> dict:
        if event.recovery_id is None:
            return {}
        return {
            "recovery_id": event.recovery_id,
            "lease_generation": event.lease_generation,
            "route_generation": event.route_generation,
            "session_epoch": (
                event.recovery_session_epoch
                if event.recovery_session_epoch is not None else event.session_epoch
            ),
            "buffering": event.buffering,
        }

    async def _send_core_asr_status(self, event: AsrStatusEvent) -> None:
        host = self._host
        source_identity = host._capture_core_asr_operation_identity()
        async with host._asr_notification_lock:
            current_token = host._core_asr_identity_ingress_token(source_identity)
            if (
                not host._core_asr_operation_identity_matches(source_identity)
                or event.session_epoch
                != current_token.session_epoch
                or (
                    event.ingress_token is not None
                    and event.code
                    in {
                        "ASR_INDEPENDENT_FAILED",
                        "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
                    }
                    and not host._voice_input_recovery_failure_is_current(
                        source_identity,
                        event.session_epoch,
                        event.ingress_token,
                    )
                )
            ):
                return
            if not host._asr_recovery_notice_is_current(event):
                return
            delivery_failure = event.code in {
                "ASR_INPUT_DELIVERY_FAILED", "ASR_INPUT_DELIVERY_UNCERTAIN",
            }
            # Independent-ASR failures can arrive through two notification
            # paths for the same runtime event: the failure callback emits the
            # status before revoking the lease, then the worker callback may
            # publish its queued status after that callback returns.  Keep the
            # pre-revoke ordering, but keep separate per-plane delivery
            # ledgers for the primary and recovery notices.  A retry can then
            # fill only the plane that failed, while the route-operation
            # generation lets a later recovery episode reuse the same session
            # epoch without being hidden by an old ledger.
            independent_failure_notice = None
            independent_failure_progress = None
            if event.code in {
                "ASR_INDEPENDENT_FAILED",
                "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
            }:
                independent_failure_notice = (
                    event.code,
                    event.provider,
                    event.session_epoch,
                    host._asr_route_operation_generation,
                )
                stored_progress = getattr(
                    host, "_voice_independent_failure_delivery", None
                )
                if (
                    stored_progress is None
                    or stored_progress[0] != independent_failure_notice
                ):
                    stored_progress = (
                        independent_failure_notice,
                        {"primary": set(), "recovery": set()},
                    )
                    host._voice_independent_failure_delivery = stored_progress
                independent_failure_progress = stored_progress[1]
                if all(
                    plane in independent_failure_progress["primary"]
                    for plane in ("display_delivered", "voice_owner_settled")
                ) and all(
                    plane in independent_failure_progress["recovery"]
                    for plane in ("display_delivered", "voice_owner_settled")
                ):
                    return
            # The failure callback may rebase the token's route generation
            # while moving the route to ``blocked``.  The subsequent worker
            # status still carries the original token, so using the full
            # event/operation identity here would treat one failure as two
            # notices.  Session epoch plus code/provider is the stable
            # identity of one runtime failure; a later recovery creates a
            # new epoch before it can reuse this key.
            notice = (event.code, event.provider, event.session_epoch)
            if (delivery_failure
                    and getattr(host, "_voice_delivery_failure_notice", None) == notice):
                return
            status_details = {
                "provider": event.provider,
                "session_epoch": event.session_epoch,
            }
            if event.reason:
                status_details["reason"] = event.reason
            if event.code in {
                "ASR_INDEPENDENT_FAILED",
                "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
            }:
                status_details["lease_generation"] = (
                    event.ingress_token.lease_generation
                    if event.ingress_token is not None
                    else host._voice_lease_generation
                )
            delivered = await host._send_voice_control_status(
                json.dumps(
                    {
                        "code": event.code,
                        "details": {
                            **status_details,
                            **host._asr_recovery_notice_details(event),
                        },
                    }
                ),
                progress=(None, independent_failure_progress["primary"])
                if independent_failure_progress is not None
                else None,
                still_current=lambda: (
                    host._core_asr_operation_identity_matches(source_identity)
                    and host._asr_recovery_notice_is_current(event)
                ),
            )
            if (delivery_failure and any(delivered)
                    and host._core_asr_operation_identity_matches(source_identity)):
                host._voice_delivery_failure_notice = notice
            if event.code == "ASR_INDEPENDENT_READY":
                logger.info("[voice-recovery] transport_ready session_epoch=%s", event.session_epoch)
                # A transport-ready callback is not sufficient on its own:
                # the lease or route may have changed while the ASR task was
                # connecting.  Only advertise readiness for the currently
                # owned, unmuted independent route and a live session.
                ready_allowed = host._voice_input_ready_is_current(
                    source_identity,
                    event.session_epoch,
                )
                if not ready_allowed:
                    logger.info("[voice-recovery] ready_suppressed session_epoch=%s", event.session_epoch)
                    return
                # Re-capture immediately before emission to fence changes
                # made while preparing the notification.
                if not host._voice_input_ready_is_current(
                    source_identity,
                    event.session_epoch,
                ):
                    logger.info("[voice-recovery] ready_suppressed_stale session_epoch=%s", event.session_epoch)
                    return
                logger.info("[voice-recovery] ready_emitting session_epoch=%s lease_generation=%s", event.session_epoch, host._voice_lease_generation)
                await host._send_voice_control_status(
                    json.dumps({"code": "VOICE_INPUT_READY", "details": {"session_epoch": event.session_epoch, "lease_generation": host._voice_lease_generation}}),
                    still_current=lambda: host._voice_input_ready_is_current(
                        source_identity,
                        event.session_epoch,
                    ),
                )
            elif event.code in {"ASR_INDEPENDENT_FAILED", "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE"}:
                logger.info("[voice-recovery] failure session_epoch=%s code=%s", event.session_epoch, event.code)
                # The original status send above is an await; re-check before
                # publishing the recovery-failure identity used by the frontend.
                recovery_lease_generation = (
                    event.ingress_token.lease_generation
                    if event.ingress_token is not None
                    else host._voice_lease_generation
                )
                if not host._voice_input_recovery_failure_is_current(
                    source_identity,
                    event.session_epoch,
                    event.ingress_token,
                ):
                    logger.info(
                        "[voice-recovery] failure_suppressed_stale session_epoch=%s lease_generation=%s",
                        event.session_epoch,
                        recovery_lease_generation,
                    )
                    return
                logger.info(
                    "[voice-recovery] failure_emitting session_epoch=%s lease_generation=%s",
                    event.session_epoch,
                    recovery_lease_generation,
                )
                await host._send_voice_control_status(
                    json.dumps(
                        {
                            "code": "VOICE_INPUT_RECOVERY_FAILED",
                            "details": {
                                "session_epoch": event.session_epoch,
                                "lease_generation": recovery_lease_generation,
                                "reason": "ASR_INDEPENDENT_FAILED",
                            },
                        }
                    ),
                    progress=(None, independent_failure_progress["recovery"]),
                    still_current=lambda: host._voice_input_recovery_failure_is_current(
                        source_identity,
                        event.session_epoch,
                        event.ingress_token,
                    ) and host._asr_recovery_notice_is_current(event),
                )
