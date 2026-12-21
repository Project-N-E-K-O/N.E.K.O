"""Fixed pages keep their character identity through name reuse and manager swaps."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_routers import terminal_control, websocket_router
from main_routers.config_router import page_config
from tests.unit.test_terminal_control import (
    _LiveSocket, _Manager, _approved_and_switching, _close, _connect, _install, _settle, _until,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
FIRST = "a" * 32
SECOND = "b" * 32


def _manager(name="Lan", uid=FIRST):
    manager = _Manager()
    manager.lanlan_name = name
    manager._window_initial_uid = uid
    manager.character_basic_config = {name: {"_reserved": {"character_uid": uid}}}
    return manager


def _fixed(uid=FIRST, tab="fixed"):
    socket = _LiveSocket(tab, tab)
    socket.query_params["character_uid"] = uid
    return socket


@pytest.fixture
def host(monkeypatch):
    terminal_control.reset_for_tests()
    manager = _manager()
    ids = _install(monkeypatch, manager)
    sessions = websocket_router.get_session_manager()
    monkeypatch.setattr(websocket_router, "_show_waiting_enable_card", AsyncMock())
    yield sessions, ids
    terminal_control.reset_for_tests()


@pytest.fixture
def active_slot(host, monkeypatch):
    from app.main_server import character_runtime as runtime, voice_identity_runtime

    sessions, _ = host
    manager = sessions["Lan"]
    manager.is_active, manager.is_starting = True, False
    manager.character_prompt = "original"
    manager._session_prompt_version = "v2"
    manager.end_session = AsyncMock()
    manager.shutdown = lambda: None
    slot = SimpleNamespace(
        session_manager=manager, websocket_lock=manager.websocket_lock,
        sync_message_queue=None, sync_task=SimpleNamespace(done=lambda: False),
    )
    monkeypatch.setitem(runtime.role_state, "Lan", slot)
    monkeypatch.setattr(runtime, "master_name", "Reader")
    monkeypatch.setattr(runtime, "character_prompt", {"Lan": "refreshed for {MASTER_NAME}"})
    monkeypatch.setattr(runtime, "character_basic_config", manager.character_basic_config)
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", AsyncMock())
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", AsyncMock())
    monkeypatch.setattr("main_routers.tool_router.replay_remote_tools", lambda *_: None)
    return runtime, slot, manager


async def test_same_name_replacement_retires_active_call_and_lets_new_uid_reopen(active_slot, monkeypatch):
    runtime, slot, original = active_slot
    original.websocket = _fixed()
    replacement = _manager(uid=SECOND)
    monkeypatch.setattr(runtime, "character_basic_config", replacement.character_basic_config)
    monkeypatch.setattr(runtime.core, "LLMSessionManager", lambda *_: replacement)
    await runtime._init_character_resources("Lan", False)
    original.end_session.assert_awaited_once()
    assert original.character_prompt == "original" and original.websocket is None
    assert slot.session_manager is replacement and replacement.websocket is None

    websocket_router.get_session_manager()["Lan"] = replacement
    page = _fixed(SECOND)
    connection = _connect(page)
    try:
        await _until(lambda: replacement.websocket is page)
        assert not page.closed
    finally:
        await _close((page, connection))


async def test_other_role_refresh_during_voice_read_cannot_mix_snapshots(active_slot):
    runtime, slot, original = active_slot
    original.character_basic_config["Lan"]["_reserved"]["default_prompt_version"] = "v2"

    async def refresh_globals(_):
        runtime.master_name = "Another reader"
        runtime.character_basic_config = _manager(uid=SECOND).character_basic_config
        runtime.character_prompt = {"Lan": "unrelated"}
        return "same voice"

    original.asettings_voice_over_default = refresh_globals
    await runtime._init_character_resources("Lan", False)
    assert slot.session_manager is original and original.character_prompt == "refreshed for Reader"
    original.end_session.assert_not_called()


async def test_new_profile_detected_during_session_prepare_cannot_reassign_a_live_manager():
    from main_logic.role_runtime import window

    original = _manager()
    fixed = original.websocket = _fixed()
    with pytest.raises(asyncio.CancelledError):
        await window.refresh_profiles(original, _manager(uid=SECOND).character_basic_config, fixed)
    assert fixed.close_code == 4409 and original.websocket is None
    assert window.unique_uid(original.character_basic_config, "Lan") == FIRST
    assert not window.matches(_fixed(SECOND), "Lan", original)


async def test_named_page_returns_the_uid_of_its_model_snapshot(monkeypatch):
    row = {"_reserved": {"character_uid": FIRST, "avatar": {"model_type": "pngtuber"}}}
    data = ("User", "Default", {}, {"Lan": row})
    monkeypatch.setattr(page_config, "get_config_manager", SimpleNamespace)
    monkeypatch.setattr(page_config, "read_current_catgirl_snapshot", AsyncMock(return_value=(data, "Default", 9, 1)))
    result = await page_config.get_page_config(SimpleNamespace(headers={}), "Lan")
    assert result["success"] and result["character_uid"] == FIRST


@pytest.mark.parametrize("uid", [SECOND, "", "malformed"])
async def test_wrong_pin_cannot_supersede_a_controller_with_the_same_page_id(host, uid):
    sessions, ids = host
    manager = sessions["Lan"]
    controller = _LiveSocket("fixed", "fixed")
    first = _connect(controller)
    await _until(lambda: manager.websocket is controller)
    previous = ids["Lan"]
    stale = _fixed(uid)
    stale.hang_up()
    try:
        await websocket_router.websocket_endpoint(stale, "Lan")
        assert stale.close_code == 4409
        assert ids["Lan"] == previous and manager.websocket is controller
        assert not stale.frames()
    finally:
        await _close((controller, first))


async def test_manager_replaced_while_accept_waits_cannot_inherit_a_fixed_window(host):
    sessions, ids = host
    old, replacement = sessions["Lan"], _manager(uid=SECOND)
    replacement._reload_pending = True
    fixed = _fixed()
    fixed.hang_up()
    async with old.websocket_lock:
        connection = _connect(fixed)
        await _settle()
        assert not connection.done()
        sessions["Lan"] = replacement
    await connection
    assert fixed.close_code == 4409
    assert not ids and replacement.websocket is None and replacement._reload_pending
    assert replacement.cleanup_calls == 0


async def test_fixed_reader_must_match_final_manager_after_wait_for_control(host):
    sessions, ids = host
    manager = sessions["Lan"]
    controller, reader = _LiveSocket("a", "a"), _fixed()
    first = _connect(controller)
    await _until(lambda: manager.websocket is controller)
    previous = ids["Lan"]
    second = _connect(reader)
    await _until(lambda: reader.control("role"))
    replacement = _manager(uid=SECOND)
    replacement._reload_pending = True
    try:
        async with manager.websocket_lock:
            await _approved_and_switching(controller, reader)
            await _until(lambda: terminal_control._rosters["Lan"].switching)
            sessions["Lan"] = replacement
        await _until(lambda: not terminal_control._rosters["Lan"].switching)
        await _settle()
        assert ids["Lan"] == previous and replacement.websocket is None
        assert replacement._reload_pending and reader.close_code == 4409
        assert [frame["role"] for frame in reader.control("role")] == ["readonly"]
    finally:
        await _close((controller, first), (reader, second))


async def test_replaced_fixed_socket_cannot_end_or_clean_up_the_other_character(host):
    sessions, _ = host
    manager = sessions["Lan"]
    fixed = _fixed()
    connection = _connect(fixed)
    await _until(lambda: manager.websocket is fixed)
    replacement = sessions["Lan"] = _manager(uid=SECOND)
    fixed.push({"action": "end_session"})
    fixed.hang_up()
    await connection
    assert fixed.close_code == 4409
    assert not replacement.calls and replacement.cleanup_calls == 0


async def test_renamed_character_accepts_same_uid_and_same_uid_reload(host):
    sessions, ids = host
    old = sessions.pop("Lan")
    old.lanlan_name = "New"
    old.character_basic_config = {"New": old.character_basic_config["Lan"]}
    sessions["New"] = old
    fixed = _fixed()
    async with old.websocket_lock:
        connection = _connect(fixed, "New")
        await _settle()
        current = sessions["New"] = _manager("New")
    try:
        await _until(lambda: current.websocket is fixed)
        assert "New" in ids and not fixed.closed
    finally:
        await _close((fixed, connection))
