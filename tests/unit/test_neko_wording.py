"""The companion is a "neko" in every text people or models read, and only new users get the new default names."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import get_character_nickname, get_localized_default_characters
from config.character_defaults import get_earlier_seed_characters
from config.prompts.prompts_chara import get_character_prompt, is_default_prompt
from utils.cloudsave_runtime.legacy_migration import (
    _iter_pristine_characters_payloads,
    _merge_characters_payloads,
)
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
def test_english_prompts_stored_by_the_previous_release_are_still_recognised():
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


@pytest.mark.unit
def test_prompts_the_user_reworded_are_kept():
    natural = get_persona_prompt_guidance("natural_chat", "en")
    # v1 always said neko, so the other word there is the user's.
    genki_v1 = get_persona_prompt_guidance("classic_genki", "en", "v1")
    for preset, edited in (
        ("natural_chat", natural.replace("neko", "catgirl", 1)),
        ("classic_genki", genki_v1.replace("neko", "catgirl")),
    ):
        assert edited not in (natural, genki_v1)
        for gender in ("female", "male"):
            kept = persona_override_for_gender({"preset_id": preset, "prompt_guidance": edited}, gender)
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


# SHA-256 of the seeds shipped before the default names changed (sorted keys, compact text kept).
EARLIER_SEED_SHA256 = {
    "zh-CN": "dbe329b1da4c8b38b5e32e84182d01970eef0c765c1bede5504a8fd90d0387fc",
    "zh-TW": "cfbcc2560d0ffa03e03d61b0001dc7fbb63b3d9e86ca23f8a01605ff16040cc2",
    "en": "a5e63bf23438ab8ef25ba765e4cc4d9961bfcf7c49811b4c589f99becb3f6a4c",
    "ja": "9b9eb769819117252eddd9e923f2d6abbe519c6b560de05d8909514cbfc47cc7",
    "ko": "4515c92cca3b232e8615d762dc632098669e71d8140b19e7ff208f831f36634f",
    "ru": "f2bd9dcf79ef0d44fb5ba83ce52a6c316dbcac3b3a3aa9fc4259d39105513fe7",
    "es": "155144a36d37a35f05844764a48a325f2e2dcc6dc96a2dcb7a5ebb99ef78730b",
    "pt": "3ec4a6749d750c31d0bd34de050e9734b70edc1dcb5eb6dd0cbacd0db8055b7e",
}
EARLIER_USER_NAMES = {
    "zh-CN": ("碳基生物", "人类"),
    "zh-TW": ("碳基生物", "人類"),
    "en": ("Carbon-Based Lifeform", "Human"),
    "ja": ("炭素生物", "人間"),
    "ko": ("탄소 생물", "인간"),
    "ru": ("Углеродная форма жизни", "Человек"),
    "es": ("Forma de Vida Basada en Carbono", "Humano"),
    "pt": ("Forma de Vida Baseada em Carbono", "Humano"),
}


def _seed_manager(locale):
    source = ROOT / "config" / "characters" / f"{locale}.json"
    seed = json.loads(source.read_text(encoding="utf-8"))
    manager = SimpleNamespace(_get_localized_characters_source=lambda: str(source))
    return manager, seed, get_earlier_seed_characters(locale, seed)


@pytest.mark.unit
@pytest.mark.parametrize("locale", DEFAULT_USER_NAMES)
def test_the_earlier_seed_is_rebuilt_exactly(locale):
    # Red after editing a seed? Record the replaced value in _EARLIER_SEED_VALUES.
    _, _, earlier = _seed_manager(locale)
    text = json.dumps(earlier, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(text.encode()).hexdigest() == EARLIER_SEED_SHA256[locale]
    user = earlier["主人"]
    assert (user["档案名"], get_character_nickname(user)) == EARLIER_USER_NAMES[locale]


@pytest.mark.unit
@pytest.mark.parametrize("locale", DEFAULT_USER_NAMES)
def test_recovery_still_prefers_user_data_over_an_earlier_seed(locale):
    manager, _, earlier = _seed_manager(locale)
    recovered = deepcopy(earlier)
    recovered["主人"]["档案名"] = "小明"
    recovered["猫娘"]["YUI"]["voice_id"] = "my-voice"
    untouched = deepcopy(earlier)
    merged = _merge_characters_payloads(manager, recovered, earlier, preserve_current_only_defaults=False)

    assert merged["主人"] == recovered["主人"]
    assert merged["猫娘"]["YUI"] == recovered["猫娘"]["YUI"]
    assert earlier == untouched
    assert earlier in list(_iter_pristine_characters_payloads(manager))


@pytest.mark.unit
@pytest.mark.parametrize("locale", DEFAULT_USER_NAMES)
def test_a_profile_mixing_both_seeds_is_the_users(locale):
    manager, seed, earlier = _seed_manager(locale)
    current = deepcopy(earlier)
    nickname_key = next(key for key in current["主人"] if key != "档案名" and current["主人"][key] == EARLIER_USER_NAMES[locale][1])
    current["主人"][nickname_key] = EARLIER_USER_NAMES[locale][0]
    line_key = next(key for key, value in seed["猫娘"]["YUI"].items() if isinstance(value, str) and value != earlier["猫娘"]["YUI"][key])
    current["猫娘"]["YUI"][line_key] = seed["猫娘"]["YUI"][line_key]
    recovered = deepcopy(earlier)
    recovered["主人"]["档案名"] = "小明"
    recovered["猫娘"]["YUI"]["voice_id"] = "my-voice"
    merged = _merge_characters_payloads(manager, recovered, current, preserve_current_only_defaults=False)

    assert merged["主人"] == current["主人"]
    assert merged["猫娘"]["YUI"] == current["猫娘"]["YUI"]
    assert current not in list(_iter_pristine_characters_payloads(manager))


@pytest.mark.unit
def test_the_fallback_profile_of_the_previous_release_counts_as_untouched():
    manager, _, _ = _seed_manager("zh-CN")
    old = get_localized_default_characters("en")
    reserved = old["猫娘"]["test"]["_reserved"]
    reserved["system_prompt"] = reserved["system_prompt"].replace("default neko traits", "default catgirl traits")
    pristine = list(_iter_pristine_characters_payloads(manager))
    assert old != get_localized_default_characters("en")
    assert old in pristine
    reserved["system_prompt"] += " She is quiet."
    assert old not in pristine
