# -*- coding: utf-8 -*-
"""Unit tests for utils.tokenize.truncate_to_tokens_at_boundary.

A capped line that a model reads as a statement must not end in the middle
of a sentence: the cut moves back to a sentence end, else a clause break,
else (spaced scripts) a word break, and a cut that does not end a sentence
carries an ellipsis. The result never exceeds the cap.
"""
from __future__ import annotations

import pytest

from config import PERSONA_RENDER_ENCODING
from utils import tokenize as _tok
from utils.tokenize import count_tokens, truncate_to_tokens, truncate_to_tokens_at_boundary

# Exact cut positions below are worked out for the tiktoken encoding. Without
# it (a packaged build missing the encoding file) the heuristic counter puts
# the cap elsewhere and a plain cut at the cap is the documented outcome; that
# path has its own test. The encoder is looked up when such a test runs, not at
# collection, so a slow or failing encoding load never stalls collection.
@pytest.fixture
def needs_tiktoken():
    if _tok._get_encoder(PERSONA_RENDER_ENCODING) is None:
        pytest.skip("tiktoken encoding unavailable; heuristic path covered separately")


_needs_tiktoken = pytest.mark.usefixtures("needs_tiktoken")


def _body(cut: str) -> str:
    return cut[:-1] if cut.endswith("…") else cut


def test_text_that_fits_is_unchanged():
    text = "喜欢独立游戏，周末常玩。"
    assert truncate_to_tokens_at_boundary(text, 40) == text
    assert truncate_to_tokens_at_boundary("", 40) == ""
    assert truncate_to_tokens_at_boundary(text, 0) == ""


@_needs_tiktoken
def test_cut_prefers_the_last_sentence_end_and_needs_no_mark():
    text = (
        "已续租原住房一年，与室友约定轮流倒垃圾。不再有搬家计划，"
        "不选择独自租房是因为单人租房性价比不高，并非手头经济紧张，也不想再折腾"
    )
    cap = count_tokens("已续租原住房一年，与室友约定轮流倒垃圾。不再有搬家计划，不选择")
    cut = truncate_to_tokens_at_boundary(text, cap)
    assert cut == "已续租原住房一年，与室友约定轮流倒垃圾。"


@_needs_tiktoken
def test_without_a_sentence_end_the_cut_drops_back_to_a_clause_and_is_marked():
    # Recorded entry that was stored as "...曾在对局中以21比17的".
    text = "有固定的羽毛球运动习惯，常规球搭子为老周，每周四晚间会和老周打球，曾在对局中以21比17的比分战胜对方"
    cut = truncate_to_tokens_at_boundary(text, 40)
    assert count_tokens(cut) <= 40
    assert cut.endswith("…")
    body = _body(cut)
    assert text.startswith(body) and text[len(body)] == "，"
    assert body == "有固定的羽毛球运动习惯，常规球搭子为老周，每周四晚间会和老周打球"


def test_a_boundary_in_the_first_half_is_ignored():
    text = "汤圆，" + "这只仓鼠特别能吃而且每天晚上都要在笼子里跑很久很久的轮子" * 3
    cut = truncate_to_tokens_at_boundary(text, 30)
    assert count_tokens(cut) <= 30
    assert cut.endswith("…")
    # Plain cut at the cap (minus the mark), not back to "汤圆".
    assert _body(cut) == truncate_to_tokens(text, 30 - count_tokens("…")).rstrip()


@_needs_tiktoken
def test_spaced_script_never_splits_a_word():
    text = (
        "Prefers quiet evenings after work and usually plays badminton with an old "
        "colleague every Thursday night unless the weather is unbearable outside"
    )
    cut = truncate_to_tokens_at_boundary(text, 20)
    assert count_tokens(cut) <= 20
    assert cut.endswith("…")
    body = _body(cut)
    assert text.startswith(body) and text[len(body)] == " "


