"""Read exact encoder identity and full token counts without loading ONNX."""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
import weakref

from .resources import resource_file_identity

# The knowledge-pack processing version (``utils.knowledge_package``): v2 is
# the Query/Document-prefixed encoding memory uses as well.
PROCESSING_VERSION = "neko-onnx-last-token-truncate-l2-v2"
_cache_lock = threading.Lock()
_fingerprints: dict[tuple, dict[str, str]] = {}
_tokenizers: dict[tuple, object] = {}
_native_checks = weakref.WeakKeyDictionary()


def _matches_loaded_tokenizer(
    native, paths: dict[str, Path], identity: tuple, digest: str, max_length: int, raw: bytes | None,
) -> bool:
    """Certify the loaded tokenizer even on the first knowledge call after a swap.

    Memory owns the immutable native object. Keep parsing and serialization
    off the shared cache lock so unrelated readers can still use warm entries.
    """
    try:
        with _cache_lock:
            cached = _native_checks.get(native)
        if cached is not None and cached[:2] == (digest, max_length):
            return cached[2]
        from tokenizers import Tokenizer

        if raw is None:
            raw = paths["tokenizer"].read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                return False
        # Mirror memory's runtime settings on a private copy. The on-disk
        # padding and truncation settings can differ from the active ones.
        expected = Tokenizer.from_str(raw.decode("utf-8"))
        expected.enable_truncation(max_length=max_length)
        expected.no_padding()
        matches = native.to_str() == expected.to_str()
        if resource_file_identity(paths.values()) != identity:
            return False
        with _cache_lock:
            _native_checks[native] = (digest, max_length, matches)
        return matches
    except Exception:
        # An unreadable or unsupported tokenizer cannot certify new vectors.
        return False


def specification(service, *, max_length: int) -> dict | None:
    """Fingerprint the encoder's resource files on demand; callers run this off-loop.

    Only knowledge packs need this identity, so it never runs on the model
    loading path. Any failure returns None, which affects knowledge packs only
    and never disables memory vectors. Digests are cached per file identity.
    """
    # Knowledge packs carry the prefixed encoding's id, the one memory
    # stamps; v1 packs (no prefixes, the id without its marker) are no
    # longer produced.
    model_id = service.model_id()
    if service.is_disabled() or not model_id:
        return None
    model_path = Path(service._model_file_path())
    paths = {"model": model_path, "external_data": Path(str(model_path) + "_data"),
             "tokenizer": Path(service._tokenizer_file_path())}
    try:
        identity = resource_file_identity(paths.values())
        with _cache_lock:
            hashes = _fingerprints.get(identity)
        raw = None
        if hashes is None:
            hashes = {}
            for role, path in paths.items():
                if not path.is_file() or not path.stat().st_size:
                    return None
                if role == "tokenizer" and getattr(service, "_tokenizer", None) is not None:
                    # Validate these exact bytes without a second read/hash.
                    raw = path.read_bytes()
                    hashes[role] = hashlib.sha256(raw).hexdigest()
                else:
                    with path.open("rb") as stream:
                        hashes[role] = hashlib.file_digest(stream, "sha256").hexdigest()
            # Reject replacement while hashing instead of publishing a mixed spec.
            if resource_file_identity(paths.values()) != identity:
                return None
            with _cache_lock:
                _fingerprints.clear()
                _fingerprints[identity] = hashes
        native = getattr(service, "_tokenizer", None)
        if native is not None and service.is_available():
            if not _matches_loaded_tokenizer(native, paths, identity, hashes["tokenizer"], max_length, raw):
                return None
            if native is not service._tokenizer:
                return None
        return {"model_id": model_id, "profile": service._profile_id,
                "dimension": service.dim(), "quantization": service.quantization(),
                "max_length": max_length, "weights_sha256": dict(hashes),
                "processing_version": PROCESSING_VERSION}
    except OSError:
        return None


def count_tokens(service, texts: list[str], *, max_length: int) -> list[int] | None:
    """Use an independent untruncated tokenizer, never a second model session."""
    spec = specification(service, max_length=max_length)
    if spec is None:
        return None
    path = str(service._tokenizer_file_path())
    key = (path, spec["weights_sha256"]["tokenizer"])
    try:
        with _cache_lock:
            tokenizer = _tokenizers.get(key)
        if tokenizer is None:
            from tokenizers import Tokenizer

            # Read once and parse those same digest-checked bytes. A file
            # replacement between fingerprinting and native loading must
            # never publish a tokenizer under another resource's key.
            raw = Path(path).read_bytes()
            if hashlib.sha256(raw).hexdigest() != key[1]:
                return None
            tokenizer = Tokenizer.from_str(raw.decode("utf-8"))
            tokenizer.no_truncation()
            tokenizer.no_padding()
            with _cache_lock:
                _tokenizers.clear()
                _tokenizers[key] = tokenizer
        # Published tokenizers are immutable and safe for concurrent readers.
        return [len(value.ids) for value in tokenizer.encode_batch(texts)]
    except Exception:
        # Native tokenizer errors can contain private inputs or absolute paths.
        return None
