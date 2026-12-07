"""Proactive-vision screenshot staging + inject-before-user-reply tests.

Before: a proactive round used the vision model to look at the screen, but
``finish_proactive_delivery`` committed only the text AIMessage and dropped the
screenshot — so when the user replied, the conversation model had no idea what
was on screen.

Now: that screenshot is stashed in a dedicated single slot
``_proactive_image_to_inject`` and the next user text reply folds it in via
``stream_text`` as the LEADING image of that user HumanMessage.

Caching policy (latest spec): cache the last screenshot whenever the backend
obtained one AND a vision model is available; a new proactive round overwrites /
clears the prior cache; the cache has a short TTL
(``_PROACTIVE_SCREENSHOT_TTL_SECONDS``, currently 60s) and expired frames are not
injected.

Contracts under test:
1. ``OmniOfflineClient.set_proactive_screenshot``: write/clear the isolated slot
   + timestamp; never touch the user's own ``_pending_images`` (sharing it would
   steal the user's next frame — Codex P2).
2. ``OmniOfflineClient.stream_text``: the staged screenshot leads the user's own
   frame(s) (temporal order) and is consumed one-shot; with nothing staged the
   behavior is byte-for-byte the old text-only path.
3. TTL + supersede: a screenshot older than ``_PROACTIVE_SCREENSHOT_TTL_SECONDS``
   (60s), OR one whose AI turn was superseded by a later AI message appended
   through another path (greeting / agent callback via ``prompt_ephemeral``), is
   dropped lazily at injection (Codex P2).
4. ``LLMSessionManager.finish_proactive_delivery(vision_screenshot_b64=...)``:
   stage only on a genuine commit (sid not preempted); ``None`` clears the prior
   cache; a sid mismatch (user took over) short-circuits and never stages a
   screenshot for an undelivered turn.
"""
import asyncio
import os
import sys
import time
from queue import Queue
from types import SimpleNamespace

import pytest
from unittest.mock import AsyncMock, MagicMock

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from utils.llm_client import AIMessage, HumanMessage, SystemMessage
from main_logic.core import LLMSessionManager
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.session_state import SessionStateMachine


# ─────────────────────────────────────────────────────────────────────────────
# 1. set_proactive_screenshot — isolated single slot, separate from _pending_images.
# ─────────────────────────────────────────────────────────────────────────────

def _bare_offline() -> OmniOfflineClient:
    """__new__ past __init__; wire up only the slot-related fields."""
    c = OmniOfflineClient.__new__(OmniOfflineClient)
    c._conversation_history = []
    c._pending_images = []
    c._proactive_image_to_inject = None
    c._proactive_image_staged_at = 0.0
    c._proactive_image_history_len = 0
    return c


def test_set_proactive_screenshot_stores_in_isolated_slot():
    c = _bare_offline()
    c.set_proactive_screenshot("SHOT_B64")
    assert c._proactive_image_to_inject == "SHOT_B64"
    # Timestamp at staging for TTL.
    assert c._proactive_image_staged_at > 0.0
    # Critical isolation: never contaminate the user's pending-frame queue (Codex P2 constraint).
    assert c._pending_images == []


def test_set_proactive_screenshot_none_and_empty_clear_slot():
    c = _bare_offline()
    c._proactive_image_to_inject = "OLD"
    c._proactive_image_staged_at = 123.0
    c.set_proactive_screenshot(None)
    assert c._proactive_image_to_inject is None
    assert c._proactive_image_staged_at == 0.0  # Clear the timestamp too.
    # Empty strings also clear the slot (image_b64 or None), rather than counting as images.
    c._proactive_image_to_inject = "OLD"
    c.set_proactive_screenshot("")
    assert c._proactive_image_to_inject is None


