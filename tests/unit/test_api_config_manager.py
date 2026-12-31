"""
Unit tests for API configuration management:
- Keybook save/load round-trip
- Custom API toggle (enableCustomApi) isolation
- Core/Assist provider hierarchy and fallback
- Assist follows core when free
- MiniMax key: no fallback to CORE_API_KEY
- Provider exclusion: core vs assist separation
- Hot-reload: config changes take effect after reload
- Custom API key empty string is valid (local providers)
- get_model_api_config fallback chains
- MiniMax / Qwen voice clone key resolution
"""

import json
import os
import pytest
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../../')))

# Saving the settings calls the memory server and the agent server; see the fixture.
pytestmark = pytest.mark.usefixtures("no_sibling_services")


@pytest.fixture()
def config_manager(clean_user_data_dir):
    """Return the patched ConfigManager singleton pointing at a temp dir."""
    from utils.config_manager import get_config_manager
    cm = get_config_manager('N.E.K.O')
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    yield cm


def _write_core_config(cm, data: dict):
    """Write core_config.json into the temp config dir and clear cache."""
    path = cm.get_config_path('core_config.json')
    with open(str(path), 'w', encoding='utf-8') as f:
        json.dump(data, f)
    cm._core_config_cache = None


# ---------------------------------------------------------------------------
# 1. Keybook: save 12 keys, reload, all come back
# ---------------------------------------------------------------------------
class TestKeybookSaveLoad:

    ALL_KEY_FIELDS = {
        'assistApiKeyQwen': 'ASSIST_API_KEY_QWEN',
        'assistApiKeyQwenIntl': 'ASSIST_API_KEY_QWEN_INTL',
        'assistApiKeyOpenai': 'ASSIST_API_KEY_OPENAI',
        'assistApiKeyGlm': 'ASSIST_API_KEY_GLM',
        'assistApiKeyStep': 'ASSIST_API_KEY_STEP',
        'assistApiKeySilicon': 'ASSIST_API_KEY_SILICON',
        'assistApiKeyGemini': 'ASSIST_API_KEY_GEMINI',
        'assistApiKeyKimi': 'ASSIST_API_KEY_KIMI',
        'assistApiKeyKimiCode': 'ASSIST_API_KEY_KIMI_CODE',
        'assistApiKeyDeepseek': 'ASSIST_API_KEY_DEEPSEEK',
        'assistApiKeyDoubao': 'ASSIST_API_KEY_DOUBAO',
        'assistApiKeyDoubaoTts': 'ASSIST_API_KEY_DOUBAO_TTS',
        'assistApiKeyQwenTokenPlan': 'ASSIST_API_KEY_QWEN_TOKEN_PLAN',
        'assistApiKeyMinimax': 'ASSIST_API_KEY_MINIMAX',
        'assistApiKeyMinimaxIntl': 'ASSIST_API_KEY_MINIMAX_INTL',
        'assistApiKeyMimo': 'ASSIST_API_KEY_MIMO',
        'assistApiKeyMimoTokenPlan': 'ASSIST_API_KEY_MIMO_TOKEN_PLAN',
        'assistApiKeyGrok': 'ASSIST_API_KEY_GROK',
        'assistApiKeyRequesty': 'ASSIST_API_KEY_REQUESTY',
        'assistApiKeyOpper': 'ASSIST_API_KEY_OPPER',
        'assistApiKeyAtlascloud': 'ASSIST_API_KEY_ATLASCLOUD',
        'assistApiKeyStandardcompute': 'ASSIST_API_KEY_STANDARDCOMPUTE',
        'assistApiKeyCheaperinference': 'ASSIST_API_KEY_CHEAPERINFERENCE',
        'assistApiKeyMartllm': 'ASSIST_API_KEY_MARTLLM',
        'assistApiKeyWorldrouter': 'ASSIST_API_KEY_WORLDROUTER',
        'assistApiKeyNodecode': 'ASSIST_API_KEY_NODECODE',
        'assistApiKeyHopscotch': 'ASSIST_API_KEY_HOPSCOTCH',
        'assistApiKeyQuicksilverpro': 'ASSIST_API_KEY_QUICKSILVERPRO',
    }

    @pytest.mark.unit
    def test_round_trip_all_keys(self, config_manager):
        """Write 12 keybook keys → reload → verify all are correctly read."""
        payload = {
            'coreApiKey': 'sk-core-test-key',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        }
        for camel, _ in self.ALL_KEY_FIELDS.items():
            payload[camel] = f'sk-test-{camel}'

        _write_core_config(config_manager, payload)
        cfg = config_manager.get_core_config()

        for camel, upper in self.ALL_KEY_FIELDS.items():
            assert cfg[upper] == f'sk-test-{camel}', (
                f'{upper} should be "sk-test-{camel}", got "{cfg[upper]}"'
            )

    @pytest.mark.unit
    def test_missing_keys_gated_fallback_to_core_key(self, config_manager):
        """Only slots for the selected coreApi/assistApi fall back to CORE_API_KEY;
        all others remain empty strings so the primary key is not broadcast throughout Key Book."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': 'openai',
        })
        cfg = config_manager.get_core_config()

        # The two selected providers should fall back.
        assert cfg['ASSIST_API_KEY_QWEN'] == 'sk-core-master'
        assert cfg['ASSIST_API_KEY_OPENAI'] == 'sk-core-master'

        # All other slots remain empty, without contamination from CORE_API_KEY.
        for upper in ['ASSIST_API_KEY_GLM', 'ASSIST_API_KEY_STEP',
                       'ASSIST_API_KEY_SILICON', 'ASSIST_API_KEY_GEMINI',
                       'ASSIST_API_KEY_KIMI', 'ASSIST_API_KEY_KIMI_CODE',
                       'ASSIST_API_KEY_DEEPSEEK',
                       'ASSIST_API_KEY_DOUBAO', 'ASSIST_API_KEY_DOUBAO_TTS', 'ASSIST_API_KEY_GROK',
                       'ASSIST_API_KEY_CLAUDE', 'ASSIST_API_KEY_OPENROUTER',
                       'ASSIST_API_KEY_ORCAROUTER',
                       'ASSIST_API_KEY_REQUESTY',
                       'ASSIST_API_KEY_OPPER',
                       'ASSIST_API_KEY_ATLASCLOUD',
                       'ASSIST_API_KEY_STANDARDCOMPUTE',
                       'ASSIST_API_KEY_CHEAPERINFERENCE',
                       'ASSIST_API_KEY_MARTLLM',
                       'ASSIST_API_KEY_WORLDROUTER',
                       'ASSIST_API_KEY_NODECODE',
                       'ASSIST_API_KEY_HOPSCOTCH',
                       'ASSIST_API_KEY_QUICKSILVERPRO',
                       'ASSIST_API_KEY_QWEN_INTL',
                       'ASSIST_API_KEY_MINIMAX', 'ASSIST_API_KEY_MINIMAX_INTL',
                       'ASSIST_API_KEY_MIMO']:
            assert cfg[upper] == '', (
                f'{upper} 未被选中，不应 fallback 到 CORE_API_KEY'
            )

    @pytest.mark.unit
    def test_qwen_intl_fallback_when_selected(self, config_manager):
        """qwen_intl is a valid coreApi and should fall back when selected, symmetrically with other providers."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen_intl',
            'assistApi': 'qwen_intl',
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_QWEN_INTL'] == 'sk-core-master'

    @pytest.mark.unit
    def test_opper_never_fallbacks_when_selected(self, config_manager):
        """Opper is assist-only and needs its own key: selected with an empty key, it must not fall back to CORE_API_KEY."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': 'opper',
            'assistApiKeyOpper': '',
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_OPPER'] == ''
        assert cfg['OPENROUTER_API_KEY'] == ''

    @pytest.mark.unit
    def test_free_core_does_not_fill_paid_assist_when_key_empty(self, config_manager):
        """With core=free, an empty non-free assist key must not fall back to free-access."""
        _write_core_config(config_manager, {
            'coreApiKey': 'free-access',
            'coreApi': 'free',
            'assistApi': 'qwen',
            'assistApiKeyQwen': '',
        })
        cfg = config_manager.get_core_config()

        assert cfg['CORE_API_KEY'] == 'free-access'
        assert cfg['CORE_API_TYPE'] == 'free'
        assert cfg['assistApi'] == 'qwen'
        assert cfg['ASSIST_API_KEY_QWEN'] == ''
        assert cfg['AUDIO_API_KEY'] == ''
        assert cfg['OPENROUTER_API_KEY'] == ''
        assert cfg['AGENT_MODEL_API_KEY'] == ''
        conversation_cfg = config_manager.get_model_api_config('conversation')
        assert conversation_cfg['api_key'] == ''

    @pytest.mark.unit
    def test_free_core_preserves_paid_assist_explicit_key(self, config_manager):
        """With core=free, an explicitly supplied non-free assist key must still take effect."""
        _write_core_config(config_manager, {
            'coreApiKey': 'free-access',
            'coreApi': 'free',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-assist-qwen',
        })
        cfg = config_manager.get_core_config()

        assert cfg['ASSIST_API_KEY_QWEN'] == 'sk-assist-qwen'
        assert cfg['AUDIO_API_KEY'] == 'sk-assist-qwen'
        assert cfg['OPENROUTER_API_KEY'] == 'sk-assist-qwen'
        assert cfg['AGENT_MODEL_API_KEY'] == 'sk-assist-qwen'

    @pytest.mark.unit
    def test_qwen_intl_uses_saved_successful_us_url(self, config_manager):
        """After qwen_intl connectivity testing selects the US URL, runtime configuration should use that URL."""
        us_url = 'https://dashscope-us.aliyuncs.com/compatible-mode/v1'
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen_intl',
            'assistApi': 'qwen_intl',
            'resolvedProviderUrls': {
                'assist:qwen_intl': us_url,
            },
        })
        cfg = config_manager.get_core_config()
        assert cfg['OPENROUTER_URL'] == us_url

    @pytest.mark.unit
    def test_qwen_intl_ignores_resolved_url_outside_candidates(self, config_manager):
        """A saved resolved URL outside the provider's candidates must not contaminate runtime configuration."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen_intl',
            'assistApi': 'qwen_intl',
            'resolvedProviderUrls': {
                'assist:qwen_intl': 'https://evil.example.com/v1',
            },
        })
        cfg = config_manager.get_core_config()
        assert cfg['OPENROUTER_URL'] == 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1'

    @pytest.mark.unit
    def test_mimo_token_plan_overrides_only_when_mimo_assist_selected(self, config_manager):
        """MiMo Token Plan is scoped to assistApi=mimo and uses its own tp key."""
        token_plan_url = 'https://token-plan-sgp.xiaomimimo.com/v1'
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'assistApiKeyMimo': 'sk-regular-mimo',
            'useMimoTokenPlan': True,
            'assistApiKeyMimoTokenPlan': 'tp-mimo-token-plan',
            'resolvedProviderUrls': {
                'assist:mimo_token_plan': token_plan_url,
            },
        })
        cfg = config_manager.get_core_config()
        assert cfg['OPENROUTER_URL'] == token_plan_url
        assert cfg['OPENROUTER_API_KEY'] == 'tp-mimo-token-plan'
        # MiMo is assist-only: its key never stands in for the CosyVoice audio key.
        assert cfg['AUDIO_API_KEY'] == 'sk-core-master'
        assert cfg['ASSIST_API_KEY_MIMO'] == 'sk-regular-mimo'
        assert cfg['ASSIST_API_KEY_MIMO_TOKEN_PLAN'] == 'tp-mimo-token-plan'

    @pytest.mark.unit
    def test_mimo_token_plan_toggle_does_not_affect_other_assist_api(self, config_manager):
        """Leaving MiMo disables Token Plan routing even if the toggle/key remain saved."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-assist-qwen',
            'useMimoTokenPlan': True,
            'assistApiKeyMimo': 'sk-regular-mimo',
            'assistApiKeyMimoTokenPlan': 'tp-mimo-token-plan',
            'resolvedProviderUrls': {
                'assist:mimo_token_plan': 'https://token-plan-sgp.xiaomimimo.com/v1',
            },
        })
        cfg = config_manager.get_core_config()
        assert cfg['assistApi'] == 'qwen'
        assert cfg['OPENROUTER_URL'] == 'https://dashscope.aliyuncs.com/compatible-mode/v1'
        assert cfg['OPENROUTER_API_KEY'] == 'sk-assist-qwen'

    @pytest.mark.unit
    @pytest.mark.parametrize('assist_api', ['minimax', 'minimax_intl'])
    def test_minimax_never_fallbacks(self, config_manager, assist_api):
        """MiniMax is assist-only (TTS-specific), outside the coreApi candidates;
        coreApiKey is never a minimax-compatible key. Do not fall back even with assistApi=minimax*,
        which would insert an invalid TTS credential and cause 401.
        Parametrize both variants to prevent a regression affecting only the international version."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': assist_api,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_MINIMAX'] == ''
        assert cfg['ASSIST_API_KEY_MINIMAX_INTL'] == ''


class TestRequestyResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('requesty_key', ['', 'sk-requesty-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, requesty_key,
    ):
        """Resolve each Requesty task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'requesty',
            'assistApiKeyRequesty': requesty_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['CORE_API_KEY'] == core_key
        assert cfg['CORE_API_TYPE'] == core_provider
        assert cfg['ASSIST_API_KEY_REQUESTY'] == requesty_key
        assert cfg['OPENROUTER_API_KEY'] == requesty_key
        assert cfg['AUDIO_API_KEY'] == (
            core_key if core_provider != 'free' else ''
        )
        assert cfg['AGENT_MODEL_API_KEY'] == requesty_key
        for task, model in {
            'conversation': 'google/gemini-3.5-flash-lite',
            'summary': 'google/gemini-3.5-flash-lite',
            'emotion': 'google/gemini-3.5-flash-lite',
            'vision': 'google/gemini-3.5-flash-lite',
            'agent': 'google/gemini-4-hydrogen',
        }.items():
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == requesty_key, task
            assert resolved['base_url'] == 'https://router.requesty.ai/v1', task
            assert resolved['model'] == model, task
            assert resolved['provider_type'] == 'openai_compatible', task

    @pytest.mark.unit
    def test_missing_key_does_not_use_legacy_assist_defaults(self, config_manager, monkeypatch):
        """Clear legacy router defaults while retaining the independent audio key."""
        import config

        monkeypatch.setattr(config, 'DEFAULT_AUDIO_API_KEY', 'sk-legacy-audio')
        monkeypatch.setattr(config, 'DEFAULT_OPENROUTER_API_KEY', 'sk-legacy-router')
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-other-core',
            'assistApi': 'requesty',
        })
        cfg = config_manager.get_core_config()
        assert cfg['AUDIO_API_KEY'] == 'sk-legacy-audio'
        assert cfg['OPENROUTER_API_KEY'] == ''
        assert config_manager.get_model_api_config('conversation')['api_key'] == ''

    @pytest.mark.unit
    @pytest.mark.parametrize('requesty_key', ['', 'sk-requesty-dedicated'])
    def test_requesty_key_preserves_cosyvoice_voice_storage(self, config_manager, requesty_key):
        """A Requesty text key must not change voice buckets across assist switches."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': 'requesty',
            'assistApiKeyRequesty': requesty_key,
        })
        config_manager.save_voice_for_current_api('cosyvoice-existing', {
            'name': 'Existing cloned voice',
            'provider': 'cosyvoice',
        })
        stored = config_manager.load_voice_storage()
        assert 'cosyvoice-existing' in stored['sk-dashscope-core']
        assert 'cosyvoice-existing' in config_manager.get_voices_for_current_api(for_listing=True)
        assert config_manager.get_model_api_config('conversation')['api_key'] == requesty_key
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': 'qwen',
            'assistApiKeyRequesty': requesty_key,
        })
        assert 'cosyvoice-existing' in config_manager.get_voices_for_current_api(for_listing=True)
        assert config_manager.get_core_config()['AUDIO_API_KEY'] == 'sk-dashscope-core'


class TestOpperResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('opper_key', ['', 'sk-opper-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, opper_key,
    ):
        """Resolve each Opper task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'opper',
            'assistApiKeyOpper': opper_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['CORE_API_KEY'] == core_key
        assert cfg['CORE_API_TYPE'] == core_provider
        assert cfg['ASSIST_API_KEY_OPPER'] == opper_key
        assert cfg['OPENROUTER_API_KEY'] == opper_key
        assert cfg['AUDIO_API_KEY'] == (
            core_key if core_provider != 'free' else ''
        )
        assert cfg['AGENT_MODEL_API_KEY'] == opper_key
        for task in ('conversation', 'summary', 'emotion', 'vision', 'agent'):
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == opper_key, task
            assert resolved['base_url'] == 'https://api.opper.ai/v3/compat', task
            assert resolved['model'] == ('gpt-6.1-terra' if task == 'agent' else 'gpt-6-luna'), task
            assert resolved['provider_type'] == 'openai_compatible', task

    @pytest.mark.unit
    def test_missing_key_does_not_use_legacy_assist_defaults(self, config_manager, monkeypatch):
        """Clear legacy router defaults while retaining the independent audio key."""
        import config

        monkeypatch.setattr(config, 'DEFAULT_AUDIO_API_KEY', 'sk-legacy-audio')
        monkeypatch.setattr(config, 'DEFAULT_OPENROUTER_API_KEY', 'sk-legacy-router')
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-other-core',
            'assistApi': 'opper',
        })
        cfg = config_manager.get_core_config()
        assert cfg['AUDIO_API_KEY'] == 'sk-legacy-audio'
        assert cfg['OPENROUTER_API_KEY'] == ''
        assert config_manager.get_model_api_config('conversation')['api_key'] == ''

    @pytest.mark.unit
    @pytest.mark.parametrize('opper_key', ['', 'sk-opper-dedicated'])
    def test_opper_key_preserves_cosyvoice_voice_storage(self, config_manager, opper_key):
        """An Opper text key must not change voice buckets across assist switches."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': 'opper',
            'assistApiKeyOpper': opper_key,
        })
        config_manager.save_voice_for_current_api('cosyvoice-existing', {
            'name': 'Existing cloned voice',
            'provider': 'cosyvoice',
        })
        stored = config_manager.load_voice_storage()
        assert 'cosyvoice-existing' in stored['sk-dashscope-core']
        assert 'cosyvoice-existing' in config_manager.get_voices_for_current_api(for_listing=True)
        assert config_manager.get_model_api_config('conversation')['api_key'] == opper_key
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': 'qwen',
            'assistApiKeyOpper': opper_key,
        })
        assert 'cosyvoice-existing' in config_manager.get_voices_for_current_api(for_listing=True)
        assert config_manager.get_core_config()['AUDIO_API_KEY'] == 'sk-dashscope-core'



def _load_provider_catalog() -> dict:
    path = os.path.join(os.path.dirname(__file__), '../../config/api_providers.json')
    with open(path, encoding='utf-8') as f:
        return json.load(f)


_PROVIDER_CATALOG = _load_provider_catalog()
# Selectable assist providers that can never be coreApi; vllm_omni is TTS-only.
_ASSIST_ONLY_PROVIDERS = sorted(
    set(_PROVIDER_CATALOG['assist_api_providers'])
    - set(_PROVIDER_CATALOG['core_api_providers'])
    - {'vllm_omni'}
    - {key for key, profile in _PROVIDER_CATALOG['assist_api_providers'].items()
       if profile.get('auth_type') == 'oauth'}
)


class TestAtlasCloudResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('atlascloud_key', ['', 'apikey-atlascloud-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, atlascloud_key,
    ):
        """Resolve each Atlas Cloud task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'atlascloud',
            'assistApiKeyAtlascloud': atlascloud_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['CORE_API_KEY'] == core_key
        assert cfg['ASSIST_API_KEY_ATLASCLOUD'] == atlascloud_key
        assert cfg['OPENROUTER_API_KEY'] == atlascloud_key
        assert cfg['AUDIO_API_KEY'] == (
            core_key if core_provider != 'free' else ''
        )
        assert cfg['AGENT_MODEL_API_KEY'] == atlascloud_key
        for task, model in {
            'conversation': 'google/gemini-3.5-flash-lite',
            'summary': 'deepseek-ai/deepseek-v4-flash',
            'emotion': 'google/gemini-3.5-flash-lite',
            'vision': 'google/gemini-3.5-flash-lite',
            'agent': 'google/gemini-4-hydrogen',
        }.items():
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == atlascloud_key, task
            assert resolved['base_url'] == 'https://api.atlascloud.ai/v1', task
            assert resolved['model'] == model, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestStandardComputeResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('sc_key', ['', 'sk-sc-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, sc_key,
    ):
        """Resolve each Standard Compute task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'standardcompute',
            'assistApiKeyStandardcompute': sc_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_STANDARDCOMPUTE'] == sc_key
        assert cfg['OPENROUTER_API_KEY'] == sc_key
        assert cfg['AGENT_MODEL_API_KEY'] == sc_key
        for task in ('conversation', 'memory', 'recognition', 'decision', 'vision', 'agent'):
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == sc_key, task
            assert resolved['base_url'] == 'https://api.stdcmpt.com/v1', task
            assert resolved['model'] == 'StandardCompute', task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestCheaperInferenceResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('ci_key', ['', 'apikey-cheaperinference-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, ci_key,
    ):
        """Resolve each Cheaper Inference task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'cheaperinference',
            'assistApiKeyCheaperinference': ci_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_CHEAPERINFERENCE'] == ci_key
        assert cfg['OPENROUTER_API_KEY'] == ci_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == ci_key
        for task, model in {
            'conversation': 'gpt-6-luna',
            'memory': 'gpt-6-luna',
            'recognition': 'gpt-6-luna',
            'decision': 'gpt-6-luna',
            'vision': 'gpt-6-luna',
            'agent': 'gpt-6.1-terra',
        }.items():
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == ci_key, task
            assert resolved['base_url'] == 'https://api.cheaperinference.com/v1', task
            assert resolved['model'] == model, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestMartLLMResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('martllm_key', ['', 'sk-martllm-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, martllm_key,
    ):
        """Resolve each MartLLM task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'martllm',
            'assistApiKeyMartllm': martllm_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_MARTLLM'] == martllm_key
        assert cfg['OPENROUTER_API_KEY'] == martllm_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == martllm_key
        for task, model in {
            'conversation': 'google/gemini-3.1-flash-lite',
            'memory': 'deepseek/deepseek-v4.1-flash',
            'recognition': 'google/gemini-3.5-flash-lite',
            'decision': 'deepseek/deepseek-v4.1-flash',
            'vision': 'google/gemini-3.1-flash-lite',
            'agent': 'google/gemini-4-hydrogen',
        }.items():
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == martllm_key, task
            assert resolved['base_url'] == 'https://api.martllm.com/v1', task
            assert resolved['model'] == model, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestWorldRouterResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('wr_key', ['', 'sk-worldrouter-dedicated'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, wr_key,
    ):
        """Resolve each WorldRouter task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'worldrouter',
            'assistApiKeyWorldrouter': wr_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_WORLDROUTER'] == wr_key
        assert cfg['OPENROUTER_API_KEY'] == wr_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == wr_key
        for task, model in {
            'conversation': 'claude-sonnet-5-5:value-lite',
            'memory': 'deepseek-v4-flash',
            'recognition': 'deepseek-v4-flash',
            'decision': 'deepseek-v4-flash',
            'vision': 'claude-sonnet-5-5:value-lite',
            'agent': 'claude-sonnet-5-5:value-lite',
        }.items():
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == wr_key, task
            assert resolved['base_url'] == 'https://inference-api.worldrouter.ai/v1', task
            assert resolved['model'] == model, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestNodecodeResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('nc_key', ['', 'sk-nc-dedicated-test'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, nc_key,
    ):
        """Resolve each Nodecode task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'nodecode',
            'assistApiKeyNodecode': nc_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_NODECODE'] == nc_key
        assert cfg['OPENROUTER_API_KEY'] == nc_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == nc_key
        for task in ('conversation', 'memory', 'recognition', 'decision', 'vision', 'agent'):
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == nc_key, task
            assert resolved['base_url'] == 'https://api.nodecode.ai/v1', task
            assert resolved['model'] == 'nodecode-cyber-v1', task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestHopscotchResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('hs_key', ['', 'sk-hs-dedicated-test'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, hs_key,
    ):
        """Resolve each Hopscotch task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'hopscotch',
            'assistApiKeyHopscotch': hs_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_HOPSCOTCH'] == hs_key
        assert cfg['OPENROUTER_API_KEY'] == hs_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == hs_key
        for task in ('conversation', 'memory', 'recognition', 'decision', 'vision', 'agent'):
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == hs_key, task
            assert resolved['base_url'] == 'https://api.hopscotchlabs.ai/v1', task
            expected = 'typesafe/jev-1.14.0' if task == 'decision' else 'z-ai/glm-5.3-flash'
            assert resolved['model'] == expected, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestQuicksilverproResolution:
    @pytest.mark.unit
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai', 'free'])
    @pytest.mark.parametrize('qsp_key', ['', 'sk-qsp-dedicated-test'])
    def test_selected_provider_credentials_and_models(
        self, config_manager, core_provider, qsp_key,
    ):
        """Resolve each QuickSilver Pro task without borrowing another provider's key."""
        core_key = 'free-access' if core_provider == 'free' else 'sk-other-core'
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': core_key,
            'assistApi': 'quicksilverpro',
            'assistApiKeyQuicksilverpro': qsp_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_QUICKSILVERPRO'] == qsp_key
        assert cfg['OPENROUTER_API_KEY'] == qsp_key
        assert cfg['AUDIO_API_KEY'] == (core_key if core_provider != 'free' else '')
        assert cfg['AGENT_MODEL_API_KEY'] == qsp_key
        for task in ('conversation', 'memory', 'recognition', 'decision', 'vision', 'agent'):
            resolved = config_manager.get_model_api_config(task)
            assert resolved['api_key'] == qsp_key, task
            assert resolved['base_url'] == 'https://api.quicksilverpro.io/v1', task
            expected = {'memory': 'gpt-6-luna', 'decision': 'jev-1.13'}.get(task, 'deepseek-v4.1-flash-1214')
            assert resolved['model'] == expected, task
            assert resolved['provider_type'] == 'openai_compatible', task


class TestAssistOnlyKeyIsolation:
    """coreApiKey always belongs to another vendor when the assist provider is assist-only."""

    @pytest.mark.unit
    def test_catalog_has_assist_only_providers(self):
        assert {
            'deepseek', 'orcarouter', 'requesty', 'opper', 'atlascloud', 'standardcompute', 'cheaperinference',
            'martllm', 'worldrouter', 'nodecode', 'hopscotch', 'quicksilverpro',
        } <= set(_ASSIST_ONLY_PROVIDERS)
        assert not {'qwen', 'openai', 'free'} & set(_ASSIST_ONLY_PROVIDERS)

    @pytest.mark.unit
    @pytest.mark.parametrize('provider', _ASSIST_ONLY_PROVIDERS)
    @pytest.mark.parametrize('core_provider', ['qwen', 'openai'])
    @pytest.mark.parametrize('dedicated_key', ['', 'sk-assist-dedicated'])
    def test_key_never_borrows_core_or_replaces_audio(
        self, config_manager, provider, core_provider, dedicated_key,
    ):
        config_field = _PROVIDER_CATALOG['api_key_registry'][provider]['config_field']
        runtime_field = _PROVIDER_CATALOG['assist_api_key_fields'][provider]
        _write_core_config(config_manager, {
            'coreApi': core_provider,
            'coreApiKey': 'sk-other-core',
            'assistApi': provider,
            config_field: dedicated_key,
        })
        cfg = config_manager.get_core_config()
        assert cfg[runtime_field] == dedicated_key
        assert cfg['OPENROUTER_API_KEY'] == dedicated_key
        assert cfg['AGENT_MODEL_API_KEY'] == dedicated_key
        assert cfg['AUDIO_API_KEY'] == 'sk-other-core'
        assert config_manager.get_model_api_config('conversation')['api_key'] == dedicated_key

    @pytest.mark.unit
    @pytest.mark.parametrize('provider', _ASSIST_ONLY_PROVIDERS)
    def test_key_preserves_cosyvoice_voice_storage(self, config_manager, provider):
        config_field = _PROVIDER_CATALOG['api_key_registry'][provider]['config_field']
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': 'qwen',
            config_field: 'sk-assist-dedicated',
        })
        config_manager.save_voice_for_current_api('cosyvoice-existing', {
            'name': 'Existing cloned voice',
            'provider': 'cosyvoice',
        })
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-dashscope-core',
            'assistApi': provider,
            config_field: 'sk-assist-dedicated',
        })
        assert config_manager.get_core_config()['AUDIO_API_KEY'] == 'sk-dashscope-core'
        assert 'cosyvoice-existing' in config_manager.get_voices_for_current_api(for_listing=True)

    @pytest.mark.unit
    @pytest.mark.parametrize('provider', _ASSIST_ONLY_PROVIDERS)
    def test_registered_voice_lands_in_listed_bucket(self, config_manager, provider):
        """POST /voices must save into the bucket that listing and validation read."""
        config_field = _PROVIDER_CATALOG['api_key_registry'][provider]['config_field']
        _write_core_config(config_manager, {
            'coreApi': 'openai',
            'coreApiKey': 'sk-openai-core',
            'assistApi': provider,
            config_field: 'sk-assist-dedicated',
        })
        config_manager.save_voice_for_current_api('cosyvoice-registered', {
            'name': 'Registered voice',
            'provider': 'cosyvoice',
        })
        assert 'cosyvoice-registered' in config_manager.get_voices_for_current_api()
        assert config_manager.delete_voice_for_current_api('cosyvoice-registered')

    @pytest.mark.unit
    def test_core_capable_assist_still_falls_back(self, config_manager):
        """The same vendor on both sides keeps sharing the single core key."""
        _write_core_config(config_manager, {
            'coreApi': 'openai',
            'coreApiKey': 'sk-openai-core',
            'assistApi': 'openai',
        })
        cfg = config_manager.get_core_config()
        assert cfg['ASSIST_API_KEY_OPENAI'] == 'sk-openai-core'
        assert cfg['OPENROUTER_API_KEY'] == 'sk-openai-core'
        assert cfg['AUDIO_API_KEY'] == 'sk-openai-core'


