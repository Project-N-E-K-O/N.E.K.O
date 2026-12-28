"""Exercise the ordinary local text/card path over a temporary role and game."""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.role_runtime import action_confirm, game_library, install_game, install_life, runtime
from tests.unit.test_life_text_ingress import _input, chat as chat  # reuse the ordinary chat fixture
from utils import game_route_state
from utils.locale_text import get_locale_text

pytestmark = pytest.mark.asyncio


@pytest.fixture
def match(chat, monkeypatch):
    manager = chat.manager
    active = {}
    monkeypatch.setattr(game_route_state, "_game_route_states", active)
    manager.user_language = "zh-CN"
    manager.websocket = Mock(send_json=AsyncMock(), _neko_action_scope="controller")

    def start(game="badminton", activation="first"):
        active.clear()
        state = {"game_type": game, "_route_activation_id": activation, "game_route_active": True,
                 "game_started": True, "mode": "duel", "last_heartbeat_at": time.time(),
                 "last_state": {"score": {"player": 87654, "ai": 76543}, "chat": "old commentary"}}
        active[game_route_state._route_state_key(manager.lanlan_name, game)] = state
        return state

    return start


async def pending_question(owner):
    # The local question is normally written on the next event-loop turn.
    await asyncio.sleep(0)
    manager = owner.manager
    managers = {manager.lanlan_name: manager}
    frame, = action_confirm.waiting_rows(managers, action_scope="controller")
    assert frame["question"]["question"]
    return frame


async def answer(owner, choice="yes", *, frame=None):
    frame = frame or await pending_question(owner)
    manager = owner.manager
    return await action_confirm.answer(
        frame["task_id"], {"question_id": frame["question_id"], "choice": choice},
        {manager.lanlan_name: manager}, action_scope="controller",
    )


async def card(owner, text, *, approve=None):
    manager = owner.manager
    before = manager.render_chat_blocks.await_count
    await manager._process_stream_input(_input(data=text, request_id=f"book-{before}"))
    if approve is not None:
        assert await answer(owner) == ("applied" if approve else "not_taken")
    assert manager.render_chat_blocks.await_count == before + 1
    call = manager.render_chat_blocks.await_args
    assert call.kwargs["source"] == "system"
    assert call.kwargs["source_name"]
    part, = call.args[0]
    assert part["plain_text"] and part["type"] == "text"
    assert "87654" not in part["text"] and "old commentary" not in part["text"]
    return part["text"]


def label(language, key):
    return get_locale_text(language, "companionSession.gameHandbook." + key, "")


@pytest.mark.parametrize("i,language", enumerate(("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es")))
async def test_reopen_the_same_guide_without_match_history(chat, match, i, language):
    manager = chat.manager
    manager.user_language = language
    commands = {op: phrases[i] for op, phrases in game_library._COMMANDS.items()}
    match()
    page = get_locale_text(language, "badminton.startTutorial.charge", "")
    assert page
    assert await card(chat, commands["read"]) == label(language, "missing")
    assert (await card(chat, commands["open"])).splitlines()[0] == page
    assert await card(chat, commands["save"], approve=True) == label(language, "saved")
    match("soccer", "next")
    assert await card(chat, commands["read"]) == label(language, "missing")
    match("badminton", "later")["last_state"] = {}
    assert await card(chat, commands["hint"]) == label(language, "hint")
    assert await card(chat, commands["read"]) == page
    assert await card(chat, commands["forget"], approve=True) == label(language, "forgotten")
    assert await card(chat, commands["read"]) == label(language, "missing")
    manager.session.stream_text.assert_not_awaited()
    manager._start_turn_context.assert_not_called()
    manager._focus_inline_decision.assert_not_awaited()
    assert manager._send_turn_end_to_frontend.await_count == 8
    await chat.aclose()