def test_close_clears_proactive_slot():
    """close() must clear slot + timestamp + marker + _pending_images (no leak)."""
    c = _bare_offline()
    c._is_responding = False
    c._proactive_image_to_inject = "SHOT"
    c._proactive_image_staged_at = 123.0
    c._proactive_image_history_len = 5
    c.llm = None
    c._genai_client = None

    asyncio.run(OmniOfflineClient.close(c))
    assert c._proactive_image_to_inject is None
    assert c._proactive_image_staged_at == 0.0
    assert c._proactive_image_history_len == 0
    assert c._pending_images == []


# ─────────────────────────────────────────────────────────────────────────────
# 2. stream_text —— stage the screenshot as the leading image of the user reply
# ─────────────────────────────────────────────────────────────────────────────

def _make_offline_for_stream(*, vision_model: str = "vm") -> tuple[OmniOfflineClient, list]:
    """Minimal client that reaches stream_text's message build + first astream call.

    ``_astream_visible_with_tools`` is replaced by a stub that captures the
    messages and immediately raises — the built user HumanMessage is appended to
    history and passed to it before the raise, so we can assert on it; the raise
    hits the generic except → break (no retry, no sleep).
    """
    c = OmniOfflineClient.__new__(OmniOfflineClient)
    c._conversation_history = [SystemMessage(content="sys")]
    c._pending_images = []
    c._proactive_image_to_inject = None
    c._proactive_image_staged_at = 0.0
    c._proactive_image_history_len = 0
    # Before reaching the astream stub, stream_text reads self.llm.max_completion_tokens (focus
    # overrides / summary-budget bump), while self.llm=None means the client is closed
    # and breaks early. With astream stubbed, llm is only a placeholder; a lightweight object
    # with writable max_completion_tokens suffices.
    c.llm = SimpleNamespace(max_completion_tokens=2000)
    c.model = "m"
    c.vision_model = vision_model
    c.max_response_rerolls = 0
    c.max_response_length = 2000
    c._prefix_buffer_size = 0
    c.on_input_transcript = None
    c.on_text_delta = AsyncMock()
    c.on_status_message = None
    c.on_response_discarded = None
    c.on_response_done = None
    c._begin_reasoning_stream = MagicMock()
    c.switch_model = AsyncMock()

    captured: list = []

    async def _fake_astream_visible(messages, **overrides):
        # messages currently equals self._conversation_history, ending in the newly built user message.
        captured.append(list(messages))
        raise RuntimeError("stop-after-construction")
        yield  # pragma: no cover — mark as an async generator.

    c._astream_visible_with_tools = _fake_astream_visible
    return c, captured


def _last_user_message(captured: list) -> HumanMessage:
    assert captured, "astream never called — message did not get built"
    msg = captured[0][-1]
    assert isinstance(msg, HumanMessage)
    return msg


def _image_urls(content: list) -> list[str]:
    return [
        item["image_url"]["url"]
        for item in content
        if isinstance(item, dict) and item.get("type") == "image_url"
    ]


def test_stream_text_injects_proactive_screenshot_before_user_text():
    c, captured = _make_offline_for_stream()
    c.set_proactive_screenshot("PROACTIVE_B64")

    asyncio.run(c.stream_text("这是什么呀"))

    msg = _last_user_message(captured)
    assert isinstance(msg.content, list)
    urls = _image_urls(msg.content)
    assert urls == ["data:image/jpeg;base64,PROACTIVE_B64"]
    # Image precedes text (inserted before the user's utterance).
    assert msg.content[0].get("type") == "image_url"
    assert msg.content[-1] == {"type": "text", "text": "这是什么呀"}
    # Consume once: clear the slot afterward, never injecting into later turns.
    assert c._proactive_image_to_inject is None
    # Image present → switch to vision model so the dialogue model can actually see the screen.
    c.switch_model.assert_awaited_once()


