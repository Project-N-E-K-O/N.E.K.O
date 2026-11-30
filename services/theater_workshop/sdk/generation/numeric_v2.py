"""Generate Numeric v2 story structure and finalize its deterministic contract."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Callable, Mapping

from services.theater.prompt_data import prompt_data_block
from ..model import ModelAgent, LLMCallFailure
from ..numeric_v2_analysis import entry_route_scope

from ..numeric_v2 import (
    NUMERIC_V2_CONTRACT_VERSION,
    NUMERIC_V2_MAX_FACT_KEYS,
    NUMERIC_V2_SCHEMA,
    _GOAL_DELIVERY_OUTPUTS,
    goals_to_package,
    acting_contract_to_package,
    has_dialogue_policy_conflict,
    final_dialogue_policy,
    valid_silent_choice,
    character_state_to_package,
    _is_actionable_player_exit,
    metrics_to_package,
    normalize_metric_drafts,
    scene_turn_budget,
    typed_completion_fact_count,
)

from .runtime_rules import (
    STORY_DESIGN_RULE, AUTHOR_KNOWLEDGE_RULE, COMPLETION_RESULT_RULE, EXIT_EXECUTION_RULE, GOAL_METADATA_RULE, PUBLIC_TEXT_RULE,
    ENTRY_ROUTE_SCOPE_RULE, SHARED_EXIT_SELECTION_RULE, TRANSITION_PHASE_RULE,
)
from ..numeric_v2_branch import (
    NumericV2BranchError, NumericV2BranchService, entry_prerequisite_conditions, validate_branch_fixed_narrations,
    validate_branch_original_budget,
)


# Re-export extracted prompt templates and outline/branch validators on the facade module.
from ._numeric_v2_prompts import (
    _FIXED_NARRATION_AUTHORING_RULE,
    _SCENE_PROCESS_AUTHORING_RULE,
    _SCENE_PROCESS_WITH_CONDITIONAL_NARRATIONS,
    _AUTHORING_RUNTIME_RULES,
    _MAINLINE_OUTPUT_CONTRACT,
    _MAINLINE_PROMPT,
    _MAINLINE_CONTINUATION_PROMPT,
    _PATH_TOKEN_RE,
    _MAINLINE_GENERATION_MAX_ATTEMPTS,
    _BRANCH_ENDING_MAX_OUTPUT_TOKENS,
    _RELATIONSHIP_STAGE_ORDER,
    _RELATIONSHIP_STAGE_LABELS,
    _RELATIONSHIP_ADDRESS_STATES,
    _RELATIONSHIP_ADDRESS_LABELS,
    _GOAL_DELIVERY_OWNERS,
    _GOAL_SOURCE_REFS,
    _GOAL_TIMINGS,
    _DIALOGUE_POLICIES,
    _ACTING_COGNITION_STATES,
    _ACTING_MEMORY_STATES,
    _ACTING_SELF_REFERENCE_MODES,
    _ACTING_PERSONA_SCOPES,
    _ACTING_DIALOGUE_POLICIES,
    _LOCAL_WRITING_RULES,
    _NODE_ENHANCEMENT_PROMPT,
    _BRANCH_ENDING_PROMPT,
    _BRANCH_REJOIN_EVIDENCE_RULES,
    _BRANCH_OPTIONAL_CONTINUITY_RULE,
    _BRANCH_PATH_PROMPT,
    _LENGTH_PRESETS,
    _SCENE_PACING_SOFT_LIMIT,
    _SCENE_PACING_HARD_LIMIT,
)
from ._numeric_v2_validation import (
    _validate_goal_runtime_fields,
    _validate_character_state_stage,
    _chapter_ordered_goals,
    _path_tokens,
    _value_at_path,
    _set_value_at_path,
    _continuation_paths,
    _outline_fact_budget_issues,
    _author_fact_target_issues,
    _author_exit_contract_issues,
    _public_opening_issues,
    _offer_pair_issues,
    _continuation_output_contract,
    _pacing_diagnostics_for_outline,
    _FIXED_NARRATION_FIELDS,
    _FIXED_NARRATION_MAX_ITEMS,
    _FIXED_NARRATION_PLACEHOLDER,
    _FIXED_NARRATION_ID,
    _fixed_narration_issues,
    _PROJECTED_PROMPT_FIELD_TOKENS,
    _projected_prompt_field_issues,
    _validate_idea_outline,
    _validate_node_enhancement,
    _fixed_narration_source_span,
    _marked_author_original_spans,
    _UNSUPPORTED_AUTHOR_TRIGGER,
    _CONDITIONAL_ORIGINAL,
    _author_condition_is_explicit,
    _require_entry_fixed_narrations,
    _label_environment_state,
    _explicit_original_chapter,
    _resolve_fixed_narration_sources,
    _fixed_narration_echo_issues,
    _marked_branch_originals,
    _require_marked_branch_budget,
    _require_branch_originals,
)


class NumericV2GenerationError(RuntimeError):
    """Report model or deterministic-contract failure without allowing callers to overwrite existing story drafts."""

    def __init__(
        self,
        code: str,
        *,
        issues: list[dict[str, Any]] | None = None,
        provider_details: dict[str, Any] | None = None,
        checkpoint: Mapping[str, Any] | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.issues = tuple(deepcopy(issues or []))
        self.provider_details = dict(provider_details or {})
        self.checkpoint = deepcopy(dict(checkpoint)) if isinstance(checkpoint, Mapping) else None
        self.attempts = max(int(attempts), 0)


class NumericV2Generator(ModelAgent):
    """Generate a mainline and one Normal ending, then project an editable map draft."""

    def __init__(self, model_call=None, *, token_counter: Callable[[str], int] | None = None) -> None:
        super().__init__("NEKO_Numeric_drama Generator", model_call)
        self._token_counter = token_counter

    def process(self, input_data: dict[str, Any]) -> dict[str, Any]:
        title = str(input_data.get("title") or "").strip()
        setup = input_data.get("setup")
        if not title or not isinstance(setup, Mapping):
            raise NumericV2GenerationError("generation_input_required")
        return self.generate(title=title, setup=setup, cast_names=input_data.get("cast_names"))["story"]

    def generate_staged(self, *, save_checkpoint=None, **kwargs):
        from .staged import generate_staged

        return generate_staged(self, save_checkpoint=save_checkpoint, **kwargs)

    def generate(
        self,
        *,
        title: str,
        setup: Mapping[str, Any],
        checkpoint: Mapping[str, Any] | None = None,
        cast_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Generate a complete initial candidate, then continue only failed validation paths within at most three model calls."""

        normalized_setup = deepcopy(dict(setup))
        normalized_idea = str(normalized_setup.get("brief") or "").strip()
        if len("".join(normalized_idea.split())) <= 30:
            raise NumericV2GenerationError("mainline_generation_input_too_short")
        length_preset = str(normalized_setup.get("length_preset") or "")
        if length_preset not in _LENGTH_PRESETS:
            raise NumericV2GenerationError("invalid_length_preset")
        minimum, maximum = _LENGTH_PRESETS[length_preset]
        saved_candidate = checkpoint.get("candidate") if isinstance(checkpoint, Mapping) else None
        candidate = deepcopy(dict(saved_candidate)) if isinstance(saved_candidate, Mapping) else None
        # Continuation binds original candidates' name snapshots, avoiding role changes across requests turning one outline into two casts.
        # Legacy checkpoints without snapshots retain original role slots; new requests alone use current caller names.
        if candidate is not None:
            cast_names = checkpoint.get("cast_names")
        if cast_names is not None:
            if not isinstance(cast_names, Mapping) or any(
                not isinstance(cast_names.get(field), str)
                or not cast_names[field].strip()
                or cast_names[field] != cast_names[field].strip()
                for field in ("player_name", "catgirl_name")
            ) or cast_names["player_name"] == cast_names["catgirl_name"]:
                raise NumericV2GenerationError("invalid_cast_names")
            cast_names = {field: cast_names[field] for field in ("player_name", "catgirl_name")}
        last_failure: LLMCallFailure | None = None
        attempts = 0

        while attempts < _MAINLINE_GENERATION_MAX_ATTEMPTS:
            if candidate is None:
                response = self._call_initial_outline(
                    cast_names=cast_names,
                    normalized_idea=normalized_idea,
                    length_preset=length_preset,
                    minimum=minimum,
                    maximum=maximum,
                )
                attempts += 1
                if isinstance(response, LLMCallFailure):
                    last_failure = response
                    continue
                if not isinstance(response, str):
                    continue
                parsed = self.parse_json_response(response)
                if not isinstance(parsed, dict) or parsed.get("parse_error"):
                    continue
                candidate = parsed

            issues = _validate_idea_outline(
                candidate,
                token_counter=self._token_counter,
                cast_names=cast_names,
                minimum=minimum,
                maximum=maximum,
                scene_expected_turns_target=8 if length_preset == "short" else None,
            )
            issues.extend(_outline_fact_budget_issues(candidate))
            if not issues:
                return self._generation_result(
                    cast_names=cast_names,
                    title=title,
                    normalized_idea=normalized_idea,
                    normalized_setup=normalized_setup,
                    candidate=candidate,
                )

            if attempts >= _MAINLINE_GENERATION_MAX_ATTEMPTS:
                break
            requested_paths = _continuation_paths(issues)
            try:
                response = self._call_outline_continuation(
                    cast_names=cast_names,
                    normalized_idea=normalized_idea,
                    length_preset=length_preset,
                    minimum=minimum,
                    maximum=maximum,
                    candidate=candidate,
                    issues=issues,
                    requested_paths=requested_paths,
                )
            except NumericV2GenerationError:
                raise
            except Exception as error:
                # A host refusal (e.g. an input budget) must not discard the
                # candidate: keep it in the checkpoint and preserve the code.
                code = getattr(error, "code", None)
                raise NumericV2GenerationError(
                    code if isinstance(code, str) and code else "generation_technical_failed",
                    issues=issues,
                    provider_details={"exception_type": type(error).__name__},
                    checkpoint={"candidate": candidate, "issues": issues,
                                **({"cast_names": dict(cast_names)} if cast_names is not None else {})},
                    attempts=attempts + 1,
                ) from error
            attempts += 1
            if isinstance(response, LLMCallFailure):
                last_failure = response
                continue
            if not isinstance(response, str):
                continue
            parsed = self.parse_json_response(response)
            replacements = parsed.get("replacements") if isinstance(parsed, dict) else None
            if not isinstance(replacements, Mapping):
                continue
            for path in requested_paths:
                if path in replacements:
                    _set_value_at_path(candidate, path, replacements[path])

        if candidate is not None:
            issues = _validate_idea_outline(
                candidate,
                token_counter=self._token_counter,
                cast_names=cast_names,
                minimum=minimum,
                maximum=maximum,
                scene_expected_turns_target=8 if length_preset == "short" else None,
            )
            issues.extend(_outline_fact_budget_issues(candidate))
            if not issues:
                return self._generation_result(
                    cast_names=cast_names,
                    title=title,
                    normalized_idea=normalized_idea,
                    normalized_setup=normalized_setup,
                    candidate=candidate,
                )
            raise NumericV2GenerationError(
                "invalid_mainline_generation",
                issues=issues,
                provider_details=(last_failure.diagnostic() if last_failure else None),
                checkpoint={"candidate": candidate, "issues": issues,
                            **({"cast_names": dict(cast_names)} if cast_names is not None else {})},
                attempts=attempts,
            )

        if last_failure is not None:
            raise NumericV2GenerationError(
                last_failure.error_code,
                provider_details=last_failure.diagnostic(),
                attempts=attempts,
            )
        raise NumericV2GenerationError("invalid_model_json", attempts=attempts)

    def _call_initial_outline(
        self,
        *,
        cast_names: Mapping[str, str] | None = None,
        normalized_idea: str,
        length_preset: str,
        minimum: int,
        maximum: int,
    ) -> str:
        return self.call_llm(
            [
                {"role": "system", "content": _MAINLINE_PROMPT},
                {
                    "role": "user",
                    "content": prompt_data_block("剧本工坊输入数据", {
                        "core_idea": normalized_idea,
                        **({"cast_names": dict(cast_names)} if cast_names is not None else {}),
                        "length": {
                            "preset": length_preset,
                            "mainline_chapter_min": minimum,
                            "mainline_chapter_max": maximum,
                            # Give models an adjustable act-level soft target, never a Runtime hard threshold.
                            "scene_expected_turns_target": 8,
                        },
                    }),
                },
            ],
            max_tokens=16000,
            max_retries=1,
            response_format={"type": "json_object"},
            thinking={"type": "disabled"},
            operation="numeric_v2_mainline_generation",
        )

    def _call_outline_continuation(
        self,
        *,
        cast_names: Mapping[str, str] | None = None,
        normalized_idea: str,
        length_preset: str,
        minimum: int,
        maximum: int,
        candidate: Mapping[str, Any],
        issues: list[dict[str, Any]],
        requested_paths: list[str],
    ) -> str:
        issue_by_path = {
            str(issue.get("path") or ""): issue
            for issue in issues
            if str(issue.get("path") or "")
        }
        model_input = {
            "core_idea": normalized_idea,
            **({"cast_names": dict(cast_names)} if cast_names is not None else {}),
            "length": {
                "preset": length_preset,
                "mainline_chapter_min": minimum,
                "mainline_chapter_max": maximum,
                "scene_expected_turns_target": 8 if length_preset == "short" else None,
            },
            "current_outline": candidate,
            "requested_paths": requested_paths,
            "requested_replacements": [
                {
                    "path": path,
                    "output_contract": _continuation_output_contract(path),
                    "issue": issue_by_path.get(path) or next(
                        (
                            issue
                            for issue_path, issue in issue_by_path.items()
                            if issue_path.startswith(f"{path}.") or issue_path.startswith(f"{path}[")
                        ),
                        {},
                    ),
                }
                for path in requested_paths
            ],
        }
        return self.call_llm(
            [
                {"role": "system", "content": _MAINLINE_CONTINUATION_PROMPT},
                {
                    "role": "user",
                    "content": prompt_data_block("剧本工坊输入数据", model_input),
                },
            ],
            max_tokens=16000 if "mainline_chapters" in requested_paths else 5000,
            max_retries=1,
            response_format={"type": "json_object"},
            thinking={"type": "disabled"},
            operation="numeric_v2_mainline_continuation",
        )

    def _generation_result(
        self,
        *,
        cast_names: Mapping[str, str] | None = None,
        title: str,
        normalized_idea: str,
        normalized_setup: Mapping[str, Any],
        candidate: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized_setup = deepcopy(dict(normalized_setup))
        candidate = deepcopy(dict(candidate))
        tone = list(dict.fromkeys(item.strip() for item in candidate["tone"]))
        normalized_setup["metrics"] = normalize_metric_drafts(
            list(normalized_setup.get("metrics") or [])
        )
        return {
            "story": self._project_story(
                cast_names=cast_names,
                title=title.strip(),
                original_idea=normalized_idea,
                setup=normalized_setup,
                outline=candidate,
                tone=tone,
            ),
            "setup_updates": {
                "relationship": candidate["relationship"].strip(),
                "tone": tone,
            },
            "mainline_node_ids": [
                f"mainline_{index + 1:02d}"
                for index in range(len(candidate["mainline_chapters"]))
            ],
            "key_props": self._project_key_props(candidate["key_props"]),
            "relationship_arc": self._project_relationship_arc(candidate["relationship_arc"]),
            "character_state_arc": self._project_character_state_arc(candidate["character_state_arc"]),
            # Pacing diagnostics are author metadata, excluded from Story Package and Runtime.
            "pacing_diagnostics": _pacing_diagnostics_for_outline(candidate),
        }

    def enhance_node(
        self,
        *,
        story: Mapping[str, Any],
        node_id: str,
        key_props: list[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Enhance one scene or ending, returning only story_beat fields eligible for AI updates."""

        story_data = deepcopy(dict(story))
        nodes = list(story_data.get("nodes") or [])
        node = next((item for item in nodes if item.get("id") == node_id), None)
        if not isinstance(node, Mapping):
            raise NumericV2GenerationError("node_not_found")
        node_type = str(node.get("type") or "")
        # First/ordinary acts share performance fields but retain start type and original graph rather than creating new nodes.
        if node_type not in {"start", "scene", "ending"}:
            raise NumericV2GenerationError("node_enhancement_type_unsupported")

        beat = dict(node.get("story_beat") or {})
        if node_type == "ending":
            ending = next(
                (item for item in story_data.get("endings") or [] if item.get("id") == node.get("ending_id")),
                {},
            )
            title = str(ending.get("title") or node.get("chapter") or "").strip()
            summary = str(ending.get("summary") or beat.get("summary") or "").strip()
        else:
            title = str(node.get("chapter") or "").strip()
            summary = str(beat.get("summary") or "").strip()
        if not title or not summary:
            raise NumericV2GenerationError(
                "node_enhancement_input_required",
                issues=[{"code": "required_text", "path": "author_input", "message": "请先填写节点标题和剧情摘要。"}],
            )

        reverse: dict[str, set[str]] = {}
        fixed_entry_incoming = False
        incoming_routes: list[dict[str, Any]] = []
        for source in nodes:
            for route in source.get("route_gates") or []:
                target = str(route.get("target_node_id") or "")
                reverse.setdefault(target, set()).add(str(source.get("id") or ""))
                if target == node_id and (route.get("transition_contract") or {}).get("fixed_entry_only") is True:
                    fixed_entry_incoming = True
                if target == node_id and source.get("id") != node_id:
                    incoming_routes.append({**deepcopy(route), "source_node_id": source.get("id")})
        ancestor_ids: set[str] = set()
        stack = list(reverse.get(node_id, set()))
        while stack:
            current = stack.pop()
            if not current or current == node_id or current in ancestor_ids:
                continue
            ancestor_ids.add(current)
            stack.extend(reverse.get(current, set()))
        visible_node_ids = {*ancestor_ids, node_id}
        incoming_source_ids = {route["source_node_id"] for route in incoming_routes}
        recent_source_ids = incoming_source_ids | {parent for source_id in incoming_source_ids
                                                  for parent in reverse.get(source_id, ())}

        def route_gate(route):
            return {key: deepcopy(route[key]) for key in ("id", "target_node_id", "priority", "conditions") if key in route}

        upstream_nodes = []
        for upstream in nodes:
            upstream_id = upstream.get("id")
            if upstream_id not in ancestor_ids:
                continue
            upstream_beat = dict(upstream.get("story_beat") or {})
            prior_routes = []
            for route in upstream.get("route_gates") or []:
                if str(route.get("target_node_id") or "") in ancestor_ids:
                    entry = route_gate(route)
                    contract = route.get("transition_contract") or {}
                    retained = {key: deepcopy(contract[key]) for key in (
                        "source_ids", "must_preserve", "fixed_entry_only", "accept_input_confirmation_only", "advance_on_completion",
                    ) if key in contract}
                    if retained:
                        entry["transition_contract"] = retained
                    prior_routes.append(entry)
            upstream_context = {
                "id": upstream_id,
                "type": upstream.get("type"),
                "title": upstream.get("chapter"),
                **({"summary": upstream_beat.get("summary")} if upstream_id in recent_source_ids else {}),
                "route_gates": prior_routes,
            }
            if upstream_id in incoming_source_ids:
                # Keep each immediate entry's exact evidence separate from the older route map.
                entry_narrations = [piece["text"] for piece in upstream_beat.get("fixed_narrations") or []
                                    if isinstance(piece, Mapping) and isinstance(piece.get("trigger"), Mapping)
                                    and piece["trigger"].get("type") == "entry" and "text" in piece]
                upstream_context.update({
                    "opening_scene": deepcopy(upstream_beat.get("opening_scene")),
                    **({"entry_narrations": entry_narrations} if entry_narrations else {}),
                    "character_state": deepcopy(upstream_beat.get("character_state") or {}),
                    "catgirl_situation": deepcopy(upstream_beat.get("catgirl_situation")),
                    "goals": [{
                        "owner": goal.get("owner"),
                        "description": goal.get("description"),
                        "delivery": deepcopy(goal.get("delivery") or {}),
                    } for goal in upstream_beat.get("goals") or [] if isinstance(goal, Mapping)],
                    "transition_goal": upstream_beat.get("transition_goal"),
                    "acting_contract": deepcopy(upstream_beat.get("acting_contract") or {}),
                })
            upstream_nodes.append(upstream_context)

        visible_key_props: list[dict[str, Any]] = []
        for raw_prop in key_props or []:
            prop = deepcopy(dict(raw_prop))
            states: list[dict[str, Any]] = []
            for raw_state in prop.get("states") or []:
                state = deepcopy(dict(raw_state))
                state_node_id = str(state.get("node_id") or "")
                chapter_index = state.get("chapter_index")
                if (
                    not state_node_id
                    and isinstance(chapter_index, int)
                    and not isinstance(chapter_index, bool)
                ):
                    state_node_id = f"mainline_{chapter_index:02d}"
                if state_node_id in visible_node_ids:
                    states.append(state)
            if states:
                prop["states"] = states
                visible_key_props.append(prop)

        target_ids = {item.get("id") for item in nodes if item.get("id")}
        terminal_ids = {item.get("id") for item in nodes if item.get("type") == "ending" or item.get("terminal") is True}
        outgoing_routes = []
        for route in node.get("route_gates") or []:
            entry = route_gate(route)
            if route.get("target_node_id") in terminal_ids:
                entry["terminal_target"] = True
            else:
                contract = route.get("transition_contract") or {}
                speech_fields = {key: deepcopy(contract[key]) for key in (
                    "fallback_offer", "silent_choice", "accept_input_confirmation_only", "advance_on_completion",
                ) if key in contract}
                if speech_fields:
                    entry["transition_contract"] = speech_fields
            outgoing_routes.append(entry)
        completion_contract = deepcopy(node.get("completion_contract") or {})
        visible_routes = incoming_routes + outgoing_routes + [route for row in upstream_nodes for route in row["route_gates"]]
        conditions = [condition for route in visible_routes for mode in ("all", "any")
                      for condition in (route.get("conditions") or {}).get(mode, ())]
        fact_keys = {condition["key"] for condition in conditions if condition.get("type") == "fact_equals"}
        metric_keys = {condition["metric"] for condition in conditions if condition.get("type") == "metric_compare"}
        fact_keys.update(row["key"] for row in completion_contract.get("all", ()) if "key" in row)
        definitions = (story_data.get("fact_contract") or {}).get("facts") or {}
        metrics = {key: {field: deepcopy(definition[field]) for field in (
            "name", "description", "increase_criteria", "decrease_criteria",
        ) if field in definition} for key, definition in (story_data.get("metric_schema") or {}).items()
                   if key in metric_keys}
        incoming_contracts = {}
        for route in incoming_routes:
            if route.get("id") and route.get("transition_contract"):
                contract_key = json.dumps(route["transition_contract"], ensure_ascii=False, sort_keys=True)
                if contract_key in incoming_contracts:
                    route["transition_contract_from"] = incoming_contracts[contract_key]
                    route.pop("transition_contract")
                else:
                    incoming_contracts[contract_key] = route["id"]
        existing_beat = deepcopy(beat)
        if existing_beat.get("summary") == summary:
            existing_beat.pop("summary")
        scope = entry_route_scope(story_data, node_id)
        shared_entry = len(scope["routes"]) + scope["initial_entry"] > 1
        model_input = {
            "node_type": node_type,
            "node_type_label": "幕节点" if node_type in {"start", "scene"} else "结局节点",
            "author_input": {"title": title, "summary": summary},
            # Refinement is not summary-based regeneration; retain drafts for checking opening/state/reaction timing.
            # Deep copies prevent candidate/caller mutation of input stories; original return contracts still bound actual writeback.
            "existing_story_beat": existing_beat,
            # The invite line is for the proactive invitation, not for writing scenes.
            "story_intro": {key: deepcopy(value) for key, value in (story_data.get("intro") or {}).items()
                            if key != "invitation"},
            "catgirl_binding": deepcopy(story_data.get("catgirl_binding") or {}),
            "upstream_nodes": upstream_nodes,
            "incoming_routes": incoming_routes,
            **({"entry_route_scope": scope} if shared_entry else {}),
            "outgoing_routes": outgoing_routes,
            **({"completion_contract": completion_contract} if completion_contract else {}),
            **({"fact_definitions": {key: deepcopy(definitions[key]) for key in sorted(fact_keys) if key in definitions}}
               if fact_keys else {}),
            "metrics": metrics,
            "key_props": visible_key_props,
        }
        response = self.call_llm(
            [
                {"role": "system", "content": _NODE_ENHANCEMENT_PROMPT + (ENTRY_ROUTE_SCOPE_RULE if shared_entry else "")},
                {"role": "user", "content": prompt_data_block("剧本工坊输入数据", model_input)},
            ],
            max_tokens=4000,
            max_retries=1,
            response_format={"type": "json_object"},
            thinking={"type": "disabled"},
            operation="numeric_v2_node_enhancement",
        )
        if isinstance(response, LLMCallFailure):
            raise NumericV2GenerationError(response.error_code, provider_details=response.diagnostic())
        if not isinstance(response, str):
            raise NumericV2GenerationError("model_call_failed")
        candidate = self.parse_json_response(response)
        if not isinstance(candidate, dict) or candidate.get("parse_error"):
            raise NumericV2GenerationError("invalid_model_json")
        # Validate definite author-node types, preventing ordinary-act goals reopening ending interactions.
        issues = _validate_node_enhancement(
            candidate, node_type=node_type, cast_names=story_data.get("intro"),
        )
        if not issues and fixed_entry_incoming and candidate["character_state"]["acting_contract"]["dialogue_policy"] == "required":
            issues.append({"code": "transition_fixed_entry_only_invalid", "path": "character_state.acting_contract.dialogue_policy",
                           "message": "现有入路只播放固定原文，目标幕的发声策略必须为 optional 或 forbidden。"})
        if not issues:
            old_exit_policy = final_dialogue_policy(
                (beat.get("acting_contract") or {}).get("dialogue_policy"),
                (((goal.get("delivery") or {}).get("state_effects") or {}).get("dialogue_policy")
                 for goal in beat.get("goals") or [] if isinstance(goal, Mapping)),
            )
            new_exit_policy = final_dialogue_policy(
                candidate["character_state"]["acting_contract"]["dialogue_policy"],
                (goal.get("dialogue_policy_after") for goal in candidate["ordered_goals"]),
            )
            if (old_exit_policy == "forbidden") != (new_exit_policy == "forbidden"):
                for index, route in enumerate(outgoing_routes):
                    if route.get("terminal_target") or route.get("target_node_id") not in target_ids:
                        continue
                    contract = route.get("transition_contract") or {}
                    if contract.get("advance_on_completion") is True:
                        continue
                    offer = contract.get("fallback_offer")
                    has_offer = isinstance(offer, str) and bool(offer.strip())
                    if new_exit_policy == "forbidden":
                        incompatible = contract.get("accept_input_confirmation_only") is True or (
                            has_offer and not contract.get("silent_choice"))
                    else:
                        incompatible = not has_offer and (
                            "completion_contract" in node or bool(contract.get("silent_choice")))
                    if incompatible:
                        issues.append({"code": "transition_dialogue_policy_conflict",
                                       "path": f"outgoing_routes[{index}].transition_contract",
                                       "message": "完善后的发声策略与原普通出口的邀请、静默按钮或纯确认方式不兼容。"})
        if issues:
            raise NumericV2GenerationError("invalid_node_enhancement", issues=issues)
        opening = candidate["opening_scene"].strip()
        focus = candidate["narrative_focus"].strip()
        transition = candidate["transition_goal"].strip()
        situation = self._character_scene_context(candidate["character_state"], candidate["catgirl_situation"].strip())
        count_tokens = self._token_counter
        if count_tokens is None:
            from utils.tokenize import count_tokens
        for path, label, value in (("opening_scene", "开场", opening),
                                   ("narrative_focus", "叙事重心", focus),
                                   ("transition_goal", "转场目标", transition),
                                   ("catgirl_situation", "拼接后的当前角色处境与三方状态", situation)):
            if count_tokens(value) > _PROJECTED_PROMPT_FIELD_TOKENS:
                issues.append({"code": "actor_prompt_field_too_large", "path": path,
                               "message": f"{label}不能超过 {_PROJECTED_PROMPT_FIELD_TOKENS} tokens。"})
        if issues:
            raise NumericV2GenerationError("invalid_node_enhancement", issues=issues)
        return {
            "opening_scene": opening,
            "narrative_focus": focus,
            "goals": self._project_chapter_goals(
                node_id,
                {"ordered_goals": candidate["ordered_goals"]},
            ),
            "must_not_happen": list(dict.fromkeys([
                *[item.strip() for item in candidate["must_not_happen"]],
                *[item.strip() for item in candidate["character_state"]["scene_boundaries"]],
            ])),
            "catgirl_situation": situation,
            "character_state": character_state_to_package(candidate["character_state"]),
            "acting_contract": acting_contract_to_package(
                candidate["character_state"]["acting_contract"]
            ),
            "transition_goal": transition,
        }

    def generate_branch_ending(self, *, context: Mapping[str, Any]) -> dict[str, Any]:
        """Generate only an editable new ending, without generating its path in the same call."""

        direction = str((context.get("author_intent") or {}).get("direction") or "")
        marked = _marked_branch_originals(direction)
        _require_marked_branch_budget(direction, [marked], token_counter=self._token_counter)
        candidate = self._generate_branch_json(
            prompt=_BRANCH_ENDING_PROMPT,
            context=context,
            max_tokens=_BRANCH_ENDING_MAX_OUTPUT_TOKENS,
            operation="numeric_v2_branch_ending",
        )
        _label_environment_state(candidate)
        pieces = candidate.get("fixed_narrations")
        _require_entry_fixed_narrations(pieces, "fixed_narrations")
        spans = _resolve_fixed_narration_sources(pieces, direction, "fixed_narrations")
        resolved = Counter(spans.values())
        _require_branch_originals(direction, marked, resolved, "fixed_narrations")
        issues = _fixed_narration_echo_issues(candidate, "ending")
        if issues:
            raise NumericV2GenerationError("invalid_model_json", issues=issues)
        return candidate

    def generate_branch_path(self, *, context: Mapping[str, Any]) -> dict[str, Any]:
        """Generate a forward semantic path of one to three scenes in one call after fixing its ending."""
        direction = str((context.get("author_intent") or {}).get("direction") or "")
        marked = _marked_branch_originals(direction)
        assignments = {span: assignment for span in marked
                       if (assignment := _explicit_original_chapter(direction, span)) is not None}
        groups = {}
        for span in marked:
            key = assignments[span][0] if span in assignments else span
            groups.setdefault(key, []).append(span)
        _require_marked_branch_budget(direction, groups.values(), token_counter=self._token_counter)
        candidate = self._generate_branch_json(
            prompt=_BRANCH_PATH_PROMPT,
            context=context,
            max_tokens=6000,
            operation="numeric_v2_branch_path",
        )
        scenes = candidate.get("scenes")
        transitions = candidate.get("transitions")
        resolved: Counter[tuple[int, int]] = Counter()
        placed = set()
        displayed: Counter[str] = Counter()
        issues = []
        endpoint = context.get("endpoint") or {}
        endpoint_beat = endpoint.get("ending") or endpoint.get("story_beat") or {}
        endpoint_pieces = endpoint_beat.get("fixed_narrations") or []
        if isinstance(scenes, list):
            for index, scene in enumerate(scenes):
                if not isinstance(scene, Mapping):
                    continue
                pieces = scene.get("fixed_narrations")
                scene_path = f"scenes[{index}]"
                _label_environment_state(scene)
                if (endpoint_beat.get("opening_scene")
                        and scene.get("opening_scene") == endpoint_beat["opening_scene"]
                        and scene.get("ordered_goals") == endpoint_beat.get("ordered_goals")):
                    issues.append({"code": "branch_endpoint_repeated", "path": scene_path,
                                   "message": "中间幕不能照搬固定终点的开场和目标；安排通往终点的互动，终点交付留在结局。"})
                issues.extend(_author_fact_target_issues(scene, scene_path))
                issues.extend(_public_opening_issues(scene, scene_path))
                _require_entry_fixed_narrations(pieces, f"{scene_path}.fixed_narrations")
                spans = _resolve_fixed_narration_sources(pieces, direction, f"{scene_path}.fixed_narrations")
                resolved.update(spans.values())
                for piece_index, span in spans.items():
                    if span not in assignments:
                        continue
                    chapter, entry = assignments[span]
                    trigger = pieces[piece_index].get("trigger")
                    if chapter == index + 1 and (
                        not entry or isinstance(trigger, Mapping) and trigger.get("type") == "entry"
                    ):
                        placed.add(span)
                if isinstance(pieces, list):
                    displayed.update(piece["text"] for piece in pieces
                                     if isinstance(piece, Mapping) and isinstance(piece.get("text"), str))
                issues.extend(_fixed_narration_echo_issues(
                    {**scene, "fixed_narrations": [*(pieces if isinstance(pieces, list) else []), *endpoint_pieces]},
                    scene_path,
                ))
        if isinstance(transitions, list) and isinstance(scenes, list) and len(transitions) == len(scenes) + 1:
            for index, (transition, target) in enumerate(zip(transitions, [*scenes, endpoint_beat], strict=True)):
                if isinstance(transition, Mapping) and isinstance(target, Mapping):
                    issues.extend(_offer_pair_issues(transition, f"transitions[{index}]"))
                    issues.extend(_fixed_narration_echo_issues(
                        {**transition, "fixed_narrations": target.get("fixed_narrations")}, f"transitions[{index}]",
                        fields=("bridge_scene_narration",),
                    ))
        for span, (chapter, entry) in assignments.items():
            if span not in placed:
                timing = "入幕" if entry else "该幕"
                issues.append({"code": "branch_author_original_wrong_placement", "path": "scenes",
                               "message": f"作者已指定支线第{chapter}幕{timing}展示。请在对应幕引用该处原文。"})
        explicit_repeats = Counter(direction[start:end] for start, end in marked if resolved[start, end])
        if any(displayed[piece["text"]] > explicit_repeats[piece["text"]] for piece in endpoint_pieces
               if isinstance(piece, Mapping) and isinstance(piece.get("text"), str)):
            issues.append({"code": "branch_endpoint_original_repeated", "path": "scenes",
                           "message": "中间幕不能重复固定终点已承担的原文；保留终点交付。"})
        if issues:
            raise NumericV2GenerationError("invalid_model_json", issues=issues)
        _require_branch_originals(direction, marked, resolved, "scenes", endpoint_pieces=endpoint_pieces)
        # Only fresh generation requires the new author contract. Reading/applying
        # an old saved draft remains the branch service's explicit compatibility path.
        try:
            NumericV2BranchService.validate_completion_contracts(candidate, required=True,
                typed_fact_budget=(context.get("author_intent") or {}).get("remaining_typed_fact_keys"))
        except NumericV2BranchError as error:
            raise NumericV2GenerationError("invalid_model_json", issues=[{
                "code": error.code,
                "path": error.details["path"],
                "message": (f"所有支线幕合计最多新增 {error.details['remaining_typed_fact_keys']} 项 typed 事实。"
                            if error.code == "fact_contract_limit_exceeded" else
                            "新支线须显式声明可核验完成事实，并由出口引用本幕的收束条件。"),
            }]) from error
        return candidate

    def _generate_branch_json(
        self,
        *,
        prompt: str,
        context: Mapping[str, Any],
        max_tokens: int,
        operation: str,
    ) -> dict[str, Any]:
        endpoint_mode = (context.get("endpoint") or {}).get("mode")
        if context.get("validation_feedback"):
            prompt += ("\n这是同一支线唯一一次合同纠正。按 validation_feedback 的 code、path 和 issues 核对字段，"
                       "重新生成完整路径；保留原来源、固定终点、作者方向、幕数与指定原文，不把待演互动改成开场已完成。")
        if (context.get("global") or {}).get("content_boundaries"):
            prompt += "\n遵守 global.content_boundaries，不抄入 scene_boundaries 或 must_not_happen。"
        if endpoint_mode == "new_ending":
            prompt += "\n来源幕的当前状态与发声权限见 source.story_beat。状态弧省略其中已提供的相同字段。"
        if operation == "numeric_v2_branch_path" and endpoint_mode == "mainline":
            prompt += ("\n回主线时，终点 reserved_turn_events 留待目标幕交付。入幕目标另列。相同处境和禁令见 character_state。"
                       "原出口去向见同ID路线；连续事项省略的description等于text。")
            if any(item.get("optional") is True for item in context.get("continuity_items", ())):
                prompt += _BRANCH_OPTIONAL_CONTINUITY_RULE
        if operation == "numeric_v2_branch_path" and endpoint_mode in {"existing_ending", "new_ending"}:
            prompt = prompt.replace(_BRANCH_REJOIN_EVIDENCE_RULES, "")
            prompt += ("\nendpoint.required_after_path 是支线结束后应具备的结果、权限与状态边界，不是支线开场。"
                       "对照 source 只补齐尚缺的因果；已完成部分不重演。reserved_endpoint_originals 只由终点展示，保留原文和归属。"
                       "末条到结局不使用普通幕的自动推进，advance_on_completion 填 false；"
                       "末条同地结局无独立变化时 bridge_scene_narration 填空。")
        if operation == "numeric_v2_branch_path" and endpoint_mode in {"mainline", "existing_ending"}:
            prompt += ("\n终点沿用共用开场。original_exit 和可选的 endpoint.existing_entry_scope 只描述旧入路。"
                       "在新路补齐抵达终点所需因果，末桥段只写本路衔接。")
        model_context = context
        if operation == "numeric_v2_branch_path" and endpoint_mode in {"existing_ending", "new_ending"}:
            model_context = deepcopy(dict(context))
            endpoint = model_context["endpoint"]
            beat = endpoint.pop("ending", None)
            if beat is None:
                beat = endpoint.pop("story_beat", {})
            requirements = {key: deepcopy(beat[key]) for key in (
                "summary", "irreversible_facts", "tone", "must_not_happen", "acting_contract",
            ) if key in beat}
            if "opening_scene" in beat:
                requirements["terminal_observation"] = beat["opening_scene"]
            if "catgirl_situation" in beat:
                requirements["terminal_character_context"] = beat["catgirl_situation"]
            goals = beat.get("ordered_goals", beat.get("goals", ()))
            requirements["outcomes"] = [goal["description"] for goal in goals
                                        if isinstance(goal, Mapping) and isinstance(goal.get("description"), str)]
            constraints = []
            for index, goal in enumerate(goals):
                if not isinstance(goal, Mapping):
                    continue
                anchors = goal.get("anchors", (goal.get("evidence") or {}).get("anchors"))
                effects = (goal.get("delivery") or {}).get("state_effects")
                if anchors or effects is not None:
                    constraints.append({"outcome_index": index,
                                        **({"anchors": deepcopy(anchors)} if anchors else {}),
                                        **({"state_effects": deepcopy(effects)} if effects is not None else {})})
            if constraints:
                requirements["outcome_constraints"] = constraints
            if "character_state" in beat:
                requirements["state_constraints"] = deepcopy(beat["character_state"])
            if "title" not in endpoint and "title" in beat:
                endpoint["title"] = beat["title"]
            endpoint["required_after_path"] = requirements
            if "fixed_narrations" in beat:
                endpoint["reserved_endpoint_originals"] = deepcopy(beat["fixed_narrations"])
        response = self.call_llm(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": prompt_data_block("剧本工坊输入数据", model_context)},
            ],
            max_tokens=max_tokens,
            max_retries=1,
            response_format={"type": "json_object"},
            thinking={"type": "disabled"},
            operation=operation,
        )
        if isinstance(response, LLMCallFailure):
            raise NumericV2GenerationError(response.error_code, provider_details=response.diagnostic())
        if not isinstance(response, str):
            raise NumericV2GenerationError("model_call_failed")
        candidate = self.parse_json_response(response)
        if not isinstance(candidate, dict) or candidate.get("parse_error"):
            raise NumericV2GenerationError("invalid_model_json")
        return candidate

    def _project_story(
        self,
        *,
        cast_names: Mapping[str, str] | None = None,
        title: str,
        original_idea: str,
        setup: Mapping[str, Any],
        outline: Mapping[str, Any],
        tone: list[str],
    ) -> dict[str, Any]:
        """An unconditional single exit expresses deterministic sequence; authors configure metrics for multi-exit branches."""

        metric_schema, initial_metrics = metrics_to_package(list(setup.get("metrics") or []))
        world = outline["world"]
        protagonist = outline["story_protagonist"]
        player = outline["player_role"]
        chapters = outline["mainline_chapters"]
        key_props = list(outline["key_props"])
        relationship_stages = list(outline["relationship_arc"]["stages"])
        character_state_stages = list(outline["character_state_arc"]["stages"])
        ending_state_stage = dict(outline["character_state_arc"]["ending_stage"])
        ending = outline["ending"]
        player_name = (cast_names or {}).get("player_name", "男主")
        catgirl_name = (cast_names or {}).get("catgirl_name", "女主")
        tone_text = "、".join(tone) or "自然"
        boundaries = list(dict.fromkeys(
            str(item).strip() for item in setup.get("content_boundaries") or [] if str(item).strip()
        ))

        nodes: list[dict[str, Any]] = []
        fact_definitions: dict[str, dict[str, str]] = {}
        for index, chapter in enumerate(chapters):
            relationship_stage = relationship_stages[index]
            character_state_stage = character_state_stages[index]
            node_id = f"mainline_{index + 1:02d}"
            goals = self._project_chapter_goals(node_id, chapter)
            completion_by_id: dict[str, dict[str, Any]] = {}
            for completion_fact in chapter["completion_facts"]:
                if "fixed_narration_id" in completion_fact:
                    completion_by_id[completion_fact["id"]] = {
                        "fixed_narration_id": completion_fact["fixed_narration_id"],
                    }
                    continue
                fact_key = f"scene:{node_id}:{completion_fact['id']}"
                fact_definitions[fact_key] = {
                    "value_type": completion_fact["value_type"],
                    "visibility": completion_fact["visibility"],
                    "description": completion_fact["description"].strip(),
                    **({"evidence_source": completion_fact["evidence_source"]} if "evidence_source" in completion_fact else {}),
                }
                completion_by_id[completion_fact["id"]] = {
                    "key": fact_key,
                    "equals": completion_fact["target_value"],
                }
            # Only facts explicitly marked by authors as act-exit triggers enter Runtime completion contracts;
            # retain other fact_contract facts for performance/review without prematurely opening exits.
            completion_requirements = [
                completion_by_id[fact_id]
                for fact_id in chapter["exit_plan"]["trigger_fact_ids"]
            ]
            # expected_turns serves author pacing diagnostics only, never changes Runtime's three-turn recommendation.
            min_turns, recommended_turns = scene_turn_budget(_chapter_ordered_goals(chapter))
            routes: list[dict[str, Any]] = []
            exit_plan = chapter["exit_plan"]
            entry_conditions = entry_prerequisite_conditions(
                chapter["completion_facts"], exit_plan.get("entry_prerequisite_fact_ids", []),
                node_id=node_id,
                path=f"mainline_chapters[{index}].exit_plan.entry_prerequisite_fact_ids",
            )
            carried_prop_facts = self._key_prop_facts(
                key_props,
                exit_plan["carry_props"],
                chapter_index=index + 1,
            )
            # Prop planning is not committed fact; carried items retain names/uses only, with states explicitly declared by authors.
            scene_prop_facts = self._key_prop_facts(
                key_props,
                [prop["id"] for prop in key_props],
                chapter_index=index + 1,
            )
            if index + 1 < len(chapters):
                target = chapters[index + 1]
                routes.append(self._draft_route(
                    route_id=f"route_mainline_{index + 1:02d}_{index + 2:02d}",
                    target_node_id=f"mainline_{index + 2:02d}",
                    priority=100,
                    reason=self._transition_reason(exit_plan, catgirl_name=catgirl_name),
                    fallback_offer=str(exit_plan["fallback_offer"]).strip(),
                    accept_input=str(exit_plan["accept_input"]).strip(),
                    silent_choice=exit_plan.get("silent_choice"),
                    fixed_entry_only=exit_plan.get("fixed_entry_only"),
                    advance_on_completion=exit_plan.get("advance_on_completion") is True,
                    bridge_scene_narration=str(target["entry_bridge"]).strip(),
                    source_ids=[f"goal.{goals[-1]['id']}"],
                    trigger_fact_ids=list(exit_plan["trigger_fact_ids"]),
                    entry_conditions=entry_conditions,
                    must_preserve=list(dict.fromkeys([
                        *exit_plan["preserve_facts"],
                        *carried_prop_facts,
                    ])),
                    tone=tone_text,
                ))
            else:
                routes.append(self._draft_route(
                    route_id="route_to_ending_normal",
                    target_node_id="ending_normal",
                    priority=100,
                    reason=self._transition_reason(exit_plan, catgirl_name=catgirl_name),
                    fallback_offer=str(exit_plan["fallback_offer"]).strip(),
                    accept_input=str(exit_plan["accept_input"]).strip(),
                    silent_choice=exit_plan.get("silent_choice"),
                    fixed_entry_only=exit_plan.get("fixed_entry_only"),
                    bridge_scene_narration=str(ending["entry_bridge"]).strip(),
                    source_ids=[f"goal.{goals[-1]['id']}"],
                    trigger_fact_ids=list(exit_plan["trigger_fact_ids"]),
                    entry_conditions=entry_conditions,
                    must_preserve=list(dict.fromkeys([
                        *exit_plan["preserve_facts"],
                        *carried_prop_facts,
                    ])),
                    tone=tone_text,
                ))
            nodes.append({
                "id": node_id,
                "type": "start" if index == 0 else "scene",
                "chapter": chapter["title"].strip(),
                # Minimum and recommended closure both default to three turns; declared durations remain diagnostics,
                # never converting natural-language goals into Runtime turn budgets.
                "min_turns": min_turns,
                "recommended_turns": recommended_turns,
                "completion_contract": {"all": completion_requirements},
                "story_beat": {
                    **({"fixed_narrations": deepcopy(chapter["fixed_narrations"])}
                       if "fixed_narrations" in chapter else {}),
                    "summary": chapter["narrative"].strip(),
                    "opening_scene": chapter["opening_scene"].strip(),
                    "narrative_focus": self._relationship_focus(relationship_stage, chapter["narrative_focus"]),
                    "goals": goals,
                    **({"content_boundaries": list(boundaries)} if boundaries else {}),
                    "must_not_happen": list(dict.fromkeys(character_state_stage["scene_boundaries"])),
                    "relationship_ceiling": relationship_stage["stage_ceiling"],
                    # Lifecycle records include post-chapter ownership/signature outcomes, never entry facts.
                    # Explicit character states define entry possessions; prop planning remains author-side and in exit contracts.
                    "catgirl_situation": "\n".join(filter(None, [
                        self._character_scene_context(
                            character_state_stage,
                            self._relationship_scene_context(
                                relationship_stage,
                                chapter["catgirl_situation"],
                                player_name=player_name,
                            ),
                        ),
                        ("道具资料（仅定义用途，不表示已取得或操作完成）：" + "；".join(scene_prop_facts))
                        if scene_prop_facts else "",
                    ])),
                    "character_state": character_state_to_package(character_state_stage),
                    "acting_contract": acting_contract_to_package(
                        character_state_stage["acting_contract"]
                    ),
                    "transition_goal": chapter["transition_goal"].strip(),
                },
                "route_gates": routes,
            })

        ending_id = "ending_normal"
        ending_rows = [{
            "id": ending_id,
            "title": ending["title"].strip(),
            "summary": ending["summary"].strip(),
            "terminal": True,
        }]
        nodes.append({
            "id": ending_id,
            "type": "ending",
            "chapter": ending["title"].strip(),
            "story_beat": {
                **({"fixed_narrations": deepcopy(ending["fixed_narrations"])}
                   if "fixed_narrations" in ending else {}),
                "summary": ending["summary"].strip(),
                "opening_scene": ending["opening_scene"].strip(),
                "goals": [{
                    "id": f"{ending_id}_goal_01",
                    "owner": "environment",
                    "description": "结局开场场景已经展示。",
                    "evidence": {
                        "mode": "semantic",
                        "anchors": [],
                    },
                    "delivery": {
                        "type": "environment_fact",
                        "output_field": "scene_update",
                        "source_ids": [f"opening.{ending_id}"],
                    },
                }],
                **({"content_boundaries": list(boundaries)} if boundaries else {}),
                "must_not_happen": list(dict.fromkeys(ending_state_stage["scene_boundaries"])),
                "relationship_ceiling": relationship_stages[-1]["stage_ceiling"],
                "catgirl_situation": self._character_scene_context(
                    ending_state_stage,
                    ending["summary"].strip(),
                ),
                "character_state": character_state_to_package(ending_state_stage),
                "acting_contract": acting_contract_to_package(
                    ending_state_stage["acting_contract"]
                ),
                "transition_goal": tone_text,
            },
            "route_gates": [],
            "terminal": True,
            "ending_id": ending_id,
        })

        return {
            "schema": NUMERIC_V2_SCHEMA,
            "meta": {
                "story_id": self._story_id(title, original_idea),
                "title": title,
                "author": "NEKO_Numeric_drama",
                "revision": "draft_1",
                "language": "zh-CN",
                # Newly generated packages explicitly declare current N.E.K.O contracts, avoiding post-export runtime rejection.
                "contract_version": NUMERIC_V2_CONTRACT_VERSION,
            },
            "intro": {
                # Explicitly store full names for runtime adaptation, avoiding guessed first segments from punctuated nicknames.
                **(dict(cast_names) if cast_names is not None else {}),
                # World rules/suspense/conflicts support outlining, not direct player exposure; backgrounds retain natural recaps only.
                "background": world["background"].strip(),
                # Spoken when an in-voice invitation cannot be generated. Checkpoints
                # saved before the field existed export without it; the runtime then
                # falls back to its localized invite.
                **({"invitation": world["invitation"].strip()}
                   if str(world.get("invitation") or "").strip() else {}),
                "player_identity": self._join_profile_parts(player["identity"].strip()),
                "catgirl_identity": self._join_profile_parts(
                    protagonist["identity"].strip(),
                    protagonist["secret_or_wound"].strip(),
                ),
            },
            "characters": {},
            "catgirl_binding": {
                "source": "runtime.current_catgirl",
                # Keep motivation on the existing private, cognition-filtered
                # role channel, not the public intro. It guides the initial
                # character rather than assigning a task or proving a result;
                # the existing compiler budget rejects overflow without clipping.
                "role_overlay": self._join_profile_parts(
                    self._relationship_role_overlay(relationship_stages[0], player_name=player_name),
                    "作者给定初始动机（可随实际经历改变，不是玩家义务或完成证明）："
                    + protagonist["motivation"].strip(),
                ),
            },
            "metric_schema": metric_schema,
            "fact_contract": {"facts": fact_definitions},
            "initial_state": {
                "metrics": initial_metrics,
                "player_address_known": relationship_stages[0]["address_state"] == "known_before_story",
            },
            "start_node_id": "mainline_01",
            "nodes": nodes,
            "endings": ending_rows,
        }

    @staticmethod
    def _join_profile_parts(*parts: Any) -> str:
        """Join identity-introduction fragments while retaining only their existing sentence terminators."""

        normalized: list[str] = []
        for part in parts:
            value = str(part or "").strip()
            if value:
                if value[-1] not in "。！？":
                    value += "。"
                normalized.append(value)
        return "".join(normalized)

    @staticmethod
    def _project_relationship_arc(value: Mapping[str, Any]) -> dict[str, Any]:
        """Project model chapter numbers into stable node references stored as author planning data."""

        return {
            "opening_relationship": str(value["opening_relationship"]).strip(),
            "long_term_direction": str(value["long_term_direction"]).strip(),
            "stages": [
                {
                    **deepcopy(dict(stage)),
                    "node_id": f"mainline_{index + 1:02d}",
                }
                for index, stage in enumerate(value["stages"])
            ],
        }

    @staticmethod
    def _project_character_state_arc(value: Mapping[str, Any]) -> dict[str, Any]:
        """Store author state arcs for branching and quality assessment without inserting planning fields into Runtime Sessions."""

        return {
            "stages": [
                {
                    **deepcopy(dict(stage)),
                    "node_id": f"mainline_{index + 1:02d}",
                }
                for index, stage in enumerate(value["stages"])
            ],
            "ending_stage": deepcopy(dict(value["ending_stage"])),
        }

    @staticmethod
    def _relationship_role_overlay(stage: Mapping[str, Any], *, player_name: str = "男主") -> str:
        """Project only structured relationship boundaries already established in the opening scene."""

        ceiling = _RELATIONSHIP_STAGE_LABELS[str(stage["stage_ceiling"])]
        address = _RELATIONSHIP_ADDRESS_LABELS[str(stage["address_state"])]
        known = "、".join(str(item).strip() for item in stage.get("known_player_facts") or []) or "无"
        return NumericV2Generator._join_profile_parts(
            f"开场关系上限：{ceiling}；{address}；已知{player_name}：{known}",
            "长期关系只能依据已发生互动和当前关系状态逐步变化，未来规划不是当前事实",
        )

    @staticmethod
    def _relationship_focus(stage: Mapping[str, Any], focus: Any) -> str:
        """Keep a conditional relationship opportunity in the scene focus, outside the physical state snapshot."""
        return NumericV2Generator._join_profile_parts(
            str(focus or "").strip(),
            ("待发生的关系契机（不代表已发生或必须升温）：" + str(stage["progress_opportunity"]).strip())
            if stage.get("progress_opportunity") else "",
        )

    @staticmethod
    def _relationship_scene_context(
        stage: Mapping[str, Any],
        catgirl_situation: Any,
        *, player_name: str = "男主",
    ) -> str:
        """Pack relationship ceilings and knowledge boundaries into existing scene fields without extending Story Package."""

        ceiling = _RELATIONSHIP_STAGE_LABELS[str(stage["stage_ceiling"])]
        address = _RELATIONSHIP_ADDRESS_LABELS[str(stage["address_state"])]
        known = "、".join(str(item).strip() for item in stage.get("known_player_facts") or []) or "无"
        forbidden = "、".join(
            str(item).strip()
            for item in (stage.get("forbidden_behaviors") or [])[:2]
            if str(item).strip()
        )
        relationship_contract = f"关系上限：{ceiling}；{address}；已知{player_name}：{known}"
        if forbidden:
            relationship_contract += f"；禁止：{forbidden}"
        return NumericV2Generator._join_profile_parts(
            str(catgirl_situation or "").strip(),
            # N.E.K.O retains the last complete sentence when over budget, so short relationship contracts must go last.
            relationship_contract,
        )

    @staticmethod
    def _character_scene_context(
        stage: Mapping[str, Any],
        existing_context: Any,
    ) -> str:
        """Pack the three parties' entrance states into existing scene fields so the Actor need not infer subjects from summaries."""

        state_context = NumericV2Generator._join_profile_parts(
            str(stage.get("catgirl_state") or "").strip(),
            str(stage.get("player_state") or "").strip(),
            str(stage.get("environment_state") or "").strip(),
        )
        context = str(existing_context or "").strip()
        # Refinement may copy assembled descriptions; remove identical state prefixes only,
        # preserving independent additions/quotes/different states without semantic deduplication or rewriting author facts.
        while state_context and context.startswith(state_context):
            context = context[len(state_context):].lstrip()
        return NumericV2Generator._join_profile_parts(state_context, context)

    @staticmethod
    def _project_chapter_goals(node_id: str, chapter: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Normalize the mainline/enhancement input before shared package projection."""
        goals = _chapter_ordered_goals(chapter)
        for goal in goals:
            goal["owner"] = str(goal["owner"])
            goal["description"] = str(goal["description"]).strip()
            goal["evidence_mode"] = str(goal["evidence_mode"])
            goal["anchors"] = [str(item).strip() for item in goal["anchors"]]
        return goals_to_package(node_id, goals)

    @staticmethod
    def _transition_reason(exit_plan: Mapping[str, Any], *, catgirl_name: str = "女主") -> str:
        """Project author causal plans into the Actor's existing transition direction without prescribing exact dialogue."""

        def clean(value: Any) -> str:
            return str(value or "").strip().rstrip("。；; ")

        owner = {
            "catgirl": f"{catgirl_name}提出",
            "environment": "环境促成",
        }.get(str(exit_plan.get("proposal_owner") or ""), "下一步")
        parts = [
            f"触发事实：{clean(exit_plan.get('trigger_fact'))}",
            f"{owner}：{clean(exit_plan.get('proposal'))}",
        ]
        player_decision = clean(exit_plan.get("player_decision"))
        if player_decision:
            parts.append(f"仍由玩家决定：{player_decision}")
        return f"{'；'.join(parts)}。"

    @staticmethod
    def _project_key_props(value: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Convert initial-generation chapter numbers into stable editing-time node references."""

        projected: list[dict[str, Any]] = []
        for raw_prop in value:
            prop = deepcopy(dict(raw_prop))
            states: list[dict[str, Any]] = []
            for raw_state in prop.get("states") or []:
                state = deepcopy(dict(raw_state))
                chapter_index = state.pop("chapter_index", None)
                if isinstance(chapter_index, int) and not isinstance(chapter_index, bool):
                    state["node_id"] = f"mainline_{chapter_index:02d}"
                states.append(state)
            prop["states"] = states
            projected.append(prop)
        return projected

    @staticmethod
    def _key_prop_facts(
        key_props: list[Any],
        prop_ids: list[Any],
        *,
        chapter_index: int,
    ) -> list[str]:
        """Project fixed prop information without promoting lifecycle plans to runtime facts."""

        props_by_id = {
            str(prop.get("id") or "").strip(): prop
            for prop in key_props
            if isinstance(prop, Mapping) and str(prop.get("id") or "").strip()
        }
        facts: list[str] = []
        # Callers explicitly select current-act material or exit-carried items, neither revealing later-chapter props.
        selected_ids = list(dict.fromkeys(str(item or "").strip() for item in prop_ids))
        for prop_id in selected_ids:
            prop = props_by_id.get(prop_id)
            if not isinstance(prop, Mapping):
                continue
            active_state: Mapping[str, Any] | None = None
            for raw_state in prop.get("states") or []:
                if (
                    isinstance(raw_state, Mapping)
                    and isinstance(raw_state.get("chapter_index"), int)
                    and raw_state["chapter_index"] <= chapter_index
                ):
                    active_state = raw_state
            if active_state is None:
                continue
            # Lifecycle stays in author drafts; actual performance establishes holders/locations/outcomes.
            description = (
                f"关键道具“{str(prop.get('name') or '').strip()}”[{prop_id}]："
                f"用途为{str(prop.get('purpose') or '').strip()}"
            )
            facts.append(f"{description}。")
        return facts

    @staticmethod
    def _draft_route(
        *,
        route_id: str,
        target_node_id: str,
        priority: int,
        reason: str,
        fallback_offer: str,
        accept_input: str,
        silent_choice: Mapping[str, Any] | None = None,
        fixed_entry_only: bool | None = None,
        advance_on_completion: bool = False,
        bridge_scene_narration: str,
        source_ids: list[str],
        trigger_fact_ids: list[str],
        entry_conditions: list[dict[str, Any]] | None = None,
        must_preserve: list[str],
        tone: str,
    ) -> dict[str, Any]:
        transition_contract = {
            "reason": reason,
            **({"bridge_scene_narration": bridge_scene_narration} if bridge_scene_narration else {}),
            "source_ids": source_ids,
            "trigger_fact_ids": [str(item).strip() for item in trigger_fact_ids if str(item).strip()],
            "must_deliver": [bridge_scene_narration] if bridge_scene_narration else [],
            "must_preserve": [item.strip() for item in must_preserve if item.strip()],
            "tone": tone,
        }
        if not fallback_offer and accept_input and silent_choice is not None:
            transition_contract["silent_choice"] = deepcopy(silent_choice)
        if fixed_entry_only is not None:
            transition_contract["fixed_entry_only"] = fixed_entry_only
        if advance_on_completion:
            transition_contract["advance_on_completion"] = True
        if fallback_offer:
            # Ordinary acts retain directly displayable invitations; ending routes omit empty fields.
            transition_contract["fallback_offer"] = fallback_offer
        if accept_input:
            # Retain legacy acceptance inputs for author material; structured destinations/plans generate silent buttons.
            transition_contract["accept_input"] = accept_input
        return {
            "id": route_id,
            "target_node_id": target_node_id,
            "priority": priority,
            # Only the optional author prerequisite list changes this route.
            # Goals and closure triggers retain their existing, separate meaning.
            "conditions": {"all": deepcopy(entry_conditions or [])},
            "transition_contract": transition_contract,
        }

    @staticmethod
    def _story_id(title: str, brief: str) -> str:
        digest = hashlib.sha256(f"{title}\n{brief}".encode("utf-8")).hexdigest()[:12]
        return f"story_{digest}"


__all__ = ["NumericV2GenerationError", "NumericV2Generator"]
