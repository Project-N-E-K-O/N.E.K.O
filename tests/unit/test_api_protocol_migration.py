"""One-time provider / protocol choice for old hand-entered ("custom") text slots.

Requests now follow the provider a slot chose instead of guessing it from the
URL. ``migrate_custom_slot_protocols`` gives every old custom slot (no
``{prefix}ModelApiProtocol`` field yet) what its address implied: the named
provider when the URL is that provider's own and the slot keeps its key and
model there (layer 1), else a protocol from the old address rules, with a
one-time notice when only the named provider can restore the old behaviour
(layer 2). All data is synthetic; no network calls are made.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import sys
from pathlib import Path

import pytest

from utils.config_manager.api_protocol_migration import (
    MIGRATION_VERSION,
    NOTICES_FIELD,
    VERSION_FIELD,
    migrate_custom_slot_protocols,
    normalize_migration_notices,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
DEEPSEEK = 'https://api.deepseek.com/v1'


def _book_fields() -> list[str]:
    from utils.api_config_loader import get_config

    return sorted({str(e.get('config_field')) for e in get_config()['api_key_registry'].values()
                   if isinstance(e, dict) and e.get('config_field')})


# Every key book entry holds another key: a slot on a built-in URL cannot keep its
# own key as that provider, so it goes to layer 2. Tests override single entries.
OTHER_BOOK = {field: 'sk-book-key' for field in _book_fields()}


def _custom(prefix='conversation', url=DEEPSEEK, model='deepseek-v4-flash', key='sk-slot', book=True, **extra):
    cfg = dict(OTHER_BOOK) if book else {}
    cfg.update({
        f'{prefix}ModelProvider': 'custom', f'{prefix}ModelUrl': url,
        f'{prefix}ModelId': model, f'{prefix}ModelApiKey': key,
    })
    cfg.update(extra)
    return cfg


# ---------------------------------------------------------------------------
# Layer 1: the URL is a built-in provider's own, the slot keeps key and model
# ---------------------------------------------------------------------------

def test_layer1_switches_to_the_named_provider_and_keeps_url_key_model():
    cfg = _custom(assistApiKeyDeepseek='sk-slot')
    assert migrate_custom_slot_protocols(cfg) is True
    assert cfg['conversationModelProvider'] == 'deepseek'
    assert cfg['conversationModelApiProtocol'] == ''
    assert (cfg['conversationModelUrl'], cfg['conversationModelId'], cfg['conversationModelApiKey']) == (
        DEEPSEEK, 'deepseek-v4-flash', 'sk-slot')
    assert NOTICES_FIELD not in cfg


def test_layer1_never_switches_when_the_key_book_holds_another_key():
    """A named slot takes its key from the key book (and the settings page writes the book
    value into the slot), so a slot whose own key is not the book's stays custom."""
    cfg = _custom(assistApiKeyDeepseek='sk-other-key')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom'
    assert cfg['conversationModelApiProtocol'] == ''
    assert cfg['assistApiKeyDeepseek'] == 'sk-other-key'
    assert cfg[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'deepseek'}]


@pytest.mark.parametrize('book', [None, '', '   '])
def test_layer1_fills_an_empty_key_book_entry_and_switches(book):
    cfg = _custom(book=False, **({'assistApiKeyDeepseek': book} if book is not None else {}))
    assert migrate_custom_slot_protocols(cfg) is True
    assert cfg['conversationModelProvider'] == 'deepseek'
    assert cfg['assistApiKeyDeepseek'] == 'sk-slot'
    assert (cfg['conversationModelUrl'], cfg['conversationModelApiKey']) == (DEEPSEEK, 'sk-slot')
    assert NOTICES_FIELD not in cfg
    # Idempotent: nothing more to do, and the filled entry stays.
    snapshot = copy.deepcopy(cfg)
    assert migrate_custom_slot_protocols(cfg) is False and cfg == snapshot


def test_layer1_second_slot_with_another_key_stays_custom():
    """The first slot fills the book; a later slot with a different key keeps its own."""
    cfg = {**_custom(book=False), **_custom('memory', book=False, key='sk-memory')}
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'deepseek' and cfg['assistApiKeyDeepseek'] == 'sk-slot'
    assert cfg['memoryModelProvider'] == 'custom'
    assert cfg[NOTICES_FIELD] == [{'slot': 'memory', 'provider': 'deepseek'}]


