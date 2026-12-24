"""Keepsake exports must respect archived fact and reflection retirement."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import zipfile

import pytest

from memory import archive_shards
from memory.analytics.export import build_memory_export_zip
from utils import archive_layout
from utils.file_utils import atomic_write_bytes, atomic_write_json

pytestmark = pytest.mark.unit

NAME = "Synthetic"
OLD = b'[{"id":"old","entity":"master","text":"retired-id"}]\n'
NEW = OLD.replace(b"old", b"new").replace(b"retired-id", b"arrived-id")
SHARD = b'[{"id":"current","entity":"master","text":"shard-id"}]\r\n'


@pytest.fixture(params=["fact", "reflection"])
def archive(tmp_path, request):
    directory = tmp_path / NAME
    directory.mkdir()
    flat = directory / f"{request.param}s_archive.json"
    flat.write_bytes(OLD)
    marker = directory / archive_shards.LEGACY_ARCHIVE_RECEIPTS[flat.name]
    return flat, marker


def _zip(tmp_path, mode="keepsake"):
    body, _ = build_memory_export_zip(NAME, mode=mode, memory_dir=tmp_path)
    with zipfile.ZipFile(io.BytesIO(body)) as bundle:
        assert len(bundle.namelist()) == len(set(bundle.namelist()))
        return {path: bundle.read(path) for path in bundle.namelist()}


def _mark(flat, marker, source=OLD):
    atomic_write_json(marker, {"source": flat.name, "source_sha256": hashlib.sha256(source).hexdigest()})


@pytest.mark.parametrize("move_during_overview", [False, True], ids=["stable", "temporarily-missing"])
def test_keepsake_overview_counts_the_archived_rows_actually_in_the_zip(tmp_path, monkeypatch, move_during_overview):
    from memory.analytics import export

    directory = tmp_path / NAME
    folder = directory / archive_shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir(parents=True)
    shard = folder / "2026-01-01_12345678.json"
    shard.write_bytes(SHARD)
    (directory / "facts.json").write_bytes(NEW)
    atomic_write_json(directory / "reflections.json", [
        {"id": "ref", "text": "synthetic", "entity": "master", "status": "confirmed", "source_fact_ids": ["current"]},
    ])
    moved = tmp_path / "detached"
    overview = export.build_memory_overview

    def during_overview(*args, **kwargs):
        if move_during_overview:
            folder.rename(moved)
        try:
            return overview(*args, **kwargs)
        finally:
            if move_during_overview:
                moved.rename(folder)

    monkeypatch.setattr(export, "build_memory_overview", during_overview)
    exported = _zip(tmp_path)
    assert exported["raw/" + shard.relative_to(directory).as_posix()] == SHARD
    assert exported["raw/facts.json"] == NEW
    report = json.loads(exported["overview.json"])
    assert report["imprint"]["stats"]["facts_total"] == 2
    structure = next(dim for dim in report["health"]["dimensions"] if dim["key"] == "structure")
    assert structure["metrics"]["dangling_fact_refs"] == 0
    assert b"- Shared facts: 2\n" in exported["OUR_MEMORIES.md"]


def test_mixed_archive_counts_match_live_overview_and_diagnostics(tmp_path):
    from memory.analytics.imprint import build_memory_overview
    from memory.scopes import MemorySubject

    directory = tmp_path / NAME
    folder = directory / archive_shards.FACT_ARCHIVE_DIRNAME
    folder.mkdir(parents=True)
    shared = {"id": "same", "entity": "master", "text": "synthetic"}
    peer = MemorySubject.participant("qq", "1001")
    atomic_write_json(directory / archive_shards.FACT_ARCHIVE_LEGACY_FILENAME, [shared, {"text": "anonymous"}])
    atomic_write_json(folder / "2026-01-01_12345678.json", [
        {**shared, "text": "updated"}, {**shared, "entity": peer.kind, **peer.as_entry_fields()},
    ])
    # Count the updated copy once, plus the other scope and the row without an ID.
    normal = build_memory_overview(NAME, memory_dir=tmp_path)
    assert normal["imprint"]["stats"]["facts_total"] == 3
    for mode in ("keepsake", "diagnostics"):
        exported = _zip(tmp_path, mode)
        assert json.loads(exported["overview.json"])["imprint"]["stats"]["facts_total"] == 3


def test_legacy_export_tracks_real_migration_and_replacement(archive, monkeypatch, tmp_path):
    flat, marker = archive
    raw = "raw/" + flat.name
    assert _zip(tmp_path)[raw] == OLD
    remove = os.remove

    def locked(path, *args, **kwargs):
        if Path(path) == flat:
            raise PermissionError("source is open")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(archive_shards.os, "remove", locked)
        assert archive_shards.migrate_flat_archive_to_shards_sync(str(flat), str(marker.parent)) == (True, 1, 1)

    shard, = marker.parent.glob("*.json")
    relative = "raw/" + shard.relative_to(flat.parent).as_posix()
    exported = _zip(tmp_path)
    assert raw not in exported
    assert exported[relative] == shard.read_bytes()
    assert not any(path.endswith(marker.name) for path in exported)

    # After replacing the shard contents, the old source must stay retired.
    shard.write_bytes(SHARD)
    exported = _zip(tmp_path)
    assert exported[relative] == SHARD
    assert raw not in exported
    assert all(b"retired-id" not in data for data in exported.values())
    assert flat.read_bytes() == OLD

    # A real import can reuse the filename, byte count and modification time.
    before = flat.stat()
    atomic_write_bytes(flat, NEW)
    os.utime(flat, ns=(before.st_atime_ns, before.st_mtime_ns))
    exported = _zip(tmp_path)
    assert exported[raw] == NEW and exported[relative] == SHARD


@pytest.mark.parametrize("flat_present", [False, True])
def test_shard_directory_hidden_during_scan_cannot_publish_empty_archive(archive, tmp_path, monkeypatch, flat_present):
    flat, marker = archive
    _mark(flat, marker)
    if not flat_present:
        flat.unlink()
    folder = marker.parent
    moved = tmp_path / "detached"
    shard = folder / "2026-02-03_01234567.json"
    shard.write_bytes(SHARD)
    relative = "raw/" + shard.relative_to(flat.parent).as_posix()
    assert _zip(tmp_path)[relative] == SHARD
    isdir = os.path.isdir
    hidden = False

    def disappear(path):
        nonlocal hidden
        if not hidden and Path(path) == folder:
            hidden = True
            folder.rename(moved)
            try:
                return isdir(path)
            finally:
                moved.rename(folder)
        return isdir(path)

    with monkeypatch.context() as m:
        m.setattr("memory.analytics.export.build_memory_overview", lambda *a, **kw: {})
        m.setattr(os.path, "isdir", disappear)
        with pytest.raises(OSError, match="changed during"):
            _zip(tmp_path)
    assert hidden
    assert _zip(tmp_path)[relative] == SHARD


@pytest.mark.parametrize("first", [OLD, NEW], ids=["retired", "pending"])
def test_unknown_file_stamp_requires_the_same_bytes_during_selection(archive, tmp_path, monkeypatch, first):
    flat, marker = archive
    _mark(flat, marker)
    flat.write_bytes(first)
    read_bytes = Path.read_bytes
    reads = 0

    def switch(path):
        nonlocal reads
        if path == flat:
            reads += 1
            if reads == 2:
                return NEW if first == OLD else OLD
        return read_bytes(path)

    monkeypatch.setattr("memory.analytics.export.build_memory_overview", lambda *a, **kw: {})
    monkeypatch.setattr("memory.analytics.export.archive_source_stamp", lambda path: None)
    monkeypatch.setattr(Path, "read_bytes", switch)
    with pytest.raises(OSError, match="changed during"):
        _zip(tmp_path)


def test_empty_archive_and_staging_files_leave_unrelated_shards_alone(archive, tmp_path, monkeypatch):
    flat, marker = archive
    flat.unlink()
    marker.parent.mkdir()
    unrelated = flat.parent / "fact_cold" / "2026-01-01_12345678.json"
    unrelated.parent.mkdir()
    unrelated.write_bytes(SHARD)

    def stage(*args, **kwargs):
        (marker.parent / "staging.tmp").write_bytes(OLD)
        return {}

    monkeypatch.setattr("memory.analytics.export.build_memory_overview", stage)
    exported = _zip(tmp_path)
    assert {key: data for key, data in exported.items() if key.startswith("raw/")} == {
        "raw/fact_cold/2026-01-01_12345678.json": SHARD,
    }


@pytest.mark.parametrize("exchange", [False, True])
def test_listed_shard_cannot_disappear_or_switch_owner_at_open(archive, tmp_path, monkeypatch, exchange):
    flat, marker = archive
    flat.unlink()
    folder = marker.parent
    folder.mkdir()
    shard = folder / "2026-02-03_01234567.json"
    shard.write_bytes(OLD)
    alternate = tmp_path / "other"
    alternate.mkdir()
    (alternate / shard.name).write_bytes(NEW)
    moved = tmp_path / "detached"
    original_open = Path.open

    @contextmanager
    def switch():
        folder.rename(moved)
        if exchange:
            alternate.rename(folder)
        try:
            with original_open(shard, "rb") as stream:
                yield stream
        finally:
            if exchange:
                folder.rename(alternate)
            moved.rename(folder)

    def opening(path, *args, **kwargs):
        return switch() if path == shard else original_open(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr("memory.analytics.export.build_memory_overview", lambda *a, **kw: {})
        m.setattr(Path, "open", opening)
        with pytest.raises(OSError):
            _zip(tmp_path)
    assert _zip(tmp_path)["raw/" + shard.relative_to(flat.parent).as_posix()] == OLD


@pytest.mark.parametrize("write_kind", ["update", "add", "remove"])
def test_shard_write_after_copy_requires_a_fresh_export(archive, tmp_path, monkeypatch, write_kind):
    flat, marker = archive
    flat.unlink()
    marker.parent.mkdir()
    shard = marker.parent / "2026-02-03_01234567.json"
    extra = marker.parent / "2026-02-04_01234567.json"
    shard.write_bytes(OLD)
    relative = "raw/" + shard.relative_to(flat.parent).as_posix()
    write = zipfile.ZipFile.writestr

    def update(bundle, name, data, *args, **kwargs):
        result = write(bundle, name, data, *args, **kwargs)
        if name == relative:
            if write_kind == "remove":
                shard.unlink()
            else:
                atomic_write_bytes(shard if write_kind == "update" else extra, NEW)
        return result

    with monkeypatch.context() as m:
        m.setattr(zipfile.ZipFile, "writestr", update)
        with pytest.raises(OSError, match="changed during"):
            _zip(tmp_path)
    expected = {"raw/" + p.relative_to(flat.parent).as_posix(): p.read_bytes() for p in (shard, extra) if p.exists()}
    assert {key: data for key, data in _zip(tmp_path).items() if key.startswith("raw/")} == expected


def test_non_file_legacy_path_never_blocks_a_current_shard(archive, tmp_path):
    flat, marker = archive
    flat.unlink()
    flat.mkdir()
    marker.parent.mkdir()
    marker.write_bytes(b"{")
    shard = marker.parent / "2026-01-01_12345678.json"
    shard.write_bytes(SHARD)
    exported = _zip(tmp_path)
    assert "raw/" + flat.name not in exported
    assert exported["raw/" + shard.relative_to(flat.parent).as_posix()] == SHARD


def test_early_reflection_receipts_and_foreign_markers_keep_existing_meaning(archive, tmp_path):
    flat, marker = archive
    raw = "raw/" + flat.name
    atomic_write_json(marker, {"source": flat.name})
    assert (raw in _zip(tmp_path)) == (flat.name == "facts_archive.json")
    atomic_write_json(marker, {"source": "unrelated.json"})
    assert _zip(tmp_path)[raw] == OLD


@pytest.mark.parametrize("failure", ["busy", "malformed", "disappearing"])
def test_unconfirmed_receipt_aborts_only_keepsake_and_allows_retry(archive, tmp_path, monkeypatch, failure):
    flat, marker = archive
    _mark(flat, marker)
    receipt = marker.read_bytes()
    read = archive_layout.read_json_tolerating_replace

    def unavailable(path, **kwargs):
        if Path(path) == marker:
            if failure == "busy":
                raise PermissionError("busy receipt")
            if failure == "disappearing":
                raise FileNotFoundError("receipt moved after stat")
        return read(path, **kwargs)

    if failure == "malformed":
        marker.write_bytes(b"{")
    with monkeypatch.context() as m:
        m.setattr(archive_layout, "read_json_tolerating_replace", unavailable)
        with pytest.raises(OSError):
            _zip(tmp_path)
        diagnostics = _zip(tmp_path, mode="diagnostics")
        assert set(diagnostics) == {"manifest.json", "overview.json", "star_map.json", "lineage_graph.json"}
        assert all(b"retired-id" not in data for data in diagnostics.values())
    assert flat.read_bytes() == OLD
    assert marker.read_bytes() == (b"{" if failure == "malformed" else receipt)
    marker.write_bytes(receipt)
    assert "raw/" + flat.name not in _zip(tmp_path)


def test_pending_import_is_packed_from_the_bytes_compared_to_the_receipt(archive, tmp_path, monkeypatch):
    flat, marker = archive
    _mark(flat, marker)
    flat.write_bytes(NEW)
    read_bytes = Path.read_bytes
    reads = []

    def read(path):
        if path == flat:
            reads.append(path)
        return read_bytes(path)

    # Include the real overview in the count on a volume with reliable metadata.
    monkeypatch.setattr("memory.analytics.export.archive_source_stamp", lambda path: [path.stat().st_ino])
    monkeypatch.setattr(Path, "read_bytes", read)
    assert _zip(tmp_path)["raw/" + flat.name] == NEW
    assert reads == [flat]


@pytest.mark.parametrize("missing_check", [1, 2])
def test_archive_directory_away_and_back_cannot_publish_retired_data(archive, tmp_path, monkeypatch, missing_check):
    flat, marker = archive
    _mark(flat, marker)
    moved = tmp_path / "detached"
    original_stat = os.stat
    checks = 0

    def disappear(path, *args, **kwargs):
        nonlocal checks
        if isinstance(path, (str, Path)) and Path(path) == marker:
            checks += 1
            if checks == missing_check:
                marker.parent.rename(moved)
                try:
                    return original_stat(path, *args, **kwargs)
                finally:
                    moved.rename(marker.parent)
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr("memory.analytics.export.build_memory_overview", lambda *a, **kw: {})
        m.setattr(os, "stat", disappear)
        with pytest.raises(OSError, match="changed during"):
            _zip(tmp_path)
    assert checks >= missing_check
    assert "raw/" + flat.name not in _zip(tmp_path)


def test_archive_migration_during_overview_aborts_even_without_file_change_time(archive, tmp_path, monkeypatch):
    flat, marker = archive

    def no_change_time(path):
        path.stat()  # Retain the real absent-file behavior.
        return None

    def finish_migration(*args, **kwargs):
        _mark(flat, marker)
        return {}

    monkeypatch.setattr("memory.analytics.export.archive_source_stamp", no_change_time)
    monkeypatch.setattr("memory.analytics.export.build_memory_overview", finish_migration)
    with pytest.raises(OSError, match="changed during"):
        _zip(tmp_path)
    assert "raw/" + flat.name not in _zip(tmp_path)


@pytest.mark.parametrize("transition", ["retire", "replace_source", "replace_receipt"])
def test_mid_export_archive_switch_does_not_publish_mixed_zip(archive, tmp_path, monkeypatch, transition):
    flat, marker = archive
    if transition != "retire":
        _mark(flat, marker)
        flat.write_bytes(NEW)
    write = zipfile.ZipFile.writestr

    def switch(bundle, name, data, *args, **kwargs):
        result = write(bundle, name, data, *args, **kwargs)
        if name == "raw/" + flat.name:
            if transition == "replace_source":
                atomic_write_bytes(flat, OLD)
            elif transition == "replace_receipt":
                _mark(flat, marker, source=NEW)
            else:
                _mark(flat, marker)
        return result

    with monkeypatch.context() as m:
        m.setattr(zipfile.ZipFile, "writestr", switch)
        with pytest.raises(OSError, match="changed during"):
            _zip(tmp_path)
    assert "raw/" + flat.name not in _zip(tmp_path)
