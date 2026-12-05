"""When the simulated user is free, and the proactive-chat timer: pure, seeded logic."""
from __future__ import annotations

import dataclasses
import datetime as dt
import random

import pytest

from tests.nekobox.config import Routine, RunConfigError, load_run_config
from tests.nekobox.engine import plan_fingerprint
from tests.nekobox.frontend import proactive
from tests.nekobox.schedule import (
    MIN_GAP_BETWEEN_SESSIONS, MIN_SLOT, ScheduleError, build_plan, build_schedule, calendar_schedule, home_days,
    slots_of_day, summarize,
)
from tests.nekobox.simuser.persona import DaySchedule, load_persona

START = dt.datetime(2027, 3, 1, 7, 30)  # a Monday


def _plan(seed: int = 7, days: int = 18, routine: Routine | None = None, calendar=None):
    return build_schedule(routine or Routine(), run_start=START, days=days, seed=seed, calendar=calendar)


def _clock(moment: dt.datetime) -> str:
    return moment.strftime("%H:%M")


def test_same_seed_gives_the_same_plan_item_for_item():
    config = load_run_config("eighteen_days")
    persona = load_persona(config.persona)
    first, second = build_plan(config, persona), build_plan(config, persona)
    assert [s.to_dict() for s in first.sessions] == [s.to_dict() for s in second.sessions]
    assert [d.to_dict() for d in first.downtimes] == [d.to_dict() for d in second.downtimes]
    assert plan_fingerprint(first.sessions, first.downtimes) == plan_fingerprint(second.sessions, second.downtimes)


def test_a_different_seed_gives_a_different_plan():
    assert [s.to_dict() for s in _plan(seed=7)] != [s.to_dict() for s in _plan(seed=8)]


def test_sessions_are_in_order_and_spaced():
    sessions = _plan()
    starts = [session.start for session in sessions]
    assert starts == sorted(starts)
    assert all(later - earlier >= MIN_GAP_BETWEEN_SESSIONS for earlier, later in zip(starts, starts[1:]))
    assert all(session.start >= START for session in sessions)


def test_every_day_of_the_week_has_its_own_slots():
    routine = Routine()
    for seed in range(30):
        for session in _plan(seed=seed, routine=routine):
            weekday = session.start.weekday() if session.kind != "late_night" or session.start.hour >= 12 else (session.start.weekday() - 1) % 7
            slot = next(slot for slot in routine.day_slots(weekday) if slot[0] == session.kind)
            if session.start > START + dt.timedelta(minutes=1):  # the first session may be pushed to the run start
                if slot[1] < slot[2]:
                    assert slot[1] <= _clock(session.start) <= slot[2], (session.session_id, slot)
            # She sleeps in at the weekend: nothing before ten, no morning, no lunch break at work.
            if weekday >= 5:
                assert session.kind in ("late_morning", "afternoon", "evening", "late_night")
                assert session.kind == "late_night" or session.start.hour >= 10
            # Badminton after work on Thursday: home late.
            if weekday == 3 and session.kind == "evening":
                assert _clock(session.start) >= "21:40"
    summary = summarize(_plan(seed=7), days=18)
    assert summary["weekend_sessions_before_9"] == 0


def test_first_day_is_never_skipped_and_some_day_can_be():
    routine = Routine(skip_day_probability=(0.5,) * 7)
    sessions = _plan(routine=routine, seed=3)
    assert any(session.day == 1 for session in sessions)
    assert summarize(sessions, days=18)["days_without_sessions"], "with a 50% skip chance some day should be empty"
    never = _plan(routine=dataclasses.replace(routine, never_skip_days=tuple(range(1, 19))), seed=3)
    assert summarize(never, days=18)["days_without_sessions"] == []


