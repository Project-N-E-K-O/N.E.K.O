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
"""Connection loss, reset/retirement, escalation, wait-margin reporting, and teardown.

Internal mixin composed by ``main_logic.omni_realtime_client._response_arbiter``.
Patchable symbols on ``_response_arbiter`` (including ``asyncio``, ``logger``,
``_STUCK_RELEASE_NOTIFY_TIMEOUT``, and ``_WAIT_MARGIN_REPORT_FRACTION``)
are resolved lazily via function-local
``from . import _response_arbiter as _arbiter_facade`` imports.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, Iterator

from ._arbiter_types import ResponseTicket, _QueuedResponse

if TYPE_CHECKING:
    import asyncio


class _ArbiterRecoveryMixin:
    def notify_connection_lost(self, reason: str = "realtime connection lost") -> None:
        self._mark_connection_lost(reason, fail_current_tickets=True)

    def _cancel_pending_cancel_sends(self) -> None:
        """Stop best-effort cancel sends aimed at a now-dead connection.

        A cancel-send task can be suspended inside ``send_event`` (e.g. on
        the transport send semaphore) across a close/reconnect; left alone it
        would resume and send ``response.cancel`` into the new session.
        """

        tasks = list(self._cancel_send_tasks)
        self._cancel_send_tasks.clear()
        for task in tasks:
            task.cancel()

    def _mark_connection_lost(
        self,
        reason: str,
        *,
        fail_current_tickets: bool,
    ) -> None:
        if self._trace:
            self._trace_decision(
                "connection",
                {
                    "outcome": "lost",
                    "reason": str(reason)[:200],
                    "queue_depth": self._queue.qsize(),
                    **self._trace_owner_fields(self._response_owner),
                },
            )
        self._connection_available = False
        self._connection_generation += 1
        # Preparations belong to the connection that admitted them. Once that
        # connection is lost, their owners may still run a finally block, but
        # that late cleanup must not touch a successor's dispatch barrier.
        self._turn_preparation_tokens.clear()
        self._turn_preparations = 0
        self._cancel_pending_cancel_sends()
        # Wake a worker parked behind the dispatch barrier so it can observe
        # the failed connection and complete its selected ticket.
        self._dispatch_allowed.set()
        self._dispatch_wakeup.set()
        self._server_response_active = False
        self._server_vad_response_pending = False
        self._handoff_item_pending = False
        self._server_response_ids.clear()
        self._idless_server_response_at = None
        self._retired_created_deadline = None
        self._cancel_server_vad_pending_timer()
        self._cancel_stale_release_timer()
        exc = ConnectionError(reason)
        self._fail_item_delete_waiters(exc)
        owner = self._response_owner
        current = self._current
        seen: set[int] = set()
        for target in (owner, current):
            if target is None or id(target) in seen:
                continue
            seen.add(id(target))
            target.resubmit_blocked = True
            target.interrupted = True
            target.interrupt_event.set()
            self._wake_current_with_error(target, exc)
            if fail_current_tickets:
                self._fail_ticket(target.ticket, exc)
        if owner is not None:
            self._detach_response_owner(owner)
        else:
            self._response_owner = None
        self._settle_unowned_cancels()
        self._idle.set()
        self._fail_queued(exc)

    def reset_connection_state(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        if self._trace:
            self._trace_decision(
                "connection",
                {
                    "outcome": "reset",
                    "queue_depth": self._queue.qsize(),
                    **self._trace_owner_fields(self._response_owner),
                },
            )
        # Defensive: a cancel send spawned against a previous connection must
        # never fire into the replacement one.
        self._cancel_pending_cancel_sends()
        # A reset is a new connection even when the previous transport did not
        # report a loss first. Retire every old preparation token before
        # reopening dispatch; its finally block will be ignored by identity.
        self._connection_generation += 1
        self._turn_preparation_tokens.clear()
        self._turn_preparations = 0
        self._fail_item_delete_waiters(
            ConnectionError("realtime connection replaced")
        )
        retired_worker = self._retire_connection_owners(
            "realtime connection replaced"
        )
        self._connection_available = True
        self._dispatch_allowed.set()
        self._dispatch_wakeup.set()
        self._server_response_ids.clear()
        self._idless_server_response_at = None
        self._retired_created_deadline = None
        # Response ids are scoped to a connection: a provider that restarts
        # its numbering would otherwise have the new session's first terminal
        # recognised as one this arbiter has "already seen" and withheld from
        # its owner.
        self._seen_response_ids.clear()
        # Item ids are scoped to a connection's conversation as well.
        self._acknowledged_item_ids.clear()
        self._adoptable_announcement = None
        self._adoptable_terminal_status = None
        self._server_vad_response_pending = False
        self._handoff_item_pending = False
        self._unmatched_voice_origins = 0
        self._cancel_server_vad_pending_timer()
        self._cancel_stale_release_timer()
        self._server_response_active = False
        self._settle_unowned_cancels()
        self._idle.set()
        if retired_worker is None:
            self._ensure_worker()
        else:
            self._worker = _arbiter_facade.asyncio.create_task(
                self._restart_after_retired_worker(retired_worker),
                name="realtime-response-arbiter",
            )

    def _retire_connection_owners(self, reason: str) -> asyncio.Task[None] | None:
        """Fail only the active predecessor work before reopening a connection."""

        owner = self._response_owner
        current = self._current
        if owner is None and current is None:
            return None
        exc = ConnectionError(reason)
        seen: set[int] = set()
        for target in (owner, current):
            if target is None or id(target) in seen:
                continue
            seen.add(id(target))
            target.resubmit_blocked = True
            target.interrupted = True
            target.interrupt_event.set()
            self._wake_current_with_error(target, exc)
            if target.terminal is not None and not target.terminal.done():
                target.terminal.set_exception(exc)
            self._fail_ticket(target.ticket, exc)
        if owner is not None:
            self._detach_response_owner(owner)
        if self._current is current:
            self._current = None

        worker, self._worker = self._worker, None
        if worker is None or worker.done():
            return None
        worker.cancel()
        return worker

    async def _restart_after_retired_worker(
        self,
        retired_worker: asyncio.Task[None],
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        await _arbiter_facade.asyncio.gather(retired_worker, return_exceptions=True)
        if self._connection_available:
            await self._run()

    @staticmethod
    def _fail_ticket(ticket: ResponseTicket, exc: Exception) -> None:
        for future in (ticket.sent, ticket.started, ticket.done):
            if not future.done():
                future.set_exception(exc)

    def _wake_current_with_error(
        self, current: _QueuedResponse, exc: Exception
    ) -> None:
        if current.item_ack is not None and not current.item_ack.done():
            current.item_ack.set_exception(exc)
            return
        if not current.ticket.started.done():
            current.ticket.started.set_exception(exc)
            return
        if current.terminal is not None and not current.terminal.done():
            current.terminal.set_exception(exc)

    def _fail_queued(self, exc: Exception) -> None:
        from . import _response_arbiter as _arbiter_facade
        while True:
            try:
                queued = self._queue.get_nowait()
            except _arbiter_facade.asyncio.QueueEmpty:
                return
            self._fail_ticket(queued.ticket, exc)
            self._queued_by_ticket.pop(id(queued.ticket), None)
            if queued.completed is not None and not queued.completed.done():
                queued.completed.set_result(None)
            self._queue.task_done()

    async def _escalate(
        self,
        reason: str,
        *,
        observed: _QueuedResponse | None = None,
        transport_write_failed: bool = False,
    ) -> None:
        """Give up on a lifecycle that cannot reach a terminal state.

        ``observed`` is the request whose failure the caller actually watched.
        Escalation is scoped to it, and happens at most once:

        - **Not current any more** — every caller here waited on one specific
          request, and by the time its timeout fires the arbiter may already
          have moved on: the stuck lifecycle completed, the worker selected
          the next queued item, and ``_current``/``_response_owner`` now name
          a perfectly healthy turn. Acting on "whatever is current" would tear
          down that healthy turn instead.
        - **Already escalated** — several callers can be waiting on the same
          stuck request and their timeouts fire independently. Only the first
          escalation is meaningful; repeating it would repeat every effect it
          has, which for anything beyond a transport teardown means doing it
          twice to the same turn.

        Callers with nothing to name (an unowned server response) pass
        nothing and keep the unscoped behaviour.
        """
        from . import _response_arbiter as _arbiter_facade

        if observed is not None:
            if observed.escalated:
                _arbiter_facade.logger.debug(
                    "skipping duplicate escalation for %s (%s)",
                    observed.source,
                    reason,
                )
                if self._trace:
                    self._trace_escalation(reason, observed, "skipped_duplicate")
                return
            if (
                observed is not self._current
                and observed is not self._response_owner
            ):
                _arbiter_facade.logger.debug(
                    "skipping stale escalation for %s (%s): that lifecycle is "
                    "no longer current",
                    observed.source,
                    reason,
                )
                if self._trace:
                    self._trace_escalation(reason, observed, "skipped_stale")
                return
            if (
                # A reply can end while its cancellation write is still
                # blocked. Later tickets would reuse the stalled transport.
                not transport_write_failed
                and observed.terminal is not None
                and observed.terminal.done()
                and not observed.terminal.cancelled()
                # Completed WITH A RESULT. notify_error finishes this same
                # future with set_exception when the provider reports a
                # correlated error — during the cancel grace period, that is
                # the ordinary way a stuck lifecycle ends — and an error is
                # not an arrival. Treating it as one skipped the recovery
                # entirely: no teardown, no release, and the lane left owned
                # until some later timeout noticed.
                and observed.terminal.exception() is None
            ):
                # Its terminal actually arrived while this caller's timeout was
                # firing. ``notify_response_terminal`` clears
                # ``_response_owner`` synchronously but the worker has not run
                # its ``finally`` yet, so ``_current`` still names a request
                # that is, in fact, done. Escalating here would end a completed
                # turn a second time — duplicate host finalization under
                # fail-open, and a teardown over a terminal that just landed
                # under the default.
                #
                # ``cancelled()`` is excluded on purpose: the escalation paths
                # themselves cancel this future immediately before calling in,
                # so treating that as an arrival would suppress every real
                # escalation.
                _arbiter_facade.logger.debug(
                    "skipping escalation for %s (%s): its terminal arrived",
                    observed.source,
                    reason,
                )
                if self._trace:
                    self._trace_escalation(
                        reason, observed, "skipped_terminal_arrived"
                    )
                return
            observed.escalated = True

        blocker = self._cannot_keep_the_connection(
            transport_write_failed=transport_write_failed
        )
        if self._fail_open and blocker is None:
            if self._trace:
                self._trace_escalation(reason, observed, "fail_open_release")
            await self._release_stuck_lifecycle(reason, observed=observed)
            return
        if self._fail_open:
            _arbiter_facade.logger.warning(
                "response arbiter cannot keep the connection (%s); "
                "failing closed despite the escape hatch",
                blocker,
            )
        if self._trace:
            self._trace_escalation(reason, observed, "fail_closed", blocker)
        await self._tear_down_transport(reason)

    def _cannot_keep_the_connection(
        self, *, transport_write_failed: bool
    ) -> str | None:
        """Answer the single question fail-open rests on, and name the blocker.

        Keeping the connection is only defensible when it is still usable AND
        the arbiter can still tell whose events are whose. Anything that
        falsifies either half belongs here, so the policy has one place to
        read rather than a list of conditions to keep in sync.

        Returns the blocker's description, or ``None`` when the connection can
        be kept.
        """

        if self._worker_send_in_flight:
            # Nothing this class does to its own state unwinds an await parked
            # in the transport, and ``_run`` is the only consumer — keeping the
            # connection would leave it wedged while reporting recovery. The
            # transport's close is what wakes that write.
            return "the queue consumer is suspended inside a transport write"
        if transport_write_failed:
            # The caller's own write raised moments ago; on the fatal branch
            # the transport has already dropped its socket.
            return "a transport write just failed"
        owner = self._response_owner
        # NOTE: ``response_send_started`` is currently implied by ``owner is
        # not None`` — ``_process`` assigns the owner on the statement before
        # it sets the flag, with no await between them, and that is the only
        # assignment that makes an owner. The conjunct is kept explicit anyway:
        # it names the criterion this blocker actually rests on, so reordering
        # those two statements later cannot silently change what is being
        # tested. It also means this cell cannot discriminate the two candidate
        # criteria on its own — the discriminating case is an owner whose
        # create IS on the wire with no announcement back, covered by
        # ``test_a_create_on_the_wire_without_an_announcement_stands_the_hatch_down``.
        if owner is not None and owner.response_send_started and (
            owner.response_id is None
        ):
            # The create reached the wire, so the provider may still announce
            # this response later. Without an id there is nothing to tell that
            # announcement apart from the next turn's, and it would be credited
            # to whichever ticket dispatches next.
            #
            # The criterion is deliberately "did the create go out", not "did
            # response.created come back": a request whose create is on the
            # wire is exactly the one that can still surprise us.
            return "the abandoned response has no id to attribute later events by"
        if self._server_announcement_pending:
            # A known ID can only account for one of the two racing replies.
            if self._server_vad_response_pending:
                return "an announced server-VAD response has no id yet"
            return "a pending tool response has no id yet"
        if self._idless_server_response_live() or (
            self._server_response_active
            and self._response_owner is None
            and not self._server_response_ids
        ):
            # A response is live, nobody owns it, and it supplied no id — an
            # id-less proxy's orphan. Nothing identifies it, so neither its
            # deltas nor its terminal can be told from the next turn's, and a
            # late id-less terminal would complete whoever owns the lane by
            # then.
            return "an unowned response is live with no id at all"
        return None

    @contextlib.contextmanager
    def _report_wait_margin(self, label: str, timeout: float) -> Iterator[None]:
        """Report how close a bounded lifecycle wait came to its bound.

        Wraps the wait rather than replacing it: the control flow, the
        exception raised and the escalation that follows are all unchanged,
        so this cannot alter what the arbiter does — it only records what it
        saw. A wait that times out reports at 100% and pairs with the
        escalation line that follows it; a wait that succeeds late is the more
        interesting record, because nothing else in the system would ever
        mention it.
        """
        from . import _response_arbiter as _arbiter_facade

        loop = _arbiter_facade.asyncio.get_running_loop()
        started = loop.time()
        try:
            yield
        finally:
            elapsed = loop.time() - started
            if timeout > 0 and elapsed >= timeout * _arbiter_facade._WAIT_MARGIN_REPORT_FRACTION:
                _arbiter_facade.logger.info(
                    "realtime %s waited %.2fs of its %.1fs bound (%.0f%%)",
                    label,
                    elapsed,
                    timeout,
                    100.0 * elapsed / timeout,
                )

    async def _send_queued_event(
        self,
        queued: _QueuedResponse,
        event: dict[str, Any],
    ) -> None:
        await (queued.event_sender or self._send_event)(event)

    async def _worker_send(
        self,
        queued: _QueuedResponse,
        event: dict[str, Any],
    ) -> None:
        """Send from the queue consumer, flagged for the duration of the write.

        Only the worker's sends qualify: a caller-task send that blocks hurts
        only that caller, while a blocked consumer stops every later request.
        The flag is what lets the policy notice that "the connection is
        usable" has stopped being true.
        """

        self._worker_send_in_flight = True
        try:
            await self._send_queued_event(queued, event)
        finally:
            self._worker_send_in_flight = False

    async def _release_stuck_lifecycle(
        self, reason: str, *, observed: _QueuedResponse | None = None
    ) -> None:
        """Drop the stuck turn and keep the connection.

        Deliberately narrower than ``_mark_connection_lost``, which is for a
        connection that is actually gone. It does NOT clear
        ``_connection_available`` (the transport still works), bump
        ``_connection_generation`` (there is no replacement connection to
        protect in-flight cancels from), set ``_dispatch_allowed`` (an
        external-ASR turn's pause must survive an unrelated stuck response),
        or fail the queue (that work is still viable).

        Order matters. The host is told the turn is over BEFORE the lane
        opens: the notification ends the turn on the host's side, and letting
        the next request dispatch first would have it rotate the speech id and
        finalize shared turn state underneath a response that had already
        started. Awaiting on a caller task alone does not serialize anything —
        the worker is a separate task and only a closed lane holds it.
        """
        from . import _response_arbiter as _arbiter_facade

        exc = RuntimeError(reason)
        owner = self._response_owner
        current = self._current
        # Wake the request the CALLER watched, and only that one. The scoping
        # check in ``_escalate`` has already established it is still the
        # current or the owning lifecycle, so this both unwinds ``_process``
        # now — rather than letting it park until its own timeout escalates a
        # second time — and cannot reach anything else.
        #
        # "Anything else" is not hypothetical: ``cancel_current``'s unowned
        # branch names nothing, because what is stuck there is a
        # server-initiated response that has no ticket at all. A request
        # enqueued while that cancellation waits becomes ``_current`` as the
        # worker parks behind the live server response — undispatched, and
        # nothing to do with the stuck lifecycle. Failing it would drain
        # queued work, which ``cancel_current`` documents that it never does.
        if observed is not None:
            observed.interrupted = True
            observed.interrupt_event.set()
            self._wake_current_with_error(observed, exc)

        # Everything below straddles an await, so the release is scoped to
        # what was captured before it and finishes even if this task is
        # cancelled. The world can move while the host is being notified: the
        # abandoned response's terminal can land, the worker can wake and take
        # a queued request as the new owner. Writing "the owner" unconditionally
        # afterwards would erase that new owner, whose terminal could then
        # never resolve its ticket.
        released_owner = owner
        released_id = owner.response_id if owner is not None else None
        # The release gives up this turn's bookkeeping, but the response it
        # names may still be running and may still deliver its terminal. Keep
        # the id in the seen set so that terminal is recognised as already
        # attributed instead of looking like one this connection never
        # announced — which a successor owner would otherwise claim.
        self._remember_seen_response_id(released_id)
        # Only a released OWNER is a turn the host should end. Two escalation
        # routes reach here without one — cancel_current()'s unowned branch,
        # and an idle-wait timeout on a request that is still queued — and in
        # both the host may nonetheless be tracking a live server-initiated
        # response, because ``response.created`` is what sets its identity and
        # that event does not care who asked. Telling the host to finalize
        # then discards the turn on one side while this release deliberately
        # keeps that response's id on the other, and the response's own later
        # deltas are stale-filtered against an identity the host no longer
        # holds. A queued ``_current`` is not a turn: nothing of it has
        # reached the provider under its own name.
        had_lifecycle = released_owner is not None
        try:
            if self._on_stuck_release is not None and had_lifecycle:
                with self._report_wait_margin(
                    "stuck-release host notification", _arbiter_facade._STUCK_RELEASE_NOTIFY_TIMEOUT
                ):
                    await _arbiter_facade.asyncio.wait_for(
                        self._on_stuck_release(reason, released_id),
                        _arbiter_facade._STUCK_RELEASE_NOTIFY_TIMEOUT,
                    )
        except _arbiter_facade.asyncio.TimeoutError:
            _arbiter_facade.logger.warning(
                "stuck-release host notification exceeded %.1fs; opening "
                "the lane anyway",
                _arbiter_facade._STUCK_RELEASE_NOTIFY_TIMEOUT,
            )
        except Exception as exc_host:
            _arbiter_facade.logger.warning(
                "stuck-release host notification failed: %s", exc_host
            )
        finally:
            # Give up on THIS turn's bookkeeping, and only this turn's. The
            # remembered server response ids belong to separately initiated
            # responses that are still tracking normally: clearing them would
            # discard a live response's identity, and the next queued create
            # would then overlap it. Nothing about the abandoned owner makes
            # those untrustworthy.
            if released_owner is not None:
                self._detach_response_owner(released_owner)
            # Which is why the lane reopens through the ordinary release check
            # rather than by force — it already knows to keep the lane closed
            # while a live server response is being tracked, and to arm the
            # staleness timer that eventually retires one.
            #
            # It does NOT know about owners, though: every other caller either
            # has just cleared the owner or guards on there being none. So does
            # this one, because the owner here may not be the one it captured —
            # a successor can take the lane while the host is being notified,
            # and opening it over that successor is what lets the next
            # response.create overlap a live response. Its own terminal path
            # re-runs this check, exactly as the staleness timer's does.
            if self._response_owner is None:
                self._release_lane_if_clear()
            if current is None and released_owner is None:
                # cancel_current()'s unowned branch escalates over a
                # server-initiated response the arbiter never owned, so there
                # was no lifecycle here to release: the transport survives but
                # nothing was given up, and the lane is still held by whatever
                # server response ids are tracked. Saying "failing open" here
                # reads as though a turn was dropped and the lane reopened,
                # which sent people looking for the wrong thing.
                _arbiter_facade.logger.warning(
                    "response arbiter kept the transport but had no lifecycle "
                    "to release: %s (lane held by server response ids: %s, "
                    "queue_depth=%d); the lane reopens when their terminal "
                    "events arrive, or after %.0fs if none do",
                    reason,
                    ", ".join(self._server_response_ids) or "none",
                    self._queue.qsize(),
                    self._server_response_max_age,
                )
            else:
                _arbiter_facade.logger.warning(
                    "response arbiter failing open, transport kept: %s "
                    "(current=%s owner=%s queue_depth=%d)",
                    reason,
                    current.source if current is not None else None,
                    released_owner.source if released_owner is not None else None,
                    self._queue.qsize(),
                )

    async def _tear_down_transport(self, reason: str) -> None:
        # This is the only chokepoint through which the arbiter tears down the
        # transport, and to the rest of the system the result is
        # indistinguishable from a provider-side disconnect (the receive loop
        # errors first, then host cleanup runs). Log the initiator, the reason
        # and the lane state here so a field disconnect can be attributed —
        # see issue #2561, where the absence of exactly this line forced a
        # build-provenance investigation to rule the arbiter out.
        from . import _response_arbiter as _arbiter_facade
        current = self._current
        owner = self._response_owner
        _arbiter_facade.logger.warning(
            "response arbiter failing closed: %s "
            "(current=%s owner=%s queue_depth=%d server_vad_pending=%s handoff_item_pending=%s)",
            reason,
            current.source if current is not None else None,
            owner.source if owner is not None else None,
            self._queue.qsize(),
            self._server_vad_response_pending,
            self._handoff_item_pending,
        )
        self._mark_connection_lost(reason, fail_current_tickets=False)
        if self._abort_transport is None:
            return
        try:
            await self._abort_transport(reason)
        except Exception as exc:
            _arbiter_facade.logger.debug(
                "response fail-close transport abort also failed: %s",
                type(exc).__name__,
            )
