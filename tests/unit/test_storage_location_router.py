import asyncio
import concurrent.futures
import builtins
import json
import logging
import os
import shutil
import threading
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from main_routers import storage_location_router as storage_location_router_module
from main_routers.shared_state import init_shared_state
from utils.cloudsave_runtime import CLOUDSAVE_DISABLED_ENV, ROOT_MODE_MAINTENANCE_READONLY
from utils import native_directory
from utils import storage_location_bootstrap as storage_location_bootstrap_module
from utils.config_manager import ConfigManager, reset_config_manager_cache
from utils.config_manager import storage_roots as storage_roots_module
from utils.storage_layout import resolve_storage_layout
from utils.storage_migration import (
    create_pending_storage_migration,
    get_storage_migration_path,
    load_storage_migration,
    run_pending_storage_migration,
    save_storage_migration,
)
from utils.storage_policy import (
    get_storage_policy_path,
    load_storage_policy,
    normalize_runtime_root,
    resolve_anchor_root,
    save_storage_policy,
)
from utils import file_utils as file_utils_module
from utils.file_utils import atomic_write_json


@pytest.mark.unit
def test_rollback_does_not_compare_recovery_overlay_as_disk_state(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    before = manager.load_root_state()
    before["mode"] = "deferred_init"
    manager.save_root_state(before)
    snapshot = storage_location_router_module._snapshot_storage_mutation_state(
        manager, anchor_root=manager.anchor_root,
    )
    manager.save_root_state({**before, "mode": "normal", "current_root": "changed"})
    monkeypatch.setattr(manager, "load_root_state", lambda: dict(before))
    monkeypatch.setattr(manager, "_has_selected_root_unavailable_recovery_override", lambda: True)

    storage_location_router_module._restore_storage_mutation_state(
        manager, snapshot, anchor_root=manager.anchor_root,
    )

    assert json.loads(manager.root_state_path.read_text(encoding="utf-8")) == before


@pytest.mark.unit
@pytest.mark.parametrize("persist_recovery", [False, True])
async def test_recovery_overlay_unchanged_disk_skips_unwritable_root_restore(tmp_path, monkeypatch, persist_recovery):
    manager = _make_real_config_manager(tmp_path)
    monkeypatch.setattr(manager, "_has_selected_root_unavailable_recovery_override", lambda: True)
    before = manager.load_root_state()
    manager.save_root_state(before if persist_recovery else manager.load_raw_root_state())
    root_bytes = manager.root_state_path.read_bytes()
    restores = []
    def deny_root_write(*args, **kwargs):
        restores.append(1)
        raise PermissionError("state directory unwritable")
    def deny_policy_write():
        raise PermissionError("state directory unwritable")
    monkeypatch.setattr(manager, "save_root_state", deny_root_write)
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=deny_policy_write,
    )
    assert error["error_code"] == "storage_policy_write_failed"
    assert restores == []
    assert manager.root_state_path.read_bytes() == root_bytes


@pytest.mark.unit
async def test_root_state_snapshot_read_error_is_classified_without_writes(tmp_path, monkeypatch):
    manager = _DummyConfigManager(tmp_path)
    def deny_read():
        raise PermissionError("private-path")
    monkeypatch.setattr(manager, "load_root_state_with_raw", deny_read)
    writes = []
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: writes.append(1),
    )
    assert error["error_code"] == "storage_state_unreadable"
    assert "private-path" not in error["error"]
    assert writes == []


@pytest.mark.unit
@pytest.mark.parametrize("cancel", [False, True])
async def test_cancelled_failed_worker_is_not_rolled_back_twice(tmp_path, monkeypatch, cancel):
    manager = _DummyConfigManager(tmp_path)
    restores = []
    async def failed_write(*args, snapshot_out, **kwargs):
        snapshot_out.update({"root_state": manager.load_root_state(), "_write_outcome": "rolled_back"})
        if cancel:
            raise asyncio.CancelledError
        raise OSError("write failed")
    monkeypatch.setattr(storage_location_router_module, "_apply_storage_mutation_writes", failed_write)
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", lambda *a, **k: restores.append(1))
    call = storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: None,
    )
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await call
    else:
        _, error = await call
        assert error["error_code"] == "storage_policy_write_failed"
    assert restores == []


@pytest.mark.unit
async def test_unknown_write_outcome_does_not_claim_recovery(tmp_path, monkeypatch):
    manager = _DummyConfigManager(tmp_path)
    async def unknown_write(*args, snapshot_out, **kwargs):
        snapshot_out["root_state"] = manager.load_root_state()
        raise OSError("unknown outcome")
    monkeypatch.setattr(storage_location_router_module, "_apply_storage_mutation_writes", unknown_write)
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: None,
    )
    assert error["error_code"] == "storage_policy_rollback_failed"


@pytest.mark.unit
async def test_snapshot_busy_read_retries_in_worker(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b'{invalid json retained verbatim')
    reads = []
    original_read = Path.read_bytes
    def busy_once(state_path):
        reads.append(1)
        if len(reads) == 1:
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        return original_read(state_path)
    monkeypatch.setattr(Path, "read_bytes", busy_once)
    preimage = await asyncio.to_thread(storage_location_router_module._read_state_file_preimage, path)
    assert preimage == {"existed": True, "bytes": b'{invalid json retained verbatim'}
    assert reads == [1, 1]


@pytest.mark.unit
async def test_executor_failure_is_not_diagnosed_as_unwritable_directory(tmp_path, monkeypatch):
    manager = _DummyConfigManager(tmp_path)
    async def reject_job(job):
        raise RuntimeError("cannot schedule new futures after shutdown")
    monkeypatch.setattr(storage_location_router_module, "_run_locked_storage_job", reject_job)
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: None,
    )
    assert error["error_code"] == "storage_operation_failed"
    assert "可写" not in error["error"]
    assert "已恢复" not in error["error"]


@pytest.mark.unit
@pytest.mark.parametrize("restore_fails", [False, True])
async def test_barrier_rollback_cancellation_is_propagated(tmp_path, monkeypatch, restore_fails):
    manager = _DummyConfigManager(tmp_path)
    started = threading.Event()
    finish = threading.Event()
    finished = threading.Event()
    async def fail_release(**kwargs):
        raise RuntimeError("barrier release failed")
    def restore(*args, **kwargs):
        started.set()
        try:
            assert finish.wait(3)
            if restore_fails:
                raise RuntimeError("rollback failed")
        finally:
            finished.set()
    monkeypatch.setattr(storage_location_router_module, "_release_storage_startup_barrier_if_needed", fail_release)
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", restore)
    task = asyncio.create_task(storage_location_router_module._release_storage_startup_barrier_result(
        manager, snapshot={"root_state": manager.load_root_state()}, anchor_root=manager.anchor_root, reason="test",
    ))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


@pytest.mark.unit
def test_corrupt_root_state_remains_logged(tmp_path, caplog, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    manager.root_state_path.parent.mkdir(parents=True, exist_ok=True)
    manager.root_state_path.write_text("{truncated", encoding="utf-8")
    logger = storage_roots_module.logger
    caplog.clear()
    # The app logger stops propagation to root, where caplog normally listens.
    # Capture directly and stop propagation locally to avoid duplicate capture
    # when the app logger has not been initialized yet.
    logger.addHandler(caplog.handler)
    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(logger, "propagate", False)
            with caplog.at_level(logging.ERROR, logger=logger.name):
                with pytest.raises(json.JSONDecodeError):
                    manager.load_root_state()
    finally:
        logger.removeHandler(caplog.handler)
    assert "加载 JSON 文件失败" in caplog.text
    assert "root_state.json" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("error_type", [AttributeError, KeyError])
async def test_root_snapshot_programming_error_is_not_reported_as_unreadable(tmp_path, monkeypatch, error_type):
    manager = _DummyConfigManager(tmp_path)
    def broken_loader():
        raise error_type("private-programming-error")
    monkeypatch.setattr(manager, "load_root_state_with_raw", broken_loader)
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: None,
    )
    assert error["error_code"] == "storage_operation_failed"
    assert "private-" not in error["error"]


@pytest.mark.unit
def test_unavailable_root_recovery_ignores_untouched_unreadable_migration(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    unavailable = tmp_path / "offline" / "N.E.K.O"
    save_storage_policy(manager, selected_root=unavailable, selection_source="custom")
    manager = _make_real_config_manager(tmp_path)
    path = get_storage_migration_path(manager, anchor_root=_route_anchor_root(manager))
    path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    with _build_client(manager) as client:
        response = client.post("/api/storage/location/select", json={
            "selected_root": str(manager.app_docs_dir), "selection_source": "current",
        })
    assert response.status_code == 200
    assert response.json()["result"] == "continue_current_session"
    assert path.is_dir()


@pytest.mark.unit
def test_restart_restore_unchanged_root_skips_write(tmp_path, monkeypatch):
    manager = _DummyConfigManager(tmp_path)
    writes = []
    def deny_write(*args):
        writes.append(1)
        raise PermissionError("directory unwritable")
    before = manager.load_root_state()
    monkeypatch.setattr(manager, "save_root_state", deny_write)
    storage_location_router_module._restore_storage_mutation_state(
        manager, {"include_policy": False, "root_state": before, "migration_preimage": {"existed": False, "bytes": None}},
        anchor_root=manager.anchor_root,
    )
    assert writes == []


@pytest.mark.unit
@pytest.mark.parametrize("unexpected", [False, True])
def test_restart_reports_partial_rollback_failure(tmp_path, monkeypatch, unexpected):
    manager = _DummyConfigManager(tmp_path)
    def shutdown():
        raise RuntimeError("shutdown failed")
    def deny_restore(*args, **kwargs):
        if unexpected:
            raise RuntimeError("private-worker-error")
        raise storage_location_router_module._StorageRollbackPartialError([
            ("root_state", manager.anchor_root / "state" / "root_state.json", PermissionError("private-path")),
        ])
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", deny_restore)
    with _build_client(manager, request_app_shutdown=shutdown) as client:
        response = client.post("/api/storage/location/restart", json={
            "selected_root": str(tmp_path / "new-storage" / "N.E.K.O"), "selection_source": "custom",
        })
    assert response.status_code == 500
    assert response.json()["error_code"] == "restart_rollback_failed"
    assert "private-path" not in response.json()["error"]
    assert response.json()["restart_mode"] == "migrate_after_shutdown"
    assert "private-worker-error" not in response.json()["error"]


@pytest.mark.unit
@pytest.mark.parametrize("raw", [b"null", b"[]", b"{truncated"])
async def test_invalid_root_state_aborts_before_writes(tmp_path, monkeypatch, raw):
    manager = _make_real_config_manager(tmp_path)
    manager.root_state_path.parent.mkdir(parents=True, exist_ok=True)
    manager.root_state_path.write_bytes(raw)
    writes = []
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=lambda: writes.append(1),
    )
    assert error["error_code"] == "storage_state_invalid"
    assert writes == []
    assert manager.root_state_path.read_bytes() == raw


@pytest.mark.unit
async def test_unchanged_preimage_busy_read_skips_unwritable_restore(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    path.write_bytes(b"unchanged")
    original_read = Path.read_bytes
    reads = []
    writes = []
    def busy_once(state_path):
        reads.append(1)
        if len(reads) == 1:
            error = PermissionError("busy")
            error.winerror = 32
            raise error
        return original_read(state_path)
    monkeypatch.setattr(Path, "read_bytes", busy_once)
    monkeypatch.setattr(file_utils_module, "atomic_write_bytes", lambda *a, **k: writes.append(1))
    await asyncio.to_thread(storage_location_router_module._restore_state_file_from_preimage,
                            path, {"existed": True, "bytes": b"unchanged"})
    assert reads == [1, 1]
    assert writes == []


@pytest.mark.unit
def test_root_snapshot_derives_recovery_from_one_raw_read(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    raw = manager.load_raw_root_state()
    reads = []
    def read_once(default_value=None, *, tolerate_replace=False):
        reads.append(1)
        return dict(raw)
    monkeypatch.setattr(manager, "load_raw_root_state", read_once)
    monkeypatch.setattr(manager, "_has_selected_root_unavailable_recovery_override", lambda: True)
    snapshot = storage_location_router_module._snapshot_storage_mutation_state(
        manager, anchor_root=manager.anchor_root,
    )
    assert reads == [1]
    assert snapshot["root_state_raw"] == raw
    assert snapshot["root_state"] == manager._build_selected_root_unavailable_recovery_state(raw)


@pytest.mark.unit
def test_barrier_release_reports_failed_rollback(tmp_path, monkeypatch):
    manager = _DummyConfigManager(tmp_path)
    def release(reason=None):
        raise RuntimeError("private-barrier-error")
    def deny_restore(*args, **kwargs):
        raise RuntimeError("private-rollback-error")
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", deny_restore)
    with _build_client(manager, release_storage_startup_barrier=release) as client:
        response = client.post("/api/storage/location/select", json={
            "selected_root": str(manager.app_docs_dir), "selection_source": "current",
        })
    assert response.status_code == 500
    assert response.json()["error_code"] == "startup_release_rollback_failed"
    assert "private-" not in response.json()["error"]
    assert response.json()["phase"] == "startup_release"


@pytest.mark.unit
async def test_root_snapshot_and_rollback_tolerate_busy_reads(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    manager.save_root_state(manager.load_raw_root_state())
    original_read = file_utils_module.read_json
    reads = []
    writes = []
    def busy_read(path, **kwargs):
        if Path(path) == manager.root_state_path:
            reads.append(1)
            if len(reads) in (1, 3):
                exc = PermissionError("sharing violation")
                exc.winerror = 32
                raise exc
        return original_read(path, **kwargs)
    def deny_root_write(*args, **kwargs):
        writes.append(1)
        raise PermissionError("directory not writable")
    def deny_mutation():
        raise PermissionError("initial write denied")
    monkeypatch.setattr(file_utils_module, "read_json", busy_read)
    monkeypatch.setattr(manager, "save_root_state", deny_root_write)
    _, error = await storage_location_router_module._apply_storage_mutation_writes_or_rollback(
        manager, anchor_root=manager.anchor_root, snapshot_out={}, write=deny_mutation,
    )
    assert error["error_code"] == "storage_policy_write_failed"
    assert reads == [1, 1, 1, 1]
    assert writes == []


@pytest.mark.unit
async def test_plain_root_read_does_not_retry_access_denied(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    before = manager.load_raw_root_state()
    manager.save_root_state(before)
    original_open = builtins.open
    reads = []
    def denied_once(path, *args, **kwargs):
        if path in (manager.root_state_path, str(manager.root_state_path)):
            reads.append(1)
            if len(reads) == 1:
                error = PermissionError("access denied")
                error.winerror = 5
                raise error
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", denied_once)
    with pytest.raises(storage_location_router_module.LocalStateDirectoryError):
        manager.load_root_state()
    assert reads == [1]
    reads.clear()
    semantic, raw = await asyncio.to_thread(manager.load_root_state_with_raw)
    assert reads == [1, 1]
    assert semantic == raw == before


@pytest.mark.unit
@pytest.mark.parametrize("retry", [False, True])
def test_json_loader_default_and_missing_contract_is_shared(tmp_path, retry):
    manager = _make_real_config_manager(tmp_path)
    reader = file_utils_module.read_json_tolerating_replace if retry else None
    missing = tmp_path / "missing-state.json"
    with pytest.raises(FileNotFoundError):
        manager._load_json_file(missing, reader=reader)
    default = {"nested": {"value": 1}}
    restored = manager._load_json_file(missing, default, reader=reader)
    restored["nested"]["value"] = 2
    assert default["nested"]["value"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("override", [False, True])
def test_raw_root_snapshot_is_not_aliased_to_semantic_state(tmp_path, monkeypatch, override):
    manager = _make_real_config_manager(tmp_path)
    manager.save_root_state({**manager.load_raw_root_state(), "nested": {"value": 1}})
    monkeypatch.setattr(manager, "_has_selected_root_unavailable_recovery_override", lambda: override)
    semantic, raw = manager.load_root_state_with_raw()
    semantic["nested"]["value"] = 2
    assert raw["nested"]["value"] == 1


@pytest.mark.unit
async def test_absent_preimage_restore_retries_busy_unlink(tmp_path, monkeypatch):
    path = tmp_path / "new-checkpoint.json"
    path.write_bytes(b"new state")
    original_unlink = Path.unlink
    attempts = []
    def busy_once(state_path, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            exc = PermissionError("sharing violation")
            exc.winerror = 32
            raise exc
        return original_unlink(state_path, **kwargs)
    monkeypatch.setattr(Path, "unlink", busy_once)
    await asyncio.to_thread(storage_location_router_module._restore_state_file_from_preimage,
                            path, {"existed": False, "bytes": None})
    assert attempts == [1, 1]
    assert not path.exists()


@pytest.mark.unit
@pytest.mark.parametrize("cancel", [False, True])
async def test_plain_selection_restores_root_modified_by_barrier_release(tmp_path, cancel):
    manager = _DummyConfigManager(tmp_path)
    before = manager.load_root_state()
    migration_path = get_storage_migration_path(manager, anchor_root=_route_anchor_root(manager))
    migration_path.mkdir(parents=True, exist_ok=True)
    async def release(reason=None):
        manager.save_root_state({**before, "last_successful_boot_at": "new-boot-marker"})
        if cancel:
            raise asyncio.CancelledError
        raise RuntimeError("initialization failed after marking startup successful")
    with _build_client(manager, release_storage_startup_barrier=release):
        call = storage_location_router_module._post_storage_location_select_locked(
            storage_location_router_module.StorageLocationSelectionRequest(
                selected_root=str(manager.app_docs_dir), selection_source="current",
            ), Response(),
        )
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await call
        else:
            result = await call
            assert result["error_code"] == "startup_release_failed"
    assert manager.load_root_state() == before
    assert migration_path.is_dir()


@pytest.mark.unit
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_restart_migration_write_failure_rolls_back_in_original_job(tmp_path, monkeypatch, rollback_fails):
    manager = _DummyConfigManager(tmp_path)
    before = manager.load_root_state()
    jobs = []
    real_run_job = storage_location_router_module._run_locked_storage_job
    async def spy_job(job):
        jobs.append(job)
        return await real_run_job(job)
    def deny_mode(*args, **kwargs):
        raise PermissionError("mode write denied after checkpoint creation")
    monkeypatch.setattr(storage_location_router_module, "_run_locked_storage_job", spy_job)
    monkeypatch.setattr(storage_location_router_module, "set_root_mode", deny_mode)
    if rollback_fails:
        def deny_restore(*args, **kwargs):
            raise PermissionError("private-restore-path")
        monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", deny_restore)
    with _build_client(manager, request_app_shutdown=lambda: None) as client:
        response = client.post("/api/storage/location/restart", json={
            "selected_root": str(tmp_path / "new-storage" / "N.E.K.O"), "selection_source": "custom",
        })
    assert response.status_code == 500
    assert response.json()["error_code"] == (
        "restart_rollback_failed" if rollback_fails else "storage_policy_write_failed"
    )
    assert response.json()["restart_mode"] == "migrate_after_shutdown"
    assert "private-" not in response.json()["error"]
    # Other job is route bootstrap reconciliation; no separate rollback job.
    assert sum(getattr(job, "__name__", "") == "_job" for job in jobs) == 1
    assert not any(getattr(job, "func", None) in (
        storage_location_router_module._restore_storage_mutation_state,
    ) for job in jobs)
    if rollback_fails:
        return
    assert not get_storage_migration_path(manager, anchor_root=_route_anchor_root(manager)).exists()
    assert manager.load_root_state() == before


@pytest.mark.unit
async def test_restart_rebind_cancelled_write_restores_only_once(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    selected = tmp_path / "offline" / "N.E.K.O"
    save_storage_policy(manager, selected_root=selected, selection_source="custom")
    manager = _make_real_config_manager(tmp_path)
    selected.mkdir(parents=True, exist_ok=True)
    restores = []
    real_restore = storage_location_router_module._restore_storage_mutation_state
    def restore(*args, **kwargs):
        restores.append(1)
        return real_restore(*args, **kwargs)
    async def cancelled_write(config_manager, *, anchor_root, snapshot_out, write, include_policy=True, include_migration=True):
        snapshot_out.update(storage_location_router_module._snapshot_storage_mutation_state(
            config_manager, anchor_root=anchor_root,
        ))
        write()
        snapshot_out["_write_outcome"] = "success"
        raise asyncio.CancelledError
    monkeypatch.setattr(storage_location_router_module, "_apply_storage_mutation_writes", cancelled_write)
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", restore)
    with _build_client(manager, request_app_shutdown=lambda: None):
        with pytest.raises(asyncio.CancelledError):
            await storage_location_router_module._post_storage_location_restart_locked(
                storage_location_router_module.StorageLocationSelectionRequest(
                    selected_root=str(selected), selection_source="current",
                ), Response(),
            )
    assert restores == [1]


@pytest.mark.unit
@pytest.mark.parametrize("unreadable", [False, True])
def test_restart_preserves_raw_checkpoint_on_snapshot_or_shutdown_failure(tmp_path, monkeypatch, unreadable):
    manager = _DummyConfigManager(tmp_path)
    path = get_storage_migration_path(manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = b'{ "status": "completed", "custom": 7 }\n'
    path.write_bytes(original)
    original_read = Path.read_bytes
    def read_bytes(state_path):
        if unreadable and state_path == path:
            raise PermissionError("private-checkpoint-path")
        return original_read(state_path)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    shutdown_calls = []
    def shutdown():
        shutdown_calls.append(1)
        raise RuntimeError("private-shutdown-path")
    before = manager.load_root_state()
    with _build_client(manager, request_app_shutdown=shutdown) as client:
        response = client.post("/api/storage/location/restart", json={
            "selected_root": str(tmp_path / "new-storage" / "N.E.K.O"),
            "selection_source": "custom",
        })
    assert response.status_code == 500
    assert response.json()["error_code"] == ("storage_state_unreadable" if unreadable else "restart_schedule_failed")
    assert "private-" not in response.json()["error"]
    if unreadable:
        assert "状态文件当前无法读取" in response.json()["error"]
    else:
        assert response.json()["error"] == "受控关闭启动失败，请稍后重试。"
    assert original_read(path) == original
    assert manager.load_root_state() == before
    assert len(shutdown_calls) == (0 if unreadable else 1)


class _DummyConfigManager:
    def __init__(self, tmp_path: Path):
        self.app_name = "N.E.K.O"
        self.app_docs_dir = tmp_path / "runtime" / self.app_name
        self.app_docs_dir.mkdir(parents=True, exist_ok=True)
        self._standard_root = tmp_path / "anchor-base"
        self.anchor_root = self._standard_root / self.app_name
        self.anchor_root.mkdir(parents=True, exist_ok=True)
        self.committed_selected_root = self.app_docs_dir
        self.reported_current_root = self.app_docs_dir
        self.recovery_committed_root_unavailable = False
        self.config_dir = self.app_docs_dir / "config"
        self.memory_dir = self.app_docs_dir / "memory"
        self.plugins_dir = self.app_docs_dir / "plugins"
        self.live2d_dir = self.app_docs_dir / "live2d"
        self.vrm_dir = self.app_docs_dir / "vrm"
        self.mmd_dir = self.app_docs_dir / "mmd"
        self.workshop_dir = self.app_docs_dir / "workshop"
        self.chara_dir = self.app_docs_dir / "character_cards"
        self.avatar_tools_dir = self.app_docs_dir / "avatar_tools"
        self._readable_live2d_dir = None
        self.is_windows_cfa_fallback_active = False
        self._root_state = {
            "mode": "normal",
            "last_known_good_root": str(self.app_docs_dir),
            "last_migration_result": "",
            "last_migration_source": "",
        }

    def _get_standard_data_directory_candidates(self):
        return [self._standard_root]

    def get_legacy_app_root_candidates(self):
        return []

    @property
    def cloudsave_dir(self):
        return self.anchor_root / "cloudsave"

    @property
    def local_state_dir(self):
        return self.anchor_root / "state"

    def load_root_state(self):
        return dict(self._root_state)

    def load_raw_root_state(self, *, tolerate_replace=False):
        return dict(self._root_state)

    def load_root_state_with_raw(self):
        raw = self.load_raw_root_state()
        return dict(raw), raw

    def save_root_state(self, data):
        self._root_state = dict(data)

    def get_live2d_lookup_roots(self, *, prefer_writable: bool = True):
        ordered = [self.live2d_dir, self._readable_live2d_dir] if prefer_writable else [self._readable_live2d_dir, self.live2d_dir]
        return [path for path in ordered if path is not None]


def _make_real_config_manager(tmp_path: Path):
    standard_root = tmp_path / "anchor-base"
    patchers = [
        patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_path / "runtime-parent"),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[standard_root]),
    ]
    with patchers[0], patchers[1]:
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [standard_root]
    return config_manager


def _make_anchor_root_config_manager(tmp_path: Path):
    standard_root = tmp_path / "anchor-base"
    patchers = [
        patch.object(ConfigManager, "_get_documents_directory", return_value=standard_root),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[standard_root]),
    ]
    with patchers[0], patchers[1]:
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [standard_root]
    return config_manager


def _build_client(config_manager, *, request_app_shutdown=None, release_storage_startup_barrier=None):
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=config_manager,
        request_app_shutdown=request_app_shutdown,
        release_storage_startup_barrier=release_storage_startup_barrier,
    )
    app = FastAPI()
    app.include_router(storage_location_router_module.router)
    return TestClient(app)


@pytest.fixture
def storage_launch_environment(monkeypatch):
    reset_config_manager_cache()
    # Track the launcher's env writes even for values absent at test entry.
    for name in ("NEKO_RUNTIME_STATE_DIR", "NEKO_STORAGE_SELECTED_ROOT",
                 "NEKO_STORAGE_ANCHOR_ROOT", "NEKO_STORAGE_RUNTIME_LAYOUT", "NEKO_STORAGE_CLOUDSAVE_ROOT"):
        monkeypatch.setenv(name, "")
    try:
        yield
    finally:
        reset_config_manager_cache()


@pytest.fixture
def hobby_launch_roots(tmp_path, monkeypatch, storage_launch_environment):
    from launcher_core import runtime as launcher

    standard = tmp_path.resolve() / "standard"
    source = standard / "N.E.K.O"
    target = tmp_path.resolve() / "target" / "N.E.K.O"
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda _self: standard)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda _self: [standard])
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)

    (source / "config").mkdir(parents=True)
    (source / "config/characters.json").write_bytes(b"{}")
    assert not launcher._resolve_storage_layout_for_launch()["migration_result"]["attempted"]
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    save_storage_policy(manager, selected_root=source, selection_source="current")
    return manager, source, target


@pytest.mark.unit
@pytest.mark.parametrize("boundary", ["published", "backed_up", "sync_error"])
def test_hobby_rollback_launcher_reports_preserved_work_before_reselect(
    tmp_path, monkeypatch, hobby_launch_roots, boundary,
):
    from launcher_core import runtime as launcher
    from tests.unit.test_hobby_migration_recovery import _BOOK, _interrupt_publish, _original
    from utils import storage_migration as migration

    manager, source, target = hobby_launch_roots
    original = _original(source, "journal")
    previous = _original(target, "cover")
    _interrupt_publish(manager, source, target, monkeypatch, boundary)
    transaction = Path(migration.migration_transaction_root(load_storage_migration(manager)))

    def start():
        result = launcher._resolve_storage_layout_for_launch()
        assert result["layout"]["selected_root"] == str(source)
        return result["migration_result"]

    def client():
        return _build_client(launcher.get_config_manager("N.E.K.O", migrate=False))

    selection = {"selected_root": str(source), "selection_source": "recovered"}
    if boundary == "backed_up":
        publish = migration._publish_without_overwrite

        def unavailable(staged, destination, **kwargs):
            if destination.name.startswith("hobbies.neko-kept-"):
                raise OSError("cannot move the retained copy")
            return publish(staged, destination, **kwargs)

        with monkeypatch.context() as failure:
            failure.setattr(migration, "_publish_without_overwrite", unavailable)
            assert start()["error_code"] == "migration_hobby_keep_failed"
        with client() as api:
            status = api.get("/api/storage/location/status").json()
            assert not status["ready"] and status["blocking_reason"] == "migration_pending"
            detail = status["migration"]
            assert not detail["can_accept_target"]
            assert detail["status"] == "rollback_required"
            assert detail["error_code"] == "migration_hobby_keep_failed"
            assert Path(detail["transaction_root"]) == transaction
            assert not detail["retained_hobby_paths"]
            assert api.post("/api/storage/location/select", json=selection).status_code == 409
        assert (transaction / "stage" / _BOOK).read_bytes() == original
        assert (source / _BOOK).read_bytes() == original
        assert any(
            copy.is_file() and copy.read_bytes() == previous
            for copy in (target / _BOOK, transaction / "backup" / _BOOK)
        )

    assert start()["error_code"] == "migration_requires_newer_version"
    with client() as api:
        before = api.get("/api/storage/location/bootstrap").json()
        assert before["recovery_required"] and not before["migration_pending"]
        (location,) = before["migration"]["retained_hobby_paths"]
    kept = Path(location)
    assert kept.is_absolute() and kept.is_relative_to(target / "companion")
    assert not kept.is_relative_to(target / _BOOK.parent)
    assert not transaction.exists()
    assert not start()["attempted"]
    with client() as api:
        status = api.get("/api/storage/location/status").json()
        assert not status["ready"] and status["blocking_reason"] == "recovery_required"
        assert status["migration"]["retained_hobby_paths"] == [location]
        assert (kept / _BOOK.name).read_bytes() == original
        if boundary == "backed_up":
            # The user already archived this copy. Do not advertise a stale path.
            kept.rename(tmp_path / "archived")
            assert not api.get("/api/storage/location/bootstrap").json()["migration"]["retained_hobby_paths"]
        checkpoint_path = get_storage_migration_path(manager)
        if boundary == "sync_error":
            original_record = checkpoint_path.read_bytes()
            monkeypatch.setattr(migration, "_fsync_directory", Mock(side_effect=OSError("sync failed")))
        selected = api.post("/api/storage/location/select", json=selection).json()
        assert selected["result"] == "continue_current_session"
        assert api.get("/api/storage/location/status").json()["ready"]
        if boundary == "sync_error":
            assert checkpoint_path.read_bytes() == original_record
    assert not start()["attempted"]
    assert (source / _BOOK).read_bytes() == original
    assert (target / _BOOK).read_bytes() == previous
    retained = tmp_path / "archived" if boundary == "backed_up" else kept
    assert (retained / _BOOK.name).read_bytes() == original


@pytest.mark.unit
def test_recovery_launcher_requires_choice_if_original_moves_after_retention(
    tmp_path, monkeypatch, hobby_launch_roots,
):
    from launcher_core import runtime as launcher
    from tests.unit.test_hobby_migration_recovery import _BOOK, _interrupt_publish, _original
    from utils import storage_migration as migration

    manager, source, target = hobby_launch_roots
    original = _original(source, "journal")
    previous = _original(target, "cover")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(load_storage_migration(manager)))
    archived = tmp_path / "archived"
    remove = migration._remove_transaction

    def archive_before_cleanup(path):
        if path == transaction and not archived.exists():
            # The source was still present when the rollback saved its copy.
            (kept,) = (target / "companion").glob("hobbies.neko-kept-*")
            assert (kept / _BOOK.name).read_bytes() == original
            (source / _BOOK.parent).rename(archived)
        return remove(path)

    monkeypatch.setattr(migration, "_remove_transaction", archive_before_cleanup)
    first = launcher._resolve_storage_layout_for_launch()
    assert (archived / _BOOK.name).read_bytes() == original
    assert first["layout"]["selected_root"] == str(source)
    assert first["migration_result"]["error_code"] == "migration_requires_newer_version"
    restarted = launcher._resolve_storage_layout_for_launch()
    assert not restarted["migration_result"]["attempted"]
    assert restarted["layout"]["selected_root"] == str(source)
    with _build_client(launcher.get_config_manager("N.E.K.O", migrate=False)) as api:
        status = api.get("/api/storage/location/status").json()
        assert not status["ready"] and status["blocking_reason"] == "recovery_required"
        (location,) = status["migration"]["retained_hobby_paths"]
        selection = {"selected_root": str(source), "selection_source": "recovered"}
        assert api.post("/api/storage/location/select", json=selection).status_code == 200
        assert api.get("/api/storage/location/status").json()["ready"]
    assert (Path(location) / _BOOK.name).read_bytes() == original
    assert (target / _BOOK).read_bytes() == previous
    assert (archived / _BOOK.name).read_bytes() == original


