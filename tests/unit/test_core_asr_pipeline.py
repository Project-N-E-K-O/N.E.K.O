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
"""ASR bridge state and route ownership across the session boundary."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from main_logic.core import asr_runtime


def test_shared_asr_resources_are_bound_once_per_manager():
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    manager.lanlan_name = "Lan"
    owner = manager.asr_pipeline_coordinator
    assert isinstance(owner, core.AsrPipelineCoordinator)
    assert not hasattr(manager, "_voice_input_registry")

    manager._init_asr_runtime_state()
    registry = manager._voice_input_registry
    turns = manager._core_multimodal_turns
    assert owner.registry is registry
    assert owner.turns is turns
    assert owner.ingress_queue is manager._audio_stream_queue
    assert owner.audio_pipeline is manager._voice_input_audio_pipeline
    assert owner.activation_runtime is manager._voice_session_activation_runtime is None
    manager._ensure_asr_runtime_state()
    manager._init_voice_input_registry()
    assert manager._voice_input_registry is registry
    assert manager._core_multimodal_turns is turns
    # A replacement pipeline seen by the DSP and ingress helpers is identical.
    replacement = object()
    manager._voice_input_audio_pipeline = replacement
    assert owner.audio_pipeline is replacement
    assert manager.asr_pipeline_coordinator is owner


@pytest.mark.asyncio
async def test_stale_asr_start_never_overwrites_the_new_route():
    host = SimpleNamespace(
        _ensure_asr_runtime_state=Mock(),
        _begin_asr_route_operation=Mock(return_value=7),
        _close_independent_asr=AsyncMock(),
        _asr_route_operation_matches=Mock(return_value=False),
        _set_microphone_route=Mock(),
        _fail_closed_voice_route=AsyncMock(),
        _omni_mic_audio_bytes=42,
    )
    await core.LLMSessionManager._start_independent_asr_if_enabled(
        host, "text", preserve_hot_swap_audio=True,
    )
    host._close_independent_asr.assert_awaited_once_with(
        next_route_mode="blocked",
        preserve_hot_swap_audio=True,
        operation_generation=7,
    )
    host._asr_route_operation_matches.assert_called_once_with(7)
    host._set_microphone_route.assert_not_called()
    host._fail_closed_voice_route.assert_not_awaited()
    assert host._omni_mic_audio_bytes == 42


@pytest.mark.asyncio
async def test_active_preview_blocks_route_before_connect_even_after_binding(monkeypatch):
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    owner = manager.asr_pipeline_coordinator
    manager._ensure_asr_runtime_state = Mock()
    manager._send_voice_control_status = AsyncMock()
    manager._begin_asr_route_operation = Mock()
    registry = SimpleNamespace(is_manager_isolated=Mock(return_value=True))
    monkeypatch.setattr(asr_runtime, "preview_isolation_registry", registry)
    await manager._start_independent_asr_if_enabled("audio")

    assert manager.asr_pipeline_coordinator is owner
    registry.is_manager_isolated.assert_called_once_with(manager)
    assert "VOICE_INPUT_PREVIEW_BUSY" in manager._send_voice_control_status.await_args.args[0]
    manager._begin_asr_route_operation.assert_not_called()


@pytest.mark.asyncio
async def test_unreadable_asr_configuration_uses_the_current_bridge_factory(monkeypatch):
    host = SimpleNamespace(
        _ensure_asr_runtime_state=Mock(),
        _begin_asr_route_operation=Mock(return_value=7),
        _close_independent_asr=AsyncMock(),
        _asr_route_operation_matches=Mock(return_value=True),
        _capture_ingress_token=lambda: SimpleNamespace(session_epoch=2),
        _voice_lease_connection_id="fixture",
        _read_asr_config=Mock(side_effect=OSError("cannot read configuration")),
    )
    owner = core.AsrPipelineCoordinator.for_manager(host)
    unreadable = Mock(side_effect=LookupError("stop before provider selection"))
    monkeypatch.setattr(asr_runtime, "AsrConfigRead", unreadable)
    monkeypatch.setattr(asr_runtime, "preview_isolation_registry", SimpleNamespace(is_manager_isolated=lambda _: False))
    with pytest.raises(LookupError, match="stop before provider selection"):
        await owner._start_independent_asr_if_enabled("audio")
    unreadable.assert_called_once_with(config=None)
