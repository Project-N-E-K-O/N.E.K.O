"""Legacy archive migration must be safe even after a partial first attempt."""

import asyncio
import errno
import hashlib
import json
import os
import threading
import time
from collections import Counter
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from memory import archive_shards as shards
from memory.facts._shared import _fact_scoped_identity
from memory.scopes import MemorySubject
from utils.file_utils import atomic_write_json

from tests.support.loop_waits import WaitBudget


def _rows(folder):
    return [
        row
        for filename, _, _ in shards._list_shard_files(str(folder))
        for row in json.loads((folder / filename).read_text(encoding="utf-8"))
    ]


def _copies(rows):
    return Counter(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in rows)


@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("damage", ["empty", "changed", "multiplicity", "invalid", "duplicate_key"])
def test_staged_contents_must_match_the_plan_before_publication(tmp_path, monkeypatch, kind, damage):
    flat = tmp_path / f"{kind}s_archive.json"
    folder = tmp_path / f"{kind}_archive"
    row = {"text": "private-payload", "archived_at": "2025-01-01"}
    if kind == "fact":
        row["id"] = "first"
    other = {**row, "id": "second", "text": "different"}
    rows = [row, row, other]
    reused = {"id": "previous"}
    independent = {"id": "independent"}
    existing = []
    if kind == "fact":
        # Only the pending rows belong in staging. An identical existing
        # fact is reused, and an unrelated one must stay untouched.
        folder.mkdir()
        existing = [reused, independent]
        atomic_write_json(folder / "2024-12-01_aaaaaaaa.json", existing)
        rows.append(reused)
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    before = {p.name: p.read_bytes() for p in folder.glob("*")}
    read_bytes = shards.read_bytes_tolerating_replace
    staged_reads = []
    damaged = []

    def stage(path, data, **kwargs):
        atomic_write_json(path, data, **kwargs)
        if Path(path).name == shards.MIGRATION_SENTINEL_FILENAME:
            target, = Path(path).parent.glob("*.json")
            damaged.append(target)
            if damage == "invalid":
                target.write_bytes(b"{")
            elif damage == "duplicate_key":
                target.write_bytes(b'[{"text":"ignored",' + target.read_bytes().split(b"{", 1)[1])
            else:
                replacement = {
                    "empty": [],
                    "changed": [row, row, {**other, "text": "replaced"}],
                    "multiplicity": [row, other, other],
                }[damage]
                atomic_write_json(target, replacement)

    def read(path):
        if Path(path) in damaged:
            staged_reads.append(Path(path))
        return read_bytes(path)

    def migrate():
        if kind == "fact":
            return shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
        return shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder))

    log = Mock()
    monkeypatch.setattr(shards, "logger", log)
    with monkeypatch.context() as failed:
        failed.setattr(shards, "atomic_write_json", stage)
        failed.setattr(shards, "read_bytes_tolerating_replace", read)
        assert migrate() == (False, 0, 0)
    assert len(damaged) == 1 and staged_reads == damaged
    assert flat.read_bytes() == original
    assert {p.name: p.read_bytes() for p in folder.glob("*")} == before
    assert not list(tmp_path.glob(".archive-import-*"))
    log.warning.assert_called_once()
    assert flat.name in str(log.warning.call_args)
    assert "verify" in str(log.warning.call_args)

    assert migrate() == (True, len(rows), 1)
    assert (folder / shards.MIGRATION_SENTINEL_FILENAME).is_file()
    assert not flat.exists()
    assert migrate() == (False, 0, 0)
    assert _copies(_rows(folder)) == _copies([*rows, *([independent] if existing else [])])
    assert tmp_path.name not in str(log.mock_calls)
    assert row["text"] not in str(log.mock_calls)


def test_migration_logs_distinguish_mixed_archives_from_blocked_destinations(tmp_path, monkeypatch):
    flat = tmp_path / "reflections_archive.json"
    folder = tmp_path / "reflection_archive"
    log = Mock()
    monkeypatch.setattr(shards, "logger", log)

    def defer():
        assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (False, 0, 0)

    defer()
    assert not log.mock_calls
    atomic_write_json(flat, [{"text": "private-payload"}])
    folder.mkdir()
    for _ in range(2):
        defer()
    log.warning.assert_not_called()
    assert log.debug.call_count == 2
    assert flat.name in str(log.debug.call_args)
    assert "atomic import" in str(log.debug.call_args)

    folder.rmdir()
    folder.write_bytes(b"blocked")
    defer()
    log.warning.assert_called_once()
    assert flat.name in str(log.warning.call_args)
    assert tmp_path.name not in str(log.mock_calls)
    assert "private-payload" not in str(log.mock_calls)


