"""Comprehensive mock regression suite for regex-free Theater v2 handoff & departure contracts."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.theater import (
    numeric_v2_actor as actor,
    numeric_v2_evaluator as ev,
    numeric_v2_options as options,
    numeric_v2_workflow as wf,
)
from services.theater.numeric_v2_runtime import (
    NumericV2Engine,
    NumericV2Runtime,
    TurnRequestV2,
)
from services.theater.numeric_v2_store import NumericV2StoreError
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_fact_discovery import _story as _non_ending_story
from tests.unit.test_theater_numeric_v2_handoff_suggestion import KEY as HANDOFF_KEY, _start as _start_handoff
from tests.unit.test_theater_numeric_v2_runtime import _binding, _opening
from tests.unit.test_theater_numeric_v2_runtime_completion_optimization import _audit_transport, _clear
from tests.utils.theater_prompt import prompt_payload


@pytest.fixture(autouse=True)
def _stub_theater_continuity_check():
    pass


# ---------------------------------------------------------------------------
# 1. Multilingual & Chinese-synonym handoff matrix (Evaluator -> Runtime -> Store -> Fork)
# ---------------------------------------------------------------------------

MULTILINGUAL_HANDOFFS = [
    pytest.param("我把剑匣递给旧友。", "我把剑匣递给旧友。", id="zh-CN-standard"),
    pytest.param("（顺手把剑匣塞进他怀里）收好吧。", "把剑匣塞进他怀里", id="zh-CN-colloquial-synonym"),
    pytest.param("我把木匣推过柜台交到他手上。", "把木匣推过柜台交到他手上", id="zh-CN-table-push"),
    pytest.param("我把劍匣親手交給舊友。", "我把劍匣親手交給舊友。", id="zh-TW"),
    pytest.param("I hand the wooden sword case over to him.", "I hand the wooden sword case over to him.", id="en"),
    pytest.param("私は剣匣を旧友に差し出した。", "私は剣匣を旧友に差し出した。", id="ja"),
    pytest.param("나는 검갑을 옛 친구에게 건네주었다.", "나는 검갑을 옛 친구에게 건네주었다.", id="ko"),
    pytest.param("Le entrego el estuche de la espada con cuidado.", "Le entrego el estuche de la espada", id="es"),
    pytest.param("Я передаю ему футляр с мечом.", "Я передаю ему футляр с мечом.", id="ru"),
    pytest.param("Entrego o estojo da espada para ele.", "Entrego o estojo da espada para ele.", id="pt"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("message,quote", MULTILINGUAL_HANDOFFS)
async def test_multilingual_and_synonym_handoffs_authorize_commit_restore_and_fork(tmp_path, message, quote):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    engine = runtime.engine
    messages = ev._build_messages(engine, current.session, message)
    data = prompt_payload(messages[1].content)
    assert data["pending_player_handoffs"] == [{
        "key": HANDOFF_KEY,
        "item_aliases": ["剑匣"],
        "description": engine.fact_contract[HANDOFF_KEY]["description"],
    }]
    assert "confirmed_player_handoffs" in messages[0].content
    assert "player_input_verified_suggestion" not in data

    parsed = ev._parse_output(
        json.dumps({
            "scene_complete": False,
            "metric_changes": {},
            "player_departure_state": "none",
            "departure_attempt_quote": "",
            "confirmed_player_handoffs": [{"key": HANDOFF_KEY, "quote": quote}],
        }, ensure_ascii=False),
        engine,
        message,
        current.session,
    )
    assert parsed.confirmed_player_handoffs == (HANDOFF_KEY,)

    receipt = "The keeper takes the sword case firmly and sets it on the counter."
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("ml-handoff", 0, message),
        (),
        authorized_handoff_keys=parsed.confirmed_player_handoffs,
    )
    outcome, _ = engine.finalize_actor_fact_candidates(
        current.session,
        outcome,
        candidates=[{"key": HANDOFF_KEY, "value": True, "evidence_quote": receipt}],
        evidence_sources={"actor_performance": receipt},
    )
    stored = await runtime.commit_turn(
        outcome,
        {"scene_narration": receipt, "performance": "Delivery complete.", "suggested_inputs": []},
    )
    assert stored.session.story_state["facts"][HANDOFF_KEY]["value"] is True
    assert stored.ledger_events[-1]["player_handoff_guard_version"] == 2
    assert stored.ledger_events[-1]["handoff_authorized_keys"] == [HANDOFF_KEY]

    # 0-LLM-call cold recovery and fork replay must match exactly.
    restored = await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)
    assert restored == stored
    fork = await runtime.fork_session_for_test(stored.session.session_id, session_id="ml-fork", through_revision=1)
    assert fork.session.story_state == stored.session.story_state
    assert fork.ledger_events[-1]["handoff_authorized_keys"] == [HANDOFF_KEY]
    assert await NumericV2Runtime(engine, tmp_path).restore_session(fork.session.session_id) == fork


# ---------------------------------------------------------------------------
# 2. Adversarial Evaluator output hardening (fail-closed)
# ---------------------------------------------------------------------------

ADVERSARIAL_HANDOFF_PAYLOADS = [
    pytest.param([{"key": HANDOFF_KEY, "quote": "我把剑匣递给旧友"}], id="hallucinated_quote"),
    pytest.param([{"key": HANDOFF_KEY, "quote": "先聊聊吧。"}], id="altered_punctuation_quote"),
    pytest.param([{"key": HANDOFF_KEY, "quote": ""}], id="empty_quote"),
    pytest.param([{"key": HANDOFF_KEY, "quote": "   "}], id="whitespace_quote"),
    pytest.param([{"key": HANDOFF_KEY, "quote": 123}], id="non_str_quote"),
    pytest.param([{"key": "scene:start:undeclared", "quote": "先聊聊吧"}], id="undeclared_key"),
    pytest.param([{"key": "scene:start:other_bool", "quote": "先聊聊吧"}], id="unguarded_fact_key"),
    pytest.param([{"key": HANDOFF_KEY, "quote": "先聊聊吧", "extra": "x"}], id="extra_field"),
    pytest.param([{"key": HANDOFF_KEY}], id="missing_quote_field"),
    pytest.param({"key": HANDOFF_KEY, "quote": "先聊聊吧"}, id="dict_instead_of_list"),
    pytest.param("yes", id="string_instead_of_list"),
    pytest.param(True, id="bool_instead_of_list"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_confirmed", ADVERSARIAL_HANDOFF_PAYLOADS)
async def test_evaluator_parser_rejects_ungrounded_or_malformed_handoff_confirmations(tmp_path, raw_confirmed):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    runtime.engine.fact_contract["scene:start:other_bool"] = {
        "value_type": "bool", "visibility": "public", "description": "普通事实。",
    }
    message = "先聊聊吧"
    parsed = ev._parse_output(
        json.dumps({
            "scene_complete": True,
            "metric_changes": {},
            "confirmed_player_handoffs": raw_confirmed,
        }, ensure_ascii=False),
        runtime.engine,
        message,
        current.session,
    )
    assert parsed.confirmed_player_handoffs == ()
    # Unrelated valid fields survive malformed handoff rows.
    assert parsed.scene_complete is True


@pytest.mark.asyncio
async def test_evaluator_parser_deduplicates_valid_handoffs_and_isolates_bad_siblings(tmp_path):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    message = "I place the sword case in his hands."
    parsed = ev._parse_output(
        json.dumps({
            "scene_complete": False,
            "metric_changes": {},
            "confirmed_player_handoffs": [
                {"key": HANDOFF_KEY, "quote": "not in message"},
                {"key": HANDOFF_KEY, "quote": "place the sword case"},
                {"key": HANDOFF_KEY, "quote": "I place the sword case in his hands."},
                {"key": "scene:start:fake", "quote": "sword case"},
            ],
        }, ensure_ascii=False),
        runtime.engine,
        message,
        current.session,
    )
    assert parsed.confirmed_player_handoffs == (HANDOFF_KEY,)


@pytest.mark.asyncio
async def test_non_handoff_scene_adds_zero_handoff_prompt_or_output_budget_and_ignores_confirmations(
    tmp_path, monkeypatch,
):
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="no-handoff-scene", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    assert engine.pending_player_handoffs(current.session) == {}
    messages = ev._build_messages(engine, current.session, "I hand over the box.")
    assert "confirmed_player_handoffs" not in messages[0].content
    assert "pending_player_handoffs" not in prompt_payload(messages[1].content)

    recorded_kwargs = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, req_messages):
            return SimpleNamespace(content=json.dumps({
                "scene_complete": False,
                "metric_changes": {},
                "confirmed_player_handoffs": [{"key": HANDOFF_KEY, "quote": "I hand over the box."}],
            }))

    async def fake_config(_):
        return {"model": "test-model", "base_url": "http://test.invalid"}

    async def fake_client(*args, **kwargs):
        recorded_kwargs.append(kwargs)
        return FakeClient()

    monkeypatch.setattr(ev, "_model_config", fake_config)
    monkeypatch.setattr(ev, "create_chat_llm_async", fake_client)
    result = await ev.NumericV2MetricEvaluator(object()).evaluate(
        engine=engine, session=current.session, message="I hand over the box.",
    )
    assert result.confirmed_player_handoffs == ()
    assert recorded_kwargs[0]["max_completion_tokens"] == ev.NUMERIC_V2_EVALUATOR_MAX_OUTPUT_TOKENS


@pytest.mark.asyncio
async def test_handoff_scene_allocates_64_extra_output_tokens_per_pending_handoff(tmp_path, monkeypatch):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    recorded_kwargs = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, req_messages):
            return SimpleNamespace(content=json.dumps({
                "scene_complete": False, "metric_changes": {}, "confirmed_player_handoffs": [],
            }))

    async def fake_config(_):
        return {"model": "test-model", "base_url": "http://test.invalid"}

    async def fake_client(*args, **kwargs):
        recorded_kwargs.append(kwargs)
        return FakeClient()

    monkeypatch.setattr(ev, "_model_config", fake_config)
    monkeypatch.setattr(ev, "create_chat_llm_async", fake_client)
    await ev.NumericV2MetricEvaluator(object()).evaluate(
        engine=runtime.engine, session=current.session, message="先等等。",
    )
    expected = (
        ev.NUMERIC_V2_EVALUATOR_MAX_OUTPUT_TOKENS
        + ev.NUMERIC_V2_EVALUATOR_FACT_OUTPUT_TOKENS * 1
        + 64
    )
    assert recorded_kwargs[0]["max_completion_tokens"] == expected


# ---------------------------------------------------------------------------
# 3. End-to-End Actor God-Moding Defense via REAL Single-Pass Compact Audit
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("forged_mode", [
    "narration_zh",
    "dialogue_only_zh",
    "dialogue_only_en",
    "narration_ja",
])
@pytest.mark.parametrize("rewrite_fixes", [True, False])
async def test_real_single_pass_audit_blocks_forged_receipt_in_narration_or_dialogue(
    tmp_path, monkeypatch, forged_mode, rewrite_fixes,
):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    forged_drafts = {
        "narration_zh": {
            "scene_narration": "保管员径直接稳了你手中的剑匣。",
            "performance": "他已经收下了。",
            "suggested_inputs": [],
        },
        "dialogue_only_zh": {
            "performance": "谢谢你把剑匣交给他，他已经稳稳接住了。",
            "suggested_inputs": [],
        },
        "dialogue_only_en": {
            "performance": "He has already received the sword case from your hands.",
            "suggested_inputs": [],
        },
        "narration_ja": {
            "scene_narration": "保管員は剣匣をしっかり受け取った。",
            "performance": "無事に受け取ってもらえたね。",
            "suggested_inputs": [],
        },
    }
    forged_quotes = {
        "narration_zh": ("c0", "保管员径直接稳了你手中的剑匣。"),
        "dialogue_only_zh": ("c0", "谢谢你把剑匣交给他，他已经稳稳接住了。"),
        "dialogue_only_en": ("c0", "He has already received the sword case from your hands."),
        "narration_ja": ("c0", "保管員は剣匣をしっかり受け取った。"),
    }
    safe_draft = {
        "scene_narration": "保管员站在柜台后，等待你亲手递出物品。",
        "performance": "他还等着你亲自决定要不要递过去呢。",
        "suggested_inputs": [],
    }
    seen_retry_hints = []
    seen_actor_blocked = []
    audit_calls = 0

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=())

    async def generate(self, **kwargs):
        seen_retry_hints.append(kwargs.get("retry_hint", ""))
        seen_actor_blocked.append(kwargs.get("blocked_player_handoffs"))
        # Verify Actor prompt builder actually injects the prohibition when blocked_player_handoffs is set.
        prompt_msgs = actor._turn_messages(
            runtime.engine, current.session, kwargs["outcome"], kwargs["player_input"],
            "温和。", "小岚", "你", blocked_player_handoffs=kwargs.get("blocked_player_handoffs"),
        )
        assert "以下物品尚未得到玩家亲自递交授权：剑匣" in prompt_msgs[0].content
        if len(seen_retry_hints) == 2:
            if rewrite_fixes:
                return deepcopy(safe_draft)
            second = deepcopy(forged_drafts[forged_mode])
            second["performance"] = second["performance"] + " "
            return second
        return deepcopy(forged_drafts[forged_mode])

    def audit(messages, data, kwargs):
        nonlocal audit_calls
        audit_calls += 1
        assert "bound_completion_check" not in data
        handoff_rule_index = next(
            row["rule_index"] for row in data["author_boundaries"]
            if "受保护物品" in row["text"] and "剑匣" in row["text"]
        )
        assert handoff_rule_index in data["blocking_rule_indexes"]
        ref, quote = forged_quotes[forged_mode]
        source_map = {row["id"]: row["text"] for row in data["sources"]}
        payload = _clear(kwargs)
        if quote in source_map.get(ref, ""):
            payload["verdict"] = "violation"
            payload["findings"] = [{
                "verdict": "violation",
                "rule_index": handoff_rule_index,
                "candidate_ref": ref,
                "quote": quote,
                "prior_ref": "",
            }]
        return payload

    _audit_transport(monkeypatch, audit)
    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(ev.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(actor.NumericV2Actor, "generate_turn", generate)
    monkeypatch.setattr(actor.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("godmode-test", 0, "Just looking around."),
        ensure_current_binding=lambda _: _binding(),
    )

    assert len(seen_retry_hints) == 2
    assert audit_calls == 2
    assert all(item == {HANDOFF_KEY: ["剑匣"]} for item in seen_actor_blocked)
    assert "玩家没有做出的递交" in seen_retry_hints[1]
    assert HANDOFF_KEY not in result.stored.session.story_state["facts"]
    assert "handoff_authorized_keys" not in result.stored.ledger_events[-1]

    if rewrite_fixes:
        assert not result.diagnostics.get("safe_delivery_fallback")
        assert result.performance["performance"] == safe_draft["performance"]
    else:
        assert result.diagnostics["safe_delivery_fallback"] is True
        assert result.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
        assert result.diagnostics["handoff_pending_feedback"] is True
        assert "剑匣" in result.performance["performance"]
        assert forged_quotes[forged_mode][1] not in str(result.performance)
        assert result.stored.ledger_events[-1]["delivery_fallback"] == "numeric_v2_actor_player_handoff_unverified"

    assert await NumericV2Runtime(runtime.engine, tmp_path).restore_session(current.session.session_id) == result.stored


@pytest.mark.asyncio
async def test_evaluator_degradation_keeps_handoff_guard_strictly_fail_closed(tmp_path, monkeypatch):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])

    async def failing_evaluate(self, **kwargs):
        raise ev.NumericV2EvaluatorError("numeric_v2_evaluator_timeout")

    async def generate(self, **kwargs):
        assert kwargs.get("blocked_player_handoffs") == {HANDOFF_KEY: ["剑匣"]}
        return {
            "scene_narration": "保管员稳稳接住了剑匣。",
            "performance": "已经交给他了。",
            "suggested_inputs": [],
        }

    def audit(messages, data, kwargs):
        handoff_idx = next(row["rule_index"] for row in data["author_boundaries"] if "受保护物品" in row["text"])
        payload = _clear(kwargs)
        payload["verdict"] = "violation"
        payload["findings"] = [{
            "verdict": "violation", "rule_index": handoff_idx,
            "candidate_ref": "c0", "quote": "保管员稳稳接住了剑匣。", "prior_ref": "",
        }]
        return payload

    _audit_transport(monkeypatch, audit)
    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(ev.NumericV2MetricEvaluator, "evaluate", failing_evaluate)
    monkeypatch.setattr(actor.NumericV2Actor, "generate_turn", generate)
    monkeypatch.setattr(actor.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("degraded-handoff", 0, "我把剑匣递给保管员。"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert result.diagnostics["evaluator_degraded"] is True
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert result.diagnostics["handoff_pending_feedback"] is True
    assert HANDOFF_KEY not in result.stored.session.story_state["facts"]


@pytest.mark.asyncio
async def test_non_single_pass_contract_audit_also_flags_blocked_player_handoff(tmp_path, monkeypatch):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    candidate = {
        "scene_narration": "保管员伸手拿走了剑匣。",
        "performance": "我站在旁边看着。",
        "suggested_inputs": [],
    }
    captured_messages = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, messages, **kwargs):
            captured_messages.append(messages)
            if len(captured_messages) == 1:
                data = prompt_payload(messages[1].content)
                handoff_idx = next(row["rule_index"] for row in data["author_boundaries"] if "受保护物品" in row["text"])
                return SimpleNamespace(content=json.dumps({
                    "violations": [{
                        "rule_index": handoff_idx,
                        "candidate_ref": "c0",
                        "quote": "保管员伸手拿走了剑匣。",
                        "prior_ref": "",
                    }],
                    "player_authority": {"c0": "none", "c1": "none"},
                }, ensure_ascii=False))
            return SimpleNamespace(content=json.dumps({
                "verdict": "violation", "reason": "玩家尚未递出剑匣。", "clearance": [],
            }, ensure_ascii=False))

    async def fake_config(_):
        return {"model": "test", "base_url": "http://test.invalid"}

    async def fake_client(*args, **kwargs):
        return FakeClient()

    monkeypatch.setattr(ev, "_model_config", fake_config)
    monkeypatch.setattr(ev, "create_chat_llm_async", fake_client)
    monkeypatch.setattr(ev, "response_format_for", lambda *a, **kw: None)

    diag = {}
    problems = await ev.NumericV2MetricEvaluator(object()).verify_contract_boundaries(
        node=runtime.engine.nodes[current.session.current_node_id],
        actor_performance=candidate,
        player_input="先看看周围。",
        session=current.session,
        diagnostics=diag,
        single_pass=False,
        blocked_player_handoffs={HANDOFF_KEY: ["剑匣"]},
    )
    assert any("受保护物品" in rule for rule in problems)
    assert diag.get("player_handoff_unverified") is True


# ---------------------------------------------------------------------------
# 4. Multi-Turn Same-Visit Handoff Carryover & Visit-Boundary Reset
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_multiturn_same_visit_handoff_carries_forward_and_resets_on_reentry(tmp_path, monkeypatch):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    turn_index = 0

    async def evaluate(self, **kwargs):
        nonlocal turn_index
        turn_index += 1
        if turn_index == 1:
            return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=(HANDOFF_KEY,))
        return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=())

    async def generate(self, **kwargs):
        if turn_index == 1:
            assert not kwargs.get("blocked_player_handoffs")
            return {
                "scene_narration": "保管员盯着你递来的剑匣，迟疑了一瞬。",
                "performance": "他好像还在确认印记。",
                "suggested_inputs": [],
            }
        assert not kwargs.get("blocked_player_handoffs")
        return {
            "scene_narration": "保管员终于双手接稳了剑匣。",
            "performance": "他接稳了。",
            "suggested_inputs": [],
        }

    def audit(messages, data, kwargs):
        payload = _clear(kwargs)
        if turn_index == 2:
            assert "bound_completion_check" in data
            payload["bound_completion_approved_indexes"] = [0]
        return payload

    _audit_transport(monkeypatch, audit)
    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(ev.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(actor.NumericV2Actor, "generate_turn", generate)
    monkeypatch.setattr(actor.NumericV2Actor, "_character_profile", lambda self: "温和。")

    # Turn 1: Player hands over item; NPC hesitates -> authorization persisted without fact yet.
    res1 = await wf.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2("t1", 0, "I place the sword case into his hands."),
        ensure_current_binding=lambda _: _binding(),
    )
    assert HANDOFF_KEY not in res1.stored.session.story_state["facts"]
    assert res1.stored.ledger_events[-1]["handoff_authorized_keys"] == [HANDOFF_KEY]

    # Turn 2: Player asks a follow-up with no handoff phrasing -> prior visit auth unlocks receipt & fact!
    res2 = await wf.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=res1.stored,
        turn=TurnRequestV2("t2", 1, "Are you going to take it?"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert res2.stored.session.story_state["facts"][HANDOFF_KEY]["value"] is True
    assert res2.stored.ledger_events[-1]["handoff_authorized_keys"] == [HANDOFF_KEY]
    assert await NumericV2Runtime(runtime.engine, tmp_path).restore_session(current.session.session_id) == res2.stored

    fork2 = await runtime.fork_session_for_test(current.session.session_id, session_id="mt-fork", through_revision=2)
    assert fork2.session.story_state == res2.stored.session.story_state
    assert await NumericV2Runtime(runtime.engine, tmp_path).restore_session(fork2.session.session_id) == fork2

    # Visit-boundary isolation: if a simulated re-entry starts at revision 3, Turn 1's rev-1 auth cannot unlock it.
    reentered_session = replace(
        res1.stored.session,
        revision=3,
        story_state={
            **deepcopy(res1.stored.session.story_state),
            "scene_events": [
                {"event_id": "event:scene.entered:start:r3", "type": "scene_entered", "node_id": "start", "revision": 3},
            ],
        },
    )
    assert runtime.engine.blocked_player_handoffs(
        reentered_session, ledger_events=res1.stored.ledger_events,
    ) == {HANDOFF_KEY: ["剑匣"]}


# ---------------------------------------------------------------------------
# 5. Verified Suggestion Provenance in Evaluator Prompt
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("verified_flag", [True, False])
async def test_evaluator_prompt_reflects_verified_suggestion_provenance(tmp_path, verified_flag):
    runtime, current = await _start_handoff(tmp_path, "剑匣", ["Hand the sword case over"])
    messages = ev._build_messages(
        runtime.engine, current.session, "Hand the sword case over", verified_suggestion=verified_flag,
    )
    data = prompt_payload(messages[1].content)
    assert (data.get("player_input_verified_suggestion") is True) is verified_flag
    assert ("player_input_verified_suggestion=true" in messages[0].content) is verified_flag


# ---------------------------------------------------------------------------
# 6. Structured player_departure_state End-to-End & Anti-Tampering
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("state,quote,expect_left,expect_pending,expect_observed", [
    ("left_scene", "I push open the door and leave.", True, False, True),
    ("left_scene", "", False, False, False),
    ("left_scene", "I vanished into thin air", False, False, False),
    ("approaching_exit", "I walk toward the door", False, True, True),
    ("approaching_exit", "", False, False, False),
    ("none", "", False, False, False),
    ("unknown_garbage", "", False, False, False),
])
async def test_evaluator_departure_state_parsing_and_projection(
    tmp_path, state, quote, expect_left, expect_pending, expect_observed,
):
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id=f"dep-{state}-{bool(quote)}", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    message = "I push open the door and leave. I walk toward the door."
    parsed = ev._parse_output(
        json.dumps({
            "scene_complete": False,
            "metric_changes": {},
            "player_departure_state": state,
            "departure_attempt_quote": quote,
        }),
        engine,
        message,
        current.session,
    )
    assert parsed.departure_attempt_observed is expect_observed
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("dep-turn", 0, message),
        (),
        departure_state=parsed.player_departure_state,
        departure_quote=parsed.departure_attempt_quote,
    )
    proj = outcome.ledger_event["player_action_projection"]
    assert proj["player_left_current_scene"] is expect_left
    assert proj["player_departure_pending"] is expect_pending
    if expect_left:
        assert outcome.ledger_event["player_departure_state"] == "left_scene"
    elif expect_pending:
        assert outcome.ledger_event["player_departure_state"] == "approaching_exit"
    else:
        assert "player_departure_state" not in outcome.ledger_event


@pytest.mark.asyncio
async def test_cold_restore_rejects_tampered_departure_state_and_legacy_smuggling(tmp_path):
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="tamper-dep", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    outcome = runtime.prepare_turn(
        current,
        TurnRequestV2("t0", 0, "I leave now."),
        (),
        departure_state="left_scene",
        departure_quote="I leave now.",
    )
    stored = await runtime.commit_turn(outcome, {"performance": "Take care.", "suggested_inputs": []})
    path = runtime.store._path(stored.session.session_id)
    original_bytes = path.read_bytes()

    # 1. Invalid departure state string
    bad = json.loads(original_bytes.decode("utf-8"))
    bad["ledger_events"][-1]["player_departure_state"] = "teleported"
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError):
        await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)

    # 2. Explicitly stored "none" (non-canonical)
    bad = json.loads(original_bytes.decode("utf-8"))
    bad["ledger_events"][-1]["player_departure_state"] = "none"
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError):
        await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)

    # 3. Bool passed as player_handoff_guard_version
    bad = json.loads(original_bytes.decode("utf-8"))
    bad["ledger_events"][-1]["player_handoff_guard_version"] = True
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError):
        await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)

    # 4. Legacy pre-v2 event smuggling handoff_authorized_keys
    bad = json.loads(original_bytes.decode("utf-8"))
    bad["ledger_events"][-1].pop("player_handoff_guard_version")
    bad["ledger_events"][-1]["handoff_authorized_keys"] = ["scene:start:fake"]
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError):
        await NumericV2Runtime(engine, tmp_path).restore_session(stored.session.session_id)


# ---------------------------------------------------------------------------
# 7. Bundled story_a400cd1c2783.json Ch4 Guard & Combined-Turn Safety
# ---------------------------------------------------------------------------

def test_bundled_story_ch4_exposes_pending_player_handoffs_and_blocks_combined_turn():
    story_path = Path("assets/theater/story_a400cd1c2783.json")
    story = json.loads(story_path.read_text(encoding="utf-8"))
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="bundled-ch4", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    ch4_session = replace(session, current_node_id="mainline_04")
    assert engine.pending_player_handoffs(ch4_session) == {
        "scene:mainline_04:sword_delivered": ["剑匣", "木匣"],
    }
    assert engine.blocked_player_handoffs(ch4_session) == {
        "scene:mainline_04:sword_delivered": ["剑匣", "木匣"],
    }
    assert engine.blocked_player_handoffs(
        ch4_session, authorized_handoff_keys=("scene:mainline_04:sword_delivered",),
    ) == {}
    current = SimpleNamespace(session=ch4_session, ledger_events=())
    assert wf._can_combine_ordinary_turn(
        SimpleNamespace(engine=engine),
        current,
        TurnRequestV2("c4", 0, "I hand over the sword case."),
        {"evaluator": True, "review_contract": True},
    ) is False


def test_non_ending_handoff_scene_cannot_combine_until_handoff_fact_is_satisfied(monkeypatch):
    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    story = _non_ending_story()
    # Keep a single fact-only route gate to the non-ending middle scene so pending_player_handoffs is the sole gate.
    gate = deepcopy(story["nodes"][0]["route_gates"][1])
    gate["conditions"] = {"all": [{"type": "fact_equals", "key": "scene:start:done", "value": True}]}
    story["nodes"][0]["route_gates"] = [gate]
    story["nodes"] = [n for n in story["nodes"] if n["id"] != "ending_stay"]
    story["endings"] = [e for e in story["endings"] if e["id"] != "stay"]
    story["fact_contract"]["facts"][HANDOFF_KEY] = {
        "value_type": "bool", "visibility": "public", "evidence_source": "performance",
        "description": "保管员已接稳剑匣。", "player_handoff_item": ["剑匣"],
    }
    story["nodes"][0]["completion_contract"]["all"].append({"key": HANDOFF_KEY, "equals": True})
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="combine-handoff", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    opts = {"evaluator": True, "review_contract": True}
    # While HANDOFF_KEY is unresolved, combined turn is forbidden.
    assert wf._can_combine_ordinary_turn(
        SimpleNamespace(engine=engine),
        SimpleNamespace(session=session, ledger_events=()),
        TurnRequestV2("t0", 0, "继续检查。"),
        opts,
    ) is False
    # Once HANDOFF_KEY is committed True, the remaining non-handoff performance fact may combine.
    session_after = engine.resolve_turn(
        session,
        TurnRequestV2("handoff-done", 0, "我把剑匣递给保管员。"),
        (),
        fact_operations=({"op": "set", "key": HANDOFF_KEY, "value": True, "visibility": "public"},),
        authorized_handoff_keys=(HANDOFF_KEY,),
    ).session
    assert engine.pending_player_handoffs(session_after) == {}
    assert wf._can_combine_ordinary_turn(
        SimpleNamespace(engine=engine),
        SimpleNamespace(session=session_after, ledger_events=()),
        TurnRequestV2("t1", 1, "继续检查。"),
        opts,
    ) is True


# ---------------------------------------------------------------------------
# 10. Combined-turn departure verdicts & non-transfer local placement
# ---------------------------------------------------------------------------


def test_combined_turn_schema_prompt_and_parser_carry_departure_verdicts():
    from jsonschema import Draft202012Validator

    from services.theater.numeric_v2_actor import _turn_messages
    from services.theater.numeric_v2_actor_output import NumericV2ActorOutputError, _parse_output
    from services.theater.numeric_v2_structured_output import actor_output_schema

    schema = actor_output_schema(fact_candidates_expected=True, combined_metric_ids=("trust",))
    turn_eval_schema = schema["properties"]["turn_evaluation"]
    assert "departure_attempt_quote" in turn_eval_schema["properties"]
    assert turn_eval_schema["properties"]["player_departure_state"]["enum"] == [
        "none",
        "approaching_exit",
        "left_scene",
    ]
    assert "departure_attempt_quote" in turn_eval_schema["required"]
    assert "player_departure_state" in turn_eval_schema["required"]

    valid_payload = {
        "performance": "（轻声回应）先别急着走。",
        "transition_offer": "",
        "suggested_inputs": [],
        "fact_candidates": [],
        "turn_evaluation": {
            "scene_complete": False,
            "metric_changes": {},
            "fact_candidates": [],
            "departure_attempt_quote": "我离开了当前房间",
            "player_departure_state": "left_scene",
        },
    }
    Draft202012Validator(schema).validate(valid_payload)
    parsed = _parse_output(
        json.dumps(valid_payload, ensure_ascii=False),
        fact_candidates_expected=True,
        combined_evaluation=True,
    )
    assert parsed["_turn_evaluation"]["departure_attempt_quote"] == "我离开了当前房间"
    assert parsed["_turn_evaluation"]["player_departure_state"] == "left_scene"

    # Legacy omitted fields remain accepted by the parser (defaulting upstream to "" / "none").
    legacy_payload = deepcopy(valid_payload)
    legacy_payload["turn_evaluation"].pop("departure_attempt_quote")
    legacy_payload["turn_evaluation"].pop("player_departure_state")
    parsed_legacy = _parse_output(
        json.dumps(legacy_payload, ensure_ascii=False),
        fact_candidates_expected=True,
        combined_evaluation=True,
    )
    assert parsed_legacy["_turn_evaluation"]["scene_complete"] is False

    # Invalid departure_state normalizes to "none" and non-string quote normalizes to ""
    # without rejecting an otherwise valid Actor prose body.
    for bad_fields, expected_state, expected_quote in (
        ({"player_departure_state": "leaving"}, "none", "我离开了当前房间"),
        ({"player_departure_state": True}, "none", "我离开了当前房间"),
        ({"departure_attempt_quote": 123}, "left_scene", ""),
    ):
        bad_payload = deepcopy(valid_payload)
        bad_payload["turn_evaluation"].update(bad_fields)
        parsed_bad = _parse_output(
            json.dumps(bad_payload, ensure_ascii=False),
            fact_candidates_expected=True,
            combined_evaluation=True,
        )
        assert parsed_bad["performance"] == valid_payload["performance"]
        assert parsed_bad["_turn_evaluation"]["player_departure_state"] == expected_state
        assert parsed_bad["_turn_evaluation"]["departure_attempt_quote"] == expected_quote

    # Required turn_evaluation fields still fail closed when malformed.
    bad_required = deepcopy(valid_payload)
    bad_required["turn_evaluation"]["scene_complete"] = "yes"
    with pytest.raises(NumericV2ActorOutputError, match="numeric_v2_actor_turn_evaluation_invalid"):
        _parse_output(
            json.dumps(bad_required, ensure_ascii=False),
            fact_candidates_expected=True,
            combined_evaluation=True,
        )

    # Combined Actor prompt explicitly instructs emitting departure fields in turn_evaluation.
    engine = NumericV2Engine.from_mapping(_non_ending_story())
    session = engine.create_session(
        session_id="combined-prompt", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    outcome = engine.resolve_turn(session, TurnRequestV2("t0", 0, "（我离开了当前房间）"), ())
    msgs = _turn_messages(
        engine, session, outcome, "（我离开了当前房间）", "温和。", "小岚", "你",
        combined_evaluation=True,
    )
    assert "departure_attempt_quote" in msgs[0].content
    assert "player_departure_state" in msgs[0].content
    # Combined prompt must align with Evaluator: proposing progression is NOT left_scene.
    assert "left_scene(已离开/推进)" not in msgs[0].content
    assert "先摘原句再判状态" in msgs[0].content
    assert "提议推进、打算、否认、疑问、条件或留在原处一律填none" in msgs[0].content


@pytest.mark.asyncio
async def test_combined_shared_agreement_departure_carries_verdict_restricts_completion_and_redrafts(
    tmp_path, monkeypatch,
):
    from tests.unit.test_theater_numeric_v2_shared_history_scheduling import agreement_engine
    from tests.unit.test_theater_numeric_v2_source_delivery_routing import KEY as SHARED_KEY

    engine = agreement_engine("双方已同意把设备留在原处。")
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="combined-departure-shared",
        catgirl_binding=_binding(),
        opening_performance={"performance": "先说说你的安排。", "suggested_inputs": []},
    )
    message = "（我离开了当前房间）"
    actor_calls: list[dict] = []
    contract_calls: list[dict] = []

    async def forbidden_eval(*_args, **_kwargs):
        raise AssertionError("combined turn should not call separate Evaluator")

    async def fake_generate(self, **kwargs):
        actor_calls.append(dict(kwargs))
        if kwargs.get("combined_evaluation"):
            return {
                "performance": "（微微一怔）你这就走了吗？",
                "transition_offer": "要不现在就去隔壁吧。",
                "transition_offered": True,
                "suggested_inputs": [],
                "fact_candidates": [{"key": SHARED_KEY, "value": True, "evidence_quote": "你这就走了吗"}],
                "_turn_evaluation": {
                    "scene_complete": False,
                    "metric_changes": {},
                    "fact_candidates": [],
                    "departure_attempt_quote": "我离开了当前房间",
                    "player_departure_state": "left_scene",
                },
            }
        # Re-draft after departure verdict settled: must carry departure context and NO shared delivery task.
        assert kwargs.get("departure_attempt_observed") is True
        assert kwargs.get("unconfirmed_departure_quote") == "我离开了当前房间"
        assert not kwargs.get("source_delivery_task")
        return {
            "performance": "（伸手虚拦）屋里的事还没定下，先别离开。",
            "suggested_inputs": [],
            "fact_candidates": [],
        }

    async def fake_contract(self, **kwargs):
        contract_calls.append(dict(kwargs))
        assert kwargs.get("departure_attempt_observed") is True
        assert kwargs.get("departure_blocker") == "completion_pending"
        assert "运行时本轮仍留来源幕" in str(kwargs.get("exit_mismatch_reason") or "")
        # Unconditionally verify BOTH actual completion payloads sent to contract audit:
        # 1. discovery_packet restricts SHARED_KEY to actor_performance and carries the re-drafted prose;
        # 2. bound_completion_batch excludes player_input from every evidence row.
        packet = kwargs.get("discovery_packet")
        assert isinstance(packet, dict)
        shared_targets = [row for row in packet["targets"] if row.get("key") == SHARED_KEY]
        assert len(shared_targets) == 1
        assert shared_targets[0].get("allowed_sources") == ["actor_performance"]
        draft_sources = [row for row in packet["sources"] if row.get("kind") == "current_draft"]
        assert any("先别离开" in row.get("text", "") for row in draft_sources)
        assert all("你这就走了吗" not in row.get("text", "") for row in packet["sources"])
        batch = kwargs.get("bound_completion_batch")
        assert batch is not None and batch.claims
        for claim in batch.claims:
            assert all(ev_row.get("source") != "player_input" for ev_row in claim.get("evidence", ()))
        assert kwargs.get("bound_completion_sink") is not None
        kwargs["bound_completion_sink"].append(())
        return ()

    async def fake_progress_review(self, **kwargs):
        assert kwargs.get("blocked_departure") is True
        assert kwargs.get("review_progress") is True
        assert kwargs.get("claims") == ()
        return ev.NumericV2StoryEvidenceReview(direction="先确认双方对设备留置的意见。")

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", forbidden_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "review_story_evidence", fake_progress_review)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "沉稳。")

    result = await wf._execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("comb-dep-1", 0, message),
        ensure_current_binding=lambda _: _binding(),
    )
    assert result.diagnostics["ordinary_turn_combined"] is True
    assert result.diagnostics["evaluator_model_attempts"] == 0
    assert len(actor_calls) == 2
    assert actor_calls[0].get("combined_evaluation") is True
    assert not actor_calls[1].get("combined_evaluation")
    assert len(contract_calls) == 1
    assert result.stored.session.current_node_id == "start"
    assert SHARED_KEY not in result.stored.session.story_state["facts"]
    assert result.stored.session.transition_offered is False
    event = result.stored.ledger_events[-1]
    assert event["player_departure_state"] == "left_scene"
    assert event["player_departure_quote"] == "我离开了当前房间"
    assert event["player_action_projection"]["player_left_current_scene"] is True


@pytest.mark.asyncio
async def test_combined_performance_turn_departure_triggers_departure_repair(tmp_path, monkeypatch):
    story = _non_ending_story()
    gate = deepcopy(story["nodes"][0]["route_gates"][1])
    gate["conditions"] = {"all": [{"type": "fact_equals", "key": "scene:start:done", "value": True}]}
    story["nodes"][0]["route_gates"] = [gate]
    story["nodes"] = [n for n in story["nodes"] if n["id"] != "ending_stay"]
    story["endings"] = [e for e in story["endings"] if e["id"] != "stay"]
    engine = NumericV2Engine.from_mapping(story)
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="combined-dep-repair", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    message = "（我推门离开了当前房间）"
    seen_repairs: list[bool] = []
    contract_pass = {"count": 0}

    async def forbidden_eval(*_args, **_kwargs):
        raise AssertionError("combined turn should not call separate Evaluator")

    async def fake_generate(self, **kwargs):
        if kwargs.get("combined_evaluation"):
            return {
                "performance": "（看着门口）好，外面见。",
                "suggested_inputs": [],
                "fact_candidates": [],
                "_turn_evaluation": {
                    "scene_complete": False,
                    "metric_changes": {},
                    "fact_candidates": [],
                    "departure_attempt_quote": "我推门离开了当前房间",
                    "player_departure_state": "left_scene",
                },
            }
        seen_repairs.append(bool(kwargs.get("retry_hint")))
        if len(seen_repairs) == 1:
            return {"performance": "（点头）既然你已经出去了，我们直接进下一幕。", "suggested_inputs": []}
        return {"performance": "（叫住你）这边的事还没做完，我们还在房间里呢。", "suggested_inputs": []}

    async def fake_contract(self, **kwargs) -> tuple[str, ...]:
        contract_pass["count"] += 1
        assert kwargs.get("departure_attempt_observed") is True
        problems: list[str] = []
        if contract_pass["count"] == 1:
            problems.append("越界推进到下一幕")
        return tuple(problems)

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", forbidden_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "沉稳。")

    result = await wf._execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("comb-dep-2", 0, message),
        ensure_current_binding=lambda _: _binding(),
    )
    assert result.diagnostics["ordinary_turn_combined"] is True
    assert result.diagnostics["semantic_rewrite_attempts"] == 1
    assert seen_repairs == [False, True]
    assert "还在房间里" in result.performance["performance"]
    assert result.stored.ledger_events[-1]["player_departure_state"] == "left_scene"


@pytest.mark.asyncio
async def test_blocked_handoff_rules_preserve_authorized_local_placement_without_transfer(tmp_path, monkeypatch):
    from services.theater.numeric_v2_actor import _turn_messages
    from services.theater.numeric_v2_context import prompt_data_block_payload

    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    engine = runtime.engine
    session = current.session
    message = "我把剑匣放在自己脚边，仍不交给旧友。"
    outcome = engine.resolve_turn(session, TurnRequestV2("t0", 0, message), ())
    blocked = {HANDOFF_KEY: ["剑匣"]}

    # 1. Actor prompt restricts unauthorized transfer/surrender while preserving player-controlled local placement.
    msgs = _turn_messages(
        engine, session, outcome, message, "温和。", "小岚", "你",
        blocked_player_handoffs=blocked,
    )
    actor_sys = msgs[0].content
    assert "交出或放下该物品" not in actor_sys
    assert "递给、交给、推给或交出给对方" in actor_sys
    assert "留在自己掌控范围内" in actor_sys

    # 2. Contract review handoff rule likewise forbids transfer/surrender while permitting player-controlled placement.
    captured_rule = {"text": ""}

    class _FakeLLM:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def ainvoke(self, messages, **_kwargs):
            data = prompt_payload(messages[1].content)
            for item in data["author_boundaries"]:
                text = item["text"] if isinstance(item, dict) else str(item)
                if "受保护物品" in text:
                    captured_rule["text"] = text
            return SimpleNamespace(content=json.dumps({
                "violations": [], "player_authority": {"c0": "none", "c1": "none"},
            }))

    async def _fake_cfg(_cm):
        return {"model": "test", "base_url": "http://localhost", "api_key": "k"}

    async def _fake_create(*_a, **_k):
        return _FakeLLM()

    monkeypatch.setattr(ev, "_model_config", _fake_cfg)
    monkeypatch.setattr(ev, "create_chat_llm_async", _fake_create)
    monkeypatch.setattr(ev, "response_format_for", lambda *a, **kw: None)
    evaluator = ev.NumericV2MetricEvaluator(object())
    problems = await evaluator.verify_contract_boundaries(
        node=engine.nodes["start"],
        actor_performance={"performance": "（垂眼看了看你脚边的剑匣）你放稳就好，我不碰它。"},
        player_input=message,
        cast_scope={"player": ["你"], "active_catgirl": ["小岚"]},
        session=session,
        single_pass=False,
        blocked_player_handoffs=blocked,
    )
    assert problems == ()
    assert "交出、放下该物品" not in captured_rule["text"]
    assert "递给、交给、推给或交出给对方" in captured_rule["text"]
    assert "留在自己掌控范围内" in captured_rule["text"]


# ---------------------------------------------------------------------------
# 11. Cross-scene transition blocked handoffs & v2 departure replay integrity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transition_turn_protects_unhanded_optional_item_and_pauses_on_repeated_violation(tmp_path, monkeypatch):
    from services.theater.numeric_v2_actor import _turn_messages

    story = _non_ending_story()
    other_key = "scene:start:other_done"
    story["fact_contract"]["facts"][HANDOFF_KEY] = {
        "value_type": "bool",
        "visibility": "public",
        "evidence_source": "performance",
        "description": "保管员已接稳剑匣。",
        "player_handoff_item": ["剑匣"],
    }
    story["fact_contract"]["facts"][other_key] = {
        "value_type": "bool",
        "visibility": "public",
        "evidence_source": "player_input",
        "description": "玩家选择绕过交接直接走侧门。",
    }
    story["nodes"][0]["completion_contract"] = {"all": [{"key": other_key, "equals": True}]}
    gate = story["nodes"][0]["route_gates"][1]
    gate["conditions"] = {
        "any": [
            {"type": "fact_equals", "key": HANDOFF_KEY, "value": True},
            {"type": "fact_equals", "key": other_key, "value": True},
        ]
    }
    engine = NumericV2Engine.from_mapping(story)
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="transition-optional-handoff",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    # Mark other_key=True so route opens while HANDOFF_KEY stays pending/blocked.
    prep = runtime.prepare_turn(
        current,
        TurnRequestV2("open-other", 0, "我们走侧门。"),
        (),
        fact_operations=({"op": "set", "key": other_key, "value": True, "visibility": "public"},),
    )
    current = await runtime.commit_turn(prep, {"performance": "（望向侧门）要不要走侧门？", "suggested_inputs": []})
    assert engine.blocked_player_handoffs(current.session) == {HANDOFF_KEY: ["剑匣"]}

    seen_actor_blocked: list = []
    seen_contract_blocked: list = []

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult(
            (),
            True,
            transition_intent="initiate",
            public_destination_quote="要不要走侧门",
            confirmed_player_handoffs=(),
        )

    async def fake_generate(self, **kwargs):
        seen_actor_blocked.append(kwargs.get("blocked_player_handoffs"))
        # Confirm _turn_messages also injects the blocked-handoff prohibition on transition turns.
        msgs = _turn_messages(
            engine,
            kwargs["session"],
            kwargs["outcome"],
            kwargs["player_input"],
            "温和。",
            "小岚",
            "你",
            blocked_player_handoffs=kwargs.get("blocked_player_handoffs"),
        )
        assert "剑匣" in msgs[0].content and "递给、交给、推给或交出给对方" in msgs[0].content
        draft_idx = len(seen_actor_blocked)
        return engine.finalize_transition_performance(
            kwargs["outcome"],
            {
                "source_scene_narration": (
                    "保管员接过剑匣。" if draft_idx == 1 else "保管员收下了剑匣。"
                ),
                "source_performance": "（点头）走吧。",
                "bridge_scene_narration": "两人穿过侧门。",
                "target_scene_narration": "外面的风吹来。",
                "target_performance": "（停下脚步）到了。",
                "suggested_inputs": [],
            },
            target_opening="外面的风吹来。",
            bridge_required=True,
        )

    async def fake_contract(self, **kwargs):
        seen_contract_blocked.append((kwargs.get("target_node") is not None, kwargs.get("blocked_player_handoffs")))
        if kwargs.get("diagnostics") is not None:
            kwargs["diagnostics"]["player_handoff_unverified"] = True
        return ("玩家尚未亲自递交受保护物品（剑匣）",)

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("go-side-door", current.session.revision, "好，我们走侧门吧。"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert seen_actor_blocked == [{HANDOFF_KEY: ["剑匣"]}, {HANDOFF_KEY: ["剑匣"]}]
    assert seen_contract_blocked == [
        (True, {HANDOFF_KEY: ["剑匣"]}),
        (True, {HANDOFF_KEY: ["剑匣"]}),
    ]
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert result.diagnostics["handoff_pending_feedback"] is True
    # Must NOT have committed the fabricated transition prose or moved out of start.
    assert result.stored.session.current_node_id == "start"
    assert HANDOFF_KEY not in result.stored.session.story_state["facts"]
    delivered_blob = json.dumps(result.performance, ensure_ascii=False)
    committed_blob = json.dumps(result.stored.session.performance_history[-1], ensure_ascii=False)
    for forbidden in ("保管员接过剑匣。", "保管员收下了剑匣。"):
        assert forbidden not in delivered_blob
        assert forbidden not in committed_blob
    assert "segments" not in result.performance
    assert "segments" not in result.stored.session.performance_history[-1]


@pytest.mark.asyncio
async def test_v2_cold_replay_and_fork_reject_ungrounded_departure_quote_and_mismatched_projection(tmp_path):
    engine = NumericV2Engine.from_mapping(_non_ending_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="v2-departure-integrity",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    message = "（我推门离开了房间）明天见。"
    prepared = runtime.prepare_turn(
        current,
        TurnRequestV2("dep-1", 0, message),
        (),
        departure_state="left_scene",
        departure_quote="我推门离开了房间",
    )
    committed = await runtime.commit_turn(prepared, {"performance": "（愣住）先别走。", "suggested_inputs": []})
    path = runtime.store._path("v2-departure-integrity")
    baseline = json.loads(path.read_text(encoding="utf-8"))

    # 1. Tamper player_departure_quote to text not in input_text -> cold replay rejects.
    bad_quote = deepcopy(baseline)
    bad_quote["ledger_events"][-1]["player_departure_quote"] = "完全不存在的离场引文"
    path.write_text(json.dumps(bad_quote, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_invalid"):
        await runtime.restore_session("v2-departure-integrity")

    # 1b. Drop player_departure_quote while keeping player_departure_state="left_scene" -> cold replay rejects.
    missing_quote = deepcopy(baseline)
    missing_quote["ledger_events"][-1].pop("player_departure_quote")
    path.write_text(json.dumps(missing_quote, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_invalid"):
        await runtime.restore_session("v2-departure-integrity")

    # 2. Tamper player_handoff_guard_version to float 2.0 -> rejected as invalid.
    float_ver = deepcopy(baseline)
    float_ver["ledger_events"][-1]["player_handoff_guard_version"] = 2.0
    path.write_text(json.dumps(float_ver, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_invalid"):
        await runtime.restore_session("v2-departure-integrity")

    # 3. Drop player_handoff_guard_version while keeping structured departure metadata -> rejected.
    missing_ver = deepcopy(baseline)
    missing_ver["ledger_events"][-1].pop("player_handoff_guard_version")
    path.write_text(json.dumps(missing_ver, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_invalid"):
        await runtime.restore_session("v2-departure-integrity")

    # 4. Non-bool string "false" for player_left_current_scene -> rejected as mismatch (not coerced to True).
    str_bool = deepcopy(baseline)
    str_bool["ledger_events"][-1]["player_action_projection"]["player_left_current_scene"] = "false"
    path.write_text(json.dumps(str_bool, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")

    # 5. Unhashable confirmed_actions[].kind (list) -> controlled replay mismatch (never uncaught TypeError).
    unhashable_kind = deepcopy(baseline)
    unhashable_kind["ledger_events"][-1]["player_action_projection"]["confirmed_actions"].append({"kind": []})
    path.write_text(json.dumps(unhashable_kind, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")

    # 6. Tamper player_departure_state from left_scene -> approaching_exit while leaving
    # leave_current_scene in player_action_projection -> cold replay AND fork reject mismatch!
    contradictory = deepcopy(baseline)
    contradictory["ledger_events"][-1]["player_departure_state"] = "approaching_exit"
    path.write_text(json.dumps(contradictory, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.fork_session_for_test(
            "v2-departure-integrity",
            session_id="v2-departure-fork-bad",
            through_revision=committed.session.revision,
        )

    # 7. Tamper only session.performance_history[-1]["player_action_projection"] while leaving ledger intact
    # -> cold replay AND fork reject mismatch!
    tampered_perf = deepcopy(baseline)
    tampered_perf["session"]["performance_history"][-1]["player_action_projection"]["player_left_current_scene"] = False
    path.write_text(json.dumps(tampered_perf, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.fork_session_for_test(
            "v2-departure-integrity",
            session_id="v2-departure-fork-bad-perf",
            through_revision=committed.session.revision,
        )

    # 7b. Tamper player_action_projection.schema on performance_history -> mismatch!
    tampered_schema = deepcopy(baseline)
    tampered_schema["session"]["performance_history"][-1]["player_action_projection"]["schema"] = "unknown.schema.v99"
    path.write_text(json.dumps(tampered_schema, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.fork_session_for_test(
            "v2-departure-integrity",
            session_id="v2-departure-fork-bad-schema",
            through_revision=committed.session.revision,
        )

    # 7c. Tamper performance_history[-1]["input_text"] while leaving ledger_events[-1] intact -> mismatch!
    tampered_input = deepcopy(baseline)
    tampered_input["session"]["performance_history"][-1]["input_text"] = "我留在房间"
    path.write_text(json.dumps(tampered_input, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.fork_session_for_test(
            "v2-departure-integrity",
            session_id="v2-departure-fork-bad-input",
            through_revision=committed.session.revision,
        )

    # 7d. Tamper player_action_projection.future_references to None on performance_history -> mismatch!
    tampered_future = deepcopy(baseline)
    tampered_future["session"]["performance_history"][-1]["player_action_projection"]["future_references"] = None
    path.write_text(json.dumps(tampered_future, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.restore_session("v2-departure-integrity")
    with pytest.raises(NumericV2StoreError, match="numeric_ledger_replay_mismatch"):
        await runtime.fork_session_for_test(
            "v2-departure-integrity",
            session_id="v2-departure-fork-bad-future",
            through_revision=committed.session.revision,
        )

    # 8. Restore clean baseline -> restore and fork both succeed cleanly.
    path.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")
    restored = await runtime.restore_session("v2-departure-integrity")
    assert restored.ledger_events[-1]["player_departure_state"] == "left_scene"
    forked = await runtime.fork_session_for_test(
        "v2-departure-integrity",
        session_id="v2-departure-fork-ok",
        through_revision=committed.session.revision,
    )
    assert forked.ledger_events[-1]["player_departure_state"] == "left_scene"
    assert forked.ledger_events[-1]["player_action_projection"]["player_left_current_scene"] is True


# ---------------------------------------------------------------------------
# 12. Fabricated departure quote, compact self-prior handoff & full-Review guard
# ---------------------------------------------------------------------------


def test_fabricated_departure_quote_degrades_departure_state_instead_of_substituting_input():
    from services.theater.numeric_v2_action_projection import project_player_action_result

    engine = NumericV2Engine.from_mapping(_non_ending_story())
    session = engine.create_session(
        session_id="dep-quote-grounding", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    base_payload = {
        "scene_complete": False,
        "metric_changes": {},
        "fact_candidates": [],
        "transition_intent": "unclear",
        "transition_reply_target": "unclear",
        "public_destination_quote": "",
        "natural_ending_ready": False,
        "confirmed_player_handoffs": [],
    }
    # 1. Non-empty quote absent from message degrades BOTH quote and departure state,
    # and projection never substitutes the full player utterance ("我不走，就在这儿等你。").
    fabricated = {
        **base_payload,
        "player_departure_state": "left_scene",
        "departure_attempt_quote": "我走了",
    }
    res_fab = ev._parse_output(
        json.dumps(fabricated, ensure_ascii=False), engine, "我不走，就在这儿等你。", session=session,
    )
    assert res_fab.player_departure_state == "none"
    assert res_fab.departure_attempt_quote == ""
    assert res_fab.departure_attempt_observed is False
    proj_fab = project_player_action_result(
        "我不走，就在这儿等你。",
        departure_state=res_fab.player_departure_state,
        departure_quote=res_fab.departure_attempt_quote,
    )
    assert proj_fab["player_left_current_scene"] is False
    assert proj_fab["confirmed_actions"] == []

    # 2. Omitted empty quote ALSO fails closed to "none" — both at parser and projection level!
    omitted = {
        **base_payload,
        "player_departure_state": "left_scene",
        "departure_attempt_quote": "",
    }
    res_omitted = ev._parse_output(
        json.dumps(omitted, ensure_ascii=False), engine, "我不走，就在这儿等你。", session=session,
    )
    assert res_omitted.player_departure_state == "none"
    assert res_omitted.departure_attempt_quote == ""
    assert res_omitted.departure_attempt_observed is False
    # Direct projection call with left_scene + empty quote also emits NO leave_current_scene row.
    proj_empty_quote = project_player_action_result(
        "我不走，就在这儿等你。",
        departure_state="left_scene",
        departure_quote="",
    )
    assert proj_empty_quote["player_left_current_scene"] is False
    assert proj_empty_quote["confirmed_actions"] == []

    # 3. Verbatim quote present in message preserves both state and quote.
    verbatim = {
        **base_payload,
        "player_departure_state": "left_scene",
        "departure_attempt_quote": "我转身离开",
    }
    res_ok = ev._parse_output(
        json.dumps(verbatim, ensure_ascii=False), engine, "（我转身离开）明天见。", session=session,
    )
    assert res_ok.player_departure_state == "left_scene"
    assert res_ok.departure_attempt_quote == "我转身离开"
    assert res_ok.departure_attempt_observed is True
    proj_ok = project_player_action_result(
        "（我转身离开）明天见。",
        departure_state=res_ok.player_departure_state,
        departure_quote=res_ok.departure_attempt_quote,
    )
    assert proj_ok["player_left_current_scene"] is True
    assert proj_ok["confirmed_actions"][0]["evidence_quote"] == "我转身离开"


@pytest.mark.asyncio
async def test_combined_turn_progression_proposal_is_not_left_scene(tmp_path, monkeypatch):
    story = _non_ending_story()
    gate = deepcopy(story["nodes"][0]["route_gates"][1])
    gate["conditions"] = {"all": [{"type": "fact_equals", "key": "scene:start:done", "value": True}]}
    story["nodes"][0]["route_gates"] = [gate]
    story["nodes"] = [n for n in story["nodes"] if n["id"] != "ending_stay"]
    story["endings"] = [e for e in story["endings"] if e["id"] != "stay"]
    engine = NumericV2Engine.from_mapping(story)
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="combined-propose-next", catgirl_binding=_binding(), opening_performance=_opening(),
    )

    async def forbidden_eval(*_args, **_kwargs):
        raise AssertionError("combined turn should not call separate Evaluator")

    async def fake_generate(self, **kwargs):
        assert kwargs.get("combined_evaluation") is True
        return {
            "performance": "（轻笑）行呀，等把手头的事收个尾我们就过去。",
            "suggested_inputs": [],
            "fact_candidates": [],
            "_turn_evaluation": {
                "scene_complete": False,
                "metric_changes": {},
                "fact_candidates": [],
                "departure_attempt_quote": "",
                "player_departure_state": "none",
            },
        }

    async def fake_contract(self, **kwargs):
        return ()

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", forbidden_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf._execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("propose-next", 0, "我们去下一个地方吧"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert result.diagnostics["ordinary_turn_combined"] is True
    event = result.stored.ledger_events[-1]
    assert "player_departure_state" not in event
    assert event["player_action_projection"]["player_left_current_scene"] is False
    assert event["player_action_projection"]["player_departure_pending"] is False


@pytest.mark.asyncio
async def test_compact_contract_review_retains_handoff_violation_on_empty_prefix_self_prior_ref(
    tmp_path, monkeypatch,
):
    from services.theater.numeric_v2_context import prompt_data_block_payload

    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    engine = runtime.engine
    session = current.session
    blocked = {HANDOFF_KEY: ["剑匣"]}

    class _CompactSelfPriorLLM:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def ainvoke(self, messages, **_kwargs):
            fixed_data = prompt_data_block_payload(messages[1].content, "审核固定资料")
            handoff_idx = next(
                int(item["rule_index"])
                for item in fixed_data["author_boundaries"]
                if "受保护物品" in str(item.get("text") or "")
            )
            assert handoff_idx in fixed_data["blocking_rule_indexes"]
            return SimpleNamespace(content=json.dumps({
                "verdict": "violation",
                "findings": [{
                    "verdict": "violation",
                    "rule_index": handoff_idx,
                    "candidate_ref": "c0",
                    "quote": "保管员接过剑匣。",
                    "prior_ref": "c0",
                }],
            }, ensure_ascii=False))

    async def _fake_cfg(_cm):
        return {"model": "test", "base_url": "http://localhost", "api_key": "k"}

    async def _fake_create(*_a, **_k):
        return _CompactSelfPriorLLM()

    monkeypatch.setattr(ev, "_model_config", _fake_cfg)
    monkeypatch.setattr(ev, "create_chat_llm_async", _fake_create)
    monkeypatch.setattr(ev, "response_format_for", lambda *a, **kw: None)
    evaluator = ev.NumericV2MetricEvaluator(object())
    diag: dict = {}
    problems = await evaluator.verify_contract_boundaries(
        node=engine.nodes["start"],
        actor_performance={"performance": "保管员接过剑匣。"},
        player_input="剑匣放哪里？",
        cast_scope={"player": ["你"], "active_catgirl": ["小岚"]},
        session=session,
        single_pass=True,
        diagnostics=diag,
        blocked_player_handoffs=blocked,
    )
    assert problems
    assert any("受保护物品" in p for p in problems)
    assert diag.get("player_handoff_unverified") is True


@pytest.mark.asyncio
async def test_full_review_mode_enforces_blocked_handoff_audit_and_pauses_instead_of_fallback_commit(
    tmp_path, monkeypatch,
):
    # Subcase A: Repeated handoff violation under full Review (review=True, review_contract=True)
    # pauses via numeric_v2_actor_player_handoff_unverified instead of fallback-committing prose.
    runtime, current = await _start_handoff(tmp_path / "case_a", "剑匣", [])
    seen_contract_calls: list[dict] = []
    draft_idx = {"n": 0}

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=())

    async def fake_generate(self, **kwargs):
        draft_idx["n"] += 1
        return {
            "performance": "保管员接过剑匣。" if draft_idx["n"] == 1 else "保管员收下了剑匣。",
            "suggested_inputs": [],
            "fact_candidates": [],
        }

    async def fake_contract(self, **kwargs):
        seen_contract_calls.append(dict(kwargs))
        if kwargs.get("diagnostics") is not None:
            kwargs["diagnostics"]["player_handoff_unverified"] = True
        return ("玩家尚未亲自递交受保护物品（剑匣）",)

    async def forbidden_review(self, **kwargs):
        raise AssertionError("persistent handoff violation must pause before full Review commits fallback")

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", True)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "validate_transition_offer", forbidden_review)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    res_a = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("full-rev-a", current.session.revision, "剑匣需要放哪里？"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert len(seen_contract_calls) == 2
    assert all(call.get("blocked_player_handoffs") == {HANDOFF_KEY: ["剑匣"]} for call in seen_contract_calls)
    assert all(call.get("author_boundaries_only") is True for call in seen_contract_calls)
    assert res_a.diagnostics["safe_delivery_fallback"] is True
    assert res_a.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert res_a.diagnostics["handoff_pending_feedback"] is True
    for forbidden in ("保管员接过剑匣。", "保管员收下了剑匣。"):
        assert forbidden not in json.dumps(res_a.performance, ensure_ascii=False)
        assert forbidden not in json.dumps(res_a.stored.session.performance_history[-1], ensure_ascii=False)

    # Subcase B: Draft 1 passes initial handoff guard, full Review rewrites for an unrelated
    # author_boundary issue and introduces a fabricated handoff that full Review falls back on;
    # the post-Review re-audit catches it and pauses instead of committing the rewrite.
    runtime_b, current_b = await _start_handoff(tmp_path / "case_b", "剑匣", [])
    draft_b = {"n": 0}
    contract_b_texts: list[str] = []

    async def fake_generate_b(self, **kwargs):
        draft_b["n"] += 1
        if draft_b["n"] == 1:
            return {"performance": "（指向木架）放高处就好。", "suggested_inputs": [], "fact_candidates": []}
        return {"performance": "保管员接过剑匣并放进柜里。", "suggested_inputs": [], "fact_candidates": []}

    async def fake_contract_b(self, **kwargs) -> tuple[str, ...]:
        text = str(kwargs["actor_performance"].get("performance") or "")
        contract_b_texts.append(text)
        problems: list[str] = []
        if "接过剑匣" in text:
            if kwargs.get("diagnostics") is not None:
                kwargs["diagnostics"]["player_handoff_unverified"] = True
            problems.append("玩家尚未亲自递交受保护物品（剑匣）")
        return tuple(problems)

    async def fake_review_b(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            unsafe_suggestion_indexes=(),
            body_violations=("author_boundary",),
            failure_reason="unrelated author boundary",
        )

    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate_b)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract_b)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "validate_transition_offer", fake_review_b)

    res_b = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime_b,
        current=current_b,
        turn=TurnRequestV2("full-rev-b", current_b.session.revision, "剑匣需要放哪里？"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert len(contract_b_texts) == 2
    assert "接过剑匣" in contract_b_texts[1]
    assert res_b.diagnostics["safe_delivery_fallback"] is True
    assert res_b.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert "保管员接过剑匣" not in json.dumps(res_b.performance, ensure_ascii=False)
    assert "保管员接过剑匣" not in json.dumps(res_b.stored.session.performance_history[-1], ensure_ascii=False)


# ---------------------------------------------------------------------------
# 13. Round-3 hardening: A->B target handoff, 180-char space, direct prepare_turn,
#     full-Review reserve budget, and uncertain departure_scope handoff retention
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_180_char_quote_boundary_space_commit_restore_and_fork_idempotent(tmp_path):
    engine = NumericV2Engine.from_mapping(_non_ending_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="quote-180-space", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    # 179 'a' + space at index 180 + trailing word -> _evidence truncates cleanly to 179 chars on first pass.
    message = ("a" * 179) + " tailword"
    prepared = runtime.prepare_turn(
        current,
        TurnRequestV2("q180", 0, message),
        (),
        departure_state="left_scene",
        departure_quote=message,
    )
    assert prepared.ledger_event["player_action_projection"]["confirmed_actions"][0]["evidence_quote"] == "a" * 179
    committed = await runtime.commit_turn(prepared, {"performance": "（目送）再见。", "suggested_inputs": []})
    restored = await runtime.restore_session("quote-180-space")
    assert restored == committed
    forked = await runtime.fork_session_for_test(
        "quote-180-space", session_id="quote-180-space-fork", through_revision=committed.session.revision,
    )
    assert forked.ledger_events[-1]["player_action_projection"]["confirmed_actions"][0]["evidence_quote"] == "a" * 179


@pytest.mark.asyncio
async def test_direct_prepare_turn_degrades_ungrounded_departure_quote_to_none(tmp_path):
    engine = NumericV2Engine.from_mapping(_non_ending_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="direct-ungrounded-dep", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    prepared = runtime.prepare_turn(
        current,
        TurnRequestV2("ungrounded-1", 0, "我留在这里。"),
        (),
        departure_state="left_scene",
        departure_quote="我走了",
    )
    assert "player_departure_state" not in prepared.ledger_event
    assert "player_departure_quote" not in prepared.ledger_event
    proj = prepared.ledger_event["player_action_projection"]
    assert proj["player_left_current_scene"] is False
    assert proj["confirmed_actions"] == []


@pytest.mark.asyncio
async def test_transition_a_to_b_protects_target_scene_b_handoff_items(tmp_path, monkeypatch):
    from tests.unit.test_theater_numeric_v2_fact_discovery import KEY as START_KEY, TARGET_KEY

    story = _non_ending_story(last=True)
    # Mark TARGET_KEY (which belongs ONLY to target scene B 'ending_leave') as player_handoff_item.
    story["fact_contract"]["facts"][TARGET_KEY]["player_handoff_item"] = ["金钥匙"]
    engine = NumericV2Engine.from_mapping(story)
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(
        session_id="a-to-b-target-handoff", catgirl_binding=_binding(), opening_performance=_opening(),
    )
    prep = runtime.prepare_turn(
        current,
        TurnRequestV2("finish-a", 0, "A幕准备好了。"),
        (),
        fact_operations=({"op": "set", "key": START_KEY, "value": True, "visibility": "public"},),
    )
    current = await runtime.commit_turn(prep, {"performance": "（点头）要不要进B场景？", "suggested_inputs": []})
    # Scene A itself has NO blocked handoff items.
    assert engine.blocked_player_handoffs(current.session) == {}

    seen_actor_blocked: list = []
    seen_contract_blocked: list = []

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult(
            (), True, transition_intent="initiate", public_destination_quote="要不要进B场景",
            confirmed_player_handoffs=(),
        )

    async def fake_generate(self, **kwargs):
        seen_actor_blocked.append(kwargs.get("blocked_player_handoffs"))
        idx = len(seen_actor_blocked)
        return engine.finalize_transition_performance(
            kwargs["outcome"],
            {
                "source_scene_narration": "两人起身出发。",
                "source_performance": "（微笑）我们过去吧。",
                "bridge_scene_narration": "穿过走廊来到门口。",
                "target_scene_narration": "守卫接过金钥匙。" if idx == 1 else "守卫收下了金钥匙。",
                "target_performance": "（看着守卫）交给他了。",
                "suggested_inputs": [],
            },
            target_opening="走廊尽头站着守卫。",
            bridge_required=True,
        )

    async def fake_contract(self, **kwargs):
        seen_contract_blocked.append(kwargs.get("blocked_player_handoffs"))
        if kwargs.get("diagnostics") is not None:
            kwargs["diagnostics"]["player_handoff_unverified"] = True
        return ("玩家尚未亲自递交受保护物品（金钥匙）",)

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("enter-b", current.session.revision, "好，我们去B场景吧。"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert seen_actor_blocked == [{TARGET_KEY: ["金钥匙"]}, {TARGET_KEY: ["金钥匙"]}]
    assert seen_contract_blocked == [{TARGET_KEY: ["金钥匙"]}, {TARGET_KEY: ["金钥匙"]}]
    assert result.diagnostics["safe_delivery_fallback"] is True
    assert result.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert result.stored.session.current_node_id == "start"
    for forbidden in ("守卫接过金钥匙。", "守卫收下了金钥匙。"):
        assert forbidden not in json.dumps(result.performance, ensure_ascii=False)
        assert forbidden not in json.dumps(result.stored.session.performance_history[-1], ensure_ascii=False)


@pytest.mark.asyncio
async def test_full_review_guarded_turn_reserves_budget_for_both_handoff_audit_and_full_review(
    tmp_path, monkeypatch,
):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    observed_reserves: list[float] = []
    real_retry_helper = wf._generate_actor_turn_with_output_retry

    async def spy_retry_helper(actor_obj, *args, **kwargs):
        # Capture actual remaining reserve deducted from 60s model_deadline before Actor runs.
        gen_deadline = kwargs.get("generation_deadline")
        assert isinstance(gen_deadline, float)
        # Turn started moments ago, so (now + TURN_MODEL_BUDGET - gen_deadline) approximates reserve.
        observed_reserves.append(wf.time.monotonic() + wf.NUMERIC_V2_TURN_MODEL_BUDGET_SECONDS - gen_deadline)
        return {"performance": "（指了指木架）你决定放哪里都行。", "suggested_inputs": [], "fact_candidates": []}

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=())

    async def fake_contract(self, **kwargs):
        return ()

    async def fake_review(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(
            offer_present=False, valid=False, unsafe_suggestion_indexes=(), body_violations=(), failure_reason="",
        )

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", True)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf, "_generate_actor_turn_with_output_retry", spy_retry_helper)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "validate_transition_offer", fake_review)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("reserve-check", current.session.revision, "剑匣放哪里？"),
        ensure_current_binding=lambda _: _binding(),
    )
    expected_min_reserve = (
        wf.NUMERIC_V2_TURN_REVIEW_RESERVE_SECONDS
        + 2 * wf.NUMERIC_V2_CONTRACT_CHECK_TIMEOUT_SECONDS
    )
    assert observed_reserves and observed_reserves[0] >= expected_min_reserve - 1.0
    assert real_retry_helper is not None


@pytest.mark.asyncio
async def test_uncertain_departure_scope_preserves_independent_handoff_violation(tmp_path, monkeypatch):
    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    engine = runtime.engine
    session = current.session
    blocked = {HANDOFF_KEY: ["剑匣"]}

    class _UncertainScopeWithHandoffLLM:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def ainvoke(self, messages, **_kwargs):
            data = prompt_payload(messages[1].content)
            handoff_idx = next(
                int(item["rule_index"])
                for item in data["author_boundaries"]
                if "受保护物品" in str(item.get("text") or "")
            )
            return SimpleNamespace(content=json.dumps({
                "violations": [{
                    "rule_index": handoff_idx,
                    "candidate_ref": "c0",
                    "quote": "保管员接过剑匣。",
                    "prior_ref": "",
                }],
                "player_authority": {"c0": "none"},
                "departure_scope": [{
                    "scope": "uncertain",
                    "candidate_ref": "c0",
                    "quote": "保管员接过剑匣。",
                }],
            }, ensure_ascii=False))

    async def _fake_cfg(_cm):
        return {"model": "test", "base_url": "http://localhost", "api_key": "k"}

    async def _fake_create(*_a, **_k):
        return _UncertainScopeWithHandoffLLM()

    monkeypatch.setattr(ev, "_model_config", _fake_cfg)
    monkeypatch.setattr(ev, "create_chat_llm_async", _fake_create)
    monkeypatch.setattr(ev, "response_format_for", lambda *a, **kw: None)
    evaluator = ev.NumericV2MetricEvaluator(object())
    diag: dict = {}
    problems = await evaluator.verify_contract_boundaries(
        node=engine.nodes["start"],
        actor_performance={"performance": "保管员接过剑匣。"},
        player_input="（我推门离开）明天见。",
        cast_scope={"player": ["你"], "active_catgirl": ["小岚"]},
        session=session,
        single_pass=False,
        exit_mismatch_reason="本幕必交结果尚未满足，运行时本轮仍留来源幕。",
        departure_blocker="completion_pending",
        departure_attempt_observed=True,
        diagnostics=diag,
        blocked_player_handoffs=blocked,
    )
    assert diag.get("departure_scope") == "uncertain"
    assert diag.get("player_handoff_unverified") is True
    assert any("受保护物品" in p for p in problems)
    assert len(problems) == 2


# ---------------------------------------------------------------------------
# 14. Option-B anti-hallucination prompts + simultaneous departure/handoff
#     rewrite hint + exact handoff rule prefix + full-Review deadline guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_option_b_prompts_use_quote_first_order_and_boundary_anchors(tmp_path):
    from services.theater._numeric_v2_evaluator_contracts import PLAYER_HANDOFF_BLOCKED_RULE_PREFIX

    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    messages = ev._build_messages(runtime.engine, current.session, "我把剑匣塞进他怀里。")
    system = messages[0].content
    # Quote-first template for confirmed_player_handoffs and explicit abstention outlet.
    assert '{"quote":"逐字引文","key":"事实键"}' in system
    assert "先摘 departure_attempt_quote 再判 player_departure_state" in system
    assert "walk out" in system
    assert "I hand him the box" in system
    assert "拿不准时一律填 []" in system
    assert PLAYER_HANDOFF_BLOCKED_RULE_PREFIX == "玩家尚未亲自递交受保护物品（"


@pytest.mark.asyncio
async def test_simultaneous_blocked_departure_and_handoff_includes_handoff_hint_in_departure_rewrite(
    tmp_path, monkeypatch,
):
    from services.theater._numeric_v2_evaluator_contracts import PLAYER_HANDOFF_BLOCKED_RULE_PREFIX

    runtime, current = await _start_handoff(tmp_path, "剑匣", [])
    retry_hints: list[str] = []
    draft_n = {"n": 0}

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult(
            (),
            False,
            departure_attempt_observed=True,
            departure_attempt_quote="我推门离开",
            player_departure_state="left_scene",
            confirmed_player_handoffs=(),
        )

    async def fake_generate(self, **kwargs):
        draft_n["n"] += 1
        retry_hints.append(str(kwargs.get("retry_hint") or ""))
        if draft_n["n"] == 1:
            return {"performance": "保管员接过剑匣，目送你离开房间。", "suggested_inputs": [], "fact_candidates": []}
        return {"performance": "（看向你怀里的剑匣）先别急着走，剑匣还没交给我呢。", "suggested_inputs": [], "fact_candidates": []}

    async def fake_contract(self, **kwargs) -> tuple[str, ...]:
        text = str(kwargs["actor_performance"].get("performance") or "")
        problems: list[str] = []
        if "接过剑匣" in text:
            diag = kwargs.get("diagnostics")
            if isinstance(diag, dict):
                diag["departure_scope"] = "uncertain"
                diag["player_handoff_unverified"] = True
            problems.append("本轮未获准离开当前幕")
            problems.append(f"{PLAYER_HANDOFF_BLOCKED_RULE_PREFIX}剑匣）：不得代递。")
        return tuple(problems)

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", False)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    result = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2("sim-dep-handoff", current.session.revision, "我推门离开。"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert len(retry_hints) == 2
    assert "受保护物品" in retry_hints[1]
    assert "尚未亲自递交" in retry_hints[1]
    assert "剑匣还没交给我呢" in result.performance["performance"]
    assert result.diagnostics.get("safe_delivery_fallback") is not True


@pytest.mark.asyncio
async def test_full_review_handoff_audit_filters_by_exact_prefix_and_fails_closed_on_exhausted_deadline(
    tmp_path, monkeypatch,
):
    # Subcase A: Full-Review dedicated handoff audit ignores unrelated raw_problems when no matching prefix exists.
    runtime_a, current_a = await _start_handoff(tmp_path / "prefix_a", "剑匣", [])
    seen_hints: list[str] = []
    calls = {"n": 0}

    async def fake_eval(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, confirmed_player_handoffs=())

    async def fake_generate(self, **kwargs):
        calls["n"] += 1
        seen_hints.append(str(kwargs.get("retry_hint") or ""))
        if calls["n"] == 1:
            return {"performance": "保管员收下了剑匣。", "suggested_inputs": [], "fact_candidates": []}
        return {"performance": "（指向木架）剑匣先放桌上吧。", "suggested_inputs": [], "fact_candidates": []}

    async def fake_contract_unrelated(self, **kwargs) -> tuple[str, ...]:
        text = str(kwargs["actor_performance"].get("performance") or "")
        problems: list[str] = []
        if "收下了剑匣" in text:
            diag = kwargs.get("diagnostics")
            if isinstance(diag, dict):
                diag["player_handoff_unverified"] = True
                diag["findings"] = [{"rule": "无关路由冲突规则"}]
            problems.append("无关路由冲突规则")
        return tuple(problems)

    async def fake_review_ok(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(
            offer_present=False, valid=True, unsafe_suggestion_indexes=(), body_violations=(), failure_reason="",
        )

    monkeypatch.setattr(options, "MODEL_REVIEWS_ENABLED", True)
    monkeypatch.setattr(wf, "aload_theater_module_options", options.aload_theater_module_options)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "evaluate", fake_eval)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", fake_contract_unrelated)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "validate_transition_offer", fake_review_ok)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fake_generate)
    monkeypatch.setattr(wf.NumericV2Actor, "_character_profile", lambda self: "温和。")

    import asyncio

    seen_wait_timeouts: list[float] = []
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(awaitable, timeout=None, *args, **kwargs):
        if timeout is not None:
            seen_wait_timeouts.append(float(timeout))
        return await real_wait_for(awaitable, timeout=timeout, *args, **kwargs)

    monkeypatch.setattr(asyncio, "wait_for", spy_wait_for)
    try:
        res_a = await wf.execute_numeric_v2_turn(
            config_manager=object(),
            runtime=runtime_a,
            current=current_a,
            turn=TurnRequestV2("prefix-filter", current_a.session.revision, "剑匣放哪儿？"),
            ensure_current_binding=lambda _: _binding(),
        )
    finally:
        monkeypatch.setattr(asyncio, "wait_for", real_wait_for)
    assert any(t > wf.NUMERIC_V2_CONTRACT_CHECK_TIMEOUT_SECONDS for t in seen_wait_timeouts)
    assert len(seen_hints) == 2
    assert "无关路由冲突规则" not in seen_hints[1]
    assert "玩家尚未亲自递交受保护物品（剑匣）" in seen_hints[1]
    assert res_a.diagnostics.get("safe_delivery_fallback") is not True

    # Subcase B: When model_deadline is exhausted before full-Review handoff audit, fail closed without invoking audit.
    runtime_b, current_b = await _start_handoff(tmp_path / "deadline_b", "剑匣", [])
    audit_invoked = {"called": False}

    async def forbidden_audit(self, **kwargs) -> tuple[str, ...]:
        audit_invoked["called"] = True
        return ()

    clock = {"now": 100.0}

    def fake_monotonic() -> float:
        return clock["now"]

    async def slow_generate(self, **kwargs):
        # Advance monotonic clock past the entire turn model budget during Actor generation.
        clock["now"] += wf.NUMERIC_V2_TURN_MODEL_BUDGET_SECONDS + 1.0
        return {"performance": "保管员收下了剑匣。", "suggested_inputs": [], "fact_candidates": []}

    from tests.fake_clock import patch_module_clock

    patch_module_clock(monkeypatch, wf, monotonic=fake_monotonic)
    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", slow_generate)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", forbidden_audit)

    res_b = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime_b,
        current=current_b,
        turn=TurnRequestV2("deadline-exhausted", current_b.session.revision, "剑匣放哪儿？"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert audit_invoked["called"] is False
    assert res_b.diagnostics["safe_delivery_fallback"] is True
    assert res_b.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert res_b.diagnostics.get("handoff_contract_audit_timed_out") is True

    # Subcase C: When inner verify_contract_boundaries converts timeout into NumericV2EvaluatorError,
    # the dedicated handoff audit path still marks timeout and fails closed to handoff_unverified.
    runtime_c, current_c = await _start_handoff(tmp_path / "deadline_c", "剑匣", [])
    clock["now"] = 100.0

    async def fast_generate(self, **kwargs):
        return {"performance": "保管员收下了剑匣。", "suggested_inputs": [], "fact_candidates": []}

    async def timeout_audit(self, **kwargs) -> tuple[str, ...]:
        raise wf.NumericV2EvaluatorError("numeric_v2_contract_check_timeout")

    monkeypatch.setattr(wf.NumericV2Actor, "generate_turn", fast_generate)
    monkeypatch.setattr(wf.NumericV2MetricEvaluator, "verify_contract_boundaries", timeout_audit)

    res_c = await wf.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime_c,
        current=current_c,
        turn=TurnRequestV2("inner-timeout", current_c.session.revision, "剑匣放哪儿？"),
        ensure_current_binding=lambda _: _binding(),
    )
    assert res_c.diagnostics["safe_delivery_fallback"] is True
    assert res_c.diagnostics["fallback_reason"] == "numeric_v2_actor_player_handoff_unverified"
    assert res_c.diagnostics.get("handoff_contract_audit_timed_out") is True
