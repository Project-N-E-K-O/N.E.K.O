"""Unit tests for proactive memory, history, anti-repeat, and callback hardening."""

from __future__ import annotations

import asyncio
import queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from main_logic.core._shared import (
    _proactive_expected_engagement,
    _proactive_expected_sid,
    _proactive_published_text_chunks,
)
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.turn import TurnMixin
from main_logic.cross_server import (
    _LINE_CONTEXT_KEY,
    _LINE_CONTEXT_SYSTEM_PUSH,
    _assistant_history_message,
    _classify_proactive_kind_from_turn_end_msg,
    merge_unsynced_tail_assistants,
)
from main_logic.omni_offline_client._lifecycle import (
    _ephemeral_anti_repeat_handled_by_caller,
    _ephemeral_published_text_chunks,
)
from main_logic.omni_offline_client._shared import _cancelled_turn_end
from main_logic.session_state import SessionStateMachine
from utils.llm_client import AIMessage, SystemMessage


# ---------------------------------------------------------------------------
# 1. Plugin direct_reply history, screenshot clearing, and anti-repeat
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_direct_reply_records_history_clears_screenshot_and_stages_anti_repeat():
    """Delivered plugin direct_reply writes AIMessage with proactive_origin,
    clears any staged proactive screenshot, and feeds the anti-repeat corpus."""
    from app.main_server import character_runtime

    cleared_shots: list = []
    session = SimpleNamespace(
        _conversation_history=[],
        set_proactive_screenshot=lambda val: cleared_shots.append(val),
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        master_name="哥哥",
        current_speech_id="sid-direct",
        last_user_engagement_time=123.0,
        session=session,
        rotate_speech_id_for_response_done=AsyncMock(),
        send_lanlan_response=AsyncMock(return_value=True),
        handle_proactive_complete=AsyncMock(),
    )
    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-direct"

    event = {
        "event_type": "task_result",
        "lanlan_name": "小八",
        "direct_reply": True,
        "detail": "{MASTER_NAME}，定时提醒到了！",
        "text": "{MASTER_NAME}，定时提醒到了！",
    }
    with (
        patch.object(character_runtime, "_get_session_manager", return_value=mgr),
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
    ):
        await character_runtime._handle_agent_event(event)

    assert len(session._conversation_history) == 1
    msg = session._conversation_history[0]
    assert isinstance(msg, AIMessage)
    assert msg.content == "哥哥，定时提醒到了！"
    assert msg.additional_kwargs.get("dialog_source") == "proactive"
    assert msg.additional_kwargs.get("proactive_origin") == "plugin_direct_reply"
    # Verify _cancelled_turn_end treats plugin direct replies as independent turn boundaries.
    assert _cancelled_turn_end([SystemMessage(content="sys"), msg], 0, generation=1) == 1
    assert cleared_shots == [None]
    fake_corpus.stage_output.assert_called_once_with(
        "小八", "哥哥，定时提醒到了！", is_proactive=True
    )
    fake_corpus.flush_staged_detached.assert_called_once_with("staged-direct")
    mgr.handle_proactive_complete.assert_awaited_once_with(
        expected_speech_id="sid-direct",
        expected_user_engagement_time=123.0,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_direct_reply_not_delivered_skips_history_screenshot_and_anti_repeat():
    """When send_lanlan_response rejects direct_reply before publishing, neither
    conversation history, screenshot state, nor anti-repeat is mutated, and the
    event falls back into the proactive callback queue."""
    from app.main_server import character_runtime

    cleared_shots: list = []
    session = SimpleNamespace(
        _conversation_history=[],
        set_proactive_screenshot=lambda val: cleared_shots.append(val),
    )
    mgr = SimpleNamespace(
        lanlan_name="小八",
        master_name="哥哥",
        current_speech_id="sid-direct-drop",
        last_user_engagement_time=55.0,
        session=session,
        rotate_speech_id_for_response_done=AsyncMock(),
        send_lanlan_response=AsyncMock(return_value=False),
        handle_proactive_complete=AsyncMock(),
        submit_proactive_callback=MagicMock(),
    )
    fake_corpus = MagicMock()

    event = {
        "event_type": "task_result",
        "lanlan_name": "小八",
        "direct_reply": True,
        "detail": "不会送达的提醒",
        "text": "不会送达的提醒",
    }
    with (
        patch.object(character_runtime, "_get_session_manager", return_value=mgr),
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
    ):
        await character_runtime._handle_agent_event(event)

    assert session._conversation_history == []
    assert cleared_shots == []
    fake_corpus.stage_output.assert_not_called()
    mgr.handle_proactive_complete.assert_not_awaited()
    mgr.submit_proactive_callback.assert_called_once()
    queued_callback = mgr.submit_proactive_callback.call_args.args[0]
    assert queued_callback["detail"] == "不会送达的提醒"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_direct_reply_published_then_ws_failed_still_records_and_skips_callback_fallback():
    """When send_lanlan_response publishes to sync_message_queue (invoking
    on_published) before a WebSocket write returns False, direct_reply still
    records history/screenshot/anti-repeat, closes the turn, and does not
    re-submit the same event as a duplicate callback."""
    from app.main_server import character_runtime

    cleared_shots: list = []
    session = SimpleNamespace(
        _conversation_history=[],
        set_proactive_screenshot=lambda val: cleared_shots.append(val),
    )

    async def _publish_then_ws_fail(_text, _is_first, *, on_published=None, **_kwargs):
        if on_published is not None:
            on_published(1234.5)
        return False

    mgr = SimpleNamespace(
        lanlan_name="小八",
        master_name="哥哥",
        current_speech_id="sid-direct-ws-fail",
        last_user_engagement_time=88.0,
        session=session,
        rotate_speech_id_for_response_done=AsyncMock(),
        send_lanlan_response=AsyncMock(side_effect=_publish_then_ws_fail),
        handle_proactive_complete=AsyncMock(),
        submit_proactive_callback=MagicMock(),
    )
    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-ws-fail"

    event = {
        "event_type": "task_result",
        "lanlan_name": "小八",
        "direct_reply": True,
        "detail": "{MASTER_NAME}，已经同步到队列啦！",
        "text": "{MASTER_NAME}，已经同步到队列啦！",
    }
    with (
        patch.object(character_runtime, "_get_session_manager", return_value=mgr),
        patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus),
    ):
        await character_runtime._handle_agent_event(event)

    assert len(session._conversation_history) == 1
    assert session._conversation_history[0].content == "哥哥，已经同步到队列啦！"
    assert cleared_shots == [None]
    fake_corpus.stage_output.assert_called_once_with(
        "小八", "哥哥，已经同步到队列啦！", is_proactive=True
    )
    fake_corpus.flush_staged_detached.assert_called_once_with("staged-ws-fail")
    mgr.handle_proactive_complete.assert_awaited_once_with(
        expected_speech_id="sid-direct-ws-fail",
        expected_user_engagement_time=88.0,
    )
    mgr.submit_proactive_callback.assert_not_called()


