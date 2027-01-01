"""Read original works from one local v1 hobby ledger for display."""

import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from . import hobby_titles
from .hobby_ledger import (
    FIRST_EXPANDED_EDITION, CoverSample, Work, _FINISH, _KINDS, _digest, _match, _reprint, _skills,
    book_view, journal_print, matches_template, project_cover, valid_preference,
)

_MAX_DATABASE = 64 * 1024 * 1024
_MAX_ROW = 32 * 1024


def original_text(raw: bytes) -> str | bytes:
    """Keep undecodable fields invalid for the existing per-original checks."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def _snapshot(work: Work | None) -> dict | None:
    if work is None:
        return None
    return {
        "id": work.id, "title": work.title, "kind": work.kind, "stage": work.stage,
        "complete": work.complete, "seconds": work.seconds, "created": work.created.isoformat(),
        "extension": work.extension, "content": work.content,
    }


def _file_state(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 100 <= info.st_size <= _MAX_DATABASE:
        raise ValueError
    # Only the default rollback-journal format is supported. Never recover a
    # journal or open an existing WAL, even if the main file looks usable.
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _valid_id(value) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{32}", value) is not None


class InvalidPrint(ValueError):
    """An identified work's stored original does not match its local template."""


def _checked_work(row, active: str, selection: int) -> Work:
    key, kind, created, seconds, edition, title, content = row
    if (
        not _valid_id(key) or kind not in ("cover", "journal")
        or type(created) is not str or len(created) != 10
        or type(seconds) not in (float, int) or not 0 <= seconds <= _FINISH
        or type(edition) is not int or not 1 <= edition <= 999_999
    ):
        raise ValueError
    day = date.fromisoformat(created)
    if day.isoformat() != created:
        raise ValueError
    # Both fields belong to the print. Neither is needed to locate its page.
    if type(title) is not str or type(content) is not str:
        raise InvalidPrint
    work = Work(key, kind, title, seconds, day, content, selection if key == active else 0)
    if not matches_template(kind, title, content, work.stage, edition):
        raise InvalidPrint
    return work


def _displayed_work(db, row, active, selection, *, verified_series=None):
    work = _checked_work(row, active, selection)
    if work.kind == "journal":
        return journal_print(db, work, row[4])
    return project_cover(db, work, row[4], checked=True, verified_series=verified_series)


def _preferences(db):
    rows = db.execute("SELECT key, value FROM preferences LIMIT 7").fetchall()
    if (any(k == "cover_title" or type(v) is not str or not valid_preference(k, v) for k, v in rows)
            or len(dict(rows)) != len(rows)):
        raise ValueError
    return dict(rows) | hobby_titles.preference(db)