@pytest.mark.unit
@pytest.mark.parametrize("other_visible", [False, True])
def test_unavailable_retained_hobby_notice_does_not_block_original_root(
    monkeypatch, hobby_launch_roots, other_visible,
):
    from launcher_core import runtime as launcher
    from tests.unit.test_hobby_migration_recovery import _BOOK, _interrupt_publish, _original

    manager, source, target = hobby_launch_roots
    original = _original(source, "journal")
    previous = _original(target, "cover")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    result = launcher._resolve_storage_layout_for_launch()["migration_result"]
    assert result["error_code"] == "migration_requires_newer_version"
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    checkpoint = load_storage_migration(manager)
    (saved,) = checkpoint["retained_hobby_paths"]
    kept = Path(saved)
    visible = []
    if other_visible:
        other = kept.with_name("hobbies.neko-kept-0123456789ab")
        other.mkdir()
        visible.append(str(other))
        info = other.stat()
        checkpoint["retained_hobby_receipts"][str(other)] = {"dev": info.st_dev, "ino": info.st_ino}
        save_storage_migration(manager, {**checkpoint, "retained_hobby_paths": [saved, *visible]})

    # Retention is complete. An unavailable notice must not prevent the
    # next launch from showing other copies or resuming at the original root.
    is_dir = Path.is_dir

    def unavailable(path):
        if path == kept:
            raise OSError("retained directory temporarily unavailable")
        return is_dir(path)

    monkeypatch.setattr(Path, "is_dir", unavailable)
    assert not launcher._resolve_storage_layout_for_launch()["migration_result"]["attempted"]
    with _build_client(launcher.get_config_manager("N.E.K.O", migrate=False)) as api:
        for endpoint in ("bootstrap", "status"):
            response = api.get(f"/api/storage/location/{endpoint}")
            assert response.status_code == 200
            assert response.json()["blocking_reason"] == "recovery_required"
            assert response.json()["migration"]["retained_hobby_paths"] == visible
        selection = {"selected_root": str(source), "selection_source": "recovered"}
        result = api.post("/api/storage/location/select", json=selection)
        assert result.status_code == 200 and result.json()["result"] == "continue_current_session"
        assert api.get("/api/storage/location/status").json()["ready"]
    monkeypatch.setattr(Path, "is_dir", is_dir)
    assert not launcher._resolve_storage_layout_for_launch()["migration_result"]["attempted"]
    with _build_client(launcher.get_config_manager("N.E.K.O", migrate=False)) as api:
        for endpoint in ("bootstrap", "status"):
            response = api.get(f"/api/storage/location/{endpoint}").json()
            assert not response["blocking_reason"]
            assert saved in response["migration"]["retained_hobby_paths"]
        lstat = Path.lstat

        def remounted(path):
            info = lstat(path)
            if path == kept:
                return os.stat_result((info.st_mode, info.st_ino, info.st_dev + 1, *info[3:]))
            return info

        with monkeypatch.context() as volume:
            volume.setattr(Path, "lstat", remounted)
            detail = api.get("/api/storage/location/status").json()["migration"]
            assert saved not in detail["retained_hobby_paths"]
            assert detail["unverified_hobby_paths"] == [saved]
        parked = kept.with_name("archived")
        kept.rename(parked)
        kept.mkdir()
        assert saved not in api.get("/api/storage/location/status").json()["migration"]["retained_hobby_paths"]
        kept.rmdir()
        parked.rename(kept)
    assert (kept / _BOOK.name).read_bytes() == (source / _BOOK).read_bytes() == original
    assert (target / _BOOK).read_bytes() == previous


@pytest.mark.unit
@pytest.mark.parametrize("arrival", ["none", "after-restart"])
def test_empty_preview_stays_bound_when_no_confirmation_dialog_was_needed(hobby_launch_roots, arrival):
    from tests.unit.test_hobby_migration_recovery import _BOOK, _original

    manager, source, target = hobby_launch_roots
    selection = {"selected_root": str(target), "selection_source": "legacy"}
    with _build_client(manager, request_app_shutdown=lambda: None) as api:
        preview = api.post("/api/storage/location/select", json=selection).json()
        assert not preview["requires_existing_target_confirmation"]
        selection["target_work_revision"] = preview["target_work_revision"]
        assert selection["target_work_revision"]
        assert api.post("/api/storage/location/restart", json=selection).status_code == 200

    if arrival == "after-restart":
        c = _original(target, "C")
    result = run_pending_storage_migration(manager)
    if arrival == "none":
        assert result["completed"]
    else:
        assert result["error_code"] == "target_confirmation_required"
        assert (target / _BOOK).read_bytes() == c
        assert Path(load_storage_policy(manager)["selected_root"]) == source


@pytest.mark.unit
@pytest.mark.parametrize("entry", ["preflight", "select"])
@pytest.mark.parametrize("change", ["same", "edited", "appeared", "missing-revision"])
def test_restart_uses_the_displayed_target_work(hobby_launch_roots, entry, change):
    from tests.unit.test_hobby_migration_recovery import _BOOK, _edit_journal, _original

    manager, source, target = hobby_launch_roots
    a = _original(source, "A")
    (target / "config").mkdir(parents=True)
    (target / "config/characters.json").write_bytes(b'{"current":"B"}')
    if change != "appeared":
        expected = _original(target, "B")

    selection = {"selected_root": str(target), "selection_source": "custom"}
    stops = []
    with _build_client(manager, request_app_shutdown=lambda: stops.append(True)) as api:
        root = "/api/storage/location/"
        preview = api.post(root + entry, json=selection).json()
        assert preview["requires_existing_target_confirmation"]
        if change == "appeared":
            expected = _original(target, "C")
        elif change == "edited":
            expected = _edit_journal(target / _BOOK)
        confirmed = {**selection, "confirm_existing_target_content": True}
        if change != "missing-revision":
            confirmed["target_work_revision"] = preview.get("target_work_revision", "")
        response = api.post(root + "restart", json=confirmed)
        if change != "same":
            assert response.status_code == 409 and response.json()["error_code"] == "target_confirmation_required"
            assert not stops and not load_storage_migration(manager)
            assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == expected
            # A fresh preview and an explicit new choice can go ahead.
            refreshed = api.post(root + "preflight", json=selection).json()
            confirmed["target_work_revision"] = refreshed["target_work_revision"]
            response = api.post(root + "restart", json=confirmed)
        assert response.status_code == 200 and stops == [True]
    assert run_pending_storage_migration(manager)["completed"]
    assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("selection", ["legacy", "recovered"])
@pytest.mark.parametrize("has_config", [False, True], ids=["empty-config", "user-config"])
@pytest.mark.parametrize("writer", [False, True], ids=["reader", "writer"])
def test_recovery_launcher_distinguishes_hobby_confirmation_from_config_reuse(
    monkeypatch, hobby_launch_roots, selection, has_config, writer,
):
    from launcher_core import runtime as launcher
    from tests.unit.test_hobby_migration_recovery import _BOOK, _ENTRY, _original
    from utils import storage_migration as migration

    # Keep exercising the recovery-only release alongside the real writer.
    if not writer:
        reader = tuple(name for name in migration.MIGRATED_RUNTIME_ENTRY_NAMES if name != _ENTRY)
        monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", reader)
    manager, source, target = hobby_launch_roots
    source_work = _original(source, "journal") if writer else None
    config = Path("config/characters.json")
    current = b'{"current":"A"}'
    previous = b'{"current":"B"}'
    (source / config).write_bytes(current)
    (target / config.parent).mkdir(parents=True)
    if has_config:
        (target / config).write_bytes(previous)
    work = _original(target, "cover")

    request = {"selected_root": str(target), "selection_source": selection}
    with _build_client(manager, request_app_shutdown=lambda: None) as api:
        preview = api.post("/api/storage/location/preflight", json=request).json()
        assert preview["requires_existing_target_confirmation"]
        assert api.post("/api/storage/location/select", json=request).json()["result"] == "restart_required"
        refused = api.post("/api/storage/location/restart", json=request)
        assert refused.status_code == 409 and refused.json()["error_code"] == "target_confirmation_required"
        confirmed = {
            **request, "confirm_existing_target_content": True,
            "target_work_revision": preview["target_work_revision"],
        }
        started = api.post("/api/storage/location/restart", json=confirmed)
        assert started.json()["result"] == "restart_initiated"

    assert launcher._resolve_storage_layout_for_launch()["migration_result"]["completed"]
    assert not launcher._resolve_storage_layout_for_launch()["migration_result"]["attempted"]
    selected = launcher.get_config_manager("N.E.K.O", migrate=False)
    assert Path(selected.app_docs_dir) == target
    assert (target / config).read_bytes() == (previous if has_config else current)
    assert (target / _BOOK).read_bytes() == work
    assert (source / config).read_bytes() == current
    if writer:
        assert (source / _BOOK).read_bytes() == source_work


@pytest.mark.unit
@pytest.mark.parametrize("occupant", ["empty-file", "empty-subdir", "arriving-file"])
def test_reusing_hobbies_never_replaces_a_nonempty_config(hobby_launch_roots, monkeypatch, occupant):
    from tests.unit.test_hobby_migration_recovery import _BOOK, _original
    from utils import storage_migration as migration

    manager, source, target = hobby_launch_roots
    current = source / "config/characters.json"
    current.write_bytes(b'{"current":"A"}')
    work = _original(target, "cover")
    marker = target / "config/marker"
    marker.parent.mkdir()
    if occupant == "arriving-file":
        copy = migration._copy_and_verify_entry

        def fill_during_copy(original, staged, **kwargs):
            result = copy(original, staged, **kwargs)
            if original == current.parent:
                marker.write_bytes(b"arrived")
            return result

        monkeypatch.setattr(migration, "_copy_and_verify_entry", fill_during_copy)
    elif occupant == "empty-subdir":
        marker.mkdir()
    else:
        marker.touch()

    create_pending_storage_migration(
        manager, source_root=source, target_root=target,
        selection_source="legacy", confirmed_existing_target_content=True,
    )
    result = run_pending_storage_migration(manager)
    if occupant == "arriving-file":
        assert result["error_code"] == "target_changed_during_migration"
        assert marker.read_bytes() == b"arrived"
    else:
        assert result["completed"] and marker.exists()
    assert not (target / "config/characters.json").exists()
    assert (target / _BOOK).read_bytes() == work
    assert current.read_bytes() == b'{"current":"A"}'


@pytest.mark.unit
@pytest.mark.parametrize(
    ("scenario", "selection", "reader_error", "writer_error"),
    [
        ("no_hobbies", "custom", None, None),
        ("source_hobbies", "custom", "migration_requires_newer_version", None),
        ("target_hobbies", "custom", "target_confirmation_required", "target_confirmation_required"),
        ("target_hobbies", "legacy", "target_confirmation_required", None),
        ("target_hobbies", "recovered", "target_confirmation_required", None),
        ("committed", "custom", None, None),
    ],
)
def test_hobby_recovery_launcher_keeps_the_authoritative_root(
    hobby_launch_roots, scenario, selection, reader_error, writer_error,
):
    from launcher_core import runtime as launcher
    from utils.storage.migration import MIGRATED_RUNTIME_ENTRY_NAMES

    # A recovery-only release must not leave newer data behind. A writer can
    # copy it, or adopt an existing legacy target without replacing its work.
    error = writer_error if "companion/hobbies" in MIGRATED_RUNTIME_ENTRY_NAMES else reader_error

    manager, source, target = hobby_launch_roots

    def put(root, relative, data):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    work = "companion/hobbies/role.sqlite"
    if scenario in ("source_hobbies", "committed"):
        put(source, work, b"source-work")
    if scenario in ("target_hobbies", "committed"):
        put(target, work, b"target-work")
    checkpoint = create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source=selection,
    )
    if scenario == "committed":
        # Simulate a newer writer that switched roots just before the process stopped.
        put(target, "config/characters.json", b'{"active":true}')
        save_storage_policy(manager, selected_root=target, selection_source="custom")
        save_storage_migration(manager, {
            **checkpoint, "status": "committing", "published_entries": ["config", "companion/hobbies"],
        })

    first = launcher._resolve_storage_layout_for_launch()
    selected = source if error else target
    assert first["layout"]["selected_root"] == str(selected)
    assert first["migration_result"]["attempted"]
    assert first["migration_result"]["completed"] is (error is None)
    if error:
        assert first["migration_result"]["error_code"] == error
    restarted = launcher._resolve_storage_layout_for_launch()
    assert not restarted["migration_result"]["attempted"]
    assert restarted["layout"]["selected_root"] == str(selected)
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    assert Path(manager.app_docs_dir) == selected

    if error:
        assert not (target / "config/characters.json").exists()
        assert (source / "config/characters.json").read_bytes() == b"{}"
        with _build_client(manager) as client:
            status = client.get("/api/storage/location/status").json()
            assert status["blocking_reason"] == "recovery_required"
            assert not status["storage"]["migration_pending"]
            assert status["migration"]["error_code"] == error
            assert not status["migration"].get("retained_hobby_paths")
            result = client.post("/api/storage/location/select", json={
                "selected_root": str(source), "selection_source": "recovered",
            }).json()
            assert result["result"] == "continue_current_session"
            assert client.get("/api/storage/location/status").json()["ready"]
        assert load_storage_migration(manager) is None
        assert load_storage_policy(manager)["selected_root"] == str(source)
    else:
        expected = b'{"active":true}' if scenario == "committed" else b"{}"
        assert (target / "config/characters.json").read_bytes() == expected
        assert load_storage_migration(manager)["status"] == "completed"
        if scenario == "source_hobbies":
            assert (target / work).read_bytes() == b"source-work"
        if scenario == "no_hobbies":
            assert not (target / "companion/hobbies").exists()
    if scenario in ("source_hobbies", "committed"):
        assert (source / work).read_bytes() == b"source-work"
    if scenario in ("target_hobbies", "committed"):
        assert (target / work).read_bytes() == b"target-work"


@pytest.mark.unit
@pytest.mark.parametrize(
    "standard_parts",
    [("AppData", "Local"), ("Library", "Application Support")],
    ids=["windows-path", "macos-path"],
)
@pytest.mark.parametrize("isolated", [False, True], ids=["ordinary", "isolated"])
def test_storage_routes_use_the_same_anchor_as_startup(
    tmp_path, monkeypatch, storage_launch_environment, standard_parts, isolated,
):
    from launcher_core import runtime as launcher

    tmp_path = tmp_path.resolve()
    standard_parent = tmp_path.joinpath(*standard_parts)
    system_anchor = standard_parent / "N.E.K.O"
    source_root = tmp_path / "profile" / "N.E.K.O" if isolated else system_anchor
    target_root = tmp_path / "target" / "N.E.K.O"
    marker = source_root / "config" / "characters.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda _self: standard_parent)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda _self: [standard_parent])
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    monkeypatch.setenv("NEKO_RUNTIME_STATE_DIR", str(tmp_path / "runtime") if isolated else "")
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(source_root) if isolated else "")
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(source_root) if isolated else "")
    monkeypatch.setenv("NEKO_STORAGE_CLOUDSAVE_ROOT", "")

    launcher._resolve_storage_layout_for_launch()
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    shutdown_calls = []

    with _build_client(manager, request_app_shutdown=lambda: shutdown_calls.append(True)) as client:
        bootstrap = client.get("/api/storage/location/bootstrap").json()
        assert bootstrap["selection_required"]
        assert bootstrap["anchor_root"] == str(source_root)
        confirm = client.post("/api/storage/location/select", json={
            "selected_root": str(source_root),
            "selection_source": "current",
        })
        assert confirm.json()["ok"], confirm.json()
        assert (source_root / "state" / "storage_policy.json").is_file()
        assert client.get("/api/storage/location/status").json()["ready"]

        selection = {"selected_root": str(target_root), "selection_source": "recommended"}
        assert client.post("/api/storage/location/preflight", json=selection).json()["permission_ok"]
        assert client.post("/api/storage/location/select", json=selection).json()["result"] == "restart_required"
        response = client.post("/api/storage/location/restart", json=selection)
        assert response.json()["result"] == "restart_initiated", response.json()
        assert client.get("/api/storage/location/status").json()["blocking_reason"] == "migration_pending"

    assert shutdown_calls == [True]
    assert (source_root / "state" / "storage_migration.json").is_file()
    result = launcher._resolve_storage_layout_for_launch()
    assert result["migration_result"]["completed"] is True, result
    assert result["layout"]["selected_root"] == str(target_root)
    assert (target_root / "config" / marker.name).read_text(encoding="utf-8") == "{}"

    with _build_client(launcher.get_config_manager("N.E.K.O", migrate=False)) as client:
        bootstrap = client.get("/api/storage/location/bootstrap").json()
        assert bootstrap["anchor_root"] == str(source_root)
        assert bootstrap["selection_required"] is False
    if isolated:
        assert not (system_anchor / "state").exists()


@pytest.mark.unit
@pytest.mark.parametrize("use_runtime_lock", [False, True], ids=["ordinary", "runtime-lock-only"])
def test_migration_keeps_policy_and_instance_anchors_distinct(
    tmp_path, monkeypatch, storage_launch_environment, use_runtime_lock,
):
    from launcher_core import runtime as launcher

    tmp_path = tmp_path.resolve()
    standard_parent = tmp_path / "standard"
    source_root = standard_parent / "N.E.K.O"
    state_anchor = tmp_path / "other-anchor"
    target_root = tmp_path / "target" / "N.E.K.O"
    policy_path = source_root / "state" / "storage_policy.json"
    cloudsave_root = state_anchor / "cloudsave"
    cloudsave_manifest = cloudsave_root / "manifest.json"
    marker = source_root / "config" / "characters.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}", encoding="utf-8")
    atomic_write_json(policy_path, {
        "anchor_root": str(state_anchor),
        "selected_root": str(source_root),
        "first_run_completed": True,
    })
    atomic_write_json(cloudsave_manifest, {"test_instance": "original"})

    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda _self: standard_parent)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda _self: [standard_parent])
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    if use_runtime_lock:
        monkeypatch.setenv("NEKO_RUNTIME_STATE_DIR", str(tmp_path / "runtime-lock"))

    first_layout = launcher._resolve_storage_layout_for_launch()["layout"]
    assert first_layout["anchor_root"] == str(state_anchor)
    assert first_layout["policy_anchor_root"] == str(source_root)
    assert first_layout["cloudsave_root"] == str(cloudsave_root)
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    with _build_client(manager, request_app_shutdown=lambda: None) as client:
        reserved = client.post("/api/storage/location/preflight", json={
            "selected_root": str(policy_path.parent / "reserved"),
            "selection_source": "recommended",
        })
        assert reserved.json()["error_code"] == "selected_root_inside_state"
        assert client.post("/api/storage/location/select", json={
            "selected_root": str(source_root),
            "selection_source": "current",
        }).json()["ok"]
        selection = {"selected_root": str(target_root), "selection_source": "recommended"}
        assert client.post("/api/storage/location/select", json=selection).json()["result"] == "restart_required"
        assert client.post("/api/storage/location/restart", json=selection).json()["result"] == "restart_initiated"

    assert (state_anchor / "state" / "storage_migration.json").is_file()
    assert (state_anchor / "state" / "root_state.json").is_file()
    result = launcher._resolve_storage_layout_for_launch()
    assert result["migration_result"]["attempted"] is True, result
    assert result["migration_result"]["completed"] is True, result
    assert result["layout"]["selected_root"] == str(target_root)
    assert result["layout"]["anchor_root"] == str(state_anchor)
    assert result["layout"]["policy_anchor_root"] == str(source_root)
    assert result["layout"]["cloudsave_root"] == str(cloudsave_root)
    assert (target_root / "config" / marker.name).read_text(encoding="utf-8") == "{}"
    assert json.loads(policy_path.read_text(encoding="utf-8"))["anchor_root"] == str(state_anchor)
    assert json.loads(policy_path.read_text(encoding="utf-8"))["selected_root"] == str(target_root)
    assert not (state_anchor / "state" / "storage_policy.json").exists()
    assert not (source_root / "state" / "storage_migration.json").exists()

    restarted = launcher._resolve_storage_layout_for_launch()
    assert restarted["migration_result"]["attempted"] is False
    assert restarted["layout"]["selected_root"] == str(target_root)
    assert restarted["layout"]["policy_anchor_root"] == str(source_root)
    reloaded_manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    assert reloaded_manager.cloudsave_manifest_path == cloudsave_manifest
    assert json.loads(reloaded_manager.cloudsave_manifest_path.read_text(encoding="utf-8")) == {
        "test_instance": "original",
    }
    assert not (source_root / "cloudsave").exists()
    assert not (target_root / "cloudsave").exists()
    with _build_client(reloaded_manager) as client:
        bootstrap = client.get("/api/storage/location/bootstrap").json()
        assert bootstrap["anchor_root"] == str(state_anchor)
        assert bootstrap["cloudsave_root"] == str(cloudsave_root)
        assert bootstrap["selection_required"] is False
        assert client.get("/api/storage/location/status").json()["ready"]


@pytest.mark.unit
@pytest.mark.parametrize("error_code", ["migration_source_missing", "migration_publish_conflict"])
@pytest.mark.parametrize("shutdown_failed", [False, True])
@pytest.mark.parametrize("isolated", [False, True])
def test_accept_paused_migration_keeps_target_and_transaction(
    tmp_path, monkeypatch, storage_launch_environment, error_code, shutdown_failed, isolated,
):
    from launcher_core import runtime as launcher

    tmp_path = tmp_path.resolve()
    standard = tmp_path / "standard"
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda _self: standard)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda _self: [standard])
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    launcher._resolve_storage_layout_for_launch()
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    source = tmp_path / "source" / "N.E.K.O"
    if error_code == "migration_publish_conflict":
        source.mkdir(parents=True)
    target = tmp_path / "target" / "N.E.K.O"
    target.mkdir(parents=True)
    checkpoint = create_pending_storage_migration(
        manager,
        source_root=source,
        target_root=target,
        selection_source="custom",
    )
    checkpoint.update(
        status="rollback_required", error_code=error_code, backup_root=str(source),
        retained_source_root=str(source), retained_source_mode="manual_retention",
    )
    save_storage_migration(manager, checkpoint)
    original_state = {
        **manager.load_root_state(), "last_migration_backup": str(source), "legacy_cleanup_pending": True,
    }
    manager.save_root_state(original_state)
    transaction = target / ".smtx" / checkpoint["txid"][:12]
    files = {
        target / "config" / "characters.json": "published",
        transaction / "stage" / "config" / "characters.json": "staged",
        transaction / "backup" / "config" / "characters.json": "backup",
    }
    for path, contents in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    previous_policy = load_storage_policy(manager)
    shutdown_requests = []

    def request_shutdown():
        shutdown_requests.append(True)
        if shutdown_failed:
            raise RuntimeError("shutdown unavailable")

    client = _build_client(manager, request_app_shutdown=request_shutdown)
    bootstrap = client.get("/api/storage/location/bootstrap").json()
    assert bootstrap["migration_pending"] is True
    assert bootstrap["migration"]["can_accept_target"] is True

    endpoint = "/api/storage/location/migration/accept-target"
    headers = {"X-Neko-Storage-Action": "accept-target"}
    assert client.post(endpoint, json={"txid": checkpoint["txid"], "confirmed": True}).status_code == 403
    unconfirmed = client.post(endpoint, headers=headers, json={"txid": checkpoint["txid"]})
    assert unconfirmed.status_code == 403
    stale = client.post(endpoint, headers=headers, json={"txid": "0" * 32, "confirmed": True})
    assert stale.status_code == 409
    assert load_storage_policy(manager) == previous_policy
    assert load_storage_migration(manager) == checkpoint

    response = client.post(
        endpoint,
        headers=headers,
        json={"txid": checkpoint["txid"], "confirmed": True},
    )

    assert shutdown_requests == [True]
    if shutdown_failed:
        assert response.status_code == 500
        assert response.json()["error_code"] == "restart_schedule_failed"
        assert load_storage_policy(manager) == previous_policy
        assert load_storage_migration(manager) == checkpoint
        assert manager.load_root_state() == original_state
    else:
        assert response.status_code == 200, response.json()
        assert response.json()["result"] == "restart_initiated"
        assert response.json()["retained_transaction_root"] == str(transaction)
        assert load_storage_policy(manager)["selected_root"] == str(target.resolve())
        completed = load_storage_migration(manager)
        assert completed["status"] == "completed"
        assert completed["copied_entries"] == {}
        assert completed["backup_root"] == completed["retained_source_root"] == completed["retained_source_mode"] == ""
        state = manager.load_root_state()
        assert state["mode"] == ROOT_MODE_MAINTENANCE_READONLY
        assert state["last_migration_backup"] == ""
        assert state["legacy_cleanup_pending"] is False
        assert client.get("/api/storage/location/bootstrap").json()["migration_pending"] is False
        if isolated:
            monkeypatch.setenv("NEKO_RUNTIME_STATE_DIR", str(tmp_path / "runtime"))
            monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(source))
            monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", bootstrap["anchor_root"])
        restarted = launcher._resolve_storage_layout_for_launch()
        assert restarted["layout"]["selected_root"] == str(target)
        assert restarted["layout"]["anchor_root"] == bootstrap["anchor_root"]
        if isolated:
            assert os.environ["NEKO_RUNTIME_STATE_DIR"] == str(tmp_path / "runtime")
        assert Path(launcher.get_config_manager("N.E.K.O", migrate=False).app_docs_dir) == target
        client = _build_client(launcher.get_config_manager("N.E.K.O", migrate=False))
        status = client.get("/api/storage/location/status").json()
        assert status["ready"] is True
        assert status["storage"]["legacy_cleanup_pending"] is False
        notice = status["completion_notice"]
        assert notice["accepted_existing_target"] is True
        assert "暂存和备份" in notice["message"]
        assert "清理" not in notice["message"]
        assert notice["retained_root"] == str(transaction)
        assert notice["retained_root_exists"] is True
        assert notice["cleanup_available"] is False
        cleanup = client.post("/api/storage/location/retained-source/cleanup", json={"retained_root": str(transaction)})
        assert cleanup.status_code == 404
        assert cleanup.json()["error_code"] == "retained_source_not_found"
        assert client.get("/api/storage/location/status").json()["completion_notice"] == notice
        if isolated:
            # An old accepted checkpoint cannot take over a different explicit
            # selection, nor resurrect its target after a later policy change.
            other = tmp_path / "other" / "N.E.K.O"
            other.mkdir(parents=True)
            monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(other))
            assert launcher._resolve_storage_layout_for_launch()["layout"]["selected_root"] == str(other)
            save_storage_policy(manager, selected_root=other, selection_source="custom",
                                anchor_root=Path(bootstrap["anchor_root"]))
            monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(source))
            assert launcher._resolve_storage_layout_for_launch()["layout"]["selected_root"] == str(source)
    for path, contents in files.items():
        assert path.read_text(encoding="utf-8") == contents
    assert bootstrap["migration"]["transaction_root"] == str(transaction)


