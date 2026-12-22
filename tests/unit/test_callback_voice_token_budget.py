"""A batch of notices too long for one voice inject is told over several.

Voice used to split a batch by its images only. The renderer then cut the text to
its cap while the inject still acknowledged every notice, so what was cut was
never told. Only the notices that fit may go out now. The rest stay queued and
follow once she has been heard to the end.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS
from main_logic.core import callback_delivery, proactive
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, DELIVERY_RETRACTED_KEY
from tests.unit.test_callback_text_token_budget import _cue, _queue, _text, _wakes
from tests.unit.test_hot_swap_cancellation import (
    _extra_entry, _FakeSession, _make_swap_manager, _run_swap_as_final_swap_task,
)
from tests.unit.test_proactive_sm_integration import _make_mgr, _make_voice_sess
from utils.tokenize import count_tokens

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def clock(monkeypatch):
    """Drives what the playback gate and the tail compare."""
    now = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: 10.0 ** 9, monotonic=lambda: now.value))
    monkeypatch.setattr(proactive, "_VOICE_PROACTIVE_ACK_GRACE_S", 0.0)
    return now


def _manager(session):
    manager = _make_mgr(session)
    manager.proactive_manager.min_gap_s = 2.0
    manager._schedule_proactive_retry = MagicMock()
    manager._voice_playback_started_ts = 0.0
    return manager


def _tail(manager):
    return proactive.ProactiveDeliveryCoordinator.for_manager(manager).callbacks


def _told(session, cues) -> list[list[int]]:
    return [[i for i, cue in enumerate(cues) if cue["summary"] in prompt] for prompt in session.injected]


def _acked(cues) -> list[bool]:
    return [cue[DELIVERY_ACK_FUTURE_KEY].done() for cue in cues]


def _speak(manager, clock) -> None:
    """She is heard from start to end."""
    clock.value += 1
    manager.on_voice_playback_signal(playing=True)
    clock.value += 5
    manager._voice_playback_active = False


async def test_every_notice_of_a_long_batch_is_told_once(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    await asyncio.sleep(0.01)
    assert _told(session, cues) == [[0, 1, 2]]
    assert _acked(cues) == [True, True, True, False]
    assert manager.pending_agent_callbacks == [cues[3]]
    assert [extra["summary"] for extra in manager.pending_extra_replies] == [cues[3]["summary"]]

    _speak(manager, clock)
    assert await manager.trigger_agent_callbacks() is True
    await asyncio.sleep(0.01)
    assert _told(session, cues) == [[0, 1, 2], [3]]
    assert all(cue[DELIVERY_ACK_FUTURE_KEY].result() is True for cue in cues)
    assert manager.pending_agent_callbacks == manager.pending_extra_replies == []
    assert _tail(manager)._voice_tail is None and _tail(manager)._voice_tail_timer is None


async def test_a_batch_that_fits_goes_out_at_once_and_arms_nothing(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(3)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2]]
    assert _tail(manager)._voice_tail is None and _tail(manager)._voice_tail_timer is None


async def test_only_the_pictures_of_what_fits_are_sent(clock):
    session = _make_voice_sess()
    session.stream_image = AsyncMock(return_value=SimpleNamespace(accepted=True, mode="native"))
    manager = _manager(session)
    cues = [_cue(str(i), media_images=[f"IMG{i}"]) for i in range(4)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    assert [call.args[0] for call in session.stream_image.await_args_list] == ["IMG0", "IMG1", "IMG2"]
    assert manager.pending_agent_callbacks == [cues[3]]
    assert cues[3]["media_images"] == ["IMG3"]


async def test_a_notice_over_the_budget_alone_goes_out_cut_and_only_once(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue("big", output_hint=_text("hint", 4000)), _cue("next", 50)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    assert count_tokens(session.injected[0]) == AGENT_CALLBACK_TOTAL_MAX_TOKENS
    _speak(manager, clock)
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0], [1]]
    assert manager.pending_agent_callbacks == []


async def test_the_rest_does_not_talk_over_the_part_before_it(clock):
    """A separate TTS can start after response.done, when nothing looks busy yet."""
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    timer = _tail(manager)._voice_tail_timer

    # response.done, the audio is not playing yet.
    clock.value += 1
    assert await manager.trigger_agent_callbacks() is False
    # Playing.
    manager.on_voice_playback_signal(playing=True)
    assert await manager.trigger_agent_callbacks() is False
    # Just finished: leave the usual pause.
    clock.value += 5
    manager._voice_playback_active = False
    manager.proactive_manager.gap_remaining_s = 1.5
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == [[0, 1, 2]]
    # However many events found her busy, a single timer looks again.
    assert _tail(manager)._voice_tail_timer is timer and not timer.cancelled()
    manager._schedule_proactive_retry.assert_not_called()

    manager.proactive_manager.gap_remaining_s = 0.0
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_the_rest_still_comes_when_the_first_part_is_never_heard(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    assert await manager.trigger_agent_callbacks() is False
    clock.value += callback_delivery._VOICE_TAIL_AUDIO_WAIT_S - 0.1
    assert await manager.trigger_agent_callbacks() is False
    clock.value += 0.2
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_the_wait_for_audio_starts_when_a_slow_reply_is_complete(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    session._is_responding = True
    clock.value += callback_delivery._VOICE_TAIL_AUDIO_WAIT_S * 2
    assert await manager.trigger_agent_callbacks() is False
    # It completes between two looks at the queue. None of that time counts.
    clock.value += 1.9
    session._is_responding = False
    assert await manager.trigger_agent_callbacks() is False
    clock.value += callback_delivery._VOICE_TAIL_AUDIO_WAIT_S - 0.1
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == [[0, 1, 2]]
    clock.value += 0.2
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_the_rest_comes_by_itself_without_another_event(monkeypatch):
    monkeypatch.setattr(callback_delivery, "_VOICE_TAIL_AUDIO_WAIT_S", 0.0)
    session = _make_voice_sess()
    manager = _manager(session)
    manager.proactive_manager.min_gap_s = 0.0
    manager._fire_task = asyncio.create_task
    cues = [_cue(str(i)) for i in range(7)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    session._is_responding = True
    await asyncio.sleep(0.7)
    assert _told(session, cues) == [[0, 1, 2]]
    session._is_responding = False
    for _ in range(40):
        if len(session.injected) == 3:
            break
        await asyncio.sleep(0.05)
    assert _told(session, cues) == [[0, 1, 2], [3, 4, 5], [6]]
    assert _tail(manager)._voice_tail_timer is None


async def test_a_rejected_part_goes_back_before_the_rest_and_waits_for_no_audio(clock):
    session = _make_voice_sess()
    reject = []

    async def inject(text, *, on_rejected=None, **_kwargs):
        session.injected.append(text)
        reject.append(on_rejected)

    session.inject_text_and_request_response = inject
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    assert manager.pending_agent_callbacks == [cues[3]]

    reject[0]("response_already_active")
    await asyncio.sleep(0.01)
    assert manager.pending_agent_callbacks == cues
    assert _acked(cues) == [False] * 4
    manager._schedule_proactive_retry.assert_called_once_with(2.0)
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [0, 1, 2]]


@pytest.mark.parametrize("failed_before", [False, True])
async def test_a_rejected_last_part_goes_back_before_a_newer_notice(clock, failed_before):
    """Nothing is split off any more by then, so the part itself has to be remembered."""
    session = _make_voice_sess()
    reject = []

    async def inject(text, *, on_rejected=None, **_kwargs):
        session.injected.append(text)
        reject.append(on_rejected)

    async def fail(*_args, **_kwargs):
        raise RuntimeError("send failed")

    session.inject_text_and_request_response = inject
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    await asyncio.sleep(0.01)
    _speak(manager, clock)
    if failed_before:
        session.inject_text_and_request_response = fail
        assert await manager.trigger_agent_callbacks() is False
        session.inject_text_and_request_response = inject
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]

    newer = _cue("newer", 50)
    _queue(manager, [newer])
    reject[1]("response_already_active")
    assert manager.pending_agent_callbacks == [cues[3], newer]
    # A hot swap reads the mirrors in this order.
    assert [extra["summary"] for extra in manager.pending_extra_replies] == [cues[3]["summary"], newer["summary"]]


@pytest.mark.parametrize("closed", ["before the send fails", "after the send failed"])
async def test_closing_the_session_ends_the_retry_of_the_last_part(clock, closed):
    session = _make_voice_sess()
    manager = _manager(session)
    manager.proactive_manager.drain_pending.return_value = []
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    _speak(manager, clock)

    def close():
        manager.session = None
        manager._reset_proactive_gate()

    async def fail(*_args, **_kwargs):
        if closed == "before the send fails":
            close()
        raise RuntimeError("send failed")

    session.inject_text_and_request_response = fail
    assert await manager.trigger_agent_callbacks() is False
    if closed == "before the send fails":
        manager._schedule_proactive_retry.assert_not_called()
    else:
        assert _wakes(manager) is True
        close()
    assert _wakes(manager) is False
    assert manager.pending_agent_callbacks == cues[3:]


async def test_other_notices_do_not_wait_for_a_rest_that_was_withdrawn(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    cues[3][DELIVERY_RETRACTED_KEY] = True
    newer = _cue("newer", 50)
    _queue(manager, [newer])

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, [newer]) == [[], [0]]
    assert _tail(manager)._voice_tail_timer is None


async def test_the_rest_is_woken_when_the_first_part_is_withdrawn_meanwhile(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]

    async def withdraw(*_args, **_kwargs):
        for cue in cues[:3]:
            cue[DELIVERY_RETRACTED_KEY] = True
        return True

    manager._stream_cb_media = withdraw
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is False
    assert session.injected == []
    assert manager.pending_agent_callbacks == [cues[3]]
    manager._schedule_proactive_retry.assert_called_once_with(2.0)


async def test_the_rest_prepares_no_new_session(clock):
    """It goes out on this one, and so do newer notices, which must not overtake it."""
    session = _make_voice_sess()
    manager = _manager(session)
    manager.is_hot_swap_imminent = manager.is_preparing_new_session = False
    manager._session_turn_count = 0
    manager.summary_triggered_time = manager.pending_session_warmed_up_event = None
    manager._trigger_immediate_preparation_for_extra = AsyncMock()
    cues = [_cue(str(i)) for i in range(5)]
    _queue(manager, cues[:4])
    assert await manager.trigger_agent_callbacks() is True

    await manager._finalize_turn_after_emit()
    manager._trigger_immediate_preparation_for_extra.assert_not_awaited()
    _queue(manager, cues[4:])
    await manager._finalize_turn_after_emit()
    manager._trigger_immediate_preparation_for_extra.assert_not_awaited()

    _speak(manager, clock)
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3, 4]]

    # Any notice left at the end of an ordinary turn still prepares one.
    _queue(manager, [_cue("later")])
    await manager._finalize_turn_after_emit()
    manager._trigger_immediate_preparation_for_extra.assert_awaited_once_with()


@pytest.mark.parametrize("newer", [False, True])
@pytest.mark.parametrize("closed", ["during the inject", "after it"])
async def test_closing_the_session_opens_none_for_the_rest(clock, closed, newer):
    """The inject may still return normally once the session is gone."""
    session = _make_voice_sess()
    manager = _manager(session)
    manager.proactive_manager.drain_pending.return_value = []
    manager.proactive_manager.min_gap_s = 0.0
    del manager._schedule_proactive_retry
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    inject = session.inject_text_and_request_response

    def close():
        manager.session = None
        manager._reset_proactive_gate()

    async def closing(*args, **kwargs):
        await inject(*args, **kwargs)
        close()

    if closed == "during the inject":
        session.inject_text_and_request_response = closing
    assert await manager.trigger_agent_callbacks() is True
    if closed == "after it":
        close()
        assert _tail(manager)._voice_tail is None
    if newer:
        cues.append(_cue("newer", 50))
        _queue(manager, cues[4:])

    fired = []
    manager._fire_task = lambda task: (fired.append(task), task.close())
    await asyncio.sleep(0.6)
    assert bool(fired) is newer
    assert manager.pending_agent_callbacks == cues[3:]


async def test_a_session_swap_leaves_the_rest_to_the_queue():
    """The swap speaks right after response.done, over what she is still saying."""
    old, new = _FakeSession("old"), _FakeSession("pending")
    manager = _make_swap_manager()
    manager.session, manager.pending_session, manager.is_hot_swap_imminent = old, new, True
    older, rest, newer = (
        _extra_entry("older", "an older notice"), _extra_entry("rest", "the rest of a batch"),
        _extra_entry("newer", "a newer notice"),
    )
    manager.pending_extra_replies = [older, rest, newer]
    manager.proactive_manager = SimpleNamespace(min_gap_s=60.0)
    _tail(manager).defer_voice_tail([rest], 0.0)

    await _run_swap_as_final_swap_task(manager)
    assert manager.session is new
    primed = "".join(text for text, _skipped in new.prime_calls)
    assert "an older notice" in primed
    # A newer one must not overtake it.
    assert "the rest of a batch" not in primed and "a newer notice" not in primed
    assert manager.pending_extra_replies == [rest, newer]
    _tail(manager).forget_voice_tail()


async def test_the_rest_may_use_a_new_session_once_this_one_fails_to_take_it(clock):
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    mirror = manager.pending_extra_replies[0]
    assert _tail(manager).is_voice_tail(mirror)

    _speak(manager, clock)
    session.inject_text_and_request_response = AsyncMock(side_effect=ConnectionError)
    assert await manager.trigger_agent_callbacks() is False
    assert manager.pending_agent_callbacks == [cues[3]] and manager.pending_extra_replies == [mirror]
    assert not _tail(manager).is_voice_tail(mirror)
    manager._schedule_proactive_retry.assert_called_once_with(2.0)


async def test_a_duplex_session_keeps_the_whole_batch_for_one_that_can_say_it(clock):
    """Gemini Duplex takes no proactive text, so nothing may count as told or be retried here."""
    session = _make_voice_sess()
    session._is_gemini_duplex = True
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is False
    await asyncio.sleep(0.01)
    assert session.injected == []
    assert _acked(cues) == [False] * 4
    assert manager.pending_agent_callbacks == cues
    assert len(manager.pending_extra_replies) == 4
    assert _tail(manager)._voice_tail_timer is None

    manager.session = capable = _make_voice_sess()
    assert await manager.trigger_agent_callbacks() is True
    assert _told(capable, cues) == [[0, 1, 2]]
    _tail(manager).forget_voice_tail()


@pytest.mark.parametrize("ends", ["done", "never"])
@pytest.mark.parametrize("heard", [False, True])
async def test_the_rest_waits_while_tts_still_owes_audio(clock, heard, ends):
    """The first chunk can take longer than the usual wait, and playback can pause between chunks."""
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    generating = True
    manager._is_tts_generating = lambda: generating
    if heard:
        _speak(manager, clock)

    assert await manager.trigger_agent_callbacks() is False
    clock.value += callback_delivery._VOICE_TAIL_AUDIO_WAIT_S * 2
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == [[0, 1, 2]]
    if ends == "done":
        generating = False
    else:
        # A worker that broke never reports the end. The rest must not wait for good.
        clock.value += manager._VOICE_PLAYBACK_STALE_S
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_a_failed_first_part_is_retried_after_the_session_closed(clock):
    """Its notices are ordinary ones, and those are retried as before."""
    session = _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)

    async def fail(*_args, **_kwargs):
        manager.session = None
        raise RuntimeError("send failed")

    session.inject_text_and_request_response = fail
    assert await manager.trigger_agent_callbacks() is False
    assert manager.pending_agent_callbacks == cues
    manager._schedule_proactive_retry.assert_called_once_with(2.0)


async def test_a_successor_does_not_wait_for_audio_of_the_session_before_it(clock):
    session, successor = _make_voice_sess(), _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    inject = session.inject_text_and_request_response

    async def swapped_meanwhile(*args, **kwargs):
        await inject(*args, **kwargs)
        manager.session = successor

    session.inject_text_and_request_response = swapped_meanwhile
    assert await manager.trigger_agent_callbacks() is True
    assert manager.pending_agent_callbacks == cues[3:]
    # Nothing else is sure to look at the queue again.
    manager._schedule_proactive_retry.assert_called_once_with(2.0)
    assert await manager.trigger_agent_callbacks() is True
    assert _told(successor, cues) == [[3]]


async def test_the_rest_still_waits_for_her_voice_after_a_swap_between_turns(clock):
    """A swap follows response.done and stops no audio: TTS may still owe all of that reply."""
    session, successor = _make_voice_sess(), _make_voice_sess()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    manager.session = successor
    clock.value += 5
    assert await manager.trigger_agent_callbacks() is False
    _speak(manager, clock)
    assert await manager.trigger_agent_callbacks() is True
    assert _told(successor, cues) == [[3]]
