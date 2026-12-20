"""Automatic game and viewing lines yield to the current participant."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import runtime
from main_routers import watch_together_router as watch
from main_routers.game_router import runtime as games
from . import test_watch_together_live as viewing
from .game_route_test_helpers import gr_patch_all, reset_game_route_state
from .test_game_router import _FakeGameRouteManager, _FakeRequest

scene = viewing.scene
pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _enable(manager, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager.lanlan_name = "Lan"
    manager.lanlan_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager.session = SimpleNamespace(_client_vad_active=False)
    return runtime.get_runtime(manager)


@pytest.fixture
def player(monkeypatch):
    manager = _FakeGameRouteManager()
    owner = _enable(manager, monkeypatch)
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_append_game_session_debug_log", lambda *a, **k: None)
    with reset_game_route_state():
        yield manager
    owner.revoke()


async def _speak(game, event, request="one"):
    return await games.game_project_speak(game, _FakeRequest({
        "line": "Go!", "lanlan_name": "Lan", "session_id": "match",
        "request_id": request, "event": event, "interrupt_audio": True,
    }))


@pytest.mark.parametrize("game", ["soccer", "badminton", "air-basketball", "drawing-guess"])
async def test_game_speech_yields_without_blocking_the_next_event(player, game):
    games._activate_game_route(game, "match", "Lan")
    desk = player._role_runtime.component("work")
    desk.quiet = True
    assert not (await _speak(game, {}))["ok"]
    desk.quiet = False
    player.session._client_vad_active = True
    assert not (await _speak(game, {}))["ok"]
    player.session._client_vad_active = False
    assert not player.spoken
    assert (await _speak(game, {}))["audio_sent"]
    assert not (await _speak(game, {}))["ok"]
    assert (await _speak(game, {}, "two"))["audio_sent"]
    assert len(player.spoken) == 2


@pytest.mark.parametrize("game,event", [
    ("soccer", {"hasUserSpeech": True}), ("soccer", {"hasUserText": True}),
    ("badminton", {"kind": "user_reply"}), ("drawing-guess", {"isUserReply": True}),
])
async def test_direct_game_response_is_welcome_during_quiet(player, game, event):
    games._activate_game_route(game, "match", "Lan")
    player._role_runtime.component("work").quiet = True
    assert (await _speak(game, event))["audio_sent"]


async def test_game_queued_before_new_input_cannot_interrupt(player):
    games._activate_game_route("soccer", "match", "Lan")
    player._sdk_game_speech_output_lock = asyncio.Lock()
    async with player._sdk_game_speech_output_lock:
        pending = asyncio.create_task(_speak("soccer", {"kind": "goal"}))
        await asyncio.sleep(0)
        assert player._sdk_game_speech_pending_count == 1
        runtime.interrupt(player)
    assert not (await pending)["ok"]
    assert not player.spoken
    assert (await _speak("soccer", {"kind": "goal"}, "two"))["audio_sent"]


async def test_failed_speech_is_retryable(player):
    games._activate_game_route("soccer", "match", "Lan")
    player.mirror_assistant_speech = AsyncMock(side_effect=[
        {"ok": False, "audio_sent": False},
        {"ok": True, "audio_queued": True, "audio_sent": False},
    ])
    assert not (await _speak("soccer", {}))["ok"]
    assert (await _speak("soccer", {}))["audio_queued"]
    assert not (await _speak("soccer", {}))["ok"]
    assert player.mirror_assistant_speech.await_count == 2


@pytest.mark.parametrize("action", ["interject", "intermission"])
async def test_busy_watch_keeps_cues_without_generation(scene, monkeypatch, action):
    owner = _enable(scene.manager, monkeypatch)
    cue = viewing._cue("gift")
    scene.inbox.accept(cue)
    request = viewing._request(action=action, position=10, gap=5)
    scene.manager._independent_asr_user_turn_active = lambda: True
    assert await watch.live(request) == {"lines": []}
    scene.manager._independent_asr_user_turn_active = lambda: False
    owner.component("work").quiet = True
    assert await watch.live(request) == {"lines": []}
    assert scene.inbox.pending == 1 and viewing._ack(cue) is None
    scene.compose.assert_not_awaited()
    scene.speak.assert_not_awaited()
    owner.component("work").quiet = False
    assert (await watch.live(request))["lines"]
    assert viewing._ack(cue) is True
    owner.revoke()


@pytest.mark.parametrize("change", ["other_video", "input", "quiet"])
async def test_watch_checks_during_generation_and_after_synthesis(scene, monkeypatch, change):
    owner = _enable(scene.manager, monkeypatch)
    cue = viewing._cue("gift")
    scene.inbox.accept(cue)
    scene.state["watch_together_id"] = "first"

    async def compose(*args, **kwargs):
        if change == "other_video":
            scene.state["watch_together_id"] = "second"
        return ["summary"]

    async def speak(*args, **kwargs):
        if change == "input":
            scene.manager.session._client_vad_active = True
        else:
            owner.component("work").quiet = True
        return scene.speak.return_value

    scene.compose.side_effect = compose
    scene.speak.side_effect = speak
    assert await watch.live(viewing._request(action="intermission")) == {"lines": []}
    assert scene.speak.await_count == int(change != "other_video")
    assert viewing._ack(cue) is False
    assert not scene.state[watch._LIVE_BUSY_KEY]
    owner.revoke()


async def test_cancelled_game_worker_releases_request_for_retry(player):
    games._activate_game_route("soccer", "match", "Lan")
    started = asyncio.Event()
    original = player.mirror_assistant_speech

    async def pending(*args, **kwargs):
        started.set()
        await asyncio.Future()

    player.mirror_assistant_speech = pending
    request = asyncio.create_task(_speak("soccer", {}))
    try:
        await asyncio.wait_for(started.wait(), 2)
    finally:
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert not getattr(player, "_sdk_game_speech_pending_count", 0)
    player.mirror_assistant_speech = original
    assert (await _speak("soccer", {}))["audio_sent"]
