"""Single-pass audit: a blocking spoiler finding on a suggested input (s…) must not vanish."""

import pytest

from services.theater.numeric_v2_evaluator import NumericV2EvaluatorError
from tests.unit.test_theater_numeric_v2_bound_completion_contract import _install, _review
from tests.unit.test_theater_numeric_v2_fact_discovery import _body, _frame


SPOILER = "去后台找真正的幕后主使"


@pytest.fixture(autouse=True)
def _stub_theater_continuity_check():
    pass


def _clear(kwargs):
    props = kwargs["response_format"]["json_schema"]["schema"]["properties"]
    return {key: "clear" if key == "verdict" else True if field["type"] == "boolean" else []
            for key, field in props.items()}


def _respond(rows):
    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        player, unrevealed = data["blocking_rule_indexes"][:2]
        rules = {"player": player, "unrevealed": unrevealed}
        payload["findings"] = [{**row, "rule_index": rules.get(row["rule_index"], row["rule_index"])} for row in rows]
        payload["verdict"] = ("violation" if any(row["verdict"] == "violation" for row in rows)
                              else "uncertain" if rows else "clear")
        return payload
    return respond


def _spoiler_body():
    body = _body()
    body["suggested_inputs"] = [SPOILER + "。", "看看柜台。"]
    return body


@pytest.mark.asyncio
async def test_spoiler_on_suggestion_marks_that_suggestion_unsafe(monkeypatch):
    engine, session = _frame()
    body = _spoiler_body()
    _install(monkeypatch, _respond([
        {"verdict": "violation", "rule_index": "unrevealed", "candidate_ref": "s0", "quote": SPOILER, "prior_ref": ""},
    ]))
    diagnostics = {}
    problems = await _review(engine, session, body, None, None, single_pass=True, diagnostics=diagnostics)
    # The narrative body is clean, so the draft is not blocked; only the leaking
    # suggestion is reported, through the same channel as the suggestion rule.
    assert problems == ()
    assert diagnostics["unsafe_suggestion_texts"] == [SPOILER + "。"]


@pytest.mark.asyncio
async def test_spoiler_on_suggestion_keeps_body_findings(monkeypatch):
    engine, session = _frame()
    body = _spoiler_body()
    _install(monkeypatch, _respond([
        {"verdict": "violation", "rule_index": "unrevealed", "candidate_ref": "s0", "quote": SPOILER, "prior_ref": ""},
        {"verdict": "violation", "rule_index": "unrevealed", "candidate_ref": "c1", "quote": "我在这里等候", "prior_ref": ""},
    ]))
    diagnostics = {}
    problems = await _review(engine, session, body, None, None, single_pass=True, diagnostics=diagnostics)
    assert len(problems) == 1
    assert diagnostics["unsafe_suggestion_texts"] == [SPOILER + "。"]


@pytest.mark.asyncio
async def test_clean_suggestions_are_untouched(monkeypatch):
    engine, session = _frame()
    body = _spoiler_body()
    _install(monkeypatch, _respond([]))
    diagnostics = {}
    problems = await _review(engine, session, body, None, None, single_pass=True, diagnostics=diagnostics)
    assert problems == ()
    assert "unsafe_suggestion_texts" not in diagnostics


@pytest.mark.asyncio
async def test_spoiler_quote_also_in_body_voids_the_report(monkeypatch):
    engine, session = _frame()
    body = _spoiler_body()
    body["suggested_inputs"] = ["我在这里等候。"]
    _install(monkeypatch, _respond([
        {"verdict": "violation", "rule_index": "unrevealed", "candidate_ref": "s0", "quote": "我在这里等候", "prior_ref": ""},
    ]))
    with pytest.raises(NumericV2EvaluatorError):
        await _review(engine, session, body, None, None, single_pass=True)


@pytest.mark.asyncio
async def test_spoiler_quote_missing_from_suggestion_voids_the_report(monkeypatch):
    engine, session = _frame()
    body = _spoiler_body()
    _install(monkeypatch, _respond([
        {"verdict": "violation", "rule_index": "unrevealed", "candidate_ref": "s1", "quote": SPOILER, "prior_ref": ""},
    ]))
    with pytest.raises(NumericV2EvaluatorError):
        await _review(engine, session, body, None, None, single_pass=True)
