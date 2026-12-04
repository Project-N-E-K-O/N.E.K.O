"""Player-authority crop: two citations of the same sentence must not defeat the crop."""

import pytest

from services.theater import numeric_v2_workflow as wf

RULE = wf._PLAYER_AUTHORITY_RULE
OTHER = "未授权换幕"


def _crop(candidate, findings):
    return wf._cited_player_authority_crop(candidate, findings, rules={row["rule"] for row in findings},
                                           dialogue_policy="required")


def test_overlapping_citations_of_one_sentence_are_cropped_together():
    # CodeRabbit's example: neither quote contains the other, but they share a span.
    # Deleting the first makes the second unfindable and the recoverable reply is lost.
    candidate = {"performance": "「我等你去看看。」（她把箱子递过来）",
                 "scene_narration": "你拿起箱子走进下一幕大厅。门边仍亮着灯。"}
    findings = [{"rule": RULE, "quote": "你拿起箱子走进下一幕大厅"},
                {"rule": OTHER, "quote": "走进下一幕大厅。"}]
    cropped = _crop(candidate, findings)
    assert cropped is not None
    assert cropped["scene_narration"] == "门边仍亮着灯。"
    assert cropped["performance"] == candidate["performance"]


def test_non_overlapping_citations_are_all_removed():
    candidate = {"performance": "「我等你。」（她把箱子递过来）路上小心。"}
    findings = [{"rule": RULE, "quote": "她把箱子递过来"},
                {"rule": OTHER, "quote": "路上小心。"}]
    cropped = _crop(candidate, findings)
    assert cropped is not None
    assert cropped["performance"] == "「我等你。」"


def test_a_citation_found_twice_is_still_refused():
    candidate = {"performance": "「我等你。」", "scene_narration": "门边仍亮着灯。门边仍亮着灯。"}
    assert _crop(candidate, [{"rule": RULE, "quote": "门边仍亮着灯。"}]) is None


def test_adjacent_citations_are_merged_into_one_cut():
    candidate = {"performance": "「我等你。」", "scene_narration": "你拿起箱子。走进大厅。灯还亮着。"}
    findings = [{"rule": RULE, "quote": "你拿起箱子。"},
                {"rule": OTHER, "quote": "走进大厅。"}]
    cropped = _crop(candidate, findings)
    assert cropped is not None and cropped["scene_narration"] == "灯还亮着。"


def test_three_overlapping_citations_leave_only_the_rest():
    candidate = {"performance": "「我等你。」", "scene_narration": "你拿起箱子走进下一幕大厅。门边仍亮着灯。"}
    findings = [{"rule": RULE, "quote": "你拿起箱子走进"},
                {"rule": OTHER, "quote": "走进下一幕大厅"},
                {"rule": OTHER, "quote": "下一幕大厅。"}]
    cropped = _crop(candidate, findings)
    assert cropped is not None and cropped["scene_narration"] == "门边仍亮着灯。"


@pytest.mark.parametrize("quote", ["不存在", ""])
def test_unlocatable_citation_still_refuses_the_crop(quote):
    candidate = {"performance": "「我等你。」", "scene_narration": "门边仍亮着灯。"}
    assert _crop(candidate, [{"rule": RULE, "quote": quote}]) is None


def test_a_quote_inside_an_action_removes_the_whole_action():
    # wehos round 3: cutting only the cited words left a "(you) ..." stub behind.
    candidate = {"performance": "（你拿起箱子走向门口）好的，我们走吧。"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": "拿起箱子"}])
    assert cropped is not None
    assert cropped["performance"] == "好的，我们走吧。"


def test_mismatched_parentheses_are_not_treated_as_one_action():
    # A full-width opener does not pair with an ASCII closer: no whole-action cut, and
    # the half-cut text no longer parses, so the crop is refused (safe pause as before).
    candidate = {"performance": "「我等你。」（你拿起箱子)好的。"}
    assert _crop(candidate, [{"rule": RULE, "quote": "你拿起箱子"}]) is None


def test_quote_without_parentheses_still_takes_the_bracketed_action():
    candidate = {"performance": "（你拿起箱子）好的，我们走吧。"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": "你拿起箱子"}])
    assert cropped is not None and cropped["performance"] == "好的，我们走吧。"


def test_nested_parentheses_take_the_whole_outer_action():
    # CodeRabbit r4794292378: the inner closer must not end the outer action, or a
    # dangling "走向门口）" is left in the narration.
    candidate = {"performance": "「我等你。」",
                 "scene_narration": "（你拿起箱子（蓝色的那只）走向门口）门边仍亮着灯。"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": "你拿起箱子"}])
    assert cropped is not None
    assert cropped["scene_narration"] == "门边仍亮着灯。"


def test_a_quote_inside_the_inner_parentheses_takes_only_the_inner_pair():
    candidate = {"performance": "「我等你。」",
                 "scene_narration": "（她递来箱子（你接过箱子）后转身）门边仍亮着灯。"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": "你接过箱子"}])
    assert cropped is not None
    assert cropped["scene_narration"] == "（她递来箱子后转身）门边仍亮着灯。"


@pytest.mark.parametrize("quote", ["（你接过箱子）", "（你接过箱子", "你接过箱子）"])
def test_a_quote_that_carries_the_inner_parentheses_takes_only_the_inner_pair(quote):
    # A quote that includes the inner pair's own brackets is that inner action;
    # the outer NPC action must survive.
    candidate = {"performance": "「我等你。」",
                 "scene_narration": "（她递来箱子（你接过箱子）后转身）门边仍亮着灯。"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": quote}])
    assert cropped is not None
    assert cropped["scene_narration"] == "（她递来箱子后转身）门边仍亮着灯。"


def test_a_quote_that_is_a_whole_top_level_action_removes_just_that_action():
    candidate = {"performance": "「我等你。」",
                 "scene_narration": "（你推开门）门边仍亮着灯。（她点头）"}
    cropped = _crop(candidate, [{"rule": RULE, "quote": "（你推开门）"}])
    assert cropped is not None
    assert cropped["scene_narration"] == "门边仍亮着灯。（她点头）"
