"""Structured player-handoff authorization, ledger persistence, and deterministic replay."""

from dataclasses import replace
import json

import pytest

from services.theater.numeric_v2_runtime import (
    NumericV2Engine,
    NumericV2Runtime,
    NumericV2RuntimeError,
    TurnRequestV2,
)
from services.theater.numeric_v2_store import NumericV2StoreError
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding

KEY = "scene:start:delivered"
INPUT = "推门而入，将剑匣递向旧友"
RECEIPT = "旧友伸出双手，稳稳接住了剑匣。"


def _engine():
    story = numeric_v2_story()
    story["fact_contract"] = {"facts": {KEY: {
        "value_type": "bool", "visibility": "public", "evidence_source": "performance",
        "description": "旧友已实际接稳剑匣。", "player_handoff_item": ["剑匣", "木匣"],
    }}}
    story["nodes"][0]["completion_contract"] = {"all": [{"key": KEY, "equals": True}]}
    return NumericV2Engine.from_mapping(story)


@pytest.mark.asyncio
async def test_displayed_suggestion_provenance_requires_exact_current_revision_match(tmp_path):
    runtime = NumericV2Runtime(_engine(), tmp_path)
    current = await runtime.start_session(
        session_id="suggestion-guard",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    engine = runtime.engine
    assert engine.is_displayed_suggestion(current.session, INPUT, input_source="freeform") is False
    assert engine.is_displayed_suggestion(current.session, INPUT, input_source="suggestion") is True
    assert engine.is_displayed_suggestion(current.session, INPUT + "。", input_source="suggestion") is False
    ordinary = runtime.prepare_turn(current, TurnRequestV2("wait", 0, "先等等。"), ())
    current = await runtime.commit_turn(ordinary, {"performance": "我等你。", "suggested_inputs": []})
    assert engine.is_displayed_suggestion(current.session, INPUT, input_source="suggestion") is False


@pytest.mark.asyncio
async def test_blocked_player_handoffs_require_structured_authorization_never_text_patterns(tmp_path):
    runtime = NumericV2Runtime(_engine(), tmp_path)
    current = await runtime.start_session(
        session_id="structured-auth",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    engine = runtime.engine
    assert engine.pending_player_handoffs(current.session) == {KEY: ["剑匣", "木匣"]}
    # Without structured authorization, even clicking the exact suggestion stays blocked in Runtime.
    assert engine.blocked_player_handoffs(current.session) == {KEY: ["剑匣", "木匣"]}
    assert engine.blocked_player_handoffs(current.session, authorized_handoff_keys=(KEY,)) == {}
    # Unknown keys never unlock the pending guarded key.
    assert engine.blocked_player_handoffs(current.session, authorized_handoff_keys=("scene:start:other",)) == {
        KEY: ["剑匣", "木匣"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("settlement", ["before_actor", "after_actor"])
async def test_authorized_handoff_survives_fact_settlement_restore_and_fork(tmp_path, settlement):
    engine = _engine()
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="clicked-handoff",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    operations = ({"op": "set", "key": KEY, "value": True, "visibility": "public"},)
    turn = TurnRequestV2("handoff", 0, INPUT, "suggestion")
    outcome = runtime.prepare_turn(
        current,
        turn,
        (),
        fact_operations=operations if settlement == "before_actor" else (),
        authorized_handoff_keys=(KEY,),
    )
    if settlement == "after_actor":
        assert KEY not in outcome.session.story_state["facts"]
        outcome, _ = engine.finalize_actor_fact_candidates(
            current.session,
            outcome,
            candidates=[{"key": KEY, "value": True, "evidence_quote": RECEIPT}],
            evidence_sources={"actor_performance": RECEIPT},
        )
    stored = await runtime.commit_turn(
        outcome,
        {"scene_narration": RECEIPT, "performance": "这下交付完成了。", "suggested_inputs": []},
    )
    assert stored.ledger_events[-1]["input_source"] == "suggestion"
    assert stored.ledger_events[-1]["player_handoff_guard_version"] == 2
    assert stored.ledger_events[-1]["handoff_authorized_keys"] == [KEY]
    assert stored.session.performance_history[-1]["input_source"] == "suggestion"
    assert stored.session.story_state["facts"][KEY]["value"] is True
    assert await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id) == stored
    fork = await runtime.fork_session_for_test(stored.session.session_id, session_id="handoff-fork", through_revision=1)
    assert fork.session.story_state == stored.session.story_state
    assert fork.ledger_events[-1]["input_source"] == "suggestion"
    assert fork.ledger_events[-1]["handoff_authorized_keys"] == [KEY]
    assert await NumericV2Runtime(engine, tmp_path).restore_session(fork.session.session_id) == fork


@pytest.mark.asyncio
async def test_unauthorized_handoff_fact_write_is_rejected_before_and_after_actor(tmp_path):
    engine = _engine()
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="blocked-write",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    operations = ({"op": "set", "key": KEY, "value": True, "visibility": "public"},)
    with pytest.raises(NumericV2RuntimeError, match="numeric_v2_player_handoff_required"):
        runtime.prepare_turn(current, TurnRequestV2("blocked-pre", 0, INPUT, "suggestion"), (), fact_operations=operations)

    staged = runtime.prepare_turn(current, TurnRequestV2("blocked-post", 0, INPUT, "suggestion"), ())
    with pytest.raises(NumericV2RuntimeError, match="numeric_v2_player_handoff_required"):
        engine.finalize_actor_fact_candidates(
            current.session,
            staged,
            candidates=[{"key": KEY, "value": True, "evidence_quote": RECEIPT}],
            evidence_sources={"actor_performance": RECEIPT},
        )


@pytest.mark.asyncio
async def test_same_visit_ledger_authorization_carries_forward_and_ignores_delivery_fallback(tmp_path):
    runtime = NumericV2Runtime(_engine(), tmp_path)
    current = await runtime.start_session(
        session_id="carry-forward",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("handoff", 0, INPUT, "suggestion"),
        (),
        authorized_handoff_keys=(KEY,),
    )
    stored = await runtime.commit_turn(
        outcome,
        {"performance": "他还没接稳，先等等。", "suggested_inputs": []},
    )
    assert KEY not in stored.session.story_state["facts"]
    assert runtime.engine.completion_contract_satisfied(stored.session) is False
    # Next turn in the same scene visit sees the prior non-fallback authorization.
    assert runtime.engine.blocked_player_handoffs(stored.session, ledger_events=stored.ledger_events) == {}
    # A fallback event cannot carry forward authorization.
    fallback_events = ({**stored.ledger_events[-1], "delivery_fallback": "numeric_v2_actor_player_handoff_unverified"},)
    assert runtime.engine.blocked_player_handoffs(stored.session, ledger_events=fallback_events) == {
        KEY: ["剑匣", "木匣"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", ["strip_auth_keys", "inject_fake_key", "bad_version"])
async def test_cold_restore_rejects_tampered_v2_handoff_ledger(tmp_path, tamper):
    engine = _engine()
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id=f"tamper-{tamper}",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("handoff", 0, INPUT, "suggestion"),
        (),
        fact_operations=({"op": "set", "key": KEY, "value": True, "visibility": "public"},),
        authorized_handoff_keys=(KEY,),
    )
    stored = await runtime.commit_turn(
        outcome,
        {"scene_narration": RECEIPT, "performance": "收到了。", "suggested_inputs": []},
    )
    path = runtime.store._path(stored.session.session_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if tamper == "strip_auth_keys":
        payload["ledger_events"][-1].pop("handoff_authorized_keys")
    elif tamper == "inject_fake_key":
        payload["ledger_events"][-1]["handoff_authorized_keys"].append("scene:start:bogus")
    elif tamper == "bad_version":
        payload["ledger_events"][-1]["player_handoff_guard_version"] = 99
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(NumericV2StoreError):
        await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)


@pytest.mark.asyncio
async def test_legacy_pre_v2_handoff_save_replays_and_forks_compatibly(tmp_path):
    engine = _engine()
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="legacy-pre-v2",
        catgirl_binding=_binding(),
        opening_performance={"performance": "请亲手交给旧友。", "suggested_inputs": [INPUT]},
    )
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("handoff", 0, INPUT, "suggestion"),
        (),
        fact_operations=({"op": "set", "key": KEY, "value": True, "visibility": "public"},),
        authorized_handoff_keys=(KEY,),
    )
    stored = await runtime.commit_turn(
        outcome,
        {"scene_narration": RECEIPT, "performance": "收到了。", "suggested_inputs": []},
    )
    # Strip v2 markers to simulate a pre-refactor committed save on disk.
    path = runtime.store._path(stored.session.session_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["ledger_events"][-1].pop("player_handoff_guard_version")
    payload["ledger_events"][-1].pop("handoff_authorized_keys")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    restored = await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)
    assert restored is not None
    assert restored.session.story_state["facts"][KEY]["value"] is True
    assert "player_handoff_guard_version" not in restored.ledger_events[-1]
    assert "handoff_authorized_keys" not in restored.ledger_events[-1]

    fork = await runtime.fork_session_for_test(stored.session.session_id, session_id="legacy-fork", through_revision=1)
    assert fork.session.story_state["facts"][KEY]["value"] is True
    assert "player_handoff_guard_version" not in fork.ledger_events[-1]
    assert await NumericV2Runtime(engine, tmp_path).restore_session(fork.session.session_id) == fork
