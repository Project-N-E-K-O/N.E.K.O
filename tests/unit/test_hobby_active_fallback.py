"""A failed read of an optional story link must not lose a settled interval."""

import sqlite3
from contextlib import contextmanager

import pytest

from main_logic.hobby_ledger import HobbyLedger
from tests.unit.test_hobby_memories import DAY, named, new_story

pytestmark = pytest.mark.unit


def test_unreadable_story_link_preserves_credit_and_the_same_original(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, "a")
    named(book)
    story = new_story(book)
    assert story.source
    connect = book._db

    @contextmanager
    def without_link(**kwargs):
        with connect(**kwargs) as db:
            def authorize(action, table, *_):
                if action == sqlite3.SQLITE_READ and table == "hobby_memories":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
            yield db

    interval = dict(seconds=90, event_id="credit", selection=story.selection, credit_day=DAY, life=True)
    with monkeypatch.context() as patch:
        patch.setattr(book, "_db", without_link)
        saved, earned = book.advance_interval(story.id, **interval)
        current = book.snapshot(include_life=True, include_draft=True)[0]
        assert saved.id == current.id == story.id
        assert earned == saved.seconds == current.seconds == 90
        assert saved.source is current.source is None
        assert saved.content == current.content != story.content

    restored, replayed = book.advance_interval(story.id, **interval)
    assert replayed == 0 and restored.seconds == 90
    assert restored.source == story.source and restored.content == story.content
