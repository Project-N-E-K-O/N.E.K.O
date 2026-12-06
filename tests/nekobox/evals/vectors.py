"""Vectors for the evaluation's matcher, from the product's local embedding model.

The product stores a vector with most memory entries (base64 of the
little-endian float16 of an L2-normalised vector). To compare a fact of the
truth ledger with those entries by meaning, the fact needs a vector from the
same model. This module loads the model files the product uses
(``data/embedding_models/<profile>/``: an ONNX model and a tokenizer) with
``onnxruntime`` and ``tokenizers`` directly. It imports no product module:
the evaluation runs in the orchestrator's process, which never does.

It is a second reading of how the product computes its vectors (put the
input prefix in front, tokenize, truncate to the model's length, run, take
the last token, cut to the stored dimension, normalise), so it checks itself: :meth:`Embedder.agreement`
embeds texts whose vectors the product stored and reports how close the two
are. The white-box evaluation refuses the vectors when they do not agree
and goes on with words alone.

When the model files or the two libraries are missing there is no embedder
(:func:`load_embedder` returns None with the reason), and the evaluation says
so in its report.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from tests.nekobox import paths

MODEL_PROFILE = "local-text-retrieval-v1"
#: Longest input in tokens, as the product sets it for this profile.
MAX_LENGTH = 1024
#: Texts per inference call. Entries are short; padding to the longest of a small batch costs little.
BATCH_SIZE = 16
#: A stored vector and one computed here for the same text agree at least this closely, or the
#: vectors of this module are not the product's and are not used.
MIN_AGREEMENT = 0.98
#: The end of the model id the product stamps (``embedding_model_id``) on memory vectors computed
#: with the retrieval model's input prefixes; ids without it are from before the prefixes.
PREFIXED_MODEL_ID_SUFFIX = "-qdprefix1"
#: What the product puts in front of a stored entry (a "document" to the retrieval model).
DOCUMENT_PREFIX = "Document: "


def prefix_for(model_id: str | None) -> str:
    """The input prefix of the entries a run stored under ``model_id``: none before the prefixes came in."""
    return DOCUMENT_PREFIX if isinstance(model_id, str) and model_id.endswith(PREFIXED_MODEL_ID_SUFFIX) else ""


def model_dir() -> Path:
    return paths.PROJECT_ROOT / "data" / "embedding_models" / MODEL_PROFILE


def decode(stored: Any) -> list[float] | None:
    """A vector as the product stores it (base64 of float16, or a plain list), or None."""
    if isinstance(stored, list) and stored and all(isinstance(item, (int, float)) for item in stored):
        return [float(item) for item in stored]
    if not isinstance(stored, str) or not stored:
        return None
    try:
        raw = base64.b64decode(stored, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw or len(raw) % 2:
        return None
    import numpy

    return numpy.frombuffer(raw, dtype="<f2").astype("float32").tolist()


def cosine(left: list[float] | None, right: list[float] | None) -> float:
    """Cosine of two vectors; 0.0 when either is missing or they differ in length."""
    if not left or not right or len(left) != len(right):
        return 0.0
    import numpy

    a, b = numpy.asarray(left, dtype="float32"), numpy.asarray(right, dtype="float32")
    norm = float(numpy.linalg.norm(a) * numpy.linalg.norm(b))
    return float(a @ b) / norm if norm else 0.0


class Embedder:
    """The product's embedding model, loaded for the evaluation. Remembers every text it has embedded."""

    def __init__(
        self, session: Any, tokenizer: Any, *, dim: int, cache_path: Path | None = None, model_id: str = "",
        prefix: str = "",
    ) -> None:
        self._session = session
        self._tokenizer = tokenizer
        self.dim = dim
        #: Put in front of every text before it is embedded, as the product does for the run's entries
        #: (see :func:`prefix_for`). Every text here is compared with stored entries, so one prefix serves.
        self.prefix = prefix
        #: Which model files these vectors come from. Vectors remembered from other files are not read back.
        self.model_id = model_id
        self._input_names = {item.name for item in session.get_inputs()}
        self._cache: dict[str, list[float]] = {}
        self._cache_path = cache_path
        self._dirty = False
        if cache_path is not None and cache_path.is_file():
            try:
                stored = json.loads(cache_path.read_bytes().decode("utf-8"))
            except ValueError:
                stored = {}
            if isinstance(stored, dict) and stored.get("dim") == dim and stored.get("model_id", "") == model_id:
                for key, value in (stored.get("vectors") or {}).items():
                    vector = decode(value)
                    if vector is not None and len(vector) == dim:
                        self._cache[key] = vector

    def _key(self, text: str) -> str:
        # The prefix is part of what was embedded: vectors remembered without it are not read back with it.
        return hashlib.sha256((self.prefix + text).encode("utf-8")).hexdigest()

    def _infer(self, texts: list[str]) -> list[list[float]]:
        import numpy

        encoded = self._tokenizer.encode_batch([self.prefix + text for text in texts])
        longest = max(len(item.ids) for item in encoded)
        ids = numpy.zeros((len(encoded), longest), dtype=numpy.int64)
        mask = numpy.zeros((len(encoded), longest), dtype=numpy.int64)
        for row, item in enumerate(encoded):
            ids[row, : len(item.ids)] = item.ids
            mask[row, : len(item.attention_mask)] = item.attention_mask
        feeds: dict[str, Any] = {"input_ids": ids}
        if "attention_mask" in self._input_names:
            feeds["attention_mask"] = mask
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = numpy.zeros_like(ids)
        token_vectors = self._session.run(None, feeds)[0]
        last = numpy.maximum(mask.sum(axis=1) - 1, 0)
        pooled = token_vectors[numpy.arange(len(encoded)), last]
        if self.dim < pooled.shape[1]:
            pooled = pooled[:, : self.dim]
        norms = numpy.linalg.norm(pooled, axis=1, keepdims=True)
        norms = numpy.where(norms == 0, 1.0, norms)
        return (pooled / norms).astype("float32").tolist()

    def embed(self, texts: Iterable[str]) -> list[list[float] | None]:
        """One vector per text, in order; None for an empty text."""
        texts = list(texts)
        missing = [text for text in dict.fromkeys(texts) if text and self._key(text) not in self._cache]
        for start in range(0, len(missing), BATCH_SIZE):
            batch = missing[start: start + BATCH_SIZE]
            for text, vector in zip(batch, self._infer(batch)):
                self._cache[self._key(text)] = vector
                self._dirty = True
        return [self._cache.get(self._key(text)) if text else None for text in texts]

    def agreement(self, stored: Iterable[tuple[str, list[float]]], *, sample: int = 12) -> dict[str, Any]:
        """How close this module's vectors are to the ones the product stored for the same texts.

        ``stored``: pairs of a text and the vector the product kept for it.
        Returns the number compared and the lowest and mean cosine; ``ok`` says
        whether every one reached :data:`MIN_AGREEMENT`.
        """
        pairs = [(text, vector) for text, vector in stored if text and vector and len(vector) == self.dim][:sample]
        if not pairs:
            return {"compared": 0, "ok": False, "why": "no stored vector of this dimension to compare with"}
        # Computed now, by the model that is loaded: vectors remembered from an earlier pass would
        # only show that the earlier pass agreed.
        computed = self._infer([text for text, _vector in pairs])
        scores = [cosine(vector, mine) for (_text, vector), mine in zip(pairs, computed)]
        return {
            "compared": len(scores),
            "lowest": round(min(scores), 4),
            "mean": round(sum(scores) / len(scores), 4),
            "ok": min(scores) >= MIN_AGREEMENT,
        }

    def save(self) -> None:
        """Write the remembered vectors next to the evaluation, so the next one does not compute them again."""
        if self._cache_path is None or not self._dirty:
            return
        import numpy

        body = {
            "dim": self.dim,
            "model_id": self.model_id,
            "vectors": {
                key: base64.b64encode(numpy.asarray(vector, dtype="<f2").tobytes()).decode("ascii")
                for key, vector in self._cache.items()
            },
        }
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_bytes(json.dumps(body).encode("utf-8"))
        self._dirty = False


