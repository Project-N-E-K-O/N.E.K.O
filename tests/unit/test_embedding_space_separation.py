# -*- coding: utf-8 -*-
"""Vectors of two model ids are never compared (issue #4489).

After the Query/Document prefixes, vectors stamped with the old id and the new
id live in different spaces even at the same dimension. Star map and the
imprint duplicate scan read stored vectors directly, so they must keep the two
apart; the embedding worker must re-embed archived facts too.
All data here is synthetic.
"""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

np = pytest.importorskip("numpy")

from memory._embeddings.schema import (  # noqa: E402
    embedding_text_sha256,
    encode_vector_fp16,
    is_cached_embedding_valid,
)

OLD_ID = "local-text-retrieval-v1-4d-int8-mlen1024"
NEW_ID = f"{OLD_ID}-qdprefix1"


def _vec(values) -> str:
    return base64.b64encode(np.asarray(values, dtype=np.float16).tobytes()).decode("ascii")


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ── star map ─────────────────────────────────────────────────────────


def test_star_map_uses_one_model_id_only(tmp_path):
    from memory.analytics.star_map import build_star_map

    char_dir = tmp_path / "猫"
    facts = [
        {"id": f"new_{i}", "entity": "master", "text": f"新条目 {i}",
         "embedding": _vec([1.0, 0.01 * i, 0.0, 0.0]), "embedding_model_id": NEW_ID}
        for i in range(16)
    ] + [
        # Identical direction to the new ones: if mixed in, they would land in
        # the same cluster and count as embedded.
        {"id": f"old_{i}", "entity": "master", "text": f"旧条目 {i}",
         "embedding": _vec([1.0, 0.01 * i, 0.0, 0.0]), "embedding_model_id": OLD_ID}
        for i in range(5)
    ]
    _write(char_dir / "facts.json", facts)

    result = build_star_map("猫", memory_dir=tmp_path)

    assert result["embedded_count"] == 16
    assert {p["id"] for p in result["points"]} == {f"new_{i}" for i in range(16)}


def test_star_map_related_memories_compare_only_the_same_model_id(tmp_path):
    from memory.analytics.star_map import find_related_memories

    char_dir = tmp_path / "猫"
    _write(char_dir / "facts.json", [
        {"id": "target", "entity": "master", "text": "喜欢拿铁",
         "embedding": _vec([1.0, 0.0, 0.0, 0.0]), "embedding_model_id": NEW_ID},
        {"id": "same_space", "entity": "master", "text": "爱喝咖啡",
         "embedding": _vec([0.95, 0.05, 0.0, 0.0]), "embedding_model_id": NEW_ID},
        {"id": "old_space", "entity": "master", "text": "周末去爬山",
         "embedding": _vec([1.0, 0.0, 0.0, 0.0]), "embedding_model_id": OLD_ID},
    ])

    related = find_related_memories(
        "猫", kind="fact", entry_id="target", text="喜欢拿铁", memory_dir=tmp_path,
    )

    assert [(r["id"], r.get("method")) for r in related if r.get("method") == "embedding"] == [
        ("same_space", "embedding"),
    ]
    assert "old_space" not in {r["id"] for r in related}


# ── imprint duplicate scan ───────────────────────────────────────────


def test_imprint_duplicate_scan_does_not_pair_vectors_of_two_model_ids():
    from memory.analytics.imprint import _find_near_duplicates, _inspect_embeddings

    same = _vec([1.0, 0.0, 0.0, 0.0])

    def _fact(fid, text, model_id):
        return ("fact", {
            "id": fid, "entity": "master", "text": text, "embedding": same,
            "embedding_text_sha256": embedding_text_sha256(text), "embedding_model_id": model_id,
        })

    audit = _inspect_embeddings([
        _fact("a", "喜欢猫", NEW_ID),
        _fact("b", "养了一只狗", NEW_ID),
        _fact("c", "住在海边", OLD_ID),
    ])
    pairs = _find_near_duplicates(audit["_decoded"], [])

    assert [(p["a_id"], p["b_id"]) for p in pairs] == [("a", "b")]


