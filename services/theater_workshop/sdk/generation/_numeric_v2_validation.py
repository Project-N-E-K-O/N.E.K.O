"""Numeric v2 workshop outline, node-enhancement, fixed-narration, and branch validators."""

from __future__ import annotations

from typing import TYPE_CHECKING
from collections import Counter
from copy import deepcopy
import json
import re
from typing import Mapping
from ..numeric_v2 import (
    NUMERIC_V2_MAX_FACT_KEYS,
    _GOAL_DELIVERY_OUTPUTS,
    has_dialogue_policy_conflict,
    final_dialogue_policy,
    valid_silent_choice,
    _is_actionable_player_exit,
    typed_completion_fact_count,
)
from ..numeric_v2_branch import (
    NumericV2BranchError,
    entry_prerequisite_conditions,
    validate_branch_fixed_narrations,
    validate_branch_original_budget,
)

if TYPE_CHECKING:
    from typing import Any, Callable

def _validate_goal_runtime_fields(
    goal: Mapping[str, Any],
    path: str,
    *,
    issues: list[dict[str, str]],
) -> str:
    """Validate delivery timing, player-action provenance and speech state needed for long performances."""
    from . import numeric_v2 as _gen

    timing = str(goal.get("timing") or "turn")
    owner = str(goal.get("owner") or "")
    sources = goal.get("sources")
    if timing not in _gen._GOAL_TIMINGS:
        issues.append({"code": "goal_timing_invalid", "path": f"{path}.timing", "message": "目标时机必须是 opening 或 turn。"})
    elif timing == "opening" and owner not in {"catgirl", "environment"}:
        issues.append({"code": "opening_goal_owner_invalid", "path": f"{path}.timing", "message": "opening 只能交付环境或当前角色已经发生的内容；玩家与共同目标必须留到普通回合。"})
    if owner == "player" and isinstance(sources, list) and "player_input" not in sources:
        issues.append({"code": "player_goal_source_required", "path": f"{path}.sources", "message": "玩家目标必须引用 player_input，不能由开场替玩家完成。"})
    dialogue_policy = str(goal.get("dialogue_policy_after") or "unchanged")
    if dialogue_policy not in _gen._DIALOGUE_POLICIES:
        issues.append({"code": "goal_dialogue_policy_invalid", "path": f"{path}.dialogue_policy_after", "message": "发声状态必须是 required、optional、forbidden 或 unchanged。"})
    return timing


def _validate_character_state_stage(
    value: Any,
    path: str,
    *,
    issues: list[dict[str, str]],
    expected_chapter_index: int | None,
    continuity_required: bool,
    cast_names: Mapping[str, str] | None = None,
    ordered_goals: Any = None,
) -> dict[str, Any]:
    """Validate author state arcs using explicit character slots, without inferring injury or memory ownership from prose."""
    from . import numeric_v2 as _gen

    from services.theater.numeric_v2_context import public_entry_text

    if not isinstance(value, Mapping):
        issues.append({"code": "expected_object", "path": path, "message": "角色状态阶段必须是对象。"})
        return {}
    stage = dict(value)
    if "temporal_context" in stage:
        temporal = stage["temporal_context"]
        if (not isinstance(temporal, Mapping) or set(temporal) != {"anchor", "relation_to_previous"}
                or not isinstance(temporal.get("anchor"), str) or not temporal["anchor"].strip()
                or len(temporal["anchor"]) > 80
                or temporal.get("relation_to_previous") not in {
                    "unspecified", "same_day", "next_day", "after_interval"}):
            issues.append({"code": "character_state_temporal_context_invalid", "path": f"{path}.temporal_context",
                           "message": "时序规划须含非空且至多80字的原文anchor及约定的相对时间枚举；未知时省略。"})
    if expected_chapter_index is not None and stage.get("chapter_index") != expected_chapter_index:
        issues.append({"code": "character_state_chapter_index_invalid", "path": f"{path}.chapter_index", "message": "状态线章节序号必须与主线顺序一致。"})
    for field, prefix, code in (
        ("catgirl_state", (cast_names or {}).get("catgirl_name", "女主"), "character_state_catgirl_subject_invalid"),
        ("player_state", (cast_names or {}).get("player_name", "男主"), "character_state_player_subject_invalid"),
        ("environment_state", "环境", "character_state_environment_subject_invalid"),
    ):
        text = str(stage.get(field) or "").strip()
        if not text or not text.startswith(prefix):
            issues.append({"code": code, "path": f"{path}.{field}", "message": f"{field} 必须以‘{prefix}’开头并只描述该槽位的入幕状态。"})
        elif public_entry_text(text) != text:
            issues.append({
                "code": "public_opening_unresolved_alternative", "path": f"{path}.{field}",
                "message": "入幕状态只写各合法入路均成立的事实，移除括号中的备选状态。",
            })
    for field, required, maximum in (
        ("continuity_from_previous", continuity_required, 4),
        # N.E.K.O permits empty boundaries; without concrete restrictions, never demand invented prohibitions.
        ("scene_boundaries", False, 4),
    ):
        rows = stage.get(field)
        if not isinstance(rows, list) or (required and not rows):
            issues.append({"code": "character_state_items_required", "path": f"{path}.{field}", "message": "状态线连续性和边界必须使用约定的非空短句数组。"})
            continue
        if len(rows) > maximum or any(not isinstance(item, str) or not item.strip() for item in rows):
            issues.append({"code": "character_state_items_invalid", "path": f"{path}.{field}", "message": f"该字段最多允许 {maximum} 条非空短句。"})
        if field == "scene_boundaries":
            # Match the native v2.2 compiler instead of deferring invalid boundaries until export.
            for index, item in enumerate(rows):
                if isinstance(item, str) and item.strip() and not item.strip().startswith(("不得", "禁止", "不能")):
                    issues.append({"code": "character_state_boundary_polarity_invalid",
                        "path": f"{path}.{field}[{index}]",
                        "message": "状态边界必须以“不得”“禁止”或“不能”开头；正向状态应写入对应角色状态。"})
    contract = stage.get("acting_contract")
    if not isinstance(contract, Mapping):
        issues.append({"code": "character_state_acting_contract_required", "path": f"{path}.acting_contract", "message": "每个状态阶段必须明确角色演绎合同。"})
        return stage
    if has_dialogue_policy_conflict(contract.get("dialogue_policy"), ordered_goals):
        issues.append({
            "code": "node_dialogue_policy_conflict", "path": f"{path}.acting_contract.dialogue_policy",
            "message": "同幕发声阶段不同须使用 optional 并写明阶段边界；硬切换须放在节点边界，不能依靠目标状态效果。",
        })
    for field, allowed in (
        ("cognition_state", _gen._ACTING_COGNITION_STATES),
        ("memory_state", _gen._ACTING_MEMORY_STATES),
        ("self_reference_mode", _gen._ACTING_SELF_REFERENCE_MODES),
        ("persona_scope", _gen._ACTING_PERSONA_SCOPES),
        ("dialogue_policy", _gen._ACTING_DIALOGUE_POLICIES),
    ):
        if contract.get(field) not in allowed:
            issues.append({"code": "character_state_acting_value_invalid", "path": f"{path}.acting_contract.{field}", "message": "演绎状态必须使用 N.E.K.O 已支持的枚举值。"})
    for field, maximum in (
        ("assertable_self_facts", 8),
        ("allowed_behaviors", 4),
        ("forbidden_behaviors", 4),
    ):
        rows = contract.get(field)
        if not isinstance(rows, list) or len(rows) > maximum or any(
            not isinstance(item, str) or not item.strip() for item in rows
        ):
            issues.append({"code": "character_state_acting_items_invalid", "path": f"{path}.acting_contract.{field}", "message": f"该演绎字段必须是最多 {maximum} 条非空短句的数组。"})
    if contract.get("cognition_state") == "fresh_boot" and (
        contract.get("memory_state") != "empty"
        or contract.get("self_reference_mode") != "system_neutral"
        or contract.get("persona_scope") != "style_only"
        or not contract.get("assertable_self_facts")
    ):
        issues.append({"code": "character_state_fresh_boot_inconsistent", "path": f"{path}.acting_contract", "message": "首次启动必须同时使用空记忆、系统中性自称、仅人格风格和至少一条可确认自身事实。"})
    return stage
