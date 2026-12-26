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

"""The files a task agent hands over besides pictures: a contract, a list, a table, a zip.

Pictures are ``media_artifacts``'s, and so is where a file may lie: both take
only a regular file whose real path is inside the directories the task agent
puts its results in. What is here is which files are taken, and what of one a
page is given.

A file is taken by its name and by what is in it, and the two have to agree
(``kind_of``): a program that is called ``report.pdf`` is not, nor is a zip
that is called ``list.docx``. A page never has the file itself, except for a
PDF, which the browser's own viewer draws; of anything else it has what was
read out of it (``view_of``), as data it draws itself. So HTML, SVG and
scripts are text here, with their text's type.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.nekopower_settings import (
    TASK_AGENT_HANDED_FILE_MAX_BYTES,
    TASK_AGENT_HANDED_FILE_VIEW_MAX_CHARS,
    TASK_AGENT_HANDED_MAX_COUNT,
)
from nekopower.host.media_artifacts import (
    SUPPORTED_MEDIA_MIMES,
    has_forbidden_path_syntax,
    is_path_within_approved_roots,
    is_within_root,
    normalize_approved_roots,
    ordered_roots,
    read_regular_file_bounded,
    resolve_in_roots,
    sniff_image_mime,
    stage_artifact_bytes,
)

logger = logging.getLogger(__name__)

PDF_MIME = "application/pdf"
_OFFICE = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
# Taken, and only its name shown.
_CLOSED = {
    ".zip": "application/zip",
    ".doc": "application/msword",
    ".xls": "application/vnd.ms-excel",
    ".ppt": "application/vnd.ms-powerpoint",
}
_TABLES = {".csv": "text/csv", ".tsv": "text/tab-separated-values"}
_MARKDOWN = frozenset({".md", ".markdown"})
# Shown as the text they are, whatever another program would make of them.
_TEXTS = frozenset(
    ".txt .text .log .json .jsonl .yaml .yml .xml .ini .toml .cfg .conf .env .srt .vtt .tex .rst .diff .patch "
    ".html .htm .svg .css .js .mjs .cjs .jsx .ts .tsx .vue .py .sh .ps1 .bat .sql .c .h .cpp .hpp .cs .java .kt "
    ".go .rs .rb .php .swift .lua .r".split()
)
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# How an Office file with a password on it is kept: the file is a stream of an OLE container, by this name.
_LOCKED_STREAM = "EncryptedPackage".encode("utf-16-le")
_NOT_TEXT_RE = re.compile("[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def decode_text(data: bytes) -> str | None:
    """Return the text some bytes are, or None for what is no text.

    UTF-8, UTF-16 that says it is, and else GB18030: a table that a Chinese
    Excel saved as CSV is that, and says so nowhere.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return None if _NOT_TEXT_RE.search(text) else text
    return None


def kind_of(name: str, data: bytes) -> tuple[str, str] | None:
    """Return what kind of file this is and the type a page is told, or None for one that is not taken.

    The kind is one of ``pdf``, ``docx``, ``xlsx``, ``pptx``, ``table``,
    ``markdown``, ``text``, ``locked`` (an Office file with a password on it)
    and ``closed`` (of which only the name is shown).
    """
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        return ("pdf", PDF_MIME) if data.startswith(b"%PDF-") else None
    if suffix in _OFFICE:
        if data.startswith(_OLE_MAGIC):
            return ("locked", _OFFICE[suffix]) if _LOCKED_STREAM in data else None
        from utils.document_view import office_type_of

        return (suffix[1:], _OFFICE[suffix]) if office_type_of(data) == suffix[1:] else None
    if suffix in _CLOSED:
        magic = _ZIP_MAGIC if suffix == ".zip" else _OLE_MAGIC
        return ("closed", _CLOSED[suffix]) if data.startswith(magic) else None
    if suffix not in _TABLES and suffix not in _MARKDOWN and suffix not in _TEXTS:
        return None
    if decode_text(data) is None:
        return None
    if suffix in _TABLES:
        return "table", _TABLES[suffix]
    return ("markdown", "text/markdown") if suffix in _MARKDOWN else ("text", "text/plain")