def test_late_night_window_may_cross_midnight_but_keeps_its_day():
    late_slot = ("late_night", "23:40", "01:30", 1.0)
    routine = Routine(
        **{name: (late_slot,) for name in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")},
        skip_day_probability=(0.0,) * 7,
    )
    late = [session for session in _plan(routine=routine, days=6, seed=5) if session.kind == "late_night"]
    assert len(late) == 6
    for session in late:
        day_date = START.date() + dt.timedelta(days=session.day - 1)
        assert session.start.date() in (day_date, day_date + dt.timedelta(days=1))
        assert session.start.hour in (23, 0, 1)
    assert any(session.start.date() != START.date() + dt.timedelta(days=session.day - 1) for session in late)


def test_changing_one_slot_or_one_day_does_not_reshuffle_the_others():
    base = {s.session_id: s for s in _plan(seed=11)}
    always_noon = tuple(("noon", "12:10", "13:20", 1.0) if slot[0] == "noon" else slot for slot in Routine().monday)
    more_noon = {s.session_id: s for s in _plan(seed=11, routine=dataclasses.replace(Routine(), monday=always_noon))}
    for session_id, session in base.items():
        if session.kind == "noon" or session_id not in more_noon:
            continue
        assert more_noon[session_id].start == session.start
    # A calendar day of its own moves nothing on the other days.
    busy = {3: DaySchedule(busy=(("18:00", "23:59"),))}
    with_busy = {s.session_id: s for s in _plan(seed=11, calendar=busy)}
    assert {key: value for key, value in base.items() if value.day != 3 and key in with_busy} == {
        key: value for key, value in with_busy.items() if value.day != 3
    }


def test_the_calendar_moves_the_slots_of_its_days():
    config = load_run_config("eighteen_days")
    persona = load_persona(config.persona)
    calendar = calendar_schedule(persona)
    # Day 3 she worked until nine: no evening before she is home.
    assert calendar[3].busy == (("18:00", "21:50"),)
    # Day 16 she works from home: the routine's Tuesday has no late morning or afternoon, that day does.
    assert [slot[0] for slot in slots_of_day(Routine(), 1, calendar[16])] == [
        "morning", "late_morning", "noon", "afternoon", "evening", "late_night",
    ]
    for seed in range(40):
        for session in _plan(seed=seed, calendar=calendar):
            if session.day == 3 and session.kind == "evening":
                assert _clock(session.start) >= "21:50"
            if session.day == 12 and session.start.date() == START.date() + dt.timedelta(days=11):
                assert not "06:30" <= _clock(session.start) < "21:40", session.session_id
            if session.day == 13:
                assert session.kind != "late_morning"  # her first pilates class leaves too little of it
            if session.day == 18 and session.kind == "evening":
                assert "20:00" <= _clock(session.start) <= "22:10"  # not at badminton after all
    # Days she does not go to work: the weekend and the days the calendar keeps her at home in the morning.
    # Day 15 she went home ill at lunch: she was at work in the morning, the laptop went with her.
    assert home_days(Routine(), run_start=START, days=18, calendar=calendar) == {6, 7, 13, 14, 16}


def test_what_is_left_of_a_slot_a_busy_stretch_cuts_is_no_slot_when_too_short():
    routine = Routine(monday=(("evening", "20:00", "21:00", 1.0),), skip_day_probability=(0.0,) * 7)
    cut = {1: DaySchedule(busy=(("18:00", "20:50"),))}
    assert _plan(routine=routine, days=1, calendar=cut) == []
    assert MIN_SLOT == dt.timedelta(minutes=15)
    kept = {1: DaySchedule(busy=(("18:00", "20:40"),))}
    sessions = _plan(routine=routine, days=1, calendar=kept)
    assert len(sessions) == 1 and _clock(sessions[0].start) >= "20:40" and _clock(sessions[0].window_end) == "21:00"


def test_bad_arguments_are_rejected():
    with pytest.raises(ScheduleError):
        build_schedule(Routine(), run_start=START, days=0, seed=1)
    with pytest.raises(ScheduleError):
        build_schedule(Routine(monday=(("morning", "7.50", "08:40", 0.5),)), run_start=START, days=1, seed=1)


@pytest.mark.parametrize("routine", [
    {"monday": [["breakfast", "07:00", "08:00", 0.5]]},
    {"monday": [["morning", "07:00", "08:00", 1.5]]},
    {"monday": [["morning", "07:00", "08:00", 0.5], ["morning", "09:00", "10:00", 0.5]]},
    {"monday": [["morning", "25:00", "08:00", 0.5]]},
    {"skip_day_probability": [0.1, 0.1]},
])
def test_a_routine_that_cannot_be_is_refused_when_the_file_is_read(routine):
    from tests.nekobox.config import parse_run_config

    with pytest.raises(RunConfigError):
        parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "routine": routine})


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


