"""A batch of notices too long for one proactive text turn is told over several.

The renderer caps the whole instruction. Handing it more than fits used to cut
the tail off while the delivery still acknowledged every notice, so what was cut
was never told. Only the notices that fit may go out now. The rest stay queued,
unacknowledged, and follow once she has finished speaking.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS
from main_logic.core import proactive
from main_logic.core.callback_render import _build_callback_instruction, split_callbacks_by_instruction_budget
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, DELIVERY_RETRACTED_KEY, ProactiveDeliveryManager
from tests.unit.test_proactive_sm_integration import _FakeOmniOffline, _make_mgr
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

_LANGS = ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"]


class _Session(_FakeOmniOffline):
    """Records each prompt. ``during`` runs while the reply is being spoken."""

    during = None

    async def prompt_ephemeral(self, instruction, *, on_committed=None, on_committed_text=None, **_kwargs):
        if self.during is not None:
            self.during()
        return await super().prompt_ephemeral(
            instruction, on_committed=on_committed, on_committed_text=on_committed_text,
        )


def _text(name: str, tokens: int) -> str:
    """A notice of about ``tokens`` tokens whose last word shows it arrived whole."""
    return "river " * (tokens - 8) + f"END-{name}"


def _cue(name: str, tokens: int = 930, *, speech_only: bool = False, **fields) -> dict:
    text = _text(name, tokens)
    return {
        "origin": "event", "status": "completed", "summary": text, "detail": text,
        "source_kind": "plugin", "source_name": "demo", "delivery_mode": "proactive",
        "plugin_push": True, "drop_tool_calls": speech_only, **fields,
    }


def _queue(manager, cues) -> None:
    for cue in cues:
        cue[DELIVERY_ACK_FUTURE_KEY] = asyncio.get_running_loop().create_future()
        manager.enqueue_agent_callback(cue)


def _told(session, cues) -> list[list[int]]:
    """For each prompt, the notices that reached it whole."""
    return [
        [i for i, cue in enumerate(cues) if cue["summary"] in prompt]
        for prompt in session.called_with
    ]


def _manager(session, *, lang: str = "en"):
    manager = _make_mgr(session=session)
    manager.user_language = lang
    manager.proactive_manager.min_gap_s = 2.0
    manager._schedule_proactive_retry = MagicMock()
    return manager


def _wakes(manager) -> bool:
    """Whether a retry timer that fires now looks at the queue."""
    fired = []
    manager._fire_task = lambda task: (fired.append(task), task.close())
    proactive.ProactiveDeliveryCoordinator.for_manager(manager).callbacks.wake()
    return bool(fired)


@pytest.mark.parametrize("speech_only", [False, True])
async def test_every_notice_of_a_long_batch_is_told_once(speech_only):
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i), speech_only=speech_only) for i in range(4)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2]]
    assert [cue[DELIVERY_ACK_FUTURE_KEY].done() for cue in cues] == [True, True, True, False]
    assert manager.pending_agent_callbacks == [cues[3]]
    assert [extra["summary"] for extra in manager.pending_extra_replies] == [cues[3]["summary"]]
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]
    assert all(cue[DELIVERY_ACK_FUTURE_KEY].result() is True for cue in cues)
    assert manager.pending_agent_callbacks == manager.pending_extra_replies == []
    manager._schedule_proactive_retry.assert_called_once()


@pytest.mark.parametrize("lang", _LANGS)
@pytest.mark.parametrize("scope", ["open", "speech_only"])
def test_the_split_counts_everything_around_the_notices(lang, scope):
    """Header, guidance and closing line all take room: probe each size around the cap."""
    def render(batch, truncate=True):
        return _build_callback_instruction(
            batch, lang=lang, character_name="Yui", master_name="Alex", tool_scope=scope, truncate=truncate,
        )

    sizes = set()
    for last in range(800, 1000, 10):
        cues = [_cue(str(i), last if i == 2 else 990) for i in range(3)]
        taken, rest = split_callbacks_by_instruction_budget(cues, render)
        assert taken + rest == cues
        prompt = render(taken)
        assert all(cue["summary"] in prompt for cue in taken)
        assert count_tokens(prompt) <= AGENT_CALLBACK_TOTAL_MAX_TOKENS
        # No more turns than needed: the next notice really would not fit.
        assert not rest or render(cues) != render(cues, truncate=False)
        sizes.add(len(taken))
    assert sizes == {2, 3}, "the probe has to cross the cap"


async def test_a_notice_over_the_budget_alone_goes_out_cut_and_only_once():
    session = _Session()
    manager = _manager(session)
    cues = [_cue("big", output_hint=_text("hint", 4000)), _cue("next", 50)]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0]]
    assert count_tokens(session.called_with[0]) == AGENT_CALLBACK_TOTAL_MAX_TOKENS
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0], [1]]
    assert manager.pending_agent_callbacks == []


async def test_the_rest_comes_before_notices_that_arrived_meanwhile():
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(5)]
    _queue(manager, cues[:4])

    def arrive():
        session.during = None
        _queue(manager, cues[4:])

    session.during = arrive
    assert await manager.trigger_agent_callbacks() is True
    assert manager.pending_agent_callbacks == cues[3:]


async def test_a_failed_turn_keeps_the_whole_batch_in_order_without_retrying_by_itself():
    """Otherwise a provider that is down gets the same request every few seconds."""
    session = _Session(delivered=False)
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(5)]
    _queue(manager, cues[:4])
    session.during = lambda: _queue(manager, cues[4:])

    assert await manager.trigger_agent_callbacks() is False
    assert manager.pending_agent_callbacks == cues
    manager._schedule_proactive_retry.assert_not_called()


@pytest.mark.parametrize("busy", ["speaking", "turn taken"])
async def test_the_rest_waits_for_its_turn_and_still_comes(busy):
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    manager._schedule_proactive_retry.reset_mock()

    if busy == "speaking":
        manager.on_voice_playback_signal(playing=True)
    else:
        session._is_responding = True
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == [[0, 1, 2]]
    # Nothing else is sure to wake it again.
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    manager._voice_playback_active = session._is_responding = False
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_a_batch_the_user_cut_off_before_the_prompt_is_woken_again():
    """The user's turn may end without a reply, and nothing else looks at the queue."""
    session = _Session()
    manager = _manager(session)
    manager.topic_hook_delivery_allowed = lambda: True
    manager.send_topic_hint = AsyncMock(return_value=True)

    async def take_over(**_kwargs):
        manager.current_speech_id = "user"

    manager.send_cancel_topic_hint = AsyncMock(side_effect=take_over)
    cues = [_cue(str(i)) for i in range(3)] + [_cue("topic", channel="topic_hook", source_kind="topic")]
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is False
    assert session.called_with == []
    assert manager.pending_agent_callbacks == cues
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    # Still the user's turn when it fires: it has to be armed once more.
    session._is_responding = True
    assert await manager.trigger_agent_callbacks() is False
    assert manager._schedule_proactive_retry.call_count == 2


