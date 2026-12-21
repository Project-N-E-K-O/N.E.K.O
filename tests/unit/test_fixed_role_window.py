"""Fixed pages keep their character identity through name reuse and manager swaps."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_routers import terminal_control, websocket_router
from main_routers.config_router import page_config
from tests.unit.test_terminal_control import (
    _LiveSocket, _Manager, _approved_and_switching, _close, _connect, _hand_over, _install, _request, _settle, _until,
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


@pytest.mark.parametrize("change", ["missing", "duplicate", "profile", "page", "voice", "session", "generation", "manager"])
async def test_expired_fixed_text_retires_only_its_bound_session(active_slot, monkeypatch, change):
    runtime, slot, owner = active_slot
    owner.asettings_voice_over_default = AsyncMock(return_value="")
    owner.cleanup = AsyncMock()
    owner._session_generation = 1
    sessions = websocket_router.get_session_manager()
    session = owner.session = object()
    fixed = _fixed()
    closing = asyncio.Event()
    resume = asyncio.Event()
    close = fixed.close

    async def hold_close(code):
        closing.set()
        await resume.wait()
        await close(code=code)

    fixed.close = hold_close
    task = _connect(fixed)
    try:
        await _until(lambda: owner.websocket is fixed)
        profiles = {"Lan": {}}
        if change == "duplicate":
            profiles = {"Lan": owner.character_basic_config["Lan"], "Other": owner.character_basic_config["Lan"]}
        monkeypatch.setattr(runtime, "character_basic_config", profiles)
        if change == "profile":
            from main_logic.role_runtime import window
            with pytest.raises(asyncio.CancelledError):
                await window.refresh_profiles(owner, profiles, fixed)
        else:
            await runtime._init_character_resources("Lan", False)
        await asyncio.wait_for(closing.wait(), 2)
        assert slot.session_manager is owner and owner.websocket is None
        if change == "page":
            owner.websocket = _LiveSocket("new", "new")
        elif change == "voice":
            owner._voice_lease_connection_id = "other"
        elif change == "session":
            owner.session = object()
        elif change == "generation":
            owner._session_generation += 1
        elif change == "manager":
            replacement = sessions["Lan"] = _manager(uid=SECOND)
            replacement.session = session
        resume.set()
        await asyncio.wait_for(task, 2)
        assert fixed.close_code == 4409
        if change in {"missing", "duplicate", "profile"}:
            owner.cleanup.assert_awaited_once_with(expected_websocket=fixed, expected_session=session)
        else:
            owner.cleanup.assert_not_awaited()
        if change == "manager":
            assert replacement.cleanup_calls == 0
    finally:
        resume.set()
        await _close((fixed, task))


@pytest.mark.parametrize("withdraw", [False, True])
async def test_expired_fixed_text_waits_for_reader_decision(active_slot, monkeypatch, withdraw):
    runtime, _, owner = active_slot
    session = owner.session = object()
    owner.cleanup = AsyncMock(wraps=owner.cleanup)
    reading, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_settings(_):
        reading.set()
        await resume.wait()
        return ""

    owner.asettings_voice_over_default = wait_for_settings
    fixed, reader = _fixed(), _LiveSocket("reader", "ordinary")
    pairs = [(fixed, _connect(fixed))]
    refresh = None
    try:
        await _until(lambda: owner.websocket is fixed)
        pairs.append((reader, _connect(reader)))
        await _until(lambda: reader.control("role"))
        _request(reader)
        roster = terminal_control._rosters["Lan"]
        await _until(lambda: roster.waiting and roster.waiting[0].websocket is reader)

        monkeypatch.setattr(runtime, "character_basic_config", {"Lan": {}})
        refresh = asyncio.create_task(runtime._init_character_resources("Lan", False))
        await asyncio.wait_for(reading.wait(), 2)
        await asyncio.wait_for(pairs[0][1], 2)
        await _until(lambda: roster.switching is not None)
        assert owner.websocket_lock.locked() and fixed.close_code == 4409
        owner.cleanup.assert_not_awaited()
        if withdraw:
            await _close(pairs.pop())
        resume.set()
        await asyncio.wait_for(refresh, 2)
        await _until(lambda: roster.switching is None)
        if withdraw:
            await _until(lambda: owner.cleanup.await_count)
            owner.cleanup.assert_awaited_once_with(expected_websocket=fixed, expected_session=session)
        else:
            await _until(lambda: owner.websocket is reader)
            await _settle()
            assert owner.session is session
            owner.cleanup.assert_not_awaited()
    finally:
        resume.set()
        if refresh is not None:
            await asyncio.gather(refresh, return_exceptions=True)
        await _close(*pairs)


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


@pytest.mark.parametrize("reader_online", [True, False])
async def test_profile_mismatch_has_no_reconnect_reservation(host, reader_online):
    from main_logic.role_runtime import window

    sessions, ids = host
    owner = sessions["Lan"]
    fixed, reader = _fixed(), _LiveSocket("ordinary", "first")
    fixed.close = AsyncMock(wraps=fixed.close)
    pairs = [(fixed, _connect(fixed))]
    try:
        await _until(lambda: owner.websocket is fixed)
        pairs.append((reader, _connect(reader)))
        await _until(lambda: reader.control("role"))
        if not reader_online:
            await _close(pairs.pop())

        with pytest.raises(asyncio.CancelledError):
            await window.refresh_profiles(owner, _manager(uid=SECOND).character_basic_config, fixed)
        await asyncio.wait_for(pairs[0][1], 2)
        if not reader_online:
            reader = _LiveSocket("ordinary", "return")
            pairs.append((reader, _connect(reader)))
            await _until(lambda: owner.websocket is reader or reader.control("role"))
        await _settle()
        roster = terminal_control._rosters["Lan"]
        fixed.close.assert_awaited_once_with(code=4409)
        assert roster.reservation is None and owner.websocket is reader
        assert roster.holder.websocket is reader and ids["Lan"] == roster.holder.session_uuid
    finally:
        await _close(*pairs)


async def test_previous_manager_cannot_close_a_socket_inherited_by_a_valid_successor(host):
    from main_logic.role_runtime import window

    sessions, ids = host
    old = sessions["Lan"]
    page = _fixed()
    task = _connect(page)
    try:
        await _until(lambda: old.websocket is page)
        session_id = ids["Lan"]
        # A same-character settings rebuild retains the page while an old
        # read from the previous manager is still in flight.
        live = sessions["Lan"] = _manager()
        live.websocket = page
        with pytest.raises(asyncio.CancelledError):
            await window.refresh_profiles(old, _manager(uid=SECOND).character_basic_config, page)
        await _settle()
        assert not page.closed and live.websocket is page and ids["Lan"] == session_id
        assert terminal_control._rosters["Lan"].holder.websocket is page
    finally:
        await _close((page, task))


def _profile(uid):
    return ("tester", "cat", {}, _manager("cat", uid).character_basic_config, {}, {}, {}, {}, {})


@pytest.mark.parametrize("phase", ["settings", "connecting", "published"])
async def test_expired_fixed_text_retires_its_startup(host, active_slot, monkeypatch, phase):
    from tests.unit.session_handoff_harness import (
        ConnectedSocket, MemoryConfig, ProviderClient, drain_manager, make_full_manager,
    )

    runtime, slot, _ = active_slot
    sessions, ids = host
    monkeypatch.setattr(MemoryConfig, "get_character_data", lambda _: _profile(FIRST))
    manager, _, clients = await make_full_manager(monkeypatch)
    manager.websocket_lock = slot.websocket_lock
    slot.session_manager = sessions["cat"] = manager
    monkeypatch.setitem(runtime.role_state, "cat", slot)
    client = ProviderClient()
    manager._create_offline_vlm_client = lambda **_: client
    manager.cleanup = AsyncMock(wraps=manager.cleanup)
    settings = asyncio.Event()

    async def voice_settings(*_):
        settings.set()
        if phase == "settings":
            await asyncio.Event().wait()
        return ""

    manager.asettings_voice_over_default = voice_settings
    page = _fixed()
    page.client_state = ConnectedSocket.client_state
    close = page.close
    closing, resume = asyncio.Event(), asyncio.Event()

    async def hold_close(code):
        closing.set()
        await resume.wait()
        await close(code=code)

    if phase == "published":
        page.close = hold_close
    task = _connect(page, "cat")
    operation = None
    try:
        await _until(lambda: manager.websocket is page)
        page.push({"action": "start_session", "input_type": "text", "request_id": "start"})
        await asyncio.wait_for(settings.wait() if phase == "settings" else client.connect_entered.wait(), 3)
        operation = manager._start_operation
        assert operation.valid and manager.is_starting and manager.session is None
        profiles = {"cat": {}}
        if phase != "settings":
            profiles["other"] = profiles["cat"] = _profile(FIRST)[3]["cat"]
        monkeypatch.setattr(runtime, "character_basic_config", profiles)
        await runtime._init_character_resources("cat", False)
        assert slot.session_manager is manager and manager.websocket is None
        if phase == "published":
            await asyncio.wait_for(closing.wait(), 2)
            client.allow_connect.set()
            await asyncio.wait_for(operation.finished.wait(), 3)
            assert manager.session is client and manager._connection_record(client).operation is operation
            resume.set()
        await asyncio.wait_for(task, 3)
        assert page.close_code == 4409 and "cat" not in ids
        manager.cleanup.assert_awaited_once_with(
            expected_websocket=page, expected_session=client if phase == "published" else None,
        )
        assert operation.finished.is_set() and not manager.is_starting
        assert manager.websocket is manager.session is None and not manager.is_active
        if phase != "settings":
            assert client.closed.is_set()
    finally:
        resume.set()
        client.allow_connect.set()
        await _close((page, task))
        starts = (operation.task,) if operation is not None else ()
        await drain_manager(manager, clients, *starts)


@pytest.mark.parametrize("successor", ["start", "lease", "generation", "manager"])
async def test_detached_text_start_cannot_retire_a_successor(successor):
    from dataclasses import replace

    from main_logic.core.session_records import StartOperation
    from main_logic.role_runtime import window

    owner = _manager()
    page = owner.websocket = _fixed()
    sessions = {"Lan": owner}
    view = window.FixedSessions(sessions, "Lan", page)
    owner._session_generation = 1
    start = owner._start_operation = StartOperation(
        owner, 1, page, "text-start", "text", asyncio.get_running_loop().time() + 10, asyncio.current_task(),
    )
    window.detach_display(owner, session_retiring=False)
    assert view.detached_text is not None and owner.session is None
    if successor == "start":
        owner._start_operation = replace(start, request_id="other-start")
    elif successor == "lease":
        owner._voice_lease_connection_id = "new-microphone"
    elif successor == "generation":
        owner._session_generation += 1
    else:
        sessions["Lan"] = _manager(uid=SECOND)

    await view.retire_detached_text({})
    assert owner.cleanup_calls == sessions["Lan"].cleanup_calls == 0
    assert view.detached_text is None


async def test_prewarm_rejecting_a_reused_name_retires_the_live_session_once(host, monkeypatch):
    from tests.unit.session_handoff_harness import MemoryConfig, drain_manager, make_full_manager

    monkeypatch.setattr(MemoryConfig, "get_character_data", lambda _: _profile(FIRST))
    manager, _, clients = await make_full_manager(monkeypatch)
    sessions, ids = host
    sessions["cat"] = manager
    page = _fixed()
    connection = _connect(page, "cat")
    await _until(lambda: manager.websocket is page)
    client = manager.session = SimpleNamespace(close=AsyncMock())
    manager._register_connection(client)
    manager.is_active = True
    listener = manager.message_handler_task = asyncio.create_task(asyncio.Event().wait())
    manager._config_manager.aget_character_data = AsyncMock(return_value=_profile(SECOND))
    close_sent, release = asyncio.Event(), asyncio.Event()
    close = page.close

    async def delayed_close(code):
        await close(code)
        close_sent.set()
        await release.wait()

    page.close = delayed_close
    prep = manager.background_preparation_task = asyncio.create_task(manager._background_prepare_pending_session())
    try:
        await asyncio.wait_for(close_sent.wait(), 3)
        await asyncio.wait_for(connection, 3)
        await asyncio.wait_for(asyncio.gather(*manager._session_cleanup_tasks), 3)
        assert page.close_code == 4409 and "cat" not in ids
        assert manager.websocket is None and manager.pending_session is None
        assert manager.session is None and not manager.is_active
        assert listener.cancelled() and not prep.cancelling()
        client.close.assert_awaited_once()
        successor = manager.session = SimpleNamespace(close=AsyncMock())
        controller = manager.websocket = _LiveSocket()
        release.set()
        await asyncio.wait_for(prep, 3)
        assert manager.session is successor and manager.websocket is controller
        successor.close.assert_not_called()
    finally:
        release.set()
        await _close((page, connection))
        await drain_manager(manager, clients, prep, listener)


@pytest.mark.parametrize("change", ["reconnect", "fixed_to_ordinary", "ordinary_to_fixed"])
async def test_same_character_controller_change_finishes_prewarm(host, monkeypatch, change):
    from tests.unit.session_handoff_harness import MemoryConfig, ProviderClient, drain_manager, make_full_manager

    monkeypatch.setattr(MemoryConfig, "get_character_data", lambda _: _profile(FIRST))
    manager, _, clients = await make_full_manager(monkeypatch)
    sessions, _ = host
    sessions["cat"] = manager
    first = _LiveSocket("ordinary", "ordinary") if change == "ordinary_to_fixed" else _fixed()
    second = _LiveSocket("ordinary", "ordinary") if change == "fixed_to_ordinary" else _fixed()
    sockets = [(first, _connect(first, "cat"))]
    await _until(lambda: manager.websocket is first)
    manager.input_mode = "text"
    live = manager.session = ProviderClient()
    manager.is_active = True
    manager.is_preparing_new_session = True
    manager.pending_session_warmed_up_event = asyncio.Event()
    pending = ProviderClient()
    pending.allow_connect.set()
    manager._create_offline_vlm_client = lambda **_: pending
    manager._wait_queued_memory_writes = AsyncMock(return_value=True)
    pending.prime_context = AsyncMock()

    async def memory_read(*_, **kwargs):
        if change != "reconnect":
            sockets.append((second, _connect(second, "cat")))
            await _until(lambda: second.control("role"))
            await _hand_over(first, second)
        return SimpleNamespace(is_success=True, text="")

    memory = AsyncMock(side_effect=memory_read)
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(get=memory))

    async def reconnect():
        if change == "reconnect":
            sockets.append((second, _connect(second, "cat")))
            await _until(lambda: manager.websocket is second)
        return _profile(FIRST)

    manager._config_manager.aget_character_data = reconnect
    try:
        if change == "reconnect":
            prep = manager.background_preparation_task = asyncio.create_task(manager._background_prepare_pending_session())
            await asyncio.wait_for(prep, 3)
            assert manager.session is live and not live.closed.is_set()
            assert manager.pending_session is pending and manager.pending_session_warmed_up_event.is_set()
        else:
            assert await manager.renew_session_now(wait_seconds=3)
            assert manager.session is pending and live.closed.is_set()
        assert manager.websocket is second and not second.closed
        assert pending.connect_entered.is_set()
        memory.assert_awaited_once()
    finally:
        await _close(*sockets)
        await drain_manager(manager, clients)


@pytest.mark.parametrize("change", [
    "session", "fixed_page", "ordinary_reconnect", "different_uid", "duplicate_uid",
    "registry_changed", "reload_pending", "reloaded", "ordinary_to_fixed_stale", "fixed_to_ordinary_stale",
    "legacy_no_uid", "cross_role",
])
async def test_prewarm_rechecks_ownership_after_reading_profiles(monkeypatch, change):
    from tests.unit.session_handoff_harness import MemoryConfig, drain_manager, make_full_manager

    monkeypatch.setattr(MemoryConfig, "get_character_data", lambda _: _profile(FIRST))
    manager, _, clients = await make_full_manager(monkeypatch)
    ordinary = change in ("ordinary_reconnect", "legacy_no_uid")
    if change == "legacy_no_uid":
        # An ordinary legacy manager can have read a backfilled card without
        # ever acquiring a stable identity at startup.
        manager._window_initial_uid = None
    manager.websocket = _LiveSocket() if ordinary or change == "ordinary_to_fixed_stale" else _fixed()
    manager.session = SimpleNamespace(close=AsyncMock())
    if change == "session":
        controller = manager.websocket
    elif ordinary or change == "fixed_to_ordinary_stale":
        controller = _LiveSocket()
    else:
        controller = _fixed(SECOND if change == "different_uid" else FIRST, tab="next")
    session = SimpleNamespace(close=AsyncMock()) if change == "session" else manager.session

    async def read_then_replace():
        manager.websocket, manager.session = controller, session
        stale = change in (
            "session", "fixed_page", "different_uid", "ordinary_to_fixed_stale", "fixed_to_ordinary_stale",
        )
        profile = _profile(SECOND if stale else FIRST)
        if change == "duplicate_uid":
            profile[3]["other"] = profile[3]["cat"]
        elif change == "registry_changed":
            manager._window_registry_uid = SECOND
        elif change == "cross_role":
            manager.lanlan_name = "other"
        elif change == "reload_pending":
            manager._reload_pending = True
        elif change == "reloaded":
            manager._reload_generation = getattr(manager, "_reload_generation", 0) + 1
        return profile

    manager._config_manager.aget_character_data = read_then_replace
    # Observe whether preparation continues, stopping before any model call.
    manager.asettings_voice_over_default = AsyncMock(side_effect=asyncio.CancelledError)
    prep = manager.background_preparation_task = asyncio.create_task(manager._background_prepare_pending_session())
    try:
        await asyncio.wait_for(prep, 3)
        assert manager.websocket is controller and not controller.closed
        assert manager.session is session and manager.pending_session is None
        session.close.assert_not_called()
        assert manager.character_basic_config["cat"]["_reserved"]["character_uid"] == FIRST
        assert manager.asettings_voice_over_default.await_count == int(ordinary)
    finally:
        await drain_manager(manager, clients, prep)


@pytest.mark.parametrize("phase", ["core", "profiles_pending", "profiles_reloaded", "voice", "region"])
async def test_prewarm_reload_on_the_same_fixed_socket_cannot_publish_old_settings(monkeypatch, phase):
    from tests.unit.session_handoff_harness import MemoryConfig, drain_manager, make_full_manager

    monkeypatch.setattr(MemoryConfig, "get_character_data", lambda _: _profile(FIRST))
    manager, _, clients = await make_full_manager(monkeypatch)
    page = manager.websocket = _fixed()
    live = manager.session = SimpleNamespace(close=AsyncMock())
    manager.input_mode = "text"
    fresh = _profile(FIRST)[3]
    fresh["cat"]["_reserved"]["voice_id"] = "new-voice"
    reads = 0

    def reload():
        manager._reload_pending = phase == "profiles_pending"
        if not manager._reload_pending:
            manager._reload_generation = getattr(manager, "_reload_generation", 0) + 1
        manager.character_basic_config = fresh
        manager.core_api_type = "new-route"
        manager.voice_id = "new-voice"

    async def core_config():
        nonlocal reads
        reads += 1
        if (phase == "core" and reads == 1) or (phase == "region" and reads == 2):
            reload()
        return {**manager._config_manager.core, "CORE_URL": str(reads)}

    async def character_data():
        if phase in ("profiles_pending", "profiles_reloaded"):
            reload()
        return _profile(FIRST)

    async def voice_settings(*_):
        if phase == "voice":
            reload()
        return "old-voice"

    manager._config_manager.aget_core_config = core_config
    manager._config_manager.aget_character_data = character_data
    manager.asettings_voice_over_default = voice_settings
    manager._drop_free_voice_on_route_flip = Mock()
    manager._create_offline_vlm_client = Mock(side_effect=asyncio.CancelledError)
    prep = manager.background_preparation_task = asyncio.create_task(manager._background_prepare_pending_session())
    try:
        await asyncio.wait_for(prep, 3)
        assert manager.websocket is page and not page.closed and manager.session is live
        assert manager.character_basic_config is fresh
        assert manager.core_api_type == "new-route" and manager.voice_id == "new-voice"
        manager._drop_free_voice_on_route_flip.assert_not_called()
        manager._create_offline_vlm_client.assert_not_called()
    finally:
        await drain_manager(manager, clients, prep)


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


@pytest.mark.parametrize("outcome", ["buffered", "already_closed", "peer_gone", "cancel", "normal"])
async def test_role_change_close_finishes_cleanup(host, monkeypatch, outcome, caplog):
    from starlette.websockets import WebSocket

    sessions, ids = host
    previous = websocket_router._ws_active_count.get("Lan", 0)
    replacement = _manager(uid=SECOND)
    closing = asyncio.Event()
    closes = []
    incoming = asyncio.Queue()
    incoming.put_nowait({"type": "websocket.connect"})
    incoming.put_nowait({
        "type": "websocket.receive", "text": '{"action":"stream_data","input_type":"text","data":"test"}',
    })
    incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})

    async def send(message):
        if message["type"] == "websocket.close":
            closes.append(message["code"])
            closing.set()
            if outcome == "peer_gone":
                raise OSError("transport disconnected")
            if outcome == "cancel":
                await asyncio.Event().wait()

    async def reload_role():
        sessions["Lan"] = replacement
        terminal_control.expire_mismatched_windows("Lan", replacement)
        await asyncio.wait_for(closing.wait(), 2)

    async def receive():
        message = await incoming.get()
        if outcome == "buffered" and message["type"] == "websocket.receive":
            await reload_role()
        return message

    async def route(*_):
        if outcome == "already_closed":
            # A reload closes the fixed page while the route is still deciding.
            await reload_role()
        else:
            sessions["Lan"] = replacement
        return websocket_router.RouteClaim.UNCLAIMED

    monkeypatch.setattr(websocket_router, "route_external_stream_message", route)
    socket = WebSocket({"type": "websocket", "query_string": f"character_uid={FIRST}".encode()}, receive, send)
    task = _connect(socket)
    if outcome == "cancel":
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await asyncio.wait_for(task, 3)
    assert "WebSocket handler error" not in caplog.text
    assert closes == [4409]
    assert "Lan" not in ids and websocket_router._ws_active_count["Lan"] == previous
    assert not replacement.calls and not replacement.statuses and not replacement.cleanup_calls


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