def test_layer1_respects_the_core_key_the_runtime_derives_for_the_book():
    """An empty book entry of the core / assist provider reads coreApiKey at runtime:
    the slot switches only when that is its key, and nothing is written."""
    qwen = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    base = {'coreApi': 'qwen', 'assistApi': 'qwen'}
    cfg = {**base, 'coreApiKey': 'sk-core', **_custom(url=qwen, model='qwen3.8-flash', book=False)}
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom' and 'assistApiKeyQwen' not in cfg
    cfg = {**base, 'coreApiKey': 'sk-slot', **_custom(url=qwen, model='qwen3.8-flash', book=False)}
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'qwen' and 'assistApiKeyQwen' not in cfg


def test_layer1_needs_a_slot_key():
    cfg = _custom(key='', book=False)
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom' and 'assistApiKeyDeepseek' not in cfg


def test_layer1_keeps_the_region_the_slot_is_on():
    us = 'https://dashscope-us.aliyuncs.com/compatible-mode/v1'
    # Without a pin the named provider would move the slot to its primary (intl) region.
    cfg = _custom(url=us, model='qwen3.8-flash', assistApiKeyQwenIntl='sk-slot')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom'
    assert cfg['conversationModelApiProtocol'] == 'dashscope'
    # Explicit caching on that DashScope host needs the named provider.
    assert cfg[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'qwen_intl'}]
    # Pinned on that region: the named provider keeps it.
    cfg = _custom(url=us, model='qwen3.8-flash', assistApiKeyQwenIntl='sk-slot',
                  resolvedProviderUrls={'assist:qwen_intl': us})
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'qwen_intl'


def test_layer1_fixed_model_provider_only_with_its_own_model():
    kimi = 'https://api.kimi.com/coding'
    cfg = _custom(url=kimi, model='kimi-for-coding', assistApiKeyKimiCode='sk-slot')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'kimi_code'
    cfg = _custom(url=kimi, model='some-other-model', assistApiKeyKimiCode='sk-slot')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom'
    # The Messages API is kept, and the runtime keeps Kimi Code's dialect on its
    # coding endpoint (the named provider does not offer every model): no notice.
    assert cfg['conversationModelApiProtocol'] == 'anthropic'
    assert NOTICES_FIELD not in cfg


def test_layer1_ignores_subscription_only_and_free_providers():
    cfg = _custom(url='https://www.lanlan.tech/text/v1', model='free-model', key='free-access')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom'


# ---------------------------------------------------------------------------
# Layer 2: the old address rules pick a protocol (and a notice)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('url,protocol,notice', [
    ('https://api.anthropic.com/v1', 'anthropic', None),
    ('https://api.kimi.com/coding', 'anthropic', ''),
    ('https://api.kimi.ai/coding/', 'anthropic', ''),
    ('https://generativelanguage.googleapis.com/v1beta/openai/', 'gemini', None),
    ('https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/l/endpoints/openapi', 'gemini', None),
    # On a DashScope host explicit caching needs the named provider: notice.
    ('https://dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope', 'qwen'),
    ('https://dashscope-intl.aliyuncs.com/compatible-mode/v1', 'dashscope', 'qwen_intl'),
    ('https://coding.dashscope.aliyuncs.com/v1', 'dashscope', 'bailian_coding_plan'),
    ('https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1', 'dashscope', 'bailian_token_plan'),
    ('https://ws123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1', 'dashscope', 'qwen'),
    # A relay never had explicit caching: nothing lost, no notice.
    ('https://relay.example.test/dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope', None),
    ('https://api.deepseek.com/v1', '', 'deepseek'),
    ('https://relay.example.test/api.deepseek.com/v1', '', 'deepseek'),
    ('https://open.bigmodel.cn/api/paas/v4', '', 'glm'),
    # International rows: the provider in the dropdown has only the domestic address.
    ('https://api.z.ai/api/paas/v4', '', ''),
    ('https://api.siliconflow.cn/v1', '', 'silicon'),
    ('https://api.siliconflow.com/v1', '', ''),
    ('https://api.moonshot.cn/v1', '', 'kimi'),
    ('https://opencode.ai/inference/go/openai/v1', '', 'opencode_go'),
    ('https://opencode.ai/zen/v1', '', 'opencode_go'),
    ('https://router.requesty.ai/v1', '', 'requesty'),
    ('https://router.eu.requesty.ai/v1', '', 'requesty'),
    ('https://api.opper.ai/v3/compat', '', 'opper'),
    ('https://api.orcarouter.ai/v1', '', 'orcarouter'),
    ('https://api.atlascloud.ai/v1', '', 'atlascloud'),
    ('https://api.martllm.com/v1', '', 'martllm'),
    ('https://api.atlara.ai/v1', '', 'atlara'),
    ('https://tokenhub.tencentmaas.com/plan/v3', '', 'tencent_token_plan'),
    ('https://ollama.com/v1', '', 'ollama_cloud'),
    ('https://openrouter.ai/api/v1', '', 'openrouter'),
    ('https://api.openai.com/v1', '', 'openai'),
    ('https://ark.cn-beijing.volces.com/api/v3', '', 'doubao'),
    ('https://ark.cn-beijing.volces.com/api/v1/systemone', '', 'doubao'),
    ('https://api.stepfun.com/v1', '', 'step'),
    ('https://relay.example.test/api.anthropic.com/v1', '', 'claude'),
    # Rows that behaved like no row at all, and unknown addresses: silently "".
    ('https://api.stepfun.com/step_plan/v1', '', None),
    ('https://ark.cn-beijing.volces.com/api/coding/v3', '', None),
    ('https://api.x.ai/v1', '', None),
    ('http://127.0.0.1:8080/v1', '', None),
    ('https://llm.example.test/v1', '', None),
])
def test_layer2_maps_every_recognised_legacy_address(url, protocol, notice):
    cfg = _custom(url=url, model='m')
    assert migrate_custom_slot_protocols(cfg) is True
    assert cfg['conversationModelProvider'] == 'custom'
    assert cfg['conversationModelApiProtocol'] == protocol
    assert cfg.get(NOTICES_FIELD, []) == ([{'slot': 'conversation', 'provider': notice}] if notice else [])


