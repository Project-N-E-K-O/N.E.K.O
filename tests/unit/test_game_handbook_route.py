"""Game takeover sees main-socket input before the ordinary chat handler."""

import asyncio
import json
import os
import threading
import time
from itertools import count
from unittest.mock import AsyncMock, Mock

import pytest

from main_routers import game_router
from main_routers.game_router._runtime_chat import _run_game_chat
from tests.unit.game_route_test_helpers import gr_patch_all
from tests.unit.test_game_library import answer, label, match as match, pending_question
from tests.unit.test_life_text_ingress import chat as chat
from utils import external_route_registry as routes
from utils.locale_text import get_locale_text

from tests.support.websocket_source_harness import read_websocket_source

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

    async def send(text, *, approve=False, **options):
        message = {"input_type": "text", "data": text, "request_id": f"req-{next(ids)}", **options}
        before = manager.render_chat_blocks.await_count
        assert await routes.route_external_stream_message(manager.lanlan_name, message) is routes.RouteClaim.CLAIMED
        if approve:
            assert await answer(chat) == "applied"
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
    if cold:
        # A cold game chat can display a page without an active confirmation channel.
        assert await send("收藏这条游戏教程") is None
    else:
        assert await send("收藏这条游戏教程", approve=True) == label("zh-CN", "saved")
    match("badminton", "later")
    expected = label("zh-CN", "missing") if cold else page
    assert await send("看看你的游戏笔记", source="legacy-text-button") == expected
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


@pytest.mark.parametrize("command", [None, "这局别剧透", "这款游戏以后只陪我玩，不主动讲攻略"])
@pytest.mark.parametrize("kind,elapsed", [("long_aim", 6.1), ("very_long_aim", 10.1), ("long_aim", 10.2)])
async def test_in_flight_long_aim_drops_a_revoked_tip(playing, chat, match, command, kind, elapsed, monkeypatch):
    from main_logic.role_runtime import game_hint
    from main_routers.game_router import runtime as games
    from utils import game_route_state

    send, model = playing
    name = chat.manager.lanlan_name
    state = match()
    state.update(lanlan_name=name, session_id="m1")
    gr_patch_all(monkeypatch, "_game_route_states", game_route_state._game_route_states)
    choice = game_hint.choice(chat, state)
    await choice.pending
    assert choice.disabled is False
    gr_patch_all(monkeypatch, "_refresh_game_session_instructions", AsyncMock())

    async def respond(_text, turn_context=None):
        if elapsed < 10:
            assert "badminton.startTutorial.charge" in turn_context.request_ephemeral().content
        else:
            assert turn_context is None
        if command:
            # The response is already in flight when the typed opt-out arrives.
            await send(command, approve=command != "这局别剧透")
            pending = chat.component("games").choice.pending
            if pending is not None:
                await pending
                assert chat.component("games").choice.disabled is True
        chunks.append("注意蓄力")

    chunks = []
    session = Mock(stream_text=AsyncMock(side_effect=respond))
    entry = dict(lanlan_name=name, game_type="badminton", session_id="m1", session=session,
                 reply_chunks=chunks, character_prompt="", user_language="zh-CN",
                 last_activity=time.time(), lock=asyncio.Lock(), instructions="stub")
    monkeypatch.setitem(games._game_sessions, games._game_session_key(name, "badminton", "m1"), entry)
    event = {"kind": kind, "mode": "duel", "aim_duration": elapsed,
             "currentState": {"game": "badminton", "mode": "duel"}}
    result = await _run_game_chat("badminton", "m1", event, character_name=name, expected_route_state=state)
    assert not result.get("error"), result
    session.stream_text.assert_awaited_once()
    model.assert_not_awaited()
    if command:
        assert result["line"] == "" and result.get("skipped")
        assert result["suppress_fallback"] and result["control"] == {}
        assert chunks == []
    else:
        assert result["line"] == "注意蓄力"


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("boundary", ["window", "renewed", "input", "round", "committed"])
async def test_hint_worker_rechecks_before_mutating_the_marker(playing, chat, match, monkeypatch, boundary, restore):
    from main_logic import game_hint_preferences
    from main_logic.role_runtime import install_game, install_life

    send, model = playing
    identity = install_life.profile(chat)
    manager = chat.manager
    assert game_hint_preferences.set(identity, "badminton", restore)
    save = game_hint_preferences.set
    started, release = threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    live = install_game._live

    def checked_route(name, game=None):
        if game is None:
            assert asyncio.get_running_loop() is loop
        return live(name, game)

    def worker(*args, **kwargs):
        # The job has left the event loop. Pause before file work, or after the
        # actual disk change to prove that a late handoff cannot undo a commit.
        if boundary == "committed":
            result = save(*args, **kwargs)
        started.set()
        if not release.wait(5):
            raise TimeoutError("hint worker not released")
        return result if boundary == "committed" else save(*args, **kwargs)

    store = Mock(side_effect=worker)
    monkeypatch.setattr(install_game, "_live", checked_route)
    monkeypatch.setattr(game_hint_preferences, "set", store)
    await send("恢复这款游戏的默认提示" if restore else "这款游戏以后只陪我玩，不主动讲攻略")
    confirmation = asyncio.create_task(answer(chat))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        if boundary == "renewed":
            manager.websocket._neko_action_scope = "renewed"
        elif boundary == "input":
            await send("你刚才是不是在放水？")
        elif boundary == "round":
            match(activation="later")
        else:
            manager.websocket = Mock(send_json=AsyncMock(), _neko_action_scope="controller")
    finally:
        release.set()
    result = await confirmation
    expected = not restore if boundary == "committed" else restore
    assert game_hint_preferences.read(identity, "badminton") is expected
    assert chat.component("games").choice.disabled is expected
    assert result == ("applied" if boundary == "committed" else "not_taken")
    store.assert_called_once()
    assert model.await_count == int(boundary == "input")


