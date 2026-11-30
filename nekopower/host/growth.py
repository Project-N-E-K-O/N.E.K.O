# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""How far a task agent that lasts has come: its level, and what is on record of how it works.

Everything here is counted from the ledger (design section 17.24): no model
is asked, nothing is stored but the moment a level was reached
(``agent_events``, ``level_up``), and nothing depends on it. A task agent
is not told its own level.

What is counted. The commissions of hers a task agent worked on, in its
sessions and in the copies made of them (``SESSIONS_OF_AGENT``), as its
record has them (``Ledger.resume``), but for those filed because another
session wrote to it (``source`` ``session``): two task agents writing to
one another would raise each other's level. Those of the task agents it
started are part of the commission they were started for.

The level is a matter of one number, how many of them it has done:
level ``n`` is reached with ``n * (n - 1) / 2`` done (1, 3, 6, 10, 15...).
That number only grows (a commission that is done stays done, none is
deleted, and a task agent that takes over another counts what that one
did), so a level is never lost.

What its record says of how it works is four shares, each of commissions
out of commissions, and never a score made up from them:

* ``reliable`` - done, of those that were done, failed or got stuck.
  One the user stopped is in neither: the user changed their mind.
* ``clean`` - of those done, the ones done in one go: never taken up
  again after failing or getting stuck, and never sent back by an
  inspector.
* ``independent`` - of those done, the ones in which it never stopped to
  ask the user a question of its own. Being asked for a permission is a
  matter of the settings and is not counted.
* ``social`` - of those done, the ones in which it worked with another
  task agent: handed over by a leader, or it started task agents or a
  team, or wrote to another session.

A share of fewer than ``MIN_SAMPLE`` commissions is not told (None): one
out of one says nothing. Besides: how long it was at work on one it did
(the median, ``pace_seconds``), how many it did in a row, and what it
did as which preset (``mastery``). How many in a row is counted by the
order in which commissions came to be done, failed or stuck, read from
their events: one that failed and was done later ended the run it
failed in.

The functions that read run on the ledger's thread, in the transaction of
whoever calls them.
"""

from __future__ import annotations

import json
import sqlite3
from math import isqrt
from statistics import median
from typing import Any

# The sessions a task agent's work was done in: its own, and the copies made of them
# (and of those), in which a commission of one may have been carried on.
SESSIONS_OF_AGENT = (
    "WITH RECURSIVE mine(id) AS (SELECT id FROM sessions WHERE agent_id = ? "
    "UNION SELECT f.id FROM sessions f JOIN mine ON f.forked_from = mine.id WHERE f.kind = 'fork') "
)
# Which commissions (``c``) count for a task agent, ``mine`` being its sessions.
COUNTED = "c.session_id IN (SELECT id FROM mine) AND c.parent_id IS NULL AND c.source != 'session'"
# The task agent a session's work counts for: its own, or for a copy, that of the session it was
# copied from (a copy of a copy likewise). Given the session's id; no row for one that has none.
AGENT_OF_SESSION = (
    "WITH RECURSIVE up(agent_id, forked_from, kind, depth) AS ("
    "SELECT agent_id, forked_from, kind, 0 FROM sessions WHERE id = ? "
    "UNION ALL SELECT s.agent_id, s.forked_from, s.kind, up.depth + 1 FROM sessions s JOIN up ON s.id = up.forked_from "
    "WHERE up.kind = 'fork' AND up.agent_id IS NULL AND up.depth < 64) "
    "SELECT agent_id FROM up WHERE agent_id IS NOT NULL ORDER BY depth LIMIT 1"
)

# Fewer commissions than this say nothing of how it works: the share is not told.
MIN_SAMPLE = 3
# From which level on she is told that one was reached (``reports.with_level_up``). Not the
# one below: every task agent reaches level 2 with the first commission it does, and one made
# for a single commission does little more, so nearly every such report would say so.
TOLD_FROM = 3
# The kinds of question that are a task agent's own (``question_kind`` of a ``status`` event):
# what it asked with its tool, and a report that asks. Not a request for approval, nor what the
# host asks of its own accord.
OWN_QUESTIONS: frozenset[str] = frozenset({"questions", "report"})
# What a task agent can have earned, the one that stands highest first: its title is the
# first of these it has. Each is a plain matter of what is on record (``_badges``).
BADGES: tuple[str, ...] = (
    "streak_10",
    "veteran",
    "team_player",
    "flawless",
    "versatile",
    "traveler",
    "marathon",
    "streak_5",
    "comeback",
    "first_job",
)
VETERAN_DAYS = 30
VETERAN_DONE = 10
TEAM_PLAYER_DONE = 10
FLAWLESS_PASSED = 5
VERSATILE_PRESETS = 3
TRAVELER_PROJECTS = 3
MARATHON_SECONDS = 3600.0

_EVENTS = ("status", "inspected", "subagent_started", "team_formed", "resting", "rest_over", "woken")
_CHUNK = 400


def level_of(done: int) -> int:
    """Return the level of a task agent that has done ``done`` commissions: 1 with none."""
    return (1 + isqrt(1 + 8 * max(int(done), 0))) // 2


def done_for(level: int) -> int:
    """Return how many commissions done it takes to reach ``level``."""
    level = max(int(level), 1)
    return level * (level - 1) // 2


def standing(done: int) -> dict[str, int]:
    """Return ``{"level", "done", "since", "next"}``: the level, and how many done it began and ends with."""
    done = max(int(done), 0)
    level = level_of(done)
    return {"level": level, "done": done, "since": done_for(level), "next": done_for(level + 1)}


def read_done(conn: sqlite3.Connection, agent_id: str) -> int:
    """Return how many commissions a task agent has done, as its level counts them."""
    # (Begun, as what ``read_growth`` counts: a ledger of an early build may hold one that is
    # done and was never on record as begun, and the two are not to tell different levels.)
    row = conn.execute(
        f"{SESSIONS_OF_AGENT}SELECT COUNT(*) AS done FROM commissions c "
        f"WHERE {COUNTED} AND c.started_at IS NOT NULL AND c.status = 'done'",
        (agent_id,),
    ).fetchone()
    return int(row["done"])


def read_agent_of(conn: sqlite3.Connection, session_id: str | None) -> str | None:
    """Return the id of the task agent a session's work counts for; None for one that counts for none."""
    if not session_id:
        return None
    row = conn.execute(AGENT_OF_SESSION, (session_id,)).fetchone()
    return str(row["agent_id"]) if row is not None and row["agent_id"] else None


