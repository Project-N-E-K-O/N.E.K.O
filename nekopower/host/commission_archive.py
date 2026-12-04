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

"""Pure helpers for commission archives, spoken briefs, HUD summaries, and diff snapshots.

Kept strictly inside the ``nekopower/host/`` layering boundary: imports only
the Python standard library, ``config.nekopower_settings``, ``utils.tokenize``,
and sibling ``nekopower.host`` helpers.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import weakref
from pathlib import Path
from typing import Any

from config.nekopower_settings import (
    COMMISSION_DIFF_FILE_MAX_BYTES,
    COMMISSION_DIFF_MAX_FILES,
    COMMISSION_DIFF_TOTAL_MAX_BYTES,
    TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS,
    TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS,
)

logger = logging.getLogger(__name__)

COMMISSION_DETAIL_TABS: frozenset[str] = frozenset({"overview", "trace", "diff", "plan", "artifacts"})
FAMILIAR_SPACE_TABS: frozenset[str] = frozenset(
    {"familiars", "activity", "rules", "notes", "reviews", "preferences"}
)

_DIFF_SNAPSHOT_VERSION = 1
_DIFF_SNAPSHOT_SUBDIR = "outputs"

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_WIN_DEEP_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/\\])[A-Za-z]:\\(?:[^\\\s\"'`,;()<>]+\\){2,}([^\\\s\"'`,;()<>]+)")
_POSIX_DEEP_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/~.-])(?:~|\.\.?)?/(?:[^/\s\"'`,;()<>]+/){2,}([^/\s\"'`,;()<>]+)")
_LONG_URL_RE = re.compile(r"https?://([A-Za-z0-9.-]+(?::\d+)?)/[^\s)\"'>]+")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_HEADING_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+")
_MD_BULLET_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
_TECH_LOG_CUE_RE = re.compile(
    r"(?im)"
    r"(?:Traceback \(most recent call last\):|"
    r"File \"[^\"]+\",\s*line \d+|"
    r"^\s+at\s+\S+\s*\([^)]+:\d+:\d+\)|"
    r"\b(?:full\s+log|stack\s*trace|traceback|stderr|stdout)\s*:)"
)
_LOG_LINE_RE = re.compile(
    r"^(?:\[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}|\[?(?:DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL)\b)"
)
_TRACEBACK_START_RE = re.compile(
    r"(?i)^[ \t]*(?:Traceback \(most recent call last\):|File \"[^\"]+\",\s*line \d+|\s+at\s+\S+\s*\([^)]+:\d+:\d+\))"
)
_TRACEBACK_CONT_RE = re.compile(
    r"(?i)^(?:[ \t]+|File \"[^\"]+\",\s*line \d+|During handling of the above exception|The above exception was the direct cause|Caused by:)"
)
_TRACEBACK_EXC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit)\b(?::|$)")
_LABELLED_LOG_HEADER_RE = re.compile(r"(?i)^[ \t]*(?:full\s+log|stack\s*trace|traceback|stderr|stdout)\s*:")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?])|(?<=\.)(?=\s|$)")
_PLAN_ORDERED_RE = re.compile(r"^[ \t]*\d+[.)][ \t]+\S")
_PLAN_HEADING_RE = re.compile(r"^[ \t]*#{2,3}[ \t]+\S")
_SPOKEN_FENCE_MAX_LINES = 4
_SPOKEN_FENCE_MAX_CHARS = 240


def _sanitize_utf8(text: str) -> str:
    """Replace lone UTF-16 surrogates (e.g. from ``surrogateescape``) with U+FFFD."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in text)


def truncate_utf8_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    """Truncate ``text`` to at most ``max_bytes`` UTF-8 bytes without splitting code points.

    Returns ``(truncated_text, was_truncated)``.
    """
    value = _sanitize_utf8(str(text or ""))
    limit = max(0, int(max_bytes))
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value, False
    if limit == 0:
        return "", bool(encoded)
    cut = encoded[:limit].decode("utf-8", errors="ignore")
    return cut, True


