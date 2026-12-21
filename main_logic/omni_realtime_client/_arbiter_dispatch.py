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
"""Queue consumer loop, dispatch barriers, compensating deletes, and turn execution.

Internal mixin composed by ``main_logic.omni_realtime_client._response_arbiter``.
Patchable symbols on ``_response_arbiter`` (including ``asyncio``, ``logger``,
``uuid``, ``_DISPATCH_WAIT_REPORT_SECONDS``, and ``_ITEM_DELETE_CONFIRM_TIMEOUT``)
are resolved lazily via function-local
``from . import _response_arbiter as _arbiter_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._arbiter_types import (
    ResponseAdmissionRejected,
    ResponseDispatchResult,
    _EventExpiredBeforeWrite,
    _ItemDeleteWaiter,
    _QueuedResponse,
    _retrieve_exception,
)

if TYPE_CHECKING:
    import asyncio


class _ArbiterDispatchMixin:
    async def _next_queued(
        self,
    ) -> tuple[_QueuedResponse, tuple[_QueuedResponse, ...]]:
        """Select fairly, deferring bypass accounting until dispatch is allowed."""
        from . import _response_arbiter as _arbiter_facade

        candidates = [await self._queue.get()]
        while True:
            try:
                candidates.append(self._queue.get_nowait())
            except _arbiter_facade.asyncio.QueueEmpty:
                break

        eligible = [candidate for candidate in candidates if self._can_dispatch(candidate)]
        selectable = eligible or candidates
        starved = [candidate for candidate in selectable if candidate.bypass_count >= 3]
        if starved:
            selected = min(starved, key=lambda item: item.sequence)
        else:
            selected = min(selectable, key=lambda item: (item.priority, item.sequence))
        bypassed = tuple(
            candidate for candidate in candidates if candidate is not selected
        )
        for candidate in bypassed:
            self._queue.put_nowait(candidate)
            self._queue.task_done()
        return selected, bypassed

    def _ensure_worker(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        if self._worker is None or self._worker.done():
            self._worker = _arbiter_facade.asyncio.create_task(
                self._run(), name="realtime-response-arbiter"
            )

    async def _run(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        while self._connection_available:
            await self._dispatch_wakeup.wait()
            if not self._connection_available:
                return
            queued, bypassed = await self._next_queued()
            if not self._can_dispatch(queued):
                self._queue.put_nowait(queued)
                self._queue.task_done()
                # Selection examined every queued ticket without yielding. A
                # later enqueue/resume/preparation completion wakes us again.
                self._dispatch_wakeup.clear()
                continue
            for candidate in bypassed:
                if self._can_dispatch(candidate):
                    candidate.bypass_count += 1
            try:
                await self._process(queued)
            finally:
                self._queue.task_done()
            if queued.ticket.sent.done():
                # Resolving ``ticket.sent`` schedules callers that may need to
                # restore a newer external-turn pause. ``sleep(0)`` always
                # suspends the current task, unlike ``wait_for`` on an already
                # completed future on Python 3.12+, so the waiter runs before
                # this worker can select another queued response.
                await _arbiter_facade.asyncio.sleep(0)

    async def _wait_for_dispatch_or_interrupt(
        self,
        queued: _QueuedResponse,
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        loop = _arbiter_facade.asyncio.get_running_loop()
        started = loop.time()
        try:
            while (
                not self._can_dispatch(queued)
                and not queued.interrupt_event.is_set()
            ):
                self._dispatch_wakeup.clear()
                dispatch_waiter = _arbiter_facade.asyncio.create_task(self._dispatch_wakeup.wait())
                interrupt_waiter = _arbiter_facade.asyncio.create_task(queued.interrupt_event.wait())
                waiters = (dispatch_waiter, interrupt_waiter)
                try:
                    # Unbounded on purpose: preparation/cancellation owns this
                    # barrier's lifetime, so there is no timeout allowance to
                    # measure. What bounds it is the pause itself
                    # (_arm_pause_expiry), not a deadline here.
                    await _arbiter_facade.asyncio.wait(waiters, return_when=_arbiter_facade.asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in waiters:
                        if not waiter.done():
                            waiter.cancel()
                    await _arbiter_facade.asyncio.gather(*waiters, return_exceptions=True)
        finally:
            # Nothing has been sent yet at this point, so a request stuck here
            # is invisible to every other record in the system: no provider
            # event, no bounded wait to report, no escalation. This line is the
            # only evidence the lane was held.
            waited = loop.time() - started
            if waited >= _arbiter_facade._DISPATCH_WAIT_REPORT_SECONDS:
                _arbiter_facade.logger.warning(
                    "realtime %s waited %.1fs for the dispatch lane "
                    "(paused=%s owner=%s preparations=%d admitted=%s)",
                    queued.source,
                    waited,
                    not self._dispatch_allowed.is_set(),
                    self._pause_owner,
                    self._turn_preparations,
                    queued.dispatch_while_paused,
                )

    async def _wait_for_idle_or_interrupt(self, queued: _QueuedResponse) -> None:
        from . import _response_arbiter as _arbiter_facade
        if self._idle.is_set() or queued.interrupt_event.is_set():
            return
        idle_waiter = _arbiter_facade.asyncio.create_task(self._idle.wait())
        interrupt_waiter = _arbiter_facade.asyncio.create_task(queued.interrupt_event.wait())
        waiters = (idle_waiter, interrupt_waiter)
        try:
            with self._report_wait_margin(
                "lane availability", queued.response_done_timeout
            ):
                done, _ = await _arbiter_facade.asyncio.wait(
                    waiters,
                    timeout=queued.response_done_timeout,
                    return_when=_arbiter_facade.asyncio.FIRST_COMPLETED,
                )
            if not done:
                if self._trace:
                    self._trace_decision(
                        "timeout",
                        {
                            "kind": "lane_idle_wait",
                            "source": queued.source,
                            "timeout_s": queued.response_done_timeout,
                            **self._trace_owner_fields(self._response_owner),
                        },
                    )
                await self._escalate(
                    "realtime response idle wait timed out", observed=queued
                )
                raise _arbiter_facade.asyncio.TimeoutError("realtime response idle wait timed out")
        finally:
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
            await _arbiter_facade.asyncio.gather(*waiters, return_exceptions=True)

    def _block_resubmit(self, queued: _QueuedResponse, exc: Exception) -> None:
        """Latch a hard stop so a later delete confirmation cannot degrade."""

        queued.resubmit_blocked = True
        self._fail_item_delete_waiters(exc, owner=queued)

    def _fail_item_delete_waiters(
        self,
        exc: Exception,
        *,
        owner: _QueuedResponse | None = None,
    ) -> None:
        waiters = [
            waiter
            for waiter in list(self._item_delete_by_event.values())
            if owner is None or waiter.owner is owner
        ]
        for waiter in waiters:
            self._discard_item_delete_waiter(waiter)
            if not waiter.future.done():
                waiter.future.set_exception(type(exc)(*exc.args))

    def _register_item_delete_waiter(
        self,
        queued: _QueuedResponse,
        generation: int,
        item_id: str,
        event_id: str,
        future: asyncio.Future[None],
    ) -> _ItemDeleteWaiter:
        waiter = _ItemDeleteWaiter(
            generation=generation,
            item_id=item_id,
            event_id=event_id,
            future=future,
            owner=queued,
        )
        self._item_delete_by_event[event_id] = waiter
        self._item_delete_by_item[item_id] = waiter
        return waiter

    def _discard_item_delete_waiter(self, waiter: _ItemDeleteWaiter) -> None:
        if self._item_delete_by_event.get(waiter.event_id) is waiter:
            del self._item_delete_by_event[waiter.event_id]
        if self._item_delete_by_item.get(waiter.item_id) is waiter:
            del self._item_delete_by_item[waiter.item_id]

    def _reject_pending_item_delete(
        self,
        event_id: str | None,
        item_id: str | None,
        message: str,
    ) -> bool:
        """Fail a delete waiter from a provider error, without parsing text.

        ``event_id`` wins when it is the delete's client id. ``item_id`` is
        used only when the provider put that field on the error object.
        """

        waiter: _ItemDeleteWaiter | None = None
        if event_id:
            candidate = self._item_delete_by_event.get(str(event_id))
            if (
                candidate is not None
                and candidate.generation == self._connection_generation
            ):
                waiter = candidate
        if waiter is None and isinstance(item_id, str) and item_id:
            candidate = self._item_delete_by_item.get(item_id)
            if (
                candidate is not None
                and candidate.generation == self._connection_generation
            ):
                waiter = candidate
        if waiter is None:
            return False
        if not waiter.future.done():
            waiter.future.set_exception(RuntimeError(message))
        return True

    def _snapshot_committed_item_ids(
        self, queued: _QueuedResponse
    ) -> list[str] | None:
        if queued.committed_item_id_unknown:
            return None
        item_ids = list(queued.committed_item_ids)
        if (
            queued.expected_item_id
            and queued.expected_item_id not in item_ids
            and queued.item_committed
            and not item_ids
        ):
            item_ids.append(queued.expected_item_id)
        if queued.item_committed and not item_ids:
            return None
        return item_ids

    def _raise_if_delete_connection_lost(self, generation: int) -> None:
        if generation != self._connection_generation or not self._connection_available:
            raise ConnectionError("realtime connection is unavailable")

    def _raise_if_compensation_blocked(
        self,
        queued: _QueuedResponse,
        generation: int,
    ) -> None:
        self._raise_if_delete_connection_lost(generation)
        if queued.resubmit_blocked:
            raise RuntimeError("response dispatch interrupted")

    async def _send_item_delete(
        self,
        queued: _QueuedResponse,
        item_id: str,
        event_id: str,
        deadline: float,
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        remaining = deadline - _arbiter_facade.asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RuntimeError("conversation item delete confirmation timed out")
        try:
            # Deliberately NOT wrapped in `_report_wait_margin`: one deadline
            # covers every delete send and the confirmation wait, so a
            # per-call margin would describe a slice of that budget.
            await _arbiter_facade.asyncio.wait_for(
                self._worker_send(
                    queued,
                    {
                        "type": "conversation.item.delete",
                        "item_id": item_id,
                        "event_id": event_id,
                    },
                ),
                remaining,
            )
        except _arbiter_facade.asyncio.TimeoutError:
            # Cancelling a transport write does not establish that the socket
            # is usable. Fail closed even with the fail-open escape hatch;
            # later tickets must not reuse this stalled connection.
            await self._escalate(
                "conversation item delete write timed out",
                observed=queued,
                transport_write_failed=True,
            )
            raise RuntimeError(
                "conversation item delete confirmation timed out"
            ) from None
        except ConnectionError:
            raise
        except Exception as exc:
            raise RuntimeError("conversation item delete failed") from exc

    async def _wait_for_item_delete_confirmations(
        self,
        futures: list[asyncio.Future[None]],
        deadline: float,
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        pending = [future for future in futures if not future.done()]
        if not pending:
            return
        remaining = deadline - _arbiter_facade.asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RuntimeError("conversation item delete confirmation timed out")
        # Deliberately NOT wrapped in `_report_wait_margin`: same shared
        # deadline as the delete sends above, not a fresh per-item bound.
        _done, still_pending = await _arbiter_facade.asyncio.wait(pending, timeout=remaining)
        if still_pending:
            raise RuntimeError("conversation item delete confirmation timed out")

    def _raise_if_item_delete_rejected(
        self,
        futures: list[asyncio.Future[None]],
    ) -> None:
        for future in futures:
            if not future.done() or future.cancelled():
                raise RuntimeError(
                    "conversation item delete confirmation timed out"
                )
            exc = future.exception()
            if exc is None:
                continue
            if isinstance(exc, ConnectionError):
                raise exc
            raise RuntimeError("conversation item delete was rejected") from exc

    def _confirmed_rollback_may_degrade(self, queued: _QueuedResponse) -> bool:
        if (
            queued.resubmit_blocked
            or queued.item_driven
            or queued.response_send_started
            or not self._connection_available
        ):
            return False
        started = queued.ticket.started
        if (
            started.done()
            and not started.cancelled()
            and started.exception() is None
        ):
            return False
        # This helper is reached only after admission already rejected the
        # commit. A successor may release its pause during the delete wait;
        # that cannot make a fully rolled-back transcript unsafe to resubmit.
        return True

    async def _compensate_rejected_commit(self, queued: _QueuedResponse) -> None:
        """Delete every committed item, then fail this turn.

        The three post-commit rejection sites share this so a confirmed
        rollback is the only new case that degrades.
        """

        await self._delete_committed_item(queued)
        if self._confirmed_rollback_may_degrade(queued):
            raise ResponseAdmissionRejected(
                "response dispatch admission rejected"
            )
        raise RuntimeError("response dispatch interrupted")

    async def _delete_committed_item(self, queued: _QueuedResponse) -> None:
        """Remove every pre-response item invalidated after transport commit.

        Returns only once each delete is confirmed. An empty id set on a
        committed ticket is a failure, not success. One deadline covers every
        send and every confirmation wait.
        """
        from . import _response_arbiter as _arbiter_facade

        if not self._connection_available:
            raise ConnectionError("realtime connection is unavailable")
        item_ids = self._snapshot_committed_item_ids(queued)
        if item_ids is None:
            raise RuntimeError(
                "committed conversation item ids could not be determined"
            )
        if not item_ids:
            return
        loop = _arbiter_facade.asyncio.get_running_loop()
        deadline = loop.time() + _arbiter_facade._ITEM_DELETE_CONFIRM_TIMEOUT
        generation = self._connection_generation
        futures: list[asyncio.Future[None]] = []
        waiters: list[_ItemDeleteWaiter] = []
        try:
            for item_id in item_ids:
                self._raise_if_delete_connection_lost(generation)
                event_id = f"event_arbiter_{_arbiter_facade.uuid.uuid4().hex}"
                future: asyncio.Future[None] = loop.create_future()
                future.add_done_callback(_retrieve_exception)
                waiters.append(
                    self._register_item_delete_waiter(
                        queued,
                        generation,
                        item_id,
                        event_id,
                        future,
                    )
                )
                futures.append(future)
                await self._send_item_delete(queued, item_id, event_id, deadline)
            self._raise_if_compensation_blocked(queued, generation)
            await self._wait_for_item_delete_confirmations(futures, deadline)
            self._raise_if_compensation_blocked(queued, generation)
            self._raise_if_item_delete_rejected(futures)
        finally:
            for waiter in waiters:
                self._discard_item_delete_waiter(waiter)
                if not waiter.future.done():
                    waiter.future.cancel()

    async def _process(self, queued: _QueuedResponse) -> None:
        from . import _response_arbiter as _arbiter_facade
        self._current = queued
        # The disqualifier arms HERE, not after the waits below. From this
        # instant a server-VAD boundary interrupts this request, so an
        # automatic response announced from here on could be what a later
        # adoption is looking at — including one announced after the 5s
        # missing-created backstop gives up while this request is still
        # parked waiting for the lane.
        queued.adoption.arm_on_selection(self._vad_epoch)
        loop = _arbiter_facade.asyncio.get_running_loop()
        item_acked = not queued.ack_expected
        queued.item_acked = item_acked
        requeued = False
        item_driven = bool(
            self._protocol_capabilities.responds_to_conversation_items
            and queued.events_before_response
            and all(
                event.get("type") == "conversation.item.create"
                and isinstance(event.get("item"), dict)
                and (
                    event["item"].get("type") == "function_call_output"
                    or (
                        event["item"].get("type") == "message"
                        and event["item"].get("role") == "user"
                    )
                )
                for event in queued.events_before_response
            )
        )
        queued.item_driven = item_driven

        try:
            await self._wait_for_dispatch_or_interrupt(queued)
            if queued.interrupted:
                raise RuntimeError("response dispatch interrupted")
            if not self._connection_available:
                raise ConnectionError("realtime connection is unavailable")
            if self._yield_to_higher_priority(queued):
                requeued = True
                return
            await self._wait_for_idle_or_interrupt(queued)
            if queued.interrupted:
                raise RuntimeError("response dispatch interrupted")
            if not self._connection_available:
                raise ConnectionError("realtime connection is unavailable")
            if (
                queued.admission_check is not None
                and not queued.admission_check()
            ):
                raise ResponseAdmissionRejected(
                    "response dispatch admission rejected"
                )
            self._idle.clear()
            if self._trace:
                self._trace_decision(
                    "dispatch",
                    {
                        "phase": "lane_acquired",
                        "source": queued.source,
                        "ack_expected": queued.ack_expected,
                        "queue_depth": self._queue.qsize(),
                    },
                )
            if queued.ack_expected and not item_driven:
                queued.item_ack = loop.create_future()
            # The causation claims arm HERE, immediately before the first
            # pre-response event goes out: nothing earlier can have been caused
            # by this request. The disqualifier armed at selection, deliberately
            # wider.
            queued.adoption.arm_on_send(
                self._adoptable_serial, self._item_created_serial
            )
            for event in queued.events_before_response:
                if item_driven:
                    # Do not turn a rejected first item into a new trigger by
                    # sending its siblings. Nor may a finished first response
                    # count as success for a batch not yet fully submitted.
                    # An early terminal detached ownership; sending more now
                    # would start unowned work. Report partial dispatch instead.
                    if queued.ticket.started.done() and not queued.ticket.started.cancelled():
                        item_error = queued.ticket.started.exception()
                        if item_error is not None:
                            raise item_error
                    if queued.terminal is not None and queued.terminal.done():
                        raise RuntimeError("item-driven batch terminated before all items were submitted")
                admission_rejected = bool(
                    queued.admission_check is not None
                    and not queued.admission_check()
                )
                if queued.interrupted or admission_rejected:
                    if queued.item_committed and admission_rejected:
                        await self._compensate_rejected_commit(queued)
                    raise RuntimeError("response dispatch interrupted")
                if queued.pre_commit is not None:
                    # At the last moment before commit, let callers downgrade this event in place using their own criteria.
                    # This occurs after admission rechecking and before _worker_send: between
                    # enqueue and here, the arbiter waits for active responses, send semaphores, and other conditions,
                    # leaving a window that caller checks before enqueue cannot cover.
                    queued.pre_commit(event)
                queued.item_committed = True
                if item_driven and queued.terminal is None:
                    # This route starts generation on item submission and does
                    # not acknowledge the item. Own the lifecycle before the
                    # write so even a synchronous response cannot be orphaned.
                    # Install once for the whole batch: replacing the future
                    # on a sibling item loses an early terminal, and reverting
                    # batches to response.create duplicates generation.
                    queued.terminal = loop.create_future()
                    self._response_owner = queued
                    queued.response_send_started = True
                # Since main(#2837), _worker_send routes by ticket (queued.event_sender),
                # taking an additional queued parameter; round commit accounting remains around the call site.
                if item_driven:
                    queued.submitted_item_event_ids.append(str(event["event_id"]))
                try:
                    await self._worker_send(queued, event)
                except _EventExpiredBeforeWrite as exc:
                    if not item_driven:
                        raise
                    # Registration precedes send for synchronous provider
                    # events. Only a definite pre-write refusal can undo it.
                    queued.submitted_item_event_ids.pop()
                    queued.event_ids = frozenset(queued.submitted_item_event_ids)
                    if not queued.submitted_item_event_ids:
                        queued.item_committed = queued.response_send_started = False
                    elif (
                        self._response_owner is queued and not queued.terminal.done()
                        and not queued.server_vad_won_during_response_send
                    ):
                        # The first item already owns a response. Release the
                        # producer without letting the next ticket steal it.
                        queued.interrupted = True
                        queued.interrupt_event.set()
                        if not queued.ticket.sent.done():
                            queued.ticket.sent.set_exception(exc)
                        await self._cancel_interrupted_response(queued)
                    raise
                item = event.get("item")
                item_id = item.get("id") if isinstance(item, dict) else None
                if (
                    isinstance(item_id, str)
                    and item_id
                    and item_id not in queued.committed_item_ids
                ):
                    queued.committed_item_ids.append(item_id)
                elif event.get("type") == "conversation.item.create" and not (
                    isinstance(item_id, str) and item_id
                ):
                    queued.committed_item_id_unknown = True
            if self._trace and queued.events_before_response:
                self._trace_decision(
                    "dispatch",
                    {
                        "phase": "item_sent",
                        "source": queued.source,
                        "event_types": [
                            sent.get("type") for sent in queued.events_before_response
                        ],
                        "item_ids": list(queued.committed_item_ids),
                        "expected_item_id": queued.expected_item_id,
                    },
                )

            admission_rejected = bool(
                queued.admission_check is not None
                and not queued.admission_check()
            )
            if queued.item_committed and admission_rejected:
                await self._compensate_rejected_commit(queued)

            if queued.item_ack is not None:
                if queued.item_committed and queued.interrupted:
                    item_acked = False
                    queued.item_acked = False
                    if self._trace:
                        self._trace_decision(
                            "dispatch",
                            {
                                "phase": "item_ack",
                                "source": queued.source,
                                "result": "skipped_interrupted",
                                "expected_item_id": queued.expected_item_id,
                            },
                        )
                else:
                    ack_wait_started = loop.time() if self._trace else 0.0
                    try:
                        # The one bound that was not instrumented, which made
                        # "no wait spent half its allowance" a claim nothing could
                        # back for it. It is also the bound I once mis-reported as
                        # over budget from outside the arbiter, so leaving it
                        # unmeasured from inside was the worst possible gap.
                        with self._report_wait_margin(
                            "conversation item ack", queued.item_ack_timeout
                        ):
                            await _arbiter_facade.asyncio.wait_for(
                                _arbiter_facade.asyncio.shield(queued.item_ack),
                                queued.item_ack_timeout,
                            )
                        item_acked = True
                        queued.item_acked = True
                        if self._trace:
                            self._trace_decision(
                                "dispatch",
                                {
                                    "phase": "item_ack",
                                    "source": queued.source,
                                    "result": "matched",
                                    "waited_ms": round(
                                        (loop.time() - ack_wait_started) * 1000
                                    ),
                                    "expected_item_id": queued.expected_item_id,
                                },
                            )
                    except _arbiter_facade.asyncio.TimeoutError:
                        item_acked = False
                        queued.item_acked = False
                        queued.item_ack.cancel()
                        if self._trace:
                            self._trace_decision(
                                "dispatch",
                                {
                                    "phase": "item_ack",
                                    "source": queued.source,
                                    "result": "timeout",
                                    "waited_ms": round(
                                        (loop.time() - ack_wait_started) * 1000
                                    ),
                                    "expected_item_id": queued.expected_item_id,
                                },
                            )

            admission_rejected = bool(
                queued.admission_check is not None
                and not queued.admission_check()
            )
            if queued.item_committed and admission_rejected:
                await self._compensate_rejected_commit(queued)
            if queued.interrupted:
                raise RuntimeError("response dispatch interrupted")
            if not self._connection_available:
                raise ConnectionError("realtime connection is unavailable")
            if (
                queued.admission_check is not None
                and not queued.item_committed
                and not queued.admission_check()
            ):
                raise ResponseAdmissionRejected(
                    "response dispatch admission rejected"
                )
            if queued.ticket.started.done():
                if queued.ticket.started.cancelled():
                    raise RuntimeError(
                        "response dispatch rejected before response.create"
                    )
                pre_response_error = queued.ticket.started.exception()
                if pre_response_error is not None:
                    raise pre_response_error
            if self._response_owner is not None and self._response_owner is not queued:
                raise RuntimeError("response owner is already assigned")
            if not item_driven:
                queued.terminal = loop.create_future()
                self._response_owner = queued
                queued.response_send_started = True
            try:
                if not item_driven:
                    await self._worker_send(queued, queued.response_event)
                _arbiter_facade.logger.info(
                    "[voice-chain] stage=response_create_sent source=%s item_driven=%s item_acked=%s",
                    queued.source,
                    item_driven,
                    item_acked,
                )
            except Exception:
                self._detach_response_owner(queued)
                if not queued.terminal.done():
                    queued.terminal.cancel()
                raise
            if self._trace:
                self._trace_decision(
                    "dispatch",
                    {
                        "phase": "item_response_sent" if item_driven else "response_create_sent",
                        "source": queued.source,
                        "create_event_id": queued.response_event.get("event_id"),
                        "item_acked": item_acked,
                        "started_during_send": queued.ticket.started.done(),
                        "owner_response_id": queued.response_id,
                    },
                )
            if queued.server_vad_won_during_response_send:
                # The possibly-live explicit create is now indistinguishable
                # from a server response. Detach its ticket without cancelling
                # the user's pending VAD response; pending/remembered server
                # lifecycle state keeps the lane closed until all live work
                # reaches a terminal event.
                provider_error = (
                    queued.ticket.started.exception()
                    if queued.ticket.started.done()
                    and not queued.ticket.started.cancelled()
                    else None
                )
                self._detach_response_owner(queued)
                if not queued.terminal.done():
                    queued.terminal.cancel()
                if provider_error is not None:
                    raise provider_error
                raise RuntimeError(
                    "response dispatch interrupted by pending server VAD response"
                )
            if queued.interrupted:
                await self._cancel_interrupted_response(queued)
                raise RuntimeError("response dispatch interrupted")
            if not queued.ticket.sent.done():
                queued.ticket.sent.set_result(None)

            try:
                # How long the provider takes to announce a response it has
                # accepted. On a congested shared route this is the bound most
                # likely to be wrong, and a queued create is invisible to every
                # other log line.
                with self._report_wait_margin(
                    "response announcement", queued.response_started_timeout
                ):
                    await _arbiter_facade.asyncio.wait_for(
                        _arbiter_facade.asyncio.shield(queued.ticket.started),
                        queued.response_started_timeout,
                    )
            except _arbiter_facade.asyncio.TimeoutError as started_timeout:
                # Before giving up: the create may have produced nothing
                # because this provider had already started answering the
                # conversation item. Expiring here is what makes that
                # distinguishable — an announcement that belonged to someone
                # else would have left this request's own create to be
                # rejected or announced, and either resolves ``started``
                # instead of timing out.
                adopted_id = self._adoptable_id_for(queued)
                if self._trace:
                    self._trace_decision(
                        "timeout",
                        {
                            "kind": "response_started",
                            "source": queued.source,
                            "owner_response_id": queued.response_id,
                            "adopted_response_id": adopted_id,
                            "timeout_s": queued.response_started_timeout,
                        },
                    )
                if adopted_id is not None:
                    self._adopt_announcement(queued, adopted_id)
                else:
                    await self._cancel_after_timeout(queued, started_timeout)
            try:
                with self._report_wait_margin(
                    "response completion", queued.response_done_timeout
                ):
                    await _arbiter_facade.asyncio.wait_for(
                        _arbiter_facade.asyncio.shield(queued.terminal), queued.response_done_timeout
                    )
            except _arbiter_facade.asyncio.TimeoutError as done_timeout:
                if self._trace:
                    self._trace_decision(
                        "timeout",
                        {
                            "kind": "response_done",
                            "source": queued.source,
                            "owner_response_id": queued.response_id,
                            "timeout_s": queued.response_done_timeout,
                            "server_response_ids": len(self._server_response_ids),
                        },
                    )
                await self._cancel_after_timeout(queued, done_timeout)

            if queued.interrupted:
                raise RuntimeError("response dispatch interrupted")
            if queued.terminal_error is not None:
                raise queued.terminal_error

            if self._trace:
                self._trace_decision(
                    "dispatch",
                    {
                        "phase": "completed",
                        "source": queued.source,
                        "owner_response_id": queued.response_id,
                        "item_acked": item_acked,
                    },
                )
            result = ResponseDispatchResult(
                item_acknowledged=item_acked,
                context_persistence_uncertain=not item_acked,
            )
            if not queued.ticket.done.done():
                queued.ticket.done.set_result(result)
        except Exception as exc:
            self._fail_ticket(queued.ticket, exc)
            if self._trace:
                self._trace_decision(
                    "dispatch",
                    {
                        "phase": "failed",
                        "source": queued.source,
                        "owner_response_id": queued.response_id,
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:200],
                    },
                )
        finally:
            if self._current is queued:
                self._current = None
            if self._response_owner is queued:
                started_failed = (
                    queued.ticket.started.done()
                    and not queued.ticket.started.cancelled()
                    and queued.ticket.started.exception() is not None
                )
                if not self._server_response_active or (
                    started_failed and self._server_response_ids
                ):
                    # A response.create rejected before response.created owns
                    # no live response. Detach it even when a server-VAD
                    # response started during the preceding item-ack wait.
                    # The separately remembered server response id continues
                    # holding the lane until its own terminal event. For an
                    # id-less server response, retain the owner as the only
                    # safe terminal correlation instead of reopening early.
                    self._detach_response_owner(queued)
                    if queued.terminal is not None and not queued.terminal.done():
                        queued.terminal.cancel()
                    self._release_lane_if_clear()
            if (
                not requeued
                and queued.completed is not None
                and not queued.completed.done()
            ):
                queued.completed.set_result(None)
            if not requeued:
                self._queued_by_ticket.pop(id(queued.ticket), None)
            if not self._server_response_active:
                self._idle.set()

    async def _cancel_interrupted_response(self, queued: _QueuedResponse) -> None:
        """Keep the lane until termination or the existing cancel timeout."""
        from . import _response_arbiter as _arbiter_facade

        # _worker_send clears its in-flight flag even when a write fails.
        # Preserve that failure for escalation instead of treating it as a timeout.
        cancel_write_failed = False
        try:
            try:
                await self._worker_send(
                    queued,
                    {"type": "response.cancel"},
                )
            except Exception:
                cancel_write_failed = True
                raise
            with self._report_wait_margin(
                "interrupted cancel", queued.cancel_timeout
            ):
                await _arbiter_facade.asyncio.wait_for(
                    _arbiter_facade.asyncio.shield(queued.terminal), queued.cancel_timeout
                )
        except Exception:
            if not queued.terminal.done():
                queued.terminal.cancel()
            if self._trace:
                self._trace_decision(
                    "timeout",
                    {
                        "kind": "interrupted_cancel",
                        "source": queued.source,
                        "owner_response_id": queued.response_id,
                        "cancel_write_failed": cancel_write_failed,
                    },
                )
            await self._escalate(
                "interrupted response could not reach a terminal state",
                observed=queued,
                transport_write_failed=cancel_write_failed,
            )

    def _yield_to_higher_priority(self, queued: _QueuedResponse) -> bool:
        """Put a pre-created request back if a user turn arrived while paused."""
        from . import _response_arbiter as _arbiter_facade

        try:
            candidate = self._queue.get_nowait()
        except _arbiter_facade.asyncio.QueueEmpty:
            return False
        self._queue.task_done()
        self._queue.put_nowait(candidate)
        if not self._can_dispatch(candidate) or candidate.priority >= queued.priority:
            return False
        self._queue.put_nowait(queued)
        return True

    async def _cancel_after_timeout(
        self, queued: _QueuedResponse, original_timeout: asyncio.TimeoutError
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        cancel_write_failed = False
        try:
            try:
                await self._worker_send(queued, {"type": "response.cancel"})
            except Exception:
                # ``_worker_send``'s finally has already lowered the in-flight
                # flag, so without remembering this the escalation below would
                # read a usable transport moments after this one refused a write.
                cancel_write_failed = True
                raise
            assert queued.terminal is not None
            with self._report_wait_margin("cancel grace", queued.cancel_timeout):
                await _arbiter_facade.asyncio.wait_for(
                    _arbiter_facade.asyncio.shield(queued.terminal), queued.cancel_timeout
                )
        except Exception:
            if queued.terminal is not None and not queued.terminal.done():
                queued.terminal.cancel()
            if self._trace:
                self._trace_decision(
                    "timeout",
                    {
                        "kind": "cancel_grace",
                        "source": queued.source,
                        "owner_response_id": queued.response_id,
                        "cancel_write_failed": cancel_write_failed,
                    },
                )
            await self._escalate(
                "response lifecycle could not reach a terminal state",
                observed=queued,
                transport_write_failed=cancel_write_failed,
            )
        raise original_timeout