def _payload(text: Any) -> dict[str, Any]:
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class _Job:
    """What is on record of one commission, as far as it is counted here."""

    __slots__ = ("asked", "at_work", "passed", "retaken", "sent_back", "since", "with_others")

    def __init__(self, handed: bool) -> None:
        self.retaken = False
        self.sent_back = False
        # An inspector let it pass: not one that could not be started or gave no verdict.
        self.passed = False
        self.asked = False
        self.with_others = handed
        # How long somebody was at work on it, and since when somebody is.
        self.at_work = 0.0
        self.since: float | None = None

    def take(self, ts: float, kind: str, payload: dict[str, Any]) -> None:
        """Take in one event of it, in the order they were written."""
        if kind == "status":
            before, after = payload.get("from"), payload.get("to")
            if before in ("failed", "blocked") and after in ("working", "queued"):
                self.retaken = True
            if after == "waiting_user" and payload.get("question_kind") in OWN_QUESTIONS:
                self.asked = True
            if before == "working":
                self._pause(ts)
            if after == "working":
                self.since = ts
        elif kind == "resting":
            self._pause(ts)
        elif kind in ("rest_over", "woken"):
            if self.since is None:
                self.since = ts
        elif kind == "inspected":
            if payload.get("verdict") == "pass":
                self.passed = True
            elif payload.get("verdict") == "fail":
                self.sent_back = True
        else:
            self.with_others = True

    def _pause(self, ts: float) -> None:
        if self.since is not None:
            self.at_work += max(ts - self.since, 0.0)
            self.since = None

    @property
    def in_one_go(self) -> bool:
        return not self.retaken and not self.sent_back


def _share(part: int, of: int) -> dict[str, Any]:
    """Return ``{"part", "of", "value"}``: a share in whole percent, None of fewer than ``MIN_SAMPLE``."""
    return {"part": part, "of": of, "value": round(100 * part / of) if of >= MIN_SAMPLE else None}


def _badges(
    *, done: int, best: int, days: int, others: int, passed: int, presets: int, projects: int, longest: float, comeback: bool
) -> list[str]:
    earned = {
        "first_job": done >= 1,
        "streak_5": best >= 5,
        "streak_10": best >= 10,
        "comeback": comeback,
        "versatile": presets >= VERSATILE_PRESETS,
        "traveler": projects >= TRAVELER_PROJECTS,
        "team_player": others >= TEAM_PLAYER_DONE,
        "flawless": passed >= FLAWLESS_PASSED,
        "marathon": longest >= MARATHON_SECONDS,
        "veteran": days >= VETERAN_DAYS and done >= VETERAN_DONE,
    }
    return [name for name in BADGES if earned[name]]


