# -*- coding: utf-8 -*-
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
"""Response turn finalization, repetition/usage tracking, arbiter release, and teardown.

Internal mixin composed by ``main_logic.omni_realtime_client._transport._TransportMixin``.
Patchable symbols on ``_transport`` are resolved lazily via function-local
``from . import _transport as _transport_facade`` imports.
"""

from ._shared import Any, Callable, _IMAGE_ANALYSIS_PENDING_DESCRIPTION, asyncio, json
from ._protocol_capabilities import _response_id_text
from ._transport_contract import RealtimeTransportKind, resolve_realtime_transport_adapter

_ATTACHED_TRANSPORT = object()


class _TransportLifecycleMixin:

    async def _check_repetition(
        self, response: str, should_recover: Callable[[], bool] | None = None
    ) -> bool:
        """
        Check whether the reply is highly repetitive of recent replies.
        Returns True and triggers the callback if 3 consecutive turns are highly repetitive.
        """
        from . import _transport as _transport_facade


        # Compare similarity against recent replies.
        high_similarity_count = 0
        for recent in self._recent_responses:
            similarity = _transport_facade.calculate_text_similarity(response, recent)
            if similarity >= self._repetition_threshold:
                high_similarity_count += 1

        # Append to recent replies.
        self._recent_responses.append(response)
        if len(self._recent_responses) > self._max_recent_responses:
            self._recent_responses.pop(0)

        # Detect repetition when highly similar to both previous replies, the third repeated round.
        if high_similarity_count >= 2:
            _transport_facade.logger.warning(f"OmniRealtimeClient: 检测到连续{high_similarity_count + 1}轮高重复度对话")

            # Clear repetition-detection cache.
            self._recent_responses.clear()

            # Trigger the callback.
            if should_recover is not None and not should_recover():
                # Recording history is about the text this turn produced and
                # lands nowhere else. The RECOVERY is not: the host clears the
                # focus state, resets the emotion scorer and warns the user, so
                # firing it once a new turn has started applies a dead turn's
                # remedy to a live one. Checked here rather than at the caller
                # because ``wait_for`` yields before this body runs.
                _transport_facade.logger.info(
                    "repetition detected on a turn that is no longer current; "
                    "recording it but skipping the recovery"
                )
                return True
            if self.on_repetition_detected:
                await self.on_repetition_detected()

            return True

        return False


    def _reset_per_turn_output_state(self) -> None:
        """Clear the transport state scoped to one response.

        Extracted from the ``response.done`` handler so any future path that
        ends a turn without its terminal event has one place to call rather
        than a list to re-derive. Every field here leaks into the NEXT turn if
        it is missed: a stale ``_image_sent_this_turn`` makes ``stream_image``
        withhold that turn's visual context for its whole duration, a stale
        transcript buffer is flushed against the wrong turn, and
        ``_audio_delta_count`` drives the "did this turn actually speak"
        checks.

        Behaviour is unchanged — this is the same block, in the same order,
        with the same conditions.
        """

        self._audio_delta_count = 0
        self._turn_emitted_output = False
        self._gemini_turn_emitted_output = False
        # Ensure buffer clearing.
        self._output_transcript_buffer = ""
        self._print_input_transcript = False
        if self._supports_native_image:
            self._image_recognized_this_turn = False
        elif (
            self._latest_image_b64 is None
            or self._proactive_image_consumed
        ):
            # Standard StepFun analyzes only while this sentinel is
            # present. Rearm after a consumed/absent frame, but keep
            # a completed annotation generation-bound to an
            # unconsumed cached frame across unrelated responses.
            self._image_recognized_this_turn = False
            self._image_description = _IMAGE_ANALYSIS_PENDING_DESCRIPTION
        self._image_sent_this_turn = False


    async def _flush_pending_output_transcript(self) -> None:
        """Forward transcript text this turn produced but never flushed.

        Some providers (the lanlan.app Gemini proxy among them) emit
        ``response.audio_transcript.delta`` and no transcript-done event, so
        the buffer is normally drained by the streaming branch. In a turn that
        used tools, the tool round's terminal clears
        ``_print_input_transcript``, and the real reply's transcript then
        accumulates in the buffer with nothing left to flush it — resetting
        per-turn state would drop it and the frontend shows audio with no text.

        Fires only when this turn actually spoke, so a normal turn is a no-op
        and nothing is sent twice. Must run BEFORE the per-turn reset, which
        is what clears the buffer.
        """

        await self._emit_pending_output_transcript(
            self._take_pending_output_transcript()
        )


    def _record_response_usage(self, resp_data: Any) -> None:
        """Book the provider's token counts for one finished response, once.

        Shared by the terminal path and the stale-terminal path, because a
        response's cost does not depend on whose turn the host thinks is
        current when its ``response.done`` finally arrives.

        Which is exactly why it has to deduplicate. The transport already
        tolerates a repeated ``response.done`` without finalizing the turn
        twice — and a repeat necessarily takes the stale branch, because the
        first one cleared ``_current_response_id`` — so counting on both paths
        without a guard would overstate usage for a case the transport
        supports on purpose. Keyed by response id.

        The last sentence of this docstring used to read "a terminal with no
        id never reaches the stale branch, so it can only be counted once
        anyway." That is backwards. An id-less terminal never reaches the
        stale branch precisely BECAUSE the filter needs an id — so a repeat of
        it takes the ordinary terminal path both times, and the guard below,
        keyed on an id it does not have, does not fire for either. Two copies
        book twice; measured.

        Left unfixed on purpose. A latch would have to be reset per turn, and
        the provider class that omits a terminal id is the same one that omits
        ``response.created`` — on such a connection there is no reset point at
        all, so the latch would swallow every turn after the first. That trades
        an accounting error no measured provider can produce for a real missed
        bill. If a provider ever does repeat an id-less terminal, the fix
        belongs at the terminal dispatch as a "this turn is already finalized"
        latch, not here.
        """
        from . import _transport as _transport_facade


        if not isinstance(resp_data, dict):
            return
        try:
            usage = resp_data.get("usage")
            if not usage:
                return
            response_id = resp_data.get("id")
            if response_id is not None:
                if response_id in self._usage_recorded_ids:
                    return
                self._usage_recorded_ids.append(response_id)
                if len(self._usage_recorded_ids) > _transport_facade._USAGE_RECORDED_ID_LIMIT:
                    self._usage_recorded_ids.pop(0)
            from utils.token_tracker import TokenTracker

            TokenTracker.get_instance().record(
                model=resp_data.get("model", self.model or "realtime"),
                prompt_tokens=usage.get("input_tokens", 0),
                completion_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
                call_type="conversation_realtime",
                source="main_logic/omni_realtime_client",
            )
        except Exception as exc:
            # Accounting is bookkeeping, and it runs on the receive loop. A
            # tracker that is unavailable, or a provider whose usage payload
            # has an unexpected shape, must not take the voice session down
            # with it — the turn itself already happened either way.
            _transport_facade.logger.debug("realtime usage accounting skipped: %s", exc)


    def _take_response_transcript(self) -> str:
        """Close the books on what this turn actually said.

        Split from the repetition check that consumes it for the same reason
        as the output-transcript pair below: the release path has to commit
        every synchronous write before its first await, or a cancellation
        strands this turn's state for the next one to inherit.

        Reads ``_audio_delta_count`` for its log line, so it must run BEFORE
        the per-turn reset zeroes it.
        """

        transcript = self._current_response_transcript
        if transcript:
            self._last_response_transcript = transcript
            print(
                f"OmniRealtimeClient: response.done - 当前转录: "
                f"'{transcript[:50]}...' | audio_deltas={self._audio_delta_count}"
            )
            self._current_response_transcript = ""
        else:
            self._last_response_transcript = ""
            print(
                "OmniRealtimeClient: response.done - 没有转录文本 | "
                f"audio_deltas={self._audio_delta_count}"
            )
        return transcript


    async def _record_response_repetition(
        self, transcript: str, should_recover: Callable[[], bool] | None = None
    ) -> None:
        """Add what this turn said to the repetition history.

        Ending a turn has to do this on EVERY path, not just the terminal one.
        A provider that repeatedly loses its ``response.done`` — the case the
        fail-open hatch exists for — would otherwise never contribute an
        audible reply to ``_recent_responses``, so three identical turns in a
        row could not trigger ``on_repetition_detected`` at all.

        The history is recorded before ``_check_repetition``'s only await, so
        a bounded caller that cuts the host callback short still keeps it.
        """

        if transcript:
            await self._check_repetition(transcript, should_recover)


    def _take_pending_output_transcript(self) -> tuple[str, bool] | None:
        """Decide what the fallback flush owes the host, and settle the state.

        Split from the sending half so a caller that must not be interrupted
        mid-cleanup can commit every synchronous write first, then await. The
        turn's remaining state is consistent the moment this returns, whether
        or not the emit that follows ever completes.
        """
        from . import _transport as _transport_facade


        if not (
            self._output_transcript_buffer
            and self.on_output_transcript
            and self._audio_delta_count > 0
        ):
            return None
        # Audio without text recurs (ISSUE4b); leave a debug message to distinguish this fallback
        # from streaming/transcript.done paths in later diagnosis.
        # audio_delta_count has not reset yet and reflects this round's actual count.
        _transport_facade.logger.debug(
            "turn-end 兜底 flush 输出转录: buffer_len=%d audio_deltas=%d is_first=%s",
            len(self._output_transcript_buffer),
            self._audio_delta_count,
            self._is_first_transcript_chunk,
        )
        pending = (self._output_transcript_buffer, self._is_first_transcript_chunk)
        self._is_first_transcript_chunk = False
        return pending


    def _close_realtime_conversation_observation(self, status: str) -> None:
        from . import _transport as _transport_facade

        observation = getattr(self, "_realtime_conversation_observation", None)
        if not observation or observation.get("closed") or not observation.get("started"):
            return
        observation["closed"] = True
        if status in ("completed", "success", "succeeded"):
            reason = "completed"
        elif status in ("cancelled", "canceled"):
            reason = "interrupted"
        elif status in ("failed", "error"):
            reason = "failed"
        else:
            reason = "unknown"
        observation["close_reason"] = reason
        _transport_facade.schedule_conversation_fact_observed_best_effort(
            self.lanlan_name,
            fact="reply.closed",
            payload={
                "reply_id": observation["reply_id"], "input_id": None,
                "turn_id": observation.get("turn_id"),
                "character": self.lanlan_name, "text": None,
                "origin": observation["origin"], "audio_expected": None,
                "text_state": "closed", "close_reason": reason, "occurred_at": _transport_facade.time.time(),
            },
        )


    async def _emit_pending_output_transcript(
        self, pending: tuple[str, bool] | None
    ) -> None:
        """Send what ``_take_pending_output_transcript`` decided was owed."""

        if pending is None or not self.on_output_transcript:
            return
        text, is_first = pending
        await self._observed_text_callback(self.on_output_transcript, text, is_first)


    def _clear_turn_response_state(self) -> None:
        """Drop the flags that say "a response is in progress".

        Extracted from the ``response.done`` handler alongside
        ``_notify_turn_finished`` so that ending a turn is one implementation
        rather than a sequence any second caller has to reproduce. Behaviour
        is unchanged — same assignments, same order.
        """

        self._is_responding = False
        self._current_response_id = None
        self._current_item_id = None
        self._recovered_voice_response = False
        self._skip_until_next_response = False
        # Clear interruption flags at response end so next-round text.delta cannot be blocked.
        self._interrupted = False


    def _confirm_voice_response(self, response_id: str | None, *, unique_voice: bool) -> None:
        """Confirm one response against the input that could have started it."""
        # An interrupted continuation can still get its delayed confirmation.
        # Leave the newer input's evidence for its own response.
        if self._interrupted or response_id != self._current_response_id:
            return
        origin, self._pending_voice_origin = self._pending_voice_origin, None
        source = self._current_response_source
        if (
            response_id is not None
            and origin == (source, self._tool_scope_generation)
            and (source == "tool_result" or unique_voice)
        ):
            self._announced_voice_epoch = self._current_turn_epoch


    def _begin_response_lifecycle(self, response_id: Any) -> None:
        """Apply the host-side state shared by all accepted start evidence."""
        from . import _transport as _transport_facade


        # Supersession ends the observation, but does not prove cancellation.
        self._close_realtime_conversation_observation("unknown")
        self._cancelled_voice_successor_sid = None
        self._cancelled_voice_successor_has_input = False
        self._cancelled_voice_response_id = None
        self._cancelled_voice_early_output = None
        self._cancelled_voice_started_item_id = None
        self._recovered_voice_response = False
        self._current_response_id = response_id
        arbiter = getattr(self, "_response_arbiter", None)
        self._current_response_source = (
            arbiter.response_source_for(response_id) if arbiter is not None else None
        )
        source = self._current_response_source
        origin = None
        if source == "proactive":
            origin = {"kind": "unknown", "is_proactive": True, "plugin_id": None, "task_id": None}
        elif source in ("external_asr", "external_asr_multimodal"):
            origin = {"kind": "user_interaction", "is_proactive": False, "plugin_id": None, "task_id": None}
        self._realtime_conversation_observation = ({
            "reply_id": _transport_facade.uuid.uuid4().hex, "origin": origin,
            "started": False, "closed": False, "lifecycle": "realtime",
        } if response_id else None)
        self._is_responding = True
        self._turn_epoch += 1
        self._current_turn_epoch = self._turn_epoch
        self._current_turn_host_id = self._read_host_turn_id()
        self._voice_handoff_response_input_sequence = getattr(
            self,
            "_voice_handoff_input_sequence",
            0,
        )
        self._interrupted = False
        # A stable successor id also closes the id-less quarantine opened by
        # a fail-open release; ordered socket delivery puts this evidence
        # before any later id-less event from the successor.
        self._idless_quarantine = False
        self._is_first_text_chunk = self._is_first_transcript_chunk = True
        self._output_transcript_buffer = ""
        self._current_response_transcript = ""
        self._turn_emitted_output = False


    def _bind_unannounced_voice_response(self, response_id: str | None) -> bool:
        """Bind a native reply after a cancelled proxy response rotated Core's ID."""
        pending_sid = self._cancelled_voice_successor_sid
        if (
            pending_sid is None
            or not self._cancelled_voice_successor_has_input
            or self._announces_responses
            or self._skip_until_next_response
            or self._interrupted
            or self._response_arbiter.has_live_response
        ):
            return False
        if self._read_host_turn_id() != pending_sid:
            # A different local turn has since taken the ID we reserved.
            self._cancelled_voice_successor_sid = None
            self._cancelled_voice_successor_has_input = False
            self._cancelled_voice_early_output = None
            return False
        self._response_arbiter.notify_native_response_started(response_id)
        self._begin_response_lifecycle(response_id)
        self._recovered_voice_response = True
        return True


    def _observe_unannounced_voice_output(self, event: dict[str, Any]) -> None:
        from . import _transport as _transport_facade

        event_type = event.get("type")
        if event_type in _transport_facade._VOICE_RESPONSE_DELTAS:
            content = event.get("delta")
        elif event_type in _transport_facade._VOICE_RESPONSE_TRANSCRIPT_ENDS:
            if not self._cancelled_voice_successor_has_input:
                # The normal transcript-end path drains the buffer below.
                self._cancelled_voice_early_output = None
                return
            content = event.get("transcript")
        else:
            return
        if not isinstance(content, str) or not content:
            return
        response_id = _response_id_text(event.get("response_id"))
        if self._cancelled_voice_successor_has_input:
            # Actual output following new input may reuse the cancelled ID.
            # A delayed fragment from the cancelled reply can look identical.
            self._bind_unannounced_voice_response(response_id)
        elif (
            not self._announces_responses
            and not self._skip_until_next_response
            and not self._interrupted
            and not self._response_arbiter.has_live_response
            and not self._print_input_transcript
            and (event_type in _transport_facade._VOICE_AUDIO_DELTAS or event_type in _transport_facade._VOICE_TRANSCRIPT_DELTAS)
        ):
            # Before input is accepted, only remember identifiable output
            # with no known terminal. Keep its slice of the transcript buffer.
            early = self._cancelled_voice_early_output
            if (
                self._cancelled_voice_response_id is None
                or response_id is None
                or response_id == self._cancelled_voice_response_id
                or response_id in self._recent_response_terminal_ids
            ):
                self._cancelled_voice_early_output = None
            elif early is None or early[0] != response_id:
                self._cancelled_voice_early_output = (response_id, len(self._output_transcript_buffer))
        elif self._cancelled_voice_early_output is not None:
            # Output that can already stream to Core no longer belongs to
            # the buffered slice we were holding for the input transcript.
            self._cancelled_voice_early_output = None


    def _read_host_turn_id(self) -> str | None:
        """Sample the host's live speech id, or None for "no answer".

        No answer covers both an unwired client and a host that raised, and
        ``_host_turn_is_still_ours`` treats it as "still ours" either way —
        which restores the pre-#2612 behaviour rather than inverting it.
        """
        from . import _transport as _transport_facade


        if self.get_host_turn_id is None:
            return None
        try:
            return self.get_host_turn_id()
        except Exception as exc:
            _transport_facade.logger.warning("host turn id unreadable (%s); turn guard is off", exc)
            return None


    def _host_turn_is_still_ours(self) -> bool:
        """Has the host started a turn of its own since this one began?

        Both "no answer" cases resolve to yes, and for the same reason in each
        direction: withholding the end of a turn is the worse failure, so a
        host that cannot be read disables the guard rather than the hooks.
        Unreadable is NOT "a different turn" — reading it as one would make an
        unwired or mid-teardown host silently stop ending turns at all.
        """

        if self._current_turn_host_id is None:
            return True
        live = self._read_host_turn_id()
        if live is None:
            return True
        return live == self._current_turn_host_id


    async def _notify_turn_finished(
        self,
        *,
        step_timeout: float | None = None,
        still_ours: Callable[[], bool] | None = None,
        connection_still_ours: Callable[[], bool] | None = None,
        carry_host_turn_forward: bool = False,
        recover_cancelled_voice: bool = False,
        cancelled_response_id: str | None = None,
    ) -> None:
        """Tell the host this turn is over.

        The two hooks the terminal path fires, in the order it fires them.

        ``step_timeout`` and ``still_ours`` belong to the fail-open release
        path, and both default to the terminal path's behaviour so this stays
        one implementation rather than two.

        ``still_ours`` gates the PAIR, once, rather than each hook. They are
        not independent: ``on_response_done`` queues this turn's TTS-done
        sentinel, which closes its speech id, and ``on_sid_rotate`` is what
        hands out the next one. Re-checking between them lets a turn that
        starts mid-notification split the pair — the old sid closed, no new
        one issued — and on a provider without server VAD the successor then
        speaks under a closed sid and has its text silently dropped, which is
        the failure this hook exists to prevent. So either the release still
        owns the turn and finishes ending it, or it never started.

        ``connection_still_ours`` is deliberately separate. A replacement
        connection owns different host state even when the host-turn id is
        unavailable or unchanged, so it is re-checked after the first hook's
        await before the old terminal is allowed to rotate the replacement's
        speech id. This does not change the pair-once semantics of
        ``still_ours`` within one connection.

        ``on_sid_rotate`` gets no step bound of its own, because it is the
        last step — there is nothing behind it for a slow hook to starve. That
        is NOT the same as being uncancellable, and an earlier version of this
        comment claimed it was: the arbiter bounds the whole notification, so
        the rotation can be cancelled. What it cannot do is land half-applied.
        Its only await is taking the session lock, and no holder of that lock
        suspends while holding it, so the lock is never observed held and that
        acquire always takes the uncontended fast path without yielding — the
        cancellation therefore arrives before the rotation is entered or after
        it has returned. A second version of this comment claimed the opposite
        (TTS flags saying a fresh turn while the speech id still said the old
        one); measured, that state is not reachable while the lock invariant
        holds, and the invariant is now enforced by CORE_LOCK_NO_AWAIT in
        ``scripts/check_core_contracts.py`` rather than left to convention
        (#2619).

        This still is not the path to shield the rotation from. The rotation
        has two other callers cancelled just as ordinarily and with no escape
        hatch involved
        ([_responses_*.py](main_logic/omni_realtime_client/_responses.py) and
        [proactive.py](main_logic/core/proactive.py), both inside
        fire-and-forget tasks), and shielding here measurably reopens the hole
        ``_turn_epoch`` closed: a detached rotation takes the lock after the
        epoch has already moved and overwrites the new session's speech id,
        which ``lifecycle.py``'s lock-free write cannot be FIFO-ordered
        against.

        ``on_sid_rotate`` is conditional because providers WITH server VAD
        rotate the speech id from ``speech_stopped`` instead; firing here too
        would be a second, unpaired rotation on a live turn. Providers without
        it never emit ``speech_stopped`` (the Gemini proxy: lanlan.app+free,
        and livestream), so this is their only rotation point — and without it
        TTS upstream silently drops every later turn's text once the first
        ``tts.response.done`` closes the initial sid. The lightweight
        rotate-only path is deliberate: a full ``handle_new_message`` would
        clip trailing TTS audio and mis-fire USER_INPUT, since no user input
        actually happened.

        Each hook is awaited independently so a host that raises while closing
        the turn cannot skip the rotation that follows it.

        The host-side turn check (#2612) is a SEPARATE condition from
        ``still_ours``, and unlike it, is re-read before each hook. Two reasons
        the pair-once rule does not apply to it:

        - It is the only condition that sees a turn the host started on its
          own. ``still_ours`` compares turn epochs, and the epoch only counts
          turn starts this transport observes; a text input or an independent
          ASR utterance goes straight to ``handle_new_message``, which takes a
          fresh speech id without this side ever hearing about it. On a
          provider without server VAD that is the whole failure: the host hangs
          in ``on_response_done``, the user starts a turn during the hang, and
          ``on_sid_rotate`` then throws away the speech id that turn is
          speaking under — after which TTS upstream drops every later turn's
          text for the life of the connection.
        - Splitting the pair is what the pair-once rule protects against —
          "old sid closed, no new one issued". This condition cannot produce
          that state: it is true precisely BECAUSE the host issued a new speech
          id, and every writer of it also resets the per-turn TTS flags. So
          standing down here leaves the successor whole, while proceeding
          closes the successor's own sid (``on_response_done`` requests the
          TTS-done sentinel against whatever sid is live) and then rotates it
          out from under itself.
        """
        from . import _transport as _transport_facade


        if connection_still_ours is not None and not connection_still_ours():
            _transport_facade.logger.info(
                "the connection was replaced before its turn could be ended; "
                "leaving both end-of-turn hooks to the replacement"
            )
            return
        if still_ours is not None and not still_ours():
            _transport_facade.logger.info(
                "a new turn started before this one could be ended; leaving "
                "both end-of-turn hooks to it"
            )
            return
        if not self._host_turn_is_still_ours():
            _transport_facade.logger.info(
                "the host is already on a new turn (%s); leaving both "
                "end-of-turn hooks to it",
                self._current_turn_host_id,
            )
            return
        if not self._has_server_vad and step_timeout is None:
            # This provider family has no speech_stopped event. Reaching the
            # owned response terminal is its authoritative native-input
            # boundary. The ownership checks above ensure a late terminal can
            # never close a successor turn's marker. A bounded arbiter
            # fail-open release passes step_timeout and deliberately does not
            # count: it is a local recovery decision, not Provider evidence.
            self._note_voice_handoff_input_boundary(
                expected_sequence=getattr(
                    self,
                    "_voice_handoff_response_input_sequence",
                    0,
                )
            )
        if self.on_response_done:
            try:
                if step_timeout is None:
                    await self.on_response_done()
                else:
                    await asyncio.wait_for(self.on_response_done(), step_timeout)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                # Kept ahead of the bare Exception arm even though TimeoutError
                # is one: "took too long" and "raised" are different diagnoses.
                #
                # ``%s``, not ``%.1f``: the terminal path calls in with
                # ``step_timeout=None`` and awaits the hook directly, so this
                # arm is also how a TimeoutError raised BY the host surfaces
                # there. Formatting None with %.1f raises inside logging and
                # destroys the record — the one diagnosis this arm exists to
                # give.
                _transport_facade.logger.warning(
                    "turn-finished notification exceeded its %ss step bound; "
                    "rotating anyway",
                    step_timeout,
                )
            except Exception as exc:
                _transport_facade.logger.warning("turn-finished notification failed: %s", exc)
        if connection_still_ours is not None and not connection_still_ours():
            _transport_facade.logger.info(
                "the connection was replaced while its turn was being closed; "
                "leaving the replacement's speech id alone"
            )
            return
        if not self._host_turn_is_still_ours():
            # Re-read, because the hook above is exactly where the host hangs.
            _transport_facade.logger.info(
                "the host started a new turn while this one was being closed "
                "(%s); leaving its speech id alone",
                self._current_turn_host_id,
            )
            return
        if not self._has_server_vad and self.on_sid_rotate:
            recover_cancelled_voice = (
                recover_cancelled_voice
                and not self._announces_responses
                and self._realtime_protocol_capabilities.accepts_id_bearing_content_start
            )
            previous_sid = self._read_host_turn_id() if recover_cancelled_voice else None
            from ._shared import RESPONSE_DONE_SID_ROTATION

            try:
                rotation_token = RESPONSE_DONE_SID_ROTATION.set(True)
                try:
                    await self.on_sid_rotate()
                finally:
                    RESPONSE_DONE_SID_ROTATION.reset(rotation_token)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _transport_facade.logger.warning("turn-finished speech-id rotation failed: %s", exc)
            else:
                if carry_host_turn_forward and (
                    connection_still_ours is None or connection_still_ours()
                ):
                    # Some no-VAD proxies omit the next response.created and
                    # response id, so its terminal has no other turn owner.
                    self._current_turn_host_id = self._read_host_turn_id()
                    self._is_first_text_chunk = True
                    self._is_first_transcript_chunk = True
                elif recover_cancelled_voice and (
                    connection_still_ours is None or connection_still_ours()
                ):
                    next_sid = self._read_host_turn_id()
                    if previous_sid is not None and next_sid is not None and next_sid != previous_sid:
                        # Keep the old ownership until a successor produces
                        # output, including when the cancelled response never
                        # announced a start and we had no saved snapshot.
                        self._current_turn_host_id = previous_sid
                        self._cancelled_voice_successor_sid = next_sid
                        self._cancelled_voice_successor_has_input = False
                        self._cancelled_voice_response_id = cancelled_response_id
                        self._cancelled_voice_early_output = None
                        self._cancelled_voice_started_item_id = None


    async def _on_arbiter_stuck_release(
        self, reason: str, response_id: str | None = None
    ) -> None:
        """End a turn the arbiter gave up on, exactly as its terminal would.

        The same three steps ``response.done`` runs, in the same order. That
        is the entire point: a second way to end a turn is a second thing to
        keep correct, and the withdrawn #2592 spent seven review rounds
        discovering, one at a time, which parts its own version had left out.

        Clearing the identity here is what quarantines the abandoned
        response's later events — the stale-event filter then routes its
        terminal to the arbiter alone, so the lane still releases but nothing
        finalizes a second time. Note this is the opposite of what
        ``handle_interruption`` wants, which keeps the identity precisely so
        the cancelled response's own terminal still ends the turn.

        ``response_id`` names the response the arbiter abandoned, and this
        finalizes only that one. The turn being tracked here is not always it:
        an owned response can overlap a server-initiated one, and it is the
        server response's ``response.created`` that last wrote
        ``_current_response_id``. Ending "the current turn" would then close a
        response that is still streaming, and its own terminal would find
        nothing left to close. A ``None`` id means the arbiter had nothing to
        name — it never learned one — and the tracked turn is finalized as
        before.

        A tracked id of ``None`` is not a wildcard either. ``response_id``
        comes from the owner's own ``response.created`` — the event that wrote
        ``_current_response_id`` three lines later in the same handler — so a
        named release implies the host once tracked that exact id. Seeing
        ``None`` now means a later, id-less ``response.created`` overwrote it:
        an overlapping response that is still streaming, and not this
        release's to end.

        The synchronous state is settled before the first await on purpose.
        Both remaining awaits reach host code that can block past the
        arbiter's notification bound, and being cancelled there must not leave
        this turn's flags half-cleared for the next turn to inherit.

        Identity has to survive those awaits, not merely precede them. The
        lane can reopen mid-notification — the abandoned response's own
        terminal can land and release it — and the next turn can be live
        before the transcript flush returns. The arbiter cannot prevent that
        from its side (the user's own turn starts through
        ``handle_new_message``, which never consults the lane), so the check
        lives here: the release captures ``_turn_epoch`` and abandons the rest
        of its work the moment a new turn has started. The rotation it skips
        is deferred rather than lost — the turn that took over ends through
        its own terminal, which rotates.
        """
        from . import _transport as _transport_facade


        tracked_id = self._current_response_id
        # Compared as text on both sides. The arbiter normalises ids through
        # `_event_response_id` (`str(...)`), while this side stores whatever
        # the JSON carried — so a provider using a numeric id made every
        # comparison here false ("123" != 123) and the release silently
        # finalized and quarantined nothing, on every turn.
        if response_id is not None and (
            tracked_id is None or str(tracked_id) != str(response_id)
        ):
            if tracked_id is None:
                # Nothing is tracked, so nothing id-less arriving before the
                # next response.created can belong to a live turn — the
                # released response is the only candidate, and its tool calls
                # are what the quarantine exists to stop.
                #
                # Deliberately NOT raised when tracked_id names a different,
                # LIVE response: that one has already announced, so the
                # window's "closes at the next response.created" bound would
                # fall after its own id-less tool calls and suppress them
                # instead. Containing an abandoned turn must not mute a live
                # one.
                self._idless_quarantine = True
            _transport_facade.logger.info(
                "Arbiter released %s but this turn is tracking %s; leaving it "
                "alone",
                response_id,
                tracked_id,
            )
            return
        if not self._is_responding and self._current_response_id is None:
            return
        self._close_realtime_conversation_observation("unknown")
        # The epoch this response began in, not the one the callback happens to
        # find. Between them a barge-in can have advanced _turn_epoch at
        # speech_stopped — which does not clear _current_response_id, so the id
        # guard above still passes — and reading the live value here would make
        # the check compare the successor's epoch with itself.
        released_epoch = self._current_turn_epoch
        # Connection ownership is a SEPARATE question from turn ownership, and
        # this path needs both. A replacement bumps _connection_generation
        # without touching _turn_epoch, and this release runs in its caller's
        # task rather than the arbiter worker -- so reset_connection_state does
        # not cancel it. Without this, a release that outlived its connection
        # still passes _still_ours() and rotates the REPLACEMENT's speech id
        # (and queues the abandoned turn's trailing text as its TTS).
        released_generation = self._connection_generation

        def _still_ours() -> bool:
            return self._turn_epoch == released_epoch

        def _connection_still_ours() -> bool:
            return self._connection_generation == released_generation

        if not _still_ours():
            # A turn already started before this release even ran, so NOTHING
            # here belongs to it — not the awaited hooks, and not the
            # synchronous cleanup ahead of them either. Both have side effects
            # on the live turn: `_clear_turn_response_state` resets
            # `_interrupted`, which on a provider whose late deltas carry no id
            # is the only thing keeping the abandoned response's audio out of
            # the new turn; and `_check_repetition` can fire
            # `on_repetition_detected`, whose host resets the shared focus
            # scorer and emotion state rather than merely recording history.
            #
            # Leaving this turn's per-turn flags for the successor's own
            # terminal to clear is the lesser harm, and the successor's
            # `response.created` overwrites the identity fields regardless.
            # One thing does still have to happen: give up the identity. The
            # stale-event filter keys on `_current_response_id`, so leaving it
            # naming the abandoned response makes that response's LATER
            # id-bearing events match and pass — a delayed
            # `function_call_arguments.done` would execute its tool, and its
            # `response.done` would run a full finalization against the user's
            # new turn. Clearing it is what quarantines them, and it is the one
            # piece of `_clear_turn_response_state` that belongs to the dead
            # turn rather than the live one: `_is_responding`, `_interrupted`
            # and the per-turn flags are the successor's now.
            _transport_facade.logger.info(
                "a turn already started before this release ran (%s); "
                "quarantining %s and leaving the rest of the host alone",
                reason,
                self._current_response_id,
            )
            self._current_response_id = None
            self._current_item_id = None
            # The per-response output accounting belongs to the dead turn as
            # well, and nothing else will clear it: `response.created` resets
            # the transcript buffers but not `_image_sent_this_turn` or
            # `_audio_delta_count`, so a successor would spend its whole
            # duration withholding its own visual context and counting the
            # previous turn's audio. Safe here because reaching this line
            # means the tracked id still named the abandoned response — the
            # successor has not announced itself yet, so it has produced no
            # output of its own to erase.
            self._reset_per_turn_output_state()
            # `_skip_until_next_response` is deliberately NOT touched here,
            # and neither leaving it nor clearing it is right — which is the
            # actual finding.
            #
            # Leaving it mutes the successor: `_interrupted` may be left for
            # the next turn because `response.created` resets it, and this flag
            # has no such reset, so the successor's every delta stays
            # suppressed until its own terminal. But clearing it is not the
            # answer either, because the flag may already belong to the
            # successor: `create_response(skipped=True)` raises it BEFORE it
            # enqueues (`_responses_*.py`), so a request queued behind the
            # abandoned one owns it while it waits for the lane. Clearing would
            # then un-skip a turn the caller explicitly asked to suppress.
            #
            # A flag with no owner cannot be correctly cleared or correctly
            # left; picking a side is arbitrary. The fix is to give output
            # suppression a per-turn identity, which is issue #2594. Until
            # then this stays as it shipped rather than trading one wrong
            # behaviour for another — the whole state is unreachable today
            # (nothing on the WebSocket path passes `skipped=True`), so there
            # is nothing to buy by guessing.
            # Both release paths raise it: the abandoned response may still be
            # streaming, and from here until the next response.created nothing
            # id-less can be attributed. Clearing _current_response_id above
            # quarantines its ID-BEARING events; this covers the rest.
            self._idless_quarantine = True
            return
        _transport_facade.logger.info("Ending abandoned turn after arbiter release: %s", reason)
        # Both release paths raise it: the abandoned response may still be
        # streaming, and from here until the next response.created nothing
        # id-less can be attributed. Clearing _current_response_id above
        # quarantines its ID-BEARING events; this covers the rest.
        self._idless_quarantine = True

        # Captured before the reset, which is what clears the buffer: a stalled
        # lifecycle is exactly the case where the terminal that would normally
        # flush it never arrives.
        pending_transcript = self._take_pending_output_transcript()
        pending_response = self._take_response_transcript()
        self._clear_turn_response_state()
        self._reset_per_turn_output_state()
        # Same order the terminal path uses: repetition history first, then
        # the fallback transcript flush.
        try:
            await asyncio.wait_for(
                self._record_response_repetition(pending_response, _still_ours),
                _transport_facade._STUCK_RELEASE_STEP_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            _transport_facade.logger.warning(
                "stuck-release repetition check exceeded %.1fs; ending the "
                "turn anyway",
                _transport_facade._STUCK_RELEASE_STEP_TIMEOUT,
            )
        except Exception as exc:
            _transport_facade.logger.warning("stuck-release repetition check failed: %s", exc)
        # Epoch-guarded, unlike the repetition check above it. That one is
        # bookkeeping about the released turn's own text and lands nowhere
        # else; this one goes out through ``handle_output_transcript``, which
        # publishes and queues TTS under whatever speech id is CURRENT — so
        # once a successor has started, flushing here speaks the abandoned
        # turn's half-sentence as part of the successor's. The released turn's
        # trailing text is worth losing to prevent that; it is the same
        # "lands on that turn or not at all" rule the end-of-turn hooks follow.
        #
        # The repetition check ahead of it can yield (on_repetition_detected),
        # which is what makes this reachable — an earlier version of this
        # comment said the flush was the first await and therefore safe, and
        # inserting that step in front of it quietly made that false.
        #
        # Best-effort besides: a host that blocks or raises while taking the
        # last half-sentence must not take the rotation behind it down too.
        if _still_ours() and _connection_still_ours():
            try:
                await asyncio.wait_for(
                    self._emit_pending_output_transcript(pending_transcript),
                    _transport_facade._STUCK_RELEASE_STEP_TIMEOUT,
                )
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                _transport_facade.logger.warning(
                    "stuck-release transcript flush exceeded %.1fs; ending the "
                    "turn anyway",
                    _transport_facade._STUCK_RELEASE_STEP_TIMEOUT,
                )
            except Exception as exc:
                _transport_facade.logger.warning("stuck-release transcript flush failed: %s", exc)
        elif pending_transcript is not None:
            _transport_facade.logger.info(
                "a new turn started before the abandoned turn's trailing "
                "transcript could be sent; dropping it rather than speaking "
                "it as the new turn's"
            )
        await self._notify_turn_finished(
            step_timeout=_transport_facade._STUCK_RELEASE_STEP_TIMEOUT,
            still_ours=_still_ours,
            connection_still_ours=_connection_still_ours,
        )


    def _transport_detached_for_teardown(
        self,
        connection_generation: int,
    ) -> bool:
        """Whether the current generation's close path already seized a socket."""

        return bool(
            connection_generation == self._connection_generation
            and self.ws is None
            and (
                self._close_task is not None
                or self._failed_transport_close_task is not None
            )
        )


    def _note_raw_speech_started_scope(self, item_id: Any) -> None:
        """Record that a ``speech_started`` already scoped this utterance."""
        from . import _transport as _transport_facade


        utterance = str(item_id) if item_id else ""
        # Only the latest speech start can supply the one-shot fallback.
        # A named start supersedes any still-untranscribed anonymous one:
        # its own final must match by ID, not borrow the older marker.
        self._raw_speech_started_scope_pending_transcript = not utterance
        if not utterance:
            return
        scoped = self._raw_speech_started_scoped_item_ids
        if utterance in scoped:
            return
        scoped.append(utterance)
        del scoped[:-_transport_facade._RAW_SCOPED_UTTERANCE_MEMORY]


    def _raw_transcript_was_already_scoped(self, item_id: Any) -> bool:
        """Whether this transcript's OWN utterance already began a turn here.

        The question the no-server-VAD fallback has to answer is per
        utterance, and the flag alone answers a different one -- "did any
        ``speech_started`` happen and not get a transcript yet". Those come
        apart on a proxy that emits ``speech_started`` for one turn, drops
        that turn's transcript, then drops ``speech_started`` for the NEXT
        turn: nothing clears the flag between them (neither
        ``speech_stopped`` nor ``response.done`` touches it), so the next
        turn's transcript reads as already scoped, ``note_user_turn_started``
        is skipped, and a cancellation-resistant tool from the previous turn
        can still inject its result into the new one.

        None of the cheap lifecycle expiry points fix that. The tool scope
        does not advance between those two turns -- that IS the failure --
        and ``_turn_epoch`` moves at ``speech_stopped``, before the transcript
        normally arrives, so keying on either would fire a spurious extra
        ``note_user_turn_started`` every healthy turn. Clearing at
        ``speech_stopped`` breaks the same normal order. Clearing at
        ``response.done`` would only hold if a transcript could never land
        after it, which is not something these proxies promise: input
        transcription runs as its own job alongside the response.

        So the marker is scoped by utterance instead of by lifecycle. The
        remembered ids are bounded and matching one is a no-op, which also
        makes a transcript that arrives late -- after its successor's turn has
        already begun -- stop re-advancing the scope.
        """

        utterance = str(item_id) if item_id else ""
        if utterance:
            # Answered from the id list ALONE, and deliberately without
            # consuming the id-less fallback marker. Transcription is
            # asynchronous, so on a proxy that omitted `item_id` for the
            # NEWER utterance an older identified transcript can arrive
            # first; consuming the marker there would make that newer
            # utterance's own id-less transcript read as an unscoped turn and
            # retire tool work that legitimately belongs to it.
            return utterance in self._raw_speech_started_scoped_item_ids
        # Neither side carries identity: this is the pre-identity shape, and
        # the flag is the only answer available. It is one-shot, so consume it.
        already_pending = self._raw_speech_started_scope_pending_transcript
        self._raw_speech_started_scope_pending_transcript = False
        return already_pending


    def _on_connection_attached(self) -> None:
        """Mark a replacement connection as live and hand it the teardown latches.

        A close task closes the socket it detached, so it is finished with the
        previous connection's socket the moment a replacement is installed —
        and a latched finished task would make the new connection's close a
        no-op. This has to happen where the socket is assigned, not at the top
        of connect(): a close landing in the connect await window would
        otherwise run to completion against no socket at all, and the
        replacement would attach behind an already-finished latch that every
        later close() just re-awaits. No await between the assignment and this
        call, so no third party can observe the pair half-applied.

        The generation bump is the other half. An unfinished predecessor is not
        cancelled — it owns the retired socket and must finish closing it — but
        everything else it would touch (the silence scalars connect() just
        primed, the shared audio processor, the Gemini session) is client-wide
        state that now belongs to the replacement. Teardowns compare the
        generation after each await and keep their hands off what is no longer
        theirs.
        """

        self._connection_generation += 1
        # Either ASR preparation or submission can reconnect. Record the
        # obligation at attachment, before either caller can be cancelled.
        if self._connection_generation > 1 and getattr(self, "_is_gemini", False):
            self._gemini_listener_pending = self._connection_generation
        self._clear_input_route_identities()
        self._advance_tool_scope()
        self._pending_voice_rotation = None
        self._voice_connection_epoch = (self._connection_generation, self._current_turn_epoch)
        self._gemini_completed_epoch = None
        # A pending proactive outcome belongs to the connection that created
        # it. Left in place it makes the REPLACEMENT reject its own proactive
        # work as "another Gemini proactive inject is pending" until the 60s
        # expiry or the quarantine settles the predecessor's -- and a stalled
        # retired receive loop or context close can push that past anything
        # useful. Retire it here; the caller re-queues the callback and the
        # replacement gets to run it. An outcome the replacement creates
        # afterwards carries the new generation and is untouched.
        retired_outcome_owner = getattr(
            self, "_gemini_proactive_outcome_owner", None
        )
        if (
            retired_outcome_owner is not None
            and retired_outcome_owner[0] != self._connection_generation
        ):
            self._settle_gemini_proactive_inject(
                error_msg=(
                    "Gemini proactive inject retired by a replacement connection"
                ),
                expected_connection_generation=retired_outcome_owner[0],
                expected_provider_session=retired_outcome_owner[1],
                expected_outcome_token=retired_outcome_owner[2],
            )
        # Cancellation debt belongs to retired connections too. Replacement connections' first terminal event owns
        # its own turn; old-connection debt must not consume it and leave new tokens unsettled. Match retired proactive
        # outcomes above. Isolated reconnect calls connect() before handle_interruption()
        # in _responses_external_turns.py prepare_external_voice_turn, preserving newly armed debt.
        self._gemini_reply_scope = None
        self._gemini_reply_overlap = False
        self._gemini_cancelled_terminal_pending = False
        self._gemini_cancelled_terminal_deadline = None
        self._gemini_cancelled_terminal_awaiting_delivery = False
        self._gemini_cancelled_terminal_id = None
        self._raw_speech_started_scope_pending_transcript = False
        self._raw_speech_started_scoped_item_ids = []
        self._announces_responses = False
        self._cancelled_voice_successor_sid = None
        self._cancelled_voice_successor_has_input = False
        self._cancelled_voice_response_id = None
        self._cancelled_voice_early_output = None
        self._cancelled_voice_started_item_id = None
        self._recent_response_terminal_ids = []
        # Provider response identity and interruption state belong to the
        # retired connection. Some raw proxies never announce responses, so a
        # stale interrupt would mute the replacement for its entire lifetime,
        # while a stale response id would make its first barge-in cancel a
        # response that existed only on the old socket. Reuse the turn reset so
        # transcript/audio state is fresh too; its image branch deliberately
        # preserves a completed annotation for an unconsumed cached frame.
        self._clear_turn_response_state()
        # Keep this separate from the ordinary response.done reset: no-VAD
        # tool results still need their provider-turn snapshot after done, but
        # a replacement connection must never inherit the retired snapshot.
        self._current_turn_host_id = None
        self._reset_per_turn_output_state()
        self._current_response_transcript = ""
        self._gemini_current_transcript = ""
        self._is_first_text_chunk = True
        self._is_first_transcript_chunk = True
        self._close_task = None
        self._failed_transport_close_task = None
        self._gemini_close_task = None
        # A predecessor's unclaimed abort is not the replacement's to report.
        # The generation stamp already refuses it; dropping it here keeps the
        # latch from outliving the connection it describes.
        self._local_failure_recovery = None


    def note_listener_installed(self, generation: int) -> None:
        """A listener for an older connection cannot acknowledge its replacement."""
        pending = getattr(self, "_gemini_listener_pending", None)
        if pending is not None and pending == generation == self._connection_generation:
            self._gemini_listener_pending = None

    def _still_owns_connection(self, generation) -> bool:
        """Whether the connection a teardown seized is still the client's.

        The rule this expresses has to hold at EVERY await boundary inside a
        teardown, not just the first: the teardown outlives its caller by
        design, so a replacement can attach during any one of them, and from
        that moment the client's shared state (the arbiter, the fatal flag, the
        silence scalars, the audio processor, the Gemini session) is the
        replacement's. What the teardown seized up front stays its own to
        release; everything else it must leave alone. Any await added below is
        a new place to ask this.
        """

        return self._connection_generation == generation


    async def _recover_receive_loop_disconnect(
        self,
        message_ws,
        generation,
        reason: str,
        *,
        status_code: str,
        status_details: dict[str, Any] | None = None,
    ) -> bool:
        """Retire a peer-failed connection and request the existing recovery.

        ``close()`` detaches its socket synchronously before awaiting the close
        handshake. Therefore an ending receive loop still owns ``self.ws`` only
        when the peer (or the network) ended the live connection first. An old
        loop ending after a manager close or replacement attach must be silent:
        reporting it as a fresh provider failure would tear down the successor.
        """
        from . import _transport as _transport_facade


        if not self._still_owns_connection(generation) or self.ws is not message_ws:
            local_failure = self._consume_local_failure_recovery(generation)
            if local_failure is None:
                if not self._transport_detached_for_teardown(
                    generation,
                ):
                    # A replacement can attach before the retired receive
                    # iterator reaches EOF. Release the socket captured by
                    # this loop without touching successor-wide fatal state.
                    await self._abort_failed_transport(
                        reason,
                        message_ws,
                        generation,
                    )
                _transport_facade.logger.info(
                    "Realtime receive loop ended after its transport was already "
                    "closed or replaced; no connection error will be reported"
                )
                return False
            # A local component (the arbiter's fail-close, a fatal send) tore
            # this transport down and nobody told the manager. Finish the host
            # cleanup the aborting caller could not do from its own stack, and
            # route it through the ordinary disconnect recovery. Deliberately
            # NOT reclassified from the local close result: the primary cause
            # is the reason the aborting caller already logged, and the CLOSE
            # 1000 handshake outcome must not be shown as a provider API error.
            _transport_facade.logger.warning(
                "Realtime transport was aborted locally (%s); requesting "
                "session recovery",
                local_failure,
            )
            await self._close_failed_transport(local_failure)
            if not self._still_owns_connection(generation):
                return False
            self._schedule_connection_error(
                "CHARACTER_DISCONNECTED",
                generation,
            )
            return True

        await self._close_failed_transport(reason)
        if not self._still_owns_connection(generation):
            return False
        self._schedule_connection_error(
            status_code,
            generation,
            status_details=status_details,
        )
        return True


    def _consume_local_failure_recovery(self, generation) -> str | None:
        """Take the pending local-abort reason, if it belongs to ``generation``.

        One-shot on purpose: the receive loop that owned the aborted socket is
        the only party that may act on it, and a retired loop or a replacement
        connection must not inherit a predecessor's failure.
        """

        pending = getattr(self, "_local_failure_recovery", None)
        if pending is None:
            return None
        pending_generation, reason = pending
        if pending_generation != generation:
            return None
        self._local_failure_recovery = None
        return reason


    def _schedule_connection_error(
        self,
        status_code: str,
        generation,
        *,
        status_details: dict[str, Any] | None = None,
    ) -> None:
        """Run manager recovery outside the receive loop that it must cancel."""
        from . import _transport as _transport_facade


        callback = self.on_connection_error
        if callback is None:
            return

        async def _notify() -> None:
            if not self._still_owns_connection(generation):
                return
            try:
                details = dict(status_details or {})
                details["connection_generation"] = generation
                await callback(
                    json.dumps(
                        {
                            "code": status_code,
                            "details": details,
                        }
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _transport_facade.logger.error(
                    "Realtime connection recovery callback failed: %s",
                    type(exc).__name__,
                )

        self._fire_task(_notify())


    async def _own_teardown(self, slot: str, detach):
        """Await a teardown that this client owns, not the caller.

        Both close paths detach ``self.ws`` first and only then await the
        arbiter shutdown — deliberately, so no ticket can outlive the socket.
        That ordering also means a cancel landing in the middle takes the only
        reference to a still-open socket with it: ``self.ws`` is already None,
        so a retry closes nothing and reports success. Every real canceller is
        internal (a hot-swap final task cancelled by a concurrent
        start/end_session), so this is reachable without anyone injecting one.

        Running the teardown as a task the client holds, and awaiting it
        through ``shield``, separates the two: the caller's cancel stops the
        waiting, the closing continues, and a later caller awaits the same
        task rather than a fresh one against an emptied field.

        ``detach`` is a plain function — called HERE, synchronously, before the
        task exists. A coroutine's body does not run at ``create_task`` time,
        so a detach written inside the teardown would be scheduled, not
        performed: a connect() parked one await away can attach its
        replacement and clear the latch first, and the teardown then wakes up
        and closes the brand-new socket it finds in ``self.ws``. Detaching in
        the caller's own step keeps the seizure exactly where it used to be,
        back when close() was an ordinary coroutine. ``detach`` returns the
        coroutine to run, with everything it seized already bound.
        """

        task = getattr(self, slot, None)
        if task is None:
            task = asyncio.create_task(detach())
            setattr(self, slot, task)
        await asyncio.shield(task)


    async def _close_failed_transport(self, reason: str) -> None:
        """Fail response tickets and atomically detach the failed socket."""

        # Latched before the task starts: callers check this flag to stop
        # sending on a socket that is on its way out, and a scheduling gap
        # before the task's first line must not be a window where they still
        # think the transport is healthy.
        self._fatal_error_occurred = True
        await self._own_teardown(
            "_failed_transport_close_task",
            lambda: self._detach_for_failed_transport(reason),
        )


    def _detach_for_failed_transport(self, reason: str):
        generation = self._connection_generation
        ws, gemini_context = resolve_realtime_transport_adapter(self).seize_teardown_handles(self)
        tool_tasks = self._advance_tool_scope()
        return self._close_failed_transport_impl(reason, generation, ws, tool_tasks, gemini_context)


    async def _close_failed_transport_impl(
        self,
        reason: str,
        generation,
        ws,
        tool_tasks=(),
        gemini_context=None,
    ) -> None:
        await self._await_retired_tool_tasks(tool_tasks)
        # The fatal flag is the retired connection's, and the wrapper has
        # already set it. Re-asserting it here would re-condemn a replacement
        # that attached in between — connect() clears the flag on purpose, and
        # a live connection marked fatal rejects every later send.
        if self._still_owns_connection(generation):
            response_arbiter = getattr(self, "_response_arbiter", None)
            if response_arbiter is not None:
                # Shared across connections, and connect() has already reopened
                # it for the replacement. Shutting it down now would fail the
                # new connection's tickets over a socket that is fine.
                await response_arbiter.shutdown(reason)
        await self._abort_failed_transport(reason, ws, generation, gemini_context=gemini_context)


    async def _abort_failed_transport(
        self,
        reason: str,
        ws=_ATTACHED_TRANSPORT,
        generation=None,
        *,
        gemini_context=None,
    ) -> None:
        """Detach and release a failed transport through its retained owner.

        The sentinel ``ws`` marks the arbiter's own entry point: it seizes the
        attached socket itself, where ``_close_failed_transport_impl`` hands
        over a socket it already seized. Only the former leaves nobody holding
        the failure — the receive loop is about to wake up on a socket it no
        longer owns and, without the latch armed here, would exit silently and
        strand the manager on a live session over a dead transport.
        """
        from . import _transport as _transport_facade


        attached_transport = ws is _transport_facade._ATTACHED_TRANSPORT
        if attached_transport:
            generation = getattr(self, "_connection_generation", None)
            ws, gemini_context = resolve_realtime_transport_adapter(self).seize_teardown_handles(self)
            self._fatal_error_occurred = True
            # Arm recovery before the first await. The receive loop can wake as
            # soon as the socket is detached and must still be able to report
            # the local abort to the manager while retired tool tasks unwind.
            self._local_failure_recovery = (
                0 if generation is None else generation,
                reason,
            )
            tool_tasks = self._advance_tool_scope()
            await self._await_retired_tool_tasks(tool_tasks)
        elif generation is None or self._still_owns_connection(generation):
            self._fatal_error_occurred = True
        if ws is not None or gemini_context is not None:
            try:
                # Ordinary and fatal closes share physical-release accounting.
                # A failed raw close or SDK exit remains owned across a
                # replacement and must be retried before capacity is released.
                await self._release_retired_connection(ws, gemini_context)
            except Exception as exc:
                _transport_facade.logger.debug(
                    "failed transport close also failed (%s): %s",
                    reason,
                    type(exc).__name__,
                )


    async def close(self) -> None:
        """Close the WebSocket connection."""
        # Before the teardown, and deliberately not inside ``_detach_for_close``
        # (which is synchronous by contract). These copies belong to THIS
        # instance's own set, so a replacement session attaching mid-teardown
        # gets a fresh one and nothing races. Left alive, a copy parked in the
        # cross-loop handoff keeps its base64 and publishes a frame from a
        # retired session if the bridge recovers -- the offline client is
        # drained the same way, in ``_cancel_bus_copies``.
        await self._cancel_frame_copies()
        close_task = self._close_task
        if close_task is not None and close_task.done():
            try:
                close_error = close_task.exception()
            except asyncio.CancelledError:
                close_error = asyncio.CancelledError()
            # A failed task owns no retryable await by itself. Recreate the
            # teardown when its detached transport (or a replacement socket)
            # is still present; a successful close with no successor remains
            # idempotent through the completed task.
            if (
                close_error is not None
                or self.ws is not None
                or self._retired_websockets
                or self._gemini_close_retry_contexts
            ):
                self._close_task = None
        await self._own_teardown("_close_task", self._detach_for_close)


    def _detach_for_close(self):
        """Seize this connection's resources, then hand them to the teardown.

        Synchronous on purpose (see ``_own_teardown``), and it takes everything
        the teardown will release in one uninterrupted step: the teardown
        outlives its caller by design, so connect() is free to attach a
        replacement while it is parked in the arbiter shutdown, and anything
        re-read off the client after that point can already be the
        replacement's. The Gemini context comes along for the same reason —
        ``_connect_gemini()`` overwrites the field, and the retired SDK
        connection would have no one left to exit it.
        """

        self._cancel_session_update_ack_waiters()
        generation = self._connection_generation
        ws, self.ws = self.ws, None
        # The manager is the one closing, so it already knows this session is
        # over: an abort latched just before this must not also fire recovery.
        self._local_failure_recovery = None
        silence_check_task, self._silence_check_task = self._silence_check_task, None
        gemini_context = self._gemini_context_manager
        retired_gemini_contexts = tuple(
            pair for pair in self._gemini_close_retry_contexts.values()
            if pair[0] is not gemini_context
        )
        gemini_close_task = self._gemini_close_task
        if gemini_close_task is not None and gemini_close_task.done():
            if gemini_close_task.cancelled() or gemini_close_task.exception() is not None:
                gemini_close_task = None
                self._gemini_close_task = None
        gemini_proactive_submit_task = getattr(
            self,
            "_gemini_proactive_submit_task",
            None,
        )
        gemini_external_submit_task = getattr(
            self,
            "_gemini_external_submit_task",
            None,
        )
        tool_tasks = self._advance_tool_scope()
        if (
            resolve_realtime_transport_adapter(self).kind
            is RealtimeTransportKind.GEMINI_LIVE
            and gemini_context is not None
            and gemini_close_task is None
        ):
            gemini_close_task = asyncio.create_task(
                self._close_gemini_context(
                    gemini_context,
                    self._gemini_session,
                    tool_tasks,
                ),
                name="realtime-retired-gemini-context-close",
            )
        return self._close_impl(
            generation,
            ws,
            silence_check_task,
            gemini_context,
            gemini_close_task,
            gemini_proactive_submit_task,
            gemini_external_submit_task,
            tool_tasks,
            retired_gemini_contexts,
        )


    async def _close_impl(
        self,
        generation,
        ws,
        silence_check_task,
        gemini_context,
        gemini_close_task,
        gemini_proactive_submit_task,
        gemini_external_submit_task,
        tool_tasks=(),
        retired_gemini_contexts=(),
    ) -> None:
        # Cancel in-flight Gemini submissions before awaiting retired tool-call cleanup: SDK writes can hang
        # indefinitely and would stall all teardown if left until later. Keep cancellation solely in
        # _gemini_support._cancel_gemini_submit_tasks, without duplicating it here.
        from . import _transport as _transport_facade

        await self._cancel_gemini_submit_tasks(
            gemini_proactive_submit_task,
            gemini_external_submit_task,
        )
        await self._await_retired_tool_tasks(tool_tasks)
        response_arbiter = getattr(self, "_response_arbiter", None)
        if response_arbiter is not None and self._still_owns_connection(generation):
            # The arbiter is shared across connections, not owned by one. If a
            # replacement attached between the caller's seizure and this task's
            # first line, connect() has already reopened it — shutting it down
            # here would fail the live connection's tickets while its socket
            # stays perfectly healthy.
            await response_arbiter.shutdown("realtime client closed")

        # Cancel silence detection.
        if silence_check_task:
            silence_check_task.cancel()
            try:
                await silence_check_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                _transport_facade.logger.error(f"Error cancelling silence check task: {e}")

        if not self._still_owns_connection(generation):
            # A replacement attached while this teardown ran. Everything below
            # is client-wide — the silence scalars connect() has just primed,
            # the audio processor the new connection is already feeding, the
            # Gemini session it installed — and none of it is ours to release.
            # What we seized still is.
            _transport_facade.logger.info(
                "Realtime close: a replacement connection attached; releasing only the retired connection"
            )
            await self._release_retired_connection(ws, gemini_context, gemini_close_task)
            await self._retry_gemini_contexts(retired_gemini_contexts)
            return

        # Reset silence-timeout state.
        self._silence_timeout_triggered = False
        self._last_speech_time = None
        self._silence_reset_pending = False
        self._last_silence_clear_speech_time = 0.0
        self._last_local_loud_time = 0.0
        self._client_vad_active = False
        self._client_vad_last_speech_time = 0.0
        self._speech_detect_start = 0.0
        self._rnnoise_vad_active = False
        self._user_recent_activity_time = 0.0
        self._ai_recent_activity_time = 0.0

        # Wait for any executor-owned chunk to finish before releasing the
        # session's RNNoise native state and soxr streaming buffers.
        await self._close_audio_processor(generation)

        if not self._still_owns_connection(generation):
            # Waiting for the audio lock is an await like any other, and this
            # is the last one before the release below reads the client again:
            # ``_close_gemini()`` would exit the replacement's context — the
            # session a successful reconnect just installed.
            _transport_facade.logger.info(
                "Realtime close: a replacement connection attached; releasing only the retired connection"
            )
            await self._release_retired_connection(ws, gemini_context, gemini_close_task)
            await self._retry_gemini_contexts(retired_gemini_contexts)
            return

        await resolve_realtime_transport_adapter(self).finish_close(
            self,
            ws,
            gemini_context,
            gemini_close_task,
            retired_gemini_contexts,
        )

    async def _finish_close_gemini(
        self,
        gemini_close_task,
        retired_gemini_contexts=(),
    ) -> None:
        """Complete Gemini Live SDK teardown after shared close cleanup."""
        if gemini_close_task is not None:
            await asyncio.shield(gemini_close_task)
        else:
            await self._close_gemini()
        await self._retry_gemini_contexts(retired_gemini_contexts)

    async def _release_retired_connection(
        self,
        ws,
        gemini_context=None,
        gemini_close_task=None,
    ) -> None:
        """Physically release the connection a teardown seized."""
        await resolve_realtime_transport_adapter(self).release_retired_connection(
            self,
            ws,
            gemini_context,
            gemini_close_task,
        )

    async def _release_retired_gemini_connection(
        self,
        ws,
        gemini_context=None,
        gemini_close_task=None,
    ) -> None:
        """Release a detached Gemini Live context without double-exiting it."""
        # A Gemini session is released through the context manager that
        # opened it, not by closing a socket. On the replacement path that
        # context is no longer reachable from the client — connect()
        # overwrote the field — so the reference we seized is the only one
        # left, and dropping it would leave the SDK connection open with
        # nobody to exit it.
        if gemini_close_task is not None:
            # Already being exited by an in-flight teardown of its own
            # (the proactive quarantine close); awaiting it is how we avoid
            # a second __aexit__ on the same one-shot context.
            await asyncio.shield(gemini_close_task)
        elif gemini_context is not None:
            await self._close_gemini_context(gemini_context, ws)

    async def _release_retired_websocket_connection(self, ws) -> None:
        """Close the seized WebSocket along with any previously failed sockets."""
        from . import _transport as _transport_facade

        if ws is not None:
            transports = [ws]
        else:
            transports = []
        pending = list(self._retired_websockets)
        self._retired_websockets.clear()
        for retired in pending:
            if not any(existing is retired for existing in transports):
                transports.append(retired)
        if transports:
            # Connection close_timeout=2s makes websockets internally abort transport
            # if remote CLOSE never arrives, bounding cleanup
            # while accommodating slow proxies.
            for index, retired in enumerate(transports):
                closed = False
                try:
                    await retired.close()
                    closed = True
                except Exception as e:
                    # The retirement registry uses a successful close as
                    # the physical-release acknowledgement. A failed
                    # handshake may have left the provider transport live;
                    # retain this and every later transport for retry.
                    unresolved = transports[index:]
                    for item in unresolved:
                        if not any(existing is item for existing in self._retired_websockets):
                            self._retired_websockets.append(item)
                    _transport_facade.logger.error(f"Error closing websocket: {e}")
                    raise
                finally:
                    if closed:
                        _transport_facade.logger.info("WebSocket connection closed")
        else:
            _transport_facade.logger.warning("WebSocket connection is already closed or None")