def test_stream_text_orders_proactive_before_user_frame():
    """Staged screenshot (the screen she commented on) leads the user's own
    frame — temporal order, so the model doesn't read the earlier screen as the
    user's just-captured frame. Both cleared after consume."""
    c, captured = _make_offline_for_stream()
    c._pending_images = ["USER_FRAME_B64"]
    c.set_proactive_screenshot("PROACTIVE_B64")

    asyncio.run(c.stream_text("看看这个"))

    msg = _last_user_message(captured)
    urls = _image_urls(msg.content)
    assert urls == [
        "data:image/jpeg;base64,PROACTIVE_B64",
        "data:image/jpeg;base64,USER_FRAME_B64",
    ]
    assert c._proactive_image_to_inject is None
    assert c._pending_images == []


def test_stream_text_without_staging_is_text_only():
    """Nothing staged, no user frame → plain-text message, identical to the
    pre-change path (no regression)."""
    c, captured = _make_offline_for_stream()

    asyncio.run(c.stream_text("普通一句话"))

    msg = _last_user_message(captured)
    assert msg.content == "普通一句话"  # Plain string, not a multimodal list.
    c.switch_model.assert_not_awaited()


def test_stream_text_drops_expired_screenshot():
    """Staged > 2-min TTL → not injected, plain-text reply, expired slot cleared."""
    from main_logic.omni_offline_client import _PROACTIVE_SCREENSHOT_TTL_SECONDS

    c, captured = _make_offline_for_stream()
    c.set_proactive_screenshot("STALE_B64")
    # Move the staging timestamp beyond TTL to simulate a much later user reply.
    c._proactive_image_staged_at = time.monotonic() - (_PROACTIVE_SCREENSHOT_TTL_SECONDS + 5)

    asyncio.run(c.stream_text("现在才回你"))

    msg = _last_user_message(captured)
    assert msg.content == "现在才回你"  # Expired → plain text, no image.
    assert c._proactive_image_to_inject is None
    assert c._proactive_image_staged_at == 0.0
    c.switch_model.assert_not_awaited()


def test_stream_text_injects_within_ttl():
    """Within TTL (just staged) → injected. Dual of the expiry case, pinning both
    sides of the TTL boundary."""
    c, captured = _make_offline_for_stream()
    c.set_proactive_screenshot("FRESH_B64")  # staged_at = now

    asyncio.run(c.stream_text("马上回你"))

    msg = _last_user_message(captured)
    assert _image_urls(msg.content) == ["data:image/jpeg;base64,FRESH_B64"]


def test_stream_text_drops_screenshot_superseded_by_later_ai_turn():
    """A later AI turn after staging (e.g. greeting / agent callback via
    prompt_ephemeral, NOT finish_proactive_delivery) supersedes the screenshot —
    it's no longer tied to the last AI turn, so injection drops it. Pins Codex P2:
    another delivery path not clearing the slot still can't leak a stale screen
    into the user's reply."""
    c, captured = _make_offline_for_stream()
    c.set_proactive_screenshot("SCREEN_TALK_B64")  # marker = len([Sys]) = 1
    # Simulate a subsequent AI turn delivered through prompt_ephemeral growing history (without set_*).
    c._conversation_history.append(AIMessage(content="顺便说，记得喝水哦"))

    asyncio.run(c.stream_text("好的"))

    msg = _last_user_message(captured)
    assert msg.content == "好的"  # Discard stale screen → plain text.
    assert c._proactive_image_to_inject is None
    assert c._proactive_image_history_len == 0
    c.switch_model.assert_not_awaited()


