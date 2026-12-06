"""Persona card and life calendar of a simulated user: loading and checking.

Both are fixed data files in ``tests/nekobox/simuser/data/``:

- ``persona_<id>.json`` -- who the person is, how they talk, the stable
  facts about them (each with an id), and ``install``: why she installed
  the companion and on what. She installs it on day 1, so every run starts
  with a new user.
- ``calendar_<id>.json`` -- what happens to them on each simulated day. Every
  event carries facts, each with an id; a fact with ``supersedes`` takes back
  or corrects one said on an earlier day. An event's ``time`` says from when
  on that day she knows it: a part of the day (``morning``, ``day``,
  ``evening``, ``night``) or a clock time (``"21:10"``). "Worked late until
  nine" is not something she can tell at seven in the evening, so anything
  that names its own hour gets a clock time after that hour. A day may
  also say when she can get at her computer that day (``schedule``: she
  worked late, she is out, she is at home), which moves that day's slots of
  the routine: see ``tests/nekobox/schedule.py``.

Fact ids are what ties a sentence the simulated user says to an entry of the
truth ledger, so the loader checks they are unique and that every
``supersedes`` points at a fact from an earlier day.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import paths
from tests.nekobox.config import SLOT_KINDS

SHARE_LEVELS = ("eager", "normal", "reluctant")
#: The hour each named part of the day starts at.
TIME_SLOTS = {"morning": 6, "day": 12, "evening": 19, "night": 22}
_CLOCK_TIME = re.compile(r"^([01]?[0-9]|2[0-3]):([0-5][0-9])$")
_DATA_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
#: Ids of facts the simulated user made up during a run. The ledger numbers
#: them; no fact of a persona card or calendar may use the prefix.
IMPROVISED_PREFIX = "improvised-"


class PersonaError(ValueError):
    """A persona or calendar file is malformed."""


def known_from_minute(time: str) -> int:
    """Minutes after midnight for an event's ``time``: a part of the day or ``HH:MM``."""
    if time in TIME_SLOTS:
        return TIME_SLOTS[time] * 60
    match = _CLOCK_TIME.match(time)
    if match is None:
        raise ValueError(f"time {time!r} is neither one of {sorted(TIME_SLOTS)} nor a clock time such as '21:10'")
    return int(match.group(1)) * 60 + int(match.group(2))


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    kind: str
    day: int  # 0 for a stable fact of the persona card
    event_id: str = ""
    supersedes: str = ""


@dataclass(frozen=True)
class Event:
    id: str
    day: int
    time: str
    share: str
    summary: str
    facts: tuple[Fact, ...]

    @property
    def known_from_minute(self) -> int:
        """Minutes after midnight of its day from which she knows this event."""
        return known_from_minute(self.time)


@dataclass(frozen=True)
class DaySchedule:
    """How a day of the calendar moves the routine's slots of that day."""

    #: Stretches (from, to; HH:MM, may run past midnight) in which she cannot get at her computer:
    #: a slot that overlaps one is cut to what is left of it, and dropped when too little is.
    busy: tuple[tuple[str, str], ...] = ()
    #: Slots of this day: one of a kind the routine has for the day replaces it, another one is added.
    slots: tuple[tuple[str, str, str, float], ...] = ()


@dataclass(frozen=True)
class Day:
    day: int
    #: Her mood from waking up. It must not give away anything that only
    #: happens later that day; what does goes into ``mood_changes``.
    mood: str
    events: tuple[Event, ...]
    #: ``(time, mood)``: the mood from that time of the day on, in the same
    #: notation as an event's ``time``. A day's mood is as much something she
    #: knows as its events are: "lost the match" is no morning mood.
    mood_changes: tuple[tuple[str, str], ...] = ()
    schedule: DaySchedule = DaySchedule()


@dataclass(frozen=True)
class Install:
    """How she came to have the companion. She installs it on the first day of the calendar, a new user."""

    #: Why she installed it, in her own terms.
    why: str
    #: What she installed it on.
    device: str


@dataclass
class Persona:
    id: str
    profile: dict[str, str]
    card: str
    speaking_style: list[str]
    stable_facts: list[Fact]
    days: list[Day]
    starts_on_weekday: int
    facts_by_id: dict[str, Fact] = field(default_factory=dict)
    #: The persona file's ``install``; None for a persona written before runs began with a new user.
    install: Install | None = None

    def day(self, number: int) -> Day | None:
        for day in self.days:
            if day.day == number:
                return day
        return None

    @property
    def length_in_days(self) -> int:
        return max((day.day for day in self.days), default=0)

    def corrections(self) -> list[Fact]:
        return [fact for fact in self.facts_by_id.values() if fact.supersedes]


