"""The companion is a "neko" in every text people or models read, and only new users get the new default names."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import get_character_nickname, get_localized_default_characters
from config.character_defaults import RETIRED_DEFAULT_CARD_TEXT
from config.prompts.prompts_chara import get_character_prompt, is_default_prompt
from utils.cloudsave_runtime.legacy_migration import _merge_characters_payloads
from utils.persona_presets import (
    get_persona_prompt_guidance,
    list_persona_presets,
    persona_override_for_gender,
)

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
    old_guidance = guidance.replace("neko", "catgirl")
    assert old_guidance != guidance
    male = persona_override_for_gender({"preset_id": "natural_chat", "prompt_guidance": old_guidance}, "male")
    assert male["prompt_guidance"] == get_persona_prompt_guidance("natural_chat", "en", gender="male")

    # Shipped texts never mixed both words, so this one was edited by the user.
    edited = guidance.replace("neko", "catgirl", 1)
    assert "neko" in edited
    kept = persona_override_for_gender({"preset_id": "natural_chat", "prompt_guidance": edited}, "male")
    assert kept["prompt_guidance"] == edited


@pytest.mark.unit
def test_japanese_ui_uses_the_kana_word():
    def outside_tutorials(node):
        if isinstance(node, dict):
            return {key: outside_tutorials(value) for key, value in node.items() if key != "tutorial"}
        return node

    old = re.compile("猫娘|ネコ娘")
    ui = json.loads((ROOT / "static" / "locales" / "ja.json").read_text(encoding="utf-8"))
    # Tutorial lines are reworded separately.
    assert [text for text in _strings(outside_tutorials(ui)) if old.search(text)] == []
    card = json.loads((ROOT / "config" / "characters" / "ja.json").read_text(encoding="utf-8"))
    assert [text for text in _strings(card) if old.search(text)] == []
    console = ROOT / "frontend" / "plugin-manager" / "src" / "i18n" / "locales" / "ja.ts"
    assert not old.search(console.read_text(encoding="utf-8"))


@pytest.mark.unit
@pytest.mark.parametrize("gender", ["female", "male"])
@pytest.mark.parametrize("version", ["v1", "v2"])
def test_rendered_english_prompts_never_use_the_banned_word(version, gender):
    prompts = [get_character_prompt("en", version, gender)]
    prompts += [
        get_persona_prompt_guidance(preset["preset_id"], "en", version, gender)
        for preset in list_persona_presets("en")
    ]
    assert len(prompts) > 1
    assert [prompt for prompt in prompts if BANNED.search(prompt)] == []


def _as_shipped_before(node):
    """Rebuild the seed an earlier release wrote."""
    previous = {new: old for old, new in RETIRED_DEFAULT_CARD_TEXT.items()}
    if isinstance(node, dict):
        return {key: _as_shipped_before(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_as_shipped_before(value) for value in node]
    return previous.get(node, node) if isinstance(node, str) else node


@pytest.mark.unit
@pytest.mark.parametrize("locale", DEFAULT_USER_NAMES)
def test_recovery_still_prefers_user_data_over_an_earlier_seed(locale):
    source = ROOT / "config" / "characters" / f"{locale}.json"
    seed = json.loads(source.read_text(encoding="utf-8"))
    earlier = {"主人": _as_shipped_before(seed["主人"]), "猫娘": _as_shipped_before(seed["猫娘"]), "当前猫娘": "YUI"}
    assert earlier["猫娘"] != seed["猫娘"]
    recovered = deepcopy(earlier)
    recovered["主人"]["档案名"] = "小明"
    recovered["猫娘"]["YUI"]["voice_id"] = "my-voice"

    manager = SimpleNamespace(_get_localized_characters_source=lambda: str(source))
    untouched = deepcopy(earlier)
    merged = _merge_characters_payloads(manager, recovered, earlier, preserve_current_only_defaults=False)

    assert merged["主人"] == recovered["主人"]
    assert merged["猫娘"]["YUI"] == recovered["猫娘"]["YUI"]
    assert earlier == untouched
