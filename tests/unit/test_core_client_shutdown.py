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


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [True, False])
@pytest.mark.parametrize("reconnected", [False, True])
async def test_swap_close_generation_change_distinguishes_dead_source_from_reconnect(cancelled, reconnected):
    from tests.unit.test_hot_swap_cancellation import (
        _FakeSession, _drain_task, _make_fake_realtime_session, _make_swap_manager,
    )

    host = _make_swap_manager()
    old = host.session = _make_fake_realtime_session("source")
    candidate = host.pending_session = _FakeSession("target")
    old._connection_generation = 10
    host._reconcile_independent_asr_after_core_change = AsyncMock()
    close = old.close
    host.is_hot_swap_imminent = host.is_active = True
    host.pending_agent_callbacks = []
    host.send_status = AsyncMock()
    successor_socket = object()

    async def close_and_advance():
        await close()
        old._connection_generation += 1
        if reconnected:
            old.ws = successor_socket
            old.closed = False
        if cancelled:
            host.final_swap_task.cancel()

    old.close = close_and_advance
    try:
        swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
        await swap
        assert old._connection_generation == 11
        assert candidate.closed == (cancelled or reconnected)
        host.send_status.assert_not_awaited()
        if reconnected:
            assert host.session is old and host.is_active
            assert old.ws is successor_socket and not old.closed
            assert host.message_handler_task is None
        elif cancelled:
            assert old.ws is None and host.session is None
            assert not host.is_active and host.message_handler_task is None
        else:
            assert host.session is candidate and host.is_active
            assert host.message_handler_task is not None
    finally:
        await _drain_task(host.message_handler_task)