def _strip_fenced_blocks(text: str, *, keep_short_blocks: bool) -> str:
    """Remove or unwrap CommonMark fenced blocks while omitting tracebacks when prose exists."""
    lines = text.splitlines()
    segments: list[tuple[bool, list[str]]] = []
    prose_buf: list[str] = []
    block_buf: list[str] = []
    fence_char = ""
    fence_len = 0

    for line in lines:
        if not fence_char:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                marker, info = match.group(1), match.group(2)
                if marker[0] == "`" and "`" in info:
                    prose_buf.append(line)
                    continue
                if prose_buf:
                    segments.append((False, prose_buf))
                    prose_buf = []
                fence_char = marker[0]
                fence_len = len(marker)
                block_buf = []
                continue
            prose_buf.append(line)
        else:
            stripped = line.lstrip(" \t")
            indent = len(line) - len(stripped)
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char)
                if not rest.strip(" \t"):
                    segments.append((True, block_buf))
                    block_buf = []
                    fence_char = ""
                    fence_len = 0
                    continue
            block_buf.append(line)

    if fence_char:
        segments.append((True, block_buf))
    if prose_buf:
        segments.append((False, prose_buf))

    has_prose = any(not is_block and any(ln.strip() for ln in seg) for is_block, seg in segments)
    out_lines: list[str] = []
    for is_block, seg in segments:
        if not is_block:
            out_lines.extend(seg)
            continue
        if not keep_short_blocks and has_prose:
            continue
        raw_block = "\n".join(seg)
        content_lines = [ln.strip() for ln in seg if ln.strip() and not _FENCE_OPEN_RE.match(ln)]
        if not content_lines:
            continue
        is_log_or_trace = bool(_TECH_LOG_CUE_RE.search(raw_block)) or (
            sum(1 for ln in content_lines if _LOG_LINE_RE.match(ln)) >= 2
        )
        if has_prose and is_log_or_trace:
            continue
        joined = "\n".join(content_lines)
        if len(content_lines) <= _SPOKEN_FENCE_MAX_LINES and len(joined) <= _SPOKEN_FENCE_MAX_CHARS:
            out_lines.extend(content_lines)
        else:
            preview: list[str] = []
            used = 0
            for ln in content_lines[: max(1, _SPOKEN_FENCE_MAX_LINES - 1)]:
                if used + len(ln) > _SPOKEN_FENCE_MAX_CHARS:
                    remaining = _SPOKEN_FENCE_MAX_CHARS - used
                    if remaining > 16:
                        preview.append(ln[:remaining].rstrip())
                    break
                preview.append(ln)
                used += len(ln) + 1
            if preview:
                preview[-1] = preview[-1] + " ..."
                out_lines.extend(preview)
    return "\n".join(out_lines).strip()


class _SnapshotLock:
    """Weak-referenceable mutex context manager for per-snapshot mutual exclusion."""

    __slots__ = ("_lock", "__weakref__")

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def __enter__(self) -> _SnapshotLock:
        self._lock.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._lock.release()


_DIFF_SNAPSHOT_LOCKS_GUARD = threading.Lock()
_DIFF_SNAPSHOT_LOCKS: weakref.WeakValueDictionary[tuple[str, str], _SnapshotLock] = (
    weakref.WeakValueDictionary()
)


def _diff_snapshot_lock(resolved_base: Path, relpath: str) -> _SnapshotLock:
    """Return a strong-referenced per-snapshot lock holder scoped to ``(session_dir, diff_relpath)``."""
    key = (os.path.normcase(str(resolved_base)), relpath)
    with _DIFF_SNAPSHOT_LOCKS_GUARD:
        holder = _DIFF_SNAPSHOT_LOCKS.get(key)
        if holder is None:
            holder = _SnapshotLock()
            _DIFF_SNAPSHOT_LOCKS[key] = holder
        return holder


def _is_explicit_log_or_trace_line(line: str) -> bool:
    """Return True only when ``line`` carries an explicit log-record or stack-frame signature."""
    stripped = line.lstrip(" \t")
    if not stripped:
        return False
    return bool(_LOG_LINE_RE.match(stripped) or _TRACEBACK_START_RE.match(line))


