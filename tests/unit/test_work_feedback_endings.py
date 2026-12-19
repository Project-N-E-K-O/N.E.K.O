"""Keep the old examples without treating a local word match as model evidence."""

import pytest

from main_logic.companion_feedback import PACE_WINDOW_SECONDS
from main_logic import desk_intent
from main_logic.role_runtime.work_feedback import Feedback


pytestmark = pytest.mark.unit


@pytest.mark.parametrize("line", [
    "あなたの返信は長すぎる", "君の返事が長すぎます。",
    "네 답변이 너무 길어", "당신의 답장이 너무 길어요!",
    "твои ответы слишком длинные", "Твой ответ слишком длинный.",
])
def test_reply_length_feedback_is_temporary(line):
    feedback = Feedback()
    assert desk_intent.parse(line) is None
    assert feedback.apply({"source": "request", "length": "brief"}, 0, 0)
    assert feedback.current(0) == (None, "brief")
    assert feedback.current(PACE_WINDOW_SECONDS) == (None, None)


@pytest.mark.parametrize("line", [
    "あなたは話しかけすぎる", "あなたは割り込みすぎます。",
    "너는 너무 자주 말을 걸어", "너는 너무 자주 끼어들어요.",
])
def test_opening_frequency_feedback_does_not_change_length(line):
    feedback = Feedback()
    assert desk_intent.parse(line) is None
    assert feedback.apply({"source": "request", "initiative": "quiet"}, 0, 0)
    assert feedback.current(0) == ("quiet", None)


@pytest.mark.parametrize("line", [
    "「あなたの返信は長すぎる」", "あなたは話しかけすぎると言われた",
    "네 답변이 너무 길어요?", "너는 너무 자주 말을 걸어서 좋아",
    "твои ответы слишком длинные для примера", "твой ответ не слишком длинный",
])
def test_quotes_and_qualified_predicates_do_not_override_a_request(line):
    feedback = Feedback()
    assert feedback.apply({"source": "request", "length": "expanded"}, 0, 0)
    assert desk_intent.parse(line) is None
    assert not feedback.apply(line, 1, 1)
    assert feedback.current(1) == (None, "expanded")
