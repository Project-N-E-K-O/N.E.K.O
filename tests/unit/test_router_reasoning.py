"""Router reasoning dialects (Opper, OrcaRouter, Atlas Cloud, MartLLM, WorldRouter, Requesty floors) at the OpenAI SDK wire boundary."""

import json

import httpx2 as httpx
import openai
import pytest

from config import providers as P
from config.providers import focus_extra_body
from main_logic.omni_offline_client import OmniOfflineClient
from utils.llm_client import create_chat_llm

OPPER = 'https://api.opper.ai/v3/compat'
ORCAROUTER = 'https://api.orcarouter.ai/v1'
OPENROUTER = 'https://openrouter.ai/api/v1'
REQUESTY = 'https://router.requesty.ai/v1'
ATLASCLOUD = 'https://api.atlascloud.ai/v1'
MARTLLM = 'https://api.martllm.com/v1'
WORLDROUTER = 'https://inference-api.worldrouter.ai/v1'
NODECODE = 'https://api.nodecode.ai/v1'
HOPSCOTCH = 'https://api.hopscotchlabs.ai/v1'
AIAPI_NETWORK = 'https://api.aiapi.network/v1'
STANDARDCOMPUTE = 'https://api.stdcmpt.com/v1'
GLM_CODING_PLAN = 'https://open.bigmodel.cn/api/coding/paas/v4'
GEMINI = 'https://generativelanguage.googleapis.com/v1beta/openai'
# Provider behaviour follows the provider the slot chose (its request dialect),
# not the address; any other endpoint here stands for a custom slot.
_DIALECTS = {
    OPPER: 'opper', ORCAROUTER: 'orcarouter', OPENROUTER: 'openrouter', REQUESTY: 'requesty',
    ATLASCLOUD: 'atlascloud', MARTLLM: 'martllm', WORLDROUTER: 'worldrouter', NODECODE: 'nodecode',
    HOPSCOTCH: 'hopscotch', STANDARDCOMPUTE: 'standardcompute', GEMINI: 'gemini',
    GLM_CODING_PLAN: 'glm_coding_plan', AIAPI_NETWORK: 'aiapi_network',
}


def _dialect(endpoint):
    return _DIALECTS.get(endpoint, '')


def _wire_bodies(model, endpoint, override_sets):
    """Serialize ``_params`` through the real SDK and return the JSON bodies."""
    captured = []

    def respond(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'test-completion', 'object': 'chat.completion', 'created': 0,
            'model': model,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'OK'},
                         'finish_reason': 'stop'}],
        })

    client = create_chat_llm(model, endpoint, 'test-key', api_protocol=_dialect(endpoint))
    try:
        with openai.OpenAI(
            api_key='test-key', base_url=endpoint,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        ) as sdk:
            messages = [{'role': 'user', 'content': 'Synthetic reasoning test'}]
            for overrides in override_sets:
                sdk.chat.completions.create(**client._params(messages, **overrides))
        return captured, client.extra_body
    finally:
        client.close()


@pytest.mark.unit
@pytest.mark.parametrize('model', sorted(P.OPPER_REASONING_EFFORT))
def test_opper_gemini_regular_and_focus_wire_payloads(model):
    """Bare and gemini/ ids drop the ignored Google knob for the table's top-level effort."""
    regular, focus = P.OPPER_REASONING_EFFORT[model]
    bodies, instance_extra = _wire_bodies(model, OPPER, (
        {}, {'extra_body': focus_extra_body(model, _dialect(OPPER))},
        {'extra_body': None}, {'reasoning_effort': 'high'},
    ))
    assert bodies[0]['reasoning_effort'] == regular
    assert bodies[1]['reasoning_effort'] == focus
    assert 'reasoning_effort' not in bodies[2]
    assert bodies[3]['reasoning_effort'] == 'high'
    assert all('extra_body' not in body and 'google' not in body for body in bodies)
    assert instance_extra == P.MODELS_EXTRA_BODY_MAP[model.removeprefix('gemini/')]


@pytest.mark.unit
def test_opper_effort_table_matches_measurements_and_floor():
    """Pin the measured choices: bare 2.5-flash ignores none / minimal, 3.x sits on minimal, 3.8 on low."""
    table = P.OPPER_REASONING_EFFORT
    assert table['gemini-2.5-flash'] == ('low', 'low')
    assert table['gemini/gemini-2.5-flash'] == ('minimal', 'low')
    for upstream in ('gemini-3.7-flash', 'gemini-3.8-flash'):
        assert table[upstream] == table['gemini/' + upstream] == ('low', 'low')
    for upstream in ('gemini-3-flash-preview', 'gemini-3.1-flash-lite', 'gemini-3.5-flash',
                     'gemini-3.5-flash-lite', 'gemini-3.6-flash'):
        assert table[upstream] == table['gemini/' + upstream] == ('minimal', 'low')
    for model, efforts in table.items():
        assert P.resolve_router_model(model, _dialect(OPPER)) in P.MODELS_EXTRA_BODY_MAP
        for effort in efforts:
            assert P.clamp_reasoning_effort(model, effort) == effort
    assert P.ROUTER_REASONING['opper'].efforts is table


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    'http://localhost:4000/v1', OPENROUTER, ORCAROUTER, 'https://api.opper.ai.example.test/v3/compat',
])
def test_gemini_prefixed_ids_stay_unregistered_off_opper(endpoint):
    """gemini/ ids resolve only on Opper, so other proxies using the same id get no knob."""
    assert 'gemini/gemini-3.8-flash' not in P.MODELS_EXTRA_BODY_MAP
    bodies, instance_extra = _wire_bodies('gemini/gemini-3.8-flash', endpoint, (
        {}, {'extra_body': focus_extra_body('gemini/gemini-3.8-flash', _dialect(endpoint))},
    ))
    assert not instance_extra
    for body in bodies:
        assert 'reasoning_effort' not in body and 'reasoning' not in body and 'extra_body' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model', ['claude-sonnet-5-5', 'claude-haiku-4-5-20251001'])