def _strip_raw_log_blocks(text: str) -> str:
    """Drop unfenced tracebacks and confirmed log dumps without discarding subsequent prose."""
    lines = text.splitlines()
    kept: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        # 1) Unfenced Python / JS stack trace: skip only the traceback block itself.
        if _TRACEBACK_START_RE.match(line):
            idx += 1
            while idx < total:
                nxt = lines[idx]
                if not nxt.strip():
                    idx += 1
                    break
                if _TRACEBACK_CONT_RE.match(nxt):
                    idx += 1
                    continue
                if _TRACEBACK_EXC_RE.match(nxt.strip()):
                    idx += 1
                    break
                break
            continue

        # 2) Labelled log cue (stdout:/stderr:/etc.): require an explicit log/trace line first;
        # plain indented prose is never treated as a log block.
        if _LABELLED_LOG_HEADER_RE.match(line):
            probe = idx + 1
            while probe < total and not lines[probe].strip():
                probe += 1
            if probe < total and _is_explicit_log_or_trace_line(lines[probe]):
                first_line = lines[probe]
                base_indent = len(first_line) - len(first_line.lstrip(" \t"))
                if _TRACEBACK_START_RE.match(first_line):
                    run_end = probe + 1
                    while run_end < total:
                        nxt = lines[run_end]
                        if not nxt.strip():
                            break
                        nxt_indent = len(nxt) - len(nxt.lstrip(" \t"))
                        if _TRACEBACK_CONT_RE.match(nxt) or nxt_indent > base_indent:
                            run_end += 1
                            continue
                        if _TRACEBACK_EXC_RE.match(nxt.strip()):
                            run_end += 1
                            break
                        break
                    if (run_end - probe) >= 2:
                        idx = run_end
                        continue
                else:
                    run_end = probe
                    explicit_count = 0
                    while run_end < total:
                        nxt = lines[run_end]
                        stripped_nxt = nxt.lstrip(" \t")
                        if not stripped_nxt:
                            break
                        nxt_indent = len(nxt) - len(stripped_nxt)
                        if _LOG_LINE_RE.match(stripped_nxt) or _TRACEBACK_START_RE.match(nxt):
                            explicit_count += 1
                            run_end += 1
                            continue
                        if explicit_count > 0 and nxt_indent > base_indent:
                            run_end += 1
                            continue
                        break
                    if explicit_count >= 1 and (run_end - probe) >= 2:
                        idx = run_end
                        continue

        # 3) Stand-alone contiguous log dump (>=3 timestamped/severity log lines).
        if _LOG_LINE_RE.match(line):
            run_end = idx + 1
            while run_end < total and _LOG_LINE_RE.match(lines[run_end]):
                run_end += 1
            if (run_end - idx) >= 3:
                idx = run_end
                continue

        kept.append(line)
        idx += 1

    stripped = "\n".join(kept).strip()
    return stripped if stripped else text


