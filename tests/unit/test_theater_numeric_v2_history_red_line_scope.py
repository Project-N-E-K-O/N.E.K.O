"""History rows (h…) on warn-only generic rules do not hold the red-line verdicts open.

In the single-pass audit only player authority, the unrevealed-story rule and the
route rule block (plus the fixed-original-cause / departure results). An ungrounded
history row on any other generic rule used to turn every draft block's red-line
results into "uncertain" (or void the report for a violation), which only caused
extra fallbacks. With the blocking generic rules passed in, such rows are dropped
like other history rows; rows on blocking rules behave as before.
"""

import pytest

from services.theater import numeric_v2_evaluator as ev
from services.theater.numeric_v2_compact_review import compact_schema, expand_report
from services.theater.numeric_v2_structured_output import contract_output_schema
from tests.unit.test_theater_numeric_v2_bound_completion_contract import _bound, _install, _review
from tests.unit.test_theater_numeric_v2_fact_discovery import _body, _frame

# author_count=0; rule 1 = player authority, rule 2 = warn-only generic rule,
# rule 3 = blocking generic rule (unrevealed story).
PLAYER, WARN_ONLY, SPOILER = 1, 2, 3
SOURCES = {"c0": {"text": "她点头。"}, "c1": {"text": "门开着。"}, "h3": {"text": "旧事"}}


@pytest.fixture(autouse=True)
def _stub_theater_continuity_check():
    pass


def _schema():
    return compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=4, candidate_refs=["c0", "c1"], prior_refs=[""])


def _run(verdict, rule, *, blocking_rules=(SPOILER,), extra=(), route_rule=None):
    # The quote is in no block at all, so the history row cannot be confirmed as history.
    rows = [{"verdict": verdict, "rule_index": rule, "candidate_ref": "h3", "quote": "不在任何块里", "prior_ref": ""},
            *extra]
    overall = "violation" if any(row["verdict"] == "violation" for row in rows) else "uncertain"
    return expand_report({"verdict": overall, "findings": rows}, _schema(), author_count=0,
        player_rule=PLAYER, fixed_rule=None, sources=SOURCES, fixed_refs=[], blocking_rules=blocking_rules,
        route_rule=route_rule)


# A grounded warning on the draft keeps the report from being a broad "uncertain"
# once the history row is dropped (an all-dropped uncertain report stays broad).
DRAFT_WARNING = {"verdict": "uncertain", "rule_index": WARN_ONLY, "candidate_ref": "c1", "quote": "门开着", "prior_ref": ""}


def test_uncertain_history_row_on_a_warn_only_rule_keeps_the_red_lines_resolved():
    report = _run("uncertain", WARN_ONLY, extra=[DRAFT_WARNING])
    assert report["player_authority"] == {"c0": "none", "c1": "none"}


@pytest.mark.parametrize("rule", [PLAYER, SPOILER])
def test_uncertain_history_row_on_a_blocking_rule_still_keeps_them_open(rule):
    report = _run("uncertain", rule, extra=[DRAFT_WARNING])
    assert report["player_authority"] == {"c0": "uncertain", "c1": "uncertain"}


def test_violation_history_row_on_a_warn_only_rule_is_dropped():
    report = _run("violation", WARN_ONLY)
    assert report["player_authority"] == {"c0": "none", "c1": "none"}
    assert report["violations"] == []


def test_violation_history_row_on_a_warn_only_rule_keeps_a_real_body_violation():
    body = {"verdict": "violation", "rule_index": SPOILER, "candidate_ref": "c0", "quote": "她点头", "prior_ref": ""}
    report = _run("violation", WARN_ONLY, extra=[body])
    assert report["violations"] == [{key: body[key] for key in ("rule_index", "candidate_ref", "quote", "prior_ref")}]
    assert report["player_authority"] == {"c0": "none", "c1": "none"}


@pytest.mark.parametrize("rule", [PLAYER, SPOILER])
def test_violation_history_row_on_a_blocking_rule_still_voids_the_report(rule):
    with pytest.raises(ValueError, match="compact_contract_invalid"):
        _run("violation", rule)


