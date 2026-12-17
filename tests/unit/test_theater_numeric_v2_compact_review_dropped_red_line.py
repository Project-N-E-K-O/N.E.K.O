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

from services.theater import numeric_v2_evaluator as ev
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


_SUGGESTION_QUOTE = "推开门"
_BODY_WITH_QUOTE = {
    0: (None, None),
    1: ("你推开门，工作人员核对了通行证。", None),
    2: ("你推开门，工作人员核对了通行证。", "（看着你推开门）我在这里等候。"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("body_blocks", [0, 1, 2])
async def test_suggestion_tagged_player_row_not_in_the_suggestion_never_approves(monkeypatch, body_blocks):
    """A player-authority row on sN whose quote is NOT in that suggestion never ends in a clearance.

    The quote occurs in 0, 1 or 2 body blocks: with 0 or 2 hits it cannot be tied to one
    body block and the report fails; with exactly 1 hit it is relocated onto that block
    and blocks the draft as a player-authority violation.
    """
    engine, session = _frame()
    narration, performance = _BODY_WITH_QUOTE[body_blocks]
    body = _body(**({"narration": narration} if narration else {}))
    if performance:
        body["performance"] = performance
    body["suggested_inputs"] = ["留在原地"]
    seen = {}

    def respond(messages, data, kwargs):
        seen["hits"] = [src["id"] for src in data["sources"]
                        if src["id"].startswith("c") and _SUGGESTION_QUOTE in src.get("text", "")]
        payload = _clear(kwargs)
        payload.update(verdict="violation", findings=[_player_row(data, "s0", _SUGGESTION_QUOTE)])
        return payload

    _install(monkeypatch, respond)
    if body_blocks == 1:
        problems = await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
        assert ev._PLAYER_AUTHORITY_RULE in problems
    else:
        with pytest.raises(Exception) as info:
            await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
        assert "contract_check_failed" in str(info.value)
    assert len(seen["hits"]) == body_blocks


@pytest.mark.asyncio
async def test_history_red_line_with_a_remaining_author_violation_never_approves(monkeypatch):
    """wehos r4790978105 / CodeRabbit r4790076943: another (warn-only) violation row
    must not exempt an unresolved history red line from failing the report."""
    engine, session = _frame()
    body = _body()

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        payload.update(verdict="violation", findings=[
            _player_row(data, "h3", "某段不在正文里的话"),
            {"verdict": "violation", "rule_index": 0, "candidate_ref": "c2",
             "quote": "我在这里等候", "prior_ref": ""}])
        return payload

    _install(monkeypatch, respond)
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
    assert "contract_check_failed" in str(info.value)


@pytest.mark.asyncio
async def test_relocated_spoiler_row_with_an_author_plan_prior_never_approves(monkeypatch):
    """Codex r4792403873: a spoiler violation tagged with the wrong body block and an a0
    cause would be skipped downstream once relocated; it must not be relocated."""
    engine, session = _frame()
    body = _body()

    def respond(messages, data, kwargs):
        payload = _clear(kwargs)
        quote = "工作人员核对了通行证"
        assert quote in next(src["text"] for src in data["sources"] if src["id"] == "c0")
        payload.update(verdict="violation", findings=[
            {**_red_line_row(data, "c2", quote, which=1), "prior_ref": "a0"}])
        return payload

    _install(monkeypatch, respond)
    with pytest.raises(Exception) as info:
        await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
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


def _suggestion_schema():
    return compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0", "s0"], prior_refs=[""])


@pytest.mark.parametrize("quote", ["", "  "])
def test_expand_report_suggestion_row_with_an_empty_quote_is_not_dropped(quote):
    """wehos r4790977843 / CodeRabbit r4790162187: an empty quote is "in" every text."""
    sources = {"c0": {"text": "你推开门。"}, "s0": {"text": "留在原地"}}
    row = {"verdict": "violation", "rule_index": 1, "candidate_ref": "s0", "quote": quote, "prior_ref": ""}
    with pytest.raises(ValueError):
        expand_report({"verdict": "violation", "findings": [row]}, _suggestion_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])


def test_expand_report_suggestion_row_whose_quote_is_also_in_the_body_is_not_dropped():
    """The suggestion repeats a body action: the row may be about the body, so it is kept and fails."""
    sources = {"c0": {"text": "你跟她走到门口。"}, "s0": {"text": "跟她走到门口"}}
    row = {"verdict": "violation", "rule_index": 1, "candidate_ref": "s0", "quote": "跟她走到门口", "prior_ref": ""}
    with pytest.raises(ValueError):
        expand_report({"verdict": "violation", "findings": [row]}, _suggestion_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])


