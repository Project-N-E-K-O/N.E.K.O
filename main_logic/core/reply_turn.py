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
"""Offline reply ownership, interruption and the turn's closing work.

The host remains the rendezvous point for user, voice and provider callbacks.
Mutations pass through its compatibility properties so that unbound calls on
older hosts keep updating their own fields as well.
"""

import asyncio
from collections.abc import Callable

from config.ws_events import WsEventType

from ._collaborator import SessionCollaborator
from ._shared import _ReplyTurn, logger
from .proactive_stream import ProactiveDeliveryCoordinator
from .session_records import SessionIdentity


class TextSubmissionSuperseded(Exception):
    """A newer submission or another speaker took over during text preparation."""


class ReplyTurnCoordinator(SessionCollaborator):
    """Reply ownership, continuation links and deferred turn completion."""

    __slots__ = (
        "open_reply", "wrap_up_owed", "setup_depth", "continuations",
        "_text_arrivals", "_submitted_text", "_text_speech", "response_done_rotation", "_caption_waits",
    )
    _slot = "_reply_turn"

    def __init__(self, host) -> None:
        super().__init__(host)
        # The last reply handed to the offline client can survive a speech ID
        # rotation or hot swap. Defer completion while another input sets up.
        self.open_reply: _ReplyTurn | None = None
        self.wrap_up_owed = False
        self.setup_depth = 0
        self.continuations: dict[str, str] = {}
        self._text_arrivals = 0
        self._submitted_text = 0
        self._caption_waits: dict[asyncio.Future, tuple[object, int | None]] = {}
        self._text_speech: tuple[int, str] | None = None
        self.response_done_rotation: tuple[str | None, str] | None = None

    def next_text_input(self) -> int:
        """Order text dispatch and voice takeover independently of text sid claim order."""
        self._text_arrivals += 1
        return self._text_arrivals

    def text_superseded(self, order: int) -> bool:
        """A later text, game launch or voice takeover supersedes pending input."""
        return order <= self._submitted_text

    async def wait_for_photos(self, session, order, uploads) -> bool:
        """Stop waiting on takeover without cancelling a shared image upload."""
        # Closing can precede the first scheduling of the caption task.
        record = next((r for r in getattr(self._host, "_connection_records", ()) if r.session is session), None)
        if record is not None and record.retired:
            return False
        remaining = set(uploads)
        if not remaining:
            return True
        ready = asyncio.get_running_loop().create_future()

        def finished(task):
            remaining.discard(task)
            if not remaining and not ready.done():
                ready.set_result(True)

        self._caption_waits[ready] = session, order
        try:
            for task in remaining:
                task.add_done_callback(finished)
            return await ready and (record is None or not record.retired)
        finally:
            del self._caption_waits[ready]
            for task in remaining:
                task.remove_done_callback(finished)

    def retire_waiting_captions(self, *, closing=None) -> None:
        for ready, (session, order) in self._caption_waits.items():
            if not ready.done() and (
                session is closing or (order is not None and self.text_superseded(order))
            ):
                ready.set_result(False)

    def _commit_input(self, order: int) -> None:
        self._submitted_text = order
        self.retire_waiting_captions()

    def commit_mini_game(self, order: int) -> bool:
        """A command takes its place in input order only once it can launch."""
        if self.text_superseded(order):
            return False
        self._commit_input(order)
        return True

    def note_text_speech(self, order: int, speech_id: str) -> None:
        self._text_speech = order, speech_id

    def claim_user_speech(self, order: int | None = None) -> str:
        """Rotate and preempt proactive delivery together under the manager lock."""
        from . import streaming

        host = self._host
        speech_id = streaming.rotate_manager_speech_id(host, str(streaming.uuid4()))
        if order is not None:
            self.note_text_speech(order, speech_id)
        host.state.mark_user_input_preempt()
        return speech_id

    async def interrupt_and_claim_text(self, order: int, owner: SessionIdentity) -> str | None:
        """If an earlier text won the same interrupt, stop its output before claiming ours."""
        host = self._host
        async with host.lock:
            target = host.current_speech_id

        def same_session() -> bool:
            return owner.is_current(host)

        # A first interrupt can follow the same reply across a hot swap.
        # A second interrupt targets a different reply in the original session.
        retry = False
        while not self.text_superseded(order):
            ready = await self._interrupt_speech(target, still_owned=same_session if retry else None)
            before_claim = host.current_speech_id
            async with host.lock:
                if self.text_superseded(order) or (retry and not same_session()):
                    return None
                if ready and self.input_can_replace_speech(before_claim):
                    return self.claim_user_speech(order)
                # A and B can both be clearing the same old TTS queue. If A
                # claimed first, B's clear deliberately spared A's new audio.
                # Retry only for a different, earlier text in this session.
                if not self._text_speech or not same_session():
                    return None
                current_order, current_id = self._text_speech
                if current_order >= order or not self.same_reply_speech(current_id) or self.same_reply_speech(target):
                    return None
                target = host.current_speech_id
                retry = True
        return None

    def _text_owns_speech(self, speech_id: str | None) -> bool:
        # A second text can claim its id first and still be preparing. The
        # earlier text may start until the later one actually reaches the
        # client. A turn she started herself while this text was preparing
        # (a plugin announcement, a touch reaction) yields to it. Speech
        # taken by any other non-text turn is never ours to replace.
        return self.input_can_replace_speech(speech_id) or (
            self._text_speech is not None and self.same_reply_speech(self._text_speech[1])
        )

    def can_submit_text(self, order: int, speech_id: str) -> bool:
        return not self.text_superseded(order) and self._text_owns_speech(speech_id)

    def prepare_text_reply(self, order: int, speech_id: str, request_id: str | None) -> _ReplyTurn:
        """A later text may already have bound its pending request during our setup."""
        host = self._host
        if order < self._text_arrivals and not self.same_reply_speech(speech_id):
            return self._begin_reply_turn(speech_id=speech_id, request_id=request_id, bind=False)
        host._active_text_request_id = request_id
        return host._begin_reply_turn(speech_id=speech_id, request_id=request_id)

    def note_text_submission(self, order: int, reply_turn: _ReplyTurn) -> Callable[[], None]:
        self._commit_input(order)
        host = self._host
        # Keep the later request reserved while its preparation is suspended.
        # On its own submission it reclaims both fields, even if an earlier
        # completion has already retired the preceding snapshot.
        if order == self._text_arrivals or getattr(host, "_open_reply_turn", None) is None:
            host._open_reply_turn = reply_turn
            host._active_text_request_id = reply_turn.request_id

        def check_submission() -> None:
            if order != self._submitted_text or not self._text_owns_speech(reply_turn.speech_id):
                raise TextSubmissionSuperseded
            if not self.same_reply_speech(reply_turn.speech_id) and self.input_can_replace_speech(None):
                # She spoke up between the hand-over and the request. Take
                # the speech back, or this reply's text would be dropped as
                # belonging to another turn.
                from . import streaming

                streaming.rotate_manager_speech_id(host, reply_turn.speech_id)
                self.note_text_speech(order, reply_turn.speech_id)

        return check_submission

    def release_text_for_voice(self) -> None:
        """Retire in-flight text and keep its request id off unbound voice output."""
        # A voice takeover commits immediately. Give it a distinct order so a
        # subsequent text claim cannot revive even the last submitted text.
        # Buffered inputs get their order only when dispatched from the FIFO.
        self._commit_input(self.next_text_input())
        host = self._host
        pending = getattr(host, "_open_reply_turn", None)
        if pending is not None and pending.request_id and (
            pending.request_id == getattr(host, "_active_text_request_id", None)
        ):
            # The text still owns its snapshot and will send its own abandonment.
            host._active_text_request_id = None

    def input_can_replace_speech(self, speech_id: str | None) -> bool:
        """An assistant-initiated greeting or proactive turn yields to user input."""
        current = self._host.current_speech_id
        return self.same_reply_speech(speech_id) or (
            bool(current) and current == getattr(self._host, "_assistant_turn_speech_id", None)
        )

    def mini_game_speech_guard(self) -> Callable[[str | None], bool]:
        """A no-VAD response terminal reserves a fresh id without starting another turn."""
        from . import turn
        from main_logic.session_state import session_reply_in_progress

        host = self._host
        session = host.session
        if not isinstance(session, turn.OmniRealtimeClient):
            return self.input_can_replace_speech
        before = host.current_speech_id
        user_turn = getattr(host, "_user_turn_serial", 0)
        voice_input = getattr(session, "_voice_handoff_input_sequence", 0)

        def current(speech_id):
            if (
                session is not host.session
                or user_turn != getattr(host, "_user_turn_serial", 0)
                or voice_input != getattr(session, "_voice_handoff_input_sequence", 0)
            ):
                return False
            current_id = host.current_speech_id
            if self.response_done_rotation != (before, current_id):
                return self.input_can_replace_speech(speech_id)
            # Once the next response starts using the reserved id the
            # command must not seal its bubble, even without another rotation.
            return not (
                session_reply_in_progress(session)
                or getattr(host, "_current_ai_turn_id", None) == current_id
                or getattr(host, "_tts_done_queued_for_turn", False)
                or getattr(host, "_tts_done_pending_until_ready", False)
                or any(chunk[0] == current_id for chunk in getattr(host, "tts_pending_chunks", ()))
            )

        return current

    def defer_wrap_up(self) -> None:
        """Mark a skipped completion for the next live, idle owner."""
        self._host._turn_wrap_up_owed = True

    def same_reply_speech(self, speech_id: str | None) -> bool:
        """Recovery and hot swap can carry the same reply onto a fresh speech id."""
        current = self._host.current_speech_id
        return current == speech_id or (
            bool(speech_id) and speech_id in self._toolkit_turn_lineage(current)
        )

    async def interrupt_for_text_input(
        self, *, mini_game_command: bool = False, still_owned: Callable[[], bool] | None = None,
    ) -> bool:
        """Stop the previous reply and report whether this input can continue.

        Ordinary text has already acquired an offline session. Mini-game commands
        can run before session startup or during realtime voice, where only the
        playing speech should be dropped. The caller holds any owed wrap-up
        until its own reply or command completes.
        """
        async with self._host.lock:
            interrupted_speech_id = self._host.current_speech_id
        return await self._interrupt_speech(
            interrupted_speech_id, mini_game_command=mini_game_command, still_owned=still_owned,
        )

    async def _interrupt_speech(
        self, interrupted_speech_id: str | None, *, mini_game_command: bool = False,
        still_owned: Callable[[], bool] | None = None,
    ) -> bool:
        from . import turn

        host = self._host
        speech_current = self.mini_game_speech_guard() if mini_game_command else self.input_can_replace_speech
        if still_owned is not None and not still_owned():
            return False
        # Stop the producer before rotating the speech id. Otherwise late
        # deltas can land on the next reply and either stream can end both.
        if not mini_game_command or isinstance(host.session, turn.OmniOfflineClient):
            try:
                await host._interrupt_offline_reply(host.session)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A broken producer must not swallow the new input. Provider
                # exception text may contain conversation data.
                from . import streaming

                log = turn.logger if mini_game_command else streaming.logger
                log.warning(
                    "[%s] %s could not interrupt the reply: %s",
                    host.lanlan_name,
                    "mini-game magic command" if mini_game_command else "text input",
                    type(exc).__name__,
                )

        if still_owned is not None and not still_owned():
            return False
        # The producer can yield while sending its own close. Do not even
        # begin a TTS interrupt if another input has already taken over.
        if not speech_current(interrupted_speech_id):
            return False
        host.audio_resampler.clear()
        # TTS protects audio by physical speech id. A changed id can
        # invalidate its cleanup without superseding the input itself.
        before_clear = host.current_speech_id
        if still_owned is None:
            cleared = await host._clear_tts_pipeline()
        else:
            cleared = await host._clear_tts_pipeline(still_owned=still_owned)
        if cleared is False and host.current_speech_id == before_clear:
            return False
        if (cleared is False or mini_game_command) and not speech_current(before_clear):
            return False
        if still_owned is not None and not still_owned():
            return False
        speech_id = host.current_speech_id
        await host.send_user_activity(interrupted_speech_id)
        return speech_current(speech_id) and (still_owned is None or still_owned())

    async def abandon_superseded_input(
        self, request_id, *, context_job=None, reply_turn=None, source_socket=None,
    ) -> None:
        """Release only the displaced input. A turn end would seal the newer bubble."""
        host = self._host
        if context_job is not None:
            context_job.cancel()
        if (
            reply_turn is not None and getattr(host, "_open_reply_turn", None) is reply_turn
            and getattr(host, "_active_text_request_id", None) == request_id
        ):
            host._active_text_request_id = None
        if request_id and source_socket is not None and source_socket is not host.websocket:
            await self._send_turn_abandoned(request_id, websocket=source_socket)
        elif request_id and request_id != getattr(host, "_active_text_request_id", None):
            await host._send_turn_abandoned(request_id)

    async def _interrupt_offline_reply(self, session) -> bool:
        """Stop ``session``'s reply and close it as its own AI turn.

        Every interruption point goes through here rather than awaiting
        ``handle_interruption()`` itself: an interruption takes the reply's
        close over from its completion (which then does not run), so it must
        be followed by the close, or that reply never gets a turn end.
        Returns whether a reply was interrupted.

        An interrupted reply's completion will not run, so the wrap-up it
        would have run (``_finalize_turn_after_emit``: renewal check, final
        swap, queued agent callbacks) is recorded as owed rather than run
        here: a newer reply is usually about to stream, and running it now
        could start a final swap or clear the renewal cache mid-reply. The
        next finalize pays it (the new turn's own completion, as before this
        change); when none comes, ``_settle_owed_turn_wrap_up`` pays it once
        the offline session is idle. Only a "response" reply owes one:
        ``handle_proactive_complete`` never runs that wrap-up.
        """
        host = self._host
        interrupt = getattr(session, "handle_interruption", None)
        if not callable(interrupt):
            return False
        try:
            kind = await interrupt()
        except asyncio.CancelledError as exc:
            # This task was cancelled while the interruption waited for the
            # reply's task (an ASR detector worker closed on an error or a
            # restart): the reply is taken over all the same, so close it now,
            # and send its frontend notice before the cancellation goes on, as
            # below, so it lands before any newer reply. The sends are best
            # effort and raise nothing; a second cancellation only cuts one
            # short.
            taken_over = getattr(exc, "interrupted_reply", None)
            if taken_over:
                frontend_send = host._close_taken_over_offline_reply(
                    taken_over, displaced=False,
                )
                if frontend_send is not None:
                    await frontend_send()
            raise
        if not kind:
            return False
        # Every caller starts its reply only after this returns, after its
        # user_activity, so the frontend notice lands before anything newer.
        # No TTS done: the interrupting path clears the pipeline itself.
        frontend_send = host._close_taken_over_offline_reply(kind, displaced=False)
        if frontend_send is not None:
            await frontend_send()
        return True

    def _close_taken_over_offline_reply(self, kind, *, displaced: bool):
        """Close an Offline reply whose close was taken over from its completion.

        The one rule for both takers: an interrupter
        (``_interrupt_offline_reply``) and a user reply that began over it
        (``_close_displaced_offline_turn``, ``displaced``). ``kind`` is what
        was handed over (``OmniOfflineClient.InterruptedReply``: the kind of
        turn end the skipped completion would have sent, whether the reply
        had streamed to the end, and the snapshot of a bound reply). The
        reply is closed as its own AI turn (``_close_interrupted_offline_turn``)
        and a "response" records its wrap-up as owed: the completion that
        would have run it will not run.

        Returns what the frontend still needs, as a callable returning an
        awaitable, or None:

        - the frontend copy of the reply's turn end, which seals the
          frontend's current bubble, when the reply said something and that
          bubble is still its own: a reply that streamed to the end and was
          only waiting on its completion (``kind.finished``: a claim leaves
          no live generation, and an interrupter starts its reply only after
          this), and any displaced reply, finished or cut mid-stream: the
          displacing reply has emitted nothing yet, and no user_activity came
          after the displaced reply's text. The turn end also releases the
          request a bound reply was for.
        - otherwise ``turn abandoned`` for the request a bound reply was for,
          which only releases what the frontend held for it: a reply an
          interrupter cut mid-stream is left to the interruption (its user
          input has split the bubbles), and one that said nothing has no
          bubble to seal.
        - nothing for an unbound reply: it answers no request of its own.

        A bound reply whose turn already ended (``_ReplyTurn.turn_ended``: a
        final discard sent its turn end while its generation was still live)
        is not closed again: the frontend already has (or is being sent) its
        turn end. Only its request id is released, as a close would, should
        the discard not have reached its own release yet, and nothing is
        returned. Every bound reply taken over is marked ``taken_over``; a
        discard recovery still running for it reads that, stops sending, and
        records and settles its own wrap-up (``_settle_owed_turn_wrap_up``)
        rather than running it inside the taker's hold.
        """
        from . import turn as bridge

        host = self._host
        owner = bridge._taken_over_reply_turn(kind)
        if owner is not None:
            owner.taken_over = True
            if owner.reply_tail is not None and not owner.reply_tail.completed:
                owner.reply_tail.registry.cancel_reply(owner.reply_tail, "reply_interrupted")
        if owner is not None and owner.turn_ended:
            if owner.request_id and host._active_text_request_id == owner.request_id:
                host._active_text_request_id = None
            return None
        finished = getattr(kind, "finished", False) is True
        taken_over = kind if isinstance(kind, str) else "response"
        is_response = str(taken_over) == "response"
        turn_end_msg = host._close_interrupted_offline_turn(taken_over)
        if is_response:
            self.defer_wrap_up()
        if isinstance(turn_end_msg, dict) and (finished or displaced):
            return lambda: host._send_turn_end_to_frontend(turn_end_msg)
        if is_response and owner is not None and owner.request_id:
            request_id = owner.request_id
            return lambda: host._send_turn_abandoned(request_id)
        return None

    async def _send_turn_abandoned(self, request_id, *, websocket=None) -> None:
        """Tell the frontend the reply to ``request_id`` was cut off.

        Not a ``turn end``: the reply was cut mid-stream, and the frontend
        seals whatever bubble is current on a turn end, which the
        interrupting turn is about to take over. This only releases what was
        held for ``request_id``: its rollback draft and last-submitted marker
        (which the skipped completion's turn end used to clear), and any
        deferred partial policy notice (dropped rather than shown). Best
        effort.
        """
        host = self._host
        try:
            if websocket is None:
                if not host._has_connected_websocket():
                    return
                websocket = host.websocket
            await websocket.send_json(WsEventType.SYSTEM.frame(
                data='turn abandoned',
                request_id=request_id,
            ))
        except Exception as e:
            logger.debug("[%s] turn abandoned not sent: %s", host.lanlan_name, e)

    async def _settle_owed_turn_wrap_up(self) -> None:
        """Pay an interrupted reply's owed wrap-up once nothing else will.

        Runs when the offline session reports it went idle
        (``_on_offline_session_idle``), when a typed input (a command that
        starts no reply included) or a mini-game command has been handled
        (``_with_owed_wrap_up_held``), and when an independent-ASR voice turn
        ends (``_abandon_core_voice_turn``). Left owed while one of
        those is still being handled (a typed input's or a voice turn's reply
        completion pays it, and a wrap-up between the interruption and that
        reply could start a final swap right before it, or while the user is
        still speaking; a command seals its own turn first), and while the
        offline session is not idle: a reply live, guard-paused, waiting on
        its completion, or a cancelled one still finishing its task (a tool
        handler, its history commit). The session's idle notification pays
        it once that drains. Nothing is paid without a live session: a
        torn-down one has its debt reset (``_init_renew_status``).
        """
        from . import turn as bridge

        host = self._host
        if not getattr(host, "_turn_wrap_up_owed", False):
            return
        if host.session is None or not host.is_active:
            return
        if getattr(host, "_reply_setup_depth", 0) > 0:
            return
        if host._voice_turn_holds_owed_wrap_up():
            return
        session = host.session
        if isinstance(session, bridge.OmniOfflineClient) and not session.is_idle():
            return
        await host._finalize_turn_after_emit()

    async def _with_owed_wrap_up_held(self, work, *, skip_settle_if=None):
        """Await ``work`` holding an owed wrap-up, then settle it.

        For input handling that interrupts the offline reply and then does
        its own work over several awaits: a typed input setting up its reply
        (``_process_stream_input``), a mini-game command sealing its own turn
        (``_maybe_handle_mini_game_magic_command``). The interrupted reply's
        task can end in that window, and its idle notification must not pay
        the wrap-up then. Settled once ``work`` is done, unless it returned
        ``skip_settle_if`` (the input was deferred and its replay settles); a
        cancelled ``work`` settles in a task of its own, since the session it
        interrupted may well live on and go idle no more. A failing settle
        never replaces an error ``work`` raised. Returns what ``work``
        returned.
        """
        host = self._host
        host._reply_setup_depth = getattr(host, "_reply_setup_depth", 0) + 1
        cancelled = False
        result = None
        try:
            result = await work
            return result
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            host._reply_setup_depth -= 1
            deferred = skip_settle_if is not None and result is skip_settle_if
            if cancelled:
                # In a task of its own, and never in place of the
                # cancellation this finally is carrying.
                if getattr(host, "_turn_wrap_up_owed", False):
                    try:
                        host._fire_task(host._settle_owed_turn_wrap_up())
                    except Exception as settle_error:
                        logger.warning(
                            "[%s] owed turn wrap-up after a cancelled input failed: %s",
                            host.lanlan_name,
                            settle_error,
                        )
            elif not deferred:
                try:
                    await host._settle_owed_turn_wrap_up()
                except Exception as settle_error:
                    logger.warning(
                        "[%s] owed turn wrap-up after an input failed: %s",
                        host.lanlan_name,
                        settle_error,
                    )
            if (
                not cancelled
                and not deferred
                and host._reply_setup_depth == 0
                and getattr(host, "_pending_sticker_items", None)
            ):
                is_speaking = getattr(host, "_is_speaking_for_sticker", None)
                schedule_flush = getattr(host, "_schedule_deferred_sticker_flush", None)
                if callable(schedule_flush) and (not callable(is_speaking) or not is_speaking()):
                    schedule_flush()

    def _voice_turn_holds_owed_wrap_up(self) -> bool:
        """Whether an independent-ASR voice turn still holds the owed wrap-up.

        The voice counterpart of ``_with_owed_wrap_up_held``, for a turn that
        interrupts the offline reply at speech onset and gets its reply only
        once the user has finished speaking. The hold is the turn's id
        (``_voice_turn_wrap_up_hold``), set before that interruption and
        released when the turn ends (``_abandon_core_voice_turn``, which
        every end of a Core voice turn goes through, after its reply call
        has returned); the reply's own completion pays the debt. A newer
        voice turn replaces the hold, ``_init_renew_status`` clears it, and
        a hold whose turn record is gone (every end of a turn drops its
        record) no longer counts and is dropped here, so a missed release
        cannot keep the debt unpaid.
        """
        from . import turn as bridge

        host = self._host
        turn_id = getattr(host, "_voice_turn_wrap_up_hold", None)
        if turn_id is None:
            return False
        if turn_id in (getattr(host, "_core_multimodal_turns", None) or {}):
            return True
        bridge.set_manager_voice_turn_wrap_up_hold(host, None)
        return False

    def _on_offline_session_idle(self) -> None:
        """``OmniOfflineClient.on_idle``: its last reply call returned.

        Sync (called from the client's own task): an owed wrap-up is paid in
        a task of its own, which checks the session again when it runs.
        """
        host = self._host
        if getattr(host, "_turn_wrap_up_owed", False):
            host._fire_task(host._settle_owed_turn_wrap_up())

    def _close_interrupted_offline_turn(self, kind: str = "response") -> dict | None:
        """Close an offline reply whose close was handed over to the caller.

        ``kind`` is what ``handle_interruption()`` (or a displacing begin)
        reported: the turn end the skipped completion would have sent. When
        it carries the reply's own snapshot (``InterruptedReply.owner``, the
        ``_ReplyTurn`` Core handed over with the reply), the close uses that
        reply's request id and meta, never the shared fields, which by now
        may hold another reply's (a newer typed input's id, or the meta a
        retired client's parked avatar reply staged), and releases the shared
        ones only while they still hold its own. An unbound reply
        (independent-ASR voice, proactive) answers no request: only a typed
        input sets ``_active_text_request_id`` and every typed reply is
        bound, so whatever that field holds is a typed turn's (one still
        setting up its reply, under the cut one) and is left alone. An
        unbound "response" still carries the pending turn meta.
        "agent_callback" is a proactive reply, closed with ``turn end
        agent_callback`` as ``handle_proactive_complete`` would, so
        cross_server does not send an analyze request for it. Without a turn
        end, the text it already said is glued onto the next reply's AI turn
        in the activity tracker, and ``cross_server`` never leaves its
        assistant turn: the next reply lands in the same memory message and
        the interrupting user input is written after it.

        Runs before the next reply emits anything. For a response it carries
        any pending turn meta (an interrupted avatar-interaction reply still
        owns it: the avatar path clears it only after prompt_ephemeral
        returns), so cross_server keeps that text on the isolated avatar
        path, off ordinary memory. A bound reply's request id is retired
        (what the completion would have done) and its turn end carries it.
        It flushes the tracker and puts a sync-only turn end on the queue;
        the WebSocket and TTS are the caller's business. Nothing said since
        the last turn end means no turn end to send, but the request id and
        the turn meta are taken either way, so neither can ride the next
        turn's turn end. A discard that emptied the AI-turn buffer did not
        end cross_server's turn (``_discarded_turn_open``), so that still
        counts as said. Returns the turn end it queued, or None.
        """
        from . import turn as bridge

        host = self._host
        owner = bridge._taken_over_reply_turn(kind)
        host._close_reply_observation(owner, "interrupted")
        if owner is None:
            host._close_external_reply_observation(getattr(host, "_current_ai_turn_observation", None), "interrupted")
        kind = str(kind) if isinstance(kind, str) else "response"
        said = bool(host._current_ai_turn_text) or getattr(
            host, "_discarded_turn_open", False
        )
        if kind == "agent_callback":
            if not said:
                # No turn end goes out; what the cut reply noted about its
                # tool calls must still not ride on the next turn.
                host._close_turn_tool_state()
                return None
            host._flush_ai_turn_text_to_tracker()
            return host._queue_agent_callback_turn_end()
        request_id = None
        if owner is not None:
            request_id = owner.request_id
            if request_id and host._active_text_request_id == request_id:
                host._active_text_request_id = None
        if not said:
            if owner is None or (
                owner.meta is not None and host._pending_turn_meta is owner.meta
            ):
                host._pending_turn_meta = None
            host._close_turn_tool_state()
            return None
        turn_end_msg = host._queue_turn_end(request_id, reply_turn=owner)
        host._flush_ai_turn_text_to_tracker()
        return turn_end_msg

    def _close_displaced_offline_turn(self, kind: str = "response"):
        """``OmniOfflineClient.on_response_displaced``: a user reply began
        over this one without an interruption and handed its close here.

        Called synchronously from the new reply's begin, before it emits
        anything, so the AI-turn buffer holds only the displaced reply's
        text, and closed by the same rule as an interrupted one
        (``_close_taken_over_offline_reply``). Unlike an interruption, no
        user_activity came between the displaced reply's text and the new
        reply, so the frontend's current bubble is still the displaced
        reply's whether it streamed to the end or was cut mid-stream: it gets
        the frontend copy of its turn end, which seals that bubble before the
        new reply starts its own (and releases a bound reply's request). This
        callback is sync, so it returns that send for the client to await
        right after the begin, before the new reply sends its provider
        request: it reaches the WebSocket before that reply's first chunk,
        however long the send itself takes (a task could lose that race).
        Returns None when there is nothing to send. No TTS done: the new
        reply streams on the current speech id.
        """
        host = self._host
        return host._close_taken_over_offline_reply(kind, displaced=True)

    def _begin_reply_turn(
        self,
        *,
        speech_id: str | None,
        request_id: str | None = None,
        meta: dict | None = None,
        bind: bool = True,
    ) -> _ReplyTurn:
        """Open the snapshot for a reply Core is about to hand to the Offline client.

        It becomes the open reply that ``_carry_reply_turn`` moves along; the
        caller attaches ``session`` right before the hand-over and passes the
        snapshot to ``_end_reply_turn`` once the reply has returned.
        """
        from . import turn as bridge

        host = self._host
        reply_turn = bridge._ReplyTurn(speech_id=speech_id, request_id=request_id, meta=meta)
        if bind:
            host._open_reply_turn = reply_turn
        return reply_turn

    def _end_reply_turn(self, reply_turn: _ReplyTurn) -> None:
        host = self._host
        if host._open_reply_turn is reply_turn:
            if reply_turn.session is None and getattr(host, "_active_text_request_id", None) == reply_turn.request_id:
                # Cancelled during preparation: no client completion can release it.
                host._active_text_request_id = None
            host._open_reply_turn = None
            if getattr(host, "_pending_sticker_items", None):
                is_speaking = getattr(host, "_is_speaking_for_sticker", None)
                schedule_flush = getattr(host, "_schedule_deferred_sticker_flush", None)
                if callable(schedule_flush) and (not callable(is_speaking) or not is_speaking()):
                    schedule_flush()

    def _generating_reply(self) -> _ReplyTurn | None:
        """The client's producer can still own A while the host prepares B."""
        session = getattr(self._host, "session", None)
        owner = getattr(session, "_active_reply_owner", None)
        if isinstance(owner, _ReplyTurn) and owner.session is session:
            return owner
        return None

    def owns_discard_output(self, reply_turn, request_id, *, request_bound: bool) -> bool:
        host = self._host
        if reply_turn is not None:
            if reply_turn.taken_over or reply_turn.turn_ended or not host._reply_turn_is_current(reply_turn):
                return False
            generating = self._generating_reply()
            if generating is not None:
                # Output belongs to the live producer, not the pending request.
                # A different speaker can take the audio without replacing the
                # client, so also check the reply's own speech id.
                return (
                    generating is reply_turn
                    and (not request_bound or reply_turn.request_id == request_id)
                    and self.same_reply_speech(reply_turn.speech_id)
                )
        # Legacy callbacks and clients without a bound generation.
        return not request_bound or host._active_text_request_id == request_id

    def _carry_reply_turn(self, previous_speech_id: str | None, *, reply_in_progress: bool = False) -> None:
        """Move the open reply onto the speech id that just replaced ``previous_speech_id``.

        Only for the two rotations that start no turn. After the hot-swap
        promotion, a reply the old session was cut off in is still the host's
        turn, and its late completion is the only thing that closes it. A
        truncation recovery re-speaks the same reply under a fresh id, and its
        remaining steps must keep treating that reply as the owner.
        """
        from . import turn as bridge

        host = self._host
        reply_turn = getattr(host, "_open_reply_turn", None)
        if reply_turn is None or reply_turn.speech_id != previous_speech_id:
            reply_turn = self._generating_reply()
        moved_open_reply = reply_turn is not None and reply_turn.speech_id == previous_speech_id
        if moved_open_reply:
            reply_turn.speech_id = host.current_speech_id
        # A turn she started herself stays hers under the new id.
        hers = bool(previous_speech_id) and getattr(host, "_assistant_turn_speech_id", None) == previous_speech_id
        if hers:
            bridge.set_manager_assistant_turn_speech_id(host, host.current_speech_id)
        # The same turn for the toolkit too: a play still looking up its song
        # under the old id is not stale (ToolCallingMixin._toolkit_turn_lineage).
        remember = getattr(host, "_remember_bounded", None)
        if previous_speech_id and host.current_speech_id and callable(remember):
            remember("_tool_continued_from", str(host.current_speech_id), str(previous_speech_id))
        # And the same user turn: its turn end carries that turn's serial
        # under the new id (_note_turn_toolkit_state).
        from main_logic.toolkit.turn_check import carry_user_turn_serial

        # An old id never noted is pinned only for a reply still under way
        # (``reply_in_progress``: a truncation recovery re-speaking it; or the
        # open reply moved here). An idle hot swap leaves the new id unnoted,
        # for the user's next words (_note_user_turn).
        carry_user_turn_serial(
            host, previous_speech_id, host.current_speech_id,
            pin_unknown=not hers and (moved_open_reply or reply_in_progress),
        )

    def _reply_turn_is_current(self, reply_turn: _ReplyTurn) -> bool:
        """Does this reply still own the host's turn?

        While its client is still ``host.session`` the answer is yes, as before
        replies carried a snapshot: turn succession on a live client belongs to
        the interruption path, which cancels the reply before the interrupter's
        turn starts. A retired client (closed by ``end_session`` or a hot swap)
        has no such hand-over, so its reply owns the turn only while the host is
        still on the speech id it spoke under. Every writer that starts a turn
        assigns a fresh speech id, and the rotations that start no turn (the
        hot-swap promotion, a truncation recovery) carry the open reply along.

        Client identity alone cannot decide it: ``end_session`` closes the client
        before it clears ``host.session``, and after a hot swap the retired
        client's completion is still the only thing that closes the turn it cut.
        """
        host = self._host
        if reply_turn.session is host.session:
            return True
        return host.current_speech_id == reply_turn.speech_id

    def _stand_down_reply_turn(self, reply_turn: _ReplyTurn) -> None:
        """Leave the host's newer turn alone; release only the request id this reply owns.

        A newer voice or proactive turn does not replace
        ``_active_text_request_id``, so the id may still be this reply's and
        would otherwise ride on that turn's end. A staged meta is left to the
        path that staged it (the avatar path clears its own once it sees the
        speech id moved on).
        """
        host = self._host
        logger.info(
            "[%s] a retired reply completed after the host moved to a newer turn "
            "(request_id=%s); leaving that turn alone",
            host.lanlan_name,
            reply_turn.request_id,
        )
        if host._active_text_request_id == reply_turn.request_id:
            host._active_text_request_id = None

    async def handle_response_complete(self, *, reply_turn: _ReplyTurn | None = None):
        """Qwen completion callback: handles the Core API's response-complete event, including TTS and hot-swap logic.

        ``reply_turn`` is set when Core bound the callback to one Offline reply
        (``_ReplyTurn``). Such a completion ends the turn with its own request id
        and meta rather than whatever the shared fields hold when it finally
        runs, and when a newer turn already owns the host
        (``_reply_turn_is_current``) it leaves every shared effect (TTS done,
        turn end, AI text flush, wrap-up) to that turn. When a final discard
        already ended its turn (``_ReplyTurn.turn_ended``) it does nothing: the
        discard sent that turn end and has settled the wrap-up itself, or
        recorded it as owed when the reply was taken over meanwhile.

        Unbound completions read the shared fields as they stand: realtime
        clients, which guard their own turn ends, and the Offline replies Core
        does not bind (independent-ASR voice turns, whose completion runs inside
        ``close()`` rather than after it, and proactive replies without
        ``on_proactive_done``). An unbound reply keeps no record of a discard's
        turn end, so after a final discard it still ends the turn a second
        time. Skipping the completion on the client side instead would lose the
        only close whenever the discard stood down without ending the turn.
        """
        host = self._host
        if reply_turn is not None and reply_turn.turn_ended:
            return
        # Before takeover cleanup, reject late nonowners so they cannot clear takeover
        # TTS (mirrored dialogue) and bookkeeping.
        if reply_turn is not None and not host._reply_turn_is_current(reply_turn):
            host._stand_down_reply_turn(reply_turn)
            return

        if reply_turn is None:
            active_request_id = host._active_text_request_id
            tts_expected_speech_id = None
        else:
            active_request_id = reply_turn.request_id
            tts_expected_speech_id = reply_turn.speech_id

        if host._takeover_active:
            logger.info("[%s] session takeover active: dropping ordinary realtime response completion", host.lanlan_name)
            owns_speech = reply_turn is None or host.current_speech_id == reply_turn.speech_id
            expected_speech_id = host.current_speech_id if owns_speech else None
            # Release the old turn before either await can admit a successor.
            if reply_turn is None or getattr(host, "_pending_turn_meta", None) is reply_turn.meta:
                host._pending_turn_meta = None
            if owns_speech:
                host._reset_ai_turn_buffer()
                host._discarded_turn_open = False
            if reply_turn is not None:
                reply_turn.turn_ended = True
            if host._active_text_request_id == active_request_id:
                host._active_text_request_id = None
            try:
                if owns_speech:
                    await host._clear_tts_pipeline(
                        still_owned=lambda: host.current_speech_id == expected_speech_id,
                    )
            finally:
                if active_request_id:
                    await host._send_turn_abandoned(active_request_id)
            return

        if host.use_tts and host.tts_thread and host.tts_thread.is_alive():
            logger.info("📨 Response complete (LLM 回复结束)")
            try:
                await host._request_tts_done_for_turn(
                    "handle_response_complete",
                    expected_speech_id=tts_expected_speech_id,
                )
            except Exception as e:
                logger.warning(f"⚠️ 发送TTS结束信号失败: {e}")
            # A new round may begin while awaiting tts_cache_lock above; recheck.
            if reply_turn is not None and not host._reply_turn_is_current(reply_turn):
                host._stand_down_reply_turn(reply_turn)
                return
        try:
            await host._emit_turn_end(active_request_id, reply_turn=reply_turn)
        finally:
            # Compare-and-clear shared fields only while matching this snapshot, preserving
            # new request_ids submitted before turn-end delivery.
            if host._active_text_request_id == active_request_id:
                host._active_text_request_id = None

        # WS turn-end sends yield too; intervening new rounds finalize themselves.
        if reply_turn is not None and not host._reply_turn_is_current(reply_turn):
            host._stand_down_reply_turn(reply_turn)
            return
        note_complete = getattr(host, "_note_voice_response_completed", None)
        if callable(note_complete):
            note_complete()
        await host._finalize_turn_after_emit()

    async def _finalize_turn_after_emit(self) -> None:
        """Unified wrap-up after turn end: renew/prewarm decision + agent callback delivery.

        Shared by ``handle_response_complete`` and the recovery / too-long-final
        branches of ``handle_response_discarded``, so that consecutive
        RESPONSE_LENGTH_TRUNCATED / RESPONSE_TOO_LONG runs don't skip session
        archiving/prewarming and fall into the "context grows → keeps truncating
        and recovering" loop.
        """
        from . import turn as bridge

        host = self._host
        host._turn_wrap_up_owed = False
        # ── Hot-switch logic ─────────────────────────────────────────────────────────
        # Duplex can archive completed turns, but it never has a second
        # interaction waiting for a summary or a cache to transfer.
        session = getattr(host, "session", None)
        if getattr(session, "_is_gemini_duplex", False) is True:
            archived = getattr(session, "_duplex_archived_turn", 0)
            if host._session_turn_count - archived >= bridge.SESSION_TURN_THRESHOLD:
                try:
                    host.sync_message_queue.put({"type": "system", "data": "renew session"})
                except Exception as exc:
                    logger.warning("Duplex archive request failed (%s)", type(exc).__name__)
                else:
                    session._duplex_archived_turn = host._session_turn_count
        elif not host.is_hot_swap_imminent:
            try:
                # 1. Turn or context-token thresholds prepare new sessions and archive memory.
                #    Removed elapsed>=40s time-only triggers: prolonged idle must not force
                #    cache archives; actual turns/tokens drive them.
                if hasattr(host, 'is_preparing_new_session') and not host.is_preparing_new_session:
                    _turn_threshold_met = host._session_turn_count >= bridge.SESSION_TURN_THRESHOLD
                    # Total history-token threshold on cold post-turn paths;
                    # synchronous count_tokens suffices (ten messages total <50ms).
                    # Multimodal m.content is list[dict] with image_url base64;
                    # str() would count base64, prematurely exhausting budgets.
                    # Count visible text only.
                    if isinstance(host.session, bridge.OmniOfflineClient):
                        from utils.tokenize import count_tokens as _ct

                        def _budget_text(message) -> str:
                            content = getattr(message, "content", "")
                            if isinstance(content, str):
                                return content
                            if isinstance(content, list):
                                return "\n".join(
                                    str(part.get("text") or "").strip()
                                    for part in content
                                    if isinstance(part, dict)
                                    and str(part.get("type") or "") in {"text", "input_text", "output_text"}
                                )
                            return ""

                        _ctx_total = sum(
                            _ct(_budget_text(m))
                            for m in host.session._conversation_history[1:]
                        )
                        _ctx_threshold_met = _ctx_total >= bridge.SESSION_ARCHIVE_TRIGGER_TOKENS
                    else:
                        _ctx_threshold_met = False
                    if _turn_threshold_met or _ctx_threshold_met:
                        logger.info(
                            "[%s] Main Listener: session renewal threshold met "
                            "(turns=%d/%d turn_threshold=%s context_tokens=%d/%d "
                            "context_threshold=%s). Marking for new session preparation.",
                            host.lanlan_name,
                            host._session_turn_count,
                            bridge.SESSION_TURN_THRESHOLD,
                            _turn_threshold_met,
                            _ctx_total if isinstance(host.session, bridge.OmniOfflineClient) else 0,
                            bridge.SESSION_ARCHIVE_TRIGGER_TOKENS,
                            _ctx_threshold_met,
                        )
                        host.is_preparing_new_session = True
                        host.summary_triggered_time = bridge.datetime.now()
                        host.message_cache_for_new_session = []
                        host._memory_summary_boundary_id = bridge.uuid4().hex
                        host.initial_cache_snapshot_len = 0
                        host._primed_context_snapshot = None
                        host.initial_next_session_context_snapshot_len = 0
                        host.sync_message_queue.put({
                            'type': 'system', 'data': 'renew session',
                            'boundary_id': host._memory_summary_boundary_id,
                        })

                # 2. Agent results trigger immediate warm-up for pending extra prompts, without 40s waits.
                #    The rest of a split voice batch needs no new session: it goes out on
                #    this one as soon as she has finished the part before it, and newer
                #    notices follow it.
                extras = getattr(host, 'pending_extra_replies', None) or []
                has_extra = False
                if extras:
                    callbacks = ProactiveDeliveryCoordinator.for_manager(host).callbacks
                    has_extra = bool(callbacks.ahead_of_voice_tail(extras))
                if (has_extra and not host.is_preparing_new_session
                        and getattr(host.session, "_is_openai_live", False) is not True):
                    await host._trigger_immediate_preparation_for_extra()

                # 3. Background warm-up after 10s for scheduled triggers;
                #    immediate paths start internally via _trigger_immediate_preparation_for_extra.
                if host.is_preparing_new_session and \
                        host.summary_triggered_time and \
                        (bridge.datetime.now() - host.summary_triggered_time).total_seconds() >= 10 and \
                        (not host.background_preparation_task or host.background_preparation_task.done()) and \
                        not (host.pending_session_warmed_up_event and host.pending_session_warmed_up_event.is_set()):
                    logger.info(f"[{host.lanlan_name}] Main Listener: Conditions met to start BACKGROUND PREPARATION of pending session.")
                    host.pending_session_warmed_up_event = asyncio.Event()
                    host.background_preparation_task = asyncio.create_task(host._background_prepare_pending_session())

                # 4. Finished warm-up +current turn completion performs final hot switch.
                elif host.pending_session_warmed_up_event and \
                        host.pending_session_warmed_up_event.is_set() and \
                        not host.is_hot_swap_imminent and \
                        (not host.final_swap_task or host.final_swap_task.done()):
                    logger.info(
                        "Main Listener: OLD session completed a turn & PENDING session is warmed up. Triggering FINAL SWAP sequence.")
                    bridge.set_manager_hot_swap_imminent(host, True)
                    host.pending_session_final_prime_complete_event = asyncio.Event()
                    host.final_swap_task = asyncio.create_task(
                        host._perform_final_swap_sequence()
                    )
            except Exception as e:
                logger.error(f"💥 Hot-swap preparation error: {e}")

        # After each turn: deliver any queued agent task callbacks via LLM rephrase
        if host.pending_agent_callbacks:
            ProactiveDeliveryCoordinator.for_manager(host).callbacks.wake()

        # Flush any non-interrupting stickers queued during this turn once TTS
        # generation is also complete (or immediately when TTS is disabled/unused).
        if getattr(host, "_pending_sticker_items", None):
            is_speaking = getattr(host, "_is_speaking_for_sticker", None)
            schedule_flush = getattr(host, "_schedule_deferred_sticker_flush", None)
            if callable(schedule_flush) and (not callable(is_speaking) or not is_speaking()):
                schedule_flush()

    def _remember_bounded(self, attr: str, key: str, value) -> None:
        host = self._host
        table = getattr(host, attr, None)
        if not isinstance(table, dict):
            table = {}
            setattr(host, attr, table)
        table.pop(key, None)
        table[key] = value
        # A few recent realtime turns are enough: a continuation follows its call within seconds.
        while len(table) > 32:
            table.pop(next(iter(table)))

    def _link_tool_continuation(self, previous_turn_id, new_turn_id) -> None:
        """Record that ``new_turn_id`` continues ``previous_turn_id`` after a tool call.

        A realtime provider without server VAD rotates the speech id at every
        response.done (``rotate_speech_id_for_response_done``), including the
        one of a response that called a tool and is answered by a follow-up
        response. Called under ``host.lock``; must not await.
        """
        host = self._host
        previous = str(previous_turn_id or "")
        call_owners = getattr(host, "_tool_call_turn_ids", None) or {}
        if previous and previous in call_owners:
            host._remember_bounded("_tool_continued_from", str(new_turn_id or ""), previous)
            # The continuation answers the same user turn (as _carry_reply_turn).
            from . import tool_calling as bridge

            bridge.carry_user_turn_serial(
                host, previous, new_turn_id, pin_unknown=call_owners.get(previous) == "user",
            )

    def _toolkit_turn_lineage(self, turn_id: str) -> list[str]:
        """``turn_id`` and the turns it continues after tool calls, newest first."""
        host = self._host
        lineage: list[str] = []
        links = getattr(host, "_tool_continued_from", None) or {}
        current = str(turn_id or "")
        while current and current not in lineage and len(lineage) <= 32:
            lineage.append(current)
            current = links.get(current, "")
        return lineage
