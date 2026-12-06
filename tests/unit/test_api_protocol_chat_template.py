"""Interface protocol of custom API slots: the ``chat_template`` thinking switch.

A custom slot may pick ``chat_template`` (llama.cpp / vLLM / SGLang). Those
engines read the thinking switch only from
``chat_template_kwargs.enable_thinking``; this writes it there: False on
regular turns, True on Focus turns. Every other slot (the default protocol)
must send exactly what it sent before the setting existed, so most tests here
compare against the request the pre-existing code path builds.

All data is synthetic; no network calls are made.
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../../')))

from config.providers import (
    API_PROTOCOL_CHAT_TEMPLATE,
    API_PROTOCOL_SLOT_PREFIXES,
    API_PROTOCOLS,
    MODELS_EXTRA_BODY_MAP,
    apply_api_protocol_thinking,
    focus_extra_body,
    get_extra_body,
    normalize_api_protocol,
    rewrite_router_reasoning,
)

REPO = Path(__file__).resolve().parents[2]
LOCAL = 'http://127.0.0.1:8081/v1'
MESSAGES = [{'role': 'user', 'content': 'Synthetic test'}]


# ---------------------------------------------------------------------------
# The rewrite itself
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.parametrize('protocol', ['', None, 'openai', 'CHAT-TEMPLATE', 'anthropic', 'gemini', 'dashscope'])
def test_other_protocols_return_the_input_object(protocol):
    """Only chat_template rewrites; anything else (PR1 values and unknown ones) is a no-op."""
    for body in (None, {}, {'enable_thinking': False}, {'thinking': {'type': 'disabled'}}):
        assert apply_api_protocol_thinking(protocol, body) is body
        assert apply_api_protocol_thinking(protocol, body, thinking_on=True) is body


@pytest.mark.unit
def test_normalize_api_protocol():
    assert normalize_api_protocol(' Chat_Template ') == API_PROTOCOL_CHAT_TEMPLATE
    for value in ('anthropic', 'gemini', 'dashscope'):
        assert normalize_api_protocol(f' {value.title()} ') == value
    # Provider keys are request dialects, never stored protocols.
    for value in (None, '', 'openai', 'deepseek', 'claude', 42):
        assert normalize_api_protocol(value) == ''


@pytest.mark.unit
@pytest.mark.parametrize('thinking_on', [False, True])
def test_chat_template_writes_the_turn_mode(thinking_on):
    """Regular turn → False, Focus turn → True; nothing else is added."""
    for body in (None, {}):
        out = apply_api_protocol_thinking('chat_template', body, thinking_on=thinking_on)
        assert out == {'chat_template_kwargs': {'enable_thinking': thinking_on}}


@pytest.mark.unit
def test_explicit_top_level_switch_wins_and_stays():
    """A registered model's own ``enable_thinking`` is the explicit one and is kept at the top level."""
    body = {'enable_thinking': True, 'top_k': 5}
    out = apply_api_protocol_thinking('chat_template', body, thinking_on=False)
    assert out == {'enable_thinking': True, 'top_k': 5, 'chat_template_kwargs': {'enable_thinking': True}}


@pytest.mark.unit
def test_existing_kwargs_are_not_overwritten():
    """Caller kwargs survive; an ``enable_thinking`` already inside them beats everything."""
    body = {'enable_thinking': False, 'chat_template_kwargs': {'enable_thinking': True, 'reasoning_effort': 'low'}}
    out = apply_api_protocol_thinking('chat_template', body, thinking_on=False)
    assert out['chat_template_kwargs'] == {'enable_thinking': True, 'reasoning_effort': 'low'}
    assert out['enable_thinking'] is False

    body = {'chat_template_kwargs': {'custom_flag': 1}}
    out = apply_api_protocol_thinking('chat_template', body, thinking_on=True)
    assert out['chat_template_kwargs'] == {'custom_flag': 1, 'enable_thinking': True}


