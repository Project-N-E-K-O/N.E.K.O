"""Local studio decisions. The caller owns the ledger, dates and exactly-once events."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from hashlib import sha256
from math import isfinite

_KINDS = ("cover", "journal")
_INCLINATION = {"playful": "cover", "restful": "journal", None: None}
_REACTION = {"encourage": 1, "redirect": -1}
FEEDBACK_WINDOW = 6
MAX_REST_SECONDS = 120 * 60
_ACTIONS = ("create", "resume", "rest", "switch", "shelve")
_REASONS = (
    "requested", "commitment", "continue", "interest", "practice", "feedback",
    "disposition", "variety", "fatigue", "try_another", "set_aside", "fresh_start",
)
_STAGE_SECONDS = 900
_MICROSECONDS_PER_POINT = 90_000_000
_REST_BELOW = 35
_RECOVERY_PER_DAY = 24
_OVERNIGHT_BREAK = 8 * 60 * 60
_CHANGE_COOLDOWN = 7


@dataclass(frozen=True, slots=True)
class Motivation:
    """Practice belongs to the character. Reversible reactions belong to the user."""

    cover_seconds: float = 0
    journal_seconds: float = 0
    cover_completed: int = 0
    journal_completed: int = 0
    cover_feedback: int = 0
    journal_feedback: int = 0
    energy: float = 100
    last_day: int = 0
    last_kind: str | None = None
    streak: int = 0
    last_change: int = 0
    completed_at_shelving: int | None = None
    left_id: str | None = None
    left_seconds: float = 0
    other_completed: int = 0
    last_rest: int = 0
    decision_day: int = 0
    decision: str | None = None
    reason: str | None = None
    next: str | None = None
    completed_day: int = 0
    latest_reaction: str | None = None
    reaction_day: int = 0
    reaction_until: float = 0
    # UTC seconds captured with the work event, independent of when its writer ran.
    overnight_end: float | None = None
    rest_until: float | None = None
    rest_round: int = 0

    @property
    def mood(self) -> str:
        return self._mood(max(self.last_day, self.reaction_day))

    def mood_on(self, day: date) -> str:
        """Project on read, even if the studio has been closed since the last event."""
        return self._mood(day.toordinal())

    def _mood(self, today: int) -> str:
        if today == self.last_day and (self.energy < _REST_BELOW or self.next == "rest"):
            return "tired"
        if (self.latest_reaction and today == self.reaction_day
                and round(self.cover_seconds + self.journal_seconds, 6) < self.reaction_until):
            return "hopeful" if self.latest_reaction == "encourage" else "discouraged"
        if self.completed_day and today == self.completed_day:
            return "hopeful"
        return "steady"

    def reaction(self, kind: str) -> int:
        return self.cover_feedback if kind == "cover" else self.journal_feedback

    def completed(self, kind: str) -> int:
        return self.cover_completed if kind == "cover" else self.journal_completed

    def practice(self, kind: str) -> float:
        # Familiarity develops over several real stages and eventually levels off.
        seconds = self.cover_seconds if kind == "cover" else self.journal_seconds
        return seconds / (seconds + 4 * _STAGE_SECONDS)


@dataclass(frozen=True, slots=True)
class Decision:
    kind: str | None
    action: str
    reason: str
    state: Motivation


def _number(value) -> bool:
    return type(value) in (float, int) and 0 <= value <= 2**53 - 1 and isfinite(value)


def _work_id(value) -> bool:
    return type(value) is str and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def from_dict(raw: dict) -> Motivation:
    """Reject an unusable record so the store can keep its existing fallback."""
    try:
        state = Motivation(**raw)
    except TypeError:
        raise ValueError("invalid studio state") from None
    if (
        not all(_number(n) for n in (state.energy, state.cover_seconds, state.journal_seconds, state.reaction_until))
        or any(t is not None and not _number(t) for t in (state.overnight_end, state.rest_until))
        or type(state.rest_round) is not int or not 0 <= state.rest_round <= 3
        or state.energy > 100
        or not _number(state.left_seconds) or state.left_seconds >= _STAGE_SECONDS
        or type(state.other_completed) is not int or state.other_completed < 0
        or (state.left_id is not None and (
            not _work_id(state.left_id) or not state.last_change or not state.left_seconds
            or "other_completed" not in raw
        ))
        or not all(type(n) is int and 0 <= n <= date.max.toordinal()
                   for n in (state.last_day, state.last_change, state.last_rest, state.decision_day,
                             state.completed_day, state.reaction_day))
        or not all(type(n) is int and n >= 0 for n in (state.cover_completed, state.journal_completed, state.streak))
        or (state.completed_at_shelving is not None and (
            type(state.completed_at_shelving) is not int
            or not 0 <= state.completed_at_shelving <= state.cover_completed + state.journal_completed
        ))
        or not all(type(n) is int and abs(n) <= FEEDBACK_WINDOW
                   for n in (state.cover_feedback, state.journal_feedback))
        or state.last_kind not in (*_KINDS, None) or state.next not in (*_KINDS, "rest", None)
        or state.decision not in (*_ACTIONS, None) or state.reason not in (*_REASONS, None)
        or state.latest_reaction not in (*_REACTION, None)
    ):
        raise ValueError("invalid studio state")
    return state


def _today(state: Motivation, day: date, at: float | None = None) -> Motivation:
    today = day.toordinal()
    if today < state.last_day:
        return state
    if today == state.last_day:
        # A continuous visit can span midnight and consume this day's calendar
        # boundary. Only a later, timed visit can settle the missing recovery.
        end = state.overnight_end
        if end is None or not _number(at) or at - end < _OVERNIGHT_BREAK:
            return state
        return replace(state, overnight_end=None, energy=min(100, state.energy + _RECOVERY_PER_DAY))
    # A gap can restore energy. It cannot earn work, weaken a preference or create a debt.
    elapsed = today - state.last_day if state.last_day else 0
    # A rest starting just before midnight has not earned the extra day-off
    # recovery yet. Untimed records retain the original calendar behaviour.
    rested = state.next == "rest" and (
        state.rest_until is None or state.rest_round > 0 or (_number(at) and at >= state.rest_until)
    )
    recovery = _RECOVERY_PER_DAY * (elapsed + int(rested))
    return replace(state, last_day=today, overnight_end=None, energy=min(100, state.energy + recovery))


def credit(
    state: Motivation, *, kind: str, seconds: float, complete: bool, day: date, at: float | None = None,
) -> Motivation:
    """Only the interval the writer actually credited, never the requested duration."""
    if kind not in _KINDS or not _number(seconds) or type(complete) is not bool or type(day) is not date:
        raise ValueError("invalid studio progress")
    if not seconds:
        return state
    # Crossing midnight during a continuous visit is not a break. Moving a
    # checkpoint across midnight must not change the energy of the same work.
    field = kind + "_seconds"
    changes = {field: round(getattr(state, field) + seconds, 6), "last_day": max(state.last_day, day.toordinal())}
    if state.overnight_end is not None or 0 < state.last_day < day.toordinal():
        # Further earned work moves the start of the break forward. A clock
        # rollback cannot bring it closer. Missing evidence forfeits this catch-up.
        changes["overnight_end"] = max(state.overnight_end or 0, at) if _number(at) else None
    if complete:
        field = kind + "_completed"
        changes.update({
            field: getattr(state, field) + 1, "last_kind": kind, "next": None,
            "streak": state.streak + 1 if state.last_kind == kind else 1,
            "completed_day": day.toordinal(), "reaction_day": 0, "latest_reaction": None, "reaction_until": 0,
        })
    # Keep the ledger's microsecond precision across arbitrary save boundaries.
    remaining = round(state.energy * _MICROSECONDS_PER_POINT) - round(seconds * 1_000_000)
    return replace(state, energy=max(0, remaining) / _MICROSECONDS_PER_POINT, **changes)


def feedback(
    state: Motivation, *, kind: str, recent: tuple[str, ...], day: date, reaction: str | None = None,
) -> Motivation:
    """Rebuild the signal from distinct, recently rated works after an edit.

    A correction replaces the original vote in the book. Clearing it can let
    a previous work back into the window. No opinion carries no weight.
    """
    if (kind not in _KINDS or type(day) is not date or not isinstance(recent, tuple)
            or reaction not in (*_REACTION, None)
            or len(recent) > FEEDBACK_WINDOW or any(value not in tuple(_REACTION) for value in recent)):
        raise ValueError("invalid studio feedback")
    count = sum(_REACTION[value] for value in recent)
    # Creation order in the recent window need not match the work just rated.
    # The feeling fades after a stage's worth of progress, completion or a new day.
    return replace(
        state, latest_reaction=reaction, reaction_day=day.toordinal() if reaction else 0,
        reaction_until=round(state.cover_seconds + state.journal_seconds + _STAGE_SECONDS, 6) if reaction else 0,
        **{kind + "_feedback": count},
    )


def can_restart(state: Motivation, *, day: date, kind: str) -> bool:
    """The ledger may offer this shelved kind as new work, never as a resume.

    With two kinds, switching away from one leaves only the other available
    until the user reclaims the first draft or this cooldown has passed.
    """
    return (kind in _KINDS and state.last_change > 0
            and day.toordinal() - state.last_change >= _CHANGE_COOLDOWN)


def _preference(state: Motivation, owner: str, day: date, interest: str | None, disposition: str | None):
    """One decision for both a free start and reconsidering an unclaimed draft.

    Use the book's existing role and date seeds. On a fresh book the character
    favours her usual direction on three days in four. Preserve the strength
    of that day's inclination instead of collapsing it into a binary pick.
    """
    usual = _KINDS[int(owner[:2], 16) % len(_KINDS)]
    signed = {"cover": 1, "journal": -1, None: 0}
    daily = sha256(f"{owner}/{day.isoformat()}".encode()).digest()
    curiosity = 2 * int.from_bytes(daily[:2], "big") / 65536 - 1
    inclination = _INCLINATION[disposition]

    # A known interest replaces the seed's default. A live disposition
    # replaces this day's exploratory impulse, not the long-term interest.
    personal = signed[interest or usual] * (0.75 if interest else 0.5)
    exploration = signed[usual] * curiosity * (0.5 if interest else 1)
    # A first completion is practice. Only repeated completions build up
    # a desire for variety, and even a long series never forces a switch.
    repeats = max(0, state.streak - 1)
    novelty = -signed[state.last_kind] * repeats / (repeats + 1)
    motives = {
        "interest": personal,
        "disposition": signed[inclination],
        "variety": novelty + (0 if inclination else exploration),
    }
    inclination_today = sum(motives.values())
    practice = 0.5 * (state.practice("cover") - state.practice("journal"))
    own = inclination_today + practice
    # Even a unanimous window only shifts close decisions. A revised window
    # can change direction without training the feedback into her personality.
    support = (state.cover_feedback - state.journal_feedback) / FEEDBACK_WINDOW
    adjusted = own + 0.25 * max(-1, min(1, support))
    selected = (interest or usual) if not adjusted else ("cover" if adjusted > 0 else "journal")
    if own * signed[selected] < 0:
        return selected, "feedback"
    if practice * signed[selected] > abs(inclination_today):
        return selected, "practice"
    reason = max(motives, key=lambda key: motives[key] * signed[selected])
    return selected, reason


def _rest_deadline(owner: str, energy: float, rounds: int, at: float | None) -> float | None:
    if not _number(at):
        return None
    # A stable pace for this role, plus up to an hour for deeper fatigue.
    # Once short breaks can no longer change the choice, check less often.
    pace = int(owner[:2], 16) % 16
    fatigue = round(60 * max(0, 1 - energy / _REST_BELOW))
    return at + (MAX_REST_SECONDS if rounds == 3 else (45 + pace + fatigue) * 60)


def choose(
    state: Motivation, *, day: date, owner: str, active: str | None = None,
    seconds: float = 0, autonomous: bool = False, protected: bool = False,
    other: str | None = None, disposition: str | None = None, interest: str | None = None,
    available: tuple[str, ...] = _KINDS, requested: str | None = None,
    active_feedback: str | None = None, active_id: str | None = None, at: float | None = None,
) -> Decision:
    """Select a direction at a real visit. Never change a work or an agreement here."""
    if type(day) is not date:
        raise ValueError("invalid studio date")
    if (not isinstance(owner, str) or not owner
            or any(k not in (*_KINDS, None) for k in (active, other, requested, interest))
            or disposition not in tuple(_INCLINATION) or active_feedback not in (*_REACTION, None) or not _number(seconds)
            or type(autonomous) is not bool or type(protected) is not bool or any(k not in _KINDS for k in available)):
        raise ValueError("invalid studio choices")
    # Reopening an unfinished break must not consume the calendar boundary
    # before its first real reconsideration. An explicit pick can still end it.
    if (not requested and state.next == "rest" and state.rest_until is not None
            and (not _number(at) or at < state.rest_until)):
        # A corrected wall clock can put an existing deadline beyond any
        # possible break. Restart that round without spending a recovery.
        if _number(at) and state.rest_until - at > MAX_REST_SECONDS:
            state = replace(state, rest_until=_rest_deadline(owner, state.energy, state.rest_round, at))
        return Decision(None, "rest", "fatigue", state)
    state = _today(state, day, at)
    today = state.last_day
    rounds = 0

    def decide(kind, action, reason, *, remember=False):
        completed = state.cover_completed + state.journal_completed
        # Keep a single checkpoint for the last independent change. A new
        # draft, a user's claim or another change retires it.
        checkpoint = {}
        if remember and _work_id(active_id) and seconds < _STAGE_SECONDS:
            checkpoint = dict(left_id=active_id, left_seconds=seconds, other_completed=state.completed(kind))
        elif action in ("switch", "shelve", "create") or reason in ("requested", "commitment"):
            checkpoint = dict(left_id=None, left_seconds=0, other_completed=0)
        updated = replace(
            state, decision=action, reason=reason, next=kind or "rest", decision_day=today,
            last_change=today if action in ("switch", "shelve") else state.last_change,
            completed_at_shelving=completed if action == "shelve" else state.completed_at_shelving,
            last_rest=today if action == "rest" and state.next != "rest" else state.last_rest,
            rest_until=_rest_deadline(owner, state.energy, rounds, at) if action == "rest" else None,
            rest_round=rounds if action == "rest" else 0,
            **checkpoint,
        )
        return Decision(kind, action, reason, updated)

    if requested:
        return decide(requested, "resume" if requested in (active, other) else "create", "requested")
    if state.next == "rest":
        if state.rest_until is not None:
            # One actual reconsideration per deadline, even after a long absence.
            rounds = min(3, state.rest_round + 1)
        elif state.decision_day == today:
            # Arm a legacy, untimed break on its first timed visit.
            return decide(None, "rest", "fatigue")
    current = active or other
    if current and state.decision_day == today and state.next == current:
        return Decision(current, "resume", "continue", state)
    if not available:
        return decide(None, "rest", "fatigue")
    # Support can tip a borderline choice by at most three minutes' effort.
    # A reaction never spends energy or causes a pause on somebody's assignment.
    support = state.reaction(current or state.last_kind) if current or state.last_kind else 0
    if current and (protected or not autonomous):
        support = max(0, support)
    rest_below = _REST_BELOW - 2 * max(-1, min(1, support))
    # Short breaks ease willingness to resume, never credit time or refill energy.
    # The cooldown limits *new* breaks only, not another look at the current one.
    if state.energy < rest_below - 2 * rounds and (rounds or not state.last_rest or today - state.last_rest >= 4):
        return decide(None, "rest", "fatigue")

    if current and (protected or not autonomous or not active):
        return decide(current, "resume", "commitment" if protected else "continue")
    if len(available) == 1:
        return decide(current, "resume", "continue") if current else decide(available[0], "create", "variety")

    preferred, reason = _preference(state, owner, day, interest, disposition)
    if current:
        # Finish nearly finished pieces. A momentary mood alone cannot shelve even a rough draft.
        if (preferred != current and 0 < seconds < 2 * _STAGE_SECONDS
                and (not state.last_change or today - state.last_change >= _CHANGE_COOLDOWN)):
            finished_since = (state.completed_at_shelving is None
                              or state.cover_completed + state.journal_completed > state.completed_at_shelving)
            redirect = active_feedback == "redirect"
            familiar = state.practice(preferred) - state.practice(current) > 0.5
            if redirect or state.energy < 50 or familiar:
                # An independent retry needs evidence of another completion
                # and a tenth of a stage of *new* work on this exact draft.
                independent = active_feedback is None and reason != "feedback"
                retried = (independent and active_id is not None and active_id == state.left_id
                           and state.completed(preferred) > state.other_completed
                           and seconds >= round(state.left_seconds + _STAGE_SECONDS / 10, 6))
                redirected = redirect and state.reaction(current) <= -2
                if (retried or redirected) and finished_since and seconds < _STAGE_SECONDS:
                    return decide(preferred, "shelve", "set_aside")
                return decide(preferred, "switch", "try_another", remember=independent)
        return decide(current, "resume", "continue")
    return decide(preferred, "create", reason)
