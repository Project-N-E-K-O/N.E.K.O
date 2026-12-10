"""Reproduce through real commits, recovery and forks that later offer-preserving dialogue cannot replace the original invitation."""

import json
from copy import deepcopy

import pytest

from services.theater.numeric_v2_actor import _turn_messages
from services.theater.numeric_v2_evaluator import _build_messages
from services.theater.numeric_v2_runtime import NumericV2Engine, NumericV2Runtime, TurnRequestV2
from tests.utils.theater_prompt import pending_transition_text, prompt_payload
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding, _opening


async def _commit(runtime, stored, text, *, offer=False, intent="unclear", narration="", invalidate=False):
    """Use production Runtime latching and persistence so handwritten history cannot omit the state merge behind the failure."""

    outcome = runtime.prepare_turn(stored,
        TurnRequestV2(f"turn_{stored.session.revision + 1}", stored.session.revision, "我先问个细节。"),
        (), transition_intent=intent)
    performance = {"performance": text, "suggested_inputs": ["好，就按这个安排。"]}
    if narration:
        performance["scene_narration"] = narration
    outcome, performance = runtime.engine.finalize_transition_offer_state(
        outcome, performance, new_offer=offer, invalidate_previous_offer=invalidate)
    return await runtime.commit_turn(outcome, performance)


@pytest.mark.asyncio
@pytest.mark.parametrize('invitation', ['我们去长街寻找旧信，好吗？', '我们去轨道站核对星图，好吗？'])
@pytest.mark.parametrize('drift_before_accept', [False, True])
@pytest.mark.parametrize('withdrawn', [False, True])
async def test_accept_cannot_redirect_original_offer_after_metric_drift(
    tmp_path, invitation, drift_before_accept, withdrawn,
):
    from services.theater.numeric_v2_runtime import MetricChangeV2

    story = numeric_v2_story()
    for route in story['nodes'][0]['route_gates']:
        route['conditions']['all'][0]['value'] = 21
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(
        session_id='route_drift', catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, invitation, offer=True)
    if withdrawn:
        current = await _commit(runtime, current, '好，先不去。', intent='reject')
    changes = (MetricChangeV2.from_mapping({
        'metric_id': 'trust', 'delta': 1, 'criterion': '玩家兑现承诺', 'evidence': '好',
    }, runtime.engine.metric_schema),)
    if drift_before_accept:
        outcome = runtime.prepare_turn(current,
            TurnRequestV2('followup', current.session.revision, '好，我再想想。'), changes)
        current = await runtime.commit_turn(outcome, {
            'performance': '你慢慢考虑。', 'suggested_inputs': [],
            'transition_offered': current.session.transition_offered,
        })
    current = await runtime.restore_session(current.session.session_id)
    outcome = runtime.prepare_turn(current,
        TurnRequestV2('accept_old', current.session.revision, '好，就按刚才说的去。'),
        () if drift_before_accept else changes,
        transition_intent='accept', scene_complete=True, natural_ending_ready=True)

    assert outcome.route is None
    assert outcome.session.current_node_id == 'start'
    assert outcome.session.metrics['trust'] == 21
    assert outcome.ledger_event['accepted_offer_route_id'] == 'to_leave'
    assert outcome.ledger_event['transition_offer_invalidated'] is True
    outcome, performance = runtime.engine.finalize_transition_offer_state(outcome,
        {'performance': '安排有变化，先留在这里。', 'suggested_inputs': []}, new_offer=False)
    committed = await runtime.commit_turn(outcome, performance)
    assert await runtime.restore_session(current.session.session_id) == committed
    fork = await runtime.fork_session_for_test(current.session.session_id,
        session_id='drift_fork', through_revision=committed.session.revision)
    assert fork.session.current_node_id == 'start'
    assert fork.ledger_events[-1]['accepted_offer_route_id'] == 'to_leave'

    from services.theater.numeric_v2_store import NumericV2StoreError
    path = tmp_path/'numeric_v2/sessions/route_drift.json'
    data = json.loads(path.read_text(encoding="utf-8"))
    data['ledger_events'][-1].pop('transition_offer_invalidated')
    data['session']['performance_history'][-1].pop('transition_offer_invalidated')
    path.write_text(json.dumps(data))
    with pytest.raises(NumericV2StoreError, match='numeric_ledger_replay_mismatch'):
        await runtime.restore_session('route_drift')


@pytest.mark.asyncio
@pytest.mark.parametrize('invitation', ['我们去长街寻找旧信，好吗？', '我们去轨道站核对星图，好吗？'])
async def test_route_drift_is_cancelled_before_actor_without_extra_calls(tmp_path, monkeypatch, invitation):
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow
    from services.theater.numeric_v2_runtime import MetricChangeV2
    from services.theater.numeric_v2_options import default_options

    story = numeric_v2_story()
    for route in story['nodes'][0]['route_gates']:
        route['conditions']['all'][0]['value'] = 21
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(session_id='drift_workflow', catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, invitation, offer=True)
    calls = []

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((MetricChangeV2.from_mapping({
            'metric_id': 'trust', 'delta': 1, 'criterion': '玩家兑现承诺', 'evidence': '好',
        }, runtime.engine.metric_schema),), False, transition_intent='accept')

    async def generate(self, **kwargs):
        calls.append('actor')
        assert kwargs['outcome'].route is None
        assert kwargs['outcome'].ledger_event['transition_offer_invalidated'] is True
        return {'performance': '（放下手中的东西）安排有变化，我们先留在这里。', 'suggested_inputs': []}

    async def review(self, **kwargs):
        calls.append('review')
        assert not kwargs['route_changed']
        assert kwargs['invalidated_invitation'] is True
        return ev.NumericV2TransitionOfferReview(
            offer_present=False, valid=False, body_violations=(), unsafe_suggestion_indexes=())

    async def options():
        return {**{key: key == 'evaluator' for key in default_options()}, 'review': True}

    monkeypatch.setattr(workflow, 'aload_theater_module_options', options)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    result = await workflow.execute_numeric_v2_turn(config_manager=object(), runtime=runtime,
        current=current, turn=TurnRequestV2('accept', 1, '好，就按刚才说的去。'),
        ensure_current_binding=lambda _: _binding())
    assert calls == ['actor', 'review']
    assert result.stored.session.current_node_id == 'start'
    assert result.performance['suggested_inputs'] == []
    assert result.diagnostics['pending_acceptance_suggestions_preserved'] == 0
    assert await runtime.restore_session('drift_workflow') == result.stored


