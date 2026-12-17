"""Crop recovery shares the dialogue-recovery preconditions and owns no completion approval."""

from copy import deepcopy

import pytest

from services.theater import numeric_v2_options as options, numeric_v2_workflow as wf
from services.theater.numeric_v2_evaluator import (
    NumericV2EvaluationResult,
    NumericV2StoryEvidenceReview,
    _PLAYER_AUTHORITY_RULE,
)
from services.theater.numeric_v2_runtime import NumericV2Engine, NumericV2Runtime, TurnRequestV2
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding


KEY = "scene:start:verified"
ACTION = "（把材料推近）"
BANNED = "她已经把未公开的配方读完了。"
DRAFT = ACTION + BANNED + "请核对标签。"
COMPLETE = "标签写明了成分，材料性质已经核实。"
MESSAGE = "我在旁边等候，请继续说明眼前能确认的内容。"


async def _case(tmp_path):
    story = numeric_v2_story()
    story["intro"].update(background="双方在工作室核对眼前的材料。",
                          player_identity="林舟，到访者。", catgirl_identity="小岚，协助核对的同伴。")
    source = story["nodes"][0]
    source["story_beat"].update(summary="材料的关键性质仍未核实，角色可以回应当前问题。",
                                must_happen=["回应眼前问题。"], must_not_happen=["不得替玩家行动。"])
    story["fact_contract"] = {"facts": {KEY: {
        "value_type": "bool", "visibility": "public", "evidence_source": "performance",
        "description": "眼前材料的关键性质已经实际核实。"}}}
    source["completion_contract"] = {"all": [{"key": KEY, "equals": True}]}
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(session_id="crop-preconditions", catgirl_binding=_binding(),
        opening_performance={"performance": "材料在桌上，我们还没有确认它的性质。", "suggested_inputs": []})
    return runtime, current


def _install(monkeypatch, *, scene_complete=False, candidate_fact=False, recheck="clean"):
    """Drive the rejected draft, the crop recheck and completion binding through real workflow code."""
    body = {"performance": DRAFT, "scene_narration": COMPLETE, "suggested_inputs": ["继续听说明。"],
            "fact_candidates": [], "transition_offered": False}
    if candidate_fact:
        body["fact_candidates"] = [{"key": KEY, "value": True, "evidence_quote": COMPLETE}]
    calls = {"contract": []}

    async def module_options():
        return {**options.default_options(), "evaluator": True, "review": False,
                "review_contract": True, "review_delivery": True, "actor_retry": False}

    async def evaluate(self, **kwargs):
        return NumericV2EvaluationResult((), scene_complete)

    async def approve(self, **kwargs):
        return NumericV2StoryEvidenceReview()

    async def generate(self, **kwargs):
        return deepcopy(body)

    async def contract(self, **kwargs):
        candidate = deepcopy(kwargs["actor_performance"])
        bound = kwargs.get("bound_completion_batch")
        sink = kwargs.get("bound_completion_sink")
        calls["contract"].append({
            "performance": candidate["performance"],
            "scene_narration": candidate["scene_narration"],
            "bound": bound is not None and bool(getattr(bound, "claims", ())),
            "sink": sink is not None,
        })
        diagnostics = kwargs["diagnostics"]
        diagnostics.update(author_coverage_complete=True, player_authority_complete=True)
        if BANNED not in candidate["performance"]:
            # Every cropped recheck is a fresh audit; approval belongs only to the final body.
            if recheck == "clean":
                return ()
            return (_PLAYER_AUTHORITY_RULE,)
        blocks = wf.performance_content_blocks(candidate)
        index, block = next((index, block) for index, block in enumerate(blocks)
                            if block["type"] == "dialogue" and BANNED in block["text"])
        diagnostics["findings"] = [{
            "rule": _PLAYER_AUTHORITY_RULE, "quote": BANNED,
            "candidate": {"id": "c" + str(index), **block, "phase": "turn"},
            "prior": None, "rule_index": 0,
            "rule_origin": {"origin_node_id": "start", "origin_phase": "turn"},
        }]
        return (_PLAYER_AUTHORITY_RULE,)

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "review_story_evidence", approve)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "沉着、自然。")
    return calls, body


