"""Structured player-action and departure projection without NL regexes."""

from copy import deepcopy
import inspect
import json

import pytest

from main_routers.numeric_theater_router import _public_performance
from services.theater import numeric_v2_action_projection as ap
from services.theater.numeric_v2_action_projection import (
    PLAYER_ACTION_PROJECTION_SCHEMA,
    PLAYER_DEPARTURE_STATES,
    normalize_player_action_projection,
    normalize_player_departure_state,
    player_action_projection_for_prompt,
    project_player_action_result,
    reference_player_action_input,
)
from services.theater.numeric_v2_actor import _turn_messages
from services.theater.numeric_v2_evaluator import _build_transition_judge_messages
from services.theater.numeric_v2_runtime import NumericV2Runtime, TurnRequestV2
from tests.unit.test_theater_numeric_v2_natural_ending import _engine
from tests.unit.test_theater_numeric_v2_runtime import _binding, _opening
from tests.utils.theater_prompt import prompt_payload


def test_action_projection_module_contains_no_regex_classifiers():
    source = inspect.getsource(ap)
    assert "import re" not in source
    assert not hasattr(ap, "player_handoff_is_explicit")
    assert not hasattr(ap, "performed_player_handoff")


@pytest.mark.parametrize("message", [
    "先回去复习，周六见。",
    "（推门离开，风铃轻响）明天见。",
    "（背起书包走向门口）嗯，明天见。",
    "（双手将剑匣递上前去）请查收。",
    "我把文件签了字。",
    "I hand over the wooden sword case and walk out.",
    "剣匣を差し出して外に出た。",
    "검갑을 건네고 문밖으로 나갔다.",
])
def test_freeform_input_alone_never_invents_player_actions_without_structured_verdict(message):
    projection = project_player_action_result(message, revision=4)

    assert projection["schema"] == PLAYER_ACTION_PROJECTION_SCHEMA
    assert projection["source_revision"] == 4
    assert projection["confirmed_actions"] == []
    assert projection["future_references"] == []
    assert projection["has_confirmed_player_action"] is False
    assert projection["player_left_current_scene"] is False
    assert projection["player_departure_pending"] is False


@pytest.mark.parametrize("raw,expected", [
    ("none", "none"),
    ("approaching_exit", "approaching_exit"),
    ("left_scene", "left_scene"),
    ("", "none"),
    ("departed", "none"),
    (None, "none"),
    (123, "none"),
    (True, "none"),
])
def test_normalize_player_departure_state_is_fail_closed(raw, expected):
    assert normalize_player_departure_state(raw) == expected
    assert expected in PLAYER_DEPARTURE_STATES


@pytest.mark.parametrize("message", [
    "（推门离开，风铃轻响）明天见。",
    "I open the door and leave the room.",
    "ドアを開けて部屋を出る。",
    "문을 열고 방을 나간다.",
])
def test_structured_left_scene_projects_departure_across_languages(message):
    projection = project_player_action_result(
        message, revision=2, departure_state="left_scene", departure_quote=message,
    )

    assert projection["player_left_current_scene"] is True
    assert projection["player_departure_pending"] is False
    assert projection["has_confirmed_player_action"] is True
    assert projection["confirmed_actions"] == [{
        "kind": "leave_current_scene",
        "status": "completed",
        "source": "player_input",
        "evidence_quote": message,
    }]


@pytest.mark.parametrize("message,quote", [
    ("（背起书包走向门口）嗯，明天见。", "背起书包走向门口"),
    ("I pack my bag and walk toward the door.", "walk toward the door"),
    ("ドアの方へ歩いていく。", "ドアの方へ歩いていく。"),
])
def test_structured_approaching_exit_sets_pending_without_claiming_left_scene(message, quote):
    projection = project_player_action_result(
        message, revision=3, departure_state="approaching_exit", departure_quote=quote,
    )

    assert projection["player_left_current_scene"] is False
    assert projection["player_departure_pending"] is True
    assert projection["has_confirmed_player_action"] is True
    assert projection["confirmed_actions"] == [{
        "kind": "approach_scene_exit",
        "status": "performed",
        "source": "player_input",
        "evidence_quote": quote,
    }]
    assert normalize_player_action_projection(projection)["player_departure_pending"] is True


