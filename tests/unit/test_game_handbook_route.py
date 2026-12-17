"""Game takeover sees main-socket input before the ordinary chat handler."""

import asyncio
import threading
from itertools import count
from unittest.mock import AsyncMock, Mock

import pytest

from main_routers import game_router
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_game_library import label, match as match
from tests.unit.test_life_text_ingress import chat as chat
from utils import external_route_registry as routes
from utils.locale_text import get_locale_text

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def playing(chat, match, monkeypatch):
    manager = chat.manager
    manager.mirror_user_input = AsyncMock()
    manager.send_user_activity = AsyncMock()
    manager.send_status = AsyncMock()
    model = AsyncMock(return_value={"skipped": True})
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {manager.lanlan_name: manager})
    gr_patch_all(monkeypatch, "_run_game_chat", model)
    monkeypatch.setattr(routes, "_kinds", {})
    game_router._register_external_route_kind()
    match()
    ids = count()

    async def send(text, **options):
        message = {"input_type": "text", "data": text, "request_id": f"req-{next(ids)}", **options}
        before = manager.render_chat_blocks.await_count
        assert await routes.route_external_stream_message(manager.lanlan_name, message) is routes.RouteClaim.CLAIMED
        if manager.render_chat_blocks.await_count == before:
            return None
        assert manager.render_chat_blocks.await_count == before + 1
        call = manager.render_chat_blocks.await_args
        assert call.kwargs["source"] == "system"
        part, = call.args[0]
        return part["text"]

    try:
        yield send, model
    finally:
        await chat.aclose()


@pytest.mark.parametrize("cold", [False, True])
async def test_typed_handbook_commands_are_local_during_game_takeover(playing, match, chat, cold):
    send, model = playing
    if cold:
        chat.manager.session = None
        chat.manager.websocket = Mock()
    page = get_locale_text("zh-CN", "badminton.startTutorial.charge", "")
    opened = await send("打开游戏手册", source="react-chat-window")
    model.assert_not_awaited()
    assert page and opened.splitlines()[0] == page
    assert await send("收藏这条游戏教程") == label("zh-CN", "saved")
    match("badminton", "later")
    assert await send("看看你的游戏笔记", source="legacy-text-button") == page
    model.assert_not_awaited()
    ends = chat.manager._send_turn_end_to_frontend.await_args_list
    assert [call.args[0]["request_id"] for call in ends] == ["req-0", "req-1", "req-2"]


async def test_reconnecting_before_chat_starts_cannot_save_the_previous_windows_card(playing, chat):
    send, model = playing
    chat.manager.session = None
    chat.manager.websocket = Mock()
    assert await send("打开游戏手册")
    chat.manager.websocket = Mock()
    assert await send("收藏这条游戏教程") == label("zh-CN", "needPage")
    assert await send("看看你的游戏笔记") == label("zh-CN", "missing")
    model.assert_not_awaited()


@pytest.mark.parametrize("disabled", [False, True])
async def test_ordinary_game_chat_and_disabled_runtime_stay_on_game_route(playing, monkeypatch, disabled):
    send, model = playing
    if disabled:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    text = "打开游戏手册" if disabled else "你是不是在放水？"
    assert await send(text, source="react-chat-window") is None
    model.assert_awaited_once()
    assert model.await_args.args[2]["userText"] == text


@pytest.mark.parametrize("extra", [
    {"attachments": [{"type": "image"}]},
    {"source": "synthetic-drop"},
    {"input_type": "audio", "transcript": "收藏这条游戏教程"},
])
async def test_only_plain_typed_input_can_save_a_handbook(playing, extra):
    send, model = playing
    assert await send("打开游戏手册")
    assert await send("收藏这条游戏教程", **extra) is None
    model.assert_awaited_once()
    assert await send("看看你的游戏笔记") == label("zh-CN", "missing")


