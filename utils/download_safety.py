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
    }
)
_LOCAL_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
)
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_MAX_ZONE_URL_CHARS = 2048


def sanitize_download_filename(
    name: str,
    *,
    fallback: str = "download",
    max_length: int = 180,
) -> str:
    """Return a single-segment filename safe on Windows, macOS, and Linux.

    Strips directory components, traversal segments, control characters,
    Windows-forbidden characters, and trailing dots/spaces; prefixes Windows
    reserved device names (such as ``CON``, ``NUL``, ``COM1``, ``LPT1``, with
    or without extensions) with an underscore.
    """
    raw = str(name or "").replace("\\", "/")
    # Take the last non-empty path segment so traversal prefixes are discarded.
    segments = [seg for seg in raw.split("/") if seg]
    leaf = segments[-1] if segments else ""
    cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub("_", leaf).strip()
    cleaned = cleaned.rstrip(". ")
    if not cleaned or cleaned in (".", "..") or set(cleaned) == {"."}:
        cleaned = fallback
    stem, dot, rest = cleaned.partition(".")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{stem}{dot}{rest}" if dot else f"_{stem}"
    if max_length > 0 and len(cleaned) > max_length:
        root, ext = os.path.splitext(cleaned)
        if ext and len(ext) < max_length - 1:
            cleaned = root[: max_length - len(ext)].rstrip(". ") + ext
        else:
            cleaned = cleaned[:max_length].rstrip(". ")
        if not cleaned or cleaned in (".", ".."):
            cleaned = fallback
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