def test_custom_archive_names_are_never_logged(tmp_path, monkeypatch):
    flat = tmp_path / "private-character.json"
    folder = tmp_path / "private-folder"
    log = Mock()
    monkeypatch.setattr(shards, "logger", log)
    flat.write_bytes(b"private-payload")
    assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (False, 0, 0)
    log.warning.assert_called_once()
    atomic_write_json(flat, [{"text": "private-payload"}])
    assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    log.info.assert_called_once()
    assert "private-" not in str(log.mock_calls)
    assert tmp_path.name not in str(log.mock_calls)


@pytest.mark.parametrize(("kind", "existing"), [("fact", False), ("reflection", False), ("fact", True)])
@pytest.mark.parametrize("stop", ["first_shard", "second_shard", "sentinel"])
def test_interrupted_migration_keeps_partial_writes_private(tmp_path, monkeypatch, kind, stop, existing):
    """Neither a second-day write nor the final sentinel is a safe restart boundary."""
    flat = tmp_path / f"{kind}s_archive.json"
    folder = tmp_path / f"{kind}_archive"
    sentinel = folder / shards.MIGRATION_SENTINEL_FILENAME
    same_day = "2026-01-01T12:00:00"
    entry = {"id": "x", "text": "copy", "archived_at": same_day}
    rows = [
        entry, entry,  # Equal rows in the source must retain their multiplicity.
        {**entry, **MemorySubject.group_chat("qq", "1").as_entry_fields()},
        {**entry, "id": 1},
        {**entry, "id": "1"},
        {"id": "later", "archived_at": "2026-01-02"},
    ]
    if not existing:
        rows.append({"text": "no id or date"})
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    extra = [{"id": "other", "text": "kept"}] if existing else []
    if existing:
        folder.mkdir()
        atomic_write_json(folder / "2025-01-01_aaaaaaaa.json", extra)
    monkeypatch.setattr(shards, "ARCHIVE_FILE_MAX_ENTRIES", 2)

    def migrate():
        if kind == "fact":
            return shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
        return shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder))

    writes = 0

    def interrupt(path, data, **kwargs):
        nonlocal writes
        writes += 1
        if (stop == "sentinel" and Path(path).name == sentinel.name) or writes == {"first_shard": 1, "second_shard": 2}.get(stop):
            raise OSError("simulated disk full")
        atomic_write_json(path, data, **kwargs)

    with monkeypatch.context() as fail:
        fail.setattr(shards, "atomic_write_json", interrupt)
        with pytest.raises(OSError, match="disk full"):
            migrate()

    assert flat.read_bytes() == original and not sentinel.exists()
    assert not list(tmp_path.glob(".archive-import-*"))
    assert _copies(_rows(folder)) == _copies(extra)
    expected = _copies([*rows, *extra])

    def visible():
        legacy = json.loads(flat.read_text(encoding="utf-8")) if flat.exists() else []
        return _copies([*legacy, *_rows(folder)])

    assert visible() == expected
    migrated, count, created = migrate()
    assert migrated and count == len(rows)
    assert created == len(list(folder.glob("*.json"))) - len(extra)
    assert visible() == expected
    assert not flat.exists() and sentinel.exists()
    assert migrate() == (False, 0, 0)
    assert visible() == expected


@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("existing", ["empty", "unrelated", "during_staging"])
def test_no_partial_publication_without_reader_deduplication(tmp_path, monkeypatch, kind, existing):
    """No series of links can atomically publish these two archive days."""
    flat = tmp_path / f"{kind}s_archive.json"
    folder = tmp_path / f"{kind}_archive"
    rows = [
        {"text": "first", "archived_at": "2025-01-01"},
        {"id": "second", "archived_at": "2025-01-02"},
    ]
    if kind == "reflection":
        # Even stable reflection IDs are not deduplicated in archive reads.
        rows[0]["id"] = "first"
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    if existing != "during_staging":
        folder.mkdir()
    if existing == "unrelated":
        atomic_write_json(folder / "2024-12-31_aaaaaaaa.json", [{"id": "keep"}])
    before = {p.name: p.read_bytes() for p in folder.glob("*")}

    def stage(path, data, **kwargs):
        atomic_write_json(path, data, **kwargs)
        if existing == "during_staging" and Path(path).name == shards.MIGRATION_SENTINEL_FILENAME:
            folder.mkdir()

    monkeypatch.setattr(shards, "atomic_write_json", stage)
    monkeypatch.setattr(shards.os, "link", lambda *_: pytest.fail("partial publication would duplicate rows"))
    for _ in range(2):
        if kind == "fact":
            assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
            visible = shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity)
            assert visible == [*rows, *_rows(folder)]
        else:
            assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (False, 0, 0)
        assert flat.read_bytes() == original
        assert folder.is_dir() and {p.name: p.read_bytes() for p in folder.iterdir()} == before
        assert not list(tmp_path.glob(".archive-import-*"))


