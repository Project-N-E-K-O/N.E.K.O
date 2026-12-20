"""Numeric v2 workflow suggestion filters, opening validator, and repair-context helpers."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Mapping
from .numeric_v2_actor_output import _normalized_comparison_text
from .numeric_v2_action_projection import normalize_player_action_projection
from .numeric_v2_context import scene_opening_text
from .numeric_v2_evaluator import OFFER_KIND_EXIT_MENTION_ONLY, PLAYER_ACTION_KIND_REQUESTED_MOVEMENT
from .numeric_v2_performance import mixed_performance_blocks
from .numeric_v2_runtime import current_visit_started_revision, _matches_evidence_anchor
from .numeric_v2_transition_text import is_placeholder_accept_input

from typing import Any
from .numeric_v2_evaluator import NumericV2MetricEvaluator, NumericV2TransitionOfferReview
from .numeric_v2_runtime import NumericV2Engine, NumericV2Runtime, ScriptSessionV2
from .numeric_v2_store import NumericV2StoredSession

def _review_denies_narration_only_offer(
    candidate: Mapping[str, Any],
    review: NumericV2TransitionOfferReview,
) -> bool:
    """Clear a narration-only offer flag only on the Guard's structured exit-mention code.

    The Guard reports ``offer_kind=exit_mention_only`` when its verified offer quote
    merely shows where the exit is and nobody invites the player. ``failure_reason``
    is diagnostic prose and is never parsed here: an absent or unknown kind keeps the
    offer flag (fail closed), and a quote the neko speaks in dialogue never clears.
    """
    from . import numeric_v2_workflow as _wf

    if (
        not review.offer_present
        or review.valid
        or review.body_violations
        or not review.offer_quote
        or review.offer_kind != OFFER_KIND_EXIT_MENTION_ONLY
    ):
        return False
    quote_sources = {
        str(block.get("type") or "")
        for block in _wf.performance_content_blocks(candidate)
        if review.offer_quote in str(block.get("text") or "")
    }
    return "narration" in quote_sources and "dialogue" not in quote_sources


def _review_mislabels_explicit_player_movement(
    review: NumericV2TransitionOfferReview,
) -> bool:
    """Clear a ``player_action`` veto only on the Guard's structured requested-movement code.

    The Guard reports ``player_action_kind=requested_movement`` when the sole
    player-side action it flagged is the movement the player explicitly asked for
    this turn. ``failure_reason`` is diagnostic prose and is never parsed here: an
    absent or unknown kind keeps the veto (fail closed).
    """

    if (
        review.offer_present
        or tuple(review.body_violations) != ("player_action",)
        or review.body_issues
    ):
        return False
    # Clear only contradiction where action is exactly this turn's request; infer no destination, create no act change, allow no extra action.
    return review.player_action_kind == PLAYER_ACTION_KIND_REQUESTED_MOVEMENT


def _player_action_projection_conflicts_with_review(
    review: NumericV2TransitionOfferReview,
    player_action_projection: Mapping[str, Any] | None,
) -> bool:
    """Identify structured conflicts where departed scenes are narrated back into the current act."""  # noqa: DOCSTRING_CJK

    if (
        review.offer_present
        or "player_action" not in review.body_violations
        or not set(review.body_violations).issubset({"player_action", "scene_boundary"})
        or not isinstance(player_action_projection, Mapping)
    ):
        return False
    projection = normalize_player_action_projection(player_action_projection)
    if not projection.get("player_left_current_scene"):
        return False
    return any(
        issue["code"] == "player_return_after_departure"
        for issue in review.body_issues
    )


def _safe_degrade_conflicting_scene_update(
    candidate: Mapping[str, Any],
    review: NumericV2TransitionOfferReview,
    player_action_projection: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Trim only scene updates Review locates as conflicts, retaining entire safe dialogue segments."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    if not _wf._player_action_projection_conflicts_with_review(review, player_action_projection):
        return None
    scene_update = str(candidate.get("scene_narration") or "")
    performance = str(candidate.get("performance") or "")
    # Require matching conflicts in this draft's standalone narration; never trim dialogue conflicts, other issues, or stale quotes.
    if not review.body_issues or not all(
        issue["code"] == "player_return_after_departure"
        and issue["field"] == "scene_update"
        and bool(issue["quote"].strip())
        and issue["quote"] in scene_update
        and issue["quote"] not in performance
        for issue in review.body_issues
    ):
        return None
    degraded = dict(candidate)
    degraded.pop("scene_narration", None)
    # scene_update is the sole rejected structure; same candidate's fact evidence may come from deleted narration and cannot still commit.
    degraded.pop("fact_candidates", None)
    degraded["transition_offered"] = False
    return degraded


def _safe_drop_invalid_scene_update(
    candidate: Mapping[str, Any],
    review: NumericV2TransitionOfferReview,
) -> dict[str, Any] | None:
    """Remove located conflicts existing only in optional narration, preserving approved dialogue."""  # noqa: DOCSTRING_CJK

    fixed_content_only = (
        review.body_violations == ("author_boundary",)
        and bool(review.body_issues) and bool(review.fixed_narration_triggers)
        and all(issue.get("code") == "fixed_narration_content" for issue in review.body_issues)
    )
    if (
        not review.scene_update_removal_safe
        or not review.body_violations
        or (not fixed_content_only
            and not set(review.body_violations).issubset({"player_action", "scene_boundary"}))
        or review.offer_present or review.missed_initiation
        or review.fact_candidates or review.approved_evaluator_fact_indexes
        or (review.fixed_narration_triggers and not fixed_content_only)
        or candidate.get("segments") or candidate.get("fixed_narrations")
    ):
        return None
    narration = str(candidate.get("scene_narration") or "")
    performance = str(candidate.get("performance") or "")
    if not narration.strip() or not performance.strip() or not review.body_issues:
        return None
    # Allow triggers proven by retained dialogue itself only; evidence solely in deleted narration, player input, or history uses original repair.
    # Do not reinterpret trigger semantics, undo valid actions, or treat trimming as display authorization.
    if fixed_content_only and any(
        not isinstance(claim.get("evidence"), str) or not claim["evidence"].strip()
        or claim["evidence"] not in performance
        for claim in review.fixed_narration_triggers
    ):
        return None
    # Even caller-constructed Review cannot supply trusted stale quotes or locations covering only part of a conflict.
    covered: set[str] = set()
    for issue in review.body_issues:
        quote = issue.get("quote")
        violations = issue.get("violations")
        if (
            issue.get("code") not in {"other", "player_return_after_departure", "fixed_narration_content"}
            or issue.get("field") != "scene_update"
            or not isinstance(quote, str) or not quote.strip()
            or quote not in narration or quote in performance
            or not isinstance(violations, (list, tuple)) or not violations
            or not set(violations).issubset(review.body_violations)
        ):
            return None
        covered.update(violations)
    if covered != set(review.body_violations):
        return None
    repaired = {**candidate, "transition_offered": False}
    repaired.pop("scene_narration", None)
    repaired.pop("fact_candidates", None)
    return repaired


def _safe_drop_invalid_offer(
    candidate: Mapping[str, Any],
    review: NumericV2TransitionOfferReview,
) -> dict[str, Any] | None:
    """Remove only standalone invalid trailing invitations, retaining approved narrative."""  # noqa: DOCSTRING_CJK

    if (
        not review.offer_present or review.valid or review.body_violations
        or review.missed_initiation or not review.unsafe_suggestion_indexes
        or review.fact_candidates or review.approved_evaluator_fact_indexes
        or review.fixed_narration_triggers
        or candidate.get("segments") or candidate.get("scene_narration")
        or candidate.get("fixed_narrations")
    ):
        return None
    text = str(candidate.get("performance") or "").rstrip()
    quote = review.offer_quote.strip()
    blocks = mixed_performance_blocks(text)
    if (
        not quote or not text.endswith(quote) or text.count(quote) != 1
        or not blocks or blocks[-1].get("type") != "dialogue"
        or blocks[-1].get("text") != quote
        or not any(block.get("type") == "dialogue" for block in blocks[:-1])
    ):
        return None
    repaired = {**candidate, "performance": text[:-len(quote)].rstrip(), "transition_offered": False}
    # With Review enabled, unconfirmed Actor candidates are already rejected; trimming must not preserve them as a bypass.
    repaired.pop("fact_candidates", None)
    return repaired


def _suggestion_has_unproven_result_claim(suggestion: str, visible_text: str) -> bool:
    """Identify recommendations with explicit result markers and short assertions absent from current visible narrative."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    blocks = mixed_performance_blocks(suggestion)
    if [block.get("type") for block in blocks] not in (["dialogue"], ["action", "dialogue"]):
        return False
    # Optional gestures must not decide whether a spoken result claim is checked.
    # Reuse the existing limited filter; do not invent a broader truth classifier.
    dialogue = str(blocks[-1].get("text") or "").strip()
    # Questions request information rather than asserting known results; let model review decide overreach.
    if any(marker in dialogue for marker in ("？", "?", "吗", "什么", "怎么", "是否", "有没有")):
        return False
    normalized_visible = _normalized_comparison_text(visible_text)
    if not normalized_visible:
        return False
    for marker in _wf._SUGGESTION_RESULT_CLAIM_MARKERS:
        marker_index = dialogue.find(marker)
        if marker_index < 0:
            continue
        # Take short windows around marker, requiring the entire fragment to appear in current visible content;
        # this blocks '读数显示蘑菇村' (reading shows Mushroom Village), without rejecting '让我看看读数' (let me see the reading).
        claim_window = dialogue[marker_index: marker_index + len(marker) + 6]
        if _normalized_comparison_text(claim_window) not in normalized_visible:
            return True
    return False


