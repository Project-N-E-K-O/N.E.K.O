from main_logic.core import LLMSessionManager


def test_resolve_tts_api_key_blocks_fallback_for_vllm_omni():
    tts_config = {"api_key": "default-tts-key"}

    assert LLMSessionManager.resolve_tts_api_key("vllm_omni", None, tts_config) == ""
    assert LLMSessionManager.resolve_tts_api_key("vllm_omni", "", tts_config) == ""
    assert (
        LLMSessionManager.resolve_tts_api_key("vllm_omni", "vllm-key", tts_config)
        == "vllm-key"
    )


def test_resolve_tts_api_key_uses_default_fallback_for_other_providers():
    tts_config = {"api_key": "default-tts-key"}

    assert (
        LLMSessionManager.resolve_tts_api_key("openai", None, tts_config)
        == "default-tts-key"
    )
    assert (
        LLMSessionManager.resolve_tts_api_key("openai", "override-key", tts_config)
        == "override-key"
    )
    assert LLMSessionManager.resolve_tts_api_key("openai", None, {}) == ""


def test_resolve_tts_api_key_respects_explicit_empty_override_for_custom_and_grok():
    """Keyless custom endpoints and credential-owning providers must never borrow tts_config['api_key']."""
    tts_config = {"api_key": "other-provider-key"}

    assert LLMSessionManager.resolve_tts_api_key("custom", "", tts_config) == ""
    assert LLMSessionManager.resolve_tts_api_key("custom", None, tts_config) == ""
    assert LLMSessionManager.resolve_tts_api_key("grok", "", tts_config) == ""
    assert LLMSessionManager.resolve_tts_api_key("qwen", "", tts_config) == ""
    assert LLMSessionManager.resolve_tts_api_key("qwen", None, tts_config) == "other-provider-key"
