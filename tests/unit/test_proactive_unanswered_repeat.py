# -*- coding: utf-8 -*-
"""Integration contract for silence-aware proactive repetition intervention."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest

import memory.anti_repeat as anti_repeat_module
from config import ANTI_REPEAT_INJECT_TOP_K
from main_logic.proactive_chat.contracts import (
    PROACTIVE_REASON_DELIVERY_PREEMPTED,
    PROACTIVE_REASON_PASS_DUPLICATE,
)
from main_logic.proactive_chat.delivery import _commit_proactive_delivery
from main_logic.proactive_chat import generation as generation_module
from main_logic.proactive_chat.generation import (
    _guard_phase2_output,
    _merge_regen_avoid_terms,
    _proactive_silence_since,
)
from tests.fake_clock import patch_module_clock
from utils.llm_client import HumanMessage, SystemMessage


class _NeverPreemptedState:
    @staticmethod
    def is_proactive_preempted(*_args):
        return False


class _FakeRegenLlm:
    def __init__(self, content: str, on_invoke=None):
        self.content = content
        self.on_invoke = on_invoke

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def ainvoke(self, _messages):
        if self.on_invoke is not None:
            self.on_invoke()
        return SimpleNamespace(content=self.content)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tts_accepted", "committed", "replacement_sid", "expects_cleanup"),
    (
        (False, True, None, True),
        (True, False, None, True),
        (True, False, "avatar-sid", False),
    ),
)
async def test_normal_delivery_guards_tts_and_commit_with_engagement_snapshot(
    tts_accepted,
    committed,
    replacement_sid,
    expects_cleanup,
):
    """Normal proactive chat retracts stale TTS at either guarded boundary."""
    mgr = SimpleNamespace(
        current_speech_id="proactive-sid",
        last_user_engagement_time=100.0,
        state=_NeverPreemptedState(),
        feed_tts_chunk=AsyncMock(return_value=tts_accepted),
        finish_proactive_delivery=AsyncMock(return_value=committed),
        handle_new_message=AsyncMock(),
    )
    if tts_accepted is False:
        async def reject_after_user_engagement(*_args, **_kwargs):
            mgr.last_user_engagement_time = 101.0
            return False

        mgr.feed_tts_chunk.side_effect = reject_after_user_engagement
    if replacement_sid is not None:
        async def finish_after_avatar_response(*_args, **_kwargs):
            mgr.current_speech_id = replacement_sid
            return committed

        mgr.finish_proactive_delivery.side_effect = finish_after_avatar_response

    result = await _commit_proactive_delivery(
        mgr=mgr,
        proactive_sid="proactive-sid",
        character_name="Neko",
        response_text="这句不应在用户互动后送达。",
        source_tag="CHAT",
        active_channels=[],
        selected_web_link=None,
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        is_music_used=False,
        is_playing_music=False,
        music_cooldown=False,
        vision_content=None,
        phase2_use_vision=False,
        screenshot_b64=None,
        proactive_lang="zh",
        master_name="博士",
    )

    mgr.feed_tts_chunk.assert_awaited_once_with(
        "这句不应在用户互动后送达。",
        expected_speech_id="proactive-sid",
        expected_user_engagement_time=100.0,
    )
    if tts_accepted is False:
        mgr.finish_proactive_delivery.assert_not_awaited()
    else:
        mgr.finish_proactive_delivery.assert_awaited_once()
        assert (
            mgr.finish_proactive_delivery.await_args.kwargs[
                "expected_user_engagement_time"
            ]
            == 100.0
        )
    if expects_cleanup:
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    else:
        mgr.handle_new_message.assert_not_awaited()
    assert result.delivery is None
    assert (
        result.result.body["reason_code"]
        == PROACTIVE_REASON_DELIVERY_PREEMPTED
    )


@pytest.mark.asyncio
async def test_normal_delivery_commits_text_when_local_tts_enqueue_fails():
    """An unchanged guard means False came from TTS, not user takeover."""
    mgr = SimpleNamespace(
        current_speech_id="proactive-sid",
        last_user_engagement_time=100.0,
        state=_NeverPreemptedState(),
        feed_tts_chunk=AsyncMock(return_value=False),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
    )

    result = await _commit_proactive_delivery(
        mgr=mgr,
        proactive_sid="proactive-sid",
        character_name="Neko",
        response_text="文字仍应送达。",
        source_tag="CHAT",
        active_channels=[],
        selected_web_link=None,
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        is_music_used=False,
        is_playing_music=False,
        music_cooldown=False,
        vision_content=None,
        phase2_use_vision=False,
        screenshot_b64=None,
        proactive_lang="zh",
        master_name="博士",
    )

    mgr.finish_proactive_delivery.assert_awaited_once()
    mgr.handle_new_message.assert_not_awaited()
    assert result.result is None
    assert result.delivery is not None


@pytest.mark.asyncio
async def test_normal_delivery_passes_its_round_to_the_tts_and_commit_guards():
    """The core TTS/commit critical sections need the round to see a restart."""
    mgr = SimpleNamespace(
        current_speech_id="proactive-sid",
        last_user_engagement_time=100.0,
        state=_NeverPreemptedState(),
        feed_tts_chunk=AsyncMock(return_value=True),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
    )

    await _commit_proactive_delivery(
        mgr=mgr,
        proactive_sid="proactive-sid",
        character_name="Neko",
        response_text="本轮的话。",
        source_tag="CHAT",
        active_channels=[],
        selected_web_link=None,
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        is_music_used=False,
        is_playing_music=False,
        music_cooldown=False,
        vision_content=None,
        phase2_use_vision=False,
        screenshot_b64=None,
        proactive_lang="zh",
        master_name="博士",
        round_id="round-1",
    )

    assert mgr.feed_tts_chunk.await_args.kwargs["expected_round_id"] == "round-1"
    assert mgr.finish_proactive_delivery.await_args.kwargs["expected_round_id"] == "round-1"


@pytest.mark.asyncio
async def test_materialless_music_delivery_is_committed_as_chat_evidence():
    """A bare MUSIC tag cannot exclude ordinary text from the proactive corpus."""
    mgr = SimpleNamespace(
        current_speech_id="proactive-sid",
        last_user_engagement_time=100.0,
        state=_NeverPreemptedState(),
        feed_tts_chunk=AsyncMock(return_value=True),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
    )

    result = await _commit_proactive_delivery(
        mgr=mgr,
        proactive_sid="proactive-sid",
        character_name="Neko",
        response_text="没有实际曲目的普通主动搭话。",
        source_tag="MUSIC",
        active_channels=["music"],
        selected_web_link=None,
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        is_music_used=True,
        is_playing_music=False,
        music_cooldown=False,
        vision_content=None,
        phase2_use_vision=False,
        screenshot_b64=None,
        proactive_lang="zh",
        master_name="博士",
    )

    assert result.result is None
    assert result.delivery is not None
    assert result.delivery.delivered_tag == "CHAT"
    assert result.delivery.delivered_music_link is None
    assert result.delivery.is_music_used is False
    assert (
        mgr.finish_proactive_delivery.await_args.kwargs["source_tag"]
        == "CHAT"
    )


class _FakeStreamingLlm:
    def __init__(self, *chunks: str, on_stream=None):
        self.chunks = chunks
        self.on_stream = on_stream

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def astream(self, _messages):
        if self.on_stream is not None:
            self.on_stream()
        for chunk in self.chunks:
            yield SimpleNamespace(content=chunk)


def test_proactive_silence_since_uses_latest_engagement_signal():
    mgr = SimpleNamespace(
        last_user_message_time=200.0,
        last_user_engagement_time=250.0,
        proactive_engagement_observation_started_at=100.0,
    )
    assert _proactive_silence_since(mgr) == 250.0

    mgr.last_user_message_time = None
    assert _proactive_silence_since(mgr) == 250.0

    mgr.last_user_engagement_time = None
    assert _proactive_silence_since(mgr) == 100.0


def test_merge_regen_avoid_terms_preserves_both_repeat_signals():
    """BM25 and long-window shape terms share the bounded rewrite instruction."""
    merged = _merge_regen_avoid_terms(
        ("rare-topic-a", "rare-topic-b", "rare-topic-c", "rare-topic-d"),
        ("screen-shape", "button-shape", "click-shape", "prompt-shape"),
    )
    expected = [
        "rare-topic-a",
        "screen-shape",
        "rare-topic-b",
        "button-shape",
        "rare-topic-c",
        "click-shape",
        "rare-topic-d",
        "prompt-shape",
    ]
    assert merged == expected[:ANTI_REPEAT_INJECT_TOP_K]
    assert len(merged) == min(ANTI_REPEAT_INJECT_TOP_K, len(expected))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "regen_still_repeats",
        "interaction_during_regen",
        "interaction_during_initial",
        "regen_returns_pass",
        "preempted_after_initial",
        "tts_feed_rejected",
        "tts_feed_failed_locally",
        "finish_rejected",
        "replacement_sid_during_regen",
    ),
    (
        (False, False, False, False, False, False, False, False, False),
        (True, False, False, False, False, False, False, False, False),
        (False, True, False, False, False, False, False, False, False),
        (False, True, False, False, False, False, False, False, True),
        (False, False, True, False, False, False, False, False, False),
        (False, False, False, True, False, False, False, False, False),
        (False, False, True, False, True, False, False, False, False),
        (False, False, False, False, False, True, False, False, False),
        (False, False, False, False, False, False, True, False, False),
        (False, False, False, False, False, False, False, True, False),
    ),
)
async def test_break_reminder_applies_unanswered_repeat_regen_before_delivery(
    monkeypatch,
    regen_still_repeats,
    interaction_during_regen,
    interaction_during_initial,
    regen_returns_pass,
    preempted_after_initial,
    tts_feed_rejected,
    tts_feed_failed_locally,
    finish_rejected,
    replacement_sid_during_regen,
):
    from main_logic.proactive_chat import break_reminders

    initial_text = "记得起来喝水休息一下。"
    regenerated_text = "先望望远处，让眼睛放松一会儿吧。"
    manager_holder = {}

    def on_initial_stream():
        if interaction_during_initial:
            manager_holder["mgr"].last_user_engagement_time = 225.0

    def on_regen():
        if interaction_during_regen:
            manager_holder["mgr"].last_user_engagement_time = 250.0
            if replacement_sid_during_regen:
                manager_holder["mgr"].current_speech_id = "avatar-sid"

    make_llm = AsyncMock(
        side_effect=[
            _FakeStreamingLlm(initial_text, on_stream=on_initial_stream),
            _FakeRegenLlm(
                "[PASS]" if regen_returns_pass else regenerated_text,
                on_invoke=on_regen,
            ),
        ]
    )
    monkeypatch.setattr(break_reminders, "create_chat_llm_async", make_llm)
    monkeypatch.setattr(
        break_reminders,
        "_record_proactive_chat",
        MagicMock(),
    )

    first_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=2,
        best_similarity=0.92,
        repeated_terms=("喝水休息",),
    )
    regen_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=regen_still_repeats,
        match_count=2 if regen_still_repeats else 0,
        considered_count=2,
        best_similarity=0.91 if regen_still_repeats else 0.1,
    )
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        first_signal,
        regen_signal,
    ]
    monkeypatch.setattr(
        break_reminders,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )

    preempted = MagicMock(return_value=False)
    if preempted_after_initial:
        preempted.side_effect = [False, True]
    state = SimpleNamespace(
        fire=AsyncMock(),
        is_proactive_preempted=preempted,
    )
    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True),
        current_speech_id="break-sid",
        state=state,
        feed_tts_chunk=AsyncMock(
            return_value=not (tts_feed_rejected or tts_feed_failed_locally)
        ),
        finish_proactive_delivery=AsyncMock(return_value=not finish_rejected),
        handle_new_message=AsyncMock(),
        proactive_engagement_observation_started_at=100.0,
        last_user_message_time=None,
        last_user_engagement_time=None,
    )
    if tts_feed_rejected:
        async def reject_after_user_engagement(*_args, **_kwargs):
            mgr.last_user_engagement_time = 101.0
            return False

        mgr.feed_tts_chunk.side_effect = reject_after_user_engagement
    manager_holder["mgr"] = mgr
    config_manager = SimpleNamespace(
        aget_model_api_config=AsyncMock(
            return_value={
                "model": "fake-model",
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "fake-key",
                "provider_type": "openai_compatible",
            }
        )
    )

    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=mgr,
        config_manager=config_manager,
        system_prompt="Generate one concise water-break reminder.",
        channel="work_break",
        lang="en",
    )

    if interaction_during_initial:
        assert corpus.score_unanswered_proactive_draft.call_count == 0
        assert result == break_reminders.BreakReminderDeliveryResult()
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        if preempted_after_initial:
            mgr.handle_new_message.assert_not_awaited()
        else:
            mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    elif interaction_during_regen:
        assert corpus.score_unanswered_proactive_draft.call_count == 1
        assert result == break_reminders.BreakReminderDeliveryResult()
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        if replacement_sid_during_regen:
            mgr.handle_new_message.assert_not_awaited()
        else:
            mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    elif regen_returns_pass:
        assert corpus.score_unanswered_proactive_draft.call_count == 1
        assert result.delivered_text is None
        assert result.proactive_sid is None
        assert result.repeat_suppressed is True
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    elif regen_still_repeats:
        assert corpus.score_unanswered_proactive_draft.call_count == 2
        assert result.delivered_text is None
        assert result.proactive_sid is None
        assert result.repeat_suppressed is True
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    elif tts_feed_rejected:
        assert result == break_reminders.BreakReminderDeliveryResult()
        mgr.feed_tts_chunk.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )
        mgr.finish_proactive_delivery.assert_not_awaited()
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    elif tts_feed_failed_locally:
        assert result.delivered_text == regenerated_text
        assert result.proactive_sid == "break-sid"
        mgr.finish_proactive_delivery.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )
        mgr.handle_new_message.assert_not_awaited()
    elif finish_rejected:
        assert result == break_reminders.BreakReminderDeliveryResult()
        mgr.feed_tts_chunk.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )
        mgr.finish_proactive_delivery.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    else:
        assert corpus.score_unanswered_proactive_draft.call_count == 2
        assert result.delivered_text == regenerated_text
        assert result.proactive_sid == "break-sid"
        assert result.repeat_suppressed is False
        mgr.feed_tts_chunk.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )
        mgr.finish_proactive_delivery.assert_awaited_once_with(
            regenerated_text,
            expected_speech_id="break-sid",
            expected_user_engagement_time=None,
        )


@pytest.mark.asyncio
async def test_break_reminder_tts_failure_restores_message_handling(monkeypatch):
    """A buffered TTS failure follows the existing graceful-abort path."""
    from main_logic.proactive_chat import break_reminders

    monkeypatch.setattr(
        break_reminders,
        "create_chat_llm_async",
        AsyncMock(return_value=_FakeStreamingLlm("记得起来活动一下。")),
    )
    monkeypatch.setattr(
        break_reminders,
        "get_anti_repeat_corpus",
        lambda: None,
    )
    record_proactive = MagicMock()
    monkeypatch.setattr(
        break_reminders,
        "_record_proactive_chat",
        record_proactive,
    )
    state = SimpleNamespace(
        fire=AsyncMock(),
        is_proactive_preempted=MagicMock(return_value=False),
    )
    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True),
        current_speech_id="break-sid",
        state=state,
        feed_tts_chunk=AsyncMock(side_effect=RuntimeError("tts unavailable")),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
    )
    config_manager = SimpleNamespace(
        aget_model_api_config=AsyncMock(
            return_value={
                "model": "fake-model",
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "fake-key",
                "provider_type": "openai_compatible",
            }
        )
    )

    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=mgr,
        config_manager=config_manager,
        system_prompt="Generate one concise movement reminder.",
        channel="work_break",
        lang="en",
    )

    assert result == break_reminders.BreakReminderDeliveryResult()
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    mgr.finish_proactive_delivery.assert_not_awaited()
    record_proactive.assert_not_called()


@pytest.mark.asyncio
async def test_guard_regenerates_then_drops_still_unanswered_repeat(monkeypatch):
    """The third ignored repeat gets one rewrite before a still-repetitive drop."""
    initial_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=8,
        best_similarity=0.72,
        repeated_terms=("屏幕", "按钮", "快点"),
    )
    regen_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=8,
        best_similarity=0.68,
        repeated_terms=("屏幕", "按钮"),
    )
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        initial_signal,
        regen_signal,
    ]
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )

    mgr = SimpleNamespace(
        current_speech_id="sid",
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )
    make_llm_calls = 0

    async def make_llm(**_kwargs):
        nonlocal make_llm_calls
        make_llm_calls += 1
        return _FakeRegenLlm("屏幕上的这个新按钮也很好看，还是快点点一下看看吧。")

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="unanswered-repeat-test",
        response_text="屏幕上这个小猫按钮好好看啊，快点点一下看看吧。",
        full_text="屏幕上这个小猫按钮好好看啊，快点点一下看看吧。",
        source_tag="CHAT",
        active_channels=["vision"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=False,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    assert make_llm_calls == 1
    assert corpus.score_unanswered_proactive_draft.call_count == 2
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    assert output.result is not None
    assert output.result.body["action"] == "pass"
    assert output.result.body["reason_code"] == PROACTIVE_REASON_PASS_DUPLICATE
    assert output.result.body["unanswered_repeat_matches"] == 2
    assert output.result.body["unanswered_repeat_similarity"] == pytest.approx(0.68)


@pytest.mark.asyncio
async def test_unanswered_score_failure_keeps_bm25_guard_active(monkeypatch):
    """A new-signal failure must not disable the established BM25 fallback."""
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = RuntimeError(
        "synthetic unanswered scorer failure"
    )
    corpus.score_draft.side_effect = [
        (100.0, {"legacy-bm25-topic": 100.0}),
        (0.0, {}),
    ]
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )
    make_llm_calls = 0

    async def make_llm(**_kwargs):
        nonlocal make_llm_calls
        make_llm_calls += 1
        return _FakeRegenLlm("这是改写后的全新主动话题。")

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="unanswered-failure-bm25-test",
        response_text="这是触发既有 BM25 防线的主动话题。",
        full_text="这是触发既有 BM25 防线的主动话题。",
        source_tag="CHAT",
        active_channels=[],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=False,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    assert make_llm_calls == 1
    assert corpus.score_unanswered_proactive_draft.call_count == 2
    assert corpus.score_draft.call_count == 2
    mgr.handle_new_message.assert_not_awaited()
    assert output.result is None
    assert output.response_text == "这是改写后的全新主动话题。"


@pytest.mark.asyncio
async def test_regenerated_fresh_music_recomputes_text_exemption(monkeypatch):
    """A rewrite that selects fresh material skips every textual recheck."""
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=8,
            best_similarity=0.8,
            repeated_terms=("旧话题",),
        )
    )
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )
    literal_guard = MagicMock(
        return_value=generation_module.ProactiveSimilarityMatch()
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        literal_guard,
    )

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    async def make_llm(**_kwargs):
        return _FakeRegenLlm("[MUSIC] 这首新歌很适合现在听。")

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-fresh-music-exemption-test",
        response_text="先聊一个会触发长窗口改写的旧话题。",
        full_text="先聊一个会触发长窗口改写的旧话题。",
        source_tag="CHAT",
        active_channels=["music", "vision"],
        selected_music_link={"title": "Fresh Regen Song", "artist": "Neko"},
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    corpus.score_unanswered_proactive_draft.assert_called_once()
    corpus.score_draft.assert_called_once()
    literal_guard.assert_called_once()
    mgr.handle_new_message.assert_not_awaited()
    assert output.result is None
    assert output.source_tag == "MUSIC"
    assert output.is_music_used is True


def _meme_guard_harness(monkeypatch, *, regen_content, duplicate_texts):
    """Wire a fresh-MEME guard run; ``duplicate_texts`` are verbatim-guard hits."""
    decisions = []
    monkeypatch.setattr(
        generation_module,
        "record_anti_repeat_decision",
        lambda _name, decision: decisions.append(decision),
    )
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    monkeypatch.setattr(anti_repeat_module, "get_anti_repeat_corpus", lambda: corpus)

    literal_calls = []

    def _match(_name, message):
        literal_calls.append(message)
        if message.strip() in duplicate_texts:
            return generation_module.ProactiveSimilarityMatch(
                is_duplicate=True,
                best_score=0.95,
                matched_text="快看这个，真的笑死我了！",
                common_fragment=message.strip(),
            )
        return generation_module.ProactiveSimilarityMatch()

    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_verbatim_recent_proactive_chat",
        _match,
    )
    # Fresh memes may reuse a SIMILAR caption; the 0.90 guard must never run.
    similarity_guard = MagicMock(
        return_value=generation_module.ProactiveSimilarityMatch(is_duplicate=True)
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        similarity_guard,
    )

    regen_inputs = []

    class _CapturingRegenLlm(_FakeRegenLlm):
        async def ainvoke(self, messages):
            regen_inputs.append(messages[-1].content)
            return await super().ainvoke(messages)

    async def make_llm(**_kwargs):
        return _CapturingRegenLlm(regen_content)

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        current_speech_id="sid",
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )
    return SimpleNamespace(
        mgr=mgr,
        corpus=corpus,
        decisions=decisions,
        literal_calls=literal_calls,
        similarity_guard=similarity_guard,
        regen_inputs=regen_inputs,
        make_llm=make_llm,
    )


async def _run_fresh_meme_guard(harness, response_text):
    return await _guard_phase2_output(
        mgr=harness.mgr,
        proactive_sid="sid",
        character_name="fresh-meme-literal-regen-test",
        response_text=response_text,
        full_text=response_text,
        source_tag="MEME",
        active_channels=["meme"],
        selected_music_link=None,
        selected_meme_link={"title": "新表情包", "url": "https://example.test/new.png"},
        music_content=None,
        # Random hot-word fallback: empty keyword -> empty material key ->
        # always "fresh", which is exactly the path that bypassed every guard.
        meme_content={"keyword": ""},
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=harness.make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )


@pytest.mark.asyncio
async def test_fresh_meme_literal_repeat_rewrites_instead_of_dropping(monkeypatch):
    """A fresh meme whose caption is a pure repeat is rewritten, not dropped.

    Only the verbatim guard applies: similarity, BM25 and the unanswered window
    stay exempt so templated meme openers are not suppressed the way music
    intros were.
    """
    harness = _meme_guard_harness(
        monkeypatch,
        regen_content="[MEME] 这张图里的猫表情也太像你了吧。",
        duplicate_texts={"快看这个，真的笑死我了！"},
    )

    output = await _run_fresh_meme_guard(harness, "快看这个，真的笑死我了！")

    assert harness.literal_calls == [
        "快看这个，真的笑死我了！",
        "这张图里的猫表情也太像你了吧。",
    ]
    assert len(harness.regen_inputs) == 1
    assert "「快看这个，真的笑死我了！」" in harness.regen_inputs[0]
    harness.corpus.score_draft.assert_not_called()
    harness.corpus.score_unanswered_proactive_draft.assert_not_called()
    harness.similarity_guard.assert_not_called()
    harness.mgr.handle_new_message.assert_not_awaited()
    assert output.result is None
    assert output.source_tag == "MEME"
    assert output.response_text == "这张图里的猫表情也太像你了吧。"
    assert [d.outcome for d in harness.decisions] == ["regen_guard_passed"]
    decision = harness.decisions[0]
    decision.validate()
    assert decision.action == "regenerate"
    assert decision.reasons == ("literal_similarity",)


@pytest.mark.asyncio
async def test_fresh_meme_rewrite_still_literal_repeat_is_dropped(monkeypatch):
    """One rewrite only: a rewrite that still repeats verbatim is dropped."""
    harness = _meme_guard_harness(
        monkeypatch,
        regen_content="[MEME] 快看这个，真的笑死我了。",
        duplicate_texts={"快看这个，真的笑死我了！", "快看这个，真的笑死我了。"},
    )

    output = await _run_fresh_meme_guard(harness, "快看这个，真的笑死我了！")

    assert len(harness.regen_inputs) == 1
    harness.corpus.score_draft.assert_not_called()
    harness.corpus.score_unanswered_proactive_draft.assert_not_called()
    harness.similarity_guard.assert_not_called()
    harness.mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    assert output.result is not None
    assert output.result.body["reason_code"] == PROACTIVE_REASON_PASS_DUPLICATE
    assert [d.outcome for d in harness.decisions] == ["blocked_after_regen_literal"]


@pytest.mark.asyncio
async def test_fresh_meme_without_literal_repeat_keeps_text_exemption(monkeypatch):
    """A non-verbatim caption on fresh material passes with no rewrite or scoring."""
    harness = _meme_guard_harness(
        monkeypatch,
        regen_content="[MEME] unused",
        duplicate_texts=set(),
    )

    output = await _run_fresh_meme_guard(harness, "这只猫的眼神像极了周一早上的你。")

    assert harness.literal_calls == ["这只猫的眼神像极了周一早上的你。"]
    assert harness.regen_inputs == []
    harness.corpus.score_draft.assert_not_called()
    harness.corpus.score_unanswered_proactive_draft.assert_not_called()
    harness.similarity_guard.assert_not_called()
    harness.mgr.handle_new_message.assert_not_awaited()
    assert output.result is None
    assert harness.decisions == []


@pytest.mark.asyncio
async def test_regenerated_music_without_material_keeps_text_rechecks(monkeypatch):
    """A bare MUSIC tag cannot exempt a rewrite that has no selected track."""
    initial_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=8,
        best_similarity=0.8,
        repeated_terms=("旧话题",),
    )
    regenerated_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=8,
        best_similarity=0.75,
        repeated_terms=("旧话题",),
    )
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        initial_signal,
        regenerated_signal,
    ]
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )

    mgr = SimpleNamespace(
        current_speech_id="sid",
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    async def make_llm(**_kwargs):
        return _FakeRegenLlm("[MUSIC] 还是说说这个一直重复的旧话题。")

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-materialless-music-test",
        response_text="先聊一个会触发长窗口改写的旧话题。",
        full_text="先聊一个会触发长窗口改写的旧话题。",
        source_tag="CHAT",
        active_channels=["music"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    assert corpus.score_unanswered_proactive_draft.call_count == 2
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    assert output.result is not None
    assert output.result.body["reason_code"] == PROACTIVE_REASON_PASS_DUPLICATE


@pytest.mark.asyncio
async def test_initial_music_without_material_keeps_text_rechecks(monkeypatch):
    """A bare initial MUSIC tag cannot exempt ordinary chat text."""
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=False,
            match_count=0,
            considered_count=2,
            best_similarity=0.1,
        )
    )
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )
    literal_guard = MagicMock(
        return_value=generation_module.ProactiveSimilarityMatch()
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        literal_guard,
    )
    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )
    make_llm = AsyncMock()

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="initial-materialless-music-test",
        response_text="还是来聊聊这个一直重复的旧话题吧。",
        full_text="还是来聊聊这个一直重复的旧话题吧。",
        source_tag="MUSIC",
        active_channels=["music"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    literal_guard.assert_called_once()
    corpus.score_unanswered_proactive_draft.assert_called_once()
    corpus.score_draft.assert_called_once()
    make_llm.assert_not_awaited()
    mgr.handle_new_message.assert_not_awaited()
    assert output.result is None


@pytest.mark.asyncio
async def test_regenerated_delivery_aborts_when_engagement_cutoff_advances(
    monkeypatch,
):
    """Engagement during the rewrite cancels the now-stale delivery."""
    initial_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=True,
        match_count=2,
        considered_count=8,
        best_similarity=0.8,
        repeated_terms=("旧话题",),
    )
    regenerated_signal = anti_repeat_module.UnansweredProactiveRepeatSignal(
        triggered=False,
        match_count=0,
        considered_count=0,
        best_similarity=0.0,
    )
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        initial_signal,
        regenerated_signal,
    ]
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )

    mgr = SimpleNamespace(
        current_speech_id="sid",
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    async def make_llm(**_kwargs):
        return _FakeRegenLlm(
            "这是改写后的全新主动话题。",
            on_invoke=lambda: setattr(mgr, "last_user_engagement_time", 250.0),
        )

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-silence-refresh-test",
        response_text="这是用户一直没有回应的旧主动话题。",
        full_text="这是用户一直没有回应的旧主动话题。",
        source_tag="CHAT",
        active_channels=[],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=False,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    corpus.score_unanswered_proactive_draft.assert_called_once()
    assert (
        corpus.score_unanswered_proactive_draft.call_args.kwargs["silence_since"]
        == 100.0
    )
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    assert output.result is not None
    assert output.result.body["action"] == "pass"
    assert (
        output.result.body["reason_code"]
        == PROACTIVE_REASON_DELIVERY_PREEMPTED
    )


@pytest.mark.asyncio
async def test_fresh_music_material_skips_unanswered_text_scoring(monkeypatch):
    """Fresh material keeps its established exemption from every text repeat guard."""
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=8,
            best_similarity=0.9,
        )
    )
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )
    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )
    make_llm = AsyncMock()

    output = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="fresh-music-unanswered-repeat-test",
        response_text="这首歌听起来很舒服，快点开来听听吧。",
        full_text="这首歌听起来很舒服，快点开来听听吧。",
        source_tag="MUSIC",
        active_channels=["music"],
        selected_music_link={"title": "Fresh Song", "artist": "Neko"},
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    corpus.score_unanswered_proactive_draft.assert_not_called()
    corpus.score_draft.assert_not_called()
    make_llm.assert_not_awaited()
    mgr.handle_new_message.assert_not_awaited()
    assert output.result is None
    assert output.is_music_used is True


@pytest.mark.asyncio
async def test_mini_game_button_response_records_user_engagement(monkeypatch):
    """An explicit invite button response resets silence evidence without a message."""
    import importlib

    router_module = importlib.import_module(
        "main_routers.system_router.mini_game_invite"
    )
    request_data = {
        "lanlan_name": "button-engagement-test",
        "choice": "later",
        "session_id": "invite-session",
    }
    clock = {"now": 123.0}

    async def _read_after_clock_advance(_request):
        clock["now"] = 173.0
        return request_data

    monkeypatch.setattr(
        router_module,
        "_read_json_object",
        _read_after_clock_advance,
    )
    monkeypatch.setattr(
        router_module,
        "_validate_local_mutation_request",
        lambda *_args, **_kwargs: None,
    )
    # mini_game_invite_respond obtains request_arrival_time inside router_module,
    # so patch the clock on that module.
    patch_module_clock(monkeypatch, router_module, time=lambda: clock["now"])
    config_manager = SimpleNamespace(
        aget_character_data=AsyncMock(
            return_value=(None, "fallback", None, None, None, None, None, None, None)
        )
    )
    monkeypatch.setattr(
        router_module,
        "get_config_manager",
        lambda: config_manager,
    )
    monkeypatch.setitem(
        router_module._mini_game_invite_state,
        "button-engagement-test",
        {"pending_session_id": "invite-session"},
    )
    monkeypatch.setattr(
        router_module,
        "_apply_mini_game_invite_choice",
        MagicMock(return_value={"action": "later"}),
    )
    push_resolved = AsyncMock()
    monkeypatch.setattr(
        router_module,
        "_push_mini_game_invite_resolved",
        push_resolved,
    )
    mgr = SimpleNamespace(note_user_engagement=MagicMock())
    manager_registry = SimpleNamespace(
        get=lambda character_name: (
            mgr if character_name == "button-engagement-test" else None
        )
    )
    monkeypatch.setattr(
        router_module,
        "get_session_manager",
        lambda: manager_registry,
    )

    response = await router_module.mini_game_invite_respond(object())

    assert response.status_code == 200
    mgr.note_user_engagement.assert_called_once_with(at=123.0)
    config_manager.aget_character_data.assert_not_awaited()
    push_resolved.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pending_session_id", "choice_result"),
    [
        ("newer-invite-session", {"action": "later"}),
        ("invite-session", {"action": "ignored", "reason": "no pending invite"}),
    ],
)
async def test_rejected_mini_game_button_response_records_user_engagement(
    monkeypatch,
    pending_session_id,
    choice_result,
):
    """A valid stale or ignored button click still resets silence evidence."""
    import importlib

    router_module = importlib.import_module(
        "main_routers.system_router.mini_game_invite"
    )
    monkeypatch.setattr(
        router_module,
        "_read_json_object",
        AsyncMock(
            return_value={
                "lanlan_name": "button-engagement-test",
                "choice": "later",
                "session_id": "invite-session",
            }
        ),
    )
    monkeypatch.setattr(
        router_module,
        "_validate_local_mutation_request",
        lambda *_args, **_kwargs: None,
    )
    # As above, the clock is read by router_module itself, where mini_game_invite_respond lives.
    patch_module_clock(monkeypatch, router_module, time=lambda: 456.0)
    monkeypatch.setattr(
        router_module,
        "get_config_manager",
        lambda: SimpleNamespace(
            aget_character_data=AsyncMock(
                return_value=(
                    None,
                    "fallback",
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            )
        ),
    )
    monkeypatch.setitem(
        router_module._mini_game_invite_state,
        "button-engagement-test",
        {"pending_session_id": pending_session_id},
    )
    apply_choice = MagicMock(return_value=choice_result)
    monkeypatch.setattr(
        router_module,
        "_apply_mini_game_invite_choice",
        apply_choice,
    )
    mgr = SimpleNamespace(note_user_engagement=MagicMock())
    monkeypatch.setattr(
        router_module,
        "get_session_manager",
        lambda: SimpleNamespace(get=lambda _name: mgr),
    )

    response = await router_module.mini_game_invite_respond(object())

    assert response.status_code == 200
    mgr.note_user_engagement.assert_called_once_with(at=456.0)
    if pending_session_id == "invite-session":
        apply_choice.assert_called_once()
    else:
        apply_choice.assert_not_called()


@pytest.mark.asyncio
async def test_regen_literal_block_records_its_own_reason_and_fragment(monkeypatch):
    """A literal-similarity rejection of the REGENERATED draft must say so.

    The recorder closure carries the initial draft's reasons and signature.
    Reusing them for this outcome attributed a literal block to
    BM25/unanswered-repeat and pointed the per-candidate handling record at the
    initial draft's fragment.
    """
    captured = []
    monkeypatch.setattr(
        generation_module,
        "record_anti_repeat_decision",
        lambda name, decision: captured.append(decision),
    )

    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(triggered=False)
    )
    # Over ANTI_REPEAT_REGEN_THRESHOLD on the initial draft -> take the regen
    # path with reasons == ("bm25",); comfortably under the drop threshold
    # afterwards so the literal guard is what rejects the rewrite.
    corpus.score_draft.side_effect = [(12.0, {"旧话题": 12.0}), (0.0, {})]
    monkeypatch.setattr(
        anti_repeat_module, "get_anti_repeat_corpus", lambda: corpus
    )

    initial = "还是来聊聊这个一直重复的旧话题吧。"
    regenerated = "[CHAT] 换个说法，但其实还是同一个旧梗。"

    def _match(_name, message):
        if message.strip().startswith("还是来聊聊"):
            return generation_module.ProactiveSimilarityMatch()
        return generation_module.ProactiveSimilarityMatch(
            is_duplicate=True,
            best_score=0.97,
            matched_text="以前说过的那句话",
            common_fragment="还是同一个旧梗",
        )

    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        _match,
    )

    regen_llm = MagicMock()
    regen_llm.ainvoke = AsyncMock(
        return_value=SimpleNamespace(content=regenerated)
    )
    regen_llm.__aenter__ = AsyncMock(return_value=regen_llm)
    regen_llm.__aexit__ = AsyncMock(return_value=False)
    make_llm = AsyncMock(return_value=regen_llm)

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        current_speech_id="sid",
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-literal-attribution-test",
        response_text=initial,
        full_text=initial,
        source_tag="CHAT",
        active_channels=["chat"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=make_llm,
        messages=[
            SystemMessage(content="system"),
            HumanMessage(content="begin"),
        ],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    literal = [
        decision
        for decision in captured
        if decision.outcome == "blocked_after_regen_literal"
    ]
    assert len(literal) == 1
    decision = literal[0]
    decision.validate()
    assert "literal_similarity" in decision.reasons
    assert "bm25" in decision.reasons
    # The fragment must come from the REGENERATED draft, not the initial one.
    assert decision.signature is not None
    assert decision.signature.normalized_phrase == "还是同一个旧梗"


@pytest.mark.asyncio
async def test_regen_unanswered_block_records_its_own_reason_and_fragment(monkeypatch):
    """Initial trips BM25, the REWRITE trips unanswered-repeat.

    The recorder closure carries the initial draft's reasons and signature, so
    without an override this outcome was counted as BM25 and pointed at the
    initial fragment rather than the phrase that actually blocked delivery.
    """
    captured = []
    monkeypatch.setattr(
        generation_module,
        "record_anti_repeat_decision",
        lambda name, decision: captured.append(decision),
    )

    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        anti_repeat_module.UnansweredProactiveRepeatSignal(triggered=False),
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=8,
            best_similarity=0.9,
            repeated_terms=("改写后的老梗",),
        ),
    ]
    corpus.score_draft.side_effect = [(12.0, {"旧话题": 12.0}), (0.0, {})]
    monkeypatch.setattr(
        anti_repeat_module, "get_anti_repeat_corpus", lambda: corpus
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        lambda _name, _message: generation_module.ProactiveSimilarityMatch(),
    )

    regen_llm = MagicMock()
    regen_llm.ainvoke = AsyncMock(
        return_value=SimpleNamespace(content="[CHAT] 又提到了改写后的老梗这件事。")
    )
    regen_llm.__aenter__ = AsyncMock(return_value=regen_llm)
    regen_llm.__aexit__ = AsyncMock(return_value=False)

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        current_speech_id="sid",
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-unanswered-attribution-test",
        response_text="还是来聊聊这个一直重复的旧话题吧。",
        full_text="还是来聊聊这个一直重复的旧话题吧。",
        source_tag="CHAT",
        active_channels=["chat"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=AsyncMock(return_value=regen_llm),
        messages=[SystemMessage(content="system"), HumanMessage(content="begin")],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    blocked = [
        decision
        for decision in captured
        if decision.outcome == "blocked_after_regen_unanswered"
    ]
    assert len(blocked) == 1
    decision = blocked[0]
    decision.validate()
    assert "unanswered_repeat" in decision.reasons
    assert "bm25" in decision.reasons
    assert decision.signature is not None
    assert decision.signature.normalized_phrase == "改写后的老梗"


@pytest.mark.asyncio
async def test_break_reminder_regen_block_records_the_rewrite_phrase(monkeypatch):
    """The rewrite tripped the detector on ITS OWN phrase, not the initial one.

    `record_break_repeat_effect` closes over the initial draft's signature, so
    the suppression was attributed to the phrase that triggered the rewrite
    rather than the one that blocked it.
    """
    from main_logic.proactive_chat import break_reminders

    captured = []
    monkeypatch.setattr(
        break_reminders,
        "record_anti_repeat_decision",
        lambda name, decision: captured.append(decision),
    )

    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.side_effect = [
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=2,
            best_similarity=0.92,
            repeated_terms=("记得起来喝水",),
        ),
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=2,
            best_similarity=0.91,
            repeated_terms=("让眼睛放松",),
        ),
    ]
    monkeypatch.setattr(break_reminders, "get_anti_repeat_corpus", lambda: corpus)
    monkeypatch.setattr(break_reminders, "_record_proactive_chat", MagicMock())
    monkeypatch.setattr(
        break_reminders,
        "create_chat_llm_async",
        AsyncMock(
            side_effect=[
                _FakeStreamingLlm("记得起来喝水休息一下。"),
                _FakeRegenLlm("先望望远处，让眼睛放松一会儿吧。"),
            ]
        ),
    )

    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True),
        current_speech_id="break-sid",
        state=SimpleNamespace(
            fire=AsyncMock(), is_proactive_preempted=MagicMock(return_value=False)
        ),
        feed_tts_chunk=AsyncMock(return_value=True),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
        proactive_engagement_observation_started_at=100.0,
        last_user_message_time=None,
        last_user_engagement_time=None,
    )

    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=mgr,
        config_manager=SimpleNamespace(
            aget_model_api_config=AsyncMock(
                return_value={
                    "model": "fake-model",
                    "base_url": "http://127.0.0.1:9/v1",
                    "api_key": "fake-key",
                    "provider_type": "openai_compatible",
                }
            )
        ),
        system_prompt="Generate one concise water-break reminder.",
        channel="work_break",
        lang="zh",
    )

    assert result.repeat_suppressed is True
    suppressed = [
        decision
        for decision in captured
        if decision.outcome == "break_reminder_suppressed"
    ]
    assert len(suppressed) == 1
    decision = suppressed[0]
    decision.validate()
    assert decision.signature is not None
    # The REWRITE's phrase, not the initial draft's.
    assert decision.signature.normalized_phrase == "让眼睛放松"


@pytest.mark.asyncio
async def test_regen_bm25_block_records_its_own_reason_and_fragment(monkeypatch):
    """The rewrite was blocked by scoring the REWRITE, so say so.

    This branch was the one my earlier sweep missed: it counted the three
    `record_anti_repeat_decision` call sites instead of the seven outcome
    branches routed through the two recorder closures.
    """
    captured = []
    monkeypatch.setattr(
        generation_module,
        "record_anti_repeat_decision",
        lambda name, decision: captured.append(decision),
    )

    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    # Enter the rewrite via unanswered-repeat only, so `repeat_reasons` is
    # ("unanswered_repeat",) and a leaked initial attribution is unmistakable.
    corpus.score_unanswered_proactive_draft.side_effect = [
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=True,
            match_count=2,
            considered_count=8,
            best_similarity=0.9,
            repeated_terms=("初稿的老梗",),
        ),
        anti_repeat_module.UnansweredProactiveRepeatSignal(triggered=False),
    ]
    corpus.score_draft.side_effect = [(0.0, {}), (20.0, {"改写后的新梗": 20.0})]
    monkeypatch.setattr(
        anti_repeat_module, "get_anti_repeat_corpus", lambda: corpus
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        lambda _name, _message: generation_module.ProactiveSimilarityMatch(),
    )

    regen_llm = MagicMock()
    regen_llm.ainvoke = AsyncMock(
        return_value=SimpleNamespace(content="[CHAT] 又说起改写后的新梗这件事。")
    )
    regen_llm.__aenter__ = AsyncMock(return_value=regen_llm)
    regen_llm.__aexit__ = AsyncMock(return_value=False)

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        current_speech_id="sid",
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-bm25-attribution-test",
        response_text="还是来聊聊初稿的老梗吧。",
        full_text="还是来聊聊初稿的老梗吧。",
        source_tag="CHAT",
        active_channels=["chat"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=AsyncMock(return_value=regen_llm),
        messages=[SystemMessage(content="system"), HumanMessage(content="begin")],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    blocked = [
        decision
        for decision in captured
        if decision.outcome == "blocked_after_regen_bm25"
    ]
    assert len(blocked) == 1
    decision = blocked[0]
    decision.validate()
    assert "bm25" in decision.reasons
    assert decision.signature is not None
    # The REWRITE's phrase, not the initial draft's.
    assert decision.signature.normalized_phrase == "改写后的新梗"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regen_reply", "expected_text", "expected_reason"),
    [
        ("[CHAT]\n屏幕观察：换个话题聊聊呀", "换个话题聊聊呀", None),
        ("[CHAT]\n[Screen]\n换个话题聊聊呀", "换个话题聊聊呀", None),
        ("[CHAT][Screen][PASS]换个话题聊聊呀", None, "PASS_DUPLICATE"),
        ("[CHAT]\n[Screen]\n", None, "PASS_DUPLICATE"),
        ('[CHAT]{"source":"[PASS]","text":"Let\'s chat."}', None, "PASS_DUPLICATE"),
        ('[CHAT]{"text":"a\\uff5cb\\uff5cc"}', None, "PASS_DUPLICATE"),
        ("[CHAT]recall_memory(query='x')", None, "PASS_DUPLICATE"),
    ],
)
async def test_guard_phase2_bm25_regen_strips_screen_tag_leaks(
    monkeypatch,
    regen_reply,
    expected_text,
    expected_reason,
):
    """F0169: BM25/repeat regen path in _guard_phase2_output must strip screen tag leaks."""
    monkeypatch.setattr(
        generation_module,
        "record_anti_repeat_decision",
        lambda *_a, **_kw: None,
    )

    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(triggered=False)
    )
    corpus.score_draft.side_effect = [(25.0, {"老梗": 25.0}), (0.0, {})]
    monkeypatch.setattr(
        anti_repeat_module, "get_anti_repeat_corpus", lambda: corpus
    )
    monkeypatch.setattr(
        "main_logic.proactive_chat.generation._find_similar_recent_proactive_chat",
        lambda _name, _message: generation_module.ProactiveSimilarityMatch(),
    )

    regen_llm = MagicMock()
    regen_llm.ainvoke = AsyncMock(
        return_value=SimpleNamespace(content=regen_reply)
    )
    regen_llm.__aenter__ = AsyncMock(return_value=regen_llm)
    regen_llm.__aexit__ = AsyncMock(return_value=False)

    mgr = SimpleNamespace(
        state=_NeverPreemptedState(),
        current_speech_id="sid",
        last_user_message_time=None,
        last_user_engagement_time=None,
        proactive_engagement_observation_started_at=100.0,
        handle_new_message=AsyncMock(),
    )

    outcome = await _guard_phase2_output(
        mgr=mgr,
        proactive_sid="sid",
        character_name="regen-screen-leak-test",
        response_text="又是老梗的初稿。",
        full_text="又是老梗的初稿。",
        source_tag="CHAT",
        active_channels=["chat"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        expects_source_tag=True,
        make_llm=AsyncMock(return_value=regen_llm),
        messages=[SystemMessage(content="system"), HumanMessage(content="begin")],
        human_text="begin",
        screenshot_b64=None,
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        proactive_lang="zh",
        master_name="博士",
    )

    if expected_text is not None:
        assert outcome.result is None
        assert outcome.response_text == expected_text
        assert outcome.source_tag == "CHAT"
    else:
        assert outcome.result is not None
        assert outcome.result.body.get("reason_code") == expected_reason
