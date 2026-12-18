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
"""Reply and tool dispatch share ownership across asynchronous handoffs."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core
from main_logic.session_state import SessionStateMachine


def _host():
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    manager.state = SessionStateMachine(lanlan_name="Lan")
    manager.lanlan_name = "Lan"
    manager.current_speech_id = "first"
    manager._tool_call_turn_ids = {}
    manager._user_turn_serial = 0
    return manager


def test_latest_reply_owns_continuation_when_old_callback_returns():
    manager = _host()
    component = manager.reply_turn_coordinator
    assert isinstance(component, core.ReplyTurnCoordinator)
    old = manager._begin_reply_turn(speech_id="first", request_id="old")
    current = manager._begin_reply_turn(speech_id="first", request_id="new")
    manager.current_speech_id = "second"
    manager._carry_reply_turn("first")
    manager._end_reply_turn(old)
    assert manager._open_reply_turn is component.open_reply is current
    assert old.speech_id == "first"
    assert current.speech_id == "second"
    assert manager._tool_continued_from is component.continuations
    assert manager._toolkit_turn_lineage("second") == ["second", "first"]
    manager._end_reply_turn(current)
    assert component.open_reply is None


def test_tool_continuation_history_is_bounded_and_per_manager():
    manager = _host()
    other = _host()
    for i in range(40):
        manager._remember_bounded("_tool_call_turn_ids", str(i), "user")
        manager._link_tool_continuation(str(i), str(i + 1))
    assert len(manager.reply_turn_coordinator.continuations) == 32
    assert manager._toolkit_turn_lineage("40") == [str(i) for i in range(40, 7, -1)]
    assert other._toolkit_turn_lineage("40") == ["40"]


@pytest.mark.asyncio
async def test_nested_setup_pays_deferred_completion_once_for_the_outer_owner():
    manager = _host()
    manager.is_active = True
    manager.session = object()
    coordinator = manager.reply_turn_coordinator
    coordinator.defer_wrap_up()
    assert manager._turn_wrap_up_owed

    async def finalize():
        assert coordinator.setup_depth == 0
        manager._turn_wrap_up_owed = False

    manager._finalize_turn_after_emit = AsyncMock(side_effect=finalize)

    async def inner():
        assert manager._reply_setup_depth == 2
        return "reply"

    async def outer():
        reply = await manager._with_owed_wrap_up_held(inner())
        manager._finalize_turn_after_emit.assert_not_awaited()
        return reply

    assert await manager._with_owed_wrap_up_held(outer()) == "reply"
    manager._finalize_turn_after_emit.assert_awaited_once_with()
    assert coordinator.setup_depth == 0
    assert not coordinator.wrap_up_owed


@pytest.mark.asyncio
async def test_tool_sync_binds_each_session_and_resolves_latest_handler():
    manager = _host()
    manager._tool_sync_lock = asyncio.Lock()
    tools = [object()]
    manager.tool_registry = SimpleNamespace(all=Mock(return_value=tools))
    live = SimpleNamespace(set_tool_call_handler=Mock(), set_tools=Mock())
    pending = SimpleNamespace(set_tool_call_handler=Mock(), set_tools=Mock())
    manager.session = live
    manager.pending_session = pending
    assert isinstance(manager.tool_dispatch_coordinator, core.ToolDispatchCoordinator)
    await manager._sync_tools_to_active_session()

    # The client on which the model issued a call stays its owner even
    # after a swap. Both callbacks must pick up a late handler override.
    manager.session = pending
    manager.pending_session = None
    manager._on_tool_call = AsyncMock()
    for session in (live, pending):
        session.set_tools.assert_called_once_with(tools)
        handler = session.set_tool_call_handler.call_args.args[0]
        call = object()
        await handler(call)
        manager._on_tool_call.assert_awaited_with(call, invoking_session=session)


def test_turn_carry_and_tool_continuation_keep_their_original_patch_points(monkeypatch):
    from main_logic.core import tool_calling
    from main_logic.toolkit import turn_check

    manager = _host()
    manager._begin_reply_turn(speech_id="first")
    manager.current_speech_id = "second"
    carry_reply = Mock()
    carry_tool = Mock()
    monkeypatch.setattr(turn_check, "carry_user_turn_serial", carry_reply)
    monkeypatch.setattr(tool_calling, "carry_user_turn_serial", carry_tool)

    manager._carry_reply_turn("first")
    carry_reply.assert_called_once_with(manager, "first", "second", pin_unknown=True)
    manager._tool_call_turn_ids["second"] = "user"
    manager._link_tool_continuation("second", "third")
    carry_tool.assert_called_once_with(manager, "second", "third", pin_unknown=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["SESSION_TURN_THRESHOLD", "SESSION_ARCHIVE_TRIGGER_TOKENS"])
async def test_renewal_reads_current_turn_and_context_limits(monkeypatch, limit):
    from main_logic.core import turn

    session = Mock(spec=core.OmniOfflineClient)
    session._conversation_history = []
    host = SimpleNamespace(
        lanlan_name="Lan", session=session, is_hot_swap_imminent=False,
        is_preparing_new_session=False, _session_turn_count=0,
        pending_session_warmed_up_event=None, pending_agent_callbacks=[],
        sync_message_queue=Mock(),
    )
    coordinator = core.ReplyTurnCoordinator.for_manager(host)
    monkeypatch.setattr(turn, "SESSION_TURN_THRESHOLD", 1)
    monkeypatch.setattr(turn, "SESSION_ARCHIVE_TRIGGER_TOKENS", 1)
    await coordinator._finalize_turn_after_emit()
    host.sync_message_queue.put.assert_not_called()

    monkeypatch.setattr(turn, limit, 0)
    boundary = Mock(return_value=SimpleNamespace(hex="renewal-id"))
    monkeypatch.setattr(turn, "uuid4", boundary)
    await coordinator._finalize_turn_after_emit()
    assert host.is_preparing_new_session
    boundary.assert_called_once_with()
    assert host._memory_summary_boundary_id == "renewal-id"
    host.sync_message_queue.put.assert_called_once_with({
        "type": "system", "data": "renew session", "boundary_id": host._memory_summary_boundary_id,
    })


@pytest.mark.asyncio
async def test_bound_dispatch_still_checks_mixin_tool_ownership(monkeypatch):
    from main_logic.core import tool_calling

    registry = Mock()
    registry.get.side_effect = AssertionError("bypassed the mixin hook")
    host = SimpleNamespace(tool_registry=registry, _is_screen_toolkit_call=lambda call: True)
    dispatcher = core.ToolDispatchCoordinator.for_manager(host)
    owner = Mock(side_effect=LookupError("stop before tool execution"))
    monkeypatch.setattr(tool_calling.ToolCallingMixin, "_held_by_builtin", staticmethod(owner))
    with pytest.raises(LookupError, match="stop before tool execution"):
        await dispatcher._on_tool_call(SimpleNamespace())
    owner.assert_called_once()
    assert owner.call_args.args[0] is registry


@pytest.mark.asyncio
async def test_wrap_up_waits_for_the_current_offline_client_type(monkeypatch):
    from main_logic.core import turn

    class BusyClient:
        is_idle = Mock(side_effect=[False, True])

    manager = _host()
    manager.session = BusyClient()
    manager.is_active = True
    manager._finalize_turn_after_emit = AsyncMock()
    manager._voice_turn_holds_owed_wrap_up = Mock(return_value=False)
    manager.reply_turn_coordinator.defer_wrap_up()
    monkeypatch.setattr(turn, "OmniOfflineClient", BusyClient)

    await manager._settle_owed_turn_wrap_up()
    manager._finalize_turn_after_emit.assert_not_awaited()
    assert manager._turn_wrap_up_owed
    await manager._settle_owed_turn_wrap_up()
    manager._finalize_turn_after_emit.assert_awaited_once_with()
    assert manager.session.is_idle.call_count == 2


def test_realtime_inject_uses_the_dispatch_facade_client_type(monkeypatch):
    from main_logic.core import tool_calling

    class InjectingClient:
        _proactive_inject_awaiting_outcome = True

    manager = _host()
    manager.session = InjectingClient()
    dispatch = manager.tool_dispatch_coordinator
    assert dispatch._toolkit_turn_owner("first") == "user"
    monkeypatch.setattr(tool_calling, "OmniRealtimeClient", InjectingClient)
    assert dispatch._toolkit_turn_owner("first") == "her"