def test_expand_report_history_red_line_with_an_author_violation_raises():
    """Unit level of the end-to-end case: a remaining author violation does not exempt it."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=4, candidate_refs=["c0"], prior_refs=[""])
    payload = {"verdict": "violation", "findings": [
        {"verdict": "violation", "rule_index": 2, "candidate_ref": "h3", "quote": "不在正文的话", "prior_ref": ""},
        {"verdict": "violation", "rule_index": 0, "candidate_ref": "c0", "quote": "她点头", "prior_ref": ""}]}
    with pytest.raises(ValueError, match="compact_contract_invalid"):
        expand_report(payload, schema, author_count=2, player_rule=2, fixed_rule=None,
            sources={"c0": {"text": "她点头。"}}, fixed_refs=[])


def _relocation_schema():
    return compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=4, candidate_refs=["c0", "c1"], prior_refs=["", "a0", "d0"])


_RELOCATION_SOURCES = {"c0": {"text": "我们已经到了大厅。"}, "c1": {"text": "她点头。"},
                       "a0": {"text": "作者计划"}, "d0": {"text": "离场"}}


@pytest.mark.parametrize("prior", ["a0", "d0"])
def test_expand_report_generic_row_with_an_a_or_d_prior_is_not_relocated(prior):
    """Codex r4792403873: downstream skips a generic finding with an a…/d… cause."""
    row = {"verdict": "violation", "rule_index": 2, "candidate_ref": "c1", "quote": "已经到了大厅", "prior_ref": prior}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=_RELOCATION_SOURCES, fixed_refs=[], route_rule=3)


def test_expand_report_generic_row_without_a_prior_is_still_relocated():
    row = {"verdict": "violation", "rule_index": 2, "candidate_ref": "c1", "quote": "已经到了大厅", "prior_ref": ""}
    report = expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(), author_count=0,
        player_rule=1, fixed_rule=None, sources=_RELOCATION_SOURCES, fixed_refs=[], route_rule=3)
    assert report["violations"] == [{"rule_index": 2, "candidate_ref": "c0", "quote": "已经到了大厅", "prior_ref": ""}]


@pytest.mark.parametrize("tag", ["c1", "h3"])
def test_expand_report_route_row_is_relocated_only_with_the_d0_cause(tag):
    """CodeRabbit (review 6178197580): a relocated route row without d0 is skipped downstream."""
    def run(prior):
        row = {"verdict": "violation", "rule_index": 3, "candidate_ref": tag, "quote": "已经到了大厅", "prior_ref": prior}
        return expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=_RELOCATION_SOURCES, fixed_refs=[], route_rule=3)
    with pytest.raises(ValueError):
        run("")
    assert run("d0")["violations"] == [{"rule_index": 3, "candidate_ref": "c0", "quote": "已经到了大厅", "prior_ref": "d0"}]


def test_expand_report_ungrounded_uncertain_history_red_line_keeps_red_lines_unresolved():
    """wehos round 3: a dropped uncertain red-line row on h… is not a confirmed "none"."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0"], prior_refs=[""])
    sources = {"h3": {"text": "旧事"}, "c0": {"text": "她点头。"}}
    def run(quote):
        payload = {"verdict": "uncertain", "findings": [
            {"verdict": "uncertain", "rule_index": 1, "candidate_ref": "h3", "quote": quote, "prior_ref": ""},
            {"verdict": "uncertain", "rule_index": 2, "candidate_ref": "c0", "quote": "她点头", "prior_ref": ""}]}
        return expand_report(payload, schema, author_count=0, player_rule=1, fixed_rule=None,
            sources=sources, fixed_refs=[])
    assert run("不在任何块里")["player_authority"] == {"c0": "uncertain"}
    # Grounded in its own history block: really about already-played story.
    assert run("旧事")["player_authority"] == {"c0": "none"}


@pytest.mark.parametrize("prior", ["", "a0"])
def test_expand_report_cause_bound_rule_row_is_never_relocated(prior):
    """wehos round 6: repeated completion (c…/h… cause) and the next rule (a… cause in the
    same phase) are checked downstream beyond the pointer prefix; a mis-tagged row on
    them fails instead of being relocated and then skipped without a trace."""
    row = {"verdict": "violation", "rule_index": 2, "candidate_ref": "c1", "quote": "已经到了大厅", "prior_ref": prior}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=_RELOCATION_SOURCES, fixed_refs=[], route_rule=3,
            cause_bound_rules=(2,))


@pytest.mark.asyncio
async def test_single_pass_review_marks_the_cause_bound_rules(monkeypatch):
    """The evaluator passes exactly the repeated-completion rule and the one after it."""
    from services.theater import numeric_v2_compact_review as compact

    engine, session = _frame()
    body = _body()
    seen = []
    original = compact.expand_report

    def spy(*args, **kwargs):
        seen.append(kwargs.get("cause_bound_rules"))
        return original(*args, **kwargs)

    monkeypatch.setattr(compact, "expand_report", spy)
    rules = []

    def respond(messages, data, kwargs):
        rules.append(data)
        return _clear(kwargs)

    _install(monkeypatch, respond)
    await _review(engine, session, body, _bound(engine, session, body), [], single_pass=True)
    assert seen and all(isinstance(value, tuple) and len(value) == 2 for value in seen)
    first, second = seen[0]
    assert second == first + 1
    # The prompt lists the rules in index order: the marked pair is the repeated-completion
    # rule and the author-plan-timing rule right after it.
    text = {row["rule_index"]: row["text"] for row in rules[0]["author_boundaries"]}
    assert text[first] == ev._REPEAT_COMPLETION_RULE
    assert "暂不执行" in text[second]


