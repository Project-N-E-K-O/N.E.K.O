"""Read exactly one finished work from a role's book without changing its active draft."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import hobby_memories, hobby_preview, hobby_series
from .hobby_ledger import WORK_SECONDS, HobbyLedger, Work


@dataclass(frozen=True, slots=True)
class Page:
    work: Work
    position: int
    total: int
    cover: Work | None = None
    related_id: str | None = None
    related_title: str | None = None


@dataclass(frozen=True, slots=True)
class UnreadablePage:
    """A position in the book, without an original or a verified link."""

    work_id: str
    position: int
    total: int


def _album_text(raw: bytes) -> str | bytes:
    """Keep undecodable fields invalid for the existing per-original checks."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def _locate(db, direction, work_id, series):
    # Book insertion order is durable across reopens. Older works have no
    # completion timestamps. Locate the anchor again in this snapshot.
    if direction in ("first", "last"):
        where = "position=1" if direction == "first" else "position=total"
        args = ()
    else:
        where = "position=(SELECT position FROM pages WHERE id=?)+?"
        args = (work_id, {"prev": -1, "next": 1, "related": 0}[direction])
    # Rank IDs inside SQLite. Only a finished illustration of a finished
    # story adds a page. A standalone cover or an attachment never does.
    joins = extra = ""
    if series:
        joins = (
            " LEFT JOIN hobby_series s ON w.kind='cover' AND s.cover_id=w.id AND s.version=1"
            " AND s.cover_edition=w.edition"
            " LEFT JOIN works j ON j.id=s.story_id AND j.kind='journal' AND j.seconds=w.seconds"
            " AND s.story_title=j.title AND s.story_edition=j.edition AND j.rowid<w.rowid"
        )
        extra = " OR j.id IS NOT NULL"
    return db.execute(
        "WITH pages AS ("
        "SELECT w.id,w.kind,row_number() OVER (ORDER BY w.rowid) AS position,count(*) OVER () AS total "
        f"FROM works w{joins} WHERE w.seconds=? AND (w.kind='journal'{extra})) "
        f"SELECT id,kind,position,total FROM pages WHERE {where}",
        (WORK_SECONDS, *args),
    ).fetchone()


def read_page(
    identity: tuple[Path, str], *, direction: str, work_id: str | None = None,
) -> Page | UnreadablePage | None:
    """Resolve a server-held ID, never a client offset or a title."""
    if direction not in ("first", "last", "prev", "next", "related"):
        return None
    if direction in ("first", "last"):
        if work_id is not None:
            return None
    elif not hobby_preview._valid_id(work_id):
        return None
    book = HobbyLedger(*identity, create=False)
    try:
        try:
            book.path.stat()
        except FileNotFoundError:
            return None
        with book._db(timeout=0.25) as db:
            series = hobby_series.present(db)
            target = _locate(db, direction, work_id, series)
            if target is None:
                return None
            key, kind, position, total = target
            active, selection = db.execute("SELECT active,selection FROM book").fetchone()
            # Only this page's private read connection. SQLite otherwise reports
            # malformed TEXT as an OperationalError before the print can be checked.
            db.text_factory = _album_text
            pair = hobby_series.read_pair(db, key) if series else None
            related = None
            if pair:
                work, related = pair if kind == "journal" else pair[::-1]
                if work.id != key:
                    raise hobby_memories.ReadUnavailable
            elif kind == "cover":
                # This finished illustration already occupies a numbered slot.
                # Keep its neighbours reachable without substituting a base print.
                if not hobby_preview._valid_id(key):
                    raise hobby_memories.ReadUnavailable
                return UnreadablePage(key, position, total)
            elif direction == "related":
                return None
            else:
                row = db.execute(
                    "SELECT id,kind,created,seconds,edition,title,content FROM works WHERE id=?", (key,),
                ).fetchone()
                try:
                    work = hobby_preview._displayed_work(db, row, active, selection)
                except hobby_preview.InvalidPrint:
                    # The original has a verified identity and a numbered slot.
                    # Storage errors and failures reading an attachment still retry.
                    return UnreadablePage(key, position, total)
            cover = None
            if work.source is not None:
                attachment = hobby_memories.attachment(db, key, work.source, active, selection)
                if attachment is None:
                    raise hobby_memories.ReadUnavailable
                cover = attachment[1]
            elif (kind == "journal" and hobby_memories._present(db, strict=True)
                    and db.execute("SELECT 1 FROM hobby_memories WHERE story_id=?", (key,)).fetchone()):
                # A v1 base is safe for saving progress. On an explicit read it
                # cannot stand in for a linked story that failed verification.
                raise hobby_memories.ReadUnavailable
            return Page(work, position, total, cover, related and related.id, related and related.title)
    except (sqlite3.Error, TypeError, ValueError, OSError):
        raise hobby_memories.ReadUnavailable from None
