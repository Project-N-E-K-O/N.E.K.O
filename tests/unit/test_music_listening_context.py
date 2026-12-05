"""Listening context: when the music tools ride a reply, what they return, and
that their results neither outlive the reply nor collide with tool images."""

from __future__ import annotations

import asyncio
import time

import pytest

from config.music_settings import MUSIC_CONTEXT_RECENT_SECONDS
from config.prompts.prompts_music_context import (
    LISTENING_CONTEXT_TOOL_DESCRIPTION,
    MUSIC_CONTEXT_TEXT,
    MUSIC_STATE_TOOL_DESCRIPTION,
)
from main_logic import music_context
from main_logic.music_playback import handle_music_playback_state
from main_logic.omni_offline_client._tools import _ToolingMixin
from main_logic.omni_offline_client._turn_context import CONTEXT_TOOL_EXPIRED
from main_logic.tool_calling import ToolCall, ToolImage, ToolResult
from utils import music_mood

MUSIC_TOOLS = {"read_music_state", "read_listening_context"}
LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


class _Manager:
    def __init__(self, language="zh-CN"):
        self.lanlan_name = "Neko"
        self.user_language = language
        self.callbacks: list = []

    def enqueue_agent_callback(self, callback):
        self.callbacks.append(callback)


def _receipt(state="playing", *, playback_id="pb-1", started_at=1000.0, netease_id=186016, **track):
    return {
        "action": "music_playback_state",
        "state": state,
        "playback_id": playback_id,
        "playback_window_id": "win-1",
        "playback_started_at": started_at,
        "track": {"name": "晴天", "artist": "周杰伦", "netease_id": netease_id, **track},
    }


@pytest.fixture(autouse=True)
def _fresh_mood_cache(monkeypatch):
    monkeypatch.setattr(music_mood, "classifier", music_mood.MusicMoodClassifier())


# ---------------------------------------------------------------- receipts


def test_routine_receipts_update_the_record_without_queueing_a_callback():
    manager, socket = _Manager(), object()
    for index, state in enumerate(("playing", "paused", "ended")):
        assert handle_music_playback_state(manager, _receipt(state, started_at=1000.0), websocket=socket) is True
        assert manager._music_confirmed_state["state"] == state
    assert manager.callbacks == []
    assert manager._music_confirmed_state["netease_id"] == 186016
    assert manager._music_playback_websocket is socket


def test_player_errors_are_still_delivered():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt("error"))
    assert len(manager.callbacks) == 1
    assert manager.callbacks[0]["metadata"]["state"] == "error"
    assert manager._music_confirmed_state["state"] == "error"


@pytest.mark.parametrize("value", [True, "186016", 0, -3, 1.5, None])
def test_netease_id_must_be_a_positive_int(value):
    manager = _Manager()
    handle_music_playback_state(manager, _receipt(netease_id=value))
    assert manager._music_confirmed_state["netease_id"] is None


def test_stale_receipts_do_not_replace_the_record():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt(playback_id="new", started_at=2000.0))
    handle_music_playback_state(manager, _receipt("paused", playback_id="old", started_at=1000.0))
    assert manager._music_confirmed_state["playback_id"] == "new"
    assert manager._music_confirmed_state["state"] == "playing"


def test_closing_the_player_connection_forgets_the_record():
    manager, socket = _Manager(), object()
    handle_music_playback_state(manager, _receipt(), websocket=socket)
    music_context.clear_music_playback_connection(manager, object())
    assert music_context.music_context_state(manager) is not None
    music_context.clear_music_playback_connection(manager, socket)
    assert music_context.music_context_state(manager) is None
    assert music_context.music_context_tools(manager) == ()


# ---------------------------------------------------------------- the gate


def test_no_playback_offers_no_tools():
    assert music_context.music_context_tools(_Manager()) == ()


@pytest.mark.parametrize("state", ["playing", "buffering"])
def test_live_playback_offers_both_tools_however_old(state):
    manager = _Manager()
    handle_music_playback_state(manager, _receipt("playing"))
    manager._music_confirmed_state.update(state=state, confirmed_at=time.time() - 7200)
    names = {tool.definition.name for tool in music_context.music_context_tools(manager)}
    assert names == MUSIC_TOOLS


@pytest.mark.parametrize("state", ["paused", "ended", "error"])
def test_stopped_playback_offers_tools_only_for_the_recent_window(state):
    manager = _Manager()
    handle_music_playback_state(manager, _receipt(state))
    now = manager._music_confirmed_state["confirmed_at"]
    assert music_context.music_context_state(manager, now=now + MUSIC_CONTEXT_RECENT_SECONDS - 1)
    assert music_context.music_context_state(manager, now=now + MUSIC_CONTEXT_RECENT_SECONDS + 1) is None
    manager._music_confirmed_state["confirmed_at"] = time.time() - MUSIC_CONTEXT_RECENT_SECONDS - 5
    assert music_context.music_context_tools(manager) == ()


