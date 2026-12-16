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
def desk(monkeypatch, tmp_path):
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


async def test_quotes_and_unrelated_requests_stay_in_chat(desk):
    owner, _ = desk
    for text in ("请帮我翻译“刚才做到哪了”", "给我一点提示", "我卡住了", "接下来做什么"):
        assert await send(owner, text) is None
    assert owner.manager.session.stream_text.await_count == 4
    await owner.aclose()