@pytest.mark.parametrize("fields", [{}, {"id": ""}, {"id": []}, {"id": None}])
def test_preexisting_equal_rows_are_not_migration_receipts(tmp_path, fields):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    shard = folder / "2025-03-01_12345678.json"
    row = {"text": "independently archived row", **fields}
    atomic_write_json(flat, [row, row])
    atomic_write_json(shard, [row])
    original = flat.read_bytes(), shard.read_bytes()

    def read():
        return shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity)

    before = read()
    assert len(before) == 3
    for _ in range(2):
        assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
        assert read() == before
        assert list(folder.iterdir()) == [shard]
        assert (flat.read_bytes(), shard.read_bytes()) == original


@pytest.mark.parametrize("bad", [
    b"{", b"{}", b'[{"id":"x","id":"y"}]', b"\xff", b'[{"id": "valid"}, "unrecognized"]',
    b'[{"id":"x","score":NaN}]', br'[{"text":"\ud800"}]',
])
def test_unrepresentable_source_is_never_discarded(tmp_path, bad):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    flat.write_bytes(bad)
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
    assert flat.read_bytes() == bad
    assert not (tmp_path / shards.FACT_ARCHIVE_DIRNAME).exists()


def test_flat_retry_does_not_republish_an_older_copy_after_a_newer_tombstone(tmp_path):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    older = {"id": "x", "text": "old", "archived_at": "2026-06-01"}
    retired = {**older, "arbitration_archived_at": "2026-06-05"}
    atomic_write_json(flat, [older])
    # A shard sorts after the flat source, but a migration using the embedded
    # archive date would sort the older row after its retirement.
    target = folder / "2026-05-01_aaaaaaaa.json"
    atomic_write_json(target, [retired])

    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
    assert json.loads(flat.read_text(encoding="utf-8")) == [older]
    assert _rows(folder) == [retired]
    assert shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity) == [retired]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [b"{", b"{}", b'[{"id":"x","id":"y"}]', b"[null]"])
async def test_unreadable_shard_keeps_both_inputs_intact(tmp_path, bad):
    source = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    target = folder / "2026-01-01_aaaaaaaa.json"
    target.write_bytes(bad)
    atomic_write_json(source, [{"id": "x", "text": "a"}])
    original = source.read_bytes()
    assert await shards.amigrate_fact_archive_to_shards(str(tmp_path)) == (False, 0, 0)
    assert source.read_bytes() == original
    assert list(folder.iterdir()) == [target]
    assert target.read_bytes() == bad


def test_repeated_reflection_id_does_not_collapse_different_text(tmp_path):
    flat = tmp_path / "reflections_archive.json"
    folder = tmp_path / "reflection_archive"
    folder.mkdir()
    row = {"id": "r", "archived_at": "2026-01-01", "text": "one"}
    other = {**row, "text": "two"}
    atomic_write_json(flat, [row, other])
    atomic_write_json(folder / "2026-01-01_aaaaaaaa.json", [row])
    for _ in range(2):
        assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (False, 0, 0)
        assert json.loads(flat.read_text(encoding="utf-8")) == [row, other]
        assert _rows(folder) == [row]


def test_exact_scoped_fact_can_be_reused_after_an_old_partial_publication(tmp_path):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    target = folder / "2025-03-01_12345678.json"
    row = {"id": "x", "text": "copied"}
    other = {**row, **MemorySubject.group_chat("qq", "1").as_entry_fields()}
    atomic_write_json(flat, [row, other])
    atomic_write_json(target, [row])
    original = target.read_bytes()
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (True, 2, 1)
    assert target.read_bytes() == original
    assert _copies(_rows(folder)) == _copies([row, other])
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)


@pytest.mark.parametrize("during_publication", [False, True])
def test_replaced_legacy_source_is_never_removed(tmp_path, monkeypatch, during_publication):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    original = [{"id": "old"}]
    restored = [{"id": "restored"}]
    atomic_write_json(flat, original)
    rename = shards.os.rename

    def publish(source, target):
        rename(source, target)
        if Path(target) == folder:
            atomic_write_json(flat, restored)

    def stage(path, data, **kwargs):
        atomic_write_json(path, data, **kwargs)
        if Path(path).name == shards.MIGRATION_SENTINEL_FILENAME:
            atomic_write_json(flat, restored)

    if during_publication:
        monkeypatch.setattr(shards.os, "rename", publish)
    else:
        monkeypatch.setattr(shards, "atomic_write_json", stage)
    migrated, _, _ = shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
    assert not migrated
    assert not (folder / shards.MIGRATION_SENTINEL_FILENAME).exists()
    assert json.loads(flat.read_text(encoding="utf-8")) == restored
    assert _rows(folder) == (original if during_publication else [])