def load_embedder(
    *, dim: int, cache_path: Path | None = None, directory: Path | None = None, prefix: str = "",
) -> tuple[Embedder | None, str]:
    """The embedder, or None and why there is none.

    ``dim`` is the dimension of the stored vectors, ``prefix`` what the product put in front of their
    texts (:func:`prefix_for` of their model id).
    """
    directory = directory or model_dir()
    tokenizer_path = directory / "tokenizer.json"
    model_path = next(
        (path for path in (directory / "onnx" / "model_quantized.onnx", directory / "onnx" / "model.onnx") if path.is_file()),
        None,
    )
    if model_path is None or not tokenizer_path.is_file():
        return None, f"no embedding model at {directory}"
    try:
        import onnxruntime
        from tokenizers import Tokenizer
    except ImportError as exc:
        return None, f"cannot import the embedding libraries: {exc}"
    try:
        options = onnxruntime.SessionOptions()
        options.log_severity_level = 3
        session = onnxruntime.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
        tokenizer = Tokenizer.from_file(str(tokenizer_path))
        tokenizer.enable_truncation(max_length=MAX_LENGTH)
    except Exception as exc:  # noqa: BLE001 - a model that will not load is "no vectors", whatever it raised
        return None, f"the embedding model did not load: {type(exc).__name__}: {exc}"
    return Embedder(
        session, tokenizer, dim=dim, cache_path=cache_path, model_id=model_fingerprint(model_path, tokenizer_path),
        prefix=prefix,
    ), ""


def model_fingerprint(model_path: Path, tokenizer_path: Path) -> str:
    """A name for one set of model files: the graph and the tokenizer by content, the weights beside the graph by size."""
    digest = hashlib.sha256()
    for path in (model_path, tokenizer_path):
        digest.update(path.read_bytes())
    weights = model_path.with_name(model_path.name + "_data")
    digest.update(str(weights.stat().st_size if weights.is_file() else 0).encode("ascii"))
    return f"{MODEL_PROFILE}:{digest.hexdigest()[:16]}"


__all__ = [
    "BATCH_SIZE", "DOCUMENT_PREFIX", "Embedder", "MAX_LENGTH", "MIN_AGREEMENT", "MODEL_PROFILE",
    "PREFIXED_MODEL_ID_SUFFIX", "cosine", "decode", "load_embedder", "model_dir", "model_fingerprint", "prefix_for",
]
