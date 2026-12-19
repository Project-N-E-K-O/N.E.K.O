"""Portable Steam archives become searchable shards inside the import transaction."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from memory.archive_shards import (
    MIGRATION_SENTINEL_FILENAME,
    archive_read_paths,
    fact_archive_shard_paths,
    read_fact_archive_sync,
)
from memory.facts import FactStore
from memory.hybrid_recall import _aload_archive_facts
from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
from utils import cloudsave_runtime
from utils.cloudsave_runtime import staging
from utils.file_utils import atomic_write_json


pytestmark = pytest.mark.unit
NAME = "CloudArchive"
ROWS = [
    {"id": 1, "text": "first", "created_at": "2026-01-01T01:00:00"},
    {"id": "1", "text": "second", "created_at": "2026-02-01T01:00:00"},
]


def _fixture(tmp_path, *, kind="single", raw=None, mixed=False, old_archive=True):
    source = _make_config_manager(tmp_path / "src")
    target = _make_config_manager(tmp_path / "dst")
    for cm in (source, target):
        _write_runtime_state(cm, character_name=NAME)
    src = Path(source.memory_dir) / NAME
    dst = Path(target.memory_dir) / NAME
    if raw is None:
        atomic_write_json(src / "facts_archive.json", ROWS[:1] if mixed else ROWS)
    else:
        (src / "facts_archive.json").write_bytes(raw)
    if mixed:
        atomic_write_json(src / "fact_archive" / "2026-02-01_11111111.json", ROWS[1:])

    if kind == "full":
        cloudsave_runtime.export_local_cloudsave_snapshot(source)
    else:
        cloudsave_runtime.export_cloudsave_character_unit(source, NAME)
    shutil.copytree(source.cloudsave_dir, target.cloudsave_dir, dirs_exist_ok=True)

    if old_archive:
        atomic_write_json(
            dst / "facts_archive.json", [{"id": "flat", "text": "previous flat"}]
        )
        old_shard = dst / "fact_archive" / "2026-01-01_aaaaaaaa.json"
        atomic_write_json(old_shard, [{"id": "old", "text": "old shard"}])
        # The receipt covers the previous migration, not the later flat restore.
        atomic_write_json(
            old_shard.parent / MIGRATION_SENTINEL_FILENAME,
            {"source": "facts_archive.json", "source_sha256": hashlib.sha256(old_shard.read_bytes()).hexdigest()},
        )
    for folder in (
        "fact_cold",
        "reflection_archive",
        "persona_archive",
        "experience_cold",
    ):
        atomic_write_json(dst / folder / "2026-01-01_bbbbbbbb.json", [{"id": "cold"}])
    return target, dst


def _restore(cm, kind, **kwargs):
    if kind == "single":
        return cloudsave_runtime.import_cloudsave_character_unit(
            cm,
            NAME,
            overwrite=True,
            backup_before_overwrite=False,
            **kwargs,
        )
    return cloudsave_runtime.import_local_cloudsave_snapshot(cm, **kwargs)


def _files(root):
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _store(cm):
    fs = FactStore()
    fs._config_manager = cm
    return fs


@pytest.mark.parametrize("kind", ["single", "collection", "full"])
@pytest.mark.asyncio
async def test_cloudsave_mixed_archive_replaces_warm_recall_without_restart(
    tmp_path, kind
):
    cm, dst = _fixture(tmp_path, kind=kind, mixed=True)
    fs = _store(cm)
    assert {row["id"] for row in await _aload_archive_facts(fs, NAME)} == {
        "flat",
        "old",
    }
    before = _files(dst)
    cloud = _files(cm.cloudsave_dir)
    assert json.loads(cloud[Path("memory") / NAME / "facts_archive.json"]) == ROWS
    assert not any("fact_archive" in path.parts for path in cloud)

    _restore(cm, kind)
    assert not (dst / "facts_archive.json").exists()
    assert not (dst / "fact_archive" / MIGRATION_SENTINEL_FILENAME).exists()
    assert len(fact_archive_shard_paths(str(dst))) == 2
    assert read_fact_archive_sync(str(dst), strict=True) == ROWS
    assert await _aload_archive_facts(fs, NAME) == ROWS
    for relative, content in before.items():
        if len(relative.parts) > 1 and relative.parts[0] != "fact_archive":
            assert (dst / relative).read_bytes() == content
    assert _files(cm.cloudsave_dir) == cloud
    detail = cloudsave_runtime.build_cloudsave_character_detail(cm, NAME)
    assert detail["item"]["relation_state"] == "matched"


@pytest.mark.parametrize("kind", ["single", "full"])
@pytest.mark.parametrize("phase", ["stage", "apply"])
@pytest.mark.parametrize("fault", ["exception", "corrupt", "missing", "unexpected"])
def test_cloudsave_archive_write_failure_rolls_back_and_retries(
    tmp_path, monkeypatch, kind, phase, fault
):
    cm, dst = _fixture(tmp_path, kind=kind)
    before = _files(dst)
    original = cm.load_characters()
    original_apply = cloudsave_runtime._apply_runtime_file
    original_stage = staging._stage_bytes_file
    count = 0

    def fail_second_shard(path):
        nonlocal count
        if path.parent.name == "fact_archive":
            count += 1
            if count != 2:
                return
            if fault == "exception":
                raise OSError("injected shard failure")
            if fault == "corrupt":
                path.write_bytes(b"[]")
            elif fault == "missing":
                path.unlink()
            else:
                (path.parent / "2025-12-31_a1234567.json").write_bytes(b"[]")

    def stage(root, relative, payload):
        path = original_stage(root, relative, payload)
        fail_second_shard(path)
        return path

    def apply(source, target):
        original_apply(source, target)
        fail_second_shard(target)

    with monkeypatch.context() as patch:
        if phase == "stage":
            patch.setattr(staging, "_stage_bytes_file", stage)
            patch.setattr(
                cloudsave_runtime,
                "_apply_runtime_file",
                lambda *_: pytest.fail("early publish"),
            )
        else:
            patch.setattr(cloudsave_runtime, "_apply_runtime_file", apply)
        reason = (
            "injected shard failure"
            if fault == "exception"
            else "fact archive verification failed"
        )
        with pytest.raises(OSError, match=reason):
            _restore(cm, kind)
    assert count == 2
    assert _files(dst) == before
    assert cm.load_characters() == original
    _restore(cm, kind)
    assert read_fact_archive_sync(str(dst), strict=True) == ROWS
    assert not (dst / "facts_archive.json").exists()


@pytest.mark.parametrize("kind", ["single", "full"])
@pytest.mark.parametrize(
    "raw",
    [
        b"broken",
        b'[{"id":"a"}, 1]',
        b'[{"id":"a","id":"b"}]',
        b'[{"id":1},{"id":1,"x":2}]',
    ],
)
def test_cloudsave_invalid_archive_refuses_import_before_apply(
    tmp_path, monkeypatch, kind, raw
):
    cm, dst = _fixture(tmp_path, kind=kind, raw=raw)
    before = _files(dst)
    monkeypatch.setattr(
        cloudsave_runtime,
        "_apply_runtime_file",
        lambda *_: pytest.fail("early publish"),
    )
    with pytest.raises(ValueError):
        _restore(cm, kind)
    assert _files(dst) == before


@pytest.mark.parametrize("raw", [b"[]", json.dumps(ROWS[::-1]).encode()])
def test_cloudsave_legacy_flat_archive_keeps_order_and_fingerprint(tmp_path, raw):
    cm, dst = _fixture(tmp_path, raw=raw)
    # Simulate a previous writer whose JSON formatting predates canonical export.
    wire = cm.cloudsave_dir / "characters" / NAME / "memory" / "facts_archive.json"
    wire.write_bytes(raw)
    detail = _restore(cm, "single")["detail"]
    assert wire.read_bytes() == raw
    assert not (dst / "facts_archive.json").exists()
    assert fact_archive_shard_paths(str(dst))
    assert read_fact_archive_sync(str(dst), strict=True) == json.loads(raw)
    assert detail["item"]["relation_state"] == "matched"


@pytest.mark.parametrize(
    ("reload_ok", "old_archive"), [(True, True), (False, True), (False, False)]
)
@pytest.mark.asyncio
async def test_cloudsave_hot_reload_uses_new_shards_or_restores_previous_archive(
    tmp_path,
    monkeypatch,
    reload_ok,
    old_archive,
):
    from main_routers import cloudsave_router

    cm, dst = _fixture(tmp_path, old_archive=old_archive)
    reflection = dst / "reflections_archive.json"
    receipt = dst / "reflection_archive" / MIGRATION_SENTINEL_FILENAME
    atomic_write_json(receipt, {"source": reflection.name})
    wire = cm.cloudsave_dir / "characters" / NAME / "memory" / reflection.name
    atomic_write_json(wire, [{"id": "remote"}])
    before = _files(dst)
    fs = _store(cm)
    old_rows = await _aload_archive_facts(fs, NAME)
    seen = []

    async def reload_memory(**kwargs):
        seen.append(await _aload_archive_facts(fs, NAME))
        return reload_ok or len(seen) == 2

    monkeypatch.setattr(
        cloudsave_router, "get_initialize_character_data", lambda: AsyncMock()
    )
    monkeypatch.setattr(cloudsave_router, "notify_memory_server_reload", reload_memory)
    monkeypatch.setattr(cloudsave_router, "get_session_manager", lambda: {})
    result = _restore(cm, "single", retain_recent_locks=True)
    response = await cloudsave_router._complete_cloudsave_character_download(
        cm, NAME, result
    )
    if reload_ok:
        assert response is None
        assert seen == [ROWS]
        assert not receipt.exists()
        paths = archive_read_paths(str(receipt.parent), include_legacy_reflections=True)
        assert str(reflection) in paths
        assert len(paths) == 2
        return
    assert json.loads(response.body)["rolled_back"] is True
    assert seen == [ROWS, old_rows]
    assert (dst / "fact_archive").exists() == old_archive
    assert _files(dst) == before
    assert await _aload_archive_facts(fs, NAME) == old_rows


@pytest.mark.parametrize("kind", ["single", "full"])
def test_cloudsave_preserves_unresolved_local_archive_conflict(tmp_path, kind):
    cm, dst = _fixture(tmp_path, kind=kind)
    atomic_write_json(
        dst / "facts_archive.json", [{"id": "old", "text": "conflicting copy"}]
    )
    before = _files(dst)
    with pytest.raises(ValueError, match="conflicting archived fact"):
        _restore(cm, kind)
    assert _files(dst) == before


@pytest.mark.parametrize("with_shard", [True, False])
def test_cloudsave_export_ignores_committed_flat_left_after_unlink_failure(
    tmp_path, with_shard
):
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name=NAME)
    src = Path(cm.memory_dir) / NAME
    flat = src / "facts_archive.json"
    atomic_write_json(flat, ROWS)
    atomic_write_json(
        src / "fact_archive" / MIGRATION_SENTINEL_FILENAME,
        {
            "source": flat.name,
            "source_sha256": hashlib.sha256(flat.read_bytes()).hexdigest(),
        },
    )
    expected = ROWS[1:] if with_shard else []
    if with_shard:
        atomic_write_json(src / "fact_archive" / "2026-02-01_11111111.json", expected)
    cloudsave_runtime.export_local_cloudsave_snapshot(cm)
    for memory in (
        cm.cloudsave_dir / "memory" / NAME,
        cm.cloudsave_dir / "characters" / NAME / "memory",
    ):
        assert json.loads((memory / flat.name).read_bytes()) == expected
    assert json.loads(flat.read_bytes()) == ROWS


@pytest.mark.parametrize("old_archive", [True, False])
@pytest.mark.parametrize("kind", ["single", "single_with_directory", "full"])
@pytest.mark.asyncio
async def test_download_rollback_never_merges_a_locked_cloud_shard(
    tmp_path, monkeypatch, kind, old_archive,
):
    """Windows cannot detach a directory containing a non-delete-sharing reader."""
    from contextlib import ExitStack

    from main_routers import cloudsave_router
    from utils.cloudsave_runtime import operations

    cm, dst = _fixture(tmp_path, kind=kind, old_archive=old_archive)
    assert dst.is_relative_to(tmp_path)
    fs = _store(cm)
    before = _files(dst)
    old = await _aload_archive_facts(fs, NAME)
    archive = dst / "fact_archive"
    reloads = []
    downloaded = {}

    with ExitStack() as readers:
        def hold_download():
            downloaded.update(_files(archive))
            assert len(downloaded) == 2
            readers.enter_context((archive / sorted(downloaded)[-1]).open("rb"))

        if kind != "full":
            async def reload_memory(**kwargs):
                reloads.append(await _aload_archive_facts(fs, NAME))
                return len(reloads) == 2

            monkeypatch.setattr(cloudsave_router, "get_initialize_character_data", lambda: AsyncMock())
            monkeypatch.setattr(cloudsave_router, "notify_memory_server_reload", reload_memory)
            monkeypatch.setattr(cloudsave_router, "get_session_manager", lambda: {})
            result = cloudsave_runtime.import_cloudsave_character_unit(
                cm, NAME, overwrite=True, retain_recent_locks=True,
                backup_before_overwrite=kind == "single_with_directory",
            )
            backup = Path(result["backup_path"])
            hold_download()
            response = await cloudsave_router._complete_cloudsave_character_download(cm, NAME, result)
            body = json.loads(response.body)
            assert response.status_code == 500
            assert body["rolled_back"] is (os.name != "nt")
            if os.name == "nt":
                assert "WinError" in body["rollback_error"]
                assert str(backup / "_operation.json") in body["rollback_error"]
                assert reloads == [ROWS]
        else:
            def fail_after_publish(*names):
                hold_download()
                raise RuntimeError("synthetic failure after publishing")

            with monkeypatch.context() as failing:
                failing.setattr(operations, "revive_character_runtime_caches", fail_after_publish)
                if os.name == "nt":
                    with pytest.raises(OSError, match="_operation.json") as failure:
                        _restore(cm, kind)
                    assert isinstance(failure.value.__cause__, PermissionError)
                else:
                    with pytest.raises(RuntimeError, match="synthetic failure"):
                        _restore(cm, kind)
            backup, = cm.cloudsave_backups_dir.glob("import-*")

        if os.name == "nt":
            # A failed switch must not publish a partial mix of two archives.
            assert _files(archive) == downloaded
            assert (backup / "_operation.json").is_file()
            assert backup.is_relative_to(tmp_path)

    if os.name == "nt":
        # Retry the exact saved operation after the lock is gone.
        cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert _files(dst) == before
    assert await _aload_archive_facts(fs, NAME) == old
    assert read_fact_archive_sync(str(dst), strict=True) == old


def test_directory_rollback_keeps_download_intact_if_old_shard_publish_fails(tmp_path, monkeypatch):
    cm, dst = _fixture(tmp_path)
    before = _files(dst)
    result = _restore(cm, "single")
    downloaded = _files(dst)
    backup = Path(result["backup_path"])
    backup_files = _files(backup)
    rename = Path.rename

    def fail_publish(source, target):
        if target == dst / "fact_archive" and source.name == "fact_archive":
            raise PermissionError("synthetic publication failure")
        return rename(source, target)

    with monkeypatch.context() as failure:
        failure.setattr(Path, "rename", fail_publish)
        with pytest.raises(OSError, match="_operation.json"):
            cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert _files(dst) == downloaded
    assert _files(backup) == backup_files
    cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert _files(dst) == before


@pytest.mark.parametrize("kind", ["single", "full"])
def test_locked_local_archive_is_not_partially_deleted_on_import(tmp_path, kind):

    if os.name != "nt":
        pytest.skip("Windows open handles deny a directory rename")
    cm, dst = _fixture(tmp_path, kind=kind)
    archive = dst / "fact_archive"
    locked = archive / "2026-02-02_cccccccc.json"
    atomic_write_json(locked, [{"id": "last", "text": "older local row"}])
    before = _files(dst)
    original = cm.load_characters()
    with locked.open("rb"), pytest.raises(OSError):
        _restore(cm, kind)
    assert _files(dst) == before
    assert cm.load_characters() == original
    _restore(cm, kind)
    assert read_fact_archive_sync(str(dst), strict=True) == ROWS


def _two_archive_download(tmp_path, *, cloud_a):
    from copy import deepcopy
    from utils.config_manager import ensure_catgirl_character_id

    src, dst = (_make_config_manager(tmp_path / key) for key in ("src", "dst"))
    for manager in (src, dst):
        _write_runtime_state(manager, character_name="A")
        roster = manager.load_characters()
        second = deepcopy(next(iter(manager.get_default_characters()["猫娘"].values())))
        ensure_catgirl_character_id(second)
        roster["猫娘"]["Z"] = second
        manager.save_characters(roster, bypass_write_fence=True)
    for name in ("A", "Z"):
        folder = Path(dst.memory_dir) / name
        flat = folder / "facts_archive.json"
        shards = folder / "fact_archive"
        atomic_write_json(flat, [{"id": f"{name}-old-flat"}])
        atomic_write_json(shards / "2026-01-01_aaaaaaaa.json", [{"id": f"{name}-old-shard"}])
        atomic_write_json(shards / MIGRATION_SENTINEL_FILENAME, {
            "source": flat.name, "source_sha256": hashlib.sha256(b"previous import").hexdigest(),
        })
        if name == "Z" or cloud_a:
            atomic_write_json(Path(src.memory_dir) / name / flat.name, ROWS)
    cloudsave_runtime.export_local_cloudsave_snapshot(src)
    shutil.copytree(src.cloudsave_dir, dst.cloudsave_dir, dirs_exist_ok=True)
    return dst, Path(dst.memory_dir) / "A", Path(dst.memory_dir) / "Z"


@pytest.mark.skipif(os.name != "nt", reason="Windows open handles deny a directory rename")
@pytest.mark.parametrize("lock_new", [False, True])
def test_full_import_late_locked_removal_never_mixes_flat_and_download(tmp_path, monkeypatch, lock_new):
    from contextlib import ExitStack

    cm, a, z = _two_archive_download(tmp_path, cloud_a=False)
    before = (_files(a), _files(z))
    with ExitStack() as stack:
        stack.enter_context(next((a / "fact_archive").glob("*.json")).open("rb"))
        if lock_new:
            swap = staging._replace_fact_archive

            def hold_new_shard(target, *args, **kwargs):
                if target == a / "fact_archive":
                    stack.enter_context(next((z / "fact_archive").glob("*.json")).open("rb"))
                return swap(target, *args, **kwargs)

            monkeypatch.setattr(staging, "_replace_fact_archive", hold_new_shard)
        with pytest.raises(OSError) as failure:
            _restore(cm, "full")
        assert _files(a) == before[0]
        if lock_new:
            assert "_operation.json" in str(failure.value)
            assert not (z / "facts_archive.json").exists()
            assert read_fact_archive_sync(str(z), strict=True) == ROWS
        else:
            assert _files(z) == before[1]
    backup, = cm.cloudsave_backups_dir.glob("import-*")
    cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert (_files(a), _files(z)) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows open handles deny a directory rename")
@pytest.mark.parametrize("locked", ["A", "Z"])
def test_full_backup_restore_finishes_the_other_character_even_on_retry(tmp_path, locked):
    cm, a, z = _two_archive_download(tmp_path, cloud_a=True)
    before = {folder: _files(folder) for folder in (a, z)}
    _restore(cm, "full")
    backup, = cm.cloudsave_backups_dir.glob("import-*")
    busy, other = (a, z) if locked == "A" else (z, a)
    downloaded = _files(busy)
    with next((busy / "fact_archive").glob("*.json")).open("rb"):
        for _ in range(2):
            with pytest.raises(OSError, match="_operation.json"):
                cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
            assert _files(busy) == downloaded
            assert _files(other) == before[other]
            assert read_fact_archive_sync(str(busy), strict=True) == ROWS
    cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert {folder: _files(folder) for folder in (a, z)} == before


@pytest.mark.skipif(os.name != "nt", reason="Windows open handles deny deletion")
@pytest.mark.parametrize("kind", ["single", "full"])
@pytest.mark.parametrize("locked", ["facts.json", "facts_archive.json"])
def test_locked_file_keeps_settings_and_archives_unchanged_on_failed_download(tmp_path, kind, locked):
    cm, dst = _fixture(tmp_path, kind=kind)
    atomic_write_json(dst / "settings.json", {"mood": "LOCAL"})
    before = _files(dst)
    # Persist the synthetic client once; a missing state file would issue
    # a fresh client ID on each default load.
    cm.save_cloudsave_local_state(cm.load_cloudsave_local_state())
    state = cm.load_cloudsave_local_state()
    with (dst / locked).open("rb"), pytest.raises(OSError):
        _restore(cm, kind)
    assert _files(dst) == before
    assert cm.load_cloudsave_local_state() == state


@pytest.mark.parametrize("kind", ["single", "full"])
def test_prepublish_failure_does_not_attempt_rollback_or_offer_a_missing_backup(tmp_path, kind, monkeypatch):
    from utils.cloudsave_runtime import operations

    cm, dst = _fixture(tmp_path, kind=kind)
    before = _files(dst)

    def fail_metadata(*args, **kwargs):
        raise OSError("synthetic prepublish failure")

    monkeypatch.setattr(operations, "_write_operation_backup_metadata", fail_metadata)
    with next((dst / "fact_archive").glob("*.json")).open("rb"):
        with pytest.raises(OSError, match="synthetic prepublish failure"):
            _restore(cm, kind)
    assert not list(cm.cloudsave_backups_dir.rglob("_operation.json"))
    assert _files(dst) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows open handles deny deletion")
@pytest.mark.parametrize("kind", ["single", "full"])
def test_locked_active_facts_cannot_split_archived_facts_during_backup_restore(tmp_path, kind):
    cm, dst = _fixture(tmp_path, kind=kind)
    atomic_write_json(dst / "facts.json", [{"id": "local-only"}])
    before = _files(dst)
    old_rows = read_fact_archive_sync(str(dst), strict=True)
    result = _restore(cm, kind)
    if kind == "single":
        backup = Path(result["backup_path"])
    else:
        backup, = cm.cloudsave_backups_dir.glob("import-*")
    with (dst / "facts.json").open("rb"):
        with pytest.raises(OSError, match="_operation.json"):
            cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
        assert read_fact_archive_sync(str(dst), strict=True) == old_rows
    cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert _files(dst) == before


@pytest.mark.parametrize("kind", ["single", "full"])
def test_install_and_compensating_rename_failure_recover_all_old_shards(tmp_path, monkeypatch, kind):
    cm, dst = _fixture(tmp_path, kind=kind)
    before = _files(dst)
    rename = Path.rename
    denied = []

    def fail_twice(source, target):
        if target == dst / "fact_archive" and len(denied) < 2:
            denied.append(source)
            raise PermissionError("synthetic rename failure")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail_twice)
    with pytest.raises(PermissionError, match="synthetic rename failure"):
        _restore(cm, kind)
    assert len(denied) == 2
    assert _files(dst) == before
    assert not list(dst.glob(".fact-swap-*"))


def test_manual_restore_never_publishes_partial_compensation(tmp_path, monkeypatch):
    cm, dst = _fixture(tmp_path, kind="full")
    before = _files(dst)
    _restore(cm, "full")
    backup, = cm.cloudsave_backups_dir.glob("import-*")
    downloaded = _files(dst)
    archive = dst / "fact_archive"
    failures, copies, visible = [], [], []
    rename, copyfile = Path.rename, shutil.copyfile

    def deny_two_renames(source, target):
        if target == archive and len(failures) < 2:
            failures.append(source)
            raise PermissionError("synthetic rename failure")
        return rename(source, target)

    def fail_second_copy(source, target, **kwargs):
        if Path(source).parent.name == "displaced":
            copies.append(Path(source))
            if len(copies) == 2:
                visible.extend(fact_archive_shard_paths(str(dst)))
                raise OSError("synthetic backup copy failure")
        return copyfile(source, target, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(Path, "rename", deny_two_renames)
        failure.setattr(shutil, "copyfile", fail_second_copy)
        with pytest.raises(OSError, match="_operation.json"):
            cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert len(failures) == len(copies) == 2
    assert not visible
    assert _files(dst) == downloaded
    assert read_fact_archive_sync(str(dst), strict=True) == ROWS
    cloudsave_runtime.restore_cloudsave_operation_backup(cm, backup)
    assert _files(dst) == before