def _prefilter_suggestion_candidates(
    candidate: Mapping[str, Any],
) -> tuple[dict[str, Any], int, tuple[str, ...]]:
    """Remove provably future-result recommendations before model review without changing narrative/transition fields."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    result = dict(candidate)
    suggestions = candidate.get("suggested_inputs")
    if not isinstance(suggestions, list) or not suggestions:
        return result, 0, ()
    visible_text = "\n".join(
        str(block.get("text") or "")
        for block in _wf.performance_content_blocks(candidate)
        if str(block.get("text") or "").strip()
    )
    kept: list[str] = []
    reasons: list[str] = []
    for suggestion in suggestions:
        text = str(suggestion or "").strip()
        if is_placeholder_accept_input(text):
            reasons.append("placeholder_accept_input")
            continue
        if text and _wf._suggestion_has_unproven_result_claim(text, visible_text):
            reasons.append("unproven_result_claim")
            continue
        kept.append(suggestion)
    removed = len(suggestions) - len(kept)
    if removed:
        result["suggested_inputs"] = kept
        _wf.trace_event(
            "suggestions.filtered_deterministic",
            removed=removed,
            reasons=reasons,
            before=suggestions,
            after=kept,
        )
    return result, removed, tuple(reasons)


def _drop_completed_action_suggestions(
    suggestions: list[str], engine: NumericV2Engine, session: ScriptSessionV2,
) -> list[str]:
    """Use declared evidence anchors for explicit redo actions in the current visit."""
    visit_start = current_visit_started_revision(session)
    anchors = []
    for requirement in engine.nodes[session.current_node_id].get("completion_contract", {}).get("all", ()):
        key = requirement.get("key")
        fact = session.story_state["facts"].get(key)
        anchor = engine.fact_contract.get(key, {}).get("evidence_anchor")
        if (anchor and fact and fact["visibility"] == "public" and fact["value"] == requirement["equals"]
                and fact["updated_revision"] >= visit_start):
            anchors.append(anchor)
    if not anchors:
        return suggestions
    return [text for text in suggestions if not any(
        block["type"] == "action" and re.match(r"^(?:我)?(?:重新|再做一遍|再执行一次|再一次)", block["text"])
        and any(_matches_evidence_anchor(anchor, block["text"]) for anchor in anchors)
        for block in mixed_performance_blocks(text)
    )]


def _drop_undelivered_display_suggestions(
    candidate: Mapping[str, Any], review: NumericV2TransitionOfferReview, *, node_id: str,
) -> tuple[dict[str, Any], int]:
    """Settle display dependencies by actual delivery; clear pre-generated recommendations when new originals appear this turn."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    result = dict(candidate)
    if candidate.get("segments"):
        return result, 0
    new_display = any(
        item.get("node_id") == node_id and item.get("position") == "after"
        for item in candidate.get("fixed_narrations", [])
    )
    if not review.display_dependent_suggestions and not new_display:
        return result, 0
    delivered = {
        item["id"] for item in candidate.get("fixed_narrations", [])
        if item.get("node_id") == node_id
    }
    blocked = {
        item["text"] for item in review.display_dependent_suggestions
        if not set(item["requires"]).issubset(delivered)
    }
    before = candidate.get("suggested_inputs", [])
    # Bind original text, not old index: invalid recommendations may have been deleted or accept buttons inserted; never restore removed recommendations.
    # Text inserted after review cannot allow pre-generated recommendation; empty is acceptable, without extra calls or invented buttons.
    result["suggested_inputs"] = [
        text for text in before
        if not new_display and text not in blocked
    ]
    removed = len(before) - len(result["suggested_inputs"])
    _wf.trace_event("suggestions.display_dependencies_resolved", delivered_ids=sorted(delivered),
                post_display_only=new_display, removed=removed)
    return result, removed


