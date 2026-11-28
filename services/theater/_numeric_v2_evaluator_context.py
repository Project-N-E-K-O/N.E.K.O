"""Numeric v2 evaluator context, evidence packing, quote helpers, and metric awards."""

from __future__ import annotations

from typing import TYPE_CHECKING
import re
from typing import Mapping
from . import numeric_v2_options
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    project_contract_boundaries,
    current_entry_fixed_narrations,
    current_scene_records,
    entry_bridge_segment,
    performance_history_records,
    pending_transition_performance,
    pending_transition_record,
    recorded_transition_offer,
    render_prompt_context,
    prompt_data_block,
)
from .llm_context import truncate_prompt_value
from .numeric_v2_performance import content_blocks, performance_content_blocks
from .numeric_v2_transition_text import is_placeholder_accept_input
from .numeric_v2_runtime import (
    NumericV2RuntimeError,
    _normalize_actor_fact_candidates,
    validate_fact_candidates,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Sequence
    from .numeric_v2_runtime import NumericV2Engine, ScriptSessionV2

def _actor_fact_boundaries(
    beat: Mapping[str, Any],
    *,
    include_opening_only: bool = False,
) -> list[str]:
    """Fully project author boundaries for public-output review without goals/internal state."""  # noqa: DOCSTRING_CJK

    return list(project_contract_boundaries(
        beat,
        include_opening_only=include_opening_only,
        explicit_prohibitions=True,
    ))


def _scene_delivery_plan(beat: Mapping[str, Any]) -> dict[str, Any]:
    """Project author permissions and responsibilities without declaring progress or output fields."""
    return {
        "allowed_behaviors": (beat.get("acting_contract") or {}).get("allowed_behaviors") or [],
        "goals": [{"id": goal["id"], "owner": goal["owner"], "description": goal["description"],
                   "source_ids": (goal.get("delivery") or {}).get("source_ids", [])}
                  for goal in beat.get("goals") or []],
    }


_COMPLETION_EVIDENCE_RULE = (
    "先按原句判定事件，再核对description全部条件；subject/action/object/result只是主张。"
    "玩家请求只证明请求及明确选择范围，不证明对方交付或自己体验。"
    "目标只要求提出条款或形成约定时，说清条款或各方就同一事项同意即为交付，无须执行未来约定；"
    "请求不代替角色同意，能力说明、反问、条件未满足的意向不自动成立约定。"
    "目标要求实际交付、执行或完整体验时，须原文证明对应动作及全部结果；预告、答应、准备、开始、初步观察或局部示例不证明完成。"
    "按最新原文核对剩余体验，不能用历史片段和本轮离场声明补齐。"
    "否定和时点按所修饰动作判断；展示内容称事件未发生，不否定已经展示。"
    "玩家动作、选择、主观理解或反馈须玩家原话；角色复述或评价、在场及展示不能代替。"
    "客观展示须角色或环境实际交付，玩家动作不证明未交付的外部结果。"
)


def _pending_completion_facts(
    engine: NumericV2Engine,
    session: ScriptSessionV2,
) -> list[dict[str, Any]]:
    """Project unmet completion and public route targets; the legacy name does not make routes mandatory."""
    from . import numeric_v2_evaluator as _ev
    cast = _ev._cast_for_session(engine, session)
    committed = session.story_state.get("facts")
    if not isinstance(committed, Mapping):
        committed = {}
    pending: list[dict[str, Any]] = []
    for requirement in engine.scene_fact_targets(session.current_node_id):
        key = requirement["key"]
        current = committed.get(key)
        if (isinstance(current, Mapping) and type(current.get("value")) is type(requirement["value"])
                and current.get("value") == requirement["value"]):
            continue
        definition = engine.fact_contract.get(key)
        if not isinstance(definition, Mapping):
            continue
        pending.append({
            **requirement,
            "description": cast.text(str(definition.get("description") or "")),
            **({"evidence_anchor": definition["evidence_anchor"]}
               if "evidence_anchor" in definition else {}),
        })
    return pending


def _actor_completion_fact_candidates(
    engine: NumericV2Engine,
    actor_performance: Mapping[str, Any],
    pending: list[dict[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Freeze candidates eligible for this draft's review; verifiable originals alone do not establish semantic approval."""  # noqa: DOCSTRING_CJK

    raw = actor_performance.get("fact_candidates")
    if not pending or not isinstance(raw, list) or len(raw) > 16:
        return ()
    # Different exits may use different values of one key. Never let the last
    # route overwrite another, or let Python's False == 0 select a target.
    targets: dict[str, list[Any]] = {}
    for target in pending:
        targets.setdefault(target["key"], []).append(target["value"])
    visible = "\n".join(str(actor_performance.get(field) or "").strip()
                        for field in ("scene_narration", "performance"))
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("key"), str):
            continue
        key = item["key"]
        if key not in targets or key in seen or not any(
            type(item.get("value")) is type(value) and item.get("value") == value for value in targets[key]
        ):
            continue
        try:
            normalized = _normalize_actor_fact_candidates(
                [item], fact_contract=engine.fact_contract, allowed_keys=set(targets),
            )
            validate_fact_candidates(normalized, fact_contract={"facts": engine.fact_contract},
                                     evidence_sources={"actor_performance": visible})
        except NumericV2RuntimeError:
            continue
        candidates.append(dict(item))
        seen.add(key)
        if len(candidates) == 4:
            break
    return tuple(candidates)




def _completion_body_issue_diagnostics(
    actor_performance: Mapping[str, Any], actor_fact_candidates: Sequence[Mapping[str, Any]], *,
    completion_fact_review_only: bool, route_changed: bool, transition_outcome: Any,
) -> bool:
    """Locate actual body candidates without expanding narrow checks to invitations or transitions."""

    return bool(
        completion_fact_review_only and actor_fact_candidates and not route_changed
        and transition_outcome is None
        and any(str(actor_performance.get(field) or "").strip()
                for field in ("performance", "scene_narration"))
    )


def _band_label(definition: Mapping[str, Any], value: int) -> str:
    for band in definition.get("bands") or []:
        if int(band["min"]) <= value <= int(band["max"]):
            return str(band["label"])
    return ""


def _context_content(
    performance: Mapping[str, Any], *, include_all_segments: bool = False,
) -> list[dict[str, str]]:
    """Project current-scene facts; cross-scene records retain player-visible new-scene openings only."""  # noqa: DOCSTRING_CJK

    segments = performance.get("segments")
    if include_all_segments:
        blocks = performance_content_blocks(performance)
    elif isinstance(segments, list):
        # The first two transition segments belong to old-scene response and movement. The next scene's
        # Evaluator needs target_opening only, avoiding counting the full transition again in the current scene.
        target_opening = next(
            (
                segment
                for segment in segments
                if isinstance(segment, Mapping) and segment.get("phase") == "target_opening"
            ),
            None,
        )
        if target_opening is not None:
            blocks = content_blocks(target_opening)
        else:
            # Support legacy Sessions without phase, preserving the original player-visible order.
            blocks = performance_content_blocks(performance)
    else:
        blocks = performance_content_blocks(performance)

    return [
        {
            # Numeric v2 performance allows only current-catgirl speech; type=dialogue uniquely identifies its speaker,
            # so omit repeated speaker_id from history blocks to preserve more complete original evidence in long scenes.
            "type": block["type"],
            "text": block["text"],
        }
        for block in blocks
    ]


def _current_scene_context(session: ScriptSessionV2) -> list[dict[str, Any]]:
    """Keep evidence since the latest current-node entry, preventing old-goal reuse on loops."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_evaluator as _ev

    if session.node_turn_count > 0 and not session.performance_history:
        return []
    if not session.performance_history:
        opening = session.opening_performance
        return [{
            "revision": 0,
            "phase": "opening",
            "player_input": "",
            "content": _ev._context_content(opening),
        }]

    current_node_id = str(session.current_node_id)
    # Share Actor's current-node backtracking boundaries so Evaluator cannot assess transition attitudes from different history.
    visit_records, entered_current_node = current_scene_records(session)

    result: list[dict[str, Any]] = []
    if not entered_current_node:
        opening = session.opening_performance
        result.append({
            "revision": 0,
            "phase": "opening",
            "player_input": "",
            "content": _ev._context_content(opening),
        })
    for record in reversed(visit_records):
        entered_from_other_node = (
            str(record.get("to_node_id") or "") == current_node_id
            and str(record.get("from_node_id") or "") != current_node_id
        )
        projected_record = {
            # Transition-triggering input belongs to the old scene, never another already-performed player action in the new scene.
            "phase": "scene_entry" if entered_from_other_node else "turn",
            "player_input": "" if entered_from_other_node else str(record.get("input_text") or ""),
            "content": _ev._context_content(record),
        }
        if entered_from_other_node and (bridge := entry_bridge_segment(record)) is not None:
            if bridge_content := _ev._context_content(bridge):
                projected_record["entry_bridge"] = bridge_content
        revision = record.get("revision")
        if isinstance(revision, int) and not isinstance(revision, bool):
            projected_record["revision"] = revision
        result.append(projected_record)
    return result


def _fact_scene_context(session: ScriptSessionV2) -> list[dict[str, Any]]:
    """Keep complete performed fields, including action punctuation, for verbatim fact evidence."""
    from . import numeric_v2_evaluator as _ev
    originals: dict[int, list[str]] = {}
    for row in performance_history_records(session):
        if row["source"] == "performance" and row["current_visit"]:
            originals.setdefault(row["revision"], []).append(row["text"])
    context = _ev._current_scene_context(session)
    for row in context:
        if "content" not in row:
            continue
        visible = {block["text"] for block in row["content"]}
        missing = [text for text in originals.get(row.get("revision"), []) if text not in visible]
        if missing:
            row["fact_originals"] = missing
    return context


def _committed_completion_evidence(
    engine: NumericV2Engine,
    session: ScriptSessionV2 | None,
    scene_context: list[dict[str, Any]] | None = None,
    history_evidence: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Bind retained originals from the current visit so previously missed results can be registered."""
    from . import numeric_v2_evaluator as _ev

    if session is None:
        return {}, ()
    originals = _ev._fact_scene_context(session)
    # 先验证当前快照完整，不能因扩大历史范围而绕过最新记录缺失或 revision 错误。
    if not originals or type(originals[-1].get("revision")) is not int or originals[-1]["revision"] != session.revision:
        return {}, ()
    # Pending already compares both JSON type and target value. A stored false
    # (or another typed value) must not hide history needed to prove its update.
    keys = list(dict.fromkeys(item["key"] for item in _ev._pending_completion_facts(engine, session)
                              if engine.fact_contract[item["key"]].get("evidence_source") != "player_input"))
    if not keys:
        return {}, ()
    eligible: dict[int, dict[str, Any]] = {}
    for row in originals:
        revision, phase = row.get("revision"), row.get("phase")
        if type(revision) is not int or not 0 <= revision <= session.revision:
            continue
        if phase == "opening" and revision != 0:
            continue
        if phase == "scene_entry":
            # 展示兼容旧无分段记录；完成证据必须取该次入幕唯一的实际目标段。
            records = [record for record in session.performance_history if record.get("revision") == revision]
            segments = records[0].get("segments") if len(records) == 1 else None
            if not isinstance(segments, list) or sum(
                isinstance(segment, Mapping) and segment.get("phase") == "target_opening"
                for segment in segments
            ) != 1:
                continue
        if phase in {"turn", "opening", "scene_entry"}:
            eligible[revision] = row
    refs, texts = [], []
    context = originals if scene_context is None else scene_context
    original_units = performance_history_records(session)
    raw_by_revision: dict[int, set[str]] = {}
    for item in original_units:
        if item["source"] == "performance" and item["current_visit"]:
            raw_by_revision.setdefault(item["revision"], set()).add(item["text"])
    for index, row in enumerate(context):
        if type(row.get("revision")) is int and row == eligible.get(row["revision"]) and "content" in row:
            raw_texts = raw_by_revision.get(row["revision"], set())
            for block_index, block in enumerate(row["content"]):
                if block["text"] in raw_texts:
                    refs.append(f"scene_context[{index}].content[{block_index}].text")
                    texts.append(block["text"])
            for original_index, text in enumerate(row.get("fact_originals", ())):
                refs.append(f"scene_context[{index}].fact_originals[{original_index}]")
                texts.append(text)
    for index, row in enumerate(history_evidence):
        # 检索仅提供完整已演原文；玩家旧输入、旧访问、来源回应和桥段不具有新幕资格。
        if (row.get("current_visit") is True and row.get("source") == "performance"
                and type(row.get("revision")) is int and row["revision"] in eligible and row.get("text")
                and row in original_units):
            refs.append(f"history_evidence[{index}].text")
            texts.append(row["text"])
    if not texts:
        return {}, ()
    return {
        "source": "actor_performance", "content_refs": refs, "allowed_keys": keys,
    }, tuple(texts)


def _unrecorded_player_route_values(engine: NumericV2Engine, session: ScriptSessionV2) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for target in engine.scene_fact_targets(session.current_node_id):
        key, value = target["key"], target["value"]
        if ("route_id" in target and isinstance(value, str) and value.strip()
                and key not in session.story_state["facts"]
                and engine.fact_contract[key].get("evidence_source") != "performance"):
            values.setdefault(key, set()).add(value)
    return values


def _latest_committed_player_route_inputs(
    engine: NumericV2Engine, session: ScriptSessionV2, message: str,
) -> dict[str, tuple[int, str]]:
    """Bind a possible recovery to the latest relevant player input of this visit."""
    from . import numeric_v2_evaluator as _ev
    values = _ev._unrecorded_player_route_values(engine, session)
    if not values:
        return {}
    records, _ = current_scene_records(session)
    originals = [
        (row["revision"], row["input_text"]) for row in records
        if row.get("from_node_id") == row.get("to_node_id") == session.current_node_id
        and type(row.get("revision")) is int and 0 < row["revision"] <= session.revision
        and isinstance(row.get("input_text"), str) and row["input_text"].strip()
        and row.get("input_source") not in {"reinvite", "accept_invitation"}
    ]
    recovery = {}
    for key, options in values.items():
        # A new route mention belongs to this turn's normal evaluation. A newer
        # ambiguous mention also prevents falling back to an older selection.
        if any(value in message for value in options):
            continue
        for revision, text in originals:
            matches = {value for value in options if value in text}
            if matches:
                if len(matches) == 1:
                    recovery[key] = (revision, text)
                break
    return recovery


def _committed_player_route_evidence(
    engine: NumericV2Engine, session: ScriptSessionV2, retained_inputs: Sequence[tuple[int, str]],
    *, message: str = "",
) -> dict[str, tuple[str, ...]]:
    """Intersect current-visit originals with complete player inputs retained in a specific request."""
    from . import numeric_v2_evaluator as _ev
    return {key: (original[1],) for key, original in
            _ev._latest_committed_player_route_inputs(engine, session, message).items() if original in retained_inputs}


def _bind_committed_completion_evidence(
    engine: NumericV2Engine, session: ScriptSessionV2, data: dict[str, Any],
) -> tuple[str, ...]:
    """Rebind provenance after packing to reference only complete originals retained in this request."""
    from . import numeric_v2_evaluator as _ev

    metadata, texts = _ev._committed_completion_evidence(
        engine, session, data.get("scene_context", []), data.get("history_evidence", ()),
    )
    if metadata:
        data["committed_fact_evidence"] = metadata
    else:
        data.pop("committed_fact_evidence", None)
    return texts


def _committed_quotes_visible(candidate: Mapping[str, Any], texts: Sequence[str]) -> bool:
    """Require each historical quote to match one complete source without concatenating records."""

    evidence = candidate.get("evidence")
    if not isinstance(evidence, (list, tuple)):
        return False
    return all(
        isinstance(item.get("quote"), str) and bool(item["quote"].strip())
        and any(item["quote"] in text for text in texts)
        for item in evidence
        if isinstance(item, Mapping) and item.get("source") == "actor_performance"
    )


_DEFERRED_HISTORICAL_ACTION_RE = re.compile(
    r"(?P<only>就|只)?等(?:你|我|[他她](?:们)?|大家)(?:回来|到场)(?:后)?(?P<later>再)?"
    r"(?P<action>[\u3400-\u9fff]{2,12}?)(?:了)?(?=[，。！？；,.!?;）”\n]|$)"
)


def _historical_quote_defers_completion(candidate: Mapping[str, Any], description: str) -> bool:
    """Recognize a clearly deferred action explicitly required as an actual result."""
    from . import numeric_v2_evaluator as _ev

    if candidate.get("value") is not True:
        return False
    quotes = [item["quote"] for item in candidate["evidence"]
              if isinstance(item, Mapping) and item.get("source") == "actor_performance"]
    for quote in quotes:
        for deferred in _ev._DEFERRED_HISTORICAL_ACTION_RE.finditer(quote):
            if not (deferred["only"] or deferred["later"]):
                continue
            action = deferred["action"]
            completed = tuple(prefix + action for prefix in ("已", "已经", "实际"))
            if any(term in description for term in completed) and not any(
                term in original for term in completed for original in quotes
            ):
                return True
    return False


def _fact_evidence_units(text: str) -> list[str]:
    """Number contiguous original sentences without dropping qualifiers or trailing quotation marks."""

    units: list[str] = []
    start = index = 0
    while index < len(text):
        if text[index] not in "。！？!?\n":
            index += 1
            continue
        index += 1
        while index < len(text) and text[index] in '。！？!?\n”’"」』）)':
            index += 1
        if unit := text[start:index].strip():
            units.append(unit)
        start = index
    if unit := text[start:].strip():
        units.append(unit)
    return units


def _pack_fact_evidence_refs(
    data: dict[str, Any], texts: Sequence[str], *, human_prefix: str,
    system_tokens: int, max_tokens: int,
) -> dict[str, dict[str, str]]:
    """Add reference IDs within the remaining budget without evicting originals or widening authority."""
    from . import numeric_v2_evaluator as _ev

    data.pop("fact_evidence_refs", None)
    bank: dict[str, dict[str, str]] = {}
    groups = [("p", "player_input", str(data.get("player_input") or ""), "player_input", None)]
    refs = data.get("committed_fact_evidence", {}).get("content_refs", ())
    locations: dict[str, dict[str, Any]] = {}

    def revision(index: int) -> int:
        match = re.fullmatch(r"(scene_context|history_evidence)\[(\d+)\]\.(?:content\[\d+\]\.text|fact_originals\[\d+\]|text)", refs[index])
        return int(data[match[1]][int(match[2])].get("revision", -1)) if match else -1

    # 优先当前输入和最近已提交来源；每组只引用本次确实发送的完整块。
    groups.extend((f"h{index}.", "actor_performance", texts[index], refs[index], revision(index))
                  for index in sorted(range(len(texts)), key=revision, reverse=True))
    for prefix, source, text, path, source_revision in groups:
        additions = {f"{prefix}{index}": {"source": source, "quote": quote}
                     for index, quote in enumerate(_ev._fact_evidence_units(text))}
        if not additions:
            continue
        location = {"path": path, "ids": list(additions),
                    **({"revision": source_revision} if source_revision is not None else {})}
        data["fact_evidence_refs"] = {**locations, prefix: location}
        size = system_tokens + _ev.count_tokens(human_prefix + render_prompt_context(data))
        if size <= max_tokens:
            bank.update(additions)
            locations[prefix] = location
    if bank:
        data["fact_evidence_refs"] = locations
    else:
        data.pop("fact_evidence_refs", None)
    return bank


def _decode_fact_evidence_refs(
    candidate: Any, references: Mapping[str, Mapping[str, str]],
) -> Any:
    """Expand only references issued in this request before normal provenance and typed-value checks."""

    if not isinstance(candidate, Mapping) or not isinstance(candidate.get("evidence"), list):
        return candidate
    evidence = []
    for item in candidate["evidence"]:
        if isinstance(item, Mapping) and "ref" in item:
            if (set(item) != {"ref"} or not isinstance(item["ref"], str)
                    or item["ref"] not in references):
                raise NumericV2RuntimeError("story_fact_candidate_evidence_unverifiable")
            original = references[item["ref"]]
            if (set(original) != {"source", "quote"}
                    or original["source"] not in {"player_input", "actor_performance"}):
                raise NumericV2RuntimeError("story_fact_candidate_evidence_unverifiable")
            evidence.append(dict(original))
        else:
            evidence.append(item)
    return {**candidate, "evidence": evidence}


def _deduplicate_packed_history_evidence(
    data: dict[str, Any], evidence: Sequence[Mapping[str, Any]], *,
    deduplicate_performance_blocks: bool = False,
) -> None:
    """Keep source evidence unless the same revision, source and full text survive in the packed history."""
    from . import numeric_v2_evaluator as _ev

    retained = set()
    retained_bridges = set()
    retained_performance_blocks = {}
    retained_offer_blocks = []
    pending = data.get("pending_transition")
    # Historical completion can still need a raw quote spanning action and dialogue.
    offer_revision = (pending.get("origin_revision") if isinstance(pending, Mapping)
                      and pending.get("content_ref_final_line") and not data.get("committed_fact_evidence") else None)
    for record in data.get("scene_context", []):
        revision = record.get("revision")
        if type(revision) is not int:
            continue
        retained.add((revision, "player_input", record.get("player_input", "")))
        content = record.get("content", [])
        retained.update((revision, "performance", block["text"]) for block in content)
        retained_bridges.update((revision, block["text"]) for block in record.get("entry_bridge", ()))
        if revision == offer_revision and record.get("phase") == "turn":
            retained_offer_blocks = content
        if deduplicate_performance_blocks and content:
            retained_performance_blocks[revision] = content

    def repeated_performance(row: Mapping[str, Any]) -> bool:
        if row.get("current_visit") is not True or row.get("source") != "performance":
            return False
        revision = row.get("revision")
        blocks = retained_performance_blocks.get(revision, [])
        if not blocks and (revision != offer_revision or not retained_offer_blocks):
            return False
        original = _ev._context_content({"performance": row.get("text")})
        return (len(original) > 1 and any(
            original == blocks[index:index + len(original)] for index in range(len(blocks))
        )) or (bool(retained_offer_blocks) and revision == offer_revision and original == retained_offer_blocks)

    remaining = [
        row for row in evidence
        if (row.get("current_visit") is not True
            or (row.get("revision"), row.get("source"), row.get("text")) not in retained)
        and (row.get("current_entry_bridge") is not True
             or (row.get("revision"), row.get("text")) not in retained_bridges)
        and not repeated_performance(row)
    ]
    if remaining:
        data["history_evidence"] = remaining
    else:
        data.pop("history_evidence", None)


def _expand_packed_history_evidence(
    data: Mapping[str, Any], evidence: Sequence[Mapping[str, Any]], *,
    select: Callable[
        [Sequence[Mapping[str, Any]], Callable[[Sequence[Mapping[str, Any]]], bool]],
        Sequence[Mapping[str, Any]],
    ],
    system_sizes: Mapping[bool, int],
    human_prefix: str, max_tokens: int,
    bind_completion: Callable[[dict[str, Any]], Any] | None = None,
    partitioned: bool = False,
    deduplicate_performance_blocks: bool = False,
) -> list[Mapping[str, Any]]:
    """Supplement complete sources only inside the already fitted request's spare capacity."""
    from . import numeric_v2_evaluator as _ev

    def within_prompt(candidate: Sequence[Mapping[str, Any]]) -> bool:
        # 基线已完成裁剪及引用替换；只在浅副本上更换附件，不能再挤掉旧历史或合同。
        trial = dict(data)
        _ev._deduplicate_packed_history_evidence(
            trial, candidate, deduplicate_performance_blocks=deduplicate_performance_blocks,
        )
        if bind_completion is not None:
            # 补装来源的引用元数据同样计入原总预算，不能在最后一次装箱后额外追加。
            bind_completion(trial)
        # 近期原文可使附件为空；恢复旧证据规则时选对应完整 System 的本次既有计量。
        human = human_prefix + (render_prompt_context(trial) if partitioned else
                                prompt_data_block("小剧场审核数据", trial))
        return system_sizes[bool(trial.get("history_evidence"))] + _ev.count_tokens(human) <= max_tokens

    # Context 核验本 Session 的完整种子，沿原排名至多试装 12 次；失败试装不修改基线。
    return list(select(evidence, within_prompt))


def _number_public_destinations(data: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Label public originals on a rendering copy, keeping provenance inputs untouched."""
    rendered, originals = dict(data), []

    def numbered(block: Mapping[str, Any]) -> dict[str, Any]:
        result = dict(block)
        text = block.get("text")
        if isinstance(text, str) and text.strip():
            result["public_destination_index"] = len(originals)
            originals.append(text)
        return result

    if "scene_context" in data:
        rendered["scene_context"] = [
            {**record, **{field: [numbered(block) for block in record[field]]
                         for field in ("content", "entry_bridge") if field in record}}
            for record in data["scene_context"]]
    if "history_evidence" in data:
        rendered["history_evidence"] = [
            numbered(row) if row.get("source") == "performance" and (
                row.get("current_visit") is True or row.get("current_entry_bridge") is True) else row
            for row in data["history_evidence"]]
    return rendered, originals


def _has_public_transition_quote(
    quote: Any, session: ScriptSessionV2 | None, *,
    public_destination_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> bool:
    """Require an initiation quote from this scene visit's actual performance; author previews and current input are not public evidence."""
    from . import numeric_v2_evaluator as _ev
    if not isinstance(quote, str) or not quote.strip() or session is None:
        return False
    # Retrieval originals include parenthesized actions while history validates action/dialogue blocks; align both with one parser.
    # Single blocks permit verbatim excerpts; multiple blocks must be consecutive and individually equal within one current-visit record, never cross-record spliced or negation-stripped.
    quoted_blocks = [(block["type"], block["text"]) for block in content_blocks({"performance": quote})]
    records = (_ev._current_scene_context(session) if public_destination_evidence is None
               else public_destination_evidence)
    for record in records:
        # The entrance bridge and opening are separate public originals; an
        # authorization quote must never splice them or include the old response.
        for field in ("entry_bridge", "content"):
            blocks = [(block["type"], block["text"]) for block in record.get(field, ())]
            if any(quote.strip() in text for _, text in blocks):
                return True
            if quoted_blocks and any(blocks[start:start + len(quoted_blocks)] == quoted_blocks
                                     for start in range(len(blocks))):
                return True
    return False


def _wrong_exit_offer_quote(
    quote: Any, message: str, session: ScriptSessionV2 | None,
    recent_ledger_events: Sequence[Mapping[str, Any]],
    public_destination_evidence: Sequence[Mapping[str, Any]] | None,
) -> str:
    """Return a repair-only quote for a reply to the latest unlatched public proposal."""
    from . import numeric_v2_evaluator as _ev

    if (session is None or session.transition_offered or not public_destination_evidence
            or not _ev._has_public_transition_quote(
                quote, session, public_destination_evidence=public_destination_evidence)
            or pending_transition_record(session, ledger_events=recent_ledger_events, include_withdrawn=True)):
        return ""
    records, _ = current_scene_records(session)
    if not records:
        return ""
    latest = records[0]
    if (latest.get("revision") != session.revision
            or latest.get("from_node_id") != session.current_node_id
            or message.strip() not in (latest.get("suggested_inputs") or ())):
        return ""
    quote = quote.strip()
    return quote if any(
        block["type"] == "dialogue" and (
            quote == block["text"] or quote in _ev._fact_evidence_units(block["text"])
        )
        for block in performance_content_blocks(latest)
    ) else ""


def _entry_invitation_quote(engine: NumericV2Engine, session: ScriptSessionV2, message: str) -> str:
    """Read an exact authored offer from this visit's committed entry for an exact acceptance."""
    source = engine.nodes[session.current_node_id]
    if session.status != "active" or session.transition_offered or len(source.get("route_gates", ())) != 1:
        return ""
    route = engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    if route is None:
        return ""
    target = engine.nodes[route["target_node_id"]]
    contract = route.get("transition_contract") or {}
    offer = contract.get("fallback_offer")
    if (
        target.get("type") == "ending" or target.get("terminal") is True or contract.get("silent_choice")
        or not isinstance(offer, str) or not offer.strip()
        or not message or message != contract.get("accept_input") or is_placeholder_accept_input(message)
    ):
        return ""
    records, entered = current_scene_records(session)
    if not entered and (session.current_node_id != engine.story["start_node_id"] or len(records) != session.revision):
        # An older opening is not the entry of a later visit with a missing boundary.
        return ""
    return offer if any(offer in text for text in current_entry_fixed_narrations(session)) else ""


def _reference_ngrams(text: Any) -> set[str]:
    """Extract verbatim-checkable fragments of at least three characters for conservative delayed-invitation references."""  # noqa: DOCSTRING_CJK

    if not isinstance(text, str):
        return set()
    result: set[str] = set()
    for unit in re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE):
        for size in range(3, min(len(unit), 12) + 1):
            result.update(unit[start:start + size] for start in range(len(unit) - size + 1))
    return result


def _adds_unconfirmed_prerequisite(message: str, offer: str) -> bool:
    """Keep an explicit first action and its completion condition in this scene."""
    from . import numeric_v2_evaluator as _ev

    if not offer:
        return False
    speech = re.sub(r"^\s*(?:(?:（[^）]*）|\([^)]*\))\s*)+", "", message).strip()
    deferred = re.search(
        r"(?:^|[，,。；;])\s*等(?:到)?([^，,。；;！？!?\n]{1,24}(?:完(?:成|了)?|结束|妥当|确认无误|(?:收|做|核对|办)好)"
        r"[^，,。；;！？!?\n]{0,8}?)(?:[，,]\s*(?:我们|咱们|咱俩|你|我)?(?:就|才|再)|再|才)",
        speech,
    )
    if deferred is not None and deferred[1] not in offer:
        return True
    first = re.match(r"^(?:那就|那|还是|要不)?(?:我们|咱们|咱俩|你|我)?先([^，,。；;！？!?\n]+)[，,。；;]",
                     speech)
    if first is None:
        return False
    remainder = speech[first.end():]
    if not re.match(r"[^。；;！？!?\n]{0,28}(?:完(?:成|了)?|结束|妥当)[^。；;！？!?\n]{0,12}(?:才|再)", remainder):
        return False
    action = first[1].rstrip("吧啊。 ").strip()
    return bool(action and action not in offer and not (_ev._reference_ngrams(action) & _ev._reference_ngrams(offer)))


_GENERIC_STALE_REPLY_NGRAMS = _reference_ngrams(
    "好的 可以 没问题 我们 你们 一起 现在 继续 开始 看看 怎么样 要不要 "
    "行吧 好吧 放心 交给我 你去吧 我来吧 就这样"
)


def _stale_invitation_reference(
    message: str,
    session: ScriptSessionV2,
    invitation: Mapping[str, Any],
) -> str:
    """Old invitations require exact distinctive location/action references; fragments repeated in the latest turn do not count."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_evaluator as _ev

    exact_offer = recorded_transition_offer(invitation)
    invitation_text = exact_offer or "\n".join(
        str(invitation.get(key) or "").strip()
        for key in ("scene_narration", "performance")
        if str(invitation.get(key) or "").strip()
    )
    invitation_suggestions = invitation.get("suggested_inputs")
    if not exact_offer and isinstance(invitation_suggestions, list):
        invitation_text += "\n" + "\n".join(
            str(item).strip()
            for item in invitation_suggestions
            if isinstance(item, str) and item.strip()
        )

    visit_records, _ = current_scene_records(session)
    latest = visit_records[0] if visit_records else None
    latest_text = ""
    if isinstance(latest, Mapping) and latest is not invitation:
        latest_text = "\n".join(
            str(latest.get(key) or "").strip()
            for key in ("input_text", "scene_narration", "performance")
            if str(latest.get(key) or "").strip()
        )

    invitation_terms = (
        _ev._reference_ngrams(invitation_text)
        - _ev._reference_ngrams(latest_text)
        - _ev._GENERIC_STALE_REPLY_NGRAMS
    )
    matches = _ev._reference_ngrams(message) & invitation_terms
    return max(matches, key=lambda item: (len(item), item), default="")


def _selected_latest_suggestion_references_invitation(
    message: str,
    session: ScriptSessionV2,
    invitation: Mapping[str, Any],
) -> bool:
    """Latest buttons restating old invitations may remain bound to those originals."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_evaluator as _ev

    visit_records, _ = current_scene_records(session)
    latest = visit_records[0] if visit_records else None
    if not isinstance(latest, Mapping) or latest.get("revision") != session.revision:
        return False
    suggestions = latest.get("suggested_inputs")
    if not isinstance(suggestions, list) or message.strip() not in {
        item.strip() for item in suggestions if isinstance(item, str) and item.strip()
    }:
        return False

    invitation_text = recorded_transition_offer(invitation) or "\n".join(
        str(invitation.get(key) or "").strip()
        for key in ("scene_narration", "performance")
        if str(invitation.get(key) or "").strip()
    )
    latest_text = "\n".join(
        str(latest.get(key) or "").strip()
        for key in ("scene_narration", "performance")
        if str(latest.get(key) or "").strip()
    )
    invitation_terms = _ev._reference_ngrams(invitation_text) - _ev._GENERIC_STALE_REPLY_NGRAMS
    # Buttons count as acceptance evidence only if latest narrative actually repeats the invitation's distinctive location/action.
    return bool(invitation_terms & _ev._reference_ngrams(latest_text))


def _compact_transition_fact(record: Mapping[str, Any]) -> dict[str, Any]:
    """Retain short indexes for every visible turn in transition review, preserving early causes in long scenes."""  # noqa: DOCSTRING_CJK

    content = record.get("content")
    visible_text = " ".join(
        str(block.get("text") or "").strip()
        for block in content or []
        if isinstance(block, Mapping) and str(block.get("text") or "").strip()
    )
    compact: dict[str, Any] = {
        "player_input": truncate_prompt_value(
            str(record.get("player_input") or ""),
            max_tokens=64,
        ),
        "visible_response": truncate_prompt_value(
            visible_text,
            max_tokens=96,
        ),
    }
    # Indexes are excerpts, not independent factual judgments; preserve longer context so trailing negation cannot become action authorization.
    # Explicitly flag very long truncated originals, forbidding reviewers from interpreting missing portions as never happened.
    if compact["player_input"] != str(record.get("player_input") or "") or compact["visible_response"] != visible_text:
        compact["excerpt_only"] = True
    revision = record.get("revision")
    if isinstance(revision, int) and not isinstance(revision, bool):
        compact["revision"] = revision
    return compact


def _cast_for_session(
    engine: NumericV2Engine,
    session: ScriptSessionV2,
) -> NumericV2CastProjection:
    """Generate character projections from current Session identity solely for prompt redaction."""  # noqa: DOCSTRING_CJK

    return NumericV2CastProjection.from_story(
        engine.story,
        player_name=str(session.catgirl_binding.get("player_address") or "你"),
        catgirl_name=str(session.catgirl_binding.get("catgirl_name") or "当前角色"),
    )


def _transition_preview_for_evaluator(
    engine: NumericV2Engine,
    cast: NumericV2CastProjection,
    session: ScriptSessionV2,
) -> dict[str, Any]:
    """Provide ordinary transition background/ending requirements; Runtime still routes and ends."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_evaluator as _ev

    route = engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    if route is None:
        labels = engine.first_unlock_route_labels(session.current_node_id)
        return {"status": "conditions_blocked", **({"first_unlock_route_labels": labels} if labels else {})}
    target = engine.nodes[str(route["target_node_id"])]
    beat = target.get("story_beat") if isinstance(target, Mapping) else {}
    blocker = engine.route_departure_blocker(
        session, route, condition_narrations_enabled=numeric_v2_options.MODEL_REVIEWS_ENABLED,
    )
    preview = {
        "status": blocker or "eligible",
        "transition_offered": session.transition_offered,
        "target_chapter_title": cast.text(str(target.get("chapter") or "")),
        # Evaluate the invitation's executable entry action, not the dramatic
        # consequences already written into the target opening. Actor uses the
        # same movement contract; neither projection proves public knowledge.
        "entry_movement": cast.text(str((route.get("transition_contract") or {}).get("bridge_scene_narration") or ""))
        if target.get("type") != "ending" and target.get("terminal") is not True else "",
        "transition_direction": cast.text(str((route.get("transition_contract") or {}).get("reason") or "")),
    }
    if route["transition_contract"].get("advance_on_completion") is True:
        preview["advance_on_completion"] = True
    if target.get("type") == "ending" or target.get("terminal") is True:
        # Only ending candidates need full source causality/ending requirements; target material remains plans, never historical evidence.
        source_beat = engine.nodes[session.current_node_id]["story_beat"]
        source_boundaries = _ev._actor_fact_boundaries(source_beat)
        # Source entry restrictions expired; target-ending entry restrictions remain effective now.
        ending_boundaries = _ev._actor_fact_boundaries(beat or {}, include_opening_only=True)
        declared_in_both = set(source_beat.get("content_boundaries") or ()).intersection(
            (beat or {}).get("content_boundaries") or (),
        )
        # Stage-specific or explicitly prohibited copies must keep their own labels.
        shared_content_boundaries = [
            item for item in source_boundaries if item in declared_in_both and item in ending_boundaries
        ]
        preview["natural_ending_context"] = cast.value({
            # Match current-scene/Actor direction priority so old summaries cannot override full plot.
            "source_direction": source_beat.get("narrative_summary") or source_beat.get("summary") or source_beat.get("transition_goal") or "",
            "source_boundaries": [item for item in source_boundaries if item not in shared_content_boundaries],
            "ending_direction": (beat or {}).get("narrative_summary") or (beat or {}).get("summary") or (beat or {}).get("transition_goal") or "",
            "ending_boundaries": [item for item in ending_boundaries if item not in shared_content_boundaries],
            **({"shared_content_boundaries": shared_content_boundaries} if shared_content_boundaries else {}),
        })
    return preview


def _pending_transition_for_evaluator(
    session: ScriptSessionV2,
    *,
    recent_ledger_events: tuple[Mapping[str, Any], ...] = (),
) -> str:
    """Share the Actor's offer provenance; only public body text can become the next turn's acceptance target."""
    from . import numeric_v2_evaluator as _ev

    return pending_transition_performance(session,
        max_tokens=_ev.NUMERIC_V2_EVALUATOR_FIELD_MAX_TOKENS,
        ledger_events=recent_ledger_events, include_withdrawn=True)


def _pending_transition_suggestions_for_evaluator(record: Mapping[str, Any] | None) -> list[str]:
    """Keep suggestions tied to the original offer record instead of substituting later chat buttons."""
    from . import numeric_v2_evaluator as _ev

    suggestions = record.get("suggested_inputs") if record is not None else None
    if not isinstance(suggestions, list):
        return []
    return [truncate_prompt_value(item, max_tokens=_ev.NUMERIC_V2_EVALUATOR_PLAYER_INPUT_MAX_TOKENS)
        for item in suggestions if isinstance(item, str) and item.strip()][:3]


def _metric_strength_delta(limit: int, strength: str) -> int:
    """Deterministically map finite intensity enums into author per-turn clamps."""  # noqa: DOCSTRING_CJK

    normalized_limit = max(1, int(limit))
    if strength == "weak":
        return 1
    if strength == "normal":
        return max(1, (normalized_limit + 2) // 3)
    if strength == "strong":
        return max(1, (normalized_limit * 2 + 2) // 3)
    return normalized_limit


def _metric_awards(
    engine: NumericV2Engine,
    ledger_events: tuple[Mapping[str, Any], ...],
) -> list[dict[str, Any]]:
    """Restore committed Ledger metric changes/originals to stable rule IDs for event comparison."""  # noqa: DOCSTRING_CJK

    awards: list[dict[str, Any]] = []
    for event in ledger_events:
        revision = event.get("result_revision")
        input_text = str(event.get("input_text") or "").strip()
        for change in event.get("metric_changes") or []:
            if not isinstance(change, Mapping):
                continue
            metric_id = str(change.get("metric_id") or "")
            definition = engine.metric_schema.get(metric_id)
            delta = change.get("delta")
            criterion = str(change.get("criterion") or "")
            if (
                not isinstance(definition, Mapping)
                or isinstance(delta, bool)
                or not isinstance(delta, int)
                or delta == 0
            ):
                continue
            direction = "increase" if delta > 0 else "decrease"
            try:
                criterion_index = list(definition[f"{direction}_criteria"]).index(criterion)
            except (KeyError, ValueError):
                continue
            awards.append({
                "revision": revision,
                "metric_id": metric_id,
                "criterion_id": f"{metric_id}.{direction}.{criterion_index + 1}",
                "delta": delta,
                "input_text": input_text,
            })
    return awards


def _recent_metric_awards(
    engine: NumericV2Engine,
    ledger_events: tuple[Mapping[str, Any], ...],
) -> list[dict[str, Any]]:
    """Retain the latest rewarded event verbatim; new events may earn consecutive rewards under the same criterion."""
    from . import numeric_v2_evaluator as _ev

    # Do not forget old events after four idle-chat turns or provide criterion_ids without semantic content.
    # Identical wording for different objects/times may indicate new events; compare against current performance rather than rejecting by string equality.
    return _ev._metric_awards(engine, ledger_events)[-8:]


def _pack_metric_awards(
    awards: Sequence[Mapping[str, Any]], scene_context: Sequence[Mapping[str, Any]],
    history_evidence: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Send one scored input per revision, reusing exact input in retained full turns."""

    retained = {(row["revision"], row["text"]): f"history_evidence[{index}].text"
                for index, row in enumerate(history_evidence)
                if row.get("source") == "player_input" and type(row.get("revision")) is int}
    retained.update({(row["revision"], row.get("player_input")): f"scene_context[{index}].player_input"
                     for index, row in enumerate(scene_context) if type(row.get("revision")) is int})
    grouped: dict[tuple[Any, str], dict[str, Any]] = {}
    for award in awards:
        key = (award["revision"], award["input_text"])
        if key not in grouped:
            input_ref = retained.get(key)
            grouped[key] = {"revision": key[0], "changes": [], **(
                {"input_ref": input_ref} if input_ref else {"input_text": key[1]}
            )}
        grouped[key]["changes"].append({key: award[key] for key in ("metric_id", "criterion_id", "delta")})
    return list(grouped.values())


def _smallest_fitting_cut(limit: int, fits: Callable[[int], bool]) -> int:
    """Return the first cut in ``0..limit`` whose packed prompt fits, else ``limit``.

    This replaces trying cuts 0, 1, 2, ... in order, which re-serialised and
    re-tokenised the whole payload once per removed history record (O(N^2)).
    Every caller's cut only removes, or compacts into a shorter index entry,
    whole leading JSON list items. Compact JSON puts the punctuation between
    items into its own pre-tokens, so dropping an item removes its tokens
    without re-merging the rest; the packed count therefore never grows as the
    cut advances and the binary search picks the same cut as the linear scan
    with O(log N) tokenizations. ``limit`` is returned unevaluated when nothing
    smaller fits, exactly where the linear scan also stopped.
    """

    if limit <= 0 or fits(0):
        return 0
    low, high = 1, limit
    while low < high:
        middle = (low + high) // 2
        if fits(middle):
            high = middle
        else:
            low = middle + 1
    return low