@pytest.mark.asyncio
@pytest.mark.parametrize("new_offer", [False, True])
async def test_invalid_invitation_is_not_revived_by_followup_restore_or_fork(tmp_path, new_offer):
    """A confirmed invalid invitation establishes a history boundary; a corrected invitation in the same turn can still be accepted or reconsidered."""
    from services.theater.numeric_v2_context import pending_transition_record

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(session_id="invalid_offer", catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, "我们去便利店吧？", offer=True)
    current = await _commit(runtime, current, "刚才说错了。我们去长街找旧信，好吗？" if new_offer else "刚才我说错了，先留在这里。",
                            offer=new_offer, invalidate=True)
    assert current.session.transition_offered is new_offer
    assert current.ledger_events[-1]["transition_offer_invalidated"] is True
    assert current.session.performance_history[-1]["transition_offer_invalidated"] is True
    current = await _commit(runtime, current, "你可以慢慢考虑。")
    if new_offer:
        current = await _commit(runtime, current, "好，先不去。", intent="reject")
    restored = await runtime.restore_session(current.session.session_id)
    forked = await runtime.fork_session_for_test(current.session.session_id, session_id="invalid_offer_fork", through_revision=current.session.revision)
    for stored in (current, restored, forked):
        for events in ((), stored.ledger_events):
            pending = pending_transition_record(stored.session, ledger_events=events, include_withdrawn=True)
            assert (pending is not None) is new_offer
            if pending is not None:
                assert pending["revision"] == 2
                assert "长街" in pending["performance"]
        outcome = runtime.prepare_turn(stored, TurnRequestV2("accept_after_reset", stored.session.revision, "好，就按刚才说的去。"), (), transition_intent="accept")
        assert (outcome.route is not None) is new_offer


@pytest.mark.asyncio
async def test_invitation_invalidation_cannot_be_injected_by_actor(tmp_path):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(session_id="actor_reset", catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, "我们去长街吧？", offer=True)
    outcome = runtime.prepare_turn(current, TurnRequestV2("followup", 1, "远吗？"), ())
    outcome, performance = runtime.engine.finalize_transition_offer_state(outcome,
        {"performance": "不远。", "transition_offer_invalidated": True}, new_offer=False)
    assert outcome.session.transition_offered
    assert "transition_offer_invalidated" not in performance
    outcome, _ = runtime.engine.finalize_transition_offer_state(outcome, {}, new_offer=False, invalidate_previous_offer=True)
    outcome, performance = runtime.engine.finalize_transition_offer_state(outcome, {"performance": "更正后的邀请。"}, new_offer=True)
    assert outcome.session.transition_offered
    assert outcome.ledger_event['transition_offer_invalidated'] is True
    assert performance['transition_offer_invalidated'] is True


