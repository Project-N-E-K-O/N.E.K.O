"""Numeric v2 application-level turn workflow, excluding HTTP request/response mapping."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

from collections.abc import Awaitable
import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
import json
import logging
import re
import time
from typing import Any, Callable, Mapping

from utils.character_memory import character_config_mutation_lock

from . import numeric_v2_options
from .numeric_v2_actor import (
    NumericV2Actor,
    NumericV2ActorOutputError,
    _allows_local_suggestions_before_ending,
    actor_visible_profile,
)
from .numeric_v2_actor_output import (
    NumericV2ActorError,
    NumericV2ActorUnavailableError,
    _normalized_comparison_text,
    _without_standalone_transition_offer,
)
from .numeric_v2_action_projection import (
    normalize_player_action_projection,
    project_player_action_result,
)
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    contract_boundary_items,
    current_entry_fixed_narrations,
    current_scene_records,
    missing_contract_names,
    pending_transition_performance,
    pending_transition_record,
    premature_target_markers,
    premature_target_scene_facts,
    public_player_fact_evidence,
    recorded_silent_choice,
    scene_opening_text,
    silent_exit_allowed as _silent_exit_allowed,
    transition_bridge_leak_markers,
)
from .numeric_v2_fixed_narration import apply_triggers, has_pending_entry, required_pending, review_candidates
from .numeric_v2_fact_discovery import (
    CompletionFactBatch,
    bind_source_delivery,
    build_packet as completion_evidence_packet,
    combine_actor_claims,
    matches as completion_evidence_matches,
    rebind_final as rebind_completion_evidence,
)
from .numeric_v2_history import lookup_history
from .numeric_v2_evaluator import (
    NumericV2EvaluationResult,
    NumericV2EvaluatorError,
    NumericV2EvaluatorUnavailableError,
    NumericV2MetricEvaluator,
    NumericV2StoryEvidenceReview,
    NumericV2TransitionOfferReview,
    OFFER_KIND_EXIT_MENTION_ONLY,
    PLAYER_ACTION_KIND_REQUESTED_MOVEMENT,
    NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS,
    NUMERIC_V2_CONTRACT_CHECK_TIMEOUT_SECONDS,
    _actor_completion_fact_candidates,
    _adds_unconfirmed_prerequisite,
    _pending_completion_facts,
    _scene_delivery_plan,
    _verified_body_issues,
    _FIXED_ORIGINAL_CAUSE_RULE,
    _PLAYER_AUTHORITY_RULE,
    _parse_output as _parse_evaluation_output,
    _committed_completion_evidence,
    _committed_player_route_evidence,
)
from .numeric_v2_options import aload_theater_module_options
from .numeric_v2_budget import numeric_v2_actor_budget
from .numeric_v2_performance import (
    mixed_performance_blocks,
    performance_content_blocks,
    performance_fingerprint,
    scene_narration_text,
    transition_source_dialogue_policy,
    valid_mixed_performance_policy,
)
from .numeric_v2_runtime import (
    NumericV2Engine,
    NumericV2Runtime,
    NumericV2RuntimeError,
    ScriptSessionV2,
    TurnOutcomeV2,
    TurnRequestV2,
    current_visit_started_revision,
    _FACT_CANDIDATE_MAX_EVIDENCE,
    _matches_evidence_anchor,
    _normalize_actor_fact_candidates,
    validate_fact_candidates,
)
from .numeric_v2_store import NumericV2StoredSession
from .numeric_v2_trace import text_trace_scope, trace_event, trace_state
from .numeric_v2_turn_control import (
    optimized_turn_enabled, pending_scene_task,
    NumericV2ModelCallLimitError, bounded_model_calls, invitation_checkpoint_due, safe_pause_performance,
)
from .numeric_v2_latency import turn_latency_scope
from .numeric_v2_transition_text import (
    is_explicit_transition_deferral,
    is_placeholder_accept_input,
    is_pressure_only_offer,
)


logger = logging.getLogger(__name__)

# Whole-turn review budget. Always run initial quick check; after exhaustion, add no dispute recheck or post-rewrite review.
# Never commit an unreviewed current draft; an old draft's verdict cannot approve rewritten narrative.
NUMERIC_V2_REVIEW_BUDGET_SECONDS = 20.0
# Revisions share one wait budget per turn; keep commit outside cancellable timeout context.
NUMERIC_V2_TURN_MODEL_BUDGET_SECONDS = 60.0
NUMERIC_V2_TURN_REVIEW_RESERVE_SECONDS = 8.5
NUMERIC_V2_MAX_ACTOR_DRAFTS_PER_TURN = 4
# Each dispute recheck waits at most 8 seconds; timeout retains conservative rollback/fallback without changing authorization.
NUMERIC_V2_DISPUTE_TIMEOUT_CAP_SECONDS = 8.0
# Intercept only explicit recommendation phrasing asserting external outcomes absent from current narrative as facts;
# existing review handles ambiguous semantic ownership, item holders, and plot plausibility, without guesses here.
_SUGGESTION_RESULT_CLAIM_MARKERS = (
    "读数显示",
    "读数是",
    "结果是",
    "方向是",
    "指向",
    "已经找到",
    "已经打开",
    "已经到达",
    "成功了",
)


@dataclass(frozen=True, slots=True)
class NumericV2TurnWorkflowResult:
    """Public workflow result returned to interface layer after model calls and atomic turn commit."""  # noqa: DOCSTRING_CJK

    stored: NumericV2StoredSession
    outcome: TurnOutcomeV2
    performance: dict[str, Any]
    display_binding: Mapping[str, str]
    diagnostics: Mapping[str, Any]


# Re-export extracted workflow helpers on the facade module for caller and monkeypatch compatibility.
from ._numeric_v2_workflow_guards import (
    _review_denies_narration_only_offer,
    _review_mislabels_explicit_player_movement,
    _player_action_projection_conflicts_with_review,
    _safe_degrade_conflicting_scene_update,
    _safe_drop_invalid_scene_update,
    _safe_drop_invalid_offer,
    _suggestion_has_unproven_result_claim,
    _prefilter_suggestion_candidates,
    _drop_completed_action_suggestions,
    _drop_undelivered_display_suggestions,
    _drop_reported_unsafe_suggestions,
    _review_with_deadline,
    generate_validated_opening,
    _output_retry_hint,
    _transition_review_failure_context,
    _actor_rewrite_candidate_context,
    _transition_boundary_repair_context,
)
from ._numeric_v2_workflow_recovery import (
    _add_elapsed_ms,
    _TERMINAL_TASK_CUE,
    _has_terminal_request_cue,
    _transition_repair_draft,
    _terminal_new_question_markers,
    _actor_fact_evidence_text,
    _recover_actor_fact_quote_format,
    _expand_grouped_actor_fact_quote,
    _has_new_review_facts,
    _project_authored_transition_text,
    _authored_transition_recovery,
    _pending_offer_acceptance_path,
    _authored_offer_visible,
    _authored_offer_is_canonical_content,
    _cited_dialogue_recovery,
    _cited_player_authority_crop,
    _unmarked_authored_offer,
    _silent_choice_input,
    _pending_silent_receipt,
    _confirmed_authored_acceptance,
    _preserve_pending_acceptance_suggestion,
    _insert_verified_offer_acceptance_suggestion,
    _evaluation_without_evaluator,
    _shared_agreement_requirement,
    _can_combine_ordinary_turn,
    _confirmation_only_acceptance,
    _committed_legacy_scene_ready,
    _receipt_acceptance_only,
    _committed_natural_ending_review_redundant,
    _increment_actor_attempts,
    _generate_actor_turn_with_output_retry,
    invitation_recovery_contract,
    _authored_invitation_recovery,
    _review_authored_invitation,
    _execute_reinvitation,
    _log_workflow_timing,
    _commit_program_delivery,
    _checkpoint_invitation,
)
from . import _numeric_v2_workflow_turn as _workflow_turn_mod

# Populate runtime annotation namespace for self-facade result dataclass while
# keeping submodule imports strictly acyclic for standalone module loading.
_workflow_turn_mod.NumericV2TurnWorkflowResult = NumericV2TurnWorkflowResult  # type: ignore[attr-defined]


async def execute_numeric_v2_turn(
    *,
    config_manager: Any,
    runtime: NumericV2Runtime,
    current: NumericV2StoredSession,
    turn: TurnRequestV2,
    ensure_current_binding: Callable[[Any], Mapping[str, str]],
    before_commit: Callable[[], Awaitable[None]] | None = None,
    diagnostics_sink: dict[str, Any] | None = None,
) -> NumericV2TurnWorkflowResult:
    """Bound model work, offer ready progress, and safely deliver after a rejected draft."""
    diagnostics = diagnostics_sink if diagnostics_sink is not None else {}
    diagnostics.clear()
    result = None
    status, error_type = "failed", None
    with turn_latency_scope() as latency, text_trace_scope(
            "turn", state_before=trace_state(current.session), turn=turn), bounded_model_calls() as calls:
        try:
            if turn.input_source == "reinvite":
                result = await _execute_reinvitation(config_manager=config_manager, runtime=runtime, current=current, turn=turn,
                    ensure_current_binding=ensure_current_binding, before_commit=before_commit)
                diagnostics.update(result.diagnostics)
                result = replace(result, diagnostics=diagnostics)
                status = "completed"
                return result
            if turn.input_source == "accept_invitation" and (
                    turn.message or not runtime.engine.invitation_acceptance_route(
                        current.session, ledger_events=current.ledger_events)):
                # 无效控件在读取人设或调用模型前拒绝，不能降级成空的普通聊天回合。
                raise NumericV2RuntimeError("numeric_invitation_acceptance_not_available")
            # The Session stores the name it started with; resolve by character_id first so a
            # renamed character keeps reading its own card instead of a name that no longer exists.
            # Freeze the resolved binding and complete persona under the character lifecycle
            # lock so a rename cannot split the card snapshot from its memory supplements.
            # The lock never spans a model call.
            async with character_config_mutation_lock:
                generation_binding = ensure_current_binding(current.session)
                actor = NumericV2Actor(
                    config_manager,
                    catgirl_name=str(generation_binding.get("catgirl_name") or ""),
                    character_id=str(generation_binding.get("character_id") or ""),
                )
                generation_profile = actor._character_profile()
            commit_options = dict(runtime=runtime, current=current, ensure_current_binding=ensure_current_binding,
                before_commit=before_commit, actor=actor, generation_binding=generation_binding,
                generation_profile=generation_profile, diagnostics=diagnostics)
            checkpoint = _checkpoint_invitation(runtime, current, turn)
            if checkpoint is not None:
                stored, outcome, performance, binding = await _commit_program_delivery(
                    **commit_options, outcome=checkpoint[0], performance=checkpoint[1])
                diagnostics.update(completed=True, program_progress_invitation=True)
                result = NumericV2TurnWorkflowResult(stored, outcome, performance, binding, diagnostics)
            else:
                try:
                    result = await _execute_numeric_v2_turn(
                        config_manager=config_manager, runtime=runtime, current=current, turn=turn,
                        ensure_current_binding=ensure_current_binding, before_commit=before_commit,
                        diagnostics_sink=diagnostics,
                        generation_context=(generation_binding, generation_profile),
                    )
                except (NumericV2ActorUnavailableError, NumericV2EvaluatorUnavailableError):
                    # No model is configured or reachable: nothing was drafted, so
                    # the player keeps the input and sees the configuration error.
                    raise
                except (NumericV2ActorError, NumericV2EvaluatorError, NumericV2ModelCallLimitError) as exc:
                    # A failed draft contributes no values, facts or transition authorization.
                    # Cancellation, stale revisions, identity and storage failures still propagate.
                    outcome = runtime.prepare_turn(current, turn, (), condition_narrations_enabled=False,
                                                   hold_current_scene=True)
                    blocked = runtime.engine.blocked_player_handoffs(
                        current.session,
                        authorized_handoff_keys=tuple(diagnostics.get("authorized_player_handoffs") or ()),
                        ledger_events=current.ledger_events,
                    )
                    item = next((names[0] for names in blocked.values() if names), "")
                    performance = safe_pause_performance(outcome.session.dialogue_policy, pending_handoff_item=item)
                    outcome, performance = runtime.engine.finalize_transition_offer_state(
                        outcome, performance, new_offer=False,
                        invalidate_previous_offer=turn.input_source == "accept_invitation")
                    outcome = replace(outcome, ledger_event={**outcome.ledger_event, "delivery_fallback": str(exc)})
                    stored, outcome, performance, binding = await _commit_program_delivery(
                        **commit_options, outcome=outcome, performance=performance)
                    diagnostics.update(completed=True, safe_delivery_fallback=True, fallback_reason=str(exc))
                    if item:
                        diagnostics["handoff_pending_feedback"] = True
                    trace_event("turn.safe_delivery", reason=str(exc), performance=performance)
                    result = NumericV2TurnWorkflowResult(stored, outcome, performance, binding, diagnostics)
            trace_event("turn.committed", state_after=trace_state(result.stored.session),
                        performance=result.performance, ledger_event=result.stored.ledger_events[-1],
                        stored_performance=result.stored.session.performance_history[-1])
            status = "safe_fallback" if diagnostics.get("safe_delivery_fallback") else "completed"
            return result
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
            error_type = type(exc).__name__
            raise
        finally:
            diagnostics["model_calls"] = len(calls.stages)
            diagnostics["model_call_stages"] = list(calls.stages)
            measured = latency.snapshot()
            measured.update(status=status, error_type=error_type)
            diagnostics["latency"] = measured
            diagnostics.setdefault("timings_ms", {})["total_wall"] = measured["total_wall_ms"]
            _log_workflow_timing(current.session.session_id,
                result.stored.session.revision if result is not None else current.session.revision,
                diagnostics)
            trace_event("turn.latency", **measured)
            trace_event("turn.diagnostics", diagnostics=diagnostics)


async def _execute_numeric_v2_turn(
    *,
    config_manager: Any,
    runtime: NumericV2Runtime,
    current: NumericV2StoredSession,
    turn: TurnRequestV2,
    ensure_current_binding: Callable[[Any], Mapping[str, str]],
    before_commit: Callable[[], Awaitable[None]] | None = None,
    diagnostics_sink: dict[str, Any] | None = None,
    generation_context: tuple[Mapping[str, str], str] | None = None,
) -> NumericV2TurnWorkflowResult:
    """Execute Evaluator, Runtime, narrative/recommendation generation, identity revalidation, and atomic commit in fixed order."""  # noqa: DOCSTRING_CJK
    from ._numeric_v2_workflow_turn import _execute_numeric_v2_turn_impl

    return await _execute_numeric_v2_turn_impl(
        config_manager=config_manager,
        runtime=runtime,
        current=current,
        turn=turn,
        ensure_current_binding=ensure_current_binding,
        before_commit=before_commit,
        diagnostics_sink=diagnostics_sink,
        generation_context=generation_context,
    )


__all__ = [
    "NumericV2TurnWorkflowResult",
    "execute_numeric_v2_turn",
    "invitation_recovery_contract",
    "generate_validated_opening",
]
