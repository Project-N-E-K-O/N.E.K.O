"""A clock is the only dependency for the work activity."""

from dataclasses import FrozenInstanceError

import pytest

from main_logic.work_session import WorkSession, WorkState


class Clock:
    now = 10.0

    def __call__(self):
        return self.now


@pytest.mark.parametrize("phase, resumed", [("rest", False), ("focus", True)])
def test_interval_is_available_on_the_first_tick(phase, resumed):
    clock = Clock()
    work = WorkSession(clock=clock)
    if resumed:
        work.start(phase, 300)
        work.pause()
        assert work.interval() is None

    clock.now = 400.007
    state = work.resume() if resumed else work.start(phase, 300)
    # This floating-point subtraction rounds just above the requested duration.
    assert state.deadline - clock.now > 300
    first = work.interval()
    assert first is not None and first.remaining_s == 300
    assert first.phase == phase and first.deadline == state.deadline

    clock.now += 0.016
    later = work.interval()
    assert later is not None and later.revision == first.revision
    assert later.remaining_s == pytest.approx(299.984)
    clock.now = state.deadline
    assert work.interval() is None


@pytest.mark.parametrize("now", [399.991, float("nan"), float("inf"), float("-inf")])
def test_interval_rejects_clock_rollback_and_non_finite_readings(now):
    clock = Clock()
    clock.now = 400.007
    work = WorkSession(clock=clock)
    work.start("rest", 300)
    clock.now = now
    assert work.interval() is None


def test_no_timer_or_reminder_required_and_rest_stays_quiet():
    clock = Clock()
    work = WorkSession(clock=clock)
    clock.now += 86_400
    assert work.read() == work.pause() == work.resume() == WorkState()
    assert work.take_reminder() is None
    assert work.start().remaining_s == 1500
    clock.now += 1500
    assert work.read() == WorkState(phase="rest", focus_s=1500)
    assert work.take_reminder() is None
    assert work.start("rest").remaining_s == 300
    clock.now += 300
    assert work.read() == WorkState(focus_s=1500)
    assert work.take_reminder() is None


def test_pausing_freezes_progress_and_resuming_uses_only_remaining_time():
    clock = Clock()
    work = WorkSession(clock=clock)
    first = work.start("focus", 24.5, remind=True)
    assert first.deadline == 34.5
    clock.now += 4.25
    before = work.read()
    assert before == WorkState("focus", 20.25, focus_s=4.25, deadline=34.5)
    with pytest.raises(FrozenInstanceError):
        before.focus_s = 100
    for _ in range(500):
        assert work.read() == before
    paused = work.pause()
    clock.now += 50_000
    assert (
        work.pause() == paused == WorkState("focus", 20.25, paused=True, focus_s=4.25)
    )
    assert work.take_reminder() is None
    resumed = work.resume()
    assert work.resume() == resumed
    assert resumed.deadline == clock.now + 20.25
    assert first.remaining_s == 24.5
    clock.now += 20
    assert work.read().focus_s == 24.25
    assert work.take_reminder() is None
    clock.now += 0.25
    assert work.read() == WorkState(phase="rest", focus_s=24.5)
    assert work.take_reminder() == "focus"
    assert work.take_reminder() is None


@pytest.mark.parametrize("phase", ["focus", "rest"])
@pytest.mark.parametrize("delay", [0, 29.99, 30, 86_400])
def test_reminder_deadline_is_not_extended_by_late_reads(phase, delay):
    clock = Clock()
    work = WorkSession(clock=clock)
    work.start(phase, 5, remind=True)
    clock.now += 5 + delay
    assert work.take_reminder() == (phase if delay < 30 else None)
    assert work.take_reminder() is None
    clock.now += 86_400
    assert work.read().focus_s == (5 if phase == "focus" else 0)
    assert work.read().deadline is None


def test_expired_or_replaced_notice_never_replays():
    clock = Clock()
    work = WorkSession(clock=clock)
    work.start("rest", 5, remind=True)
    clock.now += 5
    assert work.read() == WorkState()
    clock.now += 30
    assert work.take_reminder() is None
    work.start("focus", 7, remind=True)
    clock.now += 7
    work.read()
    work.start("rest", 8)
    assert work.take_reminder() is None
    clock.now += 8
    assert work.take_reminder() is None
    work.start("rest", 10, remind=True)
    clock.now += 10
    work.sit()
    assert work.take_reminder() is None
    assert work.read().focus_s == 7


def test_two_characters_replace_timers_independently_and_keep_only_earned_seconds():
    clock = Clock()
    a, b = WorkSession(clock=clock), WorkSession(clock=clock)
    a.start("focus", 25, remind=True)
    b.start("rest", 25, remind=True)
    clock.now += 6
    a.start("rest", 8)
    clock.now += 3
    a.pause()
    clock.now += 16
    assert b.take_reminder() == "rest"
    assert a.take_reminder() is None
    assert a.resume().remaining_s == 5
    a.start("focus", 12)
    clock.now += 8
    assert a.sit() == WorkState(focus_s=14)
    clock.now += 80
    assert a.read().focus_s == 14
    assert b.read() == WorkState()


@pytest.mark.parametrize(
    "seconds", [0, -1, True, float("nan"), float("inf"), "25", 1e-50]
)
def test_invalid_replacement_does_not_cancel_an_existing_request(seconds):
    clock = Clock()
    work = WorkSession(clock=clock)
    original = work.start(duration_s=5, remind=True)
    with pytest.raises(ValueError):
        work.start(duration_s=seconds)
    with pytest.raises(ValueError):
        work.start("other")
    assert work.read() == original
    clock.now += 5
    assert work.take_reminder() == "focus"
