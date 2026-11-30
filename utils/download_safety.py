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

"""Download filename sanitization and Windows NTFS Mark-of-the-Web (MotW) helpers.

Provides cross-platform safe filename sanitization (blocking path traversal,
control characters, trailing dots/spaces, and Windows reserved device names)
and best-effort ``:Zone.Identifier`` NTFS Alternate Data Stream tagging for
files written from external internet origins on Windows.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(0, 10)),
        *(f"LPT{i}" for i in range(0, 10)),
        *(f"COM{s}" for s in ("\u00b9", "\u00b2", "\u00b3")),
        *(f"LPT{s}" for s in ("\u00b9", "\u00b2", "\u00b3")),
    }
)
_SAFE_DEFAULT_FILENAME = "download"
_LOCAL_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
)
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_MAX_ZONE_URL_CHARS = 2048


def _clean_single_segment(raw: str) -> str:
    normalized = str(raw or "").replace("\\", "/")
    # Take the last non-empty path segment so traversal prefixes are discarded.
    segments = [seg for seg in normalized.split("/") if seg]
    leaf = segments[-1] if segments else ""
    cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub("_", leaf).strip().rstrip(". ")
    if not cleaned or cleaned in (".", "..") or set(cleaned) == {"."}:
        return ""
    return cleaned


def _is_reserved_windows_name(name: str) -> bool:
    stem, _dot, _rest = name.partition(".")
    return stem.rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES


def _truncate_to_limits(text: str, *, max_chars: int, max_bytes: int) -> str:
    out = text
    if max_chars > 0 and len(out) > max_chars:
        out = out[:max_chars]
    if max_bytes > 0 and len(out.encode("utf-8")) > max_bytes:
        encoded_len = 0
        chars: list[str] = []
        for ch in out:
            ch_bytes = len(ch.encode("utf-8"))
            if encoded_len + ch_bytes > max_bytes:
                break
            chars.append(ch)
            encoded_len += ch_bytes
        out = "".join(chars)
    return out


def _apply_filename_limits(name: str, *, max_chars: int, max_bytes: int) -> str:
    needs_char_trim = max_chars > 0 and len(name) > max_chars
    needs_byte_trim = max_bytes > 0 and len(name.encode("utf-8")) > max_bytes
    if not needs_char_trim and not needs_byte_trim:
        return name
    root, ext = os.path.splitext(name)
    ext_bytes = len(ext.encode("utf-8")) if ext else 0
    ext_fits = (
        bool(ext)
        and (max_chars <= 0 or len(ext) < max_chars)
        and (max_bytes <= 0 or ext_bytes < max_bytes)
    )
    if ext_fits:
        root_max_chars = (max_chars - len(ext)) if max_chars > 0 else 0
        root_max_bytes = (max_bytes - ext_bytes) if max_bytes > 0 else 0
        trimmed_root = _truncate_to_limits(
            root, max_chars=root_max_chars, max_bytes=root_max_bytes
        ).rstrip(". ")
        if trimmed_root and set(trimmed_root) != {"."}:
            return trimmed_root + ext
    return _truncate_to_limits(name, max_chars=max_chars, max_bytes=max_bytes).rstrip(". ")


def sanitize_download_filename(
    name: str,
    *,
    fallback: str = _SAFE_DEFAULT_FILENAME,
    max_length: int = 180,
    max_bytes: int = 255,
) -> str:
    """Return a single-segment filename safe on Windows, macOS, and Linux.

    Strips directory components, traversal segments, control characters,
    Windows-forbidden characters, and trailing dots/spaces; prefixes Windows
    reserved device names (such as ``CON``, ``NUL``, ``COM1``, ``COM¹``,
    ``LPT1``, with or without extensions) with an underscore; and enforces
    both character and UTF-8 byte caps without splitting multi-byte characters.
    """
    safe_fallback = _clean_single_segment(fallback) or _SAFE_DEFAULT_FILENAME
    cleaned = _clean_single_segment(name) or safe_fallback

    if _is_reserved_windows_name(cleaned):
        cleaned = f"_{cleaned}"

    cleaned = _apply_filename_limits(cleaned, max_chars=max_length, max_bytes=max_bytes)

    if cleaned and _is_reserved_windows_name(cleaned):
        cleaned = _apply_filename_limits(f"_{cleaned}", max_chars=max_length, max_bytes=max_bytes)

    if (
        not cleaned
        or cleaned in (".", "..")
        or set(cleaned) == {"."}
        or _is_reserved_windows_name(cleaned)
    ):
        candidate = safe_fallback
        if _is_reserved_windows_name(candidate):
            candidate = f"_{candidate}"
        cleaned = _apply_filename_limits(candidate, max_chars=max_length, max_bytes=max_bytes)
        if cleaned and _is_reserved_windows_name(cleaned):
            cleaned = _apply_filename_limits(f"_{cleaned}", max_chars=max_length, max_bytes=max_bytes)

    if (
        not cleaned
        or cleaned in (".", "..")
        or set(cleaned) == {"."}
        or _is_reserved_windows_name(cleaned)
    ):
        cleaned = _apply_filename_limits(_SAFE_DEFAULT_FILENAME, max_chars=max_length, max_bytes=max_bytes)
        if not cleaned or _is_reserved_windows_name(cleaned):
            cleaned = "_"

    return cleaned


def is_external_download_url(url: str | None) -> bool:
    """Return True if ``url`` points to an external HTTP(S) internet origin."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if (parts.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return "." in host
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return bool(
        ip.is_global
        and not ip.is_loopback
        and not ip.is_private
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _clean_zone_url(url: str | None) -> str:
    if not isinstance(url, str):
        return ""
    cleaned = re.sub(r"[\r\n\x00]+", "", url).strip()
    return cleaned[:_MAX_ZONE_URL_CHARS]


def build_zone_identifier_payload(
    source_url: str | None = None,
    *,
    referrer_url: str | None = None,
    zone_id: int = 3,
) -> str:
    """Build a Windows ``Zone.Identifier`` INI stream payload (default ZoneId=3 Internet)."""
    lines = ["[ZoneTransfer]", f"ZoneId={int(zone_id)}"]
    clean_ref = _clean_zone_url(referrer_url)
    clean_host = _clean_zone_url(source_url)
    if clean_ref:
        lines.append(f"ReferrerUrl={clean_ref}")
    if clean_host:
        lines.append(f"HostUrl={clean_host}")
    return "\r\n".join(lines) + "\r\n"


def write_zone_identifier(
    path: Path | str,
    source_url: str | None = None,
    *,
    referrer_url: str | None = None,
) -> bool:
    """Attach a Windows NTFS ``:Zone.Identifier`` (MotW) stream for external downloads.

    Returns True when the ADS stream was written, False on non-Windows hosts,
    local/intranet URLs, or filesystems that do not support alternate data
    streams (such as FAT32/exFAT). Never raises on filesystem errors.
    """
    if sys.platform != "win32":
        return False
    if source_url is not None and not is_external_download_url(source_url):
        return False
    target = Path(path)
    try:
        if not target.is_file():
            return False
        payload = build_zone_identifier_payload(source_url=source_url, referrer_url=referrer_url)
        ads_path = f"{os.fspath(target)}:Zone.Identifier"
        with open(ads_path, "wb") as handle:
            handle.write(payload.encode("utf-8"))
        return True
    except OSError:
        return False


async def awrite_zone_identifier(
    path: Path | str,
    source_url: str | None = None,
    *,
    referrer_url: str | None = None,
) -> bool:
    """Async mirror of :func:`write_zone_identifier` offloaded off the event loop."""
    return await asyncio.to_thread(
        write_zone_identifier,
        path,
        source_url,
        referrer_url=referrer_url,
    )
