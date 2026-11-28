"""Numeric v2 actor output schema, fact/acting context, and history formatting helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING
import json
import re
from typing import Mapping
from .numeric_v2_turn_control import optimized_turn_enabled
from utils.tokenize import truncate_head_tail_tokens, truncate_to_tokens
from .numeric_v2_context import current_scene_history_index, current_scene_records
from .numeric_v2_fixed_narration import displayed_ids
from .numeric_v2_actor_output import NumericV2ActorOutputError
from .numeric_v2_performance import content_blocks, scene_narration_text
from .numeric_v2_runtime import PLAYER_ADDRESS_BOUNDARY_CHARS

if TYPE_CHECKING:
    from typing import Any, Callable, Sequence
    from .numeric_v2_cast import NumericV2CastProjection
    from .numeric_v2_runtime import NumericV2Engine, ScriptSessionV2, TurnOutcomeV2

def _output_schema_instruction(phase: str, *, single_ending_response: bool = False,
                               optional_ending_target: bool = False,
                               entry_narration: bool = False,
                               entry_trigger_required: bool = False,
                               fixed_entry_only: bool = False,
                               ending_fact_candidates: bool = False,
                               combined_evaluation: bool = False,
                               transition_tail_only: bool = False,
                               entry_part: str = "") -> str:
    """Send only the current call's output shape, excluding transition protocols from ordinary turns."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    entry_target_rule = (
        "本次目标入幕有程序原文：target_scene_narration可空，不复制原文；"
        "target_performance仅交付作者开场要求、原文尚未承担的新回应；optional或forbidden且原文已完整交付开场时填空，等玩家回应后再表演。"
        "纯环境原文不替代作者要求的角色发问；required仍须交付原文未承担的必要对白。"
    )
    if phase == "opening":
        shape = (
            "顶层字段必须包含 scene_narration:string、performance:string、"
            "suggested_inputs:string[]、transition_offered:boolean。开场通常将 transition_offered 设为 false。"
        )
    elif phase == "transition_compact":
        shape = (
            (("顶层字段为" if ending_fact_candidates else "顶层仅输出")
             + "source_scene_narration:string、response_phase:string、performance:string、"
             "bridge_scene_narration:string、target_scene_narration:string、suggested_inputs:string[]。"
             "最多写一份performance；response_phase用source_response或target_opening定位必要的新回应。"
             "没有待回应内容、旁白已完整收束时用none且performance为空，不为填字段补动作或旧幕反应。"
             "下文source_performance与target_performance指这两个播放位置，择一对应performance，不输出这两个顶层字段。"
             if single_ending_response else
             "顶层字段按播放顺序生成：source_scene_narration:string、source_performance:string、"
             "bridge_scene_narration:string、target_scene_narration:string、"
             + ("target_entry_trigger:string、" if entry_trigger_required else "")
             + "target_performance:string、suggested_inputs:string[]。")
            +
            # Source segments may contain external responses, keeping NPC replies out of neko performance and transition bridges.
            "本轮直接询问在场 NPC 时，在 source_scene_narration 给出他的具体答复、明确拒绝或说明未知；用‘角色名回答：“具体内容”’标明主体。"
            "无待答问题或必要外部动作时填空字符串。"
            +
            ("尚需交付的最后互动放在source_response，只有结局新反应时选target_opening；两处均无新回应则选none。"
             if single_ending_response else "source_performance 必须提供；没有尚需交付的来源回应时填空字符串。")
            + (entry_target_rule if entry_narration else "target_scene_narration 必须非空。"
               if single_ending_response else
               "target_scene_narration 必须非空；目标无独立角色动作或回应时，target_performance 可空。"
               if optional_ending_target else "target_performance 与 target_scene_narration 必须非空。")
            +
            "transition.bridge_required 为 false 且无独立时空变化或必要结果时，bridge_scene_narration 填空字符串；"
            "为 true 时必须交付必要桥段，不为凑过场补写动作。"
            "performance 只写你的表演；桥段和目标旁白只写场景事实。"
            + ("" if ending_fact_candidates else "只填写此处列出的转场字段。")
        )
    elif phase == "suggestion_fill":
        shape = "顶层字段必须且只能是 suggested_inputs:string[]。"
    elif phase == "transition_suggestion_fill":
        shape = (
            "顶层字段必须且只能是 accept_input:string、alternative_inputs:string[]；"
            "accept_input 是玩家明确接受并亲自执行正文转场提议的输入，"
            "alternative_inputs 是 1—2 条拒绝、暂缓或当前幕替代行动。"
        )
    elif phase == "reinvitation":
        shape = (
            "顶层必须且只能包含 performance:string、transition_offered:boolean。"
            "performance 只交付你提出的未来邀请，设置 transition_offered=true；"
            "不得输出 scene_update、fact_candidates 或其他状态生成字段，也不得输出 suggested_inputs。"
        )
    else:
        shape = (
            "按 scene_update（如需）、performance、transition_offer、suggested_inputs、fact_candidates（如需）的顺序生成。"
            "顶层必须包含 performance:string、transition_offer:string、suggested_inputs:string[]；"
            "独立外部变化与当前幕已出现 NPC 的动作或回应，写入 scene_update:string；没有则省略。"
            "按player_input辨明受话人：在场NPC的问答、接物、拒绝或缺项在scene_update明写姓名或身份与具体回应，"
            "不能以神情或你的代答替代；NPC仍受自身权限和前提约束。performance 的说话人仍是角色设定中的你。"
            "如果输入提供结构化幕完成事实，顶层必须包含 fact_candidates:object[]"
            + ("。" if combined_evaluation else "；没有本轮新确认事实时必须填空数组。")
            + "输入未提供结构化幕完成事实时，省略 fact_candidates。"
            "scene_update只交付本幕已有前因的实际变化，不把邀约当作接受、离开或抵达。"
        )
    if fixed_entry_only:
        # Author-marked route: the program delivers the whole target entry, so the model
        # only owns source response, source narration and the bridge.
        shape = (
            "本次目标入幕由程序原文完整交付。顶层必须包含以下六个字段："
            "source_scene_narration:string、source_performance:string、bridge_scene_narration:string、"
            "target_scene_narration:string、target_performance:string、suggested_inputs:string[]。"
            "只生成来源段和桥段；target_scene_narration 与 target_performance 必须为空字符串，suggested_inputs 必须为空数组。"
        )
    if ending_fact_candidates:
        shape += "另有必填顶层字段 fact_candidates:object[]，具体证据要求见下方来源段合同。"
    if transition_tail_only:
        shape = (
            "顶层必须且只能输出 bridge_scene_narration:string、target_scene_narration:string、"
            + ("target_entry_trigger:string、" if entry_trigger_required else "")
            + "target_performance:string、suggested_inputs:string[]。"
            "transition.reviewed_source 是本轮已经演出并审核的来源段，尚未持久提交；只承接其后果，"
            "不重新生成、改写或重复其中的对白和动作。只生成获准桥段与目标开场。"
            + ("目标入幕由程序原文交付，两个target字段必须为空字符串，推荐为空数组。" if fixed_entry_only else "")
            + (entry_target_rule if entry_narration and not fixed_entry_only else "")
        )
    if entry_part == "prefix":
        shape = (
            "顶层必须且只能输出 bridge_scene_narration:string、target_scene_narration:string。"
            if transition_tail_only else
            "顶层必须输出 source_scene_narration:string、source_performance:string、"
            "bridge_scene_narration:string、target_scene_narration:string。"
        ) + "只交付程序入幕原文之前的部分；目标表演与玩家推荐由后续同轮调用生成，本次不输出。"
        if ending_fact_candidates:
            shape += "另有必填顶层字段 fact_candidates:object[]，具体证据要求见下方来源段合同。"
    elif entry_part == "response":
        shape = "顶层必须且只能输出 target_performance:string、suggested_inputs:string[]。"
    if entry_trigger_required:
        shape += "target_entry_trigger没有需要补足的合法非语言触发动作时填空字符串，不为填字段补造前因。"
    return _actor.NUMERIC_V2_ACTOR_JSON_INSTRUCTION + shape