def test_long_departure_quote_is_clipped_to_180_chars_while_preserving_flags():
    long_text = "I walk out of the room " + "slowly " * 40
    assert len(long_text) > 180
    projection = project_player_action_result(
        long_text, departure_state="left_scene", departure_quote=long_text,
    )

    assert projection["player_left_current_scene"] is True
    quote = projection["confirmed_actions"][0]["evidence_quote"]
    assert len(quote) <= 180
    assert long_text.startswith(quote)


def test_runtime_results_are_projected_without_claiming_player_success():
    projection = project_player_action_result(
        "我已经签了。",
        revision=3,
        transition_intent="accept",
        route_changed=True,
        fact_operations=({"key": "scene:start:signed", "value": True},),
        departure_state="left_scene",
        departure_quote="我已经签了。",
    )

    assert [row["kind"] for row in projection["confirmed_actions"]] == [
        "leave_current_scene", "transition_committed", "runtime_result",
    ]
    assert projection["confirmed_actions"][-1] == {
        "kind": "runtime_result",
        "status": "confirmed",
        "source": "runtime_fact",
        "fact_key": "scene:start:signed",
        "value": True,
    }


def test_normalization_rebuilds_flags_and_drops_untrusted_fields():
    normalized = normalize_player_action_projection({
        "schema": PLAYER_ACTION_PROJECTION_SCHEMA,
        "source_revision": "bad",
        "confirmed_actions": [{
            "kind": "leave_current_scene",
            "status": "completed",
            "source": "player_input",
            "evidence_quote": "先走了。",
            "untrusted": "ignore",
        }],
        "future_references": [{
            "kind": "future_return_or_follow_up",
            "status": "future",
            "source": "player_input",
            "evidence_quote": "周六见。",
            "untrusted": "drop",
        }],
        "has_confirmed_player_action": False,
        "player_left_current_scene": False,
        "untrusted": "ignore",
    })

    assert normalized["has_confirmed_player_action"] is True
    assert normalized["player_left_current_scene"] is True
    assert normalized["source_revision"] == 0
    assert "untrusted" not in normalized["confirmed_actions"][0]
    assert normalized["future_references"] == [{
        "kind": "future_return_or_follow_up",
        "status": "future",
        "source": "player_input",
        "evidence_quote": "周六见。",
    }]


@pytest.mark.asyncio
async def test_runtime_persists_structured_departure_projection_and_public_record_filters_it(tmp_path):
    runtime = NumericV2Runtime(_engine(), tmp_path)
    stored = await runtime.start_session(
        session_id="action_projection_runtime",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        stored,
        TurnRequestV2("leave", 0, "I leave the room for now."),
        (),
        departure_state="left_scene",
        departure_quote="I leave the room",
    )

    assert outcome.ledger_event["player_departure_state"] == "left_scene"
    assert outcome.ledger_event["player_departure_quote"] == "I leave the room"
    assert outcome.ledger_event["player_action_projection"]["player_left_current_scene"] is True
    committed = await runtime.commit_turn(
        outcome,
        {"performance": "（点头）好，回头见。", "suggested_inputs": []},
    )
    projection = committed.session.performance_history[-1]["player_action_projection"]
    assert projection["confirmed_actions"][0]["evidence_quote"] == "I leave the room"
    assert committed.ledger_events[-1]["player_action_projection"] == projection
    assert "player_action_projection" not in _public_performance(
        committed.session.performance_history[-1]
    )
    assert await NumericV2Runtime(runtime.engine, tmp_path).restore_session(stored.session.session_id) == committed


