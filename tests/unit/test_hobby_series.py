"""Verify one illustration per story through the real role ledger and v1 rows."""

import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta

import pytest

from main_logic import hobby_archive, hobby_series, hobby_series_choice
from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger, _active, _journal
from main_logic.hobby_life import Store

pytestmark = pytest.mark.unit
ROLE = "a" * 32
DAY = date(2026, 12, 16)
NEXT = DAY + timedelta(days=1)


def _finish(book, work, day):
    return book.advance_interval(
        work.id, seconds=WORK_SECONDS, event_id=work.id, life=True, credit_day=day,
        previous_seconds=work.seconds, selection=work.selection,
    )[0]


def _story(book):
    story = _finish(book, book.visit(DAY, life=True, disposition="restful"), DAY)
    assert story.kind == "journal" and story.source is None
    return story


def _illustrate(book, **kwargs):
    return book.visit(NEXT, life=True, disposition="playful", **kwargs)


def test_without_naming_both_finished_works_resolve_to_the_same_pair_after_reopen(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    cover = _illustrate(book)
    assert cover.series.story_id == story.id and cover.series.cover_id == cover.id
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM hobby_series").fetchone()[0] == 1
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("SELECT content FROM works WHERE id=?", (story.id,)).fetchone()[0] == story.content
        assert db.execute("SELECT content FROM works WHERE id=?", (cover.id,)).fetchone()[0] != cover.content
        assert hobby_series.read_pair(db, story.id) is None
    finished = _finish(HobbyLedger(tmp_path, ROLE, create=False), cover, NEXT)
    with book._db() as db:
        for key in (story.id, cover.id):
            original, picture = hobby_series.read_pair(db, key)
            assert original.id == story.id and original.content == story.content
            assert picture.id == cover.id and picture.content == finished.content


def test_unreadable_earlier_story_does_not_block_a_new_cover(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    latest = _finish(book, book.visit(DAY, choice="journal", life=True), DAY)
    with book._db(write=True) as db:
        db.execute("UPDATE works SET content=CAST(? AS TEXT) WHERE id=?", (b"\xe4\xbd", story.id))
    cover = _illustrate(book)
    assert cover.kind == "cover" and (not cover.series or cover.series.story_id == latest.id)
    with book._db() as db:
        assert db.execute("SELECT CAST(content AS BLOB) FROM works WHERE id=?", (story.id,)).fetchone()[0] == b"\xe4\xbd"


def test_unknown_layout_never_blocks_a_draft_or_rewrites_the_book(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    _story(book)
    with book._db(write=True) as db:
        db.execute("CREATE TABLE hobby_series (future INTEGER)")
        db.execute("INSERT INTO hobby_series VALUES (7)")
    cover = _illustrate(book)
    assert cover.kind == "cover" and cover.series is None
    with book._db() as db:
        assert not hobby_series.present(db)
        assert db.execute("SELECT future FROM hobby_series").fetchone()[0] == 7


def test_changing_the_cover_style_retains_the_series_only_for_a_verified_print(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    first = _illustrate(book)
    assert book.prefer("cover_style", "gentle")
    revised = book.snapshot(include_life=True)[0]
    assert revised.title != first.title and revised.id == first.id
    assert revised.series == first.series and revised.series.story_id == story.id
    done = _finish(book, revised, NEXT)
    with book._db(write=True) as db:
        assert hobby_series.read_pair(db, story.id)[1] == done
        # A title in the same pair cannot authorize an inconsistent SVG.
        db.execute("UPDATE works SET title=? WHERE id=?", (first.title, done.id))
        assert hobby_series.read_pair(db, story.id) is None
    assert book.read().series is None


def test_unavailable_optional_link_keeps_a_legacy_credit_but_cannot_certify_an_album(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, ROLE)
    _story(book)
    cover = _illustrate(book)
    connect = book._db

    @contextmanager
    def unavailable(**kwargs):
        with connect(**kwargs) as db:
            def access(action, table, *_):
                if action == sqlite3.SQLITE_READ and table == "hobby_series":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(access)
            yield db

    with monkeypatch.context() as patch:
        patch.setattr(book, "_db", unavailable)
        saved = book.advance(cover.id, seconds=90, event_id="first")
        assert saved.seconds == 90 and saved.series is None
        with book._db() as db, pytest.raises(sqlite3.Error):
            hobby_series.read_pair(db, cover.id)
    replay = book.advance(cover.id, seconds=90, event_id="first")
    assert replay.seconds == 90 and replay.series == cover.series


@pytest.mark.parametrize("change", ["same_title", "body", "edition", "plate"])
def test_an_invalid_source_never_follows_a_same_title_replacement(tmp_path, change):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    cover = _finish(book, _illustrate(book), NEXT)
    with book._db(write=True) as db:
        if change == "same_title":
            db.execute("UPDATE works SET id=? WHERE id=?", ("b" * 32, story.id))
        elif change == "body":
            db.execute("UPDATE works SET content=content||' ' WHERE id=?", (story.id,))
        elif change == "edition":
            db.execute("UPDATE works SET edition=edition+1 WHERE id=?", (story.id,))
        else:
            db.execute("UPDATE hobby_series SET subject='rain'")
        assert hobby_series.read_pair(db, story.id) is None
        assert hobby_series.read_pair(db, cover.id) is None
    draft = book.snapshot(include_life=True)[0]
    assert draft.series is None and draft.id == cover.id and draft.content != cover.content
    assert book.read().content == draft.content


def test_declining_one_candidate_does_not_draw_again_or_reconsider_on_resume(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, ROLE)
    _story(book)
    _finish(book, book.visit(DAY, choice="journal", life=True), DAY)
    attempts = []

    def decline(**kwargs):
        attempts.append(kwargs["gap"])
        return False

    monkeypatch.setattr(hobby_series_choice, "choose", decline)
    cover = _illustrate(book)
    assert cover.series is None
    assert _illustrate(book) == cover
    assert attempts == [0]
    with book._db() as db:
        assert not hobby_series.present(db)


def test_later_same_title_edition_does_not_take_the_previous_illustration(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    cover = _finish(book, _illustrate(book), NEXT)
    # Older catalogues repeated the first title on issue four.
    title, text = _journal(4, 4, False, legacy=True)
    assert title == story.title and text != story.content
    later = "e" * 32
    with book._db(write=True) as db:
        db.execute("INSERT INTO works VALUES(?, 'journal', ?, ?, 4, ?, ?)",
                   (later, NEXT.isoformat(), WORK_SECONDS, title, text))
        original, art = hobby_series.read_pair(db, cover.id)
        assert original.id == story.id and original.content == story.content
        assert art.series == cover.series and not hobby_series.read_pair(db, later)
        db.execute("DELETE FROM works WHERE id=?", (story.id,))
        assert not hobby_series.read_pair(db, cover.id)


def test_a_live_shelved_series_resumes_without_claiming_another_story(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    _story(book)
    first = _illustrate(book)
    sketch = book.advance(first.id, seconds=90, selection=first.selection, event_id="sketch")
    book.visit(NEXT, life=True, choice="journal")
    with book._db(write=True) as db:
        assert Store(db).rest(sketch.id)
    resumed = HobbyLedger(tmp_path, ROLE, create=False).visit(NEXT, life=True, choice="cover")
    assert resumed.series == first.series and resumed.id == sketch.id
    assert resumed.content == sketch.content and resumed.seconds == 90
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM hobby_series").fetchone()[0] == 1


def test_archived_sketch_keeps_its_print_but_its_replacement_cannot_inherit_the_link(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    story = _story(book)
    cover = _illustrate(book)
    sketch = book.advance(cover.id, seconds=90, selection=cover.selection, event_id="sketch")
    assert sketch.series and sketch.content == cover.content
    _finish(book, book.visit(NEXT, life=True, choice="journal"), NEXT)
    with book._db(write=True) as db:
        store = Store(db)
        assert store.rest(sketch.id)
        assert hobby_archive.seal(db, sketch.id, store=store)
    replacement = book.visit(NEXT, life=True, choice="cover")
    assert replacement.id != sketch.id and replacement.series is None
    old = hobby_archive.read((tmp_path, ROLE), sketch.id)
    assert old.content == sketch.content and old.series == sketch.series
    with book._db() as db:
        edition = db.execute("SELECT edition FROM works WHERE id=?", (replacement.id,)).fetchone()[0]
        assert edition == cover.series.cover_edition
        assert hobby_series.read(db, story.id) is None
        assert hobby_series.read_pair(db, sketch.id) is None
        assert db.execute("SELECT count(*) FROM hobby_series").fetchone()[0] == 1


def test_active_selection_reuses_only_its_own_transaction(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    _story(book)
    cover = _illustrate(book)
    other = HobbyLedger(tmp_path, "b" * 32)
    with book._db() as db, other._db() as second:
        store = Store(db)
        _active(db, store=store)
        queries = []
        db.set_trace_callback(queries.append)
        assert hobby_series.read(db, cover.id, store=store) == cover.series
        assert not queries
        assert hobby_series.read(second, cover.id, store=store) is None
        hobby_series.remember(store, _active(db))  # The optional join fell back to the base work.
        queries.clear()
        assert hobby_series.read(db, cover.id, store=store) is None
        assert not queries


def test_frozen_story_source_does_not_follow_a_live_name_or_a_different_print(tmp_path, monkeypatch):
    from tests.unit.test_hobby_memories import DAY as named_day
    from tests.unit.test_hobby_memories import edit, finish, named, new_story

    book = HobbyLedger(tmp_path, ROLE)
    sleeve = named(book)
    story = finish(book, new_story(book))
    assert story.source.work_id == sleeve.id
    monkeypatch.setattr(hobby_series_choice, "choose", lambda **_: True)
    tomorrow = named_day + timedelta(days=1)
    picture = _finish(book, book.visit(tomorrow, life=True, disposition="playful"), tomorrow)
    assert picture.series.story_id == story.id and picture.series.motif == story.source.motif
    edit(book, sleeve, restore=True)
    with book._db(write=True) as db:
        page, shown = hobby_series.read_pair(db, picture.id)
        assert page.content == story.content and shown.content == picture.content
        db.execute("UPDATE hobby_memories SET feedback='redirect' WHERE story_id=?", (story.id,))
        assert not hobby_series.read_pair(db, picture.id)
    assert book.snapshot(include_life=True)[0].series is None
