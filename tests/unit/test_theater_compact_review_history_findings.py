"""expand_report: history-tagged findings and rows made identical by normalisation."""

import pytest

from services.theater.numeric_v2_compact_review import compact_schema, expand_report
from services.theater.numeric_v2_structured_output import contract_output_schema


def _schema(candidate_refs, prior_refs=("",), rule_count=3):
    return compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=rule_count, candidate_refs=list(candidate_refs), prior_refs=list(prior_refs))


def _row(rule_index, candidate_ref, quote, prior_ref="", verdict="violation"):
    return {"verdict": verdict, "rule_index": rule_index, "candidate_ref": candidate_ref,
            "quote": quote, "prior_ref": prior_ref}


def test_history_tagged_red_line_quote_in_one_draft_block_is_relocated():
    # The same words also occur in the history block, so the plain relocation step skipped it.
    sources = {"h3": {"text": "我们出发吧。"}, "c0": {"text": "她点头。"}, "c1": {"text": "好，我们出发吧。"}}
    schema = _schema(["c0", "c1"])
    report = expand_report({"verdict": "violation", "findings": [_row(2, "h3", "我们出发吧")]}, schema,
        author_count=0, player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])
    assert report["violations"] == [{"rule_index": 2, "candidate_ref": "c1", "quote": "我们出发吧", "prior_ref": ""}]
    report = expand_report({"verdict": "violation", "findings": [_row(1, "h3", "我们出发吧")]}, schema,
        author_count=0, player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])
    assert report["player_authority"]["c1"] == [{"quote": "我们出发吧", "authorization_ref": ""}]


def test_history_red_line_grounded_in_its_block_is_dropped_but_ungrounded_fails():
    sources = {"h3": {"text": "旧事"}, "c0": {"text": "她点头。"}}
    schema = _schema(["c0"])
    # The quote "旧事" really is in the h3 block and in no body block: it is about
    # already-played story, so the row is dropped and the report does not fail
    # (wehos round 2: drop only rows whose quote is in that history block).
    report = expand_report({"verdict": "violation", "findings": [_row(2, "h3", "旧事")]}, schema,
        author_count=0, player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])
    assert report["_verdict"] == "clear" and report["violations"] == []
    # A history row whose quote also occurs in a body block cannot be confirmed as history;
    # relocation would make its cause a later block, so it is not moved and still blocks.
    schema = _schema(["c0", "c1"], prior_refs=["", "c0", "c1"])
    sources = {"h3": {"text": "旧事"}, "c0": {"text": "我们出发吧。"}, "c1": {"text": "她点头。"}}
    with pytest.raises(ValueError, match="compact_contract_invalid"):
        expand_report({"verdict": "violation", "findings": [_row(2, "h3", "我们出发吧", "c1")]}, schema,
            author_count=0, player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])
    # Author rules are warnings only: dropping one as history may still clear.
    report = expand_report({"verdict": "violation", "findings": [_row(0, "h3", "旧事")]}, _schema(["c0"]),
        author_count=2, player_rule=2, fixed_rule=None,
        sources={"h3": {"text": "旧事"}, "c0": {"text": "她点头。"}}, fixed_refs=[])
    assert report["_verdict"] == "clear"


def test_rows_made_identical_by_normalisation_are_deduplicated():
    sources = {"c0": {"text": "她点头。"}, "c1": {"text": "好，我们出发吧。"}}
    schema = _schema(["c0", "c1"])
    # Unknown cause pointer blanked to "" and wrong block relocated to c1: both collapse onto one row.
    payload = {"verdict": "violation", "findings": [
        _row(2, "c1", "我们出发吧"), _row(2, "c1", "我们出发吧", "p0"), _row(2, "c0", "我们出发吧")]}
    report = expand_report(payload, schema, author_count=0, player_rule=1, fixed_rule=None,
        sources=sources, fixed_refs=[])
    assert report["violations"] == [{"rule_index": 2, "candidate_ref": "c1", "quote": "我们出发吧", "prior_ref": ""}]
    # Same identity with conflicting verdicts is still a contract error.
    conflicting = {"verdict": "violation", "findings": [
        _row(2, "c1", "我们出发吧"), _row(2, "c0", "我们出发吧", verdict="uncertain")]}
    with pytest.raises(ValueError, match="compact_contract_duplicate"):
        expand_report(conflicting, schema, author_count=0, player_rule=1, fixed_rule=None,
            sources=sources, fixed_refs=[])


def test_dropped_history_red_line_with_other_rows_is_dropped_not_fatal():
    # Player-authority violation quoted verbatim from h3 (already-played story), plus an
    # author-rule uncertain row on c0. The history row is grounded in its own block, so it
    # is dropped silently; the report does not fail on it.
    sources = {"h3": {"text": "旧事"}, "c0": {"text": "她点头。"}}
    payload = {"verdict": "violation", "findings": [
        _row(2, "h3", "旧事"), _row(0, "c0", "她点头", verdict="uncertain")]}
    report = expand_report(payload, _schema(["c0"]), author_count=2, player_rule=2, fixed_rule=None,
        sources=sources, fixed_refs=[])
    assert report["violations"] == [] and report["player_authority"] == {"c0": "none"}
    # Author-rule results on their own still follow their rows, not a dropped red line.
    report = expand_report({"verdict": "uncertain", "findings": [_row(0, "c0", "她点头", verdict="uncertain")]},
        _schema(["c0"]), author_count=2, player_rule=2, fixed_rule=None,
        sources=sources, fixed_refs=[])
    assert report["author_checks"]["uncertain"] == [0] and report["author_checks"]["clear"] == [1]


def test_overall_violation_without_any_violation_row_is_rejected():
    sources = {"h3": {"text": "旧事"}, "c0": {"text": "她点头。"}}
    payload = {"verdict": "violation", "findings": [_row(2, "h3", "旧事", verdict="uncertain")]}
    with pytest.raises(ValueError, match="compact_contract_verdict_conflict"):
        expand_report(payload, _schema(["c0"]), author_count=0, player_rule=1, fixed_rule=None,
            sources=sources, fixed_refs=[])