# ---------------------------------------------------------------- prompts


def test_every_locale_has_the_tool_rules_and_result_text():
    reference = MUSIC_CONTEXT_TEXT["zh"]
    for locale in LOCALES:
        assert MUSIC_STATE_TOOL_DESCRIPTION[locale].strip()
        assert LISTENING_CONTEXT_TOOL_DESCRIPTION[locale].strip()
        text = MUSIC_CONTEXT_TEXT[locale]
        assert text.keys() == reference.keys()
        for key, value in reference.items():
            if isinstance(value, dict):
                assert text[key].keys() == value.keys(), (locale, key)
    for table in (MUSIC_STATE_TOOL_DESCRIPTION, LISTENING_CONTEXT_TOOL_DESCRIPTION):
        assert len(set(table.values())) == len(LOCALES)


@pytest.mark.parametrize("language, marker", [
    ("zh-CN", "播放器"), ("zh-TW", "播放器"), ("en", "The player"), ("ja", "プレイヤー"),
    ("ko", "플레이어"), ("ru", "Плеер"), ("es", "El reproductor"), ("pt", "O player"),
])
def test_the_state_tool_answers_in_the_user_language(language, marker):
    manager = _Manager(language)
    handle_music_playback_state(manager, _receipt())
    output = music_context.music_context_tools(manager)[0].read()
    assert marker in output["observation"]
    assert "晴天" in output["observation"]


def test_the_state_tool_reports_a_cached_confident_mood_only():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    state_tool = music_context.music_context_tools(manager)[0]
    assert "还没有可靠结论" in state_tool.read()["observation"]
    track_id = music_mood.mood_track_id(186016, "晴天", "周杰伦")
    result = music_mood.normalize(track_id, {"category": "sad", "valence": -0.6, "arousal": 0.3, "confidence": 0.9}, "lyrics_text_model")
    music_mood.classifier.cache[track_id] = (time.monotonic() + 60, "x", result)
    assert "有点伤感" in state_tool.read()["observation"]
    music_mood.classifier.cache[track_id] = (time.monotonic() + 60, "x", {**result, "confidence": 0.5})
    assert "还没有可靠结论" in state_tool.read()["observation"]


# ---------------------------------------------------------------- listening packet


def _packet(manager, **overrides):
    state = manager._music_confirmed_state
    packet = {
        "version": 1, "request_id": "req-1", "character_name": "Neko",
        "captured_at": time.time() * 1000, "playback_id": state["playback_id"],
        "expression": "expressions/listening-sad.exp3.json", "facts": ["sad_face", "head_tilt", "bogus"],
    }
    packet.update(overrides)
    return packet


def test_a_valid_packet_reports_only_known_observed_facts():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    text = music_context.listening_observation(manager, _packet(manager))
    assert "露出难过的表情" in text and "轻轻侧着头" in text and "bogus" not in text


@pytest.mark.parametrize("override", [
    {"character_name": "Other"},
    {"playback_id": "pb-2"},
    {"version": 2},
    {"captured_at": (time.time() - 60) * 1000},
    {"captured_at": float("nan")},
])
def test_packets_that_do_not_match_the_current_playback_are_refused(override):
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    assert music_context.listening_observation(manager, _packet(manager, **override)) == ""


def test_a_packet_captured_before_a_pause_or_resume_is_refused():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    packet = _packet(manager)
    assert music_context.listening_observation(manager, packet)
    handle_music_playback_state(manager, _receipt("paused"))
    assert music_context.listening_observation(manager, packet) == ""
    handle_music_playback_state(manager, _receipt("playing"))
    # The resume is confirmed after the capture (Windows clocks may tie, so pin it).
    manager._music_confirmed_state["confirmed_at"] = packet["captured_at"] / 1000 + 0.01
    assert music_context.listening_observation(manager, packet) == ""


def test_an_unconfirmed_expression_claims_no_gesture():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    text = music_context.listening_observation(manager, _packet(manager, expression=None))
    assert "没有确认到刚才实际显示" in text
    assert "难过" not in text


@pytest.mark.parametrize("message, bound", [
    ({"input_type": "text", "source": "react-chat-window", "request_id": "req-1"}, True),
    ({"input_type": "text", "source": "react-chat-window", "request_id": "req-2"}, False),
    ({"input_type": "text", "source": "avatar-drop", "request_id": "req-1"}, False),
    ({"input_type": "audio", "source": "", "request_id": "req-1"}, False),
])
def test_only_an_ordinary_typed_message_binds_its_packet(message, bound):
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    message = {**message, "listening_context": _packet(manager)}
    token = music_context.bind_listening_packet(message)
    try:
        output = music_context.music_context_tools(manager)[1].read()
    finally:
        music_context.reset_listening_packet(token)
    assert ("observation" in output) is bound
    assert music_context.music_context_tools(manager)[1].read() == {"status": "unavailable"}