def test_opper_leaves_claude_without_reasoning_effort(model):
    """Claude gets no effort on Opper (low turns thinking on for 4.x, 5.x cannot be stopped)."""
    bodies, _ = _wire_bodies(model, OPPER, ({}, {'extra_body': focus_extra_body(model, _dialect(OPPER))}))
    for body in bodies:
        assert 'reasoning_effort' not in body
        assert body['thinking'] == P.MODELS_EXTRA_BODY_MAP[model]['thinking']


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    'https://generativelanguage.googleapis.com/v1beta/openai',
    'https://api.opper.ai.example.test/v3/compat',
    'https://example.test/api.opper.ai/v3/compat',
])
def test_other_endpoints_keep_google_dialect(endpoint):
    """Scope the Opper rewrite to the exact Opper host."""
    client = create_chat_llm('gemini-3.8-flash', endpoint, 'test-key', api_protocol=_dialect(endpoint))
    try:
        params = client._params([{'role': 'user', 'content': 'Synthetic test'}])
        assert params['extra_body'] == P.EXTRA_BODY_GEMINI_3
        assert 'reasoning_effort' not in params
    finally:
        client.close()


@pytest.mark.unit
def test_opper_preserves_explicit_effort_and_unrelated_extras():
    """A caller's own effort wins and unrelated keys survive without mutating inputs."""
    extras = {**P.EXTRA_BODY_GEMINI_3, 'reasoning_effort': 'medium', 'metadata': {'tag': 'synthetic'}}
    snapshot = json.dumps(extras, sort_keys=True)
    client = create_chat_llm('gemini-3.8-flash', OPPER, 'test-key', api_protocol=_dialect(OPPER))
    try:
        params = client._params([], extra_body=extras)
        assert params['extra_body'] == {'reasoning_effort': 'medium', 'metadata': {'tag': 'synthetic'}}
        assert 'reasoning_effort' not in params
        params = client._params([], extra_body={**P.EXTRA_BODY_GEMINI_3, 'metadata': {'tag': 'x'}})
        assert params['extra_body'] == {'metadata': {'tag': 'x'}}
        assert params['reasoning_effort'] == 'low'
        assert json.dumps(extras, sort_keys=True) == snapshot
        assert P.EXTRA_BODY_GEMINI_3 == {
            'extra_body': {'google': {'thinking_config': {'thinking_level': 'low', 'include_thoughts': False}}},
        }
    finally:
        client.close()


@pytest.mark.unit
def test_opper_unrecognized_thinking_body_passes_through():
    """A custom thinking body that is neither registered form is not guessed at."""
    custom = {'extra_body': {'google': {'thinking_config': {'thinking_level': 'high'}}}}
    assert P.rewrite_router_reasoning(_dialect(OPPER), 'gemini-3.8-flash', custom) == (custom, None)
    assert P.rewrite_router_reasoning(_dialect(OPPER), 'unknown-model', custom) == (custom, None)
    assert P.rewrite_router_reasoning(None, 'gemini-3.8-flash', custom) == (custom, None)