def _swap_with_real_retirement():
    from tests.unit.test_hot_swap_cancellation import (
        _extra_entry, _make_fake_realtime_session, _make_swap_manager, _passive_callback,
    )
    from tests.unit.test_session_handoff_lifecycle import make_manager

    host = make_manager()
    for name, value in vars(_make_swap_manager()).items():
        if not hasattr(host, name):
            setattr(host, name, value)
    host.session.allow_close.set()
    target = host.pending_session = _make_fake_realtime_session("target")
    target.supports_separate_passive_swap_prime = lambda: True
    target._connection_generation = 1
    host.is_active = host.is_hot_swap_imminent = host.session_ready = True
    host.pending_agent_callbacks = []
    host._reconcile_independent_asr_after_core_change = AsyncMock()
    host._sync_tools_to_active_session = AsyncMock()
    host._flush_hot_swap_audio_cache = AsyncMock()
    host._prime_late_next_session_context_after_swap = AsyncMock(return_value=0)
    host._normalize_context_text_for_source = lambda _source, text: text
    host._schedule_callback_task_outcome_commit = Mock()
    extra = _extra_entry("announcement", "task complete")
    passive = dict(_passive_callback("background update"), _callback_delivery_id="context")
    host.pending_extra_replies = [extra]
    host.pending_agent_callbacks = [passive]
    return host, target, extra, passive


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_accepted_end_owns_promoted_slot_before_its_cleanup_task_runs(fail):
    from tests.unit.test_hot_swap_cancellation import _drain_task

    host, target, extra, passive = _swap_with_real_retirement()
    ending = None

    async def end_during_route_change():
        nonlocal ending
        ending = host.request_end_session(by_server=True, expected_session=target)
        if fail:
            raise RuntimeError("route error")

    host._apply_pending_tts_route_after_swap = end_during_route_change
    try:
        swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
        await swap
        assert ending is not None
        await asyncio.wait_for(asyncio.shield(ending), 2)
        assert host.session is None and not host.is_active and target.closed
        assert host.message_handler_task is None
        host.send_status.assert_not_awaited()
        assert host.pending_extra_replies == [extra]
        assert host.pending_agent_callbacks == [passive]
    finally:
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_path", [
    "end", "preserve_input", "reset", "success", "surviving", "successor", "reconnect", "new_generation",
])
async def test_swap_returns_only_unspoken_entries_from_its_own_promotion(exit_path):
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _drain_task

    host, target, extra, passive = _swap_with_real_retirement()
    promoted = asyncio.Event()
    release = asyncio.Event()

    async def route_change():
        promoted.set()
        await release.wait()
        if exit_path == "surviving":
            raise RuntimeError("route error")

    host._apply_pending_tts_route_after_swap = route_change
    swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
    try:
        await asyncio.wait_for(promoted.wait(), 5)
        assert host.session is target
        assert not host.pending_extra_replies and not host.pending_agent_callbacks
        if exit_path in ("end", "preserve_input"):
            if exit_path == "preserve_input":
                # Realtime to Offline keeps inputs buffered during teardown.
                buffered = {"input_type": "text", "data": "next input"}
                expected = [*host.pending_input_data, buffered]
                host.pending_input_data.append(buffered)
                await asyncio.wait_for(host.end_session(
                    by_server=True, reset_starting_count=False, preserve_pending_input=True,
                ), 3)
                assert host.pending_input_data == expected
            else:
                await asyncio.wait_for(host.end_session(by_server=True, expected_session=target), 3)
            assert host.session is None and target.closed and not host.is_active
            assert host.message_handler_task is None
            host.send_status.assert_not_awaited()
        elif exit_path == "reset":
            await host._reset_preparation_state(clear_main_cache=True)
        elif exit_path in ("success", "surviving"):
            release.set()
        else:
            if exit_path == "successor":
                host.session = _FakeSession("same generation successor")
            elif exit_path == "reconnect":
                target._connection_generation += 1
            else:
                host._session_generation += 1
                host.session = None
            swap.cancel()
        await asyncio.wait_for(swap, 3)
        if exit_path == "success":
            # Later teardown of an already completed swap must not replay it.
            await asyncio.wait_for(host.end_session(by_server=True, expected_session=target), 3)
        if exit_path in ("end", "preserve_input", "reset"):
            assert host.pending_extra_replies == [extra] and host.pending_extra_replies[0] is extra
            assert host.pending_agent_callbacks == [passive] and host.pending_agent_callbacks[0] is passive
        else:
            assert not host.pending_extra_replies and not host.pending_agent_callbacks
    finally:
        release.set()
        await _drain_task(swap)
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["queued_again", "consumed", "retracted", "voice_committed"])
async def test_retiring_swap_does_not_duplicate_entries_changed_during_promotion(change):
    from main_logic.proactive_delivery import DELIVERY_RETRACTED_KEY, VOICE_DELIVERY_COMMITTED_KEY

    host, target, extra, passive = _swap_with_real_retirement()
    paired = {"_callback_delivery_id": extra["_callback_delivery_id"]}
    host.pending_agent_callbacks.append(paired)
    ending = None
    newer_extra = dict(extra, summary="new announcement")
    newer_passive = dict(passive, summary="new background")

    async def change_queue_and_end():
        nonlocal ending
        if change == "queued_again":
            host.pending_extra_replies.append(newer_extra)
            host.pending_agent_callbacks.append(newer_passive)
        elif change == "consumed":
            host.pending_agent_callbacks.remove(paired)
        else:
            key = DELIVERY_RETRACTED_KEY if change == "retracted" else VOICE_DELIVERY_COMMITTED_KEY
            paired[key] = passive[key] = True
        ending = host.request_end_session(by_server=True, expected_session=target)

    host._apply_pending_tts_route_after_swap = change_queue_and_end
    swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
    await asyncio.wait_for(swap, 3)
    assert ending is not None
    await asyncio.wait_for(asyncio.shield(ending), 3)
    if change == "queued_again":
        assert host.pending_extra_replies == [newer_extra]
        assert host.pending_agent_callbacks == [paired, newer_passive]
    elif change == "consumed":
        assert host.pending_agent_callbacks == [passive]
        assert not host.pending_extra_replies
    else:
        assert passive not in host.pending_agent_callbacks
        assert not host.pending_extra_replies


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["end", "reset"])
async def test_end_during_recovery_notification_returns_unspoken_entries_once(stop, monkeypatch):
    from main_logic.core import live_swap

    delivery = Mock()
    monkeypatch.setattr(live_swap, "schedule_passive_delivery", delivery)
    host, target, extra, passive = _swap_with_real_retirement()
    notifying = asyncio.Event()

    async def status(_message):
        notifying.set()
        await asyncio.Event().wait()

    host.send_status = status
    host._apply_pending_tts_route_after_swap = AsyncMock(side_effect=RuntimeError("route error"))
    swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
    try:
        await asyncio.wait_for(notifying.wait(), 3)
        if stop == "end":
            await asyncio.wait_for(host.end_session(by_server=True, expected_session=target), 3)
            assert target.closed
        else:
            await host._reset_preparation_state(clear_main_cache=True)
        assert swap.cancelled() and host.message_handler_task is None
        delivery.assert_not_called()
        assert host.pending_extra_replies == [extra]
        assert host.pending_agent_callbacks == [passive]
    finally:
        if not swap.done():
            swap.cancel()
        await asyncio.gather(swap, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("takeover", [
    "new_start", "reconnect", "listener", "operation", "pending", "before_promote", "normal_return",
])
async def test_swap_does_not_adopt_winner_installed_before_await_returns(takeover):
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _drain_task, _make_swap_manager

    host = _make_swap_manager()
    source = host.session = _FakeSession("source")
    target = host.pending_session = _FakeSession("target")
    target._connection_generation = 1
    winner = _FakeSession("winner") if takeover in ("new_start", "before_promote", "normal_return") else target
    successor_pending = _FakeSession("next")
    host.is_active = host.is_hot_swap_imminent = True
    host.pending_agent_callbacks = []
    host.send_status = AsyncMock()
    listener = asyncio.create_task(winner.handle_messages()) if takeover == "listener" else None

    async def take_over():
        if takeover in ("new_start", "before_promote", "normal_return"):
            host._session_generation += 1
            host.session = winner
        elif takeover == "reconnect":
            target._connection_generation += 1
        elif takeover == "operation":
            host._start_operation = object()
        host.message_handler_task = listener
        if takeover in ("new_start", "before_promote", "normal_return", "pending"):
            host.pending_session = successor_pending
        host.message_cache_for_new_session = ["successor"]
        if takeover != "normal_return":
            raise RuntimeError("late failure")

    if takeover == "before_promote":
        host._inject_pending_user_directives = take_over
    else:
        host._apply_pending_tts_route_after_swap = take_over
    try:
        swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
        await swap
        assert host.session is winner and host.is_active and not winner.closed
        assert source.closed == (takeover != "before_promote")
        if takeover in ("new_start", "before_promote", "normal_return", "pending"):
            assert host.pending_session is successor_pending and not successor_pending.closed
        assert host.message_cache_for_new_session == ["successor"]
        assert host.message_handler_task is listener
        assert listener is None or not listener.done()
        host.send_status.assert_not_awaited()
    finally:
        await _drain_task(host.message_handler_task)
        await _drain_task(listener)


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["abort", "status"])
async def test_cancel_during_recovery_cannot_strand_a_private_candidate(during):
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _make_swap_manager
    from tests.unit.test_voice_activation_lifecycle_swap import _install_activation_handoff

    host = _make_swap_manager()
    source = host.session = _FakeSession("source")
    target = host.pending_session = _FakeSession("target")
    host.pending_agent_callbacks = []
    host.is_hot_swap_imminent = host.is_active = True
    _install_activation_handoff(host, source, target, [])
    source.close = AsyncMock(side_effect=RuntimeError("close error"))
    closed = asyncio.Event()
    target.close = AsyncMock(side_effect=closed.set)
    suspended = asyncio.Event()

    async def block(*args, **kwargs):
        suspended.set()
        await asyncio.Event().wait()

    if during == "abort":
        host._abort_voice_activation_handoff = block
    else:
        host.send_status = block
    swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
    try:
        await asyncio.wait_for(suspended.wait(), timeout=2)
        assert host.pending_session is None
        swap.cancel()
        with pytest.raises(asyncio.CancelledError):
            await swap
        await asyncio.wait_for(closed.wait(), timeout=1)
        target.close.assert_awaited_once()
    finally:
        if not swap.done():
            swap.cancel()
        await asyncio.gather(swap, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True])
