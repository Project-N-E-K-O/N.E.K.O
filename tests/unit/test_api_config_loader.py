"""Lightweight regression tests for the API configuration loader."""

import re

import pytest

from utils.api_config_loader import (
    get_cosyvoice_clone_model,
    get_cosyvoice_user_preferred_model,
)


def test_cosyvoice_intl_uses_region_supported_clone_model():
    """Alibaba international must not fall back to the Beijing-only v3.5 model."""
    assert get_cosyvoice_clone_model('cosyvoice') == 'cosyvoice-v3.5-plus'
    assert get_cosyvoice_clone_model('cosyvoice_intl') == 'cosyvoice-v3-plus'
    assert get_cosyvoice_clone_model('qwen_us') == 'cosyvoice-v3-plus'
    assert get_cosyvoice_clone_model('us') == 'cosyvoice-v3-plus'
    assert get_cosyvoice_clone_model('https://dashscope-us.aliyuncs.com/compatible-mode/v1') == 'cosyvoice-v3-plus'


def _patch_core_config(monkeypatch, core_config):
    class _CM:
        def get_core_config(self):
            return core_config

    monkeypatch.setattr('utils.config_manager.get_config_manager', lambda: _CM())


def test_user_preferred_model_adopts_cosyvoice_model_id(monkeypatch):
    """A cosyvoice-v* model on the TTS endpoint must drive enrollment (Issue #3147)."""
    _patch_core_config(monkeypatch, {'TTS_MODEL': 'cosyvoice-v3.5-flash'})
    assert get_cosyvoice_user_preferred_model('cosyvoice') == 'cosyvoice-v3.5-flash'


def test_user_preferred_model_ignores_other_vendor_ids(monkeypatch):
    """Other vendors' model IDs / blanks are rejected; callers fall back to the default."""
    for value in ('', 'tts-1', 'speech-01-turbo', 'qwen3-tts-flash-realtime'):
        _patch_core_config(monkeypatch, {'TTS_MODEL': value})
        assert get_cosyvoice_user_preferred_model('cosyvoice') is None


def test_user_preferred_model_skipped_for_intl(monkeypatch):
    """Intl only supports cosyvoice-v3-plus for enrolled voices (the existing default)."""
    _patch_core_config(monkeypatch, {'TTS_MODEL': 'cosyvoice-v3.5-flash'})
    assert get_cosyvoice_user_preferred_model('cosyvoice_intl') is None


@pytest.mark.parametrize('slot_provider', ['', 'follow_core', 'follow_assist', 'cosyvoice'])
def test_user_preferred_model_preserves_raw_cosyvoice_id_after_follow_migration(monkeypatch, slot_provider):
    """Auto-migrating ttsModelProvider to follow_assist must keep a saved cosyvoice-v* model preference."""
    class _CM:
        def get_core_config(self):
            return {'ENABLE_CUSTOM_API': True, 'TTS_MODEL': 'qwen3-tts-flash-realtime'}

        def load_json_config(self, filename, default=None):
            assert filename == 'core_config.json'
            return {'ttsModelProvider': slot_provider, 'ttsModelId': 'cosyvoice-v3.5-flash'}

    monkeypatch.setattr('utils.config_manager.get_config_manager', lambda: _CM())
    assert get_cosyvoice_user_preferred_model('cosyvoice') == 'cosyvoice-v3.5-flash'
    assert get_cosyvoice_user_preferred_model('cosyvoice_intl') is None


@pytest.mark.parametrize(
    ('enable_custom', 'slot_provider', 'raw_model'),
    [
        (False, 'follow_assist', 'cosyvoice-v3.5-flash'),
        (True, 'vllm_omni', 'cosyvoice-v3.5-flash'),
        (True, 'deepseek', 'cosyvoice-v3.5-flash'),
        (True, 'follow_assist', 'tts-1'),
    ],
)
def test_user_preferred_model_ignores_disabled_or_other_provider_raw_slot(
    monkeypatch, enable_custom, slot_provider, raw_model,
):
    """Disabled custom API or another explicit TTS provider must not reuse stale raw cosyvoice ids."""
    class _CM:
        def get_core_config(self):
            return {'ENABLE_CUSTOM_API': enable_custom, 'TTS_MODEL': ''}

        def load_json_config(self, filename, default=None):
            return {'ttsModelProvider': slot_provider, 'ttsModelId': raw_model}

    monkeypatch.setattr('utils.config_manager.get_config_manager', lambda: _CM())
    assert get_cosyvoice_user_preferred_model('cosyvoice') is None


def test_fallback_profiles_mirror_api_providers_json():
    """Fallback profiles in config/api_profiles.py must mirror api_providers.json.

    The loader falls back to these constants wholesale when the JSON file is
    missing or broken; letting them drift silently swaps every fallback
    provider onto retired models. Update both together.
    """
    import json

    from config import (
        DEFAULT_ASSIST_API_KEY_FIELDS,
        DEFAULT_ASSIST_API_PROFILES,
        DEFAULT_CORE_API_PROFILES,
    )
    from utils.api_config_loader import (
        _convert_assist_api_profile,
        _convert_core_api_profile,
        _get_config_file_path,
    )

    with open(_get_config_file_path(), encoding='utf-8') as f:
        data = json.load(f)

    core = {k: _convert_core_api_profile(v) for k, v in data['core_api_providers'].items()}
    assist = {k: _convert_assist_api_profile(v) for k, v in data['assist_api_providers'].items()}
    assert DEFAULT_CORE_API_PROFILES == core
    assert DEFAULT_ASSIST_API_PROFILES == assist
    assert DEFAULT_ASSIST_API_KEY_FIELDS == data['assist_api_key_fields']


# Gemini text models a default must not use (https://aistudio.google.com/docs/deprecations):
#   - gemini-2.5-flash / gemini-2.5-pro: shut down on 2026-12-01 (dated / preview variants
#     earlier); OpenRouter no longer serves google/gemini-2.5-flash.
#   - gemini-2.5-flash-lite: no shutdown date, but "Access to gemini-2.5-flash-lite requires
#     prior Gemini 2.5 model usage", so a new key cannot call it; Requesty's model list also
#     marks it retired on 2026-10-16.
# A default pointing at one breaks every user of that tier who has not typed a model of
# their own. Other 2.5 siblings (flash-image, native-audio, TTS) are separate models with
# their own dates, so they are not matched by prefix.
_RETIRED_UPSTREAM_MODEL = re.compile(
    r'gemini-2\.5-pro(?:-preview(?:-\d{2}-\d{2,4})?)?|gemini-2\.5-flash(?:-lite)?(?:-preview-\d{2}-\d{2,4})?'
)


@pytest.mark.parametrize('profiles_name', [
    'DEFAULT_ASSIST_API_PROFILES',
    'DEFAULT_CORE_API_PROFILES',
])
def test_defaults_avoid_retired_models(profiles_name):
    """No tier may default to a Gemini 2.5 text model a new key cannot use."""
    from config import DEFAULT_ASSIST_API_PROFILES, DEFAULT_CORE_API_PROFILES

    profiles = {
        'DEFAULT_ASSIST_API_PROFILES': DEFAULT_ASSIST_API_PROFILES,
        'DEFAULT_CORE_API_PROFILES': DEFAULT_CORE_API_PROFILES,
    }[profiles_name]
    offenders = []
    for tier, profile in profiles.items():
        for field, value in profile.items():
            if not field.endswith('_MODEL') or not isinstance(value, str):
                continue
            # Router ids carry a vendor prefix ("google/..."); variants a ":suffix".
            upstream = value.rsplit('/', 1)[-1].split(':', 1)[0]
            if _RETIRED_UPSTREAM_MODEL.fullmatch(upstream):
                offenders.append((tier, field, value))
    assert offenders == []


def test_retired_model_pattern_scope():
    """The pattern catches retired variants without sweeping in live 2.5 siblings."""
    for model in ('gemini-2.5-flash', 'gemini-2.5-pro', 'gemini-2.5-pro-preview', 'gemini-2.5-pro-preview-06-05',
                  'gemini-2.5-flash-preview-09-2025', 'gemini-2.5-flash-preview-05-20',
                  'gemini-2.5-flash-lite', 'gemini-2.5-flash-lite-preview-09-2025'):
        assert _RETIRED_UPSTREAM_MODEL.fullmatch(model), model
    for model in ('gemini-2.5-flash-image', 'gemini-2.5-flash-preview-tts', 'gemini-2.5-pro-preview-tts',
                  'gemini-2.5-flash-native-audio-preview-12-2025', 'gemini-3.5-flash-lite'):
        assert not _RETIRED_UPSTREAM_MODEL.fullmatch(model), model


# Other ids a shipped default must not use: retired, or retiring with a published date.
#   - OpenAI (https://developers.openai.com/api/docs/deprecations): gpt-5-nano shuts down
#     2026-12-11; gpt-4o-mini-tts / tts-1 / tts-1-hd on 2027-01-06; gpt-realtime-mini,
#     gpt-4o-mini-realtime and gpt-4o-mini-transcribe-2025-03-20 on 2027-01-20;
#     gpt-4o-mini-transcribe (incl. 2025-12-15), gpt-4o-transcribe(-diarize) on 2027-02-26.
#   - Bailian: decision-model-preview retires 2026-12-14
#     (https://help.aliyun.com/zh/model-studio/decision-model-api); qwen3.5-plus (and its
#     dated snapshots) and qwen3.5-397b-a17b retire 2027-01-19, Coding Plan included.
#   - Numbered GPT text models below 6 (gpt-realtime-*, gpt-transcribe and gpt-oss are separate
#     lines).
_RETIRED_EXACT_MODEL = re.compile(
    r'gpt-[0-5](?![0-9])[a-z0-9.-]*'
    r'|gpt-4o-mini-tts(?:-2025-03-20|-2025-12-15)?|tts-1(?:-hd)?'
    r'|gpt-realtime-mini(?:-2025-12-15)?|gpt-4o-mini-realtime'
    r'|gpt-4o-mini-transcribe(?:-2025-03-20|-2025-12-15)?|gpt-4o-transcribe(?:-diarize)?'
    r'|decision-model-preview'
    r'|qwen3\.5-plus(?:-\d{4}-\d{2}-\d{2})?|qwen3\.5-397b-a17b'
)


