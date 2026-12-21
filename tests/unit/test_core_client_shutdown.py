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
"""Fences shared by the normal-start, pending and shutdown collaborators."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from main_logic.core import lifecycle


class _Realtime:
    on_silence_timeout = None

    def __init__(self, **kwargs):
        self.options = kwargs


class _Offline:
    pass


@pytest.mark.parametrize("kind", ["offline", "realtime"])
@pytest.mark.asyncio
async def test_callbacks_keep_original_session_but_use_current_host_handlers(monkeypatch, kind):
    host = core.LLMSessionManager.__new__(core.LLMSessionManager)
    bootstrap = host.client_bootstrap_coordinator
    monkeypatch.setattr(lifecycle, "OmniRealtimeClient", _Realtime)
    monkeypatch.setattr(lifecycle, "OmniOfflineClient", _Offline)
    original = _Realtime() if kind == "realtime" else _Offline()
    host._bind_owned_output_callbacks = Mock()
    host._run_owned_lifecycle_callback = AsyncMock()
    host.session = original
    host._bind_session_lifecycle_callbacks(original)
    assert host.client_bootstrap_coordinator is bootstrap
    host._bind_owned_output_callbacks.assert_called_once_with(original)

    host.session = object()
    host.handle_connection_error = AsyncMock()
    callback = original.on_connection_error if kind == "realtime" else original.handle_connection_error
    await callback("timeout")
    host._run_owned_lifecycle_callback.assert_awaited_once_with(
        original, host.handle_connection_error, "timeout", expected_session=original,
    )
    if kind == "realtime":
        await original.on_silence_timeout()
        host._run_owned_lifecycle_callback.assert_awaited_with(
            original, host.handle_silence_timeout, expected_session=original,
        )


def test_realtime_factory_shares_admission_lock_and_pins_per_session_settings(monkeypatch):
    host = core.LLMSessionManager.__new__(core.LLMSessionManager)
    host.lanlan_name = "Yui"
    host.core_api_type = "configured"
    host._voice_proactive_inject_lock = asyncio.Lock()
    host._resolve_realtime_voice = Mock(return_value="voice-1")
    host._is_livestream_active = Mock(return_value=False)
    host._init_session_lifecycle_state()
    tools = [object()]
    client = host.client_bootstrap_coordinator.create_realtime_client(
        _Realtime,
        realtime_config={"api_key": "stub", "model": "model-1"},
        tool_definitions=tools,
        noise_reduction_enabled=False,
    )
    assert client.options["turn_admission_lock"] is host._voice_proactive_inject_lock
    assert client.options["character_name"] == host.lanlan_name
    assert client.options["on_input_transcript_with_route"] == host.handle_input_transcript
    assert client.options["noise_reduction_enabled"] is False
    assert client.options["tool_definitions"] is tools
    assert client.options["voice"] == "voice-1"

    # A game route can change after the realtime client was constructed.
    route = Mock(return_value=object())
    monkeypatch.setattr(lifecycle, "get_active_game_route_generation_identity", route)
    assert client.options["get_input_route_identity"]() is route.return_value
    route.assert_called_once_with(host.lanlan_name)


@pytest.mark.asyncio
async def test_disconnect_does_not_unbind_a_replacement_socket():
    socket = object()
    replacement = object()
    host = SimpleNamespace(
        websocket=socket,
        websocket_lock=asyncio.Lock(),
        _init_session_lifecycle_state=Mock(),
        _start_operation=None,
        _session_generation=0,
        session=object(),
    )

    async def replace_during_retirement(**kwargs):
        host.websocket = replacement

    host.end_session = AsyncMock(side_effect=replace_during_retirement)
    await core.LLMSessionManager.cleanup(host, expected_websocket=socket, expected_session=host.session)
    assert host.websocket is replacement
    host.end_session.assert_awaited_once_with(
        by_server=True, expected_session=host.session, reset_starting_count=True,
    )
    # A later duplicate close of the old socket is a no-op.
    await core.LLMSessionManager.cleanup(host, expected_websocket=socket)
    assert host.end_session.await_count == 1


@pytest.mark.asyncio
async def test_error_from_pending_client_tears_down_only_that_preparation():
    live, pending = object(), object()
    host = SimpleNamespace(
        session=live,
        pending_session=pending,
        _cleanup_pending_session_resources=AsyncMock(),
        _reset_preparation_state=AsyncMock(),
        end_session=AsyncMock(),
    )
    component = core.SessionShutdownCoordinator.for_manager(host)
    await component._teardown_pending_session_from_lifecycle_callback(pending)
    host._cleanup_pending_session_resources.assert_awaited_once()
    host._reset_preparation_state.assert_awaited_once_with(clear_main_cache=True)
    host.end_session.assert_not_awaited()
    assert host.session is live


@pytest.mark.asyncio
async def test_connection_failure_classification_follows_the_lifecycle_hook(monkeypatch):
    host = SimpleNamespace(lock=asyncio.Lock(), send_status=AsyncMock(side_effect=LookupError("stop after status")))
    owner = core.SessionShutdownCoordinator.for_manager(host)
    classify = Mock(return_value="API_POLICY_VIOLATION")
    monkeypatch.setattr(lifecycle, "classify_provider_failure_text", classify)
    monkeypatch.setattr(lifecycle, "extract_safety_violation_error_code", lambda _: "fixture")
    with pytest.raises(LookupError, match="stop after status"):
        await owner.handle_connection_error("upstream diagnostic")
    classify.assert_called_once_with("upstream diagnostic")
    host.send_status.assert_awaited_once()
    assert json.loads(host.send_status.await_args.args[0]) == {
        "code": "API_POLICY_VIOLATION", "details": {"finish_reason": "fixture"},
    }
