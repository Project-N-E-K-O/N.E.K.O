"""The optional role router can observe only the existing analysis of this input."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import config
from main_logic.activity import MasterEmotionReading, MasterEmotionTracker
from main_logic.core.context_append import ContextAppendMixin
from main_logic.core.turn import TurnMixin
from main_logic.role_runtime import intent_routing

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _Host(ContextAppendMixin):
    def __init__(self):
        self._bg_tasks = set()
        self._turn_dispatcher = Mock()
        self.user_language = "zh-CN"
        self._master_emotion = MasterEmotionTracker("test-role-input")


@pytest.mark.parametrize("raw", ["a new turn", " a new turn "])
async def test_dispatch_shares_this_turns_task_without_waiting_or_reusing_latest(monkeypatch, raw):
    monkeypatch.setattr(config, "MASTER_EMOTION_ENABLED", True)
    monkeypatch.setattr(config, "MASTER_EMOTION_READING_TTL_SEC", 0)
    monkeypatch.setattr(config, "MASTER_EMOTION_MIN_INTERVAL_SEC", 6)
    dispatch = Mock()
    monkeypatch.setattr(intent_routing, "dispatch", dispatch)
    host = _Host()
    tracker = host._master_emotion
    previous = MasterEmotionReading(0, 0, 1, 90, external_intent=1)
    reading = MasterEmotionReading(0, 0, 1, 100, external_intent=0)
    tracker._latest = previous
    tracker._decide = AsyncMock(return_value=reading)
    turn = SimpleNamespace(text=raw.strip())

    TurnMixin._note_user_turn(host, text=raw, now=100, role_turn=turn)
    task, = host._bg_tasks
    assert not task.done() and host._focus_emotion_reading is previous
    assert await task is reading
    dispatch.assert_called_once_with(turn, emotion_task=task)
    host._turn_dispatcher.note_user_message.assert_called_once_with(text=raw, now=100)

    # The next identical input falls inside the tracker's throttle. It must get
    # a fresh None, even though the previous analysis is still in latest.
    TurnMixin._note_user_turn(host, text=raw, now=101, role_turn=turn)
    follow, = host._bg_tasks
    assert await follow is None and tracker.latest is reading
    dispatch.assert_called_with(turn, emotion_task=follow)
    tracker._decide.assert_awaited_once_with(raw.strip(), now=100)


@pytest.mark.parametrize("accepted", [False, True])
async def test_unrelated_analysis_never_becomes_a_role_signal(monkeypatch, accepted):
    dispatch = Mock()
    monkeypatch.setattr(intent_routing, "dispatch", dispatch)
    host = _Host()
    host._master_emotion.analyze = AsyncMock(return_value=None)
    turn = SimpleNamespace(text="other") if accepted else None
    TurnMixin._note_user_turn(host, text="input", now=100, role_turn=turn)
    await asyncio.gather(*host._bg_tasks)
    host._master_emotion.analyze.assert_awaited_once_with("input", now=100, ui_language="zh-CN")
    if accepted:
        dispatch.assert_called_once_with(turn)
    else:
        dispatch.assert_not_called()
