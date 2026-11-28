"""Regression guards for facade late-binding and logger routing across split Theater Numeric v2 modules."""

from __future__ import annotations

import inspect
import typing

import services.theater._numeric_v2_actor_prompts as actor_prompts
import services.theater._numeric_v2_evaluator_context as evaluator_context
import services.theater._numeric_v2_workflow_guards as workflow_guards
import services.theater.numeric_v2_actor as actor_facade
import services.theater.numeric_v2_evaluator as evaluator_facade
import services.theater.numeric_v2_workflow as workflow_facade
import services.theater_workshop.sdk.generation._numeric_v2_validation as generation_validation
import services.theater_workshop.sdk.generation.numeric_v2 as generation_facade


def test_split_theater_facades_preserve_logger_names_and_object_identity() -> None:
    """Keep facade logger names and re-exported helper identities stable after structural splits."""
    assert actor_facade.logger.name == "services.theater.numeric_v2_actor"
    assert evaluator_facade.logger.name == "services.theater.numeric_v2_evaluator"
    assert workflow_facade.logger.name == "services.theater.numeric_v2_workflow"

    assert evaluator_facade._current_scene_context is evaluator_context._current_scene_context
    assert actor_facade._system_prompt is actor_prompts._system_prompt
    assert workflow_facade._prefilter_suggestion_candidates is workflow_guards._prefilter_suggestion_candidates
    assert generation_facade._validate_idea_outline is generation_validation._validate_idea_outline


def test_split_theater_facade_monkeypatches_reach_extracted_submodules(monkeypatch) -> None:
    """Verify monkeypatching facade symbols reaches extracted Theater helper modules."""
    captured_logs: list[tuple[object, ...]] = []
    monkeypatch.setattr(workflow_facade.logger, "info", lambda *args: captured_logs.append(args))
    workflow_facade._log_workflow_timing(
        "session-split-guard",
        1,
        {"timings_ms": {"total_wall": 1.0}, "latency": {"total_wall_ms": 1.0}},
    )
    assert len(captured_logs) == 1

    monkeypatch.setattr(
        actor_facade,
        "NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION",
        "__SPLIT_GUARD_OWNERSHIP__",
    )
    prompt = actor_facade._system_prompt(
        catgirl_name="Yui",
        phase="transition_compact",
        entry_part="response",
    )
    assert "__SPLIT_GUARD_OWNERSHIP__" in prompt

    token_inputs: list[str] = []
    monkeypatch.setattr(
        evaluator_facade,
        "count_tokens",
        lambda text: token_inputs.append(str(text)) or len(str(text)),
    )
    evaluator_facade._pack_fact_evidence_refs(
        {"player_input": "hello"},
        (),
        human_prefix="",
        system_tokens=0,
        max_tokens=100,
    )
    assert token_inputs

    try:
        generation_facade._require_branch_originals("abc", [(0, 3)], {(0, 3): 0}, "author_intent.direction")
    except generation_facade.NumericV2GenerationError as err:
        assert err.code == "invalid_model_json"
    else:
        raise AssertionError("expected NumericV2GenerationError from extracted workshop validator")


def test_split_theater_facade_functions_resolve_runtime_type_hints() -> None:
    """Ensure typing.get_type_hints succeeds on every function exported by the 4 split facades."""
    for facade in (evaluator_facade, actor_facade, workflow_facade, generation_facade):
        resolved = 0
        for name, obj in vars(facade).items():
            if inspect.isfunction(obj):
                hints = typing.get_type_hints(obj)
                assert isinstance(hints, dict), f"{facade.__name__}.{name}"
                resolved += 1
        assert resolved > 0, facade.__name__
