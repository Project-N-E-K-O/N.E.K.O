"""Long-lived originals on disk, one short-lived writer per role."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import sqlite3
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from threading import Event
from typing import Literal
from uuid import uuid4

from main_logic import desk_intent, hobby_life, hobby_motivation, hobby_preview
from main_logic.hobby_ledger import (
    WORK_SECONDS, CoverSample, HobbyLedger, LedgerBusy, PreferenceTarget, VisitWithdrawn, Work,
    known_title, valid_preference,
)

from . import (
    action_confirm, actions, expression, install_work, life_agenda, life_planning, life_surface, work_music,
)
from .life_session import LifeSession

_log = logging.getLogger(__name__)
_HEARTBEAT = 90.0
_BUSY_RETRIES = (1.0, 4.0, 15.0)
_BUSY_CARD = object()
_CHOOSE = {"choose_cover": "cover", "choose_journal": "journal"}
_SHOW = {"show_work", "show_book", *desk_intent.LATEST_WORK, *desk_intent.PAIR_WORK}
_CLOCK_WRITES = {*_CHOOSE, "credit", "visit"}
_AGENDA_WRITES = {*_CLOCK_WRITES, "agenda", "stage"}


class _WriteBusy(Exception):
    """The ledger write did not commit."""


@contextmanager
def _detect_busy(enabled=True):
    """Classify only the write itself. A failed later read must not repeat it."""
    try:
        yield
    except (LedgerBusy, sqlite3.OperationalError) as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xff
        if enabled and (isinstance(exc, LedgerBusy) or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
            raise _WriteBusy from exc
        raise


_StageUpdate = Callable[[HobbyLedger, Work, Callable[[], bool]], bool]


@dataclass(slots=True)
class _StageEdit:
    """The writer records the transaction result before refreshing its read view."""

    expected: Work
    update: _StageUpdate
    committed: bool = False

    def apply(self, ledger: HobbyLedger, *, authorized: Callable[[], bool]) -> bool:
        current = ledger.read()
        # Settlement can change seconds, but a different selection, adoption
        # or budget revision invalidates this request.
        if (current is None or current.complete or current.goal != self.expected.goal
                or getattr(current.budget, "revision", None) != getattr(self.expected.budget, "revision", None)):
            return False
        self.committed = self.update(ledger, current, authorized) is True
        return self.committed


@dataclass(slots=True)
class _Reaction:
    """One controller's explicit response to the selection it actually saw."""

    work: Work = field(repr=False)
    revision: int
    feedback: str | None
    committed: bool = False

    def apply(self, ledger: HobbyLedger, *, today: date, authorized: Callable[[], bool]) -> bool:
        self.committed = hobby_life.react(
            ledger, self.work, self.revision, self.feedback,
            day=today, authorized=authorized,
        )
        return self.committed


@dataclass(slots=True)
class _PreferenceEdit:
    field: str
    value: str | None
    ticket: actions.Ticket
    explicit: bool
    target: CoverSample | None = None
    expected: PreferenceTarget | None = None
    committed: bool = False
    status: str | None = None
    controller: action_confirm.Controller | None = field(default=None, repr=False)

    def current(self, manager) -> bool:
        return self.ticket.current() and (self.controller is None or self.controller.current(manager))

    def needs_confirmation(self) -> bool:
        if self.field != "next_palette" or self.value is None:
            return True
        if self.target:
            return any((self.target.draft, self.target.previous, self.target.requested_title))
        return self.expected != PreferenceTarget(self.field)

    def question(self, language) -> str:
        from utils.locale_text import get_locale_text

        def label(key):
            path = {"cover": "album.cover", "journal": "album.story"}.get(key, "studio." + key)
            return get_locale_text(language, "companionSession." + path, "")

        if self.field != "next_palette":
            key = "prefClear" if self.value is None else "prefSet"
            args = {"field": label(self.field)}
        elif self.target and self.target.requested_title:
            key, args = "coverAndTitle", {"style": label(self.target.requested_title)}
        else:
            key, args = ("nextClear" if self.value is None else "nextSet"), {}
        if self.value:
            args["value"] = label(self.value)
        template = get_locale_text(language, "companionSession.intentConfirm." + key, "")
        return template.format(**args) if all(args.values()) else ""


@dataclass(frozen=True, slots=True)
class _CommittedWithoutView:
    """A committed draft still controls its clock. A committed rest has no draft receipt."""

    work: Work | None


@dataclass(slots=True)
class _PickResult:
    """Only a definite refusal permits a deferred opening to take over."""

    failure: Literal["refused", "unknown"] | None = None


@dataclass(frozen=True)
class _Change:
    command: str
    day: date
    seconds: float = 0
    event_id: str | None = None
    credit_for: tuple[str, int, float] | None = None
    turn: expression.Turn | None = None
    recent: tuple[str, str] | None = None
    disposition: str | None = None
    edit: _StageEdit | _PreferenceEdit | _Reaction | life_agenda.NamingEdit | None = None
    receipt: asyncio.Future | None = None
    authorized: Callable[[], bool] | None = field(default=None, repr=False)
    seat: object | None = field(default=None, repr=False)
    music: work_music.Inspiration | None = field(default=None, repr=False)
    disabled: Callable[[], bool] = field(default=lambda: False, repr=False)
    at: float | None = None
    rest_generation: int | None = None
    pick: _PickResult | None = None

    def card_current(self) -> bool:
        # Turn already scopes a read to this input, chat instance and reload.
        return not self.disabled() and self.turn is not None and self.turn.current()


@dataclass(slots=True)
class _Writer:
    """Only the local file work waits across a same-role handoff."""

    tail: asyncio.Task | None = None
    # If the lock outlasts retirement, keep only uncommitted credit events.
    # Never hold the previous studio, manager, chat, or choice of a new draft.
    handoff: tuple[_Change, ...] = ()


_WRITERS: dict[tuple[Path, str], _Writer] = {}