def _read(
    db: sqlite3.Connection, owner: str, collection: bool, completed_kind: str | None,
    *, preferences_only: bool = False, recent_field: str | None = None, previous=None, plan=None,
) -> tuple[Work, ...] | dict:
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_ROW)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("BEGIN")
    if db.execute("PRAGMA user_version").fetchone() != (1,):
        raise ValueError
    # Ordinary v1 tables only. Never follow a view.
    tables = db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE TABLE %' "
        "AND name IN ('book','works','preferences','receipts')"
    ).fetchone()
    if tables != (4,):
        raise ValueError
    book, = db.execute("SELECT owner, active, selection FROM book LIMIT 2")
    stored_owner, active, selection = book
    if stored_owner != owner or type(selection) is not int:
        raise ValueError
    if plan is not None:
        # No title, body, or other projects. Recheck the active revision
        # under the very snapshot that supplies the two permitted style keys.
        from main_logic.hobby_ledger import _budget, _goal

        kind, seconds, goal, budget = plan
        if (kind not in _KINDS or not _valid_id(active) or active != goal.work_id
                or selection != goal.selection):
            raise ValueError
        row, = db.execute("SELECT kind, seconds FROM works WHERE id=? LIMIT 2", (active,))
        if (row != (kind, seconds)
                or _goal(db, {"id": active, "seconds": seconds}, selection) != goal
                or _budget(db, goal, seconds) != budget):
            raise ValueError
        key = kind + "_style"
        rows = db.execute("SELECT key,value FROM preferences WHERE key IN (?, 'style') LIMIT 3", (key,)).fetchall()
        styles = dict(rows)
        if len(rows) != len(styles) or any(v not in ("gentle", "playful") for _, v in rows):
            raise ValueError
        return {"style": styles.get(key, styles.get("style", "unset"))}
    if preferences_only:
        return _preferences(db)
    if active is None:
        if selection != 0 or db.execute("SELECT 1 FROM works LIMIT 1").fetchone():
            raise ValueError
        return ()
    if not _valid_id(active) or selection <= 0:
        raise ValueError
    fields = "SELECT id, kind, created, seconds, edition, title, content FROM works "
    if previous:
        key, draft, version, digest = previous
        if ((active, selection) != (draft, version) or key == active
                or not db.execute("SELECT 1 FROM works WHERE id=? AND seconds<?", (active, _FINISH)).fetchone()):
            raise ValueError
        row, = db.execute(fields + "WHERE id=? AND seconds=? LIMIT 2", (key, _FINISH))
        original = _displayed_work(db, row, active, selection)
        if _digest(original.content) != digest:
            raise ValueError
        return (original,)
    if collection or completed_kind is not None:
        if not db.execute("SELECT 1 FROM works WHERE id=?", (active,)).fetchone():
            raise ValueError
    if completed_kind is not None:
        # Only one draft per kind, always newer than that kind's last
        # completion. Validate the draft too: a damaged progress value
        # must not silently substitute the previous edition.
        depth = 2 if recent_field else 1
        rows = db.execute(fields + "WHERE kind=? ORDER BY rowid DESC LIMIT ?", (completed_kind, depth + 1))
        recent = []
        edition = None
        draft = None
        for index, row in enumerate(rows):
            work = _displayed_work(db, row, active, selection)
            if work.kind != completed_kind or (index and not work.complete):
                raise ValueError
            if recent_field:
                if edition is not None and row[4] != edition - 1:
                    raise ValueError
                edition = row[4]
                if work.complete:
                    # Pair display is a local explicit read, never a model field.
                    if recent_field == "originals":
                        recent.append(work)
                        if len(recent) == depth:
                            if recent[0].id == recent[1].id:
                                raise ValueError
                            return tuple(reversed(recent))
                        continue
                    # Never create reuse authority or read a pending color for a comparison.
                    item = {"title": work.title}
                    if recent_field == "palette":
                        color = _match(work.kind, row[5], row[6], 4, edition)
                        if not color or not valid_preference("palette", color):
                            raise ValueError
                        item["palette"] = color
                    recent.append(item)
                    if len(recent) == depth:
                        facts = {"status": "ready", "completed_kind": completed_kind,
                                 "latest": recent[0], "previous": recent[1]}
                        if recent_field == "palette":
                            facts["same_palette"] = recent[0]["palette"] == recent[1]["palette"]
                        return facts
                continue
            if work.complete:
                if work.kind == "cover":
                    # Capture the displayed source and the intended draft in
                    # the same read transaction. Absence of a draft matters.
                    value = db.execute("SELECT value FROM preferences WHERE key='next_palette'").fetchone()
                    try:
                        title = hobby_titles.preference(db).get("cover_title")
                    except (ValueError, sqlite3.Error):
                        title = None  # A broken optional preference cannot hide the original.
                    sample = CoverSample.capture(
                        work.id, row[5], row[6], row[4], draft, value[0] if value else None,
                        previous_title=title, shown=work.content,
                    )
                    work = replace(work, sample=sample)
                return (work,)
            draft = work.id
        return ()
    if collection:
        rows = db.execute(fields + "ORDER BY rowid DESC LIMIT 20")
    else:
        rows = db.execute(fields + "WHERE id=? LIMIT 2", (active,))
    works = tuple(_displayed_work(db, row, active, selection) for row in rows)
    if not works or (not collection and len(works) != 1):
        raise ValueError
    return works


def _album(db, current):
    """One settled snapshot. Bind each count to its newest original, never a preference."""
    if not current:
        return {}
    work, = current
    view = {"current": {"kind": work.kind, "title": work.title, "stage": work.stage}}
    for kind, skill in _skills(db).items():
        count = skill.completed
        if not 0 <= count <= 999_999:
            raise ValueError
        # Include a possible draft; corrupt progress must not silently
        # downgrade the latest completion and disclose an older title.
        rows = db.execute(
            "SELECT id, kind, created, seconds, edition, title, content FROM works "
            "WHERE kind=? ORDER BY rowid DESC LIMIT 2", (kind,),
        )
        rows.row_factory = sqlite3.Row
        for index, row in enumerate(rows):
            if not index and work.kind == kind and work.id != row[0]:
                raise ValueError
            item = _displayed_work(db, row, work.id, work.selection)
            if row[4] != count + int(not item.complete) or (index and not item.complete):
                raise ValueError
            if item.complete:
                previous = _reprint(db, row)
                issue = None
                if previous and _valid_id(previous[0]):
                    # The send veto is conservative. Only name a verified earlier original.
                    prior = db.execute(
                        "SELECT id, kind, created, seconds, edition, title, content FROM works WHERE id=?",
                        (previous[0],),
                    ).fetchone()
                    if prior and prior[4] == previous[1]:
                        try:
                            _checked_work(prior, work.id, work.selection)
                        except ValueError:
                            pass
                        else:
                            issue = previous[1]
                view[kind] = (count, item.title, skill.level, issue)
                break
        else:
            if count:
                raise ValueError
    return view