async def test_a_leftover_wake_up_does_not_shorten_the_pause_between_parts():
    session = _Session()
    manager = _manager(session)
    pacing = ProactiveDeliveryManager(deliver=AsyncMock(), min_gap_s=2.0)
    pacing._now = lambda: now
    pacing._schedule_pump = MagicMock()
    manager.proactive_manager = pacing
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    now = 100.0
    assert await manager.trigger_agent_callbacks() is True
    pacing.on_playback_end()
    manager._schedule_proactive_retry.reset_mock()

    now = 101.5
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == [[0, 1, 2]]
    manager._schedule_proactive_retry.assert_called_once_with(0.5)
    now = 102.0
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_a_parked_topic_hook_is_not_left_for_a_voice_session():
    """Voice may start while the first part is spoken. The topic pool then retries it later."""
    session = _Session()
    manager = _manager(session)
    allowed = True
    manager.topic_hook_delivery_allowed = lambda: allowed
    manager.send_topic_hint = AsyncMock(return_value=True)
    manager.send_cancel_topic_hint = AsyncMock()
    topic = _cue("topic", channel="topic_hook", source_kind="topic")
    cues = [_cue(str(i)) for i in range(3)] + [topic, _cue("last", 50)]
    _queue(manager, cues)

    def voice_starts():
        nonlocal allowed
        allowed = False

    session.during = voice_starts
    assert await manager.trigger_agent_callbacks() is True
    assert topic[DELIVERY_ACK_FUTURE_KEY].result() is False
    manager._purge_undeliverable_callbacks()
    assert manager.pending_agent_callbacks == cues[4:]


