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

"""The ``glob`` and ``grep`` tools.

dsh runs a bundled ripgrep for both. This runtime bundles no binary, so the
search is done in Python while keeping what the model sees: the result layout,
the caps, the file selection rules and the error wording of dsh
``packages/fs/tool-fs-search``.

* ``glob`` lists files (never directories), including hidden and ignored ones,
  skips version-control metadata, and orders by modification time.
* ``grep`` skips hidden files, ignored files and binary files, like ripgrep's
  defaults. Ignore rules come from ``git ls-files`` when the search root is in
  a git work tree and git is installed; otherwise only the hidden-file rule
  applies. The pattern uses Python ``re`` syntax and is matched line by line.
  The record of another session (``nekopower.runtime.session_space``) is not
  opened by a search of a directory further up, as it is not by its path;
  ``glob`` reads no file, and lists it.

Patterns come from the model, so matching must not be able to stall the
process. The standard ``re`` module keeps the interpreter lock for the whole
match, and a pattern that backtracks without end would freeze every session
sharing the event loop. Both tools therefore match with the ``regex`` package:
it releases the lock while matching text and stops a match at a time limit.
"""

from __future__ import annotations

import asyncio
import bisect
import codecs
import io
import os
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import regex

from nekopower.runtime.loop.tools import AgentTool, AgentToolResult, is_stream_pre_dispatch
from nekopower.runtime.session_space import OthersRecords
from nekopower.runtime.tools.base import (
    SpillStore,
    ToolCallInfo,
    ToolContext,
    ToolError,
    define_tool,
    run_cancellable,
)
from nekopower.runtime.tools.fs import READ_MAX_BYTES
from nekopower.runtime.tools.textio import BINARY_SAMPLE_BYTES, detect_legacy_encoding

GLOB_MAX_RESULTS = 100
GREP_MAX_MATCHES = 250
GREP_MAX_LINE_BYTES = 2000
SEARCH_TIMEOUT_SECONDS = 30.0
# Longest a single match (one line, or one path against a glob) may take.
MATCH_TIMEOUT_SECONDS = 2.0
# Only this much of one line is held in memory and matched.
GREP_LINE_MAX_BYTES = 1024 * 1024
_BUDGET_CHECK_LINES = 1024
# Stands in for dsh's cap on raw ripgrep output: a search that produces more
# than this is refused instead of being held in memory. Each match counts
# with its text plus a fixed amount for its label, and the number of matches
# is capped as well, so matching empty lines cannot grow without bound.
SEARCH_RAW_OUTPUT_MAX_BYTES = 20_000_000
SEARCH_MAX_MATCHES = 50_000
_MATCH_LABEL_BYTES = 16
VCS_DIRECTORIES = frozenset({".git", ".svn", ".hg", ".bzr", ".jj", ".sl"})
_GIT_TIMEOUT_SECONDS = 20.0
_NUL = bytes(1)
SPILL_HINT = "Use grep with a keyword to search this path in sections."


class _Stopped(Exception):
    """The search was told to stop (timeout or abort)."""


# ---------------------------------------------------------------------------
# Glob patterns (gitignore-style, as ripgrep's --glob reads them)
# ---------------------------------------------------------------------------


def _translate_class(pattern: str, index: int) -> tuple[str, int] | None:
    """Translate a ``[...]`` class starting at ``index``; ``None`` if unterminated."""
    cursor = index + 1
    if cursor < len(pattern) and pattern[cursor] in "!^":
        cursor += 1
    if cursor < len(pattern) and pattern[cursor] == "]":
        cursor += 1
    while cursor < len(pattern) and pattern[cursor] != "]":
        cursor += 1
    if cursor >= len(pattern):
        return None
    body = pattern[index + 1: cursor]
    negate = body[:1] in ("!", "^")
    if negate:
        body = body[1:]
    body = body.replace("\\", "\\\\").replace("/", "")
    if not body:
        return None
    return f"[{'^/' if negate else ''}{body}]", cursor + 1


def _translate(pattern: str) -> str:
    out: list[str] = []
    index = 0
    depth = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            run = 1
            while index + run < length and pattern[index + run] == "*":
                run += 1
            if run >= 2:
                at_segment_start = index == 0 or pattern[index - 1] == "/"
                if at_segment_start and pattern[index + run: index + run + 1] == "/":
                    out.append("(?:.*/)?")
                    index += run + 1
                    continue
                out.append(".*")
            else:
                out.append("[^/]*")
            index += run
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            translated = _translate_class(pattern, index)
            if translated is None:
                out.append(regex.escape(char))
                index += 1
            else:
                out.append(translated[0])
                index = translated[1]
        elif char == "{":
            depth += 1
            out.append("(?:")
            index += 1
        elif char == "}" and depth > 0:
            depth -= 1
            out.append(")")
            index += 1
        elif char == "," and depth > 0:
            out.append("|")
            index += 1
        elif char == "\\" and index + 1 < length:
            out.append(regex.escape(pattern[index + 1]))
            index += 2
        else:
            out.append(regex.escape(char))
            index += 1
    out.append(")" * depth)
    return "".join(out)


