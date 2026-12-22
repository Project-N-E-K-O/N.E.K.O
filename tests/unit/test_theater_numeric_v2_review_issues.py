"""Review locations may enable a narrow repair, never erase a safety verdict."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from services.theater import numeric_v2_evaluator as evaluator
from services.theater import numeric_v2_workflow as workflow
from services.theater.numeric_v2_runtime import NumericV2Engine
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding


def _issue(**changes):
    return {
        'code': 'player_return_after_departure',
        'field': 'scene_update',
        'quote': '你重新回到店里。',
        'violations': ['player_action'],
        **changes,
    }


def _review(issues):
    return evaluator._parse_transition_judge_output(
        json.dumps({
            'offer_present': False, 'valid': False,
            'body_violations': ['player_action'], 'unsafe_suggestion_indexes': [],
            'failure_reason': '已确认的离场结果与候选内容冲突。',
            'body_issues': issues,
        }, ensure_ascii=False),
        body_evidence={'actor_performance': '明天见。', 'scene_update': '你重新回到店里。'},
    )


@pytest.mark.parametrize('issues', [
    None, {}, [], [_issue(quote='并不存在的原文')],
    [_issue(field='actor_performance')], [_issue(code='allow')],
    [_issue(violations=[])], [_issue(violations=['author_boundary'])],
    [_issue(), _issue(quote='并不存在的原文')], [_issue()] * 7,
])
def test_bad_locations_preserve_rejection_and_cannot_enable_local_repair(issues):
    review = _review(issues)
    assert review.body_violations == ('player_action',)
    assert review.body_issues == ()
    assert workflow._safe_degrade_conflicting_scene_update(
        {'performance': '明天见。', 'scene_narration': '你重新回到店里。'},
        review, workflow.project_player_action_result(
            '（推门离开）明天见。', departure_state='left_scene', departure_quote='推门离开',
        ),
    ) is None


def test_verified_locations_enable_only_departure_scene_update_repair():
    review = _review([_issue()])
    candidate = {
        'performance': '明天见。', 'scene_narration': '你重新回到店里。',
        'fact_candidates': [{'key': 'returned', 'value': True}],
    }
    projection = workflow.project_player_action_result(
        '（推门离开）明天见。', departure_state='left_scene', departure_quote='推门离开',
    )
    repaired = workflow._safe_degrade_conflicting_scene_update(candidate, review, projection)
    assert repaired == {'performance': '明天见。', 'transition_offered': False}
    assert 'scene_narration' in candidate  # The uncommitted candidate is not mutated.
    for blocked in (
        replace(review, body_violations=('player_action', 'author_boundary')),
        replace(review, offer_present=True),
        replace(review, body_issues=(_issue(code='other'),)),
        replace(review, body_issues=(_issue(field='actor_performance'),)),
        replace(review, body_issues=(_issue(), _issue(code='other'))),
    ):
        assert workflow._safe_degrade_conflicting_scene_update(candidate, blocked, projection) is None
    assert workflow._safe_degrade_conflicting_scene_update(candidate, review, {}) is None
    assert workflow._safe_degrade_conflicting_scene_update(
        {**candidate, 'scene_narration': '已经换了一稿。'}, review, projection,
    ) is None
    assert workflow._safe_degrade_conflicting_scene_update(
        {**candidate, 'performance': '你重新回到店里。'}, review, projection,
    ) is None


def test_locations_must_cover_all_reported_violation_kinds():
    issues = [_issue()]
    evidence = {'scene_update': '你重新回到店里。'}
    assert evaluator._verified_body_issues(issues, ['player_action', 'scene_boundary'], evidence) == ()
    issues[0]['violations'].append('scene_boundary')
    assert evaluator._verified_body_issues(issues, ['player_action', 'scene_boundary'], evidence) == tuple(issues)


@pytest.mark.parametrize('player_input, departure_state, expected', [
    ('（推门离开）明天见。', 'left_scene', True), ('我考虑明天离开。', 'none', False), ('谢谢。', 'none', False),
])
def test_location_contract_is_requested_only_for_confirmed_departure(player_input, departure_state, expected):
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(session_id='issues', catgirl_binding=_binding(),
                                    opening_performance={'performance': '你好。', 'suggested_inputs': []})
    messages, _ = evaluator._build_transition_judge_messages(
        engine, session, actor_performance={'performance': '再见。', 'suggested_inputs': []},
        player_input=player_input,
        player_action_projection=workflow.project_player_action_result(
            player_input, departure_state=departure_state,
            departure_quote='推门离开' if departure_state == 'left_scene' else '',
        ),
    )
    assert ('"body_issues"' in messages[0].content) is expected


def test_reason_text_cannot_override_a_verified_body_issue():
    review = replace(_review([_issue()]), failure_reason='正文承接玩家已经完成的离开动作。')
    assert not workflow._review_mislabels_explicit_player_movement(review)


@pytest.mark.asyncio
@pytest.mark.parametrize('departed', [False, True])
@pytest.mark.parametrize('completion_facts', [False, True])
async def test_location_output_room_does_not_add_calls_or_change_deadline(monkeypatch, departed, completion_facts):
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = engine.create_session(session_id='budget', catgirl_binding=_binding(),
                                    opening_performance={'performance': '你好。', 'suggested_inputs': []})
    calls = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, messages):
            return SimpleNamespace(content=json.dumps({
                'offer_present': False, 'valid': False, 'body_violations': [],
                'unsafe_suggestion_indexes': [], 'failure_reason': '',
            }))

    async def config(_):
        return {'model': 'test', 'base_url': 'http://test.invalid'}

    async def factory(*args, **kwargs):
        calls.append(kwargs)
        return Client()

    monkeypatch.setattr(evaluator, '_model_config', config)
    monkeypatch.setattr(evaluator, 'create_chat_llm_async', factory)
    if completion_facts:
        monkeypatch.setattr(evaluator, '_pending_completion_facts', lambda *_: [
            {'key': 'done', 'value': True, 'description': '交接完成。'},
        ])
    player_input = '（推门离开）明天见。' if departed else '谢谢。'
    await evaluator.NumericV2MetricEvaluator(object()).validate_transition_offer(
        engine=engine, session=session, message=player_input,
        actor_performance={'performance': '再见。', 'suggested_inputs': []},
        player_action_projection=workflow.project_player_action_result(
            player_input, departure_state='left_scene' if departed else 'none',
            departure_quote='推门离开' if departed else '',
        ),
    )
    assert len(calls) == 1
    assert calls[0]['max_completion_tokens'] == max(320, (350 if completion_facts else 190) + (322 if departed else 0))
    assert calls[0]['timeout'] == evaluator.NUMERIC_V2_TRANSITION_JUDGE_TIMEOUT_SECONDS
    assert calls[0]['max_retries'] == 0


# ---------------------------------------------------------------------------
# Merged from test_theater_numeric_v2_review_refs.py
# ---------------------------------------------------------------------------

# Keep narration identifiers local to a review request and restore authored IDs.

from dataclasses import replace
import json
from tests.utils.theater_prompt import prompt_payload

import pytest

from services.theater.numeric_v2_evaluator import (
    NumericV2EvaluatorOutputError,
    _build_transition_judge_messages,
    _parse_transition_judge_output,
)
from services.theater.numeric_v2_runtime import NumericV2Engine
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding


def test_review_uses_short_refs_for_pending_pieces_and_their_dependencies():
    ids = [str(i) * 128 for i in range(3)]
    story = numeric_v2_story()
    story['nodes'][0]['story_beat']['fixed_narrations'] = [
        {'id': key, 'text': '作者原文', 'trigger': {'type': 'condition', 'condition': '铭牌已登记。'},
         'after': ids[:index], 'required_before_exit': True}
        for index, key in enumerate(ids)
    ]
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(session_id='refs', catgirl_binding=_binding(),
                                    opening_performance={'performance': '请登记铭牌。', 'suggested_inputs': []})
    session = replace(session, performance_history=({'revision': 1, 'fixed_narrations': [
        {'node_id': 'start', 'id': ids[0], 'text': '作者原文', 'position': 'after'},
    ]},))
    messages, _ = _build_transition_judge_messages(
        engine, session, actor_performance={'performance': '登记完成。', 'suggested_inputs': []},
        player_input='登记铭牌。',
    )
    user = messages[1].content
    data = prompt_payload(user)
    candidates = data['fixed_narration_candidates']
    assert [item['id'] for item in candidates] == ['0', '1']
    assert [item['after'] for item in candidates] == [[], ['0']]
    assert all(key not in json.dumps(candidates) for key in ids)


@pytest.mark.parametrize('refs', [['1', '0'], ['2'], ['0', '0'], ['authored-id']])
def test_review_restores_only_unique_refs_from_the_sent_table(refs):
    authored_ids = ('authored-id', 'b' * 128)
    raw = json.dumps({'offer_present': False, 'valid': False, 'body_violations': [],
                      'unsafe_suggestion_indexes': [], 'fixed_narration_triggers': [
                          {'id': ref, 'evidence': '登记完成'} for ref in refs]})
    if refs == ['1', '0']:
        result = _parse_transition_judge_output(
            raw, fixed_narration_review=True, fixed_narration_ids=authored_ids)
        assert [item['id'] for item in result.fixed_narration_triggers] == list(reversed(authored_ids))
        assert all(item['evidence'] == '登记完成' for item in result.fixed_narration_triggers)
    else:
        with pytest.raises(NumericV2EvaluatorOutputError, match='fixed_narration_review_invalid'):
            _parse_transition_judge_output(
                raw, fixed_narration_review=True, fixed_narration_ids=authored_ids)


# ---------------------------------------------------------------------------
# Merged from test_theater_numeric_v2_review_template_guards.py
# ---------------------------------------------------------------------------

# Mandatory review-template edits fail closed; optional edits may be absent.

import pytest

from services.theater import numeric_v2_actor as actor
from services.theater import numeric_v2_evaluator as ev
from services.theater.numeric_v2_runtime import NumericV2Engine
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from tests.unit.test_theater_numeric_v2_runtime import _binding, _opening


def _frame():
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    return engine, engine.create_session(session_id="template-guard", catgirl_binding=_binding(), opening_performance=_opening())


@pytest.mark.parametrize("fragment", [
    "正文邀请、事实边界和第一按钮",
    (
        "合法邀请不因首按钮拒绝或暂缓而变成正文违规。"
        "按钮尚未选择，不是本轮执行证据；逐项检查实际前提、公开去向与作者禁令，不能补造未知工具或成功。"
    ),
])
def test_invitation_proposal_required_edit_rejects_template_drift(monkeypatch, fragment):
    engine, session = _frame()
    replace = ev._replace_review_template
    checked = []

    def drift(text, original, replacement):
        if original == fragment:
            checked.append(original)
            # Simulate a changed upstream template at this mandatory edit boundary.
            text = text.replace(original, "模板片段已改变。", 1)
        return replace(text, original, replacement)

    monkeypatch.setattr(ev, "_replace_review_template", drift)
    with pytest.raises(ev.NumericV2EvaluatorError, match="numeric_v2_review_template_invalid"):
        ev._build_transition_judge_messages(engine, session, player_input="",
            actor_performance={"performance": "一起去门边吗？", "suggested_inputs": []},
            completion_fact_review_only=True, invitation_proposal_only=True, fixed_candidates=[])
    assert checked == [fragment]


def test_optional_missed_initiation_edit_remains_absent_without_failure():
    engine, session = _frame()
    messages, _ = ev._build_transition_judge_messages(engine, session, player_input="请看桌上的材料。",
        actor_performance={"scene_narration": "材料已经展开。", "performance": "可以看看了。", "suggested_inputs": ["查看材料。"]},
        check_missed_initiation=False,
        fixed_candidates=[{"id": "note", "condition": "材料已展开。", "after": []}])
    assert "本轮先检查待审正文有没有代写程序将展示的固定原文" in messages[0].content
    assert "missed_initiation_check" not in messages[0].content


@pytest.mark.parametrize("copies", [0, 2])
def test_tail_ownership_required_edit_rejects_template_drift(monkeypatch, copies):
    monkeypatch.setattr(actor, "NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION", "只在 performance 中" * copies)
    with pytest.raises(actor.NumericV2ActorOutputError, match="numeric_v2_actor_prompt_template_invalid"):
        actor._system_prompt(catgirl_name="小岚", phase="transition_compact", transition_tail_only=True)


# ---------------------------------------------------------------------------
# Merged from test_theater_numeric_v2_review_evidence_scope.py
# ---------------------------------------------------------------------------

# Evidence scope reaches every judge without changing sources or approval authority.

from copy import deepcopy
from dataclasses import replace
import json

import pytest

from services.theater import numeric_v2_evaluator as evaluator
from services.theater.numeric_v2_runtime import NumericV2Engine
from tests.utils.theater_prompt import prompt_payload
from tests.unit.test_theater_numeric_v2_natural_ending import _engine
from tests.unit.test_theater_numeric_v2_runtime import _binding


OBSERVATION = "仪表指针停在零位，尚未接通检测设备，原因未查明。"
WORLD_RULE = "这台仪表在接通自检并完成归零后，零位才表示校准通过。"
PUBLIC_MEMORY = "我以前在这个工作台旁学过装订。"
UNCERTAIN = "零位也许只是静止位置，现在还不能判断校准是否通过。"


@pytest.fixture
def _offline_tokenizer(monkeypatch):
    # Contract tests must never fetch tokenizer data or invoke a provider.
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda encoding: None)


def _case():
    story = deepcopy(_engine(ordinary=True).story)
    story["nodes"][0]["story_beat"]["summary"] = WORLD_RULE
    story["nodes"][0]["story_beat"]["opening_scene"] = OBSERVATION
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="evidence-scope", catgirl_binding=_binding(),
        opening_performance={"scene_narration": OBSERVATION, "performance": "先观察。",
                             "suggested_inputs": []},
    )
    state = deepcopy(session.story_state)
    state["revision"] = 1
    session = replace(session, revision=1, node_turn_count=1, story_state=state,
        performance_history=({
            "revision": 1, "from_node_id": "start", "to_node_id": "start",
            "input_text": PUBLIC_MEMORY, "performance": "你说的那次经历，我听到了。",
            "scene_narration": "管理员说：“这次还没有自检。”", "suggested_inputs": [],
        },))
    return engine, session


def _data(messages):
    text = messages[1].content
    return prompt_payload(text)


def test_evaluator_retains_world_rule_observation_and_public_memory_as_distinct_evidence(_offline_tokenizer):
    engine, session = _case()
    before = deepcopy((engine.story, session.to_dict()))
    messages = evaluator._build_messages(engine, session, "现在能确定原因吗？")
    data = _data(messages)
    text = json.dumps(data, ensure_ascii=False)
    for source in (OBSERVATION, WORLD_RULE, PUBLIC_MEMORY, "这次还没有自检"):
        assert source in text
    assert data["player_input"] == "现在能确定原因吗？"
    assert (engine.story, session.to_dict()) == before
