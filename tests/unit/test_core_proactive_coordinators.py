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
"""Proactive collaborators share one manager's live state across awaits."""

import asyncio
from copy import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from main_logic.core import proactive


def test_bindings_follow_partial_managers_without_crossing_host_boundaries(monkeypatch):
    first = core.LLMSessionManager.__new__(core.LLMSessionManager)
    first.last_user_engagement_time = None
    assembler = first.proactive_context_assembler
    coordinator = first.proactive_delivery_coordinator
    assert isinstance(assembler, core.ProactiveContextAssembler)
    assert isinstance(coordinator, core.ProactiveDeliveryCoordinator)

    second = copy(first)
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: 27.0))
    first.note_user_engagement()
    second.note_user_engagement(at=12.0)
    assert first.last_user_engagement_time == 27.0
    assert second.last_user_engagement_time == 12.0
    assert first.proactive_context_assembler is assembler
    assert second.proactive_context_assembler is not assembler
    assert first.proactive_delivery_coordinator is coordinator
    assert second.proactive_delivery_coordinator is not coordinator


@pytest.mark.asyncio
async def test_existing_context_reads_the_current_consent_hook(monkeypatch):
    host = SimpleNamespace(websocket=SimpleNamespace(send_json=AsyncMock()))
    context = core.ProactiveContextAssembler.for_manager(host)
    settings = AsyncMock(return_value={"proactiveVisionEnabled": False})
    monkeypatch.setattr(core, "aload_global_conversation_settings", settings)

    result = await core.LLMSessionManager.request_fresh_screenshot(host)
    assert result.declined
    assert core.ProactiveContextAssembler.for_manager(host) is context
    settings.assert_awaited_once_with(strict=True)
    host.websocket.send_json.assert_not_awaited()


def test_staged_screenshot_cannot_outlive_a_consent_revocation():
    stage = Mock()
    host = SimpleNamespace(
        session=SimpleNamespace(set_proactive_screenshot=stage),
        _proactive_vision_revocation_epoch=9,
        _proactive_vision_enabled=True,
    )
    context = core.ProactiveContextAssembler.for_manager(host)
    context.stage_screenshot("frame", 9)
    allowed = stage.call_args.kwargs["consent_check"]
    assert allowed()
    core.LLMSessionManager.update_proactive_vision_consent(host, False)
    core.LLMSessionManager.update_proactive_vision_consent(host, True)
    assert not allowed()
    context.stage_screenshot("frame", 9)
    stage.assert_called_with(None)


@pytest.mark.asyncio
async def test_user_engagement_while_waiting_for_tts_preserves_the_user_turn():
    queued = []
    host = SimpleNamespace(
        current_speech_id="same-sid",
        last_user_engagement_time=1.0,
        use_tts=True,
        tts_ready=False,
        tts_thread=None,
        tts_cache_lock=asyncio.Lock(),
        tts_pending_chunks=queued,
    )
    async with host.tts_cache_lock:
        pending = asyncio.create_task(core.LLMSessionManager.feed_tts_chunk(
            host,
            "unsent",
            expected_speech_id="same-sid",
            expected_user_engagement_time=1.0,
        ))
        await asyncio.sleep(0)
        assert not pending.done()
        core.LLMSessionManager.note_user_engagement(host, at=2.0)

    assert await pending is False
    assert queued == []


@pytest.mark.asyncio
async def test_pending_tts_rechecks_the_current_mixin_owner_hook(monkeypatch):
    host = SimpleNamespace(
        use_tts=True, tts_ready=False, tts_thread=None,
        tts_cache_lock=asyncio.Lock(), tts_pending_chunks=[],
    )
    first, revoked = Mock(return_value=True), Mock(return_value=False)
    final_guard = Mock(return_value=False)
    monkeypatch.setattr(proactive.ProactiveMixin, "_proactive_round_owned", first)
    async with host.tts_cache_lock:
        pending = asyncio.create_task(core.LLMSessionManager.feed_tts_chunk(
            host, "unsent", first_output_allowed=final_guard,
        ))
        await asyncio.sleep(0)
        monkeypatch.setattr(proactive.ProactiveMixin, "_proactive_round_owned", revoked)
    assert await pending is False
    first.assert_called_once_with(host, None)
    revoked.assert_called_once_with(host, None)
    final_guard.assert_not_called()
    assert host.tts_pending_chunks == []


@pytest.mark.asyncio
async def test_bound_context_uses_the_current_mixin_capture_hook(monkeypatch):
    host = SimpleNamespace()
    context = core.ProactiveContextAssembler.for_manager(host)
    capture = AsyncMock(return_value=object())
    monkeypatch.setattr(proactive.ProactiveMixin, "_capture_fresh_screenshot", capture)
    result = await context.request_fresh_screenshot(0.1, request_id="pending", allow_backend_fallback=False)
    assert result is capture.return_value
    capture.assert_awaited_once_with(
        host, 0.1, allow_backend_fallback=False, request_id="pending", scoped=True, records=[],
    )
    monkeypatch.setattr(proactive, "uuid4", lambda: SimpleNamespace(hex="fresh"))
    await context.request_fresh_screenshot(0.1, allow_backend_fallback=False)
    capture.assert_awaited_with(
        host, 0.1, allow_backend_fallback=False, request_id="fresh", scoped=False, records=[],
    )


@pytest.mark.asyncio
async def test_bound_capture_keeps_the_mixin_consent_check(monkeypatch):
    host = SimpleNamespace(websocket=None)
    context = core.ProactiveContextAssembler.for_manager(host)
    settings = AsyncMock(return_value={"proactiveVisionEnabled": False})
    declined = AsyncMock(return_value=True)
    monkeypatch.setattr(core, "aload_global_conversation_settings", settings)
    monkeypatch.setattr(proactive.ProactiveMixin, "_proactive_screenshot_declined", declined)
    result = await context.request_fresh_screenshot(allow_backend_fallback=False)
    assert result.declined
    declined.assert_awaited_once_with(host)
    settings.assert_not_awaited()


def test_release_gate_uses_the_current_session_reply_check(monkeypatch):
    host = SimpleNamespace(
        is_goodbye_silent=lambda: False,
        _is_voice_playing=lambda: False,
        state=SimpleNamespace(phase=proactive.ProactivePhase.IDLE),
        session=object(),
    )
    coordinator = core.ProactiveDeliveryCoordinator.for_manager(host)
    busy = Mock(side_effect=[True, False])
    monkeypatch.setattr(proactive, "session_reply_in_progress", busy)
    assert coordinator._can_release_proactive() is False
    assert coordinator._can_release_proactive() is True
    busy.assert_called_with(host.session)