@pytest.mark.parametrize("spoken", [False, True])
async def test_intervening_game_chat_invalidates_the_save_target(playing, chat, spoken):
    send, model = playing
    assert await send("打开游戏手册")
    if spoken:
        assert await routes.route_external_voice_transcript(chat.manager.lanlan_name, "再来一局！", request_id="voice")
    else:
        assert await send("再来一局！") is None
    model.assert_awaited_once()
    assert await send("收藏这条游戏教程") == label("zh-CN", "needPage")
    assert await send("看看你的游戏笔记") == label("zh-CN", "missing")
    model.assert_awaited_once()


async def test_typed_hint_preference_reaches_the_current_game(playing, chat):
    send, model = playing
    await send("这局别剧透", source="react-chat-window")
    assert chat.component("games").paused == "first"
    model.assert_not_awaited()
    chat.manager._send_turn_end_to_frontend.assert_awaited_once()
    assert chat.manager._send_turn_end_to_frontend.await_args.args[0]["request_id"] == "req-0"


@pytest.mark.parametrize("outcome", ["failed", "exception", "saved", "round", "window", "role", "exit", "replaced"])
async def test_hint_write_failure_only_notifies_the_current_choice(playing, chat, match, monkeypatch, outcome):
    from main_logic import game_hint_preferences

    send, model = playing
    manager = chat.manager
    games = chat.component("games")
    state = match()
    started, release = threading.Event(), threading.Event()

    def write(_identity, _game, disabled):
        if not disabled:  # The later restore command succeeds.
            return True
        started.set()
        if not release.wait(5):
            raise TimeoutError("blocked preference write")
        if outcome == "exception":
            raise OSError("storage unavailable")
        return outcome == "saved"

    store = Mock(side_effect=write)
    monkeypatch.setattr(game_hint_preferences, "set", store)
    accepted = label("zh-CN", "hintChoice")
    try:
        # The user command must finish while storage is still blocked.
        await asyncio.wait_for(send("这款游戏以后只陪我玩，不主动讲攻略"), timeout=2)
        assert await asyncio.to_thread(started.wait, 2)
        manager.send_status.assert_awaited_once_with(accepted)
        manager._send_turn_end_to_frontend.assert_awaited_once()
        pending = games.choice.pending
        assert pending and not pending.done()

        if outcome == "round":
            match(activation="later")
        elif outcome == "window":
            manager.websocket = Mock()
        elif outcome == "role":
            chat.revoke()
        elif outcome == "exit":
            state["_exit_flow_started"] = True
        elif outcome == "replaced":
            await asyncio.wait_for(send("恢复这款游戏的默认提示"), timeout=2)
    finally:
        release.set()

    await pending
    if games.choice.pending is not None:
        await games.choice.pending
    notices = [item.args[0] for item in manager.send_status.await_args_list]
    commands = 2 if outcome == "replaced" else 1
    assert store.call_count == manager._send_turn_end_to_frontend.await_count == commands
    model.assert_not_awaited()
    if outcome in ("failed", "exception"):
        assert len(notices) == 2
        assert notices[1] and notices[1] == label("zh-CN", "hintNotSaved")
    else:
        assert notices == [accepted] * commands


async def test_hint_preference_without_storage_reports_failure_instead_of_acceptance(playing, chat, monkeypatch):
    from main_logic import game_hint_preferences

    send, model = playing
    manager = chat.manager
    monkeypatch.setattr(manager._config_manager, "app_docs_dir", None)
    store = Mock()
    monkeypatch.setattr(game_hint_preferences, "set", store)

    await send("这款游戏以后只陪我玩，不主动讲攻略")
    assert chat.component("games").paused == "first"
    store.assert_not_called()
    model.assert_not_awaited()
    manager._send_turn_end_to_frontend.assert_awaited_once()
    failure = label("zh-CN", "hintNotSaved")
    assert failure
    manager.send_status.assert_awaited_once_with(failure)