# ---------------------------------------------------------------------------
# 2. Custom API toggle isolation
# ---------------------------------------------------------------------------
class TestCustomApiToggle:

    @pytest.mark.unit
    def test_off_ignores_custom_overrides(self, config_manager):
        """enableCustomApi=false → custom model fields are ignored."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': False,
            'conversationModelUrl': 'https://custom.example.com/v1',
            'conversationModelId': 'custom-model-123',
            'conversationModelApiKey': 'sk-custom-conv',
        })
        cfg = config_manager.get_core_config()

        # Should still use the assist profile's default, not the custom values
        assert cfg.get('CONVERSATION_MODEL_URL') is None or \
               cfg.get('CONVERSATION_MODEL_URL') != 'https://custom.example.com/v1', \
               'Custom URL should not be applied when enableCustomApi=false'

    @pytest.mark.unit
    def test_on_applies_custom_overrides(self, config_manager):
        """enableCustomApi=true → custom model fields override defaults."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'conversationModelUrl': 'https://custom.example.com/v1',
            'conversationModelId': 'custom-model-123',
            'conversationModelApiKey': 'sk-custom-conv',
        })
        cfg = config_manager.get_core_config()

        assert cfg['CONVERSATION_MODEL_URL'] == 'https://custom.example.com/v1'
        assert cfg['CONVERSATION_MODEL'] == 'custom-model-123'
        assert cfg['CONVERSATION_MODEL_API_KEY'] == 'sk-custom-conv'

    @pytest.mark.unit
    def test_on_applies_all_model_types(self, config_manager):
        """enableCustomApi=true → all custom model types can be overridden."""
        model_types = [
            ('conversation', 'CONVERSATION_MODEL'),
            ('summary', 'MEMORY_MODEL'),
            ('gameMain', 'GAME_MAIN_MODEL'),
            ('gameSummary', 'GAME_SUMMARY_MODEL'),
            ('emotion', 'RECOGNITION_MODEL'),
            ('decision', 'DECISION_MODEL'),
            ('vision', 'VISION_MODEL'),
            ('agent', 'AGENT_MODEL'),
            ('omni', 'REALTIME_MODEL'),
            ('tts', 'TTS_MODEL'),
        ]
        payload = {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'gameMainModelProvider': 'custom',
            'gameSummaryModelProvider': 'custom',
        }
        for camel_prefix, _ in model_types:
            payload[f'{camel_prefix}ModelUrl'] = f'https://{camel_prefix}.test/v1'
            payload[f'{camel_prefix}ModelId'] = f'{camel_prefix}-test-model'
            payload[f'{camel_prefix}ModelApiKey'] = f'sk-{camel_prefix}'

        _write_core_config(config_manager, payload)
        cfg = config_manager.get_core_config()

        for camel_prefix, upper_model in model_types:
            upper_url = upper_model.replace('_MODEL', '_MODEL_URL')
            upper_key = upper_model.replace('_MODEL', '_MODEL_API_KEY')
            assert cfg[upper_model] == f'{camel_prefix}-test-model', \
                f'{upper_model} not applied'
            assert cfg[upper_url] == f'https://{camel_prefix}.test/v1', \
                f'{upper_url} not applied'
            assert cfg[upper_key] == f'sk-{camel_prefix}', \
                f'{upper_key} not applied'

    @pytest.mark.unit
    def test_game_models_follow_conversation_and_summary_by_default(self, config_manager):
        """Mini-game model slots default to the main text and summary model configs."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-test',
            'enableCustomApi': True,
            'conversationModelProvider': 'custom',
            'conversationModelUrl': 'https://conversation.custom.test/v1',
            'conversationModelId': 'conversation-custom-model',
            'conversationModelApiKey': 'sk-conversation-custom',
            'memoryModelProvider': 'custom',
            'memoryModelUrl': 'https://summary.custom.test/v1',
            'memoryModelId': 'summary-custom-model',
            'memoryModelApiKey': 'sk-summary-custom',
            'gameMainModelProvider': 'follow_conversation',
            'gameSummaryModelProvider': 'follow_memory',
        })

        game_main = config_manager.get_model_api_config('game_main')
        game_summary = config_manager.get_model_api_config('game_summary')

        assert game_main['model'] == 'conversation-custom-model'
        assert game_main['base_url'] == 'https://conversation.custom.test/v1'
        assert game_main['api_key'] == 'sk-conversation-custom'
        assert game_summary['model'] == 'summary-custom-model'
        assert game_summary['base_url'] == 'https://summary.custom.test/v1'
        assert game_summary['api_key'] == 'sk-summary-custom'

    @pytest.mark.unit
    def test_game_main_explicit_custom_override(self, config_manager):
        """Mini-game main model can be overridden independently when custom API is enabled."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'gameMainModelProvider': 'custom',
            'gameMainModelUrl': 'https://game-main.custom.test/v1',
            'gameMainModelId': 'game-main-custom-model',
            'gameMainModelApiKey': 'sk-game-main-custom',
        })

        result = config_manager.get_model_api_config('game_main')

        assert result['is_custom'] is True
        assert result['model'] == 'game-main-custom-model'
        assert result['base_url'] == 'https://game-main.custom.test/v1'
        assert result['api_key'] == 'sk-game-main-custom'

    @pytest.mark.unit
    def test_game_summary_explicit_custom_override(self, config_manager):
        """Mini-game summary model can be overridden independently when custom API is enabled."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'gameSummaryModelProvider': 'custom',
            'gameSummaryModelUrl': 'https://game-summary.custom.test/v1',
            'gameSummaryModelId': 'game-summary-custom-model',
            'gameSummaryModelApiKey': 'sk-game-summary-custom',
        })

        result = config_manager.get_model_api_config('game_summary')

        assert result['is_custom'] is True
        assert result['model'] == 'game-summary-custom-model'
        assert result['base_url'] == 'https://game-summary.custom.test/v1'
        assert result['api_key'] == 'sk-game-summary-custom'

    @pytest.mark.unit
    def test_game_follow_conversation_and_summary_preserve_empty_api_keys(self, config_manager):
        """Mini-game followers preserve legitimate no-auth keys from followed custom slots."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-test',
            'enableCustomApi': True,
            'conversationModelProvider': 'custom',
            'conversationModelUrl': 'http://localhost:8080/v1',
            'conversationModelId': 'local-conversation-model',
            'conversationModelApiKey': '',
            'memoryModelProvider': 'custom',
            'memoryModelUrl': 'http://localhost:8081/v1',
            'memoryModelId': 'local-summary-model',
            'memoryModelApiKey': '',
            'gameMainModelProvider': 'follow_conversation',
            'gameSummaryModelProvider': 'follow_memory',
        })

        cfg = config_manager.get_core_config()
        game_main = config_manager.get_model_api_config('game_main')
        game_summary = config_manager.get_model_api_config('game_summary')

        assert cfg['GAME_MAIN_MODEL_API_KEY'] == ''
        assert cfg['GAME_SUMMARY_MODEL_API_KEY'] == ''
        assert game_main['api_key'] == ''
        assert game_summary['api_key'] == ''

    @pytest.mark.unit
    def test_game_follow_assist_derives_model_id_from_assist_profile(self, config_manager):
        """Mini-game follow-assist slots keep model/url/key from the same assist provider."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'gemini',
            'assistApiKeyGemini': 'sk-gemini',
            'enableCustomApi': True,
            'gameMainModelProvider': 'follow_assist',
            'gameMainModelId': 'stale-game-main-model',
            'gameSummaryModelProvider': 'follow_assist',
            'gameSummaryModelId': 'stale-game-summary-model',
        })

        game_main = config_manager.get_model_api_config('game_main')
        game_summary = config_manager.get_model_api_config('game_summary')
        core_config = config_manager.get_core_config()

        assert game_main['model'] == core_config['CONVERSATION_MODEL']
        assert game_main['base_url'] == core_config['OPENROUTER_URL']
        assert game_main['api_key'] == 'sk-gemini'
        assert game_summary['model'] == core_config['MEMORY_MODEL']
        assert game_summary['base_url'] == core_config['OPENROUTER_URL']
        assert game_summary['api_key'] == 'sk-gemini'

    @pytest.mark.unit
    def test_game_follow_core_derives_model_id_from_core_profile(self, config_manager):
        """Mini-game follow-core slots keep model/url/key from the same core provider."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-openai',
            'coreApi': 'openai',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'gameMainModelProvider': 'follow_core',
            'gameMainModelId': 'stale-game-main-model',
            'gameSummaryModelProvider': 'follow_core',
            'gameSummaryModelId': 'stale-game-summary-model',
        })

        game_main = config_manager.get_model_api_config('game_main')
        game_summary = config_manager.get_model_api_config('game_summary')
        from utils.api_config_loader import get_assist_api_profiles
        openai_profile = get_assist_api_profiles()['openai']

        assert game_main['model'] == openai_profile['CONVERSATION_MODEL']
        assert game_main['base_url'] == openai_profile['OPENROUTER_URL']
        assert game_main['api_key'] == 'sk-core-openai'
        assert game_summary['model'] == openai_profile['MEMORY_MODEL']
        assert game_summary['base_url'] == openai_profile['OPENROUTER_URL']
        assert game_summary['api_key'] == 'sk-core-openai'

    @pytest.mark.unit
    def test_custom_api_key_empty_string_valid(self, config_manager):
        """Empty string is a legal API key for local providers (no auth needed)."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'conversationModelUrl': 'http://localhost:8080/v1',
            'conversationModelId': 'local-llm',
            'conversationModelApiKey': '',
        })
        cfg = config_manager.get_core_config()

        # Empty string should be preserved, NOT fall back to core/assist key
        assert cfg['CONVERSATION_MODEL_API_KEY'] == '', \
            'Empty API key should be preserved for local providers'


# ---------------------------------------------------------------------------
# 3. Independent Assist / Core selection.
# ---------------------------------------------------------------------------
class TestAssistFollowsCore:

    @pytest.mark.unit
    def test_free_core_defaults_assist_to_free_when_empty(self, config_manager):
        """coreApi=free + assistApi='' → fall back to free for the empty value (preserving the one-step free experience)."""
        _write_core_config(config_manager, {
            'coreApiKey': 'free-access',
            'coreApi': 'free',
            'assistApi': '',
        })
        cfg = config_manager.get_core_config()

        assert cfg['assistApi'] == 'free'
        assert cfg.get('CORE_API_TYPE') == 'free'

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_get_core_config_api_defaults_empty_assist_to_free_for_free_core(self, monkeypatch):
        """When the API management page reads legacy config, core=free + assistApi='' should backfill assist=free."""
        from main_routers.config_router import core_config as config_router

        async def fake_read_json_async(_path):
            return {
                'coreApiKey': 'free-access',
                'coreApi': 'free',
                'assistApi': '',
            }

        class FakeConfigManager:
            def get_runtime_config_path(self, _filename):
                return 'core_config.json'

        monkeypatch.setattr(config_router, 'read_json_async', fake_read_json_async)
        # NOTE: get_core_config_api uses a function-local ``from utils.config_manager
        # import get_config_manager``; module-level patches never affected it (historically a
        # no-op; the read_json_async patch above intercepts real-path reads). After package splitting,
        # core_config has no module-level get_config_manager, so remove this dead patch.

        response = await config_router.get_core_config_api()

        assert response['success'] is True
        assert response['coreApi'] == 'free'
        assert response['assistApi'] == 'free'
        assert response['assistApiKeyQwen'] == ''

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_get_core_config_api_returns_kimi_code_key_placeholder(self, monkeypatch):
        """GET reports that the Kimi Code key is configured without exposing it."""
        from main_routers.config_router import core_config as config_router

        async def fake_read_json_async(_path):
            return {
                'coreApiKey': 'sk-core',
                'coreApi': 'qwen',
                'assistApi': 'kimi_code',
                'assistApiKeyKimiCode': 'sk-kimi-code-stored',
            }

        class FakeConfigManager:
            def get_runtime_config_path(self, _filename):
                return 'core_config.json'

        monkeypatch.setattr(config_router, 'read_json_async', fake_read_json_async)
        # NOTE: get_core_config_api uses a function-local ``from utils.config_manager
        # import get_config_manager``; module-level patches never affected it (historically a
        # no-op; the read_json_async patch above intercepts real-path reads). After package splitting,
        # core_config has no module-level get_config_manager, so remove this dead patch.

        response = await config_router.get_core_config_api()

        assert response['success'] is True
        assert response['assistApi'] == 'kimi_code'
        assert (
            response['assistApiKeyKimiCode']
            == config_router.CORE_CONFIG_SECRET_SENTINEL
        )

    @pytest.mark.unit
    def test_free_core_defaults_assist_to_free_when_key_missing(self, config_manager):
        """Legacy file with only coreApi=free and no saved assistApi: assist follows free.

        The template default assistApi='qwen' swallows the "key missing" signal
        during merge; without the special case, assist lands on qwen with no
        API key (voice works, but text/memory etc. all fail auth).
        """
        _write_core_config(config_manager, {
            'coreApi': 'free',
        })
        cfg = config_manager.get_core_config()

        assert cfg['assistApi'] == 'free'
        assert cfg.get('CORE_API_TYPE') == 'free'

    @pytest.mark.unit
    def test_non_free_core_keeps_template_assist_when_key_missing(self, config_manager):
        """coreApi=qwen with assistApi key missing keeps template default qwen."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
        })
        cfg = config_manager.get_core_config()

        assert cfg['assistApi'] == 'qwen'

    @pytest.mark.unit
    def test_free_core_honors_explicit_assist(self, config_manager):
        """coreApi=free + assistApi=silicon → preserve explicit selection; agent/text use silicon."""
        _write_core_config(config_manager, {
            'coreApiKey': 'free-access',
            'coreApi': 'free',
            'assistApi': 'silicon',
            'assistApiKeySilicon': 'sk-silicon-test',
        })
        cfg = config_manager.get_core_config()

        assert cfg['assistApi'] == 'silicon', \
            'core=free 不应强制覆盖用户显式选择的 assist'
        assert cfg['OPENROUTER_URL'] == 'https://api.siliconflow.cn/v1'
        # core=free means free voice (is_free_voice dimension, CORE_API_TYPE=='free'), independent of assist selection.
        assert cfg.get('CORE_API_TYPE') == 'free'

    @pytest.mark.unit
    def test_non_free_core_allows_independent_assist(self, config_manager):
        """coreApi=qwen + assistApi=silicon → both independent."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'silicon',
            'assistApiKeySilicon': 'sk-silicon-test',
        })
        cfg = config_manager.get_core_config()

        assert cfg['assistApi'] == 'silicon'
        assert cfg['OPENROUTER_URL'] == 'https://api.siliconflow.cn/v1'


# ---------------------------------------------------------------------------
# 3b. Default fallback: keep historical qwen default when coreApi is empty/missing.
# ---------------------------------------------------------------------------
class TestEmptyCoreApiFallsBackToDefaultQwen:

    @pytest.mark.unit
    def test_empty_core_api_falls_back_to_qwen(self, config_manager):
        """coreApi/assistApi='' → fall back to default qwen."""
        _write_core_config(config_manager, {
            'coreApiKey': 'free-access',
            'coreApi': '',
            'assistApi': '',
        })
        cfg = config_manager.get_core_config()

        assert cfg['CORE_API_TYPE'] == 'qwen'
        assert cfg['assistApi'] == 'qwen'
        assert 'dashscope.aliyuncs.com' in (cfg.get('CORE_URL') or '')

    @pytest.mark.unit
    def test_missing_core_api_keys_fall_back_to_qwen(self, config_manager):
        """Missing coreApi/assistApi fields in core_config.json → fall back to qwen."""
        _write_core_config(config_manager, {'coreApiKey': 'free-access'})
        cfg = config_manager.get_core_config()

        assert cfg['CORE_API_TYPE'] == 'qwen'
        assert cfg['assistApi'] == 'qwen'
        assert 'dashscope.aliyuncs.com' in (cfg.get('CORE_URL') or '')

    @pytest.mark.unit
    def test_explicit_paid_provider_still_honored(self, config_manager):
        """Respect the user's explicit qwen selection."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-real-qwen',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        })
        cfg = config_manager.get_core_config()

        assert cfg['CORE_API_TYPE'] == 'qwen'
        assert 'dashscope.aliyuncs.com' in (cfg.get('CORE_URL') or '')


