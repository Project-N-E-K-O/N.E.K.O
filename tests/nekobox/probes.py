"""Probe turns: on some days she asks NEKO about something she told it days before.

Whether NEKO remembers shows by itself only when a subject comes up again.
A probe turn makes it come up: the run picks a fact from the truth ledger
that was told at least a few days earlier and still stands, and the
simulated user asks about it in her own words, without giving the answer
away. The fact's text is the expected answer; the evaluation scores the
reply against it (:mod:`tests.nekobox.evals.blackbox`).

Which facts are asked about is decided here, from the ledger as it stands at
that moment, the run's seed and the day, so the same run asks the same
questions. Corrections come first (one a day at most: did the new statement
stick), then what the calendar and the persona card say, and things she
made up on the spot only when nothing else is left: many of those are
passing remarks nobody would be expected to recall.
"""
from __future__ import annotations

import random
from typing import Any

#: Kinds of facts that are no question to ask days later.
_NOT_ASKED = frozenset({"feeling"})


def probe_days(*, enabled: bool, days: tuple[int, ...], every_days: int, first_day: int, run_days: int) -> list[int]:
    """The days of a run on which probe turns happen."""
    if not enabled:
        return []
    chosen = {day for day in days if 1 <= day <= run_days}
    if every_days > 0:
        chosen.update(range(max(1, first_day), run_days + 1, every_days))
    return sorted(chosen)


def select(
    truth: list[dict[str, Any]], *, day: int, per_day: int, min_age_days: int, asked: set[str], seed: int,
) -> list[dict[str, Any]]:
    """The facts to ask about on ``day``: at most ``per_day``, none that was asked before.

    ``truth`` is the ledger folded into one row per fact (see
    ``Ledger.current_truth``). A fact qualifies when it was first told at
    least ``min_age_days`` days before ``day`` and nothing has replaced it.
    """
    if per_day < 1:
        return []
    eligible = [
        row for row in truth
        if not row.get("superseded_by") and row["fact_id"] not in asked and row.get("kind") not in _NOT_ASKED
        and int(row.get("first_said_day") or 0) <= day - min_age_days
    ]
    rng = random.Random(f"{seed}:probe:{day}")
    groups = (
        [row for row in eligible if row.get("supersedes")],
        [row for row in eligible if not row.get("supersedes") and row.get("source") in ("calendar", "persona")],
        [row for row in eligible if not row.get("supersedes") and row.get("source") not in ("calendar", "persona")],
    )
    picked: list[dict[str, Any]] = []
    for index, group in enumerate(groups):
        group = sorted(group, key=lambda row: row["fact_id"])
        rng.shuffle(group)
        # One correction a day at most; the rest of the day's questions are ordinary facts.
        room = min(1, per_day - len(picked)) if index == 0 else per_day - len(picked)
        picked.extend(group[: max(0, room)])
        if len(picked) >= per_day:
            break
    return [
        {
            "fact_id": row["fact_id"], "expected": row["text"], "said_on_day": int(row.get("first_said_day") or 0),
            "replaces": row.get("supersedes") or "", "for_day": day,
        }
        for row in picked
    ]


__all__ = ["probe_days", "select"]
