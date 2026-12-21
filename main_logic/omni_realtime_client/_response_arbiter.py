"""Serialize client-initiated realtime responses across their full lifecycle.

Dispatch permission is checked both before and after queue selection. If a
pause lands while an item is being selected, that item is returned to the
queue without consuming any fairness allowance. After resolving a ticket's
``sent`` future, the worker explicitly yields to its waiter before selecting
more work so that an external-turn hand-off can restore a newer pause.

Internal lifecycle stages are split across focused submodules
(``_arbiter_types``, ``_arbiter_tracing``, ``_arbiter_events``,
``_arbiter_recovery``, ``_arbiter_dispatch``) composed into
``RealtimeResponseArbiter``. Extracted mixins resolve patchable module
symbols lazily via function-local
``from . import _response_arbiter as _arbiter_facade`` imports (including
``asyncio``, ``logger``, ``uuid``, ``ARBITER_TRACE_PREFIX``, ``trace_json``,
``trace_now``, ``_STUCK_RELEASE_NOTIFY_TIMEOUT``,
``_ITEM_DELETE_CONFIRM_TIMEOUT``, ``_SERVER_VAD_RESPONSE_STARTED_TIMEOUT``,
``_SERVER_RESPONSE_ID_LIMIT``, ``_SEEN_RESPONSE_ID_LIMIT``,
``_ACKNOWLEDGED_ITEM_ID_LIMIT``, ``_TRACE_CONTENT_KEY_LIMIT``,
``_WAIT_MARGIN_REPORT_FRACTION``, and ``_DISPATCH_WAIT_REPORT_SECONDS``)
so monkeypatches and logger handlers attached to
``main_logic.omni_realtime_client._response_arbiter`` remain effective.
"""

from __future__ import annotations

import asyncio
import contextlib  # noqa: F401 - kept on facade namespace for compatibility
import itertools
import time
import uuid
from typing import Any, Awaitable, Callable

from utils.logger_config import get_module_logger

from ._arbiter_dispatch import _ArbiterDispatchMixin
from ._arbiter_events import _ArbiterEventMixin
from ._arbiter_recovery import _ArbiterRecoveryMixin
from ._arbiter_tracing import _ArbiterTracingMixin
from ._arbiter_types import (  # noqa: F401 - facade re-exports
    AbortTransport,
    OnStuckRelease,
    ResponseAdmissionRejected,
    ResponseDispatchResult,
    ResponseTicket,
    SendEvent,
    _AdoptionEvidence,
    _EventExpiredBeforeWrite,
    _RealtimeEventOwnerRetired,
    _ItemDeleteWaiter,
    _QueuedResponse,
    _TurnPreparationToken,
    _UnownedCancelTargets,
    _retrieve_exception,
)
from ._protocol_capabilities import (
    RealtimeProtocolCapabilities,
    STRICT_REALTIME_PROTOCOL_CAPABILITIES,
)
from ._wire_trace import (
    ARBITER_TRACE_PREFIX as ARBITER_TRACE_PREFIX,
    trace_json as trace_json,
    trace_now as trace_now,
)


# Bound to the Main service like the sibling modules. A bare __name__ logger is
# not under N.E.K.O.Main, so it never reached the Main file handler and landed
# in whatever handler owned root instead.
logger = get_module_logger(__name__, "Main")
# Distinct content-start rejections remembered for de-duplicating the decision
# trace; see ``_trace_content``.
_TRACE_CONTENT_KEY_LIMIT = 256

# Server-initiated response ids are remembered so their terminal events are
# never credited to an owner whose own ``response.created`` carried no id,
# and so the lane stays closed while such a response is still live even after
# the owner's own terminal has arrived. Only the most recent ids are kept: an
# id matters solely while its response is still live, so a small bound
# prevents unbounded growth on long sessions.
_SERVER_RESPONSE_ID_LIMIT = 32
# Bound on the "have I ever seen this id" set. Larger than the live-set bound
# because its entries outlive the responses they name — it exists precisely to
# still recognise an id after the live set has given up on it.
_SEEN_RESPONSE_ID_LIMIT = 128
# Bound on the item ids already counted by ``notify_item_created``. A provider
# that announces one item under both ``conversation.item.created`` and
# ``conversation.item.added`` sends the two back to back, so only the recent
# tail needs remembering.
_ACKNOWLEDGED_ITEM_ID_LIMIT = 128