# ── embedding worker re-embeds archived facts ────────────────────────


class _Service:
    def __init__(self, model_id: str) -> None:
        self._model_id = model_id
        self.calls: list[tuple[list[str], object]] = []

    def is_available(self) -> bool:
        return True

    def is_disabled(self) -> bool:
        return False

    def model_id(self):
        return self._model_id

    async def embed_batch(self, texts, *, purpose):
        self.calls.append((list(texts), purpose))
        return [[0.5, 0.5, 0.5, 0.5] for _ in texts]


@pytest.fixture
def fact_store(tmp_path, monkeypatch):
    from unittest.mock import patch

    from memory.facts import FactStore

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    with patch("memory.facts.get_config_manager", return_value=cm):
        fs = FactStore()
    fs._config_manager = cm
    monkeypatch.setattr("memory.facts.assert_cloudsave_writable", lambda *a, **k: None, raising=False)
    return fs


def _stamped(text: str, model_id: str) -> dict:
    return {
        "embedding": encode_vector_fp16([0.5, 0.5, 0.5, 0.5]),
        "embedding_text_sha256": embedding_text_sha256(text),
        "embedding_model_id": model_id,
    }


@pytest.mark.asyncio
async def test_worker_re_embeds_archived_facts_after_the_model_id_changes(fact_store, tmp_path):
    from memory.archive_shards import append_fact_archive_sync, read_fact_archive_sync
    from memory.embedding_worker import EmbeddingWarmupWorker

    name = "猫"
    char_dir = fact_store._character_dir(name)
    archived = [
        {"id": "a1", "entity": "master", "text": "去年夏天去了海边", "absorbed": True,
         "archived_at": "2026-01-01T00:00:00", **_stamped("去年夏天去了海边", OLD_ID)},
        {"id": "a2", "entity": "master", "text": "小时候养过金鱼", "absorbed": True,
         "archived_at": "2026-01-01T00:00:00"},
        {"id": "a3", "entity": "master", "text": "已经是新向量", "absorbed": True,
         "archived_at": "2026-01-01T00:00:00", **_stamped("已经是新向量", NEW_ID)},
    ]
    append_fact_archive_sync(char_dir, archived)
    _write(Path(fact_store._facts_path(name)), [])

    service = _Service(NEW_ID)
    worker = EmbeddingWarmupWorker(
        get_persona_manager=lambda: _EmptyOwner(),
        get_reflection_engine=lambda: _EmptyOwner(),
        get_fact_store=lambda: fact_store,
        get_character_names=lambda: [name],
        warmup_delay_seconds=0,
    )
    worker._service = service

    # The real collect: persona / reflection / active facts are empty, so
    # all the work comes from the archive store.
    processed = await worker._sweep_once()

    assert processed == 2
    assert service.calls and all(purpose.value == "document" for _texts, purpose in service.calls)
    assert sorted(t for texts, _p in service.calls for t in texts) == ["去年夏天去了海边", "小时候养过金鱼"]
    rows = {row["id"]: row for row in read_fact_archive_sync(char_dir, strict=True)}
    for fid in ("a1", "a2", "a3"):
        assert is_cached_embedding_valid(rows[fid], rows[fid]["text"], NEW_ID), fid

    # Nothing stale left: the next collect does not even re-read the archive.
    service.calls.clear()
    assert await worker._sweep_once() == 0
    assert service.calls == []
    assert worker._clean_fact_archives[name][0] == NEW_ID


@pytest.mark.asyncio
async def test_archived_backlog_skips_cold_rows_and_honours_budget(fact_store):
    from memory.archive_shards import append_fact_archive_sync
    from memory.facts._shared import _COLD_MARKERS

    name = "猫"
    char_dir = fact_store._character_dir(name)
    rows = [
        {"id": f"a{i}", "entity": "master", "text": f"旧事 {i}", "archived_at": "2026-01-01T00:00:00"}
        for i in range(5)
    ]
    rows[0][_COLD_MARKERS[0]] = "2026-01-02T00:00:00"
    append_fact_archive_sync(char_dir, rows)

    texts, signature = await fact_store.aarchived_embedding_backlog(name, NEW_ID, 3)
    assert signature
    assert len(texts) == 3

    all_texts, _ = await fact_store.aarchived_embedding_backlog(name, NEW_ID, 100)
    assert sorted(all_texts) == [f"旧事 {i}" for i in range(1, 5)]
    # Unchanged files and a clean mark: nothing is read.
    assert await fact_store.aarchived_embedding_backlog(name, NEW_ID, 100, clean_signature=signature) == (
        [], signature,
    )


