"""Game takeover sees main-socket input before the ordinary chat handler."""

import asyncio
import json
import threading
import time
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from main_routers import game_router
from main_routers.game_router._runtime_chat import _run_game_chat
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
    opened = await send("/neko handbook open", source="react-chat-window")
    model.assert_not_awaited()
    assert page and opened.splitlines()[0] == page
    assert await send("/neko handbook save") == label("zh-CN", "saved")
    match("badminton", "later")
    assert await send("/neko handbook read", source="legacy-text-button") == page
    model.assert_not_awaited()
    ends = chat.manager._send_turn_end_to_frontend.await_args_list
    assert [call.args[0]["request_id"] for call in ends] == ["req-0", "req-1", "req-2"]


async def test_reconnecting_before_chat_starts_cannot_save_the_previous_windows_card(playing, chat):
    send, model = playing
    chat.manager.session = None
    chat.manager.websocket = Mock()
    assert await send("/neko handbook open")
    chat.manager.websocket = Mock()
    assert await send("/neko handbook save") == label("zh-CN", "needPage")
    assert await send("/neko handbook read") == label("zh-CN", "missing")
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
    {"input_type": "audio", "transcript": "/neko handbook save"},
])
async def test_only_plain_typed_input_can_save_a_handbook(playing, extra):
    send, model = playing
    assert await send("/neko handbook open")
    assert await send("/neko handbook save", **extra) is None
    model.assert_awaited_once()
    assert await send("/neko handbook read") == label("zh-CN", "missing")


@pytest.mark.parametrize("spoken", [False, True])
async def test_intervening_game_chat_invalidates_the_save_target(playing, chat, spoken):
    send, model = playing
    assert await send("/neko handbook open")
    if spoken:
        assert await routes.route_external_voice_transcript(chat.manager.lanlan_name, "再来一局！", request_id="voice")
    else:
        assert await send("再来一局！") is None
    model.assert_awaited_once()
    assert await send("/neko handbook save") == label("zh-CN", "needPage")
    assert await send("/neko handbook read") == label("zh-CN", "missing")
    model.assert_awaited_once()


async def test_typed_hint_preference_reaches_the_current_game(playing, chat):
    send, model = playing
    await send("/neko hints pause", source="react-chat-window")
    assert chat.component("games").paused == "first"
    model.assert_not_awaited()
    chat.manager._send_turn_end_to_frontend.assert_awaited_once()
    assert chat.manager._send_turn_end_to_frontend.await_args.args[0]["request_id"] == "req-0"


@pytest.mark.parametrize("command", [None, "/neko hints pause", "/neko hints disable"])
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
            await send(command)
            pending = chat.component("games").choice.pending
            if pending is not None:
                await pending
                assert chat.component("games").choice.disabled is True
        chunks.append("注意蓄力")

    chunks = []
    session = Mock(stream_text=AsyncMock(side_effect=respond))
    entry = dict(lanlan_name=name, game_type="badminton", session_id="m1", session=session,
                 reply_chunks=chunks, lanlan_prompt="", user_language="zh-CN",
                 last_activity=time.time(), lock=asyncio.Lock(), instructions="stub")
    monkeypatch.setitem(games._game_sessions, games._game_session_key(name, "badminton", "m1"), entry)
    event = {"kind": kind, "mode": "duel", "aim_duration": elapsed,
             "currentState": {"game": "badminton", "mode": "duel"}}
    result = await _run_game_chat("badminton", "m1", event, lanlan_name=name, expected_route_state=state)
    assert not result.get("error"), result
    session.stream_text.assert_awaited_once()
    model.assert_not_awaited()
    if command:
        assert result["line"] == "" and result.get("skipped")
        assert result["suppress_fallback"] and result["control"] == {}
        assert chunks == []
    else:
        assert result["line"] == "注意蓄力"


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
        await asyncio.wait_for(send("/neko hints disable"), timeout=2)
        manager.session.stream_text.assert_not_awaited()
        assert await asyncio.to_thread(started.wait, 2)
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
            await asyncio.wait_for(send("/neko hints default"), timeout=2)
    finally:
        release.set()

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

    command = "/neko hints disable"
    if entry == "game":
        await send(command)
    else:
        marker = Mock()
        await manager._process_stream_input(_input(data=command), on_dispatch_attempted=marker)
        marker.assert_called_once_with()
    manager.session.stream_text.assert_not_awaited()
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

    manager.websocket = Mock(client_state=WebSocketState.CONNECTED, send_text=AsyncMock(side_effect=receive))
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
    command = "/neko hints disable"
    if entry == "game":
        await send(command)
    else:
        await manager._process_stream_input(_input(data=command), on_dispatch_attempted=Mock())
    # The write task clears choice.pending before it sends the failure notice.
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

    source = (Path(__file__).parents[2] / "static/app/app-websocket.js").read_text(encoding="utf-8")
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
    assert page and (await send("/neko handbook open") or "").split("\n")[0] == page
    assert await send("/neko handbook save") == label("zh-CN", "saved")
    assert await send("/neko handbook read") == page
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
    assert await send("/neko handbook open")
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

    assert await send("/neko handbook save") is None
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
    manager.websocket = Mock(client_state=WebSocketState.CONNECTED)
    page = await send("/neko handbook open")
    write = Mock(wraps=game_library._bookmark)
    monkeypatch.setattr(game_library, "_bookmark", write)

    async def drop_card(payload):
        if payload.get("type") == "chat_blocks":
            manager.user_language = "en"
            raise OSError("card not sent")

    manager.websocket.send_json = AsyncMock(side_effect=drop_card)
    manager.render_chat_blocks.side_effect = TurnMixin.render_chat_blocks.__get__(manager)
    assert await send("/neko handbook save") == label("zh-CN", "saved")
    manager.send_status.assert_awaited_once_with(label("en", "interrupted"))
    write.assert_called_once()
    assert write.call_args.args[2] == "save"
    manager.user_language = "zh-CN"
    manager.render_chat_blocks.side_effect = None
    assert await send("/neko handbook read") == page.splitlines()[0]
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
        await manager._process_stream_input(_input(data="/neko handbook open", request_id="local-book"))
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
