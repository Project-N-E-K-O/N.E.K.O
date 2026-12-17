"""Serialize client-initiated realtime responses across their full lifecycle.

Dispatch permission is checked both before and after queue selection. If a
pause lands while an item is being selected, that item is returned to the
queue without consuming any fairness allowance. After resolving a ticket's
``sent`` future, the worker explicitly yields to its waiter before selecting
more work so that an external-turn hand-off can restore a newer pause.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterator

from utils.logger_config import get_module_logger

from ._protocol_capabilities import (
    ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES,
    RealtimeProtocolCapabilities,
    STRICT_REALTIME_PROTOCOL_CAPABILITIES,
    _response_id_text,
)
from ._wire_trace import ARBITER_TRACE_PREFIX, trace_json, trace_now


SendEvent = Callable[[dict[str, Any]], Awaitable[None]]
AbortTransport = Callable[[str], Awaitable[None]]
OnStuckRelease = Callable[[str, "str | None"], Awaitable[None]]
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


class RealtimeResponseArbiter:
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

    # -- decision trace ---------------------------------------------------
    # Every helper below is reached only from inside an ``if self._trace:``
    # guard, reads state without changing it, and swallows its own errors.

    def _trace_decision(self, decision: str, fields: dict[str, Any]) -> None:
        """Emit one ``[arbiter-trace]`` record; tracing never raises."""

        try:
            record: dict[str, Any] = {"t": trace_now(), "decision": decision}
            if self._trace_tag is not None:
                record["cid"] = self._trace_tag
            generation_of = self._trace_generation
            if generation_of is not None:
                try:
                    record["gen"] = generation_of()
                except Exception:
                    # The generation is optional context; a transport that cannot
                    # report it must not cost the rest of the record.
                    pass
            record.update(fields)
            logger.info("%s%s", ARBITER_TRACE_PREFIX, trace_json(record))
        except Exception:
            return

    @staticmethod
    def _trace_owner_fields(owner: _QueuedResponse | None) -> dict[str, Any]:
        if owner is None:
            return {"owner_source": None, "owner_response_id": None}
        return {
            "owner_source": owner.source,
            "owner_response_id": owner.response_id,
            "owner_started": owner.ticket.started.done(),
        }

    def _trace_item_created(
        self,
        event: Any,
        current: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            item = event.get("item") if isinstance(event, dict) else None
            if not isinstance(item, dict):
                item = {}
            self._trace_decision(
                "item_created",
                {
                    "outcome": outcome,
                    "matched": outcome == "matched",
                    "source": current.source if current is not None else None,
                    "expected_item_id": (
                        current.expected_item_id if current is not None else None
                    ),
                    "received_item_id": item.get("id"),
                    "received_role": item.get("role"),
                },
            )
        except Exception:
            return

    def _trace_created(
        self,
        event: Any,
        owner: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "response.id": self._event_response_id(event),
            }
            fields.update(self._trace_owner_fields(owner))
            self._trace_decision("created", fields)
        except Exception:
            return

    def _trace_content_rejection(
        self, owner: _QueuedResponse | None
    ) -> tuple[str, str | None]:
        """Name the first clause of ``notify_response_content``'s refusal.

        Evaluated in the same order as that condition, from plain reads only:
        the two window checks there clear expired deadlines as a side effect,
        so this reads the deadline fields they leave behind instead of calling
        them again.
        """

        if owner is None:
            return (
                "rejected_no_owner",
                "current_pre_create" if self._current is not None else "idle",
            )
        if self._current is not owner:
            return "rejected_no_owner", "owner_not_current"
        if owner.ticket.started.done():
            return "ignored_other", "owner_already_started"
        if not owner.response_send_started:
            return "rejected_not_sent", None
        if owner.interrupted:
            return "ignored_other", "owner_interrupted"
        if owner.server_vad_won_during_response_send:
            return "ignored_other", "server_vad_won_during_send"
        if self._server_vad_response_pending:
            return "ignored_other", "server_vad_pending"
        if self._retired_created_deadline is not None:
            return "ignored_other", "retired_created_window"
        return "ignored_other", "idless_server_response_live"

    def _trace_content(self, event: Any, outcome: str, reason: str | None) -> None:
        """Record a content-start decision, once per distinct refusal.

        A refusal repeats for every delta of a stream, so only its first
        occurrence per (outcome, reason, type, response id, owner) is logged.
        An acceptance happens at most once per owner and is always logged.
        """

        try:
            owner = self._response_owner
            event_type = event.get("type") if isinstance(event, dict) else None
            response_id = self._content_event_response_id(event)
            if outcome != "accepted":
                key = (outcome, reason, event_type, response_id, id(owner))
                if key in self._trace_content_keys:
                    return
                if len(self._trace_content_keys) >= _TRACE_CONTENT_KEY_LIMIT:
                    self._trace_content_keys.clear()
                self._trace_content_keys.add(key)
            fields: dict[str, Any] = {
                "outcome": outcome,
                "reason": reason,
                "event_type": event_type,
                "response_id": response_id,
                "call_id": event.get("call_id") if isinstance(event, dict) else None,
                "route": self._protocol_capabilities.route_key,
            }
            fields.update(self._trace_owner_fields(owner))
            self._trace_decision("content", fields)
        except Exception:
            return

    def _trace_terminal(
        self,
        event: Any,
        owner: _QueuedResponse | None,
        outcome: str,
        owner_was_unannounced: bool,
        extra: dict[str, Any] | None = None,
    ) -> None:
        try:
            payload = event if isinstance(event, dict) else {}
            response = payload.get("response")
            fields: dict[str, Any] = {
                "outcome": outcome,
                "event_type": payload.get("type"),
                "response_id": self._content_event_response_id(payload),
                "response.id": self._event_response_id(payload),
                "status": (
                    response.get("status") if isinstance(response, dict) else None
                ),
                "owner_was_unannounced": owner_was_unannounced,
                "server_response_ids": len(self._server_response_ids),
            }
            fields.update(self._trace_owner_fields(owner))
            if extra:
                fields.update(extra)
            self._trace_decision("terminal", fields)
        except Exception:
            return

    def _trace_error(
        self,
        event_id: str | None,
        target: _QueuedResponse | None,
        outcome: str,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "event_id": event_id,
                "target_source": target.source if target is not None else None,
                "target_response_id": (
                    target.response_id if target is not None else None
                ),
            }
            fields.update(self._trace_owner_fields(self._response_owner))
            self._trace_decision("error", fields)
        except Exception:
            return

    def _trace_escalation(
        self,
        reason: str,
        observed: _QueuedResponse | None,
        outcome: str,
        blocker: str | None = None,
    ) -> None:
        try:
            fields: dict[str, Any] = {
                "outcome": outcome,
                "reason": reason,
                "blocker": blocker,
                "fail_open": self._fail_open,
                "observed_source": observed.source if observed is not None else None,
                "observed_response_id": (
                    observed.response_id if observed is not None else None
                ),
                "current_source": (
                    self._current.source if self._current is not None else None
                ),
            }
            fields.update(self._trace_owner_fields(self._response_owner))
            self._trace_decision("escalate", fields)
        except Exception:
            return

    @property
    def current_source(self) -> str | None:
        return self._current.source if self._current is not None else None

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
        return bool(
            self._response_owner is not None
            or self._server_response_active
            or self._server_vad_response_pending
            or self._server_response_ids
            or self._idless_server_response_live()
        )

    @property
    def is_busy(self) -> bool:
        return (
            self._current is not None
            or self._response_owner is not None
            or self._server_response_active
            or self._server_vad_response_pending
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
                    "server_response_ids": len(self._server_response_ids),
                    "idless_server_response_live": self._idless_server_response_live(),
                },
            )
        if current is None:
            live_server_response = bool(
                self._server_vad_response_pending
                or self._server_response_ids
                or self._idless_server_response_live()
            )
            if not live_server_response:
                return
            await self._send_event({"type": "response.cancel"})
            try:
                with self._report_wait_margin("unowned cancel", timeout):
                    await self.wait_until_idle(timeout)
            except asyncio.TimeoutError as original_timeout:
                await self._escalate(
                    "response cancellation terminal event timed out"
                )
                raise original_timeout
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
            else:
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
        # Deliberately NOT wrapped in `_report_wait_margin`: its only caller
        # with a timeout is `cancel_current`'s unowned branch, which already
        # measures this wait from the outside as "unowned cancel". Wrapping
        # here too would report one wait twice.
        waiter = self._idle.wait()
        if timeout is None:
            await waiter
        else:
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

        item = event.get("item") if isinstance(event, dict) else None
        item_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(item_id, str) or not item_id:
            return True
        if item_id in self._acknowledged_item_ids:
            return False
        self._acknowledged_item_ids[item_id] = None
        while len(self._acknowledged_item_ids) > _ACKNOWLEDGED_ITEM_ID_LIMIT:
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
        self._server_response_ids.pop(response_id, None)
        self._server_response_ids[response_id] = asyncio.get_running_loop().time()
        while len(self._server_response_ids) > _SERVER_RESPONSE_ID_LIMIT:
            del self._server_response_ids[next(iter(self._server_response_ids))]
        self._arm_stale_release_timer()

    def _remember_idless_server_response(self) -> None:
        self._idless_server_response_at = asyncio.get_running_loop().time()
        self._arm_stale_release_timer()

    def _idless_server_response_live(self) -> bool:
        announced_at = self._idless_server_response_at
        if announced_at is None:
            return False
        if (asyncio.get_running_loop().time() - announced_at
                >= self._server_response_max_age):
            self._idless_server_response_at = None
            return False
        return True

    def _retired_created_window_live(self) -> bool:
        deadline = self._retired_created_deadline
        if deadline is None:
            return False
        if asyncio.get_running_loop().time() >= deadline:
            self._retired_created_deadline = None
            return False
        return True

    def _remember_seen_response_id(self, response_id: str | None, *, voice_candidate: bool = False) -> None:
        """Record that this id has been attributed to someone, ever.

        Bounded like the live set, and for the same reason; unlike the live
        set, an entry leaving here is only ever the LRU giving up, never a
        judgement that the response ended.
        """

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
        while len(self._seen_response_ids) > _SEEN_RESPONSE_ID_LIMIT:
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
        if (
            self._server_vad_response_pending
            or self._vad_epoch != queued.adoption.vad_epoch
        ):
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
        logger.info(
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
        self._cancel_server_vad_pending_timer()
        self._server_vad_pending_handle = asyncio.get_running_loop().call_later(
            _SERVER_VAD_RESPONSE_STARTED_TIMEOUT,
            self._server_vad_pending_expired,
        )

    def _server_vad_pending_expired(self) -> None:
        self._server_vad_pending_handle = None
        if not self._server_vad_response_pending:
            return
        self._server_vad_response_pending = False
        # The backstop is a guess, not evidence the automatic response was
        # abandoned: past this point a genuine VAD response.created can still
        # arrive and will land in the unowned bucket. Advancing the epoch is
        # what stops a request that started before this moment from adopting
        # it.
        self._bump_vad_epoch()
        logger.warning(
            "released pending server-VAD response with no response.created "
            "after %.1fs",
            _SERVER_VAD_RESPONSE_STARTED_TIMEOUT,
        )
        if self._response_owner is None:
            self._release_lane_if_clear()

    def _arm_stale_release_timer(self) -> None:
        """(Re)start the timer that re-checks the lane at the next staleness deadline."""

        loop = asyncio.get_running_loop()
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

        if self._server_vad_response_pending:
            # speech_stopped announces an automatic response before its
            # response.created event supplies an id. Keep dispatch closed in
            # that correlation gap; otherwise an explicit response.create can
            # steal the next created event and leave its own ticket unresolved.
            self._server_response_active = True
            self._idle.clear()
            return
        now = asyncio.get_running_loop().time()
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
            logger.warning(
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

        owner = self._response_owner
        response_id = self._event_response_id(event)
        self._server_response_active = True
        self._idle.clear()
        retired_created_live = self._retired_created_window_live()
        if retired_created_live and self._server_vad_response_pending:
            if self._trace:
                self._trace_created(event, owner, "ambiguous_retired_and_vad")
            raise RuntimeError(
                "ambiguous response.created while retired and server-VAD "
                "gates overlap"
            )
        if retired_created_live:
            # The preceding owner ended before its announcement arrived. This
            # is a one-shot quarantine: consume exactly this delayed frame,
            # then clear the gate before a successor can dispatch. Keeping a
            # second retirement window here would swallow a legitimate id-less
            # successor, recreating the ownership failure in the other direction.
            self._retired_created_deadline = None
            self._remember_seen_response_id(response_id)
            logger.info(
                "ignored late response.created %s from a retired owner",
                response_id or "<idless>",
            )
            if self._trace:
                self._trace_created(event, owner, "retired_owner_ignored")
            self._release_lane_if_clear()
            return False
        if self._server_vad_response_pending:
            self._cancel_server_vad_pending_timer()
            self._server_vad_response_pending = False
            self._remember_seen_response_id(response_id, voice_candidate=True)
            if response_id is not None:
                self._remember_server_response_id(response_id)
            else:
                self._remember_idless_server_response()
            # Deliberately NOT offered for adoption. This branch is the one
            # announcement the arbiter positively knows is the provider's own
            # automatic response, so it is the last thing a queued request
            # should be allowed to claim.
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
            logger.info(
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

        if self._retired_created_window_live() or self._server_vad_response_pending:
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
            or self._server_vad_response_pending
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
        logger.info(
            "id-bearing response content confirmed owned response start "
            "(route=%s source=%s)",
            self._protocol_capabilities.route_key,
            owner.source,
        )
        return True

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
        self._server_vad_response_pending = True
        self._unmatched_voice_origins += 1
        self._bump_vad_epoch()
        self._server_response_active = True
        self._idle.clear()
        if arm_timeout:
            self._arm_server_vad_pending_timer()

    def arm_server_vad_response_pending_timeout(self) -> None:
        """Start the missing-created backstop after receive handling resumes."""

        if (
            self._server_vad_response_pending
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

    def notify_response_terminal(self, event: dict[str, Any] | None = None) -> bool:
        """Attribute a terminal and report whether transport may finalize it."""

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
                    logger.info(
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
                    self._server_response_ids.pop(response_id, None)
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
                    self._server_response_ids.pop(response_id, None)
                    if self._trace:
                        self._trace_terminal(
                            event, owner, "orphan_mismatch", owner_was_unannounced
                        )
                    return False
            elif response_id in self._server_response_ids:
                # The owner's response.created carried no id, but this
                # terminal matches a known server-initiated response, so it
                # cannot be the owner's own terminal.
                del self._server_response_ids[response_id]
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
                    asyncio.get_running_loop().time()
                    + _SERVER_VAD_RESPONSE_STARTED_TIMEOUT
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
                and target.server_vad_won_during_response_send
                and not target.item_driven
                and target.response_event.get("type") == "response.create"
                and event_id and event_id == target.response_event.get("event_id")
                and all(item.get("event_id") != event_id for item in target.events_before_response)
                and self._unmatched_voice_origins > sum(self._seen_response_ids.values())
            ):
                self._unmatched_voice_origins -= 1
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

        if not target.ticket.done.done():
            target.ticket.done.set_exception(exc)
        if target.interrupted:
            return
        target.interrupted = True
        target.interrupt_event.set()
        task = asyncio.create_task(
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
        if generation != self._connection_generation:
            # The connection this cancel was aimed at is gone; sending now
            # would cancel an unrelated response on its replacement.
            return
        try:
            await (event_sender or self._send_event)({"type": "response.cancel"})
        except Exception as exc:
            # Delivery is best-effort: if the cancel cannot reach the server,
            # the owner's started/terminal timeout still fail-closes the lane.
            logger.debug(
                "late-error response.cancel send failed: %s", type(exc).__name__
            )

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
        self._idle.set()
        self._fail_queued(exc)

    def reset_connection_state(self) -> None:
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
        self._unmatched_voice_origins = 0
        self._cancel_server_vad_pending_timer()
        self._cancel_stale_release_timer()
        self._server_response_active = False
        self._idle.set()
        if retired_worker is None:
            self._ensure_worker()
        else:
            self._worker = asyncio.create_task(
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
        await asyncio.gather(retired_worker, return_exceptions=True)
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
        while True:
            try:
                queued = self._queue.get_nowait()
            except asyncio.QueueEmpty:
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

        if observed is not None:
            if observed.escalated:
                logger.debug(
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
                logger.debug(
                    "skipping stale escalation for %s (%s): that lifecycle is "
                    "no longer current",
                    observed.source,
                    reason,
                )
                if self._trace:
                    self._trace_escalation(reason, observed, "skipped_stale")
                return
            if (
                observed.terminal is not None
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
                logger.debug(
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
            logger.warning(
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
        if self._server_vad_response_pending:
            # Same shape without an owner: announced by speech_stopped, no id
            # until its response.created arrives.
            return "an announced server-VAD response has no id yet"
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

        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            yield
        finally:
            elapsed = loop.time() - started
            if timeout > 0 and elapsed >= timeout * _WAIT_MARGIN_REPORT_FRACTION:
                logger.info(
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
                    "stuck-release host notification", _STUCK_RELEASE_NOTIFY_TIMEOUT
                ):
                    await asyncio.wait_for(
                        self._on_stuck_release(reason, released_id),
                        _STUCK_RELEASE_NOTIFY_TIMEOUT,
                    )
        except asyncio.TimeoutError:
            logger.warning(
                "stuck-release host notification exceeded %.1fs; opening "
                "the lane anyway",
                _STUCK_RELEASE_NOTIFY_TIMEOUT,
            )
        except Exception as exc_host:
            logger.warning(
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
                logger.warning(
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
                logger.warning(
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
        current = self._current
        owner = self._response_owner
        logger.warning(
            "response arbiter failing closed: %s "
            "(current=%s owner=%s queue_depth=%d server_vad_pending=%s)",
            reason,
            current.source if current is not None else None,
            owner.source if owner is not None else None,
            self._queue.qsize(),
            self._server_vad_response_pending,
        )
        self._mark_connection_lost(reason, fail_current_tickets=False)
        if self._abort_transport is None:
            return
        try:
            await self._abort_transport(reason)
        except Exception as exc:
            logger.debug(
                "response fail-close transport abort also failed: %s",
                type(exc).__name__,
            )

    async def _next_queued(
        self,
    ) -> tuple[_QueuedResponse, tuple[_QueuedResponse, ...]]:
        """Select fairly, deferring bypass accounting until dispatch is allowed."""

        candidates = [await self._queue.get()]
        while True:
            try:
                candidates.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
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
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(
                self._run(), name="realtime-response-arbiter"
            )

    async def _run(self) -> None:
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
                await asyncio.sleep(0)

    async def _wait_for_dispatch_or_interrupt(
        self,
        queued: _QueuedResponse,
    ) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            while (
                not self._can_dispatch(queued)
                and not queued.interrupt_event.is_set()
            ):
                self._dispatch_wakeup.clear()
                dispatch_waiter = asyncio.create_task(self._dispatch_wakeup.wait())
                interrupt_waiter = asyncio.create_task(queued.interrupt_event.wait())
                waiters = (dispatch_waiter, interrupt_waiter)
                try:
                    # Unbounded on purpose: preparation/cancellation owns this
                    # barrier's lifetime, so there is no timeout allowance to
                    # measure. What bounds it is the pause itself
                    # (_arm_pause_expiry), not a deadline here.
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in waiters:
                        if not waiter.done():
                            waiter.cancel()
                    await asyncio.gather(*waiters, return_exceptions=True)
        finally:
            # Nothing has been sent yet at this point, so a request stuck here
            # is invisible to every other record in the system: no provider
            # event, no bounded wait to report, no escalation. This line is the
            # only evidence the lane was held.
            waited = loop.time() - started
            if waited >= _DISPATCH_WAIT_REPORT_SECONDS:
                logger.warning(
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
        if self._idle.is_set() or queued.interrupt_event.is_set():
            return
        idle_waiter = asyncio.create_task(self._idle.wait())
        interrupt_waiter = asyncio.create_task(queued.interrupt_event.wait())
        waiters = (idle_waiter, interrupt_waiter)
        try:
            with self._report_wait_margin(
                "lane availability", queued.response_done_timeout
            ):
                done, _ = await asyncio.wait(
                    waiters,
                    timeout=queued.response_done_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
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
                raise asyncio.TimeoutError("realtime response idle wait timed out")
        finally:
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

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
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RuntimeError("conversation item delete confirmation timed out")
        try:
            # Deliberately NOT wrapped in `_report_wait_margin`: one deadline
            # covers every delete send and the confirmation wait, so a
            # per-call margin would describe a slice of that budget.
            await asyncio.wait_for(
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
        except asyncio.TimeoutError:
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
        pending = [future for future in futures if not future.done()]
        if not pending:
            return
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RuntimeError("conversation item delete confirmation timed out")
        # Deliberately NOT wrapped in `_report_wait_margin`: same shared
        # deadline as the delete sends above, not a fresh per-item bound.
        _done, still_pending = await asyncio.wait(pending, timeout=remaining)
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

        if not self._connection_available:
            raise ConnectionError("realtime connection is unavailable")
        item_ids = self._snapshot_committed_item_ids(queued)
        if item_ids is None:
            raise RuntimeError(
                "committed conversation item ids could not be determined"
            )
        if not item_ids:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _ITEM_DELETE_CONFIRM_TIMEOUT
        generation = self._connection_generation
        futures: list[asyncio.Future[None]] = []
        waiters: list[_ItemDeleteWaiter] = []
        try:
            for item_id in item_ids:
                self._raise_if_delete_connection_lost(generation)
                event_id = f"event_arbiter_{uuid.uuid4().hex}"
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
        self._current = queued
        # The disqualifier arms HERE, not after the waits below. From this
        # instant a server-VAD boundary interrupts this request, so an
        # automatic response announced from here on could be what a later
        # adoption is looking at — including one announced after the 5s
        # missing-created backstop gives up while this request is still
        # parked waiting for the lane.
        queued.adoption.arm_on_selection(self._vad_epoch)
        loop = asyncio.get_running_loop()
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
                await self._worker_send(queued, event)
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
                            await asyncio.wait_for(
                                asyncio.shield(queued.item_ack),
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
                    except asyncio.TimeoutError:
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
                logger.info(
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
                # Same shape as ``_cancel_after_timeout`` below, and for the
                # same reason: with the send outside the try, a transport that
                # refused this cancel raised straight past the escalation, so
                # the connection that had just failed a write was never torn
                # down. ``_worker_send``'s finally has already lowered the
                # in-flight flag by then, which is why the failure has to be
                # remembered rather than re-read.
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
                        await asyncio.wait_for(
                            asyncio.shield(queued.terminal), queued.cancel_timeout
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
                    await asyncio.wait_for(
                        asyncio.shield(queued.ticket.started),
                        queued.response_started_timeout,
                    )
            except asyncio.TimeoutError as started_timeout:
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
                    await asyncio.wait_for(
                        asyncio.shield(queued.terminal), queued.response_done_timeout
                    )
            except asyncio.TimeoutError as done_timeout:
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

    def _yield_to_higher_priority(self, queued: _QueuedResponse) -> bool:
        """Put a pre-created request back if a user turn arrived while paused."""

        try:
            candidate = self._queue.get_nowait()
        except asyncio.QueueEmpty:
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
                await asyncio.wait_for(
                    asyncio.shield(queued.terminal), queued.cancel_timeout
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
