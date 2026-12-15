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


def test_resolve_tts_api_key_blocks_default_fallback_for_hosted_clone_providers():
    """Hosted clone providers must never inherit another provider's key from tts_config."""
    tts_config = {"api_key": "foreign-provider-key"}

    for provider_key in ("cosyvoice", "minimax", "minimax_intl", "elevenlabs", "doubao_tts", "glm_tts"):
        assert LLMSessionManager.resolve_tts_api_key(provider_key, None, tts_config) == ""
        assert LLMSessionManager.resolve_tts_api_key(provider_key, "", tts_config) == ""
        assert (
            LLMSessionManager.resolve_tts_api_key(provider_key, "own-key", tts_config)
            == "own-key"
        )
