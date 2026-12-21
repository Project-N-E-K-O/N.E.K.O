"""Quality review keeps author fact evidence without widening edits or provider budgets."""
from copy import deepcopy
import json

import pytest

from services.theater_workshop.host import NekoWorkshopModel
from services.theater_workshop.sdk import WorkshopError
from services.theater_workshop.sdk.generation.facts import bind_contract_targets, build_contract_targets, build_fact_sources, validate_fact_review
from services.theater_workshop.sdk.generation.quality import NumericV2QualityAssessor
from services.theater_workshop.sdk.generation.repair import classify_repair
from .test_numeric_v2_generation import _generation_setup, _quality_story_context, _fact_review_payload


def _story_with_npc_result():
    story, authoring = _quality_story_context()
    key = "scene:mainline_01:station_passed"
    story["fact_contract"]["facts"][key] = {
        "value_type": "bool", "visibility": "public",
        "description": "管事已经核验文书并公开准许通行；玩家请求和同伴佐证不算放行。",
    }
    story["nodes"][0]["completion_contract"] = {"all": [{"key": key, "equals": True}]}
    return story, authoring, key


def test_completion_requirements_cover_branches_and_endings_without_gaining_edit_permission():
    story, authoring, _ = _story_with_npc_result()
    branch = deepcopy(story["nodes"][0])
    branch.update(id="branch", type="scene", route_gates=[])
    branch["completion_contract"] = {"all": [{"fixed_narration_id": "letter"}]}
    story["nodes"].append(branch)
    before = deepcopy(story)
    context = NumericV2QualityAssessor._assessment_context(story, {}, authoring)
    projected = [*context["mainline"], *context["endings"],
                 *(node for row in context["branches"] for node in row["nodes"])]
    source = {node["id"]: node for node in story["nodes"]}
    for node in projected:
        assert node["completion_contract"] == source[node["id"]].get("completion_contract", {})
    issue = {"target_node_ids": ["mainline_01"], "repair_scope": "text",
             "repair_targets": [{"node_id": "mainline_01", "field": "/completion_contract"}]}
    assert classify_repair(context, issue)["repairable"] is False
    context["mainline"][0]["completion_contract"]["all"].clear()
    context["fact_contract"]["facts"].clear()
    assert story == before


def test_fact_definition_quotes_resolve_to_original_contract_fields():
    story, authoring, key = _story_with_npc_result()
    context = NumericV2QualityAssessor._assessment_context(story, {}, authoring)
    marked, sources = build_fact_sources(context)
    definition = marked["fact_contract"]["facts"][key]
    assert definition["value_type"]["text"] == "bool"
    assert definition["visibility"]["text"] == "public"
    assert marked["mainline"][0]["completion_contract"]["all"][0]["equals"] is True
    node_ids = NumericV2QualityAssessor._context_node_ids(context)
    refs = [definition["description"]["ref"], marked["mainline"][0]["opening_scene"]["ref"]]
    targets = build_contract_targets(context, node_ids)
    for target in targets:
        target["definition_ref"] = next(ref for ref, source in sources.items()
                                        if source["path"] == target["definition_path"])
    bind_contract_targets(targets, sources)
    payload = _fact_review_payload({"checked_node_ids": sorted(node_ids), "contract_targets": targets, "story_outline": marked}, [{
        "category": "sequence", "severity": "major", "target_node_ids": ["mainline_01"],
        "problem": "开场结果与完成事实主体不一致。", "modification_plan": "对齐公开交付主体。",
        "expected_result": "按当前完成定义交付。", "preserve": [],
        "repair_scope": "text", "repair_targets": [{"node_id": "mainline_01", "field": "/opening_scene"}],
        "evidence_refs": refs,
    }])
    review = validate_fact_review(context, payload, node_ids, evidence_sources=sources)
    assert review["issues"][0]["evidence"] == [
        {"path": f"/fact_contract/facts/{key}/description",
         "quote": story["fact_contract"]["facts"][key]["description"]},
        {"path": "/mainline/0/opening_scene", "quote": story["nodes"][0]["story_beat"]["opening_scene"]},
    ]


