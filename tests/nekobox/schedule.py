"""When the simulated user opens the app: the session plan of a run.

Built once, before the run starts, from the routine in the run configuration
and one seeded random generator, so the same configuration always gives the
same plan. A day can have up to four sessions (a short one in the morning,
sometimes one at noon, a long one in the evening, now and then one late at
night) or, with a small probability, none at all.

Each session also gets how it ends:

- ``close``: after the last message she lingers for a short while with the
  window open (the frontend's proactive-chat timer can fire), then closes the
  window. The socket closes and the server settles memory at once.
- ``walk_away``: she just stops typing and leaves the window open for longer
  than the server's idle threshold, so the server ends the session by
  itself; the window is closed afterwards.

Times are local wall-clock times of the simulated days. A late-night window
may cross midnight; the session still belongs to the day it started from.

The plan also says when the application is not running at all
(:func:`build_downtimes`). During those stretches the stack under test is
really stopped and its background loops do not run; when it is started again
simulated time is at the reopening moment. Three kinds:

- ``overnight``: she shuts the computer down some minutes after the last
  session of a day and starts it the next morning.
- ``away``: the computer stays off from the night before until she is back
  (a day out of town); sessions planned inside the stretch do not happen.
- ``crash``: in the middle of a session the application is killed, with no
  shutdown and nothing settled, and opened again a few minutes later; the
  session goes on.

The downtime draws come from a generator of their own, so adding or changing
downtime never moves a session.
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from typing import Any

from tests.nekobox.config import AppClosed, Routine

SESSION_KINDS = ("morning", "noon", "evening", "late_night")
#: A session never starts sooner than this after the previous one was planned to start.
MIN_GAP_BETWEEN_SESSIONS = dt.timedelta(minutes=50)


class ScheduleError(ValueError):
    """The routine cannot be turned into a plan."""


@dataclass(frozen=True)
class PlannedSession:
    session_id: str
    day: int
    kind: str
    start: dt.datetime
    planned_turns: int
    ending: str  # "close" | "walk_away"
    linger_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "day": self.day,
            "kind": self.kind,
            "start": self.start.isoformat(timespec="seconds"),
            "planned_turns": self.planned_turns,
            "ending": self.ending,
            "linger_seconds": round(self.linger_seconds, 1),
        }


def _parse_clock(value: str) -> dt.time:
    try:
        hour, minute = value.split(":")
        return dt.time(int(hour), int(minute))
    except (ValueError, AttributeError) as exc:
        raise ScheduleError(f"bad clock time {value!r}; expected HH:MM") from exc


def _window(day_date: dt.date, window: tuple[str, str]) -> tuple[dt.datetime, dt.datetime]:
    start = dt.datetime.combine(day_date, _parse_clock(window[0]))
    end = dt.datetime.combine(day_date, _parse_clock(window[1]))
    if end <= start:
        end += dt.timedelta(days=1)  # the window crosses midnight
    return start, end


def build_schedule(
    routine: Routine,
    *,
    run_start: dt.datetime,
    days: int,
    seed: int,
    close_linger_seconds: tuple[float, float] = (120.0, 900.0),
    walk_away_linger_seconds: tuple[float, float] = (2100.0, 5400.0),
) -> list[PlannedSession]:
    """The ordered list of sessions of a run. Deterministic in its arguments."""
    if days < 1:
        raise ScheduleError("days must be at least 1")
    rng = random.Random(seed)
    first_date = run_start.date()
    windows = {
        "morning": (routine.morning_chat_window, routine.morning_turns, routine.morning_probability),
        "noon": (routine.noon_chat_window, routine.noon_turns, routine.noon_probability),
        "evening": (routine.evening_chat_window, routine.evening_turns, routine.evening_probability),
        "late_night": (routine.late_night_window, routine.late_night_turns, routine.late_night_probability),
    }
    sessions: list[PlannedSession] = []
    previous_start: dt.datetime | None = None
    for day in range(1, days + 1):
        day_date = first_date + dt.timedelta(days=day - 1)
        # Every draw is made for every day, skipped or not, so that changing
        # one probability does not reshuffle the days after it.
        skip_draw = rng.random()
        skipped = day not in routine.never_skip_days and skip_draw < routine.skip_day_probability
        for kind in SESSION_KINDS:
            window, turns, probability = windows[kind]
            happens_draw = rng.random()
            start_draw = rng.random()
            turns_draw = rng.randint(int(turns[0]), int(turns[1]))
            ending_draw = rng.random()
            linger_draw = rng.random()
            if skipped or happens_draw >= probability:
                continue
            window_start, window_end = _window(day_date, window)
            start = window_start + (window_end - window_start) * start_draw
            start = start.replace(microsecond=0)
            if start < run_start:
                # The run begins after this moment of the first day.
                if window_end <= run_start:
                    continue
                start = run_start + dt.timedelta(seconds=30)
            if previous_start is not None and start - previous_start < MIN_GAP_BETWEEN_SESSIONS:
                continue
            ending = "walk_away" if ending_draw < routine.walk_away_probability else "close"
            low, high = walk_away_linger_seconds if ending == "walk_away" else close_linger_seconds
            sessions.append(
                PlannedSession(
                    session_id=f"d{day:02d}-{kind}",
                    day=day,
                    kind=kind,
                    start=start,
                    planned_turns=turns_draw,
                    ending=ending,
                    linger_seconds=low + (high - low) * linger_draw,
                )
            )
            previous_start = start
    return sessions


DOWNTIME_KINDS = ("overnight", "away", "crash")
#: Simulated seconds from the end of a day's last session to the shutdown.
SHUTDOWN_DELAY_SECONDS = (120.0, 900.0)
#: A crash needs a session long enough to have a before and an after.
MIN_TURNS_FOR_CRASH = 6
_DOWNTIME_SEED_SALT = 1_000_003


@dataclass(frozen=True)
class PlannedDowntime:
    """One stretch with the application not running."""

    downtime_id: str
    kind: str  # one of DOWNTIME_KINDS
    #: The session it hangs on: after it (overnight, away) or inside it (crash).
    session_id: str
    #: overnight, away: simulated seconds from that session's end to the stop.
    stop_delay_seconds: float = 0.0
    #: overnight, away: when the application is started again.
    until: dt.datetime | None = None
    #: crash: the application is killed after this many exchanges of the session ...
    after_turn: int = 0
    #: ... and opened again this many simulated seconds later.
    downtime_seconds: float = 0.0

    @property
    def killed(self) -> bool:
        """Ended without a shutdown; the others are stopped in order."""
        return self.kind == "crash"

    def to_dict(self) -> dict[str, Any]:
        return {
            "downtime_id": self.downtime_id,
            "kind": self.kind,
            "session_id": self.session_id,
            "stop_delay_seconds": round(self.stop_delay_seconds, 1),
            "until": self.until.isoformat(timespec="seconds") if self.until else None,
            "after_turn": self.after_turn,
            "downtime_seconds": round(self.downtime_seconds, 1),
        }


def _away_stretches(away_days: tuple[int, ...]) -> dict[int, int]:
    """Days away in a row as one absence: the first day of each, and the last day it runs to."""
    stretches: dict[int, int] = {}
    first = previous = None
    for day in sorted(set(away_days)):
        if previous is None or day != previous + 1:
            first = day
        stretches[first] = day
        previous = day
    return stretches


def build_downtimes(
    app_closed: AppClosed, sessions: list[PlannedSession], *, run_start: dt.datetime, days: int, seed: int
) -> tuple[list[PlannedDowntime], list[PlannedSession]]:
    """When the application is closed. Returns the downtimes and the sessions that still happen.

    A session that would start while the application is closed (the morning
    of a day she is away) is dropped from the plan. Deterministic in its
    arguments, and independent of the draws :func:`build_schedule` makes.

    The days are gone through in order and every closure hangs on a session
    that is still in the plan at that point. A closure only ever removes
    sessions later than the one it hangs on, so nothing decided for an
    earlier day is undone by a later one.
    """
    rng = random.Random(seed * _DOWNTIME_SEED_SALT + 17)
    first_date = run_start.date()
    morning = _parse_clock(app_closed.morning_start)
    back = _parse_clock(app_closed.away_until)
    away_days = set(app_closed.away_days)
    last_day_away = _away_stretches(app_closed.away_days)
    kept = list(sessions)  # in time order
    planned: dict[str, PlannedDowntime] = {}  # by the session each one hangs on
    for day in range(1, days):
        # Both draws are made for every day, so one day's outcome never shifts another's.
        overnight_draw = rng.random()
        delay_draw = rng.random()
        delay = SHUTDOWN_DELAY_SECONDS[0] + (SHUTDOWN_DELAY_SECONDS[1] - SHUTDOWN_DELAY_SECONDS[0]) * delay_draw
        if day + 1 in last_day_away:
            # She leaves tomorrow. The application is closed after the last thing she
            # did before that, whichever day it was on, until she is back on the last
            # day of the absence.
            before = [session for session in kept if session.day <= day]
            if not before:
                raise ScheduleError(
                    f"day {day + 1} is a day away, but no session happens before it with this seed: "
                    "there is nothing to close the application after"
                )
            anchor = before[-1]
            until = dt.datetime.combine(first_date + dt.timedelta(days=last_day_away[day + 1] - 1), back)
            # That session can carry a closure already: the night after it, when the
            # days in between have no session, or an absence just before this one.
            # It stays one closure, now lasting until this return.
            earlier = planned.get(anchor.session_id)
            merged = earlier is not None and earlier.kind == "away"
            downtime = PlannedDowntime(
                downtime_id=earlier.downtime_id if merged else f"d{day:02d}-away",
                kind="away",
                session_id=anchor.session_id,
                stop_delay_seconds=earlier.stop_delay_seconds if merged else delay,
                until=until,
            )
        elif day + 1 in away_days:
            continue  # in the middle of an absence
        else:
            today = [session for session in kept if session.day == day]
            if not today or overnight_draw >= app_closed.overnight_probability:
                continue
            anchor = today[-1]
            downtime = PlannedDowntime(
                downtime_id=f"d{day:02d}-overnight",
                kind="overnight",
                session_id=anchor.session_id,
                stop_delay_seconds=delay,
                until=dt.datetime.combine(first_date + dt.timedelta(days=day), morning),
            )
        planned[anchor.session_id] = downtime
        kept = [session for session in kept if not anchor.start < session.start < downtime.until]
    started = {session.session_id: session.start for session in kept}
    downtimes = sorted(planned.values(), key=lambda downtime: started[downtime.session_id])
    candidates = [
        session for session in kept
        if session.day > 1 and session.kind == "evening" and session.planned_turns >= MIN_TURNS_FOR_CRASH
    ]
    rng.shuffle(candidates)
    low, high = app_closed.crash_downtime_seconds
    for session in sorted(candidates[: app_closed.crashes], key=lambda item: item.start):
        downtimes.append(
            PlannedDowntime(
                downtime_id=f"d{session.day:02d}-crash",
                kind="crash",
                session_id=session.session_id,
                after_turn=rng.randint(2, session.planned_turns - 2),
                downtime_seconds=low + (high - low) * rng.random(),
            )
        )
    return downtimes, kept


def summarize(
    sessions: list[PlannedSession], *, days: int, downtimes: list[PlannedDowntime] | None = None
) -> dict[str, Any]:
    by_kind = {kind: sum(1 for session in sessions if session.kind == kind) for kind in SESSION_KINDS}
    active_days = {session.day for session in sessions}
    summary = {
        "sessions": len(sessions),
        "planned_turns": sum(session.planned_turns for session in sessions),
        "by_kind": by_kind,
        "days_without_sessions": [day for day in range(1, days + 1) if day not in active_days],
        "walk_away_endings": sum(1 for session in sessions if session.ending == "walk_away"),
    }
    if downtimes is not None:
        summary["app_closed"] = {
            kind: sum(1 for downtime in downtimes if downtime.kind == kind) for kind in DOWNTIME_KINDS
        }
    return summary


__all__ = [
    "DOWNTIME_KINDS",
    "PlannedDowntime",
    "PlannedSession",
    "ScheduleError",
    "SESSION_KINDS",
    "build_downtimes",
    "build_schedule",
    "summarize",
]
