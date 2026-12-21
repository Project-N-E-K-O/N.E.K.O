"""Local artwork commands enter through the normal typed-input and turn-boundary code."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core, public_knowledge
from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life, install_work, runtime
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from utils import preferences
from utils.config_manager.reserved_schema import assign_new_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def chat(monkeypatch, tmp_path):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(preferences, "aload_global_conversation_settings",
                        AsyncMock(return_value={"companionHobbies": True}))
    session = _make_offline_session_for_callback_media()
    session.stream_text = AsyncMock()
    manager = _make_callback_media_manager(session)
    profile = {}
    assign_new_character_uid(profile)
    manager.character_basic_config = {manager.lanlan_name: profile}
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager._start_turn_context = Mock(return_value=None)
    manager._collect_turn_context = AsyncMock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.render_chat_blocks = AsyncMock(return_value=True)
    manager._send_turn_end_to_frontend = AsyncMock()
    owner = runtime.get_runtime(manager)
    # Composed runtimes already own these components. Standalone tests use
    # the same installers for whichever components are missing.
    if owner.component("work") is None:
        install_work.install(owner)
    if owner.component("life") is None:
        install_life.install(owner)
    assert owner.component("life") is not None
    return owner


def _input(**kwargs):
    return {"input_type": "text", "source": "react-chat-window", "request_id": "read-1",
            "data": "/neko show journal", **kwargs}


@pytest.mark.parametrize("choice", ["yes", "no"])
async def test_long_term_preference_uses_the_chat_confirmation_before_persisting(chat, monkeypatch, choice):
    import asyncio

    from main_routers import agent_router

    manager, studio = chat.manager, chat.component("life")
    ledger = HobbyLedger(*studio.identity, create=False)
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {manager.lanlan_name: manager})
    send = AsyncMock()
    manager.websocket = SimpleNamespace(send_json=send, _neko_action_scope="controller")
    try:
        await manager._process_stream_input(_input(data="以后的歌单封面用薄荷绿吧"))
        await studio.settle()
        await asyncio.sleep(0)
        question, = [call.args[0] for call in send.await_args_list if call.args[0].get("question")]
        assert question["task_id"].startswith("role-action:")
        assert not ledger.path.exists()
        click = {"question_id": question["question_id"], "choice": choice}
        scope = question["action_scope"]
        result = await agent_router.proxy_commission_answer(question["task_id"], click, action_scope=scope)
        assert result == {"success": True, "applied": choice == "yes"}
        repeat = await agent_router.proxy_commission_answer(question["task_id"], click, action_scope=scope)
        assert repeat.status_code == 409
        if choice == "yes":
            assert ledger.preferences() == {"palette": "mint"}
        else:
            assert not ledger.path.exists()
        manager.session.stream_text.assert_awaited_once()
    finally:
        await chat.aclose()


async def test_original_card_seals_one_command_then_normal_chat_resumes(chat):
    manager = chat.manager
    life = chat.component("life")
    ledger = HobbyLedger(*life.identity)
    draft = ledger.visit(date(2026, 12, 12), choice="journal")
    original = ledger.advance(draft.id, seconds=2700, event_id=draft.id, selection=draft.selection)
    assert original.complete
    marker = Mock()
    revision = chat.input_revision
    await manager._process_stream_input(_input(), on_dispatch_attempted=marker)
    await life.settle()

    marker.assert_called_once_with()
    assert chat.input_revision == revision + 1
    manager.render_chat_blocks.assert_awaited_once()
    card, = manager.render_chat_blocks.await_args.args[0]
    assert card["text"] == original.content and card["plain_text"]
    assert manager.render_chat_blocks.await_args.kwargs["source"] == "system"
    manager._start_turn_context.assert_not_called()
    manager._focus_inline_decision.assert_not_awaited()
    manager.session.stream_text.assert_not_awaited()
    manager._send_turn_end_to_frontend.assert_awaited_once()
    end, = manager._send_turn_end_to_frontend.await_args.args
    assert end["data"] == "turn end agent_callback" and end["request_id"] == "read-1"
    assert manager.sync_message_queue.messages == [end]

    await manager._process_stream_input(_input(data="这篇日记是怎么写的？", request_id="next"))
    await life.settle()
    assert chat.input_revision == revision + 2
    manager._start_turn_context.assert_called_once()
    manager.session.stream_text.assert_awaited_once()
    assert manager.session.stream_text.await_args.args[0] == "这篇日记是怎么写的？"
    manager.render_chat_blocks.assert_awaited_once()
    await chat.aclose()


@pytest.mark.parametrize("case", ["off", "images", "plugin-images", "attachments", "different-text"])
async def test_mixed_or_disabled_reads_remain_ordinary_text(chat, monkeypatch, case):
    manager = chat.manager
    life = chat.component("life")
    hook = AsyncMock(return_value=True)
    monkeypatch.setattr(install_life, "try_local_read", hook)
    message = _input()
    if case == "off":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    elif case == "images":
        manager.session._pending_images.append("image")
    elif case == "plugin-images":
        manager.session._pending_plugin_images = ["image"]
    elif case == "attachments":
        message["attachments"] = ["image"]
    else:
        message["memory_text"] = "the visible message"

    await manager._process_stream_input(message)
    await life.settle()
    hook.assert_not_awaited()
    manager.session.stream_text.assert_awaited_once()
    manager.render_chat_blocks.assert_not_awaited()
    await chat.aclose()


@pytest.mark.parametrize(
    "sent,feedback,expected",
    [
        (True, "这次标题很好下次用蓝色", {"next_palette": "blue"}),
        (True, "这次标题很好", {}),
        (False, "这次标题很好下次用蓝色", {}),
    ],
)
async def test_cover_feedback_requires_a_sent_card_and_a_color_request(chat, sent, feedback, expected):
    """The server sees socket completion, not a client render acknowledgement."""
    from starlette.websockets import WebSocketState

    manager = chat.manager
    life = chat.component("life")
    ledger = HobbyLedger(*life.identity)
    draft = ledger.visit(date(2026, 12, 12), choice="cover")
    assert ledger.advance(draft.id, seconds=2700, event_id=draft.id, selection=draft.selection).complete

    del manager.render_chat_blocks  # Exercise the real chat_blocks sender.
    manager.send_status = AsyncMock(return_value=True)
    cards = []

    async def send_json(frame):
        if frame["type"] == "chat_blocks":
            cards.append(frame)
            if not sent:
                raise OSError("send failed")

    manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=send_json)
    try:
        await manager._process_stream_input(_input(data="/neko show cover"))
        await life.settle()
        card, = cards
        assert card["blocks"][0]["type"] == "image"
        assert ledger.preferences() == {}

        await manager._process_stream_input(_input(data=feedback, request_id="feedback"))
        await life.settle()
        assert ledger.preferences() == expected
    finally:
        await chat.aclose()


@pytest.mark.parametrize("boundary", ["current", "new_input", "session"])
async def test_unreadable_settings_keep_show_local(chat, monkeypatch, boundary):
    from utils.locale_text import get_locale_text

    manager, life = chat.manager, chat.component("life")
    session = manager.session
    manager.send_status = AsyncMock()
    apply = Mock()
    monkeypatch.setattr(life, "_apply", apply)

    async def unreadable(**kwargs):
        if boundary == "new_input":
            runtime.interrupt(manager)
        elif boundary == "session":
            manager.session = object()
        raise OSError("settings unavailable")

    settings = AsyncMock(side_effect=unreadable)
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", settings)
    try:
        marker = Mock()
        await manager._process_stream_input(_input(data="/neko show"), on_dispatch_attempted=marker)
        await life.settle()
        settings.assert_awaited_once_with(strict=True, work_default=True)
        apply.assert_not_called()
        manager.render_chat_blocks.assert_not_awaited()
        manager._start_turn_context.assert_not_called()
        session.stream_text.assert_not_awaited()
        if boundary == "current":
            marker.assert_called_once_with()
            manager.send_status.assert_awaited_once_with(get_locale_text("zh-CN", "chat.workReadUnavailable", ""))
            manager._send_turn_end_to_frontend.assert_awaited_once()
        else:
            manager.send_status.assert_not_awaited()
            manager._send_turn_end_to_frontend.assert_not_awaited()
    finally:
        await chat.aclose()


@pytest.mark.parametrize("case", ["disabled", "ordinary_text"])
async def test_disabled_or_noncommand_show_remains_ordinary_chat(chat, monkeypatch, case):
    manager = chat.manager
    manager.send_status = AsyncMock()
    settings = AsyncMock(return_value={"companionHobbies": False})
    text = "/neko show"
    if case == "ordinary_text":
        text += " and explain"
        settings.side_effect = OSError("settings unavailable")
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", settings)
    try:
        await manager._process_stream_input(_input(data=text))
        await chat.component("life").settle()
        manager.session.stream_text.assert_awaited_once()
        assert manager.session.stream_text.await_args.args[0] == text
        manager.send_status.assert_not_awaited()
        manager.render_chat_blocks.assert_not_awaited()
    finally:
        await chat.aclose()


@pytest.mark.parametrize("new_input", [False, True])
async def test_failed_artwork_card_keeps_command_local(chat, new_input):
    from utils.locale_text import get_locale_text

    life = chat.component("life")
    manager = chat.manager
    manager.user_language = "zh-CN"
    ledger = HobbyLedger(*life.identity)
    draft = ledger.visit(date(2026, 12, 12), choice="cover")
    assert ledger.advance(draft.id, seconds=2700, event_id=draft.id, selection=draft.selection).complete

    async def refused(*args, **kwargs):
        if new_input:
            runtime.interrupt(manager)
        return False

    manager.render_chat_blocks.side_effect = refused
    manager.send_status = AsyncMock(return_value=True)
    marker = Mock()
    await manager._process_stream_input(_input(data="/neko show cover"), on_dispatch_attempted=marker)
    await life.settle()
    marker.assert_called_once_with()
    manager.session.stream_text.assert_not_awaited()
    manager.render_chat_blocks.assert_awaited_once()
    assert manager.render_chat_blocks.await_args.args[0][0]["type"] == "image"
    assert life._shown is None
    if new_input:
        manager.send_status.assert_not_awaited()
    else:
        manager.send_status.assert_awaited_once_with(get_locale_text("zh-CN", "chat.workReadUnavailable", ""))
    await chat.aclose()


@pytest.mark.parametrize("case", ["revision", "session", "cleanup"])
async def test_accepted_read_cannot_finish_a_newer_input_or_call(chat, monkeypatch, case):
    manager = chat.manager
    session = manager.session

    async def accepted(owner, text):
        if case == "revision":
            runtime.interrupt(manager)
        elif case == "session":
            manager.session = object()
        return True

    if case == "cleanup":
        manager._clear_tts_pipeline = AsyncMock(side_effect=lambda *, still_owned: runtime.interrupt(manager))
        manager.send_user_activity = AsyncMock()

    monkeypatch.setattr(install_life, "try_local_read", accepted)
    marker = Mock()
    await manager._process_stream_input(_input(), on_dispatch_attempted=marker)
    marker.assert_called_once_with()
    if case == "cleanup":
        manager._clear_tts_pipeline.assert_awaited_once()
        manager.send_user_activity.assert_not_awaited()
    manager._send_turn_end_to_frontend.assert_not_awaited()
    manager._start_turn_context.assert_not_called()
    session.stream_text.assert_not_awaited()
    await chat.aclose()
