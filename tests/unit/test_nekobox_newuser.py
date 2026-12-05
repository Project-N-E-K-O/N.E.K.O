"""The nekobox simulated user as a new user: how she came to have the companion, and the press tool."""
from __future__ import annotations

import pytest

from tests.nekobox.simuser import simulated_user as su
from tests.nekobox.simuser import tools
from tests.nekobox.simuser.persona import INSTALL_DAY, Install, PersonaError, load_persona, parse_persona


def _persona(install=None, **persona_overrides):
    persona_raw = {
        "id": "mini",
        "profile": {"profile_name": "A", "gender": "f", "nickname": "A"},
        "card": "card",
        "speaking_style": ["short"],
        "stable_facts": [{"id": "p-job", "text": "works in a shop", "kind": "work"}],
        **persona_overrides,
    }
    if install is not None:
        persona_raw["install"] = install
    calendar_raw = {
        "persona": "mini",
        "starts_on_weekday": 2,
        "days": [{"day": 1, "mood": "ok", "events": [
            {"id": "d1-m", "time": "morning", "share": "normal", "summary": "s",
             "facts": [{"id": "d1-m-1", "kind": "event", "text": "missed the bus"}]},
        ]}],
    }
    return parse_persona(persona_raw, calendar_raw)


# ------------------------------------------------------------------- persona


def test_the_shipped_persona_installs_the_companion_on_the_first_day():
    persona = load_persona("xiaoman")
    assert isinstance(persona.install, Install)
    assert "笔记本" in persona.install.device and "试试" in persona.install.why
    # Every calendar written for her starts on the day she installs it.
    assert INSTALL_DAY == 1 and persona.days[0].day == INSTALL_DAY
    assert load_persona("xiaoman", calendar="xiaoman_corrections").install == persona.install


def test_install_is_checked_when_it_is_there_and_may_be_absent():
    assert _persona().install is None
    assert _persona({"day": 1, "why": " w ", "device": " d "}).install == Install(why="w", device="d")
    with pytest.raises(PersonaError, match="must be 1"):
        _persona({"day": 2, "why": "w", "device": "d"})
    with pytest.raises(PersonaError, match="needs 'why' and 'device'"):
        _persona({"day": 1, "why": "w", "device": ""})
    with pytest.raises(PersonaError, match="is an object"):
        _persona({"day": 1, "why": "w", "device": "d", "when": "monday"})
    with pytest.raises(PersonaError, match="is an object"):
        _persona("monday")


# -------------------------------------------------------------- system prompt


def test_she_starts_as_a_new_user_and_nothing_about_later_is_decided_for_her():
    # A way of writing her of its own (version 5, after the world's side took 3 and 4): runs written
    # another way are not compared.
    assert su.WRITING_VERSION >= 5
    persona = load_persona("xiaoman")
    prompt = su.build_system_prompt(persona, character_name="奈奈")
    # No longer a familiar chat partner from the start (owner, 12-05: start from the new-user stage).
    assert "熟悉的聊天对象" not in prompt
    assert "# 你和这个软件" in prompt
    assert "你是第一次坐到电脑前要用它的时候才装上的" in prompt
    # Not tied to a day: her first moment may come after day 1, and it is then that she installs it.
    assert "第 1 天" not in su.install_text(persona)
    assert persona.install.why in prompt and persona.install.device in prompt
    assert "没用过这类东西" in prompt and "试试看" in prompt and "完全不知道你是谁" in prompt
    # Whether she warms to it or keeps it is hers to find out, not written down.
    assert "没有人替你定" in prompt
    for decided in ("越来越", "会喜欢", "会留下", "离不开"):
        assert decided not in prompt


def test_she_is_told_what_the_software_can_do_and_left_to_use_it_as_she_likes():
    prompt = su.build_system_prompt(load_persona("xiaoman"), character_name="奈奈")
    assert su.FEATURES_TEXT in prompt
    # The first batch only (owner, 12-05): icebreaker and presets, recommendations and songs, settings cards.
    for feature in ("开场白", "挑一种性格", "推荐的视频", "一首歌", "改改自己的习惯", "只这一次"):
        assert feature in su.FEATURES_TEXT, feature
    # How to press is told only while she has the tool to press with.
    assert ("用 press 点" in su.FEATURES_TEXT) == ("press" in tools.TOOL_NAMES)
    for not_now in ("小游戏", "一起看", "串门", "提醒", "操作电脑"):
        assert not_now not in su.FEATURES_TEXT, not_now
    # No quota: whether and when is hers.
    assert "没人规定你要用" in su.FEATURES_TEXT
    for quota in ("至少", "每天要", "配额", "必须"):
        assert quota not in su.FEATURES_TEXT, quota
    # Nothing is ever played or shown: she knows, so she does not talk about a song she "heard".
    assert "静音" in su.FEATURES_TEXT and "只知道标题" in su.FEATURES_TEXT


def test_the_install_line_says_why_and_on_what_and_works_without_an_install():
    assert su.install_text(_persona()).startswith("你是第一次坐到电脑前要用它的时候才装上的。")
    text = su.install_text(_persona({"day": 1, "why": "朋友推荐", "device": "台式机"}))
    assert text.startswith("你是第一次坐到电脑前要用它的时候才装上的，装在台式机上。为什么装：朋友推荐。")
    assert text.endswith(su.NEW_USER_TEXT)


def test_the_install_is_part_of_what_she_is_shown_before_anything_happens():
    plain = _persona()
    installed = _persona({"day": 1, "why": "w", "device": "d"})
    assert su.prompt_digest(plain, character_name="N") != su.prompt_digest(installed, character_name="N")


# --------------------------------------------------------------------- press


def test_press_names_what_she_presses_by_its_label_and_is_one_of_her_tools():
    assert tools.PRESS["name"] == "press" and tools.PRESS["parameters"]["required"] == ["button"]
    assert tools.PRESS["parameters"]["additionalProperties"] is False
    assert tools.FEATURE_TOOLS == [tools.PRESS]
    # The engine carries it out, so she is offered it, and told how to use it.
    assert tools.TOOLS[-1] is tools.PRESS and "press" in tools.TOOL_NAMES
    assert "用 press 点" in su.FEATURES_TEXT
    for written, label in (
        ({"button": "b3"}, "b3"), ({"button": "[b3]"}, "b3"), ({"button": " B3 "}, "b3"),
        ({"button": "【b12】"}, "b12"), ({"button": 3}, "b3"), ({"button": "3"}, "b3"),
        ({"button": "[b7] 只这一次"}, "b7"), ({"button": "b7 只这一次"}, "b7"),
        ({"button": True}, ""), ({"button": None}, ""), ({}, ""), ({"button": ["b3"]}, ""),
    ):
        assert tools.read_press(written) == label, written


def test_a_press_call_is_read_like_her_other_calls():
    output = [{"type": "function_call", "call_id": "c1", "name": "press", "arguments": '{"button": "[b2]"}'}]
    (call,) = tools.function_calls(output)
    assert call.name == "press" and tools.read_press(call.args) == "b2"