def is_file_entry(entry: Mapping[str, Any]) -> bool:
    """Whether one of the things a commission handed over is a file, and no picture."""
    return str(entry.get("mime") or "").strip().lower() not in SUPPORTED_MEDIA_MIMES


@dataclass(frozen=True, slots=True)
class HandedFile:
    """A file that was handed over, as it is kept on record; ``path`` is told to no page."""

    path: str
    mime: str
    filename: str
    size_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Return this as it is written with what a picture has."""
        return {
            "path": self.path,
            "mime": self.mime,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


def collect_handed_files(
    *,
    explicit_paths: Iterable[str],
    allowed_roots: Iterable[str | os.PathLike[str]],
    ephemeral_roots: Iterable[str | os.PathLike[str]] = (),
    stage_dir: str | os.PathLike[str] | None = None,
    stage_root: str | os.PathLike[str] | None = None,
    max_count: int = TASK_AGENT_HANDED_MAX_COUNT,
    max_bytes: int = TASK_AGENT_HANDED_FILE_MAX_BYTES,
) -> tuple[list[HandedFile], list[tuple[str, str]]]:
    """Return the files among what a report says it hands over, and why each of the others is not one.

    Only what the report names: a file that is linked to in its text was
    mentioned, not handed over. A picture is passed over without a word
    (``media_artifacts.collect_media_artifacts`` has it). One in a directory
    that is about to go is copied beside the session's results, under its own
    name.
    """
    ephemeral = normalize_approved_roots(ephemeral_roots)
    roots = ordered_roots(allowed_roots, ephemeral)
    taken: list[HandedFile] = []
    refused: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in dict.fromkeys(str(item or "").strip() for item in explicit_paths):
        if not raw:
            continue
        if has_forbidden_path_syntax(raw):
            refused.append((raw, "invalid_path"))
            continue
        found = resolve_in_roots(raw, roots)
        if found is None:
            refused.append((raw, "outside_approved_roots"))
            continue
        key = os.path.normcase(str(found))
        if key in seen:
            continue
        seen.add(key)
        if len(taken) >= max_count:
            refused.append((raw, "max_count_exceeded"))
            continue
        # (Also what tells a picture is read this way only: what lies there may be another thing by now, one that never answers.)
        data, why = read_regular_file_bounded(found, max_bytes=max_bytes)
        if data is None:
            refused.append((raw, why or "unreadable"))
            continue
        if sniff_image_mime(data):
            continue
        kind = kind_of(found.name, data)
        if kind is None:
            refused.append((raw, "unsupported_kind"))
            continue
        digest = hashlib.sha256(data).hexdigest()
        path = found
        if any(is_within_root(found, root) for root in ephemeral):
            kept = None if stage_dir is None else stage_artifact_bytes(
                data,
                digest=digest,
                name=found.name,
                stage_dir=Path(stage_dir) / digest[:16],
                anchor_root=stage_root,
                forbidden_roots=ephemeral,
            )
            if kept is None:
                refused.append((raw, "stage_failed"))
                continue
            path = kept
        taken.append(HandedFile(str(path), kind[1], found.name, len(data), digest))
    return taken, refused


async def acollect_handed_files(**given: Any) -> tuple[list[HandedFile], list[tuple[str, str]]]:
    """``collect_handed_files``, off the event loop."""
    return await asyncio.to_thread(collect_handed_files, **given)


def file_stands(entry: Mapping[str, Any], allowed_roots: Iterable[str | os.PathLike[str]]) -> bool:
    """Whether a file that was handed over looks to be there still, as large as it was; it is not read for that."""
    found = is_path_within_approved_roots(str(entry.get("path") or ""), allowed_roots)
    try:
        return found is not None and found.stat().st_size == int(entry.get("size_bytes") or 0)
    except (OSError, ValueError):
        return False


def folder_of(entry: Mapping[str, Any], allowed_roots: Iterable[str | os.PathLike[str]]) -> tuple[Path | None, bool]:
    """Return the directory something that was handed over lies in, None where it is not there any more, and whether it is still what it was."""
    found = is_path_within_approved_roots(str(entry.get("path") or ""), allowed_roots)
    if found is None:
        return None, False
    data, _why = read_regular_file_bounded(found, max_bytes=TASK_AGENT_HANDED_FILE_MAX_BYTES)
    digest = str(entry.get("sha256") or "").strip().lower()
    return found.parent, data is not None and hashlib.sha256(data).hexdigest() == digest


def read_handed_file(
    entry: Mapping[str, Any],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]],
    max_bytes: int = TASK_AGENT_HANDED_FILE_MAX_BYTES,
) -> tuple[bytes, str] | str:
    """Return a file that was handed over and its kind, or why it cannot be had.

    ``gone``, ``changed`` since, or ``broken``: it is there and cannot be
    read, another program has it to itself or the user may not open it.
    """
    name, digest = str(entry.get("filename") or ""), str(entry.get("sha256") or "").strip().lower()
    found = is_path_within_approved_roots(str(entry.get("path") or ""), allowed_roots)
    if found is None or not _SHA256_RE.match(digest):
        return "gone"
    data, why = read_regular_file_bounded(found, max_bytes=max_bytes)
    if data is None:
        # It was no larger than that when it was handed over, and had something in it.
        if why in ("too_large", "empty_file"):
            return "changed"
        return "broken" if os.path.lexists(found) else "gone"
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), digest):
        return "changed"
    kind = kind_of(name, data)
    return "gone" if kind is None else (data, kind[0])


def view_of(name: str, data: bytes, kind: str) -> dict[str, Any]:
    """Return what a page shows of a file: ``{"kind", ...}``, with ``truncated`` where there is more of it.

    ``pdf`` has nothing besides: its content is asked for. ``document`` has
    ``blocks``, ``sheets`` has ``sheets``, ``slides`` has ``slides``
    (``utils.document_view``); ``markdown`` and ``text`` have ``text``.
    ``closed`` has ``why``: ``kind`` (it is not one that is shown), ``locked``
    (there is a password on it), ``large`` (it unpacks to more than is read)
    or ``broken``.
    """
    if kind == "pdf":
        return {"kind": "pdf"}
    if kind in ("closed", "locked"):
        return {"kind": "closed", "why": "locked" if kind == "locked" else "kind"}
    if kind in ("markdown", "text"):
        text = decode_text(data) or ""
        most = TASK_AGENT_HANDED_FILE_VIEW_MAX_CHARS
        return {"kind": kind, "text": text[:most], "truncated": len(text) > most}
    import zipfile
    import zlib

    from utils import document_view

    try:
        if kind == "table":
            return {"kind": "sheets", **document_view.view_table(decode_text(data) or "", tabs=name.lower().endswith(".tsv"))}
        if kind == "docx":
            return {"kind": "document", **document_view.view_docx(data)}
        if kind == "xlsx":
            return {"kind": "sheets", **document_view.view_xlsx(data)}
        return {"kind": "slides", **document_view.view_pptx(data)}
    except (ValueError, LookupError, ArithmeticError, RuntimeError, OSError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
        # ``DocumentParseError`` is a ValueError. The others are what the XML and ZIP readers have for a file that says of
        # itself what is not so: an encoding there is none of, a way of packing nobody knows.
        logger.info("a file that was handed over cannot be read out (exc_type=%s)", type(exc).__name__)
        return {"kind": "closed", "why": "large" if getattr(exc, "code", "") == "xml_member_too_large" else "broken"}
