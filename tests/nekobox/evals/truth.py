"""The truth of a run, read from its ledger: facts, when each was said, and what was taken back.

The ledger has one row per disclosure. Here they are folded into one
:class:`TruthFact` per fact, with every time it was said, and one
:class:`Correction` per fact that replaced an earlier one *that she had
actually said* (a correction of something she never told is just a fact).

A fact is "current" on a day when it has been said by then and nothing said
by then has replaced it. The standard answer for a day is its current facts;
a replaced fact is still part of the truth as "what she said first", and the
product is checked for having let go of it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import records
from tests.nekobox.evals.cleaning import scrub_deep


@dataclass(frozen=True)
class Disclosure:
    """One time a fact was said."""

    ledger_seq: int
    sim_day: int
    sim_time: str
    session_id: str
    turn_index: int
    message: str


@dataclass
class TruthFact:
    fact_id: str
    text: str
    kind: str
    source: str  # "calendar" | "persona" | "improvised"
    said: list[Disclosure] = field(default_factory=list)
    #: The fact this one takes back, when that one had been said; "" otherwise.
    supersedes: str = ""
    #: The fact that took this one back, and the day it did; "" and 0 while it stands.
    superseded_by: str = ""
    superseded_on_day: int = 0

    @property
    def first_day(self) -> int:
        return self.said[0].sim_day

    @property
    def first_time(self) -> str:
        return self.said[0].sim_time

    def current_on(self, day: int) -> bool:
        """Said by the end of ``day`` and not taken back by then."""
        return self.first_day <= day and not (self.superseded_by and self.superseded_on_day <= day)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id, "text": self.text, "kind": self.kind, "source": self.source,
            "first_said_day": self.first_day, "first_said_at": self.first_time, "times_said": len(self.said),
            "supersedes": self.supersedes, "superseded_by": self.superseded_by,
            "superseded_on_day": self.superseded_on_day,
        }


@dataclass(frozen=True)
class Correction:
    """She said ``old`` and later replaced it with ``new``."""

    old: TruthFact
    new: TruthFact

    @property
    def day(self) -> int:
        return self.new.first_day


@dataclass(frozen=True)
class SentImage:
    image_id: str
    caption: str
    depicts: tuple[str, ...]
    facts: tuple[str, ...]
    sim_day: int
    sim_time: str
    session_id: str
    turn_index: int


@dataclass
class Truth:
    facts: dict[str, TruthFact]
    corrections: list[Correction]
    images: list[SentImage]

    def said_by(self, day: int) -> list[TruthFact]:
        return [fact for fact in self.facts.values() if fact.first_day <= day]

    def current_on(self, day: int) -> list[TruthFact]:
        return [fact for fact in self.facts.values() if fact.current_on(day)]

    def summary(self) -> dict[str, Any]:
        by_source: dict[str, int] = {}
        for fact in self.facts.values():
            by_source[fact.source] = by_source.get(fact.source, 0) + 1
        return {
            "facts": len(self.facts), "by_source": by_source, "corrections": len(self.corrections),
            "images": len(self.images),
        }


def build_truth(entries: list[dict[str, Any]]) -> Truth:
    """Fold ledger rows into facts, corrections and pictures. Rows are taken in the order given."""
    facts: dict[str, TruthFact] = {}
    images: list[SentImage] = []
    for entry in entries:
        if entry.get("source") == "image":
            images.append(SentImage(
                image_id=str(entry.get("image_id") or ""), caption=str(entry.get("text") or ""),
                depicts=tuple(str(item) for item in entry.get("image_depicts") or ()),
                facts=tuple(str(item) for item in entry.get("image_facts") or ()),
                sim_day=int(entry.get("sim_day") or 0), sim_time=str(entry.get("sim_time") or ""),
                session_id=str(entry.get("session_id") or ""), turn_index=int(entry.get("turn_index") or 0),
            ))
            continue
        fact_id = str(entry.get("fact_id") or "")
        if not fact_id:
            continue
        fact = facts.get(fact_id)
        if fact is None:
            fact = facts[fact_id] = TruthFact(
                fact_id=fact_id, text=str(entry.get("text") or ""), kind=str(entry.get("kind") or ""),
                source=str(entry.get("source") or ""),
            )
            claimed = str(entry.get("supersedes") or "")
            # A correction of something she had told. One of something she never told is news like any other.
            if claimed and claimed in facts:
                fact.supersedes = claimed
        fact.said.append(Disclosure(
            ledger_seq=int(entry.get("seq") or 0), sim_day=int(entry.get("sim_day") or 0),
            sim_time=str(entry.get("sim_time") or ""), session_id=str(entry.get("session_id") or ""),
            turn_index=int(entry.get("turn_index") or 0), message=str(entry.get("message") or ""),
        ))
    corrections: list[Correction] = []
    for fact in facts.values():
        if fact.supersedes:
            old = facts[fact.supersedes]
            # The first correction stands as the one that took it back; a second one corrects the first.
            if not old.superseded_by:
                old.superseded_by = fact.fact_id
                old.superseded_on_day = fact.first_day
            corrections.append(Correction(old=old, new=fact))
    return Truth(facts=facts, corrections=corrections, images=images)


def load_truth(run_dir: Path) -> Truth:
    return build_truth([scrub_deep(row) for row in records.iter_jsonl(records.record_dir(run_dir) / "ledger.jsonl")])


__all__ = ["Correction", "Disclosure", "SentImage", "Truth", "TruthFact", "build_truth", "load_truth"]
