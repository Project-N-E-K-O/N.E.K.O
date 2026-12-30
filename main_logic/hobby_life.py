"""Optional studio metadata in the same transaction as the original v1 book."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date
from typing import TYPE_CHECKING

from . import hobby_motivation as motivation

if TYPE_CHECKING:
    from .hobby_ledger import HobbyLedger, Work
    from .hobby_memories import Source
    from .hobby_series import Link


_STATE = """CREATE TABLE hobby_life (
    slot INTEGER PRIMARY KEY CHECK(slot=1), state TEXT NOT NULL, selection INTEGER
)"""
_CLOCK = """CREATE TABLE hobby_clock (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    overnight_end REAL, rest_until REAL, rest_round INTEGER NOT NULL,
    cover_seconds REAL NOT NULL, journal_seconds REAL NOT NULL, day INTEGER NOT NULL, resting INTEGER NOT NULL,
    selection INTEGER NOT NULL, seconds REAL
)"""
_TIMES = ("overnight_end", "rest_until", "rest_round")
_POSITION = "SELECT b.selection,w.seconds FROM book b LEFT JOIN works w ON w.id=b.active"
_ENTRIES = """CREATE TABLE hobby_choices (
    position INTEGER PRIMARY KEY, work_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('cover','journal')),
    origin TEXT CHECK(origin IN ('autonomous','manual')),
    protected INTEGER NOT NULL CHECK(protected IN (0,1)),
    rested INTEGER NOT NULL CHECK(rested IN (0,1)),
    feedback TEXT CHECK(feedback IN ('encourage','redirect')),
    revision INTEGER NOT NULL CHECK(revision>0)
)"""


def _progress(state: motivation.Motivation) -> tuple:
    return state.cover_seconds, state.journal_seconds, state.last_day, state.next == "rest"


@dataclass(frozen=True, slots=True)
class Entry:
    work_id: str
    origin: str | None = None
    protected: bool = True
    rested: bool = False
    feedback: str | None = None
    revision: int = 0

    @property
    def autonomous(self) -> bool:
        return self.origin == "autonomous"


class Store:
    """One view of optional tables, scoped to the caller's open book transaction."""

    def __init__(self, db: sqlite3.Connection):
        self._db = db
        self.active_story: tuple[str, Source | None] | None = None
        self.active_series: tuple[str, Link | None] | None = None
        self._clock: tuple | None = ()  # Unverified. None means confirmed empty.
        # Absent is a v1 book. Never overwrite a table with an unknown layout.
        self._schemas = dict(db.execute(
            "SELECT lower(name),sql FROM sqlite_master "
            "WHERE name COLLATE NOCASE IN ('hobby_life','hobby_choices','hobby_clock','hobby_memories','hobby_series')"
        ))

    def read(self) -> motivation.Motivation:
        if self._schemas.get("hobby_life") == _STATE:
            # Earlier writers know the work clock but not the recovery clock.
            # Read both positions in the same snapshot, never on a timer.
            query = "SELECT state FROM hobby_life WHERE slot=1"
            if self._schemas.get("hobby_clock") == _CLOCK:
                query = (
                    "SELECT h.state,c.overnight_end,c.rest_until,c.rest_round,c.cover_seconds,c.journal_seconds,"
                    "c.day,c.resting,c.selection=b.selection AND c.seconds IS w.seconds "
                    "FROM hobby_life h LEFT JOIN hobby_clock c USING(slot) "
                    "LEFT JOIN book b ON c.slot IS NOT NULL LEFT JOIN works w ON w.id=b.active WHERE h.slot=1"
                )
            row = self._db.execute(query).fetchone()
            if row:
                try:
                    raw = json.loads(row[0])
                    state = motivation.from_dict(raw)
                except (TypeError, ValueError, RecursionError):
                    return motivation.Motivation()
                if len(row) == 1 or row[3] is None:
                    self._clock = None
                elif row[-1] and row[4:-1] == _progress(state):
                    try:
                        state = motivation.from_dict(raw | dict(zip(_TIMES, row[1:4], strict=True)))
                        self._clock = row[1:-1]
                    except ValueError:
                        self._clock = ()  # A bad clock cannot erase earned progress.
                else:
                    self._clock = ()  # Never let selected() rebind stale evidence.
                return state
        return motivation.Motivation()

    def update(self, state: motivation.Motivation) -> None:
        if "hobby_life" not in self._schemas:
            if state == motivation.Motivation():
                return
            self._db.execute(_STATE)
            self._schemas["hobby_life"] = _STATE
        if self._schemas["hobby_life"] == _STATE:
            # Older readers reject the entire JSON if even one key is unknown.
            data = asdict(state)
            times = tuple(data.pop(key) for key in _TIMES)
            self._db.execute(
                "INSERT INTO hobby_life(slot,state) VALUES(1,?) ON CONFLICT(slot) DO UPDATE SET state=excluded.state "
                "WHERE state<>excluded.state", (json.dumps(data, allow_nan=False, separators=(",", ":")),),
            )
            clock = None if times == (None, None, 0) else times + _progress(state)
            if clock == self._clock or self._schemas.get("hobby_clock", _CLOCK) != _CLOCK:
                return
            if clock is not None:
                if "hobby_clock" not in self._schemas:
                    self._db.execute(_CLOCK)
                    self._schemas["hobby_clock"] = _CLOCK
                self._db.execute(
                    "INSERT OR REPLACE INTO hobby_clock SELECT 1,?,?,?,?,?,?,?,selection,seconds "
                    f"FROM ({_POSITION})", clock,
                )
            elif "hobby_clock" in self._schemas:
                self._db.execute("DELETE FROM hobby_clock WHERE slot=1")
            self._clock = clock

    def selected(self) -> None:
        """Only a visit can acknowledge a selection. Feedback and clock writes cannot."""
        if self._schemas.get("hobby_life") == _STATE:
            changed = self._db.execute(
                "UPDATE hobby_life SET selection=(SELECT selection FROM book) "
                "WHERE selection IS NOT (SELECT selection FROM book)"
            ).rowcount
            if changed and self._clock:
                self._db.execute(f"UPDATE hobby_clock SET (selection,seconds)=({_POSITION}) WHERE slot=1")

    def reconcile(self) -> None:
        """A v1 reader can switch away and back without recording a manual claim."""
        from .hobby_ledger import WORK_SECONDS

        if self._schemas.get("hobby_choices") != _ENTRIES:
            return
        if self._schemas.get("hobby_life") == _STATE:
            active, current, seen = self._db.execute(
                "SELECT b.active,b.selection,s.selection FROM book b LEFT JOIN hobby_life s ON s.slot=1"
            ).fetchone()
            if seen == current:
                return
        else:
            active, current = self._db.execute("SELECT active,selection FROM book").fetchone()
            seen = None
        # One switch identifies its target. A v1 user may also have selected
        # a shelved draft and returned to the same work. Preserve both then.
        for (work_id,) in self._db.execute(f"SELECT id FROM works WHERE seconds<{WORK_SECONDS}"):
            if work_id == active or seen != current - 1:
                self.protect(work_id)
        self.selected()

    def entry(self, work_id: str) -> Entry:
        if self._schemas.get("hobby_choices") == _ENTRIES:
            row = self._db.execute(
                "SELECT origin,protected,rested,feedback,revision FROM hobby_choices WHERE work_id=?",
                (work_id,),
            ).fetchone()
            if row:
                origin, protected, rested, feedback, revision = row
                return Entry(work_id, origin, origin != "autonomous" or bool(protected),
                             bool(rested), feedback, revision)
        return Entry(work_id)

    def _save(self, item: Entry) -> None:
        if "hobby_choices" not in self._schemas:
            self._db.execute(_ENTRIES)
            self._schemas["hobby_choices"] = _ENTRIES
        # A draft can leave works for the read-only archive. Neither moving it
        # nor correcting a response should change its kind or original order.
        self._db.execute(
            "INSERT INTO hobby_choices(work_id,kind,origin,protected,rested,feedback,revision) "
            "SELECT id,kind,?,?,?,?,? FROM works WHERE id=? ON CONFLICT(work_id) DO UPDATE SET "
            "protected=excluded.protected,rested=excluded.rested,feedback=excluded.feedback,revision=excluded.revision",
            (item.origin, item.protected, item.rested, item.feedback, item.revision + 1, item.work_id),
        )

    def protect(self, work_id: str) -> None:
        """A user's claim survives further autonomous visits and withdrawal of a goal."""
        item = self.entry(work_id)
        if not item.protected or item.rested:
            self._save(replace(item, protected=True, rested=False))

    def rest(self, work_id: str) -> bool:
        """Shelve a known free draft, without removing it from the book."""
        from .hobby_ledger import WORK_SECONDS

        item = self.entry(work_id)
        if not item.autonomous or item.protected or item.rested:
            return False
        if not self._db.execute("SELECT 1 FROM works WHERE id=? AND seconds<?", (work_id, WORK_SECONDS)).fetchone():
            return False
        self._save(replace(item, rested=True))
        return True

    def insert(self, work_id: str, *, manual: bool) -> None:
        """Only a new draft can establish its origin. Resume cannot invent one."""
        if self._schemas.get("hobby_choices", _ENTRIES) != _ENTRIES or self.entry(work_id).revision:
            return
        # Even a never-advanced legacy draft already has a title and body.
        if self._db.execute(
            "SELECT 1 FROM works WHERE id=? AND seconds=0 AND title='' AND content=''", (work_id,),
        ).fetchone():
            self._save(Entry(work_id, "manual" if manual else "autonomous", protected=manual))