# ---------------------------------------------------------------------------
# 2. cross_server agent_callback preservation & proactive_kind classification
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_merge_unsynced_tail_assistants_preserves_agent_callbacks():
    """Consecutive plain idle proactive messages still collapse to the latest 1,
    while unread agent_callback reports (capped at latest 2) survive alongside
    at most 1 latest idle proactive message in chronological order."""
    # Pure idle proactive chain -> keeps only latest 1 (anti-bloat rule).
    plain_history = [
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        _assistant_history_message("闲聊1", None),
        _assistant_history_message("闲聊2", None),
        _assistant_history_message("闲聊3", None),
    ]
    removed = merge_unsynced_tail_assistants(plain_history, last_synced_index=1)
    assert removed == 2
    assert [m["content"][0]["text"] for m in plain_history[1:]] == ["闲聊3"]

    # Mixed agent_callback + idle proactive -> keeps report AND latest idle proactive.
    mixed_history = [
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        _assistant_history_message("插件/使魔汇报1", None, proactive_kind="agent_callback"),
        _assistant_history_message("闲聊旧", None),
        _assistant_history_message("闲聊新", None),
    ]
    removed_mixed = merge_unsynced_tail_assistants(mixed_history, last_synced_index=1)
    assert removed_mixed == 1
    assert [m["content"][0]["text"] for m in mixed_history[1:]] == ["插件/使魔汇报1", "闲聊新"]

    # Interleaved chronological order is preserved when plain message precedes callback.
    interleaved = [
        {"role": "user", "content": [{"type": "text", "text": "你好"}]},
        _assistant_history_message("闲聊早", None),
        _assistant_history_message("汇报A", None, proactive_kind="agent_callback"),
        _assistant_history_message("闲聊晚", None),
        _assistant_history_message("汇报B", None, proactive_kind="agent_callback"),
    ]
    removed_interleaved = merge_unsynced_tail_assistants(interleaved, last_synced_index=1)
    assert removed_interleaved == 1
    assert [m["content"][0]["text"] for m in interleaved[1:]] == ["汇报A", "闲聊晚", "汇报B"]

    # Burst of 4 agent_callbacks -> capped to latest 2.
    burst_history = [
        _assistant_history_message(f"汇报{i}", None, proactive_kind="agent_callback")
        for i in range(4)
    ]
    removed_burst = merge_unsynced_tail_assistants(burst_history, last_synced_index=0)
    assert removed_burst == 2
    assert [m["content"][0]["text"] for m in burst_history] == ["汇报2", "汇报3"]