async def test_rejected_media_close_distinguishes_dead_client_from_native_reconnect(reconnect):
    from tests.unit.test_hot_swap_cancellation import _drain_task, _make_fake_realtime_session, _make_swap_manager

    host = _make_swap_manager()
    host._init_asr_runtime_state()
    host._init_session_lifecycle_state()
    target = host.session = _make_fake_realtime_session("promoted")
    target._connection_generation = 1
    host.is_active = True
    host._close_independent_asr = AsyncMock()
    host.send_session_ended_by_server = AsyncMock()
    host.send_status = AsyncMock()
    host._reset_preparation_state = AsyncMock()
    listener = host.message_handler_task = asyncio.create_task(asyncio.sleep(0))
    await listener
    close = target.close
    closing = asyncio.Event()
    attached = asyncio.Event()
    finish_connect = asyncio.Event()
    successor = object()

    async def close_old():
        await close()
        if reconnect:
            closing.set()
            await attached.wait()
        else:
            target._connection_generation += 1

    async def connect(_instructions, *, native_audio):
        await closing.wait()
        target.ws = successor
        target.closed = False
        target._connection_generation += 1
        attached.set()
        await finish_connect.wait()

    target.close = close_old
    target.connect = connect
    output = target.on_text_delta = AsyncMock()
    host._bind_owned_output_callbacks(target)
    host._register_connection(target)
    reconnecting = None
    if reconnect:
        host._asr_route_mode = "native"
        host._voice_lease_owner = "core"
        host._voice_input_accepts_pcm = Mock(return_value=True)
        host._voice_session_activation_factory = object()
        generation = host._capture_voice_session_activation_generation()
        host._voice_session_activation_runtime = SimpleNamespace(generation=generation)
        await host.handle_connection_error('{"code":"API_IDLE_TIMEOUT"}', expected_session=target)
        reconnecting = asyncio.create_task(host._reconnect_native_voice_session_for_activation(generation, None))

    try:
        await host.session_shutdown_coordinator.retire_rejected_media(
            target, listener, {}, handoff_ticket=None, start_timeout=2,
        )
        assert target._connection_generation == 2
        if reconnect:
            assert host.session is target and host.is_active and target.ws is successor
            assert host.message_handler_task is listener
            host._close_independent_asr.assert_not_awaited()
            host.send_status.assert_not_awaited()
            host.send_session_ended_by_server.assert_not_awaited()
            host._reset_preparation_state.assert_not_awaited()
            finish_connect.set()
            assert await asyncio.wait_for(reconnecting, 2)
            assert host.message_handler_task is not listener
            await target.on_text_delta("ready")
            output.assert_awaited_once_with("ready")
            await host._close_owned_session(target)
            assert target.ws is None and target.closed
        else:
            assert host.session is None and not host.is_active and host.message_handler_task is None
            host._close_independent_asr.assert_awaited_once_with(next_route_mode="blocked")
            host.send_session_ended_by_server.assert_awaited_once()
    finally:
        finish_connect.set()
        await _drain_task(reconnecting)
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_rejected_media_cannot_close_a_reconnected_client_during_listener_stop():
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _drain_task, _make_swap_manager

    host = _make_swap_manager()
    host._init_session_lifecycle_state()
    promoted = host.session = _FakeSession("promoted")
    promoted._connection_generation = 1
    host.is_active = True
    started = asyncio.Event()

    async def receive():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            promoted._connection_generation += 1
            host.message_handler_task = asyncio.create_task(promoted.handle_messages())

    old = host.message_handler_task = asyncio.create_task(receive())
    try:
        await started.wait()
        await host.session_shutdown_coordinator.retire_rejected_media(
            promoted, old, {}, handoff_ticket=None, start_timeout=1,
        )
        assert old.done() and host.message_handler_task is not old
        assert host.session is promoted and not promoted.closed
        assert not host.message_handler_task.done()
    finally:
        await _drain_task(old)
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["abort", "status", "cleanup", "reset", "cancel_cleanup", "reconnect"])
async def test_failed_swap_cannot_reset_or_restart_a_successor(during):
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _drain_task, _make_swap_manager
    from tests.unit.test_voice_activation_lifecycle_swap import _install_activation_handoff

    host = _make_swap_manager()
    source, target, winner = (_FakeSession(name) for name in ("source", "target", "winner"))
    host.session, host.pending_session = source, target
    host.is_active = host.is_hot_swap_imminent = True
    host.pending_agent_callbacks = []
    successor_pending = _FakeSession("next")
    target._connection_generation = 1

    async def take_over(*args, **kwargs):
        if during == "reconnect":
            target._connection_generation += 1
        else:
            host.session = winner
        host.pending_session = successor_pending
        host.message_handler_task = None

    # The replacement has just been published. Let a new start or a reconnect
    # win during each recovery await, before it installs its own listener.
    if during == "abort":
        _install_activation_handoff(host, source, target, [])
        host._abort_voice_activation_handoff = AsyncMock(side_effect=take_over)
    failure = asyncio.CancelledError() if during == "cancel_cleanup" else RuntimeError("route error")
    host._apply_pending_tts_route_after_swap = AsyncMock(side_effect=failure)
    host.send_status = AsyncMock(side_effect=take_over if during in ("status", "reconnect") else None)
    host._cleanup_pending_session_resources = AsyncMock(
        side_effect=take_over if during in ("cleanup", "cancel_cleanup") else None,
    )
    host._reset_preparation_state = AsyncMock(side_effect=take_over if during == "reset" else None)

    try:
        await host._perform_final_swap_sequence()
        host._apply_pending_tts_route_after_swap.assert_awaited_once()
        assert host.session is (target if during == "reconnect" else winner)
        assert host.pending_session is successor_pending
        assert host.message_handler_task is None
        assert host.is_active and not winner.closed and not successor_pending.closed
        if during in ("abort", "cancel_cleanup"):
            host.send_status.assert_not_awaited()
        if during in ("abort", "status", "reconnect"):
            host._cleanup_pending_session_resources.assert_not_awaited()
        if during != "reset":
            host._reset_preparation_state.assert_not_awaited()
    finally:
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
async def test_recovered_promoted_listener_still_schedules_live_delivery(monkeypatch):
    from main_logic.core import live_swap
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _drain_task, _make_swap_manager

    host = _make_swap_manager()
    host.session = _FakeSession("source")
    target = host.pending_session = _FakeSession("target")
    host.pending_agent_callbacks = []
    host.is_active = host.is_hot_swap_imminent = True
    host._apply_pending_tts_route_after_swap = AsyncMock(side_effect=RuntimeError("route error"))
    delivery = Mock()
    monkeypatch.setattr(live_swap, "schedule_passive_delivery", delivery)
    try:
        await host._perform_final_swap_sequence()
        assert host.session is target and not target.closed
        assert host.message_handler_task is not None and not host.message_handler_task.done()
        delivery.assert_called_once_with(host)
    finally:
        await _drain_task(host.message_handler_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["reconnect", "cancelled", "new_start", "new_generation", "new_pending"])
