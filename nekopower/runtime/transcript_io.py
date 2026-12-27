# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Transparent gzip archiving and reading for cold NekoPower session transcripts.

Inactive sessions older than ``SPACE_TRANSCRIPT_ARCHIVE_AGE_SECONDS`` (7 days)
and younger than ``SPACE_TRANSCRIPT_KEPT_SECONDS`` (30 days) have their
``transcript.jsonl`` compressed in place to ``transcript.jsonl.gz`` using
Python's standard-library ``gzip`` module (zero external native dependencies,
safe across all desktop Nuitka builds).

Invariants:
- Compression runs under the transcript's own exclusive lock
  (``JsonlSessionStorage._locked``), writes to a sibling temporary file,
  verifies the compressed archive is readable, atomically replaces
  ``transcript.jsonl.gz`` with original ``(atime, mtime)`` preserved (so the
  30-day expiry timer is unaffected), and unlinks ``transcript.jsonl`` last.
- Read-only callers (``records.py``, ``fork.py``) read ``transcript.jsonl.gz``
  directly in memory without decompressing back to disk, enforcing a strict
  decompressed-size cap to defend against gzip bombs.
- Reopening a compressed session for writing (``TranscriptStorage``) atomically
  restores ``transcript.jsonl`` before appending.
"""

from __future__ import annotations

import gzip
import io
import logging
import os
import tempfile
from pathlib import Path
from typing import BinaryIO

from nekopower.runtime.loop.session import JsonlSessionStorage

logger = logging.getLogger(__name__)

TRANSCRIPT_FILE = "transcript.jsonl"
TRANSCRIPT_ARCHIVE_FILE = "transcript.jsonl.gz"
TRANSCRIPT_FILES: tuple[str, str] = (TRANSCRIPT_FILE, TRANSCRIPT_ARCHIVE_FILE)
# A copy of a transcript while it is being made (``runtime.fork``): left behind where the making was cut off.
TRANSCRIPT_PARTIAL_FILE = f"{TRANSCRIPT_FILE}.partial"

# Default upper bound when reading a compressed transcript into memory when no
# tighter caller cap is given (64 MiB decompressed).
DEFAULT_MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024
_CHUNK_BYTES = 256 * 1024


class TranscriptTooLargeError(OSError):
    """Raised when a compressed transcript expands past the caller's byte cap."""


def resolve_transcript_path(session_dir: Path) -> Path | None:
    """Return ``transcript.jsonl`` if present, else ``transcript.jsonl.gz``, else ``None``."""
    plain = session_dir / TRANSCRIPT_FILE
    if plain.is_file() and not plain.is_symlink():
        return plain
    archived = session_dir / TRANSCRIPT_ARCHIVE_FILE
    if archived.is_file() and not archived.is_symlink():
        return archived
    return None


def is_archived_transcript(path: Path) -> bool:
    """Return True when ``path`` points to a gzip-archived transcript file."""
    return path.name == TRANSCRIPT_ARCHIVE_FILE or path.suffix == ".gz"


def has_transcript(session_dir: Path) -> bool:
    """Return True when a session directory has a non-empty plain or archived transcript."""
    for name in TRANSCRIPT_FILES:
        candidate = session_dir / name
        try:
            if not candidate.is_symlink() and candidate.stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def _read_gzip_bounded(path: Path, max_bytes: int) -> bytes:
    """Decompress ``path`` up to ``max_bytes`` uncompressed bytes, rejecting gzip bombs."""
    out = bytearray()
    with gzip.open(path, "rb") as gz:
        while True:
            chunk = gz.read(_CHUNK_BYTES)
            if not chunk:
                break
            if len(out) + len(chunk) > max_bytes:
                raise TranscriptTooLargeError(
                    f"archived transcript exceeds {max_bytes} decompressed bytes"
                )
            out.extend(chunk)
    return bytes(out)