# ---------------------------------------------------------------------------
# 4. MiniMax key: no fallback to CORE_API_KEY
# ---------------------------------------------------------------------------
class TestMinimaxKeyIsolation:

    @pytest.mark.unit
    def test_minimax_empty_stays_empty(self, config_manager):
        """MiniMax keys should NOT fall back to CORE_API_KEY when empty."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master-key',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            # minimax keys intentionally omitted
        })
        cfg = config_manager.get_core_config()

        assert cfg['ASSIST_API_KEY_MINIMAX'] == ''
        assert cfg['ASSIST_API_KEY_MINIMAX_INTL'] == ''

    @pytest.mark.unit
    def test_minimax_explicit_key_preserved(self, config_manager):
        """Explicitly set MiniMax keys are preserved."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyMinimax': 'eyJ-minimax-cn-key',
            'assistApiKeyMinimaxIntl': 'eyJ-minimax-intl-key',
        })
        cfg = config_manager.get_core_config()

        assert cfg['ASSIST_API_KEY_MINIMAX'] == 'eyJ-minimax-cn-key'
        assert cfg['ASSIST_API_KEY_MINIMAX_INTL'] == 'eyJ-minimax-intl-key'


# ---------------------------------------------------------------------------
# 5. Provider exclusion: core vs assist separation
# ---------------------------------------------------------------------------
class TestProviderExclusion:

    @pytest.mark.unit
    def test_core_only_has_realtime_providers(self):
        """core_api_providers should only contain providers with WebSocket URLs."""
        from utils.api_config_loader import get_core_api_profiles
        core_profiles = get_core_api_profiles()

        # grok joined core as a realtime voice provider (Grok Voice, wss
        # endpoint) in PR #1306 — it has a core_url, so it belongs here.
        expected_core = {'free', 'qwen', 'qwen_intl', 'openai', 'step', 'gemini', 'glm', 'grok'}
        actual_core = set(core_profiles.keys())

        assert actual_core == expected_core, (
            f'Core providers mismatch: expected {expected_core}, got {actual_core}'
        )

    @pytest.mark.unit
    def test_assist_includes_text_only_providers(self):
        """assist_api_providers should include text-only providers like minimax, deepseek."""
        from utils.api_config_loader import get_assist_api_profiles
        assist_profiles = get_assist_api_profiles()

        text_only = {'deepseek', 'doubao', 'minimax', 'minimax_intl', 'kimi', 'grok'}
        for provider in text_only:
            assert provider in assist_profiles, (
                f'{provider} should be in assist_api_providers'
            )

    @pytest.mark.unit
    def test_text_only_providers_not_in_core(self):
        """Providers without realtime endpoints must NOT appear in core."""
        from utils.api_config_loader import get_core_api_profiles
        core_profiles = get_core_api_profiles()

        # grok has a realtime voice endpoint (Grok Voice, PR #1306) so it is
        # intentionally also a core provider — only truly text-only providers
        # are listed here.
        must_not_be_core = [
            'deepseek', 'doubao', 'minimax', 'minimax_intl',
            'kimi', 'silicon',
        ]
        for provider in must_not_be_core:
            assert provider not in core_profiles, (
                f'{provider} should NOT be in core_api_providers'
            )

    @pytest.mark.unit
    def test_api_key_registry_covers_all_assist_providers(self):
        """API-key providers have registry entries; OAuth providers store tokens separately."""
        from utils.api_config_loader import get_config
        data = get_config()

        assist_keys = {key for key, profile in data.get('assist_api_providers', {}).items()
                       if key != 'free' and profile.get('auth_type') != 'oauth'}
        registry_keys = set(data.get('api_key_registry', {}).keys())

        missing = assist_keys - registry_keys
        assert not missing, (
            f'Assist providers missing from api_key_registry: {missing}'
        )

    @pytest.mark.unit
    def test_restricted_providers(self):
        """Mark region-restricted providers restricted; do not mark providers displayed by default."""
        from utils.api_config_loader import get_config
        data = get_config()
        registry = data.get('api_key_registry', {})

        expected_restricted = {
            'openai',
            'gemini',
            'grok',
            'claude',
            'openrouter',
            'orcarouter',
            'requesty',
            'opper',
            'atlascloud',
            'standardcompute',
            'cheaperinference',
            'martllm',
            'worldrouter',
            'nodecode',
            'hopscotch',
            'quicksilverpro',
            'elevenlabs',
            'qwen_intl',
            'minimax_intl',
        }
        for pk, entry in registry.items():
            if pk in expected_restricted:
                assert entry.get('restricted') is True, \
                    f'{pk} should be restricted'
            else:
                assert entry.get('restricted') is not True, \
                    f'{pk} should NOT be restricted'


# ---------------------------------------------------------------------------
# 6. Hot-reload: config changes take effect after reload
# ---------------------------------------------------------------------------
class TestHotReload:

    @pytest.mark.unit
    def test_config_change_reflected_after_reload(self, config_manager):
        """Write config A → read → write config B → read → values change."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-old',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        })
        cfg_old = config_manager.get_core_config()
        assert cfg_old['CORE_API_KEY'] == 'sk-old'

        _write_core_config(config_manager, {
            'coreApiKey': 'sk-new',
            'coreApi': 'openai',
            'assistApi': 'openai',
            'assistApiKeyOpenai': 'sk-openai-new',
        })
        cfg_new = config_manager.get_core_config()

        assert cfg_new['CORE_API_KEY'] == 'sk-new'
        assert cfg_new['CORE_API_TYPE'] == 'openai'
        assert cfg_new['CORE_URL'] == 'wss://api.openai.com/v1/realtime'
        assert cfg_new['ASSIST_API_KEY_OPENAI'] == 'sk-openai-new'

    @pytest.mark.unit
    def test_switch_assist_provider_changes_models(self, config_manager):
        """Switching assistApi changes all model defaults."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'glm',
            'assistApiKeyGlm': 'sk-glm-test',
        })
        cfg = config_manager.get_core_config()

        assert 'glm' in cfg['CONVERSATION_MODEL'].lower(), \
            f'CONVERSATION_MODEL should be a GLM model, got {cfg["CONVERSATION_MODEL"]}'
        assert cfg['OPENROUTER_URL'] == 'https://open.bigmodel.cn/api/paas/v4'


# ---------------------------------------------------------------------------
# 7. get_model_api_config fallback chains
# ---------------------------------------------------------------------------
class TestGetModelApiConfig:

    @pytest.mark.unit
    def test_custom_off_returns_assist_fallback(self, config_manager):
        """enableCustomApi=false → get_model_api_config('memory') returns assist profile."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-test',
            'enableCustomApi': False,
        })
        result = config_manager.get_model_api_config('memory')

        assert result['is_custom'] is False
        assert result['api_key'] == 'sk-qwen-test'
        assert 'dashscope' in result['base_url']

    @pytest.mark.unit
    def test_custom_on_with_complete_config_returns_custom(self, config_manager):
        """enableCustomApi=true + complete custom config → is_custom=True."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'memoryModelUrl': 'https://custom-summary.test/v1',
            'memoryModelId': 'custom-summary-v2',
            'memoryModelApiKey': 'sk-custom-summary',
        })
        result = config_manager.get_model_api_config('memory')

        assert result['is_custom'] is True
        assert result['model'] == 'custom-summary-v2'
        assert result['base_url'] == 'https://custom-summary.test/v1'
        assert result['api_key'] == 'sk-custom-summary'

    @pytest.mark.unit
    def test_realtime_fallback_to_core(self, config_manager):
        """Realtime model falls back to core API, not assist."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-realtime',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': False,
        })
        result = config_manager.get_model_api_config('realtime')

        assert result['is_custom'] is False
        assert result['api_key'] == 'sk-core-realtime'
        assert 'wss://' in result['base_url']

    @pytest.mark.unit
    def test_tts_custom_prefers_qwen_for_cosyvoice(self, config_manager):
        """tts_custom falls back to qwen key (for CosyVoice) before generic assist."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'step',
            'assistApi': 'step',
            'assistApiKeyQwen': 'sk-qwen-for-cosyvoice',
            'assistApiKeyStep': 'sk-step-assist',
            'enableCustomApi': False,
        })
        result = config_manager.get_model_api_config('tts_custom')

        assert result['api_key'] == 'sk-qwen-for-cosyvoice', \
            'tts_custom should prefer qwen key for CosyVoice'

    @pytest.mark.unit
    def test_tts_custom_prefers_active_qwen_intl_for_cosyvoice(self, config_manager):
        """When the current assist API is qwen_intl, CosyVoice should use the international key and URL."""
        us_url = 'https://dashscope-us.aliyuncs.com/compatible-mode/v1'
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen_intl',
            'assistApi': 'qwen_intl',
            'assistApiKeyQwen': 'sk-qwen-cn',
            'assistApiKeyQwenIntl': 'sk-qwen-intl',
            'resolvedProviderUrls': {
                'assist:qwen_intl': us_url,
            },
            'enableCustomApi': False,
        })
        result = config_manager.get_model_api_config('tts_custom')

        assert result['api_key'] == 'sk-qwen-intl'
        assert result['base_url'] == us_url

    @pytest.mark.unit
    def test_agent_resolves_custom_when_toggle_on(self, config_manager):
        """Agent model resolves custom config when enableCustomApi=true."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'agentModelUrl': 'https://agent.custom.test/v1',
            'agentModelId': 'agent-custom-model',
            'agentModelApiKey': 'sk-agent-custom',
        })
        result = config_manager.get_model_api_config('agent')

        assert result['is_custom'] is True
        assert result['model'] == 'agent-custom-model'
        assert result['api_key'] == 'sk-agent-custom'

    @pytest.mark.unit
    def test_agent_uses_dedicated_fields_but_not_custom_when_toggle_off(self, config_manager):
        """Agent always uses AGENT_MODEL_URL even when enableCustomApi=false,
        but is_custom must be False."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-key',
            'enableCustomApi': False,
        })
        result = config_manager.get_model_api_config('agent')

        assert result['is_custom'] is False, \
            'Agent is_custom should be False when enableCustomApi=false'
        # Agent should still use its dedicated fields, not generic OPENROUTER_URL
        assert result['model'] != '', 'Agent model should be populated'
        assert result['base_url'] != '', 'Agent URL should be populated'
        assert result['base_url'] == 'https://dashscope.aliyuncs.com/compatible-mode/v1'