def test_proactive_injected_image_evicts_through_normal_keep_turns():
    """Once injected, the proactive screenshot is a normal list-content image turn
    and occupies a history image slot governed by the SAME _evict_old_images
    (keep_turns=2) as user frames — no special-casing, no exemption. With two
    newer image turns, the proactive turn's image is stripped (text kept) just
    like any older user image would be."""
    c = _bare_offline()

    def _img_turn(url_tag: str, text: str) -> HumanMessage:
        return HumanMessage(content=[
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{url_tag}"}},
            {"type": "text", "text": text},
        ])

    # Oldest image turn = the proactive-injected reply (image leads, then text),
    # exactly the shape stream_text builds. Then two newer user image turns.
    proactive_turn = _img_turn("PROACTIVE", "这是什么")
    c._conversation_history = [
        SystemMessage(content="sys"),
        proactive_turn,
        AIMessage(content="ai-1"),
        _img_turn("USER1", "看这个"),
        AIMessage(content="ai-2"),
        _img_turn("USER2", "还有这个"),
    ]

    c._evict_old_images()  # keep_turns=2 → keep the two newest image turns

    # Proactive turn is the oldest image turn → image stripped, collapses to text.
    assert "这是什么" in str(c._conversation_history[1].content)
    assert "Historical image attachment record: 1" in str(c._conversation_history[1].content)
    assert _image_urls(c._conversation_history[1].content) == []
    # The two newer image turns keep their images.
    assert _image_urls(c._conversation_history[3].content) == ["data:image/jpeg;base64,USER1"]
    assert _image_urls(c._conversation_history[5].content) == ["data:image/jpeg;base64,USER2"]


# ─────────────────────────────────────────────────────────────────────────────
# 2b. prompt_ephemeral —— a visible ephemeral reply supersedes the staged screen
#     (covers persist_response=False replies the history-len marker can't see)
# ─────────────────────────────────────────────────────────────────────────────

def _make_offline_for_ephemeral():
    """Minimal client to drive prompt_ephemeral up to its finally block."""
    c = OmniOfflineClient.__new__(OmniOfflineClient)
    c._conversation_history = [SystemMessage(content="sys")]
    c._pending_images = []
    c._proactive_image_to_inject = None
    c._proactive_image_staged_at = 0.0
    c._proactive_image_history_len = 0
    c.model = "m"
    c.vision_model = ""  # no images here, keep model switch out of the path
    c._is_responding = False
    c._prefix_buffer_size = 0
    c.master_name = "M"
    c.lanlan_name = "L"
    c.on_text_delta = AsyncMock()
    c.on_status_message = None
    c.on_response_done = AsyncMock()
    c._begin_reasoning_stream = MagicMock(return_value=1)
    c._notify_reasoning_done = AsyncMock()

    def _set_chunks(chunks):
        async def _fake(messages, **_overrides):
            # ``**_overrides``: the real signature forwards per-turn options
            # (e.g. the tool-frame turn id) that this fixture does not model.
            # Pinning the bare signature made an added option look like a
            # prompt_ephemeral crash rather than a fixture gap.
            for ch in chunks:
                yield ch
        c._astream_visible_with_tools = _fake

    return c, _set_chunks


def test_prompt_ephemeral_visible_reply_supersedes_staged_screenshot():
    """The avatar-tap path: a visible persist_response=False reply leaves history
    length unchanged (the marker can't see it), so prompt_ephemeral itself must
    clear the staged screenshot when it commits visible text (Codex P2)."""
    c, set_chunks = _make_offline_for_ephemeral()
    c.set_proactive_screenshot("SCREEN_B64")
    set_chunks([SimpleNamespace(content="戳你一下喵~")])

    committed = asyncio.run(
        c.prompt_ephemeral("======戳头像======", completion_mode="response", persist_response=False)
    )

    assert committed is True
    assert c._proactive_image_to_inject is None
    assert c._proactive_image_staged_at == 0.0
    assert c._proactive_image_history_len == 0


def test_prompt_ephemeral_no_visible_text_keeps_staged_screenshot():
    """An aborted / no-text ephemeral attempt must NOT drop a still-valid staged
    screen (the user saw no new reply)."""
    c, set_chunks = _make_offline_for_ephemeral()
    c.set_proactive_screenshot("SCREEN_B64")
    set_chunks([])  # nothing emitted → content_committed is False

    committed = asyncio.run(
        c.prompt_ephemeral("======戳头像======", completion_mode="response", persist_response=False)
    )

    assert committed is False
    assert c._proactive_image_to_inject == "SCREEN_B64"


