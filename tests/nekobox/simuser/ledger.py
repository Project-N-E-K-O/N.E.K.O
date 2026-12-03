"""The truth ledger: every fact the simulated user has told NEKO, and when.

The evaluation phase scores NEKO's memory against this file, so it is the
standard answer of a run. One entry per disclosure:

- which fact (a calendar or persona fact id, or an ``improvised-N`` id for
  something the simulated user made up on the spot),
- the fact's own text, and the message it was said in,
- the simulated time, the simulated day, the session and the turn,
- for a calendar fact, the day and event it belongs to,
- for a correction, which earlier fact it takes back (``supersedes``).

A fact can be disclosed more than once; each time is an entry, with
``first_disclosure`` telling them apart. :meth:`Ledger.current_truth` folds
the entries into what is true at the end: superseded facts are marked as
such, not removed, because "she first said X and later corrected it to Y" is
itself something a memory system should get right.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox.simuser.persona import Fact, Persona

IMPROVISED_PREFIX = "improvised-"


@dataclass
class LedgerEntry:
    seq: int
    fact_id: str
    text: str
    kind: str
    source: str  # "calendar" | "persona" | "improvised"
    sim_time: str
    sim_day: int
    session_id: str
    turn_index: int
    message: str
    fact_day: int = 0
    event_id: str = ""
    supersedes: str = ""
    first_disclosure: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Ledger:
    """Append-only, mirrored to a JSONL file as it grows."""

    persona: Persona
    path: Path | None = None
    entries: list[LedgerEntry] = field(default_factory=list)
    _improvised: dict[str, Fact] = field(default_factory=dict)

    # ----------------------------------------------------------------- recording

    def _append(self, entry: LedgerEntry) -> LedgerEntry:
        self.entries.append(entry)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
        return entry

    def disclosed_ids(self) -> set[str]:
        return {entry.fact_id for entry in self.entries}

    def record_fact(
        self,
        fact_id: str,
        *,
        sim_time: dt.datetime,
        sim_day: int,
        session_id: str,
        turn_index: int,
        message: str,
    ) -> LedgerEntry | None:
        """Record that a known fact was said. Returns None for an unknown id."""
        fact = self.persona.facts_by_id.get(fact_id) or self._improvised.get(fact_id)
        if fact is None:
            return None
        if fact_id.startswith(IMPROVISED_PREFIX):
            source = "improvised"
        else:
            source = "calendar" if fact.day else "persona"
        return self._append(
            LedgerEntry(
                seq=len(self.entries) + 1,
                fact_id=fact.id,
                text=fact.text,
                kind=fact.kind,
                source=source,
                sim_time=sim_time.isoformat(timespec="seconds"),
                sim_day=sim_day,
                session_id=session_id,
                turn_index=turn_index,
                message=message,
                fact_day=fact.day,
                event_id=fact.event_id,
                supersedes=fact.supersedes,
                first_disclosure=fact.id not in self.disclosed_ids(),
            )
        )

    def record_improvised(
        self,
        text: str,
        *,
        sim_time: dt.datetime,
        sim_day: int,
        session_id: str,
        turn_index: int,
        message: str,
    ) -> LedgerEntry | None:
        """Record a concrete fact the simulated user invented in this message."""
        text = text.strip()
        if not text:
            return None
        fact = Fact(
            id=f"{IMPROVISED_PREFIX}{len(self._improvised) + 1}",
            text=text,
            kind="improvised",
            day=sim_day,
        )
        self._improvised[fact.id] = fact
        return self.record_fact(
            fact.id, sim_time=sim_time, sim_day=sim_day, session_id=session_id, turn_index=turn_index, message=message
        )

    # ------------------------------------------------------------------- reading

    def improvised_facts(self) -> list[Fact]:
        return list(self._improvised.values())

    def notes(self, *, limit: int = 80) -> list[str]:
        """What she has said so far, newest last: the simulated user's own notes."""
        seen: set[str] = set()
        lines: list[str] = []
        for entry in self.entries:
            if entry.fact_id in seen:
                continue
            seen.add(entry.fact_id)
            lines.append(f"[第{entry.sim_day}天] {entry.text}")
        return lines[-limit:]

    def current_truth(self) -> list[dict[str, Any]]:
        """One row per disclosed fact, with whether a later disclosure superseded it."""
        superseded_by: dict[str, str] = {}
        for entry in self.entries:
            if entry.supersedes and entry.supersedes in self.disclosed_ids():
                superseded_by[entry.supersedes] = entry.fact_id
        rows: dict[str, dict[str, Any]] = {}
        for entry in self.entries:
            row = rows.get(entry.fact_id)
            if row is None:
                rows[entry.fact_id] = {
                    "fact_id": entry.fact_id,
                    "text": entry.text,
                    "kind": entry.kind,
                    "source": entry.source,
                    "first_said_at": entry.sim_time,
                    "first_said_day": entry.sim_day,
                    "times_said": 1,
                    "supersedes": entry.supersedes,
                    "superseded_by": superseded_by.get(entry.fact_id, ""),
                }
            else:
                row["times_said"] += 1
        return list(rows.values())

    def summary(self) -> dict[str, Any]:
        truth = self.current_truth()
        return {
            "entries": len(self.entries),
            "distinct_facts": len(truth),
            "by_source": {
                source: sum(1 for row in truth if row["source"] == source)
                for source in ("calendar", "persona", "improvised")
            },
            "corrections_said": sum(1 for row in truth if row["supersedes"]),
            "facts_superseded": sum(1 for row in truth if row["superseded_by"]),
        }


__all__ = ["IMPROVISED_PREFIX", "Ledger", "LedgerEntry"]
