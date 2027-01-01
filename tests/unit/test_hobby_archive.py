"""The book keeps one writable draft per kind, even across an older reader."""

import sqlite3
from datetime import date, timedelta

import pytest

from main_logic import hobby_archive as archive
from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from main_logic.hobby_life import Store
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 31)


def _park(book, day, kind="cover"):
    draft = book.visit(day, life=True, interest=kind, disposition="playful" if kind == "cover" else "restful",
                       music="calm" if kind == "cover" else None)
    assert draft.kind == kind
    book.advance(draft.id, seconds=275.25, selection=draft.selection, event_id=draft.id)
    other = book.visit(day, choice="journal" if kind == "cover" else "cover", life=True)
    book.advance(other.id, seconds=WORK_SECONDS, event_id=other.id)
    with book._db(write=True) as db:
        assert Store(db).rest(draft.id)
    return book.read(draft.id)


def _archive_one(book, day, kind="cover"):
    """Make a local original for a read-only shelf or receipt test."""
    original = _park(book, day, kind)
    with book._db(write=True) as db:
        assert archive.seal(db, original.id)
    return original


@pytest.mark.parametrize("kind", ["cover", "journal"])
def test_exact_first_draft_survives_a_new_work_using_its_edition(tmp_path, kind):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    original = _park(book, DAY, kind)
    skills, current = book.skills(), book.read()
    with book._db(write=True) as db:
        store = Store(db)
        entry = store.entry(original.id)
        before = tuple(db.execute("SELECT * FROM works WHERE id=?", (original.id,)).fetchone())
        assert archive.seal(db, original.id, store=store)
        assert store.entry(original.id) == entry
        saved = db.execute("SELECT id,kind,created,seconds,edition,title,content FROM hobby_archive").fetchone()
        assert tuple(saved) == before
        if kind == "cover":
            assert db.execute("SELECT shape FROM cover_motifs WHERE work_id=?", (original.id,)).fetchone()[0] == "waves"
    assert book.read() == current and book.skills() == skills
    assert book.read(original.id) is None
    assert book.advance(original.id, seconds=10, event_id="late-credit") is None
    replacement = book.visit(DAY + timedelta(days=1), choice=kind, life=True)
    assert replacement.id != original.id and replacement.seconds == 0
    with book._db() as db:
        assert db.execute("SELECT edition FROM works WHERE id=?", (replacement.id,)).fetchone()[0] == before[4]
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE name='draft'").fetchone()[0] == 1
    fingerprint = book.path.read_bytes()
    assert archive.read(identity, original.id) == original
    assert archive.read(identity, replacement.id) is None
    assert book.path.read_bytes() == fingerprint
    assert book.read() == replacement


def test_pages_are_bounded_role_local_and_do_not_load_the_bodies(tmp_path):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    assert archive.page(identity) == ((), False)
    works = [_archive_one(book, DAY + timedelta(days=i)) for i in range(7)]
    before = book.path.read_bytes()
    headers, more = archive.page(identity)
    assert more and [item.id for item in headers] == [item.id for item in reversed(works[1:])]
    assert all(not hasattr(item, "content") and item.stage == 1 for item in headers)
    last, more = archive.page(identity, offset=6)
    assert not more and last[0].id == works[0].id
    assert archive.read(identity, last[0].id) == works[0]
    assert archive.page(identity, offset=7, limit=1) == ((), False)
    assert archive.page((tmp_path, "b")) == ((), False)
    assert archive.read((tmp_path, "b"), last[0].id) is None
    assert not HobbyLedger(tmp_path, "b", create=False).path.exists()
    for invalid in ({"limit": 7}, {"limit": 0}, {"offset": -1}, {"offset": True}):
        with pytest.raises(ValueError):
            archive.page(identity, **invalid)
    assert book.path.read_bytes() == before


