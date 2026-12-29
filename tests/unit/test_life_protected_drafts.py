"""A change of interest may shelve only the role's own unclaimed work."""

from datetime import date, timedelta

import pytest

from main_logic import hobby_life
from main_logic.hobby_ledger import WORK_SECONDS, HobbyLedger, cover_title_pair
from main_logic.role_runtime.life_agenda import NamingEdit

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 31)
TOMORROW = DAY + timedelta(days=1)
ROLE = "a" * 32


def _redirect(book, day):
    work = book.read()
    _, entry, _ = book.read_life()
    assert hobby_life.react(
        book, work.id, work.selection, entry.revision, "redirect", day=day, authorized=lambda: True,
    )


def _first_edition(book):
    before = DAY - timedelta(days=8)
    first = book.visit(before, choice="cover", life=True)
    book.advance_interval(
        first.id, selection=first.selection, seconds=WORK_SECONDS,
        event_id="finish-first", credit_day=before, life=True,
    )
    _redirect(book, before)


def _prepare(book):
    """One previous redirect and five minutes on a new, freely chosen cover."""
    _first_edition(book)
    draft = book.visit(DAY, life=True, interest="cover", disposition="playful")
    assert draft.kind == "cover" and not draft.complete
    work, _ = book.advance_interval(
        draft.id, selection=draft.selection, seconds=300, event_id="first-five-minutes", credit_day=DAY, life=True,
    )
    _, entry, _ = book.read_life()
    assert entry.autonomous and not entry.protected
    return work


def _claim(book, draft, action):
    if action == "reselected":
        picked = book.visit(DAY, choice="cover", life=True)
        assert picked.id == draft.id and picked.selection == draft.selection
    elif action == "milestone":
        assert book.change_stage_goal(draft.goal, cancel=False)
        assert book.change_stage_budget(book.read().budget, minutes=15)
    elif action == "favorite":
        assert book.prefer("favorite", "cover")
    elif action == "next_palette":
        assert book.prefer("next_palette", "blue")
    else:
        assert action in ("reserved", "named")
        day = DAY if action == "named" else TOMORROW
        assert NamingEdit(draft.id, 0, day).apply(book, today=DAY, authorized=lambda: True)
        if action == "named":
            names = cover_title_pair(draft.title)
            other = 1 - names.index(draft.title)
            assert NamingEdit(draft.id, 1, choice=other).apply(book, today=DAY, authorized=lambda: True)
            assert book.read().title == names[other]


def _next_day(book):
    return book.visit(TOMORROW, life=True, interest="journal", disposition="restful")