# ---------------------------------------------------------------- the offline client


class _Client(_ToolingMixin):
    def __init__(self, manager, results=None, *, handler=True):
        self._results = results or {}
        self._user_language_provider = lambda: "en"
        self.on_tool_call = self._handle if handler else None
        self._tool_definitions = []
        self._active_response_generation = 1
        self.context_tools_provider = lambda: music_context.music_context_tools(manager)

    async def _handle(self, call: ToolCall) -> ToolResult:
        return self._results.get(call.name) or ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})


class _Call:
    def __init__(self, name, id):
        self.name, self.id, self.arguments, self.extra_content = name, id, "{}", None


def _payload_names(client):
    return {tool["function"]["name"] for tool in client._openai_tools_payload() or ()}


def test_a_request_without_playback_carries_no_music_tool():
    client = _Client(_Manager(), handler=False)
    turn = client._open_context_tool_turn(1)
    try:
        assert client.has_tools() is False
        assert client._openai_tools_payload() is None
    finally:
        client._close_context_tool_turn(turn)


def test_a_request_with_playback_carries_both_tools_for_that_reply_only():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    client = _Client(manager, handler=False)
    assert client._openai_tools_payload() is None  # outside a reply
    turn = client._open_context_tool_turn(1)
    assert _payload_names(client) == MUSIC_TOOLS
    client._active_response_generation = 2  # displaced by a newer reply
    assert client._openai_tools_payload() is None
    client._active_response_generation = 1
    client._close_context_tool_turn(turn)
    assert client._openai_tools_payload() is None


@pytest.mark.asyncio
async def test_context_results_stay_out_of_image_slots_and_expire_as_tool_messages():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    shot = ToolResult(call_id="c2", name="take_screenshot", output={"ok": True},
                      images=[ToolImage(data_b64="IMGDATA", mime="image/jpeg")])
    client = _Client(manager, {"take_screenshot": shot})
    messages: list = []
    slots: list = []
    turn = client._open_context_tool_turn(1)
    await client._execute_and_append_openai_tool_calls(
        messages, [_Call("read_music_state", "c1"), _Call("take_screenshot", "c2")], tool_image_slots=slots,
    )
    # A second image round scans the slots of the first one.
    shot.call_id = "c3"
    await client._execute_and_append_openai_tool_calls(
        messages, [_Call("take_screenshot", "c3")], tool_image_slots=slots,
    )
    assert len(slots) == 2 and all(isinstance(slot[2]["content"], list) for slot in slots)
    context_reply = next(m for m in messages if m.get("tool_call_id") == "c1")
    assert "晴天" in context_reply["content"]

    client._release_tool_image_slots(slots)
    client._close_context_tool_turn(turn)
    assert context_reply["role"] == "tool"
    assert context_reply["content"] == CONTEXT_TOOL_EXPIRED
    assert [m for m in messages if m.get("role") == "user" and "context_expired" in str(m.get("content"))] == []


@pytest.mark.asyncio
async def test_a_result_no_reply_owns_is_expired_at_once():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    client = _Client(manager)
    turn = client._open_context_tool_turn(1)
    tool = client._context_tool_named("read_music_state")
    client._close_context_tool_turn(turn)
    message = {"role": "tool", "tool_call_id": "x", "content": str(tool.read())}
    client._record_context_tool_result(message)
    assert message["content"] == CONTEXT_TOOL_EXPIRED


def test_a_registered_tool_of_the_same_name_wins():
    from main_logic.tool_calling import ToolDefinition

    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    client = _Client(manager)
    client._tool_definitions = [ToolDefinition(name="read_music_state", description="plugin", parameters={})]
    turn = client._open_context_tool_turn(1)
    try:
        definitions = client._request_tool_definitions()
        assert [d.name for d in definitions].count("read_music_state") == 1
        assert client._context_tool_named("read_music_state") is None
    finally:
        client._close_context_tool_turn(turn)


def test_a_failing_provider_offers_nothing():
    client = _Client(_Manager(), handler=False)

    def broken():
        raise RuntimeError("boom")

    client.context_tools_provider = broken
    turn = client._open_context_tool_turn(1)
    assert client._context_tools() == ()
    client._close_context_tool_turn(turn)


def test_context_tool_scope_does_not_leak_across_tasks():
    manager = _Manager()
    handle_music_playback_state(manager, _receipt())
    client = _Client(manager, handler=False)

    async def reply():
        client._open_context_tool_turn(1)
        await asyncio.sleep(0)
        return _payload_names(client)

    async def other():
        await asyncio.sleep(0)
        return client._openai_tools_payload()

    async def both():
        return await asyncio.gather(reply(), other())

    names, other_payload = asyncio.run(both())
    assert names == MUSIC_TOOLS
    assert other_payload is None


