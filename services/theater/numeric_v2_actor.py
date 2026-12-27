"""Numeric v2 performance orchestration: generate narrative and player-input recommendations together."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import difflib
import inspect
import json
import logging
import re
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from config.prompts.prompts_theater import (
    NUMERIC_V2_CONTEXT_READING_INSTRUCTION,
    NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION,
    NUMERIC_V2_ACTOR_JSON_INSTRUCTION,
    NUMERIC_V2_ACTOR_NARRATION_BREVITY_INSTRUCTION,
    NUMERIC_V2_ACTOR_OPENING_NARRATION_INSTRUCTION,
)
from utils.llm_client import HumanMessage, _normalize_messages, create_chat_llm_async
from .numeric_v2_prompt_mark import theater_system_message
from utils.token_tracker import set_call_type
from .numeric_v2_usage import invoke_with_usage
from .numeric_v2_structured_output import actor_output_schema, response_format_for
from .numeric_v2_options import aload_theater_module_options
from .numeric_v2_trace import trace_event
from .numeric_v2_turn_control import optimized_turn_enabled
from utils.tokenize import count_tokens, truncate_head_tail_tokens, truncate_to_tokens

from .llm_context import (
    CharacterProfileReadError,
    THEATER_BEHAVIOR_PERSONA_FIELDS,
    THEATER_STYLE_PERSONA_FIELDS,
    _load_character_profile,
    _load_player_address,
    theater_persona_field,
)
from .numeric_v2_budget import (
    NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE,
    numeric_v2_actor_budget,
)
from .numeric_v2_action_projection import (
    player_action_projection_for_prompt,
    project_player_action_result,
    reference_player_action_input,
)
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    current_entry_cause,
    current_entry_fixed_narrations,
    EVIDENCE_SCOPE_RULE,
    SUGGESTION_EVIDENCE_RULE,
    PLAYER_ACTION_EXECUTION_RULE,
    PLAYER_ACTION_LANGUAGE_RULE,
    PLAYER_ACTION_PROJECTION_RULE,
    PLAYER_ACTION_PROJECTION_SUMMARY,
    SCENE_ENTRY_STATE_RULE,
    HISTORY_EVIDENCE_RULE,
    BRIDGE_DELIVERY_REFERENCE_RULE,
    history_evidence,
    history_lookup_note,
    current_scene_history_index,
    current_scene_records,
    pending_transition_performance,
    pending_transition_record,
    recorded_silent_choice,
    recorded_transition_offer,
    project_contract_boundaries,
    prompt_data_block,
    prompt_data_block_payload,
    render_prompt_context,
    scene_narrative_focus,
    scene_narrative_summary,
    scene_opening_text,
    public_entry_state,
    public_player_fact_evidence,
    silent_exit_allowed,
    transition_delivery_references,
)
from .numeric_v2_fixed_narration import ENTRY_TRIGGER_ACTION_RULE, actor_note, add_entry, displayed_ids, has_pending_entry
from .numeric_v2_identity import numeric_v2_cast_binding, numeric_v2_catgirl_binding, numeric_v2_authoring_names
from .numeric_v2_actor_output import (
    NumericV2ActorError,
    NumericV2ActorOutputError,
    NumericV2ActorUnavailableError,
    _parse_actor_suggestions,
    _parse_output,
    _sentence_units,
    _text_is_covered,
)
from .numeric_v2_performance import (
    content_blocks,
    is_current_scene_speech,
    performance_content_blocks,
    performance_fingerprint,
    scene_narration_text,
    transition_source_dialogue_policy,
)
from .numeric_v2_runtime import (
    PLAYER_ADDRESS_BOUNDARY_CHARS,
    current_visit_started_revision,
    NumericV2Engine,
    ScriptSessionV2,
    TurnOutcomeV2,
)
from config.prompts.prompts_theater import NUMERIC_V2_PENDING_OFFER_PROMPT_LABEL as _PENDING_OFFER_PROMPT_LABEL


NUMERIC_V2_ACTOR_TIMEOUT_SECONDS = 35.0
NUMERIC_V2_ACTOR_TURN_MAX_OUTPUT_TOKENS = 1000
NUMERIC_V2_ACTOR_OPENING_MAX_OUTPUT_TOKENS = 1200
NUMERIC_V2_ACTOR_TRANSITION_MAX_OUTPUT_TOKENS = 1700
NUMERIC_V2_ACTOR_SUGGESTION_FILL_MAX_OUTPUT_TOKENS = 260
NUMERIC_V2_ACTOR_SLOW_CALL_SECONDS = 15.0
NUMERIC_V2_PREVIOUS_SCENE_TAIL_MAX_BLOCKS = 2
NUMERIC_V2_PREVIOUS_SCENE_TAIL_MAX_TOKENS = 80
_RESTRICTED_KNOWLEDGE_SCOPE = (
    "仅可读取 current_story_beat、recent_context、player_input 与 acting_context 明确允许的公开信息；"
    "其中人物陈述与可观察状态按各自来源核对，不把推测变成确定知识；"
    "其余身份、历史和关系未知。"
)
_ACTOR_IDENTITY_RULE = (
    "catgirl和player只是角色槽位，不能从catgirl或player槽位推断性别；"
    "姓名、人格与性别按对应明确设定，不把槽位名或缺名指代当姓名自报。"
)
_STYLE_ONLY_PERSONA_FIELDS = THEATER_STYLE_PERSONA_FIELDS
_PERSONA_TONE_FIELDS = frozenset({"性格", "核心特质", "核心特点"})

logger = logging.getLogger(__name__)


# Re-export extracted actor helpers on the facade module for caller and monkeypatch compatibility.
from ._numeric_v2_actor_context import (
    _output_schema_instruction,
    _staged_fact_prompt_fields,
    _completion_fact_prompt_context,
    _route_fact_prompt_context,
    _RELATIONSHIP_STAGES,
    _RELATIONSHIP_STAGE_LABELS,
    _RELATIONSHIP_RESPONSE_CONTRACTS,
    _capability_labels,
    _CAPABILITY_LABEL_RULE,
    _relationship_metric_stage,
    _relationship_control,
    _story_context_for_actor,
    _project_player_address,
    _PLAYER_AUTHORED_PERFORMANCE_KEYS,
    _assert_no_unknown_player_address_leak,
    _acting_context,
    _author_entry_situation,
    _author_entry_prompt_text,
    _role_prompt_text,
    _blocks_to_performance,
    _prompt_container,
    _json_tokens,
    _history_row,
    _source_response_tail,
    _current_scene_history_row,
    _history,
    _story_so_far_row_text,
    _story_so_far_text,
    _staged_history_evidence_ref,
    _current_scene_fact_index,
)
from ._numeric_v2_actor_guards import (
    _player_input_repeats_recent_context,
    _performance_text,
    _repeats_player_dialogue,
    _is_repeated_performance,
    _performance_variants,
    _is_high_confidence_repeated_performance,
    _is_short_stable_dialogue,
    _can_defer_dialogue_repetition,
    _timeline_visit_id,
    _repeats_earlier_session_performance,
    _transition_source_repeats_previous,
    _stale_transition_narration,
    _replays_entry_original,
    _soft_pacing,
    _beat_for_actor,
    _acting_contract_for_actor,
    _character_state_for_actor,
    _acting_contract_restricts_knowledge,
    _chapter_title_for_actor,
    _profile_field,
    _profile_self_reference_tokens,
    _profile_for_acting_contract,
    actor_visible_profile,
    _assert_acting_contract_output,
    _deduplicate_scene_update,
    _trim_entry_narration_echo,
    _deduplicate_transition_bridge_prefix,
    _opening_beat_for_actor,
    _next_scene_preview_for_actor,
    _next_scene_summary_text,
    _actor_can_offer_transition,
    _allows_local_suggestions_before_ending,
    _suggestion_source_text,
    _authored_entry_player_inputs,
    _suggestion_hard_boundaries,
    _hard_boundary_system_instruction,
    _SUGGESTION_FORMAT_RULE,
    _SUGGESTION_PLAYER_FACT_RULE,
    _suggestion_fill_messages,
    _transition_contract_for_actor,
    _uses_single_ending_response,
)
from ._numeric_v2_actor_prompts import (
    _AUTHOR_BEHAVIOR_PERMISSION_RULE,
    _PLAYER_AUTHORIZATION_RULE,
    _ACTOR_EXPRESSION_RULE,
    _ACTOR_STATE_RULE,
    _ACTOR_DRAMATIZATION_RULE,
    _system_prompt,
    _messages_tokens,
    _ensure_actor_messages_fit,
    _remaining_history_evidence,
    _prompt_token_counter,
    _HistoryEvidenceExpander,
    _fit_turn_prompt_data,
    _fit_simple_turn_prompt_data,
    _log_prompt_diagnostics,
    _opening_messages,
)
from ._numeric_v2_actor_turn_messages import (
    _append_draft_repair,
    _transition_prompt_data,
    _has_unconfirmed_stage_claim,
    _generation_source_scope,
    _turn_messages,
)


async def _model_config(config_manager: Any) -> dict[str, Any]:
    getter = getattr(config_manager, "aget_model_api_config", None) or getattr(config_manager, "get_model_api_config", None)
    if getter is None:
        raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable")
    try:
        value = getter("conversation")
        config = await value if inspect.isawaitable(value) else value
    except Exception as exc:
        raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable") from exc
    if not isinstance(config, Mapping) or not str(config.get("model") or "").strip() or not str(config.get("base_url") or "").strip():
        raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable")
    return dict(config)


class NumericV2Actor:
    """Orchestrate Actor narrative, recommendations, and transition intent without Session write authority."""  # noqa: DOCSTRING_CJK

    def __init__(self, config_manager: Any, catgirl_name: str | None = None, character_id: str | None = None):
        self.config_manager = config_manager
        # A cast Session performs as another installed character. The name always comes from a
        # server-resolved Session binding, so it is optional and never taken from client input.
        self.catgirl_name = str(catgirl_name or "").strip() or None
        # The immutable id this Actor performs as: reading the name through it keeps a rename
        # during the turn on the same card instead of a name that no longer exists.
        self.character_id = str(character_id or "").strip() or None
        # Count actual provider requests by this Actor instance; narrative resampling and lightweight recommendation calls count separately.
        self.provider_call_count = 0
        # Distinguish recommendation triggers from real provider cost to identify optimization opportunities in stress testing.
        self.suggestion_fill_attempt_count = 0
        self.suggestion_fill_provider_call_count = 0
        self.suggestion_fill_reason_counts = {
            "invalid_or_missing": 0,
        }
        self.base_suggestion_parse_counts: dict[str, int] = {}
        # Record structured-field adherence only, without candidate text or provider retries for missing fields.
        self.base_fact_candidate_parse_counts: dict[str, int] = {}

    def _character_profile(self) -> str:
        """Read the bound character's server-side persona summaries only; accept no client character names."""  # noqa: DOCSTRING_CJK

        if self.character_id:
            # A confirmed character may legitimately have no persona fields; a binding id that
            # cannot resolve, or a card that cannot be read after it resolved, must stop
            # generation instead of posing as a confirmed empty persona. The id is resolved and
            # its card read from one strict snapshot, never from a separately resolved old name.
            try:
                return _load_character_profile(
                    self.config_manager,
                    "",
                    require_card=True,
                    character_id=self.character_id,
                )
            except CharacterProfileReadError as exc:
                raise NumericV2ActorUnavailableError("numeric_v2_actor_character_unavailable") from exc
        try:
            name = self._persona_catgirl_name()
        except NumericV2ActorUnavailableError:
            return ""
        if not name:
            return ""
        return _load_character_profile(self.config_manager, name)

    def _current_catgirl_name(self) -> str:
        if self.character_id:
            return self._name_for_character_id()
        if self.catgirl_name:
            return self.catgirl_name
        try:
            return numeric_v2_authoring_names(self.config_manager)["catgirl_name"]
        except Exception as exc:
            raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable") from exc

    def _persona_catgirl_name(self) -> str:
        """Name the persona may be read by; empty when a bound character id no longer resolves."""

        if self.character_id:
            # Reading by the turn-start name would hand the request whoever reuses that name now, so a
            # binding that stopped resolving fails generation instead of falling back by name.
            return self._name_for_character_id()
        if self.catgirl_name:
            return self.catgirl_name
        try:
            return numeric_v2_authoring_names(self.config_manager)["catgirl_name"]
        except Exception as exc:
            raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable") from exc

    def _name_for_character_id(self) -> str:
        """Resolve the display name of the bound character by id, so renames keep the card readable."""

        try:
            current = numeric_v2_catgirl_binding(self.config_manager)
            if str(current.get("character_id") or "") == self.character_id:
                return str(current.get("catgirl_name") or "")
            return str(numeric_v2_cast_binding(self.config_manager, self.character_id)["catgirl_name"])
        except Exception as exc:
            # An unresolvable bound id is a retryable generation failure; falling back by name
            # would hand the turn to whoever now owns that display name.
            raise NumericV2ActorUnavailableError("numeric_v2_actor_character_unavailable") from exc

    async def _ensure_suggestions(
        self,
        *,
        allow_fill: bool = True,
        performance: Mapping[str, Any],
        player_input: str,
        catgirl_name: str,
        max_input_tokens: int,
        hard_boundaries: list[str] | tuple[str, ...] = (),
        scene_changed: bool = False,
    ) -> list[str]:
        """Keep usable recommendations; optionally fill missing suggestions/incomplete new-invitation acceptance once."""  # noqa: DOCSTRING_CJK

        raw_suggestions = [
            str(item).strip()
            for item in performance.get("suggested_inputs") or []
            if str(item).strip()
        ]
        normalized_player_input = " ".join(str(player_input or "").split())
        suggestions = [
            item
            for item in raw_suggestions
            if " ".join(item.split()) != normalized_player_input
        ]
        repeated_input_count = len(raw_suggestions) - len(suggestions)
        if repeated_input_count:
            self.base_suggestion_parse_counts["repeats_player_input"] = (
                self.base_suggestion_parse_counts.get("repeats_player_input", 0)
                + repeated_input_count
            )
        transition_offered = performance.get("transition_offered") is True
        # Ordinary single recommendations display immediately; new invitations may have deferral only and still use structured acceptance completion.
        if len(suggestions) in {2, 3} or (len(suggestions) == 1 and not transition_offered):
            return suggestions
        if not allow_fill:
            # Recommendation completion disabled: make no extra call; display Actor's actual output.
            # Add this key only when needed, leaving existing cause statistics unchanged when enabled.
            self.suggestion_fill_reason_counts["disabled"] = (
                self.suggestion_fill_reason_counts.get("disabled", 0) + 1)
            return suggestions
        self.suggestion_fill_attempt_count += 1
        self.suggestion_fill_reason_counts["invalid_or_missing"] += 1
        provider_calls_before = self.provider_call_count
        try:
            filled = await self._invoke(
                _suggestion_fill_messages(
                    catgirl_name=catgirl_name,
                    performance=performance,
                    player_input=player_input,
                    max_tokens=max_input_tokens,
                    transition_offered=transition_offered,
                    after_scene_change=scene_changed,
                    hard_boundaries=hard_boundaries,
                ),
                suggestions_only=True,
                transition_suggestions_only=transition_offered,
                max_input_tokens=max_input_tokens,
                max_output_tokens=NUMERIC_V2_ACTOR_SUGGESTION_FILL_MAX_OUTPUT_TOKENS,
            )
        except NumericV2ActorError as exc:
            # Recommendation failure cannot roll back narrative; retain even one existing valid suggestion,
            # preventing auxiliary-call glitches clearing every button.
            logger.warning(
                "Numeric v2 Actor suggestion fill failed: reason=%s",
                str(exc),
            )
            return suggestions
        finally:
            self.suggestion_fill_provider_call_count += max(
                0,
                self.provider_call_count - provider_calls_before,
            )
        filled_suggestions = [
            str(item).strip()
            for item in filled.get("suggested_inputs") or []
            if str(item).strip()
            and " ".join(str(item).split()) != normalized_player_input
        ]
        if filled_suggestions:
            return filled_suggestions
        return suggestions

    async def generate_opening(
        self,
        *,
        engine: NumericV2Engine,
        actor_budget_profile: str = NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE,
        retry_hint: str = "",
        allow_suggestion_fill: bool = False,
        character_profile: str | None = None,
    ) -> dict[str, Any]:
        actor_budget = numeric_v2_actor_budget(actor_budget_profile)
        profile = (
            self._character_profile()
            if character_profile is None
            else str(character_profile)
        )
        catgirl_name = self._current_catgirl_name()
        configured_address = _load_player_address(self.config_manager)
        player_address_known = bool(engine.story["initial_state"]["player_address_known"])
        player_address = _project_player_address(
            configured_address,
            known=player_address_known,
        )
        start_node = engine.nodes[str(engine.story["start_node_id"])]
        start_cast = NumericV2CastProjection.from_story(
            engine.story,
            player_name=player_address,
            catgirl_name=catgirl_name,
        )
        start_contract = _acting_contract_for_actor(start_cast, start_node["story_beat"])
        opening_dialogue_policy = str(
            start_contract.get("dialogue_policy") or "required"
        )
        entry_inputs = _authored_entry_player_inputs(start_cast, start_node["story_beat"])
        performance = await self._invoke(
            _opening_messages(
                engine,
                profile,
                catgirl_name,
                player_address,
                player_address_known,
                max_tokens=actor_budget["input_max_tokens"],
                retry_hint=retry_hint,
                condition_narrations_enabled=(await aload_theater_module_options())["review"],
            ),
            opening_required=True,
            max_input_tokens=actor_budget["input_max_tokens"],
            max_output_tokens=NUMERIC_V2_ACTOR_OPENING_MAX_OUTPUT_TOKENS,
            dialogue_policy=opening_dialogue_policy,
            author_entry_choices=entry_inputs is not None,
        )
        if entry_inputs is not None:
            performance = {**performance, "suggested_inputs": entry_inputs}
        _assert_acting_contract_output(
            performance,
            character_profile=profile,
            acting_contract=start_contract,
        )
        _assert_no_unknown_player_address_leak(
            performance,
            player_address=configured_address,
            player_address_known=player_address_known,
        )
        performance = dict(performance)
        # Submit valid primary-call recommendations directly; fill missing/malformed buttons once, avoiding fixed extra opening calls.
        performance["suggested_inputs"] = await self._ensure_suggestions(
            allow_fill=allow_suggestion_fill and entry_inputs is None,
            performance=performance,
            player_input="",
            catgirl_name=catgirl_name,
            max_input_tokens=actor_budget["input_max_tokens"],
            hard_boundaries=_suggestion_hard_boundaries(
                start_cast,
                start_node["story_beat"],
                include_opening_only=True,
                relationship_boundary=str(
                    _relationship_control(
                        engine,
                        start_node,
                        engine.story["initial_state"]["metrics"],
                    ).get("response_contract")
                    or ""
                ),
            ),
        )
        return performance

    async def generate_turn(
        self,
        *,
        engine: NumericV2Engine,
        session: ScriptSessionV2,
        outcome: TurnOutcomeV2,
        player_input: str,
        character_profile: str | None = None,
        retry_hint: str = "",
        input_source: str = "freeform",
        recent_ledger_events: tuple[Mapping[str, Any], ...] = (),
        history_lookup: Mapping[str, Any] | None = None,
        allow_suggestion_fill: bool = False,
        approved_completion_facts: tuple[Mapping[str, Any], ...] = (),
        draft_repair_context: Mapping[str, Any] | None = None,
        defer_dialogue_repetition: bool = False,
        combined_evaluation: bool = False,
        combined_history_lookup: bool = False,
        wrong_exit_offer_quote: str = "",
        exit_mismatch_reason: str = "",
        progress_direction: str = "",
        unconfirmed_departure_quote: str = "",
        current_scene_task: Mapping[str, Any] | None = None,
        departure_attempt_observed: bool = False,
        transition_source: Mapping[str, Any] | None = None,
        source_delivery_task: Mapping[str, Any] | None = None,
        draft_provenance_sink: dict[str, Any] | None = None,
        blocked_player_handoffs: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, Any]:
        if draft_provenance_sink is not None:
            draft_provenance_sink.clear()
        entry_provenance: dict[str, Any] | None = {} if draft_provenance_sink is not None else None
        # Workflow may freeze actual persona text used this turn, enabling precommit validation against the same generation.
        profile = (
            self._character_profile()
            if character_profile is None
            else str(character_profile)
        )
        # Prefer the server-resolved current name on this Actor; the Session binds the name it
        # started with and can be stale after a rename, while this Actor still carries the same
        # immutable character id for later commit validation.
        catgirl_name = self.catgirl_name or str(session.catgirl_binding.get("catgirl_name") or "").strip() or self._current_catgirl_name()
        configured_address = str(
            session.catgirl_binding.get("player_address")
            or _load_player_address(self.config_manager)
        ).strip()
        player_address_known = session.player_address_known
        player_address = _project_player_address(
            configured_address,
            known=player_address_known,
        )
        route_changed = (
            outcome.ledger_event["from_node_id"]
            != outcome.ledger_event["to_node_id"]
        )
        if transition_source is not None and not route_changed:
            raise NumericV2ActorOutputError("numeric_v2_actor_transition_tail_invalid")
        reinvitation = input_source == "reinvite" and not route_changed
        source = engine.nodes[str(outcome.ledger_event["from_node_id"])]
        target = engine.nodes[str(outcome.ledger_event["to_node_id"])]
        cast = NumericV2CastProjection.from_story(
            engine.story,
            player_name=player_address,
            catgirl_name=catgirl_name,
        )
        # Finalization only needs the formal target opening; ordinary turns consume no target beat here.
        target_opening = (
            scene_opening_text(cast.value(target["story_beat"]))
            if route_changed
            else ""
        )
        transition_contract = (
            _transition_contract_for_actor(
                cast,
                outcome.transition_contract,
                target_opening=target_opening,
            )
            if route_changed
            else {}
        )
        authored_bridge = str(
            transition_contract.get("bridge_scene_narration") or ""
        ).strip()
        # Author-marked route where the program plays the complete target entry text.
        # Absent/false and already-displayed entries keep the old path.
        fixed_entry_only = bool(
            route_changed
            and transition_contract.get("fixed_entry_only") is True
            and has_pending_entry(target, session)
            # Target-scene policy: the session carries the node just entered.
            # Natural endings included: the author mark itself decides the program owns the entry.
            and outcome.session.dialogue_policy in {"optional", "forbidden"}
        )
        # All formal transitions use compact four-text contracts, Runtime-defined labels, and history-adapted text.
        source_transition_dialogue_policy = transition_source_dialogue_policy(
            str(outcome.ledger_event.get("source_transition_dialogue_policy") or session.dialogue_policy)
        )
        actor_budget = numeric_v2_actor_budget(session.actor_budget_profile)
        natural_ending = (route_changed and outcome.session.status == "ended"
                          and outcome.ledger_event.get("natural_ending_ready") is True and not fixed_entry_only)
        combined_history: list[str] = []
        combined_player_inputs: list[tuple[int, str]] = []
        next_scene_preview = None if route_changed else _next_scene_preview_for_actor(
            engine, cast, source, outcome.session.metrics, facts=outcome.session.story_state["facts"],
            departure_blocker=outcome.departure_blocker,
        )
        if _has_unconfirmed_stage_claim(outcome, player_input, input_source, unconfirmed_departure_quote):
            next_scene_preview = {"status": "departure_pending"}
        local_suggestions_only = (
            not route_changed and not reinvitation and outcome.session.status == "active"
            and (next_scene_preview or {}).get("status") == "runtime_unresolved"
            and _allows_local_suggestions_before_ending(engine, source, outcome.session.dialogue_policy)
        )
        suppress_suggestions = (not route_changed and not reinvitation
                                and (next_scene_preview or {}).get("status") != "after_acceptance_only"
                                and not local_suggestions_only)
        entry_inputs = (
            _authored_entry_player_inputs(cast, target["story_beat"])
            if route_changed and outcome.session.status != "ended"
            else None
        )
        performance = await self._invoke(
            _turn_messages(
                engine,
                session,
                outcome,
                player_input,
                profile,
                catgirl_name,
                player_address,
                player_address_known,
                retry_hint,
                input_source,
                # Ledger identifies original proposal records only, never exposing whole hidden state to Actor.
                recent_ledger_events,
                history_lookup,
                outcome.ledger_event.get("player_action_projection"),
                approved_completion_facts,
                draft_repair_context=draft_repair_context,
                combined_evaluation=combined_evaluation,
                combined_history_lookup=combined_history_lookup,
                combined_history=combined_history if combined_evaluation else None,
                combined_player_inputs=combined_player_inputs if combined_evaluation else None,
                fixed_entry_only=fixed_entry_only,
                next_scene_preview=next_scene_preview,
                wrong_exit_offer_quote=wrong_exit_offer_quote,
                exit_mismatch_reason=exit_mismatch_reason,
                progress_direction=progress_direction,
                unconfirmed_departure_quote=unconfirmed_departure_quote,
                current_scene_task=current_scene_task,
                departure_attempt_observed=departure_attempt_observed,
                transition_source=transition_source,
                source_delivery_task=source_delivery_task,
                blocked_player_handoffs=blocked_player_handoffs,
            ),
            transition_required=route_changed,
            transition_tail_only=transition_source is not None,
            bridge_required=bool(transition_contract.get("bridge_required", True)),
            max_input_tokens=actor_budget["input_max_tokens"],
            max_output_tokens=(
                NUMERIC_V2_ACTOR_TRANSITION_MAX_OUTPUT_TOKENS
                if route_changed
                else NUMERIC_V2_ACTOR_TURN_MAX_OUTPUT_TOKENS
            ),
            dialogue_policy=outcome.session.dialogue_policy,
            source_dialogue_policy=source_transition_dialogue_policy,
            target_dialogue_policy=outcome.session.dialogue_policy,
            natural_ending=natural_ending,
            single_ending_response=transition_source is None and _uses_single_ending_response(
                natural_ending, outcome.session.dialogue_policy, authored_bridge),
            entry_narration=route_changed and has_pending_entry(target, session),
            entry_trigger_required=(route_changed and has_pending_entry(target, session) and not fixed_entry_only
                                    and outcome.session.status != "ended"),
            fixed_entry_only=fixed_entry_only,
            author_entry_choices=entry_inputs is not None,
            suppress_transition_offer=(not route_changed and not reinvitation
                and not _actor_can_offer_transition(next_scene_preview or {}, outcome.session.dialogue_policy)),
            ordinary_entry_bridge=str((next_scene_preview or {}).get("entry_movement") or ""),
            suppress_suggestions=suppress_suggestions,
            reinvitation_only=reinvitation,
            combined_metric_ids=tuple(engine.metric_schema) if combined_evaluation else None,
            combined_history_lookup=combined_history_lookup,
            fact_candidates_expected=(
                transition_source is None and bool(engine.pending_natural_ending_fact_targets(outcome)) if route_changed else
                not reinvitation and bool(engine.scene_fact_targets(str(source["id"])))
            ),
            **({"draft_provenance_sink": entry_provenance} if entry_provenance is not None else {}),
        )

        if combined_evaluation:
            performance["_turn_visible_history"] = combined_history
            performance["_turn_visible_player_inputs"] = combined_player_inputs
        if reinvitation and (
            performance.get("scene_narration") or performance.get("fact_candidates")
        ):
            # Parser 将 scene_update 规范为 scene_narration；去重前拒绝，不能靠删掉旧句掩盖控制越界。
            raise NumericV2ActorOutputError("numeric_v2_actor_reinvitation_state_update")
        if entry_inputs is not None:
            performance = {**performance, "suggested_inputs": entry_inputs}
        if route_changed:
            if transition_source is not None:
                performance["source_performance"] = str(transition_source.get("performance") or "")
                if transition_source.get("scene_narration"):
                    performance["source_scene_narration"] = transition_source["scene_narration"]
            # Runtime builds commit contracts before ownership/persona/fact validation.
            performance = engine.finalize_transition_performance(
                outcome,
                performance,
                target_opening=target_opening,
                bridge_required=bool(transition_contract.get("bridge_required")),
                bridge_scene_narration=authored_bridge,
                source_dialogue_policy=source_transition_dialogue_policy,
                target_dialogue_policy=outcome.session.dialogue_policy,
            )
            if transition_source is not None and transition_source.get("fixed_narrations"):
                performance["segments"][0]["fixed_narrations"] = deepcopy(transition_source["fixed_narrations"])
            segments = performance.get("segments")
            source_segment = segments[0] if isinstance(segments, list) and len(segments) == 3 else {}
            target_segment = segments[2] if isinstance(segments, list) and len(segments) == 3 else {}
            # Normalize this new draft only; do not reinterpret saved history.
            # Keep the server original intact and remove exact edge echoes only
            # when independent scene narration remains. Partial quotes stay.
            _trim_entry_narration_echo(target_segment)
            # Persona contracts inspect neko text on both sides only; Workflow reviews dynamic narration's facts/stage boundaries holistically.
            source_output = {"performance": source_segment.get("performance", "")}
            target_output = {"performance": target_segment.get("performance", "")}
            target_text = "".join(str(target_output["performance"]).split())
            _assert_acting_contract_output(
                source_output,
                character_profile=profile,
                acting_contract=_acting_contract_for_actor(cast, source["story_beat"]),
            )
            _assert_acting_contract_output(
                target_output,
                character_profile=profile,
                acting_contract=_acting_contract_for_actor(cast, target["story_beat"]),
            )
        else:
            _assert_acting_contract_output(
                performance,
                character_profile=profile,
                acting_contract=_acting_contract_for_actor(cast, source["story_beat"]),
            )
        _assert_no_unknown_player_address_leak(
            performance,
            player_address=configured_address,
            player_address_known=player_address_known,
            player_input=player_input,
        )
        # Without ordinary first-turn history, opening is the last performance the player saw; repetition protection must cover it.
        if session.performance_history:
            previous_visible_performance = session.performance_history[-1]
            previous_scene_performance = previous_visible_performance
        else:
            previous_visible_performance = session.opening_performance
            previous_scene_performance = previous_visible_performance
            if isinstance(previous_visible_performance.get("performance"), str):
                # Opening environmental narration does not recur in ordinary turns; compare neko text only so long narration cannot dilute repetition.
                previous_visible_performance = {
                    "performance": previous_visible_performance["performance"],
                }
        if not route_changed:
            performance = _deduplicate_scene_update(
                performance,
                previous_scene_performance,
            )
        else:
            performance = _deduplicate_transition_bridge_prefix(
                performance,
                previous_scene_performance,
            )
        from .numeric_v2_repetition import repetition_overlap
        overlap = repetition_overlap(performance, previous_scene_performance)
        trace_event("actor.repetition", **overlap, route_changed=route_changed)
        logger.info("Numeric v2 Actor overlap: session_id=%s revision=%s ngram=%s overlap=%s chars=%s",
                    session.session_id, session.revision, overlap["ngram"], overlap["overlap"], overlap["current_chars"])
        def reject_repeated_output(guard: str) -> None:
            """Record repetition-protection source labels for Workflow retry budgets."""  # noqa: DOCSTRING_CJK

            trace_event(
                "actor.repeated_output_detected",
                guard=guard,
                route_changed=route_changed,
                player_input_repeated=_player_input_repeats_recent_context(
                    player_input,
                    _history(
                        session,
                        max_tokens=actor_budget["history_max_tokens"],
                        max_turns=actor_budget["history_max_turns"],
                    ),
                ),
                has_scene_narration=bool(
                    str(performance.get("scene_narration") or "").strip()
                ),
                transition_offered=performance.get("transition_offered") is True,
                metric_change_count=len(outcome.metric_changes),
                fact_candidate_count=len(performance.get("fact_candidates") or []),
            )
            error = NumericV2ActorOutputError("numeric_v2_actor_repeated_output")
            # Workflow-only repetition-source identifiers never enter public exceptions or plot history.
            error.repetition_guard = guard
            raise error

        # History guards compare Actor replies; player echoes need their own source check.
        if not reinvitation and _repeats_player_dialogue(performance, player_input, route_changed=route_changed):
            reject_repeated_output("player_input")

        if route_changed:
            if _replays_entry_original(performance):
                reject_repeated_output("fixed_narration")
            stale_narration = _stale_transition_narration(performance, session,
                initial_node_id=str(engine.story['start_node_id']), target_node_id=str(target['id']),
                target_is_ending=outcome.session.status == 'ended')
            if stale_narration:
                reject_repeated_output(stale_narration)

        if route_changed and _repeats_earlier_session_performance(
            target_output,
            session,
            route_changed=False,
        ):
            # Check the target independently: a nonempty source must not hide an older same-visit replay.
            reject_repeated_output("transition_target")
        # 用户主动重新索要邀请时允许重述邀请；普通回合与实际转场仍沿用原有重复守卫。
        repeats_earlier = not reinvitation and _repeats_earlier_session_performance(
            performance,
            session,
            route_changed=route_changed,
        )
        stable_short_dialogue = (
            not route_changed
            and not outcome.metric_changes
            and performance.get("transition_offered") is not True
            and not performance.get("fact_candidates")
            and _is_short_stable_dialogue(performance)
        )
        # Apply the existing unchanged-input allowance before either history
        # guard; the older-history guard used to reject it before the last-turn check.
        stable_confirmation = (
            not route_changed
            and not outcome.metric_changes
            and not outcome.ledger_event.get("fact_operations")
            and not outcome.ledger_event.get("routing_fact_operations")
            and "scene_narration" not in performance
            and not performance.get("transition_offered")
            and not performance.get("fact_candidates")
            and count_tokens(_performance_text(performance)) <= 80
            and _player_input_repeats_recent_context(
                player_input,
                _history(
                    session,
                    max_tokens=actor_budget["history_max_tokens"],
                    max_turns=actor_budget["history_max_turns"],
                ),
            )
        )
        # 仅有独立关键复核时，纯对白重复不消耗本轮重生成；下一轮从原文修正措辞。
        deferred_repetition = defer_dialogue_repetition and not route_changed and _can_defer_dialogue_repetition(performance)
        if deferred_repetition and (repeats_earlier or (
            previous_visible_performance and _is_repeated_performance(performance, previous_visible_performance)
        )):
            logger.info("Numeric v2 dialogue repetition deferred: session_id=%s revision=%s",
                        session.session_id, session.revision)
        if repeats_earlier and not stable_short_dialogue and not stable_confirmation and not deferred_repetition:
            logger.warning(
                "Numeric v2 Actor failed: reason=numeric_v2_actor_repeated_session_output session_id=%s revision=%s",
                session.session_id,
                session.revision,
            )
            reject_repeated_output("earlier_session")
        if (
            previous_visible_performance
            and route_changed
            and _transition_source_repeats_previous(
                performance,
                previous_visible_performance,
            )
        ):
            logger.warning(
                "Numeric v2 Actor failed: reason=numeric_v2_actor_repeated_transition_source session_id=%s revision=%s",
                session.session_id,
                session.revision,
            )
            reject_repeated_output("transition_source")
        if previous_visible_performance and route_changed and any(
            _is_repeated_performance(target_output, previous_variant)
            or (len(target_text) >= 24 and target_text == "".join(
                str(previous_variant.get("performance") or "").split()))
            for previous_variant in _performance_variants(previous_visible_performance)
        ):
            # Include long verbatim actions even when their accompanying dialogue is too short for the speech guard.
            reject_repeated_output("transition_target")
        if (
            previous_visible_performance
            and not reinvitation
            and _is_repeated_performance(performance, previous_visible_performance)
        ):
            if stable_confirmation or stable_short_dialogue or deferred_repetition:
                # Repeated identical player input with unchanged state legitimately permits brief acknowledgment.
                logger.debug(
                    "Numeric v2 Actor accepted repeated dialogue: session_id=%s revision=%s",
                    session.session_id,
                    session.revision,
                )
            else:
                logger.warning(
                    "Numeric v2 Actor failed: reason=numeric_v2_actor_repeated_output session_id=%s revision=%s",
                    session.session_id,
                    session.revision,
                )
                reject_repeated_output("previous_performance")
        # After deterministic narrative validation, keep usable recommendations from the same Actor call;
        # opening, proposed-transition, and formal-transition paths retain valid suggestions, completing only anomalies once.
        performance = dict(performance)

        def finished_draft() -> dict[str, Any]:
            if entry_provenance and route_changed and draft_provenance_sink is not None:
                segments = performance.get("segments")
                target_narration = (
                    segments[2].get("scene_narration", "")
                    if isinstance(segments, list) and len(segments) == 3 else None
                )
                original_narration = "\n".join(text for text in (
                    entry_provenance["target_scene_narration"], entry_provenance["target_entry_trigger"],
                ) if text)
                # Never reverse a normalization or infer which part was the trigger.
                if target_narration == original_narration:
                    draft_provenance_sink.update(
                        body_fingerprint=performance_fingerprint(performance),
                        entry_fields=dict(entry_provenance),
                    )
            return performance

        if outcome.session.status == "ended" or reinvitation or suppress_suggestions:
            # Endings close input, reinvitation uses a program control, and no-route turns remain freeform.
            performance["suggested_inputs"] = []
            return finished_draft()
        performance["suggested_inputs"] = await self._ensure_suggestions(
            # Explicit author mode already published the program entry text, so the existing
            # filler must produce the buttons even though workflow keeps auto-fill disabled.
            allow_fill=not optimized_turn_enabled()
                       and (allow_suggestion_fill or fixed_entry_only) and entry_inputs is None
                       and not local_suggestions_only,
            performance=performance,
            player_input=player_input,
            catgirl_name=catgirl_name,
            max_input_tokens=actor_budget["input_max_tokens"],
            # Hide consumed old-scene input during transitions only when recommendation completion is actually needed.
            scene_changed=route_changed,
            hard_boundaries=_suggestion_hard_boundaries(
                cast,
                (target if route_changed else source)["story_beat"],
                # Refill responds to the same target opening as the primary
                # reply; ordinary turns must not prolong entry-only limits.
                include_opening_only=route_changed,
                relationship_boundary=str(
                    _relationship_control(
                        engine,
                        target if route_changed else source,
                        session.metrics,
                    ).get("response_contract")
                    or ""
                ),
            ),
        )
        return finished_draft()

    async def _invoke(
        self,
        messages: list[Any],
        *,
        opening_required: bool = False,
        transition_required: bool = False,
        transition_tail_only: bool = False,
        bridge_required: bool = True,
        max_input_tokens: int = 4800,
        max_output_tokens: int = NUMERIC_V2_ACTOR_TURN_MAX_OUTPUT_TOKENS,
        dialogue_policy: str = "required",
        source_dialogue_policy: str = "required",
        target_dialogue_policy: str = "required",
        natural_ending: bool = False,
        single_ending_response: bool | None = None,
        entry_narration: bool = False,
        entry_trigger_required: bool = False,
        fixed_entry_only: bool = False,
        author_entry_choices: bool = False,
        suppress_transition_offer: bool = False,
        ordinary_entry_bridge: str = "",
        suppress_suggestions: bool = False,
        suggestions_only: bool = False,
        transition_suggestions_only: bool = False,
        reinvitation_only: bool = False,
        fact_candidates_expected: bool = False,
        combined_metric_ids: tuple[str, ...] | None = None,
        combined_history_lookup: bool = False,
        entry_part: str = "",
        draft_provenance_sink: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if draft_provenance_sink is not None:
            draft_provenance_sink.clear()
        parser_provenance: dict[str, Any] | None = {} if draft_provenance_sink is not None else None
        if single_ending_response is None:
            single_ending_response = natural_ending and target_dialogue_policy in {"optional", "forbidden"}
        set_call_type("theater_numeric_v2_actor")
        started_at = time.monotonic()
        config_finished_at = started_at
        client_finished_at = started_at
        request_finished_at = started_at
        model_name = ""
        provider_host = ""
        request_stage = "suggestions" if suggestions_only or transition_suggestions_only else "actor"
        try:
            # Total deadlines cover configuration, client creation, network, parsing, and client closure.
            async with asyncio.timeout(NUMERIC_V2_ACTOR_TIMEOUT_SECONDS):
                config_task = asyncio.create_task(_model_config(self.config_manager))
                try:
                    request_messages = await asyncio.to_thread(
                        _ensure_actor_messages_fit, messages, max_tokens=max_input_tokens)
                    cache_ordered = False
                    if optimized_turn_enabled():
                        from .numeric_v2_prompt_cache import cache_ordered_messages
                        ordered = cache_ordered_messages(request_messages)
                        # The extra framing must fit the same admitted wire budget.
                        if _messages_tokens(ordered) <= max_input_tokens:
                            request_messages = ordered
                            cache_ordered = True
                    config = await config_task
                finally:
                    if not config_task.done():
                        config_task.cancel()
                    await asyncio.gather(config_task, return_exceptions=True)
                model_name = str(config.get("model") or "")
                # Log hostnames only, excluding full URLs so query parameters/credentials cannot enter performance logs.
                provider_host = urlsplit(str(config.get("base_url") or "")).netloc
                config_finished_at = time.monotonic()
                client = await create_chat_llm_async(
                    str(config["model"]),
                    str(config["base_url"]),
                    config.get("api_key"),
                    provider_type=config.get("provider_type"),
                    api_protocol=config.get("api_protocol"),
                    timeout=NUMERIC_V2_ACTOR_TIMEOUT_SECONDS,
                    max_retries=0,
                    max_completion_tokens=max_output_tokens,
                    explicit_cache=(
                        cache_ordered
                        and not suggestions_only
                        and not transition_suggestions_only
                    ),
                )
                client_finished_at = time.monotonic()
                async with client:
                    # _ensure_actor_messages_fit already trimmed request_messages to model input budgets.
                    self.provider_call_count += 1
                    # Account separately for every completion/recommendation call; observe provider responses without changing calls/retries.
                    output_schema = actor_output_schema(
                        opening_required=opening_required, transition_required=transition_required,
                        transition_tail_only=transition_tail_only,
                        suggestions_only=suggestions_only, transition_suggestions_only=transition_suggestions_only,
                        reinvitation_only=reinvitation_only,
                        single_ending_response=False if entry_part else single_ending_response,
                        entry_trigger_required=entry_trigger_required and not entry_part,
                        target_dialogue_required=(entry_trigger_required and target_dialogue_policy == "required"
                                                  and not entry_part),
                        fixed_entry_only=fixed_entry_only,
                        author_entry_choices=author_entry_choices,
                        suppress_transition_offer=suppress_transition_offer,
                        suppress_suggestions=suppress_suggestions,
                        fact_candidates_expected=fact_candidates_expected,
                        combined_metric_ids=combined_metric_ids,
                        combined_history_lookup=combined_history_lookup,
                    )
                    if entry_part:
                        fields = ({"bridge_scene_narration", "target_scene_narration"}
                                  if entry_part == "prefix" else {"target_performance", "suggested_inputs"})
                        if entry_part == "prefix" and not transition_tail_only:
                            fields |= {"source_scene_narration", "source_performance", "fact_candidates"}
                        output_schema["properties"] = {
                            key: value for key, value in output_schema["properties"].items() if key in fields
                        }
                        output_schema["required"] = [key for key in output_schema["required"] if key in fields]
                    response = await invoke_with_usage(client, request_messages,
                        stage=request_stage, response_format=response_format_for(
                            config, "theater_actor", output_schema))  # noqa: LLM_INPUT_BUDGET
                    request_finished_at = time.monotonic()
                    suggestion_diagnostics: dict[str, int] = {}
                    fact_candidate_diagnostics: dict[str, int] = {}
                    parsed = _parse_output(
                        getattr(response, "content", None),
                        opening_required=opening_required,
                        transition_required=transition_required,
                        transition_tail_only=transition_tail_only,
                        bridge_required=bridge_required,
                        dialogue_policy=dialogue_policy,
                        source_dialogue_policy=source_dialogue_policy,
                        target_dialogue_policy=target_dialogue_policy,
                        natural_ending=natural_ending,
                        single_ending_response=single_ending_response,
                        entry_narration=entry_narration,
                        entry_trigger_required=entry_trigger_required and not entry_part,
                        suggestions_only=suggestions_only,
                        transition_suggestions_only=transition_suggestions_only,
                        suggestion_diagnostics=suggestion_diagnostics,
                        fact_candidates_expected=fact_candidates_expected,
                        fact_candidate_diagnostics=fact_candidate_diagnostics,
                        reinvitation_only=reinvitation_only,
                        fixed_entry_only=fixed_entry_only,
                        author_entry_choices=author_entry_choices,
                        suppress_transition_offer=suppress_transition_offer,
                        ordinary_entry_bridge=ordinary_entry_bridge,
                        combined_evaluation=combined_metric_ids is not None,
                        combined_history_lookup=combined_history_lookup,
                        entry_part=entry_part,
                        draft_provenance_sink=parser_provenance,
                    )
                    trace_event("actor.parsed", stage=request_stage,
                                result=parsed, suggestion_diagnostics=suggestion_diagnostics,
                                fact_candidate_diagnostics=fact_candidate_diagnostics)
                    if (
                        not suggestions_only
                        and not transition_suggestions_only
                    ):
                        for reason, count in suggestion_diagnostics.items():
                            self.base_suggestion_parse_counts[reason] = (
                                self.base_suggestion_parse_counts.get(reason, 0)
                                + int(count)
                            )
                        for reason, count in fact_candidate_diagnostics.items():
                            self.base_fact_candidate_parse_counts[reason] = (
                                self.base_fact_candidate_parse_counts.get(reason, 0)
                                + int(count)
                            )
        except asyncio.TimeoutError as exc:
            trace_event(
                "actor.failed",
                error_code="numeric_v2_actor_timeout",
                stage=request_stage,
                model=model_name,
                provider_host=provider_host,
            )
            logger.warning(
                "Numeric v2 Actor failed: reason=numeric_v2_actor_timeout stage=%s model=%s provider_host=%s max_output_tokens=%d elapsed=%.3f",
                request_stage,
                model_name,
                provider_host,
                max_output_tokens,
                time.monotonic() - started_at,
            )
            raise NumericV2ActorError("numeric_v2_actor_timeout") from exc
        except NumericV2ActorError as exc:
            reason = str(exc) if str(exc).startswith("numeric_v2_actor_") else type(exc).__name__
            trace_event("actor.failed", error_code=reason)
            logger.warning("Numeric v2 Actor failed: reason=%s", reason)
            raise
        except Exception as exc:
            trace_event("actor.failed", error_code="numeric_v2_actor_model_call_failed", error_type=type(exc).__name__)
            logger.warning("Numeric v2 Actor failed: reason=numeric_v2_actor_model_call_failed error_type=%s", type(exc).__name__)
            raise NumericV2ActorError("numeric_v2_actor_model_call_failed") from exc
        total_seconds = time.monotonic() - started_at
        if total_seconds >= NUMERIC_V2_ACTOR_SLOW_CALL_SECONDS:
            # Record request identifiers and stage duration only, never scripts, player input, or model outputs.
            logger.warning(
                "Numeric v2 Actor slow call: stage=%s model=%s provider_host=%s max_output_tokens=%d total=%.3f config=%.3f client=%.3f request=%.3f finalize=%.3f",
                request_stage,
                model_name,
                provider_host,
                max_output_tokens,
                total_seconds,
                config_finished_at - started_at,
                client_finished_at - config_finished_at,
                request_finished_at - client_finished_at,
                time.monotonic() - request_finished_at,
            )
        if parser_provenance and draft_provenance_sink is not None:
            draft_provenance_sink.update(parser_provenance)
        return parsed


__all__ = [
    "NUMERIC_V2_ACTOR_OPENING_MAX_OUTPUT_TOKENS",
    "NUMERIC_V2_ACTOR_TRANSITION_MAX_OUTPUT_TOKENS",
    "NUMERIC_V2_ACTOR_TURN_MAX_OUTPUT_TOKENS",
    "NUMERIC_V2_ACTOR_TIMEOUT_SECONDS",
    "NumericV2Actor",
    "NumericV2ActorError",
    "NumericV2ActorOutputError",
    "NumericV2ActorUnavailableError",
    "actor_visible_profile",
]