@pytest.mark.parametrize("change", ["window", "input"])
async def test_hint_opt_out_superseded_after_fsync(playing, chat, monkeypatch, change):
    from main_logic import game_hint_preferences
    from main_logic.role_runtime import install_life

    send, model = playing
    identity = install_life.profile(chat)
    marker = game_hint_preferences._marker(identity, "badminton")
    assert game_hint_preferences.read(identity, "badminton") is False
    synced, release = threading.Event(), threading.Event()
    fsync = os.fsync

    def pause_after_sync(fd):
        fsync(fd)
        synced.set()
        if not release.wait(5):
            raise TimeoutError("hint marker not released")

    await send("这款游戏以后只陪我玩，不主动讲攻略")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", pause_after_sync)
            confirmation = asyncio.create_task(answer(chat))
            assert await asyncio.to_thread(synced.wait, 3)
        # Only the staged file exists. The confirmation must still be revocable.
        staged, = marker.parent.iterdir()
        assert staged != marker and staged.stat().st_size > 0
        if change == "input":
            await send("你刚才是不是在放水？")
        else:
            chat.manager.websocket = Mock(send_json=AsyncMock(), _neko_action_scope="controller")
    finally:
        release.set()

    assert await confirmation == "not_taken"
    assert game_hint_preferences.read(identity, "badminton") is False
    assert chat.component("games").choice.disabled is False
    assert not staged.exists()
    assert model.await_count == int(change == "input")


