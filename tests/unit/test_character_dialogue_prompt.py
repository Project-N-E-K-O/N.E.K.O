from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.character_dialogue import (
    PLATFORM_DIALOGUE_BOUNDARY, build_character_dialogue_prompt,
)
from config.prompts.prompts_sys import (
    SESSION_INIT_NO_NEKOPOWER, SESSION_INIT_PROMPT, SESSION_INIT_PROMPT_AGENT,
    _loc, normalize_sys_prompt_locale,
)
from utils.config_manager.characters import CharactersMixin
from utils.config_manager.persona_payload import (
    _append_persona_guidance_to_prompt, _resolve_effective_character_prompt,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("language", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt", None])
@pytest.mark.parametrize("enabled", [False, True])
def test_shared_builder_preserves_desktop_prefix_exactly(language, enabled):
    lang = normalize_sys_prompt_locale(language)
    expected = (_loc(SESSION_INIT_PROMPT_AGENT, lang) if enabled else
                _loc(SESSION_INIT_PROMPT, lang) + _loc(SESSION_INIT_NO_NEKOPOWER, lang))
    assert build_character_dialogue_prompt(
        "Neko", "CUSTOM PERSONA", language=language,
        task_mode="enabled" if enabled else "disabled",
    ) == expected.format(name="Neko") + "CUSTOM PERSONA"


def test_external_prefix_has_same_persona_but_no_task_or_owner_assumption():
    result = build_character_dialogue_prompt("Neko", "CUSTOM PERSONA", language="en")
    assert result.startswith(SESSION_INIT_PROMPT["en"].format(name="Neko") + "CUSTOM PERSONA")
    assert result.endswith(PLATFORM_DIALOGUE_BOUNDARY)
    assert SESSION_INIT_NO_NEKOPOWER["en"] not in result
    assert "host-verified identity" in result
    with pytest.raises(ValueError):
        build_character_dialogue_prompt("Neko", "custom", task_mode="invalid")


def test_character_projection_matches_desktop_and_excludes_owner_payload():
    card = {"_reserved": {"system_prompt": "CONFIGURED CHARACTER", "persona_override": {
        "prompt_guidance": "CUSTOM SPEAKING STYLE",
    }}, "profile_private_field": "UNRELATED PROFILE"}
    registry = {"当前猫娘": "Other", "主人": {"name": "OWNER PRIVATE"}, "猫娘": {"Neko": card}}
    loader = Mock(return_value=registry)
    config = SimpleNamespace(_load_page_character_registry=loader)
    expected = _append_persona_guidance_to_prompt(_resolve_effective_character_prompt(card), card)
    result = CharactersMixin.get_dialogue_character_prompt(config, "Neko")
    assert result == expected
    assert "CONFIGURED CHARACTER" in result and "CUSTOM SPEAKING STYLE" in result
    assert "OWNER PRIVATE" not in result and "UNRELATED PROFILE" not in result
    loader.assert_called_once_with("Neko")
    with pytest.raises(ValueError, match="character_config_not_authoritative"):
        CharactersMixin.get_dialogue_character_prompt(config, "Missing")


async def test_configured_projection_is_fresh_read_only_and_keeps_full_locale(monkeypatch):
    from utils import config_manager, language_utils
    from utils.dialogue_persona import configured_character_persona

    config = SimpleNamespace(aget_dialogue_character_prompt=AsyncMock(side_effect=["PERSONA A", "PERSONA B"]))
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: config)
    monkeypatch.setattr(language_utils, "get_global_language_full", lambda: "zh-TW")
    first = await configured_character_persona("Neko")
    second = await configured_character_persona("Neko")
    assert first.startswith(SESSION_INIT_PROMPT["zh-TW"].format(name="Neko"))
    assert "PERSONA A" in first and "PERSONA B" in second and "PERSONA A" not in second
    assert config.aget_dialogue_character_prompt.await_count == 2
    # This fake exposes no owner/history/directive/memory methods at all.


@pytest.mark.parametrize("value", ["", "  ", None, 12])
async def test_empty_or_invalid_persona_fails_closed(monkeypatch, value):
    from utils import config_manager
    from utils.dialogue_persona import configured_character_persona
    config = SimpleNamespace(aget_dialogue_character_prompt=AsyncMock(return_value=value))
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: config)
    with pytest.raises(ValueError, match="character_persona_unavailable"):
        await configured_character_persona("Neko", "en")