def test_custom_slot_without_an_address_gets_the_default_silently():
    cfg = {'decisionModelProvider': 'custom', 'decisionModelUrl': '', 'decisionModelId': ''}
    migrate_custom_slot_protocols(cfg)
    assert cfg['decisionModelApiProtocol'] == '' and NOTICES_FIELD not in cfg


# ---------------------------------------------------------------------------
# Scope, idempotence, notices
# ---------------------------------------------------------------------------

def test_only_custom_slots_without_a_chosen_protocol():
    cfg = {
        **_custom('agent', url='https://api.anthropic.com/v1', agentModelApiProtocol='chat_template'),
        'recognitionModelProvider': 'deepseek', 'recognitionModelUrl': DEEPSEEK,
        'ttsModelProvider': 'custom', 'ttsModelUrl': 'https://dashscope.aliyuncs.com/api/v1',
    }
    before = copy.deepcopy(cfg)
    assert migrate_custom_slot_protocols(cfg) is True
    assert cfg == {**before, VERSION_FIELD: MIGRATION_VERSION}


def test_the_first_releases_empty_protocol_is_still_migrated():
    # The first protocol release saved "" for every slot, and its "" still meant
    # "guess from the address": until the version is recorded, "" is migrated.
    cfg = _custom('memory', url='https://api.anthropic.com/v1', memoryModelApiProtocol='')
    migrate_custom_slot_protocols(cfg)
    assert cfg['memoryModelApiProtocol'] == 'anthropic' and cfg[VERSION_FIELD] == MIGRATION_VERSION


def test_a_later_empty_protocol_is_kept():
    cfg = _custom('memory', url='https://api.anthropic.com/v1', memoryModelApiProtocol='',
                  **{VERSION_FIELD: MIGRATION_VERSION})
    before = copy.deepcopy(cfg)
    assert migrate_custom_slot_protocols(cfg) is False
    assert cfg == before


def test_a_new_custom_slot_after_migration_is_left_alone():
    cfg = {VERSION_FIELD: MIGRATION_VERSION, **_custom(url='https://api.anthropic.com/v1')}
    assert migrate_custom_slot_protocols(cfg) is False
    assert 'conversationModelApiProtocol' not in cfg


@pytest.mark.parametrize('url', ['https://[bad', 'http://[::1', 'http://[broken/v1'])
def test_a_malformed_address_is_migrated_like_an_unknown_one(url):
    cfg = {**_custom(url=url), **_custom('vision', url=url, book=False)}
    assert migrate_custom_slot_protocols(cfg) is True
    assert cfg['conversationModelApiProtocol'] == '' and cfg['visionModelApiProtocol'] == ''
    assert NOTICES_FIELD not in cfg