def test_expanded_fact_contract_is_counted_before_quality_provider_call(monkeypatch):
    from utils import llm_client
    from utils.tokenize import count_tokens

    story, authoring, key = _story_with_npc_result()
    requests = []
    def capture(messages, **options):
        requests.append(deepcopy(messages))
        raise RuntimeError("captured_quality_input")
    with pytest.raises(RuntimeError, match="captured_quality_input"):
        NumericV2QualityAssessor(capture).assess(story=story, setup=_generation_setup(), authoring=authoring)
    budget = count_tokens(json.dumps(requests[0], ensure_ascii=False)) + 1
    story["fact_contract"]["facts"][key]["description"] += "必须在可见旁白中交付管事核验的实际结果。" * 200
    before = deepcopy(story)
    def unexpected_client(**options):
        pytest.fail("over-budget fact evidence must not reach a provider")
    monkeypatch.setattr(llm_client, "create_chat_llm", unexpected_client)
    model = NekoWorkshopModel({"model": "selected-model", "api_key": "test-key",
                              "base_url": "https://example.invalid/v1", "max_input_tokens": budget})
    with pytest.raises(WorkshopError, match="workshop_model_input_budget_exceeded"):
        NumericV2QualityAssessor(model).assess(story=story, setup=_generation_setup(), authoring=authoring)
    assert story == before


# ---------------------------------------------------------------------------
# Merged from test_fact_format_correction_context.py
# ---------------------------------------------------------------------------

# A factual format correction receives complete input and precise constraints, never clipped JSON.

from tests.utils.theater_prompt import prompt_payload
from copy import deepcopy
import json
from services.theater_workshop.sdk.generation.quality import NumericV2QualityAssessor
from .test_numeric_v2_generation import _quality_story_context,_generation_setup,_quality_reply,_quality_payload,_fact_review_payload


def test_fact_correction_omits_clipped_assistant_and_locates_the_bad_subject():
    story,authoring=_quality_story_context()
    fallback=_quality_reply(_quality_payload())
    corrected=[]
    def reply(messages,**options):
        request=prompt_payload(messages[1]['content']);op=options['operation']
        if op=='numeric_v2_fact_review' and request['audit_task']['id']=='node:mainline_01':
            payload=_fact_review_payload(request)
            check=next(c for c in payload['contract_checks'] if 'ownership_checks' in c)
            row=check['ownership_checks'][0]
            row.update(subject='原句没有的主体',owner='catgirl',kind='new_action')
            return json.dumps(payload,ensure_ascii=False)
        if op=='numeric_v2_fact_review_format_repair':
            assert [m['role'] for m in messages]==['system','user','user']
            detail=prompt_payload(messages[-1]['content'])
            assert 'target_id=mainline_01:entry:opening' in detail['validation_error']
            assert 'unit_id=u0' in detail['validation_error'] and 'field=subject' in detail['validation_error']
            assert detail['required_target_ids']==[t['id'] for t in request['contract_targets']]
            assert detail['required_issues']==[]
            assert '省略' in detail['instruction']
            corrected.append(detail)
            return json.dumps(_fact_review_payload(request),ensure_ascii=False)
        return fallback(messages,**options)
    before=deepcopy(story)
    NumericV2QualityAssessor(reply).assess(story=story,setup=_generation_setup(),authoring=authoring)
    assert len(corrected)==1 and story==before


# ---------------------------------------------------------------------------
# Merged from test_fact_repair_location_recovery.py
# ---------------------------------------------------------------------------

# A bad location neither erases factual evidence nor authorizes guessed edits.

from tests.utils.theater_prompt import prompt_payload
from copy import deepcopy
import json

import pytest

from services.theater_workshop.sdk.generation.quality import NumericV2QualityAssessor, QualityAssessmentError
from .test_numeric_v2_generation import _quality_story_context, _generation_setup, _quality_reply, _quality_payload, _fact_review_payload
from .test_numeric_v2_evidence import review_payload


