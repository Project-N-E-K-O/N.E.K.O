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

"""Minigames, theater and watch-together word prompts for whoever is playing.

Yui (female) is the selected character throughout and Ren (male) is the one playing,
so text that follows the selected character instead of the playing one shows up here.
"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from config.prompts import prompts_badminton as badminton
from config.prompts import prompts_drawing_guess as drawing
from config.prompts import prompts_galgame as galgame
from config.prompts import prompts_minigame_common as common
from config.prompts import prompts_minigame_route as route
from config.prompts import prompts_soccer as soccer
from config.prompts._gender import current_prompt_gender, prompt_character, record_character_genders
from main_logic.watch_together import caption_reader
from main_logic.watch_together.engine import Engine
from main_routers.game_router import _runtime_chat, drawing_guess, postgame, pregame, route_lifecycle
from main_routers.game_router import runtime as game_runtime
from services.theater import numeric_v2_actor as actor
from services.theater import numeric_v2_evaluator as evaluator
from services.theater.stage_media import scene_media
from tests.unit.test_game_router import _FakeRequest
from tests.unit.test_theater_numeric_v2_author_entry_plan import _case

LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
DRAWING_KEYS = ("ai_drawing_ready", "user_correct", "user_wrong", "guess_timeout", "ai_correct", "ai_wrong", "chat_fallback")


@pytest.fixture(autouse=True)
def _ren_plays_while_yui_is_selected():
    record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")


# Each getter, and the languages whose wording depends on the card.
GETTERS = {
    "soccer system": (soccer.get_soccer_system_prompt, {"ru", "es", "pt"}),
    "soccer quick lines": (soccer.get_soccer_quick_lines_prompt, set(LANGS) - {"en"}),
    "soccer pregame": (soccer.get_soccer_pregame_context_prompt, {"en", "ru", "es", "pt"}),
    "badminton quick lines": (badminton.get_badminton_quick_lines_prompt, {"pt"}),
    "badminton pregame": (badminton.get_badminton_pregame_context_prompt, {"en", "ru", "es", "pt"}),
    "author host": (common.get_author_managed_dialogue_host_prompt, {"pt"}),
    "archive highlighter": (route.get_game_archive_memory_highlighter_system_prompt, {"es", "pt"}),
    "archive source": (route.get_game_archive_highlight_source_labels, {"zh", "zh-TW"}),
    "archive summary": (route.get_game_archive_memory_summary_labels, {"zh", "zh-TW"}),
    "archive fallback": (route.get_game_archive_fallback_highlight_labels, {"ru"}),
    "postgame context": (route.get_game_postgame_context_labels, {"ru"}),
    "postgame nudge": (route.get_game_postgame_realtime_nudge_labels, {"ru"}),
    "recent history": (route.get_game_recent_history_message_labels, {"zh", "zh-TW", "pt"}),
    "dialog lines": (route.get_game_dialog_memory_line_labels, {"zh", "zh-TW", "pt"}),
    "galgame without a name": (galgame.get_galgame_option_generation_prompt, set(LANGS) - {"en"}),
    "drawing fallback": (
        lambda lang: [drawing.get_drawing_guess_fallback_line({"zh": "zh-CN"}.get(lang, lang), key) for key in DRAWING_KEYS],
        {"ru"},
    ),
}


@pytest.mark.parametrize("name", GETTERS)
def test_getters_settle_the_wording_for_the_playing_character(name):
    getter, gendered_langs = GETTERS[name]
    for lang in LANGS:
        with prompt_character("Ren"):
            male = json.dumps(getter(lang), ensure_ascii=False)
        female = json.dumps(getter(lang), ensure_ascii=False)
        assert "⟦" not in male + female
        assert (male != female) is (lang in gendered_langs), lang


def _playing(**extra) -> dict:
    return {"lanlan_name": "Ren", **extra}


_PREGAME = {"game_type": "g", "session_id": "s", "character_name": "Ren", "neko_initiated": False, "neko_invite_text": ""}
ENTRIES = {
    "chat": (_runtime_chat, "_run_game_chat", "_chat", ("soccer", "s", {"kind": "steal"}), {"character_name": "Ren"}),
    # External voice and the postgame bubble name the character only on the event.
    "chat, name on the event": (_runtime_chat, "_run_game_chat", "_chat", ("soccer", "s", _playing(kind="user-voice")), {}),
    "soccer pregame": (pregame, "_build_soccer_pregame_context", "_pregame", (), _PREGAME),
    "badminton pregame": (pregame, "_build_badminton_pregame_context", "_pregame", (), _PREGAME),
    "postgame delivery": (postgame, "_deliver_game_postgame", "_svc", ("soccer", "s", "Ren", {}, {}), {}),
    "context organizer": (route_lifecycle, "_run_game_context_organizer_task", "_organizer", (_playing(), []), {}),
    "drawing, her turn": (drawing_guess, "_drawing_guess_ai_draw_locked", "_rounds", ({}, _playing(), "ru"), {}),
    "drawing, input": (drawing_guess, "_handle_drawing_guess_input_payload_locked", "_turns", ({}, _playing(), "ru", "a cat"), {}),
    "drawing, timeout": (
        drawing_guess, "_handle_drawing_guess_timeout_payload", "_turns", (), {"data": {}, "session": _playing(), "locale": "ru"},
    ),
    "drawing, vision": (
        drawing_guess, "_run_drawing_guess_vision_turn", "_turns", (),
        {"session": _playing(), "locale": "ru", "character_name": "Ren", "image_data_url": "", "user_hint": ""},
    ),
}


@pytest.mark.parametrize("name", ENTRIES)
async def test_game_entry_points_render_for_the_playing_character(name, monkeypatch):
    module, entry, service, args, kwargs = ENTRIES[name]
    seen = []

    async def service_call(*_args, **_kwargs):
        seen.append(current_prompt_gender())

    monkeypatch.setattr(getattr(module, service), entry, service_call)
    await getattr(module, entry)(*args, **kwargs)
    assert seen == ["male"]
    assert current_prompt_gender() == "female"


async def test_ending_a_route_archives_it_for_the_character_who_played(monkeypatch):
    seen = []

    async def inner(state, *, reason):
        seen.append((reason, current_prompt_gender()))
        return {"game_session_closed": True, "debug_log_ended": True}

    # The exit flow runs in its own task, often while another character is already selected.
    monkeypatch.setattr(postgame, "_finalize_game_route_state_inner", inner)
    await postgame._finalize_game_route_state(_playing(), reason="character_switch")
    assert seen == [("character_switch", "male")]


@pytest.mark.parametrize(("game_type", "male", "female"), [
    ("badminton", "imediata do Ren", "imediata da Ren"),
    ("soccer", "Tom de neko", "Tom de garota gato"),
])
async def test_quick_lines_and_their_cache_follow_the_card(game_type, male, female, monkeypatch):
    systems = []

    class _LLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def ainvoke(self, messages):
            systems.append(messages[0].content)
            return SimpleNamespace(content='{"line_in": ["ok"], "steal": ["ok"]}')

    async def make_llm(*_args, **_kwargs):
        return _LLM()

    info = {"lanlan_name": "Ren", "character_prompt": "p", "user_language": "pt", "model": "m", "base_url": "u", "api_key": "k"}
    monkeypatch.setattr(game_runtime, "_get_current_character_info", lambda: {"lanlan_name": "Yui"})
    monkeypatch.setattr(game_runtime, "_get_character_info", lambda name=None: dict(info))
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", make_llm)
    game_runtime._badminton_quick_lines_cache.clear()

    async def ask():
        payload = {"lanlan_name": "Ren", "session_id": "s", "mode": "duel", "i18n_language": "pt"}
        assert (await game_runtime.game_quick_lines(game_type, _FakeRequest(payload)))["ok"] is True

    await ask()
    record_character_genders({"Ren": "female"}, "Yui")
    await ask()
    game_runtime._badminton_quick_lines_cache.clear()
    assert [male in systems[0], female in systems[0]] == [True, False]
    # Lines written for the male card are not served to the same card after it changed.
    assert [male in systems[1], female in systems[1]] == [False, True]


def test_theater_prompts_follow_the_character_on_stage():
    engine, session = _case()

    def review(name):
        cast = replace(session, catgirl_binding={**session.catgirl_binding, "catgirl_name": name})
        return evaluator._build_player_action_review_messages(
            engine, cast, player_input="嗯。", actor_performance={"performance": "好。"}, transition_outcome=None,
            public_destination_quote="", confirmed_acceptance=False, confirmed_silent_acceptance="",
        )[0].content

    def opening(name):
        return actor._opening_messages(engine, "谨慎。", name, "哥哥", max_tokens=10000)[0].content

    for build, male, female in ((review, "‘你’或‘他’", "‘你’或‘她’"), (opening, "不写‘他说’", "不写‘她说’")):
        assert male in build("Ren") and female not in build("Ren")
        assert female in build("Yui") and male not in build("Yui")
        assert "⟦" not in build("Ren") + build("Yui")


@pytest.mark.parametrize("male_name", ["Ren", "R" * 60])
def test_illustrations_are_drawn_for_the_character_on_stage(tmp_path, male_name):
    from services.theater.stage_media.service import StageMediaService

    record_character_genders({male_name: "male", "Yui": "female"}, "Yui")
    service = StageMediaService(lambda: SimpleNamespace(app_docs_dir=str(tmp_path)))
    service.log = lambda text: None
    service.source_allows = lambda what: True
    jobs, systems = [], []
    service._start_worker = lambda run, args: jobs.append((run, args)) or True
    service._cg_image = lambda *args: None

    def model(messages, **_kwargs):
        systems.append(messages[0]["content"])
        return '{"prompt": "p", "check": "c"}'

    service._call_real_model = model
    request = {"line": "hello", "scene": "hall", "cg": {"kind": "event", "show": "waves", "because": "b"}}
    keys = [service.cg_start(dict(request, heroine=name))[1]["key"] for name in (male_name, "Yui")]
    for run, args in jobs:
        # A worker thread starts without the request's context.
        worker = threading.Thread(target=run, args=args)
        worker.start()
        worker.join()
    male, female = systems
    assert "The hero is the character" in male and "what he holds), never invent his hair" in male
    assert "The heroine is the character" in female and "what she holds), never invent her hair" in female

    def key(name, gender):
        return scene_media.cg_cache_key("hall", [], "hello", "event", "waves", "b", name, gender)

    assert keys == [key(male_name[:40], "male"), key("Yui", "female")]
    # A card that turns male gets its own pictures; everyone else keeps the ones already drawn.
    assert key("Yui", "male") != key("Yui", "female") == key("Yui", "")


async def test_watch_together_directors_follow_the_character_watching(tmp_path, monkeypatch):
    seen = []

    async def completion(_cfg, system, *_args, **_kwargs):
        seen.append(system)

    monkeypatch.setattr(caption_reader, "structured_json_completion", completion)
    for name in ("Ren", "Yui"):
        await caption_reader.review(
            cfg={}, persona="p", character=name, language="en", lines=("one thing", "another thing"),
            length="brief", job={}, before_request=lambda: True,
        )
        seen.append(Engine(tmp_path, None, name).director_prompt)
    assert ["猫猫的反应导演" in text for text in seen] == [True, True, False, False]
    assert ["猫娘的反应导演" in text for text in seen] == [False, False, True, True]
