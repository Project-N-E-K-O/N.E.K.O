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


# -- Work started from outside a character's own connection --


@pytest.fixture
def ren_next_to_selected_yui():
    record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")


@pytest.mark.asyncio
async def test_what_a_session_manager_starts_is_about_its_own_character(monkeypatch, ren_next_to_selected_yui):
    from main_logic.core import proactive
    from main_logic.core.context_append import ContextAppendMixin

    async def seen():
        return current_prompt_gender()

    manager = SimpleNamespace(lanlan_name="Ren", _bg_tasks=set())
    callbacks = SimpleNamespace(trigger_agent_callbacks=seen)
    monkeypatch.setattr(
        proactive.ProactiveDeliveryCoordinator, "for_manager", lambda _: SimpleNamespace(callbacks=callbacks),
    )
    assert await ContextAppendMixin._fire_task(manager, seen()) == "male"
    assert await proactive.ProactiveMixin.trigger_agent_callbacks(manager) == "male"
    assert current_prompt_gender() == "female"


def test_toolkit_description_is_worded_for_the_managers_character(ren_next_to_selected_yui):
    from main_logic.toolkit.registry import build_description

    first = [build_description("es", manager).splitlines()[0] for manager in (SimpleNamespace(lanlan_name="Ren"), None)]
    assert ["tú mismo;" in line for line in first] == [True, False]
    assert ["tú misma;" in line for line in first] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize(("event_type", "handler"), [
    ("self_settings_turn_check", "main_logic.self_settings.turn_check.handle_self_settings_turn_check_event"),
    ("builtin_turn_check", "main_logic.toolkit.turn_check.handle_builtin_turn_check_event"),
])
async def test_turn_check_follow_up_is_about_the_checked_character(
    monkeypatch, ren_next_to_selected_yui, event_type, handler,
):
    from app.main_server import character_runtime

    async def handle(event, **_):
        return current_prompt_gender()

    monkeypatch.setattr(handler, handle)
    assert await (await character_runtime._handle_agent_event({"event_type": event_type, "lanlan_name": "Ren"})) == "male"
    assert current_prompt_gender() == "female"


@pytest.mark.asyncio
async def test_setting_card_is_answered_for_its_own_character(monkeypatch, ren_next_to_selected_yui):
    from main_logic.self_settings import cards
    from main_routers import agent_router

    seen = []

    async def answer_card(task_id, **_):
        seen.append(current_prompt_gender())
        return {"success": True, "outcome": "accepted"}

    monkeypatch.setattr(cards, "answer_card", answer_card)
    monkeypatch.setattr(agent_router, "get_session_manager", dict)
    await agent_router._answer_self_settings_card(cards.make_task_id("Ren", "ss-1"), {"choice": "once"})
    assert seen == ["male"]


@pytest.mark.parametrize(("name", "gender"), [("Ren", "male"), ("Yui", "female"), ("someone new", "")])
def test_preset_card_says_the_gender_of_its_character(ren_next_to_selected_yui, name, gender):
    from main_logic.self_settings import cards

    _, card = cards.create_card(
        character_name=name, lang="zh", setting_key="character.persona_preset", risk="persona", via="tool",
        target_name=name, target_value="frail_younger_sister", old_value=None, restarts_session=True,
        clears_recent_history=True, conflict_warnings=[],
        diffs=[{"field": "character.persona_preset", "before": None, "after": "frail_younger_sister"}], short_summary="",
    )
    cards.reset_for_tests()
    assert card.question["detail"]["setting_change"]["target_gender"] == gender


@pytest.mark.asyncio
async def test_preset_history_keeps_the_gender_of_a_renamed_character(monkeypatch):
    from main_logic.self_settings import service

    def card(uid, gender):
        return {**_card(gender), "_reserved": {"character_uid": uid}}

    async def load():
        # Ren is called Leo now, and somebody else took the name.
        return {"猫娘": {"Leo": card("u1", "男"), "Ren": card("u2", "女")}}

    def change(uid, key="character.persona_preset"):
        return {"setting_key": key, "lanlan_name": "Ren", "metadata": {"character_uid": uid} if uid else None}

    monkeypatch.setattr(service, "_get_config_manager", lambda: SimpleNamespace(aload_characters=load))
    changes = [change("u1"), change("u2"), change("gone"), change(None), change("u1", "character.voice_id")]
    await service.add_preset_change_genders(changes)
    assert [item.get("target_gender") for item in changes] == ["male", "female", "", "", None]

    # A damaged characters file does not take the history down with it.
    async def damaged():
        return {"猫娘": ["Ren"]}

    monkeypatch.setattr(service, "_get_config_manager", lambda: SimpleNamespace(aload_characters=damaged))
    changes = [change("u1")]
    await service.add_preset_change_genders(changes)
    assert changes[0]["target_gender"] == ""