class Studio:
    """Capture time on the owner loop. Serialize local work and file reads off it."""

    def __init__(self, owner, desk, root: Path, *, today=date.today, wall_time=time.time):
        self.owner = owner
        self.desk = desk
        self.session = LifeSession(owner)
        self._seat = None
        self._off = Event()
        self.identity = root, owner.kernel.role_id
        self._config_manager = getattr(owner.manager, "_config_manager", None)
        self.today = today
        self.wall_time = wall_time
        self._queue = deque()
        self._worker = self._timer = self._retry = None
        self._rest_wake: asyncio.TimerHandle | None = None
        self._rest_key: tuple[int, float] | None = None
        self._rest_retry = False
        self._working = False
        self._visit = None
        # One request to start work can span any number of pending draft picks.
        # Retain only the controller generation and page receipt, never a seat or a clock.
        self._deferred_opening: tuple[int, str] | None = None
        self._opening_result: tuple[str | None, str] | None = None
        self._visit_renewed = False
        self._since = self._deadline = None
        # Draft ID, selection and expected seconds including already queued work.
        # Keep this identity independent of whether we can display a snapshot.
        self._target: tuple[str, int, float] | None = None
        self.last_credit_failure: str | None = None
        self._ledger = None
        self._outcome = "pending"
        self._stage_changed = None
        self._closed = False
        self._withdraw = None
        self._shown: tuple[expression.Turn, CoverSample, action_confirm.Controller | None] | None = None
        self._last = self._read_receipt = self._recent = None
        self.work = self.result = None
        self._prefs = self._skills = self._motivation = None

    @property
    def writing(self) -> bool:
        return self._worker is not None or bool(self._queue)

    @property
    def credit_only(self) -> bool:
        """The queue, including any deferred retry, only credits this selection."""
        if not self._queue or self.work is None or self._closed or self.disabled or not self.owner.current():
            return False
        target = self.work.id, self.work.selection
        return all(job.command == "credit" and job.credit_for is not None
                   and job.credit_for[:2] == target and not job.disabled() for job in self._queue)

    @property
    def disabled(self) -> bool:
        return self._off.is_set() or self._outcome == "off"

    def creation_changed(self, enabled: bool) -> bool:
        """Reconcile this desk with the saved choice and report a local change."""
        if self._closed or (enabled and not self.disabled) or (not enabled and self._off.is_set()):
            return False
        if enabled:
            # During reload the saved choice is already on, but this desk
            # cannot start a visit yet. Leave it paused until reattachment.
            if not self.owner.current():
                return False
            if self._off.is_set():
                self._off = Event()
            if self._outcome == "off":
                self._outcome = "pending"
            if self._in_work():
                self.ensure_work()
            elif life_surface.visible(self):
                # An open window can be in leisure or on a break. Restore its
                # shelf and appointment from disk without beginning a visit.
                self.request_refresh()
        else:
            self._off.set()
            self._opening_result = None
            self._deferred_opening = None
            self._visit = None
            self._clear("off")
            self._start_writer()  # Release pending receipts even after a stalled retry.
        life_planning.refresh(self.owner, source="specialist")
        return True

    @property
    def working(self) -> bool:
        """Work mode can outlive a break, a completed draft or the creation setting."""
        return self._since is not None and self.session.active() and self._in_work()

    def _in_work(self) -> bool:
        return (self._working and not self._closed and not self._off.is_set() and self.owner.current()
                and (self._deadline is None or self.desk.clock() < self._deadline))

    def _leave(self):
        self._seat = None
        self.session.pause()

    def _cancel_rest(self):
        if self._rest_wake is not None:
            self._rest_wake.cancel()
            self._rest_wake = self._rest_key = None
            self._rest_retry = False

    def _rest_deadline(self):
        state = self._motivation and self._motivation[0]
        return state.rest_until if state and state.next == "rest" else None

    def resume_rest(self, *, after_attempt=False):
        """Honor the committed deadline, including after a controller reconnects."""
        deadline = self._rest_deadline()
        if deadline is None or not self._in_work() or self.disabled or self.session.ended():
            return
        if self._visit is not None:
            if self._can_open(self._visit):
                return
            self.withdraw_opening()  # The old controller lost an in-flight wake at reload.
        key = self.owner.reload_generation, deadline
        remaining = deadline - self.wall_time()
        overdue = not 0 < remaining <= hobby_motivation.MAX_REST_SECONDS
        if self._rest_key == key:
            if not overdue or self._rest_retry:
                return
            # The event loop can pause during system sleep. Catch up once on
            # reconnect or refresh, without bypassing a failed visit's backoff.
            after_attempt = False
        self._cancel_rest()
        if overdue:
            # A reattached controller can reclaim the timer while an old
            # selection drains, but must not open work ahead of that choice.
            if not after_attempt and not any(j.command in _CHOOSE for j in self._queue):
                self.ensure_work(rest_generation=key[0])
                return
            # A refused visit or an unchanged, overdue decision must not
            # append another immediate visit to the running writer.
            remaining = _HEARTBEAT
        self._rest_key = key
        self._rest_retry = overdue
        self._rest_wake = asyncio.get_running_loop().call_later(remaining, self._rest_due, key)

    def _rest_due(self, key):
        # A user choice or another visit can replace even an identical deadline.
        if key is not self._rest_key:
            return
        self._cancel_rest()
        if self.owner.reload_generation == key[0]:
            # Check the wall clock again before settling a timer that may
            # have fired early. Only the ordinary visit can start work.
            self.resume_rest()

    def _change(self, command, *, ended_at=None, **kwargs):
        if command in _CHOOSE:
            self._changing_draft()
            kwargs["pick"] = _PickResult()
        # Capture only the desk's own live playback. A queued write must not
        # pick up a different song by the time it acquires the ledger lock.
        seat = at = None
        day = self.today()
        if command in _CLOCK_WRITES and self._in_work():
            self._seat = seat = work_music.seat(self.owner.manager, self._seat)
        # Picking a draft in leisure also settles any elapsed rest, even without a music seat.
        if command in _CHOOSE or command == "visit":
            at = self.wall_time()
        if ended_at is not None:
            # A late timer or a delayed writer cannot shorten a real break.
            # Capture the earned endpoint once, including on role retirement.
            now = self.wall_time()
            at = now - max(0, self.desk.clock() - ended_at)
            day -= date.fromtimestamp(now) - date.fromtimestamp(at)
        music = work_music.capture(self.owner.manager) if seat is not None else None
        return _Change(command, day, seat=seat, music=music, disabled=self._off.is_set, at=at, **kwargs)

    def _elapsed(self, now: float) -> float:
        if self._since is None:
            return 0
        if self._deadline is not None:
            now = min(now, self._deadline)
        return max(0, now - self._since)

    @property
    def _queued_seconds(self) -> float:
        # The writer retains the in-flight interval at the head through retries.
        # Sum only outstanding credits so settled fractions cannot leave a balance.
        return math.fsum(change.seconds for change in self._queue if change.command == "credit")

    def pending_seconds(self) -> float:
        return self._queued_seconds + self._elapsed(self.desk.clock())

    def _submit(self, change: _Change):
        if change.command in _CHOOSE and self._rest_deadline() is not None:
            change = replace(change, rest_generation=self.owner.reload_generation)
        self._queue.append(change)
        self._start_writer()

    def _new_write_waiting(self, boundary: _Change) -> bool:
        # Asking to work again reuses the pending visit instead of appending
        # a duplicate. A subsequent stop must also withdraw that request.
        if self._visit_renewed and self._visit is not None and self._can_open(self._visit):
            return True
        for job in reversed(self._queue):
            if job is boundary:
                break
            if job.disabled() or (job.receipt is not None and job.receipt.done()):
                continue
            if job.credit_for is not None or self._can_open(job) or job.command in _CHOOSE:
                return True
            edit = job.edit
            if (isinstance(edit, _PreferenceEdit) and (edit.explicit or job.receipt is not None)
                    and edit.current(self.owner.manager)):
                return True
        return False

    def _retry_writer(self, attempt: int, recover_through: _Change | None):
        # Unlike a work heartbeat, this never captures time or resumes work.
        if self._closed or attempt >= len(_BUSY_RETRIES):
            return
        if recover_through is not None and not self._new_write_waiting(recover_through):
            return
        self._retry = asyncio.get_running_loop().call_later(
            _BUSY_RETRIES[attempt], self._start_writer, attempt + 1, recover_through,
        )

    def _start_writer(self, attempt: int = 0, recover_through: _Change | None = None):
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        if self._worker is not None or not self._queue:
            return
        if attempt and not self.owner.current():
            if self.owner._attached():
                self._retry_writer(attempt, recover_through)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # An owner can be retired synchronously before aclose drains it.
            return
        writer = _WRITERS.setdefault(self.identity, _Writer())
        self._worker = writer.tail = loop.create_task(
            self._run(writer, writer.tail, attempt, recover_through), name="role-artwork",
        )

    def _accrue(self, until: float):
        if self.session.ended():
            self._stop_clock()
            self._leave()
            return
        seconds = round(self._elapsed(until), 6)
        since, self._since = self._since, None
        if seconds > 0 and self._target is not None:
            draft, selection, previous = self._target
            end = since + min(seconds, max(0, WORK_SECONDS - previous))
            change = self._change("credit", seconds=seconds, event_id=uuid4().hex,
                                  credit_for=self._target, ended_at=end)
            self._target = draft, selection, round(previous + seconds, 6)
            self._submit(change)

    def _stop_clock(self):
        self._target = None
        self._pause_clock()

    def _pause_clock(self):
        self._since = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _confirm_clock(self, change, work: Work | None, *, reenabled=False):
        # Start at confirmation, even if displaying a card takes much longer.
        if change is self._visit:
            self._opening_result = change.event_id, "confirmed"
            self._visit = None
        # Refreshing the view or reloading settings is not a new choice.
        # Honor a rest already committed by the same visit or another window.
        state = self._motivation and self._motivation[0]
        resting = self._outcome == "resting" or (state and state.next == "rest")
        if resting:
            # Keep the selected draft below so a confirmed goal can still
            # target it. Only the studio clock and its live seat are paused.
            self._pause_clock()
            self._leave()
            if (reenabled and change.command != "visit" and state
                    and (state.rest_until is None or state.decision_day < change.day.toordinal())):
                # A legacy settings edit can reopen yesterday's resting desk
                # without sending the normal creation_changed notification.
                self.ensure_work()
            elif change.rest_generation is None:
                self.resume_rest(after_attempt=True)
        else:
            self._cancel_rest()
        if not resting and work is not None and self._in_work():
            # A read can update a seat it already owns, never claim a newly
            # available one. Only a confirmed opt-in or a deliberate switch
            # to a draft can start here. Automatic visits are admitted earlier.
            if not work.complete and (reenabled or change.command in _CHOOSE):
                self.session.start()
            if self.session.active() and not self.session.record(work):
                self._stop_clock()
                self._leave()
                return
        if work is None or work.complete:
            self._stop_clock()
            self._leave()
            return
        key = work.id, work.selection
        if self._target is None or self._target[:2] != key:
            self._stop_clock()
            self._target = (*key, work.seconds)
        elif work.seconds > self._target[2]:
            self._target = (*key, work.seconds)
        self._resume_clock(resolved=change)

    def transition(self, until: float, working: bool, deadline: float | None):
        if self._closed or not self.owner.current():
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        was_working = self._working
        self._accrue(until)
        self._working = working
        self._deadline = deadline
        if not working:
            self._cancel_rest()
            self._opening_result = None
            self._deferred_opening = None
            self._visit = None
            self._leave()
        else:
            self.ensure_work(entering=not was_working)
            if not was_working and self._target and self._visit is not None and self._queued_seconds:
                # A rapid explicit re-entry can continue a confirmed selection
                # while payment for its previous slice is still queued.
                self.session.start()
            self._resume_clock()
        life_surface.changed(self)

    def _waiting_for_pick(self, *, resolved: _Change | None = None) -> bool:
        return any(item is not resolved and item.pick is not None and not item.disabled() for item in self._queue)

    def _deferred_id(self) -> str | None:
        if self._deferred_opening and self._deferred_opening[0] == self.owner.reload_generation:
            return self._deferred_opening[1]
        return None

    def _opening_id(self) -> str | None:
        """The same page receipt identifies the visit before and during a pick."""
        if self._visit is None:
            return self._deferred_id() if self._in_work() else None
        if not self._visit.disabled() and self._can_open(self._visit):
            return self._visit.event_id
        return None

    def _after_pick(self, change: _Change) -> None:
        if change.disabled():
            return
        if change.pick.failure == "refused" and self._in_work() and self._rest_deadline() is None:
            if self._waiting_for_pick():
                return
            # A running clock already owns the draft. Restoring its view
            # needs no work request. Only a deferred opening can start work.
            if self.working:
                if self.work is None:
                    self.request_refresh()
            elif self._deferred_id():
                self.ensure_work()
        # The last pick consumes the receipt even if settling an earlier
        # credit has already restarted the clock without another visit.
        self._deferred_opening = None

    def ensure_work(self, *, entering=False, rest_generation=None):
        # A mode or focus request can outlive the previous creation setting.
        # Let the ordinary writer check it again without duplicating a pending choice.
        if not self._in_work():
            return
        if self._visit is None and self._waiting_for_pick():
            # A pick pauses the clock even when the old draft is visible.
            # Only its outcome tells us whether we still need this opening.
            if rest_generation is None and self._rest_deadline() is None and self._deferred_id() is None:
                self._deferred_opening = self.owner.reload_generation, uuid4().hex
            self._start_writer()
        elif self._visit is None and (entering or self.work is None or not self.session.active()):
            self._cancel_rest()
            self._opening_result = None
            opening = self._deferred_id() if rest_generation is None else None
            self._deferred_opening = None
            self._visit = self._change(
                "visit", event_id=opening or uuid4().hex,
                disposition=self.desk.disposition(), rest_generation=rest_generation,
            )
            self._submit(self._visit)
        elif self._queue:
            self._visit_renewed = self._visit is not None
            self._start_writer()

    @property
    def has_queued_visit(self) -> bool:
        """Only an actual visit requires an explicit work request to restart."""
        return any(job.command == "visit" and not job.disabled() for job in self._queue)

    @property
    def has_pending_opening(self) -> bool:
        """Mode controls also apply while a pick holds the opening receipt."""
        return self._opening_id() is not None or self.has_queued_visit

    @property
    def selection_pending(self) -> bool:
        """Either operation can leave a temporarily hidden draft behind."""
        return self.has_queued_visit or self._waiting_for_pick()

    def only_stop_cleanup(self, *, opening: str | None = None) -> bool:
        """A stop receipt covers the mode and earned time, never the result of a manual pick."""
        if (self._visit is not None or self._deferred_id() is not None
                or self._since is not None or self._queued_seconds):
            return False
        # The page checked the opening before stopping. A pick can settle
        # separately in leisure, but can no longer restart this work session.
        stopped_pick = not self._in_work() and any(job.pick is not None for job in self._queue)
        if opening is not None and not stopped_pick and not any(
            job.command == "visit" and job.event_id == opening for job in self._queue
        ):
            return False
        return all(job.command in ("visit", "refresh") or (stopped_pick and job.pick is not None)
                   for job in self._queue)

    @property
    def active_opening(self) -> str | None:
        """Only a live opening, never a withdrawn visit or a scheduled retry."""
        if self._worker is None:
            return None
        opening = self._opening_id()
        if opening is None or self._visit is None:
            return opening
        # A quick stop and restart leaves withdrawn visits ahead of this one.
        for item in self._queue:
            if item is self._visit:
                return opening
            if item.command != "visit":
                break
        return None

    def same_completed_opening(self, opening: str | None) -> bool:
        """The visit remains the same while its earned time is being saved."""
        return bool(opening and self._opening_result and self._opening_result[0] == opening
                    and self._in_work())

    def can_stop_opening(self, opening: str | None) -> bool:
        """A stop may cross either terminal result of this visit, never a queued retry."""
        return not self.writing and self.same_completed_opening(opening)

    def confirmed_opening(self, opening: str | None) -> bool:
        return self._opening_result == (opening, "confirmed") and self.can_stop_opening(opening)

    def opening_status(self, opening: str | None) -> str | None:
        """Only follow the visit this page acknowledged. An intentional rest is not a failure."""
        if not opening or not self._in_work() or self.working:
            return None
        if self._opening_id() == opening:
            # The queue survives an exhausted retry, but no writer will wake on its own.
            return "pending" if self._worker is not None or self._retry is not None else "failed"
        return "failed" if self._opening_result == (opening, "failed") else None

    def withdraw_opening(self) -> None:
        """Invalidate a queued visit without discarding previously earned time."""
        self._deferred_opening = None
        if self._visit is not None:
            self._visit = None
            if self._since is None:
                self._leave()

    def _resume_clock(self, *, resolved: _Change | None = None):
        # Pause while a selection is unresolved. Preserve the last confirmed
        # target in case the write is refused before changing the draft.
        if self._waiting_for_pick(resolved=resolved):
            self._pause_clock()
            return
        # A readable snapshot and work mode alone cannot grant a seat.
        if (not self._in_work() or not self.session.active() or self._target is None or self._target[2] >= WORK_SECONDS
                or (self._visit is not None and not self._queued_seconds)):
            return
        if self._since is None:
            self._since = self.desk.clock()
        self._arm()

    def _can_open(self, change):
        return (change is self._visit and self._in_work()
                and (change.rest_generation is None or change.rest_generation == self.owner.reload_generation))

    def _arm(self):
        if self._since is None or self._closed or self._timer is not None:
            return
        if self._deadline is None or self._since + _HEARTBEAT < self._deadline:
            self._timer = asyncio.get_running_loop().call_later(_HEARTBEAT, self._save)

    def _save(self):
        self._timer = None
        if self._closed or self._since is None:
            return
        if not self.owner.current():
            # A temporary reload can span a save tick. Keep the normal cadence
            # without starting a write or extending a timed work interval.
            if self.owner._attached() and (self._deadline is None or self.desk.clock() < self._deadline):
                self._arm()
            return
        self._checkpoint()

    def _checkpoint(self):
        """Queue elapsed work now, keeping any scheduled save at its original time."""
        if self._since is None:
            return
        now = self.desk.clock()
        self._accrue(now)
        self._resume_clock()

    def _offer_preference(self, change):
        """The click is turn-bound. An accepted write can queue behind accrued time."""
        edit = change.edit

        def current():
            return (not self._closed and not change.disabled() and self.desk.mode != "game" and change.turn.current()
                    and edit.ticket.current())

        async def apply():
            if not current() or not edit.ticket.claim():
                return False
            receipt = asyncio.get_running_loop().create_future()
            edit.status = None
            try:
                self._submit(replace(change, receipt=receipt))
                # A stalled credit queue must not leave a confirmation open
                # indefinitely. An expired receipt cannot be replayed.
                async with asyncio.timeout(sum(_BUSY_RETRIES) + 8):
                    return await receipt
            finally:
                edit.ticket.finish("done" if edit.committed else "failed")

        language = getattr(self.owner.manager, "user_language", None)
        edit.controller = action_confirm.Controller(self.owner.manager)
        edit.status = "pending" if action_confirm.offer(
            self.owner, edit.question(language), apply, current=current, controller=edit.controller,
        ) else "not_applied"

    def prepare(self, turn, *, local_card=False):
        if self._closed or not turn.current() or not turn.can_read_advice:
            return None
        if self._last == turn.revision:
            return None
        typed = turn.source == "text"
        sample = None
        if typed and self._shown is not None:
            shown, cover, controller = self._shown
            if shown.immediately_precedes(turn) and (controller is None or controller.current(self.owner.manager)):
                sample = cover
        command, scope = desk_intent.decode(turn.text, shown_cover=sample is not None)
        # A transcript with a reader may only recall verified finished editions.
        if not typed and not (command == "read" and scope):
            return None
        self._last, self._read_receipt = turn.revision, None
        self.end_reference()
        if command in _SHOW:
            # Only the typed dispatcher has checked for mixed media. Ordinary
            # expression readers must never schedule a second, local reply.
            if not local_card:
                return None
            self._read_receipt = asyncio.get_running_loop().create_future()
        elif command not in desk_intent.STUDIO_INTENTS and command != "read":
            return None
        self._recent = None
        # Classify the exact write once. Never reinterpret user text after approval.
        preference = desk_intent.PREFERENCE_INTENTS.get(command)
        target = None
        if command in ("next_clear", "clear_next_cover"):
            preference = ("next_palette", None)
        elif command.startswith("next_"):
            preference = ("next_palette", command.removeprefix("next_"))
        elif command == "reuse_cover" or command in desk_intent.COVER_FEEDBACK:
            target = sample
            if target and command in desk_intent.COVER_FEEDBACK:
                target = target.next_color(*desk_intent.COVER_FEEDBACK[command])
            if not target:
                return lambda: '{"studio":"not_applied"}'
            preference = ("next_palette", target.chosen)
        edit = None
        if preference:
            ticket = actions.capture(self.owner.manager, "studio.preference", scope="session")
            # decode() has already required an exact registered slash command.
            # Keep its direct behavior without relaxing checks on ordinary text.
            explicit = turn.text.strip(" ").startswith("/neko ")
            edit = _PreferenceEdit(*preference, ticket, explicit, target)
        # A pending confirmation retains the exact operation and a turn boundary only.
        change = self._change(command, turn=replace(turn, text="") if edit else turn, edit=edit,
                              receipt=self._read_receipt, recent=scope)
        self._submit(change)

        def read():
            if not turn.current() or self._closed:
                return None
            if change.pick and change.pick.failure:
                return '{"studio":"unavailable"}'
            active = self._worker is not None or self._retry is not None
            if scope:
                if not typed and self._recent is None:
                    return None
                status = "pending" if active else "unavailable"
                facts = {"completed_works": self._recent or {"status": status}}
                return json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
            if self._queue and not active:
                # Retry budget exhausted. Do not present an old choice or palette
                # as the result of a pending request. A new command can wake it.
                return '{"studio":"unavailable"}'
            if edit and edit.status:
                if edit.status == "pending" and not action_confirm.pending(self.owner):
                    return '{"studio":"not_applied"}'
                return json.dumps({"studio": edit.status}, separators=(",", ":"))
            facts = {"studio": "pending" if active else self._outcome}
            if self.work and known_title(self.work.kind, self.work.title):
                facts.update(kind=self.work.kind, title=self.work.title,
                             stage=self.work.stage, complete=self.work.complete)
            if command == "hobby_book" and self._skills:
                facts["book"] = {kind: dict(completed=row.completed, level=row.level)
                                 for kind, row in self._skills.items()}
            if command == "hobby_preferences" and self._prefs is not None:
                facts["preferences"] = {key: value for key, value in self._prefs.items()
                                        if valid_preference(key, value)}
            return json.dumps(facts, ensure_ascii=False, separators=(",", ":"))

        return read

    def settled_draft(self) -> Work | None:
        """Only use a published snapshot while its two adoption records are current."""
        if self._closed or self.writing or self._stage_changed is None or self._stage_changed():
            return None
        return self.work

    def settled_agenda(self, *, allow_credit: bool = False, allow_visit: bool = False) -> life_agenda.Agenda | None:
        """Both drafts and the commitment belong to the same ledger snapshot.

        An existing review can survive credit or an automatic visit until the
        ledger publishes its selection. New reads and display wait for that
        commit, then revalidate the actual drafts and appointment.
        """
        if (self._closed or not self.owner.current() or self.work is None
                or self._stage_changed is None or self._stage_changed()
                or any(job.command in _AGENDA_WRITES
                       and not (allow_credit and job.command == "credit")
                       and not (allow_visit and job.command == "visit" and job is self._visit and not job.disabled())
                       for job in self._queue)):
            return None
        return self.work.agenda

    def retrying_visit(self, selection: tuple[str, int]) -> bool:
        """A busy visit can hide the draft without having committed a switch."""
        visit = self._visit
        return bool(
            self.work is None and self._outcome == "pending" and self._target
            and self._target[:2] == selection and self._stage_changed and not self._stage_changed()
            and visit is not None and not visit.disabled() and self._can_open(visit)
            and len(self._queue) == 1 and self._queue[0] is visit
            and (self._retry is not None or self._worker is not None)
        )

    def request_refresh(self) -> bool:
        """Queue one read of existing work. Completion publishes the new snapshot."""
        if self._closed or not self.owner.current():
            return False
        if not any(item.command == "refresh" and not item.disabled() for item in self._queue):
            self._submit(self._change("refresh"))
        return True

    def settled_motivation(self, *, allow_credit=False) -> dict | None:
        """Only the last committed local view. A UI read cannot change the day's decision."""
        if (self._closed or self.disabled or not self.owner.current() or not self._motivation
                or self.writing and not (allow_credit and self.credit_only)):
            return None
        state, entry, resumable = self._motivation
        if (entry and entry.work_id) != (self.work and self.work.id):
            return None
        return dict(
            work_id=entry and entry.work_id, feedback=entry and entry.feedback,
            revision=entry.revision if entry and not entry.rested else None,
            mood=state.mood_on(self.today()), energy=state.energy,
            decision=state.decision, next=state.next, reason=state.reason,
            resumable=resumable,
        )

    async def reconsider(self, feedback: str | None, *, authorized: Callable[[], bool]) -> bool:
        """Feedback influences a later visit. It never switches a draft or starts a timer."""
        view = self.settled_motivation()
        if (not view or self.work is None or view["revision"] is None or not authorized()
                or feedback not in ("encourage", "redirect", None) or feedback == view["feedback"]):
            return False
        edit = _Reaction(self.work, view["revision"], feedback)
        self._checkpoint()
        receipt = asyncio.get_running_loop().create_future()
        self._submit(self._change("feedback", edit=edit, authorized=authorized, receipt=receipt))
        return await receipt

    async def refresh(self) -> bool:
        """Read an existing ledger behind earlier writes. Never create a draft on connect."""
        if not self.request_refresh():
            return False
        await self.settle()
        return self.owner.current() and self.settled_draft() is not None

    def _changing_draft(self):
        # A pick suspends the same opening, whereas an explicit stop cancels it.
        if self._visit is not None:
            visit = self._visit
            defer = (visit.rest_generation is None and self._can_open(visit)
                     and self._since is None and self._rest_deadline() is None)
            self.withdraw_opening()
            if defer:
                self._deferred_opening = self.owner.reload_generation, visit.event_id
        self._cancel_rest()
        self._opening_result = None
        self._accrue(self.desk.clock())
        self._pause_clock()

    async def choose(self, kind: str, *, authorized: Callable[[], bool]) -> bool:
        """Use the typed selection transaction for a controller's explicit button click."""
        if (self._closed or not self.owner.current() or kind not in _CHOOSE.values()
                or self._off.is_set() or not authorized()):
            return False
        receipt = asyncio.get_running_loop().create_future()
        self._submit(self._change("choose_" + kind, authorized=authorized, receipt=receipt))
        return await receipt

    async def update_agenda(self, edit: life_agenda.NamingEdit, *, authorized: Callable[[], bool]) -> bool:
        """Order the naming decision after work already earned by the current draft."""
        if (self._closed or not self.owner.current() or not isinstance(edit, life_agenda.NamingEdit)
                or edit.committed or not authorized()):
            return False
        self._checkpoint()
        receipt = asyncio.get_running_loop().create_future()
        self._submit(self._change("agenda", edit=edit, authorized=authorized, receipt=receipt))
        return await receipt

    async def try_local_read(self, text: str) -> bool:
        """Let the role's local dispatcher consume explicit reads without a timer."""
        return await try_local_read(self.owner, text)

    async def update_stage(self, expected: Work, update: _StageUpdate) -> bool:
        """Run a confirmed change behind accrued work, then publish the committed snapshot."""
        if self._closed or not self.owner.current() or expected is None or not expected.goal:
            return False
        # Enqueue both operations before yielding. Time spent awaiting the
        # writer belongs to the next slice, never to the previous allocation.
        self._checkpoint()
        receipt = asyncio.get_running_loop().create_future()
        self._submit(self._change("stage", edit=_StageEdit(expected, update), receipt=receipt))
        return await receipt

    def _apply(self, change, *, still_active=None):
        """Single writer. Only the ledger chooses, renders and advances the active draft."""
        command = change.command
        preference = change.edit if isinstance(change.edit, _PreferenceEdit) else None
        if preference and not preference.explicit and change.receipt is None:
            # Read the actual slot before offering a question. A cover sample
            # already binds its source, prior choice, draft and title.
            if not preference.target:
                probe = self._ledger or HobbyLedger(*self.identity, create=False, config_manager=self._config_manager)
                preference.expected = probe.preference_target(preference.field)
            if preference.needs_confirmation():
                return preference
        if self._ledger is None:
            creating = command in _CHOOSE or command == "visit" or (
                preference is not None and preference.value is not None and preference.target is None
            )
            with _detect_busy(command in _CLOCK_WRITES):
                ledger = HobbyLedger(*self.identity, create=creating, config_manager=self._config_manager)
            if not creating and not ledger.path.exists():
                if command == "hobby_preferences" or preference is not None:
                    return None, None, {}, None, "not_applied" if preference else "ready", None, None
                return None
            self._ledger = ledger
        ledger = self._ledger
        committed = None
        outcome = "ready"

        def authorized():
            return (not self._closed and self.owner.current() and not change.disabled()
                    and (change.receipt is None or not change.receipt.done())
                    and (change.authorized is None or change.authorized()))

        def music():
            # The ledger calls this only at a new, still undecorated stage,
            # after obtaining the write lock. Never reuse a prior seat.
            if change.seat is not None and change.seat is self._seat and self._in_work():
                return work_music.category(self.owner.manager, change.music)
            return None

        if command == "stage":
            if not isinstance(change.edit, _StageEdit) or not change.edit.apply(ledger, authorized=authorized):
                outcome = "not_applied"
        elif command in ("agenda", "feedback"):
            try:
                with _detect_busy():
                    applied = change.edit.apply(ledger, today=self.today(), authorized=authorized)
            except _WriteBusy:
                # Never replay a click. Read the current selection below so
                # the user can retry against the latest settled view.
                applied = False
            if not applied:
                outcome = "not_applied"
        elif command in _CHOOSE or command == "visit":
            with _detect_busy():
                committed = ledger.visit(
                    change.day, choice=_CHOOSE.get(command), disposition=change.disposition,
                    seat=change.seat, music=music, life=True, at=change.at,
                    authorized=(lambda: self._can_open(change) and still_active()) if command == "visit" else authorized,
                )
                if committed is None:
                    if command != "visit":
                        return None
                    outcome = "resting"
        elif command == "credit":
            if change.credit_for is not None:
                work_id, selection, previous = change.credit_for
                with _detect_busy():
                    committed, _ = ledger.advance_interval(
                        work_id, selection=selection, previous_seconds=previous,
                        seconds=min(change.seconds, WORK_SECONDS), credit_day=change.day, event_id=change.event_id,
                        seat=change.seat, music=music, life=True, at=change.at,
                    )
                if committed is None:
                    return None
        elif preference is not None:
            preference.committed = ledger.prefer(
                preference.field, preference.value, cover_target=preference.target, expected=preference.expected,
                authorized=lambda: not change.disabled() and not self._closed and preference.current(self.owner.manager),
            ) is True
            if not preference.committed:
                outcome = "not_applied"
        # The write transaction has ended. A read failure here must never
        # replay its event or undo a confirmed selection or completion.
        try:
            changed = ledger.watch_stage_budget()
            work, skills, prefs, _, motivation = ledger.snapshot(
                include_draft=True, include_stage_result=True, include_life=True,
            )
            if outcome == "resting" and motivation is None:
                # A partial snapshot has the draft but not the new deadline.
                return _CommittedWithoutView(None)
            return work, skills, prefs, ledger.latest_stage_result(), outcome, changed, motivation
        except Exception:
            if committed is None and outcome != "resting":
                raise
            return _CommittedWithoutView(committed)

    def card(self, command: str):
        """Use the same local originals for explicit window opens and typed requests."""
        if command not in _SHOW or self._closed or not self.owner.current():
            return [], None
        return self._card(command)

    def end_reference(self):
        """A new explicit desk action ends the previous cover's feedback window."""
        self._shown = None

    def defer_end_reference(self) -> Callable[[int], None]:
        """A successful album read supersedes only earlier cover requests."""
        shown = self._shown

        def end(chat_through: int) -> None:
            current = self._shown
            if current is None:
                return
            # Panel receipts share the page lock. Chat can overtake an album
            # before it acquires that lock, even finishing the entire render.
            turn, _, controller = current
            if controller is None:
                if turn.revision <= chat_through:
                    self.end_reference()
            elif current is shown:
                self.end_reference()

        return end

    def opened(self, turn, sample, *, controller=None):
        """Retain a text-free feedback anchor only after the host reports success."""
        if (self._closed or turn.owner is not self.owner or not turn.current()
                or (controller is not None and not controller.current(self.owner.manager))):
            return
        # Window opens are already text-free. Preserve their original session
        # boundary even if the receipt arrives after a chat has ended.
        shown = turn if not turn.text else replace(turn, text="")
        self._shown = (shown, sample, controller) if sample is not None else None

    def _card(self, command: str):
        if command == "show_book":
            return _album_card(getattr(self.owner.manager, "user_language", None), self.identity, False), None
        if command in desk_intent.PAIR_WORK:
            works = hobby_preview.read_completed_pair(self.identity, desk_intent.PAIR_WORK[command])
        elif command in desk_intent.LATEST_WORK:
            one = hobby_preview.read_latest_completed(self.identity, desk_intent.LATEST_WORK[command])
            works = (one,) if one else ()
        else:
            works = hobby_preview.read_works(HobbyLedger(*self.identity, create=False).path)
        sample = None
        if len(works) == 1 and works[0].kind == "cover" and works[0].complete:
            latest = hobby_preview.read_latest_completed(self.identity, "cover")
            if latest and (latest.id, latest.content) == (works[0].id, works[0].content):
                sample = latest.sample
        return [block for piece in works for block in blocks(piece.kind, piece.title, piece.content)], sample

    def _unavailable(self, command):
        from utils.locale_text import get_locale_text

        key = {"latest_cover": "chat.noCompletedCover",
               "latest_journal": "chat.noCompletedJournal"}.get(command, "chat.workReadUnavailable")
        if command in desk_intent.PAIR_WORK:
            key = "companionSession.album.needPair"
        language = getattr(self.owner.manager, "user_language", None)
        text = get_locale_text(language, key, "The artwork is unavailable.")
        return [{"type": "text", "plain_text": True, "text": text}]

    async def _perform(self, change):
        if isinstance(change.edit, _StageEdit):
            # A failed refresh does not invalidate the settled draft, and
            # a stale edit must not clear a successor's current view.
            expected = change.edit.expected
            if self._target is None or self._target[:2] != (expected.id, expected.selection):
                return
        if (change.credit_for is not None and self._target is not None
                and change.credit_for[:2] != self._target[:2]):
            # A newer selection was already confirmed. An obsolete interval
            # cannot pay that selection or clear its active clock.
            return
        enabled = await install_work.selected("hobbies")
        if change.disabled():
            return
        local = change.command in _SHOW
        if enabled is None:
            # No write has started. Keep an earned interval bound to its
            # original selection until the queue can recheck the setting.
            if change.credit_for is not None:
                raise _WriteBusy
            self._write_failed(change, refused=True)
            if local and not change.receipt.done():
                change.receipt.set_result(_BUSY_CARD)
            return
        if enabled is False:
            # The desk can stay in work mode while its studio is switched off.
            # Discard the open slice, never the progress already on disk.
            self._clear("off")
            return
        # A legacy settings editor can change the feature without a live
        # notification. Resume only on a confirmed off -> on transition.
        reenabled = self.disabled
        if isinstance(change.edit, _PreferenceEdit):
            if (self._closed or not change.edit.ticket.current()
                    or (change.receipt is not None and change.receipt.done())
                    or (change.edit.explicit and not change.edit.ticket.claim())):
                change.edit.status = "not_applied"
                return
        # The user can leave work or pick a different draft during the settings read.
        if change.command == "visit":
            if not self._can_open(change):
                return
            if not self.session.start():
                self._write_failed(change, refused=True)
                return
        if change.recent:
            # Compare actual completed editions. A visible draft, a saved preference
            # and an unconsumed next colour are not evidence of a past edition.
            if change.card_current():
                try:
                    facts = await asyncio.to_thread(hobby_preview.read_progress, self.identity, recent=change.recent)
                except ValueError:
                    facts = {"status": "unavailable"}
                if change.card_current():
                    self._recent = facts
            return
        if local and not change.receipt.done():
            # The original is now a local job. Never also forward this request
            # to the primary conversation, even if no matching edition exists.
            change.receipt.set_result(True)
        try:
            try:
                if change.command == "visit":
                    with self.session.watch_visit() as still_active:
                        state = await asyncio.to_thread(self._apply, change, still_active=still_active)
                else:
                    state = await asyncio.to_thread(self._apply, change)
            finally:
                if isinstance(change.edit, _PreferenceEdit) and change.edit.explicit:
                    change.edit.ticket.finish("done" if change.edit.committed else "failed")
            if change.disabled():
                return
            if (change.command in _CHOOSE and state is not None and change.receipt is not None
                    and not change.receipt.done()):
                # The ledger selection committed even if its subsequent snapshot failed.
                change.receipt.set_result(True)
            if isinstance(state, _PreferenceEdit):
                self._offer_preference(change)
                return
            if isinstance(state, _CommittedWithoutView):
                self._clear("unavailable", keep_clock=True)
                if state.work is None and self._can_open(change) and not self.session.ended():
                    # Recover the committed deadline once, never replay its visit.
                    self.request_refresh()
                self._confirm_clock(change, state.work, reenabled=reenabled)
                return
            if state is None:
                self._write_failed(change)
            else:
                (self.work, self._skills, self._prefs, self.result, self._outcome,
                 self._stage_changed, self._motivation) = state
                self._confirm_clock(change, self.work, reenabled=reenabled)
            if not local or self._closed or not change.card_current():
                return
            if state is None and change.command != "show_book":
                parts, sample = [], None
            else:
                parts, sample = await asyncio.to_thread(self.card, change.command)
            if not parts and not change.disabled():
                self._outcome = "no_matching_original"
                parts = await asyncio.to_thread(self._unavailable, change.command)
        except _WriteBusy:
            if change.command not in _CHOOSE:
                raise
            # A failed manual edit must never be replayed as a new choice.
            self._write_failed(change, refused=True)
            return
        except (OSError, sqlite3.Error, ValueError):
            if not local:
                raise
            self._clear("unavailable", keep_clock=True)
            parts, sample = await asyncio.to_thread(self._unavailable, None), None
        if change.card_current():
            sent = await self.owner.manager.render_chat_blocks(
                parts, request_id="hobby:" + uuid4().hex, source="system", source_name="N.E.K.O.",
            )
            if sent is False and not self._closed and change.card_current():
                # The local command stays consumed. Report failure once without
                # resending the original or making it a reference for feedback.
                notice, = await asyncio.to_thread(self._unavailable, None)
                if not self._closed and change.card_current():
                    await self.owner.manager.send_status(notice["text"])
                return
            if sent and sample is not None and change.turn is not None and change.card_current():
                # The server sent this cover. The client does not acknowledge rendering.
                # Retain only a text-free anchor for the next input.
                self.opened(change.turn, sample)

    def _write_failed(self, change, *, refused=False):
        if change.disabled():
            return
        # A later snapshot describes the desk, never the result of this command.
        if isinstance(change.edit, _PreferenceEdit) and not change.edit.committed:
            change.edit.status = "unavailable"
        if change.pick is not None:
            change.pick.failure = "refused" if refused else "unknown"
        if change.credit_for is not None:
            # A successful reread can restore the draft, not the missing interval.
            self.last_credit_failure = change.event_id
        if change is self._visit:
            self._opening_result = change.event_id, "failed"
        elif change.pick is not None and not refused and (opening := self._deferred_id()):
            # An uncertain write cannot be replayed. Finish the original page receipt.
            self._opening_result = opening, "failed"
        refused_pick = refused and change.pick is not None
        if refused and change.rest_generation is not None:
            # Nothing committed. Keep the resting work and its decision,
            # never a refused user selection or an assumed new clock.
            self._outcome = "unavailable"
            return
        # Preferences, stage edits and views cannot replace the running draft.
        # A selection known not to have committed can resume the previous one
        # from this instant, never including the unconfirmed wait.
        self._clear("unavailable", keep_clock=refused_pick or change.command not in _CLOCK_WRITES)
        if refused_pick:
            self._resume_clock(resolved=change)

    def _clear(self, status, *, keep_clock=False):
        self._cancel_rest()
        if not keep_clock:
            self._stop_clock()
            self._leave()
        self._outcome = status
        self.work = self.result = self._skills = self._prefs = self._shown = None
        self._ledger = self._recent = self._motivation = None

    def _defer_write(self, writer):
        # A busy writer must not keep a card or a stage confirmation waiting.
        for change in self._queue:
            if isinstance(change.edit, _PreferenceEdit) and not self._closed:
                continue  # An approved edit has its own bounded wait for the actual write.
            if change.receipt is not None and not change.receipt.done():
                change.receipt.set_result(_BUSY_CARD if change.command in _SHOW else False)
        if not self._closed or self._queue[0].command != "credit":
            return
        # Every interval was already bound when it was earned. Never replay
        # a visit, an uncommitted choice, or an old delivery callback.
        writer.handoff = tuple(replace(change, seat=None, music=None)
                               for change in self._queue if change.command == "credit")
        self._queue.clear()

    def _recover_view(self, change, generation, was_resting):
        """Restore a lost snapshot once, without replaying a write or its receipt."""
        if change.disabled() or generation != self.owner.reload_generation or change.command == "refresh":
            return
        if change.rest_generation is not None and self._rest_deadline() is not None:
            self.resume_rest(after_attempt=True)
            return
        # A pending opening already owns the next snapshot. A redundant read
        # behind it could discard the deadline it just recovered.
        if (self._motivation is not None or self._outcome != "unavailable"
                or self._visit is not None or self.session.ended()):
            return
        lost_rest = (was_resting or change.rest_generation is not None) and self._in_work() and not self.working
        if lost_rest or (isinstance(change.edit, _PreferenceEdit) and life_surface.visible(self)):
            self.request_refresh()

    async def _run(self, writer, prior, attempt, recover_through: _Change | None):
        refresh = False
        agenda_changed = False
        try:
            if prior is not None:
                await asyncio.shield(prior)
            if writer.handoff:
                self._queue.extendleft(reversed(writer.handoff))
                writer.handoff = ()
            while self._queue:
                change = self._queue[0]
                generation = change.rest_generation
                if generation is None:
                    generation = self.owner.reload_generation
                was_resting = self._rest_deadline() is not None
                try:
                    if not change.disabled() and (change.receipt is None or not (change.receipt.done() or self._closed)):
                        await self._perform(change)
                        refresh |= change.recent is None
                        agenda_changed |= change.command in _AGENDA_WRITES
                    elif change.pick is not None:
                        # A receipt can already have failed behind a busy credit.
                        # This pick never entered the ledger, so it cannot replace the draft.
                        change.pick.failure = "refused"
                except VisitWithdrawn:
                    # The transaction rolled back. A separate request to work
                    # may still own the opening even though the pick is gone.
                    if change.pick is not None:
                        change.pick.failure = "refused"
                except _WriteBusy:
                    if not change.disabled() and (change.command != "visit" or self._can_open(change)):
                        if change.command == "visit" and change.rest_generation is None:
                            self._clear("pending", keep_clock=True)
                        self._defer_write(writer)
                        self._retry_writer(attempt, recover_through)
                        if self._retry is None and change.rest_generation is not None:
                            # No earned interval belongs to an automatic wake.
                            # Retire it and reconsider with a fresh timestamp later.
                            self._write_failed(change, refused=True)
                        else:
                            if change.command == "visit" and self._retry is None and self._since is None:
                                self.session.pause()
                            break
                except (OSError, sqlite3.Error, ValueError, LedgerBusy):
                    self._write_failed(change)
                except Exception:
                    self._write_failed(change)
                    _log.warning("Local artwork unavailable")
                self._queue.popleft()
                # An old save completing does not replenish the new work's budget.
                if recover_through is None:
                    attempt = 0
                elif change is recover_through:
                    recover_through = None
                # Cancellation can also precede _perform. The selection was
                # already paused when enqueued. Only the confirmed draft may
                # restart, and only from the instant this choice is resolved.
                if change.pick is not None:
                    if self._since is None:
                        self._resume_clock()
                    self._after_pick(change)
                if change is self._visit:
                    self._visit = None
                    if self._since is None:
                        self._leave()
                self._recover_view(change, generation, was_resting)
                if change.receipt is not None and not change.receipt.done():
                    change.receipt.set_result(change.edit is not None and change.edit.committed)
        finally:
            if writer.tail is self._worker:
                writer.tail = None
                if not writer.handoff:
                    del _WRITERS[self.identity]
            self._worker = None
        if not self._closed and self.owner.current():
            life_surface.changed(self)
            if agenda_changed:
                life_planning.refresh(self.owner, source="specialist")
        if refresh and self.work and self.work.goal and self.owner.current():
            install_work.observe_stage(self.owner, "specialist")

    def resume_stalled_save(self):
        """Give an exhausted queue one attempt on a fresh controller request."""
        if self._queue and self._worker is None and self._retry is None and not self._closed and self.owner.current():
            self._visit_renewed = False
            self._start_writer(recover_through=self._queue[-1])

    async def wait_active_save(self):
        """Join only the current writer. Never start a stalled or exhausted retry."""
        if self._worker is not None:
            await asyncio.shield(self._worker)

    async def settle(self):
        self._start_writer()
        while self._worker is not None:
            await asyncio.shield(self._worker)

    def revoke(self):
        if self._closed:
            return
        self._closed = True
        self._cancel_rest()
        self._withdraw()
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._accrue(self.desk.clock())
        self._seat = None
        self.session.revoke()
        life_surface.changed(self)
        self._start_writer()

    async def aclose(self):
        await self.settle()


