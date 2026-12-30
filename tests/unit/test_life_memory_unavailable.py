"""A failed request for the latest finished story must not claim the book is empty."""

import sqlite3
from contextlib import closing

import pytest

from main_logic import hobby_memories
from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from tests.unit.test_hobby_story_preview import DAY, _advance, _named_cover
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_life_surface import _act, pages  # noqa: F401

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("case", ["missing_cover", "mismatch", "damaged_story", "locked", "unknown_table"])
async def test_latest_story_cannot_be_verified_while_an_unrelated_cover_is_selected(pages, case):
    open_role, _, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity)
        cover = _named_cover(book)
        done = _advance(book, book.visit(DAY, choice="journal", life=True), WORK_SECONDS)
        assert done.source.work_id == cover.id
        current = book.visit(DAY, choice="cover", life=True)
        snapshot = await _act(owner, "sync")
        assert studio.work.id == current.id and "source_title" not in snapshot["work"]
        with closing(sqlite3.connect(book.path)) as other:
            if case == "locked":
                other.execute("BEGIN EXCLUSIVE")
            else:
                if case == "missing_cover":
                    other.execute("DELETE FROM works WHERE id=?", (cover.id,))
                elif case == "damaged_story":
                    other.execute("UPDATE works SET content='partial' WHERE id=?", (done.id,))
                elif case == "mismatch":
                    other.execute("UPDATE hobby_memories SET print_digest='unconfirmed'")
                else:
                    other.execute("ALTER TABLE hobby_memories ADD COLUMN future INTEGER")
                other.commit()
            before = book.path.read_bytes()
            reply = await _act(owner, "show_source", memory_request="read_failure")
            assert reply["result"] == "unavailable" and "article" not in reply
            assert reply["memory_request"] == "read_failure"
            assert book.path.read_bytes() == before and studio.work.id == current.id
            assert hobby_memories.read_pair(studio.identity, None, None) is None
        if case == "locked":
            retry = await _act(owner, "show_source", memory_request="retry")
            assert retry["result"] == "ok" and retry["article"]["text"] == done.content
    finally:
        await owner.aclose()


@pytest.mark.parametrize("case", ["new", "legacy", "unfinished"])
async def test_only_a_confirmed_absence_returns_an_empty_album(pages, case):
    open_role, _, _, day = pages
    day[0] = DAY
    owner, studio = open_role()
    try:
        book = HobbyLedger(*studio.identity, create=case != "new")
        if case == "unfinished":
            _named_cover(book)
            assert book.visit(DAY, choice="journal", life=True).source
            book.visit(DAY, choice="cover", life=True)
        elif case == "legacy":
            _advance(book, book.visit(DAY, choice="journal"), WORK_SECONDS)
        await _act(owner, "sync")
        reply = await _act(owner, "show_source", memory_request="empty")
        assert reply["result"] == "ok" and reply["article"] is None
        assert book.path.exists() is (case != "new")
    finally:
        await owner.aclose()
