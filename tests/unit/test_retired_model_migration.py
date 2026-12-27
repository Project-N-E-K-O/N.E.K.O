"""Saved model ids their vendor retired are rewritten once, at startup.

Only the exact retired id moves (surrounding whitespace and case ignored, as the
readers do); every other saved value, key and field stays as it was, and a
second run changes nothing.
"""

import json
import logging

import pytest

from utils.config_manager.retired_models import (
    RETIRED_DECISION_MODEL_IDS,
    RETIRED_SUBSCRIPTION_MODEL_IDS,
    migrate_retired_decision_model,
    migrate_retired_subscription_models,
)

_DECISION_SLOT = {
    'enableCustomApi': True,
    'coreApi': 'qwen',
    'assistApi': 'qwen',
    'decisionModelProvider': 'custom',
    'decisionModelUrl': 'https://llm-ws.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
    'decisionModelId': 'decision-model-preview',
    'decisionModelApiKey': 'sk-decision-secret',
    'conversationModelId': 'decision-model-preview',
}


@pytest.fixture()
def config_manager(clean_user_data_dir):
    from utils.config_manager import get_config_manager

    manager = get_config_manager('N.E.K.O')
    manager.config_dir.mkdir(parents=True, exist_ok=True)
    manager.ensure_local_state_directory()
    # clean_user_data_dir is shared by the whole session: start each case from no
    # saved files and put back whatever was there afterwards, so neither side
    # sees the other's core_config.json / subscriptions.json.
    files = (manager.config_dir / 'core_config.json', manager.local_state_dir / 'subscriptions.json')
    saved = {path: (path.read_bytes() if path.exists() else None) for path in files}
    for path in files:
        path.unlink(missing_ok=True)
    manager._core_config_cache = None
    yield manager
    for path, data in saved.items():
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(data)
    manager._core_config_cache = None


def _write_core_config(manager, config):
    manager.save_json_config('core_config.json', config)
    manager._core_config_cache = None


def _subscriptions_path(manager):
    return manager.local_state_dir / 'subscriptions.json'


def _write_subscriptions(manager, document):
    path = _subscriptions_path(manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding='utf-8')


# --- pure rules ---------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.parametrize('saved', ['decision-model-preview', '  decision-model-preview\n', 'Decision-Model-Preview'])
def test_decision_preview_becomes_released_model(saved):
    cfg = dict(_DECISION_SLOT, decisionModelId=saved)

    assert migrate_retired_decision_model(cfg) == [
        ('decisionModelId', 'decision-model-preview', 'decision-model'),
    ]
    assert cfg == dict(_DECISION_SLOT, decisionModelId='decision-model')
    # Idempotent: the successor is not itself retired.
    assert migrate_retired_decision_model(cfg) == []


@pytest.mark.unit
@pytest.mark.parametrize('saved', [
    'decision-model',
    'decision-model-preview-2',
    'my-decision-model-preview',
    'decision-model-preview x',
    '',
    None,
    123,
])
def test_decision_slot_leaves_other_values_alone(saved):
    cfg = dict(_DECISION_SLOT, decisionModelId=saved)
    before = dict(cfg)

    assert migrate_retired_decision_model(cfg) == []
    assert cfg == before


@pytest.mark.unit
def test_decision_rule_touches_only_the_decision_slot():
    cfg = {'conversationModelId': 'decision-model-preview', 'decisionModelUrl': 'decision-model-preview'}
    before = dict(cfg)

    assert migrate_retired_decision_model(cfg) == []
    assert cfg == before
    assert migrate_retired_decision_model(None) == []


@pytest.mark.unit
def test_coding_plan_qwen35_plus_becomes_plan_default():
    document = {'version': 1, 'plans': {
        'bailian_coding_plan': {'enabled': True, 'api_key': 'sk-sp-secret', 'region': 'cn', 'tiers': {
            'conversation': 'qwen3.5-plus',
            'memory': ' QWEN3.5-PLUS ',
            'recognition': 'qwen3.6-plus',
            'agent': 'qwen3.5-plus-2026-02-15',
        }},
        # Another plan's own qwen3.5-plus is not this rule's to change.
        'bailian_token_plan': {'enabled': False, 'api_key': '', 'region': '', 'tiers': {
            'agent_small': 'qwen3.5-plus',
        }},
    }}

    migrations = migrate_retired_subscription_models(document)

    assert sorted(migrations) == [
        ('bailian_coding_plan.conversation', 'qwen3.5-plus', 'qwen3.7-plus'),
        ('bailian_coding_plan.memory', 'qwen3.5-plus', 'qwen3.7-plus'),
    ]
    tiers = document['plans']['bailian_coding_plan']['tiers']
    assert tiers == {
        'conversation': 'qwen3.7-plus',
        'memory': 'qwen3.7-plus',
        'recognition': 'qwen3.6-plus',
        'agent': 'qwen3.5-plus-2026-02-15',
    }
    assert document['plans']['bailian_coding_plan']['api_key'] == 'sk-sp-secret'
    assert document['plans']['bailian_token_plan']['tiers'] == {'agent_small': 'qwen3.5-plus'}
    assert migrate_retired_subscription_models(document) == []


@pytest.mark.unit
def test_ark_coding_plan_retiring_models_become_their_successors():
    document = {'version': 1, 'plans': {
        'ark_coding_plan': {'enabled': True, 'api_key': 'ark-secret', 'region': '', 'tiers': {
            'conversation': 'glm-5.3',
            'memory': ' GLM-5.3 ',
            'agent': 'kimi-k2.8-preview',
            'agent_small': 'glm-5.3-flash',
            'agent_advanced': 'doubao-seed-2.1-pro',
        }},
        # Zhipu's own plan still serves glm-5.3.
        'glm_coding_plan': {'enabled': False, 'api_key': '', 'region': 'cn', 'tiers': {'agent': 'glm-5.3'}},
    }}

    assert sorted(migrate_retired_subscription_models(document)) == [
        ('ark_coding_plan.agent', 'kimi-k2.8-preview', 'kimi-k3.1-pro'),
        ('ark_coding_plan.conversation', 'glm-5.3', 'glm-5.4'),
        ('ark_coding_plan.memory', 'glm-5.3', 'glm-5.4'),
    ]
    assert document['plans']['ark_coding_plan'] == {
        'enabled': True, 'api_key': 'ark-secret', 'region': '', 'tiers': {
            'conversation': 'glm-5.4',
            'memory': 'glm-5.4',
            'agent': 'kimi-k3.1-pro',
            'agent_small': 'glm-5.3-flash',
            'agent_advanced': 'doubao-seed-2.1-pro',
        }}
    assert document['plans']['glm_coding_plan']['tiers'] == {'agent': 'glm-5.3'}
    assert migrate_retired_subscription_models(document) == []


@pytest.mark.unit
@pytest.mark.parametrize('document', [None, {}, {'plans': None}, {'plans': {'bailian_coding_plan': None}},
                                      {'plans': {'bailian_coding_plan': {'tiers': ['qwen3.5-plus']}}}])
def test_subscription_rule_ignores_malformed_documents(document):
    assert migrate_retired_subscription_models(document) == []


@pytest.mark.unit
def test_successors_are_live_and_not_retired():
    """A successor that is itself retired would make the rewrite run forever or loop."""
    assert not set(RETIRED_DECISION_MODEL_IDS.values()) & set(RETIRED_DECISION_MODEL_IDS)
    for table in RETIRED_SUBSCRIPTION_MODEL_IDS.values():
        assert not set(table.values()) & set(table)
    for key in RETIRED_DECISION_MODEL_IDS:
        assert key == key.strip().lower()


@pytest.mark.unit
def test_coding_plan_successor_is_offered_by_the_plan():
    from utils.subscriptions.plans import get_plans

    plans = get_plans()
    for plan_id, table in RETIRED_SUBSCRIPTION_MODEL_IDS.items():
        offered = plans[plan_id]['models']
        for retired, successor in table.items():
            assert successor in offered
            assert retired not in offered


# --- startup persistence -----------------------------------------------------

@pytest.mark.unit
def test_startup_rewrites_old_decision_slot_once(config_manager, caplog):
    _write_core_config(config_manager, _DECISION_SLOT)

    with caplog.at_level(logging.INFO):
        assert config_manager.migrate_retired_model_ids() is True

    saved = config_manager.load_json_config('core_config.json', {})
    assert saved == dict(_DECISION_SLOT, decisionModelId='decision-model')
    # The log names the slot and the catalogue ids only, never keys or URLs.
    assert 'decisionModelId decision-model-preview -> decision-model' in caplog.text
    assert 'sk-decision-secret' not in caplog.text
    assert 'llm-ws' not in caplog.text

    caplog.clear()
    assert config_manager.migrate_retired_model_ids() is False
    assert config_manager.load_json_config('core_config.json', {}) == saved
    assert 'decision-model-preview' not in caplog.text


@pytest.mark.unit
def test_startup_leaves_other_decision_values_alone(config_manager):
    cfg = dict(_DECISION_SLOT, decisionModelId='my-own-decider')
    _write_core_config(config_manager, cfg)

    assert config_manager.migrate_retired_model_ids() is False
    assert config_manager.load_json_config('core_config.json', {}) == cfg


@pytest.mark.unit
def test_migrated_decision_slot_still_uses_native_route(config_manager):
    _write_core_config(config_manager, _DECISION_SLOT)
    config_manager.migrate_retired_model_ids()
    config_manager._core_config_cache = None

    decision = config_manager.get_model_api_config('decision')
    assert decision['model'] == 'decision-model'
    assert decision['decision_protocol'] == 'systemone'