# ---------------------------------------------------------------- core wiring


def test_the_session_gets_the_music_provider_and_the_reply_binds_its_packet():
    import inspect

    from main_logic.core import lifecycle as core_lifecycle
    from main_logic.core import streaming as core_streaming

    lifecycle_source = inspect.getsource(core_lifecycle)
    assert "session.context_tools_provider = lambda: music_context_tools(self)" in lifecycle_source
    source = inspect.getsource(core_streaming)
    bind = source.index("listening_token = bind_listening_packet(message)")
    send = source.index("await self.session.stream_text(data, **stream_text_kwargs)", bind)
    reset = source.index("reset_listening_packet(listening_token)", send)
    assert bind < send < reset
    # Only the text turn binds; nothing else in the module does.
    assert source.count("bind_listening_packet(") == 1


def test_a_voice_session_keeps_receiving_routine_receipts_as_passive_background():
    from main_logic.omni_realtime_client import OmniRealtimeClient

    manager = _Manager()
    manager.session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    handle_music_playback_state(manager, _receipt("playing"))
    assert len(manager.callbacks) == 1
    assert manager.callbacks[0]["delivery_mode"] == "passive"
    assert manager._music_confirmed_state["state"] == "playing"


def test_the_report_on_a_new_connection_restores_the_record_after_a_drop():
    manager, old_socket, new_socket = _Manager(), object(), object()
    handle_music_playback_state(manager, _receipt(), websocket=old_socket)
    music_context.clear_music_playback_connection(manager, old_socket)
    assert music_context.music_context_tools(manager) == ()
    # The player re-reports exactly the same receipt on the new connection.
    assert handle_music_playback_state(manager, _receipt(), websocket=new_socket) is True
    assert {tool.definition.name for tool in music_context.music_context_tools(manager)} == MUSIC_TOOLS
    assert manager._music_playback_websocket is new_socket


@pytest.mark.parametrize("state, queued", [("playing", True), ("paused", True), ("ended", True), ("error", False)])
def test_a_new_voice_session_gets_the_live_record_as_passive_background(state, queued):
    from main_logic.music_playback import queue_live_record_for_voice

    manager = _Manager()
    handle_music_playback_state(manager, _receipt(state))  # no session yet: routine receipts stay local
    manager.callbacks.clear()
    assert queue_live_record_for_voice(manager) is queued
    if queued:
        callback = manager.callbacks[-1]
        assert callback["delivery_mode"] == "passive"
        assert callback["metadata"]["state"] == state
        assert callback["metadata"]["playback_started_at"] == 1000.0
        assert "晴天" in callback["detail"]


def test_a_buffering_record_is_handed_to_voice_with_its_song_id():
    from main_logic.music_playback import queue_live_record_for_voice

    manager = _Manager()
    handle_music_playback_state(manager, _receipt("buffering"))
    assert manager.callbacks == []
    assert queue_live_record_for_voice(manager) is True
    assert "正在缓冲" in manager.callbacks[-1]["detail"]
    assert manager.callbacks[-1]["metadata"]["netease_id"] == 186016


def test_no_live_record_queues_nothing_for_voice():
    from main_logic.music_playback import queue_live_record_for_voice

    manager = _Manager()
    assert queue_live_record_for_voice(manager) is False
    handle_music_playback_state(manager, _receipt("ended"))
    manager._music_confirmed_state["confirmed_at"] -= MUSIC_CONTEXT_RECENT_SECONDS + 5
    assert queue_live_record_for_voice(manager) is False
    assert manager.callbacks == []


def test_both_realtime_session_constructions_queue_the_record():
    import inspect

    from main_logic.core import lifecycle as core_lifecycle

    source = inspect.getsource(core_lifecycle)
    for anchor in ("new_session = OmniRealtimeClient(", "self.pending_session = OmniRealtimeClient("):
        start = source.index(anchor)
        constructed = source.index("turn_admission_lock=self._voice_proactive_inject_lock,", start)
        window = source[constructed:constructed + 200]
        assert "self._queue_music_record_for_voice()" in window, anchor


def test_a_re_report_on_a_new_connection_before_the_old_one_closes_keeps_the_record():
    manager, old_socket, new_socket = _Manager(), object(), object()
    handle_music_playback_state(manager, _receipt(), websocket=old_socket)
    assert handle_music_playback_state(manager, _receipt(), websocket=new_socket) is False  # duplicate
    music_context.clear_music_playback_connection(manager, old_socket)
    assert music_context.music_context_state(manager) is not None
    music_context.clear_music_playback_connection(manager, new_socket)
    assert music_context.music_context_state(manager) is None