@pytest.mark.unit
def test_input_is_never_mutated():
    body = {'enable_thinking': False, 'chat_template_kwargs': {'custom_flag': 1}, 'nested': {'a': [1]}}
    snapshot = copy.deepcopy(body)
    out = apply_api_protocol_thinking('chat_template', body, thinking_on=True)
    assert body == snapshot
    assert out is not body and out['chat_template_kwargs'] is not body['chat_template_kwargs']


@pytest.mark.unit
def test_foreign_kwargs_shape_is_left_alone():
    body = {'chat_template_kwargs': 'caller-owned'}
    assert apply_api_protocol_thinking('chat_template', body) is body


@pytest.mark.unit
def test_protocol_never_comes_from_the_address_or_model():
    """The decision takes no URL and no model name: it is the user's explicit pick only."""
    params = set(inspect.signature(apply_api_protocol_thinking).parameters)
    assert params == {'api_protocol', 'body', 'thinking_on'}
    assert set(inspect.signature(normalize_api_protocol).parameters) == {'value'}
    for fn in (apply_api_protocol_thinking, normalize_api_protocol):
        names = set(fn.__code__.co_names) | set(fn.__code__.co_varnames)
        assert not names & {'urlsplit', 'hostname', 'base_url', 'model', 'resolve_router_model',
                            'router_reasoning_config', 'same_endpoint'}, fn.__name__
        consts = {c for c in fn.__code__.co_consts if isinstance(c, str)}
        assert not any(host in c for c in consts for host in ('localhost', '127.0.0.1', '://')), fn.__name__


# ---------------------------------------------------------------------------
# Hook point 1: ChatOpenAI._params (create_chat_llm)
# ---------------------------------------------------------------------------

def _params(model, base_url, *, api_protocol=None, thinking_on=False, **overrides):
    from utils.llm_client import create_chat_llm

    kwargs = {}
    if api_protocol is not None:
        kwargs['api_protocol'] = api_protocol
    if thinking_on:
        kwargs['thinking_on'] = True
    client = create_chat_llm(model, base_url, 'test-key', max_completion_tokens=256, **kwargs)
    try:
        return client._params(MESSAGES, **overrides)
    finally:
        client.close()


# Synthetic endpoints of each wire dialect family, including router hosts whose
# reasoning rewrite runs before the protocol step.
_ENDPOINTS = [
    'https://dashscope.aliyuncs.com/compatible-mode/v1',
    'https://api.deepseek.com/v1',
    'https://open.bigmodel.cn/api/paas/v4',
    'https://api.siliconflow.cn/v1',
    'https://api.moonshot.cn/v1',
    'https://openrouter.ai/api/v1',
    'https://api.opper.ai/v3/compat',
    'https://router.requesty.ai/v1',
    LOCAL,
]


@pytest.mark.unit
@pytest.mark.parametrize('base_url', _ENDPOINTS)
@pytest.mark.parametrize('model', sorted(MODELS_EXTRA_BODY_MAP))
def test_default_protocol_sends_what_it_sent_before(model, base_url):
    """Without chat_template the body equals the pre-existing computation, regular and Focus turns alike.

    The expected extra_body is built only from the registry and the router rewrite
    (the code path that existed before), so any byte the protocol step added would
    show up here. The full request is also identical to a client made without the
    new arguments, and serialises to the same bytes.
    """
    # A client without a dialect (no provider chosen) gets the provider-neutral rows.
    regular_expected, regular_effort = rewrite_router_reasoning('', model, get_extra_body(model, '') or {})
    focus = focus_extra_body(model, '')
    focus_expected, focus_effort = rewrite_router_reasoning('', model, focus)
    for protocol in (None, ''):
        regular = _params(model, base_url, api_protocol=protocol)
        assert regular.get('extra_body') == (regular_expected or None)
        assert regular.get('reasoning_effort') == regular_effort
        focused = _params(model, base_url, api_protocol=protocol, extra_body=focus)
        assert focused.get('extra_body') == (focus_expected or None)
        assert focused.get('reasoning_effort') == focus_effort
        assert 'chat_template_kwargs' not in json.dumps(regular) + json.dumps(focused)
    assert json.dumps(_params(model, base_url), sort_keys=True) == json.dumps(
        _params(model, base_url, api_protocol=''), sort_keys=True)
    # A Focus marker on a default-protocol client changes nothing either.
    assert _params(model, base_url, extra_body=focus, thinking_on=True) == _params(model, base_url, extra_body=focus)


