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

"""Controlled local media artifact extraction, containment, and image-gen contract.

This module stays strictly inside the ``nekopower/host/`` layering boundary:
it imports only the Python standard library and ``config.nekopower_settings``,
loading Pillow lazily inside binary-validation helpers so startup stays free.

Responsibilities:

1. Extract candidate local image references from explicit ``report`` artifact
   paths and Markdown image links in report text.
2. Enforce strict filesystem containment: candidate paths are resolved via
   ``Path.resolve(strict=True)`` and accepted only when the final regular-file
   realpath stays strictly inside approved task-agent output roots (for example
   the session ``outputs/`` directory or commission ``workdir``). Paths
   escaping approved roots via parent traversal or symlinks, symlink loops,
   filesystem roots, UNC escapes, alternate data streams, and non-regular files
   are rejected.
3. Enforce strict binary validation: magic-byte MIME sniffing
   (PNG/JPEG/WebP/GIF only), Pillow format/pixel/frame verification plus
   primary-frame decode, and configured byte/count caps — executed off the
   event loop via ``asyncio.to_thread``.
4. Provide standardized request/result validators and builders for optional
   image-generation / image-editing plugins without hardcoding any vendor API
   into the core runtime.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import io
import os
import re
import secrets
import stat
import warnings
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from config.nekopower_settings import (
    IMAGE_GEN_MAX_REFERENCE_IMAGES,
    TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
    TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT,
    TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
)

MEDIA_ARTIFACTS_OUTPUT_HINT = (
    "The generated image(s) have already been displayed inline to the user; "
    "do not repeat raw local file paths or paste duplicate image links."
)
"""Companion-facing delivery note attached once inline chat rendering succeeds."""

SUPPORTED_MEDIA_MIMES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)


def artifact_id(index: int, entry: Mapping[str, Any]) -> str:
    """Return the id a page asks for an artifact of a commission by: where it stands in the archive, and what it is.

    Of a file that is no image, what it is called for what it is counts too:
    the same bytes are read one way as ``.txt`` and another as ``.md``.
    """
    raw_sha = str(entry.get("sha256") or "").strip().lower()
    suffix = raw_sha[:16] if len(raw_sha) >= 16 and all(ch in "0123456789abcdef" for ch in raw_sha[:16]) else "item"
    if str(entry.get("mime") or "").strip().lower() not in SUPPORTED_MEDIA_MIMES:
        kind = Path(str(entry.get("filename") or "")).suffix.lower()
        if kind[1:].isascii() and kind[1:].isalnum():
            suffix += kind
    return f"a{index}-{suffix}"
_MIME_TO_PIL_FORMAT: dict[str, str] = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
    "image/gif": "GIF",
}
_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_MARKDOWN_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\]\r\n]{0,200})\]\(\s*(?:<(?P<angle>[^>\r\n]+)>|(?P<bare>[^\s)\r\n]+))(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MAX_IMAGE_DIMENSION = 16_384
_MAX_ALT_CHARS = 200
_IMAGE_GEN_MODES = frozenset({"generate", "edit"})
_IMAGE_GEN_BACKGROUNDS = frozenset({"auto", "opaque", "transparent"})


@dataclass(frozen=True, slots=True)
class MediaArtifact:
    """Validated local image artifact ready for outbox transport and serving."""

    path: str
    mime: str
    alt: str
    filename: str
    size_bytes: int
    sha256: str
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize this artifact to a JSON-safe outbox payload dict."""
        return {
            "path": self.path,
            "mime": self.mime,
            "alt": self.alt,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True, slots=True)
class CollectedMediaArtifacts:
    """Outcome of collecting and validating media artifacts for one report."""

    artifacts: tuple[MediaArtifact, ...]
    output_hint: str
    rejected: tuple[tuple[str, str], ...] = ()

    def to_payload_list(self) -> list[dict[str, Any]]:
        """Serialize validated artifacts for the outbox ``media_artifacts`` field."""
        return [item.to_dict() for item in self.artifacts]


def sniff_image_mime(data: bytes) -> str | None:
    """Sniff raster image MIME type strictly from magic bytes.

    Returns one of ``image/png``, ``image/jpeg``, ``image/webp``, or
    ``image/gif``; returns ``None`` for SVG, HTML, text, or unsupported binary
    formats.
    """
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def has_forbidden_path_syntax(raw: str) -> bool:
    """Return True when ``raw`` contains NUL, control chars, or Windows ADS syntax."""
    if not raw or any(ord(ch) < 32 for ch in raw):
        return True
    # Reject Windows alternate data streams such as "image.png:hidden".
    # Only a single drive colon at index 1 ("C:\...") is legitimate.
    first_colon = raw.find(":")
    if first_colon != -1:
        if first_colon != 1 or not raw[0].isalpha():
            return True
        if ":" in raw[2:]:
            return True
    return False


