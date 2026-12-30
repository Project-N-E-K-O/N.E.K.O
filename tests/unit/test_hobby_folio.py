"""One role, one original per turn of the page, with optional verified attachments."""

import sqlite3
from contextlib import closing, contextmanager
from datetime import date, timedelta
from functools import partial

import pytest

from main_logic import hobby_archive, hobby_ledger, hobby_memories, hobby_series
from main_logic.hobby_folio import read_page
from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger
from tests.unit.test_hobby_archive import _archive_one
from tests.unit.test_life_series_ledger import _draw, _finish, _rename, _story

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 16)
ROLE = "a" * 32


def _legacy(book, kind="journal", *, day=DAY):
    draft = book.visit(day, choice=kind)
    return book.advance(draft.id, seconds=WORK_SECONDS, event_id=draft.id)


def test_an_older_book_can_be_read_in_both_directions_without_loading_the_collection(tmp_path, monkeypatch):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    old = [_legacy(book) for _ in range(25)]
    _legacy(book, "cover")
    draft = book.visit(DAY, choice="journal")
    before = book.path.read_bytes()
    queries = []
    connect = HobbyLedger._db

    @contextmanager
    def trace(self, **kwargs):
        assert not kwargs.get("write")
        with connect(self, **kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    with monkeypatch.context() as patch:
        patch.setattr(HobbyLedger, "_db", trace)
        page = read_page(identity, direction="first")
        assert page.position == 1 and page.total == len(old)
        reads = [sql for sql in queries if "content" in sql.lower()]
        assert len(reads) == 1 and old[0].id in reads[0]
    for number, work in enumerate(old, 1):
        assert (page.position, page.total, page.work.id) == (number, len(old), work.id)
        assert page.work.content == work.content and page.cover is page.related_id is None
        page = read_page(identity, direction="next", work_id=work.id)
    assert page is None
    page = read_page(identity, direction="last")
    for work in reversed(old):
        assert page.work.id == work.id
        page = read_page(identity, direction="prev", work_id=work.id)
    assert page is None and book.read() == draft and book.path.read_bytes() == before


def test_only_completed_pages_count_and_foreign_or_unavailable_anchors_never_retarget(tmp_path):
    identity = tmp_path, ROLE
    assert read_page(identity, direction="first") is None
    assert not HobbyLedger(*identity, create=False).path.exists()
    book = HobbyLedger(*identity)
    archived = _archive_one(book, DAY, "journal")
    current = book.visit(DAY, choice="journal")
    assert read_page(identity, direction="last") is None
    first = _finish(book, current)
    other = _legacy(HobbyLedger(tmp_path, "b" * 32))
    assert first.id != other.id
    assert read_page(identity, direction="first").total == 1
    for key in (None, "", other.id, archived.id, "f" * 32):
        for direction in ("prev", "next", "related"):
            assert read_page(identity, direction=direction, work_id=key) is None
    assert read_page(identity, direction="related", work_id=first.id) is None
    assert hobby_archive.read(identity, archived.id) == archived


def test_a_completed_illustration_gets_its_original_position_when_it_finishes_late(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    story = _finish(book, book.visit(DAY, life=True, disposition="restful"))
    tomorrow = DAY + timedelta(days=1)
    draft = book.visit(tomorrow, life=True, disposition="playful")
    assert draft.series.story_id == story.id
    assert book.prefer("cover_style", "gentle")
    revised = book.read()
    assert draft.title != revised.title
    later = _legacy(book, day=tomorrow)
    anchor = read_page(identity, direction="last")
    assert anchor.work.id == later.id and anchor.position == anchor.total == 2
    assert read_page(identity, direction="first").related_id is None
    drawing = _finish(book, book.visit(tomorrow, choice="cover", life=True))
    assert drawing.id == revised.id and drawing.series.story_id == story.id
    before = book.path.read_bytes()
    page = read_page(identity, direction="prev", work_id=anchor.work.id)
    assert page.work.id == drawing.id and page.work.content == drawing.content
    assert page.position == 2 and page.total == 3 and page.related_id == story.id
    assert page.cover is None and page.related_title == story.title
    prior = read_page(identity, direction="related", work_id=page.related_id)
    assert prior.work.id == story.id and prior.position == 1 and prior.related_title == drawing.title
    assert read_page(identity, direction="related", work_id=prior.related_id) == page
    assert read_page(identity, direction="next", work_id=story.id) == page
    assert read_page(identity, direction="last").work.id == anchor.work.id
    assert book.path.read_bytes() == before


def test_same_title_reprint_cannot_replace_the_bound_story(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    story = _finish(book, book.visit(DAY, life=True, disposition="restful"))
    picture = _finish(book, book.visit(DAY + timedelta(days=1), life=True, disposition="playful"))
    title, text = hobby_ledger._journal(4, 4, False, legacy=True)
    assert title == story.title and text != story.content
    with book._db(write=True) as db:
        db.execute("INSERT INTO works VALUES(?, 'journal', ?, ?, 4, ?, ?)",
                   ("e" * 32, DAY.isoformat(), WORK_SECONDS, title, text))
    reprint = read_page(identity, direction="last")
    assert reprint.work.content == text and reprint.related_id is None
    drawing = read_page(identity, direction="prev", work_id=reprint.work.id)
    assert drawing.work.id == picture.id and drawing.related_id == story.id
    assert read_page(identity, direction="related", work_id=drawing.related_id).work.content == story.content


def test_shared_attachment_matches_the_print_seen_by_an_earlier_release(tmp_path, monkeypatch):
    identity = tmp_path, "4" * 32
    book = HobbyLedger(*identity)
    first = _story(book)
    draft = _draw(book)
    _rename(book, draft)
    picture = _finish(book, draft)
    assert picture.series.story_id == first.id
    with monkeypatch.context() as patch:
        # The third release printed the identical plate, without the series layer.
        patch.setattr(hobby_ledger, "cover_print", partial(hobby_ledger.cover_print, include_series=False))
        with book._db() as db:
            row = db.execute("SELECT * FROM works WHERE id=?", (picture.id,)).fetchone()
            original = hobby_ledger._display_print(db, row)[1]
        story = _finish(book, book.visit(picture.created, choice="journal", life=True))
    assert story.source.work_id == picture.id and original != picture.content
    before = book.path.read_bytes()
    page = read_page(identity, direction="last")
    assert page.total == page.position == 3 and page.work.id == story.id
    assert page.cover.id == picture.id and page.cover.content == original
    assert hobby_memories.read_pair(identity, story.id, story.source)[1] == page.cover
    drawing = read_page(identity, direction="prev", work_id=story.id)
    assert drawing.work.content == picture.content
    assert read_page(identity, direction="first").cover.id == first.source.work_id
    assert book.path.read_bytes() == before


@pytest.mark.parametrize("damage", ["witness", "subject", "print", "encoding"])
def test_an_unreadable_illustration_keeps_its_place_between_intact_stories(tmp_path, damage):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    first = _finish(book, book.visit(DAY, life=True, disposition="restful"))
    picture = _finish(book, book.visit(DAY + timedelta(days=1), life=True, disposition="playful"))
    assert picture.series.story_id == first.id
    last = _legacy(book, day=picture.created)
    with book._db(write=True) as db:
        if damage == "print":
            db.execute("UPDATE works SET content='damaged' WHERE id=?", (picture.id,))
        elif damage == "encoding":
            db.execute("UPDATE works SET content=CAST(? AS TEXT) WHERE id=?", (b"\xe4\xbd", picture.id))
        elif damage == "subject":
            db.execute("UPDATE hobby_series SET subject='unknown'")
        else:
            db.execute("UPDATE hobby_series SET witness='damaged'")
    before = book.path.read_bytes()
    missing = read_page(identity, direction="next", work_id=first.id)
    assert (missing.work_id, missing.position, missing.total) == (picture.id, 2, 3)
    assert read_page(identity, direction="prev", work_id=last.id) == missing
    earlier = read_page(identity, direction="prev", work_id=missing.work_id)
    later = read_page(identity, direction="next", work_id=missing.work_id)
    assert earlier.position == 1 and earlier.work.content == first.content and earlier.related_id is None
    assert later.position == 3 and later.work.content == last.content
    assert book.path.read_bytes() == before


@pytest.mark.parametrize("failed_read", [1, 2])
def test_transient_illustration_read_failure_is_not_a_damaged_page(tmp_path, monkeypatch, failed_read):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    _finish(book, book.visit(DAY, life=True, disposition="restful"))
    picture = _finish(book, book.visit(DAY + timedelta(days=1), life=True, disposition="playful"))
    before = book.path.read_bytes()
    read, calls = hobby_series._read, []

    def busy(db, work_id, **kwargs):
        calls.append(work_id)
        if len(calls) == failed_read:
            raise sqlite3.OperationalError("database is locked")
        return read(db, work_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(hobby_series, "_read", busy)
        if failed_read == 1:
            with pytest.raises(hobby_memories.ReadUnavailable):
                read_page(identity, direction="last")
        else:
            # Rendering the same verified pair must never need a second lookup.
            assert read_page(identity, direction="last").work.content == picture.content
        assert calls == [picture.id]
    assert read_page(identity, direction="last").work.content == picture.content
    assert book.path.read_bytes() == before


@pytest.mark.parametrize("standalone", [True, False])
@pytest.mark.parametrize("damage", ["damaged", b"\xe4\xbd"])
def test_a_damaged_story_keeps_its_page_and_neighbours(tmp_path, standalone, damage):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    earlier = _legacy(book)
    story = _legacy(book) if standalone else _story(book)
    later = _legacy(book)
    with book._db(write=True) as db:
        db.execute("UPDATE works SET content=CAST(? AS TEXT) WHERE id=?", (damage, story.id))
    before = book.path.read_bytes()
    missing = read_page(identity, direction="next", work_id=earlier.id)
    assert (missing.work_id, missing.position, missing.total) == (story.id, 2, 3)
    assert read_page(identity, direction="prev", work_id=later.id) == missing
    assert read_page(identity, direction="prev", work_id=missing.work_id).work.content == earlier.content
    assert read_page(identity, direction="next", work_id=missing.work_id).work.content == later.content
    assert book.path.read_bytes() == before


@pytest.mark.parametrize("error", ["lock", "attachment", "damaged_attachment", "attachment_bytes", "unreadable_binding"])
def test_failed_read_is_not_an_empty_book(tmp_path, error):
    identity = tmp_path, "4" * 32
    book = HobbyLedger(*identity)
    _story(book)
    with closing(sqlite3.connect(book.path)) as db:
        if error == "lock":
            db.execute("BEGIN EXCLUSIVE")
        elif error == "attachment":
            db.execute("UPDATE hobby_memories SET print_digest='missing'")
            db.commit()
        elif error == "damaged_attachment":
            db.execute("UPDATE works SET content='damaged' WHERE kind='cover'")
            db.commit()
        elif error == "attachment_bytes":
            db.execute("UPDATE works SET content=CAST(? AS TEXT) WHERE kind='cover'", (b"\xff",))
            db.commit()
        else:
            db.execute("UPDATE hobby_memories SET version=2")
            db.commit()
        with pytest.raises(hobby_memories.ReadUnavailable):
            read_page(identity, direction="first")
