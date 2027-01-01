"""Local hobby drafts and finished artifacts. Call off the voice event loop.

The host supplies a per-user directory, a stable character ID and *earned*
activity deltas. There are no background timers or implicit wall-clock gains.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, closing, contextmanager
from dataclasses import astuple, dataclass, field, replace
from datetime import date
from html import escape
from pathlib import Path
from threading import Event, Lock
from time import time
from uuid import uuid4
from weakref import WeakValueDictionary

from . import hobby_chapters, hobby_life, hobby_memories, hobby_motivation, hobby_neighbours, hobby_series, hobby_titles

_KINDS = ("cover", "journal")
_INCLINATIONS = {"restful": "journal", "playful": "cover"}
# The host may pass one already authorised utils.music_mood category. Keep
# only a many-to-one visual detail, never a reference to the listening event.
_MOTIFS = {
    "joyful": "bars",
    "intense": "bars",
    "calm": "waves",
    "tender": "waves",
    "sad": "waves",
    "unknown": None,
}
_ORNAMENTS = {
    "bars": "M525 29V39 M539 22V46 M553 26V42 M567 16V52 M581 23V45 M595 28V40 M609 19V49 M623 25V43 M637 30V38",
    "waves": "M521 28q10-12 20 0t20 0t20 0t20 0t20 0t20 0 M521 40q10-12 20 0t20 0t20 0t20 0t20 0t20 0",
}
_PALETTES = {
    "blue": ("#142342", "#3067a1", "#a8dbee", "#ffc85e"),
    "orange": ("#40223b", "#b8503f", "#f4a270", "#ffe194"),
    "mint": ("#163943", "#32796a", "#a4dac5", "#ffb989"),
}
_CHOICES = {
    "favorite": _KINDS,
    "palette": tuple(_PALETTES),
    "next_palette": tuple(_PALETTES),
    "style": ("gentle", "playful"),
    "cover_style": ("gentle", "playful"),
    "cover_title": ("gentle", "playful"),
    "journal_style": ("gentle", "playful"),
}
_STEP = 900
_FINISH = WORK_SECONDS = _STEP * 3
_UNLOCK = 2
FIRST_EXPANDED_EDITION = _UNLOCK + 1


def _stage_at(seconds: float) -> int:
    return 1 + int(seconds // _STEP)


def _needed_s(stage: int, seconds: float) -> int:
    """Round the work remaining at the last settlement up to whole seconds."""
    return math.ceil(stage * _STEP - seconds)


@dataclass(frozen=True, slots=True)
class WorkInfo:
    id: str
    kind: str
    title: str
    seconds: float
    created: date

    @property
    def stage(self) -> int:
        return _stage_at(self.seconds)

    @property
    def next_stage_seconds(self) -> int | None:
        """Whole seconds of credited work still needed, rounded up."""
        if type(self.seconds) not in (float, int) or not 0 <= self.seconds < _FINISH:
            return None
        return _needed_s(self.stage, self.seconds)

    @property
    def complete(self) -> bool:
        return self.seconds >= _FINISH

    @property
    def extension(self) -> str:
        return ".svg" if self.kind == "cover" else ".md"


@dataclass(frozen=True, slots=True, repr=False)
class Agenda:
    """The two open drafts and one promise, which can outlive its draft."""

    cover: WorkInfo | None
    journal: WorkInfo | None
    revision: int = 0
    naming_day: date | None = None
    naming_cover: WorkInfo | None = None
    latest_named: WorkInfo | None = None
    latest_alias: str | None = None


@dataclass(frozen=True, slots=True)
class PreferenceTarget:
    """The exact field and affected unfinished works shown for confirmation."""

    key: str
    value: str | None = None
    drafts: tuple[str, ...] = ()

    @classmethod
    def capture(cls, db: sqlite3.Connection, key: str) -> PreferenceTarget:
        drafts = ()
        if key != "favorite":
            # A draft may be on the shelf while the other hobby is active.
            kinds = _KINDS if key == "style" else ("journal" if key == "journal_style" else "cover",)
            drafts = tuple(row["id"] for row in db.execute(
                "SELECT id, kind FROM works WHERE seconds < ? ORDER BY id", (_FINISH,),
            ) if row["kind"] in kinds)
        return cls(key, _preferences(db).get(key), drafts)


@dataclass(frozen=True, slots=True, repr=False)
class CoverSample:
    """Local preconditions for one explicit reuse. Never store the SVG or emit these fields."""

    source: str
    digest: str
    palette: str
    draft: str | None
    previous: str | None
    ticket: object = field(default_factory=object, compare=False)
    requested: str | None = field(default=None, kw_only=True)
    previous_title: str | None = field(default=None, kw_only=True)
    requested_title: str | None = field(default=None, kw_only=True)

    @property
    def chosen(self) -> str:
        return self.palette if self.requested is None else self.requested

    def next_color(self, color: str, title: str | None = None) -> CoverSample | None:
        # Never reinterpret "next time" as recolouring a draft already begun.
        if self.draft is not None or color not in _PALETTES or not valid_preference("cover_title", title):
            return None
        return replace(self, requested=color, requested_title=title, ticket=object())

    @classmethod
    def capture(cls, work_id, title, content, edition, draft, previous, *, previous_title=None, shown=None):
        # The verified original supplies the paint. Name changes and a series
        # illustration belong to the exact print that earned the receipt.
        palette = _match("cover", title, content, 4, edition, displayed=shown is None)
        if palette not in _PALETTES or not valid_preference("next_palette", previous):
            return None
        return cls(work_id, _digest(content if shown is None else shown), palette, draft, previous,
                   previous_title=previous_title)

    def current(self, db: sqlite3.Connection) -> bool:
        if self.requested is not None and self.draft is not None:
            return False
        prefs = _preferences(db)
        if self.draft != _cover_draft(db) or prefs.get("next_palette") != self.previous:
            return False
        if self.requested_title is not None and (
            self.requested is None or not valid_preference("cover_title", self.requested_title)
            or prefs.get("cover_title") != self.previous_title
        ):
            return False
        source = db.execute(
            "SELECT * FROM works WHERE kind='cover' AND seconds>=? ORDER BY rowid DESC LIMIT 1",
            (_FINISH,),
        ).fetchone()
        return bool(
            source and source["id"] == self.source and source["seconds"] == _FINISH
            and type(source["content"]) is str and 0 < len(source["content"]) <= 32_768
            and _match("cover", source["title"], source["content"], 4, source["edition"]) == self.palette
            and _display_digest(db, source) == self.digest
        )


@dataclass(frozen=True, slots=True, repr=False)
class PaletteEcho:
    """Only two original covers can establish this relationship, never a preference alone."""

    title: str
    target: str
    ticket: object

    @classmethod
    def check(cls, db, sample: CoverSample, shown, row, palette):
        if (shown != (sample.source, sample.digest) or sample.palette != palette
                or row["id"] == sample.source or sample.draft not in (None, row["id"])):
            return None
        previous = db.execute(
            "SELECT * FROM works WHERE id=? AND kind='cover' AND seconds=? AND length(content)<=32768",
            (sample.source, _FINISH),
        ).fetchone()
        if (previous and previous["edition"] + 1 == row["edition"]
                and _display_digest(db, previous) == sample.digest
                and _match("cover", previous["title"], previous["content"], 4, previous["edition"]) == palette
                and _match("cover", row["title"], row["content"], 4, row["edition"]) == palette):
            title = _display_title(db, previous)
            if title != _display_title(db, row):
                return cls(title, row["id"], sample.ticket)
        return None


@dataclass(frozen=True, slots=True, repr=False)
class StageGoal:
    work_id: str
    selection: int
    stage: int
    version: int
    target: int | None

    @property
    def pending(self) -> bool:
        return self.target is not None and self.stage < self.target

    def changed(self, *, cancel: bool) -> StageGoal:
        if self.pending != cancel or self.stage not in (1, 2, 3):
            raise ValueError("invalid milestone transition")
        return StageGoal(
            self.work_id, self.selection, self.stage, self.version + 1,
            None if cancel else self.stage + 1,
        )


def _goal(db, row, selection: int) -> StageGoal | None:
    # Version-one books need no migration. A cancelled goal keeps its version
    # so a late writer cannot undo a second adoption of the same milestone.
    stage = _stage_at(row["seconds"])
    version, target = 0, None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage_goals'").fetchone():
        entry = db.execute(
            "SELECT version, target FROM stage_goals WHERE work_id=?", (row["id"],)
        ).fetchone()
        if entry:
            version, target = entry
            if (type(version) is not int or not 0 < version < 2**63 - 1
                    or target is not None and (type(target) is not int or not 2 <= target <= min(stage + 1, 4))):
                return None
    return StageGoal(row["id"], selection, stage, version, target)


@dataclass(frozen=True, slots=True, repr=False)
class StageBudget:
    """A local optimistic snapshot. Only earned seconds spend this allowance."""

    goal: StageGoal
    revision: str | None
    minutes: int | None
    baseline_s: float
    credited_s: float
    _scope: str

    @property
    def needed_s(self) -> int:
        """Only a pending adopted stage can own a StageBudget."""
        return _needed_s(self.goal.stage, self.credited_s)

    @property
    def to_finish_s(self) -> int:
        """Credited work to finish the entire draft, beyond the next milestone."""
        return math.ceil(_FINISH - self.credited_s)

    @property
    def remaining_s(self) -> int | None:
        if self.minutes is None:
            return None
        balance = max(0, round(self.minutes * 60 - (self.credited_s - self.baseline_s), 6))
        needed = self.goal.stage * _STEP - self.credited_s
        # Both projections subtract the displayed seconds. Round the actual
        # deficit once so equal fractions cancel and a real fraction still counts.
        shortfall = math.ceil(max(0, round(needed - balance, 6)))
        return max(math.floor(balance), self.needed_s - shortfall)


def _budget_table(db) -> bool | None:
    """An absent side table is normal. Never touch an unknown replacement."""
    row = db.execute("SELECT type FROM sqlite_master WHERE name='stage_budgets' COLLATE NOCASE").fetchone()
    if row is None:
        return False
    if row[0] != "table":
        return None
    shape = [tuple(col)[1:] for col in db.execute("PRAGMA table_xinfo(stage_budgets)")]
    if shape != [
        ("work_id", "TEXT", 0, None, 1, 0),
        ("goal_version", "INTEGER", 1, None, 0, 0),
        ("baseline_s", "REAL", 0, None, 0, 0),
        ("minutes", "INTEGER", 0, None, 0, 0),
        ("revision", "TEXT", 1, None, 0, 0),
    ]:
        return None
    return True


def _revision(value) -> bool:
    return type(value) is str and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def _budget(db, goal: StageGoal | None, seconds: float) -> StageBudget | None:
    if goal is None or not goal.pending or not math.isfinite(seconds):
        return None
    # A byte-for-byte copy in another profile cannot use an old caller's CAS.
    # Neither a filesystem path nor its fingerprint is saved in the book.
    scope = _digest(db.execute("PRAGMA database_list").fetchone()[2])
    revision, minutes, baseline = None, None, seconds
    exists = _budget_table(db)
    if exists is None:
        return None
    if exists:
        try:
            rows = db.execute(
                "SELECT goal_version,baseline_s,minutes,revision FROM stage_budgets WHERE work_id=? LIMIT 2",
                (goal.work_id,),
            ).fetchall()
        except sqlite3.Error:
            return None
        if rows:
            if len(rows) != 1:
                return None
            version, start, value, token = rows[0]
            if type(version) is not int or not 0 < version <= goal.version:
                return None
            if version == goal.version:
                if not _revision(token):
                    return None
                revision = token
                if value is not None:
                    if (type(value) is not int or not 1 <= value <= 1440
                            or type(start) not in (int, float)
                            or not (goal.stage - 1) * _STEP <= start <= seconds):
                        return None
                    minutes, baseline = value, start
                elif start is not None:
                    return None
    return StageBudget(goal, revision, minutes, baseline, seconds, scope)


@dataclass(frozen=True, slots=True, repr=False)
class _Milestone:
    work_id: str
    kind: str
    goal_version: int
    target: int
    revision: str

    def precedes(self, work: Work) -> bool:
        """Only the boundary immediately before an unadopted next step."""
        return bool(
            work.goal and self.work_id == work.id and self.kind == work.kind
            and self.goal_version == work.goal.version
            and self.target == work.goal.target == work.stage < 4
        )


@dataclass(frozen=True, slots=True, repr=False)
class StageResult(_Milestone):
    """Last earned milestone with an explicit allowance, not a productivity judgement."""

    minutes: int
    baseline_s: float

    @property
    def actual_s(self) -> float:
        return round((self.target - 1) * _STEP - self.baseline_s, 6)

    @property
    def delta_s(self) -> float:
        return round(self.actual_s - self.minutes * 60, 6)


# A single optional slot. Older readers ignore it. Never replace an unknown schema.
_RESULT_SQL = """CREATE TABLE stage_results (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    work_id TEXT NOT NULL, kind TEXT NOT NULL, goal_version INTEGER NOT NULL,
    target INTEGER NOT NULL, revision TEXT NOT NULL, minutes INTEGER NOT NULL, baseline_s REAL NOT NULL
)"""


def _result_schema(db):
    return db.execute("SELECT sql FROM sqlite_master WHERE name='stage_results' COLLATE NOCASE").fetchone()


def _result_entry(db: sqlite3.Connection) -> StageResult | None:
    """Validate the slot in the caller's transaction. Each caller also verifies the source work."""
    try:
        schema = _result_schema(db)
        if schema is None or schema[0] != _RESULT_SQL:
            return None
        entry = db.execute("SELECT * FROM stage_results WHERE slot=1").fetchone()
        if entry is None:
            return None
        result = StageResult(*tuple(entry)[1:])
        if (not _revision(result.work_id) or result.kind not in _KINDS
                or type(result.goal_version) is not int or result.goal_version <= 0
                or type(result.target) is not int or not 2 <= result.target <= 4
                or not _revision(result.revision) or type(result.minutes) is not int
                or not 1 <= result.minutes <= 1440 or type(result.baseline_s) is not float
                or not (result.target - 2) * _STEP <= result.baseline_s < (result.target - 1) * _STEP
                or result.baseline_s != round(result.baseline_s, 6)):
            return None
        return result
    except (sqlite3.Error, ValueError, TypeError):
        return None