@_needs_tiktoken
@pytest.mark.parametrize("cap", range(6, 18))
def test_a_contraction_is_never_split_at_its_apostrophe(cap):
    text = "My work schedule doesn't allow late calls because I start very early on weekdays"
    body = _body(truncate_to_tokens_at_boundary(text, cap))
    assert text.startswith(body)
    if len(body) < len(text):
        # The cut sits at a word break, never inside "doesn't".
        assert text[len(body)] == " ", (cap, body)


_KOREAN = "나는 다음 주 금요일에 친구들과 함께 부산으로 여행을 갈 예정이다"


@_needs_tiktoken
@pytest.mark.parametrize("cap", range(6, 20))
def test_korean_is_cut_between_words(cap):
    # Hangul is East Asian wide but written with spaces between words.
    body = _body(truncate_to_tokens_at_boundary(_KOREAN, cap))
    assert _KOREAN.startswith(body)
    if len(body) < len(_KOREAN):
        assert _KOREAN[len(body)] == " ", (cap, body)


def test_korean_is_cut_between_words_without_tiktoken(monkeypatch):
    monkeypatch.setattr(_tok, "_get_encoder", lambda *args, **kwargs: None)
    assert _tok.truncate_to_tokens_at_boundary(_KOREAN, 29) == "나는 다음 주…"


@_needs_tiktoken
@pytest.mark.parametrize("cap", range(8, 16))
def test_a_title_period_is_not_a_sentence_end(cap):
    text = "Has a weekly call with Dr. Wang about the shoulder pain that started last month"
    cut = truncate_to_tokens_at_boundary(text, cap)
    # Never presented as a finished sentence ending at "Dr.".
    assert cut.endswith("…"), (cap, cut)


def test_a_contraction_is_kept_whole_without_tiktoken(monkeypatch):
    # Heuristic fallback (packaged builds without the encoding file).
    monkeypatch.setattr(_tok, "_get_encoder", lambda *args, **kwargs: None)
    text = "My work schedule doesn't allow late calls because I start very early"
    cut = _tok.truncate_to_tokens_at_boundary(text, 25)
    assert cut == "My work schedule…"
    assert _tok.count_tokens(cut) <= 25


@_needs_tiktoken
@pytest.mark.parametrize("text", [
    "Shipped version 3.5 with fixes for the sync bug and a new export dialog that users had requested for months",
    "We will meet at 9 a.m. today to plan the trip with friends and decide who books the train tickets",
])
def test_ascii_periods_inside_a_sentence_are_not_sentence_ends(text):
    cut = truncate_to_tokens_at_boundary(text, 14)
    assert count_tokens(cut) <= 14
    # No cut right after "3." or "a.m." pretending to be a whole sentence.
    assert cut.endswith("…")
    assert not _body(cut).endswith(("3.", "a.m."))


@_needs_tiktoken
def test_an_ascii_sentence_end_before_a_capital_counts():
    text = "Plays badminton every Thursday with an old colleague. Lately the shoulder hurts after long matches"
    cut = truncate_to_tokens_at_boundary(text, 16)
    assert cut == "Plays badminton every Thursday with an old colleague."


@pytest.mark.parametrize("cap", [3, 5, 8, 13, 21, 34, 55])
def test_the_result_never_exceeds_the_cap(cap):
    samples = [
        "感冒恢复期间需补充水分，抬胳膊时存在轻微不适，无发热主观感受；已答应稍后测量体温，当前嗓子疼痛症状较前一日有所减轻",
        "在《星露谷物语》中优先种植蓝莓攒取游戏金币、暂不添置新设施或养殖动物、温室半边区域种植了草莓",
        "Любит тихие вечера после работы и по четвергам играет в бадминтон со старым коллегой, если погода позволяет",
        "週末はほとんど家で過ごし、インディーゲームを遊んだり作ったりしている。平日の夜は疲れていて話す元気がないことが多い",
    ]
    for text in samples:
        cut = truncate_to_tokens_at_boundary(text, cap)
        assert count_tokens(cut) <= cap, (cap, cut)
        assert cut, (cap, text)
        assert text.startswith(_body(cut)), (cap, cut)