@pytest.mark.parametrize('url,protocol', [
    ('https://api.anthropic.com/v1', 'anthropic'),
    ('https://generativelanguage.googleapis.com/v1beta/openai', 'gemini'),
    ('https://dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope'),
    (DEEPSEEK, ''),
    ('https://llm.example.test/v1', ''),
])
def test_old_custom_vision_slot_gets_the_protocol_without_a_notice(url, protocol):
    # No settings card shows the vision slot: layer 2 only, never a notice, never a provider switch.
    cfg = _custom('vision', url=url, book=False)
    migrate_custom_slot_protocols(cfg)
    assert cfg['visionModelApiProtocol'] == protocol
    assert cfg['visionModelProvider'] == 'custom' and NOTICES_FIELD not in cfg


def test_layer1_never_replaces_the_key_another_named_slot_runs_on():
    # The book is empty, so the memory slot (already DeepSeek) runs on its own key;
    # writing the conversation slot's key into the book would replace it.
    cfg = _custom(book=False, key='sk-a', memoryModelProvider='deepseek', memoryModelUrl=DEEPSEEK,
                  memoryModelApiKey='sk-b')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'custom'
    assert 'assistApiKeyDeepseek' not in cfg
    assert cfg[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'deepseek'}]


def test_layer1_switches_when_the_other_named_slot_has_the_same_key():
    cfg = _custom(book=False, key='sk-a', memoryModelProvider='deepseek', memoryModelUrl=DEEPSEEK,
                  memoryModelApiKey='sk-a')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelProvider'] == 'deepseek'
    assert cfg['assistApiKeyDeepseek'] == 'sk-a'


def test_coding_plan_host_notice_names_the_coding_plan():
    cfg = _custom(url='https://coding.dashscope.aliyuncs.com/v1', model='qwen3.8-flash')
    migrate_custom_slot_protocols(cfg)
    assert cfg['conversationModelApiProtocol'] == 'dashscope'
    assert cfg[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'bailian_coding_plan'}]


@pytest.mark.parametrize('url', [
    'https://open.bigmodel.cn/api/coding/paas/v4',
    'https://api.z.ai/api/coding/paas/v4',
])
@pytest.mark.parametrize('prefix,notice', [
    ('memory', 'glm_coding_plan'),
    ('agent', 'glm_coding_plan'),
    # GLM Coding Plan has no conversation / game_main tier: no notice, and never
    # the general GLM provider (its pay-as-you-go address).
    ('conversation', None),
    ('gameMain', None),
])
def test_glm_coding_plan_addresses_notice_the_plan_only_where_it_has_the_tier(url, prefix, notice):
    cfg = _custom(prefix=prefix, url=url, model='glm-5')
    migrate_custom_slot_protocols(cfg)
    assert cfg[f'{prefix}ModelProvider'] == 'custom'
    assert cfg[f'{prefix}ModelApiProtocol'] == ''
    expected = [{'slot': prefix, 'provider': notice}] if notice else []
    assert cfg.get(NOTICES_FIELD, []) == expected


def test_plan_notice_skips_a_slot_the_plan_does_not_cover():
    # No plan has a decision tier.
    cfg = _custom(prefix='decision', url='https://coding.dashscope.aliyuncs.com/v1', model='qwen3.8-flash')
    migrate_custom_slot_protocols(cfg)
    assert cfg['decisionModelApiProtocol'] == 'dashscope'
    assert NOTICES_FIELD not in cfg


def test_every_legacy_router_host_names_its_provider():
    from utils.config_manager.legacy_endpoint_dialect import (
        LEGACY_ROUTER_REASONING_BY_HOST,
        legacy_provider_hint,
    )

    missing = [host for host in LEGACY_ROUTER_REASONING_BY_HOST if not legacy_provider_hint(f'https://{host}/v1')]
    assert not missing


def test_every_text_slot_prefix_is_migrated():
    from config.providers import API_PROTOCOL_SLOT_PREFIXES

    cfg = {}
    for prefix in API_PROTOCOL_SLOT_PREFIXES:
        cfg.update(_custom(prefix, url='https://api.anthropic.com/v1', model='claude-sonnet-5-5'))
    migrate_custom_slot_protocols(cfg)
    assert {cfg[f'{p}ModelApiProtocol'] for p in API_PROTOCOL_SLOT_PREFIXES} == {'anthropic'}