def _drop_reported_unsafe_suggestions(
    candidate: Mapping[str, Any],
    unsafe_indexes: tuple[int, ...],
    *,
    review: NumericV2TransitionOfferReview | None = None,
) -> tuple[dict[str, Any], int]:
    """Keep approved originals only when the complete batch has no rejection; never change narrative."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    result = dict(candidate)
    suggestions = candidate.get("suggested_inputs")
    if not isinstance(suggestions, list):
        return result, 0
    if review is not None and review.approved_suggestion_texts is not None and not unsafe_indexes:
        # A live mixed verdict missed one shared premature premise. Explicit allows do not relax batch rejection.
        # Dependencies are provisional: final insertion settlement still removes undelivered pieces.
        allowed = set(review.approved_suggestion_texts) | {
            item["text"] for item in review.display_dependent_suggestions
        }
        result["suggested_inputs"] = [text for text in suggestions if text in allowed]
    elif review is not None or unsafe_indexes:
        # Legacy omission is not approval. Do not guess shared premises or generate replacement buttons.
        result["suggested_inputs"] = []
    else:
        return result, 0
    removed = len(suggestions) - len(result["suggested_inputs"])
    _wf.trace_event("suggestions.filtered", reported_indexes=unsafe_indexes,
                reason="explicit_approval" if review is not None and review.approved_suggestion_texts is not None and not unsafe_indexes else "unsafe_batch",
                before=suggestions, after=result["suggested_inputs"])
    return result, removed




async def _review_with_deadline(
    evaluator: NumericV2MetricEvaluator, **review_kwargs: Any,
) -> NumericV2TransitionOfferReview:
    """Bound packing and model review by the same existing deadline."""
    from . import numeric_v2_workflow as _wf
    timeout = min(_wf.NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS,
                  float(review_kwargs.get("timeout_seconds", _wf.NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS)))
    try:
        async with asyncio.timeout(timeout):
            return await evaluator.validate_transition_offer(**review_kwargs)
    except TimeoutError as exc:
        raise _wf.NumericV2EvaluatorError("numeric_v2_transition_judge_timeout") from exc


async def generate_validated_opening(
    *,
    engine: NumericV2Engine,
    config_manager: Any,
    session_id: str,
    catgirl_binding: Mapping[str, Any],
    actor_budget_profile: str,
) -> dict[str, Any]:
    """Generate public opening; temporary opening boundaries require review before creating Session."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf


    _wf.trace_event("opening.context", session_id=session_id, story_id=engine.story_id,
                package_hash=engine.compiled.package_hash, package_revision=engine.story["meta"]["revision"],
                actor_budget_profile=actor_budget_profile)
    actor = _wf.NumericV2Actor(
        config_manager,
        catgirl_name=str(catgirl_binding.get("catgirl_name") or ""),
        character_id=str(catgirl_binding.get("character_id") or ""),
    )
    # Read the card and its persona supplements under the same lifecycle lock so a
    # concurrent rename cannot move the memory directory between the two reads.
    # Release before any model request can start.
    async with _wf.character_config_mutation_lock:
        opening_profile = actor._character_profile()
    opening_options = await _wf.aload_theater_module_options()
    opening = await actor.generate_opening(
        engine=engine,
        actor_budget_profile=actor_budget_profile,
        # Opening waits for Actor narrative once; leave recommendation completion to later turns, avoiding another serial model wait before performance starts.
        allow_suggestion_fill=False,
        character_profile=opening_profile,
    )
    _wf.trace_event("opening.candidate", attempt=1, performance=opening)
    start_node = engine.nodes[str(engine.story["start_node_id"])]
    opening_boundaries = start_node["story_beat"].get("opening_only_boundaries")
    if not opening_boundaries:
        _wf.trace_event("opening.ready", performance=opening)
        return dict(opening)

    if not opening_options.get("review"):
        # Review module disabled: deliver Actor opening directly without model review/rewrite.
        _wf.trace_event("review.skipped", phase="opening")
        return dict(opening)
    evaluator = _wf.NumericV2MetricEvaluator(config_manager)
    for attempt in range(2):
        review_session = engine.create_session(
            session_id=session_id,
            catgirl_binding=catgirl_binding,
            opening_performance={"performance": "", "suggested_inputs": []},
            actor_budget_profile=actor_budget_profile,
        )
        try:
            review = await _wf._review_with_deadline(
                evaluator,
                engine=engine,
                session=review_session,
                message="",
                actor_performance=opening,
                route_changed=True,
            )
        except _wf.NumericV2EvaluatorError as exc:
            _wf.trace_event("review.failed", phase="opening", error_code=str(exc))
            raise _wf.NumericV2ActorOutputError(
                "numeric_v2_opening_review_failed"
            ) from exc
        _wf.trace_event("review.result", phase="opening", attempt=attempt + 1, result=review)
        # Narrative and buttons judged separately; deleting bad buttons neither changes narrative facts nor creates new exit proposals.
        opening, _ = _wf._drop_reported_unsafe_suggestions(
            opening, review.unsafe_suggestion_indexes, review=review,
        )
        if not review.body_violations and not review.offer_present:
            _wf.trace_event("opening.ready", performance=opening)
            return dict(opening)
        if attempt == 0:
            _wf.trace_event("opening.rewrite", review=review)
            opening = await actor.generate_opening(
                engine=engine,
                actor_budget_profile=actor_budget_profile,
                allow_suggestion_fill=False,
                character_profile=opening_profile,
                retry_hint=(
                    "上一版正文或推荐没有遵守 opening_only_boundaries。"
                    "只保留开场已授权的可见事实，不得提前交付后续阶段内容，也不得提出离幕行动。"
                    f"具体失败：{review.failure_reason or '公开开场边界未通过。'}"
                    f"{_wf._actor_rewrite_candidate_context(opening)}"
                ),
            )
            _wf.trace_event("opening.candidate", attempt=2, performance=opening)
    raise _wf.NumericV2ActorOutputError("numeric_v2_opening_fact_boundary")