_has_forbidden_path_syntax = has_forbidden_path_syntax


def _is_unc_path(raw: str) -> bool:
    """Return True for UNC network paths such as ``\\\\server\\share`` or ``//server/share``."""
    return raw.startswith("\\\\") or raw.startswith("//")


def _unc_share_prefix(path: Path) -> str | None:
    """Return normalized ``//host/share`` prefix when ``path`` is a UNC path."""
    raw = str(path).replace("\\", "/")
    if not raw.startswith("//"):
        return None
    parts = [part for part in raw.split("/") if part]
    if len(parts) < 2:
        return None
    return f"//{parts[0].lower()}/{parts[1].lower()}"


def _is_filesystem_root(path: Path) -> bool:
    """Return True when ``path`` is a filesystem or drive root (e.g. ``/`` or ``C:\\``)."""
    return path.parent == path


def normalize_approved_roots(allowed_roots: Iterable[str | os.PathLike[str]]) -> list[Path]:
    """Resolve and filter approved root directories, skipping missing or root paths."""
    roots: list[Path] = []
    seen: set[str] = set()
    for item in allowed_roots:
        if not item:
            continue
        raw = str(item).strip()
        if not raw or _has_forbidden_path_syntax(raw):
            continue
        try:
            resolved = Path(raw).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not resolved.is_dir() or _is_filesystem_root(resolved):
            continue
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        seen.add(key)
        roots.append(resolved)
    return roots


_normalize_approved_roots = normalize_approved_roots


def is_within_root(candidate: Path, root: Path) -> bool:
    """Return True when resolved ``candidate`` lies strictly inside ``root``."""
    if _is_filesystem_root(root):
        return False
    cand_unc = _unc_share_prefix(candidate)
    root_unc = _unc_share_prefix(root)
    if cand_unc != root_unc:
        return False
    norm_cand = os.path.normcase(str(candidate))
    norm_root = os.path.normcase(str(root))
    if norm_cand == norm_root:
        return False
    try:
        return os.path.commonpath([norm_cand, norm_root]) == norm_root
    except ValueError:
        return False


_is_within_root = is_within_root


def is_path_within_approved_roots(
    path: str | os.PathLike[str],
    allowed_roots: Iterable[str | os.PathLike[str]],
) -> Path | None:
    """Resolve ``path`` strictly and return its realpath if inside ``allowed_roots``.

    Follows symlinks via ``Path.resolve(strict=True)`` and requires the final
    target to be a regular file strictly underneath one of the resolved
    non-root directories in ``allowed_roots``. Returns ``None`` otherwise.
    """
    raw = str(path or "").strip()
    if _has_forbidden_path_syntax(raw):
        return None
    roots = _normalize_approved_roots(allowed_roots)
    if not roots:
        return None
    return _resolve_candidate_in_roots(raw, roots)


def _candidate_paths_for_raw(raw: str, roots: Sequence[Path]) -> list[Path]:
    """Generate concrete candidate paths for absolute or relative ``raw``."""
    cleaned = raw.strip()
    if not cleaned or _has_forbidden_path_syntax(cleaned):
        return []
    # Reject explicit URL schemes other than local paths handled before this helper.
    scheme_match = _SCHEME_RE.match(cleaned)
    if scheme_match and not _WIN_DRIVE_PREFIX_RE.match(cleaned):
        return []

    raw_path = Path(cleaned)
    if raw_path.is_absolute() or _is_unc_path(cleaned) or _WIN_DRIVE_PREFIX_RE.match(cleaned):
        return [raw_path]

    candidates: list[Path] = []
    # Try direct relative resolution against each approved root in order.
    for root in roots:
        candidates.append(root / raw_path)
    # Convenience for agents citing "outputs/foo.png" when outputs/ itself is an approved root.
    parts = raw_path.parts
    if len(parts) >= 2 and parts[0].lower() == "outputs":
        tail = Path(*parts[1:])
        for root in roots:
            if root.name.lower() == "outputs":
                candidates.append(root / tail)
    return candidates


def _resolve_candidate_in_roots(raw: str, roots: Sequence[Path]) -> Path | None:
    """Resolve ``raw`` against ``roots`` and verify strict containment + regular file."""
    for candidate in _candidate_paths_for_raw(raw, roots):
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not any(_is_within_root(resolved, root) for root in roots):
            continue
        try:
            st = os.lstat(resolved)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        return resolved
    return None


resolve_in_roots = _resolve_candidate_in_roots


