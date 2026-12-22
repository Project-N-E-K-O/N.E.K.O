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
"""Direct proactive output, paced callback delivery and playback gates.

The manager keeps the shared queues for passive reads and session swaps.
Resolve its existing hooks at each delivery boundary, including after awaits.
"""

import asyncio
from typing import Any, Callable

from config.ws_events import WsEventType
from main_logic.proactive_delivery import CALLBACK_ACTION_KEY, limit_callback_freshness

from ._collaborator import SessionCollaborator
from ._shared import logger
from .callback_delivery import CallbackDelivery
from .proactive_context import ProactiveContextAssembler


def _callback_source(callback: dict) -> str:
    """Classify by the producer's routing contract, independently of wording."""
    channel = callback.get("channel")
    metadata = callback.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    if (
        channel == "plugin:memo_reminder" and metadata.get("event_type") == "reminder_fired"
        and metadata.get("reminder_id")
    ):
        return "reminder"
    if callback.get("origin") == "task_result":
        return "result"
    if callback.get("plugin_push"):
        return "ambient"
    if channel == "nekopower" and metadata.get("nekopower_kind") in ("question", "receipt", "correction"):
        return "result"
    if callback.get("task_id"):
        # character_runtime may choose neutral event wording for a plugin task.
        # It still distinguishes that receipt from a plugin-initiated push.
        if channel == "user_plugin" and callback.get("plugin_push") is False:
            return "result"
        if callback.get("context_type") == channel:
            if channel in ("self_settings", "nekopower_enable"):
                return "result"
            if channel == "toolkit" and metadata.get("toolkit_turn_check_reason"):
                # The session filter also enforces the original turn serial and deadline.
                return "result"
    return "ambient"