# Default running-time allowance for a single response, shared by owned
# responses (the ``enqueue`` ``response_done_timeout`` default) and
# server-initiated ones (the staleness bound below). A tracked server response
# whose terminal event never arrives must not hold the lane forever on an
# otherwise healthy connection, so past its allowance its id stops holding the
# lane and a timer re-runs the release check — but the transport forwards no
# per-response activity signal that could distinguish a lost terminal from a
# slow live response, so the bound must grant a server response at least the
# same allowance an owned response gets (it ratchets up to the largest
# per-ticket ``response_done_timeout`` this arbiter has been asked to honor).
# Evicting sooner would reopen the lane under a still-running response and the
# next queued response.create would collide with it (response_already_active).
# The residual trade-off is deliberate: a live server response outliving the
# allowance can still be presumed dead, but the alternative — holding the lane
# until a terminal that may never come — reintroduces the permanent wedge this
# bound exists to prevent, and a waiter behind a genuinely long lane hits the
# idle-wait fail-close, which tears the connection down cleanly instead of
# racing a known-live response.
_DEFAULT_RESPONSE_DONE_TIMEOUT = 60.0
# An automatic server-VAD response normally announces response.created almost
# immediately after speech_stopped. Bound the id-less correlation gap so a
# provider-side pre-creation failure cannot wedge the lane until the much
# longer running-response timeout tears down an otherwise healthy connection.
_SERVER_VAD_RESPONSE_STARTED_TIMEOUT = 5.0
# Fraction of a wait's bound past which the wait is reported even when it
# succeeds. Every fail-close bound in this file was chosen without field data
# about how long real providers actually take, and the only evidence a bound
# is too tight is a teardown that already happened. A near-miss line turns
# ordinary use into the measurement: grep for it over a few sessions and the
# distribution of "how close did we come" is there without anyone running an
# experiment. Half is deliberately generous — the point is to see the shape of
# the tail, not to warn about a healthy wait.
_WAIT_MARGIN_REPORT_FRACTION = 0.5
# Ceiling on the host's end-of-turn notification during a fail-open release.
# Escalations raised inside ``_process`` run it on the sole queue consumer,
# so an unbounded host callback would stall every later dispatch; short
# because the work it fronts is local bookkeeping plus one frontend send.
_STUCK_RELEASE_NOTIFY_TIMEOUT = 2.0
# One budget for every compensating ``conversation.item.delete`` and the
# confirmation that follows. This wait also runs on the sole queue consumer,
# so it shares the stuck-release ceiling instead of a session-start bound.
_ITEM_DELETE_CONFIRM_TIMEOUT = _STUCK_RELEASE_NOTIFY_TIMEOUT
_EXTERNAL_ASR_PREPARE_CANCEL_REASON = "external_asr_prepare"
# Check for orphaned pauses after this interval. A provider-neutral owner
# probe can extend a live utterance's pause; the absolute bound still recovers
# from a faulty probe. In-flight interruption preparation fails closed.
_DISPATCH_PAUSE_TIMEOUT = 30.0
_DISPATCH_PAUSE_MAX_TIMEOUT = 300.0
# Dispatch waits past this are reported. The barrier has no bound of its own
# to measure against, so this is a flat floor rather than a fraction: below
# it the wait is ordinary turn-taking, above it something is holding the lane
# and nothing else in the system would ever say so.
_DISPATCH_WAIT_REPORT_SECONDS = 5.0