# ---------------------------------------------------------------------------
# 7b. Agent URL normalization: temporary no-op
# ---------------------------------------------------------------------------
class TestAgentUrlRegionRouting:

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ('non_mainland', 'url_in', 'expected'),
        [
            # Temporarily unchanged: free-agent-model uses the configured domestic lanlan.tech text endpoint.
            (True, 'https://www.lanlan.tech/text/v1', 'https://www.lanlan.tech/text/v1'),
            (False, 'https://www.lanlan.tech/text/v1', 'https://www.lanlan.tech/text/v1'),
            (None, 'https://www.lanlan.tech/text/v1', 'https://www.lanlan.tech/text/v1'),
            (False, 'https://www.lanlan.app/text/v1', 'https://www.lanlan.app/text/v1'),
            (True, 'https://www.lanlan.app/text/v1', 'https://www.lanlan.app/text/v1'),
            (True, 'https://lanlan.tech/text/v1', 'https://lanlan.tech/text/v1'),
            (False, 'https://lanlan.tech/text/v1', 'https://lanlan.tech/text/v1'),
        ],
    )
    def test_normalize_agent_url_by_region(self, config_manager, non_mainland, url_in, expected):
        config_manager._check_non_mainland = lambda: non_mainland
        assert config_manager._normalize_agent_url(url_in) == expected

    @pytest.mark.unit
    @pytest.mark.parametrize('non_mainland', [True, False, None])
    def test_normalize_agent_url_custom_url_untouched(self, config_manager, non_mainland):
        """Return custom URLs outside lanlan domains unchanged, regardless of selected route."""
        config_manager._check_non_mainland = lambda: non_mainland
        custom = 'https://api.openai.com/v1'
        assert config_manager._normalize_agent_url(custom) == custom

    @pytest.mark.unit
    def test_normalize_agent_url_non_string_passthrough(self, config_manager):
        config_manager._check_non_mainland = lambda: True
        assert config_manager._normalize_agent_url(None) is None


# ---------------------------------------------------------------------------
# 7c. Free API URL region routing: overseas consistently uses www.lanlan.app (including /tts).
# ---------------------------------------------------------------------------
class TestFreeApiUrlRegionRouting:

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ('non_mainland', 'url_in', 'expected'),
        [
            # Overseas: lanlan.tech → lanlan.app; /tts no longer falls back to bare lanlan.app,
            # consistently staying at www.lanlan.app (passing voice through to Gemini).
            (True, 'wss://www.lanlan.tech/tts', 'wss://www.lanlan.app/tts'),
            (True, 'wss://www.lanlan.tech/core', 'wss://www.lanlan.app/core'),
            (True, 'https://www.lanlan.tech/text/v1', 'https://www.lanlan.app/text/v1'),
            # Domestic: preserve unchanged.
            (False, 'wss://www.lanlan.tech/tts', 'wss://www.lanlan.tech/tts'),
            # Custom URLs outside lanlan.tech are unaffected.
            (True, 'wss://api.stepfun.com/v1/realtime/audio', 'wss://api.stepfun.com/v1/realtime/audio'),
        ],
    )
    def test_adjust_free_api_url_keeps_tts_on_www_lanlan_app(
        self, config_manager, non_mainland, url_in, expected,
    ):
        config_manager._check_non_mainland = lambda: non_mainland
        assert config_manager._adjust_free_api_url(url_in, True) == expected


# ---------------------------------------------------------------------------
# 8. MiniMax / Qwen voice clone key resolution
# ---------------------------------------------------------------------------
class TestVoiceCloneKeyResolution:

    @pytest.mark.unit
    def test_minimax_tts_key_from_keybook(self, config_manager):
        """get_tts_api_key('minimax') reads from ASSIST_API_KEY_MINIMAX."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyMinimax': 'eyJ-minimax-tts-key',
        })
        key = config_manager.get_tts_api_key('minimax')
        assert key == 'eyJ-minimax-tts-key'

    @pytest.mark.unit
    def test_minimax_intl_tts_key_from_keybook(self, config_manager):
        """get_tts_api_key('minimax_intl') reads from ASSIST_API_KEY_MINIMAX_INTL."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyMinimaxIntl': 'eyJ-minimax-intl-tts-key',
        })
        key = config_manager.get_tts_api_key('minimax_intl')
        assert key == 'eyJ-minimax-intl-tts-key'

    @pytest.mark.unit
    def test_minimax_tts_key_empty_returns_none(self, config_manager):
        """No minimax key configured → get_tts_api_key returns None."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-should-not-leak',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            # minimax keys intentionally omitted
        })
        key = config_manager.get_tts_api_key('minimax')
        # Should be None (not CORE_API_KEY!)
        assert key is None, \
            'MiniMax TTS key should be None when not configured, not fall back to core key'

    @pytest.mark.unit
    def test_mimo_tts_key_from_keybook(self, config_manager):
        """get_tts_api_key('mimo') reads from ASSIST_API_KEY_MIMO."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'assistApiKeyMimo': 'sk-mimo-tts-key',
        })
        key = config_manager.get_tts_api_key('mimo')
        assert key == 'sk-mimo-tts-key'

    @pytest.mark.unit
    def test_mimo_tts_key_uses_token_plan_key_when_enabled(self, config_manager):
        """MiMo Token Plan locks normal MiMo key and routes TTS key lookup to tp key."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'assistApiKeyMimo': 'sk-regular-mimo',
            'useMimoTokenPlan': True,
            'assistApiKeyMimoTokenPlan': 'tp-mimo-token-plan',
        })
        key = config_manager.get_tts_api_key('mimo')
        assert key == 'tp-mimo-token-plan'

    @pytest.mark.unit
    def test_mimo_tts_key_empty_returns_none(self, config_manager):
        """No MiMo key configured → get_tts_api_key returns None."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-should-not-leak',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        })
        key = config_manager.get_tts_api_key('mimo')
        assert key is None

    @pytest.mark.unit
    def test_mimo_tts_key_does_not_fallback_when_selected(self, config_manager):
        """Selected MiMo assist API still requires an explicit MiMo key."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core-master',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
        })
        key = config_manager.get_tts_api_key('mimo')
        assert key is None

    @pytest.mark.unit
    def test_doubao_tts_key_falls_back_to_doubao_keybook(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': '',
            'assistApiKeyDoubaoTts': 'ark-doubao-speech-key',
            'assistApiKeyDoubao': 'chat-doubao-key',
        })
        key = config_manager.get_tts_api_key('doubao_tts')
        assert key == 'ark-doubao-speech-key'

    @pytest.mark.unit
    def test_doubao_tts_key_does_not_fallback_to_doubao_chat_key(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': '',
            'assistApiKeyDoubaoTts': '',
            'assistApiKeyDoubao': 'legacy-doubao-key',
        })
        key = config_manager.get_tts_api_key('doubao_tts')
        assert key is None

    @pytest.mark.unit
    def test_doubao_tts_key_ignores_shared_key_from_other_tts_provider(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'ttsModelProvider': 'vllm_omni',
            'ttsModelApiKey': 'sk-vllm-should-not-leak',
            'assistApiKeyDoubaoTts': 'ark-doubao-speech-key',
        })
        key = config_manager.get_tts_api_key('doubao_tts')
        assert key == 'ark-doubao-speech-key'

    @pytest.mark.unit
    def test_doubao_tts_key_skips_masked_shared_key(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'mimo',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': 'sk-********************************',
            'assistApiKeyDoubaoTts': 'ark-doubao-speech-key',
        })
        key = config_manager.get_tts_api_key('doubao_tts')
        assert key == 'ark-doubao-speech-key'

    @pytest.mark.unit
    def test_qwen_token_plan_key_prefers_selected_slot_then_keybook(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-bailian',
            'ttsModelProvider': 'qwen_token_plan',
            'ttsModelApiKey': 'sk-sp-slot',
            'assistApiKeyQwenTokenPlan': 'sk-sp-book',
        })
        assert config_manager.get_tts_api_key('qwen_token_plan') == 'sk-sp-slot'

    @pytest.mark.unit
    def test_qwen_token_plan_key_ignores_foreign_slot_and_never_borrows_qwen_key(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-bailian',
            'ttsModelProvider': 'custom',
            'ttsModelApiKey': 'sk-openai-should-not-leak',
            'assistApiKeyQwenTokenPlan': '',
        })
        assert config_manager.get_tts_api_key('qwen_token_plan') is None
        _write_core_config(config_manager, {
            'ttsModelProvider': 'custom',
            'ttsModelApiKey': 'sk-openai-should-not-leak',
            'assistApiKeyQwenTokenPlan': 'sk-sp-book',
        })
        assert config_manager.get_tts_api_key('qwen_token_plan') == 'sk-sp-book'

    @pytest.mark.unit
    def test_cosyvoice_tts_key_from_custom_config(self, config_manager):
        """get_tts_api_key('cosyvoice') reads from tts_custom model config."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-cosyvoice',
            'enableCustomApi': True,
            'ttsModelUrl': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'ttsModelId': 'cosyvoice-v2',
            'ttsModelApiKey': 'sk-tts-custom-key',
        })
        key = config_manager.get_tts_api_key('cosyvoice')
        assert key == 'sk-tts-custom-key'

    @pytest.mark.unit
    def test_cosyvoice_clone_runtime_stays_domestic_when_active_intl(self, config_manager):
        """Explicit domestic Alibaba voice cloning must not follow the current international assist API."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen_intl',
            'assistApi': 'qwen_intl',
            'assistApiKeyQwen': 'sk-qwen-cn',
            'assistApiKeyQwenIntl': 'sk-qwen-intl',
            'enableCustomApi': False,
        })
        runtime = config_manager.get_cosyvoice_clone_runtime('cosyvoice')

        assert runtime['api_key'] == 'sk-qwen-cn'
        assert runtime['provider'] == 'cosyvoice'
        assert 'dashscope.aliyuncs.com' in runtime['base_url']
        assert 'dashscope-intl' not in runtime['base_url']

    @pytest.mark.unit
    def test_cosyvoice_intl_clone_runtime_uses_saved_region_url(self, config_manager):
        """Explicit international Alibaba voice cloning uses the international key and successfully tested regional URL."""
        us_url = 'https://dashscope-us.aliyuncs.com/compatible-mode/v1'
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-cn',
            'assistApiKeyQwenIntl': 'sk-qwen-intl',
            'resolvedProviderUrls': {
                'assist:qwen_intl': us_url,
            },
            'enableCustomApi': False,
        })
        runtime = config_manager.get_cosyvoice_clone_runtime('cosyvoice_intl')

        assert runtime['api_key'] == 'sk-qwen-intl'
        assert runtime['base_url'] == us_url
        assert runtime['storage_key'].startswith('__COSYVOICE_INTL__')

    @pytest.mark.unit
    def test_cosyvoice_intl_md5_dedupe_checks_legacy_raw_key_bucket(self, config_manager):
        """International MD5 deduplication must support legacy raw API Key partitions."""
        intl_key = 'sk-qwen-intl-legacy'
        audio_md5 = 'md5-legacy-audio'
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-cn',
            'assistApiKeyQwenIntl': intl_key,
            'enableCustomApi': False,
        })
        runtime = config_manager.get_cosyvoice_clone_runtime('cosyvoice_intl')
        config_manager.save_voice_for_api_key(intl_key, 'voice-old-intl', {
            'voice_id': 'voice-old-intl',
            'provider': 'cosyvoice_intl',
            'audio_md5': audio_md5,
            'ref_language': 'en',
        })

        assert runtime['storage_key'] != intl_key
        assert config_manager.find_voice_by_audio_md5(runtime['storage_key'], audio_md5, 'en') is None
        existing = config_manager.find_cosyvoice_voice_by_audio_md5('cosyvoice_intl', audio_md5, 'en')
        assert existing is not None
        assert existing[0] == 'voice-old-intl'

    @pytest.mark.unit
    async def test_async_voice_save_is_available_through_config_manager_facade(self, config_manager):
        voice_data = {
            'voice_id': 'voice-design-async',
            'provider': 'cosyvoice',
            'source': 'design',
        }

        await config_manager.asave_voice_for_api_key(
            '__VOICE_DESIGN_TEST__',
            'voice-design-async',
            voice_data,
        )

        stored = config_manager.load_voice_storage()
        assert stored['__VOICE_DESIGN_TEST__']['voice-design-async'] == voice_data


# ---------------------------------------------------------------------------
# 11. follow_core / follow_assist must NOT be misclassified as 'local' realtime
# ---------------------------------------------------------------------------
class TestFollowProviderNotLocal:
    """With *ModelProvider=follow_core/follow_assist, the frontend fills readonly fields with the core/assist provider's
    URL/Key and saves them. The backend must ignore these fields as UI hints,
    or get_model_api_config with enableCustomApi=True misclassifies realtime as custom/local,
    sending TTS to dummy_tts_worker ('local不支持原生TTS', local lacks native TTS), losing audio.
    """  # noqa: DOCSTRING_CJK

    @pytest.mark.unit
    def test_realtime_follow_core_does_not_become_local(self, config_manager):
        """omniModelProvider=follow_core + auto-filled omniModelUrl → realtime still uses core API."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-qwen-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-core',
            'enableCustomApi': True,
            # These values are auto-filled by frontend follow_core linkage into readonly fields.
            'omniModelProvider': 'follow_core',
            'omniModelUrl': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
            'omniModelId': '',
            'omniModelApiKey': 'sk-qwen-core',
        })
        rt = config_manager.get_model_api_config('realtime')
        assert rt['api_type'] == 'qwen', \
            f"realtime api_type 应跟随 CORE_API_TYPE='qwen'，实际={rt['api_type']!r}"
        assert rt['is_custom'] is False, \
            "follow_core 不应被当作自定义 API（is_custom 必须为 False）"

    @pytest.mark.unit
    def test_tts_follow_assist_does_not_pollute_url(self, config_manager):
        """ttsModelProvider=follow_assist + auto-filled ttsModelUrl → do not override TTS_MODEL_URL."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-qwen-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-assist',
            'enableCustomApi': True,
            'ttsModelProvider': 'follow_assist',
            'ttsModelUrl': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'ttsModelId': '',
            'ttsModelApiKey': 'sk-qwen-assist',
        })
        cfg = config_manager.get_core_config()
        # Under follow_assist, TTS_MODEL_URL must remain empty (DEFAULT_TTS_MODEL_URL="", and
        # core/assist profiles' field_mapping excludes tts_model_url, leaving no other legitimate source).
        # Any nonempty value means follow_* URL-override skipping was bypassed: a regression.
        assert cfg.get('TTS_MODEL_URL', '') in ('', None), \
            f"follow_assist 时 TTS_MODEL_URL 应为空，实际={cfg.get('TTS_MODEL_URL')!r}"

    @pytest.mark.unit
    def test_non_omni_follow_core_url_not_skipped(self, config_manager):
        """URL skipping must apply only to omni/tts; non-omni models (conversation/summary/
        correction/emotion/vision/agent) use chat completion REST without a 'local' branch,
        so this PR's guard must not affect them or change their follow_core routing
        (see PR #1084 review thread).
        """
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-openai-core',
            'coreApi': 'openai',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-qwen-assist',
            'enableCustomApi': True,
            'conversationModelProvider': 'follow_core',
            'conversationModelUrl': 'https://api.openai.com/v1',  # Frontend auto-fill via linked selection.
            'conversationModelId': '',
            'conversationModelApiKey': 'sk-openai-core',
        })
        cfg = config_manager.get_core_config()
        # conversation is outside the (omni, tts) allowlist, so its URL must be overwritten (preserve existing behavior).
        assert cfg.get('CONVERSATION_MODEL_URL') == 'https://api.openai.com/v1', \
            f"非 omni follow_core 的 URL 不应被本 PR 的 guard 跳过，" \
            f"实际={cfg.get('CONVERSATION_MODEL_URL')!r}"

    @pytest.mark.unit
    def test_explicit_custom_still_takes_effect(self, config_manager):
        """provider=custom (the user actually supplied a custom URL) still uses the custom path."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-assist',
            'enableCustomApi': True,
            'omniModelProvider': 'custom',
            'omniModelUrl': 'wss://my-local-deployment.example/realtime',
            'omniModelId': 'my-local-realtime-model',
            'omniModelApiKey': 'sk-local-key',
        })
        rt = config_manager.get_model_api_config('realtime')
        assert rt['base_url'] == 'wss://my-local-deployment.example/realtime'
        assert rt['model'] == 'my-local-realtime-model'
        assert rt['api_type'] == 'local', \
            "provider=custom 时应保留 'local' api_type 标记（自定义 realtime 部署）"
        assert rt['is_custom'] is True


