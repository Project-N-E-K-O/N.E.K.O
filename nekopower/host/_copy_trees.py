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

"""Directory-link helpers, 3-way text merge, and non-git working copy storage.

Synchronous filesystem and merge helpers used by ``nekopower.host.worktrees``
inside worker threads. Keeps all non-git working copy metadata outside the
user's project directory (under ``<copies_base>/.nekopower-copies/<id>/``),
never mutates the project directory except during an atomic landing with full
backup/restore, and always unlinks directory junctions/symlinks before any
recursive deletion so a project's dependency directories are never deleted.
"""

from __future__ import annotations

import contextlib
import difflib
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

COPY_META_DIR = ".nekopower-copies"
_META_FILE = "meta.json"
_BASE_MANIFEST_FILE = "base_manifest.json"
_BLOBS_DIR = "blobs"
_PENDING_DIR = "pending"
_CONFLICTS_DIR = "conflicts"
_UNRESOLVED_CONFLICTS_FILE = "unresolved.json"
_ROLLBACK_INCOMPLETE_FILE = "rollback_incomplete.json"
_LANDING_INTENT_FILE = "landing_intent.json"
_XATTR_MISSING_ERRNOS = frozenset(
    code for code in (getattr(errno, "ENODATA", None), getattr(errno, "ENOATTR", None)) if code is not None
)


class CopyCancelled(RuntimeError):
    """Raised inside a synchronous copy worker thread when cancellation is requested."""


class CopyProjectDrifted(OSError):
    """Raised when a target project file changed right before ``apply_copy_changes`` mutated it."""

    def __init__(self, drifted: list[str], mutated: list[str]) -> None:
        self.drifted = list(drifted)
        self.mutated = list(mutated)
        super().__init__(f"project files changed while landing ({', '.join(self.drifted[:5])}); merge again")


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise CopyCancelled("copy operation cancelled")
_CHUNK_BYTES = 256 * 1024
_BINARY_PROBE_BYTES = 8000


class CopyTooLarge(Exception):
    """Raised when a non-git project directory exceeds copy limits."""


# -- path & link helpers ------------------------------------------------------


def fs_path(path: Path | str) -> str:
    """Return ``path`` in a form Windows opens past 260 characters; unchanged elsewhere."""
    text = os.path.abspath(str(path))
    if sys.platform != "win32" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def same_path(left: Path | str, right: Path | str) -> bool:
    """Return whether two paths normalize to the same absolute path."""
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))


def relative_posix(path: Path | str, root: Path | str) -> str | None:
    """Return ``path`` relative to ``root`` with ``/`` separators, ``""`` for equal, or None if outside."""
    try:
        rel = os.path.relpath(fs_path(path), fs_path(root))
    except ValueError:
        return None
    if rel == ".":
        return ""
    rel = rel.replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        return None
    return rel


def is_dir_link(path: Path | str) -> bool:
    """Return whether ``path`` is a symbolic link or a Windows directory junction/symlink reparse point."""
    raw = fs_path(path)
    if os.path.islink(raw):
        return True
    if sys.platform != "win32":
        return False
    try:
        info = os.lstat(raw)
    except OSError:
        return False
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if not (getattr(info, "st_file_attributes", 0) & reparse_attr):
        return False
    tag = getattr(info, "st_reparse_tag", 0)
    mount_point = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    symlink_tag = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
    return tag in (mount_point, symlink_tag)


def make_dir_link(source: Path, destination: Path) -> None:
    """Create a directory link from ``destination`` to ``source`` (junction on Windows, symlink on POSIX)."""
    src = os.path.abspath(os.path.realpath(str(source)))
    dst = os.path.abspath(str(destination))
    if sys.platform == "win32":
        import _winapi  # type: ignore[import-not-found]

        # CreateJunction prepends \??\ internally; never pass a \\?\ extended prefix to it.
        _winapi.CreateJunction(src, dst)
        return
    os.symlink(src, dst, target_is_directory=True)


def remove_dir_link(path: Path | str) -> None:
    """Remove a single directory symlink or Windows junction without touching its target."""
    raw = fs_path(path)
    if os.path.islink(raw):
        os.unlink(raw)
        return
    if is_dir_link(path):
        os.rmdir(raw)


def unlink_dependencies(root: Path, links: Iterable[str]) -> list[str]:
    """Unlink recorded dependency directory links under ``root`` without touching their targets.

    Returns the relative paths that could not be unlinked.
    """
    failed: list[str] = []
    ordered = sorted(set(links), key=lambda item: item.count("/"), reverse=True)
    for rel in ordered:
        if has_link_ancestor(root, rel):
            # Refuse to unlink through a parent directory that was replaced with a symlink/junction.
            continue
        candidate = root / rel
        if not os.path.lexists(fs_path(candidate)):
            continue
        if not is_dir_link(candidate):
            # User or agent replaced it with a real directory/file: do not special-case unlink.
            continue
        try:
            remove_dir_link(candidate)
        except OSError:
            failed.append(rel)
    return failed