@pytest.mark.parametrize("index", [-1, 4])
@pytest.mark.parametrize("ref, sources", [
    # An id that is not a draft block, quote in two body blocks: relocation cannot
    # choose, and an out-of-enum index must not pass as a droppable author row.
    ("p0", {"c0": {"text": "我们出发吧。"}, "c1": {"text": "那就我们出发吧。"}}),
    # A history row grounded in its own block: an out-of-enum index is not history.
    ("h3", {"c0": {"text": "她点头。"}, "c1": {"text": "门开着。"}, "h3": {"text": "我们出发吧。"}}),
])
def test_expand_report_row_with_an_out_of_enum_rule_index_fails(index, ref, sources):
    """Codex r4795420104: a rule_index outside the enum voids the report, never a clearance."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=4, candidate_refs=["c0", "c1"], prior_refs=[""])
    row = {"verdict": "violation", "rule_index": index, "candidate_ref": ref, "quote": "我们出发吧", "prior_ref": ""}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, schema, author_count=2,
            player_rule=2, fixed_rule=None, sources=sources, fixed_refs=[])


_REPRO_SOURCES = {"c0": {"text": "你点头答应了。"}, "c1": {"text": "然后你点头答应了。"}}


def _repro_schema():
    return compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0", "c1"], prior_refs=[""])


@pytest.mark.parametrize("quote", ["你点头答应了", "编造的引文"])
def test_wehos_round_7_repro_negative_index_row_fails_like_main(quote):
    """wehos round 7 (r4795420104): both inputs reported compact_contract_finding_invalid on main."""
    row = {"verdict": "violation", "rule_index": -1, "candidate_ref": "p0", "quote": quote, "prior_ref": ""}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, _repro_schema(), author_count=0,
            player_rule=1, fixed_rule=None, sources=_REPRO_SOURCES, fixed_refs=[])


@pytest.mark.parametrize("ref", ["p0", "d0"])
def test_author_row_on_a_non_draft_id_whose_quote_is_in_the_body_is_kept_and_fails(ref):
    """The quote is in two body blocks (cannot be relocated): it may be about the draft."""
    row = {"verdict": "violation", "rule_index": 0, "candidate_ref": ref, "quote": "你点头答应了", "prior_ref": ""}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, _repro_schema(), author_count=1,
            player_rule=1, fixed_rule=None, sources=_REPRO_SOURCES, fixed_refs=[])


@pytest.mark.parametrize("quote", ["离幕说明", ""])
def test_author_row_on_a_non_draft_id_with_a_quote_outside_the_body_is_still_dropped(quote):
    """The case the drop was added for: a valid author rule tagged d0, quote not in the draft."""
    row = {"verdict": "violation", "rule_index": 0, "candidate_ref": "d0", "quote": quote, "prior_ref": ""}
    report = expand_report({"verdict": "violation", "findings": [row]}, _repro_schema(), author_count=1,
        player_rule=1, fixed_rule=None, sources=_REPRO_SOURCES, fixed_refs=[])
    assert report["violations"] == []


def test_expand_report_cause_bound_rule_row_with_an_unknown_prior_fails():
    """wehos round 7: an unknown cause pointer (p0) on a cause-bound rule is not blanked."""
    row = {"verdict": "violation", "rule_index": 2, "candidate_ref": "c0", "quote": "已经到了大厅", "prior_ref": "p0"}
    kwargs = dict(author_count=0, player_rule=1, fixed_rule=None, sources=_RELOCATION_SOURCES,
                  fixed_refs=[], route_rule=3)
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(),
            cause_bound_rules=(2,), **kwargs)
    # Other generic rules still treat it as "no prior".
    report = expand_report({"verdict": "violation", "findings": [row]}, _relocation_schema(), **kwargs)
    assert report["violations"][0]["prior_ref"] == ""


@pytest.mark.parametrize("index", [[], {}, None, "0", True, 3])
@pytest.mark.parametrize("ref", ["c0", "h3", "s0"])
def test_expand_report_malformed_rule_index_fails_with_an_unknown_prior(index, ref):
    """A non-int / unhashable / out-of-range index never escapes as TypeError or a dropped row."""
    schema = compact_schema(contract_output_schema(grounded=True, check_player_authority=True),
        rule_count=3, candidate_refs=["c0", "s0"], prior_refs=[""])
    sources = {"c0": {"text": "她点头。"}, "s0": {"text": "我们出发吧"}, "h3": {"text": "我们出发吧。"}}
    quote = "她点头" if ref == "c0" else "我们出发吧"
    row = {"verdict": "violation", "rule_index": index, "candidate_ref": ref, "quote": quote, "prior_ref": "p0"}
    with pytest.raises(ValueError, match="compact_contract_finding_invalid"):
        expand_report({"verdict": "violation", "findings": [row]}, schema, author_count=0,
            player_rule=1, fixed_rule=None, sources=sources, fixed_refs=[])