async def try_local_read(owner, text: str) -> bool:
    """Consume only a whole, explicit typed request for a local system card."""
    if owner is None or not owner.current() or desk_intent.parse(text) not in _SHOW:
        return False
    studio = owner.component("life")
    if studio is None or studio._closed:
        return False
    turn = expression.Turn(owner, text, "text", owner.input_revision)
    # Retried dispatches for this input observe one job and one acceptance.
    studio.prepare(turn, local_card=True)
    receipt = studio._read_receipt
    if receipt is None:
        return False
    accepted = await asyncio.shield(receipt)
    if accepted is _BUSY_CARD:
        notice, = await asyncio.to_thread(studio._unavailable, None)
        if turn.current():
            await owner.manager.send_status(notice["text"])
        return True
    return accepted


def profile(owner) -> tuple[Path, str] | None:
    config = getattr(owner.manager, "_config_manager", None)
    root = getattr(config, "app_docs_dir", None)
    if (not owner.current() or not isinstance(root, Path)
            or not root.is_absolute() or getattr(config, "recovery_committed_root_unavailable", False)):
        return None
    return root / "companion", owner.kernel.role_id


def install(owner) -> None:
    from . import life_settings

    desk = owner.component("work")
    identity = profile(owner)
    if not desk or owner.component("life") is not None or not identity:
        return
    studio = owner.attach("life", Studio(owner, desk, identity[0]))
    studio._withdraw = expression.register(owner, "life", studio.prepare, priority=51)
    life_settings.register(studio)