@pytest.mark.unit
def test_startup_rewrites_coding_plan_tier_once(config_manager, caplog):
    _write_subscriptions(config_manager, {'version': 1, 'plans': {
        'bailian_coding_plan': {'enabled': True, 'api_key': 'sk-sp-secret', 'region': 'cn',
                                'tiers': {'conversation': 'qwen3.5-plus', 'memory': 'glm-5'}},
    }})

    with caplog.at_level(logging.INFO):
        assert config_manager.migrate_retired_model_ids() is True

    saved = json.loads(_subscriptions_path(config_manager).read_text(encoding='utf-8'))
    entry = saved['plans']['bailian_coding_plan']
    assert entry['tiers'] == {'conversation': 'qwen3.7-plus', 'memory': 'glm-5'}
    assert (entry['enabled'], entry['api_key'], entry['region']) == (True, 'sk-sp-secret', 'cn')
    assert 'bailian_coding_plan.conversation qwen3.5-plus -> qwen3.7-plus' in caplog.text
    assert 'sk-sp-secret' not in caplog.text

    mtime = _subscriptions_path(config_manager).stat().st_mtime_ns
    assert config_manager.migrate_retired_model_ids() is False
    assert _subscriptions_path(config_manager).stat().st_mtime_ns == mtime


@pytest.mark.unit
def test_startup_rewrites_ark_coding_plan_tier_once(config_manager):
    _write_subscriptions(config_manager, {'version': 1, 'plans': {
        'ark_coding_plan': {'enabled': True, 'api_key': 'ark-secret', 'region': '',
                            'tiers': {'conversation': 'glm-5.3', 'agent': 'deepseek-v4-pro'}},
    }})

    assert config_manager.migrate_retired_model_ids() is True

    entry = json.loads(_subscriptions_path(config_manager).read_text(encoding='utf-8'))['plans']['ark_coding_plan']
    assert entry == {'enabled': True, 'api_key': 'ark-secret', 'region': '',
                     'tiers': {'conversation': 'glm-5.4', 'agent': 'deepseek-v4-pro'}}
    assert config_manager.migrate_retired_model_ids() is False


@pytest.mark.unit
def test_startup_without_subscriptions_file_creates_nothing(config_manager):
    _write_core_config(config_manager, {'coreApi': 'qwen'})

    assert config_manager.migrate_retired_model_ids() is False
    assert not _subscriptions_path(config_manager).exists()


@pytest.mark.unit
def test_startup_leaves_unreadable_subscriptions_untouched(config_manager):
    path = _subscriptions_path(config_manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"plans": {"bailian_coding_plan": ', encoding='utf-8')

    assert config_manager.migrate_retired_model_ids() is False
    assert path.read_text(encoding='utf-8') == '{"plans": {"bailian_coding_plan": '


@pytest.mark.unit
def test_startup_gives_up_at_once_when_subscriptions_lock_is_held(config_manager, monkeypatch):
    from filelock import FileLock, Timeout

    _write_subscriptions(config_manager, {'version': 1, 'plans': {
        'bailian_coding_plan': {'enabled': True, 'tiers': {'conversation': 'qwen3.5-plus'}},
    }})
    calls = []

    def _locked(self, *args, **kwargs):
        calls.append(1)
        raise Timeout(self.lock_file)

    monkeypatch.setattr(FileLock, 'acquire', _locked)

    assert config_manager.migrate_retired_model_ids() is False
    assert calls == [1]


@pytest.mark.unit
def test_startup_keeps_everything_else_in_subscriptions_file(config_manager):
    """Only the matching tier value changes; unknown fields, tiers and spacing stay."""
    document = {'version': 1, 'note': 'kept', 'plans': {
        'bailian_coding_plan': {
            'enabled': True, 'api_key': 'sk-sp-secret', 'region': 'cn', 'extra': {'a': 1},
            'tiers': {'conversation': 'qwen3.5-plus', 'memory': ' glm-5 ', 'not_a_tier': 'qwen3.5-plus'},
        },
        'other_plan': {'enabled': False, 'tiers': {'conversation': ' x '}, 'unknown': [1, 2]},
    }}
    _write_subscriptions(config_manager, document)

    assert config_manager.migrate_retired_model_ids() is True

    saved = json.loads(_subscriptions_path(config_manager).read_text(encoding='utf-8'))
    expected = json.loads(json.dumps(document))
    expected['plans']['bailian_coding_plan']['tiers']['conversation'] = 'qwen3.7-plus'
    assert saved == expected


@pytest.mark.unit
def test_subscription_rule_skips_unknown_tier_names():
    document = {'plans': {'bailian_coding_plan': {'tiers': {'not_a_tier': 'qwen3.5-plus'}}}}

    assert migrate_retired_subscription_models(document) == []
    assert document['plans']['bailian_coding_plan']['tiers'] == {'not_a_tier': 'qwen3.5-plus'}