def test_visit_prompts_are_worded_for_the_visiting_character(ren_next_to_selected_yui):
    from config.prompts import prompts_visit as visit

    def built(name):
        return (
            visit.build_visit_diary_prompt(name, "", "ru"),
            visit.build_visit_last_summary_prompt(name, "", "ru"),
            visit.build_visit_direct_invite_question_prompt(
                name=name, persona_text="", peer_display="", memory_block="", lang="pt",
            ),
            visit.build_visit_instructions(
                name, "guest", "es", persona_text="", memory_block="", peer_display="",
            ),
        )

    for text, word in zip(built("Ren"), ("чувствовал,", "завершил,", "convidado e", "Sé tú mismo.")):
        assert word in text
    for text, word in zip(built("Yui"), ("чувствовала,", "завершила,", "convidada e", "Sé tú misma.")):
        assert word in text


def test_running_visit_words_its_notices_for_its_own_character(ren_next_to_selected_yui):
    from services.visit.runtime.talk import TalkMixin

    def prompt(name, side, goodbye):
        visit = SimpleNamespace(
            lanlan_name=name, side=side, lang="ru", last_peer_goodbye=None,
            room=SimpleNamespace(wrap_up=SimpleNamespace(reason="recall")),
        )
        return TalkMixin._prompt_for(visit, None, goodbye)

    assert "Ты пришёл," in prompt("Ren", "guest", False) and "Ты пришла," in prompt("Yui", "guest", False)
    assert "Семья гостя позвала его" in prompt("Ren", "guest", True)
    # On the host side the visitor is somebody else.
    assert "Семья гостьи позвала её" in prompt("Ren", "host", True)


@pytest.mark.asyncio
async def test_visit_persona_is_written_for_its_own_character(monkeypatch, ren_next_to_selected_yui):
    from services.visit import persona

    seen = []

    async def generate(card, *_, **__):
        seen.append((card, current_prompt_gender()))
        return persona.PersonaResult(error="llm_unavailable")

    async def load_context():
        return SimpleNamespace(card={"Ren": "card"}.get, family_names=())

    async def resolve_char_name(uid):
        return "Ren"

    monkeypatch.setattr(persona, "generate_visit_persona", generate)
    monkeypatch.setattr(persona, "_errors", {})
    monkeypatch.setattr(persona, "_hooks", SimpleNamespace(
        load_context=load_context, resolve_char_name=resolve_char_name, lang=lambda: "pt", llm=None, scan_llm=None,
    ))
    # The card was called something else when the button was pressed.
    await persona._regenerate("Yui", "0" * 32, 0)
    assert seen == [("card", "male")]


def test_both_wordings_of_a_tone_label_are_kept_out_of_speech():
    from config.prompts.prompts_activity import get_proactive_intent_leak_labels

    assert {
        "perspectiva de compañera de viaje", "perspectiva de compañero de viaje",
        "perspectiva de companheira de viagem", "perspectiva de companheiro de viagem",
    } <= get_proactive_intent_leak_labels()


@pytest.mark.parametrize(("lang", "words"), [
    ("ru", {"сонная": "сонный", "кошку": "кота"}), ("es", {"gata": "gato"}), ("pt", {"gata": "gato"}),
])
def test_cat_greetings_follow_the_card(lang, words):
    from config.prompts import prompts_proactive as proactive

    def greetings():
        return "\n".join(
            [proactive.get_cat_greeting_prompt(tier, seconds, lang) for tier in ("awake", "nap", "sleep") for seconds in (200, 9000)]
            + [proactive.get_cat_greeting_episode_prompt("awake", 200, lang)]
            + [proactive.get_cat_greeting_episode_scene({"kind": "rested"}, lang)]
        )

    today = greetings()
    record_character_genders({"Ren": "male"}, "Ren")
    male = greetings()
    for female_word, male_word in words.items():
        assert re.search(rf"\b{female_word}\b", today) and not re.search(rf"\b{female_word}\b", male)
        assert re.search(rf"\b{male_word}\b", male) and not re.search(rf"\b{male_word}\b", today)
