# -*- coding: utf-8 -*-
"""Query/Document input prefixes and the two embedding ids (issue #4489).

The local retrieval model expects ``"Query: "`` before a search text and
``"Document: "`` before a stored entry. Memory now embeds with those prefixes
and stamps a new model id, so every vector stamped before reads as stale; the
knowledge adapter keeps the raw (unprefixed) algorithm and the old id, which
published packs and local indexes carry.

No native model is loaded: inference is replaced by a recorder of the exact
strings that would be tokenized.
"""
from __future__ import annotations

import ast
import os
import asyncio
import base64
import struct
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from memory import embeddings  # noqa: E402
from memory import embeddings_fallback  # noqa: E402
from memory._embeddings.schema import (  # noqa: E402
    MEMORY_PREFIX_MARKER,
    EmbeddingPurpose,
    build_memory_model_id,
    build_model_id,
    embedding_text_sha256,
    is_cached_embedding_valid,
    parse_dim_from_model_id,
)

REPO = Path(__file__).resolve().parents[2]
OLD_ID = "local-text-retrieval-v1-256d-int8-mlen1024"
NEW_ID = f"{OLD_ID}-{MEMORY_PREFIX_MARKER}"


def _ready_service(dim: int = 256, quantization: str = "int8"):
    """A READY service whose inference records the model inputs."""
    svc = object.__new__(embeddings.EmbeddingService)
    svc._state = embeddings.EmbeddingState.READY
    svc._dim = dim
    svc._quantization = quantization
    svc._profile_id = "local-text-retrieval-v1"
    svc._lifecycle_condition = asyncio.Condition()
    svc._active_operations = 0
    svc._closing = False
    svc.inputs = []

    def _infer(texts):
        svc.inputs.append(list(texts))
        return [[float(len(text))] for text in texts]

    svc._infer_blocking = _infer
    return svc


# ── prefixes per purpose ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("purpose", "prefix"),
    [
        (EmbeddingPurpose.DOCUMENT, "Document: "),
        (EmbeddingPurpose.QUERY, "Query: "),
        (EmbeddingPurpose.RAW, ""),
        ("document", "Document: "),
        ("query", "Query: "),
        ("raw", ""),
    ],
)
def test_embed_and_embed_batch_put_the_purpose_prefix_before_the_text(purpose, prefix):
    svc = _ready_service()

    single = asyncio.run(svc.embed("今天下雨了。", purpose=purpose))
    batch = asyncio.run(svc.embed_batch(["你好", "", "晚安。"], purpose=purpose))

    assert svc.inputs == [[prefix + "今天下雨了。"], [prefix + "你好", prefix + "晚安。"]]
    assert single is not None
    # Empty inputs keep their slot and are never sent to the model.
    assert batch[1] is None and batch[0] is not None and batch[2] is not None


def test_purpose_has_no_default_and_rejects_unknown_values():
    svc = _ready_service()
    with pytest.raises(TypeError):
        asyncio.run(svc.embed("x"))
    with pytest.raises(TypeError):
        asyncio.run(svc.embed_batch(["x"]))
    with pytest.raises(ValueError):
        asyncio.run(svc.embed("x", purpose="passage"))
    with pytest.raises(ValueError):
        asyncio.run(svc.embed_batch(["x"], purpose=None))
    assert svc.inputs == []


def test_fallback_service_mirrors_the_purpose_contract():
    stub = embeddings_fallback.get_embedding_service()
    assert asyncio.run(stub.embed("x", purpose=EmbeddingPurpose.QUERY)) is None
    assert asyncio.run(stub.embed_batch(["a", "b"], purpose=EmbeddingPurpose.DOCUMENT)) == [None, None]
    assert stub.model_id() is None
    with pytest.raises(TypeError):
        asyncio.run(stub.embed_batch(["a"]))
    with pytest.raises(ValueError):
        asyncio.run(stub.embed("a", purpose="passage"))


# ── the two ids ──────────────────────────────────────────────────────


