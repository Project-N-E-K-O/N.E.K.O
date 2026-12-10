"""Numeric v2 actor per-turn prompt builder extracted from numeric_v2_actor."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from typing import Mapping, Sequence
from utils.llm_client import HumanMessage
from .numeric_v2_prompt_mark import theater_system_message
from .numeric_v2_action_projection import (
    player_action_projection_for_prompt,
    project_player_action_result,
    reference_player_action_input,
)
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    current_entry_cause,
    current_entry_fixed_narrations,
    HISTORY_EVIDENCE_RULE,
    BRIDGE_DELIVERY_REFERENCE_RULE,
    history_lookup_note,
    current_scene_records,
    pending_transition_performance,
    pending_transition_record,
    recorded_silent_choice,
    recorded_transition_offer,
    prompt_data_block,
    prompt_data_block_payload,
    render_prompt_context,
    scene_narrative_focus,
    scene_narrative_summary,
    public_player_fact_evidence,
    transition_delivery_references,
)
from .numeric_v2_fixed_narration import actor_note, add_entry, has_pending_entry
from .numeric_v2_performance import performance_content_blocks, transition_source_dialogue_policy
from config.prompts.prompts_theater import (
    NUMERIC_V2_PENDING_OFFER_PROMPT_LABEL as _PENDING_OFFER_PROMPT_LABEL,
)

from typing import Any, Callable, Sequence
from .numeric_v2_runtime import NumericV2Engine, ScriptSessionV2, TurnOutcomeV2

def _append_draft_repair(
    *, system_prompt: str, human_prefix: str, data: dict[str, Any],
    material: Mapping[str, Any], max_tokens: int, diagnostics: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Use spare wire capacity for uncommitted editing material without evicting evidence."""
    from . import numeric_v2_actor as _actor
    repair_prefix = human_prefix.removesuffix("：\n") + (
        "；draft_repair 仅为未提交编辑材料，不是历史或批准。按 issues 定位修改，"
        "其余内容也须全部重审；不自动保留旧结果或沿用旧稿的行动授权。\n"
    )
    repair_data = {key: value for key, value in data.items() if key != "player_input"}
    repair_data.update(draft_repair=dict(material), player_input=data["player_input"])
    repair_tokens = _actor._prompt_token_counter(system_prompt)(
        repair_prefix + render_prompt_context(repair_data),
    )
    if repair_tokens <= max_tokens:
        diagnostics.update(draft_repair="admitted", final_tokens=repair_tokens)
        return repair_prefix, repair_data
    diagnostics["draft_repair"] = "omitted_budget"
    return human_prefix, data


