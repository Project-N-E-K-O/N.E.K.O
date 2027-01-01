"""The local day and the wall-clock deadline can move independently."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from main_logic.hobby_ledger import HobbyLedger, WORK_SECONDS

pytestmark = pytest.mark.unit
START = datetime(2026, 12, 29, 23, 55, tzinfo=timezone.utc)
DAY = START.date()
NEXT = DAY + timedelta(days=1)
AT = (START + timedelta(minutes=10)).timestamp()


def _rest(tmp_path, *, complete=True):
    book = HobbyLedger(tmp_path, "artist")
    for i in range(4):
        work = book.visit(DAY, choice="cover", life=True)
        seconds = WORK_SECONDS if i < 3 or complete else 180
        book.advance_interval(work.id, seconds=seconds, selection=work.selection,
                              credit_day=DAY, event_id=work.id, life=True)
    assert book.visit(NEXT, life=True, at=AT) is None
    return book, book.read_life()[0]


def test_completed_work_keeps_its_day_without_replaying_an_expired_break(tmp_path):
    book, first = _rest(tmp_path)
    original = book.read()
    assert original.complete and first.energy == 24
    # Local time went back across midnight while absolute time advanced.
    due = first.rest_until + 1
    assert book.visit(DAY, life=True, at=due) == original
    again = book.read_life()[0]
    assert due < again.rest_until <= due + 7200
    assert again == replace(first, rest_until=again.rest_until, rest_round=1)
    reopened = HobbyLedger(tmp_path, "artist", create=False)
    assert reopened.visit(DAY, life=True, at=due) == original
    assert reopened.read_life()[0] == again
    assert len(reopened.shelf()) == 4
    # Reaching the recorded day again cannot grant another day's recovery.
    assert reopened.visit(NEXT, life=True, at=again.rest_until) is None
    assert reopened.read_life()[0].energy == first.energy


@pytest.mark.parametrize("complete", [True, False])
def test_correcting_a_fast_clock_reschedules_only_the_pending_round(tmp_path, complete):
    book, first = _rest(tmp_path, complete=complete)
    original = book.read()
    shift = timedelta(days=30)
    day = NEXT - shift
    corrected = AT - shift.total_seconds()
    # A missing time is not evidence of a correction.
    book.visit(day, life=True)
    assert book.read_life()[0] == first
    # Exactly the longest legitimate remaining interval still belongs to this round.
    book.visit(day, life=True, at=first.rest_until - 7200)
    assert book.read_life()[0] == first
    book.visit(day, life=True, at=corrected)
    revised = book.read_life()[0]
    assert revised == replace(first, rest_until=corrected + (first.rest_until - AT))
    reopened = HobbyLedger(tmp_path, "artist", create=False)
    reopened.visit(day, life=True, at=corrected + 1)
    assert reopened.read_life()[0] == revised and reopened.read() == original
    assert reopened.visit(day, choice="journal", life=True, at=corrected + 2).kind == "journal"
    picked = reopened.read_life()[0]
    assert picked.rest_until is None and picked.energy == first.energy
    assert picked.cover_seconds == first.cover_seconds
