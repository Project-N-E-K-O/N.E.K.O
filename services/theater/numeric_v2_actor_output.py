"""Numeric v2 Actor plain-text comparison and output-contract validation."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

from difflib import SequenceMatcher
import json
import re
from typing import Any, Mapping

from .numeric_v2_action_projection import normalize_player_departure_state
from .numeric_v2_json import strip_single_json_fence
from .numeric_v2_performance import mixed_performance_blocks, valid_mixed_performance_policy
from .numeric_v2_transition_text import is_placeholder_accept_input


_PROMPT_FRAME = re.compile(r"======(?:以下为|以上为)[^=\r\n]+======")


def _strip_inline_markdown(value: str) -> str:
    """Visible performance is a plain-text protocol; remove incidental inline Markdown markers from model output."""  # noqa: DOCSTRING_CJK

    # Check the cleaned text: removing markers can complete a frame such as
    # ======**以下为角色设定**======.
    value = value.replace("**", "").replace("__", "").replace("`", "")
    if _PROMPT_FRAME.search(value):
        raise NumericV2ActorOutputError("numeric_v2_actor_prompt_boundary_leak")
    return value


def _without_standalone_transition_offer(body: str, offer: str, *, dialogue_policy: str) -> str | None:
    """Keep a valid local body when a separately identified final invitation can be removed."""

    if not offer or not body.endswith(offer):
        return None
    before = body.removesuffix(offer)
    if not before.rstrip(" \t").endswith(("\n", "。", "！", "？", ".", "!", "?")):
        return None
    remaining = before.rstrip()
    return remaining if valid_mixed_performance_policy({"performance": remaining}, dialogue_policy) else None


class NumericV2ActorError(RuntimeError):
    """The Actor could not provide performance text that can be submitted."""  # noqa: DOCSTRING_CJK


class NumericV2ActorUnavailableError(NumericV2ActorError):
    """The Actor's model configuration is currently unavailable."""  # noqa: DOCSTRING_CJK


class NumericV2ActorOutputError(NumericV2ActorError):
    """The Actor's response failed deterministic output-contract validation."""  # noqa: DOCSTRING_CJK


def _sentence_units(value: Any) -> list[str]:
    """Split performance text into complete sentences so working memory does not leave a half-sentence that could prompt the model to continue it."""  # noqa: DOCSTRING_CJK

    text = str(value or "").strip()
    if not text:
        return []
    units: list[str] = []
    start = 0
    # A closing quote belongs to the sentence it closes. It must not become
    # a standalone unit that deduplication can remove from verbatim evidence.
    for ending in re.finditer(r"""[。！？!?][”’」』）)"']*|\n""", text):
        unit = text[start:ending.end()].strip()
        if unit:
            units.append(unit)
        start = ending.end()
    tail = text[start:].strip()
    if tail:
        units.append(tail)
    return units


def _normalized_comparison_text(value: Any) -> str:
    """Remove whitespace and punctuation that do not affect semantic comparison; preserve negation and body text."""  # noqa: DOCSTRING_CJK

    return "".join(
        character
        for character in str(value or "")
        if character.isalnum() or character == "_"
    ).casefold()


def _text_is_covered(
    value: Any,
    references: list[str],
) -> bool:
    """Check whether any complete reference sentence already covers a text."""  # noqa: DOCSTRING_CJK

    candidate = _normalized_comparison_text(value)
    if not candidate:
        return False
    for reference in references:
        normalized_reference = _normalized_comparison_text(reference)
        if not normalized_reference:
            continue
        if candidate in normalized_reference or normalized_reference in candidate:
            return True
        matcher = SequenceMatcher(None, candidate, normalized_reference)
        ratio = matcher.ratio()
        if ratio >= 0.55:
            return True
        if (
            ratio >= 0.32
            and matcher.find_longest_match().size >= 3
        ):
            return True
    return False