def test_the_prefixed_and_raw_ids_differ_only_by_the_marker():
    svc = _ready_service()
    assert OLD_ID == build_model_id("local-text-retrieval-v1", 256, "int8", 1024)
    assert svc.model_id() == NEW_ID == build_memory_model_id("local-text-retrieval-v1", 256, "int8", 1024)
    assert parse_dim_from_model_id(NEW_ID) == 256
    assert parse_dim_from_model_id(OLD_ID) == 256
    assert parse_dim_from_model_id("local-text-retrieval-v1-64d-fp32-mlen1024-qdprefix1") == 64

    svc._state = embeddings.EmbeddingState.DISABLED
    assert svc.model_id() is None


def test_vectors_stamped_before_the_prefixes_read_as_stale():
    fake = base64.b64encode(struct.pack("<256e", *([0.0625] * 256))).decode()
    entry = {
        "embedding": fake,
        "embedding_text_sha256": embedding_text_sha256("你好"),
        "embedding_model_id": OLD_ID,
    }
    assert not is_cached_embedding_valid(entry, "你好", NEW_ID)
    assert embeddings.decode_valid_cached_embedding(entry, "你好", NEW_ID) is None
    assert is_cached_embedding_valid(dict(entry, embedding_model_id=NEW_ID), "你好", NEW_ID)


# ── knowledge cards take the document form and memory's id ───────────


def test_knowledge_adapter_embeds_cards_as_documents_and_what_searches_them_as_queries():
    from app.memory_server.knowledge_routes import _SharedEmbedder

    svc = _ready_service()
    shared = _SharedEmbedder(svc)

    assert shared.model_id() == NEW_ID
    asyncio.run(shared.embed("苹果"))
    asyncio.run(shared.embed_batch(["梨"]))
    asyncio.run(shared.embed_documents(["苹果", "香蕉"]))
    asyncio.run(shared.embed_query("苹果"))
    asyncio.run(shared.embed_queries(["晚安", "在吗"]))
    assert svc.inputs == [
        ["Document: 苹果"], ["Document: 梨"], ["Document: 苹果", "Document: 香蕉"],
        ["Query: 苹果"], ["Query: 晚安", "Query: 在吗"],
    ]


def test_knowledge_spec_carries_the_prefixed_id_and_passes_the_package_check(tmp_path, monkeypatch):
    from memory._embeddings import spec as spec_module
    from utils import knowledge_package

    profile = tmp_path / "local-text-retrieval-v1"
    (profile / "onnx").mkdir(parents=True)
    model = profile / "onnx" / "model_quantized.onnx"
    for path in (model, Path(str(model) + "_data"), profile / "tokenizer.json"):
        path.write_bytes(b"synthetic")
    svc = _ready_service()
    svc._model_file_path = lambda: str(model)
    svc._tokenizer_file_path = lambda: str(profile / "tokenizer.json")
    monkeypatch.setattr(spec_module, "_fingerprints", {})

    spec = spec_module.specification(svc, max_length=1024)

    assert spec is not None and spec["model_id"] == NEW_ID
    assert spec["processing_version"] == knowledge_package.PROCESSING_VERSION
    assert knowledge_package.validate_specification(spec)["model_id"] == NEW_ID


# ── every production call site states the purpose it needs ───────────

# file -> the purposes its embed / embed_batch calls use, in source order.
_EXPECTED_CALL_PURPOSES = {
    "memory/embedding_worker.py": ["DOCUMENT"],
    "app/memory_server/legacy_ingame_cleanup.py": ["DOCUMENT"],
    "memory/turn_context.py": ["QUERY", "QUERY"],  # calibration probes, then the turn's query
    "memory/hybrid_recall.py": ["QUERY"],
    "memory/recall.py": ["DOCUMENT", "DOCUMENT"],  # fact texts compared entry-to-entry
    "memory/reflection/similarity.py": ["DOCUMENT"],
    # Cards (embed, embed_batch) in the document form; what searches them
    # (embed_query, embed_queries) in the query form.
    "app/memory_server/knowledge_routes.py": ["DOCUMENT", "DOCUMENT", "QUERY", "QUERY"],
    "scripts/runtime_memory_baseline.py": ["DOCUMENT"],
    "scripts/runtime_memory_soak.py": ["DOCUMENT"],
}


