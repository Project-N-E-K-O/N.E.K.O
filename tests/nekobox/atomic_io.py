"""Crash-safe file writes for nekobox records and local schema files.

* :func:`atomic_write_bytes(path, data)`     -- binary
* :func:`atomic_write_json(path, data)`      -- UTF-8 JSON
* :func:`atomic_write_gzip_json(path, data)` -- gzip'd JSON

All three write a temporary file of their own in the same directory
(``<name>.<random>.tmp``), flush and fsync it, then ``os.replace`` it over the
target, and remove the temporary file if anything raises. A run can be
interrupted at any point (it is hours long); a file that exists is therefore
always complete. Two writers of the same target never share a temporary file,
so neither can move or overwrite the other's half-written one; the target is
one writer's whole file. (Windows can refuse an ``os.replace`` with
``PermissionError`` while another replace of the same target is under way;
that writer's call raises and leaves nothing behind.)

``fsync`` costs one disk round trip, so these are for files written once or
rarely. Streams that grow line by line (the conversation log, the model-call
log) are appended to instead; see ``tests/nekobox/recorder.py``.
"""
from __future__ import annotations

import gzip
import json
import os
import tempfile
from pathlib import Path
from typing import Any, BinaryIO, Callable

__all__ = [
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_gzip_json",
]


def _replace_with(path: Path, write: Callable[[BinaryIO], None]) -> None:
    """Write through a temporary file of this call's own, then move it over ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as fh:
            write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        # Cleanup best-effort; the exception propagates either way
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Crash-safe ``bytes`` writer: tmp + fsync + os.replace.

    Use for binary payloads (tarballs, images, pickled blobs). Never
    use for log files (fsync per-line would kill log throughput).
    """
    _replace_with(path, lambda fh: fh.write(data))


def atomic_write_json(path: Path, data: Any) -> None:
    """Crash-safe JSON writer: tmp + fsync + os.replace.

    Uses ``ensure_ascii=False`` so CJK / emoji round-trip readably,
    and ``indent=2`` so the file can be read and diffed by a person.
    """
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _replace_with(path, lambda fh: fh.write(payload))


def atomic_write_gzip_json(path: Path, data: Any) -> None:
    """Crash-safe gzip+JSON writer: tmp + fsync + os.replace.

    ``compresslevel=6`` balances compression ratio against CPU.
    """
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")

    def write(raw_fh: BinaryIO) -> None:
        with gzip.GzipFile(fileobj=raw_fh, mode="wb", compresslevel=6) as gz:
            gz.write(payload)
        # gzip closed here; the underlying file is still open for the fsync

    _replace_with(path, write)
