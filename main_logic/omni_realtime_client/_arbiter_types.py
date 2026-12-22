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
"""Shared dataclasses, tickets, and sentinel types for ``RealtimeResponseArbiter``.

Stdlib-only internal module imported by ``_response_arbiter`` and its internal
mixins so all arbiter stages share one canonical identity for public types.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

SendEvent = Callable[[dict[str, Any]], Awaitable[bool | None]]
AbortTransport = Callable[[str], Awaitable[None]]
OnStuckRelease = Callable[[str, "str | None"], Awaitable[None]]


class _RealtimeEventOwnerRetired(ConnectionError):
    """The explicit send guard rejected this event before transport I/O."""


class _EventExpiredBeforeWrite(RuntimeError):
    """This event was deliberately withheld before transport I/O."""


class ResponseAdmissionRejected(RuntimeError):
    """Nothing was sent, or every committed item was confirmed deleted.

    The promise is narrow on purpose: the caller may safely re-submit an
    equivalent request in a degraded form only when the provider has nothing
    left of this request. That is true when admission fails before any byte
    is sent, and when every conversation item this ticket already wrote has
    been removed by a confirmed ``conversation.item.delete`` (the provider's
    ``conversation.item.deleted``). An unconfirmed delete, a correlated
    error, a timeout, or a hard stop that forbids resubmit keeps raising a
    plain ``RuntimeError`` — or ``ConnectionError`` when the connection is
    gone — which callers treat as "this turn is over".

    Subclasses ``RuntimeError`` so existing broad handlers keep working.
    """


@dataclass(frozen=True, slots=True)
class ResponseDispatchResult:
    item_acknowledged: bool
    context_persistence_uncertain: bool


@dataclass(slots=True)
class ResponseTicket:
    sent: asyncio.Future[None]
    started: asyncio.Future[None]
    done: asyncio.Future[ResponseDispatchResult]


@dataclass(slots=True)
class _UnownedCancelTargets:
    """Replies and outstanding announcements present when cancellation began."""

    generation: int
    owner_at_start: _QueuedResponse | None
    ids: set[str]
    idless_at: float | None
    vad_pending: bool
    handoff_pending: bool


@dataclass(frozen=True, slots=True)
class _TurnPreparationToken:
    """Identity of one preparation promise on one arbiter connection."""

    generation: int
    serial: int


def _retrieve_exception(future: asyncio.Future[Any]) -> None:
    """Mark a failed future's exception as observed.

    Callers commonly await only ``ticket.sent``; without this, a failed
    ``started``/``done`` future would log "exception was never retrieved"
    when garbage collected.
    """

    if not future.cancelled():
        future.exception()


@dataclass(slots=True)
class _AdoptionEvidence:
    """Readings a request took of the arbiter's live adoption counters.

    Every field is a snapshot of an arbiter-wide value taken at a NAMED
    instant. Nothing pushes into this object from an event callback, which is
    what stops a fact from outliving the window it describes — the previous
    shape had one capture point plus one uncontrolled push, and the push was
    the one with no arming instant, no reset, and no way to ask "what window is
    this?".

    The two instants differ on purpose, and the rule that picks between them is
    what three rounds of review kept rediscovering one field at a time:

        Positive evidence gets the NARROWEST honest window — the one in which
        this request could have caused the thing. Disqualifying evidence gets
        the WIDEST honest window — every moment in which something else could
        explain it.

    ``arm_on_selection`` is where a disqualifier belongs: from the instant this
    request becomes ``_current``, a server-VAD boundary interrupts THIS
    request, so an automatic response announced from here on could be what we
    are about to look at. ``arm_on_send`` is where a causation claim belongs:
    nothing before this request's first byte can have been caused by it.
    """

    vad_epoch: int = -1
    serial: int = -1
    item_created_serial: int = -1

    def arm_on_selection(self, vad_epoch: int) -> None:
        self.vad_epoch = vad_epoch

    def arm_on_send(self, serial: int, item_created_serial: int) -> None:
        self.serial = serial
        self.item_created_serial = item_created_serial


@dataclass(order=True, slots=True)
class _QueuedResponse:
    priority: int
    sequence: int
    source: str = field(compare=False)
    events_before_response: tuple[dict[str, Any], ...] = field(compare=False)
    response_event: dict[str, Any] = field(compare=False)
    event_sender: SendEvent | None = field(compare=False)
    ack_expected: bool = field(compare=False)
    expected_item_id: str | None = field(compare=False)
    expected_item_role: str | None = field(compare=False)
    item_ack_timeout: float = field(compare=False)
    response_started_timeout: float = field(compare=False)
    response_done_timeout: float = field(compare=False)
    cancel_timeout: float = field(compare=False)
    ticket: ResponseTicket = field(compare=False)
    admission_check: Callable[[], bool] | None = field(default=None, compare=False)
    # A completed external user turn may pass a later speech pause. This is
    # local to its existing ticket; connection/admission/idle gates still apply.
    dispatch_while_paused: bool = field(default=False, compare=False)
    # Last chance to rewrite in place before committing. admission_check only answers whether to send, but some criteria
    # (such as vision ownership) require downgrading an item before sending rather than rejecting it entirely. Rejection happens **after
    # commit**, requiring a compensating delete and provider confirmation. Invoke the callback per event before _worker_send,
    # after the admission recheck, to mutate the event in place.
    pre_commit: Callable[[dict[str, Any]], None] | None = field(
        default=None, compare=False
    )
    item_ack: asyncio.Future[None] | None = field(default=None, compare=False)
    terminal: asyncio.Future[None] | None = field(default=None, compare=False)
    terminal_error: BaseException | None = field(default=None, compare=False)
    response_id: str | None = field(default=None, compare=False)
    cancel_send_task: asyncio.Task[None] | None = field(default=None, compare=False)
    event_ids: frozenset[str] = field(default_factory=frozenset, compare=False)
    completed: asyncio.Future[None] | None = field(default=None, compare=False)
    bypass_count: int = field(default=0, compare=False)
    response_send_started: bool = field(default=False, compare=False)
    item_driven: bool = field(default=False, compare=False)
    submitted_item_event_ids: list[str] = field(default_factory=list, compare=False)
    # Once the first pre-response event enters the transport send, the item is
    # committed to the provider. Admission invalidation after that point must
    # finish (or cancel) the same response lifecycle rather than orphaning the
    # persisted conversation item by suppressing response.create.
    item_committed: bool = field(default=False, compare=False)
    # Client-assigned item ids that have completed their transport write. This
    # is narrower than ``events_before_response``: a later prefix event may
    # still be unsent when admission is invalidated.
    committed_item_ids: list[str] = field(default_factory=list, compare=False)
    committed_item_id_unknown: bool = field(default=False, compare=False)
    # Evidence this request collected for itself, so both the terminal path
    # and the started-timeout path judge an adoption from the same facts.
    adoption: _AdoptionEvidence = field(
        default_factory=_AdoptionEvidence, compare=False
    )
    item_acked: bool = field(default=False, compare=False)
    server_vad_won_during_response_send: bool = field(
        default=False,
        compare=False,
    )
    interrupted: bool = field(default=False, compare=False)
    # Hard stops forbid turning a later confirmed delete into
    # ``ResponseAdmissionRejected``. ``interrupted`` alone is not that signal:
    # new-turn supersession sets it too and may still degrade.
    resubmit_blocked: bool = field(default=False, compare=False)
    interrupt_event: asyncio.Event = field(
        default_factory=asyncio.Event,
        compare=False,
    )
    # Set once this request's lifecycle has been escalated over. Several
    # callers can be waiting on the same stuck request, and each of their
    # timeouts fires independently; only the first escalation is meaningful.
    escalated: bool = field(default=False, compare=False)


@dataclass(slots=True)
class _ItemDeleteWaiter:
    """One compensating delete, confirmed on this connection generation."""

    generation: int
    item_id: str
    event_id: str
    future: asyncio.Future[None]
    owner: _QueuedResponse