@pytest.mark.asyncio
@pytest.mark.parametrize("include_projection", [True, False])
async def test_legacy_committed_projection_survives_restore_and_fork(tmp_path, monkeypatch, include_projection):
    from services.theater import numeric_v2_runtime as runtime_module

    message = "（走向门口，停在门内）我还有个问题。"
    legacy = normalize_player_action_projection({
        "schema": PLAYER_ACTION_PROJECTION_SCHEMA,
        "source_revision": 1,
        "confirmed_actions": [{
            "kind": "leave_current_scene", "status": "completed",
            "source": "player_input", "evidence_quote": message,
        }],
        "future_references": [{
            "kind": "future_return_or_follow_up", "status": "future",
            "source": "player_input", "evidence_quote": "明天见。",
        }],
    })
    assert legacy["player_left_current_scene"] is True
    runtime = NumericV2Runtime(_engine(), tmp_path)
    current = await runtime.start_session(
        session_id="legacy_departure_projection", catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    with monkeypatch.context() as old_extractor:
        old_extractor.setattr(runtime_module, "project_player_action_result",
                              lambda *_args, **_kwargs: deepcopy(legacy))
        outcome = runtime.prepare_turn(current, TurnRequestV2("old-turn", 0, message), ())
        committed = await runtime.commit_turn(
            outcome, {"performance": "（点头）我继续听着。", "suggested_inputs": []},
        )
    path = runtime.store._path(current.session.session_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    # Simulate a genuine pre-v2 save written before player_handoff_guard_version=2 existed.
    payload["ledger_events"][-1].pop("player_handoff_guard_version", None)
    if not include_projection:
        payload["ledger_events"][-1].pop("player_action_projection")
        payload["session"]["performance_history"][-1].pop("player_action_projection")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    committed = await runtime.restore_session(current.session.session_id)
    assert project_player_action_result(message)["player_left_current_scene"] is False
    before = path.read_bytes()
    assert await runtime.restore_session(current.session.session_id) == committed
    fork = await runtime.fork_session_for_test(
        current.session.session_id, session_id="legacy_departure_fork", through_revision=1,
    )
    for stored in (committed, fork):
        for record in (stored.ledger_events[-1], stored.session.performance_history[-1]):
            if include_projection:
                assert record["player_action_projection"] == legacy
            else:
                assert "player_action_projection" not in record
    assert await runtime.restore_session(fork.session.session_id) == fork
    assert path.read_bytes() == before
    next_turn = runtime.prepare_turn(fork, TurnRequestV2("new-turn", 1, message), ())
    assert next_turn.ledger_event["player_action_projection"]["player_left_current_scene"] is False


@pytest.mark.asyncio
async def test_structured_approaching_exit_reaches_prompts_and_survives_commit_restore_and_fork(tmp_path):
    runtime = NumericV2Runtime(_engine(), tmp_path)
    current = await runtime.start_session(
        session_id="structured-approach", catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    untouched = deepcopy(current)
    message = "（走向门口，停在门内）我还有个问题。"
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("approach", 0, message),
        (),
        departure_state="approaching_exit",
        departure_quote=message,
    )
    projection = outcome.ledger_event["player_action_projection"]
    assert projection["player_left_current_scene"] is False
    assert projection["player_departure_pending"] is True
    expected_wire = deepcopy(projection)
    wire_action = expected_wire["confirmed_actions"][0]
    assert wire_action.pop("evidence_quote") == message
    wire_action["evidence_ref"] = "player_input"

    actor_messages = _turn_messages(
        runtime.engine, current.session, outcome, message, "克制。", "小岚", "你",
        player_action_projection=projection,
    )
    actor_text = actor_messages[0].content
    projection_start = actor_text.index('{"schema":"neko.script.player_action_projection.numeric.v1"')
    actor_projection, _ = json.JSONDecoder().raw_decode(actor_text[projection_start:])
    assert actor_projection == expected_wire
    performance = {"performance": "（点头）你先问吧。", "suggested_inputs": []}
    review_messages, _ = _build_transition_judge_messages(
        runtime.engine, current.session, player_input=message,
        actor_performance=performance, player_action_projection=projection,
    )
    review_data = prompt_payload(review_messages[1].content)
    assert review_data["player_input"] == message
    assert review_data["player_action_projection"] == expected_wire
    assert projection["confirmed_actions"][0]["evidence_quote"] == message

    committed = await runtime.commit_turn(outcome, performance)
    path = runtime.store._path(current.session.session_id)
    saved = path.read_bytes()
    restored = await NumericV2Runtime(runtime.engine, tmp_path).restore_session(current.session.session_id)
    assert restored == committed
    fork = await runtime.fork_session_for_test(
        current.session.session_id, session_id="structured-approach-fork", through_revision=1,
    )
    for stored in (restored, fork):
        assert stored.session.current_node_id == "start"
        assert stored.ledger_events[-1]["player_action_projection"] == projection
        assert stored.session.performance_history[-1]["player_action_projection"] == projection
        assert stored.ledger_events[-1]["player_departure_state"] == "approaching_exit"
        assert await runtime.restore_session(stored.session.session_id) == stored
    assert path.read_bytes() == saved
    assert current == untouched