async def test_cancelled_result_card_does_not_requeue_a_saved_guide(chat, match):
    match()
    await card(chat, "打开游戏手册")
    marker = Mock()
    manager = chat.manager
    manager.render_chat_blocks.side_effect = asyncio.CancelledError
    await manager._process_stream_input(_input(data="收藏这条游戏教程"), on_dispatch_attempted=marker)
    with pytest.raises(asyncio.CancelledError):
        await answer(chat)
    marker.assert_called_once_with()
    manager.render_chat_blocks.side_effect = None
    assert await card(chat, "看看你的游戏笔记") == get_locale_text(
        "zh-CN", "badminton.startTutorial.charge", "",
    )
    manager.session.stream_text.assert_not_awaited()
    await chat.aclose()


async def test_cancelled_write_cannot_restore_a_later_forgotten_guide(chat, match, monkeypatch):
    match()
    await card(chat, "打开游戏手册")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    write = game_library.atomic_write_text

    def slow_write(*args, **kwargs):
        started.set()
        try:
            assert release.wait(30)
            write(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(game_library, "atomic_write_text", slow_write)
    await chat.manager._process_stream_input(_input(data="收藏这条游戏教程"))
    saving = asyncio.create_task(answer(chat))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await saving
        forgetting = asyncio.create_task(card(chat, "取消收藏这条游戏教程", approve=True))
        # Give an unordered delete a chance to finish while the save is blocked.
        await asyncio.wait({forgetting}, timeout=0.25)
    finally:
        release.set()
    assert await forgetting == label("zh-CN", "forgotten")
    assert await asyncio.to_thread(finished.wait, 3)
    assert await card(chat, "看看你的游戏笔记") == label("zh-CN", "missing")
    chat.manager.session.stream_text.assert_not_awaited()
    await chat.aclose()


async def test_save_requires_the_shown_page_of_this_round(chat, match, monkeypatch):
    manager = chat.manager
    state = match()
    command = "收藏这条游戏教程"
    need_page = label("zh-CN", "needPage")
    assert await card(chat, command) == need_page
    manager.render_chat_blocks.return_value = False
    await card(chat, "打开游戏手册")
    manager.render_chat_blocks.return_value = True
    assert await card(chat, command) == need_page
    await card(chat, "打开游戏手册")
    state["_route_activation_id"] = "different"
    assert await card(chat, command) == need_page
    await card(chat, "打开游戏手册")
    assert await card(chat, command, approve=True) == label("zh-CN", "saved")
    assert await card(chat, "看看你的游戏笔记") != label("zh-CN", "missing")
    old = game_library.get_locale_text
    monkeypatch.setattr(game_library, "get_locale_text", lambda lang, key, fallback:
                        "new rules" if key == "badminton.startTutorial.charge" else old(lang, key, fallback))
    assert await card(chat, "看看你的游戏笔记") == label("zh-CN", "missing")
    manager.session.stream_text.assert_not_awaited()
    await chat.aclose()


@pytest.mark.parametrize("outcome", ["failed", "new_input", "new_round", "sent", "unspecified"])
async def test_handbook_reports_only_current_explicit_send_failures(chat, match, outcome):
    match()
    manager = chat.manager
    manager.send_status = AsyncMock(return_value=True)

    async def render(*args, **kwargs):
        if outcome == "new_input":
            runtime.interrupt(manager)
        elif outcome == "new_round":
            match(activation="next")
        elif outcome == "unspecified":
            return None
        return outcome == "sent"

    manager.render_chat_blocks.side_effect = render
    marker = Mock()
    await manager._process_stream_input(_input(data="打开游戏手册"), on_dispatch_attempted=marker)
    marker.assert_called_once_with()
    manager.render_chat_blocks.assert_awaited_once()
    manager.session.stream_text.assert_not_awaited()
    manager._start_turn_context.assert_not_called()
    if outcome == "failed":
        manager._send_turn_end_to_frontend.assert_awaited_once()
        assert manager.sync_message_queue.messages == [manager._send_turn_end_to_frontend.await_args.args[0]]
        manager.send_status.assert_awaited_once_with(label("zh-CN", "unavailable"))
    elif outcome == "new_round":
        manager.send_status.assert_awaited_once_with(label("zh-CN", "interrupted"))
    else:
        manager.send_status.assert_not_awaited()
    await chat.aclose()


async def test_mixed_chat_does_not_set_a_hint_preference_while_preparing_context(chat, match, monkeypatch):
    from main_logic import game_hint_preferences

    match()
    manager = chat.manager
    write = Mock(return_value=True)
    monkeypatch.setattr(game_hint_preferences, "set", write)
    try:
        await manager._process_stream_input(
            _input(data="这款游戏以后只陪我玩，不主动讲攻略", attachments=[{"type": "image"}]),
        )
        manager.session.stream_text.assert_awaited_once()
        assert chat.component("games").choice is None
    finally:
        await chat.aclose()
    write.assert_not_called()


async def test_book_persists_only_a_role_scoped_source_reference(chat, match, tmp_path):
    match("soccer")
    page = get_locale_text("zh-CN", "soccer.startTutorial.charge", "")
    assert (await card(chat, "打开游戏手册")).splitlines()[0] == page
    await card(chat, "收藏这条游戏教程", approve=True)
    root, role = install_life.profile(chat)
    marker, = (root / "game_handbook").glob("*/*.txt")
    key, digest = marker.read_text(encoding="ascii").splitlines()
    assert key == "soccer.startTutorial.charge" and len(digest) == 64
    manager = chat.manager
    profile = manager.character_basic_config
    name = manager.lanlan_name
    await chat.aclose()
    match("soccer", "reopened")
    for actual in (False, True):
        config = profile if actual else {name: {"_reserved": {"character_uid": "c" * 32}}}
        second = SimpleNamespace(lanlan_name=name, character_basic_config=config, user_language="zh-CN",
                                 _config_manager=SimpleNamespace(app_docs_dir=tmp_path),
                                 render_chat_blocks=manager.render_chat_blocks, session=manager.session)
        owner = runtime.get_runtime(second)
        assert (owner.kernel.role_id == role) == actual
        assert await install_game.try_local_read(owner, "看看你的游戏笔记")
        part, = manager.render_chat_blocks.await_args.args[0]
        assert part["text"] == (page if actual else label("zh-CN", "missing"))
        await owner.aclose()


async def test_mixed_input_is_never_a_bookmark(chat, match):
    match()
    manager = chat.manager
    for text in ("「收藏这条游戏教程」", "收藏这条游戏教程？", "收藏这条游戏教程，再复盘比分", "看看你工作时整理的游戏笔记"):
        assert not await install_game.try_local_read(chat, text)
    await manager._process_stream_input(_input(data="收藏这条游戏教程", attachments=[{"type": "image"}]))
    manager.render_chat_blocks.assert_not_awaited()
    manager.session.stream_text.assert_awaited_once()
    await chat.aclose()


@pytest.mark.parametrize("change,success", [("save", "saved"), ("forget", "forgotten")])
@pytest.mark.parametrize("committed", [True, False])
async def test_failed_result_card_reports_the_actual_bookmark_outcome(
    chat, match, monkeypatch, change, success, committed,
):
    match()
    manager = chat.manager
    manager.send_status = AsyncMock()
    page = (await card(chat, "打开游戏手册")).splitlines()[0]
    if change == "forget":
        assert await card(chat, "收藏这条游戏教程", approve=True) == label("zh-CN", "saved")

    # Reject only the result card. The write may already have succeeded.
    write = Mock(wraps=game_library._bookmark)
    if not committed:
        write.side_effect = OSError("storage unavailable")
    expected = label("zh-CN", success if committed else "unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(game_library, "_bookmark", write)
        patch.setattr(manager.render_chat_blocks, "return_value", False)
        assert await card(chat, game_library._COMMANDS[change][0], approve=committed) == expected
    write.assert_called_once()
    assert write.call_args.args[2] == change
    manager.send_status.assert_awaited_once_with(expected)

    match(activation="next")
    still_saved = committed if change == "save" else not committed
    assert await card(chat, "看看你的游戏笔记") == (page if still_saved else label("zh-CN", "missing"))
    manager.session.stream_text.assert_not_awaited()
    await chat.aclose()