def compile_glob(pattern: str, *, case_insensitive: bool) -> regex.Pattern[str]:
    """Compile a glob for matching ``/``-separated paths relative to a root.

    A pattern without ``/`` matches the file name at any depth. One with ``/``
    is anchored at the root; ``**`` crosses directories.
    """
    normalized = pattern.replace("\\", "/") if os.sep == "\\" else pattern
    anchored = "/" in normalized.strip("/") or normalized.startswith("/")
    body = _translate(normalized.lstrip("/"))
    prefix = "" if anchored else "(?:.*/)?"
    flags = regex.IGNORECASE if case_insensitive else 0
    try:
        return regex.compile(f"{prefix}{body}", flags)
    except regex.error as exc:
        raise ToolError(f"invalid glob pattern {pattern!r}: {exc}") from exc


# ---------------------------------------------------------------------------
# File enumeration
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Budget:
    """Stop flag plus deadline, checked from the worker thread."""

    stop: threading.Event
    deadline: float

    def check(self) -> None:
        if self.stop.is_set() or time.monotonic() > self.deadline:
            raise _Stopped

    def match_timeout(self) -> float:
        """Return how long the next single match may run."""
        return max(0.001, min(MATCH_TIMEOUT_SECONDS, self.deadline - time.monotonic()))


def _slow_pattern(kind: str, budget: _Budget) -> ToolError:
    """Build the error for a match that hit its time limit."""
    # When the whole search ran out of time, say that instead.
    budget.check()
    return ToolError(
        f"{kind} pattern is too slow: a single match took longer than "
        f"{MATCH_TIMEOUT_SECONDS:g}s; simplify the pattern"
    )


def _glob_matches(matcher: regex.Pattern[str], relative: str, budget: _Budget) -> bool:
    try:
        return matcher.fullmatch(relative, timeout=budget.match_timeout()) is not None
    except TimeoutError as exc:
        raise _slow_pattern("glob", budget) from exc


def _is_link_stat(info: os.stat_result) -> bool:
    """Return whether an ``lstat`` result describes a symbolic link or a junction."""
    if stat.S_ISLNK(info.st_mode):
        return True
    # Windows: a junction is a directory with a mount-point reparse tag. Other
    # reparse points (cloud placeholders, deduplicated files) are ordinary files.
    tag = getattr(info, "st_reparse_tag", 0)
    return tag != 0 and tag in (
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", -1),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1),
    )


def _is_link(path: str) -> bool:
    try:
        return _is_link_stat(os.lstat(path))
    except OSError:
        return False


def _entry_is_link(entry: os.DirEntry[str]) -> bool:
    if entry.is_symlink():
        return True
    # Only Windows has junctions, and there the entry already holds the
    # attributes, so asking costs no system call.
    return os.name == "nt" and _is_link_stat(entry.stat(follow_symlinks=False))


class _LinkFilter:
    """Tells whether a path below a root is reached through a link.

    A directory search never reads through symbolic links or junctions, like
    ripgrep by default. The call was classified by the directory it names, and
    a link inside that directory can point anywhere.
    """

    def __init__(self, root: Path) -> None:
        self._root = str(root)
        self._directories: dict[str, bool] = {"": False}

    def _directory_is_linked(self, relative: str) -> bool:
        known = self._directories.get(relative)
        if known is None:
            parent = relative.rpartition("/")[0]
            known = self._directory_is_linked(parent) or _is_link(os.path.join(self._root, relative))
            self._directories[relative] = known
        return known

    def reached_through_link(self, relative: str) -> bool:
        directory = relative.rpartition("/")[0]
        return self._directory_is_linked(directory) or _is_link(os.path.join(self._root, relative))


def _walk_files(
    root: Path, budget: _Budget, *, skip_hidden: bool, left_out: Callable[[str], bool]
) -> list[tuple[str, os.DirEntry[str]]]:
    """Return ``(relative posix path, entry)`` for every regular file below ``root``.

    Symbolic links and junctions are not followed. Version-control metadata is
    always skipped; names starting with a dot are skipped when ``skip_hidden``
    is set. What ``left_out`` says of (a relative path) is skipped, a directory
    with all that is in it.
    """
    found: list[tuple[str, os.DirEntry[str]]] = []
    pending: list[tuple[Path, str]] = [(root, "")]
    while pending:
        budget.check()
        directory, prefix = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if skip_hidden and name.startswith("."):
                continue
            try:
                if _entry_is_link(entry) or left_out(f"{prefix}{name}"):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name in VCS_DIRECTORIES:
                        continue
                    pending.append((Path(entry.path), f"{prefix}{name}/"))
                elif entry.is_file(follow_symlinks=False):
                    found.append((f"{prefix}{name}", entry))
            except OSError:
                continue
    return found