@pytest.mark.parametrize("change", ["input", "opted_out", "unreadable", "paused", "renewed", "later", "round", "failed"])
async def test_queued_hint_change_keeps_the_effective_preference(playing, chat, match, monkeypatch, change):
    from main_logic import game_hint_preferences
    from main_logic.role_runtime import game_hint, install_game, install_life

    send, model = playing
    state = match()
    manager = chat.manager
    games = chat.component("games")
    identity = install_life.profile(chat)
    disabled = change == "opted_out"
    disable, restore = "这款游戏以后只陪我玩，不主动讲攻略", "恢复这款游戏的默认提示"
    started, release = threading.Event(), threading.Event()
    saved = game_hint_preferences.set
    writes = []

    def write(profile, game, value, **kwargs):
        writes.append(value)
        if len(writes) == 1:
            # The previous command already reached disk. Its receipt is still in flight.
            assert saved(profile, game, value, **kwargs)
            started.set()
            return release.wait(5)
        return change != "failed" and saved(profile, game, value, **kwargs)

    monkeypatch.setattr(game_hint_preferences, "set", write)
    notices = asyncio.Queue()
    manager.send_status.side_effect = lambda text, **kwargs: notices.put_nowait(text)

    async def approve(text):
        await send(text)
        task = asyncio.create_task(answer(chat))
        assert await asyncio.wait_for(notices.get(), 3) == label("zh-CN", "hintChoice")
        return task

    later = None
    try:
        first = await approve(disable if disabled else restore)
        assert await asyncio.to_thread(started.wait, 3)
        assert game_hint_preferences.read(identity, "badminton") is disabled
        second = await approve(restore if disabled else disable)
        assert not second.done() and writes == [disabled]
        if change == "later":
            later = await approve(disable)
        elif change == "round":
            state = match(activation="next")
            game_hint.choice(chat, state)
        elif change == "paused":
            await send("这局别剧透")
            assert notices.get_nowait() == label("zh-CN", "hintChoice")
        elif change == "renewed":
            manager.websocket._neko_action_scope = "renewed"
        elif change != "failed":
            if change == "unreadable":
                monkeypatch.setattr(game_hint_preferences, "read", Mock(return_value=None))
            await send("你刚才是不是在放水？")
        latest = games.choice
    finally:
        release.set()

    assert await first == "applied"
    assert await second == "not_taken"
    if later is not None:
        assert await later == "applied"
    if latest.pending is not None:
        await latest.pending
    assert games.choice is latest
    assert writes == ([False, True] if change in ("later", "failed") else [disabled])
    if change == "failed":
        assert notices.get_nowait() == label("zh-CN", "hintNotSaved")
    assert notices.empty()
    expected = None if change in ("failed", "unreadable") else (disabled or change == "later")
    assert latest.disabled is expected
    event = {"kind": "long_aim", "mode": "duel", "aim_duration": 6.1,
             "currentState": {"game": "badminton", "mode": "duel"}}
    options, current = await install_game.aim_options(manager, state, event)
    assert current()
    facts = options["turn_context"].request_ephemeral().content
    assert ("badminton.startTutorial.charge" in facts) == (expected is False and change != "paused")
    assert model.await_count == int(change in ("input", "opted_out", "unreadable"))