def test_unclaimed_control_can_change_direction_and_recover_the_original(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    draft = _prepare(book)
    _redirect(book, DAY)
    reopened = HobbyLedger(tmp_path, ROLE)
    assert _next_day(reopened).kind == "journal"
    assert "cover" in reopened.read_life()[2]
    recovered = reopened.visit(TOMORROW, choice="cover", life=True)
    assert (recovered.id, recovered.seconds, recovered.content) == (draft.id, 300, draft.content)


@pytest.mark.parametrize("action", ["reselected", "milestone", "favorite", "next_palette", "reserved", "named"])
def test_second_window_claim_survives_feedback_and_a_restart(tmp_path, action):
    first = HobbyLedger(tmp_path, ROLE)
    draft = _prepare(first)
    second = HobbyLedger(tmp_path, ROLE)
    _claim(second, draft, action)
    expected = second.read()
    appointment = second.read_agenda()
    _redirect(first, DAY)

    reopened = HobbyLedger(tmp_path, ROLE)
    assert _next_day(reopened) == expected
    assert reopened.read_agenda() == appointment
    assert reopened.read().budget == expected.budget
    _, entry, parked = reopened.read_life()
    assert entry.protected and not entry.rested and "cover" not in parked


def test_legacy_writer_leaves_no_proof_that_the_new_draft_was_autonomous(tmp_path):
    _first_edition(HobbyLedger(tmp_path, ROLE))
    # A v1 caller can still add a draft to a book containing newer records.
    # Neither the previous edition's feedback nor its origin applies to this row.
    old = HobbyLedger(tmp_path, ROLE)
    draft = old.visit(DAY, choice="cover")
    expected = old.advance(draft.id, seconds=300, event_id="old-desk")
    current = HobbyLedger(tmp_path, ROLE)
    assert current.read_life()[1].origin is None
    _redirect(current, DAY)
    assert _next_day(HobbyLedger(tmp_path, ROLE)) == expected
    _, entry, parked = current.read_life()
    assert entry.origin is None and entry.protected and not entry.rested
    assert not parked


@pytest.mark.parametrize(("kind", "interest"), [("cover", "journal"), ("journal", "cover")])
def test_opening_an_old_book_does_not_adopt_its_draft_or_start_a_switch(tmp_path, kind, interest):
    old = HobbyLedger(tmp_path, ROLE)
    draft = old.visit(DAY, choice=kind)
    expected = old.advance(draft.id, seconds=275.25, event_id="old-progress")
    original = old.path.read_bytes()

    viewer = HobbyLedger(tmp_path, ROLE, create=False)
    _, entry, parked = viewer.read_life()
    assert entry.origin is None and entry.protected and not parked
    assert old.path.read_bytes() == original

    _redirect(viewer, DAY)
    reopened = HobbyLedger(tmp_path, ROLE)
    assert reopened.visit(TOMORROW, life=True, interest=interest) == expected
    assert reopened.read_life()[1].origin is None


def test_same_draft_selected_elsewhere_invalidates_the_original_feedback_button(tmp_path):
    first = HobbyLedger(tmp_path, ROLE)
    draft = _prepare(first)
    _, prior, _ = first.read_life()
    _claim(HobbyLedger(tmp_path, ROLE), draft, "reselected")
    # The visible work ID and selection have not changed. Its ownership has.
    assert not hobby_life.react(
        first, draft.id, draft.selection, prior.revision, "redirect", day=DAY, authorized=lambda: True,
    )
    assert first.read_life()[1].feedback is None
    assert _next_day(first) == draft


def test_old_window_switches_back_to_a_previously_autonomous_draft(tmp_path):
    book = HobbyLedger(tmp_path, ROLE)
    draft = _prepare(book)
    _redirect(book, DAY)

    old = HobbyLedger(tmp_path, ROLE)
    story = old.visit(DAY, choice="journal")
    # The first-release writer knows only the v1 selection. Reproduce its
    # same-day return to an existing draft without writing new provenance.
    with old._db(write=True) as db:
        db.execute("UPDATE book SET active=?, selection=selection+1 WHERE active=?", (draft.id, story.id))
    picked = old.read()
    assert picked.id == draft.id and picked.selection == draft.selection + 2

    reopened = HobbyLedger(tmp_path, ROLE)
    assert _next_day(reopened) == picked
    assert "cover" not in reopened.read_life()[2]
    assert reopened.read(story.id).content == story.content


@pytest.mark.parametrize("source", ["picked", "favorite", "next_palette"])
def test_request_at_creation_is_local_to_one_role(tmp_path, source):
    requested = HobbyLedger(tmp_path, ROLE)
    _first_edition(requested)
    if source != "picked":
        assert requested.prefer(source, "cover" if source == "favorite" else "blue")
    started = requested.visit(DAY, life=True, choice="cover" if source == "picked" else None)
    assert started.kind == "cover"
    if source != "picked":
        assert requested.prefer(source, None)
    expected, _ = requested.advance_interval(
        started.id, selection=started.selection, seconds=300, event_id="claim", credit_day=DAY, life=True,
    )
    _redirect(requested, DAY)

    other = HobbyLedger(tmp_path, "b" * 32)
    _prepare(other)
    _redirect(other, DAY)
    assert _next_day(other).kind == "journal"
    assert _next_day(HobbyLedger(tmp_path, ROLE)) == expected
    assert requested.read_life()[1].protected