def build_spoken_brief(text: str, *, max_tokens: int | None = None) -> str:
    """Distill a commission result into a spoken-safe brief capped to ``max_tokens``.

    Removes fenced code/log dumps, shortens deep filesystem paths and long URLs,
    strips inline markdown markers, and truncates to ``TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS``
    (250 tokens by default) regardless of voice or text delivery mode.
    """
    from utils.tokenize import truncate_to_tokens

    raw = str(text or "").strip()
    if not raw:
        return ""
    limit = TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS if max_tokens is None else max(0, int(max_tokens))
    cleaned = raw
    if "```" in cleaned or "~~~" in cleaned:
        unwrapped = _strip_fenced_blocks(cleaned, keep_short_blocks=True)
        if unwrapped:
            cleaned = unwrapped
    cleaned = _strip_raw_log_blocks(cleaned)
    cleaned = _MD_IMAGE_RE.sub(lambda m: m.group(1).strip(), cleaned)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _WIN_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _POSIX_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _LONG_URL_RE.sub(lambda m: m.group(1) if len(m.group(0)) > 48 else m.group(0), cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_RE.sub(r"\1", cleaned)
    cleaned = "\n".join(_MD_HEADING_RE.sub("", ln) for ln in cleaned.splitlines())
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    candidate = cleaned or raw
    return truncate_to_tokens(candidate, limit).strip()


def extract_outcome_brief(text: str, *, max_chars: int | None = None) -> str:
    """Extract a rule-based single-sentence terminal summary for HUD cards (0 LLM calls).

    Returns at most ``TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS`` (48) characters.
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    limit = TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS if max_chars is None else max(1, int(max_chars))
    cleaned = _strip_fenced_blocks(raw, keep_short_blocks=False) if ("```" in raw or "~~~" in raw) else raw
    if not cleaned:
        cleaned = raw
    cleaned = _MD_IMAGE_RE.sub(lambda m: m.group(1).strip(), cleaned)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _WIN_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _POSIX_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _LONG_URL_RE.sub(lambda m: m.group(1) if len(m.group(0)) > 48 else m.group(0), cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_RE.sub(r"\1", cleaned)

    first_line = ""
    fallback_heading = ""
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _MD_HEADING_RE.match(stripped):
            if not fallback_heading:
                fallback_heading = _MD_HEADING_RE.sub("", stripped).strip()
            continue
        candidate = _MD_BULLET_RE.sub("", stripped).strip()
        if candidate:
            first_line = candidate
            break
    if not first_line:
        first_line = fallback_heading or " ".join(cleaned.split())
    if not first_line:
        return ""

    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(first_line) if part and part.strip()]
    sentence = parts[0] if parts else first_line
    sentence = re.sub(r"\s+", " ", sentence).strip()
    if len(sentence) <= limit:
        return sentence
    if limit <= 1:
        return sentence[:limit]
    return sentence[: limit - 1].rstrip() + "…"


def extract_error_preview(text: str, *, max_lines: int = 5, max_chars: int = 600) -> str:
    """Return a bounded preview of error text (up to ``max_lines`` lines and ``max_chars`` chars)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    lines = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
    preview = "\n".join(lines[: max(1, int(max_lines))])
    if len(preview) > max_chars:
        preview = preview[: max(1, max_chars - 1)].rstrip() + "…"
    return preview


def extract_plan_step_count(plan_text: str) -> int:
    """Count plan steps by rule from markdown ordered items or level 2/3 headings.

    Returns 0 when no clear step list is detected (callers then mention only the
    host-owned commission title without using agent-authored summary text).
    """
    raw = str(plan_text or "")
    if not raw.strip():
        return 0
    in_fence = False
    ordered = 0
    headings = 0
    for line in raw.splitlines():
        if _FENCE_OPEN_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if _PLAN_ORDERED_RE.match(line):
            ordered += 1
        elif _PLAN_HEADING_RE.match(line):
            headings += 1
    if ordered > 0:
        return ordered
    return headings


def build_commission_ref(
    commission_id: str,
    *,
    familiar: str | None = None,
    project: str | None = None,
    tab: str = "overview",
) -> dict[str, Any]:
    """Build a canonical ``powerDetailRef`` dict targeting a commission detail tab."""
    resolved_tab = tab if tab in COMMISSION_DETAIL_TABS else "overview"
    ref: dict[str, Any] = {
        "page": "commission",
        "commission": str(commission_id),
        "tab": resolved_tab,
    }
    if familiar:
        ref["familiar"] = str(familiar)
    if project:
        ref["project"] = str(project)
    return ref


def extract_doing_step(commission: Any, calls: tuple[dict[str, Any], ...], *, for_a_model: bool = False) -> str:
    """Extract the current HUD ``doing`` line via ``board.doing_of`` without repeating title.

    Stays within ``BOARD_DOING_MAX_TOKENS`` (60 tokens) and removes the leading
    commission title segment that duplicates the HUD card description line.
    """
    from config.nekopower_settings import BOARD_DOING_PART_MAX_TOKENS
    from nekopower.host.board import _cut, doing_of

    if commission is None:
        return ""
    combined = doing_of(commission, calls, for_a_model=for_a_model)
    if not combined:
        return ""
    title_prefix = _cut(getattr(commission, "title", "") or "", BOARD_DOING_PART_MAX_TOKENS)
    if not title_prefix:
        return combined
    if combined == title_prefix:
        return ""
    sep = f"{title_prefix} · "
    if combined.startswith(sep):
        return combined[len(sep) :].strip()
    return combined


def validate_diff_relpath(rel_path: str) -> str | None:
    """Validate and normalize a repository-relative diff path, rejecting traversal or escapes.

    Returns a POSIX-normalized relative path (``/`` separators) or None when invalid.
    """
    raw = _sanitize_utf8(str(rel_path or "")).strip()
    if not raw or len(raw) > 1024:
        return None
    if any(ord(ch) < 32 for ch in raw):
        return None
    if "\\" in raw:
        return None
    if raw.startswith("/") or raw.startswith("~"):
        return None
    if ":" in raw:
        return None
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return "/".join(parts)


def diff_snapshot_relpath(commission_id: str) -> str:
    """Return the relative path under ``<session_dir>`` where a commission's diff snapshot lives."""
    from nekopower.host.paths import safe_segment

    raw = str(commission_id or "").strip()
    try:
        safe_id = safe_segment(raw, "commission id")
    except ValueError:
        import hashlib

        safe_id = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]
    return f"{_DIFF_SNAPSHOT_SUBDIR}/diff-{safe_id}.json"


