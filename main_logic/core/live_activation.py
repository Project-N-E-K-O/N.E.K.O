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
"""Keep a gated microphone local while no Live conversation is active."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from main_logic.voice_input.activation import ActivationState
from ._shared import logger

# A stream can last longer than this. Bound silence if a terminal never arrives.
_REPLY_STALL_SECONDS = 30.0


def defer_live_start(host, session, instructions, *, native_audio):
    """Keep the logical session, but do not create a billable connection yet."""
    if getattr(session, "supports_activation_standby", False) is not True:
        return False
    factory = getattr(host, "_voice_session_activation_factory", None)
    enforced = factory is not None and getattr(factory, "enforce", True) is True
    if (
        not enforced
        and getattr(host, "_voice_session_activation_required", False) is not True
    ):
        return False
    session.instructions = instructions
    session._native_audio = native_audio
    session.waiting_for_voice_activation = True
    return True


async def _connect_on_wake(session, current):
    """Attach a valid Gemini summary to just this handshake, never to reconnects."""
    original = session.instructions
    summary = getattr(session, "pending_wake_summary", None)
    async with AsyncExitStack() as stack:
        instructions = original
        if summary is not None:
            key, text, guard = summary
            try:
                async with asyncio.timeout(0.25):
                    allowed = await stack.enter_async_context(guard())
            except TimeoutError:
                allowed = False
            if not current():
                return False
            if session.pending_wake_summary is summary:
                session.pending_wake_summary = None
                if allowed:
                    # Never replay a billable setup when a handshake is ambiguous.
                    session.last_wake_summary_id = key
                    instructions = f"{original}\n{text}"
        try:
            await session.connect(instructions, native_audio=session._native_audio)
        finally:
            if instructions is not original:
                # The SDK adapter normally saves its prompt on the client.
                session.instructions = original
        return current()


async def resume_live(host, session, token):
    """Called by the single PCM writer after the existing activation gate.

    Do not install an idle-disconnect marker: those belong to server timeouts.
    Leave all microphone buffers and retry decisions with the existing writer.
    """
    generation = host._capture_voice_session_activation_generation()
    operation = host._capture_core_asr_operation_identity()

    def current():
        return (
            host.session is session
            and host.is_active
            and host._voice_lease_owner == "core"
            and host._asr_route_mode in ("native", "independent")
            and not getattr(host, "session_closed_by_server", False)
            and host._core_asr_operation_identity_matches(operation)
            and host._capture_voice_session_activation_generation() == generation
            and (token is None or token == host._capture_ingress_token())
            and host._voice_input_accepts_pcm()
        )

    async with host._core_voice_session_swap_lock:
        if not current():
            return False
        if not session.waiting_for_voice_activation:
            return session.ws is not None
        if session.ws is not None:
            return False
        success = False
        try:
            async with asyncio.timeout(
                host._native_activation_reconnect_timeout_s
            ) as wake:
                if not await _connect_on_wake(session, current):
                    return False
                if not await host._restart_message_handler_after_session_reconnect(
                    session
                ):
                    return False
                if not current():
                    return False
                if (
                    getattr(session, "supports_deferred_context", False) is True
                    and getattr(host, "pending_context_appends", None)
                    and not await host._flush_context_at_voice_activation(
                        current, deadline=wake.when()
                    )
                ):
                    return False
            session.waiting_for_voice_activation = False
            if host._asr_route_mode == "native":
                host._voice_activation_native_output_identity = (
                    generation,
                    session,
                    session._connection_generation,
                )
            success = True
            return True
        except Exception as exc:
            logger.warning("Live activation failed (%s)", type(exc).__name__)
            # SDKs and websockets raise different handshake exceptions.
            # No audio was submitted. The activation writer owns the single
            # retry and its output_not_sent notification. Never retry here.
            return False
        finally:
            if not success:
                session.waiting_for_voice_activation = True
                await session.close()


def _standby_required(host, runtime):
    if runtime is None:
        return getattr(host, "_voice_session_activation_degraded", False) is True
    return runtime.state in (ActivationState.WAITING, ActivationState.UNAVAILABLE)


def schedule_live_standby(host, session):
    """Reconcile the current socket on either a gate change or a promotion."""
    if (
        getattr(session, "supports_activation_standby", False) is not True
        or session.waiting_for_voice_activation
        or host.session is not session
    ):
        return
    runtime = getattr(host, "_voice_session_activation_runtime", None)
    if not _standby_required(host, runtime):
        return
    generation = host._capture_voice_session_activation_generation()
    host._schedule_core_asr_cleanup(
        park_live(host, session, generation, runtime, session._connection_generation),
        name="voice-session-live-standby",
    )


async def park_live(host, session, generation, runtime, connection):
    """Retire only the physical connection that actually became idle."""

    def current():
        return (
            host.session is session
            and host._voice_session_activation_runtime is runtime
            and host._capture_voice_session_activation_generation() == generation
            and _standby_required(host, runtime)
            and session._connection_generation == connection
            and not getattr(host, "session_closed_by_server", False)
        )

    loop = asyncio.get_running_loop()
    last_progress = loop.time()
    last_output = session._ai_recent_activity_time

    def draining():
        nonlocal last_progress, last_output
        if (
            runtime is None
            or runtime.state is ActivationState.UNAVAILABLE
            or session._fatal_error_occurred
        ):
            return False
        if runtime.output_inflight or runtime.pending_output_bytes:
            return True
        if not session.live_reply_pending():
            return False
        if last_output != session._ai_recent_activity_time:
            last_output = session._ai_recent_activity_time
            last_progress = loop.time()
        return loop.time() - last_progress < _REPLY_STALL_SECONDS

    # Microphone idle and reply completion are different boundaries. Never hold
    # the swap lock while waiting for a reply or for authorized PCM to drain.
    while current() and not session.waiting_for_voice_activation:
        if draining():
            await asyncio.sleep(0.05)
            continue
        async with host._core_voice_session_swap_lock:
            if not current() or session.waiting_for_voice_activation:
                return
            if draining():
                continue
            session.waiting_for_voice_activation = True
            await session.close()
            if (
                host.session is session
                and getattr(host, "pending_session", None) is not None
            ):
                await host._drop_renewal_preparation()
            return
