"""Unconfirmed legacy fact archives cannot put erased rows back in recall."""

from __future__ import annotations

import builtins
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from memory import archive_shards as shards
from memory import hybrid_recall
from memory.scopes import MemorySubject
from tests.unit.test_cloudsave_fact_archive_import import NAME, _files, _store
from tests.unit.test_cloudsave_receipt_unavailable import _deny_receipt
from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
from utils.file_utils import atomic_write_json


pytestmark = pytest.mark.unit
SUBJECT = MemorySubject.participant("qq", "1001")


def _fact(key):
    return {
        "id": key,
        "entity": SUBJECT.kind,
        "text": f"walnut {key}",
        "created_at": "2026-01-10T11:20:00",
        "importance": 7,
        "absorbed": True,
        "signal_processed": True,
        **SUBJECT.as_entry_fields(),
    }


async def _forget_after_migration(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name=NAME)
    fs = _store(cm)
    directory = Path(cm.memory_dir) / NAME
    flat = directory / "facts_archive.json"
    atomic_write_json(directory / "facts.json", [])
    atomic_write_json(flat, [_fact("old")])
    assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["old"]

    remove = os.remove

    def retain_source(path, *args, **kwargs):
        if Path(path) == flat:
            raise PermissionError("input still open")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as migrating:
        migrating.setattr(shards.os, "remove", retain_source)
        assert shards.migrate_fact_archive_to_shards_sync(str(directory)) == (True, 1, 1)
    assert await fs.aforget_subject(NAME, SUBJECT) == {"facts": 0, "facts_archive": 1}
    await fs.afinalize_subject_forget(NAME, SUBJECT)
    assert await fs.asubject_forget_cutoff(NAME, SUBJECT)
    assert flat.is_file() and not shards.fact_archive_shard_paths(str(directory))
    return fs, flat, directory / "fact_archive" / shards.MIGRATION_SENTINEL_FILENAME


@pytest.mark.asyncio
async def test_busy_receipt_never_reveals_forgotten_fact_in_query_memory(tmp_path, monkeypatch):
    from app.memory_server import routes

    fs, flat, marker = await _forget_after_migration(tmp_path, monkeypatch)
    monkeypatch.setattr(routes.runtime, "fact_store", fs)
    monkeypatch.setattr(routes.runtime, "_config_manager", fs._config_manager)
    monkeypatch.setattr(routes.runtime, "reflection_engine", SimpleNamespace(aload_reflections=AsyncMock(return_value=[])))

    async def recall(expected):
        for query in ({"time": "2026-01-10"}, {"query": "walnut"}):
            request = routes.QueryMemoryRequest(**query, language="en", subjects=[SUBJECT.as_entry_fields()])
            response = await routes.query_memory(NAME, request)
            assert [r["id"] for r in response["results"]] == expected
        assert [r["id"] for r in await fs.aload_facts_full(NAME)] == expected

    await recall([])
    shards.append_fact_archive_sync(str(flat.parent), [_fact("current")])
    before = _files(flat.parent)
    with monkeypatch.context() as busy:
        _deny_receipt(busy, marker)
        await recall(["current"])
    await recall(["current"])
    assert _files(flat.parent) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("with_shard", [False, True])
async def test_busy_receipt_defers_strict_work_but_keeps_healthy_shards(tmp_path, monkeypatch, with_shard):
    fs, flat, marker = await _forget_after_migration(tmp_path, monkeypatch)
    directory = str(flat.parent)
    expected = []
    if with_shard:
        shards.append_fact_archive_sync(directory, [_fact("current")])
        expected.append("current")
    before = _files(flat.parent)
    with monkeypatch.context() as busy:
        _deny_receipt(busy, marker)
        assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == expected
        assert [r["id"] for r in await fs.aload_facts_full(NAME)] == expected
        with pytest.raises(RuntimeError, match="retirement"):
            await fs.aload_facts_strict(NAME, include_archive=True)
        with pytest.raises(RuntimeError, match="retirement"):
            shards.read_fact_archive_sync(directory, strict=True)
        with pytest.raises(RuntimeError, match="retirement"):
            fs.archived_embedding_backlog(NAME, "model", 2)
        with fs._get_lock(NAME):
            assert fs._migrate_cold_rows_locked(NAME) is None
        with pytest.raises(OSError):
            shards.rewrite_fact_archive_sync(
                directory, lambda _: pytest.fail("unverified archive reached mutator"), strict=False,
            )
        with pytest.raises(RuntimeError, match="facts_archive unreadable"):
            await fs.aforget_subject(NAME, SUBJECT)
    assert _files(flat.parent) == before
    assert [r["id"] for r in await fs.aload_facts_strict(NAME, include_archive=True)] == expected

    # A real new legacy restore can arrive while the receipt is locked.
    with monkeypatch.context() as busy:
        _deny_receipt(busy, marker)
        atomic_write_json(flat, [_fact("new")])
        assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == expected
    assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["new", *expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("as_path", [True, False])
async def test_warm_legacy_cache_cannot_shadow_a_same_size_restore(tmp_path, monkeypatch, as_path):
    fs, flat, _ = await _forget_after_migration(tmp_path, monkeypatch)
    # No recall intervenes between the old flat read and the restored one.
    previous = flat.stat()
    atomic_write_json(flat, [_fact("new")])
    os.utime(flat, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert flat.stat().st_size == previous.st_size
    if as_path:
        monkeypatch.setattr(fs, "_facts_archive_path", lambda _: flat)
    assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["new"]
    assert str(flat) in hybrid_recall._POOL_CACHE and flat not in hybrid_recall._POOL_CACHE


@pytest.mark.asyncio
async def test_busy_archive_read_does_not_cache_partial_result(tmp_path, monkeypatch):
    fs, flat, _ = await _forget_after_migration(tmp_path, monkeypatch)
    atomic_write_json(flat, [_fact("new")])
    shards.append_fact_archive_sync(str(flat.parent), [_fact("current")])
    real_open = builtins.open

    def unavailable(path, *args, **kwargs):
        if path == str(flat):
            raise PermissionError("restored file busy")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as busy:
        busy.setattr(builtins, "open", unavailable)
        assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["current"]
    assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["new", "current"]


@pytest.mark.asyncio
async def test_corrupt_receipt_keeps_shards_readable_and_prevents_rewrite(tmp_path, monkeypatch):
    fs, flat, marker = await _forget_after_migration(tmp_path, monkeypatch)
    directory = str(flat.parent)
    shards.append_fact_archive_sync(directory, [_fact("current")])
    marker.write_bytes(b"old marker")
    before = _files(flat.parent)
    assert [r["id"] for r in await hybrid_recall._aload_archive_facts(fs, NAME)] == ["current"]
    assert [r["id"] for r in await fs.aload_facts_full(NAME)] == ["current"]
    with pytest.raises(RuntimeError, match="retirement"):
        await fs.aload_facts_strict(NAME, include_archive=True)
    with pytest.raises(OSError, match="Invalid archive migration receipt"):
        shards.rewrite_fact_archive_sync(directory, lambda _: pytest.fail("unverified archive reached mutator"))
    assert _files(flat.parent) == before
