# -*- coding: utf-8 -*-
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
"""Zero-copy content-addressed shared artifact store (``F<hash16>``) and probe helper.

Stays strictly inside ``nekopower/host/`` layering: reuses the public containment
and TOCTOU-safe file reader helpers exported by ``nekopower.host.media_artifacts``
and persists blobs atomically under ``<data root>/nekopower/shared_artifacts/<hash16>``.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import stat
import tarfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import nekopower_settings as settings
from nekopower.host.ledger import Ledger
from nekopower.host.media_artifacts import (
    SUPPORTED_MEDIA_MIMES,
    has_forbidden_path_syntax,
    is_path_within_approved_roots,
    is_within_root,
    normalize_approved_roots,
    read_regular_file_bounded,
    sniff_image_mime,
    validate_image_bytes,
)
from nekopower.host.paths import HostPaths

logger = logging.getLogger(__name__)

SHARED_ARTIFACT_ID_RE = re.compile(r"^F[0-9a-f]{16}$")
_SAFE_STORAGE_NAME_RE = re.compile(r"^[0-9a-f]{16,64}$")
_ORPHAN_TMP_RE = re.compile(r"^\.art_[0-9a-f]{16}\.tmp$")
_ORPHAN_TMP_STALE_SECONDS = 300.0
_TEXT_EXT_MIMES: dict[str, str] = {
    ".json": "application/json",
    ".csv": "text/csv",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".xml": "application/xml",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".py": "text/plain",
    ".js": "text/plain",
    ".ts": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
}
_TEXT_MIMES: frozenset[str] = frozenset(
    {
        "text/plain",
        "text/csv",
        "text/markdown",
        "text/yaml",
        "text/html",
        "application/json",
        "application/xml",
    }
)
_ARCHIVE_RATIO_MIN_UNCOMPRESSED = 65_536
_PROBE_MAX_ARCHIVE_ENTRIES = 60
_PROBE_MAX_ENTRY_NAME_CHARS = 200
_PROBE_MAX_STRUCTURE_CHARS = 4_000


@dataclass(frozen=True, slots=True)
class SharedArtifact:
    """Metadata row for one content-addressed shared artifact (``F<hash16>``)."""

    id: str
    sha256: str
    filename: str
    mime: str
    size_bytes: int
    storage_relpath: str
    source_channel_slug: str
    created_at: float
    expires_at: float
    deleted_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize metadata to a JSON-safe dict (never exposing host absolute paths)."""
        return {
            "id": self.id,
            "sha256": self.sha256,
            "filename": self.filename,
            "mime": self.mime,
            "size_bytes": self.size_bytes,
            "source_channel_slug": self.source_channel_slug,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "deleted_at": self.deleted_at,
        }


def _sanitize_filename(filename: str) -> str:
    raw = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    cleaned = "".join(ch if ord(ch) >= 32 and ch not in '<>:"/\\|?*' else "_" for ch in raw)
    return cleaned[:160] or "artifact.bin"


def sniff_artifact_mime(data: bytes, filename: str = "") -> str:
    """Sniff general artifact MIME type from magic bytes with UTF-8 text fallback."""
    img = sniff_image_mime(data)
    if img:
        return img
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "application/zip"
    if data.startswith(b"\x1f\x8b"):
        return "application/gzip"
    if len(data) >= 263 and data[257:262] == b"ustar":
        return "application/x-tar"
    sample = data[:65_536]
    if b"\x00" not in sample:
        try:
            # Use incremental UTF-8 decoding across the 65,536-byte boundary, then feed up to
            # 3 continuation bytes past byte 65,536 to confirm any straddling character completes
            # validly (rejecting invalid continuation bytes or truncated EOF sequences).
            dec = codecs.getincrementaldecoder("utf-8")()
            dec.decode(sample, final=len(data) <= 65_536)
            if len(data) > 65_536:
                pos = 65_536
                while dec.getstate()[0] and pos < len(data) and pos < 65_539:
                    dec.decode(data[pos : pos + 1], final=False)
                    pos += 1
                if dec.getstate()[0]:
                    dec.decode(b"", final=True)
        except UnicodeDecodeError:
            pass
        else:
            ext = Path(filename or "").suffix.lower()
            return _TEXT_EXT_MIMES.get(ext, "text/plain")
    return "application/octet-stream"


def _member_path_is_unsafe(member_name: str) -> bool:
    if not member_name or any(ord(ch) < 32 for ch in member_name):
        return True
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("//"):
        return True
    if re.match(r"^[A-Za-z]:", normalized):
        return True
    parts = [part for part in normalized.split("/") if part]
    return any(part == ".." for part in parts)


