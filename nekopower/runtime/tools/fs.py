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

"""The ``read``, ``write`` and ``edit`` tools.

Result and error texts follow dsh ``packages/fs/tool-fs`` and
``packages/fs/fs-local`` so both runtimes read the same to the model. Two
things go beyond dsh: a file keeps its encoding and byte-order mark as well as
its newline style, and ``edit`` falls back to relaxed line matching (see
``seek.py``) when the literal text is not found.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
import io
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nekopower.runtime.tools import seek, textio
from nekopower.runtime.tools.base import (
    FileStateTracker,
    ToolCallInfo,
    ToolContext,
    ToolError,
    as_int,
    define_tool,
)
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult, is_stream_pre_dispatch

READ_LIMIT = 2000
READ_MAX_LINE_LENGTH = 2000
READ_MAX_BYTES = 50 * 1024
# Stream large files line-by-line above this threshold when an explicit window is requested.
_STREAM_READ_THRESHOLD_BYTES = 4 * 1024 * 1024
# Whole-file reads are held in memory; larger files are refused rather than streamed.
FILE_MAX_BYTES = 64 * 1024 * 1024
PDF_MAX_PAGES_PER_CALL = 10


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReadWindow:
    offset: int
    lines: list[tuple[int, str]]
    total_lines: int
    truncated_by_bytes: bool
    any_line_truncated: bool = False


def build_read_window(
    lines: list[str],
    *,
    offset: int,
    limit: int,
    display: str,
    max_line_length: int = READ_MAX_LINE_LENGTH,
    max_bytes: int = READ_MAX_BYTES,
) -> ReadWindow:
    """Select the lines one ``read`` call returns."""
    selected: list[tuple[int, str]] = []
    total = len(lines)
    # Reserve the wrapper and a continuation footer with the largest possible
    # end line. The empty numbered row also accounts for the footer separator.
    envelope = ReadWindow(offset, [(total, "")], total, True)
    used = len(format_read_output(display, envelope).encode("utf-8"))
    truncated = False
    any_line_truncated = False
    for number, raw in enumerate(lines, start=1):
        if number < offset:
            continue
        if len(selected) >= limit:
            break
        text = raw
        line_cut = False
        if len(text) > max_line_length:
            text = f"{text[:max_line_length]}... (line truncated to {max_line_length} chars)"
            line_cut = True
        size = len(f"{number}: {text}".encode("utf-8", errors="replace")) + (1 if selected else 0)
        if used + size > max_bytes:
            truncated = True
            break
        used += size
        if line_cut:
            any_line_truncated = True
        selected.append((number, text))
    if not truncated and offset > total and not (total == 0 and offset == 1):
        raise ToolError(f'offset {offset} is out of range for "{display}" ({total} lines)')
    return ReadWindow(
        offset=offset,
        lines=selected,
        total_lines=total,
        truncated_by_bytes=truncated,
        any_line_truncated=any_line_truncated,
    )


def format_read_output(display: str, window: ReadWindow) -> str:
    end_line = window.lines[-1][0] if window.lines else max(0, window.offset - 1)
    if window.truncated_by_bytes:
        footer = (
            f"(Output capped. Showing lines {window.offset}-{end_line}. "
            f"Use offset={end_line + 1} to continue.)"
        )
    elif end_line < window.total_lines:
        footer = (
            f"(Showing lines {window.offset}-{end_line} of {window.total_lines}. "
            f"Use offset={end_line + 1} to continue.)"
        )
    else:
        footer = f"(End of file - total {window.total_lines} lines)"
    if window.lines:
        numbered = "\n".join(f"{number}: {text}" for number, text in window.lines)
        body = f"{numbered}\n\n{footer}"
    else:
        body = footer
    return f"<path>{display}</path>\n<type>file</type>\n<content>\n{body}\n</content>"


def parse_pdf_pages(spec: str, total_pages: int) -> list[int]:
    """Parse a 1-based page specification like ``"1-5"`` or ``"1,3-4"`` into sorted page indices."""
    raw = spec.strip()
    if not raw:
        raise ToolError("pages must be a non-empty page range such as '1-5' or '2,4'")
    pages: list[int] = []
    seen: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                start = int(bounds[0].strip())
                end = int(bounds[1].strip())
            except ValueError as exc:
                raise ToolError(f"invalid pages range {token!r}; use 1-based page numbers like '1-5'") from exc
            if start < 1 or end < start:
                raise ToolError(f"invalid pages range {token!r}; start must be >= 1 and <= end")
            if end > total_pages:
                end = total_pages
            if start > total_pages:
                raise ToolError(f"page {start} is out of range (PDF has {total_pages} pages)")
            for num in range(start, end + 1):
                if num not in seen:
                    seen.add(num)
                    pages.append(num)
        else:
            try:
                num = int(token)
            except ValueError as exc:
                raise ToolError(f"invalid page number {token!r}; use 1-based integers like '1-5'") from exc
            if num < 1 or num > total_pages:
                raise ToolError(f"page {num} is out of range (PDF has {total_pages} pages)")
            if num not in seen:
                seen.add(num)
                pages.append(num)
        if len(pages) > PDF_MAX_PAGES_PER_CALL:
            raise ToolError(
                f"requested more than {PDF_MAX_PAGES_PER_CALL} PDF pages in one call; "
                f"read in chunks of at most {PDF_MAX_PAGES_PER_CALL} pages (e.g. pages='1-{PDF_MAX_PAGES_PER_CALL}')"
            )
    if not pages:
        raise ToolError(f"no valid pages selected from {spec!r} (PDF has {total_pages} pages)")
    return pages


def _format_page_ranges(pages: list[int]) -> str:
    """Format an ordered list of page numbers, merging only contiguous runs into ranges."""
    if not pages:
        return "(none)"
    parts: list[str] = []
    run_start = pages[0]
    run_end = pages[0]
    for page in pages[1:]:
        if page == run_end + 1:
            run_end = page
        else:
            parts.append(f"{run_start}-{run_end}" if run_end > run_start else str(run_start))
            run_start = run_end = page
    parts.append(f"{run_start}-{run_end}" if run_end > run_start else str(run_start))
    return ", ".join(parts)


def _record_or_defer_read(
    file_state: FileStateTracker | None,
    deferred_reads: list[tuple[Path, os.stat_result | None, str, bool]] | None,
    path: Path,
    *,
    raw: bytes | None = None,
    stat_result: os.stat_result | None = None,
    sha256: str | None = None,
    is_partial: bool = False,
) -> None:
    """Record a read snapshot immediately, or stage it for post-acceptance pre-dispatch commit."""
    if deferred_reads is not None:
        digest = sha256 if sha256 is not None else (hashlib.sha256(raw).hexdigest() if raw is not None else "")
        if digest:
            deferred_reads.append((FileStateTracker._canonical(path), stat_result, digest, is_partial))
        return
    if file_state is not None:
        file_state.record_read(path, raw=raw, stat_result=stat_result, sha256=sha256, is_partial=is_partial)


def read_pdf(
    path: Path,
    *,
    pages: str | None = None,
    max_bytes: int = READ_MAX_BYTES,
    file_state: FileStateTracker | None = None,
    deferred_reads: list[tuple[Path, os.stat_result | None, str, bool]] | None = None,
) -> str:
    """Blocking implementation of PDF text extraction via pure-Python ``pypdf``."""
    display = str(path).encode("utf-8", errors="backslashreplace").decode("utf-8")
    raw, fstat_info = textio.read_bytes_with_stat(path, verb="read", display=display, max_bytes=FILE_MAX_BYTES)
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ToolError(f'cannot read PDF "{display}": pypdf is not installed') from exc
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ToolError(f'cannot read PDF "{display}": the PDF is encrypted / password-protected')
        total_pages = len(reader.pages)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - corrupt or unsupported PDF
        raise ToolError(f'cannot read PDF "{display}": {exc}') from exc

    if total_pages == 0:
        # Extracted PDF view is never a complete raw binary read.
        _record_or_defer_read(
            file_state, deferred_reads, path, raw=raw, stat_result=fstat_info, is_partial=True
        )
        return f"<path>{display}</path>\n<type>pdf</type>\n<content>\n(Empty PDF - 0 pages)\n</content>"
    if pages is None:
        if total_pages > PDF_MAX_PAGES_PER_CALL:
            raise ToolError(
                f'PDF "{display}" has {total_pages} pages; specify pages (e.g. pages="1-{PDF_MAX_PAGES_PER_CALL}", '
                f"at most {PDF_MAX_PAGES_PER_CALL} pages per call)"
            )
        selected = list(range(1, total_pages + 1))
    else:
        selected = parse_pdf_pages(pages, total_pages)

    sections: list[str] = []
    shown_pages: list[int] = []
    used = 0
    truncated = False
    empty_pages = 0
    for page_num in selected:
        try:
            extracted = (reader.pages[page_num - 1].extract_text() or "").strip()
        except Exception as exc:  # noqa: BLE001 - per-page extraction error
            extracted = f"[could not extract text from page {page_num}: {exc}]"
        is_empty = not extracted
        if is_empty:
            extracted = "(no extractable text on this page)"
        section = f"--- Page {page_num} of {total_pages} ---\n{extracted}"
        size = len(section.encode("utf-8", errors="replace")) + 2
        if sections and used + size > max_bytes - 512:
            truncated = True
            break
        if not sections and size > max_bytes - 512:
            clipped = section.encode("utf-8", errors="replace")[: max(256, max_bytes - 512)].decode(
                "utf-8", errors="ignore"
            )
            sections.append(clipped + "\n... (page text truncated)")
            shown_pages.append(page_num)
            if is_empty:
                empty_pages += 1
            truncated = True
            break
        sections.append(section)
        shown_pages.append(page_num)
        if is_empty:
            empty_pages += 1
        used += size

    # Record the exact file version parsed above as a partial/extracted view
    # so subsequent stale checks trigger and raw write cannot blindly overwrite.
    _record_or_defer_read(
        file_state, deferred_reads, path, raw=raw, stat_result=fstat_info, is_partial=True
    )

    notes: list[str] = [f"(PDF pages shown: {_format_page_ranges(shown_pages)} of {total_pages})"]
    if empty_pages == len(shown_pages) and shown_pages:
        notes.append(
            "(No extractable text layer was found on the returned pages — this may be a scanned/image PDF.)"
        )
    if truncated:
        notes.append("(Output capped; request fewer pages per call with the pages parameter.)")
    body = "\n\n".join(sections) + "\n\n" + " ".join(notes)
    return f"<path>{display}</path>\n<type>pdf</type>\n<content>\n{body}\n</content>"


def _detect_legacy_on_chunk(buf: bytes) -> str | None:
    """Detect a legacy encoding on a streamed chunk, tolerating ASCII headers and split trailing bytes."""
    # Prefer detecting on non-ASCII lines first so a large ASCII prefix does not
    # skew statistical encoding detection toward single-byte Latin codepages.
    non_ascii_lines = b"".join(line for line in buf.splitlines(keepends=True) if not line.isascii())
    candidates: list[bytes] = []
    if non_ascii_lines:
        candidates.append(non_ascii_lines)
        nl_na = non_ascii_lines.rfind(b"\n")
        if nl_na > 0 and nl_na + 1 < len(non_ascii_lines):
            candidates.append(non_ascii_lines[: nl_na + 1])
    candidates.append(buf)
    nl = buf.rfind(b"\n")
    if nl > 0:
        candidates.append(buf[: nl + 1])
    for trim in (1, 2, 3):
        if len(buf) > trim:
            candidates.append(buf[:-trim])
    for sample in candidates:
        enc = textio.detect_legacy_encoding(sample)
        if enc is not None:
            return enc
    return None


def _read_stream_window(
    path: Path,
    *,
    offset: int,
    limit: int,
    display: str,
    max_bytes: int,
    input_max_bytes: int = FILE_MAX_BYTES,
) -> tuple[ReadWindow, os.stat_result, str]:
    """Stream a large regular text file line-by-line from one file handle, returning ``(window, fstat, sha256)``."""
    with path.open("rb") as raw_handle:
        fstat_info = os.fstat(raw_handle.fileno())
        if not stat.S_ISREG(fstat_info.st_mode):
            raise ToolError(f'cannot read "{display}": not a regular file')
        if fstat_info.st_size > input_max_bytes:
            raise ToolError(
                f'cannot read "{display}": {fstat_info.st_size} bytes exceeds the {input_max_bytes}-byte limit'
            )
        sample = raw_handle.read(min(textio.BINARY_SAMPLE_BYTES, input_max_bytes + 1))
        total_bytes = len(sample)
        if total_bytes > input_max_bytes:
            raise ToolError(f'cannot read "{display}": exceeds the {input_max_bytes}-byte limit')
        encoding = "utf-8"
        bom_len = 0
        utf8_dec: codecs.IncrementalDecoder | None = None
        for mark, enc in textio._BOMS:
            if sample.startswith(mark):
                encoding = enc
                bom_len = len(mark)
                break
        else:
            if b"\x00" in sample:
                raise ToolError(f'cannot read "{display}": binary file')
            utf8_dec = codecs.getincrementaldecoder("utf-8")()
            try:
                utf8_dec.decode(sample, final=False)
            except UnicodeDecodeError:
                legacy = _detect_legacy_on_chunk(sample)
                if legacy is None:
                    raise ToolError(f'cannot read "{display}": invalid UTF-8 text')
                encoding = legacy
                utf8_dec = None

        # Compute full-file SHA-256 on the exact same open handle while enforcing
        # ``input_max_bytes`` and validating UTF-8 across the full file so an ASCII
        # header followed by legacy GBK/Shift-JIS bytes never decodes as U+FFFD.
        digest = hashlib.sha256()
        digest.update(sample)
        prev_tail = sample[-4:]
        while chunk := raw_handle.read(65536):
            total_bytes += len(chunk)
            if total_bytes > input_max_bytes:
                raise ToolError(f'cannot read "{display}": exceeds the {input_max_bytes}-byte limit')
            digest.update(chunk)
            if utf8_dec is not None:
                try:
                    utf8_dec.decode(chunk, final=False)
                except UnicodeDecodeError:
                    legacy = _detect_legacy_on_chunk(prev_tail + chunk)
                    if legacy is None:
                        raise ToolError(f'cannot read "{display}": invalid UTF-8 text')
                    encoding = legacy
                    utf8_dec = None
            prev_tail = chunk[-4:]
        if utf8_dec is not None:
            try:
                utf8_dec.decode(b"", final=True)
            except UnicodeDecodeError:
                legacy = _detect_legacy_on_chunk(prev_tail)
                if legacy is None:
                    raise ToolError(f'cannot read "{display}": invalid UTF-8 text')
                encoding = legacy
        sha256_hex = digest.hexdigest()

        raw_handle.seek(bom_len)
        selected: list[tuple[int, str]] = []
        envelope = ReadWindow(offset, [(offset + limit, "")], offset + limit, True)
        used = len(format_read_output(display, envelope).encode("utf-8"))
        truncated = False
        any_line_truncated = False
        total = 0
        # Use newline="\n" so lone CR bytes do not split lines, matching textio.split_lines,
        # and errors="strict" so undecodable bytes raise a clean ToolError instead of U+FFFD.
        # Enforce input_max_bytes on pass 2 as well via a bounded wrapper in case the file
        # grew between pass 1 and pass 2.
        class _BoundedRawReader(io.RawIOBase):
            def __init__(self, backing: Any, limit_bytes: int) -> None:
                self._backing = backing
                self._limit = limit_bytes
                self._seen = 0

            def readable(self) -> bool:
                return True

            def readinto(self, b: bytearray | memoryview) -> int:
                n = self._backing.readinto(b)
                if n is None:
                    return 0
                self._seen += n
                if self._seen > self._limit:
                    raise ToolError(f'cannot read "{display}": exceeds the {input_max_bytes}-byte limit')
                return n

        try:
            bounded_text = io.TextIOWrapper(
                io.BufferedReader(_BoundedRawReader(raw_handle, max(0, input_max_bytes - bom_len))),
                encoding=encoding,
                errors="strict",
                newline="\n",
            )
            try:
                for line in bounded_text:
                    total += 1
                    if total < offset:
                        continue
                    if len(selected) >= limit or truncated:
                        continue
                    clean = line[:-1] if line.endswith("\n") else line
                    if clean.endswith("\r"):
                        clean = clean[:-1]
                    line_cut = False
                    if len(clean) > READ_MAX_LINE_LENGTH:
                        clean = f"{clean[:READ_MAX_LINE_LENGTH]}... (line truncated to {READ_MAX_LINE_LENGTH} chars)"
                        line_cut = True
                    size = len(f"{total}: {clean}".encode("utf-8", errors="replace")) + (1 if selected else 0)
                    if used + size > max_bytes:
                        truncated = True
                        continue
                    used += size
                    if line_cut:
                        any_line_truncated = True
                    selected.append((total, clean))
            finally:
                # Detach so closing the wrapper does not close raw_handle prematurely;
                # ignore ValueError when the wrapper is already detached or closed.
                with contextlib.suppress(ValueError):
                    bounded_text.detach()
        except UnicodeDecodeError as exc:
            raise ToolError(f'cannot read "{display}": invalid {encoding} text') from exc
    if not truncated and offset > total and not (total == 0 and offset == 1):
        raise ToolError(f'offset {offset} is out of range for "{display}" ({total} lines)')
    return (
        ReadWindow(
            offset=offset,
            lines=selected,
            total_lines=total,
            truncated_by_bytes=truncated,
            any_line_truncated=any_line_truncated,
        ),
        fstat_info,
        sha256_hex,
    )


def read_file(
    path: Path,
    *,
    offset: int,
    limit: int,
    protected=None,
    explicit_window: bool = False,
    pages: str | None = None,
    file_state: FileStateTracker | None = None,
    deferred_reads: list[tuple[Path, os.stat_result | None, str, bool]] | None = None,
) -> str:
    """Blocking implementation of ``read``."""
    display = str(path).encode("utf-8", errors="backslashreplace").decode("utf-8")
    hint = f'Use grep with a keyword to read "{display}" in sections (limit {READ_MAX_BYTES} bytes).'
    if protected is not None:
        if pages is not None:
            raise ToolError(f'cannot read "{display}": pages is only supported for PDF files on disk')
        with protected.reader() as handle:
            raw = handle.read(READ_MAX_BYTES + 1)
        if len(raw) > READ_MAX_BYTES:
            raise ToolError(hint)
        text, _fmt = textio.decode_text(raw, verb="read", display=display)
        window = build_read_window(textio.split_lines(text), offset=offset, limit=limit, display=display)
        rendered = format_read_output(display, window)
        if len(rendered.encode("utf-8")) > READ_MAX_BYTES:
            raise ToolError(hint)
        return rendered

    if pages is not None or path.suffix.lower() == ".pdf":
        return read_pdf(
            path,
            pages=pages,
            max_bytes=READ_MAX_BYTES,
            file_state=file_state,
            deferred_reads=deferred_reads,
        )

    if explicit_window:
        try:
            st = path.stat()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise ToolError(f'cannot read "{display}": not found') from exc
        except PermissionError as exc:
            raise ToolError(f'cannot read "{display}": permission denied') from exc
        except OSError as exc:
            raise ToolError(f'cannot read "{display}": {exc.strerror or exc}') from exc
        if not stat.S_ISREG(st.st_mode):
            raise ToolError(f'cannot read "{display}": not a regular file')
        if st.st_size > FILE_MAX_BYTES:
            raise ToolError(f'cannot read "{display}": {st.st_size} bytes exceeds the {FILE_MAX_BYTES}-byte limit')
        if st.st_size > _STREAM_READ_THRESHOLD_BYTES:
            window, fstat_info, sha256_hex = _read_stream_window(
                path,
                offset=offset,
                limit=limit,
                display=display,
                max_bytes=READ_MAX_BYTES,
                input_max_bytes=FILE_MAX_BYTES,
            )
            rendered = format_read_output(display, window)
            if file_state is not None or deferred_reads is not None:
                is_partial = (
                    offset > 1
                    or window.truncated_by_bytes
                    or window.any_line_truncated
                    or (bool(window.lines) and window.lines[-1][0] < window.total_lines)
                )
                _record_or_defer_read(
                    file_state,
                    deferred_reads,
                    path,
                    stat_result=fstat_info,
                    sha256=sha256_hex,
                    is_partial=is_partial,
                )
            return rendered
        raw, fstat_info = textio.read_bytes_with_stat(path, verb="read", display=display, max_bytes=FILE_MAX_BYTES)
    else:
        raw, fstat_info = textio.read_bytes_with_stat(
            path, verb="read", display=display, max_bytes=READ_MAX_BYTES, limit_message=hint
        )
        if len(raw) > READ_MAX_BYTES:
            raise ToolError(hint)
    text, _fmt = textio.decode_text(raw, verb="read", display=display)
    window = build_read_window(
        textio.split_lines(text), offset=offset, limit=limit, display=display
    )
    rendered = format_read_output(display, window)
    if len(rendered.encode("utf-8")) > READ_MAX_BYTES:
        raise ToolError(hint)
    if file_state is not None or deferred_reads is not None:
        is_partial = (
            offset > 1
            or window.truncated_by_bytes
            or window.any_line_truncated
            or (bool(window.lines) and window.lines[-1][0] < window.total_lines)
        )
        _record_or_defer_read(
            file_state,
            deferred_reads,
            path,
            raw=raw,
            stat_result=fstat_info,
            is_partial=is_partial,
        )
    return rendered


# ---------------------------------------------------------------------------
# write
# ---------------------------------------------------------------------------


def write_file(path: Path, content: str, *, file_state: FileStateTracker | None = None) -> str:
    """Blocking implementation of ``write``."""
    display = str(path)
    if path.is_dir():
        raise ToolError(f'cannot write "{display}": not a regular file')
    existed = path.exists()
    expected_sha256: str | None = None
    if file_state is not None:
        recorded = file_state.get(path)
        if not existed and recorded is not None and not recorded.deleted:
            # Mark the path as confirmed deleted so a retry can create it exclusively
            # via ``must_not_exist=True``, while still rejecting if another process
            # recreates the file before the retry.
            file_state.mark_deleted(path)
            raise ToolError(
                f'cannot write "{display}": file was deleted externally since you last read it; '
                "retry write to recreate it exclusively (or read first if it reappeared)"
            )
        if existed:
            if file_state.check_stale(path):
                raise ToolError(
                    f'cannot write "{display}": file was modified externally since you last read it; '
                    "read it again before overwriting"
                )
            if recorded is not None:
                # Partial reads still record the full-file SHA-256 so external
                # modifications are caught, without blocking full-file overwrites
                # on large files (>50 KB / >2000 lines) that cannot be read in one shot.
                expected_sha256 = recorded.sha256
    # A new file, or one that is not readable as text (binary, unknown
    # encoding, too large), gets plain UTF-8 exactly as the model wrote it.
    data = content.encode("utf-8", errors="replace")
    if existed:
        try:
            previous = textio.read_bytes(
                path, verb="write", display=display, max_bytes=FILE_MAX_BYTES
            )
            if expected_sha256 is None:
                expected_sha256 = hashlib.sha256(previous).hexdigest()
            elif hashlib.sha256(previous).hexdigest() != expected_sha256:
                raise ToolError(
                    f'cannot write "{display}": file was modified externally since you last read it; '
                    "read it again before overwriting"
                )
            _old_text, fmt = textio.decode_text(previous, verb="write", display=display)
        except ToolError as exc:
            if "modified externally" in str(exc):
                raise
        else:
            # An existing text file keeps its encoding and line endings.
            data = textio.encode_text(content, fmt, display=display)
    textio.write_bytes_atomic(
        path, data, display=display, expected_sha256=expected_sha256, must_not_exist=not existed
    )
    if file_state is not None:
        file_state.record_write(path, raw=data)
    outcome = "Updated file" if existed else "Created file"
    return f"<path>{display}</path>\n<type>file</type>\n<content>\n{outcome}\n</content>"


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EditOutcome:
    content: str
    replacements: int
    # None for a literal match, otherwise the name of the relaxed level used.
    relaxed_level: str | None


def _count_occurrences(content: str, needle: str) -> int:
    count = 0
    index = 0
    while True:
        found = content.find(needle, index)
        if found == -1:
            return count
        count += 1
        index = found + len(needle)


def _ambiguous(count: int, display: str) -> ToolError:
    return ToolError(
        f'old_string matched {count} times in "{display}"; provide a more specific old_string '
        "or set replace_all to true"
    )


_CURLY_QUOTE_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _preserve_curly_quotes(matched: str, replacement: str) -> str:
    """Apply the curly-quote style present in ``matched`` onto straight quotes in ``replacement``."""
    result = replacement
    if ("\u201c" in matched or "\u201d" in matched) and '"' in result:
        matched_double = [ch for ch in matched if ch in ("\u201c", "\u201d")]
        out: list[str] = []
        q_idx = 0
        opening = True
        for idx, ch in enumerate(result):
            if ch == '"':
                if q_idx < len(matched_double):
                    quote_ch = matched_double[q_idx]
                    opening = quote_ch == "\u201d"
                else:
                    prev = result[idx - 1] if idx > 0 else ""
                    is_open = opening if (idx == 0 or prev.isspace() or prev in "([{\u2018'") else False
                    quote_ch = "\u201c" if is_open else "\u201d"
                    opening = not is_open
                out.append(quote_ch)
                q_idx += 1
            else:
                out.append(ch)
        result = "".join(out)
    if ("\u2018" in matched or "\u2019" in matched) and "'" in result:
        matched_single = [ch for ch in matched if ch in ("\u2018", "\u2019")]
        out = []
        q_idx = 0
        for idx, ch in enumerate(result):
            if ch == "'":
                if q_idx < len(matched_single) and len(matched_single) == result.count("'"):
                    out.append(matched_single[q_idx])
                else:
                    prev = result[idx - 1] if idx > 0 else ""
                    is_open = idx == 0 or prev.isspace() or prev in "([{\u201c\""
                    out.append("\u2018" if is_open else "\u2019")
                q_idx += 1
            else:
                out.append(ch)
        result = "".join(out)
    return result


def _try_inline_curly_quote_edit(
    content: str, old: str, new: str, *, replace_all: bool, display: str
) -> EditOutcome | None:
    norm_old = old.translate(_CURLY_QUOTE_TRANSLATION)
    norm_content = content.translate(_CURLY_QUOTE_TRANSLATION)
    if norm_content == content and norm_old == old:
        return None
    count = _count_occurrences(norm_content, norm_old)
    if count == 0:
        return None
    if count > 1 and not replace_all:
        raise _ambiguous(count, display)
    pieces: list[str] = []
    cursor = 0
    while True:
        idx = norm_content.find(norm_old, cursor)
        if idx == -1:
            pieces.append(content[cursor:])
            break
        pieces.append(content[cursor:idx])
        matched = content[idx : idx + len(norm_old)]
        pieces.append(_preserve_curly_quotes(matched, new))
        cursor = idx + len(norm_old)
    return EditOutcome("".join(pieces), count, "unicode_punctuation")


def _try_unicode_escape_edit(
    content: str, old: str, new: str, *, replace_all: bool, display: str
) -> EditOutcome | None:
    # Direction 1: file contains \uXXXX escapes, model passed literal Unicode chars.
    if "\\u" in content and _UNICODE_ESCAPE_RE.search(content):
        has_non_ascii = any(0x80 <= ord(ch) <= 0xFFFF for ch in old)
        if has_non_ascii:
            # Match \uXXXX hex values case-insensitively per character.
            pattern_parts: list[str] = []
            for ch in old:
                code = ord(ch)
                if 0x80 <= code <= 0xFFFF:
                    hex_digits = f"{code:04x}"
                    ci_hex = "".join(
                        f"[{c}{c.upper()}]" if "a" <= c <= "f" else c for c in hex_digits
                    )
                    pattern_parts.append(r"\\u" + ci_hex)
                else:
                    pattern_parts.append(re.escape(ch))
            compiled = re.compile("".join(pattern_parts))

            def _is_unescaped_unicode_match(match: re.Match[str]) -> bool:
                span = match.group(0)
                base = match.start()
                for esc in _UNICODE_ESCAPE_RE.finditer(span):
                    pos = base + esc.start()
                    backslashes = 0
                    idx = pos - 1
                    while idx >= 0 and content[idx] == "\\":
                        backslashes += 1
                        idx -= 1
                    if backslashes % 2 == 1:
                        return False
                return True

            matches = [m for m in compiled.finditer(content) if _is_unescaped_unicode_match(m)]
            if len(matches) > 1 and not replace_all:
                raise _ambiguous(len(matches), display)
            if matches:
                pieces: list[str] = []
                cursor = 0
                for m in matches:
                    pieces.append(content[cursor : m.start()])
                    span = m.group(0)
                    span_escapes = _UNICODE_ESCAPE_RE.findall(span)
                    uppercase = any(any("A" <= c <= "F" for c in hx) for hx in span_escapes)
                    converted = "".join(
                        (f"\\u{ord(ch):04X}" if uppercase else f"\\u{ord(ch):04x}")
                        if 0x80 <= ord(ch) <= 0xFFFF
                        else ch
                        for ch in new
                    )
                    pieces.append(converted)
                    cursor = m.end()
                pieces.append(content[cursor:])
                return EditOutcome("".join(pieces), len(matches), "unicode_escape")
    # Direction 2: model passed \uXXXX escapes, file contains literal Unicode chars.
    if "\\u" in old and _UNICODE_ESCAPE_RE.search(old):
        pair_or_single_re = re.compile(
            r"\\u([dD][89aAbB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})|\\u([0-9a-fA-F]{4})"
        )

        def _unescape_unicode_parity(text: str, *, preserve_syntax_escapes: bool = False) -> str:
            def _repl(match: re.Match[str]) -> str:
                backslashes = 0
                idx = match.start() - 1
                while idx >= 0 and text[idx] == "\\":
                    backslashes += 1
                    idx -= 1
                if backslashes % 2 == 1:
                    return match.group(0)
                if match.group(1) is not None and match.group(2) is not None:
                    hi = int(match.group(1), 16)
                    lo = int(match.group(2), 16)
                    return chr(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))
                codepoint = int(match.group(3), 16)
                if 0xD800 <= codepoint <= 0xDFFF:
                    # Never emit lone surrogates that fail strict UTF-8 encoding.
                    return match.group(0)
                if preserve_syntax_escapes and (codepoint < 0x20 or codepoint in (0x22, 0x5C, 0x7F)):
                    return match.group(0)
                return chr(codepoint)

            return pair_or_single_re.sub(_repl, text)

        unescaped_old = _unescape_unicode_parity(old)
        if unescaped_old != old:
            count = _count_occurrences(content, unescaped_old)
            if count > 1 and not replace_all:
                raise _ambiguous(count, display)
            if count >= 1:
                unescaped_new = _unescape_unicode_parity(new, preserve_syntax_escapes=True)
                return EditOutcome(content.replace(unescaped_old, unescaped_new), count, "unicode_escape")
    return None


def apply_edit(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    display: str,
) -> EditOutcome:
    """Replace ``old_string`` in LF-normalized ``content``.

    The literal text is tried first. When it does not occur, the text is
    matched as a block of whole lines with the relaxed levels of ``seek``,
    followed by inline curly-quote and ``\\uXXXX`` fallbacks.
    """
    old = textio.normalize_newlines(old_string)
    new = textio.normalize_newlines(new_string)
    if not old:
        raise ToolError("old_string must be a non-empty string")

    literal = _count_occurrences(content, old)
    if literal > 1 and not replace_all:
        raise _ambiguous(literal, display)
    if literal >= 1:
        return EditOutcome(content.replace(old, new), literal, None)

    ends_with_newline = old.endswith("\n")
    pattern = (old[:-1] if ends_with_newline else old).split("\n")
    lines = content.split("\n")
    found = seek.find_block(lines, pattern)
    if found is None:
        inline = _try_inline_curly_quote_edit(content, old, new, replace_all=replace_all, display=display)
        if inline is not None:
            return inline
        escaped = _try_unicode_escape_edit(content, old, new, replace_all=replace_all, display=display)
        if escaped is not None:
            return escaped
        raise ToolError(f'old_string was not found in "{display}"')
    level, starts = found
    if len(starts) > 1 and not replace_all:
        raise _ambiguous(len(starts), display)

    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    result = content
    for start in reversed(starts):
        last = start + len(pattern) - 1
        begin = offsets[start]
        end = offsets[last] + len(lines[last])
        if ends_with_newline and last < len(lines) - 1:
            end += 1
        result = result[:begin] + new + result[end:]
    # Lines that are equal as they stand only miss the literal search when
    # old_string ends in a newline and the file's last line does not. That is
    # still an exact match and is reported as one.
    return EditOutcome(result, len(starts), None if level == "exact" else level)


def format_edit_output(display: str, *, replace_all: bool, relaxed_level: str | None) -> str:
    text = (
        f"The file {display} has been updated. All occurrences were successfully replaced."
        if replace_all
        else f"The file {display} has been updated successfully."
    )
    if relaxed_level == "unicode_escape":
        text += (
            " old_string did not match literally; it was matched "
            f"{seek.LEVEL_DESCRIPTIONS[relaxed_level]}, and new_string was converted to match "
            "the file's Unicode escape style. Read the file again if exact formatting matters."
        )
    elif relaxed_level is not None:
        text += (
            " old_string did not match exactly; it was matched "
            f"{seek.LEVEL_DESCRIPTIONS[relaxed_level]}. The matched lines were replaced with "
            "new_string as written, so read the file again if whitespace or punctuation matters."
        )
    return text


def edit_file(
    path: Path,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    file_state: FileStateTracker | None = None,
) -> str:
    """Blocking implementation of ``edit``."""
    display = str(path)
    recorded = file_state.get(path) if file_state is not None else None
    if file_state is not None and file_state.check_stale(path):
        raise ToolError(
            f'cannot edit "{display}": file was modified externally since you last read it; '
            "read it again before editing"
        )
    raw, _fstat = textio.read_bytes_with_stat(path, verb="edit", display=display, max_bytes=FILE_MAX_BYTES)
    raw_sha256 = hashlib.sha256(raw).hexdigest()
    if recorded is not None and raw_sha256 != recorded.sha256:
        raise ToolError(
            f'cannot edit "{display}": file was modified externally since you last read it; '
            "read it again before editing"
        )
    expected_sha256 = recorded.sha256 if recorded is not None else raw_sha256
    content, fmt = textio.decode_text(raw, verb="edit", display=display)
    outcome = apply_edit(
        content, old_string, new_string, replace_all=replace_all, display=display
    )
    encoded = textio.encode_text(outcome.content, fmt, display=display)
    textio.write_bytes_atomic(path, encoded, display=display, expected_sha256=expected_sha256)
    if file_state is not None:
        file_state.record_edit(path, raw=encoded)
    return format_edit_output(
        display, replace_all=replace_all, relaxed_level=outcome.relaxed_level
    )


# ---------------------------------------------------------------------------
# Tool wiring
# ---------------------------------------------------------------------------


def _require_path(args: dict[str, Any]) -> str:
    raw = str(args["file_path"])
    if not raw.strip():
        raise ToolError("file_path must be a non-empty string")
    return raw


def build_fs_tools(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    async def read(args: dict[str, Any], call: ToolCallInfo) -> str | AgentToolResult:
        del call
        path = ctx.resolve(_require_path(args))
        pages = str(args["pages"]) if args.get("pages") is not None else None
        explicit_window = "offset" in args or "limit" in args
        offset = as_int(args.get("offset", 1))
        limit = as_int(args.get("limit", READ_LIMIT))
        if offset < 1:
            raise ToolError("offset must be greater than or equal to 1")
        if limit < 1:
            raise ToolError("limit must be greater than or equal to 1")
        if limit > READ_LIMIT:
            raise ToolError(f"limit must be less than or equal to {READ_LIMIT}")
        defer = is_stream_pre_dispatch() and ctx.file_state is not None
        deferred_reads: list[tuple[Path, os.stat_result | None, str, bool]] | None = [] if defer else None
        text = await asyncio.to_thread(
            read_file,
            path,
            offset=offset,
            limit=limit,
            protected=ctx.spill.protected.get(path),
            explicit_window=explicit_window,
            pages=pages,
            file_state=None if defer else ctx.file_state,
            deferred_reads=deferred_reads,
        )
        if not deferred_reads:
            return text

        def _commit_read_state() -> None:
            for canonical, st_info, digest, partial in deferred_reads:
                ctx.file_state.record_read(
                    canonical, stat_result=st_info, sha256=digest, is_partial=partial
                )

        return AgentToolResult(content=text).set_pre_dispatch_commit(_commit_read_state)

    async def write(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        path = ctx.resolve(_require_path(args))
        return await asyncio.to_thread(write_file, path, str(args["content"]), file_state=ctx.file_state)

    async def edit(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        path = ctx.resolve(_require_path(args))
        old_string = str(args["old_string"])
        new_string = str(args["new_string"])
        if not old_string:
            raise ToolError("old_string must be a non-empty string")
        if old_string == new_string:
            raise ToolError("old_string and new_string must differ")
        return await asyncio.to_thread(
            edit_file,
            path,
            old_string,
            new_string,
            replace_all=bool(args.get("replace_all", False)),
            file_state=ctx.file_state,
        )

    return [
        define_tool(schemas["read"], read, parallel=True, stream_pre_dispatch=True),
        define_tool(schemas["write"], write),
        define_tool(schemas["edit"], edit),
    ]