def test_prompt_ephemeral_cancel_does_not_emit_response_done_boundary():
    """A locally cancelled proactive stream must not close a TTS turn."""
    c, _set_chunks = _make_offline_for_ephemeral()

    async def _cancelled_stream(_messages, **_overrides):
        await c.cancel_response()
        if False:
            yield SimpleNamespace(content="")

    c._astream_visible_with_tools = _cancelled_stream

    committed = asyncio.run(
        c.prompt_ephemeral(
            "======启动问候======",
            completion_mode="response",
            persist_response=False,
        )
    )

    assert committed is False
    c.on_response_done.assert_not_awaited()


def test_prompt_ephemeral_committed_text_callback_receives_sanitized_text_once():
    c, set_chunks = _make_offline_for_ephemeral()
    set_chunks([
        SimpleNamespace(content="[play_music:demo] "),
        SimpleNamespace(content="欢迎回来 "),
    ])
    committed_texts = []

    committed = asyncio.run(
        c.prompt_ephemeral(
            "======启动问候======",
            completion_mode="response",
            persist_response=False,
            on_committed_text=committed_texts.append,
        )
    )

    assert committed is True
    assert committed_texts == ["欢迎回来"]


def test_prompt_ephemeral_committed_text_callback_skips_nonverbal_only_output():
    c, set_chunks = _make_offline_for_ephemeral()
    set_chunks([SimpleNamespace(content="[play_music:demo]")])
    committed_texts = []

    committed = asyncio.run(
        c.prompt_ephemeral(
            "======启动问候======",
            completion_mode="response",
            persist_response=False,
            on_committed_text=committed_texts.append,
        )
    )

    assert committed is False
    assert committed_texts == []


def test_prompt_ephemeral_committed_text_callback_failure_does_not_skip_done():
    c, set_chunks = _make_offline_for_ephemeral()
    set_chunks([SimpleNamespace(content="欢迎回来")])

    def _raise_on_committed_text(_text: str) -> None:
        raise RuntimeError("callback failed")

    committed = asyncio.run(
        c.prompt_ephemeral(
            "======启动问候======",
            completion_mode="response",
            persist_response=False,
            on_committed_text=_raise_on_committed_text,
        )
    )

    assert committed is True
    c.on_response_done.assert_awaited_once_with()


def test_prompt_ephemeral_commits_visible_text_before_cancelled_cleanup():
    c, set_chunks = _make_offline_for_ephemeral()
    set_chunks(
        [
            SimpleNamespace(content="[play_music:demo] "),
            SimpleNamespace(content="欢迎回来"),
        ]
    )
    c._notify_reasoning_done = AsyncMock(side_effect=asyncio.CancelledError())
    committed_texts = []

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            c.prompt_ephemeral(
                "======启动问候======",
                completion_mode="response",
                persist_response=False,
                on_committed_text=committed_texts.append,
            )
        )

    assert committed_texts == ["欢迎回来"]
    c.on_response_done.assert_not_awaited()


# ─────────────────────────────────────────────────────────────────────────────
# 3. finish_proactive_delivery(vision_screenshot_b64=...) —— stage only on commit
# ─────────────────────────────────────────────────────────────────────────────

