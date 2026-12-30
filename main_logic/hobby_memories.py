"""A jointly chosen cover name can inform one new story in the same role book."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .hobby_ledger import Work
    from .hobby_life import Store


class ReadUnavailable(RuntimeError):
    """An album read failed, so the caller cannot report an empty collection."""


@dataclass(frozen=True, slots=True)
class Source:
    work_id: str
    title: str
    revision: int
    feedback: str | None = None
    motif: str | None = None
    version: int = 1
    original_title: str = ""


# The v1 originals and their closed schemas stay unchanged. An alias can be
# withdrawn later, so freeze the facts used at insertion, never the bodies.
_SCHEMA = """CREATE TABLE hobby_memories (
    story_id TEXT PRIMARY KEY, cover_id TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    revision INTEGER NOT NULL, feedback TEXT, motif TEXT, version INTEGER NOT NULL,
    original_title TEXT NOT NULL, print_digest TEXT NOT NULL
)"""
_FIELDS = "id,kind,created,seconds,edition,title,content"
_MATERIAL = ("cover_id", "title", "revision", "feedback", "motif", "version", "original_title")
_JOIN_COLUMNS = "".join(f", m.{field} AS memory_{field}" for field in _MATERIAL)


def _present(db: sqlite3.Connection, *, strict: bool = False) -> bool:
    row = db.execute("SELECT sql FROM sqlite_master WHERE name='hobby_memories' COLLATE NOCASE").fetchone()
    if strict and row and row[0] != _SCHEMA:
        raise ReadUnavailable
    return bool(row and row[0] == _SCHEMA)


def claim(db: sqlite3.Connection, story_id: str, *, store: Store | None = None) -> Source | None:
    """Claim only inside the journal insert, before rendering its first stage."""
    from . import hobby_ledger as ledger, hobby_life

    if not db.in_transaction or not ledger._revision(story_id) or (store is not None and store._db is not db):
        return None
    schemas = dict(db.execute(
        "SELECT lower(name),sql FROM sqlite_master "
        "WHERE name COLLATE NOCASE IN ('cover_naming','cover_aliases','hobby_memories')"
    ))
    if (schemas.get("cover_naming") != ledger._NAMING_SQL or schemas.get("cover_aliases") != ledger._ALIASES_SQL
            or schemas.get("hobby_memories", _SCHEMA) != _SCHEMA):
        return None
    if not db.execute(
        "SELECT 1 FROM works WHERE id=? AND kind='journal' AND seconds=0 AND title='' AND content=''",
        (story_id,),
    ).fetchone():
        return None
    available = ""
    if "hobby_memories" in schemas:
        available = "AND NOT EXISTS (SELECT 1 FROM hobby_memories m WHERE m.cover_id=w.id OR m.story_id=?) "
    # An appointment alone, a completed cover, or a display receipt is not a choice.
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    for row in cursor.execute(
        "SELECT w.*,a.revision,a.choice FROM cover_aliases a JOIN works w ON w.id=a.work_id "
        "JOIN cover_naming n ON n.slot=1 WHERE w.kind='cover' AND w.seconds=? "
        "AND typeof(n.revision)='integer' AND a.revision BETWEEN 2 AND n.revision "
        + available + "ORDER BY a.revision DESC",
        (ledger.WORK_SECONDS, story_id) if available else (ledger.WORK_SECONDS,),
    ):
        if (not ledger._revision(row["id"]) or type(row["revision"]) is not int
                or type(row["choice"]) is not int or row["choice"] not in (0, 1)):
            continue
        template = ledger._finished_album(row)
        titles = ledger.cover_title_pair(row["title"])
        if template and titles:
            break
    else:
        return None
    cursor.close()
    entry = (store or hobby_life.Store(db)).entry(row["id"])
    source = Source(row["id"], titles[row["choice"]], row["revision"], entry.feedback, template.motif,
                    original_title=row["title"])
    if "hobby_memories" not in schemas:
        db.execute(_SCHEMA)
        if store is not None:
            store._schemas["hobby_memories"] = _SCHEMA
    db.execute(
        "INSERT INTO hobby_memories VALUES(?,?,?,?,?,?,?,?,?)",
        (story_id, source.work_id, source.title, source.revision, source.feedback, source.motif,
         source.version, source.original_title, ledger._display_digest(db, row)),
    )
    return source


def active_join(store: Store | None) -> tuple[str, str]:
    """Use the existing active-work query. An older book needs no extra columns."""
    if store is None or store._schemas.get("hobby_memories") != _SCHEMA:
        return "", ""
    return _JOIN_COLUMNS, " LEFT JOIN hobby_memories m ON m.story_id=works.id AND works.kind='journal'"


def remember(store: Store | None, row: sqlite3.Row | None) -> None:
    """Retain neither original. A proven absence lasts only for this transaction."""
    if store is None:
        return
    store.active_story = None
    if row and row["kind"] == "journal" and "memory_cover_id" in row.keys():
        fields = tuple(row[f"memory_{key}"] for key in _MATERIAL)
        store.active_story = row["id"], _source(fields) if fields[0] else None


def _source(values) -> Source | None:
    from . import hobby_ledger as ledger

    source = Source(*values)
    if (not ledger._revision(source.work_id) or type(source.revision) is not int or source.revision < 2
            or source.version != 1 or source.feedback not in (None, "encourage", "redirect")
            or source.motif not in (None, "bars", "waves")
            or source.title not in (ledger.cover_title_pair(source.original_title) or ())):
        return None
    return source


def _record(db, story_id):
    row = db.execute(
        f"SELECT {','.join(_MATERIAL)},print_digest FROM hobby_memories WHERE story_id=?", (story_id,),
    ).fetchone()
    if row and (source := _source(row[:-1])):
        return source, row[-1]
    return None


def read(db: sqlite3.Connection, story_id: str, *, store: Store | None = None) -> Source | None:
    """Project the frozen story inputs without re-opening a cover or following a live alias."""
    if store is not None:
        if store._db is not db:
            return None
        if store.active_story and store.active_story[0] == story_id:
            return store.active_story[1]
    try:
        present = store._schemas.get("hobby_memories") == _SCHEMA if store is not None else _present(db)
        if present and (saved := _record(db, story_id)):
            return saved[0]
    except sqlite3.Error:
        pass
    return None


def attachment(
    db: sqlite3.Connection, story_id: str, source: Source | None, active: str | None, selection: int,
) -> tuple[Source, Work] | None:
    """Check the bound original and its lettering inside the caller's read transaction."""
    from . import hobby_ledger as ledger, hobby_preview

    saved = _record(db, story_id)
    if not saved or (source is not None and source != saved[0]):
        return None
    frozen, digest = saved
    art = db.execute(f"SELECT {_FIELDS} FROM works WHERE id=? AND kind='cover'", (frozen.work_id,)).fetchone()
    if not art or art["seconds"] != ledger.WORK_SECONDS or art["title"] != frozen.original_title:
        return None
    cover = hobby_preview._checked_work(art, active, selection)
    # A story written by an earlier release saw this same cover without
    # its series illustration. Only the exact print recorded then can match.
    for include_series in (True, False):
        title, content = ledger.cover_print(
            db, cover.id, cover.title, cover.content, cover.stage, art["edition"],
            lettering=frozen.title, include_series=include_series,
        )
        if title == frozen.title and ledger._digest(content) == digest:
            return frozen, replace(cover, title=title, content=content)
    return None