def _decode_markdown_target(raw_target: str) -> str | None:
    """Decode one Markdown image target into a local filesystem path, or None."""
    target = raw_target.strip()
    if not target:
        return None
    # Strip optional query/fragment only for file:// URIs; local filenames rarely carry them.
    lower = target.lower()
    if lower.startswith(("http:", "https:", "data:", "blob:", "javascript:", "vbscript:", "mailto:")):
        return None
    if lower.startswith("file:"):
        try:
            parsed = urlparse(target)
        except ValueError:
            return None
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            # Reject remote file://host/share references.
            return None
        decoded = unquote(parsed.path or "")
        # On Windows urlparse("file:///C:/a/b.png").path yields "/C:/a/b.png".
        if re.match(r"^/[A-Za-z]:/", decoded):
            decoded = decoded[1:]
        return decoded if decoded else None
    if _SCHEME_RE.match(target) and not _WIN_DRIVE_PREFIX_RE.match(target):
        return None
    # Unquote percent-encoded spaces in relative Markdown links such as "my%20chart.png".
    decoded = unquote(target) if "%" in target else target
    return decoded


def extract_markdown_local_image_links(text: str) -> list[tuple[str, str]]:
    """Extract ``(local_path, alt)`` tuples from Markdown image syntax in ``text``.

    External URLs (``http://``, ``https://``, ``data:``, ``blob:``, etc.) are
    ignored. Containment and binary validity are NOT checked here — callers
    must validate every returned path via ``collect_media_artifacts``.
    """
    if not text:
        return []
    found: list[tuple[str, str]] = []
    for match in _MARKDOWN_IMAGE_RE.finditer(text):
        raw_target = match.group("angle") or match.group("bare") or ""
        local_path = _decode_markdown_target(raw_target)
        if not local_path:
            continue
        alt = (match.group("alt") or "").strip()[:_MAX_ALT_CHARS]
        found.append((local_path, alt))
    return found


def read_regular_file_bounded(path: Path, *, max_bytes: int) -> tuple[bytes | None, str]:
    """Read a regular file up to ``max_bytes`` with symlink and TOCTOU identity checks."""
    try:
        pre_st = os.lstat(path)
    except OSError:
        return None, "unreadable"
    if not stat.S_ISREG(pre_st.st_mode):
        return None, "not_regular_file"

    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None, "unreadable"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not_regular_file"
        if pre_st.st_ino or st.st_ino:
            if st.st_dev != pre_st.st_dev or st.st_ino != pre_st.st_ino:
                return None, "identity_mismatch"
        elif st.st_size != pre_st.st_size or st.st_mtime_ns != pre_st.st_mtime_ns:
            return None, "identity_mismatch"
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
    finally:
        with contextlib.suppress(OSError):
            # Best-effort descriptor cleanup; ignore errors if already closed.
            os.close(fd)


_read_regular_file_bounded = read_regular_file_bounded


def validate_image_bytes(
    data: bytes,
    *,
    max_pixels: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
    max_animation_frames: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
) -> tuple[str, int, int] | tuple[None, str, None]:
    """Verify magic bytes + Pillow format/dimensions and primary-frame decode, returning ``(mime, width, height)``."""
    mime = sniff_image_mime(data)
    if mime is None or mime not in SUPPORTED_MEDIA_MIMES:
        return None, "unsupported_mime", None

    expected_format = _MIME_TO_PIL_FORMAT[mime]
    # Lazy import keeps nekopower startup free of Pillow import cost.
    from PIL import Image, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as probe:
                if probe.format != expected_format:
                    return None, "format_mismatch", None
                width, height = probe.size
                if (
                    width <= 0
                    or height <= 0
                    or width > _MAX_IMAGE_DIMENSION
                    or height > _MAX_IMAGE_DIMENSION
                    or width * height > max_pixels
                ):
                    return None, "dimensions_exceeded", None
                n_frames = max(1, int(getattr(probe, "n_frames", 1) or 1))
                if n_frames > max_animation_frames:
                    return None, "too_many_frames", None
                if n_frames > 1 and n_frames * width * height > max_pixels:
                    return None, "dimensions_exceeded", None
                probe.verify()
            # Re-open after verify() to decode primary-frame raster data and catch truncated streams.
            with Image.open(io.BytesIO(data)) as decoded:
                if decoded.format != expected_format:
                    return None, "format_mismatch", None
                decoded.load()
    except Image.DecompressionBombError:
        return None, "dimensions_exceeded", None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        return None, "corrupt_image", None

    return mime, int(width), int(height)


_validate_image_bytes = validate_image_bytes


