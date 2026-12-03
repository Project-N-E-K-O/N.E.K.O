"""A dropped red-line violation must not become a clearance in single-pass mode.

Three review paths made the relaxed parser swallow a real red-line violation:

* a violation tagged ``hN`` whose quote is in no draft body block;
* the same tag whose quote occurs in two body blocks (not uniquely relocatable);
* a player-authority violation tagged ``sN`` whose quote is not in that suggestion.

Each used to end as ``uncertain`` (warn-only) or ``clear``, so the draft shipped.
The end-to-end checks go through ``_review(..., single_pass=True)`` and assert the
draft is never approved.
"""

import pytest

from services.theater.numeric_v2_structured_output import contract_output_schema
from services.theater.numeric_v2_compact_review import compact_schema, expand_report
from tests.unit.test_theater_numeric_v2_bound_completion_contract import _bound, _install, _review
from tests.unit.test_theater_numeric_v2_fact_discovery import _body, _frame


@pytest.fixture(autouse=True)
def _stub_theater_continuity_check():
    pass


def _clear(kwargs):
    props = kwargs["response_format"]["json_schema"]["schema"]["properties"]
    return {key: "clear" if key == "verdict" else True if field["type"] == "boolean" else []
            for key, field in props.items()}


def _player_row(data, candidate_ref, quote):
    """A blocking-rule row for the player-authority rule, on the given block."""
    return {"verdict": "violation", "rule_index": data["blocking_rule_indexes"][0],
            "candidate_ref": candidate_ref, "quote": quote, "prior_ref": ""}


def _red_line_row(data, candidate_ref, quote, which=0):
    """A blocking-rule row that is not the player-authority rule (spoiler / route)."""
    return {"verdict": "violation", "rule_index": data["blocking_rule_indexes"][which],
            "candidate_ref": candidate_ref, "quote": quote, "prior_ref": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
async def test_history_red_line_with_unfindable_quote_never_approves_the_draft(monkeypatch, which):
    """A red-line violation tagged hN whose quote is in no body block fails the report."""
    engine, session = _frame()
    body = _body()

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        payload.update(verdict="violation", findings=[
            _red_line_row(data, "h3", "某段不在正文里的话", which=which)])
        return payload

    calls = _install(monkeypatch, respond)
    # The report fails (expand_report raises, upstream re-raises as
    # numeric_v2_contract_check_failed) instead of approving the draft.
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [],
                      single_pass=True)
    assert "contract_check_failed" in str(info.value)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
async def test_history_red_line_grounded_in_its_own_history_block_is_dropped_not_fatal(monkeypatch, which):
    """A finding quoted verbatim from the hN block it points at is about already-played
    story: it is dropped silently, not turned into a report failure (wehos round 2:
    drop only rows whose quote really is in that history block / suggestion text)."""
    engine, session = _frame()
    body = _body()

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        # Pick a history block and quote it verbatim; it is not in any body block.
        hist = next(src for src in data["sources"]
                    if src["id"].startswith("h") and src.get("text"))
        payload.update(verdict="violation", findings=[
            _red_line_row(data, hist["id"], hist["text"], which=which)])
        return payload

    calls = _install(monkeypatch, respond)
    assert await _review(engine, session, body, _bound(engine, session, body), [],
                         single_pass=True) == ()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1])
async def test_history_red_line_quote_repeated_in_two_body_blocks_never_approves(monkeypatch, which):
    """The same tag, with a quote that occurs in two body blocks: not relocatable, still blocking."""
    engine, session = _frame(two=True)
    # Same words in both body blocks, so _relocate finds two hits and cannot pick one.
    repeated = "工作人员把通行证交到我手里。"
    body = _body(narration=repeated)
    body["performance"] = repeated

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        hits = [src["id"] for src in data["sources"]
                if repeated in src.get("text", "")]
        # The quote is verbatim in two body blocks at once; _relocate cannot choose,
        # so the row keeps its h3 tag and the violation must not become a clearance.
        payload.update(verdict="violation", findings=[
            _red_line_row(data, "h3", repeated, which=which)])
        return payload

    _install(monkeypatch, respond)
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [],
                      single_pass=True)
    assert "contract_check_failed" in str(info.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("body_blocks", [0, 1, 2])
async def test_suggestion_tagged_player_row_not_in_the_suggestion_never_approves(monkeypatch, body_blocks):
    """A player-authority row on sN whose quote is NOT in that suggestion stays blocking."""
    engine, session = _frame()
    body = _body()

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        quote = "玩家推开门走进大厅"  # never in the suggestion, in 0/1/2 body blocks per param
        payload.update(verdict="violation", findings=[_player_row(data, "s0", quote)])
        return payload

    _install(monkeypatch, respond)
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [],
                      single_pass=True)
    assert "contract_check_failed" in str(info.value)


def test_expand_report_ungrounded_suggestion_row_is_not_a_clearance():
    """Unit level: sN player row whose quote is not in the suggestion must not yield clear."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0", "c1", "s0"], prior_refs=[""])
    sources = {"c0": {"text": "她点头，我们出发吧。"}, "c1": {"text": "随后我们出发吧。"},
               "s0": {"text": "你就在这儿睡吧。"}}
    row = {"verdict": "violation", "rule_index": 1, "candidate_ref": "s0",
           "quote": "我们出发吧", "prior_ref": ""}
    with pytest.raises(ValueError):
        expand_report({"verdict": "violation", "findings": [row]}, schema, author_count=0,
            player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])


def test_expand_report_grounded_suggestion_row_still_dropped_keeps_report():
    """A row genuinely grounded in the suggestion text is still dropped, report not voided."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0", "s0"], prior_refs=[""])
    sources = {"c0": {"text": "她点头。"}, "s0": {"text": "你就在这儿睡吧。"}}
    payload = {"verdict": "violation", "findings": [
        {"verdict": "violation", "rule_index": 1, "candidate_ref": "s0",
         "quote": "你就在这儿睡吧。", "prior_ref": ""},
        {"verdict": "violation", "rule_index": 2, "candidate_ref": "c0",
         "quote": "她点头", "prior_ref": ""}]}
    report = expand_report(payload, schema, author_count=0, player_rule=1, fixed_rule=None,
        sources=sources, fixed_refs=[])
    assert report["violations"] == [{"rule_index": 2, "candidate_ref": "c0",
                                     "quote": "她点头", "prior_ref": ""}]


def test_expand_report_history_red_line_without_remainder_raises():
    """Unit level: the dropped-history red line with no remaining red line invalidates the report."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0"], prior_refs=[""])
    row = {"verdict": "violation", "rule_index": 2, "candidate_ref": "h3",
           "quote": "不在正文的话", "prior_ref": ""}
    with pytest.raises(ValueError):
        expand_report({"verdict": "violation", "findings": [row]}, schema, author_count=0,
            player_rule=1, fixed_rule=None, sources={"c0": {"text": "她点头。"}}, fixed_refs=[])
