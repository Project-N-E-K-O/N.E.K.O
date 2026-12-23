# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Ownership of voice callbacks during speech-id rotation and media handoff."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core import proactive
from main_logic.core.callback_voice import VoiceCallbackAttempt
from tests.unit.test_proactive_callback_delivery import _queue
from tests.unit.test_proactive_sm_integration import _make_mgr, _make_voice_sess

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_sid_rotation_swap_retries_once_on_the_successor_without_another_trigger():
    first, next_session = _make_voice_sess(), _make_voice_sess()
    first.stream_image = AsyncMock()
    next_session.stream_image = AsyncMock(return_value=SimpleNamespace(accepted=True, mode="native"))
    manager = _make_mgr(first)
    manager._fire_task = asyncio.create_task
    manager._schedule_proactive_retry = Mock(wraps=manager._schedule_proactive_retry)
    callback, extra, ack = _queue(manager, "handoff")
    callback["media_images"] = ["A"]
    injected = asyncio.Event()

    async def swap():
        await asyncio.sleep(0)
        manager.session = next_session
        manager.current_speech_id = "new-turn"
        manager._tool_continued_from = {"new-turn": "previous"}

    async def rotate_next():
        manager.current_speech_id = "next-notice"

    async def inject(*args, **kwargs):
        injected.set()

    first.on_sid_rotate = swap
    next_session.on_sid_rotate = rotate_next
    next_session.inject_text_and_request_response = AsyncMock(side_effect=inject)
    assert not await manager.trigger_agent_callbacks()
    first.stream_image.assert_not_awaited()
    assert first.inject_calls == 0 and not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]
    manager._schedule_proactive_retry.assert_called_once_with(manager.proactive_manager.min_gap_s)
    await asyncio.wait_for(injected.wait(), 2)
    assert manager._tool_continued_from == {"new-turn": "previous"}
    next_session.stream_image.assert_awaited_once()
    next_session.inject_text_and_request_response.assert_awaited_once()
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disconnect", "reset", "reset_and_swap"])
async def test_sid_rotation_does_not_restart_a_retired_conversation(change):
    first = _make_voice_sess()
    manager = _make_mgr(first)
    manager._schedule_proactive_retry = Mock()
    callback, extra, ack = _queue(manager, "retired")

    async def retire():
        if change == "disconnect":
            manager.session = None
        else:
            manager.invalidate_staged_task_outcomes_for_reset()
            if change == "reset_and_swap":
                manager.session = _make_voice_sess()

    first.on_sid_rotate = retire
    assert not await manager.trigger_agent_callbacks()
    manager._schedule_proactive_retry.assert_not_called()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]
    assert not ack.done() and not first.inject_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["render", "selection", "cancel"])
async def test_unsent_description_rejection_hooks_are_detached_on_failure(monkeypatch, stage):
    session = _make_voice_sess()
    other_handler = Mock()
    session._inject_rejection_handlers = {"unrelated": other_handler}
    session._fire_task = lambda coro: coro.close()
    session.stream_image = AsyncMock(return_value=SimpleNamespace(
        accepted=True, mode="external_description", description="test",
    ))
    manager = _make_mgr(session)
    callback, extra, ack = _queue(manager, "unsent")
    callback["media_images"] = ["A"]
    error = asyncio.CancelledError if stage == "cancel" else RuntimeError
    if stage == "selection":
        monkeypatch.setattr(VoiceCallbackAttempt, "_select_events", Mock(side_effect=error))
    else:
        monkeypatch.setattr(proactive, "_build_callback_instruction", Mock(side_effect=error))
    with pytest.raises(error):
        await manager.trigger_agent_callbacks()
    session.stream_image.assert_awaited_once()
    assert session._inject_rejection_handlers == {"unrelated": other_handler}
    assert not session.inject_calls and not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]


# ---------------------------------------------------------------------------
# Merged from test_proactive_voice_backoff_static.py
# ---------------------------------------------------------------------------

# Static contracts for voice proactive no-response accounting.

from pathlib import Path

from tests.static_app_parts import read_path_or_parts


ROOT = Path(__file__).resolve().parents[2]


def test_user_reset_during_pending_voice_proactive_is_preserved():
    proactive = read_path_or_parts(ROOT / "static/app/app-proactive.js")
    state = (ROOT / "frontend/app-shell/src/foundation/app-state.ts").read_text(encoding="utf-8")

    assert "_voiceProactiveBackoffResetVersion: 0" in state
    assert "var voiceResetVersion = S._voiceProactiveBackoffResetVersion || 0;" in proactive
    assert (
        "(S._voiceProactiveBackoffResetVersion || 0) === voiceResetVersion"
        in proactive
    )
    assert (
        "S._voiceProactiveBackoffResetVersion =\n"
        "            (S._voiceProactiveBackoffResetVersion || 0) + 1;"
        in proactive
    )
