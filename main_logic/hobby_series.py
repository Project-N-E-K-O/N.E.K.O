"""One finished story may inspire one later illustration in the same v1 book."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import astuple, dataclass, fields
from datetime import date
from typing import TYPE_CHECKING

from . import hobby_memories

if TYPE_CHECKING:
    from .hobby_ledger import Work
    from .hobby_life import Store


@dataclass(frozen=True, slots=True)
class Link:
    story_id: str
    story_title: str
    story_edition: int
    cover_id: str
    cover_title: str
    cover_edition: int
    subject: str
    motif: str | None = None
    version: int = 1


_SCHEMA = """CREATE TABLE hobby_series (
    story_id TEXT PRIMARY KEY, story_title TEXT NOT NULL, story_edition INTEGER NOT NULL,
    cover_id TEXT NOT NULL UNIQUE, cover_title TEXT NOT NULL, cover_edition INTEGER NOT NULL,
    subject TEXT NOT NULL, motif TEXT, version INTEGER NOT NULL, witness TEXT NOT NULL
)"""
_FIELDS = tuple(field.name for field in fields(Link))
_COLUMNS = "".join(f",s.{key} AS series_{key}" for key in (*_FIELDS, "witness"))
_ORIGIN = (*hobby_memories._MATERIAL, "print_digest")
_WORK = "id,kind,created,seconds,edition,title,content"


def present(db: sqlite3.Connection) -> bool:
    row = db.execute("SELECT sql FROM sqlite_master WHERE name='hobby_series' COLLATE NOCASE").fetchone()
    return bool(row and row[0] == _SCHEMA)


def _origin(schemas):
    if schemas.get("hobby_memories") != hobby_memories._SCHEMA:
        return "", ""
    return (",".join(f"sm.{key} AS origin_{key}" for key in _ORIGIN),
            " LEFT JOIN hobby_memories sm ON sm.story_id=j.id")


def _witness(link: Link, row: sqlite3.Row) -> str:
    """Bind the exact story print inputs, including any frozen source, without copying the text."""
    from .hobby_ledger import _digest

    source = None
    if "origin_cover_id" in row.keys() and row["origin_cover_id"] is not None:
        source = tuple(row[f"origin_{key}"] for key in _ORIGIN)
    return _digest(json.dumps((astuple(link), row["story_body"], source), ensure_ascii=False))


def _join(schemas):
    from .hobby_ledger import WORK_SECONDS

    origin, extra = _origin(schemas)
    columns = _COLUMNS + ",j.content AS story_body" + ("," + origin if origin else "")
    join = (
        " LEFT JOIN hobby_series s ON s.cover_id=works.id AND works.kind='cover'"
        " AND s.cover_edition=works.edition"
        " LEFT JOIN works j ON j.id=s.story_id AND j.kind='journal'"
        f" AND j.seconds={WORK_SECONDS} AND j.edition=s.story_edition AND j.title=s.story_title"
    )
    return columns, join + extra


def active_join(store: Store | None) -> tuple[str, str]:
    """Piggyback on the existing active selection. Older books need no query."""
    if store is None or store._schemas.get("hobby_series") != _SCHEMA:
        return "", ""
    return _join(store._schemas)


def _checked(row: sqlite3.Row | None) -> Link | None:
    # A failed optional join can leave only the v1 work. Keep that print
    # and cache the absence instead of issuing the same failing query.
    if not row or "story_body" not in row.keys() or not row["story_body"]:
        return None
    from . import hobby_ledger as ledger, hobby_series_art

    link = Link(*(row[f"series_{key}"] for key in _FIELDS))
    # A legacy style edit can swap the two titles on this exact edition.
    # The renderer still validates the whole print before adding a plate.
    if (link.version != 1 or link.subject not in hobby_series_art.SUBJECTS
            or not ledger._revision(link.story_id) or not ledger._revision(link.cover_id)
            or row["title"] not in (ledger.cover_title_pair(link.cover_title) or ())
            or link.motif not in (None, "bars", "waves")):
        return None
    try:
        return link if _witness(link, row) == row["series_witness"] else None
    except (TypeError, ValueError):
        return None


def remember(store: Store, row: sqlite3.Row | None) -> None:
    """Cache the checked relation only for this transaction, never either print."""
    store.active_series = (row["id"], _checked(row)) if row and row["kind"] == "cover" else None


def read(db: sqlite3.Connection, work_id: str, *, store: Store | None = None) -> Link | None:
    """A missing optional projection cannot cancel an otherwise valid credit."""
    try:
        return _read(db, work_id, store=store)
    except sqlite3.Error:
        if not db.in_transaction:
            raise
        return None


def _read(db: sqlite3.Connection, work_id: str, *, store: Store | None = None) -> Link | None:
    """Resolve either end by ID. Only a direct archive read can recover a sealed sketch."""
    if store is not None:
        if store._db is not db:
            return None
        if store.active_series and store.active_series[0] == work_id:
            return store.active_series[1]
        schemas = store._schemas
    else:
        schemas = dict(db.execute(
            "SELECT lower(name),sql FROM sqlite_master "
            "WHERE name COLLATE NOCASE IN ('hobby_series','hobby_memories','hobby_archive')"
        ))
    if schemas.get("hobby_series") != _SCHEMA:
        return None
    columns, join = _join(schemas)
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    row = cursor.execute(
        "SELECT works.title" + columns + " FROM works" + join
        + " WHERE works.id=COALESCE((SELECT cover_id FROM hobby_series WHERE story_id=?),?)",
        (work_id, work_id),
    ).fetchone()
    if row is None and store is None and "hobby_archive" in schemas:
        # Reusing the edition slot must not change the plate visible on an
        # archived first study. Resolve only the requested original ID.
        from . import hobby_archive

        if schemas["hobby_archive"] == hobby_archive._SCHEMA:
            row = cursor.execute(
                "SELECT works.title" + columns + " FROM hobby_archive works" + join + " WHERE works.id=?",
                (work_id,),
            ).fetchone()
    return _checked(row)


def _candidates(db: sqlite3.Connection, store: Store, work_id: str, edition: int) -> list[sqlite3.Row]:
    """Read the bounded optional history before any series write."""
    from . import hobby_ledger as ledger, hobby_series_choice

    exists = "hobby_series" in store._schemas
    # Cover editions advance only on completion. Keep the previous plate
    # independent, even if a shelved draft is displaced in the same slot.
    if exists and db.execute(
        "SELECT 1 FROM hobby_series WHERE cover_id=? OR rowid=("
        "SELECT max(rowid) FROM hobby_series) AND cover_edition>=?", (work_id, edition - 1),
    ).fetchone():
        return []
    claimed = "s.story_id" if exists else "NULL"
    series = " LEFT JOIN hobby_series s ON s.story_id=j.id" if exists else ""
    origin, extra = _origin(store._schemas)
    return db.execute(
        "SELECT j.id,j.kind,j.created,j.seconds,j.edition,j.title,"
        "CASE WHEN j.kind='journal' THEN j.content END AS story_body,"
        + claimed + " AS claimed" + ("," + origin if origin else "") + " FROM works j"
        + series + extra + " WHERE j.seconds=? ORDER BY j.rowid DESC LIMIT ?",
        (ledger.WORK_SECONDS, hobby_series_choice.RECENT_WORKS),
    ).fetchall()


def consider(
    db: sqlite3.Connection, work_id: str, *, owner: str, day: date, store: Store,
) -> Link | None:
    """Decide once, only between the new v1 cover insert and its selection."""
    from . import hobby_ledger as ledger, hobby_preview, hobby_series_art, hobby_series_choice

    if (not db.in_transaction or store._db is not db or not ledger._revision(work_id)
            or store._schemas.get("hobby_series", _SCHEMA) != _SCHEMA):
        return None
    cover = db.execute(
        "SELECT title,edition FROM works CROSS JOIN book WHERE id=? AND kind='cover' AND seconds=0 "
        "AND owner=? AND active IS NOT id AND works.rowid=(SELECT max(rowid) FROM works)",
        (work_id, owner),
    ).fetchone()
    if not cover or not store.entry(work_id).autonomous:
        return None
    title, edition = cover
    # Only this optional, bounded lookup tolerates a malformed older print.
    # Restore the writer's normal decoding even when the query fails.
    factory = db.text_factory
    try:
        db.text_factory = hobby_preview.original_text
        recent = _candidates(db, store, work_id, edition)
    except sqlite3.Error as exc:
        # A missing or inaccessible link can leave a plain cover. Busy,
        # storage and transaction failures still belong to the writer.
        if not db.in_transaction or getattr(exc, "sqlite_errorcode", None) not in (
            sqlite3.SQLITE_AUTH, sqlite3.SQLITE_ERROR, sqlite3.SQLITE_SCHEMA,
        ):
            raise
        store.active_series = work_id, None
        return None
    finally:
        db.text_factory = factory
    for gap, row in enumerate(recent):
        if row["kind"] != "journal" or row["claimed"] is not None or any(isinstance(v, bytes) for v in row):
            continue
        try:
            story = hobby_preview._displayed_work(db, row[:7], None, 0)
        except (TypeError, ValueError):
            continue
        if "origin_cover_id" in row.keys() and row["origin_cover_id"] is not None and story.source is None:
            continue  # A damaged shared printing is not an independent earlier story.
        subject = hobby_series_art.subject(story)
        if subject is not None:
            break
    else:
        return None
    if not hobby_series_choice.choose(
        owner=owner, day=day, state=store.read(), edition=edition, gap=gap,
        feedback=store.entry(story.id).feedback,
    ):
        return None
    link = Link(story.id, story.title, row["edition"], work_id, title, edition, subject,
                story.source.motif if story.source else None)
    if "hobby_series" not in store._schemas:
        db.execute(_SCHEMA)
        store._schemas["hobby_series"] = _SCHEMA
    db.execute("INSERT INTO hobby_series VALUES(?,?,?,?,?,?,?,?,?,?)", (*astuple(link), _witness(link, row)))
    store.active_series = work_id, link
    return link


def read_pair(db: sqlite3.Connection, work_id: str) -> tuple[Work, Work] | None:
    """The album opens only the two finished originals, in story then illustration order."""
    from . import hobby_ledger as ledger, hobby_preview, hobby_series_art

    link = _read(db, work_id)  # An explicit page request must report an unreadable link.
    if not link:
        return None
    active, selection = db.execute("SELECT active,selection FROM book").fetchone()
    pair = []
    for key in (link.story_id, link.cover_id):
        row = db.execute(f"SELECT {_WORK} FROM works WHERE id=? AND seconds=?", (key, ledger.WORK_SECONDS)).fetchone()
        if not row:
            return None
        try:
            # Use the link verified in this snapshot. Optional background
            # reads deliberately tolerate errors and cannot verify a page.
            pair.append(hobby_preview._displayed_work(db, row, active, selection, verified_series=link))
        except (TypeError, ValueError):
            return None
    story, cover = pair
    if hobby_series_art.subject(story) == link.subject and cover.series == link:
        return story, cover
    return None
