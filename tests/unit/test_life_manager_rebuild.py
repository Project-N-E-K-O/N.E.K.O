"""A settings save can rebuild an idle role without reconnecting its controlling page."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import install_work, runtime
from main_routers import shared_state, terminal_control, websocket_router
from tests.unit.test_terminal_control import (
    _LiveSocket, _Manager, _close, _connect, _hand_over, _install, _until,
)
from utils import preferences
from utils.visit_route_state import VISIT_SOCKET_BOUND_ATTR

pytestmark = pytest.mark.asyncio


def _views(socket):
    return [frame for frame in socket.frames() if frame.get("type") == "life_surface"]


async def _action(socket, op, revision=None):
    count = len(_views(socket))
    socket.push({"action": "life_surface", "op": op, "revision": revision})
    await _until(lambda: len(_views(socket)) > count)
    return _views(socket)[-1]


@pytest.fixture
async def idle_role(tmp_path, monkeypatch, request):
    from app.main_server import character_runtime as cr, voice_identity_runtime

    terminal_control.reset_for_tests()
    monkeypatch.setattr(terminal_control, "IDLE_POLL_S", 0.01)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    settings = {"companionHobbies": True}
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(
        return_value=SimpleNamespace(revision=1, settings=settings),
    ))
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value=settings))
    profiles = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    managers = []

    def make(*_):
        manager = _Manager()
        managers.append(manager)
        manager.lanlan_name = "Lan"
        manager.is_active = manager.is_starting = False
        manager._window_initial_uid = profiles["Lan"]["_reserved"]["character_uid"]
        manager.character_basic_config = profiles
        manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
        manager.shutdown = lambda: runtime.retire(manager)
        return manager

    old = make()
    slot = SimpleNamespace(
        session_manager=old, websocket_lock=old.websocket_lock,
        sync_message_queue=asyncio.Queue(), sync_task=SimpleNamespace(done=lambda: False),
    )
    slots = {"Lan": slot}
    _install(monkeypatch, old)
    sessions = shared_state._RoleStateFieldView(slots, "session_manager")
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: sessions)
    monkeypatch.setattr(websocket_router, "_show_waiting_enable_card", AsyncMock())
    monkeypatch.setattr(cr, "role_state", slots)
    monkeypatch.setattr(cr, "character_basic_config", profiles)
    monkeypatch.setattr(cr, "character_prompt", {"Lan": "prompt for {MASTER_NAME}"})
    monkeypatch.setattr(cr, "master_name", "User")
    monkeypatch.setattr(cr.core, "LLMSessionManager", make)
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_: None)
    socket, reader = _LiveSocket("a", "a"), _LiveSocket("b", "b")
    if getattr(request, "param", "fixed") == "fixed":
        socket.query_params["character_uid"] = "a" * 32
    pairs = [(socket, _connect(socket))]
    try:
        await _until(lambda: old.websocket is socket)
        pairs.append((reader, _connect(reader)))
        await _until(lambda: reader.control("role"))
        setattr(socket, VISIT_SOCKET_BOUND_ATTR, True)
        yield cr, slot, socket, reader
    finally:
        await _close(*pairs)
        await runtime.close_all(managers)
        terminal_control.reset_for_tests()


@pytest.mark.parametrize("idle_role", ["fixed", "following"], indirect=True)
async def test_saved_profile_resubscribes_only_the_inherited_controller(idle_role):
    cr, slot, socket, reader = idle_role
    initial = await _action(socket, "sync")
    previous = await _action(socket, "work", initial["revision"])
    assert previous["working"] and slot.session_manager.session is None
    old = slot.session_manager
    draft = old._role_runtime.component("life").work.id
    before = len(_views(socket))
    await cr._init_character_resources("Lan", is_new_character=False)
    current = slot.session_manager
    assert current is not old and current.websocket is socket
    await _until(lambda: len(_views(socket)) > before)
    fresh, = _views(socket)[before:]
    assert fresh["op"] == "sync" and fresh["result"] == "ok"
    assert fresh["revision"] != previous["revision"] and not fresh["working"]
    assert fresh["work"]["key"] != previous["work"]["key"]
    assert current._role_runtime.component("life").work.id == draft
    assert (await _action(socket, "work", previous["revision"]))["result"] == "stale"
    assert (await _action(socket, "work", fresh["revision"]))["working"]
    assert not _views(reader) and not current.calls and current._role_runtime.input_revision == 0


@pytest.mark.parametrize("idle_role", ["following"], indirect=True)
async def test_same_name_different_role_does_not_inherit_a_subscription(idle_role):
    cr, slot, socket, reader = idle_role
    initial = await _action(socket, "sync")
    cr.character_basic_config["Lan"]["_reserved"]["character_uid"] = "b" * 32
    await cr._init_character_resources("Lan", is_new_character=False)
    await asyncio.sleep(0)
    assert slot.session_manager.websocket is socket
    assert getattr(slot.session_manager, "_role_runtime", None) is None
    assert _views(socket) == [initial] and not _views(reader)


async def test_handover_while_sending_quiet_does_not_restore_the_former_controller(idle_role, monkeypatch):
    cr, slot, socket, reader = idle_role
    initial = await _action(socket, "sync")
    send = install_work.send_action_state

    async def take_over(manager, target):
        await send(manager, target)
        if target is socket:
            await _hand_over(socket, reader)

    monkeypatch.setattr(install_work, "send_action_state", take_over)
    await cr._init_character_resources("Lan", is_new_character=False)
    assert slot.session_manager.websocket is reader
    assert (await _action(reader, "sync"))["result"] == "ok"
    assert _views(socket) == [initial] and len(_views(reader)) == 1


async def test_explicit_sync_during_rebuild_does_not_get_another_snapshot(idle_role, monkeypatch):
    cr, _, socket, reader = idle_role
    await _action(socket, "sync")

    async def sync_instead(manager, target):
        assert (await _action(target, "sync"))["result"] == "ok"

    monkeypatch.setattr(install_work, "send_action_state", sync_instead)
    await cr._init_character_resources("Lan", is_new_character=False)
    await asyncio.sleep(0)
    assert len(_views(socket)) == 2 and not _views(reader)


@pytest.mark.parametrize("reason", ["not_requested", "visit", "handover"])
async def test_profile_save_cannot_start_a_subscription_for_unavailable_input(idle_role, monkeypatch, reason):
    cr, slot, socket, reader = idle_role
    if reason != "not_requested":
        await _action(socket, "sync")
    previous = _views(socket)
    with monkeypatch.context() as occupied:
        if reason == "visit":
            occupied.setattr(websocket_router, "_visit_owns_input", lambda name: True)
        elif reason == "handover":
            occupied.setattr(terminal_control, "input_blocked", lambda *_: True)
        await cr._init_character_resources("Lan", is_new_character=False)
        await asyncio.sleep(0)
        assert getattr(slot.session_manager, "_role_runtime", None) is None
    assert _views(socket) == previous and not _views(reader)
    assert (await _action(socket, "sync"))["result"] == "ok"