def _make_mgr() -> LLMSessionManager:
    """Minimal manager assembly reused from test_proactive_action_note.py."""
    mgr = LLMSessionManager.__new__(LLMSessionManager)
    mgr.use_tts = True
    mgr.tts_cache_lock = asyncio.Lock()
    mgr.lock = asyncio.Lock()
    mgr._proactive_write_lock = asyncio.Lock()
    mgr.tts_pending_chunks = []
    mgr.tts_request_queue = Queue()
    mgr.tts_response_queue = Queue()
    mgr.tts_thread = MagicMock()
    mgr.tts_thread.is_alive.return_value = True
    mgr.tts_ready = True
    mgr.current_speech_id = None
    mgr._tts_done_queued_for_turn = False
    mgr.lanlan_name = "Test"
    mgr.session = None
    mgr.websocket = None
    mgr.sync_message_queue = Queue()
    mgr._enqueue_tts_text_chunk = MagicMock()
    mgr._respawn_tts_worker = MagicMock()
    mgr._tts_norm_speech_id = None
    mgr.send_lanlan_response = AsyncMock()
    mgr.state = SessionStateMachine(lanlan_name="Test")
    mgr._activity_tracker = MagicMock()
    mgr._current_ai_turn_text = ''
    return mgr


def _real_session() -> OmniOfflineClient:
    """Real OmniOfflineClient (__new__) as the session, so the assertions exercise
    the real set_proactive_screenshot + _proactive_image_to_inject slot."""
    sess = OmniOfflineClient.__new__(OmniOfflineClient)
    sess._conversation_history = []
    sess._pending_images = []
    sess._proactive_image_to_inject = None
    sess._proactive_image_staged_at = 0.0
    sess._proactive_image_history_len = 0
    return sess


@pytest.mark.asyncio
async def test_finish_stages_vision_screenshot_on_commit():
    """Screenshot obtained + commit succeeds → it lands in the isolated slot,
    ready for the next user reply to inject."""
    mgr = _make_mgr()
    mgr.current_speech_id = "s"
    mgr.session = _real_session()

    result = await LLMSessionManager.finish_proactive_delivery(
        mgr, "你这屏幕上的图好好看～", expected_speech_id="s",
        vision_screenshot_b64="SHOT_B64",
    )

    assert result is True
    assert mgr.session._proactive_image_to_inject == "SHOT_B64"
    # Screenshot enters only the isolated slot, never the user's _pending_images.
    assert mgr.session._pending_images == []
    # History still contains only a plain-text AIMessage (screenshot is not written as an image).
    assert mgr.session._conversation_history[0].content == "你这屏幕上的图好好看～"


@pytest.mark.asyncio
async def test_finish_clears_stale_screenshot_when_none():
    """A round with no screenshot (passes None) discards any prior cache, so a
    later screen-unrelated talk never trails a stale image."""
    mgr = _make_mgr()
    mgr.current_speech_id = "s"
    mgr.session = _real_session()
    mgr.session._proactive_image_to_inject = "STALE_OLD_SHOT"

    await LLMSessionManager.finish_proactive_delivery(
        mgr, "我突然想起件事", expected_speech_id="s",
        vision_screenshot_b64=None,
    )

    assert mgr.session._proactive_image_to_inject is None


@pytest.mark.asyncio
async def test_finish_does_not_stage_on_sid_mismatch():
    """sid mismatch (user already took over this turn) → finish short-circuits
    and returns False; the screenshot is never staged and the prior slot value is
    not mutated by this orphan undelivered turn."""
    mgr = _make_mgr()
    mgr.current_speech_id = "s_user"
    mgr.session = _real_session()
    mgr.session._proactive_image_to_inject = "PREEXISTING"

    result = await LLMSessionManager.finish_proactive_delivery(
        mgr, "孤儿 proactive", expected_speech_id="s_proactive",
        vision_screenshot_b64="SHOULD_NOT_STAGE",
    )

    assert result is False
    # Neither write a new screenshot nor clear the old one: the whole turn returns early at sid validation.
    assert mgr.session._proactive_image_to_inject == "PREEXISTING"
    assert mgr.session._conversation_history == []


