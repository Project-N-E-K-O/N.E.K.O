"""Read the same local story at the desk, on the shelf and beside its original cover."""

import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from main_logic import hobby_memories, hobby_preview as preview
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS, cover_title_pair
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)
ROLE = "a" * 32


def _advance(book, work, seconds):
    updated, earned = book.advance_interval(
        work.id, selection=work.selection, previous_seconds=work.seconds, seconds=seconds,
        event_id=f"{work.id}-{work.stage}", credit_day=DAY, life=True,
    )
    assert earned == seconds
    return updated


def _saved(book, work):
    with closing(sqlite3.connect(book.path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT content FROM works WHERE id=?", (work.id,)).fetchone()[0]


def _named_cover(book):
    draft = book.visit(DAY, choice="cover", music="calm", life=True)
    other = 1 - cover_title_pair(draft.title).index(draft.title)
    assert NamingEdit(draft.id, 0, DAY).apply(book, today=DAY, authorized=lambda: True)
    assert NamingEdit(draft.id, 1, choice=other).apply(book, today=DAY, authorized=lambda: True)
    cover = _advance(book, draft, WORK_SECONDS)
    assert cover.title != draft.title
    return cover


def test_preview_matches_the_print_on_every_stage_and_both_sides_of_a_pair(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    first = book.visit(DAY, choice="journal")
    legacy = book.advance(first.id, selection=first.selection, seconds=WORK_SECONDS, event_id=first.id)
    cover = _named_cover(book)
    story = book.visit(DAY, choice="journal", life=True)
    for stage in range(1, 5):
        if stage > 1:
            story = _advance(book, story, 900)
        assert story.stage == stage and story.source.work_id == cover.id
        assert f"《{cover.title}》" in story.content
        assert story.content != _saved(book, story)
        reopened = HobbyLedger(*identity, create=False)
        (current,) = preview.read_works(book.path)
        assert current == reopened.read() == story
        assert current.source == story.source
        printed, original = hobby_memories.read_pair(identity, current.id, current.source)
        assert printed == current and printed.source == current.source
        assert (original.id, original.title, original.content) == (cover.id, cover.title, cover.content)
        shelf = preview.read_works(book.path, collection=True)
        assert shelf[0].content == story.content and shelf[0].source == story.source
        assert shelf[-1].content == legacy.content and shelf[-1].source is None
        assert preview.read_current_view(identity)["work"]["content"] == story.content
        assert preview.read_progress(identity)["work"] == {
            "kind": "journal", "title": story.title, "stage": stage, "complete": story.complete,
        }
        latest = preview.read_latest_completed(identity, "journal")
        if not story.complete:
            assert latest.content == legacy.content and latest.source is None
        else:
            assert latest.content == story.content and latest.source == story.source

    old, new = preview.read_completed_pair(identity, "journal")
    assert old.content == legacy.content and old.source is None
    assert new.content == story.content and new.source == story.source
    assert preview.read_album(identity, require_existing=True)["journal"][:2] == (2, story.title)

    # The shelf may revert the cover's title. Opening the story's source
    # must still show the actual print that inspired it, never a newer cover.
    assert NamingEdit(cover.id, 2, restore=True).apply(book, today=DAY, authorized=lambda: True)
    assert preview.read_latest_completed(identity, "cover").title != cover.title
    newer = _advance(book, book.visit(DAY, choice="cover", life=True), WORK_SECONDS)
    assert newer.id != cover.id
    latest = preview.read_latest_completed(identity, "journal")
    assert latest.content == story.content and latest.source == story.source
    assert hobby_memories.read_pair(identity, latest.id, latest.source) is None
    printed, original = hobby_memories.read_pair(identity, None, None)
    assert printed.content == latest.content and original.id == cover.id and original.content == cover.content


def test_resuming_a_v1_draft_does_not_assign_a_later_cover_retroactively(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    draft = book.visit(DAY, choice="journal")
    old = book.advance(draft.id, selection=draft.selection, seconds=900, event_id="old-draft")
    cover = _named_cover(book)
    resumed = book.visit(DAY, choice="journal", life=True)
    assert resumed.id == old.id and resumed.seconds == old.seconds
    (current,) = preview.read_works(book.path)
    assert current.content == old.content and current.source is None
    finished = _advance(book, resumed, WORK_SECONDS - resumed.seconds)
    assert preview.read_latest_completed(identity, "journal").content == _saved(book, finished)
    assert hobby_memories.read_pair(identity, None, None) is None
    new = book.visit(DAY, choice="journal", life=True)
    assert new.id != finished.id and new.source.work_id == cover.id


def test_existing_v1_album_insert_remains_the_same_original_at_every_stage(tmp_path):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    for kind in ("journal", "journal", "journal", "cover"):
        draft = book.visit(DAY, choice=kind)
        cover = book.advance(draft.id, selection=draft.selection, seconds=WORK_SECONDS, event_id=draft.id)
    book.prefer("favorite", "journal")
    story = book.visit(DAY + timedelta(days=1))
    assert story.kind == "journal" and f"《{cover.title}》" in story.content
    for stage in range(1, 5):
        if stage > 1:
            story = book.advance(story.id, selection=story.selection, seconds=900, event_id=str(stage))
        (current,) = preview.read_works(book.path)
        assert current.content == story.content == _saved(book, story)
        assert current.source is None
