"""An installed studio observes the same writable root as the storage router."""

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import install_life, install_work
from tests.unit.test_installed_work import _role, _say
from utils.cloudsave_runtime import (
    ROOT_MODE_MAINTENANCE_READONLY,
    ROOT_MODE_NORMAL,
    MaintenanceModeError,
    set_root_mode,
)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_CLOUDSAVE_DISABLED", raising=False)
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    state = {}
    return SimpleNamespace(
        app_docs_dir=tmp_path, local_state_dir=tmp_path,
        ensure_local_state_directory=tmp_path.is_dir,
        load_root_state=state.copy, save_root_state=state.update,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_maintenance_stops_studio_creation_and_retirement_credit(storage, existing):
    owner = _role()
    owner.manager._config_manager = storage
    owner.component("work").clock = lambda: 100.0
    install_life.install(owner)
    studio = owner.component("life")
    book = HobbyLedger(*studio.identity, create=False)
    if existing:
        _say(owner, "/neko work")
        await studio.settle()
        assert studio.work is not None
        before = book.path.read_bytes()
        owner.component("work").clock = lambda: 220.0

    # Only the storage mode changes. Retirement follows the shutdown request.
    set_root_mode(storage, ROOT_MODE_MAINTENANCE_READONLY)
    if not existing:
        _say(owner, "/neko work")
        await studio.settle()
    await owner.aclose()

    if existing:
        assert book.path.read_bytes() == before
        assert book.read().seconds == 0
    else:
        assert not book.path.parent.exists()


@pytest.mark.asyncio
async def test_withdrawn_reentry_does_not_drop_earned_time_on_the_original(storage, monkeypatch):
    owner = _role()
    owner.manager._config_manager = storage
    desk = owner.component("work")
    now = [0.0]
    desk.clock = lambda: now[0]
    install_life.install(owner)
    studio = owner.component("life")
    book = HobbyLedger(*studio.identity, create=False)
    entering, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    visit = HobbyLedger.visit

    def pause_before_selection(self, *args, authorized, **kwargs):
        def check():
            loop.call_soon_threadsafe(entering.set)
            assert release.wait(5)
            return authorized()

        return visit(self, *args, authorized=check, **kwargs)

    try:
        _say(owner, "/neko work")
        await studio.settle()
        original = studio.work
        monkeypatch.setattr(HobbyLedger, "visit", pause_before_selection)
        now[0] = 30.0
        _say(owner, "/neko leisure")
        _say(owner, "/neko work")
        await asyncio.wait_for(entering.wait(), 2)
        now[0] += 15
        _say(owner, "/neko leisure")
        release.set()
        await studio.settle()
        assert book.read(original.id).seconds == 45
        assert studio.pending_seconds() == 0
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.parametrize("layout", ["rollback", "wal"])
def test_maintenance_snapshot_never_recovers_a_journal_or_creates_wal_files(storage, layout):
    book = HobbyLedger(storage.app_docs_dir / "companion", "A", config_manager=storage)
    assert book.prefer("palette", "blue")
    with closing(sqlite3.connect(book.path)) as db:
        if layout == "rollback":
            # Copy a spilled, uncommitted transaction, then close the real writer.
            db.execute("PRAGMA cache_size=1")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("INSERT INTO preferences VALUES('pending', zeroblob(262144))")
            files = {path: path.read_bytes() for path in book.path.parent.iterdir()}
            assert len(files) == 2
        else:
            assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    if layout == "rollback":
        for path, data in files.items():
            path.write_bytes(data)
    before = {path: path.read_bytes() for path in book.path.parent.iterdir()}
    set_root_mode(storage, ROOT_MODE_MAINTENANCE_READONLY)
    with pytest.raises((sqlite3.DatabaseError, ValueError)):
        book.snapshot(include_draft=True, include_stage_result=True)
    assert {path: path.read_bytes() for path in book.path.parent.iterdir()} == before
    if layout == "rollback":
        set_root_mode(storage, ROOT_MODE_NORMAL)
        assert book.prefer("palette", "mint")
        assert book.preferences() == {"palette": "mint"}


def test_open_ledger_rechecks_root_state_for_writes_but_keeps_reads(storage):
    book = HobbyLedger(storage.app_docs_dir / "companion", "A", config_manager=storage)
    assert book.prefer("palette", "blue")
    set_root_mode(storage, ROOT_MODE_MAINTENANCE_READONLY)
    with pytest.raises(MaintenanceModeError):
        book.prefer("palette", "mint")
    assert book.preferences() == {"palette": "blue"}
    set_root_mode(storage, ROOT_MODE_NORMAL)
    assert book.prefer("palette", "mint")
    assert book.preferences() == {"palette": "mint"}


@pytest.mark.asyncio
@pytest.mark.parametrize("readonly", [False, True])
async def test_open_retry_rechecks_storage_mode_before_creating_a_draft(storage, monkeypatch, readonly):
    from utils.cloudsave_runtime import fence

    owner = _role()
    owner.manager._config_manager = storage
    install_life.install(owner)
    studio = owner.component("life")
    book = HobbyLedger(*studio.identity, create=False)
    try:
        with monkeypatch.context() as busy:
            busy.setattr(fence, "acquire_cloud_apply_lock", lambda *_: False)
            _say(owner, "/neko work")
            await asyncio.shield(studio._worker)
            assert studio._retry is not None and not book.path.exists()
        if readonly:
            set_root_mode(storage, ROOT_MODE_MAINTENANCE_READONLY)
        studio._retry._run()
        await asyncio.shield(studio._worker)
        assert studio._retry is None
        if readonly:
            assert not book.path.exists() and studio._timer is None
        else:
            assert studio.work == book.read() and studio._timer is not None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_persistent_root_lock_failure_stops_retrying_without_claiming_progress(storage, monkeypatch):
    from utils.cloudsave_runtime import fence

    owner = _role()
    owner.manager._config_manager = storage
    desk = owner.component("work")
    desk.clock = lambda: 100.0
    install_life.install(owner)
    studio = owner.component("life")
    book = HobbyLedger(*studio.identity, create=False)
    try:
        _say(owner, "/neko work")
        await studio.settle()
        desk.clock = lambda: 190.0
        with monkeypatch.context() as denied:
            # The shared transaction exposes only False, even for lock-file I/O errors.
            acquire = Mock(return_value=False)
            denied.setattr(fence, "acquire_cloud_apply_lock", acquire)
            _say(owner, "/neko leisure")
            read = _say(owner, "/neko desk")
            await asyncio.shield(studio._worker)
            for _ in install_life._BUSY_RETRIES:
                studio._retry._run()
                await asyncio.shield(studio._worker)
            assert acquire.call_count == 4 and studio._retry is None
            assert json.loads(read()) == {"studio": "unavailable"}
            assert studio.pending_seconds() == 90 and book.read().seconds == 0
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("after_busy", ["released", "readonly", "reselected"])
async def test_credit_after_transient_root_contention(storage, monkeypatch, after_busy):
    from utils.cloudsave_runtime import fence

    owner = _role()
    owner.manager._config_manager = storage
    desk = owner.component("work")
    desk.clock = lambda: 100.0
    install_life.install(owner)
    studio = owner.component("life")
    book = HobbyLedger(*studio.identity, create=False)
    ids = []
    advance = HobbyLedger.advance_interval

    def record_credit(self, *args, **kwargs):
        ids.append(kwargs["event_id"])
        return advance(self, *args, **kwargs)

    monkeypatch.setattr(HobbyLedger, "advance_interval", record_credit)
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", ())
    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await studio.settle()
        original = studio.work
        assert original.kind == "cover"
        desk.clock = lambda: 190.0
        with monkeypatch.context() as busy:
            busy.setattr(fence, "acquire_cloud_apply_lock", lambda *_: False)
            _say(owner, "/neko leisure")
            await asyncio.wait_for(asyncio.shield(studio._worker), 2)
            assert book.read().seconds == 0
            assert studio.pending_seconds() == 90

        if after_busy == "readonly":
            set_root_mode(storage, ROOT_MODE_MAINTENANCE_READONLY)
        elif after_busy == "reselected":
            book.visit(studio.today(), choice="journal")
            assert book.visit(studio.today(), choice="cover").selection != original.selection

        _say(owner, "/neko desk")
        await studio.settle()
        assert studio.pending_seconds() == 0
        assert len(ids) == 2 and ids[0] == ids[1]
        set_root_mode(storage, ROOT_MODE_NORMAL)
        _say(owner, "/neko desk")
        await studio.settle()
        assert len(ids) == 2
        assert book.read(original.id).seconds == (90 if after_busy == "released" else 0)
    finally:
        await owner.aclose()
