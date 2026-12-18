"""Explicit work bookmarks stay on the same local text path as originals."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core, public_knowledge
from main_logic.role_runtime import install_work, runtime
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from utils import preferences
from utils.config_manager.reserved_schema import assign_new_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def desk(monkeypatch, tmp_path):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_HOBBIES", "0")
    monkeypatch.delenv("NEKO_FOCUS_TIMER", raising=False)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value={}))
    session = _make_offline_session_for_callback_media()
    session.stream_text = AsyncMock()
    manager = _make_callback_media_manager(session)
    profile = {}
    assign_new_character_uid(profile)
    manager.lanlan_basic_config = {manager.lanlan_name: profile}
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.user_language = "zh-CN"
    manager._start_turn_context = Mock(return_value=None)
    manager._collect_turn_context = AsyncMock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.render_chat_blocks = AsyncMock(return_value=True)
    manager.send_status = AsyncMock(return_value=True)
    manager._send_turn_end_to_frontend = AsyncMock()
    now = [0.0]
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now[0]))
    owner = runtime.get_runtime(manager)
    # The composed studio arms its work clock on entry, inside the role loop.
    owner.component("work").select("work")
    return owner, now


async def send(owner, text):
    manager = owner.manager
    card = manager.render_chat_blocks
    previous = card.await_count
    await manager._process_stream_input({
        "input_type": "text", "source": "react-chat-window",
        "request_id": f"note-{owner.input_revision}", "data": text,
    })
    if previous == card.await_count:
        return None
    assert card.await_count == previous + 1
    block, = card.await_args.args[0]
    assert block["plain_text"] and card.await_args.kwargs["source"] == "system"
    return block["text"]


async def test_cancelled_flush_keeps_only_the_suffix_after_bookmark_save(desk, monkeypatch):
    import asyncio

    owner, _ = desk
    manager = owner.manager
    save = {"input_type": "text", "source": "react-chat-window", "data": "/neko bookmark save Draft A"}
    later = {"input_type": "text", "source": "react-chat-window", "data": "later"}
    manager.pending_input_data.extend([save, later])
    to_thread = asyncio.to_thread

    async def cancel_before_translation(fn, *args, **kwargs):
        if fn is install_work.work_note._reply:
            assert owner.component("work").timer.bookmark.body == "Draft A"
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        return await to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", cancel_before_translation)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(manager._flush_pending_input_data())
        assert manager.pending_input_data == [later]
    finally:
        await owner.aclose()


@pytest.mark.parametrize("text,keep_note", [
    ("取消这次书签提醒", False), ("先别提示了", False),
    ("我换任务了", False), ("取消卡点提醒", True),
])
async def test_bookmark_cancel_during_translation_keeps_focus_alert(desk, monkeypatch, text, keep_note):
    import asyncio

    owner, now = desk
    work = owner.component("work")
    await send(owner, "/neko bookmark save Next step: Compare results")
    await send(owner, "/neko focus")
    if work._pending is not None:
        await work._pending
    assert "专注" in await send(owner, "/neko bookmark remind")
    to_thread = asyncio.to_thread

    async def translate(fn, *args, **kwargs):
        if fn is install_work.work_note._reply and args[1] == "return":
            await send(owner, text)
        return await to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", translate)
    try:
        now[0] += 1500
        work._elapsed()
        await work._notify
        expected = "这轮专注结束啦，伸个懒腰吧。"
        if keep_note:
            expected += "\n回来时可以从思路书签接着做。"
        owner.manager.send_status.assert_awaited_once_with(expected)
        assert "Compare results" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()


async def test_local_bookmark_resume_once_without_model_or_recall(desk):
    owner, now = desk
    manager = owner.manager
    body = "表格已经核对，下一步：比较两份合成图。"
    assert "已保存" in await send(owner, "帮我夹一下，" + body)
    assert body in await send(owner, "刚才做到哪了？")
    assert "一次" in await send(owner, "下次我说卡住就提醒我")
    assert "比较两份合成图" in await send(owner, "我卡住了")
    assert all(body not in str(item) for item in manager.sync_message_queue.messages)
    manager._start_turn_context.assert_not_called()
    manager.session.stream_text.assert_not_awaited()
    assert await send(owner, "我卡住了") is None
    manager.session.stream_text.assert_awaited_once()
    now[0] += 8 * 3600
    assert "没有" in await send(owner, "/neko bookmark read")
    await owner.aclose()


async def test_work_note_expires_on_exit_not_on_timer_completion(desk):
    owner, now = desk
    work = owner.component("work")
    await send(owner, "/neko bookmark save Next step: Compare results")
    await send(owner, "/neko focus")
    if work._pending is not None:
        await work._pending
    assert "专注" in await send(owner, "/neko bookmark remind")
    now[0] += 1500
    work._elapsed()
    await work._notify
    owner.manager.send_status.assert_awaited_once()
    status, = owner.manager.send_status.await_args.args
    assert "思路书签" in status and "results" not in status
    assert "Compare results" in await send(owner, "/neko bookmark hint")
    work.select("leisure")
    work.select("work")
    assert "没有" in await send(owner, "/neko bookmark read")
    await owner.aclose()


@pytest.mark.parametrize("mode", ["leisure", "game"])
async def test_bookmark_save_phrases_outside_work_stay_in_chat(desk, mode):
    owner, _ = desk
    work = owner.component("work")
    work.select(mode)
    try:
        assert await send(owner, "帮我夹一下，这个菜太远了") is None
        assert "当前无法使用思路书签" in await send(owner, "/neko bookmark save Next step: Compare results")
        owner.manager.session.stream_text.assert_awaited_once()
        assert work.timer.bookmark is None
    finally:
        await owner.aclose()


@pytest.mark.parametrize("op", ["read", "hint", "dismiss", "invalid"])
async def test_explicit_bookmark_command_without_note_stays_local(desk, op):
    owner, _ = desk
    try:
        expected = await send(owner, "/neko bookmark " + op)
        assert expected
        for text in ("/NEKO BOOKMARK " + op, "  /NeKo Bookmark " + op.upper() + "  "):
            assert await send(owner, text) == expected
        owner.manager.session.stream_text.assert_not_awaited()
        owner.manager._start_turn_context.assert_not_called()
    finally:
        await owner.aclose()


async def test_bookmark_command_normalization_preserves_body(desk):
    owner, _ = desk
    body = "Next Step: Check MixedCase  One\n再核对一遍"
    try:
        await send(owner, "  /NeKo BookMark SAVE " + body + "  ")
        assert body in await send(owner, "/NEKO BOOKMARK READ")
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


async def test_quotes_and_unrelated_requests_stay_in_chat(desk):
    owner, _ = desk
    for text in ("请帮我翻译“刚才做到哪了”", "给我一点提示", "我卡住了", "接下来做什么"):
        assert await send(owner, text) is None
    assert owner.manager.session.stream_text.await_count == 4
    await owner.aclose()


@pytest.mark.parametrize("reloading", [False, True])
async def test_text_disconnect_discards_its_bookmark_without_retiring_the_desk(desk, reloading):
    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    session = manager.session
    session.close = AsyncMock()
    manager.message_handler_task = None
    manager._audio_stream_epoch = 0
    manager._activity_tracker.on_voice_mode = Mock()
    manager._init_renew_status = AsyncMock()
    manager._close_independent_asr = AsyncMock()
    manager._clear_audio_stream_queue = Mock()
    manager._cancel_audio_stream_worker = Mock()
    manager._reset_tts_retry_state = Mock()
    try:
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        note = work.timer.bookmark
        assert note.session is session and note.body
        manager._reload_pending = reloading
        await manager.end_session(by_server=True, expected_session=session)
        manager._reload_pending = False
        assert manager.session is None and owner.component("work") is work
        assert work.mode == "work" and work.timer.bookmark is None
        assert not note.body and note.session is None and note._expiry.cancelled()
    finally:
        await owner.aclose()


async def test_delayed_text_retirement_preserves_the_replacement_bookmark(desk):
    from main_logic.role_runtime.work_note import Bookmark

    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    previous = manager.session
    previous.close = AsyncMock()
    try:
        await send(owner, "/neko bookmark save Next step: First draft")
        retiring = manager.request_end_session(by_server=True, expected_session=previous)
        # Install the successor before the queued retirement gets its first turn.
        manager.session = _make_offline_session_for_callback_media()
        replacement = Bookmark(work, "Next step: New draft")
        work.timer.replace_bookmark(replacement)
        await retiring
        previous.close.assert_awaited_once()
        assert work.timer.bookmark is replacement and replacement.session is manager.session
        assert "New draft" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()