def _skill_rows(db: sqlite3.Connection | None = None) -> dict:
    return {name: asdict(skill) for name, skill in _skills(db).items()}


def _read_file(
    path: Path, *, collection: bool = False, completed_kind: str | None = None,
    preferences_only: bool = False, require_existing: bool = False, current_view: bool = False,
    book_only: bool = False, recent_field: str | None = None, album: bool = False, previous=None,
    first_format=None, shown_cover=None, plan=None, reserved_cover=None,
) -> tuple[Work, ...] | dict:
    try:
        if (
            not isinstance(path, Path) or type(collection) is not bool
            or str(path).startswith(("//", "\\\\"))
            or not re.fullmatch(r"[0-9a-f]{64}\.sqlite3", path.name)
        ):
            raise ValueError
        path = path.absolute()
        try:
            before = _file_state(path)
        except FileNotFoundError:
            if book_only and not require_existing:
                return book_view(_skill_rows())
            if (album or preferences_only) and not require_existing:
                return {}
            if completed_kind is not None:
                return ()
            raise
        # A checkpointed WAL-mode file may have no sidecars yet. Detect it
        # before SQLite could create them, including on a read-only connection.
        with path.open("rb") as source:
            header = source.read(20)
            if header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01":
                raise ValueError
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                result = _read(
                    db, path.stem, collection, completed_kind,
                    preferences_only=preferences_only or book_only, recent_field=recent_field, previous=previous,
                    plan=plan,
                )
                if reserved_cover is not None:
                    row, = db.execute(
                        "SELECT id, kind, created, seconds, edition, title, content FROM works "
                        "WHERE id=? AND kind='cover' LIMIT 2", (reserved_cover,),
                    )
                    result = (_displayed_work(db, row, reserved_cover, 0),)
                elif first_format is not None:
                    result = {"first": _first_format(db, result, first_format)}
                elif shown_cover is not None:
                    source, digest, title = shown_cover
                    row, = db.execute(
                        "SELECT id, kind, created, seconds, edition, title, content FROM works "
                        "WHERE id=? AND kind='cover' AND seconds=? LIMIT 2", (source, _FINISH),
                    )
                    cover = _displayed_work(db, row, source, 0)
                    if cover.title != title or _digest(cover.content) != digest:
                        raise ValueError
                elif album:
                    result = _album(db, result)
                elif book_only:
                    result = book_view(_skill_rows(db), result.get("next_palette"))
                if current_view:
                    result = {
                        "status": "ready",
                        "work": _snapshot(result[0] if result else None),
                        "skills": _skill_rows(db),
                        "preferences": _preferences(db),
                    }
                if _file_state(path) != before:
                    raise ValueError
                return result
    except (OSError, sqlite3.Error, ValueError):
        # Do not pass paths, malformed text or SQLite diagnostics to the UI.
        pass
    raise ValueError("Hobby ledger unavailable")


def read_works(path: Path, *, collection: bool = False) -> tuple[Work, ...]:
    """Return the current original or up to twenty newest originals, including drafts.

    Use a closed local ledger. SQLite may still admit readers alongside other
    readers or an unmodified reserved transaction. Never disable its locks.
    """
    works = _read_file(path, collection=collection)
    assert isinstance(works, tuple)
    return works


def has_expanded_format(work: Work) -> bool:
    """Only for a verified original. This says nothing about earlier editions."""
    marker = "B  /  TRACKS" if work.kind == "cover" else "## 另一种结尾"
    return work.complete and marker in work.content


def _first_format(db, current, proof) -> bool:
    """Same snapshot as the selected template. No inferred history from a level."""
    work, = current
    if (not work.complete or work.id != proof.work_id or work.selection != proof.selection
            or _digest(work.content) != proof.digest):
        raise ValueError
    if not has_expanded_format(work):
        return False
    history = db.execute(
        "SELECT id, edition, seconds FROM works WHERE kind=? ORDER BY rowid LIMIT ?",
        (work.kind, FIRST_EXPANDED_EDITION + 1),
    ).fetchall()
    if (len(history) != FIRST_EXPANDED_EDITION or history[-1][0] != work.id
            or any(number != edition or seconds != _FINISH
                   for number, (_, edition, seconds) in enumerate(history, 1))):
        return False
    for key, _, _ in history[:-1]:
        row, = db.execute(
            "SELECT id, kind, created, seconds, edition, title, content FROM works WHERE id=? LIMIT 2", (key,),
        )
        try:
            earlier = _checked_work(row, work.id, work.selection)
        except ValueError:
            return False
        if has_expanded_format(earlier):
            return False
    return True