@pytest.mark.unit
@pytest.mark.parametrize('model, native', [
    ('anthropic/claude-sonnet-5.5', 'claude-sonnet-5-5'),
    ('anthropic/claude-haiku-4.5', 'claude-haiku-4-5-20251001'),
    ('anthropic/claude-sonnet-4.6', 'claude-sonnet-4-6'),
    ('anthropic/claude-opus-4.7', 'claude-opus-4-7'),
])
def test_orcarouter_claude_sends_native_thinking_block(model, native):
    """OrcaRouter passes Anthropic's thinking block through, so its ids map onto native Claude."""
    assert P.resolve_router_model(model, _dialect(ORCAROUTER)) == native
    expected = P.MODELS_EXTRA_BODY_MAP[native]
    bodies, instance_extra = _wire_bodies(model, ORCAROUTER, (
        {}, {'extra_body': focus_extra_body(model, _dialect(ORCAROUTER))},
    ))
    assert instance_extra == expected
    for body in bodies:
        assert body['thinking'] == expected['thinking']
        assert 'reasoning_effort' not in body and 'reasoning' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model, native', [
    ('deepseek/deepseek-v4-flash', 'deepseek-v4-flash'),
    ('deepseek/deepseek-v4-pro', 'deepseek-v4-pro'),
    ('deepseek/deepseek-v4-flash-vision-exp', 'deepseek-v4-flash-vision-exp'),
    ('deepseek/deepseek-v4-flash-free', 'deepseek-v4-flash'),
])
def test_orcarouter_deepseek_sends_native_thinking_block(model, native):
    """OrcaRouter passes DeepSeek's thinking.type through; measured 0 reasoning tokens when disabled."""
    assert P.resolve_router_model(model, _dialect(ORCAROUTER)) == native
    expected = P.MODELS_EXTRA_BODY_MAP[native]
    focus = focus_extra_body(model, _dialect(ORCAROUTER))
    assert focus == P.MODELS_FOCUS_EXTRA_BODY_MAP[native]
    bodies, instance_extra = _wire_bodies(model, ORCAROUTER, ({}, {'extra_body': focus}))
    assert instance_extra == expected
    assert bodies[0]['thinking'] == expected['thinking']
    assert bodies[1]['thinking'] == focus['thinking']
    for body in bodies:
        assert 'reasoning_effort' not in body and 'reasoning' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model', ['deepseek/deepseek-v4.1-flash', 'deepseek/deepseek-reasoner'])
def test_orcarouter_unregistered_deepseek_sends_nothing(model):
    """DeepSeek ids without a native entry keep sending no thinking block."""
    assert P.resolve_router_model(model, _dialect(ORCAROUTER)) == model
    bodies, instance_extra = _wire_bodies(model, ORCAROUTER, ({},))
    assert not instance_extra
    assert 'thinking' not in bodies[0]


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    OPENROUTER, REQUESTY, OPPER, 'https://api.orcarouter.ai.example.test/v1', 'http://localhost:4000/v1',
])
def test_deepseek_prefixed_ids_untouched_off_orcarouter(endpoint):
    """OpenRouter also names it deepseek/deepseek-v4-flash; only OrcaRouter maps it to native DeepSeek."""
    model = 'deepseek/deepseek-v4-flash'
    assert P.resolve_router_model(model, _dialect(endpoint)) == model
    bodies, instance_extra = _wire_bodies(model, endpoint, (
        {}, {'extra_body': focus_extra_body(model, _dialect(endpoint))},
    ))
    assert not instance_extra
    for body in bodies:
        assert 'thinking' not in body


