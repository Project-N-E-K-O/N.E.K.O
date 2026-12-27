"""Numeric v2 workflow transition/invitation recovery, actor retries, and program delivery helpers."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
import re
from typing import Mapping
from .numeric_v2_action_projection import normalize_player_action_projection
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    current_scene_records,
    pending_transition_record,
    silent_exit_allowed as _silent_exit_allowed,
)
from .numeric_v2_fixed_narration import has_pending_entry, required_pending
from .numeric_v2_performance import (
    mixed_performance_blocks,
    performance_fingerprint,
    transition_source_dialogue_policy,
    valid_mixed_performance_policy,
)
from .numeric_v2_runtime import TurnRequestV2, current_visit_started_revision, _matches_evidence_anchor
from .numeric_v2_transition_text import is_explicit_transition_deferral, is_placeholder_accept_input

from typing import Any
from .numeric_v2_actor import NumericV2Actor
from .numeric_v2_evaluator import (
    NumericV2EvaluationResult,
    NumericV2MetricEvaluator,
    NumericV2TransitionOfferReview,
)
from .numeric_v2_runtime import NumericV2Engine, NumericV2Runtime, ScriptSessionV2, TurnOutcomeV2
from .numeric_v2_store import NumericV2StoredSession

def _add_elapsed_ms(
    diagnostics: dict[str, Any],
    phase: str,
    started_at: float,
) -> None:
    """Accumulate stage duration; record whole-turn wall time separately."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    elapsed_ms = round((_wf.time.monotonic() - started_at) * 1000, 3)
    timings = diagnostics["timings_ms"]
    timings[phase] = round(float(timings.get(phase, 0.0)) + elapsed_ms, 3)




_TERMINAL_TASK_CUE = re.compile(
    r"(?:请你|请把|务必|记得|别忘了|等你)[^。！？\n]{1,40}"
    r"|(?:^|[。！？；：:\n“‘「])\s*"
    r"(?:(?:你们?|现在|今天|今晚|明天|明[早晚]|稍后|待会儿|接下来)\s*){0,2}把[^。！？\n]{1,40}"
)


def _has_terminal_request_cue(text: str, *, include_task_cues: bool) -> bool:
    # These cues schedule a semantic check. They do not distinguish an instruction from a description.
    from . import numeric_v2_workflow as _wf
    return "？" in text or "?" in text or (include_task_cues and _wf._TERMINAL_TASK_CUE.search(text) is not None)


