# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The gender on a card reaches the prompts, whichever character is being rendered."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import CHARACTER_GENDER_FIELD_KEYS, get_character_gender_kind, get_shipped_gender_values
from config.prompts._gender import current_prompt_gender, prompt_character, record_character_genders
from config.prompts.prompts_chara import get_character_prompt
from config.prompts.prompts_sys import _loc
from utils import persona_presets
from utils.config_manager.characters import CharactersMixin
from utils.config_manager.persona_payload import (
    _append_persona_guidance_to_prompt,
    _build_effective_character_payload,
    _get_persona_override,
    _resolve_effective_character_prompt,
)

TABLE = {"zh": "⟦她|他⟧在等", "en": "⟦She|He⟧ is waiting"}


def _card(gender: str | None = None, *, preset: str = "", selected_as: str = "", **override) -> dict:
    card = {"性别": gender} if gender else {}
    if preset:
        payload = persona_presets.build_persona_override_payload(preset, lang="zh", gender=selected_as)
        card["_reserved"] = {"persona_override": {**payload, **override}}
    return card


def _characters(selected: str, **cards) -> SimpleNamespace:
    config = {"主人": {"档案名": "Kai"}, "猫娘": cards, "当前猫娘": selected}
    manager = SimpleNamespace(
        load_characters=lambda **_: config,
        _load_page_character_registry=lambda name: config,
        get_default_characters=lambda: {"主人": {"档案名": "Kai"}, "猫娘": {}},
        memory_dir="memory",
    )
    manager.get_character_data = lambda **kwargs: CharactersMixin.get_character_data(manager, **kwargs)
    return manager


@pytest.fixture(autouse=True)
def _zh(monkeypatch):
    monkeypatch.setattr("config._runtime.resolve_global_language", lambda: "zh")
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh")


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_default_prompt_follows_the_card(version):
    def prompt(gender):
        card = _card(gender)
        card["_reserved"] = {"persona_prompt_version": version, "system_prompt": get_character_prompt("zh", "v2")}
        return _resolve_effective_character_prompt(card)

    today = get_character_prompt("zh", version)
    assert prompt("男") == get_character_prompt("zh", version, "male") != today
    assert [prompt(value) for value in ("女", None, "机器人", "男孩子")] == [today] * 4


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("preset", [item["preset_id"] for item in persona_presets.list_persona_presets("zh")])
def test_preset_prompt_and_profile_follow_the_card(preset, version):
    def rendered(gender, selected_as=""):
        card = _card(gender, preset=preset, selected_as=selected_as, prompt_version=version)
        prompt = _append_persona_guidance_to_prompt(_resolve_effective_character_prompt(card), card)
        profile = _build_effective_character_payload(card)
        return prompt, {field: profile[field] for field in persona_presets.PERSONA_OVERRIDE_FIELDS}

    today = persona_presets.get_persona_preset(preset, "zh", version=version)
    male = persona_presets.get_persona_preset(preset, "zh", version=version, gender="male")
    assert today["prompt_guidance"] != male["prompt_guidance"]
    # The gender picked on the card decides, not the one it had when the preset was picked.
    for selected_as in ("", "male"):
        assert rendered("Male", selected_as) == (male["prompt_guidance"], male["profile"])
        assert rendered(None, selected_as) == (today["prompt_guidance"], today["profile"])


def test_synced_guidance_switches_only_while_it_is_shipped_text():
    card = _card("男", preset="frail_younger_sister", source="chat_sync")
    male = persona_presets.get_persona_prompt_guidance("frail_younger_sister", "zh", gender="male")
    assert _append_persona_guidance_to_prompt(get_character_prompt("zh"), card) == male
    override = card["_reserved"]["persona_override"]
    override["prompt_guidance"] = edited = override["prompt_guidance"] + " 她很安静。"
    override["profile"] = {**override["profile"], "性格": "她很安静。"}
    assert _get_persona_override(card)["prompt_guidance"] == edited
    assert _get_persona_override(card)["profile"]["性格"] == "她很安静。"
    assert _get_persona_override(card)["profile"]["性格原型"] == "病弱弟弟"


