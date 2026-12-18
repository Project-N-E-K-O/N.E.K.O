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

"""End-of-visit sequencing, handback, durable sealing and bounded shutdown."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from config.visit_settings import VISIT_INBOX_HANDOFF_ABS_MAX_S
from services.visit import inbox_handoff, transcript_upload
from services.visit.runtime_common import (
    ABORT_REASONS,
    FINALIZE_REASONS,
    PHASE_ENDED,
    PHASE_ENDING,
    STATUS_FOR_REASON,
    leave_reason_for,
)
from services.visit.transcript_upload import USAGE_KEYS
from utils.visit_route_state import finalize_visit_route_state, get_visit_route_state

from .ports import logger, process, timeouts, transport

_HANDOFF_POLL_S = 0.25
_VOICE_OFF_SEND_S = 1.0
_VOICE_OFF_PAGE_S = 2.5  # Bound the voice-off display write before releasing the private TTS chain.


class FinalizeMixin:
    """Session exit must preserve the order of voice-off, takeover release, ending and ended."""

    def request_finalize(
        self, reason: str, *, peer_reason: Optional[str] = None, status_details: Optional[dict] = None,
    ) -> bool:
        """Flip to ``ending`` now and start the exit flow (idempotent, never awaits).

        Once the takeover is released ``is_visit_route_active`` is false (the
        family's typing goes to ordinary chat; before that it is refused);
        the slot stays locked until the exit flow completed.
        """
        if self._exit_task is not None or self._terminated:
            # Shutdown started/already finalized: start no concurrent finalization racing shutdown file closure.
            return False
        if reason not in FINALIZE_REASONS and reason not in ABORT_REASONS:
            logger.warning("visit %s: unknown finalize reason %r, using route_end", self.visit_id[:6], reason)
            reason = "route_end"
        self.finalize_reason = reason
        self.peer_reason = peer_reason
        self.status_code = STATUS_FOR_REASON.get(reason)
        self.status_details = dict(status_details or {})
        self.finalize_at = self.clock()
        self._was_phase = self.phase
        self._set_phase(PHASE_ENDING)
        self._exit_task = asyncio.ensure_future(self._exit_flow())
        return True

    @property
    def exit_task(self) -> Optional[asyncio.Task]:
        return self._exit_task

    def _sends_leave(self) -> Optional[str]:
        # Send only to potential recipients: verified peers or joined peers just rejected verification, so they end immediately too.
        if self.peer is None and not self.peer_present:
            return None
        return leave_reason_for(self.finalize_reason or "", side=self.side, done_received=self.done_received)

    async def _exit_flow(self) -> None:
        reason = self.finalize_reason or "route_end"
        try:
            await self._exit_steps(reason)
        except Exception as exc:  # noqa: BLE001 - Every finalization step is best effort; always deregister at the end.
            logger.error("visit %s: exit flow failed: %r", self.visit_id[:6], exc)
        finally:
            # Shutdown cancelled finalization: shutdown() handles files/takeover/deregistration in file-first order;
            # never run concurrent teardown closing/deregistering before archival. Skip via a guard, not ``return``:
            # returning from ``finally`` would swallow the in-flight CancelledError/BaseException (issue #3792).
            if not self._shutdown_started:
                if not self._files_done:
                    # Prior steps failed: transcript/spool closure remains mandatory; shutdown handles its own path.
                    try:
                        await self._finish_files(reason)
                    except Exception as exc:  # noqa: BLE001
                        logger.error("visit %s: files not finalized: %r", self.visit_id[:6], exc)
                if not self._handback_started:
                    # Intermediate failure/cancellation stops waiting for unqueued segments but still returns callbacks, neither dropping nor withholding forever.
                    if self.handoff is not None:
                        self.handoff.abandon()
                    self._start_handback()
                await self._teardown()

    def _start_handback(self) -> None:
        self._handback_started = True
        process().detach(self._hand_back_callbacks())

    async def _exit_steps(self, reason: str) -> None:
        # 1. Finish current local line first, placing text{final} before leave and into this transcript.
        await self.close_current_line("visit_end")
        # 1b. Voice off before private chat gets the TTS chain back (OD-15 v4): the page taps the shared assistant
        # output. Two writes, both before the takeover is released:
        #   - ``visit_state_change{voice_off}`` straight on the display socket (not via the queue): private replies'
        #     TTS audio reaches the page over this same connection afterwards, so the page drops the tap before any
        #     private audio can arrive (one connection keeps order). It is bounded by the frame write timeout; if it
        #     failed, that connection cannot carry private audio either.
        #   - the voice-off ``media`` snapshot (finalizing is already true), so the iframe unpublishes as well.
        # Writes are awaited, never cancelled (a cut-off frame is worse than a late one).
        if self.ready_exchanged and self._audio_gate and not self.cat_scene_active:
            page_off = self.spawn(self.host.send_frame({
                "type": "visit_state_change", "action": "voice_off", "side": self.side,
                "visit_id": self.visit_id, "ts": self.wall(),
            }), name="voice-off-page")
            media_off = self.spawn(self.send_media(), name="voice-off") if self.transport_alive() else None
            await asyncio.wait([page_off], timeout=_VOICE_OFF_PAGE_S)
            if media_off is not None:
                await asyncio.wait([media_off], timeout=_VOICE_OFF_SEND_S)
            confirmed = page_off.done() and not page_off.cancelled() and page_off.exception() is None and page_off.result()
            if not confirmed:
                logger.warning("visit %s: voice-off frame not confirmed on the page before takeover release",
                               self.visit_id[:6])
        # 2. Close data channels in background: drain -> leave -> retransmission grace, blocking no later steps.
        closing = self._closing_task = asyncio.ensure_future(self._close_channel(reason))
        # 3. Retain callbacks temporarily, immediately release takeover so family resumes ordinary chat.
        input_stamp = self.host.last_user_input()
        input_released = True
        if self.takeover_token is not None:
            try:
                self.hold_token = self.host.hold_callbacks(self.inbox.accept)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: callback hold failed: %s", self.visit_id[:6], type(exc).__name__)
            try:
                self.host.release_takeover(self.takeover_token)
            except Exception as exc:  # noqa: BLE001 - Retain token for teardown retry.
                logger.warning("visit %s: takeover release failed: %s", self.visit_id[:6], type(exc).__name__)
                input_released = False
            else:
                # False means token no longer owns input; takeover already moved, counting as handback.
                self.takeover_token = None
        # Push ending only after takeover release, because the page restores ordinary input immediately and visit routing must not block it;
        # before release, finalizing rejects visit submissions with request_id for undelivered marking/text restoration.
        if input_released:
            if self.takeover_lease is not None:
                self.takeover_lease.enter_draining()
            if self.activated:
                await self.push(PHASE_ENDING, reason=reason)
            else:
                # Admission failures never became a visit. Surface the existing status banner immediately and keep
                # the frontend out of the misleading "ending" phase; ended below releases the temporary slot.
                await self._publish_final_status()
        # Release failed: do not push ending; remain visit UI, rejecting/finalizing submissions until teardown retries then sends ended.
        if self.activated and not self.cat_scene_active:
            self.handoff = inbox_handoff.InboxHandoff(self.visit_id, finalize_at=self.clock(), clock=self.clock)
        # 4. Optional homecoming line, abandoned if family speaks first; failure cannot block archival/handback.
        if self.activated and not self.cat_scene_active:
            try:
                await self.say_ritual(reason, input_stamp=input_stamp)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: home-coming line failed: %r", self.visit_id[:6], exc)
                if self.handoff is not None:
                    self.handoff.skip("ritual")  # No playback will occur; handback stops waiting.
        await self._settle_activation()
        # 5. Await channel closure; iframe must remain to send leave until then.
        await asyncio.wait([closing], timeout=timeouts().close_wait())
        if not closing.done() and self.outbox.reserved_bytes:
            # Accepted family lines still persisting with reservations must enqueue before leave; teardown cannot remove pump/transport
            # prematurely or persisted/room-updated lines never reach peers. Wait additionally, bounded against stuck disk.
            await asyncio.wait([closing], timeout=timeouts().reserved_send())
        if not closing.done():
            # Closure exceeded deadline: stop receives first, unregister transport/cancel closure, then seal; otherwise late retransmitted
            # peer lines get acknowledgments after archival but never enter transcripts.
            logger.warning("visit %s: channel close did not finish; retiring it", self.visit_id[:6])
            closing.cancel()  # Its finally sends owed acknowledgments/stop{reason} before deregistration.
            await asyncio.wait([closing], timeout=timeouts().shutdown_step())
            # Deregister again idempotently so blocked finally sends/cancellation elsewhere cannot permit receives before archival.
            transport().unregister(self.transport)
        flushed = await self._flush_display(timeouts().display_flush())  # Display the full farewell before ended.
        self._ended_published = True  # Queue no more display frames after this point; complete late-finalization lines enter transcripts only.
        if not flushed:
            # Stuck page delivery stops display queues; GET /state replays transcripts. ended neither writes concurrently nor waits behind them.
            await self._retire_display(timeouts().display_flush())
        if self.takeover_token is not None:
            # Retry failed early takeover release before ended; seeing it restores page input, which cannot remain visit-owned
            # and reject until teardown.
            try:
                self.host.release_takeover(self.takeover_token)
            except Exception as exc:  # noqa: BLE001 - Retain token for teardown retry; managers still holding takeover need its sole token.
                logger.warning("visit %s: takeover release failed again before ended: %s",
                               self.visit_id[:6], type(exc).__name__)
            else:
                self.takeover_token = None
                if self.takeover_lease is not None:
                    self.takeover_lease.enter_draining()
        await self.push(PHASE_ENDED, reason=reason, peer_reason=self.peer_reason)
        await self._publish_final_status()
        self._set_phase(PHASE_ENDED)
        # 6/7. Seal transcript .upload.json first -> spool finalize -> background digest/last-summary work.
        await self._finish_files(reason)
        # 8. Optional debrief only after actual visits; failures still permit handback.
        if self.activated and not self.cat_scene_active:
            try:
                await process().run_debrief(self, input_stamp=input_stamp)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: debrief failed: %r", self.visit_id[:6], exc)
                if self.handoff is not None:
                    self.handoff.skip("debrief")
        # 9. Return VisitInbox after ritual/debrief playback or fallback deadline; independent tasks without character locks.
        # After route pop, inbox_handoff still forwards ended events to it.
        self._start_handback()

    async def _finish_files(self, reason: str) -> None:
        """Seal the transcript, finalize the spool, start the memory commits (once; mandatory)."""
        if self._files_done:
            return
        self._files_done = True
        self._files_gen = process().stop_generation()
        if self.cat_scene_requested:
            # Keep the same receive boundary as archival without creating a
            # journal, VisitSpool, summary or memory task.
            self._rx_closed = True
            await self._settle_delivering(timeouts().shutdown_step())
            return
        if await self.seal_and_finalize(reason):
            self._spawn_memory_commits()

    async def _close_channel(self, reason: str) -> None:
        """Drain (normal ends), ``leave``, its resend window; then stop the iframe and drop the transport."""
        leave_reason = self._sends_leave()
        try:
            if leave_reason is not None and self.transport_alive():
                now = self.clock()
                if reason not in ("delivery_failed", "shutdown"):
                    deadline = self.outbox.begin_drain(now)
                    while not self.outbox.drain_done(self.clock()) and self.clock() < deadline:
                        self.kick()
                        await asyncio.sleep(0.1)
                # Accepted family lines persisting with reservations must precede leave; wait until enqueue/reservation abandonment.
                # No limit here: finalization bounds this close task by _CLOSE_WAIT_S plus
                # _RESERVED_SEND_MAX_S while reserved, then cancels; shutdown cancels too.
                while self.outbox.reserved_bytes:
                    await asyncio.sleep(0.05)
                try:
                    self.outbox.send({"t": "leave", "v": 1, "reason": leave_reason}, now=self.clock())
                except ValueError as exc:
                    # Without enqueue, no retransmission window can occur because leave_done never becomes true.
                    logger.warning("visit %s: leave not queued: %s", self.visit_id[:6], exc)
                else:
                    self.kick()
                    while not self.outbox.leave_done(self.clock()):
                        self.kick()
                        await asyncio.sleep(0.1)
        finally:
            if self.peer is None:
                # Unmatched hosts must revoke invitation/quota reservations. Use finally so drain/leave/retry stalls
                # and deadline cancellation still initiate revocation.
                self._cancel_room_once()
            try:
                try:
                    # Send owed peer-leave acks directly after peer_left/simultaneous finalization, since queues stop after local leave,
                    # avoiding unnecessary peer retransmission waits.
                    ack = self.sequencer.poll_ack(self.clock(), force=True)
                    if ack is not None and ack > 0:
                        await self.transport.send(self.outbox.final_ack_frame(ack, now=self.clock()).to_ws())
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await self.transport.send({"type": "stop", "reason": reason})
                except Exception:  # noqa: BLE001
                    pass
            finally:
                # Even cancelled sends must reach deregistration/outbox closure.
                transport().unregister(self.transport)
                try:
                    await self.outbox.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("visit %s: outbox close failed: %s", self.visit_id[:6], type(exc).__name__)

    def _cancel_room_once(self) -> None:
        # Hosts ending before peer verification may still have redeemable invites; cancel rooms asynchronously without charging peers.
        # Finalization and late credentials each invoke cancellation, but send once.
        creds = self.creds
        if self.side != "host" or creds is None or self._room_cancel_sent:
            return
        self._room_cancel_sent = True
        self._room_cancel_task = self.spawn(self.deps.cancel_room(
            self.visit_id, invite_expires_at=creds.invite_expires_at, account=creds.account))
        self._room_cancel_at = asyncio.get_running_loop().time()
        # Cancellation may outlive deregistered runtimes; register separately so stop_all can bound waiting at shutdown.
        process().track_room_cancel(self._room_cancel_task)

    def transport_alive(self) -> bool:
        # Verified peer hello before local joined proves the data channel works; send reliable leave even without joined.
        return (self.joined or self.peer is not None) and transport().is_attached(self.visit_id, self.side)

    async def _settle_journal_open(self, timeout: Optional[float] = None) -> None:
        # Bound header-write waits; unfinished writes get a background chain sealing immediately on late completion,
        # except shutdown, which starts no chain and leaves journals for startup backfill.
        opening = self._journal_opening
        if opening is None or opening.done():
            return
        await asyncio.wait([opening], timeout=timeouts().journal_open() if timeout is None else timeout)
        if not opening.done() and self._shutdown_started:
            # Shutdown starts no unbounded archival chains and actively cancels header tasks.
            self._abandon_journal_open(opening)
            return
        if not opening.done():
            reason = self.finalize_reason or "shutdown"
            ended_at = self.wall()  # Use current finalization time; disk stalls must not inflate visit duration.

            # Register UID now before header persistence; background work mutates spool/memory and must block rename/delete until complete.
            # Unbounded disk waits conservatively block rename/delete for this process if disks stay stuck.
            gen = process().stop_generation()
            chain = process().spawn_background(self.character_uid,
                                           lambda: self._seal_after_header(opening, reason, ended_at, gen))

            def on_chain_done(task: asyncio.Task) -> None:
                # stop_all cancels chains at any step, even name lookup before _seal_after_header;
                # deregistered runtimes have nobody else to cancel headers. Abandon/cancel as in shutdown,
                # preventing wait-for-disk cleanup hanging event-loop destruction.
                if task.cancelled() and not opening.done():
                    self._abandon_journal_open(opening)

            chain.add_done_callback(on_chain_done)

    def _abandon_journal_open(self, opening: asyncio.Future) -> None:
        # After abandon_open, cancelled header tasks finish immediately without waiting for stuck writes, avoiding loop-level hangs.
        # Writer threads append buffered records after file creation. Thread-pool writers are not daemon threads;
        # interpreter exit still awaits stuck disks, as for all thread-pool writes. Startup backfills remaining journals.
        try:
            self.journal.abandon_open(self._backlog_stream_records())
        except Exception as exc:  # noqa: BLE001 - Even conversion failure must abandon/cancel so later shutdown steps execute.
            logger.warning("visit %s: buffered records not kept at shutdown: %s", self.visit_id[:6],
                           type(exc).__name__)
            self.journal.abandon_open()
        self._journal_backlog = []
        opening.cancel()

    async def _seal_after_header(self, opening: asyncio.Future, reason: str, ended_at: float, gen: int) -> None:
        await asyncio.wait([opening])  # Spawn-time done callbacks abandon headers on cancellation.
        # Header creation failed, consuming its exception here; no journal to seal, but spool still finalizes.
        header_ok = not opening.cancelled() and opening.exception() is None
        await self._seal_late_journal(reason, ended_at, header_ok=header_ok, gen=gen)

    def _not_before_start(self, ts: Any) -> float:
        # Prejoin usage/errors may predate speech-based started_at; clamp during backfill so records never precede
        # started_at and ended_at from final records never predates start.
        start = self._journal_started_at
        return float(ts) if start is None else max(float(ts), start)

    def _backlog_stream_records(self) -> list[dict]:
        """The buffered records in the upload stream's own format (written after the header at shutdown)."""
        records: list[dict] = []
        for record in self._journal_backlog:
            kind = record.get("kind")
            if kind == "line":
                records.append({"kind": "line", "lp": int(record["lp"]), "side": record["side"],
                                "from": record["speaker"], "ts": float(record["ts"]), "text": str(record["text"]),
                                "truncated": bool(record["truncated"])})
            elif kind == "usage":
                delta = {k: int(v) for k, v in (record.get("d") or {}).items()
                         if k in USAGE_KEYS and isinstance(v, int) and not isinstance(v, bool) and v > 0}
                if delta:
                    records.append({"kind": "usage", "ts": self._not_before_start(record["ts"]), "d": delta})
            elif kind == "anomaly":
                records.append({"kind": "anomaly", "ts": self._not_before_start(record["ts"])})
        return records

    def _flush_journal_backlog(self) -> None:
        """The upload header landed: record what was buffered meanwhile (lines, usage, anomalies), in order.

        Synchronous: every record is in the in-memory copy before this
        returns (the stream writes follow on the writer thread), so a seal
        right after it -- or interleaved with nothing at all -- has them all.
        Every seal path calls it first; it also runs when the header lands.
        """
        if self._journal_failed():
            # Failed headers still preserve backlog lines in in-memory transcript for /state/debrief, but usage/errors have no journal.
            backlog, self._journal_backlog = self._journal_backlog, []
            for record in backlog:
                if record.get("kind") == "line":
                    line = {k: v for k, v in record.items() if k != "kind"}
                    try:
                        self.journal.remember_line(**line)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("visit %s: buffered line not kept: %s", self.visit_id[:6],
                                       type(exc).__name__)
            return
        while self._journal_backlog and self.journal.is_open:
            record = dict(self._journal_backlog.pop(0))
            kind = record.pop("kind")
            try:
                if kind == "usage":
                    self.journal.note_usage(record["d"], ts=self._not_before_start(record["ts"]))
                elif kind == "anomaly":
                    self.journal.note_anomaly(ts=self._not_before_start(record["ts"]))
                else:
                    self.journal.book_line(**record)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: buffered %s not recorded: %s", self.visit_id[:6], kind, type(exc).__name__)

    async def _seal_late_journal(self, reason: str, ended_at: float, *, header_ok: bool = True,
                                 gen: Optional[int] = None) -> None:
        """The upload header landed after the exit flow gave up waiting: seal, then what follows the seal.

        The spool finalize and the memory commits were held back for it
        (``seal_and_finalize`` returned False); at shutdown only the seal is
        done here and the spool is left to the startup recovery.
        """
        try:
            if header_ok:
                try:
                    self._flush_journal_backlog()
                    # _start_seal provides one archival future per visit, shared by shutdown/teardown as one disk write.
                    sealing = self._start_seal(reason, ended_at=ended_at)
                    await asyncio.wait([sealing])
                    self._take_seal(sealing)
                except Exception as exc:  # noqa: BLE001 - Sealing failure still allows attached spool closure.
                    logger.warning("visit %s: late seal failed: %s", self.visit_id[:6], type(exc).__name__)
                # Queue retry even after sealing failure; remaining .upload.jsonl reseals without waiting for restart.
                try:
                    self.deps.schedule_upload(self.visit_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("visit %s: upload not scheduled: %s", self.visit_id[:6], type(exc).__name__)
            if self._files_deferred and not self._shutdown_started and not process().stopped_since(gen):
                await self._finalize_spool(reason)
                self._spawn_memory_commits()
        finally:
            self._deferred_files_done = True  # Set flags despite intermediate chain failures; late-attached spool finalizes from activation itself.

    async def seal_and_finalize(self, reason: str) -> bool:
        """Seal ``.upload.json`` first, then ``state.json.finalized`` (§3.2.6 item 22 step 3).

        The seal waits at most ``_SEAL_MAX_S`` (the wait for admitted family
        lines to be recorded included): a stalled disk must not keep the
        visit registered and its route locked. Past that the rest (spool
        finalize, memory commits, upload) follows the seal in the background,
        in the same order, and this returns False.
        """
        loop = asyncio.get_running_loop()
        seal_deadline = loop.time() + timeouts().seal()

        def remaining() -> float:
            return max(0.0, seal_deadline - loop.time())

        # Accepted family lines may still persist after peer departure/disconnection, with closure not awaiting reservations; received peer batches may still process.
        # Await transcript recording, sharing one deadline with header writes/sealing.
        await self.settle_family_records(remaining())
        self._rx_closed = True  # Archival boundary: accept no new peer messages after this point.
        await self._settle_delivering(remaining())
        self._start_journal_for_backlog()
        await self._settle_journal_open(min(timeouts().journal_open(), remaining()))
        if self._header_pending():
            # Pending headers make seal() immediately return None. Delegate sealing, spool finalization, and memory commit
            # to the post-header background chain, still sealing before finalized.
            self._files_deferred = True
            return False
        self._flush_journal_backlog()  # Headers persisted while waiting: backfill accumulated records before sealing.
        sealing = self._start_seal(reason)
        await asyncio.wait([sealing], timeout=max(0.0, seal_deadline - loop.time()))
        if not sealing.done():
            logger.warning("visit %s: upload seal still writing; finishing it in the background", self.visit_id[:6])
            # Register UID, blocking rename/delete until this background spool/memory work finishes.
            gen = process().stop_generation()
            # Actual sealing writes already register through _start_seal, surviving outer-chain cancellation.
            process().spawn_background(self.character_uid, lambda: self._finalize_after_seal(sealing, reason, gen))
            return False
        self._take_seal(sealing)
        finalizing = asyncio.ensure_future(self._finalize_spool(reason))
        await asyncio.wait([finalizing], timeout=timeouts().seal())
        if not finalizing.done():
            # Stuck spool persistence still allows deregistration/reservation release; memory commits start asynchronously afterward, registered by UID too.
            logger.warning("visit %s: spool still finalizing; finishing it in the background", self.visit_id[:6])
            gen = process().stop_generation()
            # asyncio.wait shields from outer-chain cancellation; register the task itself for bounded shutdown cancellation/wait.
            self._keep_background(finalizing)
            process().spawn_background(self.character_uid, lambda: self._commit_after_spool(finalizing, gen))
            return False
        return True

    async def _commit_after_spool(self, finalizing: asyncio.Future, gen: int) -> None:
        await asyncio.wait([finalizing])
        if not process().stopped_since(gen):
            self._spawn_memory_commits()

    def _start_seal(self, reason: str, *, ended_at: Optional[float] = None) -> asyncio.Future:
        """The seal of this visit, started once: a later caller (shutdown, teardown) sees the same write."""
        sealing = self._sealing
        if sealing is None:
            sealing = self._sealing = asyncio.ensure_future(self.journal.seal(
                reason, ended_at=self.wall() if ended_at is None else ended_at))
            sealing.add_done_callback(lambda t: t.cancelled() or t.exception())  # _take_seal retrieves results.
            # journal.seal_write starts actual writes in seal()'s first step; outer shielding prevents cancellation propagation.
            # Await that first step before module registration, covering ordinary finalization, deferred sealing, and shutdown.
            asyncio.get_running_loop().call_soon(self._keep_seal_write)
        return sealing

    def _keep_seal_write(self) -> None:
        write = self.journal.seal_write
        if write is not None and not write.done():
            # Await without cancelling: it may queue behind single-thread disk work, and cancellation would remove archival entirely, never writing .upload.json.
            process().track_write(write)

    async def wait_upload_sealed(self, timeout: float) -> bool:
        """Wait (bounded) until this visit's upload file is sealed; False on timeout.

        Also True once the exit flow ended with nothing left to seal (no
        upload journal was ever opened, or the seal step failed). A seal the
        exit flow handed to a background task (header still writing, a slow
        disk) is waited for even after the exit flow itself finished.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while True:
            sealing = self._sealing
            header_pending = self._header_pending()
            if sealing is not None and sealing.done() and not header_pending:
                return True
            task = self._exit_task
            exited = (task is not None and task.done()) or self._terminated
            if exited and not self.seal_pending():
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_HANDOFF_POLL_S)

    def seal_pending(self) -> bool:
        """The upload seal is still being written (a background chain may outlive the exit flow)."""
        sealing = self._sealing
        return ((sealing is not None and not sealing.done()) or self._header_pending()
                or (self._files_deferred and not self._deferred_files_done))

    def _seal_settled(self) -> bool:
        return not self._header_pending() and (self._sealing is None or self._sealing.done())

    def _header_pending(self) -> bool:
        opening = self._journal_opening
        return opening is not None and not opening.done()

    def _take_seal(self, sealing: asyncio.Future) -> None:
        if sealing.cancelled() or sealing.exception() is not None:
            # Sealing failed: retain journals for next startup backfill.
            logger.warning("visit %s: upload not sealed: %s", self.visit_id[:6],
                           "cancelled" if sealing.cancelled() else type(sealing.exception()).__name__)
            return
        self.sealed_doc = sealing.result()

    async def _settle_state_write(self) -> None:
        writing = self._state_writing
        if writing is not None and not writing.done():
            await asyncio.wait([writing])  # Callers impose independent finalization/shutdown deadlines.

    async def _finalize_spool_at_shutdown(self, spool: Any) -> None:
        try:
            await self._settle_state_write()
            await spool.close()
            changes: dict[str, Any] = {"finalized": "shutdown"}
            if self._memory_off_unsaved:
                changes["memory_enabled"] = False
            if self.memory_enabled and self.spool_lines > 0:
                changes.update(debrief_choice="ask_later", debrief_chip_pending=True)
            await spool.update_state(**changes)
        except Exception as exc:  # noqa: BLE001
            logger.warning("visit %s: spool not finalized at shutdown: %s", self.visit_id[:6], type(exc).__name__)

    async def _finalize_late_spool(self, reason: str) -> None:
        # Recheck stop_all inside background tasks; shutdown can start while they resolve names after spawning.
        if process().stopped_since(self._files_gen):
            return
        await self._finalize_spool(reason)

    async def _finalize_spool(self, reason: str) -> None:
        if self.spool is not None and not self._spool_finalized:
            self._spool_finalized = True
            try:
                await self._settle_state_write()
                await self.spool.close()
                changes: dict[str, Any] = {"finalized": reason}
                if self._memory_off_unsaved:
                    changes["memory_enabled"] = False  # Include earlier failed memory-disable writes during activation now.
                await self.spool.update_state(**changes)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: spool not finalized: %s", self.visit_id[:6], type(exc).__name__)

    async def _finalize_after_seal(self, sealing: asyncio.Future, reason: str, gen: Optional[int] = None) -> None:
        """The seal outlived the exit flow: finish what follows it, in order, once it lands.

        If the process started shutting down meanwhile (``stop_all``), the
        spool and the memory commits are left to the startup recovery: they
        would be cut off half-way when the event loop goes.
        """
        await asyncio.wait([sealing])
        self._take_seal(sealing)
        if process().stopped_since(gen):
            return
        await self._finalize_spool(reason)
        self._spawn_memory_commits()
        if self.journal.sealed:
            try:
                self.deps.schedule_upload(self.visit_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: upload not scheduled: %s", self.visit_id[:6], type(exc).__name__)

    def _spawn_memory_commits(self) -> None:
        spool = self.spool
        if spool is None or not self.memory_enabled:
            if spool is not None:
                # Memory disabled: skip digest, mark last summary handled; commit_last_summary gates itself.
                family = self.family_names
                process().spawn_background(self.character_uid,
                                       lambda: self.deps.commit_summary(spool, family_names=family))
            return
        family = self.family_names
        chars = tuple(n for n in self.char_names if n != self.lanlan_name)

        async def commit() -> None:
            memory = process().memory()

            try:
                await self.deps.commit_region(spool, resolve_char_name=memory.resolve_char_name,
                                              family_names=family, local_char_names=chars)
            except Exception as exc:  # noqa: BLE001 - Resume through startup backfill.
                logger.warning("visit %s: digest failed: %r", self.visit_id[:6], exc)
            await memory.track_summary(self.visit_id, self.deps.commit_summary(spool, family_names=family))

        process().spawn_background(self.character_uid, commit)

    async def _hand_back_callbacks(self) -> None:
        handoff = self.handoff
        try:
            if handoff is not None and self.hold_token is not None:
                stamps = getattr(self, "_handoff_stamps", {})
                cap = (self.finalize_at or self.clock()) + VISIT_INBOX_HANDOFF_ABS_MAX_S
                while not handoff.due(self.clock()) and self.clock() < cap:
                    handoff.interrupted_since(self.host.last_user_input(), stamps)
                    await asyncio.sleep(_HANDOFF_POLL_S)
        finally:
            # Shutdown cancellation still releases held callbacks/deregisters speech IDs, never retaining them forever.
            self._finish_handback(handoff)

    def _finish_handback(self, handoff: Optional[inbox_handoff.InboxHandoff]) -> None:
        if handoff is not None:
            handoff.close()
        if self.hold_token is not None:
            try:
                self.host.release_callback_hold(self.hold_token)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: callback hold release failed: %s", self.visit_id[:6], type(exc).__name__)
            self.hold_token = None
        parked = self.inbox.close() or []
        if parked:
            self.host.resubmit_callbacks(parked)

    async def _teardown(self) -> None:
        """Close the session, drop the slot and unregister (always runs)."""
        await self._settle_activation()
        if self.takeover_token is not None:
            try:
                self.host.release_takeover(self.takeover_token)
            except Exception:  # noqa: BLE001
                pass
            self.takeover_token = None
        # Settle interrupted admission-time turn cleanup only after exit ritual/debrief finishes using this manager;
        # this may advance generations/release queued callbacks. Admission/takeover failures release here too.
        self._release_turn_wrap_up()
        # Unclosable clients from cancelled drain/stuck HTTP closure still deregister, never locking characters into ended visits.
        await self.close_session(timeouts().session_close())
        self.speech_router.clear()
        if self._pump_task is not None:
            self._pump_stop = True
            self._pump_task.cancel()
        self._stop_display()
        transport().unregister(self.transport)
        slot = get_visit_route_state(self.lanlan_name)
        if slot is self.slot:
            finalize_visit_route_state(self.lanlan_name)
        if self.takeover_lease is not None:
            self.takeover_lease.release()
            self.takeover_lease = None
        self._set_phase(PHASE_ENDED)
        self._terminated = True
        # Torn-down visits accept no peer messages even if archival failed before setting the flag.
        self._rx_closed = True
        self.ended_at_mono = self.clock()
        process().remember_recent(self)
        cleanup = self.outbox.close_task
        if cleanup is not None and not cleanup.done():
            # Outbox cleanup writing/removing text-bearing .outbox.jsonl may outlive close deadlines/deregistration;
            # register at module level because stop_all can no longer find the runtime.
            process().track_cleanup(cleanup)
        # Activation ignores cancellation beyond limits, along with runtime accept/ready tasks still awaiting it:
        # Once unregistered, stop_all cannot see this runtime; register it at module level for bounded shutdown cleanup (leave the spool for startup recovery).
        lingering = [t for t in list(self._tasks) + [self._activation, self._closing_task, self._pump_task, self._creds_task]
                     if t is not None and not t.done() and t is not self._room_cancel_task]
        for task in lingering:
            self._keep_background(task)
        process().unregister(self)
        # Sealing has not reached disk yet (background cleanup schedules upload afterward); an upload now would only miss .upload.json and waste a backoff cycle.
        if self._seal_settled() and (
                self.journal.sealed or transcript_upload.upload_pending_sync(self.config_dir, self.visit_id)):
            try:
                self.deps.schedule_upload(self.visit_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: upload not scheduled: %s", self.visit_id[:6], type(exc).__name__)

    # ── Shutdown ──

    async def shutdown(self) -> None:
        """``stop_all``: no ``leave`` (the pages are already gone), files first, takeover released.

        Every wait is capped by its own step limit and by what is left of
        ``VISIT_SHUTDOWN_BUDGET_S``; whatever has not finished by then is left
        to the startup recovery.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget_end = started + timeouts().shutdown()

        def left(cap: float) -> float:
            return max(0.0, min(cap, budget_end - loop.time()))

        # Mark the terminal state first: pending credentials / activation see finalizing on waking and neither take over nor create a session.
        self._terminated = True
        self._shutdown_started = True
        if self._exit_task is not None and not self._exit_task.done():
            self._exit_task.cancel()
        self.finalize_reason = self.finalize_reason or "shutdown"
        self._set_phase(PHASE_ENDED)
        if not self._handback_started:
            # Cleanup was cancelled; its finally sees this flag and does not launch another handback.
            # The process is exiting: return the withheld callback immediately without waiting for a ceremonial line.
            self._handback_started = True
            if self.handoff is not None:
                self.handoff.close()
            if self.hold_token is not None:
                try:
                    self.host.release_callback_hold(self.hold_token)
                except Exception:  # noqa: BLE001
                    pass
                self.hold_token = None
            parked = self.inbox.close() or []
            if parked:
                self.host.resubmit_callbacks(parked)
        # Stop the channel-close task launched by cleanup too: shutdown sends no leave and must not keep draining after sealing.
        inflight = [t for t in (self._exit_task, self._creds_task, self._activation, self._closing_task)
                    if t is not None and not t.done()]
        for task in inflight:
            task.cancel()
        if self.peer is None:
            # No matching host room: release the invite code and quota rather than waiting for expiry (cancel the room without sending leave);
            # start this first, in parallel with every subsequent step.
            self._cancel_room_once()
        if inflight:
            await asyncio.wait(inflight, timeout=left(timeouts().shutdown_step()))
        # Finalize the line being spoken locally first: its text{final} and usage must enter the upload stream before sealing.
        try:
            await asyncio.wait_for(self.close_current_line("visit_end"), left(timeouts().shutdown_step()))
        except Exception as exc:  # noqa: BLE001 - Seal even if cleanup cannot finish.
            logger.warning("visit %s: line not closed at shutdown: %r", self.visit_id[:6], exc)
        line = self._line
        if line is not None and line.payload is not None and (line.booking is None or not line.booking.done()):
            # This line is finalized (text{final} is queued and displayed), but the LLM has not stopped and _finish_line has not run:
            # record it in the transcript before sealing, or shutdown cancellation would lose it. Accounting is a shared, shielded task:
            # cancelling this bounded wait at its deadline does not interrupt the write.
            try:
                await asyncio.wait_for(self.book_line(line), left(timeouts().shutdown_step()))
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: closed line not booked at shutdown: %r", self.visit_id[:6], exc)
        # An accepted relative utterance is still being persisted: wait for its transcript entry (with a deadline) before defining the seal boundary.
        await self.settle_family_records(left(timeouts().shutdown_step()))
        # Close the receive channel before sealing so later reliable sentences from the iframe cannot be accepted and acked after the seal.
        transport().unregister(self.transport)
        self._rx_closed = True  # Use the same instant as unregistration: accept earlier arrivals, but reject later ones (queued on_recv calls).
        # These peer messages were already accepted (the peer will not retransmit) and are still processing: wait for transcript recording (bounded) so later cancellation cannot cut it off.
        await self._settle_delivering(left(timeouts().shutdown_step()))
        sealed = False
        if self.cat_scene_requested:
            # Cat visits never open a transcript or spool.  Mark this branch
            # complete without even invoking the legacy seal abstraction;
            # an unopened journal being a no-op is an implementation detail,
            # not a contract the action-only mode should depend on.
            self._files_done = True
            self._files_gen = process().stop_generation()
        else:
            self._start_journal_for_backlog()
            await self._settle_journal_open(left(timeouts().shutdown_step()))
            self._flush_journal_backlog()
            if self._header_pending():
                # The upload header is still being written: do not call seal() (it seals nothing and returns None, which would then be cached as this visit's seal);
                # shutdown starts no background seal chain; leave the stream and spool for recovery on the next startup.
                logger.warning("visit %s: upload header still writing at shutdown", self.visit_id[:6])
            else:
                sealing = self._start_seal("shutdown")  # The exit flow is already sealing: await that same operation instead of sealing twice.
                await asyncio.wait([sealing], timeout=left(timeouts().shutdown_step()))
                sealed = sealing.done()
                if sealed:
                    self._take_seal(sealing)
                else:
                    # The outer task only waits under shield; cancelling it cannot stop the write. Register it at module level; the real disk write is registered as wait-only, never cancel.
                    self._keep_background(sealing)
                    # Disk is stuck: the thread still completes its write; the spool is not marked finalized (seal precedes finalized), so startup can recover it.
                    logger.warning("visit %s: upload seal still writing at shutdown", self.visit_id[:6])
        if self.spool is not None and sealed and not self._spool_finalized:
            self._spool_finalized = True
            # Bound the wait by the shutdown budget: stop waiting for stuck disk writes (the thread still persists them; startup recovers anything missing).
            closing = asyncio.ensure_future(self._finalize_spool_at_shutdown(self.spool))
            closing.add_done_callback(lambda t: t.cancelled() or t.exception())
            await asyncio.wait([closing], timeout=left(timeouts().shutdown_step()))
            if not closing.done():
                # Register at module level: stop_all cancels and waits with a deadline at the end, avoiding tasks left pending at loop destruction or writing
                # state.json after shutdown returns. Writes already running in threads still complete; startup recovers anything missing.
                logger.warning("visit %s: spool still finalizing at shutdown", self.visit_id[:6])
                self._keep_background(closing)
        if self.takeover_token is not None:
            try:
                self.host.release_takeover(self.takeover_token)
            except Exception:  # noqa: BLE001
                pass
            self.takeover_token = None
        # Cleanup owed by the interrupted cycle remains held during shutdown. Releasing it would settle renewal / replacement whenever the session becomes idle during shutdown;
        # the process is about to exit, so retaining the counter has no effect.
        cancel = self._room_cancel_task
        if cancel is not None and not cancel.done():
            # Room cancellation is an external request (invite code and quota): allow at least _SHUTDOWN_ROOM_CANCEL_S from when it is spawned,
            # even if earlier steps consume the total budget (it runs in parallel with them and normally stays within budget).
            floor = self._room_cancel_at + timeouts().shutdown_room_cancel() - loop.time()
            await asyncio.wait([cancel], timeout=max(left(timeouts().shutdown_room_cancel()), floor, 0.0))
        for task in list(self._tasks):
            task.cancel()
        if self._pump_task is not None:
            self._pump_stop = True
            self._pump_task.cancel()
        # Tasks still alive after cancellation (stuck in cancellation-ignoring dependencies): after unregistration stop_all cannot see this runtime, so register them at module level for cleanup.
        for task in list(self._tasks) + [self._pump_task] + inflight:
            if task is not None and not task.done():
                self._keep_background(task)
        self._stop_display()
        # Perform the two normal channel-close / teardown actions on the shutdown path too (each bounded by the shutdown budget):
        # .outbox.jsonl contains message bodies and must not outlive the visit; the isolated-session client must close its own tasks and HTTP connections.
        outbox_closing = asyncio.ensure_future(self.outbox.close())
        outbox_closing.add_done_callback(lambda t: t.cancelled() or t.exception())
        # Close the outbox and isolated session concurrently using the remaining budget.
        await asyncio.gather(asyncio.wait([outbox_closing], timeout=left(timeouts().shutdown_step())),
                             self.close_session(left(timeouts().shutdown_step())))
        cleanup = self.outbox.close_task
        if cleanup is not None and not cleanup.done():
            logger.warning("visit %s: outbox still closing at shutdown", self.visit_id[:6])
            # Use the same registration as teardown: stop_all first waits with a deadline for file removal, cancelling only at the deadline.
            process().track_cleanup(cleanup)
        transport().unregister(self.transport)
        slot = get_visit_route_state(self.lanlan_name)
        if slot is self.slot:
            finalize_visit_route_state(self.lanlan_name)
        if self.takeover_lease is not None:
            self.takeover_lease.release()
            self.takeover_lease = None
        process().unregister(self)