@pytest.mark.asyncio
async def test_a_changed_shard_is_read_again_even_when_the_newest_mtime_stays(fact_store):
    """The clean mark covers every file's version, not just the newest mtime."""
    import os

    from memory.archive_shards import append_fact_archive_sync, fact_archive_file_paths
    from datetime import datetime

    name = "猫"
    char_dir = fact_store._character_dir(name)
    append_fact_archive_sync(char_dir, [
        {"id": "a1", "entity": "master", "text": "旧事一", "archived_at": "2026-01-01T00:00:00",
         **_stamped("旧事一", NEW_ID)},
    ], today=datetime(2026, 1, 1))
    append_fact_archive_sync(char_dir, [
        {"id": "a2", "entity": "master", "text": "旧事二", "archived_at": "2026-02-01T00:00:00",
         **_stamped("旧事二", NEW_ID)},
    ], today=datetime(2026, 2, 1))
    older, newer = sorted(fact_archive_file_paths(char_dir))
    os.utime(older, ns=(100_000_000_000, 100_000_000_000))
    os.utime(newer, ns=(200_000_000_000, 200_000_000_000))
    texts, clean = await fact_store.aarchived_embedding_backlog(name, NEW_ID, 10)
    assert texts == []

    # The older shard is rewritten with a stale row; its mtime stays below the newest one.
    rows = json.loads(Path(older).read_text(encoding="utf-8"))
    rows[0]["embedding_model_id"] = OLD_ID
    Path(older).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    os.utime(older, ns=(150_000_000_000, 150_000_000_000))

    texts, _ = await fact_store.aarchived_embedding_backlog(name, NEW_ID, 10, clean_signature=clean)
    assert texts == ["旧事一"]


@pytest.mark.asyncio
async def test_an_unreadable_shard_fails_the_collect_and_is_not_marked_clean(fact_store):
    from memory.archive_shards import append_fact_archive_sync, fact_archive_file_paths
    from memory.embedding_worker import EmbeddingWarmupWorker

    name = "猫"
    char_dir = fact_store._character_dir(name)
    append_fact_archive_sync(char_dir, [
        {"id": "a1", "entity": "master", "text": "旧事", "archived_at": "2026-01-01T00:00:00"},
    ])
    (shard,) = fact_archive_file_paths(char_dir)
    good = Path(shard).read_bytes()
    Path(shard).write_bytes(b"{ not json")

    with pytest.raises(RuntimeError):
        await fact_store.aarchived_embedding_backlog(name, NEW_ID, 10)
    worker = EmbeddingWarmupWorker(
        get_persona_manager=lambda: _EmptyOwner(),
        get_reflection_engine=lambda: _EmptyOwner(),
        get_fact_store=lambda: fact_store,
        get_character_names=lambda: [name],
        warmup_delay_seconds=0,
    )
    worker._service = _Service(NEW_ID)
    assert await worker._load_stale_texts(name, "fact_archive", 10) == []
    assert name not in worker._clean_fact_archives

    # Readable again (same bytes, so possibly the same size): the next collect reads it.
    Path(shard).write_bytes(good)
    assert await worker._load_stale_texts(name, "fact_archive", 10) == ["旧事"]