def stage_artifact_bytes(
    data: bytes,
    *,
    digest: str,
    name: str,
    stage_dir: str | os.PathLike[str],
    anchor_root: str | os.PathLike[str] | None = None,
    forbidden_roots: Sequence[Path] = (),
) -> Path | None:
    """Persist validated bytes atomically as ``name`` inside ``stage_dir`` anchored under ``anchor_root``."""
    raw_dir = str(stage_dir or "").strip()
    if not raw_dir or _has_forbidden_path_syntax(raw_dir):
        return None
    if not name or name in (".", "..") or Path(name).name != name or _has_forbidden_path_syntax(name):
        return None

    target_path = Path(raw_dir)
    if anchor_root is None:
        if _is_filesystem_root(target_path):
            return None
        anchor_path = target_path.parent
    else:
        raw_anchor = str(anchor_root or "").strip()
        if not raw_anchor or _has_forbidden_path_syntax(raw_anchor):
            return None
        anchor_path = Path(raw_anchor)

    try:
        rel_stage = target_path.relative_to(anchor_path)
    except ValueError:
        return None
    if any(part == ".." for part in rel_stage.parts):
        return None

    try:
        if anchor_path.is_symlink():
            return None
        if not anchor_path.exists():
            if os.path.lexists(anchor_path):
                return None
            anchor_path.mkdir(parents=True, exist_ok=True)
        if anchor_path.is_symlink():
            return None
        resolved_anchor = anchor_path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved_anchor.is_dir() or _is_filesystem_root(resolved_anchor):
        return None
    if any(_is_within_root(resolved_anchor, root) or resolved_anchor == root for root in forbidden_roots):
        return None

    current = resolved_anchor
    for part in rel_stage.parts:
        if part in ("", ".", ".."):
            return None
        current = current / part
        try:
            if current.is_symlink():
                return None
            if not current.exists():
                if os.path.lexists(current):
                    return None
                current.mkdir(parents=False, exist_ok=True)
            if current.is_symlink():
                return None
            current_resolved = current.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not current_resolved.is_dir() or not _is_within_root(current_resolved, resolved_anchor):
            return None
        current = current_resolved

    resolved_dir = current
    if not resolved_dir.is_dir() or _is_filesystem_root(resolved_dir):
        return None
    if any(_is_within_root(resolved_dir, root) or resolved_dir == root for root in forbidden_roots):
        return None

    dest = resolved_dir / name
    if dest.is_symlink():
        return None
    # Reuse an existing staged copy only when it is a verified regular file with matching digest.
    with contextlib.suppress(OSError, RuntimeError):
        # Best-effort reuse check; fall through to write a fresh staged file on read/resolve error.
        if dest.exists() and not dest.is_symlink():
            existing, err = _read_regular_file_bounded(dest, max_bytes=len(data))
            if (
                existing is not None
                and not err
                and hmac.compare_digest(hashlib.sha256(existing).hexdigest(), digest)
            ):
                resolved_existing = dest.resolve(strict=True)
                if _is_within_root(resolved_existing, resolved_dir) and _is_within_root(
                    resolved_existing, resolved_anchor
                ):
                    return resolved_existing

    tmp_path: Path | None = None
    try:
        candidate_tmp = resolved_dir / f".stage_{secrets.token_hex(8)}.tmp"
        open_flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = os.open(str(candidate_tmp), open_flags, 0o600)
        tmp_path = candidate_tmp
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        if resolved_dir.is_symlink() or dest.is_symlink():
            raise OSError("staging target became a symlink")
        os.replace(str(tmp_path), str(dest))
        tmp_path = None
        if dest.is_symlink():
            return None
        resolved_dest = dest.resolve(strict=True)
        st = os.lstat(resolved_dest)
        if (
            not stat.S_ISREG(st.st_mode)
            or not _is_within_root(resolved_dest, resolved_dir)
            or not _is_within_root(resolved_dest, resolved_anchor)
        ):
            return None
        return resolved_dest
    except (OSError, RuntimeError):
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                # Best-effort cleanup of the partial temp staging file.
                os.unlink(str(tmp_path))
        return None


def _sanitize_alt(alt: str, filename: str) -> str:
    """Return a clean, bounded alt text falling back to filename."""
    cleaned = " ".join(str(alt or "").split()).strip()
    if cleaned:
        return cleaned[:_MAX_ALT_CHARS]
    return str(filename or "image")[:_MAX_ALT_CHARS]


