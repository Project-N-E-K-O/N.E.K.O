"""Knowledge-pack vector specifications v1 and v2.

v1 packages, made before the input prefixes, carry the raw model id; v2
packages carry the prefixed id memory uses. Both install. A v2 encoder never
uses v1 packaged vectors: their text is installed and the vectors are
recomputed locally. Only v2 is exported.
"""

from __future__ import annotations

import struct

import pytest

from services.knowledge.archive import export_archive
from services.knowledge.chunking import derive_chunks
from services.knowledge.models import KnowledgePackError, parse_pack
from services.knowledge.service import KnowledgeService
from services.knowledge.store import KnowledgeStore
from tests.knowledge_archive_fixtures import _PackageEmbedder, make_archive, specification, v1_specification
from tests.knowledge_fixtures import _finished, _manual_index, _pack
from utils import knowledge_package as package

pytestmark = pytest.mark.unit


def test_both_specifications_pass_the_package_check():
    assert package.validate_specification(specification())["model_id"].endswith("-qdprefix1")
    assert package.validate_specification(specification())["processing_version"] == package.PROCESSING_VERSION
    assert package.validate_specification(v1_specification())["processing_version"] == package.PROCESSING_VERSION_V1


@pytest.mark.parametrize(
    "spec, reason",
    [
        # Each processing version names its own id; one never passes for the other.
        ({**v1_specification(), "model_id": specification()["model_id"]}, "package_embedding_identity_mismatch"),
        ({**specification(), "model_id": v1_specification()["model_id"]}, "package_embedding_identity_mismatch"),
        ({**specification(), "processing_version": "neko-onnx-last-token-truncate-l2-v3"},
         "package_unsupported_embedding_spec"),
        # Any JSON value may stand there in an uploaded manifest.
        ({**specification(), "processing_version": []}, "package_unsupported_embedding_spec"),
        ({**specification(), "processing_version": {}}, "package_unsupported_embedding_spec"),
        ({**specification(), "processing_version": None}, "package_unsupported_embedding_spec"),
    ],
)
def test_an_id_must_match_its_processing_version(spec, reason):
    with pytest.raises(package.PackageError) as caught:
        package.validate_specification(spec)
    assert caught.value.reason == reason


def test_vectors_never_cross_the_two_specifications():
    assert package.compatible_dimension(v1_specification(), specification()) is None
    assert package.compatible_dimension(specification(), v1_specification()) is None
    # Within one version only the dimension may differ, as before.
    assert package.compatible_dimension(specification(64), specification(128)) == 64


class _Recomputing(_PackageEmbedder):
    """A v2 encoder that records the card texts it embeds."""

    def __init__(self):
        self.documents: list[str] = []

    async def embed_documents(self, texts):
        self.documents.extend(texts)
        return [[1.0] + [0.0] * 63 for _ in texts]


async def test_a_v1_package_installs_its_text_and_its_vectors_are_recomputed(tmp_path):
    embedder = _Recomputing()
    service = KnowledgeService(tmp_path / "installed", embedder=embedder)
    await service.start()
    await _manual_index(service)
    try:
        def made_before_the_prefixes(manifest, members):
            manifest["embedding_spec"] = v1_specification()

        imported = await service.import_pack(make_archive(tmp_path / "v1.zip", mutate=made_before_the_prefixes))
        assert (await _finished(service, imported))["state"] == "active"
        current, old = specification()["model_id"], v1_specification()["model_id"]
        # The packaged vectors were not taken, under either id.
        assert service._store.vectors_for_pack("imp.example", current) == []
        assert service._store.vectors_for_pack("imp.example", old) == []
        assert embedder.documents == []
        await service._indexer._index_round()
        assert embedder.documents == ["Example\nA violet lighthouse marks the coast."]
        assert len(service._store.vectors_for_pack("imp.example", current)) == 1
        result = await service.query(query="violet lighthouse")
        assert result["result"] == "matched"
    finally:
        await service.stop()


async def test_a_v2_package_installs_with_its_own_vectors(tmp_path):
    embedder = _Recomputing()
    service = KnowledgeService(tmp_path / "installed", embedder=embedder)
    await service.start()
    await _manual_index(service)
    try:
        imported = await service.import_pack(make_archive(tmp_path / "v2.zip"))
        assert (await _finished(service, imported))["state"] == "active"
        assert len(service._store.vectors_for_pack("imp.example", specification()["model_id"])) == 1
        await service._indexer._index_round()
        assert embedder.documents == []
    finally:
        await service.stop()


@pytest.mark.parametrize("spec, ready", [(v1_specification(), 0), (specification(), 1)])
def test_complete_vectors_are_offered_for_export_only_in_the_current_specification(tmp_path, spec, ready):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.initialize()
    store.replace_pack(parse_pack(_pack()), pack_sha256="0" * 64)
    pending = store.pending_chunks(model_id=spec["model_id"], pack_ids=["demo-memes"], limit=100)
    vector = struct.pack("<64f", 1.0, *([0.0] * 63))
    stored, failed = store.store_vectors(
        model_id=spec["model_id"], rows=[(chunk_id, text_hash, vector) for chunk_id, text_hash, _ in pending],
        specification=spec,
    )
    assert stored == len(pending) > 0 and failed == 0
    # Readiness does not depend on the loaded encoder: no model id is passed.
    assert store.chunk_stats(None, include_export_readiness=True)["demo-memes"]["export_ready"] == ready


def test_only_the_current_specification_is_exported(tmp_path):
    payload = package.validate_package(make_archive(tmp_path / "source.zip")).pack
    entry = parse_pack(payload).entries[0]
    rows = [{"entry_title": entry.title, "chunk_index": chunk.chunk_index, "text_hash": chunk.text_hash,
             "embedding_text": chunk.embed_text, "vector": struct.pack("<64f", 1.0, *([0.0] * 63))}
            for chunk in derive_chunks(entry)]
    output = tmp_path / "artifacts"
    # Vectors stored before an upgrade are not exported until recomputed.
    with pytest.raises(KnowledgePackError, match="vectors_not_ready"):
        export_archive(output, payload, specification=v1_specification(), vectors=rows)
    assert not list(output.glob("*.zip"))
    result = export_archive(output, payload, specification=specification(), vectors=rows)
    exported = package.validate_package(output / (result["sha256"] + package.PACKAGE_SUFFIX))
    assert exported.manifest["embedding_spec"]["processing_version"] == package.PROCESSING_VERSION
