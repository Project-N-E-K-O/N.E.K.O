"""Structured player-action and departure projection for Numeric v2 turns.

Replaces hand-rolled natural-language regex classification with structured
Runtime outcomes and Evaluator-supplied departure verdicts while preserving
wire-compatible normalization for historical persisted projections.
"""

from __future__ import annotations

from typing import Any, Mapping


PLAYER_ACTION_PROJECTION_SCHEMA = "neko.script.player_action_projection.numeric.v1"
PLAYER_DEPARTURE_STATES = frozenset({"none", "approaching_exit", "left_scene"})
_MAX_EVIDENCE_CHARS = 180
_MAX_ROWS = 8


def _evidence(text: Any) -> str:
    return " ".join(str(text or "").strip().split())[:_MAX_EVIDENCE_CHARS]


def normalize_player_departure_state(value: Any) -> str:
    """Return a valid structured departure state, defaulting unknown values to 'none'."""

    if isinstance(value, str) and value in PLAYER_DEPARTURE_STATES:
        return value
    return "none"


def project_player_action_result(
    message: str,
    *,
    revision: int = 0,
    transition_intent: str = "unclear",
    route_changed: bool = False,
    fact_operations: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]] = (),
    departure_state: str = "none",
    departure_quote: str = "",
) -> dict[str, Any]:
    """Generate a bounded player-action outcome projection without NL regexes.

    Structured departure verdicts (from the Evaluator) and Runtime transitions/fact
    operations are the sole sources of confirmed entries. Historical projections
    with legacy fields remain losslessly readable via ``normalize_player_action_projection``.
    """

    text = " ".join(str(message or "").strip().split())
    normalized_departure = normalize_player_departure_state(departure_state)
    quote = _evidence(departure_quote) if isinstance(departure_quote, str) and departure_quote.strip() else _evidence(text)

    confirmed: list[dict[str, Any]] = []
    if normalized_departure == "left_scene" and quote:
        confirmed.append({
            "kind": "leave_current_scene",
            "status": "completed",
            "source": "player_input",
            "evidence_quote": quote,
        })
    elif normalized_departure == "approaching_exit" and quote:
        confirmed.append({
            "kind": "approach_scene_exit",
            "status": "performed",
            "source": "player_input",
            "evidence_quote": quote,
        })

    if route_changed and transition_intent in {"accept", "initiate"}:
        confirmed.append({
            "kind": "transition_committed",
            "status": "completed",
            "source": "runtime_transition",
        })
    for operation in fact_operations or ():
        if not isinstance(operation, Mapping):
            continue
        key = str(operation.get("key") or "").strip()
        if not key:
            continue
        confirmed.append({
            "kind": "runtime_result",
            "status": "confirmed",
            "source": "runtime_fact",
            "fact_key": key,
            "value": operation.get("value"),
        })

    confirmed = confirmed[:_MAX_ROWS]
    return {
        "schema": PLAYER_ACTION_PROJECTION_SCHEMA,
        "source_revision": int(revision) if isinstance(revision, int) and not isinstance(revision, bool) else 0,
        "confirmed_actions": confirmed,
        "future_references": [],
        "has_confirmed_player_action": any(
            row.get("source") == "player_input" for row in confirmed
        ),
        "player_left_current_scene": any(
            row.get("kind") == "leave_current_scene" for row in confirmed
        ),
        "player_departure_pending": any(
            row.get("kind") == "approach_scene_exit" for row in confirmed
        ),
    }


def normalize_player_action_projection(value: Any) -> dict[str, Any]:
    """Validate and copy the projection for Ledger/Prompt consumption, rejecting externally injected free-form fields."""

    if not isinstance(value, Mapping) or value.get("schema") != PLAYER_ACTION_PROJECTION_SCHEMA:
        return project_player_action_result("")
    confirmed = value.get("confirmed_actions")
    future = value.get("future_references")
    if not isinstance(confirmed, list) or not isinstance(future, list):
        return project_player_action_result("")
    normalized_confirmed: list[dict[str, Any]] = []
    for row in confirmed[:_MAX_ROWS]:
        if not isinstance(row, Mapping):
            continue
        item: dict[str, Any] = {
            "kind": str(row.get("kind") or ""),
            "status": str(row.get("status") or ""),
            "source": str(row.get("source") or ""),
        }
        for key in ("action_term", "evidence_quote", "fact_key"):
            if row.get(key) is not None and str(row.get(key) or ""):
                item[key] = _evidence(row.get(key))
        if "value" in row and isinstance(row.get("value"), (bool, int, str)):
            item["value"] = row.get("value")
        if item["kind"] and item["status"] and item["source"]:
            normalized_confirmed.append(item)
    normalized_future: list[dict[str, Any]] = []
    for row in future[:_MAX_ROWS]:
        if not isinstance(row, Mapping):
            continue
        item = {
            "kind": str(row.get("kind") or ""),
            "status": str(row.get("status") or ""),
            "source": str(row.get("source") or ""),
        }
        if row.get("evidence_quote"):
            item["evidence_quote"] = _evidence(row.get("evidence_quote"))
        if item["kind"] and item["status"] and item["source"]:
            normalized_future.append(item)
    return {
        "schema": PLAYER_ACTION_PROJECTION_SCHEMA,
        "source_revision": (
            value.get("source_revision")
            if type(value.get("source_revision")) is int and value.get("source_revision") >= 0
            else 0
        ),
        "confirmed_actions": normalized_confirmed,
        "future_references": normalized_future,
        "has_confirmed_player_action": any(
            row.get("source") == "player_input" for row in normalized_confirmed
        ),
        "player_left_current_scene": any(
            row.get("kind") == "leave_current_scene" for row in normalized_confirmed
        ),
        "player_departure_pending": any(
            row.get("kind") == "approach_scene_exit" for row in normalized_confirmed
        ),
    }


def player_action_projection_for_prompt(value: Any) -> dict[str, Any]:
    """Project input actions and authorized transitions without treating draft facts as confirmation."""

    projection = normalize_player_action_projection(value)
    projection["confirmed_actions"] = [
        row for row in projection["confirmed_actions"]
        if not (row["kind"] == "runtime_result" and row["source"] == "runtime_fact")
    ]
    return projection


def reference_player_action_input(projection: dict[str, Any], player_input: str) -> str:
    """Replace exact copies in a detached prompt projection and explain any references."""

    rule = ""
    if player_input:
        for row in (*projection["confirmed_actions"], *projection["future_references"]):
            if row.get("source") == "player_input" and row.get("evidence_quote") == player_input:
                row.pop("evidence_quote")
                row["evidence_ref"] = "player_input"
                rule = "evidence_ref 取 player_input 原话。"
    return rule


__all__ = [
    "PLAYER_ACTION_PROJECTION_SCHEMA",
    "PLAYER_DEPARTURE_STATES",
    "normalize_player_action_projection",
    "normalize_player_departure_state",
    "player_action_projection_for_prompt",
    "project_player_action_result",
    "reference_player_action_input",
]