@pytest.mark.parametrize("entry,outcome", [
    (entry, outcome)
    for entry in ("game", "chat")
    for outcome in ("failed", "exception", "saved", "language", "ui_language", "during_lookup", "next_chat", "replaced")
] + [("game", outcome) for outcome in ("round", "window", "role", "exit")])
async def test_hint_write_failure_only_notifies_the_current_choice(playing, chat, match, monkeypatch, entry, outcome):
    from main_logic import game_hint_preferences
    from tests.unit.test_life_text_ingress import _input

    routed, model = playing
    manager = chat.manager
    ids = count()

    async def send(text):
        if entry == "game":
            return await routed(text)
        marker = Mock()
        await manager._process_stream_input(
            _input(data=text, request_id=f"hint-{next(ids)}"), on_dispatch_attempted=marker,
        )
        marker.assert_called_once_with()

    games = chat.component("games")
    state = match()
    started, release = threading.Event(), threading.Event()

    def write(_identity, _game, disabled, **kwargs):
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
    announced = asyncio.Event()
    manager.send_status.side_effect = lambda *args, **kwargs: announced.set()
    replacement = None
    if outcome == "ui_language":
        manager._user_language_explicit = True
        manager._conversation_turn_language = "zh-CN"
    if outcome == "during_lookup":
        def switch_language(language, key, *args, **kwargs):
            if key == "companionSession.gameHandbook.hintNotSaved" and language == "zh-CN":
                manager.user_language = "en"
            return get_locale_text(language, key, *args, **kwargs)

        monkeypatch.setattr("utils.locale_text.get_locale_text", switch_language)
    try:
        # The user command must finish while storage is still blocked.
        await asyncio.wait_for(send("这款游戏以后只陪我玩，不主动讲攻略"), timeout=2)
        manager.session.stream_text.assert_not_awaited()
        store.assert_not_called()
        confirmation = asyncio.create_task(answer(chat))
        assert await asyncio.to_thread(started.wait, 2)
        await asyncio.wait_for(announced.wait(), 2)
        manager.send_status.assert_awaited_once_with(accepted)
        manager._send_turn_end_to_frontend.assert_awaited_once()
        pending = games.choice.pending
        assert pending and not pending.done()

        if outcome == "language":
            manager.user_language = "en"
        elif outcome == "ui_language":
            from main_routers.websocket_router import _apply_session_language_message

            _apply_session_language_message(manager, {"action": "language_update", "render_language": "en"})
        elif outcome == "next_chat":
            await asyncio.wait_for(send("你刚才是不是在放水？"), timeout=2)
        elif outcome == "round":
            match(activation="later")
        elif outcome == "window":
            manager.websocket = Mock()
        elif outcome == "role":
            chat.revoke()
        elif outcome == "exit":
            state["_exit_flow_started"] = True
        elif outcome == "replaced":
            await asyncio.wait_for(send("恢复这款游戏的默认提示"), timeout=2)
            replacement = asyncio.create_task(answer(chat))
    finally:
        release.set()

    assert await confirmation == ("applied" if outcome == "saved" else "not_taken")
    if replacement is not None:
        assert await replacement == "applied"
    await pending
    if games.choice.pending is not None:
        await games.choice.pending
    notices = [item.args[0] for item in manager.send_status.await_args_list]
    commands = 2 if outcome == "replaced" else 1
    assert store.call_count == manager._send_turn_end_to_frontend.await_count == commands
    if outcome == "next_chat" and entry == "game":
        model.assert_awaited_once()
        assert model.await_args.args[2]["userText"] == "你刚才是不是在放水？"
    else:
        model.assert_not_awaited()
    if outcome == "next_chat" and entry == "chat":
        manager.session.stream_text.assert_awaited_once()
        assert manager.session.stream_text.await_args.args[0] == "你刚才是不是在放水？"
    else:
        manager.session.stream_text.assert_not_awaited()
    if outcome == "during_lookup":
        assert manager.user_language == "en"
    if outcome == "ui_language":
        assert manager._conversation_render_language == "en"
        assert manager.user_language == manager._conversation_turn_language == "zh-CN"
        assert manager._user_language_explicit is True
        assert notices == [accepted, label("en", "hintNotSaved")]
    elif outcome in ("failed", "exception", "language", "during_lookup"):
        assert len(notices) == 2
        assert notices[1] and notices[1] == label(manager.user_language, "hintNotSaved")
    else:
        assert notices == [accepted] * commands


@pytest.mark.parametrize("entry", ["game", "chat"])
async def test_hint_preference_without_storage_reports_failure_instead_of_acceptance(playing, chat, monkeypatch, entry):
    from main_logic import game_hint_preferences
    from tests.unit.test_life_text_ingress import _input

    send, model = playing
    manager = chat.manager
    monkeypatch.setattr(manager._config_manager, "app_docs_dir", None)
    store = Mock()
    monkeypatch.setattr(game_hint_preferences, "set", store)

    command = "这款游戏以后只陪我玩，不主动讲攻略"
    if entry == "game":
        await send(command)
    else:
        marker = Mock()
        await manager._process_stream_input(_input(data=command), on_dispatch_attempted=marker)
        marker.assert_called_once_with()
    manager.session.stream_text.assert_not_awaited()
    assert chat.component("games").paused is None
    assert await answer(chat) == "not_taken"
    assert chat.component("games").paused == "first"
    store.assert_not_called()
    model.assert_not_awaited()
    manager._send_turn_end_to_frontend.assert_awaited_once()
    failure = label("zh-CN", "hintNotSaved")
    assert failure
    manager.send_status.assert_awaited_once_with(
        failure, message_key="companionSession.gameHandbook.hintNotSaved",
    )