def test_existing_archive_never_overwrites_a_concurrent_shard(tmp_path, monkeypatch):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    target = folder / "2025-03-01_12345678.json"
    atomic_write_json(flat, [{"id": "x", "archived_at": "2025-03-01"}])
    atomic_write_json(target, [{"id": "keep"}])
    original = flat.read_bytes(), target.read_bytes()
    monkeypatch.setattr(shards, "_new_uuid8", lambda: "12345678")
    with pytest.raises(FileExistsError):
        shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
    assert list(folder.iterdir()) == [target]
    assert (flat.read_bytes(), target.read_bytes()) == original
    assert not list(tmp_path.glob(".archive-import-*"))


def _simulate_publish_error(monkeypatch, error_number, rename, *, os_name="posix"):
    from utils.storage import migration

    failure = OSError(error_number, "cannot publish staged file")

    def fail(source, target):
        raise failure

    # Keep pathlib and the rest of the process on the actual host platform.
    monkeypatch.setattr(shards, "os", SimpleNamespace(**(vars(shards.os) | {"name": os_name})))
    monkeypatch.setattr(shards, "publish_without_replacing", fail)
    monkeypatch.setattr(migration, "_rename_no_replace", rename)
    return failure


@pytest.mark.parametrize("collision", [None, "shard", "marker"])
def test_incremental_migration_without_links_never_replaces_a_newcomer(tmp_path, monkeypatch, collision):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    shard = folder / "2025-01-01_12345678.json"
    marker = folder / shards.MIGRATION_SENTINEL_FILENAME
    rows = [{"id": "x", "archived_at": "2025-01-01"}]
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    monkeypatch.setattr(shards, "_new_uuid8", lambda: "12345678")
    newcomer = {"shard": shard, "marker": marker}.get(collision)
    attempts = []

    def rename(source, target):
        assert isinstance(source, Path) and target == folder / source.name
        assert not target.exists()
        attempts.append(target)
        if target == newcomer:
            target.write_bytes(b"concurrent writer")
            raise FileExistsError(errno.EEXIST, "target appeared")
        source.rename(target)
        return True

    _simulate_publish_error(monkeypatch, errno.ENOTSUP, rename)
    if newcomer is None:
        assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (True, 1, 1)
        assert not flat.exists() and _rows(folder) == rows
        assert json.loads(marker.read_text(encoding="utf-8"))["entries"] == 1
    else:
        with pytest.raises(FileExistsError):
            shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
        assert flat.read_bytes() == original
        assert newcomer.read_bytes() == b"concurrent writer"
        if newcomer == marker:
            assert _rows(folder) == rows
        else:
            assert not marker.exists()
    assert attempts == ([shard] if newcomer == shard else [shard, marker])
    assert not list(tmp_path.glob(".archive-import-*"))


@pytest.mark.parametrize(("os_name", "error_number", "try_rename"), [
    ("posix", errno.EPERM, True),
    ("posix", errno.ENOSYS, True),
    ("posix", getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), True),
    ("posix", errno.EIO, False),
    ("posix", errno.ENOSPC, False),
    ("posix", errno.EEXIST, False),
    ("nt", errno.EPERM, False),
])
def test_no_safe_publication_preserves_source_and_original_error(
    tmp_path, monkeypatch, os_name, error_number, try_rename,
):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    atomic_write_json(flat, [{"id": "x"}])
    original = flat.read_bytes()
    attempts = []

    def unavailable(source, target):
        attempts.append(target)
        return False

    failure = _simulate_publish_error(monkeypatch, error_number, unavailable, os_name=os_name)
    with pytest.raises(OSError) as exc:
        shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
    assert exc.value is failure
    assert len(attempts) == int(try_rename)
    assert flat.read_bytes() == original
    assert not list(folder.iterdir())
    assert not list(tmp_path.glob(".archive-import-*"))


@pytest.mark.parametrize("failed_publish", [1, 2, 3])
def test_interrupted_publication_retries_scoped_facts_without_growth(tmp_path, monkeypatch, failed_publish):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    rows = [{"id": "a", "archived_at": "2025-01-01"}, {"id": "b", "archived_at": "2025-01-02"}]
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    publish_file = shards._publish_migration_file
    attempts = 0

    def fail(source, target):
        nonlocal attempts
        attempts += 1
        if attempts == failed_publish:
            raise OSError("publication failed")
        publish_file(source, target)

    with monkeypatch.context() as failed:
        failed.setattr(shards, "_publish_migration_file", fail)
        with pytest.raises(OSError, match="publication failed"):
            shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
    assert flat.read_bytes() == original
    assert not (folder / shards.MIGRATION_SENTINEL_FILENAME).exists()
    assert shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity) == rows
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (True, 2, 3 - failed_publish)
    assert _copies(_rows(folder)) == _copies(rows)
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
    assert _copies(_rows(folder)) == _copies(rows)