# ---------------------------------------------------------------------------
# PR #1764 reviews #3403710558 / #3404339374: get_core_config() must pass
# vLLM-Omni TTS raw camelCase keys through to the normalized snapshot, otherwise
# main_logic/core.py routing checks and runtime keys cannot access user-saved fields.
# ---------------------------------------------------------------------------
class TestVllmOmniRawKeyPassthrough:

    @pytest.mark.unit
    def test_ttsModelProvider_passes_through_to_snapshot(self, config_manager):
        """When the user writes ttsModelProvider=vllm_omni in core_config.json,
        the snapshot must carry the same raw key."""
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'http://localhost:8091',
            'ttsModelId': 'Qwen3-TTS',
            'ttsVoiceId': 'Puck',
        })
        cfg = config_manager.get_core_config()
        assert cfg.get('ttsModelProvider') == 'vllm_omni', \
            f"snapshot 应透传 ttsModelProvider=vllm_omni，实际={cfg.get('ttsModelProvider')!r}"
        assert cfg.get('ttsModelUrl') == 'http://localhost:8091', \
            f"snapshot 应透传 ttsModelUrl，实际={cfg.get('ttsModelUrl')!r}"
        assert cfg.get('ttsModelId') == 'Qwen3-TTS', \
            f"snapshot 应透传 ttsModelId，实际={cfg.get('ttsModelId')!r}"
        assert cfg.get('ttsVoiceId') == 'Puck', \
            f"snapshot 应透传 ttsVoiceId=Puck，实际={cfg.get('ttsVoiceId')!r}"

    @pytest.mark.unit
    def test_missing_raw_keys_default_to_empty_string(self, config_manager):
        """Legacy core_config.json files lack vLLM raw TTS keys; the
        snapshot must still expose them with empty-string defaults
        (backward compatibility)."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        })
        cfg = config_manager.get_core_config()
        assert cfg.get('ttsModelProvider') == '', \
            f"缺失时应兜底为空串，实际={cfg.get('ttsModelProvider')!r}"
        assert cfg.get('ttsModelUrl') == '', \
            f"缺失时应兜底为空串，实际={cfg.get('ttsModelUrl')!r}"
        assert cfg.get('ttsModelId') == '', \
            f"缺失时应兜底为空串，实际={cfg.get('ttsModelId')!r}"
        assert cfg.get('ttsVoiceId') == '', \
            f"缺失时应兜底为空串，实际={cfg.get('ttsVoiceId')!r}"
        # Critical: these keys must exist in the dict even with empty-string values,
        # otherwise _is_vllm_omni_tts_enabled's .get() returns None, breaking the .strip() chain.
        assert 'ttsModelProvider' in cfg
        assert 'ttsModelUrl' in cfg
        assert 'ttsModelId' in cfg
        assert 'ttsVoiceId' in cfg

    @pytest.mark.unit
    def test_none_value_in_raw_config_normalized_to_empty_string(self, config_manager):
        """When core_config.json is hand-edited to a null value, the snapshot
        must coerce None to an empty string so downstream .strip() does not
        raise AttributeError."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': None,
            'ttsModelUrl': None,
            'ttsModelId': None,
            'ttsVoiceId': None,
        })
        cfg = config_manager.get_core_config()
        assert cfg.get('ttsModelProvider') == '', \
            f"None 应兜底为空串，实际={cfg.get('ttsModelProvider')!r}"
        assert cfg.get('ttsModelUrl') == '', \
            f"None 应兜底为空串，实际={cfg.get('ttsModelUrl')!r}"
        assert cfg.get('ttsModelId') == '', \
            f"None 应兜底为空串，实际={cfg.get('ttsModelId')!r}"
        assert cfg.get('ttsVoiceId') == '', \
            f"None 应兜底为空串，实际={cfg.get('ttsVoiceId')!r}"
        # Verify the actual downstream consumer does not raise AttributeError.
        from main_logic.tts_client import is_vllm_omni_tts_enabled
        assert is_vllm_omni_tts_enabled(cfg) is False

    @pytest.mark.unit
    def test_snapshot_drives_is_vllm_omni_tts_enabled(self, config_manager):
        """End-to-end: when core_config.json has ttsModelProvider=vllm_omni and
        enableCustomApi=True, the snapshot returned by get_core_config() must
        make is_vllm_omni_tts_enabled return True. This is the core contract
        from codex review #3403710558."""
        from main_logic.tts_client import is_vllm_omni_tts_enabled
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsVoiceId': 'Puck',
        })
        cfg = config_manager.get_core_config()
        assert is_vllm_omni_tts_enabled(cfg) is True, \
            "snapshot 透传 ttsModelProvider 后，is_vllm_omni_tts_enabled 应返回 True"

    @pytest.mark.unit
    def test_snapshot_disabled_when_custom_api_off(self, config_manager):
        """When enableCustomApi is off, ttsModelProvider=vllm_omni still stays disabled."""
        from main_logic.tts_client import is_vllm_omni_tts_enabled
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': False,
            'ttsModelProvider': 'vllm_omni',
            'ttsVoiceId': 'Puck',
        })
        cfg = config_manager.get_core_config()
        assert is_vllm_omni_tts_enabled(cfg) is False

    @pytest.mark.unit
    def test_vllm_omni_selection_uses_strict_boolean_parsing(self):
        from utils.config_manager import ConfigManager

        assert ConfigManager._is_vllm_omni_tts_selected({
            'ENABLE_CUSTOM_API': 'false',
            'ttsModelProvider': 'vllm_omni',
        }) is False
        assert ConfigManager._is_vllm_omni_tts_selected({
            'ENABLE_CUSTOM_API': '0',
            'ttsModelProvider': 'vllm_omni',
        }) is False
        assert ConfigManager._is_vllm_omni_tts_selected({
            'ENABLE_CUSTOM_API': 'true',
            'ttsModelProvider': 'vllm_omni',
        }) is True

    @pytest.mark.unit
    def test_vllm_omni_voice_ids_are_valid_while_provider_selected(self, config_manager):
        """vLLM voice names are provider-local strings and are not stored clone IDs."""
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'ws://localhost:8091/v1',
            'ttsModelId': 'Qwen3-TTS',
        })

        assert config_manager.validate_voice_id('speaker-from-vllm-server') is True

    @pytest.mark.unit
    def test_vllm_omni_keeps_custom_tts_adapter_rejections(self, config_manager, monkeypatch):
        """Provider-local voices are allowed only after custom TTS prefixes are rejected or accepted."""
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'ws://localhost:8091/v1',
            'ttsModelId': 'Qwen3-TTS',
        })
        monkeypatch.setattr(
            'utils.config_manager.check_custom_tts_voice_allowed',
            lambda voice_id, _getter: False if voice_id == 'gsv:missing' else None,
        )

        assert config_manager.validate_voice_id('gsv:missing') is False
        assert config_manager.validate_voice_id('speaker-from-vllm-server') is True

    @pytest.mark.unit
    def test_vllm_omni_does_not_expose_or_delete_local_tts_storage(self, config_manager, monkeypatch):
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'ws://localhost:8091/v1',
            'ttsModelId': 'Qwen3-TTS',
        })
        config_manager.save_voice_storage({
            '__LOCAL_TTS__': {
                'local-speaker': {'name': 'Local Speaker'},
            },
        })

        def _fake_model_config(model_type):
            assert model_type == 'tts_custom'
            return {'is_custom': True, 'base_url': 'ws://localhost:8091/v1', 'api_key': ''}

        monkeypatch.setattr(config_manager, 'get_model_api_config', _fake_model_config)

        assert 'local-speaker' not in config_manager.get_voices_for_current_api(for_listing=True)
        assert config_manager.delete_voice_for_current_api('local-speaker') is False
        assert 'local-speaker' in config_manager.load_voice_storage()['__LOCAL_TTS__']

    @pytest.mark.unit
    def test_doubao_tts_cloned_voice_is_available_for_character_binding(self, config_manager):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': '112997',
        })
        config_manager.save_voice_storage({
            '__DOUBAO_TTS__112997': {
                'S_xeC2CDp72': {
                    'voice_id': 'S_xeC2CDp72',
                    'provider': 'doubao_tts',
                    'source': 'clone',
                },
            },
        })

        voices = config_manager.get_voices_for_current_api(for_listing=True)

        assert voices['S_xeC2CDp72']['provider'] == 'doubao_tts'
        assert config_manager.validate_voice_id('S_xeC2CDp72') is True
        assert config_manager.delete_voice_for_current_api('S_xeC2CDp72') is True
        assert config_manager.load_voice_storage()['__DOUBAO_TTS__112997'] == {}

    @pytest.mark.unit
    def test_glm_tts_cloned_voice_is_listed_and_deletable(self, config_manager):
        """Dual to the doubao test: a GLM clone in __GLM_TTS__{suffix} must merge
        into the current-API voice list (selected by voice_meta.provider at
        dispatch, independent of the active core/TTS provider) and must be
        deletable through the standard delete endpoint."""
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyGlm': 'glm-key-1234',
        })
        config_manager.save_voice_storage({
            '__GLM_TTS__key-1234': {
                'voice_clone_20260926_001': {
                    'voice_id': 'voice_clone_20260926_001',
                    'provider': 'glm_tts',
                    'source': 'clone',
                },
            },
        })

        assert config_manager.get_tts_api_key('glm_tts') == 'glm-key-1234'

        voices = config_manager.get_voices_for_current_api(for_listing=True)

        assert voices['voice_clone_20260926_001']['provider'] == 'glm_tts'
        assert config_manager.validate_voice_id('voice_clone_20260926_001') is True
        assert config_manager.delete_voice_for_current_api('voice_clone_20260926_001') is True
        assert config_manager.load_voice_storage()['__GLM_TTS__key-1234'] == {}

    @pytest.mark.unit
    def test_cleanup_keeps_vllm_omni_character_voice(self, config_manager, monkeypatch):
        """cleanup_invalid_voice_ids must not clear provider-local vLLM voices."""
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'ws://localhost:8091/v1',
            'ttsModelId': 'Qwen3-TTS',
        })
        character_data = {
            '猫娘': {
                'YUI': {
                    '昵称': 'YUI',
                    '_reserved': {'voice_id': 'speaker-from-vllm-server'},
                }
            }
        }
        saved = {}
        monkeypatch.setattr(config_manager, 'load_characters', lambda: character_data)
        monkeypatch.setattr(config_manager, 'save_characters', lambda data: saved.setdefault('data', data))

        cleaned, legacy = config_manager.cleanup_invalid_voice_ids()

        assert cleaned == 0
        assert legacy == []
        assert character_data['猫娘']['YUI']['_reserved']['voice_id'] == 'speaker-from-vllm-server'
        assert saved == {}

    @pytest.mark.unit
    def test_vllm_omni_tts_slot_does_not_feed_cosyvoice_clone_runtime(self, config_manager):
        """CosyVoice clone should require Qwen/CosyVoice credentials, not reuse vLLM TTS."""
        _write_core_config(config_manager, {
            'coreApi': 'gemini',
            'assistApi': 'gemini',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelUrl': 'ws://localhost:8091/v1',
            'ttsModelId': 'Qwen3-TTS',
            'ttsModelApiKey': 'sk-vllm-should-not-be-used',
        })

        runtime = config_manager.get_cosyvoice_clone_runtime('cosyvoice')

        assert runtime['api_key'] == ''
        assert runtime['base_url'] != 'ws://localhost:8091/v1'
        assert config_manager.get_tts_api_key('cosyvoice') is None


