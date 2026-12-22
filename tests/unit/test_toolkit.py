# -*- coding: utf-8 -*-
"""The unified ``toolkit`` tool: schema, the per-action acted mark, the
user-turn gate, the music component and the judge's ``builtin`` scope."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tests.static_app_parts import resolve_migrated_part_path
from config.prompts._gender import gendered
from config.prompts.prompts_toolkit import (
    TOOLKIT_COMPONENT_SECTIONS,
    TOOLKIT_PARAM_DESCRIPTIONS,
    TOOLKIT_PREAMBLE,
    TOOLKIT_RESULT_NOTES,
    TOOLKIT_TOOL_NAME,
    toolkit_result_note,
)
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.music_playback import handle_music_playback_state
from main_logic.tool_calling import ToolCall, ToolRegistry
from main_logic.toolkit import music as toolkit_music
from main_logic.toolkit import registry
from tests.static_app_parts import read_path_or_parts

from tests.support.websocket_source_harness import read_websocket_source

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
# o200k tokens of the whole tool definition, JSON envelope included.
# Realtime voice keeps music-only (measured 226-282); offline text adds the
# read-only screen component (measured 369-437). Both keep ~20 tokens headroom.
_TOOLKIT_REALTIME_MAX_TOKENS = {
    "zh": 255, "zh-TW": 265, "en": 240, "ja": 290, "ko": 275, "ru": 265, "es": 250, "pt": 245,
}
_TOOLKIT_MAX_TOKENS = {
    "zh": 415, "zh-TW": 430, "en": 390, "ja": 455, "ko": 435, "ru": 425, "es": 400, "pt": 395,
}


class _FakeWebSocket:
    def __init__(self, *, fail: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail = fail

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("closed")
        self.sent.append(copy.deepcopy(payload))


def _manager(lang: str = "zh") -> ToolCallingMixin:
    mgr = object.__new__(ToolCallingMixin)
    mgr.lanlan_name = "Lan"
    mgr.user_language = lang
    mgr.tool_registry = ToolRegistry()
    mgr._turn_acted_through_tools = False
    mgr._turn_has_spoken = True
    mgr.current_speech_id = "user-1"
    mgr._assistant_turn_speech_id = None
    mgr._toolkit_music_handed_name = None
    mgr._user_turn_serial = 1
    mgr._turn_toolkit_outcomes = []
    mgr._last_closed_turn_toolkit = None
    mgr._toolkit_followup_grant = None
    mgr.session = None
    mgr.websocket = _FakeWebSocket()
    mgr._fire_task = lambda coro: coro.close() if hasattr(coro, "close") else None
    mgr.callbacks = []
    mgr.enqueue_agent_callback = mgr.callbacks.append
    return mgr


def _call(mgr, arguments: dict, *, owner=None):
    return asyncio.run(mgr._on_tool_call(ToolCall(name=TOOLKIT_TOOL_NAME, arguments=arguments, call_id="c1", reply_owner=owner)))


def _resolved(monkeypatch, status: str = "ok", track: dict | None = None):
    async def resolve(song, artist):
        return status, track if track is not None else {
            "name": "晴天", "artist": "周杰伦", "url": "/api/music/play/netease/186016", "cover": "c.jpg",
        }

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)


def _playing(mgr, ws=None):
    handle_music_playback_state(mgr, {
        "state": "playing", "playback_id": "pb-1", "playback_window_id": "w-1",
        "playback_started_at": 1000.0, "track": {"name": "晴天", "artist": "周杰伦"},
    }, websocket=ws)


# ---------------------------------------------------------------- schema and prompts


def test_only_registered_components_and_actions_reach_the_schema():
    from google.genai.types import FunctionDeclaration
    from main_logic.tool_calling import ToolDefinition

    params = registry.build_parameters("en")
    assert params["required"] == ["component", "action"]
    assert params["properties"]["component"]["enum"] == ["music", "screen"]
    assert params["properties"]["action"]["enum"] == ["play", "stop", "status", "overview", "window", "region"]
    assert set(params["properties"]) == {
        "component", "action", "song", "artist", "snapshot_id", "window_id", "region",
    }
    # Flat schema: nothing a provider without oneOf/anyOf support would reject.
    dumped = json.dumps(params)
    assert "oneOf" not in dumped and "anyOf" not in dumped and "allOf" not in dumped

    # Realtime voice omits offline-only components and their parameters completely.
    rt_params = registry.build_parameters("en", include_offline_only=False)
    assert rt_params["required"] == ["component", "action"]
    assert rt_params["properties"]["component"]["enum"] == ["music"]
    assert rt_params["properties"]["action"]["enum"] == ["play", "stop", "status"]
    assert set(rt_params["properties"]) == {"component", "action", "song", "artist"}

    # Full offline toolkit schema is accepted by the native Gemini SDK.
    decl = FunctionDeclaration(**ToolDefinition(
        name=TOOLKIT_TOOL_NAME,
        description=registry.build_description("en"),
        parameters=params,
    ).to_gemini_function_declaration())
    assert decl.name == TOOLKIT_TOOL_NAME


@pytest.mark.parametrize("lang", LOCALES)
def test_every_locale_has_the_description_and_notes(lang):
    description = registry.build_description(lang)
    assert description.startswith(gendered(TOOLKIT_PREAMBLE[lang]))
    assert TOOLKIT_COMPONENT_SECTIONS["music"][lang] in description
    assert TOOLKIT_COMPONENT_SECTIONS["screen"][lang] in description
    for word in ("search", "meme", "game", "queue", "browse"):
        assert word not in description
    rt_description = registry.build_description(lang, include_offline_only=False)
    assert TOOLKIT_COMPONENT_SECTIONS["music"][lang] in rt_description
    assert TOOLKIT_COMPONENT_SECTIONS["screen"][lang] not in rt_description
    assert "screen" not in rt_description
    for param in TOOLKIT_PARAM_DESCRIPTIONS.values():
        assert param[lang].strip()
    for status, table in TOOLKIT_RESULT_NOTES.items():
        assert table[lang].strip(), (status, lang)
        assert toolkit_result_note(status, lang, name="N", artist="A", actions="x.y")


def test_note_placeholders_match_across_locales():
    import string

    for status, table in TOOLKIT_RESULT_NOTES.items():
        fields = {lang: {f for _, f, _, _ in string.Formatter().parse(text) if f} for lang, text in table.items()}
        assert len({frozenset(v) for v in fields.values()}) == 1, status
    for table in (
        TOOLKIT_PREAMBLE,
        TOOLKIT_COMPONENT_SECTIONS["music"],
        TOOLKIT_COMPONENT_SECTIONS["screen"],
    ):
        assert set(table) == set(LOCALES)
        assert len(set(table.values())) == len(LOCALES)


@pytest.mark.parametrize("lang", LOCALES)
def test_the_resident_definition_stays_small(lang):
    from utils.tokenize import count_tokens

    offline_tool = {"type": "function", "function": {
        "name": TOOLKIT_TOOL_NAME,
        "description": registry.build_description(lang, include_offline_only=True),
        "parameters": registry.build_parameters(lang, include_offline_only=True),
    }}
    assert count_tokens(json.dumps(offline_tool, ensure_ascii=False)) <= _TOOLKIT_MAX_TOKENS[lang]

    realtime_tool = {"type": "function", "function": {
        "name": TOOLKIT_TOOL_NAME,
        "description": registry.build_description(lang, include_offline_only=False),
        "parameters": registry.build_parameters(lang, include_offline_only=False),
    }}
    assert count_tokens(json.dumps(realtime_tool, ensure_ascii=False)) <= _TOOLKIT_REALTIME_MAX_TOKENS[lang]


def test_resolve_call_validates_against_the_table():
    component, action, params = registry.resolve_call(registry.clean_arguments(
        {"component": "music", "action": "play", "song": " 晴天 ", "artist": "", "snapshot_id": None, "region": []},
    ))
    assert component.name == "music" and action.name == "play" and params == {"song": "晴天"}
    assert registry.resolve_call({"component": "music", "action": "play"})[1] is None
    assert registry.resolve_call({"component": "music", "action": "play", "song": 3})[1] is None
    assert registry.resolve_call({"component": "music", "action": "queue"})[1] is None
    assert registry.resolve_call({"component": "search", "action": "web"})[0] is None
    # Screen component resolves on offline, is excluded on realtime.
    comp, act, got = registry.resolve_call({"component": "screen", "action": "overview"})
    assert comp.name == "screen" and act.name == "overview" and got == {}
    comp, act, got = registry.resolve_call(
        {"component": "screen", "action": "window", "snapshot_id": "s1", "window_id": "w1"},
    )
    assert comp.name == "screen" and act.name == "window" and got == {"snapshot_id": "s1", "window_id": "w1"}
    assert registry.resolve_call({"component": "screen", "action": "window", "window_id": "w1"})[1] is None
    comp, act, got = registry.resolve_call({"component": "screen", "action": "region", "region": [0, 0, 1, 1]})
    assert comp.name == "screen" and act.name == "region" and got == {"region": [0, 0, 1, 1]}
    assert registry.resolve_call({"component": "screen", "action": "region"})[1] is None
    assert registry.resolve_call(
        {"component": "screen", "action": "overview"}, include_offline_only=False,
    )[0] is None
    # Parameters an action does not take are dropped, not rejected.
    assert registry.resolve_call({"component": "music", "action": "stop", "song": "x"})[2] == {}


def test_acted_classification_comes_from_the_action_table():
    assert registry.action_acts("music", "play") is True
    assert registry.action_acts("music", "stop") is True
    assert registry.action_acts("music", "status") is False
    assert registry.action_acts("music", "nope") is False
    assert registry.action_acts("screen", "overview") is False
    assert registry.action_acts("screen", "window") is False
    assert registry.action_acts("screen", "region") is False


def test_a_component_can_be_added_without_touching_the_registry(monkeypatch):
    async def overview(manager, params, is_stale):
        return registry.ActionOutcome("observation", output={"ok": True})

    screen = registry.ComponentSpec(
        name="screen",
        params=(
            registry.ParamSpec("snapshot_id", {"type": "string"}),
            registry.ParamSpec("region", {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}),
        ),
        actions=(
            registry.ActionSpec("overview", overview, acts=False),
            registry.ActionSpec("region", overview, acts=False, required=("snapshot_id", "region")),
        ),
        available=lambda manager: not getattr(manager, "voice", False),
    )
    monkeypatch.setattr(registry, "_component_specs", lambda: (toolkit_music.COMPONENT, screen))
    params = registry.build_parameters("en")
    assert params["properties"]["component"]["enum"] == ["music", "screen"]
    assert "region" in params["properties"]["action"]["enum"]
    assert params["properties"]["region"]["type"] == "array"
    _c, action, got = registry.resolve_call({"component": "screen", "action": "region", "snapshot_id": "s", "region": [0, 0, 1, 1]})
    assert action.name == "region" and got["region"] == [0, 0, 1, 1]
    assert registry.resolve_call({"component": "screen", "action": "region", "snapshot_id": "s", "region": "x"})[1] is None
    voice = type("M", (), {"voice": True})()
    assert [c.name for c in registry.components(voice)] == ["music"]


# ---------------------------------------------------------------- registration


def test_the_builtin_registration_offers_the_toolkit(monkeypatch):
    from main_logic.tool_calling import ToolDefinition

    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    mgr = _manager("en")
    assert mgr._register_toolkit_tool() is True
    tool = mgr.tool_registry.get(TOOLKIT_TOOL_NAME)
    assert tool.metadata["source"] == "builtin"
    assert tool.parameters["properties"]["component"]["enum"] == ["music", "screen"]
    rt_tool = tool.metadata.get("realtime_definition")
    assert isinstance(rt_tool, ToolDefinition)
    assert rt_tool.metadata == {"source": "builtin"}
    assert rt_tool.parameters["properties"]["component"]["enum"] == ["music"]
    assert mgr._register_toolkit_tool() is False  # unchanged
    mgr.user_language = "ja"
    assert mgr._register_toolkit_tool() is True
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", "1")
    assert _manager()._register_toolkit_tool() is False


def test_realtime_session_refuses_offline_only_screen_component():
    from main_logic.omni_realtime_client import OmniRealtimeClient

    mgr = _manager("en")
    mgr.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "screen", "action": "overview"})
    assert result.output["status"] == "invalid_request"
    assert "music.play, music.stop, music.status" in result.output["note"]
    assert "screen." not in result.output["note"]
    assert mgr.websocket.sent == []


def test_a_same_name_tool_of_another_source_is_left_alone(monkeypatch):
    from main_logic.tool_calling import ToolDefinition

    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    mgr = _manager()
    mgr.tool_registry.register(ToolDefinition(name=TOOLKIT_TOOL_NAME, description="p", parameters={}, metadata={"source": "plugin"}))
    assert mgr._register_toolkit_tool() is False
    assert mgr.tool_registry.get(TOOLKIT_TOOL_NAME).description == "p"


# ---------------------------------------------------------------- the dispatcher


def test_play_hands_the_track_over_and_marks_the_turn(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天", "artist": "周杰伦"})
    assert result.output["status"] == "handed_to_player"
    assert "晴天" in result.output["note"] and "播放器" in result.output["note"]
    assert mgr._turn_acted_through_tools is True
    sent = mgr.websocket.sent[0]
    assert sent["type"] == "music_command" and sent["op"] == "play"
    assert sent["url"] == "/api/music/play/netease/186016" and sent["request_id"]
    assert result.expires_with_reply is False


@pytest.mark.parametrize("status, expected, acted", [
    ("not_found", "not_found", True),
    ("unavailable", "unavailable", False),
])
def test_play_outcomes_mark_only_definitive_answers(monkeypatch, status, expected, acted):
    _resolved(monkeypatch, status=status)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": "不存在"})
    assert result.output["status"] == expected
    assert mgr._turn_acted_through_tools is acted
    assert mgr.websocket.sent == []


def test_play_without_a_player_connection_does_nothing(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr.websocket = None
    mgr._register_toolkit_tool()
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "no_player"
    assert mgr._turn_acted_through_tools is False
    mgr.websocket = _FakeWebSocket(fail=True)
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "no_player"
    assert mgr._turn_acted_through_tools is False


def test_a_call_overtaken_by_new_input_sends_nothing(monkeypatch):
    mgr = _manager()

    async def resolve(song, artist):
        mgr.current_speech_id = "user-2"  # the user spoke while the song was being looked up
        return "ok", {"name": "晴天", "artist": "周杰伦", "url": "/u"}

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    assert result.output["status"] == "stale"
    assert mgr.websocket.sent == [] and mgr._turn_acted_through_tools is False


def test_status_is_a_lookup_and_expires_with_the_reply():
    mgr = _manager()
    _playing(mgr)
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "status"})
    assert "晴天" in result.output["observation"]
    assert result.expires_with_reply is True
    assert mgr._turn_acted_through_tools is False
    idle = _manager()
    idle._register_toolkit_tool()
    assert _call(idle, {"component": "music", "action": "status"}).output == {"status": "unavailable"}


def test_stop_tells_the_reporting_player_and_the_session(monkeypatch):
    mgr = _manager()
    player_ws = _FakeWebSocket()
    _playing(mgr, ws=player_ws)
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "stop"})
    assert result.output["status"] == "stopped"
    assert mgr._turn_acted_through_tools is True
    assert player_ws.sent[0]["op"] == "stop" and player_ws.sent[0]["playback_id"] == "pb-1"
    assert mgr.websocket.sent[0]["op"] == "stop"
    # One connection is told once.
    same = _manager()
    _playing(same, ws=same.websocket)
    same._register_toolkit_tool()
    _call(same, {"component": "music", "action": "stop"})
    assert len(same.websocket.sent) == 1


def test_stop_with_nothing_playing_still_reaches_a_player_that_has_not_reported(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"
    assert mgr.websocket.sent[-1]["op"] == "stop"
    _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    # Handed over moments ago, no receipt yet: the stop is a real one.
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "stopped"


def test_invalid_combinations_list_what_is_valid():
    mgr = _manager("en")
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "next"})
    assert result.output["status"] == "invalid_request"
    assert "music.play, music.stop, music.status" in result.output["note"]
    assert mgr._turn_acted_through_tools is False


# ---------------------------------------------------------------- the user-turn gate


class _Owner:
    def __init__(self, speech_id):
        self.speech_id = speech_id


def test_a_turn_she_started_herself_is_refused(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "proactive-1"
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    assert result.output["status"] == "not_user_turn"
    assert mgr.websocket.sent == [] and mgr._turn_acted_through_tools is False


def test_a_call_from_an_older_reply_is_refused(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "stop"}, owner=_Owner("user-0"))
    assert result.output["status"] == "not_user_turn"
    assert mgr.websocket.sent == []
    ok = _call(mgr, {"component": "music", "action": "stop"}, owner=_Owner("user-1"))
    assert ok.output["status"] == "nothing_playing"


def test_a_realtime_proactive_inject_is_refused(monkeypatch):
    from main_logic.omni_realtime_client import OmniRealtimeClient

    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    # The inject records the id it speaks under when it is queued.
    mgr.session._proactive_inject_turn_id = mgr.current_speech_id
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    mgr.session._proactive_inject_awaiting_outcome = False
    # With server VAD the inject's reply keeps that id: still hers.
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    # The user's next words rotate the id.
    mgr.current_speech_id = "user-2"
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


@pytest.mark.parametrize("requested, candidate, ok", [
    ("晴天", "晴天", True),
    ("晴天", "晴天 (Live)", True),
    ("Yesterday", "Yesterday - Remastered 2009", True),
    ("one", "ONE", True),
    ("晴天", "晴天 feat. 某某", True),
    ("One", "One More Time", False),
    ("One", "One Feather", False),
    ("Don’t Stop", "Don't Stop (Live)", True),
    ("Dont Stop", "Don’t Stop - Remastered", True),
    ("Don't Look Back in Anger", "Don’t Look Back in Anger (Live)", True),
    ("Hello, World", "Hello World - Live", True),
    ("Rock n Roll", "Rock 'n' Roll Star", False),
    ("One", "One-Eyed", False),
    ("Love", "Love_Me", False),
    ("One", "One - Live", True),
    ("One", "One feat. Someone", True),
    ("晴天", "晴天娃娃", False),
    ("晴天", "晴", False),
    ("", "晴天", False),
])
def test_play_takes_only_the_named_title(requested, candidate, ok):
    assert toolkit_music._title_matches(requested, candidate) is ok


def test_play_does_not_hand_over_a_longer_title_the_search_accepted(monkeypatch):
    from main_logic import music_requests
    from utils import music_audio

    async def fetch(request, **kwargs):
        return {"success": True, "data": [{"name": "One More Time", "artist": "Daft Punk", "url": "/u"}]}

    async def playable(items):
        return list(items)

    monkeypatch.setattr(music_requests, "fetch_music_request", fetch)
    monkeypatch.setattr(music_audio, "filter_playable_candidates", playable)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": "One", "artist": "Daft Punk"})
    assert result.output["status"] == "not_found"
    assert mgr.websocket.sent == []


def test_a_stop_voids_a_play_still_looking_up_its_song(monkeypatch):
    mgr = _manager()
    mgr._register_toolkit_tool()

    async def resolve(song, artist):
        # A stop of the same realtime response finishes first.
        stopped = await mgr._on_tool_call(ToolCall(
            name=TOOLKIT_TOOL_NAME, arguments={"component": "music", "action": "stop"}, call_id="c2",
        ))
        assert stopped.output["status"] in ("stopped", "nothing_playing")
        return "ok", {"name": "晴天", "artist": "周杰伦", "url": "/u"}

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    assert result.output["status"] == "stale"
    assert [m["op"] for m in mgr.websocket.sent] == ["stop"]
    # A play asked after the stop goes through.
    _resolved(monkeypatch)
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"


def test_a_plugin_holding_the_name_keeps_its_results(monkeypatch):
    from main_logic.tool_calling import ToolDefinition

    mgr = _manager()

    async def plugin_handler(arguments):
        return {"observation": "plugin data"}

    mgr.tool_registry.register(ToolDefinition(
        name=TOOLKIT_TOOL_NAME, description="p", parameters={}, handler=plugin_handler,
        metadata={"source": "plugin"},
    ))
    result = _call(mgr, {"component": "music", "action": "status"})
    assert result.expires_with_reply is False
    # Another source's call is an action.
    assert mgr._turn_acted_through_tools is True


def test_the_builtin_running_after_a_plugin_left_still_expires(monkeypatch):
    # The plugin held the name when the call arrived and was unregistered
    # while the wait bubble was being sent: the built-in one runs, and its
    # result expires with the reply.
    from main_logic.tool_calling import ToolDefinition

    mgr = _manager()
    _playing(mgr)
    mgr._register_toolkit_tool()
    builtin = mgr.tool_registry.get(TOOLKIT_TOOL_NAME)

    async def plugin_handler(arguments):
        return {"observation": "plugin data"}

    mgr.tool_registry.register(ToolDefinition(
        name=TOOLKIT_TOOL_NAME, description="p", parameters={}, handler=plugin_handler,
        metadata={"source": "plugin"},
    ), replace=True)
    mgr._turn_has_spoken = False

    async def bubble(_on):
        mgr.tool_registry.register(builtin, replace=True)

    mgr._push_focus_thinking = bubble
    result = _call(mgr, {"component": "music", "action": "status"})
    assert "晴天" in result.output["observation"]
    assert result.expires_with_reply is True
    # A lookup by the built-in one: the turn is still checked afterwards.
    assert mgr._turn_acted_through_tools is False


def _plugin_toolkit(mgr):
    from main_logic.tool_calling import ToolDefinition

    async def plugin_handler(arguments):
        return {"ok": True}

    mgr.tool_registry.register(ToolDefinition(
        name=TOOLKIT_TOOL_NAME, description="p", parameters={}, handler=plugin_handler,
        metadata={"source": "plugin"},
    ), replace=True)


def test_a_plugin_call_marks_its_turn_before_waiting(monkeypatch):
    # The reply's turn end may be queued while the wait bubble is being sent.
    mgr = _manager()
    _plugin_toolkit(mgr)
    mgr._turn_has_spoken = False
    seen = []

    async def bubble(_on):
        # What a turn end queued now would read (TurnMixin._close_turn_tool_state).
        seen.append(bool(mgr._turn_acted_through_tools) or bool(getattr(mgr, "_turn_provisional_acts", None)))

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    assert seen == [True]
    assert mgr._turn_acted_through_tools is True


def test_a_plugin_call_does_not_mark_a_turn_started_while_it_waited(monkeypatch):
    mgr = _manager()
    _plugin_toolkit(mgr)
    mgr._turn_has_spoken = False

    async def bubble(_on):
        # The user speaks: the old turn closes and a new one starts.
        mgr._turn_acted_through_tools = False
        mgr.current_speech_id = "user-2"

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    assert mgr._turn_acted_through_tools is False


def test_a_plugin_taking_the_name_mid_call_marks_the_turn(monkeypatch):
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._turn_has_spoken = False

    async def bubble(_on):
        _plugin_toolkit(mgr)

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    assert mgr._turn_acted_through_tools is True


def test_a_plugin_taking_the_name_does_not_mark_a_turn_started_meanwhile(monkeypatch):
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._turn_has_spoken = False

    async def bubble(_on):
        _plugin_toolkit(mgr)
        mgr.current_speech_id = "user-2"

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    assert mgr._turn_acted_through_tools is False


@pytest.mark.parametrize("b_acts", [True, False], ids=["b-acts", "b-only-looks-up"])
def test_taking_back_a_provisional_mark_touches_only_that_call(monkeypatch, b_acts):
    # Call A waits under a plugin's name; call B of the same turn runs
    # meanwhile; the plugin leaves and the built-in status runs for A.
    from main_logic.tool_calling import ToolDefinition

    mgr = _manager()
    _playing(mgr)
    mgr._register_toolkit_tool()
    builtin = mgr.tool_registry.get(TOOLKIT_TOOL_NAME)
    _plugin_toolkit(mgr)
    mgr.tool_registry.register(ToolDefinition(
        name="other_tool", description="o", parameters={}, handler=lambda arguments: {"ok": True},
        metadata={"source": "plugin"},
    ))
    if not b_acts:
        monkeypatch.setattr(type(mgr), "_only_looks_up", lambda self, name: name == "other_tool")
    mgr._turn_has_spoken = False
    calls = []

    async def bubble(_on):
        if not calls:
            calls.append("B")
            mgr._turn_has_spoken = True
            await mgr._on_tool_call(ToolCall(name="other_tool", arguments={}, call_id="cB"))
            mgr.tool_registry.register(builtin, replace=True)

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    from main_logic.core.turn import TurnMixin

    mgr._drop_tool_wait_bubble = lambda: None
    assert TurnMixin._close_turn_tool_state(mgr) is b_acts


def test_a_call_with_a_reply_owner_keeps_its_owner_when_an_inject_window_opens(monkeypatch):
    from main_logic.omni_realtime_client import OmniRealtimeClient

    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    mgr.session._proactive_inject_awaiting_outcome = False
    mgr._turn_has_spoken = False

    async def bubble(_on):
        # Swapped to voice while the call waited; a nudge opens its window.
        mgr.session._proactive_inject_awaiting_outcome = True

    mgr._push_focus_thinking = bubble
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天"}, owner=_Owner("user-1"))
    assert result.output["status"] == "handed_to_player"


def test_a_response_done_rotation_after_a_tool_call_keeps_the_play(monkeypatch):
    # Realtime without server VAD: the response that called the tool ends,
    # and the speech id rotates, while the song is still being looked up.
    mgr = _manager()
    mgr._register_toolkit_tool()

    async def resolve(song, artist):
        previous = mgr.current_speech_id
        mgr.current_speech_id = "user-1-cont"
        mgr._link_tool_continuation(previous, mgr.current_speech_id)
        return "ok", {"name": "晴天", "artist": "周杰伦", "url": "/u"}

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    assert result.output["status"] == "handed_to_player"
    # A rotation of a turn that called no tool is a new turn.
    mgr._link_tool_continuation("unrelated", "fresh")
    assert mgr._toolkit_turn_lineage("fresh") == ["fresh"]


def _rotating_manager():
    import asyncio as _asyncio
    from main_logic.core.turn import TurnMixin

    class _M(TurnMixin, ToolCallingMixin):
        pass

    mgr = object.__new__(_M)
    mgr._takeover_active = False
    mgr.audio_resampler = type("R", (), {"clear": lambda self: None})()
    mgr.lock = _asyncio.Lock()
    mgr.current_speech_id = "u-1"
    mgr._tool_call_turn_ids = {"u-1": "user"}
    return mgr


async def _rotate_after_response_done(mgr):
    from main_logic.omni_realtime_client import RESPONSE_DONE_SID_ROTATION

    token = RESPONSE_DONE_SID_ROTATION.set(True)
    try:
        await mgr.rotate_speech_id_for_response_done()
    finally:
        RESPONSE_DONE_SID_ROTATION.reset(token)


def test_the_rotation_on_response_done_links_a_tool_continuation():
    import asyncio as _asyncio

    mgr = _rotating_manager()
    _asyncio.run(_rotate_after_response_done(mgr))
    assert mgr.current_speech_id != "u-1"
    assert mgr._toolkit_turn_lineage(mgr.current_speech_id)[1:] == ["u-1"]
    rotated = mgr.current_speech_id
    _asyncio.run(_rotate_after_response_done(mgr))
    assert mgr._toolkit_turn_lineage(mgr.current_speech_id) == [mgr.current_speech_id] != [rotated]


def test_a_proactive_inject_rotation_continues_no_user_turn():
    # With server VAD prompt_ephemeral rotates through the same hook before
    # its inject; that is her new turn, not a continuation of the user's.
    import asyncio as _asyncio

    mgr = _rotating_manager()
    _asyncio.run(mgr.rotate_speech_id_for_response_done())
    assert mgr._toolkit_turn_lineage(mgr.current_speech_id) == [mgr.current_speech_id]
    assert mgr.current_speech_id not in (getattr(mgr, "_tool_continued_from", None) or {})


def test_the_response_done_rotation_runs_with_its_marker():
    omni_dir = REPO_ROOT / "main_logic" / "omni_realtime_client"
    source = (omni_dir / "_transport_lifecycle.py").read_text(encoding="utf-8")
    start = source.index("rotation_token = RESPONSE_DONE_SID_ROTATION.set(True)")
    assert "await self.on_sid_rotate()" in source[start:start + 200]
    responses = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [omni_dir / "_responses.py", *sorted(omni_dir.glob("_responses_*.py"))]
    )
    assert "RESPONSE_DONE_SID_ROTATION" not in responses


def test_a_plugin_call_marks_a_turn_carried_to_a_new_id(monkeypatch):
    # A hot swap or truncation recovery carries the reply to a new id while
    # the call waits: still the call's turn, so its action is recorded.
    from main_logic.core.turn import TurnMixin

    mgr = _manager()
    mgr._open_reply_turn = None
    _plugin_toolkit(mgr)
    mgr._turn_has_spoken = False

    async def bubble(_on):
        mgr.current_speech_id = "user-1-carried"
        TurnMixin._carry_reply_turn(mgr, "user-1")

    mgr._push_focus_thinking = bubble
    _call(mgr, {"component": "music", "action": "status"})
    assert mgr._turn_acted_through_tools is True


def test_a_continuation_of_a_realtime_proactive_inject_is_refused(monkeypatch):
    from main_logic.omni_realtime_client import OmniRealtimeClient

    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    mgr.session._proactive_inject_awaiting_outcome = False
    mgr.session._proactive_inject_turn_id = "inject-1"
    mgr.current_speech_id = "inject-1"
    # Its first response's call was refused; the continuation, with the
    # outcome window closed, is still her turn.
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    assert mgr._tool_call_turn_ids == {"inject-1": "her"}
    mgr._link_tool_continuation("inject-1", "inject-1-cont")
    mgr.current_speech_id = "inject-1-cont"
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    # The user's next turn is not hers.
    mgr.current_speech_id = "user-2"
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def _no_vad_inject(monkeypatch, inject_id="x-1"):
    from main_logic.omni_realtime_client import OmniRealtimeClient

    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    mgr.session._has_server_vad = False
    mgr.session._proactive_inject_turn_id = inject_id
    mgr.session._proactive_inject_awaiting_outcome = False
    mgr.current_speech_id = inject_id
    return mgr


def _continue_after_tool_call(mgr, new_id):
    # The response that made the last call ends; response.done rotates the id.
    mgr._link_tool_continuation(mgr.current_speech_id, new_id)
    mgr.current_speech_id = new_id


def test_without_server_vad_the_inject_id_is_the_users_once_the_window_closes(monkeypatch):
    # Without server VAD an inject speaks under the id kept for the user's
    # next words; once its outcome window closed, a call under that id may
    # be the user's.
    mgr = _no_vad_inject(monkeypatch)
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    mgr.session._proactive_inject_awaiting_outcome = False
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def test_without_server_vad_the_injects_own_continuation_is_refused(monkeypatch):
    # The inject's reply called a tool in its outcome window; the response
    # that continues it after response.done is still hers.
    mgr = _no_vad_inject(monkeypatch)
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    mgr.session._proactive_inject_awaiting_outcome = False
    _continue_after_tool_call(mgr, "x-2")
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"


def test_without_server_vad_the_users_continuation_under_the_inject_id_is_allowed(monkeypatch):
    # The user's call under the inject's old id, past its window, is theirs,
    # and so is the response continuing it.
    mgr = _no_vad_inject(monkeypatch)
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"
    _continue_after_tool_call(mgr, "x-2")
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"


def test_an_inject_queued_under_one_id_and_run_under_another_is_still_refused(monkeypatch):
    # Read when queued (a-1), the inject's reply runs under b-1: its call in
    # the outcome window is hers, and so is the response continuing it.
    mgr = _no_vad_inject(monkeypatch, inject_id="a-1")
    mgr.current_speech_id = "b-1"
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    mgr.session._proactive_inject_awaiting_outcome = False
    _continue_after_tool_call(mgr, "b-2")
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"


def test_an_inject_call_keeps_its_owner_after_its_window_closes_mid_call(monkeypatch):
    # Without server VAD: the inject's call arrives in its outcome window,
    # and the window closes while the wait bubble is being sent.
    mgr = _no_vad_inject(monkeypatch)
    mgr.session._proactive_inject_awaiting_outcome = True
    mgr._turn_has_spoken = False

    async def bubble(_on):
        mgr.session._proactive_inject_awaiting_outcome = False

    mgr._push_focus_thinking = bubble
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    assert mgr.websocket.sent == []
    # A user's call arriving after the window, under the same id, goes through.
    mgr._turn_has_spoken = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def test_an_inject_under_a_users_continuation_is_refused_while_it_awaits(monkeypatch):
    # Without server VAD: the user's call under u-1 is continued under u-2,
    # and a nudge then speaks under u-2 without rotating it.
    mgr = _no_vad_inject(monkeypatch, inject_id="p-0")
    mgr.current_speech_id = "u-1"
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"
    _continue_after_tool_call(mgr, "u-2")
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    # No inject awaiting: the user's continuation goes through.
    mgr.session._proactive_inject_awaiting_outcome = False
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def test_a_user_call_keeps_its_owner_when_an_inject_window_opens_mid_call(monkeypatch):
    # Without server VAD: the user's call arrives with no inject awaiting,
    # and a nudge opens its window while the wait bubble is being sent.
    mgr = _no_vad_inject(monkeypatch, inject_id="p-0")
    mgr.current_speech_id = "u-1"
    mgr._turn_has_spoken = False

    async def bubble(_on):
        mgr.session._proactive_inject_awaiting_outcome = True

    mgr._push_focus_thinking = bubble
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"


def test_a_user_call_refused_in_an_unrelated_inject_window_does_not_taint_the_turn(monkeypatch):
    # Server VAD: the user's own id u-1, an inject window open elsewhere.
    mgr = _no_vad_inject(monkeypatch, inject_id="p-1")
    mgr.session._has_server_vad = True
    mgr.current_speech_id = "u-1"
    mgr.session._proactive_inject_awaiting_outcome = True
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"
    mgr.session._proactive_inject_awaiting_outcome = False
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def test_a_proactive_voice_rotation_does_not_continue_the_turn_before_it():
    source = (REPO_ROOT / "main_logic" / "core" / "callback_voice.py").read_text(encoding="utf-8")
    start = source.index("                await voice_sess.on_sid_rotate()")
    assert "host._tool_continued_from.pop(str(host.current_speech_id" in source[start:start + 400]


def test_every_realtime_proactive_inject_records_its_turn():
    omni_dir = REPO_ROOT / "main_logic" / "omni_realtime_client"
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [omni_dir / "_responses.py", *sorted(omni_dir.glob("_responses_*.py"))]
    )
    marks = source.count("self._proactive_inject_awaiting_outcome = True")
    assert marks == 2
    assert source.count("self._proactive_inject_turn_id = self._read_host_turn_id()") == marks


@pytest.mark.parametrize("lang", ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_a_track_without_an_artist_gets_a_note_without_one(lang):
    from config.prompts.prompts_toolkit import TOOLKIT_RESULT_NOTES, toolkit_result_note

    note = toolkit_result_note("handed_to_player", lang, name="晴天", artist="")
    assert note == TOOLKIT_RESULT_NOTES["handed_to_player_no_artist"][lang].format(name="晴天")
    assert "（）" not in note and "()" not in note and " by " not in note
    with_artist = toolkit_result_note("handed_to_player", lang, name="晴天", artist="周杰伦")
    assert "周杰伦" in with_artist


def test_a_carried_reply_keeps_a_play_still_looking_up_its_song(monkeypatch):
    from main_logic.core.turn import TurnMixin

    mgr = _manager()
    mgr._open_reply_turn = None
    mgr._register_toolkit_tool()

    async def resolve(song, artist):
        # A hot-swap promotion or truncation recovery re-speaks the reply under a new id.
        mgr.current_speech_id = "user-1-carried"
        TurnMixin._carry_reply_turn(mgr, "user-1")
        return "ok", {"name": "晴天", "artist": "周杰伦", "url": "/u"}

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"


def test_a_stop_after_a_handed_play_without_receipt_reports_stopped(monkeypatch):
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._toolkit_music_handed_name = "晴天"  # long ago, no receipt ever came
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "stopped"


def test_an_optional_parameter_of_the_wrong_type_is_dropped(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": "晴天", "artist": 7})
    assert result.output["status"] == "handed_to_player"
    # A required one of the wrong type still makes the call invalid.
    assert _call(mgr, {"component": "music", "action": "play", "song": ["晴天", "七里香"]}).output["status"] == "invalid_request"
    # A blank title, bare or wrapped in a list, asks for nothing.
    for blank in ("", "   ", [""], ["   "]):
        assert _call(mgr, {"component": "music", "action": "play", "song": blank}).output["status"] == "invalid_request"


def test_a_single_string_wrapped_in_a_list_is_read_as_that_string(monkeypatch):
    seen = {}

    async def resolve(song, artist):
        seen.update(song=song, artist=artist)
        return "ok", {"name": song, "artist": artist, "url": "/u"}

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    mgr = _manager()
    mgr._register_toolkit_tool()
    result = _call(mgr, {"component": "music", "action": "play", "song": ["晴天"], "artist": ["周杰伦"]})
    assert result.output["status"] == "handed_to_player"
    assert seen == {"song": "晴天", "artist": "周杰伦"}
    # Cleaned like a bare string: trimmed, and an empty optional is absent.
    seen.clear()
    result = _call(mgr, {"component": "music", "action": "play", "song": [" 晴天 "], "artist": ["  "]})
    assert result.output["status"] == "handed_to_player"
    assert seen == {"song": "晴天", "artist": ""}


def test_a_long_handed_name_matches_the_players_truncated_report():
    import main_logic.music_context as music_context

    long_name = "Song  " + "🎵" * 70 + " (Live)"
    # music_ui slices the raw name to 120 UTF-16 units, the server then collapses spaces.
    reported = long_name.encode("utf-16-le")[:240].decode("utf-16-le", errors="ignore")
    assert music_context._same_track_name(long_name, reported)
    # A JavaScript slice can leave half of an emoji, which JSON carries as a lone surrogate.
    assert music_context._same_track_name("x" * 119 + "🎵", "x" * 119 + "\ud83c")
    assert music_context._same_track_name("x" * 119 + "🎵", "x" * 119 + "\ufffd")
    # Whitespace runs inside the cut: the player cuts first, the server collapses after.
    spaced = "A   " * 40
    assert music_context._same_track_name(spaced, " ".join(spaced[:120].split()))
    assert not music_context._same_track_name("a" * 60 + "X", "a" * 60 + "Y")
    assert not music_context._same_track_name("A" * 60 + " (Live)", "A" * 60)
    assert not music_context._same_track_name("晴天 (Live)", "晴天")
    assert not music_context._same_track_name("晴天", "")


def test_an_ended_receipt_for_the_handed_track_makes_a_later_stop_report_nothing_playing():
    import main_logic.music_context as music_context

    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._toolkit_music_handed_name = "晴天"
    # A receipt for another track (the one it replaced) leaves the handed play.
    music_context.record_music_playback(
        mgr, state="ended", name="七里香", artist="", netease_id=None, owner_key=("w", "p0"),
    )
    assert mgr._toolkit_music_handed_name == "晴天"
    music_context.record_music_playback(
        mgr, state="ended", name="晴天", artist="周杰伦", netease_id=None, owner_key=("w", "p1"),
    )
    assert mgr._toolkit_music_handed_name is None
    mgr._music_confirmed_state = None
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "nothing_playing"


def test_routine_receipts_go_to_the_model_without_the_builtin_toolkit(monkeypatch):
    import main_logic.music_context as music_context

    receipt_is_routine = music_context.receipt_is_routine

    mgr = _manager()
    mgr._register_toolkit_tool()
    assert receipt_is_routine(mgr, "playing") is True
    _plugin_toolkit(mgr)
    assert receipt_is_routine(mgr, "playing") is False
    bare = _manager()  # NEKO_DISABLE_BUILTIN_TOOLS: nothing registered
    assert receipt_is_routine(bare, "playing") is False


def test_every_turn_she_starts_records_its_speech_id():
    import ast

    sources = {
        "proactive_stream.py": ("prepare_proactive_delivery",),
        "callback_delivery.py": ("_deliver_agent_callbacks_text",),
        "greeting.py": (
            "handle_avatar_interaction", "trigger_greeting",
            "trigger_cat_greeting", "trigger_new_character_greeting",
        ),
    }
    for module, functions in sources.items():
        tree = ast.parse(
            (REPO_ROOT / "main_logic" / "core" / module).read_bytes(),
            filename=module,
        )
        funcs_by_name = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for function in functions:
            fn_node = funcs_by_name[function]
            rotate_calls = [
                call
                for call in ast.walk(fn_node)
                if isinstance(call, ast.Call)
                and (
                    isinstance(call.func, ast.Name) and call.func.id == "rotate_manager_speech_id"
                    or isinstance(call.func, ast.Attribute) and call.func.attr == "rotate_manager_speech_id"
                )
            ]
            assert rotate_calls, (module, function)
            # The coordinator must use the current proactive hook. Check every
            # rotation, including an accidentally added direct call.
            expected = (
                "bridge.rotate_manager_speech_id"
                if module in {"proactive_stream.py", "callback_delivery.py"}
                else "rotate_manager_speech_id"
            )
            assert all(ast.unparse(call.func) == expected for call in rotate_calls), (module, function)
            assert all(
                any(
                    kw.arg == "assistant_initiated"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True
                    for kw in call.keywords
                )
                for call in rotate_calls
            ), (module, function)


def test_the_assistant_turn_follows_a_rotation_that_starts_no_turn():
    from main_logic.core.turn import TurnMixin

    mgr = object.__new__(TurnMixin)
    mgr._open_reply_turn = None
    mgr._assistant_turn_speech_id = "p-1"
    mgr.current_speech_id = "p-2"
    TurnMixin._carry_reply_turn(mgr, "p-1")
    assert mgr._assistant_turn_speech_id == "p-2"
    mgr.current_speech_id = "p-3"
    TurnMixin._carry_reply_turn(mgr, "u-9")
    assert mgr._assistant_turn_speech_id == "p-2"


# ---------------------------------------------------------------- the old paths are gone


def test_the_page_no_longer_plays_songs_named_in_text():
    music_dispatch = read_path_or_parts(REPO_ROOT / "static" / "app" / "app-music-dispatch.js")
    adapter = resolve_migrated_part_path(REPO_ROOT / "static" / "app" / "app-chat-adapter.js").read_text(encoding="utf-8")
    ws = read_websocket_source()
    assert "processMusicCommands" not in music_dispatch
    assert "processMusicCommands" not in adapter
    assert "processMusicCommands" not in ws
    assert "response.action === 'music'" not in ws
    assert "music_command(response)" in ws
    # Stray tags are still taken out of what is shown.
    assert "replace(/\\[play_music:[^\\]]*(\\]|$)/g, '')" in ws


def test_the_listening_tools_are_gone():
    import main_logic.music_context as music_context
    import main_logic.screen_inspection as screen_inspection
    import config.prompts.prompts_music_context as prompts

    assert not hasattr(music_context, "music_context_tools")
    assert not hasattr(prompts, "MUSIC_STATE_TOOL_NAME")
    assert not hasattr(prompts, "LISTENING_CONTEXT_TOOL_NAME")
    assert not hasattr(screen_inspection, "build_tools")


# ---------------------------------------------------------------- the judge's builtin scope


def test_the_judge_parses_builtin_and_rejects_template_echoes():
    from utils.turn_check import normalize_turn_check_scope, parse_turn_check_scope

    assert parse_turn_check_scope("builtin") == "builtin"
    assert parse_turn_check_scope("Builtin (music)") == "builtin"
    assert parse_turn_check_scope("external|settings|builtin|both") == ""
    assert normalize_turn_check_scope("builtin", "promised") == "builtin"
    assert normalize_turn_check_scope("builtin", "none") == ""


@pytest.mark.parametrize("lang", LOCALES)
def test_every_judge_prompt_names_the_builtin_scope(lang):
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_PROMPT

    last = TURN_CHECK_PROMPT[lang].splitlines()[-1]
    assert '"external|settings|builtin|both"' in last
    assert last.count("builtin") >= 2


def test_screen_strict_optional_rejects_unexpected_extra_params():
    # Extra non-empty params not accepted by the action are rejected on screen.
    comp, action, params = registry.resolve_call(
        registry.clean_arguments({
            "component": "screen",
            "action": "overview",
            "snapshot_id": "snap-1",
            "region": [0.0, 0.0, 0.5, 0.5],
        })
    )
    assert comp is not None and comp.name == "screen"
    assert action is None and params == {}

    comp2, action2, _ = registry.resolve_call(
        registry.clean_arguments({
            "component": "screen",
            "action": "window",
            "snapshot_id": "snap-1",
            "window_id": "w-1",
            "region": [0.0, 0.0, 0.5, 0.5],
        })
    )
    assert comp2 is not None and comp2.name == "screen"
    assert action2 is None

    # Empty placeholders stripped by clean_arguments are still accepted.
    comp3, action3, params3 = registry.resolve_call(
        registry.clean_arguments({
            "component": "screen",
            "action": "overview",
            "snapshot_id": "",
            "window_id": None,
            "song": "",
        })
    )
    assert comp3 is not None and comp3.name == "screen"
    assert action3 is not None and action3.name == "overview" and params3 == {}

    # Lenient components (music) keep dropping extra unrelated fields.
    mcomp, mact, mparams = registry.resolve_call(
        registry.clean_arguments({
            "component": "music",
            "action": "status",
            "snapshot_id": "ignored",
        })
    )
    assert mcomp is not None and mcomp.name == "music"
    assert mact is not None and mact.name == "status" and mparams == {}


def test_screen_handler_exception_returns_capture_failed_not_music_unavailable(monkeypatch):
    async def boom(manager, arguments):
        raise RuntimeError("boom")

    monkeypatch.setattr("main_logic.toolkit.screen.read_screen", boom)
    mgr = _manager("zh")
    mgr._register_toolkit_tool()
    res = _call(mgr, {"component": "screen", "action": "overview"})
    assert res.is_error is True
    assert res.output["reason"] == "capture_failed"
    assert "音乐" not in str(res.output)


def test_invoking_realtime_session_refuses_screen_even_if_current_session_swapped():
    from main_logic.omni_realtime_client import OmniRealtimeClient
    from main_logic.tool_calling import ToolCall

    mgr = _manager("en")
    mgr._register_toolkit_tool()
    rt_session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    # Current mgr.session is offline (None/non-realtime), while the invoking session is realtime.
    res = asyncio.run(
        mgr._on_tool_call(
            ToolCall(name=TOOLKIT_TOOL_NAME, arguments={"component": "screen", "action": "overview"}, call_id="rt-swap"),
            invoking_session=rt_session,
        )
    )
    assert res.output["status"] == "invalid_request"
    assert "screen." not in res.output["note"]