def _staged_fact_prompt_fields(claim: Mapping[str, Any], cast: NumericV2CastProjection,
                               *, visible: bool) -> dict[str, Any]:
    if claim.get("validated_only"):
        fields = {"validated_this_turn": True, "validated_value": claim["value"]}
    else:
        fields = {"approved_this_turn": True, "approved_value": claim["value"]}
    if visible:
        fields["evidence"] = [
            {"source": item["source"], "quote_ref": "player_input"} if "quote_ref" in item
            else {"source": item["source"], "quote": (
                item["quote"] if item["source"] == "committed_player_input" else cast.text(item["quote"])
            )}
            for item in claim.get("evidence", ())
        ]
    return fields


def _completion_fact_prompt_context(
    engine: NumericV2Engine,
    node: Mapping[str, Any],
    outcome: TurnOutcomeV2,
    *,
    cast: NumericV2CastProjection,
    approved_facts: tuple[Mapping[str, Any], ...] = (),
) -> dict[str, Any] | None:
    """Keep unfinished targets and registered values without inventing occurrence provenance."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    contract = node.get("completion_contract")
    if not isinstance(contract, Mapping):
        return None
    facts = outcome.session.story_state.get("facts")
    if not isinstance(facts, Mapping):
        facts = {}
    # 预审与磁盘提交分开：仅接收 Workflow 独立批准的结果，不能把所有暂存候选当历史。
    # 本视图不写 Session，整轮失败时原存档仍可原子回滚。
    approved = {claim["key"]: claim for claim in approved_facts
                if claim.get("op") == "set"}
    requirements: list[dict[str, Any]] = []
    all_satisfied = True
    narration_requirements = [row["fixed_narration_id"] for row in contract.get("all") or []
                             if isinstance(row, Mapping) and "fixed_narration_id" in row]
    narration_delivered = 0
    unavailable_narrations = 0
    if narration_requirements:
        displayed = displayed_ids(outcome.session)
        narration_delivered = sum((node["id"], piece_id) in displayed for piece_id in narration_requirements)
        all_satisfied = narration_delivered == len(narration_requirements)
        if outcome.ledger_event.get("condition_narrations_enabled") is False:
            unavailable_narrations = sum(
                piece["id"] in narration_requirements and piece["trigger"]["type"] == "condition"
                and (node["id"], piece["id"]) not in displayed
                for piece in node["story_beat"].get("fixed_narrations", ())
            )
    for requirement in contract.get("all") or []:
        if not isinstance(requirement, Mapping):
            continue
        key = str(requirement.get("key") or "")
        definition = engine.fact_contract.get(key)
        if not isinstance(definition, Mapping):
            continue
        fact = facts.get(key)
        approval = approved.get(key)
        satisfied = (
            isinstance(fact, Mapping)
            and fact.get("value") == requirement.get("equals")
        )
        row = {
            "key": key,
            "equals": requirement.get("equals"),
            "value_type": definition.get("value_type"),
            "visibility": definition.get("visibility"),
            "committed": key in facts,
            "satisfied": (approval.get("value") == requirement.get("equals")
                          if approval is not None else satisfied),
            **({"evidence_source": definition["evidence_source"]} if "evidence_source" in definition else {}),
        }
        if approval is not None:
            # 普通视图原本含 public/story 的值；不因补记扩大 story 原文的知情范围。
            row.update(_actor._staged_fact_prompt_fields(approval, cast, visible=definition.get("visibility") == "public"))
        if not row["satisfied"]:
            row["description"] = cast.text(definition.get("description", ""))
            if "evidence_anchor" in definition:
                row["evidence_anchor"] = definition["evidence_anchor"]
        elif satisfied:
            # Runtime revisions record when a value was written. Evaluator may
            # backfill a previous performance, so that round's body cannot be
            # attached as proof of who acted, when, or how the result occurred.
            # Keep the value; normal history remains the source for those details.
            revision = fact.get("updated_revision", fact.get("source_revision"))
            if type(revision) is int:
                row["registration_revision"] = revision
        if isinstance(fact, Mapping) and "value" in fact:
            row["committed_value"] = fact["value"]
        requirements.append(row)
        all_satisfied = all_satisfied and row["satisfied"]
    return (
        {
            "status": "satisfied" if all_satisfied else "pending",
            "all": requirements,
            **({"fixed_narrations": {"required": len(narration_requirements), "displayed": narration_delivered,
                                     **({"unavailable": unavailable_narrations} if unavailable_narrations else {})}}
               if narration_requirements else {}),
        }
        if requirements or narration_requirements
        else None
    )


def _route_fact_prompt_context(
    engine: NumericV2Engine,
    node_id: str,
    session: ScriptSessionV2,
    *,
    cast: NumericV2CastProjection,
    approved_facts: tuple[Mapping[str, Any], ...] = (),
    completion_evidence_keys: frozenset[str] = frozenset(),
    completion_anchor_keys: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Keep alternative exit facts separate from the act's mandatory completion targets."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    committed = session.story_state.get("facts") or {}
    approved = {claim["key"]: claim for claim in approved_facts if claim.get("op") == "set"}
    groups: dict[str, dict[str, Any]] = {}
    defined_fields: dict[str, set[str]] = {}
    for target in engine.scene_fact_targets(node_id):
        if "route_id" not in target:
            continue
        key, value = target["key"], target["value"]
        definition = engine.fact_contract[key]
        fact, approval = committed.get(key), approved.get(key)
        satisfied = (isinstance(fact, Mapping) and type(fact.get("value")) is type(value)
                     and fact["value"] == value)
        approved_match = (isinstance(approval, Mapping) and type(approval.get("value")) is type(value)
                          and approval["value"] == value)
        row = {"key": key, "value": value, "value_type": definition["value_type"],
               "visibility": definition["visibility"], "committed": key in committed,
               "satisfied": approved_match if approval is not None else satisfied,
               **({"evidence_source": definition["evidence_source"]} if "evidence_source" in definition else {})}
        if not row["satisfied"]:
            row["description"] = cast.text(definition.get("description", ""))
            if "evidence_anchor" in definition and key not in completion_anchor_keys:
                row["evidence_anchor"] = definition["evidence_anchor"]
        if isinstance(fact, Mapping) and "value" in fact:
            row["committed_value"] = fact["value"]
        if satisfied:
            revision = fact.get("updated_revision", fact.get("source_revision"))
            if type(revision) is int:
                row["registration_revision"] = revision
        if approval is not None and (key not in defined_fields if approval.get("validated_only") else approved_match):
            # 预审结果尚未落盘；只交接该批获准原证据，不从本轮待生成稿补历史。
            row.update(_actor._staged_fact_prompt_fields(approval, cast, visible=key not in completion_evidence_keys))
        fields = defined_fields.setdefault(key, set())
        for name in ("value_type", "visibility", "evidence_source", "description", "evidence_anchor"):
            if name not in row:
                continue
            if name in fields:
                row.pop(name)
            else:
                fields.add(name)
        group = groups.setdefault(target["route_id"], {"route_id": target["route_id"],
            "condition_mode": target["condition_mode"], "facts": []})
        group["facts"].append(row)
    return list(groups.values())

_RELATIONSHIP_STAGES = ("stranger", "guarded", "cooperative", "trusted", "intimate")
_RELATIONSHIP_STAGE_LABELS = {
    "陌生": "stranger",
    "戒备": "guarded",
    "合作": "cooperative",
    "信赖": "trusted",
    "亲密": "intimate",
}
_RELATIONSHIP_RESPONSE_CONTRACTS = {
    "stranger": (
        "把玩家视为尚待核验的陌生人；保持距离和自主判断，不主动建立亲密、依赖或无条件信任。"
    ),
    "guarded": (
        "可以礼貌合作，但保留自己的判断和边界；不要把一次配合扩大成亲密、依赖或关系承诺。"
    ),
    "cooperative": (
        "把玩家当作合作对象，可以主动提供信息和普通关心；不要主动发起或索求牵手、搂抱、依靠等恋人式接触，"
        "也不要把协作写成恋人关系或永久承诺。"
    ),
    "trusted": (
        "可以表现已由剧情建立的信任和关心，但保留自主判断，不越级确认恋爱或永久绑定。"
    ),
    "intimate": (
        "可以自然表达已由剧情建立的亲密，但不能替玩家作出选择或承诺永久关系。"
    ),
}


def _capability_labels(
    engine: NumericV2Engine,
    metrics: Mapping[str, int],
) -> list[str]:
    labels: list[str] = []
    for metric_id, definition in engine.metric_schema.items():
        if definition.get("relationship_effect", "none") != "none":
            continue
        for band in definition.get("bands") or ():
            if int(band["min"]) <= int(metrics[metric_id]) <= int(band["max"]):
                label = str(band["label"])
                if label and label not in labels:
                    labels.append(label)
                break
    return labels


_CAPABILITY_LABEL_RULE = "capability_state 的标签只提示演出倾向，不证明能力权限、玩家选择、实际行动或尚未公开的选项。"


def _relationship_metric_stage(
    definition: Mapping[str, Any],
    value: int,
) -> str:
    """Project author-defined relationship metric directions into uniform stages independently of metric names."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    bands = list(definition.get("bands") or [])
    band_index = 0
    for index, band in enumerate(bands):
        if int(band["min"]) <= int(value) <= int(band["max"]):
            band_index = index
            break
    if len(bands) <= 1:
        return "cooperative"
    closeness = band_index / (len(bands) - 1)
    if definition.get("relationship_effect") == "negative":
        closeness = 1 - closeness
    stage_index = min(4, 1 + int(closeness * 3))
    return _actor._RELATIONSHIP_STAGES[stage_index]