@pytest.mark.unit
def test_assistant_history_message_and_proactive_kind_classification():
    """_classify_proactive_kind_from_turn_end_msg separates genuine agent
    callbacks from user-preempted ordinary proactive turn ends, and
    _assistant_history_message carries both system_push and proactive_kind."""
    assert (
        _classify_proactive_kind_from_turn_end_msg(
            {"type": "system", "data": "turn end agent_callback"}
        )
        == "agent_callback"
    )
    assert (
        _classify_proactive_kind_from_turn_end_msg(
            {
                "type": "system",
                "data": "turn end agent_callback",
                "proactive_kind": "proactive",
            }
        )
        is None
    )
    assert (
        _classify_proactive_kind_from_turn_end_msg(
            {"type": "system", "data": "turn end"}
        )
        is None
    )

    genuine_cb = _assistant_history_message(
        "后台任务已完成",
        None,
        system_push=True,
        proactive_kind="agent_callback",
    )
    assert genuine_cb["metadata"][_LINE_CONTEXT_KEY] == _LINE_CONTEXT_SYSTEM_PUSH
    assert genuine_cb["metadata"]["proactive_kind"] == "agent_callback"

    preempted_proactive = _assistant_history_message(
        "普通搭话",
        None,
        system_push=False,
        proactive_kind=None,
    )
    assert _LINE_CONTEXT_KEY not in preempted_proactive["metadata"]
    assert "proactive_kind" not in preempted_proactive["metadata"]

    # Two user-preempted ordinary proactive messages cannot evict a real callback.
    history = [
        {"role": "user", "content": [{"type": "text", "text": "在吗"}]},
        genuine_cb,
        preempted_proactive,
        _assistant_history_message("另一条普通搭话", None),
    ]
    removed = merge_unsynced_tail_assistants(history, last_synced_index=1)
    assert removed == 1
    assert [m["content"][0]["text"] for m in history[1:]] == ["后台任务已完成", "另一条普通搭话"]