@pytest.mark.parametrize("blocked_by", ["takeover", "silence"])
async def test_a_batch_held_back_after_the_split_stays_ahead_of_newer_notices(blocked_by):
    session = _Session()
    manager = _manager(session)
    manager.topic_hook_delivery_allowed = lambda: True
    manager.send_topic_hint = AsyncMock(return_value=True)
    cues = [_cue(str(i)) for i in range(3)] + [_cue("topic", channel="topic_hook", source_kind="topic")]
    newer = _cue("newer", 50)

    async def block(**_kwargs):
        _queue(manager, [newer])
        if blocked_by == "takeover":
            manager._takeover_active = True
        else:
            manager.is_goodbye_silent = lambda: True

    manager.send_cancel_topic_hint = AsyncMock(side_effect=block)
    _queue(manager, cues)

    assert await manager.trigger_agent_callbacks() is False
    assert session.called_with == []
    assert manager.pending_agent_callbacks == [*cues, newer]


@pytest.mark.parametrize("moment", ["before the claim", "during the hint", "during the reply", "provider failure"])
async def test_the_last_part_is_woken_again_only_when_the_user_cut_it_off(moment):
    """By then nothing is split off any more, so the part itself has to be remembered."""
    session = _Session()
    manager = _manager(session)
    manager.topic_hook_delivery_allowed = lambda: True
    manager.send_topic_hint = AsyncMock(return_value=True)
    manager.send_cancel_topic_hint = AsyncMock()
    cues = [_cue(str(i)) for i in range(3)] + [_cue("topic", channel="topic_hook", source_kind="topic")]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    assert manager.pending_agent_callbacks == cues[3:]
    manager._schedule_proactive_retry.reset_mock()

    preempt = manager.state.mark_user_input_preempt
    session._delivered = False
    newer = _cue("newer", 50)
    _queue(manager, [newer])
    if moment == "before the claim":
        manager._retract_unavailable_topic_hook_snapshots = lambda _cues: preempt()
    elif moment == "during the hint":
        manager.send_topic_hint.side_effect = lambda **_kwargs: preempt() or True
    elif moment == "during the reply":
        session.during = preempt
    assert await manager.trigger_agent_callbacks() is False
    assert manager.pending_agent_callbacks == [*cues[3:], newer]
    assert manager._schedule_proactive_retry.call_count == (0 if moment == "provider failure" else 1)


async def test_a_topic_hook_held_back_as_voice_starts_goes_back_to_its_pool():
    session = _Session()
    manager = _manager(session)
    allowed = True
    manager.topic_hook_delivery_allowed = lambda: allowed
    manager.send_topic_hint = AsyncMock(return_value=True)
    topic = _cue("topic", channel="topic_hook", source_kind="topic")
    cues = [_cue(str(i)) for i in range(3)] + [topic]

    async def voice_starts(**_kwargs):
        nonlocal allowed
        allowed = False
        manager._takeover_active = True

    manager.send_cancel_topic_hint = AsyncMock(side_effect=voice_starts)
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is False
    assert topic[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert manager.pending_agent_callbacks == cues[:3]


async def test_the_last_part_stays_ahead_of_a_notice_that_arrives_while_it_fails():
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    newer = _cue("newer", 50)
    session._delivered = False
    session.during = lambda: _queue(manager, [newer])
    assert await manager.trigger_agent_callbacks() is False
    assert manager.pending_agent_callbacks == [cues[3], newer]


@pytest.mark.parametrize("audio_done", [True, False])
async def test_the_rest_waits_for_the_audio_tts_still_owes(monkeypatch, audio_done):
    """Her text is over and nothing plays yet, but a new speech id would drop the audio on its way."""
    now = 1000.0
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: 10.0 ** 9, monotonic=lambda: now))
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    manager._schedule_proactive_retry.reset_mock()

    speech_id = manager.current_speech_id
    _owe_audio(manager)
    now += 30
    assert await manager.trigger_agent_callbacks() is False
    assert manager.current_speech_id == speech_id
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    if audio_done:
        manager._tts_audio_done_speech_id = speech_id
    else:
        # A worker that broke never reports the end. The rest must not wait for good.
        now += manager._VOICE_PLAYBACK_STALE_S
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