@pytest.mark.parametrize("entry,queued", [("chat", False), ("game", False), ("game", True)])
async def test_hint_failure_uses_window_language_at_display(playing, chat, monkeypatch, entry, queued):
    from starlette.websockets import WebSocketState

    from main_logic import game_hint_preferences
    from main_routers.websocket_router import _apply_session_language_message
    from tests.support.websocket_source_harness import _run_settings_node_harness
    from tests.unit.test_life_text_ingress import _input

    send, model = playing
    manager = chat.manager
    manager._user_language_explicit = True
    frames = []
    notified = asyncio.Event()

    def receive(data):
        frames.append(json.loads(data))
        if len(frames) == 2:
            notified.set()

    manager.websocket = Mock(client_state=WebSocketState.CONNECTED, send_text=AsyncMock(side_effect=receive),
                             send_json=AsyncMock(), _neko_action_scope="controller")
    del manager.send_status  # Exercise the actual status envelope.
    store = Mock(return_value=False)
    monkeypatch.setattr(game_hint_preferences, "set", store)
    lookups = []

    def change_language(language, key, *args, **kwargs):
        if key == "companionSession.gameHandbook.hintNotSaved":
            lookups.append(language)
            if not queued:
                manager.set_render_language("en" if language == "zh-CN" else "ja")
        return get_locale_text(language, key, *args, **kwargs)

    monkeypatch.setattr("utils.locale_text.get_locale_text", change_language)
    command = "这款游戏以后只陪我玩，不主动讲攻略"
    if entry == "game":
        await send(command)
    else:
        await manager._process_stream_input(_input(data=command), on_dispatch_attempted=Mock())
    assert await answer(chat) == "not_taken"
    await asyncio.wait_for(notified.wait(), timeout=5)
    assert chat.component("games").choice.disabled is None
    store.assert_called_once()
    model.assert_not_called()
    manager.session.stream_text.assert_not_called()
    manager._send_turn_end_to_frontend.assert_awaited_once()
    accepted, failure = frames
    assert accepted == {"type": "status", "message": label("zh-CN", "hintChoice")}
    assert lookups == (["zh-CN"] if queued else ["zh-CN", "en"])
    assert failure["type"] == "status" and failure["message"] == label(lookups[-1], "hintNotSaved")
    if queued:
        # The server processes the pending UI update only after writing the failure frame.
        _apply_session_language_message(manager, {"action": "language_update", "render_language": "en"})
    locale = manager._conversation_render_language
    assert locale == ("en" if queued else "ja")

    source = read_websocket_source()
    start = source.index("var criticalErrorCodes = [")
    end = source.index("if (statusCode === 'CHARACTER_DISCONNECTED')", start)
    result = _run_settings_node_harness(
        f"const failure = {json.dumps(failure)}, locale = {json.dumps(locale)};\n"
        + """
        const assert = require('node:assert/strict');
        const i18n = require(process.cwd() + '/static/libs/i18next.min.js').createInstance();
        const resources = {};
        for (const lang of ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW']) {
            resources[lang] = { translation: require(process.cwd() + '/static/locales/' + lang + '.json') };
        }
        i18n.init({ lng: locale, fallbackLng: 'zh-CN', resources });
        const toasts = [];
        const window = {
            i18n,
            t: (key, options) => i18n.t(key, options),
            showStatusToast: message => toasts.push(message),
        };
        function dispatch(response, statusCode = null) {
        """ + source[start:end] + """
        }
        dispatch(failure);
        assert.deepEqual(toasts.splice(0), [resources[locale].translation.companionSession.gameHandbook.hintNotSaved]);
        dispatch({ ...failure, message_key: 'companionSession.gameHandbook.hintChoice' });
        dispatch({ ...failure, message_key: undefined });
        // Both a missing bundle and a loaded but incomplete bundle can fall back to Chinese.
        i18n.removeResourceBundle(locale, 'translation');
        dispatch(failure);
        i18n.addResourceBundle(locale, 'translation', {});
        dispatch(failure);
        assert.deepEqual(toasts.splice(0), Array(4).fill(failure.message));
        delete window.i18n;
        dispatch(failure);
        window.i18n = { language: locale, getResource: () => '' };
        dispatch(failure);
        window.i18n.getResource = () => failure.message_key;
        dispatch(failure);
        window.i18n.getResource = () => { throw new Error('translations not ready'); };
        dispatch(failure);
        window.translateStatusMessage = () => 'existing translation';
        window.i18n.getResource = () => 'wrong status';
        dispatch(failure, 'MEMORY_SUMMARY_CONFIG_ERROR');
        assert.deepEqual(toasts, [...Array(4).fill(failure.message), 'existing translation']);
        """
    )
    assert result.returncode == 0, result.stderr


