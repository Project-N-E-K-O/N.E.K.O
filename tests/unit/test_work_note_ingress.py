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
    manager.character_basic_config = {manager.lanlan_name: profile}
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.user_language = "zh-CN"
    manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    monkeypatch.setattr(install_work.work_note.action_confirm, "is_remote_backend_deployment", lambda: False)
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


async def propose(owner, text):
    import asyncio
    from main_logic.role_runtime import action_confirm

    manager = owner.manager
    assert await send(owner, text) is None
    # Let the background card finish its synchronous mock send.
    await asyncio.sleep(0)
    managers = {manager.lanlan_name: manager}
    frame, = action_confirm.waiting_rows(managers, action_scope="controller")

    async def answer(choice="yes"):
        return await action_confirm.answer(
            frame["task_id"], {"question_id": frame["question_id"], "choice": choice},
            managers, action_scope="controller",
        )

    return frame["question"]["question"], answer


@pytest.mark.parametrize("staging, text", [
    ("queue", "/neko bookmark clear"),
    ("route", "/neko bookmark read"),
    ("route", "删除思路书签"),
])
@pytest.mark.parametrize("successor", ["confirmation", "read"])
async def test_retired_bookmark_does_not_interrupt_the_new_controller(desk, monkeypatch, staging, text, successor):
    import asyncio
    from main_logic.role_runtime import action_confirm, work_note

    owner, _ = desk
    manager = owner.manager
    original = manager.websocket
    original._neko_action_scope = "former"
    try:
        await send(owner, "/neko bookmark save First draft")
        message = {
            "input_type": "text", "source": "react-chat-window", "request_id": "old", "data": text,
        }
        if staging == "queue":
            manager._pending_input_flush_active = True
            try:
                await manager.stream_data(message)
            finally:
                manager._pending_input_flush_active = False
            assert len(manager.pending_input_data) == 1
        else:
            # The router captures this grant before awaiting external routing.
            message["_local_controller"] = action_confirm.Controller(manager)

        original._neko_action_scope = ""
        manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")

        expected_revision = owner.input_revision + 1

        async def replay():
            if staging == "queue":
                await manager._flush_pending_input_data()
            else:
                await manager.stream_data(message)

        if successor == "confirmation":
            _, answer = await propose(owner, "帮我夹一下，Second draft")
            await replay()
            assert await answer() == "applied"
            assert owner.component("work").timer.bookmark.body == "Second draft"
        else:
            original_thread = asyncio.to_thread

            async def translate(fn, *args, **kwargs):
                if fn is work_note._reply and args[1] == "savedText":
                    await replay()
                return await original_thread(fn, *args, **kwargs)

            monkeypatch.setattr(asyncio, "to_thread", translate)
            line = await send(owner, "/neko bookmark read")
            assert line and "First draft" in line

        assert owner.input_revision == expected_revision
        assert not manager.pending_input_data
        receipts = [call.args[0] for call in original.send_json.await_args_list]
        assert [frame["data"] for frame in receipts if frame.get("request_id") == "old"] == ["turn abandoned"]
        manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("grant, text", [
    ("current", "/neko bookmark read"),
    ("unscoped", "请帮我看一下这段文字"),
    ("retired", "请帮我看一下这段文字"),
    ("retired", "我换任务了"),
])
async def test_live_bookmarks_and_ordinary_text_still_interrupt(desk, grant, text):
    from main_logic.role_runtime import action_confirm

    owner, _ = desk
    manager = owner.manager
    try:
        message = {"input_type": "text", "source": "react-chat-window", "data": text}
        if grant == "retired":
            manager.websocket._neko_action_scope = "former"
            message["_local_controller"] = action_confirm.Controller(manager)
            manager.websocket._neko_action_scope = "controller"
        await send(owner, "/neko bookmark save Next step: First draft")
        await send(owner, "/neko bookmark on-stuck")
        _, answer = await propose(owner, "删除思路书签")
        revision = owner.input_revision
        if grant == "unscoped":
            manager.websocket._neko_action_scope = ""
        await manager.stream_data(message)
        assert owner.input_revision == revision + 1
        assert await answer() == "not_taken"
        assert manager.session.stream_text.await_count == int(grant != "current")
        assert owner.component("work").timer.bookmark.body == "Next step: First draft"
    finally:
        await owner.aclose()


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


