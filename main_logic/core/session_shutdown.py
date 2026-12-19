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

SessionOwnershipMixin still owns retirement records, task lifetimes and wait
budgets. A disconnect must not revoke a replacement session or a new socket.
"""

import asyncio
import json

from ._collaborator import SessionCollaborator
from ._shared import logger
from .session_records import SessionIdentity


class SessionShutdownCoordinator(SessionCollaborator):
    """Disconnect, silence handling and ownership-aware cleanup."""

    __slots__ = ()
    _slot = "_session_shutdown"

    async def handle_silence_timeout(self, *, expected_session=None):
        """Handle voice-input silence timeout: automatically close the session while keeping the Live2D display"""
        from . import lifecycle as bridge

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
            auto_close_payload = {
                "type": "auto_close_mic",
                "reason_code": timeout_reason_code,
                "api_type": timeout_api_type,
                "message": f"{host.lanlan_name}检测到长时间无语音输入，已自动关闭麦克风"
            }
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
                except bridge.WebSocketDisconnect:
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
                await host.websocket.send_json({
                    "type": "repetition_warning",
                    "name": host.lanlan_name  # The frontend fills its i18n template with this name.
                })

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
