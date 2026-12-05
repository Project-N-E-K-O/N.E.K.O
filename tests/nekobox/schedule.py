"""When the simulated user is free, and what happens to her computer: the plan of a run.

Built once, before the run starts, from the routine and the closures of the
run configuration, the persona's calendar and the seed, so the same
configuration and calendar always give the same plan, item for item.

**When she is free** (:func:`build_schedule`). Every day of the week has
slots of its own (``Routine``: a morning before work, the lunch break, an
evening at home, now and then a late night; at the weekend she sleeps in and
has the late morning and the afternoon): each happens with its chance, at a
time drawn inside its window. The calendar can move a day's slots
(``schedule`` of a calendar day): stretches she cannot get at her computer
(worked late, out with a friend, on a trip) cut the slots they overlap;
slots of the day's own replace or join the routine's (working from home,
not at badminton after all). The plan says only when she is free, not how
much she says then or how she leaves: that is hers (see
``tests/nekobox/simuser/tools.py``). One thing it says of her leaving: on a
day she goes to work, whether she closes the chat window when the lunch
break is over (:func:`back_to_work`), which her block tells her.

**What the world does** (:func:`build_downtimes`). Besides what she does
herself when she leaves (quit the application, shut down, close the lid):

- ``overnight``: after the last moment of a day the computer is shut down,
  or its lid is closed, or it stays on, by the day of the week;
- ``work``: after the morning moment of a day she goes to work, the laptop
  is shut down or its lid closed (she takes it along), or it stays on;
- ``away``: days out of town, the computer off from the night before until
  she is back (sessions planned inside the stretch do not happen);
- ``quit``: the application is quit some time after one of her moments;
- ``restart``: the computer restarts (an update) at a simulated time inside
  one of her moments; the application comes back by itself a few minutes
  later, its window closed;
- ``crash``: the application is killed at a simulated time inside an evening
  moment, nothing settled.

A shut-down computer is turned on when she next sits down at it; a closed
lid is opened then; a quit or crashed application runs again when she opens
it (unless she was at the screen when it crashed: then she opens it again a
few minutes later).

**Randomness.** Each draw has a generator of its own, derived from the seed
and what it decides (the day, the slot, the session): every draw is made
whether its outcome is used or not, so changing one chance, one slot or one
day moves nothing else.

Times are local wall-clock times of the simulated days. A late-night window
may cross midnight; the session still belongs to the day it started from.
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass, replace
from typing import Any

from tests.nekobox.config import SLOT_KINDS, AppClosed, Routine

SESSION_KINDS = SLOT_KINDS
#: A session never starts sooner than this after the previous one was planned to start.
MIN_GAP_BETWEEN_SESSIONS = dt.timedelta(minutes=50)
#: What is left of a slot a busy stretch cut is no slot when it is shorter than this.
MIN_SLOT = dt.timedelta(minutes=15)
#: How many messages she said in a moment of each kind when the engine set the number (the middle of the
#: ranges it drew from). A yardstick of how much material a run has, nothing more: she is not told it.
YARDSTICK_MESSAGES = {
    "morning": 4.5, "late_morning": 5.5, "noon": 3.5, "afternoon": 7.0, "evening": 14.0, "late_night": 5.5,
}
#: A weekday with this kind of moment keeps her at home in the morning: she does not go to work that day.
#: An afternoon at home alone (she left work early) is no such day.
HOME_DAYTIME_KINDS = frozenset({"late_morning"})


class ScheduleError(ValueError):
    """The routine cannot be turned into a plan."""


def _rng(seed: int, *parts: Any) -> random.Random:
    """The generator of one decision: from the seed and what is decided, never from another decision's draws."""
    return random.Random(":".join(str(part) for part in (seed, *parts)))