@pytest.mark.parametrize("text,choice,keep_note", [
    ("取消这次书签提醒", "yes", False), ("先别提示了", "yes", False),
    ("我换任务了", "yes", False), ("我换任务了", "no", True),
    ("我换任务了", "late", True), ("取消卡点提醒", "yes", True),
])
async def test_bookmark_cancel_during_translation_keeps_focus_alert(desk, monkeypatch, text, choice, keep_note):
    import asyncio

    owner, now = desk
    work = owner.component("work")
    await send(owner, "/neko bookmark save Next step: Compare results")
    await send(owner, "/neko focus")
    if work._pending is not None:
        await work._pending
    assert "专注" in await send(owner, "/neko bookmark remind")
    to_thread = asyncio.to_thread
    answer = None

    async def translate(fn, *args, **kwargs):
        nonlocal answer
        if fn is install_work.work_note._reply and args[1] == "return":
            _, answer = await propose(owner, text)
            if choice != "late":
                assert await answer(choice) == ("applied" if choice == "yes" else "declined")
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
        if choice == "late":
            assert await answer() == "not_taken"
        assert "Compare results" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()


@pytest.mark.parametrize("text,choice", [
    ("我换任务了", "yes"), ("这个任务完成了", "no"), ("I switched tasks.", "interrupt"),
])
async def test_task_update_stays_in_chat_and_only_offers_to_cancel_reminders(desk, text, choice):
    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Next step: Compare private drafts")
        await send(owner, "/neko bookmark on-stuck")
        item = work.timer.bookmark
        question, answer = await propose(owner, text)
        assert "取消" in question and "private drafts" not in question
        manager.session.stream_text.assert_awaited_once()
        assert item.on_stuck and not item.dismissed
        if choice == "interrupt":
            await send(owner, "我先看一下新稿")
            assert await answer() == "not_taken"
        else:
            assert await answer(choice) == ("applied" if choice == "yes" else "declined")
        assert work.timer.bookmark is item and not item.dismissed
        assert item.on_stuck is (choice != "yes")
        result = await send(owner, "我卡住了")
        if choice == "yes":
            assert result is None and manager.session.stream_text.await_count == 2
        else:
            assert "Compare private drafts" in result
        assert "Compare private drafts" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()


@pytest.mark.parametrize("case", ["no_reservation", "disabled", "unavailable", "quote"])
async def test_task_update_never_claims_chat_or_cancels_without_an_answer(desk, monkeypatch, case):
    from main_logic.role_runtime import action_confirm

    owner, _ = desk
    manager = owner.manager
    try:
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        if case != "no_reservation":
            await send(owner, "/neko bookmark on-stuck")
        if case == "disabled":
            monkeypatch.setenv("NEKO_FOCUS_TIMER", "0")
        if case == "unavailable":
            monkeypatch.setattr(action_confirm, "offer", lambda *args, **kwargs: False)
        text = "请帮我翻译“我换任务了”" if case == "quote" else "我换任务了"
        assert await send(owner, text) is None
        manager.session.stream_text.assert_awaited_once()
        assert not action_confirm.pending(owner)
        assert owner.component("work").timer.bookmark.on_stuck is (case != "no_reservation")
    finally:
        await owner.aclose()


async def test_local_bookmark_resume_once_without_model_or_recall(desk):
    owner, now = desk
    manager = owner.manager
    body = "表格已经核对，下一步：比较两份合成图。"
    question, answer = await propose(owner, "帮我夹一下，" + body)
    assert body not in question and await answer() == "applied"
    assert "已保存" in manager.render_chat_blocks.await_args.args[0][0]["text"]
    assert body in await send(owner, "刚才做到哪了？")
    _, answer = await propose(owner, "下次我说卡住就提醒我")
    assert await answer() == "applied"
    assert "一次" in manager.render_chat_blocks.await_args.args[0][0]["text"]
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


