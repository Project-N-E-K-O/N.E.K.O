"""Revisit a real break without turning elapsed wall time into work or energy."""

from datetime import date, datetime, timedelta, timezone

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.hobby_motivation import Motivation, choose, credit, feedback

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 29)
AT = datetime(2026, 12, 29, 9, tzinfo=timezone.utc).timestamp()
VISIT = dict(day=DAY, owner="a" * 64, active="cover")


def test_two_expirations_resume_the_original_once_without_crediting_the_break(tmp_path):
    book = HobbyLedger(tmp_path, "artist")
    yesterday = DAY - timedelta(days=1)
    for index, seconds in enumerate((2700, 2700, 2700, 180)):
        draft = book.visit(yesterday, choice="cover", life=True)
        draft, earned = book.advance_interval(
            draft.id, seconds=seconds, selection=draft.selection, credit_day=yesterday,
            event_id=str(index), life=True,
        )
        assert earned == seconds
    assert book.visit(DAY, life=True, at=AT) is None
    original = book.read()
    first = book.read_life()[0]
    assert first.energy == 32 and first.rest_round == 0
    assert 45 * 60 <= first.rest_until - AT <= 120 * 60

    reopened = HobbyLedger(tmp_path, "artist", create=False)
    for at in (AT - 1, None, first.rest_until - 0.01):
        assert reopened.visit(DAY, life=True, at=at) is None
        assert reopened.read_life()[0] == first
    assert reopened.visit(DAY, life=True, at=first.rest_until) is None
    again = reopened.read_life()[0]
    assert again.rest_round == 1 and again.energy == 32
    assert again.rest_until > first.rest_until
    assert book.visit(DAY, life=True, at=first.rest_until) is None
    assert book.read_life()[0] == again and book.read() == original

    resumed = book.visit(DAY, life=True, at=again.rest_until)
    assert resumed.id == draft.id and resumed.seconds == 180
    final = book.read_life()[0]
    assert final.rest_until is None and final.rest_round == 0
    assert final.last_rest == first.last_rest == DAY.toordinal()
    assert final.energy == 32 and final.cover_seconds == 8280
    assert reopened.visit(DAY, life=True, at=again.rest_until) == resumed


def test_old_rest_arms_once_and_a_manual_pick_wins_even_on_expiry():
    legacy = choose(Motivation(energy=30), **VISIT)
    assert legacy.action == "rest" and legacy.state.rest_until is None
    for at in (None, float("nan"), float("inf"), -1, False):
        assert choose(legacy.state, at=at, **VISIT) == legacy
    first = choose(legacy.state, at=AT, **VISIT).state
    assert first.rest_until > AT and first.rest_round == 0
    second = choose(first, at=first.rest_until, **VISIT).state
    assert second.rest_round == 1
    for at in (None, second.rest_until - 1, second.rest_until):
        picked = choose(second, at=at, requested="journal", **VISIT)
        assert picked.kind == "journal" and picked.reason == "requested"
        assert picked.state.rest_until is None and picked.state.rest_round == 0
        assert picked.state.energy == 30 and picked.state.last_rest == first.last_rest


def test_deadlines_follow_the_character_and_fatigue_without_catching_up_missed_rounds():
    tired = choose(Motivation(energy=30), at=AT, **VISIT).state
    other = choose(Motivation(energy=30), at=AT, **(VISIT | {"owner": "b" * 64})).state
    assert tired.rest_until != other.rest_until
    low = choose(Motivation(energy=10), at=AT, **VISIT).state
    assert low.rest_until > tired.rest_until
    late = AT + 5 * 3600
    for step in (1, 2, 3, 3):
        low = choose(low, at=late, **VISIT).state
        assert low.next == "rest" and low.rest_round == step and low.energy == 10
        assert 45 * 60 <= low.rest_until - late <= 120 * 60
        if step == 3:
            assert low.rest_until - late == 120 * 60
        late = low.rest_until
    for step in (1, 2):
        tired = choose(tired, at=tired.rest_until, **VISIT).state
        assert tired.next == "rest" and tired.rest_round == step
    assert choose(tired, at=tired.rest_until, **VISIT).kind == "cover"


def test_reconsideration_uses_new_support_only_when_due():
    first = choose(Motivation(energy=32), at=AT, **VISIT).state
    supported = feedback(first, kind="cover", recent=("encourage",), day=DAY)
    assert choose(supported, at=first.rest_until - 1, **VISIT).state == supported
    assert choose(first, at=first.rest_until, **VISIT).action == "rest"
    assert choose(supported, at=first.rest_until, **VISIT).kind == "cover"


def test_a_late_recheck_cannot_advance_or_duplicate_overnight_recovery():
    end = AT - 9 * 3600 + 300  # 00:05, just after a continuous visit crossed midnight.
    worked = credit(
        Motivation(energy=40, last_day=DAY.toordinal() - 1),
        kind="cover", seconds=2700, complete=True, day=DAY, at=end,
    )
    first = choose(worked, at=end, **VISIT).state
    due = end + 8 * 3600
    early = choose(first, at=due - 1, **VISIT).state
    assert early.energy == 10 and early.next == "rest" and early.rest_round == 1
    assert early.overnight_end == end
    recovered = choose(first, at=due, **VISIT).state
    assert recovered.next == "cover" and recovered.rest_until is None
    assert recovered.energy == 34 and recovered.overnight_end is None
    assert choose(recovered, at=due, **VISIT).state == recovered