@pytest.mark.parametrize("delivery", ["openai_live", "primed", "removed_elsewhere"])
async def test_live_delivery_after_promoted_listener_reconnect(monkeypatch, outcome, delivery):
    from main_logic.core import live_swap
    from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, SWAP_PRIME_DELIVERY_CLAIM_KEY
    from tests.unit.test_hot_swap_cancellation import _drain_task, _passive_callback

    host, target, extra, _ = _swap_with_real_retirement()
    ack = asyncio.get_running_loop().create_future()
    paired = {"_callback_delivery_id": extra["_callback_delivery_id"], DELIVERY_ACK_FUTURE_KEY: ack}
    host.pending_agent_callbacks = [paired]
    late = _passive_callback("late update")
    host._fire_task = asyncio.create_task
    # Only OpenAI Live supports the silent writer. Its active notices
    # stay queued, whereas other clients prime the selected announcement.
    openai_live = delivery == "openai_live"
    target._is_openai_live = openai_live
    target.silent_context_token_limit = 1024 if openai_live else None
    target.waiting_for_voice_activation = target.pending_passive_wake = False
    stage = AsyncMock(return_value=[late])
    monkeypatch.setattr(live_swap, "stage_passive_context", stage)

    if delivery == "removed_elsewhere":
        prime = target.prime_context

        async def drain_during_prime(*args, **kwargs):
            await prime(*args, **kwargs)
            host.pending_extra_replies.clear()

        target.prime_context = drain_during_prime

    async def reconnect_during_flush():
        host.pending_agent_callbacks.append(late)
        live_swap.schedule_passive_delivery(host)
        target._connection_generation += 1
        target.ws = object()
        await host._restart_message_handler_after_session_reconnect(target)
        if outcome == "cancelled":
            raise asyncio.CancelledError
        if outcome == "new_start":
            host._start_operation = object()
        elif outcome == "new_generation":
            host._session_generation += 1
        elif outcome == "new_pending":
            host.pending_session = object()

    host._flush_hot_swap_audio_cache = reconnect_during_flush
    try:
        swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
        await asyncio.wait_for(swap, 3)
        writer = getattr(target, "_passive_delivery_task", None)
        if writer is not None:
            await asyncio.wait_for(writer, 3)
        assert host.session is target and not host.message_handler_task.done()
        assert SWAP_PRIME_DELIVERY_CLAIM_KEY not in paired
        if outcome == "reconnect" and openai_live:
            stage.assert_awaited_once()
            assert host.pending_extra_replies == [extra]
            assert host.pending_agent_callbacks == [paired]
            assert not ack.done()
        elif outcome == "reconnect" and delivery == "primed":
            stage.assert_not_awaited()
            assert any(not skipped for _, skipped in target.prime_calls)
            assert host.pending_extra_replies == []
            assert host.pending_agent_callbacks == [late]
            assert ack.result() is True
        else:
            stage.assert_not_awaited()
            assert host.pending_agent_callbacks == [paired, late]
            assert not ack.done()
    finally:
        await _drain_task(host.message_handler_task)