def remove_tree_safe(path: Path | str) -> None:
    """Remove ``path`` recursively, unlinking every directory junction/symlink first so targets are never touched."""
    raw = fs_path(path)
    if not os.path.lexists(raw):
        return
    if is_dir_link(path):
        remove_dir_link(path)
        return
    if os.path.isfile(raw) or os.path.islink(raw):
        with contextlib.suppress(OSError):
            os.chmod(raw, stat.S_IWRITE | stat.S_IREAD)
        os.unlink(raw)
        return

    # Unlink nested junctions/symlinks top-down before rmtree ever traverses them.
    for current, dirs, _files in os.walk(raw, topdown=True, followlinks=False):
        for name in list(dirs):
            full = os.path.join(current, name)
            if is_dir_link(full):
                dirs.remove(name)
                remove_dir_link(full)

    def clear_read_only(function: Any, failed: str, _info: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(failed, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            function(failed)

    shutil.rmtree(raw, onerror=clear_read_only)


def link_dependency_paths(
    source_root: Path,
    dest_root: Path,
    candidates: Iterable[str],
    *,
    limit: int,
) -> tuple[str, ...]:
    """Link existing dependency directories from ``source_root`` into ``dest_root`` (best effort per entry)."""
    linked: list[str] = []
    seen: set[str] = set()
    for raw in sorted(candidates):
        rel = raw.strip().strip("/")
        if not rel or rel in seen or len(linked) >= limit:
            continue
        seen.add(rel)
        src = source_root / rel
        dst = dest_root / rel
        try:
            if not os.path.isdir(fs_path(src)):
                continue
            # Ensure resolved target is an actual directory (not a broken link).
            real_src = Path(os.path.realpath(str(src)))
            if not real_src.is_dir():
                continue
            # Do not link if destination already exists (tracked file/dir) or parent is missing/escaping.
            if os.path.lexists(fs_path(dst)):
                continue
            if not dst.parent.is_dir() or is_dir_link(dst.parent):
                continue
            if relative_posix(Path(os.path.realpath(str(dst.parent))), Path(os.path.realpath(str(dest_root)))) is None:
                continue
            make_dir_link(real_src, dst)
        except OSError:
            continue
        linked.append(rel)
    return tuple(linked)


def active_links(root: Path, recorded: Iterable[str]) -> tuple[str, ...]:
    """Return those of ``recorded`` that still exist as directory links under ``root``."""
    return tuple(rel for rel in recorded if is_dir_link(root / rel))


# -- 3-way text merge ---------------------------------------------------------


def is_binary_bytes(data: bytes) -> bool:
    """Return whether ``data`` looks binary (contains a NUL byte in its prefix, matching git's heuristic)."""
    return b"\x00" in data[:_BINARY_PROBE_BYTES]


_MAX_DIFF_LINES = 25_000
_MAX_DIFF_SPAN = 2_000
_MAX_DIFF_PAIR_WORK = 1_500_000


class _DiffWorkExceeded(Exception):
    """Raised internally when SequenceMatcher pair work exceeds the diff budget."""


def _trim_common_edges(left: list[bytes], right: list[bytes]) -> tuple[int, list[bytes], list[bytes]]:
    limit = min(len(left), len(right))
    prefix = 0
    while prefix < limit and left[prefix] == right[prefix]:
        prefix += 1
    suffix = 0
    rem = limit - prefix
    while suffix < rem and left[len(left) - 1 - suffix] == right[len(right) - 1 - suffix]:
        suffix += 1
    return prefix, left[prefix : len(left) - suffix], right[prefix : len(right) - suffix]


def _diff_work_exceeds_budget(left: list[bytes], right: list[bytes], budget: int | None = None) -> bool:
    limit = _MAX_DIFF_PAIR_WORK if budget is None else budget
    if not left or not right:
        return False
    left_counts = Counter(left)
    right_counts = Counter(right)
    work = 0
    for line, count in left_counts.items():
        other = right_counts.get(line)
        if other:
            work += count * other
            if work > limit:
                return True
    return False


def _prepare_diff_inputs(left: list[bytes], right: list[bytes]) -> tuple[int, list[bytes], list[bytes]] | None:
    """Return ``(prefix_offset, left_slice, right_slice)`` within SequenceMatcher budget, or None if over budget."""
    if max(len(left), len(right)) <= _MAX_DIFF_SPAN and not _diff_work_exceeds_budget(left, right):
        return 0, left, right
    prefix, left_mid, right_mid = _trim_common_edges(left, right)
    if max(len(left_mid), len(right_mid)) > _MAX_DIFF_SPAN or _diff_work_exceeds_budget(left_mid, right_mid):
        return None
    return prefix, left_mid, right_mid


def line_diff_counts(old: bytes | None, new: bytes | None) -> tuple[int | None, int | None]:
    """Return ``(added_lines, deleted_lines)`` between ``old`` and ``new``, or ``(None, None)`` for binary/oversized data."""
    old_bytes = old or b""
    new_bytes = new or b""
    if is_binary_bytes(old_bytes) or is_binary_bytes(new_bytes):
        return None, None
    old_lines = old_bytes.splitlines()
    new_lines = new_bytes.splitlines()
    if len(old_lines) + len(new_lines) > _MAX_DIFF_LINES:
        return None, None
    prepared = _prepare_diff_inputs(old_lines, new_lines)
    if prepared is None:
        return None, None
    _prefix, old_cmp, new_cmp = prepared
    matcher = difflib.SequenceMatcher(None, old_cmp, new_cmp, autojunk=False)
    added = 0
    deleted = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            deleted += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, deleted


@dataclass(frozen=True)
class _Hunk:
    start: int
    end: int
    lines: tuple[bytes, ...]


def _diff_hunks(base: list[bytes], side: list[bytes]) -> list[_Hunk]:
    prepared = _prepare_diff_inputs(base, side)
    if prepared is None:
        raise _DiffWorkExceeded()
    prefix, base_cmp, side_cmp = prepared
    matcher = difflib.SequenceMatcher(None, base_cmp, side_cmp, autojunk=False)
    hunks: list[_Hunk] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            hunks.append(_Hunk(i1 + prefix, i2 + prefix, tuple(side_cmp[j1:j2])))
    return hunks


def _reconstruct_region(base: list[bytes], hunks: list[_Hunk], region_start: int, region_end: int) -> list[bytes]:
    out: list[bytes] = []
    pos = region_start
    for hunk in hunks:
        if hunk.start > pos:
            out.extend(base[pos : hunk.start])
        out.extend(hunk.lines)
        pos = hunk.end
    if pos < region_end:
        out.extend(base[pos:region_end])
    return out


def _hunks_overlap(a: _Hunk, b: _Hunk) -> bool:
    # Two zero-length insertions at the exact same base offset overlap.
    if a.start == a.end and b.start == b.end:
        return a.start == b.start
    if a.start == a.end:
        return b.start <= a.start <= b.end
    if b.start == b.end:
        return a.start <= b.start <= a.end
    return a.start < b.end and b.start < a.end


def _ensure_trailing_nl(chunks: list[bytes]) -> list[bytes]:
    if not chunks:
        return []
    if chunks[-1].endswith((b"\n", b"\r")):
        return chunks
    return [*chunks[:-1], chunks[-1] + b"\n"]


def _whole_file_conflict(
    current: bytes,
    worktree: bytes,
    current_label: bytes,
    worktree_label: bytes,
) -> bytes:
    c_body = current if (not current or current.endswith((b"\n", b"\r"))) else current + b"\n"
    w_body = worktree if (not worktree or worktree.endswith((b"\n", b"\r"))) else worktree + b"\n"
    return (
        b"<<<<<<< "
        + current_label
        + b"\n"
        + c_body
        + b"=======\n"
        + w_body
        + b">>>>>>> "
        + worktree_label
        + b"\n"
    )


def merge3_bytes(
    base: bytes | None,
    current: bytes | None,
    worktree: bytes | None,
    *,
    current_label: bytes = b"project",
    worktree_label: bytes = b"worktree",
) -> tuple[bytes | None, bool]:
    """Perform a 3-way merge of ``(base, current, worktree)`` bytes.

    Returns ``(merged_bytes_or_None_for_delete, has_conflict)``.
    Binary files or modify/delete clashes return ``has_conflict=True``; for
    text files with overlapping divergent edits, standard conflict markers
    (``<<<<<<<``, ``=======``, ``>>>>>>>``) are embedded.
    """
    if worktree == base:
        return current, False
    if current == base:
        return worktree, False
    if current == worktree:
        return current, False

    # Deletion / creation clashes.
    if current is None or worktree is None:
        # One side deleted (or never had) what the other side modified/added.
        # Keep the worktree's version when present so preparing conflicts does not discard it.
        keep = worktree if worktree is not None else current
        return keep, True
    if base is None:
        # Both sides independently added different content at the same path.
        if is_binary_bytes(current) or is_binary_bytes(worktree):
            return worktree, True
        base_lines: list[bytes] = []
    else:
        if is_binary_bytes(base) or is_binary_bytes(current) or is_binary_bytes(worktree):
            return worktree, True
        base_lines = base.splitlines(keepends=True)

    curr_lines = current.splitlines(keepends=True)
    wt_lines = worktree.splitlines(keepends=True)
    if max(len(base_lines), len(curr_lines), len(wt_lines)) > _MAX_DIFF_LINES:
        # Avoid worst-case quadratic SequenceMatcher stalls when both sides edit huge files;
        # embed whole-file conflict markers in O(N) so marker checks still guard landing.
        return _whole_file_conflict(current, worktree, current_label, worktree_label), True
    try:
        curr_hunks = _diff_hunks(base_lines, curr_lines)
        wt_hunks = _diff_hunks(base_lines, wt_lines)
    except _DiffWorkExceeded:
        return _whole_file_conflict(current, worktree, current_label, worktree_label), True

    out: list[bytes] = []
    has_conflict = False
    ci = 0
    wi = 0
    pos = 0

    while ci < len(curr_hunks) or wi < len(wt_hunks):
        if ci < len(curr_hunks) and wi < len(wt_hunks):
            ch = curr_hunks[ci]
            wh = wt_hunks[wi]
            if not _hunks_overlap(ch, wh):
                if (ch.start, ch.end) < (wh.start, wh.end):
                    if ch.start > pos:
                        out.extend(base_lines[pos : ch.start])
                    out.extend(ch.lines)
                    pos = ch.end
                    ci += 1
                    continue
                if wh.start > pos:
                    out.extend(base_lines[pos : wh.start])
                out.extend(wh.lines)
                pos = wh.end
                wi += 1
                continue

            # Expand region to capture all transitively overlapping hunks.
            reg_start = min(ch.start, wh.start)
            reg_end = max(ch.end, wh.end)
            c_group = [ch]
            w_group = [wh]
            ci += 1
            wi += 1
            changed = True
            while changed:
                changed = False
                while ci < len(curr_hunks) and (
                    curr_hunks[ci].start < reg_end
                    or (curr_hunks[ci].start == curr_hunks[ci].end == reg_end)
                ):
                    c_group.append(curr_hunks[ci])
                    reg_end = max(reg_end, curr_hunks[ci].end)
                    ci += 1
                    changed = True
                while wi < len(wt_hunks) and (
                    wt_hunks[wi].start < reg_end
                    or (wt_hunks[wi].start == wt_hunks[wi].end == reg_end)
                ):
                    w_group.append(wt_hunks[wi])
                    reg_end = max(reg_end, wt_hunks[wi].end)
                    wi += 1
                    changed = True

            if reg_start > pos:
                out.extend(base_lines[pos:reg_start])
            c_chunk = _reconstruct_region(base_lines, c_group, reg_start, reg_end)
            w_chunk = _reconstruct_region(base_lines, w_group, reg_start, reg_end)
            if c_chunk == w_chunk:
                out.extend(c_chunk)
            else:
                has_conflict = True
                out.append(b"<<<<<<< " + current_label + b"\n")
                out.extend(_ensure_trailing_nl(c_chunk))
                out.append(b"=======\n")
                out.extend(_ensure_trailing_nl(w_chunk))
                out.append(b">>>>>>> " + worktree_label + b"\n")
            pos = reg_end
        elif ci < len(curr_hunks):
            ch = curr_hunks[ci]
            if ch.start > pos:
                out.extend(base_lines[pos : ch.start])
            out.extend(ch.lines)
            pos = ch.end
            ci += 1
        else:
            wh = wt_hunks[wi]
            if wh.start > pos:
                out.extend(base_lines[pos : wh.start])
            out.extend(wh.lines)
            pos = wh.end
            wi += 1

    if pos < len(base_lines):
        out.extend(base_lines[pos:])
    return b"".join(out), has_conflict


# -- non-git working copy storage & scanning ----------------------------------


@dataclass(frozen=True)
class CopyScan:
    """Files, skipped items, dependency dirs, empty dirs, and totals found under a directory."""

    files: dict[str, dict[str, Any]]
    skipped: tuple[str, ...]
    dependency_dirs: tuple[str, ...]
    total_bytes: int
    digest: str
    empty_dirs: tuple[str, ...] = ()


def copy_meta_root(base_dir: Path) -> Path:
    """Return the hidden metadata root for non-git copies inside ``base_dir``."""
    return base_dir / COPY_META_DIR


def copy_meta_dir(copy_path: Path) -> Path:
    """Return the metadata directory for the non-git copy at ``copy_path``."""
    return copy_meta_root(copy_path.parent) / copy_path.name


def _hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def manifest_digest(files: Mapping[str, Mapping[str, Any]]) -> str:
    """Return a deterministic SHA-256 digest of a file manifest."""
    normalized = []
    for name in sorted(files):
        entry = files[name]
        kind = entry.get("kind", "file")
        if kind == "symlink":
            normalized.append((name, "symlink", str(entry.get("target", ""))))
        else:
            exec_bit = bool(int(entry.get("mode", 0)) & stat.S_IXUSR) if sys.platform != "win32" else False
            normalized.append((name, "file", str(entry.get("sha256", "")), exec_bit))
    raw = json.dumps(normalized, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def scan_copy_directory(
    root: Path,
    *,
    dependency_dirs: Iterable[str],
    max_file_bytes: int,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
    active_dep_links: Iterable[str] = (),
    include_large: Iterable[str] = (),
    hash_files: bool = True,
    discover_dependencies: bool = True,
) -> CopyScan:
    """Walk ``root`` and catalog its files, skipped items, and linkable dependency directories."""
    dep_names = frozenset(dependency_dirs)
    active_set = frozenset(active_dep_links)
    keep_large = frozenset(include_large)
    tracked_dirs = {up for path in keep_large for up in _parents(path)}
    top = fs_path(root)
    files: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []
    found_deps: list[str] = []
    empty_dirs: list[str] = []
    total_bytes = 0

    def _raise_walk_error(err: OSError) -> None:
        raise err

    def _check_entry_limit() -> None:
        if max_files is not None and len(files) + len(empty_dirs) > max_files:
            raise CopyTooLarge(f"{root} has more than {max_files} files and empty directories")

    for current, dirs, filenames in os.walk(top, topdown=True, followlinks=False, onerror=_raise_walk_error):
        orig_dir_count = len(dirs)
        dirs.sort()
        filenames.sort()
        rel_dir = os.path.relpath(current, top)
        prefix = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"
        if rel_dir != "." and orig_dir_count == 0 and not filenames:
            empty_dirs.append(rel_dir.replace(os.sep, "/"))
            _check_entry_limit()

        for dname in list(dirs):
            rel = f"{prefix}{dname}"
            full = os.path.join(current, dname)
            link = is_dir_link(full)
            if rel in active_set and link:
                dirs.remove(dname)
                continue
            if not prefix and dname.lower() == ".git":
                dirs.remove(dname)
                skipped.append(rel + "/")
                continue
            if not link and os.path.lexists(os.path.join(full, ".git")):
                dirs.remove(dname)
                skipped.append(rel + "/")
                continue
            if discover_dependencies and dname in dep_names:
                if rel in tracked_dirs and not link:
                    # Baseline already tracks real files inside this directory (e.g. an agent-created
                    # `vendor/` directory), so keep scanning it rather than treating it as a dep dir.
                    continue
                dirs.remove(dname)
                if not link:
                    found_deps.append(rel)
                elif os.path.isdir(full):
                    # Existing valid directory link in source project: link its resolved target too.
                    found_deps.append(rel)
                continue
            if link:
                dirs.remove(dname)
                if os.path.islink(full):
                    files[rel] = {"kind": "symlink", "target": os.readlink(full)}
                    _check_entry_limit()
                else:
                    skipped.append(rel + "/")
                continue

        for fname in filenames:
            rel = f"{prefix}{fname}"
            if not prefix and fname.lower() == ".git":
                skipped.append(rel)
                continue
            full = os.path.join(current, fname)
            if os.path.islink(full):
                files[rel] = {"kind": "symlink", "target": os.readlink(full)}
                _check_entry_limit()
                continue
            try:
                info = os.lstat(full)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                # Skip special files (named pipes/FIFOs, sockets, device nodes) so opening never stalls.
                skipped.append(rel)
                continue
            if info.st_size > max_file_bytes and rel not in keep_large:
                skipped.append(rel)
                continue
            total_bytes += info.st_size
            if max_total_bytes is not None and total_bytes > max_total_bytes:
                raise CopyTooLarge(f"{root} exceeds {max_total_bytes} bytes of copyable files")
            digest = _hash_file(full) if hash_files else ""
            files[rel] = {
                "kind": "file",
                "sha256": digest,
                "size": info.st_size,
                "mode": stat.S_IMODE(info.st_mode),
            }
            _check_entry_limit()

    return CopyScan(
        files=files,
        skipped=tuple(sorted(skipped)),
        dependency_dirs=tuple(sorted(found_deps)),
        total_bytes=total_bytes,
        digest=manifest_digest(files) if hash_files else "",
        empty_dirs=tuple(sorted(empty_dirs)),
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(fs_path(tmp), "wb") as handle:
            handle.write(data)
        os.replace(fs_path(tmp), fs_path(path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(fs_path(tmp))
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    data = json.dumps(payload, indent=1, sort_keys=True).encode("utf-8")
    _atomic_write_bytes(path, data)


def _file_matches_prefix(target_fs: str, source_fs: str, expected_size: int) -> bool:
    """Return True iff ``target_fs`` has exactly ``expected_size`` bytes matching ``source_fs``'s prefix."""
    if expected_size < 0:
        return False
    remaining = expected_size
    with open(target_fs, "rb") as dst_h, open(source_fs, "rb") as src_h:
        while remaining > 0:
            want = min(65536, remaining)
            got = dst_h.read(want)
            exp = src_h.read(want)
            if len(got) != len(exp) or got != exp or not got:
                return False
            remaining -= len(got)
        return dst_h.read(1) == b""


def _publish_temp_exclusively(
    tmp_fs: str,
    target: str,
    *,
    mode: int | None = None,
    on_created: Callable[[], None] | None = None,
    on_published: Callable[[], None] | None = None,
) -> None:
    """Publish same-directory ``tmp_fs`` to an absent ``target`` without overwriting a concurrent file.

    Calls ``on_created()`` immediately after exclusive creation in the ``O_EXCL`` fallback so callers
    track partial-write ownership; on mid-stream failure removes ``target`` only after verifying it
    still matches the exact created inode and written prefix. Calls ``on_published()`` once ``target``
    is complete and before unlinking ``tmp_fs``, propagating non-ENOENT cleanup errors.
    """
    try:
        os.link(tmp_fs, target)
    except OSError as exc:
        if isinstance(exc, FileExistsError) or not _is_definitely_absent(target):
            raise FileExistsError(f"target {target!r} appeared concurrently; refusing to overwrite") from exc
        open_flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        dst_fd = os.open(target, open_flags, 0o600)
        fd_closed = False
        created_st: os.stat_result | None = None
        confirmed = 0
        attempted = 0
        try:
            with contextlib.suppress(OSError):
                created_st = os.fstat(dst_fd)
            if on_created is not None:
                on_created()
            with open(tmp_fs, "rb") as src_handle:
                while chunk := src_handle.read(65536):
                    view = memoryview(chunk)
                    sent = 0
                    while sent < len(view):
                        attempted = confirmed + (len(view) - sent)
                        n = os.write(dst_fd, view[sent:])
                        if n <= 0:
                            raise OSError("short write while publishing file exclusively")
                        sent += n
                        confirmed += n
            attempted = confirmed
            if sys.platform != "win32" and mode is not None:
                os.fchmod(dst_fd, mode)
        except BaseException:
            if not fd_closed:
                with contextlib.suppress(OSError):
                    os.close(dst_fd)
                fd_closed = True
            if created_st is not None and created_st.st_ino > 0:
                with contextlib.suppress(OSError):
                    live_st = os.lstat(target)
                    if (
                        stat.S_ISREG(live_st.st_mode)
                        and not os.path.islink(target)
                        and live_st.st_dev == created_st.st_dev
                        and live_st.st_ino == created_st.st_ino
                        and confirmed <= live_st.st_size <= attempted
                        and _file_matches_prefix(target, tmp_fs, live_st.st_size)
                    ):
                        os.unlink(target)
            raise
        finally:
            if not fd_closed:
                os.close(dst_fd)
    if on_published is not None:
        on_published()
    try:
        os.unlink(tmp_fs)
    except FileNotFoundError:
        if not _is_definitely_absent(tmp_fs):
            raise


def _atomic_write_file_bytes(
    dst_path: Path,
    data: bytes,
    *,
    mode: int | None = None,
    before_replace: Callable[[], None] | None = None,
    exclusive: bool = False,
    on_temp_created: Callable[[str], None] | None = None,
    on_created: Callable[[], None] | None = None,
    on_published: Callable[[], None] | None = None,
) -> None:
    """Stage ``data`` in a short sibling temp file and atomically replace ``dst_path`` (isolating hard links)."""
    parent_fs = fs_path(dst_path.parent)
    os.makedirs(parent_fs, exist_ok=True)
    tmp_fd, tmp_fs = tempfile.mkstemp(prefix=".nekopower-", suffix=".tmp", dir=parent_fs)
    if on_temp_created is not None:
        on_temp_created(tmp_fs)
    try:
        handle = os.fdopen(tmp_fd, "wb")
        tmp_fd = -1
        with handle:
            handle.write(data)
        if sys.platform != "win32" and mode is not None:
            os.chmod(tmp_fs, mode)
        if before_replace is not None:
            before_replace()
        if exclusive:
            _publish_temp_exclusively(
                tmp_fs, fs_path(dst_path), mode=mode, on_created=on_created, on_published=on_published
            )
        else:
            os.replace(tmp_fs, fs_path(dst_path))
            if on_published is not None:
                on_published()
    except BaseException:
        if tmp_fd >= 0:
            with contextlib.suppress(OSError):
                os.close(tmp_fd)
        with contextlib.suppress(OSError):
            if not _is_definitely_absent(tmp_fs):
                os.unlink(tmp_fs)
        raise


def _atomic_copy_file(
    src_fs: str,
    dst_path: Path,
    *,
    mode: int | None = None,
    preserve_metadata: bool = False,
    before_replace: Callable[[], None] | None = None,
    exclusive: bool = False,
    on_temp_created: Callable[[str], None] | None = None,
    on_created: Callable[[], None] | None = None,
    on_published: Callable[[], None] | None = None,
) -> None:
    """Stage a copy of ``src_fs`` in a short sibling temp file and atomically replace ``dst_path``."""
    parent_fs = fs_path(dst_path.parent)
    os.makedirs(parent_fs, exist_ok=True)
    tmp_fd, tmp_fs = tempfile.mkstemp(prefix=".nekopower-", suffix=".tmp", dir=parent_fs)
    os.close(tmp_fd)
    if on_temp_created is not None:
        on_temp_created(tmp_fs)
    try:
        if preserve_metadata:
            shutil.copy2(src_fs, tmp_fs, follow_symlinks=False)
        else:
            shutil.copyfile(src_fs, tmp_fs)
        if sys.platform != "win32" and mode is not None:
            os.chmod(tmp_fs, mode)
        if before_replace is not None:
            before_replace()
        if exclusive:
            _publish_temp_exclusively(
                tmp_fs, fs_path(dst_path), mode=mode, on_created=on_created, on_published=on_published
            )
        else:
            os.replace(tmp_fs, fs_path(dst_path))
            if on_published is not None:
                on_published()
    except BaseException:
        with contextlib.suppress(OSError):
            if not _is_definitely_absent(tmp_fs):
                os.unlink(tmp_fs)
        raise


def _store_blob_file(src: Path, sha: str, blobs_dir: Path) -> None:
    blobs_dir.mkdir(parents=True, exist_ok=True)
    dst = blobs_dir / sha
    if os.path.isfile(fs_path(dst)):
        return
    tmp = blobs_dir / f".{sha}.{uuid.uuid4().hex}.tmp"
    shutil.copyfile(fs_path(src), fs_path(tmp))
    try:
        actual_sha = _hash_file(fs_path(tmp))
        if actual_sha != sha:
            raise OSError(f"file changed while storing blob for {src}")
        os.replace(fs_path(tmp), fs_path(dst))
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(fs_path(tmp))
        if not os.path.isfile(fs_path(dst)):
            raise


def _store_blob_bytes(data: bytes, blobs_dir: Path) -> str:
    sha = hashlib.sha256(data).hexdigest()
    blobs_dir.mkdir(parents=True, exist_ok=True)
    dst = blobs_dir / sha
    if not os.path.isfile(fs_path(dst)):
        tmp = blobs_dir / f".{sha}.{uuid.uuid4().hex}.tmp"
        with open(fs_path(tmp), "wb") as handle:
            handle.write(data)
        try:
            os.replace(fs_path(tmp), fs_path(dst))
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(fs_path(tmp))
            if not os.path.isfile(fs_path(dst)):
                raise
    return sha


def _read_blob(blobs_dir: Path, sha: str) -> bytes:
    with open(fs_path(blobs_dir / sha), "rb") as handle:
        return handle.read()


def _gc_blobs(blobs_dir: Path, keep: set[str]) -> None:
    if not blobs_dir.is_dir():
        return
    for entry in list(blobs_dir.iterdir()):
        if entry.name not in keep:
            with contextlib.suppress(OSError):
                os.unlink(fs_path(entry))


def read_copy_meta(copy_path: Path, *, strict: bool = False) -> dict[str, Any] | None:
    """Read ``meta.json`` for a non-git copy at ``copy_path``, or return None.

    When ``strict`` is True, missing metadata still returns None, while unreadable
    or corrupt metadata raises ``OSError`` or ``ValueError``.
    """
    meta_file = copy_meta_dir(copy_path) / _META_FILE
    try:
        raw = json.loads(Path(meta_file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        if strict:
            raise
        return None
    if not isinstance(raw, dict) or raw.get("kind") != "copy":
        if strict:
            raise ValueError(f"invalid working-copy metadata in {meta_file}")
        return None
    return raw


def _read_landing_intent(meta_dir: Path) -> dict[str, Any] | None:
    """Return the pending landing intent dict if present, a marker dict if corrupt/unreadable, or None."""
    intent_file = meta_dir / _PENDING_DIR / _LANDING_INTENT_FILE
    intent_fs = fs_path(intent_file)
    try:
        with open(intent_fs, encoding="utf-8") as handle:
            raw = json.loads(handle.read())
    except FileNotFoundError:
        # Only treat the intent file as absent when lstat confirms ENOENT/ENOTDIR (never on dangling links or EIO).
        if _is_definitely_absent(intent_fs):
            return None
        return {"status": "corrupt"}
    except (OSError, ValueError):
        return {"status": "corrupt"}
    return raw if isinstance(raw, dict) else {"status": "corrupt"}


def _has_unfinalized_landing_intent(meta_dir: Path, copy_path: Path) -> bool:
    """Return True when a landing intent marker exists and has not yet been finalized in base_manifest.json."""
    landing_intent = _read_landing_intent(meta_dir)
    if landing_intent is None:
        return False
    intent_digest = str(landing_intent.get("digest") or "")
    if not intent_digest or landing_intent.get("status") == "corrupt":
        return True
    base = read_base_manifest(copy_path)
    if base is None:
        return True
    base_digest = str(base.get("digest") or "")
    return not (base_digest == intent_digest and base.get("source") == "landed")


def _merged_file_mode(existing_mode: int | None, chosen_mode: int) -> int:
    """Preserve an existing POSIX file's permission bits while applying execute-bit transitions."""
    if existing_mode is None:
        return chosen_mode
    if bool(existing_mode & stat.S_IXUSR) == bool(chosen_mode & stat.S_IXUSR):
        return existing_mode
    if bool(chosen_mode & stat.S_IXUSR):
        exec_mask = ((existing_mode & 0o444) >> 2) | stat.S_IXUSR
        return existing_mode | exec_mask
    return existing_mode & ~0o111


def read_base_manifest(copy_path: Path) -> dict[str, Any] | None:
    """Read ``base_manifest.json`` for a non-git copy at ``copy_path``, or return None."""
    manifest_file = copy_meta_dir(copy_path) / _BASE_MANIFEST_FILE
    try:
        raw = json.loads(Path(manifest_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) and isinstance(raw.get("files"), dict) else None


_COPY_XATTR_NAME = "user.nekopower.copy_token"


def _set_copy_xattr(path: Path, token: str) -> bool:
    """Bind ``token`` to ``path`` via an extended attribute on platforms without birth time; return whether stored."""
    if is_dir_link(path):
        return False
    setxattr = getattr(os, "setxattr", None)
    if setxattr is None:
        return False
    raw = fs_path(path)
    encoded = token.encode("utf-8")
    try:
        try:
            setxattr(raw, _COPY_XATTR_NAME, encoded, follow_symlinks=False)
        except TypeError:
            setxattr(raw, _COPY_XATTR_NAME, encoded)
        return True
    except OSError:
        return False


def _read_copy_xattr_state(path: Path) -> tuple[Literal["ok", "missing", "error"], str | None]:
    """Read the copy token extended attribute, distinguishing absent/invalid attributes from I/O errors."""
    if is_dir_link(path):
        return "missing", None
    getxattr = getattr(os, "getxattr", None)
    if getxattr is None:
        return "error", None
    raw = fs_path(path)
    try:
        try:
            data = bytes(getxattr(raw, _COPY_XATTR_NAME, follow_symlinks=False))
        except TypeError:
            data = bytes(getxattr(raw, _COPY_XATTR_NAME))
    except OSError as exc:
        if exc.errno in _XATTR_MISSING_ERRNOS:
            return "missing", None
        return "error", None
    try:
        return "ok", data.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return "missing", None


def _get_copy_xattr(path: Path) -> str | None:
    """Read the copy token extended attribute on ``path``, or return None."""
    state, value = _read_copy_xattr_state(path)
    return value if state == "ok" else None


def _has_incomplete_rollback(meta_dir: Path) -> bool:
    pending_root = meta_dir / _PENDING_DIR
    pending_fs = fs_path(pending_root)
    try:
        with os.scandir(pending_fs) as it:
            entries = list(it)
    except FileNotFoundError:
        return not _is_definitely_absent(pending_fs)
    except OSError:
        return True
    for entry in entries:
        if not entry.name.startswith(("prep-bak-", "resolve-bak-")):
            continue
        marker_fs = fs_path(pending_root / entry.name / _ROLLBACK_INCOMPLETE_FILE)
        if not _is_definitely_absent(marker_fs):
            return True
    return False


def populate_copy(
    project_dir: Path,
    target: Path,
    *,
    token: str,
    dependency_dirs: tuple[str, ...],
    max_file_bytes: int,
    max_files: int,
    max_total_bytes: int,
    link_dependencies: bool,
    link_max: int,
    identity: dict[str, int] | None,
    cancel_event: threading.Event | None = None,
) -> tuple[str, tuple[str, ...], CopyScan]:
    """Copy ``project_dir`` into ``target``, store its baseline blobs/metadata, and link dependency dirs."""
    _check_cancelled(cancel_event)
    scan = scan_copy_directory(
        project_dir,
        dependency_dirs=dependency_dirs,
        max_file_bytes=max_file_bytes,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        hash_files=False,
    )
    _check_cancelled(cancel_event)
    meta_dir = copy_meta_dir(target)
    blobs_dir = meta_dir / _BLOBS_DIR
    blobs_dir.mkdir(parents=True, exist_ok=True)

    # Copy all manifest entries into target, then hash the copied bytes themselves
    # so the baseline manifest and stored blobs always match what landed in the copy.
    actual_files: dict[str, dict[str, Any]] = {}
    actual_bytes = 0
    for rel, entry in sorted(scan.files.items()):
        _check_cancelled(cancel_event)
        src = project_dir / rel
        dst = target / rel
        os.makedirs(fs_path(dst.parent), exist_ok=True)
        if entry["kind"] == "symlink":
            try:
                link_target = os.readlink(fs_path(src))
            except OSError:
                continue
            os.symlink(link_target, fs_path(dst))
            actual_files[rel] = {"kind": "symlink", "target": link_target}
            continue
        try:
            src_stat = os.lstat(fs_path(src))
            if not stat.S_ISREG(src_stat.st_mode):
                continue
            shutil.copy2(fs_path(src), fs_path(dst), follow_symlinks=False)
            copied_stat = os.lstat(fs_path(dst))
            copied_sha = _hash_file(fs_path(dst))
        except FileNotFoundError:
            with contextlib.suppress(OSError):
                if os.path.lexists(fs_path(dst)):
                    os.remove(fs_path(dst))
            continue
        actual_bytes += copied_stat.st_size
        if max_total_bytes is not None and actual_bytes > max_total_bytes:
            raise CopyTooLarge(f"{project_dir} exceeds {max_total_bytes} bytes of copyable files")
        _store_blob_file(dst, copied_sha, blobs_dir)
        actual_files[rel] = {
            "kind": "file",
            "sha256": copied_sha,
            "size": copied_stat.st_size,
            "mode": stat.S_IMODE(copied_stat.st_mode),
        }

    # Preserve pre-existing empty project directories so scripts/tests writing into them work
    # out of the box in the working copy (matching file+symlink-only merge semantics afterward).
    for empty_rel in scan.empty_dirs:
        _check_cancelled(cancel_event)
        os.makedirs(fs_path(target / empty_rel), exist_ok=True)

    actual_digest = manifest_digest(actual_files)
    actual_scan = CopyScan(
        files=actual_files,
        skipped=scan.skipped,
        dependency_dirs=scan.dependency_dirs,
        total_bytes=actual_bytes,
        digest=actual_digest,
        empty_dirs=scan.empty_dirs,
    )

    _check_cancelled(cancel_event)
    linked: tuple[str, ...] = ()
    if link_dependencies and scan.dependency_dirs:
        # Ensure parent dirs exist for nested dependency directories (e.g. frontend/app/node_modules)
        # only when the parent directory existed in the project and has copied files (or create if project has it).
        for rel in scan.dependency_dirs:
            parent = (target / rel).parent
            if not os.path.lexists(fs_path(parent)):
                # Only link nested deps if their parent exists in the copied tree.
                if (project_dir / rel).parent.is_dir():
                    os.makedirs(fs_path(parent), exist_ok=True)
        linked = link_dependency_paths(project_dir, target, scan.dependency_dirs, limit=link_max)

    _atomic_write_json(
        meta_dir / _BASE_MANIFEST_FILE,
        {"digest": actual_digest, "files": actual_files, "skipped": list(scan.skipped)},
    )
    meta_payload: dict[str, Any] = {
        "version": 1,
        "kind": "copy",
        "id": target.name,
        "project_dir": os.path.abspath(str(project_dir)),
        "path": os.path.abspath(str(target)),
        "token": token,
        "start": actual_digest,
        "links": list(linked),
    }
    if identity:
        meta_payload["identity"] = identity
    elif _set_copy_xattr(target, token):
        meta_payload["xattr"] = True
    with contextlib.suppress(OSError):
        st = os.lstat(fs_path(target))
        if st.st_ino:
            meta_payload["stat"] = {"dev": st.st_dev, "ino": st.st_ino}
    _atomic_write_json(meta_dir / _META_FILE, meta_payload)
    return actual_digest, linked, actual_scan


def copy_has_changes(
    copy_path: Path,
    *,
    dependency_dirs: tuple[str, ...],
    max_file_bytes: int,
) -> bool:
    """Return whether a non-git working copy differs from its stored baseline."""
    if not copy_path.is_dir():
        return False
    meta = read_copy_meta(copy_path)
    base = read_base_manifest(copy_path)
    if meta is None or base is None:
        return True
    meta_dir = copy_meta_dir(copy_path)
    if _has_incomplete_rollback(meta_dir):
        return True
    if _has_unfinalized_landing_intent(meta_dir, copy_path):
        return True
    if unresolved_non_marker_conflicts(copy_path):
        return True
    links = active_links(copy_path, meta.get("links") or ())
    base_files = base.get("files") or {}
    try:
        now = scan_copy_directory(
            copy_path,
            dependency_dirs=dependency_dirs,
            max_file_bytes=max_file_bytes,
            active_dep_links=links,
            include_large=base_files.keys(),
            hash_files=True,
            discover_dependencies=False,
        )
    except OSError:
        # Unreadable entries inside the copy cannot be verified unchanged; treat as changed so
        # cleanup/reconcile never deletes a copy whose files could not be read.
        return True
    # Any skipped item inside the copy (oversized file, nested repo, special file) was created
    # there and was never carried over to the project, so it always counts as unlanded changes.
    return bool(now.skipped) or now.digest != str(base.get("digest") or "")


def _parents(rel: str) -> list[str]:
    parts = rel.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def has_link_ancestor(root: Path, rel: str) -> bool:
    """Return True if any ancestor directory of ``rel`` inside ``root`` is a symlink or directory junction."""
    for up in _parents(rel):
        candidate = root / up
        raw = fs_path(candidate)
        if os.path.islink(raw) or is_dir_link(candidate):
            return True
    return False


def verify_project_unchanged(
    project_dir: Path, expected_current: Mapping[str, Mapping[str, Any] | None]
) -> list[str]:
    """Return relative paths whose on-disk state in ``project_dir`` changed since merge calculation (or has a link ancestor)."""
    changed: list[str] = []
    for rel, expected in expected_current.items():
        if has_link_ancestor(project_dir, rel):
            changed.append(rel)
            continue
        target = fs_path(project_dir / rel)
        if expected is None:
            if os.path.lexists(target):
                changed.append(rel)
            continue
        if expected.get("kind") == "replaced_dir":
            if not os.path.isdir(target) or is_dir_link(project_dir / rel):
                changed.append(rel)
                continue
            allowed = set(expected.get("children") or ())
            try:
                def _raise_dir_err(err: OSError) -> None:
                    raise err

                root_fs = fs_path(project_dir)
                dir_drifted = False
                for cur_dir, subdirs, subfiles in os.walk(
                    target, topdown=True, followlinks=False, onerror=_raise_dir_err
                ):
                    for dname in subdirs:
                        if is_dir_link(os.path.join(cur_dir, dname)):
                            dir_drifted = True
                            break
                    if dir_drifted:
                        break
                    rel_cur = os.path.relpath(cur_dir, root_fs).replace(os.sep, "/")
                    for fname in subfiles:
                        child_rel = f"{rel_cur}/{fname}"
                        if child_rel not in allowed:
                            dir_drifted = True
                            break
                    if dir_drifted:
                        break
                if dir_drifted:
                    changed.append(rel)
            except OSError:
                changed.append(rel)
            continue
        if expected.get("kind") == "symlink":
            if not os.path.islink(target):
                changed.append(rel)
                continue
            try:
                if os.readlink(target) != expected.get("target"):
                    changed.append(rel)
            except OSError:
                changed.append(rel)
            continue
        if not os.path.lexists(target) or os.path.islink(target):
            changed.append(rel)
            continue
        try:
            st = os.lstat(target)
            if not stat.S_ISREG(st.st_mode) or st.st_size != int(expected.get("size", -1)):
                changed.append(rel)
                continue
            if _hash_file(target) != str(expected.get("sha256", "")):
                changed.append(rel)
            elif (
                sys.platform != "win32"
                and "mode" in expected
                and bool(st.st_mode & stat.S_IXUSR) != bool(int(expected["mode"]) & stat.S_IXUSR)
            ):
                changed.append(rel)
        except OSError:
            changed.append(rel)
    return changed


def _path_type_conflicts(paths: Iterable[str]) -> set[str]:
    """Return paths that clash because one path is a strict prefix (directory) of another (file)."""
    path_set = set(paths)
    clashed: set[str] = set()
    for rel in path_set:
        for up in _parents(rel):
            if up in path_set:
                clashed.add(rel)
                clashed.add(up)
    return clashed


def _read_entry_bytes(root: Path, entry: Mapping[str, Any] | None, rel: str, blobs_dir: Path | None = None) -> bytes | None:
    if entry is None:
        return None
    if entry.get("kind") == "symlink":
        return None
    if blobs_dir is not None:
        return _read_blob(blobs_dir, str(entry["sha256"]))
    with open(fs_path(root / rel), "rb") as handle:
        return handle.read()


def compute_copy_merge(
    project_dir: Path,
    copy_path: Path,
    *,
    dependency_dirs: tuple[str, ...],
    max_file_bytes: int,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Compute a 3-way merge of ``(base, current_project, copy_result)`` without touching ``project_dir``."""
    _check_cancelled(cancel_event)
    meta = read_copy_meta(copy_path)
    base = read_base_manifest(copy_path)
    if meta is None or base is None:
        return {"status": "failed", "detail": f"{copy_path} has no working-copy baseline metadata"}

    meta_dir = copy_meta_dir(copy_path)
    if _has_incomplete_rollback(meta_dir):
        return {
            "status": "failed",
            "detail": f"working copy {copy_path} has an incomplete rollback backup under {meta_dir / _PENDING_DIR}; recover or discard it before landing",
        }
    blobs_dir = meta_dir / _BLOBS_DIR
    base_files: dict[str, dict[str, Any]] = dict(base.get("files") or {})
    base_digest = str(base.get("digest") or "")
    meta_start = str(meta.get("start") or "")
    landing_intent = _read_landing_intent(meta_dir)
    if landing_intent is not None:
        intent_digest = str(landing_intent.get("digest") or "")
        if intent_digest and base_digest == intent_digest and base.get("source") == "landed":
            # Baseline publication already succeeded; allow meta.start self-heal below and clear intent.
            if meta_start == base_digest:
                clear_copy_landing_intent(copy_path)
        else:
            return {
                "status": "failed",
                "detail": (
                    f"working copy {copy_path} has an unfinalized landing under {meta_dir / _PENDING_DIR}; "
                    "recover or discard it before landing"
                ),
            }
    if not meta_start or meta_start != base_digest:
        if base_digest and base.get("source") == "landed":
            # Self-heal a crash between base_manifest.json and meta.json inside advance_copy_baseline.
            meta["start"] = base_digest
            try:
                _atomic_write_json(meta_dir / _META_FILE, meta)
            except OSError as exc:
                return {
                    "status": "failed",
                    "detail": f"working copy {copy_path} baseline metadata repair failed: {exc}",
                }
            if landing_intent is not None:
                clear_copy_landing_intent(copy_path)
        else:
            return {
                "status": "failed",
                "detail": (
                    f"working copy {copy_path} baseline metadata is inconsistent "
                    "(meta.start != base_manifest.digest); recover or discard it before landing"
                ),
            }
    links = active_links(copy_path, meta.get("links") or ())

    try:
        result_scan = scan_copy_directory(
            copy_path,
            dependency_dirs=dependency_dirs,
            max_file_bytes=max_file_bytes,
            active_dep_links=links,
            include_large=base_files.keys(),
            hash_files=True,
            discover_dependencies=False,
        )
        _check_cancelled(cancel_event)
        current_scan = scan_copy_directory(
            project_dir,
            dependency_dirs=dependency_dirs,
            max_file_bytes=max_file_bytes,
            include_large=base_files.keys(),
            hash_files=True,
        )
    except OSError as exc:
        return {"status": "failed", "detail": f"reading directory failed: {exc}"}
    _check_cancelled(cancel_event)

    all_paths = sorted(set(base_files) | set(current_scan.files) | set(result_scan.files))
    merged_entries: dict[str, dict[str, Any]] = {}
    merged_contents: dict[str, bytes] = {}
    conflicts: set[str] = set()
    conflict_versions: dict[str, dict[str, Any]] = {}
    changes: list[tuple[str, Literal["added", "modified", "deleted"], int | None, int | None]] = []

    blocked_current = {name.rstrip("/") for name in current_scan.skipped} | set(current_scan.dependency_dirs)
    skipped_result = {name.rstrip("/") for name in result_scan.skipped}
    copy_skipped_untouched: set[str] = set()

    def _collides_with_blocked(rel_path: str) -> bool:
        if not blocked_current:
            return False
        if rel_path in blocked_current:
            return True
        if any(up in blocked_current for up in _parents(rel_path)):
            return True
        prefix = rel_path + "/"
        return any(item.startswith(prefix) for item in blocked_current)

    def _is_skipped_in_copy(rel_path: str) -> bool:
        if not skipped_result:
            return False
        return rel_path in skipped_result or any(up in skipped_result for up in _parents(rel_path))

    for rel in all_paths:
        _check_cancelled(cancel_event)
        b_ent = base_files.get(rel)
        c_ent = current_scan.files.get(rel)
        w_ent = result_scan.files.get(rel)

        # Fast-path equality using manifest entries (kind + sha256/target + executable bit).
        def _same_entry(left: Mapping[str, Any] | None, right: Mapping[str, Any] | None) -> bool:
            if left is None or right is None:
                return left is right
            if left.get("kind") != right.get("kind"):
                return False
            if left.get("kind") == "symlink":
                return left.get("target") == right.get("target")
            if left.get("sha256") != right.get("sha256"):
                return False
            if sys.platform != "win32":
                return bool(int(left.get("mode", 0)) & stat.S_IXUSR) == bool(int(right.get("mode", 0)) & stat.S_IXUSR)
            return True

        if w_ent is None and _is_skipped_in_copy(rel):
            # If the copy replaced a tracked directory with a junction/link while the project
            # concurrently modified a file beneath it, report a conflict (matching POSIX symlink
            # behavior) instead of silently hiding the clash as unchanged.
            if not (b_ent is not None and not _same_entry(c_ent, b_ent) and has_link_ancestor(copy_path, rel)):
                # The working copy skipped this path (e.g. a nested Git repo, junction, or special file)
                # rather than deleting it: leave the project's entry untouched.
                copy_skipped_untouched.add(rel)
                if c_ent is not None:
                    merged_entries[rel] = dict(c_ent)
                continue

        if _same_entry(w_ent, b_ent):
            if c_ent is not None:
                merged_entries[rel] = dict(c_ent)
            continue

        if _collides_with_blocked(rel) or has_link_ancestor(project_dir, rel):
            # Project holds a skipped file (oversized, special file, nested repo, dependency dir)
            # or a link/junction ancestor at or overlapping this path: never overwrite or traverse it.
            conflicts.add(rel)
            if w_ent is not None:
                merged_entries[rel] = dict(w_ent)
            conflict_versions[rel] = {
                "project": dict(c_ent) if c_ent is not None else None,
                "worktree": dict(w_ent) if w_ent is not None else None,
                "project_skipped": True,
            }
            continue

        if _same_entry(c_ent, b_ent):
            if w_ent is None:
                # Clean deletion.
                if c_ent is not None:
                    old_b = _read_entry_bytes(project_dir, c_ent, rel)
                    added, deleted = line_diff_counts(old_b, b"") if c_ent.get("kind") != "symlink" else (None, None)
                    changes.append((rel, "deleted", added, deleted))
            else:
                merged_entry = dict(w_ent)
                if (
                    sys.platform != "win32"
                    and w_ent.get("kind") == "file"
                    and c_ent is not None
                    and c_ent.get("kind") == "file"
                    and "mode" in c_ent
                ):
                    merged_entry["mode"] = _merged_file_mode(
                        int(c_ent["mode"]), int(w_ent.get("mode", 0o644))
                    )
                merged_entries[rel] = merged_entry
                if w_ent.get("kind") != "symlink":
                    new_b = _read_entry_bytes(copy_path, w_ent, rel)
                    assert new_b is not None
                    merged_contents[rel] = new_b
                    old_b = _read_entry_bytes(project_dir, c_ent, rel) if c_ent is not None else b""
                    added, deleted = line_diff_counts(old_b, new_b)
                else:
                    added, deleted = None, None
                status: Literal["added", "modified", "deleted"] = "added" if c_ent is None else "modified"
                changes.append((rel, status, added, deleted))
            continue

        if _same_entry(c_ent, w_ent):
            if c_ent is not None:
                merged_entries[rel] = dict(c_ent)
            continue

        # Divergent changes on both sides.
        if (
            (b_ent is not None and b_ent.get("kind") == "symlink")
            or (c_ent is not None and c_ent.get("kind") == "symlink")
            or (w_ent is not None and w_ent.get("kind") == "symlink")
        ):
            conflicts.add(rel)
            # Keep the worktree's version in place (if present) and preserve both sides in conflict metadata.
            chosen = w_ent if w_ent is not None else c_ent
            if chosen is not None:
                merged_entries[rel] = dict(chosen)
            conflict_versions[rel] = {
                "project": dict(c_ent) if c_ent is not None else None,
                "worktree": dict(w_ent) if w_ent is not None else None,
            }
            continue

        if c_ent is None or w_ent is None:
            # Modify/delete clash (including POSIX executable-bit-only edits vs deletion):
            # handle on full manifest entries before byte-level merge3_bytes.
            conflicts.add(rel)
            chosen = w_ent if w_ent is not None else c_ent
            if chosen is not None:
                merged_entries[rel] = dict(chosen)
                chosen_bytes = _read_entry_bytes(copy_path if w_ent is not None else project_dir, chosen, rel)
                if chosen_bytes is not None:
                    merged_contents[rel] = chosen_bytes
            conflict_versions[rel] = {
                "project": dict(c_ent) if c_ent is not None else None,
                "worktree": dict(w_ent) if w_ent is not None else None,
            }
            continue

        b_bytes = _read_entry_bytes(project_dir, b_ent, rel, blobs_dir=blobs_dir) if b_ent is not None else None
        c_bytes = _read_entry_bytes(project_dir, c_ent, rel) if c_ent is not None else None
        w_bytes = _read_entry_bytes(copy_path, w_ent, rel) if w_ent is not None else None
        merged_b, clashed = merge3_bytes(b_bytes, c_bytes, w_bytes)
        if clashed:
            conflicts.add(rel)
            if (
                c_bytes is None
                or w_bytes is None
                or (b_bytes is not None and is_binary_bytes(b_bytes))
                or is_binary_bytes(c_bytes)
                or is_binary_bytes(w_bytes)
                or merged_b == w_bytes
            ):
                conflict_versions[rel] = {
                    "project": dict(c_ent) if c_ent is not None else None,
                    "worktree": dict(w_ent) if w_ent is not None else None,
                }
        if merged_b is not None:
            sha = hashlib.sha256(merged_b).hexdigest()
            if sys.platform != "win32" and b_ent is not None and c_ent is not None and w_ent is not None:
                b_exec = bool(int(b_ent.get("mode", 0)) & stat.S_IXUSR)
                c_exec = bool(int(c_ent.get("mode", 0)) & stat.S_IXUSR)
                w_exec = bool(int(w_ent.get("mode", 0)) & stat.S_IXUSR)
                chosen_mode = int(c_ent.get("mode", 0o644)) if (w_exec == b_exec and c_exec != b_exec) else int(w_ent.get("mode", 0o644))
                mode = (
                    _merged_file_mode(int(c_ent["mode"]), chosen_mode)
                    if c_ent.get("kind") == "file" and "mode" in c_ent
                    else chosen_mode
                )
            elif sys.platform != "win32" and c_ent is not None and c_ent.get("kind") == "file" and "mode" in c_ent:
                chosen_mode = int((w_ent or c_ent or b_ent or {}).get("mode", 0o644))
                mode = _merged_file_mode(int(c_ent["mode"]), chosen_mode)
            else:
                mode = int((w_ent or c_ent or b_ent or {}).get("mode", 0o644))
            merged_entries[rel] = {"kind": "file", "sha256": sha, "size": len(merged_b), "mode": mode}
            merged_contents[rel] = merged_b
            if not clashed:
                old_b = c_bytes if c_bytes is not None else b""
                added, deleted = line_diff_counts(old_b, merged_b)
                changes.append((rel, "added" if c_ent is None else "modified", added, deleted))

    # File vs directory clashes across paths: record full directory state on both sides in
    # conflict_versions and merged_entries so conflict preparation preserves unmodified sibling
    # files (e.g. `d/b.txt` when project only edited `d/a.txt` and copy replaced `d/` with file `d`)
    # and requires explicit resolution before landing.
    type_clashes = _path_type_conflicts(merged_entries.keys())
    if type_clashes:
        clash_roots = type_clashes & {up for path in type_clashes for up in _parents(path)}
        expanded_clashes = set(type_clashes)
        if clash_roots:
            for desc_rel in sorted({*current_scan.files, *result_scan.files}):
                _check_cancelled(cancel_event)
                if not any(up in clash_roots for up in _parents(desc_rel)):
                    continue
                expanded_clashes.add(desc_rel)
                if desc_rel not in merged_entries:
                    w_ent = result_scan.files.get(desc_rel)
                    c_ent = current_scan.files.get(desc_rel)
                    chosen_desc = w_ent if w_ent is not None else c_ent
                    if chosen_desc is not None:
                        merged_entries[desc_rel] = dict(chosen_desc)
        conflicts.update(expanded_clashes)
        for rel in sorted(expanded_clashes):
            c_ent = current_scan.files.get(rel)
            w_ent = result_scan.files.get(rel)
            conflict_versions.setdefault(
                rel,
                {
                    "project": dict(c_ent) if c_ent is not None else None,
                    "worktree": dict(w_ent) if w_ent is not None else None,
                },
            )

    new_skipped = tuple(sorted(result_scan.skipped))

    if conflicts:
        _check_cancelled(cancel_event)
        pending_root = meta_dir / _PENDING_DIR
        # Prune stale pending snapshots from earlier conflict attempts so repeated landing
        # retries never accumulate unbounded copies of project blobs on disk.
        if pending_root.is_dir():
            for old_entry in list(pending_root.iterdir()):
                if (
                    not old_entry.name.startswith(("prep-bak-", "resolve-bak-"))
                    and old_entry.name != _LANDING_INTENT_FILE
                ):
                    with contextlib.suppress(OSError):
                        remove_tree_safe(old_entry)

        merge_id = uuid.uuid4().hex
        pending_dir = pending_root / merge_id
        pending_blobs = pending_dir / _BLOBS_DIR
        pending_blobs.mkdir(parents=True, exist_ok=True)
        try:
            def _store_if_new(src: Path, sha: str) -> None:
                _check_cancelled(cancel_event)
                if os.path.isfile(fs_path(blobs_dir / sha)):
                    return
                _store_blob_file(src, sha, pending_blobs)

            def _store_bytes_if_new(data: bytes) -> str:
                _check_cancelled(cancel_event)
                sha = hashlib.sha256(data).hexdigest()
                if os.path.isfile(fs_path(blobs_dir / sha)):
                    return sha
                return _store_blob_bytes(data, pending_blobs)

            # Store only current project blobs not already present in the baseline blob store.
            for rel, entry in current_scan.files.items():
                if entry.get("kind") == "file":
                    _store_if_new(project_dir / rel, str(entry["sha256"]))
            # Also store worktree blobs for conflicted entries so both sides survive prepare_conflicts.
            for rel, versions in conflict_versions.items():
                wt_entry = versions.get("worktree")
                if isinstance(wt_entry, dict) and wt_entry.get("kind") == "file":
                    src = copy_path / rel
                    if os.path.isfile(fs_path(src)):
                        _store_if_new(src, str(wt_entry["sha256"]))
            # Store merged file contents (with conflict markers where applicable).
            merged_manifest_entries: dict[str, dict[str, Any]] = {}
            for rel, entry in merged_entries.items():
                _check_cancelled(cancel_event)
                if rel in copy_skipped_untouched:
                    # Never ask prepare_copy_conflicts_sync to overwrite a path skipped in the copy.
                    continue
                if rel in merged_contents:
                    sha = _store_bytes_if_new(merged_contents[rel])
                    merged_manifest_entries[rel] = {**entry, "sha256": sha, "size": len(merged_contents[rel])}
                elif entry.get("kind") == "file":
                    sha = str(entry["sha256"])
                    if not os.path.isfile(fs_path(blobs_dir / sha)):
                        src = (
                            copy_path / rel
                            if rel in result_scan.files and result_scan.files[rel].get("sha256") == sha
                            else project_dir / rel
                        )
                        if os.path.isfile(fs_path(src)):
                            _store_blob_file(src, sha, pending_blobs)
                    merged_manifest_entries[rel] = dict(entry)
                else:
                    merged_manifest_entries[rel] = dict(entry)
            _check_cancelled(cancel_event)
            preserved_base_for_skipped = {
                rel: dict(base_files[rel]) for rel in copy_skipped_untouched if rel in base_files
            }
            if copy_skipped_untouched:
                # Never record project-only paths hidden by a skipped subtree in the copy (e.g. sub/.git)
                # as part of the conflict baseline: they are not written into the copy, so recording them
                # would cause a later merge after un-skipping to treat them as deletions.
                pending_current_files = {
                    rel: entry for rel, entry in current_scan.files.items() if rel not in copy_skipped_untouched
                }
                pending_current_files.update(preserved_base_for_skipped)
                pending_current_digest = manifest_digest(pending_current_files)
            else:
                pending_current_files = current_scan.files
                pending_current_digest = current_scan.digest
            _atomic_write_json(
                pending_dir / "pending.json",
                {
                    "base": base_digest,
                    "current": pending_current_digest,
                    "current_files": pending_current_files,
                    "current_skipped": list(current_scan.skipped),
                    "result": result_scan.digest,
                    "result_files": result_scan.files,
                    "merged_files": merged_manifest_entries,
                    "conflicts": sorted(conflicts),
                    "conflict_versions": conflict_versions,
                },
            )
        except OSError as exc:
            with contextlib.suppress(OSError):
                remove_tree_safe(pending_dir)
            return {"status": "failed", "detail": f"files changed while recording conflict snapshot: {exc}; merge again"}
        except BaseException:
            with contextlib.suppress(OSError):
                remove_tree_safe(pending_dir)
            raise
        return {
            "status": "conflict",
            "conflicts": tuple(sorted(conflicts)),
            "skipped": new_skipped,
            "base": base_digest,
            "current": pending_current_digest,
            "result": result_scan.digest,
            "result_tree": result_scan.digest,
            "merged_tree": merge_id,
        }

    deleted_paths = {rel for rel, kind, _a, _d in changes if kind == "deleted"}
    replaced_dirs = {up for rel in deleted_paths for up in _parents(rel)}
    skipped_and_dep_paths = {p.rstrip("/") for p in current_scan.skipped} | set(current_scan.dependency_dirs)
    protected_dir_ancestors = skipped_and_dep_paths | {
        up for p in skipped_and_dep_paths for up in _parents(p)
    }
    file_parents = {up for p in current_scan.files for up in _parents(p)}
    empty_dir_set = set(current_scan.empty_dirs)
    empty_dir_ancestors = {
        up for ed in empty_dir_set for up in _parents(ed)
    } - file_parents - protected_dir_ancestors
    replaceable_dirs = (replaced_dirs | empty_dir_set | empty_dir_ancestors) - protected_dir_ancestors
    remaining_parents = {up for rel in merged_entries for up in _parents(rel)}
    replaced_dir_children: dict[str, list[str]] = {}
    if replaced_dirs:
        for path in current_scan.files:
            _check_cancelled(cancel_event)
            for up in _parents(path):
                if up in replaced_dirs:
                    replaced_dir_children.setdefault(up, []).append(path)
    expected_current: dict[str, Any] = {}
    for rel, kind, _a, _d in changes:
        _check_cancelled(cancel_event)
        cur = current_scan.files.get(rel)
        if cur is None and kind == "added" and rel in replaceable_dirs and rel not in remaining_parents:
            children = sorted(replaced_dir_children.get(rel, ())) if rel in replaced_dirs else []
            expected_current[rel] = {
                "kind": "replaced_dir",
                "children": children,
            }
        else:
            expected_current[rel] = cur
    preserved_base_for_skipped = {
        rel: dict(base_files[rel]) for rel in copy_skipped_untouched if rel in base_files
    }
    if preserved_base_for_skipped:
        # Retain baseline entries (and their blobs) for paths temporarily skipped in the copy
        # so re-including them later does not resurrect files the user deleted in project_dir.
        next_baseline_files = {**result_scan.files, **preserved_base_for_skipped}
        baseline_scan = CopyScan(
            files=next_baseline_files,
            skipped=result_scan.skipped,
            dependency_dirs=result_scan.dependency_dirs,
            total_bytes=result_scan.total_bytes,
            digest=manifest_digest(next_baseline_files),
        )
    else:
        baseline_scan = result_scan
    return {
        "status": "ready" if changes else "unchanged",
        "changes": tuple(changes),
        "merged_entries": merged_entries,
        "merged_contents": merged_contents,
        "expected_current": expected_current,
        "skipped": new_skipped,
        "base": base_digest,
        "current": current_scan.digest,
        "result": result_scan.digest,
        "result_tree": result_scan.digest,
        "merged_tree": manifest_digest(merged_entries),
        "result_scan": baseline_scan,
    }


def _collect_empty_subdirs(dir_path: Path) -> list[str]:
    """Return sorted relative POSIX paths of real subdirectories beneath ``dir_path`` (skipping directory links)."""
    root_fs = fs_path(dir_path)
    if is_dir_link(dir_path):
        return []
    found: list[str] = []

    def _raise_err(err: OSError) -> None:
        raise err

    for cur_dir, subdirs, _subfiles in os.walk(root_fs, topdown=True, followlinks=False, onerror=_raise_err):
        for dname in list(subdirs):
            full = os.path.join(cur_dir, dname)
            if is_dir_link(full):
                subdirs.remove(dname)
                continue
            rel = os.path.relpath(full, root_fs).replace(os.sep, "/")
            if rel and rel != ".":
                found.append(rel)
    found.sort()
    return found


def _rmdir_empty_tree(
    dir_path: Path,
    *,
    on_before_remove: Callable[[], None] | None = None,
    on_removed: Callable[[str], None] | None = None,
) -> None:
    """Remove ``dir_path`` and any nested empty subdirectories using only ``os.rmdir``.

    Refuses to remove anything if any file, symlink, or directory link exists under ``dir_path``.
    Calls ``on_before_remove()`` immediately before the first ``os.rmdir`` and ``on_removed(sub_rel)``
    after each directory is removed so callers can record exact ownership for partial-failure rollback.
    """
    root_fs = fs_path(dir_path)
    if is_dir_link(dir_path):
        raise OSError(f"refusing to remove directory link {dir_path}")
    dirs_bottom_up: list[str] = []

    def _raise_err(err: OSError) -> None:
        raise err

    for cur_dir, subdirs, subfiles in os.walk(root_fs, topdown=True, followlinks=False, onerror=_raise_err):
        if subfiles:
            raise OSError(f"cannot replace non-empty directory {dir_path}")
        for dname in subdirs:
            if is_dir_link(os.path.join(cur_dir, dname)):
                raise OSError(f"cannot replace directory containing link {dir_path}")
        dirs_bottom_up.append(cur_dir)
    if dirs_bottom_up and on_before_remove is not None:
        on_before_remove()
    for cur_dir in reversed(dirs_bottom_up):
        os.rmdir(cur_dir)
        if on_removed is not None:
            rel_sub = "" if cur_dir == root_fs else os.path.relpath(cur_dir, root_fs).replace(os.sep, "/")
            on_removed(rel_sub)


def apply_copy_changes(
    project_dir: Path,
    changes: Iterable[tuple[str, Literal["added", "modified", "deleted"], int | None, int | None]],
    merged_entries: Mapping[str, Mapping[str, Any]],
    merged_contents: Mapping[str, bytes],
    *,
    expected_current: Mapping[str, Mapping[str, Any] | None] | None = None,
    mutated_paths: list[str] | None = None,
    completed_paths: list[str] | None = None,
    applied_modes: dict[str, int] | None = None,
    lingering_temps: list[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Write merged file changes into ``project_dir``, re-checking each target against ``expected_current`` first."""
    deletes = [rel for rel, kind, _a, _d in changes if kind == "deleted"]
    writes = [(rel, kind) for rel, kind, _a, _d in changes if kind != "deleted"]
    touched: list[str] = mutated_paths if mutated_paths is not None else []
    done: list[str] | None = completed_paths
    pruned_dirs: set[str] = set()

    def _assert_not_drifted(rel: str) -> None:
        if expected_current is not None and rel in expected_current:
            expected_entry = expected_current[rel]
            if (
                isinstance(expected_entry, Mapping)
                and expected_entry.get("kind") == "replaced_dir"
                and rel in pruned_dirs
            ):
                # This landing already pruned ``rel`` during the delete phase above; verify
                # nothing external materialized at ``rel`` in the meantime.
                expected_entry = None
            drifted = verify_project_unchanged(project_dir, {rel: expected_entry})
            if drifted:
                raise CopyProjectDrifted(drifted, touched)

    for rel in deletes:
        _check_cancelled(cancel_event)
        if has_link_ancestor(project_dir, rel):
            raise OSError(f"refusing to delete through directory link: {rel}")
        _assert_not_drifted(rel)
        target = fs_path(project_dir / rel)
        if os.path.islink(target) or os.path.isfile(target):
            os.remove(target)
            touched.append(rel)
        # Prune newly emptied directories inside project_dir.
        parent = (project_dir / rel).parent
        while parent != project_dir and relative_posix(parent, project_dir):
            parent_rel = relative_posix(parent, project_dir)
            try:
                os.rmdir(fs_path(parent))
            except OSError:
                break
            if parent_rel:
                pruned_dirs.add(parent_rel)
            parent = parent.parent
        if done is not None:
            done.append(rel)

    for rel, _kind in writes:
        _check_cancelled(cancel_event)
        if has_link_ancestor(project_dir, rel):
            raise OSError(f"refusing to write through directory link: {rel}")
        _assert_not_drifted(rel)
        entry = merged_entries[rel]
        target_path = project_dir / rel
        target = fs_path(target_path)
        os.makedirs(fs_path(target_path.parent), exist_ok=True)
        if entry.get("kind") == "symlink":
            if os.path.lexists(target):
                if os.path.isdir(target) and not is_dir_link(target_path):
                    # Only remove empty directories; never wipe a non-empty user directory.
                    _rmdir_empty_tree(target_path, on_before_remove=lambda r=rel: touched.append(r))
                elif is_dir_link(target_path):
                    touched.append(rel)
                    remove_dir_link(target_path)
                else:
                    touched.append(rel)
                    os.remove(target)
                try:
                    os.symlink(str(entry["target"]), target)
                except FileExistsError as exc:
                    raise CopyProjectDrifted([rel], touched) from exc
            else:
                try:
                    os.symlink(str(entry["target"]), target)
                except FileExistsError as exc:
                    raise CopyProjectDrifted([rel], touched) from exc
                touched.append(rel)
            if done is not None:
                done.append(rel)
            continue
        existing_mode: int | None = None
        desired_mode: int | None = None
        if sys.platform != "win32" and os.path.isfile(target) and not os.path.islink(target):
            with contextlib.suppress(OSError):
                existing_mode = stat.S_IMODE(os.lstat(target).st_mode)
        data = merged_contents[rel]
        # Stage in a short owner-only temp file (avoiding >255-byte component names and wider
        # permissions), apply desired mode before publishing, re-verify the target did not drift
        # (including full POSIX mode) while writing, then atomically replace so newer user saves
        # and hard links stay safe.
        tmp_fd, tmp_fs = tempfile.mkstemp(prefix=".nekopower-", suffix=".tmp", dir=fs_path(target_path.parent))
        try:
            handle = os.fdopen(tmp_fd, "wb")
            tmp_fd = -1
            with handle:
                handle.write(data)
            if sys.platform != "win32":
                if "mode" in entry:
                    desired_mode = _merged_file_mode(existing_mode, int(entry["mode"]))
                elif existing_mode is not None:
                    desired_mode = existing_mode
                else:
                    desired_mode = None
                if desired_mode is not None:
                    os.chmod(tmp_fs, desired_mode)
                    if applied_modes is not None:
                        applied_modes[rel] = desired_mode
            _check_cancelled(cancel_event)
            if has_link_ancestor(project_dir, rel):
                raise OSError(f"refusing to write through directory link: {rel}")
            _assert_not_drifted(rel)
            if sys.platform != "win32" and existing_mode is not None:
                try:
                    live_st = os.lstat(target)
                except OSError as exc:
                    raise CopyProjectDrifted([rel], touched) from exc
                if not stat.S_ISREG(live_st.st_mode) or stat.S_IMODE(live_st.st_mode) != existing_mode:
                    raise CopyProjectDrifted([rel], touched)
            replaced_nonfile = os.path.lexists(target) and (os.path.islink(target) or os.path.isdir(target))
            expected_absent = (
                expected_current is not None
                and rel in expected_current
                and (
                    expected_current[rel] is None
                    or (
                        isinstance(expected_current[rel], Mapping)
                        and expected_current[rel].get("kind") == "replaced_dir"
                    )
                )
            )
            if replaced_nonfile:
                if os.path.isdir(target) and not is_dir_link(target_path):
                    # Only remove empty directories; never wipe a non-empty user directory.
                    _rmdir_empty_tree(target_path, on_before_remove=lambda r=rel: touched.append(r))
                elif is_dir_link(target_path):
                    touched.append(rel)
                    remove_dir_link(target_path)
                else:
                    touched.append(rel)
                    os.remove(target)
                try:
                    _publish_temp_exclusively(tmp_fs, target, mode=desired_mode)
                except FileExistsError as exc:
                    raise CopyProjectDrifted([rel], touched) from exc
            elif expected_absent:
                def _mark_touched(r: str = rel) -> None:
                    if r not in touched:
                        touched.append(r)

                try:
                    _publish_temp_exclusively(
                        tmp_fs,
                        target,
                        mode=desired_mode,
                        on_created=_mark_touched,
                        on_published=_mark_touched,
                    )
                except FileExistsError as exc:
                    raise CopyProjectDrifted([rel], touched) from exc
            else:
                os.replace(tmp_fs, target)
                touched.append(rel)
        except BaseException:
            if tmp_fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(tmp_fd)
            with contextlib.suppress(OSError):
                if not _is_definitely_absent(tmp_fs):
                    os.unlink(tmp_fs)
            if lingering_temps is not None and not _is_definitely_absent(tmp_fs):
                lingering_temps.append(tmp_fs)
            raise
        if done is not None:
            done.append(rel)


def verify_copy_changes(
    project_dir: Path,
    changes: Iterable[tuple[str, Literal["added", "modified", "deleted"], int | None, int | None]],
    merged_entries: Mapping[str, Mapping[str, Any]],
    merged_contents: Mapping[str, bytes],
    *,
    applied_modes: Mapping[str, int] | None = None,
) -> bool:
    """Verify every changed file in ``project_dir`` reads back as merged."""
    for rel, kind, _a, _d in changes:
        target_path = project_dir / rel
        target = fs_path(target_path)
        if kind == "deleted":
            if os.path.islink(target) or os.path.isfile(target) or is_dir_link(target_path):
                return False
            continue
        entry = merged_entries[rel]
        if entry.get("kind") == "symlink":
            if not os.path.islink(target):
                return False
            try:
                actual_link = os.readlink(target)
            except OSError:
                return False
            if actual_link != entry["target"]:
                return False
            continue
        if not os.path.isfile(target) or os.path.islink(target):
            return False
        try:
            with open(target, "rb") as handle:
                actual = handle.read()
        except OSError:
            return False
        if actual != merged_contents[rel]:
            return False
        if sys.platform != "win32":
            expected_mode = (
                applied_modes[rel]
                if applied_modes is not None and rel in applied_modes
                else (int(entry["mode"]) if "mode" in entry else None)
            )
            if expected_mode is not None:
                try:
                    actual_mode = stat.S_IMODE(os.lstat(target).st_mode)
                except OSError:
                    return False
                if actual_mode != expected_mode:
                    return False
    return True


def stage_copy_landing(copy_path: Path, new_scan: CopyScan) -> None:
    """Persist blobs and a recoverable landing intent BEFORE mutating ``project_dir``."""
    meta = read_copy_meta(copy_path, strict=True)
    if meta is None:
        raise OSError(f"{copy_path} has no working-copy metadata")
    meta_dir = copy_meta_dir(copy_path)
    blobs_dir = meta_dir / _BLOBS_DIR
    blobs_dir.mkdir(parents=True, exist_ok=True)
    for rel, entry in new_scan.files.items():
        if entry.get("kind") == "file":
            sha = str(entry["sha256"])
            blob_path = blobs_dir / sha
            if os.path.isfile(fs_path(blob_path)):
                continue
            src = copy_path / rel
            src_fs = fs_path(src)
            if not os.path.isfile(src_fs) or os.path.islink(src_fs):
                raise ValueError(f"working copy file vanished before landing ({rel}); merge again")
            if _hash_file(src_fs) != sha:
                raise ValueError(f"working copy file changed before landing ({rel}); merge again")
            _store_blob_file(src, sha, blobs_dir)
    prev_base = read_base_manifest(copy_path)
    prev_skipped = list(prev_base.get("skipped") or ()) if prev_base is not None else []
    _atomic_write_json(
        meta_dir / _PENDING_DIR / _LANDING_INTENT_FILE,
        {
            "status": "applying",
            "digest": new_scan.digest,
            "files": new_scan.files,
            "skipped": prev_skipped,
            "source": "landed",
        },
    )


def clear_copy_landing_intent(copy_path: Path) -> None:
    """Remove the pending landing intent marker after a clean rollback or finalized baseline."""
    intent_file = copy_meta_dir(copy_path) / _PENDING_DIR / _LANDING_INTENT_FILE
    with contextlib.suppress(OSError):
        if os.path.lexists(fs_path(intent_file)):
            os.unlink(fs_path(intent_file))


def advance_copy_baseline(copy_path: Path, new_scan: CopyScan) -> None:
    """Update a non-git copy's stored baseline to ``new_scan`` and prune unreferenced blobs."""
    meta = read_copy_meta(copy_path)
    if meta is None:
        return
    meta_dir = copy_meta_dir(copy_path)
    blobs_dir = meta_dir / _BLOBS_DIR
    blobs_dir.mkdir(parents=True, exist_ok=True)
    keep: set[str] = set()
    for rel, entry in new_scan.files.items():
        if entry.get("kind") == "file":
            sha = str(entry["sha256"])
            keep.add(sha)
            if os.path.isfile(fs_path(blobs_dir / sha)):
                continue
            src = copy_path / rel
            src_fs = fs_path(src)
            if not os.path.isfile(src_fs) or os.path.islink(src_fs):
                raise ValueError(f"working copy file vanished before baseline advance ({rel}); merge again")
            if _hash_file(src_fs) != sha:
                raise ValueError(f"working copy file changed before baseline advance ({rel}); merge again")
            _store_blob_file(src, sha, blobs_dir)
    prev_base_file = meta_dir / _BASE_MANIFEST_FILE
    prev_base = read_base_manifest(copy_path)
    prev_skipped = list(prev_base.get("skipped") or ()) if prev_base is not None else []
    # Keep the new landed baseline on disk even if updating meta.json fails afterwards:
    # project_dir has already been committed, so restoring the old baseline would silently replay
    # completed edits if the user undoes them. compute_copy_merge self-heals meta["start"] from
    # a base_manifest marked source="landed".
    _atomic_write_json(
        prev_base_file,
        {"digest": new_scan.digest, "files": new_scan.files, "skipped": prev_skipped, "source": "landed"},
    )
    meta["start"] = new_scan.digest
    _atomic_write_json(meta_dir / _META_FILE, meta)
    clear_copy_landing_intent(copy_path)
    _gc_blobs(blobs_dir, keep)
    pending_root = meta_dir / _PENDING_DIR
    if pending_root.is_dir():
        for pending_entry in list(pending_root.iterdir()):
            if pending_entry.name.startswith(("prep-bak-", "resolve-bak-")):
                continue
            with contextlib.suppress(OSError):
                remove_tree_safe(pending_entry)
        with contextlib.suppress(OSError):
            os.rmdir(fs_path(pending_root))
    if not _has_incomplete_rollback(meta_dir):
        conflicts_root = meta_dir / _CONFLICTS_DIR
        if conflicts_root.is_dir():
            remove_tree_safe(conflicts_root)


def prepare_copy_conflicts_sync(
    copy_path: Path,
    *,
    expected_base: str,
    expected_result: str,
    merge_id: str,
    dependency_dirs: tuple[str, ...],
    max_file_bytes: int,
    cancel_event: threading.Event | None = None,
) -> tuple[str, list[str]]:
    """Write conflict-marked files into ``copy_path`` and advance its baseline to the project snapshot.

    Returns ``(new_start_digest, conflicts)``. Raises ``ValueError`` if stale or unsafe.
    """
    _check_cancelled(cancel_event)
    meta = read_copy_meta(copy_path)
    base = read_base_manifest(copy_path)
    if meta is None or base is None:
        raise ValueError(f"{copy_path} has no working-copy baseline metadata")
    meta_dir = copy_meta_dir(copy_path)
    if _has_incomplete_rollback(meta_dir):
        raise ValueError(
            f"working copy {copy_path} has an incomplete rollback backup under {meta_dir / _PENDING_DIR}; recover or discard it"
        )
    if _has_unfinalized_landing_intent(meta_dir, copy_path):
        raise ValueError(
            f"working copy {copy_path} has an unfinalized landing under {meta_dir / _PENDING_DIR}; recover or discard it"
        )
    base_digest = str(base.get("digest") or "")
    if str(meta.get("start") or "") != expected_base or base_digest != expected_base:
        raise ValueError("the worktree landed or was prepared since this merge was tried; merge again")
    pending_dir = meta_dir / _PENDING_DIR / merge_id
    pending_file = pending_dir / "pending.json"
    try:
        pending = json.loads(pending_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("the conflict snapshot is no longer available; merge again") from exc
    if str(pending.get("base") or "") != expected_base or str(pending.get("result") or "") != expected_result:
        raise ValueError("the conflict snapshot does not match this merge; merge again")

    links = active_links(copy_path, meta.get("links") or ())
    base_files = base.get("files") or {}
    try:
        now = scan_copy_directory(
            copy_path,
            dependency_dirs=dependency_dirs,
            max_file_bytes=max_file_bytes,
            active_dep_links=links,
            include_large=base_files.keys(),
            hash_files=True,
            discover_dependencies=False,
        )
    except OSError as exc:
        raise ValueError(f"reading the working copy failed: {exc}") from exc
    if now.digest != expected_result:
        raise ValueError("the worktree changed after the merge was tried; merge again")

    pending_blobs = pending_dir / _BLOBS_DIR
    merged_files: dict[str, dict[str, Any]] = pending["merged_files"]
    held = set(now.files)
    to_delete = sorted(held - set(merged_files))
    merged_keys = set(merged_files)
    merged_parents = {up for other in merged_keys for up in _parents(other)}
    def _entry_matches_live(live: Mapping[str, Any] | None, target_entry: Mapping[str, Any]) -> bool:
        if not isinstance(live, Mapping):
            return False
        kind = target_entry.get("kind")
        if live.get("kind") != kind:
            return False
        if kind == "symlink":
            return live.get("target") == target_entry.get("target")
        if kind == "file":
            if live.get("sha256") != target_entry.get("sha256"):
                return False
            if sys.platform != "win32" and "mode" in target_entry:
                return live.get("mode") == stat.S_IMODE(int(target_entry["mode"]))
            return True
        return False

    to_write = [
        (rel, entry)
        for rel, entry in sorted(merged_files.items())
        if rel not in merged_parents and not _entry_matches_live(now.files.get(rel), entry)
    ]
    skipped_set = {name.rstrip("/") for name in now.skipped}
    # If the copy holds a regular file or symlink at a path that must become a directory for merged
    # descendants (e.g. copy replaced dir `d/` with file `d` while project edited `d/a`), relocate the
    # colliding file to a sibling conflict path so both sides survive and `d/a` can be written cleanly.
    colliding_relocations: list[tuple[str, str]] = []
    sidecar_writes: list[tuple[str, str, dict[str, Any] | None, str]] = []
    conflict_copy_by_rel: dict[str, str] = {}
    structural_roots: set[str] = set()
    reserved_paths = set(merged_keys) | merged_parents | held

    def _component_fits(name: str, limit: int = 255) -> bool:
        if len(name.encode("utf-8", errors="surrogateescape")) > limit:
            return False
        if sys.platform == "win32":
            return len(name.encode("utf-16-le", errors="surrogatepass")) // 2 <= limit
        return True

    def _bounded_sidecar_leaf(leaf: str, tag: str) -> str:
        direct = f"{leaf}{tag}"
        if _component_fits(direct):
            return direct
        digest = hashlib.sha256(leaf.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]
        tail = f".{digest}{tag}"
        if not _component_fits(tail):
            return tail[-255:]
        prefix = leaf
        while prefix and not _component_fits(f"{prefix}{tail}"):
            prefix = prefix[:-1]
        if sys.platform == "win32":
            prefix = prefix.rstrip(" .")
        return f"{prefix}{tail}" if prefix else tail.lstrip(".")

    def _allocate_conflict_sidecar(base_rel: str) -> str:
        # Reject directory-linked or skipped ancestors upfront so suffix increments never loop forever.
        if has_link_ancestor(copy_path, base_rel):
            raise ValueError(
                f"preparing conflicts would traverse a directory link while writing conflict sidecar: {base_rel}"
            )
        if any(up in skipped_set for up in _parents(base_rel)):
            raise ValueError(
                f"preparing conflicts would write a conflict sidecar inside a skipped directory: {base_rel}"
            )
        if "/" in base_rel:
            parent_dir, leaf = base_rel.rsplit("/", 1)
            parent_prefix = parent_dir + "/"
        else:
            parent_prefix, leaf = "", base_rel
        candidate = parent_prefix + _bounded_sidecar_leaf(leaf, ".nekopower-conflict")
        suffix = 2
        while (
            candidate in reserved_paths
            or candidate in skipped_set
            or os.path.lexists(fs_path(copy_path / candidate))
        ):
            candidate = parent_prefix + _bounded_sidecar_leaf(leaf, f".nekopower-conflict.{suffix}")
            suffix += 1
        reserved_paths.add(candidate)
        return candidate

    to_delete_set = set(to_delete)
    for parent_rel in sorted(merged_parents):
        if parent_rel in to_delete_set:
            continue
        parent_fs = fs_path(copy_path / parent_rel)
        if os.path.isfile(parent_fs) or os.path.islink(parent_fs):
            candidate = _allocate_conflict_sidecar(parent_rel)
            colliding_relocations.append((parent_rel, candidate))
            conflict_copy_by_rel[parent_rel] = candidate
            structural_roots.add(parent_rel)

    # Also save project's colliding file/symlink to a sibling conflict path when the copy holds a
    # directory at `parent_rel` (so `parent_rel` was omitted from `to_write`).
    for parent_rel in sorted(merged_keys & merged_parents):
        if parent_rel in conflict_copy_by_rel:
            continue
        candidate = _allocate_conflict_sidecar(parent_rel)
        sidecar_writes.append((parent_rel, candidate, merged_files[parent_rel], ""))
        conflict_copy_by_rel[parent_rel] = candidate
        structural_roots.add(parent_rel)

    # Write competing-side or deletion-note `.nekopower-conflict` sidecars for non-text conflicts so
    # both users and resolving task agents can keep the copy's unchanged binary/symlink explicitly by
    # deleting the sidecar (or take the competing side by replacing the file with it).
    conflict_versions = pending.get("conflict_versions") or {}
    for rel in sorted(conflict_versions):
        if rel in conflict_copy_by_rel or any(up in structural_roots for up in _parents(rel)):
            continue
        side_map = conflict_versions.get(rel)
        if not isinstance(side_map, dict):
            continue
        proj_entry = side_map.get("project") if isinstance(side_map.get("project"), dict) else None
        wt_entry = side_map.get("worktree") if isinstance(side_map.get("worktree"), dict) else None
        if wt_entry is not None and proj_entry is not None:
            candidate = _allocate_conflict_sidecar(rel)
            sidecar_writes.append((rel, candidate, proj_entry, ""))
            conflict_copy_by_rel[rel] = candidate
        elif wt_entry is not None and proj_entry is None:
            candidate = _allocate_conflict_sidecar(rel)
            note = (
                f"nekopower conflict: {rel} was deleted in the project while modified in this working copy. "
                f"Keep {rel} and remove this file to accept the working copy version, or delete both to accept deletion.\n"
            )
            sidecar_writes.append((rel, candidate, None, note))
            conflict_copy_by_rel[rel] = candidate
        elif wt_entry is None and proj_entry is not None:
            candidate = _allocate_conflict_sidecar(rel)
            note = (
                f"nekopower conflict: {rel} was deleted in this working copy while modified in the project. "
                f"Keep {rel} and remove this file to accept the project version, or delete both to accept deletion.\n"
            )
            sidecar_writes.append((rel, candidate, None, note))
            conflict_copy_by_rel[rel] = candidate

    touched_set = sorted(
        set(to_delete)
        | {rel for rel, _e in to_write}
        | {src for src, _dst in colliding_relocations}
        | {dst for _src, dst in colliding_relocations}
        | {dst for _rel, dst, _ent, _note in sidecar_writes}
    )
    for rel in touched_set:
        if has_link_ancestor(copy_path, rel):
            raise ValueError(f"preparing conflicts would traverse a directory link in the working copy: {rel}")
    # Check that writing new files will not clobber skipped files, directories holding skipped items,
    # or nested repos in the copy.
    skipped_ancestors = {up for sk in skipped_set for up in _parents(sk)}
    for rel in sorted(set(merged_files) - held):
        if rel in skipped_set or rel in skipped_ancestors or any(up in skipped_set for up in _parents(rel)):
            raise ValueError(f"preparing would overwrite skipped path in the working copy: {rel}")

    # Back up every copy path we are about to delete or overwrite plus the old metadata on disk,
    # and persist the transaction marker BEFORE the first mutation so even a crash or triple-fault
    # during rollback still blocks subsequent merges until recovered or discarded.
    old_base_bytes = (meta_dir / _BASE_MANIFEST_FILE).read_bytes()
    old_meta_bytes = (meta_dir / _META_FILE).read_bytes()
    unresolved_file = meta_dir / _CONFLICTS_DIR / _UNRESOLVED_CONFLICTS_FILE
    old_unresolved_bytes = unresolved_file.read_bytes() if unresolved_file.is_file() else None
    prep_backup_dir = meta_dir / _PENDING_DIR / f"prep-bak-{uuid.uuid4().hex}"
    prep_backup_dir.mkdir(parents=True, exist_ok=True)
    saved_entries: list[tuple[str, str, Any]] = []
    mutated_copy = False
    mutated_base = False
    mutated_meta = False
    mutated_unresolved = False
    rollback_failed = False
    prep_owned: dict[str, dict[str, Any]] = {}
    prep_created_dirs: set[str] = set()
    prep_removed_dirs: dict[str, list[str]] = {}
    prep_temps: list[str] = []
    preserved_paths: list[str] = []
    copy_protected_ancestors = (
        skipped_set
        | {up for p in skipped_set for up in _parents(p)}
        | set(links)
        | {up for p in links for up in _parents(p)}
    )
    copy_file_parents = {up for p in now.files for up in _parents(p)}
    copy_empty_dirs = set(now.empty_dirs)
    copy_empty_tree_roots = (
        copy_empty_dirs | {up for ed in copy_empty_dirs for up in _parents(ed)}
    ) - copy_file_parents - copy_protected_ancestors

    def _makedirs_tracked(parent_dir: Path) -> None:
        parent_rel = relative_posix(parent_dir, copy_path)
        if not parent_rel:
            return
        cur = parent_dir
        while cur != copy_path:
            cur_rel = relative_posix(cur, copy_path)
            if not cur_rel:
                break
            if _is_definitely_absent(fs_path(cur)):
                prep_created_dirs.add(cur_rel)
            else:
                break
            cur = cur.parent
        os.makedirs(fs_path(parent_dir), exist_ok=True)

    def _record_owned_file(rel: str, sha: str, mode: int | None) -> None:
        rec: dict[str, Any] = {"kind": "file", "sha256": sha}
        if sys.platform != "win32":
            rec["mode"] = stat.S_IMODE(mode) if mode is not None else 0o600
        prep_owned[rel] = rec

    def _expected_scanned_spec(rel: str) -> dict[str, Any]:
        scanned = now.files.get(rel)
        if isinstance(scanned, dict):
            kind = scanned.get("kind")
            if kind == "symlink":
                return {"kind": "symlink", "target": str(scanned["target"])}
            if kind == "file":
                spec: dict[str, Any] = {"kind": "file", "sha256": str(scanned["sha256"])}
                if sys.platform != "win32" and "mode" in scanned:
                    spec["mode"] = stat.S_IMODE(int(scanned["mode"]))
                return spec
        if rel in copy_empty_tree_roots:
            return {"kind": "empty_dir_tree"}
        return {"kind": "absent"}

    def _assert_live_matches_scanned(rel: str) -> None:
        """Fail closed before a destructive mutation if ``rel`` changed after the initial scan."""
        target_path = copy_path / rel
        target_fs = fs_path(target_path)
        expected = _expected_scanned_spec(rel)
        if expected["kind"] == "empty_dir_tree":
            try:
                st = os.lstat(target_fs)
                if not stat.S_ISDIR(st.st_mode) or is_dir_link(target_path):
                    raise ValueError(f"the working copy changed at {rel!r} during conflict preparation; merge again")

                def _raise_walk_err(err: OSError) -> None:
                    raise err

                for cur_dir, subdirs, subfiles in os.walk(
                    target_fs, topdown=True, followlinks=False, onerror=_raise_walk_err
                ):
                    if subfiles:
                        raise ValueError(
                            f"the working copy changed at {rel!r} during conflict preparation; merge again"
                        )
                    for dname in subdirs:
                        if is_dir_link(os.path.join(cur_dir, dname)):
                            raise ValueError(
                                f"the working copy changed at {rel!r} during conflict preparation; merge again"
                            )
            except OSError as exc:
                raise ValueError(
                    f"the working copy changed at {rel!r} during conflict preparation; merge again"
                ) from exc
            return
        if not _matches_journaled_entry(target_path, expected):
            raise ValueError(f"the working copy changed at {rel!r} during conflict preparation; merge again")

    # (rel, kind: 'absent' | 'dir' | 'file' | 'symlink', payload: backup filename, link target, or empty subdirs)
    try:
        _atomic_write_bytes(prep_backup_dir / "old_base_manifest.json", old_base_bytes)
        _atomic_write_bytes(prep_backup_dir / "old_meta.json", old_meta_bytes)
        for idx, rel in enumerate(touched_set):
            src_path = copy_path / rel
            src = fs_path(src_path)
            if not os.path.lexists(src):
                saved_entries.append((rel, "absent", None))
            elif os.path.islink(src):
                saved_entries.append((rel, "symlink", os.readlink(src)))
            elif os.path.isfile(src):
                bak_name = f"b{idx}"
                shutil.copy2(src, fs_path(prep_backup_dir / bak_name), follow_symlinks=False)
                saved_entries.append((rel, "file", bak_name))
            elif os.path.isdir(src) and not is_dir_link(src_path):
                saved_entries.append((rel, "dir", _collect_empty_subdirs(src_path)))
        _atomic_write_json(
            prep_backup_dir / _ROLLBACK_INCOMPLETE_FILE,
            {
                "status": "in_progress",
                "merge_id": merge_id,
                "copy_path": str(copy_path),
                "entries": [{"rel": rel, "kind": kind, "payload": payload} for rel, kind, payload in saved_entries],
            },
        )
        mutated_copy = True

        # Remove files deleted by the merge and prune newly emptied parent directories
        # (using only os.rmdir so unmerged contents are preserved).
        for rel in to_delete:
            _check_cancelled(cancel_event)
            if has_link_ancestor(copy_path, rel):
                raise ValueError(f"refusing to delete through directory link in the working copy: {rel}")
            _assert_live_matches_scanned(rel)
            target_path = copy_path / rel
            target = fs_path(target_path)
            if os.path.islink(target) or os.path.isfile(target):
                os.remove(target)
                prep_owned[rel] = {"kind": "absent"}
            _prune_empty_parents(target_path.parent, stop_at=copy_path)

        # Relocate colliding ancestor files/symlinks before writing merged descendants underneath them.
        for src_rel, dst_rel in colliding_relocations:
            _check_cancelled(cancel_event)
            if has_link_ancestor(copy_path, src_rel) or has_link_ancestor(copy_path, dst_rel):
                raise ValueError(f"refusing to relocate colliding conflict file through directory link: {src_rel}")
            _assert_live_matches_scanned(src_rel)
            _assert_live_matches_scanned(dst_rel)
            src_fs = fs_path(copy_path / src_rel)
            dst_path = copy_path / dst_rel
            dst_fs = fs_path(dst_path)
            _makedirs_tracked(dst_path.parent)
            if os.path.islink(src_fs):
                link_target = os.readlink(src_fs)
                os.symlink(link_target, dst_fs)
                prep_owned[dst_rel] = {"kind": "symlink", "target": link_target}
                os.remove(src_fs)
                prep_owned[src_rel] = {"kind": "absent"}
            elif os.path.isfile(src_fs):
                moved_sha = _hash_file(src_fs)
                moved_mode = stat.S_IMODE(os.lstat(src_fs).st_mode) if sys.platform != "win32" else None
                os.replace(src_fs, dst_fs)
                _record_owned_file(dst_rel, moved_sha, moved_mode)
                prep_owned[src_rel] = {"kind": "absent"}

        def _mark_empty_dir_tree(rel_name: str, dir_path: Path) -> None:
            rec: dict[str, Any] = {"kind": "empty_dir_tree"}
            with contextlib.suppress(OSError):
                st = os.lstat(fs_path(dir_path))
                if st.st_ino > 0:
                    rec["dev"] = st.st_dev
                    rec["ino"] = st.st_ino
            prep_owned[rel_name] = rec

        # Write merged / conflict-marked files into the copy.
        for rel, entry in to_write:
            _check_cancelled(cancel_event)
            if has_link_ancestor(copy_path, rel):
                raise ValueError(f"refusing to write through directory link in the working copy: {rel}")
            _assert_live_matches_scanned(rel)
            target_path = copy_path / rel
            target = fs_path(target_path)
            if entry.get("kind") == "symlink":
                _makedirs_tracked(target_path.parent)
                if os.path.lexists(target):
                    if os.path.isdir(target) and not is_dir_link(target_path):
                        _rmdir_empty_tree(
                            target_path,
                            on_before_remove=lambda r=rel, p=target_path: _mark_empty_dir_tree(r, p),
                            on_removed=lambda sub, r=rel: prep_removed_dirs.setdefault(r, []).append(sub),
                        )
                        prep_owned[rel] = {"kind": "absent"}
                    elif is_dir_link(target_path):
                        prep_owned[rel] = {"kind": "absent"}
                        remove_dir_link(target_path)
                    else:
                        prep_owned[rel] = {"kind": "absent"}
                        os.remove(target)
                sym_target = str(entry["target"])
                try:
                    os.symlink(sym_target, target)
                except FileExistsError as exc:
                    raise ValueError(
                        f"the working copy changed at {rel!r} during conflict preparation; merge again"
                    ) from exc
                prep_owned[rel] = {"kind": "symlink", "target": sym_target}
                continue
            sha = str(entry["sha256"])
            blob = pending_blobs / sha
            if not os.path.isfile(fs_path(blob)):
                blob = meta_dir / _BLOBS_DIR / sha
            if not os.path.isfile(fs_path(blob)):
                continue
            _makedirs_tracked(target_path.parent)
            write_mode = int(entry["mode"]) if "mode" in entry else None
            use_exclusive = _expected_scanned_spec(rel)["kind"] != "file"

            def _before_replace_write(
                rel_name: str = rel,
                t_path: Path = target_path,
                t_fs: str = target,
            ) -> None:
                _check_cancelled(cancel_event)
                if has_link_ancestor(copy_path, rel_name):
                    raise ValueError(f"refusing to write through directory link in the working copy: {rel_name}")
                _assert_live_matches_scanned(rel_name)
                if os.path.lexists(t_fs) and (os.path.islink(t_fs) or os.path.isdir(t_fs)):
                    if os.path.isdir(t_fs) and not is_dir_link(t_path):
                        # Only remove empty directories; never wipe a non-empty user directory.
                        _rmdir_empty_tree(
                            t_path,
                            on_before_remove=lambda r=rel_name, p=t_path: _mark_empty_dir_tree(r, p),
                            on_removed=lambda sub, r=rel_name: prep_removed_dirs.setdefault(r, []).append(sub),
                        )
                        prep_owned[rel_name] = {"kind": "absent"}
                    elif is_dir_link(t_path):
                        prep_owned[rel_name] = {"kind": "absent"}
                        remove_dir_link(t_path)
                    else:
                        prep_owned[rel_name] = {"kind": "absent"}
                        os.remove(t_fs)

            try:
                _atomic_copy_file(
                    fs_path(blob),
                    target_path,
                    mode=write_mode,
                    before_replace=_before_replace_write,
                    exclusive=use_exclusive,
                    on_temp_created=prep_temps.append,
                    on_created=lambda r=rel: prep_owned.setdefault(r, {"kind": "absent"}),
                    on_published=lambda r=rel, s=sha, m=write_mode: _record_owned_file(r, s, m),
                )
            except FileExistsError as exc:
                raise ValueError(
                    f"the working copy changed at {rel!r} during conflict preparation; merge again"
                ) from exc

        # Write competing-side or deletion-note sidecars for structural and non-text conflicts.
        for _rel, dst_rel, side_entry, note_text in sidecar_writes:
            _check_cancelled(cancel_event)
            if has_link_ancestor(copy_path, dst_rel):
                raise ValueError(f"refusing to write conflict sidecar through directory link: {dst_rel}")
            _assert_live_matches_scanned(dst_rel)
            dst_path = copy_path / dst_rel
            dst = fs_path(dst_path)

            def _before_replace_sidecar(dst_name: str = dst_rel) -> None:
                _check_cancelled(cancel_event)
                if has_link_ancestor(copy_path, dst_name):
                    raise ValueError(f"refusing to write conflict sidecar through directory link: {dst_name}")
                _assert_live_matches_scanned(dst_name)

            if side_entry is None:
                _makedirs_tracked(dst_path.parent)
                note_bytes = note_text.encode("utf-8", errors="backslashreplace")
                note_sha = hashlib.sha256(note_bytes).hexdigest()
                try:
                    _atomic_write_file_bytes(
                        dst_path,
                        note_bytes,
                        before_replace=_before_replace_sidecar,
                        exclusive=True,
                        on_temp_created=prep_temps.append,
                        on_created=lambda r=dst_rel: prep_owned.setdefault(r, {"kind": "absent"}),
                        on_published=lambda r=dst_rel, s=note_sha: _record_owned_file(r, s, None),
                    )
                except FileExistsError as exc:
                    raise ValueError(
                        f"the working copy changed at {dst_rel!r} during conflict preparation; merge again"
                    ) from exc
                continue
            if side_entry.get("kind") == "symlink":
                _makedirs_tracked(dst_path.parent)
                link_target = str(side_entry["target"])
                try:
                    os.symlink(link_target, dst)
                except FileExistsError as exc:
                    raise ValueError(
                        f"the working copy changed at {dst_rel!r} during conflict preparation; merge again"
                    ) from exc
                except OSError:
                    fallback_bytes = f"nekopower conflict symlink target: {link_target}\n".encode(
                        "utf-8", errors="backslashreplace"
                    )
                    fallback_sha = hashlib.sha256(fallback_bytes).hexdigest()
                    try:
                        _atomic_write_file_bytes(
                            dst_path,
                            fallback_bytes,
                            before_replace=_before_replace_sidecar,
                            exclusive=True,
                            on_temp_created=prep_temps.append,
                            on_created=lambda r=dst_rel: prep_owned.setdefault(r, {"kind": "absent"}),
                            on_published=lambda r=dst_rel, s=fallback_sha: _record_owned_file(r, s, None),
                        )
                    except FileExistsError as exc:
                        raise ValueError(
                            f"the working copy changed at {dst_rel!r} during conflict preparation; merge again"
                        ) from exc
                else:
                    prep_owned[dst_rel] = {"kind": "symlink", "target": link_target}
                continue
            sha = str(side_entry["sha256"])
            blob = pending_blobs / sha
            if not os.path.isfile(fs_path(blob)):
                blob = meta_dir / _BLOBS_DIR / sha
            if not os.path.isfile(fs_path(blob)):
                continue
            _makedirs_tracked(dst_path.parent)
            side_mode = int(side_entry["mode"]) if "mode" in side_entry else None
            try:
                _atomic_copy_file(
                    fs_path(blob),
                    dst_path,
                    mode=side_mode,
                    before_replace=_before_replace_sidecar,
                    exclusive=True,
                    on_temp_created=prep_temps.append,
                    on_created=lambda r=dst_rel: prep_owned.setdefault(r, {"kind": "absent"}),
                    on_published=lambda r=dst_rel, s=sha, m=side_mode: _record_owned_file(r, s, m),
                )
            except FileExistsError as exc:
                raise ValueError(
                    f"the working copy changed at {dst_rel!r} during conflict preparation; merge again"
                ) from exc

        # Advance baseline to current project snapshot and preserve both sides of binary/symlink conflicts.
        blobs_dir = meta_dir / _BLOBS_DIR
        blobs_dir.mkdir(parents=True, exist_ok=True)
        current_files: dict[str, dict[str, Any]] = pending["current_files"]
        keep: set[str] = set()
        for _rel, entry in current_files.items():
            if entry.get("kind") == "file":
                sha = str(entry["sha256"])
                keep.add(sha)
                src_blob = pending_blobs / sha
                if os.path.isfile(fs_path(src_blob)):
                    _store_blob_file(src_blob, sha, blobs_dir)
        if conflict_versions:
            saved_dir = meta_dir / _CONFLICTS_DIR / merge_id
            for side_map in conflict_versions.values():
                if not isinstance(side_map, dict):
                    continue
                for side_key in ("project", "worktree"):
                    side_entry = side_map.get(side_key)
                    if isinstance(side_entry, dict) and side_entry.get("kind") == "file":
                        sha = str(side_entry["sha256"])
                        keep.add(sha)
                        src_blob = pending_blobs / sha
                        if os.path.isfile(fs_path(src_blob)):
                            _store_blob_file(src_blob, sha, blobs_dir)
            _atomic_write_json(saved_dir / "versions.json", conflict_versions)
            unresolved_entries: dict[str, dict[str, Any]] = {}
            for rel in sorted(conflict_versions):
                info: dict[str, Any] = {
                    "merge_id": merge_id,
                    "snapshot": _snapshot_conflict_path(copy_path, rel),
                }
                if rel in conflict_copy_by_rel:
                    info["conflict_copy"] = conflict_copy_by_rel[rel]
                if rel in structural_roots:
                    info["structural"] = True
                else:
                    parent_clash = next((up for up in _parents(rel) if up in structural_roots), None)
                    if parent_clash is not None:
                        info["structural"] = True
                        info["structural_parent"] = parent_clash
                unresolved_entries[rel] = info
            mutated_unresolved = True
            _atomic_write_json(unresolved_file, {"entries": unresolved_entries})
        elif unresolved_file.is_file():
            mutated_unresolved = True
            with contextlib.suppress(FileNotFoundError):
                os.unlink(fs_path(unresolved_file))
        new_start = str(pending["current"])
        mutated_base = True
        _atomic_write_json(
            meta_dir / _BASE_MANIFEST_FILE,
            {"digest": new_start, "files": current_files, "skipped": list(pending.get("current_skipped") or ())},
        )
        meta["start"] = new_start
        mutated_meta = True
        _atomic_write_json(meta_dir / _META_FILE, meta)
    except BaseException as exc:
        # Roll back partial copy mutations AND baseline metadata so copy files and baseline stay in sync.
        # Only revert paths preparation actually mutated whose current on-disk content still matches
        # what preparation wrote; preserve concurrent newer edits and retain the recovery backup.
        # Three-phase order:
        # 1) undo newly added ('absent') paths deepest-first, then remove any empty directories
        #    created by preparation before child publication could finish,
        # 2) restore original directories ('dir') shallowest-first (removing only a replacement file/link
        #    written in their place, never recursively deleting an existing directory),
        # 3) restore original files and symlinks that may live under those directories.
        phase1_absent = (
            sorted(
                (item for item in saved_entries if item[1] == "absent"),
                key=lambda item: item[0].count("/"),
                reverse=True,
            )
            if mutated_copy
            else []
        )
        phase23_rest = (
            sorted(
                (item for item in saved_entries if item[1] == "dir"),
                key=lambda item: item[0].count("/"),
            )
            + [item for item in saved_entries if item[1] not in ("absent", "dir")]
            if mutated_copy
            else []
        )

        def _rollback_saved_entry(rel: str, orig_kind: str, payload: Any) -> None:
            nonlocal rollback_failed
            if rel not in prep_owned:
                return
            dst_path = copy_path / rel
            dst = fs_path(dst_path)
            try:
                if has_link_ancestor(copy_path, rel):
                    raise OSError(f"refusing to roll back through directory link: {rel}")
                if prep_owned[rel].get("kind") == "empty_dir_tree" and orig_kind == "dir":
                    if not _is_definitely_absent(dst):
                        if is_dir_link(dst_path) or not os.path.isdir(dst):
                            preserved_paths.append(rel)
                            rollback_failed = True
                            exc.add_note(
                                f"rollback preserved concurrent change at {rel}; pre-preparation backup kept in {prep_backup_dir}"
                            )
                            return
                        exp_dev = prep_owned[rel].get("dev")
                        exp_ino = prep_owned[rel].get("ino")
                        if isinstance(exp_dev, int) and isinstance(exp_ino, int) and exp_ino > 0:
                            live_st = os.lstat(dst)
                            if live_st.st_dev != exp_dev or live_st.st_ino != exp_ino:
                                preserved_paths.append(rel)
                                rollback_failed = True
                                exc.add_note(
                                    f"rollback preserved replaced directory at {rel}; pre-preparation backup kept in {prep_backup_dir}"
                                )
                                return
                    for sub in sorted(set(prep_removed_dirs.get(rel, ())), key=lambda s: s.count("/")):
                        target_rel = rel if not sub else f"{rel}/{sub}"
                        target_sub = copy_path / target_rel
                        if has_link_ancestor(copy_path, target_rel) or is_dir_link(target_sub):
                            rollback_failed = True
                            exc.add_note(f"rollback refused to restore directory through link: {target_rel}")
                            continue
                        sub_fs = fs_path(target_sub)
                        if not _is_definitely_absent(sub_fs) and not os.path.isdir(sub_fs):
                            preserved_paths.append(target_rel)
                            rollback_failed = True
                            exc.add_note(
                                f"rollback preserved concurrent change at {target_rel}; pre-preparation backup kept in {prep_backup_dir}"
                            )
                            continue
                        try:
                            os.makedirs(sub_fs, exist_ok=True)
                        except OSError as rb_err:
                            rollback_failed = True
                            exc.add_note(f"rollback failed to restore {target_rel}: {rb_err}")
                    return
                if not _matches_journaled_entry(dst_path, prep_owned[rel]):
                    preserved_paths.append(rel)
                    rollback_failed = True
                    exc.add_note(
                        f"rollback preserved concurrent change at {rel}; pre-preparation backup kept in {prep_backup_dir}"
                    )
                    return
                if orig_kind == "absent":
                    if not _is_definitely_absent(dst):
                        if os.path.islink(dst) or os.path.isfile(dst):
                            os.remove(dst)
                        else:
                            raise OSError(f"unexpected entry type while removing prepared path {rel}")
                    if not _is_definitely_absent(dst):
                        raise OSError(f"failed to confirm removal of prepared path {rel}")
                elif orig_kind == "dir":
                    if not _is_definitely_absent(dst):
                        if is_dir_link(dst_path):
                            remove_dir_link(dst_path)
                        elif os.path.islink(dst) or os.path.isfile(dst):
                            os.remove(dst)
                    os.makedirs(dst, exist_ok=True)
                    if isinstance(payload, list):
                        for sub in payload:
                            if (
                                isinstance(sub, str)
                                and sub
                                and not has_link_ancestor(copy_path, f"{rel}/{sub}")
                                and not is_dir_link(dst_path / sub)
                            ):
                                os.makedirs(fs_path(dst_path / sub), exist_ok=True)
                elif orig_kind == "symlink" and payload is not None:
                    os.makedirs(fs_path(dst_path.parent), exist_ok=True)
                    if not _is_definitely_absent(dst):
                        if is_dir_link(dst_path):
                            remove_dir_link(dst_path)
                        elif os.path.isdir(dst):
                            os.rmdir(dst)
                        else:
                            os.remove(dst)
                    os.symlink(payload, dst)
                elif orig_kind == "file" and payload is not None:
                    os.makedirs(fs_path(dst_path.parent), exist_ok=True)
                    if not _is_definitely_absent(dst) and (os.path.islink(dst) or os.path.isdir(dst)):
                        if is_dir_link(dst_path):
                            remove_dir_link(dst_path)
                        elif os.path.isdir(dst):
                            os.rmdir(dst)
                        else:
                            os.remove(dst)
                    _atomic_copy_file(fs_path(prep_backup_dir / payload), dst_path, preserve_metadata=True)
            except OSError as rb_err:
                rollback_failed = True
                exc.add_note(f"rollback failed to restore {rel}: {rb_err}")

        unremoved_temps: list[str] = []
        for tmp_fs in reversed(prep_temps):
            if _is_definitely_absent(tmp_fs):
                continue
            tmp_rel = relative_posix(Path(tmp_fs), copy_path)
            if tmp_rel and has_link_ancestor(copy_path, tmp_rel):
                rollback_failed = True
                unremoved_temps.append(tmp_rel)
                exc.add_note(f"rollback refused to remove temporary file through directory link: {tmp_rel}")
                continue
            with contextlib.suppress(OSError):
                os.unlink(tmp_fs)
            if not _is_definitely_absent(tmp_fs):
                rollback_failed = True
                display = tmp_rel or tmp_fs
                unremoved_temps.append(display)
                exc.add_note(f"rollback failed to remove temporary file {display}")
        for rel, orig_kind, payload in phase1_absent:
            _rollback_saved_entry(rel, orig_kind, payload)
        if mutated_copy:
            for dir_rel in sorted(prep_created_dirs, key=lambda r: r.count("/"), reverse=True):
                if has_link_ancestor(copy_path, dir_rel):
                    continue
                dir_path = copy_path / dir_rel
                if is_dir_link(dir_path):
                    continue
                with contextlib.suppress(OSError):
                    os.rmdir(fs_path(dir_path))
        for rel, orig_kind, payload in phase23_rest:
            _rollback_saved_entry(rel, orig_kind, payload)
        if mutated_base:
            try:
                _atomic_write_bytes(meta_dir / _BASE_MANIFEST_FILE, old_base_bytes)
            except OSError as rb_err:
                rollback_failed = True
                exc.add_note(f"rollback failed to restore {_BASE_MANIFEST_FILE}: {rb_err}")
        if mutated_meta:
            try:
                _atomic_write_bytes(meta_dir / _META_FILE, old_meta_bytes)
            except OSError as rb_err:
                rollback_failed = True
                exc.add_note(f"rollback failed to restore {_META_FILE}: {rb_err}")
        if mutated_unresolved:
            try:
                if old_unresolved_bytes is None:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(fs_path(unresolved_file))
                else:
                    _atomic_write_bytes(unresolved_file, old_unresolved_bytes)
            except OSError as rb_err:
                rollback_failed = True
                exc.add_note(f"rollback failed to restore {_UNRESOLVED_CONFLICTS_FILE}: {rb_err}")
        if rollback_failed:
            with contextlib.suppress(OSError):
                _atomic_write_json(
                    prep_backup_dir / _ROLLBACK_INCOMPLETE_FILE,
                    {
                        "status": "rollback_failed",
                        "merge_id": merge_id,
                        "copy_path": str(copy_path),
                        "entries": [
                            {"rel": rel, "kind": kind, "payload": payload} for rel, kind, payload in saved_entries
                        ],
                        **({"preserved_paths": sorted(preserved_paths)} if preserved_paths else {}),
                    },
                )
        raise
    finally:
        if not rollback_failed:
            marker = prep_backup_dir / _ROLLBACK_INCOMPLETE_FILE
            with contextlib.suppress(OSError):
                os.unlink(fs_path(marker))
            if _is_definitely_absent(fs_path(marker)):
                with contextlib.suppress(OSError):
                    if prep_backup_dir.exists():
                        remove_tree_safe(prep_backup_dir)
    # Post-commit cleanup: never roll back committed copy files/baseline if temp cleanup fails.
    with contextlib.suppress(OSError):
        _gc_blobs(blobs_dir, keep)
    with contextlib.suppress(OSError):
        remove_tree_safe(pending_dir)
    return new_start, list(pending.get("conflicts") or ())


def list_copy_metas_for_project(project_dir: Path, base_dir: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    """Return ``(worktree_id, copy_path, meta)`` for non-git copies under ``base_dir`` belonging to ``project_dir``."""
    meta_root = copy_meta_root(base_dir)
    if not meta_root.is_dir():
        return []
    found: list[tuple[str, Path, dict[str, Any]]] = []
    for entry in sorted(meta_root.iterdir(), key=lambda item: item.name):
        if not entry.is_dir():
            continue
        meta_file = entry / _META_FILE
        try:
            raw = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict) or raw.get("kind") != "copy":
            continue
        recorded_project = raw.get("project_dir")
        if isinstance(recorded_project, str) and same_path(recorded_project, project_dir):
            found.append((entry.name, base_dir / entry.name, raw))
    return found


def copy_matches_identity(
    copy_path: Path,
    meta: Mapping[str, Any],
    now_identity: Mapping[str, int] | None,
) -> Literal["ours", "theirs", "unknown"]:
    """Return whether ``copy_path`` is the directory recorded in ``meta``."""
    raw = fs_path(copy_path)
    if not os.path.lexists(raw):
        return "ours"
    if is_dir_link(copy_path) or not os.path.isdir(raw):
        return "theirs"
    noted = meta.get("identity")
    keys = {"dev", "ino", "birth"}
    if isinstance(noted, dict) and keys <= set(noted):
        if now_identity is None:
            return "unknown"
        return "ours" if all(noted[key] == now_identity[key] for key in keys) else "theirs"
    # On platforms without birth time (e.g. Linux), require extended-attribute token match when stored.
    if meta.get("xattr") is True:
        expected_token = str(meta.get("token") or "")
        if not expected_token:
            return "theirs"
        state, actual_token = _read_copy_xattr_state(copy_path)
        if state == "error":
            return "unknown"
        if state != "ok" or actual_token != expected_token:
            return "theirs"
        noted_stat = meta.get("stat")
        if isinstance(noted_stat, dict) and {"dev", "ino"} <= set(noted_stat):
            try:
                st = os.lstat(raw)
            except OSError:
                return "unknown"
            if st.st_ino and (st.st_dev != noted_stat["dev"] or st.st_ino != noted_stat["ino"]):
                return "theirs"
        return "ours"
    # Neither birth time nor xattr is available on this filesystem: never delete on reusable inode alone.
    noted_stat = meta.get("stat")
    if isinstance(noted_stat, dict) and {"dev", "ino"} <= set(noted_stat):
        try:
            st = os.lstat(raw)
        except OSError:
            return "unknown"
        if st.st_ino and (st.st_dev != noted_stat["dev"] or st.st_ino != noted_stat["ino"]):
            return "theirs"
    return "unknown"


def _snapshot_conflict_path(copy_path: Path, rel: str) -> dict[str, Any]:
    """Capture a content fingerprint of ``copy_path / rel`` right after conflict preparation."""
    target = fs_path(copy_path / rel)
    if not os.path.lexists(target):
        return {"kind": "absent"}
    if os.path.islink(target):
        return {"kind": "symlink", "target": os.readlink(target)}
    if is_dir_link(copy_path / rel) or os.path.isdir(target):
        return {"kind": "dir"}
    try:
        st = os.lstat(target)
        if not stat.S_ISREG(st.st_mode):
            return {"kind": "special", "mode": stat.S_IFMT(st.st_mode)}
        return {"kind": "file", "sha256": _hash_file(target), "size": st.st_size}
    except OSError:
        return {"kind": "unreadable"}


def unresolved_non_marker_conflicts(copy_path: Path) -> tuple[str, ...]:
    """Return copy paths with binary/symlink/modify-delete conflicts left untouched since preparation."""
    meta_dir = copy_meta_dir(copy_path)
    unresolved_file = meta_dir / _CONFLICTS_DIR / _UNRESOLVED_CONFLICTS_FILE
    if not unresolved_file.is_file():
        return ()
    try:
        raw = json.loads(unresolved_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ("",)
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict) or not entries:
        return ()
    still_unresolved: list[str] = []
    for rel, info in sorted(entries.items()):
        if not isinstance(rel, str) or not isinstance(info, dict):
            continue
        expected = info.get("snapshot")
        if not isinstance(expected, dict):
            still_unresolved.append(rel)
            continue
        current = _snapshot_conflict_path(copy_path, rel)
        if current.get("kind") in ("special", "unreadable"):
            still_unresolved.append(rel)
            continue
        conflict_copy = info.get("conflict_copy")
        if isinstance(conflict_copy, str) and conflict_copy:
            if os.path.lexists(fs_path(copy_path / conflict_copy)):
                still_unresolved.append(rel)
            continue
        structural_parent = info.get("structural_parent")
        if isinstance(structural_parent, str) and structural_parent:
            parent_info = entries.get(structural_parent)
            parent_copy = parent_info.get("conflict_copy") if isinstance(parent_info, dict) else None
            if isinstance(parent_copy, str) and parent_copy and os.path.lexists(fs_path(copy_path / parent_copy)):
                still_unresolved.append(rel)
            continue
        if current == expected:
            still_unresolved.append(rel)
    return tuple(still_unresolved)


def _is_definitely_absent(raw: str) -> bool:
    """Return True only when ``os.lstat(raw)`` confirms ENOENT/ENOTDIR (never on transient I/O errors)."""
    try:
        os.lstat(raw)
        return False
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False


def _cleanup_resolved_backup_path(path: Path) -> bool:
    """Remove a staged conflict backup path (dir link, directory, or file); return True only when confirmed absent."""
    raw = fs_path(path)
    if _is_definitely_absent(raw):
        return True
    try:
        if is_dir_link(path):
            remove_dir_link(path)
        elif os.path.isdir(raw) and not os.path.islink(raw):
            remove_tree_safe(path)
        else:
            os.unlink(raw)
    except OSError:
        return _is_definitely_absent(raw)
    return _is_definitely_absent(raw)


def _matches_journaled_entry(path: Path, expected: Mapping[str, Any]) -> bool:
    """Return True only when ``path`` still matches the entry identity recorded before mutation."""
    raw = fs_path(path)
    exp_kind = expected.get("kind")
    if exp_kind == "absent":
        return _is_definitely_absent(raw)
    if exp_kind == "symlink":
        try:
            return os.path.islink(raw) and os.readlink(raw) == expected["target"]
        except OSError:
            return False
    if exp_kind == "file":
        try:
            st = os.lstat(raw)
            if not stat.S_ISREG(st.st_mode):
                return False
            if "dev" in expected or "ino" in expected:
                exp_ino = expected.get("ino")
                if not exp_ino or st.st_dev != expected.get("dev") or st.st_ino != exp_ino:
                    return False
            if sys.platform != "win32" and "mode" in expected and stat.S_IMODE(st.st_mode) != expected["mode"]:
                return False
            return _hash_file(raw) == expected["sha256"]
        except OSError:
            return False
    return False


def _prune_empty_parents(start_parent: Path, *, stop_at: Path) -> None:
    """Remove empty parent directories walking upward from ``start_parent`` until ``stop_at``."""
    parent = start_parent
    while parent != stop_at and relative_posix(parent, stop_at):
        if is_dir_link(parent):
            break
        try:
            os.rmdir(fs_path(parent))
        except OSError:
            break
        parent = parent.parent


def _dir_is_confirmed_nonempty(d_fs: str) -> bool:
    """Return True only when ``os.scandir(d_fs)`` confirms the directory still holds entries."""
    try:
        with os.scandir(d_fs) as it:
            return any(True for _ in it)
    except OSError:
        return False


def _prune_tracked_dirs(copy_path: Path, dir_records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove empty directories confirmed created by this transaction (deepest first); return failed records.

    Only removes a directory whose journal status is ``"created"`` and whose live ``(st_dev, st_ino)``
    still matches the directory created by this transaction. Entries stuck in ``"creating"``, replaced
    by another directory/file/link, or failing ``os.rmdir`` with I/O errors are returned so the caller
    keeps the transaction marker and reports them. Confirmed non-empty original directories holding
    user-added content are preserved without error unless blocked by a failed tracked child directory.
    """
    dedup: dict[str, dict[str, Any]] = {}
    for rec in dir_records:
        if isinstance(rec, dict):
            rel = rec.get("rel")
            if isinstance(rel, str) and rel:
                dedup[rel] = dict(rec)
    failed: list[dict[str, Any]] = []
    ordered = sorted(dedup.items(), key=lambda item: (item[0].count("/"), item[0]), reverse=True)
    for d_rel, rec in ordered:
        if any(child["rel"].startswith(f"{d_rel}/") for child in failed):
            failed.append(rec)
            continue
        d_path = copy_path / d_rel
        if relative_posix(d_path, copy_path) != d_rel or has_link_ancestor(copy_path, d_rel):
            failed.append(rec)
            continue
        d_fs = fs_path(d_path)
        if _is_definitely_absent(d_fs):
            continue
        rec_status = rec.get("status")
        rec_dev = rec.get("dev")
        rec_ino = rec.get("ino")
        if (
            rec_status != "created"
            or not isinstance(rec_dev, int)
            or isinstance(rec_dev, bool)
            or not isinstance(rec_ino, int)
            or isinstance(rec_ino, bool)
            or rec_ino <= 0
        ):
            failed.append(rec)
            continue
        try:
            live_st = os.lstat(d_fs)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            failed.append(rec)
            continue
        if (
            not stat.S_ISDIR(live_st.st_mode)
            or is_dir_link(d_path)
            or live_st.st_dev != rec_dev
            or live_st.st_ino != rec_ino
        ):
            failed.append(rec)
            continue
        try:
            os.rmdir(d_fs)
        except OSError as exc:
            if _is_definitely_absent(d_fs):
                continue
            if (
                exc.errno in (errno.ENOTEMPTY, errno.EEXIST)
                or getattr(exc, "winerror", None) == 145
            ) and _dir_is_confirmed_nonempty(d_fs):
                continue
            failed.append(rec)
            continue
        if not _is_definitely_absent(d_fs):
            failed.append(rec)
    failed.reverse()
    return failed


def _matches_journaled_or_partial_target(path: Path, spec: Mapping[str, Any], blobs_dir: Path) -> bool:
    """Return True if ``path`` matches ``spec`` exactly or is a verified partial streaming write of its blob.

    Partial prefix matching is ONLY permitted when ``spec.get("streaming") is True`` (the journal
    recorded an in-progress ``O_EXCL`` streaming write); atomically published or completed targets
    must match the full journaled digest so an in-place user truncation is never mistaken for a crash.
    """
    if _matches_journaled_entry(path, spec):
        return True
    if spec.get("kind") != "file" or spec.get("streaming") is not True:
        return False
    exp_dev = spec.get("dev")
    exp_ino = spec.get("ino")
    exp_sha = str(spec.get("sha256") or "")
    if (
        not exp_sha
        or not isinstance(exp_dev, int)
        or isinstance(exp_dev, bool)
        or not isinstance(exp_ino, int)
        or isinstance(exp_ino, bool)
        or exp_ino <= 0
    ):
        return False
    raw = fs_path(path)
    try:
        st = os.lstat(raw)
    except OSError:
        return False
    if (
        not stat.S_ISREG(st.st_mode)
        or os.path.islink(raw)
        or st.st_dev != exp_dev
        or st.st_ino != exp_ino
    ):
        return False
    if sys.platform != "win32":
        allowed_modes = {0o600}
        if "mode" in spec and isinstance(spec["mode"], int) and not isinstance(spec["mode"], bool):
            allowed_modes.add(stat.S_IMODE(spec["mode"]))
        if stat.S_IMODE(st.st_mode) not in allowed_modes:
            return False
    blob_fs = fs_path(blobs_dir / exp_sha)
    try:
        blob_st = os.lstat(blob_fs)
        if not stat.S_ISREG(blob_st.st_mode) or st.st_size > blob_st.st_size:
            return False
        with open(raw, "rb") as disk_fh, open(blob_fs, "rb") as blob_fh:
            remaining = st.st_size
            while remaining > 0:
                chunk = disk_fh.read(min(65536, remaining))
                if not chunk:
                    return False
                expected_chunk = blob_fh.read(len(chunk))
                if chunk != expected_chunk:
                    return False
                remaining -= len(chunk)
            if disk_fh.read(1):
                return False
    except OSError:
        return False
    return True


def recover_copy_conflict_resolutions(copy_path: Path) -> None:
    """Safely recover any unambiguous interrupted ``resolve-bak-*`` transaction journals for ``copy_path``.

    - If ``unresolved.json`` still records the conflict (commit point not reached), removes any
      journaled materialized child entries whose on-disk identity still matches what the
      transaction wrote, restores each staged target/sidecar backup (both out-of-copy and
      cross-device in-copy ``.bak``) back to its original path ONLY when the destination is
      currently absent and has no linked ancestor, and cleans any tracked temporary files; leaves
      ambiguous states untouched so ``_has_incomplete_rollback`` stays fail-closed.
    - If ``unresolved.json`` is confirmed absent (``FileNotFoundError``) or no longer records the
      conflict (commit point already reached, including ``cleanup_failed``), keeps committed
      materialized children intact, deletes obsolete backups and temporary files, and clears the
      journal only once all in-copy artifacts are confirmed absent.
    """
    meta_dir = copy_meta_dir(copy_path)
    pending_root = meta_dir / _PENDING_DIR
    if not pending_root.is_dir():
        return
    unresolved_file = meta_dir / _CONFLICTS_DIR / _UNRESOLVED_CONFLICTS_FILE
    unresolved_entries: dict[str, Any] | None
    try:
        with open(fs_path(unresolved_file), encoding="utf-8") as handle:
            raw_text = handle.read()
    except FileNotFoundError:
        unresolved_entries = {}
    except (OSError, UnicodeDecodeError):
        unresolved_entries = None
    else:
        try:
            raw_u = json.loads(raw_text)
        except ValueError:
            unresolved_entries = None
        else:
            entries_u = raw_u.get("entries") if isinstance(raw_u, dict) else None
            unresolved_entries = entries_u if isinstance(entries_u, dict) else None
    if unresolved_entries is None:
        return

    for tx_dir in sorted(pending_root.iterdir()):
        if not tx_dir.name.startswith("resolve-bak-") or not tx_dir.is_dir() or is_dir_link(tx_dir):
            continue
        marker = tx_dir / _ROLLBACK_INCOMPLETE_FILE
        if not marker.is_file():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        tx_path = data.get("path")
        if not isinstance(tx_path, str) or not tx_path:
            continue
        saved_copy = data.get("copy_path")
        if isinstance(saved_copy, str) and saved_copy and not same_path(copy_path, saved_copy):
            continue
        tx_merge_id = str(data.get("merge_id") or "")

        raw_records: list[Any] = []
        if data.get("target_backup") is not None:
            raw_records.append(data["target_backup"])
        raw_sidecars = data.get("sidecar_backups")
        if isinstance(raw_sidecars, list):
            raw_records.extend(raw_sidecars)
        elif raw_sidecars is not None:
            continue

        validated: list[tuple[str, Path, Path, bool, str]] = []
        records_ok = True
        for rec in raw_records:
            if not isinstance(rec, dict):
                records_ok = False
                break
            rel = rec.get("rel")
            bak_raw = rec.get("backup")
            in_copy = bool(rec.get("in_copy"))
            if not isinstance(rel, str) or not rel or not isinstance(bak_raw, str) or not bak_raw:
                records_ok = False
                break
            dest_path = copy_path / rel
            if relative_posix(dest_path, copy_path) != rel or has_link_ancestor(copy_path, rel):
                records_ok = False
                break
            bak_path = Path(bak_raw)
            if in_copy:
                bak_rel = relative_posix(bak_path, copy_path)
                if not bak_rel or has_link_ancestor(copy_path, bak_rel):
                    records_ok = False
                    break
            else:
                bak_rel = relative_posix(bak_path, tx_dir)
                if not bak_rel or has_link_ancestor(tx_dir, bak_rel):
                    records_ok = False
                    break
            validated.append((rel, dest_path, bak_path, in_copy, bak_rel))
        if not records_ok:
            continue

        raw_temps = data.get("temp_files")
        validated_temps: list[tuple[Path, bool, str]] = []
        if raw_temps is not None:
            if not isinstance(raw_temps, list):
                continue
            temps_ok = True
            for trec in raw_temps:
                if not isinstance(trec, dict):
                    temps_ok = False
                    break
                t_raw = trec.get("backup")
                t_in_copy = bool(trec.get("in_copy"))
                if not isinstance(t_raw, str) or not t_raw:
                    temps_ok = False
                    break
                t_path = Path(t_raw)
                if t_in_copy:
                    t_rel = relative_posix(t_path, copy_path)
                    if not t_rel or has_link_ancestor(copy_path, t_rel):
                        temps_ok = False
                        break
                else:
                    t_rel = relative_posix(t_path, tx_dir)
                    if not t_rel or has_link_ancestor(tx_dir, t_rel):
                        temps_ok = False
                        break
                validated_temps.append((t_path, t_in_copy, t_rel))
            if not temps_ok:
                continue

        def _validate_created_record(crec: Any) -> tuple[str, Path, dict[str, Any]] | None:
            if not isinstance(crec, dict):
                return None
            c_rel = crec.get("rel")
            c_kind = crec.get("kind")
            if not isinstance(c_rel, str) or not c_rel or c_kind not in ("file", "symlink"):
                return None
            c_path = copy_path / c_rel
            if relative_posix(c_path, copy_path) != c_rel or has_link_ancestor(copy_path, c_rel):
                return None
            if c_kind == "file":
                c_sha = crec.get("sha256")
                if not isinstance(c_sha, str) or not c_sha:
                    return None
                c_dev = crec.get("dev")
                c_ino = crec.get("ino")
                if (
                    not isinstance(c_dev, int)
                    or isinstance(c_dev, bool)
                    or not isinstance(c_ino, int)
                    or isinstance(c_ino, bool)
                    or c_ino <= 0
                ):
                    return None
                spec: dict[str, Any] = {"kind": "file", "sha256": c_sha, "dev": c_dev, "ino": c_ino}
                if "mode" in crec:
                    c_mode_val = crec["mode"]
                    if not isinstance(c_mode_val, int) or isinstance(c_mode_val, bool):
                        return None
                    spec["mode"] = c_mode_val
                if crec.get("streaming") is True:
                    spec["streaming"] = True
                return c_rel, c_path, spec
            c_target = crec.get("target")
            if not isinstance(c_target, str):
                return None
            return c_rel, c_path, {"kind": "symlink", "target": c_target}

        validated_created: list[tuple[str, Path, dict[str, Any], bool]] = []
        created_target_rel: str | None = None
        raw_created_target = data.get("created_target")
        if raw_created_target is not None:
            parsed_ct = _validate_created_record(raw_created_target)
            if parsed_ct is None:
                continue
            created_target_rel = parsed_ct[0]
            validated_created.append((*parsed_ct, True))

        raw_created = data.get("created_children")
        if raw_created is not None:
            if not isinstance(raw_created, list):
                continue
            created_ok = True
            for crec in raw_created:
                parsed_c = _validate_created_record(crec)
                if parsed_c is None:
                    created_ok = False
                    break
                validated_created.append((*parsed_c, False))
            if not created_ok:
                continue

        # Any previously recorded `unremoved_children` must still have verified identity entries in
        # `created_children` so retry only unlinks entries proven to belong to this transaction.
        raw_unremoved = data.get("unremoved_children")
        if raw_unremoved is not None:
            if not isinstance(raw_unremoved, list) or not all(isinstance(item, str) and item for item in raw_unremoved):
                continue
            tracked_child_rels = {c_rel for c_rel, _cp, _cs, is_t in validated_created if not is_t}
            if any(item not in tracked_child_rels for item in raw_unremoved):
                continue

        validated_created_dirs: list[dict[str, Any]] = []
        raw_created_dirs = data.get("created_dirs")
        if raw_created_dirs is not None:
            if not isinstance(raw_created_dirs, list):
                continue
            dirs_ok = True
            for d_rec in raw_created_dirs:
                if not isinstance(d_rec, dict):
                    dirs_ok = False
                    break
                d_rel = d_rec.get("rel")
                d_status = d_rec.get("status")
                if not isinstance(d_rel, str) or not d_rel or d_status not in ("creating", "created"):
                    dirs_ok = False
                    break
                d_path = copy_path / d_rel
                if relative_posix(d_path, copy_path) != d_rel or has_link_ancestor(copy_path, d_rel):
                    dirs_ok = False
                    break
                if d_status == "created":
                    d_dev = d_rec.get("dev")
                    d_ino = d_rec.get("ino")
                    if (
                        not isinstance(d_dev, int)
                        or isinstance(d_dev, bool)
                        or not isinstance(d_ino, int)
                        or isinstance(d_ino, bool)
                        or d_ino <= 0
                    ):
                        dirs_ok = False
                        break
                    validated_created_dirs.append({"rel": d_rel, "status": "created", "dev": d_dev, "ino": d_ino})
                else:
                    validated_created_dirs.append({"rel": d_rel, "status": "creating"})
            if not dirs_ok:
                continue

        if tx_merge_id:
            u_info = unresolved_entries.get(tx_path)
            still_unresolved = isinstance(u_info, dict) and str(u_info.get("merge_id") or "") == tx_merge_id
        else:
            still_unresolved = tx_path in unresolved_entries

        if still_unresolved:
            if data.get("status") == "cleanup_failed":
                continue
            # Refuse to overwrite an existing destination unless it is our journaled created_target,
            # whose inode and content/prefix are verified before removal below.
            if any(
                not _is_definitely_absent(fs_path(bak_path))
                and not _is_definitely_absent(fs_path(dest_path))
                and rel != created_target_rel
                for rel, dest_path, bak_path, _in_copy, _bak_rel in validated
            ):
                continue
            # Verify any existing journaled created target/child still matches what the transaction wrote
            # before deleting anything (fail-closed if edited or concurrently replaced).
            blobs_dir = meta_dir / _BLOBS_DIR
            created_ambiguous = False
            for _c_rel, c_path, c_spec, is_target in validated_created:
                c_fs = fs_path(c_path)
                if _is_definitely_absent(c_fs):
                    continue
                matched = (
                    _matches_journaled_or_partial_target(c_path, c_spec, blobs_dir)
                    if is_target
                    else _matches_journaled_entry(c_path, c_spec)
                )
                if not matched:
                    created_ambiguous = True
                    break
            if created_ambiguous:
                continue
            # Clean any tracked in-copy temp files first so they cannot leak into the working copy.
            temps_clean = True
            for t_path, t_in_copy, t_rel in validated_temps:
                if t_in_copy and (has_link_ancestor(copy_path, t_rel) or not _cleanup_resolved_backup_path(t_path)):
                    temps_clean = False
            if not temps_clean:
                continue
            children_undone = True
            for c_rel, c_path, c_spec, is_target in reversed(validated_created):
                if has_link_ancestor(copy_path, c_rel):
                    children_undone = False
                    break
                c_fs = fs_path(c_path)
                if not _is_definitely_absent(c_fs):
                    matched = (
                        _matches_journaled_or_partial_target(c_path, c_spec, blobs_dir)
                        if is_target
                        else _matches_journaled_entry(c_path, c_spec)
                    )
                    if not matched:
                        children_undone = False
                        break
                    try:
                        os.remove(c_fs)
                    except OSError:
                        pass
                if not _is_definitely_absent(c_fs):
                    children_undone = False
                    break
            if not children_undone:
                continue
            if data.get("created_target") is not None or data.get("created_children") or data.get("unremoved_children"):
                data["created_target"] = None
                data["created_children"] = []
                data.pop("unremoved_children", None)
                try:
                    _atomic_write_json(marker, data)
                except OSError:
                    continue
            restored_all = True
            for rel, dest_path, bak_path, _in_copy, _bak_rel in reversed(validated):
                bak_fs = fs_path(bak_path)
                if _is_definitely_absent(bak_fs):
                    continue
                dest_fs = fs_path(dest_path)
                if has_link_ancestor(copy_path, rel) or not _is_definitely_absent(dest_fs):
                    restored_all = False
                    break
                try:
                    os.makedirs(fs_path(dest_path.parent), exist_ok=True)
                    os.rename(bak_fs, dest_fs)
                except OSError:
                    restored_all = False
                    break
            restored_dests = {rel for rel, _d, _b, _ic, _br in validated}
            if (
                restored_all
                and all(
                    _is_definitely_absent(fs_path(c_p))
                    for c_rel, c_p, _cs, is_target in validated_created
                    if not (is_target and c_rel in restored_dests)
                )
                and all(_is_definitely_absent(fs_path(b)) for _r, _d, b, _ic, _br in validated)
            ):
                failed_dirs = _prune_tracked_dirs(copy_path, validated_created_dirs) if validated_created_dirs else []
                if failed_dirs:
                    data["created_dirs"] = failed_dirs
                    data["unremoved_dirs"] = [rec["rel"] for rec in failed_dirs]
                    with contextlib.suppress(OSError):
                        _atomic_write_json(marker, data)
                    continue
                with contextlib.suppress(OSError):
                    os.unlink(fs_path(marker))
                if _is_definitely_absent(fs_path(marker)):
                    with contextlib.suppress(OSError):
                        remove_tree_safe(tx_dir)
        else:
            # Resolution already committed in unresolved.json: keep created children, delete obsolete backups and temps.
            if raw_unremoved:
                continue
            in_copy_ok = True
            for t_path, t_in_copy, t_rel in validated_temps:
                if not t_in_copy:
                    continue
                if has_link_ancestor(copy_path, t_rel) or not _cleanup_resolved_backup_path(t_path):
                    in_copy_ok = False
            for _rel, _dest_path, bak_path, in_copy, bak_rel in validated:
                if not in_copy:
                    continue
                if has_link_ancestor(copy_path, bak_rel) or not _cleanup_resolved_backup_path(bak_path):
                    in_copy_ok = False
            if not in_copy_ok:
                continue
            with contextlib.suppress(OSError):
                os.unlink(fs_path(marker))
            if _is_definitely_absent(fs_path(marker)):
                for t_path, t_in_copy, _t_rel in validated_temps:
                    if not t_in_copy:
                        _cleanup_resolved_backup_path(t_path)
                for _rel, _dest_path, bak_path, in_copy, _bak_rel in validated:
                    if not in_copy:
                        _cleanup_resolved_backup_path(bak_path)
                with contextlib.suppress(OSError):
                    remove_tree_safe(tx_dir)


def resolve_copy_conflict_sync(
    copy_path: Path,
    rel: str,
    *,
    choose: Literal["worktree", "project"] = "worktree",
) -> None:
    """Explicitly settle a recorded non-text conflict in ``copy_path`` by choosing ``worktree`` or ``project``."""
    if choose not in ("worktree", "project"):
        raise ValueError(f"choose must be 'worktree' or 'project', got {choose!r}")
    raw_rel = rel.strip("/")
    meta_dir = copy_meta_dir(copy_path)
    recover_copy_conflict_resolutions(copy_path)
    if _has_incomplete_rollback(meta_dir):
        raise ValueError(
            f"working copy {copy_path} has an incomplete rollback backup under {meta_dir / _PENDING_DIR}; recover or discard it"
        )
    if _has_unfinalized_landing_intent(meta_dir, copy_path):
        raise ValueError(
            f"working copy {copy_path} has an unfinalized landing under {meta_dir / _PENDING_DIR}; recover or discard it"
        )
    unresolved_file = meta_dir / _CONFLICTS_DIR / _UNRESOLVED_CONFLICTS_FILE
    if not unresolved_file.is_file():
        raise ValueError(f"no unresolved non-text conflict recorded for {raw_rel!r}")
    try:
        raw = json.loads(unresolved_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not read unresolved conflict state: {exc}") from exc
    entries = dict(raw.get("entries") or {}) if isinstance(raw, dict) else {}
    # Match exact scanner-recorded name first; only convert backslashes when backslash is the OS separator.
    if raw_rel in entries:
        norm_rel = raw_rel
    elif os.sep == "\\" and rel.replace("\\", "/").strip("/") in entries:
        norm_rel = rel.replace("\\", "/").strip("/")
    else:
        raise ValueError(f"no unresolved non-text conflict recorded for {raw_rel!r}")
    info = entries.get(norm_rel)
    if not isinstance(info, dict):
        raise ValueError(f"no unresolved non-text conflict recorded for {norm_rel!r}")
    merge_id = str(info.get("merge_id") or "")
    versions_file = meta_dir / _CONFLICTS_DIR / merge_id / "versions.json"
    try:
        versions = json.loads(versions_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"saved conflict versions for {norm_rel!r} are unavailable: {exc}") from exc
    side_map = versions.get(norm_rel)
    if not isinstance(side_map, dict) or choose not in side_map:
        raise ValueError(f"saved conflict version {choose!r} for {norm_rel!r} is unavailable")
    chosen = side_map[choose]
    if has_link_ancestor(copy_path, norm_rel):
        raise ValueError(f"refusing to resolve conflict through directory link: {norm_rel}")

    resolve_tx_dir: Path | None = None
    tx_state: dict[str, Any] = {
        "status": "in_progress",
        "path": norm_rel,
        "merge_id": merge_id,
        "choose": choose,
        "copy_path": str(copy_path),
        "target_backup": None,
        "created_target": None,
        "sidecar_backups": [],
        "temp_files": [],
        "created_children": [],
        "created_dirs": [],
    }

    def _persist_tx_state(status: str | None = None) -> Path:
        nonlocal resolve_tx_dir
        if resolve_tx_dir is None:
            resolve_tx_dir = meta_dir / _PENDING_DIR / f"resolve-bak-{uuid.uuid4().hex}"
            resolve_tx_dir.mkdir(parents=True, exist_ok=True)
        if status is not None:
            tx_state["status"] = status
        _atomic_write_json(resolve_tx_dir / _ROLLBACK_INCOMPLETE_FILE, tx_state)
        return resolve_tx_dir

    def _makedirs_tracked(parent_dir: Path) -> None:
        """Create missing parent directories under ``copy_path`` while journaling only newly created ones."""
        parent_rel = relative_posix(parent_dir, copy_path)
        if not parent_rel:
            return
        missing: list[tuple[str, Path]] = []
        cur = parent_dir
        while cur != copy_path:
            cur_rel = relative_posix(cur, copy_path)
            if not cur_rel:
                break
            if _is_definitely_absent(fs_path(cur)):
                missing.append((cur_rel, cur))
            else:
                break
            cur = cur.parent
        if not missing:
            os.makedirs(fs_path(parent_dir), exist_ok=True)
            return
        missing.reverse()
        for cur_rel, cur_path in missing:
            if has_link_ancestor(copy_path, cur_rel):
                raise ValueError(f"refusing to create directory through directory link: {cur_rel}")
            added_here = not any(rec.get("rel") == cur_rel for rec in tx_state["created_dirs"])
            dir_rec: dict[str, Any] = {"rel": cur_rel, "status": "creating"}
            if added_here:
                tx_state["created_dirs"].append(dir_rec)
                _persist_tx_state()
            cur_fs = fs_path(cur_path)
            try:
                os.mkdir(cur_fs)
            except FileExistsError:
                if added_here:
                    tx_state["created_dirs"].remove(dir_rec)
                    with contextlib.suppress(OSError):
                        _persist_tx_state()
                if not os.path.isdir(cur_fs) or is_dir_link(cur_path):
                    raise
            except BaseException:
                if added_here and _is_definitely_absent(cur_fs):
                    tx_state["created_dirs"].remove(dir_rec)
                    with contextlib.suppress(OSError):
                        _persist_tx_state()
                raise
            else:
                if added_here:
                    try:
                        dir_st = os.lstat(cur_fs)
                    except OSError:
                        dir_st = None
                    if (
                        dir_st is not None
                        and stat.S_ISDIR(dir_st.st_mode)
                        and not is_dir_link(cur_path)
                        and dir_st.st_ino > 0
                    ):
                        dir_rec["status"] = "created"
                        dir_rec["dev"] = dir_st.st_dev
                        dir_rec["ino"] = dir_st.st_ino
                        _persist_tx_state()

    def _stage_sidecar(sidecar_rel: Any) -> tuple[Path, Path, bool] | None:
        """Journal and move a conflict sidecar aside so it is only deleted once unresolved.json commits."""
        if not isinstance(sidecar_rel, str) or not sidecar_rel:
            return None
        if has_link_ancestor(copy_path, sidecar_rel):
            return None
        cc_path = copy_path / sidecar_rel
        cc_fs = fs_path(cc_path)
        if not (os.path.islink(cc_fs) or os.path.isfile(cc_fs)):
            return None
        tx_dir = _persist_tx_state()
        staged = tx_dir / f"sidecar-{len(tx_state['sidecar_backups'])}"
        rec: dict[str, Any] = {"rel": sidecar_rel, "backup": str(staged), "in_copy": False}
        tx_state["sidecar_backups"].append(rec)
        _persist_tx_state()
        try:
            os.rename(cc_fs, fs_path(staged))
            return cc_path, staged, False
        except OSError:
            sibling = cc_path.parent / f".nekopower-{uuid.uuid4().hex[:12]}.bak"
            rec["backup"] = str(sibling)
            rec["in_copy"] = True
            _persist_tx_state()
            try:
                os.rename(cc_fs, fs_path(sibling))
            except BaseException:
                tx_state["sidecar_backups"].remove(rec)
                raise
            return cc_path, sibling, True

    is_structural = bool(info.get("structural"))
    structural_parent = str(info.get("structural_parent") or "")
    structural_children = [
        child_rel
        for child_rel, child_info in sorted(entries.items())
        if isinstance(child_info, dict) and child_info.get("structural_parent") == norm_rel
    ]
    to_pop: set[str] = {norm_rel}
    target_path = copy_path / norm_rel
    target = fs_path(target_path)

    def _move_target_aside(*, allow_nonempty_dir: bool) -> tuple[Path, bool] | None:
        """Journal and atomically rename an existing directory/link/file at ``target`` aside."""
        if not os.path.lexists(target):
            return None
        if (
            os.path.isdir(target)
            and not os.path.islink(target)
            and not is_dir_link(target_path)
            and not allow_nonempty_dir
        ):
            with os.scandir(target) as it:
                if any(True for _ in it):
                    raise OSError(f"cannot replace non-empty directory {norm_rel!r}")
        tx_dir = _persist_tx_state()
        staged = tx_dir / "target"
        tx_state["target_backup"] = {"rel": norm_rel, "backup": str(staged), "in_copy": False}
        _persist_tx_state()
        try:
            os.rename(target, fs_path(staged))
            return staged, False
        except OSError:
            sibling = target_path.parent / f".nekopower-{uuid.uuid4().hex[:12]}.bak"
            tx_state["target_backup"] = {"rel": norm_rel, "backup": str(sibling), "in_copy": True}
            _persist_tx_state()
            try:
                os.rename(target, fs_path(sibling))
            except BaseException:
                tx_state["target_backup"] = None
                raise
            return sibling, True

    def _restore_staged_path(dest_path: Path, staged: Path | None) -> bool:
        if staged is None:
            return True
        staged_fs = fs_path(staged)
        if _is_definitely_absent(staged_fs):
            return True
        dest_rel = relative_posix(dest_path, copy_path)
        if dest_rel and has_link_ancestor(copy_path, dest_rel):
            return False
        dest_fs = fs_path(dest_path)
        if not _is_definitely_absent(dest_fs):
            return False
        try:
            os.makedirs(fs_path(dest_path.parent), exist_ok=True)
            os.rename(staged_fs, dest_fs)
            return True
        except OSError:
            return False

    def _cleanup_staged(staged: Path | None, *, in_copy: bool = False) -> bool:
        if staged is None:
            return True
        if in_copy:
            staged_rel = relative_posix(staged, copy_path)
            if staged_rel and has_link_ancestor(copy_path, staged_rel):
                return False
        return _cleanup_resolved_backup_path(staged)

    def _undo_created_children(created: list[tuple[Path, dict[str, Any]]]) -> list[str]:
        unremoved: list[str] = []
        for c_path, c_spec in reversed(created):
            c_rel = relative_posix(c_path, copy_path) or str(c_path)
            if c_rel and relative_posix(c_path, copy_path) and has_link_ancestor(copy_path, c_rel):
                unremoved.append(c_rel)
                continue
            c_fs = fs_path(c_path)
            if not _is_definitely_absent(c_fs):
                if not _matches_journaled_entry(c_path, c_spec):
                    unremoved.append(c_rel)
                    continue
                try:
                    if os.path.islink(c_fs) or os.path.isfile(c_fs):
                        os.remove(c_fs)
                except OSError:
                    pass
            if not _is_definitely_absent(c_fs):
                unremoved.append(c_rel)
                continue
            tx_state["created_children"] = [
                rec for rec in tx_state["created_children"] if rec.get("rel") != c_rel
            ]
        return unremoved

    staged_backup: Path | None = None
    staged_backup_in_copy = False
    staged_sidecars: list[tuple[Path, Path, bool]] = []
    in_copy_temps: list[Path] = []
    created_children: list[tuple[Path, dict[str, Any]]] = []
    written_target_spec: dict[str, Any] | None = None
    replaced_target = False

    def _allocate_exdev_sibling_tmp(parent_dir: Path) -> tuple[Path, str]:
        """Allocate an exclusive sibling temp file inside ``parent_dir`` after journaling it for crash recovery."""
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        for _ in range(16):
            candidate = parent_dir / f".nekopower-{uuid.uuid4().hex[:12]}.tmp"
            cand_fs = fs_path(candidate)
            if not _is_definitely_absent(cand_fs):
                continue
            tmp_rec: dict[str, Any] = {"backup": str(candidate), "in_copy": True}
            tx_state["temp_files"].append(tmp_rec)
            _persist_tx_state()
            try:
                sib_fd = os.open(cand_fs, open_flags, 0o600)
            except FileExistsError:
                tx_state["temp_files"].remove(tmp_rec)
                _persist_tx_state()
                continue
            except BaseException:
                tx_state["temp_files"].remove(tmp_rec)
                with contextlib.suppress(OSError):
                    _persist_tx_state()
                raise
            os.close(sib_fd)
            in_copy_temps.append(candidate)
            return candidate, cand_fs
        raise OSError(f"could not allocate unique temporary file in {parent_dir}")

    def _validate_existing_child_type(child_rel: str, child_fs: str, child_kind: Any) -> None:
        if child_kind == "symlink":
            if not os.path.islink(child_fs):
                raise ValueError(
                    f"cannot settle structural conflict: {child_rel!r} exists as an incompatible non-symlink entry"
                )
        elif child_kind == "file":
            if not os.path.isfile(child_fs) or os.path.islink(child_fs):
                raise ValueError(
                    f"cannot settle structural conflict: {child_rel!r} exists as an incompatible non-file entry"
                )
        else:
            raise ValueError(f"unsupported conflict entry for {child_rel!r}: {child_kind!r}")

    def _write_file_exclusive_raw(
        src_tmp_fs: str,
        dst_fs: str,
        c_mode: int | None,
        live_spec: dict[str, Any],
        on_created: Any,
        on_identified: Any = None,
    ) -> None:
        """Create ``dst_fs`` with O_CREAT|O_EXCL and stream unbuffered bytes from ``src_tmp_fs``.

        Calls ``on_created()`` immediately after exclusive creation so rollback tracks ownership.
        On any partial-write failure, verifies the path still refers to the same inode and holds
        only the exact confirmed prefix of ``src_tmp_fs`` before updating ``live_spec`` with the
        actual on-disk digest (failing closed if the path was externally replaced, truncated, or edited).
        """
        open_flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        dst_fd = os.open(dst_fs, open_flags, 0o600)
        created_st: os.stat_result | None = None
        chmod_applied = False
        confirmed = 0
        try:
            on_created()
            created_st = os.fstat(dst_fd)
            live_spec["dev"] = created_st.st_dev
            live_spec["ino"] = created_st.st_ino
            if on_identified is not None:
                on_identified(created_st.st_dev, created_st.st_ino)
            with open(src_tmp_fs, "rb") as src_handle:
                while chunk := src_handle.read(65536):
                    view = memoryview(chunk)
                    sent = 0
                    while sent < len(view):
                        n = os.write(dst_fd, view[sent:])
                        if n <= 0:
                            raise OSError("short write while materializing exclusive conflict file")
                        sent += n
                        confirmed += n
            if sys.platform != "win32" and c_mode is not None:
                os.fchmod(dst_fd, c_mode)
                chmod_applied = True
        except BaseException:
            try:
                if created_st is None or created_st.st_ino == 0:
                    live_spec["sha256"] = ""
                else:
                    live_st = os.lstat(dst_fs)
                    same_inode = live_st.st_dev == created_st.st_dev and live_st.st_ino == created_st.st_ino
                    if same_inode and stat.S_ISREG(live_st.st_mode):
                        os.lseek(dst_fd, 0, os.SEEK_SET)
                        disk_hasher = hashlib.sha256()
                        is_prefix = True
                        disk_len = 0
                        with open(src_tmp_fs, "rb") as src_verify:
                            while True:
                                disk_chunk = os.read(dst_fd, 65536)
                                if not disk_chunk:
                                    break
                                expected_chunk = src_verify.read(len(disk_chunk))
                                if disk_chunk != expected_chunk:
                                    is_prefix = False
                                    break
                                disk_hasher.update(disk_chunk)
                                disk_len += len(disk_chunk)
                        if is_prefix and disk_len == confirmed:
                            live_spec["sha256"] = disk_hasher.hexdigest()
                            if sys.platform != "win32" and not chmod_applied:
                                live_spec["mode"] = 0o600
                        else:
                            live_spec["sha256"] = ""
                    else:
                        live_spec["sha256"] = ""
            except OSError:
                live_spec["sha256"] = ""
            raise
        finally:
            with contextlib.suppress(OSError):
                os.close(dst_fd)

    def _create_child_file_exclusive(
        src_tmp_fs: str,
        child_path: Path,
        child_fs: str,
        c_mode: int | None,
        child_rel: str,
        child_rec: dict[str, Any],
        created_out: list[tuple[Path, dict[str, Any]]],
    ) -> bool:
        """Fallback for filesystems without hard links: create ``child_fs`` with O_CREAT|O_EXCL."""
        live_spec = dict(child_rec)
        created_flag = False

        def _on_created() -> None:
            nonlocal created_flag
            created_flag = True
            created_out.append((child_path, live_spec))

        def _on_identified(dev: int, ino: int) -> None:
            child_rec["dev"] = dev
            child_rec["ino"] = ino
            _persist_tx_state()

        try:
            _write_file_exclusive_raw(
                src_tmp_fs, child_fs, c_mode, live_spec, _on_created, on_identified=_on_identified
            )
        except OSError as open_exc:
            if not created_flag and (isinstance(open_exc, FileExistsError) or not _is_definitely_absent(child_fs)):
                tx_state["created_children"].remove(child_rec)
                with contextlib.suppress(OSError):
                    _persist_tx_state()
                _validate_existing_child_type(child_rel, child_fs, "file")
                return False
            raise
        return True

    def _materialize_missing_children(
        children_rels: Iterable[str], created_out: list[tuple[Path, dict[str, Any]]]
    ) -> None:
        """Restore missing structural-conflict child files/symlinks for ``choose`` and verify existing entry types."""
        to_create: list[tuple[str, Path, dict[str, Any], Path | None]] = []
        for child_rel in children_rels:
            child_versions = versions.get(child_rel)
            if not isinstance(child_versions, dict):
                continue
            child_chosen = child_versions.get(choose)
            if not isinstance(child_chosen, dict):
                continue
            if has_link_ancestor(copy_path, child_rel):
                raise ValueError(f"refusing to restore conflict entry through directory link: {child_rel}")
            child_path = copy_path / child_rel
            child_fs = fs_path(child_path)
            child_kind = child_chosen.get("kind")
            if not _is_definitely_absent(child_fs):
                _validate_existing_child_type(child_rel, child_fs, child_kind)
                continue
            if child_kind == "symlink":
                to_create.append((child_rel, child_path, child_chosen, None))
            elif child_kind == "file":
                c_sha = str(child_chosen["sha256"])
                c_blob = meta_dir / _BLOBS_DIR / c_sha
                if not os.path.isfile(fs_path(c_blob)):
                    raise ValueError(f"saved blob {c_sha} for {child_rel!r} ({choose}) is missing")
                to_create.append((child_rel, child_path, child_chosen, c_blob))
            else:
                raise ValueError(f"unsupported conflict entry for {child_rel!r}: {child_chosen!r}")
        if not to_create:
            return
        # Establish the transaction marker BEFORE the first child write so any crash or partial
        # undo failure is recorded and recoverable instead of silently dropped.
        tx_dir = _persist_tx_state()
        for child_rel, child_path, child_chosen, c_blob in to_create:
            if has_link_ancestor(copy_path, child_rel):
                raise ValueError(f"refusing to restore conflict entry through directory link: {child_rel}")
            child_fs = fs_path(child_path)
            _makedirs_tracked(child_path.parent)
            if has_link_ancestor(copy_path, child_rel):
                raise ValueError(f"refusing to restore conflict entry through directory link: {child_rel}")
            if child_chosen.get("kind") == "symlink":
                c_target = str(child_chosen["target"])
                child_rec: dict[str, Any] = {"rel": child_rel, "kind": "symlink", "target": c_target}
                tx_state["created_children"].append(child_rec)
                _persist_tx_state()
                try:
                    os.symlink(c_target, child_fs)
                except OSError as sym_exc:
                    tx_state["created_children"].remove(child_rec)
                    with contextlib.suppress(OSError):
                        _persist_tx_state()
                    if isinstance(sym_exc, FileExistsError) or not _is_definitely_absent(child_fs):
                        _validate_existing_child_type(child_rel, child_fs, "symlink")
                        continue
                    raise
                created_out.append((child_path, child_rec))
            else:
                assert c_blob is not None
                c_sha = str(child_chosen["sha256"])
                c_mode = int(child_chosen["mode"]) if "mode" in child_chosen else None
                tmp_fd, tmp_fs = tempfile.mkstemp(prefix=".nekopower-", suffix=".tmp", dir=fs_path(tx_dir))
                os.close(tmp_fd)
                try:
                    shutil.copyfile(fs_path(c_blob), tmp_fs)
                    if sys.platform != "win32" and c_mode is not None:
                        os.chmod(tmp_fs, c_mode)
                    tmp_st = os.lstat(tmp_fs)
                    child_rec = {
                        "rel": child_rel,
                        "kind": "file",
                        "sha256": c_sha,
                        "dev": tmp_st.st_dev,
                        "ino": tmp_st.st_ino,
                    }
                    if sys.platform != "win32":
                        child_rec["mode"] = stat.S_IMODE(c_mode) if c_mode is not None else 0o600
                    tx_state["created_children"].append(child_rec)
                    _persist_tx_state()
                    try:
                        try:
                            os.link(tmp_fs, child_fs)
                            created_out.append((child_path, child_rec))
                        except OSError as link_exc:
                            if isinstance(link_exc, FileExistsError) or not _is_definitely_absent(child_fs):
                                tx_state["created_children"].remove(child_rec)
                                with contextlib.suppress(OSError):
                                    _persist_tx_state()
                                _validate_existing_child_type(child_rel, child_fs, "file")
                                continue
                            if link_exc.errno == errno.EXDEV:
                                _sib_tmp, sib_fs = _allocate_exdev_sibling_tmp(child_path.parent)
                                try:
                                    shutil.copyfile(tmp_fs, sib_fs)
                                    if sys.platform != "win32" and c_mode is not None:
                                        os.chmod(sib_fs, c_mode)
                                    sib_st = os.lstat(sib_fs)
                                    child_rec["dev"] = sib_st.st_dev
                                    child_rec["ino"] = sib_st.st_ino
                                    _persist_tx_state()
                                    try:
                                        os.link(sib_fs, child_fs)
                                        created_out.append((child_path, child_rec))
                                    except OSError as sib_link_exc:
                                        if isinstance(sib_link_exc, FileExistsError) or not _is_definitely_absent(
                                            child_fs
                                        ):
                                            tx_state["created_children"].remove(child_rec)
                                            with contextlib.suppress(OSError):
                                                _persist_tx_state()
                                            _validate_existing_child_type(child_rel, child_fs, "file")
                                            continue
                                        _create_child_file_exclusive(
                                            tmp_fs, child_path, child_fs, c_mode, child_rel, child_rec, created_out
                                        )
                                finally:
                                    with contextlib.suppress(OSError):
                                        if not _is_definitely_absent(sib_fs):
                                            os.unlink(sib_fs)
                            else:
                                _create_child_file_exclusive(
                                    tmp_fs, child_path, child_fs, c_mode, child_rel, child_rec, created_out
                                )
                    except BaseException:
                        if not any(p == child_path for p, _ in created_out) and child_rec in tx_state["created_children"]:
                            tx_state["created_children"].remove(child_rec)
                            with contextlib.suppress(OSError):
                                _persist_tx_state()
                        raise
                finally:
                    with contextlib.suppress(OSError):
                        if not _is_definitely_absent(tmp_fs):
                            os.unlink(tmp_fs)

    try:
        if is_structural and info.get("conflict_copy") and chosen is None:
            # Choosing the directory side of a structural file-vs-dir clash keeps the directory and any
            # unowned user content in place, materializes any missing side children, removes the
            # competing file sidecar, and settles its structural descendants.
            if os.path.lexists(target) and (not os.path.isdir(target) or is_dir_link(target_path)):
                raise ValueError(f"cannot settle structural conflict: {norm_rel!r} is not a directory")
            _materialize_missing_children(structural_children, created_children)
            staged_sc = _stage_sidecar(info.get("conflict_copy"))
            if staged_sc is not None:
                staged_sidecars.append(staged_sc)
            to_pop.update(structural_children)
        elif chosen is None:
            if os.path.islink(target) or os.path.isfile(target):
                moved = _move_target_aside(allow_nonempty_dir=False)
                if moved is not None:
                    staged_backup, staged_backup_in_copy = moved
                    _prune_empty_parents(target_path.parent, stop_at=copy_path)
            staged_sc = _stage_sidecar(info.get("conflict_copy"))
            if staged_sc is not None:
                staged_sidecars.append(staged_sc)
        elif isinstance(chosen, dict) and chosen.get("kind") in ("symlink", "file"):
            # If replacing a structural directory with the competing file/symlink side, verify no
            # unowned files exist under that directory BEFORE moving anything aside.
            removable_children: list[str] = []
            if is_structural and info.get("conflict_copy") and os.path.isdir(target) and not is_dir_link(target_path):
                removable_children = [
                    child_rel
                    for child_rel in structural_children
                    if isinstance(versions.get(child_rel), dict) and versions[child_rel].get(choose) is None
                ]
                allowed_rel = set(removable_children)
                allowed_dirs = {up for child_rel in allowed_rel for up in _parents(child_rel)}
                stack: list[tuple[Path, str]] = [(target_path, norm_rel)]
                while stack:
                    cur_dir, cur_rel = stack.pop()
                    with os.scandir(fs_path(cur_dir)) as it:
                        for entry_it in it:
                            child_path = cur_dir / entry_it.name
                            child_rel = f"{cur_rel}/{entry_it.name}"
                            if entry_it.is_symlink() or is_dir_link(child_path):
                                if child_rel not in allowed_rel:
                                    raise ValueError(
                                        f"cannot replace directory {norm_rel!r} with a file while link {child_rel!r} exists"
                                    )
                            elif entry_it.is_dir(follow_symlinks=False):
                                if child_rel not in allowed_dirs:
                                    raise ValueError(
                                        f"cannot replace directory {norm_rel!r} with a file while subdirectory {child_rel!r} exists"
                                    )
                                stack.append((child_path, child_rel))
                            elif child_rel not in allowed_rel:
                                raise ValueError(
                                    f"cannot replace directory {norm_rel!r} with a file while unowned entry {child_rel!r} exists"
                                )

            allow_structural_dir = bool(is_structural and info.get("conflict_copy"))
            if chosen.get("kind") == "symlink":
                target_spec: dict[str, Any] = {"rel": norm_rel, "kind": "symlink", "target": str(chosen["target"])}
                _makedirs_tracked(target_path.parent)
                moved = _move_target_aside(allow_nonempty_dir=allow_structural_dir)
                if moved is not None:
                    staged_backup, staged_backup_in_copy = moved
                tx_state["created_target"] = target_spec
                _persist_tx_state()
                try:
                    os.symlink(str(chosen["target"]), target)
                except BaseException:
                    tx_state["created_target"] = None
                    with contextlib.suppress(OSError):
                        _persist_tx_state()
                    raise
                written_target_spec = target_spec
                replaced_target = True
            else:
                sha = str(chosen["sha256"])
                blob = meta_dir / _BLOBS_DIR / sha
                if not os.path.isfile(fs_path(blob)):
                    raise ValueError(f"saved blob {sha} for {norm_rel!r} ({choose}) is missing")
                target_mode = (
                    stat.S_IMODE(int(chosen["mode"]))
                    if (sys.platform != "win32" and "mode" in chosen)
                    else (0o600 if sys.platform != "win32" else None)
                )
                target_spec = {
                    "rel": norm_rel,
                    "kind": "file",
                    "sha256": sha,
                    **({"mode": target_mode} if target_mode is not None else {}),
                }
                _makedirs_tracked(target_path.parent)
                # Stage the replacement inside resolve_tx_dir (outside copy_path so it never enters
                # working-copy scans); only fall back to a journaled sibling temp on EXDEV.
                tx_dir = _persist_tx_state()
                tmp_fd, tmp_fs = tempfile.mkstemp(prefix=".nekopower-", suffix=".tmp", dir=fs_path(tx_dir))
                os.close(tmp_fd)
                try:
                    shutil.copyfile(fs_path(blob), tmp_fs)
                    if sys.platform != "win32" and "mode" in chosen:
                        os.chmod(tmp_fs, int(chosen["mode"]))
                    if os.path.lexists(target):
                        moved = _move_target_aside(allow_nonempty_dir=allow_structural_dir)
                        if moved is not None:
                            staged_backup, staged_backup_in_copy = moved
                    tmp_st = os.lstat(tmp_fs)
                    target_spec["dev"] = tmp_st.st_dev
                    target_spec["ino"] = tmp_st.st_ino
                    tx_state["created_target"] = target_spec
                    _persist_tx_state()
                    live_target_spec = dict(target_spec)

                    def _mark_target_created() -> None:
                        nonlocal replaced_target, written_target_spec
                        written_target_spec = live_target_spec
                        replaced_target = True

                    def _on_target_identified(dev: int, ino: int) -> None:
                        target_spec["dev"] = dev
                        target_spec["ino"] = ino
                        target_spec["streaming"] = True
                        live_target_spec["dev"] = dev
                        live_target_spec["ino"] = ino
                        _persist_tx_state()

                    def _create_target_exclusive() -> None:
                        try:
                            _write_file_exclusive_raw(
                                tmp_fs,
                                target,
                                int(chosen["mode"]) if "mode" in chosen else None,
                                live_target_spec,
                                _mark_target_created,
                                on_identified=_on_target_identified,
                            )
                            target_spec["streaming"] = False
                            _persist_tx_state()
                        except OSError as open_exc:
                            if not replaced_target and (
                                isinstance(open_exc, FileExistsError) or not _is_definitely_absent(target)
                            ):
                                raise FileExistsError(
                                    f"conflict target {norm_rel!r} appeared concurrently; refusing to overwrite"
                                ) from open_exc
                            raise

                    # Publish exclusively whether the target was initially absent or just moved aside,
                    # so a concurrent recreation at ``target`` is never silently overwritten.
                    try:
                        try:
                            os.link(tmp_fs, target)
                            _mark_target_created()
                        except OSError as link_exc:
                            if isinstance(link_exc, FileExistsError) or not _is_definitely_absent(target):
                                raise FileExistsError(
                                    f"conflict target {norm_rel!r} appeared concurrently; refusing to overwrite"
                                ) from link_exc
                            if link_exc.errno == errno.EXDEV:
                                _sibling_tmp, sib_fs = _allocate_exdev_sibling_tmp(target_path.parent)
                                try:
                                    shutil.copyfile(tmp_fs, sib_fs)
                                    if sys.platform != "win32" and "mode" in chosen:
                                        os.chmod(sib_fs, int(chosen["mode"]))
                                    sib_st = os.lstat(sib_fs)
                                    target_spec["dev"] = sib_st.st_dev
                                    target_spec["ino"] = sib_st.st_ino
                                    live_target_spec["dev"] = sib_st.st_dev
                                    live_target_spec["ino"] = sib_st.st_ino
                                    _persist_tx_state()
                                    try:
                                        os.link(sib_fs, target)
                                        _mark_target_created()
                                    except OSError as sib_link_exc:
                                        if isinstance(sib_link_exc, FileExistsError) or not _is_definitely_absent(
                                            target
                                        ):
                                            raise FileExistsError(
                                                f"conflict target {norm_rel!r} appeared concurrently; refusing to overwrite"
                                            ) from sib_link_exc
                                        _create_target_exclusive()
                                finally:
                                    with contextlib.suppress(OSError):
                                        if not _is_definitely_absent(sib_fs):
                                            os.unlink(sib_fs)
                            else:
                                _create_target_exclusive()
                    except BaseException:
                        if not replaced_target:
                            tx_state["created_target"] = None
                            with contextlib.suppress(OSError):
                                _persist_tx_state()
                        raise
                finally:
                    with contextlib.suppress(OSError):
                        if not _is_definitely_absent(tmp_fs):
                            os.unlink(tmp_fs)
            to_pop.update(removable_children)
            sidecars_to_stage: list[Any] = [info.get("conflict_copy")]
            if structural_parent:
                parent_info = entries.get(structural_parent)
                parent_versions = versions.get(structural_parent)
                if (
                    isinstance(parent_info, dict)
                    and isinstance(parent_versions, dict)
                    and parent_versions.get(choose) is None
                ):
                    siblings = [
                        sib_rel
                        for sib_rel, sib_info in sorted(entries.items())
                        if isinstance(sib_info, dict)
                        and sib_info.get("structural_parent") == structural_parent
                        and sib_rel != norm_rel
                    ]
                    _materialize_missing_children(siblings, created_children)
                    sidecars_to_stage.append(parent_info.get("conflict_copy"))
                    to_pop.add(structural_parent)
                    to_pop.update(siblings)
            for sc_rel in sidecars_to_stage:
                staged_sc = _stage_sidecar(sc_rel)
                if staged_sc is not None:
                    staged_sidecars.append(staged_sc)
        else:
            raise ValueError(f"unsupported conflict entry for {norm_rel!r}: {chosen!r}")

        for key in to_pop:
            entries.pop(key, None)
        if entries:
            _atomic_write_json(unresolved_file, {"entries": entries})
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(fs_path(unresolved_file))
    except BaseException as exc:
        rollback_failed = False
        for tmp_path in reversed(in_copy_temps):
            if not _cleanup_staged(tmp_path, in_copy=True):
                rollback_failed = True
                exc.add_note(f"conflict resolution rollback failed to remove temporary file {tmp_path}")
        if created_children:
            unremoved_children = _undo_created_children(created_children)
            if unremoved_children:
                rollback_failed = True
                tx_state["unremoved_children"] = unremoved_children
                exc.add_note(
                    f"conflict resolution rollback failed to remove newly created conflict children: {', '.join(unremoved_children)}"
                )
            else:
                tx_state["created_children"] = []
        if replaced_target:
            if has_link_ancestor(copy_path, norm_rel):
                rollback_failed = True
                exc.add_note(
                    f"conflict resolution rollback refused to remove target through directory link: {norm_rel}"
                )
            elif not _is_definitely_absent(target):
                if written_target_spec is None or not _matches_journaled_entry(target_path, written_target_spec):
                    rollback_failed = True
                    exc.add_note(
                        f"conflict resolution rollback preserved concurrent change at target {norm_rel}"
                    )
                else:
                    try:
                        if is_dir_link(target_path):
                            remove_dir_link(target_path)
                        elif os.path.islink(target) or os.path.isfile(target):
                            os.unlink(target)
                        else:
                            rollback_failed = True
                    except OSError as rb_err:
                        rollback_failed = True
                        exc.add_note(f"conflict resolution rollback failed to remove new target {norm_rel}: {rb_err}")
                    else:
                        if not _is_definitely_absent(target):
                            rollback_failed = True
                        else:
                            tx_state["created_target"] = None
            else:
                tx_state["created_target"] = None
        can_restore_target_backup = True
        if resolve_tx_dir is not None and (staged_backup is not None or replaced_target or created_children):
            try:
                _persist_tx_state()
            except OSError as rb_err:
                rollback_failed = True
                can_restore_target_backup = False
                exc.add_note(
                    f"conflict resolution rollback failed to persist cleared transaction state; backup kept: {rb_err}"
                )
        for orig_sc, staged_sc, _sc_in_copy in reversed(staged_sidecars):
            if not _restore_staged_path(orig_sc, staged_sc) and not _is_definitely_absent(fs_path(staged_sc)):
                rollback_failed = True
                exc.add_note(f"conflict resolution failed; sidecar backup kept at {staged_sc}")
        if staged_backup is not None:
            if not can_restore_target_backup:
                rollback_failed = True
                exc.add_note(f"conflict resolution failed; original target backup kept at {staged_backup}")
            elif not _restore_staged_path(target_path, staged_backup) and not _is_definitely_absent(
                fs_path(staged_backup)
            ):
                rollback_failed = True
                exc.add_note(f"conflict resolution failed; original target backup kept at {staged_backup}")
        if tx_state["created_dirs"]:
            failed_dirs = _prune_tracked_dirs(copy_path, tx_state["created_dirs"])
            tx_state["created_dirs"] = failed_dirs
            if failed_dirs:
                failed_rels = [rec["rel"] for rec in failed_dirs]
                tx_state["unremoved_dirs"] = failed_rels
                rollback_failed = True
                exc.add_note(
                    f"conflict resolution rollback failed to remove newly created directories: {', '.join(failed_rels)}"
                )
            else:
                tx_state.pop("unremoved_dirs", None)
        if resolve_tx_dir is not None:
            if rollback_failed:
                with contextlib.suppress(OSError):
                    _persist_tx_state("rollback_failed")
            else:
                marker = resolve_tx_dir / _ROLLBACK_INCOMPLETE_FILE
                with contextlib.suppress(OSError):
                    os.unlink(fs_path(marker))
                if _is_definitely_absent(fs_path(marker)):
                    with contextlib.suppress(OSError):
                        if resolve_tx_dir.exists():
                            remove_tree_safe(resolve_tx_dir)
        raise

    # Commit point reached: unresolved.json is durably updated.
    # Clean up any in-copy fallback backups/temps FIRST and verify they are confirmed absent before
    # clearing the incomplete-rollback guard so an unremovable in-copy artifact can never land.
    leftover_in_copy: list[str] = []
    for tmp_path in in_copy_temps:
        if not _cleanup_staged(tmp_path, in_copy=True):
            leftover_in_copy.append(str(tmp_path))
    if staged_backup is not None and staged_backup_in_copy:
        if not _cleanup_staged(staged_backup, in_copy=True):
            leftover_in_copy.append(str(staged_backup))
    for _orig_sc, staged_sc, sc_in_copy in staged_sidecars:
        if sc_in_copy and not _cleanup_staged(staged_sc, in_copy=True):
            leftover_in_copy.append(str(staged_sc))
    if leftover_in_copy:
        tx_state["leftover_in_copy"] = leftover_in_copy
        _persist_tx_state("cleanup_failed")
        raise OSError(
            f"conflict resolved, but failed to clean up temporary backup(s) inside the working copy: {', '.join(leftover_in_copy)}"
        )
    if resolve_tx_dir is not None:
        marker = resolve_tx_dir / _ROLLBACK_INCOMPLETE_FILE
        with contextlib.suppress(OSError):
            os.unlink(fs_path(marker))
    if staged_backup is not None and not staged_backup_in_copy:
        _cleanup_staged(staged_backup)
    for _orig_sc, staged_sc, sc_in_copy in staged_sidecars:
        if not sc_in_copy:
            _cleanup_staged(staged_sc)
    if resolve_tx_dir is not None and _is_definitely_absent(fs_path(resolve_tx_dir / _ROLLBACK_INCOMPLETE_FILE)):
        with contextlib.suppress(OSError):
            if resolve_tx_dir.exists():
                remove_tree_safe(resolve_tx_dir)