@pytest.mark.unit
def test_orcarouter_default_models_resolve():
    """The OrcaRouter profile's default models all reach a registered native entry."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['orcarouter']
    # The decision model answers on /systemone, never as a chat model.
    models = {v for k, v in profile.items() if k.endswith('_MODEL') and k != 'DECISION_MODEL'}
    assert models
    for model in models:
        assert P.resolve_router_model(model, _dialect(profile['OPENROUTER_URL'])) in P.MODELS_EXTRA_BODY_MAP


@pytest.mark.unit
@pytest.mark.parametrize('model', ['anthropic/claude-opus-5.5', 'anthropic/claude-fable-5.1'])
def test_orcarouter_unregistered_claude_sends_nothing(model):
    """Models that cannot turn thinking off keep the native default (no thinking block)."""
    bodies, instance_extra = _wire_bodies(model, ORCAROUTER, ({},))
    assert not instance_extra
    assert 'thinking' not in bodies[0]


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    OPENROUTER, REQUESTY, OPPER, 'https://api.orcarouter.ai.example.test/v1', 'http://localhost:4000/v1',
])
def test_anthropic_dotted_ids_untouched_off_orcarouter(endpoint):
    """OpenRouter shares the anthropic/ naming but wants reasoning:{...}; never send it a thinking block."""
    model = 'anthropic/claude-sonnet-5.5'
    assert P.resolve_router_model(model, _dialect(endpoint)) == model
    bodies, instance_extra = _wire_bodies(model, endpoint, (
        {}, {'extra_body': focus_extra_body(model, _dialect(endpoint))},
    ))
    assert not instance_extra
    for body in bodies:
        assert 'thinking' not in body and 'reasoning_effort' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model, effort, clamped', [
    ('claude-sonnet-5-5', 'none', 'low'),
    ('anthropic/claude-haiku-4.5', 'minimal', 'low'),
    ('gemini-3.8-flash', 'minimal', 'low'),
    ('google/gemini-3.8-flash', 'none', 'low'),
    ('gemini-3.7-flash', 'minimal', 'low'),
    ('google/gemini-3.7-flash', 'none', 'low'),
    ('google/gemini-3-pro-preview', 'minimal', 'low'),
    ('gemini/gemini-3.1-pro-preview', 'none', 'low'),
    ('google/gemini-3.1-pro-preview:flex', 'minimal', 'low'),
    ('google/gemini-3.5-flash:free', 'none', 'minimal'),
    ('anthropic/claude-sonnet-5.5:thinking', 'none', 'low'),
    ('google/gemini-3.5-flash', 'none', 'minimal'),
    ('gemini/gemini-3-flash-preview', 'none', 'minimal'),
    ('gemini-3.6-flash', 'minimal', 'minimal'),
    ('gemini-3.5-flash-lite', 'none', 'minimal'),
    ('gemini-2.5-flash', 'none', 'minimal'),
    ('gemini-2.5-flash-lite', 'none', 'none'),
    ('gpt-5-nano', 'none', 'minimal'),
    ('gpt-5.6-luna', 'none', 'none'),
    ('google/gemini-4-hydrogen', 'none', 'low'),
    ('gemini-3.8-flash', 'high', 'high'),
    ('gemini-3.8-flash', 'auto', 'auto'),
])
def test_upstream_floor_clamp(model, effort, clamped):
    assert P.clamp_reasoning_effort(model, effort) == clamped


@pytest.mark.unit
def test_registered_router_efforts_respect_upstream_floor():
    """Every registered effort, regular and Focus, already sits at or above the vendor floor."""
    for registry in (P.MODELS_EXTRA_BODY_MAP, P.MODELS_FOCUS_EXTRA_BODY_MAP):
        for model, body in registry.items():
            reasoning = body.get('reasoning')
            efforts = [body.get('reasoning_effort'), reasoning.get('effort') if isinstance(reasoning, dict) else None]
            for effort in filter(None, efforts):
                assert P.clamp_reasoning_effort(model, effort) == effort, (model, effort)


@pytest.mark.unit
def test_requesty_clamps_effort_below_floor():
    """A caller's below-floor OpenRouter effort is raised before reaching Requesty."""
    client = create_chat_llm('google/gemini-3.8-flash', REQUESTY, 'test-key', api_protocol=_dialect(REQUESTY))
    try:
        params = client._params([], extra_body={'reasoning': {'effort': 'none'}})
        assert params['reasoning_effort'] == 'low'
        assert 'extra_body' not in params
        params = client._params([], extra_body={'reasoning': {'effort': 'minimal'}})
        assert params['reasoning_effort'] == 'low'
    finally:
        client.close()
    client = create_chat_llm('google/gemini-3.5-flash', REQUESTY, 'test-key', api_protocol=_dialect(REQUESTY))
    try:
        assert client._params([])['reasoning_effort'] == 'minimal'
        assert client._params([], extra_body={'reasoning': {'effort': 'none'}})['reasoning_effort'] == 'minimal'
    finally:
        client.close()


@pytest.mark.unit
def test_requesty_minimax_m4_rewrites_only_below_floor_efforts():
    """The reported routed model sends valid top-level effort on the SDK wire."""
    efforts = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    bodies, _ = _wire_bodies("minimax/MiniMax-M4", REQUESTY, (
        {"extra_body": {"reasoning": {"effort": effort}, "reasoning_split": True}}
        for effort in efforts
    ))
    assert [body["reasoning_effort"] for body in bodies] == ["low", "low", *efforts[2:]]
    assert all(body["reasoning_split"] is True and "reasoning" not in body for body in bodies)


@pytest.mark.unit
def test_focus_overrides_follow_router_host():
    """Focus on a router id uses the host-resolved form and only reserves headroom when it differs."""
    overrides = OmniOfflineClient._focus_stream_overrides(
        True, 'gemini/gemini-2.5-flash', base_max_tokens=500, api_protocol=_dialect(OPPER),
    )
    assert overrides['extra_body'] == P.EXTRA_BODY_GEMINI_THINKING
    assert overrides['max_completion_tokens'] > 500
    overrides = OmniOfflineClient._focus_stream_overrides(
        True, 'anthropic/claude-sonnet-5.5', base_max_tokens=500, api_protocol=_dialect(ORCAROUTER),
    )
    assert overrides == {'extra_body': P.EXTRA_BODY_ANTHROPIC_BETWEEN_TOOLS, 'thinking_on': True}
    assert OmniOfflineClient._focus_stream_overrides(
        True, 'gemini/gemini-2.5-flash', base_max_tokens=500,
    ) == {'extra_body': None, 'thinking_on': True}


@pytest.mark.unit
@pytest.mark.parametrize('model', sorted(P.ATLASCLOUD_REASONING_EFFORT))
def test_atlascloud_gemini_regular_and_focus_wire_payloads(model):
    """Atlas ignores reasoning:{...} on Gemini 2.5, so its Gemini ids get the table's top-level effort."""
    regular, focus = P.ATLASCLOUD_REASONING_EFFORT[model]
    bodies, instance_extra = _wire_bodies(model, ATLASCLOUD, (
        {}, {'extra_body': focus_extra_body(model, _dialect(ATLASCLOUD))},
        {'extra_body': None}, {'reasoning_effort': 'high'},
    ))
    assert bodies[0]['reasoning_effort'] == regular
    assert bodies[1]['reasoning_effort'] == focus
    assert 'reasoning_effort' not in bodies[2]
    assert bodies[3]['reasoning_effort'] == 'high'
    assert all('reasoning' not in body for body in bodies)
    assert instance_extra == P.MODELS_EXTRA_BODY_MAP[model]