def read_growth(conn: sqlite3.Connection, agent_id: str, *, created_at: float, now: float, preset: str) -> dict[str, Any]:
    """Return what is on record of how far a task agent has come and how it works.

    ``{"level", "stats", "pace_seconds", "streak", "best_streak",
    "projects", "days", "mastery", "badges", "title"}``: its standing
    (``standing``); the four shares (``reliable``, ``clean``,
    ``independent``, ``social``), each ``{"part", "of", "value"}``; the
    median time it was at work on one it did, None with none; how many
    it did in a row up to now, and at most; how many projects those it
    worked on were of; how many days it has been there; how many it did
    as which preset, the most first (one on record with none, from
    before that was written, counts as ``preset``, the one it has
    now); what it has earned (``BADGES``, in that order), and the first
    of them, or None.
    """
    rows = conn.execute(
        f"{SESSIONS_OF_AGENT}SELECT c.id, c.status, c.project, c.preset, c.handed_by FROM commissions c "
        f"WHERE {COUNTED} AND c.started_at IS NOT NULL AND c.status IN ('done', 'failed', 'blocked') "
        "ORDER BY COALESCE(c.ended_at, c.updated_at), c.rowid",
        (agent_id,),
    ).fetchall()
    jobs = {str(row["id"]): _Job(bool(row["handed_by"])) for row in rows}
    ids = list(jobs)
    for start in range(0, len(ids), _CHUNK):
        some = ids[start : start + _CHUNK]
        holes = ", ".join("?" for _ in some)
        for event in conn.execute(
            f"SELECT commission_id, ts, type, payload FROM events WHERE commission_id IN ({holes}) "
            f"AND type IN ({', '.join('?' for _ in _EVENTS)}) ORDER BY commission_id, seq",
            [*some, *_EVENTS],
        ):
            jobs[str(event["commission_id"])].take(float(event["ts"]), str(event["type"]), _payload(event["payload"]))
        for wrote in conn.execute(
            f"SELECT DISTINCT from_commission FROM messages WHERE from_commission IN ({holes}) AND kind = 'note'", some
        ):
            jobs[str(wrote["from_commission"])].with_others = True

    done = [row for row in rows if row["status"] == "done"]
    did = [jobs[str(row["id"])] for row in done]
    # How many in a row, as it happened: by the order in which commissions came to be done,
    # failed or stuck, and not by how each stands now. One that failed and was done when it
    # was taken up again ended the run it failed in. Whether one was begun is likewise a
    # matter of when: one that failed before anybody began it ended no run then, and ends
    # none later for being taken up after all.
    streak = best = 0
    begun: set[str] = set()
    for outcome in conn.execute(
        f"{SESSIONS_OF_AGENT}SELECT e.commission_id AS id, json_extract(e.payload, '$.to') AS became FROM events e "
        f"JOIN commissions c ON c.id = e.commission_id WHERE {COUNTED} "
        "AND e.type = 'status' AND json_valid(e.payload) "
        "AND json_extract(e.payload, '$.to') IN ('working', 'done', 'failed', 'blocked') ORDER BY e.rowid",
        (agent_id,),
    ):
        if outcome["became"] == "working":
            begun.add(str(outcome["id"]))
        elif str(outcome["id"]) in begun:
            streak = streak + 1 if outcome["became"] == "done" else 0
            best = max(best, streak)
    by_preset: dict[str, int] = {}
    for row in done:
        name = str(row["preset"] or preset or "")
        by_preset[name] = by_preset.get(name, 0) + 1
    mastery = [
        {"preset": name, "done": count}
        for name, count in sorted(by_preset.items(), key=lambda item: (-item[1], item[0]))
        if name
    ]
    projects = len({str(row["project"]) for row in rows if row["project"]})
    days = int(max(now - created_at, 0.0) // 86400)
    others = sum(1 for job in did if job.with_others)
    badges = _badges(
        done=len(done),
        best=best,
        days=days,
        others=others,
        passed=sum(1 for job in did if job.passed and not job.sent_back),
        presets=len(mastery),
        projects=projects,
        longest=max((job.at_work for job in did), default=0.0),
        comeback=any(job.retaken for job in did),
    )
    return {
        "level": standing(len(done)),
        "stats": {
            "reliable": _share(len(done), len(rows)),
            "clean": _share(sum(1 for job in did if job.in_one_go), len(done)),
            "independent": _share(sum(1 for job in did if not job.asked), len(done)),
            "social": _share(others, len(done)),
        },
        "pace_seconds": float(median(job.at_work for job in did)) if did else None,
        "streak": streak,
        "best_streak": best,
        "projects": projects,
        "days": days,
        "mastery": mastery,
        "badges": badges,
        "title": badges[0] if badges else None,
    }