async def test_handbook_survives_five_seconds_between_game_heartbeats(playing, match, chat):
    send, model = playing
    state = match()
    state["last_heartbeat_at"] -= 5
    page = get_locale_text("zh-CN", "badminton.startTutorial.charge", "")
    assert page and (await send("打开游戏手册") or "").split("\n")[0] == page
    assert await send("收藏这条游戏教程", approve=True) == label("zh-CN", "saved")
    assert await send("看看你的游戏笔记") == page
    model.assert_not_awaited()
    chat.manager.send_status.assert_not_awaited()
    ends = chat.manager._send_turn_end_to_frontend.await_args_list
    assert [item.args[0]["request_id"] for item in ends] == ["req-0", "req-1", "req-2"]


@pytest.mark.parametrize("change", ["language", "stopped", "page_exit", "input", "role", "reconnect"])
async def test_interrupted_save_finishes_only_its_own_live_chat_turn(playing, match, chat, monkeypatch, change):
    from main_logic.role_runtime import game_library, runtime

    send, model = playing
    manager = chat.manager
    state = match()
    assert await send("打开游戏手册")
    manager.render_chat_blocks.reset_mock()
    manager._send_turn_end_to_frontend.reset_mock()
    write = Mock(wraps=game_library._bookmark)
    monkeypatch.setattr(game_library, "_bookmark", write)

    async def during_activity():
        if change == "language":
            manager.user_language = "en"
        elif change == "stopped":
            state["game_started"] = False
        elif change == "input":
            runtime.interrupt(manager)
        elif change == "role":
            chat.revoke()
        elif change == "reconnect":
            manager.websocket = Mock()

    manager.send_user_activity.side_effect = during_activity
    if change == "page_exit":
        page = game_library._page

        def exit_while_loading(*args):
            state["_exit_flow_started"] = True
            return page(*args)

        monkeypatch.setattr(game_library, "_page", exit_while_loading)

    assert await send("收藏这条游戏教程") is None
    write.assert_not_called()
    model.assert_not_awaited()
    manager.render_chat_blocks.assert_not_awaited()
    if change in ("input", "role", "reconnect"):
        manager.send_status.assert_not_awaited()
        manager._send_turn_end_to_frontend.assert_not_awaited()
    else:
        manager._send_turn_end_to_frontend.assert_awaited_once()
        assert manager._send_turn_end_to_frontend.await_args.args[0]["request_id"] == "req-1"
        notice = label(manager.user_language, "interrupted")
        assert notice
        manager.send_status.assert_awaited_once_with(notice)


async def test_dropped_save_card_after_language_change_reports_once_without_replay(playing, chat, monkeypatch):
    from starlette.websockets import WebSocketState

    from main_logic.core.turn import TurnMixin
    from main_logic.role_runtime import game_library

    send, model = playing
    manager = chat.manager
    manager.websocket = Mock(client_state=WebSocketState.CONNECTED, _neko_action_scope="controller")
    page = await send("打开游戏手册")
    write = Mock(wraps=game_library._bookmark)
    monkeypatch.setattr(game_library, "_bookmark", write)

    async def drop_card(payload):
        if payload.get("type") == "chat_blocks":
            manager.user_language = "en"
            raise OSError("card not sent")

    manager.websocket.send_json = AsyncMock(side_effect=drop_card)
    manager.render_chat_blocks.side_effect = TurnMixin.render_chat_blocks.__get__(manager)
    assert await send("收藏这条游戏教程", approve=True) == label("zh-CN", "saved")
    manager.send_status.assert_awaited_once_with(label("en", "interrupted"))
    write.assert_called_once()
    assert write.call_args.args[2] == "save"
    manager.user_language = "zh-CN"
    manager.render_chat_blocks.side_effect = None
    assert await send("看看你的游戏笔记") == page.splitlines()[0]
    assert [c.args[0]["request_id"] for c in manager._send_turn_end_to_frontend.await_args_list] == [
        "req-0", "req-1", "req-2",
    ]
    model.assert_not_awaited()