@pytest.mark.unit
def test_atlascloud_effort_table_matches_measurements_and_floor():
    """Pin the measured choices: 2.5-flash-lite thinks at minimal so it sends none, 3.8 sits on low."""
    table = P.ATLASCLOUD_REASONING_EFFORT
    assert table['google/gemini-2.5-flash-lite'] == ('none', 'low')
    assert table['google/gemini-2.5-flash'] == ('minimal', 'low')
    assert table['google/gemini-3.8-flash'] == ('low', 'low')
    for model in ('google/gemini-3-flash-preview', 'google/gemini-3.1-flash-lite', 'google/gemini-3.5-flash',
                  'google/gemini-3.5-flash-lite'):
        assert table[model] == ('minimal', 'low')
    for model, efforts in table.items():
        assert model in P.MODELS_EXTRA_BODY_MAP
        for effort in efforts:
            assert P.clamp_reasoning_effort(model, effort) == effort
    assert P.ROUTER_REASONING['atlascloud'].efforts is table


@pytest.mark.unit
def test_atlascloud_deepseek_keeps_the_reasoning_object():
    """Atlas turns DeepSeek thinking off only via reasoning:{effort:none}; a top-level effort is ignored."""
    model = 'deepseek-ai/deepseek-v4-flash'
    assert P.MODELS_EXTRA_BODY_MAP[model] is P.EXTRA_BODY_OPENROUTER
    focus = focus_extra_body(model, _dialect(ATLASCLOUD))
    bodies, instance_extra = _wire_bodies(model, ATLASCLOUD, ({}, {'extra_body': focus}))
    assert instance_extra == {'reasoning': {'effort': 'none'}}
    assert bodies[0]['reasoning'] == {'effort': 'none'}
    assert bodies[1]['reasoning'] == {'effort': 'low'}
    for body in bodies:
        assert 'reasoning_effort' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model', ['deepseek/deepseek-v4-flash', 'deepseek/deepseek-v4.1-flash'])
def test_martllm_deepseek_sends_top_level_effort_both_ways(model):
    """MartLLM treats any thinking / enable_thinking value as off, so DeepSeek gets reasoning_effort."""
    assert P.resolve_router_model(model, _dialect(MARTLLM)) == model.removeprefix('deepseek/')
    focus = focus_extra_body(model, _dialect(MARTLLM))
    bodies, _ = _wire_bodies(model, MARTLLM, ({}, {'extra_body': focus}))
    assert bodies[0]['reasoning_effort'] == 'none'
    assert bodies[1]['reasoning_effort'] == 'low'
    for body in bodies:
        assert 'thinking' not in body
        assert 'enable_thinking' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model', [
    'google/gemini-3.1-flash-lite', 'google/gemini-3.5-flash-lite', 'google/gemini-3-flash-preview',
])
def test_martllm_gemini_keeps_the_registered_reasoning_object(model):
    """MartLLM honours OpenRouter's reasoning:{effort} for Gemini, so the registered body is sent unchanged."""
    bodies, _ = _wire_bodies(model, MARTLLM, ({},))
    assert bodies[0]['reasoning'] == P.MODELS_EXTRA_BODY_MAP[model]['reasoning']
    assert 'reasoning_effort' not in bodies[0]


@pytest.mark.unit
@pytest.mark.parametrize('model, native', [
    ('anthropic/claude-haiku-5.5-ccmax', 'claude-haiku-5-5'),
    ('anthropic/claude-sonnet-5.5-ccmax', 'claude-sonnet-5-5'),
    ('anthropic/claude-sonnet-5', 'claude-sonnet-5'),
    ('anthropic/claude-sonnet-5-aws', 'claude-sonnet-5'),
    ('anthropic/claude-haiku-4.5-20251001', 'claude-haiku-4-5-20251001'),
    ('anthropic/claude-sonnet-4.6', 'claude-sonnet-4-6'),
])
def test_atlascloud_claude_sends_native_thinking_block(model, native):
    """Atlas passes the native thinking block to Claude 5.x and rejects reasoning_effort low on 5.5."""
    assert P.resolve_router_model(model, _dialect(ATLASCLOUD)) == native
    expected = P.MODELS_EXTRA_BODY_MAP[native]
    bodies, instance_extra = _wire_bodies(model, ATLASCLOUD, (
        {}, {'extra_body': focus_extra_body(model, _dialect(ATLASCLOUD))},
    ))
    assert instance_extra == expected
    for body in bodies:
        assert body['thinking'] == expected['thinking']
        assert 'reasoning_effort' not in body and 'reasoning' not in body