def ordered_roots(
    allowed_roots: Iterable[str | os.PathLike[str]], ephemeral: Sequence[Path] = ()
) -> list[Path]:
    """Resolve ``allowed_roots`` and order them the way a relative path is looked for in them.

    ``outputs/`` roots come first, then the authorized directories that are
    about to go (``ephemeral``, resolved already), then the others.
    """

    def _rank(root: Path) -> int:
        if root.name.lower() == "outputs":
            return 0
        return 1 if any(root == eroot or _is_within_root(root, eroot) for eroot in ephemeral) else 2

    # (``normalize_approved_roots`` has each of them once.)
    return sorted(_normalize_approved_roots(allowed_roots), key=_rank)


def collect_media_artifacts(
    *,
    explicit_paths: Iterable[str | os.PathLike[str] | Mapping[str, Any]] = (),
    text: str = "",
    allowed_roots: Iterable[str | os.PathLike[str]] = (),
    ephemeral_roots: Iterable[str | os.PathLike[str]] = (),
    stage_dir: str | os.PathLike[str] | None = None,
    stage_root: str | os.PathLike[str] | None = None,
    max_count: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT,
    max_bytes: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    max_pixels: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
    max_animation_frames: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
) -> CollectedMediaArtifacts:
    """Collect and validate local image artifacts strictly inside approved roots.

    Explicit paths (from ``report.artifacts``) take priority over Markdown image
    links found in ``text``. Duplicates by resolved path or ``(sha256, mime)``
    are skipped cleanly. When an already-authorized artifact inside
    ``allowed_roots`` also falls within ``ephemeral_roots`` (for example a Git
    worktree about to be removed after landing), its validated bytes are staged
    atomically into ``stage_dir`` before returning so async outbox delivery
    never reads a deleted worktree path. ``ephemeral_roots`` classifies staging
    only and never expands read authorization beyond ``allowed_roots``.
    """
    ephemeral = _normalize_approved_roots(ephemeral_roots)
    roots = ordered_roots(allowed_roots, ephemeral)

    candidates: list[tuple[str, str]] = []
    for entry in explicit_paths or ():
        if isinstance(entry, Mapping):
            raw_path = str(entry.get("path") or "").strip()
            alt = str(entry.get("alt") or "").strip()
        else:
            raw_path = str(entry or "").strip()
            alt = ""
        if raw_path:
            candidates.append((raw_path, alt))
    if text:
        candidates.extend(extract_markdown_local_image_links(text))

    if not candidates or max_count <= 0:
        return CollectedMediaArtifacts(artifacts=(), output_hint="")
    if not roots:
        return CollectedMediaArtifacts(
            artifacts=(),
            output_hint="",
            rejected=tuple((raw, "no_approved_roots") for raw, _ in candidates),
        )

    accepted: list[MediaArtifact] = []
    rejected: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    seen_digests: set[tuple[str, str]] = set()

    for raw, alt in candidates:
        if len(accepted) >= max_count:
            rejected.append((raw, "max_count_exceeded"))
            continue
        if _has_forbidden_path_syntax(raw):
            rejected.append((raw, "invalid_path"))
            continue
        resolved = _resolve_candidate_in_roots(raw, roots)
        if resolved is None:
            rejected.append((raw, "outside_approved_roots"))
            continue
        norm_key = os.path.normcase(str(resolved))
        if norm_key in seen_paths:
            continue
        seen_paths.add(norm_key)

        data, err = _read_regular_file_bounded(resolved, max_bytes=max_bytes)
        if data is None:
            rejected.append((raw, err or "unreadable"))
            continue
        mime, width_or_err, height = _validate_image_bytes(
            data,
            max_pixels=max_pixels,
            max_animation_frames=max_animation_frames,
        )
        if mime is None or not isinstance(width_or_err, int) or height is None:
            rejected.append((raw, str(width_or_err)))
            continue
        digest = hashlib.sha256(data).hexdigest()
        digest_key = (digest, mime)
        if digest_key in seen_digests:
            continue

        artifact_path = resolved
        if ephemeral and any(_is_within_root(resolved, eroot) for eroot in ephemeral):
            effective_stage_dir = (
                stage_dir
                if stage_dir is not None
                else (Path(stage_root) / ".report_media" if stage_root is not None else None)
            )
            if effective_stage_dir is None:
                rejected.append((raw, "stage_unavailable"))
                continue
            staged = stage_artifact_bytes(
                data,
                digest=digest,
                name=f"{digest[:24]}{_MIME_TO_EXT[mime]}",
                stage_dir=effective_stage_dir,
                anchor_root=stage_root,
                forbidden_roots=ephemeral,
            )
            if staged is None:
                rejected.append((raw, "stage_failed"))
                continue
            artifact_path = staged

        seen_digests.add(digest_key)
        filename = resolved.name or "image"
        accepted.append(
            MediaArtifact(
                path=str(artifact_path),
                mime=mime,
                alt=_sanitize_alt(alt, filename),
                filename=filename,
                size_bytes=len(data),
                sha256=digest,
                width=width_or_err,
                height=height,
            )
        )

    hint = MEDIA_ARTIFACTS_OUTPUT_HINT if accepted else ""
    return CollectedMediaArtifacts(
        artifacts=tuple(accepted),
        output_hint=hint,
        rejected=tuple(rejected),
    )