@pytest.mark.asyncio
async def test_valid_represented_invitation_refreshes_origin_after_restore_and_fork(tmp_path):
    """Republishing a valid invitation this turn refreshes the reply target; merely retaining old state must not refresh it."""  # noqa: DOCSTRING_CJK

    from services.theater.numeric_v2_context import pending_transition_record

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(
        session_id="refreshed_offer",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    current = await _commit(runtime, current, "我们去长街，好吗？", offer=True)
    current = await _commit(runtime, current, "你可以先想想。", offer=False)
    assert pending_transition_record(current.session, ledger_events=current.ledger_events)["revision"] == 1
    current = await _commit(runtime, current, "还是去长街吧，我来带路。", offer=True)

    restored = await runtime.restore_session(current.session.session_id)
    forked = await runtime.fork_session_for_test(
        current.session.session_id,
        session_id="refreshed_offer_fork",
        through_revision=current.session.revision,
    )

    for stored in (current, restored, forked):
        pending = pending_transition_record(
            stored.session,
            ledger_events=stored.ledger_events,
        )
        assert pending is not None
        assert pending["revision"] == 3
        assert pending["transition_offer_presented"] is True


@pytest.mark.asyncio
async def test_invalidated_invitation_is_shared_before_rewrite_and_review(tmp_path):
    from services.theater.numeric_v2_evaluator import _build_transition_judge_messages

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(session_id="shared_reset", catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, "我们去便利店买热饮吧？", offer=True)
    outcome = runtime.prepare_turn(current, TurnRequestV2("go", 1, "好，走吧。"), ())
    outcome, _ = runtime.engine.finalize_transition_offer_state(outcome, {}, new_offer=False, invalidate_previous_offer=True)
    messages = _turn_messages(runtime.engine, current.session, outcome, "好，走吧。", "温和。", "测试猫娘", "哥哥",
                             retry_hint="请更正邀请。",  recent_ledger_events=current.ledger_events)
    data = prompt_payload(messages[1].content)
    assert "已经撤下的旧邀请原文（历史资料）：我们去便利店买热饮吧？" in data['pacing']
    assert "当前待确认提议原文" not in data['pacing']
    messages = _build_transition_judge_messages(runtime.engine, outcome.session, player_input="好，走吧。",
        actor_performance={"performance": "那就走吧。"}, cancelled_transition=True, invalidated_invitation=True)[0]
    data = prompt_payload(messages[1].content)
    assert "便利店" in json.dumps(data['invalidated_invitation'], ensure_ascii=False)
    assert "不再判断它是否有效" in messages[0].content


@pytest.mark.asyncio
async def test_restore_rejects_invalidation_boundary_missing_from_ledger(tmp_path):
    from services.theater.numeric_v2_store import NumericV2StoreError

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(session_id="tampered_reset", catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, "去便利店吧？", offer=True)
    current = await _commit(runtime, current, "我说错了。", invalidate=True)
    path = tmp_path/'numeric_v2/sessions/tampered_reset.json'
    data = json.loads(path.read_text(encoding="utf-8"))
    data['ledger_events'][-1].pop('transition_offer_invalidated')
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(NumericV2StoreError, match='numeric_ledger_replay_mismatch'):
        await runtime.restore_session('tampered_reset')


@pytest.mark.asyncio
@pytest.mark.parametrize("narrated", [False, True])
async def test_pending_offer_survives_followups_restore_and_fork(tmp_path, narrated):
    """Retain original sources for both narrated and spoken invitations instead of guessing from the latest body."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="pending_origin", catgirl_binding=_binding(), opening_performance=_opening())
    invitation = "我们现在去长街寻找旧信，好吗？"
    stored = await _commit(runtime, stored, "我等你决定。" if narrated else invitation,
        offer=True, narration=invitation if narrated else "")
    original = stored.session.performance_history[-1]
    stored = await _commit(runtime, stored, "街上灯还亮着。")
    stored = await _commit(runtime, stored, "不会很远，你慢慢考虑。")
    assert all(record["transition_offered"] for record in stored.session.performance_history)
    restored = await runtime.restore_session(stored.session.session_id)
    forked = await runtime.fork_session_for_test(stored.session.session_id, session_id="pending_fork", through_revision=3)
    for current in (stored, restored, forked):
        messages = _build_messages(engine, current.session, "好，我们现在去长街。", recent_ledger_events=current.ledger_events)
        payload = prompt_payload(messages[1].content)
        pending = payload["pending_transition"]
        assert invitation in pending_transition_text(payload)
        assert "不会很远" not in pending_transition_text(payload)
        assert pending["suggested_inputs"] == original["suggested_inputs"]
        # Actor must see the same original proposal before and after retries; the ledger itself must not enter performance input.
        outcome = runtime.prepare_turn(current,
            TurnRequestV2("followup", current.session.revision, "我再想一想。"), (), transition_intent="unclear")
        for retry_hint in ("", "请修正未提交的重复正文。"):
            actor_messages = _turn_messages(engine, current.session, outcome, "我再想一想。", "安静克制。", "测试猫娘", "哥哥",
                retry_hint=retry_hint, recent_ledger_events=current.ledger_events)
            actor_data = prompt_payload(actor_messages[1].content)
            assert invitation in actor_data["pacing"]
            assert "ledger_events" not in actor_data
            # Latching proves only prior public disclosure; it cannot turn erroneous wording into a valid arrangement the actor must fulfill.
            assert "只证明此前说过，不证明安排正确" in actor_data["pacing"]
            assert "不为更正补造人物行程或新的阻碍" in actor_data["pacing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("offer_format", ["appended", "embedded", "legacy"])
async def test_long_pending_offer_survives_real_history_packing(tmp_path, monkeypatch, offer_format):
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_options, numeric_v2_workflow as workflow
    from services.theater.numeric_v2_actor_output import _parse_output
    from services.theater.numeric_v2_budget import NUMERIC_V2_ACTOR_BUDGET_PROFILES
    from tests.unit.test_theater_numeric_v2_unified_pacing import story_for

    engine = NumericV2Engine.from_mapping(story_for("西侧档案室"))
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="long-offer", catgirl_binding=_binding(), opening_performance=_opening())
    body = "我先说明登记流程。" + "双方只核对记录表，不改变手上的原件。" * 75
    offer = "我们现在一起去西侧档案室，把蓝色封袋交给管理员，好吗？"
    message = "好，我说的是你刚才提出的那个安排，照原计划走吧。"
    if offer_format == "legacy":
        stored = await _commit(runtime, stored, body + "\n" + offer, offer=True)
    else:
        async def options():
            return {key: key == "evaluator" for key in numeric_v2_options.default_options()}

        async def evaluate(self, **kwargs):
            return ev.NumericV2EvaluationResult((), False)

        async def invoke(self, messages, **kwargs):
            text = body + "\n" + offer + "\n等你决定。" if offer_format == "embedded" else body
            return _parse_output(json.dumps({"performance": text, "transition_offer": offer, "suggested_inputs": []}),
                                 dialogue_policy=kwargs["dialogue_policy"])

        monkeypatch.setattr(numeric_v2_options, "MODEL_REVIEWS_ENABLED", False)
        monkeypatch.setattr(workflow, "aload_theater_module_options", options)
        monkeypatch.setattr(workflow.NumericV2MetricEvaluator, "evaluate", evaluate)
        monkeypatch.setattr(workflow.NumericV2Actor, "_invoke", invoke)
        monkeypatch.setattr(workflow.NumericV2Actor, "_character_profile", lambda self: "温和。")
        result = await workflow.execute_numeric_v2_turn(config_manager=object(), runtime=runtime, current=stored,
            turn=TurnRequestV2("offer", 0, "请先说明。"), ensure_current_binding=lambda _: _binding())
        assert "transition_offer_start" not in result.performance
        stored = await runtime.restore_session("long-offer")
        assert stored.session.performance_history[-1]["transition_offer_start"] == len(body) + 1
        assert stored.session.performance_history[-1]["transition_offer_end"] == len(body) + 1 + len(offer)

    stored = await _commit(runtime, stored, "我先看看眼前的记录。" + "这里只讨论登记记录是否有更正。" * 58)
    profile = NUMERIC_V2_ACTOR_BUDGET_PROFILES[stored.session.actor_budget_profile]
    monkeypatch.setitem(profile, "evaluator_input_max_tokens", 7000)
    engine.nodes["start"]["story_beat"]["narrative_summary"] = "本幕规划" + " 灯" * 900
    diagnostics = {}
    messages = _build_messages(engine, stored.session, message, recent_ledger_events=stored.ledger_events,
                               diagnostics=diagnostics)
    payload = prompt_payload(messages[1].content)
    assert 1 in diagnostics["recent_dropped_revisions"] and diagnostics["final_tokens"] <= 7000
    original = pending_transition_text(payload)
    if offer_format == "legacy":
        assert original.endswith(offer) and "…[省略中段]…" in original
    else:
        assert original == offer
    assert messages[1].content.count(offer) == 1


@pytest.mark.asyncio
async def test_reject_then_new_offer_uses_new_origin_even_when_all_records_are_true(tmp_path):
    """When rejecting an old offer and proposing a new one in one turn, use the Ledger attitude boundary rather than the first continuous true flag."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="replacement_origin", catgirl_binding=_binding(), opening_performance=_opening())
    stored = await _commit(runtime, stored, "我们现在去长街，好吗？", offer=True)
    stored = await _commit(runtime, stored, "那就改为结束今晚的谈话，好吗？", offer=True, intent="reject")
    stored = await _commit(runtime, stored, "你可以慢慢考虑。")
    assert all(record["transition_offered"] for record in stored.session.performance_history)
    payload = prompt_payload(_build_messages(engine, stored.session, '好，那今晚到这里。', recent_ledger_events=stored.ledger_events)[1].content)
    assert "结束今晚的谈话" in pending_transition_text(payload)
    assert "长街" not in pending_transition_text(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("message,expected", [
    ("就按银色汽笛的事情继续。", "unclear"),
    ("我们现在就去长街找旧信。", "accept"),
])
async def test_delayed_acceptance_uses_the_saved_offer_span(tmp_path, message, expected):
    from services.theater.numeric_v2_evaluator import _parse_output

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id="precise_offer", catgirl_binding=_binding(), opening_performance=_opening())
    draft = runtime.prepare_turn(current, TurnRequestV2("offer", 0, "先看看照片。"), ())
    body = "墙上的银色汽笛只是旧照片。"
    offer = "我们现在去长街找旧信，好吗？"
    draft, performance = engine.finalize_transition_offer_state(draft, {
        "performance": body + "\n" + offer, "transition_offer_start": len(body) + 1,
        "suggested_inputs": ["我想再聊聊银色汽笛。"],
    }, new_offer=True)
    current = await runtime.commit_turn(draft, performance)
    current = await _commit(runtime, current, "你慢慢看。")
    current = await runtime.restore_session("precise_offer")
    reply = json.dumps({"scene_complete": True, "metric_changes": {}, "transition_intent": "accept",
        "transition_reply_target": "pending_transition", "exit_matches": True, "exit_comparison": "模型判为同向。"})
    parsed = _parse_output(reply, engine, message, current.session, current.ledger_events)
    assert parsed.transition_intent == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("message,expected", [
    ("（收起草稿）先核对名单吧，看完名单再决定。", "unclear"),
    ("现在开始清点吧。等名单核对完，我们就走。", "unclear"),
    ("等器材收好，我们再去长街。", "accept"),
    ("先收好器材吧，收好再去长街。", "accept"),
    ("好，我们照说好的去长街。", "accept"),
])
async def test_pending_acceptance_preserves_a_new_prerequisite(tmp_path, message, expected):
    from services.theater.numeric_v2_evaluator import _parse_output

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id="first-action", catgirl_binding=_binding(),
                                          opening_performance=_opening())
    current = await _commit(runtime, current, "然后呢？", offer=True,
                            narration="先收好器材，等器材收好我们再去长街找旧信，好吗？")
    reply = json.dumps({"scene_complete": True, "metric_changes": {}, "transition_intent": "accept",
        "transition_reply_target": "pending_transition", "exit_matches": True, "exit_comparison": "模型判为同向。"})
    result = _parse_output(reply, engine, message, current.session, current.ledger_events)
    assert result.transition_intent == expected


