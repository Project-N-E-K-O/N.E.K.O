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

"""Disk space inspection, retention settings, and cleanup for NekoPower.

Manages what accumulates under ``<data root>/nekopower/``:

* ``wt/<id>/``: git worktrees side sessions work in (tracked in the ledger or
  orphaned directories left behind on disk).
* ``task_agents/projects/<project>/sessions/<id>/work/``,
  ``task_agents/projects/<project>/work/``, and
  ``workspaces/_default/tasks/<dir>/``: host-owned working directories.
* ``task_agents/projects/<project>/sessions/<id>/{transcript.jsonl,system.json,outputs/}``:
  session records and spilled large tool outputs.
* ``task_agent_space/``, ``dsh/``, ``browser_profile/``: reported for overview
  and opened in the system file manager; never deleted from here.

Safety invariants:

1. No user-chosen directory outside ``<data root>/nekopower/task_agents``,
   ``<data root>/nekopower/workspaces/_default/tasks``, or
   ``<data root>/nekopower/wt`` is ever listed for cleanup or deleted.
2. Symlinks and Windows directory junctions are never traversed during
   measurement or deletion; deleting a link removes the link itself, never
   what it points to.
3. Active sessions, busy projects, active worktrees, and working directories
   still referenced by active projects or live sessions are never deleted.
4. Automatic cleanup during ``SpaceKeeper.tidy()`` uses two-reading clock-jump
   confirmation and checks file modification times so recently edited files
   are spared.
5. A file a task agent handed over (``handed_paths``) stays where it is when
   the ``outputs/`` or the working directory it lies in is cleaned, by hand or
   not. Those files are counted apart, and removed only when the user asks for
   that (``clean_transcripts("handed")``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shutil
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from nekopower.host.disk_space import disk_level
from nekopower.host.handed_paths import (
    NOTHING_HANDED,
    Handed,
    HandedPaths,
    HandedRecord,
    HandedSeen,
    is_handed,
    read_handed_paths,
)
from nekopower.host.journal.fulltext import JOURNAL_DIR_NAME
from nekopower.host.ledger import ACTIVE_STATUSES, TREE_STATES_LEFT
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    SYSTEM_SNAPSHOT_NAME,
    TRANSCRIPT_ARCHIVE_NAME,
    TRANSCRIPT_NAME,
    TRANSCRIPT_NAMES,
    HostPaths,
    safe_segment,
    worktree_name,
)

logger = logging.getLogger(__name__)

_FILE_VERSION = 1
_OUTPUTS_NAME = "outputs"
_WORK_NAME = "work"
_BUSY_SESSION_STATUSES: frozenset[str] = frozenset({"running", "waiting", "compacting"})
_WORK_DIRS_DUE_KEY = "work_dirs_due_until"
_WORK_DIRS_SEEN_KEY = "work_dirs_due_seen_at"
_WORKTREES_DUE_KEY = "worktrees_due_until"
_WORKTREES_SEEN_KEY = "worktrees_due_seen_at"
_MAX_CLEAN_IDS = 500


# -- filesystem safety helpers ------------------------------------------------


def _fs(path: Path) -> str:
    """Return a path string with the Windows long-path prefix when needed."""
    raw = os.path.abspath(str(path))
    if sys.platform != "win32" or raw.startswith("\\\\?\\"):
        return raw
    if raw.startswith("\\\\"):
        return "\\\\?\\UNC\\" + raw[2:]
    return "\\\\?\\" + raw


def _is_reparse_link(path: Path, st: os.stat_result | None = None) -> bool:
    """Return whether ``path`` is a symlink or a Windows junction/mount point."""
    try:
        info = st if st is not None else os.lstat(_fs(path))
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    if sys.platform == "win32":
        tag = getattr(info, "st_reparse_tag", 0)
        symlink_tag = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
        mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
        if tag in (symlink_tag, mount_tag):
            return True
    return False


def _classify_path_safety(target: Path, allowed_root: Path) -> str:
    """Classify ``target`` relative to ``allowed_root`` without following links.

    Returns:
    * ``"ok"`` when ``target`` exists, lies strictly inside ``allowed_root``,
      and neither ``allowed_root`` nor any component down to ``target`` is a
      symlink or Windows junction/mount point.
    * ``"missing"`` when ``target`` (or an intermediate directory) does not
      exist and every existing prefix from ``allowed_root`` downward is a
      regular directory (not a link).
    * ``"unsafe"`` when ``target`` escapes ``allowed_root``, equals
      ``allowed_root``, traverses a link/junction, or cannot be inspected.
    """
    abs_root = os.path.abspath(str(allowed_root))
    abs_target = os.path.abspath(str(target))
    norm_root = os.path.normcase(abs_root)
    norm_target = os.path.normcase(abs_target)
    prefix = norm_root if norm_root.endswith(os.sep) else norm_root + os.sep
    if norm_target == norm_root or not norm_target.startswith(prefix):
        return "unsafe"
    rel_str = abs_target[len(prefix) :]
    rel_parts = Path(rel_str).parts
    if not rel_parts or any(part in ("", ".", "..") for part in rel_parts):
        return "unsafe"

    cursor = Path(abs_root)
    try:
        root_st = os.lstat(_fs(cursor))
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unsafe"
    if _is_reparse_link(cursor, root_st) or not stat.S_ISDIR(root_st.st_mode):
        return "unsafe"

    for idx, part in enumerate(rel_parts):
        cursor = cursor / part
        try:
            st = os.lstat(_fs(cursor))
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unsafe"
        if _is_reparse_link(cursor, st):
            return "unsafe"
        if idx < len(rel_parts) - 1 and not stat.S_ISDIR(st.st_mode):
            return "unsafe"

    try:
        real_root = os.path.normcase(os.path.realpath(abs_root))
        real_parent = os.path.normcase(os.path.realpath(os.path.dirname(abs_target)))
        real_target = os.path.normcase(os.path.realpath(abs_target))
    except OSError:
        return "unsafe"
    if real_target == real_root:
        return "unsafe"
    real_prefix = real_root if real_root.endswith(os.sep) else real_root + os.sep
    if real_parent != real_root and not real_parent.startswith(real_prefix):
        return "unsafe"
    expected = os.path.normcase(os.path.join(real_parent, os.path.basename(abs_target)))
    return "ok" if real_target == expected else "unsafe"


def _is_link_or_escaped(target: Path, allowed_root: Path) -> bool:
    """Return True when ``target`` is missing, a link, traverses a link, or lies outside ``allowed_root``."""
    return _classify_path_safety(target, allowed_root) != "ok"


def _same_path(first: str | Path | None, second: str | Path | None) -> bool:
    if not first or not second:
        return False
    return os.path.normcase(os.path.normpath(str(first))) == os.path.normcase(os.path.normpath(str(second)))


def _path_aliases(path: str | Path | None) -> tuple[str, ...]:
    """Blocking: return normalized lexical and filesystem-resolved forms of ``path``."""
    if not path:
        return ()
    raw = str(path)
    lex = os.path.normcase(os.path.normpath(raw))
    try:
        real = os.path.normcase(os.path.normpath(os.path.realpath(raw)))
    except OSError:
        return (lex,)
    return (lex,) if real == lex else (lex, real)


def _ancestor_alias_set(paths: Iterable[str | Path | None]) -> frozenset[str]:
    """Blocking: return normalized lexical/resolved paths and all their ancestor directories."""
    ancestors: set[str] = set()
    for item in paths:
        if not item:
            continue
        for alias in _path_aliases(item):
            cur = alias
            while cur and cur not in ancestors:
                ancestors.add(cur)
                parent = os.path.dirname(cur)
                if not parent or parent == cur:
                    break
                cur = parent
    return frozenset(ancestors)


def _path_is_or_inside(child: str | Path | None, parent: str | Path | None) -> bool:
    """Return whether ``child`` equals ``parent`` or lies inside it (lexical or resolved aliases)."""
    if not child or not parent:
        return False
    c_lex = os.path.normcase(os.path.normpath(str(child)))
    p_lex = os.path.normcase(os.path.normpath(str(parent)))
    p_lex_prefix = p_lex if p_lex.endswith(os.sep) else p_lex + os.sep
    if c_lex == p_lex or c_lex.startswith(p_lex_prefix):
        return True
    child_forms = _path_aliases(child)
    parent_forms = _path_aliases(parent)
    for c in child_forms:
        for p in parent_forms:
            p_prefix = p if p.endswith(os.sep) else p + os.sep
            if c == p or c.startswith(p_prefix):
                return True
    return False


def _any_path_is_or_inside(children: Iterable[str | Path | None], parent: str | Path | None) -> bool:
    """Blocking: return whether any path in ``children`` equals or lies inside ``parent`` (lexical or resolved)."""
    parent_forms = _path_aliases(parent)
    if not parent_forms:
        return False
    parent_prefixes = tuple((p, p if p.endswith(os.sep) else p + os.sep) for p in parent_forms)
    for child in children:
        if not child:
            continue
        for c in _path_aliases(child):
            for p, p_prefix in parent_prefixes:
                if c == p or c.startswith(p_prefix):
                    return True
    return False


@dataclass(frozen=True, slots=True)
class DirStats:
    """Measured size and metadata of one directory without following links."""

    exists: bool
    bytes: int
    whole: bool
    file_count: int
    newest_mtime: float | None
    # Of these files, the ones that were handed over: they stay when the directory is cleaned.
    handed_count: int = 0
    handed_bytes: int = 0

    @property
    def only_handed(self) -> bool:
        """Whether nothing is left to clean: there are files, and all of them were handed over."""
        return self.whole and 0 < self.file_count == self.handed_count


def measure_dir(
    path: Path, deadline: float, *, skip_names: frozenset[str] = frozenset(), handed: Handed = NOTHING_HANDED
) -> DirStats:
    """Blocking: measure ``path`` up to ``deadline`` without following symlinks or junctions."""
    try:
        root_stat = os.lstat(_fs(path))
    except FileNotFoundError:
        return DirStats(exists=False, bytes=0, whole=True, file_count=0, newest_mtime=None)
    except OSError:
        return DirStats(exists=False, bytes=0, whole=False, file_count=0, newest_mtime=None)
    if _is_reparse_link(path, root_stat) or not stat.S_ISDIR(root_stat.st_mode):
        return DirStats(exists=False, bytes=0, whole=True, file_count=0, newest_mtime=None)

    total = 0
    files = 0
    handed_bytes = handed_count = 0
    newest = float(root_stat.st_mtime)
    whole = True
    stack: list[Path] = [path]
    while stack:
        if time.monotonic() > deadline:
            whole = False
            break
        current = stack.pop()
        try:
            with os.scandir(_fs(current)) as entries:
                for entry in entries:
                    if time.monotonic() > deadline:
                        whole = False
                        break
                    if entry.name in skip_names:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        whole = False
                        continue
                    if st.st_mtime > newest:
                        newest = float(st.st_mtime)
                    child_path = current / entry.name
                    if _is_reparse_link(child_path, st):
                        files += 1
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(child_path)
                    else:
                        files += 1
                        total += int(st.st_size)
                        if stat.S_ISREG(st.st_mode) and is_handed(child_path, path, handed):
                            handed_count += 1
                            handed_bytes += int(st.st_size)
        except OSError:
            whole = False
    return DirStats(
        exists=True,
        bytes=total,
        whole=whole,
        file_count=files,
        newest_mtime=newest,
        handed_count=handed_count,
        handed_bytes=handed_bytes,
    )


def newest_mtime_of(
    path: Path, budget_seconds: float = 0.25, *, skip_git: bool = False
) -> tuple[float | None, bool]:
    """Blocking: return ``(newest_mtime, scan_complete)`` for ``path`` within ``budget_seconds``.

    ``scan_complete`` is False whenever the scan timed out or hit unreadable
    entries; callers performing automatic cleanup must refuse to delete when
    ``scan_complete`` is False so recently edited nested files are never lost.
    """
    skip = frozenset({".git"}) if skip_git else frozenset()
    stats = measure_dir(path, time.monotonic() + budget_seconds, skip_names=skip)
    if not stats.exists:
        return None, stats.whole
    return stats.newest_mtime, stats.whole


def _clear_readonly(fs_path: str) -> None:
    with contextlib.suppress(OSError):
        os.chmod(fs_path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)


def remove_dir_safely(
    target: Path,
    allowed_root: Path,
    *,
    should_abort: Callable[[], bool] | None = None,
    op_lock: threading.Lock | None = None,
    handed: Handed = NOTHING_HANDED,
) -> tuple[bool, int]:
    """Blocking: recursively remove ``target`` inside ``allowed_root`` without following links.

    Returns ``(removed, freed_bytes)``. ``removed`` is True when ``target`` no
    longer exists on disk; False when some entry could not be deleted (e.g.
    held open by another process on Windows) or ``should_abort()`` fired.
    When ``op_lock`` is provided, each destructive unlink/rmdir re-checks
    ``should_abort()`` and performs the removal under ``op_lock`` so concurrent
    veto publishers sharing the same lock cannot race with entry deletion.
    What of ``target`` was ``handed`` over is left where it is, with the
    directories it is in, and ``removed`` is True when all the rest is gone.
    (A link is never one of those files, whatever it leads to.)
    Raises ``ValueError`` when ``target`` is a link or lies outside ``allowed_root``.
    """
    safety = _classify_path_safety(target, allowed_root)
    if safety == "missing":
        return True, 0
    if safety != "ok":
        raise ValueError("unsafe_path")
    if should_abort is not None and should_abort():
        return False, 0

    lock_cm: Any = op_lock if op_lock is not None else contextlib.nullcontext()
    freed = 0
    failed = False
    # The directories something stays in, with all that they are in.
    staying: set[Path] = set()

    stack: list[tuple[Path, bool]] = [(target, False)]
    while stack:
        if should_abort is not None and should_abort():
            return False, freed
        directory, visited = stack.pop()
        fs_dir = _fs(directory)
        if visited:
            if directory in staying:
                continue
            with lock_cm:
                if should_abort is not None and should_abort():
                    return False, freed
                try:
                    os.rmdir(fs_dir)
                except FileNotFoundError:
                    # Directory already removed concurrently.
                    pass
                except OSError:
                    _clear_readonly(fs_dir)
                    try:
                        os.rmdir(fs_dir)
                    except FileNotFoundError:
                        # Directory disappeared while clearing read-only bit.
                        pass
                    except OSError:
                        failed = True
            continue
        try:
            with os.scandir(fs_dir) as entries:
                items = list(entries)
        except FileNotFoundError:
            continue
        except OSError:
            failed = True
            continue
        stack.append((directory, True))
        for entry in items:
            if should_abort is not None and should_abort():
                return False, freed
            child = directory / entry.name
            fs_child = _fs(child)
            try:
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                failed = True
                continue
            is_link = _is_reparse_link(child, st)
            if handed and not is_link and stat.S_ISREG(st.st_mode) and is_handed(child, target, handed):
                staying.update(each for each in (directory, *directory.parents) if each == target or target in each.parents)
                continue
            if is_link:
                # Never descend into symlinks or Windows junctions: remove only the link itself,
                # and never chmod a link (which follows links and mutates external targets).
                with lock_cm:
                    if should_abort is not None and should_abort():
                        return False, freed
                    try:
                        if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                            os.rmdir(fs_child)
                        else:
                            os.unlink(fs_child)
                    except FileNotFoundError:
                        # Link already disappeared concurrently.
                        pass
                    except OSError:
                        failed = True
                continue
            if stat.S_ISDIR(st.st_mode):
                stack.append((child, False))
            else:
                size = int(st.st_size)
                with lock_cm:
                    if should_abort is not None and should_abort():
                        return False, freed
                    try:
                        os.unlink(fs_child)
                        freed += size
                    except FileNotFoundError:
                        # File already removed concurrently.
                        pass
                    except OSError:
                        _clear_readonly(fs_child)
                        try:
                            os.unlink(fs_child)
                            freed += size
                        except FileNotFoundError:
                            # File disappeared while clearing read-only bit.
                            pass
                        except OSError:
                            failed = True

    still_there = target not in staying and os.path.lexists(_fs(target))
    return (not still_there and not failed), freed


def _each_handed(directory: Path, handed: Handed) -> Iterable[tuple[Any, tuple[str, ...], Path, int]]:
    """Blocking: yield the files handed over that are in a directory still, each as ``handed`` has it, with its path and size.

    The rest of the directory is not gone through. One file that is on record
    by two spellings of its one name is yielded once. A file that has several
    names (hard links) is yielded by each: they are taken away one by one.
    """
    known: set[tuple[int, int]] = set()
    for called, parts in handed.items():
        path = directory.joinpath(*parts)
        if ".." in parts:
            # None is on record so: it would lead out of a directory that is taken away with the last file in it.
            continue
        if _classify_path_safety(path, directory) != "ok":
            continue
        try:
            st = os.lstat(_fs(path))
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) in known:
            continue
        if st.st_ino and st.st_nlink == 1:
            known.add((st.st_dev, st.st_ino))
        yield called, parts, path, int(st.st_size)


def handed_there(directory: Path, handed: Handed) -> tuple[int, int]:
    """Blocking: return how many of the files handed over are in a directory still, and their size."""
    sizes = [size for *_which, size in _each_handed(directory, handed)]
    return len(sizes), sum(sizes)


def remove_handed(
    directory: Path,
    allowed_root: Path,
    handed: Handed,
    *,
    should_abort: Callable[[], bool] | None = None,
    op_lock: threading.Lock | None = None,
) -> tuple[int, int, int]:
    """Blocking: remove the files handed over that are in a directory, those very files, and nothing else.

    Returns ``(removed, left, freed_bytes)``. The directories that has emptied
    go with them. ``should_abort``, ``op_lock`` and the ``ValueError`` are as
    with ``remove_dir_safely``.
    """
    safety = _classify_path_safety(directory, allowed_root)
    if safety == "missing":
        return 0, 0, 0
    if safety != "ok":
        raise ValueError("unsafe_path")
    removed = left = freed = 0
    for _called, parts, path, size in list(_each_handed(directory, handed)):
        with op_lock if op_lock is not None else contextlib.nullcontext():
            if should_abort is not None and should_abort():
                left += 1
                continue
            try:
                os.unlink(_fs(path))
            except FileNotFoundError:
                # It went meanwhile, or by another spelling of its name just now.
                continue
            except OSError:
                _clear_readonly(_fs(path))
                try:
                    os.unlink(_fs(path))
                except OSError:
                    left += 1
                    continue
            removed += 1
            freed += size
            for each in list(path.parents)[: len(parts)]:
                try:
                    os.rmdir(_fs(each))
                except OSError:
                    # There is something else in it.
                    break
    return removed, left, freed


def nothing_but_handed(directory: Path, handed: Handed) -> bool:
    """Blocking: whether there are files in a directory and all of them were handed over; False where that cannot be told."""
    return measure_dir(directory, math.inf, handed=handed).only_handed


def _what_cleaning_takes(stats: DirStats) -> dict[str, Any]:
    """Return the figures of a working directory as the page lists it: of what cleaning it removes, so without what was handed over."""
    return {
        "bytes": stats.bytes - stats.handed_bytes,
        "bytes_whole": stats.whole,
        "file_count": stats.file_count - stats.handed_count,
    }


def _prune_empty_parents(session_dir: Path, projects_root: Path) -> None:
    """Blocking: remove ``session_dir`` (and empty ``sessions/`` parent) if completely empty."""
    for candidate in (session_dir, session_dir.parent):
        try:
            if _is_link_or_escaped(candidate, projects_root):
                return
            os.rmdir(_fs(candidate))
        except OSError:
            return


def _disk_usage_of(path: Path) -> dict[str, int] | None:
    probe = Path(os.path.abspath(str(path)))
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None
    return {"total": int(usage.total), "used": int(usage.used), "free": int(usage.free)}


def _finite_number(value: Any) -> float | None:
    """Convert ``value`` to a finite float, returning None for bools, non-numbers, NaN/inf, or huge ints."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except (OverflowError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _confirmed_cutoff(
    state: dict[str, Any],
    now: float,
    due: float,
    *,
    until_key: str,
    seen_key: str,
) -> tuple[float | None, bool]:
    """Two-reading clock-jump confirmation matching ``SpaceKeeper._confirmed_line``."""
    from config.nekopower_settings import SPACE_UPKEEP_INTERVAL_SECONDS

    noted = _finite_number(state.get(until_key))
    seen_at = _finite_number(state.get(seen_key))
    if noted is None or seen_at is None:
        return None, True
    if seen_at > now:
        return None, True
    if seen_at > now - SPACE_UPKEEP_INTERVAL_SECONDS:
        return None, False
    return min(noted, due), True


