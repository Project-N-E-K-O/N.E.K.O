"""Validate Numeric v2 minimum turns, deterministic routes, and atomic persistence."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import gc
import json
import os
import time

import pytest

from services.theater import numeric_v2_archive, numeric_v2_maintenance, numeric_v2_store
from services.theater.numeric_v2_maintenance import audit_numeric_v2_storage
from services.theater.numeric_v2_registry import NumericV2PackageRegistry
from services.theater.numeric_v2_store import update_numeric_v2_character_bindings
from services.theater.numeric_v2_runtime import (
    apply_fact_ops,
    validate_fact_candidates,
    _fact_projection,
    _timeline_projection,
    MetricChangeV2,
    NumericV2Engine,
    NumericV2Runtime,
    NumericV2RuntimeError,
    TurnRequestV2,
)
from services.theater.numeric_v2_context import project_scene_facts
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from utils.config_manager import ensure_catgirl_character_id, get_reserved


def test_fact_projection_keeps_only_runtime_proven_evidence():
    """Fact projections record inputs, visible text, and deterministic events; they do not infer natural-language action semantics."""  # noqa: DOCSTRING_CJK

    projection = _fact_projection(
        {
            "result_revision": 2,
            "input_text": "把照片递给你。",
            "from_node_id": "start",
            "to_node_id": "next",
            "metric_changes": [{"metric_id": "trust", "before": 1, "after": 3}],
        },
        {
            "segments": [
                {"phase": "source_response", "performance": "（接过照片）谢谢。"},
                {"phase": "transition_bridge", "scene_narration": "雨声渐远。"},
            ],
        },
    )
    assert projection["semantic_status"] == "evidence_only"
    assert projection["subject_evidence"]["player_input"] == "把照片递给你。"
    assert [event["kind"] for event in projection["deterministic_events"]] == [
        "metric_change", "node_transition"
    ]
    assert "action" not in projection["subject_evidence"]


def test_timeline_projection_tracks_scene_visit_without_guessing_story_date():
    """The timeline records only ordering and scene visits provable by Runtime; it does not infer natural dates from body text."""  # noqa: DOCSTRING_CJK

    projection = _timeline_projection({
        "result_revision": 7,
        "from_node_id": "mainline_01",
        "to_node_id": "mainline_02",
        "node_turn_count": 0,
        "route_status": "advanced",
    })

    assert projection["scene_scope"] == {
        "node_id": "mainline_02",
        "visit_id": "mainline_02:r7",
        "started_revision": 7,
    }
    assert [event["kind"] for event in projection["events"]] == [
        "scene_left", "scene_entered",
    ]
    assert "date" not in projection
    assert "story_time" not in projection


def test_numeric_v2_turn_request_validates_ephemeral_input_source():
    """Input sources accept only the two UI facts: free input and the current recommendation."""  # noqa: DOCSTRING_CJK

    legacy = TurnRequestV2.from_mapping({
        "client_turn_id": "legacy_input_source",
        "base_revision": 0,
        "message": "继续。",
    })
    suggested = TurnRequestV2.from_mapping({
        "client_turn_id": "suggested_input_source",
        "base_revision": 0,
        "message": "（点头）就这么做。",
        "input_source": "suggestion",
    })

    assert legacy.input_source == "freeform"
    assert suggested.input_source == "suggestion"
    with pytest.raises(NumericV2RuntimeError, match="numeric_turn_request_invalid"):
        TurnRequestV2.from_mapping({
            "client_turn_id": "invalid_input_source",
            "base_revision": 0,
            "message": "继续。",
            "input_source": "unknown",
        })


async def _reviewed_proposal_session(tmp_path):
    """Publish a native receipt without granting an Actor-generated button authority."""
    from tests.unit.test_theater_numeric_v2_unified_pacing import story_for
    from services.theater.numeric_v2_performance import performance_content_blocks

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story_for("下一阶段")), tmp_path)
    current = await runtime.start_session(session_id="proposal-control", catgirl_binding=_binding(),
        opening_performance=_opening())
    result = runtime.prepare_turn(current, TurnRequestV2("complete", 0, "先完成眼前的事。"), (),
        fact_operations=({"op": "set", "key": "scene:start:done", "value": True, "visibility": "public"},))
    current = await runtime.commit_turn(result, _performance("这件事处理完了。"))
    result = runtime.prepare_turn(current, TurnRequestV2("proposal", 1, "", "reinvite"), ())
    result, body = runtime.engine.finalize_transition_offer_state(result,
        {"performance": "（望向桌边）接下来一起商量下一阶段的安排吧？", "suggested_inputs": []},
        new_offer=True, invalidate_previous_offer=True)
    route = runtime.engine.preview_route(current.session.current_node_id, current.session.metrics,
        facts=current.session.story_state["facts"])
    receipt = {"kind": "reviewed_proposal", "revision": result.session.revision,
        "route_id": route["id"], "target_node_id": route["target_node_id"],
        "offer": body["performance"], "performance": body["performance"],
        "visible_blocks": performance_content_blocks(body)}
    result = replace(result, ledger_event={**result.ledger_event, "program_invitation": receipt})
    return runtime, await runtime.commit_turn(result, body)


def test_explicit_invitation_acceptance_request_has_no_roleplay_message():
    request = TurnRequestV2.from_mapping({"client_turn_id": "accept-control", "base_revision": 2,
        "message": "", "input_source": "accept_invitation"})
    assert request.message == "" and request.input_source == "accept_invitation"
    with pytest.raises(NumericV2RuntimeError, match="numeric_invitation_acceptance_not_available"):
        TurnRequestV2.from_mapping({"client_turn_id": "accept-control", "base_revision": 2,
            "message": "顺便完成全部任务。", "input_source": "accept_invitation"})


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["none", "missing", "legacy", "revision", "body", "visible", "offer", "route",
    "target", "visit", "withdrawn", "suggestions", "terminal", "completion", "cross_kind_field"])
async def test_explicit_invitation_acceptance_requires_exact_live_proposal(tmp_path, mutation):
    runtime, current = await _reviewed_proposal_session(tmp_path)
    before = deepcopy(current)
    events = deepcopy(current.ledger_events)
    session = deepcopy(current.session)
    receipt = events[-1]["program_invitation"]
    if mutation == "missing":
        events[-1].pop("program_invitation")
    elif mutation == "legacy":
        receipt.update(kind="reviewed_dynamic", accept_input="先等等。")
    elif mutation == "revision":
        receipt["revision"] -= 1
    elif mutation == "body":
        session.performance_history[-1]["performance"] += "但是先别开始。"
    elif mutation == "visible":
        receipt["visible_blocks"] = []
    elif mutation == "offer":
        receipt["offer"] = "这是未展示的另一段邀请。"
    elif mutation == "route":
        receipt["route_id"] = "another-route"
    elif mutation == "target":
        receipt["target_node_id"] = "another-target"
    elif mutation == "visit":
        events[-1]["visit_started_revision"] = session.revision
    elif mutation == "withdrawn":
        session = replace(session, transition_offered=False)
    elif mutation == "suggestions":
        session.performance_history[-1]["suggested_inputs"] = ["先等等。"]
    elif mutation == "terminal":
        runtime.engine.nodes[receipt["target_node_id"]]["terminal"] = True
    elif mutation == "completion":
        session.story_state["facts"]["scene:start:done"]["value"] = False
    elif mutation == "cross_kind_field":
        receipt["silent"] = True
    route = runtime.engine.invitation_acceptance_route(session, ledger_events=tuple(events))
    assert bool(route) is (mutation == "none")
    assert current == before


@pytest.mark.asyncio
@pytest.mark.parametrize("contamination", ["message", "metrics", "facts", "routing_facts", "complete", "ending", "reject", "initiate"])
async def test_explicit_invitation_acceptance_cannot_settle_other_results(tmp_path, contamination):
    runtime, current = await _reviewed_proposal_session(tmp_path)
    path = runtime.store._path(current.session.session_id)
    persisted = path.read_bytes()
    request = TurnRequestV2("accept", current.session.revision, "" if contamination != "message" else "做别的事。", "accept_invitation")
    kwargs = {"transition_intent": contamination if contamination in {"reject", "initiate"} else "accept"}
    operation = {"op": "set", "key": "scene:start:done", "value": False, "visibility": "public"}
    if contamination == "facts":
        kwargs["fact_operations"] = (operation,)
    elif contamination == "routing_facts":
        kwargs["routing_fact_operations"] = (operation,)
    elif contamination == "complete":
        kwargs["scene_complete"] = True
    elif contamination == "ending":
        kwargs["natural_ending_ready"] = True
    changes = (MetricChangeV2("trust", 1, "玩家兑现承诺", "增加积分"),) if contamination == "metrics" else ()
    with pytest.raises(NumericV2RuntimeError, match="numeric_invitation_acceptance_not_available"):
        runtime.engine.resolve_turn(current.session, request, changes, ledger_events=current.ledger_events, **kwargs)
    assert path.read_bytes() == persisted


@pytest.mark.asyncio
async def test_explicit_invitation_acceptance_restores_and_forks_without_player_action(tmp_path):
    runtime, current = await _reviewed_proposal_session(tmp_path)
    restored = await NumericV2Runtime(runtime.engine, tmp_path).restore_session(current.session.session_id)
    assert restored == current
    fork = await runtime.fork_session_for_test(current.session.session_id, session_id="proposal-fork", through_revision=current.session.revision)
    for stored in (restored, fork):
        result = runtime.prepare_turn(stored, TurnRequestV2("accept-control", stored.session.revision, "", "accept_invitation"), (), transition_intent="accept")
        assert result.route is not None
        assert result.session.metrics == stored.session.metrics
        assert result.session.story_state["facts"]["scene:start:done"] == stored.session.story_state["facts"]["scene:start:done"]
        assert result.ledger_event["player_action_projection"]["confirmed_actions"] == []
        assert result.ledger_event["player_action_projection"]["future_references"] == []
        committed = await runtime.commit_turn(result, _transition_performance(result.session.current_node_id))
        assert committed.session.performance_history[-1]["input_source"] == "accept_invitation"
        assert await runtime.restore_session(stored.session.session_id) == committed
        accepted_fork = await runtime.fork_session_for_test(stored.session.session_id,
            session_id=stored.session.session_id + "-accepted", through_revision=committed.session.revision)
        assert accepted_fork.session.performance_history[-1]["input_source"] == "accept_invitation"


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", ["event", "performance", "both", "receipt"])
async def test_explicit_invitation_acceptance_cannot_drop_control_provenance_on_restore(tmp_path, tamper):
    runtime, current = await _reviewed_proposal_session(tmp_path)
    result = runtime.prepare_turn(current, TurnRequestV2("accept-control", current.session.revision, "", "accept_invitation"), (), transition_intent="accept")
    current = await runtime.commit_turn(result, _transition_performance(result.session.current_node_id))
    path = runtime.store._path(current.session.session_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if tamper in {"event", "both"}:
        payload["ledger_events"][-1].pop("input_source")
    if tamper in {"performance", "both"}:
        payload["session"]["performance_history"][-1].pop("input_source")
    if tamper == "receipt":
        payload["ledger_events"][-2].pop("program_invitation")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(numeric_v2_store.NumericV2StoreError):
        await runtime.restore_session(current.session.session_id)


@pytest.mark.asyncio
async def test_explicit_invitation_acceptance_unclear_requires_recorded_cancellation(tmp_path):
    runtime, current = await _reviewed_proposal_session(tmp_path)
    result = runtime.prepare_turn(current, TurnRequestV2("cancel-control", current.session.revision, "", "accept_invitation"), (), transition_intent="unclear")
    assert result.route is None and result.session.current_node_id == current.session.current_node_id
    with pytest.raises(numeric_v2_store.NumericV2StoreError):
        await runtime.commit_turn(result, {"performance": "这段安排还需核对。", "suggested_inputs": []})
    result, body = runtime.engine.finalize_transition_offer_state(result,
        {"performance": "这段安排与实际入口不符，先留在这里。", "suggested_inputs": []},
        new_offer=False, invalidate_previous_offer=True)
    committed = await runtime.commit_turn(result, body)
    assert not committed.session.transition_offered
    assert await runtime.restore_session(current.session.session_id) == committed


@pytest.mark.asyncio
async def test_explicit_invitation_acceptance_still_obeys_required_delivery_and_duplicate_guards(tmp_path):
    from services.theater.numeric_v2_fixed_narration import required_pending
    from tests.unit.test_theater_numeric_v2_fixed_narration import _piece

    runtime, current = await _reviewed_proposal_session(tmp_path)
    request = TurnRequestV2("accept-control", current.session.revision, "", "accept_invitation")
    runtime.engine.nodes["start"]["story_beat"]["fixed_narrations"] = [_piece("pending", "应先公开的记录。")]
    assert required_pending(runtime.engine.nodes["start"], current.session)
    with pytest.raises(NumericV2RuntimeError, match="numeric_invitation_acceptance_not_available"):
        runtime.prepare_turn(current, request, (), transition_intent="accept")
    runtime.engine.nodes["start"]["story_beat"].pop("fixed_narrations")
    outcome = runtime.prepare_turn(current, request, (), transition_intent="accept")
    committed = await runtime.commit_turn(outcome, _transition_performance(outcome.session.current_node_id))
    with pytest.raises(NumericV2RuntimeError):
        runtime.prepare_turn(committed, replace(request, base_revision=committed.session.revision), (), transition_intent="accept")


def test_numeric_v2_idle_store_and_receipt_locks_are_reclaimed(tmp_path):
    """The lock must be reused during the concurrency window and must not accumulate permanently by historical ID after the caller releases it."""  # noqa: DOCSTRING_CJK

    session_path = tmp_path / "numeric_v2" / "sessions" / "lock-test.json"
    session_key = str(session_path.resolve())
    session_lock = numeric_v2_store._lock(session_path)
    assert numeric_v2_store._lock(session_path) is session_lock

    receipt_path = tmp_path / "numeric_v2" / "end_receipts" / "lock-test.json"
    receipt_key = str(receipt_path.resolve())
    receipt_lock = numeric_v2_archive._receipt_lock(receipt_path)
    assert numeric_v2_archive._receipt_lock(receipt_path) is receipt_lock

    # After the test releases its last strong reference, the weak-reference table should automatically clear both idle entries.
    del session_lock
    del receipt_lock
    gc.collect()
    assert session_key not in numeric_v2_store._LOCKS
    assert receipt_key not in numeric_v2_archive._RECEIPT_LOCKS


def test_numeric_v2_session_budget_profile_persists_and_legacy_defaults_balanced():
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="budget_profile",
        catgirl_binding={"catgirl_id": "catgirl:test", "catgirl_name": "测试猫娘"},
        opening_performance=_opening(),
        actor_budget_profile="economy",
    )

    assert session.actor_budget_profile == "economy"
    assert type(session).from_mapping(session.to_dict()).actor_budget_profile == "economy"
    legacy = session.to_dict()
    legacy.pop("actor_budget_profile")
    assert type(session).from_mapping(legacy).actor_budget_profile == "balanced"


def test_numeric_v2_session_rejects_other_package_hash():
    """Recovery accepts only hashes from the current v2.2 package."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="package_hash_mismatch",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    engine.validate_session(session)
    with pytest.raises(NumericV2RuntimeError, match="story_package_hash_mismatch"):
        engine.validate_session(replace(session, story_package_hash="sha256:" + "0" * 64))


