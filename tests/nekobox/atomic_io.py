"""Crash-safe file writes for nekobox records and local schema files.

* :func:`atomic_write_bytes(path, data)`     -- binary
* :func:`atomic_write_json(path, data)`      -- UTF-8 JSON
* :func:`atomic_write_gzip_json(path, data)` -- gzip'd JSON

All three write ``<path>.tmp`` in the same directory, flush and fsync it, then
``os.replace`` it over the target, and remove the temporary file if anything
raises. A run can be interrupted at any point (it is hours long); a file that
exists is therefore always complete.

``fsync`` costs one disk round trip, so these are for files written once or
rarely. Streams that grow line by line (the conversation log, the model-call
log) are appended to instead; see ``tests/nekobox/recorder.py``.
"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any

__all__ = [
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_gzip_json",
]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Crash-safe ``bytes`` writer: tmp + fsync + os.replace.

    Use for binary payloads (tarballs, images, pickled blobs). Never
    use for log files (fsync per-line would kill log throughput).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        # Cleanup best-effort; the exception propagates either way
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    """Crash-safe JSON writer: tmp + fsync + os.replace.

    Uses ``ensure_ascii=False`` so CJK / emoji round-trip readably,
    and ``indent=2`` so the file can be read and diffed by a person.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_gzip_json(path: Path, data: Any) -> None:
    """Crash-safe gzip+JSON writer: tmp + fsync + os.replace.

    ``compresslevel=6`` balances compression ratio against CPU.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        with tmp.open("wb") as raw_fh:
            with gzip.GzipFile(fileobj=raw_fh, mode="wb", compresslevel=6) as gz:
                gz.write(payload)
            # gzip closed here; underlying file still open for fsync
            raw_fh.flush()
            os.fsync(raw_fh.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
