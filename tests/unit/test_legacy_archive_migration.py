"""Legacy archive migration must be safe even after a partial first attempt."""

import json
from collections import Counter
from pathlib import Path

import pytest

from memory import archive_shards as shards
from memory.facts._shared import _fact_scoped_identity
from memory.scopes import MemorySubject
from utils.file_utils import atomic_write_json


def _rows(folder):
    return [
        row
        for filename, _, _ in shards._list_shard_files(str(folder))
        for row in json.loads((folder / filename).read_text(encoding="utf-8"))
    ]


def _copies(rows):
    return Counter(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in rows)


@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("stop", ["second_shard", "sentinel"])
def test_interrupted_migration_reuses_only_exact_committed_copies(tmp_path, monkeypatch, kind, stop):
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
        {"text": "no id or date"},
    ]
    atomic_write_json(flat, rows)
    original = flat.read_bytes()
    monkeypatch.setattr(shards, "ARCHIVE_FILE_MAX_ENTRIES", 2)

    def migrate():
        if kind == "fact":
            return shards.migrate_fact_archive_to_shards_sync(str(tmp_path))
        return shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder))

    writes = 0

    def interrupt(path, data, **kwargs):
        nonlocal writes
        writes += 1
        if (stop == "sentinel" and Path(path) == sentinel) or (stop == "second_shard" and writes == 2):
            raise OSError("simulated disk full")
        atomic_write_json(path, data, **kwargs)

    with monkeypatch.context() as fail:
        fail.setattr(shards, "atomic_write_json", interrupt)
        with pytest.raises(OSError, match="disk full"):
            migrate()

    assert flat.read_bytes() == original and not sentinel.exists()
    written = {path: path.read_bytes() for path in folder.glob("*.json")}
    assert written
    # A live archive may have gained an unrelated row before the retry.
    extra = {"id": "other", "text": "kept"}
    atomic_write_json(folder / "2025-01-01_aaaaaaaa.json", [extra])
    migrated, count, created = migrate()
    assert migrated and count == len(rows)
    assert created == len(list(folder.glob("*.json"))) - len(written) - 1
    assert all(path.read_bytes() == content for path, content in written.items())
    assert _copies(_rows(folder)) == _copies([*rows, extra])
    assert not flat.exists() and sentinel.exists()
    assert migrate() == (False, 0, 0)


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
    assert shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 2, 1)
    assert _copies(_rows(folder)) == _copies([row, other])