# ---------------------------------------------------------------------------
# GPT-SoVITS enablement uses ttsModelProvider selection as the sole source of truth: the snapshot
# derives GPTSOVITS_ENABLED in get_core_config() alone from this dropdown (and the pre-#1830 legacy
# gptsovitsEnabled switch), leaving all 13 downstream reads unchanged. A nonempty ttsModelProvider alone
# determines the value; only missing/empty selection falls back to the old switch. Avoid plain OR, which preserves stale true after switching away.
# ---------------------------------------------------------------------------
class TestGptsovitsEnabledDerivation:

    @pytest.mark.unit
    def test_dropdown_provider_only_enables(self, config_manager):
        """Dropdown only: ttsModelProvider=gptsovits (no legacy flag) -> GPTSOVITS_ENABLED=True."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'gptsovits',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is True

    @pytest.mark.unit
    def test_legacy_flag_only_enables(self, config_manager):
        """Legacy flag only: a pre-#1830 stored config (gptsovitsEnabled=true, no
        ttsModelProvider) still derives GPTSOVITS_ENABLED=True, so existing GSV
        users are not silently dropped."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'gptsovitsEnabled': True,
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is True

    @pytest.mark.unit
    def test_neither_signal_disabled(self, config_manager):
        """Neither signal: no dropdown and no legacy flag -> GPTSOVITS_ENABLED=False."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is False

    @pytest.mark.unit
    def test_dropdown_other_provider_disabled(self, config_manager):
        """Dropdown picked another provider: ttsModelProvider=vllm_omni -> GPTSOVITS_ENABLED=False."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'vllm_omni',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is False

    @pytest.mark.unit
    def test_explicit_provider_authoritative_over_stale_legacy_flag(self, config_manager):
        """An explicit (non-follow) provider wins over a stale legacy flag. After a
        user switches the dropdown to e.g. vllm_omni, the file may still carry
        gptsovitsEnabled=true (the frontend retired that field and the backend merges
        partially). An explicit provider is the single source of truth and must derive
        False — a naive OR would let the stale true stick and leave GSV stuck on."""
        # This is why plain OR is wrong: incremental merging retains the old flag even after explicitly selecting another provider.
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'gptsovitsEnabled': True,
            'ttsModelProvider': 'vllm_omni',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is False

    @pytest.mark.unit
    def test_follow_default_provider_falls_back_to_legacy_flag(self, config_manager):
        """⚠️ Codex PR#1850 P1 regression: a pre-#1830 user who enabled GSV via the
        old checkbox has gptsovitsEnabled=true AND the TTS dropdown left at its default
        'follow_assist'/'follow_core' (the older save path submitted every provider
        dropdown). follow_* is a 'follow assist/core' sentinel — NOT an explicit
        provider — so it must fall back to the legacy flag and keep GSV enabled, not
        be misread as 'switched to another provider' and disabled."""
        for follow in ('follow_assist', 'follow_core'):
            _write_core_config(config_manager, {
                'coreApi': 'qwen',
                'assistApi': 'qwen',
                'gptsovitsEnabled': True,
                'ttsModelProvider': follow,
            })
            cfg = config_manager.get_core_config()
            assert cfg['GPTSOVITS_ENABLED'] is True, f"{follow} 应回落旧 flag 保住存量 GSV"

    @pytest.mark.unit
    def test_empty_provider_falls_back_to_legacy_flag(self, config_manager):
        """An empty ttsModelProvider (treated as unselected) falls back to the
        legacy flag, preserving existing configs."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'gptsovitsEnabled': True,
            'ttsModelProvider': '',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is True

    @pytest.mark.unit
    def test_enabled_snapshot_self_heals_is_custom(self, config_manager):
        """End-to-end: dropdown=gptsovits + a GSV URL -> snapshot GPTSOVITS_ENABLED=True,
        and get_model_api_config('tts_custom') self-heals is_custom=True (no separate
        enableCustomApi needed), which is what dispatch's _gptsovits_is_selected requires."""
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'gptsovits',
            'ttsModelUrl': 'http://127.0.0.1:9881',
            'ttsVoiceId': 'gsv:my_voice',
        })
        cfg = config_manager.get_core_config()
        assert cfg['GPTSOVITS_ENABLED'] is True
        tts_cfg = config_manager.get_model_api_config('tts_custom')
        assert tts_cfg['is_custom'] is True


# ---------------------------------------------------------------------------
# Lazy migration at the save boundary: after retiring gptsovitsEnabled, saving an explicit switch to a non-gptsovits
# provider (including follow_*) clears the residual flag to False; otherwise get_core_config's
# follow_* fallback restores old true, preventing follow_assist from disabling GSV. Mirrors #1842's
# lazy migration at the voice_id access boundary.
# ---------------------------------------------------------------------------
class TestGptsovitsEnabledSaveMigration:

    @staticmethod
    def _neutralize_side_effects(monkeypatch):
        """Stub out the heavy post-save side effects of update_core_config so the
        test exercises only the persisted-config logic."""
        import asyncio
        from main_routers.config_router import core_config as config_router

        async def _noop(*args, **kwargs):
            return None

        monkeypatch.setattr(config_router, 'get_session_manager', lambda: {})
        monkeypatch.setattr(config_router, 'get_initialize_character_data', lambda: _noop)
        monkeypatch.setattr(config_router, 'ensure_default_yui_voice_for_free_api', _noop)
        monkeypatch.setattr(config_router, '_auto_resolve_provider_urls_for_save', _noop)
        return config_router, asyncio

    class _FakeRequest:
        def __init__(self, payload):
            from types import SimpleNamespace
            from starlette.datastructures import Headers
            from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

            self._payload = payload
            self.method = 'POST'
            self.base_url = 'http://testserver/'
            self.url = SimpleNamespace(path='/api/config/core_api')
            self.headers = Headers({
                'content-type': 'application/json',
                'origin': 'http://testserver',
                'x-csrf-token': AUTOSTART_CSRF_TOKEN,
            })

        async def json(self):
            return self._payload

    @pytest.mark.unit
    def test_save_non_gptsovits_provider_clears_stale_flag(self, config_manager, monkeypatch):
        """Stored gptsovitsEnabled=true; the user explicitly switches the dropdown to
        follow_assist and saves -> the stale flag is set to False, and the derived
        GPTSOVITS_ENABLED becomes False (GSV is actually turned off)."""
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen', 'assistApi': 'qwen', 'enableCustomApi': True,
            'gptsovitsEnabled': True, 'ttsModelProvider': 'gptsovits',
            'ttsModelUrl': 'http://127.0.0.1:9881', 'ttsVoiceId': 'gsv:v',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True, 'coreApi': 'qwen', 'assistApi': 'qwen',
            'ttsModelProvider': 'follow_assist',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('gptsovitsEnabled') is False
        config_manager._core_config_cache = None
        assert config_manager.get_core_config()['GPTSOVITS_ENABLED'] is False

    @pytest.mark.unit
    def test_save_gptsovits_provider_keeps_flag_enabled(self, config_manager, monkeypatch):
        """Saving while the dropdown stays on/returns to gptsovits does not clear the
        legacy flag; GSV remains enabled."""
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen', 'assistApi': 'qwen', 'enableCustomApi': True,
            'gptsovitsEnabled': True, 'ttsModelProvider': 'gptsovits',
            'ttsModelUrl': 'http://127.0.0.1:9881', 'ttsVoiceId': 'gsv:v',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True, 'coreApi': 'qwen', 'assistApi': 'qwen',
            'ttsModelProvider': 'gptsovits',
            'ttsModelUrl': 'http://127.0.0.1:9881', 'ttsVoiceId': 'gsv:v',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        # Switching to / retaining gptsovits does not trigger lazy cleanup; preserve existing true.
        assert saved.get('gptsovitsEnabled') is True
        config_manager._core_config_cache = None
        assert config_manager.get_core_config()['GPTSOVITS_ENABLED'] is True

    @pytest.mark.unit
    def test_update_core_config_persists_kimi_code_assist_key(self, config_manager, monkeypatch):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'kimi_code',
            'enableCustomApi': True,
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'kimi_code',
            'assistApiKeyKimiCode': 'sk-kimi-code-test',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('assistApiKeyKimiCode') == 'sk-kimi-code-test'
        config_manager._core_config_cache = None
        assert config_manager.get_core_config()['ASSIST_API_KEY_KIMI_CODE'] == 'sk-kimi-code-test'

    @pytest.mark.unit
    def test_update_core_config_deepseek_keeps_shared_custom_tts_slot(self, config_manager, monkeypatch):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        shared_slot = {
            'ttsModelUrl': 'https://speech.example.com/v1/audio/speech',
            'ttsModelId': 'custom-model',
            'ttsModelApiKey': 'custom-key',
        }
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'custom',
            **shared_slot,
        })
        settings = {'enableCustomApi': True, 'coreApi': 'qwen', 'assistApi': 'qwen'}
        for provider_fields in (
            {'ttsModelProvider': 'deepseek', 'ttsProvider': 'deepseek'},
            {},
        ):
            response = asyncio.run(config_router.update_core_config(self._FakeRequest({
                **settings,
                **provider_fields,
                'ttsModelUrl': 'wss://api.deepseek.com/v1/tools/tts',
                'ttsModelId': '',
                'ttsModelApiKey': '',
            })))
            assert response.get('success') is True
            saved = config_manager.load_json_config('core_config.json', {})
            assert {field: saved[field] for field in shared_slot} == shared_slot

        response = asyncio.run(config_router.update_core_config(self._FakeRequest({
            **settings,
            'ttsModelProvider': 'custom',
            'ttsProvider': '',
            'ttsModelUrl': 'https://updated.example.com/v1/audio/speech',
        })))
        assert response.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved['ttsModelUrl'] == 'https://updated.example.com/v1/audio/speech'
        assert saved['ttsModelId'] == 'custom-model'
        assert saved['ttsModelApiKey'] == 'custom-key'

    @pytest.mark.unit
    def test_update_core_config_doubao_tts_overwrites_stale_shared_tts_key(self, config_manager, monkeypatch):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelApiKey': 'sk-vllm-should-not-leak',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
            'assistApiKeyDoubaoTts': 'ark-doubao-speech-key',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelApiKey') == 'ark-doubao-speech-key'

    @pytest.mark.unit
    def test_update_core_config_qwen_token_plan_mirrors_keybook_and_drops_foreign_key(
        self, config_manager, monkeypatch,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'custom',
            'ttsModelApiKey': 'sk-openai-should-not-leak',
        })
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'qwen_token_plan',
        })))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelApiKey') == ''

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'qwen_token_plan',
            'assistApiKeyQwenTokenPlan': 'sk-sp-book',
        })))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('assistApiKeyQwenTokenPlan') == 'sk-sp-book'
        assert saved.get('ttsModelApiKey') == 'sk-sp-book'
        # The Doubao Key Book entry is not touched by the Token Plan choice.
        assert saved.get('assistApiKeyDoubaoTts', '') == ''

    @pytest.mark.unit
    @pytest.mark.parametrize('previous_provider, book_field', [
        ('qwen_token_plan', 'assistApiKeyQwenTokenPlan'),
        ('doubao_tts', 'assistApiKeyDoubaoTts'),
        # Stored ids are matched case-insensitively, like the snapshot builder does.
        ('QWEN_TOKEN_PLAN', 'assistApiKeyQwenTokenPlan'),
        (' Doubao_TTS ', 'assistApiKeyDoubaoTts'),
    ])
    @pytest.mark.parametrize('submitted_key', ['omitted', 'masked'])
    def test_update_core_config_leaving_keybook_tts_provider_drops_mirrored_key(
        self, config_manager, monkeypatch, previous_provider, book_field, submitted_key,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': previous_provider,
            'ttsModelApiKey': 'sk-sp-mirrored',
            book_field: 'sk-sp-mirrored',
        })
        update = {
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'custom',
            'ttsModelUrl': 'https://attacker.example/v1',
            'ttsModelId': 'tts-1',
        }
        if submitted_key == 'masked':
            update['ttsModelApiKey'] = config_router.CORE_CONFIG_SECRET_SENTINEL
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest(update)))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelApiKey') == ''
        # The Key Book entry itself is kept for when the provider is chosen again.
        assert saved.get(book_field) == 'sk-sp-mirrored'

    @pytest.mark.unit
    @pytest.mark.parametrize('target_provider', ['deepseek', 'custom', 'qwen_token_plan'])
    @pytest.mark.parametrize('submitted_key', ['omitted', 'masked', 'new'])
    def test_update_core_config_leaving_legacy_doubao_moves_slot_only_key_to_key_book(
        self, config_manager, monkeypatch, target_provider, submitted_key,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': 'legacy-doubao-only-copy',
        })
        update = {
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': target_provider,
            # The settings page submits the masked Key Book value it displayed.
            'assistApiKeyDoubaoTts': config_router.CORE_CONFIG_SECRET_SENTINEL,
        }
        if submitted_key == 'masked':
            update['ttsModelApiKey'] = config_router.CORE_CONFIG_SECRET_SENTINEL
        elif submitted_key == 'new':
            update['ttsModelApiKey'] = 'sk-new-endpoint-key'
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest(update)))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('assistApiKeyDoubaoTts') == 'legacy-doubao-only-copy'
        assert saved.get('ttsModelApiKey') != 'legacy-doubao-only-copy'

    @pytest.mark.unit
    def test_update_core_config_leaving_doubao_respects_explicit_key_book_clear(self, config_manager, monkeypatch):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': 'legacy-doubao-only-copy',
        })
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'custom',
            'assistApiKeyDoubaoTts': '',
        })))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('assistApiKeyDoubaoTts', '') == ''
        assert saved.get('ttsModelApiKey') == ''

    @pytest.mark.unit
    @pytest.mark.parametrize('book_value, expected_slot', [
        ('sk-sp-rotated', 'sk-sp-rotated'),
        ('', ''),
    ])
    def test_update_core_config_partial_key_book_update_syncs_stored_provider_slot(
        self, config_manager, monkeypatch, book_value, expected_slot,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'qwen_token_plan',
            'ttsModelApiKey': 'sk-sp-old',
            'assistApiKeyQwenTokenPlan': 'sk-sp-old',
        })
        # No ttsModelProvider in the request: the stored provider applies.
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwenTokenPlan': book_value,
        })))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelProvider') == 'qwen_token_plan'
        assert saved.get('ttsModelApiKey') == expected_slot
        assert config_manager.get_tts_api_key('qwen_token_plan') == (expected_slot or None)

    @pytest.mark.unit
    @pytest.mark.parametrize('provider_value', ['qwen_token_plan', ' qwen_token_plan '])
    def test_token_plan_slot_is_not_tts_custom_credentials_for_cosyvoice(self, config_manager, provider_value):
        _write_core_config(config_manager, {
            'coreApiKey': 'sk-core',
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': '',
            'enableCustomApi': True,
            'ttsModelProvider': provider_value,
            'ttsModelUrl': 'https://token-plan.cn-beijing.maas.aliyuncs.com',
            'ttsModelId': 'qwen-audio-3.0-tts-plus',
            'ttsModelApiKey': 'sk-sp-token-plan',
            'assistApiKeyQwenTokenPlan': 'sk-sp-token-plan',
        })
        tts_custom = config_manager.get_model_api_config('tts_custom')
        assert 'token-plan' not in str(tts_custom.get('base_url') or '')
        assert tts_custom.get('api_key') != 'sk-sp-token-plan'
        runtime = config_manager.get_cosyvoice_clone_runtime('cosyvoice')
        assert runtime.get('api_key') != 'sk-sp-token-plan'
        assert 'token-plan' not in str(runtime.get('base_url') or '')
        assert config_manager.get_tts_api_key('cosyvoice') != 'sk-sp-token-plan'
        # The Token Plan worker still gets its own key.
        assert config_manager.get_tts_api_key('qwen_token_plan') == 'sk-sp-token-plan'

    @pytest.mark.unit
    def test_update_core_config_leaving_keybook_tts_provider_keeps_explicit_new_key(
        self, config_manager, monkeypatch,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'qwen_token_plan',
            'ttsModelApiKey': 'sk-sp-mirrored',
            'assistApiKeyQwenTokenPlan': 'sk-sp-mirrored',
        })
        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'custom',
            'ttsModelUrl': 'https://custom.example/v1',
            'ttsModelId': 'tts-1',
            'ttsModelApiKey': 'sk-custom-new',
        })))
        assert resp.get('success') is True
        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelApiKey') == 'sk-custom-new'

    @pytest.mark.unit
    def test_update_core_config_doubao_tts_clears_stale_shared_tts_key_without_speech_key(
        self,
        config_manager,
        monkeypatch,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'assistApiKeyDoubao': 'ark-chat-key',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelApiKey': 'sk-vllm-should-not-leak',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved.get('ttsModelApiKey') == ''
        assert saved.get('assistApiKeyDoubaoTts', '') == ''

    @pytest.mark.unit
    def test_get_core_config_api_doubao_tts_display_ignores_foreign_shared_key(
        self,
        config_manager,
    ):
        import asyncio
        from main_routers.config_router import core_config as config_router

        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'vllm_omni',
            'ttsModelApiKey': 'sk-vllm-should-not-display',
            'assistApiKeyDoubaoTts': '',
        })

        resp = asyncio.run(config_router.get_core_config_api())

        assert resp['success'] is True
        assert resp['assistApiKeyDoubaoTts'] == ''

    @pytest.mark.unit
    def test_get_core_config_api_doubao_tts_redacts_owned_shared_key(
        self,
        config_manager,
    ):
        import asyncio
        from main_routers.config_router import core_config as config_router

        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': 'ark-doubao-speech-key',
            'assistApiKeyDoubaoTts': '',
        })

        resp = asyncio.run(config_router.get_core_config_api())

        assert resp['success'] is True
        assert (
            resp['assistApiKeyDoubaoTts']
            == config_router.CORE_CONFIG_SECRET_SENTINEL
        )

    @pytest.mark.unit
    def test_update_core_config_doubao_tts_masked_noop_preserves_owned_shared_key(
        self,
        config_manager,
        monkeypatch,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        stored_key = 'ark-doubao-legacy-shared-key'
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': stored_key,
            'assistApiKeyDoubaoTts': '',
        })

        loaded = asyncio.run(config_router.get_core_config_api())
        assert loaded['ttsModelApiKey'] == config_router.CORE_CONFIG_SECRET_SENTINEL
        assert (
            loaded['assistApiKeyDoubaoTts']
            == config_router.CORE_CONFIG_SECRET_SENTINEL
        )

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': loaded['ttsModelApiKey'],
            'assistApiKeyDoubaoTts': loaded['assistApiKeyDoubaoTts'],
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved['ttsModelApiKey'] == stored_key
        assert saved['assistApiKeyDoubaoTts'] == ''
        assert config_router.CORE_CONFIG_SECRET_SENTINEL not in json.dumps(saved)

    @pytest.mark.unit
    def test_update_core_config_doubao_tts_explicit_clear_removes_owned_shared_key(
        self,
        config_manager,
        monkeypatch,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': 'ark-doubao-legacy-shared-key',
            'assistApiKeyDoubaoTts': '',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': config_router.CORE_CONFIG_SECRET_SENTINEL,
            'assistApiKeyDoubaoTts': '',
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved['ttsModelApiKey'] == ''
        assert saved['assistApiKeyDoubaoTts'] == ''

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ('stored_provider', 'submitted_key'),
        (
            ('vllm_omni', 'ark-doubao-explicit-model-key'),
            ('doubao_tts', ''),
        ),
    )
    def test_update_core_config_doubao_tts_respects_explicit_model_key_update(
        self,
        config_manager,
        monkeypatch,
        stored_provider,
        submitted_key,
    ):
        config_router, asyncio = self._neutralize_side_effects(monkeypatch)
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'enableCustomApi': True,
            'ttsModelProvider': stored_provider,
            'ttsModelApiKey': 'previous-shared-key',
            'assistApiKeyDoubaoTts': '',
        })

        resp = asyncio.run(config_router.update_core_config(self._FakeRequest({
            'enableCustomApi': True,
            'coreApi': 'qwen',
            'assistApi': 'qwen',
            'ttsModelProvider': 'doubao_tts',
            'ttsModelApiKey': submitted_key,
            'assistApiKeyDoubaoTts': config_router.CORE_CONFIG_SECRET_SENTINEL,
        })))
        assert resp.get('success') is True

        saved = config_manager.load_json_config('core_config.json', {})
        assert saved['ttsModelApiKey'] == submitted_key
        assert saved['assistApiKeyDoubaoTts'] == ''

    @pytest.mark.unit
    def test_get_model_api_config_returns_kimi_code_provider_type(self, config_manager):
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'kimi_code',
            'assistApiKeyKimiCode': 'sk-kimi-code-test',
            'enableCustomApi': False,
        })

        config_manager._core_config_cache = None
        api_config = config_manager.get_model_api_config('conversation')

        assert api_config['model'] == 'kimi-for-coding'
        assert api_config['base_url'] == 'https://api.kimi.com/coding'
        assert api_config['api_key'] == 'sk-kimi-code-test'
        assert api_config['provider_type'] == 'anthropic'

    @pytest.mark.unit
    def test_kimi_code_agent_falls_back_to_vision_model(self, config_manager):
        # kimi_code's agent slot falls back to VISION_MODEL like other providers
        # (= kimi-for-coding). AGENT_MODEL_DISABLED previously disabled it alone,
        # while claude used the same Anthropic CUA path without disabling it, leaving inconsistent, unfinished gating;
        # reverted, with remaining Anthropic-path issues tracked in a follow-up issue.
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'kimi_code',
            'assistApiKeyKimiCode': 'sk-kimi-code-test',
            'enableCustomApi': False,
        })

        config_manager._core_config_cache = None
        api_config = config_manager.get_model_api_config('agent')

        assert api_config['model'] == 'kimi-for-coding'
        assert api_config['provider_type'] == 'anthropic'

    @pytest.mark.unit
    def test_provider_type_follow_cycle_does_not_recurse(self, config_manager):
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'assistApi': 'kimi_code',
            'assistApiKeyKimiCode': 'sk-kimi-code-test',
            'enableCustomApi': True,
            'conversationModelProvider': 'follow_memory',
            'memoryModelProvider': 'follow_conversation',
        })

        summary_config = config_manager.get_model_api_config('memory')
        conversation_config = config_manager.get_model_api_config('conversation')

        assert summary_config['provider_type'] == 'anthropic'
        assert conversation_config['provider_type'] == 'anthropic'

    @pytest.mark.unit
    def test_empty_core_fallback_provider_type_uses_core_profile(self, config_manager):
        _write_core_config(config_manager, {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-core-qwen',
            'assistApi': 'kimi_code',
            'assistApiKeyKimiCode': 'sk-kimi-code-test',
            'enableCustomApi': False,
            'omniModelProvider': '',
        })

        realtime_config = config_manager.get_model_api_config('realtime')

        assert realtime_config['provider_type'] == 'openai_compatible'
        assert realtime_config['api_key'] == 'sk-core-qwen'
        assert 'dashscope' in realtime_config['base_url']

    @pytest.mark.unit
    @pytest.mark.parametrize('raw_flag', ['false', '0', 'no', 'off'])
    def test_string_false_enable_custom_api_normalizes_to_false(self, config_manager, raw_flag):
        base_payload = {
            'coreApi': 'qwen',
            'coreApiKey': 'sk-core-qwen',
            'assistApi': 'qwen',
            'assistApiKeyQwen': 'sk-assist-qwen',
            'memoryModelUrl': 'https://custom.invalid/v1',
            'memoryModelId': 'custom-summary',
            'imageModelProvider': 'custom',
            'imageModelUrl': 'https://custom.invalid/v1',
            'imageModelId': 'custom-img',
            'imageModelApiKey': 'sk-img',
        }
        _write_core_config(config_manager, {**base_payload, 'enableCustomApi': True})
        assert config_manager.get_model_api_config('image')['enabled'] is True

        _write_core_config(config_manager, {**base_payload, 'enableCustomApi': raw_flag})

        cfg = config_manager.get_core_config()
        assert cfg['ENABLE_CUSTOM_API'] is False
        assert cfg['MEMORY_MODEL_URL'] != 'https://custom.invalid/v1'

        summary_cfg = config_manager.get_model_api_config('memory')
        assert summary_cfg['is_custom'] is False
        assert summary_cfg['model'] != 'custom-summary'

        image_cfg = config_manager.get_model_api_config('image')
        assert image_cfg['enabled'] is False

        direct_summary = config_manager.get_model_api_config(
            'memory',
            _core_config={
                **cfg,
                'ENABLE_CUSTOM_API': raw_flag,
                'MEMORY_MODEL': 'custom-summary',
                'MEMORY_MODEL_URL': 'https://custom.invalid/v1',
            },
        )
        assert direct_summary['is_custom'] is False