@pytest.mark.unit
def test_atlascloud_default_models_are_registered():
    """Every Atlas Cloud profile default reaches a registered body on the Atlas host."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['atlascloud']
    models = {v for k, v in profile.items() if k.endswith('_MODEL')}
    assert models
    for model in models:
        assert P.get_extra_body(model, _dialect(profile['OPENROUTER_URL'])), model
        assert focus_extra_body(model, _dialect(profile['OPENROUTER_URL'])), model


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    OPENROUTER, REQUESTY, 'https://api.atlascloud.ai.example.test/v1', 'https://example.test/api.atlascloud.ai/v1',
])
def test_atlascloud_rules_stay_on_the_atlas_host(endpoint):
    """Look-alike hosts keep the OpenRouter body and never map Atlas's Claude suffix ids."""
    assert P.resolve_router_model('anthropic/claude-haiku-5.5-ccmax', _dialect(endpoint)) == 'anthropic/claude-haiku-5.5-ccmax'
    if endpoint == REQUESTY:
        return
    client = create_chat_llm('google/gemini-2.5-flash-lite', endpoint, 'test-key', api_protocol=_dialect(endpoint))
    try:
        params = client._params([{'role': 'user', 'content': 'Synthetic test'}])
        assert params['extra_body'] == {'reasoning': {'effort': 'none'}}
        assert 'reasoning_effort' not in params
    finally:
        client.close()


@pytest.mark.unit
def test_standardcompute_routed_id_turns_thinking_off_and_focus_on():
    """Every Standard Compute profile default sends the OpenRouter dialect on its own host."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['standardcompute']
    endpoint = profile['OPENROUTER_URL']
    assert endpoint == 'https://api.stdcmpt.com/v1'
    models = {v for k, v in profile.items() if k.endswith('_MODEL')}
    assert 'StandardCompute' in models
    for model in models:
        assert P.get_extra_body(model, _dialect(endpoint)) == {'reasoning': {'effort': 'none'}}, model
        assert focus_extra_body(model, _dialect(endpoint)) == {'reasoning': {'effort': 'low'}}, model



@pytest.mark.unit
@pytest.mark.parametrize('native', ['claude-sonnet-5-5', 'claude-sonnet-4-6'])
def test_worldrouter_claude_value_lite_sends_native_thinking_block(native):
    """WorldRouter's Claude route id maps onto native Claude: regular and Focus both send the registered body."""
    model = f'{native}:value-lite'
    assert P.resolve_router_model(model, _dialect(WORLDROUTER)) == native
    expected = P.MODELS_EXTRA_BODY_MAP[native]
    bodies, instance_extra = _wire_bodies(model, WORLDROUTER, (
        {}, {'extra_body': focus_extra_body(model, _dialect(WORLDROUTER))},
    ))
    assert instance_extra == expected
    for body in bodies:
        assert body['thinking'] == expected['thinking']
        assert 'reasoning_effort' not in body and 'reasoning' not in body


@pytest.mark.unit
def test_worldrouter_default_models_are_registered():
    """Every WorldRouter profile default reaches a registered body on the WorldRouter host."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['worldrouter']
    assert profile['OPENROUTER_URL'] == WORLDROUTER
    models = {v for k, v in profile.items() if k.endswith('_MODEL')}
    assert models
    for model in models:
        assert P.get_extra_body(model, 'worldrouter'), model
        assert focus_extra_body(model, 'worldrouter'), model


@pytest.mark.unit
@pytest.mark.parametrize('endpoint', [
    OPENROUTER, REQUESTY, 'https://inference-api.worldrouter.ai.example.test/v1',
    'https://example.test/inference-api.worldrouter.ai/v1',
])
def test_worldrouter_rules_stay_on_the_worldrouter_host(endpoint):
    """Look-alike hosts never map WorldRouter's route-suffixed Claude id and send no thinking knob."""
    model = 'claude-sonnet-4-6:value-lite'
    assert P.resolve_router_model(model, _dialect(endpoint)) == model
    bodies, instance_extra = _wire_bodies(model, endpoint, (
        {}, {'extra_body': focus_extra_body(model, _dialect(endpoint))},
    ))
    assert not instance_extra
    for body in bodies:
        assert 'thinking' not in body and 'reasoning_effort' not in body and 'reasoning' not in body