def _require_block_types(
    blocks: list[dict[str, str]],
    *,
    narration: bool = False,
    dialogue: bool = False,
) -> None:
    """Check whether mixed body text includes the action and dialogue required by the current stage."""  # noqa: DOCSTRING_CJK

    types = {block["type"] for block in blocks}
    if narration and "action" not in types:
        raise NumericV2ActorOutputError("numeric_v2_actor_narration_required")
    if dialogue and "dialogue" not in types:
        raise NumericV2ActorOutputError("numeric_v2_actor_dialogue_required")


def _close_unclosed_actions(text: str) -> str:
    """Close a micro-action the model left open before the next one starts.

    Models occasionally write "(action one ... (action two) dialogue": the first parenthesis
    is never closed, so the whole draft was rejected. When an opener appears
    while another is still open, the open one ends right there. Nothing else is
    rewritten; anything still unbalanced stays invalid.
    """
    pairs = {"（": "）", "(": ")"}
    out: list[str] = []
    expected = ""
    for char in text:
        if expected and char in pairs:
            out.append(expected)
            expected = ""
        if char in pairs:
            expected = pairs[char]
        elif expected and char == expected:
            expected = ""
        out.append(char)
    if expected:
        # An unclosed final action runs to the end of the text.
        out.append(expected)
    return "".join(out)


def _parse_mixed_performance(
    value: Any,
    *,
    require_narration: bool,
    dialogue_policy: str = "required",
) -> str:
    """Validate the model's single mixed-body field; Session stores only the validated original order."""  # noqa: DOCSTRING_CJK

    if not isinstance(value, str) or not value.strip():
        raise NumericV2ActorOutputError("numeric_v2_actor_performance_invalid")
    text = _strip_inline_markdown(value.strip())
    blocks = mixed_performance_blocks(text)
    if not blocks:
        text = _close_unclosed_actions(text)
        blocks = mixed_performance_blocks(text)
    if not blocks:
        raise NumericV2ActorOutputError("numeric_v2_actor_performance_invalid")
    if dialogue_policy not in {"required", "optional", "forbidden"}:
        raise NumericV2ActorOutputError("numeric_v2_actor_dialogue_policy_invalid")
    _require_block_types(
        blocks,
        narration=require_narration,
        dialogue=dialogue_policy == "required",
    )
    if (
        dialogue_policy == "forbidden"
        and any(block["type"] == "dialogue" for block in blocks)
    ):
        raise NumericV2ActorOutputError("numeric_v2_actor_dialogue_forbidden")
    return text


def _parse_transition_performance(
    value: Any,
    *,
    dialogue_policy: str = "required",
    allow_empty: bool = False,
) -> str:
    """Support the legacy action/dialogue object that the model occasionally returns for a split scene transition."""  # noqa: DOCSTRING_CJK

    if (allow_empty and dialogue_policy in {"optional", "forbidden"}
            and isinstance(value, str) and not value.strip()):
        return ""
    if isinstance(value, Mapping) and set(value) == {"action", "dialogue"}:
        action = value.get("action")
        dialogue = value.get("dialogue")
        if not isinstance(action, str) or not isinstance(dialogue, str):
            raise NumericV2ActorOutputError("numeric_v2_actor_performance_invalid")
        # Normalize only deterministic legacy shapes here; do not rewrite body text or make a second Actor call.
        normalized_action = action.strip()
        if normalized_action.startswith("(") and normalized_action.endswith(")"):
            normalized_action = "（" + normalized_action[1:-1] + "）"
        elif normalized_action and not (normalized_action.startswith("（") and normalized_action.endswith("）")):
            normalized_action = "（" + normalized_action + "）"
        value = normalized_action + dialogue.strip()
    return _parse_mixed_performance(
        value,
        require_narration=False,
        dialogue_policy=dialogue_policy,
    )