def blocks(kind: str, title: str, content: str) -> list[dict]:
    """Format an original already matched against a locally authored template."""
    if kind == "journal":
        return [{"type": "text", "plain_text": True, "text": content}]
    if kind != "cover":
        raise ValueError("unknown work type")
    image = base64.b64encode(content.encode("utf-8")).decode("ascii")
    return [{"type": "image", "url": "data:image/svg+xml;base64," + image, "alt": title}]


def _album_card(language, identity, require_existing) -> list[dict]:
    """A local summary is not a receipt for having seen a cover or a story."""
    from main_logic.hobby_preview import read_album
    from utils.locale_text import get_locale_text

    view = read_album(identity, require_existing=require_existing)

    def label(token):
        result = get_locale_text(language, "companionSession.album." + token, "")
        if not result:
            raise ValueError
        return result

    kinds = {"cover": label("cover"), "journal": label("story")}
    lines = [label("title")]
    current = view.get("current")
    if current and current["stage"] < 4:
        lines.append(f'{kinds[current["kind"]]} · {label("draft")} {current["stage"]}/4 · {current["title"]}')
    if any(view[key][0] > 3 for key in kinds if key in view):
        lines.append(label("practice"))
    for key, kind in kinds.items():
        count, title, level, previous = view.get(key, (0, None, 1, None))
        line = f'{kind} · {label("finished")} {count}'
        if title:
            line += f" · {title}"
            if current["kind"] == key and current["stage"] == 4:
                line += " · 4/4"
        if previous is not None:
            line += f' · {label("revisit").replace("{edition}", str(previous))}'
        lines.append(line)
        # A capability is not a claim about the latest original.
        if level >= 2:
            lines.append(label("canAddTracks" if key == "cover" else "canAddEnding"))
        if count >= 2:
            lines.append(f'{label("pair")} · /neko show {key} pair')
    block = {"type": "text", "plain_text": True, "text": "\n".join(lines)}
    return [block]
