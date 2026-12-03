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
