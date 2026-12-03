"""Persona card and life calendar of a simulated user: loading and checking.

Both are fixed data files in ``tests/nekobox/simuser/data/``:

- ``persona_<id>.json`` -- who the person is, how they talk, and the stable
  facts about them (each with an id).
- ``calendar_<id>.json`` -- what happens to them on each simulated day. Every
  event carries facts, each with an id; a fact with ``supersedes`` takes back
  or corrects one said on an earlier day.

Fact ids are what ties a sentence the simulated user says to an entry of the
truth ledger, so the loader checks they are unique and that every
``supersedes`` points at a fact from an earlier day.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import paths

SHARE_LEVELS = ("eager", "normal", "reluctant")
#: Ids of facts the simulated user made up during a run. The ledger numbers
#: them; no fact of a persona card or calendar may use the prefix.
IMPROVISED_PREFIX = "improvised-"


class PersonaError(ValueError):
    """A persona or calendar file is malformed."""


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


@dataclass(frozen=True)
class Day:
    day: int
    mood: str
    events: tuple[Event, ...]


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
            events.append(
                Event(
                    id=event_id,
                    day=number,
                    time=str(event_raw.get("time") or "day"),
                    share=share,
                    summary=str(event_raw.get("summary") or ""),
                    facts=tuple(facts),
                )
            )
        days.append(Day(day=number, mood=str(day_raw.get("mood") or ""), events=tuple(events)))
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
    )


def load_persona(persona_id: str, *, data_dir: Path | None = None) -> Persona:
    directory = data_dir or paths.SIMUSER_DATA_DIR
    return parse_persona(
        _read_json(directory / f"persona_{persona_id}.json"),
        _read_json(directory / f"calendar_{persona_id}.json"),
    )


__all__ = ["IMPROVISED_PREFIX", "Day", "Event", "Fact", "Persona", "PersonaError", "load_persona", "parse_persona"]
