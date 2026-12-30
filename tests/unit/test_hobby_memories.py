"""Shared memories must survive name changes without altering either v1 original."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date

import pytest

from main_logic import hobby_life, hobby_memories
from main_logic.hobby_ledger import HobbyLedger, VisitWithdrawn, WORK_SECONDS, _active, _digest, cover_title_pair
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 30)


def finish(book, work):
    return book.advance(work.id, seconds=WORK_SECONDS, event_id=work.id)


def edit(book, cover, day=None, **options):
    change = NamingEdit(cover.id, book.read_agenda().revision, day, **options)
    assert change.apply(book, today=DAY, authorized=lambda: True)


def named(book, *, complete=True):
    cover = book.visit(DAY, choice="cover", life=True, music="calm")
    edit(book, cover, DAY)
    edit(book, cover, choice=1 - cover_title_pair(cover.title).index(cover.title))
    chosen = finish(book, cover) if complete else book.read()
    assert chosen.title != cover.title
    return chosen


def new_story(book, **options):
    return book.visit(DAY, choice="journal", life=True, **options)


def table(book):
    with book._db() as db:
        return db.execute("SELECT 1 FROM sqlite_master WHERE name='hobby_memories'").fetchone() is not None


@pytest.mark.parametrize("case", ["automatic", "viewed", "pending", "cancelled", "restored", "unfinished", "v1"])
def test_no_evidence_never_creates_a_memory_table(tmp_path, case):
    book = HobbyLedger(tmp_path, "a")
    if case in ("restored", "unfinished", "v1"):
        art = named(book, complete=case != "unfinished")
        if case == "restored":
            edit(book, art, restore=True)
    else:
        art = book.visit(DAY, choice="cover", life=True)
        if case in ("pending", "cancelled"):
            edit(book, art, DAY)
            if case == "cancelled":
                edit(book, art)
        art = finish(book, art)
    shown = (art.id, _digest(art.content)) if case == "viewed" else None
    story = book.visit(DAY, choice="journal", life=case != "v1", shown=shown)
    assert story.source is None and not table(book)
    if case == "unfinished":
        finish(book, book.visit(DAY, choice="cover", life=True))
    assert new_story(book).id == story.id and book.read().source is None
    assert hobby_memories.read_pair((tmp_path, "a"), None, None) is None
    assert not table(book)


@pytest.mark.parametrize("reactions", [(), ("redirect", "encourage"), ("encourage", "redirect", None)])
def test_claim_uses_the_final_opinion_and_survives_restoring_the_original_title(tmp_path, reactions):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    cover = named(book)
    for reaction in reactions:
        entry = book.read_life()[1]
        assert hobby_life.react(book, cover, entry.revision, reaction, day=DAY, authorized=lambda: True)
    story = new_story(book)
    source = story.source
    assert source.work_id == cover.id and source.title == cover.title and source.motif == "waves"
    assert source.feedback == (reactions[-1] if reactions else None)
    assert source.title in story.content and source.original_title != source.title
    assert hobby_memories.read_pair(identity, None, None) is None
    assert hobby_memories.read_pair(identity, story.id, source) == (story, replace(cover, selection=0))
    done = finish(book, story)
    edit(book, cover, restore=True)
    reopened = HobbyLedger(*identity, create=False)
    assert reopened.read(cover.id).title == source.original_title
    before = reopened.path.read_bytes()
    assert reopened.read().content == done.content
    current, original = hobby_memories.read_pair(identity, None, None)
    assert current.source == source and current.content == done.content
    assert original.id == cover.id and original.content == cover.content and original.title == source.title
    with closing(sqlite3.connect(reopened.path.as_uri() + "?mode=ro", uri=True)) as db:
        assert hobby_memories.read(db, story.id) == source  # The old preview uses tuple rows.
        raw, = db.execute("SELECT content FROM works WHERE id=?", (story.id,)).fetchone()
        assert raw != done.content
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert reopened.path.read_bytes() == before


def test_use_each_cover_once_latest_first_and_never_follow_a_stale_page(tmp_path):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    a, b = named(book), named(book)
    first = finish(book, new_story(book))
    assert first.source.work_id == b.id
    next_story = new_story(book)
    assert next_story.source.work_id == a.id
    assert hobby_memories.read_pair(identity, first.id, first.source) is None
    assert hobby_memories.read_pair(identity, next_story.id, first.source) is None
    assert hobby_memories.read_pair(identity, None, None)[1].id == b.id
    assert hobby_memories.read_pair(identity, next_story.id, None) is None
    assert hobby_memories.read_pair((tmp_path, "b"), next_story.id, next_story.source) is None
    assert not HobbyLedger(tmp_path, "b", create=False).path.exists()
    finish(book, next_story)
    assert new_story(book).source is None
    pair = hobby_memories.read_pair(identity, None, None)
    assert pair[0].id == next_story.id and pair[1].id == a.id


def test_an_unverifiable_newer_print_is_not_a_qualifying_source(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    earlier, newer = named(book), named(book)
    with book._db(write=True) as db:
        db.execute("UPDATE works SET content='incomplete' WHERE id=?", (newer.id,))
    story = new_story(book)
    assert story.source is not None and story.source.work_id == earlier.id
    assert new_story(book).source == story.source


def test_cached_source_is_never_evidence_in_another_book(tmp_path):
    a, b = HobbyLedger(tmp_path, "a"), HobbyLedger(tmp_path, "b")
    named(a)
    story = new_story(a)
    with a._db() as db, b._db() as other:
        store = hobby_life.Store(db)
        _active(db, store=store)
        assert store.active_story == (story.id, story.source)
        assert hobby_memories.read(other, story.id, store=store) is None


@pytest.mark.parametrize("case", ["legacy", "first", "unrelated"])
def test_ordinary_credit_and_snapshot_need_no_separate_memory_query(tmp_path, monkeypatch, case):
    book = HobbyLedger(tmp_path, "a")
    if case != "legacy":
        named(book)
    story = new_story(book)
    if case == "unrelated":
        finish(book, story)
        story = new_story(book)
    assert (story.source is not None) == (case == "first")
    queries = []
    connect = book._db

    @contextmanager
    def traced(**kwargs):
        with connect(**kwargs) as db:
            db.set_trace_callback(queries.append)
            yield db

    monkeypatch.setattr(book, "_db", traced)
    saved, earned = book.advance_interval(
        story.id, seconds=90, event_id="ordinary", credit_day=DAY, life=True,
    )
    snapshot = book.snapshot(include_life=True, include_draft=True)[0]
    assert earned == 90 and saved.content == snapshot.content == story.content
    assert saved.source == snapshot.source == story.source
    assert not any("FROM hobby_memories" in query for query in queries)
    joins = [query for query in queries if "JOIN hobby_memories" in query]
    assert len(joins) == (0 if case == "legacy" else 2)


def test_withdrawal_rolls_back_the_link_and_two_writers_get_one_story(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    cover = named(book)
    allowed = iter([True, False])
    with pytest.raises(VisitWithdrawn):
        new_story(book, authorized=lambda: next(allowed))
    assert book.read() == cover and not table(book)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(new_story, (book, HobbyLedger(tmp_path, "a", create=False)))
    assert a.id == b.id and a.source == b.source and a.source.work_id == cover.id
    with book._db() as db:
        assert db.execute("SELECT count(*) FROM hobby_memories").fetchone()[0] == 1


@pytest.mark.parametrize("missing", [True, False])
def test_unavailable_original_does_not_rewrite_the_story_or_get_replaced(tmp_path, missing):
    identity = tmp_path, "a"
    book = HobbyLedger(*identity)
    cover = named(book)
    story = finish(book, new_story(book))
    with book._db(write=True) as db:
        if missing:
            db.execute("DELETE FROM works WHERE id=?", (cover.id,))
        else:
            db.execute("UPDATE works SET content='damaged' WHERE id=?", (cover.id,))
    assert book.read().content == story.content
    assert hobby_memories.read_pair(identity, None, None) is None