def _relationship_control(
    engine: NumericV2Engine,
    node: Mapping[str, Any],
    metrics: Mapping[str, int],
) -> dict[str, Any]:
    """Merge metric stages with scene caps, exposing actionable relationship boundaries only."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    beat = node.get("story_beat", {})
    structured_ceiling = str(beat.get("relationship_ceiling") or "")
    if structured_ceiling in _actor._RELATIONSHIP_STAGES:
        # New packages directly obey structured limits.
        scene_ceiling = structured_ceiling
    else:
        scene_text = str(beat.get("catgirl_situation") or "")
        normalized_scene_text = scene_text.replace("：", ":")
        marker_index = normalized_scene_text.find("关系上限:")
        declared_label = (
            normalized_scene_text[marker_index + len("关系上限:"):].strip()
            if marker_index >= 0
            else ""
        )
        scene_ceiling = next(
            (
                stage
                for label, stage in _actor._RELATIONSHIP_STAGE_LABELS.items()
                if declared_label.startswith(label)
            ),
            "intimate",
        )
    metric_ceiling = "intimate"
    for metric_id, definition in engine.metric_schema.items():
        effect = str(definition.get("relationship_effect") or "none")
        if effect not in {"positive", "negative"}:
            continue
        stage = _actor._relationship_metric_stage(definition, int(metrics[metric_id]))
        if _actor._RELATIONSHIP_STAGES.index(stage) < _actor._RELATIONSHIP_STAGES.index(metric_ceiling):
            metric_ceiling = stage
    effective_stage = min(
        (metric_ceiling, scene_ceiling),
        key=_actor._RELATIONSHIP_STAGES.index,
    )
    # 调用方只消费最终上限及对应规则，不构造随后会被投影丢弃的中间表和行为副本。
    return {
        "effective_stage": effective_stage,
        "response_contract": _actor._RELATIONSHIP_RESPONSE_CONTRACTS[effective_stage],
    }


def _story_context_for_actor(
    cast: NumericV2CastProjection,
    story: Mapping[str, Any],
    *,
    beats: tuple[Mapping[str, Any], ...] = (),
) -> dict[str, Any]:
    """Project author intro through cognition contracts, hiding backstage facts during unknown stages."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    contracts = tuple(_actor._acting_contract_for_actor(cast, beat) for beat in beats)
    if any(_actor._acting_contract_restricts_knowledge(contract) for contract in contracts):
        return {"knowledge_scope": _actor._RESTRICTED_KNOWLEDGE_SCOPE}

    intro = cast.intro(story)
    return {
        "background": str(intro.get("background") or ""),
        "player_identity": str(intro.get("player_identity") or ""),
    }