def _transition_repair_draft(
    performance: Mapping[str, Any], *, draft_provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project the three committed-format segments back to editable Actor fields."""
    parts = {part["phase"]: part for part in performance["segments"]}
    draft = {
        "source_scene_narration": str(parts["source_response"].get("scene_narration") or ""),
        "source_performance": str(parts["source_response"].get("performance") or ""),
        "bridge_scene_narration": str(parts["transition_bridge"].get("scene_narration") or ""),
        "target_scene_narration": str(parts["target_opening"].get("scene_narration") or ""),
        "target_performance": str(parts["target_opening"].get("performance") or ""),
        "suggested_inputs": deepcopy(performance.get("suggested_inputs") or []),
    }
    if (isinstance(draft_provenance, Mapping)
            and draft_provenance.get("body_fingerprint") == performance_fingerprint(performance)):
        fields = draft_provenance.get("entry_fields")
        if (isinstance(fields, Mapping) and set(fields) == {"target_scene_narration", "target_entry_trigger"}
                and all(isinstance(value, str) for value in fields.values())
                and "\n".join(fields[key] for key in ("target_scene_narration", "target_entry_trigger")
                              if fields[key]) == draft["target_scene_narration"]):
            draft.update(fields)
    return draft


def _terminal_new_question_markers(
    *,
    engine: NumericV2Engine,
    outcome: TurnOutcomeV2,
    performance: Mapping[str, Any],
    include_task_cues: bool = False,
) -> tuple[str, ...]:
    """Select possible next-turn requests for the narrow terminal check."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    target_id = str(outcome.ledger_event.get("to_node_id") or "")
    target = engine.nodes.get(target_id)
    if not isinstance(target, Mapping) or not (
        target.get("type") == "ending" or target.get("terminal") is True
    ):
        return ()
    for block in _wf.performance_content_blocks(performance):
        text = str(block.get("text") or "")
        if _wf._has_terminal_request_cue(text, include_task_cues=include_task_cues):
            return ("terminal_new_question",)
    return ()


def _actor_fact_evidence_text(performance: Mapping[str, Any]) -> str:
    """Extract final visible narrative for verbatim citation checks of Actor fact candidates."""  # noqa: DOCSTRING_CJK

    segments = performance.get("segments")
    if isinstance(segments, list):
        return "\n".join(
            str(segment.get(field) or "").strip()
            for segment in segments
            if isinstance(segment, Mapping)
            for field in ("scene_narration", "performance")
            if str(segment.get(field) or "").strip()
        )
    return "\n".join(
        str(performance.get(field) or "").strip()
        for field in ("scene_narration", "performance")
        if str(performance.get(field) or "").strip()
    )


def _recover_actor_fact_quote_format(candidate: Mapping[str, Any], performance: Mapping[str, Any]) -> Mapping[str, Any]:
    """Recover one current raw field only when its visible characters match uniquely."""
    from . import numeric_v2_workflow as _wf

    quote = candidate.get("evidence_quote")
    if (not isinstance(quote, str) or not quote.strip() or isinstance(performance.get("segments"), list)
            or quote.strip() in _wf._actor_fact_evidence_text(performance)):
        return candidate
    quoted_blocks = mixed_performance_blocks(quote)
    visible_quote = "".join(block["text"] for block in quoted_blocks)
    if not visible_quote:
        return candidate
    matches = []
    for field in ("performance", "scene_narration"):
        raw = performance.get(field)
        if not isinstance(raw, str) or not raw.strip():
            continue
        blocks = mixed_performance_blocks(raw) if field == "performance" else [{"text": raw.strip()}]
        visible = "".join(block["text"] for block in blocks)
        start = visible.find(visible_quote)
        if start < 0:
            continue
        if visible.find(visible_quote, start + 1) >= 0:
            return candidate
        matches.append(raw)
    return {**candidate, "evidence_quote": matches[0]} if len(matches) == 1 else candidate


def _expand_grouped_actor_fact_quote(
    candidate: Mapping[str, Any], definition: Mapping[str, Any], performance: Mapping[str, Any],
    *, player_input: str, published_offer: str, recover_formatting: bool = False,
) -> Mapping[str, Any]:
    """Recover an incomplete citation only from its own visible Actor action."""
    from . import numeric_v2_workflow as _wf

    original_quote = candidate.get("evidence_quote")
    if (recover_formatting and definition.get("evidence_source") == "performance"
            and isinstance(original_quote, str) and original_quote.strip()
            and original_quote.strip() not in player_input and original_quote.strip() not in published_offer
            and not (performance.get("transition_offered") and not published_offer)):
        candidate = _wf._recover_actor_fact_quote_format(candidate, performance)
    anchor = definition.get("evidence_anchor")
    quote = candidate.get("evidence_quote")
    if (definition.get("evidence_source") != "performance" or not isinstance(anchor, list)
            or not isinstance(quote, str) or not quote.strip()):
        return candidate
    quote = quote.strip()
    if (quote in player_input or quote in published_offer
            or (performance.get("transition_offered") and not published_offer)
            or _matches_evidence_anchor(anchor, quote)
            or not any(_matches_evidence_anchor([group], quote) for group in anchor)):
        return candidate
    matches = [block["text"] for block in mixed_performance_blocks(performance.get("performance"))
               if block["type"] == "action" and quote in block["text"]]
    if len(matches) != 1 or not _matches_evidence_anchor(anchor, matches[0]):
        return candidate
    return {**candidate, "evidence_quote": matches[0]}


def _has_new_review_facts(
    engine: NumericV2Engine,
    current: NumericV2StoredSession,
    outcome: TurnOutcomeV2,
    performance: Mapping[str, Any],
    review: NumericV2TransitionOfferReview,
) -> bool:
    """Only admissible new facts block reuse; validate with final commit's Runtime checks, without semantic guesses."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    committed = current.session.story_state.get("facts") or {}
    existing = outcome.ledger_event.get("fact_operations") or ()
    for candidate in review.fact_candidates:
        key, value = candidate.get("key"), candidate.get("value")
        prior = committed.get(key)
        if isinstance(prior, Mapping) and prior.get("value") == value:
            continue
        if any(item.get("key") == key and item.get("value") == value for item in existing):
            continue
        try:
            engine.finalize_actor_fact_candidates(
                current.session, outcome, candidates=[candidate],
                evidence_sources={"actor_performance": _wf._actor_fact_evidence_text(performance)},
            )
        except _wf.NumericV2RuntimeError as exc:
            if str(exc).startswith(("actor_fact_candidate_", "story_fact_candidate_")):
                continue
            # Do not classify transaction/state corruption as bad candidate; unknown failures continue blocking reuse.
            return True
        return True
    return False


def _project_authored_transition_text(engine: NumericV2Engine, session: Any, text: str) -> str:
    """Direct author-text delivery also respects current character binding and known-address boundaries."""  # noqa: DOCSTRING_CJK

    return NumericV2CastProjection.from_story(
        engine.story,
        player_name=(str(session.catgirl_binding.get("player_address") or "你")
                     if session.player_address_known else "你"),
        catgirl_name=str(session.catgirl_binding.get("catgirl_name") or "当前角色"),
    ).text(text)


def _authored_transition_recovery(
    engine: NumericV2Engine, current: NumericV2StoredSession, outcome: TurnOutcomeV2,
    *, reviewed_source: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build only an already authorized, independently playable author entry."""
    from . import numeric_v2_workflow as _wf
    source_id = str(outcome.ledger_event.get("from_node_id") or "")
    target_id = str(outcome.ledger_event.get("to_node_id") or "")
    if source_id != current.session.current_node_id or source_id == target_id or outcome.route is None:
        return None
    route = next((gate for gate in engine.nodes[source_id]["route_gates"]
                  if gate["id"] == outcome.ledger_event.get("route_id") and gate["target_node_id"] == target_id), None)
    if route is None or route != outcome.route:
        return None
    contract = route["transition_contract"]
    target = engine.nodes[target_id]
    if (contract.get("fixed_entry_only") is not True
            or outcome.session.dialogue_policy not in {"optional", "forbidden"}
            or not has_pending_entry(target, current.session)):
        return None
    source = {key: deepcopy(reviewed_source[key]) for key in ("performance", "scene_narration", "fixed_narrations")
              if reviewed_source is not None and key in reviewed_source}
    bridge = _wf._project_authored_transition_text(
        engine, outcome.session, str(contract.get("bridge_scene_narration") or ""))
    try:
        result = engine.finalize_transition_performance(outcome, {
            "source_performance": str(source.get("performance") or ""),
            **({"source_scene_narration": source["scene_narration"]} if source.get("scene_narration") else {}),
            "bridge_scene_narration": bridge, "target_scene_narration": "", "target_performance": "",
            "suggested_inputs": [], "transition_offered": False,
        }, target_opening="", bridge_required=bool(contract.get("bridge_required")),
            bridge_scene_narration=bridge,
            source_dialogue_policy=transition_source_dialogue_policy(str(
                outcome.ledger_event.get("source_transition_dialogue_policy")
                or outcome.ledger_event.get("before_dialogue_policy") or "required")),
            target_dialogue_policy=outcome.session.dialogue_policy)
    except _wf.NumericV2RuntimeError:
        return None
    if source.get("fixed_narrations"):
        result["segments"][0]["fixed_narrations"] = source["fixed_narrations"]
    # Even author text cannot silently leave a new interaction after input closes.
    if _wf._terminal_new_question_markers(engine=engine, outcome=outcome,
            performance=result, include_task_cues=True):
        return None
    return result


def _pending_offer_acceptance_path(
    session: Any, *, ledger_events: tuple[Mapping[str, Any], ...] = (),
) -> str:
    """Accept only first recommendation of the latest committed performance entry bearing transition_offered.

    Taking the last performance entry can accept stale earlier proposals and send plot backward to previous acts;
    require proposal from the latest commit, with its own proposal flag.
    """  # noqa: DOCSTRING_CJK

    records = tuple(getattr(session, "performance_history", ()) or ())
    if not records:
        return ""
    origin = pending_transition_record(session, ledger_events=ledger_events)
    original_suggestions = origin.get("suggested_inputs") if isinstance(origin, Mapping) else None
    last = records[-1]
    parts = last.get("segments") if isinstance(last, Mapping) and isinstance(last.get("segments"), list) else [last]
    for part in reversed(parts):
        if not isinstance(part, Mapping) or part.get("transition_offered") is not True:
            continue
        suggestions = part.get("suggested_inputs")
        if isinstance(suggestions, list) and suggestions:
            first = str(suggestions[0] or "").strip()
            if first:
                # After filtering old accept button, a follow-up/deferral promoted to first position does not inherit acceptance permission.
                if isinstance(original_suggestions, list) and (
                    not original_suggestions or first != str(original_suggestions[0] or "").strip()
                ):
                    return ""
                return first
    return ""


def _authored_offer_visible(performance: Mapping[str, Any], offer: str) -> bool:
    from . import numeric_v2_workflow as _wf
    authored_dialogue = "".join(str(block.get("text") or "") for block in mixed_performance_blocks(offer)
                                if block.get("type") == "dialogue").strip()
    if not authored_dialogue:
        return False
    delivered_dialogue = ""
    for block in _wf.performance_content_blocks(performance):
        if block.get("type") == "dialogue":
            delivered_dialogue += str(block.get("text") or "")
            if delivered_dialogue.strip().endswith(authored_dialogue):
                return True
    return False


def _authored_offer_is_canonical_content(performance: Mapping[str, Any], offer: str) -> bool:
    """Only an entire canonical author delivery can be adopted without semantic review."""
    from . import numeric_v2_workflow as _wf

    authored = mixed_performance_blocks(offer)
    visible = _wf.performance_content_blocks(performance)
    return bool(authored) and visible == authored


def _cited_dialogue_recovery(candidate, findings, *, author_rules, dialogue_policy):
    """Remove only uniquely located, confirmed author-rule quotes for fresh review."""
    from . import numeric_v2_workflow as _wf
    raw = candidate.get("performance")
    if not isinstance(raw, str) or not findings or candidate.get("segments") or candidate.get("fixed_narrations"):
        return None
    visible = _wf.performance_content_blocks(candidate)
    spans = set()
    for finding in findings:
        block, quote = finding.get("candidate") or {}, finding.get("quote")
        ref = str(block.get("id") or "")
        source = visible[int(ref[1:])] if re.fullmatch(r"c\d+", ref) and int(ref[1:]) < len(visible) else {}
        if (finding.get("rule") not in author_rules or block.get("type") != "dialogue"
                or block.get("phase") != "turn" or block.get("program_fixed_original")
                or source.get("type") != "dialogue" or source.get("text") != block.get("text")
                or not isinstance(quote, str) or not quote or quote not in str(block.get("text") or "")
                or str(block.get("text") or "") not in raw or raw.count(quote) != 1
                or sum(row["text"].count(quote) for row in visible) != 1):
            return None
        start = raw.index(quote)
        span = (start, start + len(quote))
        if any(span != old and span[0] < old[1] and old[0] < span[1] for old in spans):
            return None
        spans.add(span)
    for start, end in sorted(spans, reverse=True):
        raw = raw[:start] + raw[end:]
    recovered = {**candidate, "performance": raw.strip(), "suggested_inputs": [],
                 "fact_candidates": [], "transition_offered": False}
    for key in ("_published_transition_offer", "_transition_offer_provided", "transition_offer_presented"):
        recovered.pop(key, None)
    if (not valid_mixed_performance_policy(recovered, dialogue_policy)
            or not any(block["type"] == "dialogue" for block in mixed_performance_blocks(raw))):
        return None
    return recovered


def _action_spans(text: str) -> list[tuple[int, int]]:
    """Return (opener, closer) indexes of properly matched parentheses, nested ones included.

    A closer that does not match the innermost open parenthesis (e.g. a full-width
    opener closed by an ASCII one) discards every pending opener, so no span is
    built across a mismatch.
    """
    pairs = {"（": "）", "(": ")"}
    closers = frozenset(pairs.values())
    spans: list[tuple[int, int]] = []
    stack: list[tuple[int, str]] = []
    for index, char in enumerate(text):
        if char in pairs:
            stack.append((index, pairs[char]))
        elif char in closers:
            if stack and stack[-1][1] == char:
                spans.append((stack.pop()[0], index))
            else:
                stack.clear()
    return spans


def _cited_player_authority_crop(candidate, findings, *, rules, dialogue_policy):
    """Drop only the uniquely cited passages behind the remaining findings; a fresh audit must still pass.

    The rewrite budget is already spent when this runs. Without it a single
    overreaching clause (e.g. "you pick up the box and walk to the door", or
    "we have already set off") discards the whole reply and the player only sees the safe pause.
    Nothing is added; facts, suggestions and offers from the rejected draft are dropped.
    """
    if not findings or candidate.get("segments") or candidate.get("fixed_narrations"):
        return None
    fields = {key: candidate.get(key) for key in ("performance", "scene_narration")
              if isinstance(candidate.get(key), str)}
    cuts = []
    rules = set(rules)
    if not rules or not rules <= {finding.get("rule") for finding in findings}:
        return None   # every remaining problem must be located by a citation
    for finding in findings:
        quote = finding.get("quote")
        if finding.get("rule") not in rules:
            continue
        if not isinstance(quote, str) or not quote.strip():
            return None
        quote = quote.strip()
        hits = [key for key, text in fields.items() if text.count(quote) == 1]
        if len(hits) != 1 or sum(text.count(quote) for text in fields.values()) != 1:
            return None
        cuts.append((hits[0], quote))
    cuts_of: dict[str, list[tuple[int, int]]] = {}
    for key, quote in cuts:
        text = fields[key]
        start = text.find(quote)
        if start < 0:
            return None
        end = start + len(quote)
        # An action quote may omit its parentheses or cite only part of the action:
        # take the whole bracketed action (matched pair), so no "(you) ..." stub is left.
        # The innermost matched pair around the quote is the cited action; a quote
        # that is itself a whole bracketed action is that pair, not the outer one.
        enclosing = [(opener, closer) for opener, closer in _action_spans(text)
                     if opener <= start and end <= closer + 1]
        if enclosing:
            opener, closer = min(enclosing, key=lambda span: span[1] - span[0])
            start, end = opener, closer + 1
        cuts_of.setdefault(key, []).append((start, end))
    for key, spans in cuts_of.items():
        text = fields[key]
        merged: list[list[int]] = []
        # Overlapping or touching citations of one sentence are one passage: the audit
        # flagged the whole stretch, and removing them one at a time would make the later
        # quotes unfindable in the shortened text.
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        for start, end in reversed(merged):
            text = text[:start] + text[end:]
        fields[key] = text.strip()
    recovered = {**candidate, **fields, "suggested_inputs": [], "fact_candidates": [], "transition_offered": False}
    for key in ("_published_transition_offer", "_transition_offer_provided", "transition_offer_presented"):
        recovered.pop(key, None)
    if not recovered.get("scene_narration"):
        recovered.pop("scene_narration", None)
    if not valid_mixed_performance_policy(recovered, dialogue_policy):
        return None
    return recovered


def _unmarked_authored_offer(
    runtime: NumericV2Runtime, current: NumericV2StoredSession,
) -> str:
    """Locate a latest public author offer for review, without issuing a receipt."""
    from . import numeric_v2_workflow as _wf
    session, engine = current.session, runtime.engine
    if session.transition_offered or engine.completion_contract_satisfied(session) is False:
        return ""
    records, _ = current_scene_records(session)
    latest = records[0] if records else {}
    if (latest.get("revision") != session.revision
            or latest.get("from_node_id") != latest.get("to_node_id")
            or latest.get("transition_offer_invalidated") is True
            or latest.get("input_source") in {"reinvite", "accept_invitation"}):
        return ""
    event = next((row for row in current.ledger_events
                  if row.get("result_revision") == session.revision), {})
    if event.get("scene_complete") is not True or event.get("transition_intent") == "reject":
        return ""
    route = engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    if route is None or engine.route_departure_blocker(session, route,
            condition_narrations_enabled=False) is not None:
        return ""
    target = engine.nodes[route["target_node_id"]]
    contract = route["transition_contract"]
    if target.get("type") == "ending" or target.get("terminal") is True or "silent_choice" in contract:
        return ""
    offer = _wf._project_authored_transition_text(engine, session, str(contract.get("fallback_offer") or "")).strip()
    visible = _wf.performance_content_blocks(latest)
    # Do not revive an intermediate proposal followed by a withdrawal or a
    # different arrangement in the same committed response.
    return offer if (offer and visible and visible[-1].get("type") == "dialogue"
        and _wf._authored_offer_visible({"performance": visible[-1]["text"]}, offer)) else ""


def _silent_choice_input(engine, session, contract: Mapping[str, Any]) -> str:
    """Render only explicit structured route choices; never infer missing author intent."""
    from . import numeric_v2_workflow as _wf
    choice = contract.get("silent_choice")
    if not isinstance(choice, Mapping) or set(choice) != {"destination", "arrangement"}:
        return ""
    if any(not isinstance(choice[key], str) or not choice[key].strip()
           or "\n" in choice[key] or "\r" in choice[key] for key in choice):
        return ""
    text = f"我同意前往{choice['destination'].strip()}，安排是：{choice['arrangement'].strip()}。"
    acceptance = _wf._project_authored_transition_text(engine, session, text).strip()
    # Validate after cast projection: short author names can expand at runtime.
    try:
        TurnRequestV2.from_mapping({"client_turn_id": "silent_validation", "base_revision": 0,
                                   "message": acceptance, "input_source": "suggestion"})
    except _wf.NumericV2RuntimeError as exc:
        if str(exc) == "numeric_turn_input_too_long":
            raise _wf.NumericV2RuntimeError("numeric_silent_choice_input_too_long") from exc
        raise
    return acceptance


def _pending_silent_receipt(current: NumericV2StoredSession, *, include_withdrawn: bool = False):
    """Locate a program receipt, never an Actor-authored invitation flag."""
    origin = pending_transition_record(current.session, ledger_events=current.ledger_events,
                                       include_withdrawn=include_withdrawn)
    if not isinstance(origin, Mapping):
        return None
    event = next((row for row in current.ledger_events
                  if row.get("result_revision") == origin.get("revision")), None)
    receipt = event.get("program_invitation") if isinstance(event, Mapping) else None
    return receipt if isinstance(receipt, Mapping) and receipt.get("silent") is True else None


def _confirmed_authored_acceptance(
    engine: NumericV2Engine, current: NumericV2StoredSession, turn: TurnRequestV2,
    *, require_program_invitation: bool = False,
) -> str:
    """Check only the just-displayed author invitation/accept-text pair, without inferring free input or stale invitation semantics."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    session = current.session
    if turn.input_source == "accept_invitation":
        # 接受控件没有玩家台词：权限只来自当前版本的程序回执，不从按钮文字猜意图。
        if turn.message or turn.base_revision != session.revision:
            return ""
        return engine.invitation_acceptance_route(session, ledger_events=current.ledger_events)
    if (not session.transition_offered or turn.input_source != "suggestion"
            or is_placeholder_accept_input(turn.message)):
        return ""
    origin = pending_transition_record(session, ledger_events=current.ledger_events)
    if not isinstance(origin, Mapping):
        return ""
    route = engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    contract = route.get("transition_contract") if route else None
    if not isinstance(contract, Mapping):
        return ""
    event = next((row for row in current.ledger_events
                  if row.get("result_revision") == session.revision), None)
    receipt = event.get("program_invitation") if isinstance(event, Mapping) else None
    if isinstance(receipt, Mapping) and receipt.get("kind") == "reviewed_dynamic":
        # 动态回执绑定实际展示稿和当前访问，不能拿作者旧原句或后续按钮替代。
        # 首按钮已在签发时独立核验为接受；这里仅承接原样点击，不解释自由输入。
        accept = str(receipt.get("accept_input") or "")
        offer = str(receipt.get("offer") or "")
        if (receipt.get("revision") != session.revision or origin.get("revision") != session.revision
                or event.get("from_node_id") != session.current_node_id
                or event.get("to_node_id") != session.current_node_id
                or event.get("visit_started_revision") != current_visit_started_revision(session)
                or receipt.get("route_id") != route.get("id")
                or receipt.get("target_node_id") != route.get("target_node_id")
                or receipt.get("performance") != origin.get("performance")
                or receipt.get("visible_blocks") != _wf.performance_content_blocks(origin)
                or not offer or not _wf._authored_offer_visible(origin, offer)
                or not accept or turn.message.strip() != accept
                or _wf._pending_offer_acceptance_path(session, ledger_events=current.ledger_events) != accept):
            return ""
        return str(route["id"])
    offer = _wf._project_authored_transition_text(engine, session, str(contract.get("fallback_offer") or "")).strip()
    silent_receipt = _wf._pending_silent_receipt(current)
    # A signed button keeps its original text across display-name changes.
    if not offer:
        accept = str(silent_receipt.get("accept_input") or "") if silent_receipt is not None else ""
    else:
        accept = _wf._project_authored_transition_text(
            engine, session, str(contract.get("accept_input") or ""),
        ).strip()
    if require_program_invitation or silent_receipt is not None:
        # A literal quote is not proof of a live invitation. Only the latest
        # committed, program-issued pair can authorize an unreviewed acceptance.
        event = next((row for row in current.ledger_events
                      if row.get("result_revision") == session.revision), None)
        receipt = event.get("program_invitation") if isinstance(event, Mapping) else None
        if (not isinstance(receipt, Mapping)
                or origin.get("revision") != session.revision
                or receipt.get("route_id") != route.get("id")
                or receipt.get("offer") != offer or receipt.get("accept_input") != accept
                or receipt.get("performance") != origin.get("performance")
                or receipt.get("visible_blocks") != _wf.performance_content_blocks(origin)):
            return ""
    if silent_receipt is not None:
        if (offer or silent_receipt.get("offer") != ""
                or silent_receipt.get("revision") != session.revision
                or not _silent_exit_allowed(engine.nodes[session.current_node_id])):
            return ""
    if ((not offer and silent_receipt is None) or not accept or turn.message.strip() != accept
            or _wf._pending_offer_acceptance_path(session, ledger_events=current.ledger_events) != accept
            or accept not in origin.get("suggested_inputs", [])
            or (silent_receipt is None and not _wf._authored_offer_visible(origin, offer))):
        return ""
    # Original invitation and current values must select same exit; turn scoring or stale invitation cannot silently replace route.
    event = next((row for row in current.ledger_events if row.get("result_revision") == origin.get("revision")), None)
    offered_route = engine.preview_route(
        session.current_node_id, event["after_metrics"],
        facts=engine.route_facts_at_revision(current.ledger_events, int(event["result_revision"]))
        if engine.node_uses_fact_routes(engine.nodes[session.current_node_id]) else None,
    ) if event else None
    return str(route["id"]) if offered_route and offered_route["id"] == route["id"] else ""


def _preserve_pending_acceptance_suggestion(
    performance: Mapping[str, Any],
    *,
    current: NumericV2StoredSession,
    keep_pending: bool,
    player_input: str = "",
) -> tuple[dict[str, Any], bool]:
    """Keep original accept button first while old invitation awaits confirmation.

    The original button was public and committed with invitation; follow-ups update narrative only, never replacing the sole
    deterministic accept entry. Do not reuse on new invitation, act change, or old-invitation removal, avoiding stale routes.
    If player already submitted it but stayed in act, stop forcing recommendation; old invitation remains freely answerable.
    """  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    result = dict(performance)
    if not keep_pending:
        return result, False
    origin = pending_transition_record(
        current.session,
        ledger_events=current.ledger_events,
    )
    if not isinstance(origin, Mapping):
        return result, False
    suggestions = origin.get("suggested_inputs")
    if not isinstance(suggestions, list) or not suggestions:
        return result, False
    acceptance = str(suggestions[0] or "").strip()
    if not acceptance:
        return result, False

    consumed_inputs = [player_input]
    records, _ = current_scene_records(current.session)
    for record in records:
        if record is origin:
            break
        consumed_inputs.append(str(record.get("input_text") or ""))
    return _wf._insert_verified_offer_acceptance_suggestion(
        result, accept_input=acceptance, consumed_inputs=tuple(consumed_inputs),
    )


def _insert_verified_offer_acceptance_suggestion(
    performance: Mapping[str, Any],
    *,
    accept_input: str,
    consumed_inputs: tuple[str, ...] = (),
) -> tuple[dict[str, Any], bool]:
    """Prepare author-written accept button; corresponding candidate review determines delivery eligibility."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    result = dict(performance)
    acceptance = str(accept_input or "").strip()
    if not acceptance or is_placeholder_accept_input(acceptance):
        return result, False
    current_suggestions = result.get("suggested_inputs")
    normalized_acceptance = re.sub(r"\s+", "", acceptance)
    if any(re.sub(r"\s+", "", item) == normalized_acceptance for item in consumed_inputs):
        if isinstance(current_suggestions, list):
            result["suggested_inputs"] = [
                item for item in current_suggestions
                if re.sub(r"\s+", "", str(item or "")) != normalized_acceptance
            ]
        _wf.trace_event("transition.consumed_acceptance_suggestion_omitted")
        return result, False
    alternatives = [
        str(item).strip()
        for item in current_suggestions
        if str(item or "").strip()
        and str(item).strip() != acceptance
    ] if isinstance(current_suggestions, list) else []
    suggestions = [acceptance, *alternatives[:2]]
    if current_suggestions == suggestions:
        return result, False
    result["suggested_inputs"] = suggestions
    return result, True


def _evaluation_without_evaluator(
    current: Any, turn: Any, *, engine: NumericV2Engine | None = None,
) -> NumericV2EvaluationResult:
    """Deterministic result with evaluation off: no numeric settlement or intent guessing.  # noqa: DOCSTRING_CJK

    Keep one model-independent allowance: clicking accept text paired with latest program-receipt-verified author invitation
    permits Runtime's existing acceptance routing. Everything else is unclear: remain in current act without transition or scoring.
    """  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    accepted = engine is not None and bool(_wf._confirmed_authored_acceptance(
        engine, current, turn, require_program_invitation=True))
    return _wf.NumericV2EvaluationResult(
        metric_changes=(),
        scene_complete=False,
        transition_intent="accept" if accepted else "unclear",
    )


def _shared_agreement_requirement(node: Mapping[str, Any]) -> Mapping[str, Any] | None:
    requirements = node.get("completion_contract", {}).get("all", ())
    shared_goals = {f"goal.{goal['id']}" for goal in node["story_beat"].get("goals", ())
                    if goal.get("owner") == "shared"
                    and goal.get("delivery", {}).get("type") == "shared_agreement"}
    routes = node.get("route_gates", ())
    linked_goals = [route["transition_contract"].get("source_ids", ()) for route in routes]
    return requirements[0] if (
        len(requirements) == 1 and "key" in requirements[0] and routes
        and all(route["transition_contract"].get("advance_on_completion") is True for route in routes)
        and all(len(refs) == 1 and refs[0] in shared_goals for refs in linked_goals)
        and len({refs[0] for refs in linked_goals}) == 1
    ) else None


def _can_combine_ordinary_turn(runtime: NumericV2Runtime, current: NumericV2StoredSession,
                               turn: TurnRequestV2, options: Mapping[str, bool]) -> bool:
    """Share source drafting only when no proposed fact can authorize its own entry."""
    from . import numeric_v2_workflow as _wf
    if (_wf.numeric_v2_options.MODEL_REVIEWS_ENABLED
            or not options.get("evaluator") or options.get("review")
            or turn.input_source not in {"freeform", "suggestion"}
            or current.session.status != "active" or current.session.transition_offered
            # Legacy scenes have no completion gate; retain Evaluator's public-route initiation judgment.
            or runtime.engine.completion_contract_satisfied(current.session) is not False
            or pending_transition_record(current.session, ledger_events=current.ledger_events,
                                         include_withdrawn=True) is not None):
        return False
    source = runtime.engine.nodes[current.session.current_node_id]
    if runtime.engine.pending_player_handoffs(current.session):
        # Guarded player-handoff scenes must run the Evaluator before drafting
        # so structured handoff authorization settles prior to Actor generation.
        return False
    scene_prefix = f"scene:{source['id']}:"
    pending = _wf._pending_completion_facts(runtime.engine, current.session)
    if runtime.engine.node_has_completion_advance(source):
        requirement = _wf._shared_agreement_requirement(source)
        routes = source.get("route_gates", ())
        if (requirement is None or requirement.get("equals") is not True
                or not options.get("review_contract") or len(routes) != 1
                or not turn.message.strip() or is_explicit_transition_deferral(turn.message)
                or required_pending(source, current.session, condition_triggers_enabled=False)
                or len(pending) != 1 or pending[0]["key"] != requirement["key"]
                or pending[0]["value"] is not True):
            return False
        definition = runtime.engine.fact_contract[requirement["key"]]
        target = runtime.engine.nodes[routes[0]["target_node_id"]]
        return bool(definition.get("visibility") == "public" and not definition.get("evidence_source")
            and not any(key != requirement["key"] and (not key.startswith("scene:")
                        or key.startswith(scene_prefix)) for key in runtime.engine.fact_contract)
            and target.get("type") != "ending" and target.get("terminal") is not True
            and all(row.get("type") == "fact_equals" and row.get("key") == requirement["key"]
                    and row.get("value") is True for row in routes[0]["conditions"].get(
                        "any", routes[0]["conditions"].get("all", ()))))
    if not pending or any(
        runtime.engine.fact_contract[target["key"]].get("evidence_source") != "performance"
        for target in pending
    ) or any(
        key.startswith(scene_prefix) and definition.get("evidence_source") == "player_input"
        and definition.get("value_type") == "string"
        for key, definition in runtime.engine.fact_contract.items()
    ):
        # Player choices and shared agreements must settle before the draft;
        # an Actor's own continuation cannot stand in for those decisions.
        return False
    routes = source.get("route_gates", ())
    target_ids = {route["target_node_id"] for route in routes}
    # Settle the player's choice before drafting when scoring can select a
    # different destination. Local turns and fact-only routes still combine.
    if len(target_ids) > 1 and any(
        row["type"] == "metric_compare"
        for route in routes
        for row in route["conditions"].get("any", route["conditions"].get("all", ()))
    ):
        return False
    targets = [source, *(runtime.engine.nodes[target_id] for target_id in target_ids)]
    return not any(node.get("type") == "ending" or node.get("terminal") is True for node in targets)


def _confirmation_only_acceptance(
    runtime: NumericV2Runtime, current: NumericV2StoredSession, turn: TurnRequestV2,
    *, history_lookup_enabled: bool, review_enabled: bool,
) -> bool:
    """Check an author-declared control input using the ordinary receipt and routing gates."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    session = current.session
    if (history_lookup_enabled or session.status != "active" or not session.transition_offered
            or turn.input_source != "suggestion"
            or turn.base_revision != session.revision
            or turn.client_turn_id in session.processed_client_turn_ids
            or session.dialogue_policy == "forbidden"):
        return False
    route = runtime.engine.preview_route(session.current_node_id, session.metrics,
                                         facts=session.story_state["facts"])
    contract = route.get("transition_contract") if isinstance(route, Mapping) else None
    target = runtime.engine.nodes.get(str(route.get("target_node_id") or "")) if route else None
    if (not isinstance(contract, Mapping)
            or contract.get("accept_input_confirmation_only") is not True
            or "silent_choice" in contract
            or not isinstance(target, Mapping) or target.get("type") == "ending"
            or target.get("terminal") is True
            or runtime.engine.completion_contract_satisfied(session) is not True):
        return False
    # 旧作者显式声明的免评估按钮仅作用于原静态回执；动态措辞仍走常规评估。
    latest = next((event for event in current.ledger_events
                   if event.get("result_revision") == session.revision), {})
    receipt = latest.get("program_invitation")
    if isinstance(receipt, Mapping) and receipt.get("kind") == "reviewed_dynamic":
        return False
    route_id = _wf._confirmed_authored_acceptance(runtime.engine, current, turn, require_program_invitation=True)
    if not route_id or route_id != route["id"]:
        return False
    # Previewing an eligible route does not prove departure: required fixed pieces may still block it.
    # prepare_turn is read-only; the workflow settles again through the same Runtime path before Actor/Review/commit.
    prepared = runtime.prepare_turn(current, turn, (), transition_intent="accept",
        condition_narrations_enabled=review_enabled)
    return (prepared.route is not None and prepared.route["id"] == route_id
            and prepared.session.current_node_id != session.current_node_id
            and prepared.session.status == "active")


def _committed_legacy_scene_ready(engine, current):
    """Reuse only the current visit's committed completion verdict when no typed gate exists."""
    session = current.session
    if (engine.completion_contract_satisfied(session) is not None
            or session.node_turn_count < engine.nodes[session.current_node_id].get("min_turns", 0)):
        return False
    latest = next((row for row in current.ledger_events if row.get("result_revision") == session.revision), {})
    return (latest.get("from_node_id") == latest.get("to_node_id") == session.current_node_id
        and latest.get("visit_started_revision") == current_visit_started_revision(session)
        and latest.get("scene_complete") is True and latest.get("transition_intent") != "reject"
        and not is_explicit_transition_deferral(str(latest.get("input_text") or ""))
        and not latest.get("delivery_hold") and not latest.get("delivery_fallback"))


def _receipt_acceptance_only(runtime, current, turn, route_id):
    """A current signed click needs no second intent verdict on a settled, single exit."""
    from . import numeric_v2_workflow as _wf
    session = current.session
    source = runtime.engine.nodes[session.current_node_id]
    if (not route_id or session.status != "active" or turn.input_source != "suggestion"
            or turn.base_revision != session.revision or turn.client_turn_id in session.processed_client_turn_ids
            or len(source.get("route_gates", ())) != 1 or _wf._pending_completion_facts(runtime.engine, session)):
        return False
    if route_id != _wf._confirmed_authored_acceptance(runtime.engine, current, turn, require_program_invitation=True):
        return False
    completion = runtime.engine.completion_contract_satisfied(session)
    if completion is False or completion is None and not _wf._committed_legacy_scene_ready(runtime.engine, current):
        return False
    prepared = runtime.prepare_turn(current, turn, (), scene_complete=True, transition_intent="accept",
        condition_narrations_enabled=False)
    return (prepared.route is not None and prepared.route["id"] == route_id
            and prepared.session.current_node_id != session.current_node_id
            and prepared.session.status == "active")


def _committed_natural_ending_review_redundant(
    runtime: NumericV2Runtime, current: NumericV2StoredSession, turn: TurnRequestV2,
    evaluation: NumericV2EvaluationResult, ending_route: Mapping[str, Any] | None,
    module_options: Mapping[str, Any],
) -> bool:
    """Leave new ending prose to delivery review only after source completion is committed."""
    from . import numeric_v2_workflow as _wf
    if (_wf.numeric_v2_options.MODEL_REVIEWS_ENABLED or not module_options.get("evaluator")
            or module_options.get("review") or not module_options.get("review_contract")
            or not module_options.get("review_delivery") or current.session.status != "active"
            or evaluation.scene_complete is not True or evaluation.natural_ending_ready is not True
            or evaluation.transition_intent == "reject" or is_explicit_transition_deferral(turn.message)
            or ending_route is None or runtime.engine.completion_contract_satisfied(current.session) is not True):
        return False
    committed_route = runtime.engine.preview_route(current.session.current_node_id, current.session.metrics,
        facts=current.session.story_state["facts"])
    if committed_route != ending_route:
        return False
    target = runtime.engine.nodes[ending_route["target_node_id"]]
    if target.get("type") != "ending" and target.get("terminal") is not True:
        return False
    try:
        prepared = runtime.prepare_turn(current, turn, evaluation.metric_changes,
            scene_complete=evaluation.scene_complete, natural_ending_ready=evaluation.natural_ending_ready,
            transition_intent=evaluation.transition_intent, fact_operations=evaluation.fact_operations,
            condition_narrations_enabled=bool(module_options.get("review")))
    except _wf.NumericV2RuntimeError:
        return False
    return (prepared.route == ending_route and prepared.departure_blocker is None
            and prepared.session.status == "ended" and runtime.engine.completion_contract_satisfied(
                current.session, facts=prepared.session.story_state["facts"]) is True)


def _increment_actor_attempts(diagnostics: dict[str, Any] | None) -> None:
    """Record Actor generation attempts; actual supplier requests are counted separately at Actor call boundaries."""  # noqa: DOCSTRING_CJK

    if diagnostics is not None:
        diagnostics["actor_generation_attempts"] = int(
            diagnostics.get("actor_generation_attempts", 0)
        ) + 1


async def _generate_actor_turn_with_output_retry(
    actor: NumericV2Actor,
    *,
    diagnostics: dict[str, Any] | None = None,
    generation_deadline: float | None = None,
    blocked_player_handoffs: Mapping[str, list[str]] | None = None,
    remaining_attempts: int | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Control retries by switch; Runtime-approved transitions/endings retain one bounded replay repair."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_workflow as _wf

    last_error_code = ""
    last_repetition_guard = ""
    required_retry_hint = str(kwargs.get("retry_hint") or "").strip()
    # Direct callers (existing integrations/tests) default four attempts; workflow passes module switches explicitly.
    allow_output_retry = bool(kwargs.pop("allow_output_retry", True))
    allow_transition_repeat_retry = bool(
        kwargs.pop("allow_transition_repeat_retry", False)
    )
    max_attempts = (
        _wf.NUMERIC_V2_MAX_ACTOR_DRAFTS_PER_TURN if allow_output_retry
        else (2 if allow_transition_repeat_retry else 1)
    )
    if _wf.optimized_turn_enabled():
        max_attempts = 2
    if remaining_attempts is not None:
        max_attempts = min(max_attempts, remaining_attempts)
    if max_attempts <= 0:
        _wf.trace_event("actor.retry_aborted", reason="shared_generation_budget")
        raise _wf.NumericV2ActorOutputError("numeric_v2_actor_retry_budget_exhausted")
    for attempt in range(max_attempts):
        if attempt and generation_deadline is not None and _wf.time.monotonic() >= generation_deadline:
            # Reuse the original turn deadline, including its Review reserve.
            # An expired timeout callback may not have run yet; do not start
            # another provider request before the event loop delivers it.
            if diagnostics is not None and last_repetition_guard:
                diagnostics["actor_repeated_output_retry_aborted"] = int(
                    diagnostics.get("actor_repeated_output_retry_aborted", 0)
                ) + 1
            _wf.trace_event("actor.retry_aborted", attempt=attempt + 1, reason="generation_deadline_exhausted")
            raise _wf.NumericV2ActorError("numeric_v2_actor_timeout")
        try:
            retry_kwargs = dict(kwargs)
            outcome = kwargs.get("outcome")
            ledger_event = getattr(outcome, "ledger_event", {})
            route_changed = (
                isinstance(ledger_event, Mapping)
                and str(ledger_event.get("from_node_id") or "")
                != str(ledger_event.get("to_node_id") or "")
            )
            if blocked_player_handoffs:
                retry_kwargs["blocked_player_handoffs"] = blocked_player_handoffs
            if attempt:
                # Retry carries rewrite requirements corresponding to current rejection.
                output_retry_hint = _wf._output_retry_hint(
                    last_error_code=last_error_code,
                    retry_number=attempt,
                    route_changed=route_changed,
                    repetition_guard=last_repetition_guard,
                )
                # Scene-boundary rewrite is core to this generation; even if rewritten draft has formatting errors,
                # later output retries must retain that requirement rather than returning to ordinary generation and crossing acts again.
                retry_kwargs["retry_hint"] = "\n".join(
                    part for part in (required_retry_hint, output_retry_hint) if part
                )
            _wf._increment_actor_attempts(diagnostics)
            _wf.trace_event("actor.attempt", attempt=attempt + 1, retry_hint=retry_kwargs.get("retry_hint", ""))
            generated = await actor.generate_turn(**retry_kwargs)
            _wf.trace_event("actor.candidate", attempt=attempt + 1, performance=generated)
            return generated
        except _wf.NumericV2ActorOutputError as exc:
            repetition_guard = str(getattr(exc, "repetition_guard", "") or "").strip()
            if diagnostics is not None and repetition_guard:
                guard_counts = diagnostics.setdefault("actor_repeated_output_guards", {})
                guard_counts[repetition_guard] = int(guard_counts.get(repetition_guard, 0)) + 1
            _wf.trace_event(
                "actor.rejected",
                attempt=attempt + 1,
                error_code=str(exc),
                **({"repetition_guard": repetition_guard} if repetition_guard else {}),
            )
            last_error_code = str(exc)
            last_repetition_guard = repetition_guard
            if last_error_code == "numeric_v2_actor_player_handoff_unverified" and attempt:
                raise
            targeted_transition_repeat_retry = (
                (allow_transition_repeat_retry
                 and repetition_guard in {"earlier_session", "transition_source", "transition_target"}
                 or _wf.optimized_turn_enabled() and bool(repetition_guard))
                and attempt == 0
            )
            if targeted_transition_repeat_retry:
                # Runtime-approved transitions and endings retain one narrow retry with generic retries disabled,
                # only for guards detecting segment reuse of historical narrative.
                _wf.trace_event(
                    "actor.retry_enabled_for_transition_repeat",
                    attempt=attempt + 1,
                    reason="runtime_transition_repeated_output",
                    repetition_guard=repetition_guard,
                )
            if repetition_guard and attempt >= 1:
                if diagnostics is not None:
                    diagnostics["actor_repeated_output_retry_aborted"] = int(
                        diagnostics.get("actor_repeated_output_retry_aborted", 0)
                    ) + 1
                _wf.trace_event(
                    "actor.retry_aborted",
                    attempt=attempt + 1,
                    reason="repeated_output_budget",
                    repetition_guard=repetition_guard,
                )
                raise
            if attempt == max_attempts - 1 or (
                not allow_output_retry and not targeted_transition_repeat_retry
            ):
                raise
            session = kwargs.get("session")
            _wf.logger.warning(
                "Numeric v2 Actor retrying rejected visible output: reason=%s session_id=%s revision=%s",
                str(exc),
                getattr(session, "session_id", ""),
                getattr(session, "revision", ""),
            )
    raise AssertionError("unreachable")


def invitation_recovery_contract(runtime: NumericV2Runtime, current: NumericV2StoredSession, *,
    condition_narrations_enabled: bool = True, committed: NumericV2StoredSession | None = None,
) -> dict[str, Any] | None:
    """Project a new invitation only when the current state can authorize it."""
    from . import numeric_v2_workflow as _wf
    session = current.session
    completion = runtime.engine.completion_contract_satisfied(session)
    if session.status != "active" or session.transition_offered or completion is False:
        return None
    if completion is None:
        proof = committed or current
        if (proof.session.session_id != session.session_id or proof.session.current_node_id != session.current_node_id
                or current_visit_started_revision(proof.session) != current_visit_started_revision(session)
                or not _wf._committed_legacy_scene_ready(runtime.engine, proof)):
            return None
    if required_pending(runtime.engine.nodes[session.current_node_id], session,
            condition_triggers_enabled=condition_narrations_enabled):
        return None
    route = runtime.engine.preview_route(session.current_node_id, session.metrics, facts=session.story_state["facts"])
    if not isinstance(route, Mapping):
        return None
    target = runtime.engine.nodes.get(str(route.get("target_node_id") or ""))
    contract = route.get("transition_contract")
    if not isinstance(target, Mapping) or target.get("type") == "ending" or target.get("terminal") is True or not isinstance(contract, Mapping):
        return None
    offer = _wf._project_authored_transition_text(runtime.engine, session, str(contract.get("fallback_offer") or "")).strip()
    acceptance = (_wf._silent_choice_input(runtime.engine, session, contract) if not offer else
                  _wf._project_authored_transition_text(runtime.engine, session, str(contract.get("accept_input") or "")).strip())
    silent = not offer and _silent_exit_allowed(runtime.engine.nodes[session.current_node_id])
    if (not acceptance or is_placeholder_accept_input(acceptance) or (not silent and (
            not offer or _wf.is_pressure_only_offer(offer) or not _wf._authored_offer_visible({"performance": offer}, offer)
            or not valid_mixed_performance_policy({"performance": offer}, session.dialogue_policy)))):
        return None
    try:
        TurnRequestV2.from_mapping({"client_turn_id": "reinvitation_validation",
            "base_revision": session.revision, "message": acceptance, "input_source": "suggestion"})
    except _wf.NumericV2RuntimeError:
        return None
    return {"route_id": str(route["id"]), "offer": offer, "accept_input": acceptance,
            **({"silent": True} if silent else {})}


def _authored_invitation_recovery(
    runtime: NumericV2Runtime, current: NumericV2StoredSession, outcome: TurnOutcomeV2,
    *, player_input: str,
) -> tuple[TurnOutcomeV2, dict[str, Any], dict[str, Any]] | None:
    """Expose one concrete author-owned next choice after completed in-act work."""
    from . import numeric_v2_workflow as _wf
    projection = normalize_player_action_projection(outcome.ledger_event.get("player_action_projection"))
    if (outcome.route is not None or outcome.session.status != "active"
            or outcome.session.current_node_id != current.session.current_node_id
            or outcome.session.dialogue_policy == "forbidden"
            or outcome.ledger_event.get("transition_intent") == "reject"
            or is_explicit_transition_deferral(player_input)
            or projection.get("player_left_current_scene") or projection.get("player_departure_pending")):
        return None
    records, _ = current_scene_records(current.session)
    revisions = {record.get("revision") for record in records}
    if any(event.get("result_revision") in revisions and isinstance(event.get("program_invitation"), Mapping)
           for event in current.ledger_events):
        return None
    # Keep Runtime's original-delivery gate; discarded draft results cannot
    # make an invitation appear available.
    contract = _wf.invitation_recovery_contract(runtime, replace(current, session=outcome.session),
        condition_narrations_enabled=outcome.ledger_event.get("condition_narrations_enabled") is not False,
        committed=current)
    if (contract is None or contract.get("silent") or not contract["offer"]
            or _wf._adds_unconfirmed_prerequisite(player_input, contract["offer"])
            or any(block["type"] != "dialogue" for block in mixed_performance_blocks(contract["offer"]))):
        return None
    prepared, performance = runtime.engine.finalize_transition_offer_state(outcome, {
        "performance": contract["offer"], "suggested_inputs": [contract["accept_input"]],
    }, new_offer=True)
    return prepared, performance, contract


async def _review_authored_invitation(
    *, evaluator: NumericV2MetricEvaluator, engine: NumericV2Engine,
    session: ScriptSessionV2, message: str, performance: Mapping[str, Any],
    offer: str, accept_input: str | None, timeout_seconds: float,
    require_offer_acceptance: bool = False,
) -> bool:
    """Review a proposal alone, or the legacy proposal/button pair, with no other authority."""
    from . import numeric_v2_workflow as _wf

    if accept_input is None and require_offer_acceptance:
        raise ValueError("invitation_proposal_cannot_review_acceptance_text")
    timeout = min(_wf.NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS, timeout_seconds)
    if timeout <= 0:
        raise TimeoutError
    candidate = {**deepcopy(dict(performance)), "suggested_inputs": [] if accept_input is None else [accept_input]}
    async with asyncio.timeout(timeout):
        review = await evaluator.validate_transition_offer(
            engine=engine, session=session, message=message, actor_performance=candidate,
            completion_fact_review_only=True, timeout_seconds=timeout,
            **({"invitation_proposal_only": True} if accept_input is None else {}),
            **({"require_offer_acceptance": True} if require_offer_acceptance else {}),
        )
    quote = review.offer_quote.strip()
    authored_dialogue = "".join(
        str(block.get("text") or "") for block in mixed_performance_blocks(offer)
        if block.get("type") == "dialogue"
    )
    if quote not in authored_dialogue and quote in offer:
        # 先确认混排引文逐字来自本次邀请，再按同一规则核对白；不能丢掉伪造动作来凑真引用。
        # 这里只消除表示方式差异，不修改实际稿、回执或任何语义审批结果；纯动作不构成口头邀请。
        quote = "".join(
            str(block.get("text") or "") for block in mixed_performance_blocks(quote)
            if block.get("type") == "dialogue"
        )
    return bool(
        review.offer_present and review.valid and review.offer_kind == "invitation"
        and not review.body_violations and not review.unsafe_suggestion_indexes
        and quote and quote in authored_dialogue
        and _wf._authored_offer_visible(candidate, offer)
        and (accept_input is None or accept_input in (review.approved_suggestion_texts or ()))
        and (not require_offer_acceptance or review.offer_acceptance_valid)
    )


async def _execute_reinvitation(*, config_manager, runtime, current, turn, ensure_current_binding, before_commit):
    # Explicit control action: invitation review never scores input or moves the scene.
    from . import numeric_v2_workflow as _wf
    modules = await _wf.aload_theater_module_options()
    contract = _wf.invitation_recovery_contract(runtime, current, condition_narrations_enabled=bool(modules.get("review")))
    if contract is None:
        raise _wf.NumericV2RuntimeError("numeric_reinvitation_not_available")
    outcome = runtime.prepare_turn(current, turn, (), condition_narrations_enabled=False)
    performance = {"performance": contract["offer"], "suggested_inputs": [contract["accept_input"]]}
    dynamic = (_wf.numeric_v2_options.MODEL_REVIEWS_ENABLED and not contract.get("silent")
               and (modules.get("evaluator") or modules.get("review")))
    # The Session stores the name it started with; resolve by character_id first so a
    # renamed character keeps reading its own card instead of a name that no longer exists.
    # Keep the binding and card/persona read atomic against renames; drop the lock before model calls.
    generation_binding = None
    actor = None
    generation_profile = ""
    if dynamic:
        async with _wf.character_config_mutation_lock:
            generation_binding = ensure_current_binding(current.session)
            actor = _wf.NumericV2Actor(
                config_manager,
                catgirl_name=str((generation_binding or {}).get("catgirl_name") or ""),
                character_id=str((generation_binding or {}).get("character_id") or ""),
            )
            generation_profile = actor._character_profile()
    if dynamic:
        # 控制只请求再提邀请；沿用完整已提交历史和人设，不模拟玩家发言或结算剧情。
        # 一次生成加一次独立核验共享原整轮预算，不补推荐、不嵌套重试、不回放旧邀约兜底。
        deadline = _wf.time.monotonic() + _wf.NUMERIC_V2_TURN_MODEL_BUDGET_SECONDS
        try:
            async with asyncio.timeout(max(0.001, deadline - _wf.time.monotonic() - _wf.NUMERIC_V2_TURN_REVIEW_RESERVE_SECONDS)):
                candidate = await actor.generate_turn(
                    engine=runtime.engine, session=current.session, outcome=outcome,
                    player_input="", input_source="reinvite", recent_ledger_events=current.ledger_events,
                    allow_suggestion_fill=False, character_profile=generation_profile,
                )
            suggestions = candidate.get("suggested_inputs") or []
            if (candidate.get("transition_offered") is not True or suggestions
                    or candidate.get("scene_narration") or candidate.get("scene_update")
                    or candidate.get("fact_candidates")):
                raise _wf.NumericV2ActorOutputError("numeric_v2_transition_review_failed")
            offer = str(candidate.get("performance") or "")
            # 模型只写邀请，不写玩家的接受话语；显式控件稍后消费同一份回执。
            performance = {"performance": offer, "suggested_inputs": []}
            if not valid_mixed_performance_policy(performance, current.session.dialogue_policy):
                raise _wf.NumericV2ActorOutputError("numeric_v2_transition_review_failed")
            approved = await _wf._review_authored_invitation(
                evaluator=_wf.NumericV2MetricEvaluator(config_manager), engine=runtime.engine,
                session=current.session, message="", performance=performance,
                offer=offer, accept_input=None,
                timeout_seconds=min(_wf.NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS, deadline - _wf.time.monotonic()),
            )
        except (TimeoutError, _wf.NumericV2EvaluatorError) as exc:
            raise _wf.NumericV2ActorOutputError("numeric_v2_transition_review_failed") from exc
        if not approved:
            raise _wf.NumericV2ActorOutputError("numeric_v2_transition_review_failed")
        route = runtime.engine.preview_route(current.session.current_node_id, current.session.metrics,
                                             facts=current.session.story_state["facts"])
        contract = {"route_id": contract["route_id"], "kind": "reviewed_proposal", "offer": offer,
                    "target_node_id": route["target_node_id"], "revision": outcome.session.revision}
    outcome, performance = runtime.engine.finalize_transition_offer_state(
        outcome, performance, new_offer=True, invalidate_previous_offer=True)
    if contract.get("silent") is True:
        performance["transition_offer_source"] = "program_silent"
        outcome = replace(outcome, ledger_event={**outcome.ledger_event, "transition_offer_source": "program_silent"})
    outcome = replace(outcome, ledger_event={**outcome.ledger_event, "program_invitation": {
        **contract, "performance": performance["performance"], "visible_blocks": _wf.performance_content_blocks(performance),
        **({"revision": outcome.session.revision} if contract.get("silent") else {})}})
    async with _wf.character_config_mutation_lock:
        binding = ensure_current_binding(current.session)
        if dynamic and (_wf.actor_visible_profile(actor._character_profile()) != _wf.actor_visible_profile(generation_profile)
                or (binding.get("catgirl_name") == generation_binding.get("catgirl_name")
                    and binding.get("profile_hash", "") != generation_binding.get("profile_hash", ""))):
            # 长请求期间的人设变更不能让旧人设邀请以新卡版本落盘；仅比较Actor实际消费投影。
            raise ValueError("catgirl_profile_changed_requires_retry")
        refreshed_binding = {**binding, "player_address": current.session.catgirl_binding.get("player_address", "")}
        outcome = replace(outcome, session=replace(outcome.session, catgirl_binding=refreshed_binding))
        async with runtime.story_session_guard():
            if before_commit is not None:
                await before_commit()
            stored = await runtime.commit_turn(outcome, performance)
    return _wf.NumericV2TurnWorkflowResult(stored, outcome, performance, binding, {"completed": True})


def _log_workflow_timing(session_id, revision, diagnostics):
    # Reviews can quote private player/candidate text. Ordinary logs accept only these
    # numeric timings, counters and flags; detailed diagnostics stay with the caller.
    from . import numeric_v2_workflow as _wf
    log_diagnostics = {
        key: diagnostics[key]
        for key in (
            "evaluator_model_attempts", "actor_generation_attempts", "actor_provider_calls",
            "actor_suggestion_fill_attempts", "actor_suggestion_fill_provider_calls",
            "actor_suggestion_refill_after_review_attempts",
            "transition_judge_calls", "progress_review_calls", "dispute_review_attempts", "semantic_rewrite_attempts",
            "completion_fact_review_calls", "completion_fact_rewrite_attempts",
            "transition_cancellations", "missed_initiation_recoveries", "unsafe_suggestions_removed",
            "recovered_ordinary_drafts_reused",
            "authored_transition_recoveries",
            "authored_invitation_recoveries",
            "contract_warning_count",
            "committed_ending_review_skips",
            "dispute_review_skipped_high_confidence_body",
            "dispute_review_skipped_unsafe_offer_buttons",
            "dispute_review_skipped_contract_offer",
            "dispute_review_deferred_offer_repair",
            "explicit_player_movement_flags_cleared",
            "actor_repeated_output_retry_aborted",
            "player_action_projection_conflicts", "player_action_projection_safe_degrades",
            "invalid_offer_local_crops", "invalid_scene_update_local_crops",
            "transition_judge_degraded", "dispute_review_degraded", "semantic_review_fallback",
            "evaluator_degraded", "completed",
            "ordinary_turn_combined",
        )
        if type(diagnostics.get(key)) in (int, bool)
    }
    log_diagnostics["timings_ms"] = {
        key: value for key, value in diagnostics.get("timings_ms", {}).items()
        if type(value) in (int, float)
    }
    log_diagnostics["latency"] = diagnostics["latency"]
    _wf.logger.info(
        "Numeric v2 workflow timing: session_id=%s revision=%s diagnostics=%s",
        session_id,
        revision,
        log_diagnostics,
    )


async def _commit_program_delivery(*, runtime, current, outcome, performance, ensure_current_binding,
                                   before_commit, actor, generation_binding, generation_profile, diagnostics):
    """Use the normal identity, lifecycle and storage fences for model-free delivery."""
    from . import numeric_v2_workflow as _wf
    diagnostics.setdefault("timings_ms", {})
    started_at = _wf.time.monotonic()
    try:
        async with _wf.character_config_mutation_lock:
            binding = ensure_current_binding(current.session)
            if (_wf.actor_visible_profile(actor._character_profile()) != _wf.actor_visible_profile(generation_profile)
                    or binding.get("catgirl_name") == generation_binding.get("catgirl_name")
                    and binding.get("profile_hash", "") != generation_binding.get("profile_hash", "")):
                raise ValueError("catgirl_profile_changed_requires_retry")
            refreshed = {str(key): str(value) for key, value in binding.items()}
            refreshed["player_address"] = str(outcome.session.catgirl_binding.get("player_address") or "")
            outcome = replace(outcome, session=replace(outcome.session, catgirl_binding=refreshed))
            async with runtime.story_session_guard():
                if before_commit is not None:
                    await before_commit()
                stored = await runtime.commit_turn(outcome, performance)
        return stored, outcome, performance, binding
    finally:
        _wf._add_elapsed_ms(diagnostics, "commit_work", started_at)


def _checkpoint_invitation(runtime, current, turn):
    from . import numeric_v2_workflow as _wf
    if (_wf.numeric_v2_options.MODEL_REVIEWS_ENABLED
            or turn.input_source not in {"freeform", "suggestion"}
            or is_explicit_transition_deferral(turn.message)
            or not _wf.invitation_checkpoint_due(runtime.engine, current)):
        return None
    outcome = runtime.prepare_turn(current, turn, (), condition_narrations_enabled=False,
        scene_complete=_wf._committed_legacy_scene_ready(runtime.engine, current))
    recovered = _wf._authored_invitation_recovery(runtime, current, outcome, player_input=turn.message)
    if recovered is None:
        return None
    outcome, performance, contract = recovered
    outcome = replace(outcome, ledger_event={**outcome.ledger_event, "program_progress_invitation": True, "program_invitation": {
        **contract, "performance": performance["performance"],
        "visible_blocks": _wf.performance_content_blocks(performance),
    }})
    return outcome, performance