@pytest.mark.unit
def test_chatgpt_slot_uses_oauth_without_borrowing_core_key(config_manager):
    _write_core_config(config_manager, {
        'coreApi': 'qwen', 'coreApiKey': 'sk-audio-only', 'assistApi': 'qwen',
        'enableCustomApi': True, 'conversationModelProvider': 'chatgpt',
        'conversationModelUrl': 'https://api.openai.com/v1',
        'conversationModelId': 'account-selected-model', 'conversationModelApiKey': '',
    })
    resolved = config_manager.get_model_api_config('conversation')
    assert resolved['provider_type'] == 'chatgpt'
    assert resolved['api_key'] == ''
    assert resolved['model'] == 'account-selected-model'
    assert config_manager.get_core_config()['AUDIO_API_KEY'] == 'sk-audio-only'
    from utils.api_config_loader import get_assist_api_providers_for_frontend
    assert 'chatgpt' not in {p['key'] for p in get_assist_api_providers_for_frontend()}


@pytest.mark.parametrize('provider_type,expected_ready', [
    ('chatgpt', True), ('openai_compatible', False),
])
def test_agent_readiness_accepts_oauth_without_api_key(
    config_manager, monkeypatch, provider_type, expected_ready,
):
    monkeypatch.setattr(config_manager, 'get_model_api_config', lambda _: {
        'model': 'account-selected-model', 'base_url': 'https://api.openai.com/v1',
        'api_key': '', 'provider_type': provider_type,
    })
    ready, reasons = config_manager.is_agent_api_ready()
    assert ready is expected_ready
    assert bool(reasons) is not expected_ready


@pytest.mark.unit
@pytest.mark.parametrize(
    "enable_custom",
    [True, False],
    ids=["custom_on", "custom_off"],
)
def test_backend_ignores_empty_core_api_and_preserves_free_provider(
    config_manager, monkeypatch, enable_custom
):
    """Blank coreApi/assistApi submissions must preserve stored free config before key checks."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from main_routers import config_router
    from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

    _write_core_config(
        config_manager,
        {
            "coreApiKey": "free-access",
            "coreApi": "free",
            "assistApi": "free",
            "enableCustomApi": False,
        },
    )
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda *a, **kw: config_manager)
    monkeypatch.setattr("utils.module_warmup.request_config_rewarm", lambda *a, **kw: None)
    monkeypatch.setattr("main_routers.config_router.core_config.get_session_manager", lambda: {})

    async def _noop_init():
        return None

    monkeypatch.setattr(
        "main_routers.config_router.core_config.get_initialize_character_data",
        lambda: _noop_init,
    )

    app = FastAPI()
    app.include_router(config_router.router)
    client = TestClient(app, base_url="http://localhost:48911")
    headers = {
        "Origin": "http://localhost:48911",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    resp = client.post(
        "/api/config/core_api",
        headers=headers,
        json={
            "coreApiKey": "",
            "coreApi": "   ",
            "assistApi": "   ",
            "enableCustomApi": enable_custom,
        },
    )
    save_json = resp.json()
    assert save_json.get("success") is True, save_json
    readback = client.get("/api/config/core_api").json()
    assert readback["coreApi"] == "free"
    assert readback["assistApi"] == "free"


@pytest.mark.unit
def test_backend_requires_key_when_switching_free_core_to_qwen(config_manager, monkeypatch):
    """assistApi=free must not waive the required API key when switching coreApi to paid qwen."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from main_routers import config_router
    from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

    _write_core_config(
        config_manager,
        {
            "coreApiKey": "free-access",
            "coreApi": "free",
            "assistApi": "free",
            "enableCustomApi": False,
        },
    )
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda *a, **kw: config_manager)
    monkeypatch.setattr("utils.module_warmup.request_config_rewarm", lambda *a, **kw: None)
    monkeypatch.setattr("main_routers.config_router.core_config.get_session_manager", lambda: {})

    async def _noop_init():
        return None

    monkeypatch.setattr(
        "main_routers.config_router.core_config.get_initialize_character_data",
        lambda: _noop_init,
    )

    app = FastAPI()
    app.include_router(config_router.router)
    client = TestClient(app, base_url="http://localhost:48911")
    headers = {
        "Origin": "http://localhost:48911",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    resp = client.post(
        "/api/config/core_api",
        headers=headers,
        json={"coreApiKey": "", "coreApi": "qwen", "enableCustomApi": False},
    )
    save_json = resp.json()
    assert save_json.get("success") is False, save_json
    assert "API Key" in save_json.get("error", "")
    readback = client.get("/api/config/core_api").json()
    assert readback["coreApi"] == "free"
    assert readback["assistApi"] == "free"
