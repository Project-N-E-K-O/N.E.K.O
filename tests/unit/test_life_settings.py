"""A studio switch is one global settings edit, shared even with a desk that has no page."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest
import pytest_asyncio

from main_logic.role_runtime import install_life, install_work, life_settings, life_surface
from tests.unit.test_companion_first_install import fresh_manager
from tests.unit.test_installed_work import _role, _say
from utils import chat_avatar_connections, preferences
from utils.conversation_settings_constants import FIRST_WORK_MARKER
from utils.preferences_sanitize import GLOBAL_CONVERSATION_KEY

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def desks(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    config = fresh_manager(tmp_path, monkeypatch)
    config.config_dir.mkdir(parents=True)
    path = config.config_dir / "user_preferences.json"
    monkeypatch.setattr(preferences, "_config_manager", config)
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(path))
    broadcast = AsyncMock()
    monkeypatch.setattr(chat_avatar_connections, "notify_conversation_settings_changed", broadcast)
    a, b = _role("a"), _role("b")
    try:
        for role in (a, b):
            role.manager._config_manager = config
            install_life.install(role)
        yield a, b, path, broadcast
    finally:
        await a.aclose()
        await b.aclose()


@pytest.mark.parametrize("profile, expected", [
    ("empty", False), ("first", True), ("old", False), ("off", False), ("on", True),
    ("default_on", True), ("explicit_off", False), ("locked", False), ("unreadable", None),
])
async def test_open_matches_the_existing_desk_without_writing(desks, monkeypatch, profile, expected):
    a, _, path, broadcast = desks
    if profile != "empty":
        path.with_name(FIRST_WORK_MARKER).touch()
    if profile in ("default_on", "explicit_off"):
        monkeypatch.setenv("NEKO_HOBBIES", "1")
    if profile == "locked":
        monkeypatch.setenv("NEKO_HOBBIES", "0")
    if profile == "unreadable":
        path.write_text("[", encoding="utf-8")
    elif profile not in ("first", "empty"):
        row = dict(model_path=GLOBAL_CONVERSATION_KEY)
        if profile not in ("old", "default_on"):
            row["companionHobbies"] = profile in ("on", "locked")
        path.write_text(json.dumps([row]), encoding="utf-8")
    before = path.read_bytes() if path.exists() else None
    await life_settings.load(a)
    assert life_settings.fields(a) == dict(creation_enabled=expected, creation_locked=profile == "locked")
    assert await install_work.selected("hobbies") is expected
    if profile in ("locked", "unreadable"):
        assert not await life_settings.change(a, True, current=lambda: True)
    assert (path.read_bytes() if path.exists() else None) == before
    broadcast.assert_not_awaited()


async def test_old_profile_one_opt_in_reaches_both_roles_even_during_reload(desks, monkeypatch):
    a, b, path, broadcast = desks
    existing = dict(model_path=GLOBAL_CONVERSATION_KEY, userLanguage="ja", companionFocus=False, uiLanguage="ko")
    path.write_text(json.dumps([existing]), encoding="utf-8")
    left, right = a.component("life"), b.component("life")
    await life_settings.load(a)
    _say(b, "/neko work")
    await right.settle()
    assert right.work is None
    notify = Mock()
    monkeypatch.setattr(life_surface, "changed", notify)
    assert await life_settings.change(a, True, current=lambda: True)
    assert life_settings.fields(b)["creation_enabled"] is True
    await right.settle()
    assert right.work and right.working and left.work is None
    assert {call.args[0] for call in notify.call_args_list} == {left, right}
    broadcast.assert_awaited_once_with(1, ["companionHobbies"])
    row, = json.loads(path.read_text(encoding="utf-8"))
    assert existing.items() <= row.items() and row["companionHobbies"] is True
    b.manager._reload_pending = True
    assert await life_settings.change(a, False, current=lambda: True)
    b.manager._reload_pending = False
    assert right.disabled and not right.working and b.component("work").mode == "work"
    assert life_settings.fields(b)["creation_enabled"] is False
    assert broadcast.await_count == 2
    assert not await life_settings.change(a, False, current=lambda: True)
    assert preferences.load_global_conversation_settings_snapshot().revision == 2


@pytest.mark.parametrize("boundary", ["work", "focus", "expired", "disabled", "retired", "sync"])
async def test_enabling_during_reload_starts_only_on_the_live_desk(desks, monkeypatch, boundary):
    a, b, path, _ = desks
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(a)
    studio = b.component("life")
    now = 0
    monkeypatch.setattr(studio.desk, "clock", lambda: now)
    monkeypatch.setattr(studio.desk.timer, "_clock", studio.desk.clock)
    if boundary in ("focus", "expired"):
        _say(b, "/neko focus")
        await studio.desk._pending
    else:
        _say(b, "/neko work")
    await studio.wait_active_save()
    draft = studio.work.id
    now += 90
    studio._timer._run()
    await studio.wait_active_save()
    assert studio.work.seconds == 90
    assert await life_settings.change(a, False, current=a.current)

    b.manager._reload_pending = True
    now += 120
    assert await life_settings.change(a, True, current=a.current)
    assert not studio.writing and studio._timer is None
    if boundary == "disabled":
        assert await life_settings.change(a, False, current=a.current)
    elif boundary == "expired":
        now = studio.desk.timer.read().deadline
    elif boundary == "retired":
        b.revoke()

    now += 180
    b.manager._reload_pending = False
    socket = b.manager.websocket = AsyncMock()
    await install_work.send_action_state(b.manager, AsyncMock())  # Reader only.
    assert not studio.writing and not studio.working
    if boundary == "sync":
        await life_settings.load(b)
    else:
        await install_work.send_action_state(b.manager, socket)
    await studio.wait_active_save()
    if boundary in ("expired", "disabled", "retired"):
        assert not studio.working and studio._timer is None and studio.work is None
        return

    assert studio.working and studio.work.id == draft and studio.work.seconds == 90
    timer = studio._timer
    await install_work.send_action_state(b.manager, socket)
    assert not studio.writing and studio._timer is timer
    now += 90
    timer._run()
    await studio.wait_active_save()
    assert studio.work.seconds == 180


async def test_settings_endpoint_resumes_and_stops_an_installed_desk_without_reconnect(desks, monkeypatch):
    from main_routers.config_router import preferences as router
    from tests.unit.test_preferences_concurrency import _Request
    from utils import config_manager

    a, b, path, broadcast = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(a)
    right = b.component("life")
    _say(b, "/neko work")
    await right.settle()
    assert right.working
    assert await life_settings.change(a, False, current=a.current)
    assert right.disabled and not right.working

    async def save(enabled):
        response = await router.save_conversation_settings(_Request({"companionHobbies": enabled}))
        assert response.status_code == 200
        assert life_settings.fields(a)["creation_enabled"] is enabled
        assert life_settings.fields(b)["creation_enabled"] is enabled

    await save(True)
    await right.settle()
    assert right.work and right.working
    earlier = preferences.load_global_conversation_settings_snapshot()
    await save(False)
    await life_settings.apply_saved(earlier)
    assert life_settings.fields(a)["creation_enabled"] is False
    assert right.disabled and not right.working and b.component("work").mode == "work"
    assert broadcast.await_count == 3


@pytest.mark.parametrize("enabled", [True, False])
async def test_first_save_after_restoring_a_lower_revision_reaches_the_desk(desks, monkeypatch, enabled):
    from main_routers.config_router import preferences as router
    from tests.unit.test_preferences_concurrency import _Request
    from utils import config_manager

    a, b, path, broadcast = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    save = preferences.asave_global_conversation_settings_versioned
    assert (await save({"companionHobbies": not enabled})).success
    backup = path.read_bytes()
    same = (await save({"companionHobbies": not enabled, "companionFocus": False})).snapshot
    old = (await save({"companionHobbies": not enabled, "userLanguage": "en"})).snapshot
    await life_settings.load(a)
    studio = b.component("life")
    _say(b, "/neko work")
    await studio.settle()
    assert studio.working is not enabled
    path.write_text("[", encoding="utf-8")
    await life_settings.load(a)
    assert life_settings.fields(a)["creation_enabled"] is None
    path.write_bytes(backup)

    result = await router.save_conversation_settings(_Request({"companionHobbies": enabled}))
    assert result.status_code == 200
    restored = preferences.load_global_conversation_settings_snapshot(strict=True)
    assert restored.settings["companionHobbies"] is enabled and restored.revision == same.revision < old.revision
    await studio.settle()
    assert life_settings.fields(a)["creation_enabled"] is enabled and studio.working is enabled

    # Neither a reused number nor a higher one establishes which file a notice came from.
    await life_settings.apply_saved(same)
    await life_settings.apply_saved(old)
    await studio.settle()
    assert life_settings.fields(b)["creation_enabled"] is enabled and studio.working is enabled
    broadcast.assert_awaited_once()


@pytest.mark.parametrize("recover_between", [False, True])
async def test_saved_disable_stops_immediately_when_the_confirmation_read_fails(desks, monkeypatch, recover_between):
    from main_routers.config_router import preferences as router
    from tests.unit.test_preferences_concurrency import _Request
    from utils import config_manager

    a, b, path, broadcast = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    on = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": True})
    await life_settings.load(a)
    studios = [role.component("life") for role in (a, b)]
    for role, studio in zip((a, b), studios, strict=True):
        _say(role, "/neko work")
        await studio.settle()
        assert studio.working and studio._timer
    with monkeypatch.context() as failed:
        failed.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
        await life_settings.load(b)
        assert all(studio.working for studio in studios)
    if recover_between:
        await life_settings.load(a)
    with monkeypatch.context() as failed:
        read = AsyncMock(side_effect=OSError)
        failed.setattr(preferences, "aload_global_conversation_settings_snapshot", read)
        result = await router.save_conversation_settings(_Request({"companionHobbies": False}))
        assert result.status_code == 200
        read.assert_awaited_once_with(strict=True, locked=True)
        saved = preferences.load_global_conversation_settings_snapshot(strict=True)
        assert saved.settings["companionHobbies"] is False and saved.revision == on.snapshot.revision + 1
        assert all(not studio.working and studio._timer is None for studio in studios)
        before = path.read_bytes()
        await life_settings.apply_saved(on.snapshot)
        life_settings.resume_creation(b)
        assert life_settings.fields(b)["creation_enabled"] is None and life_settings.edit_revision(a) is None
        assert not await life_settings.change(a, True, current=a.current)
        assert all(not studio.working and studio.desk.mode == "work" for studio in studios)
        assert path.read_bytes() == before
        broadcast.assert_awaited_once()
    await life_settings.load(a)
    assert life_settings.fields(b)["creation_enabled"] is False
    assert await life_settings.change(a, True, current=a.current)
    for studio in studios:
        await studio.settle()
        assert studio.working


@pytest.mark.parametrize("overlap", ["before_write", "after_read", "repeat_disable"])
async def test_opt_out_uses_the_commit_order_when_confirmation_fails(desks, monkeypatch, overlap):
    from main_routers.config_router import preferences as router
    from tests.unit.test_preferences_concurrency import _Request
    from utils import config_manager

    a, b, path, _ = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    save = preferences.save_global_conversation_settings_versioned
    assert (await asyncio.to_thread(save, {"companionHobbies": True})).success
    await life_settings.load(a)
    studio = b.component("life")
    _say(b, "/neko work")
    await studio.settle()
    assert studio.working
    with monkeypatch.context() as failed:
        failed.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
        await life_settings.load(a)

    request = _Request({"companionHobbies": False})
    if overlap == "after_read":
        read = preferences.aload_global_conversation_settings_snapshot
        # Save after the reader released the file lock, before it publishes the old value.
        async def read_then_save(**kwargs):
            snapshot = await read(**kwargs)
            assert snapshot.settings["companionHobbies"] is True
            response = await router.save_conversation_settings(request)
            assert response.status_code == 200
            return snapshot
        delayed = AsyncMock()
        with monkeypatch.context() as pause:
            pause.setattr(life_settings, "apply_saved", delayed)
            pause.setattr(preferences, "aload_global_conversation_settings_snapshot", read_then_save)
            await life_settings.load(b)
        delayed.assert_awaited_once()
    else:
        def competing_writer(data, **kwargs):
            # Another page wins the lock just before this route enters the store.
            assert save({"userLanguage": "en"}).success
            return save(data, **kwargs)
        monkeypatch.setattr(router, "save_global_conversation_settings_versioned", competing_writer)
        if overlap == "repeat_disable":
            assert (await asyncio.to_thread(save, {"companionHobbies": False})).success

    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
    if overlap == "after_read":
        await life_settings.apply_saved(*delayed.await_args.args, **delayed.await_args.kwargs)
    else:
        response = await router.save_conversation_settings(request)
        assert response.status_code == 200 and b"write_generation" not in response.body
    assert preferences.load_global_conversation_settings_snapshot(strict=True).settings["companionHobbies"] is False
    assert not studio.working and studio._timer is None and studio.disabled
    assert life_settings.edit_revision(a) is None and b"write_generation" not in path.read_bytes()


@pytest.mark.parametrize("case", ["seen", "delayed", "unrelated_write"])
async def test_unverifiable_pre_restore_disable_cannot_interrupt_a_newer_session(desks, monkeypatch, case):
    from main_routers.config_router import preferences as router
    from tests.unit.test_preferences_concurrency import _Request
    from utils import config_manager

    a, b, path, _ = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    save = preferences.asave_global_conversation_settings_versioned
    assert (await save({"companionHobbies": True})).success
    backup = path.read_bytes()
    # Delay the complete notifications from the settings page, including their write receipts.
    delayed = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(life_settings, "apply_saved", delayed)
        for changes in ({}, {"userLanguage": "en"}):
            result = await router.save_conversation_settings(_Request({"companionHobbies": False, **changes}))
            assert result.status_code == 200
    old, higher = (call.args[0] for call in delayed.await_args_list)
    assert old.write_generation < higher.write_generation
    if case == "seen":
        await life_settings.load(a)
    else:
        # The previous window had saved, but its notices were still in flight.
        with monkeypatch.context() as failed:
            failed.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
            await life_settings.load(a)
    path.write_bytes(backup)
    if case != "delayed":
        current = (await save({"companionFocus": False})).snapshot
        assert current.revision == old.revision < higher.revision
    await life_settings.load(b)
    studio = b.component("life")
    _say(b, "/neko work")
    await studio.settle()
    timer = studio._timer
    if case == "unrelated_write":
        # This advances the process-wide write counter without disabling creation.
        unrelated = (await save({"userLanguage": "en"})).snapshot
        assert unrelated.settings["companionHobbies"] is True and unrelated.revision == higher.revision
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
    for notice in delayed.await_args_list:
        await life_settings.apply_saved(*notice.args, **notice.kwargs)
        assert studio.working and studio._timer is timer and life_settings.edit_revision(a) is None


@pytest.mark.parametrize("failure", ["missing", "unreadable", "locked"])
async def test_failed_recovery_never_enables_from_a_notice_or_install_default(desks, monkeypatch, failure):
    from utils import config_manager

    a, b, path, broadcast = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    path.with_name(FIRST_WORK_MARKER).touch()
    on = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": True})
    backup = path.read_bytes()
    assert (await preferences.asave_global_conversation_settings_versioned({"companionHobbies": False})).success
    await life_settings.load(a)
    path.write_text("[", encoding="utf-8")
    await life_settings.load(a)
    if failure == "missing":
        path.unlink()
    elif failure == "locked":
        path.write_bytes(backup)
        monkeypatch.setattr(preferences, "_locked_preferences_store", Mock(side_effect=OSError("busy")))
    await life_settings.apply_saved(on.snapshot)
    assert life_settings.fields(a)["creation_enabled"] is None
    assert b.component("life").disabled and not await life_settings.change(b, True, current=b.current)
    broadcast.assert_not_awaited()


@pytest.mark.parametrize("reopen", [True, False])
async def test_delayed_disable_after_the_studio_already_read_the_setting(desks, monkeypatch, reopen):
    from utils import config_manager

    a, b, path, _ = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(a)
    studio = b.component("life")
    now = 0
    monkeypatch.setattr(studio.desk, "clock", lambda: now)
    _say(b, "/neko work")
    await studio.settle()
    original = studio.work
    assert original and studio.working

    # The work heartbeat sees the write before its notification arrives.
    off = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": False})
    assert off.success
    now += 90
    studio._timer._run()
    await studio.wait_active_save()
    assert studio.disabled and not studio.working and studio.work is None
    assert life_settings.fields(b)["creation_enabled"] is True

    if reopen:
        on = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": True})
        assert on.success and on.snapshot.revision > off.snapshot.revision
        await life_settings.apply_saved(on.snapshot)
    await life_settings.apply_saved(off.snapshot)
    await studio.wait_active_save()
    assert studio.working is reopen and studio.disabled is not reopen
    assert studio.work == (original if reopen else None)
    assert life_settings.fields(b)["creation_enabled"] is reopen

    # The next ordinary sync must not restart an already reconciled desk.
    changed = Mock()
    monkeypatch.setattr(life_surface, "changed", changed)
    await life_settings.load(b)
    changed.assert_not_called()
    assert not studio.writing and not a.component("life").writing


@pytest.mark.parametrize("enabled", [True, False])
async def test_failed_read_keeps_older_notices_out_without_permitting_edits(desks, monkeypatch, enabled):
    from utils import config_manager

    a, b, path, broadcast = desks
    monkeypatch.setattr(config_manager, "peek_app_docs_dir", lambda: a.manager._config_manager.app_docs_dir)
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(a)
    studio = b.component("life")
    _say(b, "/neko work")
    await studio.settle()
    older = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": not enabled})
    latest = await preferences.asave_global_conversation_settings_versioned({"companionHobbies": enabled})
    assert older.success and latest.success and older.snapshot.revision < latest.snapshot.revision
    await life_settings.apply_saved(latest.snapshot)
    timer = studio._timer
    assert studio.working is enabled

    with monkeypatch.context() as failed:
        failed.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(side_effect=OSError))
        save = AsyncMock(wraps=preferences.asave_global_conversation_settings_versioned)
        failed.setattr(preferences, "asave_global_conversation_settings_versioned", save)
        await life_settings.load(b)
        assert not await life_settings.change(a, not enabled, current=a.current)
        await life_settings.apply_saved(older.snapshot)
        assert life_settings.fields(a)["creation_enabled"] is None
        assert not await life_settings.change(b, enabled, current=b.current)
        save.assert_not_awaited()
        broadcast.assert_not_awaited()
        assert not studio.writing and studio.working is enabled and studio._timer is timer

    await life_settings.load(a)
    assert life_settings.fields(b)["creation_enabled"] is enabled and studio._timer is timer
    assert await life_settings.change(b, not enabled, current=b.current)
    await studio.wait_active_save()
    assert studio.working is not enabled


async def test_failed_read_invalidates_an_edit_waiting_for_the_same_revision(desks, monkeypatch):
    a, b, _, _ = desks
    await life_settings.load(a)
    entered, release = asyncio.Event(), asyncio.Event()

    async def fail_read(**kwargs):
        entered.set()
        await release.wait()
        raise OSError

    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", fail_read)
    save = AsyncMock(wraps=preferences.asave_global_conversation_settings_versioned)
    monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned", save)
    loading = asyncio.create_task(life_settings.load(b))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        click = asyncio.create_task(life_settings.change(a, True, current=a.current))
        await asyncio.sleep(0)  # The click has observed the previous, still readable view.
        assert not click.done()
    finally:
        release.set()
        await loading
    assert not await click
    save.assert_not_awaited()


async def test_no_silent_retry_after_a_version_conflict_or_a_stale_page(desks):
    a, _, path, broadcast = desks
    assert not await life_settings.change(a, True, current=lambda: True)
    await life_settings.load(a)
    assert not await life_settings.change(a, True, current=lambda: False)
    stale = asyncio.Event()
    asyncio.get_running_loop().call_soon(stale.set)
    assert not await life_settings.change(a, True, current=lambda: not stale.is_set())
    assert not await life_settings.change(a, 1, current=lambda: True)
    assert not path.exists()
    saved = await preferences.asave_global_conversation_settings_versioned({"companionFocus": False})
    assert not await life_settings.change(a, True, current=lambda: True)
    assert preferences.load_global_conversation_settings_snapshot() == saved.snapshot
    broadcast.assert_not_awaited()
    assert await life_settings.change(a, True, current=lambda: True)
    broadcast.assert_awaited_once_with(2, ["companionHobbies"])


@pytest.mark.parametrize("enabled", [True, False])
async def test_window_replaced_while_waiting_for_preferences_cannot_toggle_creation(desks, monkeypatch, enabled):
    a, b, path, broadcast = desks
    path.write_text(json.dumps([dict(model_path=GLOBAL_CONVERSATION_KEY, companionHobbies=enabled)]))
    before = path.read_bytes()
    socket = a.manager.websocket = SimpleNamespace(_neko_action_scope="first", send_json=AsyncMock())
    await life_surface.handle(a.manager, socket, {"op": "sync"})
    view = socket.send_json.await_args.args[0]
    assert view["creation_enabled"] is enabled

    loop = asyncio.get_running_loop()
    waiting = asyncio.Event()
    store_lock = preferences.preferences_store_lock

    def entering_store(*args, **kwargs):
        loop.call_soon_threadsafe(waiting.set)
        return store_lock(*args, **kwargs)

    monkeypatch.setattr(preferences, "preferences_store_lock", entering_store)
    with preferences._PREFERENCES_THREAD_LOCK:
        click = asyncio.create_task(life_surface.handle(a.manager, socket, {
            "op": "disable" if enabled else "enable", "revision": view["revision"],
        }))
        await asyncio.wait_for(waiting.wait(), timeout=5)
        a.manager.websocket = SimpleNamespace(_neko_action_scope="replacement", send_json=AsyncMock())
    await click
    assert path.read_bytes() == before
    assert life_settings.fields(b)["creation_enabled"] is enabled
    broadcast.assert_not_awaited()


async def test_simultaneous_clicks_share_one_commit_and_one_broadcast(desks, monkeypatch):
    a, b, _, broadcast = desks
    await life_settings.load(a)
    save = AsyncMock(wraps=preferences.asave_global_conversation_settings_versioned)
    monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned", save)
    results = await asyncio.gather(*(life_settings.change(role, True, current=lambda: True) for role in (a, b)))
    assert sorted(results) == [False, True]
    save.assert_awaited_once_with({"companionHobbies": True}, expected_revision=0, still_current=ANY)
    broadcast.assert_awaited_once_with(1, ["companionHobbies"])


async def test_closing_a_page_after_commit_cannot_leave_other_studios_running(desks, monkeypatch):
    a, b, path, broadcast = desks
    path.with_name(FIRST_WORK_MARKER).touch()
    await life_settings.load(a)
    committed, release = asyncio.Event(), asyncio.Event()
    write = preferences.asave_global_conversation_settings_versioned

    async def save(*args, **kwargs):
        result = await write(*args, **kwargs)
        committed.set()
        await release.wait()
        return result

    monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned", save)
    click = asyncio.create_task(life_settings.change(a, False, current=a.current))
    await asyncio.wait_for(committed.wait(), timeout=5)
    click.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await click
    assert preferences.load_global_conversation_settings() == {"companionHobbies": False}
    assert life_settings.fields(b)["creation_enabled"] is False and b.component("life").disabled
    broadcast.assert_awaited_once_with(1, ["companionHobbies"])


@pytest.mark.parametrize("boundary", ["save", "page", "desk", "broadcast"])
async def test_unconfirmed_changes_never_report_success(desks, monkeypatch, boundary):
    a, b, path, broadcast = desks
    await life_settings.load(a)
    active = True
    if boundary == "save":
        monkeypatch.setattr(preferences, "asave_global_conversation_settings_versioned",
                            AsyncMock(side_effect=OSError("busy")))
    elif boundary == "desk":
        original = a.component("life").creation_changed
        monkeypatch.setattr(a.component("life"), "creation_changed", Mock(side_effect=RuntimeError))
    elif boundary == "broadcast":
        broadcast.side_effect = OSError("closed")
    else:
        def leave(*args):
            nonlocal active
            active = False

        broadcast.side_effect = leave
    assert not await life_settings.change(a, True, current=lambda: active)
    if boundary == "save":
        assert not path.exists()
        broadcast.assert_not_awaited()
    else:
        assert preferences.load_global_conversation_settings() == {"companionHobbies": True}
        assert life_settings.fields(b)["creation_enabled"] is True and not b.component("life").disabled
        if boundary == "desk":
            monkeypatch.setattr(a.component("life"), "creation_changed", original)
            await life_settings.load(a)
            assert not a.component("life").disabled
        broadcast.assert_awaited_once()