def _purposes_in(path: Path) -> list[str | None]:
    """Purposes of the service ``embed`` / ``embed_batch`` calls in one file.

    Covers direct calls on ``service`` / ``self._service``, any ``embed`` /
    ``embed_batch`` call passing ``purpose=`` (whatever the receiver is named),
    and ``functools.partial(<x>.embed_batch, purpose=...)`` / ``partial(...)``.
    A call without ``purpose=`` yields None, a string literal
    ``<string:...>``, anything else but ``EmbeddingPurpose.X`` ``<non-literal>``.
    """
    found: list[tuple[int, int, str | None]] = []

    def _purpose_of(keywords) -> str | None:
        for kw in keywords:
            if kw.arg == "purpose":
                value = kw.value
                if (
                    isinstance(value, ast.Attribute)
                    and isinstance(value.value, ast.Name)
                    and value.value.id == "EmbeddingPurpose"
                ):
                    return value.attr
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return f"<string:{value.value}>"
                return "<non-literal>"
        return None

    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        pytest.fail(f"cannot parse {path} for embed call sites: {exc}")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("embed", "embed_batch"):
            receiver = ast.unparse(func.value)
            # The embedding service under its usual names, and any call that
            # passes ``purpose=`` whatever its receiver is called. Calls on the
            # knowledge adapter's own wrappers (no ``purpose``) are not ours.
            has_purpose = any(kw.arg == "purpose" for kw in node.keywords)
            if receiver in ("service", "self._service") or has_purpose:
                found.append((node.lineno, node.col_offset, _purpose_of(node.keywords)))
        elif (
            (
                (isinstance(func, ast.Attribute) and func.attr == "partial")
                or (isinstance(func, ast.Name) and func.id == "partial")
            )
            and node.args and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr in ("embed", "embed_batch")
        ):
            found.append((node.lineno, node.col_offset, _purpose_of(node.keywords)))
    return [purpose for _line, _col, purpose in sorted(found)]


@pytest.mark.parametrize(("relative", "expected"), sorted(_EXPECTED_CALL_PURPOSES.items()))
def test_call_site_purposes(relative, expected):
    assert _purposes_in(REPO / relative) == expected


# Top-level folders with no product Python (or none of ours) are not walked.
_SKIPPED_TOP = {"tests", "frontend", "static", "docs", "assets", "templates", "data", "deps", "docker", "node_modules"}


def _production_python_files():
    """Every product ``.py`` file in the repository, tests and vendored folders left out."""
    for root, dirs, files in os.walk(REPO):
        here = Path(root)
        at_top = here == REPO
        dirs[:] = [
            name for name in dirs
            if not name.startswith(".") and name not in ("tests", "node_modules", "__pycache__")
            and not (at_top and name in _SKIPPED_TOP)
        ]
        for name in files:
            if name.endswith(".py"):
                yield here / name


def test_no_unlisted_production_call_site():
    """A new caller of the service must be classified (and added above)."""
    listed = set(_EXPECTED_CALL_PURPOSES)
    unlisted = []
    for path in _production_python_files():
        relative = path.relative_to(REPO).as_posix()
        if relative in listed or relative in ("memory/embeddings.py", "memory/embeddings_fallback.py"):
            continue
        # Cheap text filter only; the AST decides (``svc.embed ("x")`` with
        # a space before the bracket is still a call).
        if "embed" not in path.read_text(encoding="utf-8", errors="replace"):
            continue
        if _purposes_in(path):
            unlisted.append(relative)
    assert unlisted == []


def test_the_guard_sees_a_purpose_call_under_any_receiver_name(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "async def f(svc, embedder, other):\n"
        "    await svc.embed_batch(['a'], purpose=EmbeddingPurpose.QUERY)\n"
        "    await other.embed('b', purpose='document')\n"
        "    await embedder.embed('c')\n",
        encoding="utf-8",
    )
    assert _purposes_in(source) == ["QUERY", "<string:document>"]


def test_the_guard_sees_a_bare_partial_and_names_an_unparsable_file(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "from functools import partial\n"
        "f = partial(svc.embed_batch, purpose=EmbeddingPurpose.DOCUMENT)\n",
        encoding="utf-8",
    )
    assert _purposes_in(source) == ["DOCUMENT"]
    broken = tmp_path / "broken.py"
    broken.write_bytes(b"def f(:\n    svc.embed('x')  # \xff\n")
    with pytest.raises(pytest.fail.Exception, match="broken.py"):
        _purposes_in(broken)