@pytest.mark.parametrize("gap", ["\t", " \t  ", "\u3000", "\u00a0"])
async def test_horizontal_bookmark_separator_keeps_commands_local(desk, gap):
    owner, _ = desk
    work = owner.component("work")
    prefix = "/neko bookmark" + gap
    body = "  Next step: Compare drafts\nKeep both  "
    try:
        await send(owner, prefix + "save " + body)
        item = work.timer.bookmark
        assert item is not None and item.body == body
        await send(owner, prefix + "on-stuck")
        assert item.on_stuck
        await send(owner, prefix + "cancel")
        assert not item.on_stuck and item.body == body
        await send(owner, prefix + "clear")
        assert work.timer.bookmark is None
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


@pytest.mark.parametrize("text", [
    "删除思路书签？", "清除思路书签", "cancel this bookmark reminder?",
    "帮我夹一下，新一稿？", "我换任务了", "先别提示了？", "取消卡点提醒",
    "/neko bookmarkclear", "/neko bookmark\nclear", "/neko bookmark cancel?",
    "/neko bookmark\t\r\n clear", "/neko bookmark\u2028clear", "/neko bookmark\tsave\tDraft",
])
async def test_no_implicit_work_note_change(desk, text):
    owner, _ = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Next step: Compare private drafts")
        await send(owner, "/neko focus")
        if work._pending is not None:
            await work._pending
        await send(owner, "/neko bookmark remind")
        await send(owner, "/neko bookmark on-stuck")
        item = work.timer.bookmark
        reservation = item.reminder
        assert item.on_stuck and reservation is not None
        response = await send(owner, text)
        assert work.timer.bookmark is item and "private drafts" in item.body
        assert not item.dismissed and item.on_stuck and item.reminder == reservation
        assert "private drafts" not in (response or "") and "新一稿" not in (response or "")
    finally:
        await owner.aclose()


