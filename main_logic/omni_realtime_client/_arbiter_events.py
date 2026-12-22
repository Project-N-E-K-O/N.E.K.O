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
"""Server event ingestion, adoption, VAD/stale timers, and error routing.

Internal mixin composed by ``main_logic.omni_realtime_client._response_arbiter``.
Patchable symbols on ``_response_arbiter`` (including ``asyncio``, ``logger``,
``_SERVER_RESPONSE_ID_LIMIT``, ``_SEEN_RESPONSE_ID_LIMIT``,
``_ACKNOWLEDGED_ITEM_ID_LIMIT``, and ``_SERVER_VAD_RESPONSE_STARTED_TIMEOUT``)
are resolved lazily via function-local
``from . import _response_arbiter as _arbiter_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._arbiter_types import SendEvent, _QueuedResponse
from ._protocol_capabilities import (
    ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES,
    _response_id_text,
)

if TYPE_CHECKING:
    import asyncio


class _ArbiterEventMixin:
    def notify_item_created(self, event: dict[str, Any]) -> None:
        # Counted before anything else, including the "is there a current
        # request" check: this is a property of the CONNECTION, and a request
        # reads it by comparing against its own arming. Writing it into
        # whatever happened to be ``_current`` is what let an acknowledgement
        # belonging to an EARLIER response count as evidence for a request that
        # had not sent a byte yet.
        #
        # Counted rather than flagged, and deliberately never reset — see
        # ``_AdoptionEvidence``. Monotonic means a stale reading can only ever
        # refuse an adoption, never wrongly grant one.
        #
        # Counted once per item only on a route that acknowledges under both
        # ``conversation.item.created`` and ``conversation.item.added``
        # (#3350), where a second count would read as two acknowledgements.
        # A single-name route counts every acknowledgement as before: the
        # free routes assign their own item ids and rely on this serial for
        # adoption, and nothing guarantees those ids never repeat within a
        # connection. The duplicate still runs the ack matching below, which
        # is idempotent.
        if (
            len(self._protocol_capabilities.item_ack_event_types) < 2
            or self._remember_acknowledged_item(event)
        ):
            self._item_created_serial += 1
        current = self._current
        if current is None:
            if self._trace:
                self._trace_item_created(event, current, "no_current")
            return
        if current.item_ack is None or current.item_ack.done():
            if self._trace:
                self._trace_item_created(event, current, "ack_not_pending")
            return
        item = event.get("item")
        if not isinstance(item, dict):
            if self._trace:
                self._trace_item_created(event, current, "no_item")
            return
        if current.expected_item_id is None:
            if self._trace:
                self._trace_item_created(event, current, "no_expected_item_id")
            return
        if item.get("id") != current.expected_item_id:
            if self._trace:
                self._trace_item_created(event, current, "item_id_mismatch")
            return
        if current.expected_item_role and item.get("role") != current.expected_item_role:
            if self._trace:
                self._trace_item_created(event, current, "role_mismatch")
            return
        current.item_ack.set_result(None)
        if self._trace:
            self._trace_item_created(event, current, "matched")

    def _remember_acknowledged_item(self, event: dict[str, Any]) -> bool:
        """Record an acknowledged item; False if its id was already counted.

        An acknowledgement without a usable id cannot be matched against an
        earlier one, so it always counts, exactly as before.
        """
        from . import _response_arbiter as _arbiter_facade

        item = event.get("item") if isinstance(event, dict) else None
        item_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(item_id, str) or not item_id:
            return True
        if item_id in self._acknowledged_item_ids:
            return False
        self._acknowledged_item_ids[item_id] = None
        while len(self._acknowledged_item_ids) > _arbiter_facade._ACKNOWLEDGED_ITEM_ID_LIMIT:
            del self._acknowledged_item_ids[next(iter(self._acknowledged_item_ids))]
        return True

    @staticmethod
    def _event_response_id(event: dict[str, Any] | None) -> str | None:
        response = (event or {}).get("response")
        if not isinstance(response, dict):
            return None
        return _response_id_text(response.get("id"))

    @staticmethod
    def _content_event_response_id(event: dict[str, Any] | None) -> str | None:
        return _response_id_text((event or {}).get("response_id"))

    def _remember_server_response_id(self, response_id: str) -> None:
        from . import _response_arbiter as _arbiter_facade
        self._server_response_ids.pop(response_id, None)
        self._server_response_ids[response_id] = _arbiter_facade.asyncio.get_running_loop().time()
        while len(self._server_response_ids) > _arbiter_facade._SERVER_RESPONSE_ID_LIMIT:
            del self._server_response_ids[next(iter(self._server_response_ids))]
        self._arm_stale_release_timer()

    def _remember_idless_server_response(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        self._idless_server_response_at = _arbiter_facade.asyncio.get_running_loop().time()
        self._arm_stale_release_timer()

    def _idless_server_response_live(self) -> bool:
        from . import _response_arbiter as _arbiter_facade
        announced_at = self._idless_server_response_at
        if announced_at is None:
            return False
        if (_arbiter_facade.asyncio.get_running_loop().time() - announced_at
                >= self._server_response_max_age):
            self._idless_server_response_at = None
            return False
        return True

    def _retired_created_window_live(self) -> bool:
        from . import _response_arbiter as _arbiter_facade
        deadline = self._retired_created_deadline
        if deadline is None:
            return False
        if _arbiter_facade.asyncio.get_running_loop().time() >= deadline:
            self._retired_created_deadline = None
            return False
        return True

    def _remember_seen_response_id(self, response_id: str | None, *, voice_candidate: bool = False) -> None:
        """Record that this id has been attributed to someone, ever.

        Bounded like the live set, and for the same reason; unlike the live
        set, an entry leaving here is only ever the LRU giving up, never a
        judgement that the response ended.
        """
        from . import _response_arbiter as _arbiter_facade

        if response_id is None:
            return
        pending = self._seen_response_ids.pop(response_id, None)
        if pending is None:
            # Only the first announcement can reserve an unmatched origin.
            pending = (
                voice_candidate and self._unmatched_voice_origins > 0
                and sum(self._seen_response_ids.values()) < self._unmatched_voice_origins
            )
        self._seen_response_ids[response_id] = pending
        while len(self._seen_response_ids) > _arbiter_facade._SEEN_RESPONSE_ID_LIMIT:
            del self._seen_response_ids[next(iter(self._seen_response_ids))]

    def _note_unowned_announcement(self, response_id: str | None) -> None:
        """Offer an announcement nobody claimed as adoptable, exactly once.

        The serial advances for every unowned announcement including the
        id-less ones, so a request that cannot name what it saw refuses to
        adopt rather than guessing.
        """

        self._adoptable_serial += 1
        self._adoptable_announcement = response_id
        self._adoptable_terminal_status = None

    def _bump_vad_epoch(self) -> None:
        self._vad_epoch += 1

    def _adoptable_id_for(self, queued: _QueuedResponse) -> str | None:
        """The announcement this request may claim as its own, or None.

        Some providers begin answering when they receive the conversation
        item and never wait for ``response.create``. Their announcement then
        arrives while ``_process`` still holds the item-ack barrier, with no
        owner assigned, and is booked as server-initiated — after which the
        request's own create is never announced and its started timeout tears
        the transport down. Every turn, on every such provider.

        Never consulted before this request's own ``response.create`` has gone
        out and produced nothing. That is the discriminator, and nothing
        cheaper works: an announcement arriving between our item and its ack
        is, on the evidence available at that instant, identical whether it is
        our own echo or an automatic response the user triggered. What
        separates them is what our create then does — a provider already busy
        with someone else's response REJECTS it, and a provider that accepts it
        ANNOUNCES it. Either resolves ``started`` and this is never reached.
        Only the create that was silently redundant leaves us here.

        Both moments that qualify ask the same question, because a provider
        that answers the item directly may finish before our started allowance
        expires: the unclaimed announcement's own terminal, and the started
        timeout itself.

        Claiming it back is still only safe against evidence this request
        collected itself, so all of the following must also hold:

        - **The provider acknowledged an item while this request held the
          lane.** ``conversation.item.created`` is the only positive sign the
          announcement answers something this request sent. Deliberately not
          the item ACK: providers that assign their own item ids never match
          it, and the free routes are exactly those — requiring the ack would
          disqualify every request on the only providers that need this.
        - **Exactly one unowned announcement arrived in the window.** Two is
          ambiguous, and an id-less one cannot be named at all; the serial
          counts both, so either refuses adoption.
        - **The server-VAD correlation state did not move.** An automatic
          response announced across this window is the user's, not ours — and
          the pending marker being armed or its backstop expiring both mean
          exactly that.
        - **The id is still believed live.** An announcement whose terminal
          already arrived is finished business; adopting it would resolve this
          request against a response that has already ended.
        """

        if not queued.response_send_started or queued.response_id is not None:
            return None
        if not queued.ack_expected:
            return None
        if self._item_created_serial == queued.adoption.item_created_serial:
            return None
        if len(queued.events_before_response) != 1:
            # ``conversation.item.created`` proves the provider acknowledged
            # AN item this request sent, not WHICH one. With a single
            # pre-response event those are the same statement; with an
            # auxiliary item ahead of the instruction — a proactive vision
            # turn — they are not, and the announcement may be answering only
            # the auxiliary one. Adopting it would complete the ticket, report
            # the delivery successful and consume its scheduler state for a
            # response that never carried the text.
            return None
        if self._server_announcement_pending or self._vad_epoch != queued.adoption.vad_epoch:
            return None
        if self._adoptable_serial != queued.adoption.serial + 1:
            return None
        adopted = self._adoptable_announcement
        if adopted is None:
            return None
        if (
            adopted not in self._server_response_ids
            and self._adoptable_terminal_status is None
        ):
            # Neither live nor known-finished: its terminal was handled as
            # somebody else's, so it is not this request's to take.
            return None
        return adopted

    def _adopt_announcement(self, queued: _QueuedResponse, response_id: str) -> None:
        """Transfer an unowned announcement to this request.

        A MOVE, not a copy. Leaving the id in ``_server_response_ids`` would
        leave the lane held by a response the owner is simultaneously
        answering for, so the owner's own terminal could not reopen it and
        every adopted turn would wedge dispatch until the staleness bound
        expired — worse than the failure this repairs. Afterwards the state is
        the one ``notify_response_created``'s owner branch would have produced
        had the announcement arrived a moment later.
        """
        from . import _response_arbiter as _arbiter_facade

        self._server_response_ids.pop(response_id, None)
        if not self._server_response_ids:
            self._cancel_stale_release_timer()
        queued.response_id = response_id
        self._remember_seen_response_id(response_id)
        terminal_status = self._adoptable_terminal_status
        self._adoptable_announcement = None
        self._adoptable_terminal_status = None
        if not queued.ticket.started.done():
            queued.ticket.started.set_result(None)
        if terminal_status is not None:
            # It finished while the owner was still waiting to be told it had
            # started. Adopting only the announcement would leave the owner
            # waiting out its full response_done allowance for a terminal that
            # already came and went.
            if terminal_status not in {"completed", "success", "succeeded"}:
                queued.terminal_error = RuntimeError(
                    f"response.done status={terminal_status}"
                )
            if queued.terminal is not None and not queued.terminal.done():
                queued.terminal.set_result(None)
        _arbiter_facade.logger.info(
            "adopted unowned response.created %s for %s (%s): this provider "
            "answers the conversation item without waiting for response.create",
            response_id,
            queued.source,
            "already terminated" if terminal_status is not None else "still live",
        )
        if self._trace:
            self._trace_decision(
                "adopt",
                {
                    "source": queued.source,
                    "response.id": response_id,
                    "terminal_status": terminal_status,
                },
            )

    def _cancel_stale_release_timer(self) -> None:
        handle, self._stale_release_handle = self._stale_release_handle, None
        if handle is not None:
            handle.cancel()

    def _cancel_server_vad_pending_timer(self) -> None:
        handle, self._server_vad_pending_handle = (
            self._server_vad_pending_handle,
            None,
        )
        if handle is not None:
            handle.cancel()

    def _arm_server_vad_pending_timer(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        self._cancel_server_vad_pending_timer()
        self._server_vad_pending_handle = _arbiter_facade.asyncio.get_running_loop().call_later(
            _arbiter_facade._SERVER_VAD_RESPONSE_STARTED_TIMEOUT,
            self._server_vad_pending_expired,
        )

    def _retire_unannounced_cancel_targets(self) -> None:
        """End only unresolved cancellation claims, never the dispatch gates."""
        for targets in self._unowned_cancels.values():
            targets.vad_pending = targets.handoff_pending = False
        self._settle_unowned_cancels()

    def _server_vad_pending_expired(self) -> None:
        from . import _response_arbiter as _arbiter_facade
        self._server_vad_pending_handle = None
        if not self._server_announcement_pending:
            return
        self._server_vad_response_pending = self._handoff_item_pending = False
        self._retire_unannounced_cancel_targets()
        # The backstop is a guess, not evidence the automatic response was
        # abandoned: past this point a genuine VAD response.created can still
        # arrive and will land in the unowned bucket. Advancing the epoch is
        # what stops a request that started before this moment from adopting
        # it.
        self._bump_vad_epoch()
        _arbiter_facade.logger.warning(
            "released pending server-VAD response with no response.created "
            "after %.1fs",
            _arbiter_facade._SERVER_VAD_RESPONSE_STARTED_TIMEOUT,
        )
        if self._response_owner is None:
            self._release_lane_if_clear()

    def _arm_stale_release_timer(self) -> None:
        """(Re)start the timer that re-checks the lane at the next staleness deadline."""
        from . import _response_arbiter as _arbiter_facade

        loop = _arbiter_facade.asyncio.get_running_loop()
        deadlines = [
            created_at + self._server_response_max_age
            for created_at in self._server_response_ids.values()
        ]
        if self._idless_server_response_at is not None:
            deadlines.append(
                self._idless_server_response_at + self._server_response_max_age
            )
        if self._retired_created_deadline is not None:
            deadlines.append(self._retired_created_deadline)
        self._cancel_stale_release_timer()
        if not deadlines:
            return
        deadline = min(deadlines)
        self._stale_release_handle = loop.call_later(
            max(deadline - loop.time(), 0.0), self._stale_release_expired
        )

    def _stale_release_expired(self) -> None:
        self._stale_release_handle = None
        if self._response_owner is not None:
            # The lane is held by an owner anyway; its own terminal path
            # re-runs the release check (and re-arms the timer if needed).
            return
        self._release_lane_if_clear()

    def _release_lane_if_clear(self) -> None:
        """Open the lane unless a live server-initiated response still holds it.

        Ids older than ``_server_response_max_age`` are dropped first: a server
        response whose terminal event was lost must not wedge the lane on a
        healthy connection, so past that bound its id stops holding the lane.
        """
        from . import _response_arbiter as _arbiter_facade

        if self._server_announcement_pending:
            self._settle_unowned_cancels()
            # A new local request could steal either outstanding announcement.
            self._server_response_active = True
            self._idle.clear()
            return
        now = _arbiter_facade.asyncio.get_running_loop().time()
        stale = [
            response_id
            for response_id, created_at in self._server_response_ids.items()
            if now - created_at >= self._server_response_max_age
        ]
        for response_id in stale:
            del self._server_response_ids[response_id]
        if stale:
            # A response outliving the owned-response allowance without a
            # terminal event is a protocol anomaly: either its terminal was
            # lost, or a live response ran far longer than anything this
            # arbiter is configured to wait for.
            _arbiter_facade.logger.warning(
                "released %d server response id(s) with no terminal event "
                "after %.0fs: %s",
                len(stale),
                self._server_response_max_age,
                ", ".join(stale),
            )
        # Evaluate both bounded ID-less states before the blocker expression.
        # Short-circuiting on an id-bearing response would otherwise leave an
        # expired deadline in place and re-arm its timer at zero delay.
        idless_response_live = self._idless_server_response_live()
        retired_created_live = self._retired_created_window_live()
        self._settle_unowned_cancels()
        if self._server_response_ids or idless_response_live or retired_created_live:
            # A known server-initiated response is still live. Opening the
            # lane now would let the next queued response.create collide with
            # it, or let a delayed announcement cross into the next owner.
            self._server_response_active = True
            self._idle.clear()
            self._arm_stale_release_timer()
            return
        self._cancel_stale_release_timer()
        self._server_response_active = False
        if self._response_owner is None:
            self._idle.set()
        else:
            self._idle.clear()

    def notify_native_response_started(self, response_id: str | None) -> None:
        """Hold dispatch for a verified native reply without an announcement."""
        self._server_response_active = True
        self._idle.clear()
        self._remember_seen_response_id(response_id)
        if response_id is None:
            self._remember_idless_server_response()
        else:
            self._remember_server_response_id(response_id)

    def notify_response_created(self, event: dict[str, Any]) -> bool:
        """Attribute an announcement and report whether transport may expose it."""
        from . import _response_arbiter as _arbiter_facade

        owner = self._response_owner
        response_id = self._event_response_id(event)
        if response_id in self._seen_response_ids and (
            self._handoff_item_pending
            or (self._server_vad_response_pending and self._protocol_capabilities.responds_to_conversation_items)
            or (owner is not None and owner.item_driven and owner.server_vad_won_during_response_send)
        ):
            # Replaying the first ID cannot settle the second announcement.
            return False
        self._server_response_active = True
        self._idle.clear()
        retired_created_live = self._retired_created_window_live()
        if retired_created_live and self._server_announcement_pending:
            if self._trace:
                self._trace_created(event, owner, "ambiguous_retired_and_vad" if self._server_vad_response_pending
                                    else "ambiguous_retired_and_item")
            raise RuntimeError(
                "ambiguous response.created while retired and pending reply gates overlap"
            )
        if retired_created_live:
            # The preceding owner ended before its announcement arrived. This
            # is a one-shot quarantine: consume exactly this delayed frame,
            # then clear the gate before a successor can dispatch. Keeping a
            # second retirement window here would swallow a legitimate id-less
            # successor, recreating the ownership failure in the other direction.
            self._retired_created_deadline = None
            self._remember_seen_response_id(response_id)
            _arbiter_facade.logger.info(
                "ignored late response.created %s from a retired owner",
                response_id or "<idless>",
            )
            if self._trace:
                self._trace_created(event, owner, "retired_owner_ignored")
            self._release_lane_if_clear()
            return False
        if self._server_announcement_pending:
            # Order is unknown. Consume one reservation per announcement;
            # the first terminal cannot release the other reservation.
            vad = self._server_vad_response_pending
            if vad:
                self._server_vad_response_pending = False
            else:
                self._handoff_item_pending = False
            if not self._handoff_item_pending:
                self._cancel_server_vad_pending_timer()
            self._remember_seen_response_id(response_id, voice_candidate=True)
            if response_id is not None:
                self._remember_server_response_id(response_id)
            else:
                self._remember_idless_server_response()
            # Bind only the reservation just consumed. A later VAD boundary
            # must not extend a cancellation that was waiting for this reply.
            for targets in self._unowned_cancels.values():
                if vad and targets.vad_pending:
                    targets.vad_pending = False
                elif not vad and targets.handoff_pending:
                    targets.handoff_pending = False
                else:
                    continue
                if response_id is not None:
                    targets.ids.add(response_id)
                else:
                    targets.idless_at = self._idless_server_response_at
            # Neither the VAD reply nor a handed-off item belongs to a queued request.
            if self._trace:
                self._trace_created(event, owner, "server_vad_response")
            return True
        if self.response_created_confirms_started_owner(event):
            # A capability-approved route may deliver real content before its
            # announcement. The content already started this exact owner; the
            # later created frame confirms it rather than naming a second,
            # server-initiated response that would hold the lane after the
            # owner's terminal arrives.
            self._remember_seen_response_id(response_id)
            _arbiter_facade.logger.info(
                "late response.created confirmed content-started owner (%s)",
                owner.source,
            )
            if self._trace:
                self._trace_created(event, owner, "confirms_content_started_owner")
            return False
        if owner is not None and not owner.ticket.started.done():
            # The first response.created after the owner's response.create is
            # credited to the owner. Remember its response id (when the
            # provider supplies one) so only that response's terminal event
            # can release the lane.
            owner.response_id = response_id
            # Only a write already counted in a VAD race can account for
            # the other announcement. Ordinary explicit calls never do.
            self._remember_seen_response_id(
                owner.response_id, voice_candidate=owner.server_vad_won_during_response_send
            )
            owner.ticket.started.set_result(None)
            if self._trace:
                self._trace_created(event, owner, "owner_claimed")
            return True
        # This created event cannot be credited to a waiting owner (the owner
        # already started, or no owner is pending), so it announces a
        # server-initiated response. Remember its id so its terminal event is
        # recognized as an orphan even when the owner's own response.created
        # carried no id.
        # An extra server response may close a gap left by a missing start.
        # An echo of a local item/create, duplicate or id-less announcement
        # cannot do that. Require an independent terminal for this same ID.
        # If VAD timed out while the explicit write was still pending,
        # its owner claimed the first ID of the race. The other ID can
        # still settle the remaining origin without identifying a speaker.
        paired_send = (
            owner is not None
            and owner.server_vad_won_during_response_send
            and owner.response_id is not None
            and self._seen_response_ids.get(owner.response_id, False)
            and self._idless_server_response_at is None
        )
        self._remember_seen_response_id(
            response_id, voice_candidate=paired_send or self._independent_server_response()
        )
        if response_id is not None:
            self._remember_server_response_id(response_id)
        else:
            self._remember_idless_server_response()
        # Offer it for adoption. On a provider that starts answering as soon
        # as it receives the conversation item — rather than waiting for
        # response.create — this IS the request's own announcement, arriving
        # while the item-ack barrier still holds the owner slot empty. Nothing
        # here decides that; ``_adoptable_id_for`` does, against evidence the
        # dispatching request captured for itself.
        self._note_unowned_announcement(response_id)
        if self._trace:
            self._trace_created(event, owner, "server_response")
        return True

    def response_created_confirms_started_owner(
        self,
        event: dict[str, Any],
    ) -> bool:
        """Whether a delayed announcement only confirms the current owner."""

        if self._retired_created_window_live() or self._server_announcement_pending:
            return False
        owner = self._response_owner
        response_id = self._event_response_id(event)
        return bool(
            owner is not None
            and owner.ticket.started.done()
            and owner.response_id is not None
            and response_id == owner.response_id
        )

    def notify_response_content(self, event: dict[str, Any]) -> bool:
        """Use verified, id-bearing content as an owned response's start.

        This is deliberately narrower than merely observing output. Only a
        route whose protocol profile explicitly permits the fallback can use
        it, and the id must still be new on this connection and attributable
        to the single owner currently sending or awaiting its response.
        """
        from . import _response_arbiter as _arbiter_facade

        if (
            not self._protocol_capabilities.accepts_id_bearing_content_start
            or (
                not self._protocol_capabilities.function_call_ids_match_terminal
                and str(event.get("type") or "").startswith("response.function_call_arguments.")
            )
            or str(event.get("type") or "")
            not in ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES
        ):
            if self._trace:
                self._trace_content(event, "ignored_other", "not_eligible")
            return False
        owner = self._response_owner
        if (
            owner is None
            or self._current is not owner
            or owner.ticket.started.done()
            or not owner.response_send_started
            or owner.interrupted
            or owner.server_vad_won_during_response_send
            or self._server_announcement_pending
            or self._retired_created_window_live()
            or self._idless_server_response_live()
        ):
            if self._trace:
                self._trace_content(event, *self._trace_content_rejection(owner))
            return False
        response_id = self._content_event_response_id(event)
        if (
            response_id is None
            or response_id in self._seen_response_ids
            or response_id in self._server_response_ids
        ):
            if self._trace:
                if response_id is None:
                    self._trace_content(event, "ignored_other", "no_response_id")
                elif response_id in self._seen_response_ids:
                    self._trace_content(event, "rejected_seen", None)
                else:
                    self._trace_content(event, "rejected_server_id", None)
            return False

        if self._trace:
            # Logged before the owner takes the id, so the record carries the
            # owner's response id as it stood when this content arrived.
            self._trace_content(event, "accepted", None)
        owner.response_id = response_id
        self._remember_seen_response_id(response_id)
        owner.ticket.started.set_result(None)
        _arbiter_facade.logger.info(
            "id-bearing response content confirmed owned response start "
            "(route=%s source=%s)",
            self._protocol_capabilities.route_key,
            owner.source,
        )
        return True

    @property
    def _server_announcement_pending(self) -> bool:
        """Either outstanding announcement holds dispatch, even after the other reply ends."""
        return self._server_vad_response_pending or self._handoff_item_pending

    @property
    def server_vad_response_pending(self) -> bool:
        """Whether an automatic response is still awaiting its announcement."""
        return self._server_vad_response_pending

    def _local_request_settled(self) -> bool:
        # The worker may still hold a finished request. A matching terminal
        # (including provider-confirmed cancellation) ends the wait. A local
        # cancellation or failed send without a terminal does not.
        current = self._current
        if current is None or (not current.item_committed and not current.response_send_started):
            return True
        terminal = current.terminal
        return (
            current.response_id is not None
            and terminal is not None
            and terminal.done()
            and not terminal.cancelled()
            and terminal.exception() is None
        )

    def _independent_server_response(self) -> bool:
        return (
            self._response_owner is None
            and self._local_request_settled()
            and self._idless_server_response_at is None
        )

    def note_implicit_voice_start(self) -> None:
        """Count a proxy utterance without reserving the server-VAD lane."""
        self._unmatched_voice_origins += 1

    def identifies_voice_response(self, event: dict[str, Any], *, server_vad: bool) -> bool:
        """A new ID identifies a speech turn only with one possible source."""
        response_id = self._event_response_id(event)
        return (
            self._unmatched_voice_origins == 1
            and not self._handoff_item_pending
            and response_id is not None
            and response_id not in self._seen_response_ids
            and (
                self._server_vad_response_pending
                if server_vad else not self._server_response_ids and self._independent_server_response()
            )
        )

    def notify_server_vad_started(self) -> None:
        """Deliberately leave ownership unchanged until speech_stopped.

        The transport keeps this explicit boundary so future callers do not
        accidentally treat speech_started as evidence of an automatic
        response; only the ended utterance below may arm that correlation.
        """

    def _retire_unannounced_origin(self, queued: _QueuedResponse) -> None:
        """Undo only a speculative local origin from the race with server VAD."""
        if (
            queued.server_vad_won_during_response_send
            and not queued.ticket.started.done()
            and self._unmatched_voice_origins > sum(self._seen_response_ids.values())
        ):
            self._unmatched_voice_origins -= 1

    def notify_server_vad_response_pending(
        self,
        *,
        arm_timeout: bool = True,
    ) -> None:
        """Mark a VAD response pending unless an explicit create won the race."""

        owner = self._response_owner
        if owner is not None and owner.ticket.sent.done():
            # The explicit response.create finished sending before this
            # utterance ended. Its response.created echo can still be next;
            # do not let the later VAD boundary steal that owner.
            return
        if (
            owner is not None
            and owner.response_send_started
            and not owner.ticket.sent.done()
        ):
            # The automatic user turn won while response.create was inside an
            # awaited transport write. The create may still reach the server,
            # so quarantine it as a server response after the write returns;
            # meanwhile the pending marker owns the next response.created.
            if not owner.server_vad_won_during_response_send and not owner.ticket.started.done():
                # This explicit write may also yield a first announcement.
                # Count it once, never a request still waiting for item ACK.
                self._unmatched_voice_origins += 1
            owner.server_vad_won_during_response_send = True
            owner.interrupted = True
            owner.interrupt_event.set()
        current = self._current
        if owner is None and current is not None:
            # The automatic user response won while an explicit request was
            # still persisting its pre-response item or waiting for its ack.
            # Stop that request before it can emit response.create; otherwise
            # its first response.created echo is indistinguishable from the
            # pending VAD response and can be credited to the wrong turn.
            current.interrupted = True
            current.interrupt_event.set()
            if current.item_ack is not None and not current.item_ack.done():
                current.item_ack.set_exception(
                    RuntimeError(
                        "response dispatch interrupted by pending server VAD response"
                    )
                )
        if self._server_announcement_pending:
            # The older reply and this utterance can announce in either order.
            # Keep both dispatch gates without guessing which reply to cancel.
            self._retire_unannounced_cancel_targets()
        self._server_vad_response_pending = True
        self._unmatched_voice_origins += 1
        self._bump_vad_epoch()
        self._server_response_active = True
        self._idle.clear()
        if arm_timeout:
            self._arm_server_vad_pending_timer()
        else:
            # Receive is about to pause. An earlier handoff deadline must
            # not expire either announcement before reading resumes.
            self._cancel_server_vad_pending_timer()

    def arm_server_vad_response_pending_timeout(self) -> None:
        """Start the missing-created backstop after receive handling resumes."""

        if (
            self._server_announcement_pending
            and self._server_vad_pending_handle is None
        ):
            self._arm_server_vad_pending_timer()

    @staticmethod
    def _retire_owner_cancel_send(owner: _QueuedResponse) -> None:
        task, owner.cancel_send_task = owner.cancel_send_task, None
        if task is not None and not task.done():
            task.cancel()

    def _detach_response_owner(self, owner: _QueuedResponse) -> bool:
        if self._response_owner is not owner:
            return False
        self._retire_owner_cancel_send(owner)
        self._response_owner = None
        return True

    def _finish_orphan_response(self, response_id: str) -> None:
        """Wake cancels for this ID while the owner's lane stays reserved."""
        self._server_response_ids.pop(response_id, None)
        self._settle_unowned_cancels()

    def notify_response_terminal(self, event: dict[str, Any] | None = None) -> bool:
        """Attribute a terminal and report whether transport may finalize it."""
        from . import _response_arbiter as _arbiter_facade

        owner = self._response_owner
        owner_was_unannounced = bool(
            owner is not None and not owner.ticket.started.done()
        )
        response_id = self._event_response_id(event)
        # Settle by the ID captured at announcement, before routing the
        # terminal. A later queue selection cannot change its provenance.
        if response_id is not None and self._seen_response_ids.get(response_id):
            self._seen_response_ids[response_id] = False
            self._unmatched_voice_origins -= 1
        idless_orphan_terminal = bool(
            response_id is None
            and owner is not None
            and owner.response_id is not None
            and self._idless_server_response_live()
        )
        if response_id is None:
            self._idless_server_response_at = None
        if idless_orphan_terminal:
            # An owner with a known id cannot own an id-less terminal. Consume
            # the tracked orphan without completing the owner or opening its
            # lane; the owner's matching terminal remains authoritative.
            self._release_lane_if_clear()
            if self._trace:
                self._trace_terminal(
                    event, owner, "idless_orphan", owner_was_unannounced
                )
            return False
        response = (event or {}).get("response")
        response_status = (
            str(response.get("status") or "").strip().lower()
            if isinstance(response, dict)
            else ""
        )
        terminal_error = (
            RuntimeError(f"response.done status={response_status}")
            if response_status
            and response_status not in {"completed", "success", "succeeded"}
            else None
        )
        # Names the claim the owner branch below makes, if any, for the trace.
        trace_claim: str | None = None
        if owner is not None and response_id is not None:
            if not owner.ticket.started.done():
                # The owner has not seen its response.created yet. On a
                # provider that announces responses, a terminal never precedes
                # its own created event, so this belongs to another
                # (server-initiated) response and the owner keeps waiting.
                #
                # That premise is a property of the PROVIDER, not a law: some
                # never send response.created at all, and there the very same
                # shape is the owner's own terminal — indefinitely withheld
                # from it, until the started timeout tears the transport down.
                # The two readings are told apart by whether this id was ever
                # announced. Deciding it from observed behaviour rather than a
                # configured flag matters: these proxies have changed which
                # events they emit, and a flag that says "never announces"
                # about a route that started announcing guarantees the
                # teardown it was meant to prevent.
                never_announced = (
                    owner.response_send_started
                    and owner.response_id is None
                    and response_id not in self._server_response_ids
                    and response_id not in self._seen_response_ids
                )
                # The other shape, and the reason this is checked here at all:
                # a provider that answers the conversation item directly can
                # finish the whole response before the owner's started
                # allowance expires, so its terminal — not the timeout — is
                # where the adoption has to happen. Same evidence either way.
                if response_id == self._adoptable_announcement:
                    # Deliberately NOT adopted here. A provider that answers
                    # the item directly finishes before the owner's started
                    # allowance expires, so it is tempting to claim it now —
                    # but at this instant this is still indistinguishable from
                    # an automatic response the user triggered, whose terminal
                    # can equally land while the owner's create is in flight.
                    # What tells them apart is what that create does, and it
                    # has not done it yet. Remember the outcome so the started
                    # timeout can still claim it once nothing has answered.
                    self._adoptable_terminal_status = response_status or "completed"
                cancelled_adoption = bool(
                    owner.interrupted
                    and response_status in {"canceled", "cancelled"}
                    and owner.ticket.sent.done()
                    and not owner.ticket.sent.cancelled()
                    and owner.ticket.sent.exception() is None
                    and self._adoptable_id_for(owner) == response_id
                )
                if cancelled_adoption:
                    # A provider that answers the conversation item directly
                    # can announce before the item-ack barrier installs the
                    # owner. Once this exact request has sent response.create,
                    # a barge-in has targeted it, and the sole adoptable
                    # response acknowledges that cancellation, waiting for the
                    # longer missing-created timeout is no longer ambiguous.
                    # Claim it now so cancel_current's shorter terminal bound
                    # does not tear down a healthy connection first.
                    self._adopt_announcement(owner, response_id)
                    trace_claim = "cancelled_adoption"
                elif never_announced:
                    # Attribution is one act, not two: the id and the
                    # announcement both belong to the owner now. Resolving
                    # only the terminal would leave the fall-through below to
                    # stamp started with "response terminated before
                    # response.created" — no teardown, but every turn on such
                    # a provider still reported as a failure.
                    owner.response_id = response_id
                    self._remember_seen_response_id(response_id)
                    owner.ticket.started.set_result(None)
                    _arbiter_facade.logger.info(
                        "terminal %s claimed by %s: this connection has never "
                        "announced a response",
                        response_id,
                        owner.source,
                    )
                    trace_claim = "claimed_never_announced"
                    # Deliberately no ``return``: this IS the owner's terminal,
                    # so it must reach the resolution below. Returning here
                    # would leave the lifecycle waiter unresolved and the
                    # started timeout would tear the transport down anyway.
                else:
                    self._finish_orphan_response(response_id)
                    if not self._server_response_ids:
                        # The separately tracked server turn has ended. The
                        # pending owner still holds dispatch serialization,
                        # but a later response.create rejection must be able
                        # to detach it instead of mistaking this
                        # already-terminal turn for a live id-less response.
                        self._cancel_stale_release_timer()
                        self._server_response_active = False
                    if self._trace:
                        self._trace_terminal(
                            event,
                            owner,
                            "server_response",
                            owner_was_unannounced,
                            {
                                "adoptable_recorded": bool(
                                    response_id == self._adoptable_announcement
                                    and self._adoptable_terminal_status is not None
                                ),
                            },
                        )
                    return False
            if owner.response_id is not None:
                if response_id != owner.response_id:
                    # A server-initiated response finished while the owner's
                    # own response is still running. Releasing the lane here
                    # would let a queued response.create collide with it, so
                    # treat the mismatched terminal as an orphan.
                    self._finish_orphan_response(response_id)
                    if self._trace:
                        self._trace_terminal(
                            event, owner, "orphan_mismatch", owner_was_unannounced
                        )
                    return False
            elif response_id in self._server_response_ids:
                # The owner's response.created carried no id, but this
                # terminal matches a known server-initiated response, so it
                # cannot be the owner's own terminal.
                self._finish_orphan_response(response_id)
                if self._trace:
                    self._trace_terminal(
                        event, owner, "server_response", owner_was_unannounced
                    )
                return False
        elif response_id is not None:
            # No owner: a server-initiated response reached its terminal
            # state, so its id no longer holds the lane.
            if response_id == self._adoptable_announcement:
                # Same evidence as the owner branch above, one instant
                # earlier. A provider that answers the conversation item
                # directly can finish a short reply before the item-ack
                # barrier releases and the owner slot is filled, and the
                # terminal's arrival time carries no information the
                # announcement's did not — the serial check already proved the
                # announcement belongs to this request's window. Without this,
                # the id ends up neither live nor known-finished, adoption
                # refuses it, and the started timeout tears the socket down.
                self._adoptable_terminal_status = response_status or "completed"
            self._server_response_ids.pop(response_id, None)
        if owner is not None:
            if not owner.ticket.started.done():
                owner.ticket.started.set_exception(
                    RuntimeError("response terminated before response.created")
                )
            if owner.terminal is not None and not owner.terminal.done():
                # A terminal event always resolves the lifecycle waiter,
                # including an acknowledged response.cancel. Keep the
                # response outcome separate so cancellation/timeout cleanup
                # does not mistake a non-success terminal for a missing
                # terminal and fail-close a healthy connection.
                owner.terminal_error = terminal_error
                owner.terminal.set_result(None)
            if owner_was_unannounced and response_id is None:
                self._retired_created_deadline = (
                    _arbiter_facade.asyncio.get_running_loop().time()
                    + _arbiter_facade._SERVER_VAD_RESPONSE_STARTED_TIMEOUT
                )
            self._detach_response_owner(owner)
        # The owner (if any) has terminated; the lane opens only once no
        # server-initiated response is still live, so a queued
        # response.create cannot overlap with one whose terminal is pending.
        self._release_lane_if_clear()
        if self._trace:
            if owner is not None:
                terminal_outcome = trace_claim or "resolved"
            elif (
                response_id is not None
                and response_id == self._adoptable_announcement
                and self._adoptable_terminal_status is not None
            ):
                terminal_outcome = "adoptable_recorded"
            else:
                terminal_outcome = "no_owner_release"
            self._trace_terminal(
                event,
                owner,
                terminal_outcome,
                owner_was_unannounced,
                {"terminal_error": terminal_error is not None},
            )
        return True

    def notify_item_deleted(self, event: dict[str, Any]) -> None:
        """Resolve a compensating delete from its structured item id.

        Only ``conversation.item.deleted``'s ``item_id`` counts. A late event
        from another connection generation is ignored.
        """

        item_id = event.get("item_id")
        if not isinstance(item_id, str) or not item_id:
            return
        waiter = self._item_delete_by_item.get(item_id)
        if (
            waiter is None
            or waiter.generation != self._connection_generation
            or waiter.future.done()
        ):
            return
        waiter.future.set_result(None)

    def notify_error(
        self,
        event_id: str | None,
        message: str,
        item_id: str | None = None,
        *,
        error_code: str | None = None,
    ) -> None:
        if self._reject_pending_item_delete(event_id, item_id, message):
            return
        current = self._current
        owner = self._response_owner
        lowered = message.lower()
        target: _QueuedResponse | None = None
        if event_id:
            for candidate in (owner, current):
                if candidate is not None and event_id in candidate.event_ids:
                    target = candidate
                    break
        elif "response_already_active" in lowered or (
            "response" in lowered and "active" in lowered
        ):
            target = owner
        if target is None:
            if self._trace:
                self._trace_error(event_id, target, "no_target")
            return
        exc = RuntimeError(message)
        if target.item_ack is not None and not target.item_ack.done():
            target.item_ack.set_exception(exc)
            if self._trace:
                self._trace_error(event_id, target, "item_ack_failed")
            return
        if not target.ticket.started.done():
            if self._is_late_pre_response_error(target, event_id):
                self._fail_owner_with_live_response(target, exc)
                if self._trace:
                    self._trace_error(event_id, target, "late_pre_response_error")
                return
            # A rejected create has no response ID or terminal. Retire only
            # its own unreserved origin, once, before closing the start future.
            # The broader message-only fallback above may fail a ticket but
            # cannot prove which write the provider refused.
            if (
                error_code == "response_already_active"
                and target is owner
                and not target.item_driven
                and target.response_event.get("type") == "response.create"
                and event_id and event_id == target.response_event.get("event_id")
                and all(item.get("event_id") != event_id for item in target.events_before_response)
            ):
                self._retire_unannounced_origin(target)
            target.ticket.started.set_exception(exc)
            if self._trace:
                self._trace_error(event_id, target, "started_failed")
            return
        if target.terminal is not None and not target.terminal.done():
            target.terminal.set_exception(exc)
            if self._trace:
                self._trace_error(event_id, target, "terminal_failed")
        elif self._trace:
            self._trace_error(event_id, target, "no_pending_future")

    @staticmethod
    def _is_late_pre_response_error(
        target: _QueuedResponse, event_id: str | None
    ) -> bool:
        """True when an error rejects a pre-response event after the create.

        ``response.create`` is already on the wire, and the error echoes the
        event_id of one of the events sent before it (e.g. the expected
        conversation item), not the create's own event_id. Such an error is
        not proof the response was refused: the server may still accept the
        create, so the lane must not reopen on it.
        """

        # Count actual send attempts, including the in-flight write, rather
        # than planned siblings. Rejecting the only submitted trigger leaves
        # no other item-generated response to cancel. Once another item has
        # entered send, its possibly-live response must still be preserved.
        if target.item_driven and target.submitted_item_event_ids == [event_id]:
            return False
        if (
            not target.response_send_started
            and not target.ticket.sent.done()
        ) or not event_id:
            return False
        create_event_id = target.response_event.get("event_id")
        return event_id != (str(create_event_id) if create_event_id else None)

    def _fail_owner_with_live_response(
        self, target: _QueuedResponse, exc: Exception
    ) -> None:
        """Fail the ticket without opening the lane under a live response.

        Failing ``started`` here would unwind ``_process`` and release
        ownership even though the just-sent ``response.create`` may still be
        accepted, letting the next queued create race it. Mirror
        ``cancel_current``'s post-send path instead: surface the error on the
        ticket, best-effort cancel the possibly-live response, and keep the
        lane owned until its terminal event arrives (or the owner's
        started/terminal timeout backstop fail-closes the transport).
        """
        from . import _response_arbiter as _arbiter_facade

        if not target.ticket.done.done():
            target.ticket.done.set_exception(exc)
        if target.interrupted:
            return
        target.interrupted = True
        target.interrupt_event.set()
        task = _arbiter_facade.asyncio.create_task(
            self._send_cancel_best_effort(
                self._connection_generation,
                target.event_sender,
            )
        )
        target.cancel_send_task = task
        self._cancel_send_tasks.add(task)

        def _finished(completed: asyncio.Task[None]) -> None:
            self._cancel_send_tasks.discard(completed)
            if target.cancel_send_task is completed:
                target.cancel_send_task = None

        task.add_done_callback(_finished)

    async def _send_cancel_best_effort(
        self,
        generation: int,
        event_sender: SendEvent | None = None,
    ) -> None:
        from . import _response_arbiter as _arbiter_facade
        if generation != self._connection_generation:
            # The connection this cancel was aimed at is gone; sending now
            # would cancel an unrelated response on its replacement.
            return
        try:
            await (event_sender or self._send_event)({"type": "response.cancel"})
        except Exception as exc:
            # Delivery is best-effort: if the cancel cannot reach the server,
            # the owner's started/terminal timeout still fail-closes the lane.
            _arbiter_facade.logger.debug(
                "late-error response.cancel send failed: %s", type(exc).__name__
            )