@pytest.mark.parametrize("outcome", ["promoted", "cancelled", "superseded"])
def test_live_passive_delivery_runs_after_swap_claims_are_released(monkeypatch, outcome):
    from main_logic.core import live_swap
    from main_logic.proactive_delivery import SWAP_PRIME_DELIVERY_CLAIM_KEY
    from tests.unit.test_hot_swap_cancellation import _make_swap_manager

    host = _make_swap_manager()
    owner = host.session_shutdown_coordinator
    replacement = object()
    host.session = object() if outcome == "superseded" else replacement
    host.is_hot_swap_imminent = True
    host._purge_undeliverable_callbacks = Mock()
    extra, passive = ({SWAP_PRIME_DELIVERY_CLAIM_KEY: True} for _ in range(2))

    def schedule(manager):
        assert manager is host and not host.is_hot_swap_imminent
        assert not extra and not passive
        host._purge_undeliverable_callbacks.assert_called_once_with()

    # A patch installed after the shutdown coordinator is bound must still win.
    delivery = Mock(side_effect=schedule)
    monkeypatch.setattr(live_swap, "schedule_passive_delivery", delivery)
    owner.finish_hot_swap(
        replacement, cancelled=outcome == "cancelled",
        selected_extras=[], extra_callbacks=[], claimed_extras=[extra], passive_selection=[passive],
    )
    assert not extra and not passive and not host.is_hot_swap_imminent
    if outcome == "promoted":
        delivery.assert_called_once_with(host)
    else:
        delivery.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "provider_error", "unexpected_error", "cancel"])