def _project_player_address(player_address: str, *, known: bool) -> str:
    """When names are unknown, expose second-person address only, never configured nicknames."""  # noqa: DOCSTRING_CJK

    if known:
        return str(player_address or "你").strip() or "你"
    return "你"


_PLAYER_AUTHORED_PERFORMANCE_KEYS = frozenset({
    "suggested_inputs",
    "accept_input",
    "alternative_inputs",
})


def _assert_no_unknown_player_address_leak(
    performance: Mapping[str, Any],
    *,
    player_address: str,
    player_address_known: bool,
    player_input: str = "",
) -> None:
    """Unknown stages allow repetition only of complete nicknames exactly disclosed by the player this turn."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    configured_address = str(player_address or "").strip()
    if (
        player_address_known
        or not configured_address
        or configured_address in {"你", "男主"}
        or configured_address in str(player_input or "")
    ):
        return
    # Recommended input is player dialogue, not neko forms of address; inspect neko text/narration only.
    # Reuse Runtime disclosure boundaries, adding mixed-narrative action parentheses and quotation/tone punctuation,
    # so （抬头）哥哥， counts as direct address while 小哥哥/你哥哥 do not.
    boundary = PLAYER_ADDRESS_BOUNDARY_CHARS + r"（）()\[\]【】\"'“”‘’「」『』？?、…～~—"
    pattern = re.compile(
        rf"(?:^|(?<=[{boundary}])){re.escape(configured_address)}(?=$|[{boundary}])",
        flags=re.IGNORECASE,
    )

    def speech_texts(value: Any, key: str = "") -> list[str]:
        if key in _actor._PLAYER_AUTHORED_PERFORMANCE_KEYS:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, Mapping):
            return [text for k, v in value.items() for text in speech_texts(v, str(k))]
        if isinstance(value, (list, tuple)):
            return [text for item in value for text in speech_texts(item)]
        return []

    if any(pattern.search(text) for text in speech_texts(performance)):
        raise NumericV2ActorOutputError("numeric_v2_actor_player_address_leak")


def _acting_context(
    engine: NumericV2Engine,
    cast: NumericV2CastProjection,
    node: Mapping[str, Any],
    metrics: Mapping[str, int],
    character_profile: str,
    *,
    relationship_metrics: Mapping[str, int] | None = None,
    target: Mapping[str, Any] | None = None,
    dialogue_policy: str = "required",
    target_dialogue_policy: str = "required",
) -> dict[str, Any]:
    # Plot identity establishes circumstances. Full persona may shape attention,
    # judgment and the character's own response, but grants no story abilities or
    # player authorization; style_only and relationship ceilings remain stricter.
    # New relationship changes affect performance only next turn, avoiding sudden guarded-to-intimate shifts within
    # one reply after crossing bands. Ability metrics still use settled state.
    from . import numeric_v2_actor as _actor
    relationship_control = _actor._relationship_control(
        engine,
        node,
        relationship_metrics if relationship_metrics is not None else metrics,
    )
    current_contract = _actor._acting_contract_for_actor(cast, node["story_beat"])
    current_character_state = _actor._character_state_for_actor(cast, node["story_beat"])
    target_contract = (
        _actor._acting_contract_for_actor(cast, target["story_beat"])
        if target is not None
        else {}
    )
    target_character_state = (
        _actor._character_state_for_actor(cast, target["story_beat"])
        if target is not None
        else {}
    )
    knowledge_restricted = any(
        _actor._acting_contract_restricts_knowledge(contract)
        for contract in (current_contract, target_contract)
    )
    profile_contract = {
        "persona_scope": (
            "style_only"
            if any(
                contract.get("persona_scope") == "style_only"
                for contract in (current_contract, target_contract)
            )
            else ""
        ),
        "self_reference_mode": (
            "system_neutral"
            if any(
                contract.get("self_reference_mode") == "system_neutral"
                for contract in (current_contract, target_contract)
            )
            else ""
        ),
    }
    visible_persona = _actor._profile_for_acting_contract(character_profile, profile_contract)
    context: dict[str, Any] = {}
    if not knowledge_restricted:
        context.update({
            "story_identity": cast.text(engine.story["intro"]["catgirl_identity"]),
            "story_role_context": str(cast.value(engine.story["catgirl_binding"]["role_overlay"]) or ""),
            "current_scene_state": cast.text(node["story_beat"].get("catgirl_situation")),
        })
    # Transition calls generate both source response and target opening; if either side is amnesiac, hide shared backstage facts,
    # preventing source-known information leaking through target_acting_contract. story_context already supplies knowledge scope once.
    if target is None:
        if labels := _actor._capability_labels(engine, metrics):
            context["capability_state"] = labels
    else:
        target_control = _actor._relationship_control(
            engine,
            target,
            relationship_metrics if relationship_metrics is not None else metrics,
        )
    context["core_persona"] = visible_persona
    context["dialogue_policy"] = dialogue_policy
    if current_character_state:
        context["character_state"] = current_character_state
    if current_contract:
        context["acting_contract"] = {
            key: value
            for key, value in current_contract.items()
            # Review sees these same author permissions. Keep their full conditions
            # for Actor too; permissions are options, never tasks or proof of results.
            if value not in ("", [], {})
        }
    context["relationship_control"] = relationship_control
    if target is not None:
        if target_contract:
            context["target_acting_contract"] = {
                key: value
                for key, value in target_contract.items()
                # Source and target permissions stay separate: entering the next
                # phase must not authorize its actions in the source response.
                if value not in ("", [], {})
            }
        if target_character_state:
            context["target_character_state"] = target_character_state
        context["target_dialogue_policy"] = target_dialogue_policy
        context["target_relationship_control"] = target_control
    return context


def _author_entry_situation(acting_context: Mapping[str, Any]) -> str:
    """Keep only unique legacy staging, preserving excerpts embedded in other sentences."""

    current_scene_state = str(acting_context.get("current_scene_state") or "").strip()
    character_state = acting_context.get("character_state")
    if isinstance(character_state, Mapping):
        states = [text for key in ("catgirl_state", "player_state", "environment_state")
                  if (text := str(character_state.get(key) or "").strip())]
        if current_scene_state in states:
            return ""
        # Workshop prepends all three states in this order. Only remove the
        # exact compiled prefix, never search the author's prose for a sentence.
        if len(states) > 1:
            prefix = "".join(text if text[-1] in "。！？" else text + "。" for text in states)
            if current_scene_state.startswith(prefix):
                return current_scene_state[len(prefix):].lstrip()
    return current_scene_state


def _author_entry_prompt_text(acting_context: Mapping[str, Any]) -> str:
    """Render author staging separately from the character identity and persona."""
    from . import numeric_v2_actor as _actor

    entry_state_lines: list[str] = []
    current_scene_state = _actor._author_entry_situation(acting_context)
    character_state = acting_context.get("character_state")
    if current_scene_state:
        entry_state_lines.append(f"作者入幕规划中的处境：{current_scene_state}")

    if isinstance(character_state, Mapping):
        catgirl_state = str(character_state.get("catgirl_state") or "").strip()
        if catgirl_state:
            entry_state_lines.append(f"作者入幕规划中的角色状态：{catgirl_state}")
        player_state = str(character_state.get("player_state") or "").strip()
        if player_state:
            entry_state_lines.append(f"作者入幕规划中的玩家处境：{player_state}")
        environment_state = str(character_state.get("environment_state") or "").strip()
        if character_state.get("temporal_context"):
            entry_state_lines.append("作者入幕时序规划：" + json.dumps(character_state["temporal_context"], ensure_ascii=False))
        if environment_state:
            entry_state_lines.append(f"作者入幕规划中的环境：{environment_state}")
        # Structured opening/transition prompts already carry this cast-projected
        # author plan. Retain it in ordinary role text without treating it as
        # committed history or bypassing the existing identity/knowledge gates.
        continuity = character_state.get("continuity_from_previous") or []
        if continuity:
            entry_state_lines.append(
                "作者入幕延续规划（须核对实际开场、已提交历史与本轮授权，"
                "不是已发生事实、任务或新增权限）：\n" + "\n".join(continuity)
            )
    if entry_state_lines:
        entry_state_lines.append(
            "这些规划须与实际开场及已提交历史核对；动态变化承接 story_so_far 已提交事实，不能复位；"
            "作者身份、能力、认知/记忆限制与硬边界持续有效。"
        )
    return "\n".join(entry_state_lines)


def _role_prompt_text(
    *,
    catgirl_name: str,
    acting_context: Mapping[str, Any],
    story_context: Mapping[str, Any] | None = None,
) -> str:
    """Render identity, persona and continuing limits without author staging."""

    lines = [f"你是：{catgirl_name}。"]
    # Accept stable premises already filtered by cognition contracts, never adding backstage identities/future plot to character knowledge.
    for key, label in (("player_identity", "玩家身份"),
                       ("knowledge_scope", "认知范围")):
        value = str((story_context or {}).get(key) or "").strip()
        if value:
            lines.append(f"{label}：{value}")
    story_identity = str(acting_context.get("story_identity") or "").strip()
    if story_identity:
        lines.append(f"剧本身份：{story_identity}")
    story_role_context = str(acting_context.get("story_role_context") or "").strip()
    if story_role_context:
        lines.append(f"剧本中的职责与背景：{story_role_context}")
    core_persona = str(acting_context.get("core_persona") or "").strip()
    if core_persona:
        lines.append(f"性格与说话方式：{core_persona}")
    capability_state = acting_context.get("capability_state")
    if capability_state:
        lines.append("非关系演绎参考（不证明权限、选择或行动）：" + "；".join(capability_state))
    acting_contract = acting_context.get("acting_contract")
    if isinstance(acting_contract, Mapping):
        allowed_behaviors = [str(item).strip() for item in acting_contract.get("allowed_behaviors") or []
                             if str(item).strip()]
        if allowed_behaviors:
            # Ordinary turns consume natural role text rather than the raw contract.
            # Preserve author conditions without turning a permission into a checklist.
            lines.append("你可自主选择的行为（可选权限，不是待办或已完成事实；"
                         "仍受当前认知、关系、禁令和实际前提限制）：" + "；".join(allowed_behaviors))
        assertable_facts = [
            str(item).strip()
            for item in acting_contract.get("assertable_self_facts") or []
            if str(item).strip()
        ]
        if assertable_facts:
            lines.append("当前可以自然确认的自身事实：" + "；".join(assertable_facts))
        cognition_state = str(acting_contract.get("cognition_state") or "").strip()
        memory_state = str(acting_contract.get("memory_state") or "").strip()
        if cognition_state or memory_state:
            state_parts = [part for part in (cognition_state, memory_state) if part]
            lines.append("认知与记忆限制：" + "、".join(state_parts))

    relationship_control = acting_context.get("relationship_control")
    if isinstance(relationship_control, Mapping):
        response_contract = str(
            relationship_control.get("response_contract") or ""
        ).strip()
        if response_contract:
            lines.append(f"与玩家的当前关系：{response_contract}")
    dialogue_policy = str(acting_context.get("dialogue_policy") or "").strip()
    if dialogue_policy == "forbidden":
        lines.append("本轮只能用动作表达，不能说出对白。")
    elif dialogue_policy == "optional":
        lines.append("本轮可以自然选择动作、对白或两者。")
    return "\n".join(lines)


def _blocks_to_performance(blocks: list[dict[str, str]]) -> str:
    """Project legacy blocks into mixed performance text for new prompts."""  # noqa: DOCSTRING_CJK

    parts: list[str] = []
    for block in blocks:
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        # Legacy Session ordinary narration already meant parenthesized micro-actions; new records explicitly use action.
        parts.append(f"（{text}）" if block.get("type") in {"action", "narration"} else text)
    return "".join(parts)


def _prompt_container(container: Mapping[str, Any], *, phase: str) -> dict[str, str]:
    """Project old/new Sessions as scene narration plus mixed text, avoiding block protocols in prompts."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if "scene_narration" in container or "performance" in container:
        result = {}
        scene_narration = scene_narration_text(container)
        performance = str(container.get("performance") or "").strip()
        if scene_narration:
            result["scene_narration"] = scene_narration
        if performance:
            result["performance"] = performance
        for position in ("before", "after"):
            texts = [item["text"] for item in container.get("fixed_narrations", []) if item["position"] == position]
            if texts:
                result[f"fixed_narration_{position}"] = "\n\n".join(texts)
        return result

    blocks = content_blocks(container)
    if phase in {"opening", "transition_bridge", "target_opening"}:
        scene_narration = "".join(
            block["text"] for block in blocks if block["type"] == "narration"
        )
        dialogue = "".join(
            block["text"] for block in blocks if block["type"] == "dialogue"
        )
        result = {}
        if scene_narration:
            result["scene_narration"] = scene_narration
        if dialogue:
            result["performance"] = dialogue
        return result
    performance = _actor._blocks_to_performance(blocks)
    return {"performance": performance} if performance else {}


