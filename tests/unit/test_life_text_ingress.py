"""Local artwork commands enter through the normal typed-input and turn-boundary code."""

import asyncio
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
    manager.lanlan_basic_config = {manager.lanlan_name: profile}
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
    "sent,feedback,palette,layout,expected",
    [
        (True, "这次标题很好下次用蓝色", "blue", False, {"next_palette": "blue"}),
        (True, "下一幅想试试薄荷绿，沿用刚才那个风格。", "mint", False, {"next_palette": "mint"}),
        (True, "下次用橙色。字和画分开排。", "orange", True, {"next_palette": "orange"}),
        (True, "这次标题很好", None, False, {}),
        (False, "这次标题很好下次用蓝色", "blue", False, {}),
    ],
)
async def test_cover_feedback_requires_a_sent_card_and_a_color_request(
    chat, monkeypatch, sent, feedback, palette, layout, expected,
):
    """The server sees socket completion, not a client render acknowledgement."""
    from starlette.websockets import WebSocketState

    from main_logic import intent_decision

    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    # Substitute only the model. Even an overconfident decision cannot edit
    # a cover that was never sent to the user.
    decide = AsyncMock(return_value=None if palette is None else {
        "action": "life_feedback", "source": "request", "confidence": 0.96,
        "args": {"palette": palette, "separate_text": layout},
    })
    monkeypatch.setattr(intent_decision, "decide", decide)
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

        decide.assert_not_awaited()
        await manager._process_stream_input(_input(data=feedback, request_id="feedback"))
        manager.session.stream_text.assert_awaited_once()
        assert manager.session.stream_text.await_args.args[0] == feedback
        # Only the test waits for the independently scheduled role decision.
        task = chat.component("expression").intent_task
        if task is not None:
            await asyncio.wait_for(task, timeout=2)
        await life.settle()
        decide.assert_awaited_once()
        assert decide.await_args.args[0] == feedback
        assert ("life_feedback" in decide.await_args.kwargs["options"]) == sent
        assert HobbyLedger(*life.identity, create=False).preferences() == expected
        assert len(cards) == (2 if expected else 1)
        if expected:
            assert cards[1]["blocks"][0]["type"] == "text"
            if layout:
                receipt = cards[1]["blocks"][0]["text"]
                assert "橙色" in receipt and "未保存版式" in receipt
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
        manager._clear_tts_pipeline = AsyncMock(side_effect=lambda: runtime.interrupt(manager))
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


@pytest.mark.parametrize("scope,case", [
    ("future", "yes"), ("future", "no"), ("future", "changed_value"),
    ("future", "reconnect"), ("once", "yes"), ("once", "changed_draft"),
])
async def test_natural_palette_write_requires_the_same_confirmed_target(chat, monkeypatch, scope, case):
    from starlette.websockets import WebSocketState

    from main_logic import intent_decision
    from main_logic.role_runtime import intent_confirm

    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    manager, studio = chat.manager, chat.component("life")
    key = "palette" if scope == "future" else "next_palette"
    ledger = HobbyLedger(*studio.identity)
    ledger.prefer(key, "orange")
    questions = asyncio.Queue()

    async def send(frame):
        if frame["type"] == "nekopower_question" and frame.get("question"):
            questions.put_nowait(frame)

    manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=send)
    registry = {manager.lanlan_name: manager}
    model = AsyncMock(return_value={
        "action": "life_prefer", "source": "request", "confidence": 0.97,
        "args": {"scope": scope, "field": "palette", "value": "blue"},
    })
    monkeypatch.setattr(intent_decision, "decide", model)
    try:
        # Publish what this window saw before the request. Other windows may
        # change the same book while this card is still visible.
        await manager._process_stream_input(_input(data="/neko preferences"))
        await studio.settle()
        model.assert_not_awaited()
        prompt = "以后的封面都用蓝色吧。" if scope == "future" else "下张封面改用蓝色吧。"
        await manager._process_stream_input(_input(data=prompt, request_id="choose"))
        card = await asyncio.wait_for(questions.get(), timeout=3)
        model.assert_awaited_once()
        assert model.await_args.args == (prompt,)
        assert card["question"]["kind"] == "confirmation"
        assert "蓝色" in card["question"]["question"]
        assert ledger.preferences() == {key: "orange"}
        task = chat.component("expression").intent_task
        assert task is not None
        if case == "changed_value":
            ledger.prefer(key, "mint")
        elif case == "changed_draft":
            draft = ledger.visit(date(2026, 12, 19), choice="cover")
        elif case == "reconnect":
            manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=send)

        def answer():
            return intent_confirm.answer(card["task_id"], {
                "question_id": card["question_id"], "choice": "no" if case == "no" else "yes",
            }, registry)

        assert answer() is (case != "reconnect")
        assert not answer()
        if case == "reconnect":
            runtime.interrupt(manager)
        await asyncio.gather(task, return_exceptions=True)
        await studio.settle()
        expected = {"yes": "blue", "changed_value": "mint"}.get(case, "orange")
        assert HobbyLedger(*studio.identity, create=False).preferences() == {key: expected}
        if case == "changed_draft":
            assert ledger.read() == draft
        assert questions.empty()
        if case in ("changed_value", "changed_draft"):
            status = manager.render_chat_blocks.await_args.args[0][0]["text"]
            assert "没有修改" in status
    finally:
        await chat.aclose()


