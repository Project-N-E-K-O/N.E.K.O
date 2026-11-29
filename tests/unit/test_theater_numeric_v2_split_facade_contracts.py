"""Regression guards for facade late-binding and logger routing across split Theater Numeric v2 modules."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
import typing

import services.theater._numeric_v2_actor_context as actor_context
import services.theater._numeric_v2_actor_guards as actor_guards
import services.theater._numeric_v2_actor_prompts as actor_prompts
import services.theater._numeric_v2_actor_turn_messages as actor_turn_messages
import services.theater._numeric_v2_evaluator_context as evaluator_context
import services.theater._numeric_v2_evaluator_contracts as evaluator_contracts
import services.theater._numeric_v2_evaluator_judge as evaluator_judge
import services.theater._numeric_v2_evaluator_prompts as evaluator_prompts
import services.theater._numeric_v2_workflow_guards as workflow_guards
import services.theater._numeric_v2_workflow_recovery as workflow_recovery
import services.theater._numeric_v2_workflow_turn as workflow_turn
import services.theater.numeric_v2_actor as actor_facade
import services.theater.numeric_v2_evaluator as evaluator_facade
import services.theater.numeric_v2_workflow as workflow_facade
import services.theater_workshop.sdk.generation._numeric_v2_prompts as generation_prompts
import services.theater_workshop.sdk.generation._numeric_v2_validation as generation_validation
import services.theater_workshop.sdk.generation.numeric_v2 as generation_facade


_THEATER_MODULE_PREFIXES = ("services.theater.", "services.theater_workshop.")

_SPLIT_FACADE_SUBMODULES = {
    actor_facade: (actor_context, actor_guards, actor_prompts, actor_turn_messages),
    evaluator_facade: (evaluator_context, evaluator_contracts, evaluator_judge, evaluator_prompts),
    workflow_facade: (workflow_guards, workflow_recovery, workflow_turn),
    generation_facade: (generation_prompts, generation_validation),
}

# Explicit facade monkeypatch boundary for the 4 split modules:
# - Symbols listed below (plus facade-owned classes, constants, and extracted helpers)
#   are resolved lazily through the facade alias inside extracted submodules, so patching
#   them on the facade module reaches submodule call sites.
# - Upstream pure utilities imported via ``from ... import ...`` inside split submodules
#   (such as ``current_scene_records`` and ``prompt_data_block``) are NOT part of the
#   facade patch contract — each submodule holds its own import-time binding, so tests
#   overriding them must patch the consuming submodule directly (for example
#   ``_numeric_v2_actor_context.current_scene_records``), or promote the symbol into
#   ``_SUPPORTED_FACADE_PATCH_SYMBOLS`` and switch its reads to the facade alias
#   (``prompt_data_block`` / ``render_prompt_context`` must remain bare calls to satisfy
#   ``test_theater_prompt_watermark_policy.py``).
_SUPPORTED_FACADE_PATCH_SYMBOLS = {
    actor_facade: (
        "logger",
        "time",
        "create_chat_llm_async",
        "invoke_with_usage",
        "count_tokens",
        "set_call_type",
        "trace_event",
        "aload_theater_module_options",
        "optimized_turn_enabled",
        "numeric_v2_actor_budget",
        "NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION",
    ),
    evaluator_facade: (
        "logger",
        "create_chat_llm_async",
        "invoke_with_usage",
        "count_tokens",
        "set_call_type",
        "trace_event",
        "numeric_v2_actor_budget",
    ),
    workflow_facade: (
        "logger",
        "time",
        "aload_theater_module_options",
        "optimized_turn_enabled",
        "NumericV2Actor",
        "NumericV2MetricEvaluator",
        "_actor_completion_fact_candidates",
        "_adds_unconfirmed_prerequisite",
        "_pending_completion_facts",
        "_scene_delivery_plan",
        "_verified_body_issues",
        "_FIXED_ORIGINAL_CAUSE_RULE",
        "_parse_evaluation_output",
        "_committed_completion_evidence",
        "_committed_player_route_evidence",
    ),
    generation_facade: (
        "NumericV2GenerationError",
        "NumericV2Generator",
    ),
}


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

    monkeypatch.setattr(actor_facade, "optimized_turn_enabled", lambda: True)
    compact_turn_prompt = actor_facade._system_prompt(
        catgirl_name="Yui",
        phase="turn",
        entry_part="response",
    )
    monkeypatch.setattr(actor_facade, "optimized_turn_enabled", lambda: False)
    full_turn_prompt = actor_facade._system_prompt(
        catgirl_name="Yui",
        phase="turn",
        entry_part="response",
    )
    assert compact_turn_prompt != full_turn_prompt

    pending_calls: list[tuple[object, object]] = []
    monkeypatch.setattr(
        workflow_facade,
        "_pending_completion_facts",
        lambda engine, session: pending_calls.append((engine, session)) or [{"key": "k"}],
    )
    fake_session = SimpleNamespace(
        current_node_id="n1",
        status="active",
        revision=1,
        processed_client_turn_ids=(),
    )
    fake_runtime = SimpleNamespace(
        engine=SimpleNamespace(nodes={"n1": {"route_gates": ({"id": "r1"},)}}),
    )
    fake_current = SimpleNamespace(session=fake_session)
    fake_turn = SimpleNamespace(input_source="suggestion", base_revision=1, client_turn_id="t1")
    assert workflow_facade._receipt_acceptance_only(fake_runtime, fake_current, fake_turn, "r1") is False
    assert pending_calls == [(fake_runtime.engine, fake_session)]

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


def _executable_name_loads(tree: ast.Module) -> list[tuple[int, str]]:
    """Return (lineno, name) for bare Name loads outside type annotations and TYPE_CHECKING blocks."""
    annotation_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                *([args.vararg] if args.vararg else ()),
                *([args.kwarg] if args.kwarg else ()),
            ):
                if arg.annotation is not None:
                    annotation_nodes.update(id(sub) for sub in ast.walk(arg.annotation))
            if node.returns is not None:
                annotation_nodes.update(id(sub) for sub in ast.walk(node.returns))
        elif isinstance(node, ast.AnnAssign):
            annotation_nodes.update(id(sub) for sub in ast.walk(node.annotation))
        elif (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            annotation_nodes.update(id(sub) for sub in ast.walk(node))

    return [
        (node.lineno, node.id)
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and id(node) not in annotation_nodes
    ]


def test_split_theater_facade_patch_contract_avoids_submodule_snapshots() -> None:
    """Ensure every supported facade patch symbol stays late-bound in extracted submodules."""
    for facade, symbols in _SUPPORTED_FACADE_PATCH_SYMBOLS.items():
        supported = set(symbols)
        for symbol in symbols:
            assert hasattr(facade, symbol), f"{facade.__name__} missing contract symbol {symbol}"
        for submodule in _SPLIT_FACADE_SUBMODULES[facade]:
            source = Path(inspect.getfile(submodule)).read_bytes()
            tree = ast.parse(source)
            imported_supported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        local_name = alias.asname or alias.name
                        if local_name in supported:
                            imported_supported.add(local_name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        local_name = alias.asname or alias.name.split(".")[0]
                        if local_name in supported:
                            imported_supported.add(local_name)
            bypass_uses = [
                f"{submodule.__name__}:{lineno}:{name}"
                for lineno, name in _executable_name_loads(tree)
                if name in imported_supported
            ]
            assert not bypass_uses, (
                f"supported facade patch symbols were read directly instead of via facade alias: {bypass_uses}"
            )


def test_split_theater_facade_functions_resolve_runtime_type_hints() -> None:
    """Ensure typing.get_type_hints succeeds on every theater function across facades and submodules."""
    constant_only_submodules = {generation_prompts}
    all_modules = [
        *_SPLIT_FACADE_SUBMODULES.keys(),
        *(sub for subs in _SPLIT_FACADE_SUBMODULES.values() for sub in subs),
    ]
    for module in all_modules:
        resolved = 0
        for name, obj in vars(module).items():
            if not inspect.isfunction(obj):
                continue
            if not obj.__module__.startswith(_THEATER_MODULE_PREFIXES):
                continue
            hints = typing.get_type_hints(obj)
            assert isinstance(hints, dict), f"{module.__name__}.{name}"
            resolved += 1
        if module not in constant_only_submodules:
            assert resolved > 0, module.__name__

    turn_hints = typing.get_type_hints(workflow_turn._execute_numeric_v2_turn_impl)
    assert turn_hints["return"] is workflow_facade.NumericV2TurnWorkflowResult