@pytest.mark.asyncio
async def test_withdrawn_offer_can_be_explicitly_accepted_without_reinviting(tmp_path):
    """Rejection clears the active offer; explicit later acceptance of the original invitation can advance and replay through cold recovery and forks."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="reconsider", catgirl_binding=_binding(), opening_performance=_opening())
    stored = await _commit(runtime, stored, "我们沿长街寻找旧信，好吗？", offer=True)
    stored = await _commit(runtime, stored, "别急，我再说清楚些。")
    stored = await _commit(runtime, stored, "那就先留在这里。", intent="reject")
    stored = await _commit(runtime, stored, "我听着。")
    assert not stored.session.transition_offered
    data = prompt_payload(_build_messages(engine, stored.session, '我改主意了，就按刚才说的走。', recent_ledger_events=stored.ledger_events)[1].content)
    assert data["pending_transition"]["status"] == "withdrawn"
    assert "沿长街寻找旧信" in pending_transition_text(data)
    assert "我听着" not in pending_transition_text(data)
    # Remain in the act without explicit acceptance; historical invitations alone cannot automatically reactivate an old invitation.
    waiting = runtime.prepare_turn(stored, TurnRequestV2("wait", 4, "再想想。"), (), transition_intent="unclear")
    assert waiting.session.current_node_id == stored.session.current_node_id
    assert not waiting.session.transition_offered
    outcome = runtime.prepare_turn(stored, TurnRequestV2("go", 4, "我改主意了，就按刚才说的走。"), (), transition_intent="accept")
    assert outcome.session.current_node_id != stored.session.current_node_id
    assert outcome.ledger_event["transition_intent"] == "accept"
    # Use formal assembly and commit paths to prove complete replay of the reacceptance turn without new save fields.
    from tests.unit.test_theater_numeric_v2_transition_history import _candidate
    performance = engine.finalize_transition_performance(outcome, _candidate(), target_opening="旧开场。")
    committed = await runtime.commit_turn(outcome, performance)
    assert await runtime.restore_session("reconsider") == committed
    forked = await runtime.fork_session_for_test("reconsider", session_id="reconsider_fork", through_revision=5)
    assert forked.session.current_node_id == committed.session.current_node_id


@pytest.mark.asyncio
async def test_evaluator_parser_keeps_evidenced_accept_of_withdrawn_offer(tmp_path):
    """The parser keeps a verbatim re-acceptance of a withdrawn offer so the Runtime reconsider branch is reachable; vague or misbound accepts stay unclear."""

    from services.theater.numeric_v2_evaluator import _parse_output

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="reconsider_parser", catgirl_binding=_binding(), opening_performance=_opening())
    stored = await _commit(runtime, stored, "我们沿长街寻找旧信，好吗？", offer=True)
    stored = await _commit(runtime, stored, "那就先留在这里。", intent="reject")
    assert not stored.session.transition_offered

    def parse(message, reply_target="pending_transition"):
        payload = {
            "scene_complete": False,
            "metric_changes": {},
            "transition_intent": "accept",
            "exit_matches": True, "exit_comparison": "玩家明确恢复原邀请的相同行动。",
            "transition_reply_target": reply_target,
        }
        return _parse_output(json.dumps(payload, ensure_ascii=False), engine, message,
                             stored.session, tuple(stored.ledger_events)).transition_intent

    explicit = "我改主意了，就沿长街寻找旧信吧。"
    assert parse(explicit) == "accept"
    # As with replies after intervening turns: conservatively stay in the act without a verbatim reference to the original invitation or a model-confirmed binding.
    assert parse("我改主意了，就按刚才说的走。") == "unclear"
    assert parse(explicit, reply_target="latest_interaction") == "unclear"
    outcome = runtime.prepare_turn(stored, TurnRequestV2("go", stored.session.revision, explicit), (),
                                   transition_intent=parse(explicit))
    assert outcome.session.current_node_id != stored.session.current_node_id


@pytest.mark.asyncio
async def test_withdrawn_offer_does_not_cross_a_scene_visit(tmp_path):
    """A departed scene cannot authorize a transition for free input in the new scene."""

    from dataclasses import replace
    from services.theater.numeric_v2_context import pending_transition_record

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id="old_visit", catgirl_binding=_binding(), opening_performance=_opening())
    stored = await _commit(runtime, stored, "我们沿长街走，好吗？", offer=True)
    # Construct an explicit revisit boundary: it cuts off the previous visit, so invitations cannot be extracted from an old true.
    boundary = {"revision": 2, "from_node_id": "elsewhere", "to_node_id": "start", "transition_offered": False}
    revisited = replace(stored.session, transition_offered=False, performance_history=stored.session.performance_history + (boundary,))
    assert pending_transition_record(revisited, include_withdrawn=True) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['safe', 'buttons', 'repair', 'fallback', 'dispute_timeout', 'fast_failure', 'actor_failure'])
async def test_pending_reply_is_reviewed_without_losing_invitation_or_recounting(tmp_path, monkeypatch, mode):
    """Review prose even with an existing invitation; safe questions preserve it and unsafe drafts share the existing correction and commit limits."""
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow
    from services.theater.numeric_v2_actor import NumericV2ActorOutputError
    from services.theater.numeric_v2_runtime import MetricChangeV2

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id='pending_review', catgirl_binding=_binding(), opening_performance=_opening())
    current = await _commit(runtime, current, '我们沿长街寻找旧信，好吗？', offer=True)
    invitations = current.session.performance_history
    evaluations, generations, reviews = [], [], []
    needs_repair = mode in ('repair', 'fallback', 'dispute_timeout', 'actor_failure')

    async def evaluate(self, **kwargs):
        evaluations.append(kwargs)
        return ev.NumericV2EvaluationResult((MetricChangeV2('trust', 2, '玩家兑现承诺', '我先问个细节。'),), False,
            transition_intent='unclear')

    async def generate(self, **kwargs):
        generations.append(kwargs)
        assert kwargs['outcome'].session.current_node_id == current.session.current_node_id
        if len(generations) >= 2 and mode == 'actor_failure':
            raise NumericV2ActorOutputError('test_actor_failure')
        return {'performance': '（点头）先听你说。' if len(generations) == 2 else '（抬眼）你想问什么？',
            'suggested_inputs': ['（点头）先说说路上情况。'], 'transition_offered': False}

    async def review(self, **kwargs):
        reviews.append(kwargs)
        assert not kwargs['route_changed']
        assert not kwargs.get('check_missed_initiation'), '旧邀请存在时不能把追问恢复成主动换幕'
        assert kwargs['session'].performance_history == invitations
        if mode == 'fast_failure' or (mode == 'dispute_timeout' and kwargs.get('dispute_review')):
            raise ev.NumericV2EvaluatorError('test_review_failure')
        bad = needs_repair and (len(generations) == 1 or mode == 'fallback')
        return ev.NumericV2TransitionOfferReview(offer_present=bad, valid=False,
            body_violations=(), unsafe_suggestion_indexes=(0,) if mode == 'buttons' else (),
            failure_reason='当前正文仍在邀请错误去向。' if bad else '')

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    kwargs = dict(config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('followup', current.session.revision, '我先问个细节。'), ensure_current_binding=lambda _: _binding())
    if mode in {'actor_failure', 'fast_failure'}:
        with pytest.raises(NumericV2ActorOutputError):
            await workflow._execute_numeric_v2_turn(**kwargs)
        assert await runtime.restore_session(current.session.session_id) == current
        return
    result = await workflow._execute_numeric_v2_turn(**kwargs)
    assert len(reviews) == (3 if mode == 'fallback' else 2 if needs_repair else 1)
    assert len(evaluations) == 1 and len(generations) == (2 if needs_repair else 1)
    if needs_repair:
        # Revisions still use original input and committed history; the rejected first draft cannot become the actor's continuation base.
        repair = generations[1]
        assert repair['player_input'] == generations[0]['player_input'] == '我先问个细节。'
        assert repair['session'].performance_history == invitations
        assert '（抬眼）你想问什么？' not in repair['retry_hint']
        assert '当前正文仍在邀请错误去向。' in repair['retry_hint']
    assert result.stored.session.revision == current.session.revision + 1
    assert len(result.stored.ledger_events) == len(current.ledger_events) + 1
    assert result.stored.session.metrics['trust'] == current.session.metrics['trust'] + 2
    assert result.stored.session.transition_offered is (mode != 'fallback')
    assert result.stored.session.current_node_id == current.session.current_node_id
    assert result.diagnostics['semantic_review_fallback'] is (mode == 'fallback')
    assert result.diagnostics['transition_judge_degraded'] is (mode == 'fast_failure')
    assert result.diagnostics['dispute_review_degraded'] is False
    assert result.diagnostics['dispute_review_attempts'] == (1 if mode == 'fallback' else 0)
    if mode == 'buttons':
        # The original invitation remains valid, but this entire submitted group was rejected; the acceptance button must not bypass review afterward.
        assert result.performance['suggested_inputs'] == []
    assert await runtime.restore_session(current.session.session_id) == result.stored
    # A fallback response ends the invitation; reviewed safe replies retain it.
    accepted = runtime.prepare_turn(result.stored, TurnRequestV2('accept', result.stored.session.revision, '好，现在出发。'), (),
        transition_intent='accept')
    assert (accepted.session.current_node_id != current.session.current_node_id) is (mode != 'fallback')


@pytest.mark.asyncio
async def test_invalid_fallback_offer_without_prior_invitation_is_not_latched(tmp_path, monkeypatch):
    """Final-draft fallback may commit the body, but a newly proposed destination invalidated by review must not create an acceptable session invitation."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(
        session_id='invalid_fallback_offer', catgirl_binding=_binding(), opening_performance=_opening())
    generations = []

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, transition_intent='unclear')

    async def generate(self, **kwargs):
        generations.append(kwargs)
        return {
            'performance': '我们去错误地点吧？',
            'suggested_inputs': [],
            'transition_offered': True,
        }

    async def review(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(
            offer_present=True,
            valid=False,
            body_violations=(),
            unsafe_suggestion_indexes=(),
            failure_reason='邀请去向与 next_scene_direction 不符。',
        )

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')

    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2('invalid_offer', current.session.revision, '接下来怎么办？'),
        ensure_current_binding=lambda _: _binding(),
    )

    assert len(generations) == 2
    # A wrong future invitation needs its reason and existing next_scene,
    # not an extra copy of the full unplayed bridge and opening.
    assert '邀请去向与 next_scene_direction 不符。' in generations[1]['retry_hint']
    assert '本轮获准转场才可播放的作者桥段' not in generations[1]['retry_hint']
    assert '正式换幕后才成立的下一幕开场' not in generations[1]['retry_hint']
    assert result.diagnostics['semantic_review_fallback'] is True
    assert result.stored.session.transition_offered is False
    assert result.performance['transition_offered'] is False
    assert result.stored.ledger_events[-1]['transition_offered'] is False


