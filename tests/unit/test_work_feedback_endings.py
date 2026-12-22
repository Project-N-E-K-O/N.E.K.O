"""Whole direct complaints in languages whose predicates have inflected endings."""

import pytest

from main_logic.role_runtime.work_feedback import Feedback, PACE_WINDOW_SECONDS


pytestmark = pytest.mark.unit


@pytest.mark.parametrize("line", [
    "あなたの返信は長すぎる", "君の返事が長すぎます。",
    "네 답변이 너무 길어", "당신의 답장이 너무 길어요!",
    "твои ответы слишком длинные", "Твой ответ слишком длинный.",
])
def test_reply_length_feedback_is_temporary(line):
    feedback = Feedback()
    assert feedback.accept(line, 0)
    assert feedback.current(0) == (None, "brief")
    assert feedback.current(PACE_WINDOW_SECONDS) == (None, None)


def test_pause_and_quiet_feedback_keep_independent_start_times():
    tick = 8102.2
    feedback = Feedback()
    assert feedback.accept("please stay quiet for now", tick)
    assert feedback.current(tick) == ("quiet", None)
    assert feedback.quiet_until(tick) == tick + PACE_WINDOW_SECONDS
    assert feedback.quiet_until(tick - 1) is None

    feedback.apply((None, "quiet", None), tick + 10)
    # A later correction cannot mask a still-active pause if the clock moves back.
    assert feedback.quiet_until(tick + 5) == tick + PACE_WINDOW_SECONDS
    assert feedback.quiet_until(tick + 10) == tick + 10 + PACE_WINDOW_SECONDS
    assert feedback.quiet_until(tick + PACE_WINDOW_SECONDS) == tick + 10 + PACE_WINDOW_SECONDS
    assert feedback.quiet_until(tick + 10 + PACE_WINDOW_SECONDS) is None


def test_feedback_counts_on_the_tick_it_was_given():
    tick = 8102.2
    assert (tick + PACE_WINDOW_SECONDS) - PACE_WINDOW_SECONDS > tick
    feedback = Feedback()
    assert feedback.accept("あなたは話しかけすぎる", tick)
    assert feedback.accept("あなたの返信は長すぎる", tick)
    assert feedback.current(tick) == ("quiet", "brief")
    assert feedback.current(tick - 1) == (None, None)
    assert feedback.current(tick + PACE_WINDOW_SECONDS) == (None, None)


@pytest.mark.parametrize("line", [
    "あなたは話しかけすぎる", "あなたは割り込みすぎます。",
    "너는 너무 자주 말을 걸어", "너는 너무 자주 끼어들어요.",
])
def test_opening_frequency_feedback_does_not_change_length(line):
    feedback = Feedback()
    assert feedback.accept(line, 0)
    assert feedback.current(0) == ("quiet", None)


@pytest.mark.parametrize("line", [
    "「あなたの返信は長すぎる」", "あなたは話しかけすぎると言われた",
    "네 답변이 너무 길어요?", "너는 너무 자주 말을 걸어서 좋아",
    "твои ответы слишком длинные для примера", "твой ответ не слишком длинный",
])
def test_quotes_and_qualified_predicates_do_not_override_a_request(line):
    feedback = Feedback()
    assert feedback.accept("希望你回复得详细一点", 0)
    assert not feedback.accept(line, 1)
    assert feedback.current(1) == (None, "expanded")
