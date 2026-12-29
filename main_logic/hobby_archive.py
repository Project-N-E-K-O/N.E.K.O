"""Read-only first drafts displaced by a new work of the same kind."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from . import hobby_ledger as ledger, hobby_life

_SCHEMA = """CREATE TABLE hobby_archive (
    serial INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
    created TEXT NOT NULL, seconds REAL NOT NULL, edition INTEGER NOT NULL,
    title TEXT NOT NULL, content TEXT NOT NULL
)"""
_FIELDS = "id,kind,created,seconds,edition,title,content"
_PAGE_SIZE = 6


def _present(db: sqlite3.Connection) -> bool:
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE name='hobby_archive' COLLATE NOCASE"
    ).fetchone()
    if row is None:
        return False
    if row[0] != _SCHEMA:
        raise ValueError("unrecognized draft archive")
    return True


def _original(db, row) -> ledger.Work:
    # Keep both the raw v1 print and its original ID. The optional expression,
    # motif and feedback remain attached to this ID, never to an edition number.
    from .hobby_preview import _displayed_work

    work = _displayed_work(db, row, None, 0)
    if work.stage != 1 or work.seconds <= 0 or work.title != row[5]:
        raise ValueError("expected an unnamed first draft")
    return work


def seal(db: sqlite3.Connection, work_id: str, *, store: hobby_life.Store | None = None) -> bool:
    """Move one verified draft inside the visit that will insert its successor.

    The caller owns the transaction. Propagate every failure to roll back the
    move, the selection and the replacement together.
    """
    if not db.in_transaction or not ledger._revision(work_id):
        raise ValueError("expected a draft in an open visit")
    row = db.execute(
        f"SELECT {_FIELDS},selection FROM works CROSS JOIN book WHERE id=? AND active<>?", (work_id, work_id),
    ).fetchone()
    if store is None:
        store = hobby_life.Store(db)
        store.reconcile()  # A visit passing its own store has already done this.
    entry = store.entry(work_id)
    if (row is None or not entry.rested or not entry.autonomous or entry.protected
            or ledger.HobbyLedger._protected(db, row, entry, ledger._preferences(db))):
        raise ValueError("only an unclaimed, shelved draft can be archived")
    raw = tuple(row)[:-1]
    original = _original(db, raw)
    if not _present(db):
        db.execute(_SCHEMA)
    # A duplicate ID is a conflict. Even identical titles and edition numbers
    # are not evidence that it is safe to overwrite an earlier original.
    db.execute(f"INSERT INTO hobby_archive({_FIELDS}) VALUES(?,?,?,?,?,?,?)", raw)
    saved = db.execute(f"SELECT {_FIELDS} FROM hobby_archive WHERE id=?", (work_id,)).fetchone()
    if saved is None or tuple(saved) != raw or _original(db, saved) != original:
        raise ValueError("draft archive did not preserve the original")
    if db.execute("DELETE FROM works WHERE id=?", (work_id,)).rowcount != 1:
        raise ValueError("draft changed before archival")
    return True


def page(
    identity: tuple[Path, str], *, offset: int = 0, limit: int = _PAGE_SIZE,
) -> tuple[tuple[ledger.WorkInfo, ...], bool]:
    """Newest seals first. No draft body is fetched to populate the shelf."""
    if type(offset) is not int or not 0 <= offset < 2**63 or type(limit) is not int or not 1 <= limit <= _PAGE_SIZE:
        raise ValueError("invalid archive page")
    book = ledger.HobbyLedger(*identity, create=False)
    if not book.path.exists():
        return (), False
    with book._db(timeout=0.25) as db:
        if not _present(db):
            return (), False
        rows = db.execute(
            "SELECT id,kind,created,seconds,title FROM hobby_archive ORDER BY serial DESC LIMIT ? OFFSET ?",
            (limit + 1, offset),
        ).fetchall()
        items = []
        for row in rows[:limit]:
            item = ledger._info(row)
            if (not ledger._revision(item.id) or not ledger.known_title(item.kind, item.title)
                    or item.created.isoformat() != row["created"] or item.next_stage_seconds is None
                    or item.seconds <= 0 or item.stage != 1):
                raise ValueError("invalid archived draft")
            items.append(item)
        return tuple(items), len(rows) > limit


def read(identity: tuple[Path, str], work_id: str) -> ledger.Work | None:
    """Read exactly one verified original. Never open, select or credit it."""
    if not ledger._revision(work_id):
        raise ValueError("invalid draft identifier")
    book = ledger.HobbyLedger(*identity, create=False)
    if not book.path.exists():
        return None
    with book._db(timeout=0.25) as db:
        if not _present(db):
            return None
        row = db.execute(f"SELECT {_FIELDS} FROM hobby_archive WHERE id=?", (work_id,)).fetchone()
        return _original(db, row) if row is not None else None
