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
"""Text callbacks must survive a takeover or silence before model dispatch."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.websockets import WebSocketState

from main_logic.proactive_delivery import CALLBACK_IMAGE_MAX_COUNT
from main_logic.session_state import ProactivePhase, SessionEvent
from tests.unit.test_proactive_callback_delivery import _queue
from tests.unit.test_proactive_sm_integration import _FakeOmniOffline, _make_mgr

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("stage", ["claim", "start", "lock", "phase", "hint", "cancel"])
@pytest.mark.parametrize("gate", ["takeover", "silent"])
async def test_text_delivery_rechecks_output_after_each_wait(stage, gate):
    session = _FakeOmniOffline()
    manager = _make_mgr(None if stage == "start" else session)
    manager._schedule_proactive_retry = Mock()
    manager.send_topic_hint = AsyncMock(return_value=True)
    manager.send_cancel_topic_hint = AsyncMock(return_value=True)
    if stage == "cancel":
        # The topic moved to the deferred tail. Cancelling its teaser is
        # another await and both parts must survive without a second timer.
        first, _, _ = _queue(manager, "prefix")
        first["media_images"] = ["img"] * CALLBACK_IMAGE_MAX_COUNT
    topic, _, ack = _queue(manager, "topic")
    topic["channel"] = "topic_hook"
    if stage == "cancel":
        topic["media_images"] = ["img"]
    pending = list(manager.pending_agent_callbacks)
    mirrors = list(manager.pending_extra_replies)
    token = None

    def block(**kwargs):
        nonlocal token
        if gate == "takeover":
            token = manager.acquire_takeover("game", None)
        else:
            manager.goodbye_silent = True
        return True

    if stage == "claim":
        claim = manager.state.try_start_proactive

        async def claim_then_block(**kwargs):
            claimed = await claim(**kwargs)
            block()
            return claimed

        manager.state.try_start_proactive = claim_then_block
    elif stage == "start":
        manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED)

        async def start(*args, **kwargs):
            manager.session = session
            block()

        manager.start_session = start
        manager._deliver_agent_callbacks_text = AsyncMock(wraps=manager._deliver_agent_callbacks_text)
    elif stage == "phase":
        fire = manager.state.fire

        async def fire_then_block(event, **kwargs):
            await fire(event, **kwargs)
            if event is SessionEvent.PROACTIVE_PHASE2:
                block()

        manager.state.fire = fire_then_block
    elif stage in {"hint", "cancel"}:
        hint = manager.send_topic_hint if stage == "hint" else manager.send_cancel_topic_hint
        hint.side_effect = block

    if stage == "lock":
        async with manager._proactive_write_lock:
            task = asyncio.create_task(manager.trigger_agent_callbacks())
            await asyncio.sleep(0)
            assert not manager.pending_agent_callbacks
            block()
        delivered = await task
    else:
        delivered = await manager.trigger_agent_callbacks()

    assert not delivered and not session.called_with
    assert not ack.done()
    assert manager.pending_agent_callbacks == pending
    assert manager.pending_extra_replies == mirrors
    assert manager.state.phase is ProactivePhase.IDLE
    manager.proactive_manager.release_inflight_noop.assert_called_once()
    manager._schedule_proactive_retry.assert_not_called()
    if stage == "start":
        manager._deliver_agent_callbacks_text.assert_not_awaited()
    if stage in {"claim", "start", "lock"}:
        assert manager.current_speech_id is None
    if stage in {"hint", "cancel"}:
        manager.send_topic_hint.assert_awaited_once()
        manager.send_cancel_topic_hint.assert_awaited_once_with(**manager.send_topic_hint.await_args.kwargs)
    else:
        manager.send_topic_hint.assert_not_awaited()
        manager.send_cancel_topic_hint.assert_not_awaited()
    if gate == "takeover":
        assert manager.release_takeover(token)
        await asyncio.sleep(0)
        manager._schedule_proactive_retry.assert_called_once_with(manager.proactive_manager.min_gap_s)


async def test_takeover_released_while_retracting_hint_retries_after_done():
    session = _FakeOmniOffline()
    manager = _make_mgr(session)
    topic, _, ack = _queue(manager, "topic")
    topic["channel"] = "topic_hook"
    attempts = []
    token = None

    async def hint(**kwargs):
        nonlocal token
        if token is None:
            token = manager.acquire_takeover("game", None)
        return True

    async def retract(**kwargs):
        assert manager.release_takeover(token)
        # Simulate a slow cancellation write outlasting the retry gap.
        await asyncio.sleep(0)
        await asyncio.gather(*attempts)
        return True

    def retry(delay):
        attempts.append(asyncio.create_task(manager.trigger_agent_callbacks()))

    manager.send_topic_hint = hint
    manager.send_cancel_topic_hint = retract
    manager._schedule_proactive_retry = retry
    assert not await manager.trigger_agent_callbacks()
    await asyncio.sleep(0)
    assert await asyncio.gather(*attempts) == [True]
    assert ack.result() is True and len(session.called_with) == 1
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies
