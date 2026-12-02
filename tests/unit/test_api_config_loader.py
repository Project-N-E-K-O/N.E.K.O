"""Lightweight regression tests for the API configuration loader."""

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


# Google shut these down on 2026-12-01 (https://aistudio.google.com/docs/deprecations);
# OpenRouter no longer serves google/gemini-2.5-flash. A default pointing at one breaks
# every user of that tier who has not typed a model of their own.
# gemini-2.5-flash-lite is not listed: Google announces no shutdown for it and the
# official gemini / atlascloud tiers still default to it (only Requesty marks it retired).
_RETIRED_DEFAULT_MODELS = frozenset({
    'gemini-2.5-flash',
    'gemini-2.5-pro',
})


def test_assist_defaults_avoid_retired_models():
    """No assist tier may default to a model its upstream vendor has shut down."""
    from config import DEFAULT_ASSIST_API_PROFILES

    offenders = []
    for tier, profile in DEFAULT_ASSIST_API_PROFILES.items():
        for field, value in profile.items():
            if not field.endswith('_MODEL') or not isinstance(value, str):
                continue
            # Router ids carry a vendor prefix ("google/..."); variants a ":suffix".
            upstream = value.rsplit('/', 1)[-1].split(':', 1)[0]
            if upstream in _RETIRED_DEFAULT_MODELS:
                offenders.append((tier, field, value))
    assert offenders == []
