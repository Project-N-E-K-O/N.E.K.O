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
"""Order terminal session actions while retaining the manager's ownership fences.

The manager retains each task, connection and retirement record. This coordinator
orders cancellation, handoff and physical cleanup without taking ownership of
a successor's resources.
"""

import asyncio
import inspect
import json
from collections.abc import Callable

from fastapi import WebSocketDisconnect

from config.ws_events import WsEventType
from main_logic.proactive_delivery import DELIVERY_RETRACTED_KEY
from main_logic.session_state import (
    bump_manager_user_session_abandon_epoch,
    end_manager_session_start,
    set_manager_hot_swap_imminent,
    set_manager_session_active,
    set_manager_session_ready,
)

from ._collaborator import SessionCollaborator
from ._shared import _ORPHAN_SESSION_REAPER_TASKS, logger
from .session_records import Retirement, SessionIdentity, discard_buffered_inputs


class SessionShutdownCoordinator(SessionCollaborator):
    """Disconnect, silence handling and ownership-aware cleanup."""

    __slots__ = ()
    _slot = "_session_shutdown"

    async def handle_silence_timeout(self, *, expected_session=None):
        """Handle voice-input silence timeout: automatically close the session while keeping the Live2D display"""

        host = self._host
        try:
            if expected_session is not None:
                if expected_session is host.pending_session:
                    logger.info("⏭️ handle_silence_timeout: expected_session is pending_session, delegating to pending teardown")
                    await host._teardown_pending_session_from_lifecycle_callback(expected_session)
                    return
                if expected_session is not host.session:
                    logger.info("⏭️ handle_silence_timeout: expected_session stale, skipping")
                    return
            logger.warning(f"[{host.lanlan_name}] 检测到长时间无语音输入，自动关闭session")

            # Silent closure is the authoritative suppression boundary; never retain partial candidate audio.
            async with host.hot_swap_cache_lock:
                # Re-check: a hot-swap could have completed while we waited for the lock.
                if expected_session is not None and expected_session is not host.session and expected_session is not host.pending_session:
                    logger.info("⏭️ handle_silence_timeout: expected_session stale after acquiring cache lock, skipping")
                    return
                if host.hot_swap_audio_cache:
                    cached_duration_ms = host.hot_swap_audio_cache.duration_ms
                    host.hot_swap_audio_cache.clear()
                    logger.info(
                        "🗑️ 静默超时：已清空 %s ms 热切换音频缓存",
                        cached_duration_ms,
                    )

            # Re-check before websocket side-effects
            if expected_session is not None and expected_session is not host.session and expected_session is not host.pending_session:
                logger.info("⏭️ handle_silence_timeout: expected_session stale before WS send, skipping")
                return

            # Deriving the payload needs no socket, so it is hoisted out of the
            # display-socket guard: the lease holder must hear the microphone
            # teardown even when the display socket is already gone. Closing a
            # chat window leaves mgr.websocket pointing at the dead socket until
            # that disconnect's voice handover repoints it, and the silence
            # timeout can fire inside exactly that window.
            def _timeout_session_current() -> bool:
                # Re-evaluated after each await below: nothing here holds host.lock.
                return expected_session is None or (
                    expected_session is host.session
                    or expected_session is host.pending_session
                )

            session_for_reason = expected_session or host.session or host.pending_session
            # The type the session itself enabled the timeout on (the realtime
            # client still reads an empty type on the lanlan route as free), so
            # the notice names the same cause. No model-name check of its own here.
            timeout_api_type = str(
                getattr(session_for_reason, "_effective_api_type", "")
                or getattr(session_for_reason, "_api_type", "")
                or getattr(host, "core_api_type", "")
                or ""
            ).lower()
            is_free_timeout = timeout_api_type == "free"
            timeout_reason_code = (
                "free_api_silence_timeout" if is_free_timeout else "silence_timeout"
            )
            # Snapshot the lease this timeout is speaking to, BEFORE the sends
            # below await. Compared again just before the fan-out.
            #
            # Connection id only, deliberately NOT the lease generation: the
            # generation is bumped by the SAME holder on every hard_mute /
            # hard_unmute / focus_suppress / focus_resume / lease_sync
            # (asr_runtime.py _handle_voice_input_control). Including it makes a
            # user muting during the display send look like a lease handover, so
            # the teardown is skipped while end_session below still runs -- the
            # backend closes the session and the recorder never hears about it,
            # which is the exact zombie microphone this fan-out exists to
            # prevent. Identity is what decides whether we are still talking to
            # the same window; its mute state is not.
            voice_lease_identity = getattr(host, "_voice_lease_connection_id", "")
            if is_free_timeout:
                # Pure display toast; send_status guards its own socket.
                await host.send_status(json.dumps({"code": "FREE_API_AUTO_CLOSE_VOICE"}))
            auto_close_payload = WsEventType.AUTO_CLOSE_MIC.frame(
                reason_code=timeout_reason_code,
                api_type=timeout_api_type,
                message=f"{host.lanlan_name}检测到长时间无语音输入，已自动关闭麦克风"
            )
            # The toast above awaits without host.lock, so a replacement session
            # can take over meanwhile; the display stops whatever microphone is
            # live on auto_close_mic, so a stale timeout must not send it there.
            if (
                _timeout_session_current()
                and host.websocket
                and hasattr(host.websocket, 'client_state')
                and host.websocket.client_state == host.websocket.client_state.CONNECTED
            ):
                try:
                    await host.websocket.send_json(auto_close_payload)
                except WebSocketDisconnect:
                    # Isolated: a display socket that dies between the CONNECTED
                    # check and the send must not skip the fan-out below, nor
                    # the end_session that follows it.
                    pass
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "[%s] auto_close_mic display push failed: %s",
                        host.lanlan_name,
                        e,
                    )
            # Re-validate before targeting the LEASE holder. Codex P2: the sends
            # above await and nothing here holds ``host.lock``, so a replacement
            # session can be installed during them -- and _send_to_voice_owner
            # resolves the owner socket at CALL time, so this old timeout's
            # auto_close_mic would land on the NEW recorder and stop a
            # microphone the user just opened. Reproduced: with the lease moved
            # mid-send, the fresh recorder received the stale teardown.
            #
            # end_session below is guarded by expected_session and refuses on
            # its own, which is precisely why the damage was frontend-only and
            # invisible from the backend. It still runs: a stale timeout has
            # nothing to close, and the guard is what decides that.
            #
            # The lease holder is the window with the live hardware; the
            # current socket may be a newer chat window with no microphone.
            # Game owner exempt, mirroring _revoke_lease_for_blocked_route.
            # (The FREE_API_AUTO_CLOSE_VOICE send_status above stays
            # current-socket-only on purpose: it is a pure toast.)
            session_still_current = _timeout_session_current()
            lease_still_current = voice_lease_identity == getattr(
                host, "_voice_lease_connection_id", ""
            )
            if not session_still_current or not lease_still_current:
                logger.info(
                    "⏭️ handle_silence_timeout: session/lease moved during the display send, "
                    "skipping the recorder teardown (session_current=%s lease_current=%s)",
                    session_still_current,
                    lease_still_current,
                )
            elif getattr(host, "_voice_lease_owner", "none") != "game":
                send_to_voice_owner = getattr(host, "_send_to_voice_owner", None)
                if callable(send_to_voice_owner):
                    await send_to_voice_owner(auto_close_payload)

            await host.end_session(by_server=True, expected_session=expected_session)

        except Exception as e:
            logger.error(f"处理静默超时时出错: {e}")

    async def handle_connection_error(self, message=None, *, expected_session=None):
        from . import lifecycle as bridge

        host = self._host
        message_text = str(message) if message is not None else ""
        try:
            _parsed = json.loads(message_text) if message_text.startswith('{') else None
        except (json.JSONDecodeError, TypeError):
            _parsed = None

        # Unclassified errors may carry no provider generation. Bind them
        # before waiting for the manager lock, not after a reconnect.
        owner = SessionIdentity.capture(host, expected_session)
        defer_native_idle_reconnect = False
        async with host.lock:
            is_pending = expected_session is not None and expected_session is host.pending_session
            if not owner.is_current(host, pending=is_pending):
                return
            if expected_session is not None:
                details = _parsed.get('details') if isinstance(_parsed, dict) else None
                failure_generation = (
                    details.get('connection_generation')
                    if isinstance(details, dict)
                    else None
                )
                current_generation = getattr(
                    expected_session, '_connection_generation', None
                )
                if (
                    isinstance(failure_generation, int)
                    and isinstance(current_generation, int)
                    and failure_generation != current_generation
                ):
                    logger.info(
                        "⏭️ handle_connection_error: connection generation stale "
                        "(failure=%s current=%s), skipping",
                        failure_generation,
                        current_generation,
                    )
                    return
            # Only flag the manager-level flag for main session errors (or unguarded calls).
            # A pending_session failure must not misclassify the main session as closed.
            if not is_pending:
                host.session_closed_by_server = True

                # Voice-session activation deliberately keeps microphone PCM
                # local while waiting. Some native providers retire an otherwise
                # healthy socket during that quiet interval. Keep the Core voice
                # lease alive for this one classified condition so the first
                # owner-authorized output can reconnect the same client before
                # replaying. Every other provider failure retains the ordinary
                # fail-closed teardown below.
                capture_activation_generation = getattr(
                    host,
                    "_capture_voice_session_activation_generation",
                    None,
                )
                activation_runtime = getattr(
                    host,
                    "_voice_session_activation_runtime",
                    None,
                )
                voice_input_accepts_pcm = getattr(
                    host,
                    "_voice_input_accepts_pcm",
                    None,
                )
                defer_native_idle_reconnect = bool(
                    isinstance(_parsed, dict)
                    and _parsed.get("code") == "API_IDLE_TIMEOUT"
                    and expected_session is not None
                    and getattr(host, "_voice_session_activation_factory", None)
                    is not None
                    and activation_runtime is not None
                    and getattr(host, "_asr_route_mode", "blocked") == "native"
                    and getattr(host, "_voice_lease_owner", "none") == "core"
                    and callable(capture_activation_generation)
                    and activation_runtime.generation
                    == capture_activation_generation()
                    and callable(voice_input_accepts_pcm)
                    and voice_input_accepts_pcm()
                )
                if defer_native_idle_reconnect:
                    host._native_activation_idle_reconnect_identity = (
                        activation_runtime.generation,
                        getattr(expected_session, "_connection_generation", None),
                    )

        if is_pending:
            logger.info("⏭️ handle_connection_error: expected_session is pending_session, delegating to pending teardown")
            await host._teardown_pending_session_from_lifecycle_callback(expected_session, message)
            return

        if defer_native_idle_reconnect:
            logger.info(
                "[%s] native provider idled while voice-session activation "
                "owns the microphone; deferring reconnect until authorized output",
                host.lanlan_name,
            )
            return

        status_code = None
        if message:
            # Pre-classified structured errors from omni_realtime_client (JSON with "code")
            # Forward them directly so the frontend sees the original code.
            if _parsed and isinstance(_parsed, dict) and _parsed.get('code'):
                status_code = _parsed.get('code')
                # Peer disconnects use the existing recovery below, which
                # supplies CHARACTER_DISCONNECTED with the configured name.
                # Forwarding this marker here would show the same toast twice.
                if status_code != 'CHARACTER_DISCONNECTED':
                    await host.send_status(message_text)
            else:
                # Same criteria, and the same ordering, the realtime close
                # path reads — from one place, so a keyword added for one
                # provider never goes missing on the other side. The details
                # payload stays this side's own: here we are holding a real
                # upstream diagnostic and echo it, where a peer-controlled
                # close reason is deliberately withheld.
                status_code = (
                    bridge.classify_provider_failure_text(message_text)
                    or "API_UNKNOWN_ERROR"
                )
                status_payload = {"code": status_code}
                if status_code in bridge.CODES_REQUIRING_MSG_DETAIL:
                    status_payload["details"] = {"msg": message_text}
                elif status_code == "API_POLICY_VIOLATION":
                    safety_code = bridge.extract_safety_violation_error_code(message_text)
                    if safety_code:
                        status_payload["details"] = {"finish_reason": safety_code}
                await host.send_status(json.dumps(status_payload))
        if not owner.is_current(host):
            return
        logger.info("💥 Realtime connection recovery requested.")
        # CHARACTER_DISCONNECTED makes a recording frontend restart the voice
        # session 7.5s later. After the free service's daily quota is spent
        # that restart is rejected every time (the server does not say when
        # the window reopens), so end the session without it; the user's next
        # manual start retries. Paid providers keep the restart: their quota
        # wording also covers recoverable per-minute 429s.
        free_quota_spent = (
            status_code == 'API_QUOTA_TIME'
            and getattr(host, 'core_api_type', '') == 'free'
        )
        await host.disconnected_by_server(
            expected_session=expected_session,
            announce_disconnect=not free_quota_spent,
        )

    async def handle_repetition_detected(self):
        """Handle the repetition-detection callback: reset Focus state, notify the frontend"""
        host = self._host
        try:
            logger.warning(f"[{host.lanlan_name}] 检测到高重复度对话")

            # Repetition recovery wiped _conversation_history — the Focus
            # accumulator charge / mode and the cadence baseline are evidence
            # from the now-erased conversation, so clear them too (symmetrical with
            # _init_renew_status's session-wide cleanup). clear_focus emits no FOCUS_EXIT:
            # a degenerate looping episode is not a coherent episode to
            # synthesize. Best-effort — never block the frontend notice.
            try:
                await host.state.clear_focus()
                host._focus_scorer.reset()
                host._master_emotion.reset()
            except Exception as _focus_err:
                logger.debug(f"[{host.lanlan_name}] focus reset on repetition failed: {_focus_err}")

            # Send a duplicate warning to the frontend using an i18n key.
            if host.websocket and hasattr(host.websocket, 'client_state') and host.websocket.client_state == host.websocket.client_state.CONNECTED:
                await host.websocket.send_json(WsEventType.REPETITION_WARNING.frame(
                    name=host.lanlan_name  # The frontend fills its i18n template with this name.
                ))

        except Exception as e:
            logger.error(f"处理重复度检测时出错: {e}")

    async def _teardown_pending_session_from_lifecycle_callback(self, expected_session, message=None):
        """Handle lifecycle callback (connection_error / silence_timeout) fired
        by a pending_session that has NOT yet been promoted to host.session.

        This avoids routing through the main session cleanup flow which would
        incorrectly kill the active main session.
        """
        host = self._host
        if message:
            message_text = str(message)
            logger.warning(f"💥 Pending session lifecycle error: {message_text}")
        else:
            logger.warning("💥 Pending session lifecycle event (silence/disconnect)")

        if expected_session is host.pending_session:
            await host._cleanup_pending_session_resources()
            await host._reset_preparation_state(clear_main_cache=True)
        else:
            # pending_session already swapped or cleaned by someone else
            logger.info("⏭️ _teardown_pending: expected_session no longer matches pending_session, skipping")

    def shutdown(self) -> None:
        """Retire manager-owned tasks on replacement or character removal.

        An ordinary session end keeps the manager and its activity tracker reusable.

        Why needed: ``_idle_session_reset_task`` is a bound-method coroutine
        holding a strong reference to ``self`` — after a config hot-reload creates
        a new LLMSessionManager to replace the old one, the old manager should be
        GC'd, but the leftover task wakes every 60s (even though it only takes the
        ``is_active==False`` early-exit branch), extending the old manager's
        lifetime indefinitely; N copies accumulate after repeated reloads.
        """
        host = self._host
        host._manager_shutdown = True
        if getattr(host, "_role_runtime", None) is not None:
            from main_logic.role_runtime.runtime import retire

            retire(host)
        task = host._idle_session_reset_task
        if task is not None and not task.done():
            task.cancel()
        host._idle_session_reset_task = None
        # Same for a follower of the TTS switch still in its cooldown.
        follow = getattr(host, "_tts_switch_follow_task", None)
        if follow is not None and not follow.done():
            follow.cancel()
        host._tts_switch_follow_task = None
        tracker = getattr(host, "_activity_tracker", None)
        if tracker is not None:
            tracker.shutdown()

    async def disconnected_by_server(self, *, expected_session=None, announce_disconnect=True):
        host = self._host
        owner = SessionIdentity.capture(host, expected_session)
        if not owner.is_current(host):
            return
        if announce_disconnect:
            await host.send_status(json.dumps({"code": "CHARACTER_DISCONNECTED", "details": {"name": host.lanlan_name}}))
            if not owner.is_current(host):
                return
        # The terminal frame stops the recorder. A display send may yield to
        # a hot swap or a reconnect even if the WebSocket itself stays open.
        await host.send_session_ended_by_server()
        if not owner.is_current(host):
            return
        host.sync_message_queue.put({'type': 'system', 'data': 'API server disconnected'})
        await host.cleanup(expected_session=expected_session)

    async def settle_session_memory_if_idle(
        self,
        callback,
        *,
        timeout_seconds: float = 15.0,
    ) -> bool:
        """Queue a memory barrier only while this manager is still idle."""
        host = self._host
        host._init_session_lifecycle_state()
        async with host.lock:
            if host.is_active or host.is_starting:
                return False
            completion = host._queue_session_end_memory_barrier(callback)
            host._idle_memory_barriers.add(completion)
            completion.add_done_callback(host._idle_memory_barriers.discard)
        waiter = host._own_cleanup_task(host._wait_for_session_end_memory_barrier(
            completion, callback, timeout_seconds=timeout_seconds,
        ))
        await asyncio.shield(waiter)
        return True

    @staticmethod
    def retain_swap_task(task: asyncio.Future) -> None:
        """Keep late closes and cancelled steps owned until their work actually ends."""
        _ORPHAN_SESSION_REAPER_TASKS.add(task)
        task.add_done_callback(SessionShutdownCoordinator._settle_swap_task)

    @staticmethod
    def _settle_swap_task(task: asyncio.Future) -> None:
        _ORPHAN_SESSION_REAPER_TASKS.discard(task)
        if not task.cancelled():
            task.exception()

    def reap_disconnected_session(self, session, listener, *, stage: str) -> None:
        """Detach the transport first, then allow a bounded listener drain."""
        host = self._host

        async def close_and_join():
            try:
                await host._close_owned_session(session)
            except Exception as exc:
                logger.debug("%s: orphan close failed: %s", stage, type(exc).__name__)
            try:
                await asyncio.wait(
                    {listener}, timeout=getattr(host, "_core_voice_listener_cancel_timeout_s", 2.0),
                )
            except (asyncio.CancelledError, Exception):
                pass

        self.retain_swap_task(asyncio.create_task(close_and_join()))

    async def retire_reconnect_listener(self, session, listener) -> bool:
        """Only the owner of both references may disconnect a stalled reconnect."""
        host = self._host
        async with host.lock:
            if host.session is not session or host.message_handler_task is not listener:
                return False
            host.session = None
            host.message_handler_task = None
            set_manager_session_active(host, False)
            set_manager_session_ready(host, False)
        self.reap_disconnected_session(session, listener, stage="session reconnect")
        return True

    async def stop_detached_voice(self, *, failure_status: dict | None = None) -> bool:
        """Stop the retired microphone route only while its empty slot is still current."""
        host = self._host
        detached = SessionIdentity.capture(host)
        if detached.session is not None:
            return False
        # ASR cleanup can outlive a complete restart, even while this caller
        # holds the voice swap lock. A late terminal frame would stop the new
        # recorder on the same WebSocket.
        await host._close_independent_asr(next_route_mode="blocked")
        if not detached.is_current(host):
            return False
        if failure_status is not None:
            await host.send_status(json.dumps(failure_status))
            if not detached.is_current(host):
                return False
        await host.send_session_ended_by_server()
        return detached.is_current(host)

    def has_accepted_end(self, owner: SessionIdentity) -> bool:
        """An accepted end already captured its producers, even before it detaches them."""
        # A physical close inside a swap also marks the connection retired.
        # Only a manager retirement transfers ownership of the entire slot.
        return any(
            record.generation == owner.generation and record.session is owner.session
            and not record.handoff_safe.is_set()
            for record in self._host._session_retirements
        )

    def owns_stopping_listener(self, owner: SessionIdentity, listener, *, operation) -> bool:
        """A new start or an accepted retirement can reserve the slot before detaching it."""
        host = self._host
        record = host._connection_record(owner.session)
        return (
            owner.is_current(host)
            and host.is_active
            and host.message_handler_task is listener
            and host._start_operation is operation
            and (record is None or not record.retired)
        )

    async def finish_interrupted_listener_stop(
        self, owner: SessionIdentity, listener, *, operation, deadline, candidate_close,
    ) -> None:
        """Settle an interrupted, pre-promotion listener stop within its original budget."""
        host = self._host
        # A multimodal handoff can cancel a speculative swap and then fail
        # before it publishes a client. The old receiver must finish unwinding
        # before we can decide whether to resume that connection.
        waiting = {listener}
        if candidate_close is not None:
            waiting.add(candidate_close)
        try:
            await asyncio.wait(waiting, timeout=max(0.0, deadline - asyncio.get_running_loop().time()))
        finally:
            # A further cancel must not leave an active client with a dead
            # receiver. Check all ownership before touching the shared slot.
            if listener.done() and not listener.cancelled():
                listener.exception()
            if self.owns_stopping_listener(owner, listener, operation=operation):
                if not listener.done():
                    # Keep the existing close-after-recv ordering. Even a slow
                    # status send must not extend this cancellation's deadline.
                    try:
                        async with asyncio.timeout_at(deadline):
                            await self.finish_listener_timeout(
                                owner, listener, TimeoutError("interrupted listener stop"), operation=operation,
                            )
                    except TimeoutError:
                        # finish_listener_timeout detaches in its finally block.
                        # Preserve the original cancellation if that cleanup times out.
                        pass
                elif host._swap_session_is_dead(owner.session):
                    host.session = None
                    host.message_handler_task = None
                    set_manager_session_active(host, False)
                    set_manager_session_ready(host, False)
                elif hasattr(owner.session, "handle_messages"):
                    host.message_handler_task = asyncio.create_task(owner.session.handle_messages())

    async def finish_listener_timeout(self, owner: SessionIdentity, listener, error: Exception, *, operation) -> None:
        """Recover from a stalled final swap without taking over a successor's client."""
        host = self._host

        def still_current():
            return self.owns_stopping_listener(owner, listener, operation=operation)

        async def close_after_exit():
            # A final swap must let the old recv() exit before the close handshake.
            try:
                await listener
            except (asyncio.CancelledError, Exception):
                pass
            if owner.session is None or host.session is owner.session:
                return
            record = host._connection_record(owner.session)
            if record is not None and record.retired:
                return
            if getattr(owner.session, "_connection_generation", None) != owner.connection_generation:
                return
            try:
                await host._close_owned_session(owner.session)
            except Exception as exc:
                logger.debug("Final Swap Sequence: old session close failed: %s", type(exc).__name__)

        try:
            if not still_current():
                return
            await host.send_status(json.dumps({"code": "INTERNAL_UPDATE_FAILED", "details": {"error": str(error)}}))
            if not still_current():
                return
            await host._cleanup_pending_session_resources()
            if still_current():
                await host._reset_preparation_state(clear_main_cache=True)
        finally:
            # No await between this last ownership check and detaching the pair.
            if still_current():
                host.session = None
                host.message_handler_task = None
                set_manager_session_active(host, False)
                set_manager_session_ready(host, False)
            # A different installed client can leave us its detached predecessor.
            # A reservation or retirement still owning that client cannot.
            record = host._connection_record(owner.session)
            if (host.session is not owner.session and host._start_operation is operation
                    and (record is None or not record.retired)):
                self.retain_swap_task(asyncio.create_task(close_after_exit()))

    def start_replacement_close(self, session, close_tasks: dict[int, asyncio.Task]) -> asyncio.Task:
        """Each swap owns one close per candidate, including repeated error paths."""
        key = id(session)
        if key not in close_tasks:
            task = asyncio.create_task(self._host._close_owned_session(session))
            close_tasks[key] = task
            self.retain_swap_task(task)
        return close_tasks[key]

    async def retire_replacement_session(
        self, session, close_tasks: dict[int, asyncio.Task], *, stage: str, start_timeout: float, handoff_ticket,
    ) -> None:
        """A voice handoff shares a deadline. Unticketed closes may outlive the caller."""
        if session is None:
            return
        close_task = self.start_replacement_close(session, close_tasks)
        if handoff_ticket is None:
            done, _ = await asyncio.wait({close_task}, timeout=start_timeout)
            if not done:
                logger.warning("Final Swap Sequence: %s close still running", stage)
                return
        else:
            remaining = handoff_ticket.deadline - asyncio.get_running_loop().time()
            # Give even an expired handoff a scheduler slice to close normally.
            done, _ = await asyncio.wait({close_task}, timeout=remaining if remaining > 0.0 else 0.01)
            if not done:
                close_task.cancel()
                done, _ = await asyncio.wait({close_task}, timeout=0.1)
            if not done:
                close_task.cancel()
                logger.warning(
                    "Final Swap Sequence: %s close ignored cancellation; retained in the owned cleanup registry",
                    stage,
                )
                return
            if close_task.cancelled():
                return
        try:
            close_task.result()
        except Exception as exc:
            logger.debug("Final Swap Sequence: %s close failed (ignored): %s", stage, type(exc).__name__)

    async def abort_voice_handoff(self, ticket, *, reason: str) -> None:
        if ticket is None:
            return
        abort = getattr(self._host, "_abort_voice_activation_handoff", None)
        if callable(abort):
            await abort(ticket, reason=reason)

    async def retire_rejected_media(
        self, session, listener, close_tasks, *, handoff_ticket, start_timeout: float,
        owns_slot: Callable[[], bool] | None = None,
    ) -> None:
        """Retire the rejected client and listener without detaching a concurrent winner."""
        host = self._host
        host._init_session_lifecycle_state()
        owner = SessionIdentity.capture(host, session)
        operation = host._start_operation

        def owns_pair():
            return (
                owner.is_current(host) and host.message_handler_task is listener
                and host._start_operation is operation and not self.has_accepted_end(owner)
                and (owns_slot is None or owns_slot())
            )

        await self.abort_voice_handoff(handoff_ticket, reason="passive_media_barrier_failed")
        async with host.lock:
            owned = owns_pair()
            if not owned and host.session is session and host.message_handler_task is listener:
                return
        if not listener.done():
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
        # Cancelling the listener may itself trigger a reconnect of this object.
        # Still close a detached predecessor when a different client took over.
        async with host.lock:
            if host.pending_session is session or (host.session is session and not (owned and owns_pair())):
                return
        closing = host._register_connection(session)
        await self.retire_replacement_session(
            session, close_tasks, stage="passive-media replacement",
            start_timeout=start_timeout, handoff_ticket=handoff_ticket,
        )
        # Cancellation and close both yield. Revalidate the pair under the lock.
        async with host.lock:
            if (not owned or host.session is not session or host._session_generation != owner.generation
                    or host._start_operation is not operation or self.has_accepted_end(owner)):
                logger.info("Final Swap Sequence: preserving concurrent session or retirement after media barrier")
                return
            # Native idle recovery can attach a socket before installing its
            # listener. Close itself can advance the generation on a dead client.
            if not owner.is_current(host) and not host._swap_session_is_dead(session):
                # The old close owns its retired record. The new connection needs
                # a live one for output callbacks and its eventual close.
                if host._connection_record(session) is closing and closing.retired:
                    host._connection_records.remove(closing)
                    host._register_connection(session)
                return
            if host.message_handler_task is not listener:
                return
            host.session = None
            host.message_handler_task = None
            set_manager_session_active(host, False)
        if await self.stop_detached_voice(failure_status={
            "code": "INTERNAL_UPDATE_FAILED",
            "details": {"error": "passive media session-update barrier failed"},
        }):
            await host._reset_preparation_state(clear_main_cache=True, from_final_swap=True)

    async def recover_hot_swap(
        self, error: BaseException, replacement, close_tasks, *, owner: SessionIdentity,
        owns_slot: Callable[[], bool], handoff_ticket, start_timeout: float,
        timed_out_audio_generation: int | None, removed_extras: list, removed_cb_backed_ids: set,
        removed_passive_cbs: list,
    ) -> asyncio.Task | None:
        """Retire the candidate and return only a listener installed by this recovery."""
        host = self._host
        cancelled = isinstance(error, asyncio.CancelledError)

        def private_candidate():
            return replacement is not None and replacement is not host.session and replacement is not host.pending_session

        dead = False
        try:
            # No other owner can close a private candidate if the caller is cancelled
            # again while aborting the handoff or sending the failure notification.
            if private_candidate():
                self.start_replacement_close(replacement, close_tasks)
            # The activation runtime may yield while releasing its output writer.
            # Keep checking the slot that the caller owned before the failed await.
            await self.abort_voice_handoff(
                handoff_ticket, reason="final_swap_cancelled" if cancelled else "final_swap_failed",
            )
            if not cancelled and owns_slot():
                if timed_out_audio_generation is not None:
                    # ASR must detach synchronously before another start can take over.
                    try:
                        async with asyncio.timeout(start_timeout):
                            await host._close_independent_asr(next_route_mode="blocked")
                    except Exception as asr_error:
                        logger.warning("Final Swap Sequence: ASR teardown failed: %s", type(asr_error).__name__)
                    if not owns_slot() or host.session is not None or host._session_generation != timed_out_audio_generation:
                        return None
                    await host.send_session_ended_by_server()
                if owns_slot():
                    await host.send_status(json.dumps({"code": "INTERNAL_UPDATE_FAILED", "details": {"error": str(error)}}))

            # Join the registered close or retire a replacement detached during the awaits.
            if private_candidate():
                await self.retire_replacement_session(
                    replacement, close_tasks, stage="cancelled replacement" if cancelled else "failed replacement",
                    start_timeout=start_timeout, handoff_ticket=handoff_ticket,
                )

            # Status, retirement and reset can each yield to a restart or reconnect.
            if not owns_slot():
                return None
            await host._cleanup_pending_session_resources()
            if not owns_slot():
                return None
            await host._reset_preparation_state(clear_main_cache=True)
            if not owns_slot():
                return None
            dead = host._swap_session_is_dead(host.session)
            if dead:
                host.session = None
                set_manager_session_active(host, False)
            if cancelled and (removed_extras or removed_passive_cbs):
                return None
            if (host.is_active and host.session and hasattr(host.session, "handle_messages")
                    and (not host.message_handler_task or host.message_handler_task.done())):
                host.message_handler_task = asyncio.create_task(host.session.handle_messages())
                return host.message_handler_task
            return None
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            # An accepted end captures this swap, detaches the client, then
            # cancels/joins the swap before admitting the next start. It owns
            # the transport, but only this attempt holds the dequeued entries.
            # Keep the rollback synchronous even if recovery itself is cancelled.
            if removed_extras or removed_passive_cbs:
                retiring = (
                    owner.generation == host._session_generation
                    and (host.session is None or owner.is_current(host))
                    and self.has_accepted_end(owner)
                )
                if dead or retiring or (owns_slot() and (cancelled or host._swap_session_is_dead(host.session))):
                    host._restore_undelivered_swap_extras(removed_extras, removed_cb_backed_ids)
                    host._restore_undelivered_swap_passive_cbs(removed_passive_cbs)

    def finish_hot_swap(
        self, new_session, *, cancelled: bool, selected_extras: list, extra_callbacks: list,
        claimed_extras: list, passive_selection: list,
    ) -> None:
        """Settle primed callbacks only if their destination survived all recovery awaits."""
        host = self._host
        if (
            extra_callbacks and selected_extras and not cancelled and new_session is not None
            and host.session is new_session and not host._swap_session_is_dead(new_session)
        ):
            # A text drain can remove a paired callback while the swap primes it.
            # A restored extra is still pending. An absent one was delivered and
            # must not be restored by a later rollback of the concurrent drain.
            queued_extras = set(map(id, host.pending_extra_replies))
            delivered_ids = {
                extra.get("_callback_delivery_id") for extra in selected_extras
                if isinstance(extra, dict) and id(extra) not in queued_extras
            }
            delivered = [cb for cb in extra_callbacks if cb.get("_callback_delivery_id") in delivered_ids]
            queued = set(map(id, host.pending_agent_callbacks))
            host._remove_swap_delivered_callbacks([cb for cb in delivered if id(cb) in queued])
            for cb in delivered:
                if id(cb) not in queued:
                    cb[DELIVERY_RETRACTED_KEY] = True
        host._release_swap_prime_passive_claims(claimed_extras)
        host._release_swap_prime_passive_claims(passive_selection)
        host._purge_undeliverable_callbacks()
        set_manager_hot_swap_imminent(host, False)
        notify_lifecycle = getattr(host, "_notify_lifecycle_changed", None)
        if callable(notify_lifecycle):
            notify_lifecycle()
        if host.final_swap_task and host.final_swap_task.done():
            host.final_swap_task = None

        if not cancelled and new_session is not None and host.session is new_session:
            # The Live writer must see both the released claims and a cleared swap flag.
            from .live_swap import schedule_passive_delivery

            schedule_passive_delivery(host)

    def _revoke_start(self, operation):
        """Invalidate publication immediately and wake all startup waiters."""
        host = self._host
        operation.valid = False
        notify_lifecycle = getattr(host, "_notify_lifecycle_changed", None)
        if callable(notify_lifecycle):
            notify_lifecycle()
        notify_slots = getattr(host, "_notify_connection_slot_changed", None)
        if callable(notify_slots):
            notify_slots()
        notify_tts_cap = getattr(host, "_notify_tts_capacity_changed", None)
        if callable(notify_tts_cap):
            notify_tts_cap()
        notify_tts_state = getattr(host, "_notify_tts_state_changed", None)
        if callable(notify_tts_state):
            notify_tts_state()

    def cancel_waiting_replacement(self, operation):
        """Cancel only an uninstalled replacement, leaving the predecessor alone."""
        host = self._host
        if (
            operation is not host._start_operation or not operation.valid
            or operation.finished.is_set() or operation.previous_session is None
            or operation.previous_session is not host.session
        ):
            return
        bump_manager_user_session_abandon_epoch(host)
        self._revoke_start(operation)
        # The start owns its reservation and finally block. Its wait on the
        # predecessor's memory settlement is shielded from this cancellation.
        if operation.task is not asyncio.current_task():
            operation.task.cancel("session start retired")

    def request_end_session(
        self, by_server=False, *, expected_session=None, reset_starting_count=True,
        after_memory_settlement=None, memory_settlement_timeout=15.0,
        preserve_pending_input=False,
    ):
        """Accept and bind an end request without a scheduling or lock gap."""
        host = self._host
        host._init_session_lifecycle_state()
        session = getattr(host, "session", None)
        operation = getattr(host, "_start_operation", None)
        if expected_session is not None and expected_session is not session:
            return host._own_cleanup_task(asyncio.sleep(0))
        caller = asyncio.current_task()
        if (by_server and session is not None and operation is not None
                and operation.valid and not operation.finished.is_set()
                and session is operation.previous_session and operation.task is not caller):
            # The predecessor's delayed server end must reuse its retirement,
            # not revoke the replacement that already reserved this slot.
            reset_starting_count = False
            preserve_pending_input = True
        if (by_server and reset_starting_count and session is None
                and operation is not None and operation.valid
                and not operation.finished.is_set() and operation.task is not caller):
            # A server callback without a live target cannot retire the new
            # start's TTS handler, pending input or producer children either.
            return host._own_cleanup_task(asyncio.sleep(0))
        # Accept user intent even when teardown of these resources is already
        # owned by another end request. Starts waiting for that handoff must stop.
        if not preserve_pending_input:
            clear_stickers = getattr(host, "_clear_pending_stickers", None)
            if callable(clear_stickers):
                clear_stickers()
        if not by_server and reset_starting_count:
            bump_manager_user_session_abandon_epoch(host)
        tts = host._snapshot_tts_runtime()
        for previous in reversed(host._session_retirements):
            if previous.generation == host._session_generation and (
                previous.session is session or session is None
            ) and previous.tts is tts and (
                not reset_starting_count or previous.resets_operation
            ) and (
                not callable(after_memory_settlement)
                or previous.memory_callback is after_memory_settlement
            ):
                host._retry_session_retirement(previous)
                return previous.task
        # A server-side cleanup callback may be stale while a new start is
        # still preparing. A user end, a server end with a live target, or
        # startup's own failure cleanup can revoke that start operation.
        if reset_starting_count and operation is not None and (
            not by_server or session is not None or operation.task is caller
        ):
            self._revoke_start(operation)
        retired_operation = (
            operation if reset_starting_count and operation is not None and not operation.valid else None
        )
        record = Retirement(
            host._session_generation, retired_operation,
            session, getattr(host, "websocket", None),
            getattr(host, "message_handler_task", None),
            tts, caller, bool(getattr(host, "is_active", False)),
        )
        record.resets_operation = reset_starting_count
        record.pending_inputs = tuple(host.pending_input_data) + tuple(
            getattr(host, "_pending_input_flush_batch", ())
        )
        record.memory_callback = after_memory_settlement
        record.preparation = getattr(host, 'background_preparation_task', None)
        record.swap = getattr(host, 'final_swap_task', None)
        host._session_retirements.append(record)
        if session is not None:
            connection = host._register_connection(session)
            connection.retired = True
        if record.tts is not None:
            host._retire_tts_runtime(record.tts)
        record.retry_kwargs = dict(
            by_server=by_server, reset_starting_count=reset_starting_count,
            after_memory_settlement=after_memory_settlement,
            memory_settlement_timeout=memory_settlement_timeout,
            preserve_pending_input=preserve_pending_input,
        )
        record.task = host._own_cleanup_task(host._retire_session_resources(record, **record.retry_kwargs))
        return record.task

    def retry_session_retirement(self, record: Retirement) -> None:
        host = self._host
        # A failed isolation remains owned, but is retryable. Never pretend
        # that an exception proves physical release or a safe handoff.
        if (record.task is not None and record.task.done()
                and not record.handoff_safe.is_set()):
            record.handoff_error = None
            record.handoff_finished.clear()
            record.task = host._own_cleanup_task(host._retire_session_resources(record, **record.retry_kwargs))

    async def retire_session_resources(self, record: Retirement, **kwargs):
        # Keep the overridable manager hook inside the failure boundary.
        host = self._host
        try:
            return await host._retire_session_resources_owned(record, **kwargs)
        except BaseException as exc:
            if not record.handoff_safe.is_set() and record.handoff_error is None:
                record.handoff_error = exc
            raise
        finally:
            record.handoff_finished.set()

    async def _drain_retiring_producers(self, record: Retirement):
        """Detach only the captured generation and join its writers before handoff."""
        host = self._host
        # Internal replacement and a user cancel can target different parts of
        # the same startup. Their state handoffs remain strictly ordered.
        for predecessor in tuple(host._session_retirements):
            if predecessor is record:
                break
            host._retry_session_retirement(predecessor)
            await predecessor.handoff_finished.wait()
        close_tasks = []
        operation = record.operation
        # Cancellation is requested before waiting. The manager retains this
        # worker even when an end/cleanup caller itself gets cancelled.
        producers = set()
        if operation is not None and not operation.finished.is_set():
            producers.update(operation.children)
            # The caller may be a receive loop whose finally waits for this
            # retirement. Fence the operation and join its phases, not that
            # long-lived caller's unrelated cleanup.
            if operation.task is not record.initiating_task:
                operation.task.cancel("session start retired")
        for task in (record.listener, record.preparation, record.swap):
            if task is not None and task is not record.initiating_task:
                producers.add(task)
        connection = host._connection_record(record.session) if record.session is not None else None
        if connection is not None:
            producers.update(connection.callbacks - {record.initiating_task})
        for task in producers:
            if not task.done():
                task.cancel()
        async with host.lock:
            owns_state = host._session_generation == record.generation and (
                host.session is record.session or (record.state_detached and host.session is None)
            )
            if owns_state:
                host.session = None
                record.state_detached = True
                set_manager_session_active(host, False)
                host._notify_lifecycle_changed()
                host._notify_turn_idle()
                if host.message_handler_task is record.listener:
                    host.message_handler_task = None
        if record.session is not None:
            from main_logic.role_runtime.runtime import session_ended

            session_ended(host, record.session)
        if connection is not None:
            close_tasks.append(host._close_connection_record(
                connection, initiating_task=record.initiating_task,
            ))
        if producers:
            # A cancellation-resistant writer is NOT handoff-safe. New starts
            # time out on their own shared deadline while this owner keeps it.
            await asyncio.gather(*producers, return_exceptions=True)
        if operation is not None and operation.task is not record.initiating_task:
            await operation.finished.wait()
        if operation is not None:
            for candidate in host._connection_records:
                if candidate.operation is operation and not candidate.closed:
                    close_tasks.append(host._close_connection_record(candidate))
        return owns_state, close_tasks

    async def _clear_retired_state(
        self, record: Retirement, *, reset_starting_count: bool, preserve_pending_input: bool,
    ) -> bool:
        """A retry must not detach ASR or discard successor inputs twice."""
        host = self._host
        operation = record.operation
        owns_state = True
        if not record.asr_detached:
            host._reset_proactive_gate()
            host.clear_speech_playback_gains()
            try:
                await host._close_independent_asr(next_route_mode="blocked")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                record.handoff_error = exc
                logger.error("Session ASR teardown failed before handoff: %s", type(exc).__name__)
                # _close_independent_asr detaches manager-owned callbacks
                # before awaiting provider cleanup. A post-detach cleanup
                # error is reported to the current end request, but it must
                # not pin the next session behind a historical failure.
            record.asr_detached = True
            owns_state = host.session is None and host._session_generation == record.generation
        if owns_state:
            if record.was_active and not record.renewal_complete:
                try:
                    await host._init_renew_status()
                    record.renewal_complete = True
                except Exception as exc:
                    record.handoff_error = exc
                    logger.error("Session renewal failed during retirement: %s", type(exc).__name__)
                owns_state = host.session is None and host._session_generation == record.generation
        if owns_state and not record.stream_state_cleared:
            if record.was_active:
                host._activity_tracker.on_voice_mode(False)
            host._audio_stream_epoch += 1
            host._clear_audio_stream_queue("end_session")
            host._cancel_audio_stream_worker("end_session")
            host._reset_voice_echo_suppression_cache()
            async with host.input_cache_lock:
                if host._session_generation == record.generation and host.session is None:
                    if reset_starting_count or record.was_active:
                        set_manager_session_ready(host, False)
                        if not preserve_pending_input:
                            # Inputs queued for a waiting successor arrived
                            # after this end was accepted and belong to it.
                            retired_input_ids = {id(item) for item in record.pending_inputs}
                            discard_buffered_inputs(
                                host.pending_input_data, discard_if=lambda item: id(item) in retired_input_ids,
                            )
                        host._clear_pending_context_appends()
            async with host.lock:
                if reset_starting_count and host._start_operation is operation:
                    end_manager_session_start(host, reset_count=True)
            host._reset_tts_retry_state()
            host.last_time = None
            end_hold = getattr(host, "_end_session_dispatch_hold", None)
            if callable(end_hold):
                end_hold()
            record.stream_state_cleared = True
        return owns_state

    async def _settle_retired_session(
        self, record: Retirement, *, by_server, after_memory_settlement, memory_settlement_timeout,
    ) -> None:
        host = self._host
        if callable(after_memory_settlement) and not record.memory_boundary_sent:
            try:
                if record.memory_settled:
                    # The connector already wrote this session. Retry only
                    # the failed local isolation, not terminal settlement.
                    result = after_memory_settlement()
                    if inspect.isawaitable(result):
                        await result
                    record.memory_completion = None
                else:
                    if record.memory_completion is None or record.memory_completion.done():
                        def settled_callback():
                            record.memory_settled = True
                            return after_memory_settlement()

                        record.memory_completion = host._queue_session_end_memory_barrier(settled_callback)
                    await host._wait_for_session_end_memory_barrier(
                        record.memory_completion, after_memory_settlement,
                        timeout_seconds=memory_settlement_timeout,
                    )
                record.memory_boundary_sent = True
            except Exception as exc:
                record.handoff_error = exc
                logger.error("Session memory settlement failed during retirement: %s", type(exc).__name__)
        elif record.was_active and not callable(after_memory_settlement) and not record.memory_boundary_sent:
            host.sync_message_queue.put(host._session_end_message())
            record.memory_boundary_sent = True
        if not by_server and record.was_active and record.session is not None and not record.departure_notified:
            try:
                await host.send_status(json.dumps({
                    "code": "CHARACTER_LEFT", "details": {"name": host.lanlan_name},
                }))
                record.departure_notified = True
            except Exception as exc:
                record.handoff_error = exc
                logger.error("Session departure notification failed: %s", type(exc).__name__)

    async def retire_session_resources_owned(
        self, record: Retirement, *, by_server, reset_starting_count, after_memory_settlement,
        memory_settlement_timeout, preserve_pending_input,
    ) -> None:
        """Publish safe handoff before waiting for physical socket and worker exit."""
        host = self._host
        owns_state, close_tasks = await self._drain_retiring_producers(record)
        if owns_state:
            owns_state = await self._clear_retired_state(
                record, reset_starting_count=reset_starting_count,
                preserve_pending_input=preserve_pending_input,
            )
        # Release ledger entries that pointed into the retired session's queue.
        # Prune rather than clear: a replacement session may already have
        # staged (and recorded) attachments while this teardown was awaiting.
        # That replacement case is why the prune exists, so it stays outside the
        # ``owns_state`` guard, which by this point requires ``session is None``.
        host._prune_request_staged_images()
        # TTS owns and drains its handler; physical worker exit is independent.
        if record.tts is not None:
            handler = record.tts.handler
            if handler is not None and handler is not record.initiating_task and not handler.done():
                handler.cancel()
                await asyncio.gather(handler, return_exceptions=True)
        if owns_state:
            await self._settle_retired_session(
                record, by_server=by_server, after_memory_settlement=after_memory_settlement,
                memory_settlement_timeout=memory_settlement_timeout,
            )
        if not owns_state or (
            (not record.was_active or record.renewal_complete)
            and (not callable(after_memory_settlement) or record.memory_boundary_sent)
        ):
            record.handoff_safe.set()
        record.handoff_finished.set()
        if record.tts is not None and record.tts.cleanup_task is not None:
            close_tasks.append(record.tts.cleanup_task)
        cleanup_errors = []
        if close_tasks:
            results = await asyncio.gather(*close_tasks, return_exceptions=True)
            cleanup_errors = [
                result for result in results if isinstance(result, BaseException)
            ]
        record.cleanup_complete.set()
        # Retain unresolved isolation and live resources, not a lifetime-long
        # history of closed sockets and completed operations.
        host._connection_records[:] = [item for item in host._connection_records if not item.closed]
        host._session_retirements[:] = [
            item for item in host._session_retirements
            if not item.cleanup_complete.is_set()
            or not item.handoff_safe.is_set()
            or (item.memory_completion is not None and not item.memory_completion.done())
        ]
        if record.handoff_error is not None:
            raise RuntimeError("Session end handoff failed") from record.handoff_error
        if cleanup_errors:
            raise cleanup_errors[0]

    async def end_session(
        self, by_server=False, *, expected_session=None, reset_starting_count=True,
        after_memory_settlement=None, memory_settlement_timeout=15.0,
        preserve_pending_input=False,
    ):
        """Wait for safe handoff with bounded cleanup grace; retain slow resources."""
        host = self._host
        task = host.request_end_session(
            by_server=by_server, expected_session=expected_session,
            reset_starting_count=reset_starting_count,
            after_memory_settlement=after_memory_settlement,
            memory_settlement_timeout=memory_settlement_timeout,
            preserve_pending_input=preserve_pending_input,
        )
        await host._wait_session_end(task)

    async def cleanup(self, expected_websocket=None, *, expected_session=None, reset_starting_count=True):
        host = self._host
        host._init_session_lifecycle_state()
        socket = host.websocket if expected_websocket is None else expected_websocket
        if host.websocket is not None and host.websocket is not socket:
            return
        if expected_session is not None and host.session is not expected_session:
            return
        operation = host._start_operation
        preserve_replacement = (
            expected_websocket is None and operation is not None
            and operation.valid and not operation.finished.is_set()
            and operation.task is not asyncio.current_task()
            and (host.session is None or host.session is operation.previous_session)
        )
        if (reset_starting_count and operation is not None
                and operation.websocket is socket and not operation.finished.is_set()
                and not preserve_replacement):
            # Disconnect is terminal intent for this requester, unlike a
            # targetless server-side config cleanup. Revoke before the first
            # await so retirement owns its startup children and TTS resources.
            self._revoke_start(operation)
        generation = host._session_generation
        try:
            await host.end_session(by_server=True, expected_session=expected_session,
                                   reset_starting_count=reset_starting_count)
        except Exception as exc:
            # Disconnect is terminal for this socket even when physical close
            # failed. The retirement registry retains unsafe resources and
            # capacity; unbinding below still obeys socket/generation identity.
            logger.warning("Session disconnect cleanup failed: %s", exc)
        # A microphone pause uses end_session directly. Only a matching
        # disconnected transport may unbind the chat socket, after rechecking
        # both the connection and conversation ownership behind the lock.
        def unbind():
            if (not preserve_replacement and host._session_generation == generation
                    and host.websocket is socket):
                host.websocket = None
        if getattr(host, 'websocket_lock', None):
            async with host.websocket_lock:
                unbind()
        else:
            unbind()