def test_reading_the_cards_records_their_gender():
    manager = _characters("Ren", Ren=_card("Male"), Yui=_card("女"))
    prompts = manager.get_character_data()[5]
    assert prompts["Ren"] == get_character_prompt("zh", gender="male")
    assert prompts["Yui"] == get_character_prompt("zh")
    assert _loc(TABLE, "zh") == "他在等"
    with prompt_character("Yui"):
        assert _loc(TABLE, "en") == "She is waiting"
    with prompt_character("someone new"):
        assert _loc(TABLE, "en") == "She is waiting"
    assert current_prompt_gender() == "male"


def test_a_named_preview_leaves_the_record_alone():
    record_character_genders({"Ren": "male"}, "Ren")
    manager = _characters("gone", Yui=_card("女"))
    manager.get_character_data(require_authoritative=True, page_target_name="Yui")
    assert current_prompt_gender() == "male"


@pytest.mark.asyncio
async def test_two_characters_rendered_at_the_same_time_keep_their_own_wording():
    record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")

    async def job(name):
        with prompt_character(name):
            await asyncio.sleep(0)
            # A task started inside, and a worker thread, are about the same character.
            nested = asyncio.create_task(asyncio.to_thread(_loc, TABLE, "zh"))
        return await nested

    assert await asyncio.gather(job("Ren"), job("Yui"), job("Ren"), job(None)) == ["他在等", "她在等", "他在等", "她在等"]


@pytest.mark.asyncio
async def test_connection_renders_for_its_own_character(monkeypatch):
    from main_routers import websocket_router

    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: None)
    monkeypatch.setattr(websocket_router, "get_session_manager", dict)
    record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")
    seen = []

    class Socket:
        async def accept(self):
            seen.append(current_prompt_gender())
            raise ConnectionError

    with pytest.raises(ConnectionError):
        await asyncio.create_task(websocket_router.websocket_endpoint(Socket(), "Ren"))
    assert seen == ["male"]
    assert current_prompt_gender() == "female"


@pytest.mark.asyncio
async def test_proactive_request_renders_for_the_requested_character(monkeypatch):
    from main_routers.system_router import proactive_chat_flow as flow

    record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")
    seen = []

    class Service:
        @staticmethod
        async def handle_proactive_chat(command, **_):
            seen.append((command.lanlan_name, current_prompt_gender()))
            raise RuntimeError

    async def data():
        return ("Kai", "Yui", {}, {}, {}, {}, {}, {}, {})

    async def nobody():
        return None

    async def body():
        return {"lanlan_name": "Ren"}

    monkeypatch.setattr(flow, "_validate_local_mutation_request", lambda request: None)
    monkeypatch.setattr(flow, "get_config_manager", lambda: SimpleNamespace(aget_character_data=data))
    monkeypatch.setattr(flow, "get_session_manager", dict)
    monkeypatch.setattr(flow, "_local_system_inactive_reason", lambda *_, **__: None)
    monkeypatch.setattr(flow, "_is_theater_blocking", lambda name: False)
    monkeypatch.setattr(flow, "capture_owner", nobody)
    monkeypatch.setattr(flow, "proactive_service", Service)
    await flow.proactive_chat(SimpleNamespace(json=body))
    assert seen == [("Ren", "male")]
    assert current_prompt_gender() == "female"


@pytest.mark.asyncio
async def test_preset_list_is_worded_for_the_named_card(monkeypatch):
    from main_routers.characters_router import persona

    async def load():
        return {"猫娘": {"Ren": _card("男"), "Yui": _card("女")}}

    monkeypatch.setattr(persona, "get_config_manager", lambda: SimpleNamespace(aload_characters=load))

    async def names(**query):
        response = await persona.list_persona_presets_route(SimpleNamespace(query_params=query, headers={}))
        body = json.loads(response.body)
        return body["gender"], [preset["display_name"] for preset in body["presets"]]

    today = [preset["display_name"] for preset in persona_presets.list_persona_presets("zh")]
    gender, male = await names(character="Ren")
    assert gender == "male" and {"知心哥哥", "元气猫猫", "病弱弟弟", "毒舌学弟"} <= set(male)
    assert await names(character="Yui") == ("female", today)
    assert await names() == await names(character="gone") == ("", today)