@pytest.mark.asyncio
async def test_finish_closes_the_tool_state_of_its_own_turn():
    mgr = _make_mgr()
    mgr.current_speech_id = "s"
    mgr.session = _real_session()
    mgr._request_tts_done_for_turn = AsyncMock()
    # What this proactive turn noted (she called a task tool in it).
    mgr._turn_acted_through_tools = True

    assert await LLMSessionManager.finish_proactive_delivery(mgr, "顺手帮你查了", expected_speech_id="s") is True

    assert mgr._turn_acted_through_tools is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sign", ["engagement", "sid"])
async def test_finish_leaves_the_tool_state_of_a_user_turn_that_began_meanwhile(sign):
    """The sends and the TTS signal of a delivery are awaited; the user can begin a turn there.

    That turn's words and its tool calls are its own. Cleared by the turn that
    was being delivered, the task it dispatches goes without the user's words,
    and its end no longer says that she acted, so it is checked for a task
    she did hand over.
    """
    mgr = _make_mgr()
    mgr.current_speech_id = "s"
    mgr.session = _real_session()

    async def user_begins_a_turn(*_args, **_kwargs):
        if sign == "engagement":
            mgr.last_user_engagement_time = 1234.5
        else:
            mgr.current_speech_id = "s_user"
        mgr._latest_user_utterance = "明早七点叫我"
        mgr._turn_acted_through_tools = True

    mgr._request_tts_done_for_turn = AsyncMock(side_effect=user_begins_a_turn)

    assert await LLMSessionManager.finish_proactive_delivery(mgr, "今天天气不错", expected_speech_id="s") is True

    assert mgr._latest_user_utterance == "明早七点叫我"
    assert mgr._turn_acted_through_tools is True


def test_plugin_read_arriving_during_model_switch_is_not_lost():
    """The vision-model switch is an await; the staged lists must survive it.

    Reading the plugin list BEFORE that await and clearing it wholesale after
    loses anything that arrived in between: absent from the message that was
    already built, and erased before the next turn could carry it. The user's
    list never had this because it is iterated in place, after the switch.
    """
    c, captured = _make_offline_for_stream()
    c._pending_plugin_images = []
    asyncio.run(c.stream_image("EARLY", source="plugin"))

    async def _switch_and_race(*_a, **_k):
        # A plugin push landing while the vision model is being switched in.
        c._pending_plugin_images.append("DURING")

    c.switch_model = AsyncMock(side_effect=_switch_and_race)

    asyncio.run(c.stream_text("看看这个"))

    sent = [u.rsplit(",", 1)[-1] for u in _image_urls(_last_user_message(captured).content)]
    assert "EARLY" in sent
    # Accounted for either way — attached to this turn, or still staged for the
    # next one. What it must never be is dropped from both.
    assert "DURING" in sent or "DURING" in c._pending_plugin_images


def test_plugin_and_user_frames_share_one_turn_in_source_order():
    c, captured = _make_offline_for_stream()
    c._pending_plugin_images = []
    c.set_proactive_screenshot("SHOT")
    # Two per source: with one each, a reversal inside a group is invisible.
    asyncio.run(c.stream_image("PLUG1", source="plugin"))
    asyncio.run(c.stream_image("PLUG2", source="plugin"))
    asyncio.run(c.stream_image("USER1"))
    asyncio.run(c.stream_image("USER2"))

    asyncio.run(c.stream_text("三个来源"))

    msg = _last_user_message(captured)
    sent = [u.rsplit(",", 1)[-1] for u in _image_urls(msg.content)]
    # Proactive screen leads, then plugin context, then the user's own frames
    # last so they sit closest to the text they belong to. Within each source,
    # arrival order.
    assert sent == ["SHOT", "PLUG1", "PLUG2", "USER1", "USER2"]
    assert msg.content[-1] == {"type": "text", "text": "三个来源"}
    # Both staged lists consumed by this turn; neither leaks into the next.
    assert c._pending_images == []
    assert c._pending_plugin_images == []


# ---------------------------------------------------------------------------
# Per-request ceiling — the CALL SITE.
#
# trim_images_to_turn_budget is unit-tested next to its own constants, but a
# correct helper nobody calls bounds nothing. This asserts stream_text actually
# routes its three sources through it.
# ---------------------------------------------------------------------------