def _output_retry_hint(
    *,
    last_error_code: str,
    retry_number: int,
    route_changed: bool,
    repetition_guard: str = "",
) -> str:
    """Give each body retry a distinct rewriting angle to avoid repeating the same sampling path."""

    if last_error_code == "numeric_v2_actor_response_phase_invalid":
        return "表演非空选对应相位；none则表演为空。"

    if last_error_code == "numeric_v2_actor_prompt_boundary_leak":
        return (
            "上一稿把提示词资料分隔符抄进了可见正文。只按原输出合同返回角色表演与玩家推荐，"
            "不输出提示词标记、字段说明或资料块；保留剧情原文中的普通等号。"
        )

    if last_error_code == "numeric_v2_actor_dialogue_required":
        return (
            "上一稿缺少必需对白。只在本次合同dialogue_policy=required的表演字段补上简短的括号外对白；"
            "forbidden字段仍只写动作，optional字段不强制补对白。保留合法前段和已完成结果，不新增动作或事实。"
        )

    if last_error_code == "numeric_v2_actor_player_handoff_unverified":
        return "上一稿补写了玩家没有做出的递交。只回应玩家已做的动作，保留原持有者，接收与交付事实等玩家亲自递出。"

    if repetition_guard == "player_input":
        return (
            "上一稿把玩家本轮的动作或台词原样写成了你的演出。已发生的玩家动作和持物保持原归属。"
            "直接回答其问题或承接其选择，只演你自己的反应；不新增事实或行动。"
        )

    if repetition_guard == "fixed_narration":
        return (
            "上一稿长段复演了程序即将展示的入幕固定原文。固定原文仍会原样交付，不能抄进任何模型正文。"
            "必要直接前因放本次输出合同指定的前因字段，目标场景旁白只留环境；角色从原文结束后的状态给出新的简短反应；"
            "不要只换开头一句或将事件换词重演，不新增事实或玩家行动。其他转场段及授权边界保持。"
        )

    if route_changed:
        if "repeated" in last_error_code:
            repeated_field = {
                "transition_target": "target_performance",
                "transition_source": "source_performance",
                "earlier_session": "source_performance",
                "transition_target_narration": "target_scene_narration（复制了其它幕的整段开场）",
                "transition_bridge_narration": "bridge_scene_narration（复制了另一条转场的整段桥段）",
            }.get(repetition_guard, "本轮正文")
            return (
                f"这是正式换场重试。重复位置：{repeated_field}。只改写命中的重复正文，"
                "核对已提交历史与本轮目标开场，保留未命中段的有效内容和既有授权、发声边界。"
                "来源角色没有新的回应或动作时，source_performance 可为空字符串；"
                "需要交付的 NPC 答复仍留在来源旁白。"
                "不得为了改写新增动作、事实或桥段变化，也不重演已经完成的内容。"
            )
        # Retries retain real authorization, supporting acceptance, proactive departure, and natural ending without inventing invitations.
        if retry_number == 1:
            return (
                "这是正式换场重试。请先用全新的简短来源回应承接玩家本轮实际授权的行动，"
                "再写新的过渡桥段；只用各段发声策略允许的表现，不要复用上一幕或上一版的来源正文和收尾。"
            )
        if retry_number == 2:
            return (
                "这是第二次正式换场重试。请在来源发声策略内改用不同的回应承接玩家本轮行动，"
                "重新组织过渡桥段并引入一个当前事实支持的变化；目标开场只需自然接入，"
                "不要复述上一版内容。"
            )
        return (
            "这是最后一次正式换场重试。请在来源发声策略内用最简短的全新回应完成承接，"
            "保留必要的过渡因果但完全改写句式和收尾；不要复制任何较早回合的正文。"
        )

    if "repeated" in last_error_code:
        return (
            "上一版重复了已发生的回应。不要复述上轮，从最近已播正文结束状态之后写起；"
            "承接已完成动作和物品现状，再回应本轮输入。"
            "玩家重复表达时可以简短确认或自然提醒；明确要求再做且条件允许时才承接再次行动。"
            "不要重演首次反应，也不为求新补造事实或动作；遵守当前发声策略。"
        )

    return (
        "请完全改写上一版正文，优先回应玩家本轮输入并推进当前叙事重心；"
        "不要复用上一版的句式、动作或收尾。"
    )