@pytest.mark.parametrize("change", ["remove_shard", "remove_directory", "replace_shard"])
def test_migration_rechecks_previous_copies_after_staging(tmp_path, monkeypatch, change):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    target = folder / "2025-03-01_12345678.json"
    row = {"id": "x", "text": "keep this row"}
    atomic_write_json(flat, [row])
    atomic_write_json(target, [row])
    original = flat.read_bytes()

    def staged(path, data, **kwargs):
        atomic_write_json(path, data, **kwargs)
        if Path(path).name == shards.MIGRATION_SENTINEL_FILENAME:
            if change == "remove_directory":
                folder.rename(tmp_path / "prior-directory")
            else:
                target.rename(tmp_path / "prior-shard.json")
                if change == "replace_shard":
                    atomic_write_json(target, [{"id": "independent"}])

    with monkeypatch.context() as before_publish:
        before_publish.setattr(shards, "atomic_write_json", staged)
        assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)

    assert flat.read_bytes() == original
    assert row in shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity)
    assert not (folder / shards.MIGRATION_SENTINEL_FILENAME).exists()
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (True, 1, 1)
    assert row in _rows(folder)
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)


@pytest.mark.parametrize("replaced_marker", [False, True])
def test_missing_copy_after_marker_publish_keeps_source_and_foreign_marker(tmp_path, monkeypatch, replaced_marker):
    flat = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    folder = tmp_path / shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir()
    target = folder / "2025-03-01_12345678.json"
    marker = folder / shards.MIGRATION_SENTINEL_FILENAME
    row = {"id": "x"}
    atomic_write_json(flat, [row])
    atomic_write_json(target, [row])
    original = flat.read_bytes()
    publish_file = shards._publish_migration_file

    def publish(source, destination):
        publish_file(source, destination)
        if Path(destination) == marker:
            target.rename(tmp_path / "prior-shard.json")
            if replaced_marker:
                marker.rename(tmp_path / "prior-marker")
                atomic_write_json(marker, {"source": "other"})

    with monkeypatch.context() as during_publish:
        during_publish.setattr(shards, "_publish_migration_file", publish)
        assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (False, 0, 0)
    assert flat.read_bytes() == original
    if replaced_marker:
        assert json.loads(marker.read_text(encoding="utf-8")) == {"source": "other"}
    else:
        assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("state", ["absent", "active_fence", "maintenance", "ready"])
async def test_startup_migration_respects_cloud_apply_before_file_lock(tmp_path, monkeypatch, kind, state):
    from memory import facts
    from memory.facts.forget_archive import ForgetArchiveMixin
    from memory.reflection import evidence_flow
    from utils import cloudsave_runtime

    flat = tmp_path / f"{kind}s_archive.json"
    folder = tmp_path / f"{kind}_archive"
    config = object()
    trace = []
    main_thread = threading.get_ident()
    manager = SimpleNamespace(_config_manager=config)
    if state != "absent":
        atomic_write_json(flat, [{"id": "x"}])

    @contextmanager
    def transaction(cm, *, operation, target):
        assert cm is config
        assert operation == "archive"
        assert target == f"memory/Character/{flat.name}"
        assert threading.get_ident() != main_thread
        trace.append("guard")
        if state == "maintenance":
            raise cloudsave_runtime.MaintenanceModeError("maintenance", operation=operation, target=target)
        yield
        assert not flat.exists()
        trace.append("committed")

    class FileLock:
        def acquire(self, *, blocking):
            assert trace == ["guard"] and not blocking
            trace.append("file_lock")
            return True

        def release(self):
            trace.append("unlock")

    def preflight(cm, *, operation, target):
        assert cm is config and threading.get_ident() != main_thread
        if state == "active_fence":
            trace.append("already_blocked")
            raise cloudsave_runtime.MaintenanceModeError("maintenance", operation=operation, target=target)

    monkeypatch.setattr(cloudsave_runtime, "cloudsave_writable_transaction", transaction)
    monkeypatch.setattr(facts, "assert_cloudsave_writable", preflight)
    monkeypatch.setattr(evidence_flow, "assert_cloudsave_writable", preflight)
    if kind == "fact":
        manager._get_lock = lambda _: FileLock()
        manager._get_persist_alock = lambda _: asyncio.Lock()
        manager._character_dir = lambda _: str(tmp_path)
        manager._facts_archive_path = lambda _: str(flat)
        migrate = ForgetArchiveMixin.aone_shot_archive_migration
    else:
        manager._reflections_legacy_archive_path = lambda _: str(flat)
        manager._reflections_archive_dir = lambda _: str(folder)
        migrate = evidence_flow.EvidenceFlowMixin.aone_shot_archive_migration

    assert await migrate(manager, "Character") is (state == "ready")
    if state == "absent":
        assert trace == []
        assert not folder.exists()
    elif state in {"maintenance", "active_fence"}:
        assert trace == (["guard"] if state == "maintenance" else ["already_blocked"])
        assert flat.exists() and not folder.exists()
    else:
        middle = ["file_lock", "unlock"] if kind == "fact" else []
        assert trace == ["guard", *middle, "committed"]
        assert _rows(folder) == [{"id": "x"}]


