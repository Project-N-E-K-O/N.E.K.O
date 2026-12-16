"""Optional title choice, kept outside v1's closed set of preference keys."""

from __future__ import annotations

from hashlib import sha256
import sqlite3

_STYLES = ("gentle", "playful")
_KEY = "future"


def _present(db) -> bool | None:
    """Missing is normal. Never read or overwrite an unrecognized version."""
    row = db.execute("SELECT type FROM sqlite_master WHERE name='cover_titles' COLLATE NOCASE").fetchone()
    if row is None:
        return False
    if row[0] != "table" or [tuple(c)[1:] for c in db.execute("PRAGMA table_xinfo(cover_titles)")] != [
        ("slot", "TEXT", 1, None, 1, 0),
        ("fingerprint", "TEXT", 1, None, 0, 0),
        ("style", "TEXT", 1, None, 0, 0),
    ]:
        return None
    return True


def preference(db) -> dict[str, str]:
    if not _present(db):
        return {}
    row = db.execute("SELECT style FROM cover_titles WHERE slot=? AND fingerprint=''", (_KEY,)).fetchone()
    if row is None:
        return {}
    if row[0] not in _STYLES:
        raise ValueError("invalid title choice")
    return {"cover_title": row[0]}


def prefer(db, style: str | None) -> None:
    existing = _present(db)
    if existing is None:
        raise ValueError("unavailable title settings")
    if style is None:
        if existing:
            db.execute("DELETE FROM cover_titles WHERE slot=?", (_KEY,))
        return
    db.execute("""CREATE TABLE IF NOT EXISTS cover_titles (
        slot TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
        style TEXT NOT NULL CHECK (style IN ('gentle','playful'))
    ) WITHOUT ROWID""")
    db.execute("INSERT OR REPLACE INTO cover_titles VALUES (?, '', ?)", (_KEY, style))


def _fingerprint(work_id: str, base: str, style: str) -> str:
    return sha256(f"{work_id}:{style}:{base}".encode()).hexdigest()


def bind(db, work_id: str, base: str, playful: bool) -> None:
    # Remember a draft's expression even if title and expression happen to
    # agree. A later edit to the illustration must not rename this draft.
    style = _STYLES[playful]
    db.execute("INSERT OR REPLACE INTO cover_titles VALUES (?, ?, ?)",
               (work_id, _fingerprint(work_id, base, style), style))


def expression(db, work_id: str, base: str) -> bool | None:
    try:
        if _present(db):
            row = db.execute("SELECT fingerprint, style FROM cover_titles WHERE slot=?", (work_id,)).fetchone()
            if row and row[1] in _STYLES and row[0] == _fingerprint(work_id, base, row[1]):
                return row[1] == "playful"
    except sqlite3.Error:
        # The v1 original remains displayable even without the optional table.
        pass
    return None