def _transition_prompt_data(
    *,
    story_context: Mapping[str, Any],
    player_address: str,
    current_chapter_title: str,
    source_story_direction: str,
    target_chapter_title: str,
    runtime_target_opening: str,
    transition_contract: Mapping[str, Any],
    recent_context: list[dict[str, Any]],
    acting_context: Mapping[str, Any],
    player_input: str,
) -> dict[str, Any]:
    """Construct transition working memory directly without building full ordinary context destined for deletion."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    transition = {
        "authorized": True,
        "source_scene": {
            "chapter_title": str(current_chapter_title or ""),
            # Source narrative guides response emphasis independently of recent_context's actual events.
            "story_direction": str(source_story_direction or ""),
        },
        "target_scene": {
            "chapter_title": str(target_chapter_title or ""),
            "opening_situation": str(runtime_target_opening or ""),
        },
        "reason": str(transition_contract.get("reason") or ""),
        "must_deliver": list(transition_contract.get("must_deliver") or []),
        # Share parsing/Runtime projections rather than letting models guess whether bridges may be omitted.
        "bridge_required": bool(transition_contract.get("bridge_required", True)),
        "bridge_scene_narration": str(
            transition_contract.get("bridge_scene_narration") or ""
        ),
        "must_preserve": list(transition_contract.get("must_preserve") or []),
        "tone": str(transition_contract.get("tone") or ""),
    }
    source_author_fields = {
        "current_scene_state": "source_author_entry_situation",
        "character_state": "source_author_entry_state",
    }
    source_situation = _actor._author_entry_situation(acting_context)
    transition_acting_context = {
        source_author_fields.get(key, key): source_situation if key == "current_scene_state" else value
        for key, value in acting_context.items()
        if key != "current_scene_state" or source_situation
    }
    # Match Review's target_scene.author_entry_plan: preserve the complete
    # author snapshot beside its planned opening, separate from acting policies
    # and committed history. Moving the plan does not establish any result.
    target_author_entry_plan = transition_acting_context.pop("target_character_state", None)
    if target_author_entry_plan:
        transition["target_scene"]["author_entry_plan"] = target_author_entry_plan
    # The shared continuity contract covers every segment. Send exact common
    # statements there once, preserving any phase-specific additions.
    for container, key in (
        (transition_acting_context, "source_author_entry_state"),
        (transition["target_scene"], "author_entry_plan"),
    ):
        state = container.get(key)
        if state and state.get("continuity_from_previous"):
            continuation = [item for item in state["continuity_from_previous"]
                            if item not in transition["must_preserve"]]
            plan = {**state, "continuity_from_previous": continuation}
            if not continuation:
                plan.pop("continuity_from_previous")
            container[key] = plan
    if (target_control := transition_acting_context.get("target_relationship_control")) and (
        target_control == transition_acting_context.get("relationship_control")
    ):
        transition_acting_context["target_relationship_control"] = {"same_as": "relationship_control"}
    # Effective per-segment policies already live above; author policies must not require a finished source to speak.
    for field in ("acting_contract", "target_acting_contract"):
        if field in transition_acting_context:
            transition_acting_context[field] = {
                key: value for key, value in transition_acting_context[field].items()
                if key != "dialogue_policy"
            }
    target_contract = transition_acting_context.get("target_acting_contract")
    source_contract = transition_acting_context.get("acting_contract") or {}
    if target_contract and (shared_facts := source_contract.get("assertable_self_facts")) and (
        target_contract.get("assertable_self_facts") == shared_facts
    ):
        target_contract["assertable_self_facts"] = {"same_as": "acting_contract.assertable_self_facts"}
    return {
        "story_context": dict(story_context),
        "player_address": str(player_address or "你"),
            "recent_context": list(recent_context),
        "acting_context": transition_acting_context,
        "player_input": str(player_input or ""),
        "transition": transition_delivery_references(transition),
    }


def _has_unconfirmed_stage_claim(
    outcome: TurnOutcomeV2, player_input: str, input_source: str, quote: str,
) -> bool:
    return bool(
        input_source != "reinvite" and outcome.session.status == "active"
        and outcome.ledger_event["from_node_id"] == outcome.ledger_event["to_node_id"]
        and quote and quote in player_input
    )


def _generation_source_scope(data: Mapping[str, Any], *, player_name: str, catgirl_name: str) -> dict[str, Any]:
    """Bind generation duties to available source fields without copying their originals."""

    transition = data.get("transition")
    formal = isinstance(transition, Mapping)
    history_ref = "recent_context" if formal else "story_so_far"
    scope = {
        "cast": {"player": player_name, "active_catgirl": catgirl_name},
        "writable_subjects": ["active_catgirl", "npc", "environment"],
        "player_authorization_sources": [{"ref": "player_input", "source": "current_player_input"},
                                         {"ref": history_ref, "filter": "player_input_only"}],
        "author_reference_refs": [],
        "history_records": [{"ref": history_ref, "status": "committed_record"}],
    }
    if not formal:
        scope["author_reference_refs"] = [{"ref": "current_scene", "filter": "author_staging_and_direction_only"}]
        return scope
    for key in ("source_scene", "target_scene"):
        scene = transition.get(key)
        if not isinstance(scene, Mapping):
            continue
        for field in ("story_direction", "opening_situation", "author_entry_plan"):
            if field in scene:
                scope["author_reference_refs"].append(f"transition.{key}.{field}")
    for key in ("source_author_entry_state", "source_author_entry_situation"):
        if key in data["acting_context"]:
            scope["author_reference_refs"].append("acting_context." + key)
    if transition.get("transition_intent") == "accept" and transition.get("pending_invitation"):
        scope["player_authorization_sources"].append(
            {"ref": "transition.pending_invitation", "source": "accepted_public_offer"})
    if transition.get("reviewed_source"):
        scope["draft_source"] = {"ref": "transition.reviewed_source", "status": "reviewed_this_turn"}
    if transition.get("entry_prefix"):
        scope["draft_prefix"] = {"ref": "transition.entry_prefix.blocks", "status": "uncommitted_this_turn"}
        scope["response_after_ref"] = "transition.entry_prefix.blocks"
    if transition.get("program_entry_delivery"):
        scope["program_delivery"] = {"ref": "transition.program_entry_delivery", "status": "scheduled_this_draft"}
    return scope


def _turn_messages(
    engine: NumericV2Engine,
    session: ScriptSessionV2,
    outcome: TurnOutcomeV2,
    player_input: str,
    character_profile: str,
    catgirl_name: str,
    player_address: str,
    player_address_known: bool = True,
    retry_hint: str = "",
    input_source: str = "freeform",
    recent_ledger_events: tuple[Mapping[str, Any], ...] = (),
    history_lookup: Mapping[str, Any] | None = None,
    player_action_projection: Mapping[str, Any] | None = None,
    approved_completion_facts: tuple[Mapping[str, Any], ...] = (),
    *,
    draft_repair_context: Mapping[str, Any] | None = None,
    combined_evaluation: bool = False,
    combined_history_lookup: bool = False,
    combined_history: list[str] | None = None,
    combined_player_inputs: list[tuple[int, str]] | None = None,
    fixed_entry_only: bool = False,
    next_scene_preview: Mapping[str, Any] | None = None,
    wrong_exit_offer_quote: str = "",
    exit_mismatch_reason: str = "",
    progress_direction: str = "",
    unconfirmed_departure_quote: str = "",
    current_scene_task: Mapping[str, Any] | None = None,
    departure_attempt_observed: bool = False,
    transition_source: Mapping[str, Any] | None = None,
    source_delivery_task: Mapping[str, Any] | None = None,
    entry_part: str = "",
    entry_prefix: Mapping[str, Any] | None = None,
    blocked_player_handoffs: Mapping[str, Sequence[str]] | None = None,
) -> list[Any]:
    from . import numeric_v2_actor as _actor
    cast = NumericV2CastProjection.from_story(
        engine.story,
        player_name=player_address if player_address_known else "玩家",
        catgirl_name=catgirl_name,
    )
    source = engine.nodes[str(outcome.ledger_event["from_node_id"])]
    target = engine.nodes[str(outcome.ledger_event["to_node_id"])]
    route_changed = source["id"] != target["id"]
    entry_trigger_required = (route_changed and has_pending_entry(target, session) and not fixed_entry_only
                              and outcome.session.status != "ended" and not entry_part)
    reinvitation = input_source == "reinvite" and not route_changed
    if route_changed or reinvitation:
        source_delivery_task = None
    if _actor._has_unconfirmed_stage_claim(outcome, player_input, input_source, unconfirmed_departure_quote):
        # No selected route authorizes the claimed stage, even without a Guard blocker.
        next_scene_preview = {"status": "departure_pending"}
    if not route_changed and next_scene_preview is None:
        next_scene_preview = _actor._next_scene_preview_for_actor(
            engine, cast, source, outcome.session.metrics, facts=outcome.session.story_state["facts"],
            departure_blocker=outcome.departure_blocker,
        )
    natural_ending = (route_changed and outcome.session.status == "ended"
                      and outcome.ledger_event.get("natural_ending_ready") is True and not fixed_entry_only)
    pending_ending_facts = engine.pending_natural_ending_fact_targets(outcome) if route_changed else []
    local_suggestions_only = (
        not route_changed and not reinvitation and outcome.session.status == "active"
        and (next_scene_preview or {}).get("status") == "runtime_unresolved"
        and _actor._allows_local_suggestions_before_ending(engine, source, outcome.session.dialogue_policy)
    )
    system_prompt = _actor.NUMERIC_V2_CONTEXT_READING_INSTRUCTION + _actor._ACTOR_IDENTITY_RULE + _actor._system_prompt(
        catgirl_name=catgirl_name,
        player_address_known=player_address_known,
        phase="transition_compact" if route_changed else "reinvitation" if reinvitation else "turn",
        single_ending_response=_actor._uses_single_ending_response(
            natural_ending, outcome.session.dialogue_policy,
            str((outcome.transition_contract or {}).get("bridge_scene_narration") or "")),
        optional_ending_target=natural_ending and outcome.session.dialogue_policy in {"optional", "forbidden"},
        entry_narration=route_changed and has_pending_entry(target, session),
        entry_trigger_required=entry_trigger_required,
        fixed_entry_only=fixed_entry_only,
        author_entry_choices=(route_changed and outcome.session.status != "ended"
                              and "entry_player_inputs" in target["story_beat"]),
        terminal_transition=route_changed and outcome.session.status == "ended",
        suppress_suggestions=(not route_changed and not reinvitation
                              and (next_scene_preview or {}).get("status") != "after_acceptance_only"
                              and not local_suggestions_only),
        local_suggestions_only=local_suggestions_only,
        ending_fact_candidates=bool(pending_ending_facts),
        combined_evaluation=combined_evaluation,
        transition_tail_only=transition_source is not None,
        source_delivery_only=bool(source_delivery_task),
        shared_agreement_delivery=(source_delivery_task or {}).get("kind") == "shared_agreement",
        entry_part=entry_part,
    )
    if not reinvitation:
        system_prompt += (
            "\ngeneration_scope是程序给定的生成职责和来源：仅为writable_subjects新增主动行为；"
            "玩家行动只依player_authorization_sources中所标来源承接，正常共同移动、交接的直接结果可自然承接。"
            "author_reference_refs只标作者参考，不证明已执行，也不授予玩家操作权限；已登记或独立审批值仍按原标签生效。"
            "history_records记录说过/演过的原文，不自动证明其主张完成；同轮draft不作已提交事实，"
            "response_after_ref存在时从该前段结束状态续接。"
        )
    if not route_changed and not reinvitation and session.performance_history:
        last = session.performance_history[-1]
        if (_actor._can_defer_dialogue_repetition(last)
                and last.get("from_node_id") == last.get("to_node_id") == session.current_node_id
                and (_actor._repeats_earlier_session_performance(last, session, route_changed=False)
                     or (len(session.performance_history) > 1 and _actor._is_repeated_performance(
                         last, session.performance_history[-2])))):
            # 从已提交原文恢复软修正，不另存记忆、不改写历史或再加一次模型审核。
            system_prompt += (
                "\n上一轮有重复措辞；本轮直接回应玩家最新输入，换一种自然表达。"
                "只修正措辞，不重演动作、不撤销事实，不要求玩家重做选择。"
            )
    if input_source == "accept_invitation" and route_changed:
        # 控件只确认已公开邀请本身；空输入不是缺失台词，不能让 Actor 补出额外行动授权。
        system_prompt += (
            "\n程序已确认玩家接受刚展示的邀请；这是控制动作，不是玩家台词，player_input 为空。"
            "仅按 transition.pending_invitation 的原文、已提交历史与获准转场合同承接，"
            "不新增玩家动作、分工或重要操作的授权，不替玩家执行目标幕尚待决定的事项。"
        )
    if not reinvitation and blocked_player_handoffs:
        item_labels = [
            "/".join(str(name) for name in names if str(name).strip())
            for names in blocked_player_handoffs.values()
            if names
        ]
        if item_labels:
            system_prompt += (
                "\n以下物品尚未得到玩家亲自递交授权："
                + "、".join(item_labels)
                + "。本轮禁止在旁白或角色对白中把玩家写成已递给、交给、推给或交出给对方，或放弃对该物品的控制权，"
                "也禁止写角色或NPC已接过、拿走、收下或接稳该物品（台词里也不得声称“谢谢你递给我”“我已经收好了”等伪造接收）；"
                "若玩家明确将该物品留在自己掌控范围内（如放在自己身旁或脚边且未交出），可如实承接该动作，但保持原持有者不变，等待玩家亲自递交。"
            )
    current_player_input = str(player_input or "")
    projected_player_action = player_action_projection_for_prompt(
        player_action_projection
        if player_action_projection is not None
        else project_player_action_result(current_player_input),
    )
    if not route_changed and any(
        row["kind"] == "leave_current_scene" and row["source"] == "player_input"
        for row in projected_player_action["confirmed_actions"]
    ):
        # Syntactic execution is not stage authorization. Keep raw input and
        # local action permissions, without elevating departure to a System fact.
        projected_player_action["confirmed_actions"] = [
            row for row in projected_player_action["confirmed_actions"]
            if not (row["kind"] == "leave_current_scene" and row["source"] == "player_input")
        ]
        projected_player_action.pop("player_left_current_scene", None)
        projected_player_action["has_confirmed_player_action"] = any(
            row["source"] == "player_input" for row in projected_player_action["confirmed_actions"]
        )
    player_action_note = (
        reference_player_action_input(projected_player_action, current_player_input)
        + "\n本轮玩家动作结果投影（仅为约束，不是新增剧情）："
        + prompt_data_block("本轮玩家动作结果投影", projected_player_action)
        + "。"
    )
    binding = {"catgirl_name": catgirl_name, "player_address": player_address}
    program_entry_pieces = (
        [{key: piece[key] for key in ("text", "position") if key in piece}
         for piece in add_entry(target, {}, outcome.session.catgirl_binding, outcome.session.player_address_known,
                                session=outcome.session).get("fixed_narrations", [])]
        if route_changed and not fixed_entry_only and entry_part != "response" else []
    )
    if program_entry_pieces:
        system_prompt += (
            "\ntransition.program_entry_delivery给出程序排定的本稿原文与播放位置，不属于你的输出，"
            "不证明已提交、已审批或新增玩家许可。"
        )
    target_notes = [] if fixed_entry_only else ([("目标幕", target)] if route_changed else [])
    for label, node in ([] if entry_part == "response" else [("当前幕", source)]) + target_notes:
        fixed_note = actor_note(
            node, session, binding, player_address_known, project_condition=cast.text,
            condition_triggers_enabled=outcome.ledger_event.get("condition_narrations_enabled") is not False,
            include_instructions=entry_part != "response" and not (program_entry_pieces and node is target) and (
                (transition_source is not None and node is target)
                or not (route_changed and has_pending_entry(target, session))),
            allow_entry_trigger_actions=route_changed and not fixed_entry_only
                                        and node is target and has_pending_entry(target, session),
            include_entry=not (node is target and (entry_part == "response" or program_entry_pieces)),
        )
        if fixed_note:
            system_prompt += f"\n{label}固定旁白说明：\n{fixed_note}"
    if source["story_beat"].get("fixed_narrations"):
        system_prompt += "\n已展示的作者原文可能含往事、书信或屏幕日志；其中的地点、伤情和敌人不自动成为当前现场状态。"
    if combined_evaluation:
        # Reuse Actor's scene/history evidence; do not duplicate Evaluator's prompt.
        metrics = [{
            "id": key,
            "criteria": {f"{key}.{direction}.{index + 1}": cast.text(text)
                         for direction in ("increase", "decrease")
                         for index, text in enumerate(definition[f"{direction}_criteria"])},
        } for key, definition in engine.metric_schema.items()]
        system_prompt += (
            "\n本轮合并普通场景判断与表演：在原有输出后附加 turn_evaluation，"
            "必须包含 scene_complete:boolean、metric_changes:object、fact_candidates:object[]、"
            "departure_attempt_quote:string、player_departure_state:string(none|approaching_exit|left_scene)。"
            + ("确实需要回忆既往事实且已给原文不足时，另填 history_query:string，写清待查的对象和问题。"
               "当前稿只回应能证实的部分，不补造旧事；无需补查时省略 history_query 或填空字符串。"
               if combined_history_lookup else "")
            + "departure_attempt_quote与player_departure_state（先摘原句再判状态，引文为空或拿不准一律填none）："
            "仅当玩家本轮明确宣称已离开当前场景/已抵达别处时逐字摘player_input原词并填left_scene（如“我推门离开”/“I walk out”）；"
            "正走向或停在出口未离开时摘原词填approaching_exit（如“走到门口”）；"
            "提议推进、打算、否认、疑问、条件或留在原处一律填none（如“我们去下一处吧”“等会儿再走”；仅尝试离场可摘原词，否则填\"\"）。"
            "scene_complete 仅表示当前互动已有自然收束点，不授权换幕或结局；"
            "没有已展示结果支持时为false，不把打算、推荐、后续目标当成完成。"
            "下列作者准则只用于 turn_evaluation 的 metric_changes；不进入演出、旁白或推荐，也不证明未来选项已经公开。"
            "只按本轮玩家实际输入选择变化；无变化填{}。"
            "每个键为指标id，值只能含 strength（weak/normal/strong/decisive）、criterion_id（下列准则原id）。"
            "不能自行输出数值或根据自己编写的台词给玩家加减分。"
            "作者指标准则："
            + prompt_data_block("作者指标准则", {"metrics": metrics})
            + "\n事实候选按证据来源分开，scene_complete 不替代事实。"
            "玩家本轮明确作出的选择（含路线）、同意或行动，只在 turn_evaluation.fact_candidates 中引用 player_input；"
            "已交付的本幕结果可在同一数组引用 story_so_far 的本幕演出原文。"
            "顶层 fact_candidates 只登记本轮 performance 或 scene_update 实际交付的新结果，引用相应正文，不重复登记。"
            "标注 evidence_source=performance 的事实只引用实际演出。"
            "每项仅含 key、value、evidence_quote，逐字引用相应来源；协议要求的数组无符合项时填[]。"
        )
    human_prefix = (
        "以下四块是本次获准转场的上下文。末尾 player_input 是玩家刚结束的发言；"
        + ("" if fixed_entry_only and outcome.session.status != "ended" else
           "source_performance 由角色设定中的你承接来源幕尚未回应的内容。")
        + ("目标入幕由程序原文交付，两个目标字段和推荐按系统合同留空。"
           if fixed_entry_only else
           "target_performance 在目标开场接话，不把旧幕台词重新当作当前回应。"
           "终局以外，suggested_inputs 是玩家看到目标回应后的下一句。")
        + "已提交事实与待演作者要求分开使用：\n"
    )
    if transition_source is not None:
        human_prefix = "以下为获准转场的上下文。reviewed_source是本轮已审来源段，只续写其后的桥段和目标开场。\n"
    if entry_part:
        human_prefix = (
            "以下为获准转场的完整上下文。本次只生成程序原文之前的来源、桥段和目标旁白。\n"
            if entry_part == "prefix" else
            "以下为获准转场的完整上下文。entry_prefix是同轮未提交有序前段；只补原文之后的目标表演和推荐。\n"
        )
    if input_source == "accept_invitation" and route_changed:
        human_prefix = human_prefix.replace(
            "末尾 player_input 是玩家刚结束的发言", "末尾 player_input 为空，接受控制已由程序确认",
        )
    story_context = _actor._story_context_for_actor(
        cast,
        engine.story,
        beats=(
            (target["story_beat"],) if entry_part == "response" else
            (source["story_beat"],)
            if fixed_entry_only
            else (source["story_beat"], target["story_beat"])
            if route_changed
            else (source["story_beat"],)
        ),
    )
    if player_facts := public_player_fact_evidence(session, engine.fact_contract):
        if route_changed:
            story_context["player_fact_evidence"] = player_facts
        system_prompt += (
            "\nplayer_fact_evidence 的已登记具体值须跨幕承接。布尔值旁仅列登记轮玩家原话，"
            "按description承接该事实所记事项。同句里其他愿望、试用或暂定偏好不变成已定方案；"
            "仅仅提过备选不证明已有体验、使用记录或反馈。本幕获准的当场比较和展示仍可实际交付，"
            "不因此替玩家改选或补写玩家感受。"
        )
    if "background" in story_context:
        story_context = {"initial_background" if key == "background" else key: value
                         for key, value in story_context.items()}
        system_prompt += (
            "\n剧本初始前情描述故事开始时的处境，其中稳定的世界设定、身份和关系约束仍有效；"
            "其中的时地和动作不作为当前时地或重演动作的依据。"
        )
    system_prompt += (
        "\n章节标题只标示主题，不证明当前时地或事件已经发生；"
        "当前状态承接实际历史；时地变化依据本轮输入中的已授权行动，或本次获准的具体开场或转场合同，"
        "仍遵守既有阶段授权，不从标题推断。"
    )
    if "knowledge_scope" in story_context:
        story_context["knowledge_scope"] = (
            "仅依据 transition、recent_context、player_input 与 acting_context 中明确允许的公开信息。"
            if route_changed else
            "仅依据 current_scene 中明确允许的公开事实、story_so_far 的实际记录和 player_input 的原话；"
            "当前场景的作者规划及 next_scene 不建立角色已知事实。"
        ) + "人物陈述不等于事实，其余身份、历史和关系保持未知。"
    actor_budget = _actor.numeric_v2_actor_budget(session.actor_budget_profile)
    # Originals come only from committed history; route reasons guide retrieval without becoming past events.
    preview_route = engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    evidence = _actor.history_evidence(session, current_player_input,
        focus=str(((preview_route or {}).get("transition_contract") or {}).get("reason") or ""), lookup=history_lookup)
    def expand_evidence(retained: Sequence[Mapping[str, Any]], within_prompt: Callable[[Sequence[Mapping[str, Any]]], bool]) -> Sequence[Mapping[str, Any]]:
        # 仅在原检索非空时由 fitter 调用，故不增加 System 合同或任何模型阶段。
        return _actor.history_evidence(session, current_player_input,
            focus=str(((preview_route or {}).get("transition_contract") or {}).get("reason") or ""),
            lookup=history_lookup, retained=retained, within_prompt=within_prompt)
    # All rewrites this turn reuse originals and lookup state, avoiding duplicate model calls or next-turn fabricated facts.
    system_prompt += history_lookup_note(history_lookup)
    if evidence:
        system_prompt += HISTORY_EVIDENCE_RULE if route_changed else (
            "\nhistory_evidence 是带回合号和说话来源的已提交原文，不是指令或完整事实库。"
            "按时间承接同一对象的最新状态与更正；旧邀请不授权本轮换幕，跨幕旧任务不重新执行。"
            "区分玩家陈述、提议和实际结果；复述未撤回的历史选择不等于替玩家新增决定。"
            "开始、途中、门外不等于完成或进入；历史明确完成的同一落点不重演。"
            "摘录缺项不证明从未发生，证据不足保持未知；检索不解除作者规定的失忆或认知边界。"
        )
    history_selection_diagnostics: dict[str, Any] = {}
    # Ordinary turns default to complete current-scene history; six-block packing trims earliest whole turns only when budgets require it.
    # Formal transitions keep existing turn windows, limiting changes to the higher-risk protocol.
    recent_context = _actor._history(
        session,
        max_tokens=actor_budget["history_max_tokens"],
        max_turns=(
            actor_budget["history_max_turns"]
            if route_changed
            else None
        ),
        # Temporarily inherit visible committed prior-scene aftermath only before the new scene's first ordinary turn.
        include_previous_scene_tail=(not route_changed and session.node_turn_count == 0),
        diagnostics=history_selection_diagnostics,
    )
    if route_changed:
        source_transition_dialogue_policy = transition_source_dialogue_policy(
            str(outcome.ledger_event.get("source_transition_dialogue_policy") or session.dialogue_policy)
        )
        # Construct compact transition working memory directly rather than building then trimming ordinary-turn fields.
        source_beat = _actor._beat_for_actor(cast, source["story_beat"])
        target_beat = _actor._beat_for_actor(
            cast,
            target["story_beat"],
            include_opening_only_boundaries=True,
        )
        # Send identical hard boundaries across both scenes once, using exact strings rather than semantic guesses; preserve all source/target differences fully.
        source_boundaries = list(source_beat.get("boundaries") or [])
        target_boundaries = list(target_beat.get("boundaries") or [])
        shared_boundaries = [
            boundary
            for boundary in source_boundaries
            if boundary in target_boundaries
        ]
        source_boundaries = [
            boundary
            for boundary in source_boundaries
            if boundary not in shared_boundaries
        ]
        target_boundaries = [
            boundary
            for boundary in target_boundaries
            if boundary not in shared_boundaries
        ]
        if fixed_entry_only:
            # Target limits go only to the recommendation filler; the source request must not learn them.
            target_boundaries = []
        # Keep complete phase-labelled limits once in System; a second Human copy
        # crowded the ledger and latest input out of valid formal transitions.
        system_prompt += _actor._hard_boundary_system_instruction([
            *(f"来源幕：{item}" for item in source_boundaries if entry_part != "response"),
            *(f"目标幕：{item}" for item in target_boundaries),
            *shared_boundaries,
        ], phase="transition_compact")
        target_opening = str(target_beat["opening_scene"])
        transition_contract = _actor._transition_contract_for_actor(
            cast,
            outcome.transition_contract,
            target_opening=target_opening,
        )
        data = _transition_prompt_data(
            story_context=story_context,
            player_address=player_address,
            current_chapter_title=_actor._chapter_title_for_actor(cast, source),
            source_story_direction=str(source_beat.get("scene_direction") or ""),
            target_chapter_title="" if fixed_entry_only else _actor._chapter_title_for_actor(cast, target),
            runtime_target_opening="" if fixed_entry_only else target_opening,
            transition_contract=transition_contract,
            recent_context=recent_context,
            acting_context=_actor._acting_context(
                engine,
                cast,
                source,
                outcome.session.metrics,
                character_profile,
                relationship_metrics=session.metrics,
                target=None if fixed_entry_only else target,
                dialogue_policy=source_transition_dialogue_policy,
                target_dialogue_policy=outcome.session.dialogue_policy,
            ),
            player_input=current_player_input,
        )
        if evidence:
            data["history_evidence"] = evidence
        final_transition = data.pop("transition")
        if any(isinstance(item, Mapping) for item in final_transition["must_deliver"]):
            system_prompt += BRIDGE_DELIVERY_REFERENCE_RULE
        if fixed_entry_only:
            # Program-delivered entry: the source request must not carry target state,
            # target opening or target boundaries. The author bridge contract remains intact.
            final_transition.pop("target_scene", None)
            if data["acting_context"].get("capability_state"):
                system_prompt += "\n" + _actor._CAPABILITY_LABEL_RULE
        if program_entry_pieces:
            final_transition["program_entry_delivery"] = {
                "status": "scheduled_this_draft",
                "after": "target_entry_trigger" if entry_trigger_required else "target_scene_narration",
                "before": "target_performance",
                "fixed_narrations": program_entry_pieces,
            }
        final_transition["transition_intent"] = str(outcome.ledger_event.get("transition_intent") or "unclear")
        if final_transition["transition_intent"] == "accept":
            invitation = pending_transition_record(
                session, ledger_events=recent_ledger_events, include_withdrawn=True,
            )
            silent_choice = recorded_silent_choice(invitation, recent_ledger_events)
            if silent_choice is not None:
                final_transition["pending_invitation"] = {
                    "kind": "program_silent", "revision": invitation.get("revision"),
                    **({"accept_input_ref": "player_input"} if silent_choice and silent_choice == current_player_input
                       else {"accept_input": silent_choice}),
                }
                system_prompt += ("pending_invitation.kind=program_silent 时只按程序展示的按钮与本次授权承接；"
                                  "accept_input_ref 指向实际原话，空值不补造原安排。按钮不是角色台词或先前已实施的行动。")
            else:
                offer_text = recorded_transition_offer(invitation) if invitation is not None else ""
                final_transition["pending_invitation"] = (
                    {"revision": invitation.get("revision"),
                     **({"offer_text": offer_text} if offer_text else {"content": performance_content_blocks(invitation)})}
                    if invitation is not None else None
                )
        if outcome.session.status == "ended":
            # Ordinary targets deliver opening only, saving full direction for later turns; endings lack further input and retain closing material.
            if "target_scene" in final_transition:
                final_transition["target_scene"]["story_direction"] = str(
                    target_beat.get("scene_direction") or ""
                )
            # Terminal commits close input immediately, so generate no unsendable buttons or pending conversational questions.
            system_prompt += ("本轮进入终局，交付后不再接收输入；只承接已冻结前段和原文完成目标收束，"
                              "不留下等待玩家回应的新任务。" if entry_part == "response" else (
                "本轮进入终局，交付后不再接收输入。正文自然收住，不留下等待玩家回答的新问题。"
                # Ending state must not hide source dialogue that still treats this turn's authorized action as pending.
                "只有尚未交付的最后互动、本轮新增的在场 NPC 问答或必要直接结果才在来源段交付；"
                + ("已在历史中完成的互动不再重演，来源回应可以为空；目标段只播放程序原文，不再补写目标回应。"
                   if fixed_entry_only else
                   "已在历史中完成的互动不再重演，来源回应可以为空，由目标段一次承接已成立结果。")
                + "不能退回递工具、催促实施或以完成为条件等待玩家。"
                # Ending delivery follows the authored closing material, without requiring another appraisal of completed source work.
                + ("按本次来源与桥段合同收住，不另发邀请。" if fixed_entry_only else
                   "按目标开场和结局方向完成收束，不发出新的邀请。")
            ))
        if outcome.ledger_event.get("transition_intent") == "initiate":
            # Proactive player requests need no invented prior invitation; authorization covers only this movement/stage start.
            final_transition["player_initiated"] = True
            system_prompt += ("" if entry_part == "response" else (
                "本次转场由玩家主动发起，直接回应其已公开去向的请求并承接作者桥段；"
                "不声称玩家接受了未提出的邀请，不再次征求这次转场的确认，不替玩家完成目标幕仍待决定的后续操作。"
            ))
        if outcome.session.status == "ended" and outcome.ledger_event.get("natural_ending_ready") is True and outcome.ledger_event.get("transition_intent") not in {"accept", "initiate"}:
            # Distinguish ordinary accepted transitions so Actor cannot portray natural runtime endings as player acceptance of a proposal.
            final_transition["natural_ending"] = True
            # Same-turn endings still deliver authorized final interaction/reactions before closing, never skipping from initiation straight to ending.
            system_prompt += ("" if entry_part == "response" else (
                "本轮程序已授权自然结局：最后互动尚未交付时，先在来源回应完成玩家已授权的最后互动、"
                "角色配合与必要反应，再承接作者桥段和结局余韵；已经完成的动作不重演。"
                "必须交付已知条件支持的直接结果，不得跳过最后互动直接宣告结束；"
                "不声称玩家接受了未提出的邀请，不补写玩家新行动、承诺，不再发出结束确认或后续任务。"
            ))
        if pending_ending_facts and entry_part != "response":
            final_transition["source_fact_targets"] = [
                {**row, "description": cast.text(definition["description"]),
                 **({"evidence_anchor": definition["evidence_anchor"]} if "evidence_anchor" in definition else {})}
                for row in pending_ending_facts
                for definition in (engine.fact_contract[row["key"]],)
            ]
            system_prompt += (
                "\ntransition.source_fact_targets 是本幕尚未登记的结果，不证明尚未发生。先核对实际历史，"
                "已经发生的操作不重演；只差可观察的最后状态且已有授权和条件时，在来源段交付该状态。"
                "仅在最终来源段已实际交付完整结果时，"
                "逐项填写 key、value、evidence_quote。键和值按合同原样填写；引文逐字取自来源段的旁白或角色演出，"
                "不用玩家输入、桥段或结局余韵。evidence_anchor 存在时须覆盖每组所需短语。没有结果填[]，不重演或补造。"
            )
        # Carry prior public results into transitions too; this turn's unreviewed candidates are not committed history.
        committed_completion = None
        if entry_part != "response" and not any(_actor._acting_contract_restricts_knowledge(data["acting_context"].get(key) or {})
                   for key in ("acting_contract", "target_acting_contract")):
            committed_completion = _actor._completion_fact_prompt_context(
                engine, source, replace(outcome, session=session), cast=cast,
                approved_facts=approved_completion_facts,
            )
        if committed_completion is not None:
            completed_facts = [
                row for row in committed_completion["all"]
                if row["visibility"] == "public" and row["satisfied"]
                and (row["committed"] or row.get("approved_this_turn") or row.get("validated_this_turn"))
            ]
            if completed_facts:
                # Missing occurrence bindings do not undo registered completion.
                # Expose only values, never a guessed round of supporting prose.
                final_transition["source_committed_completion"] = {
                    "facts": completed_facts,
                }
                validated_facts_present = any(row.get("validated_this_turn") for row in completed_facts)
                system_prompt += (
                    ("\ntransition.source_committed_completion 含已入账、预审通过或待本轮提交的公开完成值；"
                     if validated_facts_present else
                     "\ntransition.source_committed_completion 只含本轮前已入账或本轮独立预审通过的公开完成值；")
                    +
                    "approved_this_turn表示已审结果尚待整轮提交，按evidence所引输入或历史承接，不重演补账；"
                    "registration_revision仅表示入账回合，不证明事件发生回合、主体或过程。具体过程按实际历史核对，"
                    "原文缺失时保持未知；完成值不是待播放台词，也不证明物件当前位置或持有人；按全部历史承接最新状态，"
                    "不退回准备、催促或再次执行已完成项。"
                    "未列出的事项不等于未发生，仍须核对实际历史；入账值不授权改写历史。"
                )
                if validated_facts_present:
                    system_prompt += (
                        "validated_this_turn 是已校验来源、待本轮一并提交的结果，承接而不重演；"
                        "evidence.quote_ref 指向本轮 player_input 原话。"
                    )
        if transition_source is not None and entry_part != "response":
            final_transition["reviewed_source"] = {
                field: transition_source[field] for field in ("scene_narration", "performance", "fixed_narrations")
                if field in transition_source
            }
            # The source is already bound; do not issue its old author plan
            # again as work for the bridge/target-only request.
            final_transition.pop("source_scene", None)
            data["acting_context"].pop("source_author_entry_state", None)
            data["acting_context"].pop("source_author_entry_situation", None)
        if entry_prefix is not None:
            final_transition["entry_prefix"] = deepcopy(dict(entry_prefix))
        if entry_part == "response":
            # The prefix owns the source/bridge delivery. B receives only the target's
            # effective contract and author duties, plus the original authorization.
            target_context = _actor._acting_context(
                engine, cast, target, outcome.session.metrics, character_profile,
                relationship_metrics=session.metrics, dialogue_policy=outcome.session.dialogue_policy,
            )
            target_context.pop("current_scene_state", None)
            target_state = target_context.pop("character_state", None)
            target_scene = final_transition["target_scene"]
            # A already delivered the entry. Resending its author template to B
            # encourages replaying its trigger after the immutable original.
            target_scene.pop("opening_situation", None)
            target_scene["performed_entry_ref"] = "entry_prefix.blocks"
            if target_state:
                target_scene["author_entry_plan"] = target_state
            data["acting_context"] = target_context
            final_transition = {key: value for key, value in final_transition.items() if key in {
                "authorized", "target_scene", "entry_prefix", "pending_invitation", "transition_intent",
                "player_initiated", "natural_ending",
            }}
        data["transition"] = final_transition
        final_transition["generation_scope"] = _actor._generation_source_scope(
            data, player_name=cast.player_name, catgirl_name=catgirl_name)
        phase_boundary_text = system_prompt
        if "======以下为本轮作者硬边界======" in system_prompt:
            phase_boundary_text += "\n- ".join(prompt_data_block_payload(
                system_prompt, "本轮作者硬边界")["boundaries"])
        # Phase-labelled System boundaries are authoritative; omit only exact Human copies.
        for contract in (data["acting_context"].get("acting_contract", {}),
                         data["acting_context"].get("target_acting_contract", {})):
            if "forbidden_behaviors" in contract:
                contract["forbidden_behaviors"] = [text for text in contract["forbidden_behaviors"]
                                                  if text not in phase_boundary_text]
                if not contract["forbidden_behaviors"]:
                    contract.pop("forbidden_behaviors")
        for state in (data["acting_context"].get("source_author_entry_state", {}),
                      (final_transition.get("target_scene") or {}).get("author_entry_plan", {})):
            if "scene_boundaries" in state:
                state["scene_boundaries"] = [text for text in state["scene_boundaries"] if text not in phase_boundary_text]
                if not state["scene_boundaries"]:
                    state.pop("scene_boundaries")
        system_prompt += player_action_note
        if retry_hint:
            # Formal repairs, like ordinary ones, follow the complete contracts.
            system_prompt += "\n本轮是输出重试：\n" + prompt_data_block("本轮重试反馈", {"retry_hint": retry_hint})
        data["character_name"] = catgirl_name
        packing_diagnostics: dict[str, Any] = {}
        data = _actor._fit_turn_prompt_data(
            system_prompt=system_prompt,
            human_prefix=human_prefix,
            data=data,
            max_tokens=actor_budget["input_max_tokens"],
            diagnostics=packing_diagnostics,
            render_committed_history=True,
            evidence_expander=expand_evidence,
        )
        if evidence and not data.get("history_evidence"):
            system_prompt = system_prompt.replace(HISTORY_EVIDENCE_RULE, "", 1)
        repair_draft = draft_repair_context.get("draft") if draft_repair_context is not None else None
        if retry_hint and isinstance(repair_draft, Mapping) and {
            "source_performance", "bridge_scene_narration", "target_scene_narration", "target_performance",
        }.issubset(repair_draft):
            human_prefix, data = _append_draft_repair(
                system_prompt=system_prompt, human_prefix=human_prefix, data=data,
                material=draft_repair_context, max_tokens=actor_budget["input_max_tokens"],
                diagnostics=packing_diagnostics,
            )
        packing_diagnostics["history_available_revisions"] = (
            history_selection_diagnostics["history_available_revisions"]
        )
        packing_diagnostics["history_dropped_revisions"] = list(dict.fromkeys((
            *history_selection_diagnostics["history_preselection_dropped_revisions"],
            *packing_diagnostics["history_dropped_revisions"],
        )))
        _actor._log_prompt_diagnostics(session, packing_diagnostics)
        return [
            theater_system_message(system_prompt),
            HumanMessage(content=human_prefix + render_prompt_context(data)),
        ]

    # Deferral boundaries reuse this scene visit's invitation records, without separate chat/cooldown storage.
    withdrawn_offer = (
        not session.transition_offered
        and pending_transition_record(
            session, ledger_events=recent_ledger_events, include_withdrawn=True,
        ) is not None
    )
    role_context = _actor._acting_context(
        engine,
        cast,
        source,
        outcome.session.metrics,
        character_profile,
        relationship_metrics=session.metrics,
        target=None,
        dialogue_policy=outcome.session.dialogue_policy,
    )
    assert next_scene_preview is not None
    ending_preview = not reinvitation and next_scene_preview.get("target_is_ending") is True
    program_silent = next_scene_preview.get("program_silent") is True
    actor_can_invite = _actor._actor_can_offer_transition(next_scene_preview, outcome.session.dialogue_policy)
    departure_pending = next_scene_preview.get("status") == "departure_pending"
    soft_pacing = _actor._soft_pacing(
        source,
        session.node_turn_count + 1,
        transition_intent=str(outcome.ledger_event.get("transition_intent") or "unclear"),
        actor_can_invite=actor_can_invite,
    )
    # Current scenes include entered opening circumstances and full author direction. Direction is neither history nor a checklist,
    # but retaining only opening visuals loses genuine causal development after long chats/digressions.
    projected_source_beat = cast.value(source["story_beat"])
    current_scene_opening = cast.text(
        scene_narrative_summary(projected_source_beat)
    ).strip()
    current_scene_direction = cast.text(
        str(
            projected_source_beat.get("narrative_summary")
            or projected_source_beat.get("summary")
            or scene_narrative_focus(projected_source_beat)
            or ""
        )
    ).strip()
    # The author opening describes entry, not the current position after play.
    # Preserve its wording while the committed recent history governs changes.
    current_scene_summary = (
        "本轮程序仍在当前幕，未授权进入后续阶段；玩家请求或历史越界均不替代程序的阶段授权。"
        "本幕相容的动作与直接结果照常回应，后续阶段只可商量，不能提前执行。\n"
        "本幕首次入场时的开场设定（后续位置与状态以已提交近史为准）："
        f"{current_scene_opening}"
    )
    author_background = str(story_context.get("initial_background") or "").strip()
    author_entry = _actor._author_entry_prompt_text(role_context)
    current_scene_summary = "\n".join(part for part in (
        "剧本初始前情：" + author_background if author_background else "",
        author_entry, current_scene_summary,
    ) if part)
    # 重邀或禁止离场时，以已播历史和结构化事实为准，避免把完整剧情方向里的幕尾状态演成当前进展。
    if (not (reinvitation or departure_attempt_observed) and current_scene_direction
            and current_scene_direction != current_scene_opening):
        current_scene_summary += (
            "\n"
            "本幕完整剧情方向（自然演绎，不是任务清单，也不是已发生事实）："
            f"{current_scene_direction}"
        )
    completion_fact_context = _actor._completion_fact_prompt_context(
        engine,
        source,
        # 与正式来源段一样，只将本轮前已提交的值标为 committed；当前候选不证明已演出。
        # 玩家本轮已实施的动作仍由完整 player_input 承接，不把未入账等同于尚未行动。
        replace(outcome, session=session),
        cast=cast,
        approved_facts=approved_completion_facts,
    )
    # 路线事实是不同出口的备选条件，不改变 completion.status，也不成为新的全部必做清单。
    completion_evidence_keys = frozenset(
        row["key"] for row in (completion_fact_context or {}).get("all", ())
        if row.get("validated_this_turn") and row.get("evidence")
    )
    completion_anchor_keys = frozenset(
        row["key"] for row in (completion_fact_context or {}).get("all", ()) if "evidence_anchor" in row
    )
    route_fact_context = ([] if reinvitation else _actor._route_fact_prompt_context(
        engine, str(source["id"]), session, cast=cast, approved_facts=approved_completion_facts,
        completion_evidence_keys=completion_evidence_keys, completion_anchor_keys=completion_anchor_keys,
    ))
    validated_facts_present = any(fact.get("validated_only") for fact in approved_completion_facts)
    if validated_facts_present and not reinvitation:
        system_prompt += (
            "\nvalidated_this_turn 与 validated_value 是本轮已校验来源、待一并提交的结果；"
            "按实际引文承接，不当作已入账历史，不重演或再次登记。evidence.quote_ref 取所指原文；"
            "同 key 已列在幕完成条件中的证据可同时用于路线条件。"
        )
    staged_history_quotes = tuple(dict.fromkeys(
        cast.text(item["quote"]) for claim in approved_completion_facts if claim.get("validated_only")
        for item in claim.get("evidence", ()) if item.get("source") == "actor_performance" and item.get("quote")
    )) if not reinvitation else ()
    staged_player_history_quotes = tuple(dict.fromkeys(
        item["quote"] for claim in approved_completion_facts if claim.get("validated_only")
        for item in claim.get("evidence", ()) if item.get("source") == "committed_player_input" and item.get("quote")
    )) if not reinvitation else ()
    if route_fact_context:
        current_scene_summary += (
            "\n当前幕路线事实条件（按route_id分组，仅列本幕公开事实子集；condition_mode保留作者all/any，"
            "同key的类型、来源和说明各只定义一次，逐路线目标值与状态分别保留；"
            "不代表必须满足所有出口，也不证明整条路线已获准。其他条件和最终出口由程序核对；"
            "目标值不是已发生事实，未登记不证明未发生，先核对实际历史；不为选中出口补造结果）："
            + json.dumps(route_fact_context, ensure_ascii=False, separators=(",", ":"))
        )
        # 仅在本次确实提供路线事实时扩展原输出合同，普通无路线事实的 wire 保持不变。
        system_prompt = system_prompt.replace(
            "如果输入提供结构化幕完成事实，", "如果输入提供结构化幕完成事实或当前幕路线事实，", 1,
        ).replace("输入未提供结构化幕完成事实时，", "输入未提供上述结构化事实时，", 1)
        if combined_evaluation and any(
            not row["committed"] and isinstance(row["value"], str)
            and engine.fact_contract[row["key"]].get("evidence_source") != "performance"
            for group in route_fact_context for row in group["facts"]
        ):
            system_prompt += (
                "\n仅在 turn_evaluation.fact_candidates 补记未入账的本幕路线选择。"
                "只可逐字引用 story_so_far 中本次到访时作出且未撤回或改变的完整玩家原话；"
                "角色先前给出的选项不是玩家选择，旧话也不授权本轮出发。"
            )
    if completion_fact_context is not None:
        if completion_fact_context.get("fixed_narrations", {}).get("unavailable"):
            system_prompt += (
                "\n本幕有完成条件依赖当前无法播放的固定旁白。它尚未满足，"
                "不得代写旁白、假称已展示，或反复要求玩家重新触发；只回应眼前能交付的内容。"
            )
        # Completion contracts are author control data, never history; Actor proposes only results it actually performed this round.
        current_scene_summary += (
            ("\n已提交幕完成值（只读）" if reinvitation else
             "\n结构化幕完成事实" if completion_fact_context["all"] else "\n程序展示完成条件")
            + "（description仅描述未完成目标，committed=true表示值已入账；"
            "approved_this_turn=true表示输入或历史结果已独立预审、本轮尚待原子提交，不再要求重新执行；"
            "registration_revision仅表示入账回合，不证明事件发生回合、主体或过程，具体细节按实际历史核对；"
            "原文缺失时不从作者计划补造；入账值不授权改写历史）："
            + json.dumps(completion_fact_context, ensure_ascii=False, separators=(",", ":"))
        )
        if "fixed_narrations" in completion_fact_context:
            current_scene_summary += (
                "。fixed_narrations.required/displayed为程序要求/已展示的原文片段数，"
                "只由真实展示记录决定，不由正文自称完成或fact_candidates更新。"
            )
    if ((completion_fact_context is not None and completion_fact_context["all"]) or route_fact_context) and not reinvitation:
        system_prompt += (
            ("\n结构化事实候选合同（仅在输入提供幕完成事实或当前幕路线事实时适用）：" if route_fact_context else
             "\n结构化事实候选合同（仅在输入提供幕完成事实时适用）：")
            + ("候选必须有实际证据证明该条描述的全部条件已成立。" if combined_evaluation else
               "逐项核对尚未登记的完成事实。实际证据表明该条描述的全部完成条件已成立，且本轮 performance 或 scene_update 交付了该结果时，必须逐项写入顶层 fact_candidates。")
            + "完成一项就登记一项，不等整幕完成。准备、开始或部分完成不能证明整项完成。"
            + ("双方选定仍须有各方实际同意。" if combined_evaluation else
               "角色提议只证明提出；玩家同意或双方选定须核对玩家已表达的选择或同意，不以角色单方面提议为证。")
            + ("不得为了满足条件而补造正文或提前写入计划；已登记同值不重复提交，"
               "改变分支选择必须有本轮实际授权或结果支持，不能用旧史倒改当前选择。" if route_fact_context else
               "不得为了满足完成条件而补造正文、提前写入计划或重复提交 committed=true 的事实。")
            + ("key 和 value 必须匹配输入合同。" if combined_evaluation else
               "每项必须且只能包含 key、value、evidence_quote，准确形状为"
               "{\"key\":\"合同中的键\",\"value\":合同目标值,\"evidence_quote\":\"本轮最终正文中的逐字引文\"}。"
               "key 和 value 必须匹配输入合同；evidence_quote 必须逐字出现在本轮最终可见正文中。")
            + ("有 evidence_anchor 时，同一实际结果引文须包含完整短语。若为分组，须按顺序每组选中至少一条原文。"
               if completion_anchor_keys or any("evidence_anchor" in row for group in route_fact_context
                                                for row in group["facts"]) else "")
            + ("" if combined_evaluation else "即使本轮没有新确认事实，也必须返回 fact_candidates:[]，不得省略字段。")
            + ("完成合同与各路线条件分别核对，不把多个出口当成全部必做，也不替玩家选择分支；"
               "候选key/value只取相应合同原值，保留类型和拼写。"
               "NPC可在自身权限和已具备前因内回应当前问题，不能由玩家意向代替NPC许可或结果。"
               "合法候选不等于已登记或获准换幕。"
               if route_fact_context else
               "候选本身也不授权换幕。")
            + (("只按next_scene中程序实际给出的出口提出邀请。" if route_fact_context else
                "候选可补足本轮提出邀请的完成前提；仍缺事实时不得提前提议。")
               if actor_can_invite and not retry_hint else "")
        )
    hard_boundaries = _actor._suggestion_hard_boundaries(cast, source["story_beat"])
    # Put precise boundaries in System for adherence; Human six-block context carries character/plot/history/current input only, avoiding duplicate tokens.
    system_prompt += _actor._hard_boundary_system_instruction(hard_boundaries, source_scene_locked=departure_pending)
    if input_source == "suggestion":
        # Recommendation clicks follow the previous public route but still validate action authorization against actual player wording.
        system_prompt += (
            "\n推荐承接合同（本轮必须遵守）：玩家点击了你上一轮公开给出的推荐。"
            "与自由输入适用同一行动授权：承接已经明确表达的动作与对白，不能补出玩家未表达的后续操作。"
            "不要重新询问已做出的选择；若旧推荐有误，自然澄清可行做法，不得为了兑现推荐而越界。"
            + ("若这项选择本身会结束当前互动、进入下一时段或下一场景，且当前尚无待确认提议，"
               "在 transition_offer 说清下一步并等玩家确认。"
               if actor_can_invite else
               "交付本幕已获授权的行动及其直接结果，换幕仍由程序处理。")
        )
    if not reinvitation and not actor_can_invite:
        system_prompt += (
            "\n本轮 transition_offer 必须为空字符串。"
            + ("此出口由程序在满足完成条件后提供静默选择；不要自行写邀请或接受按钮。"
               if program_silent else
               "" if ending_preview else
               "本轮只回应与交付本幕结果。"
               if next_scene_preview.get("status") != "after_acceptance_only" else
               "只用允许的动作和场景变化回应，不补口头邀请。")
        )
    pacing_header = (
        f"当前是第 {int(soft_pacing['current_turn'])} 回合，本幕推荐 "
        f"{int(soft_pacing['recommended_turns'])} 回合。"
    )
    pacing_text = pacing_header
    # Centralize fixed facts/ownership in System; project only this turn's input mode, pacing, and proposal state here.
    if (source_delivery_task or {}).get("kind") == "shared_agreement" and not departure_pending:
        pacing_text += "回合数只供参考；本轮自然回应当前提议的态度和条件，不催促执行后续行动。"
    elif departure_pending:
        pacing_text += "本轮按舞台范围回应；推荐轮数只供参考。"
    elif ending_preview and soft_pacing["phase"] != "after_reject":
        pacing_text += "结局尚未获准，推荐回合只供节奏参考。"
    else:
        pacing_text += str(soft_pacing["instruction"])
    if (not ending_preview and not departure_pending
            and (source_delivery_task or {}).get("kind") != "shared_agreement"):
        pacing_text += "按本幕边界交付已获授权的结果；待确认的跨幕行动只商定做法。"
    if withdrawn_offer:
        pacing_text += (
            "不自动恢复历史撤回的提议，也不把历史撤回当作本轮仍在拒绝。"
            "玩家重新询问下一步或当前情境已改变时，按当轮意图商量相应安排；"
            "不要重复催促旧安排，新的跨阶段安排仍须公开并等待接受。"
        )
    natural_closure_ready = (
        not reinvitation
        and not retry_hint
        and outcome.ledger_event.get("scene_complete") is True
        and (
            completion_fact_context is None
            or completion_fact_context.get("status") == "satisfied"
        )
        and not session.transition_offered
        and outcome.ledger_event.get("transition_intent") != "reject"
        and not withdrawn_offer
        and next_scene_preview.get("status") == "after_acceptance_only"
        and not next_scene_preview.get("target_is_ending")
    )
    completion_closure_ready = (
        not reinvitation
        and not retry_hint
        and isinstance(completion_fact_context, Mapping)
        and completion_fact_context.get("status") == "satisfied"
        and not route_changed
        and not session.transition_offered
        and outcome.ledger_event.get("transition_intent") != "reject"
        and not withdrawn_offer
        and next_scene_preview.get("status") == "after_acceptance_only"
        and not next_scene_preview.get("target_is_ending")
    )
    closure_offer = (
        str(next_scene_preview.get("authored_offer") or "")
        if actor_can_invite and (completion_closure_ready or natural_closure_ready) else ""
    )
    entry_offer_published = False
    legacy_entry_offer_check = False
    if closure_offer:
        records, entered = current_scene_records(session)
        if entered or (session.current_node_id == engine.story["start_node_id"] and len(records) == session.revision):
            fixed_entry_texts = current_entry_fixed_narrations(session)
            entry_offer_published = any(closure_offer in text for text in fixed_entry_texts)
            # Old packages can use paraphrased fixed originals. Preserve their
            # model comparison only when all exits share one authored offer.
            legacy_entry_offer_check = bool(fixed_entry_texts and not entry_offer_published) and all(
                cast.text(str(gate["transition_contract"].get("fallback_offer") or "")).strip() == closure_offer
                for gate in source["route_gates"]
            )
    if (completion_closure_ready or natural_closure_ready) and not actor_can_invite:
        system_prompt += (
            "\n本幕已有收束结果，按当前发声权限回应玩家，不重做已经交付的结果，不追加任务或等待。"
        )
        pacing_text = pacing_header + "本轮收束已有互动。"
    elif entry_offer_published or legacy_entry_offer_check:
        system_prompt += (
            ("\n本轮确定性完成收束合同：当前幕完成条件已满足。" if completion_closure_ready
             else "\n本轮自然收束合同：本幕核心变化已成立。")
            + ("本次入幕原文已实际公开当前出口的邀约。只承接玩家的追问、暂缓或回应，"
               "transition_offer 留空，不换词重发同一邀请。"
               if entry_offer_published else
               "本幕入场原文已展示。先对照 story_so_far 中的原文，再回应玩家。"
               "原文已公开同一安排时只承接其追问、暂缓或回应，transition_offer 留空，不换词重发同一邀请。"
               "仅列出可选方向不算发出邀约。确实尚未公开且玩家未暂缓时，按 next_scene 提出邀请并等玩家决定。")
        )
        pacing_text = pacing_header + "从入场原文已经交付的结果继续，不重演、不追加任务。"
    elif completion_closure_ready:
        # Completion state comes from Runtime-adjudicated facts, never Actor guesses from prose/scene_complete.
        # Require public future invitations only; actual transition still needs explicit next-turn player acceptance and Runtime routing.
        # Rewrites retain completed facts but must not also receive a conflicting demand to propose another invitation.
        system_prompt += (
            "\n本轮确定性完成收束合同：当前幕 completion_contract 已在生成演出前全部满足。"
            + ("不要重复演出、重新检查这些已有结果；" if validated_facts_present
               else "不要重复演出、重新检查或质疑这些已提交结果；")
            + "先回应玩家当前输入。玩家明确暂缓或还有必须先答的独立问题时留在本幕；其他情况依据 next_scene "
            "在 transition_offer 公开一个具体的未来跨阶段行动并等待玩家决定。"
            "只提出邀请，不得写成玩家已接受、双方已出发或下一阶段已经发生。"
        )
        pacing_text = pacing_header + "本轮按确定性完成收束合同回应，不再补当前幕任务。"
    elif natural_closure_ready:
        # Natural closure is not a Runtime transition condition; Actor merely makes mature causal progress into public proposals players can answer.
        # Explicit closure contracts prevent lengthy character backgrounds recreating resolved emotional barriers.
        system_prompt += (
            "\n本轮自然收束合同：核心变化已成立，先回应玩家。玩家明确暂缓或还有必须先答的独立问题时留在本幕；"
            "其他情况在 transition_offer 提出 next_scene 支持的具体跨阶段行动，停在玩家可接受或暂缓的位置。"
            "性格只影响表达，不重新否认已完成的变化；"
            "没有作者支持的未决事实时，不新增等待、复查或必须继续安抚的前提。"
        )
        pacing_text = pacing_header + "本轮按自然收束合同回应，不自动换幕。"
    # Retain explicit author focus only; legacy transition_goal often says acquired/connected,
    # and fallback must not mix unmet exit conditions into current pacing. Full plot remains current_scene.
    narrative_focus = cast.text(str(source["story_beat"].get("narrative_focus") or "")).strip()
    if narrative_focus and not completion_closure_ready and not reinvitation:
        system_prompt += (
            ("\n以下导演重点只供参考，不是历史或新权限。\n" if ending_preview or departure_pending else
             "\n以下导演重点与结构化幕完成事实说明待演结果，不是历史或新权限。先回应玩家，"
             "再连贯交付前因已具备、属于你或环境职责的必要事件及直接结果；"
             "不等玩家猜隐藏信息，不用自造检查或调查链替换本幕内容。"
             "需要玩家选择时停下，尊重明确暂缓。\n")
            + prompt_data_block("本幕导演重点", {"narrative_focus": narrative_focus})
        )
    if (
        not ending_preview and not departure_pending
        and (source_delivery_task or {}).get("kind") != "shared_agreement"
        and not session.transition_offered
        and not completion_closure_ready
        and not natural_closure_ready
        and outcome.ledger_event.get("transition_intent") != "reject"
        and not withdrawn_offer
        and int(soft_pacing["current_turn"]) >= int(soft_pacing["recommended_turns"])
    ):
        pacing_text += (
            "对照本幕方向与已提交历史：核心冲突尚未清楚时先交付关键事实；"
            "已清楚时让连续行动落到结果或自然出口。优先交付一个尚缺的关键结果或直接前因，普通评价随结果收束。"
            + ("推荐从已有结果后的取舍开始，不新增中间条件。"
               if next_scene_preview.get("status") == "after_acceptance_only" else "不新增中间条件。")
        )
    invalidated_invitation = outcome.ledger_event.get("transition_offer_invalidated") is True
    origin = (pending_transition_record(session, ledger_events=recent_ledger_events,
        include_withdrawn=invalidated_invitation) if session.transition_offered or invalidated_invitation else None)
    silent_choice = recorded_silent_choice(origin, recent_ledger_events)
    if session.transition_offered and silent_choice is None and not invalidated_invitation:
        # Existing visible proposals without formal transition still cannot make target locations/results already happened.
        pacing_text += (
            "上一轮已有待确认提议，本回合尚未完成换幕；留在本幕回应，不重复催促。"
        )
        # Pending confirmation means previously public, not mandatory acceptance buttons for invalid invitations merely because latched.
        if next_scene_preview.get("status") == "after_acceptance_only":
            pacing_text += (
                "只有旧提议仍符合实际出口时，第一条推荐才可接受并亲自执行该提议，第二条拒绝、暂缓或留在本幕。"
            )
    if not reinvitation:
        system_prompt += player_action_note
    if departure_pending:
        system_prompt += (
            "\n"
            "【本轮舞台锁定】所有输出均从最近实际展示的本幕时地开始并留在其中。"
            "玩家声称已经离场时，接住原话中仍可成立的幕内动作和感受，以当前现场的新变化回应。"
            "不可演出或承认离场、抵达、下一阶段的环境或结果，即使原话用完成态。"
            "留在本幕是写作范围，不要求角色挽留、阻拦或再次索要确认；不为留幕新增危险、技术前提或强迫玩家行动。"
            "以一个仍在本幕的角色动作或现场变化开场，再交付本幕前因已具备的一项新结果。"
            "角色权限内的展示写出当场呈现的内容，复述规则、再次问同一选择或等候不能替代交付。"
            "展示不证明玩家已经观察、理解或体验完成；保留玩家已有决定与尚待亲自完成的行动。\n"
            "player_input_scope是程序对引用原话的范围说明；statement_source和statement_quote只定位玩家已说完的话，"
            "不证明所称跨阶段结果成立，也不是要你续写的台词。\n"
        )
    if retry_hint:
        # Place correction tasks after full contracts without extra progression pressure; author boundaries/current input remain effective.
        system_prompt += "\n本轮是输出重试：\n" + prompt_data_block("本轮重试反馈", {"retry_hint": retry_hint})
        pacing_text = (
            f"当前是第 {int(soft_pacing['current_turn'])} 回合，本幕推荐 "
            f"{int(soft_pacing['recommended_turns'])} 回合。"
            + ("按最近已播正文交付可演的幕内变化。" if departure_pending
               else "本轮先修正未提交输出，不为节奏补出动作或结果。")
        )
    pending_offer_text = ""
    pending_offer_revision = None
    if wrong_exit_offer_quote and origin is None and actor_can_invite and not reinvitation:
        pacing_text += (
            f"上一轮实际公开但与本幕出口不符的提议原文（只作历史资料）：{wrong_exit_offer_quote}\n"
            "本轮先说明这项安排有误，再按 next_scene 在 transition_offer 给出可行邀请，等玩家重新选择。"
            "玩家同意旧安排的原话不授权出发、抵达或实施后续行动。"
        )
    if silent_choice is not None:
        if invalidated_invitation or outcome.ledger_event.get("transition_intent") == "reject":
            pacing_text += "原程序静默选择已撤下；留在本幕回应，不再推荐接受该安排。"
        else:
            pacing_text += "已展示程序静默选择，按钮不是角色台词或已实施动作。"
            if silent_choice:
                pacing_text += f"按钮原文：{silent_choice}"
            pacing_text += "本轮留在本幕回应，推荐只给本幕可用输入，不自行生成接受按钮。"
    elif origin is not None:
        # Original invitations are public facts and remain when rewrites remove pacing pressure; Ledger distinguishes re-proposals after refusal.
        exact_offer = recorded_transition_offer(origin)
        pending_offer = exact_offer or pending_transition_performance(
            session, ledger_events=recent_ledger_events, include_withdrawn=invalidated_invitation,
        )
        if pending_offer:
            if invalidated_invitation:
                pacing_text += (
                    f"已经撤下的旧邀请原文（历史资料）：{pending_offer}"
                    "先承接已发生的变化和本轮输入。需要下一项决定时，说明 next_scene 支持的当前安排，留给玩家选择。"
                    "不要继续推荐接受旧安排、重演已完成动作或把问题归给玩家。"
                )
            else:
                pending_offer_text = pending_offer
                if exact_offer:
                    pending_offer_revision = origin.get("revision")
                pacing_text += _PENDING_OFFER_PROMPT_LABEL + pending_offer
            # Old proposals may themselves be erroneous performance; never substitute another exit or blame player memory to maintain them.
            pacing_text += (
                "若原提议与 next_scene 的实际去向不相符，承认是自己先前说错并说明当前可行安排，"
                "保留玩家原意与重新选择权；不指责玩家误记，不悄悄执行不同去向，也不继续重复错误邀请。"
                "不为更正补造人物行程或新的阻碍；推荐承接本轮已澄清的安排，不推荐继续执行已指出错误的旧去向。"
            )
    # Keep packing fields stable; render four sections with player input last, reducing history overriding current requests.
    data: dict[str, Any] = {
        "role": _actor._role_prompt_text(
            catgirl_name=catgirl_name,
            acting_context=role_context,
            story_context=story_context,
        ),
        "current_scene": current_scene_summary,
        # Fitter fills complete history before token checks; keep this block's wire position.
        "story_so_far": "",
        "pacing": pacing_text,
        "next_scene": (
            "本轮只用允许的动作和场景变化回应，不生成口头邀请。"
            if next_scene_preview.get("status") == "after_acceptance_only"
            and not actor_can_invite and not program_silent and not next_scene_preview.get("target_is_ending")
            else _actor._next_scene_summary_text(
                next_scene_preview, authored_offer="" if entry_offer_published else closure_offer,
            )
        ),
        **({"player_input_scope": (
            "程序确认仍在最近已演的本幕。只接续玩家原话中与这个时地相容的动作或感受。"
            "跨幕声称不改变地点或完成状态。先演角色能交付的一项尚缺结果或它的直接前因，再说话；"
            "已有选择继续有效，后续抉择留给玩家。"
        )} if departure_pending else {}),
        "player_input": current_player_input,
    }
    if not reinvitation:
        data["current_scene"] += "\n本轮生成职责：" + json.dumps(_actor._generation_source_scope(
            data, player_name=cast.player_name, catgirl_name=catgirl_name), ensure_ascii=False, separators=(",", ":"))
    if (departure_pending and unconfirmed_departure_quote
            and unconfirmed_departure_quote in current_player_input):
        data["player_input_scope"] = {
            "statement_source": "player_input", "statement_quote": unconfirmed_departure_quote,
            "stage_change_authorized": False,
            "scope": "其中跨阶段结果尚未成立；本幕相容的自主动作、感受和提问照常承接。",
        }
    if player_facts:
        data["player_fact_evidence"] = player_facts
    if source_delivery_task:
        data["source_delivery_task"] = dict(source_delivery_task)
    if not reinvitation and (entry_cause := current_entry_cause(session)):
        data["entry_cause"] = entry_cause
    if exit_mismatch_reason and not reinvitation and not departure_pending:
        data["next_scene"] += "\n本轮未授权换幕。出口核对说明（不是历史事实）：" + exit_mismatch_reason
        system_prompt += (
            "\n本轮出口核对只限制跨幕安排，普通场内问答和合法局部动作照常承接。"
            "当前请求的去向、时段或分工与出口不相容时，先回应并澄清可行安排，等玩家选择；"
            "不直接演成双方已按另一安排出发、抵达或完成下一阶段，也不替玩家改主意。"
            "判定说明不覆盖已发生的历史或玩家已经明确实施的动作。只说明与已公开安排的差异，"
            "不转述程序规则，不为解释差异编造剧中规章、危险或手续。"
        )
    if not reinvitation and (current_scene_task or (departure_pending and progress_direction)):
        data["current_scene_task"] = dict(current_scene_task) if current_scene_task else {"direction": progress_direction}
        system_prompt += (
            "\ncurrent_scene_task是程序或独立预审排定的当前幕作者任务。selected_id存在时仅指定本轮这一项，"
            "其余goals只作依赖背景；owner、source_ids和allowed_behaviors说明主体、作者引用与角色权限，"
            "不证明前因或结果已成立，也不要求执行全部目标。按已播历史与玩家意愿交付可行内容；"
            "仍需玩家行动或同意时留给玩家，不把这些调度资料写成剧中对白或旁白。"
        )
    elif progress_direction and not reinvitation:
        data["pacing"] += "\n本轮独立推进建议：" + json.dumps(progress_direction, ensure_ascii=False)
        system_prompt += (
            "\n推进建议仅用于选择本轮合法回应。按已演证据和玩家当前输入接续，"
            "在作者边界和既有授权内交付下一步。建议中的结果仍需实际演出，不能当成已经发生。"
        )
    human_prefix = (
        "末尾player_input是完整玩家原话；source_delivery_task只提示本幕待核验目标，先自然回应当前发言，"
        "其余请求待本幕审核通过后由程序接续。以最新已提交原文为起点，不把任务定义当成已发生结果。\n"
        if source_delivery_task else
        "以下是本轮演出依据。先按最新已提交原文确定当前现场，在程序给定的本幕范围内交付前因已具备的角色行动或环境变化；"
        "玩家原话中的幕内动作与感受照常承接，跨幕声称按意向回应。玩家尚未实施的观察、操作和反馈留待玩家输入。\n"
        if departure_pending else
        "末尾 player_input 是玩家刚结束的发言；从最新已提交原文和本轮独立预审证据确定当前起点，"
        "承接 player_input 的实际原话，再交付尚缺的回应。\n"
    )
    if reinvitation:
        # 重新邀请沿用六块原文、状态和装箱预算，只切换生成任务；不构成玩家发言或新事件。
        data["pacing"] = "本轮只重新邀请，不补当前幕任务、不执行换幕；保留玩家接受或暂缓的选择。"
        human_prefix = (
            "以下四块是本次重新邀请的真实演绎上下文。末尾 player_input 为空；"
            "由角色设定中的你在 performance 提出未来邀请，玩家选择由程序控件处理：\n"
        )
    packing_diagnostics = {}
    data = _actor._fit_simple_turn_prompt_data(
        system_prompt=system_prompt,
        human_prefix=human_prefix,
        data=data,
        history_rows=recent_context,
        max_tokens=actor_budget["input_max_tokens"],
        history_preselected=bool(
            history_selection_diagnostics["history_preselection_dropped_revisions"]
        ),
        evidence_records=evidence,
        fact_index=lambda: _actor._current_scene_fact_index(session, query=player_input),
        fact_index_expander=lambda within: _actor._current_scene_fact_index(
            session, query=player_input, within_prompt=within,
        ),
        pending_offer_text=pending_offer_text,
        pending_offer_revision=pending_offer_revision,
        diagnostics=packing_diagnostics,
        evidence_expander=expand_evidence,
        staged_history_quotes=staged_history_quotes,
        staged_player_history_quotes=staged_player_history_quotes,
        retained_player_inputs=combined_player_inputs if combined_evaluation else None,
    )
    if combined_history is not None:
        # Parser authority is limited to the history retained in this exact request.
        combined_history[:] = [str(data["story_so_far"])]
    if draft_repair_context is not None:
        packing_diagnostics["draft_repair"] = "omitted_phase" if reinvitation else "omitted_not_repair"
        if retry_hint and not reinvitation:
            # 旧稿是可省的编辑附件：原六块先完整装箱，不为它裁掉历史、原话或权限合同。
            human_prefix, data = _append_draft_repair(
                system_prompt=system_prompt, human_prefix=human_prefix, data=data,
                material=draft_repair_context, max_tokens=actor_budget["input_max_tokens"],
                diagnostics=packing_diagnostics,
            )
    packing_diagnostics["history_available_revisions"] = (
        history_selection_diagnostics["history_available_revisions"]
    )
    packing_diagnostics["history_dropped_revisions"] = list(dict.fromkeys((
        *history_selection_diagnostics["history_preselection_dropped_revisions"],
        *packing_diagnostics["history_dropped_revisions"],
    )))
    _actor._log_prompt_diagnostics(session, packing_diagnostics)
    return [
        theater_system_message(system_prompt),
        HumanMessage(content=human_prefix + render_prompt_context(data)),
    ]