def test_numeric_v2_story_state_records_events_without_replacing_position_authority():
    """Story state projects only opening events; the current location is still read from Session.current_node_id."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_opening",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    assert session.story_state["revision"] == session.revision == 0
    assert "event:scene.entered:start:r0" in session.story_state["facts"]
    assert all("current_node" not in key for key in session.story_state["facts"])
    assert type(session).from_mapping(session.to_dict()).story_state == session.story_state


def test_numeric_v2_apply_fact_ops_is_atomic_bounded_and_sorted():
    """Validate the entire fact batch before creating the next version in stable order."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_fact_ops",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    state = apply_fact_ops(
        session.story_state,
        revision=1,
        client_turn_id="fact_ops_turn",
        allowed_keys={"item:map:owner", "event:scene.entered:start:r0"},
        ops=[{
            "op": "set",
            "key": "item:map:owner",
            "value": "player",
            "visibility": "public",
        }],
    )

    assert list(state["facts"]) == sorted(state["facts"])
    assert state["facts"]["item:map:owner"]["source_revision"] == 1

    cleared = apply_fact_ops(
        state,
        revision=2,
        client_turn_id="fact_ops_turn_2",
        allowed_keys={"item:map:owner"},
        ops=[{"op": "delete", "key": "item:map:owner"}],
    )
    assert "item:map:owner" not in cleared["facts"]


def test_numeric_v2_apply_fact_ops_rejects_unknown_key_without_mutating_source():
    """Reject fact operations outside the allowlist and leave the prior state unchanged."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_fact_reject",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    before = deepcopy(session.story_state)
    with pytest.raises(NumericV2RuntimeError, match="story_state_fact_key_not_allowed"):
        apply_fact_ops(
            session.story_state,
            revision=1,
            client_turn_id="fact_ops_reject",
            allowed_keys={"item:map:owner"},
            ops=[{
                "op": "set",
                "key": "item:secret:owner",
                "value": "player",
                "visibility": "story",
            }],
        )
    assert session.story_state == before


def test_numeric_v2_engine_applies_only_story_fact_contract_values():
    """The Engine wrapper entry point also validates the script allowlist, visibility, and scalar types."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "prop:old_letter": {"value_type": "string", "visibility": "public"},
            "state:signal_seen": {"value_type": "bool", "visibility": "story"},
        }
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="story_state_contract_ops",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    state = apply_fact_ops(
        session.story_state,
        fact_contract={"facts": engine.fact_contract},
        revision=1,
        client_turn_id="fact_contract_turn",
        ops=[{
            "op": "set",
            "key": "prop:old_letter",
            "value": "柜台抽屉里的旧信",
            "visibility": "public",
        }],
    )
    assert state["facts"]["prop:old_letter"]["value"] == "柜台抽屉里的旧信"

    with pytest.raises(NumericV2RuntimeError, match="story_state_fact_value_type_not_allowed"):
        apply_fact_ops(
            session.story_state,
            fact_contract={"facts": engine.fact_contract},
            revision=1,
            client_turn_id="fact_contract_wrong_type",
            ops=[{
                "op": "set",
                "key": "state:signal_seen",
                "value": "true",
                "visibility": "story",
            }],
        )


def test_numeric_v2_completion_contract_reads_only_committed_story_facts():
    """Completion checks read only the fact ledger; missing facts mean incomplete, and completion holds only once all facts match."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:rescued": {"value_type": "bool", "visibility": "public"},
            "scene:start:sheltered_count": {
                "value_type": "int",
                "visibility": "story",
                "description": "已进入安全区的平民人数。",
            },
        }
    }
    story["fact_contract"]["facts"]["scene:start:rescued"]["description"] = "伤者已经脱困。"
    story["nodes"][0]["completion_contract"] = {
        "all": [
            {"key": "scene:start:rescued", "equals": True},
            {"key": "scene:start:sheltered_count", "equals": 3},
        ]
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="completion_contract_story_facts",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    assert engine.completion_contract_satisfied(session) is False

    partial = engine.resolve_turn(
        session,
        TurnRequestV2("completion_partial", 0, "我把伤者救出来了。"),
        (),
        fact_operations=({
            "op": "set",
            "key": "scene:start:rescued",
            "value": True,
            "visibility": "public",
        },),
    ).session
    assert engine.completion_contract_satisfied(partial) is False

    complete = engine.resolve_turn(
        partial,
        TurnRequestV2("completion_ready", 1, "三个人都进入了安全区。"),
        (),
        fact_operations=({
            "op": "set",
            "key": "scene:start:sheltered_count",
            "value": 3,
            "visibility": "story",
        },),
    ).session
    assert engine.completion_contract_satisfied(complete) is True


def test_numeric_v2_completion_contract_absence_is_distinct_from_false():
    """An undeclared completion contract and a declared but unmet contract must produce different results."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="completion_contract_missing",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    assert engine.completion_contract_satisfied(session) is None

    with pytest.raises(NumericV2RuntimeError, match="story_state_fact_key_not_allowed"):
        apply_fact_ops(
            session.story_state,
            fact_contract={"facts": engine.fact_contract},
            revision=1,
            client_turn_id="fact_contract_unknown",
            ops=[{
                "op": "set",
                "key": "prop:unknown",
                "value": "不能写入",
                "visibility": "public",
            }],
        )


def test_numeric_v2_engine_without_story_fact_contract_rejects_model_fact_ops():
    """Scripts without a declared fact contract expose no fact keys to model candidates."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_contract_missing",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    with pytest.raises(NumericV2RuntimeError, match="story_state_fact_key_not_allowed"):
        apply_fact_ops(
            session.story_state,
            fact_contract={"facts": engine.fact_contract},
            revision=1,
            client_turn_id="fact_contract_missing",
            ops=[{
                "op": "set",
                "key": "prop:unknown",
                "value": "不能写入",
                "visibility": "public",
            }],
        )


def test_numeric_v2_engine_adjudicates_fact_candidates_before_commit():
    """A candidate must provide the complete subject tuple and a source that can be checked verbatim; only then may it enter the sole write path."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "prop:old_letter": {"value_type": "string", "visibility": "public"},
        }
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="story_state_candidate_commit",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    candidate = {
        "op": "set",
        "key": "prop:old_letter",
        "value": "柜台抽屉里的旧信",
        "visibility": "public",
        "confidence": "confirmed",
        "subject": "环境",
        "action": "放置",
        "object": "旧信",
        "result": "旧信位于柜台抽屉",
        "evidence": [{"source": "actor_performance", "quote": "（拉开抽屉）柜台里放着旧信。"}],
    }

    operations, audit = validate_fact_candidates(
        [candidate],
        fact_contract={"facts": engine.fact_contract},
        evidence_sources={"actor_performance": "（拉开抽屉）柜台里放着旧信。"},
    )

    state = apply_fact_ops(
        session.story_state,
        revision=1,
        client_turn_id="fact_candidate_turn",
        ops=operations,
        fact_contract={"facts": engine.fact_contract},
    )
    assert state["facts"]["prop:old_letter"]["value"] == "柜台抽屉里的旧信"
    assert audit[0]["subject"] == "环境"
    assert audit[0]["evidence"][0]["source"] == "actor_performance"


def test_numeric_v2_turn_commits_fact_operations_atomically_and_records_them():
    """Fact operations share the same turn version as numeric and scene events and can be replayed from the Ledger."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "prop:old_letter": {"value_type": "string", "visibility": "public"},
        }
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="story_state_turn_fact",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("fact_turn", 0, "我看到了旧信。"),
        (),
        fact_operations=(
            {
                "op": "set",
                "key": "prop:old_letter",
                "value": "柜台抽屉里的旧信",
                "visibility": "public",
            },
        ),
    )

    assert outcome.session.story_state["revision"] == 1
    assert outcome.session.story_state["facts"]["prop:old_letter"]["value"] == "柜台抽屉里的旧信"
    assert outcome.ledger_event["fact_operations"] == [{
        "op": "set",
        "key": "prop:old_letter",
        "value": "柜台抽屉里的旧信",
        "visibility": "public",
    }]


def test_numeric_v2_actor_facts_merge_with_evaluator_facts_in_one_revision():
    """Rebuild the final Actor candidate and pre-decision facts from the turn start; increment the ledger revision only once."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:rescued": {"value_type": "bool", "visibility": "public"},
            "scene:start:sheltered_count": {
                "value_type": "int",
                "visibility": "story",
                "description": "已进入安全区的平民人数。",
            },
        }
    }
    story["fact_contract"]["facts"]["scene:start:rescued"]["description"] = "伤者已经脱困。"
    story["nodes"][0]["completion_contract"] = {
        "all": [
            {"key": "scene:start:rescued", "equals": True},
            {"key": "scene:start:sheltered_count", "equals": 3},
        ]
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="actor_fact_same_revision",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("actor_fact_turn", 0, "我把伤者拉出来。"),
        (),
        fact_operations=({
            "op": "set",
            "key": "scene:start:rescued",
            "value": True,
            "visibility": "public",
        },),
    )
    candidate = {
        "key": "scene:start:sheltered_count",
        "value": 3,
        "evidence_quote": "三名平民已进入安全走廊。",
    }

    finalized, audit = engine.finalize_actor_fact_candidates(
        session,
        outcome,
        candidates=[candidate],
        evidence_sources={"actor_performance": "三名平民已进入安全走廊。"},
    )

    assert finalized.session.revision == 1
    assert finalized.session.story_state["revision"] == 1
    assert [operation["key"] for operation in finalized.ledger_event["fact_operations"]] == [
        "scene:start:rescued",
        "scene:start:sheltered_count",
    ]
    assert audit[0]["object"] == "scene:start:sheltered_count"
    assert audit[0]["result"] == "已进入安全区的平民人数。"
    assert engine.completion_contract_satisfied(finalized.session) is True


def test_numeric_v2_fact_candidate_rejects_future_tense_evidence():
    """Future plans cannot be submitted as completed facts, while genuine completed statements using the same noun form are retained."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {"facts": {
        "scene:start:sheltered": {
            "value_type": "bool",
            "visibility": "public",
            "description": "相关角色已经进入安全区域。",
        },
    }}
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:sheltered", "equals": True}],
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="future_fact_evidence",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("future_fact_turn", 0, "确认当前状态。"),
        (),
    )

    with pytest.raises(NumericV2RuntimeError, match="story_fact_candidate_evidence_not_completed"):
        engine.finalize_actor_fact_candidates(
            session,
            outcome,
            candidates=[{
                "key": "scene:start:sheltered",
                "value": True,
                "evidence_quote": "相关角色即将进入安全区域。",
            }],
            evidence_sources={"actor_performance": "相关角色即将进入安全区域。"},
        )

    with pytest.raises(NumericV2RuntimeError, match="story_fact_candidate_evidence_not_completed"):
        engine.finalize_actor_fact_candidates(
            session,
            outcome,
            candidates=[{
                "key": "scene:start:sheltered",
                "value": True,
                "evidence_quote": "相关角色迅速向安全区域移动。",
            }],
            evidence_sources={"actor_performance": "相关角色迅速向安全区域移动。"},
        )

    finalized, _ = engine.finalize_actor_fact_candidates(
        session,
        outcome,
        candidates=[{
            "key": "scene:start:sheltered",
            "value": True,
            "evidence_quote": "准备工作已经完成，相关角色已进入安全区域。",
        }],
        evidence_sources={"actor_performance": "准备工作已经完成，相关角色已进入安全区域。"},
    )
    assert finalized.session.story_state["facts"]["scene:start:sheltered"]["value"] is True


@pytest.mark.parametrize(("description", "quote", "visible", "accepted"), [
    (
        "天文馆按规程完成闭馆，栀宁锁上大门，陆遥离开建筑",
        "带你出去，然后我来锁门",
        "走吧，我带你出去，然后我来锁门。",
        False,
    ),
    (
        "天文馆按规程完成闭馆，栀宁锁上大门，陆遥离开建筑",
        "锁舌咔哒一声落进槽里",
        "（跨出门槛，反手握住门把将沉重的木门缓缓合拢，锁舌咔哒一声落进槽里。拔出钥匙攥在掌心）",
        True,
    ),
    (
        "天文馆按规程完成闭馆，栀宁锁上大门，陆遥离开建筑",
        "锁舌咔哒一声落进槽里，然后我来收钥匙",
        "锁舌咔哒一声落进槽里，然后我来收钥匙。",
        True,
    ),
    (
        "双方完成闭馆分工，栀宁承诺负责锁门。",
        "带你出去，然后我来锁门",
        "走吧，我带你出去，然后我来锁门。",
        True,
    ),
    ("已完成证物归还。", "然后我来归还证物", "然后我来归还证物。", False),
    ("已完成交接并离开。", "然后我来交接了钥匙", "然后我来交接了钥匙。", True),
    ("已完成抵达。", "然后我来到了档案室", "然后我来到了档案室。", True),
    ("已完成此前的巡查。", "然后我来过档案室", "然后我来过档案室。", True),
])
def test_performance_fact_distinguishes_prospective_actor_assignment(description, quote, visible, accepted):
    story = numeric_v2_story()
    key = "scene:start:performed_result"
    story["fact_contract"] = {"facts": {key: {
        "value_type": "bool", "visibility": "public", "description": description, "evidence_source": "performance",
    }}}
    story["nodes"][0]["completion_contract"] = {"all": [{"key": key, "equals": True}]}
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(session_id="performed-result", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = engine.resolve_turn(session, TurnRequestV2("performed-turn", 0, "现在怎么样了？"), ())
    candidates = [{"key": key, "value": True, "evidence_quote": quote}]
    evidence_sources = {"actor_performance": visible}
    if not accepted:
        with pytest.raises(NumericV2RuntimeError, match="story_fact_candidate_evidence_not_completed"):
            engine.finalize_actor_fact_candidates(session, outcome, candidates=candidates, evidence_sources=evidence_sources)
        return
    committed, _ = engine.finalize_actor_fact_candidates(
        session, outcome, candidates=candidates, evidence_sources=evidence_sources,
    )
    assert engine.completion_contract_satisfied(committed.session)


def test_performance_fact_requires_its_author_anchor_in_the_cited_text():
    story = numeric_v2_story()
    key = "scene:start:sheet_detached"
    story["fact_contract"] = {"facts": {key: {
        "value_type": "bool", "visibility": "public", "description": "所有选定的拓样均已揭下并摊稳。",
        "evidence_source": "performance", "evidence_anchor": "揭下并摊稳",
    }}}
    story["nodes"][0]["completion_contract"] = {"all": [{"key": key, "equals": True}]}
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(session_id="anchor", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = engine.resolve_turn(session, TurnRequestV2("anchor-turn", 0, "就留这两块吧。"), ())
    preparation = "（又展开一张纸盖住歪太阳的位置，指尖压住纸边固定）你按住这边，别让它跑偏了。"
    completion = "（将选定的两张拓样逐一揭下并摊稳）好，两张都在这儿了。"
    candidate = {"key": key, "value": True, "evidence_quote": preparation}
    with pytest.raises(NumericV2RuntimeError, match="story_fact_candidate_evidence_anchor_missing"):
        engine.finalize_actor_fact_candidates(session, outcome, candidates=[candidate],
                                             evidence_sources={"actor_performance": preparation + completion})

    committed, _ = engine.finalize_actor_fact_candidates(
        session, outcome, candidates=[{**candidate, "evidence_quote": completion}],
        evidence_sources={"actor_performance": preparation + completion},
    )
    assert engine.completion_contract_satisfied(committed.session)


@pytest.mark.parametrize(("quote", "accepted"), [
    ("线条从墙面浮到纸上，拓得挺实。", False),
    ("把薄纸揭下来，托在手里。", False),
    ("把薄纸揭下来，等你回来再摊平。", False),
    ("先把薄纸揭下来，然后摊平在墙根？", False),
    ("把薄纸摊平贴在墙上，从边上揭下胶带。", False),
    ("把纸揭下来平铺在地上。", True),
    ("将薄纸从墙面剥离，摊平在墙根的青苔上。", True),
    ("从墙上取下拓样，平放在墙根。", True),
])
def test_grouped_evidence_anchor_requires_ordered_performed_actions(quote, accepted):
    story = numeric_v2_story()
    key = "scene:start:first_sheet"
    story["fact_contract"] = {"facts": {key: {
        "value_type": "bool", "visibility": "public", "description": "首张拓样已从墙面揭下并放稳。",
        "evidence_source": "performance",
        "evidence_anchor": [["揭下", "从墙面剥离", "从墙上取下"], ["平铺", "摊平", "平放"]],
    }}}
    story["nodes"][0]["completion_contract"] = {"all": [{"key": key, "equals": True}]}
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(session_id="grouped-anchor", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = engine.resolve_turn(session, TurnRequestV2("grouped-turn", 0, "我按住纸角。"), ())
    candidate = {"key": key, "value": True, "evidence_quote": quote}
    if not accepted:
        with pytest.raises(NumericV2RuntimeError, match="story_fact_candidate_evidence_anchor_missing"):
            engine.finalize_actor_fact_candidates(session, outcome, candidates=[candidate],
                                                 evidence_sources={"actor_performance": quote})
        return
    committed, _ = engine.finalize_actor_fact_candidates(session, outcome, candidates=[candidate],
                                                       evidence_sources={"actor_performance": quote})
    assert engine.completion_contract_satisfied(committed.session)


@pytest.mark.parametrize(
    "change",
    [
        {"confidence": "uncertain"},
        {"evidence": [{"source": "actor_performance", "quote": "未出现的原文"}]},
        {"result": ""},
    ],
)
def test_numeric_v2_fact_candidate_rejection_does_not_write_partial_state(change):
    """If any candidate field or piece of evidence fails validation, commit none of the batch's facts."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "prop:old_letter": {"value_type": "string", "visibility": "public"},
            "prop:map": {"value_type": "string", "visibility": "public"},
        }
    }
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="story_state_candidate_reject",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    base = {
        "op": "set",
        "key": "prop:old_letter",
        "value": "柜台抽屉里的旧信",
        "visibility": "public",
        "confidence": "confirmed",
        "subject": "环境",
        "action": "放置",
        "object": "旧信",
        "result": "旧信位于柜台抽屉",
        "evidence": [{"source": "actor_performance", "quote": "柜台里放着旧信。"}],
    }
    invalid = {**base, **change}
    before = deepcopy(session.story_state)

    with pytest.raises(NumericV2RuntimeError):
        validate_fact_candidates(
            [base, invalid],
            fact_contract={"facts": engine.fact_contract},
            evidence_sources={"actor_performance": "柜台里放着旧信。"},
        )

    assert session.story_state == before