async def test_source_reconnect_during_final_prime_cannot_replay_the_same_candidate(outcome):
    from datetime import datetime, timedelta

    from tests.unit.test_hot_swap_cancellation import (
        _FakeSession, _drain_task, _make_fake_realtime_session, _make_swap_manager,
    )

    host = _make_swap_manager()
    host._init_asr_runtime_state()
    host._voice_lease_owner = "core"
    host._ingress_token_matches = Mock(return_value=True)
    host._begin_core_multimodal_turn = Mock()
    host.handle_new_message = AsyncMock()
    host.is_active = host.is_preparing_new_session = True
    host.pending_agent_callbacks = []
    host.pending_session_warmed_up_event = asyncio.Event()
    host.pending_session_warmed_up_event.set()
    source = host.session = _make_fake_realtime_session("source")
    source._is_gemini = True
    source._connection_generation = 1
    source._ensure_turn_admission_lock = asyncio.Lock
    source.bind_external_turn_pause_guard = Mock(return_value=False)
    source._start_gemini_external_submit_quarantine = Mock()
    source._cancel_gemini_proactive_submit = AsyncMock()
    source._await_gemini_proactive_quarantine = AsyncMock()
    source.note_user_turn_started = Mock()
    source.handle_interruption = AsyncMock()
    old_listener = host.message_handler_task = asyncio.create_task(source.handle_messages())
    target = host.pending_session = _FakeSession("pending")
    cache = host.message_cache_for_new_session = [{"role": "Master", "text": "delta"}]
    host._convert_cache_to_str = Mock(return_value="delta")
    priming = asyncio.Event()
    release = asyncio.Event()

    async def reconnect():
        source._connection_generation += 1

    async def prime(text, *, skipped):
        target.prime_calls.append((text, skipped))
        priming.set()
        await release.wait()
        if outcome == "provider_error":
            raise RuntimeError("prime failed")
        if outcome == "unexpected_error":
            raise ValueError("invalid provider data")

    source._await_gemini_external_quarantine = reconnect
    target.prime_context = prime
    try:
        await host._finalize_turn_after_emit()
        swap = host.final_swap_task
        await asyncio.wait_for(priming.wait(), 3)
        token = SimpleNamespace(ingress=SimpleNamespace(session_epoch=1), turn_id=1)
        assert await host._prepare_core_voice_turn(token, session_ref=source)
        listener = host.message_handler_task
        assert old_listener.done() and listener is not old_listener
        cache.append({"role": "Master", "text": "late"})
        if outcome == "cancel":
            swap.cancel()
        release.set()
        await asyncio.wait_for(swap, 3)
        host.summary_triggered_time = datetime.now() - timedelta(seconds=20)
        host._background_prepare_pending_session = AsyncMock()
        await host._finalize_turn_after_emit()
        if host.background_preparation_task is not None:
            await host.background_preparation_task
        host._background_prepare_pending_session.assert_awaited_once()
        if host.final_swap_task is not None:
            await asyncio.wait_for(host.final_swap_task, 3)
        assert len(target.prime_calls) == 1 and "delta" in target.prime_calls[0][0]
        assert target.closed and host.pending_session is None
        assert host.session is source and not source.closed
        assert host.message_handler_task is listener and not listener.done()
        assert host.message_cache_for_new_session is cache and len(cache) == 2
    finally:
        release.set()
        await _drain_task(host.final_swap_task)
        await _drain_task(host.message_handler_task)
        await _drain_task(old_listener)