def test_idempotent_and_notice_recorded_once():
    cfg = {**_custom(), **_custom('memory', url='https://api.moonshot.cn/v1', model='kimi-k3')}
    assert migrate_custom_slot_protocols(cfg) is True
    first = copy.deepcopy(cfg)
    assert migrate_custom_slot_protocols(cfg) is False
    assert cfg == first

    assert cfg[NOTICES_FIELD] == [
        {'slot': 'conversation', 'provider': 'deepseek'}, {'slot': 'memory', 'provider': 'kimi'},
    ]
    # Saved with the notices cleared and the protocols reset to "": nothing comes back.
    cfg.pop(NOTICES_FIELD)
    cfg['conversationModelApiProtocol'] = cfg['memoryModelApiProtocol'] = ''
    assert migrate_custom_slot_protocols(cfg) is False and NOTICES_FIELD not in cfg


def test_existing_notices_are_kept_and_not_duplicated():
    cfg = {**_custom(), NOTICES_FIELD: [{'slot': 'conversation', 'provider': 'deepseek'}, 'junk']}
    migrate_custom_slot_protocols(cfg)
    assert cfg[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'deepseek'}]


def test_notice_normalization():
    assert normalize_migration_notices(None) == []
    assert normalize_migration_notices([
        {'slot': 'conversation', 'provider': 'deepseek'}, {'slot': 'conversation', 'provider': 'deepseek'},
        {'slot': 'tts', 'provider': 'x'}, {'slot': 'memory'}, 7,
    ]) == [{'slot': 'conversation', 'provider': 'deepseek'}]


def test_non_dict_input_is_left_alone():
    assert migrate_custom_slot_protocols(None) is False
    assert migrate_custom_slot_protocols([]) is False


# ---------------------------------------------------------------------------
# Readers, startup persistence, the settings page round trip
# ---------------------------------------------------------------------------

@pytest.fixture()
def config_manager(clean_user_data_dir):
    from utils.config_manager import get_config_manager, read_cache

    cm = get_config_manager('N.E.K.O')
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    path = cm.config_dir / 'core_config.json'
    saved = path.read_bytes() if path.exists() else None
    try:
        yield cm
    finally:
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(saved)
        cm._core_config_cache = None
        read_cache.invalidate()


def _write(cm, data):
    cm.save_json_config('core_config.json', data)
    cm._core_config_cache = None


_BASE = {'coreApi': 'qwen', 'assistApi': 'qwen', 'coreApiKey': 'sk-core', 'assistApiKeyQwen': 'sk-core',
         'enableCustomApi': True}


def test_readers_see_the_migration_before_it_is_persisted(config_manager):
    _write(config_manager, {**_BASE, **_custom(assistApiKeyDeepseek='sk-slot'),
                            **_custom('memory', url='https://api.anthropic.com/v1', model='claude-sonnet-5-5', book=False)})
    conv = config_manager.get_model_api_config('conversation')
    assert conv['api_protocol'] == 'deepseek' and conv['api_key'] == 'sk-slot'
    memory = config_manager.get_model_api_config('memory')
    assert (memory['provider_type'], memory['api_protocol']) == ('anthropic', 'anthropic')
    # Nothing written yet.
    assert 'conversationModelApiProtocol' not in config_manager.load_json_config('core_config.json', {})


def test_startup_persists_once(config_manager):
    _write(config_manager, {**_BASE, **_custom(url='https://api.moonshot.cn/v1', model='kimi-k3')})
    assert config_manager.migrate_renamed_tiers() is True
    saved = config_manager.load_json_config('core_config.json', {})
    assert saved['conversationModelApiProtocol'] == ''
    assert saved[NOTICES_FIELD] == [{'slot': 'conversation', 'provider': 'kimi'}]
    assert config_manager.migrate_renamed_tiers() is False
    assert config_manager.load_json_config('core_config.json', {}) == saved


def test_a_failed_persist_is_harmless(config_manager, monkeypatch):
    from utils.config_manager import core_config as cc

    _write(config_manager, {**_BASE, **_custom(url='https://api.anthropic.com/v1', model='claude-sonnet-5-5')})

    def _fail(*_a, **_k):
        raise OSError('locked')

    monkeypatch.setattr(cc, 'update_json_config', _fail)
    monkeypatch.setattr(cc, '_OPENCLAW_MIGRATION_RETRY_DELAY_S', 0)
    assert config_manager.migrate_renamed_tiers() is False
    assert config_manager.get_model_api_config('conversation')['api_protocol'] == 'anthropic'


@pytest.fixture()
def core_config_router(monkeypatch):
    from main_routers.config_router import core_config

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(core_config, 'get_session_manager', lambda: {})
    monkeypatch.setattr(core_config, 'get_initialize_character_data', lambda: _noop)
    monkeypatch.setattr(core_config, 'ensure_default_yui_voice_for_free_api', _noop)
    monkeypatch.setattr(core_config, '_auto_resolve_provider_urls_for_save', _noop)

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return None

    import httpx

    monkeypatch.setattr(httpx, 'AsyncClient', _FakeAsyncClient)
    return core_config