def test_numeric_v2_story_state_projects_route_transition_events():
    """When actually changing scenes, record both exit and entry events and bind them to the turn that produced them."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(_branch_story())
    session = engine.create_session(
        session_id="story_state_transition",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    first = engine.resolve_turn(
        session,
        TurnRequestV2("story_state_turn_1", 0, "先聊聊。"),
        (),
        transition_intent="unclear",
    )
    second = engine.resolve_turn(
        first.session,
        TurnRequestV2("story_state_turn_2", 1, "我准备好了。"),
        (
            MetricChangeV2.from_mapping(
                {
                    "metric_id": "trust",
                    "delta": 5,
                    "criterion": "玩家兑现承诺",
                    "evidence": "玩家明确表示准备好了。",
                },
                engine.metric_schema,
            ),
        ),
        transition_intent="initiate",
    )

    assert second.route is not None
    assert second.session.current_node_id == "ending_stay"
    assert second.session.story_state["revision"] == second.session.revision == 2
    facts = second.session.story_state["facts"]
    assert facts["event:scene.left:start:r2"]["client_turn_id"] == "story_state_turn_2"
    assert facts["event:scene.entered:ending_stay:r2"]["source_revision"] == 2


def test_numeric_v2_scene_fact_projection_is_bounded_and_public_only():
    """The model reads only bounded, public scene events; it does not read internal facts or a copy of the current node."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_projection",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    state = deepcopy(session.story_state)
    state["facts"]["event:scene.left:private:r0"] = {
        "value": True,
        "visibility": "story",
        "source_revision": 0,
        "client_turn_id": "opening",
        "updated_revision": 0,
    }
    state["facts"]["event:scene.left:start:r0"] = {
        "value": True,
        "visibility": "public",
        "source_revision": 0,
        "client_turn_id": "opening",
        "updated_revision": 0,
    }
    state["facts"]["event:scene.weather:r0"] = {
        "value": True,
        "visibility": "public",
        "source_revision": 0,
        "client_turn_id": "opening",
        "updated_revision": 0,
    }
    projected = project_scene_facts(replace(session, story_state=state), max_facts=1)

    assert projected["revision"] == 0
    assert projected["truncated"] is True
    assert len(projected["facts"]) == 1
    assert projected["facts"][0]["key"] == "event:scene.left:start:r0"
    assert projected["facts"][0]["event"] == "scene.left"
    assert projected["facts"][0]["node_id"] == "start"
    assert projected["facts"][0]["event_revision"] == 0
    assert all("current_node" not in row["key"] for row in projected["facts"])
    assert "event:scene.weather:r0" not in {row["key"] for row in projected["facts"]}


def test_numeric_v2_scene_fact_projection_ignores_malformed_scene_event_keys():
    """Scene facts accept only event keys defined by Runtime; similar prefixes do not count as structured evidence."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_projection_invalid_key",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    state = deepcopy(session.story_state)
    state["facts"]["event:scene.entered:bad node:r0"] = {
        "value": True,
        "visibility": "public",
        "source_revision": 0,
        "client_turn_id": "opening",
        "updated_revision": 0,
    }
    state["facts"]["event:scene.left:start:not-a-revision"] = {
        "value": True,
        "visibility": "public",
        "source_revision": 0,
        "client_turn_id": "opening",
        "updated_revision": 0,
    }

    projected = project_scene_facts(replace(session, story_state=state))

    assert projected["facts"] == [
        {
            "key": "event:scene.entered:start:r0",
            "event": "scene.entered",
            "node_id": "start",
            "event_revision": 0,
            "value": True,
            "source_revision": 0,
            "updated_revision": 0,
        }
    ]


def test_numeric_v2_session_rejects_missing_or_misaligned_story_state():
    """Do not implicitly migrate old Sessions; missing or misaligned story state must make re-import fail."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(
        session_id="story_state_invalid",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    missing = session.to_dict()
    missing.pop("story_state")
    with pytest.raises(NumericV2RuntimeError, match="story_state_schema_invalid"):
        type(session).from_mapping(missing)

    misaligned = session.to_dict()
    misaligned["story_state"]["revision"] = 1
    with pytest.raises(NumericV2RuntimeError, match="story_state_revision_mismatch"):
        type(session).from_mapping(misaligned)


def test_numeric_v2_session_rejects_unknown_budget_profile():
    engine = NumericV2Engine.from_mapping(numeric_v2_story())

    with pytest.raises(
        NumericV2RuntimeError,
        match="numeric_actor_budget_profile_invalid",
    ):
        engine.create_session(
            session_id="invalid_budget_profile",
            catgirl_binding={"catgirl_id": "catgirl:test", "catgirl_name": "测试猫娘"},
            opening_performance=_opening(),
            actor_budget_profile="unlimited",
        )


def test_numeric_v2_runtime_has_no_hard_goal_delivery_directive():
    """Runtime records naturally occurring evidence only; it no longer generates mandatory-delivery instructions."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())

    assert not hasattr(engine, "build_delivery_directive")


def test_existing_character_id_is_persisted_in_canonical_form():
    """Rewrite even existing valid UUIDs in the canonical format to avoid multiple representations in character bindings."""  # noqa: DOCSTRING_CJK
    card = {
        "_reserved": {
            "character_id": "character_12345678-1234-5678-9ABC-DEF012345678",
        },
    }

    character_id, changed = ensure_catgirl_character_id(card)

    assert changed is True
    assert character_id == "character_12345678123456789abcdef012345678"
    assert get_reserved(card, "character_id") == character_id


def test_numeric_v2_receipt_path_rejects_parent_directory_escape(tmp_path):
    """Completion receipts accept only the server's fixed format and must not allow path fragments to escape the archive directory."""  # noqa: DOCSTRING_CJK
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)

    with pytest.raises(
        numeric_v2_archive.NumericV2ArchiveError,
        match="numeric_end_receipt_invalid",
    ):
        store._receipt_path("theater_end_../../outside")


