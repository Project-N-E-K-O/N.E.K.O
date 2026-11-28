"""Numeric v2 actor repetition/echo guards, pacing, profile projection, and transition contracts."""

from __future__ import annotations

from typing import TYPE_CHECKING
import difflib
import json
import re
from typing import Mapping
from utils.llm_client import HumanMessage
from .numeric_v2_prompt_mark import theater_system_message
from .numeric_v2_turn_control import optimized_turn_enabled
from .llm_context import THEATER_BEHAVIOR_PERSONA_FIELDS, theater_persona_field
from .numeric_v2_context import (
    SUGGESTION_EVIDENCE_RULE,
    project_contract_boundaries,
    prompt_data_block,
    scene_narrative_focus,
    scene_opening_text,
    public_entry_state,
    silent_exit_allowed,
)
from .numeric_v2_actor_output import (
    NumericV2ActorOutputError,
    _parse_actor_suggestions,
    _sentence_units,
    _text_is_covered,
)
from .numeric_v2_performance import (
    content_blocks,
    is_current_scene_speech,
    performance_content_blocks,
    scene_narration_text,
)
from .numeric_v2_runtime import current_visit_started_revision

if TYPE_CHECKING:
    from typing import Any
    from .numeric_v2_cast import NumericV2CastProjection
    from .numeric_v2_runtime import NumericV2Engine, ScriptSessionV2

def _player_input_repeats_recent_context(
    player_input: str,
    recent_context: list[Mapping[str, Any]],
) -> bool:
    """Detect repeated recent player wording so Actor follows latest state rather than reverting old turns."""  # noqa: DOCSTRING_CJK

    normalized = "".join(str(player_input or "").split())
    if not normalized:
        return False
    return any(
        normalized == "".join(str(row.get("player_input") or "").split())
        for row in recent_context
    )


def _performance_text(performance: Mapping[str, Any]) -> str:
    return "".join(
        "".join(str(block.get("text") or "").split())
        for block in performance_content_blocks(performance)
    )


def _repeats_player_dialogue(
    performance: Mapping[str, Any], player_input: str, *, route_changed: bool = False,
) -> bool:
    """Reject whole player utterances copied into speech or narration, not shared actions or brief acknowledgments."""
    def dialogue(text: str) -> str:
        return "".join(char for block in performance_content_blocks({"performance": text})
                       if block["type"] == "dialogue" for char in block["text"] if char.isalnum())

    spoken = dialogue(player_input)
    literal_input = "".join(char for char in player_input if char.isalnum())
    input_types = {block["type"] for block in performance_content_blocks({"performance": player_input})}
    # A copied mixed turn can have short speech but a substantial player action.
    # Keep brief reciprocal acknowledgments and shared action-only turns legal.
    # A formal transition can replay a concrete player action together with a
    # one-word acceptance. Keep the ordinary-turn allowance for shared actions.
    mixed_copy_min_length = 10 if route_changed else 16
    whole_mixed_copy = len(literal_input) >= mixed_copy_min_length and {"action", "dialogue"} <= input_types
    if len(spoken) < 10 and not whole_mixed_copy:
        return False
    containers = performance.get("segments")
    input_blocks = [(block["type"], "".join(block["text"].split()))
                    for block in performance_content_blocks({"performance": player_input})]
    for part in containers if isinstance(containers, list) else [performance]:
        if isinstance(part, Mapping):
            for field in ("performance", "scene_narration"):
                text = str(part.get(field) or "")
                if ((len(spoken) >= 10 and dialogue(text) == spoken)
                        or (whole_mixed_copy and "".join(char for char in text if char.isalnum()) == literal_input)):
                    return True
                blocks = [(block["type"], "".join(block["text"].split()))
                          for block in performance_content_blocks({"performance": text})]
                if input_blocks and blocks[:len(input_blocks)] == input_blocks:
                    return True
    return False