@pytest.mark.unit
def test_nodecode_cyber_v1_turns_thinking_off_and_focus_on():
    """Nodecode Cyber v1 uses top-level reasoning_effort=none regularly and low on Focus."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['nodecode']
    assert profile['OPENROUTER_URL'] == NODECODE
    models = {v for k, v in profile.items() if k.endswith('_MODEL')}
    assert models == {'nodecode-cyber-v1'}
    # Identity matters: _THINKING_ENABLE_FORM pairs by id(), and chat_tools_extra_body matches
    # EXTRA_BODY_OPENAI_NATIVE by identity (Nodecode must not share it, see the next test).
    assert P.MODELS_EXTRA_BODY_MAP['nodecode-cyber-v1'] is P.EXTRA_BODY_REASONING_EFFORT_NONE
    assert P.get_extra_body('nodecode-cyber-v1', _dialect(NODECODE)) == {'reasoning_effort': 'none'}
    focus = focus_extra_body('nodecode-cyber-v1', _dialect(NODECODE))
    assert focus == {'reasoning_effort': 'low'}
    bodies, instance_extra = _wire_bodies('nodecode-cyber-v1', NODECODE, ({}, {'extra_body': focus}))
    assert instance_extra == {'reasoning_effort': 'none'}
    assert bodies[0]['reasoning_effort'] == 'none'
    assert bodies[1]['reasoning_effort'] == 'low'
    for body in bodies:
        assert 'thinking' not in body and 'reasoning' not in body


@pytest.mark.unit
def test_nodecode_focus_turn_keeps_low_effort_when_tools_are_sent():
    """Nodecode takes tools with reasoning_effort=low (measured 2026-12-12), so Focus keeps thinking.

    OpenAI's Chat Completions refuse that pair and chat_tools_extra_body pulls those models back to
    none; the Nodecode model must stay out of that rule."""
    tools = [{'type': 'function', 'function': {
        'name': 'look', 'parameters': {'type': 'object', 'properties': {}},
    }}]
    focus = focus_extra_body('nodecode-cyber-v1', _dialect(NODECODE))
    bodies, _ = _wire_bodies('nodecode-cyber-v1', NODECODE, (
        {'tools': tools}, {'extra_body': focus, 'tools': tools},
    ))
    assert bodies[0]['reasoning_effort'] == 'none'
    assert bodies[1]['reasoning_effort'] == 'low'
    assert bodies[1]['tools'] == tools
    assert focus == {'reasoning_effort': 'low'}


@pytest.mark.unit
def test_hopscotch_glm_sends_top_level_effort_both_ways():
    """z-ai/glm-5.3 gets reasoning_effort=low regularly (the floor there) and high on Focus
    (measured 2026-12-26), though the registry has one low body for both modes."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES

    profile = DEFAULT_ASSIST_API_PROFILES['hopscotch']
    assert profile['OPENROUTER_URL'] == HOPSCOTCH
    model = 'z-ai/glm-5.3'
    assert P.resolve_router_model(model, _dialect(HOPSCOTCH)) == 'glm-5.3'
    focus = focus_extra_body(model, _dialect(HOPSCOTCH))
    tools = [{'type': 'function', 'function': {
        'name': 'look', 'parameters': {'type': 'object', 'properties': {}},
    }}]
    bodies, _ = _wire_bodies(model, HOPSCOTCH, (
        {}, {'extra_body': focus}, {'tools': tools}, {'extra_body': focus, 'tools': tools},
    ))
    assert [body['reasoning_effort'] for body in bodies] == ['low', 'high', 'low', 'high']
    # GLM behind Hopscotch ignores max_completion_tokens (measured 2026-12-17).
    assert P.get_token_limit_field(_dialect(HOPSCOTCH)) == 'max_tokens'
    for body in bodies:
        assert 'thinking' not in body
        assert 'enable_thinking' not in body


@pytest.mark.unit
def test_hopscotch_glm_flash_keeps_the_registered_low_effort():
    """z-ai/glm-5.3-flash (every chat slot's default) maps onto glm-5.3-flash, whose low effort Hopscotch accepts."""
    model = 'z-ai/glm-5.3-flash'
    assert P.resolve_router_model(model, _dialect(HOPSCOTCH)) == 'glm-5.3-flash'
    bodies, _ = _wire_bodies(model, HOPSCOTCH, ({},))
    assert bodies[0]['reasoning_effort'] == 'low'
    assert 'thinking' not in bodies[0]


@pytest.mark.unit
def test_hopscotch_rules_stay_on_the_hopscotch_dialect():
    """A custom slot or the native GLM provider keeps the registered body on Focus turns too."""
    assert P.resolve_router_model('z-ai/glm-5.3', '') == 'z-ai/glm-5.3'
    for dialect in ('', 'glm', 'glm_coding_plan'):
        assert P.get_extra_body('glm-5.3', dialect) == {'reasoning_effort': 'low'}
        assert focus_extra_body('glm-5.3', dialect) == {'reasoning_effort': 'low'}


@pytest.mark.unit
@pytest.mark.parametrize('model', ['glm-5.3', 'glm-5.4'])
def test_glm_coding_plan_models_never_send_a_thinking_block(model):
    """GLM-5.3 / 5.4 always think and do not support thinking:{type:disabled}; low is the floor.

    They are the GLM Coding Plan's memory / agent / summary defaults."""
    tools = [{'type': 'function', 'function': {
        'name': 'look', 'parameters': {'type': 'object', 'properties': {}},
    }}]
    focus = focus_extra_body(model, _dialect(GLM_CODING_PLAN))
    bodies, _ = _wire_bodies(model, GLM_CODING_PLAN, (
        {}, {'extra_body': focus}, {'tools': tools},
    ))
    for body in bodies:
        assert body['reasoning_effort'] == 'low'
        assert 'thinking' not in body
        assert 'enable_thinking' not in body


