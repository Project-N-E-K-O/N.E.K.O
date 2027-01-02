"""An appointment follows a particular cover, even when a different draft is active."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta

import pytest

from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS
from main_logic.role_runtime.life_agenda import NamingEdit, alias, cover_title_pair, read_agenda

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 31)
TOMORROW = DAY + timedelta(days=1)
LATER = TOMORROW + timedelta(days=2)


def _apply(book, edit, today=DAY):
    result = edit.apply(book, today=today, authorized=lambda: True)
    assert edit.committed is result
    return result


def _originals(book):
    with closing(sqlite3.connect(book.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        return tuple(db.execute("SELECT * FROM works ORDER BY rowid"))


def test_old_book_reads_do_not_write_and_booking_does_not_switch_or_advance_either_draft(tmp_path):
    assert read_agenda(HobbyLedger(tmp_path, "A", create=False)) is None
    assert not (tmp_path / "hobbies").exists()
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    book.advance(cover.id, seconds=925.25, event_id="paint")
    journal = book.visit(DAY, choice="journal")
    book.advance(journal.id, seconds=71, event_id="write")
    assert book.change_stage_goal(journal.goal, cancel=False)
    assert book.change_stage_budget(book.read().budget, minutes=20)
    budget = book.saved_stage_budget()
    before = book.path.read_bytes()
    agenda = read_agenda(book)
    assert book.snapshot(include_draft=True)[0].agenda == agenda
    assert (agenda.cover.id, agenda.cover.stage, agenda.cover.seconds) == (cover.id, 2, 925.25)
    assert (agenda.journal.id, agenda.journal.seconds) == (journal.id, 71)
    assert agenda.revision == 0 and agenda.naming_day is None
    assert book.path.read_bytes() == before
    originals = _originals(book)
    other = HobbyLedger(tmp_path, "B")
    other.visit(DAY, choice="cover")
    assert not _apply(other, NamingEdit(cover.id, 0, TOMORROW))
    assert _apply(book, NamingEdit(cover.id, 0, TOMORROW))
    assert read_agenda(other).naming_day is None
    restored = HobbyLedger(tmp_path, "A", create=False)
    after = restored.snapshot(include_draft=True)[0]
    assert after.id == journal.id and after.budget == budget
    assert after.agenda.naming_cover == agenda.cover and after.agenda.naming_day == TOMORROW
    assert after.agenda.journal == agenda.journal
    assert _originals(restored) == originals


def test_changed_and_cancelled_appointments_cannot_be_replayed_after_restart(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    changed = book.watch_stage_budget()
    assert not NamingEdit(cover.id, 0, TOMORROW).apply(book, today=DAY, authorized=lambda: False)
    assert not changed()
    assert _apply(book, NamingEdit(cover.id, 0, TOMORROW))
    assert changed()
    second_window = HobbyLedger(tmp_path, "A", create=False)
    changed = book.watch_stage_budget()
    assert not _apply(second_window, NamingEdit(cover.id, 1, TOMORROW))
    assert not changed()
    assert _apply(second_window, NamingEdit(cover.id, 1, LATER))
    assert changed() and read_agenda(book).naming_day == LATER
    assert not _apply(book, NamingEdit(cover.id, 1, choice=1), TOMORROW)
    assert not _apply(book, NamingEdit(cover.id, 2, choice=1), TOMORROW)
    assert _apply(book, NamingEdit(cover.id, 2), TOMORROW)
    restored = HobbyLedger(tmp_path, "A", create=False)
    released = read_agenda(restored)
    assert released.revision == 3 and released.naming_day is released.naming_cover is None
    assert not _apply(restored, NamingEdit(cover.id, 0, LATER))
    assert _apply(restored, NamingEdit(cover.id, 3, LATER))
    assert not _apply(second_window, NamingEdit(cover.id, 2))
    assert read_agenda(second_window).naming_day == LATER


@pytest.mark.parametrize("choice", [0, 1])
def test_choice_survives_completion_and_restore_keeps_the_next_appointment(tmp_path, choice):
    book = HobbyLedger(tmp_path, "A")
    original = book.visit(DAY, choice="cover")
    assert _apply(book, NamingEdit(original.id, 0, TOMORROW))
    finished = book.advance(original.id, seconds=WORK_SECONDS, event_id="finish")
    assert finished.complete
    new = book.visit(TOMORROW, choice="cover")
    assert new.id != original.id
    before = _originals(book)
    due = read_agenda(book)
    assert due.cover.id == new.id and due.naming_cover.id == original.id
    assert due.naming_cover.complete
    assert not _apply(book, NamingEdit(new.id, 1, choice=choice), TOMORROW)
    assert not _apply(book, NamingEdit(new.id, 1, LATER), TOMORROW)
    # No reply on the agreed day is not consent to withdraw.
    assert _apply(book, NamingEdit(original.id, 1, choice=choice), LATER)
    reopened = HobbyLedger(tmp_path, "A", create=False)
    agenda = read_agenda(reopened)
    assert agenda.revision == 2 and agenda.naming_day is agenda.naming_cover is None
    assert agenda.latest_named.id == original.id
    assert agenda.latest_alias == cover_title_pair(finished.title)[choice]
    with closing(sqlite3.connect(reopened.path)) as db:
        assert alias(db, original.id, finished.title) == agenda.latest_alias
        assert alias(db, new.id, new.title) is None
    assert reopened.preferences() == {} and _originals(reopened) == before
    assert _apply(reopened, NamingEdit(new.id, 2, LATER), LATER)
    assert not _apply(reopened, NamingEdit(original.id, 2, restore=True), LATER)
    assert _apply(reopened, NamingEdit(original.id, 3, restore=True), LATER)
    next_agenda = read_agenda(book)
    assert next_agenda.latest_named is next_agenda.latest_alias is None
    assert next_agenda.naming_cover.id == new.id and next_agenda.naming_day == LATER
    assert next_agenda.revision == 4 and _originals(book) == before


def test_naming_in_progress_survives_later_settlement_and_independent_names(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    first = book.visit(DAY, choice="cover")
    assert _apply(book, NamingEdit(first.id, 0, TOMORROW))
    assert _apply(book, NamingEdit(first.id, 1, choice=0), TOMORROW)
    first_name = read_agenda(book).latest_alias
    assert book.advance(first.id, seconds=WORK_SECONDS, event_id="print").complete
    second = book.visit(TOMORROW, choice="cover")
    assert _apply(book, NamingEdit(second.id, 2, LATER), TOMORROW)
    assert _apply(book, NamingEdit(second.id, 3, choice=1), LATER)
    named = read_agenda(book)
    assert named.latest_named.id == second.id and named.latest_alias == cover_title_pair(second.title)[1]
    assert _apply(book, NamingEdit(second.id, 4, restore=True), LATER)
    earlier = read_agenda(HobbyLedger(tmp_path, "A", create=False))
    assert earlier.latest_named.id == first.id and earlier.latest_named.complete
    assert earlier.latest_alias == first_name == cover_title_pair(first.title)[0]
    assert earlier.cover.id == second.id and earlier.naming_day is None


def test_concurrent_windows_can_only_commit_one_action_per_revision(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    assert _apply(book, NamingEdit(cover.id, 0, TOMORROW))
    actions = [NamingEdit(cover.id, 1, choice=0), NamingEdit(cover.id, 1, LATER)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda edit: _apply(HobbyLedger(tmp_path, "A", create=False), edit, TOMORROW), actions,
        ))
    assert sum(results) == 1
    agenda = read_agenda(book)
    assert agenda.revision == 2
    assert (agenda.latest_alias is not None) == results[0]
    assert (agenda.naming_day == LATER) == results[1]


def test_write_failure_never_leaves_an_alias_without_releasing_the_booking(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    assert _apply(book, NamingEdit(cover.id, 0, TOMORROW))
    before = read_agenda(book)
    with closing(sqlite3.connect(book.path)) as db:
        db.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON cover_naming
                      BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    changed = book.watch_stage_budget()
    edit = NamingEdit(cover.id, 1, choice=1)
    with pytest.raises(sqlite3.IntegrityError):
        _apply(book, edit, TOMORROW)
    assert not edit.committed and not changed()
    assert read_agenda(book) == before
    with closing(sqlite3.connect(book.path)) as db:
        assert alias(db, cover.id, cover.title) is None


def test_only_explicit_structured_actions_can_change_the_slot(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    journal = book.visit(DAY, choice="journal")
    assert not _apply(book, NamingEdit(journal.id, 0, TOMORROW))
    assert not _apply(book, NamingEdit(cover.id, 0, DAY - timedelta(days=1)))
    assert not _apply(book, NamingEdit(cover.id, 0, datetime(2027, 1, 1)))
    assert not _apply(book, NamingEdit(cover.id, 0, choice=0))
    assert _apply(book, NamingEdit(cover.id, 0, DAY))
    for choice in (True, False, -1, 2, "some text"):
        assert not _apply(book, NamingEdit(cover.id, 1, choice=choice))
    assert not _apply(book, NamingEdit(cover.id, True, choice=1))
    assert not _apply(book, NamingEdit(cover.id, 1, TOMORROW, choice=1))
    assert not _apply(book, NamingEdit(cover.id, 1, choice=0, restore=True))
    assert read_agenda(book).revision == 1


def test_unknown_optional_slot_preserves_old_art_and_earned_work(tmp_path):
    book = HobbyLedger(tmp_path, "A")
    cover = book.visit(DAY, choice="cover")
    with closing(sqlite3.connect(book.path)) as db:
        db.execute("CREATE TABLE cover_naming (future INTEGER)")
    assert read_agenda(book) is None
    assert not _apply(book, NamingEdit(cover.id, 0, TOMORROW))
    assert book.advance(cover.id, seconds=123, event_id="draw").seconds == 123
    current = book.snapshot(include_draft=True)[0]
    assert current.agenda is None and current.content == cover.content