class _EmptyOwner:
    """Persona manager / reflection engine with nothing stored."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    def _get_alock(self, _name):
        return self._lock

    async def _aensure_persona_locked(self, _name):
        return {}

    async def _aload_reflections_full(self, _name):
        return []


@pytest.mark.asyncio
async def test_archived_embeddings_are_not_read_or_written_during_long_term_recovery(fact_store):
    from memory.archive_shards import append_fact_archive_sync, read_fact_archive_sync
    from memory.long_term_sync import JOURNAL, LongTermMemoryRecoveryRequired

    name = "猫"
    char_dir = fact_store._character_dir(name)
    append_fact_archive_sync(char_dir, [
        {"id": "a1", "entity": "master", "text": "旧事", "archived_at": "2026-01-01T00:00:00"},
    ])
    # An open journal: a long-term snapshot is being applied to these files.
    (Path(char_dir) / JOURNAL).write_text(json.dumps({"phase": "applying"}), encoding="utf-8")

    with pytest.raises(LongTermMemoryRecoveryRequired):
        await fact_store.aarchived_embedding_backlog(name, NEW_ID, 10)
    with pytest.raises(LongTermMemoryRecoveryRequired):
        await fact_store.aapply_archived_embeddings(name, {"旧事": [0.5, 0.5, 0.5, 0.5]}, NEW_ID, 1)
    assert "embedding" not in read_fact_archive_sync(char_dir, strict=True)[0]


def test_nekobox_reads_the_product_prefix_marker():
    """The evaluation cannot import the product; its copy of the marker must stay equal."""
    from memory._embeddings.schema import MEMORY_PREFIX_MARKER, _PURPOSE_PREFIXES, EmbeddingPurpose
    from tests.nekobox.evals import vectors

    assert vectors.PREFIXED_MODEL_ID_SUFFIX == f"-{MEMORY_PREFIX_MARKER}"
    assert vectors.DOCUMENT_PREFIX == _PURPOSE_PREFIXES[EmbeddingPurpose.DOCUMENT]


@pytest.mark.asyncio
async def test_rows_sharing_a_text_are_all_stamped_in_one_pass(fact_store):
    """The budget counts distinct texts: 64 rows worded A plus one B take one pass, not 33."""
    from memory.archive_shards import append_fact_archive_sync, read_fact_archive_sync
    from memory.embedding_worker import EmbeddingWarmupWorker

    name = "猫"
    char_dir = fact_store._character_dir(name)
    rows = [{"id": f"a{i}", "entity": "master", "text": "同一句话", "archived_at": "2026-01-01T00:00:00"}
            for i in range(64)]
    rows.append({"id": "b", "entity": "master", "text": "另一句话", "archived_at": "2026-01-01T00:00:00"})
    append_fact_archive_sync(char_dir, rows)
    service = _Service(NEW_ID)
    worker = EmbeddingWarmupWorker(
        get_persona_manager=lambda: _EmptyOwner(),
        get_reflection_engine=lambda: _EmptyOwner(),
        get_fact_store=lambda: fact_store,
        get_character_names=lambda: [name],
        warmup_delay_seconds=0,
    )
    worker._service = service

    assert await worker._sweep_once() == 65
    assert [sorted(texts) for texts, _p in service.calls] == [["另一句话", "同一句话"]]
    stored = read_fact_archive_sync(char_dir, strict=True)
    assert all(is_cached_embedding_valid(row, row["text"], NEW_ID) for row in stored)
    # The limit still bounds the distinct texts one apply may use.
    assert await fact_store.aapply_archived_embeddings(name, {"x": [0.5] * 4}, NEW_ID, 0) == 0


def test_imprint_counts_vectors_of_an_older_model_id_as_stale():
    from memory.analytics.imprint import _inspect_embeddings

    def _fact(fid, text, model_id):
        return ("fact", {
            "id": fid, "entity": "master", "text": text, "embedding": _vec([1.0, 0.0, 0.0, 0.0]),
            "embedding_text_sha256": embedding_text_sha256(text), "embedding_model_id": model_id,
        })

    items = [_fact("a", "喜欢猫", NEW_ID), _fact("b", "养了狗", OLD_ID), _fact("c", "住海边", OLD_ID)]
    audit = _inspect_embeddings(items, NEW_ID)
    assert audit["stale"] == 2 and [row[2] for row in audit["_decoded"]] == ["a"]
    # Before the model is ready the current id is unknown: text fingerprints only.
    assert _inspect_embeddings(items)["stale"] == 0