# Finalized stage work can inform this same draft for one week. The separate
# role-wide "last completed" result is historical and never expires here.
_BOUNDARY_SECONDS = 7 * 86400
_BOUNDARY_SQL = """CREATE TABLE stage_boundaries (
    work_id TEXT PRIMARY KEY, kind TEXT UNIQUE NOT NULL, goal_version INTEGER NOT NULL,
    target INTEGER NOT NULL, revision TEXT NOT NULL, difference_us INTEGER NOT NULL,
    settled INTEGER NOT NULL, proof TEXT NOT NULL
) WITHOUT ROWID"""


@dataclass(frozen=True, slots=True, repr=False)
class StageBoundary(_Milestone):
    difference_us: int
    settled: int

    @property
    def delta_s(self) -> float:
        return self.difference_us / 1_000_000

    def current(self) -> bool:
        return self.settled <= time() < self.settled + _BOUNDARY_SECONDS


def _boundary_schema(db):
    return db.execute("SELECT sql FROM sqlite_master WHERE name='stage_boundaries' COLLATE NOCASE").fetchone()


def _proof(owner, latest: StageResult, boundary: StageBoundary) -> str:
    # Binds this derived value to the book and the last global slot we observed.
    return _digest(repr((owner, astuple(latest), astuple(boundary))))


def _roll_boundaries(db, work_id, *, result: StageResult | None = None, stage=None):
    """Same write transaction. Retire an old allocation before any new version is visible."""
    schema = _boundary_schema(db)
    keep = result is not None and result.target == stage and stage < 4
    if schema is None:
        if not keep:
            return
        db.execute(_BOUNDARY_SQL)
    elif schema[0] != _BOUNDARY_SQL:
        return
    now = math.floor(time())
    # An older writer can replace just one goal without touching stage_results.
    # Retire any such row before validating or rebinding the surviving proofs.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage_goals'").fetchone():
        db.execute("DELETE FROM stage_boundaries")
        return
    db.execute(
        """DELETE FROM stage_boundaries AS b
           WHERE b.work_id=? OR b.settled<=? OR b.settled>? OR NOT EXISTS (
               SELECT 1 FROM works w JOIN stage_goals g ON g.work_id=w.id
               WHERE w.id=b.work_id AND w.kind=b.kind AND g.version=b.goal_version AND g.target=b.target
                 AND w.seconds >= (b.target-1)*? AND w.seconds < b.target*?
           )""",
        (work_id, now - _BOUNDARY_SECONDS, now, _STEP, _STEP),
    )
    previous = _result_entry(db)
    owner = db.execute("SELECT owner FROM book").fetchone()[0]
    for kind in _KINDS:
        row = db.execute("SELECT * FROM stage_boundaries WHERE kind=?", (kind,)).fetchone()
        if row is None:
            continue
        saved = StageBoundary(*tuple(row)[:-1])
        if previous is None or row["proof"] != _proof(owner, previous, saved):
            db.execute("DELETE FROM stage_boundaries WHERE kind=?", (kind,))
        elif result is not None:
            db.execute("UPDATE stage_boundaries SET proof=? WHERE kind=?", (_proof(owner, result, saved), kind))
    if keep:
        # There is at most one unfinished work of each kind (the draft index).
        boundary = StageBoundary(result.work_id, result.kind, result.goal_version, result.target,
                                 result.revision, round(result.delta_s * 1_000_000), now)
        db.execute("INSERT OR REPLACE INTO stage_boundaries VALUES (?,?,?,?,?,?,?,?)",
                   (*astuple(boundary), _proof(owner, result, boundary)))


def _boundary_entry(db, work: Work) -> StageBoundary | None:
    """A global completion never substitutes for missing per-work evidence."""
    try:
        schema = _boundary_schema(db)
        if schema is None or schema[0] != _BOUNDARY_SQL:
            return None
        latest = _result_entry(db)
        if latest is None:
            return None
        row = db.execute("SELECT * FROM stage_boundaries WHERE work_id=?", (work.id,)).fetchone()
        if row is None:
            return None
        prior = StageBoundary(*tuple(row)[:-1])
        owner = db.execute("SELECT owner FROM book").fetchone()[0]
        if (row["proof"] != _proof(owner, latest, prior) or not prior.precedes(work)
                or not _revision(work.id) or not _revision(prior.revision)
                or type(prior.difference_us) is not int
                or not -86400 <= prior.delta_s <= _STEP - 60
                or type(prior.settled) is not int or not prior.current()):
            return None
        return prior
    except (sqlite3.Error, ValueError, TypeError):
        return None


def _record_stage_result(db, row, stage) -> None:
    # The pre-credit row still identifies the pending goal even on a multi-stage jump.
    budget = _budget(db, _goal(db, row, row["selection"]), row["seconds"])
    if budget is None or budget.minutes is None:
        _roll_boundaries(db, row["id"])
        return
    schema = _result_schema(db)
    if schema is None:
        db.execute(_RESULT_SQL)
    elif schema[0] != _RESULT_SQL:
        return
    result = StageResult(row["id"], row["kind"], budget.goal.version, budget.goal.target,
                         budget.revision, budget.minutes, budget.baseline_s)
    _roll_boundaries(db, row["id"], result=result, stage=stage)
    db.execute(
        "INSERT OR REPLACE INTO stage_results VALUES (1,?,?,?,?,?,?,?)",
        astuple(result),
    )


def _drop_budget(db, work_id: str) -> None:
    if _budget_table(db):
        db.execute("DELETE FROM stage_budgets WHERE work_id=?", (work_id,))


@dataclass(frozen=True, slots=True)
class Work(WorkInfo):
    content: str
    selection: int
    source: hobby_memories.Source | None = field(default=None, compare=False, repr=False, kw_only=True)
    series: hobby_series.Link | None = field(default=None, compare=False, repr=False, kw_only=True)
    agenda: Agenda | None = field(default=None, compare=False, repr=False, kw_only=True)
    goal: StageGoal | None = field(default=None, compare=False, repr=False, kw_only=True)
    budget: StageBudget | None = field(default=None, compare=False, repr=False, kw_only=True)
    other_stage: tuple[str, StageGoal | StageBudget] | None = field(
        default=None, compare=False, repr=False, kw_only=True,
    )
    prior_stage: StageBoundary | None = field(default=None, compare=False, repr=False, kw_only=True)
    # Only the settling writer suppresses the optional opening. Never stored.
    skip_offer: bool = field(default=False, compare=False, repr=False, kw_only=True)
    # Populated only by the read-only completed-cover lookup.
    sample: CoverSample | None = field(default=None, compare=False, repr=False, kw_only=True)


@dataclass(frozen=True, slots=True)
class Skill:
    level: int
    completed: int
    progress: float


def valid_preference(key, value) -> bool:
    return isinstance(key, str) and key in _CHOICES and (value is None or value in _CHOICES[key])


