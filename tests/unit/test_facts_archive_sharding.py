# -*- coding: utf-8 -*-
"""Unit tests for sharded ``fact_archive/`` storage, migration, recall, and cloudsave bridge."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from memory.archive_shards import (
    FACT_ARCHIVE_DIRNAME,
    MIGRATION_SENTINEL_FILENAME,
    append_fact_archive_sync,
    fact_archive_dir,
    fact_archive_shard_paths,
    migrate_fact_archive_to_shards_sync,
    read_fact_archive_sync,
)
from memory.facts import FactStore
from memory.facts._shared import _fact_scoped_identity
from memory.hybrid_recall import _aload_archive_facts
from memory.long_term_sync import read_views
from memory.scopes import MemorySubject
from utils.file_utils import atomic_write_json


def _make_fact_store(tmp_path: Path) -> tuple[FactStore, MagicMock]:
    cm = MagicMock()
    cm.memory_dir = str(tmp_path / "memory")
    cm.app_docs_dir = str(tmp_path)
    os.makedirs(cm.memory_dir, exist_ok=True)
    fs = FactStore()
    fs._config_manager = cm
    return fs, cm


def _fact(fid: str, text: str, *, created_at: str | None = None, **extra) -> dict:
    return {
        "id": fid,
        "entity": "master",
        "text": text,
        "importance": 6,
        "absorbed": True,
        "signal_processed": True,
        "created_at": created_at or (datetime.now() - timedelta(days=15)).isoformat(),
        **extra,
    }


def test_append_and_migrate_fact_archive_shards_idempotent(tmp_path):
    """Appending writes daily shards under ``fact_archive/`` and migration partitions legacy flat files."""
    char_dir = tmp_path / "memory" / "Alice"
    char_dir.mkdir(parents=True)

    # Legacy flat file with two different dates.
    legacy_rows = [
        _fact("f1", "likes green tea", created_at="2026-01-10T10:00:00"),
        _fact("f2", "owns a bicycle", created_at="2026-02-15T12:00:00"),
    ]
    legacy_path = char_dir / "facts_archive.json"
    atomic_write_json(str(legacy_path), legacy_rows, indent=2, ensure_ascii=False)

    migrated, count, shards = migrate_fact_archive_to_shards_sync(str(char_dir))
    assert migrated is True
    assert count == 2
    assert shards == 2
    assert not legacy_path.exists()
    assert (char_dir / FACT_ARCHIVE_DIRNAME / MIGRATION_SENTINEL_FILENAME).is_file()

    # Second call is an idempotent no-op.
    assert migrate_fact_archive_to_shards_sync(str(char_dir)) == (False, 0, 0)

    # Appending new rows touches only today's shard and leaves historical shards untouched.
    old_shards = fact_archive_shard_paths(str(char_dir))
    old_mtimes = {p: os.stat(p).st_mtime_ns for p in old_shards}
    day = datetime(2026, 12, 3, 14, 0, 0)
    written = append_fact_archive_sync(
        str(char_dir),
        [_fact("f3", "plays piano", created_at="2026-11-20T09:00:00")],
        today=day,
        identity_fn=_fact_scoped_identity,
    )
    assert len(written) == 1
    assert os.path.basename(written[0]).startswith("2026-12-03_")
    for old_path, mtime in old_mtimes.items():
        assert os.stat(old_path).st_mtime_ns == mtime

    # Retry with same ID updates in place instead of duplicating.
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f3", "plays grand piano", created_at="2026-11-20T09:00:00")],
        today=day,
        identity_fn=_fact_scoped_identity,
    )
    all_rows = read_fact_archive_sync(str(char_dir), strict=True, identity_fn=_fact_scoped_identity)
    by_id = {row["id"]: row for row in all_rows}
    assert set(by_id) == {"f1", "f2", "f3"}
    assert by_id["f3"]["text"] == "plays grand piano"


@pytest.mark.asyncio
async def test_fact_store_sharded_archive_recall_forget_and_sync_views(tmp_path):
    """FactStore archives to shards, hybrid recall caches per shard, forget erases shards, and long_term_sync reads shards."""
    fs, _cm = _make_fact_store(tmp_path)
    name = "XiaoTian"
    group = MemorySubject.group_chat("qq", "9001")
    old_ts = (datetime.now() - timedelta(days=14)).isoformat()

    fs._facts[name] = [
        _fact("priv_old", "loves jazz vinyl records", created_at=old_ts),
        _fact("grp_old", "group plays chess on Fridays", created_at=old_ts, **group.as_entry_fields()),
        _fact("live_1", "currently studying rust", created_at=datetime.now().isoformat(), absorbed=False),
    ]
    await fs.asave_facts(name)

    # Absorbed aged facts were written into fact_archive/ shards, not legacy flat facts_archive.json.
    shard_paths = fact_archive_shard_paths(fs._character_dir(name))
    assert len(shard_paths) == 1
    assert not os.path.exists(fs._facts_archive_path(name))

    # Full & strict loaders and long_term_sync.read_views all see sharded rows.
    full_ids = {row["id"] for row in await fs.aload_facts_full(name)}
    assert full_ids == {"priv_old", "grp_old", "live_1"}
    strict_ids = {row["id"] for row in await fs.aload_facts_strict(name, include_archive=True)}
    assert strict_ids == {"priv_old", "grp_old", "live_1"}

    views = read_views(fs._character_dir(name))
    assert {row["id"] for row in views["archive"]} == {"priv_old", "grp_old"}

    # hybrid_recall._aload_archive_facts reads sharded rows cleanly.
    recalled_archive = await _aload_archive_facts(fs, name)
    assert {row["id"] for row in recalled_archive} == {"priv_old", "grp_old"}

    # Scoped forget erases matching rows inside fact_archive/ shards while keeping private rows.
    stats = await fs.aforget_subject(name, group)
    assert stats["facts_archive"] == 1
    remaining_archive = read_fact_archive_sync(fs._character_dir(name), strict=True)
    assert [row["id"] for row in remaining_archive] == ["priv_old"]


@pytest.mark.asyncio
async def test_cloudsave_roundtrip_materializes_and_restores_sharded_fact_archive(tmp_path, monkeypatch):
    """Cloudsave export materializes ``fact_archive/`` shards into flat wire ``facts_archive.json`` and import replaces shards."""
    from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
    from utils import cloudsave_runtime

    monkeypatch.delenv("NEKO_CLOUDSAVE_DISABLED", raising=False)
    source_cm = _make_config_manager(tmp_path / "source")
    target_cm = _make_config_manager(tmp_path / "target")
    _write_runtime_state(source_cm, character_name="Momo")

    char_dir = Path(source_cm.memory_dir) / "Momo"
    append_fact_archive_sync(
        str(char_dir),
        [_fact("sharded_1", "archived via shard", created_at="2026-10-01T08:00:00")],
        today=datetime(2026, 10, 1, 8, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    assert not (char_dir / "facts_archive.json").exists()
    assert fact_archive_shard_paths(str(char_dir))

    exported = cloudsave_runtime.export_local_cloudsave_snapshot(source_cm)
    assert "memory/Momo/facts_archive.json" in exported["manifest"]["files"]
    cloud_flat = source_cm.cloudsave_dir / "memory" / "Momo" / "facts_archive.json"
    assert [row["id"] for row in json.loads(cloud_flat.read_text(encoding="utf-8"))] == ["sharded_1"]

    # Pre-seed stale shard on target, then import snapshot from source cloudsave.
    _write_runtime_state(target_cm, character_name="Momo")
    target_char_dir = Path(target_cm.memory_dir) / "Momo"
    append_fact_archive_sync(
        str(target_char_dir),
        [_fact("stale_local", "should be replaced", created_at="2026-09-01T08:00:00")],
        today=datetime(2026, 9, 1, 8, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    # Copy exported cloudsave directory onto target_cm's cloudsave_dir and import.
    import shutil

    shutil.rmtree(target_cm.cloudsave_dir, ignore_errors=True)
    shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir)
    cloudsave_runtime.import_local_cloudsave_snapshot(target_cm)

    assert not Path(fact_archive_dir(str(target_char_dir))).exists()
    restored = read_fact_archive_sync(str(target_char_dir), strict=True)
    assert [row["id"] for row in restored] == ["sharded_1"]


def test_corrupt_today_shard_raises_shard_corrupt_error_and_archive_handles_it(tmp_path):
    """Unreadable or non-list today shards raise ``ShardCorruptError(path, reason)`` cleanly (not TypeError)."""
    from memory.archive_shards import ShardCorruptError

    fs, _cm = _make_fact_store(tmp_path)
    name = "CorruptChar"
    char_dir = Path(fs._character_dir(name))
    archive_dir = Path(fact_archive_dir(str(char_dir)))
    archive_dir.mkdir(parents=True)
    today = datetime.now()
    bad_shard = archive_dir / f"{today.date().isoformat()}_aaaaaaaa.json"
    bad_shard.write_text("{corrupt json", encoding="utf-8")

    with pytest.raises(ShardCorruptError) as exc_info:
        append_fact_archive_sync(
            str(char_dir),
            [_fact("f_bad", "new row")],
            today=today,
            identity_fn=_fact_scoped_identity,
        )
    assert exc_info.value.path == str(bad_shard)
    assert exc_info.value.reason

    # Non-list JSON shard also raises ShardCorruptError with path & reason.
    bad_shard.write_text('{"not": "a list"}', encoding="utf-8")
    with pytest.raises(ShardCorruptError) as exc_info2:
        append_fact_archive_sync(
            str(char_dir),
            [_fact("f_bad", "new row")],
            today=today,
            identity_fn=_fact_scoped_identity,
        )
    assert exc_info2.value.path == str(bad_shard)

    # FactStore._archive_absorbed catches ShardCorruptError cleanly without crashing save_facts.
    fs._facts[name] = [_fact("f_old", "absorbed old")]
    fs.save_facts(name)
    assert [row["id"] for row in fs._facts[name]] == ["f_old"]


def test_append_retry_updates_full_shard_in_place_without_stale_overwrite(tmp_path, monkeypatch):
    """Retrying an identity inside an already-full shard updates it in place instead of creating a lex-earlier duplicate."""
    import memory.archive_shards as shard_mod

    monkeypatch.setattr(shard_mod, "ARCHIVE_FILE_MAX_ENTRIES", 2)
    char_dir = tmp_path / "memory" / "FullShardChar"
    archive_dir = Path(fact_archive_dir(str(char_dir)))
    archive_dir.mkdir(parents=True)

    day = datetime(2026, 12, 3, 12, 0, 0)
    full_shard = archive_dir / "2026-12-03_bbbbbbbb.json"
    atomic_write_json(
        str(full_shard),
        [_fact("f1", "old text"), _fact("f2", "second row")],
        indent=2,
        ensure_ascii=False,
    )

    # Force any new shard name to sort lexically BEFORE bbbbbbbb.
    monkeypatch.setattr(shard_mod, "_new_uuid8", lambda: "aaaaaaaa")
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f1", "updated retry text"), _fact("f3", "brand new row")],
        today=day,
        identity_fn=_fact_scoped_identity,
    )

    rows = read_fact_archive_sync(str(char_dir), strict=True, identity_fn=_fact_scoped_identity)
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"f1", "f2", "f3"}
    assert by_id["f1"]["text"] == "updated retry text"


def test_load_facts_strict_merges_archive_identities_before_cold_filter(tmp_path):
    """A newer cold-marked shard row replaces a legacy non-cold row in ``load_facts_strict`` just like ``load_facts_full``."""
    fs, _cm = _make_fact_store(tmp_path)
    name = "ColdMerge"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(str(char_dir / "facts.json"), [], indent=2, ensure_ascii=False)
    # Legacy flat archive has non-cold copy of f1.
    atomic_write_json(
        str(char_dir / "facts_archive.json"),
        [_fact("f1", "legacy full copy")],
        indent=2,
        ensure_ascii=False,
    )
    # Later shard has the same identity f1 stamped as cold-archived.
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f1", "cold stubbed copy", arbitration_archived_at="2026-12-01T00:00:00")],
        today=datetime(2026, 12, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )

    strict_no_stubs = fs.load_facts_strict(name, include_archive=True, include_cold_stubs=False)
    full_no_stubs = fs.load_facts_full(name, include_cold_stubs=False)
    assert strict_no_stubs == []
    assert full_no_stubs == []

    strict_with_stubs = fs.load_facts_strict(name, include_archive=True, include_cold_stubs=True)
    assert len(strict_with_stubs) == 1
    assert strict_with_stubs[0]["id"] == "f1"
    assert "text" not in strict_with_stubs[0] or strict_with_stubs[0].get("arbitration_archived_at")


@pytest.mark.asyncio
async def test_memory_browser_snapshot_backs_up_and_restores_fact_archive_shards(tmp_path):
    """Browser safety snapshots include ``fact_archive/`` shards and roll back post-snapshot shard mutations."""
    from memory.analytics.snapshots import arestore_snapshot, create_snapshot_sync

    memory_dir = tmp_path / "memory"
    char_dir = memory_dir / "SnapChar"
    char_dir.mkdir(parents=True)
    atomic_write_json(str(char_dir / "facts.json"), [_fact("live1", "active")], indent=2, ensure_ascii=False)
    append_fact_archive_sync(
        str(char_dir),
        [_fact("arch1", "original archived fact")],
        today=datetime(2026, 11, 1, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )

    snap = create_snapshot_sync("SnapChar", label="v1", memory_dir=memory_dir)
    assert any(rel.startswith("fact_archive/") for rel in snap["files"])

    # Mutate after snapshot: append a brand-new shard on a later date.
    append_fact_archive_sync(
        str(char_dir),
        [_fact("arch2", "added after snapshot")],
        today=datetime(2026, 12, 2, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    assert {row["id"] for row in read_fact_archive_sync(str(char_dir), strict=True)} == {"arch1", "arch2"}

    await arestore_snapshot("SnapChar", snap["snapshot_id"], memory_dir=memory_dir)
    restored_rows = read_fact_archive_sync(str(char_dir), strict=True)
    assert [row["id"] for row in restored_rows] == ["arch1"]