@pytest.mark.asyncio
@pytest.mark.parametrize("takeover", ["candidate", "reconnect", "promoted", "preparation"])
async def test_late_prime_cannot_close_or_signal_a_successor(takeover):
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _make_swap_manager

    host = _make_swap_manager()
    host.session = _FakeSession("source")
    candidate = host.pending_session = _FakeSession("candidate")
    candidate._connection_generation = 1
    host.pending_agent_callbacks = []
    host.is_hot_swap_imminent = host.is_active = True
    warmed = host.pending_session_warmed_up_event = asyncio.Event()
    warmed.set()
    complete = host.pending_session_final_prime_complete_event = asyncio.Event()
    current = _FakeSession("successor") if takeover == "candidate" else candidate

    async def take_over(*_args, **_kwargs):
        if takeover == "candidate":
            host.pending_session = current
        elif takeover == "reconnect":
            candidate._connection_generation += 1
        elif takeover == "promoted":
            host.session, host.pending_session = candidate, None
        else:
            host.pending_session_final_prime_complete_event = asyncio.Event()
        host.message_cache_for_new_session = [{"role": "Master", "text": "late"}]

    candidate.prime_context = take_over
    await host._perform_final_swap_sequence()
    assert not candidate.closed and not current.closed
    assert host.pending_session is (None if takeover == "promoted" else current)
    assert host.pending_session_warmed_up_event is warmed and warmed.is_set()
    assert not complete.is_set() and not host.pending_session_final_prime_complete_event.is_set()
    assert host.message_cache_for_new_session == [{"role": "Master", "text": "late"}]