@pytest.mark.asyncio
async def test_shared_completion_words_cannot_clear_an_invalid_exit(tmp_path, monkeypatch):
    """Shared words cannot prove matching exits or authority; preserve repair and completion settlement."""
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow
    from services.theater.numeric_v2_options import default_options

    key = 'scene:start:seal_checked'
    story = numeric_v2_story()
    story['fact_contract'] = {'facts': {key: {
        'value_type': 'bool', 'visibility': 'public', 'description': '封条核对已经完成。',
    }}}
    story['nodes'][0]['completion_contract'] = {'all': [{'key': key, 'equals': True}]}
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(
        session_id='shared_words', catgirl_binding=_binding(), opening_performance=_opening())
    before = runtime.store._path(current.session.session_id).read_bytes()
    invitation = '我们去下一库房核对封条吧？'
    narration = '你已核对封条上的编号，结果和登记本一致。'
    generations, reviews = [], []

    async def options():
        return {**{key: key == 'evaluator' for key in default_options()}, 'review': True}

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), True, transition_intent='unclear')

    async def generate(self, **kwargs):
        assert runtime.store._path(current.session.session_id).read_bytes() == before
        generations.append(kwargs)
        return {'performance': '封条已经核对好。' + (invitation if len(generations) == 1 else '我们先留在这里。'),
                'scene_narration': narration, 'suggested_inputs': [], 'transition_offered': len(generations) == 1}

    async def review(self, **kwargs):
        reviews.append(kwargs)
        invalid = invitation in kwargs['actor_performance']['performance']
        return ev.NumericV2TransitionOfferReview(
            offer_present=invalid, valid=False, body_violations=(), unsafe_suggestion_indexes=(),
            offer_quote=invitation if invalid else '', offer_kind='invitation' if invalid else '',
            failure_reason='提议下一库房不是当前获准出口。' if invalid else '',
            fact_candidates=({'key': key, 'value': True, 'evidence_quote': narration},),
        )

    monkeypatch.setattr(workflow, 'aload_theater_module_options', options)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('check_seal', 0, '只核对封条，先不要离开这里。'),
        ensure_current_binding=lambda _: _binding(),
    )
    assert invitation not in result.performance['performance']
    assert len(generations) == len(reviews) == 2
    assert result.diagnostics['semantic_rewrite_attempts'] == 1
    assert result.diagnostics['dispute_review_attempts'] == 0
    assert result.stored.session.current_node_id == 'start'
    assert not result.stored.session.transition_offered
    assert result.stored.session.story_state['facts'][key]['value'] is True
    assert await runtime.restore_session(current.session.session_id) == result.stored


