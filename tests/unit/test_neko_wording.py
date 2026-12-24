"""The companion is a "neko" in every text people or models read, and only new users get the new default names."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from config import get_character_nickname, get_localized_default_characters
from config.prompts.prompts_chara import get_character_prompt, is_default_prompt
from utils.persona_presets import get_persona_prompt_guidance, persona_override_for_gender

ROOT = Path(__file__).resolve().parents[2]
BANNED = re.compile(r"cat[\s_-]?girl", re.IGNORECASE)
# Interpolation names and the websocket message name are identifiers, not wording.
IDENTIFIERS = re.compile(r"\{\{\w+\}\}|catgirl_switched")
# Profile name (what she calls the user) and nickname (what the UI shows). The literal
# word for a host is misleading in en / ja / ko, so those use another one.
DEFAULT_USER_NAMES = {
    "zh-CN": ("宿主", "人类"),
    "zh-TW": ("宿主", "人類"),
    "en": ("Human", "Human"),
    "ja": ("マスター", "人間"),
    "ko": ("인간", "인간"),
    "ru": ("Носитель", "Человек"),
    "es": ("Anfitrión", "Humano"),
    "pt": ("Anfitrião", "Humano"),
}


def _strings(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


@pytest.mark.unit
@pytest.mark.parametrize("folder", ["static/locales", "config/characters"])
@pytest.mark.parametrize("locale", DEFAULT_USER_NAMES)
def test_shipped_text_never_uses_the_banned_word(folder, locale):
    payload = json.loads((ROOT / folder / f"{locale}.json").read_text(encoding="utf-8"))
    assert [text for text in _strings(payload) if BANNED.search(IDENTIFIERS.sub("", text))] == []


@pytest.mark.unit
@pytest.mark.parametrize("locale, names", DEFAULT_USER_NAMES.items())
def test_new_users_get_the_default_names(locale, names):
    user = json.loads((ROOT / "config" / "characters" / f"{locale}.json").read_text(encoding="utf-8"))["主人"]
    assert (user["档案名"], get_character_nickname(user)) == names


@pytest.mark.unit
def test_existing_users_keep_the_old_fallback_name():
    # The fallback fills in for an existing profile that lacks a user name.
    user = get_localized_default_characters("zh-CN")["主人"]
    assert (user["档案名"], user["昵称"]) == ("哥哥", "哥哥")


@pytest.mark.unit
def test_english_prompts_stored_with_the_old_word_are_still_recognised():
    prompt = get_character_prompt("en", "v2")
    old_prompt = prompt.replace("default neko traits", "default catgirl traits")
    assert old_prompt != prompt
    assert is_default_prompt(old_prompt)
    assert not is_default_prompt(old_prompt + " She is quiet.")

    guidance = get_persona_prompt_guidance("natural_chat", "en")
    old_guidance = guidance.replace("companion neko", "companion catgirl")
    assert old_guidance != guidance
    male = persona_override_for_gender({"preset_id": "natural_chat", "prompt_guidance": old_guidance}, "male")
    assert male["prompt_guidance"] == get_persona_prompt_guidance("natural_chat", "en", gender="male")
