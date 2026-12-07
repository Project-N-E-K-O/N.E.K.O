"""Keep API output constraints aligned with the existing theater contracts."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from services.theater import numeric_v2_actor as actor
from services.theater import numeric_v2_evaluator as evaluator
from services.theater.numeric_v2_actor_output import _parse_output
from services.theater.numeric_v2_performance import content_blocks
from services.theater.numeric_v2_structured_output import (
    actor_output_schema, contract_output_schema, review_output_schema, response_format_for,
)
from services.theater.numeric_v2_trace import text_trace_scope
from services.theater.numeric_v2_usage import numeric_v2_usage_scope
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from services.theater.numeric_v2_runtime import NumericV2Engine, TurnRequestV2
from utils.llm_client import HumanMessage, SystemMessage


CONFIG = {'model': 'qwen3.8-flash', 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
          'provider_type': 'openai_compatible', 'api_protocol': 'qwen'}


# Decided by the slot's request dialect (the chosen provider, or a custom slot's
# protocol), not by the address.
@pytest.mark.parametrize('changes,enabled', [
    ({}, True),
    ({'model': 'qwen3.8-max'}, True),
    ({'model': 'qwen3.8-omni-flash'}, True),
    ({'model': 'qwen3.8-flash-2026-09-01'}, True),
    ({'api_protocol': 'qwen_intl'}, True),
    ({'api_protocol': 'bailian_token_plan'}, True),
    ({'api_protocol': 'qwen', 'base_url': 'https://trial.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'}, True),
    # The custom dashscope protocol also covers relays and the Coding Plan host: never.
    ({'api_protocol': 'dashscope', 'base_url': 'https://trial.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'}, False),
    ({'model': 'qwen3.5-flash'}, False),
    ({'model': 'gpt-test'}, False),
    ({'api_protocol': 'bailian_coding_plan'}, False),
    ({'api_protocol': 'deepseek'}, False),
    ({'api_protocol': ''}, False),
    ({'api_protocol': 'chat_template'}, False),
    ({'api_protocol': None, 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1/'}, False),
    ({'provider_type': 'anthropic'}, False),
])
def test_only_supported_provider_and_model_get_schema(changes, enabled):
    result = response_format_for({**CONFIG, **changes}, 'actor', actor_output_schema())
    assert bool(result) is enabled
    if enabled:
        assert result['type'] == 'json_schema'
        assert result['json_schema']['strict'] is True


ACTOR_CASES = [
    ({}, {'performance': '我只知道记录里的内容。', 'transition_offer': '', 'suggested_inputs': ['（点头）', '（保持沉默）']}),
    ({'opening_required': True}, {'scene_narration': '灯光亮起。', 'performance': '准备好了。', 'suggested_inputs': ['（点头）', '（保持沉默）'], 'transition_offered': False}),
    ({'transition_required': True}, {'source_scene_narration': '', 'source_performance': '好。', 'target_performance': '到了。', 'bridge_scene_narration': '门打开了。', 'target_scene_narration': '走廊亮着灯。', 'suggested_inputs': []}),
    ({'suggestions_only': True}, {'suggested_inputs': ['（点头）', '（保持沉默）']}),
    ({'transition_suggestions_only': True}, {'accept_input': '（点头）好，我们过去。', 'alternative_inputs': ['（摇头）先留在这里。']}),
    ({'fact_candidates_expected': True}, {'performance': '灯亮了。', 'transition_offer': '', 'suggested_inputs': [], 'fact_candidates': [{'key': 'ready', 'value': True, 'evidence_quote': '灯亮了'}]}),
]


@pytest.mark.parametrize('flags,fields', [
    ({}, ['scene_update', 'performance', 'transition_offer', 'suggested_inputs']),
    ({'fact_candidates_expected': True}, ['scene_update', 'performance', 'transition_offer',
                                        'suggested_inputs', 'fact_candidates']),
    ({'opening_required': True}, ['scene_narration', 'performance', 'suggested_inputs', 'transition_offered']),
    ({'transition_required': True}, ['source_scene_narration', 'source_performance',
                                  'bridge_scene_narration', 'target_scene_narration',
                                  'target_performance', 'suggested_inputs']),
])
def test_actor_schema_generates_text_in_playback_order(flags, fields):
    schema = actor_output_schema(**flags)

    assert list(schema['properties']) == fields
    assert schema['required'] == [field for field in fields if field != 'scene_update']


@pytest.mark.parametrize('scene_first', [False, True])
def test_ordinary_scene_first_generation_preserves_parser_and_playback(scene_first):
    payload = {'performance': '（收起文书）那就按规矩办。', 'suggested_inputs': [],
               'transition_offer': '', 'scene_update': '管事答道：“登记已经完成。”',
               'fact_candidates': []}
    if scene_first:
        payload = {'scene_update': payload['scene_update'], **payload}
    Draft202012Validator(actor_output_schema(fact_candidates_expected=True)).validate(payload)

    parsed = _parse_output(json.dumps(payload, ensure_ascii=False), fact_candidates_expected=True)

    assert parsed['fact_candidates'] == []
    assert parsed['suggested_inputs'] == []
    assert parsed['transition_offered'] is False
    assert content_blocks(parsed) == [
        {'type': 'narration', 'text': '管事答道：“登记已经完成。”'},
        {'type': 'action', 'text': '收起文书'},
        {'type': 'dialogue', 'speaker_id': 'active_catgirl', 'text': '那就按规矩办。'},
    ]


@pytest.mark.parametrize('playback_order', [False, True])
def test_transition_generation_order_preserves_existing_fields(playback_order):
    payload = {'source_scene_narration': '管事点头放行。', 'source_performance': '好，我们走。',
               'target_performance': '天晴了。', 'bridge_scene_narration': '两人走到门口。',
               'target_scene_narration': '门外雪已经停了。', 'suggested_inputs': []}
    expected = _parse_output(json.dumps(payload, ensure_ascii=False), transition_required=True)
    if playback_order:
        fields = ['source_scene_narration', 'source_performance', 'bridge_scene_narration',
                  'target_scene_narration', 'target_performance', 'suggested_inputs']
        payload = {field: payload[field] for field in fields}
    Draft202012Validator(actor_output_schema(transition_required=True)).validate(payload)

    assert _parse_output(json.dumps(payload, ensure_ascii=False), transition_required=True) == expected


@pytest.mark.parametrize('flags,payload', ACTOR_CASES)
@pytest.mark.parametrize('trace_enabled', [False, True])
@pytest.mark.asyncio
async def test_actor_schema_reaches_single_call_and_preserves_usage(monkeypatch, tmp_path, flags, payload, trace_enabled):
    seen, factories = [], []
    if trace_enabled:
        monkeypatch.setenv('NEKO_THEATER_TRACE_DIR', str(tmp_path))
    else:
        monkeypatch.delenv('NEKO_THEATER_TRACE_DIR', raising=False)

    class Client:
        model = CONFIG['model']
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages, **kwargs):
            seen.append((messages, kwargs))
            Draft202012Validator(kwargs['response_format']['json_schema']['schema']).validate(payload)
            return SimpleNamespace(content=json.dumps(payload), response_metadata={'token_usage': {'prompt_tokens': 12, 'completion_tokens': 7}})

    async def config(_): return CONFIG
    async def factory(*args, **kwargs):
        factories.append(kwargs)
        return Client()
    monkeypatch.setattr(actor, '_model_config', config)
    monkeypatch.setattr(actor, 'create_chat_llm_async', factory)
    messages = [SystemMessage(content='只输出JSON。'), HumanMessage(content='继续。')]
    instance = actor.NumericV2Actor(object())
    with numeric_v2_usage_scope() as usage, text_trace_scope('schema'):
        result = await instance._invoke(messages, **flags)
    assert result is not None and instance.provider_call_count == len(seen) == len(factories) == 1
    assert seen[0][0] is messages
    assert 'narrative_events' not in seen[0][1]['response_format']['json_schema']['schema']['properties']
    assert factories[0]['max_retries'] == 0
    assert usage[0]['input_tokens'] == 12 and usage[0]['output_tokens'] == 7
    if trace_enabled:
        rows = [json.loads(line) for path in tmp_path.glob('*.jsonl') for line in path.read_text(encoding='utf-8').splitlines()]
        request = next(row['data'] for row in rows if row['event'] == 'model.request')
        assert request['response_format'] == seen[0][1]['response_format']


def test_schema_rejects_wrong_fields_types_and_keeps_existing_optional_contract():
    schema = actor_output_schema()
    validator = Draft202012Validator(schema)
    valid = ACTOR_CASES[0][1]
    assert validator.is_valid(valid)
    assert validator.is_valid({**valid, 'scene_update': '灯亮了。'})
    assert not validator.is_valid({**valid, 'transition_offer': False})
    assert not validator.is_valid({**valid, 'transition_offered': True})
    assert not validator.is_valid({**valid, 'scene_update': None})
    assert not validator.is_valid({**valid, 'segments': []})
    assert not validator.is_valid({**valid, 'narrative_events': []})
    assert not validator.is_valid({key: value for key, value in valid.items() if key != 'performance'})
    facts = actor_output_schema(fact_candidates_expected=True)
    for value in (True, 3, 'on'):
        assert Draft202012Validator(facts).is_valid({**valid, 'fact_candidates': [{'key': 'state', 'value': value, 'evidence_quote': '原文'}]})
    assert not Draft202012Validator(facts).is_valid({**valid, 'fact_candidates': [{'key': 'state', 'value': {}, 'evidence_quote': '原文'}]})


def test_reinvitation_only_schema_does_not_request_story_state_updates():
    # 控制请求不能因节点声明了完成事实，就重新取得普通演出的状态写入输出面。
    schema = actor_output_schema(reinvitation_only=True, fact_candidates_expected=True)
    valid = {'performance': '我们现在去下一处看看吗？', 'transition_offered': True}
    validator = Draft202012Validator(schema)
    assert validator.is_valid(valid)
    assert set(schema['required']) == set(valid)
    for field, value in [('scene_update', '门已经打开。'), ('scene_narration', '人已到场。'),
                         ('fact_candidates', []), ('narrative_events', []),
                         ('suggested_inputs', ['好，现在去。']), ('suggested_inputs', [])]:
        assert not validator.is_valid({**valid, field: value})
        with pytest.raises(actor.NumericV2ActorOutputError, match='fields_invalid'):
            _parse_output(json.dumps({**valid, field: value}), reinvitation_only=True)
    assert _parse_output(json.dumps(valid), reinvitation_only=True) == {
        **valid, 'suggested_inputs': [],
    }
    for invalid in ({'performance': valid['performance']},
                    {'transition_offered': True}, {**valid, 'transition_offered': 'true'}):
        assert not validator.is_valid(invalid)
        with pytest.raises(actor.NumericV2ActorOutputError):
            _parse_output(json.dumps(invalid), reinvitation_only=True)
    # 普通演出仍可记录本轮新结果；不能把控制限制施加到所有调用。
    assert Draft202012Validator(actor_output_schema(fact_candidates_expected=True)).is_valid(
        {'performance': '门开了。', 'transition_offer': valid['performance'],
         'suggested_inputs': ['好，现在去。'], 'scene_update': '门已经打开。', 'fact_candidates': []})














@pytest.mark.parametrize('formal,confirmed', [(False, False), (True, False), (True, True)])
def test_review_schema_keeps_authorization_separate_from_body(formal, confirmed):
    schema = review_output_schema(formal=formal, transition_intent='accept' if formal else '', confirmed_acceptance=confirmed)
    properties = schema['properties']
    assert ('delivery_matches_route' in properties) is formal
    assert ('pending_invitation_invalid' in properties) is formal
    assert ('acceptance_authorized' in properties) is (formal and not confirmed)
    assert ('offer_quote' in properties) is (not formal)
    payload = {'offer_present': False, 'valid': False, 'body_violations': [], 'unsafe_suggestion_indexes': [], 'failure_reason': ''}
    if formal:
        payload.update(delivery_matches_route=True, pending_invitation_invalid=False)
        if not confirmed:
            payload['acceptance_authorized'] = True
    else:
        payload['offer_quote'] = ''
        payload['player_action_kind'] = ''
        payload['offer_kind'] = ''
        assert not Draft202012Validator(schema).is_valid({**payload, 'offer_kind': 'unknown_kind'})
    assert ('offer_kind' in properties) is (not formal)
    Draft202012Validator(schema).validate(payload)
    evaluator._parse_transition_judge_output(json.dumps(payload), acceptance_review=formal, transition_delivery_review=formal)
    assert not Draft202012Validator(schema).is_valid({**payload, 'body_violations': ['unknown_code']})


@pytest.mark.parametrize('dispute', [False, True])
@pytest.mark.asyncio
async def test_review_attaches_schema_without_touching_evaluator_model_parameters(monkeypatch, dispute):
    seen = []
    payload = {'offer_present': False, 'offer_quote': '', 'valid': False, 'body_violations': [], 'unsafe_suggestion_indexes': [], 'failure_reason': '', 'player_action_kind': '', 'offer_kind': '', 'offer_failure_code': ''}
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages, **kwargs):
            seen.append(kwargs)
            Draft202012Validator(kwargs['response_format']['json_schema']['schema']).validate(payload)
            return SimpleNamespace(content=json.dumps(payload), response_metadata={})
    async def config(_): return CONFIG
    async def factory(*args, **kwargs):
        assert kwargs['max_retries'] == 0
        assert kwargs['max_completion_tokens'] == (evaluator.NUMERIC_V2_DISPUTE_JUDGE_MAX_OUTPUT_TOKENS if dispute else 320)
        assert kwargs.get('extra_body') == ({'enable_thinking': True, 'thinking_budget': 512} if dispute else None)
        return Client()
    monkeypatch.setattr(evaluator, '_model_config', config)
    monkeypatch.setattr(evaluator, 'create_chat_llm_async', factory)
    monkeypatch.setattr(evaluator, 'focus_extra_body', lambda *_: {'enable_thinking': True, 'thinking_budget': 512})
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(session_id='schema', catgirl_binding={'catgirl_name': '猫娘'}, opening_performance={'performance': '你好。'})
    result = await evaluator.NumericV2MetricEvaluator(object()).validate_transition_offer(engine=engine, session=session, message='继续。', actor_performance={'performance': '我等你。', 'suggested_inputs': []}, dispute_review=dispute)
    assert result.body_violations == () and len(seen) == 1


@pytest.mark.parametrize('scenario', [
    'scene_update', 'missed', 'facts', 'fixed', 'formal_initiate', 'formal_accept', 'formal_confirmed',
])
@pytest.mark.asyncio
async def test_review_schema_matches_real_prompt_branches(monkeypatch, scenario):
    from tests.unit.test_theater_numeric_v2_fact_review import _context
    from tests.unit.test_theater_numeric_v2_fixed_content_repair import _engine, _candidate
    engine, session, claims = _context()
    if scenario not in ('facts', 'formal_initiate', 'formal_accept', 'formal_confirmed'):
        engine = _engine() if scenario == 'fixed' else NumericV2Engine.from_mapping(numeric_v2_story())
        session = engine.create_session(session_id=scenario, catgirl_binding={'catgirl_name': '猫娘'}, opening_performance={'performance': '你好。'})
    candidate = _candidate() if scenario == 'fixed' else {'performance': '灯亮了。', 'suggested_inputs': []}
    if scenario == 'scene_update':
        candidate['scene_narration'] = '灯亮了。'
    options = {}
    if scenario == 'facts':
        options['evaluator_fact_claims'] = claims
    if scenario == 'missed':
        options['check_missed_initiation'] = True
    if scenario.startswith('formal_'):
        outcome = engine.resolve_turn(session, TurnRequestV2('one', 0, '带路吧。'), (), transition_intent='initiate')
        if scenario != 'formal_initiate':
            outcome = replace(outcome, ledger_event={**outcome.ledger_event, 'transition_intent': 'accept'})
        options.update(transition_outcome=outcome, route_changed=True, confirmed_acceptance=scenario == 'formal_confirmed')
    calls = []
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages, **kwargs):
            calls.append(kwargs)
            system = messages[0].content
            example, _ = json.JSONDecoder().raw_decode(system[system.index('{'):])
            schema = kwargs['response_format']['json_schema']['schema']
            assert set(schema['properties']) == set(example)
            assert set(schema['required']) == set(example)
            Draft202012Validator(schema).validate(example)
            return SimpleNamespace(content=json.dumps(example), response_metadata={})
    async def config(_): return CONFIG
    async def factory(*args, **kwargs): return Client()
    monkeypatch.setattr(evaluator, '_model_config', config)
    monkeypatch.setattr(evaluator, 'create_chat_llm_async', factory)
    await evaluator.NumericV2MetricEvaluator(object()).validate_transition_offer(
        engine=engine, session=session, message='我按下开关。', actor_performance=candidate, **options)
    assert len(calls) == (2 if scenario.startswith('formal_') or scenario in {'scene_update', 'fixed'} else 1)


def test_contract_schema_matches_existing_prompt_and_parser():
    messages = evaluator._build_contract_check_messages(required=['不得移走物品。'], candidate_text='物品仍在桌上。', player_input='继续。')
    system = messages[0].content
    example, _ = json.JSONDecoder().raw_decode(system[system.index('{'):])
    schema = contract_output_schema()
    assert set(schema['properties']) == set(example) == {'violated'}
    Draft202012Validator(schema).validate({'violated': []})
    assert evaluator._parse_contract_check_output('{"violated":[]}', ['不得移走物品。']) == ()


def test_grounded_contract_schema_requires_only_one_premature_departure_finding():
    field = 'premature_departure'
    schema = contract_output_schema(grounded=True, check_route=True, check_departure=True)
    assert set(schema['required']) == {'route_conflicts', field, 'violations'}
    validator = Draft202012Validator(schema)
    base = {'route_conflicts': [], 'violations': []}
    finding = {'candidate_ref': 'c0', 'quote': '设备已启动。'}
    validator.validate({**base, field: []})
    validator.validate({**base, field: [finding]})
    assert not validator.is_valid(base)
    assert not validator.is_valid({**base, field: [finding, finding]})
    assert not validator.is_valid({**base, field: [{**finding, 'prior_ref': 'd0'}]})
    assert field not in contract_output_schema(grounded=True)['properties']
    assert field not in contract_output_schema(check_departure=True)['properties']


def test_contract_confirmation_requires_requested_premature_departure_finding():
    field = 'premature_departure'
    finding = {'candidate_ref': 'c0', 'quote': '设备已启动。'}
    verdict = {'verdict': 'violation', 'reason': '原句已实施禁令中的动作。', 'clearance': []}
    for many, base in ((False, verdict), (True, {'verdicts': [verdict]})):
        schema = contract_output_schema(grounded=True, confirmation=True, confirmation_many=many,
                                        check_route=True, check_departure=True)
        assert set(schema['required']) == set(base) | {field, 'departure_clearance'}
        validator = Draft202012Validator(schema)
        clear = {**base, 'departure_clearance': []}
        validator.validate({**clear, field: []})
        validator.validate({**clear, field: [finding]})
        clearance = {'reason': 'prospective', 'quote': '等检查完就可以启动。', 'prior_quote': ''}
        validator.validate({**base, field: [], 'departure_clearance': [clearance]})
        assert not validator.is_valid({**base, field: [], 'departure_clearance': [
            {key: value for key, value in clearance.items() if key != 'prior_quote'},
        ]})
        assert not validator.is_valid(base)
        assert not validator.is_valid({**base, field: []})
        assert not validator.is_valid({**clear, field: [finding, finding]})
        assert not validator.is_valid({**clear, field: [{**finding, 'prior_ref': 'd0'}]})
        assert not validator.is_valid({**base, field: [], 'departure_clearance': [{**clearance, 'reason': 'unknown'}]})
        assert not validator.is_valid({**base, field: [], 'departure_clearance': [clearance, clearance]})
        legacy = contract_output_schema(grounded=True, confirmation=True, confirmation_many=many)
        assert {field, 'departure_clearance'}.isdisjoint(legacy['properties'])
        Draft202012Validator(legacy).validate(base)


def test_high_risk_contract_requires_an_explicit_groundable_departure_scope():
    schema = contract_output_schema(grounded=True, check_departure=True, check_departure_scope=True)
    validator = Draft202012Validator(schema)
    base = {"violations": []}
    assert not validator.is_valid(base)
    validator.validate({**base, "departure_scope": []})
    local = {"scope": "current_scene", "candidate_ref": "c0", "quote": "先检查接头。"}
    validator.validate({**base, "departure_scope": [local]})
    assert not validator.is_valid({**base, "departure_scope": [{**local, "scope": "unknown"}]})
    for scope in ("departed", "uncertain"):
        validator.validate({**base, "departure_scope": [{**local, "scope": scope}]})
    future = {"scope": "prospective", "candidate_ref": "c1", "quote": "校准通过后再离开。"}
    validator.validate({**base, "departure_scope": [local, future]})
    assert "departure_scope" not in contract_output_schema(grounded=True, check_departure=True)["properties"]
    confirmation = contract_output_schema(grounded=True, confirmation=True, check_departure=True,
                                          check_departure_scope=True)
    verdict = {"verdict": "uncertain", "reason": "尚不能确认整稿范围。", "clearance": []}
    confirmation_validator = Draft202012Validator(confirmation)
    assert not confirmation_validator.is_valid(verdict)
    confirmation_validator.validate({**verdict, "departure_scope": [local]})
    for output in (schema, confirmation):
        assert {"premature_departure", "departure_clearance"}.isdisjoint(output["properties"])


@pytest.mark.parametrize('payload,valid', [
    ({'verdict': 'violation', 'reason': '原句证实。', 'clearance': []}, True),
    ({'verdict': 'clear', 'reason': '原句是尚未执行的提议。', 'clearance': [{'source_ref': 'c0', 'quote': '以后再做。'}]}, True),
    ({'verdict': 'uncertain', 'reason': '证据不足。', 'clearance': []}, True),
    ({'applicable': False, 'confirmed': True}, False),
    ({'applicable': True, 'confirmed': False}, False),
    ({'confirmed': True}, False),
    ({'verdict': 'unknown', 'reason': '证据不足。', 'clearance': []}, False),
    ({'verdict': 'clear', 'reason': '', 'clearance': []}, False),
])
def test_contract_confirmation_requires_an_independent_scope_verdict(payload, valid):
    validator = Draft202012Validator(contract_output_schema(grounded=True, confirmation=True))
    assert validator.is_valid(payload) is valid


@pytest.mark.parametrize('supported', [False, True])
@pytest.mark.asyncio
async def test_actor_bad_json_keeps_existing_failure_without_fallback_request(monkeypatch, supported):
    seen = []
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(content='{"performance":', response_metadata={'finish_reason': 'length'})
    async def config(_): return {**CONFIG, **({} if supported else {'model': 'other-model'})}
    async def factory(*args, **kwargs): return Client()
    monkeypatch.setattr(actor, '_model_config', config)
    monkeypatch.setattr(actor, 'create_chat_llm_async', factory)
    with pytest.raises(actor.NumericV2ActorOutputError, match='invalid_json'):
        await actor.NumericV2Actor(object())._invoke([HumanMessage(content='继续。')])
    assert len(seen) == 1
    assert ('response_format' in seen[0]) is supported