def read_pair(
    identity: tuple[Path, str], story_id: str | None, source: Source | None, *, strict: bool = False,
) -> tuple[Work, Work] | None:
    """In strict mode reserve None for a missing book, table or completed story."""
    from . import hobby_ledger as ledger, hobby_preview

    def unavailable():
        if strict:
            raise ReadUnavailable from None
        return None

    if (story_id is None) != (source is None):
        return unavailable()
    book = ledger.HobbyLedger(*identity, create=False)
    try:
        if strict:
            try:
                book.path.stat()
            except FileNotFoundError:
                return None
        with book._db(timeout=0.25) as db:
            if not _present(db, strict=strict):
                return None
            if story_id is None:
                latest = db.execute(
                    "SELECT m.story_id FROM hobby_memories m JOIN works w ON w.id=m.story_id "
                    "WHERE w.kind='journal' AND w.seconds=? ORDER BY m.rowid DESC LIMIT 1",
                    (ledger.WORK_SECONDS,),
                ).fetchone()
                if not latest:
                    return None
                story_id = latest[0]
            active, selection = db.execute("SELECT active,selection FROM book").fetchone()
            if source is not None and story_id != active:
                return unavailable()
            story = db.execute(f"SELECT {_FIELDS} FROM works WHERE id=? AND kind='journal'", (story_id,)).fetchone()
            pair = attachment(db, story_id, source, active, selection)
            if not story or not pair:
                return unavailable()
            frozen, cover = pair
            journal = hobby_preview._checked_work(story, active, selection)
            printed = ledger.journal_print(db, replace(journal, source=frozen), story["edition"])
            if printed.source == frozen:
                return printed, cover
    except (sqlite3.Error, TypeError, ValueError, OSError):
        pass
    return unavailable()