# -- retention settings store -------------------------------------------------


def _default_settings() -> dict[str, Any]:
    from config.nekopower_settings import SPACE_WORK_DIR_KEPT_DAYS, SPACE_WORKTREE_KEPT_DAYS

    return {
        "auto_clean_work_dirs": True,
        "work_dir_kept_days": int(SPACE_WORK_DIR_KEPT_DAYS),
        "auto_clean_worktrees": True,
        "worktree_kept_days": int(SPACE_WORKTREE_KEPT_DAYS),
    }


def _days_bounds() -> tuple[int, int]:
    from config.nekopower_settings import STORAGE_RETENTION_MAX_DAYS, STORAGE_RETENTION_MIN_DAYS

    return int(STORAGE_RETENTION_MIN_DAYS), int(STORAGE_RETENTION_MAX_DAYS)


def _valid_days(value: Any) -> bool:
    least, most = _days_bounds()
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


def _note_write_failed(writing: "asyncio.Future[dict[str, Any]]") -> None:
    if not writing.cancelled() and writing.exception() is not None:
        logger.warning("writing the storage settings failed: %s", type(writing.exception()).__name__)


def _safe_unreadable_settings() -> dict[str, Any]:
    """Fail-closed settings used when ``storage.json`` exists but cannot be read."""
    values = _default_settings()
    values["auto_clean_work_dirs"] = False
    values["auto_clean_worktrees"] = False
    return values