def _owe_audio(manager) -> None:
    """TTS has yet to deliver the audio of the reply that was just written."""
    manager.use_tts = manager._tts_completion_supported = manager._tts_audio_output_supported = True
    manager.tts_thread = SimpleNamespace(is_alive=lambda: True)
    manager._tts_replay_speech_id, manager._tts_audio_done_speech_id = manager.current_speech_id, None


@pytest.mark.parametrize("seen", ["writing", "writing and voicing"])
async def test_a_reply_in_between_gets_the_full_wait_for_its_audio(monkeypatch, seen):
    """The limit is for a broken worker. It must not count from the part before that reply."""
    now = 1000.0
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: 10.0 ** 9, monotonic=lambda: now))
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    now += manager._VOICE_PLAYBACK_STALE_S + 5
    manager.current_speech_id = "user"
    session._is_responding = True
    if seen == "writing and voicing":
        _owe_audio(manager)
    assert await manager.trigger_agent_callbacks() is False
    session._is_responding = False
    _owe_audio(manager)
    now += 30
    manager._schedule_proactive_retry.reset_mock()
    assert await manager.trigger_agent_callbacks() is False
    assert manager.current_speech_id == "user"
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    now += manager._VOICE_PLAYBACK_STALE_S
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


@pytest.mark.parametrize("part", ["first", "last"])
@pytest.mark.parametrize("then", ["the user's turn", "its audio"])
async def test_a_part_put_back_because_the_user_started_talking_keeps_waiting(monkeypatch, part, then):
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    if part == "last":
        assert await manager.trigger_agent_callbacks() is True
    told = _told(session, cues)
    left = list(manager.pending_agent_callbacks)

    with monkeypatch.context() as patch:
        refused = SimpleNamespace(claim=lambda: False)
        patch.setattr(proactive.ProactiveDeliveryCoordinator, "callback_attempt", lambda *_args: refused)
        assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == told
    assert manager.pending_agent_callbacks == left

    manager._schedule_proactive_retry.reset_mock()
    if then == "the user's turn":
        session._is_responding = True
    else:
        _owe_audio(manager)
    assert await manager.trigger_agent_callbacks() is False
    assert _told(session, cues) == told
    manager._schedule_proactive_retry.assert_called_once_with(2.0)

    session._is_responding = manager.use_tts = False
    while manager.pending_agent_callbacks:
        assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_a_new_chat_during_the_first_part_keeps_the_card_of_the_rest():
    session = _Session()
    manager = _manager(session)
    card = {"type": "task_outcome", "commissionId": "t1", "status": "completed", "title": "Task"}
    cues = [_cue(str(i)) for i in range(3)] + [_cue("task", _task_outcome_block=card)]
    _queue(manager, cues)
    session.during = manager.invalidate_staged_task_outcomes_for_reset

    assert await manager.trigger_agent_callbacks() is True
    assert manager.pending_agent_callbacks == cues[3:]
    assert not cues[3].get("_task_outcome_committed")
    assert cues[3]["_task_outcome_generation"] == proactive.ProactiveMixin._get_task_outcome_generation(manager)


@pytest.mark.parametrize("closed", ["after the first part", "during the first part"])
async def test_closing_the_session_does_not_reopen_one_for_the_rest(closed):
    """The rest stays queued, and the next session looks at the queue when it starts."""
    session = _Session()
    manager = _manager(session)
    manager.proactive_manager.drain_pending.return_value = []
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)

    def close():
        manager.session = None
        manager._reset_proactive_gate()

    if closed == "during the first part":
        session.during = close
    assert await manager.trigger_agent_callbacks() is True
    if closed == "during the first part":
        manager._schedule_proactive_retry.assert_not_called()
    else:
        assert _wakes(manager) is True
        close()
    assert _wakes(manager) is False
    assert manager.pending_agent_callbacks == cues[3:]

    session.during = None
    manager.session = session
    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, cues) == [[0, 1, 2], [3]]