@pytest.mark.parametrize("cancel_at", ["queued", "transaction", None])
async def test_existing_writer_obeys_the_confirmed_actions_lifetime(chat, monkeypatch, cancel_at):
    """The older writer outlives a timed-out caller, without a new user input."""
    import threading
    from starlette.websockets import WebSocketState

    from main_logic import intent_decision
    from main_logic.role_runtime import intent_confirm

    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    manager, studio = chat.manager, chat.component("life")
    ledger = HobbyLedger(*studio.identity)
    ledger.prefer("palette", "orange")
    questions = asyncio.Queue()

    async def send(frame):
        if frame["type"] == "nekopower_question" and frame.get("question"):
            questions.put_nowait(frame)

    manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=send)
    monkeypatch.setattr(intent_decision, "decide", AsyncMock(return_value={
        "action": "life_prefer", "source": "request", "confidence": 0.97,
        "args": {"scope": "future", "field": "palette", "value": "blue"},
    }))

    blocked, queued, release, writing = (asyncio.Event() for _ in range(4))
    proceed = threading.Event()
    loop = asyncio.get_running_loop()
    perform, submit, prefer = studio._perform, studio._submit, HobbyLedger.prefer

    async def hold_first(change):
        if not blocked.is_set():
            blocked.set()
            await release.wait()
        await perform(change)

    def submitted(change):
        submit(change)
        if change.authorized is not None:
            queued.set()

    def before_transaction(book, *args, **kwargs):
        loop.call_soon_threadsafe(writing.set)
        assert proceed.wait(5)
        return prefer(book, *args, **kwargs)

    try:
        await manager._process_stream_input(_input(data="/neko preferences"))
        await studio.settle()
        monkeypatch.setattr(studio, "_perform", hold_first)
        monkeypatch.setattr(studio, "_submit", submitted)
        monkeypatch.setattr(HobbyLedger, "prefer", before_transaction)
        await manager._process_stream_input(_input(data="/neko desk", request_id="old-read"))
        await asyncio.wait_for(blocked.wait(), 3)
        writer = studio._worker
        await manager._process_stream_input(_input(data="往后封面我都想用蓝色。", request_id="change"))
        card = await asyncio.wait_for(questions.get(), 3)
        assert intent_confirm.answer(card["task_id"], {"question_id": card["question_id"], "choice": "yes"},
                                     {manager.lanlan_name: manager})
        await asyncio.wait_for(queued.wait(), 3)
        assert studio._worker is writer
        task = chat.component("expression").intent_task
        if cancel_at != "queued":
            release.set()
            await asyncio.wait_for(writing.wait(), 3)
        if cancel_at:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        release.set()
        proceed.set()
        await studio.settle()
        if cancel_at:
            manager.render_chat_blocks.assert_not_awaited()
            assert ledger.preferences() == {"palette": "orange"}
            assert writing.is_set() == (cancel_at == "transaction")
        else:
            await task
            manager.render_chat_blocks.assert_awaited_once()
            assert ledger.preferences() == {"palette": "blue"}
    finally:
        release.set()
        proceed.set()
        await chat.aclose()