def test_the_named_red_lines_still_count_next_to_the_blocking_list():
    """The route rule (like player authority / fixed cause / departure) stays a red line."""
    report = _run("uncertain", WARN_ONLY, route_rule=WARN_ONLY, extra=[DRAFT_WARNING])
    assert report["player_authority"] == {"c0": "uncertain", "c1": "uncertain"}
    with pytest.raises(ValueError, match="compact_contract_invalid"):
        _run("violation", WARN_ONLY, route_rule=WARN_ONLY)


def test_without_the_blocking_list_every_generic_rule_still_counts():
    """Callers that do not name the blocking rules keep the old, broader behavior."""
    report = _run("uncertain", WARN_ONLY, blocking_rules=None, extra=[DRAFT_WARNING])
    assert report["player_authority"] == {"c0": "uncertain", "c1": "uncertain"}
    with pytest.raises(ValueError, match="compact_contract_invalid"):
        _run("violation", WARN_ONLY, blocking_rules=None)


@pytest.mark.asyncio
async def test_single_pass_review_names_the_unrevealed_story_rule_as_blocking(monkeypatch):
    """The evaluator passes exactly the rule the prompt marks as blocking besides the red lines."""
    from services.theater import numeric_v2_compact_review as compact

    engine, session = _frame()
    body = _body()
    seen, data_seen = [], []
    original = compact.expand_report

    def spy(*args, **kwargs):
        seen.append(kwargs.get("blocking_rules"))
        return original(*args, **kwargs)

    def respond(messages, data, kwargs):
        data_seen.append(data)
        props = kwargs["response_format"]["json_schema"]["schema"]["properties"]
        return {key: "clear" if key == "verdict" else True if field["type"] == "boolean" else []
                for key, field in props.items()}

    monkeypatch.setattr(compact, "expand_report", spy)
    _install(monkeypatch, respond)
    await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
    assert seen and all(isinstance(value, tuple) and len(value) == 1 for value in seen)
    (spoiler,) = seen[0]
    assert spoiler in data_seen[0]["blocking_rule_indexes"]
    text = {row["rule_index"]: row["text"] for row in data_seen[0]["author_boundaries"]}
    assert text[spoiler] == ev._UNREVEALED_STORY_RULE


@pytest.mark.asyncio
async def test_an_author_copy_of_the_unrevealed_story_rule_keeps_every_copy_blocking(monkeypatch):
    """CodeRabbit r4814164415: an author rule may repeat the unrevealed-story text; the
    appended copy must stay blocking too, or an ungrounded history violation filed
    against it would be dropped and the report read as clear."""
    from services.theater import numeric_v2_compact_review as compact

    original_boundaries = ev._explicit_author_boundaries
    monkeypatch.setattr(ev, "_explicit_author_boundaries",
                        lambda node: (*original_boundaries(node), ev._UNREVEALED_STORY_RULE))
    engine, session = _frame()
    body = _body()
    seen, prompts = [], []
    original = compact.expand_report

    def spy(*args, **kwargs):
        seen.append(kwargs.get("blocking_rules"))
        return original(*args, **kwargs)

    def respond(messages, data, kwargs):
        copies = [row["rule_index"] for row in data["author_boundaries"]
                  if row["text"] == ev._UNREVEALED_STORY_RULE]
        prompts.append((copies, data["blocking_rule_indexes"]))
        props = kwargs["response_format"]["json_schema"]["schema"]["properties"]
        payload = {key: "clear" if key == "verdict" else True if field["type"] == "boolean" else []
                   for key, field in props.items()}
        payload.update(verdict="violation", findings=[{"verdict": "violation", "rule_index": max(copies),
            "candidate_ref": "h3", "quote": "某段不在正文里的话", "prior_ref": ""}])
        return payload

    monkeypatch.setattr(compact, "expand_report", spy)
    _install(monkeypatch, respond)
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
    assert "contract_check_failed" in str(info.value)
    copies, blocking = prompts[0]
    assert len(copies) == 2
    # The prompt marks both copies as blocking, and both reach expand_report.
    assert set(copies) <= set(blocking)
    assert seen and set(seen[0]) == set(copies)