@pytest.mark.parametrize("newer", [None, "proactive", "passive"])
async def test_a_timer_that_outlives_the_session_opens_none_for_the_rest(newer):
    """She falls silent, the wake-up for the rest is on its way, and the user closes the chat.

    An ordinary notice waiting for the same wake-up still gets it. A passive one never opens a session.
    """
    session = _Session()
    manager = _manager(session)
    manager.proactive_manager.drain_pending.return_value = []
    del manager._schedule_proactive_retry
    manager.proactive_manager.min_gap_s = 0.02
    fired = []
    manager._fire_task = lambda task: (fired.append(task), task.close())
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    manager.on_voice_playback_signal(playing=True)
    manager.on_voice_playback_signal(playing=False)
    if newer:
        cues.append(_cue("newer", 50, delivery_mode=newer))
        _queue(manager, cues[4:])

    manager.session = None
    manager._reset_proactive_gate()
    await asyncio.sleep(0.1)
    assert bool(fired) is (newer == "proactive")
    assert manager.pending_agent_callbacks == cues[3:]


async def test_the_end_of_playback_still_wakes_an_ordinary_notice():
    manager = _manager(_Session())
    cues = [_cue("only", 50)]
    _queue(manager, cues)
    manager.on_voice_playback_signal(playing=False)
    manager._schedule_proactive_retry.assert_called_once_with(2.0)
    manager.proactive_manager.drain_pending.return_value = []
    manager._reset_proactive_gate()
    manager._schedule_proactive_retry.return_value.cancel.assert_not_called()


async def test_other_notices_do_not_wait_for_a_rest_that_was_withdrawn():
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    cues[3][DELIVERY_RETRACTED_KEY] = True
    newer = _cue("newer", 50)
    _queue(manager, [newer])
    manager._is_tts_generating = lambda: True

    assert await manager.trigger_agent_callbacks() is True
    assert _told(session, [newer]) == [[], [0]]


async def test_the_last_part_keeps_its_place_however_often_it_fails():
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True

    newer = []

    def fail():
        newer.append(_cue(f"newer{len(newer)}", 50))
        _queue(manager, newer[-1:])
        raise RuntimeError("provider down")

    session.during = fail
    for _ in range(3):
        assert await manager.trigger_agent_callbacks() is False
        assert manager.pending_agent_callbacks == [cues[3], *newer]


@pytest.mark.parametrize("part", ["first", "last"])
async def test_a_batch_held_back_for_a_withdrawn_notice_is_woken_again(part):
    """No provider was asked, so nothing else would look at the queue."""
    class _Checks(_Session):
        async def prompt_ephemeral(self, instruction, *, _before_request=None, **kwargs):
            if self.during is not None:
                self.during()
            if not _before_request():
                return False
            return await super().prompt_ephemeral(instruction, **kwargs)

    session = _Checks()
    manager = _manager(session)
    cues = [_cue(str(i), speech_only=True) for i in range(5)]
    _queue(manager, cues)
    if part == "last":
        assert await manager.trigger_agent_callbacks() is True
        manager._schedule_proactive_retry.reset_mock()
    withdrawn = cues[0 if part == "first" else 3]

    def withdraw():
        session.during = None
        withdrawn[DELIVERY_RETRACTED_KEY] = True

    session.during = withdraw
    assert await manager.trigger_agent_callbacks() is False
    manager._schedule_proactive_retry.assert_called_once_with(2.0)
    kept = [cue for cue in cues[0 if part == "first" else 3:] if cue is not withdrawn]
    assert manager.pending_agent_callbacks == kept

    while manager.pending_agent_callbacks:
        assert await manager.trigger_agent_callbacks() is True
    assert sorted(i for told in _told(session, cues) for i in told) == [
        i for i, cue in enumerate(cues) if cue is not withdrawn
    ]