class ProactiveDeliveryCoordinator(SessionCollaborator):
    """Coordinate direct turns and callback delivery for one session manager."""

    __slots__ = ("_callbacks",)
    _slot = "_proactive_delivery"

    @property
    def callbacks(self) -> CallbackDelivery:
        """Bind callback delivery only if this manager actually receives cues."""
        if not hasattr(self, "_callbacks"):
            self._callbacks = CallbackDelivery(self._host)
        return self._callbacks

    def resume_after_takeover(self, host: Any) -> None:
        """Release only this host's existing binding, including on partial or copied managers."""
        if host is self._host and hasattr(self, "_callbacks"):
            self._callbacks.resume_after_takeover()

    def bind_callback_action(self, callback: dict) -> None:
        """Bind before pacing. Only host routing fields distinguish an owed reply."""
        if CALLBACK_ACTION_KEY in callback or callback.get("delivery_mode") == "passive":
            return
        from main_logic.role_runtime import settings

        if not settings.enabled():
            return
        from main_logic.role_runtime.actions import capture

        source = _callback_source(callback)
        if source == "ambient" and callback.get("plugin_push") and not settings.full_enabled():
            # Plugins were promised that a push waits while she is resting and
            # survives the user's next line. By default the pacing queue alone
            # decides, with the deadlines documented for ``push_message``.
            return
        action = capture(
            self._host, "callback", source=source, scope="turn" if source == "ambient" else "role",
        )
        if source == "ambient":
            # Only optional openings on a live legacy host keep the original TTL.
            # Results and reminders still need a ticket to survive TTL and check reloads.
            if action.owner is None and action.current():
                return
            limit_callback_freshness(callback)
        callback[CALLBACK_ACTION_KEY] = action

    def callback_input_busy(self, callbacks) -> bool:
        """Only observe speech here. The release filter already checked each ticket."""
        if not any(CALLBACK_ACTION_KEY in cb for cb in callbacks):
            return False
        from main_logic.role_runtime.actions import user_input_idle

        return not user_input_idle(self._host)

    def callback_attempt(self, callbacks):
        """One rendered batch owns one speech attempt. The queue owns coalescing.

        Even when a fact survives the next turn, its current rendering does not.
        A mixed prompt must still satisfy its most restrictive member.
        """
        sources = {cb[CALLBACK_ACTION_KEY].source for cb in callbacks if CALLBACK_ACTION_KEY in cb}
        if not sources:
            return None
        from main_logic.role_runtime.actions import capture

        source = "ambient" if "ambient" in sources else "reminder" if "reminder" in sources else "result"
        return capture(self._host, "callback_speech", source=source, scope="turn")

    def _proactive_round_owned(self, round_id: str | None) -> bool:
        """Whether ``round_id`` still owns the proactive round; ``None`` opts out.

        Session teardown retires the round ID but keeps ``current_speech_id``,
        so SID guards alone cannot see a retired round.
        """
        host = self._host
        return round_id is None or (
            getattr(host, "_proactive_screenshot_request_id", None) == round_id
            and getattr(getattr(host, "state", None), "proactive_round_id", None) == round_id
        )

    async def prepare_proactive_delivery(
        self, min_idle_secs: float = 10.0, *, round_id: str | None = None,
    ) -> bool:
        """Pre-checks before Phase 2 streaming + speech_id generation. Returns True if it's OK to proceed."""
        # The historical module owns the clock and loop hooks.
        from . import proactive as bridge

        host = self._host

        def _user_active_recently() -> bool:
            now = bridge.time.time()
            activity_times = (
                host.last_user_activity_time,
                host.last_user_engagement_time,
            )
            return any(
                timestamp is not None
                and now - float(timestamp) < min_idle_secs
                for timestamp in activity_times
            )

        def _user_engaged_recently() -> bool:
            now = bridge.time.time()
            timestamp = host.last_user_engagement_time
            return (
                timestamp is not None
                and now - float(timestamp) < min_idle_secs
            )

        def _round_owned() -> bool:
            # Keep the original class lookup for late patches and unbound
            # calls on partial managers, including checks after an await.
            return bridge.ProactiveMixin._proactive_round_owned(host, round_id)

        if not _round_owned():
            return False
        if host.is_goodbye_silent():
            logger.info("[%s] prepare_proactive_delivery: goodbye silent", host.lanlan_name)
            return False
        # Early preemption check before any await/sid mutation prevents a user taking over just after entry
        # from having user_sid overwritten by current_speech_id later. Default reset() ignores active
        # phases to protect incidental auto-start resets, while end_session forces clearing via force=True.
        # This short circuit ignores reset semantic differences, merely abandoning preempted
        # proactive rounds earlier.
        if host.state.is_proactive_preempted():
            logger.info("[%s] prepare_proactive_delivery: preempted before claim", host.lanlan_name)
            return False
        if _user_active_recently():
            logger.info("[%s] prepare_proactive_delivery: user active recently", host.lanlan_name)
            return False
        if host.is_active and isinstance(host.session, bridge.OmniRealtimeClient):
            logger.info("[%s] prepare_proactive_delivery: voice session active", host.lanlan_name)
            return False
        if not host.websocket:
            return False
        try:
            if (hasattr(host.websocket, 'client_state')
                    and host.websocket.client_state != host.websocket.client_state.CONNECTED):
                return False
        except Exception:
            # ws state introspection failed — fall through to the remaining gates.
            pass
        auto_started_session = False
        auto_start_activity_baseline = None
        if not host.session or not hasattr(host.session, '_conversation_history'):
            try:
                await host.start_session(host.websocket, new=False, input_mode='text')
                auto_started_session = True
                auto_start_activity_baseline = host.last_user_activity_time
            except asyncio.CancelledError as exc:
                if not host._consume_start_retirement_cancellation(exc):
                    raise
                logger.info("[%s] prepare_proactive_delivery: session start cancelled", host.lanlan_name)
                return False
            except Exception as e:
                logger.warning("[%s] prepare_proactive_delivery: session start failed: %s", host.lanlan_name, e)
                return False
            if not host.session or not hasattr(host.session, '_conversation_history'):
                return False
            # Costly auto-start await; recheck user preemption.
            if host.state.is_proactive_preempted():
                logger.info("[%s] prepare_proactive_delivery: preempted during auto-start", host.lanlan_name)
                return False
        # ``finish_proactive_delivery`` must stage the committed text before
        # terminal signals and cannot insert an await there. Pay the first
        # corpus read here, before the proactive turn is claimed or visible.
        try:
            from memory.anti_repeat import get_anti_repeat_corpus
            await get_anti_repeat_corpus().apreload(host.lanlan_name)
        except Exception as exc:  # pragma: no cover - best-effort cache
            logger.debug("[AntiRepeat] proactive preload skipped: %s", exc)
        async with host.lock:
            # Recheck under lock: USER_INPUT rotates sid under host.lock, setting sticky preempt
            # before mutation; never write current_speech_id after preemption.
            if not _round_owned() or host.state.is_proactive_preempted():
                logger.info("[%s] prepare_proactive_delivery: preempted in claim lock", host.lanlan_name)
                return False
            # UI-only engagement does not rotate the proactive SID, so repeat
            # the shared idle check after session startup and lock waiting.
            if auto_started_session:
                user_active_before_claim = _user_engaged_recently() or (
                    host.last_user_activity_time != auto_start_activity_baseline
                    and _user_active_recently()
                )
            else:
                user_active_before_claim = _user_active_recently()
            if user_active_before_claim:
                logger.info(
                    "[%s] prepare_proactive_delivery: user active before claim",
                    host.lanlan_name,
                )
                return False
            # A turn she starts herself: the toolkit refuses calls from it.
            claim_sid = bridge.rotate_manager_speech_id(
                host, str(bridge.uuid4()), assistant_initiated=True
            )
            claim_user_engagement_time = host.last_user_engagement_time
        # State machine formally claims turn. Subscribers (diagnostics/frontend sync) now
        # observe proactive_sid matching current_speech_id.
        round_payload = {"round_id": round_id} if round_id is not None else {}
        await host.state.fire(bridge.SessionEvent.PROACTIVE_CLAIM, sid=claim_sid, **round_payload)
        if not _round_owned():
            return False
        # ``fire`` may wait for the state-machine write lock. UI-only
        # engagement does not rotate ``current_speech_id``, so without this
        # post-await check a click arriving in that window would be treated as
        # the baseline for the new proactive turn. Callers return immediately
        # when prepare says False, so clean up the claim here.
        if (
            host.state.is_proactive_preempted(claim_sid)
            or host.last_user_engagement_time != claim_user_engagement_time
        ):
            logger.info(
                "[%s] prepare_proactive_delivery: user engaged while claiming",
                host.lanlan_name,
            )
            await host.state.fire(bridge.SessionEvent.PROACTIVE_DONE, **round_payload)
            return False
        return True

    async def feed_tts_chunk(
        self,
        text: str,
        expected_speech_id: str | None = None,
        expected_user_engagement_time: Any = Ellipsis,
        expected_round_id: str | None = None,
        *,
        first_output_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Feed text to the TTS pipeline only, without sending it to the frontend display.

        expected_speech_id: if not None and it doesn't match the current
        current_speech_id (meaning the caller's turn has been taken over by another
        path, e.g. the user interrupted during proactive streaming), drop this
        chunk and return. The check happens inside the lock to stay atomic with
        the enqueue, so proactive text can't be mislabeled with the new turn's
        speech_id and flow into the user's normal reply audio.

        expected_user_engagement_time: when supplied (including an expected
        ``None``), drop if genuine UI engagement advanced while this call waited
        for the TTS lock. Returns whether the chunk was accepted.

        expected_round_id: when supplied, drop if the proactive round was retired
        (e.g. by a session restart) while this call waited for the TTS lock.
        """
        from . import proactive as bridge

        host = self._host
        if getattr(host, "_takeover_active", False):
            return False
        if not bridge.ProactiveMixin._proactive_round_owned(host, expected_round_id):
            return False
        if not host.use_tts:
            return True
        async with host.tts_cache_lock:
            if getattr(host, "_takeover_active", False):
                return False
            if not bridge.ProactiveMixin._proactive_round_owned(host, expected_round_id):
                logger.debug("feed_tts_chunk drop: proactive round retired len=%d", len(text))
                return False
            if expected_speech_id is not None and host.current_speech_id != expected_speech_id:
                logger.debug(
                    "feed_tts_chunk drop: expected_sid=%s current_sid=%s len=%d",
                    expected_speech_id, host.current_speech_id, len(text),
                )
                return False
            if (
                expected_user_engagement_time
                is not Ellipsis
                and host.last_user_engagement_time
                != expected_user_engagement_time
            ):
                logger.debug(
                    "feed_tts_chunk drop: user engagement advanced "
                    "expected=%s current=%s len=%d",
                    expected_user_engagement_time,
                    host.last_user_engagement_time,
                    len(text),
                )
                return False
            # The caller supplies this guard only before its first output.
            if first_output_allowed is not None and not first_output_allowed():
                return False
            if host.tts_ready and host.tts_thread and host.tts_thread.is_alive():
                try:
                    host._enqueue_tts_text_chunk(host.current_speech_id, text)
                except Exception as e:
                    logger.warning(f"⚠️ feed_tts_chunk 失败: {e}")
                    return False
            else:
                host.tts_pending_chunks.append((host.current_speech_id, text))
                # Restart dead workers with 12s cooldown, avoiding reconnect storms.
                if host.tts_thread and not host.tts_thread.is_alive():
                    host._respawn_tts_worker()
            return True

    async def finish_proactive_delivery(
        self,
        full_text: str,
        expected_speech_id: str | None = None,
        action_note: str | None = None,
        source_tag: str | None = None,
        vision_screenshot_b64: str | None = None,
        expected_user_engagement_time: Any = Ellipsis,
        expected_round_id: str | None = None,
        vision_consent_epoch: int | None = None,
        *,
        text_still_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Wrap-up after streaming completes: deliver the full text in one shot + record history + TTS/turn end signals.

        expected_speech_id: if not None and it no longer matches
        current_speech_id after entering _proactive_write_lock, the user
        interrupted and took over the turn between the end of the Phase 2 stream
        and finish (stream_text cleared the queue + rotated the sid). In that case
        the frontend/history/TTS end signals must all be skipped, or the proactive
        text bubble would appear after the user's reply, history would be
        polluted, and TTS done would wrongly terminate the user's in-progress
        reply.

        expected_user_engagement_time: when supplied (including an expected
        ``None``), skip the commit if genuine UI engagement advanced before the
        final commit boundary. The caller must clear any TTS chunk already queued
        before this check.

        expected_round_id: when supplied, skip the commit if the proactive round
        was retired (e.g. by a session restart). Rechecked at the publish
        boundary, because teardown keeps ``current_speech_id`` unchanged.

        action_note: optional; when non-empty it is appended to the tail of that
        AIMessage's content in _conversation_history (history-only — never enters
        send_character_response or TTS). Used to leave "what song was actually
        played / what content was shared / where it came from" as metadata for
        the LLM to see next turn, so when the user asks "what was that song just
        now" the AI isn't clueless — remembering only what it said but not what
        it did. Construction logic in
        ``config.prompts.prompts_proactive.build_proactive_action_note``.

        vision_screenshot_b64: optional; the screen this proactive round obtained
        when a vision model was available (the caller passes it whenever a
        screenshot was captured, regardless of which channel the talk landed on).
        Staged onto the session (NOT committed into history as an image) only on a
        genuine commit, so the user's NEXT text reply folds it in as leading
        visual context — the conversation model otherwise sees only the proactive
        text and can't tell what was on screen. Passing None clears any previously
        staged screenshot, so a new proactive round always discards the prior
        cache (and may fill a fresh one). The session enforces a short TTL
        (``_PROACTIVE_SCREENSHOT_TTL_SECONDS``) on the staged screenshot at
        injection time. Staging happens inside the sid-guard
        below, so a user takeover (sid change → early return) never stages a
        screenshot for an undelivered turn.

        vision_consent_epoch: the screen-consent revocation epoch this round
        started under. A revocation since then keeps the screenshot out of the
        slot even if consent was granted again meanwhile; the session re-checks
        the same rule before the screenshot reaches the model. None binds the
        epoch current at staging time.

        Returns True when genuinely persisted, False when skipped due to a sid
        change. The caller uses this to short-circuit downstream side effects
        (_record_proactive_chat / topic usage / surfaced reflection etc.), so
        undelivered content is never recorded as "delivered".
        """
        from . import proactive as bridge

        host = self._host
        async with host._proactive_write_lock:
            if expected_speech_id is not None and host.current_speech_id != expected_speech_id:
                logger.info(
                    "[%s] finish_proactive_delivery skip: sid changed (expected=%s current=%s)，用户已接管本轮",
                    host.lanlan_name, expected_speech_id, host.current_speech_id,
                )
                return False
            if not bridge.ProactiveMixin._proactive_round_owned(host, expected_round_id):
                logger.info(
                    "[%s] finish_proactive_delivery skip: proactive round retired",
                    host.lanlan_name,
                )
                return False
            if (
                expected_user_engagement_time
                is not Ellipsis
                and host.last_user_engagement_time
                != expected_user_engagement_time
            ):
                logger.info(
                    "[%s] finish_proactive_delivery skip: user engagement advanced "
                    "(expected=%s current=%s)",
                    host.lanlan_name,
                    expected_user_engagement_time,
                    host.last_user_engagement_time,
                )
                return False
            # Freeze commit turn_id: host.lock protects current_speech_id, outside
            # _proactive_write_lock. User preemption through handle_new_message/stream_text before
            # send_character_response could rotate sid, and its default current_speech_id lookup
            # would assign this proactive bubble to the user's new turn, mixing frontend grouping.
            # expected_speech_id already passed through phase2 and was just validated;
            # use that stable snapshot.
            commit_sid = expected_speech_id or host.current_speech_id
            # What tells a user turn that begins during the awaits below from
            # this one: its input moves the engagement time, its reply the sid.
            # getattr: managers built without ``__init__`` (bare test managers).
            engagement_at_commit = getattr(host, "last_user_engagement_time", None)
            # Pin ordinary proactive output to its own origin.
            bridge.mark_turn_origin(host, commit_sid, 'proactive')
            # Enter COMMITTING. send_character_response rechecks after its own final await and
            # before synchronous queue writing, preventing stale bubbles even if UI
            # engagement occurs during state.fire or Focus-bubble cleanup.
            #
            round_payload = (
                {"round_id": expected_round_id} if expected_round_id is not None else {}
            )
            await host.state.fire(bridge.SessionEvent.PROACTIVE_COMMITTING, **round_payload)
            publication_times: list[float] = []
            observation = {
                "reply_id": bridge.uuid4().hex,
                "origin": {"kind": "unknown", "is_proactive": True, "plugin_id": None, "task_id": None},
                "audio_expected": bool(host.use_tts),
                "started": False,
                "closed": False,
                "lifecycle": "proactive_direct",
            }

            def may_publish() -> bool:
                if not bridge.ProactiveMixin._proactive_round_owned(host, expected_round_id):
                    return False
                # Only the caller knows whether text is the first output:
                # enabling TTS does not mean it accepted the first chunk.
                if text_still_allowed is not None and not observation["started"]:
                    return text_still_allowed()
                return True

            token = bridge.conversation_reply_observation.set(observation)
            try:
                published = await host.send_character_response(
                    full_text,
                    is_first_chunk=True,
                    turn_id=commit_sid,
                    expected_speech_id=expected_speech_id,
                    expected_user_engagement_time=expected_user_engagement_time,
                    on_published=publication_times.append,
                    publish_if=(
                        may_publish
                        if expected_round_id is not None or text_still_allowed is not None
                        else None
                    ),
                )
            except (asyncio.CancelledError, Exception) as exc:
                if observation["started"]:
                    try:
                        host._close_external_reply_observation(
                            observation,
                            "interrupted" if isinstance(exc, asyncio.CancelledError) else "failed",
                        )
                    except Exception:
                        logger.warning("Failed to close proactive reply observation", exc_info=True)
                raise
            finally:
                bridge.conversation_reply_observation.reset(token)
            if published is None:
                logger.info(
                    "[%s] finish_proactive_delivery skip: final publish guard rejected",
                    host.lanlan_name,
                )
                return False

            # Flush per-turn AI-text buffer to activity tracker. The regular
            # /api/proactive_chat path doesn't call handle_proactive_complete
            # (only the agent-direct-reply path in main_server.py does), so
            # without this the buffer would carry the proactive text forward
            # and contaminate the next user-initiated turn's AI message.
            if observation["started"]:
                host._close_external_reply_observation(observation, "completed")
            host._flush_ai_turn_text_to_tracker(turn_type="proactive_reply")

            if host.session and hasattr(host.session, '_conversation_history'):
                # action_note enters history only, never frontend send_character_response
                # or TTS. Empty full_text with nonempty notes currently cannot occur
                # (proactive requires text), but concatenation still handles it defensively.
                history_text = full_text
                additional_kwargs = {
                    "anti_repeat_response_id": str(commit_sid),
                    "dialog_source": "proactive",
                }
                if action_note:
                    note = action_note.strip()
                    if note:
                        history_text = f"{full_text}\n{note}" if full_text else note
                        # Persist only the visible character count, never a
                        # second copy of either the reply or the hidden note.
                        additional_kwargs["anti_repeat_visible_text_length"] = str(
                            len(full_text)
                        )
                response_id = str(commit_sid)
                host.session._conversation_history.append(
                    bridge.AIMessage(
                        content=history_text,
                        additional_kwargs=additional_kwargs,
                    )
                )
                try:
                    from memory.anti_repeat_effects import (
                        mark_anti_repeat_response_delivered,
                    )

                    mark_anti_repeat_response_delivered(
                        host.lanlan_name,
                        response_id,
                        now=publication_times[0] if publication_times else None,
                    )
                except Exception as _exc:  # pragma: no cover
                    logger.debug(
                        "[AntiRepeatEffects] delivered response link skipped: %s",
                        type(_exc).__name__,
                    )
                ProactiveContextAssembler.for_manager(host).stage_screenshot(
                    vision_screenshot_b64, vision_consent_epoch,
                )

            # Split anti-repeat corpus updates: synchronous memory update **before** ending signals,
            # without await/cancellation points; persistence afterward. Immediate user responses must
            # already score against newly delivered text, while cancellation during persistence awaits
            # would skip TTS cleanup and both turn ends. Splitting meets both opposing requirements.
            #
            # LLM self-metadata notes do not count as repetition. Source-push channels (songs)
            # inherently use templates; including them pollutes FG windows and shifts other channels'
            # repetition baselines. Exempt ANTI_REPEAT_EXEMPT_SOURCE_TAGS, symmetric
            # with outbound BM25 exemptions.
            staged_anti_repeat = None
            if source_tag not in bridge.ANTI_REPEAT_EXEMPT_SOURCE_TAGS:
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    staged_anti_repeat = get_anti_repeat_corpus().stage_output(
                        host.lanlan_name,
                        full_text,
                        is_proactive=True,
                        now=publication_times[0] if publication_times else None,
                    )
                except Exception as _exc:  # pragma: no cover
                    logger.debug("[AntiRepeat] stage proactive skipped: %s", _exc)
            if host.use_tts and host.tts_thread and host.tts_thread.is_alive() and not host._tts_done_queued_for_turn:
                try:
                    # Only for this delivery's turn: a user turn begun meanwhile
                    # has its own speech, which this signal would cut off.
                    await host._request_tts_done_for_turn("finish_proactive_delivery", expected_speech_id=commit_sid)
                except Exception:
                    # TTS done-signal is best-effort; the delivery itself already succeeded.
                    pass

            turn_end_msg = WsEventType.SYSTEM.frame(data='turn end')
            if (
                host.current_speech_id == commit_sid
                and getattr(host, "last_user_engagement_time", None) == engagement_at_commit
            ):
                # Carried as by every other turn end, though a turn she
                # starts herself has no task tools to act through.
                if host._close_turn_tool_state():
                    turn_end_msg['acted_through_tools'] = True
            else:
                # The user began a turn while this one was being delivered
                # (the sends and the TTS signal above are awaited). Its words
                # and its tool calls are that turn's, which closes them itself
                # when it ends. Nor may this turn end have cross_server check
                # that turn by it: it carries none of that turn's marks, and a
                # task done through a tool would be dispatched again. The
                # callback kind ends a turn without a check (without setting
                # proactive_kind='agent_callback', so cross_server treats it as
                # ordinary proactive chatter during tail merges).
                turn_end_msg['data'] = 'turn end agent_callback'
            proof = getattr(host, '_chat_original_turns', {}).get(str(commit_sid or ''))
            if proof:
                turn_end_msg['chat_original_id'] = proof['recordId']
            host.sync_message_queue.put(turn_end_msg)
            try:
                await host._get_dialogue_output().send_turn_end(
                    turn_end_msg, desktop_payload=WsEventType.SYSTEM.frame(data='turn end'),
                )
            except Exception:
                # Turn-end push is best-effort; the client may have gone away.
                pass

            # Persist after every ending signal (memory updated immediately on delivery above),
            # **detached without awaiting**. Delivery is already visible, but return True below
            # is callers' accounting receipt (break reminders/mini-game invites use it to mark
            # sources consumed). Awaiting inserts cancellation between delivered and reported-delivered;
            # CancelledError is BaseException, bypassing except Exception below
            # and causing the same reminder to resend.
            if staged_anti_repeat is not None:
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    get_anti_repeat_corpus().flush_staged_detached(staged_anti_repeat)
                except Exception as _exc:  # pragma: no cover
                    logger.debug("[AntiRepeat] flush proactive skipped: %s", _exc)
        # Never log private proactive text with logger; use local print fallback.
        logger.info("[%s] Proactive stream delivered (text_len=%d)", host.lanlan_name, len(full_text or ""))
        print(f"[{host.lanlan_name}] Proactive stream delivered: {(full_text or '')[:40]}…")
        return True

    def on_voice_playback_signal(self, *, playing: bool, **meta) -> None:
        """Handle a FRONTEND-reported audio playback boundary.

        ``playing=True`` (voice_play_start) → real audio started; close the
        voice inject gate. ``playing=False`` (voice_play_end) → the browser's
        audio queue fully drained (she actually stopped talking) → open the
        gate and let the manager release the next cue. Re-fires
        ``trigger_agent_callbacks`` on end so a cue deferred mid-playback is
        delivered promptly rather than waiting for the next response.done.
        """
        from . import proactive as bridge

        host = self._host
        host._voice_playback_active = bool(playing)
        if playing:
            host._voice_playback_started_ts = bridge.time.monotonic()
        try:
            host.lifecycle_bus.emit(
                "voice_play_start" if playing else "voice_play_end", **meta
            )
        except Exception:
            logger.exception("[%s] lifecycle_bus emit failed", host.lanlan_name)
        if not playing and host.pending_agent_callbacks:
            # A cue deferred while she was speaking (gate busy at release) can
            # now go out — but honor the manager's min-gap so this retry doesn't
            # start the next proactive turn with ZERO gap right at audio end.
            # Parity with the manager's own post-playback pump, which also
            # waits min_gap (Codex P2). trigger_agent_callbacks re-gates itself,
            # so a fire that lands while she's speaking again just defers.
            try:
                delay = max(0.0, float(host.proactive_manager.min_gap_s))
            except Exception:
                delay = 0.0
            if delay <= 0.0:
                host._fire_task(host.trigger_agent_callbacks())
            else:
                try:
                    bridge.asyncio.get_running_loop().call_later(
                        delay, lambda: host._fire_task(host.trigger_agent_callbacks())
                    )
                except RuntimeError:
                    host._fire_task(host.trigger_agent_callbacks())

    def _is_voice_playing(self) -> bool:
        """Time-bounded read of the playback gate. Auto-clears a stuck
        ``_voice_playback_active`` when no voice_play_end has arrived within
        ``_VOICE_PLAYBACK_STALE_S`` (frontend disconnect/refresh mid-playback),
        so the voice inject gate can never wedge proactive delivery forever."""
        from . import proactive as bridge

        host = self._host
        if not host._voice_playback_active:
            return False
        if bridge.time.monotonic() - host._voice_playback_started_ts > host._VOICE_PLAYBACK_STALE_S:
            logger.warning(
                "[%s] voice playback gate watchdog: no voice_play_end after %.0fs; clearing stuck flag",
                host.lanlan_name, host._VOICE_PLAYBACK_STALE_S,
            )
            host._voice_playback_active = False
            return False
        return True

    def _schedule_proactive_retry(self, delay: float) -> asyncio.TimerHandle | None:
        """Schedule a delayed ``trigger_agent_callbacks`` so a cb left in
        pending_agent_callbacks (e.g. the voice media-stream deferral path) is
        retried even when nothing else would drive it — the manager has already
        emptied its queue and its inflight timeout only pumps manager-queued
        items, and a media failure before response.create means no
        response.done / voice_play_end arrives to re-fire trigger."""
        from . import proactive as bridge

        host = self._host
        try:
            return bridge.asyncio.get_running_loop().call_later(
                max(0.0, float(delay)),
                lambda: host._fire_task(host.trigger_agent_callbacks()),
            )
        except RuntimeError:
            host._fire_task(host.trigger_agent_callbacks())
            return None

    def _can_release_proactive(self) -> bool:
        """Manager-release gate, mirroring the defer conditions in
        ``trigger_agent_callbacks`` so cues stay UNDER manager ordering
        (coalescing/priority) until they can actually be delivered — rather
        than being released into the inner trigger, deferred, and parked in
        ``pending_agent_callbacks`` outside the manager (Codex P2).

        Returns False while: audio is playing (frontend gate), the SM is not
        IDLE (another proactive/greeting turn owns it), or the session still
        has a reply in progress (``session_reply_in_progress``: _is_responding,
        which covers the realtime response.created→voice_play_start window the
        playback gate can't see, plus an offline/text reply that is live,
        guard-paused or awaiting its completion — exactly where
        try_start_proactive would deny the claim)."""
        from . import proactive as bridge

        host = self._host
        # Keep plugin respond cues under bounded/coalescing queue ownership for
        # the whole game session, including automatic watch-together transitions.
        if getattr(host, "_takeover_active", False):
            return False
        if host.is_goodbye_silent():
            return False
        # Time-bounded read (NOT the raw _voice_playback_active flag): if the
        # frontend dropped voice_play_end, _is_voice_playing() self-heals after
        # the playback watchdog, so a stuck flag can't make can_release return False
        # forever and wedge the queue in an endless busy-recheck (Codex P1).
        if host._is_voice_playing():
            return False
        try:
            if host.state.phase is not bridge.ProactivePhase.IDLE:
                return False
        except Exception:
            # State unavailable → treat as IDLE and fall through to the rest of
            # the gate; never block delivery on a phase-read hiccup.
            logger.debug("[%s] _can_release_proactive: state.phase unavailable; treating as IDLE", host.lanlan_name)
        sess = host.session
        # Both realtime AND offline sessions expose _is_responding (set while
        # generating a response — user OR proactive); realtime's
        # is_active_response() is just a read of it. An offline reply paused
        # by a guard has it down while still live, so read the same "reply in
        # progress" check try_start_proactive denies on. Releasing while it
        # holds would have trigger deny/defer the claim (voice:
        # is_active_response gate; text: try_start_proactive) and park the cue
        # in pending_agent_callbacks outside the manager (Codex P2).
        try:
            if bridge.session_reply_in_progress(sess):
                return False
        except Exception:
            # Read hiccup → treat as not-responding rather than wedging the queue.
            logger.debug("[%s] _can_release_proactive: reply-in-progress check failed; treating as not-responding", host.lanlan_name)
        return True

    def _reset_proactive_gate(self) -> None:
        """Reset the playback gate on session lifecycle boundaries (session
        start / end / character switch) so a dropped voice_play_end can't
        carry stale playback state into the next session and wedge delivery.

        Proactive cues are generally important, so cues still queued in the
        manager are NOT dropped: they're moved into pending_agent_callbacks,
        which persists across teardown and is redelivered by the reconnect /
        next-turn path. Only the gate/single-flight state is cleared."""
        host = self._host
        host._voice_playback_active = False
        host._voice_playback_started_ts = 0.0
        # A timer left over here would open a session just for the leftovers.
        self.callbacks.forget_tails()
        # end_session may run against a partially constructed manager (e.g.
        # teardown after an early start_session failure), so read the manager
        # defensively like the other teardown helpers on this path.
        manager = getattr(host, "proactive_manager", None)
        if manager is None:
            return
        try:
            leftover = manager.drain_pending()
            for cb in leftover:
                # Hand back to the persistent queue so the reconnect path
                # (websocket_router) / next trigger redelivers rather than
                # losing it.
                host.enqueue_agent_callback(cb)
            manager.reset_gate()
            # Deep topic hooks are text-mode openers and must never be spoken in
            # voice. start_session sets the audio starting flags BEFORE calling
            # us, so when entering / within a voice session this is the one
            # boundary where we sweep EVERY queued topic hook out of
            # pending_agent_callbacks (and the paired pending_extra_replies):
            # both the cbs just drained from the manager AND any released earlier
            # by _deliver_proactive_batch into the pending queue but left
            # deferred (SM busy / media-stream fail / no text session). Both the
            # voice branch of trigger_agent_callbacks (re-fired by start_session)
            # and the hot-swap prime path inject those two queues WITHOUT
            # re-consulting topic_hook_delivery_allowed, so neither delivery gate
            # covers this. Resolve ack False so TopicHookPool defers and retries
            # on a text session.
            if host._voice_delivery_blocked():
                host._drop_pending_topic_hooks_for_voice()
        except Exception:
            # getattr fallback: the except path must never raise itself
            # (a second AttributeError here would abort end_session teardown).
            logger.exception("[%s] proactive_manager reset/drain failed", getattr(host, "lanlan_name", "?"))

    async def trigger_voice_proactive_nudge(
        self,
        *,
        language: str | None = None,
        allow_vision: bool = True,
        vision_consent_epoch: int | None = None,
        still_allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Inject a text prompt to nudge the voice model into speaking.

        This is the **only** caller of ``OmniRealtimeClient.prompt_ephemeral``
        for the voice-chat proactive feature.  It is completely independent of
        ``trigger_agent_callbacks`` (which handles agent task results).

        ``language`` is a request-local rendering override. It intentionally
        does not update the manager's durable or fallback language state.

        ``allow_vision`` is False when the request did not enable the screen
        source; the cached frame then stays out of this turn. Live consent is
        re-checked inside ``prompt_ephemeral`` on every visual step.

        ``vision_consent_epoch`` is the revocation epoch the proactive request
        started under (the HTTP entry); a revocation or a switch-off since then
        already counts. None: start from the current epoch.

        Returns True if the text turn was sent, False if skipped.
        """
        from . import proactive as bridge

        host = self._host
        # Same rule as the text path's consent checker: a revocation during
        # this nudge, including while it waits for the lock below, ends its
        # vision for good, even if consent is granted again before the frame
        # would be sent.
        vision_epoch = (
            getattr(host, "_proactive_vision_revocation_epoch", 0)
            if vision_consent_epoch is None
            else vision_consent_epoch
        )
        # Share the callback-inject lock so a scheduled nudge cannot register a
        # second no-id fallback while an agent callback inject is unresolved.
        async with host._voice_proactive_inject_lock:
            # A user turn can start and finish while this opening waits.
            if still_allowed is not None and not still_allowed():
                return False
            session = host.session
            if not host.is_active or not isinstance(session, bridge.OmniRealtimeClient):
                return False
            if host.is_goodbye_silent():
                logger.info("[%s] voice proactive nudge skipped: goodbye silent", host.lanlan_name)
                return False
            if host._takeover_active:
                logger.info("[%s] voice proactive nudge skipped: session takeover active", host.lanlan_name)
                return False
            if host.is_hot_swap_imminent:
                logger.info("[%s] voice proactive nudge skipped: hot-swap imminent", host.lanlan_name)
                return False
            if getattr(session, "_proactive_inject_awaiting_outcome", False):
                logger.info(
                    "[%s] voice proactive nudge skipped: another proactive inject is awaiting outcome",
                    host.lanlan_name,
                )
                return False
            _lang = bridge.normalize_language_code(
                language or host.user_language,
                format='full',
            ) or 'en'
            # Another proactive turn speaks now: a builtin follow-up's grant
            # bound to an earlier inject ends here (main_logic.toolkit.turn_check).
            from main_logic.toolkit.turn_check import end_inject_grant

            end_inject_grant(host)
            delivered = await session.prompt_ephemeral(
                language=_lang,
                user_turn_active=host._independent_asr_user_turn_active,
                session_owned=lambda: host.is_active and host.session is session,
                vision_allowed=lambda: (
                    allow_vision
                    and getattr(host, "_proactive_vision_enabled", None) is not False
                    and getattr(host, "_proactive_vision_revocation_epoch", 0) == vision_epoch
                ),
            )
        if delivered:
            logger.info("[%s] voice proactive nudge delivered (%s)", host.lanlan_name, _lang)
        else:
            logger.info("[%s] voice proactive nudge skipped (guard)", host.lanlan_name)
        return delivered