def _validate_archive_bytes(data: bytes, mime: str) -> tuple[bool, str]:
    """Validate ZIP / TAR / GZIP payloads against archive bombs and traversal entries."""
    max_entries = int(settings.SHARED_ARTIFACT_MAX_ARCHIVE_ENTRIES)
    max_uncompressed = int(settings.SHARED_ARTIFACT_MAX_ARCHIVE_UNCOMPRESSED_BYTES)
    max_ratio = float(settings.SHARED_ARTIFACT_MAX_ARCHIVE_RATIO)
    compressed_size = max(len(data), 1)

    if mime == "application/zip":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                if len(infos) > max_entries:
                    return False, "archive_too_many_entries"
                total_uncompressed = 0
                for info in infos:
                    if _member_path_is_unsafe(info.filename):
                        return False, "archive_unsafe_member_path"
                    mode = info.external_attr >> 16
                    if mode and stat.S_ISLNK(mode):
                        return False, "archive_symlink_forbidden"
                    if info.file_size < 0:
                        return False, "archive_corrupt"
                    total_uncompressed += info.file_size
                    if total_uncompressed > max_uncompressed:
                        return False, "archive_uncompressed_limit_exceeded"
                    if (
                        total_uncompressed > _ARCHIVE_RATIO_MIN_UNCOMPRESSED
                        and (total_uncompressed / compressed_size) > max_ratio
                    ):
                        return False, "archive_bomb_ratio_exceeded"
                return True, ""
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
            return False, "archive_corrupt"

    if mime == "application/x-tar":
        return _validate_tar_stream(io.BytesIO(data), compressed_size, max_entries, max_uncompressed, max_ratio)

    if mime == "application/gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
                total = 0
                chunks: list[bytes] = []
                while True:
                    chunk = gz.read(65_536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_uncompressed:
                        return False, "archive_uncompressed_limit_exceeded"
                    if total > _ARCHIVE_RATIO_MIN_UNCOMPRESSED and (total / compressed_size) > max_ratio:
                        return False, "archive_bomb_ratio_exceeded"
                    if len(chunks) * 65_536 < 2_097_152:
                        chunks.append(chunk)
            header = b"".join(chunks)
            if len(header) >= 263 and header[257:262] == b"ustar":
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz_tar:
                    return _validate_tar_stream(gz_tar, compressed_size, max_entries, max_uncompressed, max_ratio)
            return True, ""
        except (OSError, EOFError, ValueError, zlib.error):
            return False, "archive_corrupt"

    return True, ""


def _validate_tar_stream(
    stream: Any,
    compressed_size: int,
    max_entries: int,
    max_uncompressed: int,
    max_ratio: float,
) -> tuple[bool, str]:
    try:
        with tarfile.open(fileobj=stream, mode="r:*") as tf:
            total = 0
            count = 0
            for member in tf:
                count += 1
                if count > max_entries:
                    return False, "archive_too_many_entries"
                if _member_path_is_unsafe(member.name):
                    return False, "archive_unsafe_member_path"
                if member.issym() or member.islnk() or member.isdev():
                    return False, "archive_special_member_forbidden"
                if member.size < 0:
                    return False, "archive_corrupt"
                total += member.size
                if total > max_uncompressed:
                    return False, "archive_uncompressed_limit_exceeded"
                if total > _ARCHIVE_RATIO_MIN_UNCOMPRESSED and (total / compressed_size) > max_ratio:
                    return False, "archive_bomb_ratio_exceeded"
            return True, ""
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return False, "archive_corrupt"


def _validate_artifact_payload(data: bytes, filename: str) -> tuple[str | None, str]:
    """Blocking: validate bytes against size, MIME, image, and archive-bomb rules."""
    if not data:
        return None, "empty_file"
    if len(data) > int(settings.SHARED_ARTIFACT_MAX_BYTES):
        return None, "too_large"
    mime = sniff_artifact_mime(data, filename)
    if mime in SUPPORTED_MEDIA_MIMES:
        checked_mime, width_or_err, height = validate_image_bytes(data)
        if checked_mime is None or not isinstance(width_or_err, int) or height is None:
            return None, str(width_or_err)
        return checked_mime, ""
    if mime in ("application/zip", "application/x-tar", "application/gzip"):
        ok, err = _validate_archive_bytes(data, mime)
        if not ok:
            return None, err
    return mime, ""


def _write_blob_atomic(artifacts_dir: Path, relpath: str, data: bytes, expected_sha256: str) -> Path:
    """Blocking: atomically write content-addressed blob inside ``artifacts_dir`` without following symlinks."""
    if not _SAFE_STORAGE_NAME_RE.fullmatch(relpath):
        raise ValueError("invalid_storage_relpath")
    if artifacts_dir.is_symlink():
        raise OSError("shared_artifacts_dir_is_symlink")
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    if artifacts_dir.is_symlink():
        raise OSError("shared_artifacts_dir_is_symlink")
    resolved_dir = artifacts_dir.resolve(strict=True)
    dest = resolved_dir / relpath
    if dest.is_symlink():
        raise OSError("artifact_dest_is_symlink")
    if dest.exists():
        existing, err = read_regular_file_bounded(dest, max_bytes=int(settings.SHARED_ARTIFACT_MAX_BYTES))
        if existing is not None and not err:
            if hmac.compare_digest(hashlib.sha256(existing).hexdigest(), expected_sha256):
                resolved_existing = dest.resolve(strict=True)
                if is_within_root(resolved_existing, resolved_dir):
                    return resolved_existing
            # Never overwrite an existing blob that holds different content (prefix collision defense).
            raise ValueError("artifact_id_collision")

    tmp_path: Path | None = None
    try:
        candidate = resolved_dir / f".art_{secrets.token_hex(8)}.tmp"
        open_flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = os.open(str(candidate), open_flags, 0o600)
        tmp_path = candidate
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        if resolved_dir.is_symlink() or dest.is_symlink():
            raise OSError("artifact_target_became_symlink")
        os.replace(str(tmp_path), str(dest))
        tmp_path = None
        if dest.is_symlink():
            raise OSError("artifact_dest_is_symlink")
        resolved_dest = dest.resolve(strict=True)
        if not is_within_root(resolved_dest, resolved_dir):
            raise OSError("artifact_escaped_root")
        return resolved_dest
    except Exception:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(str(tmp_path))
        raise


def _snap_utf8_prefix(buf: bytes, n: int) -> bytes:
    """Return ``buf[:n]`` trimmed to the last complete UTF-8 codepoint boundary."""
    if n <= 0:
        return b""
    chunk = buf[:n]
    trim = 0
    while trim < 3 and trim < len(chunk) and (chunk[len(chunk) - 1 - trim] & 0xC0) == 0x80:
        trim += 1
    if trim < len(chunk):
        lead = chunk[len(chunk) - 1 - trim]
        expected_len = (
            4 if (lead & 0xF8) == 0xF0
            else 3 if (lead & 0xF0) == 0xE0
            else 2 if (lead & 0xE0) == 0xC0
            else 1
        )
        if trim + 1 < expected_len:
            return chunk[: len(chunk) - 1 - trim]
    return chunk


def _fit_utf8_prefix_to_tokens(
    data: bytes,
    start: int,
    max_byte_len: int,
    max_tokens: int,
    count_tokens_fn: Callable[[str], int],
) -> bytes:
    """Return the longest contiguous UTF-8-boundary slice of ``data[start:]`` within byte & token caps."""
    end_cap = min(len(data), start + max_byte_len)
    if end_cap <= start:
        return b""
    full_slice = data[start:end_cap]
    # Trim trailing incomplete UTF-8 continuation lead bytes when more bytes follow in data.
    def _snap_utf8(n: int) -> bytes:
        if n <= 0:
            return b""
        chunk = data[start : start + n]
        if start + n >= len(data):
            return chunk
        return _snap_utf8_prefix(chunk, len(chunk))

    snapped_full = _snap_utf8(len(full_slice))
    if count_tokens_fn(snapped_full.decode("utf-8", errors="replace")) <= max_tokens:
        return snapped_full

    lo = 0
    hi = len(full_slice)
    best = b""
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _snap_utf8(mid)
        if not cand:
            lo = mid + 1
            continue
        if count_tokens_fn(cand.decode("utf-8", errors="replace")) <= max_tokens:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    if not best and len(full_slice) > 0:
        # Always make forward progress by at least one UTF-8 character if max_tokens >= 1.
        for step in range(1, min(5, len(full_slice) + 1)):
            cand = _snap_utf8(step)
            if cand:
                return cand
        return full_slice[:1]
    return best


def _build_probe_payload(
    artifact: SharedArtifact,
    data: bytes,
    *,
    offset: int,
    max_bytes: int,
) -> dict[str, Any]:
    """Blocking: build bounded structural probe metadata and preview slice."""
    from utils.tokenize import count_tokens, truncate_to_tokens

    max_tokens = int(settings.SHARED_ARTIFACT_PROBE_MAX_TOKENS)
    safe_offset = max(0, min(int(offset), len(data)))
    safe_max = max(64, min(int(max_bytes), int(settings.SHARED_ARTIFACT_PROBE_MAX_BYTES)))
    structure: dict[str, Any] = {"kind": "binary"}
    preview = ""
    returned_bytes = 0
    has_more = False
    text_already_token_fitted = False

    if artifact.mime in _TEXT_MIMES:
        # Align start offset ONLY when safe_offset lands inside a valid multibyte UTF-8 sequence
        # (at most 3 continuation bytes after a matching lead byte), so arbitrary invalid 0x80 runs
        # never rewind backward across pages or stall pagination progress.
        if 0 < safe_offset < len(data) and (data[safe_offset] & 0xC0) == 0x80:
            back = 1
            while back <= 3 and safe_offset - back > 0 and (data[safe_offset - back] & 0xC0) == 0x80:
                back += 1
            lead_pos = safe_offset - back
            if lead_pos >= 0:
                lead = data[lead_pos]
                expected_len = (
                    4 if (lead & 0xF8) == 0xF0
                    else 3 if (lead & 0xF0) == 0xE0
                    else 2 if (lead & 0xE0) == 0xC0
                    else 0
                )
                if (
                    expected_len > back
                    and (lead_pos + expected_len) <= len(data)
                    and all((data[lead_pos + i] & 0xC0) == 0x80 for i in range(1, expected_len))
                ):
                    safe_offset = lead_pos
        total_lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
        structure = {"kind": "text", "total_lines": total_lines, "total_bytes": len(data)}
        # Fit a contiguous source prefix to BOTH safe_max bytes and max_tokens so returned_bytes
        # and has_more reflect the exact bytes represented in preview with zero skipped tail.
        chunk = _fit_utf8_prefix_to_tokens(data, safe_offset, safe_max, max_tokens, count_tokens)
        preview = chunk.decode("utf-8", errors="replace")
        returned_bytes = len(chunk)
        has_more = (safe_offset + returned_bytes) < len(data)
        text_already_token_fitted = True
    elif artifact.mime in SUPPORTED_MEDIA_MIMES:
        checked_mime, width_or_err, height = validate_image_bytes(data)
        structure = {
            "kind": "image",
            "mime": checked_mime or artifact.mime,
            "width": width_or_err if isinstance(width_or_err, int) else None,
            "height": height,
        }
        preview = f"[image {artifact.mime} {structure['width']}x{structure['height']}, {len(data)} bytes]"
    elif artifact.mime == "application/zip":
        entries: list[dict[str, Any]] = []
        total_entries = 0
        total_uncompressed = 0
        structure_chars = 0
        with contextlib.suppress(zipfile.BadZipFile, OSError):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                total_entries = len(infos)
                for info in infos:
                    total_uncompressed += max(0, info.file_size)
                    if len(entries) < _PROBE_MAX_ARCHIVE_ENTRIES and structure_chars < _PROBE_MAX_STRUCTURE_CHARS:
                        raw_name = str(info.filename or "")
                        bounded_name = (
                            raw_name[: _PROBE_MAX_ENTRY_NAME_CHARS - 1] + "…"
                            if len(raw_name) > _PROBE_MAX_ENTRY_NAME_CHARS
                            else raw_name
                        )
                        entry_cost = len(bounded_name) + 24
                        if entries and (structure_chars + entry_cost) > _PROBE_MAX_STRUCTURE_CHARS:
                            continue
                        entries.append({"name": bounded_name, "size": info.file_size})
                        structure_chars += entry_cost
        structure = {
            "kind": "zip",
            "total_entries": total_entries,
            "total_uncompressed_bytes": total_uncompressed,
            "entries": entries,
            "entries_truncated": total_entries > len(entries),
        }
        preview = "\n".join(f"- {item['name']} ({item['size']} B)" for item in entries)
        has_more = total_entries > len(entries)
    elif artifact.mime in ("application/x-tar", "application/gzip"):
        entries = []
        total_entries = 0
        total_uncompressed = 0
        structure_chars = 0
        is_tar = False
        with contextlib.suppress(tarfile.TarError, OSError, EOFError):
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                is_tar = True
                for member in tf:
                    total_entries += 1
                    total_uncompressed += max(0, member.size)
                    if len(entries) < _PROBE_MAX_ARCHIVE_ENTRIES and structure_chars < _PROBE_MAX_STRUCTURE_CHARS:
                        raw_name = str(member.name or "")
                        bounded_name = (
                            raw_name[: _PROBE_MAX_ENTRY_NAME_CHARS - 1] + "…"
                            if len(raw_name) > _PROBE_MAX_ENTRY_NAME_CHARS
                            else raw_name
                        )
                        entry_cost = len(bounded_name) + 24
                        if entries and (structure_chars + entry_cost) > _PROBE_MAX_STRUCTURE_CHARS:
                            continue
                        entries.append({"name": bounded_name, "size": member.size})
                        structure_chars += entry_cost
        if is_tar:
            structure = {
                "kind": "tar",
                "total_entries": total_entries,
                "total_uncompressed_bytes": total_uncompressed,
                "entries": entries,
                "entries_truncated": total_entries > len(entries),
            }
            preview = "\n".join(f"- {item['name']} ({item['size']} B)" for item in entries)
            has_more = total_entries > len(entries)
        else:
            structure = {"kind": "gzip", "compressed_bytes": len(data)}
            preview = f"[gzip archive, {len(data)} bytes]"
    elif artifact.mime == "application/pdf":
        header_line = data[:64].splitlines()[0].decode("ascii", errors="replace") if data else ""
        structure = {"kind": "pdf", "header": header_line, "size_bytes": len(data)}
        preview = f"[pdf {header_line}, {len(data)} bytes]"
    else:
        structure = {"kind": "binary", "mime": artifact.mime, "size_bytes": len(data)}
        preview = f"[binary {artifact.mime}, {len(data)} bytes]"

    if preview and not text_already_token_fitted:
        preview = truncate_to_tokens(preview, max_tokens)

    result: dict[str, Any] = {
        "ok": True,
        "artifact_id": artifact.id,
        "filename": artifact.filename,
        "mime": artifact.mime,
        "size_bytes": artifact.size_bytes,
        "sha256": artifact.sha256,
        "offset": safe_offset,
        "returned_bytes": returned_bytes,
        "has_more": has_more,
        "structure": structure,
        "preview": preview,
    }

    def _serialized_tokens(obj: dict[str, Any]) -> int:
        return int(count_tokens(json.dumps(obj, ensure_ascii=False)))

    if _serialized_tokens(result) <= max_tokens:
        return result

    # Jointly fit metadata, structural archive entries, and preview inside max_tokens
    # so the complete serialized JSON response never exceeds SHARED_ARTIFACT_PROBE_MAX_TOKENS.
    if isinstance(structure, dict) and isinstance(structure.get("entries"), list):
        all_entries = list(structure["entries"])
        total_arch_entries = int(structure.get("total_entries", len(all_entries)))
        is_archive_preview = structure.get("kind") in ("zip", "tar")
        lo, hi = 0, len(all_entries)
        best_k = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            cand_entries = all_entries[:mid]
            structure["entries"] = cand_entries
            structure["entries_truncated"] = total_arch_entries > mid
            result["has_more"] = total_arch_entries > mid
            if is_archive_preview:
                result["preview"] = "\n".join(
                    f"- {item['name']} ({item['size']} B)" for item in cand_entries
                )
            if _serialized_tokens(result) <= max_tokens:
                best_k = mid
                lo = mid + 1
            else:
                hi = mid - 1
        kept_entries = all_entries[:best_k]
        structure["entries"] = kept_entries
        structure["entries_truncated"] = total_arch_entries > best_k
        result["has_more"] = total_arch_entries > best_k
        if is_archive_preview:
            result["preview"] = "\n".join(
                f"- {item['name']} ({item['size']} B)" for item in kept_entries
            )
            if best_k == 0 and all_entries:
                # Preserve a bounded preview line even when a single entry name exceeded structure budget.
                first_line = f"- {all_entries[0]['name']} ({all_entries[0]['size']} B)"
                result["preview"] = truncate_to_tokens(first_line, max(16, max_tokens // 3))

    if _serialized_tokens(result) > max_tokens and result["preview"]:
        if artifact.mime in _TEXT_MIMES:
            # Re-fit exact UTF-8 byte prefix so returned_bytes and has_more stay contiguous.
            orig_chunk = data[safe_offset : safe_offset + returned_bytes]
            lo_b, hi_b = 0, len(orig_chunk)
            best_chunk = b""
            while lo_b <= hi_b:
                mid_b = (lo_b + hi_b) // 2
                cand = _snap_utf8_prefix(orig_chunk, mid_b)
                result["preview"] = cand.decode("utf-8", errors="replace")
                result["returned_bytes"] = len(cand)
                result["has_more"] = (safe_offset + len(cand)) < len(data)
                if _serialized_tokens(result) <= max_tokens:
                    best_chunk = cand
                    lo_b = mid_b + 1
                else:
                    hi_b = mid_b - 1
            result["preview"] = best_chunk.decode("utf-8", errors="replace")
            result["returned_bytes"] = len(best_chunk)
            result["has_more"] = (safe_offset + len(best_chunk)) < len(data)
        else:
            orig_preview = str(result["preview"])
            lo_c, hi_c = 0, len(orig_preview)
            best_c = 0
            while lo_c <= hi_c:
                mid_c = (lo_c + hi_c) // 2
                result["preview"] = orig_preview[:mid_c]
                if _serialized_tokens(result) <= max_tokens:
                    best_c = mid_c
                    lo_c = mid_c + 1
                else:
                    hi_c = mid_c - 1
            result["preview"] = orig_preview[:best_c]
            if best_c < len(orig_preview):
                result["has_more"] = True

    if _serialized_tokens(result) > max_tokens and result["filename"]:
        orig_fn = str(result["filename"])
        lo_f, hi_f = 0, len(orig_fn)
        best_f = 0
        while lo_f <= hi_f:
            mid_f = (lo_f + hi_f) // 2
            result["filename"] = (orig_fn[:mid_f] + "…") if mid_f < len(orig_fn) else orig_fn
            if _serialized_tokens(result) <= max_tokens:
                best_f = mid_f
                lo_f = mid_f + 1
            else:
                hi_f = mid_f - 1
        result["filename"] = (orig_fn[:best_f] + "…") if best_f < len(orig_fn) else orig_fn
        result["has_more"] = True

    return result


def _row_to_artifact(row: Any) -> SharedArtifact:
    return SharedArtifact(
        id=str(row["id"]),
        sha256=str(row["sha256"]),
        filename=str(row["filename"] or ""),
        mime=str(row["mime"] or "application/octet-stream"),
        size_bytes=int(row["size_bytes"] or 0),
        storage_relpath=str(row["storage_relpath"]),
        source_channel_slug=str(row["source_channel_slug"] or ""),
        created_at=float(row["created_at"]),
        expires_at=float(row["expires_at"]),
        deleted_at=float(row["deleted_at"]) if row["deleted_at"] is not None else None,
    )


def _win32_final_path_for_fd(fd: int) -> Path | None:
    """Resolve the canonical filesystem path of an open file descriptor on Windows."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        get_final = ctypes.windll.kernel32.GetFinalPathNameByHandleW
        get_final.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        get_final.restype = ctypes.c_uint32
        needed = int(get_final(handle, None, 0, 0))
        if needed <= 0 or needed > 32_768:
            return None
        buf = ctypes.create_unicode_buffer(needed + 1)
        written = int(get_final(handle, buf, needed + 1, 0))
        if written <= 0 or written > needed:
            return None
        raw = buf.value
        if raw.startswith("\\\\?\\UNC\\"):
            raw = "\\\\" + raw[8:]
        elif raw.startswith("\\\\?\\"):
            raw = raw[4:]
        return Path(raw)
    except Exception:  # noqa: BLE001 - fail closed if final handle path cannot be resolved
        return None


def _read_fd_bounded(fd: int, *, max_bytes: int) -> tuple[bytes | None, str]:
    """Read a regular open file descriptor up to ``max_bytes``."""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not_regular_file"
        if st.st_size <= 0:
            return None, "empty_file"
        if st.st_size > max_bytes:
            return None, "too_large"
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            chunk = os.read(fd, min(65_536, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total == 0:
            return None, "empty_file"
        if total > max_bytes:
            return None, "too_large"
        return b"".join(chunks), ""
    except OSError:
        return None, "read_error"


def _read_file_within_approved_roots_bounded(
    raw_path: str,
    allowed_roots: Iterable[str | os.PathLike[str]],
    *,
    max_bytes: int,
) -> tuple[bytes | None, str, str]:
    """Open and read ``raw_path`` without intermediate-directory symlink swap TOCTOU.

    Assumes the approved root directories themselves (and their host-managed ancestor
    directories, which may legitimately traverse platform symlinks such as macOS
    ``/var -> /private/var``) are not writable by untrusted actors. On POSIX, walks
    every relative component underneath the matched approved root via ``dir_fd`` with
    ``O_DIRECTORY | O_NOFOLLOW``. On Windows, verifies the opened OS file handle's
    final path via ``GetFinalPathNameByHandleW`` lies strictly inside the matched
    approved root before reading a single byte.
    """
    roots = normalize_approved_roots(allowed_roots)
    if not roots:
        return None, "", "outside_approved_roots"
    resolved = is_path_within_approved_roots(raw_path, roots)
    if resolved is None:
        return None, "", "outside_approved_roots"
    matched_root = next((r for r in roots if is_within_root(resolved, r)), None)
    if matched_root is None:
        return None, "", "outside_approved_roots"

    # POSIX: walk relative components using dir_fd + O_NOFOLLOW so an intermediate dir swap cannot escape.
    if os.name != "nt":
        if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd):
            # Fail closed rather than falling back to a racy lstat/fstat check on exotic non-Windows platforms.
            return None, "", "unsupported_platform_open_flags"
        try:
            rel_parts = resolved.relative_to(matched_root).parts
        except ValueError:
            return None, "", "outside_approved_roots"
        if not rel_parts:
            return None, "", "outside_approved_roots"
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        cur_fd: int | None = None
        leaf_fd: int | None = None
        try:
            cur_fd = os.open(str(matched_root), dir_flags)
            for part in rel_parts[:-1]:
                next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = next_fd
            leaf_fd = os.open(rel_parts[-1], file_flags, dir_fd=cur_fd)
            data, err = _read_fd_bounded(leaf_fd, max_bytes=max_bytes)
            return data, resolved.name, err
        except OSError:
            return None, "", "unreadable"
        finally:
            if leaf_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(leaf_fd)
            if cur_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(cur_fd)

    # Windows: verify the opened OS file handle's final path lies strictly inside matched_root before reading.
    try:
        pre_st = os.lstat(resolved)
    except OSError:
        return None, "", "unreadable"
    if not stat.S_ISREG(pre_st.st_mode):
        return None, "", "not_regular_file"
    open_flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(resolved), open_flags)
    except OSError:
        return None, "", "unreadable"
    try:
        final_path = _win32_final_path_for_fd(fd)
        if final_path is None or not is_within_root(final_path, matched_root):
            return None, "", "outside_approved_roots"
        data, err = _read_fd_bounded(fd, max_bytes=max_bytes)
        return data, resolved.name, err
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


class SharedArtifactStore:
    """Zero-copy content-addressed artifact store with per-channel grants and bounded probing."""

    def __init__(
        self,
        ledger: Ledger,
        paths: HostPaths,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ledger = ledger
        self._paths = paths
        self._clock = clock
        # Serializes blob writes/renewals against expiry reaping across disk + SQLite.
        self._io_lock = asyncio.Lock()

    async def ingest_bytes(
        self,
        data: bytes,
        *,
        filename: str = "artifact.bin",
        source_channel_slug: str = "",
        ttl_seconds: float | None = None,
        granted_by: str = "ingest",
    ) -> SharedArtifact:
        """Validate, deduplicate, persist, and register raw artifact bytes under ``F<hash16>``."""
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("data must be bytes")
        raw = bytes(data)
        safe_name = _sanitize_filename(filename)
        mime, err = await asyncio.to_thread(_validate_artifact_payload, raw, safe_name)
        if mime is None:
            raise ValueError(f"artifact_rejected:{err}")

        digest = hashlib.sha256(raw).hexdigest()
        relpath = digest
        artifact_id = f"F{digest[:16]}"
        ttl = (
            float(settings.SHARED_ARTIFACT_TTL_SECONDS)
            if ttl_seconds is None
            else max(60.0, float(ttl_seconds))
        )
        artifacts_dir = self._paths.shared_artifacts_dir()
        channel_slug = str(source_channel_slug or "").strip()

        async with self._io_lock:
            await asyncio.to_thread(_write_blob_atomic, artifacts_dir, relpath, raw, digest)

            def _upsert(conn: Any) -> SharedArtifact:
                now = float(self._clock())
                expires_at = now + ttl
                existing = conn.execute(
                    "SELECT * FROM shared_artifacts WHERE id = ?",
                    (artifact_id,),
                ).fetchone()
                if existing is not None:
                    if str(existing["sha256"]) != digest:
                        raise ValueError("artifact_id_collision")
                    new_expires = max(float(existing["expires_at"]), expires_at)
                    conn.execute(
                        "UPDATE shared_artifacts SET expires_at = ?, deleted_at = NULL, storage_relpath = ? WHERE id = ?",
                        (new_expires, relpath, artifact_id),
                    )
                else:
                    conn.execute(
                        "INSERT INTO shared_artifacts "
                        "(id, sha256, filename, mime, size_bytes, storage_relpath, source_channel_slug, created_at, expires_at, deleted_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                        (
                            artifact_id,
                            digest,
                            safe_name,
                            mime,
                            len(raw),
                            relpath,
                            channel_slug,
                            now,
                            expires_at,
                        ),
                    )
                if channel_slug:
                    conn.execute(
                        "INSERT INTO artifact_grants (artifact_id, channel_slug, granted_by, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(artifact_id, channel_slug) DO UPDATE SET "
                        "granted_by = excluded.granted_by, "
                        "expires_at = CASE "
                        "WHEN artifact_grants.expires_at IS NULL OR excluded.expires_at IS NULL THEN NULL "
                        "WHEN excluded.expires_at > artifact_grants.expires_at THEN excluded.expires_at "
                        "ELSE artifact_grants.expires_at END",
                        (artifact_id, channel_slug, str(granted_by or "ingest"), now, expires_at),
                    )
                row = conn.execute("SELECT * FROM shared_artifacts WHERE id = ?", (artifact_id,)).fetchone()
                return _row_to_artifact(row)

            return await self._ledger.run(_upsert)

    async def ingest_file(
        self,
        path: str | os.PathLike[str],
        *,
        allowed_roots: Iterable[str | os.PathLike[str]],
        filename: str = "",
        source_channel_slug: str = "",
        ttl_seconds: float | None = None,
        granted_by: str = "ingest",
    ) -> SharedArtifact:
        """Read a local file strictly inside ``allowed_roots`` (TOCTOU-safe) and store as ``F<hash16>``."""
        raw_path = str(path or "").strip()
        if has_forbidden_path_syntax(raw_path):
            raise ValueError("artifact_rejected:invalid_path")

        def _read_checked() -> tuple[bytes, str]:
            data, resolved_name, err = _read_file_within_approved_roots_bounded(
                raw_path,
                allowed_roots,
                max_bytes=int(settings.SHARED_ARTIFACT_MAX_BYTES),
            )
            if data is None:
                raise ValueError(f"artifact_rejected:{err or 'unreadable'}")
            return data, filename or resolved_name

        data, resolved_name = await asyncio.to_thread(_read_checked)
        return await self.ingest_bytes(
            data,
            filename=resolved_name,
            source_channel_slug=source_channel_slug,
            ttl_seconds=ttl_seconds,
            granted_by=granted_by,
        )

    async def grant_access(
        self,
        artifact_id: str,
        channel_slug: str,
        *,
        granted_by: str = "",
        ttl_seconds: float | None = None,
    ) -> bool:
        """Grant ``channel_slug`` read/probe access to an active shared artifact."""
        aid = str(artifact_id or "").strip()
        slug = str(channel_slug or "").strip()
        if not SHARED_ARTIFACT_ID_RE.fullmatch(aid) or not slug:
            return False
        now = float(self._clock())
        grant_expires = (now + max(60.0, float(ttl_seconds))) if ttl_seconds is not None else None

        def _grant(conn: Any) -> bool:
            row = conn.execute(
                "SELECT expires_at, deleted_at FROM shared_artifacts WHERE id = ?",
                (aid,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None or float(row["expires_at"]) <= now:
                return False
            effective_expires = (
                min(grant_expires, float(row["expires_at"])) if grant_expires is not None else float(row["expires_at"])
            )
            conn.execute(
                "INSERT INTO artifact_grants (artifact_id, channel_slug, granted_by, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(artifact_id, channel_slug) DO UPDATE SET "
                "granted_by = excluded.granted_by, expires_at = excluded.expires_at",
                (aid, slug, str(granted_by or ""), now, effective_expires),
            )
            return True

        return await self._ledger.run(_grant)

    async def revoke_access(self, artifact_id: str, channel_slug: str) -> bool:
        """Revoke ``channel_slug`` explicit grant for ``artifact_id``."""
        aid = str(artifact_id or "").strip()
        slug = str(channel_slug or "").strip()
        if not SHARED_ARTIFACT_ID_RE.fullmatch(aid) or not slug:
            return False

        def _revoke(conn: Any) -> bool:
            cur = conn.execute(
                "DELETE FROM artifact_grants WHERE artifact_id = ? AND channel_slug = ?",
                (aid, slug),
            )
            return cur.rowcount > 0

        return await self._ledger.run(_revoke)

    async def get_artifact(
        self,
        artifact_id: str,
        *,
        channel_slug: str | None = None,
    ) -> SharedArtifact | None:
        """Fetch active artifact metadata; when ``channel_slug`` is supplied, enforce access grant."""
        aid = str(artifact_id or "").strip()
        if not SHARED_ARTIFACT_ID_RE.fullmatch(aid):
            return None
        now = float(self._clock())
        slug = str(channel_slug or "").strip() if channel_slug is not None else None

        def _get(conn: Any) -> SharedArtifact | None:
            row = conn.execute(
                "SELECT * FROM shared_artifacts WHERE id = ? AND deleted_at IS NULL AND expires_at > ?",
                (aid, now),
            ).fetchone()
            if row is None:
                return None
            if slug is not None:
                if not slug:
                    return None
                grant = conn.execute(
                    "SELECT expires_at FROM artifact_grants WHERE artifact_id = ? AND channel_slug = ?",
                    (aid, slug),
                ).fetchone()
                if grant is None:
                    return None
                if grant["expires_at"] is not None and float(grant["expires_at"]) <= now:
                    return None
            return _row_to_artifact(row)

        return await self._ledger.run(_get)

    async def can_access(self, artifact_id: str, channel_slug: str) -> bool:
        """Return True iff ``channel_slug`` holds a non-expired grant for an active artifact."""
        return (await self.get_artifact(artifact_id, channel_slug=channel_slug)) is not None

    async def list_for_channel(self, channel_slug: str, *, limit: int = 50) -> list[SharedArtifact]:
        """List active artifacts accessible to ``channel_slug`` ordered by newest first."""
        slug = str(channel_slug or "").strip()
        if not slug:
            return []
        now = float(self._clock())
        capped = max(1, min(int(limit), 200))

        def _list(conn: Any) -> list[SharedArtifact]:
            rows = conn.execute(
                "SELECT a.* FROM shared_artifacts a "
                "JOIN artifact_grants g ON g.artifact_id = a.id "
                "WHERE g.channel_slug = ? AND a.deleted_at IS NULL AND a.expires_at > ? "
                "AND (g.expires_at IS NULL OR g.expires_at > ?) "
                "ORDER BY a.created_at DESC LIMIT ?",
                (slug, now, now, capped),
            ).fetchall()
            return [_row_to_artifact(row) for row in rows]

        return await self._ledger.run(_list)

    async def probe(
        self,
        artifact_id: str,
        channel_slug: str,
        *,
        offset: int = 0,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        """Inspect artifact metadata and a bounded preview slice strictly scoped to ``channel_slug``."""
        artifact = await self.get_artifact(artifact_id, channel_slug=channel_slug)
        if artifact is None:
            return {"ok": False, "error": "not_found_or_denied", "artifact_id": str(artifact_id or "")}

        artifacts_dir = self._paths.shared_artifacts_dir()
        limit_bytes = (
            int(settings.SHARED_ARTIFACT_PROBE_MAX_BYTES)
            if max_bytes is None
            else int(max_bytes)
        )

        def _read_and_probe() -> dict[str, Any]:
            if not _SAFE_STORAGE_NAME_RE.fullmatch(artifact.storage_relpath):
                return {"ok": False, "error": "invalid_storage_path", "artifact_id": artifact.id}
            if artifacts_dir.is_symlink() or not artifacts_dir.is_dir():
                return {"ok": False, "error": "storage_missing", "artifact_id": artifact.id}
            resolved_dir = artifacts_dir.resolve(strict=True)
            target = resolved_dir / artifact.storage_relpath
            if target.is_symlink() or not target.exists():
                return {"ok": False, "error": "blob_missing", "artifact_id": artifact.id}
            try:
                resolved_target = target.resolve(strict=True)
            except FileNotFoundError:
                return {"ok": False, "error": "blob_missing", "artifact_id": artifact.id}
            except OSError:
                return {"ok": False, "error": "unreadable", "artifact_id": artifact.id}
            if not is_within_root(resolved_target, resolved_dir):
                return {"ok": False, "error": "blob_escaped_root", "artifact_id": artifact.id}
            data, err = read_regular_file_bounded(
                resolved_target,
                max_bytes=int(settings.SHARED_ARTIFACT_MAX_BYTES),
            )
            if data is None:
                return {"ok": False, "error": err or "unreadable", "artifact_id": artifact.id}
            if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), artifact.sha256):
                return {"ok": False, "error": "digest_mismatch", "artifact_id": artifact.id}
            return _build_probe_payload(artifact, data, offset=offset, max_bytes=limit_bytes)

        return await asyncio.to_thread(_read_and_probe)

    async def reap_expired(self, now: float | None = None) -> dict[str, int]:
        """Remove expired blobs, unregistered orphan blobs, and expired grants under ``_io_lock``."""
        async with self._io_lock:
            ts = float(self._clock()) if now is None else float(now)

            def _select_state(conn: Any) -> tuple[list[tuple[str, str]], set[str]]:
                exp_rows = conn.execute(
                    "SELECT id, storage_relpath FROM shared_artifacts "
                    "WHERE deleted_at IS NULL AND expires_at <= ?",
                    (ts,),
                ).fetchall()
                expired_list = [(str(r["id"]), str(r["storage_relpath"])) for r in exp_rows]
                live_rows = conn.execute(
                    "SELECT storage_relpath FROM shared_artifacts "
                    "WHERE deleted_at IS NULL AND expires_at > ?",
                    (ts,),
                ).fetchall()
                live_relpaths = {str(r["storage_relpath"]) for r in live_rows}
                return expired_list, live_relpaths

            expired, live_relpaths = await self._ledger.run(_select_state)
            artifacts_dir = self._paths.shared_artifacts_dir()
            # Use wall clock for filesystem mtime checks on temp files.
            fs_now = time.time()

            def _unlink_blobs_and_orphans() -> tuple[list[str], int, int]:
                reaped_ids: list[str] = []
                freed = 0
                orphans_removed = 0
                if not artifacts_dir.exists() or artifacts_dir.is_symlink():
                    return [aid for aid, _ in expired], 0, 0
                resolved_dir = artifacts_dir.resolve(strict=True)
                expired_relpaths: set[str] = set()
                for aid, relpath in expired:
                    if not _SAFE_STORAGE_NAME_RE.fullmatch(relpath):
                        reaped_ids.append(aid)
                        continue
                    expired_relpaths.add(relpath)
                    target = resolved_dir / relpath
                    try:
                        st = os.lstat(target)
                    except FileNotFoundError:
                        reaped_ids.append(aid)
                        continue
                    except OSError:
                        continue
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        continue
                    try:
                        resolved = target.resolve(strict=True)
                        if not is_within_root(resolved, resolved_dir):
                            continue
                        os.unlink(resolved)
                        freed += int(st.st_size)
                        reaped_ids.append(aid)
                    except FileNotFoundError:
                        reaped_ids.append(aid)
                    except OSError:
                        logger.warning("failed to unlink expired shared artifact %s", aid)

                # Sweep unregistered orphan blobs (e.g. crash between atomic disk write and SQLite upsert)
                # and stale temp files. Safe because _io_lock serializes ingest_bytes with reap_expired.
                try:
                    with os.scandir(resolved_dir) as it:
                        for entry in it:
                            name = entry.name
                            if name in live_relpaths or name in expired_relpaths:
                                continue
                            is_orphan_blob = _SAFE_STORAGE_NAME_RE.fullmatch(name) is not None
                            is_orphan_tmp = _ORPHAN_TMP_RE.fullmatch(name) is not None
                            if not is_orphan_blob and not is_orphan_tmp:
                                continue
                            try:
                                st = entry.stat(follow_symlinks=False)
                            except OSError:
                                continue
                            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                                continue
                            if is_orphan_tmp and (fs_now - float(st.st_mtime)) < _ORPHAN_TMP_STALE_SECONDS:
                                continue
                            try:
                                cand = Path(entry.path).resolve(strict=True)
                                if not is_within_root(cand, resolved_dir):
                                    continue
                                os.unlink(cand)
                                freed += int(st.st_size)
                                orphans_removed += 1
                            except FileNotFoundError:
                                continue
                            except OSError:
                                logger.warning("failed to unlink orphan shared artifact blob %s", name)
                except OSError:
                    # Best-effort orphan sweep: ignore directory scan errors if storage dir was removed or unreadable.
                    pass
                return reaped_ids, freed, orphans_removed

            unlink_task = asyncio.ensure_future(asyncio.to_thread(_unlink_blobs_and_orphans))
            cancelled_during_unlink = False
            while not unlink_task.done():
                try:
                    await asyncio.shield(unlink_task)
                except asyncio.CancelledError:
                    cancelled_during_unlink = True
            reaped_ids, freed_bytes, orphans_removed = unlink_task.result()

            def _mark_deleted(conn: Any) -> None:
                for aid in reaped_ids:
                    cur = conn.execute(
                        "UPDATE shared_artifacts SET deleted_at = ? "
                        "WHERE id = ? AND deleted_at IS NULL AND expires_at <= ?",
                        (ts, aid, ts),
                    )
                    if cur.rowcount > 0:
                        conn.execute("DELETE FROM artifact_grants WHERE artifact_id = ?", (aid,))
                # Always prune expired channel grants even when no artifacts expired in this pass.
                conn.execute(
                    "DELETE FROM artifact_grants WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (ts,),
                )

            mark_task = asyncio.ensure_future(self._ledger.run(_mark_deleted))
            while not mark_task.done():
                try:
                    await asyncio.shield(mark_task)
                except asyncio.CancelledError:
                    cancelled_during_unlink = True
            mark_task.result()
            if cancelled_during_unlink:
                raise asyncio.CancelledError
            return {
                "reaped": len(reaped_ids),
                "freed_bytes": freed_bytes,
                "orphans_removed": orphans_removed,
            }