def _resolve_snapshot_file(session_dir: str | Path, diff_relpath: str) -> Path | None:
    """Resolve ``diff_relpath`` strictly inside ``<session_dir>/outputs/`` without escaping."""
    rel = validate_diff_relpath(diff_relpath)
    if rel is None or not rel.startswith(f"{_DIFF_SNAPSHOT_SUBDIR}/"):
        return None
    parts = rel.split("/")
    if len(parts) != 2 or not parts[1].startswith("diff-") or not parts[1].endswith(".json"):
        return None
    try:
        root = Path(session_dir).resolve(strict=True)
        outputs = (root / _DIFF_SNAPSHOT_SUBDIR).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if outputs.parent != root or outputs.is_symlink():
        return None
    candidate = outputs / parts[1]
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if resolved.parent != outputs or not resolved.is_file():
        return None
    return resolved


def build_bounded_diff_snapshot(
    commission_id: str,
    entries: list[dict[str, Any]],
    *,
    file_max_bytes: int | None = None,
    total_max_bytes: int | None = None,
    max_files: int | None = None,
) -> dict[str, Any]:
    """Construct a bounded JSON-serializable diff snapshot payload from per-file diff records.

    Each item in ``entries`` may provide:
    ``path``, ``status`` (``M``/``A``/``D``/``R``/``C``), ``additions``,
    ``deletions``, ``binary`` (bool), ``size_bytes`` (int), and ``patch`` (str).
    Binary files keep only filename and ``size_bytes`` with an empty patch.
    """
    per_file_cap = COMMISSION_DIFF_FILE_MAX_BYTES if file_max_bytes is None else max(0, int(file_max_bytes))
    total_cap = COMMISSION_DIFF_TOTAL_MAX_BYTES if total_max_bytes is None else max(0, int(total_max_bytes))
    files_cap = COMMISSION_DIFF_MAX_FILES if max_files is None else max(0, int(max_files))

    truncated = False
    files: list[dict[str, Any]] = []
    patches: dict[str, dict[str, Any]] = {}
    used_patch_bytes = 0

    for item in entries:
        if len(files) >= files_cap:
            truncated = True
            break
        raw_path = str(item.get("path") or "").replace("\\", "/")
        rel = validate_diff_relpath(raw_path)
        if rel is None:
            continue
        binary = bool(item.get("binary", False))
        status = str(item.get("status") or "M").strip()[:8] or "M"
        raw_size = item.get("size_bytes")
        size_bytes: int | None = None if raw_size is None else max(0, int(raw_size))
        additions = 0 if binary else max(0, int(item.get("additions") or 0))
        deletions = 0 if binary else max(0, int(item.get("deletions") or 0))

        patch_text = ""
        patch_truncated = False
        omitted_by_budget = False
        if not binary:
            raw_patch = str(item.get("patch") or "")
            upstream_omitted = bool(item.get("omitted_by_budget", False))
            upstream_truncated = bool(item.get("truncated", False)) or upstream_omitted
            patch_text, patch_truncated = truncate_utf8_bytes(raw_patch, per_file_cap)
            remaining = max(0, total_cap - used_patch_bytes)
            encoded_len = len(patch_text.encode("utf-8"))
            if encoded_len > remaining:
                patch_text, cut_total = truncate_utf8_bytes(patch_text, remaining)
                patch_truncated = patch_truncated or cut_total
                if remaining == 0 and encoded_len > 0:
                    omitted_by_budget = True
                truncated = True
                encoded_len = len(patch_text.encode("utf-8"))
            if upstream_omitted:
                omitted_by_budget = True
            if upstream_truncated:
                patch_truncated = True
            if patch_truncated:
                truncated = True
            used_patch_bytes += encoded_len

        files.append(
            {
                "path": rel,
                "status": status,
                "additions": additions,
                "deletions": deletions,
                "binary": binary,
                "size_bytes": size_bytes,
            }
        )
        patches[rel] = {
            "patch": "" if binary else patch_text,
            "truncated": patch_truncated,
            "omitted_by_budget": omitted_by_budget,
            "binary": binary,
            "size_bytes": size_bytes,
        }

    return {
        "version": _DIFF_SNAPSHOT_VERSION,
        "commission_id": str(commission_id),
        "truncated": truncated,
        "files": files,
        "patches": patches,
    }