@dataclass(frozen=True)
class PlannedSession:
    """A moment she is free: from ``start`` on she may sit down at the computer."""

    session_id: str
    day: int
    kind: str
    start: dt.datetime
    #: The end of the slot's window it was drawn from.
    window_end: dt.datetime | None = None
    #: When the calendar takes her away from the computer after this start (a busy stretch begins); None: it does not.
    busy_from: dt.datetime | None = None
    #: The lunch moment of a day she goes to work: how she leaves the chat window when she goes back to
    #: work, ``close_window`` or ``walk_away`` (see :func:`back_to_work`). Empty for every other moment.
    back_to_work: str = ""

    @property
    def yardstick(self) -> float:
        """What she said in such a moment when the engine set the number; see ``YARDSTICK_MESSAGES``."""
        return YARDSTICK_MESSAGES.get(self.kind, 5.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "day": self.day,
            "kind": self.kind,
            "start": self.start.isoformat(timespec="seconds"),
            "window_end": self.window_end.isoformat(timespec="seconds") if self.window_end else None,
            "busy_from": self.busy_from.isoformat(timespec="seconds") if self.busy_from else None,
            "back_to_work": self.back_to_work,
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


def slots_of_day(routine: Routine, weekday: int, schedule: Any = None) -> list[tuple[str, str, str, float]]:
    """The slots of one day: the routine's for that day of the week, with the calendar day's own in place.

    ``schedule``: the calendar day's (a ``DaySchedule``), or None. In the
    order of the day's kinds.
    """
    slots = {slot[0]: tuple(slot) for slot in routine.day_slots(weekday)}
    for slot in getattr(schedule, "slots", ()) or ():
        slots[slot[0]] = tuple(slot)
    return [slots[kind] for kind in SLOT_KINDS if kind in slots]


def _cut(window: tuple[dt.datetime, dt.datetime], busy: list[tuple[dt.datetime, dt.datetime]]) -> tuple[dt.datetime, dt.datetime] | None:
    """What of a slot's window is left beside the busy stretches: the longest part; None when too little is.

    Every busy stretch is taken out first and only then the longest part is
    chosen, so the order the calendar lists its stretches in changes nothing.
    """
    parts = [window]
    for busy_start, busy_end in busy:
        left: list[tuple[dt.datetime, dt.datetime]] = []
        for start, end in parts:
            if busy_end <= start or busy_start >= end:
                left.append((start, end))
                continue
            if busy_start > start:
                left.append((start, busy_start))
            if busy_end < end:
                left.append((busy_end, end))
        parts = left
    parts = [part for part in parts if part[1] - part[0] >= MIN_SLOT]
    if not parts:
        return None
    # The later part on a tie: home after the thing that kept her.
    return max(parts, key=lambda part: (part[1] - part[0], part[0]))


def build_schedule(
    routine: Routine, *, run_start: dt.datetime, days: int, seed: int, calendar: dict[int, Any] | None = None,
) -> list[PlannedSession]:
    """The ordered list of moments she is free. Deterministic in its arguments.

    ``calendar``: day number to that calendar day's ``schedule`` (a
    ``DaySchedule``), for the days that have one.
    """
    if days < 1:
        raise ScheduleError("days must be at least 1")
    first_date = run_start.date()
    calendar = calendar or {}
    # Every busy stretch of the calendar in absolute time: one that runs past midnight cuts the slots of the
    # next day too, and a late-night slot of one day is cut by the morning of the next.
    busy = sorted(
        _window(first_date + dt.timedelta(days=number - 1), stretch)
        for number, schedule in calendar.items() for stretch in getattr(schedule, "busy", ()) or ()
    )
    drawn: list[PlannedSession] = []
    for day in range(1, days + 1):
        day_date = first_date + dt.timedelta(days=day - 1)
        weekday = day_date.weekday()
        schedule = calendar.get(day)
        skip_draw = _rng(seed, "skip", day).random()
        skipped = day not in routine.never_skip_days and skip_draw < routine.skip_day_probability[weekday]
        for kind, window_start, window_end, probability in slots_of_day(routine, weekday, schedule):
            rng = _rng(seed, "slot", day, kind)
            happens_draw, start_draw = rng.random(), rng.random()
            if skipped or happens_draw >= probability:
                continue
            window = _cut(_window(day_date, (window_start, window_end)), busy)
            if window is None:
                continue
            first, last = window
            start = (first + (last - first) * start_draw).replace(microsecond=0)
            if start < run_start:
                # The run begins after this moment of the first day.
                if last <= run_start:
                    continue
                start = run_start + dt.timedelta(seconds=30)
                if start >= last:
                    continue  # pushed past what was left of the window
            busy_from = next((busy_start for busy_start, _busy_end in busy if busy_start > start), None)
            if busy_from is not None and busy_from - start > dt.timedelta(hours=18):
                busy_from = None  # another day's
            drawn.append(PlannedSession(
                session_id=f"d{day:02d}-{kind}", day=day, kind=kind, start=start, window_end=last, busy_from=busy_from,
            ))
    sessions: list[PlannedSession] = []
    for session in sorted(drawn, key=lambda item: item.start):
        if sessions and session.start - sessions[-1].start < MIN_GAP_BETWEEN_SESSIONS:
            continue
        sessions.append(session)
    return sessions


def home_days(routine: Routine, *, run_start: dt.datetime, days: int, calendar: dict[int, Any] | None = None) -> set[int]:
    """Days she does not go to work: the weekend, and days the calendar keeps her at home in the daytime."""
    calendar = calendar or {}
    home: set[int] = set()
    for day in range(1, days + 1):
        weekday = (run_start.date() + dt.timedelta(days=day - 1)).weekday()
        if weekday >= 5 or any(slot[0] in HOME_DAYTIME_KINDS for slot in slots_of_day(routine, weekday, calendar.get(day))):
            home.add(day)
    return home


#: How she leaves the lunch moment of a day she goes to work, as ``PlannedSession.back_to_work`` says it.
BACK_TO_WORK_HOWS = ("close_window", "walk_away")


def back_to_work(
    sessions: list[PlannedSession], *, home: set[int], seed: int, close_probability: float,
) -> list[PlannedSession]:
    """The sessions, the lunch moment of each day she goes to work marked with how she leaves it.

    When the lunch break is over she goes back to work: some days she closes
    the chat window as she goes, some days she leaves it open. One draw per
    day, made whether that day has such a moment or not, from a generator of
    its own: the same seed marks the same days, and nothing else moves.
    """
    marked: list[PlannedSession] = []
    for session in sessions:
        draw = _rng(seed, "back_to_work", session.day).random()
        if session.kind == "noon" and session.day not in home:
            session = replace(session, back_to_work=BACK_TO_WORK_HOWS[0] if draw < close_probability else BACK_TO_WORK_HOWS[1])
        marked.append(session)
    return marked


DOWNTIME_KINDS = ("overnight", "work", "away", "quit", "restart", "crash")
#: Ways the computer is left by the world: shut down, or its lid closed. A quit leaves it on.
DOWNTIME_HOWS = ("shutdown", "lid")
#: Simulated seconds from the end of a day's last session to the night's shutdown or lid.
SHUTDOWN_DELAY_SECONDS = (120.0, 900.0)
#: Simulated seconds from the end of the morning moment to her leaving for work with the laptop.
LEAVING_DELAY_SECONDS = (60.0, 600.0)


@dataclass(frozen=True)
class PlannedDowntime:
    """One thing the world does to her computer or the application."""

    downtime_id: str
    kind: str  # one of DOWNTIME_KINDS
    #: The session it hangs on: after it (overnight, work, away, quit) or inside it (restart, crash).
    session_id: str
    #: overnight, work: shut down or lid closed (``DOWNTIME_HOWS``); away: shut down.
    how: str = ""
    #: overnight, work, away, quit: simulated seconds from her leaving that session to the closure.
    stop_delay_seconds: float = 0.0
    #: away: when the computer is on again (she is back). The others come back when she sits down or opens it.
    until: dt.datetime | None = None
    #: restart, crash: simulated seconds from the session's start to the event ...
    at_seconds: float = 0.0
    #: ... and from the event to the application running again (restart; crash with her at the screen).
    downtime_seconds: float = 0.0

    @property
    def killed(self) -> bool:
        """Ended without a shutdown; the others are stopped in order."""
        return self.kind == "crash"

    @property
    def timed(self) -> bool:
        """Happens at a simulated time inside a moment, wherever she is then."""
        return self.kind in ("restart", "crash")

    def to_dict(self) -> dict[str, Any]:
        return {
            "downtime_id": self.downtime_id,
            "kind": self.kind,
            "session_id": self.session_id,
            "how": self.how,
            "stop_delay_seconds": round(self.stop_delay_seconds, 1),
            "until": self.until.isoformat(timespec="seconds") if self.until else None,
            "at_seconds": round(self.at_seconds, 1),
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


def _between(rng: random.Random, bounds: tuple[float, float]) -> float:
    low, high = bounds
    return low + (high - low) * rng.random()


def _how(draw: float, chances: tuple[float, float]) -> str:
    """Shut down, lid closed, or left on (empty), by a draw and the two chances."""
    shutdown, lid = chances
    if draw < shutdown:
        return "shutdown"
    if draw < shutdown + lid:
        return "lid"
    return ""


def build_downtimes(
    app_closed: AppClosed, sessions: list[PlannedSession], *, run_start: dt.datetime, days: int, seed: int,
    home: set[int] | None = None,
) -> tuple[list[PlannedDowntime], list[PlannedSession]]:
    """What the world does to her computer. Returns the downtimes and the sessions that still happen.

    A session that would start while she is away is dropped from the plan.
    ``home``: the days she does not go to work (:func:`home_days`); without
    it, the weekend. Deterministic in its arguments, and independent of the
    draws :func:`build_schedule` makes.

    One closure at most follows a session: an absence that starts the next
    day takes the place of that night's, and the night after a moment she
    left for work from is the laptop's state since then.
    """
    first_date = run_start.date()
    home = home if home is not None else {
        day for day in range(1, days + 1) if (first_date + dt.timedelta(days=day - 1)).weekday() >= 5
    }
    back = _parse_clock(app_closed.away_until)
    away_days = set(app_closed.away_days)
    last_day_away = _away_stretches(app_closed.away_days)
    kept = list(sessions)  # in time order
    after: dict[str, PlannedDowntime] = {}  # by the session each one hangs on
    for day in range(1, days + 1):
        weekday = (first_date + dt.timedelta(days=day - 1)).weekday()
        rng = _rng(seed, "work", day)
        draw, delay = rng.random(), _between(rng, LEAVING_DELAY_SECONDS)
        if weekday >= 5 or day in home or day in away_days:
            continue
        morning = [session for session in kept if session.day == day and session.kind == "morning"]
        how = _how(draw, app_closed.leaving_for_work)
        if morning and how:
            after[morning[0].session_id] = PlannedDowntime(
                downtime_id=f"d{day:02d}-work", kind="work", session_id=morning[0].session_id, how=how,
                stop_delay_seconds=delay,
            )
    for day in range(1, days):
        weekday = (first_date + dt.timedelta(days=day - 1)).weekday()
        # Both draws are made for every night, so one night's outcome never shifts another's.
        rng = _rng(seed, "night", day)
        draw, delay = rng.random(), _between(rng, SHUTDOWN_DELAY_SECONDS)
        if day + 1 in last_day_away:
            # She leaves tomorrow. The computer is shut down after the last thing she did before that,
            # whichever day it was on, until she is back on the last day of the absence.
            before = [session for session in kept if session.day <= day]
            if not before:
                raise ScheduleError(
                    f"day {day + 1} is a day away, but no session happens before it with this seed: "
                    "there is nothing to close the application after"
                )
            anchor = before[-1]
            until = dt.datetime.combine(first_date + dt.timedelta(days=last_day_away[day + 1] - 1), back)
            # That session can carry a closure already (an absence just before this one, the night
            # after it, the laptop taken to work): it stays one closure, now lasting until this return.
            earlier = after.get(anchor.session_id)
            merged = earlier is not None and earlier.kind == "away"
            after[anchor.session_id] = PlannedDowntime(
                downtime_id=earlier.downtime_id if merged else f"d{day:02d}-away", kind="away",
                session_id=anchor.session_id, how="shutdown",
                stop_delay_seconds=earlier.stop_delay_seconds if earlier is not None else delay, until=until,
            )
            kept = [session for session in kept if not anchor.start < session.start < until]
            continue
        if day + 1 in away_days:
            continue  # in the middle of an absence
        today = [session for session in kept if session.day == day]
        how = _how(draw, app_closed.overnight[weekday])
        if not today or not how or today[-1].session_id in after:
            continue
        anchor = today[-1]
        after[anchor.session_id] = PlannedDowntime(
            downtime_id=f"d{day:02d}-overnight", kind="overnight", session_id=anchor.session_id, how=how,
            stop_delay_seconds=delay,
        )
    for day in range(1, days + 1):
        rng = _rng(seed, "quit", day)
        draw, pick, delay = rng.random(), rng.random(), _between(rng, app_closed.quit_delay_seconds)
        today = [session for session in kept if session.day == day]
        candidates = [session for session in today[:-1] if session.session_id not in after]
        if draw >= app_closed.quit_probability or not candidates:
            continue
        anchor = candidates[min(int(pick * len(candidates)), len(candidates) - 1)]
        after[anchor.session_id] = PlannedDowntime(
            downtime_id=f"d{day:02d}-quit", kind="quit", session_id=anchor.session_id, stop_delay_seconds=delay,
        )
    inside: dict[str, PlannedDowntime] = {}
    for session in kept:
        rng = _rng(seed, "restart", session.session_id)
        draw, at, down = rng.random(), _between(rng, app_closed.restart_after_seconds), _between(rng, app_closed.restart_downtime_seconds)
        if draw < app_closed.restart_probability:
            inside[session.session_id] = PlannedDowntime(
                downtime_id=f"{session.session_id}-restart", kind="restart", session_id=session.session_id,
                at_seconds=at, downtime_seconds=down,
            )
    candidates = [session for session in kept if session.day > 1 and session.kind == "evening"]
    rng = _rng(seed, "crash")
    rng.shuffle(candidates)
    for session in sorted(candidates[: app_closed.crashes], key=lambda item: item.start):
        # A crash takes the place of a restart planned in the same moment.
        inside[session.session_id] = PlannedDowntime(
            downtime_id=f"d{session.day:02d}-crash", kind="crash", session_id=session.session_id,
            at_seconds=_between(rng, app_closed.crash_after_seconds),
            downtime_seconds=_between(rng, app_closed.crash_downtime_seconds),
        )
    order = {session.session_id: index for index, session in enumerate(kept)}
    downtimes = [item for item in (*inside.values(), *after.values()) if item.session_id in order]
    # In the order they happen: what is inside a moment before what follows it.
    downtimes.sort(key=lambda item: (order[item.session_id], 0 if item.timed else 1))
    return downtimes, kept


def calendar_schedule(persona: Any) -> dict[int, Any]:
    """A persona's calendar's say on when she can get at her computer, by day: the days that say anything."""
    return {day.day: day.schedule for day in persona.days if day.schedule.busy or day.schedule.slots}


@dataclass(frozen=True)
class Plan:
    """The plan of a run: the moments drawn, what the world does, the moments that still happen, the days at home."""

    drawn: list[PlannedSession]
    downtimes: list[PlannedDowntime]
    sessions: list[PlannedSession]
    home: set[int]


def build_plan(config: Any, persona: Any) -> Plan:
    """The plan of a run configuration (``RunConfig``) with its persona's calendar."""
    calendar = calendar_schedule(persona)
    drawn = build_schedule(config.routine, run_start=config.start, days=config.days, seed=config.seed, calendar=calendar)
    home = home_days(config.routine, run_start=config.start, days=config.days, calendar=calendar)
    drawn = back_to_work(drawn, home=home, seed=config.seed, close_probability=config.routine.back_to_work_close_probability)
    downtimes, sessions = build_downtimes(
        config.app_closed, drawn, run_start=config.start, days=config.days, seed=config.seed, home=home,
    )
    return Plan(drawn=drawn, downtimes=downtimes, sessions=sessions, home=home)


def summarize(
    sessions: list[PlannedSession], *, days: int, downtimes: list[PlannedDowntime] | None = None
) -> dict[str, Any]:
    by_kind = {kind: sum(1 for session in sessions if session.kind == kind) for kind in SESSION_KINDS}
    active_days = {session.day for session in sessions}
    summary: dict[str, Any] = {
        "sessions": len(sessions),
        "by_kind": by_kind,
        "by_weekday": [sum(1 for session in sessions if session.start.weekday() == weekday) for weekday in range(7)],
        "days_without_sessions": [day for day in range(1, days + 1) if day not in active_days],
        # She sleeps in at the weekend: a moment at the computer before nine there is a mistake of the plan.
        "weekend_sessions_before_9": sum(
            1 for session in sessions if session.start.weekday() >= 5 and session.start.hour < 9
            and session.kind != "late_night"
        ),
        "yardstick_messages": round(sum(session.yardstick for session in sessions)),
        # The lunch moments of days at work, by how she leaves them when she goes back.
        "back_to_work": {how: sum(1 for session in sessions if session.back_to_work == how) for how in BACK_TO_WORK_HOWS},
    }
    if downtimes is not None:
        summary["app_closed"] = {
            kind: sum(1 for downtime in downtimes if downtime.kind == kind) for kind in DOWNTIME_KINDS
        }
        summary["app_closed_how"] = {
            how: sum(1 for downtime in downtimes if downtime.how == how) for how in DOWNTIME_HOWS
        }
    return summary


__all__ = [
    "BACK_TO_WORK_HOWS",
    "DOWNTIME_HOWS",
    "DOWNTIME_KINDS",
    "HOME_DAYTIME_KINDS",
    "Plan",
    "PlannedDowntime",
    "PlannedSession",
    "ScheduleError",
    "SESSION_KINDS",
    "YARDSTICK_MESSAGES",
    "back_to_work",
    "build_downtimes",
    "build_plan",
    "build_schedule",
    "calendar_schedule",
    "home_days",
    "slots_of_day",
    "summarize",
]
