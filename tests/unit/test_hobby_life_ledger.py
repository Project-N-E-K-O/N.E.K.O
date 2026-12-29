"""Real role ledgers drive choices, work settlement and recovery without a chat."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta

import pytest

from main_logic import hobby_archive, hobby_life, hobby_motivation, hobby_preview
from main_logic.hobby_ledger import HobbyLedger, VisitWithdrawn, WORK_SECONDS

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)
TOMORROW = DAY + timedelta(days=1)
ROLE = "a" * 32


def _credit(book, work, seconds, event, *, day=DAY):
    return book.advance_interval(
        work.id, seconds=seconds, previous_seconds=work.seconds, selection=work.selection,
        credit_day=day, event_id=event, life=True,
    )


def test_one_role_two_desks_credit_only_real_time_and_finish_once(tmp_path):
    a = HobbyLedger(tmp_path, "a")
    b = HobbyLedger(tmp_path, "a", create=False)
    other = HobbyLedger(tmp_path, "b", create=False)
    cover = a.visit(DAY, life=True, interest="cover")
    assert cover.kind == "cover"
    assert b.visit(DAY, life=True, interest="journal") == cover
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(_credit, book, cover, 90.5, key) for book, key in ((a, "a"), (b, "b"))]
        assert sorted(future.result()[1] for future in pending) == [0, 90.5]
    continued = b.visit(TOMORROW, life=True)
    assert continued.id == cover.id and continued.seconds == 90.5
    assert b.read_life()[0].cover_seconds == 90.5
    done, earned = _credit(b, continued, WORK_SECONDS, "end", day=TOMORROW)
    assert done.complete and earned == WORK_SECONDS - 90.5
    assert _credit(a, continued, WORK_SECONDS, "end", day=TOMORROW)[1] == 0
    assert a.visit(TOMORROW, life=True) == done
    snapshot = a.snapshot(include_life=True)
    assert snapshot[:4] == a.snapshot()
    assert snapshot[4] == b.read_life()
    state, entry, rested = snapshot[4]
    assert entry.autonomous and not rested
    assert state.cover_completed == 1 and state.cover_seconds == WORK_SECONDS
    assert other.read_life() == (hobby_motivation.Motivation(), None, ())
    assert not other.path.exists()


def _shelved(tmp_path, kind="cover"):
    book = HobbyLedger(tmp_path, ROLE)
    other = "journal" if kind == "cover" else "cover"
    first = book.visit(DAY, choice=kind, life=True)
    first, _ = _credit(book, first, WORK_SECONDS, "finished")
    assert hobby_life.react(book, first.id, first.selection, book.read_life()[1].revision,
                            "redirect", day=DAY, authorized=lambda: True)
    draft = book.visit(TOMORROW, life=True, interest=kind,
                       disposition="playful" if kind == "cover" else "restful")
    assert draft.kind == kind and draft.id != first.id and book.read_life()[1].autonomous
    draft, _ = _credit(book, draft, 300, "early", day=TOMORROW)
    assert hobby_life.react(book, draft.id, draft.selection, book.read_life()[1].revision,
                            "redirect", day=TOMORROW, authorized=lambda: True)
    later = TOMORROW + timedelta(days=1)
    replacement = book.visit(later, life=True, interest=other)
    state, _, rested = book.read_life()
    assert replacement.kind == other and state.decision == "shelve" and rested == (kind,)
    snapshot = book.snapshot(include_draft=True, include_life=True)
    assert snapshot[3] == (draft.id if kind == "cover" else replacement.id)
    assert snapshot[4] == book.read_life()
    assert _credit(book, draft, 60, "late", day=later)[1] == 0
    _credit(book, replacement, WORK_SECONDS, "replacement", day=later)
    return book, draft, later


@pytest.mark.parametrize("delay", [1, 8])
def test_explicit_recovery_keeps_the_original_until_a_new_work_claims_the_slot(tmp_path, delay):
    _, draft, later = _shelved(tmp_path)
    reopened = HobbyLedger(tmp_path, ROLE, create=False)
    later += timedelta(days=delay)
    if delay == 1:
        assert reopened.visit(later, life=True, interest="cover").kind != "cover"
    assert reopened.read_life()[2] == ("cover",)
    resumed = reopened.visit(later, life=True, choice="cover")
    assert (resumed.id, resumed.seconds, resumed.content) == (draft.id, draft.seconds, draft.content)
    assert reopened.read_life()[1].protected and not reopened.read_life()[2]
    assert hobby_archive.page((tmp_path, ROLE)) == ((), False)


@pytest.mark.parametrize("kind", ["journal", "cover"])
def test_another_start_keeps_a_verified_original_without_extra_time_or_an_edition(tmp_path, kind):
    book, draft, day = _shelved(tmp_path, kind)
    identity = tmp_path, ROLE
    before = book.read_life()[0]
    again = day + timedelta(days=7)
    style = "playful" if kind == "cover" else "restful"
    new = book.visit(again, life=True, interest=kind, disposition=style)
    assert new.kind == kind and new.id != draft.id and new.seconds == 0
    assert new.title != draft.title and new.content != draft.content
    state, entry, parked = book.read_life()
    assert not parked and entry.autonomous and entry.feedback is None
    assert state.reason == "fresh_start"
    assert (state.cover_seconds, state.journal_seconds, state.cover_completed, state.journal_completed) == (
        before.cover_seconds, before.journal_seconds, before.cover_completed, before.journal_completed,
    )
    assert book.visit(again, life=True) == new
    assert _credit(book, draft, 42, "obsolete", day=again)[1] == 0
    assert hobby_archive.page(identity)[0][0].id == draft.id
    assert hobby_archive.read(identity, draft.id) == replace(draft, selection=0)
    assert hobby_archive.read((tmp_path, "b" * 32), draft.id) is None
    finished, _ = _credit(book, new, WORK_SECONDS, "done", day=again)
    assert finished.title == new.title and finished.complete
    assert hobby_preview.read_completed_pair(identity, kind)[-1].id == new.id
    assert hobby_archive.read(identity, draft.id) == replace(draft, selection=0)


@pytest.mark.parametrize("failure", ["render", "withdrawn"])
def test_rollback_preserves_the_draft_until_the_replacement_is_committed(tmp_path, monkeypatch, failure):
    book, draft, day = _shelved(tmp_path)
    before = book.read_life(), book.shelf(), book.read()
    permission = iter([True, failure != "withdrawn"])

    def unavailable(*args, **kwargs):
        raise OSError("synthetic render failure")

    if failure == "render":
        monkeypatch.setattr("main_logic.hobby_ledger._render", unavailable)
    with pytest.raises(OSError if failure == "render" else VisitWithdrawn):
        book.visit(day + timedelta(days=7), life=True, interest="cover", disposition="playful",
                   authorized=lambda: next(permission))
    assert (book.read_life(), book.shelf(), book.read()) == before
    assert hobby_archive.page((tmp_path, ROLE)) == ((), False)
    assert book.read(draft.id).content == draft.content


@pytest.mark.parametrize(("field", "value"), [
    ("cover_style", "gentle"), ("favorite", "cover"), ("next_palette", "mint"),
])
def test_a_future_preference_cannot_repaint_or_reclaim_a_shelved_original(tmp_path, field, value):
    book, draft, day = _shelved(tmp_path)
    assert book.prefer(field, value)
    assert book.read(draft.id).content == draft.content and book.read_life()[2] == ("cover",)
    next_day = day + timedelta(days=1)
    other = book.visit(next_day, life=True, interest="cover")
    assert other.kind == "journal"
    _credit(book, other, WORK_SECONDS, "other", day=next_day)
    later = day + timedelta(days=7)
    fresh = book.visit(later, life=True, interest="cover", disposition="playful")
    assert fresh.kind == "cover" and fresh.id != draft.id and fresh.seconds == 0
    assert hobby_archive.read((tmp_path, ROLE), draft.id).content == draft.content
    if field == "next_palette":
        painted, _ = _credit(book, fresh, 900, "paint", day=later)
        assert "#163943" in painted.content


def test_a_free_draft_can_change_direction_without_a_supplied_interest_or_mood(tmp_path):
    # Two identical starts. Only one player suggests trying a different hobby.
    book = HobbyLedger(tmp_path / "feedback", "a")
    control = HobbyLedger(tmp_path / "control", "a")
    draft, _ = _credit(book, book.visit(DAY, life=True), 900, "one")
    same, _ = _credit(control, control.visit(DAY, life=True), 900, "one")
    assert same.kind == draft.kind
    assert hobby_life.react(book, draft.id, draft.selection, book.read_life()[1].revision,
                            "redirect", day=DAY, authorized=lambda: True)
    for offset in range(1, 15):
        day = DAY + timedelta(days=offset)
        assert control.visit(day, life=True).id == same.id
        selected = book.visit(day, life=True)
        if selected.kind != draft.kind:
            break
    assert selected.kind != draft.kind and book.read_life()[0].decision == "switch"
    assert book.read(draft.id).seconds == 900
    assert book.visit(day, life=True) == selected


@pytest.mark.parametrize(("resumed_seconds", "picked", "shelved"), [
    (0, False, False), (89, False, False), (90, False, True), (90, True, False),
])
def test_unrated_draft_requires_real_work_on_the_same_returned_piece(tmp_path, resumed_seconds, picked, shelved):
    # Keep the same role, materials and dates, rebuilding the ledger on each
    # workday. No rating, no clock while away and no synthetic motivation.
    def start(offset, *, story=False, take_over=False):
        day = DAY + timedelta(days=offset)
        book = HobbyLedger(tmp_path, ROLE)
        work = book.visit(day, life=True, interest="journal" if story else "cover",
                          disposition="restful" if story else "playful",
                          choice="journal" if take_over else None)
        return book, day, work

    for i in range(3):
        book, day, cover = start(i)
        assert cover.kind == "cover"
        _credit(book, cover, WORK_SECONDS, f"cover-{i}", day=day)

    book, day, story = start(3, story=True)
    assert story.kind == "journal" and book.read_life()[1].autonomous
    _credit(book, story, 300, "opening", day=day)
    book, day, cover = start(4)
    checkpoint = book.read_life()[0]
    assert cover.kind == "cover" and checkpoint.decision == "switch"
    assert (checkpoint.left_id, checkpoint.left_seconds, checkpoint.other_completed) == (story.id, 300, 3)
    _credit(book, cover, WORK_SECONDS, "fourth", day=day)
    book, day, returned = start(5, story=True, take_over=picked)
    assert returned.id == story.id and returned.seconds == 300
    if resumed_seconds:
        _credit(book, returned, resumed_seconds, "return", day=day)

    book, _, current = start(11)
    state, _, parked = book.read_life()
    assert (state.decision == "shelve") is shelved
    assert parked == (("journal",) if shelved else ())
    assert state.cover_feedback == state.journal_feedback == 0
    assert state.journal_seconds == book.read(story.id).seconds == 300 + resumed_seconds
    if shelved or picked:
        assert state.left_id is None
    if picked:
        assert current.id == story.id


def test_sleeping_rejects_stale_intervals_even_after_reopening_the_same_draft(tmp_path):
    book = HobbyLedger(tmp_path, "a")
    draft = book.visit(DAY, life=True, interest="journal")
    with book._db(write=True) as db:
        store = hobby_life.Store(db)
        store.update(replace(store.read(), energy=1))
    assert book.visit(TOMORROW, life=True) is None
    state = book.read_life()
    assert state[1].autonomous and not state[1].protected
    sleeping = book.read()
    assert sleeping.selection == draft.selection + 1
    assert book.visit(TOMORROW, life=True) is None and book.read_life() == state
    assert book.read().selection == sleeping.selection
    assert _credit(book, sleeping, 42, "dormant", day=TOMORROW)[1] == 0
    assert _credit(book, draft, 42, "asleep", day=TOMORROW)[1] == 0
    resumed = book.visit(TOMORROW, choice="journal", life=True)
    assert resumed.id == draft.id and resumed.seconds == 0
    assert _credit(book, draft, 42, "late", day=TOMORROW)[1] == 0
    assert _credit(book, resumed, 12, "new", day=TOMORROW)[1] == 12
    assert book.read_life()[0].journal_seconds == 12


def test_rollback_does_not_split_the_receipt_from_the_work_or_character_state(tmp_path, monkeypatch):
    book = HobbyLedger(tmp_path, "a")
    draft = book.visit(DAY, life=True)
    before = book.read_life()
    with pytest.raises(VisitWithdrawn):
        book.visit(TOMORROW, choice="cover", authorized=lambda: False, life=True)
    assert book.read_life() == before

    def fail(*args):
        raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        patch.setattr(hobby_life.Store, "update", fail)
        with pytest.raises(OSError):
            _credit(book, draft, 100, "once")
    assert book.read_life() == before and book.read() == draft
    assert _credit(book, draft, 100, "once")[1] == 100
    with monkeypatch.context() as patch:
        patch.setattr(hobby_life.Store, "read", fail)
        work, *_, view = book.snapshot(include_life=True)
        assert work.seconds == 100 and view is None