@pytest.mark.asyncio
async def test_fact_candidates_keep_valid_siblings_when_one_candidate_is_stale_or_invalid(tmp_path, monkeypatch):
    """Discard stale candidates and invalid evidence independently, while atomically committing verifiable current-turn facts with the turn."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow

    story = numeric_v2_story()
    story['fact_contract'] = {'facts': {
        'scene:start:old': {
            'value_type': 'bool', 'visibility': 'public', 'description': '旧事实已经成立。'},
        'scene:start:invalid': {
            'value_type': 'bool', 'visibility': 'public', 'description': '这条候选缺少本轮证据。'},
        'scene:start:new': {
            'value_type': 'bool', 'visibility': 'public', 'description': '本轮新事实已经成立。'},
    }}
    story['nodes'][0]['completion_contract'] = {'all': [
        {'key': 'scene:start:old', 'equals': True},
        {'key': 'scene:start:invalid', 'equals': True},
        {'key': 'scene:start:new', 'equals': True},
    ]}
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(
        session_id='fact_candidate_partial_acceptance',
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    setup = runtime.prepare_turn(
        current,
        TurnRequestV2('establish_old_fact', 0, '旧事实已经确认。'),
        (),
        fact_operations=({
            'op': 'set', 'key': 'scene:start:old', 'value': True, 'visibility': 'public'},),
    )
    current = await runtime.commit_turn(
        setup,
        {'performance': '旧事实已经确认。', 'suggested_inputs': [], 'transition_offered': False},
    )

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult(
            (), False, transition_intent='unclear', )

    async def generate(self, **kwargs):
        return {
            'performance': '本轮可核验的新事实已经公开。',
            'suggested_inputs': ['（点头）我记住了。'],
            'transition_offered': False,
            'fact_candidates': [
                {'key': 'scene:start:old', 'value': True, 'evidence_quote': '旧回合的原文不在本轮正文。'},
                {'key': 'scene:start:invalid', 'value': True, 'evidence_quote': '本轮正文中不存在的引文。'},
                {'key': 'scene:start:new', 'value': True, 'evidence_quote': '本轮可核验的新事实已经公开。'},
            ],
        }

    async def review(self, **kwargs):
        # This case checks Runtime's per-item evidence validation for review-confirmed candidates; bypass rejection of unconfirmed Actor candidates is tested separately.
        return ev.NumericV2TransitionOfferReview(False, False, (), (),
            fact_candidates=tuple(kwargs['actor_performance']['fact_candidates']))

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')

    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2('record_new_fact', current.session.revision, '请说明本轮新事实。'),
        ensure_current_binding=lambda _: _binding(),
    )

    facts = result.stored.session.story_state['facts']
    assert facts['scene:start:old']['value'] is True
    assert facts['scene:start:new']['value'] is True
    assert 'scene:start:invalid' not in facts
    assert result.diagnostics['fact_candidates_accepted'] == 1
    assert result.diagnostics['fact_candidates_rejected'] == 1
    assert [operation['key'] for operation in result.stored.ledger_events[-1]['fact_operations']] == [
        'scene:start:new'
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('offer_kind,cleared', [
    ('exit_mention_only', True),
    # Prose alone ('the body merely... did not issue... an invitation') must not clear the flag: absent or other kinds fail closed.
    ('', False),
    ('invitation', False),
])
async def test_narration_location_is_not_rewritten_when_review_denies_its_own_offer(
    tmp_path, monkeypatch, offer_kind, cleared,
):
    """When narration only reveals an exit marker, clear the invitation flag solely by structured offer_kind, without parsing rejection reasons."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(
        session_id='narration_offer_contradiction',
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    quote = '走廊尽头的红灯标识显示“地下信标室·检修入口”。'
    candidate = {
        'performance': '先把伤员安顿好，人家会继续看着门口。',
        'scene_narration': quote,
        'suggested_inputs': ['我先检查伤口。', '那个入口是做什么的？'],
        'transition_offered': False,
    }
    review_result = ev.NumericV2TransitionOfferReview(
        offer_present=True,
        valid=False,
        body_violations=(),
        unsafe_suggestion_indexes=(),
        failure_reason='正文仅公开了信标室入口位置，未发出前往下一地点的明确邀请。',
        offer_quote=quote,
        offer_kind=offer_kind,
    )
    # The same sentence in character dialogue must still go through the original review chain, even if structured codes claim it merely states location.
    assert workflow._review_denies_narration_only_offer(
        {'performance': quote, 'suggested_inputs': []},
        review_result,
    ) is False
    assert workflow._review_denies_narration_only_offer(candidate, review_result) is cleared
    generations = []
    reviews = []

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
            transition_intent='unclear',
        )

    async def generate(self, **kwargs):
        generations.append(kwargs)
        return dict(candidate)

    async def review(self, **kwargs):
        reviews.append(kwargs)
        return review_result

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')

    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2('narration_location', 0, '我先检查伤员。'),
        ensure_current_binding=lambda _: _binding(),
    )

    if not cleared:
        # Without structured codes, retain invitation evaluation: invalid invitations still enter revision, and explanatory wording cannot bypass it.
        assert result.diagnostics['narration_offer_flags_cleared'] == 0
        assert result.diagnostics['semantic_rewrite_attempts'] == 1
        assert len(generations) == 2
        return
    assert len(generations) == 1
    assert len(reviews) == 1
    assert result.diagnostics['narration_offer_flags_cleared'] == 1
    assert result.diagnostics['semantic_rewrite_attempts'] == 0
    assert result.diagnostics['transition_offer_retries'] == 0
    assert result.stored.session.transition_offered is False
    assert result.performance['scene_narration'] == quote