# ------------------------------------------- nobody answering: slow down, then stop

_SPOKE = {"status": 200, "reason_code": "CHAT_DELIVERED", "action": "chat", "success": True}


def test_unanswered_messages_double_the_wait_from_the_fifth_and_stop_at_the_eighth():
    # The sandbox's own defaults; the page has no such rule.
    assert (proactive.UNANSWERED_SLOWDOWN_AFTER, proactive.UNANSWERED_STOP_COUNT) == (5, 8)
    assert proactive.UNANSWERED_STOP_SECONDS == 30 * 60
    timer = proactive.ProactiveTimer(15.0, random.Random(6))
    timer.next_delay()
    multipliers = []
    for n in range(1, 8):
        timer.request_sent(now=1000.0 + n, **_SPOKE)
        multipliers.append(timer.unanswered_multiplier())
        assert timer.unanswered == n and timer.stopped is False
    assert multipliers == [1, 1, 1, 1, 2, 4, 8]
    level = timer.level
    delay = timer.next_delay()
    raw = timer.raw_delay() * 8
    assert raw * 0.88 <= delay <= raw * 1.12 and timer.level == level
    timer.request_sent(now=1010.0, **_SPOKE)
    assert timer.unanswered == 8 and timer.stopped is True
    assert timer.unanswered_since == 1001.0


def test_only_requests_the_backend_spoke_on_count_as_unanswered():
    timer = proactive.ProactiveTimer(15.0, random.Random(7))
    timer.request_sent(status=200, reason_code="PASS_MODEL_PASS", action="pass", success=True, now=1.0)
    timer.request_sent(status=200, reason_code="DELIVERY_PREEMPTED", action="pass", success=True, now=2.0)
    timer.request_sent(status=200, reason_code="PASS_SYSTEM_INACTIVE", action="pass", success=True, now=3.0)
    timer.request_sent(status=200, reason_code="", action="chat", success=False, now=4.0)
    timer.request_sent(status=409, action="chat", success=True, now=5.0)
    timer.request_sent(status=403, action="chat", success=True, now=6.0)
    timer.request_sent(status=None, action="chat", success=True, now=7.0)
    assert timer.unanswered == 0 and timer.unanswered_since is None
    timer.request_sent(now=8.0, **_SPOKE)
    assert timer.unanswered == 1 and timer.unanswered_since == 8.0
    with pytest.raises(ValueError):
        timer.request_sent(**_SPOKE)  # a spoken message needs its time


def test_the_timer_stops_when_the_next_firing_is_thirty_minutes_after_the_first_unanswered():
    timer = proactive.ProactiveTimer(15.0, random.Random(8))
    timer.request_sent(now=100.0, **_SPOKE)
    assert timer.stop_due(100.0 + 30 * 60 - 1) is False
    assert timer.stop_due(100.0 + 30 * 60) is True and timer.stopped is True
    # The line is counted from the first unanswered message, not the latest.
    late = proactive.ProactiveTimer(15.0, random.Random(8))
    late.request_sent(now=0.0, **_SPOKE)
    late.request_sent(now=25 * 60.0, **_SPOKE)
    assert late.stopped is False and late.unanswered_since == 0.0
    assert late.stop_due(30 * 60.0) is True


def test_nothing_unanswered_never_stops_the_timer():
    timer = proactive.ProactiveTimer(15.0, random.Random(9))
    for n in range(50):
        timer.request_sent(status=200, reason_code="PASS_MODEL_PASS", action="pass", success=True, now=float(n))
    assert timer.stop_due(10**9) is False and timer.stopped is False


def test_a_user_message_clears_the_unanswered_run_and_the_stop():
    timer = proactive.ProactiveTimer(15.0, random.Random(10))
    for n in range(8):
        timer.request_sent(now=float(n), **_SPOKE)
    assert timer.stopped is True
    timer.reset()
    assert (timer.unanswered, timer.unanswered_since, timer.stopped, timer.level) == (0, None, False, 0)
    assert timer.unanswered_multiplier() == 1