@pytest.mark.unit
@pytest.mark.parametrize('model', ['glm-5.3', 'glm-5.4'])
@pytest.mark.parametrize('api_protocol', ['anthropic', '', None])
def test_glm_on_the_anthropic_protocol_keeps_the_thinking_block(model, api_protocol):
    """The Messages API client drops reasoning_effort, which would leave the model at its default
    max. Zhipu's Anthropic-compatible endpoint runs thinking:{type:disabled} as low.

    A manual slot on such a gateway has no dialect, only the provider type. Those slots have no
    Focus turns; a conversation slot on this protocol always carries the dialect."""
    llm = create_chat_llm(model, 'https://open.bigmodel.cn/api/anthropic', 'test-key',
                          provider_type='anthropic', api_protocol=api_protocol)
    try:
        messages = [{'role': 'user', 'content': 'Synthetic reasoning test'}]
        regular = llm._build_payload_for_call(messages, {})
        assert regular['thinking'] == {'type': 'disabled'}
        assert 'reasoning_effort' not in regular
        if api_protocol:
            focus = llm._build_payload_for_call(messages, {'extra_body': focus_extra_body(model, api_protocol)})
            assert focus['thinking'] == {'type': 'enabled'}
            assert 'reasoning_effort' not in focus
    finally:
        llm.close()


@pytest.mark.unit
def test_hopscotch_maps_only_measured_glm_ids():
    """z-ai/glm-5.1 and 5.2 keep the GLM forms Hopscotch accepts (measured 2026-12-20); other
    z-ai/ ids stay unregistered, so no unmeasured thinking body is sent."""
    for model, upstream in (('z-ai/glm-5.1', 'glm-5.1'), ('z-ai/glm-5.2', 'glm-5.2')):
        assert P.resolve_router_model(model, _dialect(HOPSCOTCH)) == upstream
        bodies, _ = _wire_bodies(model, HOPSCOTCH, ({},))
        assert bodies[0]['thinking'] == {'type': 'disabled'}
    for model in ('z-ai/glm-5.4', 'z-ai/glm-4.7-flash', 'z-ai/glm-5-turbo'):
        assert P.resolve_router_model(model, _dialect(HOPSCOTCH)) == model
        bodies, _ = _wire_bodies(model, HOPSCOTCH, ({},))
        assert 'thinking' not in bodies[0]
        assert 'reasoning_effort' not in bodies[0]


@pytest.mark.unit
def test_aiapi_network_default_model_sends_top_level_effort():
    """AI API (aiapi.network) follows reasoning_effort=none reliably, thinking:{type:disabled} not, so
    deepseek-v4.1-flash (every slot's default) gets a top-level effort: none on regular turns, low on
    Focus, also with tools. Background memory calls send no thinking field and keep native thinking.

    Measured 2026-12-31 on api.aiapi.network with a long-answer prompt and a cap of 40:
      - cap: all 42 non-streamed answers stopped at completion_tokens 40 with finish_reason length,
        under max_completion_tokens and under max_tokens, thinking on or off. The 4 streamed ones also
        ended with length (no usage requested). So the default cap field stays.
      - thinking:{type:disabled}, not streamed: 40 reasoning tokens and no text in 7 of 7 with
        max_completion_tokens and in 3 of 7 with max_tokens.
      - reasoning_effort=none, alone or with thinking disabled: text and no reasoning in 20 of 20
        (17 reported 0 reasoning tokens, 3 left the count out).
    Measured 2026-12-30 through the app, before this row: 48 reasoning tokens on one Focus turn with
    thinking:{type:enabled}. 2026-12-31, reasoning_effort=low: 93 on one Focus turn."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES
    from utils.decision_client.schema import infer_decision_protocol

    profile = DEFAULT_ASSIST_API_PROFILES['aiapi_network']
    assert profile['OPENROUTER_URL'] == AIAPI_NETWORK
    model = 'deepseek-v4.1-flash'
    assert {value for key, value in profile.items() if key.endswith('_MODEL')} == {model}
    dialect = _dialect(AIAPI_NETWORK)
    # The endpoint has no decision route, so the decision slot must stay on chat completions.
    assert infer_decision_protocol(
        model, AIAPI_NETWORK, dialect=dialect,
        profile_protocol=profile['DECISION_PROTOCOL'], profile_model=model,
    ) == 'chat_fallback'
    focus = focus_extra_body(model, dialect)
    tools = [{'type': 'function', 'function': {
        'name': 'look', 'parameters': {'type': 'object', 'properties': {}},
    }}]
    memory = P.memory_thinking_extra_body(dialect, 8192)
    bodies, _ = _wire_bodies(model, AIAPI_NETWORK, (
        {'max_completion_tokens': 40}, {'extra_body': focus}, {'tools': tools},
        {'extra_body': focus, 'tools': tools}, {'extra_body': memory},
    ))
    assert [body.get('reasoning_effort') for body in bodies] == ['none', 'low', 'none', 'low', None]
    assert all('thinking' not in body and 'enable_thinking' not in body for body in bodies)
    assert P.get_token_limit_field(dialect) == 'max_completion_tokens'
    assert bodies[0]['max_completion_tokens'] == 40 and 'max_tokens' not in bodies[0]