def _parse_scene_narration(value: Any, *, allow_empty: bool = False) -> str:
    """Only beats explicitly permitted by the runtime contract may be empty; openings and other narration must remain non-empty."""  # noqa: DOCSTRING_CJK

    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise NumericV2ActorOutputError("numeric_v2_actor_scene_narration_invalid")
    return _strip_inline_markdown(value.strip())


def _parse_scene_update(value: Any) -> str:
    """Ordinary-turn scene updates continue to use narration storage; an empty string is equivalent to omitting the optional field."""  # noqa: DOCSTRING_CJK

    if not isinstance(value, str):
        raise NumericV2ActorOutputError("numeric_v2_actor_scene_narration_invalid")
    return _strip_inline_markdown(value.strip())


def _normalize_suggestion_quotes(value: str) -> str:
    """Normalize paired English double quotes to Chinese quotation marks to prevent visual drift in suggested input formatting."""  # noqa: DOCSTRING_CJK

    if not value or value.count('"') == 0 or value.count('"') % 2:
        return value
    opening = True
    normalized: list[str] = []
    for char in value:
        if char != '"':
            normalized.append(char)
            continue
        normalized.append("“" if opening else "”")
        opening = not opening
    return "".join(normalized)


def _parse_actor_suggestions(
    value: Any,
    *,
    diagnostics: dict[str, int] | None = None,
) -> list[str]:
    """Parse player inputs generated in the same Actor response; on malformed formatting, fall back only for recommendations and preserve valid body text."""  # noqa: DOCSTRING_CJK

    parse_counts = {
        "container_invalid": 0,
        "too_many_items": 0,
        "empty_item": 0,
        "too_long_item": 0,
        "duplicate_item": 0,
        "placeholder_item": 0,
        "mixed_shape_invalid": 0,
        "action_owner_invalid": 0,
        "accepted_items": 0,
        "insufficient_valid_items": 0,
    }
    if not isinstance(value, list):
        parse_counts["container_invalid"] = 1
        if diagnostics is not None:
            diagnostics.clear()
            diagnostics.update(parse_counts)
        return []
    if len(value) > 3:
        # The recommended contract is 1–3 items. If there are more, keep the first three instead of discarding the entire result: these are valid buttons written by the actor,
        # and discarding them would needlessly trigger another recommendation call (or leave all buttons empty). Only trim deterministically;
        # do not invent content for the model.
        parse_counts["too_many_items"] = 1
        value = value[:3]
    parsed: list[str] = []
    for item in value:
        # Plain dialogue is a valid input, but arbitrary JSON values must not
        # become sendable speech through str() coercion.
        if not isinstance(item, str):
            parse_counts["mixed_shape_invalid"] += 1
            continue
        text = _normalize_suggestion_quotes(item.strip())
        if _PROMPT_FRAME.search(text):
            parse_counts["mixed_shape_invalid"] += 1
            continue
        # Recommendations are shown directly and can be sent with one click, so template placeholders must not leak to the player; the caller retains the body text.
        if not text:
            parse_counts["empty_item"] += 1
            continue
        if len(text) > 120:
            parse_counts["too_long_item"] += 1
            continue
        if text in parsed:
            parse_counts["duplicate_item"] += 1
            continue
        if "[" in text or "]" in text or is_placeholder_accept_input(text):
            parse_counts["placeholder_item"] += 1
            continue
        blocks = mixed_performance_blocks(text)
        if [block.get("type") for block in blocks] not in (
            ["dialogue"], ["action"], ["action", "dialogue"],
        ):
            parse_counts["mixed_shape_invalid"] += 1
            continue
        # Match only the four format labels at a block's start, either complete
        # or explicitly wrapped/delimited. Mentions inside real dialogue remain
        # valid; reject the item rather than guessing text after a label.
        format_label = r"(?:玩家动作|玩家对白|动作|对白)"
        if any(re.match(
            rf"(?:{format_label}(?:$|\s*[:：])|【{format_label}】"
            rf"|\*\*{format_label}\*\*|“{format_label}”\s*[:：])",
            block["text"],
        ) for block in blocks):
            parse_counts["placeholder_item"] += 1
            continue
        # suggested_inputs will later be stored by the program as player_input/input_text,
        # so Chinese actions may naturally omit "I"; reject only cases that explicitly make a third party the action's subject.
        # Addressing "you" in dialogue is valid and is not an action ownership claim.
        explicit_nonplayer_prefixes = (
            "你",
            "您",
            "她",
            "他",
            "猫娘",
            "女主",
            "男主",
            "环境",
        )
        if any(block["type"] == "action" and block["text"].startswith(explicit_nonplayer_prefixes)
               for block in blocks):
            parse_counts["action_owner_invalid"] += 1
            continue
        parsed.append(text)
        parse_counts["accepted_items"] += 1
    # One usable choice already satisfies the generic count contract. A concrete
    # invitation's acceptance/alternative needs remain the Actor filler's separate
    # responsibility; this parser does not infer semantic safety from the count.
    if not parsed:
        parse_counts["insufficient_valid_items"] = 1
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update(parse_counts)
    return parsed