@pytest.mark.asyncio
async def test_fact_migration_defers_instead_of_waiting_for_legacy_cleanup(tmp_path, monkeypatch):
    from memory import facts
    from memory.facts.forget_archive import ForgetArchiveMixin
    from utils import cloudsave_runtime

    source = tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME
    atomic_write_json(source, [{"id": "x"}])
    original = source.read_bytes()
    attempts = []

    class Busy:
        def acquire(self, *, blocking):
            attempts.append(blocking)
            return False

    manager = SimpleNamespace(
        _config_manager=object(), _get_lock=lambda _: Busy(),
        _get_persist_alock=lambda _: asyncio.Lock(), _facts_archive_path=lambda _: str(source),
    )
    monkeypatch.setattr(facts, "assert_cloudsave_writable", lambda *args, **kwargs: None)
    monkeypatch.setattr(cloudsave_runtime, "cloudsave_writable_transaction", lambda *args, **kwargs: nullcontext())
    assert not await ForgetArchiveMixin.aone_shot_archive_migration(manager, "Character")
    assert attempts == [False]
    assert source.read_bytes() == original and not (tmp_path / shards.FACT_ARCHIVE_DIRNAME).exists()


@pytest.mark.parametrize("kind", ["fact", "reflection"])
def test_receipt_hides_only_an_identical_unremoved_source(tmp_path, monkeypatch, kind):
    folder = tmp_path / f"{kind}_archive"
    flat = tmp_path / f"{kind}s_archive.json"
    original = {"id": "same", "text": "original"}
    atomic_write_json(flat, [original])
    real_remove = shards.os.remove

    def locked(path, *args, **kwargs):
        if Path(path) == flat:
            raise PermissionError("retained source")
        return real_remove(path, *args, **kwargs)

    def paths():
        if kind == "fact":
            return shards.fact_archive_file_paths(str(tmp_path))
        return shards.archive_read_paths(str(folder), include_legacy_reflections=True)

    with monkeypatch.context() as publishing:
        publishing.setattr(shards.os, "remove", locked)
        assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    assert flat.exists()
    with monkeypatch.context() as after_commit:
        def no_second_read(*args):
            pytest.fail("a committed legacy source must not be read again")

        after_commit.setattr("utils.archive_layout.read_bytes_tolerating_replace", no_second_read)
        assert len(paths()) == 1 and str(flat) not in paths()
    atomic_write_json(flat, [{"id": "other", "text": "restored from older client"}])
    assert len(paths()) == 2 and str(flat) in paths()