# ---------------------------------------------------------------------------
# 3. ProactiveMixin & TurnMixin turn-end tagging and boundary hardening
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_finish_proactive_delivery_tags_preempted_turn_end_and_chat_original_id():
    """finish_proactive_delivery attaches chat_original_id on both paths and
    tags user-preempted turn end agent_callback with proactive_kind='proactive'."""

    class _DummyDeliveryMgr(ProactiveMixin):
        def __init__(self, *, preempt_on_send: bool):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-p"
            self.last_user_engagement_time = 10.0
            self._proactive_write_lock = asyncio.Lock()
            self.state = SessionStateMachine(lanlan_name="小八")
            self.session = None
            self.use_tts = False
            self.tts_thread = None
            self._tts_done_queued_for_turn = False
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {"sid-p": {"recordId": "rec-99"}}
            self._turn_acted_through_tools = False
            self._proactive_vision_enabled = False
            self._proactive_vision_revocation_epoch = 0
            self._preempt_on_send = preempt_on_send

        async def send_lanlan_response(self, _text, **_kwargs):
            if self._preempt_on_send:
                self.last_user_engagement_time = 20.0
            return True

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

        def _close_turn_tool_state(self):
            return False

    # Normal delivery -> plain 'turn end' with chat_original_id and no proactive_kind override.
    mgr_normal = _DummyDeliveryMgr(preempt_on_send=False)
    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=MagicMock()):
        ok = await mgr_normal.finish_proactive_delivery(
            "普通搭话",
            expected_speech_id="sid-p",
            expected_user_engagement_time=10.0,
            source_tag="CHAT",
        )
    assert ok is True
    msg_normal = mgr_normal.sync_message_queue.get_nowait()
    assert msg_normal == {
        "type": "system",
        "data": "turn end",
        "chat_original_id": "rec-99",
    }

    # Preempted during delivery -> 'turn end agent_callback' tagged proactive_kind='proactive'.
    mgr_preempt = _DummyDeliveryMgr(preempt_on_send=True)
    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=MagicMock()):
        ok2 = await mgr_preempt.finish_proactive_delivery(
            "闲聊一句",
            expected_speech_id="sid-p",
            expected_user_engagement_time=10.0,
            source_tag="CHAT",
        )
    assert ok2 is True
    msg_preempt = mgr_preempt.sync_message_queue.get_nowait()
    assert msg_preempt == {
        "type": "system",
        "data": "turn end agent_callback",
        "proactive_kind": "proactive",
        "chat_original_id": "rec-99",
    }
    assert _classify_proactive_kind_from_turn_end_msg(msg_preempt) is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_handle_proactive_complete_respects_contextvars_and_closes_uncommitted_tool_state():
    """handle_proactive_complete reads _proactive_expected_sid and
    _proactive_expected_engagement when callers omit explicit args, closes tool
    state on content_committed=False only while still owning the turn, and
    preserves a newly started user turn's tool state on both paths."""

    class _DummyTurnMgr(TurnMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-proactive"
            self.last_user_engagement_time = 100.0
            self._turn_acted_through_tools = True
            self._tool_wait_bubble = False
            self.use_tts = False
            self.tts_thread = None
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {}

        def _close_turn_tool_state(self):
            acted = self._turn_acted_through_tools
            self._turn_acted_through_tools = False
            return acted

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

    # Case 1: uncommitted while still owned -> closes leaked tool state.
    mgr = _DummyTurnMgr()
    sid_tok = _proactive_expected_sid.set("sid-proactive")
    eng_tok = _proactive_expected_engagement.set(100.0)
    try:
        await mgr.handle_proactive_complete(content_committed=False)
    finally:
        _proactive_expected_engagement.reset(eng_tok)
        _proactive_expected_sid.reset(sid_tok)
    assert mgr._turn_acted_through_tools is False

    # Case 2: uncommitted after speech_id changed -> leaves new user turn's flag intact.
    mgr2 = _DummyTurnMgr()
    mgr2.current_speech_id = "sid-user-new"
    sid_tok = _proactive_expected_sid.set("sid-proactive")
    eng_tok = _proactive_expected_engagement.set(100.0)
    try:
        await mgr2.handle_proactive_complete(content_committed=False)
    finally:
        _proactive_expected_engagement.reset(eng_tok)
        _proactive_expected_sid.reset(sid_tok)
    assert mgr2._turn_acted_through_tools is True

    # Case 3: committed after user engagement moved (detected via contextvar) ->
    # emits turn end agent_callback without clearing the user turn's tool state.
    mgr3 = _DummyTurnMgr()
    mgr3.last_user_engagement_time = 200.0
    sid_tok = _proactive_expected_sid.set("sid-proactive")
    eng_tok = _proactive_expected_engagement.set(100.0)
    try:
        await mgr3.handle_proactive_complete(content_committed=True)
    finally:
        _proactive_expected_engagement.reset(eng_tok)
        _proactive_expected_sid.reset(sid_tok)
    assert mgr3._turn_acted_through_tools is True
    assert mgr3.sync_message_queue.get_nowait()["data"] == "turn end agent_callback"


# ---------------------------------------------------------------------------
# 4. prompt_ephemeral published-text anti-repeat & flush durability
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_ephemeral_proactive_stages_anti_repeat_unless_caller_handled():
    """prompt_ephemeral(completion_mode='proactive') stages anti-repeat with
    is_proactive=True unless _ephemeral_anti_repeat_handled_by_caller is True
    or persist_response=False."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-token"

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus):
        client = _client("openai")
        client.script = [[_text("任务已经完成啦")]]
        client.lanlan_name = "小八"
        client.on_proactive_done = AsyncMock()
        ok = await client.prompt_ephemeral("汇报一下", completion_mode="proactive")
        assert ok is True
        fake_corpus.stage_output.assert_called_once_with(
            "小八", "任务已经完成啦", is_proactive=True
        )
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-token")

        # When caller already handles anti_repeat (trigger_greeting), skip staging.
        fake_corpus.reset_mock()
        client2 = _client("openai")
        client2.script = [[_text("早安")]]
        client2.lanlan_name = "小八"
        client2.on_proactive_done = AsyncMock()
        tok = _ephemeral_anti_repeat_handled_by_caller.set(True)
        try:
            ok2 = await client2.prompt_ephemeral("早安", completion_mode="proactive")
        finally:
            _ephemeral_anti_repeat_handled_by_caller.reset(tok)
        assert ok2 is True
        fake_corpus.stage_output.assert_not_called()

        # When persist_response=False, skip staging.
        fake_corpus.reset_mock()
        client3 = _client("openai")
        client3.script = [[_text("临时输出")]]
        client3.lanlan_name = "小八"
        client3.on_proactive_done = AsyncMock()
        ok3 = await client3.prompt_ephemeral(
            "临时", completion_mode="proactive", persist_response=False
        )
        assert ok3 is True
        fake_corpus.stage_output.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_ephemeral_uses_published_chunks_and_flushes_on_error_or_cancel():
    """1) Bound _ephemeral_published_text_chunks restricts staged anti-repeat text
    to chunks that actually crossed the publish boundary.
    2) Delivered chunks are staged even if the stream fails mid-reply.
    3) Detached flush still runs in finally if on_proactive_done raises or
    _notify_reasoning_done is cancelled."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    fake_corpus = MagicMock()
    fake_corpus.stage_output.return_value = "staged-tok"

    class _PartialFailStream:
        def __aiter__(self):
            return self

        def __init__(self):
            self._step = 0

        async def __anext__(self):
            self._step += 1
            if self._step == 1:
                return _text("已经发给用户的前半句")
            raise RuntimeError("mid-stream fatal error")

    with patch("memory.anti_repeat.get_anti_repeat_corpus", return_value=fake_corpus):
        # Case 1: callback raises -> flush_staged_detached still runs in finally.
        client = _client("openai")
        client.script = [[_text("完成了")]]
        client.lanlan_name = "小八"
        client.on_proactive_done = AsyncMock(side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            await client.prompt_ephemeral("汇报", completion_mode="proactive")
        fake_corpus.stage_output.assert_called_once_with("小八", "完成了", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-tok")

        # Case 2: caller binds _ephemeral_published_text_chunks -> only published prefix staged.
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-partial"
        published: list[str] = []

        async def _text_cb(chunk: str, _is_first: bool = False) -> None:
            if not published:
                published.append(chunk)  # simulate second chunk suppressed on takeover

        client2 = _client("openai")
        client2.script = [[_text("前半句"), _text("未展示的后半句")]]
        client2.lanlan_name = "小八"
        client2.on_text_delta = _text_cb
        client2.on_proactive_done = AsyncMock()
        pub_tok = _ephemeral_published_text_chunks.set(published)
        try:
            ok = await client2.prompt_ephemeral("汇报", completion_mode="proactive")
        finally:
            _ephemeral_published_text_chunks.reset(pub_tok)
        assert ok is True
        fake_corpus.stage_output.assert_called_once_with("小八", "前半句", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-partial")

        # Case 3: mid-stream error after first chunk published -> still stages published prefix.
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-err"
        published_err: list[str] = []

        async def _cb_err(chunk: str, _first: bool = False) -> None:
            published_err.append(chunk)

        client3 = _client("openai")
        client3.lanlan_name = "小八"
        client3.on_text_delta = _cb_err
        client3.on_proactive_done = AsyncMock()
        client3.llm.astream = lambda *_a, **_kw: _PartialFailStream()
        pub_tok = _ephemeral_published_text_chunks.set(published_err)
        try:
            await client3.prompt_ephemeral("汇报", completion_mode="proactive")
        finally:
            _ephemeral_published_text_chunks.reset(pub_tok)
        fake_corpus.stage_output.assert_called_once_with(
            "小八", "已经发给用户的前半句", is_proactive=True
        )
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-err")

        # Case 4: without bound published list, on_text_delta fallback uses delivered_delta_chunks.
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-delta"
        client4 = _client("openai")
        client4.lanlan_name = "小八"
        client4.on_text_delta = AsyncMock()
        client4.on_proactive_done = AsyncMock()
        client4.llm.astream = lambda *_a, **_kw: _PartialFailStream()
        await client4.prompt_ephemeral("汇报", completion_mode="proactive")
        fake_corpus.stage_output.assert_called_once_with(
            "小八", "已经发给用户的前半句", is_proactive=True
        )
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-delta")

        # Case 5: cancellation during _notify_reasoning_done still flushes staged anti-repeat.
        fake_corpus.reset_mock()
        fake_corpus.stage_output.return_value = "staged-cancel-reasoning"
        client5 = _client("openai")
        client5.script = [[_text("正常说完")]]
        client5.lanlan_name = "小八"
        client5.on_proactive_done = AsyncMock()
        client5._notify_reasoning_done = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await client5.prompt_ephemeral("汇报", completion_mode="proactive")
        fake_corpus.stage_output.assert_called_once_with("小八", "正常说完", is_proactive=True)
        fake_corpus.flush_staged_detached.assert_called_once_with("staged-cancel-reasoning")


# ---------------------------------------------------------------------------
# 5. Greeting & callback prompt_ephemeral contextvar binding
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cat_greeting_and_new_character_greeting_bind_shared_published_chunks_and_engagement():
    """trigger_cat_greeting and trigger_new_character_greeting bind both
    _proactive_published_text_chunks and _ephemeral_published_text_chunks to the
    same list along with _proactive_expected_engagement, and reset them cleanly."""
    from main_logic.core.greeting import GreetingMixin
    from main_logic.omni_offline_client import OmniOfflineClient

    observed: list[dict] = []

    class _FakeOfflineSession(OmniOfflineClient):
        async def prompt_ephemeral(self, _instruction, **_kwargs):
            proactive_chunks = _proactive_published_text_chunks.get()
            ephemeral_chunks = _ephemeral_published_text_chunks.get()
            observed.append(
                {
                    "same_list": proactive_chunks is ephemeral_chunks and isinstance(proactive_chunks, list),
                    "sid": _proactive_expected_sid.get(),
                    "engagement": _proactive_expected_engagement.get(),
                    "caller_handled": _ephemeral_anti_repeat_handled_by_caller.get(),
                }
            )
            return True

    def _make_fake_offline_session() -> _FakeOfflineSession:
        inst = OmniOfflineClient.__new__(_FakeOfflineSession)
        inst._conversation_history = []
        inst._is_active = True
        return inst

    class _DummyGreetingMgr(GreetingMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.master_name = "哥哥"
            self.user_language = "zh-CN"
            self.current_speech_id = None
            self.last_user_engagement_time = 42.5
            self.lock = asyncio.Lock()
            self._proactive_write_lock = asyncio.Lock()
            self.state = SessionStateMachine(lanlan_name="小八")
            self.session = _make_fake_offline_session()
            self.is_active = True
            self.mode = "text"
            self._takeover_active = False
            self._tts_done_queued_for_turn = False
            self._tts_done_pending_until_ready = False

        def is_goodbye_silent(self):
            return False

        def _is_voice_session_active_or_starting(self):
            return False

    mgr = _DummyGreetingMgr()
    await mgr.trigger_cat_greeting(duration_seconds=600.0, tier="cat1", was_auto=False)

    assert len(observed) == 1
    assert observed[0]["same_list"] is True
    assert observed[0]["sid"] is not None
    assert observed[0]["engagement"] == 42.5
    assert observed[0]["caller_handled"] is False
    # ContextVars must be reset after returning.
    assert _proactive_published_text_chunks.get() is None
    assert _ephemeral_published_text_chunks.get() is None
    assert _proactive_expected_engagement.get() is Ellipsis
    assert _proactive_expected_sid.get() is None

    # Also verify trigger_new_character_greeting binds and resets the same contextvars.
    mgr.last_user_engagement_time = 77.0
    with (
        patch("utils.new_character_greeting_state.has_pending", return_value=True),
        patch("utils.new_character_greeting_state.remove_pending"),
    ):
        await mgr.trigger_new_character_greeting()

    assert len(observed) == 2
    assert observed[1]["same_list"] is True
    assert observed[1]["sid"] is not None
    assert observed[1]["engagement"] == 77.0
    assert observed[1]["caller_handled"] is False
    assert _proactive_published_text_chunks.get() is None
    assert _ephemeral_published_text_chunks.get() is None
    assert _proactive_expected_engagement.get() is Ellipsis
    assert _proactive_expected_sid.get() is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_trigger_greeting_records_published_prefix_when_stream_fails_mid_reply(
    monkeypatch,
):
    """When startup trigger_greeting publishes a prefix and prompt_ephemeral
    then fails without invoking on_committed_text, trigger_greeting still
    commits both greeting_history and anti_repeat once from the published
    prefix before releasing its reservation."""
    from main_logic import core as core_module
    from tests.unit.test_startup_greeting_delivery import (
        _AntiRepeatDouble,
        _GreetingMemoryClient,
        _GreetingSession,
        _HistoryDouble,
        _make_manager,
        _patch_dependencies,
    )

    class _PartialFailGreetingSession(_GreetingSession):
        async def prompt_ephemeral(
            self,
            instruction,
            *,
            images=None,
            on_committed=None,
            on_committed_text=None,
        ):
            self.instructions.append(instruction)
            assert _ephemeral_anti_repeat_handled_by_caller.get() is True
            published_chunks = core_module._proactive_published_text_chunks.get()
            assert published_chunks is not None
            published_chunks.append("早安")
            # Simulate mid-stream failure: prompt_ephemeral clears committed_text
            # and never calls on_committed_text.
            return False

    session = _PartialFailGreetingSession()
    manager = _make_manager(session)
    memory_client = _GreetingMemoryClient()
    history = _HistoryDouble()
    anti_repeat = _AntiRepeatDouble()
    holiday_commit = MagicMock()
    _patch_dependencies(
        monkeypatch, memory_client, history, anti_repeat, holiday_commit
    )

    await core_module.LLMSessionManager.trigger_greeting(manager)
    if manager._post_commit_tasks:
        await asyncio.gather(*manager._post_commit_tasks)

    history.stage_committed.assert_called_once()
    assert history.stage_committed.call_args.args[1] == "早安"
    anti_repeat.stage_output.assert_called_once_with("Test", "早安", is_proactive=True)
    anti_repeat.flush_staged_detached.assert_called_once()
    history.release_reservation.assert_called_once_with("Test", "reservation-token")
    assert _ephemeral_anti_repeat_handled_by_caller.get() is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_system_greeting_turn_end_does_not_occupy_agent_callback_slots():
    """System-initiated greetings running through handle_proactive_complete tag
    their turn end agent_callback with proactive_kind='proactive' so they do
    not displace real task/plugin callback reports in cross_server, while real
    plugin/agent callbacks retain their reserved slots."""
    from main_logic.agent_event_bus import conversation_reply_origin

    class _DummyTurnMgr(TurnMixin):
        def __init__(self):
            self.lanlan_name = "小八"
            self.current_speech_id = "sid-g"
            self.last_user_engagement_time = 10.0
            self._turn_acted_through_tools = False
            self._tool_wait_bubble = False
            self.use_tts = False
            self.tts_thread = None
            self.websocket = None
            self.sync_message_queue = queue.Queue()
            self._chat_original_turns = {}

        def _close_turn_tool_state(self):
            return False

        def _flush_ai_turn_text_to_tracker(self, **_kwargs):
            return None

    mgr = _DummyTurnMgr()

    # 1. System greeting origin -> proactive_kind='proactive' -> cross_server classifies as None.
    sys_tok = conversation_reply_origin.set(
        {"kind": "system", "is_proactive": True, "plugin_id": None, "task_id": None}
    )
    try:
        await mgr.handle_proactive_complete(content_committed=True)
    finally:
        conversation_reply_origin.reset(sys_tok)
    greeting_turn_end = mgr.sync_message_queue.get_nowait()
    assert greeting_turn_end["data"] == "turn end agent_callback"
    assert greeting_turn_end.get("proactive_kind") == "proactive"
    assert _classify_proactive_kind_from_turn_end_msg(greeting_turn_end) is None

    # 2. Genuine plugin / task-agent callback origin -> no proactive_kind override -> agent_callback.
    for cb_kind in ("plugin", "agent"):
        cb_tok = conversation_reply_origin.set(
            {"kind": cb_kind, "is_proactive": True, "plugin_id": None, "task_id": "t-1"}
        )
        try:
            await mgr.handle_proactive_complete(content_committed=True)
        finally:
            conversation_reply_origin.reset(cb_tok)
        cb_turn_end = mgr.sync_message_queue.get_nowait()
        assert cb_turn_end["data"] == "turn end agent_callback"
        assert "proactive_kind" not in cb_turn_end
        assert _classify_proactive_kind_from_turn_end_msg(cb_turn_end) == "agent_callback"

    # 3. End-to-end tail merge: 2 real task reports followed by a system greeting keep both reports.
    greeting_kind = _classify_proactive_kind_from_turn_end_msg(greeting_turn_end)
    history = [
        {"role": "user", "content": [{"type": "text", "text": "在吗"}]},
        _assistant_history_message("任务报告1", None, system_push=True, proactive_kind="agent_callback"),
        _assistant_history_message("任务报告2", None, system_push=True, proactive_kind="agent_callback"),
        _assistant_history_message(
            "初次见面请多指教",
            None,
            system_push=(greeting_kind == "agent_callback"),
            proactive_kind=greeting_kind,
        ),
    ]
    removed = merge_unsynced_tail_assistants(history, last_synced_index=1)
    assert removed == 0
    assert [m["content"][0]["text"] for m in history[1:]] == [
        "任务报告1",
        "任务报告2",
        "初次见面请多指教",
    ]
