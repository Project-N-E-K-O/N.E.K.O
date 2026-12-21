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
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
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


async def _speak(game, event, request="one", **options):
    return await games.game_project_speak(game, _FakeRequest({
        "line": "Go!", "lanlan_name": "Lan", "session_id": "match",
        "request_id": request, "event": event, "interrupt_audio": True, **options,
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


@pytest.mark.parametrize("stage", [
    "lock", "cleanup", "activity", "text", "published", "queue", "cache", "writer", "play",
    "partial", "replaced",
])
async def test_game_rechecks_at_mirror_output(monkeypatch, stage):
    from main_logic.core.game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE
    from .test_core_game_route_memory_contract import _FakeAliveThread, _FakeConnectedWebSocket, _make_manager

    manager = _make_manager()
    owner = _enable(manager, monkeypatch)
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_append_game_session_debug_log", lambda *a, **k: None)
    manager.tts_thread = _FakeAliveThread()
    manager.websocket = _FakeConnectedWebSocket()
    manager.websocket.send_bytes = AsyncMock()
    manager._speech_output_total = 0
    manager._clear_tts_pipeline = AsyncMock()
    manager.emit_mirror_turn_end = AsyncMock()
    manager.game_speech_audio_cache_identity = lambda text: ("key", "runtime")
    manager._wait_for_game_speech_completion = AsyncMock(return_value=True)
    partial = stage in ("partial", "replaced")
    cached = partial or stage in ("cache", "writer", "play")
    frames = (b"first", b"second") if partial else (b"sound",)
    monkeypatch.setattr(GAME_SPEECH_AUDIO_CACHE, "get", lambda key: frames if cached else None)

    async def user_speaks(*args, **kwargs):
        await asyncio.sleep(0)
        manager.session._client_vad_active = True

    class QuietOnEntry:
        async def __aenter__(self):
            await asyncio.sleep(0)
            owner.component("work").quiet = True

        async def __aexit__(self, *exc):
            pass

    if stage == "lock":
        manager.lock = QuietOnEntry()
    elif stage == "cleanup":
        manager._clear_tts_pipeline = user_speaks
    elif stage == "activity":
        manager.send_user_activity = user_speaks
    elif stage == "text":
        del manager.send_character_response
        manager._push_focus_thinking = user_speaks
    elif stage == "published":
        manager.ensure_tts_pipeline_alive = user_speaks
    elif stage == "queue":
        manager.tts_cache_lock = QuietOnEntry()
    elif partial:
        send = manager.websocket.send_json

        async def after_header(message):
            await send(message)
            if message["type"] == "audio_chunk":
                owner.component("work").quiet = True
                if stage == "replaced":
                    manager.current_speech_id = "new-user-turn"

        manager.websocket.send_json = after_header
    elif stage == "cache":
        manager._ensure_audio_frame_send_lock = QuietOnEntry
    elif stage == "writer":
        original_header = manager._audio_chunk_header

        def header(speech_id):
            asyncio.get_running_loop().call_soon(setattr, manager.session, "_client_vad_active", True)
            return original_header(speech_id)

        manager._audio_chunk_header = header

    try:
        with reset_game_route_state():
            games._activate_game_route("air-basketball", "match", "Lan")
            result = await _speak(
                "air-basketball", {"kind": "match_result"},
                mirror_text=stage in ("cleanup", "activity", "text", "published"),
                reuse_synthesized_audio=cached, wait_for_audio_completion=stage == "queue",
                sdk_speech_correlation_id="game-1", playback_gain=0.6,
            )
        assert result.get("reason") != "project_tts_exception", result
        assert len(manager.sent_responses) == int(stage == "published")
        assert not manager.sync_message_queue.messages
        if stage == "lock":
            manager._clear_tts_pipeline.assert_not_awaited()
        if stage in ("lock", "cleanup", "activity"):
            assert manager.current_speech_id == "old-speech"
            assert not manager.state.events
            assert not manager.user_activity
        if partial:
            assert not result["ok"] and not result["audio_sent"]
            manager.websocket.send_bytes.assert_awaited_once_with(b"first")
            header, done = manager.websocket.sent
            assert done["type"] == "audio_done" and done["speech_id"] == header["speech_id"]
            assert manager.emit_mirror_turn_end.await_count == int(stage != "replaced")
        elif stage == "play":
            assert result["audio_sent"]
            manager.websocket.send_bytes.assert_awaited_once()
        else:
            assert not result["ok"] and not result["audio_sent"]
            assert not manager.tts_pending_chunks
            assert not manager.websocket.sent
            manager.websocket.send_bytes.assert_not_awaited()
            assert manager.emit_mirror_turn_end.await_count == int(stage == "published")
        assert not getattr(manager, "_game_speech_completion_waiter", None)
        assert not getattr(manager, "_game_speech_correlation", None)
        assert not getattr(manager, "_speech_playback_gains", None)
    finally:
        owner.revoke()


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
