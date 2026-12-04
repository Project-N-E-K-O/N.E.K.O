"""The nekobox session plan and the proactive-chat timer: pure, seeded logic."""
from __future__ import annotations

import datetime as dt
import random

import pytest

from tests.nekobox.config import Routine
from tests.nekobox.frontend import proactive
from tests.nekobox.schedule import MIN_GAP_BETWEEN_SESSIONS, ScheduleError, build_schedule, summarize

START = dt.datetime(2027, 3, 1, 7, 30)  # a Monday


def _plan(seed: int = 7, days: int = 18, routine: Routine | None = None):
    return build_schedule(routine or Routine(), run_start=START, days=days, seed=seed)


def test_same_seed_gives_the_same_plan():
    assert [s.to_dict() for s in _plan(seed=7)] == [s.to_dict() for s in _plan(seed=7)]


def test_a_different_seed_gives_a_different_plan():
    assert [s.to_dict() for s in _plan(seed=7)] != [s.to_dict() for s in _plan(seed=8)]


def test_sessions_are_in_order_and_spaced():
    sessions = _plan()
    starts = [session.start for session in sessions]
    assert starts == sorted(starts)
    assert all(later - earlier >= MIN_GAP_BETWEEN_SESSIONS for earlier, later in zip(starts, starts[1:]))
    assert all(session.start >= START for session in sessions)


def test_first_day_is_never_skipped_and_some_day_can_be():
    routine = Routine(skip_day_probability=0.5)
    sessions = _plan(routine=routine, seed=3)
    assert any(session.day == 1 for session in sessions)
    assert summarize(sessions, days=18)["days_without_sessions"], "with a 50% skip chance some day should be empty"


def test_each_kind_starts_inside_its_window_with_turns_in_range():
    routine = Routine()
    windows = {
        "morning": (routine.morning_chat_window, routine.morning_turns),
        "noon": (routine.noon_chat_window, routine.noon_turns),
        "evening": (routine.evening_chat_window, routine.evening_turns),
    }
    for session in _plan(seed=1):
        if session.kind not in windows:
            continue
        (low, high), turns = windows[session.kind]
        clock = session.start.strftime("%H:%M")
        if session.start > START + dt.timedelta(minutes=1):  # the first session may be pushed to the run start
            assert low <= clock <= high, (session.kind, clock)
        assert turns[0] <= session.planned_turns <= turns[1]


def test_late_night_window_may_cross_midnight_but_keeps_its_day():
    routine = Routine(late_night_probability=1.0)
    late = [session for session in _plan(routine=routine, days=6, seed=5) if session.kind == "late_night"]
    assert len(late) == 6
    for session in late:
        day_date = START.date() + dt.timedelta(days=session.day - 1)
        assert session.start.date() in (day_date, day_date + dt.timedelta(days=1))
        assert session.start.hour in (23, 0, 1)
    assert any(session.start.date() != START.date() + dt.timedelta(days=session.day - 1) for session in late)


def test_walk_away_sessions_linger_past_the_idle_threshold():
    sessions = _plan(seed=1)
    walked = [session for session in sessions if session.ending == "walk_away"]
    closed = [session for session in sessions if session.ending == "close"]
    assert walked and closed
    # The server ends an idle session after 1800 s; walking away must outlast that.
    assert all(session.linger_seconds > 1800 for session in walked)
    assert all(session.linger_seconds <= 900 for session in closed)


def test_changing_one_probability_does_not_reshuffle_other_draws():
    base = {s.session_id: s for s in _plan(seed=11)}
    more_noon = {s.session_id: s for s in _plan(seed=11, routine=Routine(noon_probability=1.0))}
    for session_id, session in base.items():
        if session.kind == "noon" or session_id not in more_noon:
            continue
        assert more_noon[session_id].planned_turns == session.planned_turns
        assert more_noon[session_id].ending == session.ending


def test_bad_arguments_are_rejected():
    with pytest.raises(ScheduleError):
        build_schedule(Routine(), run_start=START, days=0, seed=1)
    with pytest.raises(ScheduleError):
        build_schedule(Routine(morning_chat_window=("7.50", "08:40")), run_start=START, days=1, seed=1)


# --------------------------------------------------------------- proactive timer


def test_backoff_levels_match_the_page_constants():
    timer = proactive.ProactiveTimer(15.0, random.Random(1))
    assert timer.cap1 == 24  # ceil(log(120 / 15) / log(1.09167))
    assert timer.cap2 == 28
    assert timer.raw_delay() == pytest.approx(15.0)


def test_delays_grow_to_about_two_minutes_then_faster_up_to_an_hour():
    timer = proactive.ProactiveTimer(15.0, random.Random(1))
    delays = []
    for level in range(0, 60):
        timer.level = level
        delays.append(timer.raw_delay())
    assert delays == sorted(delays)
    assert delays[24] == pytest.approx(15.0 * proactive.M1**24)
    assert 115.0 <= delays[24] <= 130.0
    assert delays[25] == pytest.approx(delays[24] * proactive.M2)
    assert delays[-1] == proactive.HARD_CAP_SECONDS


def test_first_firing_waits_six_seconds_longer_and_jitter_stays_within_bounds():
    timer = proactive.ProactiveTimer(15.0, random.Random(2))
    first = timer.next_delay()
    assert 15.0 * 0.88 + 6.0 <= first <= 15.0 * 1.12 + 6.0
    second = timer.next_delay()
    assert 15.0 * 0.88 <= second <= 15.0 * 1.12


def test_level_rises_only_for_requests_that_count():
    timer = proactive.ProactiveTimer(15.0, random.Random(3))
    assert timer.request_sent(status=409) is False
    assert timer.request_sent(status=403) is False
    assert timer.request_sent(status=200, reason_code="PASS_SYSTEM_INACTIVE") is False
    assert timer.request_sent(status=None) is False
    assert timer.level == 0
    assert timer.request_sent(status=200, reason_code="CHAT_DELIVERED") is True
    assert timer.request_sent(status=200, reason_code="PASS_BUSY_OTHER") is True
    assert timer.level == 2


def test_slow_levels_advance_rarely():
    timer = proactive.ProactiveTimer(15.0, random.Random(4))
    timer.level = timer.cap1
    advanced = sum(1 for _ in range(200) if timer.request_sent(status=200))
    # Four slow levels at 9% each, then one level per request.
    assert timer.level > timer.cap2
    assert advanced < 200


def test_user_message_resets_the_backoff():
    timer = proactive.ProactiveTimer(15.0, random.Random(5))
    timer.level = 12
    timer.next_delay()
    timer.reset()
    assert timer.level == 0
    assert timer.next_delay() >= 15.0 * 0.88 + 6.0