class RealtimeResponseArbiter(
    _ArbiterTracingMixin,
    _ArbiterEventMixin,
    _ArbiterRecoveryMixin,
    _ArbiterDispatchMixin,
):
    """A single-consumer priority queue for every explicit ``response.create``.

    The worker does not release the lane after sending. It holds ownership until
    ``response.done`` (or a terminal error/cancellation), closing the race where
    a second caller observes ``_is_responding == False`` before the first
    ``response.created`` arrives.
    """

    # Class-level default so an instance built without __init__ (a test
    # double) reads the decision trace as off.
    _trace = False
    _trace_tag: str | None = None
    _trace_generation: Callable[[], Any] | None = None

    def __init__(
        self,
        send_event: SendEvent,
        *,
        guarded_send_event: Callable[..., Awaitable[bool]] | None = None,
        abort_transport: AbortTransport | None = None,
        fail_open: bool = False,
        on_stuck_release: OnStuckRelease | None = None,
        protocol_capabilities: RealtimeProtocolCapabilities | None = None,
        trace: bool = False,
        trace_tag: str | None = None,
        trace_generation: Callable[[], Any] | None = None,
        pause_owner_alive: Callable[[str | None], bool] | None = None,
    ) -> None:
        self._send_event = send_event
        self._guarded_send_event = guarded_send_event
        self._unowned_cancels: dict[asyncio.Event, _UnownedCancelTargets] = {}
        self.pause_owner_alive = pause_owner_alive
        # Structural decision trace (NEKO_REALTIME_WIRE_TRACE), injected by the
        # construction site like ``fail_open`` so this module reads no
        # configuration. Every trace call is guarded by this flag, so the
        # default path builds no trace record at all.
        self._trace = trace
        # The wire trace's client tag and a reader for the transport's live
        # connection generation, stamped on every decision record so it keys
        # to the same connection as the wire records.
        self._trace_tag = trace_tag
        self._trace_generation = trace_generation
        # First-occurrence keys for content-start rejections, which would
        # otherwise repeat once per streaming delta.
        self._trace_content_keys: set[tuple[Any, ...]] = set()
        self._abort_transport = abort_transport
        # Escalation policy. The default tears the transport down, which is
        # what every release so far has shipped. Injected by the
        # construction site so this module reads no configuration itself.
        self._fail_open = fail_open
        # Notified that a turn ended, so the host can run the same end-of-turn
        # work its terminal event drives. Dual to ``abort_transport``.
        self._on_stuck_release = on_stuck_release
        self._protocol_capabilities = (
            protocol_capabilities or STRICT_REALTIME_PROTOCOL_CAPABILITIES
        )
        # True while the queue consumer is suspended inside a transport
        # write; only the worker's own sends set it.
        self._worker_send_in_flight = False
        # Every response id this connection has ever attributed to anyone —
        # announced, adopted, or released. Distinct from
        # ``_server_response_ids``, which holds only ids believed LIVE and
        # therefore loses entries while the response is still running (the
        # staleness eviction, the LRU bound, and a fail-open release all drop
        # ids that may still produce events). Attribution needs the opposite
        # question — "have I ever seen this id?" — and answering it from the
        # live set credits a still-running response's terminal to whoever owns
        # the lane by then.
        # The value marks an outstanding voice terminal. Unlike dispatch
        # ownership, a response ID survives the handoff to a queued ticket.
        self._seen_response_ids: dict[str, bool] = {}
        # The single unowned ``response.created`` a request may adopt, and a
        # serial that counts every unowned announcement. A request captures the
        # serial before it sends its pre-response events; adoption requires the
        # serial to have advanced exactly once, so two announcements in the
        # window are ambiguous and neither is adoptable.
        self._adoptable_announcement: str | None = None
        self._adoptable_serial = 0
        # Set when the adoptable announcement's own terminal arrives
        # before anyone claimed it. Adoption stays deferred to the started
        # timeout, so the claim has to be able to complete a lifecycle that
        # has already ended.
        self._adoptable_terminal_status: str | None = None
        # Bumped whenever the server-VAD correlation state changes in a way
        # that could put an automatic response in the unowned bucket: the
        # pending marker being armed, and the backstop giving up on it. A
        # request that observed a different epoch than the one it started with
        # cannot know whose announcement it is looking at.
        self._vad_epoch = 0
        # Every ``conversation.item.created`` this connection has seen, in
        # arrival order. A request arms against it and compares later; it is
        # never reset, for the reason in ``_AdoptionEvidence``.
        self._item_created_serial = 0
        # Item ids already counted into the serial above, so an item announced
        # under both acknowledgement names advances it once. Insertion-ordered
        # and bounded by _ACKNOWLEDGED_ITEM_ID_LIMIT.
        self._acknowledged_item_ids: dict[str, None] = {}
        self._queue: asyncio.PriorityQueue[_QueuedResponse] = asyncio.PriorityQueue()
        self._queued_by_ticket: dict[int, _QueuedResponse] = {}
        self._sequence = itertools.count()
        self._worker: asyncio.Task[None] | None = None
        self._current: _QueuedResponse | None = None
        self._response_owner: _QueuedResponse | None = None
        self._server_response_active = False
        # An ended server-VAD utterance identifies an automatic response that
        # may race an explicit owner's response.create.  speech_started alone
        # is not sufficient: an already-sent explicit create can still emit
        # the next response.created while the user is only beginning to speak.
        self._server_vad_response_pending = False
        # A written item may announce separately after a VAD takeover.
        # Both announcements share the same bounded wait.
        self._handoff_item_pending = False
        # A stop, an implicit proxy reply or a competing create can still
        # produce an announcement even after dispatch reopens.
        self._unmatched_voice_origins = 0
        self._server_vad_pending_handle: asyncio.TimerHandle | None = None
        # Bounded insertion-ordered map of live server-initiated response ids
        # to their creation loop time; see _SERVER_RESPONSE_ID_LIMIT and
        # _server_response_max_age. Created adds, terminal removes.
        self._server_response_ids: dict[str, float] = {}
        self._idless_server_response_at: float | None = None
        # An id-less terminal may retire an owner before that response's
        # delayed response.created reaches us. Hold the lane for one bounded
        # announcement so the frame cannot be credited to a successor.
        self._retired_created_deadline: float | None = None
        # Staleness bound for the map above. Mirrors the response_done_timeout
        # semantics applied to owned responses: starts at the enqueue default
        # and only ever ratchets up, so a server response is never presumed
        # dead on a shorter clock than any owned response is allowed to run.
        self._server_response_max_age = _DEFAULT_RESPONSE_DONE_TIMEOUT
        self._stale_release_handle: asyncio.TimerHandle | None = None
        # Best-effort ``response.cancel`` sends spawned from the synchronous
        # notify_error path; referenced here so they are not garbage-collected
        # mid-flight, and cancelled on connection loss so a task suspended
        # inside ``send_event`` (e.g. on the transport send semaphore) cannot
        # resume after a reconnect and cancel an unrelated response on the
        # replacement connection.
        self._cancel_send_tasks: set[asyncio.Task[None]] = set()
        # Monotonic counter bumped on every connection loss. A cancel-send
        # task captures it at creation and re-checks it before sending, so a
        # task that somehow outlives its cancellation never fires into a
        # newer connection.
        self._connection_generation = 0
        # Compensating deletes waiting on ``conversation.item.deleted`` or a
        # correlated error. A late event whose connection generation does not
        # match the registration is ignored.
        self._item_delete_by_event: dict[str, _ItemDeleteWaiter] = {}
        self._item_delete_by_item: dict[str, _ItemDeleteWaiter] = {}
        self._connection_available = True
        self._dispatch_allowed = asyncio.Event()
        self._dispatch_allowed.set()
        self._dispatch_wakeup = asyncio.Event()
        self._dispatch_wakeup.set()
        self._turn_preparations = 0
        self._turn_preparation_tokens: set[_TurnPreparationToken] = set()
        self._turn_preparation_serial = 0
        self._dispatch_pause_timeout = _DISPATCH_PAUSE_TIMEOUT
        self._dispatch_pause_max_timeout = _DISPATCH_PAUSE_MAX_TIMEOUT
        # Bumped by every pause so a resume followed by a re-pause retires the
        # earlier expiry instead of letting it fire against the new promise.
        self._pause_generation = 0
        self._pause_owner: str | None = None
        self._pause_expiry: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def current_source(self) -> str | None:
        return self._current.source if self._current is not None else None

    def owns_live_response(self, ticket: ResponseTicket) -> bool:
        """An interrupted ticket may still own the reply until its terminal."""
        owner = self._response_owner
        return (
            owner is not None and owner.ticket is ticket
            and owner.terminal is not None and not owner.terminal.done()
        )

    def response_source_for(self, response_id: str | None) -> str | None:
        """Return the confirmed owner of this response, never a queued request."""
        owner = self._response_owner
        if (
            owner is not None
            and response_id is not None
            and owner.response_id == response_id
            and not owner.interrupted
            and owner.ticket.started.done()
            and not owner.ticket.started.cancelled()
            and owner.ticket.started.exception() is None
        ):
            return owner.source
        return None

    def _has_server_response(self, *, include_handoff: bool = True) -> bool:
        pending = self._server_announcement_pending if include_handoff else self._server_vad_response_pending
        return bool(pending or self._server_response_ids or self._idless_server_response_live())

    @property
    def has_live_response(self) -> bool:
        """Whether a response the provider already knows about is in flight.

        Narrower than ``is_busy`` on purpose, and the distinction is what a
        new user turn needs: a request still parked before its first send has
        produced nothing to interrupt, so cancelling it does not stop anyone
        talking over the user -- it only throws away the reply owed to an
        earlier completed turn. The evidence mirrors ``cancel_current``, so
        "nothing to cancel" here and "nothing was cancelled" there cannot
        disagree.
        """

        current = self._current
        # ``item_committed`` only proves that the user item reached the
        # transport.  For the strict OpenAI-compatible/Qwen profile the
        # arbiter still has to send ``response.create`` afterwards, so that
        # state is parked work, not a live model response.  Treating it as
        # live lets external-ASR preparation cancel the ticket in the narrow
        # item-ack window and strands the user's turn without a reply.
        if current is not None and current.response_send_started:
            return True
        return (
            self._response_owner is not None
            or self._server_response_active
            or self._has_server_response()
        )

    @property
    def is_busy(self) -> bool:
        return (
            self._current is not None
            or self._response_owner is not None
            or self._server_response_active
            or self._server_announcement_pending
            or not self._queue.empty()
        )

    async def enqueue(
        self,
        *,
        source: str,
        events_before_response: tuple[dict[str, Any], ...] = (),
        response_event: dict[str, Any] | None = None,
        event_sender: SendEvent | None = None,
        ack_expected: bool = False,
        expected_item_id: str | None = None,
        expected_item_role: str | None = None,
        priority: int = 10,
        item_ack_timeout: float = 1.5,
        response_started_timeout: float = 5.0,
        response_done_timeout: float = _DEFAULT_RESPONSE_DONE_TIMEOUT,
        cancel_timeout: float = 3.0,
        admission_check: Callable[[], bool] | None = None,
        pre_commit: Callable[[dict[str, Any]], None] | None = None,
    ) -> ResponseTicket:
        loop = asyncio.get_running_loop()
        ticket = ResponseTicket(
            sent=loop.create_future(),
            started=loop.create_future(),
            done=loop.create_future(),
        )
        for future in (ticket.sent, ticket.started, ticket.done):
            future.add_done_callback(_retrieve_exception)
        if not self._connection_available:
            self._fail_ticket(ticket, ConnectionError("realtime connection is unavailable"))
            if self._trace:
                self._trace_decision(
                    "enqueue",
                    {"source": source, "outcome": "rejected_connection_unavailable"},
                )
            return ticket
        create_event = dict(response_event or {"type": "response.create"})
        create_event.setdefault("type", "response.create")
        # A server response must never be presumed dead sooner than the
        # longest-running owned response is allowed to live.
        if response_done_timeout > self._server_response_max_age:
            self._server_response_max_age = response_done_timeout
        # Stamp a client event id on any event the caller left unstamped
        # BEFORE freezing the correlation set below. The transport applies
        # its fallback id only inside send_event, so an unstamped event
        # would be missing from ``event_ids`` and a provider error echoing
        # the generated id could never be matched back to this ticket in
        # notify_error — the ticket would then hang until its started/
        # terminal timeout fail-closed an otherwise usable connection.
        # Stamping the caller's dicts here keeps a single source of truth
        # (send_event's setdefault becomes a no-op for these events), and
        # uuid-based ids avoid the same-millisecond collisions the
        # transport's timestamp fallback allows, which would defeat
        # _is_late_pre_response_error's create-vs-item discrimination.
        for event in (*events_before_response, create_event):
            event.setdefault("event_id", f"event_arbiter_{uuid.uuid4().hex}")
        ids = {
            str(event.get("event_id"))
            for event in (*events_before_response, create_event)
            if event.get("event_id")
        }
        queued = _QueuedResponse(
            priority=priority,
            sequence=next(self._sequence),
            source=source,
            events_before_response=events_before_response,
            response_event=create_event,
            event_sender=event_sender,
            ack_expected=ack_expected,
            expected_item_id=expected_item_id,
            expected_item_role=expected_item_role,
            item_ack_timeout=item_ack_timeout,
            response_started_timeout=response_started_timeout,
            response_done_timeout=response_done_timeout,
            cancel_timeout=cancel_timeout,
            ticket=ticket,
            admission_check=admission_check,
            pre_commit=pre_commit,
            event_ids=frozenset(ids),
            completed=loop.create_future(),
        )
        self._queued_by_ticket[id(ticket)] = queued
        await self._queue.put(queued)
        logger.debug(
            "[voice-chain] stage=response_enqueue source=%s ack_expected=%s queue_depth=%d",
            source,
            ack_expected,
            self._queue.qsize(),
        )
        if self._trace:
            self._trace_decision(
                "enqueue",
                {
                    "source": source,
                    "outcome": "queued",
                    "priority": priority,
                    "ack_expected": ack_expected,
                    "expected_item_id": expected_item_id,
                    "pre_event_types": [
                        pending.get("type") for pending in events_before_response
                    ],
                    "create_event_id": create_event.get("event_id"),
                    "queue_depth": self._queue.qsize(),
                    "current_source": (
                        self._current.source if self._current is not None else None
                    ),
                    **self._trace_owner_fields(self._response_owner),
                },
            )
        self._dispatch_wakeup.set()
        self._ensure_worker()
        return ticket

    def pause_dispatch(self, owner: str | None = None) -> None:
        """Prevent queued work from starting while a user interruption settles.

        ``owner`` names the turn the pause is being held for, so an expiry can
        say whose promise went unredeemed. It is a label only: release stays
        keyed to the caller's own bookkeeping.
        """

        self._dispatch_allowed.clear()
        self._pause_owner = owner
        self._pause_started_at = time.monotonic()
        self._pause_generation += 1
        self._arm_pause_expiry(self._pause_generation)

    def _arm_pause_expiry(self, generation: int) -> None:
        """Bound one dispatch pause, replacing any earlier promise's expiry."""

        previous = self._pause_expiry
        self._pause_expiry = None
        if previous is not None and previous is not asyncio.current_task():
            previous.cancel()
        timeout = self._dispatch_pause_timeout
        if timeout <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Paused outside a loop (construction-time bookkeeping in tests).
            # Nothing can dispatch without a loop either, so there is no
            # promise to bound yet.
            return

        async def expire() -> None:
            try:
                await asyncio.sleep(timeout)
            except asyncio.CancelledError:
                return
            if (
                self._pause_generation != generation
                or self._dispatch_allowed.is_set()
                or not self._connection_available
            ):
                return
            probe = self.pause_owner_alive
            if not self._turn_preparations and probe is not None:
                try:
                    owner_alive = probe(self._pause_owner)
                except Exception:
                    logger.exception("Dispatch pause owner probe failed")
                    owner_alive = True  # Preserve the pause until the hard bound.
                if owner_alive and time.monotonic() - self._pause_started_at < self._dispatch_pause_max_timeout:
                    self._arm_pause_expiry(generation)
                    return
                if owner_alive:
                    logger.warning("Dispatch pause exceeded absolute bound for owner=%s", self._pause_owner)
            logger.warning(
                "realtime dispatch held paused for its full %.1fs bound "
                "(owner=%s preparations=%d current=%s queued=%d)",
                timeout,
                self._pause_owner,
                self._turn_preparations,
                self.current_source,
                self._queue.qsize(),
            )
            if self._turn_preparations:
                # Expiry now owns teardown; a later pause must not cancel it.
                if self._pause_expiry is asyncio.current_task():
                    self._pause_expiry = None
                # A preparation owns the barrier until its caller reaches the
                # matching end_turn_preparation() in its finally block.
                # Opening dispatch while that owner is still alive would let a
                # successor response cross an unfinished interruption. The
                # pause timeout therefore fails closed for a stuck preparation
                # instead of pretending resume_dispatch() released the lane.
                await self._tear_down_transport(
                    "realtime turn preparation exceeded dispatch pause timeout"
                )
                return
            self.resume_dispatch()

        self._pause_expiry = loop.create_task(
            expire(),
            name="realtime-dispatch-pause-expiry",
        )

    def allow_ticket_while_paused(self, ticket: ResponseTicket) -> None:
        """Admit one completed user turn after its caller fixes pause ownership."""
        queued = self._queued_by_ticket.get(id(ticket))
        if self._connection_available and queued is not None and not queued.interrupted:
            queued.dispatch_while_paused = True
            self._dispatch_wakeup.set()

    def resume_dispatch(self) -> None:
        expiry = self._pause_expiry
        self._pause_expiry = None
        if expiry is not None and expiry is not asyncio.current_task():
            expiry.cancel()
        # Turn-scoped ASR probes retain a runtime until their matching pause
        # settles. Preserve connection-wide probes and a newer turn's probe.
        probe = self.pause_owner_alive
        if self._pause_owner is not None and getattr(probe, "pause_owner", None) == self._pause_owner:
            self.pause_owner_alive = None
        self._pause_owner = None
        if not self._connection_available:
            return
        self._dispatch_allowed.set()
        self._dispatch_wakeup.set()
        self._ensure_worker()

    def begin_turn_preparation(
        self,
        owner: str | None = None,
    ) -> _TurnPreparationToken:
        """Keep even completed tickets behind in-flight interruption cleanup."""
        self._turn_preparation_serial += 1
        token = _TurnPreparationToken(
            self._connection_generation,
            self._turn_preparation_serial,
        )
        self._turn_preparation_tokens.add(token)
        self._turn_preparations += 1
        self.pause_dispatch(owner)
        return token

    def end_turn_preparation(
        self,
        token: _TurnPreparationToken,
    ) -> None:
        """Release only a preparation still owned by this connection.

        Production callers retain the token returned by
        ``begin_turn_preparation`` so a late finally block from a retired
        connection cannot decrement the replacement's count.
        """
        if (
            token.generation != self._connection_generation
            or token not in self._turn_preparation_tokens
        ):
            return
        self._turn_preparation_tokens.remove(token)
        self._turn_preparations -= 1
        self._dispatch_wakeup.set()

    def _can_dispatch(self, queued: _QueuedResponse) -> bool:
        if queued.interrupted:
            # Selection only settles the ticket: _process checks interruption
            # before sending any event, even behind an active preparation.
            return True
        return self._turn_preparations == 0 and (
            self._dispatch_allowed.is_set() or queued.dispatch_while_paused
        )

    def _settle_unowned_cancels(self) -> None:
        for terminal, targets in self._unowned_cancels.items():
            targets.ids.intersection_update(self._server_response_ids)
            if targets.idless_at != self._idless_server_response_at:
                targets.idless_at = None
            if (
                targets.generation != self._connection_generation
                # A failed create can leave its owner attached for terminal
                # attribution. Only a new owner supersedes this cancellation.
                or (self._response_owner is not None and self._response_owner is not targets.owner_at_start)
                or not (targets.vad_pending or targets.handoff_pending or targets.ids or targets.idless_at is not None)
            ):
                terminal.set()

    async def _cancel_unowned_response(self, timeout: float, *, include_handoff: bool) -> None:
        """Bound the write and wait for the original responses, not the next idle lane."""
        targets = _UnownedCancelTargets(
            generation=self._connection_generation,
            owner_at_start=self._response_owner,
            ids=set(self._server_response_ids),
            idless_at=self._idless_server_response_at,
            vad_pending=self._server_vad_response_pending,
            handoff_pending=include_handoff and self._handoff_item_pending,
        )
        terminal = asyncio.Event()
        write_complete = False

        def same_connection() -> bool:
            return targets.generation == self._connection_generation

        def check_cancel(_event: dict) -> None:
            # Recheck under the send semaphore. Only the connection guard
            # runs after a socket error: a terminal cannot hide a failed write.
            self._settle_unowned_cancels()
            if terminal.is_set():
                raise _EventExpiredBeforeWrite("server response already ended")
            # response.cancel has no ID. A newer reply may already be live
            # alongside the original one by the time we acquire the permit.
            if (
                targets.ids != self._server_response_ids.keys()
                or targets.idless_at != self._idless_server_response_at
            ):
                raise _EventExpiredBeforeWrite("another server response started")

        self._unowned_cancels[terminal] = targets
        try:
            with self._report_wait_margin("unowned cancel", timeout):
                async with asyncio.timeout(timeout):
                    event = {"type": "response.cancel"}
                    if self._guarded_send_event is None:
                        sent = await self._send_event(event)
                    else:
                        sent = await self._guarded_send_event(event, send_guard=same_connection, pre_send=check_cancel)
                    if sent is False:
                        if not same_connection():
                            return
                        raise ConnectionError("server response cancel was not written")
                    write_complete = True
                    self._settle_unowned_cancels()
                    await terminal.wait()
        except (_EventExpiredBeforeWrite, _RealtimeEventOwnerRetired):
            return
        except Exception:
            # Only a completed write can race a successful terminal at the deadline.
            # A blocked send permit is still a transport failure even if the reply ended.
            if write_complete and terminal.is_set():
                return
            if same_connection():
                await self._escalate(
                    "response cancellation terminal event timed out" if write_complete
                    else "unowned response cancel write failed or timed out",
                    transport_write_failed=not write_complete,
                )
            raise
        finally:
            del self._unowned_cancels[terminal]

    async def cancel_current(
        self,
        timeout: float = 3.0,
        *,
        reason: str = "unspecified",
    ) -> None:
        """Cancel only the active/pre-created request, never drain the queue."""

        current = self._current
        logger.info(
            "[voice-chain] stage=response_cancel_requested reason=%s current_source=%s item_committed=%s response_started=%s",
            reason,
            current.source if current is not None else "",
            bool(current.item_committed) if current is not None else False,
            bool(current.response_send_started) if current is not None else False,
        )
        if self._trace:
            self._trace_decision(
                "cancel",
                {
                    "phase": "requested",
                    "reason": str(reason),
                    "current_source": current.source if current is not None else None,
                    "current_item_committed": (
                        bool(current.item_committed) if current is not None else False
                    ),
                    "current_response_send_started": (
                        bool(current.response_send_started)
                        if current is not None
                        else False
                    ),
                    "current_ticket_sent_done": (
                        bool(current.ticket.sent.done()) if current is not None else None
                    ),
                    "response_owner_source": (
                        self._response_owner.source
                        if self._response_owner is not None
                        else None
                    ),
                    "server_response_active": self._server_response_active,
                    "server_vad_response_pending": self._server_vad_response_pending,
                    "handoff_item_pending": self._handoff_item_pending,
                    "server_response_ids": len(self._server_response_ids),
                    "idless_server_response_live": self._idless_server_response_live(),
                },
            )
        if current is None:
            # A possible second tool announcement still gates dispatch. It
            # need not hold up ASR preparation when nothing else is live.
            preparing_asr = reason == _EXTERNAL_ASR_PREPARE_CANCEL_REASON and self._response_owner is None
            if self._has_server_response(include_handoff=not preparing_asr):
                await self._cancel_unowned_response(timeout, include_handoff=not preparing_asr)
            return

        current.interrupted = True
        current.interrupt_event.set()
        if reason != _EXTERNAL_ASR_PREPARE_CANCEL_REASON:
            self._block_resubmit(
                current,
                RuntimeError("response dispatch interrupted"),
            )
        if not current.ticket.sent.done():
            admission_rejected = bool(
                current.admission_check is not None
                and not current.admission_check()
            )
            if current.item_committed and admission_rejected:
                if current.item_ack is not None and not current.item_ack.done():
                    # Wake the worker so it can issue the compensating item
                    # delete. Ordinary barge-in must retain the committed user
                    # item in provider history and follows the error wake-up
                    # below instead.
                    current.item_ack.set_result(None)
            elif not current.response_send_started:
                # The worker still needs the real announcement and terminal
                # while a response-triggering write is in flight.
                self._wake_current_with_error(
                    current,
                    RuntimeError(
                        "response dispatch interrupted before response.create"
                    ),
                )
        else:
            await self._send_queued_event(current, {"type": "response.cancel"})
        assert current.completed is not None
        try:
            # The barge-in bound. Every user interruption of a speaking turn
            # arrives here, so this is the wait whose real-world margin matters
            # most and the one no synthetic provider can answer.
            with self._report_wait_margin("barge-in cancel", timeout):
                await asyncio.wait_for(asyncio.shield(current.completed), timeout)
        except asyncio.TimeoutError as original_timeout:
            await self._escalate(
                "response cancellation terminal event timed out",
                observed=current,
            )
            raise original_timeout

    async def cancel_ticket(
        self,
        ticket: ResponseTicket,
        timeout: float = 3.0,
        *,
        wait: bool = True,
    ) -> bool:
        """Cancel one exact request; return whether cancellation was requested."""

        queued = self._queued_by_ticket.get(id(ticket))
        if queued is None:
            return False
        # The receive loop resolves ``terminal`` synchronously, while the
        # worker removes the ticket on its next turn.  Cancellation in that
        # narrow window must be a no-op: an unscoped response.cancel could
        # otherwise hit a newer server-initiated response, and marking the
        # completed ticket interrupted would turn its successful result into
        # a cancellation error.
        if queued.terminal is not None and queued.terminal.done():
            return False
        queued.interrupted = True
        queued.interrupt_event.set()
        self._block_resubmit(
            queued,
            RuntimeError("response dispatch interrupted"),
        )
        self._dispatch_wakeup.set()
        # A ticket still waiting in the priority queue will observe the
        # interrupt before dispatch. Do not cancel the unrelated current owner.
        if queued is not self._current:
            return True
        if (
            ticket.sent.done()
            and not ticket.sent.cancelled()
            and ticket.sent.exception() is None
        ):
            await self._send_queued_event(queued, {"type": "response.cancel"})
        if not wait:
            return True
        assert queued.completed is not None
        try:
            with self._report_wait_margin("targeted cancel", timeout):
                await asyncio.wait_for(asyncio.shield(queued.completed), timeout)
        except asyncio.TimeoutError as original_timeout:
            await self._escalate(
                "targeted response cancellation timed out", observed=queued
            )
            raise original_timeout
        return True

    async def wait_until_idle(self, timeout: float | None = None) -> None:
        waiter = self._idle.wait()
        if timeout is None:
            await waiter
        else:
            with self._report_wait_margin("wait until idle", timeout):
                await asyncio.wait_for(waiter, timeout)

    async def shutdown(self, reason: str = "response arbiter shut down") -> None:
        """Fail pending work and stop the queue consumer."""

        stale = list(self._cancel_send_tasks)
        self._mark_connection_lost(reason, fail_current_tickets=True)
        worker, self._worker = self._worker, None
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            stale.append(worker)
        if stale:
            await asyncio.gather(*stale, return_exceptions=True)