@pytest.mark.parametrize("change", ["leave", "replace", "expire", "reload"])
async def test_note_hidden_if_changed_during_translation(desk, monkeypatch, change):
    import asyncio
    from main_logic.role_runtime import work_note

    owner, now = desk
    work = owner.component("work")
    await send(owner, "/neko bookmark save Next step: Compare private drafts")
    to_thread = asyncio.to_thread

    async def translate(fn, *args, **kwargs):
        if fn is work_note._reply and args[1] == "savedText":
            if change == "leave":
                work.select("game")
                work.select("work")
            elif change == "replace":
                work.timer.replace_bookmark(work_note.Bookmark(work, "new draft"))
            elif change == "expire":
                now[0] += 8 * 3600
            else:
                owner.manager._reload_generation = owner.reload_generation + 1
        return await to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", translate)
    try:
        assert await send(owner, "/neko bookmark read") is None
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("change", ["yes", "no", "replace", "expire", "session", "mode", "interrupt", "disabled"])
async def test_confirmed_clipping_is_bound_to_one_live_target(desk, monkeypatch, change):
    from main_logic.role_runtime.work_note import Bookmark

    owner, now = desk
    manager = owner.manager
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Private note A")
        old = work.timer.bookmark
        body = "  Draft B  \n第二稿 "
        question, answer = await propose(owner, "帮我夹一下，" + body)
        assert "替换" in question and "Private note" not in question and "Draft B" not in question
        assert work.timer.bookmark is old
        if change == "replace":
            work.timer.replace_bookmark(Bookmark(work, "note C"))
        elif change == "expire":
            now[0] += 8 * 3600
        elif change == "session":
            manager.session = _make_offline_session_for_callback_media()
        elif change == "mode":
            work.select("leisure")
            work.select("work")
        elif change == "interrupt":
            runtime.interrupt(manager)
        elif change == "disabled":
            monkeypatch.setenv("NEKO_FOCUS_TIMER", "0")
        before = work.timer.bookmark
        result = await answer("no" if change == "no" else "yes")
        if change == "yes":
            assert result == "applied"
            assert work.timer.bookmark.body == body and not old.body
        else:
            assert result in ("declined", "not_taken")
            assert work.timer.bookmark is before
        assert await answer() == "not_taken"
        manager._start_turn_context.assert_not_called()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("text,after", [
    ("清除思路书签", None), ("帮我夹一下，第二稿", "第二稿"), ("取消这次书签提醒", "Next step: Compare drafts"),
])
@pytest.mark.parametrize("handoff", [True, False], ids=["returned", "same_window"])
async def test_bookmark_confirmation_rechecks_control_after_focus_settings(desk, monkeypatch, text, after, handoff):
    import asyncio

    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    try:
        body = "Next step: Compare drafts"
        await send(owner, "/neko bookmark save " + body)
        await send(owner, "/neko focus")
        if work._pending is not None:
            await work._pending
        await send(owner, "/neko bookmark remind")
        await send(owner, "/neko bookmark on-stuck")
        item = work.timer.bookmark
        reservation = item.reminder
        assert item.on_stuck and reservation is not None
        turns = manager.session.stream_text.await_count
        _, answer = await propose(owner, text)
        rendered = manager.render_chat_blocks.await_count

        async def load_settings(**kwargs):
            if handoff:
                original = manager.websocket
                manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="other")
                await asyncio.sleep(0)
                original._neko_action_scope = "renewed"
                manager.websocket = original
            return {}

        read = AsyncMock(side_effect=load_settings)
        monkeypatch.setattr(preferences, "aload_global_conversation_settings", read)
        result = await answer()
        read.assert_awaited_once()
        if handoff:
            assert result == "not_taken"
            assert manager.render_chat_blocks.await_count == rendered
            assert work.timer.bookmark is item and item.body == body
            assert item.on_stuck and item.reminder == reservation
            assert body in await send(owner, "/neko bookmark read")
        else:
            assert result == "applied"
            assert not item.on_stuck and item.reminder is None
            current = work.timer.bookmark
            assert (current.body if current else None) == after
        assert manager.session.stream_text.await_count == turns
    finally:
        await owner.aclose()


@pytest.mark.parametrize("text,line,body,focus", [
    ("这轮专注结束提醒我看书签", "专注计时", "Next step: Compare drafts", False),
    ("下次我说卡住就提醒我", "下一步", "Compare drafts", True),
])
async def test_impossible_reservation_explains_itself_without_a_card(desk, text, line, body, focus):
    from main_logic.role_runtime import action_confirm

    owner, _ = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save " + body)
        if focus:
            await send(owner, "/neko focus")
        item = work.timer.bookmark
        turns = owner.manager.session.stream_text.await_count
        assert line in (await send(owner, text) or "")
        assert not action_confirm.pending(owner)
        assert owner.manager.session.stream_text.await_count == turns
        assert work.timer.bookmark is item and not item.has_reminders()
        assert await send(owner, "/neko bookmark cancel")
        # Once it can work the same request still needs a click.
        if focus:
            await send(owner, "/neko bookmark save Next step: Compare drafts")
        else:
            await send(owner, "/neko focus")
        question, answer = await propose(owner, text)
        assert question and not work.timer.bookmark.has_reminders()
        assert await answer() == "applied"
        assert work.timer.bookmark.has_reminders()
    finally:
        await owner.aclose()


async def test_focus_ending_before_the_click_still_refuses_the_reservation(desk):
    owner, now = desk
    try:
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        await send(owner, "/neko focus")
        _, answer = await propose(owner, "这轮专注结束提醒我看书签")
        now[0] += 1500
        assert await answer() == "not_taken"
        assert "专注计时" in owner.manager.render_chat_blocks.await_args.args[0][0]["text"]
        assert not owner.component("work").timer.bookmark.has_reminders()
    finally:
        await owner.aclose()