@pytest.mark.unit
@pytest.mark.parametrize("interrupted_after", ["decision", "policy", "completion"])
def test_accepted_target_resumes_missing_source_recovery(tmp_path, interrupted_after):
    manager = _make_real_config_manager(tmp_path)
    source = tmp_path.resolve() / "offline" / "N.E.K.O"
    target = tmp_path.resolve() / "chosen" / "N.E.K.O"
    target.mkdir(parents=True)
    save_storage_policy(manager, selected_root=source, selection_source="custom")
    manager = _make_real_config_manager(tmp_path)
    state = manager.load_root_state()
    assert state["mode"] == "deferred_init"
    manager.save_root_state({**state, "last_migration_backup": str(source), "legacy_cleanup_pending": True})
    checkpoint = create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="custom", backup_root=source,
    )
    checkpoint.update(status="rollback_required", error_code="migration_source_missing", accepted_existing_target=True)
    if interrupted_after != "decision":
        save_storage_policy(manager, selected_root=target, selection_source="recovered")
    if interrupted_after == "completion":
        # Older builds completed the checkpoint before updating the root mode.
        checkpoint.update(status="completed", error_code="")
    save_storage_migration(manager, checkpoint)

    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    restarted = _make_real_config_manager(tmp_path)
    assert restarted.app_docs_dir == target
    assert load_storage_migration(restarted)["status"] == "completed"
    with _build_client(restarted) as client:
        status = client.get("/api/storage/location/status").json()
        selection = client.post("/api/storage/location/select", json={
            "selected_root": str(target), "selection_source": "current",
        })
        assert selection.status_code == 200, selection.json()
        assert status["ready"] is True, status["blocking_reason"]
        assert status["storage"]["legacy_cleanup_pending"] is False
    recovered = restarted.load_root_state()
    assert recovered["mode"] == "normal"
    assert recovered["current_root"] == recovered["last_known_good_root"] == str(target)
    assert recovered["last_migration_backup"] == ""
    assert recovered["legacy_cleanup_pending"] is False
    assert run_pending_storage_migration(restarted)["attempted"] is False
    assert restarted.load_root_state() == recovered
    assert not source.exists()


@pytest.mark.unit
@pytest.mark.parametrize("stored_flag", [True, False])
def test_accepted_target_never_offers_legacy_cleanup_from_stale_metadata(tmp_path, stored_flag):
    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "old"
    source.mkdir()
    checkpoint = create_pending_storage_migration(
        manager, source_root=source, target_root=manager.app_docs_dir, selection_source="custom", backup_root=source,
    )
    save_storage_migration(manager, {**checkpoint, "status": "completed", "accepted_existing_target": True})
    if stored_flag:
        manager.save_root_state({
            **manager.load_root_state(), "last_migration_backup": str(source), "legacy_cleanup_pending": True,
        })
    with _build_client(manager) as client:
        status = client.get("/api/storage/location/status").json()
        assert status["storage"]["legacy_cleanup_pending"] is False
        assert status["completion_notice"]["cleanup_available"] is False
        assert client.get("/api/storage/location/diagnostics").json()["layout"]["retained_source_root"] == ""
    assert manager.load_root_state()["legacy_cleanup_pending"] is stored_flag
    storage_location_bootstrap_module.build_storage_location_bootstrap_payload(manager, persist_reconcile=True)
    assert manager.load_root_state()["legacy_cleanup_pending"] is False


@pytest.mark.unit
@pytest.mark.parametrize("reason", ["new-policy", "missing-target", "another-fence", "other-instance"])
def test_old_accepted_target_cannot_clear_unrelated_recovery(tmp_path, reason):
    manager = _make_real_config_manager(tmp_path)
    target = tmp_path / "chosen"
    if reason != "missing-target":
        target.mkdir()
    checkpoint = create_pending_storage_migration(
        manager, source_root=manager.app_docs_dir, target_root=target, selection_source="custom",
    )
    save_storage_migration(manager, {**checkpoint, "status": "completed", "accepted_existing_target": True})
    selected = manager.app_docs_dir if reason == "new-policy" else target
    policy = save_storage_policy(manager, selected_root=selected, selection_source="recovered")
    if reason == "other-instance":
        manager.app_docs_dir = tmp_path / "isolated"
    mode = ROOT_MODE_MAINTENANCE_READONLY if reason == "another-fence" else "deferred_init"
    before = {**manager.load_root_state(), "mode": mode}
    manager.save_root_state(before)

    run_pending_storage_migration(manager)
    assert manager.load_root_state() == before
    assert load_storage_policy(manager) == policy
    assert target.exists() is (reason != "missing-target")


@pytest.mark.unit
@pytest.mark.parametrize("inherited", ["source", "target"])
def test_accepted_target_lost_before_isolated_restart_recovers_at_anchor(
    tmp_path, monkeypatch, storage_launch_environment, inherited,
):
    from launcher_core import runtime as launcher

    standard = tmp_path.resolve() / "standard"
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda _self: standard)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda _self: [standard])
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    launcher._resolve_storage_layout_for_launch()
    manager = launcher.get_config_manager("N.E.K.O", migrate=False)
    anchor = Path(manager.anchor_root)
    source = standard.parent / "source" / "N.E.K.O"
    target = standard.parent / "target" / "N.E.K.O"
    target.mkdir(parents=True)
    checkpoint = create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="custom",
    )
    checkpoint.update(status="rollback_required", error_code="migration_source_missing")
    save_storage_migration(manager, checkpoint)
    with _build_client(manager, request_app_shutdown=lambda: None) as client:
        result = client.post(
            "/api/storage/location/migration/accept-target",
            headers={"X-Neko-Storage-Action": "accept-target"},
            json={"txid": checkpoint["txid"], "confirmed": True},
        )
        assert result.json()["result"] == "restart_initiated"
    target.rename(target.with_name("removed"))
    monkeypatch.setenv("NEKO_RUNTIME_STATE_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(source if inherited == "source" else target))
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(anchor))
    restarted = launcher._resolve_storage_layout_for_launch()
    assert restarted["layout"]["selected_root"] == str(anchor)
    recovered = launcher.get_config_manager("N.E.K.O", migrate=False)
    assert recovered.recovery_committed_root_unavailable
    assert recovered.committed_selected_root == target
    assert not target.exists()


