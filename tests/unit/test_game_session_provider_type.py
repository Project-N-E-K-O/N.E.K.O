"""Mini-game dialogue sessions pick the same chat client as the game_main slot's protocol."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

_BASE_CHAR_INFO = {
    "lanlan_name": "XiaoLan",
    "character_prompt": "Cheerful catgirl.",
    "master_name": "Master",
    "user_language": "en",
    "user_language_full": "en",
}

# (provider_type, base_url, api_key, model) — synthetic configs only, no real requests.
_CASES = [
    ("chatgpt", "https://api.openai.com/v1", "", "gpt-test"),
    ("anthropic", "https://api.anthropic.com/v1", "sk-test", "claude-test"),
    ("anthropic", "https://api.kimi.com/coding", "sk-test", "kimi-for-coding"),
    ("openai_compatible", "https://api.deepseek.com/v1", "sk-test", "deepseek-test"),
    (None, "https://api.deepseek.com/v1", "sk-test", "deepseek-test"),
    ("", "https://api.deepseek.com/v1", "sk-test", "deepseek-test"),
]


async def _build(key: str, char_info: dict):
    from main_routers.game_router.session_pool import _build_and_register_game_session

    return await _build_and_register_game_session(key, "custom_test", "provider_type_test", char_info)


async def _cleanup(key: str, entry) -> None:
    from main_routers.game_router.session_pool import _game_sessions

    _game_sessions.pop(key, None)
    if entry is not None:
        await entry["session"].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_type,base_url,api_key,model", _CASES)
async def test_game_session_client_matches_slot_protocol(provider_type, base_url, api_key, model) -> None:
    from utils.llm_client import create_chat_llm

    char_info = {
        **_BASE_CHAR_INFO,
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
        "provider_type": provider_type,
    }
    key = f"XiaoLan:custom_test:provider_type_test:{provider_type}:{base_url}"
    entry = None
    expected = create_chat_llm(model, base_url, api_key, streaming=True, provider_type=provider_type)
    try:
        entry = await _build(key, char_info)
        session = entry["session"]
        assert session.provider_type == provider_type
        assert type(session.llm) is type(expected)
    finally:
        await _cleanup(key, entry)
        if hasattr(expected, "aclose"):
            await expected.aclose()


@pytest.mark.asyncio
async def test_game_session_openai_compatible_wire_unchanged_by_provider_type() -> None:
    """Passing provider_type='openai_compatible' leaves the request body identical to omitting it."""
    base = {
        **_BASE_CHAR_INFO,
        "model": "deepseek-test",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test",
    }
    without_key = "XiaoLan:custom_test:wire_without"
    with_key = "XiaoLan:custom_test:wire_with"
    without_entry = with_entry = None
    try:
        without_entry = await _build(without_key, dict(base))
        with_entry = await _build(with_key, {**base, "provider_type": "openai_compatible"})
        a, b = without_entry["session"], with_entry["session"]
        messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
        assert type(a.llm) is type(b.llm)
        assert a.llm._params(messages) == b.llm._params(messages)
    finally:
        await _cleanup(without_key, without_entry)
        await _cleanup(with_key, with_entry)


@pytest.mark.asyncio
async def test_game_session_custom_anthropic_gateway_uses_messages_client() -> None:
    """A custom slot on an Anthropic-compatible gateway, picked by protocol rather than
    address, resolves provider_type ``anthropic``; the game session must use the
    Messages client for it, as every other game_router call site does."""
    from utils.llm_client.anthropic_client import ChatAnthropic

    char_info = {
        **_BASE_CHAR_INFO,
        "model": "claude-test",
        "base_url": "https://gateway.example.test/anthropic",
        "api_key": "sk-test",
        "provider_type": "anthropic",
        "api_protocol": "anthropic",
    }
    key = "XiaoLan:custom_test:provider_type_test:anthropic-gateway"
    entry = None
    try:
        entry = await _build(key, char_info)
        session = entry["session"]
        assert session.provider_type == "anthropic"
        assert session.api_protocol == "anthropic"
        assert isinstance(session.llm, ChatAnthropic)
    finally:
        await _cleanup(key, entry)