@pytest.mark.asyncio
async def test_end_accepted_during_rejected_media_close_owns_the_terminal_notification(monkeypatch):
    host, target, _, _ = _swap_with_real_retirement()
    host._init_session_lifecycle_state()
    host.session, host.pending_session = target, None
    host.send_session_ended_by_server = AsyncMock()
    host._close_independent_asr = AsyncMock()
    listener = host.message_handler_task = asyncio.create_task(target.handle_messages())
    shutdown = host.session_shutdown_coordinator
    close = shutdown.retire_replacement_session
    ending = None

    async def close_then_end(self, *args, **kwargs):
        nonlocal ending
        await close(*args, **kwargs)
        ending = host.request_end_session(by_server=True, expected_session=target)

    monkeypatch.setattr(type(shutdown), "retire_replacement_session", close_then_end)
    await shutdown.retire_rejected_media(target, listener, {}, handoff_ticket=None, start_timeout=1)
    assert ending is not None
    await asyncio.wait_for(ending, 3)
    assert host.session is None and host.message_handler_task is None and target.closed
    host.send_status.assert_not_awaited()
    host.send_session_ended_by_server.assert_not_awaited()


@pytest.mark.asyncio
async def test_manual_renewal_does_not_retry_a_retired_warmup_after_reconnect():
    from tests.unit.test_hot_swap_cancellation import _FakeSession, _make_swap_manager

    host = _make_swap_manager()
    source = host.session = _FakeSession("source")
    source._connection_generation = 1
    candidate = _FakeSession("candidate")
    host.pending_agent_callbacks = []
    host.is_active = True
    host._can_release_proactive = Mock(return_value=True)
    host._wait_queued_memory_writes = AsyncMock(return_value=True)
    host._perform_final_swap_sequence = AsyncMock(wraps=host._perform_final_swap_sequence)

    async def prepare(*args, **kwargs):
        host.pending_session = candidate
        host.pending_session_warmed_up_event.set()

    async def reconnect_during_prime(*args, **kwargs):
        source._connection_generation += 1
        host.message_cache_for_new_session = [{"role": "Master", "text": "late"}]
        raise RuntimeError("prime failed after source reconnect")

    host._background_prepare_pending_session = prepare
    candidate.prime_context = reconnect_during_prime
    assert not await host.renew_session_now(wait_seconds=1.5)
    assert candidate.closed and host.pending_session is None
    host._perform_final_swap_sequence.assert_awaited_once()
    assert host.message_cache_for_new_session == [{"role": "Master", "text": "late"}]


@pytest.mark.asyncio
async def test_reconnected_promotion_does_not_retry_an_empty_warmed_slot_on_next_turn():
    from tests.unit.test_hot_swap_cancellation import _drain_task

    host, target, _, _ = _swap_with_real_retirement()
    host.pending_extra_replies = []
    host.pending_agent_callbacks = []
    host.is_preparing_new_session = True
    host.summary_triggered_time = None
    host.pending_session_warmed_up_event = asyncio.Event()
    host.pending_session_warmed_up_event.set()
    late = [{"role": "Master", "text": "next input"}]
    listener = None

    async def reconnect_during_route_change():
        nonlocal listener
        target._connection_generation += 1
        await host._restart_message_handler_after_session_reconnect(target)
        listener = host.message_handler_task
        host.message_cache_for_new_session = late

    host._apply_pending_tts_route_after_swap = reconnect_during_route_change
    try:
        swap = host.final_swap_task = asyncio.create_task(host._perform_final_swap_sequence())
        await asyncio.wait_for(swap, 3)
        assert host.session is target and host.pending_session is None
        assert listener is not None and host.message_handler_task is listener and not listener.done()
        await host._finalize_turn_after_emit()
        if host.final_swap_task is not None:
            await asyncio.wait_for(host.final_swap_task, 3)
        assert host.message_cache_for_new_session is late
        assert host.message_handler_task is listener and not listener.done()
        host.send_status.assert_not_awaited()
    finally:
        await _drain_task(host.message_handler_task)