def _b64_sized(decoded_bytes: int, filler: str) -> str:
    return filler * ((decoded_bytes * 4 // 3) // len(filler))


def test_stream_text_trims_attachments_to_the_per_request_ceiling():
    """The three staging quotas are independent; their SUM is not bounded by
    any of them, and it is the sum the provider is asked to accept."""
    from main_logic.proactive_delivery import TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES

    budget = TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES
    proactive = _b64_sized(budget * 5 // 8, "P")
    plugin = _b64_sized(budget // 4, "G")
    user = _b64_sized(budget // 4, "U")

    c, captured = _make_offline_for_stream()
    c._pending_plugin_images = [plugin]
    c._pending_images = [user]
    c.set_proactive_screenshot(proactive)

    asyncio.run(c.stream_text("这几张图"))

    urls = _image_urls(_last_user_message(captured).content)
    # Trimmed from the FRONT: the oldest attachment goes, the user's own frame
    # (nearest the text it belongs to) survives.
    assert urls == [
        f"data:image/jpeg;base64,{plugin}",
        f"data:image/jpeg;base64,{user}",
    ]
    # Trimmed frames are still consumed, exactly like evicted ones: a dropped
    # attachment must not trail into the next turn and fight fresh frames.
    assert c._pending_images == []
    assert c._pending_plugin_images == []
    assert c._proactive_image_to_inject is None


def test_stream_text_keeps_all_attachments_when_the_turn_fits():
    """Dual: the ceiling must not trim a turn that was already within budget."""
    from main_logic.proactive_delivery import TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES

    small = TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES // 8
    proactive = _b64_sized(small, "P")
    plugin = _b64_sized(small, "G")
    user = _b64_sized(small, "U")

    c, captured = _make_offline_for_stream()
    c._pending_plugin_images = [plugin]
    c._pending_images = [user]
    c.set_proactive_screenshot(proactive)

    asyncio.run(c.stream_text("这几张图"))

    urls = _image_urls(_last_user_message(captured).content)
    assert urls == [
        f"data:image/jpeg;base64,{proactive}",
        f"data:image/jpeg;base64,{plugin}",
        f"data:image/jpeg;base64,{user}",
    ]


@pytest.mark.parametrize("own_images", [[], ["QQ_IMAGE"]])
def test_platform_stream_does_not_consume_desktop_image_sources(own_images):
    c, captured = _make_offline_for_stream()
    c._pending_images = ["DESKTOP_ATTACHMENT"]
    c._pending_plugin_images = ["DESKTOP_PLUGIN"]
    c.set_proactive_screenshot("DESKTOP_SCREEN")
    asyncio.run(c.stream_text("QQ input", turn_images=own_images, consume_pending_images=False))
    msg = _last_user_message(captured)
    urls = _image_urls(msg.content) if isinstance(msg.content, list) else []
    assert urls == [f"data:image/jpeg;base64,{image}" for image in own_images]
    assert c._pending_images == ["DESKTOP_ATTACHMENT"]
    assert c._pending_plugin_images == ["DESKTOP_PLUGIN"]
    assert c._proactive_image_to_inject == "DESKTOP_SCREEN"
    # The next desktop input still owns its queues. Refresh only the screenshot
    # history marker to isolate source filtering from the existing supersede rule.
    c.set_proactive_screenshot("DESKTOP_SCREEN")
    captured.clear()
    asyncio.run(c.stream_text("desktop input"))
    assert _image_urls(_last_user_message(captured).content) == [
        "data:image/jpeg;base64,DESKTOP_SCREEN", "data:image/jpeg;base64,DESKTOP_PLUGIN",
        "data:image/jpeg;base64,DESKTOP_ATTACHMENT"]
    assert not c._pending_images and not c._pending_plugin_images