def _sibling_transcript_path(target: Path) -> Path | None:
    """Return the companion plain/archived path for a known transcript filename."""
    if target.name == TRANSCRIPT_FILE:
        return target.with_name(TRANSCRIPT_ARCHIVE_FILE)
    if target.name == TRANSCRIPT_ARCHIVE_FILE:
        return target.with_name(TRANSCRIPT_FILE)
    return None


def _resolve_readable_target(path: Path) -> Path:
    """Prefer ``path`` if present, else fall back bidirectionally between plain and ``.gz``."""
    if path.exists():
        return path
    alt = _sibling_transcript_path(path)
    if alt is not None and alt.is_file() and not alt.is_symlink():
        return alt
    return path


def read_transcript_bytes(
    path_or_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> bytes:
    """Read raw JSONL bytes from a plain or gzip-archived transcript file or session dir."""
    target = resolve_transcript_path(path_or_dir) if path_or_dir.is_dir() else path_or_dir
    if target is None:
        raise FileNotFoundError(f"no transcript found in {path_or_dir}")
    target = _resolve_readable_target(target)
    for attempt in range(2):
        try:
            if is_archived_transcript(target):
                if target.is_symlink():
                    raise FileNotFoundError(str(target))
                return _read_gzip_bounded(target, max_bytes=max_bytes)
            return target.read_bytes()
        except FileNotFoundError:
            if attempt == 0:
                alt = _sibling_transcript_path(target)
                if alt is not None and alt.is_file() and not alt.is_symlink():
                    target = alt
                    continue
            raise
    raise FileNotFoundError(str(target))


def open_transcript_binary(
    path: Path,
    *,
    max_decompressed_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[BinaryIO, int]:
    """Open a plain or gzip-archived transcript as a seekable binary stream with its byte length.

    Transparently falls back in both directions between ``transcript.jsonl`` and
    ``transcript.jsonl.gz`` so concurrent cold-archiving or decompression after
    initial path resolution never turns an existing session into ``empty``.
    """
    target = _resolve_readable_target(path)
    for attempt in range(2):
        try:
            if is_archived_transcript(target):
                if target.is_symlink():
                    raise FileNotFoundError(str(target))
                data = _read_gzip_bounded(target, max_bytes=max_decompressed_bytes)
                return io.BytesIO(data), len(data)
            handle = target.open("rb")
            try:
                size = os.fstat(handle.fileno()).st_size
            except BaseException:
                handle.close()
                raise
            return handle, size
        except FileNotFoundError:
            if attempt == 0:
                alt = _sibling_transcript_path(target)
                if alt is not None and alt.is_file() and not alt.is_symlink():
                    target = alt
                    continue
            raise
    raise FileNotFoundError(str(target))


def _fsync_parent(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        # Best-effort directory metadata sync; some virtual filesystems reject fsync on dirs.
        pass


def compress_transcript(
    session_dir: Path,
    *,
    compresslevel: int = 6,
    max_source_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> tuple[int, int] | None:
    """Compress ``transcript.jsonl`` to ``transcript.jsonl.gz`` atomically under lock.

    Returns ``(bytes_before, bytes_after)`` when compression ran, or ``None`` if
    no eligible plain transcript exists to compress. Skips transcripts larger
    than ``max_source_bytes`` (default: ``DEFAULT_MAX_DECOMPRESSED_BYTES``) so
    archiving can never trap a valid session behind the decompression safety cap.
    Preserves original file timestamps so downstream 30-day retention checks
    remain accurate.
    """
    plain = session_dir / TRANSCRIPT_FILE
    archived = session_dir / TRANSCRIPT_ARCHIVE_FILE
    if not plain.is_file() or plain.is_symlink():
        return None
    storage = JsonlSessionStorage(plain)
    with storage._locked(exclusive=True):
        if not plain.is_file() or plain.is_symlink():
            return None
        st = plain.lstat()
        size_before = int(st.st_size)
        if size_before <= 0:
            return None
        if max_source_bytes > 0 and size_before > max_source_bytes:
            logger.warning(
                "skipping cold transcript compression for %s: %d bytes exceeds recovery cap (%d)",
                session_dir.name,
                size_before,
                max_source_bytes,
            )
            return None
        tmp_path: Path | None = None
        try:
            fd, raw_tmp = tempfile.mkstemp(
                prefix=".transcript.gz.",
                suffix=".tmp",
                dir=str(session_dir),
            )
            tmp_path = Path(raw_tmp)
            with os.fdopen(fd, "wb") as raw_out:
                with gzip.GzipFile(
                    filename="",
                    mode="wb",
                    compresslevel=compresslevel,
                    fileobj=raw_out,
                    mtime=0,
                ) as gz_out:
                    with plain.open("rb") as src:
                        while True:
                            chunk = src.read(_CHUNK_BYTES)
                            if not chunk:
                                break
                            gz_out.write(chunk)
                raw_out.flush()
                os.fsync(raw_out.fileno())
            # Verify the compressed archive is decodable and matches original byte count
            # before replacing the target and removing the raw transcript.
            verified_bytes = 0
            with gzip.open(tmp_path, "rb") as verify_gz:
                while True:
                    chunk = verify_gz.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    verified_bytes += len(chunk)
            if verified_bytes != size_before:
                raise OSError(
                    f"compressed transcript byte-count mismatch ({verified_bytes} != {size_before})"
                )
            os.replace(tmp_path, archived)
            tmp_path = None
            try:
                os.utime(archived, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                # Best-effort timestamp preservation; archive contents are already durable.
                pass
            _fsync_parent(archived)
            size_after = int(archived.lstat().st_size)
            plain.unlink()
            _fsync_parent(plain)
            return size_before, size_after
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    # Best-effort temp file cleanup on failure path.
                    pass


def decompress_transcript(
    session_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> Path | None:
    """Restore ``transcript.jsonl`` from ``transcript.jsonl.gz`` atomically under lock.

    Called lazily when a cold session is reopened for reading/appending by
    ``TranscriptStorage``. Returns the restored plain path, or ``None`` if no
    compressed archive was present.
    """
    plain = session_dir / TRANSCRIPT_FILE
    archived = session_dir / TRANSCRIPT_ARCHIVE_FILE
    if not archived.is_file() or archived.is_symlink():
        return plain if plain.is_file() else None
    storage = JsonlSessionStorage(plain)
    with storage._locked(exclusive=True):
        if plain.is_file() and not plain.is_symlink():
            try:
                if plain.stat().st_size > 0:
                    # Plain transcript already restored; remove leftover archive copy.
                    archived.unlink(missing_ok=True)
                    return plain
            except OSError:
                return plain
        if not archived.is_file() or archived.is_symlink():
            return plain if plain.is_file() else None
        st = archived.lstat()
        tmp_path: Path | None = None
        try:
            fd, raw_tmp = tempfile.mkstemp(
                prefix=".transcript.jsonl.",
                suffix=".tmp",
                dir=str(session_dir),
            )
            tmp_path = Path(raw_tmp)
            total = 0
            with os.fdopen(fd, "wb") as out_fh, gzip.open(archived, "rb") as gz_in:
                while True:
                    chunk = gz_in.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise TranscriptTooLargeError(
                            f"archived transcript exceeds {max_bytes} decompressed bytes"
                        )
                    out_fh.write(chunk)
                out_fh.flush()
                os.fsync(out_fh.fileno())
            os.replace(tmp_path, plain)
            tmp_path = None
            try:
                os.utime(plain, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                # Best-effort timestamp preservation; restored plain transcript is already durable.
                pass
            _fsync_parent(plain)
            archived.unlink(missing_ok=True)
            _fsync_parent(archived)
            return plain
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    # Best-effort temp file cleanup on failure path.
                    pass