@pytest.mark.parametrize("kind", ["fact", "reflection"])
def test_restored_archive_is_visible_after_an_equal_size_write_preserving_mtime(tmp_path, kind):
    from utils import archive_layout as layout

    folder = tmp_path / f"{kind}_archive"
    flat = tmp_path / f"{kind}s_archive.json"
    original = b'[{"id":"x"}]'
    flat.write_bytes(original)
    stat = flat.stat()
    receipt = {
        "source": flat.name,
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "source_stamp": layout.archive_source_stamp(flat),
    }
    atomic_write_json(folder / layout.MIGRATION_SENTINEL_FILENAME, receipt)
    assert not layout.pending_flat_archive(flat, folder)

    # Timestamp resolution depends on the host filesystem. Allow a fresh
    # tick while keeping the file, size and original modification time.
    budget = WaitBudget(2)
    while True:
        flat.write_bytes(b'[{"id":"y"}]')
        os.utime(flat, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        if layout.pending_flat_archive(flat, folder) or budget.spent():
            break
        time.sleep(0.01)
    assert layout.pending_flat_archive(flat, folder)


def test_replacement_plan_respects_scopes_order_limits_and_existing_names(monkeypatch):
    from utils import archive_layout

    monkeypatch.setattr(archive_layout, "ARCHIVE_FILE_MAX_ENTRIES", 2)
    entries = [{"id": str(i), "created_at": f"2025-01-0{5-i}"} for i in range(5)]
    entries.append({"id": "0", "subject_kind": "group", "subject_id": "group:1", "scope": "shared"})
    planned = archive_layout.plan_fact_archive_shards(entries, identity_fn=_fact_scoped_identity)
    assert [len(chunk) for chunk in planned.values()] == [2, 2, 2]
    assert [row for name in sorted(planned) for row in planned[name]] == entries
    assert all(shards.is_fact_archive_relative(path) for path in planned)
    ordered = entries[:5][::-1]
    dates = archive_layout.plan_fact_archive_shards(ordered, identity_fn=_fact_scoped_identity)
    assert [Path(name).name[:10] for name in dates] == [row["created_at"] for row in ordered]
    suffixes = iter(["12345678", "87654321"])
    monkeypatch.setattr(archive_layout, "uuid4", lambda: SimpleNamespace(hex=next(suffixes)))
    rerolled = archive_layout.plan_fact_archive_shards(
        ordered[:1], identity_fn=_fact_scoped_identity, occupied={"fact_archive/2025-01-01_12345678.json"},
    )
    assert list(rerolled) == ["fact_archive/2025-01-01_87654321.json"]
    with pytest.raises(ValueError, match="conflicting"):
        archive_layout.plan_fact_archive_shards([*entries, {"id": "0"}], identity_fn=_fact_scoped_identity)
    with pytest.raises(ValueError, match="duplicate"):
        archive_layout.parse_archive_rows(b'[{"id": "1", "id": "2"}]')


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["descending", "undated", "current"])
async def test_restored_history_never_joins_the_daily_append_scan(tmp_path, monkeypatch, layout):
    from datetime import datetime, timedelta
    from memory.hybrid_recall import _aload_archive_facts
    from utils.archive_layout import plan_fact_archive_shards

    now = datetime.now()
    days = [(now.date() - timedelta(days=n)).isoformat() for n in (2, 3)]
    rows = [{"id": str(i), "text": "x" * 320} for i in range(20_000)]
    if layout == "descending":
        for index, row in enumerate(rows):
            row["created_at"] = days[index // 10_000]
    elif layout == "current":
        for row in rows:
            row["archived_at"] = now.isoformat()

    files = plan_fact_archive_shards(rows, identity_fn=_fact_scoped_identity)
    for name, chunk in files.items():
        atomic_write_json(tmp_path / name, chunk)
    assert shards.read_fact_archive_sync(str(tmp_path), strict=True) == rows

    # Measure real work, not wall-clock time on the CI machine.
    read = shards.read_json_tolerating_replace
    scanned = []

    def count(path):
        batch = read(path)
        scanned.append(len(batch))
        return batch

    with monkeypatch.context() as tracking:
        tracking.setattr(shards, "read_json_tolerating_replace", count)
        for fid, text in [("0", "updated"), ("new", "new"), ("0", "retried")]:
            shards.append_fact_archive_sync(
                str(tmp_path), [{"id": fid, "text": text}], today=now, identity_fn=_fact_scoped_identity,
            )
    assert scanned == [1, 2]
    expected = [{"id": "0", "text": "retried"}, *rows[1:], {"id": "new", "text": "new"}]
    assert shards.read_fact_archive_sync(str(tmp_path), strict=True, identity_fn=_fact_scoped_identity) == expected
    store = SimpleNamespace(_facts_archive_path=lambda _: str(tmp_path / "facts_archive.json"))
    recalled = await _aload_archive_facts(store, "Restored")
    assert len(recalled) == len(expected)
    assert {row["id"]: row["text"] for row in recalled if row["id"] in {"0", "new"}} == {
        "0": "retried", "new": "new",
    }


def test_startup_conversion_keeps_order_and_does_not_fill_the_open_day(tmp_path, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(shards, "ARCHIVE_FILE_MAX_ENTRIES", 2)
    suffixes = iter(["bbbbbbbb", "cccccccc", "aaaaaaaa"])
    monkeypatch.setattr(shards, "_new_uuid8", lambda: next(suffixes))
    rows = [{"id": str(i)} for i in range(5)]
    atomic_write_json(tmp_path / shards.FACT_ARCHIVE_LEGACY_FILENAME, rows)
    assert shards.migrate_fact_archive_to_shards_sync(str(tmp_path)) == (True, 5, 3)
    assert shards.read_fact_archive_sync(str(tmp_path), strict=True) == rows
    assert all(Path(path).name[:10] < datetime.now().date().isoformat()
               for path in shards.fact_archive_shard_paths(str(tmp_path)))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fact", "reflection"])
async def test_browser_snapshot_only_copies_uncommitted_legacy_rows(tmp_path, monkeypatch, kind):
    """A compressed snapshot rewrites whitespace. It must omit an already retired source."""
    from memory.analytics.snapshots import arestore_snapshot, create_snapshot_sync

    name = "Synthetic"
    directory = tmp_path / name
    directory.mkdir()
    flat = directory / f"{kind}s_archive.json"
    folder = directory / f"{kind}_archive"
    flat.write_bytes(b'[{"id":"retired","text":"never reappear","entity":"master"}]')
    real_remove = shards.os.remove

    def locked(path, *args, **kwargs):
        if Path(path) == flat:
            raise PermissionError("retained archive")
        return real_remove(path, *args, **kwargs)

    with monkeypatch.context() as publishing:
        publishing.setattr(shards.os, "remove", locked)
        assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    shard, = folder.glob("*.json")
    retained = [{"id": "retained", "text": "current", "entity": "master"}]
    atomic_write_json(shard, retained)
    snapshot = create_snapshot_sync(name, memory_dir=tmp_path)
    atomic_write_json(shard, [])
    await arestore_snapshot(name, snapshot["snapshot_id"], memory_dir=tmp_path)
    assert _rows(folder) == retained
    assert not shards.pending_flat_archive(flat, folder)
    assert flat.name not in snapshot['files']

    # A different, pending import must remain eligible for backup.
    atomic_write_json(flat, [{"id": "arrived", "text": "new", "entity": "master"}])
    pending = create_snapshot_sync(name, memory_dir=tmp_path)
    assert flat.name in pending["files"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fact", "reflection"])
async def test_restoring_a_pre_migration_snapshot_makes_the_original_archive_visible(tmp_path, kind):
    from memory.analytics.snapshots import arestore_snapshot, create_snapshot_sync

    name = "Synthetic"
    directory = tmp_path / name
    directory.mkdir()
    flat = directory / f"{kind}s_archive.json"
    folder = directory / f"{kind}_archive"
    rows = [{"id": "original", "text": "restored", "entity": "master"}]
    flat.write_bytes(json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8"))
    old = create_snapshot_sync(name, memory_dir=tmp_path)
    assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    await arestore_snapshot(name, old["snapshot_id"], memory_dir=tmp_path)
    if kind == "fact":
        assert shards.read_fact_archive_sync(str(directory), strict=True) == rows
    else:
        from memory.cold_store import read_full

        assert read_full(str(directory), kind="reflection") == rows


@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_browser_restore_receipt_rollback_and_interrupted_replay(tmp_path, monkeypatch, kind, interrupted):
    from memory.analytics import snapshots

    name = "Synthetic"
    directory = tmp_path / name
    directory.mkdir()
    flat = directory / f"{kind}s_archive.json"
    folder = directory / f"{kind}_archive"
    marker = folder / shards.MIGRATION_SENTINEL_FILENAME
    flat.write_bytes(b'[{"id":"prior","text":"prior","entity":"master"}]')
    snapshot = snapshots.create_snapshot_sync(name, memory_dir=tmp_path)
    assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    shard, = folder.glob("*.json")
    shard.write_bytes(b'[\n{"id":"current","text":"unmodified","entity":"master"}\n]')
    before = marker.read_bytes(), shard.read_bytes()
    real_remove = shards.os.remove
    event = {}

    class PowerLoss(BaseException):
        pass

    def interrupt(path, *args, **kwargs):
        if Path(path) == marker:
            if interrupted:
                raise PowerLoss()
            raise PermissionError("synthetic busy marker")
        return real_remove(path, *args, **kwargs)

    def record(owner, _kind, payload, *, sync_load_view, sync_save_view, **_kwargs):
        plan = sync_load_view(owner)
        event.update(payload)
        sync_save_view(owner, plan)

    journal = SimpleNamespace(read_sentinel=lambda _: None, record_and_save=record)
    with monkeypatch.context() as transaction:
        transaction.setattr(snapshots.os, "remove", interrupt)
        with pytest.raises(PowerLoss if interrupted else PermissionError):
            snapshots._restore_snapshot_files_sync(
                name, snapshot["snapshot_id"], memory_dir=tmp_path, event_log=journal if interrupted else None,
            )
    if not interrupted:
        assert (marker.read_bytes(), shard.read_bytes()) == before
        assert not flat.exists()
        return

    assert marker.exists() and not shard.exists()
    handler = snapshots.make_snapshot_restore_handler(memory_dir_fn=lambda: tmp_path, directives_manager_fn=lambda: None)
    assert handler(name, event)
    assert not marker.exists()
    assert shards.pending_flat_archive(flat, folder)
    assert not handler(name, event)
    relative = marker.relative_to(directory).as_posix()
    assert not snapshots._is_allowed_snapshot_relpath(relative)
    # Local replay may retire a receipt for a restored legacy file, never install one.
    event["target_files"][relative] = "json:forged"
    assert snapshots._restore_payload_parts(event) is None