def _json_tokens(value: Any) -> int:
    from . import numeric_v2_actor as _actor
    return _actor.count_tokens(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _history_row(record: Mapping[str, Any]) -> dict[str, Any]:
    from . import numeric_v2_actor as _actor
    row: dict[str, Any] = {
        "phase": "turn",
        "revision": record.get("revision"),
        "player_input": str(record.get("input_text") or "").strip(),
    }
    if isinstance(record.get("segments"), list):
        row["segments"] = [
            {
                "phase": str(segment.get("phase") or ""),
                **_actor._prompt_container(
                    segment,
                    phase=str(segment.get("phase") or ""),
                ),
            }
            for segment in record["segments"]
            if isinstance(segment, Mapping)
        ][:3]
    else:
        row.update(_actor._prompt_container(record, phase="ordinary"))
    return row


def _source_response_tail(segment: Mapping[str, Any]) -> str:
    """Extract a little actual visible content from committed source-response endings."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    visible_blocks = [
        block
        for block in content_blocks(segment)
        if block.get("type") in {"action", "narration", "dialogue"}
        and str(block.get("text") or "").strip()
    ][-_actor.NUMERIC_V2_PREVIOUS_SCENE_TAIL_MAX_BLOCKS:]
    if not visible_blocks:
        return ""

    selected: list[dict[str, str]] = []
    remaining_tokens = _actor.NUMERIC_V2_PREVIOUS_SCENE_TAIL_MAX_TOKENS
    for block in reversed(visible_blocks):
        block_type = str(block.get("type") or "")
        text = str(block.get("text") or "").strip()
        wrapper_tokens = _actor.count_tokens("（）") if block_type in {"action", "narration"} else 0
        text_budget = max(0, remaining_tokens - wrapper_tokens)
        if text_budget <= 0:
            continue
        if _actor.count_tokens(text) > text_budget:
            # Keep dialogue endings and action beginnings, preserving final tone without half an action result.
            text = (
                truncate_head_tail_tokens(text, 0, text_budget, separator="")
                if block_type == "dialogue"
                else truncate_to_tokens(text, text_budget)
            ).strip()
        if not text:
            continue
        projected = {"type": block_type, "text": text}
        rendered = _actor._blocks_to_performance([projected])
        rendered_tokens = _actor.count_tokens(rendered)
        if rendered_tokens > remaining_tokens:
            continue
        selected.insert(0, projected)
        remaining_tokens -= rendered_tokens
    return _actor._blocks_to_performance(selected)


def _current_scene_history_row(
    record: Mapping[str, Any],
    *,
    current_node_id: str,
    include_previous_scene_tail: bool = False,
) -> dict[str, Any]:
    """Transition records retain bridges/target openings; first turns additionally project limited visible old-scene aftermath."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    row = _actor._history_row(record)
    from_node_id = str(record.get("from_node_id") or "")
    to_node_id = str(record.get("to_node_id") or "")
    if (
        from_node_id == current_node_id
        or to_node_id != current_node_id
        or not isinstance(row.get("segments"), list)
    ):
        return row
    projected_segments: list[dict[str, Any]] = []
    for segment in row["segments"]:
        if segment.get("phase") != "source_response":
            projected_segments.append(segment)
            continue
        if include_previous_scene_tail:
            original_source = next((part for part in record.get("segments", [])
                                    if isinstance(part, Mapping)
                                    and part.get("phase") == "source_response"), {})
            # _history_row has renamed originals to fixed_narration_before/after;
            # content_blocks cannot read those prompt-only fields and would lose
            # delivered source text. Read its captured original so display order,
            # echo handling and saved name bindings survive the existing tail cap.
            # Keep the old projection for all other sources, including legacy
            # content whose dialogue blocks were already combined for prompts.
            tail_source = (original_source if original_source.get("fixed_narrations")
                           and ("performance" in original_source or "scene_narration" in original_source)
                           else segment)
            tail = _actor._source_response_tail(tail_source)
            if tail:
                # Synthetic content exists only in this prompt, never writes Session, and carries neither old player input nor full prior-scene responses.
                projected_segments.append({
                    "phase": "previous_scene_tail",
                    "performance": tail,
                })
    return {
        **row,
        # Player input belongs to the previous scene; current scenes inherit only short epilogues, transition facts, and target openings.
        "player_input": "",
        "segments": projected_segments,
    }


def _history(
    session: ScriptSessionV2,
    *,
    max_tokens: int,
    max_turns: int | None = None,
    include_previous_scene_tail: bool = False,
    diagnostics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Retain only this visit's continuous complete suffix, dropping earlier whole turns when budgets require."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    budget = max(0, int(max_tokens))
    opening = {
        "phase": "opening",
        "revision": 0,
        "player_input": "",
        **_actor._prompt_container(session.opening_performance, phase="opening"),
    }
    current_node_id = str(session.current_node_id)
    # Actor/Evaluator share current-node backtracking so models see identical scene boundaries.
    visit_records, entered_current_node = current_scene_records(session)

    rows = ([] if entered_current_node else [opening]) + [
        _actor._current_scene_history_row(
            record,
            current_node_id=current_node_id,
            include_previous_scene_tail=include_previous_scene_tail,
        )
        for record in reversed(visit_records)
    ]
    if not rows:
        rows = [opening]
    available_revisions = [
        row.get("revision")
        for row in rows
        if isinstance(row.get("revision"), int)
    ]
    if max_turns is not None:
        # Trim tiers from the earliest complete record only, never splitting turns or transition segments.
        rows = rows[-max(1, min(2, int(max_turns)) if optimized_turn_enabled() else int(max_turns)):]
    selected: list[dict[str, Any]] = []
    for row in reversed(rows):
        candidate = [row, *selected]
        if _actor._json_tokens(candidate) <= budget:
            selected = candidate
            continue
        # If an earlier turn does not fit, stop backfilling older records too, avoiding temporal gaps.
        break
    if not selected and rows:
        # Latest turns directly support current responses and must never disappear silently; final total-budget validation reports explicit errors.
        selected = [rows[-1]]
    if diagnostics is not None:
        included_revisions = [
            row.get("revision")
            for row in selected
            if isinstance(row.get("revision"), int)
        ]
        diagnostics.clear()
        diagnostics.update({
            "history_available_revisions": available_revisions,
            "history_preselected_revisions": included_revisions,
            "history_preselection_dropped_revisions": [
                revision
                for revision in available_revisions
                if revision not in included_revisions
            ],
        })
    return selected


def _story_so_far_row_text(row: Mapping[str, Any]) -> str:
    """Render one real historical record as narrative understandable to player and neko."""  # noqa: DOCSTRING_CJK

    parts: list[str] = []
    player_input = str(row.get("player_input") or "").strip()
    if player_input:
        parts.append(f"玩家 | {player_input}")
    segments = row.get("segments")
    if isinstance(segments, list):
        for segment in segments:
            if not isinstance(segment, Mapping):
                continue
            scene_narration = str(segment.get("scene_narration") or "").strip()
            performance = str(segment.get("performance") or "").strip()
            if segment.get("phase") == "previous_scene_tail" and performance:
                parts.append(
                    "上一幕尾声（只承接你当时可见的情绪和姿态，不作为当前任务）："
                    f"{performance}"
                )
                continue
            if scene_narration:
                parts.append(f"场景／NPC | {scene_narration}")
            if segment.get("fixed_narration_before"):
                parts.append("已展示的作者原文 | " + segment["fixed_narration_before"])
            if performance:
                parts.append(f"角色（你） | {performance}")
            if segment.get("fixed_narration_after"):
                parts.append("已展示的作者原文 | " + segment["fixed_narration_after"])
    else:
        scene_narration = str(row.get("scene_narration") or "").strip()
        performance = str(row.get("performance") or "").strip()
        if scene_narration:
            parts.append(f"场景／NPC | {scene_narration}")
        if row.get("fixed_narration_before"):
            parts.append("已展示的作者原文 | " + row["fixed_narration_before"])
        if performance:
            parts.append(f"角色（你） | {performance}")
        if row.get("fixed_narration_after"):
            parts.append("已展示的作者原文 | " + row["fixed_narration_after"])
    return "\n".join(parts)


def _story_so_far_text(history_rows: Sequence[Mapping[str, Any]]) -> str:
    """Render the current scene's complete committed history for Actor."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    return "\n\n".join(
        rendered
        for row in history_rows
        if (rendered := _actor._story_so_far_row_text(row))
    )


def _staged_history_evidence_ref(history: Sequence[Mapping[str, Any]], quote: str, *, source: str) -> str:
    """Reference one whole source field that still appears in the packed current-visit history."""
    from . import numeric_v2_actor as _actor

    matches = []
    fields = {"scene_narration": "场景／NPC", "performance": "角色（你）",
              "fixed_narration_before": "之前的作者", "fixed_narration_after": "之后的作者"}
    visible_history = [row for row in history if _actor._story_so_far_row_text(row)]
    for distance, row in enumerate(reversed(visible_history), 1):
        if source == "committed_player_input":
            if str(row.get("player_input") or "").strip() == quote:
                matches.append(f"story_so_far 倒数第{distance}个完整回合的玩家原话")
            continue
        parts = row.get("segments")
        for part in parts if isinstance(parts, list) else [row]:
            if not isinstance(part, Mapping) or part.get("phase") in {"previous_scene_tail", "transition_bridge"}:
                continue
            matches.extend(
                f"story_so_far 倒数第{distance}个完整回合的{label}原文"
                for field, label in fields.items() if str(part.get(field) or "").strip() == quote
            )
    return matches[0] if len(matches) == 1 else ""


def _current_scene_fact_index(
    session: ScriptSessionV2,
    *,
    query: str = "",
    max_tokens: int = 900,
    within_prompt: Callable[[Mapping[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """Pack complete committed originals, never treating a request prefix as its result."""  # noqa: DOCSTRING_CJK

    # Keep structured provenance until final packing: a rendered string cannot
    # safely identify originals already carried by another evidence attachment.
    return current_scene_history_index(session, query, max_tokens=max_tokens,
                                       within_prompt=within_prompt)