async def acollect_media_artifacts(
    *,
    explicit_paths: Iterable[str | os.PathLike[str] | Mapping[str, Any]] = (),
    text: str = "",
    allowed_roots: Iterable[str | os.PathLike[str]] = (),
    ephemeral_roots: Iterable[str | os.PathLike[str]] = (),
    stage_dir: str | os.PathLike[str] | None = None,
    stage_root: str | os.PathLike[str] | None = None,
    max_count: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT,
    max_bytes: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    max_pixels: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
    max_animation_frames: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
) -> CollectedMediaArtifacts:
    """Async wrapper around ``collect_media_artifacts`` keeping disk IO off the event loop."""
    return await asyncio.to_thread(
        collect_media_artifacts,
        explicit_paths=tuple(explicit_paths or ()),
        text=text,
        allowed_roots=tuple(allowed_roots or ()),
        ephemeral_roots=tuple(ephemeral_roots or ()),
        stage_dir=stage_dir,
        stage_root=stage_root,
        max_count=max_count,
        max_bytes=max_bytes,
        max_pixels=max_pixels,
        max_animation_frames=max_animation_frames,
    )


def read_validated_media_artifact(
    entry: Mapping[str, Any],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]] | None = None,
    max_bytes: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    max_pixels: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
    max_animation_frames: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
) -> tuple[bytes, MediaArtifact] | None:
    """Re-open and verify one serialized outbox ``media_artifacts`` entry before serving.

    Requires an exact ``sha256`` digest match against the host-recorded digest
    so TOCTOU file swaps or forged metadata are rejected. When ``allowed_roots``
    is supplied, containment inside those roots is also re-checked.
    """
    if not isinstance(entry, Mapping):
        return None
    raw_path = str(entry.get("path") or "").strip()
    expected_sha = str(entry.get("sha256") or "").strip().lower()
    expected_mime = str(entry.get("mime") or "").strip().lower()
    if (
        not raw_path
        or _has_forbidden_path_syntax(raw_path)
        or not _SHA256_RE.match(expected_sha)
        or expected_mime not in SUPPORTED_MEDIA_MIMES
    ):
        return None

    if allowed_roots is not None:
        resolved = is_path_within_approved_roots(raw_path, allowed_roots)
        if resolved is None:
            return None
    else:
        try:
            resolved = Path(raw_path).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if _is_filesystem_root(resolved):
            return None

    data, _err = _read_regular_file_bounded(resolved, max_bytes=max_bytes)
    if data is None:
        return None

    actual_sha = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual_sha, expected_sha):
        return None

    mime, width_or_err, height = _validate_image_bytes(
        data,
        max_pixels=max_pixels,
        max_animation_frames=max_animation_frames,
    )
    if mime != expected_mime or not isinstance(width_or_err, int) or height is None:
        return None

    filename = str(entry.get("filename") or resolved.name or "image").strip() or "image"
    alt = _sanitize_alt(str(entry.get("alt") or ""), filename)
    artifact = MediaArtifact(
        path=str(resolved),
        mime=mime,
        alt=alt,
        filename=filename,
        size_bytes=len(data),
        sha256=actual_sha,
        width=width_or_err,
        height=height,
    )
    return data, artifact


async def aread_validated_media_artifact(
    entry: Mapping[str, Any],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]] | None = None,
    max_bytes: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES,
    max_pixels: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS,
    max_animation_frames: int = TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES,
) -> tuple[bytes, MediaArtifact] | None:
    """Async wrapper around ``read_validated_media_artifact`` keeping disk IO off the event loop."""
    return await asyncio.to_thread(
        read_validated_media_artifact,
        dict(entry) if isinstance(entry, Mapping) else {},
        allowed_roots=tuple(allowed_roots) if allowed_roots is not None else None,
        max_bytes=max_bytes,
        max_pixels=max_pixels,
        max_animation_frames=max_animation_frames,
    )