def _read_json(path: Path) -> Any:
    if not path.exists():
        raise PersonaError(f"missing data file: {path}")
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise PersonaError(f"{path} is not valid JSON: {exc}") from exc


def parse_persona(persona_raw: dict[str, Any], calendar_raw: dict[str, Any]) -> Persona:
    persona_id = str(persona_raw.get("id") or "")
    if not persona_id:
        raise PersonaError("persona has no id")
    if calendar_raw.get("persona") != persona_id:
        raise PersonaError(f"calendar is for persona {calendar_raw.get('persona')!r}, not {persona_id!r}")
    profile = persona_raw.get("profile") or {}
    for key in ("profile_name", "gender", "nickname"):
        if not profile.get(key):
            raise PersonaError(f"persona profile lacks {key!r}")

    facts_by_id: dict[str, Fact] = {}

    def register(fact: Fact) -> None:
        if not fact.id or not fact.text:
            raise PersonaError(f"fact without id or text near {fact.event_id or 'persona card'}")
        if fact.id in facts_by_id:
            raise PersonaError(f"duplicate fact id {fact.id!r}")
        if fact.id.startswith(IMPROVISED_PREFIX):
            raise PersonaError(f"fact id {fact.id!r}: ids starting with {IMPROVISED_PREFIX!r} are given out by the ledger")
        facts_by_id[fact.id] = fact

    stable_facts = []
    for item in persona_raw.get("stable_facts") or []:
        fact = Fact(id=str(item.get("id") or ""), text=str(item.get("text") or ""), kind=str(item.get("kind") or "fact"), day=0)
        register(fact)
        stable_facts.append(fact)

    days: list[Day] = []
    seen_days: set[int] = set()
    for day_raw in calendar_raw.get("days") or []:
        number = int(day_raw.get("day") or 0)
        if number < 1 or number in seen_days:
            raise PersonaError(f"bad or repeated day number {number}")
        seen_days.add(number)
        events = []
        for event_raw in day_raw.get("events") or []:
            event_id = str(event_raw.get("id") or "")
            share = str(event_raw.get("share") or "normal")
            if share not in SHARE_LEVELS:
                raise PersonaError(f"event {event_id!r}: share must be one of {SHARE_LEVELS}")
            facts = []
            for fact_raw in event_raw.get("facts") or []:
                fact = Fact(
                    id=str(fact_raw.get("id") or ""),
                    text=str(fact_raw.get("text") or ""),
                    kind=str(fact_raw.get("kind") or "event"),
                    day=number,
                    event_id=event_id,
                    supersedes=str(fact_raw.get("supersedes") or ""),
                )
                register(fact)
                facts.append(fact)
            if not event_id or not facts:
                raise PersonaError(f"day {number}: an event needs an id and at least one fact")
            event_time = str(event_raw.get("time") or "day")
            try:
                known_from_minute(event_time)
            except ValueError as exc:
                raise PersonaError(f"event {event_id!r}: {exc}") from exc
            events.append(
                Event(
                    id=event_id,
                    day=number,
                    time=event_time,
                    share=share,
                    summary=str(event_raw.get("summary") or ""),
                    facts=tuple(facts),
                )
            )
        mood_changes = []
        for change in day_raw.get("mood_changes") or []:
            change_time, change_mood = str(change.get("time") or ""), str(change.get("mood") or "")
            try:
                known_from_minute(change_time)
            except ValueError as exc:
                raise PersonaError(f"day {number}: mood change: {exc}") from exc
            if not change_mood:
                raise PersonaError(f"day {number}: a mood change at {change_time!r} has no mood")
            mood_changes.append((change_time, change_mood))
        days.append(
            Day(
                day=number, mood=str(day_raw.get("mood") or ""), events=tuple(events), mood_changes=tuple(mood_changes),
                schedule=_day_schedule(day_raw.get("schedule"), number),
            )
        )
    days.sort(key=lambda day: day.day)
    if [day.day for day in days] != list(range(1, len(days) + 1)):
        raise PersonaError("calendar days must be 1..N without gaps")

    for fact in facts_by_id.values():
        if not fact.supersedes:
            continue
        target = facts_by_id.get(fact.supersedes)
        if target is None:
            raise PersonaError(f"fact {fact.id!r} supersedes unknown fact {fact.supersedes!r}")
        if target.day >= fact.day:
            raise PersonaError(f"fact {fact.id!r} must come on a later day than the fact it supersedes")

    weekday = int(calendar_raw.get("starts_on_weekday", 0))
    if not 0 <= weekday <= 6:
        raise PersonaError("starts_on_weekday must be 0 (Monday) to 6 (Sunday)")
    return Persona(
        id=persona_id,
        profile={key: str(profile[key]) for key in ("profile_name", "gender", "nickname")},
        card=str(persona_raw.get("card") or ""),
        speaking_style=[str(item) for item in persona_raw.get("speaking_style") or []],
        stable_facts=stable_facts,
        days=days,
        starts_on_weekday=weekday,
        facts_by_id=facts_by_id,
        install=_install(persona_raw.get("install")),
    )