def _digest(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("expected a stable identifier")
    return hashlib.sha256(text.encode()).hexdigest()


def _info(row: sqlite3.Row) -> WorkInfo:
    return WorkInfo(
        row["id"],
        row["kind"],
        row["title"],
        row["seconds"],
        date.fromisoformat(row["created"]),
    )


# A cancellation retains only the revision. A v1 reader can keep working
# on either draft without knowing about this optional slot.
_NAMING_SQL = """CREATE TABLE cover_naming (
    slot INTEGER PRIMARY KEY CHECK(slot=1), revision INTEGER NOT NULL,
    work_id TEXT, day TEXT, CHECK((work_id IS NULL) = (day IS NULL))
)"""
_ALIASES_SQL = """CREATE TABLE cover_aliases (
    work_id TEXT PRIMARY KEY, revision INTEGER NOT NULL UNIQUE,
    choice INTEGER NOT NULL CHECK(choice IN (0,1))
) WITHOUT ROWID"""


def cover_title_pair(title: str) -> tuple[str, str] | None:
    """The two local titles for this design. No free text is saved."""
    if type(title) is str:
        return next((pair for pair, _ in _ALBUMS + hobby_chapters.ALBUMS if title in pair), None)
    return None


def _alias_table(db: sqlite3.Connection) -> bool | None:
    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='cover_aliases' COLLATE NOCASE").fetchone()
    if schema is None:
        return False
    return True if schema[0] == _ALIASES_SQL else None


def alias(db: sqlite3.Connection, work_id: str, title: str) -> str | None:
    """Resolve a local display name, without changing the stored original."""
    titles = cover_title_pair(title)
    if not titles:
        return None
    try:
        if not _alias_table(db):
            return None
        row = db.execute("SELECT choice FROM cover_aliases WHERE work_id=?", (work_id,)).fetchone()
    except sqlite3.Error:
        # Aliases are optional. Readers can still display the original title.
        return None
    if row and type(row[0]) is int and row[0] in (0, 1):
        return titles[row[0]]
    return None


def _agenda_cover(db, draft: WorkInfo | None, work_id: str) -> WorkInfo | None:
    if not _revision(work_id):
        return None
    if draft and draft.id == work_id:
        return draft
    # An appointment can survive completion and a switch to a new draft.
    row = db.execute(
        "SELECT id,kind,title,seconds,created FROM works WHERE id=? AND kind='cover' AND seconds=?",
        (work_id, _FINISH),
    ).fetchone()
    return _info(row) if row and known_title("cover", row["title"]) else None


def _agenda(db: sqlite3.Connection) -> Agenda | None:
    """Read references and posted effort together, never the artwork bodies."""
    try:
        drafts = {}
        for row in db.execute(
            f"SELECT id,kind,title,seconds,created FROM works INDEXED BY draft WHERE seconds < {_FINISH} LIMIT 3"
        ):
            item = _info(row)
            if (item.kind in drafts or not _revision(item.id) or not known_title(item.kind, item.title)
                    or item.next_stage_seconds is None):
                return None
            drafts[item.kind] = item
        agenda = Agenda(drafts.get("cover"), drafts.get("journal"))
        schema = db.execute("SELECT sql FROM sqlite_master WHERE name='cover_naming' COLLATE NOCASE").fetchone()
        if schema is None:
            return agenda
        if schema[0] != _NAMING_SQL:
            return None
        record = db.execute("SELECT revision,work_id,day FROM cover_naming WHERE slot=1").fetchone()
        if record is None:
            return None
        revision, work_id, day = record
        if type(revision) is not int or not 0 < revision < 2**63 - 1:
            return None
        agenda = replace(agenda, revision=revision)
        if work_id is not None or day is not None:
            cover = _agenda_cover(db, agenda.cover, work_id)
            when = date.fromisoformat(day)
            if cover is None or when.isoformat() != day:
                return None
            agenda = replace(agenda, naming_day=when, naming_cover=cover)
        if _alias_table(db):
            row = db.execute("SELECT work_id FROM cover_aliases ORDER BY revision DESC LIMIT 1").fetchone()
            if row:
                latest = _agenda_cover(db, agenda.cover, row[0])
                name = latest and alias(db, latest.id, latest.title)
                if name:
                    agenda = replace(agenda, latest_named=latest, latest_alias=name)
        return agenda
    except (sqlite3.Error, TypeError, ValueError):
        # Optional planning data must not prevent an ordinary settlement.
        return None


def _display_title(db, row):
    """Metadata-only reads must not open a cover just to resolve its name."""
    if row["kind"] == "cover":
        return alias(db, row["id"], row["title"]) or row["title"]
    return row["title"]


@dataclass(slots=True, repr=False)
class _LastPrint:
    """One role writer's last story and cover recipe. No chat or connection."""

    entry: tuple[tuple, str] | None = None
    cover: tuple[tuple, _Composition] | None = None


def _work(
    db: sqlite3.Connection, row: sqlite3.Row, *, selection: int | None = None,
    store: hobby_life.Store | None = None, source: hobby_memories.Source | None = None,
    previous: _LastPrint | None = None,
) -> Work:
    # A joined historical row has NULL here. Zero is a valid active selection.
    if selection is None:
        selection = row["selection"]
    goal = _goal(db, row, selection) if selection is not None else None
    work = Work(
        row["id"],
        row["kind"],
        row["title"],
        row["seconds"],
        date.fromisoformat(row["created"]),
        row["content"],
        selection if selection is not None else 0,
        goal=goal, budget=_budget(db, goal, row["seconds"]), source=source,
    )
    if work.kind == "journal":
        return journal_print(db, work, row["edition"], store=store, previous=previous)
    return project_cover(db, work, row["edition"], store=store, previous=previous)


def _skill_level(completed: int) -> int:
    return 1 + int(completed >= _UNLOCK)


def _skills(db: sqlite3.Connection | None) -> dict[str, Skill]:
    # Each completed row is the settlement record. No replay can credit it twice.
    counts = {} if db is None else dict(
        db.execute(
            "SELECT kind, count(*) FROM works WHERE seconds >= ? GROUP BY kind",
            (_FINISH,),
        )
    )
    return {
        kind: Skill(_skill_level(n), n, min(1.0, n / _UNLOCK))
        for kind in _KINDS
        for n in (counts.get(kind, 0),)
    }


def book_view(skills: dict, next_palette: str | None = None) -> dict:
    """Never forward a cached row or the internal skill progress field."""
    counts = {}
    for kind in _KINDS:
        row = skills.get(kind)
        if type(row) is not dict:
            raise ValueError
        completed, level = row.get("completed"), row.get("level")
        if (type(completed) is not int or not 0 <= completed <= 999_999
                or type(level) is not int or level != _skill_level(completed)):
            raise ValueError
        counts[kind] = {"level": level, "completed": completed}
    return {"status": "ready", "skills": counts, "next_palette": next_palette}


def _preferences(db: sqlite3.Connection) -> dict[str, str]:
    # Only the optional extension can authorize a new title. Never accept
    # an unknown v1 key as a preference when upgrading a book.
    old = dict(db.execute("SELECT key, value FROM preferences WHERE key <> 'cover_title'"))
    return old | hobby_titles.preference(db)


def _cover_draft(db: sqlite3.Connection) -> str | None:
    # The unique partial index permits one draft per hobby, including
    # a cover put aside while the character works on a story.
    row = db.execute(
        "SELECT id FROM works WHERE kind='cover' AND seconds < ?", (_FINISH,)
    ).fetchone()
    return row["id"] if row else None


def _active(db: sqlite3.Connection, *, store: hobby_life.Store | None = None) -> sqlite3.Row | None:
    columns, join = hobby_memories.active_join(store)
    series_columns, series_join = hobby_series.active_join(store)
    try:
        row = db.execute(
            f"SELECT works.*, book.selection{columns}{series_columns} FROM works "
            f"JOIN book ON works.id = book.active{join}{series_join}"
        ).fetchone()
    except sqlite3.Error:
        # An optional link cannot cost earned time. Never retry a base read
        # or continue a write after SQLite has rolled back its transaction.
        if not (join or series_join) or not db.in_transaction:
            raise
        row = _active(db)
    if columns:
        hobby_memories.remember(store, row)
    if series_columns:
        hobby_series.remember(store, row)
    return row


def _matches_interval(
    row: sqlite3.Row, work_id: str, selection: int | None, previous_seconds: float | None,
) -> bool:
    """Credit the original clock position. A redraw alone does not move it."""
    return (
        row["id"] == work_id
        and (selection is None or row["selection"] == selection)
        and (previous_seconds is None or row["seconds"] == previous_seconds)
    )


_Music = str | Callable[[], str | None] | None


def _motif(music: _Music) -> str | None:
    # The writer may wait for SQLite. Read a live source only after acquiring
    # the lock and only when this cover can still take its first ornament.
    if callable(music):
        try:
            music = music()
        except Exception:
            # An optional local cache cannot cancel an earned work interval.
            return None
    return _MOTIFS.get(music) if type(music) is str else None


def _add_motif(db: sqlite3.Connection, work_id: str, motif: str) -> None:
    # Keep the v1 tables and positional INSERTs compatible on rollback.
    db.execute("""CREATE TABLE IF NOT EXISTS cover_motifs (
        work_id TEXT PRIMARY KEY,
        shape TEXT NOT NULL CHECK (shape IN ('bars', 'waves'))
    ) WITHOUT ROWID""")
    db.execute(
        "INSERT OR IGNORE INTO cover_motifs VALUES (?, ?)", (work_id, motif)
    )


@dataclass(frozen=True, slots=True, repr=False)
class _InsertSource:
    story: str
    selection: int
    album: str
    edition: int
    template: _Composition
    shown: tuple[str, str]
    track: int | None = None

    def check(self, db, content: str) -> int | None:
        """Check one exact template in the writer transaction, never fetch an old image."""
        number = _track_number(self.album, content)
        if number is None:
            return None
        work_id, digest = self.shown
        cycle = _prior_cycle("cover", self.album, self.edition)
        original, svg = _cover(
            self.edition, 4, self.template.playful, self.template.key, self.template.motif, cycle=cycle,
        )
        if _digest(display_cover(db, work_id, original, svg, 4, self.edition)) != digest:
            return None
        exists = db.execute(
            "SELECT 1 FROM works WHERE id=? AND kind='cover' AND seconds=? "
            "AND edition=? AND title=? AND content=?",
            (work_id, _FINISH, self.edition, original, svg),
        ).fetchone()
        return number if exists else None


# Same-process readers keep the event alive only while a judgment references it.
# It can invalidate a verified snapshot, never certify a new one.
_stage_changes: WeakValueDictionary[Path, Event] = WeakValueDictionary()
_stage_lock = Lock()


class VisitWithdrawn(Exception):
    """The automatic visit ended before selection. No draft was changed."""


_Snapshot = tuple[Work | None, dict[str, Skill], dict[str, str], str | None]
_LifeView = tuple[hobby_motivation.Motivation, hobby_life.Entry | None, tuple[str, ...]]


class LedgerBusy(RuntimeError):
    """A normal root did not grant the write. The transaction has not started."""


class HobbyLedger:
    """One SQLite file per role, with transactional drafts and portable originals."""

    def __init__(self, root: Path, role: str, *, create: bool = True, config_manager=None):
        self._config_manager = config_manager
        self._owner = _digest(role)
        # A fresh, unadorned draft has one opportunity at first colouring.
        # A resumed file cannot reconstruct this writer-local permission.
        self._blank_cover: tuple[str, int, object] | None = None
        self._insert_source: _InsertSource | None = None
        self._last_print = _LastPrint()
        self._reuse: tuple[CoverSample, int] | None = None
        self.palette_echo: PaletteEcho | None = None
        self.path = Path(root) / "hobbies" / (self._owner + ".sqlite3")
        if create:
            with self._db(write=True, create=True):
                pass

    @contextmanager
    def _db(self, *, write=False, create=False, timeout=5):
        # Only guarded writers may recover a rollback journal. Even a read-only
        # SQLite connection can create sidecars for a WAL-format database.
        if not write:
            try:
                with self.path.open("rb") as source:
                    header = source.read(20)
            except OSError as exc:
                raise sqlite3.OperationalError("hobby ledger unavailable") from exc
            if header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01":
                raise ValueError("unsupported hobby ledger format")
        mode = ("rwc" if create else "rw") if write else "ro"
        uri = self.path.absolute().as_uri() + "?mode=" + mode
        with ExitStack() as stack:
            # Bind the original root, but read its mode for each write. Keep the
            # storage transaction through SQLite commit, including retirement.
            if write and callable(getattr(self._config_manager, "load_root_state", None)):
                from utils.cloudsave_runtime import (
                    ROOT_MODE_NORMAL,
                    MaintenanceModeError,
                    cloudsave_writable_transaction,
                )

                try:
                    stack.enter_context(cloudsave_writable_transaction(
                        self._config_manager, operation="save", target="companion/hobbies",
                    ))
                except MaintenanceModeError as exc:
                    # The fence reports both contention and lock-file I/O failure
                    # as a denied acquisition. Normal mode only permits a bounded
                    # retry; it does not prove that the cause is transient.
                    if exc.mode == ROOT_MODE_NORMAL:
                        raise LedgerBusy from exc
                    raise
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            db = stack.enter_context(closing(sqlite3.connect(uri, uri=True, timeout=timeout)))
            stack.enter_context(db)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if (
                version == 0
                and create
                and not db.execute("SELECT 1 FROM sqlite_master").fetchone()
            ):
                db.execute(
                    "CREATE TABLE book (owner TEXT PRIMARY KEY, active TEXT, visited TEXT, selection INTEGER NOT NULL DEFAULT 0)"
                )
                db.execute("INSERT INTO book (owner) VALUES (?)", (self._owner,))
                db.execute("""CREATE TABLE works (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, created TEXT NOT NULL,
                    seconds REAL NOT NULL, edition INTEGER NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL
                )""")
                db.execute(
                    f"CREATE UNIQUE INDEX draft ON works(kind) WHERE seconds < {_FINISH}"
                )
                db.execute(
                    "CREATE TABLE preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE receipts (digest TEXT PRIMARY KEY) WITHOUT ROWID"
                )
                db.execute("PRAGMA user_version=1")
            elif version != 1:
                raise ValueError("unsupported hobby ledger")
            if [r[0] for r in db.execute("SELECT owner FROM book LIMIT 2")] != [
                self._owner
            ]:
                raise ValueError("wrong hobby ledger owner")
            yield db

    def read(self, work_id: str | None = None) -> Work | None:
        with self._db() as db:
            row = (
                _active(db)
                if work_id is None
                else db.execute(
                    "SELECT works.*, book.selection FROM works LEFT JOIN book ON works.id=book.active "
                    "WHERE works.id=?", (work_id,),
                ).fetchone()
            )
            return _work(db, row) if row else None

    def shelf(self, *, limit: int = 20, offset: int = 0) -> tuple[WorkInfo, ...]:
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("invalid shelf page")
        with self._db() as db:
            return tuple(
                replace(_info(row), title=_display_title(db, row))
                for row in db.execute(
                    "SELECT id, kind, title, seconds, created FROM works ORDER BY rowid DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            )

    def skills(self) -> dict[str, Skill]:
        with self._db() as db:
            return _skills(db)

    def preferences(self) -> dict[str, str]:
        with self._db() as db:
            return _preferences(db)

    def snapshot(
        self, *, include_stage_result=False, include_draft=False, include_life=False,
    ) -> _Snapshot | tuple[*_Snapshot, _LifeView | None]:
        """Observe active work, shelf counts and draft identity in one read transaction."""
        with self._db() as db:
            try:
                store = hobby_life.Store(db) if include_life else None
            except sqlite3.Error:
                store = None  # Optional metadata cannot invalidate the settled v1 work.
            row = _active(db, store=store)
            work = _work(db, row, store=store, previous=self._last_print) if row else None
            if include_draft and work:
                work = replace(work, agenda=_agenda(db))
            if include_draft and work and work.goal and work.kind in _KINDS:
                kind = "journal" if work.kind == "cover" else "cover"
                stage = self._draft_stage(db, kind, work.selection)
                if stage is not None:
                    work = replace(work, other_stage=(kind, stage))
            if (include_stage_result and work and work.goal and work.goal.target == work.stage < 4):
                prior = _boundary_entry(db, work)
                if prior is not None:
                    work = replace(work, prior_stage=prior)
            agenda = work.agenda if work else None
            cover_id = _cover_draft(db) if agenda is None else (agenda.cover.id if agenda.cover else None)
            snapshot = work, _skills(db), _preferences(db), cover_id
            if not include_life:
                return snapshot
            try:
                view = self._life_view(db, work.id if work else None, agenda, store=store) if store else None
            except Exception:
                # The optional projection cannot invalidate an already settled draft.
                view = None
            return *snapshot, view

    def read_agenda(self) -> Agenda | None:
        """Read the same view without opening a draft or creating a book."""
        with self._db(timeout=0.25) as db:
            return _agenda(db)

    @staticmethod
    def _life_drafts(db):
        # The original partial index permits at most one draft per kind.
        return db.execute(
            f"SELECT id, kind FROM works WHERE seconds < {_FINISH} ORDER BY rowid DESC"
        ).fetchall()

    @classmethod
    def _life_view(cls, db, work_id, agenda=None, *, store=None):
        store = store or hobby_life.Store(db)
        current = store.entry(work_id) if work_id else None
        # The ordinary studio snapshot has already read both draft references
        # under this exact transaction. Standalone readers still need the index.
        drafts = (cls._life_drafts(db) if agenda is None else
                  ((draft.id, draft.kind) for draft in (agenda.cover, agenda.journal) if draft))
        rested = []
        for draft_id, kind in drafts:
            item = current if draft_id == work_id else store.entry(draft_id)
            if item.rested:
                rested.append(kind)
        if agenda is not None and len(rested) == len(_KINDS):
            # The agenda is keyed by kind. The recovery list is newest first.
            rested = [row["kind"] for row in cls._life_drafts(db)]
        return store.read(), current, tuple(rested)

    def read_life(self) -> _LifeView:
        """Read the role, current selection and recoverable kinds together, without opening a body."""
        if not self.path.exists():
            return hobby_motivation.Motivation(), None, ()
        with self._db(timeout=0.25) as db:
            return self._life_view(db, db.execute("SELECT active FROM book").fetchone()[0])

    def change_naming(
        self, work_id: str, revision: int, day: date | None, *, choice: int | None, restore: bool,
        today: date, authorized: Callable[[], bool],
    ) -> bool:
        """Choosing a name and closing its appointment commit together."""
        if (not _revision(work_id) or type(revision) is not int or not 0 <= revision < 2**63 - 2
                or type(today) is not date or type(restore) is not bool
                or day is not None and (type(day) is not date or day < today)
                or choice is not None and (type(choice) is not int or choice not in (0, 1))
                or sum((day is not None, choice is not None, restore)) > 1):
            return False
        with self._db(write=True) as db:
            current = _agenda(db)
            if current is None or current.revision != revision:
                return False
            target = current.naming_cover or current.cover
            if restore:
                cover = _agenda_cover(db, current.cover, work_id)
                if not cover or not alias(db, work_id, cover.title):
                    return False
                # Undoing a name must not cancel a later appointment.
                day = current.naming_day
            elif target is None or target.id != work_id or current.naming_day == day:
                return False
            if choice is not None and (current.naming_day is None or current.naming_day > today
                                       or _alias_table(db) is None):
                return False
            if authorized() is not True:
                return False
            if revision == 0:
                db.execute(_NAMING_SQL)
            if restore:
                db.execute("DELETE FROM cover_aliases WHERE work_id=?", (work_id,))
            elif choice is not None:
                if not _alias_table(db):
                    db.execute(_ALIASES_SQL)
                db.execute(
                    "INSERT OR REPLACE INTO cover_aliases(work_id,revision,choice) VALUES(?,?,?)",
                    (work_id, revision + 1, choice),
                )
            db.execute(
                "INSERT OR REPLACE INTO cover_naming(slot,revision,work_id,day) VALUES(1,?,?,?)",
                (revision + 1, target.id if day else None, day.isoformat() if day else None),
            )
            hobby_life.Store(db).protect(work_id)
        self._stage_changed()
        return True

    def latest_stage_result(self) -> StageResult | None:
        """Read the last budgeted achievement without opening a body or changing selection."""
        try:
            with self._db(timeout=0.25) as db:
                result = _result_entry(db)
                if result is None:
                    return None
                row = db.execute(
                    "SELECT id, seconds FROM works WHERE id=? AND kind=?", (result.work_id, result.kind),
                ).fetchone()
                if (not row or type(row["seconds"]) not in (int, float)
                        or not (result.target - 1) * _STEP <= row["seconds"] <= _FINISH):
                    return None
                # A later adoption can replace stage_goals, never this result's identity.
                goal = _goal(db, row, 0)
                if goal is None or goal.version < result.goal_version:
                    return None
                if goal.version == result.goal_version and goal.target != result.target:
                    return None
                return result
        except (sqlite3.Error, ValueError):
            return None

    @staticmethod
    def _selected_stage_row(db, *, expected: Work | None = None):
        row = db.execute(
            "SELECT w.id,w.kind,w.title,w.seconds,b.selection FROM book b JOIN works w ON w.id=b.active "
            "WHERE length(w.title)<=128"
        ).fetchone()
        if (row is None or not _revision(row["id"]) or not known_title(row["kind"], row["title"])
                or type(row["seconds"]) not in (int, float) or not 0 <= row["seconds"] <= _FINISH
                or type(row["selection"]) is not int or row["selection"] < 0):
            return None
        if expected is not None and (
            row["id"] != expected.id or row["selection"] != expected.selection
            or _stage_at(row["seconds"]) != expected.stage
        ):
            return None
        return row

    def saved_stage_goal(self) -> StageGoal | None:
        """Only the last selected work. Never open its body or change the selection."""
        with self._db(timeout=0.25) as db:
            row = self._selected_stage_row(db)
            return _goal(db, row, row["selection"]) if row else None

    def saved_stage_budget(self) -> StageBudget | None:
        """Read the active goal, posted effort and budget in one snapshot."""
        with self._db(timeout=0.25) as db:
            row = self._selected_stage_row(db)
            return _budget(db, _goal(db, row, row["selection"]), row["seconds"]) if row else None

    @staticmethod
    def _draft_goal(db, kind: str, selection: int) -> tuple[StageGoal, float] | None:
        # The v1 partial index is unique per kind. Use its exact predicate
        # and fail closed if a replacement file no longer has this index.
        rows = db.execute(
            f"SELECT id,seconds FROM works INDEXED BY draft WHERE kind=? AND seconds < {_FINISH} LIMIT 2",
            (kind,),
        ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        seconds = row["seconds"]
        if not _revision(row["id"]) or type(seconds) not in (float, int) or not 0 <= seconds < _FINISH:
            return None
        goal = _goal(db, row, selection)
        return (goal, seconds) if goal is not None else None

    def _draft_stage(self, db, kind: str, selection: int) -> StageGoal | StageBudget | None:
        """The other draft is optional, even on books without a usable draft index."""
        try:
            record = self._draft_goal(db, kind, selection)
            if record is None:
                return None
            goal, seconds = record
            if not goal.version:
                return None
            return _budget(db, goal, seconds) if goal.pending else goal
        except (sqlite3.Error, ValueError, TypeError, OverflowError):
            return None

    def adopted_drafts(
        self, active: StageBudget | StageGoal, *, include_reached=False,
    ) -> tuple[StageBudget | StageGoal, StageBudget | StageGoal] | None:
        """Only a named pair can include a reached target on an unfinished draft."""
        if isinstance(active, StageGoal) and not include_reached:
            return None
        anchor = active if isinstance(active, StageGoal) else active.goal
        with self._db(timeout=0.25) as db:
            selected, selection = db.execute("SELECT active, selection FROM book").fetchone()
            if selected != anchor.work_id or selection != anchor.selection:
                return None
            pair = []
            for kind in ("journal", "cover"):
                record = self._draft_goal(db, kind, selection)
                if record is None:
                    return None
                goal, seconds = record
                if goal.target is None:
                    return None
                if include_reached and goal.stage == goal.target:
                    # Its allowance retired at the boundary. Do not present a
                    # remaining budget or infer a commitment to the next step.
                    if _budget_table(db) and db.execute(
                        "SELECT 1 FROM stage_budgets WHERE work_id=?", (goal.work_id,),
                    ).fetchone():
                        return None
                    pair.append(goal)
                else:
                    budget = _budget(db, goal, seconds)
                    if budget is None or goal.target != goal.stage + 1:
                        return None
                    pair.append(budget)
            if active not in pair or not any(isinstance(item, StageBudget) for item in pair):
                return None
            if len({item.work_id if isinstance(item, StageGoal) else item.goal.work_id for item in pair}) != 2:
                return None
            return pair[0], pair[1]

    def change_stage_goal(self, expected: StageGoal, *, cancel: bool, authorized=None) -> bool:
        """Compare the durable selection, stage and goal revision inside the write."""
        with self._db(write=True) as db:
            row = db.execute(
                "SELECT w.id, w.seconds, b.selection FROM book b JOIN works w ON b.active=w.id"
            ).fetchone()
            if row is None or expected != _goal(db, row, row["selection"]):
                return False
            if authorized is not None and authorized() is not True:
                return False
            new = expected.changed(cancel=cancel)
            _drop_budget(db, new.work_id)
            _roll_boundaries(db, new.work_id)
            db.execute("""CREATE TABLE IF NOT EXISTS stage_goals (
                work_id TEXT PRIMARY KEY, version INTEGER NOT NULL, target INTEGER
            )""")
            db.execute(
                "INSERT OR REPLACE INTO stage_goals(work_id,version,target) VALUES (?,?,?)",
                (new.work_id, new.version, new.target),
            )
            hobby_life.Store(db).protect(new.work_id)
        self._stage_changed()
        return True

    def _stage_changed(self) -> None:
        # Invalidate the settled view only after the edit commits.
        with _stage_lock:
            changed = _stage_changes.pop(self.path, None)
            if changed is not None:
                changed.set()

    def watch_stage_budget(self) -> Callable[[], bool]:
        """Observe the next goal, allocation or naming edit, including a withdrawal."""
        with _stage_lock:
            return _stage_changes.setdefault(self.path, Event()).is_set

    def change_stage_budget(
        self, expected: StageBudget, *, minutes: int | None, revision: str | None = None, authorized=None,
    ) -> bool:
        """Compare work, adoption, effective progress and prior allocation in the same transaction."""
        if not isinstance(expected, StageBudget) or not expected.goal.pending:
            return False
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440):
            return False
        token = uuid4().hex if revision is None else revision
        if not _revision(token) or token == expected.revision:
            return False
        with self._db(write=True) as db:
            row = _active(db)
            if row is None or _work(db, row).budget != expected:
                return False
            # Recheck only after acquiring the writer lock. A controller
            # revocation while waiting for another writer must win.
            if authorized is not None and authorized() is not True:
                return False
            db.execute("""CREATE TABLE IF NOT EXISTS stage_budgets (
                work_id TEXT PRIMARY KEY, goal_version INTEGER NOT NULL,
                baseline_s REAL, minutes INTEGER, revision TEXT NOT NULL
            )""")
            # A cleared allocation keeps only its revision, preventing ABA
            # until the parent goal is withdrawn or reaches its stage.
            db.execute(
                "INSERT OR REPLACE INTO stage_budgets(work_id,goal_version,baseline_s,minutes,revision)"
                " VALUES(?,?,?,?,?)",
                (expected.goal.work_id, expected.goal.version,
                 expected.credited_s if minutes is not None else None, minutes, token),
            )
        self._stage_changed()
        return True

    def preference_target(self, key: str) -> PreferenceTarget:
        """Capture without creating a book just to ask a question."""
        if not valid_preference(key, None):
            raise ValueError("unsupported hobby preference")
        if not self.path.exists():
            return PreferenceTarget(key)
        with self._db() as db:
            return PreferenceTarget.capture(db, key)

    def prefer(
        self, key: str, value: str | None, *, cover_target: str | CoverSample | None = None,
        proposed_for: Work | None = None, expected: PreferenceTarget | None = None,
        authorized: Callable[[], bool] | None = None,
    ) -> bool:
        """Check proposal or one-use colour preconditions under the same writer lock."""
        if not valid_preference(key, value):
            raise ValueError("unsupported hobby preference")
        if isinstance(cover_target, CoverSample):
            if key != "next_palette" or value != cover_target.chosen:
                raise ValueError("invalid sample")
        elif cover_target is not None and (
            key != "next_palette" or type(cover_target) is not str or not cover_target
        ):
            raise ValueError("invalid cover target")
        reuse = None
        with self._db(write=True) as db:
            if expected is not None and expected != PreferenceTarget.capture(db, key):
                return False
            if proposed_for is not None:
                # A displayed suggestion about this work can fill an empty
                # setting. It cannot replace another host's explicit correction.
                row = _active(db)
                if (row is None or key != proposed_for.kind + "_style" or value is None
                        or db.execute("SELECT 1 FROM preferences WHERE key IN (?, 'style')", (key,)).fetchone()):
                    return False
                latest = _work(db, row)
                if (latest != proposed_for or latest.goal != proposed_for.goal
                        or latest.budget != proposed_for.budget):
                    return False
            if isinstance(cover_target, CoverSample):
                if not cover_target.current(db):
                    return False
            elif cover_target is not None and _cover_draft(db) != cover_target:
                return False
            # The writer may have waited for a different transaction. Check the
            # original session after all reads and before either part of an edit.
            if authorized is not None and authorized() is not True:
                return False
            if key == "cover_title":
                hobby_titles.prefer(db, value)
                return True
            if isinstance(cover_target, CoverSample) and cover_target.requested_title is not None:
                # Both edits refer to the same original. Commit or roll back together.
                hobby_titles.prefer(db, cover_target.requested_title)
            if key == "next_palette":
                self._reuse = self.palette_echo = None
            if value is None:
                removed = db.execute("DELETE FROM preferences WHERE key=?", (key,)).rowcount
                if not removed:
                    # Repeating a clear must not rerender a later, independently composed draft.
                    return True
            elif isinstance(cover_target, CoverSample) and cover_target.requested is None:
                # One writer-local check against a clear followed by the same colour.
                # Legacy writers REPLACE without a rowid. Do not recover this marker
                # from disk or count on VACUUM preserving it.
                marker = -(1 << 61) - (uuid4().int & ((1 << 61) - 1))
                # A collision with an unrelated setting must roll back, not replace it.
                db.execute("DELETE FROM preferences WHERE key='next_palette'")
                db.execute(
                    "INSERT INTO preferences(rowid, key, value) VALUES (?, ?, ?)",
                    (marker, key, value),
                )
                reuse = (cover_target, marker)
            else:
                db.execute(
                    "INSERT OR REPLACE INTO preferences VALUES (?, ?)", (key, value)
                )
            store = hobby_life.Store(db)
            if value is not None and key == "favorite":
                for draft in self._life_drafts(db):
                    if draft["kind"] == value and not store.entry(draft["id"]).rested:
                        store.protect(draft["id"])
            if key != "favorite":
                prefs = _preferences(db)
                for row in db.execute(
                    "SELECT * FROM works WHERE seconds < ?", (_FINISH,)
                ).fetchall():
                    if (
                        (key == "style" and row["kind"] + "_style" not in prefs)
                        or key == row["kind"] + "_style"
                        or (
                            key in {"palette", "next_palette"}
                            and row["kind"] == "cover"
                        )
                    ):
                        # General preferences apply to the next new piece,
                        # not to an original the user has not reclaimed.
                        if store.entry(row["id"]).rested:
                            continue
                        if key == "next_palette" and value is not None:
                            store.protect(row["id"])
                        # A colour edit keeps the composition. Setting or
                        # clearing style starts from the user's new choice.
                        prior = _draft_template(row, _info(row).stage)
                        variant = prior.playful if prior and key in {"palette", "next_palette"} else None
                        keep_paint = key not in {"palette", "next_palette"} and _info(row).stage >= 2
                        _render(db, row, prefs, variant, prior.album if prior else None, prior, keep_paint)
        if reuse is not None:
            self._reuse = reuse
        return True

    @staticmethod
    def _protected(db, row, entry, prefs) -> bool:
        if not entry.autonomous or entry.protected:
            return True
        if not entry.rested and (prefs.get("favorite") == row["kind"]
                                 or (row["kind"] == "cover" and prefs.get("next_palette"))):
            return True
        # A v1 writer can adopt a goal or name a cover without knowing about
        # origin records. Recheck those promises within this transaction.
        goal = _goal(db, row, row["selection"])
        if goal is None or goal.version:
            return True
        if row["kind"] == "cover":
            agenda = _agenda(db)
            return bool(agenda is None or (agenda.naming_cover and agenda.naming_cover.id == row["id"])
                        or alias(db, row["id"], row["title"]))
        return False

    def _life_choice(self, db, store, active, day, choice, disposition, interest, last, prefs, at):
        """Choose under the visit lock. A rest does not open or credit a draft."""
        store.reconcile()
        state = store.read()
        drafts = {r["kind"]: store.entry(r["id"]) for r in self._life_drafts(db)}
        # A deliberate pick can still reclaim the original. Passing the cooldown
        # merely offers the kind for a fresh start; never resume it automatically.
        parked = {k for k, item in drafts.items() if item.rested and k != choice}

        def available_for_start(kind):
            if kind not in parked:
                return True
            if not hobby_motivation.can_restart(state, day=day, kind=kind):
                return False
            # A legacy window can name a shelved cover without selecting it.
            # Keep a claimed original recoverable and offer other kinds instead.
            item = drafts[kind]
            row = db.execute(
                "SELECT id,kind,seconds,title,selection FROM works CROSS JOIN book WHERE id=? AND active<>?",
                (item.work_id, item.work_id),
            ).fetchone()
            return bool(row and 0 < row["seconds"] < _STEP and not self._protected(db, row, item, prefs))

        available = tuple(kind for kind in _KINDS if available_for_start(kind))
        current = (active["kind"] if active and active["seconds"] < _FINISH and active["kind"] not in parked
                   else None)
        other = next((kind for kind in drafts if kind not in parked and kind != current), None)
        requested = choice
        if not current and not other and not choice:
            if active and active["seconds"] >= _FINISH and last and day.isoformat() <= last:
                # A local date rollback can return us to the completion day
                # while a later break is due. Recheck it without opening work.
                if state.next == "rest" and state.rest_until is not None:
                    rest = hobby_motivation.choose(state, day=day, owner=self._owner, at=at, available=())
                    if rest.state != state:
                        store.update(rest.state)
                return active, None, False, None  # Keep today's finished work.
            if prefs.get("favorite") in available:
                requested = prefs["favorite"]
            elif "cover" in available and prefs.get("next_palette") in _PALETTES:
                requested = "cover"

        entry = drafts.get(current)
        protected = entry is not None and self._protected(db, active, entry, prefs)
        decision = hobby_motivation.choose(
            state, day=day, owner=self._owner, at=at,
            active=current, active_id=active["id"] if current else None,
            seconds=active["seconds"] if current else 0,
            autonomous=bool(entry and entry.autonomous), protected=protected, other=other,
            active_feedback=entry.feedback if entry else None,
            disposition=disposition, interest=interest, requested=requested, available=available,
        )
        kind = decision.kind
        if (requested and kind != requested) or (kind is not None and kind not in available):
            raise ValueError("unavailable draft choice")
        if decision.action == "shelve":
            if (entry is None or protected or requested or kind == current
                    or not store.rest(entry.work_id)):
                raise ValueError("cannot shelve this draft")
        if kind is None and current and state.next != "rest":
            # A second window may still hold a clock for this draft. Retire
            # its selection once, even if the user later resumes the same work.
            db.execute("UPDATE book SET selection=selection+1")
        # A newly occupied slot and its reason are one commit. Never mark a
        # recovery or a mere change of direction as starting afresh.
        store.update(replace(decision.state, reason="fresh_start") if kind in parked else decision.state)
        row = active if kind and kind == current else None
        if row is None and kind in drafts:
            row = db.execute("SELECT * FROM works WHERE id=?", (drafts[kind].work_id,)).fetchone()
        if kind in parked:
            if not row or not active or row["id"] == active["id"] or choice:
                raise ValueError("expected an inactive draft for a fresh start")
            return None, kind, requested is not None, row
        return row, kind, requested is not None, None

    @staticmethod
    def _can_rest(db, active, day: date) -> bool:
        # Only the latest two starts count. A gap (including yesterday off)
        # ends the run. Don't infer anything from how the user responded.
        recent = db.execute("SELECT id, created, seconds FROM works ORDER BY rowid DESC LIMIT 2").fetchall()
        if len(recent) != 2 or recent[0]["id"] != active["id"] or day.toordinal() <= 2:
            return False
        return all(
            row["seconds"] == _FINISH and row["created"] == date.fromordinal(day.toordinal() - offset).isoformat()
            for offset, row in enumerate(recent, 1)
        )

    def visit(
        self,
        day: date,
        *,
        choice: str | None = None,
        disposition: str | None = None,
        music: _Music = None,
        seat: object | None = None,
        shown: tuple[str, str] | None = None,
        authorized: Callable[[], bool] | None = None,
        life: bool = False,
        interest: str | None = None,
        at: float | None = None,
    ) -> Work | None:
        """Resume the requested draft or follow the character's own interests."""
        if type(day) is not date or (choice is not None and choice not in _KINDS):
            raise ValueError("invalid day or hobby")
        if disposition is not None and (
            type(disposition) is not str or disposition not in _INCLINATIONS
        ):
            raise ValueError("invalid hobby disposition")
        if music is not None and not callable(music) and (type(music) is not str or music not in _MOTIFS):
            raise ValueError("invalid music category")
        with self._db(write=True) as db:
            # A queued work request may expire while waiting for the writer.
            if authorized is not None and authorized() is not True:
                raise VisitWithdrawn
            store = hobby_life.Store(db) if life else None
            active = _active(db, store=store)
            today = day.isoformat()
            last = db.execute("SELECT visited FROM book").fetchone()[0]
            planned = displaced = memory = series = None
            manual = choice is not None
            if life:
                prefs = _preferences(db)
                row, planned, manual, displaced = self._life_choice(
                    db, store, active, day, choice, disposition, interest, last, prefs, at,
                )
                if planned is None:
                    store.selected()
                    return _work(db, row, store=store, previous=self._last_print) if row else None
            elif active and choice is None and active["seconds"] < _FINISH:
                row = active
            else:
                row = db.execute(
                    "SELECT * FROM works WHERE seconds < ? AND (? IS NULL OR kind=?) ORDER BY rowid DESC LIMIT 1",
                    (_FINISH, choice, choice),
                ).fetchone()
                # Resume a resting draft before keeping today's finished work.
                if row is None and active and choice is None and today <= last:
                    row = active
            new_blank = False
            paired = None
            if row is None:
                if not life:
                    prefs = _preferences(db)
                # Only a live seat can supply a current self-report. Leave
                # yesterday's original selected and reuse the usual visited
                # date below, without storing a mood or inventing a new work.
                if (not life and active and seat is not None and disposition == "restful" and choice is None
                        and not prefs.get("favorite") and not prefs.get("next_palette")
                        and self._can_rest(db, active, day)):
                    row = active
            if row is None:
                skills = _skills(db)
                # A one-use colour is a concrete idea for the next free
                # project. A standing palette alone never directs her day.
                requested = "cover" if prefs.get("next_palette") in _PALETTES else None
                kind = planned or choice or prefs.get("favorite") or requested or self._choose(db, day, disposition)
                edition = skills[kind].completed + 1
                prior = None
                if displaced is not None:
                    from . import hobby_archive

                    # Reuse the v1 draft slot only after verifying the exact
                    # original. Any subsequent failure rolls back both writes.
                    prior = _draft_template(displaced, 1)
                    if (prior is None or displaced["edition"] != edition or displaced["kind"] != kind
                            or not hobby_archive.seal(db, displaced["id"], store=store)):
                        raise ValueError("cannot preserve the previous draft")
                work_id = uuid4().hex
                db.execute(
                    "INSERT INTO works VALUES (?, ?, ?, 0, ?, '', '')",
                    (work_id, kind, today, edition),
                )
                if life:
                    store.insert(work_id, manual=manual)
                motif = _motif(music) if kind == "cover" else None
                if kind == "cover" and prior and not motif:
                    # A drawing choice, independent of any claim about playback.
                    motif = next(shape for shape in _ORNAMENTS if shape != prior.motif)
                if motif:
                    _add_motif(db, work_id, motif)
                elif kind == "cover":
                    new_blank = True
                row = db.execute(
                    "SELECT * FROM works WHERE id=?", (work_id,)
                ).fetchone()
                variant = None if disposition is None else disposition == "playful"
                if prior:
                    variant = not prior.playful
                # Only an actual new story can claim a jointly named cover.
                # The link and this draft must commit (or roll back) together.
                if kind == "journal" and life:
                    memory = hobby_memories.claim(db, work_id, store=store)
                # Keep the older automatic insert when no shared source was
                # chosen. Never mix in a second, possibly unrelated cover.
                album = None
                if (kind == "journal" and memory is None and edition > len(_STORIES)
                        and choice is None and last and today > last):
                    source = _finished_album(active)
                    album = _display_title(db, active) if source else None
                    # Reuse only the row already verified for this new insert.
                    # A title can repeat. Neither the title nor the edition proves delivery.
                    if (album and shown and active["edition"] >= FIRST_EXPANDED_EDITION
                            and shown == (active["id"], _display_digest(db, active))):
                        paired = source
                row = _render(db, row, prefs, variant, album)
                # Only an uncommitted new cover can become an illustration.
                # Keep its ordinary v1 print intact for earlier readers.
                if (life and kind == "cover" and not manual and displaced is None
                        and requested is None and prefs.get("favorite") != kind):
                    series = hobby_series.consider(
                        db, work_id, owner=self._owner, day=day, store=store,
                    )
                if (displaced or memory or series) and authorized is not None and authorized() is not True:
                    raise VisitWithdrawn
            elif manual:
                # Picking an existing draft is a takeover, never a new origin.
                (store if life else hobby_life.Store(db)).protect(row["id"])
            changed = active is None or active["id"] != row["id"]
            db.execute(
                "UPDATE book SET active=?, visited=?, selection=selection+?",
                (row["id"], max(today, last or today), changed),
            )
            # A switch increments the selection after we fetched the draft.
            selection = db.execute("SELECT selection FROM book").fetchone()[0] if changed else active["selection"]
            if life:
                store.selected()
            work = _work(db, row, selection=selection, store=store, source=memory, previous=self._last_print)
            if memory is not None and work.source != memory:
                raise ValueError("unable to render the claimed cover")
            if series is not None and work.series != series:
                raise ValueError("unable to render the illustration")
        if changed:
            self._insert_source = (
                _InsertSource(work.id, work.selection, album, active["edition"], paired, shown) if paired else None
            )
        if new_blank and seat is not None:
            self._blank_cover = (work.id, work.selection, seat)
        elif changed or (self._blank_cover and self._blank_cover[2] is not seat):
            self._blank_cover = None
        return work

    def insert_track(self, work: Work, album: str, shown: tuple[str, str]) -> int | None:
        """Only after journal_insert verified the finished template. No archive lookup."""
        source = self._insert_source
        if (source and source.story == work.id and source.selection == work.selection
                and source.album == album and source.shown is shown):
            return source.track
        return None

    def _choose(self, db: sqlite3.Connection, day: date, disposition: str | None) -> str:
        # Free starts only. Resting drafts and explicit picks take precedence.
        # Alternate after two recent starts of one kind. Lifetime completions
        # determine skill, never a debt to repay after clearing a preference.
        recent = db.execute("SELECT kind FROM works ORDER BY rowid DESC LIMIT 2").fetchall()
        if len(recent) == 2 and recent[0]["kind"] == recent[1]["kind"] in _KINDS:
            return _KINDS[1 - _KINDS.index(recent[0]["kind"])]
        seed = _digest(f"{self._owner}/{day.isoformat()}")
        usual = int(self._owner[:2], 16) % len(_KINDS)
        if disposition:
            usual = _KINDS.index(_INCLINATIONS[disposition])
        other = 1 - usual
        return _KINDS[other if int(seed[:2], 16) < 64 else usual]

    def save_interval(self, expected: Work, seconds: float, *, authorized) -> tuple[Work, dict[str, str]]:
        """Credit within a stage and return the current art and preferences together."""
        total = round(expected.seconds + seconds, 6)
        if not expected.seconds < total < expected.stage * _STEP or expected.complete:
            raise ValueError("invalid intermediate progress")
        with self._db(write=True) as db:
            row = _active(db)
            matches = row is not None and _matches_interval(
                row, expected.id, expected.selection, expected.seconds,
            )
            if (not matches or authorized() is not True):
                raise ValueError("inactive interval")
            db.execute("UPDATE works SET seconds=? WHERE id=?", (total, expected.id))
            return _work(db, _active(db)), _preferences(db)

    def advance(
        self,
        work_id: str,
        *,
        seconds: float,
        event_id: str,
        selection: int | None = None,
    ) -> Work | None:
        """Credit one host interval. Ignore stale selections and duplicate reports."""
        work, _ = self.advance_interval(work_id, seconds=seconds, event_id=event_id, selection=selection)
        return work

    def advance_interval(
        self,
        work_id: str,
        *,
        seconds: float,
        event_id: str,
        selection: int | None = None,
        previous_seconds: float | None = None,
        seat: object | None = None,
        music: _Music = None,
        credit_day: date | None = None,
        shown: tuple[str, str] | None = None,
        life: bool = False,
        at: float | None = None,
    ) -> tuple[Work | None, float]:
        """Return credit with the work from the same transaction. Replays earn zero."""
        if type(seconds) not in (float, int) or not 0 < seconds <= 86_400:
            raise ValueError("expected positive finite seconds")
        if (life or credit_day is not None) and type(credit_day) is not date:
            raise ValueError("invalid work date")
        receipt = _digest(event_id)
        with self._db(write=True) as db:
            row = _active(db)
            if row is None:
                return None, 0.0
            if (
                row["id"] != work_id
                and not db.execute(
                    "SELECT 1 FROM works WHERE id=?", (work_id,)
                ).fetchone()
            ):
                return None, 0.0
            if row["seconds"] >= _FINISH and row["id"] == work_id:
                return _work(db, row), 0.0
            fresh = db.execute(
                "INSERT OR IGNORE INTO receipts VALUES (?)", (receipt,)
            ).rowcount
            if not _matches_interval(row, work_id, selection, previous_seconds):
                return None, 0.0
            if not fresh:
                return _work(db, row), 0.0
            if life:
                store = hobby_life.Store(db)
                state = store.read()
            if life and state.next == "rest":
                return None, 0.0
            total = min(_FINISH, round(row["seconds"] + seconds, 6))
            db.execute("UPDATE works SET seconds=? WHERE id=?", (total, work_id))
            previous = _info(row)
            before = row
            row = _active(db, store=store if life else None)
            stage = _info(row).stage
            if previous.stage != stage:
                _record_stage_result(db, before, stage)
                _drop_budget(db, work_id)
                if (
                    previous.kind == "cover" and previous.stage == 1 and stage == 2
                    and self._blank_cover is not None
                    and self._blank_cover[:2] == (work_id, selection)
                    and self._blank_cover[2] is seat
                ):
                    motif = _motif(music)
                    if motif:
                        _add_motif(db, work_id, motif)
                prior = _draft_template(row, previous.stage)
                prefs = _preferences(db)
                keep_paint = previous.stage >= 2
                row = _render(
                    db, row, prefs, prior.playful if prior else None, prior.album if prior else None, prior, keep_paint,
                )
                if total >= _FINISH and credit_day is not None:
                    # A cross-midnight completion belongs to the day it was
                    # earned. Re-entering work that day must retain the original.
                    db.execute("UPDATE book SET visited=max(visited, ?)", (credit_day.isoformat(),))
                if row["kind"] == "cover" and total >= _FINISH:
                    reuse, self._reuse, self.palette_echo = self._reuse, None, None
                    if reuse is not None and shown is not None:
                        sample, marker = reuse
                        try:
                            if db.execute(
                                "SELECT 1 FROM preferences WHERE key='next_palette' AND rowid=?", (marker,)
                            ).fetchone():
                                self.palette_echo = PaletteEcho.check(db, sample, shown, row, prefs.get("next_palette"))
                        except Exception:
                            pass  # Optional evidence cannot hold up the finished cover.
                    db.execute("DELETE FROM preferences WHERE key='next_palette'")
            source = self._insert_source
            if total == _FINISH and source and source.story == work_id:
                self._insert_source = None
                if source.selection == selection and source.shown is shown:
                    try:
                        track = source.check(db, row["content"])
                        if track:
                            self._insert_source = replace(source, track=track)
                    except Exception:
                        pass  # An optional echo must never prevent settlement.
            work = _work(db, row, selection=before["selection"], store=store if life else None,
                         previous=self._last_print)
            if total == _FINISH:
                try:
                    # Only writers build this accelerator. Read-only v1 books
                    # without it use the same exact comparison.
                    db.execute("CREATE INDEX IF NOT EXISTS work_editions ON works(kind, title, seconds)")
                    skip = _reprint(db, row) is not None
                except (ValueError, sqlite3.Error):
                    skip = True  # A failed optional check cannot invalidate earned progress.
                if skip:
                    work = replace(work, skip_offer=True)
            earned = round(total - previous.seconds, 6)
            if life and earned > 0:
                store.update(hobby_motivation.credit(
                    state, kind=work.kind, day=credit_day, seconds=earned, complete=work.complete, at=at,
                ))
            return work, total - previous.seconds


# Original local compositions. No chat, task, or inferred personal data enters
# a work. Published originals stay in SQLite even if future templates change.
_STORIES = (
    (
        ("月亮的零钱", "今晚月薪到账"),
        "猫在回家的路上捡到半枚月亮，塞进外套口袋，口袋立刻变成一扇小窗。",
        "她试着在窗里栽了一棵薄荷。傍晚，整条街的影子都闻起来凉凉的。",
        (
            "夜里她没拉窗帘。那点光刚好够楼下的小蜗牛看清门牌。",
            "蜗牛来交房租，递上半片生菜。猫说，下个月请直接打到碗里。",
        ),
        "另一半月亮也找到了。在外套另一边，给一只怕黑的手暖了整整一冬。",
    ),
    (
        ("雨的图书馆", "逾期的乌云"),
        "星期四的图书馆借出了一场雨。借书卡上留着三颗湿漉漉的爪印。",
        "猫撑伞去催还。巷尾有个孩子，正拿一只掉了漆的铁盒，接住最后几个音符。",
        (
            "她把还书日改成蝉鸣响起的那天，轻轻合上了伞。",
            "铁盒问能不能续借。猫翻了翻规定，给它办了一张家庭卡。",
        ),
        "猫把雨声录进一枚贝壳。后来每个睡不着的夜里，枕边都多了一小片屋檐。",
    ),
    (
        ("末班车的花", "乘客请勿发芽"),
        "开往山顶的末班车上，靠窗的座位长出了一朵蒲公英。",
        "猫把票夹交给它。经过隧道时，整节车厢都听见种子在小声商量各自的去处。",
        (
            "天亮时，每扇半开的车窗都停了一朵小小的云。",
            "列车员数了三遍，还是把这一车毛茸茸的逃票者全算在猫头上。",
        ),
        "它们约好来年春天一起回站台。猫备了一把长椅，还特意把坐垫晒得暖暖的。",
    ),
)


_JOURNALS = _STORIES + hobby_chapters.STORIES + hobby_neighbours.STORIES


def _chapter(edition: int, legacy: bool, cycle: int) -> int | None:
    index = (edition - 1) % cycle
    return None if legacy or index < 3 else index - 3


def _earlier_editions(db, row, prefix: str, number_format: str, suffix: str):
    """Compare only matching completed titles, newest first, across the entire shelf."""
    return db.execute("""
        SELECT id, edition FROM works
        WHERE kind=? AND title=? AND seconds=? AND id<>? AND typeof(edition)='integer'
        AND edition > 0 AND edition < ? AND content COLLATE BINARY = ? || printf(?, edition) || ?
        ORDER BY rowid DESC
    """, (row["kind"], row["title"], _FINISH, row["id"], row["edition"], prefix, number_format, suffix))


def _cover_reprint(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, int] | None:
    edition = row["edition"]
    cycle = _prior_cycle("cover", row["title"], edition) or _COVER_CYCLE
    if edition <= cycle:
        return None
    # Even an exact base match cannot establish the same illustrated work.
    if hobby_series.read(db, row["id"]) is not None:
        return None
    # Only the printed issue number varies freely. Keep all SVG bytes,
    # including the reverse, palette, and any musical ornament.
    label = "WINDOW SEAT  /  "
    front, number, rest = row["content"].partition(f"{label}{edition:03d}</text>")
    if not number:
        raise ValueError("Missing cover issue number")
    candidates = _earlier_editions(db, row, front + label, "%03d", "</text>" + rest)
    # A separately chosen name can distinguish two otherwise identical originals.
    title = _display_title(db, row)
    matches = (item for item in candidates if (alias(db, item[0], row["title"]) or row["title"]) == title
               and hobby_series.read(db, item[0]) is None)
    chapter = _chapter(edition, False, cycle)
    if chapter is None:
        match = next(matches, None)  # These first three drawings have fixed faces.
        return (match[0], match[1]) if match else None
    # Only exact v1 matches need an expression check. Rebuild the known
    # numbered string, never load or redraw the rest of the shelf.
    default = row["title"] == hobby_chapters.ALBUMS[chapter][0][1]
    current = hobby_titles.expression(db, row["id"], row["content"])
    for work_id, prior in matches:
        base = f"{front}{label}{prior:03d}</text>{rest}"
        earlier = hobby_titles.expression(db, work_id, base)
        if (default if current is None else current) == (default if earlier is None else earlier):
            return work_id, prior
    return None


def _reprint(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, int] | None:
    """An earlier matching edition, not a judgement about views or preferences."""
    if row["kind"] == "cover":
        return _cover_reprint(db, row)
    edition = row["edition"]
    cycle = _prior_cycle("journal", row["title"], edition) or len(_JOURNALS)
    if edition <= cycle:
        return None
    # Strip only the exact edition token we just rendered. An added ending,
    # different insert, or even one different byte is not the same original.
    prefix = _heading(row["title"])
    header = prefix + f"{edition:02d}"
    if not row["content"].startswith(header + "*"):
        raise ValueError("Missing journal issue number")
    suffix = row["content"][len(header):]
    # Equal v1 bases alone do not establish an identical joint story.
    # Each cover belongs to at most one story in this role.
    if hobby_memories.read(db, row["id"]) is not None:
        return None
    for work_id, number in _earlier_editions(db, row, prefix, "%02d", suffix):
        if hobby_memories.read(db, work_id) is None:
            return work_id, number
    return None


def _heading(title: str) -> str:
    return f"# {title}\n\n*窗边短篇 · "


def _journal(
    edition: int, stage: int, playful: bool, *, legacy=False, album: str | None = None, cycle=None,
) -> tuple[str, str]:
    chapter = _chapter(edition, legacy, cycle or len(_JOURNALS))
    if chapter is None:
        scene = (edition - 1) % len(_STORIES)
        titles, start, middle, endings, alternate = _STORIES[scene]
        bookmark = (
            "夹页上，薄荷叶还带一点月光。",
            "借书卡背面有一朵小小的乌云。",
            "车票背面，一粒种子等待发车。",
        )[scene]
    else:
        titles, start, middle, endings, alternate, bookmark = _JOURNALS[len(_STORIES) + chapter]
    title = titles[playful]
    parts = [
        f"{_heading(title)}{edition:02d}*",
        start,
        middle,
        endings[playful],
    ]
    if album is not None:
        parts[0] += f"\n*《{album}》唱片夹页*"
    if stage == 4:
        parts.append(f"*{bookmark}*")
    if edition >= FIRST_EXPANDED_EDITION and stage == 4:
        parts.extend(["---", "## 另一种结尾", alternate])
    if stage == 4 and album is not None:
        parts.extend(["---", _INSERTS[album][playful]])
    return title, "\n\n".join(parts[: stage + 1] if stage < 4 else parts) + "\n"


_ALBUMS = (
    (("月台以南", "猫爪星球来电"), ("擦亮月亮", "失重那一秒", "寄往南极的晚安")),
    (
        ("窗外的小节", "楼上装修队不插电现场"),
        ("瓦片练习曲", "四拍一滴", "周末八点的返场"),
    ),
    (("远方邮船", "打捞一条咸鱼"), ("橘子汽水", "风把船票吹走了", "灯塔值夜班")),
)


_COVER_CYCLE = len(_ALBUMS) + len(hobby_chapters.ALBUMS)


_INSERTS = {
    title: pair
    for (titles, _), pair in zip(_ALBUMS + hobby_chapters.ALBUMS, hobby_chapters.INSERTS, strict=True)
    for title in titles
}


def _track_number(album: str, content: str) -> int | None:
    # Match a single complete track title in the insert itself. Similar
    # imagery, short common words, and the story's own prose do not count.
    insert = next((s for s in _INSERTS[album] if content.endswith("\n\n" + s + "\n")), None)
    if insert:
        for titles, tracks in _ALBUMS + hobby_chapters.ALBUMS:
            if album in titles:
                hits = [n for n, name in enumerate(tracks, 1) if len(name) >= 3 and name in insert]
                return hits[0] if len(hits) == 1 else None
    return None


def _finished_album(row: sqlite3.Row | None) -> _Composition | None:
    if row is None or row["kind"] != "cover" or row["seconds"] != _FINISH:
        return None
    return _template("cover", row["title"], row["content"], 4, row["edition"])


def _prior_cycle(kind: str, title: str, edition: int) -> int | None:
    # Earlier books do not store a renderer version. Only consider the exact
    # slot a previous cycle used. Acceptance still requires matching the full
    # original, including its edition number, at the stored stage.
    if not title:
        return None
    originals = _STORIES if kind == "journal" else _ALBUMS
    if title in originals[(edition - 1) % len(originals)][0]:
        return len(originals)
    chapters = hobby_chapters.STORIES if kind == "journal" else hobby_chapters.ALBUMS
    slot = (edition - 1) % 12 - len(originals)
    if slot >= 0 and title in chapters[slot][0]:
        return 12
    if kind == "journal" and edition > 24 and title in _JOURNALS[(edition - 1) % 24][0]:
        return 24
    return None


def matches_template(kind: str, title: str, content: str, stage: int, edition: int, *, displayed=False) -> bool:
    return _match(kind, title, content, stage, edition, displayed=displayed) is not None


def _match(kind: str, title: str, content: str, stage: int, edition: int, *, displayed=False) -> str | None:
    matched = _template(kind, title, content, stage, edition, displayed=displayed)
    return matched.key if matched else None


@dataclass(frozen=True, slots=True)
class _Composition:
    key: str
    playful: bool
    album: str | None = None
    motif: str | None = None


def _template(kind: str, title: str, content: str, stage: int, edition: int, *, displayed=False) -> _Composition | None:
    # A finished original can predate every current preference and the
    # optional motif table. Compare both fields, never regenerate the output.
    if (
        kind not in _KINDS or type(edition) is not int or not 1 <= edition <= 999_999
        or type(content) is not str or not 0 < len(content) <= 32_768
    ):
        return None
    cycle = _prior_cycle(kind, title, edition)
    saved = title, content
    for playful in (False, True):
        if kind == "journal":
            if saved == _journal(edition, stage, playful, cycle=cycle):
                return _Composition("journal", playful)
            if edition > len(_STORIES):
                for album in _INSERTS:
                    if saved == _journal(edition, stage, playful, cycle=cycle, album=album):
                        return _Composition("journal", playful, album)
        else:
            for palette in _PALETTES:
                for motif in (None, *_ORNAMENTS):
                    candidate = _cover(edition, stage, playful, palette, motif, cycle=cycle)
                    if saved == candidate:
                        return _Composition(palette, playful, motif=motif)
                    if displayed and title == candidate[0] and saved == _cover(
                        edition, stage, playful, palette, motif, cycle=cycle, expression=not playful,
                    ):
                        return _Composition(palette, not playful, motif=motif)
    return None


def journal_insert(work: Work, edition: int) -> str | None:
    """Return only the cover title printed on this exact, finished story."""
    if work.kind != "journal" or work.seconds != _FINISH or edition <= len(_STORIES):
        return None
    composition = _template("journal", work.title, work.content, 4, edition)
    return composition.album if composition is not None else None


def known_title(kind: str, title: object) -> bool:
    """Only locally authored template titles may enter a conversational reply."""
    choices = {
        "journal": _JOURNALS,
        "cover": _ALBUMS + hobby_chapters.ALBUMS,
    }.get(kind, ())
    return type(title) is str and any(title in entry[0] for entry in choices)


def _cover(
    edition: int, stage: int, playful: bool, palette: str, motif: str | None = None, *,
    legacy=False, cycle=None, expression=None,
) -> tuple[str, str]:
    scene = (edition - 1) % len(_ALBUMS)
    chapter = _chapter(edition, legacy, cycle or _COVER_CYCLE)
    titles, tracks = _ALBUMS[scene] if chapter is None else hobby_chapters.ALBUMS[chapter]
    title = titles[playful]
    ink, mid, sky, sun = (
        _PALETTES[palette]
        if stage >= 2
        else ("#504943", "#928980", "#dbd5c8", "#eeebe0")
    )
    paper = "#fff6e3"
    back = edition >= FIRST_EXPANDED_EDITION and stage == 4
    width = 1376 if back else 680
    # Hand-cut paper shapes, a different background per theme, then the
    # character, typography and print details on successive stages.
    pieces = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 680" width="{width}" height="680">',
        f"<title>{escape(title)}</title>",
        f'<rect width="{width}" height="680" fill="{paper}"/>',
        f'<g font-family="Microsoft YaHei, PingFang SC, sans-serif" fill="{ink}">',
        '<rect x="32" y="65" width="616" height="436" rx="20"/>',
        f'<g fill="{sky}"><circle cx="505" cy="196" r="102"/></g>',
    ]
    if chapter is not None:
        pieces.append(hobby_chapters.backdrop(chapter, ink, mid, sky, sun, paper))
    elif scene == 0:
        pieces.append(
            f'<ellipse cx="505" cy="196" rx="138" ry="27" transform="rotate(-22 505 196)" fill="none" stroke="{sun}" stroke-width="10"/>'
        )
        for x, y in (
            (93, 144),
            (260, 157),
            (338, 101),
            (586, 371),
            (511, 306),
            (105, 367),
        ):
            pieces.append(
                f'<path fill="{sun}" d="M{x} {y}l5 15 15 5-15 5-5 15-5-15-15-5 15-5Z"/>'
            )
    elif scene == 1:
        for x in range(80, 604, 52):
            for y in (116, 192, 268):
                pieces.append(
                    f'<path d="M{x} {y + x % 31}l-12 30" stroke="{mid}" stroke-width="5" stroke-linecap="round"/>'
                )
        pieces.append(
            f'<path fill="{mid}" d="M40 456V356l70-70 72 70v-72l87-64 87 64v70l84-64 77 64v-30l70-65 53 53v144Z"/>'
        )
    else:
        pieces.append(
            f'<path fill="{mid}" d="M42 388Q124 338 189 388T334 388T494 388T638 388V471H42Z"/>'
        )
        pieces.append(
            f'<path fill="{paper}" d="M438 335l27-165h41l28 165zM452 149l33-36 36 36z"/>'
        )
        pieces.append(f'<path fill="{sun}" d="M429 215h110v33H429Zm0 69h110v32H429Z"/>')
    pieces.extend(
        [
            f'<g stroke="{ink}" stroke-width="9" stroke-linejoin="round" stroke-linecap="round">',
            f'<path fill="{paper}" d="M145 322L132 185l107 61q36-11 78 0l89-70-2 147q50 150-126 150T145 322Z"/>',
            f'<path fill="{sun}" d="M160 268l-4-45 48 33zm188-13 36-36-1 53Z" stroke="none"/>',
            ('<path fill="none" d="M204 343q19 24 36 0m53 0q18 24 36 0m-79 33q7 14 17 1 11 13 20-1"/>'
             if chapter is None else hobby_chapters.expression(chapter, playful if expression is None else expression, ink, paper, sun)),
            f'<path stroke="none" fill="{mid}" d="M170 363h42v12h-42zm155 0h42v12h-42z"/>',
            f'<path fill="none" stroke="{sun}" stroke-width="14" d="M126 330C79 92 453 90 420 330"/>',
            f'<rect x="103" y="302" width="54" height="105" rx="21" fill="{sun}"/>',
            f'<rect x="389" y="302" width="54" height="105" rx="21" fill="{sun}"/></g>',
            f'<text x="39" y="46" font-size="16" letter-spacing="4">WINDOW SEAT  /  {edition:03d}</text>',
        ]
    )
    if motif in _ORNAMENTS:
        pieces.append(
            f'<path fill="none" stroke="{ink}" stroke-width="4" stroke-linecap="round" d="{_ORNAMENTS[motif]}"/>'
        )
    if scene == 1 and stage >= 2:
        pieces.extend(
            [
                f'<path fill="{sun}" stroke="{ink}" stroke-width="7" d="M157 286a115 100 0 0 1 230 0Z"/>',
                f'<rect x="139" y="277" width="268" height="20" rx="10" fill="{sun}" stroke="{ink}" stroke-width="7"/>',
                f'<path stroke="{ink}" stroke-width="7" fill="none" d="M255 194v65m34-65v65"/>',
            ]
        )
    if stage >= 3:
        if chapter is not None:
            pieces.append(hobby_chapters.print_detail(chapter, ink, sun, paper))
        pieces.append(
            f'<text x="36" y="577" font-size="44" font-weight="bold">{escape(title)}</text>'
        )
    if stage == 4:
        pieces.extend(
            [
                f'<path d="M36 602H644" stroke="{ink}" stroke-width="2"/>',
                '<text x="37" y="642" font-size="16" letter-spacing="5">A   /   33 ⅓ RPM</text>',
                f'<circle cx="607" cy="550" r="32"/><circle cx="607" cy="550" r="12" fill="{sun}"/>',
            ]
        )
    if back:
        pieces.append(
            f'<g transform="translate(696 0)"><rect width="680" height="680" fill="{ink}"/>'
        )
        for radius in range(236, 44, -14):
            pieces.append(
                f'<circle cx="482" cy="208" r="{radius}" fill="none" stroke="{mid}" stroke-width="2"/>'
            )
        pieces.append(
            f'<circle cx="482" cy="208" r="47" fill="{sun}"/><circle cx="482" cy="208" r="5"/>'
        )
        pieces.append(
            f'<g fill="{paper}"><text x="40" y="72" font-size="20" letter-spacing="5">B  /  TRACKS</text>'
        )
        for index, name in enumerate(tracks, start=1):
            pieces.append(
                f'<text x="40" y="{366 + 80 * index}" font-size="28">0{index}　{escape(name)}</text>'
            )
        pieces.append("</g></g>")
    pieces.append("</g></svg>")
    return title, "\n".join(pieces)


def journal_print(db, work: Work, edition: int, *, store=None, previous: _LastPrint | None = None) -> Work:
    """Rebuild the exact shared text from its v1 base and frozen source, without loading a cover."""
    if work.kind != "journal":
        return work
    source = work.source or hobby_memories.read(db, work.id, store=store)
    if source is None:
        return work
    # Credit changes the clock, not this stage's text. Compare the actual
    # source from this transaction as well as the selection and exact base.
    key = (work.id, work.selection, edition, work.stage, work.title, work.content, source)
    saved = previous.entry if previous is not None else None
    if saved is not None and key == saved[0]:
        return replace(work, content=saved[1], source=source)
    from . import hobby_story

    composition = _template(work.kind, work.title, work.content, work.stage, edition)
    if source.version == 1 and composition and composition.album is None:
        content = hobby_story.render(
            work.content, title=source.title, stage=work.stage, motif=source.motif, feedback=source.feedback,
        )
        if content != work.content:
            if previous is not None:
                previous.entry = key, content
            return replace(work, content=content, source=source)
    return replace(work, source=None) if work.source is not None else work


def _cover_projection(
    db, work_id, title, base, stage, edition, *, link: hobby_series.Link | None,
    lettering=None, previous=None, checked=False,
) -> tuple[str, str, hobby_series.Link | None]:
    """Apply the lettering and the illustration to the same verified print."""
    if lettering is None:
        lettering = alias(db, work_id, title) or title
    elif lettering not in (cover_title_pair(title) or ()):
        raise ValueError("unknown lettering for this cover")
    expression = hobby_titles.expression(db, work_id, base)
    image = base
    if lettering != title or expression is not None or (link and not checked):
        if type(base) is not str or not base.strip():
            return title, base, None
        # An ordinary settlement only changes seconds. Reuse the verified
        # recipe for this exact stage without retaining a drawing or a story.
        key = (work_id, title, stage, edition, _digest(base)) if previous is not None else None
        saved = previous.cover if previous is not None else None
        template = saved[1] if saved and key == saved[0] else _template("cover", title, base, stage, edition)
        if template is None:
            return title, base, None
        if previous is not None:
            previous.cover = key, template
        if lettering != title or (expression is not None and expression != template.playful):
            # Switching lettering alone keeps the face, including older
            # editions without a separate expression setting.
            playful = template.playful if lettering == title else not template.playful
            _, image = _cover(
                edition, stage, playful, template.key, template.motif,
                cycle=_prior_cycle("cover", title, edition),
                expression=template.playful if expression is None else expression,
            )
    if link is not None:
        from . import hobby_series_art

        illustrated = hobby_series_art.render(image, stage, link)
        if illustrated != image:
            return lettering, illustrated, link
    return lettering, image, None


def project_cover(
    db, work: Work, edition: int, *, store=None, previous=None, checked=False,
    verified_series: hobby_series.Link | None = None,
) -> Work:
    link = verified_series
    if link is None:
        link = hobby_series.read(db, work.id, store=store)
    elif (link.cover_id, link.cover_edition) != (work.id, edition):
        raise ValueError("illustration does not match the requested edition")
    title, content, series = _cover_projection(
        db, work.id, work.title, work.content, work.stage, edition,
        link=link, previous=previous, checked=checked,
    )
    if series is None and title == work.title and content == work.content:
        return work
    return replace(work, title=title, content=content, series=series)


def cover_print(
    db, work_id, title, base, stage, edition, *, lettering: str | None = None, include_series: bool = True,
) -> tuple[str, str]:
    """Reproduce the same visible print for a frozen source or display receipt."""
    return _cover_projection(
        db, work_id, title, base, stage, edition, lettering=lettering,
        link=hobby_series.read(db, work_id) if include_series else None,
    )[:2]


def display_cover(db, work_id, title, base, stage, edition):
    return cover_print(db, work_id, title, base, stage, edition)[1]


def _display_print(db, row):
    if row["kind"] != "cover":
        return row["title"], row["content"]
    return cover_print(db, row["id"], row["title"], row["content"], _stage_at(row["seconds"]), row["edition"])


def _display_digest(db, row):
    return _digest(_display_print(db, row)[1])


def _draft_template(row: sqlite3.Row, stage: int) -> _Composition | None:
    # Recover a composition only from the exact previous local template.
    # A matching title alone cannot select a style.
    return _template(row["kind"], row["title"], row["content"], stage, row["edition"])


def _render(
    db: sqlite3.Connection, row: sqlite3.Row, prefs: dict[str, str], variant: bool | None = None,
    album: str | None = None, prior: _Composition | None = None, keep_paint: bool = False,
) -> sqlite3.Row:
    work = _info(row)
    edition = row["edition"]
    cycle = _prior_cycle(work.kind, row["title"], edition)
    # Store the composition itself, never a mood, its origin or a preference.
    style = prefs.get(work.kind + "_style", prefs.get("style"))
    if style is not None:
        playful = style == "playful"
    elif variant is not None:
        playful = variant
    else:
        # Opening a cover and clearing an override use the same default.
        # The first three designs have fixed faces, including legacy drafts.
        playful = bool(edition % 2)
        if (work.kind == "cover" and (edition - 1) // _COVER_CYCLE % 2
                and _chapter(edition, False, cycle or _COVER_CYCLE) is not None):
            playful = not playful
    if work.kind == "journal":
        title, content = _journal(edition, work.stage, playful, cycle=cycle, album=album)
    else:
        # A 24-cover cycle would otherwise line up with all three
        # palettes forever. Preserve actual paint on older, resumed drafts.
        series = (edition - 1) // _COVER_CYCLE
        default = (prior.key if prior and keep_paint
                   else tuple(_PALETTES)[(edition - 1 + series) % len(_PALETTES)])
        palette = prefs.get("next_palette", prefs.get("palette", default))
        motif = None
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cover_motifs'"
        ).fetchone():
            saved = db.execute(
                "SELECT shape FROM cover_motifs WHERE work_id=?", (work.id,)
            ).fetchone()
            if saved:
                motif = saved[0]
        # Fix the title when this draft is first opened. The drawing may
        # later be recolored or restyled without revisiting a future request.
        lettering = None
        if not row["title"]:
            if "cover_title" in prefs:
                lettering = prefs["cover_title"] == "playful"
        elif prior is not None:
            bound = hobby_titles.expression(db, work.id, row["content"])
            if bound is not None:
                if style is None and variant is not None:
                    playful = bound
                lettering = prior.playful
        title, content = _cover(
            edition, work.stage, playful if lettering is None else lettering, palette, motif, cycle=cycle,
        )
        if lettering is not None:
            hobby_titles.bind(db, work.id, content, playful)
    db.execute(
        "UPDATE works SET title=?, content=? WHERE id=?", (title, content, work.id)
    )
    return db.execute("SELECT * FROM works WHERE id=?", (work.id,)).fetchone()