def _parse_transition_offered(value: Any) -> bool:
    """Validate whether the Actor declares a concrete next step in visible body text; do not infer natural language here."""  # noqa: DOCSTRING_CJK

    if not isinstance(value, bool):
        raise NumericV2ActorOutputError("numeric_v2_actor_transition_offered_invalid")
    return value


def _parse_actor_fact_candidates(
    value: Any,
    *,
    expected: bool = False,
    diagnostics: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Preserve Actor candidates; missing or malformed values only trigger fallback and increment a counter, without rerunning the body for auxiliary fields."""  # noqa: DOCSTRING_CJK

    parse_counts = {
        "expected": int(expected),
        "missing": 0,
        "invalid": 0,
        "accepted_items": 0,
    }
    if value is None:
        parse_counts["missing"] = int(expected)
        parsed: list[dict[str, Any]] = []
    elif not isinstance(value, list) or len(value) > 16:
        parse_counts["invalid"] = 1
        parsed = []
    elif any(not isinstance(item, Mapping) for item in value):
        parse_counts["invalid"] = 1
        parsed = []
    else:
        parsed = [dict(item) for item in value]
        parse_counts["accepted_items"] = len(parsed)
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update(parse_counts)
    return parsed


def _parse_output(
    content: Any,
    *,
    opening_required: bool = False,
    transition_required: bool = False,
    transition_tail_only: bool = False,
    bridge_required: bool = True,
    dialogue_policy: str = "required",
    source_dialogue_policy: str = "required",
    target_dialogue_policy: str = "required",
    natural_ending: bool = False,
    single_ending_response: bool | None = None,
    entry_narration: bool = False,
    suggestions_only: bool = False,
    transition_suggestions_only: bool = False,
    suggestion_diagnostics: dict[str, int] | None = None,
    fact_candidates_expected: bool = False,
    fact_candidate_diagnostics: dict[str, int] | None = None,
    reinvitation_only: bool = False,
    fixed_entry_only: bool = False,
    author_entry_choices: bool = False,
    suppress_transition_offer: bool = False,
    ordinary_entry_bridge: str = "",
    combined_evaluation: bool = False,
    combined_history_lookup: bool = False,
    entry_part: str = "",
    entry_trigger_required: bool = False,
    draft_provenance_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse one Actor response into the only valid opening, ordinary-turn, or scene-transition shape."""  # noqa: DOCSTRING_CJK

    if draft_provenance_sink is not None:
        draft_provenance_sink.clear()
    if not isinstance(content, str) or not content.strip():
        raise NumericV2ActorOutputError("numeric_v2_actor_empty_output")
    try:
        # As with the Evaluator, only unwrap one complete JSON fence; do not extract or repair fragments mixed with explanatory prose.
        payload = json.loads(strip_single_json_fence(content))
    except (TypeError, ValueError) as exc:
        raise NumericV2ActorOutputError("numeric_v2_actor_invalid_json") from exc
    if not isinstance(payload, dict):
        raise NumericV2ActorOutputError("numeric_v2_actor_fields_invalid")
    entry_trigger = ""
    if entry_trigger_required:
        if (not transition_required or not entry_narration or natural_ending or single_ending_response
                or fixed_entry_only or entry_part or opening_required or suggestions_only
                or transition_suggestions_only or reinvitation_only):
            raise NumericV2ActorOutputError("numeric_v2_actor_entry_trigger_mode_invalid")
        entry_trigger = _parse_scene_narration(payload.pop("target_entry_trigger", None), allow_empty=True)
    if entry_part:
        if entry_part == "prefix":
            required = {"bridge_scene_narration", "target_scene_narration"}
            if not transition_tail_only:
                required.add("source_performance")
            optional = ({"source_scene_narration"} if not transition_tail_only else set())
            optional |= {"fact_candidates"} if fact_candidates_expected else set()
            if not required <= set(payload) <= required | optional:
                raise NumericV2ActorOutputError("numeric_v2_actor_entry_fields_invalid")
            result = {
                "bridge_scene_narration": _parse_scene_narration(payload["bridge_scene_narration"], allow_empty=not bridge_required),
                "target_scene_narration": _parse_scene_narration(payload["target_scene_narration"], allow_empty=True),
            }
            if not transition_tail_only:
                result["source_performance"] = _parse_transition_performance(
                    payload["source_performance"], dialogue_policy=source_dialogue_policy, allow_empty=True)
                if "source_scene_narration" in payload:
                    narration = _parse_scene_update(payload["source_scene_narration"])
                    if narration:
                        result["source_scene_narration"] = narration
            if fact_candidates_expected:
                result["fact_candidates"] = _parse_actor_fact_candidates(
                    payload.get("fact_candidates"), expected=True, diagnostics=fact_candidate_diagnostics)
            return result
        if entry_part != "response" or set(payload) != {"target_performance", "suggested_inputs"}:
            raise NumericV2ActorOutputError("numeric_v2_actor_entry_fields_invalid")
        return {
            "target_performance": _parse_transition_performance(
                payload["target_performance"], dialogue_policy=target_dialogue_policy, allow_empty=True),
            "suggested_inputs": [] if author_entry_choices else _parse_actor_suggestions(
                payload["suggested_inputs"], diagnostics=suggestion_diagnostics),
        }
    evaluation = None
    if combined_evaluation:
        evaluation = payload.pop("turn_evaluation", None)
        required = {"scene_complete", "metric_changes", "fact_candidates"}
        allowed = (
            required
            | {"departure_attempt_quote", "player_departure_state"}
            | ({"history_query"} if combined_history_lookup else set())
        )
        if (not isinstance(evaluation, dict)
                or not required <= set(evaluation) <= allowed
                or not isinstance(evaluation.get("history_query", ""), str)
                or type(evaluation["scene_complete"]) is not bool
                or not isinstance(evaluation["metric_changes"], dict)
                or not isinstance(evaluation["fact_candidates"], list)):
            raise NumericV2ActorOutputError("numeric_v2_actor_turn_evaluation_invalid")
        # Normalize malformed optional departure metadata instead of discarding a valid Actor body.
        evaluation = dict(evaluation)
        if "departure_attempt_quote" in evaluation and not isinstance(evaluation["departure_attempt_quote"], str):
            evaluation["departure_attempt_quote"] = ""
        if "player_departure_state" in evaluation:
            evaluation["player_departure_state"] = normalize_player_departure_state(
                evaluation["player_departure_state"]
            )
    if reinvitation_only:
        # 先严格核对模型原始字段再归一化，不能删除越权建议/状态后把违规输出当作成功。
        if set(payload) != {"performance", "transition_offered"}:
            raise NumericV2ActorOutputError("numeric_v2_actor_fields_invalid")
        return {
            "performance": _parse_mixed_performance(
                payload["performance"], require_narration=False, dialogue_policy=dialogue_policy,
            ),
            "transition_offered": _parse_transition_offered(payload["transition_offered"]),
            # 仅为 Runtime 既有表现结构补空容器，不取得推荐或事实的生成权限。
            "suggested_inputs": [],
        }
    if transition_suggestions_only:
        # Supplemental transition recommendations return an accepted path in its own field, and code deterministically places it first;
        # this prevents the model from sorting a deferment such as "check first / look again" as the default accepted path.
        if set(payload) != {"accept_input", "alternative_inputs"}:
            raise NumericV2ActorOutputError("numeric_v2_actor_suggestions_invalid")
        alternatives = payload.get("alternative_inputs")
        if not isinstance(alternatives, list) or len(alternatives) not in {1, 2}:
            raise NumericV2ActorOutputError("numeric_v2_actor_suggestions_invalid")
        acceptance = payload.get("accept_input")
        if not isinstance(acceptance, str) or not _parse_actor_suggestions([acceptance]):
            raise NumericV2ActorOutputError("numeric_v2_actor_suggestions_invalid")
        suggestions = _parse_actor_suggestions(
            [acceptance, *alternatives],
            diagnostics=suggestion_diagnostics,
        )
        return {"suggested_inputs": suggestions}
    if suggestions_only:
        # The supplemental recommendation call may return only recommendation fields; body text never overwrites the previous valid result.
        if set(payload) != {"suggested_inputs"}:
            raise NumericV2ActorOutputError("numeric_v2_actor_suggestions_invalid")
        return {
            "suggested_inputs": _parse_actor_suggestions(
                payload.get("suggested_inputs"),
                diagnostics=suggestion_diagnostics,
            )
        }
    if opening_required:
        expected_fields = {"scene_narration", "performance"}
        # If recommendation or transition fields are missing, make one lightweight supplemental recommendation call; keep any valid body text.
        tolerated_fields = {*expected_fields, "suggested_inputs", "transition_offered"}
        # Optional fields degrade independently (missing suggestions == an invalid
        # container, missing transition_offered == False), so any subset is safe.
        if not expected_fields <= set(payload) <= tolerated_fields:
            raise NumericV2ActorOutputError("numeric_v2_actor_fields_invalid")
        result = {
            "scene_narration": _parse_scene_narration(payload.get("scene_narration")),
            "performance": _parse_mixed_performance(
                payload.get("performance"),
                require_narration=False,
                dialogue_policy=dialogue_policy,
            ),
        }
        result["suggested_inputs"] = [] if author_entry_choices else _parse_actor_suggestions(
            payload.get("suggested_inputs"),
            diagnostics=suggestion_diagnostics,
        )
        result["transition_offered"] = _parse_transition_offered(
            payload.get("transition_offered", False)
        )
        return result
    if transition_required:
        if transition_tail_only:
            expected = {"bridge_scene_narration", "target_scene_narration", "target_performance", "suggested_inputs"}
            if set(payload) != expected:
                raise NumericV2ActorOutputError("numeric_v2_actor_transition_tail_invalid")
            payload["source_performance"] = ""
            single_ending_response = False
        fact_fields = {"fact_candidates"} if fact_candidates_expected else set()
        if single_ending_response is None:
            single_ending_response = natural_ending and target_dialogue_policy in {"optional", "forbidden"}
        if single_ending_response:
            if "response_phase" in payload:
                fields = {"response_phase", "performance", "source_scene_narration",
                          "bridge_scene_narration", "target_scene_narration", "suggested_inputs"}
                if (not fields <= set(payload) <= fields | fact_fields
                        or payload["response_phase"] not in ("source_response", "target_opening", "none")
                        or not isinstance(payload["performance"], str)
                        or (payload["response_phase"] == "none" and payload["performance"].strip())):
                    raise NumericV2ActorOutputError("numeric_v2_actor_response_phase_invalid")
                phase = payload.pop("response_phase")
                response = payload.pop("performance")
                # An empty body under either playback marker is equivalent to none; normalize both slots to empty.
                has_response = bool(response.strip())
                payload["source_performance"] = response if has_response and phase == "source_response" else ""
                payload["target_performance"] = response if has_response and phase == "target_opening" else ""
            elif payload.get("source_performance") and payload.get("target_performance"):
                # Old one-response shapes remain readable; new generation cannot add a second reply.
                raise NumericV2ActorOutputError("numeric_v2_actor_transition_required")
        # Runtime still determines stages and order; narration is generated from real history, and a missing field must not fall back to author text that could replay a scene.
        expected_fields = {"source_performance", "target_performance",
                           "bridge_scene_narration", "target_scene_narration"}
        tolerated_fields = {*expected_fields, "suggested_inputs", "source_scene_narration", *fact_fields}
        if not expected_fields.issubset(payload) or set(payload) - tolerated_fields:
            raise NumericV2ActorOutputError("numeric_v2_actor_transition_required")
        result = {
            "bridge_scene_narration": _parse_scene_narration(
                payload.get("bridge_scene_narration"), allow_empty=not bridge_required,
            ),
            "target_scene_narration": _parse_scene_narration(
                payload.get("target_scene_narration"), allow_empty=entry_narration),
            "source_performance": "" if transition_tail_only else _parse_transition_performance(
                payload.get("source_performance"),
                dialogue_policy=source_dialogue_policy,
                allow_empty=True,
            ),
        }
        target_narration = result["target_scene_narration"]
        if entry_trigger:
            result["target_scene_narration"] = "\n".join(text for text in (
                result["target_scene_narration"], entry_trigger) if text)
        result["target_performance"] = _parse_transition_performance(
            payload.get("target_performance"), dialogue_policy=target_dialogue_policy,
            allow_empty=natural_ending or entry_narration,
        )
        # Source narration, like ordinary scene_update, may be omitted; preserve NPC wording rather than turning it into neko dialogue.
        if "source_scene_narration" in payload:
            narration = _parse_scene_update(payload["source_scene_narration"])
            if narration:
                result["source_scene_narration"] = narration
        if fixed_entry_only and payload.get("suggested_inputs", []) != []:
            # Check the raw container before recommendation normalization can drop invalid entries.
            raise NumericV2ActorOutputError("numeric_v2_actor_fixed_entry_only_fields_nonempty")
        result["suggested_inputs"] = [] if author_entry_choices else _parse_actor_suggestions(
            payload.get("suggested_inputs"),
            diagnostics=suggestion_diagnostics,
        )
        if fixed_entry_only and (
            result.get("target_scene_narration")
            or result.get("target_performance")
            or result["suggested_inputs"]
        ):
            # Explicit author mode: the program delivers the whole target entry. Never
            # silently drop a model-written target segment; the bounded retry must fix it.
            raise NumericV2ActorOutputError("numeric_v2_actor_fixed_entry_only_fields_nonempty")
        if fact_candidates_expected:
            result["fact_candidates"] = _parse_actor_fact_candidates(
                payload.get("fact_candidates"), expected=True, diagnostics=fact_candidate_diagnostics,
            )
        if entry_trigger_required and draft_provenance_sink is not None:
            draft_provenance_sink.update(
                target_scene_narration=target_narration,
                target_entry_trigger=entry_trigger,
            )
        return result
    required_fields = {"performance"}
    tolerated_fields = {
        *required_fields,
        "scene_update",
        "suggested_inputs",
        "transition_offered",
        "transition_offer",
        "fact_candidates",
    }
    # Every optional field is parsed independently below and degrades on its own
    # when absent, so any combination of them is a valid ordinary-turn shape.
    if not required_fields <= set(payload) <= tolerated_fields:
        raise NumericV2ActorOutputError("numeric_v2_actor_fields_invalid")
    body = payload.get("performance")
    offered = payload.get("transition_offered", False)
    published_offer = ""
    blocked_offer_attempt = False
    bridge_rejected = False
    if suppress_transition_offer:
        # A draft cannot publish an invitation when the program owns it or has no current exit.
        raw_offer = payload.get("transition_offer")
        blocked_offer_attempt = offered is True or bool(str(raw_offer or "").strip())
        if isinstance(body, str) and isinstance(raw_offer, str) and raw_offer.strip():
            # This suppressed field is only a deletion reference, never delivered.
            body = _without_standalone_transition_offer(
                _strip_inline_markdown(body.strip()), raw_offer.strip().replace("**", "").replace("__", "").replace("`", ""),
                dialogue_policy=dialogue_policy,
            ) or body
        offered = False
    elif "transition_offer" in payload:
        if not isinstance(payload["transition_offer"], str):
            raise NumericV2ActorOutputError("numeric_v2_actor_transition_offer_invalid")
        # Publish before deriving the existing flag. This proves delivery only;
        # it does not establish validity or authorize the player's next action.
        offer = _strip_inline_markdown(payload["transition_offer"]).strip()
        # Author planning text is a comparison reference, not Actor output.
        bridge = ordinary_entry_bridge.replace("**", "").replace("__", "").replace("`", "").strip()
        bridge_rejected = blocked_offer_attempt = bool(offer and offer == bridge)
        offered = bool(offer) and not bridge_rejected
        if isinstance(body, str):
            body = _strip_inline_markdown(body.strip())
            if blocked_offer_attempt:
                # The bridge is a future result, not a request for consent.
                body = _without_standalone_transition_offer(body, offer, dialogue_policy=dialogue_policy) or body
            elif offered and offer not in body:
                # The draft can put the same final invitation in both fields,
                # with different wording in the preceding acknowledgment.
                invitation = _sentence_units(offer)[-1]
                if invitation.endswith(("？", "?")) and len(_normalized_comparison_text(invitation)) >= 12:
                    for connector in ("", "那", "那么"):
                        local_body = _without_standalone_transition_offer(
                            body, connector + invitation, dialogue_policy=dialogue_policy,
                        )
                        if local_body is not None:
                            body = local_body
                            break
                body = "\n".join(part for part in (body, offer) if part)
            published_offer = offer if offered else ""
    result = {
        "performance": _parse_mixed_performance(
            body,
            # Ordinary turns allow dialogue only; dialogue is required, and the formatting layer should not force generation of parenthetical micro-actions.
            require_narration=False,
            dialogue_policy=dialogue_policy,
        ),
        "suggested_inputs": [] if blocked_offer_attempt else _parse_actor_suggestions(
            payload.get("suggested_inputs"),
            diagnostics=suggestion_diagnostics,
        ),
        "transition_offered": _parse_transition_offered(
            offered
        ),
    }
    if "transition_offer" in payload and not bridge_rejected:
        # Workflow consumes this before delivery/history; old payloads retain
        # their existing fallback behavior. A rejected bridge also leaves the
        # authored fallback eligible; it was neither a valid offer nor an omission.
        result["_transition_offer_provided"] = True
    if published_offer:
        result["_published_transition_offer"] = published_offer
    if "scene_update" in payload:
        # Runtime continues to use the existing scene_narration field, so the frontend and older Sessions need no new protocol branch.
        scene_update = _parse_scene_update(payload.get("scene_update"))
        if scene_update:
            result["scene_narration"] = scene_update
    result["fact_candidates"] = _parse_actor_fact_candidates(
        payload.get("fact_candidates"),
        expected=fact_candidates_expected,
        diagnostics=fact_candidate_diagnostics,
    )
    if combined_evaluation:
        # Internal workflow proposal, removed before history/HTTP delivery.
        result["_turn_evaluation"] = evaluation
    return result


__all__ = [
    "NumericV2ActorError",
    "NumericV2ActorOutputError",
    "NumericV2ActorUnavailableError",
]