@pytest.mark.unit
def test_chat_template_regular_and_focus_turns():
    """An unregistered local GGUF id: False on a regular turn, True when the call says Focus."""
    regular = _params('qwen3.5-4b', LOCAL, api_protocol='chat_template')
    assert regular['extra_body'] == {'chat_template_kwargs': {'enable_thinking': False}}
    focused = _params('qwen3.5-4b', LOCAL, api_protocol='chat_template',
                      extra_body=focus_extra_body('qwen3.5-4b', LOCAL), thinking_on=True)
    assert focused['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}}
    # A client made for a Focus turn (proactive chat) carries the mode itself.
    made_for_focus = _params('qwen3.5-4b', LOCAL, api_protocol='chat_template', thinking_on=True)
    assert made_for_focus['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}}
    assert 'thinking_on' not in json.dumps(focused)


@pytest.mark.unit
def test_chat_template_keeps_a_registered_models_own_knob():
    """qwen-flash is registered with enable_thinking False/True: the template switch mirrors it."""
    regular = _params('qwen-flash', LOCAL, api_protocol='chat_template')
    assert regular['extra_body'] == {'enable_thinking': False, 'chat_template_kwargs': {'enable_thinking': False}}
    focused = _params('qwen-flash', LOCAL, api_protocol='chat_template',
                      extra_body=focus_extra_body('qwen-flash', LOCAL), thinking_on=True)
    assert focused['extra_body'] == {'enable_thinking': True, 'chat_template_kwargs': {'enable_thinking': True}}


@pytest.mark.unit
def test_chat_template_does_not_touch_the_callers_extra_body():
    extra = {'chat_template_kwargs': {'enable_thinking': True}, 'top_k': 20}
    snapshot = copy.deepcopy(extra)
    params = _params('local-model', LOCAL, api_protocol='chat_template', extra_body=extra)
    assert params['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}, 'top_k': 20}
    assert extra == snapshot


@pytest.mark.unit
def test_anthropic_client_ignores_the_focus_marker():
    """The marker is popped by every client so it never reaches an SDK as an unknown argument."""
    from utils.llm_client import create_chat_llm

    client = create_chat_llm('claude-sonnet-5-5', 'https://api.anthropic.com/v1', 'test-key',
                             provider_type='anthropic', max_completion_tokens=256)
    try:
        payload = client._build_payload_for_call(MESSAGES, {'thinking_on': True})
        assert 'thinking_on' not in json.dumps(payload)
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Hook point 2: dsh forward
# ---------------------------------------------------------------------------

def _dsh_payload(**extra):
    return {'model': 'slot-3', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True,
            'max_completion_tokens': 512, **extra}


@pytest.mark.unit
def test_dsh_default_protocol_body_is_unchanged():
    from nekopower.dsh.forward import prepare_request
    from nekopower.runtime.protocol import ModelConfig

    for model in ('qwen-flash', 'deepseek-v4-flash', 'local-model'):
        for base_url in _ENDPOINTS:
            before = prepare_request(_dsh_payload(), ModelConfig(model=model, base_url=base_url))
            after = prepare_request(_dsh_payload(), ModelConfig(model=model, base_url=base_url, api_protocol=''))
            assert before == after
            assert 'chat_template_kwargs' not in json.dumps(before[2])
    # Unset stays out of the start command, so a session reads as it did before.
    dumped = ModelConfig(model='m', base_url=LOCAL).model_dump()
    assert 'api_protocol' not in dumped


@pytest.mark.unit
def test_dsh_chat_template():
    from nekopower.dsh.forward import prepare_request
    from nekopower.runtime.protocol import ModelConfig

    model = ModelConfig(model='qwen3.5-4b', base_url=LOCAL, api_protocol='chat_template')
    _url, _headers, body = prepare_request(_dsh_payload(), model)
    assert body['chat_template_kwargs'] == {'enable_thinking': False}
    # An explicit switch in the request wins; its other kwargs are kept.
    _url, _headers, body = prepare_request(
        _dsh_payload(chat_template_kwargs={'enable_thinking': True, 'x': 1}), model)
    assert body['chat_template_kwargs'] == {'enable_thinking': True, 'x': 1}
    # A registered model's top-level knob stays and is mirrored.
    model = ModelConfig(model='qwen-flash', base_url=LOCAL, api_protocol='chat_template')
    _url, _headers, body = prepare_request(_dsh_payload(), model)
    assert body['enable_thinking'] is False and body['chat_template_kwargs'] == {'enable_thinking': False}


# ---------------------------------------------------------------------------
# Hook point 3: plugin model gateway
# ---------------------------------------------------------------------------

def _plugin_payload(slot, body):
    from plugin.server.application.model_gateway_service import _prepare

    _alias, encoded, _headers, _usage = _prepare(slot, body, streaming=False)
    return json.loads(encoded)


@pytest.mark.unit
def test_plugin_gateway_chat_template_slot():
    from plugin.server.application.model_gateway_service import _endpoint
    from plugin.server.domain.model_config import ModelSlot

    slot = ModelSlot(name='Local', protocol='chat_template', base_url=LOCAL, model='qwen3.5-4b')
    body = {'model': 'local', 'messages': [{'role': 'user', 'content': 'Synthetic test'}]}
    snapshot = copy.deepcopy(body)
    payload = _plugin_payload(slot, body)
    assert payload['chat_template_kwargs'] == {'enable_thinking': False}
    assert body == snapshot
    assert _endpoint(slot) == LOCAL + '/chat/completions'

    plain = ModelSlot(name='Plain', protocol='openai_chat', base_url=LOCAL, model='qwen3.5-4b')
    plain_payload = _plugin_payload(plain, body)
    assert 'chat_template_kwargs' not in plain_payload
    assert {k: v for k, v in payload.items() if k != 'chat_template_kwargs'} == plain_payload


@pytest.mark.unit
def test_plugin_usage_records_the_wire_protocol():
    from plugin.server.domain.model_config import wire_protocol

    assert wire_protocol('chat_template') == 'openai_chat'
    assert wire_protocol('openai_chat') == 'openai_chat'
    assert wire_protocol('anthropic_messages') == 'anthropic_messages'


@pytest.mark.unit
def test_host_follow_slot_takes_the_tiers_protocol():
    from plugin.server.domain.model_config import ModelSlot
    from plugin.server.infrastructure.host_model_slots import host_protocol, materialize_host_slot

    tier = {'model': 'qwen3.5-4b', 'base_url': LOCAL, 'api_key': '', 'provider_type': 'openai_compatible'}
    assert host_protocol(tier) == 'openai_chat'
    assert host_protocol({**tier, 'api_protocol': 'chat_template'}) == 'chat_template'
    slot = ModelSlot(name='Follow', source='host_follow', host_api='agent')
    resolved = materialize_host_slot(slot, {**tier, 'api_protocol': 'chat_template'})
    payload = _plugin_payload(resolved, {'model': 'x', 'messages': [{'role': 'user', 'content': 'Synthetic'}]})
    assert payload['chat_template_kwargs'] == {'enable_thinking': False}


@pytest.mark.unit
def test_task_agent_manual_slot_carries_the_protocol():
    from nekopower.host.role_models import _protocol_api_protocol, _protocol_provider, host_model_config

    assert _protocol_provider('chat_template') == 'openai_compatible'
    assert _protocol_api_protocol('chat_template', LOCAL) == {'api_protocol': 'chat_template'}
    assert _protocol_api_protocol('openai_chat', LOCAL) == {}
    tier = {'model': 'm', 'base_url': LOCAL, 'api_key': 'k', 'provider_type': 'openai_compatible'}
    assert 'api_protocol' not in host_model_config(tier)
    assert host_model_config({**tier, 'api_protocol': 'chat_template'})['api_protocol'] == 'chat_template'


# ---------------------------------------------------------------------------
# Slot configuration: only a custom slot has a protocol; old configs unchanged
# ---------------------------------------------------------------------------

@pytest.fixture()
def config_manager(clean_user_data_dir):
    # The manager and its directory are shared by the whole session: put
    # core_config.json back so a protocol written here never leaks into later tests.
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


def _write_core_config(cm, data: dict):
    with open(str(cm.get_config_path('core_config.json')), 'w', encoding='utf-8') as f:
        json.dump(data, f)
    cm._core_config_cache = None


def _base(**overrides):
    data = {
        'coreApi': 'qwen', 'assistApi': 'qwen', 'coreApiKey': 'sk-core', 'assistApiKeyQwen': 'sk-core',
        'enableCustomApi': True,
        'conversationModelProvider': 'custom', 'conversationModelUrl': LOCAL,
        'conversationModelId': 'qwen3.5-4b', 'conversationModelApiKey': '',
    }
    data.update(overrides)
    return data


@pytest.mark.unit
def test_custom_slot_resolves_its_protocol(config_manager):
    _write_core_config(config_manager, _base(conversationModelApiProtocol='chat_template'))
    cfg = config_manager.get_model_api_config('conversation')
    assert cfg['api_protocol'] == 'chat_template'
    assert cfg['provider_type'] == 'openai_compatible'


@pytest.mark.unit
def test_config_without_the_field_resolves_as_before(config_manager):
    """An existing config never had the field: the resolved dict has no new key at all."""
    _write_core_config(config_manager, _base())
    cfg = config_manager.get_model_api_config('conversation')
    assert 'api_protocol' not in cfg
    _write_core_config(config_manager, _base(conversationModelApiProtocol='bogus'))
    assert 'api_protocol' not in config_manager.get_model_api_config('conversation')


@pytest.mark.unit
def test_protocol_only_applies_while_the_slot_is_custom(config_manager):
    # Leftover value under a named provider / follow option / custom API off: never
    # applied; the slot speaks the dialect of the provider it runs on (Qwen on its
    # own address), and nothing provider-specific on an address that is not Qwen's.
    for overrides, expected in (
        ({'conversationModelProvider': 'follow_assist'}, 'qwen'),
        ({'conversationModelProvider': 'qwen'}, None),
        ({'enableCustomApi': False}, 'qwen'),
    ):
        _write_core_config(config_manager, _base(conversationModelApiProtocol='chat_template', **overrides))
        assert config_manager.get_model_api_config('conversation').get('api_protocol') == expected, overrides


@pytest.mark.unit
def test_follow_slot_takes_the_followed_slots_protocol(config_manager):
    """game_main follows the conversation slot along the same chain as provider_type."""
    _write_core_config(config_manager, _base(
        conversationModelApiProtocol='chat_template',
        gameMainModelProvider='follow_conversation',
        gameMainModelUrl=LOCAL, gameMainModelId='qwen3.5-4b',
    ))
    cfg = config_manager.get_model_api_config('game_main')
    assert cfg.get('api_protocol') == 'chat_template'


# ---------------------------------------------------------------------------
# Frontend and backend list the same slots and values
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_frontend_slot_list_matches_backend():
    source = (REPO / 'static/js/api_key_settings.js').read_text(encoding='utf-8')
    match = re.search(r'const API_PROTOCOL_MODEL_TYPES = \[([^\]]*)\]', source)
    assert match
    frontend = tuple(re.findall(r"'([A-Za-z]+)'", match.group(1)))
    assert set(frontend) == set(API_PROTOCOL_SLOT_PREFIXES)
    values = re.findall(r"\['([a-z_]*)', 'api\.apiProtocol", source)
    assert tuple(values) == API_PROTOCOLS


@pytest.mark.unit
def test_all_locales_have_the_protocol_strings():
    for path in sorted((REPO / 'static/locales').glob('*.json')):
        api = json.loads(path.read_text(encoding='utf-8'))['api']
        for key in ('apiProtocolLabel', 'apiProtocolOpenAI', 'apiProtocolChatTemplate', 'apiProtocolHint'):
            assert api.get(key), (path.name, key)


# ---------------------------------------------------------------------------
# Review follow-ups: memory calls that think, cached clients, Focus headroom
# ---------------------------------------------------------------------------

class _MemoryConfig:
    def __init__(self, protocol):
        self.protocol = protocol

    def get_model_api_config(self, slot):
        cfg = {'model': 'qwen3.5-4b', 'base_url': LOCAL, 'api_key': 'test-key',
               'provider_type': 'openai_compatible'}
        if self.protocol:
            cfg['api_protocol'] = self.protocol
        return cfg


def _memory_clients(protocol):
    import asyncio
    from types import SimpleNamespace

    from memory.recent import CompressedRecentHistoryManager
    from memory.thinking_llm import _acreate

    cm = _MemoryConfig(protocol)
    review = CompressedRecentHistoryManager._get_review_llm(SimpleNamespace(_config_manager=cm))
    thinking = asyncio.run(_acreate(cm.get_model_api_config('memory'), timeout=30, output_cap=4096))
    return review, thinking


@pytest.mark.unit
def test_memory_calls_that_think_keep_thinking_on_a_chat_template_slot():
    for client in _memory_clients('chat_template'):
        try:
            body = client._params(MESSAGES)['extra_body']
            assert body['chat_template_kwargs'] == {'enable_thinking': True}
        finally:
            client.close()


@pytest.mark.unit
def test_memory_calls_that_think_are_unchanged_without_a_protocol():
    for client in _memory_clients(None):
        try:
            params = client._params(MESSAGES)
            assert 'chat_template_kwargs' not in json.dumps(params)
            assert 'thinking_on' not in params
        finally:
            client.close()


def _counting_factory(monkeypatch, configs, *, per_call=False):
    """Feed ``configs`` in turn as the slot config; count the clients built.

    By default the next config is served after each build; ``per_call`` serves
    the next one on every config read instead.
    """
    built = []
    reads = []

    class _CM:
        def get_model_api_config(self, slot):
            index = len(reads) if per_call else len(built)
            reads.append(slot)
            return dict(configs[min(index, len(configs) - 1)])

        async def aget_model_api_config(self, slot):
            return self.get_model_api_config(slot)

    class _Client:
        async def aclose(self):
            pass

        def close(self):
            pass

    async def _create(*args, **kwargs):
        built.append(kwargs.get('api_protocol'))
        return _Client()

    monkeypatch.setattr('utils.config_manager.get_config_manager', lambda *a, **k: _CM())
    monkeypatch.setattr('utils.llm_client.create_chat_llm_async', _create)
    monkeypatch.setattr('utils.language_utils.create_chat_llm_async', _create)
    return built, _CM()


_SLOT = {'model': 'qwen3.5-4b', 'base_url': LOCAL, 'api_key': 'test-key', 'provider_type': 'openai_compatible'}


@pytest.mark.unit
def test_cached_clients_rebuild_when_only_the_protocol_changes(monkeypatch):
    import asyncio

    from nekopower.host.decision import ConfiguredDecisionLLM
    from utils.language_utils import TranslationService
    from utils.turn_check import ConfiguredTurnCheckLLM

    configs = [_SLOT, {**_SLOT, 'api_protocol': 'chat_template'}]

    built, _ = _counting_factory(monkeypatch, configs)
    turn = ConfiguredTurnCheckLLM()
    for _ in configs:
        asyncio.run(turn._acquire_client(64, track_in_flight=False))
    assert built == [None, 'chat_template']

    built, _ = _counting_factory(monkeypatch, configs)
    decision = ConfiguredDecisionLLM()
    for _ in configs:
        asyncio.run(decision._client('emotion', 64))
    assert built == [None, 'chat_template']

    built, cm = _counting_factory(monkeypatch, configs)
    translation = TranslationService(cm)
    for _ in configs:
        asyncio.run(translation._get_llm_client())
    assert built == [None, 'chat_template']


@pytest.mark.unit
def test_focus_headroom_on_a_chat_template_slot():
    from config import FOCUS_THINKING_EXTRA_TOKENS
    from main_logic.omni_offline_client import OmniOfflineClient as C

    # Unregistered local model: the template switch turns thinking on, so reserve headroom.
    so = C._focus_stream_overrides(True, 'my-qwen3-gguf', base_max_tokens=500,
                                   api_protocol='chat_template')
    assert so['max_completion_tokens'] == 500 + FOCUS_THINKING_EXTRA_TOKENS
    assert so['thinking_on'] is True
    # Without a protocol nothing changes for the same model.
    # The marker is set on every Focus turn (a tool loop may switch to a
    # chat_template vision slot); clients drop it, see the default-protocol test.
    assert C._focus_stream_overrides(True, 'my-qwen3-gguf', base_max_tokens=500) == {
        'extra_body': focus_extra_body('my-qwen3-gguf', LOCAL), 'thinking_on': True}
    # Regular turns never get headroom.
    assert C._focus_stream_overrides(False, 'my-qwen3-gguf', base_max_tokens=500,
                                     api_protocol='chat_template') == {}


@pytest.mark.unit
def test_follow_slot_does_not_inherit_a_protocol_its_source_does_not_use(config_manager):
    """memory picked custom + chat_template but left the URL empty, so it runs on assist:
    a game slot following it must not send chat_template_kwargs to assist either."""
    _write_core_config(config_manager, _base(
        memoryModelProvider='custom', memoryModelUrl='', memoryModelId='qwen3.5-4b',
        memoryModelApiProtocol='chat_template',
        gameMainModelProvider='follow_memory',
    ))
    # Both run on the assist provider (Qwen) and speak its dialect, not chat_template.
    assert config_manager.get_model_api_config('memory').get('api_protocol') == 'qwen'
    assert config_manager.get_model_api_config('game_main').get('api_protocol') == 'qwen'


@pytest.mark.unit
def test_named_provider_slot_on_its_own_address_does_not_inherit(config_manager):
    """A named-provider slot whose saved address is not that provider's keeps its own
    address and model, so it must not take the fallback slot's chat_template."""
    _write_core_config(config_manager, _base(
        conversationModelApiProtocol='chat_template',
        gameMainModelProvider='qwen', gameMainModelUrl='https://gateway.example.test/v1',
        gameMainModelId='some-model',
    ))
    cfg = config_manager.get_model_api_config('game_main')
    assert cfg['base_url'] == 'https://gateway.example.test/v1'
    assert 'api_protocol' not in cfg


@pytest.mark.unit
@pytest.mark.parametrize('protocol', ['chat_template', None])
def test_game_session_carries_the_slot_protocol(monkeypatch, protocol):
    """The minigame dialogue session is built from char_info and must use its protocol."""
    import asyncio

    from main_routers.game_router import session_pool

    captured = {}

    class _Stop(Exception):
        pass

    def _client(**kwargs):
        captured.update(kwargs)
        raise _Stop

    monkeypatch.setattr('main_logic.omni_offline_client.OmniOfflineClient', _client)
    char_info = {'lanlan_name': 'NEKO', 'master_name': 'M', 'model': 'qwen3.5-4b',
                 'base_url': LOCAL, 'api_key': '', 'provider_type': 'openai_compatible'}
    if protocol:
        char_info['api_protocol'] = protocol
    with pytest.raises(_Stop):
        asyncio.run(session_pool._build_and_register_game_session('k', 'soccer', 's', char_info))
    assert captured['api_protocol'] == protocol


# ---------------------------------------------------------------------------
# The Focus marker passed per call (main dialogue) and at creation (proactive)
# ---------------------------------------------------------------------------

def _client(model, base_url, **kwargs):
    from utils.llm_client import create_chat_llm

    return create_chat_llm(model, base_url, 'test-key', max_completion_tokens=256, **kwargs)


@pytest.mark.unit
@pytest.mark.parametrize('protocol', ['chat_template', ''])
def test_per_call_focus_marker_never_reaches_the_sdk(protocol):
    """The marker given to one call is consumed by _params, never left in the SDK arguments."""
    client = _client('qwen3.5-4b', LOCAL, api_protocol=protocol)
    try:
        overrides = {'extra_body': focus_extra_body('qwen3.5-4b', LOCAL), 'thinking_on': True}
        params = client._params(MESSAGES, **overrides)
        assert 'thinking_on' not in params
        assert overrides['thinking_on'] is True  # the caller's dict is left alone
        if protocol:
            assert params['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}}
        else:
            assert 'chat_template_kwargs' not in json.dumps(params)
        # The same client on a regular call goes back to the turn default.
        regular = client._params(MESSAGES)
        if protocol:
            assert regular['extra_body'] == {'chat_template_kwargs': {'enable_thinking': False}}
    finally:
        client.close()


@pytest.mark.unit
def test_main_dialogue_focus_overrides_turn_thinking_on():
    """Main dialogue Focus: _focus_stream_overrides output fed per call into _params."""
    from main_logic.omni_offline_client import OmniOfflineClient as C

    client = _client('local-gguf', LOCAL, api_protocol='chat_template')
    try:
        focus = C._focus_stream_overrides(True, 'local-gguf', api_protocol='chat_template')
        params = client._params(MESSAGES, **focus)
        assert params['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}}
        assert 'thinking_on' not in params
        regular = client._params(MESSAGES, **C._focus_stream_overrides(False, 'local-gguf'))
        assert regular['extra_body'] == {'chat_template_kwargs': {'enable_thinking': False}}
    finally:
        client.close()


@pytest.mark.unit
@pytest.mark.parametrize(('disable_thinking', 'expected'), [(False, True), (True, False)])
def test_proactive_chat_focus_turn_thinks(disable_thinking, expected):
    import asyncio

    from main_logic.proactive_chat.generation import ProactiveModelConfig, _make_proactive_llm

    config = ProactiveModelConfig(
        conversation_model='local-gguf', conversation_base_url=LOCAL, conversation_api_key='test-key',
        conversation_provider_type='openai_compatible', conversation_api_protocol='chat_template',
    )
    llm = asyncio.run(_make_proactive_llm(config, disable_thinking=disable_thinking))
    try:
        params = llm._params(MESSAGES)
        assert params['extra_body'] == {'chat_template_kwargs': {'enable_thinking': expected}}
        assert 'thinking_on' not in params
    finally:
        llm.close()


@pytest.mark.unit
def test_cached_clients_follow_the_protocol_both_ways_and_reuse_when_unchanged(monkeypatch):
    import asyncio

    from nekopower.host.decision import ConfiguredDecisionLLM
    from utils.language_utils import TranslationService
    from utils.turn_check import ConfiguredTurnCheckLLM

    template = {**_SLOT, 'api_protocol': 'chat_template'}
    configs = [template, template, _SLOT, _SLOT]
    expected = ['chat_template', None]

    built, _ = _counting_factory(monkeypatch, configs, per_call=True)
    turn = ConfiguredTurnCheckLLM()
    for _ in configs:
        asyncio.run(turn._acquire_client(64, track_in_flight=False))
    assert built == expected

    # The decision cache keeps one client per key, so switching back reuses
    # the earlier default client rather than building a third.
    built, _ = _counting_factory(monkeypatch, configs, per_call=True)
    decision = ConfiguredDecisionLLM()
    for _ in configs:
        asyncio.run(decision._client('emotion', 64))
    assert built == expected
    built, _ = _counting_factory(monkeypatch, [template], per_call=True)
    asyncio.run(decision._client('emotion', 64))
    assert built == []

    built, cm = _counting_factory(monkeypatch, configs, per_call=True)
    translation = TranslationService(cm)
    for _ in configs:
        asyncio.run(translation._get_llm_client())
    assert built == expected