# ---------------------------------------------------------------------------
# Standardized image-generation / image-editing plugin contract
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ImageGenRequest:
    """Validated input arguments for a standard image-generation/editing plugin."""

    mode: str
    prompt: str
    referenced_image_paths: tuple[str, ...] = ()
    num_last_images_to_include: int | None = None
    output_path: str | None = None
    size: str | None = None
    aspect_ratio: str | None = None
    background: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        """Serialize this request to a canonical JSON-ready dict."""
        out: dict[str, Any] = {
            "mode": self.mode,
            "prompt": self.prompt,
            "background": self.background,
        }
        if self.referenced_image_paths:
            out["referenced_image_paths"] = list(self.referenced_image_paths)
        if self.num_last_images_to_include is not None:
            out["num_last_images_to_include"] = self.num_last_images_to_include
        if self.output_path:
            out["output_path"] = self.output_path
        if self.size:
            out["size"] = self.size
        if self.aspect_ratio:
            out["aspect_ratio"] = self.aspect_ratio
        return out


@dataclass(frozen=True, slots=True)
class ImageGenResult:
    """Validated output envelope returned by a standard image-gen/edit plugin."""

    output_path: str
    output_hint: str = MEDIA_ARTIFACTS_OUTPUT_HINT
    mime: str | None = None
    width: int | None = None
    height: int | None = None
    alt: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize this result envelope to a canonical JSON-ready dict."""
        out: dict[str, Any] = {
            "output_path": self.output_path,
            "output_hint": self.output_hint,
        }
        if self.mime:
            out["mime"] = self.mime
        if self.width is not None:
            out["width"] = self.width
        if self.height is not None:
            out["height"] = self.height
        if self.alt:
            out["alt"] = self.alt
        return out


def validate_image_gen_request(
    payload: Mapping[str, Any],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]] | None = None,
    max_reference_images: int = IMAGE_GEN_MAX_REFERENCE_IMAGES,
) -> ImageGenRequest:
    """Validate a standardized image-generation / image-editing plugin request.

    Enforces:
    - ``mode`` in ``{"generate", "edit"}``
    - non-empty ``prompt``
    - ``referenced_image_paths`` and ``num_last_images_to_include`` are mutually
      exclusive
    - at most ``max_reference_images`` (default 5) reference images
    - ``mode == "edit"`` requires at least one reference image selector
    - when ``allowed_roots`` is provided, every explicit reference image path
      must resolve inside ``allowed_roots`` as a regular file
    """
    if not isinstance(payload, Mapping):
        raise ValueError("image-gen request must be a mapping")

    raw_mode = payload.get("mode")
    if not isinstance(raw_mode, str):
        raise ValueError("mode must be 'generate' or 'edit'")
    mode = raw_mode.strip().lower()
    if mode not in _IMAGE_GEN_MODES:
        raise ValueError("mode must be 'generate' or 'edit'")

    raw_prompt = payload.get("prompt")
    if not isinstance(raw_prompt, str) or not raw_prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    prompt = raw_prompt.strip()

    raw_refs = payload.get("referenced_image_paths")
    raw_num_last = payload.get("num_last_images_to_include")

    has_refs = raw_refs is not None and (
        isinstance(raw_refs, (str, bytes))
        or not isinstance(raw_refs, Sequence)
        or len(raw_refs) > 0
    )
    has_num_last = raw_num_last is not None
    if has_refs and has_num_last:
        raise ValueError(
            "referenced_image_paths and num_last_images_to_include are mutually exclusive"
        )

    referenced: list[str] = []
    if raw_refs is not None:
        if isinstance(raw_refs, (str, bytes)) or not isinstance(raw_refs, Sequence):
            raise ValueError("referenced_image_paths must be a list of file paths")
        if len(raw_refs) > max_reference_images:
            raise ValueError(
                f"referenced_image_paths accepts at most {max_reference_images} images"
            )
        normalized_roots = tuple(allowed_roots) if allowed_roots is not None else None
        for item in raw_refs:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("each entry in referenced_image_paths must be a non-empty string")
            cleaned = item.strip()
            if _has_forbidden_path_syntax(cleaned):
                raise ValueError(f"invalid reference image path: {cleaned!r}")
            if normalized_roots is not None:
                resolved = is_path_within_approved_roots(cleaned, normalized_roots)
                if resolved is None:
                    raise ValueError(f"reference image path escapes approved roots: {cleaned!r}")
                referenced.append(str(resolved))
            else:
                referenced.append(cleaned)

    num_last: int | None = None
    if has_num_last:
        if isinstance(raw_num_last, bool) or not isinstance(raw_num_last, int):
            raise ValueError("num_last_images_to_include must be an integer")
        if raw_num_last < 1 or raw_num_last > max_reference_images:
            raise ValueError(
                f"num_last_images_to_include must be between 1 and {max_reference_images}"
            )
        num_last = raw_num_last

    if mode == "edit" and not referenced and num_last is None:
        raise ValueError(
            "mode='edit' requires referenced_image_paths or num_last_images_to_include"
        )

    raw_output = payload.get("output_path")
    output_path: str | None = None
    if raw_output is not None:
        if not isinstance(raw_output, str) or not raw_output.strip():
            raise ValueError("output_path must be a non-empty string when provided")
        cleaned_out = raw_output.strip()
        if _has_forbidden_path_syntax(cleaned_out):
            raise ValueError(f"invalid output_path: {cleaned_out!r}")
        output_path = cleaned_out

    raw_size = payload.get("size")
    size = str(raw_size).strip() if isinstance(raw_size, str) and raw_size.strip() else None

    raw_ratio = payload.get("aspect_ratio")
    aspect_ratio = (
        str(raw_ratio).strip() if isinstance(raw_ratio, str) and raw_ratio.strip() else None
    )

    raw_bg = payload.get("background")
    if raw_bg is None:
        background = "auto"
    elif isinstance(raw_bg, str):
        background = raw_bg.strip().lower()
    else:
        raise ValueError("background must be 'auto', 'opaque', or 'transparent'")
    if background not in _IMAGE_GEN_BACKGROUNDS:
        raise ValueError("background must be 'auto', 'opaque', or 'transparent'")

    return ImageGenRequest(
        mode=mode,
        prompt=prompt,
        referenced_image_paths=tuple(referenced),
        num_last_images_to_include=num_last,
        output_path=output_path,
        size=size,
        aspect_ratio=aspect_ratio,
        background=background,
    )


def validate_image_gen_result(
    payload: Mapping[str, Any],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]] | None = None,
    verify_file: bool = False,
) -> ImageGenResult:
    """Validate a standardized image-generation / image-editing plugin result.

    Requires a non-empty ``output_path`` and provides a default ``output_hint``
    when omitted. When ``verify_file=True`` (and ``allowed_roots`` is supplied),
    confirms the output file exists inside ``allowed_roots`` and passes binary
    image validation.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("image-gen result must be a mapping")

    raw_output = payload.get("output_path")
    if not isinstance(raw_output, str) or not raw_output.strip():
        raise ValueError("output_path must be a non-empty string")
    output_path = raw_output.strip()
    if _has_forbidden_path_syntax(output_path):
        raise ValueError(f"invalid output_path: {output_path!r}")

    raw_hint = payload.get("output_hint")
    if raw_hint is None:
        output_hint = MEDIA_ARTIFACTS_OUTPUT_HINT
    elif isinstance(raw_hint, str) and raw_hint.strip():
        output_hint = raw_hint.strip()
    else:
        raise ValueError("output_hint must be a non-empty string when provided")

    mime: str | None = None
    width: int | None = None
    height: int | None = None
    alt = str(payload.get("alt") or "").strip()[:_MAX_ALT_CHARS]

    if verify_file:
        if allowed_roots is None:
            raise ValueError("allowed_roots is required when verify_file=True")
        collected = collect_media_artifacts(
            explicit_paths=[{"path": output_path, "alt": alt}],
            allowed_roots=allowed_roots,
            max_count=1,
        )
        if not collected.artifacts:
            reason = collected.rejected[0][1] if collected.rejected else "invalid_artifact"
            raise ValueError(f"output_path failed artifact verification: {reason}")
        verified = collected.artifacts[0]
        output_path = verified.path
        mime = verified.mime
        width = verified.width
        height = verified.height
        alt = verified.alt
    else:
        raw_mime = payload.get("mime")
        if raw_mime is not None:
            if not isinstance(raw_mime, str):
                raise ValueError(f"unsupported mime type: {raw_mime!r}")
            cand_mime = raw_mime.strip().lower()
            if cand_mime not in SUPPORTED_MEDIA_MIMES:
                raise ValueError(f"unsupported mime type: {raw_mime!r}")
            mime = cand_mime
        for dim_name in ("width", "height"):
            dim_val = payload.get(dim_name)
            if dim_val is not None:
                if isinstance(dim_val, bool) or not isinstance(dim_val, int) or dim_val <= 0:
                    raise ValueError(f"{dim_name} must be a positive integer")
        width = payload.get("width")
        height = payload.get("height")

    return ImageGenResult(
        output_path=output_path,
        output_hint=output_hint,
        mime=mime,
        width=width,
        height=height,
        alt=alt,
    )


def build_image_gen_result(
    output_path: str | os.PathLike[str],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]],
    alt: str = "",
    output_hint: str = MEDIA_ARTIFACTS_OUTPUT_HINT,
) -> ImageGenResult:
    """Verify a newly written generated image and return a canonical result envelope."""
    return validate_image_gen_result(
        {
            "output_path": str(output_path),
            "output_hint": output_hint,
            "alt": alt,
        },
        allowed_roots=allowed_roots,
        verify_file=True,
    )