async def test_clear_only_after_confirmed_request_and_manual_fallback(desk, monkeypatch):
    from main_logic.role_runtime import action_confirm

    owner, _ = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Never show this text")
        question, answer = await propose(owner, "删除思路书签？")
        assert "清除" in question and "Never show" not in question
        assert await answer("no") == "declined"
        assert work.timer.bookmark is not None
        _, answer = await propose(owner, "清除思路书签")
        assert await answer() == "applied"
        assert work.timer.bookmark is None
        monkeypatch.setattr(action_confirm, "offer", lambda *args, **kwargs: False)
        line = await send(owner, "记个思路书签，新书签正文")
        assert "/neko bookmark save" in line and "新书签正文" not in line
        assert work.timer.bookmark is None
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("mode", ["unavailable", "failed_send", "explicit"])
async def test_first_text_after_auto_start_has_an_honest_local_receipt(desk, monkeypatch, mode):
    import asyncio
    from starlette.websockets import WebSocketState
    from main_logic.role_runtime import action_confirm

    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    session, manager.session = manager.session, None
    manager.is_active = manager.session_ready = False
    manager.websocket.client_state = WebSocketState.CONNECTED

    async def start(websocket, *, new, input_mode):
        assert websocket is manager.websocket and not new and input_mode == "text"
        manager.session = session
        manager.is_active = manager.session_ready = True

    manager.start_session = AsyncMock(side_effect=start)
    if mode == "unavailable":
        monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: True)
    elif mode == "failed_send":
        manager.websocket.send_json.side_effect = OSError("synthetic unavailable card")
    body = "  Next step: Compare  drafts\n校对第二稿 "
    prefix = "/neko bookmark save " if mode == "explicit" else "帮我夹一下，"
    message = {
        "input_type": "text", "source": "react-chat-window", "data": prefix + body,
        "request_id": "cold-bookmark",
    }
    try:
        await manager._process_stream_input(message)
        if mode == "failed_send":
            pending = owner.component("action_confirmation").pending
            if pending is not None:
                await asyncio.wait_for(pending.job, 2)
        manager.start_session.assert_awaited_once()
        assert message["data"] == prefix + body
        manager.render_chat_blocks.assert_awaited_once()
        line = manager.render_chat_blocks.await_args.args[0][0]["text"]
        assert "校对第二稿" not in line
        if mode == "explicit":
            assert "已保存" in line and work.timer.bookmark.body == body
        else:
            assert work.timer.bookmark is None
            assert "已保存" not in line and "/neko bookmark save" in line
            # The same text can still be submitted explicitly in the new session.
            assert "已保存" in await send(owner, "/neko bookmark save " + body)
            assert work.timer.bookmark.body == body
        session.stream_text.assert_not_awaited()
        manager._start_turn_context.assert_not_called()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("read", ["/neko bookmark read", "刚才做到哪了？"])
async def test_read_does_not_claim_and_denied_write_cannot_report_success(desk, monkeypatch, read):
    from main_logic.role_runtime import actions

    owner, _ = desk
    try:
        assert "没有" in await send(owner, "/neko bookmark clear")
        await send(owner, "/neko bookmark save Existing")
        original_claim = actions.Ticket.claim
        calls = []

        def deny_changes(ticket, key=None):
            if ticket.capability == "work.bookmark":
                calls.append(key)
                return False
            return original_claim(ticket, key)

        monkeypatch.setattr(actions.Ticket, "claim", deny_changes)
        assert "Existing" in await send(owner, read)
        assert calls == []
        _, answer = await propose(owner, "清除思路书签")
        rendered = owner.manager.render_chat_blocks.await_count
        assert await answer() == "not_taken"
        assert len(calls) == 1 and owner.manager.render_chat_blocks.await_count == rendered
        assert owner.component("work").timer.bookmark.body == "Existing"
    finally:
        await owner.aclose()