@pytest.mark.parametrize("repair", ["valid", "unresolved", "drop", "malformed"])
def test_invalid_fact_location_gets_one_reselection_without_losing_the_issue(repair):
    story, authoring = _quality_story_context()
    before = deepcopy(story)
    fallback = _quality_reply(_quality_payload())
    corrections = []
    first = None

    def reply(messages, **options):
        nonlocal first
        op = options["operation"]
        data = prompt_payload(messages[1]["content"])
        if op == "numeric_v2_fact_review" and data["audit_task"]["id"] == "node:mainline_01":
            node = data["story_outline"]["mainline"][0]
            first = _fact_review_payload(data, [{
                "category": "sequence", "severity": "major", "target_node_ids": [node["id"]],
                "problem": "登记结果与完成条件承接不一致。", "modification_plan": "核对完成条件所需的实际结果。",
                "expected_result": "完成条件与已保证的结果一致。", "preserve": ["保留正确开场。"],
                "repair_scope": "structure", "repair_targets": [{"node_id": node["id"],
                    "field": "/outgoing_routes/0/completion_contract/all"}],
                "evidence_refs": [data["contract_targets"][0]["definition_ref"], node["opening_scene"]["ref"]],
            }])
            return json.dumps(first)
        if op == "numeric_v2_fact_review_format_repair":
            correction = prompt_payload(messages[-1]["content"])
            assert "invalid_fact_repair_target" in correction["validation_error"]
            assert "/completion_contract" in data["repair_target_catalog"]["mainline_01"]
            assert "/outgoing_routes/0/completion_contract/all" not in data["repair_target_catalog"]["mainline_01"]
            corrections.append(correction)
            result = deepcopy(first)
            if repair == "valid": result["issues"][0]["repair_targets"][0]["field"] = "/completion_contract"
            elif repair == "drop": result["issues"] = []
            elif repair == "malformed": result["issues"] = {"unexpected":"object"}
            return json.dumps(result)
        if op == "numeric_v2_fact_evidence_review":
            return json.dumps(review_payload(data["proposed_issues"], "supported"))
        return fallback(messages, **options)

    assessor = NumericV2QualityAssessor(reply)
    if repair in {"drop", "malformed"}:
        with pytest.raises(QualityAssessmentError):
            assessor.assess(story=story, setup=_generation_setup(), authoring=authoring)
    else:
        report = assessor.assess(story=story, setup=_generation_setup(), authoring=authoring)
        issue, = report["issues"]
        assert issue["problem"] == first["issues"][0]["problem"]
        assert issue["repairable"] is False
        assert issue["evidence_review"]["verdict"] == "supported"
        assert report["passed"] is False
    assert len(corrections) == 1
    assert story == before


# ---------------------------------------------------------------------------
# Merged from test_contract_report_freshness.py
# ---------------------------------------------------------------------------

# Old or incomplete contract coverage must be reassessed before applying repairs.

from copy import deepcopy
import json

import pytest

from services.theater_workshop.sdk.generation.quality import NumericV2QualityAssessor, QualityAssessmentError
from .test_numeric_v2_generation import _generation_setup, _quality_payload, _quality_story_context, _reviewed_fixture


def _fixture():
    story, authoring = _quality_story_context()
    assessor = NumericV2QualityAssessor()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension="plot", target_node_id="mainline_01")
    payload["issues"][0]["repair_targets"] = [{"node_id": "mainline_01", "field": "/character_state/catgirl"}]
    report = _reviewed_fixture(assessor._validated_assessment(context, payload), context)
    return story, authoring, assessor, report


@pytest.mark.parametrize("case", ["missing", "partial", "duplicate", "wrong_kind", "wrong_path", "foreign", "malformed", "missing_matrix"])
def test_incomplete_contract_report_cannot_reach_repair_model(case):
    story, authoring, assessor, report = _fixture()
    checks = report["contract_check"]["checks"]
    if case == "missing":
        del report["contract_check"]
    elif case == "partial":
        checks.pop()
    elif case == "duplicate":
        checks[-1] = deepcopy(checks[0])
    elif case == "wrong_kind":
        checks[0]["kind"] = "other"
    elif case == "wrong_path":
        checks[0]["definition_path"] = "/mainline/0/summary"
    elif case == "foreign":
        checks[0]["target_id"] = "unreviewed-node:completion:0"
    elif case == "missing_matrix":
        next(check for check in checks if check.get("kind") == "entry_ownership").pop("ownership_checks")
    else:
        checks[0]["kind"] = {"unexpected": "object"}
    before = deepcopy((story, authoring, report))
    assessor.call_llm = lambda *_args, **_kwargs: pytest.fail("Incomplete review reached the repair model")
    with pytest.raises(QualityAssessmentError) as caught:
        assessor.optimize_node(story=story, setup=_generation_setup(), authoring=authoring,
                               assessment=report, node_id="mainline_01")
    assert caught.value.code == "quality_reassessment_required"
    assert (story, authoring, report) == before


def test_complete_contract_report_allows_existing_single_repair():
    story, authoring, assessor, report = _fixture()
    calls = []

    def reply(_messages, **options):
        calls.append(options["operation"])
        return json.dumps({"node_updates": [{"node_id": "mainline_01", "story_beat": {
            "character_state": {"catgirl_state": "女主双手空着，旧信已经放在柜台上。"},
        }}]}, ensure_ascii=False)

    assessor.call_llm = reply
    result = assessor.optimize_node(story=story, setup=_generation_setup(), authoring=authoring,
                                    assessment=report, node_id="mainline_01")
    assert calls == ["numeric_v2_quality_single_node_optimization"]
    assert result["nodes"][1:] == story["nodes"][1:]
