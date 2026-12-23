"""Role action snapshots across live socket reuse and input handover."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import runtime
from tests.unit.test_installed_work import _say
from tests.unit.test_terminal_control import (
    _LiveSocket, _Manager, _close, _connect, _hand_over, _two_terminals, _until,
)


@pytest.fixture(autouse=True)
def _isolate_terminals():
    from main_routers import terminal_control

    terminal_control.reset_for_tests()
    yield
    terminal_control.reset_for_tests()


def _manager():
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager.is_active = manager.is_starting = False
    manager.shutdown = lambda: runtime.retire(manager)
    runtime.get_runtime(manager)
    return manager


def _quiet(socket):
    return [frame["quiet"] for frame in socket.frames() if frame.get("type") == "role_action_state"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_settings_refresh_resets_inherited_socket_without_another_command(monkeypatch, enabled):
    from app.main_server import character_runtime as cr, voice_identity_runtime

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    old = _manager()
    socket = old.websocket = _LiveSocket()
    if enabled:
        _say(old._role_runtime, "/neko work")
        await _until(lambda: _quiet(socket) == [True])

    slot = SimpleNamespace(
        session_manager=old, websocket_lock=old.websocket_lock,
        sync_message_queue=asyncio.Queue(), sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(cr.role_state, "Lan", slot)
    monkeypatch.setattr(cr, "character_prompt", {"Lan": "prompt"})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(cr.core, "LLMSessionManager", lambda *_: _manager())
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_: None)
    try:
        await cr._init_character_resources("Lan", is_new_character=False)
        current = slot.session_manager
        assert current is not old and current.websocket is socket
        assert _quiet(socket) == ([True, False] if enabled else [])
        if enabled:
            _say(current._role_runtime, "/neko leisure")
            await asyncio.sleep(0)
            assert _quiet(socket) == [True, False]
    finally:
        await runtime.close_all([old, slot.session_manager])


@pytest.mark.asyncio
@pytest.mark.parametrize("work_mode", [False, True])
async def test_handover_rechecks_pause_expired_during_reload(monkeypatch, work_mode):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _manager()
    owner = manager._role_runtime
    work = owner.component("work")
    now = 0
    work.clock = lambda: now
    _, _, first, task, reader, reader_task = await _two_terminals(monkeypatch, manager)
    try:
        if work_mode:
            _say(owner, "/neko work")
        _say(owner, "/neko proactive pause")
        await _until(lambda: _quiet(reader) == [False, True])

        manager._reload_pending = True
        manager.websocket = None
        now = 90
        work._quiet_wake._run()
        assert work._quiet_wake is None
        await _hand_over(first, reader)
        assert manager.websocket is reader and not manager._reload_pending
        assert _quiet(reader) == [False, True, work_mode]
    finally:
        await _close((first, task), (reader, reader_task))
        await owner.aclose()


@pytest.mark.asyncio
async def test_reloading_reader_does_not_unmute_and_promotion_restores_wake(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _manager()
    owner = manager._role_runtime
    work = owner.component("work")
    now = 0
    work.clock = lambda: now
    _, _, first, task, reader, reader_task = await _two_terminals(monkeypatch, manager)
    sockets = [(first, task), (reader, reader_task)]
    try:
        _say(owner, "/neko proactive pause")
        await _until(lambda: _quiet(reader) == [False, True])
        old_wake = work._quiet_wake
        manager._reload_pending = True
        manager.websocket = None
        fresh = _LiveSocket("tid-c", "pid-c")
        sockets.append((fresh, _connect(fresh)))
        await _until(lambda: fresh.control("role"))
        assert False not in _quiet(fresh)
        now = 30
        await _hand_over(first, fresh)
        assert _quiet(fresh) == [True]
        assert old_wake.cancelled()
        now = 90
        work._quiet_wake._run()
        await _until(lambda: _quiet(fresh) == [True, False])
    finally:
        await _close(*sockets)
        await owner.aclose()