def _is_repeated_performance(
    performance: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> bool:
    """Block copied dialogue and globally similar previous-round paraphrases without mistaking catchphrases for entire repeated turns."""  # noqa: DOCSTRING_CJK

    current_blocks = performance_content_blocks(performance)
    previous_blocks = performance_content_blocks(previous)
    previous_narration = {block["text"] for block in previous_blocks if block["type"] == "narration"}
    if any(block["type"] == "narration" and block["text"] not in previous_narration
           and is_current_scene_speech(block["text"], block["text"]) for block in current_blocks):
        return False
    current_dialogue = [block["text"] for block in current_blocks if block["type"] == "dialogue"]
    previous_dialogue = {
        block["text"]
        for block in previous_blocks
            if block["type"] == "dialogue"
    }
    if optimized_turn_enabled():
        from .numeric_v2_repetition import repetition_overlap
        overlap = repetition_overlap(performance, previous)
        if overlap["current_chars"] >= 80 and overlap["overlap"] >= 0.8:
            return True
    if not current_dialogue:
        return False
    dialogue_text = "".join("".join(text.split()) for text in current_dialogue)
    if (
        all(text in previous_dialogue for text in current_dialogue)
        and (len(current_dialogue) >= 2 or len(dialogue_text) >= 12)
    ):
        # Actions may vary by input, but never reuse whole informative dialogue groups unchanged as supposedly new replies.
        return True
    previous_dialogue_text = "".join(
        "".join(str(block.get("text") or "").split())
        for block in previous_blocks
        if block.get("type") == "dialogue"
    )
    # Avoid broad semantic-similarity guesses; block only main-content verbatim reuse of long previous-turn passages.
    # Catch changed-openings plus repeated threats/reminders while allowing short catchphrases that sustain persona.
    normalized_current = "".join(
        char for char in dialogue_text
        if char not in "，。！？、；：,.!?;:…—-（）()“”‘’\"'"
    )
    normalized_previous = "".join(
        char for char in previous_dialogue_text
        if char not in "，。！？、；：,.!?;:…—-（）()“”‘’\"'"
    )
    if normalized_current and normalized_previous:
        longest = difflib.SequenceMatcher(
            None,
            normalized_current,
            normalized_previous,
            autojunk=False,
        ).find_longest_match()
        if longest.size >= 16 and longest.size / len(normalized_current) >= 0.4:
            return True
    # Identical complete dialogue remains the final deterministic safeguard.
    return (
        len(dialogue_text) >= 12
        and dialogue_text == previous_dialogue_text
    )


def _performance_variants(performance: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Split historical transitions into comparable source/target performances so bridges cannot dilute repetition rates."""  # noqa: DOCSTRING_CJK

    variants: list[dict[str, Any]] = []
    raw_performance = performance.get("performance")
    if isinstance(raw_performance, str) and raw_performance.strip():
        variants.append({"performance": raw_performance})
    segments = performance.get("segments")
    if isinstance(segments, list):
        variants.extend(
            {"performance": str(segment["performance"])}
            for segment in segments
            if isinstance(segment, Mapping)
            and isinstance(segment.get("performance"), str)
            and str(segment.get("performance") or "").strip()
        )
    if not variants and performance_content_blocks(performance):
        variants.append(dict(performance))
    return variants


def _is_high_confidence_repeated_performance(
    performance: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> bool:
    """Across Sessions, block highly similar narrative only, avoiding false positives from common short phrases."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    current_text = _actor._performance_text(performance)
    previous_text = _actor._performance_text(previous)
    if len(current_text) >= 12 and current_text == previous_text:
        return True
    current_dialogue = "".join(
        "".join(str(block.get("text") or "").split())
        for block in performance_content_blocks(performance)
        if block.get("type") == "dialogue"
    )
    previous_dialogue = "".join(
        "".join(str(block.get("text") or "").split())
        for block in performance_content_blocks(previous)
        if block.get("type") == "dialogue"
    )
    return (
        len(current_dialogue) >= 12
        and len(previous_dialogue) >= 12
        and current_dialogue == previous_dialogue
    )


def _is_short_stable_dialogue(performance: Mapping[str, Any]) -> bool:
    """Recognize brief unchanged-scene confirmations, avoiding mechanical-repetition classifications for closing lines such as see-you-tomorrow."""  # noqa: DOCSTRING_CJK

    blocks = performance_content_blocks(performance)
    if not blocks or any(block.get("type") != "dialogue" for block in blocks):
        return False
    dialogue = "".join(
        "".join(str(block.get("text") or "").split())
        for block in blocks
    )
    return bool(dialogue) and len(dialogue) <= 16


def _can_defer_dialogue_repetition(performance: Mapping[str, Any]) -> bool:
    """Only wording can be deferred; actions, narration, facts and offers retain their guards."""
    from . import numeric_v2_actor as _actor
    blocks = performance_content_blocks(performance)
    return bool(blocks) and all(block.get("type") == "dialogue" for block in blocks) and not any(
        performance.get(key) for key in ("segments", "fact_candidates", "transition_offered")
    ) and _actor.count_tokens(_actor._performance_text(performance)) <= 80  # 沿用既有短回应口径。


def _timeline_visit_id(record: Mapping[str, Any]) -> str:
    """Read Runtime scene-visit IDs; return empty for legacy history lacking projections."""  # noqa: DOCSTRING_CJK

    projection = record.get("timeline_projection")
    scope = projection.get("scene_scope") if isinstance(projection, Mapping) else None
    return str(scope.get("visit_id") or "") if isinstance(scope, Mapping) else ""


def _repeats_earlier_session_performance(
    performance: Mapping[str, Any],
    session: ScriptSessionV2,
    *,
    route_changed: bool,
) -> bool:
    """Check openings and older turns; existing lower-threshold rules still cover the most recent turn."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if not session.performance_history:
        return False
    current_variants = _actor._performance_variants(performance)
    if route_changed and current_variants:
        current_variants = current_variants[:1]
    current_visit_id = (
        f"{session.current_node_id}:r"
        f"{current_visit_started_revision(session)}"
    )
    earlier: list[Mapping[str, Any]] = []
    # Opening text belongs only to the first scene visit; later scenes must not use its farewells/catchphrases to classify current repetition.
    if current_visit_id.endswith(":r0"):
        earlier.append(session.opening_performance)
    for record in session.performance_history[:-1]:
        visit_id = _actor._timeline_visit_id(record)
        if visit_id:
            if visit_id == current_visit_id:
                earlier.append(record)
            continue
        # Legacy Sessions without timeline projections retain same-node history only, avoiding cross-scene false positives.
        from_node_id = str(record.get("from_node_id") or "")
        to_node_id = str(record.get("to_node_id") or "")
        if session.current_node_id in {from_node_id, to_node_id}:
            earlier.append(record)
    return any(
        _actor._is_high_confidence_repeated_performance(current, previous)
        for current in current_variants
        for record in earlier
        for previous in _actor._performance_variants(record)
    )


def _transition_source_repeats_previous(
    performance: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> bool:
    """Compare transition source responses only, preventing new-scene text masking repeated prior dialogue."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    segments = performance.get("segments")
    if not isinstance(segments, list) or not segments or not isinstance(segments[0], Mapping):
        return False
    source_response = segments[0]
    if not isinstance(source_response.get("performance"), str):
        return False
    source_text = "".join(source_response["performance"].split())
    # Match the existing target guard: a long copied action remains a replay
    # even when its dialogue is too short for the ordinary speech threshold.
    return any(
        _actor._is_repeated_performance({"performance": source_response["performance"]}, variant)
        or (len(source_text) >= 24 and source_text == "".join(
            str(variant.get("performance") or "").split()))
        for variant in _actor._performance_variants(previous)
    )


def _stale_transition_narration(performance: Mapping[str, Any], session: ScriptSessionV2,
                                *, initial_node_id: str, target_node_id: str,
                                target_is_ending: bool = False) -> str:
    """Reject complete long paragraphs copied from a different scene or route."""
    from . import numeric_v2_actor as _actor
    current = {part.get('phase'): str(part.get('scene_narration') or '').strip()
               for part in performance.get('segments', []) if isinstance(part, Mapping)}
    openings = [(initial_node_id, scene_narration_text(session.opening_performance))]
    bridges = []
    for row in session.performance_history:
        pair = (row.get('from_node_id'), row.get('to_node_id'))
        if not all(isinstance(node_id, str) and node_id for node_id in pair):
            continue
        for part in row.get('segments') or ():
            if not isinstance(part, Mapping):
                continue
            if part.get('phase') == 'target_opening':
                openings.append((pair[1], scene_narration_text(part)))
            elif part.get('phase') == 'transition_bridge':
                bridges.append((pair, scene_narration_text(part)))
    for phase, sources, identity in (
        ('target_opening', openings, target_node_id),
        ('transition_bridge', bridges, (session.current_node_id, target_node_id)),
    ):
        text = current.get(phase, '')
        # Use the existing 80-token short-body boundary; brief common scenery,
        # partial matches and another traversal of the same route remain legal.
        if _actor.count_tokens(text) > 80 and any(
            previous_id != identity and ''.join(text.split()) == ''.join(previous.split())
            for previous_id, previous in sources
        ):
            return 'transition_target_narration' if phase == 'target_opening' else 'transition_bridge_narration'
        if phase == 'target_opening' and target_is_ending:
            units = [''.join(unit.split()) for unit in _sentence_units(text)]
            for previous_id, previous in sources:
                if previous_id == identity:
                    continue
                old_units = [''.join(unit.split()) for unit in _sentence_units(previous)]
                matches = difflib.SequenceMatcher(None, units, old_units, autojunk=False).get_matching_blocks()
                if any(_actor.count_tokens(''.join(units[match.a:match.a + match.size])) > 80 for match in matches):
                    return 'transition_target_narration'
    return ''


def _replays_entry_original(performance: Mapping[str, Any]) -> bool:
    """Reject substantial entry originals, passages or quoted lines repeated verbatim."""
    from . import numeric_v2_actor as _actor
    # Compare quote styles equivalently without rewriting either stored or generated text.
    quote_forms = str.maketrans({mark: '"' for mark in "'“”‘’「」『』"})
    for part in performance.get("segments") or (performance,):
        for piece in part.get("fixed_narrations") or ():
            if piece.get("position") != "before":
                continue
            original = "".join(str(piece.get("text") or "").split())
            quoted_lines = [line for line in re.findall(r"“([^“”]{20,})”", original)
                            if sum(char.isalnum() for char in line) >= 20]
            old_units = ["".join(unit.split()).translate(quote_forms) for unit in _sentence_units(original)]
            original = original.translate(quote_forms)
            for field in ("scene_narration", "performance"):
                text = scene_narration_text(part) if field == "scene_narration" else str(part.get(field) or "")
                normalized = "".join(text.split()).translate(quote_forms)
                if len(original) >= 20 and original in normalized:
                    return True
                if any(line.translate(quote_forms) in normalized for line in quoted_lines):
                    return True
                if field == "performance":
                    dialogue = "".join(block["text"] for block in performance_content_blocks(
                        {"performance": text}) if block["type"] == "dialogue")
                    if _actor.count_tokens(dialogue) > 80 and "".join(dialogue.split()).translate(quote_forms) in original:
                        return True
                units = ["".join(unit.split()).translate(quote_forms) for unit in _sentence_units(text)]
                matches = difflib.SequenceMatcher(None, units, old_units, autojunk=False).get_matching_blocks()
                if any(_actor.count_tokens("".join(units[match.a:match.a + match.size])) > 80 for match in matches):
                    return True
    return False


def _soft_pacing(
    node: Mapping[str, Any],
    current_turn: int,
    *,
    transition_intent: str = "unclear",
    actor_can_invite: bool = True,
) -> dict[str, Any]:
    # 推荐回合只影响软节奏，不授权收束或转场。
    raw_budget = node.get("recommended_turns")
    recommended_turns = (
        int(raw_budget)
        if isinstance(raw_budget, int) and not isinstance(raw_budget, bool)
        else 4
    )
    turns_remaining = max(recommended_turns - current_turn, 0)
    if transition_intent == "reject":
        # After refusal, do not return to old proposals or repeatedly urge scene_complete; respond to the player's current choice.
        phase = "after_reject"
        instruction = (
            "玩家拒绝或暂停了上一提议：回应当前意图并留在本幕，不再重复催促。"
            "留幕不冻结当前因果；玩家等候已开始的过程时，可概括时间经过，交付本幕配角自己的答复、拒绝或过程结果，"
            "按玩家实际授权和作者边界承接结果，不把预测或临时补出的手续变成必做条件。"
            "结果仍未知时保留可行选择，不能只反复劝等、重做准备或另加传话任务。"
        )
    elif current_turn > recommended_turns:
        phase = "overdue"
        instruction = (
            "当前幕已超过推荐展开长度：先回应玩家，再推动当前核心因果发生一次可见变化。"
            "已获授权且没有新风险或选择的连续过程，概括过去并交付结果。"
            "由在场角色自主给出该给的答复或结果，普通手续随结果收束，不再要求玩家确认。"
            + ("结果已经成立且自然出口成熟时，提出基于已发生事实的具体未来行动。"
               if actor_can_invite else "已有结果时自然收住本幕互动。")
            + "不得新增支线或补齐可选内容来延长。"
        )
    elif turns_remaining == 0:
        phase = "closure"
        instruction = (
            "已到推荐回合：这只是软节奏参考，不是必须提议或换幕的倒计时。回应玩家并开始自然收束当前话题；"
            + ("已有自然出口时可以提出具体下一步，否则继续交付当前行动的可见结果。"
               if actor_can_invite else "继续交付当前行动的可见结果。")
            + "尚未出现的内容建议和道具可以直接舍弃，不要为了补齐它们延后转场，也不要新开任务链。"
        )
    elif turns_remaining == 1:
        phase = "focus"
        instruction = (
            "距离推荐回合还剩一轮：开始收束当前话题，利用当前已发生事实自然铺垫下一步方向；"
            "内容建议只在顺手时使用，不合适就舍弃。"
        )
    elif turns_remaining == 2:
        phase = "guided"
        instruction = (
            "已靠近推荐回合：在回应玩家的基础上开始朝下一步方向聚焦；"
            "可顺手采用内容建议，也可跳过，不要逐项补剧情或提前演出下一幕。"
        )
    else:
        phase = "normal"
        instruction = (
            "专注回应玩家并交付当前行动的结果；推荐回合不是最低篇幅，不为填满回合拆分连续动作或延后已成熟的出口。"
            "内容建议只提供灵感，不必按顺序执行。"
        )
    return {
        "recommended_turns": recommended_turns,
        "current_turn": current_turn,
        "phase": phase,
        "instruction": instruction,
    }


def _beat_for_actor(
    cast: NumericV2CastProjection,
    beat: Mapping[str, Any],
    *,
    include_opening_only_boundaries: bool = False,
) -> dict[str, Any]:
    """v2.2 sends opening visuals, full natural direction, and hard boundaries only, excluding targets/evidence from Actor."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    projected = cast.value(beat)
    return {
        "opening_scene": scene_opening_text(projected),
        # Plot direction is director information rather than character knowledge; restricted cognition limits asserted facts,
        # not Actor's understanding of event order after formal transitions, needed to avoid premature recommendation spoilers.
        "scene_direction": str(
            projected.get("narrative_summary")
            or projected.get("summary")
            or scene_narrative_focus(projected)
            or ""
        ),
        # Transition Actor must retain source/target hard boundaries; consumers previously read
        # a field projections never supplied, allowing target-opening recommendations to spoil later events.
        "boundaries": _actor._suggestion_hard_boundaries(
            cast,
            beat,
            include_opening_only=include_opening_only_boundaries,
        ),
    }




def _acting_contract_for_actor(
    cast: NumericV2CastProjection,
    beat: Mapping[str, Any],
) -> dict[str, Any]:
    """Project explicit author cognition/expression permissions only, never infer activation state from natural language."""  # noqa: DOCSTRING_CJK

    raw = beat.get("acting_contract")
    if not isinstance(raw, Mapping):
        return {}
    projected = cast.value(raw)
    return {
        "cognition_state": str(projected.get("cognition_state") or ""),
        "memory_state": str(projected.get("memory_state") or ""),
        "self_reference_mode": str(projected.get("self_reference_mode") or ""),
        "persona_scope": str(projected.get("persona_scope") or ""),
        "dialogue_policy": str(projected.get("dialogue_policy") or ""),
        "assertable_self_facts": [
            str(item)
            for item in projected.get("assertable_self_facts") or []
        ],
        "allowed_behaviors": [str(item) for item in projected.get("allowed_behaviors") or []],
        "forbidden_behaviors": [str(item) for item in projected.get("forbidden_behaviors") or []],
    }


def _character_state_for_actor(
    cast: NumericV2CastProjection,
    beat: Mapping[str, Any],
) -> dict[str, Any]:
    """Project current-node author state; return empty when undeclared."""  # noqa: DOCSTRING_CJK

    raw = public_entry_state(beat)
    if not raw:
        return {}
    projected = cast.value(raw)
    return {
        **({"temporal_context": projected["temporal_context"]} if "temporal_context" in projected else {}),
        "catgirl_state": str(projected.get("catgirl_state") or ""),
        "player_state": str(projected.get("player_state") or ""),
        "environment_state": str(projected.get("environment_state") or ""),
        "continuity_from_previous": [
            str(item) for item in projected.get("continuity_from_previous") or []
        ],
        "scene_boundaries": [
            str(item) for item in projected.get("scene_boundaries") or []
        ],
    }


def _acting_contract_restricts_knowledge(contract: Mapping[str, Any]) -> bool:
    """Incomplete cognition/memory must not convert author backstage settings into character knowledge."""  # noqa: DOCSTRING_CJK

    if not contract:
        return False
    return (
        contract.get("cognition_state") != "normal"
        or contract.get("memory_state") != "available"
    )


def _chapter_title_for_actor(
    cast: NumericV2CastProjection,
    node: Mapping[str, Any],
) -> str:
    """Restricted-cognition nodes omit chapter titles whose places/events could become presumed character knowledge."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    contract = _actor._acting_contract_for_actor(cast, node.get("story_beat") or {})
    if _actor._acting_contract_restricts_knowledge(contract):
        return ""
    return cast.text(node.get("chapter"))


def _profile_field(line: str) -> tuple[str, str]:
    """Use the same explicit labels as the bound-card and memory reader."""  # noqa: DOCSTRING_CJK

    return theater_persona_field(line)


def _profile_self_reference_tokens(character_profile: str) -> tuple[str, ...]:
    """Read only explicit persona self-address labels, never infer relationships/emotions from free text."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    tokens: list[str] = []
    for line in str(character_profile or "").splitlines():
        field_name, raw_value = _actor._profile_field(line)
        if field_name != "自称" or not raw_value:
            continue
        cut_indexes = [
            index
            for index, character in enumerate(raw_value)
            if character in "，,。！？；;（(、/|"
        ]
        alternative_index = raw_value.find(" 或 ")
        if alternative_index >= 0:
            cut_indexes.append(alternative_index)
        value = raw_value[:min(cut_indexes)].strip() if cut_indexes else raw_value
        if value and value not in {"我", "本人", "系统"} and value not in tokens:
            tokens.append(value)
    return tuple(tokens)


def _profile_for_acting_contract(
    character_profile: str,
    acting_contract: Mapping[str, Any],
) -> str:
    """Keep personality choices distinct from identity, knowledge and consent.

    full can retain existing card behavior/preferences as tendencies; style_only
    keeps its established expressive scope. Neither turns real-world biography,
    relationships or a favorite activity into a fact in the author's world.
    """  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    # Keep explicit field continuations together, including unknown fields that
    # must be rejected as a whole. The reader separates independent facts with
    # blank lines, so a legacy unlabelled supplement keeps expressive-only scope.
    parsed: list[tuple[str, str]] = []
    continuing_field = False
    for line in str(character_profile or "").splitlines():
        if not line.strip():
            continuing_field = False
            continue
        field_name = _actor._profile_field(line)[0]
        if not field_name and continuing_field:
            previous_field, previous_text = parsed[-1]
            parsed[-1] = (previous_field, previous_text + "\n" + line)
        else:
            parsed.append((field_name, line))
            continuing_field = bool(field_name)
    full = acting_contract.get("persona_scope") != "style_only"
    allowed = _actor._STYLE_ONLY_PERSONA_FIELDS | (THEATER_BEHAVIOR_PERSONA_FIELDS if full else frozenset())
    selected: list[str] = []
    has_character_traits = False
    for field_name, line in parsed:
        if not (
            field_name in allowed
            or not field_name
        ):
            continue
        if (
            acting_contract.get("self_reference_mode") == "system_neutral"
            and field_name == "自称"
        ):
            continue
        if full and field_name in _actor._PERSONA_TONE_FIELDS | THEATER_BEHAVIOR_PERSONA_FIELDS:
            # Do not guess which words are safe actions. Preserve the explicit
            # trait and give it a bounded role, under world/knowledge/consent rules.
            selected.append(line)
            has_character_traits = True
        elif field_name in _actor._PERSONA_TONE_FIELDS or not field_name:
            # Unstructured legacy prose has no reliable field ownership; retain
            # only the expressive fallback rather than promote it to world facts.
            raw_value = _actor._profile_field(line)[1]
            selected.append(
                "语言氛围参考（只影响措辞，不授权肢体接触、亲昵称呼、依赖或既有关系）："
                + (raw_value if field_name else line)
            )
        else:
            selected.append(line)
    if has_character_traits:
        selected.insert(0,
            "人格倾向参考（影响关注、判断与自主反应；姓名和人设不证明剧中身世或技术来源，"
            "不授权新增能力、知识、玩家行动或既有关系；行动服从当前权限与认知边界）：")
    return "\n".join(selected).strip()


def actor_visible_profile(character_profile: str) -> str:
    """Return every persona line any Actor prompt or output check can consume.

    Actor prompts only see ``_profile_for_acting_contract`` projections and the
    output check only reads the self-reference field. An empty contract keeps
    the widest projection, so other persona facts (for example relationship
    notes promoted by background memory work) can change without invalidating
    a turn that never saw them.
    """
    from . import numeric_v2_actor as _actor

    return _actor._profile_for_acting_contract(character_profile, {})


def _assert_acting_contract_output(
    performance: Mapping[str, Any],
    *,
    character_profile: str,
    acting_contract: Mapping[str, Any],
) -> None:
    """Protect only contract-forbidden card self-address; forbid semantic regex guesses and output rewriting."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if acting_contract.get("self_reference_mode") != "system_neutral":
        return
    output = json.dumps(performance, ensure_ascii=False, separators=(",", ":"))
    if any(token in output for token in _actor._profile_self_reference_tokens(character_profile)):
        raise NumericV2ActorOutputError("numeric_v2_actor_acting_contract_violation")


def _deduplicate_scene_update(
    performance: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    """Remove environmental narration already appearing sentence-for-sentence in the immediately prior turn, retaining actual new changes."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    narration = str(performance.get("scene_narration") or "").strip()
    previous_narration = str(previous.get("scene_narration") or "").strip()
    if not narration or not previous_narration:
        return dict(performance)
    previous_units = {
        "".join(unit.split())
        for unit in _sentence_units(previous_narration)
        if "".join(unit.split())
    }
    current_units = _sentence_units(narration)
    remaining = [
        unit
        for unit in current_units
        if "".join(unit.split()) not in previous_units
    ]
    if len(remaining) == len(current_units):
        return dict(performance)
    sanitized = dict(performance)
    if remaining:
        sanitized["scene_narration"] = "".join(remaining)
    else:
        sanitized.pop("scene_narration", None)
    _actor.logger.warning(
        "Numeric v2 Actor removed repeated scene_update sentences: removed_sentences=%s",
        len(current_units) - len(remaining),
    )
    return sanitized


def _trim_entry_narration_echo(target_segment: dict[str, Any]) -> None:
    """Normalize exact original echoes in a newly generated target draft."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    narration = str(target_segment.get("scene_narration") or "")
    for piece in target_segment.get("fixed_narrations", []):
        if piece["position"] != "before":
            continue
        text = piece["text"]
        if narration.startswith(text) and (rest := narration[len(text):].strip()):
            narration = rest
        if narration.endswith(text) and (rest := narration[:-len(text)].strip()):
            narration = rest
    target_segment["scene_narration"] = narration
    performance = str(target_segment.get("performance") or "")
    remainder = performance
    originals = [piece for piece in target_segment.get("fixed_narrations", []) if piece["position"] == "before"]
    for piece in originals:
        prefix = piece["text"] + "\n"
        if remainder.startswith(prefix):
            remainder = remainder[len(prefix):].strip()
    if (remainder != performance and any(
            block["type"] == "dialogue" and block["text"] not in {piece["text"].strip() for piece in originals}
            for block in performance_content_blocks({"performance": remainder}))
            and not _actor._replays_entry_original({"performance": remainder, "fixed_narrations": originals})):
        target_segment["performance"] = remainder


def _deduplicate_transition_bridge_prefix(
    performance: Mapping[str, Any],
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    """Trim an exact bridge prefix only when it repeats the previous narration's complete, ordered suffix."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    segments = performance.get("segments")
    if not isinstance(segments, list) or len(segments) != 3:
        return dict(performance)
    previous_segments = previous.get("segments")
    if isinstance(previous_segments, list):
        previous = next(
            (part for part in reversed(previous_segments) if part.get("scene_narration")),
            {},
        )
    previous_narration = str(previous.get("scene_narration") or "")
    # Quoted or parenthetical text may describe a memory or hypothetical event, not an action already played.
    if any(char in previous_narration for char in "“”‘’「」『』\"'（）()[]{}【】"):
        return dict(performance)
    previous_units = _sentence_units(previous_narration)
    bridge = str(segments[1].get("scene_narration") or "")
    offset = 0
    matched_units = []
    for unit in _sentence_units(bridge):
        if unit not in previous_units or unit[-1] not in "。！？!?":
            break
        matched_units.append(unit)
        offset = bridge.index(unit, offset) + len(unit)
    remainder = bridge[offset:].strip()
    if not offset or not remainder:
        return dict(performance)
    if matched_units != previous_units[-len(matched_units):]:
        return dict(performance)
    # The shared splitter ends at punctuation inside quotes too; never leave a closing delimiter behind.
    prefix = bridge[:offset]
    if any(
        prefix.count(left) != prefix.count(right)
        for left, right in (("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』"), ("（", "）"), ("(", ")"))
    ) or prefix.count('"') % 2:
        return dict(performance)
    sanitized = dict(performance)
    sanitized["segments"] = list(segments)
    sanitized["segments"][1] = {**segments[1], "scene_narration": remainder}
    _actor.trace_event(
        "actor.transition_bridge_prefix_deduplicated",
        removed_sentences=len(_sentence_units(prefix)),
        removed_characters=offset,
    )
    return sanitized


def _opening_beat_for_actor(
    cast: NumericV2CastProjection,
    node: Mapping[str, Any],
) -> dict[str, Any]:
    """Openings show current visuals only, never author targets as to-do/delivery instructions."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    # Full scene direction serves ordinary Actor after the player's first input; public opening establishes opening_scene only.
    # Otherwise models compress later identity/ability/crisis outcomes prematurely into the first sentence.
    return {
        "opening_scene": scene_opening_text(cast.value(node["story_beat"])),
        "boundaries": _actor._suggestion_hard_boundaries(
            cast,
            node["story_beat"],
            include_opening_only=True,
        ),
    }




def _next_scene_preview_for_actor(
    engine: NumericV2Engine,
    cast: NumericV2CastProjection,
    source: Mapping[str, Any],
    metrics: Mapping[str, int],
    *,
    facts: Mapping[str, Mapping[str, Any]] | None = None,
    departure_blocker: str | None = None,
) -> dict[str, Any]:
    """Project selected-exit reasons/themes/movement scope, without target plot/opening reads."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if departure_blocker is not None:
        return {"status": "departure_pending"}
    if not source.get("route_gates"):
        return {"status": "none"}
    # Share Guard's read-only routing for this round: multiple exits provide feasible direction without freezing invitations.
    # Runtime reroutes using actual metrics on acceptance; hidden values and unselected contracts stay out of Actor prompts.
    route = engine.preview_route(str(source["id"]), metrics, facts=facts)
    if route is None:
        return {"status": "runtime_unresolved"}
    target_id = str(route["target_node_id"])
    target = engine.nodes[target_id]
    contract = route.get("transition_contract") if isinstance(route, Mapping) else None
    transition = dict(contract) if isinstance(contract, Mapping) else {}
    target_is_ending = target.get("type") == "ending" or target.get("terminal") is True
    authored_offer = "" if target_is_ending else cast.text(str(transition.get("fallback_offer") or "")).strip()
    return {
        "status": ("completion_continuation" if transition.get("advance_on_completion") is True
                   else "after_acceptance_only"),
        "chapter_title": _actor._chapter_title_for_actor(cast, target),
        # Ending nodes may stay at the current location; mark that deterministically as future direction,
        # allowing closing actions like starting records/continuing companionship rather than inventing departure.
        "target_is_ending": target_is_ending,
        "transition_direction": cast.text(str(transition.get("reason") or "")),
        # Source reasons may say only continue exploring while bridges specify destinations. Project existing movement contracts,
        # never letting ordinary Actor rehearse future target interactions from summaries/openings. Endings retain closing summaries.
        **({"program_silent": True} if silent_exit_allowed(source)
           and isinstance(transition.get("silent_choice"), Mapping)
           and not transition.get("fallback_offer") else {}),
        "entry_movement": cast.text(str(transition.get("bridge_scene_narration") or ""))
        if not target_is_ending else "",
        **({"authored_offer": authored_offer} if authored_offer else {}),
    }


def _next_scene_summary_text(preview: Mapping[str, Any], *, authored_offer: str = "") -> str:
    """Summarize next-scene direction only; explicitly preserve unknown when routing is undecided."""  # noqa: DOCSTRING_CJK

    status = str(preview.get("status") or "")
    if status == "departure_pending":
        return "本轮没有可执行的跨幕安排。"
    if status == "completion_continuation":
        return (
            "本出口承接已经作出的决定。交付本幕动作和属于本幕的结果；下一幕的后果由程序衔接。"
            "不提出转场邀约，不要求玩家再次确认已执行的行动，也不提前演出下一幕的结果。"
        )
    if status == "after_acceptance_only":
        # Ordinary turns get one direction sentence so complete next-scene summaries cannot steal current focus or leak facts.
        direction = str(preview.get("transition_direction") or "").strip()
        if bool(preview.get("target_is_ending")):
            # Target ending summaries can include time jumps, unique places, and final state; ordinary turns retain source-route reasons only,
            # preventing premature cabins/routines/final outcomes enacted merely to fit endings.
            # Final scenes may end naturally without extra invitations; actual completion still requires Runtime authorization.
            suffix = f"作者收束条件（仅说明何时可收束，不证明条件已成立）：{direction}" if direction else ""
            return (
                "下一阶段是结局余韵。当前仍在本幕，只演前因已具备的角色或环境回应。"
                "下一步需要玩家作出选择或亲自操作时，留给玩家。"
                "是否进入结局由程序决定。不为结束追加邀请、劳动或下次活动，"
                "也不得提前描写结局独有的地点、时间推进、生活状态或最终结果。"
                f"{suffix}"
            )
        entry_movement = str(preview.get("entry_movement") or "").strip()
        entry_hint = (
            f"作者预期的出口衔接范围（不是已发生事实，也不否定实际历史）：{entry_movement}\n"
            "按实际历史承接其中已发生的部分，不重新执行；邀请只覆盖仍未发生的下一阶段，获准后才推进。"
            "具备必要前因并提出邀请时，须说明这个范围中的去向、时段和活动，不能只凭主题或含糊理由另造目的地。"
            "来源理由列出的其他地点若与实际移动不符，不把它们作为本出口可兑现的选择。"
            "仅在已公开路径支持时承接途中经过，不临时编造捷径、停业或玩家同意来解释换错地方。"
            if entry_movement else ""
        )
        if preview.get("program_silent"):
            return (
                "本出口由程序在完成条件满足后提供静默选择。"
                "当前只承接本幕已发生的结果和本轮回应，不生成邀请或提前演出下一幕。"
            )
        offer_hint = (
            f"当前出口可用的作者邀约原文（只作未来提议，保留其中的同行分工、地点和活动）：{authored_offer}\n"
            if authored_offer and authored_offer not in direction and authored_offer not in entry_movement else ""
        )
        if direction:
            return (
                f"{entry_hint}{offer_hint}本出口的来源前因与后续方向（不表示已经满足或已有邀请）：{direction}\n"
                "这是作者希望的因果衔接方向，不是目标清单或固定动作；可以使用 story_so_far 已自然建立的语义等价方案，"
                # Equivalence permits history-adapted wording only, never unrelated everyday destinations replacing actual exits.
                "等价方案须保持该方向的时间、地点和下一互动阶段；不能为回避转场而另造去向或当前追加任务。"
                "但不能凭空补出尚未发生的关键事实，也不能用换场桥段代替当前幕必要的因果。"
                # Next-step questions need complete acceptable arrangements; preserve author timing so future interactions cannot become present and prevent transition.
                # Route reasons often describe expected after-acquisition conditions, never proof of acquisition authorizing immediate directions.
                "玩家问下一步时，先对照当前幕方向与实际历史：离开所依赖的关键结果尚未成立，"
                "就回应眼前尚在发生的因果，不把结果后的去向说成现在即可出发的安排；"
                "必要结果已经成立且同一安排尚未公开，再说明这条方向支持的时间、地点与行动，停在等待其选择的位置。"
                "方向指定未来时点的互动，应邀请届时开始，不能改成现在先讨论或实施该互动；"
                "实际历史已经做过的动作只承接结果，不重做。"
            )
        return f"{entry_hint}{offer_hint}必要前因成立且玩家接受合法邀请后才进入下一幕；当前回合不能提前写成已经抵达。"
    if status == "runtime_unresolved":
        # Preserve unknown when no exit conditions hold; never invent an eligible route.
        return "当前没有可用出口；留在本幕交付已授权的结果，出口由程序结算。"
    return "暂未提供下一幕方向；继续留在当前幕回应玩家。"


def _actor_can_offer_transition(preview: Mapping[str, Any], dialogue_policy: str) -> bool:
    """Keep new spoken offers out of program-owned exits and natural endings."""

    return (preview.get("status") == "after_acceptance_only"
            and dialogue_policy != "forbidden"
            and not preview.get("program_silent")
            and not preview.get("target_is_ending"))


def _allows_local_suggestions_before_ending(
    engine: NumericV2Engine, source: Mapping[str, Any], dialogue_policy: str,
) -> bool:
    """Allow an active climax to offer local replies while its authored ending facts settle."""

    routes = source.get("route_gates", ())
    if dialogue_policy == "forbidden" or (silent_exit_allowed(source) and any(
        isinstance(gate["transition_contract"].get("silent_choice"), Mapping)
        and not gate["transition_contract"].get("fallback_offer") for gate in routes
    )):
        return False
    return any(
        (target.get("type") == "ending" or target.get("terminal") is True)
        and any(condition["type"] == "fact_equals"
                for condition in gate["conditions"].get("any", gate["conditions"].get("all", ())))
        for gate in routes
        if (target := engine.nodes.get(gate["target_node_id"])) is not None
    )


def _suggestion_source_text(performance: Mapping[str, Any]) -> str:
    """Compress generated narrative into visible recommendation context without internal state."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    # Post-transition recommendations respond only to the target opening last seen by the player. Including source responses/bridges
    # encourages repeating old-scene departures instead of addressing new-scene questions/choices.
    segments = performance.get("segments")
    if isinstance(segments, list):
        target_segment = next(
            (
                segment
                for segment in reversed(segments)
                if isinstance(segment, Mapping)
                and str(segment.get("phase") or "") == "target_opening"
            ),
            None,
        )
        if isinstance(target_segment, Mapping):
            return _actor._suggestion_source_text(target_segment)
    if "target_performance" in performance or "target_scene_narration" in performance:
        return "\n".join(
            str(performance.get(key) or "").strip()
            for key in ("target_scene_narration", "target_performance")
            if str(performance.get(key) or "").strip()
        )

    if performance.get("fixed_narrations"):
        # When code inserts originals, supply actual playback order and speaker identities to recommendation completion, without internal IDs.
        return json.dumps(content_blocks(performance), ensure_ascii=False, separators=(",", ":"))

    parts: list[str] = []
    # Ordinary/opening environment and NPC outcomes are visible too; recommendation completion must include those facts.
    for key in ("scene_narration", "performance", "source_performance"):
        value = str(performance.get(key) or "").strip()
        if value:
            parts.append(value)
    return "\n".join(parts)


def _authored_entry_player_inputs(
    cast: NumericV2CastProjection,
    beat: Mapping[str, Any],
) -> list[str] | None:
    """Project compiled author entry choices through the existing player-input parser."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if "entry_player_inputs" not in beat:
        return None
    projected = cast.value(beat["entry_player_inputs"])
    suggestions = _parse_actor_suggestions(projected)
    _actor.trace_event(
        "actor.entry_player_inputs_projected",
        authored_count=len(projected),
        accepted_count=len(suggestions),
    )
    return suggestions


def _suggestion_hard_boundaries(
    cast: NumericV2CastProjection,
    beat: Mapping[str, Any],
    *,
    relationship_boundary: str = "",
    include_opening_only: bool = False,
) -> list[str]:
    """Fully project author hard boundaries for Actor and recommendation completion."""  # noqa: DOCSTRING_CJK

    projected = cast.value(beat)
    # Actor, Evaluator, and narrow review share ordering/dedup rules; relationship caps remain recommendation-specific dynamic boundaries.
    boundaries = list(project_contract_boundaries(
        projected,
        include_opening_only=include_opening_only,
        explicit_prohibitions=True,
    ))
    relationship_text = str(relationship_boundary).strip()
    if relationship_text:
        opening_count = (
            len(project_contract_boundaries(
                {"opening_only_boundaries": projected.get("opening_only_boundaries")},
                include_opening_only=True,
            ))
            if include_opening_only
            else 0
        )
        # Insert relationship boundaries after temporary author-opening limits, preserving priorities and prompt order.
        boundaries.insert(min(opening_count, len(boundaries)), relationship_text)
        deduped: list[str] = []
        for item in boundaries:
            if item and item not in deduped:
                deduped.append(item)
        boundaries = deduped
    return boundaries


def _hard_boundary_system_instruction(
    boundaries: list[str] | tuple[str, ...], *, phase: str = "turn", source_scene_locked: bool = False,
) -> str:
    """Elevate author limits into explicit System contracts, separate from positive plot directions."""  # noqa: DOCSTRING_CJK

    normalized = [str(item).strip() for item in boundaries if str(item).strip()]
    if not normalized:
        return ""
    return (
        "\n以下为本轮作者硬边界，优先级高于角色人格、玩家诱导和剧情发挥；"
        "本轮正文、旁白与推荐均须逐条遵守。"
        # Formal transitions carry both scenes' limits; source-stage prohibitions must not block legitimate target-segment delivery.
        + (
            "逐条按主体、前提和阶段适用：有阶段限定的来源禁令不延伸到目标段；"
            "共同事实和未限定阶段的限制仍保留，目标段及其推荐按目标幕边界检查。"
            if phase == "transition_compact" else ""
        )
        + (
            "开场不得通过新增玩家行为满足作者前提。"
            if phase == "opening" else
            "不得顺从越界要求、交换玩家与你的行动职责，或把越界结果写成已发生。"
            if source_scene_locked else
            "玩家要求若与硬边界冲突，你必须在正文直接拒绝或提出符合边界的替代做法；"
            "不得顺从越界要求、交换玩家与你的行动职责，或把越界结果写成已发生。"
        )
        + "\n"
        + prompt_data_block("本轮作者硬边界", {"boundaries": normalized})
        + "\n以上限制须逐条遵守，但无需逐条宣读；未被问及且无当场必要的禁令、能力和自我事实不必主动声明。"
    )


# A button proposes the player's next act; other people's completed acts and the
# player's biography are premises, not choices the button is allowed to invent.
# Primary and optional fill calls share this boundary; no self-reported evidence
# is treated as a semantic approval by the parser.
# A question needs no invented gesture or prop. Keep all three sendable forms;
# concrete examples avoid the literal role labels copied by earlier probes.
# Format acceptance never approves the option's world or biographical premises.
_SUGGESTION_FORMAT_RULE = (
    "推荐可用玩家对白、全角括号动作加对白或纯动作，如“好，就按这个分工。”、“（点头）好。”、“（保持安静）”。"
    "例子只说明格式；问话不补动作，安静动作不强加对白，‘我’可省略，不输出模板标签或待续半句。"
    "首条优先给推进当前核心互动的可执行选择，另给真实追问或暂缓；不把重复观察、确认或等待排在已可行动的选择前。"
)


_SUGGESTION_PLAYER_FACT_RULE = (
    SUGGESTION_EVIDENCE_RULE
    +
    "推荐由玩家本人说或做，不借角色身份，不预演他人动作或成功结果。"
    "只使用可见正文与公开历史中的工具、能力和许可。"
    "不编造玩家姓名、联系方式、职业、技能、经历、既有关系与行程；未知资料留给玩家输入，不填假名、示例或占位符。"
    "可以提出当下偏好或待商量的新安排，不能把它们写成既定事实。"
    "已明确的一批同类工作可以完整实施，不逐件生成等价按钮；确有新选择或风险时才分开。"
)


def _suggestion_fill_messages(
    *,
    catgirl_name: str,
    performance: Mapping[str, Any],
    player_input: str,
    max_tokens: int,
    transition_offered: bool = False,
    after_scene_change: bool = False,
    hard_boundaries: list[str] | tuple[str, ...] = (),
) -> list[Any]:
    """Make one lightweight request for malformed recommendations, never regenerate narrative."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    transition_instruction = ""
    if transition_offered:
        # With visible transitions, recommendations distinguish acceptance from alternatives so players can advance or explicitly defer.
        transition_instruction = "正文已经提出了具体离幕提议，所有选项围绕这项实际公开的安排。"
    scene_change_instruction = ""
    if after_scene_change:
        scene_change_instruction = (
            "程序已经正式换幕；visible_performance 只包含玩家此刻看到的目标幕开场。"
            "所有推荐必须回应这个新场景刚出现的问题或选择，不得继续回应旧幕输入、旧转场动作或其它已完成事项。"
        )
    system_prompt = (
        "你是 N.E.K.O Numeric v2 的玩家输入推荐补全器。"
        "当前角色的姓名由下方 character_name 给出。你只拟写玩家候选输入，不能替该角色说话或行动。"
        f"{_actor._output_schema_instruction('transition_suggestion_fill' if transition_offered else 'suggestion_fill')}"
        "只根据已经生成的可见正文和玩家本轮输入，给出一至三条真实不同、可直接发送的玩家选择，不能为凑数量补造前提。"
        "不得把 player_input 原样或仅改空白后再次列为推荐；玩家已经做过的同一句不是下一步选择。"
        f"{_actor._SUGGESTION_FORMAT_RULE}"
        "有动作括号时由程序标记为玩家动作，不能把当前角色、NPC、环境或外部结果写成玩家动作的主体。"
        "推荐是玩家对当前回应的下一步反应，不能把当前角色正在做的动作误写成玩家已在做；不混淆双方职责与物品持有者。"
        "只能使用可见正文与玩家输入已经支持的玩家身份、地点、能力、物品和事实；"
        "不得保留方括号占位符。"
        f"{_actor._SUGGESTION_PLAYER_FACT_RULE}"
        "一般状态不授权推荐补出未经支持的具体属性、子类、位置或程度；物品只有在可见正文明确由玩家持有或可直接取得时，才能写成玩家正在使用。"
        "hard_boundaries 是作者硬边界，所有推荐的动作、对白、物品用途和关系距离都必须逐条遵守；"
        "不能因为正文刚刚越界就继续沿用该越界内容。"
        f"{transition_instruction}"
        f"{scene_change_instruction}"
        "不要输出解释、purpose、goal_id、kind 或其他字段。"
    )
    data = {
        "character_name": catgirl_name,
        "visible_performance": _actor._suggestion_source_text(performance),
        # Source responses/bridges already consumed old input after formal transition; resending it pulls recommendations back to the old scene.
        "player_input": "" if after_scene_change else str(player_input or ""),
        "hard_boundaries": list(hard_boundaries),
    }
    return _actor._ensure_actor_messages_fit(
        [
            theater_system_message(system_prompt),
            HumanMessage(content=prompt_data_block("玩家推荐补全数据", data)),
        ],
        max_tokens=max_tokens,
    )


def _transition_contract_for_actor(
    cast: NumericV2CastProjection,
    contract: Mapping[str, Any] | None,
    *,
    target_opening: str,
) -> dict[str, Any]:
    """Runtime delivers target openings; Actor no longer receives duplicate contracts encouraging repetition."""  # noqa: DOCSTRING_CJK

    projected = cast.value(contract or {})
    target_references = _sentence_units(target_opening)
    must_deliver = []
    for item in projected.get("must_deliver") or []:
        text = str(item).strip()
        if text and not _text_is_covered(
            text,
            target_references,
        ):
            must_deliver.append(text)
    return {
        "reason": str(projected.get("reason") or ""),
        "must_deliver": must_deliver,
        "bridge_scene_narration": str(projected.get("bridge_scene_narration") or "").strip(),
        # Independent target-opening facts surviving dedup mean this is not a same-location continuous action eligible for direct visual switching.
        "bridge_required": bool(
            must_deliver or str(projected.get("bridge_scene_narration") or "").strip()
        ),
        "must_preserve": list(projected.get("must_preserve") or []),
        "tone": str(projected.get("tone") or ""),
        # Author-marked program-delivered entry; absent/false keeps every old branch byte-identical.
        "fixed_entry_only": projected.get("fixed_entry_only") is True,
    }


def _uses_single_ending_response(natural_ending: bool, target_dialogue_policy: str, authored_bridge: str) -> bool:
    # An explicit bridge can separate two independent deliveries; an optional
    # target policy permits silence but does not make either delivery redundant.
    return natural_ending and target_dialogue_policy in {"optional", "forbidden"} and not authored_bridge.strip()
