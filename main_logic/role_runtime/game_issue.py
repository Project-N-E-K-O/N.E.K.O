"""Host-created questions. A time limit is not a prediction or a new commitment."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .conflicts import GameConflict
from .issues import Issue


def from_game(conflict: GameConflict) -> Issue | None:
    remaining = conflict.remaining(time.monotonic())
    if remaining is None or not conflict.current():
        return None
    # Stable evidence across independent observations. Never forward the SDK
    # identifiers, secret word, or an unreconciled client clock to either model.
    break_s = math.ceil(conflict.deadline - conflict.phase_started)
    revision = conflict.timer_revision
    return Issue(
        kind="game",
        purpose="game_time",
        key=conflict.evidence_key,
        question="How could the player enjoy guessing and still respect the break ending?",
        facts=(
            ("break_at_start_s", revision, str(break_s)),
            ("guess_limit_at_start_s", revision, str(conflict.phase_limit_s)),
            ("duration", revision, "An upper limit only. The player could finish earlier."),
        ),
        current=lambda: conflict.current() and conflict.remaining(time.monotonic()) is not None,
        ttl=min(25.0, remaining[0]),
    )


def revisits_fixed(issue: Issue, window: tuple[datetime, int]) -> bool:
    """Only the same one-shot clock comparison. Never reuse an armed reminder."""
    deadline, minutes = window
    return (
        issue.kind == "game" and issue.purpose == "appointment"
        and len(issue.key) == 5 and issue.key[4] == ("fixed", deadline.utcoffset())
        and issue.key[0] == deadline.timestamp() and issue.key[2] == minutes
    )


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class RelativeWindow:
    """One submission owns a duration. Separate submissions can share a clock tick."""

    seconds: float
    start: float

    def remaining(self) -> float:
        return self.seconds - (time.monotonic() - self.start)

    @property
    def key(self):
        return self, None, False


def seconds_left(deadline: float | RelativeWindow, now: datetime) -> float:
    return deadline.remaining() if isinstance(deadline, RelativeWindow) else deadline - now.timestamp()


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class WallWindow:
    """A private clock constraint. Never turn a time comparison into a reminder."""

    deadline: datetime
    start: datetime
    now: Callable[[], datetime]
    fixed: bool

    @property
    def key(self):
        return self.deadline.timestamp(), self.deadline.utcoffset(), self.fixed

    @property
    def seconds(self) -> float:
        return self.deadline.timestamp() - self.start.timestamp()

    def remaining(self) -> float:
        instant = self.now()
        zone = self.deadline.tzinfo
        if (instant.utcoffset() is None or instant.timestamp() < self.start.timestamp()
                or (self.fixed and instant.astimezone(zone).date() != self.start.astimezone(zone).date())):
            return 0
        return self.deadline.timestamp() - instant.timestamp()


def estimate_view(issue: Issue, facts: dict, left: float) -> dict:
    """Show the player's estimate in the countdown's units, never a promised finish."""
    gap = issue.key[2] * 60 - left
    if gap <= 0:
        return facts
    # The ordinary countdown rounds up. Keep a subsecond miss distinct from equality.
    if gap < 1:
        return {**facts, "appointment_in_s": "<" + facts["appointment_in_s"], "estimated_overrun_s": "<1"}
    return {**facts, "estimated_overrun_s": str(math.floor(gap))}


def compare(
    deadline: datetime | RelativeWindow, minutes: int, *, confirmed: Callable[[], bool],
    revision: int, now: Callable[[], datetime], practice: bool = False, fixed: bool = False,
) -> Issue | None:
    """Compare a zoned deadline or an elapsed duration with one round.

    The caller owns this version of the appointment. This function never
    promotes a memory match or a vague invitation into a promise.
    """
    if type(minutes) is not int or not 1 <= minutes <= 1440 or not confirmed():
        return None
    if isinstance(deadline, RelativeWindow):
        window = deadline
        seconds = window.remaining()
        # Keep the original arrival bound and a safe comparison at arrival.
        if not 0 <= window.seconds - seconds < 30 or window.seconds >= minutes * 60:
            return None
    else:
        start = now()
        if deadline.utcoffset() is None or start.utcoffset() is None:
            return None
        window = WallWindow(deadline, start, now, fixed)
        seconds = window.seconds
    if not 0 < seconds < minutes * 60:
        return None

    # Only the private evidence key carries the clock source.
    end, offset, dated = window.key
    key = (end, revision, minutes, practice)
    if dated:
        key += (("fixed", offset),)

    return Issue(
        kind="game",
        purpose="appointment",
        key=key,
        question="How can the player enjoy the time available without overrunning?",
        facts=(
            ("appointment_in_s", revision, str(math.ceil(seconds))),
            ("estimated_match_minutes", revision, str(minutes)),
            ("practice", revision, "can stop at any time" if practice else "availability unknown"),
        ),
        current=lambda: confirmed() and window.remaining() > 0,
        ttl=min(30.0, seconds),
    )


_TIME = frozenset({
    "/neko time", "这一局来得及吗", "时间够吗", "这局来得及吗", "這一局來得及嗎", "時間夠嗎",
    "do we have time for this round", "is there enough time", "この一局は間に合う",
    "이번 판 시간 충분해", "успеем сыграть", "¿nos da tiempo", "dá tempo de jogar",
})


def _question(turn):
    from . import time_question

    value = time_question.estimate(turn.text)
    if not value:
        return None
    start = datetime.now(timezone.utc)
    if isinstance(value.limit, timedelta):
        deadline = RelativeWindow(value.limit.total_seconds(), start=time.monotonic())
    elif (window := value.window(start, start)) is not None:
        deadline = window[0]
    else:
        return None
    return compare(
        deadline, value.minutes, confirmed=turn.owner.current, revision=turn.revision,
        now=lambda: datetime.now(timezone.utc), fixed=value.fixed,
    )


def _project(issue, facts):
    left = seconds_left(issue.key[0], datetime.now(timezone.utc))
    if left <= 0:
        return None
    facts["appointment_in_s"] = str(math.ceil(left))
    return estimate_view(issue, facts, left)


def _allow_countdown_drift(key, original, live, advice):
    # Allow a short model delay for qualitative advice only. Never carry a
    # precise duration into a shorter window or relax another evidence field.
    if key != "appointment_in_s" or not isinstance(live, str) or not live.isdecimal() or not original.isdecimal():
        return False
    return 0 < int(original) - int(live) <= 5 and not any(
        char.isnumeric() for text in advice.values() for char in text
    )


def install(host):
    from .review_input import _phrase
    from .supervisor import Policy, register

    def current_round(turn):
        if _phrase(turn.text) not in _TIME:
            return None
        active = host._reviews.get("game_time")
        if active is not None and host.valid(active):
            return active.issue
        # Only a new explicit question may renew a review against the original clocks.
        games = turn.owner.component("games")
        guess = games.guess if games is not None else None
        return from_game(guess.conflict) if guess and guess.conflict else None

    register(host.owner, "game_time", current_round)
    register(host.owner, "appointment", _question, policy=Policy(
        project=_project, allow_drift=_allow_countdown_drift,
    ))


def withdraw_game_time(owner, scene_id: str) -> None:
    host = owner.component("reviews") if owner is not None else None
    if host is not None and (item := host._reviews.get("game_time")):
        if item.issue.key[0] == scene_id:
            host._drop(item)