def test_chapter_cover_keeps_both_the_original_and_its_bound_expression(tmp_path):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    # The fourth design separates the title from the drawn expression.
    for days_ago in (3, 2, 1):
        cover = book.visit(DAY - timedelta(days=days_ago), choice="cover")
        book.advance(cover.id, seconds=WORK_SECONDS, event_id=cover.id)
    assert book.prefer("cover_title", "gentle")
    shown = _park(book, DAY)
    with book._db(write=True) as db:
        raw = db.execute("SELECT content FROM works WHERE id=?", (shown.id,)).fetchone()[0]
        assert raw != shown.content
        archive.seal(db, shown.id)
        assert db.execute("SELECT content FROM hobby_archive WHERE id=?", (shown.id,)).fetchone()[0] == raw
    assert book.prefer("cover_title", None)
    assert book.prefer("cover_style", "gentle")
    assert archive.read(identity, shown.id) == shown


def test_an_existing_archive_id_is_never_replaced_even_by_an_identical_copy(tmp_path):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    original = _park(book, DAY)
    with book._db(write=True) as db:
        db.execute(archive._SCHEMA)
        db.execute("INSERT INTO hobby_archive SELECT NULL, works.* FROM works WHERE id=?", (original.id,))
    with pytest.raises(sqlite3.IntegrityError):
        with book._db(write=True) as db:
            archive.seal(db, original.id)
    assert book.read(original.id) == archive.read(identity, original.id) == original


def test_failure_after_sealing_rolls_back_the_entire_visit(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    original = _park(book, DAY)
    before = book.read_life()
    with pytest.raises(sqlite3.IntegrityError):
        with book._db(write=True) as db:
            archive.seal(db, original.id)
            assert db.in_transaction
            # Fail a later step in the same visit after the old slot is free.
            db.execute("INSERT INTO works SELECT * FROM works WHERE id=(SELECT active FROM book)")
    assert book.read(original.id) == original
    assert book.read_life() == before
    assert archive.page((tmp_path, "a")) == ((), False)


@pytest.mark.parametrize("field", ["id", "kind", "created", "seconds", "edition", "title", "content"])
def test_record_must_round_trip_before_the_old_slot_is_freed(tmp_path, field):
    book = HobbyLedger(tmp_path, "a")
    original = _park(book, DAY)
    with pytest.raises(ValueError):
        with book._db(write=True) as db:
            db.execute(archive._SCHEMA)
            db.execute(f"""CREATE TEMP TRIGGER change_field AFTER INSERT ON hobby_archive BEGIN
                UPDATE hobby_archive SET {field}=42 WHERE id=NEW.id;
            END""")
            archive.seal(db, original.id)
    assert book.read(original.id) == original
    assert archive.read((tmp_path, "a"), original.id) is None


@pytest.mark.parametrize("condition", ["active", "protected", "named", "later", "partial", "unknown"])
def test_seal_requires_a_verified_unclaimed_first_draft(tmp_path, condition):
    book = HobbyLedger(tmp_path, "a")
    original = _park(book, DAY)
    if condition == "named":
        assert NamingEdit(original.id, 0, DAY).apply(book, today=DAY, authorized=lambda: True)
        assert NamingEdit(original.id, 1, choice=1).apply(book, today=DAY, authorized=lambda: True)
    with pytest.raises(ValueError):
        with book._db(write=True) as db:
            if condition == "active":
                db.execute("UPDATE book SET active=?", (original.id,))
            elif condition == "protected":
                Store(db).protect(original.id)
            elif condition == "later":
                db.execute("UPDATE works SET seconds=900 WHERE id=?", (original.id,))
            elif condition == "partial":
                db.execute("UPDATE works SET content='partial' WHERE id=?", (original.id,))
            elif condition == "unknown":
                db.execute("CREATE TABLE hobby_archive (id TEXT PRIMARY KEY)")
            archive.seal(db, original.id)
    assert book.read(original.id) is not None
    assert archive.page((tmp_path, "a")) == ((), False)
