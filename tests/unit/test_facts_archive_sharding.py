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

    assert not (target_char_dir / "facts_archive.json").exists()
    assert len(fact_archive_shard_paths(str(target_char_dir))) == 1
    restored = read_fact_archive_sync(str(target_char_dir), strict=True)
    assert restored == json.loads(cloud_flat.read_bytes())
    store = FactStore()
    store._config_manager = target_cm
    recalled = await _aload_archive_facts(store, "Momo")
    assert [(row["id"], row["text"]) for row in recalled] == [("sharded_1", "archived via shard")]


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
    assert "text" not in strict_with_stubs[0]
    assert strict_with_stubs[0].get("arbitration_archived_at") == "2026-12-01T00:00:00"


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


def test_cloudsave_local_fingerprint_matches_cloud_after_fact_archive_sharding(tmp_path):
    """After migrating ``facts_archive.json`` to shards, local and cloud fingerprints stay identical."""
    import os
    from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
    from utils import cloudsave_runtime

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Mimi")
    char_dir = Path(cm.memory_dir) / "Mimi"
    legacy_flat = char_dir / "facts_archive.json"
    if legacy_flat.exists():
        legacy_flat.unlink()
    append_fact_archive_sync(
        str(char_dir),
        [
            _fact("a1", "first archived", archived_at="2026-10-01T10:00:00"),
            _fact("a2", "second archived", archived_at="2026-10-02T10:00:00"),
        ],
        today=datetime(2026, 10, 2, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    assert not legacy_flat.exists()

    cloudsave_runtime.export_local_cloudsave_snapshot(cm)
    detail = cloudsave_runtime.build_cloudsave_character_detail(cm, "Mimi")
    assert detail is not None
    assert detail["local_summary"]["fingerprint"] == detail["cloud_summary"]["fingerprint"]
    assert detail["item"]["relation_state"] == "matched"
    prev_fp = detail["local_summary"]["fingerprint"]

    # Appending a new shard updates both local fingerprint and updated_at_utc.
    written = append_fact_archive_sync(
        str(char_dir),
        [_fact("a3", "third archived", archived_at="2026-10-03T10:00:00")],
        today=datetime(2026, 10, 3, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    future_ts = os.path.getmtime(written[0]) + 120.0
    os.utime(written[0], (future_ts, future_ts))
    detail2 = cloudsave_runtime.build_cloudsave_character_detail(cm, "Mimi")
    assert detail2 is not None
    assert detail2["local_summary"]["fingerprint"] != prev_fp
    assert detail2["local_summary"]["updated_at_utc"] > detail["local_summary"]["updated_at_utc"]


def test_cloudsave_materialization_preserves_multi_subject_and_typed_ids(tmp_path):
    """Cloudsave archive flattening preserves distinct subjects and int-vs-str fact IDs."""
    from utils.cloudsave_runtime.staging import _materialize_facts_archive_bytes

    char_dir = tmp_path / "MultiSubj"
    char_dir.mkdir(parents=True)
    rows = [
        {"id": 1, "entity": "master", "text": "int id master"},
        {"id": "1", "entity": "master", "text": "str id master"},
        {
            "id": "shared",
            "entity": "master",
            "subject_kind": "participant",
            "subject_id": "alice",
            "scope": "group:1",
            "text": "alice fact",
        },
        {
            "id": "shared",
            "entity": "master",
            "subject_kind": "participant",
            "subject_id": "bob",
            "scope": "group:1",
            "text": "bob fact",
        },
    ]
    append_fact_archive_sync(
        str(char_dir),
        rows,
        today=datetime(2026, 11, 5, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    materialized = _materialize_facts_archive_bytes(char_dir)
    assert materialized is not None
    raw, _sources = materialized
    flattened = json.loads(raw.decode("utf-8"))
    assert len(flattened) == 4
    texts = {row["text"] for row in flattened}
    assert texts == {"int id master", "str id master", "alice fact", "bob fact"}


def test_cloudsave_materialization_skips_corrupt_and_non_list_shards(tmp_path):
    """One damaged fact shard is skipped instead of failing the whole flattening."""
    from utils.cloudsave_runtime.staging import _materialize_facts_archive_bytes

    char_dir = tmp_path / "Damaged"
    char_dir.mkdir(parents=True)
    written = append_fact_archive_sync(
        str(char_dir),
        [_fact("good", "still readable", archived_at="2026-10-01T10:00:00")],
        today=datetime(2026, 10, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    shard_dir = char_dir / "fact_archive"
    truncated = shard_dir / "2026-10-02_aaaaaaaa.json"
    truncated.write_text('[{"id": "lost", "text":', encoding="utf-8")
    not_a_list = shard_dir / "2026-10-03_bbbbbbbb.json"
    not_a_list.write_text('{"id": "wrong-shape"}', encoding="utf-8")

    materialized = _materialize_facts_archive_bytes(char_dir)
    assert materialized is not None
    raw, sources = materialized
    flattened = json.loads(raw.decode("utf-8"))
    assert [row["id"] for row in flattened] == ["good"]
    assert sources == [Path(written[0])]
    # The damaged files are left on disk for manual recovery.
    assert truncated.exists() and not_a_list.exists()


def test_cloudsave_materialization_skips_huge_int_and_non_finite_shards(tmp_path):
    """Shards that parse to a plain ValueError or hold NaN/Infinity are skipped too."""
    from utils.cloudsave_runtime.staging import _materialize_facts_archive_bytes

    char_dir = tmp_path / "Odd"
    char_dir.mkdir(parents=True)
    written = append_fact_archive_sync(
        str(char_dir),
        [_fact("good", "still readable", archived_at="2026-10-01T10:00:00")],
        today=datetime(2026, 10, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    shard_dir = char_dir / "fact_archive"
    # Over the int-string conversion limit: json raises ValueError, not JSONDecodeError.
    (shard_dir / "2026-10-02_aaaaaaaa.json").write_text(
        '[{"id": "huge", "n": ' + "9" * 5000 + "}]", encoding="utf-8",
    )
    # Readable by json.load, but strict json.dumps(allow_nan=False) rejects it.
    (shard_dir / "2026-10-03_bbbbbbbb.json").write_text(
        '[{"id": "nan", "score": NaN}]', encoding="utf-8",
    )
    # An escaped lone surrogate loads fine and dumps fine with ensure_ascii=True,
    # but the payload's ensure_ascii=False UTF-8 encode raises UnicodeEncodeError.
    (shard_dir / "2026-10-04_cccccccc.json").write_text(
        '[{"id": "surrogate", "text": "\\ud800"}]', encoding="utf-8",
    )
    # Ordinary non-ASCII text must still be kept on the fallback path.
    kept_cjk = shard_dir / "2026-10-05_dddddddd.json"
    kept_cjk.write_text(
        json.dumps([{"id": "cjk", "text": "主人喜欢猫"}], ensure_ascii=False), encoding="utf-8",
    )

    materialized = _materialize_facts_archive_bytes(char_dir)
    assert materialized is not None
    raw, sources = materialized
    rows = json.loads(raw.decode("utf-8"))
    assert [row["id"] for row in rows] == ["good", "cjk"]
    assert rows[1]["text"] == "主人喜欢猫"
    assert sources == [Path(written[0]), kept_cjk]


def test_cloudsave_materialization_warns_once_per_damaged_file_version(tmp_path, monkeypatch):
    """Repeated summary polls do not flood the log with the same skipped shard."""
    from utils.cloudsave_runtime import staging

    char_dir = tmp_path / "Noisy"
    shard_dir = char_dir / "fact_archive"
    shard_dir.mkdir(parents=True)
    bad = shard_dir / "2026-10-02_dddddddd.json"
    bad.write_text('[{"id": "x", "text":', encoding="utf-8")
    fake_logger = MagicMock()
    monkeypatch.setattr(staging, "logger", fake_logger)
    monkeypatch.setattr(staging, "_SKIPPED_FACT_ARCHIVE_WARNED", {})

    for _ in range(3):
        staging._materialize_facts_archive_bytes(char_dir)
    assert fake_logger.warning.call_count == 1
    assert fake_logger.debug.call_count == 2

    # A new on-disk version of the file is reported again.
    bad.write_text('[{"id": "x", "text": "still broken"', encoding="utf-8")
    future = bad.stat().st_mtime + 60
    os.utime(bad, (future, future))
    staging._materialize_facts_archive_bytes(char_dir)
    assert fake_logger.warning.call_count == 2


def test_cloudsave_summary_and_export_survive_corrupt_fact_shard(tmp_path):
    """A truncated fact shard must not break the cloudsave summary or export."""
    from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
    from utils import cloudsave_runtime

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name="Mimi")
    char_dir = Path(cm.memory_dir) / "Mimi"
    legacy_flat = char_dir / "facts_archive.json"
    if legacy_flat.exists():
        legacy_flat.unlink()
    append_fact_archive_sync(
        str(char_dir),
        [_fact("a1", "readable archived", archived_at="2026-10-01T10:00:00")],
        today=datetime(2026, 10, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    (char_dir / "fact_archive" / "2026-10-02_cccccccc.json").write_text(
        '[{"id": "a2", "text":', encoding="utf-8",
    )

    summary = cloudsave_runtime.build_cloudsave_summary(cm)
    assert any(item.get("character_name") == "Mimi" for item in summary["items"])

    cloudsave_runtime.export_local_cloudsave_snapshot(cm)
    exported = json.loads(
        (Path(cm.cloudsave_dir) / "memory" / "Mimi" / "facts_archive.json").read_text(encoding="utf-8")
    )
    assert [row["id"] for row in exported] == ["a1"]
    detail = cloudsave_runtime.build_cloudsave_character_detail(cm, "Mimi")
    assert detail is not None
    assert detail["local_summary"]["fingerprint"] == detail["cloud_summary"]["fingerprint"]


@pytest.mark.asyncio
async def test_hybrid_recall_archive_shards_do_not_thrash_pool_cache(tmp_path, monkeypatch):
    """Many daily archive shards occupy one ``_POOL_CACHE`` slot and incrementally parse only modified shards."""
    import os
    from config.memory_settings import HYBRID_RECALL_POOL_CACHE_MAX_FILES
    from memory import hybrid_recall

    fs, _cm = _make_fact_store(tmp_path)
    name = "LongHistory"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    shard_count = HYBRID_RECALL_POOL_CACHE_MAX_FILES + 6
    for day_idx in range(shard_count):
        day = datetime(2026, 1, 1 + day_idx, 9, 0, 0)
        append_fact_archive_sync(
            str(char_dir),
            [_fact(f"f{day_idx}", f"historical fact number {day_idx}")],
            today=day,
            identity_fn=_fact_scoped_identity,
        )

    hybrid_recall._POOL_CACHE.clear()
    hybrid_recall._ARCHIVE_SHARD_CACHE.clear()

    read_calls: list[str] = []
    real_json_load = hybrid_recall.json.load

    def _counting_load(fh, *args, **kwargs):
        read_calls.append(os.path.basename(getattr(fh, "name", "")))
        return real_json_load(fh, *args, **kwargs)

    monkeypatch.setattr(hybrid_recall.json, "load", _counting_load)

    # First load reads all shards once and occupies exactly 1 composite slot in _POOL_CACHE.
    rows1 = await hybrid_recall._aload_archive_facts(fs, name)
    assert len(rows1) == shard_count
    assert len(hybrid_recall._POOL_CACHE) == 1
    assert len(read_calls) == shard_count

    # Second warm load parses zero shard files.
    read_calls.clear()
    rows2 = await hybrid_recall._aload_archive_facts(fs, name)
    assert len(rows2) == shard_count
    assert read_calls == []

    # Appending to a new today shard re-parses ONLY that 1 new shard file.
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f_new", "brand new archived fact today")],
        today=datetime(2026, 2, 1, 12, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    read_calls.clear()
    rows3 = await hybrid_recall._aload_archive_facts(fs, name)
    assert len(rows3) == shard_count + 1
    assert len(read_calls) == 1


@pytest.mark.asyncio
async def test_manual_forget_and_merge_write_to_shards_and_rollback_cleanly(tmp_path, monkeypatch):
    """Manual forget/merge write to ``fact_archive/`` shards, never recreate flat ``facts_archive.json``, and roll back cleanly."""
    fs, _cm = _make_fact_store(tmp_path)
    name = "ManualShard"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    fs._facts[name] = [
        _fact("f_forget", "forget me", absorbed=False),
        _fact("f_keep", "likes tea", absorbed=False),
        _fact("f_drop", "also likes tea", absorbed=False),
    ]
    fs.save_facts(name)
    legacy_flat = char_dir / "facts_archive.json"
    assert not legacy_flat.exists()

    assert await fs.aarchive_fact_manual(name, "f_forget") is True
    assert not legacy_flat.exists()
    archived_after_forget = read_fact_archive_sync(str(char_dir), strict=True)
    assert [r["id"] for r in archived_after_forget] == ["f_forget"]

    # Simulate save_facts failure during amerge_facts_manual -> today's shard rolls back cleanly.
    real_save_facts = fs.save_facts

    def _boom_save(char_name, *, _fact_lock_held=False):
        raise OSError("injected disk error")

    monkeypatch.setattr(fs, "save_facts", _boom_save)
    with pytest.raises(OSError, match="injected disk error"):
        await fs.amerge_facts_manual(name, "f_keep", "f_drop", "merged tea preference")
    assert not legacy_flat.exists()
    archived_after_rollback = read_fact_archive_sync(str(char_dir), strict=True)
    assert [r["id"] for r in archived_after_rollback] == ["f_forget"]
    assert {r["id"] for r in fs.load_facts(name)} == {"f_keep", "f_drop"}

    # Restore save_facts and succeed.
    monkeypatch.setattr(fs, "save_facts", real_save_facts)
    merged = await fs.amerge_facts_manual(name, "f_keep", "f_drop", "merged tea preference")
    assert merged is not None and merged["text"] == "merged tea preference"
    assert not legacy_flat.exists()
    archived_after_merge = read_fact_archive_sync(str(char_dir), strict=True)
    assert {r["id"] for r in archived_after_merge} == {"f_forget", "f_drop"}


@pytest.mark.asyncio
async def test_speaker_trust_reraises_maintenance_mode_error_verbatim(tmp_path, monkeypatch):
    """``speaker_trust`` archive rewrite propagates ``MaintenanceModeError`` instead of wrapping it."""
    import memory.facts as facts_pkg
    from utils.cloudsave_runtime import MaintenanceModeError

    fs, _cm = _make_fact_store(tmp_path)
    name = "MaintChar"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(str(char_dir / "facts.json"), [], indent=2, ensure_ascii=False)
    append_fact_archive_sync(
        str(char_dir),
        [
            {
                "id": "arch1",
                "entity": "master",
                "text": "old note",
                "speaker_id": "qq:12345",
                "subject_kind": "group_participant",
                "subject_id": "qq:g1:12345",
                "scope": "group:qq:g1",
            }
        ],
        today=datetime(2026, 12, 1, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )

    def _raise_maint(*args, **kwargs):
        raise MaintenanceModeError("cloudsave busy")

    monkeypatch.setattr(facts_pkg, "assert_cloudsave_writable", _raise_maint)
    with pytest.raises(MaintenanceModeError, match="cloudsave busy"):
        await fs.apersist_speaker_trust_events(
            name,
            [
                {
                    "kind": "confirmation",
                    "speaker_id": "qq:12345",
                    "source_speaker_id": "qq:12345",
                    "source_fact_id": "arch1",
                    "source_subject_kind": "group_participant",
                    "source_subject_id": "qq:g1:12345",
                    "source_scope": "group:qq:g1",
                    "event_id": "ev-1",
                    "observation_id": "obs-1",
                }
            ],
        )


@pytest.mark.asyncio
async def test_hybrid_recall_newer_retired_shard_shadows_older_unmarked_copy(tmp_path):
    """A newer shard with ``arbitration_archived_at`` / ``subject_archived_at`` hides an older unmarked copy in recall."""
    from memory import hybrid_recall

    fs, _cm = _make_fact_store(tmp_path)
    name = "RetireShadow"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    # Earlier shard has unmarked archived copies of f1 and f2, plus surviving f3.
    append_fact_archive_sync(
        str(char_dir),
        [
            _fact("f1", "old forgotten fact"),
            _fact("f2", "old subject-archived fact"),
            _fact("f3", "still recallable fact"),
        ],
        today=datetime(2026, 11, 1, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    # Later shard retires f1 (manual forget/merge) and f2 (subject archive).
    append_fact_archive_sync(
        str(char_dir),
        [
            _fact("f1", "old forgotten fact", arbitration_archived_at="2026-12-01T10:00:00"),
            _fact("f2", "old subject-archived fact", subject_archived_at="2026-12-01T10:00:00"),
        ],
        today=datetime(2026, 12, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )

    hybrid_recall._POOL_CACHE.clear()
    hybrid_recall._ARCHIVE_SHARD_CACHE.clear()
    loaded = await hybrid_recall._aload_archive_facts(fs, name)
    assert [row["id"] for row in loaded] == ["f3"]


@pytest.mark.asyncio
async def test_hybrid_recall_skips_corrupt_utf8_shard_while_loading_valid_shards(tmp_path):
    """A shard containing invalid UTF-8 bytes is skipped gracefully so healthy shards still participate in recall."""
    from memory import hybrid_recall

    fs, _cm = _make_fact_store(tmp_path)
    name = "CorruptUtf8"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    append_fact_archive_sync(
        str(char_dir),
        [_fact("ok1", "healthy archived memory")],
        today=datetime(2026, 11, 2, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    bad_shard = char_dir / "fact_archive" / "2026-11-03_deadbeef.json"
    bad_shard.write_bytes(b"\xff\xfe\xfdnot valid utf-8")

    hybrid_recall._POOL_CACHE.clear()
    hybrid_recall._ARCHIVE_SHARD_CACHE.clear()
    loaded = await hybrid_recall._aload_archive_facts(fs, name)
    assert [row["id"] for row in loaded] == ["ok1"]


@pytest.mark.asyncio
async def test_cold_migration_strips_older_unmarked_shard_copies_of_newly_cold_identities(tmp_path):
    """``_migrate_cold_rows_locked`` strips BOTH the newer retirement-marked copy AND older unmarked shard copies."""
    from memory import hybrid_recall
    from memory.facts import cold_store

    fs, _cm = _make_fact_store(tmp_path)
    name = "ColdMigrationDedup"
    char_dir = Path(fs._character_dir(name))
    char_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(str(char_dir / "facts.json"), [], indent=2, ensure_ascii=False)

    # Older shard has an unmarked copy of f1 (from an interrupted archive-first commit) plus f2.
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f1", "forgotten fact copy"), _fact("f2", "surviving archived fact")],
        today=datetime(2026, 11, 1, 9, 0, 0),
        identity_fn=_fact_scoped_identity,
    )
    # Newer shard has f1 stamped with arbitration_archived_at (e.g. manual forget/merge on a later day).
    append_fact_archive_sync(
        str(char_dir),
        [_fact("f1", "forgotten fact copy", arbitration_archived_at="2026-12-01T10:00:00")],
        today=datetime(2026, 12, 1, 10, 0, 0),
        identity_fn=_fact_scoped_identity,
    )

    with fs._get_lock(name):
        moved = fs._migrate_cold_rows_locked(name)
    assert moved is not None and moved >= 2

    # f1 is moved to cold store; zero copies of f1 remain in searchable shards (only f2 survives).
    assert [row["id"] for row in cold_store.read_full(str(char_dir))] == ["f1"]
    remaining = read_fact_archive_sync(str(char_dir), strict=True)
    assert [row["id"] for row in remaining] == ["f2"]

    hybrid_recall._POOL_CACHE.clear()
    hybrid_recall._ARCHIVE_SHARD_CACHE.clear()
    recalled = await hybrid_recall._aload_archive_facts(fs, name)
    assert [row["id"] for row in recalled] == ["f2"]
