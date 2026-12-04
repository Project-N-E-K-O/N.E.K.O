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
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from typing import Any

from tests.nekobox.config import Routine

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


def summarize(sessions: list[PlannedSession], *, days: int) -> dict[str, Any]:
    by_kind = {kind: sum(1 for session in sessions if session.kind == kind) for kind in SESSION_KINDS}
    active_days = {session.day for session in sessions}
    return {
        "sessions": len(sessions),
        "planned_turns": sum(session.planned_turns for session in sessions),
        "by_kind": by_kind,
        "days_without_sessions": [day for day in range(1, days + 1) if day not in active_days],
        "walk_away_endings": sum(1 for session in sessions if session.ending == "walk_away"),
    }


__all__ = ["PlannedSession", "ScheduleError", "SESSION_KINDS", "build_schedule", "summarize"]