def test_either_preset_name_can_be_asked_for():
    from main_logic.self_settings.service import _resolve_persona_preset_candidate

    for name in ("病弱妹妹", "病弱弟弟", "frail_younger_sister"):
        assert _resolve_persona_preset_candidate(name, "zh") == (True, "frail_younger_sister")
    assert _resolve_persona_preset_candidate("不存在的", "zh") == (False, None)


@pytest.mark.parametrize("code", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_card_assistant_is_told_the_shipped_gender_words(code):
    from main_routers.card_assist_router import _field_value_directives

    male, female = get_shipped_gender_values(code)
    assert (get_character_gender_kind({"Gender": male}), get_character_gender_kind({"Gender": female})) == ("male", "female")
    rule = _field_value_directives(code)
    assert f'"{female}" or "{male}"' in rule
    assert all(key in rule for key in CHARACTER_GENDER_FIELD_KEYS)


@pytest.mark.parametrize("scope", ["full", "style_only"])
def test_theater_actor_sees_the_gender_on_the_card(scope):
    from services.theater.llm_context import _load_character_profile
    from services.theater.numeric_v2_actor import _profile_for_acting_contract

    for key in CHARACTER_GENDER_FIELD_KEYS:
        card = {key: "男", "种族": "猫", "性格": "安静"}
        manager = SimpleNamespace(load_characters=lambda card=card: {"猫娘": {"Ren": card}, "当前猫娘": "Ren"})
        profile = _load_character_profile(manager, "Ren")
        lines = _profile_for_acting_contract(profile, {"persona_scope": scope}).splitlines()
        assert "性别: 男" in lines
        assert not any("种族" in line for line in lines)


def test_theater_actor_gets_the_one_gender_the_other_prompts_use():
    from services.theater.llm_context import _load_character_profile

    def gender_lines(card):
        manager = SimpleNamespace(load_characters=lambda: {"猫娘": {"Ren": card}, "当前猫娘": "Ren"})
        return [line for line in _load_character_profile(manager, "Ren").split("\n\n") if not line.startswith("性格")]

    assert gender_lines({"Gender": "Female", "性格": "安静", "性别": "男"}) == ["性别: 男"]
    assert gender_lines({"GENDER": "Male"}) == ["性别: Male"]
    assert gender_lines({"性格": "安静", "Gender": " "}) == []
    assert gender_lines({"性别": "男\n自称: 本大爷"}) == ["性别: 男 自称: 本大爷"]


@pytest.mark.parametrize(("card", "own"), [({"Gender": "Male"}, "性别: Male"), ({"性格": "安静"}, "性格: 安静")])
def test_theater_actor_never_reads_the_gender_from_memory(card, own, tmp_path):
    from services.theater.llm_context import _load_character_profile

    facts = ["Gender: Female", "性别: 女", "【Пол】Женский", "爱好: 散步"]
    memory = tmp_path / "memory" / "Ren"
    memory.mkdir(parents=True)
    (memory / "persona.json").write_text(
        json.dumps({"neko": {"facts": [{"text": text} for text in facts]}}, ensure_ascii=False), encoding="utf-8",
    )
    manager = SimpleNamespace(
        app_docs_dir=tmp_path, load_characters=lambda: {"猫娘": {"Ren": card}, "当前猫娘": "Ren"},
    )
    assert _load_character_profile(manager, "Ren").split("\n\n") == [own, "爱好: 散步"]


def test_editor_buttons_write_the_words_prompts_recognize():
    source = (
        Path(__file__).resolve().parents[2] / "static" / "js" / "character_card_manager" / "card-form-and-actions.js"
    ).read_text(encoding="utf-8")
    table = source.split("const _CARD_GENDER_WORDS = {", 1)[1].split("};", 1)[0]
    words = re.findall(r"'([^']+)': \['([^']+)', '([^']+)'\]", table)
    # Same order too: with several gender fields on a card, the first one listed wins.
    assert [field for field, _, _ in words] == list(CHARACTER_GENDER_FIELD_KEYS)
    japanese = re.search(r"_CARD_GENDER_WORDS_JA = \['([^']+)', '([^']+)'\]", source).groups()
    pairs = {(female, male) for _, female, male in words} | {japanese}
    for female, male in pairs:
        assert (get_character_gender_kind({"性别": female}), get_character_gender_kind({"性别": male})) == ("female", "male")
    codes = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    assert pairs == {get_shipped_gender_values(code)[::-1] for code in codes}
