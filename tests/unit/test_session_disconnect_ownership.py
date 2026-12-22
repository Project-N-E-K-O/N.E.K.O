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
"""A late provider failure can only retire the session that observed it."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from main_logic import core
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _manager():
    manager = object.__new__(core.LLMSessionManager)
    manager.lanlan_name = "Test"
    manager.lock = asyncio.Lock()
    manager.session = SimpleNamespace(_connection_generation=7)
    manager.pending_session = None
    manager._session_generation = 3
    manager.session_closed_by_server = False
    manager.send_status = AsyncMock()
    manager.send_session_ended_by_server = AsyncMock()
    manager.sync_message_queue = Mock()
    manager.cleanup = AsyncMock()
    return manager


def _replace(manager, change):
    if change == "client":
        manager.session = SimpleNamespace(_connection_generation=7)
    elif change == "restart":
        manager._session_generation += 1
    elif change == "reconnect":
        manager.session._connection_generation += 1
    else:
        raise AssertionError(change)
    manager.session_closed_by_server = False


@pytest.mark.parametrize("change", ["client", "restart", "reconnect"])
@pytest.mark.parametrize("during", ["diagnostic", "status", "terminal"])
async def test_disconnect_cannot_finish_after_replacement(change, during):
    manager = _manager()
    original = manager.session

    async def replace(*_args):
        await asyncio.sleep(0)
        _replace(manager, change)

    if during == "terminal":
        manager.send_session_ended_by_server.side_effect = replace
    else:
        manager.send_status.side_effect = replace
    if during == "diagnostic":
        await manager.handle_connection_error(
            json.dumps({"code": "CONNECTION_TIMEOUT", "details": {"connection_generation": 7}}),
            expected_session=original,
        )
    else:
        await manager.disconnected_by_server(expected_session=original)

    manager.send_status.assert_awaited_once()
    assert manager.send_session_ended_by_server.await_count == int(during == "terminal")
    manager.sync_message_queue.put.assert_not_called()
    manager.cleanup.assert_not_awaited()
    assert not manager.session_closed_by_server


@pytest.mark.parametrize("change", ["restart", "reconnect"])
async def test_unclassified_failure_cannot_cross_the_session_lock(change):
    manager = _manager()
    async with manager.lock:
        task = asyncio.create_task(
            manager.handle_connection_error("lost transport", expected_session=manager.session)
        )
        await asyncio.sleep(0)
        assert not task.done()
        _replace(manager, change)
    await task

    assert not manager.session_closed_by_server
    manager.send_status.assert_not_awaited()
    manager.send_session_ended_by_server.assert_not_awaited()
    manager.sync_message_queue.put.assert_not_called()
    manager.cleanup.assert_not_awaited()


@pytest.mark.parametrize("reconnect", [True, False])
async def test_prepared_session_error_only_retires_the_matching_pending_connection(reconnect):
    manager = _manager()
    pending = manager.pending_session = SimpleNamespace(_connection_generation=7)
    manager._teardown_pending_session_from_lifecycle_callback = AsyncMock()
    async with manager.lock:
        task = asyncio.create_task(manager.handle_connection_error("lost transport", expected_session=pending))
        await asyncio.sleep(0)
        assert not task.done()
        if reconnect:
            pending._connection_generation += 1
    await task

    if reconnect:
        manager._teardown_pending_session_from_lifecycle_callback.assert_not_awaited()
    else:
        manager._teardown_pending_session_from_lifecycle_callback.assert_awaited_once_with(pending, "lost transport")
    assert not manager.session_closed_by_server
    manager.send_status.assert_not_awaited()
    manager.send_session_ended_by_server.assert_not_awaited()
    manager.sync_message_queue.put.assert_not_called()
    manager.cleanup.assert_not_awaited()


@pytest.mark.parametrize("change", ["client", "restart", "reconnect", None])
async def test_recorder_does_not_inherit_a_retired_clients_terminal_frame(change):
    manager = _manager()
    del manager.send_session_ended_by_server
    manager.input_mode = "audio"
    manager._voice_lease_connection_id = "unchanged-recorder"
    manager._voice_lease_owner = "core"
    connected = SimpleNamespace()
    connected.CONNECTED = connected
    recorder = SimpleNamespace(client_state=connected, send_text=AsyncMock())
    manager._voice_input_websocket = recorder

    async def display_send(_data):
        await asyncio.sleep(0)
        if change:
            _replace(manager, change)

    manager.websocket = SimpleNamespace(client_state=connected, send_text=AsyncMock(side_effect=display_send))
    await manager.disconnected_by_server(expected_session=manager.session)
    manager.websocket.send_text.assert_awaited_once()
    if change:
        recorder.send_text.assert_not_awaited()
        manager.sync_message_queue.put.assert_not_called()
        manager.cleanup.assert_not_awaited()
    else:
        recorder.send_text.assert_awaited_once()
        manager.sync_message_queue.put.assert_called_once_with({"type": "system", "data": "API server disconnected"})
        manager.cleanup.assert_awaited_once_with(expected_session=manager.session)


@pytest.mark.parametrize(
    "during,change,code",
    [
        ("dispatch", "client", 1011),
        ("dispatch", "restart", 1011),
        ("dispatch", "reconnect", 1007),
        ("status", "client", 1007),
        ("status", "restart", 1011),
        ("status", "reconnect", 1011),
        ("none", None, 1011),
        ("none", None, 1007),
        ("handoff", None, 1011),
    ],
)
async def test_stream_close_targets_the_dispatched_client(monkeypatch, during, change, code):
    client = _make_offline_session_for_callback_media()
    client._connection_generation = 7
    manager = _make_callback_media_manager(client)
    manager._session_generation = 3
    manager.disconnected_by_server = AsyncMock()
    manager.send_status = AsyncMock()
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    monkeypatch.setattr(core, "dispatch_text_user_message", Mock())

    if during == "handoff":
        manager.session = object()

        async def handoff(_input_type):
            await asyncio.sleep(0)
            manager.session = client
            manager._session_generation += 1
            return True

        manager._ensure_offline_session_for_text_input = handoff

    async def stream(_text, **_kwargs):
        await asyncio.sleep(0)
        if during == "dispatch":
            _replace(manager, change)
        raise ConnectionClosedError(Close(code, ""), None)

    async def status(_payload):
        if during == "status":
            await asyncio.sleep(0)
            _replace(manager, change)

    client.stream_text = AsyncMock(side_effect=stream)
    manager.send_status.side_effect = status
    await manager._process_stream_data_internal({"input_type": "text", "data": "hi"})
    client.stream_text.assert_awaited_once()
    if during == "dispatch":
        manager.send_status.assert_not_awaited()
    else:
        manager.send_status.assert_awaited_once()
        expected_code = "ERROR_1011_MIC_CHECK" if code == 1011 else "ERROR_1007_ARREARS"
        assert json.loads(manager.send_status.await_args.args[0])["code"] == expected_code
    if during in {"none", "handoff"}:
        manager.disconnected_by_server.assert_awaited_once_with(expected_session=client)
    else:
        manager.disconnected_by_server.assert_not_awaited()


async def test_cancellation_during_status_never_turns_into_disconnect():
    manager = _manager()
    manager.send_status.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await manager.disconnected_by_server(expected_session=manager.session)
    manager.send_session_ended_by_server.assert_not_awaited()
    manager.sync_message_queue.put.assert_not_called()
    manager.cleanup.assert_not_awaited()


@pytest.mark.parametrize("hold_swap_lock", [False, True])
@pytest.mark.parametrize("start_successor", [False, True])
async def test_reconnect_timeout_stop_belongs_to_the_detached_session(
    monkeypatch, hold_swap_lock, start_successor,
):
    """The old ASR close can return after a new client is already recording."""
    from tests.unit.session_handoff_harness import ProviderClient, drain_manager, make_full_manager

    manager, created, clients = await make_full_manager(monkeypatch)
    socket = manager.websocket
    manager._core_voice_listener_cancel_timeout_s = 0.025
    release_listener = asyncio.Event()
    closing_asr = asyncio.Event()
    release_asr = asyncio.Event()
    original_listen = ProviderClient.handle_messages

    async def listen(client):
        if client is not clients[0]:
            return await original_listen(client)
        client.handler_entered.set()
        try:
            await release_listener.wait()
        except asyncio.CancelledError:
            await release_listener.wait()

    async def reconnect():
        if hold_swap_lock:
            async with manager._core_voice_session_swap_lock:
                return await manager._restart_message_handler_after_session_reconnect(old)
        return await manager._restart_message_handler_after_session_reconnect(old)

    monkeypatch.setattr(ProviderClient, "handle_messages", listen)
    tasks = []
    try:
        async with asyncio.timeout(8):
            starting = asyncio.create_task(manager.start_session(socket, request_id="old"))
            tasks.append(starting)
            old = await created.get()
            old.allow_connect.set()
            await starting
            await old.handler_entered.wait()
            tasks.append(manager.message_handler_task)
            original_close = manager._asr_runtime.close

            async def close():
                await original_close()
                if not closing_asr.is_set():
                    closing_asr.set()
                    await release_asr.wait()

            monkeypatch.setattr(manager._asr_runtime, "close", close)
            restarting = asyncio.create_task(reconnect())
            tasks.append(restarting)
            await closing_asr.wait()
            assert manager.session is None and not manager.is_active
            if start_successor:
                second = asyncio.create_task(manager.start_session(socket, request_id="new"))
                tasks.append(second)
                successor = await created.get()
                successor.allow_connect.set()
                await second
                await successor.handler_entered.wait()
                assert manager.session is successor and manager.session_ready
            received = len(socket.messages)
            release_asr.set()
            assert await restarting is False
            terminal = [m for m in socket.messages[received:] if m.get("type") == "session_ended_by_server"]
            assert len(terminal) == int(not start_successor)
            if start_successor:
                assert manager.session is successor and manager.session_ready
                assert manager.is_active and not manager.message_handler_task.done()
    finally:
        release_asr.set()
        release_listener.set()
        await drain_manager(manager, clients, *tasks)


@pytest.mark.parametrize("switch_socket", [False, True])
@pytest.mark.parametrize("valid", [False, True])
@pytest.mark.parametrize("change", [None, "client", "reconnect", "offline", "restart", "during_end", "during_start"])
async def test_photo_handoff_keeps_only_the_accepted_connection(monkeypatch, change, valid, switch_socket):
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_offline_reply_ownership import _FakeConnectedWebSocket, _text, _wire_text_path

    offline, manager, _ = _wire_text_path(monkeypatch)
    offline.script = [[_text("answer"), _text("", "stop")]]
    manager._start_turn_context = Mock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    original_socket = manager.websocket
    manager._init_session_lifecycle_state()
    voice = manager.session = object.__new__(core.OmniRealtimeClient)
    voice._connection_generation = 7
    gate = manager._multimodal_handoff_lock = asyncio.Lock()
    waiting = asyncio.Event()
    acquire = gate.acquire

    async def wait_for_gate():
        waiting.set()
        return await acquire()

    async def end(**kwargs):
        manager.session = None
        if change == "during_end":
            manager.session = offline
            manager._session_generation += 1
            manager.session_ready = True

    async def start(*args, **kwargs):
        manager.session = offline
        manager._session_generation += 1
        manager.session_ready = manager.is_active = True
        if change == "during_start":
            # Our start finished without publishing. A different operation
            # owns the installed client despite the matching task and epoch.
            manager._start_operation = SimpleNamespace(
                task=asyncio.current_task(), valid=True, generation=manager._session_generation,
            )
            manager._register_connection(offline).operation = object()

    manager.end_session = AsyncMock(side_effect=end)
    manager.start_session = AsyncMock(side_effect=start)
    picture = _png_b64(16, 16)
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(return_value=picture if valid else None))
    owner = {"request_id": "A", "_attachment_request_id": "old:A"}
    photo = {**owner, "input_type": "user_image", "data": picture}
    caption = {**owner, "input_type": "text", "data": "caption"}
    # If validation failed, the caption itself initiates the same handoff.
    if not valid:
        await manager.stream_data(photo)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        async with gate:
            monkeypatch.setattr(gate, "acquire", wait_for_gate)
            tasks.create_task(manager.stream_data(photo if valid else caption))
            await waiting.wait()
            if change in ("client", "reconnect", "restart"):
                _replace(manager, change)
            elif change == "offline":
                manager.session = offline
            if switch_socket:
                manager.websocket = _FakeConnectedWebSocket()
    if valid:
        await manager.stream_data(caption)

    assert manager._deferred_pending_input_flush_count == 0
    assert manager.end_session.await_count == int(change in (None, "during_end", "during_start"))
    assert manager.start_session.await_count == int(change in (None, "during_start"))
    assert len(offline.requests) == int(change is None)
    assert not offline._pending_images
    if change and not valid:
        assert [(m["data"], m["request_id"]) for m in original_socket.sent if m["type"] == "system"] == [
            ("turn abandoned", "A")
        ]
        if switch_socket:
            assert not manager.websocket.sent


@pytest.mark.parametrize("during", ["cleanup", "status", "terminal"])
async def test_detached_voice_stop_rechecks_a_new_start_before_its_client_is_published(during):
    manager = _manager()
    manager.session = None
    manager._close_independent_asr = AsyncMock()

    async def advance_generation(*args, **kwargs):
        manager._session_generation += 1

    hooks = {
        "cleanup": manager._close_independent_asr,
        "status": manager.send_status,
        "terminal": manager.send_session_ended_by_server,
    }
    hooks[during].side_effect = advance_generation
    assert not await manager.session_shutdown_coordinator.stop_detached_voice(
        failure_status={"code": "INTERNAL_UPDATE_FAILED"},
    )
    manager._close_independent_asr.assert_awaited_once_with(next_route_mode="blocked")
    assert manager.send_status.await_count == int(during != "cleanup")
    assert manager.send_session_ended_by_server.await_count == int(during == "terminal")