def write_diff_snapshot_sync(
    session_dir: str | Path,
    commission_id: str,
    entries: list[dict[str, Any]],
    *,
    file_max_bytes: int | None = None,
    total_max_bytes: int | None = None,
    max_files: int | None = None,
    merge_existing: bool = True,
) -> tuple[str, int, bool] | None:
    """Write a bounded diff snapshot JSON file under ``<session_dir>/outputs/``. Blocking.

    When ``merge_existing`` is True and a snapshot for ``commission_id`` already
    exists on disk (from an earlier landing of the same commission), prior files
    are preserved and overwritten only for paths present in ``entries`` before
    re-applying the diff budget caps.

    Returns ``(relpath, written_bytes, truncated)`` on success, or ``None`` if
    ``session_dir`` does not exist or writing fails safely.
    """
    base = Path(session_dir)
    if not base.is_dir() or base.is_symlink():
        return None
    try:
        resolved_base = base.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    relpath = diff_snapshot_relpath(commission_id)
    outputs_dir = base / _DIFF_SNAPSHOT_SUBDIR
    if outputs_dir.is_symlink():
        return None
    outputs_dir.mkdir(parents=True, exist_ok=True)

    lock = _diff_snapshot_lock(resolved_base, relpath)
    with lock:
        effective_entries = list(entries)
        prior_truncated = False
        if merge_existing:
            existing = _read_diff_snapshot_unlocked(base, relpath)
            if isinstance(existing, dict) and isinstance(existing.get("files"), list):
                merged_by_path: dict[str, dict[str, Any]] = {}
                existing_patches = existing.get("patches") if isinstance(existing.get("patches"), dict) else {}
                for old_meta in existing["files"]:
                    if not isinstance(old_meta, dict):
                        continue
                    old_path = validate_diff_relpath(str(old_meta.get("path") or "").replace("\\", "/"))
                    if old_path is None:
                        continue
                    old_patch_entry = existing_patches.get(old_path) if isinstance(existing_patches, dict) else None
                    if not isinstance(old_patch_entry, dict):
                        old_patch_entry = {}
                    merged_by_path[old_path] = {
                        "path": old_path,
                        "status": old_meta.get("status", "M"),
                        "additions": old_meta.get("additions", 0),
                        "deletions": old_meta.get("deletions", 0),
                        "binary": bool(old_meta.get("binary", old_patch_entry.get("binary", False))),
                        "size_bytes": old_meta.get("size_bytes", old_patch_entry.get("size_bytes")),
                        "patch": str(old_patch_entry.get("patch") or ""),
                        "truncated": bool(old_patch_entry.get("truncated", False)),
                        "omitted_by_budget": bool(old_patch_entry.get("omitted_by_budget", False)),
                    }
                for new_item in entries:
                    if not isinstance(new_item, dict):
                        continue
                    new_path = validate_diff_relpath(str(new_item.get("path") or "").replace("\\", "/"))
                    if new_path is None:
                        continue
                    merged_by_path[new_path] = dict(new_item, path=new_path)
                effective_entries = list(merged_by_path.values())
                prior_truncated = bool(existing.get("truncated", False))

        snapshot = build_bounded_diff_snapshot(
            commission_id,
            effective_entries,
            file_max_bytes=file_max_bytes,
            total_max_bytes=total_max_bytes,
            max_files=max_files,
        )
        if prior_truncated:
            snapshot["truncated"] = True
        total_cap = COMMISSION_DIFF_TOTAL_MAX_BYTES if total_max_bytes is None else max(0, int(total_max_bytes))
        encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        # Guard final serialized JSON size including metadata wrapper against total_cap.
        if len(encoded) > total_cap:
            snapshot["truncated"] = True
            encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            overflow = len(encoded) - total_cap
            # 1) Trim patches from the tail until serialized size fits total_cap.
            for file_meta in reversed(snapshot["files"]):
                if overflow <= 0:
                    break
                entry = snapshot["patches"].get(file_meta["path"])
                if not isinstance(entry, dict) or not entry.get("patch"):
                    continue
                raw_bytes = len(str(entry["patch"]).encode("utf-8"))
                keep = max(0, raw_bytes - overflow - 64)
                trimmed, _ = truncate_utf8_bytes(str(entry["patch"]), keep)
                entry["patch"] = trimmed
                entry["truncated"] = True
                if not trimmed and raw_bytes > 0:
                    entry["omitted_by_budget"] = True
                encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                overflow = len(encoded) - total_cap
            # 2) If metadata alone still exceeds total_cap, drop tail file entries until it fits.
            while overflow > 0 and snapshot["files"]:
                dropped = snapshot["files"].pop()
                snapshot["patches"].pop(dropped["path"], None)
                encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                overflow = len(encoded) - total_cap
            # 3) If even the empty wrapper exceeds total_cap, refuse to write an oversized snapshot.
            if len(encoded) > total_cap:
                logger.warning(
                    "commission %s: diff snapshot metadata (%d bytes) exceeds total_cap=%d; skipping write",
                    commission_id,
                    len(encoded),
                    total_cap,
                )
                return None

        target = base / relpath
        tmp = target.with_name(target.name + ".tmp")
        if target.is_symlink() or tmp.is_symlink():
            logger.warning("commission %s: refusing to write diff snapshot through symlink", commission_id)
            return None
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd: int | None = None
        try:
            try:
                fd = os.open(tmp, open_flags, 0o600)
            except FileExistsError:
                if tmp.is_symlink():
                    logger.warning("commission %s: refusing to follow symlink temp file", commission_id)
                    return None
                # Clear a leftover regular temp file from an interrupted prior write once.
                tmp.unlink(missing_ok=True)
                fd = os.open(tmp, open_flags, 0o600)
            with os.fdopen(fd, "wb") as handle:
                fd = None
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            if target.is_symlink():
                tmp.unlink(missing_ok=True)
                logger.warning("commission %s: target diff snapshot became symlink; aborting replace", commission_id)
                return None
            os.replace(tmp, target)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    # Best-effort descriptor cleanup; the write failure itself is logged below.
                    logger.debug("commission %s: closing diff snapshot temp fd failed", commission_id, exc_info=True)
            try:
                if not tmp.is_symlink():
                    tmp.unlink(missing_ok=True)
            except OSError:
                # Best-effort temp file cleanup; the write failure itself is logged below.
                logger.debug("commission %s: removing diff snapshot temp file failed", commission_id, exc_info=True)
            logger.warning("commission %s: writing diff snapshot failed", commission_id, exc_info=True)
            return None

    logger.info(
        "commission %s: wrote diff snapshot %s (%d bytes, %d files, truncated=%s)",
        commission_id,
        relpath,
        len(encoded),
        len(snapshot["files"]),
        bool(snapshot["truncated"]),
    )
    return relpath, len(encoded), bool(snapshot["truncated"])


def _read_diff_snapshot_unlocked(session_dir: str | Path, diff_relpath: str) -> dict[str, Any] | None:
    """Read a diff snapshot JSON without acquiring the per-snapshot lock. Blocking."""
    resolved = _resolve_snapshot_file(session_dir, diff_relpath)
    if resolved is None:
        return None
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return None
    return data


def read_diff_snapshot_sync(session_dir: str | Path, diff_relpath: str) -> dict[str, Any] | None:
    """Read a previously written diff snapshot JSON from ``<session_dir>/outputs/``. Blocking."""
    rel = validate_diff_relpath(diff_relpath)
    if rel is None:
        return None
    base = Path(session_dir)
    if not base.is_dir() or base.is_symlink():
        return None
    try:
        resolved_base = base.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    with _diff_snapshot_lock(resolved_base, rel):
        return _read_diff_snapshot_unlocked(base, rel)
