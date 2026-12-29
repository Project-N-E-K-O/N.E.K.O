"""Verify provenance, capacity, failure continuation and same-turn sharing for on-demand history lookup."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from services.theater import numeric_v2_actor as actor
from services.theater import numeric_v2_history as history
from services.theater import numeric_v2_evaluator as evaluator
from services.theater import numeric_v2_workflow as workflow
from services.theater.numeric_v2_context import history_evidence, performance_history_records
from services.theater.numeric_v2_actor import _turn_messages
from services.theater.numeric_v2_runtime import NumericV2Runtime, TurnRequestV2, MetricChangeV2
from tests.utils.theater_prompt import prompt_payload
from tests.unit.test_theater_numeric_v2_natural_ending import _engine
from tests.unit.test_theater_numeric_v2_runtime import _binding, _opening
from tests.unit.test_theater_numeric_v2_transition_history import _candidate
from tests.support.cut_off_work import until_cut_off


def _session():
    engine = _engine()
    session = engine.create_session(session_id='lookup', catgirl_binding=_binding(), opening_performance=_opening())
    story_state = {**session.story_state, 'revision': 2}
    return replace(session, revision=2, story_state=story_state, node_turn_count=2, performance_history=(
        {'revision': 1, 'from_node_id': 'start', 'to_node_id': 'start',
         'input_text': '我同意展示日记。', 'performance': '日记暂时交给管理员。',
         'suggested_inputs': ['我把从未取得的怀表放进保险箱。']},
        {'revision': 2, 'from_node_id': 'start', 'to_node_id': 'start',
         'input_text': '许可撤回，日记保密。', 'performance': '收到，按保密处理。'},
    ))


def test_record_projection_omits_unselected_text_and_preserves_revocation():
    rows = performance_history_records(_session())
    assert '怀表' not in str(rows)
    assert any(row['text'] == '许可撤回，日记保密。' and row['source'] == 'player_input' for row in rows)


def test_lookup_pages_keep_complete_original_fields_and_stable_ids():
    # Use a small capacity to verify pagination: preserve trailing negation in long fields and never falsely claim all history was scanned.
    rows = [{'revision': i, 'text': '记录。' * 35 + '没有同意。'} for i in range(5)]
    pages, omitted = history._pages(rows, '是否同意？', 400)
    assert len(pages) > 1 and not omitted
    assert [{k: v for k, v in row.items() if k != 'id'} for page in pages for row in page] == rows
    assert [row['id'] for page in pages for row in page] == list(range(5))
    assert all(sum(history.count_tokens(m.content) for m in history._messages('是否同意？', page)) <= 400 for page in pages)
    _, omitted = history._pages([{'text': '很长的记录。' * 200}], '问', 400)
    assert omitted


@pytest.mark.asyncio
async def test_history_paging_does_not_block_the_serving_event_loop(monkeypatch):
    import threading
    original = history._pages
    loop_thread = threading.get_ident()
    observed = []
    def pages(*args):
        observed.append(threading.get_ident())
        return original(*args)
    async def no_model(_):
        raise RuntimeError("No provider needed for this paging check")
    monkeypatch.setattr(history, "_pages", pages)
    monkeypatch.setattr(history, "_model_config", no_model)
    result = await history.lookup_history(object(), _session(), "许可是否撤回？")
    assert observed and observed[0] != loop_thread
    assert result["pages_total"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['found', 'unknown', 'invented_id', 'timeout'])
async def test_lookup_selects_real_records_and_reports_failures(monkeypatch, mode):
    calls = []

    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages):
            rows = prompt_payload(messages[1].content)['records']
            calls.append(rows)
            if mode == 'timeout': await until_cut_off()
            ids = [row['id'] for row in rows if '许可撤回' in row['text']] if mode == 'found' else []
            if mode == 'invented_id': ids = [100000]
            return SimpleNamespace(content=json.dumps({'evidence_ids': ids}))

    async def config(_): return {'model': 'test', 'base_url': 'http://invalid.test'}
    async def factory(*args, **kwargs): return Client()
    monkeypatch.setattr(history, '_model_config', config)
    monkeypatch.setattr(history, 'create_chat_llm_async', factory)
    if mode == 'timeout': monkeypatch.setattr(history, '_LOOKUP_TIMEOUT_SECONDS', .01)
    result = await history.lookup_history(object(), _session(), '那项许可还有效吗？')
    assert len(calls) == 1 and result['calls'] == 1
    assert result['status'] == ('found' if mode == 'found' else 'not_found' if mode == 'unknown' else 'partial')
    assert all(row in performance_history_records(_session()) for row in result['evidence'])
    if mode == 'found': assert result['evidence'][0]['text'] == '许可撤回，日记保密。'
    else: assert not result['evidence']


@pytest.mark.asyncio
@pytest.mark.parametrize('older_pages_timeout', [False, True])
async def test_lookup_prioritizes_latest_correction_and_returns_evidence_in_order(monkeypatch, older_pages_timeout):
    session = _session()
    records = performance_history_records(session)
    grant = next(i for i, row in enumerate(records) if row['text'] == '我同意展示日记。')
    revoke = next(i for i, row in enumerate(records) if row['text'] == '许可撤回，日记保密。')
    filler = grant + 1
    calls = []

    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def ainvoke(self, messages):
            index = prompt_payload(messages[1].content)['records'][0]['id']
            calls.append(index)
            if older_pages_timeout and index != revoke:
                await asyncio.Future()
            return SimpleNamespace(content=json.dumps({'evidence_ids': [index] if index != filler else []}))

    async def config(_): return {'model': 'test', 'base_url': 'http://invalid.test'}
    async def factory(*args, **kwargs): return Client()
    monkeypatch.setattr(history, '_pages', lambda *_: ([[{'id': i, **records[i]}] for i in (grant, filler, revoke)], False))
    monkeypatch.setattr(history, '_model_config', config)
    monkeypatch.setattr(history, 'create_chat_llm_async', factory)
    monkeypatch.setattr(history, '_LOOKUP_TIMEOUT_SECONDS', .05)
    result = await history.lookup_history(object(), session, '许可还有效吗？')
    assert calls[0] == revoke
    assert result['status'] == ('partial' if older_pages_timeout else 'found')
    assert result['evidence'] == ([records[revoke]] if older_pages_timeout else [records[grant], records[revoke]])


def test_lookup_evidence_rejects_foreign_text_and_prioritizes_original():
    session = _session()
    fact = next(row for row in performance_history_records(session) if '许可撤回' in row['text'])
    lookup = {'evidence': [fact, {**fact, 'text': '允许公开。'}]}
    rows = history_evidence(session, '那件事呢？', lookup=lookup)
    assert fact in rows and all(row['text'] != '允许公开。' for row in rows)


def test_actor_and_guard_pack_the_same_retrieved_original_with_fixed_budgets():
    """Both packed consumers must receive the withdrawal verbatim while preserving the Actor's six blocks and budget limits."""
    session = _session(); engine = _engine()
    fact = next(row for row in performance_history_records(session) if '许可撤回' in row['text'])
    lookup = {'status': 'found', 'evidence': [fact]}
    outcome = engine.resolve_turn(session, TurnRequestV2('pack', 2, '那件事呢？'), (), scene_complete=False)
    actor = _turn_messages(engine, session, outcome, '那件事呢？', '温和', '测试猫娘', '哥哥', history_lookup=lookup)
    guard = evaluator._build_transition_judge_messages(engine, session, player_input='那件事呢？',
        actor_performance={'performance': '日记继续保密。'}, history_lookup=lookup)[0]
    for messages, limit in [(actor, 10000), (guard, 10000)]:
        assert fact['text'] in messages[1].content
        assert '按需查找 Session 演绎原文' in messages[0].content
        assert sum(history.count_tokens(m.content) for m in messages) <= limit
    assert len(prompt_payload(actor[1].content)) == 6