def test_messages_in_the_fixed_interval_mode_count_too():
    timer = proactive.ProactiveTimer(15.0, random.Random(11))
    timer.next_delay()  # the first firing's extra six seconds
    timer.request_sent(next_schedule_fixed_mode=True, now=0.0, **_SPOKE)
    assert timer.fixed_mode is True and timer.unanswered == 1
    for n in range(1, 6):
        timer.request_sent(now=float(n), **_SPOKE)
    assert timer.unanswered == 6 and timer.level == 0
    assert timer.next_delay() == 15.0 * 4  # fixed base interval, doubled twice


def test_with_the_rule_off_the_timer_keeps_the_page_pace():
    timer = proactive.ProactiveTimer(15.0, random.Random(12), stop_when_unanswered=False)
    timer.next_delay()
    for n in range(20):
        timer.request_sent(now=float(n), **_SPOKE)
    assert timer.unanswered == 20 and timer.stopped is False
    assert timer.unanswered_multiplier() == 1
    assert timer.stop_due(10**9) is False


def test_busy_stretches_cut_a_slot_the_same_whatever_order_the_calendar_lists_them_in():
    routine = Routine(monday=(("evening", "20:00", "23:00", 1.0),), skip_day_probability=(0.0,) * 7)
    one_way = {1: DaySchedule(busy=(("21:00", "21:30"), ("21:30", "23:00")))}
    other_way = {1: DaySchedule(busy=(("21:30", "23:00"), ("21:00", "21:30")))}
    sessions = [_plan(routine=routine, days=1, calendar=calendar) for calendar in (one_way, other_way)]
    # The hour from 20:00 to 21:00 is left either way.
    assert [[(_clock(item.start) >= "20:00", _clock(item.window_end)) for item in plan] for plan in sessions] == [
        [(True, "21:00")], [(True, "21:00")],
    ]


def test_a_moment_ends_when_the_calendar_takes_her_away_and_busy_stretches_reach_across_midnight():
    routine = Routine(monday=(("afternoon", "14:00", "17:30", 1.0),), skip_day_probability=(0.0,) * 7)
    park = {1: DaySchedule(busy=(("16:00", "17:30"),))}
    session = _plan(routine=routine, days=1, calendar=park)[0]
    assert _clock(session.start) < "16:00" and session.busy_from == START.replace(hour=16, minute=0)
    # A busy stretch of the next morning cuts a late night that runs past midnight into it.
    late = Routine(monday=(("late_night", "23:40", "01:30", 1.0),), tuesday=(), skip_day_probability=(0.0,) * 7)
    next_morning = {2: DaySchedule(busy=(("00:00", "02:00"),))}
    sessions = _plan(routine=late, days=2, calendar=next_morning)
    assert len(sessions) == 1 and sessions[0].start < START.replace(day=2, hour=0, minute=0)
    assert sessions[0].window_end == START.replace(day=2, hour=0, minute=0)


def test_calendar_times_are_compared_as_times_not_as_text():
    from tests.nekobox.simuser.persona import PersonaError, _day_schedule

    with pytest.raises(PersonaError, match="empty"):
        _day_schedule({"busy": [["7:00", "07:00"]]}, 1)
    with pytest.raises(PersonaError, match="not empty"):
        _day_schedule({"slots": [["evening", "9:30", "09:30", 0.5]]}, 1)
    assert _day_schedule({"busy": [["7:00", "08:00"]]}, 1).busy == (("07:00", "08:00"),)


def test_a_file_of_the_routine_format_before_the_week_is_told_so():
    from tests.nekobox.config import parse_run_config

    with pytest.raises(RunConfigError, match="format before the week of routines"):
        parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "routine": {"evening_probability": 1.0}})
    with pytest.raises(RunConfigError, match="app_closed.overnight, a .shutdown, lid. pair"):
        parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "app_closed": {"overnight_probability": 0.25}})


def test_a_slot_whose_rest_the_run_start_pushes_past_is_not_planned():
    routine = Routine(monday=(("morning", "07:50", "09:30", 1.0),), skip_day_probability=(0.0,) * 7)
    busy = {1: DaySchedule(busy=(("08:40", "12:00"),))}
    late = START.replace(hour=8, minute=39, second=50)
    assert build_schedule(routine, run_start=late, days=1, seed=7, calendar=busy) == []
    earlier = build_schedule(routine, run_start=START.replace(hour=8, minute=39, second=20), days=1, seed=7, calendar=busy)
    assert [_clock(session.start) for session in earlier] == ["08:39"]