#: The calendar day she installs the companion on: every run begins with it, so it is the first.
INSTALL_DAY = 1


def _install(raw: Any) -> Install | None:
    """A persona's ``install``: on day 1, why, and on what. Absent is None; anything else wrong is refused."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"day", "why", "device"}:
        raise PersonaError("'install' is an object with 'day', 'why' and 'device'")
    if raw.get("day") != INSTALL_DAY:
        raise PersonaError(f"'install.day' must be {INSTALL_DAY}: a run begins on the day she installs the companion")
    why, device = str(raw.get("why") or "").strip(), str(raw.get("device") or "").strip()
    if not why or not device:
        raise PersonaError("'install' needs 'why' and 'device'")
    return Install(why=why, device=device)


def _clock_time(value: Any, where: str) -> str:
    """A clock time written as ``HH:MM`` (``7:00`` reads as ``07:00``), or an error."""
    text = str(value or "")
    match = _CLOCK_TIME.match(text)
    if match is None:
        raise PersonaError(f"{where}: {value!r} is not a clock time such as '21:10'")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _day_schedule(raw: Any, day: int) -> DaySchedule:
    """A calendar day's ``schedule``: ``busy`` stretches and ``slots`` of its own, checked."""
    if raw is None:
        return DaySchedule()
    if not isinstance(raw, dict) or set(raw) - {"busy", "slots", "_note"}:
        raise PersonaError(f"day {day}: 'schedule' is an object with 'busy' and 'slots' (and a '_note')")
    busy = []
    for item in raw.get("busy") or []:
        if not isinstance(item, list) or len(item) != 2:
            raise PersonaError(f"day {day}: a busy stretch is [from, to]")
        start, end = (_clock_time(value, f"day {day}: busy") for value in item)
        if start == end:
            raise PersonaError(f"day {day}: a busy stretch from {start} to {end} is empty")
        busy.append((start, end))
    slots = []
    for item in raw.get("slots") or []:
        if not isinstance(item, list) or len(item) != 4:
            raise PersonaError(f"day {day}: a slot is [kind, from, to, chance]")
        kind, start, end, chance = item
        if kind not in SLOT_KINDS or kind in {slot[0] for slot in slots}:
            raise PersonaError(f"day {day}: slot kind {kind!r} is not one of {list(SLOT_KINDS)}, or comes twice")
        start, end = _clock_time(start, f"day {day}: slot"), _clock_time(end, f"day {day}: slot")
        if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0.0 <= chance <= 1.0 or start == end:
            raise PersonaError(f"day {day}: slot {kind!r} needs a chance between 0 and 1 and a window that is not empty")
        slots.append((str(kind), start, end, float(chance)))
    return DaySchedule(busy=tuple(busy), slots=tuple(slots))


def load_persona(persona_id: str, *, data_dir: Path | None = None, calendar: str = "") -> Persona:
    """A persona with its life calendar. ``calendar`` names another calendar written for the same persona card."""
    directory = data_dir or paths.SIMUSER_DATA_DIR
    calendar = calendar or persona_id
    if not _DATA_NAME.match(persona_id) or not _DATA_NAME.match(calendar):
        # Both become file names below the data directory, nothing else.
        raise PersonaError("a persona and a calendar are named with letters, digits, '-' and '_'")
    return parse_persona(
        _read_json(directory / f"persona_{persona_id}.json"),
        _read_json(directory / f"calendar_{calendar}.json"),
    )


__all__ = [
    "IMPROVISED_PREFIX",
    "TIME_SLOTS",
    "Day",
    "DaySchedule",
    "Event",
    "Fact",
    "INSTALL_DAY",
    "Install",
    "Persona",
    "PersonaError",
    "known_from_minute",
    "load_persona",
    "parse_persona",
]