def react(
    ledger: HobbyLedger, work: Work, revision: int, feedback: str | None, *,
    day: date, authorized: Callable[[], bool],
) -> bool:
    """Replace one current vote and its effect together. A clear keeps the revision fence."""
    if (type(work.id) is not str or type(work.selection) is not int or type(day) is not date
            or type(revision) is not int or not 0 <= revision < 2**63 - 1
            or feedback not in ("encourage", "redirect", None)):
        return False
    with ledger._db(write=True) as db:
        # The click itself may have queued a credit that advanced the draft.
        # Compare the displayed stage under the same write lock as the vote.
        row = ledger._selected_stage_row(db, expected=work)
        if row is None:
            return False
        store = Store(db)
        item = store.entry(work.id)
        if (item.revision != revision or item.feedback == feedback or item.rested
                or store._schemas.get("hobby_choices", _ENTRIES) != _ENTRIES
                or store._schemas.get("hobby_life", _STATE) != _STATE or authorized() is not True):
            return False
        store._save(replace(item, feedback=feedback))
        # Recompute from the works, not clicks. Clearing the newest opinion
        # brings back the previous one without keeping a second history.
        recent = db.execute(
            "SELECT feedback FROM hobby_choices "
            "WHERE kind=? AND feedback IS NOT NULL ORDER BY position DESC LIMIT ?",
            (row["kind"], motivation.FEEDBACK_WINDOW),
        )
        state = motivation.feedback(
            store.read(), kind=row["kind"], recent=tuple(r[0] for r in recent), day=day, reaction=feedback,
        )
        store.update(state)
    return True