def _chapter_ordered_goals(chapter: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read explicit model-produced v2.2 goals without guessing actors or evidence locations from free text."""

    rows = chapter.get("ordered_goals")
    if not isinstance(rows, list):
        return []
    return [deepcopy(dict(row)) for row in rows if isinstance(row, Mapping)]


def _path_tokens(path: str) -> list[str | int]:
    from . import numeric_v2 as _gen
    return [
        int(index) if index else field
        for field, index in _gen._PATH_TOKEN_RE.findall(str(path or ""))
    ]


def _value_at_path(value: Any, path: str) -> Any:
    from . import numeric_v2 as _gen
    current = value
    try:
        for token in _gen._path_tokens(path):
            current = current[token]
    except (KeyError, IndexError, TypeError):
        return None
    return deepcopy(current)


def _set_value_at_path(value: dict[str, Any], path: str, replacement: Any) -> bool:
    from . import numeric_v2 as _gen
    tokens = _gen._path_tokens(path)
    if not tokens:
        return False
    current: Any = value
    try:
        for token in tokens[:-1]:
            current = current[token]
        current[tokens[-1]] = deepcopy(replacement)
    except (KeyError, IndexError, TypeError):
        return False
    return True


def _continuation_paths(issues: list[dict[str, Any]]) -> list[str]:
    """Collapse parent and child issue paths to avoid repeatedly requesting the same invalid segment."""
    from . import numeric_v2 as _gen

    ordered = sorted(
        {
            str(issue.get("path") or "").strip()
            for issue in issues
            if str(issue.get("path") or "").strip()
        },
        key=lambda path: (len(_gen._path_tokens(path)), path),
    )
    selected: list[str] = []
    for path in ordered:
        if any(path == parent or path.startswith(f"{parent}.") or path.startswith(f"{parent}[") for parent in selected):
            continue
        selected.append(path)
    return selected


def _outline_fact_budget_issues(candidate: Mapping[str, Any]) -> list[dict[str, str]]:
    chapters = candidate.get("mainline_chapters")
    counts = [typed_completion_fact_count(row) if isinstance(row, Mapping) else 0
              for row in chapters] if isinstance(chapters, list) else []
    excess = sum(counts) - NUMERIC_V2_MAX_FACT_KEYS
    issues = []
    for index in range(len(counts) - 1, -1, -1):
        if excess <= 0:
            break
        reduction = min(excess, max(0, counts[index] - 1))
        if reduction:
            issues.append({"code": "fact_contract_limit_exceeded", "path": f"mainline_chapters[{index}]",
                           "message": f"全剧最多 {NUMERIC_V2_MAX_FACT_KEYS} 个 typed 事实键，本幕最多保留 {counts[index] - reduction} 个。"})
            excess -= reduction
    return issues


def _author_fact_target_issues(chapter: Mapping[str, Any], path: str) -> list[dict[str, str]]:
    issues = []
    facts = chapter.get("completion_facts")
    for index, fact in enumerate(facts if isinstance(facts, list) else []):
        if not isinstance(fact, Mapping):
            continue
        value = fact.get("target_value")
        if fact.get("value_type") == "string" and isinstance(value, str) and value.strip() == "any_non_empty":
            issues.append({
                "code": "completion_fact_target_placeholder", "path": f"{path}.completion_facts[{index}]",
                "message": "target_value 按字面相等判断，any_non_empty 不是通配符。若具体选择可变，只用 bool/true 核对选择是否已经明确成立，保留事实 id 和有效出口引用。",
            })
        description = fact.get("description")
        if (isinstance(description, str) and re.search(r"(?:选择|选定)[^。；]*或(?:者)?(?:明确提出|选择)?(?:暂缓|推迟)(?:讨论|决定|选择)", description)):
            issues.append({
                "code": "completion_decision_includes_deferral", "path": f"{path}.completion_facts[{index}]",
                "message": "已选定的事实只记录实际作出的决定。暂缓讨论或决定留在本幕，不能登记为已选定。",
            })
    return issues


def _author_exit_contract_issues(chapter: Mapping[str, Any], path: str, *, terminal: bool) -> list[dict[str, str]]:
    from . import numeric_v2 as _gen
    issues = _gen._author_fact_target_issues(chapter, path)
    issues.extend(_gen._public_opening_issues(chapter, path))
    exit_plan = chapter.get("exit_plan")
    if not terminal and isinstance(exit_plan, Mapping):
        # A staged chapter repairs the pair together.
        issues.extend({**issue, "path": f"{path}.exit_plan"}
                      for issue in _gen._offer_pair_issues(exit_plan, f"{path}.exit_plan"))
    return issues


def _public_opening_issues(scene: Mapping[str, Any], path: str) -> list[dict[str, str]]:
    from services.theater.numeric_v2_context import public_entry_text

    opening = scene.get("opening_scene")
    if isinstance(opening, str) and public_entry_text(opening) != opening:
        return [{
            "code": "public_opening_unresolved_alternative", "path": f"{path}.opening_scene",
            "message": "开场是直接展示的旁白。删去括号里的备选画面，只写各合法入路都成立的状态。",
        }]
    return []


def _offer_pair_issues(exit_plan: Mapping[str, Any], path: str) -> list[dict[str, str]]:
    from services.theater.numeric_v2_transition_text import is_placeholder_accept_input, is_pressure_only_offer

    issues = []
    fallback = exit_plan.get("fallback_offer")
    accept_input = exit_plan.get("accept_input")
    if isinstance(fallback, str) and is_pressure_only_offer(fallback):
        issues.append({
            "code": "transition_fallback_offer_pressure_only", "path": f"{path}.fallback_offer",
            "message": "外部压力可以保留在 proposal。fallback_offer 须直接给玩家一个现在可选择的下一阶段安排，accept_input 明确接受同一安排。",
        })
    if isinstance(accept_input, str) and is_placeholder_accept_input(accept_input):
        issues.append({
            "code": "transition_accept_input_placeholder", "path": f"{path}.accept_input",
            "message": "accept_input 是可直接提交的一句玩家原话。请把 proposal、fallback_offer 和 accept_input 对齐为下一幕同一项安排；本幕取舍不作换幕邀请。",
        })
    if isinstance(fallback, str) and isinstance(accept_input, str):
        invitation = fallback.strip().rstrip("。！？!?").strip()
        response = accept_input.strip().rstrip("。！？!?").strip()
        if invitation and invitation == response:
            issues.append({
                "code": "transition_offer_repeats_as_accept_input", "path": path,
                "message": "角色发出邀请，玩家用自己的话接受同一安排。重写这对文案，并核对它们所指的活动确实在目标幕开始。",
            })
    return issues


def _continuation_output_contract(path: str) -> Any:
    """Select the requested value's shape from the same JSON contract sent on the first call."""
    from . import numeric_v2 as _gen

    value = json.loads(_gen._MAINLINE_OUTPUT_CONTRACT)
    if path == "ending.fixed_narrations":
        # The optional ending asset shares the chapter shape, but cannot wait
        # for a player action after the session has ended.
        pieces = value["mainline_chapters"][0]["fixed_narrations"]
        pieces[0]["trigger"] = {"type": "entry"}
        return pieces
    try:
        for token in _gen._path_tokens(path):
            # Arrays contain one type example; actual indices remain in requested_paths without rewriting author data.
            value = value[0 if isinstance(token, int) else token]
    except (KeyError, IndexError, TypeError):
        # Legacy issues such as forbidden fields may lack first-round examples; retain original issues without guessing repairs.
        return None
    return value


def _pacing_diagnostics_for_outline(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Generate author pacing diagnostics from declared goals and exits using structured fields only. Do not infer model performance from summaries or prose; these author-interface diagnostics must not become Runtime transition conditions."""
    from . import numeric_v2 as _gen

    chapters = candidate.get("mainline_chapters")
    if not isinstance(chapters, list):
        return {
            "status": "warning",
            "soft_limit": _gen._SCENE_PACING_SOFT_LIMIT,
            "scenes": [],
            "warning_codes": ["scene_pacing_outline_unknown"],
        }

    scenes: list[dict[str, Any]] = []
    all_warning_codes: list[str] = []
    for index, raw_chapter in enumerate(chapters):
        chapter = raw_chapter if isinstance(raw_chapter, Mapping) else {}
        goals = chapter.get("ordered_goals")
        goal_rows = goals if isinstance(goals, list) else []
        turn_goal_count = sum(
            1
            for goal in goal_rows
            if isinstance(goal, Mapping) and str(goal.get("timing") or "turn") == "turn"
        )
        exit_plan = chapter.get("exit_plan")
        exit_row = exit_plan if isinstance(exit_plan, Mapping) else {}
        trigger_fact = str(exit_row.get("trigger_fact") or "").strip()
        proposal = str(exit_row.get("proposal") or "").strip()
        player_decision = str(exit_row.get("player_decision") or "").strip()
        raw_expected_turns = chapter.get("expected_turns")
        expected_turns: int | None = None
        if isinstance(raw_expected_turns, int) and not isinstance(raw_expected_turns, bool):
            if 3 <= raw_expected_turns <= 120:
                expected_turns = raw_expected_turns
        warning_codes: list[str] = []
        if not trigger_fact or not proposal:
            warning_codes.append("scene_natural_exit_incomplete")
        player_exit_actionable = _is_actionable_player_exit(player_decision)
        no_new_decision = not player_decision and (
            index == len(chapters) - 1 or exit_row.get("advance_on_completion") is True
        )
        if not player_decision and not no_new_decision:
            # Without a final action players can perform personally, models only explain repeatedly, making long acts spin without progress.
            warning_codes.append("scene_natural_exit_player_action_missing")
        elif player_decision and not player_exit_actionable:
            # Observer-only fills fields nominally but supplies no actionable player submission; specifically ask authors to fix it.
            warning_codes.append("scene_natural_exit_player_action_not_actionable")
        if expected_turns is None:
            # If author data cannot establish expanded length, generation remains allowed but clearly warns it is unestimated.
            warning_codes.append("scene_expected_turns_unknown")

        # Declared values outrank structural minima, which only prevent tiny declarations concealing goal counts.
        structural_estimate = max(3, turn_goal_count + (1 if player_exit_actionable else 0))
        estimated_turns = max(structural_estimate, expected_turns or 0)
        if estimated_turns > _gen._SCENE_PACING_SOFT_LIMIT:
            warning_codes.append("scene_expected_turns_exceed_8")
        if estimated_turns > _gen._SCENE_PACING_HARD_LIMIT:
            warning_codes.append("scene_expected_turns_exceed_40")
        warning_codes = list(dict.fromkeys(warning_codes))
        all_warning_codes.extend(warning_codes)
        scenes.append({
            "chapter_index": index + 1,
            "title": str(chapter.get("title") or f"第 {index + 1} 幕").strip(),
            "estimated_turns": estimated_turns,
            "expected_turns": expected_turns,
            "turn_goal_count": turn_goal_count,
            "natural_exit": {
                "available": bool(trigger_fact and proposal and (player_exit_actionable or no_new_decision)),
                "proposal": proposal,
                "player_decision": player_decision,
            },
            "warning_codes": warning_codes,
        })

    return {
        "status": "warning" if all_warning_codes else "pass",
        "soft_limit": _gen._SCENE_PACING_SOFT_LIMIT,
        "scenes": scenes,
        "warning_codes": list(dict.fromkeys(all_warning_codes)),
    }


_FIXED_NARRATION_FIELDS = frozenset({"id", "text", "trigger", "after", "required_before_exit"})
_FIXED_NARRATION_MAX_ITEMS = 8
_FIXED_NARRATION_PLACEHOLDER = re.compile(r"\{\{(catgirl_name|player_name)\}\}")
_FIXED_NARRATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _fixed_narration_issues(
    beat: Mapping[str, Any], path: str, *, terminal: bool,
) -> list[dict[str, str]]:
    """Mirror the compiler's fixed-narration structure checks so continuation can repair them.

    The SDK stays free of host imports, so this mirrors
    ``services/theater/numeric_v2_fixed_narration.validate_definitions`` (plus the
    terminal-node condition rule) instead of importing it. The per-scene token
    budget needs the host tokenizer and remains enforced by the compiler.
    """
    from . import numeric_v2 as _gen

    if "fixed_narrations" not in beat:
        return []
    issues: list[dict[str, str]] = []

    def add(code: str, where: str, message: str) -> None:
        issues.append({"code": code, "path": where, "message": message})

    rows_path = f"{path}.fixed_narrations"
    rows = beat["fixed_narrations"]
    if not isinstance(rows, list):
        add("expected_array", rows_path, "必须是数组。")
        return issues
    if len(rows) > _gen._FIXED_NARRATION_MAX_ITEMS:
        add("too_many_fixed_narrations", rows_path, "每幕最多八个固定旁白片段。")
    seen: dict[str, str] = {}
    for index, item in enumerate(rows):
        item_path = f"{rows_path}[{index}]"
        if not isinstance(item, Mapping):
            add("expected_object", item_path, "必须是对象。")
            continue
        if set(item) != _gen._FIXED_NARRATION_FIELDS:
            add("fixed_narration_fields_invalid", item_path, "固定旁白字段不完整或含未知字段。")
        piece_id = item.get("id")
        if not isinstance(piece_id, str) or not _gen._FIXED_NARRATION_ID.fullmatch(piece_id):
            add("invalid_id", f"{item_path}.id", "必须是安全且稳定的 ID。")
            piece_id = ""
        elif piece_id in seen:
            add("duplicate_fixed_narration_id", item_path, "同一幕的固定旁白编号不能重复。")
        text = item.get("text")
        if not isinstance(text, str) or not text.strip() or text != text.strip():
            add("fixed_narration_text_invalid", item_path, "原文必须非空且不含首尾空白；正文内换行原样保留。")
        elif re.search(r"\{\{.*?\}\}", _gen._FIXED_NARRATION_PLACEHOLDER.sub("", text)):
            add("fixed_narration_placeholder_invalid", item_path, "仅支持 catgirl_name 和 player_name 姓名占位符。")
        trigger = item.get("trigger") if isinstance(item.get("trigger"), Mapping) else {}
        kind = trigger.get("type")
        if (kind not in {"entry", "condition"}
                or set(trigger) not in (({"type"},) if kind == "entry" else (
                    {"type", "condition"}, {"type", "condition", "player_handoff_required"}))
                or (kind == "condition" and not (
                    isinstance(trigger.get("condition"), str) and trigger["condition"].strip()
                    and ("player_handoff_required" not in trigger
                         or isinstance(trigger["player_handoff_required"], bool))))):
            add("fixed_narration_trigger_invalid", item_path, "触发方式必须为入幕或明确的剧情条件。")
        elif kind == "condition" and terminal:
            add("fixed_narration_terminal_condition", item_path, "结局节点不再接收输入，只能声明入幕固定旁白。")
        after = item.get("after")
        if (not isinstance(after, list)
                or any(not isinstance(key, str) or key not in seen for key in after)
                or len(after) != len(set(map(str, after)))):
            add("fixed_narration_dependency_invalid", item_path, "前置片段只能引用同幕更早且不重复的编号。")
        elif kind == "entry" and any(seen.get(key) != "entry" for key in after):
            add("fixed_narration_entry_dependency_invalid", item_path, "入幕片段不能等待幕内条件片段。")
        if not isinstance(item.get("required_before_exit"), bool):
            add("fixed_narration_required_invalid", item_path, "离幕前必显标记必须是布尔值。")
        if piece_id:
            seen[piece_id] = str(kind)
    return issues


# Standalone SDK mirrors N.E.K.O's existing field cap without importing its host.
# Boundary tests compare actual projected fields with the native strict compiler.
_PROJECTED_PROMPT_FIELD_TOKENS = 384


def _projected_prompt_field_issues(candidate, *, token_counter, cast_names, pending_state_index=None):
    """Measure the exported fields, not independent fragments that later add up."""
    from . import numeric_v2 as _gen

    chapters = candidate.get("mainline_chapters")
    if not isinstance(chapters, list):
        # 主线形状未知时不能推断节点位置；保留结构问题，不搬动错层字段。
        return []
    generator = _gen.NumericV2Generator()
    sources = [(index, f"mainline_chapters[{index}]", chapter, False)
               for index, chapter in enumerate(chapters)]
    sources.append((len(chapters), "ending", candidate.get("ending"), True))
    issues = []
    for index, source, chapter, ending in sources:
        if not isinstance(chapter, Mapping):
            continue
        state = "character_state_arc.ending_stage" if ending else f"character_state_arc.stages[{index}]"
        situation_paths = [f"{source}.summary" if ending else f"{source}.catgirl_situation",
                           *[f"{state}.{field}" for field in ("catgirl_state", "player_state", "environment_state")]]
        fields = []
        if isinstance(chapter.get("opening_scene"), str):
            fields.append(("opening_scene", [f"{source}.opening_scene"], chapter["opening_scene"].strip()))
        if not ending and isinstance(chapter.get("narrative"), str):
            fields.append(("summary", [f"{source}.narrative"], chapter["narrative"].strip()))
        relation = f"relationship_arc.stages[{index}]"
        relationship_stage = _gen._value_at_path(candidate, relation)
        if not ending and isinstance(relationship_stage, Mapping) and isinstance(chapter.get("narrative_focus"), str):
            fields.append(("narrative_focus", [f"{source}.narrative_focus", f"{relation}.progress_opportunity"],
                           generator._relationship_focus(relationship_stage, chapter["narrative_focus"])))
        state_stage = _gen._value_at_path(candidate, state)
        situation = chapter.get("summary" if ending else "catgirl_situation")
        renderable = (isinstance(state_stage, Mapping) and isinstance(situation, str) and situation.strip()
            and all(isinstance(state_stage.get(field), str) and state_stage[field].strip()
                    for field in ("catgirl_state", "player_state", "environment_state")))
        if not ending and renderable:
            relation = f"relationship_arc.stages[{index}]"
            stage = _gen._value_at_path(candidate, relation)
            props = candidate.get("key_props")
            renderable = (isinstance(stage, Mapping) and state_stage.get("chapter_index") == index + 1
                and stage.get("chapter_index") == index + 1
                and isinstance(stage.get("stage_ceiling"), str) and stage["stage_ceiling"] in _gen._RELATIONSHIP_STAGE_LABELS
                and isinstance(stage.get("address_state"), str) and stage["address_state"] in _gen._RELATIONSHIP_ADDRESS_LABELS
                and isinstance(props, list))
            if renderable:
                # 只依赖实际拼接的关系项；未参与拼接的后续禁令不扩大修改权限。
                for field in ("known_player_facts", "forbidden_behaviors"):
                    values = stage.get(field)
                    if not isinstance(values, list):
                        renderable = False
                        break
                    values = values if field == "known_player_facts" else values[:2]
                    if any(not isinstance(value, str) or not value.strip() for value in values):
                        renderable = False
                        break
                    situation_paths.extend(f"{relation}.{field}[{item_index}]" for item_index in range(len(values)))
            prop_ids = []
            for prop_index, prop in enumerate(props if renderable else []):
                if (not isinstance(prop, Mapping) or not isinstance(prop.get("id"), str) or not prop["id"].strip()
                        or prop["id"].strip() in prop_ids or not isinstance(prop.get("states"), list) or not prop["states"]
                        or any(not isinstance(row, Mapping) or type(row.get("chapter_index")) is not int
                               or row["chapter_index"] < 1 for row in prop["states"])):
                    renderable = False
                    break
                prop_ids.append(prop["id"].strip())
                if any(row["chapter_index"] <= index + 1 for row in prop["states"]):
                    if any(not isinstance(prop.get(field), str) or not prop[field].strip() for field in ("name", "purpose")):
                        renderable = False
                        break
                    situation_paths.extend(f"key_props[{prop_index}].{field}" for field in ("name", "purpose"))
            if renderable:
                # 与真实导出使用相同拼接方法；不靠整幕目标或出口合法才能计算这些独立文本。
                prop_facts = generator._key_prop_facts(props, prop_ids, chapter_index=index + 1)
                situation = generator._character_scene_context(state_stage,
                    generator._relationship_scene_context(stage, situation, player_name=(cast_names or {}).get("player_name", "男主")))
                situation = "\n".join(filter(None, [situation,
                    ("道具资料（仅定义用途，不表示已取得或操作完成）：" + "；".join(prop_facts)) if prop_facts else ""]))
        elif ending and renderable:
            situation = generator._character_scene_context(state_stage, situation.strip())
        # 缺失/错类型的贡献字段只阻止相应处境计算；开场及其他安全节点仍报告容量，原结构错误由调用方保留。
        if renderable and index != pending_state_index:
            fields.append(("catgirl_situation", situation_paths, situation))
        for field, paths, text in fields:
            tokens = token_counter(text)
            if tokens <= _gen._PROJECTED_PROMPT_FIELD_TOKENS:
                continue
            output_path = f"nodes[{index}].story_beat.{field}"
            assembly = ("开场原文" if field == "opening_scene" else "本幕正文" if field == "summary" else
                        "三主体状态＋结局摘要" if ending else "三主体状态＋本幕处境＋关系已知与禁止项＋截至本幕已出现道具的名称用途")
            message = (f"{output_path} 实际由{assembly}组装为 {tokens} tokens，超过既有 {_gen._PROJECTED_PROMPT_FIELD_TOKENS} tokens 上限。"
                       "请结合所有贡献字段仅压缩表达密度，保留名称、主体、条件、时序及必要合同，不删除关键事实或边界、不截断、不改剧情。")
            issues.extend({"code": "projected_prompt_field_too_large", "path": path, "message": message} for path in paths)
    return issues


def _validate_idea_outline(
    candidate: Mapping[str, Any],
    *,
    minimum: int,
    maximum: int,
    scene_expected_turns_target: int | None = None,
    cast_names: Mapping[str, str] | None = None,
    token_counter: Callable[[str], int] | None = None,
    pending_state_index: int | None = None,
    pending_chapter_index: int | None = None,
) -> list[dict[str, str]]:
    """Check structural contracts, then existing exported-field caps with the host's token counter."""
    from . import numeric_v2 as _gen

    issues: list[dict[str, str]] = []

    def obj(value: Any, path: str) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            issues.append({"code": "expected_object", "path": path, "message": "必须是对象。"})
            return {}
        return dict(value)

    def array(value: Any, path: str) -> list[Any]:
        if not isinstance(value, list):
            issues.append({"code": "expected_array", "path": path, "message": "必须是数组。"})
            return []
        return value

    def text(value: Any, path: str) -> str:
        if not isinstance(value, str) or not value.strip():
            issues.append({"code": "required_text", "path": path, "message": "必须填写非空文本。"})
            return ""
        return value.strip()

    def text_array(value: Any, path: str, *, allow_empty: bool = False) -> list[Any]:
        rows = array(value, path)
        if not allow_empty and not rows:
            issues.append({"code": "required_items", "path": path, "message": "至少需要一项。"})
        for index, row in enumerate(rows):
            text(row, f"{path}[{index}]")
        return rows

    def fixed_narrations(value: Mapping[str, Any], path: str, *, ending: bool = False) -> None:
        # Repair the asset as a whole, including IDs and dependencies. Repairing
        # only a completion reference cannot fix a malformed referenced asset.
        if "fixed_narrations" not in value:
            return
        rows = value["fixed_narrations"]
        valid = isinstance(rows, list) and len(rows) <= 8
        seen: dict[str, str] = {}
        for item in rows if isinstance(rows, list) else []:
            if not isinstance(item, Mapping) or set(item) != {"id", "text", "trigger", "after", "required_before_exit"}:
                valid = False
                continue
            piece_id, raw_text = item["id"], item["text"]
            if (not isinstance(piece_id, str) or not piece_id.strip() or piece_id in seen
                    or not isinstance(raw_text, str) or not raw_text.strip() or raw_text != raw_text.strip()
                    or not isinstance(item["required_before_exit"], bool)):
                valid = False
            trigger = item["trigger"]
            kind = trigger.get("type") if isinstance(trigger, Mapping) else None
            if kind == "entry":
                valid = valid and set(trigger) == {"type"}
            elif kind == "condition" and not ending:
                valid = valid and set(trigger) in (
                    {"type", "condition"}, {"type", "condition", "player_handoff_required"})
                valid = valid and isinstance(trigger.get("condition"), str) and bool(trigger["condition"].strip())
                if "player_handoff_required" in trigger:
                    valid = valid and isinstance(trigger["player_handoff_required"], bool)
            else:
                valid = False
            after = item["after"]
            if (not isinstance(after, list) or any(not isinstance(key, str) or key not in seen for key in after)
                    or len(after) != len(set(map(str, after)))
                    or (kind == "entry" and any(seen.get(str(key)) != "entry" for key in after))):
                valid = False
            if isinstance(piece_id, str):
                seen[piece_id] = str(kind)
        if not valid:
            issues.append({"code": "fixed_narration_shape_invalid", "path": f"{path}.fixed_narrations",
                           "message": "完整修复固定原文数组的对象字段、触发方式及同幕前置引用，保留原文和完成项所引用的id；结局只允许entry。"})

    world = obj(candidate.get("world"), "world")
    for field in ("background", "core_mystery", "core_conflict", "invitation"):
        text(world.get(field), f"world.{field}")
    text_array(world.get("rules"), "world.rules")

    protagonist = obj(candidate.get("story_protagonist"), "story_protagonist")
    for field in ("identity", "secret_or_wound", "motivation"):
        text(protagonist.get(field), f"story_protagonist.{field}")
    protagonist_identity = str(protagonist.get("identity") or "").strip()
    catgirl_name = cast_names["catgirl_name"] if cast_names is not None else "女主"
    if protagonist_identity and not protagonist_identity.startswith(catgirl_name + "，"):
        issues.append({
            "code": "catgirl_role_marker_required",
            "path": "story_protagonist.identity",
            "message": f"剧情主角身份必须以‘{catgirl_name}，’开头。",
        })
    elif protagonist_identity and not any(char.isalnum() for char in protagonist_identity[len(catgirl_name) + 1:]):
        issues.append({"code": "identity_description_empty", "path": "story_protagonist.identity",
                       "message": "姓名后须有身份说明；缺少依据时明确身份未交代，不补造职业或经历。"})

    player = obj(candidate.get("player_role"), "player_role")
    for field in ("identity", "entry_reason", "intervention_capacity"):
        text(player.get(field), f"player_role.{field}")
    player_identity = str(player.get("identity") or "").strip()
    player_name = cast_names["player_name"] if cast_names is not None else "男主"
    if player_identity and not player_identity.startswith(player_name + "，"):
        issues.append({
            "code": "player_role_marker_required",
            "path": "player_role.identity",
            "message": f"玩家角色身份必须以‘{player_name}，’开头。",
        })
    elif player_identity and not any(char.isalnum() for char in player_identity[len(player_name) + 1:]):
        issues.append({"code": "identity_description_empty", "path": "player_role.identity",
                       "message": "姓名后须有身份说明；缺少依据时明确身份未交代，不补造职业或经历。"})

    text(candidate.get("relationship"), "relationship")
    tone = text_array(candidate.get("tone"), "tone")
    if len(tone) > 12:
        issues.append({"code": "too_many_items", "path": "tone", "message": "基调标签最多十二项。"})
    relationship_arc = obj(candidate.get("relationship_arc"), "relationship_arc")
    opening_relationship = text(
        relationship_arc.get("opening_relationship"),
        "relationship_arc.opening_relationship",
    )
    text(relationship_arc.get("long_term_direction"), "relationship_arc.long_term_direction")
    if opening_relationship and opening_relationship != str(candidate.get("relationship") or "").strip():
        issues.append({
            "code": "relationship_arc_opening_mismatch",
            "path": "relationship_arc.opening_relationship",
            "message": "关系弧开场关系必须与 relationship 完全一致。",
        })
    relationship_stages = array(relationship_arc.get("stages"), "relationship_arc.stages")

    chapters = array(candidate.get("mainline_chapters"), "mainline_chapters")
    if not minimum <= len(chapters) <= maximum:
        issues.append({"code": "mainline_chapter_count_out_of_range", "path": "mainline_chapters", "message": f"主线章节数量必须在 {minimum}—{maximum} 之间。"})
    key_props = array(candidate.get("key_props"), "key_props")
    key_prop_ids: set[str] = set()
    key_prop_first_chapters: dict[str, int] = {}
    for prop_index, raw_prop in enumerate(key_props):
        prop_path = f"key_props[{prop_index}]"
        prop = obj(raw_prop, prop_path)
        prop_id = text(prop.get("id"), f"{prop_path}.id")
        text(prop.get("name"), f"{prop_path}.name")
        text(prop.get("purpose"), f"{prop_path}.purpose")
        if prop_id:
            if prop_id in key_prop_ids:
                issues.append({
                    "code": "key_prop_id_duplicate",
                    "path": f"{prop_path}.id",
                    "message": "关键道具 id 必须唯一。",
                })
            key_prop_ids.add(prop_id)
        states = array(prop.get("states"), f"{prop_path}.states")
        if not states:
            issues.append({
                "code": "key_prop_states_required",
                "path": f"{prop_path}.states",
                "message": "关键道具至少要记录首次出现时的状态。",
            })
        previous_chapter_index = 0
        for state_index, raw_state in enumerate(states):
            state_path = f"{prop_path}.states[{state_index}]"
            state = obj(raw_state, state_path)
            chapter_index = state.get("chapter_index")
            if (
                not isinstance(chapter_index, int)
                or isinstance(chapter_index, bool)
                or not 1 <= chapter_index <= len(chapters)
                or chapter_index < previous_chapter_index
            ):
                issues.append({
                    "code": "key_prop_chapter_index_invalid",
                    "path": f"{state_path}.chapter_index",
                    "message": "道具状态的章节序号必须在主线范围内按发生顺序排列，不得倒序。",
                })
            elif isinstance(chapter_index, int) and not isinstance(chapter_index, bool):
                previous_chapter_index = chapter_index
                if prop_id and prop_id not in key_prop_first_chapters:
                    key_prop_first_chapters[prop_id] = chapter_index
            owner = str(state.get("owner") or "")
            if owner not in {"catgirl", "player", "environment", "shared"}:
                issues.append({
                    "code": "key_prop_owner_invalid",
                    "path": f"{state_path}.owner",
                    "message": "关键道具持有人必须使用约定的四种角色槽位。",
                })
            text(state.get("state"), f"{state_path}.state")
    if len(relationship_stages) != len(chapters):
        issues.append({
            "code": "relationship_arc_stage_count_mismatch",
            "path": "relationship_arc.stages",
            "message": "关系弧阶段必须与主线章节一一对应。",
        })
    character_state_arc = obj(candidate.get("character_state_arc"), "character_state_arc")
    character_state_stages = array(
        character_state_arc.get("stages"),
        "character_state_arc.stages",
    )
    if len(character_state_stages) != len(chapters):
        issues.append({
            "code": "character_state_stage_count_mismatch",
            "path": "character_state_arc.stages",
            "message": "角色状态线必须与主线章节一一对应。",
        })
    for index, raw_state_stage in enumerate(character_state_stages):
        _gen._validate_character_state_stage(
            raw_state_stage,
            f"character_state_arc.stages[{index}]",
            issues=issues,
            expected_chapter_index=index + 1,
            continuity_required=index > 0,
            cast_names=cast_names,
            ordered_goals=(chapters[index].get("ordered_goals")
                           if index < len(chapters) and isinstance(chapters[index], Mapping) else None),
        )
    ending_state = _gen._validate_character_state_stage(
        character_state_arc.get("ending_stage"),
        "character_state_arc.ending_stage",
        issues=issues,
        expected_chapter_index=None,
        continuity_required=True,
        cast_names=cast_names,
    )
    if ending_state.get("chapter_index") is not None:
        issues.append({
            "code": "character_state_ending_index_forbidden",
            "path": "character_state_arc.ending_stage.chapter_index",
            "message": "结局状态不使用主线章节序号。",
        })
    previous_ceiling: int | None = None
    for index, raw_stage in enumerate(relationship_stages):
        path = f"relationship_arc.stages[{index}]"
        stage = obj(raw_stage, path)
        reset_reason = stage.get("reset_reason", "")
        if not isinstance(reset_reason, str):
            issues.append({
                "code": "relationship_arc_reset_reason_invalid",
                "path": f"{path}.reset_reason",
                "message": "关系重置原因必须是字符串。",
            })
            reset_reason = ""
        reset_reason = reset_reason.strip()
        chapter_index = stage.get("chapter_index")
        if chapter_index != index + 1:
            issues.append({
                "code": "relationship_arc_chapter_index_invalid",
                "path": f"{path}.chapter_index",
                "message": "关系弧章节序号必须从 1 开始并与主线顺序一致。",
            })
        ceiling = str(stage.get("stage_ceiling") or "").strip()
        if ceiling not in _gen._RELATIONSHIP_STAGE_ORDER:
            issues.append({
                "code": "relationship_arc_stage_invalid",
                "path": f"{path}.stage_ceiling",
                "message": "关系上限必须使用约定的五级枚举。",
            })
        else:
            ceiling_index = _gen._RELATIONSHIP_STAGE_ORDER[ceiling]
            stage_jump = None if previous_ceiling is None else ceiling_index - previous_ceiling
            allows_explicit_reset = bool(
                stage_jump is not None
                and stage_jump < -1
                and reset_reason
            )
            if stage_jump is not None and abs(stage_jump) > 1 and not allows_explicit_reset:
                issues.append({
                    "code": "relationship_arc_stage_jump",
                    "path": f"{path}.stage_ceiling",
                    "message": "相邻主线章节的关系上限最多变化一级；明确失忆或人格重置时可向下跨级重置。",
                })
            previous_ceiling = ceiling_index
        address_state = str(stage.get("address_state") or "").strip()
        if address_state not in _gen._RELATIONSHIP_ADDRESS_STATES:
            issues.append({
                "code": "relationship_arc_address_state_invalid",
                "path": f"{path}.address_state",
                "message": "称呼认知状态不在允许范围内。",
            })
        elif index == 0 and address_state == "known_from_prior_scene":
            issues.append({
                "code": "relationship_arc_opening_address_invalid",
                "path": f"{path}.address_state",
                "message": "第一章不能声称从上游演绎得知玩家称呼。",
            })
        for field, allow_empty in (
            ("known_player_facts", True),
            ("allowed_behaviors", False),
            ("forbidden_behaviors", False),
        ):
            rows = text_array(stage.get(field), f"{path}.{field}", allow_empty=allow_empty)
            if len(rows) > 4:
                issues.append({
                    "code": "relationship_arc_too_many_items",
                    "path": f"{path}.{field}",
                    "message": "关系弧每类行为或事实最多四项。",
                })
        known_facts = stage.get("known_player_facts")
        if isinstance(known_facts, list):
            for fact_index, fact in enumerate(known_facts):
                if isinstance(fact, str) and fact.strip() and not fact.strip().startswith(player_name):
                    issues.append({
                        "code": "relationship_arc_player_fact_invalid",
                        "path": f"{path}.known_player_facts[{fact_index}]",
                        "message": f"已知玩家事实必须以‘{player_name}’开头并只描述玩家。",
                    })
        if (
            index == 0
            and address_state in {"unknown", "introduced_in_scene"}
            and isinstance(known_facts, list)
            and known_facts
        ):
            issues.append({
                "code": "relationship_arc_opening_knowledge_leak",
                "path": f"{path}.known_player_facts",
                "message": "第一章称呼尚未建立时，不得预填当前角色已经知道的玩家事实。",
            })
        progress_opportunity = text(
            stage.get("progress_opportunity"),
            f"{path}.progress_opportunity",
        )
        if progress_opportunity and not progress_opportunity.startswith((catgirl_name, "环境")):
            issues.append({
                "code": "relationship_arc_opportunity_owner_invalid",
                "path": f"{path}.progress_opportunity",
                "message": "关系发展机会必须由当前角色或环境主动提供。",
            })

    for index, raw in enumerate(chapters):
        path = f"mainline_chapters[{index}]"
        chapter = obj(raw, path)
        issues.extend(_gen._author_exit_contract_issues(chapter, path, terminal=index == len(chapters) - 1))
        fixed_narrations(chapter, path)
        for field in ("title", "narrative", "narrative_focus", "catgirl_situation"):
            text(chapter.get(field), f"{path}.{field}")
        # Model-generated fixed narration enters story packages unchanged; intercept for continuation repair before compilation failure.
        issues.extend(_gen._fixed_narration_issues(chapter, path, terminal=False))
        stage = relationship_stages[index] if index < len(relationship_stages) else {}
        if isinstance(stage, Mapping) and str(stage.get("reset_reason") or "").strip():
            relation_path = f"relationship_arc.stages[{index}]"
            reset_ceiling = _gen._RELATIONSHIP_STAGE_ORDER.get(str(stage.get("stage_ceiling") or ""))
            if reset_ceiling is not None and reset_ceiling > _gen._RELATIONSHIP_STAGE_ORDER["guarded"]:
                issues.append({
                    "code": "relationship_arc_reset_ceiling_invalid",
                    "path": f"{relation_path}.stage_ceiling",
                    "message": "进入本章时已经失忆或重置，关系上限必须回到陌生或戒备。",
                })
            if str(stage.get("address_state") or "") not in {"unknown", "introduced_in_scene"}:
                issues.append({
                    "code": "relationship_arc_reset_address_invalid",
                    "path": f"{relation_path}.address_state",
                    "message": "进入本章时已经失忆或重置，称呼必须清空或在本幕重新介绍。",
                })
            if stage.get("known_player_facts"):
                issues.append({
                    "code": "relationship_arc_reset_knowledge_invalid",
                    "path": f"{relation_path}.known_player_facts",
                    "message": "进入本章时已经失忆或重置，不得保留重置前的玩家事实。",
                })
            state_stage = (
                character_state_stages[index]
                if index < len(character_state_stages) and isinstance(character_state_stages[index], Mapping)
                else {}
            )
            acting_contract = state_stage.get("acting_contract") if isinstance(state_stage, Mapping) else {}
            if not isinstance(acting_contract, Mapping) or acting_contract.get("memory_state") != "empty":
                issues.append({
                    "code": "character_state_reset_memory_invalid",
                    "path": f"character_state_arc.stages[{index}].acting_contract.memory_state",
                    "message": "章节已声明记忆归零时，状态线必须同步使用 empty。",
                })
        text(chapter.get("opening_scene"), f"{path}.opening_scene")
        text(chapter.get("transition_goal"), f"{path}.transition_goal")
        completion_facts = array(chapter.get("completion_facts"), f"{path}.completion_facts")
        if not completion_facts:
            issues.append({
                "code": "completion_facts_required",
                "path": f"{path}.completion_facts",
                "message": "每幕至少需要一项可核验的核心完成事实。",
            })
        if len(completion_facts) > 8:
            issues.append({
                "code": "completion_facts_limit_exceeded",
                "path": f"{path}.completion_facts",
                "message": "每幕最多声明八项核心完成事实。",
            })
        completion_ids: set[str] = set()
        display_ids: set[str] = set()
        for fact_index, raw_fact in enumerate(completion_facts):
            fact_path = f"{path}.completion_facts[{fact_index}]"
            fact = obj(raw_fact, fact_path)
            fact_fields = {"id", "description", "value_type", "target_value", "visibility"}
            if set(fact) not in (fact_fields, fact_fields | {"fixed_narration_id"}, fact_fields | {"evidence_source"}):
                issues.append({
                    "code": "completion_fact_shape_invalid",
                    "path": fact_path,
                    "message": "完成事实须含 id、description、value_type、target_value、visibility；可增加 evidence_source=performance 或 player_input，或展示项 fixed_narration_id。",
                })
            if "evidence_source" in fact and fact["evidence_source"] not in ("performance", "player_input"):
                issues.append({"code": "completion_fact_evidence_source_invalid", "path": f"{fact_path}.evidence_source",
                               "message": "限定来源时只允许 performance 或 player_input；双方共同决定省略此字段。"})
            fact_id = text(fact.get("id"), f"{fact_path}.id")
            if fact_id and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", fact_id):
                issues.append({
                    "code": "completion_fact_id_invalid",
                    "path": f"{fact_path}.id",
                    "message": "完成事实 id 必须是稳定的英文标识。",
                })
            if fact_id in completion_ids:
                issues.append({
                    "code": "completion_fact_id_duplicate",
                    "path": f"{fact_path}.id",
                    "message": "同一幕的完成事实 id 不能重复。",
                })
            if fact_id:
                completion_ids.add(fact_id)
            text(fact.get("description"), f"{fact_path}.description")
            value_type = fact.get("value_type")
            target_value = fact.get("target_value")
            if value_type not in {"bool", "int", "string"}:
                issues.append({
                    "code": "completion_fact_value_type_invalid",
                    "path": f"{fact_path}.value_type",
                    "message": "完成事实类型必须是 bool、int 或 string。",
                })
            elif not (
                (value_type == "bool" and type(target_value) is bool)
                or (value_type == "int" and isinstance(target_value, int) and not isinstance(target_value, bool))
                or (value_type == "string" and isinstance(target_value, str) and bool(target_value.strip()))
            ):
                issues.append({
                    "code": "completion_fact_target_type_mismatch",
                    "path": f"{fact_path}.target_value",
                    "message": "target_value 必须匹配完成事实声明的类型。",
                })
            if fact.get("visibility") not in {"public", "story"}:
                issues.append({
                    "code": "completion_fact_visibility_invalid",
                    "path": f"{fact_path}.visibility",
                    "message": "完成事实可见性必须是 public 或 story。",
                })
            if "fixed_narration_id" in fact:
                pieces = chapter.get("fixed_narrations")
                piece_ids = {piece.get("id") for piece in (pieces if isinstance(pieces, list) else [])
                             if isinstance(piece, Mapping) and isinstance(piece.get("id"), str)}
                reference = fact["fixed_narration_id"]
                if (not isinstance(reference, str) or reference not in piece_ids
                        or reference in display_ids or value_type != "bool"
                        or target_value is not True or fact.get("visibility") != "public"):
                    issues.append({"code": "completion_display_reference_invalid", "path": fact_path,
                                   "message": "展示完成须唯一引用同章固定原文，类型为bool、目标为true、可见性为public。"})
                if isinstance(reference, str):
                    display_ids.add(reference)
        expected_turns = chapter.get("expected_turns")
        if expected_turns is not None and (
            not isinstance(expected_turns, int)
            or isinstance(expected_turns, bool)
            or not 3 <= expected_turns <= 120
        ):
            issues.append({
                "code": "scene_expected_turns_invalid",
                "path": f"{path}.expected_turns",
                "message": "预计展开回合必须是 3—120 的整数；无法估算时可省略并由作者侧提示。",
            })
        elif (
            scene_expected_turns_target is not None
            and isinstance(expected_turns, int)
            and not isinstance(expected_turns, bool)
            and expected_turns > scene_expected_turns_target
        ):
            # Short stories above soft targets request rewriting only this chapter, merging mergeable events without affecting legacy reads.
            issues.append({
                "code": "scene_expected_turns_exceed_target",
                "path": path,
                "message": f"短篇每幕预计展开应控制在 {scene_expected_turns_target} 回合内，请合并可合并事件并保留一个可执行离幕动作。",
            })
        exit_plan = obj(chapter.get("exit_plan"), f"{path}.exit_plan")
        continuation = exit_plan.get("advance_on_completion", False)
        if type(continuation) is not bool or (continuation is True and (
            index == len(chapters) - 1 or exit_plan.get("silent_choice") not in (None, {})
            or any(exit_plan.get(field) != "" for field in ("fallback_offer", "accept_input", "player_decision"))
        )):
            issues.append({"code": "transition_completion_advance_invalid",
                           "path": f"{path}.exit_plan.advance_on_completion",
                           "message": ("末幕走原有自然结局，本字段必须为 false。"
                                       if index == len(chapters) - 1 else
                                       "结果承接无需新的玩家决定，邀约、接受输入和决定字段填空，静默选择须省略或填空对象。")})
        continuation = continuation is True
        if "fixed_entry_only" in exit_plan and not isinstance(exit_plan["fixed_entry_only"], bool):
            issues.append({"code": "transition_fixed_entry_only_invalid",
                           "path": f"{path}.exit_plan.fixed_entry_only", "message": "原文独立入幕声明必须是布尔值。"})
        if "entry_prerequisite_fact_ids" in exit_plan:
            try:
                entry_prerequisite_conditions(
                    completion_facts, exit_plan["entry_prerequisite_fact_ids"],
                    node_id=f"mainline_{index + 1:02d}",
                    path=f"{path}.exit_plan.entry_prerequisite_fact_ids",
                )
            except NumericV2BranchError as error:
                issues.append({
                    "code": error.code, "path": error.details["path"],
                    "message": "必要入口前提须无重复地引用本幕已声明的 typed 完成事实，不能引用展示标记。",
                })
        trigger_fact_ids = exit_plan.get("trigger_fact_ids")
        if not isinstance(trigger_fact_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in trigger_fact_ids
        ):
            issues.append({
                "code": "transition_trigger_fact_ids_invalid",
                "path": f"{path}.exit_plan.trigger_fact_ids",
                "message": "离幕触发事实必须用非空英文 id 数组明确引用 completion_facts。",
            })
            trigger_fact_ids = []
        trigger_fact_ids = [str(item).strip() for item in trigger_fact_ids]
        if not trigger_fact_ids:
            issues.append({
                "code": "transition_trigger_fact_ids_required",
                "path": f"{path}.exit_plan.trigger_fact_ids",
                "message": "每个可互动章节必须明确列出真正决定离幕的完成事实。",
            })
        if len(set(trigger_fact_ids)) != len(trigger_fact_ids):
            issues.append({
                "code": "transition_trigger_fact_ids_duplicate",
                "path": f"{path}.exit_plan.trigger_fact_ids",
                "message": "离幕触发事实 id 不能重复。",
            })
        for trigger_index, trigger_id in enumerate(trigger_fact_ids):
            if trigger_id not in completion_ids:
                issues.append({
                    "code": "transition_trigger_fact_unknown",
                    "path": f"{path}.exit_plan.trigger_fact_ids[{trigger_index}]",
                    "message": f"离幕触发事实 {trigger_id} 未在本幕 completion_facts 中声明。",
                })
        text(exit_plan.get("trigger_fact"), f"{path}.exit_plan.trigger_fact")
        proposal_owner = str(exit_plan.get("proposal_owner") or "")
        if proposal_owner not in {"catgirl", "environment"}:
            issues.append({
                "code": "transition_proposal_owner_invalid",
                "path": f"{path}.exit_plan.proposal_owner",
                "message": "下一步只能由当前角色提出，或由环境事件促成。",
            })
        text(exit_plan.get("proposal"), f"{path}.exit_plan.proposal")
        player_decision = exit_plan.get("player_decision")
        if not isinstance(player_decision, str):
            issues.append({
                "code": "transition_player_decision_invalid",
                "path": f"{path}.exit_plan.player_decision",
                "message": "玩家决定必须是字符串；无需决定时使用空字符串。",
            })
        fallback_offer = exit_plan.get("fallback_offer")
        source_stage = character_state_stages[index] if index < len(character_state_stages) else {}
        source_stage = source_stage if isinstance(source_stage, Mapping) else {}
        acting = source_stage.get("acting_contract")
        acting = acting if isinstance(acting, Mapping) else {}
        chapter_goals = chapter.get("ordered_goals")
        chapter_goals = chapter_goals if isinstance(chapter_goals, list) else []
        completion_policy = final_dialogue_policy(
            acting.get("dialogue_policy"),
            (goal.get("dialogue_policy_after") for goal in chapter_goals if isinstance(goal, Mapping)),
        )
        if not isinstance(fallback_offer, str):
            issues.append({
                "code": "transition_fallback_offer_invalid",
                "path": f"{path}.exit_plan.fallback_offer",
                "message": "确定性兜底邀请必须是字符串；最后一幕使用空字符串。",
            })
        elif index < len(chapters) - 1 and not continuation and not fallback_offer.strip() and completion_policy != "forbidden":
            issues.append({
                "code": "transition_fallback_offer_required",
                "path": f"{path}.exit_plan.fallback_offer",
                "message": "非最后一幕必须填写可直接展示的确定性兜底邀请。",
            })
        elif index == len(chapters) - 1 and fallback_offer.strip():
            issues.append({
                "code": "terminal_transition_fallback_offer_forbidden",
                "path": f"{path}.exit_plan.fallback_offer",
                "message": "最后一幕自然收束，不得新增兜底邀请。",
            })
        if (index < len(chapters) - 1 and not continuation and completion_policy == "forbidden"
                and isinstance(fallback_offer, str) and not fallback_offer.strip()
                and not valid_silent_choice(exit_plan.get("silent_choice"), token_counter=token_counter)):
            issues.append({
                "code": "transition_silent_choice_required",
                "path": f"{path}.exit_plan.silent_choice",
                "message": "Silent exits require nonempty single-line destination and arrangement.",
            })
        accept_input = exit_plan.get("accept_input")
        if not isinstance(accept_input, str):
            issues.append({
                "code": "transition_accept_input_invalid",
                "path": f"{path}.exit_plan.accept_input",
                "message": "作者接受输入必须是字符串；最后一幕使用空字符串。",
            })
        elif index < len(chapters) - 1 and not continuation and not accept_input.strip():
            issues.append({
                "code": "transition_accept_input_required",
                "path": f"{path}.exit_plan.accept_input",
                "message": "非最后一幕必须填写明确接受当前邀请的玩家输入。",
            })
        elif index == len(chapters) - 1 and accept_input.strip():
            issues.append({
                "code": "terminal_transition_accept_input_forbidden",
                "path": f"{path}.exit_plan.accept_input",
                "message": "最后一幕自然收束，不得新增接受输入。",
            })
        text_array(exit_plan.get("preserve_facts"), f"{path}.exit_plan.preserve_facts", allow_empty=True)
        if isinstance(player_decision, str) and player_decision.strip() and not _is_actionable_player_exit(player_decision):
            issues.append({
                "code": "transition_player_decision_not_actionable",
                "path": f"{path}.exit_plan.player_decision",
                "message": "离幕说明必须保留玩家可亲自执行的动作，不能只写观察、等待或由环境自动发生。",
            })
        carry_props = array(exit_plan.get("carry_props"), f"{path}.exit_plan.carry_props")
        for carry_index, carry_prop in enumerate(carry_props):
            carry_path = f"{path}.exit_plan.carry_props[{carry_index}]"
            if not isinstance(carry_prop, str) or not carry_prop.strip():
                issues.append({"code": "required_text", "path": carry_path, "message": "必须填写非空文本。"})
            elif carry_prop.strip() not in key_prop_ids:
                issues.append({
                    "code": "transition_key_prop_unknown",
                    "path": carry_path,
                    "message": "换场携带的关键道具必须引用 key_props 中已定义的 id。",
                })
            elif key_prop_first_chapters.get(carry_prop.strip(), len(chapters) + 1) > index + 1:
                issues.append({
                    "code": "transition_key_prop_not_introduced",
                    "path": carry_path,
                    "message": "关键道具只能在它已经出现后被带入下一幕。",
                })
        entry_bridge = chapter.get("entry_bridge")
        if not isinstance(entry_bridge, str):
            issues.append({
                "code": "entry_bridge_required",
                "path": f"{path}.entry_bridge",
                "message": "entry_bridge 必须为字符串；第一章为空，同地直接继续也可为空。",
            })
        elif index == 0 and entry_bridge.strip():
            issues.append({
                "code": "opening_entry_bridge_forbidden",
                "path": f"{path}.entry_bridge",
                "message": "第一章没有上游场景，entry_bridge 必须为空字符串。",
            })
        goals = array(chapter.get("ordered_goals"), f"{path}.ordered_goals")
        if not goals:
            issues.append({
                "code": "ordered_goals_required",
                "path": f"{path}.ordered_goals",
                "message": "每章至少需要一项结构化原子目标。",
            })
        if len(goals) > 6:
            issues.append({
                "code": "too_many_ordered_goals",
                "path": f"{path}.ordered_goals",
                "message": "每章最多包含六项原子目标。",
            })
        opening_goal_count = 0
        for goal_index, raw_goal in enumerate(goals):
            goal_path = f"{path}.ordered_goals[{goal_index}]"
            goal = obj(raw_goal, goal_path)
            owner = str(goal.get("owner") or "")
            if _gen._validate_goal_runtime_fields(
                goal,
                goal_path,
                issues=issues,
            ) == "opening":
                opening_goal_count += 1
            delivery_type = str(goal.get("delivery_type") or "")
            evidence_mode = str(goal.get("evidence_mode") or "")
            text(goal.get("description"), f"{goal_path}.description")
            if delivery_type not in _GOAL_DELIVERY_OUTPUTS:
                issues.append({"code": "goal_delivery_type_invalid", "path": f"{goal_path}.delivery_type", "message": "目标交付类型无效。"})
            elif owner not in _gen._GOAL_DELIVERY_OWNERS[delivery_type]:
                issues.append({"code": "goal_delivery_owner_mismatch", "path": f"{goal_path}.owner", "message": "目标主体与交付类型不匹配。"})
            anchors = text_array(
                goal.get("anchors"),
                f"{goal_path}.anchors",
                allow_empty=evidence_mode == "semantic",
            )
            if evidence_mode not in {"exact", "semantic"}:
                issues.append({"code": "goal_evidence_mode_invalid", "path": f"{goal_path}.evidence_mode", "message": "证据模式必须是 exact 或 semantic。"})
            elif evidence_mode == "semantic" and anchors:
                issues.append({"code": "semantic_goal_anchors_forbidden", "path": f"{goal_path}.anchors", "message": "semantic 目标不能携带字面锚点。"})
            elif delivery_type == "semantic_state" and evidence_mode != "semantic":
                issues.append({"code": "semantic_delivery_requires_semantic", "path": f"{goal_path}.evidence_mode", "message": "semantic_state 必须使用 semantic 证据。"})
            sources = goal.get("sources")
            if not isinstance(sources, list) or not sources or len(sources) > 3:
                issues.append({"code": "goal_sources_invalid", "path": f"{goal_path}.sources", "message": "目标必须提供一至三个来源引用。"})
            else:
                for source_index, source in enumerate(sources):
                    if source not in _gen._GOAL_SOURCE_REFS or (source == "previous_goal" and goal_index == 0):
                        issues.append({"code": "goal_source_invalid", "path": f"{goal_path}.sources[{source_index}]", "message": "目标来源引用无效或在当前顺序中尚不可用。"})
        if opening_goal_count > 1:
            issues.append({"code": "too_many_opening_goals", "path": f"{path}.ordered_goals", "message": "每幕最多只能有一项 opening 目标。"})
    ending = obj(candidate.get("ending"), "ending")
    fixed_narrations(ending, "ending", ending=True)
    for index, chapter in enumerate(chapters):
        if not isinstance(chapter, Mapping) or not isinstance(chapter.get("exit_plan"), Mapping):
            continue
        if chapter["exit_plan"].get("fixed_entry_only") is not True:
            continue
        if pending_chapter_index is not None and index >= pending_chapter_index:
            # 目标幕此刻还只有标题提纲；逐幕阶段改不了它，这项跨幕要求留给最终全量校验。
            # 与 pending_state_index 分开传：状态摘录完成后那一次校验要恢复
            # catgirl_situation 的容量检查，但下一幕依然没有生成。
            continue
        target = chapters[index + 1] if index + 1 < len(chapters) else ending
        target = target if isinstance(target, Mapping) else {}
        state = (character_state_stages[index + 1] if index + 1 < len(character_state_stages)
                 else character_state_arc.get("ending_stage"))
        state = state if isinstance(state, Mapping) else {}
        acting = state.get("acting_contract") or {}
        pieces = target.get("fixed_narrations") or []
        has_entry = any(isinstance(piece, Mapping) and isinstance(piece.get("trigger"), Mapping)
                        and piece["trigger"].get("type") == "entry"
                        for piece in pieces if isinstance(pieces, list))
        if not isinstance(acting, Mapping) or acting.get("dialogue_policy") not in {"optional", "forbidden"} or not has_entry:
            issues.append({"code": "transition_fixed_entry_only_invalid",
                           "path": f"mainline_chapters[{index}].exit_plan.fixed_entry_only",
                           "message": "原文独立入幕需要目标幕有 entry 原文，且其发声策略为 optional 或 forbidden。"})
    ending_type = text(ending.get("type"), "ending.type")
    for field in ("title", "summary", "opening_scene"):
        text(ending.get(field), f"ending.{field}")
    if not isinstance(ending.get("entry_bridge"), str):
        issues.append({"code": "required_text", "path": "ending.entry_bridge", "message": "必须填写字符串；同场收束允许空桥段。"})
    if ending_type and ending_type != "normal":
        issues.append({"code": "normal_ending_required", "path": "ending.type", "message": "初始生成只允许一个 normal 结局。"})
    issues.extend(_gen._fixed_narration_issues(ending, "ending", terminal=True))
    # 可独立计算的容量与结构问题同轮反馈；缺失输入由字段级安全检查跳过，不补造作者稿。
    if token_counter is not None:
        issues.extend(_gen._projected_prompt_field_issues(candidate, token_counter=token_counter, cast_names=cast_names,
            pending_state_index=pending_state_index))
    return issues


def _validate_node_enhancement(
    candidate: Mapping[str, Any], *, node_type: str,
    cast_names: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """Accept only explicit v2.2 fields for node enhancement instead of reverting new nodes to free-text goals."""
    from . import numeric_v2 as _gen

    issues: list[dict[str, str]] = []
    opening_scene = candidate.get("opening_scene")
    if not isinstance(opening_scene, str) or not opening_scene.strip():
        issues.append({"code": "required_text", "path": "opening_scene", "message": "必须填写非空文本。"})
    goals = candidate.get("ordered_goals")
    if not isinstance(goals, list) or not goals:
        issues.append({"code": "required_items", "path": "ordered_goals", "message": "必须是非空目标数组。"})
        goals = []
    if len(goals) > 6:
        issues.append({"code": "too_many_goals", "path": "ordered_goals", "message": "每幕最多六项目标。"})
    opening_goal_count = 0
    for index, raw in enumerate(goals):
        path = f"ordered_goals[{index}]"
        if not isinstance(raw, Mapping):
            issues.append({"code": "required_object", "path": path, "message": "目标必须是对象。"})
            continue
        owner = str(raw.get("owner") or "")
        if _gen._validate_goal_runtime_fields(
            raw,
            path,
            issues=issues,
        ) == "opening":
            opening_goal_count += 1
        delivery_type = str(raw.get("delivery_type") or "")
        evidence_mode = str(raw.get("evidence_mode") or "")
        if delivery_type not in _GOAL_DELIVERY_OUTPUTS:
            issues.append({"code": "goal_delivery_type_invalid", "path": f"{path}.delivery_type", "message": "目标交付类型无效。"})
        elif owner not in _gen._GOAL_DELIVERY_OWNERS[delivery_type]:
            issues.append({"code": "goal_delivery_owner_mismatch", "path": f"{path}.owner", "message": "目标主体与交付类型不匹配。"})
        if not isinstance(raw.get("description"), str) or not str(raw.get("description")).strip():
            issues.append({"code": "required_text", "path": f"{path}.description", "message": "必须填写非空文本。"})
        anchors = raw.get("anchors")
        if not isinstance(anchors, list):
            issues.append({"code": "required_array", "path": f"{path}.anchors", "message": "锚点必须是数组。"})
            anchors = []
        elif any(not isinstance(anchor, str) or not anchor.strip() for anchor in anchors):
            issues.append({"code": "goal_anchor_invalid", "path": f"{path}.anchors", "message": "锚点必须是非空文本。"})
        if evidence_mode == "exact" and not anchors:
            issues.append({"code": "exact_goal_anchors_required", "path": f"{path}.anchors", "message": "exact 目标必须提供字面锚点。"})
        elif evidence_mode == "semantic" and anchors:
            issues.append({"code": "semantic_goal_anchors_forbidden", "path": f"{path}.anchors", "message": "semantic 目标不能携带字面锚点。"})
        if delivery_type == "semantic_state" and evidence_mode != "semantic":
            issues.append({"code": "semantic_delivery_requires_semantic", "path": f"{path}.evidence_mode", "message": "semantic_state 必须使用 semantic。"})
        sources = raw.get("sources")
        if not isinstance(sources, list) or not sources:
            issues.append({"code": "goal_sources_invalid", "path": f"{path}.sources", "message": "目标必须提供来源引用。"})
        elif any(source not in _gen._GOAL_SOURCE_REFS or (source == "previous_goal" and index == 0) for source in sources):
            issues.append({"code": "goal_source_invalid", "path": f"{path}.sources", "message": "目标来源引用无效。"})
    if opening_goal_count > 1:
        issues.append({"code": "too_many_opening_goals", "path": "ordered_goals", "message": "每幕最多只能有一项 opening 目标。"})
    # Refinement retains branch-ending delivered-marker contracts; closed-input endings cannot execute ordinary turn goals.
    # Reject invalid candidates rather than silently deleting tasks or muting changes, never passing structural repairs off as completed plot.
    if node_type == "ending":
        ending_fields = {
            "owner": "environment", "delivery_type": "environment_fact",
            "evidence_mode": "semantic", "anchors": [], "sources": ["opening"],
            "timing": "opening", "dialogue_policy_after": "unchanged",
        }
        if (len(goals) != 1 or not isinstance(goals[0], Mapping)
                or any(goals[0].get(key) != value for key, value in ending_fields.items())):
            issues.append({
                "code": "ending_goal_contract_invalid", "path": "ordered_goals",
                "message": "结局只允许一项已由开场交付的环境事实目标，不能新增普通回合任务或切换发声状态。",
            })
    values = candidate.get("must_not_happen")
    if not isinstance(values, list):
        issues.append({"code": "required_items", "path": "must_not_happen", "message": "必须是文本数组。"})
    else:
        for index, value in enumerate(values):
            if not isinstance(value, str) or not value.strip():
                issues.append({"code": "required_text", "path": f"must_not_happen[{index}]", "message": "必须填写非空文本。"})
    for field in ("catgirl_situation", "transition_goal", "narrative_focus"):
        value = candidate.get(field)
        if not isinstance(value, str) or not value.strip():
            issues.append({"code": "required_text", "path": field, "message": "必须填写非空文本。"})
    _gen._validate_character_state_stage(
        candidate.get("character_state"),
        "character_state",
        issues=issues,
        expected_chapter_index=None,
        # start is the contract's first-act type without predecessors; other nodes still require continuity evidence.
        continuity_required=node_type != "start",
        cast_names=cast_names,
        ordered_goals=goals,
    )
    allowed = {"opening_scene", "narrative_focus", "ordered_goals", "must_not_happen", "character_state", "catgirl_situation", "transition_goal"}
    for field in sorted(set(candidate).difference(allowed)):
        issues.append({"code": "unexpected_field", "path": field, "message": "节点完善不允许返回该字段。"})
    return issues


def _fixed_narration_source_span(source: str, reference: object) -> tuple[int, int] | None:
    """Locate the exact author slice between two unique boundaries."""
    if (not isinstance(reference, dict) or set(reference) != {"start_after", "end_before"}
            or not all(isinstance(value, str) and (not value or source.count(value) == 1)
                       for value in reference.values())):
        return None
    start = source.index(reference["start_after"]) + len(reference["start_after"])
    end = source.index(reference["end_before"]) if reference["end_before"] else len(source)
    text = source[start:end]
    return (start, end) if end > start and text and text == text.strip() else None


def _marked_author_original_spans(source: str) -> tuple[tuple[int, int], ...]:
    spans = []
    for match in re.finditer(r"\[原文起\](.*?)\[原文止\]", source, flags=re.DOTALL):
        body = match[1]
        if body.strip():
            spans.append((match.start(1) + len(body) - len(body.lstrip()),
                          match.start(1) + len(body.rstrip())))
    if len(spans) != source.count("[原文起]") or len(spans) != source.count("[原文止]"):
        raise ValueError("author_original_markers_invalid")
    return tuple(spans)


_UNSUPPORTED_AUTHOR_TRIGGER = {
    "code": "author_passage_condition_unsupported",
    "message": "当前创作流程只能保证入幕原文。此处原文须等待指定条件，无法按要求原样交付，请调整创作要求。",
}
_CONDITIONAL_ORIGINAL = re.compile(
    r"(?:(?:支线\s*)?(?:首幕|结局|第\s*[0-9一二三四五六七八九十]+\s*幕)\s*[:：]?\s*)?"
    r"(?:(?:只有|仅在|等到|等|待|当|直到|须等|必须等|请等|在|于)\s*)?"
    r"(?:玩家|男主)[^，,。！？；;\n]{1,80}?"
    r"(?:(?:以后|之后|后|时)\s*[，,]?\s*(?:才(?:能|会)?|再|方可|方能)?|\s*[，,]?\s*(?:才(?:能|会)?|方可|方能))\s*"
    r"(?:(?:逐字|原样|完整)\s*)?(?:展示|播放|呈现|交付|公开|显示)(?:原文)?\s*[:：]?"
)


def _author_condition_is_explicit(source: str, span: tuple[int, int]) -> bool:
    """Only treat a direct instruction adjacent to the original as author timing."""
    from . import numeric_v2 as _gen
    marker_start = source.rfind("[原文起]", 0, span[0])
    marker_end = source.index("[原文止]", span[1]) + len("[原文止]")
    before = re.split(r"[。！？；;\n]|\[原文止\]", source[:marker_start])[-1]
    after = re.split(r"[。！？；;\n]|\[原文起\]", source[marker_end:], maxsplit=1)[0]
    return bool(_gen._CONDITIONAL_ORIGINAL.fullmatch(before.strip())
                or _gen._CONDITIONAL_ORIGINAL.fullmatch(after.strip().lstrip("，,").strip()))


def _require_entry_fixed_narrations(pieces: object, path: str) -> None:
    from . import numeric_v2 as _gen
    try:
        validate_branch_fixed_narrations(pieces, path)
    except NumericV2BranchError as error:
        raise _gen.NumericV2GenerationError("invalid_model_json", issues=[{
            **_gen._UNSUPPORTED_AUTHOR_TRIGGER, "path": error.details["path"],
        }]) from error


def _label_environment_state(candidate: Mapping[str, Any]) -> None:
    """Label an already supplied environment description without inventing state."""
    state = candidate.get("character_state")
    if isinstance(state, dict):
        text = state.get("environment_state")
        if isinstance(text, str) and text.strip() and not text.strip().startswith("环境"):
            state["environment_state"] = "环境：" + text.strip()


def _explicit_original_chapter(
    source: str, span: tuple[int, int], *, ending_chapter: int | None = None,
) -> tuple[int, bool] | None:
    """Recognize an adjacent chapter label, without assigning prose that mentions a chapter elsewhere."""
    marker_start = source.rfind("[原文起]", 0, span[0])
    match = re.search(
        r"(?:^|[。！？；;\n]|\[原文止\])\s*(?:请\s*)?(?:[在于]\s*)?(?:支线\s*)?"
        r"(首幕|结局|第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,2})\s*幕)"
        r"((?:\s*(?:开场|入幕|时|须|必须|需|要|请|也|逐字|原样|完整|[:：]))*)"
        r"\s*(?:(展示|播放|呈现|交付)\s*[:：]?)?\s*$",
        source[:marker_start],
    )
    if not match or not (match[4] or match[3].rstrip().endswith((":", "："))):
        return None
    chapter, number, instruction = match[1], match[2], match[3]
    if number is None:
        index = 1 if chapter == "首幕" else ending_chapter
    elif number.isascii():
        index = int(number)
    else:
        numbered_chapters = "一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六".split()
        index = numbered_chapters.index(number) + 1 if number in numbered_chapters else None
    return (index, "开场" in instruction or "入幕" in instruction) if index is not None else None


def _resolve_fixed_narration_sources(pieces: object, source: object, path: str) -> dict[int, tuple[int, int]]:
    """Resolve model references without changing the persisted fixed narration shape."""
    from . import numeric_v2 as _gen
    spans = {}
    if not isinstance(pieces, list):
        return spans
    for index, piece in enumerate(pieces):
        if not isinstance(piece, dict) or "text_source" not in piece:
            continue
        span = (_gen._fixed_narration_source_span(source, piece["text_source"])
                if isinstance(source, str) and "text" not in piece else None)
        if span is None:
            raise _gen.NumericV2GenerationError("invalid_model_json", issues=[{
                "code": "fixed_narration_source_invalid",
                "path": f"{path}[{index}].text_source",
                "message": "原文边界必须唯一、按顺序对应作者输入中的完整非空正文。",
            }])
        spans[index] = span
        piece["text"] = source[slice(*span)]
        del piece["text_source"]
    return spans


def _fixed_narration_echo_issues(
    scene: Mapping[str, Any], path: str, *, fields=("opening_scene", "entry_bridge"),
) -> list[dict[str, str]]:
    """Keep each entry original in its display field without removing author text."""
    pieces = scene.get("fixed_narrations")
    if not isinstance(pieces, list):
        return []
    originals = [piece["text"] for piece in pieces if isinstance(piece, Mapping)
                 and isinstance(piece.get("text"), str) and piece["text"]
                 and isinstance(piece.get("trigger"), Mapping) and piece["trigger"].get("type") == "entry"]
    return [
        {"code": "fixed_narration_echo_in_opening", "path": f"{path}.{field}",
         "message": "入幕原文由固定旁白展示，请从开场或入幕桥段删去重复原文，保留场景承接。"}
        for field in fields
        if isinstance(scene.get(field), str) and any(text in scene[field] for text in originals)
    ]


def _marked_branch_originals(direction: str) -> tuple[tuple[int, int], ...]:
    from . import numeric_v2 as _gen
    try:
        marked = _gen._marked_author_original_spans(direction)
    except ValueError as error:
        raise _gen.NumericV2GenerationError("invalid_author_original", issues=[{
            "code": "author_passages_invalid", "path": "author_intent.direction",
            "message": "作者原文须用成对的[原文起]和[原文止]标记，且正文不能为空。",
        }]) from error
    if any(_gen._author_condition_is_explicit(direction, span) for span in marked):
        raise _gen.NumericV2GenerationError("invalid_author_original", issues=[{
            **_gen._UNSUPPORTED_AUTHOR_TRIGGER, "path": "author_intent.direction",
        }])
    return marked


def _require_marked_branch_budget(direction, groups, *, token_counter):
    from . import numeric_v2 as _gen
    for spans in groups:
        try:
            validate_branch_original_budget([direction[start:end] for start, end in spans],
                                            "author_intent.direction", token_counter=token_counter)
        except NumericV2BranchError as error:
            raise _gen.NumericV2GenerationError("invalid_author_original", issues=[{
                "code": "author_passages_budget_exceeded", "path": error.details["path"],
                "message": f"同幕的作者原文合计 {error.details['tokens']} tokens，超过 {error.details['limit']} tokens 上限。",
            }]) from error


def _require_branch_originals(direction, marked, resolved, path, *, endpoint_pieces=()):
    from . import numeric_v2 as _gen
    endpoint_originals = Counter(
        piece["text"] for piece in endpoint_pieces
        if isinstance(piece, Mapping) and isinstance(piece.get("text"), str)
    )
    missing = Counter(direction[start:end] for start, end in marked if not resolved[start, end])
    uncovered = missing - endpoint_originals
    if uncovered or any(resolved[span] > 1 for span in marked):
        raise _gen.NumericV2GenerationError("invalid_model_json", issues=[{
            "code": "author_passages_missing" if uncovered else "author_passage_invalid",
            "path": path,
            "message": "每处标记原文须完整引用一次。",
        }])