@pytest.mark.parametrize("wait", ["audio", "gap", "turn taken"])
async def test_an_ordinary_notice_that_waits_with_the_rest_outlives_the_session(wait):
    session = _Session()
    manager = _manager(session)
    manager.proactive_manager.drain_pending.return_value = []
    del manager._schedule_proactive_retry
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    _queue(manager, [_cue("newer", 50)])
    if wait == "audio":
        manager._is_tts_generating = lambda: True
    elif wait == "gap":
        manager.proactive_manager.gap_remaining_s = 1.0
    else:
        session._is_responding = True
    assert await manager.trigger_agent_callbacks() is False
    timer = proactive.ProactiveDeliveryCoordinator.for_manager(manager).callbacks._tail_timer

    manager.session = None
    manager._reset_proactive_gate()
    assert not timer.cancelled()
    assert _wakes(manager) is True
    timer.cancel()


@pytest.mark.parametrize("woken_by", ["timer, notice withdrawn", "timer, closed during the claim", "timer", "reconnect"])
async def test_only_a_reconnect_opens_a_session_for_the_rest_alone(woken_by):
    """What the timer saw can change before its task gets as far as opening one."""
    session = _Session()
    manager = _manager(session)
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    state = SimpleNamespace()
    state.CONNECTED = state
    manager.websocket = SimpleNamespace(client_state=state)

    async def start(*_args, **_kwargs):
        manager.session = session

    manager.start_session = AsyncMock(side_effect=start)
    newer = _cue("newer", 50)
    tasks = []
    manager._fire_task = tasks.append
    delivery = proactive.ProactiveDeliveryCoordinator.for_manager(manager).callbacks
    if woken_by == "timer, closed during the claim":
        claim = manager.state.try_start_proactive

        async def close(**kwargs):
            manager.session = None
            return await claim(**kwargs)

        manager.state.try_start_proactive = close
    else:
        manager.session = None
        if woken_by != "reconnect":
            _queue(manager, [newer])

    if woken_by == "reconnect":
        await manager.trigger_agent_callbacks()
    else:
        delivery.wake()
        if woken_by == "timer, notice withdrawn":
            newer[DELIVERY_RETRACTED_KEY] = True
        await tasks[0]
    if woken_by in ("timer", "reconnect"):
        manager.start_session.assert_awaited_once()
        assert manager.pending_agent_callbacks == []
    else:
        manager.start_session.assert_not_awaited()
        assert manager.pending_agent_callbacks == cues[3:]
        # The next session still gets it.
        manager.session = session
        assert await manager.trigger_agent_callbacks() is True
        assert _told(session, cues) == [[0, 1, 2], [3]]


async def test_a_timer_tells_the_rest_while_the_session_is_open():
    session = _Session()
    manager = _manager(session)
    tasks = []
    manager._fire_task = tasks.append
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    proactive.ProactiveDeliveryCoordinator.for_manager(manager).callbacks.wake()
    await tasks[0]
    assert _told(session, cues) == [[0, 1, 2], [3]]


@pytest.mark.parametrize("woken_by", ["end of playback", "end of a reply", "a released notice"])
async def test_no_wake_up_from_inside_opens_a_session_for_the_rest_alone(woken_by):
    """The session closes, or the notice is withdrawn, between the wake-up and the claim."""
    session = _Session()
    manager = _manager(session)
    manager.proactive_manager.min_gap_s = 0.0
    cues = [_cue(str(i)) for i in range(4)]
    _queue(manager, cues)
    assert await manager.trigger_agent_callbacks() is True
    state = SimpleNamespace()
    state.CONNECTED = state
    manager.websocket = SimpleNamespace(client_state=state)
    manager.start_session = AsyncMock()
    tasks = []
    manager._fire_task = tasks.append

    if woken_by == "a released notice":
        manager.session = None
        newer = _cue("newer", 50)
        claim = manager.state.try_start_proactive

        async def withdraw(**kwargs):
            newer[DELIVERY_RETRACTED_KEY] = True
            return await claim(**kwargs)

        manager.state.try_start_proactive = withdraw
        await manager._deliver_proactive_batch([newer])
    else:
        if woken_by == "end of playback":
            manager.on_voice_playback_signal(playing=True)
            manager.on_voice_playback_signal(playing=False)
        else:
            await manager._finalize_turn_after_emit()
        assert len(tasks) == 1
        manager.session = None
        await tasks[0]
    manager.start_session.assert_not_awaited()
    assert manager.pending_agent_callbacks == cues[3:]