async def _execute(runtime, current):
    return await wf.execute_numeric_v2_turn(config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2("crop-preconditions", current.session.revision, MESSAGE),
        ensure_current_binding=lambda _: _binding())


@pytest.mark.asyncio
async def test_completed_scene_does_not_get_a_crop_recovery(tmp_path, monkeypatch):
    # Deleting the cited clause could still complete the scene while hiding the result
    # from the player; a completed scene therefore keeps the ordinary rejection path.
    runtime, current = await _case(tmp_path)
    calls, _ = _install(monkeypatch, scene_complete=True)
    result = await _execute(runtime, current)
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics.get("player_authority_crops") is None
    assert result.diagnostics.get("player_authority_crop_attempts") is None
    # The rejected draft is never rewritten into a cropped body.
    assert all(BANNED in row["performance"] for row in calls["contract"])


@pytest.mark.asyncio
async def test_draft_fact_candidates_block_the_crop_recovery(tmp_path, monkeypatch):
    # A cropped body drops its fact candidates; this turn must not trade candidate
    # evidence for an unaudited deletion, so the draft keeps the ordinary rejection.
    runtime, current = await _case(tmp_path)
    calls, _ = _install(monkeypatch, candidate_fact=True)
    result = await _execute(runtime, current)
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics.get("player_authority_crops") is None
    assert result.diagnostics.get("player_authority_crop_attempts") is None
    assert all(BANNED in row["performance"] for row in calls["contract"])


@pytest.mark.asyncio
async def test_cropped_recheck_never_collects_completion_approval(tmp_path, monkeypatch):
    # The cropped body is not the audited draft its completion evidence belonged to;
    # it must not bind, approve or record the target under its own fingerprint.
    runtime, current = await _case(tmp_path)
    calls, _ = _install(monkeypatch)
    result = await _execute(runtime, current)
    assert result.diagnostics.get("safe_delivery_fallback") is not True
    assert BANNED not in result.performance["performance"]
    assert result.diagnostics["player_authority_crops"] == 1
    assert result.diagnostics["player_authority_crop_attempts"] == 1
    # First audit binds the issued target; only the cropped recheck is cut out.
    assert calls["contract"][0]["bound"] is True and calls["contract"][0]["sink"] is True
    cropped = next(row for row in calls["contract"] if BANNED not in row["performance"])
    assert cropped["bound"] is False and cropped["sink"] is False
    assert result.diagnostics.get("source_completion_reviews_merged") is None
    assert KEY not in result.stored.session.story_state["facts"]


@pytest.mark.asyncio
async def test_failed_crop_recheck_reports_no_successful_crop(tmp_path, monkeypatch):
    # Attempt and success are distinct: a rejected cropped body is not a crop recovery.
    runtime, current = await _case(tmp_path)
    calls, _ = _install(monkeypatch, recheck="violation")
    result = await _execute(runtime, current)
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics["player_authority_crops"] == 0
    assert result.diagnostics["player_authority_crop_attempts"] == 1
    assert any(BANNED not in row["performance"] for row in calls["contract"])
    assert KEY not in result.stored.session.story_state["facts"]


def test_crop_that_empties_the_performance_falls_back_to_the_safe_pause():
    """The only cited overreach is the whole performance: cropping it would ship an
    empty draft. valid_mixed_performance_policy(allow_empty=False) therefore rejects it
    and the crop returns None, so the turn falls back to the safe pause. This locks in
    existing behaviour (it passes before and after the round-17 test-only change)."""
    from services.theater import numeric_v2_workflow as wf

    candidate = {"performance": "你推开了那扇门。", "scene_narration": "门边仍亮着灯。"}
    findings = [{"rule": wf._PLAYER_AUTHORITY_RULE, "quote": "你推开了那扇门。"}]
    assert wf._cited_player_authority_crop(
        candidate, findings, rules={wf._PLAYER_AUTHORITY_RULE}, dialogue_policy="required") is None