class _FakeRequest:
    def __init__(self, payload):
        from types import SimpleNamespace

        from starlette.datastructures import Headers

        from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

        self._payload = payload
        self.method = 'POST'
        self.base_url = 'http://testserver/'
        self.url = SimpleNamespace(path='/api/config/core_api')
        self.headers = Headers({'content-type': 'application/json', 'origin': 'http://testserver',
                                'x-csrf-token': AUTOSTART_CSRF_TOKEN})

    async def json(self):
        return self._payload


def test_settings_page_shows_the_notice_once_and_save_clears_it(config_manager, core_config_router):
    _write(config_manager, {**_BASE, **_custom(url='https://api.moonshot.cn/v1', model='kimi-k3')})
    shown = asyncio.run(core_config_router.get_core_config_api())
    assert shown['apiProtocolMigrationNotices'] == [{'slot': 'conversation', 'provider': 'kimi'}]
    assert shown['conversationModelApiProtocol'] == ''
    payload = {k: v for k, v in shown.items() if k not in ('success', 'error')}
    payload['apiProtocolMigrationNotices'] = []
    assert asyncio.run(core_config_router.update_core_config(_FakeRequest(payload)))['success'] is True
    saved = config_manager.load_json_config('core_config.json', {})
    assert NOTICES_FIELD not in saved
    assert saved['conversationModelApiProtocol'] == '' and saved['conversationModelApiKey'] == 'sk-slot'
    # A user's "" is never migrated again, and no notice comes back.
    assert asyncio.run(core_config_router.get_core_config_api())['apiProtocolMigrationNotices'] == []


def test_save_drops_the_notice_once_the_slot_left_custom(config_manager, core_config_router):
    # The user picked the suggested provider; the notice box was hidden so it was
    # posted back unseen. It must not come back if the slot is custom again later.
    _write(config_manager, {**_BASE, **_custom(url='https://api.moonshot.cn/v1', model='kimi-k3')})
    shown = asyncio.run(core_config_router.get_core_config_api())
    assert shown['apiProtocolMigrationNotices'] == [{'slot': 'conversation', 'provider': 'kimi'}]
    payload = {k: v for k, v in shown.items() if k not in ('success', 'error')}
    payload['conversationModelProvider'] = 'kimi'
    assert asyncio.run(core_config_router.update_core_config(_FakeRequest(payload)))['success'] is True
    assert NOTICES_FIELD not in config_manager.load_json_config('core_config.json', {})

    # A save that leaves the notices out (an older page) still drops the stale one.
    _write(config_manager, {**_BASE, **_custom(url='https://api.moonshot.cn/v1', model='kimi-k3'),
                            'apiProtocolMigrationVersion': 1,
                            NOTICES_FIELD: [{'slot': 'conversation', 'provider': 'kimi'}],
                            'conversationModelProvider': 'kimi'})
    shown = asyncio.run(core_config_router.get_core_config_api())
    payload = {k: v for k, v in shown.items() if k not in ('success', 'error', NOTICES_FIELD)}
    assert asyncio.run(core_config_router.update_core_config(_FakeRequest(payload)))['success'] is True
    assert NOTICES_FIELD not in config_manager.load_json_config('core_config.json', {})


def test_save_accepts_the_new_protocol_values(config_manager, core_config_router):
    _write(config_manager, {**_BASE, **_custom(url='https://gateway.example.test/v1', model='m')})
    shown = asyncio.run(core_config_router.get_core_config_api())
    payload = {k: v for k, v in shown.items() if k not in ('success', 'error')}
    for value in ('anthropic', 'gemini', 'dashscope', 'chat_template', 'bogus'):
        payload['conversationModelApiProtocol'] = value
        assert asyncio.run(core_config_router.update_core_config(_FakeRequest(payload)))['success'] is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved['conversationModelApiProtocol'] == ('' if value == 'bogus' else value)


# ---------------------------------------------------------------------------
# After migration the requests are what the address used to give them
# ---------------------------------------------------------------------------

def _dialect_tests():
    spec = importlib.util.spec_from_file_location(
        '_dialect_reference', REPO / 'tests/unit/test_api_dialect_by_provider.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault('_dialect_reference', module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('provider', ['deepseek', 'glm', 'silicon', 'kimi', 'qwen', 'opper', 'atlascloud',
                                      'orcarouter', 'requesty', 'martllm', 'atlara', 'openai', 'doubao', 'step'])