class StorageSettingsStore:
    """User-configured automatic cleanup settings kept in ``storage.json``."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        self._path_source = path
        self._lock = asyncio.Lock()
        # Atomic snapshot pairing the normalized storage.json path with its loaded values.
        self._kept: tuple[str, dict[str, Any]] | None = None

    def _path(self) -> Path:
        source = self._path_source
        return Path(source() if callable(source) else source)

    @staticmethod
    def _norm_path(path: Path) -> str:
        return os.path.normcase(os.path.normpath(str(path)))

    def _read_disk(self, path: Path | None = None) -> tuple[dict[str, Any], bool]:
        """Blocking: return ``(values, readable)``; ``readable`` is False on read/parse error."""
        found = _default_settings()
        target_path = self._path() if path is None else path
        try:
            raw = json.loads(target_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return found, True
        except (OSError, ValueError, RecursionError) as exc:
            logger.warning(
                "storage settings cannot be read (%s); automatic cleanup disabled until readable",
                type(exc).__name__,
            )
            return _safe_unreadable_settings(), False
        if not isinstance(raw, dict):
            logger.warning("storage settings file does not contain a JSON object; automatic cleanup disabled")
            return _safe_unreadable_settings(), False
        if isinstance(raw.get("auto_clean_work_dirs"), bool):
            found["auto_clean_work_dirs"] = raw["auto_clean_work_dirs"]
        if _valid_days(raw.get("work_dir_kept_days")):
            found["work_dir_kept_days"] = int(raw["work_dir_kept_days"])
        if isinstance(raw.get("auto_clean_worktrees"), bool):
            found["auto_clean_worktrees"] = raw["auto_clean_worktrees"]
        if _valid_days(raw.get("worktree_kept_days")):
            found["worktree_kept_days"] = int(raw["worktree_kept_days"])
        return found, True

    def _write(self, values: dict[str, Any], path: Path) -> None:
        from utils.file_utils import atomic_write_json

        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"version": _FILE_VERSION, **values})

    async def get(self) -> dict[str, Any]:
        """Return the active settings dictionary.

        When ``storage.json`` exists but cannot be read, returns fail-closed
        settings with automatic cleanup disabled and does not cache them so
        subsequent calls re-read once the file recovers.
        """
        snapshot = self._kept
        current_path = self._path()
        norm_path = self._norm_path(current_path)
        if snapshot is not None and snapshot[0] == norm_path:
            return dict(snapshot[1])
        async with self._lock:
            current_path = self._path()
            norm_path = self._norm_path(current_path)
            snapshot = self._kept
            if snapshot is not None and snapshot[0] == norm_path:
                return dict(snapshot[1])
            values, readable = await asyncio.to_thread(self._read_disk, current_path)
            if readable:
                self._kept = (norm_path, dict(values))
            elif snapshot is not None and snapshot[0] != norm_path:
                self._kept = None
            return dict(values)

    async def describe(self) -> dict[str, Any]:
        """Return settings with defaults, bounds, and transcript retention for the UI."""
        from config.nekopower_settings import SPACE_TRANSCRIPT_KEPT_SECONDS

        values = await self.get()
        least, most = _days_bounds()
        return {
            **values,
            "transcript_kept_days": max(1, round(SPACE_TRANSCRIPT_KEPT_SECONDS / 86400.0)),
            "min_days": least,
            "max_days": most,
            "defaults": _default_settings(),
        }

    async def put(
        self,
        *,
        auto_clean_work_dirs: Any = None,
        work_dir_kept_days: Any = None,
        auto_clean_worktrees: Any = None,
        worktree_kept_days: Any = None,
    ) -> dict[str, Any]:
        """Update any provided fields and persist them atomically."""
        if auto_clean_work_dirs is not None and not isinstance(auto_clean_work_dirs, bool):
            raise ValueError("bad_flag")
        if auto_clean_worktrees is not None and not isinstance(auto_clean_worktrees, bool):
            raise ValueError("bad_flag")
        if work_dir_kept_days is not None and not _valid_days(work_dir_kept_days):
            raise ValueError("out_of_range")
        if worktree_kept_days is not None and not _valid_days(worktree_kept_days):
            raise ValueError("out_of_range")
        writing = asyncio.ensure_future(
            self._put(auto_clean_work_dirs, work_dir_kept_days, auto_clean_worktrees, worktree_kept_days)
        )
        writing.add_done_callback(_note_write_failed)
        await asyncio.shield(writing)
        return await self.describe()

    async def _put(
        self,
        auto_clean_work_dirs: bool | None,
        work_dir_kept_days: int | None,
        auto_clean_worktrees: bool | None,
        worktree_kept_days: int | None,
    ) -> dict[str, Any]:
        async with self._lock:
            current_path = self._path()
            norm_path = self._norm_path(current_path)
            # Always base saves on current on-disk contents; refuse to overwrite an unreadable file
            # and invalidate any previously cached settings for this path so auto-clean fails closed.
            values, readable = await asyncio.to_thread(self._read_disk, current_path)
            if not readable:
                self._kept = None
                raise OSError("storage settings file is unreadable")
            if auto_clean_work_dirs is not None:
                values["auto_clean_work_dirs"] = auto_clean_work_dirs
            if work_dir_kept_days is not None:
                values["work_dir_kept_days"] = int(work_dir_kept_days)
            if auto_clean_worktrees is not None:
                values["auto_clean_worktrees"] = auto_clean_worktrees
            if worktree_kept_days is not None:
                values["worktree_kept_days"] = int(worktree_kept_days)
            await asyncio.to_thread(self._write, values, current_path)
            self._kept = (norm_path, dict(values))
            return dict(values)

    def allows_auto_clean(self, target: str, kept_days: int) -> bool:
        """Synchronously check whether the cached settings still allow auto-clean at ``kept_days``."""
        snapshot = self._kept
        if snapshot is None:
            return False
        kept_path, kept = snapshot
        if self._norm_path(self._path()) != kept_path:
            return False
        if target == "work_dirs":
            return bool(kept.get("auto_clean_work_dirs")) and int(kept.get("work_dir_kept_days", -1)) == kept_days
        return bool(kept.get("auto_clean_worktrees")) and int(kept.get("worktree_kept_days", -1)) == kept_days


# -- work dir id encoding -----------------------------------------------------


def parse_work_dir_id(item_id: Any) -> tuple[str, str, str | None]:
    """Parse and validate a work_dir item id into ``(scope, project, session_id)``.

    Accepted forms:
    * ``session:<project>/<session_id>``
    * ``project:<project>``
    * ``task:<dir_name>`` (ad-hoc working directory under ``workspaces/_default/tasks/``)

    Raises ``ValueError`` for anything else or any unsafe path segment.
    """
    if not isinstance(item_id, str) or not item_id:
        raise ValueError("bad_work_dir")
    if item_id.startswith("session:"):
        rest = item_id[len("session:") :]
        if "/" not in rest:
            raise ValueError("bad_work_dir")
        project, session_id = rest.split("/", 1)
        if "/" in session_id:
            raise ValueError("bad_work_dir")
        return "session", safe_segment(project, "project"), safe_segment(session_id, "session id")
    if item_id.startswith("project:"):
        project = item_id[len("project:") :]
        if "/" in project:
            raise ValueError("bad_work_dir")
        return "project", safe_segment(project, "project"), None
    if item_id.startswith("task:"):
        dir_name = item_id[len("task:") :]
        if "/" in dir_name:
            raise ValueError("bad_work_dir")
        return "task", DEFAULT_PROJECT, safe_segment(dir_name, "task workdir")
    raise ValueError("bad_work_dir")


def format_work_dir_id(scope: str, project: str, session_id: str | None = None) -> str:
    if scope == "session":
        assert session_id is not None
        return f"session:{project}/{session_id}"
    if scope == "task":
        assert session_id is not None
        return f"task:{session_id}"
    return f"project:{project}"


# -- main storage manager -----------------------------------------------------


class _SessionWorkdirIndex:
    """In-memory batch index mapping normalized directory prefixes and projects to session IDs."""

    def __init__(self) -> None:
        self.max_rowid: int = 0
        self._by_prefix: dict[str, set[str]] = {}
        self._by_project: dict[str, set[str]] = {}

    def add(self, rowid: int, sid: str, project: str | None, workdir: str | None) -> None:
        if rowid > self.max_rowid:
            self.max_rowid = rowid
        if project is not None:
            self._by_project.setdefault(project, set()).add(sid)
        if workdir:
            for form in _path_aliases(workdir):
                cur = form
                while True:
                    self._by_prefix.setdefault(cur, set()).add(sid)
                    parent = os.path.dirname(cur)
                    if not parent or parent == cur:
                        break
                    cur = parent

    def matching_workdir(self, norm_target: str | Path) -> set[str]:
        found: set[str] = set()
        for form in _path_aliases(norm_target):
            found.update(self._by_prefix.get(form, ()))
        return found

    def matching_project(self, project: str) -> set[str]:
        return set(self._by_project.get(project, ()))


class StorageManager:
    """Inspects and cleans disk space owned by the NekoPower host."""

    def __init__(
        self,
        *,
        paths: HostPaths,
        ledger: Any,
        space: Any,
        task_agents: Any,
        project_lock: asyncio.Lock,
        project_busy: Callable[[str], Awaitable[str | None]],
        places: Callable[[], list[dict[str, Any]]],
        space_keeper: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._paths = paths
        self._ledger = ledger
        self._space = space
        self._task_agents = task_agents
        self._project_lock = project_lock
        self._project_busy = project_busy
        self._places = places
        self._space_keeper = space_keeper
        self._clock = clock
        self.settings = StorageSettingsStore(paths.storage_json)

    def attach_space_keeper(self, space_keeper: Any) -> None:
        self._space_keeper = space_keeper

    # -- references & busy checks -----------------------------------------

    async def _read_projects_checked(
        self, *, include_archived: bool, under_write_lock: bool = False
    ) -> tuple[dict[str, Any], set[str] | None, bool]:
        """Read projects while verifying active directory enumeration and every ``project.json``.

        ``TaskAgentSpace.list_projects()`` returns an empty list when
        ``projects/`` cannot be enumerated and stub records with ``workdir=None``
        when an individual ``project.json`` fails to read. Using
        ``list_projects_checked()`` (plus checking space root reachability via
        ``os.stat``) lets cleanup fail closed on any unreadable project listing
        or record.
        """
        projects_by_name: dict[str, Any] = {}
        active_project_workdirs: set[str] = set()

        def _check_space_root() -> str:
            root = self._paths.space().root
            try:
                st = os.stat(_fs(root))
            except FileNotFoundError:
                return "missing"
            except OSError:
                return "error"
            return "dir" if stat.S_ISDIR(st.st_mode) else "error"

        list_checked = getattr(self._space, "list_projects_checked", None)
        root_state = await asyncio.to_thread(_check_space_root)
        if root_state == "missing" and not (under_write_lock and callable(list_checked)):
            return projects_by_name, active_project_workdirs, True
        if root_state not in ("dir", "missing"):
            logger.warning("task agent space root is unreadable; failing closed for storage cleanup")
            return projects_by_name, None, False

        projects_readable = True
        if callable(list_checked):
            try:
                if under_write_lock:
                    try:
                        listed, projects_readable = await list_checked(
                            include_archived=include_archived, under_write_lock=True
                        )
                    except TypeError:
                        listed, projects_readable = await list_checked(include_archived=include_archived)
                else:
                    listed, projects_readable = await list_checked(include_archived=include_archived)
            except OSError:
                logger.warning("listing projects for storage check failed", exc_info=True)
                return projects_by_name, None, False
        else:
            def _probe_projects_dir() -> bool:
                pdir = self._paths.space().projects_dir()
                try:
                    list(pdir.iterdir())
                except FileNotFoundError:
                    return True
                except OSError:
                    return False
                return True

            if not await asyncio.to_thread(_probe_projects_dir):
                logger.warning("enumerating active projects directory failed; failing closed for storage cleanup")
                return projects_by_name, None, False
            try:
                listed = await self._space.list_projects(include_archived=include_archived)
            except OSError:
                logger.warning("listing projects for storage check failed", exc_info=True)
                return projects_by_name, None, False
            read_project = getattr(self._space, "read_project", None)
            if callable(read_project):
                verified: list[Any] = []
                for proj in listed:
                    if proj.archive_year is not None:
                        verified.append(proj)
                        continue
                    try:
                        checked, ok = await read_project(proj.name)
                    except OSError:
                        projects_readable = False
                        logger.warning("reading project %s for storage check failed", proj.name, exc_info=True)
                        continue
                    if not ok:
                        projects_readable = False
                        logger.warning("project %s record is unreadable; failing closed for storage cleanup", proj.name)
                        continue
                    if checked is not None:
                        verified.append(checked)
                listed = verified

        for proj in listed:
            if proj.archive_year is None:
                projects_by_name[proj.name] = proj
                if proj.workdir:
                    active_project_workdirs.update(self._project_workdir_refs(proj.workdir))
                for prior_wd in getattr(proj, "prior_workdirs", ()) or ():
                    if prior_wd:
                        active_project_workdirs.update(self._project_workdir_refs(prior_wd))
            elif proj.name not in projects_by_name:
                projects_by_name[proj.name] = proj
        if not projects_readable:
            logger.warning("one or more active project records could not be read; failing closed for storage cleanup")
        return projects_by_name, (active_project_workdirs if projects_readable else None), projects_readable

    def _project_workdir_refs(self, raw_workdir: str) -> tuple[str, ...]:
        """Return normalized original and data-root-relocated forms of a project workdir reference."""
        refs: list[str] = [os.path.normcase(os.path.normpath(raw_workdir))]
        parts = Path(raw_workdir).parts
        lower_parts = tuple(part.lower() for part in parts)
        rel_suffix: tuple[str, ...] | None = None
        for idx in range(len(lower_parts) - 3, -1, -1):
            if lower_parts[idx : idx + 3] == ("workspaces", "_default", "tasks") and len(parts) > idx + 3:
                rel_suffix = parts[idx:]
                break
        if rel_suffix is None:
            for idx in range(len(lower_parts) - 2, -1, -1):
                if lower_parts[idx : idx + 2] == ("task_agents", "projects") and len(parts) > idx + 2:
                    rel_suffix = parts[idx:]
                    break
        if rel_suffix is not None and not any(seg in ("", ".", "..") for seg in rel_suffix):
            relocated = os.path.normcase(os.path.normpath(str(self._paths.root().joinpath(*rel_suffix))))
            if relocated not in refs:
                refs.append(relocated)
        return tuple(refs)

    async def _ledger_snapshot(
        self,
    ) -> tuple[
        dict[str, Any],
        dict[str, tuple[str, float, str, str | None, str | None, str | None, str | None]],
        set[str],
        set[str],
        set[str],
        dict[str, Any],
        list[Any],
        bool,
        bool,
    ]:
        """Read sessions, untruncated session metadata, live workdirs, projects, and trees in one pass."""
        sessions_by_id: dict[str, Any] = {}
        all_sessions_meta: dict[str, tuple[str, float, str, str | None, str | None, str | None, str | None]] = {}
        active_sessions: set[str] = set()
        live_workdirs: set[str] = set()

        has_ledger = await asyncio.to_thread(self._paths.ledger_db().is_file)
        if has_ledger:
            all_sessions = await self._ledger.find_sessions(limit=10_000, commissions_each=1)
            for row in all_sessions:
                sessions_by_id[row.session.id] = row
            meta_rows = await self._ledger.run(
                lambda conn: [
                    (
                        str(r["id"]),
                        str(r["project"]) if r["project"] is not None else None,
                        str(r["status"]),
                        float(r["last_active_at"] or 0.0),
                        str(r["kind"] or ""),
                        str(r["forked_from"]) if r["forked_from"] is not None else None,
                        str(r["workdir"]) if r["workdir"] is not None else None,
                        str(r["session_dir"]) if r["session_dir"] is not None else None,
                    )
                    for r in conn.execute(
                        "SELECT id, project, status, last_active_at, kind, forked_from, workdir, session_dir FROM sessions"
                    ).fetchall()
                ]
            )
            busy_wd_entries: list[tuple[str, str | None, str | None, str | None, str | None]] = []
            for sid, project, status, last_active_at, kind, forked_from, workdir, session_dir in meta_rows:
                all_sessions_meta[sid] = (status, last_active_at, kind, forked_from, project, workdir, session_dir)
                if status in _BUSY_SESSION_STATUSES or self._task_agents._in_use(sid):
                    active_sessions.add(sid)
                    if workdir:
                        busy_wd_entries.append((sid, kind, project, workdir, session_dir))
            for comm_sid, comm_workdir, comm_session_workdir in await self._active_commission_refs():
                if comm_sid:
                    active_sessions.add(comm_sid)
                smeta = all_sessions_meta.get(comm_sid) if comm_sid else None
                for raw_wd in (comm_workdir, comm_session_workdir):
                    if not raw_wd:
                        continue
                    if comm_sid and smeta is not None:
                        busy_wd_entries.append((comm_sid, smeta[2], smeta[4], raw_wd, smeta[6]))
                    else:
                        live_workdirs.add(os.path.normcase(os.path.normpath(raw_wd)))
            if busy_wd_entries:
                live_workdirs.update(await self._collect_effective_workdirs(busy_wd_entries))
            trees = await self._ledger.trees()
            for row in trees:
                for backing in (row.repo_root, row.project_dir, row.path, row.workdir):
                    if backing:
                        live_workdirs.add(os.path.normcase(os.path.normpath(backing)))
        else:
            trees = []

        for starting_entry in getattr(self._task_agents, "_starting_workdirs", {}).values():
            starting_list = starting_entry if isinstance(starting_entry, tuple) else (starting_entry,)
            for starting_wd in starting_list:
                if starting_wd:
                    live_workdirs.add(os.path.normcase(os.path.normpath(starting_wd)))

        projects_by_name, maybe_proj_workdirs, projects_readable = await self._read_projects_checked(
            include_archived=True
        )
        active_project_workdirs = maybe_proj_workdirs if maybe_proj_workdirs is not None else set()

        return (
            sessions_by_id,
            all_sessions_meta,
            active_sessions,
            live_workdirs,
            active_project_workdirs,
            projects_by_name,
            trees,
            has_ledger,
            projects_readable,
        )

    def _effective_session_workdirs(
        self,
        sid: str,
        *,
        kind: str | None,
        project: str | None,
        workdir: str | None,
        session_dir: str | None,
    ) -> tuple[str, ...]:
        """Return recorded plus relocated effective workdirs for a session (matching ``_workdir_of``)."""
        if not workdir:
            return ()
        paths: list[str] = [workdir]
        recorded = Path(session_dir) if session_dir else None
        if recorded is None:
            return tuple(paths)
        resolver = getattr(self._space_keeper, "_session_dir_of", None) or getattr(
            self._task_agents, "_session_dir_of", None
        )
        resolved: Path | None = None
        if callable(resolver):
            try:
                stub = SimpleNamespace(
                    id=sid,
                    kind=kind or "single",
                    project=project,
                    workdir=workdir,
                    session_dir=session_dir,
                )
                resolved = Path(resolver(stub))
            except (OSError, ValueError):
                resolved = None
        if resolved is None:
            return tuple(paths)
        if os.path.normcase(os.path.normpath(str(resolved))) == os.path.normcase(os.path.normpath(str(recorded))):
            return tuple(paths)
        wd_path = Path(workdir)
        try:
            among = wd_path.relative_to(recorded.parent)
            relocated = str(resolved.parent / among)
            if relocated not in paths:
                paths.append(relocated)
            return tuple(paths)
        except ValueError:
            pass
        try:
            if recorded.parents[3].name == "task_agents" and resolved.parents[3].name == "task_agents":
                old_root = recorded.parents[4]
                new_root = resolved.parents[4]
                rel_ad_hoc = wd_path.relative_to(old_root)
                if rel_ad_hoc.parts[:3] == ("workspaces", "_default", "tasks"):
                    relocated = str(new_root / rel_ad_hoc)
                    if relocated not in paths:
                        paths.append(relocated)
        except (IndexError, ValueError):
            # Recorded path layout does not match host root; keep original recorded workdir only.
            pass
        return tuple(paths)

    async def _collect_effective_workdirs(
        self,
        entries: list[tuple[str, str | None, str | None, str | None, str | None]],
    ) -> set[str]:
        """Resolve recorded and relocated effective workdirs off the event loop."""
        if not entries:
            return set()

        def _resolve() -> set[str]:
            out: set[str] = set()
            for sid, kind, project, workdir, session_dir in entries:
                for eff_wd in self._effective_session_workdirs(
                    sid, kind=kind, project=project, workdir=workdir, session_dir=session_dir
                ):
                    out.add(os.path.normcase(os.path.normpath(eff_wd)))
            return out

        return await asyncio.to_thread(_resolve)

    async def _all_session_rows(
        self,
    ) -> list[tuple[str, str | None, str, str | None, str | None, str | None]]:
        """Return ``(id, project, status, workdir, kind, session_dir)`` for every session in the ledger."""
        return await self._ledger.run(
            lambda conn: [
                (
                    str(row["id"]),
                    str(row["project"]) if row["project"] is not None else None,
                    str(row["status"]),
                    str(row["workdir"]) if row["workdir"] is not None else None,
                    str(row["kind"]) if row["kind"] is not None else None,
                    str(row["session_dir"]) if row["session_dir"] is not None else None,
                )
                for row in conn.execute(
                    "SELECT id, project, status, workdir, kind, session_dir FROM sessions"
                ).fetchall()
            ]
        )

    async def _refresh_session_index(self, index: _SessionWorkdirIndex) -> None:
        """Populate ``index`` with every session row added since ``index.max_rowid``."""
        since = index.max_rowid
        rows = await self._ledger.run(
            lambda conn, cursor=since: [
                (
                    int(row["rowid"]),
                    str(row["id"]),
                    str(row["kind"]) if row["kind"] is not None else None,
                    str(row["project"]) if row["project"] is not None else None,
                    str(row["workdir"]) if row["workdir"] is not None else None,
                    str(row["session_dir"]) if row["session_dir"] is not None else None,
                )
                for row in conn.execute(
                    "SELECT rowid, id, kind, project, workdir, session_dir FROM sessions "
                    "WHERE rowid > ? ORDER BY rowid ASC",
                    (cursor,),
                ).fetchall()
            ]
        )
        if rows:
            def _populate() -> None:
                for rowid, sid, kind, project, workdir, session_dir in rows:
                    wds = self._effective_session_workdirs(
                        sid, kind=kind, project=project, workdir=workdir, session_dir=session_dir
                    )
                    if not wds:
                        index.add(rowid, sid, project, None)
                    else:
                        for wd in wds:
                            index.add(rowid, sid, project, wd)

            await asyncio.to_thread(_populate)

    async def _descendant_forks(self, session_id: str) -> list[Any]:
        """Return every descendant fork of ``session_id`` across arbitrary fork depth."""
        descendants: list[Any] = []
        seen: set[str] = {session_id}
        frontier: list[str] = [session_id]
        while frontier:
            parent_id = frontier.pop(0)
            for copy in await self._ledger.forks_of(parent_id):
                if copy.id in seen:
                    continue
                seen.add(copy.id)
                descendants.append(copy)
                frontier.append(copy.id)
        return descendants

    async def _active_session_rows(
        self, extra_ids: set[str] | frozenset[str] = frozenset()
    ) -> list[tuple[str, str, str | None, str | None, str | None, str | None]]:
        """Return ``(id, status, workdir, kind, project, session_dir)`` for busy sessions and ``extra_ids``."""
        statuses = tuple(sorted(_BUSY_SESSION_STATUSES))
        status_placeholders = ",".join("?" for _ in statuses)
        ids = tuple(sorted(extra_ids))
        if ids:
            id_placeholders = ",".join("?" for _ in ids)
            sql = (
                "SELECT id, status, workdir, kind, project, session_dir FROM sessions "
                f"WHERE status IN ({status_placeholders}) OR id IN ({id_placeholders})"
            )
            params: tuple[str, ...] = (*statuses, *ids)
        else:
            sql = (
                "SELECT id, status, workdir, kind, project, session_dir FROM sessions "
                f"WHERE status IN ({status_placeholders})"
            )
            params = statuses
        return await self._ledger.run(
            lambda conn, q=sql, p=params: [
                (
                    str(row["id"]),
                    str(row["status"]),
                    str(row["workdir"]) if row["workdir"] is not None else None,
                    str(row["kind"]) if row["kind"] is not None else None,
                    str(row["project"]) if row["project"] is not None else None,
                    str(row["session_dir"]) if row["session_dir"] is not None else None,
                )
                for row in conn.execute(q, p).fetchall()
            ]
        )

    async def _active_commission_refs(self) -> list[tuple[str | None, str | None, str | None]]:
        """Return ``(session_id, commission_workdir, session_workdir)`` for every active commission without truncation."""
        statuses = tuple(ACTIVE_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        return await self._ledger.run(
            lambda conn: [
                (
                    str(row["session_id"]) if row["session_id"] is not None else None,
                    str(row["workdir"]) if row["workdir"] is not None else None,
                    str(row["session_workdir"]) if row["session_workdir"] is not None else None,
                )
                for row in conn.execute(
                    "SELECT c.session_id, c.workdir, s.workdir AS session_workdir "
                    "FROM commissions AS c LEFT JOIN sessions AS s ON s.id = c.session_id "
                    f"WHERE c.status IN ({placeholders})",
                    statuses,
                ).fetchall()
            ]
        )

    async def _busy_workdirs(
        self,
        *,
        exclude_session_id: str | None = None,
        exclude_session_ids: set[str] | frozenset[str] = frozenset(),
        synchronize_projects: bool = False,
    ) -> tuple[set[str], set[str], set[str] | None]:
        """Return ``(active_session_ids, live_workdirs, active_project_workdirs)``.

        When ``exclude_session_id`` or ``exclude_session_ids`` is given, those
        sessions' own in-memory file holds (``hold_files``) are excluded from
        ``_in_use`` so cleanup does not mistake its own deletion lock for an
        active user; their ledger statuses and other sessions sharing the
        directory are still checked.

        ``active_project_workdirs`` is ``None`` if listing active projects
        failed with ``OSError``, so callers depending on project-reference
        checks fail closed rather than assuming no references exist.
        """
        excluded = set(exclude_session_ids)
        if exclude_session_id is not None:
            excluded.add(exclude_session_id)
        active_sessions: set[str] = set()
        live_workdirs: set[str] = set()
        active_project_workdirs: set[str] | None = set()
        if await asyncio.to_thread(self._paths.ledger_db().is_file):
            busy_wd_entries: list[tuple[str, str | None, str | None, str | None, str | None]] = []
            in_use_ids_fn = getattr(self._task_agents, "_in_use_session_ids", None)
            if callable(in_use_ids_fn):
                mem_in_use = set(in_use_ids_fn()) - excluded
                for sid, _status, workdir, kind, project, session_dir in await self._active_session_rows(mem_in_use):
                    active_sessions.add(sid)
                    if workdir:
                        busy_wd_entries.append((sid, kind, project, workdir, session_dir))
            else:
                for sid, project, status, workdir, kind, session_dir in await self._all_session_rows():
                    in_use = status in _BUSY_SESSION_STATUSES or (
                        sid not in excluded and self._task_agents._in_use(sid)
                    )
                    if in_use:
                        active_sessions.add(sid)
                        if workdir:
                            busy_wd_entries.append((sid, kind, project, workdir, session_dir))
            comm_refs = await self._active_commission_refs()
            comm_sids = {csid for csid, _cw, _csw in comm_refs if csid}
            comm_sess_meta: dict[str, tuple[str | None, str | None, str | None]] = {}
            if comm_sids:
                for sid, _st, _wd, kind, project, session_dir in await self._active_session_rows(comm_sids):
                    comm_sess_meta[sid] = (kind, project, session_dir)
            for comm_sid, comm_workdir, comm_session_workdir in comm_refs:
                if comm_sid:
                    active_sessions.add(comm_sid)
                meta_tuple = comm_sess_meta.get(comm_sid) if comm_sid else None
                for raw_wd in (comm_workdir, comm_session_workdir):
                    if not raw_wd:
                        continue
                    if comm_sid and meta_tuple is not None:
                        busy_wd_entries.append((comm_sid, meta_tuple[0], meta_tuple[1], raw_wd, meta_tuple[2]))
                    else:
                        live_workdirs.add(os.path.normcase(os.path.normpath(raw_wd)))
            if busy_wd_entries:
                live_workdirs.update(await self._collect_effective_workdirs(busy_wd_entries))
            for row in await self._ledger.trees():
                for backing in (row.repo_root, row.project_dir, row.path, row.workdir):
                    if backing:
                        live_workdirs.add(os.path.normcase(os.path.normpath(backing)))
        for starting_entry in getattr(self._task_agents, "_starting_workdirs", {}).values():
            starting_list = starting_entry if isinstance(starting_entry, tuple) else (starting_entry,)
            for starting_wd in starting_list:
                if starting_wd:
                    live_workdirs.add(os.path.normcase(os.path.normpath(starting_wd)))
        _projects, active_project_workdirs, _readable = await self._read_projects_checked(
            include_archived=False, under_write_lock=synchronize_projects
        )
        return active_sessions, live_workdirs, active_project_workdirs

    # -- overview ---------------------------------------------------------

    async def overview(self) -> dict[str, Any]:
        """Return a complete disk space inventory for the Disk Space Management Panel."""
        from config.nekopower_settings import (
            SPACE_TRANSCRIPT_KEPT_SECONDS,
            STORAGE_ITEM_BUDGET_SECONDS,
            STORAGE_MAX_ITEMS,
            STORAGE_SCAN_BUDGET_SECONDS,
        )

        now = self._clock()
        policy = await self.settings.describe()
        work_dir_cutoff = now - policy["work_dir_kept_days"] * 86400.0
        worktree_cutoff = now - policy["worktree_kept_days"] * 86400.0
        transcript_cutoff = now - SPACE_TRANSCRIPT_KEPT_SECONDS

        (
            sessions_by_id,
            all_sessions_meta,
            active_sessions,
            live_workdirs,
            active_project_workdirs,
            projects_by_name,
            trees,
            has_ledger,
            projects_readable,
        ) = await self._ledger_snapshot()
        # What was handed over stays when the rest is cleaned: it is counted apart from what cleaning frees.
        handed = await read_handed_paths(self._ledger) if has_ledger else HandedPaths()
        busy_projects: set[str] = set()
        for proj_name, proj in projects_by_name.items():
            if proj.archive_year is None:
                try:
                    if await self._project_busy(proj_name) is not None:
                        busy_projects.add(proj_name)
                except Exception:  # noqa: BLE001 - treat unreadable as busy
                    busy_projects.add(proj_name)

        # Also gather commission titles for tracked trees.
        tree_meta: dict[str, tuple[str, str]] = {}
        for row in trees:
            title = ""
            session_name = ""
            if row.commission_id and has_ledger:
                commission = await self._ledger.get(row.commission_id)
                if commission is not None:
                    title = commission.title
            if row.session_id and row.session_id in sessions_by_id:
                session_name = sessions_by_id[row.session_id].session.name
            tree_meta[row.id] = (title, session_name)

        # Active worktree ids from in-memory manager state.
        trees_at_work = set(self._task_agents._tree_of.values()) | set(self._task_agents._trees_in_hand)
        still_at_it: set[str] = set()
        for row in trees:
            if row.id in trees_at_work or row.state not in (*TREE_STATES_LEFT, "discarding"):
                still_at_it.add(row.id)
            elif row.commission_id and await self._task_agents._still_at_it_in(row):
                still_at_it.add(row.id)
            elif await self._task_agents._workdir_referenced_actively(
                row.path, ignore_blocked_commission_id=row.commission_id, exclude_tree_id=row.id
            ):
                still_at_it.add(row.id)

        # Forks map: propagate uncleared forks, latest activity, and busy status up the full ancestor chain.
        uncleared_fork_sources: set[str] = set()
        fork_latest_active: dict[str, float] = {}
        busy_fork_sources: set[str] = set()
        for sid, (s_status, s_last_active, s_kind, s_forked_from, _s_proj, _s_wd, _s_dir) in all_sessions_meta.items():
            if s_kind != "fork" or not s_forked_from or s_status == "cleared":
                continue
            seen_ancestors: set[str] = {sid}
            ancestor: str | None = s_forked_from
            while ancestor and ancestor not in seen_ancestors:
                seen_ancestors.add(ancestor)
                uncleared_fork_sources.add(ancestor)
                prev = fork_latest_active.get(ancestor)
                if prev is None or s_last_active > prev:
                    fork_latest_active[ancestor] = s_last_active
                if sid in active_sessions:
                    busy_fork_sources.add(ancestor)
                parent_meta = all_sessions_meta.get(ancestor)
                ancestor = parent_meta[3] if parent_meta is not None else None

        root = self._paths.root()
        places_spec = self._places()

        def scan() -> dict[str, Any]:
            deadline = time.monotonic() + STORAGE_SCAN_BUDGET_SECONDS
            live_ancestors = _ancestor_alias_set(live_workdirs)
            active_proj_ancestors = _ancestor_alias_set(active_project_workdirs) if projects_readable else frozenset()
            has_ref_ancestors = bool(live_ancestors or active_proj_ancestors)

            def item_deadline() -> float:
                return min(deadline, time.monotonic() + STORAGE_ITEM_BUDGET_SECONDS)

            # 1. Scan worktrees (tracked + orphan dirs in wt/)
            wt_root = self._paths.worktrees_dir()
            wt_items: list[dict[str, Any]] = []
            wt_total_bytes = 0
            wt_whole = True
            try:
                wt_root_exists = wt_root.is_dir() and not _is_reparse_link(wt_root)
            except OSError:
                wt_root_exists = False
                wt_whole = False
            wt_reclaimable = 0
            seen_wt_ids: set[str] = set()

            for row in trees:
                seen_wt_ids.add(os.path.normcase(row.id))
                wt_path = Path(row.path)
                wt_safety = _classify_path_safety(wt_path, wt_root)
                if wt_safety == "ok":
                    stats = measure_dir(wt_path, item_deadline())
                elif wt_safety == "missing":
                    stats = DirStats(exists=False, bytes=0, whole=True, file_count=0, newest_mtime=None)
                else:
                    stats = DirStats(exists=False, bytes=0, whole=False, file_count=0, newest_mtime=None)
                wt_whole = wt_whole and stats.whole
                if stats.exists:
                    wt_total_bytes += stats.bytes
                in_use = row.id in still_at_it or row.state not in (*TREE_STATES_LEFT, "discarding")
                can_clean = wt_safety != "unsafe" and not in_use
                can_land = (
                    wt_safety == "ok"
                    and row.state in TREE_STATES_LEFT
                    and not row.by_pr
                    and row.reason != "skipped"
                    and stats.exists
                    and not in_use
                )
                effective_time = max(
                    (t for t in (row.updated_at, stats.newest_mtime) if t is not None),
                    default=row.updated_at,
                )
                if row.state == "discarding" and row.reason == "expired":
                    if not stats.exists:
                        stale = can_clean and stats.whole
                    elif not can_clean or not stats.whole:
                        stale = False
                    else:
                        remaining = item_deadline() - time.monotonic()
                        if remaining <= 0:
                            stale = False
                        else:
                            # Check non-.git files and surviving directories (whose mtimes partial cleanup preserves),
                            # ignoring row.updated_at which expire_tree() bumped when deferring removal.
                            disk_mtime, disk_whole = newest_mtime_of(
                                wt_path,
                                remaining,
                                skip_git=True,
                            )
                            stale = disk_whole and (
                                disk_mtime is None or disk_mtime <= worktree_cutoff
                            )
                else:
                    stale = can_clean and (
                        row.state == "discarding"
                        or (stats.whole and (not stats.exists or effective_time <= worktree_cutoff))
                    )
                if can_clean and stats.exists:
                    wt_reclaimable += stats.bytes
                title, session_name = tree_meta.get(row.id, ("", ""))
                wt_items.append(
                    {
                        "id": row.id,
                        "kind": "tracked",
                        "project": row.project,
                        "title": title,
                        "session_name": session_name,
                        "session_id": row.session_id,
                        "commission_id": row.commission_id,
                        "state": row.state,
                        "reason": row.reason,
                        "conflicts": list(row.conflicts),
                        "path": row.path,
                        "workdir": row.workdir,
                        "exists": stats.exists,
                        "bytes": stats.bytes if stats.exists else 0,
                        "bytes_whole": stats.whole,
                        "created_at": row.created_at,
                        "updated_at": effective_time,
                        "can_clean": can_clean,
                        "can_land": can_land,
                        "stale": stale,
                    }
                )

            if wt_root_exists:
                try:
                    with os.scandir(_fs(wt_root)) as entries:
                        for entry in entries:
                            name = entry.name
                            if os.path.normcase(name) in seen_wt_ids:
                                continue
                            child = wt_root / name
                            if _is_reparse_link(child):
                                continue
                            try:
                                is_dir = entry.is_dir(follow_symlinks=False)
                            except OSError:
                                continue
                            if not is_dir:
                                continue
                            try:
                                worktree_name(name)
                            except ValueError:
                                continue
                            stats = measure_dir(child, item_deadline())
                            wt_whole = wt_whole and stats.whole
                            wt_total_bytes += stats.bytes
                            child_aliases = _path_aliases(child) if has_ref_ancestors else ()
                            busy_orphan = (
                                name in self._task_agents._trees_mine
                                or name in self._task_agents._trees_in_hand
                                or not projects_readable
                                or any(a in live_ancestors for a in child_aliases)
                                or any(a in active_proj_ancestors for a in child_aliases)
                            )
                            can_clean = not busy_orphan
                            if can_clean:
                                wt_reclaimable += stats.bytes
                            wt_items.append(
                                {
                                    "id": name,
                                    "kind": "orphan",
                                    "project": None,
                                    "title": "",
                                    "session_name": "",
                                    "session_id": None,
                                    "commission_id": None,
                                    "state": "orphan",
                                    "reason": "",
                                    "conflicts": [],
                                    "path": str(child),
                                    "workdir": str(child),
                                    "exists": True,
                                    "bytes": stats.bytes,
                                    "bytes_whole": stats.whole,
                                    "created_at": None,
                                    "updated_at": stats.newest_mtime,
                                    "can_clean": can_clean,
                                    "can_land": False,
                                    "stale": can_clean and stats.whole,
                                }
                            )
                except OSError:
                    wt_whole = False

            # 2. Scan task_agents/projects/* for work dirs + transcripts/outputs
            ta_root = root / "task_agents"
            projects_root = ta_root / "projects"
            work_dir_items: list[dict[str, Any]] = []
            work_dirs_bytes = 0
            work_dirs_whole = True
            work_dirs_reclaimable = 0

            transcript_bytes = 0
            ta_transcript_bytes = 0
            transcript_whole = True
            transcript_sessions = 0
            expired_transcript_count = 0
            expired_transcript_bytes = 0
            outputs_count = 0
            outputs_bytes = 0
            transcript_reclaimable = 0
            handed_files: list[dict[str, Any]] = []

            def count_handed(directory: Path) -> None:
                # (However little time is left to measure the rest: it takes a look at each of them, and no more.)
                handed_files.extend(
                    {"id": called, "name": path.name, "bytes": size}
                    for called, _parts, path, size in _each_handed(directory, handed.surely_under(directory))
                )

            ta_other_bytes = 0
            ta_other_whole = True
            try:
                ta_exists = ta_root.is_dir() and not _is_reparse_link(ta_root)
            except OSError:
                ta_exists = False
                work_dirs_whole = False
                transcript_whole = False
                ta_other_whole = False
            seen_session_paths: set[str] = set()
            resolved_session_dirs: dict[str, Path | None] = {}
            session_dir_resolver = getattr(self._space_keeper, "_session_dir_of", None) or getattr(
                self._task_agents, "_session_dir_of", None
            )

            def _resolve_session_dir(
                sid: str,
                meta: tuple[str, float, str, str | None, str | None, str | None, str | None] | None,
            ) -> Path | None:
                if meta is None:
                    return None
                if sid in resolved_session_dirs:
                    return resolved_session_dirs[sid]
                _st, _la, _kind, _ff, s_proj, s_wd, s_dir = meta
                result: Path | None
                if callable(session_dir_resolver):
                    try:
                        stub = SimpleNamespace(id=sid, kind=_kind, project=s_proj, workdir=s_wd, session_dir=s_dir)
                        result = Path(session_dir_resolver(stub))
                    except (OSError, ValueError):
                        result = None
                elif s_dir:
                    result = Path(s_dir)
                else:
                    try:
                        result = self._paths.session_dir(sid, s_proj)
                    except ValueError:
                        result = None
                resolved_session_dirs[sid] = result
                return result

            def _measure_unclassified(directory: Path, skip: frozenset[str]) -> None:
                nonlocal ta_other_bytes, ta_other_whole
                if time.monotonic() > deadline:
                    ta_other_whole = False
                    return
                try:
                    with os.scandir(_fs(directory)) as extra_entries:
                        for extra in extra_entries:
                            if extra.name in skip:
                                continue
                            if time.monotonic() > deadline:
                                ta_other_whole = False
                                break
                            child = directory / extra.name
                            try:
                                st = extra.stat(follow_symlinks=False)
                            except OSError:
                                ta_other_whole = False
                                continue
                            if _is_reparse_link(child, st):
                                continue
                            if stat.S_ISDIR(st.st_mode):
                                extra_stats = measure_dir(child, item_deadline())
                                ta_other_bytes += extra_stats.bytes
                                ta_other_whole = ta_other_whole and extra_stats.whole
                            elif stat.S_ISREG(st.st_mode):
                                ta_other_bytes += int(st.st_size)
                except OSError:
                    ta_other_whole = False

            dialogue_root = ta_root / "dialogue"
            try:
                projects_root_is_dir = projects_root.is_dir() and not _is_reparse_link(projects_root)
            except OSError:
                projects_root_is_dir = False
                work_dirs_whole = False
                transcript_whole = False
                ta_other_whole = False
            try:
                dialogue_root_is_dir = dialogue_root.is_dir() and not _is_reparse_link(dialogue_root)
            except OSError:
                dialogue_root_is_dir = False
                work_dirs_whole = False
                transcript_whole = False
                ta_other_whole = False
            if ta_exists:
                ta_skip: set[str] = set()
                if projects_root_is_dir:
                    ta_skip.add("projects")
                if dialogue_root_is_dir:
                    ta_skip.add("dialogue")
                _measure_unclassified(ta_root, frozenset(ta_skip))

            if ta_exists and projects_root_is_dir:
                try:
                    with os.scandir(_fs(projects_root)) as project_entries:
                        proj_dirs = list(project_entries)
                except OSError:
                    proj_dirs = []
                    work_dirs_whole = False
                    transcript_whole = False
                    ta_other_whole = False

                for proj_entry in proj_dirs:
                    proj_name = proj_entry.name
                    proj_path = projects_root / proj_name
                    if _is_reparse_link(proj_path):
                        continue
                    try:
                        st_proj = proj_entry.stat(follow_symlinks=False)
                    except OSError:
                        ta_other_whole = False
                        continue
                    if not stat.S_ISDIR(st_proj.st_mode):
                        if stat.S_ISREG(st_proj.st_mode):
                            ta_other_bytes += int(st_proj.st_size)
                        continue
                    try:
                        safe_segment(proj_name, "project")
                    except ValueError:
                        extra_stats = measure_dir(proj_path, item_deadline())
                        ta_other_bytes += extra_stats.bytes
                        ta_other_whole = ta_other_whole and extra_stats.whole
                        continue

                    proj_record = projects_by_name.get(proj_name)
                    proj_work = proj_path / _WORK_NAME
                    try:
                        proj_work_is_dir = proj_work.is_dir() and not _is_reparse_link(proj_work)
                    except OSError:
                        proj_work_is_dir = False
                        work_dirs_whole = False
                    sessions_dir = proj_path / "sessions"
                    try:
                        sessions_is_dir = sessions_dir.is_dir() and not _is_reparse_link(sessions_dir)
                    except OSError:
                        sessions_is_dir = False
                        work_dirs_whole = False
                        transcript_whole = False
                        ta_other_whole = False
                    proj_skip: set[str] = set()
                    if proj_work_is_dir:
                        proj_skip.add(_WORK_NAME)
                    if sessions_is_dir:
                        proj_skip.add("sessions")
                    _measure_unclassified(proj_path, frozenset(proj_skip))

                    # Project-level default work dir: task_agents/projects/<project>/work
                    if proj_work_is_dir:
                        stats = measure_dir(proj_work, item_deadline(), handed=handed.under(proj_work))
                        work_dirs_whole = work_dirs_whole and stats.whole
                        work_dirs_bytes += stats.bytes
                        pw_aliases = _path_aliases(proj_work) if has_ref_ancestors else ()
                        in_use = proj_name in busy_projects or any(a in live_ancestors for a in pw_aliases)
                        is_archived = proj_record is not None and proj_record.archive_year is not None
                        status_label = "project_archived" if is_archived else "project_active"
                        referenced_proj = not is_archived and (
                            not projects_readable or any(a in active_proj_ancestors for a in pw_aliases)
                        )
                        can_clean = not in_use and not referenced_proj and projects_readable
                        if can_clean:
                            work_dirs_reclaimable += stats.bytes - stats.handed_bytes
                            count_handed(proj_work)
                        last_at = max(
                            (
                                t
                                for t in (
                                    proj_record.last_commission_at if proj_record else None,
                                    stats.newest_mtime,
                                )
                                if t
                            ),
                            default=stats.newest_mtime,
                        )
                        work_dir_items.append(
                            {
                                "id": format_work_dir_id("project", proj_name),
                                "scope": "project",
                                "project": proj_name,
                                "session_id": None,
                                "session_name": proj_name,
                                "title": proj_record.description if proj_record else "",
                                "session_status": status_label,
                                "path": str(proj_work),
                                **_what_cleaning_takes(stats),
                                "empty": stats.whole and stats.file_count == 0,
                                "last_active_at": last_at,
                                "in_use": in_use,
                                "can_clean": can_clean,
                                "stale": False,
                                "referenced_by_project": referenced_proj,
                            }
                        )

                    # Session directories: task_agents/projects/<project>/sessions/<session_id>/
                    if not sessions_is_dir:
                        continue
                    try:
                        with os.scandir(_fs(sessions_dir)) as sess_entries:
                            sess_list = list(sess_entries)
                    except OSError:
                        work_dirs_whole = False
                        transcript_whole = False
                        ta_other_whole = False
                        continue

                    for sess_entry in sess_list:
                        over_budget = time.monotonic() > deadline
                        sess_id = sess_entry.name
                        sess_path = sessions_dir / sess_id
                        if _is_reparse_link(sess_path):
                            continue
                        try:
                            st_sess = sess_entry.stat(follow_symlinks=False)
                        except OSError:
                            ta_other_whole = False
                            continue
                        if not stat.S_ISDIR(st_sess.st_mode):
                            if stat.S_ISREG(st_sess.st_mode):
                                ta_other_bytes += int(st_sess.st_size)
                            continue
                        try:
                            safe_segment(sess_id, "session id")
                        except ValueError:
                            if over_budget:
                                ta_other_whole = False
                            else:
                                extra_stats = measure_dir(sess_path, item_deadline())
                                ta_other_bytes += extra_stats.bytes
                                ta_other_whole = ta_other_whole and extra_stats.whole
                            continue

                        srow = sessions_by_id.get(sess_id)
                        session = srow.session if srow is not None else None
                        latest_comm = srow.commissions[0] if (srow is not None and srow.commissions) else None
                        sess_meta = all_sessions_meta.get(sess_id)
                        in_ledger = sess_meta is not None
                        sess_status = sess_meta[0] if sess_meta is not None else (session.status if session else "orphan")
                        sess_last_active = (
                            sess_meta[1] if sess_meta is not None else (session.last_active_at if session else None)
                        )
                        session_active = sess_id in active_sessions

                        # Measure session work/ directory if present; keep listing work/ folders even after
                        # the shared scan budget runs out so manual cleanup items are never hidden.
                        work_path = sess_path / _WORK_NAME
                        try:
                            work_is_dir = work_path.is_dir() and not _is_reparse_link(work_path)
                        except OSError:
                            work_is_dir = False
                            work_dirs_whole = False
                        if work_is_dir:
                            if over_budget or time.monotonic() > deadline:
                                stats = DirStats(exists=True, bytes=0, whole=False, file_count=0, newest_mtime=None)
                            else:
                                stats = measure_dir(work_path, item_deadline(), handed=handed.under(work_path))
                            work_dirs_whole = work_dirs_whole and stats.whole
                            work_dirs_bytes += stats.bytes
                            wp_aliases = _path_aliases(work_path) if has_ref_ancestors else ()
                            referenced_live = any(a in live_ancestors for a in wp_aliases)
                            referenced_proj = not projects_readable or any(
                                a in active_proj_ancestors for a in wp_aliases
                            )
                            in_use = session_active or referenced_live or sess_id in busy_fork_sources
                            can_clean = not in_use and not referenced_proj and projects_readable
                            last_at = max(
                                (
                                    t
                                    for t in (
                                        sess_last_active,
                                        fork_latest_active.get(sess_id),
                                        stats.newest_mtime,
                                    )
                                    if t
                                ),
                                default=stats.newest_mtime,
                            )
                            is_empty = stats.whole and stats.file_count == 0
                            stale = (
                                can_clean
                                and not referenced_proj
                                and stats.whole
                                and (
                                    is_empty
                                    or not in_ledger
                                    or (last_at is not None and last_at <= work_dir_cutoff)
                                )
                            )
                            if can_clean:
                                work_dirs_reclaimable += stats.bytes - stats.handed_bytes
                                count_handed(work_path)
                            work_dir_items.append(
                                {
                                    "id": format_work_dir_id("session", proj_name, sess_id),
                                    "scope": "session",
                                    "project": proj_name,
                                    "session_id": sess_id,
                                    "session_name": session.name if session else "",
                                    "title": (
                                        (session.title if session and session.title else "")
                                        or (latest_comm.title if latest_comm else "")
                                    ),
                                    "session_status": sess_status,
                                    "path": str(work_path),
                                    **_what_cleaning_takes(stats),
                                    "empty": is_empty,
                                    "last_active_at": last_at,
                                    "in_use": in_use,
                                    "can_clean": can_clean,
                                    "stale": stale,
                                    "referenced_by_project": referenced_proj,
                                }
                            )

                        # Measure transcript.jsonl, system.json, and outputs/; keep counting eligible
                        # sessions even after the scan budget runs out so cleanup controls stay enabled.
                        sess_record_bytes = 0
                        sess_outputs_bytes = 0
                        sess_handed_bytes = 0
                        has_record = False
                        has_outputs = False
                        clean_outputs = False
                        ostats: DirStats | None = None
                        sess_skip: set[str] = set()
                        if work_is_dir:
                            sess_skip.add(_WORK_NAME)
                        for fname in (*TRANSCRIPT_NAMES, SYSTEM_SNAPSHOT_NAME):
                            fpath = sess_path / fname
                            try:
                                fst = os.lstat(_fs(fpath))
                                if stat.S_ISREG(fst.st_mode):
                                    sess_record_bytes += int(fst.st_size)
                                    has_record = True
                                    sess_skip.add(fname)
                            except OSError:
                                # Missing or unreadable optional record file is skipped.
                                pass
                        out_dir = sess_path / _OUTPUTS_NAME
                        try:
                            out_is_dir = out_dir.is_dir() and not _is_reparse_link(out_dir)
                        except OSError:
                            out_is_dir = False
                            transcript_whole = False
                        if out_is_dir:
                            if over_budget or time.monotonic() > deadline:
                                transcript_whole = False
                                sess_outputs_bytes = 0
                            else:
                                ostats = measure_dir(out_dir, item_deadline(), handed=handed.under(out_dir))
                                transcript_whole = transcript_whole and ostats.whole
                                sess_outputs_bytes = ostats.bytes
                                sess_handed_bytes = ostats.handed_bytes
                            has_outputs = True
                            # (Not measured in time: there may well be something.)
                            clean_outputs = ostats is None or not ostats.only_handed
                            sess_skip.add(_OUTPUTS_NAME)
                        # The whole of the long texts of its journal: of its record, and gone with it.
                        journal_dir = sess_path / JOURNAL_DIR_NAME
                        try:
                            journal_is_dir = journal_dir.is_dir() and not _is_reparse_link(journal_dir)
                        except OSError:
                            journal_is_dir = False
                        if journal_is_dir:
                            if over_budget or time.monotonic() > deadline:
                                transcript_whole = False
                            else:
                                jstats = measure_dir(journal_dir, item_deadline())
                                transcript_whole = transcript_whole and jstats.whole
                                sess_record_bytes += jstats.bytes
                            has_record = True
                            sess_skip.add(JOURNAL_DIR_NAME)

                        # Account for other session files (e.g. dsh-session.json) without double-counting.
                        if over_budget or time.monotonic() > deadline:
                            ta_other_whole = False
                        else:
                            _measure_unclassified(sess_path, frozenset(sess_skip))

                        seen_session_paths.add(os.path.normcase(os.path.normpath(str(sess_path))))
                        resolved_dir = _resolve_session_dir(sess_id, sess_meta) if in_ledger else None
                        is_session_dir_match = in_ledger and resolved_dir is not None and _same_path(resolved_dir, sess_path)
                        combined = sess_record_bytes + sess_outputs_bytes
                        if has_record or has_outputs:
                            transcript_sessions += 1
                            transcript_bytes += combined
                            ta_transcript_bytes += combined
                            is_expired = (
                                (has_record or clean_outputs)
                                and not session_active
                                and is_session_dir_match
                                and sess_status != "cleared"
                                and sess_id not in busy_fork_sources
                                and sess_last_active is not None
                                and sess_last_active <= transcript_cutoff
                            )
                            outputs_free = (
                                has_outputs
                                and is_session_dir_match
                                and not session_active
                                and sess_id not in uncleared_fork_sources
                            )
                            is_cleanable_outputs = outputs_free and clean_outputs
                            if is_expired:
                                expired_transcript_count += 1
                                expired_transcript_bytes += combined - sess_handed_bytes
                            if is_cleanable_outputs:
                                outputs_count += 1
                                outputs_bytes += sess_outputs_bytes - sess_handed_bytes
                            if outputs_free:
                                count_handed(out_dir)
                            if is_expired:
                                transcript_reclaimable += combined - sess_handed_bytes
                            elif is_cleanable_outputs:
                                transcript_reclaimable += sess_outputs_bytes - sess_handed_bytes

            # 2a. Dialogue session directories:
            #     - new layout:    task_agents/dialogue/<channel>/sessions/<session_id>/
            #     - legacy layout: task_agents/dialogue/<session_id>/
            if ta_exists and dialogue_root_is_dir:
                def _scan_dialogue_session_dir(sess_id: str, sess_path: Path, over_budget: bool) -> None:
                    nonlocal work_dirs_whole, work_dirs_bytes, transcript_whole, ta_other_whole
                    nonlocal transcript_sessions, transcript_bytes, ta_transcript_bytes
                    nonlocal expired_transcript_count, expired_transcript_bytes
                    nonlocal outputs_count, outputs_bytes, transcript_reclaimable
                    sess_meta = all_sessions_meta.get(sess_id)
                    in_ledger = sess_meta is not None
                    sess_status = sess_meta[0] if sess_meta is not None else "unknown"
                    sess_last_active = sess_meta[1] if sess_meta is not None else None
                    session_active = sess_status == "running" or sess_id in active_sessions
                    sess_skip: set[str] = set()
                    work_path = sess_path / _WORK_NAME
                    try:
                        work_is_dir = work_path.is_dir() and not _is_reparse_link(work_path)
                    except OSError:
                        work_is_dir = False
                        work_dirs_whole = False
                    if work_is_dir:
                        sess_skip.add(_WORK_NAME)
                        if over_budget or time.monotonic() > deadline:
                            work_dirs_whole = False
                        else:
                            wstats = measure_dir(work_path, item_deadline())
                            work_dirs_whole = work_dirs_whole and wstats.whole
                            work_dirs_bytes += wstats.bytes
                    sess_record_bytes = 0
                    sess_outputs_bytes = 0
                    sess_handed_bytes = 0
                    has_record = False
                    has_outputs = False
                    clean_outputs = False
                    ostats: DirStats | None = None
                    for fname in (*TRANSCRIPT_NAMES, SYSTEM_SNAPSHOT_NAME):
                        fpath = sess_path / fname
                        try:
                            fst = os.lstat(_fs(fpath))
                            if stat.S_ISREG(fst.st_mode):
                                sess_record_bytes += int(fst.st_size)
                                has_record = True
                                sess_skip.add(fname)
                        except OSError:
                            # Optional record file missing or temporarily unreadable; skip safely.
                            pass
                    out_dir = sess_path / _OUTPUTS_NAME
                    try:
                        out_is_dir = out_dir.is_dir() and not _is_reparse_link(out_dir)
                    except OSError:
                        out_is_dir = False
                        transcript_whole = False
                    if out_is_dir:
                        if over_budget or time.monotonic() > deadline:
                            transcript_whole = False
                            sess_outputs_bytes = 0
                        else:
                            ostats = measure_dir(out_dir, item_deadline(), handed=handed.under(out_dir))
                            transcript_whole = transcript_whole and ostats.whole
                            sess_outputs_bytes = ostats.bytes
                            sess_handed_bytes = ostats.handed_bytes
                        has_outputs = True
                        # (Not measured in time: there may well be something.)
                        clean_outputs = ostats is None or not ostats.only_handed
                        sess_skip.add(_OUTPUTS_NAME)
                    if over_budget or time.monotonic() > deadline:
                        ta_other_whole = False
                    else:
                        _measure_unclassified(sess_path, frozenset(sess_skip))
                    seen_session_paths.add(os.path.normcase(os.path.normpath(str(sess_path))))
                    resolved_dir = _resolve_session_dir(sess_id, sess_meta) if in_ledger else None
                    is_session_dir_match = in_ledger and resolved_dir is not None and _same_path(resolved_dir, sess_path)
                    combined = sess_record_bytes + sess_outputs_bytes
                    if has_record or has_outputs:
                        transcript_sessions += 1
                        transcript_bytes += combined
                        ta_transcript_bytes += combined
                        is_expired = (
                            (has_record or clean_outputs)
                            and not session_active
                            and is_session_dir_match
                            and sess_status != "cleared"
                            and sess_id not in busy_fork_sources
                            and sess_last_active is not None
                            and sess_last_active <= transcript_cutoff
                        )
                        outputs_free = (
                            has_outputs
                            and is_session_dir_match
                            and not session_active
                            and sess_id not in uncleared_fork_sources
                        )
                        is_cleanable_outputs = outputs_free and clean_outputs
                        if is_expired:
                            expired_transcript_count += 1
                            expired_transcript_bytes += combined - sess_handed_bytes
                        if is_cleanable_outputs:
                            outputs_count += 1
                            outputs_bytes += sess_outputs_bytes - sess_handed_bytes
                        if outputs_free:
                            count_handed(out_dir)
                        if is_expired:
                            transcript_reclaimable += combined - sess_handed_bytes
                        elif is_cleanable_outputs:
                            transcript_reclaimable += sess_outputs_bytes - sess_handed_bytes

                try:
                    with os.scandir(_fs(dialogue_root)) as chan_entries:
                        chan_dirs = list(chan_entries)
                except OSError:
                    chan_dirs = []
                    work_dirs_whole = False
                    transcript_whole = False
                    ta_other_whole = False

                for chan_entry in chan_dirs:
                    chan_name = chan_entry.name
                    chan_path = dialogue_root / chan_name
                    if _is_reparse_link(chan_path):
                        continue
                    try:
                        st_chan = chan_entry.stat(follow_symlinks=False)
                    except OSError:
                        ta_other_whole = False
                        continue
                    if not stat.S_ISDIR(st_chan.st_mode):
                        if stat.S_ISREG(st_chan.st_mode):
                            ta_other_bytes += int(st_chan.st_size)
                        continue
                    d_sessions_dir = chan_path / "sessions"
                    try:
                        d_sessions_is_dir = d_sessions_dir.is_dir() and not _is_reparse_link(d_sessions_dir)
                    except OSError:
                        d_sessions_is_dir = False
                        transcript_whole = False
                        ta_other_whole = False
                    if not d_sessions_is_dir:
                        # Legacy layout: task_agents/dialogue/<session_id>/ (without sessions/ subdir).
                        is_legacy_session = False
                        try:
                            safe_segment(chan_name, "session id")
                            if chan_name in all_sessions_meta or any(
                                (chan_path / marker).exists()
                                for marker in (*TRANSCRIPT_NAMES, SYSTEM_SNAPSHOT_NAME, _OUTPUTS_NAME, _WORK_NAME)
                            ):
                                is_legacy_session = True
                        except (ValueError, OSError):
                            is_legacy_session = False
                        if is_legacy_session:
                            _scan_dialogue_session_dir(chan_name, chan_path, time.monotonic() > deadline)
                        else:
                            _measure_unclassified(chan_path, frozenset())
                        continue
                    _measure_unclassified(chan_path, frozenset({"sessions"}))
                    try:
                        with os.scandir(_fs(d_sessions_dir)) as ds_entries:
                            ds_list = list(ds_entries)
                    except OSError:
                        work_dirs_whole = False
                        transcript_whole = False
                        ta_other_whole = False
                        continue
                    for ds_entry in ds_list:
                        over_budget = time.monotonic() > deadline
                        sess_id = ds_entry.name
                        sess_path = d_sessions_dir / sess_id
                        if _is_reparse_link(sess_path):
                            continue
                        try:
                            st_sess = ds_entry.stat(follow_symlinks=False)
                        except OSError:
                            ta_other_whole = False
                            continue
                        if not stat.S_ISDIR(st_sess.st_mode):
                            if stat.S_ISREG(st_sess.st_mode):
                                ta_other_bytes += int(st_sess.st_size)
                            continue
                        try:
                            safe_segment(sess_id, "session id")
                        except ValueError:
                            if over_budget:
                                ta_other_whole = False
                            else:
                                extra_stats = measure_dir(sess_path, item_deadline())
                                ta_other_bytes += extra_stats.bytes
                                ta_other_whole = ta_other_whole and extra_stats.whole
                            continue
                        _scan_dialogue_session_dir(sess_id, sess_path, over_budget)

            # 2b. Account for migrated sessions whose resolved session directory lies outside the current root.
            for sid, s_meta in all_sessions_meta.items():
                s_status, s_last_active, _s_kind, _s_forked, _s_proj, s_wd, s_session_dir = s_meta
                if not s_session_dir and not s_wd:
                    continue
                ext_dir = _resolve_session_dir(sid, s_meta)
                if ext_dir is None:
                    continue
                norm_ext = os.path.normcase(os.path.normpath(str(ext_dir)))
                if norm_ext in seen_session_paths:
                    continue
                if ext_dir.name != sid:
                    continue
                ext_ta_root: Path | None = None
                if ext_dir.parent.name == "sessions":
                    ext_projects = ext_dir.parent.parent.parent
                    if ext_projects.name in ("projects", "dialogue") and ext_projects.parent.name == "task_agents":
                        ext_ta_root = ext_projects.parent
                elif ext_dir.parent.name == "dialogue" and ext_dir.parent.parent.name == "task_agents":
                    # Legacy dialogue layout: task_agents/dialogue/<session_id>/
                    ext_ta_root = ext_dir.parent.parent
                if ext_ta_root is None:
                    continue
                if _classify_path_safety(ext_dir, ext_ta_root) != "ok":
                    continue
                seen_session_paths.add(norm_ext)
                ext_record_bytes = 0
                ext_outputs_bytes = 0
                ext_stats: DirStats | None = None
                ext_has_record = False
                for fname in (*TRANSCRIPT_NAMES, SYSTEM_SNAPSHOT_NAME):
                    fpath = ext_dir / fname
                    if _classify_path_safety(fpath, ext_ta_root) != "ok":
                        continue
                    try:
                        fst = os.lstat(_fs(fpath))
                        if stat.S_ISREG(fst.st_mode):
                            ext_record_bytes += int(fst.st_size)
                            ext_has_record = True
                    except OSError:
                        pass
                ext_out = ext_dir / _OUTPUTS_NAME
                if _classify_path_safety(ext_out, ext_ta_root) == "ok" and ext_out.is_dir() and not _is_reparse_link(ext_out):
                    ext_stats = measure_dir(ext_out, item_deadline(), handed=handed.under(ext_out))
                    transcript_whole = transcript_whole and ext_stats.whole
                    ext_outputs_bytes = ext_stats.bytes
                # The whole of the long texts of its journal: of its record, as where it has not moved.
                ext_journal = ext_dir / JOURNAL_DIR_NAME
                if (
                    _classify_path_safety(ext_journal, ext_ta_root) == "ok"
                    and ext_journal.is_dir()
                    and not _is_reparse_link(ext_journal)
                ):
                    jstats = measure_dir(ext_journal, item_deadline())
                    transcript_whole = transcript_whole and jstats.whole
                    ext_record_bytes += jstats.bytes
                    ext_has_record = True
                ext_combined = ext_record_bytes + ext_outputs_bytes
                ext_handed_bytes = ext_stats.handed_bytes if ext_stats is not None else 0
                ext_clean_outputs = ext_stats is not None and not ext_stats.only_handed
                if ext_has_record or ext_stats is not None:
                    ext_active = sid in active_sessions
                    transcript_sessions += 1
                    transcript_bytes += ext_combined
                    is_expired = (
                        (ext_has_record or ext_clean_outputs)
                        and not ext_active
                        and s_status != "cleared"
                        and sid not in busy_fork_sources
                        and s_last_active <= transcript_cutoff
                    )
                    outputs_free = not ext_active and sid not in uncleared_fork_sources
                    is_cleanable_outputs = ext_clean_outputs and outputs_free
                    if is_expired:
                        expired_transcript_count += 1
                        expired_transcript_bytes += ext_combined - ext_handed_bytes
                    if is_cleanable_outputs:
                        outputs_count += 1
                        outputs_bytes += ext_outputs_bytes - ext_handed_bytes
                    if ext_stats is not None and outputs_free:
                        count_handed(ext_out)
                    if is_expired:
                        transcript_reclaimable += ext_combined - ext_handed_bytes
                    elif is_cleanable_outputs:
                        transcript_reclaimable += ext_outputs_bytes - ext_handed_bytes

            # 2c. Ad-hoc stray commission working directories: workspaces/_default/tasks/<dir>/
            ta_work_dirs_whole = work_dirs_whole
            ad_hoc_work_bytes = 0
            ad_hoc_root = self._paths.ad_hoc_tasks_root()
            ad_hoc_safety = _classify_path_safety(ad_hoc_root, root)
            if ad_hoc_safety == "ok":
                try:
                    ad_hoc_exists = ad_hoc_root.is_dir() and not _is_reparse_link(ad_hoc_root)
                except OSError:
                    ad_hoc_exists = False
                    work_dirs_whole = False
            elif ad_hoc_safety == "missing":
                ad_hoc_exists = False
            else:
                ad_hoc_exists = False
                work_dirs_whole = False

            if ad_hoc_exists:
                ad_hoc_sess_index = _SessionWorkdirIndex()
                for sid, meta in all_sessions_meta.items():
                    if meta[5]:
                        for eff_wd in self._effective_session_workdirs(
                            sid, kind=meta[2], project=meta[4], workdir=meta[5], session_dir=meta[6]
                        ):
                            ad_hoc_sess_index.add(0, sid, meta[4], eff_wd)
                try:
                    with os.scandir(_fs(ad_hoc_root)) as ah_entries:
                        ah_list = list(ah_entries)
                except OSError:
                    ah_list = []
                    work_dirs_whole = False

                for ah_entry in ah_list:
                    over_budget = time.monotonic() > deadline
                    dir_name = ah_entry.name
                    task_path = ad_hoc_root / dir_name
                    if _is_reparse_link(task_path):
                        continue
                    try:
                        st_task = ah_entry.stat(follow_symlinks=False)
                    except OSError:
                        work_dirs_whole = False
                        continue
                    if not stat.S_ISDIR(st_task.st_mode):
                        if stat.S_ISREG(st_task.st_mode):
                            ad_hoc_work_bytes += int(st_task.st_size)
                        continue
                    try:
                        safe_segment(dir_name, "task workdir")
                    except ValueError:
                        if over_budget:
                            work_dirs_whole = False
                        else:
                            extra_stats = measure_dir(task_path, item_deadline())
                            ad_hoc_work_bytes += extra_stats.bytes
                            work_dirs_whole = work_dirs_whole and extra_stats.whole
                        continue

                    if over_budget or time.monotonic() > deadline:
                        stats = DirStats(exists=True, bytes=0, whole=False, file_count=0, newest_mtime=None)
                    else:
                        stats = measure_dir(task_path, item_deadline(), handed=handed.under(task_path))
                    work_dirs_whole = work_dirs_whole and stats.whole
                    ad_hoc_work_bytes += stats.bytes

                    matched_sids = sorted(ad_hoc_sess_index.matching_workdir(task_path))
                    primary_sid: str | None = (
                        max(matched_sids, key=lambda s: (all_sessions_meta[s][1], s))
                        if matched_sids
                        else None
                    )
                    srow = sessions_by_id.get(primary_sid) if primary_sid is not None else None
                    session = srow.session if srow is not None else None
                    latest_comm = srow.commissions[0] if (srow is not None and srow.commissions) else None
                    primary_meta = all_sessions_meta.get(primary_sid) if primary_sid is not None else None
                    sess_status = (
                        primary_meta[0]
                        if primary_meta is not None
                        else (session.status if session else "orphan")
                    )
                    session_active = any(
                        sid in active_sessions or sid in busy_fork_sources for sid in matched_sids
                    )
                    if session_active and sess_status not in _BUSY_SESSION_STATUSES:
                        for sid in matched_sids:
                            st_val = all_sessions_meta[sid][0]
                            if st_val in _BUSY_SESSION_STATUSES:
                                sess_status = st_val
                                break

                    tp_aliases = _path_aliases(task_path) if has_ref_ancestors else ()
                    referenced_live = any(a in live_ancestors for a in tp_aliases)
                    referenced_proj = not projects_readable or any(
                        a in active_proj_ancestors for a in tp_aliases
                    )
                    in_use = session_active or referenced_live
                    can_clean = not in_use and not referenced_proj and projects_readable

                    last_candidates: list[float] = []
                    for sid in matched_sids:
                        s_last = all_sessions_meta[sid][1]
                        if s_last:
                            last_candidates.append(s_last)
                        f_last = fork_latest_active.get(sid)
                        if f_last:
                            last_candidates.append(f_last)
                    if stats.newest_mtime:
                        last_candidates.append(stats.newest_mtime)
                    last_at = max(last_candidates, default=stats.newest_mtime)
                    is_empty = stats.whole and stats.file_count == 0
                    stale = (
                        can_clean
                        and not referenced_proj
                        and stats.whole
                        and (
                            is_empty
                            or (last_at is not None and last_at <= work_dir_cutoff)
                        )
                    )
                    if can_clean:
                        work_dirs_reclaimable += stats.bytes - stats.handed_bytes
                        count_handed(task_path)
                    work_dir_items.append(
                        {
                            "id": format_work_dir_id("task", DEFAULT_PROJECT, dir_name),
                            "scope": "task",
                            "project": DEFAULT_PROJECT,
                            "session_id": primary_sid,
                            "session_name": session.name if session else "",
                            "title": (
                                (session.title if session and session.title else "")
                                or (latest_comm.title if latest_comm else "")
                                or dir_name
                            ),
                            "session_status": sess_status,
                            "path": str(task_path),
                            **_what_cleaning_takes(stats),
                            "empty": is_empty,
                            "last_active_at": last_at,
                            "in_use": in_use,
                            "can_clean": can_clean,
                            "stale": stale,
                            "referenced_by_project": referenced_proj,
                        }
                    )

            # 3. Measure remaining places (space, dsh, browser_profile) + root files
            place_measurements: dict[str, tuple[bool, int | None, bool]] = {}
            ta_total = work_dirs_bytes + ta_transcript_bytes + ta_other_bytes
            work_dirs_bytes += ad_hoc_work_bytes
            place_measurements["task_agents"] = (
                ta_exists,
                ta_total if ta_exists else None,
                ta_work_dirs_whole and transcript_whole and ta_other_whole,
            )
            place_measurements["worktrees"] = (wt_root_exists, wt_total_bytes if wt_root_exists else None, wt_whole)

            other_place_bytes: dict[str, tuple[bool, int, bool]] = {}
            for place in places_spec:
                key = place["key"]
                if key in place_measurements:
                    continue
                p = Path(place["path"])
                stats = measure_dir(p, deadline)
                place_measurements[key] = (stats.exists, stats.bytes if stats.exists else None, stats.whole)
                other_place_bytes[key] = (stats.exists, stats.bytes, stats.whole)

            # Top-level files in <root> (ledger.db, json configs)
            root_other_bytes = 0
            root_other_whole = True
            if root.is_dir() and not _is_reparse_link(root):
                try:
                    with os.scandir(_fs(root)) as entries:
                        for entry in entries:
                            try:
                                st = entry.stat(follow_symlinks=False)
                                if stat.S_ISREG(st.st_mode):
                                    root_other_bytes += int(st.st_size)
                            except OSError:
                                root_other_whole = False
                                continue
                except OSError:
                    root_other_whole = False

            # One that has only what was handed over left in it was cleaned: there is nothing to clean in it
            # any more, and what it has is counted with the rest that was handed over.
            work_dir_items = [
                item
                for item in work_dir_items
                if item["file_count"] or item["empty"] or not item["bytes_whole"] or not item["can_clean"]
            ]

            # Sort items: cleanable first so protected/in-use entries cannot hide
            # smaller cleanable items behind STORAGE_MAX_ITEMS, then largest, then oldest.
            wt_items.sort(
                key=lambda item: (not item["can_clean"], -(item["bytes"] or 0), item["updated_at"] or 0.0, item["id"])
            )
            work_dir_items.sort(
                key=lambda item: (
                    not item["can_clean"],
                    -(item["bytes"] or 0),
                    item["last_active_at"] or 0.0,
                    item["id"],
                )
            )

            wt_more = max(0, len(wt_items) - STORAGE_MAX_ITEMS)
            wd_more = max(0, len(work_dir_items) - STORAGE_MAX_ITEMS)

            places_out = [
                {
                    **place,
                    "exists": place_measurements[place["key"]][0],
                    "bytes": place_measurements[place["key"]][1],
                    "bytes_whole": place_measurements[place["key"]][2],
                }
                for place in places_spec
            ]

            space_exists, space_bytes, space_whole = other_place_bytes.get("space", (False, 0, True))
            dsh_exists, dsh_bytes, dsh_whole = other_place_bytes.get("dsh", (False, 0, True))
            browser_exists, browser_bytes, browser_whole = other_place_bytes.get("browser_profile", (False, 0, True))
            headless_exists, headless_bytes, headless_whole = other_place_bytes.get(
                "browser_headless_profile", (False, 0, True)
            )

            _backups, backup_bytes, backups_whole = other_place_bytes.get("account_backups", (False, 0, True))
            _agents, agents_bytes, agents_whole = other_place_bytes.get("agents", (False, 0, True))

            categories = [
                {
                    "key": "worktrees",
                    "bytes": wt_total_bytes,
                    "bytes_whole": wt_whole,
                    "count": len(wt_items),
                    "reclaimable_bytes": wt_reclaimable,
                    "cleanable": True,
                },
                {
                    "key": "work_dirs",
                    "bytes": work_dirs_bytes,
                    "bytes_whole": work_dirs_whole,
                    "count": len(work_dir_items),
                    "reclaimable_bytes": work_dirs_reclaimable,
                    "cleanable": True,
                },
                {
                    "key": "transcripts",
                    "bytes": transcript_bytes,
                    "bytes_whole": transcript_whole,
                    "count": transcript_sessions,
                    "reclaimable_bytes": transcript_reclaimable,
                    "cleanable": True,
                },
                {
                    "key": "space",
                    "bytes": space_bytes if space_exists else 0,
                    "bytes_whole": space_whole,
                    "count": 0,
                    "reclaimable_bytes": 0,
                    "cleanable": False,
                },
                {
                    "key": "dsh",
                    "bytes": dsh_bytes if dsh_exists else 0,
                    "bytes_whole": dsh_whole,
                    "count": 0,
                    "reclaimable_bytes": 0,
                    "cleanable": False,
                },
                {
                    "key": "browser_profile",
                    "bytes": (browser_bytes if browser_exists else 0) + (headless_bytes if headless_exists else 0),
                    "bytes_whole": browser_whole and headless_whole,
                    "count": 0,
                    "reclaimable_bytes": 0,
                    "cleanable": False,
                },
                {
                    "key": "other",
                    "bytes": root_other_bytes + ta_other_bytes + backup_bytes + agents_bytes,
                    "bytes_whole": root_other_whole and ta_other_whole and backups_whole and agents_whole,
                    "count": 0,
                    "reclaimable_bytes": 0,
                    "cleanable": False,
                },
            ]
            total_bytes = sum(cat["bytes"] for cat in categories)
            total_whole = all(cat["bytes_whole"] for cat in categories)
            reclaimable_bytes = wt_reclaimable + work_dirs_reclaimable + transcript_reclaimable
            disk = _disk_usage_of(root)

            return {
                "disk": {**disk, "level": disk_level(disk["free"])} if disk is not None else None,
                "total_bytes": total_bytes,
                "total_whole": total_whole,
                "reclaimable_bytes": reclaimable_bytes,
                "categories": categories,
                "places": places_out,
                "worktrees": wt_items[:STORAGE_MAX_ITEMS],
                "worktrees_more": wt_more,
                "work_dirs": work_dir_items[:STORAGE_MAX_ITEMS],
                "work_dirs_more": wd_more,
                "transcripts": {
                    "bytes": transcript_bytes,
                    "bytes_whole": transcript_whole,
                    "sessions": transcript_sessions,
                    "expired_count": expired_transcript_count,
                    "expired_bytes": expired_transcript_bytes,
                    "outputs_count": outputs_count,
                    "outputs_bytes": outputs_bytes,
                },
                # What the task agents handed over, of what may be cleaned now: no other cleaning removes it.
                # To have it removed, ``upto`` and the ids are given back (``HandedSeen``).
                "handed": {
                    "count": len(handed_files),
                    "bytes": sum(each["bytes"] for each in handed_files),
                    "upto": handed.upto,
                    "files": sorted(handed_files, key=lambda each: (-each["bytes"], each["name"], each["id"])),
                },
                "settings": policy,
            }

        return await asyncio.to_thread(scan)

    # -- open path resolution (strictly by validated id, never raw path) --

    async def resolve_open_path(self, kind: str, item_id: str) -> Path:
        """Resolve an item id to a directory path that may be opened in the file manager."""
        if kind == "place":
            path = next((Path(place["path"]) for place in self._places() if place["key"] == item_id), None)
            if path is None:
                raise ValueError("bad_place")
            if item_id in ("worktrees", "task_agents"):
                safety = await asyncio.to_thread(_classify_path_safety, path, self._paths.root())
                if safety == "missing":
                    raise FileNotFoundError("place_missing")
                if safety != "ok":
                    raise ValueError("bad_place")
            if not await asyncio.to_thread(path.is_dir):
                raise FileNotFoundError("place_missing")
            return path
        if kind == "work_dir":
            scope, project, session_id = parse_work_dir_id(item_id)
            if scope == "task" and session_id is not None:
                root = self._paths.root()
                target = self._paths.ad_hoc_tasks_root() / session_id
            else:
                root = self._paths.root() / "task_agents"
                target = (
                    self._paths.work_dir(session_id, project)
                    if scope == "session" and session_id is not None
                    else self._paths.project_work_dir(project)
                )
            safety = await asyncio.to_thread(_classify_path_safety, target, root)
            if safety == "missing":
                raise FileNotFoundError("place_missing")
            if safety != "ok":
                raise ValueError("bad_work_dir")
            if not await asyncio.to_thread(target.is_dir):
                raise FileNotFoundError("place_missing")
            return target
        if kind == "worktree":
            name = worktree_name(item_id)
            if await asyncio.to_thread(self._paths.ledger_db().is_file):
                row = await self._ledger.get_tree(name)
                if row is not None:
                    wt_root_dir = Path(row.path)
                    wt_safety = await asyncio.to_thread(_classify_path_safety, wt_root_dir, self._paths.worktrees_dir())
                    if wt_safety == "missing":
                        raise FileNotFoundError("place_missing")
                    if wt_safety != "ok":
                        raise ValueError("bad_worktree")
                    target = Path(row.workdir or row.path)
                    if not _same_path(target, wt_root_dir):
                        target_safety = await asyncio.to_thread(_classify_path_safety, target, wt_root_dir)
                        if target_safety == "missing":
                            raise FileNotFoundError("place_missing")
                        if target_safety != "ok":
                            raise ValueError("bad_worktree")
                    if not await asyncio.to_thread(target.is_dir):
                        raise FileNotFoundError("place_missing")
                    return target
            target = self._paths.worktree_dir(name)
            safety = await asyncio.to_thread(_classify_path_safety, target, self._paths.worktrees_dir())
            if safety == "missing":
                raise FileNotFoundError("place_missing")
            if safety != "ok":
                raise ValueError("bad_worktree")
            if not await asyncio.to_thread(target.is_dir):
                raise FileNotFoundError("place_missing")
            return target
        raise ValueError("bad_kind")

    # -- manual cleanup: working directories ------------------------------

    async def clean_work_dirs(self, ids: list[str]) -> dict[str, Any]:
        """Clean the specified host-owned working directories, refusing any that are in use or project-referenced."""
        if not isinstance(ids, list) or not ids or len(ids) > _MAX_CLEAN_IDS:
            raise ValueError("bad_ids")
        unique_ids = list(dict.fromkeys(ids))
        parsed = [(item_id, parse_work_dir_id(item_id)) for item_id in unique_ids]

        cleaned: list[str] = []
        failed: list[dict[str, str]] = []
        freed_total = 0
        session_index = _SessionWorkdirIndex()
        has_ledger = await asyncio.to_thread(self._paths.ledger_db().is_file)
        if has_ledger:
            await self._refresh_session_index(session_index)
        handed = HandedRecord(self._ledger if has_ledger else None)

        for item_id, (scope, project, session_id) in parsed:
            outcome, freed = await self._clean_one_work_dir(
                scope,
                project,
                session_id,
                handed=handed,
                skip_project_referenced=True,
                session_index=session_index,
            )
            freed_total += freed
            if outcome == "cleaned":
                cleaned.append(item_id)
            else:
                failed.append({"id": item_id, "code": outcome})
        return {"cleaned": cleaned, "freed_bytes": freed_total, "failed": failed}

    async def _clean_one_work_dir(
        self,
        scope: str,
        project: str,
        session_id: str | None,
        *,
        handed: HandedRecord | None = None,
        handed_done: dict[str, Any] | None = None,
        until: float | None = None,
        skip_project_referenced: bool = False,
        session_index: _SessionWorkdirIndex | None = None,
        expected_kept_days: int | None = None,
    ) -> tuple[str, int]:
        """Remove one validated host-owned ``work/`` directory, but for what was handed over; or that alone (``handed_done``).

        Returns ``(outcome, freed_bytes)`` where ``outcome`` is ``cleaned``,
        ``not_found``, ``in_use``, ``recent``, ``scan_incomplete``,
        ``not_removed``, ``unsafe_path``, or ``nothing_else`` (all that is in
        it was handed over, and stays). With ``handed_done`` it is ``cleaned``
        when none of the files that were to go is left, and how many went and
        how many did not is added to its ``cleaned`` and ``skipped``.
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        ta_root = self._paths.root() / "task_agents"
        projects_root = ta_root / "projects"

        if handed is None:
            has_record = await asyncio.to_thread(self._paths.ledger_db().is_file)
            handed = HandedRecord(self._ledger if has_record else None)

        async def concerned() -> Handed:
            return await handed.under(target) if handed_done is None else (await handed.chosen(target))[0]

        def remove(directory: Path, root: Path, *, handed: Handed, **guards: Any) -> tuple[bool, int]:
            if handed_done is None:
                return remove_dir_safely(directory, root, handed=handed, **guards)
            gone, left, freed_here = remove_handed(directory, root, handed, **guards)
            handed_done["cleaned"] += gone
            handed_done["skipped"] += left
            return not left, freed_here

        if scope == "project":
            target = self._paths.project_work_dir(project)
            norm_target = os.path.normcase(os.path.normpath(str(target)))
            families = getattr(self._task_agents, "families", None)
            placing_lock = getattr(families, "placing", None)
            placing_cm = placing_lock if placing_lock is not None else contextlib.nullcontext()
            # Acquire _project_lock before families.placing (matching service.open_session / derive_leader)
            # and hold all existing sessions of the project so no commission can start into target mid-delete.
            async with self._project_lock, placing_cm:
                if await self._project_busy(project) is not None:
                    return "in_use", 0
                workdir_hold = self._task_agents.hold_workdir(target)
                if workdir_hold is None:
                    return "in_use", 0
                held_sids: list[str] = []
                try:
                    if await asyncio.to_thread(self._paths.ledger_db().is_file):
                        idx = session_index if session_index is not None else _SessionWorkdirIndex()
                        await self._refresh_session_index(idx)
                        to_hold = idx.matching_project(project) | await asyncio.to_thread(
                            idx.matching_workdir, norm_target
                        )
                        for sid in sorted(to_hold):
                            if not self._task_agents.hold_files(sid, drop_idle_timer=False):
                                return "in_use", 0
                            held_sids.append(sid)
                    if await self._project_busy(project) is not None:
                        return "in_use", 0
                    _active_ids, live_workdirs, active_project_workdirs = await self._busy_workdirs(
                        exclude_session_ids=frozenset(held_sids),
                        synchronize_projects=skip_project_referenced,
                    )
                    if await asyncio.to_thread(_any_path_is_or_inside, live_workdirs, norm_target):
                        return "in_use", 0
                    if skip_project_referenced and (
                        active_project_workdirs is None
                        or await asyncio.to_thread(_any_path_is_or_inside, active_project_workdirs, norm_target)
                    ):
                        return "in_use", 0
                    safety = await asyncio.to_thread(_classify_path_safety, target, ta_root)
                    if safety == "missing":
                        return "not_found", 0
                    if safety != "ok":
                        return "unsafe_path", 0
                    hold_guard = getattr(self._task_agents, "workdir_hold_guard", None)
                    guard = hold_guard(workdir_hold) if callable(hold_guard) else None
                    if guard is not None:
                        op_lock, veto_check = guard
                        if veto_check():
                            return "in_use", 0
                    else:
                        is_vetoed = getattr(self._task_agents, "is_workdir_clear_vetoed", None)
                        op_lock = None
                        veto_check = (lambda: bool(is_vetoed(workdir_hold))) if callable(is_vetoed) else None
                        if veto_check is not None and await asyncio.to_thread(veto_check):
                            return "in_use", 0
                    keep = await concerned()
                    if handed_done is None and keep and await asyncio.to_thread(nothing_but_handed, target, keep):
                        return "nothing_else", 0
                    try:
                        removed, freed = await to_thread_through_cancellation(
                            lambda: remove(target, ta_root, should_abort=veto_check, op_lock=op_lock, handed=keep)
                        )
                    except ValueError:
                        return "unsafe_path", 0
                    if not removed and veto_check is not None and (
                        veto_check() if guard is not None else await asyncio.to_thread(veto_check)
                    ):
                        return "in_use", freed
                    return ("cleaned" if removed else "not_removed"), freed
                finally:
                    for sid in held_sids:
                        self._task_agents.release_files(sid)
                    self._task_agents.release_workdir(workdir_hold)

        assert session_id is not None
        if scope == "task":
            dir_name = safe_segment(session_id, "task workdir")
            allowed_root = self._paths.root()
            target = self._paths.ad_hoc_tasks_root() / dir_name
        else:
            allowed_root = ta_root
            target = self._paths.work_dir(session_id, project)
        norm_target = os.path.normcase(os.path.normpath(str(target)))
        workdir_hold = self._task_agents.hold_workdir(target)
        if workdir_hold is None:
            return "in_use", 0
        held_sids: list[str] = []
        try:
            has_ledger = await asyncio.to_thread(self._paths.ledger_db().is_file)
            if scope == "session":
                if not self._task_agents.hold_files(session_id, drop_idle_timer=False):
                    return "in_use", 0
                held_sids.append(session_id)
                if has_ledger:
                    # Hold every descendant fork of this session and every other session whose
                    # workdir is inside target so none can start concurrently while target is deleted.
                    idx = session_index if session_index is not None else _SessionWorkdirIndex()
                    await self._refresh_session_index(idx)
                    descendants = await self._descendant_forks(session_id)
                    extra_sids: set[str] = {copy.id for copy in descendants} | await asyncio.to_thread(
                        idx.matching_workdir, norm_target
                    )
                    for sid in sorted(extra_sids - {session_id}):
                        if not self._task_agents.hold_files(sid, drop_idle_timer=False):
                            return "in_use", 0
                        held_sids.append(sid)

                    session = await self._ledger.get_session(session_id)
                    if session is not None:
                        if session.status in _BUSY_SESSION_STATUSES:
                            return "in_use", 0
                        if await self._ledger.select(session_id=session_id, statuses=ACTIVE_STATUSES, limit=1):
                            return "in_use", 0
                        if until is not None and session.last_active_at > until:
                            return "recent", 0
                        # Re-scan descendants after acquiring holds so any fork created in the window is covered.
                        descendants = await self._descendant_forks(session_id)
                        held_set = set(held_sids)
                        for copy in descendants:
                            if copy.id not in held_set:
                                if not self._task_agents.hold_files(copy.id, drop_idle_timer=False):
                                    return "in_use", 0
                                held_sids.append(copy.id)
                                held_set.add(copy.id)
                            if copy.status in _BUSY_SESSION_STATUSES:
                                return "in_use", 0
                            if await self._ledger.select(session_id=copy.id, statuses=ACTIVE_STATUSES, limit=1):
                                return "in_use", 0
                            if until is not None and copy.status != "cleared" and copy.last_active_at > until:
                                return "recent", 0
            else:
                if has_ledger:
                    idx = session_index if session_index is not None else _SessionWorkdirIndex()
                    await self._refresh_session_index(idx)
                    matched = await asyncio.to_thread(idx.matching_workdir, norm_target)
                    to_hold: set[str] = set(matched)
                    for sid in sorted(matched):
                        for copy in await self._descendant_forks(sid):
                            to_hold.add(copy.id)
                    for sid in sorted(to_hold):
                        if not self._task_agents.hold_files(sid, drop_idle_timer=False):
                            return "in_use", 0
                        held_sids.append(sid)
                    # Re-check index and descendants after acquiring holds so any session or fork
                    # created in the window is also held and inspected.
                    await self._refresh_session_index(idx)
                    matched_after = await asyncio.to_thread(idx.matching_workdir, norm_target)
                    held_set = set(held_sids)
                    for sid in sorted(matched_after):
                        if sid not in held_set:
                            if not self._task_agents.hold_files(sid, drop_idle_timer=False):
                                return "in_use", 0
                            held_sids.append(sid)
                            held_set.add(sid)
                        for copy in await self._descendant_forks(sid):
                            if copy.id not in held_set:
                                if not self._task_agents.hold_files(copy.id, drop_idle_timer=False):
                                    return "in_use", 0
                                held_sids.append(copy.id)
                                held_set.add(copy.id)
                    for sid in list(held_sids):
                        sess = await self._ledger.get_session(sid)
                        if sess is None:
                            continue
                        if sess.status in _BUSY_SESSION_STATUSES:
                            return "in_use", 0
                        if await self._ledger.select(session_id=sid, statuses=ACTIVE_STATUSES, limit=1):
                            return "in_use", 0
                        if until is not None:
                            is_primary = sid in matched_after
                            if (is_primary or sess.status != "cleared") and sess.last_active_at > until:
                                return "recent", 0
            _active_ids, live_workdirs, active_project_workdirs = await self._busy_workdirs(
                exclude_session_ids=frozenset(held_sids),
                synchronize_projects=skip_project_referenced,
            )
            if await asyncio.to_thread(_any_path_is_or_inside, live_workdirs, norm_target):
                return "in_use", 0
            if skip_project_referenced and (
                active_project_workdirs is None
                or await asyncio.to_thread(_any_path_is_or_inside, active_project_workdirs, norm_target)
            ):
                return "in_use", 0
            safety = await asyncio.to_thread(_classify_path_safety, target, allowed_root)
            if safety == "missing":
                return "not_found", 0
            if safety != "ok":
                return "unsafe_path", 0
            keep = await concerned()
            if until is not None:
                from config.nekopower_settings import STORAGE_AUTO_CLEAN_SCAN_SECONDS

                mtime, whole = await asyncio.to_thread(newest_mtime_of, target, STORAGE_AUTO_CLEAN_SCAN_SECONDS)
                if not whole:
                    return "scan_incomplete", 0
                if mtime is not None and mtime > until:
                    return "recent", 0
                if expected_kept_days is not None:
                    live_policy = await self.settings.get()
                    if (
                        not live_policy["auto_clean_work_dirs"]
                        or live_policy["work_dir_kept_days"] != expected_kept_days
                    ):
                        return "policy_changed", 0
            if handed_done is None and keep:
                # By itself, this look too has only the time there is for one.
                by = math.inf if until is None else time.monotonic() + STORAGE_AUTO_CLEAN_SCAN_SECONDS
                there = await asyncio.to_thread(measure_dir, target, by, handed=keep)
                if until is not None and not there.whole:
                    return "scan_incomplete", 0
                if there.only_handed:
                    return "nothing_else", 0

            hold_guard = getattr(self._task_agents, "workdir_hold_guard", None)
            guard = hold_guard(workdir_hold) if callable(hold_guard) else None
            if guard is not None:
                op_lock, veto_check = guard
            else:
                is_vetoed = getattr(self._task_agents, "is_workdir_clear_vetoed", None)
                op_lock = None
                veto_check = (lambda: bool(is_vetoed(workdir_hold))) if callable(is_vetoed) else None

            def _verify_and_remove() -> tuple[str, int]:
                saved_times: list[tuple[str, tuple[int, int], frozenset[str]]] = []
                if veto_check is not None and veto_check():
                    return "in_use", 0
                if until is not None:
                    from config.nekopower_settings import STORAGE_AUTO_CLEAN_SCAN_SECONDS
                    from nekopower.host.worktrees import _snapshot_dir_times

                    if expected_kept_days is not None and not self.settings.allows_auto_clean(
                        "work_dirs", expected_kept_days
                    ):
                        return "policy_changed", 0
                    saved_times = _snapshot_dir_times(target, skip_names=frozenset())
                    recheck_mtime, recheck_whole = newest_mtime_of(target, STORAGE_AUTO_CLEAN_SCAN_SECONDS)
                    if not recheck_whole:
                        return "scan_incomplete", 0
                    if recheck_mtime is not None and recheck_mtime > until:
                        return "recent", 0
                    if expected_kept_days is not None and not self.settings.allows_auto_clean(
                        "work_dirs", expected_kept_days
                    ):
                        return "policy_changed", 0
                if veto_check is not None and veto_check():
                    return "in_use", 0
                removed, freed = remove(target, allowed_root, should_abort=veto_check, op_lock=op_lock, handed=keep)
                if not removed and saved_times and os.path.lexists(_fs(target)):
                    from nekopower.host.worktrees import _restore_surviving_dir_times

                    _restore_surviving_dir_times(saved_times)
                if not removed and veto_check is not None and veto_check():
                    return "in_use", freed
                return ("cleaned" if removed else "not_removed"), freed

            try:
                outcome, freed = await to_thread_through_cancellation(_verify_and_remove)
            except ValueError:
                return "unsafe_path", 0
            if outcome == "cleaned" and scope == "session":
                await asyncio.to_thread(_prune_empty_parents, target.parent, projects_root)
            return outcome, freed
        finally:
            for sid in held_sids:
                self._task_agents.release_files(sid)
            self._task_agents.release_workdir(workdir_hold)

    # -- manual cleanup: worktrees ----------------------------------------

    async def clean_worktrees(self, ids: list[str]) -> dict[str, Any]:
        """Discard tracked left-over worktrees, retry ``discarding`` ones, or remove orphans."""
        if not isinstance(ids, list) or not ids or len(ids) > _MAX_CLEAN_IDS:
            raise ValueError("bad_ids")
        unique_ids = list(dict.fromkeys(ids))
        validated = [worktree_name(item_id) for item_id in unique_ids]

        cleaned: list[str] = []
        deferred: list[str] = []
        failed: list[dict[str, str]] = []
        freed_total = 0

        for tree_id in validated:
            row = await self._ledger.get_tree(tree_id) if await asyncio.to_thread(self._paths.ledger_db().is_file) else None
            path_to_measure = Path(row.path) if row is not None else self._paths.worktree_dir(tree_id)
            wt_safety = await asyncio.to_thread(_classify_path_safety, path_to_measure, self._paths.worktrees_dir())
            if wt_safety not in ("ok", "missing"):
                failed.append({"id": tree_id, "code": "unsafe_path"})
                continue
            if wt_safety == "ok":
                pre = await asyncio.to_thread(measure_dir, path_to_measure, time.monotonic() + 0.25)
                est_bytes = pre.bytes if pre.exists else 0
            else:
                est_bytes = 0

            if row is not None:
                if row.state == "discarding":
                    try:
                        removed = await self._task_agents.retry_discarded_tree(tree_id)
                    except LookupError:
                        cleaned.append(tree_id)
                        continue
                    except ValueError as exc:
                        failed.append({"id": tree_id, "code": str(exc)})
                        continue
                    if removed:
                        cleaned.append(tree_id)
                        freed_total += est_bytes
                    else:
                        deferred.append(tree_id)
                    continue
                try:
                    outcome = await self._task_agents.discard_tree(tree_id)
                except LookupError:
                    failed.append({"id": tree_id, "code": "no_worktree"})
                    continue
                except ValueError as exc:
                    failed.append({"id": tree_id, "code": str(exc)})
                    continue
                if outcome.get("removed"):
                    cleaned.append(tree_id)
                    freed_total += est_bytes
                else:
                    deferred.append(tree_id)
            else:
                try:
                    outcome = await self._task_agents.remove_orphan_worktree(tree_id)
                except ValueError as exc:
                    failed.append({"id": tree_id, "code": str(exc)})
                    continue
                reported_freed = outcome.get("freed_bytes")
                if reported_freed is not None:
                    freed_total += int(reported_freed)
                elif outcome.get("removed"):
                    freed_total += est_bytes
                if outcome.get("removed"):
                    cleaned.append(tree_id)
                else:
                    failed.append({"id": tree_id, "code": "not_removed"})

        return {"cleaned": cleaned, "deferred": deferred, "freed_bytes": freed_total, "failed": failed}

    # -- manual cleanup: transcripts & outputs ----------------------------

    async def clean_transcripts(self, mode: str = "expired", seen: HandedSeen | None = None) -> dict[str, Any]:
        """Clean expired session transcripts (``expired``), inactive tool output caches (``outputs``), or the files handed over (``handed``).

        The first two leave the files that were handed over where they are.
        The last removes those the overview counted and the user was told of
        (``seen``), and nothing else. It says how many files it was, and how
        many others there are by now (``newer``), which stay.
        """
        if mode not in ("expired", "outputs", "handed"):
            raise ValueError("bad_mode")
        if mode == "handed" and seen is None:
            raise ValueError("bad_ids")
        if self._space_keeper is None:
            return {"cleaned": 0, "freed_bytes": 0, "skipped": 0}
        if mode == "expired":
            return await self._space_keeper.clean_expired_sessions_now()
        if mode == "outputs":
            return await self._space_keeper.clean_inactive_outputs_now()
        done: dict[str, Any] = {"cleaned": 0, "freed_bytes": 0, "skipped": 0, "newer": 0}
        if not await asyncio.to_thread(self._paths.ledger_db().is_file):
            return done
        record = HandedRecord(self._ledger, seen)
        try:
            await self._space_keeper.clean_inactive_outputs_now(handed_files=record, done=done)
            await self._clean_handed_in_work_dirs(record, done)
            # What the user was told would go and is there still, for whatever reason: also where its session is at work again.
            left = await record.left()
            done["skipped"] = await asyncio.to_thread(
                lambda: sum(handed_there(directory, handed_here)[0] for directory, handed_here in left.items())
            )
        except (OSError, sqlite3.Error):
            if not done["cleaned"]:
                raise
            # What is gone is gone, and is said to be; that there is more left, too.
            logger.warning("cleaning the files handed over stopped halfway", exc_info=True)
            done["skipped"] += 1
        return done

    async def _clean_handed_in_work_dirs(self, record: HandedRecord, done: dict[str, Any]) -> None:
        """Remove the files handed over that lie in host-owned working directories nothing is worked on in, adding to ``done``."""
        handed = await record.all()
        projects_root = self._paths.root() / "task_agents" / "projects"

        def find() -> list[tuple[str, str, str | None, Path]]:
            places: list[tuple[str, str, str | None, Path]] = [
                ("session", project, session_id, self._paths.work_dir(session_id, project))
                for project, session_id in self._find_session_work_dirs(projects_root)
            ]
            ad_hoc_root = self._paths.ad_hoc_tasks_root()
            places += [
                ("task", DEFAULT_PROJECT, name, ad_hoc_root / name)
                for name in self._find_ad_hoc_work_dirs(self._paths.root(), ad_hoc_root)
            ]
            places += [
                ("project", project, None, self._paths.project_work_dir(project))
                for project in self._find_projects(projects_root)
            ]
            return [place for place in places if handed.surely_under(place[3])]

        session_index = _SessionWorkdirIndex()
        await self._refresh_session_index(session_index)
        for scope, project, name, directory in await asyncio.to_thread(find):
            outcome, freed = await self._clean_one_work_dir(
                scope,
                project,
                name,
                handed=record,
                handed_done=done,
                skip_project_referenced=True,
                session_index=session_index,
            )
            done["freed_bytes"] += freed
            if outcome in ("cleaned", "not_removed"):
                # (Of one that is worked in none is counted among those that can be cleaned, before as after.)
                _goes, others = await record.chosen(directory)
                done["newer"] += (await asyncio.to_thread(handed_there, directory, others))[0]

    # -- automatic cleanup (called from SpaceKeeper.tidy) -----------------

    async def reap_work_dirs(self, now: float, state: dict[str, Any]) -> None:
        """Automatically remove old idle session ``work/`` directories during upkeep."""
        policy = await self.settings.get()
        if not policy["auto_clean_work_dirs"]:
            return
        kept_days = policy["work_dir_kept_days"]
        due = now - kept_days * 86400.0
        until, note = _confirmed_cutoff(
            state, now, due, until_key=_WORK_DIRS_DUE_KEY, seen_key=_WORK_DIRS_SEEN_KEY
        )
        if note:
            await self._space.write_state(**{_WORK_DIRS_DUE_KEY: due, _WORK_DIRS_SEEN_KEY: now})
        if until is None:
            return

        projects_root = self._paths.root() / "task_agents" / "projects"
        session_candidates = await asyncio.to_thread(self._find_session_work_dirs, projects_root)
        ad_hoc_candidates = await asyncio.to_thread(
            self._find_ad_hoc_work_dirs, self._paths.root(), self._paths.ad_hoc_tasks_root()
        )
        candidates: list[tuple[str, str, str]] = [
            ("session", project, session_id) for project, session_id in session_candidates
        ] + [
            ("task", DEFAULT_PROJECT, dir_name) for dir_name in ad_hoc_candidates
        ]
        if not candidates:
            return
        session_index = _SessionWorkdirIndex()
        has_ledger = await asyncio.to_thread(self._paths.ledger_db().is_file)
        if has_ledger:
            await self._refresh_session_index(session_index)
        handed = HandedRecord(self._ledger if has_ledger else None)
        removed = 0
        skipped_incomplete = 0
        for scope, project, session_id in candidates:
            live_policy = await self.settings.get()
            if not live_policy["auto_clean_work_dirs"] or live_policy["work_dir_kept_days"] != kept_days:
                break
            outcome, _freed = await self._clean_one_work_dir(
                scope,
                project,
                session_id,
                handed=handed,
                until=until,
                skip_project_referenced=True,
                session_index=session_index,
                expected_kept_days=kept_days,
            )
            if outcome == "policy_changed":
                break
            if outcome == "cleaned":
                removed += 1
            elif outcome == "scan_incomplete":
                skipped_incomplete += 1
        if removed:
            logger.info("task agent storage: automatically cleaned %d expired working director(y/ies)", removed)
        if skipped_incomplete:
            logger.info(
                "task agent storage: skipped %d working director(y/ies) during upkeep due to incomplete freshness scan",
                skipped_incomplete,
            )

    @staticmethod
    def _find_ad_hoc_work_dirs(root: Path, ad_hoc_root: Path) -> list[str]:
        """Blocking: list safe directory names under ``workspaces/_default/tasks/``."""
        if _classify_path_safety(ad_hoc_root, root) != "ok":
            return []
        found: list[str] = []
        try:
            with os.scandir(_fs(ad_hoc_root)) as entries:
                for entry in entries:
                    dir_name = entry.name
                    child = ad_hoc_root / dir_name
                    if _is_reparse_link(child):
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        safe_segment(dir_name, "task workdir")
                    except (OSError, ValueError):
                        continue
                    found.append(dir_name)
        except OSError:
            return found
        return found

    @staticmethod
    def _find_projects(projects_root: Path) -> list[str]:
        """Blocking: list the projects that have a directory, by name."""
        found: list[str] = []
        try:
            if not projects_root.is_dir() or _is_reparse_link(projects_root):
                return found
            with os.scandir(_fs(projects_root)) as entries:
                for entry in entries:
                    if _is_reparse_link(projects_root / entry.name):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            found.append(safe_segment(entry.name, "project"))
                    except (OSError, ValueError):
                        continue
        except OSError:
            return found
        return found

    @staticmethod
    def _find_session_work_dirs(projects_root: Path) -> list[tuple[str, str]]:
        """Blocking: list ``(project, session_id)`` pairs whose ``work/`` directory exists."""
        try:
            if not projects_root.is_dir() or _is_reparse_link(projects_root):
                return []
        except OSError:
            return []
        found: list[tuple[str, str]] = []
        try:
            with os.scandir(_fs(projects_root)) as proj_entries:
                for proj_entry in proj_entries:
                    proj_name = proj_entry.name
                    proj_path = projects_root / proj_name
                    if _is_reparse_link(proj_path):
                        continue
                    try:
                        if not proj_entry.is_dir(follow_symlinks=False):
                            continue
                        safe_segment(proj_name, "project")
                    except (OSError, ValueError):
                        continue
                    sessions_dir = proj_path / "sessions"
                    try:
                        if not sessions_dir.is_dir() or _is_reparse_link(sessions_dir):
                            continue
                    except OSError:
                        continue
                    try:
                        with os.scandir(_fs(sessions_dir)) as sess_entries:
                            for sess_entry in sess_entries:
                                sess_id = sess_entry.name
                                sess_path = sessions_dir / sess_id
                                if _is_reparse_link(sess_path):
                                    continue
                                try:
                                    if not sess_entry.is_dir(follow_symlinks=False):
                                        continue
                                    safe_segment(sess_id, "session id")
                                except (OSError, ValueError):
                                    continue
                                work_path = sess_path / _WORK_NAME
                                try:
                                    if work_path.is_dir() and not _is_reparse_link(work_path):
                                        found.append((proj_name, sess_id))
                                except OSError:
                                    continue
                    except OSError:
                        continue
        except OSError:
            return found
        return found

    async def reap_worktrees(self, now: float, state: dict[str, Any]) -> None:
        """Retry ``discarding`` worktrees and automatically expire old left-over worktrees."""
        # Always retry worktrees the user already explicitly discarded.
        retried = await self._task_agents.retry_discarded_trees(include_expired=False)
        if retried:
            logger.info("task agent storage: finished removing %d previously discarded worktree(s)", retried)

        policy = await self.settings.get()
        if not policy["auto_clean_worktrees"]:
            return
        kept_days = policy["worktree_kept_days"]
        due = now - kept_days * 86400.0
        until, note = _confirmed_cutoff(
            state, now, due, until_key=_WORKTREES_DUE_KEY, seen_key=_WORKTREES_SEEN_KEY
        )
        if note:
            await self._space.write_state(**{_WORKTREES_DUE_KEY: due, _WORKTREES_SEEN_KEY: now})
        if until is None:
            return

        from config.nekopower_settings import STORAGE_AUTO_CLEAN_SCAN_SECONDS

        if not await asyncio.to_thread(self._paths.ledger_db().is_file):
            return

        def _check_worktree_mtime(path: Path) -> tuple[float | None, bool]:
            if not self.settings.allows_auto_clean("worktrees", kept_days):
                return float("inf"), True
            mtime, whole = newest_mtime_of(path, STORAGE_AUTO_CLEAN_SCAN_SECONDS, skip_git=True)
            if not self.settings.allows_auto_clean("worktrees", kept_days):
                return float("inf"), True
            return mtime, whole

        # Retry auto-expired discarding worktrees only while retention policy matches and files/dirs stay untouched.
        retried_expired = 0
        for row in await self._ledger.trees(states=("discarding",)):
            if row.reason != "expired":
                continue
            live_policy = await self.settings.get()
            if not live_policy["auto_clean_worktrees"] or live_policy["worktree_kept_days"] != kept_days:
                return
            try:
                if await self._task_agents.retry_discarded_tree(
                    row.id, until=until, check_mtime=_check_worktree_mtime
                ):
                    retried_expired += 1
            except (LookupError, ValueError):
                continue
        if retried_expired:
            logger.info("task agent storage: finished removing %d previously expired worktree(s)", retried_expired)

        rows = await self._ledger.trees(states=tuple(sorted(TREE_STATES_LEFT)))
        expired = 0
        skipped_incomplete = 0
        for row in rows:
            live_policy = await self.settings.get()
            if not live_policy["auto_clean_worktrees"] or live_policy["worktree_kept_days"] != kept_days:
                break
            if row.updated_at > until:
                continue
            try:
                outcome = await self._task_agents.expire_tree(
                    row.id,
                    until=until,
                    check_mtime=_check_worktree_mtime,
                )
            except (LookupError, ValueError):
                continue
            if outcome.get("expired"):
                expired += 1
            elif outcome.get("reason") == "scan_incomplete":
                skipped_incomplete += 1
        if expired:
            logger.info("task agent storage: automatically expired %d stale worktree(s)", expired)
        if skipped_incomplete:
            logger.info(
                "task agent storage: skipped %d worktree(s) during upkeep due to incomplete freshness scan",
                skipped_incomplete,
            )