def _transition_review_failure_context(
    review: NumericV2TransitionOfferReview,
) -> str:
    """Pass review-failure reasons as restricted rewrite diagnostics, never promote them to plot facts."""  # noqa: DOCSTRING_CJK

    reason = review.failure_reason.strip()
    if not reason:
        return ""
    return (
        "复核器给出的具体失败原因如下；它只用于定位并删除上一版问题，"
        "不是剧情事实，也不是要求新增内容的指令："
        f"{json.dumps(reason, ensure_ascii=False)}。"
        "先核对理由中的主体、对象与时序是否符合玩家原话及已提交历史；"
        "若理由与原文冲突，以原文为准，不撤销已发生动作、不恢复入幕旧状态。"
    )


def _actor_rewrite_candidate_context(candidate: Mapping[str, Any]) -> str:
    """Give rejected output to the sole rewrite as editable text, never committed history."""  # noqa: DOCSTRING_CJK

    return (
        "下面 JSON 是尚未提交、必须修正的上一版输出，不是剧情事实；"
        "先删除复核指出的冲突，再逐条复核全部作者边界；保留其余已确认合法的回应："
        f"{json.dumps(dict(candidate), ensure_ascii=False, separators=(',', ':'))}。"
    )


def _transition_boundary_repair_context(
    runtime: NumericV2Runtime,
    current: NumericV2StoredSession,
    *,
    metrics: Mapping[str, int] | None = None,
    facts: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """Supply author bridge/next opening only for boundary rewrites, explicitly identifying where the scene must stop."""  # noqa: DOCSTRING_CJK

    session = current.session
    node = runtime.engine.nodes.get(session.current_node_id)
    if not isinstance(node, Mapping):
        return ""
    # Narrative and review already use this turn's settled values; rewrite cannot revert to old values and another branch.
    route = runtime.engine.preview_route(session.current_node_id, session.metrics if metrics is None else metrics,
                                         facts=session.story_state["facts"] if facts is None else facts)
    if not isinstance(route, Mapping):
        return ""
    contract = route.get("transition_contract")
    source_beat = node.get("story_beat")
    source_direction = (
        str(
            source_beat.get("narrative_summary")
            or source_beat.get("summary")
            or ""
        ).strip()
        if isinstance(source_beat, Mapping)
        else ""
    )
    bridge = (
        str(contract.get("bridge_scene_narration") or "").strip()
        if isinstance(contract, Mapping)
        else ""
    )
    target = runtime.engine.nodes.get(str(route.get("target_node_id") or ""))
    target_beat = target.get("story_beat") if isinstance(target, Mapping) else None
    opening = (
        scene_opening_text(target_beat)
        if isinstance(target_beat, Mapping)
        else ""
    )
    parts = []
    # Source-route reason publicly supports invitation; target opening is an execution boundary, not a prohibition on proposing.
    direction = str(contract.get("reason") or "").strip() if isinstance(contract, Mapping) else ""
    if direction:
        parts.append(f"当前可提出但尚未执行的后续安排：{direction[:900]}")
    if source_direction:
        parts.append(
            "仍可在当前幕交付的作者方向："
            f"{source_direction[:900]}"
        )
    if bridge:
        parts.append(f"本轮获准转场才可播放的作者桥段：{bridge[:600]}")
    if opening:
        parts.append(f"正式换幕后才成立的下一幕开场：{opening[:600]}")
    if not parts:
        return ""
    return (
        "以下内容用于区分当前幕可交付结果与正式换幕边界。"
        "保留玩家本轮已经实施的合法当前幕行动及其获准结果；删除提前播放的桥段或目标幕独有结果。"
        "此处仅定义场景边界，不覆盖本轮玩家所有权和作者事实的修复要求。"
        "桥段与下一幕开场只定义停止边界，不能把其独有结果写成已发生；"
        "仍可依据来源路线理由提出未来安排。改写只修冲突，不把正确邀请换成另一去向或追加任务；"
        "保持当前可用安排的时间、地点与阶段，保留玩家接受或暂缓的选择。"
        + " ".join(parts)
    )