def test_layer1_requests_equal_the_old_address_requests(config_manager, provider):
    from utils.api_config_loader import get_assist_api_profiles, get_config

    ref = _dialect_tests()
    url = get_assist_api_profiles()[provider]['OPENROUTER_URL']
    field = get_config()['api_key_registry'][provider]['config_field']
    _write(config_manager, {**_BASE, **_custom(url=url, model='m', key='sk-slot'), field: 'sk-slot'})
    cfg = config_manager.get_model_api_config('conversation')
    assert (cfg['api_protocol'], cfg['base_url'], cfg['api_key']) == (provider, url, 'sk-slot')
    assert not ref._mismatches(cfg['api_protocol'], url)


@pytest.mark.parametrize('url,body_cache', [
    ('https://api.anthropic.com/v1', True),
    ('https://generativelanguage.googleapis.com/v1beta/openai/', True),
    ('https://dashscope.aliyuncs.com/compatible-mode/v1', False),
    ('https://dashscope-intl.aliyuncs.com/compatible-mode/v1', False),
])
def test_layer2_requests_equal_the_old_address_requests(config_manager, url, body_cache):
    """No key in the key book: the slot stays custom with the protocol its address implied.
    Everything the official address got is kept, except DashScope body-level cache_control."""
    from utils.genai_route import is_native_genai_route
    from utils.llm_client import ChatAnthropic, create_chat_llm
    from utils.config_manager import legacy_endpoint_dialect as legacy

    ref = _dialect_tests()
    _write(config_manager, {**_BASE, 'assistApiKeyQwen': '', **_custom(url=url, model='qwen3.8-flash')})
    cfg = config_manager.get_model_api_config('conversation')
    assert not ref._mismatches(cfg['api_protocol'], url, body_cache=body_cache)
    assert is_native_genai_route('m', url, dialect=cfg['api_protocol']) is legacy.legacy_is_native_genai_url(url)
    llm = create_chat_llm(cfg['model'], cfg['base_url'], cfg['api_key'], provider_type=cfg['provider_type'],
                          api_protocol=cfg['api_protocol'])
    try:
        assert isinstance(llm, ChatAnthropic) is legacy.legacy_is_anthropic_endpoint(url)
        if isinstance(llm, ChatAnthropic):
            assert llm.base_url == legacy.legacy_normalize_anthropic_sdk_base_url(url)
    finally:
        llm.close()


@pytest.mark.parametrize('url,model', [
    ('https://api.kimi.ai/coding', 'kimi-for-coding'),   # international: the named provider has only .com
    ('https://api.kimi.com/coding/', 'k3.1-pro'),        # a model the fixed-model provider does not offer
])
def test_kimi_code_slot_that_cannot_switch_keeps_kimi_code_requests(config_manager, url, model):
    """Layer 1 cannot move these to the named Kimi Code provider; the custom anthropic
    slot still sends what the address gave it before (coding User-Agent included)."""
    from utils.llm_client import ChatAnthropic, create_chat_llm
    from utils.config_manager import legacy_endpoint_dialect as legacy

    ref = _dialect_tests()
    _write(config_manager, {**_BASE, **_custom(url=url, model=model)})
    cfg = config_manager.get_model_api_config('conversation')
    assert config_manager.get_core_config().get('conversationModelApiProtocol', 'anthropic') == 'anthropic'
    assert (cfg['api_protocol'], cfg['provider_type']) == ('kimi_code', 'anthropic')
    assert not ref._mismatches(cfg['api_protocol'], url)
    llm = create_chat_llm(cfg['model'], cfg['base_url'], cfg['api_key'], provider_type=cfg['provider_type'],
                          api_protocol=cfg['api_protocol'])
    try:
        assert isinstance(llm, ChatAnthropic)
        assert llm.base_url == legacy.legacy_normalize_anthropic_sdk_base_url(url)
        headers = {str(k).lower(): v for k, v in dict(llm._client.default_headers).items()}
        assert headers.get('user-agent') == 'claude-code/0.1.0'
    finally:
        llm.close()


@pytest.mark.parametrize('url', ['https://gateway.example.test/v1', 'https://api.kimi.com/other'])
def test_custom_anthropic_elsewhere_is_not_kimi_code(config_manager, url):
    _write(config_manager, {**_BASE, **_custom(url=url, model='m', conversationModelApiProtocol='anthropic')})
    assert config_manager.get_model_api_config('conversation')['api_protocol'] == 'anthropic'


