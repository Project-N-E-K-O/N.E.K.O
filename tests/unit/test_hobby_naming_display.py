"""A naming appointment changes the display, never a saved cover."""

from contextlib import closing
from datetime import date, timedelta
import sqlite3
from unittest.mock import Mock

import pytest

from main_logic import hobby_ledger, hobby_preview as preview
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS, _COVER_CYCLE, _cover, _digest, journal_insert
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 12)
TOMORROW = DAY + timedelta(days=1)
ROLE = "1" * 32


def _finish(book, work, *, shown=None):
    return book.advance_interval(
        work.id, seconds=WORK_SECONDS, event_id=work.id, selection=work.selection, shown=shown,
    )[0]


def _originals(book):
    with closing(sqlite3.connect(book.path)) as db:
        return db.execute("SELECT * FROM works ORDER BY rowid").fetchall()


def _reserve_fourth(book):
    for _ in range(3):
        _finish(book, book.visit(DAY, choice="cover"))
    book.prefer("palette", "mint")
    draft = book.visit(DAY, choice="cover", music="calm")
    assert draft.title == "环线夜航"
    assert NamingEdit(draft.id, 0, TOMORROW).apply(book, today=DAY, authorized=lambda: True)
    assert book.read() == draft
    return draft


@pytest.mark.parametrize("playful", [False, True])
def test_named_print_is_consistent_across_reopen_pair_album_and_feedback(tmp_path, playful):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    if playful:
        # Preserve the existing split between lettering and illustration.
        book.prefer("cover_title", "gentle")
        book.prefer("cover_style", "playful")
    original = _finish(book, _reserve_fourth(book))
    saved = _originals(book)
    old = preview.read_latest_completed(identity, "cover")
    assert old == original
    reopened = HobbyLedger(*identity, create=False)
    assert NamingEdit(old.id, 1, choice=1).apply(reopened, today=TOMORROW, authorized=lambda: True)
    title, svg = _cover(4, 4, True, "mint", "waves", expression=playful)
    assert title == "星星请换乘"
    assert (reopened.read().title, reopened.read().content) == (title, svg)
    assert reopened.shelf()[0].title == title
    assert reopened.snapshot()[0] == reopened.read(old.id)
    assert preview.read_current_view(identity)["work"]["content"] == svg
    assert preview.read_progress(identity)["work"]["title"] == title
    assert preview.read_album(identity, require_existing=True)["cover"][1] == title
    pair = preview.read_completed_pair(identity, "cover")
    assert pair[1] == reopened.read() and pair[0].title == saved[-2][5]
    assert preview.read_progress(identity, recent=("cover", "title"))["latest"] == {"title": title}
    assert preview.read_progress(identity, recent=("cover", "palette"))["latest"] == {
        "title": title, "palette": "mint",
    }
    sample = preview.read_latest_completed(identity, "cover").sample
    assert sample.digest == _digest(svg) != old.sample.digest
    assert not reopened.prefer("next_palette", "mint", cover_target=old.sample)
    assert reopened.prefer("next_palette", "mint", cover_target=sample)
    assert _originals(reopened) == saved
    assert NamingEdit(old.id, 2, restore=True).apply(reopened, today=TOMORROW, authorized=lambda: True)
    assert preview.read_latest_completed(identity, "cover") == reopened.read() == original
    assert _originals(reopened) == saved


def test_unreadable_alias_falls_back_to_the_original_without_erasing_the_choice(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, ROLE)
    original = _finish(book, _reserve_fourth(book))
    assert NamingEdit(original.id, 1, choice=1).apply(book, today=TOMORROW, authorized=lambda: True)
    named = book.read()
    assert named.title != original.title
    with monkeypatch.context() as patch:
        patch.setattr(hobby_ledger, "_alias_table", Mock(side_effect=sqlite3.OperationalError))
        fallback = book.read()
        assert (fallback.title, fallback.content) == (original.title, original.content)
    assert book.read() == named


def test_named_draft_keeps_its_own_title_through_redraw_and_later_story(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    for _ in range(3):
        _finish(book, book.visit(DAY, choice="journal"))
    draft = _reserve_fourth(book)
    assert NamingEdit(draft.id, 1, choice=1).apply(book, today=TOMORROW, authorized=lambda: True)
    assert preview.read_works(book.path)[0].title == "星星请换乘"
    book.prefer("palette", "orange")
    cover = _finish(book, book.visit(TOMORROW))
    assert (cover.title, cover.content) == _cover(4, 4, True, "orange", "waves", expression=False)
    shown = (cover.id, _digest(cover.content))
    book.prefer("favorite", "journal")
    story = book.visit(TOMORROW + timedelta(days=1), shown=shown)
    assert preview.read_album(identity, require_existing=True)["cover"][1] == cover.title
    finished = _finish(book, story, shown=shown)
    assert journal_insert(finished, 4) == cover.title
    assert book.insert_track(finished, cover.title, shown) == 3


def test_next_cover_acknowledges_only_the_print_that_supplied_its_palette(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    draft = _reserve_fourth(book)
    _finish(book, draft)
    assert NamingEdit(draft.id, 1, choice=1).apply(book, today=TOMORROW, authorized=lambda: True)
    named = preview.read_latest_completed(identity, "cover")
    assert book.prefer("next_palette", "mint", cover_target=named.sample)
    shown = named.id, named.sample.digest
    next_cover = _finish(book, book.visit(TOMORROW, choice="cover"), shown=shown)
    assert book.palette_echo.title == named.title == "星星请换乘"
    assert preview.verify_shown_pair(identity, next_cover, shown, named.title)
    assert preview.read_progress(identity, recent=("cover", "palette"))["previous"]["title"] == named.title


def test_album_does_not_claim_a_reprint_of_a_differently_named_cover(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    book.prefer("palette", "blue")
    for _ in range(_COVER_CYCLE + 2):
        _finish(book, book.visit(DAY, choice="cover"))
    draft = book.visit(DAY, choice="cover")
    assert NamingEdit(draft.id, 0, TOMORROW).apply(book, today=DAY, authorized=lambda: True)
    _finish(book, draft)
    assert preview.read_album(identity, require_existing=True)["cover"][3] == 3
    assert NamingEdit(draft.id, 1, choice=0).apply(book, today=TOMORROW, authorized=lambda: True)
    assert preview.read_album(identity, require_existing=True)["cover"][3] is None
