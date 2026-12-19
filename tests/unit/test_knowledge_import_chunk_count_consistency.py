"""Reject a commit when token-fit planning changes after capacity checks."""

import pytest

from services.knowledge.models import decode_pack_bytes
from services.knowledge.service import KnowledgeService
from services.knowledge.store import count_pack_chunks
from tests.knowledge_archive_fixtures import _prepare_export_vectors
from tests.knowledge_helpers import _stop_automatic_indexer
from tests.knowledge_fixtures import _finished, _import, _pack, _raw


pytestmark = pytest.mark.unit


@pytest.fixture
async def service(tmp_path):
    value = KnowledgeService(tmp_path)
    await value.start()
    try:
        await _stop_automatic_indexer(value)
        yield value
    finally:
        await value.stop()


@pytest.mark.parametrize("installed", [False, True])
@pytest.mark.parametrize("count_limit,write_limit", [(5000, 100), (100, 5000)])
async def test_changed_fit_cannot_publish_a_different_chunk_count(service, monkeypatch, installed, count_limit, write_limit):
    from services.knowledge import service as module

    pack_id = "imp.chunk-plan"
    if installed:
        await _import(service, _pack(pack_id, entries=[{"title": "Old", "content": "Retained original reference."}]))
        _prepare_export_vectors(service, pack_id)
        model_id = service.embedder.model_id()
        vectors = service._store.vectors_for_pack(pack_id, model_id)
        assert vectors
    previous = service._registry.packs.get(pack_id)
    registry_path = service.root / "registry.json"
    registry_bytes = registry_path.read_bytes() if registry_path.exists() else None
    original = (service.root / "packs" / previous.file_name).read_bytes() if previous else None
    raw = _raw(_pack(pack_id, entries=[{"title": "Changing", "content": "Mountain reference " * 45}]))
    limit = [count_limit]

    def fit(text):
        return len(text) <= limit[0]

    monkeypatch.setattr(service, "_chunk_fit", lambda: fit)
    planned = count_pack_chunks(decode_pack_bytes(raw), fit=fit)
    # In the growth case even the existing per-pack limit is crossed by the
    # changed tokenizer; that must never become an accepted low-count record.
    monkeypatch.setattr(module, "MAX_CHUNKS_PER_PACK", planned)
    replace_pack = service._store.replace_pack
    attempts = []

    def tokenizer_changes_before_write(pack, **kwargs):
        if pack.entries[0].title == "Changing":
            limit[0] = write_limit
            attempts.append(count_pack_chunks(pack, fit=fit))
        return replace_pack(pack, **kwargs)

    with monkeypatch.context() as faults:
        faults.setattr(service._store, "replace_pack", tokenizer_changes_before_write)
        failed = await _finished(service, await service.import_pack(raw))

    assert len(attempts) == 1 and attempts[0] != planned
    assert failed["state"] == "failed", failed
    assert failed["reason"] == "knowledge_error"
    assert (registry_path.read_bytes() if registry_path.exists() else None) == registry_bytes
    assert service._registry.packs.get(pack_id) == previous
    versions = service._store.pack_versions()
    if previous:
        assert versions[pack_id] == previous.pack_sha256
        # Rebuilding the old pack after a bad commit loses its local vectors.
        assert service._store.vectors_for_pack(pack_id, model_id) == vectors
        assert (service.root / "packs" / previous.file_name).read_bytes() == original
        assert (await service.import_pack(original)).get("unchanged") is True
    else:
        assert pack_id not in versions
    assert not service._jobs[failed["job_id"]].committed

    # Retry the same frozen input with a stable tokenizer. The commit-gate
    # flag of the failed job cannot make its new retry spuriously active.
    limit[0] = count_limit
    repaired = await _finished(service, await service.retry_job(failed["job_id"]))
    assert repaired["state"] == "active", repaired
    assert service._registry.packs[pack_id].chunks == service._store.chunk_stats(None)[pack_id]["total"] == planned


@pytest.mark.parametrize("token_limit", [None, 100])
async def test_stable_chunk_plan_still_commits_and_reimports_unchanged(service, monkeypatch, token_limit):
    if token_limit is not None:
        monkeypatch.setattr(service, "_chunk_fit", lambda: lambda text: len(text) <= token_limit)
    raw = _raw(_pack("imp.stable-plan", entries=[{"title": "Stable", "content": "Coastal reference " * 45}]))
    active = await _finished(service, await service.import_pack(raw))
    assert active["state"] == "active"
    record = service._registry.packs["imp.stable-plan"]
    assert record.chunks == service._store.chunk_stats(None)[record.pack_id]["total"] > 0
    assert (await service.import_pack(raw)).get("unchanged") is True


@pytest.mark.parametrize("scenario", ["startup", "rollback", "replan"])
@pytest.mark.parametrize("count_limit,write_limit", [(5000, 100), (100, 5000)])
async def test_rebuild_uses_only_the_budgeted_count(service, monkeypatch, scenario, count_limit, write_limit):
    from services.knowledge import service as module
    from services.knowledge.models import KnowledgePackError

    pack_id = "imp.rebuild"
    payload = _pack(pack_id, entries=[{"title": "Coastal", "content": "Mountain reference " * 45}])
    await _import(service, payload)
    record = service._registry.packs[pack_id]
    limit = [count_limit]

    def fit(text):
        return len(text) <= limit[0]

    monkeypatch.setattr(service, "_chunk_fit", lambda: fit)
    pack = decode_pack_bytes(_raw(payload))
    planned = count_pack_chunks(pack, fit=fit)
    monkeypatch.setattr(module, "MAX_CHUNKS_PER_PACK", planned)
    if scenario == "startup":
        with service._store._write() as conn:
            conn.execute("DELETE FROM entries_fts")

    def rows():
        with service._store._read() as conn:
            return [tuple(row) for row in conn.execute("SELECT id, text_hash FROM chunks ORDER BY id")]

    before = rows()
    registry = (service.root / "registry.json").read_bytes()
    replace_pack = service._store.replace_pack
    attempts = []

    def change_fit(value, **kwargs):
        limit[0] = write_limit
        attempts.append(count_pack_chunks(value, fit=fit))
        return replace_pack(value, **kwargs)

    monkeypatch.setattr(service._store, "replace_pack", change_fit)
    if scenario == "replan":
        with pytest.raises(KnowledgePackError, match="chunk_count_mismatch"):
            await service._replan_vector_inputs([pack_id])
    elif scenario == "rollback":
        await service._thread(service._restore_index_blocking, pack_id, record)
        assert service._pending_chunk_reconcile
    else:
        broken, reconciled, defer_guide_upgrade = await service._thread(service._reconcile_blocking, service._registry)
        assert not defer_guide_upgrade
        assert pack_id in broken and reconciled.packs[pack_id] == record
    assert len(attempts) == 1 and attempts[0] != planned
    assert rows() == before
    assert (service.root / "registry.json").read_bytes() == registry