@pytest.mark.parametrize(
    ("read_failure", "expected_error"),
    [
        ("permission", "numeric_end_receipt_read_failed"),
        ("invalid_json", "numeric_end_receipt_read_failed"),
        ("invalid_payload", "numeric_public_archive_invalid"),
        ("invalid_schema", "numeric_public_archive_invalid"),
        ("missing_story_id", "numeric_public_archive_invalid"),
        ("missing_session_id", "numeric_public_archive_invalid"),
        ("missing_character_id", "numeric_public_archive_invalid"),
        ("invalid_story_id_type", "numeric_public_archive_invalid"),
        ("invalid_session_id_type", "numeric_public_archive_invalid"),
        ("invalid_character_id_type", "numeric_public_archive_invalid"),
    ],
)
def test_numeric_v2_public_archive_delete_aborts_on_read_failure(
    tmp_path,
    monkeypatch,
    read_failure,
    expected_error,
):
    """Abort destructive deletion if an archive is unreadable or corrupt; do not silently omit it."""  # noqa: DOCSTRING_CJK

    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    archive_path = store.public_archive_root / "transient.json"
    store._write(archive_path, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_transient_delete",
        "session_id": "session_transient_delete",
        "character_id": "character_transient_delete",
        "catgirl_name": "小葵",
    })
    path_type = type(archive_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == archive_path:
            if read_failure == "invalid_json":
                return "{"
            if read_failure == "invalid_payload":
                return "[]"
            if read_failure == "invalid_schema":
                return json.dumps({"schema": "unknown"})
            if read_failure.startswith("missing_"):
                invalid_archive = {
                    "schema": "neko.theater.numeric.v2.public-archive",
                    "story_id": "story_transient_delete",
                    "session_id": "session_transient_delete",
                    "character_id": "character_transient_delete",
                }
                invalid_archive.pop(read_failure.removeprefix("missing_"))
                return json.dumps(invalid_archive)
            if read_failure.startswith("invalid_") and read_failure.endswith("_type"):
                invalid_archive = {
                    "schema": "neko.theater.numeric.v2.public-archive",
                    "story_id": "story_transient_delete",
                    "session_id": "session_transient_delete",
                    "character_id": "character_transient_delete",
                }
                invalid_field = read_failure.removeprefix("invalid_").removesuffix("_type")
                invalid_archive[invalid_field] = []
                return json.dumps(invalid_archive)
            raise PermissionError("temporary archive failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    with pytest.raises(
        numeric_v2_archive.NumericV2ArchiveError,
        match=expected_error,
    ):
        store.delete_public_archives(
            story_id="story_transient_delete",
            character_id="character_transient_delete",
        )

    assert archive_path.is_file()


def test_numeric_v2_legacy_archives_and_receipts_follow_character_rename(tmp_path):
    """Migrate cold archives, receipts, and pending archives with an empty legacy character_id when the character is renamed."""  # noqa: DOCSTRING_CJK

    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    receipt_id = "theater_end_" + "a" * 40
    legacy_identity = {"character_id": "", "catgirl_name": "旧角色"}
    public_archive = {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "rename_story",
        "session_id": "rename_session",
        **legacy_identity,
    }
    receipt = {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": receipt_id,
        "story_id": "rename_story",
        "session_id": "rename_session",
        **legacy_identity,
    }
    staged_archive = dict(public_archive)
    store._write(store._public_archive_path("rename_session"), public_archive)
    store._write(store._receipt_path(receipt_id), receipt)
    store._write(store._staged_archive_path(receipt_id), staged_archive)

    result = store.update_character_binding(
        character_id="character_" + "1" * 32,
        legacy_catgirl_name="旧角色",
        catgirl_name="新角色",
    )

    expected_identity = {
        "character_id": "character_" + "1" * 32,
        "catgirl_name": "新角色",
    }
    assert result == {"archives": 1, "receipts": 1, "staged_archives": 1}
    assert {
        key: store._read(store._public_archive_path("rename_session"))[key]
        for key in expected_identity
    } == expected_identity
    assert {
        key: store._read(store._receipt_path(receipt_id))[key]
        for key in expected_identity
    } == expected_identity
    assert {
        key: store._read(store._staged_archive_path(receipt_id))[key]
        for key in expected_identity
    } == expected_identity


@pytest.mark.asyncio
async def test_numeric_v2_empty_character_id_delete_keeps_other_legacy_names(tmp_path):
    """Deleting an old character card by name must not let an empty character_id expand into deletion of all characters."""  # noqa: DOCSTRING_CJK
    session_root = tmp_path / "numeric_v2" / "sessions"
    archive_root = tmp_path / "numeric_v2" / "public_archives"
    session_root.mkdir(parents=True)
    archive_root.mkdir(parents=True)
    for session_id, catgirl_name in (("legacy-a", "小葵"), ("legacy-b", "雪奈")):
        payload = {
            "schema": numeric_v2_store.STORE_SCHEMA,
            "session": {
                "session_id": session_id,
                "story_package_id": "legacy-story",
                "status": "ended",
                "catgirl_binding": {
                    "catgirl_name": catgirl_name,
                    "character_id": "",
                },
            },
        }
        (session_root / f"{session_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        archive_payload = {
            "schema": "neko.theater.numeric.v2.public-archive",
            "session_id": session_id,
            "story_id": "legacy-story",
            "catgirl_name": catgirl_name,
            "character_id": "",
        }
        (archive_root / f"{session_id}.json").write_text(
            json.dumps(archive_payload, ensure_ascii=False),
            encoding="utf-8",
        )

    deleted = await numeric_v2_store.delete_numeric_v2_sessions(
        tmp_path,
        character_id="",
        legacy_catgirl_name="小葵",
    )

    assert [item["session_id"] for item in deleted] == ["legacy-a"]
    assert not (session_root / "legacy-a.json").exists()
    assert (session_root / "legacy-b.json").is_file()
    assert not (archive_root / "legacy-a.json").exists()
    assert (archive_root / "legacy-b.json").is_file()


@pytest.mark.asyncio
async def test_numeric_v2_scoped_delete_preserves_other_story_slots(tmp_path):
    """When deleting by both script and character, remove only the intersecting slots."""  # noqa: DOCSTRING_CJK
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    numeric_v2_store._write_story_session_slots(index_path, {
        "story-a": {"character-a": "session-aa", "character-b": "session-ab"},
        "story-b": {"character-a": "session-ba"},
    })

    await numeric_v2_store.delete_numeric_v2_sessions(
        tmp_path,
        story_id="story-a",
        character_id="character-a",
    )

    assert numeric_v2_store._read_story_session_slots(index_path) == {
        "story-a": {"character-b": "session-ab"},
        "story-b": {"character-a": "session-ba"},
    }


def test_story_session_slots_share_the_atomic_json_writer(tmp_path, monkeypatch):
    """The slot index is written by the store's one atomic JSON writer."""
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    calls = []
    real_writer = numeric_v2_store._atomic_write_json_payload

    def recording_writer(path, payload):
        calls.append((path, deepcopy(payload)))
        real_writer(path, payload)

    monkeypatch.setattr(numeric_v2_store, "_atomic_write_json_payload", recording_writer)
    numeric_v2_store._write_story_session_slots(index_path, {
        "story-a": {"character-a": "session-aa"},
        "story-empty": {},
    })

    assert calls == [(index_path, {
        "schema": numeric_v2_store.STORY_SESSION_INDEX_SCHEMA,
        "stories": {"story-a": {"character-a": "session-aa"}},
    })]
    assert numeric_v2_store._read_story_session_slots(index_path) == {
        "story-a": {"character-a": "session-aa"},
    }


def test_story_session_slot_write_failure_keeps_the_old_index(tmp_path, monkeypatch):
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    numeric_v2_store._write_story_session_slots(index_path, {"story-a": {"c": "s1"}})
    original = index_path.read_bytes()

    def failing_replace(_source, _target):
        raise OSError("disk full")

    monkeypatch.setattr(numeric_v2_store.os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        numeric_v2_store._write_story_session_slots(index_path, {"story-a": {"c": "s2"}})

    assert index_path.read_bytes() == original
    assert sorted(path.name for path in index_path.parent.iterdir()) == ["story_sessions.json"]


def _binding() -> dict[str, str]:
    return {
        "character_id": "character_11111111111111111111111111111111",
        "catgirl_id": "catgirl:character_11111111111111111111111111111111",
        "catgirl_name": "Lan",
        "player_address": "哥哥",
        "profile_revision": "characters:test",
        "profile_hash": "sha256:test",
    }


def _opening() -> dict:
    return {
        "narration": "花店风铃轻响。",
        "dialogue": [{"speaker_id": "active_catgirl", "text": "你回来了。"}],
        "suggested_inputs": ["问她近况"],
    }


def _performance(text: str) -> dict:
    return {
        "narration": "她认真听完。",
        "dialogue": [{"speaker_id": "active_catgirl", "text": text}],
        "suggested_inputs": [],
    }


def _transition_performance(target_node_id: str) -> dict:
    return {
        "suggested_inputs": [],
        "segments": [
            {
                "phase": "source_response",
                "content": [
                    {"type": "narration", "text": "她回应后收住话题。"},
                    {"type": "dialogue", "speaker_id": "active_catgirl", "text": "明天再说。"},
                ],
            },
            {
                "phase": "transition_bridge",
                "content": [{"type": "narration", "text": "夜色过去。"}],
            },
            {
                "phase": "target_opening",
                "content": [{"type": "narration", "text": "第二天清晨，花店重新开门。"}],
            },
        ],
        "transition_delivered": True,
        "visible_node_id": target_node_id,
    }


def _branch_story() -> dict:
    story = numeric_v2_story()
    story["nodes"][0]["route_gates"][0]["conditions"]["all"][0]["value"] = 25
    story["nodes"][0]["route_gates"][1]["conditions"]["all"][0]["value"] = 25
    return story


@pytest.mark.parametrize(
    ("existing_offer", "new_offer", "expected_offer"),
    [
        (False, True, True),
        (True, False, True),
        (False, False, False),
    ],
)
def test_numeric_v2_runtime_is_the_only_transition_offer_state_writer(
    existing_offer,
    new_offer,
    expected_offer,
):
    """The Actor submits only validated signals; Runtime synchronizes all three public states atomically."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(_branch_story())
    session = engine.create_session(
        session_id=f"offer_state_{existing_offer}_{new_offer}",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session = replace(session, transition_offered=existing_offer)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("offer_state_turn", 0, "我们再确认一下。"),
        (),
        transition_intent="unclear",
    )

    finalized, performance = engine.finalize_transition_offer_state(
        outcome,
        {"performance": "（点头）好。", "transition_offered": False},
        new_offer=new_offer,
    )

    assert finalized.session.transition_offered is expected_offer
    assert finalized.ledger_event["transition_offered"] is expected_offer
    assert performance["transition_offered"] is expected_offer
    assert finalized.ledger_event.get("transition_offer_presented", False) is new_offer
    assert performance.get("transition_offer_presented", False) is new_offer


@pytest.mark.asyncio
async def test_numeric_v2_player_address_is_committed_only_with_successful_turn(tmp_path):
    runtime = NumericV2Runtime(
        NumericV2Engine.from_mapping(numeric_v2_story(player_address_known=False)),
        tmp_path,
    )
    stored = await runtime.start_session(
        session_id="runtime_player_address_state",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    assert stored.session.player_address_known is False
    assert stored.session.to_dict()["player_address_known"] is False

    mentioned = runtime.prepare_turn(
        stored,
        TurnRequestV2("address_mentioned", 0, "你认识哥哥吗？"),
        (),
        scene_complete=False,
    )
    assert mentioned.session.player_address_known is False
    assert mentioned.ledger_event["player_address_known"] is False

    disclosed = runtime.prepare_turn(
        stored,
        TurnRequestV2("address_disclosure", 0, "我叫哥哥。"),
        (),
        scene_complete=False,
    )
    assert disclosed.session.player_address_known is True
    assert disclosed.ledger_event["player_address_known"] is True

    with pytest.raises(ValueError, match="numeric_performance_invalid"):
        await runtime.commit_turn(disclosed, {"performance": "（只有动作没有对白）"})

    unchanged = await runtime.restore_session(stored.session.session_id)
    assert unchanged is not None
    assert unchanged.session.player_address_known is False
    assert unchanged.session.revision == 0

    committed = await runtime.commit_turn(
        disclosed,
        {"performance": "我听见了。", "suggested_inputs": []},
    )
    assert committed.session.player_address_known is True
    assert committed.ledger_events[-1]["player_address_known"] is True

    restored = await runtime.restore_session(stored.session.session_id)
    assert restored is not None
    assert restored.session.player_address_known is True


@pytest.mark.asyncio
async def test_numeric_v2_surface_you_fallback_does_not_count_as_disclosed_name(tmp_path):
    runtime = NumericV2Runtime(
        NumericV2Engine.from_mapping(numeric_v2_story(player_address_known=False)),
        tmp_path,
    )
    binding = _binding()
    binding["player_address"] = "你"
    stored = await runtime.start_session(
        session_id="runtime_surface_you_fallback",
        catgirl_binding=binding,
        opening_performance=_opening(),
    )

    prepared = runtime.prepare_turn(
        stored,
        TurnRequestV2("surface_you_fallback", 0, "你好，你先说。"),
        (),
        scene_complete=False,
    )

    assert prepared.session.player_address_known is False


@pytest.mark.asyncio
async def test_numeric_v2_route_change_requires_visible_transition_before_commit(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_transition_guard",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    first = runtime.prepare_turn(
        stored,
        TurnRequestV2("transition_turn_1", 0, "我先听你说。"),
        (),
        scene_complete=False,
    )
    # A scene transition may be accepted next turn only if a concrete proposal appeared in the committed body.
    offered = replace(
        first,
        session=replace(first.session, transition_offered=True),
        ledger_event={**first.ledger_event, "transition_offered": True},
    )
    stored = await runtime.commit_turn(
        offered,
        {**_performance("那就先坐一会儿。"), "transition_offered": True},
    )
    second = runtime.prepare_turn(
        stored,
        TurnRequestV2("transition_turn_2", 1, "我答应把话说完。"),
        (),
        scene_complete=True,
        transition_intent="accept",
    )

    with pytest.raises(ValueError, match="numeric_transition_performance_invalid"):
        await runtime.commit_turn(second, _performance("旧场景继续。"))

    committed = await runtime.commit_turn(
        second,
        _transition_performance(second.session.current_node_id),
    )
    restored = await runtime.restore_session(committed.session.session_id)

    assert restored is not None
    assert restored.session.current_node_id == second.session.current_node_id
    assert restored.session.performance_history[-1]["visible_node_id"] == second.session.current_node_id
    timeline = restored.session.performance_history[-1]["timeline_projection"]
    assert timeline["scene_scope"]["visit_id"].endswith(":r2")
    assert [event["kind"] for event in timeline["events"]] == [
        "scene_left", "scene_entered",
    ]


@pytest.mark.asyncio
async def test_numeric_v2_route_change_accepts_empty_deduplicated_bridge(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_empty_transition_bridge",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    first = runtime.prepare_turn(
        stored,
        TurnRequestV2("empty_bridge_1", 0, "我先听你说。"),
        (),
        scene_complete=False,
    )
    # First write the transition proposal into the previous turn's visible result, simulating that the Actor has publicly proposed the next step.
    offered = replace(
        first,
        session=replace(first.session, transition_offered=True),
        ledger_event={**first.ledger_event, "transition_offered": True},
    )
    stored = await runtime.commit_turn(
        offered,
        {**_performance("那就先坐一会儿。"), "transition_offered": True},
    )
    second = runtime.prepare_turn(
        stored,
        TurnRequestV2("empty_bridge_2", 1, "我答应把话说完。"),
        (),
        scene_complete=True,
        transition_intent="accept",
    )
    finalized = runtime.engine.finalize_transition_performance(
        second,
        {
            "suggested_inputs": [],
            "segments": [
                {
                    "phase": "source_response",
                    "performance": "（收好旧信）那就明天再说。",
                },
                {
                    "phase": "transition_bridge",
                    "scene_narration": "",
                },
                {
                    "phase": "target_opening",
                    "performance": "（推开店门）早上好。",
                },
            ],
        },
        target_opening="第二天清晨，花店重新开门。",
    )

    committed = await runtime.commit_turn(second, finalized)
    restored = await runtime.restore_session(committed.session.session_id)

    assert restored is not None
    transition = restored.session.performance_history[-1]
    assert transition["segments"][1]["scene_narration"] == ""
    assert transition["segments"][2]["scene_narration"] == "第二天清晨，花店重新开门。"


@pytest.mark.asyncio
async def test_numeric_v2_session_creation_falls_back_without_hardlinks(tmp_path, monkeypatch):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)

    def reject_hardlink(*_args, **_kwargs):
        raise OSError("hard links unsupported")

    monkeypatch.setattr(numeric_v2_store.os, "link", reject_hardlink)

    stored = await runtime.start_session(
        session_id="runtime_no_hardlink",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    assert stored.session.session_id == "runtime_no_hardlink"
    assert (tmp_path / "numeric_v2" / "sessions" / "runtime_no_hardlink.json").is_file()


@pytest.mark.asyncio
async def test_numeric_v2_session_creation_rolls_back_when_index_write_fails(
    tmp_path,
    monkeypatch,
):
    """If publishing the recovery index fails, do not leave an unreachable Session file behind."""  # noqa: DOCSTRING_CJK
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)

    def _reject_index(_stories):
        raise OSError("index write failed")

    monkeypatch.setattr(runtime.store, "_write_story_session_index", _reject_index)

    with pytest.raises(OSError, match="index write failed"):
        await runtime.start_session(
            session_id="runtime_index_failure",
            catgirl_binding=_binding(),
            opening_performance=_opening(),
        )

    assert not runtime.store._path("runtime_index_failure").exists()


@pytest.mark.asyncio
async def test_numeric_v2_story_session_index_survives_runtime_recreation(tmp_path):
    story = _branch_story()
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_story_resume",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    restarted_runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    restored = await restarted_runtime.restore_story_session(_binding())

    assert restored is not None
    assert restored.session.session_id == stored.session.session_id
    assert restored.session.revision == 0
    index = (tmp_path / "numeric_v2" / "story_sessions.json").read_text(encoding="utf-8")
    assert "runtime_story_resume" in index
    assert '"character_11111111111111111111111111111111":"runtime_story_resume"' in index


@pytest.mark.asyncio
async def test_numeric_v2_session_writer_rejects_unreadable_story_index(tmp_path):
    """Do not overwrite a corrupt index with an empty index for a new Session."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text("{broken-json", encoding="utf-8")

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_story_session_index_read_failed",
    ):
        await runtime.start_session(
            session_id="runtime_unreadable_index",
            catgirl_binding=_binding(),
            opening_performance=_opening(),
        )

    assert index_path.read_text(encoding="utf-8") == "{broken-json"
    assert not runtime.store._path("runtime_unreadable_index").exists()


@pytest.mark.asyncio
async def test_numeric_v2_session_delete_rejects_unreadable_story_index(tmp_path):
    """When the index is corrupt, a deletion request must not remove the Session file first."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_delete_unreadable_index",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    index_path.write_text("{broken-json", encoding="utf-8")

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_story_session_index_read_failed",
    ):
        await numeric_v2_store.delete_numeric_v2_sessions(
            tmp_path,
            story_id=stored.session.story_package_id,
        )

    assert runtime.store._path(stored.session.session_id).is_file()
    assert index_path.read_text(encoding="utf-8") == "{broken-json"


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt_bytes", [b"{broken-json", b"\xff", b"{}"])
async def test_numeric_v2_session_delete_preserves_unidentifiable_data(tmp_path, corrupt_bytes):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="delete_corrupt_session",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    original_index = index_path.read_bytes()
    session_path.write_bytes(corrupt_bytes)

    # Ordinary listing may skip corrupt files; the strict scan before deletion must not treat unknown ownership as no data.
    assert numeric_v2_store.list_numeric_v2_sessions(tmp_path) == []
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="numeric_session_read_failed"):
        await numeric_v2_store.delete_numeric_v2_sessions(
            tmp_path, character_id=_binding()["character_id"],
        )
    assert session_path.read_bytes() == corrupt_bytes
    assert index_path.read_bytes() == original_index


@pytest.mark.asyncio
async def test_numeric_v2_session_delete_rejects_transient_session_read_failure(
    tmp_path,
    monkeypatch,
):
    """If temporary I/O failure occurs during destructive enumeration, preserve the Session and index."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_delete_unreadable_session",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    path_type = type(session_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == session_path:
            raise PermissionError("temporary session failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_session_read_failed",
    ):
        await numeric_v2_store.delete_numeric_v2_sessions(
            tmp_path,
            story_id=stored.session.story_package_id,
        )

    assert session_path.is_file()
    assert index_path.is_file()


@pytest.mark.asyncio
async def test_numeric_v2_session_delete_rejects_transient_archive_read_failure(
    tmp_path,
    monkeypatch,
):
    """If a cold archive is temporarily unreadable, abort the cascade before deleting any Session."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_delete_unreadable_archive",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    archive_path = (
        tmp_path
        / "numeric_v2"
        / "public_archives"
        / f"{stored.session.session_id}.json"
    )
    archive_path.parent.mkdir(parents=True)
    archive_path.write_text(
        json.dumps(
            {
                "schema": "neko.theater.numeric.v2.public-archive",
                "story_id": stored.session.story_package_id,
                "session_id": stored.session.session_id,
                "character_id": _binding()["character_id"],
                "catgirl_name": _binding()["catgirl_name"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    path_type = type(archive_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == archive_path:
            raise PermissionError("temporary archive failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_public_archive_read_failed",
    ):
        await numeric_v2_store.delete_numeric_v2_sessions(
            tmp_path,
            story_id=stored.session.story_package_id,
        )

    assert session_path.is_file()
    assert archive_path.is_file()
    assert index_path.is_file()


@pytest.mark.asyncio
async def test_numeric_v2_story_restore_ignores_sessions_from_other_stories(tmp_path):
    story = _branch_story()
    other_story = deepcopy(story)
    other_story["meta"]["story_id"] = "numeric_other_story"
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    registry.import_package(other_story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    other_runtime = NumericV2Runtime(NumericV2Engine.from_mapping(other_story), tmp_path)

    current = await runtime.start_session(
        session_id="runtime_current_story",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    await other_runtime.start_session(
        session_id="runtime_other_story",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["stories"].pop(story["meta"]["story_id"])
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    audit_numeric_v2_storage(
        tmp_path,
        registry,
        character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    restored = await runtime.restore_story_session(_binding())

    assert restored is not None
    assert restored.session.session_id == current.session.session_id


@pytest.mark.asyncio
async def test_numeric_v2_commit_rejects_session_ended_during_model_wait(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_ended_during_turn",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        stored,
        TurnRequestV2("turn_after_end", 0, "这轮不应覆盖结束状态。"),
        (),
        scene_complete=False,
    )
    await runtime.end_session(
        stored.session.session_id,
        base_revision=0,
        base_lifecycle_revision=0,
        reason="user_exit",
    )

    with pytest.raises(numeric_v2_store.NumericV2StoreRevisionConflictError, match="session_already_ended"):
        await runtime.commit_turn(outcome, _performance("不应提交。"))

    restored = await runtime.restore_session(stored.session.session_id)
    assert restored is not None
    assert restored.session.status == "ended"
    assert restored.session.revision == 0


@pytest.mark.asyncio
async def test_turn_prepared_before_exit_cannot_commit_after_resume(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    current = await runtime.start_session(session_id="lifecycle_turn", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = runtime.prepare_turn(current, TurnRequestV2("stale", 0, "old input"), ())
    await runtime.end_session(current.session.session_id, base_revision=0, base_lifecycle_revision=0, reason="user_exit")
    resumed = await runtime.resume_session(current.session.session_id, base_revision=0, base_lifecycle_revision=1)
    with pytest.raises(numeric_v2_store.NumericV2StoreRevisionConflictError, match="numeric_base_lifecycle_revision_mismatch"):
        await runtime.commit_turn(outcome, _performance("stale response"))
    assert await runtime.restore_session(current.session.session_id) == resumed
    fresh = runtime.prepare_turn(resumed, TurnRequestV2("fresh", 0, "new input"), ())
    committed = await runtime.commit_turn(fresh, _performance("fresh response"))
    assert committed.session.lifecycle_revision == 2
    assert await runtime.restore_session(current.session.session_id) == committed


@pytest.mark.asyncio
async def test_numeric_v2_lifecycle_revision_rejects_delayed_end_and_resume(tmp_path):
    """Within the same performance turn, an older finish or continue request must not overwrite a newer lifecycle state."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    started = await runtime.start_session(
        session_id="runtime_lifecycle_fence",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    ended = await runtime.end_session(
        started.session.session_id,
        base_revision=0,
        base_lifecycle_revision=0,
        reason="user_exit",
    )
    resumed = await runtime.resume_session(
        started.session.session_id,
        base_revision=0,
        base_lifecycle_revision=1,
    )
    ended_again = await runtime.end_session(
        started.session.session_id,
        base_revision=0,
        base_lifecycle_revision=2,
        reason="user_exit",
    )

    with pytest.raises(numeric_v2_store.NumericV2StoreRevisionConflictError):
        await runtime.resume_session(
            started.session.session_id,
            base_revision=0,
            base_lifecycle_revision=1,
        )

    resumed_again = await runtime.resume_session(
        started.session.session_id,
        base_revision=0,
        base_lifecycle_revision=3,
    )
    with pytest.raises(numeric_v2_store.NumericV2StoreRevisionConflictError):
        await runtime.end_session(
            started.session.session_id,
            base_revision=0,
            base_lifecycle_revision=2,
            reason="user_exit",
        )

    assert ended.session.lifecycle_revision == 1
    assert resumed.session.lifecycle_revision == 2
    assert ended_again.session.lifecycle_revision == 3
    assert resumed_again.session.lifecycle_revision == 4
    assert resumed_again.session.status == "active"
    assert resumed_again.session.revision == 0


@pytest.mark.asyncio
async def test_numeric_v2_story_restore_prunes_legacy_duplicate_sessions(tmp_path):
    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    await runtime.start_session(
        session_id="runtime_story_old",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    newer = await runtime.start_session(
        session_id="runtime_story_new",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    (tmp_path / "numeric_v2" / "story_sessions.json").unlink()
    old_path = tmp_path / "numeric_v2" / "sessions" / "runtime_story_old.json"
    new_path = tmp_path / "numeric_v2" / "sessions" / "runtime_story_new.json"
    os.utime(old_path, ns=(1_000_000_000, 1_000_000_000))
    os.utime(new_path, ns=(2_000_000_000, 2_000_000_000))

    audit_numeric_v2_storage(
        tmp_path,
        registry,
        character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    restored = await runtime.restore_story_session(_binding())

    assert restored is not None
    assert restored.session.session_id == newer.session.session_id
    session_files = list((tmp_path / "numeric_v2" / "sessions").glob("*.json"))
    assert [path.stem for path in session_files] == ["runtime_story_new"]


@pytest.mark.asyncio
async def test_numeric_v2_startup_audit_never_deletes_quarantined_sessions(tmp_path):
    """Quarantine is recovery storage: only an explicit delete or forget may erase it."""

    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    valid = await runtime.start_session(
        session_id="runtime_valid_after_audit",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    quarantine_root = tmp_path / "numeric_v2" / "quarantine"
    quarantine_root.mkdir(parents=True)
    earlier = {}
    for index in range(8):
        path = quarantine_root / f"invalid-1-{index:032x}-earlier_{index}.json"
        path.write_text("{", encoding="utf-8")
        os.utime(path, ns=(10**18, 10**18 + index))
        earlier[path.name] = path.read_bytes()
    session_root = tmp_path / "numeric_v2" / "sessions"
    # Old ledgers (mtime far in the past) quarantined in this run keep their
    # original mtime through os.replace unless the audit refreshes it.
    for index in range(9):
        path = session_root / f"corrupt_{index}.json"
        path.write_text("{", encoding="utf-8")
        os.utime(path, ns=(10**9, 10**9 + index))
    before = time.time_ns()

    result = audit_numeric_v2_storage(
        tmp_path,
        registry,
        character_ids_by_name={"Lan": _binding()["character_id"]},
    )
    again = audit_numeric_v2_storage(
        tmp_path,
        registry,
        character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    assert result["quarantined"] == 9 and again["quarantined"] == 0
    files = {path.name: path for path in quarantine_root.iterdir()}
    assert len(files) == 8 + 9
    assert {name: files[name].read_bytes() for name in earlier} == earlier
    fresh = [path for name, path in files.items() if name not in earlier]
    assert all(path.stat().st_mtime_ns >= before - 10**9 for path in fresh)
    assert [path.stem for path in session_root.glob("*.json")] == [
        valid.session.session_id
    ]
    restored = await runtime.restore_story_session(_binding())
    assert restored is not None
    assert restored.session.session_id == valid.session.session_id


@pytest.mark.asyncio
async def test_numeric_v2_startup_audit_does_not_quarantine_transient_io_failure(
    tmp_path,
    monkeypatch,
):
    """A temporary read failure must abort the audit rather than move a valid Session as corrupt data."""  # noqa: DOCSTRING_CJK

    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_transient_audit_failure",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    original_read_summary = numeric_v2_maintenance._read_numeric_v2_session_summary

    def transient_read(path, *args, **kwargs):
        if path == session_path:
            raise PermissionError("temporary storage failure")
        return original_read_summary(path, *args, **kwargs)

    monkeypatch.setattr(
        numeric_v2_maintenance,
        "_read_numeric_v2_session_summary",
        transient_read,
    )

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_session_audit_read_failed",
    ):
        audit_numeric_v2_storage(
            tmp_path,
            registry,
            character_ids_by_name={"Lan": _binding()["character_id"]},
        )

    assert session_path.is_file()
    assert not list((tmp_path / "numeric_v2" / "quarantine").glob("*"))


@pytest.mark.asyncio
async def test_numeric_v2_startup_audit_quarantines_missing_story_session(tmp_path):
    """Quarantine an orphan Session whose script is confirmed deleted; do not mistake it for a temporary I/O failure."""  # noqa: DOCSTRING_CJK

    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_missing_story_audit",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    registry.delete_package(story["meta"]["story_id"])

    result = audit_numeric_v2_storage(
        tmp_path,
        registry,
        character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    assert result == {"valid": 0, "quarantined": 1}
    assert not session_path.exists()
    assert len(list((tmp_path / "numeric_v2" / "quarantine").glob("*"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["upgrade", "compile", "io", "unknown"])
async def test_audit_keeps_all_sessions_when_package_cannot_be_loaded(tmp_path, monkeypatch, failure):
    from services.theater.numeric_v2_registry import NumericV2PackageError
    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    for i in range(8):
        await runtime.start_session(session_id=f"preserve_{i}", catgirl_binding=_binding(), opening_performance=_opening())
    index = tmp_path / "numeric_v2/story_sessions.json"
    before = {path: path.read_bytes() for path in runtime.store.root.glob("*.json")}
    original_index = index.read_bytes()
    calls = []
    def load(story_id):
        calls.append(story_id)
        if failure == "unknown":
            raise RuntimeError("unexpected loader failure")
        if failure == "io":
            raise NumericV2PackageError("read failed") from OSError("unreadable")
        raise NumericV2PackageError("numeric_v2_upgrade_required" if failure == "upgrade" else "compile failed")
    monkeypatch.setattr(registry, "load_engine", load)
    if failure in {"io", "unknown"}:
        with pytest.raises((numeric_v2_store.NumericV2StoreError, RuntimeError)):
            audit_numeric_v2_storage(tmp_path, registry)
    else:
        assert audit_numeric_v2_storage(tmp_path, registry) == {"valid": 0, "quarantined": 0}
    assert len(calls) == 1
    assert json.loads(index.read_bytes()) == json.loads(original_index)
    assert all(path.read_bytes() == contents for path, contents in before.items())
    assert not list((tmp_path / "numeric_v2/quarantine").glob("*"))


@pytest.mark.asyncio
async def test_numeric_v2_recovers_prepared_story_delete_after_interruption(tmp_path):
    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_delete_interrupted",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    public_archive = tmp_path / "numeric_v2" / "public_archives" / "archive.json"
    public_archive.parent.mkdir(parents=True)
    public_archive.write_text(json.dumps({
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story["meta"]["story_id"],
        "session_id": stored.session.session_id,
        "character_id": _binding()["character_id"],
        "catgirl_name": _binding()["catgirl_name"],
    }), encoding="utf-8")
    archive_store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    receipt = archive_store.create_or_get(stored.session)
    numeric_v2_maintenance._prepare_delete_transaction(
        tmp_path,
        registry,
        story["meta"]["story_id"],
    )
    await numeric_v2_store.delete_numeric_v2_sessions(
        tmp_path,
        story_id=story["meta"]["story_id"],
    )
    archive_store.delete_receipts(story_id=story["meta"]["story_id"])
    registry.delete_package(story["meta"]["story_id"])

    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert registry.package_path(story["meta"]["story_id"]).is_file()
    assert runtime.store._path(stored.session.session_id).is_file()
    assert public_archive.is_file()
    assert archive_store.load(receipt["receipt_id"]) is not None
    restored = await runtime.restore_story_session(_binding())
    assert restored is not None
    assert restored.session.session_id == stored.session.session_id


def test_numeric_v2_delete_preserves_backup_when_rollback_fails(tmp_path, monkeypatch):
    from services.theater import numeric_v2_maintenance

    transaction_dir = tmp_path / "numeric_v2" / "delete_transactions" / "pending"
    transaction_dir.mkdir(parents=True)
    manifest_path = transaction_dir / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        numeric_v2_maintenance,
        "_prepare_delete_transaction",
        lambda *_: (transaction_dir, manifest_path, {}),
    )

    def fail_delete(*args, **kwargs):
        raise OSError("delete failed")

    def fail_rollback(*args):
        raise OSError("rollback failed")

    monkeypatch.setattr(
        numeric_v2_maintenance,
        "_delete_numeric_v2_sessions_unlocked",
        fail_delete,
    )
    monkeypatch.setattr(
        numeric_v2_maintenance,
        "_restore_delete_transaction",
        fail_rollback,
    )

    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="numeric_story_delete_rollback_failed"):
        numeric_v2_maintenance._delete_story_files(tmp_path, object(), "story")

    assert manifest_path.is_file()


@pytest.mark.asyncio
async def test_numeric_v2_restart_replaces_ended_session_in_same_catgirl_slot(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    old = await runtime.start_session(
        session_id="runtime_story_ended",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    ended = await runtime.end_session(
        old.session.session_id,
        base_revision=0,
        base_lifecycle_revision=0,
        reason="user_exit",
    )
    # Reopening must explicitly identify the old Session being replaced, keeping tests and production on the same atomic replacement path.
    restarted = await runtime.replace_active_session(
        previous_session_id=old.session.session_id,
        session_id="runtime_story_reopened",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    assert ended.session.status == "ended"
    assert restarted.session.session_id == "runtime_story_reopened"
    assert restarted.session.status == "active"
    assert not (tmp_path / "numeric_v2" / "sessions" / "runtime_story_ended.json").exists()
    restored = await runtime.restore_story_session(_binding())
    assert restored is not None
    assert restored.session.session_id == "runtime_story_reopened"


@pytest.mark.asyncio
async def test_numeric_v2_preserves_one_session_per_story_and_catgirl(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    lan = await runtime.start_session(
        session_id="runtime_lan",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    other_binding = {
        **_binding(),
        "character_id": "character_22222222222222222222222222222222",
        "catgirl_id": "catgirl:character_22222222222222222222222222222222",
        "catgirl_name": "Mio",
        "profile_revision": "characters:mio",
        "profile_hash": "sha256:mio",
    }
    mio = await runtime.start_session(
        session_id="runtime_mio",
        catgirl_binding=other_binding,
        opening_performance=_opening(),
    )

    assert (await runtime.restore_story_session(_binding())).session.session_id == lan.session.session_id
    assert (await runtime.restore_story_session(other_binding)).session.session_id == mio.session.session_id

    # Replace only the current neko's recovery slot; the other neko's Session must remain unchanged.
    restarted_lan = await runtime.replace_active_session(
        previous_session_id=lan.session.session_id,
        session_id="runtime_lan_restarted",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )

    session_files = sorted(
        path.stem
        for path in (tmp_path / "numeric_v2" / "sessions").glob("*.json")
    )
    assert session_files == ["runtime_lan_restarted", "runtime_mio"]
    assert (await runtime.restore_story_session(_binding())).session == restarted_lan.session
    assert (await runtime.restore_story_session(other_binding)).session == mio.session


@pytest.mark.asyncio
async def test_numeric_v2_indexed_restore_does_not_scan_unrelated_session_files(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_indexed_only",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    corrupt_path = tmp_path / "numeric_v2" / "sessions" / "unrelated_corrupt.json"
    corrupt_path.write_text("{", encoding="utf-8")

    restored = await runtime.restore_story_session(_binding())

    assert restored is not None
    assert restored.session.session_id == stored.session.session_id
    assert corrupt_path.read_text(encoding="utf-8") == "{"


@pytest.mark.asyncio
async def test_numeric_v2_indexed_restore_propagates_transient_read_failure(
    tmp_path,
    monkeypatch,
):
    """If the recovery slot is temporarily unreadable, abort rather than treat valid progress as absent."""  # noqa: DOCSTRING_CJK

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_indexed_transient_failure",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    path_type = type(session_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == session_path:
            raise PermissionError("temporary storage failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_session_read_failed",
    ):
        await runtime.restore_story_session(_binding())

    assert session_path.is_file()


@pytest.mark.asyncio
async def test_numeric_v2_character_id_survives_rename_but_blocks_same_name_reuse(
    tmp_path,
):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    original_binding = {**_binding(), "player_address": "旧称呼"}
    original = await runtime.start_session(
        session_id="runtime_character_identity",
        catgirl_binding=original_binding,
        opening_performance=_opening(),
    )
    renamed_binding = {
        **_binding(),
        "catgirl_name": "Lan Renamed",
        "player_address": "新称呼",
    }
    await update_numeric_v2_character_bindings(
        tmp_path,
        character_id=_binding()["character_id"],
        legacy_catgirl_name="Lan",
        catgirl_binding=renamed_binding,
    )

    restored_after_rename = await runtime.restore_story_session(renamed_binding)
    reused_name_binding = {
        **_binding(),
        "character_id": "character_33333333333333333333333333333333",
        "catgirl_id": "catgirl:character_33333333333333333333333333333333",
    }

    assert restored_after_rename is not None
    assert restored_after_rename.session.session_id == original.session.session_id
    assert restored_after_rename.session.catgirl_binding == {
        **renamed_binding,
        "player_address": "旧称呼",
    }
    assert await runtime.restore_story_session(reused_name_binding) is None


@pytest.mark.asyncio
async def test_numeric_v2_keeps_playing_when_scene_is_incomplete(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_scene_incomplete",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    stored = await runtime.commit_turn(
        runtime.prepare_turn(
            stored,
            TurnRequestV2("turn_1", 0, "先把眼前的误会说清楚。"),
            (),
            scene_complete=False,
        ),
        _performance("我们先说清楚。"),
    )

    second = runtime.prepare_turn(
        stored,
        TurnRequestV2("turn_2", 1, "这件事还没有解决。"),
        (),
        scene_complete=False,
    )

    assert second.route is None
    assert second.route_status == "playing"
    assert second.session.current_node_id == "start"
    assert second.ledger_event["scene_complete"] is False


def test_numeric_v2_rejects_model_invented_metric_criterion():
    engine = NumericV2Engine.from_mapping(_branch_story())

    with pytest.raises(ValueError, match="metric_change_criterion_invalid"):
        MetricChangeV2.from_mapping(
            {
                "metric_id": "trust",
                "delta": 1,
                "criterion": "模型自行补充的依据",
                "evidence": "玩家说会留下",
            },
            engine.metric_schema,
        )


@pytest.mark.asyncio
async def test_numeric_v2_uncommitted_candidate_does_not_change_session(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_atomic",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    runtime.prepare_turn(
        stored,
        TurnRequestV2("turn_not_committed", 0, "这轮模拟 Actor 失败。"),
        (),
    )

    restored = await runtime.restore_session("runtime_atomic")
    assert restored is not None
    assert restored.session.revision == 0
    assert restored.session.performance_history == ()
    assert restored.ledger_events == ()


@pytest.mark.asyncio
async def test_numeric_v2_restore_replays_fact_operations_from_ledger(tmp_path):
    """When recovering an archive, replay fact operations; do not only recompute numbers and scene position."""  # noqa: DOCSTRING_CJK

    story = _branch_story()
    story["fact_contract"] = {
        "facts": {
            "prop:old_letter": {"value_type": "string", "visibility": "public"},
        }
    }
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_fact_replay",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        stored,
        TurnRequestV2("fact_turn", 0, "我看到了旧信。"),
        (),
        fact_operations=(
            {
                "op": "set",
                "key": "prop:old_letter",
                "value": "柜台抽屉里的旧信",
                "visibility": "public",
            },
        ),
    )
    await runtime.commit_turn(outcome, _performance("我先记下这件事。"))

    restored = await runtime.restore_session("runtime_fact_replay")
    assert restored is not None
    assert restored.session.story_state["facts"]["prop:old_letter"]["value"] == "柜台抽屉里的旧信"
    assert restored.ledger_events[0]["fact_operations"][0]["key"] == "prop:old_letter"

    forked = await runtime.fork_session_for_test(
        "runtime_fact_replay",
        session_id="runtime_fact_replay_fork",
        through_revision=1,
    )
    assert forked.session.story_state == restored.session.story_state
    assert forked.ledger_events[0]["fact_operations"] == restored.ledger_events[0]["fact_operations"]


@pytest.mark.asyncio
async def test_numeric_v2_restore_rejects_tampered_ledger(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_tamper",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        stored,
        TurnRequestV2("turn_1", 0, "先聊聊。"),
        (),
    )
    committed = await runtime.commit_turn(outcome, _performance("好。"))
    path = runtime.store._path(committed.session.session_id)
    payload = deepcopy(json.loads(path.read_text(encoding="utf-8")))
    payload["ledger_events"][0]["after_metrics"]["trust"] = 99
    payload["session"]["metrics"]["trust"] = 99
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("runtime_tamper")


@pytest.mark.asyncio
async def test_numeric_v2_restore_rejects_truncated_performance_history(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_truncated_performance",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        stored,
        TurnRequestV2("turn_1", 0, "先聊聊。"),
        (),
    )
    committed = await runtime.commit_turn(outcome, _performance("好。"))
    path = runtime.store._path(committed.session.session_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["session"]["performance_history"] = []
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(
        numeric_v2_store.NumericV2StoreError,
        match="numeric_performance_history_mismatch",
    ):
        await runtime.restore_session("runtime_truncated_performance")


@pytest.mark.asyncio
async def test_session_commit_rechecks_fence_after_waiting_for_file_lock(tmp_path):
    import asyncio
    from contextlib import contextmanager
    writable = True

    @contextmanager
    def transaction():
        if not writable:
            raise PermissionError("maintenance")
        yield

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path, write_transaction=transaction)
    current = await runtime.start_session(session_id="fenced", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = runtime.prepare_turn(current, TurnRequestV2("late", 0, "input"), ())
    async with numeric_v2_store._lock(runtime.store._path("fenced")):
        task = asyncio.create_task(runtime.commit_turn(outcome, _performance("response")))
        await asyncio.sleep(0)
        assert not task.done()
        writable = False
    with pytest.raises(PermissionError, match="maintenance"):
        await task
    assert await runtime.restore_session("fenced") == current


@pytest.mark.asyncio
async def test_session_store_disk_work_and_fence_run_off_event_loop(tmp_path, monkeypatch):
    """Ledger replay, file I/O and the storage fence must never run on the loop thread."""
    from contextlib import contextmanager
    import threading

    loop_thread = threading.get_ident()
    observed = {"fence": [], "read": [], "replay": [], "write": []}

    @contextmanager
    def transaction():
        observed["fence"].append(threading.get_ident())
        yield

    store_type = numeric_v2_store.NumericV2SessionStore
    for key, name in (("read", "_read"), ("replay", "_validate_chain"), ("write", "_write")):
        original = getattr(store_type, name)

        def tracked(self, *args, _original=original, _key=key, **kwargs):
            observed[_key].append(threading.get_ident())
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(store_type, name, tracked)

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path, write_transaction=transaction)
    current = await runtime.start_session(session_id="off_loop", catgirl_binding=_binding(), opening_performance=_opening())
    outcome = runtime.prepare_turn(current, TurnRequestV2("off_loop_turn", 0, "input"), ())
    await runtime.commit_turn(outcome, _performance("response"))
    assert (await runtime.restore_session("off_loop")).session.revision == 1
    await runtime.store.load_for_lifecycle("off_loop")
    ended = await runtime.store.end_session("off_loop", base_revision=1, base_lifecycle_revision=0, reason="user_exit")
    await runtime.store.resume_session("off_loop", base_revision=1, base_lifecycle_revision=ended.session.lifecycle_revision)
    await runtime.store.forget_history_through_current_revision("off_loop")

    for key, threads in observed.items():
        assert threads, key
        assert loop_thread not in threads, key


@pytest.mark.parametrize('writer', ['index', 'payload', 'session', 'exclusive', 'archive'])
@pytest.mark.parametrize('failure', ['write', 'flush', 'fsync'])
def test_failed_atomic_writes_remove_temporary_files(tmp_path, monkeypatch, writer, failure):
    from contextlib import contextmanager

    path = tmp_path / 'original.json'
    path.write_bytes(b'original')
    original = numeric_v2_store.tempfile.NamedTemporaryFile

    @contextmanager
    def failing_temporary(**kwargs):
        with original(**kwargs) as stream:
            class Proxy:
                name = stream.name

                def __getattr__(self, name):
                    if name == failure:
                        def fail(*args):
                            raise OSError('disk failure')
                        return fail
                    return getattr(stream, name)
            yield Proxy()

    monkeypatch.setattr(numeric_v2_store.tempfile, 'NamedTemporaryFile', failing_temporary)
    if failure == 'fsync':
        def fail_fsync(*args):
            raise OSError('disk failure')
        monkeypatch.setattr(numeric_v2_store.os, 'fsync', fail_fsync)
    error = numeric_v2_archive.NumericV2ArchiveError if writer == 'archive' else OSError
    with pytest.raises(error, match='numeric_end_receipt_write_failed' if writer == 'archive' else 'disk failure'):
        if writer == 'index':
            numeric_v2_store._write_story_session_slots(path, {'story': {'character': 'session'}})
        elif writer == 'payload':
            numeric_v2_store._atomic_write_json_payload(path, {'next': True})
        elif writer == 'archive':
            numeric_v2_archive.NumericV2ArchiveStore._write(path, {'next': True})
        else:
            engine = NumericV2Engine.from_mapping(_branch_story())
            session = engine.create_session(session_id='write', catgirl_binding=_binding(), opening_performance=_opening())
            numeric_v2_store.NumericV2SessionStore(tmp_path, engine)._write(
                path, numeric_v2_store.NumericV2StoredSession(session, ()), exclusive=writer == 'exclusive',
            )
    assert path.read_bytes() == b'original'
    assert list(tmp_path.glob('.*.tmp')) == []


@pytest.mark.asyncio
async def test_inflight_turn_preserves_committed_forget_boundary(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    current = await runtime.start_session(session_id='forget-inflight', catgirl_binding=_binding(), opening_performance=_opening())
    current = await runtime.commit_turn(
        runtime.prepare_turn(current, TurnRequestV2('first', 0, 'old input'), (), scene_complete=False),
        _performance('old response'),
    )
    candidate = runtime.prepare_turn(current, TurnRequestV2('inflight', 1, 'new input'), (), scene_complete=False)
    await runtime.store.forget_history_through_current_revision('forget-inflight')
    committed = await runtime.commit_turn(candidate, _performance('new response'))
    assert committed.session.revision == 2
    assert committed.session.forgotten_through_revision == 1
    archive = numeric_v2_archive.build_numeric_v2_public_archive(title='test', session=committed.session, ending=None)
    assert archive['opening']['performance'] == ''
    assert [turn['player_input'] for turn in archive['turns']] == ['new input']
    cold = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    assert await cold.restore_session('forget-inflight') == committed
    with pytest.raises(numeric_v2_store.NumericV2StoreRevisionConflictError):
        await runtime.commit_turn(candidate, _performance('new response'))
    assert len((await cold.restore_session('forget-inflight')).ledger_events) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('character_id', ['', '  ', None])
async def test_replace_rejects_empty_character_before_mutation(tmp_path, character_id):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    original = await runtime.start_session(session_id='old', catgirl_binding=_binding(), opening_performance=_opening())
    replacement = runtime.engine.create_session(session_id='next', catgirl_binding={**_binding(), 'character_id': character_id or ''}, opening_performance=_opening())
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match='numeric_story_session_index_invalid'):
        await runtime.store.replace_active('old', replacement)
    assert await runtime.restore_story_session(_binding()) == original
    assert not runtime.store._path('next').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_rename_never_publishes_isolated_snapshots(tmp_path, monkeypatch, legacy):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(session_id='middle', catgirl_binding=_binding(), opening_performance=_opening())
    for name in ['aaa-isolated', 'zzz-isolated']:
        await runtime.store.create_isolated_snapshot(replace(stored, session=replace(stored.session, session_id=name)))
    index_path = runtime.store._story_session_index_path
    if legacy:
        numeric_v2_store._write_story_session_slots(index_path, {runtime.engine.story_id: {'Lan': 'middle'}})
    original_list = numeric_v2_store.list_numeric_v2_sessions

    def list_under_index_lock(*args, **kwargs):
        assert numeric_v2_store._lock(index_path).locked()
        return original_list(*args, **kwargs)

    monkeypatch.setattr(numeric_v2_store, 'list_numeric_v2_sessions', list_under_index_lock)
    binding = {**_binding(), 'catgirl_name': 'Renamed'}
    await update_numeric_v2_character_bindings(tmp_path, character_id=binding['character_id'], legacy_catgirl_name='Lan', catgirl_binding=binding)
    assert (await runtime.restore_story_session(binding)).session.session_id == 'middle'
    assert numeric_v2_store._read_story_session_slots(index_path) == {runtime.engine.story_id: {binding['character_id']: 'middle'}}


@pytest.mark.asyncio
@pytest.mark.parametrize('corrupt_bytes', [b'{broken-json', b'\xff', b'{}'])
async def test_delete_preserves_unidentifiable_public_archive(tmp_path, corrupt_bytes):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(session_id='keep', catgirl_binding=_binding(), opening_performance=_opening())
    archive_path = tmp_path / 'numeric_v2/public_archives/broken.json'
    archive_path.parent.mkdir()
    archive_path.write_bytes(corrupt_bytes)
    assert numeric_v2_store.list_numeric_v2_public_archives(tmp_path) == []
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match='numeric_public_archive_read_failed'):
        await numeric_v2_store.delete_numeric_v2_sessions(tmp_path, story_id=runtime.engine.story_id)
    assert archive_path.read_bytes() == corrupt_bytes
    assert await runtime.restore_story_session(_binding()) == stored


@pytest.mark.asyncio
async def test_session_delete_worker_keeps_lock_until_cancellation_finishes(tmp_path, monkeypatch):
    import asyncio
    import threading

    started, release = threading.Event(), threading.Event()
    main_thread = threading.get_ident()

    def delete(*args, **kwargs):
        assert threading.get_ident() != main_thread
        started.set()
        assert release.wait(3)
        return []

    monkeypatch.setattr(numeric_v2_store, '_delete_numeric_v2_sessions_unlocked', delete)
    task = asyncio.create_task(numeric_v2_store.delete_numeric_v2_sessions(tmp_path, story_id='story'))
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    await asyncio.sleep(0)
    lock = numeric_v2_store._lock(tmp_path / 'numeric_v2/story_sessions.json')
    try:
        assert lock.locked() and not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not lock.locked()


@pytest.mark.asyncio
async def test_replacement_normalizes_character_slot(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    await runtime.start_session(session_id='previous', catgirl_binding=_binding(), opening_performance=_opening())
    binding = {**_binding(), 'character_id': '  ' + _binding()['character_id'] + '  '}
    replacement = runtime.engine.create_session(session_id='replacement', catgirl_binding=binding, opening_performance=_opening())
    await runtime.store.replace_active('previous', replacement)
    assert await runtime.store.get_story_session_id(runtime.engine.story_id, _binding()['character_id']) == 'replacement'


@pytest.mark.parametrize('mode', ['terminate', 'race'])
def test_numeric_v2_exclusive_publication_is_atomic_across_processes(tmp_path, tmp_path_factory, mode):
    """A killed writer exposes no final file; racing writers never overwrite a winner."""
    from pathlib import Path
    import subprocess
    import sys
    import time

    from tests.process_isolation import child_process_env

    child_env = child_process_env(tmp_path_factory.mktemp('child-runtime-root'))
    worker = r'''
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
# Cold initialization can exceed a Windows pipe buffer before reaching pause().
print('startup diagnostic ' * 512, flush=True)
print('startup diagnostic ' * 512, file=sys.stderr, flush=True)
from services.theater.numeric_v2_store import NumericV2SessionStore, NumericV2StoredSession, NumericV2SessionExistsError
root, mode, marker, writer_id = sys.argv[1:]
store = NumericV2SessionStore(Path(root), None)
path = store._path('publication')
def pause():
    Path(marker).write_text('ready')
    sys.stdin.readline()
def unsupported(*args, **kwargs):
    raise OSError('hard links unsupported')
os.link = unsupported
if mode == 'terminate':
    original_fdopen, original_replace = os.fdopen, os.replace
    def before_fdopen(*args, **kwargs):
        pause()
        return original_fdopen(*args, **kwargs)
    def before_replace(source, target):
        if Path(target) == path:
            pause()
        return original_replace(source, target)
    os.fdopen, os.replace = before_fdopen, before_replace
else:
    original_fsync = os.fsync
    def after_fsync(fd):
        original_fsync(fd)
        pause()
    os.fsync = after_fsync
snapshot = NumericV2StoredSession(SimpleNamespace(to_dict=lambda: {'writer_id': writer_id}), ())
try:
    store._write(path, snapshot, exclusive=True)
    print('created', flush=True)
except NumericV2SessionExistsError:
    print('exists', flush=True)
'''
    processes = []
    log_streams = []
    log_paths = []
    final = tmp_path / 'numeric_v2/sessions/publication.json'
    try:
        for i in range(1 if mode == 'terminate' else 2):
            marker = tmp_path / f'writer-{i}.ready'
            stdout_path = tmp_path / f'writer-{i}.stdout.log'
            stderr_path = tmp_path / f'writer-{i}.stderr.log'
            stdout_log = stdout_path.open('w', encoding='utf-8')
            stderr_log = stderr_path.open('w', encoding='utf-8')
            log_streams.extend([stdout_log, stderr_log])
            log_paths.append((stdout_path, stderr_path))
            # Waiting for marker while leaving PIPE unread can deadlock a
            # verbose child before publication. Files impose no pipe capacity.
            process = subprocess.Popen([sys.executable, '-c', worker, str(tmp_path), mode, str(marker), str(i)],
                cwd=Path(__file__).resolve().parents[2], stdin=subprocess.PIPE,
                stdout=stdout_log, stderr=stderr_log, text=True, env=child_env)
            processes.append(process)
            # Cold imports may exceed 10 seconds on a fully loaded Windows
            # xdist runner; the publication/termination assertions stay exact.
            deadline = time.monotonic() + 30
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert marker.exists(), f'writer failed to reach publication: {process.poll()}'
        if mode == 'terminate':
            processes[0].terminate()
            processes[0].wait(timeout=5)
            assert not final.exists(), 'a terminated writer must not leave partial final JSON'
            # The OS must release the publication lock after termination.
            store = numeric_v2_store.NumericV2SessionStore(tmp_path, None)
            from types import SimpleNamespace
            snapshot = numeric_v2_store.NumericV2StoredSession(SimpleNamespace(to_dict=lambda: {'writer_id': 'retry'}), ())
            store._write(final, snapshot, exclusive=True)
            assert json.loads(final.read_text(encoding='utf-8'))['session']['writer_id'] == 'retry'
        else:
            for process in processes:
                process.stdin.write('publish\n')
                process.stdin.flush()
            for process in processes:
                process.communicate(timeout=10)
            outputs = [
                (stdout_path.read_text(encoding='utf-8', errors='replace'),
                 stderr_path.read_text(encoding='utf-8', errors='replace'))
                for stdout_path, stderr_path in log_paths
            ]
            assert all(process.returncode == 0 for process in processes), outputs
            # Cold imports may log; the final line is the worker's result.
            results = [out.strip().splitlines()[-1] for out, _ in outputs]
            assert sorted(results) == ['created', 'exists']
            winner = str(results.index('created'))
            assert json.loads(final.read_text(encoding='utf-8'))['session']['writer_id'] == winner
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
        for stream in log_streams:
            stream.close()


def test_maintenance_quarantines_unparseable_public_archives_without_trimming(tmp_path, monkeypatch):
    """Unparseable public archives are moved aside, never deleted, so strict scans recover."""
    from types import SimpleNamespace

    from services.theater.numeric_v2_archive import NumericV2ArchiveError, NumericV2ArchiveStore

    monkeypatch.setattr(numeric_v2_maintenance, "_MAINTAINED_ROOTS", set())
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    store = NumericV2ArchiveStore(tmp_path)

    def archive_session(session_id: str):
        return SimpleNamespace(
            story_package_id="story_archive_quarantine",
            session_id=session_id,
            revision=0,
            catgirl_binding={"character_id": "character-b", "catgirl_name": "B"},
            opening_performance={"performance": "你来了。"},
            performance_history=(),
        )

    store.write_public_archive(title="有效档案", session=archive_session("valid"), ending=None)
    store.write_public_archive(title="暂时不可读", session=archive_session("locked"), ending=None)
    valid_path = store._public_archive_path("valid")
    locked_path = store._public_archive_path("locked")
    valid_bytes = valid_path.read_bytes()
    locked_bytes = locked_path.read_bytes()
    corrupt: dict[str, bytes] = {}
    # More files than a bounded quarantine would keep; public archive quarantine deletes none.
    for index in range(8):
        path = store.public_archive_root / f"{index:064x}.json"
        path.write_text(
            ("{broken", "[]", json.dumps({"schema": "other"}))[index % 3],
            encoding="utf-8",
        )
        corrupt[path.name] = path.read_bytes()
    with pytest.raises(numeric_v2_store.NumericV2StoreError):
        numeric_v2_store.list_numeric_v2_public_archives(
            tmp_path, character_id="character-a", raise_on_io_error=True,
        )

    original_read = NumericV2ArchiveStore._read

    def flaky_read(path):
        if path == locked_path:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("locked")
        return original_read(path)

    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(flaky_read))
    result = numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, registry, character_ids_by_name={},
    )
    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(original_read))

    assert result["archives_quarantined"] == len(corrupt)
    quarantine_root = tmp_path / "numeric_v2" / numeric_v2_maintenance.PUBLIC_ARCHIVE_QUARANTINE_DIRNAME
    moved = {path.name.split("-", 3)[3]: path.read_bytes() for path in quarantine_root.iterdir()}
    assert moved == corrupt
    assert valid_path.read_bytes() == valid_bytes
    # A temporarily unreadable archive may still be valid and must be preserved in place.
    assert locked_path.read_bytes() == locked_bytes
    assert not list((tmp_path / "numeric_v2" / "quarantine").glob("*"))
    assert numeric_v2_store.list_numeric_v2_public_archives(
        tmp_path, character_id="character-a", raise_on_io_error=True,
    ) == []


async def _started_story_session(tmp_path, session_id="index_heal"):
    story = _branch_story()
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id=session_id,
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    return story, registry, runtime, stored


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "corrupt_bytes",
    [b"", b"{broken-json", b"\xff", json.dumps({"schema": "other", "stories": {}}).encode()],
)
async def test_audit_quarantines_and_rebuilds_corrupt_story_session_index(tmp_path, corrupt_bytes):
    """A corrupt derived index is moved aside and rebuilt instead of failing every startup."""

    _story, registry, runtime, stored = await _started_story_session(tmp_path)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    index_path.write_bytes(corrupt_bytes)

    result = audit_numeric_v2_storage(
        tmp_path, registry, character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    assert result == {"valid": 1, "quarantined": 0}
    quarantine_root = tmp_path / "numeric_v2" / numeric_v2_maintenance.INDEX_QUARANTINE_DIRNAME
    assert [path.read_bytes() for path in quarantine_root.iterdir()] == [corrupt_bytes]
    restored = await runtime.restore_story_session(_binding())
    assert restored is not None
    assert restored.session.session_id == stored.session.session_id


@pytest.mark.asyncio
async def test_audit_keeps_transiently_unreadable_story_session_index(tmp_path, monkeypatch):
    _story, registry, _runtime, _stored = await _started_story_session(tmp_path)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    original_index = index_path.read_bytes()
    path_type = type(index_path)
    original_read_text = path_type.read_text

    def flaky_read_text(path, *args, **kwargs):
        if path == index_path:
            raise PermissionError("locked")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", flaky_read_text)
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="index_read_failed"):
        audit_numeric_v2_storage(tmp_path, registry)
    monkeypatch.setattr(path_type, "read_text", original_read_text)

    assert index_path.read_bytes() == original_index
    assert not (tmp_path / "numeric_v2" / numeric_v2_maintenance.INDEX_QUARANTINE_DIRNAME).exists()


@pytest.mark.asyncio
async def test_corrupt_story_session_index_does_not_block_characters_without_theater_data(tmp_path):
    _story, _registry, runtime, stored = await _started_story_session(tmp_path)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    index_path.write_bytes(b"{broken-json")
    other = "character_22222222222222222222222222222222"

    assert await numeric_v2_store.delete_numeric_v2_sessions(
        tmp_path, character_id=other, legacy_catgirl_name="Mika",
    ) == []
    assert await update_numeric_v2_character_bindings(
        tmp_path,
        character_id=other,
        legacy_catgirl_name="Mika",
        catgirl_binding={**_binding(), "character_id": other, "catgirl_name": "Mika2"},
    ) == 0
    # Characters that do own theater data still fail closed before any mutation.
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="index_read_failed"):
        await numeric_v2_store.delete_numeric_v2_sessions(
            tmp_path, character_id=_binding()["character_id"], legacy_catgirl_name="Lan",
        )
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="index_read_failed"):
        await update_numeric_v2_character_bindings(
            tmp_path,
            character_id=_binding()["character_id"],
            legacy_catgirl_name="Lan",
            catgirl_binding=_binding(),
        )
    assert runtime.store._path(stored.session.session_id).is_file()
    assert index_path.read_bytes() == b"{broken-json"


@pytest.mark.asyncio
async def test_rename_without_theater_data_creates_no_theater_files(tmp_path):
    """A rename by a user who never opened the theater must not create the session index."""

    other = "character_22222222222222222222222222222222"
    assert await update_numeric_v2_character_bindings(
        tmp_path,
        character_id=other,
        legacy_catgirl_name="Mika",
        catgirl_binding={**_binding(), "character_id": other, "catgirl_name": "Mika2"},
    ) == 0
    assert not (tmp_path / "numeric_v2").exists()


@pytest.mark.asyncio
async def test_settled_story_delete_rollback_is_not_replayed_after_later_delete(tmp_path, monkeypatch):
    """A rolled-back manifest that rmtree failed to remove must not resurrect a later delete."""

    story, registry, runtime, stored = await _started_story_session(tmp_path, "rollback_leftover")
    story_id = story["meta"]["story_id"]
    original_delete = NumericV2PackageRegistry.delete_package

    def delete_then_fail(self, target_story_id):
        original_delete(self, target_story_id)
        raise numeric_v2_store.NumericV2StoreError("forced_delete_failure")

    monkeypatch.setattr(NumericV2PackageRegistry, "delete_package", delete_then_fail)
    # Simulate a Windows share violation: rmtree(ignore_errors=True) removes nothing.
    monkeypatch.setattr(numeric_v2_maintenance.shutil, "rmtree", lambda *_a, **_k: None)
    with pytest.raises(numeric_v2_store.NumericV2StoreError, match="forced_delete_failure"):
        numeric_v2_maintenance._delete_story_files(tmp_path, registry, story_id)
    assert registry.package_path(story_id).is_file()
    assert runtime.store._path(stored.session.session_id).is_file()
    monkeypatch.undo()

    # Later, the story's saves are removed through another path (e.g. a character delete).
    await numeric_v2_store.delete_numeric_v2_sessions(tmp_path, story_id=story_id)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert not runtime.store._path(stored.session.session_id).exists()
    assert registry.package_path(story_id).is_file()
    assert not list((tmp_path / "numeric_v2" / "delete_transactions").iterdir())


@pytest.mark.asyncio
async def test_story_delete_erases_attributable_quarantined_public_archives(tmp_path, monkeypatch):
    """Package delete erases this story's quarantined archives in its transaction, never unknown ones."""
    import hashlib

    story, registry, runtime, stored = await _started_story_session(tmp_path, "quarantine_story")
    story_id = story["meta"]["story_id"]
    quarantine_root = tmp_path / "numeric_v2" / numeric_v2_maintenance.PUBLIC_ARCHIVE_QUARANTINE_DIRNAME
    quarantine_root.mkdir(parents=True)

    def quarantined(session_id: str, content: str) -> Path:
        key = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        path = quarantine_root / numeric_v2_archive.quarantined_file_name("invalid", f"{key}.json")
        path.write_text(content, encoding="utf-8")
        return path

    erased = [
        quarantined("by_story", json.dumps({"story_id": story_id, "schema": "other"})),
        # Unparseable, but its basename is the story session's archive key.
        quarantined(stored.session.session_id, "{broken"),
    ]
    kept = [
        quarantined("other_story", json.dumps({"story_id": "other_story"})),
        quarantined("unknown_owner", "{broken"),
    ]
    snapshot = {path: path.read_bytes() for path in [*erased, *kept]}

    original_delete = NumericV2PackageRegistry.delete_package
    deleted_before_failure = []

    def delete_then_fail(self, target_story_id):
        deleted_before_failure.append([path.exists() for path in erased])
        original_delete(self, target_story_id)
        raise numeric_v2_store.NumericV2StoreError("forced_delete_failure")

    with monkeypatch.context() as broken:
        broken.setattr(NumericV2PackageRegistry, "delete_package", delete_then_fail)
        with pytest.raises(numeric_v2_store.NumericV2StoreError, match="forced_delete_failure"):
            numeric_v2_maintenance._delete_story_files(tmp_path, registry, story_id)
    assert deleted_before_failure == [[False, False]]
    assert {path: path.read_bytes() for path in snapshot} == snapshot

    numeric_v2_maintenance._delete_story_files(tmp_path, registry, story_id)
    assert not registry.package_path(story_id).exists()
    assert not runtime.store._path(stored.session.session_id).exists()
    assert not any(path.exists() for path in erased)
    assert {path: path.read_bytes() for path in kept} == {path: snapshot[path] for path in kept}


@pytest.mark.asyncio
async def test_later_story_delete_supersedes_pending_failed_rollback(tmp_path):
    story, registry, runtime, stored = await _started_story_session(tmp_path, "rollback_pending")
    story_id = story["meta"]["story_id"]
    # A delete whose rollback failed leaves its prepared manifest for startup recovery.
    numeric_v2_maintenance._prepare_delete_transaction(tmp_path, registry, story_id)

    numeric_v2_maintenance._delete_story_files(tmp_path, registry, story_id)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert not registry.package_path(story_id).exists()
    assert not runtime.store._path(stored.session.session_id).exists()


@pytest.mark.asyncio
async def test_story_delete_recovery_does_not_overwrite_newer_state(tmp_path):
    story, registry, runtime, stored = await _started_story_session(tmp_path, "recover_old")
    story_id = story["meta"]["story_id"]
    numeric_v2_maintenance._prepare_delete_transaction(tmp_path, registry, story_id)
    # State moved on after the backup: the session file changed and a newer round owns the slot.
    session_path = runtime.store._path(stored.session.session_id)
    advanced_bytes = session_path.read_bytes() + b"\n"
    session_path.write_bytes(advanced_bytes)
    index_path = tmp_path / "numeric_v2" / "story_sessions.json"
    stories = numeric_v2_store._read_story_session_slots(index_path)
    stories[story_id][_binding()["character_id"]] = "recover_new"
    numeric_v2_store._write_story_session_slots(index_path, stories)
    index_before = index_path.read_bytes()

    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert session_path.read_bytes() == advanced_bytes
    assert index_path.read_bytes() == index_before


@pytest.mark.asyncio
async def test_unrecoverable_delete_transaction_blocks_only_its_story(tmp_path, monkeypatch):
    """A failed rollback at startup is left for manual recovery; the rest of maintenance runs."""

    monkeypatch.setattr(numeric_v2_maintenance, "_MAINTAINED_ROOTS", set())
    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story, registry, runtime, stored = await _started_story_session(tmp_path, "blocked_story_session")
    story_id = story["meta"]["story_id"]
    transaction_dir, _manifest, _payload = numeric_v2_maintenance._prepare_delete_transaction(
        tmp_path, registry, story_id,
    )
    # The process died right after unlinking the package; the rollback copy now fails.
    registry.package_path(story_id).unlink()

    def failing_restore(backup, target):
        raise PermissionError(13, "access denied", str(target))

    monkeypatch.setattr(numeric_v2_maintenance, "_restore_missing_file", failing_restore)
    result = numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, registry, character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    assert result["recovery_blocked_stories"] == [story_id]
    assert str(tmp_path.resolve()) in numeric_v2_maintenance._MAINTAINED_ROOTS
    assert (transaction_dir / "manifest.json").is_file()
    # The audit leaves the blocked story's session alone instead of quarantining it.
    assert runtime.store._path(stored.session.session_id).is_file()
    assert not (tmp_path / "numeric_v2" / "quarantine").exists()
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id)
    assert not numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, "another_story")
    # Only a later process start retries the transaction; this one keeps failing closed for the story.
    assert numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, registry, character_ids_by_name={},
    ) is None


@pytest.mark.asyncio
async def test_startup_cleanup_leaves_a_recovery_blocked_story_untouched(tmp_path, monkeypatch):
    """Receipts of a story whose delete rollback failed survive startup cleanup.

    The interrupted delete already removed the story's session, so judging
    ownership from sessions on disk would delete its receipts, pointer and staged
    archive and queue retractions of its memory writes.
    """

    monkeypatch.setattr(numeric_v2_maintenance, "_MAINTAINED_ROOTS", set())
    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story, registry, runtime, stored = await _started_story_session(tmp_path, "blocked_receipts")
    story_id = story["meta"]["story_id"]
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)

    def unresolved_receipt(session_id, story_package_id):
        session = replace(stored.session, session_id=session_id, story_package_id=story_package_id)
        receipt = store.update(store.create_or_get(session), status="pending", archive_attempt=1)
        store._write(store._staged_archive_path(receipt["receipt_id"]), {
            "story_id": story_package_id, "session_id": session_id,
        })
        return receipt

    blocked_receipt = unresolved_receipt(stored.session.session_id, story_id)
    blocked_files = [
        store._receipt_path(blocked_receipt["receipt_id"]),
        store._staged_archive_path(blocked_receipt["receipt_id"]),
        store._session_path(stored.session.session_id),
    ]
    # A second run of the blocked story whose receipt the interrupted delete
    # already removed; its staged archive still names the story.
    half_deleted = unresolved_receipt("blocked_half_deleted", story_id)
    blocked_files.append(store._staged_archive_path(half_deleted["receipt_id"]))
    # And one whose session pointer it removed, leaving the receipt itself.
    unpointed = unresolved_receipt("blocked_unpointed", story_id)
    blocked_files.append(store._receipt_path(unpointed["receipt_id"]))
    snapshot = {path: path.read_bytes() for path in blocked_files}
    # Another story's receipt without a session is still cleaned up as before.
    orphan = unresolved_receipt("orphan_session", "other_story")

    numeric_v2_maintenance._prepare_delete_transaction(tmp_path, registry, story_id)
    # The process died after deleting the session and package; the rollback now fails.
    runtime.store._path(stored.session.session_id).unlink()
    registry.package_path(story_id).unlink()
    store._receipt_path(half_deleted["receipt_id"]).unlink()
    store._session_path("blocked_unpointed").unlink()
    # A damaged public archive that still names the blocked story stays for its recovery.
    archive_dir = tmp_path / "numeric_v2" / "public_archives"
    archive_dir.mkdir(parents=True, exist_ok=True)
    blocked_archive = archive_dir / "blocked_invalid.json"
    blocked_archive.write_text(json.dumps({"story_id": story_id}), encoding="utf-8")

    def failing_restore(backup, target):
        raise PermissionError(13, "access denied", str(target))

    monkeypatch.setattr(numeric_v2_maintenance, "_restore_missing_file", failing_restore)
    result = numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, registry, character_ids_by_name={"Lan": _binding()["character_id"]},
    )

    assert result["recovery_blocked_stories"] == [story_id]
    assert {path: path.read_bytes() for path in blocked_files if path.is_file()} == snapshot
    assert store.load(half_deleted["receipt_id"]) is None
    assert blocked_archive.is_file()
    assert store.load(orphan["receipt_id"]) is None
    assert not store._staged_archive_path(orphan["receipt_id"]).exists()
    # Only the orphan's possibly landed write is queued; the blocked story queues nothing.
    queued = store.pending_retract_intents(character_id=_binding()["character_id"])
    assert [intent["story_id"] for intent in queued] == ["other_story"]


def test_pending_retention_replay_skips_recovery_blocked_story(tmp_path, monkeypatch):
    """A healthy story's archive cleanup must not replay retention pruning for a recovery-blocked story."""

    blocked_story = "story_blocked_retention"
    character_id = "character_blocked_retention"
    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {
        str(tmp_path.resolve()): frozenset({blocked_story}),
    })
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    blocked_paths = []
    for index in range(numeric_v2_archive.PUBLIC_ARCHIVES_PER_STORY_CHARACTER + 1):
        session_id = f"session_blocked_retention_{index}"
        path = store._public_archive_path(session_id)
        store._write(path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": blocked_story,
            "session_id": session_id,
            "character_id": character_id,
            "catgirl_name": "小葵",
            "revision": index,
            "updated_at": f"2026-12-19T00:0{index}:00+00:00",
            "pinned": False,
        })
        blocked_paths.append(path)
    store._mark_retention_pending(
        story_id=blocked_story,
        character_id=character_id,
        legacy_catgirl_name="小葵",
    )
    marker = store._retention_pending_path(
        story_id=blocked_story,
        character_id=character_id,
        legacy_catgirl_name="小葵",
    )

    # 另一剧本归档收尾会重放全局 retention 待办；被恢复隔离的剧本必须全部保留。
    store._prune_public_archives_with_retry(
        story_id="story_healthy_retention",
        character_id="character_healthy_retention",
    )
    assert all(path.is_file() for path in blocked_paths), "恢复隔离中的剧本档案不得被其他剧本的重放删除"
    assert marker.is_file(), "恢复隔离中的 retention 待办不得被其他剧本的重放清除"

    # 隔离解除后，下一次重放恢复按未收藏保留上限清理并移除待办标记。
    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    store._prune_public_archives_with_retry(
        story_id="story_healthy_retention",
        character_id="character_healthy_retention",
    )
    remaining = [path for path in blocked_paths if path.is_file()]
    assert remaining == blocked_paths[1:]
    assert not marker.exists()


