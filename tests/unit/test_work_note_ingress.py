"""Explicit work bookmarks stay on the same local text path as originals."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core, public_knowledge
from main_logic.role_runtime import install_work, intent_bookmark, runtime
from main_logic.role_runtime.expression import Turn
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
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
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


def capture(owner, text, *, source="text"):
    return intent_bookmark.capture(Turn(owner, text, source, owner.input_revision))


async def decide(owner, text, action, **args):
    """Stub the model's choice, then execute the domain's actual offer."""
    offer = capture(owner, text)
    assert offer is not None and action in offer.options
    card = owner.manager.render_chat_blocks
    previous = card.await_count
    assert await offer.apply(action, args, "request") is None
    assert card.await_count == previous + 1 and card.await_args.kwargs["source"] == "system"
    block, = card.await_args.args[0]
    return block["text"]


async def reserve_stuck(owner, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv("NEKO_INTENT_DECISIONS", "1")
        assert "一次" in await send(owner, "/neko bookmark on-stuck")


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


@pytest.mark.parametrize("text,operation,keep_note", [
    ("取消这次书签提醒", "cancel", False), ("先别提示了", "dismiss", False),
    ("我换任务了", None, True), ("取消卡点提醒", "cancel-stuck", True),
    ("/neko bookmark cancel", None, False),
])
async def test_bookmark_cancel_during_translation_keeps_focus_alert(desk, monkeypatch, text, operation, keep_note):
    import asyncio

    owner, now = desk
    work = owner.component("work")
    await send(owner, "/neko bookmark save Next step: Compare results")
    await send(owner, "/neko focus")
    if work._pending is not None:
        await work._pending
    assert "专注" in await send(owner, "/neko bookmark remind")
    await reserve_stuck(owner, monkeypatch)
    to_thread = asyncio.to_thread

    async def translate(fn, *args, **kwargs):
        if fn is install_work.work_note._reply and args[1] == "return":
            if operation is None:
                await send(owner, text)
            else:
                monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
                await decide(owner, text, "bookmark_reminder", operation=operation)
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


async def test_bookmark_body_stays_local_and_one_shot_is_consumed_once(desk, monkeypatch):
    owner, now = desk
    manager = owner.manager
    body = "表格已经核对，下一步：比较两份合成图。"
    assert "已保存" in await send(owner, "帮我夹一下，" + body)
    assert body in await send(owner, "/neko bookmark read")
    await reserve_stuck(owner, monkeypatch)
    assert capture(owner, "刚才做到哪了？") is None
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    assert body in await decide(owner, "刚才做到哪了？", "bookmark_read")
    pending = capture(owner, "这一句是随口聊天")
    assert pending.focus and pending.event == ("bookmark", owner.component("work").timer.bookmark.stuck_id)
    assert capture(owner, "我卡住了").event == pending.event
    assert "比较两份合成图" in await decide(owner, "我卡住了", "bookmark_hint", operation="stuck")
    assert capture(owner, "我卡住了").event is None
    assert "stuck:" not in capture(owner, "我卡住了").slots["bookmark_hint"]["operation"]
    assert all(body not in str(item) for item in manager.sync_message_queue.messages)
    manager._start_turn_context.assert_not_called()
    manager.session.stream_text.assert_not_awaited()
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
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


@pytest.mark.parametrize("text", [
    "清除思路书签？", "清除思路书签?", "清除思路书签吗？",
    "取消这次书签提醒？", "取消这次书签提醒?", "取消这次书签提醒吗？",
    "我先想想", "我换任务了", "这项任务完成了",
    "帮我翻译“清除思路书签”", "他说先别提示了", "先取消书签提醒，算了别取消",
])
async def test_conversation_cannot_change_bookmark_without_a_decision(desk, monkeypatch, text):
    owner, _ = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        await send(owner, "/neko focus")
        if work._pending is not None:
            await work._pending
        await send(owner, "/neko bookmark remind")
        await reserve_stuck(owner, monkeypatch)
        item = work.timer.bookmark
        assert item.reminder is not None and item.on_stuck
        reserved = item.reminder
        await send(owner, text)
        assert work.timer.bookmark is item and item.body == "Next step: Compare drafts"
        assert item.reminder == reserved and item.on_stuck
        assert work.timer.remind
        assert "Compare drafts" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()


@pytest.mark.parametrize("operation", ["clear", "cancel"])
@pytest.mark.parametrize("local", [True, False])
async def test_bookmark_operations_act_only_on_the_requested_target(desk, monkeypatch, operation, local):
    owner, _ = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        await send(owner, "/neko focus")
        if work._pending is not None:
            await work._pending
        await reserve_stuck(owner, monkeypatch)
        await send(owner, "/neko bookmark remind")
        item = work.timer.bookmark
        assert item.on_stuck and item.reminder is not None

        if local:
            receipt = await send(owner, "/neko bookmark " + operation)
        else:
            monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
            # Simulate the host having received explicit confirmation.
            if operation == "clear":
                receipt = await decide(owner, "帮忙清掉这条书签好吗？", "bookmark_clear")
            else:
                receipt = await decide(owner, "请帮我取消这次书签提醒好吗？", "bookmark_reminder", operation="cancel")
        assert work.timer.remind and not item.on_stuck and item.reminder is None
        if operation == "clear":
            assert "已清除" in receipt and not item.body and work.timer.bookmark is None
            assert "没有" in await send(owner, "/neko bookmark read")
        else:
            assert "已关闭" in receipt and work.timer.bookmark is item
            assert "Compare drafts" in await send(owner, "/neko bookmark read")
    finally:
        await owner.aclose()


async def test_bookmark_offer_has_no_saved_text_or_invented_targets(desk, monkeypatch):
    owner, _ = desk
    work = owner.component("work")
    try:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        assert set(capture(owner, "给点提示").options) == {"bookmark_save"}
        await send(owner, "帮我夹一下，下一步：核对合成图A07")
        item = work.timer.bookmark
        offer = capture(owner, "改下提醒", source="voice")
        assert "核对合成图A07" not in repr((offer.options, offer.context, offer.slots))
        previous = owner.manager.render_chat_blocks.await_count
        for action, args, source in [
            ("bookmark_clear", {}, "context"),
            ("bookmark_clear", {"target": "another"}, "request"),
            ("bookmark_save", {"body": "overwrite"}, "request"),
            ("bookmark_reminder", {}, "request"),
            ("bookmark_reminder", {"operation": "remind"}, "request"),
            ("bookmark_reminder", {"operation": "cancel"}, "request"),
            ("bookmark_hint", {"operation": "stuck"}, "request"),
            ("bookmark_hint", {"operation": "clear"}, "request"),
        ]:
            assert await offer.apply(action, args, source) is None
        assert owner.manager.render_chat_blocks.await_count == previous
        assert work.timer.bookmark is item and not item.on_stuck and item.reminder is None
        one_shot = capture(owner, "我再遇到瓶颈的时候，能给我看看之前记下的下一步吗？", source="voice")
        for _ in range(2):
            await one_shot.apply("bookmark_reminder", {"operation": "on-stuck"}, "request")
        assert item.on_stuck and owner.manager.render_chat_blocks.await_count == previous + 1
        assert "核对合成图A07" in await decide(owner, "上次我打算先做哪一步", "bookmark_hint", operation="next_step")
        assert "核对合成图A07" not in str(owner.manager.sync_message_queue.messages)
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("interruption", [
    "new_note", "turn", "session", "reload", "expiry", "disabled", "mode", "settings",
])
async def test_bookmark_cannot_apply_stale_decision_across_settings_read(desk, monkeypatch, interruption):
    owner, now = desk
    work = owner.component("work")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    try:
        await send(owner, "/neko bookmark save Next step: A")
        pending = capture(owner, "清掉这次的思路书签")
        before = owner.manager.render_chat_blocks.await_count

        async def change(_feature):
            if interruption == "new_note":
                work.timer.replace_bookmark(install_work.work_note.Bookmark(work, "Next step: B"))
            elif interruption == "turn":
                runtime.interrupt(owner.manager)
            elif interruption == "session":
                owner.manager.session = _make_offline_session_for_callback_media()
            elif interruption == "reload":
                owner.manager._reload_generation = owner.reload_generation + 1
            elif interruption == "expiry":
                now[0] += 8 * 3600
            elif interruption == "disabled":
                monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
            elif interruption == "mode":
                work.select("leisure")
            elif interruption == "settings":
                return None
            return True

        monkeypatch.setattr(install_work, "selected", change)
        await pending.apply("bookmark_clear", {}, "request")
        assert owner.manager.render_chat_blocks.await_count == before
        if interruption == "mode":
            assert work.timer.bookmark is None
        else:
            assert work.timer.bookmark.body == ("Next step: B" if interruption == "new_note" else "Next step: A")
    finally:
        await owner.aclose()


async def test_local_clear_stays_bound_during_settings_read(desk, monkeypatch):
    owner, _ = desk
    work = owner.component("work")
    try:
        assert "没有" in await send(owner, "/neko bookmark clear")
        await send(owner, "/neko bookmark save Next step: A")
        assert await send(owner, "/neko bookmarkclear") == await send(owner, "/neko bookmark invalid")
        assert work.timer.bookmark.body == "Next step: A"

        async def change(_feature):
            work.timer.replace_bookmark(install_work.work_note.Bookmark(work, "Next step: B"))
            return True

        monkeypatch.setattr(install_work, "selected", change)
        assert await send(owner, "/neko bookmark clear") is None
        assert work.timer.bookmark.body == "Next step: B"
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("body", ["下周一  比较 A/B\nWrite TestCase42", "文" * 400, '"\\\n文' * 100])
async def test_only_an_explicit_request_can_save_a_unique_current_text_fragment(desk, monkeypatch, body):
    owner, _ = desk
    work = owner.component("work")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    text = f"请将以下内容记作这份工作的思路书签：{body}。留待明早。"
    try:
        assert capture(owner, text, source="voice") is None
        assert capture(owner, "/neko bookmark save " + body) is None
        assert capture(owner, "帮我夹一下，" + body) is None
        offer = capture(owner, text)
        assert body not in repr((offer.options, offer.context, offer.slots))
        assert await offer.apply("bookmark_save", {"fragment": body}, "request") is None
        item = work.timer.bookmark
        assert item.body == body
        assert "已保存" in owner.manager.render_chat_blocks.await_args.args[0][0]["text"]
        assert body not in str(owner.manager.render_chat_blocks.await_args)
        await offer.apply("bookmark_save", {"fragment": body}, "request")
        assert owner.manager.render_chat_blocks.await_count == 1
        other = capture(owner, "请记下另一段：新草稿")
        assert "bookmark_save" not in other.options
        await other.apply("bookmark_save", {"fragment": "新草稿"}, "request")
        assert work.timer.bookmark is item
        assert body in await send(owner, "/neko bookmark read")
        assert body not in str(owner.manager.sync_message_queue.messages)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("text,fragment,source", [
    ("先做 A 后做 B", "先做 A", "context"),
    ("把刚才说的方案记下来", "之前那轮的方案", "request"),
    ("保存这段：结果未知", "尚未确定结果", "request"),
    ("记下 AAA", "AA", "request"),
    ("记下唯一一段", "记下唯一一段", "request"),
    ("帮我夹一下", "", "request"),
    ("记上    一段", "    ", "request"),
    ("写入：" + "A" * 401, "A" * 401, "request"),
])
async def test_new_bookmark_rejects_unverified_fragments(desk, monkeypatch, text, fragment, source):
    owner, _ = desk
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    try:
        await capture(owner, text).apply("bookmark_save", {"fragment": fragment}, source)
        assert owner.component("work").timer.bookmark is None
        owner.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("interruption", ["replaced", "new_input"])
async def test_new_bookmark_rechecks_the_empty_target_after_await(desk, monkeypatch, interruption):
    owner, _ = desk
    work = owner.component("work")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")

    async def change(_feature):
        if interruption == "replaced":
            work.timer.replace_bookmark(install_work.work_note.Bookmark(work, "manual"))
        else:
            runtime.interrupt(owner.manager)
        return True

    try:
        offer = capture(owner, "留个书签：对比两张图")
        monkeypatch.setattr(install_work, "selected", change)
        await offer.apply("bookmark_save", {"fragment": "对比两张图"}, "request")
        if interruption == "replaced":
            assert work.timer.bookmark.body == "manual"
        else:
            assert work.timer.bookmark is None
        owner.manager.render_chat_blocks.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("expiry", ["clock", "callback"])
async def test_expired_bookmark_frees_the_target_for_a_fresh_request(desk, monkeypatch, expiry):
    owner, now = desk
    work = owner.component("work")
    try:
        await send(owner, "/neko bookmark save Previous")
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        stale = capture(owner, "清除思路书签")
        previous = work.timer.bookmark
        if expiry == "clock":
            now[0] += 8 * 3600
        else:
            previous.close()
        assert work.timer.bookmark is previous and not previous.current(work)
        await decide(owner, "请存下这个步骤：检查第二页", "bookmark_save", fragment="检查第二页")
        await stale.apply("bookmark_clear", {}, "request")
        assert work.timer.bookmark.body == "检查第二页"
        assert not previous.body and previous._expiry.cancelled()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("operation,choice", [
    ("clear", "yes"), ("clear", "no"), ("clear", "new_note"), ("clear", "language"),
    ("cancel", "yes"), ("cancel", "no"), ("cancel-stuck", "no"), ("dismiss", "no"),
])
async def test_destructive_bookmark_decision_requires_confirmation_of_the_same_target(
        desk, monkeypatch, operation, choice):
    import asyncio

    from starlette.websockets import WebSocketState

    from main_logic import intent_decision
    from main_logic.role_runtime import intent_confirm

    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    question = asyncio.get_running_loop().create_future()

    async def receive(frame):
        if frame.get("question") and not question.done():
            question.set_result(frame)

    try:
        await send(owner, "/neko bookmark save Next step: Synthetic-71")
        await send(owner, "/neko focus")
        if work._pending is not None:
            await work._pending
        await send(owner, "/neko bookmark remind")
        await reserve_stuck(owner, monkeypatch)
        item = work.timer.bookmark
        reminder = item.reminder
        assert reminder is not None and item.on_stuck
        before = manager.render_chat_blocks.await_count
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=receive)
        action = "bookmark_clear" if operation == "clear" else "bookmark_reminder"
        args = {} if operation == "clear" else {"operation": operation}
        model = AsyncMock(return_value={"action": action, "args": args, "source": "request", "confidence": 0.99})
        monkeypatch.setattr(intent_decision, "decide", model)
        text = {
            "clear": "能帮忙清掉这份思路书签吗？",
            "cancel": "取消这次书签提醒？",
            "cancel-stuck": "不再需要卡点时提示我了",
            "dismiss": "不想再看到这张书签的提示了",
        }[operation]
        await send(owner, text)
        frame = await asyncio.wait_for(question, timeout=2)
        assert "Synthetic-71" not in str(frame) and "Synthetic-71" not in str(model.await_args)
        assert work.timer.bookmark is item and item.reminder == reminder and item.on_stuck
        assert manager.render_chat_blocks.await_count == before
        if choice == "new_note":
            work.timer.replace_bookmark(install_work.work_note.Bookmark(work, "Replacement"))
        elif choice == "language":
            async def switch_language(_feature):
                manager.user_language = "en"
                return True
            monkeypatch.setattr(install_work, "selected", switch_language)
        reply = {"question_id": frame["question_id"], "choice": "no" if choice == "no" else "yes"}
        managers = {manager.lanlan_name: manager}
        assert intent_confirm.answer(frame["task_id"], reply, managers)
        assert not intent_confirm.answer(frame["task_id"], reply, managers)
        task = owner.component("expression").intent_task
        if task:
            await asyncio.wait_for(task, timeout=2)
        model.assert_awaited_once()
        assert manager.render_chat_blocks.await_count == before + int(choice == "yes")
        assert work.timer.remind
        if choice == "new_note":
            assert work.timer.bookmark.body == "Replacement"
        elif choice != "yes":
            assert work.timer.bookmark is item and item.reminder == reminder and item.on_stuck
        elif operation == "clear":
            assert work.timer.bookmark is None and not item.body
        else:
            assert work.timer.bookmark is item and item.reminder is None and not item.on_stuck
    finally:
        await owner.aclose()


@pytest.mark.parametrize("decisions", ["0", "1"])
async def test_manual_capture_requires_explicit_replacement_and_keeps_both_passages_local(
        desk, monkeypatch, decisions):
    owner, _ = desk
    manager = owner.manager
    work = owner.component("work")
    previous = "Next step: Compare synthetic-71"
    replacement = "Next step: Inspect synthetic-72  A/B\nCase 2"
    try:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", decisions)
        monkeypatch.setattr(manager, "_note_user_turn", Mock(wraps=manager._note_user_turn))
        assert "已保存" in await send(owner, "帮我夹一下，" + previous)
        await send(owner, "/neko bookmark on-stuck")
        note = work.timer.bookmark
        message = await send(owner, "记个思路书签：" + replacement)
        assert "未覆盖" in message and "/neko bookmark save" in message
        assert previous not in message and replacement not in message
        assert work.timer.bookmark is note and note.on_stuck is (decisions == "1")
        assert previous in await send(owner, "/neko bookmark read")
        assert "已保存" in await send(owner, "/neko bookmark save " + replacement)
        assert replacement in await send(owner, "/neko bookmark read")
        assert not note.body and not note.on_stuck
        manager._note_user_turn.assert_not_called()
        manager.session.stream_text.assert_not_awaited()
        manager._start_turn_context.assert_not_called()
        manager._collect_turn_context.assert_not_awaited()
        assert "synthetic-7" not in str(manager.sync_message_queue.messages)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("decisions", [None, "0", "1"])
async def test_no_stuck_subscription_without_semantics_but_local_hint_still_works(desk, monkeypatch, decisions):
    from main_logic.role_runtime import resources

    owner, _ = desk
    work = owner.component("work")
    try:
        if decisions == "1":
            monkeypatch.setenv("NEKO_INTENT_LIMIT", "0")
            monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
        if decisions is None:
            monkeypatch.delenv("NEKO_INTENT_DECISIONS", raising=False)
        else:
            monkeypatch.setenv("NEKO_INTENT_DECISIONS", decisions)
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        note = work.timer.bookmark
        reply = await send(owner, "/neko bookmark on-stuck")
        assert not note.on_stuck
        assert "未预约" in reply and "/neko bookmark hint" in reply
        assert "Compare drafts" in await send(owner, "/neko bookmark hint")
        assert "未预约" in await send(owner, "/neko bookmark on-stuck")
        assert not note.on_stuck
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("cooling", [False, True])
async def test_stuck_reminder_waits_for_recognized_difficulty_once(desk, monkeypatch, cooling):
    import asyncio

    from main_logic import intent_decision

    owner, _ = desk
    work = owner.component("work")
    manager = owner.manager
    try:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        model = AsyncMock(side_effect=[
            None,
            {"action": "bookmark_hint", "args": {"operation": "stuck"}, "source": "request", "confidence": 0.99},
        ])
        monkeypatch.setattr(intent_decision, "decide", model)
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        if cooling:
            assert "Compare drafts" in await send(owner, "/neko bookmark hint")
        line = await send(owner, "/neko bookmark on-stuck")
        assert "一次" in line and "识别" in line and ("冷却" in line) == cooling
        assert work.timer.bookmark.on_stuck
        model.assert_not_awaited()
        before = manager.render_chat_blocks.await_count
        for index, text in enumerate(("这段很顺利", "到这一步又找不到突破口了")):
            await send(owner, text)
            task = owner.component("expression").intent_task
            if task:
                await asyncio.wait_for(task, timeout=2)
            assert work.timer.bookmark.on_stuck is (index == 0)
            assert manager.render_chat_blocks.await_count == before + index
        assert model.await_count == 2
        final = manager.render_chat_blocks.await_args.args[0][0]["text"]
        assert ("Compare drafts" in final) == (not cooling)
        if cooling:
            assert "一分钟" in final
        await send(owner, "/neko bookmark on-stuck")
        assert work.timer.bookmark.on_stuck
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
        assert "已取消" in await send(owner, "/neko bookmark cancel-stuck")
        assert not work.timer.bookmark.on_stuck
    finally:
        await owner.aclose()


async def test_freeform_note_is_not_silently_interpreted_or_shared(desk, monkeypatch):
    owner, _ = desk
    manager = owner.manager
    body = "Synthetic-A passed, synthetic-B failed"
    try:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        assert "已保存" in await send(owner, "记个思路书签：" + body)
        note = owner.component("work").timer.bookmark
        assert body not in await send(owner, "/neko bookmark hint")
        assert note.last_hint is None
        offer = capture(owner, "要是我卡住了能帮忙提醒一次吗")
        assert offer.focus and offer.event is None
        assert "on-stuck" in offer.slots["bookmark_reminder"]["operation"]
        assert body not in str((offer.options, offer.slots, offer.context))
        await offer.apply("bookmark_reminder", {"operation": "on-stuck"}, "request")
        assert "下一步" in manager.render_chat_blocks.await_args.args[0][0]["text"]
        assert not note.on_stuck
        assert body in await send(owner, "/neko bookmark read")
        manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()


async def test_only_a_new_stuck_subscription_renews_the_event(desk, monkeypatch):
    owner, _ = desk
    try:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
        await send(owner, "/neko bookmark save Next step: Compare drafts")
        assert capture(owner, "Checking drafts").event is None
        await send(owner, "/neko bookmark on-stuck")
        active = capture(owner, "Stuck")
        assert active.event and "Compare drafts" not in str(active.event)
        await send(owner, "/neko bookmark on-stuck")
        assert capture(owner, "Checking drafts").event == active.event
        await send(owner, "/neko bookmark cancel-stuck")
        assert capture(owner, "Checking drafts").event is None
        await send(owner, "/neko bookmark on-stuck")
        renewed = capture(owner, "Checking drafts")
        assert renewed.event and renewed.event != active.event
        owner.manager.session.stream_text.assert_not_awaited()
    finally:
        await owner.aclose()