def _git_listed_files(root: Path) -> list[str] | None:
    """Return files git does not ignore below ``root``, or ``None`` if git cannot say."""
    git = shutil.which("git")
    if git is None:
        return None
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            [git, "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            creationflags=creation_flags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    names = completed.stdout.split(_NUL)
    # A name that is not UTF-8 decodes with replacement characters and is then
    # simply not found on disk, which skips it.
    return [name.decode("utf-8", errors="replace") for name in names if name]


def _is_hidden(relative: str) -> bool:
    return any(part.startswith(".") for part in relative.split("/"))


def display_path(path: Path, workdir: Path) -> str:
    """Show ``path`` relative to the working directory when it lies inside it."""
    try:
        relative = os.path.relpath(path, workdir)
    except ValueError:
        relative = str(path)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        relative = str(path)
    return relative.encode("utf-8", errors="backslashreplace").decode("utf-8")


# ---------------------------------------------------------------------------
# glob
# ---------------------------------------------------------------------------


class GlobResults(list[Path]):
    """Matched paths with partial-completion metadata."""

    timed_out: bool = False


def glob_files(
    root: Path,
    pattern: str,
    budget: _Budget,
    *,
    case_insensitive: bool,
    allow_partial: bool = False,
) -> GlobResults:
    """Return matching files below ``root``, oldest modification first."""
    matcher = compile_glob(pattern, case_insensitive=case_insensitive)
    matched: list[tuple[int, str, Path]] = []
    results = GlobResults()
    pending: list[tuple[Path, str]] = [(root, "")]
    try:
        while pending:
            budget.check()
            directory, prefix = pending.pop()
            try:
                scandir_iter = os.scandir(directory)
            except OSError:
                continue
            try:
                with scandir_iter as entries:
                    for entry_idx, entry in enumerate(entries):
                        if entry_idx % 64 == 0:
                            budget.check()
                        name = entry.name
                        try:
                            if _entry_is_link(entry):
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if name in VCS_DIRECTORIES:
                                    continue
                                pending.append((Path(entry.path), f"{prefix}{name}/"))
                            elif entry.is_file(follow_symlinks=False):
                                relative = f"{prefix}{name}"
                                if not _glob_matches(matcher, relative, budget):
                                    continue
                                modified = entry.stat(follow_symlinks=False).st_mtime_ns
                                matched.append((modified, relative, Path(entry.path)))
                        except OSError:
                            continue
            except OSError:
                # Skip directories whose iteration fails mid-scan without discarding prior results.
                continue
    except _Stopped:
        if allow_partial and not budget.stop.is_set() and matched:
            results.timed_out = True
        else:
            raise
    matched.sort(key=lambda item: (item[0], item[1]))
    results.extend(path for _modified, _relative, path in matched)
    return results


def format_glob_output(paths: list[str], spill_path: Path | None) -> str:
    if not paths:
        return "No files found"
    if len(paths) <= GLOB_MAX_RESULTS:
        return "\n".join(paths)
    shown = paths[:GLOB_MAX_RESULTS]
    recovery = (
        f"Full sorted result stored at: {spill_path}. {SPILL_HINT}"
        if spill_path is not None
        else "The complete result could not be saved; narrow pattern or path to see more."
    )
    body = "\n".join(shown)
    return f"{body}\n\n(Showing {len(shown)} of {len(paths)} paths. {recovery})"


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GrepMatch:
    path: str
    line_number: int
    line: str
    match_start: int = 0
    is_context: bool = False


class GrepMatches(list[GrepMatch]):
    incomplete: bool = False
    multiline_skipped_large: bool = False
    timed_out: bool = False
    output_capped: bool = False
    binary_skipped: bool = False


_MULTILINE_MAX_FILE_BYTES = 4 * 1024 * 1024
_GREP_MAX_CONTEXT_LINES = 20
_GREP_OUTPUT_MODES = frozenset({"content", "files_with_matches", "count"})


def validate_include(include: str) -> None:
    if not include.strip():
        raise ToolError("include must be a non-empty glob when given")
    if include.startswith("!"):
        raise ToolError(
            'include must be a positive glob filter; negated patterns ("!…") are not supported'
        )
    depth = 0
    for char in include:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            raise ToolError(
                "include must be one glob, not a comma-separated list (use {a,b} alternation instead)"
            )


def preview_line(line: str, max_bytes: int = GREP_MAX_LINE_BYTES, *, match_start: int = 0) -> str:
    encoded = line.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return line
    position = len(line[:match_start].encode("utf-8", errors="replace"))
    if position > max_bytes // 2:
        start = position - max_bytes // 4
        kept = encoded[start:start + max_bytes].decode("utf-8", errors="ignore")
        return f"... {kept} (line truncated)"
    kept = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return f"{kept} (line truncated)"


class _RestartSearch(Exception):
    """Earlier non-ASCII lines must be interpreted using the detected document encoding."""


def _legacy_readline(source):
    # ASCII headers can extend beyond the leading sample. Detect on the first
    # non-UTF-8 line. Distinguish a damaged UTF-8 line from a legacy document.
    utf8 = codecs.getincrementaldecoder("utf-8")()
    legacy = None
    encoding = None
    detected = False
    document_encoding = False
    seen_non_ascii = False

    def readline(size):
        nonlocal legacy, encoding, detected, document_encoding, seen_non_ascii
        raw = source.readline(size)
        end = len(raw) < size or raw.endswith(b"\n")
        if legacy is None:
            try:
                utf8.decode(raw, final=end)
                seen_non_ascii |= not raw.isascii()
                return raw, not end
            except UnicodeDecodeError as exc:
                utf8.reset()
                raw = exc.object
                if not detected:
                    sample = raw + source.peek(BINARY_SAMPLE_BYTES)[:BINARY_SAMPLE_BYTES]
                    complete, separator, _ = sample.rpartition(b"\n")
                    sample = complete if separator and complete else raw
                    encoding = detect_legacy_encoding(sample)
                    if encoding:
                        decoded = sample.decode("utf-8", errors="surrogateescape")
                        invalid = sum(0xDC80 <= ord(char) <= 0xDCFF for char in decoded)
                        # Several smart quotes on one damaged line are weak
                        # evidence. Require independent lines before interpreting
                        # otherwise valid UTF-8 in the detected encoding.
                        invalid_lines = sum(any(0xDC80 <= ord(c) <= 0xDCFF for c in line)
                                            for line in decoded.splitlines())
                        document_encoding = invalid_lines >= 2 and invalid * 2 >= sum(not c.isascii() for c in decoded)
                    detected = True
                if encoding is None:
                    return raw, not end
                legacy = codecs.getincrementaldecoder(encoding)(errors="replace")
                if document_encoding and seen_non_ascii:
                    source.seek(0)
                    raise _RestartSearch()
        converted = legacy.decode(raw, final=end).encode("utf-8")
        if end and not document_encoding:
            legacy = None
        return converted, not end

    return readline


@contextmanager
def _grep_lines(path, protected):
    with (protected.reader() if protected is not None else open(path, "rb")) as source:
        sample = source.peek(BINARY_SAMPLE_BYTES)[:BINARY_SAMPLE_BYTES]
        if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            encoding = "utf-32"
        elif sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        else:
            if _NUL in sample:
                yield None
            elif protected is None and os.fstat(source.fileno()).st_size > READ_MAX_BYTES:
                yield _legacy_readline(source)
            else:
                def read_bytes(size):
                    raw = source.readline(size)
                    return raw, len(raw) == size and not raw.endswith(b"\n")
                yield read_bytes
            return
        text = io.TextIOWrapper(source, encoding=encoding, errors="replace")
        try:
            def read_text(size):
                line = text.readline(size)
                return line.encode("utf-8"), len(line) == size and not line.endswith("\n")
            yield read_text
        finally:
            text.detach()


def _search_line(readline, literal: bytes | None, budget: _Budget, out: GrepMatches):
    raw, more = readline(GREP_LINE_MAX_BYTES + 1)
    if not more and len(raw.rstrip(b"\r\n")) <= GREP_LINE_MAX_BYTES:
        return raw, False
    prefix = raw[:GREP_LINE_MAX_BYTES]
    if literal is None:
        # Arbitrary regular expressions can depend on the entire line.
        out.incomplete = True
    overlap = b""
    selected = None
    while True:
        budget.check()
        if literal and selected is None:
            chunk = overlap + raw
            index = chunk.find(literal)
            if index >= 0:
                start = max(0, index - (GREP_LINE_MAX_BYTES - len(literal)) // 2)
                selected = prefix if literal in prefix else chunk[start:start + GREP_LINE_MAX_BYTES]
            overlap = chunk[-(len(literal) - 1):] if len(literal) > 1 else b""
        if not more:
            return (selected if selected is not None else prefix), True
        raw, more = readline(GREP_LINE_MAX_BYTES)


def _search_file_multiline(
    path: Path,
    shown: str,
    expression: regex.Pattern[str],
    out: GrepMatches,
    budget: _Budget,
    *,
    protected=None,
    allow_partial: bool = False,
) -> int:
    """Match a multiline regex across an entire bounded file."""
    from nekopower.runtime.tools import textio

    added = 0
    try:
        with (protected.reader() if protected is not None else open(path, "rb")) as source:
            sample = source.peek(BINARY_SAMPLE_BYTES)[:BINARY_SAMPLE_BYTES]
            bom_encoding = "utf-8"
            bom_len = 0
            for mark, enc in textio._BOMS:
                if sample.startswith(mark):
                    bom_encoding = enc
                    bom_len = len(mark)
                    break
            else:
                if _NUL in sample:
                    out.binary_skipped = True
                    return 0
            raw = source.read(_MULTILINE_MAX_FILE_BYTES + 1)
            if len(raw) > _MULTILINE_MAX_FILE_BYTES:
                # Skip rather than truncating at an artificial EOF where anchors
                # like \Z / $ could produce false matches.
                out.multiline_skipped_large = True
                return 0
            payload = raw[bom_len:] if bom_len else raw
            if bom_len:
                text = payload.decode(bom_encoding, errors="replace").replace("\r\n", "\n")
            else:
                try:
                    text = payload.decode("utf-8").replace("\r\n", "\n")
                except UnicodeDecodeError:
                    legacy = textio.detect_legacy_encoding(payload)
                    if legacy is not None:
                        text = payload.decode(legacy, errors="replace").replace("\r\n", "\n")
                    else:
                        text = payload.decode("utf-8", errors="replace").replace("\r\n", "\n")
            line_starts = [0]
            pos = 0
            while True:
                idx = text.find("\n", pos)
                if idx < 0:
                    break
                line_starts.append(idx + 1)
                pos = idx + 1
            import bisect

            cursor = 0
            while cursor <= len(text):
                budget.check()
                try:
                    found = expression.search(text, cursor, timeout=budget.match_timeout())
                except TimeoutError as exc:
                    raise _slow_pattern("grep", budget) from exc
                if found is None:
                    break
                start_offset = found.start()
                end_offset = found.end()
                line_idx = bisect.bisect_right(line_starts, start_offset) - 1
                line_no = line_idx + 1
                line_start = line_starts[line_idx]
                line_end = text.find("\n", line_start)
                snippet_end = max(end_offset, line_end if line_end >= 0 else len(text))
                snippet = text[line_start:snippet_end].rstrip("\r\n").replace("\r\n", "\n")
                out.append(GrepMatch(shown, line_no, snippet, start_offset - line_start))
                added += len(snippet.encode("utf-8", errors="replace")) + _MATCH_LABEL_BYTES
                if added > SEARCH_RAW_OUTPUT_MAX_BYTES or len(out) > SEARCH_MAX_MATCHES:
                    if allow_partial:
                        out.output_capped = True
                        return added
                    raise _too_much_output()
                cursor = end_offset if end_offset > start_offset else start_offset + 1
    except OSError:
        # Skip unreadable or concurrently deleted files during directory grep.
        pass
    return added


def _search_file(
    path: Path,
    shown: str,
    expression: regex.Pattern[str],
    out: GrepMatches,
    budget: _Budget,
    protected=None,
    *,
    context: int = 0,
    multiline: bool = False,
    allow_partial: bool = False,
) -> int:
    """Append the matches of one file to ``out``; return the bytes of text added.

    The file is read one line at a time, so its size does not decide how much
    memory the search takes, and the search budget is checked as it goes. Of a
    long line only one bounded excerpt is returned. Literal keywords are
    searched across chunk boundaries; incomplete regex lines are omitted.
    """
    if multiline:
        return _search_file_multiline(
            path, shown, expression, out, budget, protected=protected, allow_partial=allow_partial
        )
    added = 0
    plain = expression.pattern
    literal = (
        plain.encode()
        if not (expression.flags & regex.IGNORECASE)
        and not any(c in plain for c in r"\.^$*+?{}[]|()")
        else None
    )
    if literal is not None and len(literal) > GREP_LINE_MAX_BYTES:
        literal = None
    ctx_lines = max(0, min(_GREP_MAX_CONTEXT_LINES, int(context)))
    from collections import deque

    before_buf: deque[tuple[int, str]] = deque(maxlen=ctx_lines)
    emitted_lines: set[int] = set()
    after_remaining = 0
    try:
        with _grep_lines(path, protected) as readline:
            if readline is None:
                out.binary_skipped = True
                return 0
            number = 0
            first_match = len(out)
            while True:
                try:
                    raw, cut = _search_line(readline, literal, budget, out)
                except _RestartSearch:
                    budget.check()
                    del out[first_match:]
                    before_buf.clear()
                    emitted_lines.clear()
                    after_remaining = 0
                    number = added = 0
                    continue
                if not raw and not cut:
                    break
                number += 1
                if number % _BUDGET_CHECK_LINES == 0:
                    budget.check()
                if cut and literal is None:
                    # An artificial end of line can make an anchored regex match.
                    continue
                if cut:
                    raw = raw[:GREP_LINE_MAX_BYTES]
                if raw.endswith(b"\n"):
                    raw = raw[:-1]
                if raw.endswith(b"\r"):
                    raw = raw[:-1]
                valid = True
                try:
                    # A cut may fall inside a character; that is not bad encoding.
                    line = raw.decode("utf-8", errors="ignore" if cut else "strict")
                except UnicodeDecodeError:
                    line = raw.decode("utf-8", errors="replace")
                    valid = False
                try:
                    found = expression.search(line, timeout=budget.match_timeout())
                except TimeoutError as exc:
                    raise _slow_pattern("grep", budget) from exc
                if found is None:
                    if ctx_lines > 0:
                        if after_remaining > 0:
                            if number not in emitted_lines:
                                display = line if valid else "(line is not valid UTF-8)"
                                out.append(GrepMatch(shown, number, display, 0, is_context=True))
                                emitted_lines.add(number)
                                added += len(display.encode("utf-8", errors="replace")) + _MATCH_LABEL_BYTES
                                if added > SEARCH_RAW_OUTPUT_MAX_BYTES or len(out) > SEARCH_MAX_MATCHES:
                                    if allow_partial:
                                        out.output_capped = True
                                        return added
                                    raise _too_much_output()
                            after_remaining -= 1
                        before_buf.append((number, line if valid else "(line is not valid UTF-8)"))
                    continue
                # The budget is in bytes: the line as read, not its character count.
                size = len(raw)
                if not valid:
                    line = "(line is not valid UTF-8)"
                    size = len(line)
                if ctx_lines > 0:
                    for b_num, b_line in before_buf:
                        if b_num not in emitted_lines:
                            out.append(GrepMatch(shown, b_num, b_line, 0, is_context=True))
                            emitted_lines.add(b_num)
                            added += len(b_line.encode("utf-8", errors="replace")) + _MATCH_LABEL_BYTES
                    before_buf.clear()
                    after_remaining = ctx_lines
                out.append(GrepMatch(shown, number, line, found.start(), is_context=False))
                emitted_lines.add(number)
                added += size + _MATCH_LABEL_BYTES
                if added > SEARCH_RAW_OUTPUT_MAX_BYTES or len(out) > SEARCH_MAX_MATCHES:
                    if allow_partial:
                        out.output_capped = True
                        return added
                    raise _too_much_output()
    except OSError:
        # Unreadable, or it went away while being read: what was found stays.
        pass
    return added


def _too_much_output() -> ToolError:
    return ToolError(
        "grep produced more output than can be processed; narrow pattern, path, or include"
    )


def grep_files(
    target: Path,
    expression: regex.Pattern[str],
    include: str | None,
    workdir: Path,
    budget: _Budget,
    *,
    case_insensitive_globs: bool,
    protected=None,
    context: int = 0,
    multiline: bool = False,
    allow_partial: bool = False,
    own_session: Path | None = None,
) -> GrepMatches:
    """Search a file or directory, reporting any regex ranges left unsearched.

    ``own_session`` is the directory the session that searches is kept in: of a
    directory, the records of all others are left out.
    """
    matches = GrepMatches()
    if protected is not None or target.is_file():
        try:
            _search_file(
                target,
                display_path(target, workdir),
                expression,
                matches,
                budget,
                protected,
                context=context,
                multiline=multiline,
                allow_partial=allow_partial,
            )
        except _Stopped:
            if allow_partial and not budget.stop.is_set():
                matches.timed_out = True
            else:
                raise
        return matches

    include_matcher = (
        compile_glob(include, case_insensitive=case_insensitive_globs) if include else None
    )
    listed = _git_listed_files(target)
    records = OthersRecords(target, own_session)
    links: _LinkFilter | None = None
    total = 0
    try:
        if listed is None:
            walked = _walk_files(target, budget, skip_hidden=True, left_out=records.holds)
            relatives = [relative for relative, _entry in walked]
        else:
            relatives = [relative for relative in listed if not _is_hidden(relative) and not records.holds(relative)]
            # git lists a link as a file and looks through junctions; the walk
            # above has already left both out.
            links = _LinkFilter(target)
        relatives.sort()
        for relative in relatives:
            budget.check()
            if include_matcher is not None and not _glob_matches(include_matcher, relative, budget):
                continue
            if links is not None and links.reached_through_link(relative):
                continue
            path = target / relative
            total += _search_file(
                path,
                display_path(path, workdir),
                expression,
                matches,
                budget,
                context=context,
                multiline=multiline,
                allow_partial=allow_partial,
            )
            if matches.output_capped:
                break
            if total > SEARCH_RAW_OUTPUT_MAX_BYTES:
                if allow_partial:
                    matches.output_capped = True
                    break
                raise _too_much_output()
    except _Stopped:
        if allow_partial and not budget.stop.is_set():
            matches.timed_out = True
        else:
            raise
    return matches


def format_grep_matches(matches: list[GrepMatch]) -> str:
    groups: dict[str, list[GrepMatch]] = {}
    for match in matches:
        groups.setdefault(match.path, []).append(match)
    sections = []
    for path, group in groups.items():
        lines = "\n".join(
            f"Line {match.line_number} (context): {match.line}"
            if match.is_context
            else f"Line {match.line_number}: {match.line}"
            for match in group
        )
        sections.append(f"{path}\n{lines}")
    return "\n\n".join(sections)


def format_grep_output(matches: list[GrepMatch], spill_path: Path | None) -> str:
    if not matches:
        return "No matches found"
    previewed = [
        GrepMatch(m.path, m.line_number, preview_line(m.line, match_start=m.match_start), is_context=m.is_context)
        for m in matches
    ]
    total_actual = sum(1 for m in previewed if not m.is_context)
    seen = len(previewed)
    if seen <= GREP_MAX_MATCHES:
        noun = "match" if total_actual == 1 else "matches"
        body = f"Found {total_actual} {noun}\n\n{format_grep_matches(previewed)}"
        if spill_path is not None:
            body += f"\n\n(Full grep result stored at: {spill_path}. {SPILL_HINT})"
        return body
    kept = previewed[:GREP_MAX_MATCHES]
    kept_actual = sum(1 for m in kept if not m.is_context)
    recovery = (
        f"Full grep result stored at: {spill_path}. {SPILL_HINT}"
        if spill_path is not None
        else "The complete result could not be saved; narrow pattern, path, or include to see more."
    )
    return f"Found {kept_actual} of {total_actual} matches\n\n{format_grep_matches(kept)}\n\n({recovery})"


# ---------------------------------------------------------------------------
# Tool wiring
# ---------------------------------------------------------------------------


async def _run_search(call: ToolCallInfo, name: str, work: Any, *args: Any, **kwargs: Any) -> Any:
    """Run a blocking search in a worker thread under the search budget."""
    budget = _Budget(threading.Event(), time.monotonic() + SEARCH_TIMEOUT_SECONDS)
    try:
        return await run_cancellable(asyncio.to_thread(work, *args, budget, **kwargs), call)
    except _Stopped as exc:
        raise ToolError(
            f"{name} timed out after {int(SEARCH_TIMEOUT_SECONDS * 1000)}ms; narrow the search"
        ) from exc
    finally:
        budget.stop.set()


def _save_spill(spill: SpillStore, hint: str, text: str) -> Path | None:
    return spill.save(hint, text)


def build_search_tools(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    case_insensitive = ctx.platform == "win32"

    def search_root(args: dict[str, Any]) -> Path:
        raw = args.get("path")
        if raw is None:
            return ctx.workdir
        if not str(raw).strip():
            raise ToolError("path must be a non-empty string when given")
        return ctx.resolve(str(raw))

    async def glob(args: dict[str, Any], call: ToolCallInfo) -> str | AgentToolResult:
        pattern = str(args["pattern"])
        if not pattern.strip():
            raise ToolError("pattern must be a non-empty string")
        root = search_root(args)
        if not root.is_dir():
            raise ToolError(f'cannot search "{root}": not a directory')
        found = await _run_search(
            call,
            "glob",
            glob_files,
            root,
            pattern,
            case_insensitive=case_insensitive,
            allow_partial=True,
        )
        shown = [display_path(path, ctx.workdir) for path in found]
        timed_out = bool(getattr(found, "timed_out", False))

        def _render_glob(spill_path: Path | None) -> str:
            output = format_glob_output(shown, spill_path)
            if timed_out:
                output += (
                    f"\n\n(Search timed out after {int(SEARCH_TIMEOUT_SECONDS * 1000)}ms; "
                    "showing partial results. Narrow pattern or path for complete results.)"
                )
            return output

        if len(shown) > GLOB_MAX_RESULTS:
            if is_stream_pre_dispatch():
                async def _commit_glob_spill() -> AgentToolResult:
                    sp = await asyncio.to_thread(
                        _save_spill, ctx.spill, "glob-results", "\n".join(shown)
                    )
                    return AgentToolResult(content=_render_glob(sp))

                return AgentToolResult().set_pre_dispatch_commit(_commit_glob_spill)
            spill_path = await asyncio.to_thread(
                _save_spill, ctx.spill, "glob-results", "\n".join(shown)
            )
        else:
            spill_path = None
        return _render_glob(spill_path)

    async def grep(args: dict[str, Any], call: ToolCallInfo) -> str | AgentToolResult:
        pattern = str(args["pattern"])
        if not pattern:
            raise ToolError("pattern must be a non-empty string")
        output_mode = str(args.get("output_mode") or "content")
        if output_mode not in _GREP_OUTPUT_MODES:
            raise ToolError(
                f"invalid output_mode {output_mode!r}: expected one of 'content', 'files_with_matches', 'count'"
            )
        ci_flag = bool(args.get("case_insensitive", False))
        multiline = bool(args.get("multiline", False))
        raw_context = args.get("context", 0)
        context_lines = int(raw_context) if raw_context is not None else 0
        if context_lines < 0:
            raise ToolError("context must be 0 or greater")
        context_lines = min(_GREP_MAX_CONTEXT_LINES, context_lines)
        raw_offset = args.get("offset", 0)
        offset = int(raw_offset) if raw_offset is not None else 0
        if offset < 0:
            raise ToolError("offset must be 0 or greater")

        target = search_root(args)
        include = args.get("include") or None
        if include is not None:
            validate_include(str(include))
        protected = ctx.spill.protected.get(target)
        if protected is None and not target.exists():
            raise ToolError(f'cannot search "{target}": not found')
        flags = (regex.IGNORECASE if ci_flag else 0) | (
            (regex.MULTILINE | regex.DOTALL) if multiline else 0
        )
        try:
            expression = regex.compile(pattern, flags)
        except regex.error as exc:
            raise ToolError(f"invalid regular expression: {exc}") from exc
        matches = await _run_search(
            call,
            "grep",
            grep_files,
            target,
            expression,
            str(include) if include is not None else None,
            ctx.workdir,
            case_insensitive_globs=case_insensitive,
            protected=protected,
            context=context_lines if output_mode == "content" and not multiline else 0,
            multiline=multiline,
            allow_partial=True,
            own_session=ctx.session_dir,
        )
        from nekopower.runtime.tools.fs import READ_MAX_BYTES

        if not matches and protected is None and target.is_file() and matches.binary_skipped:
            return (
                f'Skipped binary file "{display_path(target, ctx.workdir)}" '
                "(contains NUL bytes); cannot search binary content with grep."
            )

        warnings: list[str] = []
        if matches.incomplete:
            warnings.append(
                "Very long lines were skipped for this pattern. Use a literal keyword to search them."
            )
        if matches.multiline_skipped_large:
            warnings.append(
                f"One or more files exceeded the {_MULTILINE_MAX_FILE_BYTES // (1024 * 1024)} MiB "
                "multiline search limit and were skipped; use single-line grep or read with offset/limit."
            )
        if matches.timed_out:
            warnings.append(
                f"Search timed out after {int(SEARCH_TIMEOUT_SECONDS * 1000)}ms; "
                "showing partial matches. Narrow pattern, path, or include."
            )
        if matches.output_capped:
            warnings.append(
                "Output cap reached; showing partial matches. Narrow pattern, path, or include."
            )
        if multiline and context_lines > 0 and output_mode == "content":
            warnings.append("Note: context lines are not included when multiline=true.")
        warning_prefix = "\n".join(warnings)

        if output_mode == "files_with_matches":
            seen_paths: list[str] = []
            seen_set: set[str] = set()
            for m in matches:
                if not m.is_context and m.path not in seen_set:
                    seen_set.add(m.path)
                    seen_paths.append(m.path)
            if not seen_paths:
                return warning_prefix if warning_prefix else "No matches found"
            sliced = seen_paths[offset : offset + GREP_MAX_MATCHES]
            header = (
                f"Found {len(sliced)} of {len(seen_paths)} files (offset {offset})"
                if offset or len(seen_paths) > GREP_MAX_MATCHES
                else f"Found {len(seen_paths)} {'file' if len(seen_paths) == 1 else 'files'}"
            )
            body = f"{header}\n\n" + "\n".join(sliced)
            return f"{warning_prefix}\n{body}" if warning_prefix else body

        if output_mode == "count":
            counts: dict[str, int] = {}
            for m in matches:
                if not m.is_context:
                    counts[m.path] = counts.get(m.path, 0) + 1
            if not counts:
                return warning_prefix if warning_prefix else "No matches found"
            items = list(counts.items())
            sliced_items = items[offset : offset + GREP_MAX_MATCHES]
            total_hits = sum(counts.values())
            lines = [f"{p}: {c}" for p, c in sliced_items]
            header = f"Found {total_hits} {'match' if total_hits == 1 else 'matches'} across {len(counts)} {'file' if len(counts) == 1 else 'files'}"
            if offset or len(items) > GREP_MAX_MATCHES:
                header += f" (showing {len(sliced_items)} files from offset {offset})"
            body = f"{header}\n\n" + "\n".join(lines)
            return f"{warning_prefix}\n{body}" if warning_prefix else body

        # Default mode: "content"
        total_real_matches = sum(1 for m in matches if not m.is_context)
        if offset:
            # Skip the first ``offset`` actual matches (not context lines) and
            # retain only context lines adjacent to the kept matches.
            retained_lines_by_path: dict[str, list[int]] = {}
            seen_real = 0
            for m in matches:
                if not m.is_context:
                    seen_real += 1
                    if seen_real > offset:
                        retained_lines_by_path.setdefault(m.path, []).append(m.line_number)
            for nums in retained_lines_by_path.values():
                nums.sort()
            effective_matches: list[GrepMatch] = []
            seen_real = 0
            for m in matches:
                if not m.is_context:
                    seen_real += 1
                    if seen_real > offset:
                        effective_matches.append(m)
                    elif context_lines > 0:
                        nums = retained_lines_by_path.get(m.path)
                        if nums:
                            pos = bisect.bisect_left(nums, m.line_number)
                            near_right = pos < len(nums) and abs(nums[pos] - m.line_number) <= context_lines
                            near_left = pos > 0 and abs(nums[pos - 1] - m.line_number) <= context_lines
                            if near_right or near_left:
                                effective_matches.append(
                                    GrepMatch(m.path, m.line_number, m.line, m.match_start, is_context=True)
                                )
                elif context_lines > 0:
                    nums = retained_lines_by_path.get(m.path)
                    if nums:
                        pos = bisect.bisect_left(nums, m.line_number)
                        near_right = pos < len(nums) and abs(nums[pos] - m.line_number) <= context_lines
                        near_left = pos > 0 and abs(nums[pos - 1] - m.line_number) <= context_lines
                        if near_right or near_left:
                            effective_matches.append(m)
        else:
            effective_matches = list(matches)
        preview = format_grep_output(effective_matches, None)
        needs_spill = (
            len(effective_matches) > GREP_MAX_MATCHES
            or len(preview.encode("utf-8")) > READ_MAX_BYTES
            or any(len(m.line.encode("utf-8")) > GREP_MAX_LINE_BYTES for m in effective_matches)
        )

        def _render_grep(spill_path: Path | None) -> str:
            rendered = format_grep_output(effective_matches, spill_path)
            if offset and effective_matches:
                rendered = f"(Starting from offset {offset} of {total_real_matches} total matches)\n" + rendered
            if warning_prefix:
                rendered = warning_prefix + ("\n" + rendered if effective_matches else "")
            if len(rendered.encode("utf-8")) <= READ_MAX_BYTES:
                return rendered
            notice = f"\n\n{SPILL_HINT} {spill_path}" if spill_path else "\n\nNarrow the grep pattern to see more."
            kept = rendered.encode("utf-8")[: max(0, READ_MAX_BYTES - len(notice.encode("utf-8")))]
            return kept.decode("utf-8", errors="ignore") + notice

        if needs_spill:
            match_word = "match" if total_real_matches == 1 else "matches"
            full = f"Found {total_real_matches} {match_word}\n\n{format_grep_matches(matches)}"
            if warning_prefix:
                full = warning_prefix + "\n" + full
            if is_stream_pre_dispatch():
                async def _commit_grep_spill() -> AgentToolResult:
                    sp = await asyncio.to_thread(_save_spill, ctx.spill, "grep-results", full)
                    return AgentToolResult(content=_render_grep(sp))

                return AgentToolResult().set_pre_dispatch_commit(_commit_grep_spill)
            spill_path = await asyncio.to_thread(_save_spill, ctx.spill, "grep-results", full)
        else:
            spill_path = None
        return _render_grep(spill_path)

    return [
        define_tool(schemas["glob"], glob, parallel=True, stream_pre_dispatch=True),
        define_tool(schemas["grep"], grep, parallel=True, stream_pre_dispatch=True),
    ]
