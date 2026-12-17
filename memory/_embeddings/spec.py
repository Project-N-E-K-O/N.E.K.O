"""Read exact encoder identity and full token counts without loading ONNX."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import logging
from pathlib import Path
import threading
import time
import weakref

from .resources import resource_file_identity

# The knowledge-pack processing version (``utils.knowledge_package``): v2 is
# the Query/Document-prefixed encoding memory uses as well.
PROCESSING_VERSION = "neko-onnx-last-token-truncate-l2-v2"
logger = logging.getLogger("N.E.K.O.Knowledge")
_WARNING_INTERVAL_SECONDS = 60.0
_last_warning_at = float("-inf")
_cache_lock = threading.Lock()
_fingerprints: dict[tuple, dict[str, str]] = {}
_tokenizers: dict[tuple, object] = {}
_native_check: tuple[Callable[[], object | None], str, int, bool] | None = None


def _tokenizer_ref(native) -> Callable[[], object | None]:
    try:
        return weakref.ref(native)
    except TypeError:
        # Some native builds cannot be weakly referenced. Keep at most one
        # such tokenizer, never a bare id that could be reused after release.
        return lambda: native


def _warn_verification_failure(reason: str) -> None:
    global _last_warning_at
    with _cache_lock:
        now = time.monotonic()
        if now - _last_warning_at < _WARNING_INTERVAL_SECONDS:
            return
        _last_warning_at = now
    logger.warning("[Knowledge] tokenizer verification failed (%s)", reason)


def _matches_loaded_tokenizer(
    native, paths: dict[str, Path], identity: tuple, digest: str, max_length: int, raw: bytes | None,
) -> bool:
    """Certify the loaded tokenizer even on the first knowledge call after a swap.

    Memory owns the immutable native object. Keep parsing and serialization
    off the shared cache lock so unrelated readers can still use warm entries.
    """
    global _native_check
    with _cache_lock:
        cached = _native_check
    if cached is not None:
        reference, checked_digest, checked_length, matches = cached
        if reference() is native and checked_digest == digest and checked_length == max_length:
            if not matches:
                _warn_verification_failure("mismatch")
            return matches
    try:
        from tokenizers import Tokenizer

        if raw is None:
            raw = paths["tokenizer"].read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                _warn_verification_failure("digest_mismatch")
                return False
        # Mirror memory's runtime settings on a private copy. The on-disk
        # padding and truncation settings can differ from the active ones.
        expected = Tokenizer.from_str(raw.decode("utf-8"))
        expected.enable_truncation(max_length=max_length)
        expected.no_padding()
        matches = native.to_str() == expected.to_str()
        if resource_file_identity(paths.values()) != identity:
            _warn_verification_failure("resource_changed")
            return False
    except Exception as exc:
        # Native errors can contain private inputs or absolute paths.
        _warn_verification_failure(type(exc).__name__)
        return False
    check = (_tokenizer_ref(native), digest, max_length, matches)
    with _cache_lock:
        _native_check = check
    if not matches:
        _warn_verification_failure("mismatch")
    return matches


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
                _warn_verification_failure("tokenizer_changed")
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