@pytest.mark.asyncio
@pytest.mark.parametrize('destination', ['长街继续调查', '轨道站核对星图'])
@pytest.mark.parametrize('known', [False, True])
@pytest.mark.parametrize('reject_fallback', [False, True, 'service_error'])
@pytest.mark.parametrize('message,departed', [
    ('接下来怎么办？', False),
    ('（点头致意，转身推门离开）谢谢，明天见。', True),
    ('（背起书包走向门口）嗯，明天见。', True),
    ('（提起工具箱走向门口）嗯，下次见。', True),
    ('（走向门口，又折回柜台）先不走了。', False),
    ('（走向门口，又折回控制台）先不走了。', False),
])
async def test_completed_scene_uses_author_fallback_when_safe_actor_reply_has_no_offer(
    tmp_path, monkeypatch, destination, known, message, departed, reject_fallback,
):
    """Review author-fallback concatenation before accepting it; technical failures roll back, while body rejection retains the original draft."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow

    story = numeric_v2_story(player_address_known=known)
    story['fact_contract'] = {
        'facts': {
            'scene:start:done': {
                'value_type': 'bool',
                'visibility': 'public',
                'description': '当前幕的核心结果已经成立。',
            },
        },
    }
    story['nodes'][0]['completion_contract'] = {
        'all': [{'key': 'scene:start:done', 'equals': True}],
    }
    fallback_offer = f'林舟，要现在和小岚一起去{destination}吗？'
    projected_offer = f'{_binding()["player_address"] if known else "你"}，要现在和Lan一起去{destination}吗？'
    story['nodes'][0]['route_gates'][1]['transition_contract']['fallback_offer'] = fallback_offer
    story['nodes'][0]['route_gates'][1]['transition_contract']['accept_input'] = '（看向小岚）好，现在过去。'
    middle = story['nodes'][2]
    middle['type'] = 'scene'
    middle.pop('terminal')
    middle.pop('ending_id')
    middle['min_turns'] = 1
    middle['route_gates'] = [{
        'id': 'middle_to_leave',
        'target_node_id': 'ending_after_middle',
        'priority': 100,
        'conditions': {'all': []},
        'transition_contract': deepcopy(
            story['nodes'][0]['route_gates'][1]['transition_contract']
        ),
    }]
    middle['route_gates'][0]['transition_contract'].pop('fallback_offer')
    story['nodes'].append({
        'id': 'ending_after_middle',
        'type': 'ending',
        'chapter': '离开',
        'story_beat': deepcopy(middle['story_beat']),
        'route_gates': [],
        'terminal': True,
        'ending_id': 'leave',
    })
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(
        session_id='completion_fallback_offer',
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    setup = runtime.prepare_turn(
        current,
        TurnRequestV2('complete_scene', 0, '眼前的问题已经解决。'),
        (),
        fact_operations=({
            'op': 'set',
            'key': 'scene:start:done',
            'value': True,
            'visibility': 'public',
        },),
    )
    current = await runtime.commit_turn(
        setup,
        {'performance': '眼前的问题已经解决。', 'suggested_inputs': [], 'transition_offered': False},
    )
    generations = []
    reviews = []

    async def evaluate(self, **kwargs):
        dep_state = (
            'left_scene' if departed and '离开' in message
            else 'approaching_exit' if departed
            else 'none'
        )
        return ev.NumericV2EvaluationResult(
            (), False, transition_intent='unclear',
            player_departure_state=dep_state,
            departure_attempt_quote=message if departed else '',
        )

    async def generate(self, **kwargs):
        generations.append(kwargs)
        # Simulate the real example: Actor claims an invitation was issued, but the body only concludes the current act.
        return {
            'performance': '（收回工具）这边总算处理完了。',
            'suggested_inputs': ['（擦去汗水）接下来呢？'],
            'transition_offered': True,
        }

    async def review(self, **kwargs):
        reviews.append(kwargs)
        if projected_offer in kwargs['actor_performance']['performance']:
            if reject_fallback == 'service_error':
                raise ev.NumericV2EvaluatorError('numeric_v2_transition_review_failed')
            return ev.NumericV2TransitionOfferReview(
                offer_present=True, valid=not reject_fallback,
                body_violations=(), unsafe_suggestion_indexes=(), offer_quote=projected_offer,
                approved_suggestion_texts=tuple(kwargs['actor_performance'].get('suggested_inputs') or []),
            )
        return ev.NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            body_violations=(),
            unsafe_suggestion_indexes=(),
            approved_suggestion_texts=tuple(kwargs['actor_performance'].get('suggested_inputs') or []),
        )

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')

    if reject_fallback == 'service_error' and not departed:
        path = runtime.store._path(current.session.session_id)
        previous_bytes = path.read_bytes()
        with pytest.raises(workflow.NumericV2ActorOutputError):
            await workflow._execute_numeric_v2_turn(
                config_manager=object(), runtime=runtime, current=current,
                turn=TurnRequestV2('ask_next', current.session.revision, message),
                ensure_current_binding=lambda _: _binding(),
            )
        assert len(generations) == 1 and len(reviews) == 2
        assert path.read_bytes() == previous_bytes
        assert await runtime.restore_session(current.session.session_id) == current
        return
    result = await workflow._execute_numeric_v2_turn(
        config_manager=object(),
        runtime=runtime,
        current=current,
        turn=TurnRequestV2('ask_next', current.session.revision, message),
        ensure_current_binding=lambda _: _binding(),
    )

    assert len(generations) == 1
    assert len(reviews) == (1 if departed else 2)
    if departed:
        assert result.diagnostics['completion_fallback_offer_applied'] == 0
        assert projected_offer not in result.performance['performance']
        assert result.performance['transition_offered'] is False
        assert result.stored.session.transition_offered is False
        return
    if reject_fallback:
        assert result.diagnostics['completion_fallback_offer_applied'] == 0
        assert result.diagnostics['completion_fallback_offer_skipped'] == 1
        assert projected_offer not in result.performance['performance']
        assert result.performance['transition_offered'] is False
        assert result.stored.session.transition_offered is False
        return
    assert result.diagnostics['completion_fallback_offer_applied'] == 1
    assert result.diagnostics['phantom_transition_flags_cleared'] == 1
    assert result.performance['performance'].endswith(projected_offer)
    assert result.performance['suggested_inputs'][0] == '（看向Lan）好，现在过去。'
    assert runtime.engine.nodes['start']['route_gates'][1]['transition_contract']['fallback_offer'] == fallback_offer
    assert result.performance['transition_offered'] is True
    assert result.stored.session.transition_offered is True
    restored = await NumericV2Runtime(runtime.engine, tmp_path).restore_session(current.session.session_id)
    assert restored.session.performance_history[-1]['performance'].endswith(projected_offer)
    accepted = runtime.prepare_turn(
        result.stored,
        TurnRequestV2('accept_fallback', result.stored.session.revision, '好，现在过去。'),
        (),
        transition_intent='accept',
    )
    assert accepted.session.current_node_id == 'ending_leave'


@pytest.mark.asyncio
@pytest.mark.parametrize('intent', ['reject', 'unclear'])
async def test_rejected_offer_does_not_put_old_acceptance_button_first(tmp_path, monkeypatch, intent):
    """Only an offer Runtime still keeps pending may pin its original acceptance button first."""
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow

    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(numeric_v2_story()), tmp_path)
    current = await runtime.start_session(session_id=f'reject_button_{intent}', catgirl_binding=_binding(),
                                          opening_performance=_opening())
    current = await _commit(runtime, current, '我们沿长街寻找旧信，好吗？', offer=True)
    acceptance = current.session.performance_history[-1]['suggested_inputs'][0]

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, transition_intent=intent)

    async def generate(self, **kwargs):
        return {'performance': '（点头）那就先不去。', 'suggested_inputs': ['我们再聊聊花店。', '（环顾四周）这里变了好多。'],
                'transition_offered': False}

    async def review(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(False, False, (), (),
            approved_suggestion_texts=tuple(kwargs['actor_performance'].get('suggested_inputs') or []))

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('decline', current.session.revision, '先不去了。'), ensure_current_binding=lambda _: _binding())
    suggestions = result.performance['suggested_inputs']
    if intent == 'reject':
        assert result.stored.session.transition_offered is False
        assert acceptance not in suggestions
        assert result.diagnostics['pending_acceptance_suggestions_preserved'] == 0
    else:
        # A follow-up that leaves the offer pending still keeps its acceptance entry first.
        assert result.stored.session.transition_offered is True
        assert suggestions[0] == acceptance


@pytest.mark.asyncio
@pytest.mark.parametrize('dispute_verdict', ['invalid_invitation', 'body_only'])
async def test_author_fallback_invitation_follows_review_on_fast_and_dispute_paths(tmp_path, monkeypatch, dispute_verdict):
    """An explicit invalid verdict withdraws even the author's fallback invitation; body-only errors keep the accept.

    The dispute verdict replaces the fast one through the same handling, so both paths agree.
    """
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow
    from tests.unit.test_theater_numeric_v2_transition_history import _candidate

    fallback_offer = '要现在和我一起去长街找旧信吗？'
    story = numeric_v2_story()
    story['nodes'][0]['route_gates'][1]['transition_contract']['fallback_offer'] = fallback_offer
    engine = NumericV2Engine.from_mapping(story)
    runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id='fallback_dispute', catgirl_binding=_binding(),
                                          opening_performance=_opening())
    current = await _commit(runtime, current, fallback_offer, offer=True)
    reviews = []

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, transition_intent='accept')

    async def generate(self, **kwargs):
        outcome = kwargs['outcome']
        if outcome.ledger_event['from_node_id'] != outcome.ledger_event['to_node_id']:
            return engine.finalize_transition_performance(outcome, _candidate(), target_opening='雨停了。')
        return {'performance': '（点头）那我们先留在这里。', 'suggested_inputs': [], 'transition_offered': False}

    async def review(self, **kwargs):
        reviews.append(kwargs)
        if not kwargs['route_changed']:
            return ev.NumericV2TransitionOfferReview(False, False, (), ())
        transition_calls = sum(bool(call['route_changed']) for call in reviews)
        if transition_calls == 1 or dispute_verdict == 'invalid_invitation':
            # The fast verdict (and, here, the independent dispute) calls the invitation itself wrong.
            return ev.NumericV2TransitionOfferReview(
                False, False, ('player_action',), (), '邀请与作者实际出口不符。',
                acceptance_authorized=False, pending_invitation_invalid=True)
        if transition_calls == 2:
            # The dispute keeps the valid acceptance and only rejects the target-segment body.
            return ev.NumericV2TransitionOfferReview(
                False, False, ('scene_boundary',), (), '目标段仍在旧场景。',
                acceptance_authorized=True, pending_invitation_invalid=False)
        return ev.NumericV2TransitionOfferReview(
            False, False, (), (), acceptance_authorized=True, pending_invitation_invalid=False)

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('accept_turn', current.session.revision, '好，现在过去。'),
        ensure_current_binding=lambda _: _binding())
    transition_reviews = [bool(call.get('dispute_review')) for call in reviews if call['route_changed']]
    if dispute_verdict == 'invalid_invitation':
        assert transition_reviews == [False, True]
        assert result.diagnostics['transition_cancellations'] == 1
        # No author exemption: the explicitly invalid invitation is withdrawn with the accept.
        assert result.stored.ledger_events[-1]['transition_offer_invalidated'] is True
        assert result.stored.session.transition_offered is False
        assert result.stored.session.current_node_id == 'start'
    else:
        # The dispute verdict replaces the fast one; the body-only error keeps the accept and rewrites.
        assert transition_reviews == [False, True, False]
        assert result.diagnostics['transition_cancellations'] == 0
        assert result.diagnostics['semantic_rewrite_attempts'] == 1
        assert 'transition_offer_invalidated' not in result.stored.ledger_events[-1]
        assert result.stored.session.current_node_id == 'ending_leave'


@pytest.mark.asyncio
@pytest.mark.parametrize('policy,fallback_offer', [
    # A mute scene cannot take a spoken author invitation.
    ('forbidden', '要现在和我一起去长街继续调查吗？'),
    # An unbalanced action bracket can never parse as a mixed performance.
    ('required', '（指向长街要现在一起去吗？'),
])
async def test_author_fallback_offer_is_skipped_when_it_breaks_the_performance_contract(
        tmp_path, monkeypatch, policy, fallback_offer):
    """Appending the author fallback must not produce a draft commit_turn rejects on every later turn."""
    from services.theater import numeric_v2_evaluator as ev, numeric_v2_workflow as workflow
    from tests.unit.test_theater_numeric_v2_prompt_permissions import _contract

    story = numeric_v2_story()
    story['fact_contract'] = {'facts': {'scene:start:done': {
        'value_type': 'bool', 'visibility': 'public', 'description': '当前幕的核心结果已经成立。'}}}
    story['nodes'][0]['completion_contract'] = {'all': [{'key': 'scene:start:done', 'equals': True}]}
    story['nodes'][0]['story_beat']['acting_contract'] = _contract(policy)
    story['nodes'][0]['route_gates'][1]['transition_contract']['fallback_offer'] = fallback_offer
    middle = story['nodes'][2]
    middle.update(type='scene', min_turns=1)
    middle.pop('terminal')
    middle.pop('ending_id')
    middle['route_gates'] = [{
        'id': 'middle_to_leave', 'target_node_id': 'ending_after_middle', 'priority': 100,
        'conditions': {'all': []},
        'transition_contract': deepcopy(story['nodes'][0]['route_gates'][0]['transition_contract']),
    }]
    story['nodes'].append({'id': 'ending_after_middle', 'type': 'ending', 'chapter': '离开',
                           'story_beat': deepcopy(middle['story_beat']), 'route_gates': [],
                           'terminal': True, 'ending_id': 'leave'})
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    current = await runtime.start_session(session_id=f'fallback_policy_{policy}', catgirl_binding=_binding(),
                                          opening_performance={'performance': '（抬眼看你）', 'suggested_inputs': []})
    setup = runtime.prepare_turn(current, TurnRequestV2('complete_scene', 0, '眼前的问题已经解决。'), (),
        fact_operations=({'op': 'set', 'key': 'scene:start:done', 'value': True, 'visibility': 'public'},))
    setup_text = '（点头）' if policy == 'forbidden' else '（点头）解决了。'
    current = await runtime.commit_turn(setup, {'performance': setup_text, 'suggested_inputs': [], 'transition_offered': False})
    draft = '（收回工具，轻轻点头）' if policy == 'forbidden' else '（收回工具）这边总算处理完了。'

    async def evaluate(self, **kwargs):
        return ev.NumericV2EvaluationResult((), False, transition_intent='unclear')

    async def generate(self, **kwargs):
        return {'performance': draft, 'suggested_inputs': ['（擦去汗水）接下来呢？'], 'transition_offered': False}

    async def review(self, **kwargs):
        return ev.NumericV2TransitionOfferReview(False, False, (), ())

    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda self: '温和。')
    result = await workflow.execute_numeric_v2_turn(
        config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('ask_next', current.session.revision, '接下来怎么办？'),
        ensure_current_binding=lambda _: _binding())
    assert result.diagnostics['completion_fallback_offer_applied'] == 0
    assert result.diagnostics['completion_fallback_offer_skipped'] == 1
    assert result.performance['performance'] == draft
    assert result.stored.session.transition_offered is False
    assert await runtime.restore_session(current.session.session_id) == result.stored
