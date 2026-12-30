"""A break after crossing midnight is measured between actual studio events."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from main_logic.hobby_ledger import HobbyLedger, VisitWithdrawn
from main_logic.hobby_life import Store

pytestmark = pytest.mark.unit
START = datetime(2026, 12, 29, 23, 58, 35, tzinfo=timezone.utc)
END = START + timedelta(seconds=90)
EIGHT = timedelta(hours=8)


def visit(book, instant, *, choice=None):
    return book.visit(instant.date(), choice=choice, life=True, at=instant.timestamp())


def earn(book, work, instant, seconds, receipt):
    return book.advance_interval(
        work.id, seconds=seconds, event_id=receipt, credit_day=instant.date(),
        life=True, at=instant.timestamp(), selection=work.selection, previous_seconds=work.seconds,
    )[0]


def stayed_late(tmp_path, *, split=False):
    book = HobbyLedger(tmp_path, "late")
    for i in (2, 1):
        begin = START - timedelta(hours=i)
        work = visit(book, begin, choice="cover")
        assert earn(book, work, begin + timedelta(minutes=45), 2700, str(i)).complete
    draft = visit(book, START, choice="cover")
    if split:
        draft = earn(book, draft, START + timedelta(seconds=80), 80, "before-midnight")
    saved = earn(book, draft, END, 90 - draft.seconds, "end")
    assert saved.seconds == 90
    assert book.read_life()[0].energy == 39
    return book, saved


@pytest.mark.parametrize("split", [True, False])
def test_first_visit_after_eight_hours_settles_exactly_one_crossing(tmp_path, split):
    book, saved = stayed_late(tmp_path, split=split)
    for visit_at in (END, END + EIGHT - timedelta(microseconds=1)):
        assert visit(book, visit_at) == saved
        assert book.read_life()[0].energy == 39
    reopened = HobbyLedger(tmp_path, "late", create=False)
    assert visit(reopened, END + EIGHT) == saved
    assert visit(book, END + EIGHT) == saved
    assert visit(book, END + 2 * EIGHT) == saved
    state, _, _ = book.read_life()
    assert state.energy == 63 and state.overnight_end is None and state.cover_seconds == 5490
    assert book.read().content == saved.content


def test_more_work_moves_the_break_but_receipt_replays_and_withdrawn_visits_do_not(tmp_path):
    book, draft = stayed_late(tmp_path)
    end = END + timedelta(minutes=15)
    assert visit(book, END + timedelta(minutes=10)) == draft
    saved = earn(book, draft, end, 300, "follow-up")
    assert saved.seconds == 390
    before = book.read_life()[0]
    assert before.overnight_end == end.timestamp()
    assert earn(book, saved, end + timedelta(hours=2), 300, "follow-up") == saved
    assert book.read_life()[0] == before
    assert visit(book, END + EIGHT) == saved
    assert book.read_life()[0].energy == before.energy
    with pytest.raises(VisitWithdrawn):
        book.visit(end.date(), life=True, at=(end + EIGHT).timestamp(), authorized=lambda: False)
    assert book.read_life()[0].energy == before.energy
    assert visit(book, end + EIGHT) == saved
    assert book.read_life()[0].energy == pytest.approx(before.energy + 24)


@pytest.mark.parametrize("days", [1, 2])
def test_later_calendar_recovery_does_not_stack_with_a_pending_break(tmp_path, days):
    book, saved = stayed_late(tmp_path)
    day = END + timedelta(days=days)
    assert visit(book, day) == saved
    assert visit(book, day + EIGHT) == saved
    state = book.read_life()[0]
    assert state.energy == 39 + days * 24 and state.overnight_end is None


@pytest.mark.parametrize(("elapsed", "rounds", "expected"), [
    (90, 0, 58), (2699, 0, 58), (2700, 0, 82), (90, 1, 82),
])
def test_manual_pick_across_midnight_only_earns_the_bonus_after_one_full_round(tmp_path, elapsed, rounds, expected):
    book = HobbyLedger(tmp_path, "rest")
    draft = visit(book, START, choice="cover")
    # A prior review that kept the studio at rest counts. The pending round
    # need not also finish. There is no extra overnight-work bonus on top.
    with book._db(write=True) as db:
        store = Store(db)
        store.update(replace(
            store.read(), energy=34, decision="rest", next="rest", reason="fatigue",
            rest_until=START.timestamp() + 2700, rest_round=rounds,
            overnight_end=START.timestamp() - EIGHT.total_seconds(),
        ))
    instant = START + timedelta(seconds=elapsed)
    visit(book, instant, choice="cover")
    visit(book, instant, choice="cover")
    assert book.read().id == draft.id
    state = book.read_life()[0]
    assert state.energy == expected and state.overnight_end is None


@pytest.mark.parametrize("early_visits", [0, 1, 3])
def test_reopening_before_the_first_rest_deadline_preserves_the_same_overnight_recovery(tmp_path, early_visits):
    book = HobbyLedger(tmp_path, "sleeper")
    for index, seconds in enumerate((2700, 2700, 2619)):
        then = START - timedelta(days=1, hours=3 - index)
        work = visit(book, then, choice="cover")
        earn(book, work, then + timedelta(seconds=seconds), seconds, str(index))
    assert visit(book, START) is None
    rest = book.read_life()[0]
    assert rest.energy == pytest.approx(34.9)
    original = book.read()
    for _ in range(early_visits):
        book = HobbyLedger(tmp_path, "sleeper", create=False)
        assert visit(book, END + timedelta(minutes=1)) is None
        assert book.read_life()[0] == rest
    due = datetime.fromtimestamp(rest.rest_until, tz=timezone.utc)
    assert due.date() == END.date()
    assert visit(book, due) == original
    assert visit(book, due) == original
    recovered = book.read_life()[0]
    assert recovered.energy == pytest.approx(82.9)
    assert recovered.cover_seconds == 8019


def test_rollback_never_advances_a_break_and_untimed_work_drops_uncertain_evidence(tmp_path):
    book, draft = stayed_late(tmp_path)
    earlier = END - timedelta(seconds=4)
    assert visit(book, earlier) == draft
    saved = earn(book, draft, earlier, 3, "backwards")
    assert visit(book, earlier + EIGHT) == saved
    assert book.read_life()[0].energy == pytest.approx(39 - 3 / 90)
    saved, _ = book.advance_interval(saved.id, seconds=87, event_id="untimed", life=True, credit_day=END.date())
    assert visit(book, END + 2 * EIGHT) == saved
    assert book.read_life()[0].energy == 38


def test_an_older_record_has_no_proof_of_an_eight_hour_break(tmp_path):
    book = HobbyLedger(tmp_path, "late")
    # Use only the older writer's arguments. No trustworthy end time can
    # be inferred from a date or the presence of two finished works.
    for i, seconds in enumerate((2700, 2700, 90)):
        opened = book.visit(START.date(), life=True, choice="cover")
        draft, _ = book.advance_interval(
            opened.id, life=True, seconds=seconds, event_id=str(i),
            credit_day=START.date() if i < 2 else END.date(),
        )
    with book._db() as db:
        data = json.loads(db.execute("SELECT state FROM hobby_life").fetchone()[0])
        assert {"overnight_end", "rest_until", "rest_round"}.isdisjoint(data)
    loaded = HobbyLedger(tmp_path, "late", create=False)
    assert visit(loaded, END + EIGHT) == draft
    state = loaded.read_life()[0]
    assert (state.energy, state.cover_completed, state.cover_seconds) == (39, 2, 5490)
    assert visit(loaded, END + timedelta(days=1)) == draft
    assert loaded.read_life()[0].energy == 63


def test_five_overnight_visits_match_five_daytime_visits_without_extra_automatic_drafts(tmp_path):
    def series(hour):
        book = HobbyLedger(tmp_path, str(hour))
        balances = []
        for i in range(5):
            start = START.replace(hour=hour, minute=30, second=0) + timedelta(days=i)
            if hour == 23 and i:
                # The previous cover was completed today. Merely displaying it
                # does not make a new draft or consume a pending recovery.
                assert visit(book, start).complete
                assert book.read_life()[0].energy == balances[-1]
            draft = visit(book, start, choice="cover")
            done = earn(book, draft, start + timedelta(minutes=45), 2700, str(i))
            assert done.complete
            balances.append(book.read_life()[0].energy)
        return balances

    assert series(23) == series(18) == [70, 64, 58, 52, 46]


def test_recovery_caps_at_full_and_cannot_be_banked_for_later(tmp_path):
    book = HobbyLedger(tmp_path, "short")
    draft = visit(book, START)
    saved = earn(book, draft, END, 90, "first")
    assert visit(book, END + EIGHT) == saved
    assert book.read_life()[0].energy == 100
    next_work = earn(book, saved, END + EIGHT + timedelta(seconds=90), 90, "second")
    assert visit(book, END + 2 * EIGHT + timedelta(seconds=90)) == next_work
    assert book.read_life()[0].energy == 99