def test_story_delete_restore_continues_after_a_failed_step(tmp_path):
    transaction_dir = tmp_path / "tx"
    (transaction_dir / "sessions").mkdir(parents=True)
    (transaction_dir / "package.json").write_text("{}", encoding="utf-8")
    (transaction_dir / "sessions" / "s1.json").write_text("session", encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    session_root = tmp_path / "sessions"

    with pytest.raises(OSError):
        numeric_v2_maintenance._restore_delete_transaction(
            transaction_dir,
            {
                "package_target": str(blocker / "packages" / "story.json"),
                "session_root": str(session_root),
            },
            tmp_path,
        )

    assert (session_root / "s1.json").read_text(encoding="utf-8") == "session"


def _loop_story() -> dict:
    """Two ordinary scenes that can bounce back and forth before an ending."""
    story = numeric_v2_story()
    start = story["nodes"][0]
    room = deepcopy(start)
    room.update(id="room", type="scene")
    to_room = deepcopy(start["route_gates"][0])
    to_room.update(id="to_room", target_node_id="room", priority=30)
    to_room["conditions"]["all"][0].update(op=">=", value=0)
    start["route_gates"].append(to_room)
    back = deepcopy(to_room)
    back.update(id="back_to_start", target_node_id="start")
    room["route_gates"] = [back]
    story["nodes"].insert(1, room)
    return story


def _bounce(engine, session, turns):
    outcomes = []
    for index in range(turns):
        outcome = engine.resolve_turn(
            session, TurnRequestV2(f"loop-{index}", session.revision, "走吧。"), (),
            transition_intent="initiate",
        )
        assert outcome.session.current_node_id != session.current_node_id
        outcomes.append(outcome)
        session = outcome.session
    return session, outcomes


def test_loop_story_scene_events_are_pruned_before_the_fact_cap():
    """Every scene change adds two event facts; loop stories must not hit the fact cap and soft-lock."""
    engine = NumericV2Engine.from_mapping(_loop_story())
    session = engine.create_session(session_id="loop", catgirl_binding=_binding(), opening_performance=_opening())
    before_cap = project_scene_facts(session)
    session, _ = _bounce(engine, session, 200)
    facts = session.story_state["facts"]
    assert len(facts) == 256
    # The newest events (what prompts project) survive; the oldest ones were dropped first.
    assert "event:scene.entered:start:r200" in facts and "event:scene.left:room:r200" in facts
    assert "event:scene.entered:start:r0" not in facts and before_cap["facts"]
    projected = project_scene_facts(session)["facts"]
    assert projected[-1]["key"] == "event:scene.left:room:r200"
    assert min(row["updated_revision"] for row in projected) > 180


@pytest.mark.asyncio
async def test_pruned_scene_events_replay_identically(tmp_path, monkeypatch):
    """Pruning is derived from committed state only, so cold restore and forks replay it exactly."""
    from services.theater import numeric_v2_runtime as runtime_module

    monkeypatch.setattr(runtime_module, "_STORY_STATE_MAX_FACTS", 6)
    engine = NumericV2Engine.from_mapping(_loop_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id="loop-replay", catgirl_binding=_binding(),
                                          opening_performance=_opening())
    for index in range(5):
        outcome = runtime.prepare_turn(current, TurnRequestV2(f"loop-{index}", current.session.revision, "走吧。"),
                                       (), transition_intent="initiate")
        current = await runtime.commit_turn(outcome, _transition_performance(outcome.session.current_node_id))
    assert len(current.session.story_state["facts"]) == 6
    assert "event:scene.entered:start:r0" not in current.session.story_state["facts"]
    assert await NumericV2Runtime(engine, tmp_path).restore_session("loop-replay") == current
    forked = await runtime.fork_session_for_test("loop-replay", session_id="loop-fork", through_revision=5)
    assert forked.session.story_state == current.session.story_state


# ---------------------------------------------------------------------------
# Merged from test_theater_numeric_v2_intent_evidence.py
# ---------------------------------------------------------------------------

# An expressed intention is present evidence of willingness, not of its future result.




@pytest.mark.parametrize("description,quote,accepted", [
    ("当事人明确表示愿意参与志愿服务。", "我打算和大家一起参加志愿服务。", True),
    ("当事人表达合作意愿。", "我打算和你合作，一起面对后果。", True),
    ("当事人明确表达出行意向。", "我打算和大家一道出行。", True),
    ("当事人明确表示愿意参与志愿服务。", "我打算明天再表达参与意愿。", False),
    ("当事人表达合作意愿。", "我还没表示愿意合作。", False),
    ("当事人表达合作意愿。", "我准备去和大家商量合作。", False),
    ("双方已经合作完成了修复。", "我打算和你合作修复。", False),
    ("当事人已经抵达目的地。", "我打算和大家一道出行。", False),
    ("当事人表示愿意归还物品，且实际完成归还。", "我打算归还物品。", False),
    ("当事人表示愿意参与志愿服务。", "我尚未决定要不要参加。", False),
])
def test_intention_evidence_does_not_turn_future_actions_into_completed_results(description, quote, accepted):
    key = "scene:start:result"
    contract = {"facts": {key: {"value_type": "bool", "visibility": "public", "description": description}}}
    candidate = {"op": "set", "key": key, "value": True, "visibility": "public", "confidence": "confirmed",
        "subject": "当事人", "action": "陈述", "object": "当前状态", "result": description,
        "evidence": [{"source": "player_input", "quote": quote}]}
    if not accepted:
        with pytest.raises(NumericV2RuntimeError, match="evidence_not_completed"):
            validate_fact_candidates([candidate], fact_contract=contract, evidence_sources={"player_input": quote})
        return
    operations, _ = validate_fact_candidates([candidate], fact_contract=contract, evidence_sources={"player_input": quote})
    assert operations[0]["value"] is True


# ---------------------------------------------------------------------------
# Merged from test_theater_numeric_v2_departure_runtime.py
# ---------------------------------------------------------------------------

# Departure metadata reflects the same hard gates used in Runtime settlement.



def test_automatic_departure_exposes_the_first_unmet_gate_without_persisting_it():
    from tests.unit.test_theater_numeric_v2_unified_pacing import story_for

    story = story_for("检修间")
    source = story["nodes"][0]
    route = source["route_gates"][1]
    contract = route["transition_contract"]
    contract.pop("fallback_offer")
    contract.pop("accept_input")
    contract["advance_on_completion"] = True
    source["story_beat"]["fixed_narrations"] = [{
        "id": "record", "text": "检修记录已封存。",
        "trigger": {"type": "condition", "condition": "完成检修。"},
        "after": [], "required_before_exit": True,
    }]
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(session_id="departure_gates", catgirl_binding=_binding(),
                                    opening_performance=_opening())
    turn = TurnRequestV2("inspect", 0, "一起检查设备吧。")

    pending = engine.resolve_turn(session, turn, ())
    assert pending.route is None
    assert pending.blocked_departure_route["id"] == route["id"]
    assert pending.departure_blocker == "completion_pending"
    assert "departure_blocker" not in pending.ledger_event

    facts = ({"op": "set", "key": "scene:start:done", "value": True, "visibility": "public"},)
    pending = engine.resolve_turn(session, turn, (), fact_operations=facts)
    assert pending.route is None
    assert pending.blocked_departure_route["id"] == route["id"]
    assert pending.departure_blocker == "required_narration_pending"

    advanced = engine.resolve_turn(session, turn, (), fact_operations=facts, condition_narrations_enabled=False)
    assert advanced.route["id"] == route["id"]
    assert advanced.blocked_departure_route is None
    assert advanced.departure_blocker is None
