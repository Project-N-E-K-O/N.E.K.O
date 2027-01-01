"""A new story and its one shared cover are selected in one real ledger transaction."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from main_logic import hobby_ledger, hobby_memories, hobby_preview, hobby_story
from main_logic.hobby_ledger import HobbyLedger, VisitWithdrawn, WORK_SECONDS, journal_insert
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
ROLE = "a" * 32
DAY = date(2026, 12, 31)
TOMORROW = DAY + timedelta(days=1)


def _earn(book, work, seconds=WORK_SECONDS, *, day=DAY):
    result, earned = book.advance_interval(
        work.id, selection=work.selection, previous_seconds=work.seconds, seconds=seconds, credit_day=day,
        event_id=f"{work.id}-{work.stage}", life=True,
    )
    assert earned == min(seconds, WORK_SECONDS - work.seconds)
    return result


def _edit(book, change):
    assert change.apply(book, today=DAY, authorized=lambda: True)


def _cover(book, *, status="named"):
    cover = book.visit(DAY, choice="cover", music="calm", life=True)
    if status != "viewed":
        _edit(book, NamingEdit(cover.id, 0, DAY))
        if status != "reserved":
            _edit(book, NamingEdit(cover.id, 1, choice=0))
    if status != "unfinished":
        _earn(book, cover)
    if status == "restored":
        _edit(book, NamingEdit(cover.id, 2, restore=True))
    return book.read(cover.id)


@pytest.mark.parametrize("opening", ["requested", "autonomous"])
def test_the_first_story_keeps_the_frozen_name_across_stages_and_alias_withdrawal(tmp_path, opening):
    book = HobbyLedger(tmp_path, ROLE)
    cover = _cover(book)
    if opening == "requested":
        story = book.visit(DAY, choice="journal", life=True)
    else:
        story = book.visit(TOMORROW, interest="journal", disposition="restful", life=True)
    assert story.kind == "journal" and story.stage == 1 and story.seconds == 0
    source = story.source
    assert (source.work_id, source.title, source.motif, source.revision) == (cover.id, cover.title, "waves", 2)
    assert source.feedback is None and cover.title in story.content
    _edit(book, NamingEdit(cover.id, 2, restore=True))
    assert book.read(cover.id).title != cover.title
    for stage in range(1, 5):
        book = HobbyLedger(tmp_path, ROLE, create=False)
        saved = book.snapshot(include_draft=True, include_life=True)[0]
        assert saved == story and saved.source == source and saved.stage == stage
        assert book.read(story.id) == saved and source.title in saved.content
        with book._db() as db:
            raw = db.execute("SELECT content FROM works WHERE id=?", (saved.id,)).fetchone()[0]
            assert raw != saved.content
            assert hobby_ledger.matches_template("journal", saved.title, raw, stage, 1)
        if stage < 4:
            story = _earn(book, saved, 900, day=TOMORROW)
    assert story.complete and book.skills()["journal"].completed == 1


@pytest.mark.parametrize("status", ["viewed", "reserved", "restored", "unfinished"])
def test_a_display_or_unfulfilled_decision_does_not_create_a_shared_story(tmp_path, status):
    book = HobbyLedger(tmp_path, ROLE)
    cover = _cover(book, status=status)
    shown = cover.id, hobby_ledger._digest(cover.content)
    story = book.visit(TOMORROW, choice="journal", shown=shown, life=True)
    assert story.source is None and cover.title not in story.content
    assert hobby_memories.read_pair((tmp_path, ROLE), None, None) is None


def test_clock_and_snapshot_share_an_unchanged_print_but_never_a_stale_selection(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, ROLE)
    _cover(book)
    render = Mock(wraps=hobby_story.render)
    monkeypatch.setattr(hobby_story, "render", render)
    first = book.visit(DAY, choice="journal", life=True)
    assert first.source and render.call_count == 1
    for tick in range(1, 11):
        work, earned = book.advance_interval(
            first.id, seconds=90, selection=first.selection, previous_seconds=90 * (tick - 1),
            life=True, credit_day=DAY, event_id=f"tick-{tick}",
        )
        seen = book.snapshot(include_draft=True, include_life=True)[0]
        assert earned == 90 and seen == work and seen.source == first.source
        assert render.call_count == work.stage
    assert work.stage == 2
    book.visit(DAY, choice="cover", life=True)
    restored = book.visit(DAY, choice="journal", life=True)
    assert restored.id == work.id and restored.selection != work.selection
    assert restored.content == work.content and render.call_count == 3

    # A projection must be revalidated against this transaction, even when
    # the story itself has not changed and the same reader is still open.
    with book._db(write=True) as db:
        db.execute("UPDATE hobby_memories SET version=2 WHERE story_id=?", (work.id,))
    base = book.snapshot(include_draft=True, include_life=True)[0]
    assert base.source is None and base.content != work.content


def test_resuming_an_old_draft_does_not_consume_the_next_story_or_steal_another_roles_source(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    draft = book.visit(DAY, choice="journal")
    cover = _cover(book)
    assert HobbyLedger(tmp_path, "b" * 32).visit(DAY, choice="journal", life=True).source is None
    resumed = book.visit(DAY, choice="journal", life=True)
    assert resumed.id == draft.id and resumed.content == draft.content and resumed.source is None
    _earn(book, resumed)

    def open_story(_):
        return HobbyLedger(tmp_path, ROLE, create=False).visit(DAY, choice="journal", life=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(open_story, range(2))
    assert left.id == right.id != draft.id and left.source == right.source
    assert left.source.work_id == cover.id
    _earn(book, left)
    assert book.visit(DAY, choice="journal", life=True).source is None


def test_an_unrelated_last_cover_cannot_supply_a_second_insert(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    for _ in range(3):
        _earn(book, book.visit(DAY, choice="journal"))
    named = _cover(book)
    last = _earn(book, book.visit(DAY, choice="cover", life=True))
    assert book.prefer("favorite", "journal")
    shown = last.id, hobby_ledger._digest(last.content)
    story = book.visit(TOMORROW, shown=shown, life=True)
    assert story.source.work_id == named.id and named.id != last.id
    finished = _earn(book, story, day=TOMORROW)
    assert named.title in finished.content and last.title not in finished.content
    assert book.insert_track(finished, last.title, shown) is None
    assert journal_insert(finished, 4) is None


@pytest.mark.parametrize("shared", ["earlier", "current", "neither"])
def test_equal_numbered_bases_are_reprints_only_with_the_same_story(tmp_path, shared):
    identity = tmp_path, ROLE
    book = HobbyLedger(*identity)
    assert book.prefer("journal_style", "gentle")
    current = len(hobby_ledger._JOURNALS) + 3
    for number in range(1, current + 1):
        if (shared == "earlier" and number == 3) or (shared == "current" and number == current):
            _cover(book)
        draft = book.visit(DAY, choice="journal", life=True)
        done = _earn(book, draft)
    assert done.skip_offer == (shared == "neither")
    album = hobby_preview.read_album(identity, require_existing=True)
    assert album["journal"][3] == (3 if shared == "neither" else None)


@pytest.mark.parametrize("failure", ["withdrawn", "render"])
def test_rollback_leaves_the_named_cover_available_for_the_next_real_story(tmp_path, monkeypatch, failure):
    book = HobbyLedger(tmp_path, ROLE)
    cover = _cover(book)
    approved = iter([True, failure != "withdrawn"])

    def no_render(*args, **kwargs):
        raise OSError("synthetic render failure")

    with monkeypatch.context() as patch:
        if failure == "render":
            patch.setattr(hobby_ledger, "_render", no_render)
        with pytest.raises(OSError if failure == "render" else VisitWithdrawn):
            book.visit(DAY, choice="journal", life=True, authorized=lambda: next(approved))
    assert book.read() == cover and len(book.shelf()) == 1
    story = HobbyLedger(tmp_path, ROLE, create=False).visit(DAY, choice="journal", life=True)
    assert story.source.work_id == cover.id