@pytest.mark.unit
def test_storage_location_target_content_probe_uses_public_runtime_helper(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "target" / "N.E.K.O"

    with patch("utils.cloudsave_runtime.runtime_root_has_user_content", return_value=True) as helper:
        assert storage_location_router_module._target_root_has_user_content(target_root, config_manager) is True

    helper.assert_called_once_with(target_root, config_manager=config_manager)


@pytest.mark.unit
def test_collect_warning_codes_matches_cloud_sync_path_segments_only(tmp_path):
    current_root = tmp_path / "current" / "N.E.K.O"

    false_positive_target = tmp_path / "onedrive_backup_restore" / "N.E.K.O"
    assert "sync_folder" not in storage_location_router_module._collect_warning_codes(
        current_root,
        false_positive_target,
    )

    dropbox_backup_target = tmp_path / "dropbox_backup_restore" / "N.E.K.O"
    assert "sync_folder" not in storage_location_router_module._collect_warning_codes(
        current_root,
        dropbox_backup_target,
    )

    onedrive_target = tmp_path / "OneDrive - Example" / "N.E.K.O"
    assert "sync_folder" in storage_location_router_module._collect_warning_codes(
        current_root,
        onedrive_target,
    )

    dropbox_target = tmp_path / "Dropbox (Personal)" / "N.E.K.O"
    assert "sync_folder" in storage_location_router_module._collect_warning_codes(
        current_root,
        dropbox_target,
    )

    google_drive_target = tmp_path / "Google Drive (Acme)" / "N.E.K.O"
    assert "sync_folder" in storage_location_router_module._collect_warning_codes(
        current_root,
        google_drive_target,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_storage_location_mutation_routes_share_serialization_lock():
    payload = storage_location_router_module.StorageLocationSelectionRequest(
        selected_root="/tmp/neko-target",
        selection_source="custom",
    )
    active_calls = 0
    max_active_calls = 0
    first_call_entered = asyncio.Event()
    release_first_call = asyncio.Event()

    async def fake_select(_payload, _response):
        nonlocal active_calls, max_active_calls
        active_calls += 1
        max_active_calls = max(max_active_calls, active_calls)
        first_call_entered.set()
        await release_first_call.wait()
        active_calls -= 1
        return {"route": "select"}

    async def fake_restart(_payload, _response):
        nonlocal active_calls, max_active_calls
        active_calls += 1
        max_active_calls = max(max_active_calls, active_calls)
        active_calls -= 1
        return {"route": "restart"}

    async def fake_cleanup(_payload, _response):
        nonlocal active_calls, max_active_calls
        active_calls += 1
        max_active_calls = max(max_active_calls, active_calls)
        active_calls -= 1
        return {"route": "cleanup"}

    with patch.object(
        storage_location_router_module,
        "_post_storage_location_select_locked",
        side_effect=fake_select,
    ), patch.object(
        storage_location_router_module,
        "_post_storage_location_restart_locked",
        side_effect=fake_restart,
    ), patch.object(
        storage_location_router_module,
        "_post_storage_location_retained_source_cleanup_locked",
        side_effect=fake_cleanup,
    ):
        select_task = asyncio.create_task(
            storage_location_router_module.post_storage_location_select(payload, Response())
        )
        await asyncio.wait_for(first_call_entered.wait(), timeout=1.0)

        restart_task = asyncio.create_task(
            storage_location_router_module.post_storage_location_restart(payload, Response())
        )
        cleanup_task = asyncio.create_task(
            storage_location_router_module.post_storage_location_retained_source_cleanup(
                storage_location_router_module.StorageLocationCleanupRequest(),
                Response(),
            )
        )
        await asyncio.sleep(0)
        assert restart_task.done() is False
        assert cleanup_task.done() is False

        release_first_call.set()
        select_result, restart_result, cleanup_result = await asyncio.gather(select_task, restart_task, cleanup_task)

    assert select_result == {"route": "select"}
    assert restart_result == {"route": "restart"}
    assert cleanup_result == {"route": "cleanup"}
    assert max_active_calls == 1


@pytest.mark.unit
def test_storage_location_select_same_path_persists_policy_and_continues(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "continue_current_session"
    assert payload["selected_root"] == str(config_manager.app_docs_dir)

    policy_path = get_storage_policy_path(config_manager)
    assert policy_path.is_file()

    policy_payload = load_storage_policy(config_manager)
    assert policy_payload["selected_root"] == str(config_manager.app_docs_dir)
    assert policy_payload["selection_source"] == "user_selected"


@pytest.mark.unit
def test_storage_location_select_same_path_releases_limited_startup_barrier(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    release_calls = []

    async def release_storage_startup_barrier(*, reason: str):
        release_calls.append(reason)

    with _build_client(
        config_manager,
        release_storage_startup_barrier=release_storage_startup_barrier,
    ) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 200
    assert release_calls == ["storage_selection_continue_current_session"]


@pytest.mark.unit
def test_storage_location_exit_requests_application_shutdown(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    shutdown_calls = []

    async def request_app_shutdown():
        shutdown_calls.append("shutdown")

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/exit",
            headers={"X-Neko-Storage-Action": "exit"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "result": "shutdown_initiated",
    }
    assert shutdown_calls == ["shutdown"]


@pytest.mark.unit
def test_storage_location_exit_reports_unavailable_without_shutdown_callback(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/exit",
            headers={"X-Neko-Storage-Action": "exit"},
        )

    assert response.status_code == 503
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "restart_unavailable"


@pytest.mark.unit
def test_storage_location_exit_requires_storage_action_header(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    shutdown_calls = []

    with _build_client(config_manager, request_app_shutdown=lambda: shutdown_calls.append("shutdown")) as client:
        response = client.post("/api/storage/location/exit")

    assert response.status_code == 403
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_exit_forbidden"
    assert shutdown_calls == []


@pytest.mark.unit
def test_storage_location_exit_ignores_ready_storage_state(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    shutdown_calls = []
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
    )

    with _build_client(config_manager, request_app_shutdown=lambda: shutdown_calls.append("shutdown")) as client:
        response = client.post(
            "/api/storage/location/exit",
            headers={"X-Neko-Storage-Action": "exit"},
        )

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_exit_not_required"
    assert shutdown_calls == []


@pytest.mark.unit
def test_storage_location_exit_allows_maintenance_readonly_shutdown(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    shutdown_calls = []
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    config_manager.save_root_state({
        "mode": ROOT_MODE_MAINTENANCE_READONLY,
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "restart_pending:test",
        "last_migration_source": str(config_manager.app_docs_dir),
    })

    with _build_client(config_manager, request_app_shutdown=lambda: shutdown_calls.append("shutdown")) as client:
        response = client.post(
            "/api/storage/location/exit",
            headers={"X-Neko-Storage-Action": "exit"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "result": "shutdown_initiated",
    }
    assert shutdown_calls == ["shutdown"]


@pytest.mark.unit
def test_storage_location_mutation_routes_reject_cloudsave_disabled_without_root_state_read(monkeypatch, tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    def fail_root_state_read():
        raise AssertionError("cloudsave disabled storage mutation routes should not read root_state")

    config_manager.load_root_state = fail_root_state_read
    monkeypatch.setenv(CLOUDSAVE_DISABLED_ENV, "local_state_unavailable")

    shutdown_calls = []

    with _build_client(config_manager, request_app_shutdown=lambda: shutdown_calls.append("shutdown")) as client:
        responses = [
            client.post(
                "/api/storage/location/exit",
                headers={"X-Neko-Storage-Action": "exit"},
            ),
            client.post(
                "/api/storage/location/select",
                json={
                    "selected_root": str(config_manager.app_docs_dir),
                    "selection_source": "current",
                },
            ),
            client.post(
                "/api/storage/location/preflight",
                json={
                    "selected_root": str(tmp_path / "target" / "N.E.K.O"),
                    "selection_source": "custom",
                },
            ),
            client.post(
                "/api/storage/location/restart",
                json={
                    "selected_root": str(tmp_path / "target" / "N.E.K.O"),
                    "selection_source": "custom",
                },
            ),
            client.post("/api/storage/location/retained-source/cleanup", json={}),
        ]

    for response in responses:
        assert response.status_code == 409
        payload = response.json()
        assert payload["ok"] is False
        assert payload["error_code"] == "cloudsave_local_state_unavailable"
        assert payload["cloudsave_disabled"] is True
        assert payload["cloudsave_disabled_reason"] == "local_state_unavailable"
    assert shutdown_calls == []


@pytest.mark.unit
def test_storage_location_mutation_routes_do_not_reject_non_local_state_cloudsave_disabled(monkeypatch, tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    monkeypatch.setenv(CLOUDSAVE_DISABLED_ENV, "manual_disabled")

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(tmp_path / "target" / "N.E.K.O"),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload.get("error_code") != "cloudsave_local_state_unavailable"


@pytest.mark.unit
def test_storage_location_select_same_path_rolls_back_when_startup_release_fails(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    previous_root_state = config_manager.load_root_state()

    async def release_storage_startup_barrier(*, reason: str):
        raise RuntimeError("release failed")

    with _build_client(
        config_manager,
        release_storage_startup_barrier=release_storage_startup_barrier,
    ) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 503
    payload = response.json()
    assert payload["error_code"] == "startup_release_failed"
    assert load_storage_policy(config_manager) is None
    assert config_manager.load_root_state() == previous_root_state


@pytest.mark.unit
def test_storage_location_select_different_path_requires_restart_without_committing_policy(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(target_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_required"
    assert payload["selected_root"] == str(target_root.resolve())
    assert payload["target_root"] == str(target_root.resolve())
    assert isinstance(payload["estimated_required_bytes"], int)
    assert isinstance(payload["target_free_bytes"], int)
    assert payload["permission_ok"] is True
    assert payload["warning_codes"] == []
    assert payload["blocking_error_code"] == ""
    assert payload["blocking_error_message"] == ""

    assert not get_storage_policy_path(config_manager).exists()


@pytest.mark.unit
def test_storage_location_select_custom_parent_targets_app_subdirectory(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    selected_parent = tmp_path / "custom-storage-parent"
    selected_parent.mkdir()
    expected_root = selected_parent / "N.E.K.O"

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(selected_parent),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_required"
    assert payload["selected_root"] == str(expected_root.resolve())
    assert payload["target_root"] == str(expected_root.resolve())
    assert payload["blocking_error_code"] == ""
    assert payload["target_has_existing_content"] is False


@pytest.mark.unit
@pytest.mark.parametrize("route", ["preflight", "select", "restart"])
def test_runtime_size_scan_is_off_the_request_loop(tmp_path, monkeypatch, route):
    manager = _DummyConfigManager(tmp_path)
    save_storage_policy(
        manager, selected_root=manager.app_docs_dir,
        selection_source="current", anchor_root=manager.anchor_root,
    )
    target_root = tmp_path / "different" / "N.E.K.O"
    scans = []
    estimate = storage_location_router_module._estimate_runtime_payload_bytes

    def observe(root):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        scans.append(loop)
        return estimate(root)

    monkeypatch.setattr(storage_location_router_module, "_estimate_runtime_payload_bytes", observe)
    with _build_client(manager, request_app_shutdown=lambda: None) as client:
        response = client.post(
            f"/api/storage/location/{route}",
            json={"selected_root": str(target_root), "selection_source": "recommended"},
        )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert scans == [None]


@pytest.mark.unit
def test_storage_location_preflight_different_path_is_side_effect_free(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    release_calls = []
    shutdown_calls = {"count": 0}
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    policy_payload = save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    previous_root_state = config_manager.load_root_state()

    async def release_storage_startup_barrier(*, reason: str):
        release_calls.append(reason)

    def request_app_shutdown():
        shutdown_calls["count"] += 1

    with _build_client(
        config_manager,
        request_app_shutdown=request_app_shutdown,
        release_storage_startup_barrier=release_storage_startup_barrier,
    ) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(target_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_required"
    assert payload["restart_mode"] == "migrate_after_shutdown"
    assert payload["selected_root"] == str(target_root.resolve())
    assert payload["target_root"] == str(target_root.resolve())
    assert payload["permission_ok"] is True
    assert payload["blocking_error_code"] == ""

    assert load_storage_policy(config_manager) == policy_payload
    assert config_manager.load_root_state() == previous_root_state
    assert not get_storage_migration_path(config_manager).exists()
    assert release_calls == []
    assert shutdown_calls["count"] == 0


@pytest.mark.unit
def test_storage_location_preflight_same_path_does_not_continue_current_session(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    release_calls = []
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    policy_payload = save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    previous_root_state = config_manager.load_root_state()

    async def release_storage_startup_barrier(*, reason: str):
        release_calls.append(reason)

    with _build_client(
        config_manager,
        release_storage_startup_barrier=release_storage_startup_barrier,
    ) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_not_required"
    assert payload["selected_root"] == str(config_manager.app_docs_dir.resolve())
    assert payload["target_root"] == str(config_manager.app_docs_dir.resolve())

    assert load_storage_policy(config_manager) == policy_payload
    assert config_manager.load_root_state() == previous_root_state
    assert not get_storage_migration_path(config_manager).exists()
    assert release_calls == []


@pytest.mark.unit
def test_storage_location_preflight_existing_target_content_requires_confirmation(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    selected_parent = tmp_path / "custom-storage-parent"
    target_root = selected_parent / "N.E.K.O"
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text('{"existing": true}', encoding="utf-8")
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(selected_parent),
                "selection_source": "custom",
                "confirm_existing_target_content": True,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_required"
    assert payload["selected_root"] == str(target_root.resolve())
    assert payload["target_has_existing_content"] is True
    assert payload["requires_existing_target_confirmation"] is True
    assert "覆盖目标中的同名运行时数据目录" in payload["existing_target_confirmation_message"]
    assert not get_storage_migration_path(config_manager).exists()


@pytest.mark.unit
def test_storage_location_preflight_rejects_bootstrap_blocking_without_releasing_barrier(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    release_calls = []

    async def release_storage_startup_barrier(*, reason: str):
        release_calls.append(reason)

    with _build_client(
        config_manager,
        release_storage_startup_barrier=release_storage_startup_barrier,
    ) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(tmp_path / "new-storage" / "N.E.K.O"),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_bootstrap_blocking"
    assert payload["blocking_reason"] == "selection_required"
    assert load_storage_policy(config_manager) is None
    assert not get_storage_migration_path(config_manager).exists()
    assert release_calls == []


@pytest.mark.unit
def test_storage_location_preflight_rejects_existing_pending_migration(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    migration_payload = create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="recommended",
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(tmp_path / "other-storage" / "N.E.K.O"),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "migration_already_pending"
    assert payload["blocking_reason"] == "migration_pending"
    assert load_storage_migration(config_manager) == migration_payload


@pytest.mark.unit
def test_storage_location_preflight_rejects_maintenance_readonly_state(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
        anchor_root=config_manager.anchor_root,
    )
    previous_policy = load_storage_policy(config_manager)
    config_manager.save_root_state({
        "mode": ROOT_MODE_MAINTENANCE_READONLY,
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "restart_pending:test",
        "last_migration_source": str(config_manager.app_docs_dir),
    })
    previous_root_state = config_manager.load_root_state()

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/preflight",
            json={
                "selected_root": str(tmp_path / "new-storage" / "N.E.K.O"),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "migration_already_pending"
    assert payload["blocking_reason"] == "maintenance_readonly"
    assert load_storage_policy(config_manager) == previous_policy
    assert config_manager.load_root_state() == previous_root_state
    assert not get_storage_migration_path(config_manager).exists()


@pytest.mark.unit
def test_storage_location_existing_target_content_requires_confirmation_before_restart(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    selected_parent = tmp_path / "custom-storage-parent"
    target_root = selected_parent / "N.E.K.O"
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text('{"existing": true}', encoding="utf-8")
    shutdown_calls = {"count": 0}

    def request_app_shutdown():
        shutdown_calls["count"] += 1

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        select_response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(selected_parent),
                "selection_source": "custom",
            },
        )
        restart_without_confirmation_response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(selected_parent),
                "selection_source": "custom",
            },
        )
        assert not get_storage_migration_path(config_manager).exists()
        restart_with_confirmation_response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(selected_parent),
                "selection_source": "custom",
                "confirm_existing_target_content": True,
            },
        )

    assert select_response.status_code == 200
    payload = select_response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_required"
    assert payload["selected_root"] == str(target_root.resolve())
    assert payload["blocking_error_code"] == ""
    assert payload["target_has_existing_content"] is True
    assert payload["requires_existing_target_confirmation"] is True
    assert "覆盖目标中的同名运行时数据目录" in payload["existing_target_confirmation_message"]

    assert restart_without_confirmation_response.status_code == 409
    missing_confirmation_payload = restart_without_confirmation_response.json()
    assert missing_confirmation_payload["error_code"] == "target_confirmation_required"
    assert missing_confirmation_payload["requires_existing_target_confirmation"] is True

    assert restart_with_confirmation_response.status_code == 200
    restart_payload = restart_with_confirmation_response.json()
    assert restart_payload["ok"] is True
    assert restart_payload["result"] == "restart_initiated"
    assert restart_payload["requires_existing_target_confirmation"] is True
    assert shutdown_calls["count"] == 1
    migration_payload = load_storage_migration(config_manager)
    assert migration_payload["target_root"] == str(target_root.resolve())
    assert migration_payload["confirmed_existing_target_content"] is True


@pytest.mark.unit
def test_storage_location_select_rejects_anchor_reserved_path(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    invalid_target = tmp_path / "anchor-base" / "N.E.K.O" / "state" / "nested"

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(invalid_target),
                "selection_source": "custom",
            },
        )

    assert response.status_code == 400
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "selected_root_inside_state"


@pytest.mark.unit
def test_storage_location_pick_directory_returns_selected_root(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    selected_root = str((tmp_path / "picked" / "N.E.K.O").resolve())

    with patch.object(
        storage_location_router_module,
        "_pick_storage_location_directory",
        return_value=selected_root,
    ):
        with _build_client(config_manager) as client:
            response = client.post(
                "/api/storage/location/pick-directory",
                json={"start_path": str(tmp_path)},
            )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["cancelled"] is False
    assert payload["selected_root"] == selected_root


@pytest.mark.unit
def test_storage_location_open_current_opens_only_current_root(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    opened_paths = []

    def fake_open_path(path):
        opened_paths.append(Path(path))

    with patch.object(
        storage_location_router_module,
        "_open_path_in_file_manager",
        side_effect=fake_open_path,
    ):
        with _build_client(config_manager) as client:
            response = client.post("/api/storage/location/open-current")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["current_root"] == str(config_manager.app_docs_dir.resolve())
    assert opened_paths == [config_manager.app_docs_dir.resolve()]


@pytest.mark.unit
def test_storage_location_open_current_reports_unavailable(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with patch.object(
        storage_location_router_module,
        "_open_path_in_file_manager",
        side_effect=storage_location_router_module._OpenStorageRootUnavailable(
            "open_storage_root_unavailable",
            "当前环境暂不支持直接打开目录。",
        ),
    ):
        with _build_client(config_manager) as client:
            response = client.post("/api/storage/location/open-current")

    assert response.status_code == 503
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "open_storage_root_unavailable"
    assert payload["current_root"] == str(config_manager.app_docs_dir.resolve())


@pytest.mark.unit
def test_storage_location_bootstrap_falls_back_to_runtime_config_manager_when_shared_state_is_not_ready(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with patch.object(
        storage_location_router_module,
        "get_config_manager",
        side_effect=RuntimeError("shared_state unavailable"),
    ), patch.object(
        storage_location_router_module,
        "get_runtime_config_manager",
        return_value=config_manager,
    ):
        with _build_client(config_manager) as client:
            response = client.get("/api/storage/location/bootstrap")

    assert response.status_code == 200
    payload = response.json()
    assert payload["current_root"] == str(config_manager.app_docs_dir)
    assert payload["blocking_reason"] == "selection_required"


@pytest.mark.unit
def test_storage_location_diagnostics_reports_runtime_entries_under_effective_root(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with _build_client(config_manager) as client:
        response = client.get("/api/storage/location/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["layout"]["effective_root"] == str(config_manager.app_docs_dir.resolve())
    assert payload["summary"]["all_runtime_entries_read_from_effective_root_only"] is True
    assert payload["summary"]["entries_with_reads_outside_effective_root"] == []
    assert payload["summary"]["entries_reading_retained_source_root"] == []
    assert payload["runtime_entries"]["config"]["read_roots"] == [str(config_manager.config_dir.resolve())]
    assert payload["runtime_entries"]["config"]["write_root"] == str(config_manager.config_dir.resolve())
    assert payload["runtime_entries"]["config"]["reads_outside_effective_root"] == []
    assert payload["runtime_entries"]["avatar_tools"]["read_roots"] == [
        str(config_manager.avatar_tools_dir.resolve())
    ]
    assert payload["runtime_entries"]["avatar_tools"]["write_root"] == str(
        config_manager.avatar_tools_dir.resolve()
    )


@pytest.mark.unit
def test_storage_location_diagnostics_flags_live2d_fallback_reads_outside_effective_root(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    legacy_live2d_dir = tmp_path / "legacy-runtime" / "N.E.K.O" / "live2d"
    legacy_live2d_dir.mkdir(parents=True, exist_ok=True)
    config_manager._readable_live2d_dir = legacy_live2d_dir
    config_manager.is_windows_cfa_fallback_active = True

    with _build_client(config_manager) as client:
        response = client.get("/api/storage/location/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["all_runtime_entries_read_from_effective_root_only"] is False
    assert payload["summary"]["entries_with_reads_outside_effective_root"] == ["live2d"]
    assert payload["runtime_entries"]["live2d"]["reads_outside_effective_root"] == [str(legacy_live2d_dir.resolve())]
    assert payload["runtime_entries"]["live2d"]["notes"] == ["windows_cfa_fallback_read_enabled"]


@pytest.mark.unit
def test_storage_location_pick_directory_reports_cancelled_selection(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with patch.object(
        storage_location_router_module,
        "_pick_storage_location_directory",
        side_effect=storage_location_router_module._DirectoryPickerCancelled(),
    ):
        with _build_client(config_manager) as client:
            response = client.post(
                "/api/storage/location/pick-directory",
                json={"start_path": str(tmp_path)},
            )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["cancelled"] is True
    assert payload["selected_root"] == ""


@pytest.mark.unit
def test_storage_location_pick_directory_uses_windows_native_picker(tmp_path):
    with patch.object(native_directory.sys, "platform", "win32"):
        with patch.object(
            native_directory,
            "_pick_via_powershell",
            return_value=str((tmp_path / "picked-win").resolve()),
        ) as powershell_picker:
            selected_root = storage_location_router_module._pick_storage_location_directory(start_path=str(tmp_path))

    assert selected_root == str((tmp_path / "picked-win").resolve())
    powershell_picker.assert_called_once()


@pytest.mark.unit
def test_windows_powershell_directory_picker_uses_topmost_owner(tmp_path):
    selected_root = str((tmp_path / "picked-win").resolve())

    with patch.object(
        native_directory,
        "_find_executable",
        return_value="powershell.exe",
    ), patch.object(
        native_directory.subprocess,
        "run",
        return_value=native_directory.subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=selected_root + "\n",
            stderr="",
        ),
    ) as run_mock:
        result = native_directory._pick_via_powershell(
            start_path=str(tmp_path), title="请选择存储位置目录"
        )

    assert result == selected_root
    command = run_mock.call_args.args[0]
    script = command[-1]
    assert "Add-Type -AssemblyName System.Drawing" in script
    assert "$owner.TopMost = $true" in script
    assert "$owner.Activate()" in script
    assert "$owner.BringToFront()" in script
    assert "[System.Windows.Forms.Application]::DoEvents()" in script
    assert "$result = $dialog.ShowDialog($owner)" in script


@pytest.mark.unit
def test_windows_picker_keeps_quotes_and_commands_out_of_the_script(tmp_path):
    title = "x’; Start-Process calc; ‘"
    start = str(tmp_path / "Bob’s 'plugins'")
    with patch.object(native_directory, "_find_executable", return_value="powershell.exe"), patch.object(
        native_directory.subprocess, "run",
        return_value=native_directory.subprocess.CompletedProcess([], 0, stdout=start, stderr=""),
    ) as run:
        assert native_directory._pick_via_powershell(start_path=start, title=title) == start
    command = run.call_args.args[0]
    assert title not in command[-1] and start not in command[-1]
    assert run.call_args.kwargs["env"]["NEKO_PICK_TITLE"] == title
    assert run.call_args.kwargs["env"]["NEKO_PICK_START"] == start
    assert run.call_args.kwargs["encoding"] == "utf-8"
    assert "[Console]::Out.WriteLine" in command[-1]


def test_windows_picker_console_protocol_round_trips_unicode_paths(tmp_path):
    if native_directory.sys.platform != "win32":
        pytest.skip("Windows PowerShell protocol")
    executable = native_directory._find_executable("powershell.exe")
    if executable is None:
        pytest.skip("PowerShell unavailable")
    setting = native_directory._POWERSHELL_SCRIPT.splitlines()[0]
    value = str(tmp_path / "中文😀")
    result = native_directory.subprocess.run(
        [executable, "-NoProfile", "-Command", setting + "; [Console]::Out.WriteLine($env:NEKO_PICK_START)"],
        env={**native_directory.os.environ, "NEKO_PICK_START": value},
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    assert result.stdout.strip() == value


def test_open_directory_reports_invalid_normalization_as_directory_error(tmp_path):
    with pytest.raises(native_directory.NativeDirectoryError) as caught:
        native_directory.open_directory(str(tmp_path) + "\0")
    assert caught.value.code == "DIRECTORY_UNAVAILABLE"


def test_linux_display_failure_tries_the_next_available_picker(tmp_path):
    results = [
        native_directory.subprocess.CompletedProcess([], 1, "", "cannot open display"),
        native_directory.subprocess.CompletedProcess([], 0, str(tmp_path), ""),
    ]
    with patch.object(native_directory, "_find_executable", side_effect=lambda *args: args[0]), patch.object(
        native_directory, "_run_picker", side_effect=results,
    ) as run:
        assert native_directory._pick_via_linux_dialog(start_path="", title="Folder") == str(tmp_path)
    assert run.call_count == 2


@pytest.mark.unit
def test_storage_location_pick_directory_propagates_native_unavailable_on_linux(tmp_path):
    """Raise if Linux native dialog unavailable; no tkinter fallback (project policy excludes tk)."""
    with patch.object(native_directory.sys, "platform", "linux"):
        with patch.object(
            native_directory,
            "_pick_via_linux_dialog",
            side_effect=native_directory.NativeDirectoryError(
                "DIRECTORY_PICKER_UNAVAILABLE",
                "native picker unavailable",
            ),
        ) as linux_picker:
            with pytest.raises(storage_location_router_module._DirectoryPickerUnavailable):
                storage_location_router_module._pick_storage_location_directory(start_path=str(tmp_path))

    linux_picker.assert_called_once()


@pytest.mark.unit
def test_storage_location_select_same_path_stays_blocked_when_pending_migration_exists(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    save_path = config_manager.app_docs_dir
    create_pending_storage_migration(
        config_manager,
        source_root=save_path,
        target_root=tmp_path / "new-storage" / "N.E.K.O",
        selection_source="recommended",
    )
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(save_path),
                "selection_source": "current",
            },
        )

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_bootstrap_blocking"


@pytest.mark.unit
@pytest.mark.parametrize("state", ["online", "offline", "legacy_offline"])
def test_second_migration_waits_for_character_backup_handover(tmp_path, state):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals

    manager = _make_real_config_manager(tmp_path)
    first, current, target = [tmp_path / name / "N.E.K.O" for name in ("initial", "second", "third")]
    roster = first / "config" / "characters.json"
    roster.parent.mkdir(parents=True)
    roster.write_text('{"猫娘":{"YUI":{}}}', encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    backup = first / relative
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"only copy")
    create_pending_storage_migration(manager, source_root=first, target_root=current, selection_source="recommended")
    result = run_pending_storage_migration(manager)
    assert result["completed"]
    assert load_storage_migration(manager)["character_backup_handover_pending"] is True
    with patch.object(journals, "_publish_rescue", side_effect=PermissionError("busy")):
        launcher._carry_character_operation_journals(manager, result)
    current_manager = _make_real_config_manager(tmp_path)
    checkpoint = get_storage_migration_path(current_manager)
    if state == "legacy_offline":
        previous = load_storage_migration(current_manager)
        del previous["character_backup_handover_pending"]
        previous.pop("character_backup_source_identity", None)
        save_storage_migration(current_manager, previous)
    before = checkpoint.read_bytes()
    offline = state != "online"
    if offline:
        disconnected = first.parent.rename(tmp_path / "disconnected")
        launcher._carry_character_operation_journals(current_manager, {})
        backup = disconnected / first.name / relative
    shutdown = Mock(return_value=None)
    request = {"selected_root": str(target), "selection_source": "recommended"}
    with _build_client(current_manager, request_app_shutdown=shutdown) as client:
        for action in ("select", "preflight", "restart"):
            response = client.post(f"/api/storage/location/{action}", json=request)
            assert response.status_code == 409, response.json()
            assert response.json()["error_code"] == "migration_character_backup_pending"
            assert checkpoint.read_bytes() == before
            assert backup.read_bytes() == b"only copy"
            assert current_manager.load_root_state()["mode"] != ROOT_MODE_MAINTENANCE_READONLY
        shutdown.assert_not_called()
        if offline:
            disconnected.rename(first.parent)
            backup = first / relative
        launcher._carry_character_operation_journals(current_manager, {})
        assert (current / relative).read_bytes() == b"only copy"
        assert not backup.exists()
        assert load_storage_migration(current_manager)["character_backup_handover_pending"] is False
        if offline:
            # Losing access to a verified clean source must not block B -> C.
            first.parent.rename(disconnected)
        response = client.post("/api/storage/location/restart", json=request)
        assert response.status_code == 200, response.json()
        shutdown.assert_called_once()
        assert load_storage_migration(current_manager)["source_root"] == str(current)
    next_result = run_pending_storage_migration(current_manager)
    assert next_result["completed"]
    launcher._carry_character_operation_journals(current_manager, next_result)
    assert (target / relative).read_bytes() == b"only copy"
    assert load_storage_migration(current_manager)["character_backup_handover_pending"] is False


def _hide_directory_inode(monkeypatch, source):
    lstat = Path.lstat

    def no_inode(path):
        info = lstat(path)
        return os.stat_result((info.st_mode, 0, *info[2:])) if path == source else info

    monkeypatch.setattr(Path, "lstat", no_inode)


@pytest.mark.unit
@pytest.mark.parametrize("zero_inode", [False, True])
@pytest.mark.parametrize("replacement_backup", [False, True])
def test_character_backup_handover_waits_for_original_source(tmp_path, monkeypatch, replacement_backup, zero_inode):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals

    manager = _make_real_config_manager(tmp_path)
    source, current, target = [tmp_path / name / "N.E.K.O" for name in ("initial", "second", "third")]
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"only copy")
    if zero_inode:
        _hide_directory_inode(monkeypatch, source)
    create_pending_storage_migration(manager, source_root=source, target_root=current, selection_source="recommended")
    assert run_pending_storage_migration(manager)["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    checkpoint = get_storage_migration_path(reloaded)
    before = checkpoint.read_bytes()
    original = source.rename(tmp_path / "disconnected")
    source.mkdir()
    if replacement_backup:
        (source / relative).parent.mkdir(parents=True)
        (source / relative).write_bytes(b"another disk")

    # Startup reconciles apparently empty sources before attempting handover.
    launcher._carry_character_operation_journals(reloaded, run_pending_storage_migration(reloaded))
    assert checkpoint.read_bytes() == before
    assert not (current / relative).exists()
    assert _cleanup_request(tmp_path, source).status_code == 409
    with _build_client(reloaded) as client:
        response = client.post("/api/storage/location/preflight", json={
            "selected_root": str(target), "selection_source": "recommended",
        })
    assert response.status_code == 409, response.json()
    assert response.json()["error_code"] == "migration_character_backup_pending"
    assert checkpoint.read_bytes() == before
    assert (original / relative).read_bytes() == b"only copy"
    if replacement_backup:
        assert (source / relative).read_bytes() == b"another disk"
    source.rename(tmp_path / "replacement")
    original.rename(source)
    with patch.object(journals, "_publish_rescue", side_effect=PermissionError("busy")):
        launcher._carry_character_operation_journals(reloaded, {})
    assert (source / relative).read_bytes() == b"only copy"
    assert checkpoint.read_bytes() == before
    launcher._carry_character_operation_journals(reloaded, {})
    assert (current / relative).read_bytes() == b"only copy"
    assert load_storage_migration(reloaded)["character_backup_handover_pending"] is False
    assert _cleanup_request(tmp_path, source).json()["retained_root_kept"] is False


@pytest.mark.unit
def test_character_backup_handover_requires_source_identity_before_copy(tmp_path):
    from utils.storage import migration

    manager = _make_real_config_manager(tmp_path)
    source, target = [tmp_path / name / "N.E.K.O" for name in ("initial", "second")]
    config = Path("config") / "characters.json"
    (source / config).parent.mkdir(parents=True)
    (source / config).write_text("{}", encoding="utf-8")
    with patch.object(migration, "_character_backup_source_identity", return_value={}):
        create_pending_storage_migration(manager, source_root=source, target_root=target, selection_source="recommended")
        result = run_pending_storage_migration(manager)
    assert result["error_code"] == "source_root_missing"
    assert (source / config).read_text(encoding="utf-8") == "{}"
    assert not (target / config).exists()


@pytest.mark.unit
@pytest.mark.parametrize("resume", ["offline", "legacy_offline", "legacy_replaced"])
def test_character_backup_handover_checks_source_after_interrupted_commit(tmp_path, monkeypatch, resume):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals
    from utils.storage import migration

    manager = _make_real_config_manager(tmp_path)
    source, target, next_root = [tmp_path / name / "N.E.K.O" for name in ("initial", "second", "third")]
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    _hide_directory_inode(monkeypatch, source)
    create_pending_storage_migration(manager, source_root=source, target_root=target, selection_source="recommended")
    assert not list(source.glob(".neko-character-source-*"))
    persist = migration._persist_migration_payload

    def interrupt(*args, **kwargs):
        if kwargs.get("status") == "completed":
            raise OSError("interrupted after policy commit")
        return persist(*args, **kwargs)

    with patch.object(migration, "_persist_migration_payload", side_effect=interrupt):
        assert run_pending_storage_migration(manager)["error_code"] == "migration_commit_pending"
    if resume.startswith("legacy"):
        # A previous version may have committed without recording the source.
        checkpoint = load_storage_migration(manager)
        checkpoint.pop("character_backup_source_identity", None)
        save_storage_migration(manager, checkpoint)
    original = source.rename(tmp_path / "disconnected")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-other" / "other.png"
    if resume == "legacy_replaced":
        source.mkdir()
    result = run_pending_storage_migration(manager)
    assert result["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"other disk")
    launcher._carry_character_operation_journals(reloaded, result)
    launcher._carry_character_operation_journals(reloaded, {})
    assert not (target / relative).exists()
    assert (source / relative).read_bytes() == b"other disk"
    assert load_storage_migration(reloaded)["character_backup_handover_pending"] is True
    assert _cleanup_request(tmp_path, source).status_code == 409
    with _build_client(reloaded) as client:
        response = client.post("/api/storage/location/preflight", json={
            "selected_root": str(next_root), "selection_source": "recommended",
        })
    assert response.status_code == 409, response.json()
    assert response.json()["error_code"] == "migration_character_backup_pending"

    source.rename(tmp_path / "replacement")
    original.rename(source)
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"original disk")
    launcher._carry_character_operation_journals(reloaded, {})
    if resume == "offline":
        assert (target / relative).read_bytes() == b"original disk"
        assert load_storage_migration(reloaded)["character_backup_handover_pending"] is False
        assert _cleanup_request(tmp_path, source).json()["retained_root_kept"] is False
    else:
        assert not (target / relative).exists()
        assert (source / relative).read_bytes() == b"original disk"
        assert load_storage_migration(reloaded)["character_backup_handover_pending"] is True


@pytest.mark.unit
@pytest.mark.parametrize("state", ["ordinary", "zero_inode", "cleaned", "confirmed_without_identity"])
def test_completed_character_backup_handover_ignores_replacement_root(tmp_path, monkeypatch, state):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals

    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "previous" / "N.E.K.O"
    target = tmp_path / "current" / "N.E.K.O"
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"only copy")
    if state == "zero_inode":
        _hide_directory_inode(monkeypatch, source)
    create_pending_storage_migration(manager, source_root=source, target_root=target, selection_source="recommended")
    result = run_pending_storage_migration(manager)
    assert result["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    launcher._carry_character_operation_journals(reloaded, result)
    assert load_storage_migration(reloaded)["character_backup_handover_pending"] is False
    if state == "confirmed_without_identity":
        previous = load_storage_migration(reloaded)
        previous.pop("character_backup_source_identity", None)
        save_storage_migration(reloaded, previous)
    if state == "cleaned":
        assert _cleanup_request(tmp_path, source).status_code == 200
    else:
        source.rename(tmp_path / "disconnected")
    other = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-other" / "other.png"
    (source / other).parent.mkdir(parents=True)
    (source / other).write_bytes(b"foreign")
    launcher._carry_character_operation_journals(reloaded, {})
    assert not (target / other).exists()
    assert (source / other).read_bytes() == b"foreign"
    assert (target / relative).read_bytes() == b"only copy"
    if state == "confirmed_without_identity":
        # Without a source identity we cannot classify the new files automatically.
        with _build_client(reloaded) as client:
            response = client.post("/api/storage/location/preflight", json={
                "selected_root": str(tmp_path / "next" / "N.E.K.O"), "selection_source": "custom",
            })
        assert response.status_code == 409, response.json()
        assert response.json()["error_code"] == "migration_character_backup_pending"
        return
    create_pending_storage_migration(
        reloaded, source_root=target, target_root=tmp_path / "next" / "N.E.K.O", selection_source="recommended",
    )


@pytest.mark.unit
def test_character_backup_handover_does_not_replace_or_recursively_remove_a_witness(tmp_path, monkeypatch):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals

    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "old" / "N.E.K.O"
    target = tmp_path / "new" / "N.E.K.O"
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"only copy")
    _hide_directory_inode(monkeypatch, source)
    create_pending_storage_migration(manager, source_root=source, target_root=target, selection_source="recommended")
    assert not list(source.glob(".neko-character-source-*"))
    assert run_pending_storage_migration(manager)["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    checkpoint = load_storage_migration(reloaded)
    token = checkpoint["character_backup_source_identity"]["witness"]
    witness = source / f".neko-character-source-{token}"
    original = witness.rename(tmp_path / "away")
    witness.write_bytes(b"unrelated")
    launcher._carry_character_operation_journals(reloaded, {})
    assert load_storage_migration(reloaded) == checkpoint
    assert (source / relative).read_bytes() == b"only copy"
    assert witness.read_bytes() == b"unrelated"
    witness.rename(tmp_path / "unrelated")
    original.rename(witness)
    (witness / "later").write_bytes(b"keep")
    launcher._carry_character_operation_journals(reloaded, {})
    assert (target / relative).read_bytes() == b"only copy"
    assert load_storage_migration(reloaded)["character_backup_handover_pending"] is False
    assert _cleanup_request(tmp_path, source).json()["retained_root_kept"] is True
    assert (witness / "later").read_bytes() == b"keep"


@pytest.mark.unit
def test_unrecognized_character_backup_needs_manual_review(tmp_path):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals

    source, _ = _migrate_config_and_memory(tmp_path)
    backup = source / journals.BACKUP_ROOT_DIRNAME / "unknown.bin"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"preserve")
    manager = _make_real_config_manager(tmp_path)
    launcher._carry_character_operation_journals(manager, {})
    cleanup = _cleanup_request(tmp_path, source)
    with _build_client(manager) as client:
        migration = client.post("/api/storage/location/preflight", json={
            "selected_root": str(tmp_path / "next" / "N.E.K.O"), "selection_source": "recommended",
        })
    for response in (cleanup, migration):
        assert response.status_code == 409, response.json()
        assert "人工核对" in response.json()["error"]
    assert backup.read_bytes() == b"preserve"


@pytest.mark.unit
def test_character_backup_handover_updates_legacy_checkpoint_but_not_a_newer_migration(tmp_path):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals
    from utils.storage.migration import record_character_backup_handover

    manager = _DummyConfigManager(tmp_path)
    source = tmp_path / "previous" / "N.E.K.O"
    backup = source / journals.BACKUP_ROOT_DIRNAME / "neko-rename-character-legacy" / "YUI.png"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"only copy")
    save_storage_migration(manager, {
        "status": "completed", "source_root": str(source), "target_root": str(manager.app_docs_dir),
    })
    with patch.object(journals, "_publish_rescue", side_effect=PermissionError("busy")):
        launcher._carry_character_operation_journals(manager, {})
    previous = load_storage_migration(manager)
    assert previous["character_backup_handover_pending"] is True
    launcher._carry_character_operation_journals(manager, {})
    assert not backup.exists()
    assert load_storage_migration(manager)["character_backup_handover_pending"] is False
    newer = {"status": "pending", "source_root": str(manager.app_docs_dir), "target_root": str(tmp_path / "next")}
    save_storage_migration(manager, newer)
    record_character_backup_handover(manager, previous)
    assert load_storage_migration(manager) == newer


@pytest.mark.unit
@pytest.mark.parametrize("case", ["late", "legacy_disconnect", "accepted", "cleaned", "other_root", "empty"])
def test_second_migration_rechecks_only_outstanding_backup_handover(tmp_path, monkeypatch, case):
    from utils.storage import CHARACTER_BACKUP_DIRNAME

    manager = _DummyConfigManager(tmp_path)
    first = tmp_path / "previous" / "N.E.K.O"
    target = tmp_path / "next" / "N.E.K.O"
    folder = first / CHARACTER_BACKUP_DIRNAME
    folder.mkdir(parents=True)
    backup = folder / "set-aside-legacy" / "facts.json"
    save_storage_migration(manager, {
        "status": "completed", "source_root": str(first),
        "target_root": str(tmp_path / "other" if case == "other_root" else manager.app_docs_dir),
        "accepted_existing_target": case == "accepted",
        "retained_source_mode": "cleaned" if case == "cleaned" else "manual_retention",
    })
    checkpoint = get_storage_migration_path(manager)
    before = checkpoint.read_bytes()
    shutdown = Mock(return_value=None)
    schedule = storage_location_router_module.create_pending_storage_migration

    def write_backup():
        backup.parent.mkdir()
        backup.write_bytes(b"history")

    def backup_during_scheduling(*args, **kwargs):
        write_backup()
        if case == "legacy_disconnect":
            first.parent.rename(tmp_path / "disconnected")
        return schedule(*args, **kwargs)

    if case in {"late", "legacy_disconnect"}:
        monkeypatch.setattr(storage_location_router_module, "create_pending_storage_migration", backup_during_scheduling)
    elif case != "empty":
        write_backup()
    with _build_client(manager, request_app_shutdown=shutdown) as client:
        response = client.post("/api/storage/location/restart", json={
            "selected_root": str(target), "selection_source": "recommended",
        })
    if case in {"late", "legacy_disconnect"}:
        assert response.status_code == 409, response.json()
        assert response.json()["error_code"] == "migration_character_backup_pending"
        assert checkpoint.read_bytes() == before
        if case == "legacy_disconnect":
            (tmp_path / "disconnected").rename(first.parent)
        assert backup.read_bytes() == b"history"
        shutdown.assert_not_called()
    else:
        assert response.status_code == 200, response.json()
        shutdown.assert_called_once()


@pytest.mark.unit
def test_storage_location_restart_persists_checkpoint_and_requests_shutdown(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    shutdown_calls = {"count": 0}

    def request_app_shutdown():
        shutdown_calls["count"] += 1

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(target_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "restart_initiated"
    assert payload["selected_root"] == str(target_root.resolve())
    assert payload["target_root"] == str(target_root.resolve())
    assert payload["permission_ok"] is True
    assert payload["blocking_error_code"] == ""
    assert shutdown_calls["count"] == 1

    checkpoint_path = get_storage_migration_path(config_manager)
    assert checkpoint_path.is_file()

    migration_payload = load_storage_migration(config_manager)
    assert migration_payload["source_root"] == str(config_manager.app_docs_dir)
    assert migration_payload["target_root"] == str(target_root.resolve())
    root_state = config_manager.load_root_state()
    assert root_state["mode"] == ROOT_MODE_MAINTENANCE_READONLY
    assert root_state["last_migration_source"] == str(config_manager.app_docs_dir)
    assert "restart_pending:" in root_state["last_migration_result"]


@pytest.mark.unit
def test_storage_location_restart_awaits_async_shutdown_callback(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    shutdown_calls = {"count": 0}

    async def request_app_shutdown():
        await asyncio.sleep(0)
        shutdown_calls["count"] += 1

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(target_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 200
    assert response.json()["result"] == "restart_initiated"
    assert shutdown_calls["count"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_restart_keeps_checkpoint_when_cancelled_after_shutdown_is_accepted(tmp_path):
    """Late cancellation must not erase work already handed to the launcher."""
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    route_task = asyncio.current_task()
    assert route_task is not None
    shutdown_accepted = asyncio.Event()

    async def request_app_shutdown():
        shutdown_accepted.set()
        # The callback succeeds, but cancellation reaches its waiter first.
        asyncio.get_running_loop().call_soon(route_task.cancel)

    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=config_manager,
        request_app_shutdown=request_app_shutdown,
    )
    payload = storage_location_router_module.StorageLocationSelectionRequest(
        selected_root=str(target_root),
        selection_source="recommended",
    )

    with pytest.raises(asyncio.CancelledError):
        await storage_location_router_module._post_storage_location_restart_locked(
            payload,
            Response(),
        )

    assert shutdown_accepted.is_set()
    migration_payload = load_storage_migration(config_manager)
    assert migration_payload["target_root"] == str(target_root.resolve())
    assert config_manager.load_root_state()["mode"] == ROOT_MODE_MAINTENANCE_READONLY


@pytest.mark.unit
def test_storage_location_restart_restores_previous_migration_when_shutdown_fails(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    previous_migration = save_storage_migration(
        config_manager,
        {
            "version": 1,
            "status": "completed",
            "source_root": str(tmp_path / "old-source" / "N.E.K.O"),
            "target_root": str(config_manager.app_docs_dir),
            "selection_source": "custom",
            "backup_root": str(tmp_path / "old-source" / "N.E.K.O"),
            "retained_source_root": str(tmp_path / "old-source" / "N.E.K.O"),
            "retained_source_mode": "manual_retention",
            # The launcher confirmed the handover before the old disk went offline.
            "character_backup_handover_pending": False,
        },
    )
    previous_root_state = config_manager.load_root_state()

    def request_app_shutdown():
        raise RuntimeError("shutdown failed")

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(target_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 500
    assert response.json()["error_code"] == "restart_schedule_failed"
    assert load_storage_migration(config_manager) == previous_migration
    assert config_manager.load_root_state() == previous_root_state


@pytest.mark.unit
def test_restart_rollback_never_deletes_existing_checkpoint_after_restore_failure(
    tmp_path,
):
    config_manager = _DummyConfigManager(tmp_path)
    previous_migration = {"status": "completed", "target_root": "kept"}

    with patch.object(
        storage_location_router_module,
        "_restore_state_file_from_preimage",
        side_effect=OSError("restore failed"),
    ), patch.object(
        storage_location_router_module,
        "delete_storage_migration",
    ) as delete_migration, patch.object(
        storage_location_router_module.logger,
        "exception",
    ) as log_exception:
        with pytest.raises(storage_location_router_module._StorageRollbackPartialError):
            storage_location_router_module._restore_storage_mutation_state(
                config_manager,
                {"include_policy": False, "migration_preimage": {"existed": True, "bytes": json.dumps(previous_migration).encode()}, "root_state": {"mode": "deferred_init"}},
                anchor_root=config_manager.anchor_root,
            )

    delete_migration.assert_not_called()
    log_exception.assert_called_once()
    assert config_manager.load_root_state() == {"mode": "deferred_init"}


@pytest.mark.unit
def test_storage_location_restart_rejects_existing_pending_migration(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="recommended",
    )
    shutdown_calls = {"count": 0}

    def request_app_shutdown():
        shutdown_calls["count"] += 1

    with _build_client(config_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(tmp_path / "other-storage" / "N.E.K.O"),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 409
    assert response.json()["error_code"] == "migration_already_pending"
    assert shutdown_calls["count"] == 0
    assert load_storage_migration(config_manager)["target_root"] == str(target_root.resolve())


@pytest.mark.unit
def test_storage_location_status_reports_pending_checkpoint_as_maintenance(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=tmp_path / "new-storage" / "N.E.K.O",
        selection_source="recommended",
    )
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.get("/api/storage/location/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["ready"] is False
    assert payload["lifecycle_state"] == "maintenance"
    assert payload["blocking_reason"] == "migration_pending"
    assert payload["migration_stage"] == "pending"
    assert payload["poll_interval_ms"] == 1200
    assert payload["storage"]["migration_pending"] is True


@pytest.mark.unit
def test_storage_location_select_recovery_switch_to_recommended_root_resolves_current_session(tmp_path, monkeypatch):
    config_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root = tmp_path / "offline-selected" / "N.E.K.O"
    save_policy_root = unavailable_selected_root
    from utils.storage_policy import save_storage_policy

    save_storage_policy(
        config_manager,
        selected_root=save_policy_root,
        selection_source="custom",
    )
    reloaded_manager = _make_real_config_manager(tmp_path)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(reloaded_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(reloaded_manager.anchor_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "continue_current_session"
    assert payload["selected_root"] == str(reloaded_manager.anchor_root)

    policy_payload = load_storage_policy(reloaded_manager, anchor_root=reloaded_manager.anchor_root)
    assert policy_payload["selected_root"] == str(reloaded_manager.anchor_root)
    assert reloaded_manager.load_root_state()["mode"] == "normal"


@pytest.mark.unit
@pytest.mark.parametrize("legacy", [False, True])
def test_second_migration_from_recommended_root_keeps_unfinished_handover(tmp_path, monkeypatch, legacy):
    from services import character_operation_journal as journals
    from utils.storage import migration

    manager = _make_real_config_manager(tmp_path)
    source, target, third = [tmp_path / name / "N.E.K.O" for name in ("initial", "offline", "next")]
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    backup = source / journals.BACKUP_ROOT_DIRNAME / "neko-rename-character-legacy" / "YUI.png"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"only copy")
    create_pending_storage_migration(manager, source_root=source, target_root=target, selection_source="recommended")
    assert run_pending_storage_migration(manager)["completed"]
    if legacy:
        payload = load_storage_migration(manager)
        payload.pop("character_backup_handover_pending")
        payload.pop("character_backup_source_identity", None)
        save_storage_migration(manager, payload)
    checkpoint = get_storage_migration_path(manager)
    before = checkpoint.read_bytes()
    target.rename(tmp_path / "disconnected")
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    fallback = _make_real_config_manager(tmp_path)
    with _build_client(fallback) as client:
        response = client.post("/api/storage/location/select", json={
            "selected_root": str(fallback.anchor_root), "selection_source": "recommended",
        })
        assert response.json()["result"] == "continue_current_session"
    reloaded = _make_real_config_manager(tmp_path)
    shutdown = Mock(return_value=None)
    with _build_client(reloaded, request_app_shutdown=shutdown) as client:
        for action in ("select", "preflight", "restart"):
            response = client.post(f"/api/storage/location/{action}", json={
                "selected_root": str(third), "selection_source": "custom",
            })
            assert response.status_code == 409, response.json()
            assert response.json()["error_code"] == "migration_character_backup_pending"
    shutdown.assert_not_called()
    with pytest.raises(migration.StorageMigrationError, match="角色备份"):
        create_pending_storage_migration(
            reloaded, source_root=reloaded.app_docs_dir, target_root=third, selection_source="custom",
        )
    assert checkpoint.read_bytes() == before
    assert backup.read_bytes() == b"only copy"


@pytest.mark.unit
def test_storage_location_select_current_root_recovers_failed_migration_checkpoint(tmp_path, monkeypatch):
    config_manager = _make_real_config_manager(tmp_path)
    target_root = tmp_path / "target-not-empty" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="custom",
    )
    save_storage_migration(
        config_manager,
        {
            "status": "failed",
            "source_root": str(config_manager.app_docs_dir),
            "target_root": str(target_root),
            "selection_source": "custom",
            "error_code": "target_not_empty",
            "error_message": "目标路径已经包含现有数据，为避免覆盖，本次迁移已停止。",
        },
    )
    config_manager.save_root_state({
        "mode": "deferred_init",
        "current_root": str(config_manager.app_docs_dir),
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "failed:target_not_empty",
        "last_migration_source": str(config_manager.app_docs_dir),
    })
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "recovered",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["result"] == "continue_current_session"
    assert payload["selected_root"] == str(config_manager.app_docs_dir)
    assert load_storage_migration(config_manager) is None

    policy_payload = load_storage_policy(config_manager, anchor_root=config_manager.anchor_root)
    assert policy_payload["selected_root"] == str(config_manager.app_docs_dir)
    root_state = config_manager.load_root_state()
    assert root_state["mode"] == "normal"
    assert root_state["last_migration_result"] == "recovered:failed_migration:target_not_empty"


@pytest.mark.unit
def test_storage_location_select_current_root_rolls_back_when_recovery_write_fails(tmp_path, monkeypatch):
    """A failed write while recovering a failed migration checkpoint must roll back and return the new error code.

    Regression: `_recover_from_failed_migration` is a three-part write (delete
    checkpoint -> write policy -> switch root mode) with no try/except before
    this change. Any failing part -- most typically an unwritable local state
    directory, the standard symptom under a sandbox or anti-ransomware shield --
    left the checkpoint deleted while policy and root mode still said
    deferred_init, and the caller got a bare 500 with no error_code at all.
    """
    config_manager = _make_real_config_manager(tmp_path)
    target_root = tmp_path / "target-not-empty" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="custom",
    )
    save_storage_migration(
        config_manager,
        {
            "status": "failed",
            "source_root": str(config_manager.app_docs_dir),
            "target_root": str(target_root),
            "selection_source": "custom",
            "error_code": "target_not_empty",
            "error_message": "目标路径已经包含现有数据，为避免覆盖，本次迁移已停止。",
        },
    )
    config_manager.save_root_state({
        "mode": "deferred_init",
        "current_root": str(config_manager.app_docs_dir),
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "failed:target_not_empty",
        "last_migration_source": str(config_manager.app_docs_dir),
    })
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    # Pre-image: restore all three states individually after rollback.
    previous_migration = load_storage_migration(config_manager)
    previous_policy = load_storage_policy(config_manager, anchor_root=config_manager.anchor_root)
    previous_root_state = config_manager.load_root_state()

    # Fail second of three writes (save_storage_policy), after checkpoint already deleted.
    # Stub affects route-local name only: bootstrap does not call save_storage_policy,
    # and rollback uses _restore_storage_mutation_state (direct atomic_write_json and
    # save_storage_migration), unaffected by stub.
    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "recovered",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_policy_write_failed"

    # Rollback restores deleted checkpoint, failed policy, and unchanged root mode.
    assert load_storage_migration(config_manager) == previous_migration
    assert load_storage_policy(config_manager, anchor_root=config_manager.anchor_root) == previous_policy
    assert config_manager.load_root_state() == previous_root_state


@pytest.mark.unit
def test_storage_location_select_unavailable_selected_root_rolls_back_when_recovery_write_fails(
    tmp_path,
    monkeypatch,
):
    """A failed write while recovering an unavailable previous root must roll back and return the new error code.

    Regression: `_recover_from_unavailable_selected_root` is a two-part write
    (write policy -> switch root mode) that was called bare, with no try/except,
    before this change. Any write failure -- again typically an unwritable local
    state directory -- handed the caller a bare 500 with no error_code, leaving
    the frontend on its fallback "failed to submit the storage location
    selection, please retry later" string.
    """
    config_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root = tmp_path / "offline-selected" / "N.E.K.O"
    save_storage_policy(
        config_manager,
        selected_root=unavailable_selected_root,
        selection_source="custom",
    )
    reloaded_manager = _make_real_config_manager(tmp_path)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    # Pre-image: restore policy/root mode individually on rollback.
    previous_policy = load_storage_policy(reloaded_manager, anchor_root=reloaded_manager.anchor_root)
    previous_root_state = reloaded_manager.load_root_state()

    # Stub affects route-local name only: bootstrap omits save_storage_policy; rollback uses
    # _restore_storage_mutation_state (direct atomic_write_json / save_storage_migration),
    # unaffected by stub.
    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    with _build_client(reloaded_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(reloaded_manager.anchor_root),
                "selection_source": "recommended",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_policy_write_failed"

    assert load_storage_policy(reloaded_manager, anchor_root=reloaded_manager.anchor_root) == previous_policy
    assert reloaded_manager.load_root_state() == previous_root_state


@pytest.mark.unit
def test_storage_location_select_current_root_rolls_back_when_persist_write_fails(tmp_path, monkeypatch):
    """A failed write in the plain-persistence branch must roll back and return the new error code.

    Regression: `_persist_current_root_selection` was called bare before this
    change, so a write failure escaped straight out of the route -- the caller
    could not even get a 500 body -- and the frontend showed only its fallback
    string. With the shared helper it must return a 500 carrying an error_code
    and leave no half-written policy file behind.
    """
    config_manager = _DummyConfigManager(tmp_path)
    previous_policy = load_storage_policy(config_manager)
    previous_root_state = config_manager.load_root_state()

    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_policy_write_failed"
    # Response uses stable text; underlying exceptions with absolute paths stay in server logs.
    assert "[Errno 13]" not in payload["error"]

    # No write persisted; after rollback policy file stays absent and root_state unchanged.
    assert not get_storage_policy_path(config_manager).exists()
    assert load_storage_policy(config_manager) == previous_policy
    assert config_manager.load_root_state() == previous_root_state


def _route_anchor_root(config_manager):
    """Compute anchor_root the way the route does, so assertions target the path the endpoint really uses."""
    current_root = normalize_runtime_root(config_manager.app_docs_dir)
    return resolve_anchor_root(config_manager, current_root=current_root)


@pytest.mark.unit
def test_storage_location_select_keeps_corrupt_policy_bytes_after_rollback(tmp_path, monkeypatch):
    """A corrupt-but-present policy file must be replayed byte-for-byte by the rollback, never deleted.

    Regression: ``load_storage_policy`` folds both "read failed" and "file does
    not exist" into None, so ``_restore_storage_mutation_state`` unlinked the
    corrupt file and still reported "restored the previous state" -- the user
    lost a state file a human could have salvaged. With a byte pre-image the
    rollback only copies the bytes back.
    """
    config_manager = _DummyConfigManager(tmp_path)
    policy_path = get_storage_policy_path(config_manager, anchor_root=_route_anchor_root(config_manager))
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_bytes = b'{"selected_root": "D:\\\\half-writ'  # JSON truncated midway through write.
    policy_path.write_bytes(corrupt_bytes)

    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["error_code"] == "storage_policy_write_failed"
    # Disk must retain corrupt content; old implementation unlinked it.
    assert policy_path.read_bytes() == corrupt_bytes


@pytest.mark.unit
def test_storage_location_select_keeps_corrupt_migration_bytes_after_rollback(tmp_path, monkeypatch):
    """A corrupt migration checkpoint must likewise be replayed byte-for-byte, not deleted by the rollback."""
    config_manager = _DummyConfigManager(tmp_path)
    migration_path = get_storage_migration_path(config_manager, anchor_root=_route_anchor_root(config_manager))
    migration_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_bytes = b'{"status": "copying"'  # Truncated checkpoint.
    migration_path.write_bytes(corrupt_bytes)

    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    assert response.json()["error_code"] == "storage_policy_write_failed"
    assert migration_path.read_bytes() == corrupt_bytes


@pytest.mark.unit
def test_storage_location_select_reports_unreadable_policy_state(tmp_path, monkeypatch):
    """A state file that exists but cannot be read must switch error codes and write nothing at all.

    The read failure is real, not monkeypatched: the path is actually a
    directory (Windows raises PermissionError, POSIX raises IsADirectoryError,
    both OSError).

    Regression: the old implementation read this as None (i.e. "file does not
    exist") and the rollback unlinked the file. With a byte pre-image the run
    stops during the snapshot phase: write() never runs a line, and nothing
    touches the file.
    """
    config_manager = _DummyConfigManager(tmp_path)
    policy_path = get_storage_policy_path(config_manager, anchor_root=_route_anchor_root(config_manager))
    policy_path.mkdir(parents=True, exist_ok=True)

    write_calls = []

    def _record_policy_write(*args, **kwargs):
        write_calls.append(args)

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _record_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_state_unreadable"
    # Response uses stable text; underlying exceptions with absolute paths stay in server logs.
    assert "[Errno" not in payload["error"]
    # Snapshot failed before any mutation closure ran; path (directory) remains untouched.
    assert write_calls == []
    assert policy_path.is_dir()


@pytest.mark.unit
def test_storage_location_select_policy_only_ignores_unreadable_migration_state(tmp_path, monkeypatch):
    """A policy-only write must not snapshot or restore an untouched checkpoint."""
    config_manager = _DummyConfigManager(tmp_path)
    migration_path = get_storage_migration_path(config_manager, anchor_root=_route_anchor_root(config_manager))
    migration_path.mkdir(parents=True, exist_ok=True)

    write_calls = []
    real_save_policy = storage_location_router_module.save_storage_policy

    def _record_policy_write(*args, **kwargs):
        write_calls.append(args)
        return real_save_policy(*args, **kwargs)

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _record_policy_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert len(write_calls) == 1
    assert migration_path.is_dir()


@pytest.mark.unit
def test_storage_location_select_reports_recovered_when_rollback_has_nothing_to_write(tmp_path, monkeypatch):
    """When not a single write succeeded, the rollback must not write and must not claim "could not restore".

    Regression: the old implementation could only choose between "rollback
    raised" and "rollback succeeded". When the very first write was denied the
    disk still held the pre-image -- nothing needed writing -- yet the rollback
    rewrote the snapshot and was rejected by the same unwritable directory, so
    it wrongly reported "could not restore the previous state" and sent the user
    to fix a directory that was never broken. With "skip the write when the disk
    already equals the pre-image", a rollback that does not write cannot fail
    and truthfully reports a restore.
    """
    config_manager = _DummyConfigManager(tmp_path)
    anchor_root = _route_anchor_root(config_manager)
    policy_path = get_storage_policy_path(config_manager, anchor_root=anchor_root)
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    original_policy = b'{"version": 1, "selected_root": "D:/N.E.K.O"}'
    policy_path.write_bytes(original_policy)

    byte_write_calls: list = []

    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    def _record_byte_write(path, *args, **kwargs):
        # Record any actual rollback writes; skipping implementation must never call this.
        byte_write_calls.append(path)
        raise PermissionError(13, "Permission denied")

    # Forward policy write denied at first step; actual rollback writes would hit same unwritable directory.
    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)
    monkeypatch.setattr(file_utils_module, "atomic_write_bytes", _record_byte_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    # Disk unchanged, rollback truly succeeded; truthfully report restored, never could-not-restore.
    assert payload["error_code"] == "storage_policy_write_failed"
    assert "已恢复原有状态" in payload["error"]
    # Skip effective: rollback attempted no writes.
    assert byte_write_calls == []
    # Disk still holds pre-image.
    assert policy_path.read_bytes() == original_policy


@pytest.mark.unit
def test_storage_location_select_reports_rollback_failure_when_rollback_write_also_fails(tmp_path, monkeypatch):
    """A failed forward write followed by a failed rollback must return an error code that does not claim a restore.

    Regression: the rollback has to write back into the same unwritable
    directory. The failed-migration branch is the ready-made example -- the
    checkpoint was deleted by ``delete_storage_migration``, the rollback must
    write it back, and that is denied too. Before this change only a log line
    was emitted while the response still said
    ``storage_policy_write_failed`` / "restored the previous state", so the user
    would simply retry while the disk actually sat in a half-state. A failed
    rollback therefore needs its own error code that promises no restore.
    """
    config_manager = _make_real_config_manager(tmp_path)
    target_root = tmp_path / "target-not-empty" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="custom",
    )
    save_storage_migration(
        config_manager,
        {
            "status": "failed",
            "source_root": str(config_manager.app_docs_dir),
            "target_root": str(target_root),
            "selection_source": "custom",
            "error_code": "target_not_empty",
            "error_message": "目标路径已经包含现有数据，为避免覆盖，本次迁移已停止。",
        },
    )
    config_manager.save_root_state({
        "mode": "deferred_init",
        "current_root": str(config_manager.app_docs_dir),
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "failed:target_not_empty",
        "last_migration_source": str(config_manager.app_docs_dir),
    })
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    previous_migration = load_storage_migration(config_manager)

    def _deny_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    # Double failure: forward policy write rejected; rollback now restores raw pre-image bytes, so simulating failed rollback
    # must intercept real atomic_write_bytes, not save_storage_migration,
    # because rollback no longer calls either save_* helper.
    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_write)
    monkeypatch.setattr(file_utils_module, "atomic_write_bytes", _deny_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "recovered",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    # Failed rollback must not reuse error code claiming original state restored.
    assert payload["error_code"] == "storage_policy_rollback_failed"
    # Response uses stable text; underlying exceptions with absolute paths stay in server logs.
    assert "[Errno 13]" not in payload["error"]

    # Rollback truly failed: checkpoint not restored, disk differs from pre-image.
    assert previous_migration
    assert not load_storage_migration(config_manager)


@pytest.mark.unit
def test_storage_location_select_reports_snapshot_failure_without_claiming_restore(tmp_path, monkeypatch):
    """A snapshot that was never taken must return an error code that does not claim a restore, and must never run the rollback.

    Regression: when ``_snapshot_storage_mutation_state`` fails to read
    root_state before the writes, ``snapshot_out`` stays empty and the write
    closure never runs at all (snapshot and writes share one job, snapshot
    first). Before this change that path fell into
    ``storage_policy_write_failed`` / "restored the previous state" -- there was
    no restore action and the disk contents were never confirmed; reaching here
    means root_state could not be read, whereas the successful-rollback path has
    positive evidence (the pre-image was written back). It needs its own stable
    message.

    An empty snapshot must also never trigger the rollback:
    ``_restore_storage_mutation_state`` would read "no migration / policy key"
    as "those two files never existed", delete the checkpoint and unlink the
    policy file, destroying files that were perfectly fine.
    """
    config_manager = _DummyConfigManager(tmp_path)

    def _deny_snapshot(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    rollback_calls = []

    def _record_rollback(*args, **kwargs):
        rollback_calls.append(args)

    monkeypatch.setattr(
        storage_location_router_module,
        "_snapshot_storage_mutation_state",
        _deny_snapshot,
    )
    monkeypatch.setattr(
        storage_location_router_module,
        "_restore_storage_mutation_state",
        _record_rollback,
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error_code"] == "storage_operation_failed"
    # Response uses stable text; underlying exceptions with absolute paths stay in server logs.
    assert "[Errno 13]" not in payload["error"]
    # Snapshot itself failed: never run rollback.
    assert rollback_calls == []


@pytest.mark.unit
def test_storage_location_select_rollback_is_best_effort(tmp_path, monkeypatch):
    """When one rollback step fails, the remaining steps must still be attempted -- no fail-fast.

    Regression: the old implementation went migration -> policy -> root_state and
    raised on the first failure, so the other two files were never even
    attempted. Best-effort runs all three, collects the failures and raises an
    aggregate at the end; even when the migration restore fails, policy and
    root_state must still be pushed back to their pre-images.

    Uses the ``recovered`` branch: ``write()`` first calls
    ``delete_storage_migration``, then writes policy and root_state before failing, so the
    rollback has to write the migration checkpoint back -- this test denies that
    byte write to make step one fail, and checks policy and root_state are still
    restored.
    """
    config_manager = _make_real_config_manager(tmp_path)
    target_root = tmp_path / "target-not-empty" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="custom",
    )
    save_storage_migration(
        config_manager,
        {
            "status": "failed",
            "source_root": str(config_manager.app_docs_dir),
            "target_root": str(target_root),
            "selection_source": "custom",
            "error_code": "target_not_empty",
            "error_message": "目标路径已经包含现有数据，为避免覆盖，本次迁移已停止。",
        },
    )
    config_manager.save_root_state({
        "mode": "deferred_init",
        "current_root": str(config_manager.app_docs_dir),
        "last_known_good_root": str(config_manager.app_docs_dir),
        "last_migration_result": "failed:target_not_empty",
        "last_migration_source": str(config_manager.app_docs_dir),
    })
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    anchor_root = _route_anchor_root(config_manager)
    migration_path = get_storage_migration_path(config_manager, anchor_root=anchor_root)
    policy_path = get_storage_policy_path(config_manager, anchor_root=anchor_root)
    original_policy = policy_path.read_bytes() if policy_path.exists() else None

    # Policy/root_state must actually change before failing last step.
    real_set_root_mode = storage_location_router_module.set_root_mode

    def _set_root_mode_then_fail(*args, **kwargs):
        real_set_root_mode(*args, **kwargs)
        raise PermissionError(13, "Permission denied")

    # During rollback, reject migration byte write (first step), allow policy path.
    def _selective_byte_write(path, data, *args, **kwargs):
        if Path(path).name == "storage_migration.json":
            raise PermissionError(13, "Permission denied")
        Path(path).write_bytes(data)

    monkeypatch.setattr(storage_location_router_module, "set_root_mode", _set_root_mode_then_fail)
    monkeypatch.setattr(file_utils_module, "atomic_write_bytes", _selective_byte_write)

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "recovered",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    # Migration restoration failed → partial rollback failure → never claim restored.
    assert payload["error_code"] == "storage_policy_rollback_failed"
    # Migration not restored (forward deleted it, rollback cannot rewrite); file absent.
    assert not migration_path.exists()
    # Policy restored to pre-image (best-effort second step succeeds).
    if original_policy is not None:
        assert policy_path.read_bytes() == original_policy
    else:
        assert not policy_path.exists()
    # root_state restored to pre-image too (best-effort third step succeeds).
    assert config_manager.load_root_state().get("mode") == "deferred_init"


@pytest.mark.unit
def test_storage_location_select_rollback_runs_inside_same_transaction(tmp_path, monkeypatch):
    """A failing write() must be rolled back inside the same root_state_transaction().

    Regression: the old implementation submitted the rollback as a second job
    that re-acquired the lock; the window between the two transactions let a
    third party write a new root_state that the old snapshot then overwrote in
    full. Verified by ``_run_locked_storage_job`` being called exactly once (the
    forward job) with no second rollback job.
    """
    config_manager = _DummyConfigManager(tmp_path)

    # Forward write failure.
    def _deny_policy_write(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(storage_location_router_module, "save_storage_policy", _deny_policy_write)

    # Count _run_locked_storage_job calls.
    job_calls = []
    original_run_locked = storage_location_router_module._run_locked_storage_job

    async def _counting_run_locked(job):
        job_calls.append(job)
        return await original_run_locked(job)

    monkeypatch.setattr(
        storage_location_router_module,
        "_run_locked_storage_job",
        _counting_run_locked,
    )

    with _build_client(config_manager) as client:
        response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(config_manager.app_docs_dir),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    # Forward mutation calls _run_locked_storage_job once (snapshot + mutation + same-transaction rollback),
    # never a second rollback job. Bootstrap also calls once; count mutation-phase _job only.
    write_jobs = [j for j in job_calls if "_apply_storage_mutation_writes" in getattr(j, "__qualname__", "")]
    assert len(write_jobs) == 1
    # No separate _restore_storage_mutation_state job call.
    rollback_jobs = [
        j for j in job_calls
        if getattr(j, "func", None) is storage_location_router_module._restore_storage_mutation_state
    ]
    assert rollback_jobs == []


@pytest.mark.unit
def test_storage_location_select_rolls_back_when_cancelled_after_writes_landed(tmp_path, monkeypatch):
    """A cancellation that lands after the writes succeeded must still roll all three files back.

    Regression: the cancellation branch used to skip the rollback whenever
    ``_write_outcome`` was "success", on the theory that a landed write should
    not be undone. But cancelling means the startup barrier is never released
    (the route never reaches ``_release_storage_startup_barrier_or_rollback``),
    so keeping the write leaves the disk saying "location chosen" while the
    session is still locked behind the barrier. The frontend overlay stops
    appearing and a page reload cannot recover -- only an app restart can. The
    write and the barrier release are one operation, so a half-done operation
    must go back to its pre-image.
    """
    config_manager = _DummyConfigManager(tmp_path)
    anchor_root = _route_anchor_root(config_manager)

    # Three state files initially hold pre-change content so rollback restores rather than deletes.
    policy_path = get_storage_policy_path(config_manager, anchor_root=anchor_root)
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    original_policy = b'{"version": 1, "selected_root": "D:/N.E.K.O"}'
    policy_path.write_bytes(original_policy)
    migration_path = get_storage_migration_path(config_manager, anchor_root=anchor_root)
    original_migration = b'{"version": 1, "status": "completed"}'
    migration_path.write_bytes(original_migration)
    original_root_state = config_manager.load_root_state()

    # Simulate _run_locked_storage_job contract: wait for worker terminal state with all three writes persisted,
    # then deliver cancellation. Raise once after forward job only; rollback must still complete normally.
    cancel_delivered = {"done": False}
    original_run_locked = storage_location_router_module._run_locked_storage_job

    async def _cancel_after_forward_job(job):
        result = await original_run_locked(job)
        if not cancel_delivered["done"]:
            cancel_delivered["done"] = True
            raise asyncio.CancelledError()
        return result

    monkeypatch.setattr(
        storage_location_router_module,
        "_run_locked_storage_job",
        _cancel_after_forward_job,
    )

    def _write():
        # All three writes succeeded: premise for persisted writes but unreleased barrier.
        save_storage_policy(
            config_manager,
            selected_root=config_manager.app_docs_dir,
            selection_source="current",
            anchor_root=anchor_root,
        )
        storage_location_router_module.set_root_mode(
            config_manager,
            storage_location_router_module.ROOT_MODE_NORMAL,
            current_root=str(config_manager.app_docs_dir),
            last_known_good_root=str(config_manager.app_docs_dir),
        )
        return load_storage_policy(config_manager, anchor_root=anchor_root)

    state_snapshot: dict = {}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            storage_location_router_module._apply_storage_mutation_writes_or_rollback(
                config_manager,
                anchor_root=anchor_root,
                snapshot_out=state_snapshot,
                write=_write,
            )
        )

    # Precondition: complete persistence actually occurred, proving cancellation still requires rollback.
    assert state_snapshot["_write_outcome"] == "success"
    # Cancellation restores all three pre-images, never leaving disk selection committed while barrier stays locked.
    assert policy_path.read_bytes() == original_policy
    assert migration_path.read_bytes() == original_migration
    assert config_manager.load_root_state() == original_root_state


@pytest.mark.unit
def test_hobby_handoff_unreadable_checkpoint_is_not_discarded(tmp_path, monkeypatch):
    from utils import storage_migration as migration

    manager = _make_real_config_manager(tmp_path)
    target = tmp_path / "other" / "N.E.K.O"
    kept = target / "companion" / "hobbies.neko-kept-123456789abc"
    save_storage_migration(manager, {
        "status": "failed", "source_root": str(manager.app_docs_dir),
        "target_root": str(target), "retained_hobby_paths": [str(kept)],
    })
    path = get_storage_migration_path(manager)
    before = path.read_bytes()
    read = migration.read_json

    def busy(checkpoint, *args, **kwargs):
        if checkpoint == path:
            raise OSError("temporarily unavailable")
        return read(checkpoint, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(migration, "read_json", busy)
        with pytest.raises(OSError):
            migration.delete_storage_migration(manager)
    assert path.read_bytes() == before

    def fail_sync(parent):
        assert parent == Path(manager.root_state_path).parent
        raise OSError("failed location sync")

    with monkeypatch.context() as fault:
        fault.setattr(migration, "_fsync_directory", fail_sync)
        with pytest.raises(OSError, match="location sync"):
            migration.delete_storage_migration(manager)
    assert path.read_bytes() == before
    migration.delete_storage_migration(manager)
    assert manager.load_raw_root_state()["last_hobby_handoff"]["retained_hobby_paths"] == [str(kept)]


@pytest.mark.unit
@pytest.mark.parametrize("state", ["online", "offline", "legacy_offline"])
def test_storage_location_restart_rebind_keeps_character_backup_handover(tmp_path, monkeypatch, state):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals
    from utils.storage_policy import save_storage_policy

    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "old" / "N.E.K.O"
    target = tmp_path / "offline-selected" / "N.E.K.O"
    save_storage_policy(manager, selected_root=target, selection_source="custom")
    reloaded = _make_real_config_manager(tmp_path)
    target.mkdir(parents=True)
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"only copy")
    payload = {
        "status": "completed", "source_root": str(source), "target_root": str(target),
        "retained_source_mode": "manual_retention",
    }
    if state != "online":
        disconnected = source.parent.rename(tmp_path / "disconnected")
    if state != "legacy_offline":
        payload["character_backup_handover_pending"] = state == "offline"
    if state == "online":
        info = source.lstat()
        payload["character_backup_source_identity"] = {"dev": info.st_dev, "ino": info.st_ino}
    save_storage_migration(reloaded, payload)
    checkpoint = get_storage_migration_path(reloaded)
    before = checkpoint.read_bytes()
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    shutdown = Mock(return_value=None)
    with _build_client(reloaded, request_app_shutdown=shutdown) as client:
        response = client.post("/api/storage/location/restart", json={
            "selected_root": str(target), "selection_source": "current",
        })
    assert response.status_code == 200, response.json()
    assert response.json()["restart_mode"] == "rebind_only"
    shutdown.assert_called_once()
    assert checkpoint.read_bytes() == before
    if state != "online":
        disconnected.rename(source.parent)
    launcher._carry_character_operation_journals(_make_real_config_manager(tmp_path), {})
    assert (target / relative).read_bytes() == b"only copy"
    assert not (source / relative).exists()


@pytest.mark.unit
@pytest.mark.parametrize("checkpoint", ["absent", "with_copy", "sync_error", "broken", "non_object", "too_deep"])
def test_storage_location_restart_rebinds_original_root_without_creating_migration_checkpoint(
    tmp_path, monkeypatch, checkpoint,
):
    config_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root = tmp_path / "offline-selected" / "N.E.K.O"
    from utils.storage_policy import save_storage_policy

    save_storage_policy(
        config_manager,
        selected_root=unavailable_selected_root,
        selection_source="custom",
    )
    reloaded_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root.mkdir(parents=True, exist_ok=True)
    migration_path = get_storage_migration_path(reloaded_manager)
    if checkpoint in {"broken", "non_object", "too_deep"}:
        original = {
            "broken": b'{"broken"', "non_object": b'["old"]', "too_deep": b"[" * 12000 + b"]" * 12000,
        }[checkpoint]
        migration_path.parent.mkdir(parents=True, exist_ok=True)
        migration_path.write_bytes(original)
    if checkpoint in {"with_copy", "sync_error"}:
        target = tmp_path / "other" / "N.E.K.O"
        kept = target / "companion" / "hobbies.neko-kept-123456789abc"
        kept.mkdir(parents=True)
        save_storage_migration(reloaded_manager, {
            "status": "failed", "source_root": str(unavailable_selected_root),
            "target_root": str(target), "retained_hobby_paths": [str(kept)],
        })
        if checkpoint == "sync_error":
            from utils import storage_migration as migration
            original = migration_path.read_bytes()
            monkeypatch.setattr(migration, "_fsync_directory", Mock(side_effect=OSError("sync failed")))
    shutdown_calls = {"count": 0}
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    def request_app_shutdown():
        shutdown_calls["count"] += 1

    with _build_client(reloaded_manager, request_app_shutdown=request_app_shutdown) as client:
        select_response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(unavailable_selected_root),
                "selection_source": "current",
            },
        )
        restart_response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(unavailable_selected_root),
                "selection_source": "current",
            },
        )

    assert select_response.status_code == 200
    select_payload = select_response.json()
    assert select_payload["result"] == "restart_required"
    assert select_payload["restart_mode"] == "rebind_only"
    assert select_payload["estimated_required_bytes"] == 0

    assert restart_response.status_code == 200
    restart_payload = restart_response.json()
    assert restart_payload["result"] == "restart_initiated"
    assert restart_payload["restart_mode"] == "rebind_only"
    assert shutdown_calls["count"] == 1
    if checkpoint == "sync_error":
        assert migration_path.read_bytes() == original
    elif checkpoint in {"broken", "non_object", "too_deep"}:
        assert migration_path.read_bytes() == original
        assert not reloaded_manager.load_raw_root_state().get("last_hobby_handoff")
    else:
        assert not migration_path.exists()
    assert reloaded_manager.load_root_state()["last_migration_result"].startswith("restart_rebind:")
    if checkpoint == "with_copy":
        assert reloaded_manager.load_raw_root_state()["last_hobby_handoff"]["retained_hobby_paths"] == [str(kept)]
        with _build_client(reloaded_manager) as api:
            detail = api.get("/api/storage/location/status").json()["migration"]
            assert detail["unverified_hobby_paths"] == [str(kept)]
            assert not detail["retained_hobby_paths"]


@pytest.mark.unit
@pytest.mark.parametrize("failure_stage", ["shutdown", "write", "snapshot", "rollback", "write_rollback"])
def test_storage_location_restart_rebind_rolls_back_state_when_shutdown_fails(tmp_path, monkeypatch, failure_stage):
    config_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root = tmp_path / "offline-selected" / "N.E.K.O"
    from utils.storage_policy import save_storage_policy

    save_storage_policy(
        config_manager,
        selected_root=unavailable_selected_root,
        selection_source="custom",
    )
    reloaded_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root.mkdir(parents=True, exist_ok=True)
    previous_policy = load_storage_policy(reloaded_manager, anchor_root=reloaded_manager.anchor_root)
    previous_root_state = reloaded_manager.load_root_state()
    restores = []
    real_restore = storage_location_router_module._restore_storage_mutation_state
    def restore(*args, **kwargs):
        restores.append(1)
        if failure_stage in {"rollback", "write_rollback"}:
            raise RuntimeError("private-restore-worker-error")
        return real_restore(*args, **kwargs)
    monkeypatch.setattr(storage_location_router_module, "_restore_storage_mutation_state", restore)
    if failure_stage in {"write", "write_rollback"}:
        def deny_write(*args, **kwargs):
            raise PermissionError("private-write-path")
        monkeypatch.setattr(storage_location_router_module, "save_storage_policy", deny_write)
    elif failure_stage == "snapshot":
        def deny_snapshot(path):
            raise storage_location_router_module._StorageStateUnreadable(path, PermissionError("private-read-path"))
        monkeypatch.setattr(storage_location_router_module, "_read_state_file_preimage", deny_snapshot)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    def request_app_shutdown():
        raise RuntimeError("shutdown failed")

    with _build_client(reloaded_manager, request_app_shutdown=request_app_shutdown) as client:
        response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(unavailable_selected_root),
                "selection_source": "current",
            },
        )

    assert response.status_code == 500
    payload = response.json()
    assert payload["error_code"] == {
        "shutdown": "restart_schedule_failed", "write": "storage_policy_write_failed",
        "snapshot": "storage_state_unreadable",
        "rollback": "restart_rollback_failed",
        "write_rollback": "restart_rollback_failed",
    }[failure_stage]
    assert "private-" not in payload["error"]
    assert len(restores) == (0 if failure_stage == "snapshot" else 1)
    if failure_stage in {"rollback", "write_rollback"}:
        return
    assert payload["restart_mode"] == "rebind_only"
    assert load_storage_policy(reloaded_manager, anchor_root=reloaded_manager.anchor_root) == previous_policy
    assert reloaded_manager.load_root_state() == previous_root_state
    assert not get_storage_migration_path(reloaded_manager).exists()


@pytest.mark.unit
def test_storage_location_recovery_keeps_third_path_blocked_after_launcher_exports_anchor_runtime_layout(
    tmp_path,
    monkeypatch,
):
    config_manager = _make_real_config_manager(tmp_path)
    unavailable_selected_root = tmp_path / "offline-selected" / "N.E.K.O"
    from utils.storage_policy import save_storage_policy

    save_storage_policy(
        config_manager,
        selected_root=unavailable_selected_root,
        selection_source="custom",
    )

    recovery_manager = _make_real_config_manager(tmp_path)
    recovery_layout = resolve_storage_layout(recovery_manager)
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", recovery_layout["selected_root"])
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", recovery_layout["anchor_root"])
    reloaded_manager = _make_real_config_manager(tmp_path)
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    third_root = tmp_path / "third-path" / "N.E.K.O"

    with _build_client(reloaded_manager, request_app_shutdown=lambda: None) as client:
        select_response = client.post(
            "/api/storage/location/select",
            json={
                "selected_root": str(third_root),
                "selection_source": "custom",
            },
        )
        restart_response = client.post(
            "/api/storage/location/restart",
            json={
                "selected_root": str(third_root),
                "selection_source": "custom",
            },
        )

    assert select_response.status_code == 409
    assert select_response.json()["error_code"] == "recovery_source_unavailable"
    assert restart_response.status_code == 409
    assert restart_response.json()["error_code"] == "recovery_source_unavailable"


@pytest.mark.unit
def test_storage_location_status_exposes_completed_migration_notice(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")
    atomic_write_json(
        source_root / "config" / "workshop_config.json",
        {
            "default_workshop_folder": str(source_root / "workshop"),
            "user_workshop_folder": str(source_root / "workshop" / "cached"),
            "user_mod_folder": str(tmp_path / "external-mods"),
        },
        ensure_ascii=False,
        indent=2,
    )

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    run_pending_storage_migration(config_manager)

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        response = client.get("/api/storage/location/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["ready"] is True
    assert payload["migration_stage"] == "completed"
    assert payload["storage"]["legacy_cleanup_pending"] is True
    assert payload["migration"]["retained_source_root"] == str(source_root.resolve())
    assert payload["migration"]["retained_source_mode"] == "manual_retention"
    assert payload["migration"]["completed_at"]
    assert payload["completion_notice"]["completed"] is True
    assert payload["completion_notice"]["source_root"] == str(source_root.resolve())
    assert payload["completion_notice"]["target_root"] == str(target_root.resolve())
    assert payload["completion_notice"]["retained_root"] == str(source_root.resolve())
    assert payload["completion_notice"]["cleanup_available"] is True

    migrated_workshop_config = json.loads((target_root / "config" / "workshop_config.json").read_text(encoding="utf-8"))
    assert migrated_workshop_config["default_workshop_folder"] == str((target_root / "workshop").resolve())
    assert migrated_workshop_config["user_workshop_folder"] == str((target_root / "workshop" / "cached").resolve())
    assert migrated_workshop_config["user_mod_folder"] == str(tmp_path / "external-mods")


@pytest.mark.unit
def test_storage_location_cleanup_retained_source_removes_old_runtime_root(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    run_pending_storage_migration(config_manager)

    reloaded_manager = _make_real_config_manager(tmp_path)
    assert source_root.exists()

    with _build_client(reloaded_manager) as client:
        response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
        status_response = client.get("/api/storage/location/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["cleaned_root"] == str(source_root.resolve())
    assert not source_root.exists()
    status_payload = status_response.json()
    assert status_payload["storage"]["legacy_cleanup_pending"] is False
    assert status_payload["completion_notice"]["completed"] is False

    migration_payload = load_storage_migration(reloaded_manager)
    assert migration_payload["backup_root"] == ""
    assert migration_payload["retained_source_root"] == ""
    assert migration_payload["retained_source_mode"] == "cleaned"

    root_state = reloaded_manager.load_root_state()
    assert root_state["legacy_cleanup_pending"] is False
    assert root_state["last_migration_backup"] == ""


@pytest.mark.unit
def test_storage_location_cleanup_rejects_changed_copy_evidence(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (source_root / "config" / "characters.json").write_text("changed!", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    # The changed entry is kept and reported, not deleted.
    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["error_code"] == "retained_source_cleanup_incomplete"
    assert cleanup_response.json()["remaining_entries"] == ["config"]
    assert (source_root / "config" / "characters.json").read_text(encoding="utf-8") == "changed!"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_location_cleanup_allows_a_target_used_since_migration(tmp_path):
    """Running the app on the new root must not make the old copy uncleanable."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (target_root / "config" / "characters.json").write_text("edited in the app", encoding="utf-8")
    (target_root / "config" / "core_config.json").write_text("{}", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert cleanup_response.json()["retained_root_kept"] is False
    assert not source_root.exists()
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "edited in the app"


def _migrate_config_then_replace_target(tmp_path, replace_target):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    shutil.rmtree(target_root / "config")
    replace_target(target_root / "config", tmp_path)

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
    return cleanup_response, source_root


def _migrate_config_and_memory(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "memory").mkdir(parents=True)
    (source_root / "memory" / "recent.json").write_text("[]", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    return source_root, target_root


@pytest.mark.unit
def test_storage_location_cleanup_keeps_an_entry_that_fails_to_delete(tmp_path, monkeypatch):
    """A file locked mid-delete keeps that entry; the others are still cleaned."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    original_remove = storage_location_router_module.remove_runtime_entry

    def _locked_memory(path):
        # Cleanup deletes a private rename of the entry; recognise memory by its file.
        if (Path(path) / "recent.json").exists():
            raise PermissionError(32, "the file is being used by another process")
        return original_remove(path)

    monkeypatch.setattr(storage_location_router_module, "remove_runtime_entry", _locked_memory)
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409, cleanup_response.json()
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert not (source_root / "config").exists()
    assert (source_root / "memory" / "recent.json").is_file()


@pytest.mark.unit
def test_storage_location_cleanup_keeps_an_entry_that_cannot_be_read(tmp_path, monkeypatch):
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    original_snapshot = storage_location_router_module.snapshot_runtime_entry

    def _unreadable_memory(path):
        # Cleanup compares a private rename of the entry; recognise memory by its file.
        if Path(path).parent == source_root and (Path(path) / "recent.json").exists():
            raise PermissionError(32, "the file is being used by another process")
        return original_snapshot(path)

    monkeypatch.setattr(storage_location_router_module, "snapshot_runtime_entry", _unreadable_memory)
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409, cleanup_response.json()
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert not (source_root / "config").exists()
    assert (source_root / "memory" / "recent.json").is_file()


@pytest.mark.unit
def test_storage_location_cleanup_removes_read_only_entries(tmp_path):
    """A read-only file (Windows) or directory (POSIX) must not stop cleanup halfway."""
    import stat

    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    frozen_dir = source_root / "config" / "frozen"
    frozen_dir.mkdir(parents=True)
    (source_root / "config" / "a_first.json").write_text("first", encoding="utf-8")
    (frozen_dir / "locked.json").write_text("locked", encoding="utf-8")
    (source_root / "config" / "z_last.json").write_text("last", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (frozen_dir / "locked.json").chmod(stat.S_IREAD)
    if os.name == "posix":
        frozen_dir.chmod(0o555)

    reloaded_manager = _make_real_config_manager(tmp_path)
    try:
        with _build_client(reloaded_manager) as client:
            cleanup_response = client.post(
                "/api/storage/location/retained-source/cleanup",
                json={"retained_root": str(source_root)},
            )
    finally:
        if frozen_dir.exists():
            frozen_dir.chmod(0o755)
            (frozen_dir / "locked.json").chmod(stat.S_IREAD | stat.S_IWRITE)

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert not source_root.exists()


@pytest.mark.unit
@pytest.mark.parametrize("leftover", ["none", "directory", "note", "legacy", "interrupted"])
def test_retained_cleanup_waits_for_character_journal_handover(tmp_path, leftover):
    from types import SimpleNamespace

    from services import character_operation_journal as journals

    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "legacy-runtime" / "N.E.K.O"
    target = tmp_path / "target-selected" / "N.E.K.O"
    roster = source / "config" / "characters.json"
    roster.parent.mkdir(parents=True)
    roster.write_text('{"猫娘":{"Old":{}}}', encoding="utf-8")
    journal = journals.CharacterOperationJournal(SimpleNamespace(app_docs_dir=source), "neko-rename-character-")
    backup = journal.path / "00" / "Old" / "facts.json"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"only copy")
    records = [{"target": source / "memory" / "Old", "backup": backup.parent}]
    journal.begin(journals.OPERATION_RENAME, records, old_name="Old", new_name="New", roster={"Old": {}})
    journal.advance("rolling_back")
    journal.defer_rollback(records, roster_restored=True)
    journals._leave_deferred_note(journal.path)

    create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="recommended",
    )
    assert run_pending_storage_migration(manager)["completed"] is True
    with patch.object(shutil, "copytree", side_effect=PermissionError("journal busy")):
        assert journals.carry_pending_character_operations(source, target) == 0
    moved = target / backup.relative_to(source)
    assert not moved.exists()
    reloaded = _make_real_config_manager(tmp_path)
    endpoint = "/api/storage/location/retained-source/cleanup"
    with _build_client(reloaded) as client:
        response = client.post(endpoint, json={"retained_root": str(source)})
        assert response.status_code == 409, response.json()
        assert response.json()["error_code"] == "retained_source_character_backup_pending"
        assert journals.BACKUP_ROOT_DIRNAME in response.json()["remaining_entries"]
        assert backup.read_bytes() == b"only copy"
        assert roster.exists()
        assert load_storage_migration(reloaded)["retained_source_root"] == str(source)
        note = journals._deferred_note(journal.path)
        legacy = journal.path.parent / "neko-rename-character-abc" / "face.png"
        with pytest.MonkeyPatch.context() as mp:
            if leftover == "directory":
                remove = shutil.rmtree

                def locked(path, *args, **kwargs):
                    if Path(path) == journal.path:
                        raise PermissionError("still open")
                    return remove(path, *args, **kwargs)

                mp.setattr(shutil, "rmtree", locked)
            elif leftover == "note":
                unlink = Path.unlink

                def busy(path, *args, **kwargs):
                    if path == note:
                        raise PermissionError("note locked")
                    return unlink(path, *args, **kwargs)

                mp.setattr(Path, "unlink", busy)
            elif leftover == "interrupted":
                mp.setattr(journals, "_discard_carried_source", lambda directory: None)
            assert journals.carry_pending_character_operations(source, target) == 1
        assert moved.read_bytes() == b"only copy"
        destination = target / journal.path.relative_to(source)
        assert (destination / journals.JOURNAL_FILENAME).is_file()
        if leftover != "none":
            if leftover == "legacy":
                legacy.parent.mkdir()
                legacy.write_bytes(b"manual")
            elif leftover == "note":
                assert note.exists() and not journal.path.exists()
            else:
                assert backup.exists()
            # The next launch may consume the published journal before it
            # retries cleanup in the previous root.
            journals._settle_directory(destination)
            assert not destination.exists()
            assert journals.carry_pending_character_operations(source, target) == 0
            if leftover == "legacy":
                assert (target / legacy.relative_to(source)).read_bytes() == b"manual"
        response = client.post(endpoint, json={"retained_root": str(source)})
        assert response.status_code == 200, response.json()
        assert not source.exists()


@pytest.mark.unit
def test_character_backup_classification_race_keeps_source(tmp_path):
    from utils.storage import CHARACTER_BACKUP_DIRNAME, migration

    (tmp_path / CHARACTER_BACKUP_DIRNAME).mkdir()
    with patch.object(migration, "classify_entry_no_follow", side_effect=PermissionError("busy")):
        assert migration.has_retained_character_backups(tmp_path)


@pytest.mark.unit
def test_retained_cleanup_preserves_character_backup_arriving_during_removal(tmp_path, monkeypatch):
    from utils.storage import CHARACTER_BACKUP_DIRNAME
    from utils.storage.migration import reconcile_finished_retained_cleanup

    source, _ = _migrate_config_and_memory(tmp_path)
    rescue = source / CHARACTER_BACKUP_DIRNAME / "set-aside-001" / "face.png"
    begin_removal = storage_location_router_module.record_retained_root_removal_started

    def late_backup(*args, **kwargs):
        begin_removal(*args, **kwargs)
        rescue.parent.mkdir(parents=True)
        rescue.write_bytes(b"only copy")

    monkeypatch.setattr(storage_location_router_module, "record_retained_root_removal_started", late_backup)
    response = _cleanup_request(tmp_path, source)
    assert response.status_code == 409, response.json()
    assert response.json()["error_code"] == "retained_source_character_backup_pending"
    assert response.json()["remaining_entries"] == [CHARACTER_BACKUP_DIRNAME]
    assert rescue.read_bytes() == b"only copy"
    reloaded = _make_real_config_manager(tmp_path)
    assert reconcile_finished_retained_cleanup(reloaded, anchor_root=reloaded.anchor_root) == ""
    assert load_storage_migration(reloaded)["retained_source_root"] == str(source)


@pytest.mark.unit
@pytest.mark.parametrize("phase", ["before_cleanup", "before_completion"])
def test_retained_cleanup_keeps_unreadable_checkpoint(tmp_path, monkeypatch, phase):
    from utils.storage import migration

    source, _ = _migrate_config_and_memory(tmp_path)
    manager = _make_real_config_manager(tmp_path)
    path = get_storage_migration_path(manager)
    before = path.read_bytes()
    read = migration.read_json
    notice = storage_location_router_module._build_completed_migration_notice
    complete = storage_location_router_module.record_retained_cleanup_completed

    def locked(file, *args, **kwargs):
        if Path(file) == path:
            raise PermissionError("checkpoint locked")
        return read(file, *args, **kwargs)

    def after_notice(*args, **kwargs):
        result = notice(*args, **kwargs)
        monkeypatch.setattr(migration, "read_json", locked)
        return result

    def before_completion(*args, **kwargs):
        nonlocal before
        before = path.read_bytes()
        monkeypatch.setattr(migration, "read_json", locked)
        return complete(*args, **kwargs)

    if phase == "before_cleanup":
        monkeypatch.setattr(storage_location_router_module, "_build_completed_migration_notice", after_notice)
    else:
        monkeypatch.setattr(storage_location_router_module, "record_retained_cleanup_completed", before_completion)
    response = _cleanup_request(tmp_path, source)
    assert path.read_bytes() == before
    assert response.status_code == 500, response.json()
    if phase == "before_cleanup":
        assert (source / "memory" / "recent.json").read_text(encoding="utf-8") == "[]"
    monkeypatch.undo()
    assert _cleanup_request(tmp_path, source).status_code == 200
    assert load_storage_migration(manager)["retained_source_mode"] == "cleaned"


@pytest.mark.unit
@pytest.mark.parametrize("retry", ["launch", "request"])
def test_retained_cleanup_retries_published_checkpoint_after_sync_failure(tmp_path, monkeypatch, retry):
    from utils import file_utils

    source = tmp_path / "legacy-runtime" / "N.E.K.O"
    _hide_directory_inode(monkeypatch, source)
    _migrate_config_and_memory(tmp_path)
    manager = _make_real_config_manager(tmp_path)
    checkpoint = load_storage_migration(manager)
    witness = source / f".neko-character-source-{checkpoint['character_backup_source_identity']['witness']}"
    directory = get_storage_migration_path(manager).parent
    sync = file_utils._fsync_directory
    failed = False

    def fail_sync(path):
        nonlocal failed
        if Path(path) == directory and witness.exists() and not (source / "logs").exists():
            failed = True
            raise OSError("cannot sync cleanup checkpoint")
        sync(path)

    # The removal intent is written before the regenerable logs are removed.
    (source / "logs").mkdir(exist_ok=True)
    with patch.object(file_utils, "_fsync_directory", side_effect=fail_sync):
        response = _cleanup_request(tmp_path, source)
    assert failed and response.status_code == 500, response.json()
    assert witness.is_dir()
    interrupted = load_storage_migration(manager)
    assert interrupted["retained_source_mode"] != "cleaned"
    assert interrupted["character_backup_source_identity"] == checkpoint["character_backup_source_identity"]
    if retry == "launch":
        run_pending_storage_migration(manager)
    else:
        assert _cleanup_request(tmp_path, source).status_code == 200
    assert not source.exists()
    assert load_storage_migration(manager)["retained_source_mode"] == "cleaned"
    assert manager.load_root_state()["legacy_cleanup_pending"] is False


@pytest.mark.unit
@pytest.mark.parametrize("arrival", [
    "start", "logs", "rmdir", "before_completion", "final_rmdir", "replacement", "withdraw_failed",
])
def test_retained_cleanup_retries_late_character_backup_without_directory_inode(tmp_path, monkeypatch, arrival):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals
    from utils.storage import migration

    manager = _make_real_config_manager(tmp_path)
    source, current, target = [tmp_path / name / "N.E.K.O" for name in ("previous", "current", "next")]
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-first" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"original")
    _hide_directory_inode(monkeypatch, source)
    create_pending_storage_migration(manager, source_root=source, target_root=current, selection_source="recommended")
    result = run_pending_storage_migration(manager)
    assert result["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    launcher._carry_character_operation_journals(reloaded, result)
    before = load_storage_migration(reloaded)
    assert before["character_backup_handover_pending"] is False
    assert before["character_backup_source_identity"]["witness"]
    (source / "logs").mkdir(exist_ok=True)
    late = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-late" / "YUI.png"

    def write_backup():
        (source / late).parent.mkdir(parents=True)
        (source / late).write_bytes(b"late")

    start = storage_location_router_module.record_retained_root_removal_started
    complete = storage_location_router_module.record_retained_cleanup_completed
    remove = storage_location_router_module.remove_runtime_entry
    rmdir = Path.rmdir
    save = migration.save_storage_migration
    witness = source / f".neko-character-source-{before['character_backup_source_identity']['witness']}"

    def save_checkpoint(manager, payload, **kwargs):
        if arrival == "withdraw_failed" and (source / late).exists():
            raise OSError("cannot withdraw removal")
        return save(manager, payload, **kwargs)

    def begin(*args, **kwargs):
        start(*args, **kwargs)
        if arrival in ("start", "withdraw_failed"):
            write_backup()

    def finish(*args, **kwargs):
        if arrival == "before_completion":
            write_backup()
        return complete(*args, **kwargs)

    def remove_entry(path):
        remove(path)
        if arrival == "logs" and path == source / "logs":
            write_backup()

    def remove_directory(path):
        if path == source and arrival == "replacement" and not witness.exists():
            source.rename(tmp_path / "away")
            write_backup()
        if path == source and (arrival == "rmdir" or (arrival == "final_rmdir" and not witness.exists())):
            write_backup()
        rmdir(path)

    with monkeypatch.context() as patcher:
        patcher.setattr(storage_location_router_module, "record_retained_root_removal_started", begin)
        patcher.setattr(storage_location_router_module, "record_retained_cleanup_completed", finish)
        patcher.setattr(storage_location_router_module, "remove_runtime_entry", remove_entry)
        patcher.setattr(Path, "rmdir", remove_directory)
        patcher.setattr(migration, "save_storage_migration", save_checkpoint)
        response = _cleanup_request(tmp_path, source)
    if arrival == "withdraw_failed":
        assert response.status_code == 500, response.json()
    else:
        assert response.status_code == 409, response.json()
        assert response.json()["error_code"] == "retained_source_character_backup_pending"
        assert response.json()["remaining_entries"] == [journals.BACKUP_ROOT_DIRNAME]
    assert (source / late).read_bytes() == b"late"
    interrupted = load_storage_migration(reloaded)
    assert bool(interrupted.get("retained_root_removal_started_at")) == (arrival == "withdraw_failed")
    assert interrupted["character_backup_source_identity"] == before["character_backup_source_identity"]
    if arrival == "replacement":
        assert not witness.exists()
        launcher._carry_character_operation_journals(reloaded, run_pending_storage_migration(reloaded))
        assert not (current / late).exists()
        assert (source / late).read_bytes() == b"late"
        assert load_storage_migration(reloaded)["character_backup_handover_pending"] is True
        return
    assert witness.is_dir()
    if arrival != "withdraw_failed":
        assert interrupted["character_backup_handover_pending"] is True

    disconnected = source.rename(tmp_path / "disconnected")
    run_pending_storage_migration(reloaded)
    assert load_storage_migration(reloaded) == interrupted
    with _build_client(reloaded) as client:
        response = client.post("/api/storage/location/preflight", json={
            "selected_root": str(target), "selection_source": "recommended",
        })
        assert response.status_code == 409, response.json()
        assert response.json()["error_code"] == "migration_character_backup_pending"
    (source / late).parent.mkdir(parents=True)
    (source / late).write_bytes(b"wrong disk")
    launcher._carry_character_operation_journals(reloaded, run_pending_storage_migration(reloaded))
    assert (source / late).read_bytes() == b"wrong disk"
    assert not (current / late).exists()
    source.rename(tmp_path / "replacement")
    disconnected.rename(source)
    launcher._carry_character_operation_journals(reloaded, run_pending_storage_migration(reloaded))
    assert (current / late).read_bytes() == b"late"
    assert (current / relative).read_bytes() == b"original"
    assert _cleanup_request(tmp_path, source).json()["retained_root_kept"] is False
    assert not source.exists()


@pytest.mark.unit
def test_storage_location_cleanup_removes_regenerable_dirs_from_a_non_anchor_root(tmp_path):
    """Old logs and plugin install records must not keep the old root alive."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (source_root / "logs").mkdir()
    (source_root / "logs" / "old.log").write_text("old", encoding="utf-8")
    (source_root / "plugin-runtime" / "plugin-installs").mkdir(parents=True)
    (source_root / "plugin-runtime" / "plugin-installs" / "task.json").write_text("{}", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert cleanup_response.json()["retained_root_kept"] is False
    assert not source_root.exists()


@pytest.mark.unit
def test_storage_location_cleanup_reports_when_other_files_keep_the_retained_root(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    clips = source_root / "ambient_voice_cache"
    clips.mkdir()
    (clips / "sample.clip").write_bytes(b"audio")
    other = source_root / "cache" / "other.bin"
    other.parent.mkdir()
    other.write_bytes(b"unrelated")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    assert not (target_root / clips.name).exists()
    (source_root / "my-notes.txt").write_text("not runtime data", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert cleanup_response.json()["retained_root_kept"] is True
    assert not (source_root / "config").exists()
    assert (source_root / "my-notes.txt").read_text(encoding="utf-8") == "not runtime data"
    assert not clips.exists()
    assert other.read_bytes() == b"unrelated"


@pytest.mark.unit
def test_storage_location_cleanup_refuses_a_linked_retained_root(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    # The retained root is swapped for a link to a directory holding the
    # same content, so every per-entry check would pass through the link.
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(source_root), str(elsewhere))
    try:
        os.symlink(elsewhere, source_root, target_is_directory=True)
    except OSError as exc:
        shutil.move(str(elsewhere), str(source_root))
        pytest.skip(f"symlink creation is unavailable: {exc}")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code != 200
    assert (elsewhere / "config" / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_location_v1_cleanup_accepts_rebased_workshop_config(tmp_path):
    """v1 rewrote workshop paths into the target; that alone must not block cleanup."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(source_root / "mods")}),
        encoding="utf-8",
    )
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    rebased = json.loads(
        (target_root / "config" / "workshop_config.json").read_text(encoding="utf-8")
    )
    assert rebased["user_mod_folder"] == str((target_root / "mods").resolve())
    _downgrade_to_v1_checkpoint(config_manager)

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_storage_location_v1_cleanup_rebases_a_read_only_workshop_config(tmp_path):
    """The v1 comparison rewrites a scratch copy; a read-only original must not break it."""
    import stat

    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    workshop_config = source_root / "config" / "workshop_config.json"
    workshop_config.write_text(
        json.dumps({"user_mod_folder": str(source_root / "mods")}),
        encoding="utf-8",
    )
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    workshop_config.chmod(stat.S_IREAD)
    if os.name == "posix":
        (source_root / "config").chmod(0o555)

    reloaded_manager = _make_real_config_manager(tmp_path)
    try:
        with _build_client(reloaded_manager) as client:
            cleanup_response = client.post(
                "/api/storage/location/retained-source/cleanup",
                json={"retained_root": str(source_root)},
            )
    finally:
        if (source_root / "config").exists():
            (source_root / "config").chmod(0o755)
            workshop_config.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_storage_location_cleanup_keeps_source_when_target_changed_kind(tmp_path):
    def _replace_with_file(target_entry, _tmp_path):
        target_entry.write_text("not a directory any more", encoding="utf-8")

    cleanup_response, source_root = _migrate_config_then_replace_target(
        tmp_path, _replace_with_file
    )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["remaining_entries"] == ["config"]
    assert (source_root / "config" / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_location_cleanup_keeps_source_when_target_is_a_dangling_link(tmp_path):
    def _replace_with_dangling_link(target_entry, tmp_path):
        try:
            os.symlink(tmp_path / "gone", target_entry, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink creation is unavailable: {exc}")

    cleanup_response, source_root = _migrate_config_then_replace_target(
        tmp_path, _replace_with_dangling_link
    )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["remaining_entries"] == ["config"]
    assert (source_root / "config" / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_location_cleanup_reports_unproved_runtime_entries(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (source_root / "memory").mkdir()
    (source_root / "memory" / "unproved.json").write_text("{}", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json() == {
        "ok": False,
        "error_code": "retained_source_cleanup_incomplete",
        "error": "旧数据目录仍含缺少复制证据的运行时条目，已保留供人工确认。",
        "retained_root": str(source_root.resolve()),
        "remaining_entries": ["memory"],
        "retained_root_unlistable": False,
    }
    assert (source_root / "memory" / "unproved.json").is_file()
    migration_payload = load_storage_migration(reloaded_manager)
    assert migration_payload["retained_source_mode"] == "manual_retention"
    assert migration_payload["retained_source_root"] == str(source_root.resolve())


@pytest.mark.unit
@pytest.mark.parametrize("v1_checkpoint", (False, True))
def test_storage_location_cleanup_finishes_after_the_user_removes_the_rest(
    tmp_path, v1_checkpoint
):
    """A reported leftover removed by hand must not turn the retry into a 500."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    if v1_checkpoint:
        _downgrade_to_v1_checkpoint(config_manager)
    (source_root / "memory").mkdir()
    (source_root / "memory" / "unproved.json").write_text("{}", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        first = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
        assert first.status_code == 409
        assert first.json()["remaining_entries"] == ["memory"]
        assert not (source_root / "config").exists()

        shutil.rmtree(source_root / "memory")
        second = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert second.status_code == 200, second.json()
    assert not source_root.exists()
    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "cleaned"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "original"


def _downgrade_to_v1_checkpoint(config_manager) -> None:
    """Rewrite a completed checkpoint as one a pre-evidence (v1) build wrote."""
    migration_payload = dict(load_storage_migration(config_manager))
    migration_payload["version"] = 1
    migration_payload.pop("copied_entries", None)
    save_storage_migration(config_manager, migration_payload)


@pytest.mark.unit
def test_storage_location_cleanup_accepts_a_v1_checkpoint_without_copy_evidence(tmp_path):
    """Migrations completed before copy evidence existed must still be cleanable."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        status_payload = client.get("/api/storage/location/status").json()
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert status_payload["completion_notice"]["cleanup_available"] is True
    assert cleanup_response.status_code == 200, cleanup_response.json()
    assert not source_root.exists()
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_location_v1_cleanup_keeps_entries_the_target_does_not_have(tmp_path):
    """Without evidence, only entries that also exist in the target may go."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    (source_root / "memory").mkdir()
    (source_root / "memory" / "only-here.json").write_text("{}", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "only-here.json").is_file()
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_storage_location_v1_cleanup_keeps_entries_whose_target_changes_while_compared(tmp_path, monkeypatch):
    """The target matched when it was read, then a sync client rewrote it
    before the retained copy was deleted: that copy may be the last one."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "recent.json").write_text("[1, 2, 3]", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    original_snapshot = storage_location_router_module.snapshot_runtime_entry

    def _snapshot_then_target_rewritten(path):
        manifest = original_snapshot(path)
        if Path(path) == target_root / "memory":
            (target_root / "memory" / "recent.json").write_text("rewritten by a sync client", encoding="utf-8")
        return manifest

    monkeypatch.setattr(storage_location_router_module, "snapshot_runtime_entry", _snapshot_then_target_rewritten)

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409, cleanup_response.json()
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").read_text(encoding="utf-8") == "[1, 2, 3]"


@pytest.mark.unit
def test_storage_location_v1_cleanup_keeps_entries_whose_target_content_differs(tmp_path):
    """A same-named target entry is not evidence; its content must match."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "recent.json").write_text("[1, 2, 3]", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    # The target's copy is only a leftover: the same name, none of the data.
    (target_root / "memory" / "recent.json").unlink()

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").read_text(encoding="utf-8") == "[1, 2, 3]"
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_storage_location_cleanup_retained_anchor_root_removes_runtime_entries_only(tmp_path):
    config_manager = _make_anchor_root_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")
    (source_root / "memory" / "A").mkdir(parents=True, exist_ok=True)
    (source_root / "memory" / "A" / "recent.json").write_text("[]", encoding="utf-8")
    (source_root / "state").mkdir(parents=True, exist_ok=True)
    (source_root / "state" / "storage_policy.json").write_text("{}", encoding="utf-8")
    (source_root / "cloudsave").mkdir(parents=True, exist_ok=True)
    (source_root / "cloudsave" / "manifest.json").write_text("{}", encoding="utf-8")
    # A run started without the launcher may still write logs here.
    (source_root / "logs").mkdir(parents=True, exist_ok=True)
    (source_root / "logs" / "current.log").write_text("live", encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    run_pending_storage_migration(config_manager)

    reloaded_manager = _make_anchor_root_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        status_response = client.get("/api/storage/location/status")
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert status_response.status_code == 200
    status_payload = status_response.json()
    assert status_payload["completion_notice"]["completed"] is True
    assert status_payload["completion_notice"]["retained_root"] == str(source_root.resolve())
    assert status_payload["completion_notice"]["cleanup_available"] is True

    assert cleanup_response.status_code == 200
    cleanup_payload = cleanup_response.json()
    assert cleanup_payload["ok"] is True
    assert cleanup_payload["cleaned_root"] == str(source_root.resolve())
    # The anchor root keeps state and cloud saves; the UI must not claim it is gone.
    assert cleanup_payload["retained_root_kept"] is True

    assert source_root.exists()
    assert not (source_root / "config").exists()
    assert not (source_root / "memory").exists()
    assert (source_root / "state" / "storage_migration.json").exists()
    assert (source_root / "cloudsave" / "manifest.json").read_text(encoding="utf-8") == "{}"
    assert (source_root / "logs" / "current.log").read_text(encoding="utf-8") == "live"

    migration_payload = load_storage_migration(reloaded_manager)
    assert migration_payload["retained_source_root"] == ""
    assert migration_payload["retained_source_mode"] == "cleaned"

    root_state = reloaded_manager.load_root_state()
    assert root_state["legacy_cleanup_pending"] is False
    assert root_state["last_migration_backup"] == ""


@pytest.mark.unit
def test_storage_location_cleanup_rejects_retained_root_that_contains_target_root(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    retained_root = tmp_path / "retained-root"
    target_root = retained_root / "target-selected" / "N.E.K.O"
    retained_root.mkdir(parents=True, exist_ok=True)
    target_root.mkdir(parents=True, exist_ok=True)
    (retained_root / "config").mkdir(parents=True, exist_ok=True)
    (target_root / "config").mkdir(parents=True, exist_ok=True)
    save_storage_migration(
        config_manager,
        {
            "version": 1,
            "status": "completed",
            "source_root": str(retained_root),
            "target_root": str(target_root),
            "selection_source": "custom",
            "backup_root": str(retained_root),
            "retained_source_root": str(retained_root),
            "retained_source_mode": "manual_retention",
            "completed_at": "2026-04-25T00:00:00Z",
        },
        anchor_root=config_manager.anchor_root,
    )
    config_manager.save_root_state({
        "version": 1,
        "mode": "normal",
        "current_root": str(target_root),
        "last_known_good_root": str(target_root),
        "last_migration_source": str(retained_root),
        "last_migration_backup": str(retained_root),
        "last_migration_result": f"completed:{target_root}",
        "last_successful_boot_at": "",
        "legacy_cleanup_pending": True,
    })

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        status_response = client.get("/api/storage/location/status")
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(retained_root)},
        )

    assert status_response.status_code == 200
    status_payload = status_response.json()
    assert status_payload["completion_notice"]["completed"] is True
    assert status_payload["completion_notice"]["cleanup_available"] is False
    assert cleanup_response.status_code == 404
    assert retained_root.exists()
    assert target_root.exists()
    assert (target_root / "config").exists()
    migration_payload = load_storage_migration(reloaded_manager)
    assert migration_payload["status"] == "completed"


@pytest.mark.unit
@pytest.mark.parametrize("entry_name", ["pngtuber", "watch_together", "runtimes", "embedding_models"])
def test_target_with_only_entries_added_later_counts_as_existing_content(tmp_path, entry_name):
    config_manager = _make_real_config_manager(tmp_path)
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (target_root / entry_name).mkdir(parents=True)
    (target_root / entry_name / "existing.bin").write_bytes(b"existing")

    assert storage_location_router_module._target_root_has_user_content(target_root, config_manager) is True


@pytest.mark.unit
def test_storage_location_v1_cleanup_keeps_entries_v1_never_migrated(tmp_path):
    """v1 copied only its own list; pngtuber in the old root was never copied."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    (source_root / "pngtuber" / "Alice").mkdir(parents=True)
    (source_root / "pngtuber" / "Alice" / "idle.png").write_bytes(b"png")
    (source_root / "logs").mkdir()
    (source_root / "logs" / "old.log").write_text("old", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    # Reported, not deleted: until the catch-up has run, pngtuber is data
    # still to be copied over, and the root must not count as cleaned.
    assert cleanup_response.status_code == 409, cleanup_response.json()
    assert cleanup_response.json()["remaining_entries"] == ["pngtuber"]
    assert (source_root / "pngtuber" / "Alice" / "idle.png").read_bytes() == b"png"
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_storage_location_cleanup_keeps_regenerable_dirs_while_entries_remain(tmp_path):
    """Old logs stay while the user still has entries to sort out in that root."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (source_root / "memory").mkdir()
    (source_root / "memory" / "only-here.json").write_text("{}", encoding="utf-8")
    (source_root / "logs").mkdir()
    (source_root / "logs" / "old.log").write_text("old", encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        cleanup_response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert cleanup_response.status_code == 409
    assert cleanup_response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "logs" / "old.log").is_file()
    assert not (source_root / "config").exists()


def _cleanup_with_snapshot_hook(tmp_path, monkeypatch, hook):
    source_root, target_root = _migrate_config_and_memory(tmp_path)
    original_snapshot = storage_location_router_module.snapshot_runtime_entry

    def _snapshot(path):
        manifest = original_snapshot(path)
        if Path(path).parent == source_root and (Path(path) / "recent.json").exists():
            return hook(source_root, Path(path), manifest)
        return manifest

    monkeypatch.setattr(storage_location_router_module, "snapshot_runtime_entry", _snapshot)
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
    return source_root, response


@pytest.mark.unit
def test_storage_location_cleanup_spares_data_written_right_after_the_check(tmp_path, monkeypatch):
    """A writer still using the old path between the check and the delete
    must not lose what it wrote."""

    def _writer_after_check(source_root, _checked_path, manifest):
        (source_root / "memory").mkdir(exist_ok=True)
        (source_root / "memory" / "written-later.json").write_text("keep", encoding="utf-8")
        return manifest

    source_root, response = _cleanup_with_snapshot_hook(tmp_path, monkeypatch, _writer_after_check)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "written-later.json").read_text(encoding="utf-8") == "keep"
    assert not (source_root / "memory" / "recent.json").exists()


@pytest.mark.unit
def test_storage_location_cleanup_reports_a_copy_it_could_not_put_back(tmp_path, monkeypatch):
    """The copy no longer matches and its name was taken meanwhile: both
    stay, the copy under its private name, and both are reported."""

    def _changed_and_name_taken(source_root, _checked_path, _manifest):
        (source_root / "memory").mkdir(exist_ok=True)
        (source_root / "memory" / "written-later.json").write_text("keep", encoding="utf-8")
        return {"kind": "changed"}

    source_root, response = _cleanup_with_snapshot_hook(tmp_path, monkeypatch, _changed_and_name_taken)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    private_copies = list(source_root.glob(".neko-cleanup-memory-*"))
    assert len(private_copies) == 1
    assert (private_copies[0] / "recent.json").is_file()
    assert (source_root / "memory" / "written-later.json").read_text(encoding="utf-8") == "keep"


def _cleanup_request(tmp_path, source_root):
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        return client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )


@pytest.mark.unit
def test_storage_location_cleanup_puts_back_an_entry_a_stopped_cleanup_left_renamed(tmp_path):
    """A v1 cleanup stopped between renaming memory and putting it back: the
    old copy is the only one of the old content and must come back as memory."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "m.json").write_text("old", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    (target_root / "memory" / "m.json").write_text("changed since", encoding="utf-8")
    (source_root / "memory").rename(source_root / ".neko-cleanup-memory-0123456789ab")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "m.json").read_text(encoding="utf-8") == "old"
    assert not list(source_root.glob(".neko-cleanup-*"))


@pytest.mark.unit
def test_storage_location_cleanup_finishes_an_entry_a_stopped_cleanup_left_renamed(tmp_path):
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "memory").rename(source_root / ".neko-cleanup-memory-0123456789ab")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 200, response.json()
    assert not source_root.exists()


@pytest.mark.unit
def test_storage_location_cleanup_reports_a_renamed_entry_whose_name_is_taken(tmp_path):
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    leftover = source_root / ".neko-cleanup-memory-0123456789ab"
    (source_root / "memory").rename(leftover)
    (source_root / "memory").mkdir()
    (source_root / "memory" / "newer.json").write_text("newer", encoding="utf-8")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (leftover / "recent.json").is_file()
    assert (source_root / "memory" / "newer.json").read_text(encoding="utf-8") == "newer"


@pytest.mark.unit
def test_storage_location_cleanup_leaves_links_where_they_are(tmp_path, monkeypatch):
    """A link is never renamed: putting it back could turn it into a hard
    link to whatever it points at."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    original_classify = storage_location_router_module.classify_entry_no_follow

    def _memory_is_a_link(path):
        if Path(path) == source_root / "memory":
            return None
        return original_classify(path)

    monkeypatch.setattr(storage_location_router_module, "classify_entry_no_follow", _memory_is_a_link)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").is_file()
    assert not list(source_root.glob(".neko-cleanup-*"))


@pytest.mark.unit
def test_storage_location_cleanup_keeps_reporting_entries_it_cannot_look_up(tmp_path, monkeypatch):
    """An entry whose lookup fails (ACL, missing execute bit) is not gone;
    reporting it as cleaned would end the cleanup with the data still there."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    blocked = source_root / "memory"
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path) == blocked:
            raise PermissionError(13, "access denied", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _lstat)
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        response = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
    monkeypatch.undo()

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (blocked / "recent.json").is_file()



@pytest.mark.unit
def test_storage_location_cleanup_reports_a_renamed_entry_it_cannot_put_back(tmp_path, monkeypatch):
    """Putting the entry back failed (a file in use): it is still reported,
    under its own name, so the cleanup does not end as if it were gone."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    leftover = source_root / ".neko-cleanup-memory-0123456789ab"
    (source_root / "memory").rename(leftover)

    def _in_use(_source, _target):
        raise PermissionError(32, "the file is being used by another process")

    monkeypatch.setattr(storage_location_router_module, "move_entry_without_overwrite", _in_use)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (leftover / "recent.json").is_file()


@pytest.mark.unit
def test_storage_location_cleanup_records_its_result_when_the_request_is_cancelled(tmp_path, monkeypatch):
    """The client disconnects while the cleanup worker runs: the worker still
    finishes, and what it did must be recorded, or the checkpoint keeps
    pointing at a retained root that is already gone."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)

    async def _worker_finishes_then_request_is_cancelled(job):
        result = await asyncio.to_thread(job)
        # Cancel after the destructive job, not the preliminary state read.
        if getattr(job, "func", None) is storage_location_router_module._build_completed_migration_notice:
            return result
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        storage_location_router_module, "_run_locked_storage_job", _worker_finishes_then_request_is_cancelled
    )
    reloaded_manager = _make_real_config_manager(tmp_path)
    try:
        with _build_client(reloaded_manager) as client:
            client.post(
                "/api/storage/location/retained-source/cleanup",
                json={"retained_root": str(source_root)},
            )
    except (asyncio.CancelledError, concurrent.futures.CancelledError):
        pass  # the cancellation surfaces through the test client's portal

    assert not source_root.exists()
    checkpoint = load_storage_migration(_make_real_config_manager(tmp_path))
    assert checkpoint["retained_source_mode"] == "cleaned"



@pytest.mark.unit
def test_storage_location_cleanup_keeps_the_copy_when_the_target_vanishes_meanwhile(tmp_path, monkeypatch):
    """The target went away while the retained copy was being compared: the
    retained copy is then the only one left and must stay."""
    import shutil

    def _target_removed_during_comparison(source_root, _checked_path, manifest):
        target_memory = source_root.parents[1] / "target-selected" / "N.E.K.O" / "memory"
        if target_memory.exists():
            shutil.rmtree(target_memory)
        return manifest

    source_root, response = _cleanup_with_snapshot_hook(tmp_path, monkeypatch, _target_removed_during_comparison)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").is_file()



@pytest.mark.unit
def test_storage_location_cleanup_keeps_the_copy_when_the_target_changes_kind_meanwhile(tmp_path, monkeypatch):
    """The target directory was replaced by a file while the retained copy
    was compared: that file is not the copy the evidence describes."""
    import shutil

    def _target_replaced_by_a_file(source_root, _checked_path, manifest):
        target_memory = source_root.parents[1] / "target-selected" / "N.E.K.O" / "memory"
        if target_memory.is_dir():
            shutil.rmtree(target_memory)
            target_memory.write_text("not the copy", encoding="utf-8")
        return manifest

    source_root, response = _cleanup_with_snapshot_hook(tmp_path, monkeypatch, _target_replaced_by_a_file)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").is_file()



@pytest.mark.unit
def test_storage_location_cleanup_restores_past_an_empty_reservation(tmp_path):
    """A restore stopped between reserving the name with an empty directory
    and moving the entry in: the entry must still come back."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    leftover = source_root / ".neko-cleanup-memory-0123456789ab"
    (source_root / "memory").rename(leftover)
    (leftover / "recent.json").write_text("changed since", encoding="utf-8")
    (source_root / "memory").mkdir()

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert (source_root / "memory" / "recent.json").read_text(encoding="utf-8") == "changed since"
    assert not list(source_root.glob(".neko-cleanup-*"))



@pytest.mark.unit
def test_storage_location_cleanup_stays_pending_when_the_retained_root_cannot_be_listed(tmp_path, monkeypatch):
    """Entered but not listed (execute without read): an entry may still hide
    under a private name, so the cleanup must not be recorded as done."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "memory").rename(source_root / ".neko-cleanup-memory-0123456789ab")
    original_iterdir = Path.iterdir

    def _iterdir(self):
        if self == source_root:
            raise PermissionError(13, "listing denied", str(self))
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)
    response = _cleanup_request(tmp_path, source_root)
    monkeypatch.undo()

    assert response.status_code == 409, response.json()
    # Reported as a flag the UI can word, not as an entry named by a pattern.
    assert response.json()["retained_root_unlistable"] is True
    assert ".neko-cleanup-*" not in response.json()["remaining_entries"]
    assert (source_root / ".neko-cleanup-memory-0123456789ab" / "recent.json").is_file()


@pytest.mark.unit
def test_storage_location_cleanup_whose_result_was_not_recorded_is_recorded_on_the_next_request(tmp_path, monkeypatch):
    """Everything was deleted, then the final checkpoint write failed (a full
    disk): the next request must finish the record instead of answering that
    there is nothing to clean, forever."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)

    def _disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage_location_router_module, "record_retained_cleanup_completed", _disk_full)
    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        first = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )
    monkeypatch.undo()
    assert first.status_code == 500
    assert not source_root.exists()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] != "cleaned"

    reloaded_manager = _make_real_config_manager(tmp_path)
    with _build_client(reloaded_manager) as client:
        second = client.post(
            "/api/storage/location/retained-source/cleanup",
            json={"retained_root": str(source_root)},
        )

    assert second.status_code == 200, second.json()
    assert second.json()["retained_root_kept"] is False
    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "cleaned"
    assert reloaded_manager.load_root_state().get("legacy_cleanup_pending") is False


@pytest.mark.unit
def test_storage_cleanup_whose_result_was_not_recorded_is_recorded_at_the_next_launch(tmp_path, monkeypatch):
    """The UI offers no cleanup for a retained root that is gone; the next
    launch records it instead."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)

    def _disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage_location_router_module, "record_retained_cleanup_completed", _disk_full)
    assert _cleanup_request(tmp_path, source_root).status_code == 500
    monkeypatch.undo()
    assert not source_root.exists()

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "cleaned"


@pytest.mark.unit
@pytest.mark.parametrize("retry", ["launch", "request"])
@pytest.mark.parametrize("old_cleanup", [False, True])
def test_cleanup_reconciles_missing_source_after_handover_and_cleanup_writes_fail(
    tmp_path, monkeypatch, retry, old_cleanup,
):
    from launcher_core import runtime as launcher
    from services import character_operation_journal as journals
    from utils.storage import migration

    manager = _make_real_config_manager(tmp_path)
    source = tmp_path / "previous" / "N.E.K.O"
    current = tmp_path / "current" / "N.E.K.O"
    (source / "config").mkdir(parents=True)
    (source / "config" / "characters.json").write_text("{}", encoding="utf-8")
    relative = Path(journals.BACKUP_ROOT_DIRNAME) / "neko-rename-character-legacy" / "YUI.png"
    (source / relative).parent.mkdir(parents=True)
    (source / relative).write_bytes(b"only copy")
    if not old_cleanup:
        _hide_directory_inode(monkeypatch, source)
    else:
        # Previously, removal could start with the stale source identity still recorded.
        monkeypatch.setattr(storage_location_router_module, "record_character_backup_handover", Mock())
    create_pending_storage_migration(manager, source_root=source, target_root=current, selection_source="recommended")
    result = run_pending_storage_migration(manager)
    assert result["completed"]
    reloaded = _make_real_config_manager(tmp_path)
    with patch.object(migration, "save_storage_migration", side_effect=OSError("disk full")):
        launcher._carry_character_operation_journals(reloaded, result)
    assert (current / relative).read_bytes() == b"only copy"
    assert load_storage_migration(reloaded)["character_backup_source_identity"]
    with patch.object(storage_location_router_module, "record_retained_cleanup_completed", side_effect=OSError("busy")):
        assert _cleanup_request(tmp_path, source).status_code == 500
    interrupted = load_storage_migration(reloaded)
    assert interrupted["retained_root_removal_started_at"]
    identity = interrupted["character_backup_source_identity"]
    if old_cleanup:
        assert not source.exists()
    else:
        # The rollback witness stays usable until the cleanup result is durable.
        assert (source / f".neko-character-source-{identity['witness']}").is_dir()
    disconnected = source.parent.rename(tmp_path / "disconnected")
    run_pending_storage_migration(reloaded)
    assert load_storage_migration(reloaded)["retained_source_mode"] != "cleaned"
    disconnected.rename(source.parent)
    if retry == "launch":
        run_pending_storage_migration(reloaded)
    else:
        assert _cleanup_request(tmp_path, source).status_code == 200
    assert load_storage_migration(reloaded)["retained_source_mode"] == "cleaned"
    assert not source.exists()
    create_pending_storage_migration(
        reloaded, source_root=current, target_root=tmp_path / "next" / "N.E.K.O", selection_source="recommended",
    )
    assert (current / relative).read_bytes() == b"only copy"


@pytest.mark.unit
def test_storage_cleanup_is_not_recorded_for_a_retained_root_gone_without_a_cleanup(tmp_path):
    """No cleanup ever started: a root that vanished while its parent stayed
    is what an unmounted disk below a mount point looks like."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    shutil.rmtree(source_root)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "manual_retention"


@pytest.mark.unit
def test_storage_location_cleanup_keeps_an_entry_the_live_config_points_into(tmp_path):
    """Pointed at the retained workshop after the migration, the live config
    still uses that copy; it stays."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "workshop" / "mods").mkdir(parents=True)
    (source_root / "workshop" / "mods" / "item.txt").write_text("mod", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    (target_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods")}), encoding="utf-8"
    )

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["workshop"]
    assert (source_root / "workshop" / "mods" / "item.txt").is_file()
    assert not (source_root / "config").exists()


@pytest.mark.unit
def test_anchor_cleanup_stays_available_while_the_anchor_cannot_be_listed(tmp_path, monkeypatch):
    """The last entry may be waiting under its private name; not being able
    to list the anchor right now is no proof that it is gone."""
    from utils import storage_migration as storage_migration_module

    anchor_root = tmp_path / "anchor" / "N.E.K.O"
    (anchor_root / ".neko-cleanup-memory-0123456789ab").mkdir(parents=True)
    current_root = tmp_path / "current" / "N.E.K.O"
    current_root.mkdir(parents=True)
    original_iterdir = Path.iterdir

    def _iterdir(self):
        if self == anchor_root:
            raise PermissionError(13, "listing denied", str(self))
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)

    assert storage_migration_module.is_retained_root_cleanup_available(
        anchor_root,
        current_root=current_root,
        anchor_root=anchor_root,
        target_root=current_root,
        allow_anchor_root=True,
    ) is True


@pytest.mark.unit
def test_storage_cleanup_is_not_recorded_for_a_retained_root_out_of_reach(tmp_path):
    """Its parent is gone too, as with an unplugged drive: the data may still
    be there."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    shutil.rmtree(source_root.parent)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "manual_retention"


@pytest.mark.unit
def test_storage_cleanup_is_not_recorded_while_an_entry_waits_under_a_private_name(tmp_path):
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    shutil.rmtree(source_root / "config")
    (source_root / "memory").rename(source_root / ".neko-cleanup-memory-0123456789ab")

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "manual_retention"


def _migrate_config_and_game_scores(tmp_path):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "state" / "game_scores").mkdir(parents=True)
    (source_root / "state" / "game_scores" / "badminton_scores.db").write_bytes(b"scores")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    return source_root, target_root


@pytest.mark.unit
def test_storage_location_cleanup_removes_retained_game_scores_and_their_empty_parent(tmp_path):
    source_root, target_root = _migrate_config_and_game_scores(tmp_path)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 200, response.json()
    # state held nothing else, so the old root goes entirely.
    assert not source_root.exists()
    assert (target_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"scores"


@pytest.mark.unit
def test_storage_location_cleanup_puts_back_game_scores_left_under_a_private_name(tmp_path):
    """A stopped cleanup left the scores under their private name, in the
    retained root itself, and removed the emptied state; they go back below a
    recreated state, and changed since, they are kept and reported."""
    source_root, _target_root = _migrate_config_and_game_scores(tmp_path)
    private = source_root / ".neko-cleanup-state+game_scores-0123456789ab"
    (source_root / "state" / "game_scores").rename(private)
    (source_root / "state").rmdir()
    (private / "badminton_scores.db").write_bytes(b"scores written since")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["state/game_scores"]
    assert (source_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"scores written since"
    assert not private.exists()


@pytest.mark.unit
def test_storage_cleanup_is_not_recorded_while_retained_game_scores_remain(tmp_path):
    source_root, _target_root = _migrate_config_and_game_scores(tmp_path)
    shutil.rmtree(source_root / "config")

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "manual_retention"


def _v1_migration_that_left_pngtuber_behind(tmp_path):
    """A completed v1 migration: config went over, pngtuber (unknown to v1)
    stayed in the old root."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    _downgrade_to_v1_checkpoint(config_manager)
    (source_root / "pngtuber" / "set").mkdir(parents=True)
    (source_root / "pngtuber" / "set" / "idle.png").write_bytes(b"png")
    return source_root, target_root


@pytest.mark.unit
def test_v1_migration_left_entries_are_copied_over_at_the_next_launch(tmp_path):
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert (target_root / "pngtuber" / "set" / "idle.png").read_bytes() == b"png"
    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" in checkpoint["copied_entries"]
    assert checkpoint["v1_catch_up_completed_at"]
    assert not list(target_root.glob(".smtx/*"))

    # With that evidence, cleanup can take the old root away entirely.
    response = _cleanup_request(tmp_path, source_root)
    assert response.status_code == 200, response.json()
    assert not source_root.exists()


@pytest.mark.unit
def test_v1_catch_up_leaves_retained_plugin_installations_in_place(tmp_path):
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    (source_root / "plugins.lock.json").write_text('{"entries":[]}', encoding="utf-8")
    scoped_lock = "plugins.0123456789abcdef.lock.json"
    (source_root / scoped_lock).write_text('{"entries":[]}', encoding="utf-8")

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert (target_root / "pngtuber" / "set" / "idle.png").is_file()
    assert not (target_root / plugin_file).exists()
    assert not (target_root / "plugins.lock.json").exists()
    response = _cleanup_request(tmp_path, source_root)
    assert response.status_code == 409, response.json()
    assert response.json()["error_code"] == "retained_source_cleanup_incomplete"
    assert scoped_lock in response.json()["remaining_entries"]
    assert source_plugin.is_file()
    assert (source_root / "plugins.lock.json").is_file()
    assert (source_root / scoped_lock).is_file()
    assert not (target_root / scoped_lock).exists()


@pytest.mark.unit
def test_v1_catch_up_leaves_an_entry_the_new_root_already_has(tmp_path):
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (target_root / "pngtuber").mkdir()
    (target_root / "pngtuber" / "own.png").write_bytes(b"made at the new root")

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert sorted(child.name for child in (target_root / "pngtuber").iterdir()) == ["own.png"]
    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" not in (checkpoint.get("copied_entries") or {})
    assert (source_root / "pngtuber" / "set" / "idle.png").is_file()
    # Not silently dropped: the storage page names it, and cleanup keeps it.
    assert checkpoint["v1_catch_up_skipped"] == ["pngtuber"]
    with _build_client(_make_real_config_manager(tmp_path)) as client:
        notice = client.get("/api/storage/location/status").json()["completion_notice"]
    assert notice["v1_catch_up_skipped"] == ["pngtuber"]
    response = _cleanup_request(tmp_path, source_root)
    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["pngtuber"]
    assert (source_root / "pngtuber" / "set" / "idle.png").is_file()


@pytest.mark.unit
def test_v1_catch_up_runs_only_once(tmp_path):
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)
    (source_root / "watch_together").mkdir()
    (source_root / "watch_together" / "later.json").write_text("{}", encoding="utf-8")

    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert not (target_root / "watch_together").exists()


@pytest.mark.unit
def test_v1_catch_up_leaves_a_v2_checkpoint_alone(tmp_path):
    """A v2 migration copied everything it knew; nothing to catch up."""
    source_root, target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "pngtuber").mkdir()
    (source_root / "pngtuber" / "idle.png").write_bytes(b"png")

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert not (target_root / "pngtuber").exists()


@pytest.mark.unit
def test_v1_cleanup_reports_a_caught_up_entry_changed_since(tmp_path):
    """Copied over with evidence, then the old copy changed: it stays, and is
    reported although v1 never knew the entry."""
    source_root, _target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    (source_root / "pngtuber" / "set" / "idle.png").write_bytes(b"changed in the old root")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["pngtuber"]


@pytest.mark.unit
def test_v1_catch_up_replaces_the_empty_directory_the_app_created(tmp_path):
    """Main creates pngtuber/ empty at every start; that scaffolding must not
    keep the user's data in the old root."""
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (target_root / "pngtuber" / "empty-subdir").mkdir(parents=True)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert (target_root / "pngtuber" / "set" / "idle.png").read_bytes() == b"png"
    assert not (target_root / "pngtuber" / "empty-subdir").exists()
    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" in checkpoint["copied_entries"]
    assert checkpoint["v1_catch_up_skipped"] == []
    assert not list(target_root.glob(".smtx/*"))


@pytest.mark.unit
def test_v1_catch_up_puts_the_empty_directory_back_when_publishing_fails(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (target_root / "pngtuber").mkdir()
    original_publish = storage_migration_module._publish_without_overwrite

    def _fail_publishing_the_copy(staged, target, **kwargs):
        if ".smtx" in Path(staged).parts and "stage" in Path(staged).parts:
            raise OSError(5, "simulated I/O error")
        return original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _fail_publishing_the_copy)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert (target_root / "pngtuber").is_dir()
    assert (source_root / "pngtuber" / "set" / "idle.png").is_file()


@pytest.mark.unit
def test_v1_catch_up_keeps_a_scaffold_written_to_while_the_old_data_was_copied(tmp_path, monkeypatch):
    """Empty when first looked at, then a file arrived during the copy: it is
    the new root's own data now, not scaffolding to throw away."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (target_root / "pngtuber").mkdir()
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_while_the_scaffold_fills(source_path, staged_path, **kwargs):
        result = original_copy(source_path, staged_path, **kwargs)
        (target_root / "pngtuber" / "arrived.png").write_bytes(b"new root data")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_while_the_scaffold_fills)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert sorted(child.name for child in (target_root / "pngtuber").iterdir()) == ["arrived.png"]
    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" not in (checkpoint.get("copied_entries") or {})
    assert checkpoint["v1_catch_up_skipped"] == ["pngtuber"]
    assert (source_root / "pngtuber" / "set" / "idle.png").is_file()


@pytest.mark.unit
def test_v1_catch_up_records_no_evidence_for_a_copy_written_as_it_went_live(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    _v1_migration_that_left_pngtuber_behind(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_written(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "pngtuber":
            (Path(target) / "set" / "idle.png").write_bytes(b"rewritten")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_written)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" not in (checkpoint.get("copied_entries") or {})
    # Named, so the old copy is not left behind unannounced.
    assert checkpoint["v1_catch_up_skipped"] == ["pngtuber"]


@pytest.mark.unit
def test_v1_catch_up_is_not_marked_done_while_an_entry_turned_up_meanwhile(tmp_path, monkeypatch):
    """watch_together appeared in the old root while pngtuber was copied: it
    is neither copied nor named yet, so the next launch must take it."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_while_another_turns_up(source_path, staged_path, **kwargs):
        result = original_copy(source_path, staged_path, **kwargs)
        (source_root / "watch_together").mkdir(exist_ok=True)
        (source_root / "watch_together" / "library.json").write_text("{}", encoding="utf-8")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_while_another_turns_up)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    monkeypatch.undo()

    checkpoint = load_storage_migration(_make_real_config_manager(tmp_path))
    assert not checkpoint.get("v1_catch_up_completed_at")
    assert (target_root / "pngtuber" / "set" / "idle.png").is_file()

    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert (target_root / "watch_together" / "library.json").is_file()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["v1_catch_up_completed_at"]


def _scaffold_filled_during_copy_then_name_retaken(tmp_path, monkeypatch, *, fail_beside_too):
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (target_root / "pngtuber").mkdir()
    original_copy = storage_migration_module._copy_and_verify_entry
    original_move = storage_migration_module._move_entry_keeping_mode
    original_publish = storage_migration_module._publish_without_overwrite

    def _copy_while_the_scaffold_fills(source_path, staged_path, **kwargs):
        result = original_copy(source_path, staged_path, **kwargs)
        (target_root / "pngtuber" / "arrived.png").write_bytes(b"new root data")
        return result

    def _move_then_name_retaken(source, destination):
        original_move(source, destination)
        if Path(source) == target_root / "pngtuber":
            (target_root / "pngtuber").mkdir()

    def _publish_refusing_beside(staged, target, **kwargs):
        if fail_beside_too and ".neko-kept-" in Path(target).name:
            raise OSError(13, "simulated permission error")
        return original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_while_the_scaffold_fills)
    monkeypatch.setattr(storage_migration_module, "_move_entry_keeping_mode", _move_then_name_retaken)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_refusing_beside)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)
    monkeypatch.undo()
    return reloaded_manager, target_root


@pytest.mark.unit
def test_v1_catch_up_keeps_arrived_data_beside_a_retaken_name(tmp_path, monkeypatch):
    """The filled scaffold cannot go back -- its name was taken again in the
    meantime -- so it is kept beside it rather than deleted with the trash."""
    reloaded_manager, target_root = _scaffold_filled_during_copy_then_name_retaken(
        tmp_path, monkeypatch, fail_beside_too=False
    )

    kept = list(target_root.glob("pngtuber.neko-kept-*"))
    assert len(kept) == 1 and (kept[0] / "arrived.png").read_bytes() == b"new root data"
    assert load_storage_migration(reloaded_manager)["v1_catch_up_skipped"] == ["pngtuber"]


@pytest.mark.unit
def test_v1_leftover_rescues_hobbies_without_enabling_catch_up(tmp_path, monkeypatch):
    """An interrupted newer catch-up left the new root's own file in the trash."""
    from utils import storage_migration as migration

    source, target = _v1_migration_that_left_pngtuber_behind(tmp_path)
    entry = "companion/hobbies"
    (source / entry).mkdir(parents=True)
    (source / entry / "old.sqlite3").write_bytes(b"retained")
    (target / entry).mkdir(parents=True)
    copy = migration._copy_and_verify_entry

    def fill_scaffold(source_path, staged_path, **kwargs):
        result = copy(source_path, staged_path, **kwargs)
        if source_path == source / entry:
            (target / entry / "new.sqlite3").write_bytes(b"arrived")
        return result

    # Simulate a writing release followed by the recovery-only release.
    for name in ("MIGRATED_RUNTIME_ENTRY_NAMES", "_V1_CATCH_UP_ENTRIES"):
        monkeypatch.setattr(migration, name, tuple(item for item in getattr(migration, name) if item != entry))
    with monkeypatch.context() as writer:
        for name in ("MIGRATED_RUNTIME_ENTRY_NAMES", "_V1_CATCH_UP_ENTRIES"):
            writer.setattr(migration, name, (*getattr(migration, name), entry))
        writer.setattr(migration, "_copy_and_verify_entry", fill_scaffold)
        writer.setattr(migration, "_rescue_from_trash", lambda trashed, destination: False)
        run_pending_storage_migration(_make_real_config_manager(tmp_path))

    kept, = target.glob(".smtx/*/trash/companion/hobbies/new.sqlite3")
    assert kept.read_bytes() == b"arrived"
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    assert (target / entry / "new.sqlite3").read_bytes() == b"arrived"
    assert (source / entry / "old.sqlite3").read_bytes() == b"retained"
    assert not (target / entry / "old.sqlite3").exists()
    assert not kept.exists()


@pytest.mark.unit
def test_v1_catch_up_keeps_its_transaction_when_arrived_data_has_nowhere_else_to_go(tmp_path, monkeypatch):
    reloaded_manager, target_root = _scaffold_filled_during_copy_then_name_retaken(
        tmp_path, monkeypatch, fail_beside_too=True
    )

    kept = list(target_root.glob(".smtx/*/trash/pngtuber/arrived.png"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"new root data"
    # Still recorded, so a later launch retries the rescue instead of losing
    # track of it; this time it can go beside the retaken name.
    assert load_storage_migration(reloaded_manager).get("txid")
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    rescued = list(target_root.glob("pngtuber.neko-kept-*"))
    assert len(rescued) == 1 and (rescued[0] / "arrived.png").read_bytes() == b"new root data"
    assert not list(target_root.glob(".smtx/*/trash"))


@pytest.mark.unit
def test_storage_location_cleanup_does_not_trust_a_target_reached_through_a_linked_parent(tmp_path):
    """target/state replaced by a link to somewhere that also has game_scores:
    the kind check would pass there, but that is not the migrated copy."""
    source_root, target_root = _migrate_config_and_game_scores(tmp_path)
    elsewhere = tmp_path / "elsewhere-state"
    shutil.copytree(target_root / "state", elsewhere)
    shutil.rmtree(target_root / "state")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(target_root / "state"))
    else:
        os.symlink(elsewhere, target_root / "state")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert "state/game_scores" in response.json()["remaining_entries"]
    assert (source_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"scores"


@pytest.mark.unit
def test_v1_catch_up_is_not_marked_done_while_an_old_entry_cannot_be_looked_up(tmp_path, monkeypatch):
    """The old root's entry cannot be looked up right now (no access): it may
    well be there, so the catch-up must try again on a later launch instead
    of being recorded as done without it."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path) == source_root / "pngtuber":
            raise PermissionError(13, "access denied", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module.os, "lstat", _lstat)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    monkeypatch.undo()

    assert not load_storage_migration(_make_real_config_manager(tmp_path)).get("v1_catch_up_completed_at")

    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert (target_root / "pngtuber" / "set" / "idle.png").read_bytes() == b"png"


@pytest.mark.unit
def test_storage_cleanup_left_incomplete_is_not_recorded_once_its_root_vanishes(tmp_path):
    """A cleanup that kept an entry never got to removing the root; the root
    vanishing later (an unmounted disk) is not that cleanup finishing."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "watch_together").mkdir()
    (source_root / "watch_together" / "unproved.json").write_text("{}", encoding="utf-8")
    assert _cleanup_request(tmp_path, source_root).status_code == 409
    shutil.rmtree(source_root)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] == "manual_retention"


@pytest.mark.unit
def test_v1_catch_up_names_an_entry_whose_old_copy_changed_after_it_was_copied(tmp_path, monkeypatch):
    """pngtuber was copied, then changed in the old root while watch_together
    was copied: the new root holds the older copy, so it is not proof."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (source_root / "watch_together").mkdir()
    (source_root / "watch_together" / "library.json").write_text("{}", encoding="utf-8")
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_while_the_earlier_source_changes(source_path, staged_path, **kwargs):
        result = original_copy(source_path, staged_path, **kwargs)
        if Path(source_path).name == "watch_together":
            (source_root / "pngtuber" / "set" / "idle.png").write_bytes(b"newer in the old root")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_while_the_earlier_source_changes)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" not in checkpoint["copied_entries"]
    assert "watch_together" in checkpoint["copied_entries"]
    assert checkpoint["v1_catch_up_skipped"] == ["pngtuber"]


@pytest.mark.unit
def test_storage_location_cleanup_rechecks_the_live_config_before_each_deletion(tmp_path, monkeypatch):
    """The live config was pointed at the retained workshop while an earlier
    entry was being compared; the workshop must not go with a stale scan."""
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "workshop" / "mods").mkdir(parents=True)
    (source_root / "workshop" / "mods" / "item.txt").write_text("mod", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    assert run_pending_storage_migration(config_manager)["completed"] is True
    original_snapshot = storage_location_router_module.snapshot_runtime_entry
    edited = []

    def _snapshot_while_the_config_is_edited(path):
        if not edited:
            edited.append(True)
            (target_root / "config" / "workshop_config.json").write_text(
                json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods")}), encoding="utf-8"
            )
        return original_snapshot(path)

    monkeypatch.setattr(storage_location_router_module, "snapshot_runtime_entry", _snapshot_while_the_config_is_edited)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert "workshop" in response.json()["remaining_entries"]
    assert (source_root / "workshop" / "mods" / "item.txt").is_file()


@pytest.mark.unit
def test_v1_cleanup_keeps_reporting_entries_the_catch_up_has_not_handled_yet(tmp_path):
    """The catch-up has not completed (it failed, or has not run yet): what v1
    did not know is still in the old root. Cleaning the v1 entries must not
    record the root as cleaned, which would end the catch-up for good."""
    source_root, _target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["pngtuber"]
    assert (source_root / "pngtuber" / "set" / "idle.png").is_file()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] != "cleaned"


@pytest.mark.unit
def test_v1_cleanup_after_a_failed_catch_up_leaves_it_to_finish_on_the_next_launch(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)

    def _copy_fails(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_fails)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    monkeypatch.undo()

    response = _cleanup_request(tmp_path, source_root)
    assert response.status_code == 409, response.json()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] != "cleaned"

    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert (target_root / "pngtuber" / "set" / "idle.png").read_bytes() == b"png"


@pytest.mark.unit
def test_v1_catch_up_names_an_entry_whose_new_copy_changed_while_others_were_copied(tmp_path, monkeypatch):
    """pngtuber went live and was checked; a sync client then edited it while
    watch_together was copied. Its recorded target manifest is stale."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (source_root / "watch_together").mkdir()
    (source_root / "watch_together" / "library.json").write_text("{}", encoding="utf-8")
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_while_the_earlier_target_changes(source_path, staged_path, **kwargs):
        result = original_copy(source_path, staged_path, **kwargs)
        if Path(source_path).name == "watch_together":
            (target_root / "pngtuber" / "set" / "idle.png").write_bytes(b"edited in the new root")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_while_the_earlier_target_changes)
    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    checkpoint = load_storage_migration(reloaded_manager)
    assert "pngtuber" not in checkpoint["copied_entries"]
    assert checkpoint["v1_catch_up_skipped"] == ["pngtuber"]


@pytest.mark.unit
def test_storage_location_cleanup_keeps_pending_when_an_entry_comes_back_while_finishing(tmp_path, monkeypatch):
    """Nothing migrated was left, then a sync client put memory back while the
    old logs were being removed: the root stays, and so must the cleanup."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "logs").mkdir()
    (source_root / "logs" / "old.log").write_text("old", encoding="utf-8")
    original_remove = storage_location_router_module.remove_runtime_entry

    def _remove_while_memory_comes_back(path):
        original_remove(path)
        if Path(path).name == "logs":
            (source_root / "memory").mkdir(exist_ok=True)
            (source_root / "memory" / "restored.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(storage_location_router_module, "remove_runtime_entry", _remove_while_memory_comes_back)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert response.json()["remaining_entries"] == ["memory"]
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] != "cleaned"


@pytest.mark.unit
def test_storage_location_cleanup_finishes_when_state_is_a_plain_file(tmp_path):
    """A file named state in the old root: state/game_scores cannot exist
    below it, so it is not left pending forever."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "state").write_text("not a directory", encoding="utf-8")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 200, response.json()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] == "cleaned"


@pytest.mark.unit
def test_an_entry_below_a_plain_file_counts_as_gone(tmp_path, monkeypatch):
    """POSIX reports ENOTDIR for a path through a plain file (Windows reports
    it as not found): either way the entry cannot exist."""
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path).name == "game_scores":
            raise NotADirectoryError(20, "Not a directory", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(storage_location_router_module.os, "lstat", _lstat)

    assert storage_location_router_module._entry_may_exist(tmp_path / "state" / "game_scores") is False


@pytest.mark.unit
def test_storage_cleanup_withdraws_the_removal_record_when_the_root_stays(tmp_path, monkeypatch):
    """memory came back while the old logs were removed; the root stays, and
    a later unmount must not make it pass for removed."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "logs").mkdir()
    (source_root / "logs" / "old.log").write_text("old", encoding="utf-8")
    original_remove = storage_location_router_module.remove_runtime_entry

    def _remove_while_memory_comes_back(path):
        original_remove(path)
        if Path(path).name == "logs":
            (source_root / "memory").mkdir(exist_ok=True)
            (source_root / "memory" / "restored.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(storage_location_router_module, "remove_runtime_entry", _remove_while_memory_comes_back)
    assert _cleanup_request(tmp_path, source_root).status_code == 409
    monkeypatch.undo()
    shutil.rmtree(source_root)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert load_storage_migration(reloaded_manager)["retained_source_mode"] != "cleaned"


@pytest.mark.unit
def test_storage_location_cleanup_keeps_everything_while_the_live_config_is_a_link(tmp_path):
    """Edits behind a linked config would not change its fingerprint, so what
    it might reference cannot be followed: nothing goes."""
    source_root, target_root = _migrate_config_and_memory(tmp_path)
    elsewhere = tmp_path / "config-elsewhere"
    shutil.copytree(target_root / "config", elsewhere)
    shutil.rmtree(target_root / "config")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(target_root / "config"))
    else:
        os.symlink(elsewhere, target_root / "config")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert (source_root / "memory" / "recent.json").is_file()


@pytest.mark.unit
def test_v1_catch_up_remembers_an_earlier_transaction_before_replacing_its_id(tmp_path, monkeypatch):
    """An earlier catch-up left user data in its transaction that could not be
    put back, and the catch-up runs again: that transaction must stay tracked."""
    from utils import storage_migration as storage_migration_module

    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    old_txid = "0123456789abcdef0123456789abcdef"
    payload = dict(load_storage_migration(_make_real_config_manager(tmp_path)))
    payload["txid"] = old_txid
    save_storage_migration(_make_real_config_manager(tmp_path), payload)
    trashed = storage_migration_module._transaction_path(target_root, old_txid) / "trash" / "watch_together"
    trashed.mkdir(parents=True)
    (trashed / "arrived.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(storage_migration_module, "_rescue_from_trash", lambda trashed, target: False)

    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    monkeypatch.undo()
    run_pending_storage_migration(_make_real_config_manager(tmp_path))

    assert (target_root / "watch_together" / "arrived.json").is_file()
    assert not storage_migration_module._transaction_path(target_root, old_txid).exists()


@pytest.mark.unit
def test_v1_cleanup_reports_an_entry_restored_after_the_catch_up(tmp_path):
    """The catch-up is done; then a sync client put watch_together back into
    the old root. It has no evidence, so it stays -- and must be reported."""
    source_root, _target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    assert load_storage_migration(_make_real_config_manager(tmp_path))["v1_catch_up_completed_at"]
    (source_root / "watch_together").mkdir()
    (source_root / "watch_together" / "library.json").write_text("{}", encoding="utf-8")

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert "watch_together" in response.json()["remaining_entries"]
    assert (source_root / "watch_together" / "library.json").is_file()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] != "cleaned"



@pytest.mark.unit
def test_v1_cleanup_removes_the_parent_a_caught_up_nested_entry_leaves(tmp_path):
    """The catch-up copied state/game_scores; once it is cleaned, the empty
    state directory must not keep the old root alive."""
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (source_root / "state" / "game_scores").mkdir(parents=True)
    (source_root / "state" / "game_scores" / "badminton_scores.db").write_bytes(b"scores")
    run_pending_storage_migration(_make_real_config_manager(tmp_path))
    assert (target_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"scores"

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 200, response.json()
    assert not source_root.exists()



@pytest.mark.unit
def test_storage_cleanup_leaves_the_root_while_entries_remain(tmp_path, monkeypatch):
    """pngtuber has no evidence and stays; a sync client removed it right after
    the scan. The root must not be removed under a result that says it stays
    -- the next cleanup finds it empty and records it cleaned."""
    source_root, _target_root = _migrate_config_and_memory(tmp_path)
    (source_root / "pngtuber").mkdir()
    (source_root / "pngtuber" / "idle.png").write_bytes(b"png")
    original_may_exist = storage_location_router_module._entry_may_exist

    def _may_exist_then_vanish(path):
        result = original_may_exist(path)
        if result and Path(path).name == "pngtuber":
            shutil.rmtree(path)
        return result

    monkeypatch.setattr(storage_location_router_module, "_entry_may_exist", _may_exist_then_vanish)
    first = _cleanup_request(tmp_path, source_root)
    monkeypatch.undo()

    assert first.status_code == 409, first.json()
    assert source_root.is_dir()
    second = _cleanup_request(tmp_path, source_root)
    assert second.status_code == 200, second.json()
    assert not source_root.exists()
    assert load_storage_migration(_make_real_config_manager(tmp_path))["retained_source_mode"] == "cleaned"


_LEDGER = "nekopower/ledger.db"
_LEDGER_LOG = "nekopower/ledger.db-wal"


def _v1_migration_that_left_a_ledger_behind(tmp_path):
    source_root, target_root = _v1_migration_that_left_pngtuber_behind(tmp_path)
    (source_root / "nekopower").mkdir()
    (source_root / _LEDGER).write_bytes(b"the old root's ledger")
    (source_root / _LEDGER_LOG).write_bytes(b"commits of the old root")
    return source_root, target_root


def _ledger_files(root) -> dict:
    return {name: (root / name).read_bytes() for name in (_LEDGER, _LEDGER_LOG) if (root / name).exists()}


@pytest.mark.unit
@pytest.mark.parametrize(
    "new_root",
    [
        # No ledger yet: half a pair, should the catch-up be stopped between the two, would be
        # taken for the new root's own ledger the next time, and the log never follow.
        {},
        # Its own ledger, closed down in order: the old root's log is not put next to it.
        {_LEDGER: b"made at the new root"},
        # A log without its ledger: the old root's ledger is not put next to it.
        {_LEDGER_LOG: b"commits of nobody knows what"},
    ],
)
def test_v1_catch_up_leaves_a_ledger_and_its_log_in_the_old_root(tmp_path, new_root):
    source_root, target_root = _v1_migration_that_left_a_ledger_behind(tmp_path)
    (source_root / "nekopower" / "permissions.json").write_text('{"browser": "always"}', encoding="utf-8")
    for name, content in new_root.items():
        (target_root / name).parent.mkdir(exist_ok=True)
        (target_root / name).write_bytes(content)

    reloaded_manager = _make_real_config_manager(tmp_path)
    run_pending_storage_migration(reloaded_manager)

    assert _ledger_files(target_root) == new_root
    copied = load_storage_migration(reloaded_manager).get("copied_entries") or {}
    assert not {_LEDGER, _LEDGER_LOG} & set(copied)
    # What stands on its own is caught up as before.
    assert (target_root / "nekopower" / "permissions.json").read_text(encoding="utf-8") == '{"browser": "always"}'
    assert (target_root / "pngtuber" / "set" / "idle.png").is_file()
    # The pair is still whole in the old root, and cleanup names it instead of taking it away.
    pair = {_LEDGER: b"the old root's ledger", _LEDGER_LOG: b"commits of the old root"}
    assert _ledger_files(source_root) == pair
    response = _cleanup_request(tmp_path, source_root)
    assert response.status_code == 409, response.json()
    assert {_LEDGER, _LEDGER_LOG} <= set(response.json()["remaining_entries"])
    assert _ledger_files(source_root) == pair


def _migrate_self_settings_ledger(tmp_path, *, include_wal: bool, include_shm: bool = False):
    config_manager = _make_real_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("original", encoding="utf-8")
    (source_root / "self_settings_ledger.db").write_bytes(b"self-ledger")
    if include_wal:
        (source_root / "self_settings_ledger.db-wal").write_bytes(b"self-wal")
    if include_shm:
        (source_root / "self_settings_ledger.db-shm").write_bytes(b"self-shm")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    result = run_pending_storage_migration(config_manager)
    assert result["completed"] is True, result
    return source_root, target_root


@pytest.mark.unit
def test_retained_cleanup_removes_self_settings_ledger_pair_and_shm_cleanly(tmp_path):
    """Cleaning a retained root removes -wal before .db and clears regenerable -shm in one pass."""
    source_root, _target_root = _migrate_self_settings_ledger(
        tmp_path, include_wal=True, include_shm=True
    )

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 200, response.json()
    assert not source_root.exists()


@pytest.mark.unit
@pytest.mark.parametrize("case", ["late_wal", "modified_wal", "mid_cleanup_wal"])
def test_retained_cleanup_keeps_ledger_when_nonempty_wal_remains_or_appears(
    tmp_path, monkeypatch, case
):
    """Cleanup must never delete a retained ledger while a non-empty companion WAL remains."""
    import main_routers.storage_location_router as router_module

    source_root, _target_root = _migrate_self_settings_ledger(
        tmp_path, include_wal=(case == "modified_wal")
    )
    if case == "late_wal":
        (source_root / "self_settings_ledger.db-wal").write_bytes(b"restored-after-migration")
    elif case == "modified_wal":
        (source_root / "self_settings_ledger.db-wal").write_bytes(b"new-uncheckpointed-commits")
    elif case == "mid_cleanup_wal":
        original_snapshot = router_module.snapshot_runtime_entry

        def _snapshot_then_wal_appears(path):
            snap = original_snapshot(path)
            if path.name.startswith(".neko-cleanup-self_settings_ledger.db-"):
                (source_root / "self_settings_ledger.db-wal").write_bytes(b"appeared-during-cleanup")
            return snap

        monkeypatch.setattr(router_module, "snapshot_runtime_entry", _snapshot_then_wal_appears)

    response = _cleanup_request(tmp_path, source_root)

    assert response.status_code == 409, response.json()
    assert not (source_root / "config").exists()
    assert (source_root / "self_settings_ledger.db").read_bytes() == b"self-ledger"
    assert (source_root / "self_settings_ledger.db-wal").stat().st_size > 0
    assert {"self_settings_ledger.db", "self_settings_ledger.db-wal"} <= set(
        response.json()["remaining_entries"]
    )
    assert not list(source_root.glob(".neko-cleanup-*"))


@pytest.mark.unit
def test_storage_status_retries_busy_root_read_in_worker(tmp_path, monkeypatch):
    manager = _make_real_config_manager(tmp_path)
    manager.save_root_state({**manager.load_root_state(), "mode": "deferred_init"})
    original_open = builtins.open
    reads = []

    def busy_once(path, *args, **kwargs):
        if path in (manager.root_state_path, str(manager.root_state_path)):
            reads.append(file_utils_module.running_on_event_loop())
            if len(reads) == 1:
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", busy_once)
    with _build_client(manager) as client:
        result = client.get("/api/storage/location/status")
    assert reads == [False, False]
    assert result.json()["blocking_reason"] == "recovery_required"
    assert result.json()["last_error_summary"] == ""


@pytest.mark.unit
@pytest.mark.parametrize("bad_state", [b"null", b"{truncated", None], ids=["non-object", "corrupt", "denied"])
def test_storage_bootstrap_blocks_unavailable_root_state_without_actions(tmp_path, monkeypatch, bad_state):
    source_root, _ = _migrate_config_and_memory(tmp_path)
    manager = _make_real_config_manager(tmp_path)
    before = manager.root_state_path.read_bytes()
    expected = "storage_state_invalid" if bad_state else "storage_state_unreadable"
    original_open = builtins.open

    def deny_state(path, *args, **kwargs):
        if path in (manager.root_state_path, str(manager.root_state_path)):
            raise PermissionError("private-state-path")
        return original_open(path, *args, **kwargs)

    if bad_state:
        manager.root_state_path.write_bytes(bad_state)
    else:
        monkeypatch.setattr(builtins, "open", deny_state)
    actions = []
    base = "/api/storage/location"
    with _build_client(
        manager, request_app_shutdown=lambda: actions.append("shutdown"),
        release_storage_startup_barrier=lambda **kwargs: actions.append("release"),
    ) as client:
        bootstrap = client.get(base + "/bootstrap")
        assert bootstrap.status_code == 200
        assert "private-state-path" not in bootstrap.text
        payload = bootstrap.json()
        assert payload["blocking_reason"] == "recovery_required"
        assert payload["error_code"] == expected
        assert payload["selection_required"] is False
        assert payload["legacy_cleanup_pending"] is False
        assert payload["last_known_good_root"] == ""
        assert storage_location_bootstrap_module.is_storage_startup_blocked(manager)

        status = client.get(base + "/status").json()
        assert status["ready"] is False
        assert status["error_code"] == expected
        assert status["completion_notice"]["completed"] is False
        assert client.get(base + "/diagnostics").json()["storage"]["last_error_summary"] == expected
        assert client.get(base + "/retained-source").json()["completed"] is False

        target = {"selected_root": str(tmp_path / "another" / "N.E.K.O"), "selection_source": "custom"}
        current = {"selected_root": str(manager.app_docs_dir), "selection_source": "current"}
        for endpoint, kwargs in (
            ("/exit", {"headers": {"X-Neko-Storage-Action": "exit"}}),
            ("/preflight", {"json": target}),
            ("/select", {"json": current}),
            ("/restart", {"json": target}),
            ("/retained-source/cleanup", {"json": {"retained_root": str(source_root)}}),
        ):
            result = client.post(base + endpoint, **kwargs)
            assert result.status_code == 409, (endpoint, result.text)
            assert result.json()["error_code"] == expected
        assert actions == []
        assert (source_root / "config" / "characters.json").read_text() == "original"
        assert manager.root_state_path.read_bytes() == (bad_state or before)

        monkeypatch.setattr(builtins, "open", original_open)
        manager.root_state_path.write_bytes(before)
        recovered = client.get(base + "/status").json()
        assert recovered["ready"] is True
        assert recovered["completion_notice"]["completed"] is True


@pytest.mark.unit
@pytest.mark.parametrize("reason", ["selection_required", "migration_pending", "runtime_initializing"])
@pytest.mark.parametrize("unreadable", [False, True], ids=["corrupt", "denied"])
def test_limited_storage_exit_when_root_state_becomes_unavailable(tmp_path, monkeypatch, reason, unreadable):
    from app import main_server

    manager = _make_real_config_manager(tmp_path)
    manager.save_root_state(manager.load_root_state())
    if reason == "migration_pending":
        create_pending_storage_migration(
            manager, source_root=manager.app_docs_dir, target_root=tmp_path / "chosen", selection_source="custom",
        )
    elif reason == "runtime_initializing":
        save_storage_policy(manager, selected_root=manager.app_docs_dir, selection_source="current")
    barrier = storage_location_bootstrap_module.get_storage_startup_blocking_reason(manager)
    assert (barrier or "runtime_initializing") == reason
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_enabled", True)
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_reason", reason)
    monkeypatch.setattr(main_server, "_runtime_startup_init_completed", False)

    shutdown = []
    client = _build_client(manager, request_app_shutdown=lambda: shutdown.append(True))
    client.app.middleware("http")(main_server.main_storage_limited_mode_guard)
    with client:
        if unreadable:
            def deny_read():
                raise PermissionError("root state unavailable")
            monkeypatch.setattr(manager, "load_root_state_with_raw", deny_read)
        else:
            manager.root_state_path.write_bytes(b"{")
        base = "/api/storage/location"
        assert client.post(base + "/exit").status_code == 403
        selection = client.post(base + "/select", json={
            "selected_root": str(manager.app_docs_dir), "selection_source": "current",
        })
        assert selection.status_code == 409
        assert not shutdown
        result = client.post(base + "/exit", headers={"X-Neko-Storage-Action": "exit"})
        if reason == "runtime_initializing":
            assert result.status_code == 409
            assert result.json()["error_code"] == selection.json()["error_code"]
            assert not shutdown
        else:
            assert result.status_code == 200, result.json()
            assert result.json()["result"] == "shutdown_initiated"
            assert shutdown == [True]


@pytest.mark.unit
@pytest.mark.parametrize("marker", ["storage_startup_blocked", "storage_recovery_pending"])
def test_exit_with_live_storage_barrier_needs_no_disk_blocking_reason(tmp_path, monkeypatch, marker):
    manager = _make_real_config_manager(tmp_path)
    shutdown = []
    client = _build_client(manager, request_app_shutdown=lambda: shutdown.append(True))

    @client.app.middleware("http")
    async def storage_barrier(request, call_next):
        setattr(request.state, marker, True)
        return await call_next(request)

    monkeypatch.setattr(
        storage_location_router_module, "build_storage_location_bootstrap_payload",
        lambda *args, **kwargs: {"error_code": "storage_state_unreadable"},
    )
    with client:
        result = client.post("/api/storage/location/exit", headers={"X-Neko-Storage-Action": "exit"})
        assert result.status_code == 200, result.json()
        assert shutdown == [True]


@pytest.mark.unit
@pytest.mark.parametrize("unreadable", [False, True], ids=["repaired", "denied"])
def test_failed_storage_release_stays_blocked_but_allows_confirmed_exit(tmp_path, monkeypatch, unreadable):
    from app import main_server
    from main_routers.system_router import status as system_status

    # The user has repaired the file, but must still confirm the current root.
    manager = _DummyConfigManager(tmp_path)
    save_storage_policy(manager, selected_root=manager.app_docs_dir, selection_source="current")
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_enabled", True)
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_reason", "recovery_required")
    monkeypatch.setattr(main_server, "_runtime_startup_init_completed", False)
    monkeypatch.setattr(main_server, "_request_memory_server_continue_startup", AsyncMock())
    monkeypatch.setattr(main_server, "_request_memory_server_block_startup", AsyncMock())
    monkeypatch.setattr(
        main_server, "_ensure_main_server_runtime_initialized", AsyncMock(side_effect=RuntimeError("init failed")),
    )

    shutdown = Mock()
    client = _build_client(
        manager, request_app_shutdown=shutdown,
        release_storage_startup_barrier=main_server.release_storage_startup_barrier,
    )
    client.app.middleware("http")(main_server.main_storage_limited_mode_guard)
    client.app.include_router(system_status.router)
    with client:
        base = "/api/storage/location"
        result = client.post(base + "/select", json={
            "selected_root": str(manager.app_docs_dir), "selection_source": "current",
        })
        assert result.status_code == 503
        assert result.json()["error_code"] == "startup_release_failed"
        blocked = client.get("/api/config/page_config")
        assert blocked.status_code == 409
        assert blocked.json()["blocking_reason"] == "runtime_initialization_failed"
        assert not storage_location_bootstrap_module.is_storage_startup_blocked(manager)
        if unreadable:
            monkeypatch.setattr(manager, "load_root_state_with_raw", Mock(side_effect=PermissionError))

        assert client.get("/api/system/status").json()["ready"] is False
        assert client.get(base + "/status").json()["ready"] is False
        assert client.post(base + "/exit").status_code == 403
        shutdown.assert_not_called()
        result = client.post(base + "/exit", headers={"X-Neko-Storage-Action": "exit"})
        assert result.status_code == 200, result.json()
        shutdown.assert_called_once_with()


@pytest.mark.unit
def test_readable_state_after_limited_boot_still_needs_runtime_release(tmp_path, monkeypatch):
    from app import main_server
    from main_routers.system_router import status as system_status

    manager = _make_real_config_manager(tmp_path)
    save_storage_policy(manager, selected_root=manager.app_docs_dir, selection_source="current")
    manager.save_root_state(manager.load_root_state())
    good_state = manager.root_state_path.read_bytes()
    manager.root_state_path.write_bytes(b"{")
    reason = storage_location_bootstrap_module.get_storage_startup_blocking_reason(manager)
    assert reason == "recovery_required"

    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_enabled", True)
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_reason", reason)
    monkeypatch.setattr(main_server, "_runtime_startup_init_completed", False)

    def release(**kwargs):
        main_server._disable_main_storage_limited_mode()

    shutdown = []
    client = _build_client(
        manager, request_app_shutdown=lambda: shutdown.append(True), release_storage_startup_barrier=release,
    )
    client.app.middleware("http")(main_server.main_storage_limited_mode_guard)
    client.app.include_router(system_status.router)
    with client:
        assert client.get("/api/system/status").json()["status"] == "migration_required"
        assert client.post("/api/storage/location/exit").status_code == 403
        assert not shutdown
        assert client.post("/api/storage/location/exit", headers={"X-Neko-Storage-Action": "exit"}).is_success
        assert shutdown == [True]
        manager.root_state_path.write_bytes(good_state)
        assert client.get("/api/system/status").json()["ready"] is False
        assert client.get("/api/storage/location/status").json()["ready"] is False
        bootstrap = client.get("/api/storage/location/bootstrap").json()
        assert bootstrap["recovery_required"] is True
        assert not bootstrap.get("error_code")
        result = client.post("/api/storage/location/select", json={
            "selected_root": str(manager.app_docs_dir), "selection_source": "current",
        })
        assert result.json()["result"] == "continue_current_session"
        assert client.get("/api/system/status").json()["ready"] is True