def verify_shown_pair(identity, work: Work, shown: tuple[str, str], title: str) -> bool:
    """One read-only snapshot, exactly the active print and the delivered cover."""
    if not work.complete or work.id == shown[0]:
        return False
    return _read_file(_path(identity), shown_cover=(*shown, title)) == (work,)


def verify_first_format(identity, proof) -> bool:
    return _read_file(_path(identity), first_format=proof)["first"]


def verify_previous(identity, previous, kind, title) -> bool:
    """Check exactly one known completion, without reading preferences or returning a body."""
    original, = _read_file(_path(identity), previous=previous)
    return (original.kind, original.title) == (kind, title)


def read_reserved_cover(identity: tuple[Path, str], work_id: str) -> Work:
    """Only the cover from the role's naming appointment, even after another draft opens."""
    if not _valid_id(work_id):
        raise ValueError("Hobby ledger unavailable")
    work, = _read_file(_path(identity), reserved_cover=work_id)
    return work


def read_completed_pair(identity: tuple[Path, str], kind: str) -> tuple[Work, ...]:
    """Two consecutive originals, oldest first, or none. Never issue a color sample."""
    if type(kind) is not str or kind not in _KINDS:
        raise ValueError("Hobby ledger unavailable")
    works = _read_file(_path(identity), completed_kind=kind, recent_field="originals")
    assert isinstance(works, tuple)
    return works


def read_latest_completed(identity: tuple[Path, str], kind: str) -> Work | None:
    """Read one completed original for the host's role, off the event loop.

    Never open a writer or create a missing book. A damaged latest original
    is unavailable, not an invitation to substitute an older work.
    """
    if type(kind) is not str or kind not in _KINDS:
        raise ValueError("Hobby ledger unavailable")
    works = _read_file(_path(identity), completed_kind=kind)
    assert isinstance(works, tuple)
    return works[0] if works else None


def read_progress(identity: tuple[Path, str], *, recent: tuple[str, str] | None = None) -> dict:
    """Read the active work or an explicitly named pair. Never expose bodies or IDs."""
    if recent:
        if recent not in (("cover", "title"), ("journal", "title"), ("cover", "palette")):
            raise ValueError("Hobby ledger unavailable")
        result = _read_file(_path(identity), completed_kind=recent[0], recent_field=recent[1])
        return result if isinstance(result, dict) else {"status": "insufficient_completed_works"}
    works = read_works(_path(identity))
    if not works:
        return {"status": "empty"}
    work, = works
    return {"status": "ready", "work": {
        "kind": work.kind, "title": work.title, "stage": work.stage, "complete": work.complete,
    }}


def read_album(identity: tuple[Path, str], *, require_existing: bool) -> dict:
    """Only for the requesting local controller, never passed to a model."""
    result = _read_file(_path(identity), album=True, require_existing=require_existing)
    assert isinstance(result, dict)
    return result


def read_book(identity: tuple[Path, str], *, require_existing: bool) -> dict:
    """Read only counts and preferences. Never load an original or create a desk."""
    result = _read_file(_path(identity), book_only=True, require_existing=require_existing)
    assert isinstance(result, dict)
    return result


def read_current_view(identity: tuple[Path, str]) -> dict:
    """One read-only transaction for the active work, preferences and settled counts."""
    view = _read_file(_path(identity), current_view=True)
    assert isinstance(view, dict)
    return view


def read_plan_style(identity, kind, seconds, goal, budget) -> str:
    result = _read_file(_path(identity), plan=(kind, seconds, goal, budget))
    return result["style"]


def read_preferences(identity: tuple[Path, str], *, require_existing: bool = False) -> dict[str, str]:
    """Read just the six supported settings, without creating a missing desk or visiting a draft."""
    saved = _read_file(_path(identity), preferences_only=True, require_existing=require_existing)
    assert isinstance(saved, dict)
    return saved


def _path(identity: tuple[Path, str]) -> Path:
    if (
        type(identity) is not tuple or len(identity) != 2
        or not isinstance(identity[0], Path) or not identity[0].is_absolute()
        or not _valid_id(identity[1])
    ):
        raise ValueError("Hobby ledger unavailable")
    root, role = identity
    return root / "hobbies" / (_digest(role) + ".sqlite3")