def _is_retired(model) -> bool:
    if not isinstance(model, str):
        return False
    upstream = model.strip().lower().rsplit('/', 1)[-1].split(':', 1)[0]
    return bool(_RETIRED_UPSTREAM_MODEL.fullmatch(upstream) or _RETIRED_EXACT_MODEL.fullmatch(upstream))


def _shipped_model_defaults():
    """(where, model id) for every model a fresh install or a code path picks by itself."""
    import json

    import config.model_defaults as model_defaults
    from config import DEFAULT_ASSIST_API_PROFILES, DEFAULT_CORE_API_PROFILES
    from main_logic.asr_client._registry_meta import ASR_PROVIDER_REGISTRY
    from main_logic.asr_client.slot import ASR_SLOT_VENDORS
    from main_logic.asr_client.workers import openai as openai_asr
    from main_logic.omni_realtime_client import _transport
    from utils.api_config_loader import _get_config_file_path

    for name, profiles in (('assist', DEFAULT_ASSIST_API_PROFILES), ('core', DEFAULT_CORE_API_PROFILES)):
        for tier, profile in profiles.items():
            for field, value in profile.items():
                if field.endswith('_MODEL'):
                    yield f'{name}.{tier}.{field}', value
    for name in dir(model_defaults):
        if name.startswith('DEFAULT_') and name.endswith('_MODEL'):
            yield f'model_defaults.{name}', getattr(model_defaults, name)
    with open(_get_config_file_path(), encoding='utf-8') as f:
        data = json.load(f)
    for plan_id, plan in data['subscription_plans'].items():
        if isinstance(plan.get('models'), list):
            for model in plan['models']:
                yield f'plan.{plan_id}.models', model
        for tier, model in (plan.get('default_models') or {}).items():
            yield f'plan.{plan_id}.default_models.{tier}', model
    # Hard-coded speech models (OpenAI realtime transcription, the ASR slot and offline ASR).
    # OpenAI TTS (utils.openai_tts.OPENAI_TTS_DEFAULT_MODEL) is out of scope for this change.
    yield 'asr.workers.openai._OPENAI_MODEL', openai_asr._OPENAI_MODEL
    yield 'omni_realtime._OPENAI_INPUT_TRANSCRIPTION_MODEL', _transport._OPENAI_INPUT_TRANSCRIPTION_MODEL
    for key, meta in ASR_PROVIDER_REGISTRY.items():
        if meta.offline is not None:
            yield f'asr.offline.{key}', meta.offline.model
    for key, vendor in ASR_SLOT_VENDORS.items():
        yield f'asr.slot.{key}', vendor.default_model


def test_shipped_defaults_avoid_retired_and_retiring_models():
    """No shipped default, plan list or hard-coded speech model may name a retired id."""
    offenders = [(where, model) for where, model in _shipped_model_defaults() if _is_retired(model)]
    assert offenders == []


def test_shipped_defaults_scan_covers_the_known_sources():
    """The scan must keep reaching the places this guard was written for."""
    seen = dict(_shipped_model_defaults())
    for where in ('model_defaults.DEFAULT_AGENT_MODEL', 'model_defaults.DEFAULT_VISION_MODEL',
                  'model_defaults.DEFAULT_CORE_MODEL', 'plan.bailian_coding_plan.models',
                  'asr.workers.openai._OPENAI_MODEL', 'omni_realtime._OPENAI_INPUT_TRANSCRIPTION_MODEL',
                  'asr.offline.openai', 'asr.slot.openai', 'assist.qwen.DECISION_MODEL'):
        assert where in seen, where


def test_retired_exact_pattern_scope():
    for model in ('gpt-4o-mini-tts', 'gpt-4o-mini-transcribe', 'gpt-4o-mini-transcribe-2025-12-15',
                  'decision-model-preview', 'Decision-Model-Preview ', 'qwen3.5-plus',
                  'qwen3.5-plus-2026-02-15', 'qwen/qwen3.5-plus', 'gpt-5-nano', 'tts-1-hd',
                  'gpt-5.6-luna', 'gpt-5.6-terra', 'openai/gpt-5.4-mini', 'gpt-5', 'gpt-4.1', 'gpt-3.5-turbo'):
        assert _is_retired(model), model
    for model in ('gpt-transcribe', 'gpt-live-transcribe', 'decision-model', 'qwen3.5-9b',
                  'qwen/qwen3.5-9b', 'qwen3.7-plus', 'qwen3.8-flash', 'gpt-realtime-2.1-mini',
                  'gpt-6-luna', 'gpt-6.2-sol', 'gpt-oss:120b', 'qwen3.5-flash'):
        assert not _is_retired(model), model