@pytest.mark.parametrize('query', ['', '日记最后是否允许公开？'])
def test_evaluator_lookup_request_is_optional_and_not_a_runtime_decision(query):
    engine = _engine()
    raw = {'scene_complete': False, 'metric_changes': {}}
    if query: raw['history_query'] = query
    result = evaluator._parse_output(json.dumps(raw), engine, '问', _session())
    assert result.history_query == query and not result.metric_changes and result.transition_intent == 'unclear'
    raw['history_query'] = True
    with pytest.raises(evaluator.NumericV2EvaluatorOutputError):
        evaluator._parse_output(json.dumps(raw), engine, '问', _session())


@pytest.mark.parametrize('enabled', [False, True])
def test_evaluator_only_requests_lookup_when_enabled(enabled):
    messages = evaluator._build_messages(_engine(), _session(), '那项许可还有效吗？',
                                         allow_history_lookup=enabled)
    assert ('history_query' in messages[0].content) == enabled
    # Disabling extra queries must not remove existing history or change current player input.
    assert '许可撤回，日记保密。' in messages[1].content
    assert '那项许可还有效吗？' in messages[1].content


@pytest.mark.asyncio
@pytest.mark.parametrize('formal', [False, True])
@pytest.mark.parametrize('requested,status,enabled', [(False, 'found', True), (True, 'found', True),
                                                     (True, 'partial', True), (True, 'found', False)])