@pytest.mark.parametrize("stage", ["load", "rejected", "sent", "unknown"])
async def test_streaming_handbook_changes_round_before_or_during_card_delivery(chat, match, monkeypatch, stage):
    from main_logic.role_runtime import game_library
    from tests.unit.test_life_text_ingress import _input

    match()
    manager = chat.manager
    manager.send_status = AsyncMock()
    page = game_library._page

    def load(*args):
        result = page(*args)
        match(activation="later")
        return result

    async def render(*args, **kwargs):
        match(activation="later")
        return {"rejected": False, "sent": True, "unknown": None}[stage]

    if stage == "load":
        monkeypatch.setattr(game_library, "_page", load)
    else:
        manager.render_chat_blocks.side_effect = render

    try:
        await manager._process_stream_input(_input(data="打开游戏手册", request_id="local-book"))
        manager.session.stream_text.assert_not_awaited()
        manager._send_turn_end_to_frontend.assert_awaited_once()
        assert manager._send_turn_end_to_frontend.await_args.args[0]["request_id"] == "local-book"
        if stage == "load":
            manager.render_chat_blocks.assert_not_awaited()
        else:
            manager.render_chat_blocks.assert_awaited_once()
        if stage in ("load", "rejected"):
            manager.send_status.assert_awaited_once_with(label("zh-CN", "interrupted"))
        else:
            manager.send_status.assert_not_awaited()
    finally:
        await chat.aclose()


@pytest.mark.parametrize("change", ["reject", "round", "window", "input", "undelivered"])
@pytest.mark.parametrize("command,key", [
    ("这款游戏以后只陪我玩，不主动讲攻略", "disableHints"),
    ("恢复这款游戏的默认提示", "resetHints"),
    ("收藏这条游戏教程", "bookSave"),
    ("取消收藏这条游戏教程", "bookForget"),
])
async def test_lasting_game_change_needs_its_original_card(
    playing, match, chat, monkeypatch, command, key, change,
):
    from main_logic import game_hint_preferences
    from main_logic.role_runtime import action_confirm, game_library, runtime

    send, model = playing
    manager = chat.manager
    state = match()
    write = Mock()
    monkeypatch.setattr(game_hint_preferences, "set", write)
    monkeypatch.setattr(game_library, "_bookmark", write)
    if key == "bookSave":
        assert await send("打开游戏手册")
    if change == "undelivered":
        manager.websocket.send_json.side_effect = OSError("card not sent")
    assert await send(command) is None
    write.assert_not_called()
    if change == "undelivered":
        await asyncio.sleep(0)
        assert not action_confirm.pending(chat)
    else:
        frame = await pending_question(chat)
        template = get_locale_text("zh-CN", "companionSession.intentConfirm." + key, "")
        assert frame["question"]["question"] == template.format(game=label("zh-CN", "source_badminton"))
        if change == "round":
            state["_route_activation_id"] = "next"
        elif change == "window":
            manager.websocket = Mock()
        elif change == "input":
            runtime.interrupt(manager)
        result = await answer(chat, "no" if change == "reject" else "yes", frame=frame)
        assert result == ("declined" if change == "reject" else "not_taken")
        assert await answer(chat, frame=frame) == "not_taken"
    assert chat.component("games").paused is None
    assert chat.component("games").choice is None
    write.assert_not_called()
    model.assert_not_awaited()


async def test_approval_cannot_save_a_revised_tutorial(playing, chat, monkeypatch):
    from main_logic.role_runtime import game_library

    send, model = playing
    assert await send("打开游戏手册")
    assert await send("收藏这条游戏教程") is None
    frame = await pending_question(chat)
    monkeypatch.setattr(game_library, "_page", lambda *_: ("updated", "another revision"))
    write = Mock()
    monkeypatch.setattr(game_library, "_bookmark", write)
    assert await answer(chat, frame=frame) == "not_taken"
    write.assert_not_called()
    assert chat.manager.render_chat_blocks.await_args.args[0][0]["text"] == label("zh-CN", "needPage")
    model.assert_not_awaited()