def test_filled_key_book_entry_is_read_and_persisted(config_manager):
    _write(config_manager, {**_BASE, **_custom(book=False)})
    cfg = config_manager.get_model_api_config('conversation')
    assert (cfg['api_protocol'], cfg['api_key'], cfg['base_url']) == ('deepseek', 'sk-slot', DEEPSEEK)
    assert config_manager.migrate_renamed_tiers() is True
    saved = config_manager.load_json_config('core_config.json', {})
    assert saved['assistApiKeyDeepseek'] == 'sk-slot' and saved['conversationModelProvider'] == 'deepseek'
    assert config_manager.migrate_renamed_tiers() is False


# ---------------------------------------------------------------------------
# Plugin manual slots (plugin_models.json)
# ---------------------------------------------------------------------------

class _PluginManager:
    def __init__(self, root):
        self.config_dir = root

    def get_runtime_config_path(self, filename):
        return self.config_dir / filename

    def save_json_config(self, filename, data):
        from utils.file_utils import atomic_write_json

        atomic_write_json(self.get_runtime_config_path(filename), data)


@pytest.fixture(autouse=True)
def _plain_plugin_writes(monkeypatch):
    from contextlib import contextmanager

    import utils.cloudsave_runtime as cloudsave

    @contextmanager
    def _writable(*_a, **_k):
        yield

    monkeypatch.setattr(cloudsave, 'cloudsave_writable_transaction', _writable)


def _plugin_slot(url, protocol='openai_chat'):
    return {'name': 'Own', 'protocol': protocol, 'base_url': url, 'model': 'qwen3.8-flash', 'api_key': 'sk'}


def _write_plugin(root, slots, **extra):
    import json

    (root / 'plugin_models.json').write_text(json.dumps({'schema_version': 1, 'slots': slots, **extra}))


@pytest.mark.parametrize('url,expected', [
    ('https://dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope'),
    ('https://ws1.cn-beijing.maas.aliyuncs.com/compatible-mode/v1', 'dashscope'),
    ('https://relay.example.test/dashscope.aliyuncs.com/compatible-mode/v1', 'dashscope'),
    # Plugin slots name no provider: other recognised addresses are left as they are.
    ('https://api.deepseek.com/v1', 'openai_chat'),
    ('https://open.bigmodel.cn/api/paas/v4', 'openai_chat'),
    ('https://llm.example.test/v1', 'openai_chat'),
])
def test_plugin_manual_openai_slots_on_dashscope_get_the_dashscope_protocol(tmp_path, url, expected):
    from plugin.server.infrastructure.model_config_store import ModelConfigStore

    slot_id = 'slot_' + '1' * 32
    _write_plugin(tmp_path, {slot_id: _plugin_slot(url)})
    store = ModelConfigStore(_PluginManager(tmp_path))
    assert store.read().slots[slot_id].protocol == expected
    # Persisted with the next save, together with the migration marker.
    store.update(lambda config: None)
    import json

    saved = json.loads((tmp_path / 'plugin_models.json').read_text())
    assert saved['slots'][slot_id]['protocol'] == expected and saved['protocol_migration_version'] == 1


def test_plugin_migration_runs_once_and_keeps_a_later_choice(tmp_path):
    from plugin.server.infrastructure.model_config_store import ModelConfigStore

    slot_id = 'slot_' + '1' * 32
    dashscope = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    _write_plugin(tmp_path, {slot_id: _plugin_slot(dashscope)})
    store = ModelConfigStore(_PluginManager(tmp_path))

    def _pick_openai_chat(config):
        config.slots[slot_id].protocol = 'openai_chat'

    store.update(_pick_openai_chat)
    assert store.read().slots[slot_id].protocol == 'openai_chat'
    # Other protocols and host-follow slots are never touched.
    _write_plugin(tmp_path, {slot_id: _plugin_slot(dashscope, 'anthropic_messages')})
    assert store.read().slots[slot_id].protocol == 'anthropic_messages'
    # A document saved before any slot existed (no file) never migrates later slots.
    (tmp_path / 'plugin_models.json').unlink()
    store.update(lambda config: config.slots.update(
        {slot_id: __import__('plugin.server.domain.model_config', fromlist=['ModelSlot']).ModelSlot(
            **_plugin_slot(dashscope))}))
    assert store.read().slots[slot_id].protocol == 'openai_chat'