async def test_workflow_shares_one_lookup_across_rewrite_and_dispute(monkeypatch, tmp_path, requested, status, formal, enabled):
    """Ordinary turns perform no lookup; failed lookup still permits final-draft submission without duplicate calls or new archive fields."""
    engine = _engine(); runtime = NumericV2Runtime(engine, tmp_path)
    current = await runtime.start_session(session_id='lookup_flow', catgirl_binding=_binding(), opening_performance=_opening())
    lookups, generations, reviews = [], [], []
    result = {'status': status, 'evidence': [], 'calls': 1}

    async def evaluate(self, **kwargs):
        assert kwargs['allow_history_lookup'] is enabled
        return evaluator.NumericV2EvaluationResult((MetricChangeV2('trust', 2, '玩家兑现承诺', '原话'),), formal, natural_ending_ready=formal,
            history_query='先前如何决定？' if requested else '')
    async def lookup(*args): lookups.append(args); return result
    async def generate(self, **kwargs):
        generations.append(kwargs)
        if formal:
            return engine.finalize_transition_performance(kwargs['outcome'],
                {**_candidate(), 'source_performance': f'第{len(generations)}版回应。'}, target_opening='旧开场。')
        return {'performance': f'第{len(generations)}版回应。', 'suggested_inputs': [], 'transition_offered': False}
    async def review(self, **kwargs):
        reviews.append(kwargs)
        return evaluator.NumericV2TransitionOfferReview(offer_present=False, valid=False,
            body_violations=('author_boundary',), unsafe_suggestion_indexes=(), failure_reason='持续否定')
    monkeypatch.setattr(workflow, 'lookup_history', lookup)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'evaluate', evaluate)
    monkeypatch.setattr(workflow.NumericV2MetricEvaluator, 'validate_transition_offer', review)
    monkeypatch.setattr(workflow.NumericV2Actor, 'generate_turn', generate)
    monkeypatch.setattr(workflow.NumericV2Actor, '_character_profile', lambda _: '温和')
    original_options = workflow.aload_theater_module_options
    async def options():
        return {**await original_options(), 'history_lookup': enabled}
    monkeypatch.setattr(workflow, 'aload_theater_module_options', options)
    completed = await workflow.execute_numeric_v2_turn(config_manager=object(), runtime=runtime, current=current,
        turn=TurnRequestV2('lookup_once', 0, '那件事呢？'), ensure_current_binding=lambda _: _binding())
    assert len(lookups) == int(requested and enabled) and len(generations) == 2 and len(reviews) == 3
    assert all(row.get('history_lookup') is (result if requested and enabled else None) for row in [*generations, *reviews])
    assert completed.stored.session.metrics['trust'] == current.session.metrics['trust'] + 2
    assert completed.stored.session.revision == 1
    assert 'history_lookup' not in json.dumps(completed.stored.session.to_dict())
    assert await NumericV2Runtime(engine, tmp_path).restore_session('lookup_flow') == completed.stored


def test_bridge_retrieval_dedup_requires_exact_current_entrance_phase():
    quote = "北侧楼梯通往档案室，门已打开。"
    evidence = {"revision": 3, "source": "performance", "current_visit": False,
                "current_entry_bridge": True, "text": quote}
    old = {**evidence, "revision": 1, "current_entry_bridge": False}
    current = {"revision": 3, "segments": [{"phase": "transition_bridge", "scene_narration": quote}]}
    assert actor._remaining_history_evidence([current], [old, evidence]) == [old]
    assert actor._remaining_history_evidence([], [evidence]) == [evidence]
    opening_only = {**current, "segments": [{"phase": "target_opening", "scene_narration": quote}]}
    assert actor._remaining_history_evidence([opening_only], [evidence]) == [evidence]
