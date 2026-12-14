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

"""Cross-process serialization for every read and write of ``<character>/recent.json``.

This module is deliberately a leaf: it uses ``utils.file_utils``, ``filelock``
and standard-library primitives. ``memory``, ``main_routers`` and ``utils`` can all
import it without dragging in the memory god-module and without inverting the
dependency direction.

Every read and every write of a recent file must go through here. Readers are
not optional: on Windows a plain ``open()`` on the target is enough to make a
concurrent ``os.replace()`` fail with ``PermissionError``, so leaving readers
outside the lock would keep breaking writers.

Both helpers block on file IO. Call them from a worker thread
(``asyncio.to_thread``), never directly from the event loop.
"""

from __future__ import annotations

import errno
import hashlib
import itertools
import json
import logging
import math
import os
import re
import stat
import tempfile
import threading
import time
import uuid
import weakref
from contextlib import contextmanager
from typing import Any, Iterator, overload

from filelock import FileLock, Timeout as FileLockTimeout

from utils.file_utils import atomic_write_json

logger = logging.getLogger(__name__)

__all__ = [
    "RECENT_CONTEXT_PATTERN",
    "RECENT_IDEMPOTENCY_META_KEY",
    "RECENT_SUMMARY_BOUNDARY_META_KEY",
    "RECENT_SYNC_ARRIVAL_META_KEY",
    "RETIRED_KEYS_FILENAME",
    "VISIT_DIARY_KEY_RE",
    "RecentBackupCleanupError",
    "RecentFileDeletedError",
    "RecentGenerationConflictError",
    "RecentFileLockTimeout",
    "RecentLockDirectoryError",
    "acquire_recent_file_locks",
    "activate_recent_paths",
    "capture_recent_generation",
    "clear_recovery_backups_unlocked",
    "clear_recent_deletions",
    "clear_recent_redirects",
    "fence_recent_deletions_and_clear_redirects",
    "keyed_entry_keys",
    "prune_retired_keys",
    "read_keyed_payload",
    "strip_idempotency_metadata",
    "strip_summary_boundary_metadata",
    "replace_stored_summary_boundary",
    "read_retired_keys",
    "read_retired_keys_unlocked",
    "retire_removed_keyed_entries",
    "RecentPending",
    "legacy_boundary_anchor",
    "get_recent_pending",
    "get_recent_pending_unlocked",
    "get_recent_content_version_unlocked",
    "is_retired_recent_context_unlocked",
    "next_recent_context",
    "queue_recent_context",
    "recent_file_lock",
    "recent_file_access",
    "recent_file_locks",
    "read_recent_text",
    "read_recent_text_unlocked",
    "backup_corrupt_recent_unlocked",
    "read_recent_write_receipt_unlocked",
    "release_recent_file_locks",
    "restore_recent_deletions",
    "restore_recent_registry_state",
    "set_recent_pending_unlocked",
    "subscribe_recent_changes",
    "snapshot_recent_redirects",
    "snapshot_recent_deletions",
    "mark_recent_deleted",
    "merge_recent_pending_snapshot",
    "redirect_recent_paths",
    "restore_recent_redirects",
    "write_recent_payload",
    "write_recent_payload_unlocked",
]


class RecentBackupCleanupError(OSError):
    """History and pending writes were cleared, but backup removal was not confirmed."""

    # None means enumeration failed. An empty snapshot still needs directory sync.
    scope: dict[str, os.stat_result] | None = None


class RecentFileDeletedError(RuntimeError):
    """Raised when a stale writer targets a character deleted in this process."""


class RecentGenerationConflictError(RuntimeError):
    """Raised when rollback no longer owns the identity transition it would undo."""


class RecentFileLockTimeout(TimeoutError):
    """Raised when ``recent_file_access(timeout=...)`` could not take the lock in time."""


class RecentLockDirectoryError(PermissionError):
    """Raised when this account cannot create or use its recent lock directory, or finds it unsafe.

    A ``PermissionError`` carrying the original ``errno``, so existing
    ``except OSError`` handling is unchanged. The message names the directory,
    the account and the original error, which is also the ``__cause__``.
    """


# A lock wait longer than this logs a stall report (see utils/stall_report.py) and keeps waiting.
_STALL_REPORT_AFTER_SECONDS = 10.0


# ── per-account lock directory ────────────────────────────────────────────
# Lock files live in one directory per account under the temp dir. The name has
# to tell accounts apart even when they share a TEMP: sandbox accounts (Codex's
# Windows sandbox, for one) inherit the user's TEMP and may write to it. Since
# Python 3.11.10, os.makedirs(mode=0o700) on Windows gives the new directory a
# DACL for its creator only, so a directory name shared by two accounts locks
# out whichever comes second, and with it every read and write of recent.json.
_LOCK_DIRECTORY_PREFIX = 'neko-recent-locks-'
_SID_RE = re.compile(r'S-1-\d+(?:-\d+)+')
_WINDOWS_ACCOUNT: str | None = None


def _current_token_sid() -> str | None:
    """String SID of the account this process runs as, or None when it cannot be read.

    Read from the process token, not from the environment: an account that
    inherits another user's environment still has its own token.
    """
    try:
        import ctypes

        advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        # Older Pythons raise ValueError importing it outside Windows.
        import ctypes.wintypes
    except (ImportError, AttributeError, OSError, ValueError):
        return None  # Not Windows.
    wintypes = ctypes.wintypes
    try:
        # Own WinDLL instances: these prototypes never leak into ctypes.windll users.
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        token_query, token_user = 0x0008, 1
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), token_query, ctypes.byref(token)):
            return None
        try:
            size = wintypes.DWORD()
            advapi32.GetTokenInformation(token, token_user, None, 0, ctypes.byref(size))
            if not size.value:
                return None
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(token, token_user, buffer, size, ctypes.byref(size)):
                return None
            # TOKEN_USER starts with a SID_AND_ATTRIBUTES whose first member is the PSID.
            sid = ctypes.c_void_p.from_buffer(buffer).value
            text = ctypes.c_void_p()
            if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                return None
            try:
                value = ctypes.wstring_at(text.value)
            finally:
                kernel32.LocalFree(text)
        finally:
            kernel32.CloseHandle(token)
    except (OSError, ValueError, TypeError, AttributeError, ctypes.ArgumentError):
        return None
    return value if _SID_RE.fullmatch(value) else None


def _windows_account() -> str:
    """The account SID of this process; raises ``RecentLockDirectoryError`` when it cannot be read.

    No fallback name: a process locking in a directory named any other way would
    not exclude the processes of its account that did read the SID. The lookup
    reads this process's own token through basic advapi32 calls, which do not fail
    on a working Windows; where they do, refusing the lock is the safe side of
    taking one apart from the rest of the account. A lookup failing once fails that
    call only: the caller caches successes alone.
    """
    sid = _current_token_sid()
    if sid is None:
        raise RecentLockDirectoryError(
            errno.EACCES,
            'Cannot read the account SID of this process. The recent lock directory is named '
            'after it, and a lock taken anywhere else would not exclude the other processes of '
            'this account, so recent.json cannot be read or written until the SID can be read.',
        )
    return sid


def _lock_account() -> str:
    """The account the lock directory belongs to: the uid on POSIX, the SID on Windows."""
    if hasattr(os, 'getuid'):
        return str(os.getuid())
    global _WINDOWS_ACCOUNT
    if _WINDOWS_ACCOUNT is None:
        # One lookup per process: a racing second lookup yields the same value.
        _WINDOWS_ACCOUNT = _windows_account()
    return _WINDOWS_ACCOUNT


def _lock_account_tag() -> str:
    """The account part of the lock directory name.

    The uid on POSIX, as before. On Windows a hash of the SID: ASCII whatever the
    account name, and short, since a SID would add up to some 50 characters to a
    lock file path that has to stay under MAX_PATH.
    """
    if hasattr(os, 'getuid'):
        return str(os.getuid())
    return hashlib.sha256(_lock_account().encode('utf-8')).hexdigest()[:16]


def _lock_directory_error(directory: str, error: OSError, *, lock_file: bool) -> RecentLockDirectoryError:
    where = 'a lock file in the recent lock directory' if lock_file else 'the recent lock directory'
    return RecentLockDirectoryError(
        error.errno if error.errno is not None else errno.EACCES,
        f'Permission denied on {where} {directory} (account {_lock_account()}). '
        'Every read and write of recent.json takes a lock file there, so chat history stays '
        'unavailable until this account can create and open files in it: check who owns the '
        'directory and its files and their permissions, or point TEMP/TMP (TMPDIR on POSIX) at a '
        f'directory this account can use. Original error: {type(error).__name__}: {error}',
    )


# ── per-path lock registry ────────────────────────────────────────────────
# Key locks by file path, not character name: main_routers writers resolve paths by filename,
# including resolve_recent_file_path's legacy-layout fallback, and lack character-name-to-manager
# mappings. Name-based locks also fail to exclude two characters misconfigured to share one file.
# The file is the resource identity.
#
# Module-level rather than instance-level: reload_memory_components constructs a new
# CompressedRecentHistoryManager while old review/background-compression tasks retain old
# references. Instance locks offer no exclusion during that window, the same reason memory_server/runtime.py
# deliberately reuses EventLog instances.
#
# Use threading.Lock rather than asyncio.Lock:
# 1) The mutually exclusive open() and os.replace() syscalls run in to_thread
#    workers, beyond asyncio locks' cross-thread control.
# 2) Module-level asyncio.Lock binds to the current loop on contention. Recent-history unit tests each
#    use asyncio.run; the second contended test raises RuntimeError and leaves
#    the failed lock held.
# 3) threading.Lock also protects json.dumps (atomic_write_json serializes before
#    writing), preventing residual concurrent mutations from changing dict size during iteration.
# See the same pattern in memory/event_log.py and app/memory_server/gates.py.
#
# Deliberately avoid RLock: every *_unlocked helper requires caller ownership; reentrancy would merely hide
# bugs where an inner nested RMW persists the outer transaction's partially modified state.
class _RecentFileLock:
    """Keep the nonreentrant thread gate and serialize independent services."""

    def __init__(self, path):
        self._path = path
        self._thread = threading.Lock()
        # Lock files must survive character moves/deletion without recreating
        # deleted directories or colliding when two character folders merge.
        key = hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest()
        directory = _LOCK_DIRECTORY_PREFIX + _lock_account_tag()
        self._file_path = os.path.join(tempfile.gettempdir(), directory, key + '.lock')
        self._file = self._new_file_lock()
        _FORK_RESET_LOCKS.add(self)
        # (thread ident, thread name, monotonic acquire time) of the current owner, for stall reports.
        self._holder: tuple[int, str, float] | None = None

    def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
        """Block until held; with ``timeout`` (seconds) or ``blocking=False`` return False instead of waiting longer."""
        if not blocking:
            timeout = 0.0
        elif timeout is not None and timeout < 0:
            timeout = None
        deadline = None if timeout is None else time.monotonic() + timeout
        if not self._wait('thread', self._acquire_thread, deadline, report=blocking):
            return False
        # Recorded before the file stage: an in-process waiter must see this thread
        # as the holder even while it is still waiting on another process.
        current = threading.current_thread()
        self._holder = (current.ident, current.name, time.monotonic())
        try:
            # Lock files must outlive renames and deletes, and acquiring a stale
            # path must never recreate its character directory.
            directory = os.path.dirname(self._file.lock_file)
            try:
                if hasattr(os, 'getuid'):
                    os.makedirs(directory, mode=0o700, exist_ok=True)
                else:
                    # Windows: inherit the user's TEMP ACL, which names the user. mode=0o700
                    # there (Python 3.11.10+) grants SYSTEM, Administrators and the owner
                    # only, and a process run as administrator makes the Administrators
                    # group the owner, locking every later normal launch of the same
                    # account out. The per-account name already keeps other accounts out.
                    os.makedirs(directory, exist_ok=True)
                info = os.lstat(directory)
            except PermissionError as error:
                raise _lock_directory_error(directory, error, lock_file=False) from error
            except (FileExistsError, NotADirectoryError) as error:
                # A file where the directory should be.
                raise RecentLockDirectoryError(
                    error.errno, f'unsafe recent lock directory: {directory} ({type(error).__name__}: {error})',
                ) from error
            # A Windows junction passes S_ISDIR. Re-pointed while one process holds a lock
            # through it, it would hand the next process a lock file somewhere else.
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or (hasattr(os, 'getuid')
                        and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
                raise RecentLockDirectoryError(errno.EACCES, f'unsafe recent lock directory: {directory}')
            try:
                acquired = self._wait('file', self._acquire_file, deadline, report=blocking)
            except PermissionError as error:
                # filelock reports a directory this account may not create files in as
                # a bare "[WinError 5] Access is denied" on the lock file.
                raise _lock_directory_error(directory, error, lock_file=True) from error
            if not acquired:
                self._holder = None
                self._thread.release()
                return False
        except BaseException:
            self._holder = None
            self._thread.release()
            raise
        return True

    def _acquire_thread(self, timeout: float) -> bool:
        return self._thread.acquire(timeout=timeout)

    def _acquire_file(self, timeout: float) -> bool:
        try:
            self._file.acquire(timeout=timeout)
        except FileLockTimeout:
            return False
        return True

    def _wait(self, stage, attempt, deadline, *, report=True) -> bool:
        """Run one acquire stage, reporting once when it outlasts the stall threshold.

        Non-blocking probes pass ``report=False``: failing one is the expected answer, not a stall.
        """
        started = time.monotonic()
        first = _STALL_REPORT_AFTER_SECONDS
        # Decided up front: a timed acquire may return a clock tick before the deadline.
        last_slice = deadline is not None and deadline - started <= first
        if last_slice:
            first = max(0.0, deadline - started)
        if attempt(first):
            return True
        if report:
            self._report_stall(stage, time.monotonic() - started, timed_out=last_slice)
        if last_slice:
            return False
        if deadline is None:
            return attempt(-1)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if attempt(remaining):
            return True
        if report:
            self._report_stall(stage, time.monotonic() - started, timed_out=True)
        return False

    def _report_stall(self, stage, waited, *, timed_out):
        from utils.stall_report import report_stall

        outcome = '放弃等待' if timed_out else '仍在等待'
        if stage == 'file':
            # The thread lock is ours already, so the file lock is held by another process.
            message = (f'recent 文件锁跨进程等待 {waited:.1f}s（{outcome}），'
                       f'被其他进程持有: {self._path} (lock={self._file.lock_file}, pid={os.getpid()})')
            report_stall(message)
            return
        holder = self._holder
        if holder is None:
            message = f'recent 文件锁进程内等待 {waited:.1f}s（{outcome}），持有者未知: {self._path}'
            report_stall(message)
            return
        ident, name, since = holder
        message = (f'recent 文件锁进程内等待 {waited:.1f}s（{outcome}），'
                   f'持有者线程 {name} ({ident}) 已持有 {time.monotonic() - since:.1f}s: {self._path}')
        report_stall(message, holder_thread_id=ident)

    def release(self):
        self._holder = None
        try:
            self._file.release()
        finally:
            self._thread.release()

    def locked(self):
        return self._thread.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()

    def _new_file_lock(self):
        return FileLock(self._file_path, thread_local=False)

    def _reset_after_fork(self):
        """Give a fork child its own FileLock and, unless the forking thread holds it, a fresh gate.

        filelock 4 rejects instances inherited across fork. A gate another parent
        thread held at fork time would stay locked forever: that thread does not
        exist in the child. A gate the forking thread holds is kept so its release works.
        """
        # In-process state first: it cannot fail, so a failed FileLock rebuild below
        # never leaves the child with a gate it inherited.
        holder = self._holder
        if not (holder is not None and holder[0] == threading.get_ident()):
            self._thread = threading.Lock()
            self._holder = None
        self._file = self._new_file_lock()


# Every _RecentFileLock, including any a caller still references outside _LOCKS.
_FORK_RESET_LOCKS: weakref.WeakSet = weakref.WeakSet()
# (exception type name, message) of rebuilds that failed in this fork child; see _reset_file_locks_after_fork.
_FORK_RESET_FAILURES: list = []
_LOCKS: dict[str, _RecentFileLock] = {}
_LOCKS_GUARD = threading.Lock()


def legacy_boundary_anchor(index: int, kind: str, content: Any, metadata: dict) -> str:
    """Identify an unkeyed disk row across sync ID assignment, excluding phone replacements."""
    row = (index, kind, content, metadata.get(RECENT_SYNC_ARRIVAL_META_KEY) is True)
    return "row:" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


class RecentPending(list[Any]):
    """Messages waiting for persistence, including a possible disk-only settlement.

    An empty settlement can mark a dialogue already on disk. Keep that intent
    with the batch even when there are no new messages to carry metadata.
    """

    def __init__(self, messages=()):
        super().__init__(messages)
        self.copy_disk_boundary_from(messages)
        # Count ordinary append attempts against one confirmed malformed revision.
        # This follows the pending batch and is discarded on flush or replacement.
        self.corrupt_revision: tuple[str, str] | None = getattr(messages, "corrupt_revision", None)
        self.corrupt_appends: int = getattr(messages, "corrupt_appends", 0)

    def copy_disk_boundary_from(self, source) -> None:
        """Keep the settlement's owner with its target, independent of any queued rows."""
        self.disk_boundary_id: str | None = getattr(source, "disk_boundary_id", None)
        self.disk_boundary_anchor: str | None = getattr(source, "disk_boundary_anchor", None)
        self.disk_boundary_context: str | None = getattr(source, "disk_boundary_context", None)

    def clear_disk_boundary(self) -> None:
        self.disk_boundary_id = self.disk_boundary_anchor = self.disk_boundary_context = None

    def after_flush(self, history) -> RecentPending:
        """Consume persisted text even if the original disk turn could not be confirmed."""
        remaining = RecentPending()
        if self.disk_boundary_id and not any(
            meta.get(RECENT_SUMMARY_BOUNDARY_META_KEY) == self.disk_boundary_id
            for message in history for meta in _message_metadata_maps(message)
        ):
            remaining.copy_disk_boundary_from(self)
        return remaining

    @property
    def replaces_boundary(self) -> bool:
        return bool(self.disk_boundary_id) or any(
            RECENT_SUMMARY_BOUNDARY_META_KEY in meta
            for message in self for meta in _message_metadata_maps(message)
        )


_PENDING: dict[str, RecentPending] = {}
_PENDING_GUARD = threading.Lock()
_REDIRECTS: dict[str, str] = {}
_DELETED: set[str] = set()
_GENERATIONS: dict[str, int] = {}
_CONTENT_VERSIONS: dict[str, int] = {}
_CHANGE_LISTENERS: set = set()
_NEXT_GENERATION = 1


def _reset_file_locks_after_fork() -> None:
    """Rebuild cached cross-process locks in a fork child (Linux ``multiprocessing`` default).

    The launcher may populate this registry (cloudsave import at startup) before it
    forks the servers. Since filelock 4 an inherited FileLock raises on use, so each
    lock gets a fresh one (see ``_RecentFileLock._reset_after_fork``). The parent's
    on-disk lock state is unaffected: a lock it still holds keeps excluding the child
    through the new descriptor. The child runs only the forking thread, so the set is
    iterated without the guard.
    Spawn children (and every child on Windows) re-import this module and never run
    the hook. Forkserver workers are forked from the server process, so they run it
    only if that process imported this module.
    """
    # CPython only prints an at-fork hook's exception, so one failure must not leave the rest inherited.
    global _LOCKS_GUARD, _PENDING_GUARD
    # Module guards first: one another parent thread held at fork would never be released
    # here. Replacing them is safe even if the forking thread holds one: its `with` block
    # releases the object it acquired. Every reader looks the names up at call time.
    _LOCKS_GUARD = threading.Lock()
    _PENDING_GUARD = threading.Lock()
    _FORK_RESET_FAILURES.clear()  # A grandchild must not inherit its parent's record.
    for lock in list(_FORK_RESET_LOCKS):
        try:
            lock._reset_after_fork()
        except Exception as exc:
            # No output here: a write to a full, unread stdout pipe would block the hook
            # and the child's start. A lock left unrebuilt still fails loudly on use
            # (filelock raises "inherited across fork"); the cause is kept for inspection.
            # A summary, not the exception: its traceback would keep the object and this frame alive.
            try:
                message = str(exc)
            except Exception:  # A failing __str__ must not stop the remaining rebuilds.
                message = '<unprintable exception>'
            _FORK_RESET_FAILURES.append((type(exc).__name__, message))


# Only locks are rebuilt, not module state: fork children that may inherit it mid-update (plugin
# processes) never import this module, as tests/unit/test_plugin_does_not_import_fork_unsafe_state.py checks.
if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_file_locks_after_fork)


def subscribe_recent_changes(callback):
    """Subscribe a nonblocking hint after successful writes; return its cleanup."""
    with _LOCKS_GUARD:
        _CHANGE_LISTENERS.add(callback)

    def unsubscribe():
        with _LOCKS_GUARD:
            _CHANGE_LISTENERS.discard(callback)
    return unsubscribe


def _lock_key(path: Any) -> str:
    """Normalize a path into the registry key that identifies the underlying file."""
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _resolve_key_unlocked(key: str) -> str:
    seen: set[str] = set()
    while key in _REDIRECTS and key not in seen:
        seen.add(key)
        key = _REDIRECTS[key]
    return key


def recent_file_lock(path: Any) -> _RecentFileLock:
    """Return the cross-process lock guarding one recent.json path."""
    with _LOCKS_GUARD:
        key = _resolve_key_unlocked(_lock_key(path))
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _RecentFileLock(key)
            _LOCKS[key] = lock
    return lock


def _next_generation_unlocked() -> int:
    global _NEXT_GENERATION
    generation = _NEXT_GENERATION
    _NEXT_GENERATION += 1
    return generation


def capture_recent_generation(path: Any) -> tuple[str, int]:
    """Capture the current identity token before admitting a write operation."""
    key = _lock_key(path)
    with _LOCKS_GUARD:
        return (key, _GENERATIONS.get(key, 0))


@contextmanager
def recent_file_access(
    path: Any, *, expected_generation: tuple[str, int] | None = None,
    timeout: float | None = None,
) -> Iterator[str]:
    """Lock a path and retry if a completed rename redirected it while waiting.

    With ``timeout`` (seconds, shared by every retry) raise
    ``RecentFileLockTimeout`` instead of waiting longer. Only readers that can
    degrade should pass it; writers keep waiting.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    original_key = _lock_key(path)
    if expected_generation is None:
        expected_generation = capture_recent_generation(path)
    expected_key, expected_value = expected_generation
    if _lock_key(expected_key) != original_key:
        raise ValueError("recent generation token belongs to a different path")
    while True:
        with _LOCKS_GUARD:
            resolved_key = _resolve_key_unlocked(original_key)
            lock = _LOCKS.get(resolved_key)
            if lock is None:
                lock = _RecentFileLock(resolved_key)
                _LOCKS[resolved_key] = lock
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        if not lock.acquire(timeout=remaining):
            raise RecentFileLockTimeout(f"timed out after {timeout}s waiting for recent lock: {resolved_key}")
        with _LOCKS_GUARD:
            latest_key = _resolve_key_unlocked(original_key)
            latest_lock = _LOCKS.get(latest_key)
            stable = latest_key == resolved_key and latest_lock is lock
            stale = _GENERATIONS.get(original_key, 0) != expected_value
            deleted = latest_key in _DELETED
        if not stable:
            lock.release()
            continue
        if stale or deleted:
            lock.release()
            reason = "reused character name" if stale else "deleted character"
            raise RecentFileDeletedError(f"recent path belongs to a {reason}: {latest_key}")
        try:
            yield resolved_key
        finally:
            lock.release()
        return


@contextmanager
def recent_file_locks(paths: list[Any]) -> Iterator[None]:
    """Hold several physical recent-file locks in stable key order."""
    locks = acquire_recent_file_locks(paths)
    try:
        yield
    finally:
        release_recent_file_locks(locks)


def acquire_recent_file_locks(paths: list[Any]) -> list[_RecentFileLock]:
    """Acquire physical path locks for a transaction spanning multiple calls."""
    original_keys = {_lock_key(path) for path in paths}
    while True:
        with _LOCKS_GUARD:
            redirect_keys = _redirect_keys_touching_unlocked(original_keys)
            scoped_keys = original_keys | redirect_keys
            scoped_keys.update(
                _resolve_key_unlocked(key) for key in tuple(scoped_keys)
            )
            locks = []
            for key in sorted(scoped_keys):
                lock = _LOCKS.get(key)
                if lock is None:
                    lock = _RecentFileLock(key)
                    _LOCKS[key] = lock
                locks.append(lock)
        acquired = []
        try:
            for lock in locks:
                lock.acquire()
                acquired.append(lock)
        except BaseException:
            release_recent_file_locks(acquired)
            raise
        with _LOCKS_GUARD:
            latest_redirects = _redirect_keys_touching_unlocked(original_keys)
            latest_scope = original_keys | latest_redirects
            latest_scope.update(
                _resolve_key_unlocked(key) for key in tuple(latest_scope)
            )
            stable = latest_scope == scoped_keys
        if stable:
            return locks
        release_recent_file_locks(locks)


def release_recent_file_locks(locks: list[_RecentFileLock]) -> None:
    """Release locks returned by ``acquire_recent_file_locks``."""
    for lock in reversed(locks):
        lock.release()


def snapshot_recent_deletions(paths: list[Any]) -> set[str]:
    """Snapshot deletion markers for transaction rollback."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        return keys & _DELETED


def mark_recent_deleted(paths: list[Any]) -> None:
    """Reject stale writers after an authoritative character deletion."""
    with _LOCKS_GUARD:
        _DELETED.update(_lock_key(path) for path in paths)


def clear_recent_deletions(paths: list[Any]) -> None:
    """Allow writes when a character name is authoritatively reused."""
    with _LOCKS_GUARD:
        _DELETED.difference_update(_lock_key(path) for path in paths)


def restore_recent_deletions(paths: list[Any], snapshot: set[str]) -> None:
    """Restore deletion markers after a failed transaction."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        _DELETED.difference_update(keys)
        _DELETED.update(snapshot)


# A connector and the main server share a process, but the memory server
# may not. Order barriers at enqueue time, independent of HTTP completion.
_CONTEXT_SOURCE = uuid.uuid4().hex
_CONTEXT_SEQUENCE = itertools.count()
RECENT_CONTEXT_PATTERN = r"^[0-9a-f]{32}:[0-9]{1,20}$"


def next_recent_context() -> str:
    """Allocate a process-scoped position in the connector's write order."""
    return f"{_CONTEXT_SOURCE}:{next(_CONTEXT_SEQUENCE)}"


def queue_recent_context(queue: Any) -> str:
    """Keep the current context on the queue even while its connector is stopped."""
    if not getattr(queue, "_recent_context", None):
        queue._recent_context = next_recent_context()
    return queue._recent_context


def _context_filename(path: Any) -> str:
    return "." + os.path.basename(os.fspath(path)) + ".persona-context.json"


def _retired_context_unlocked(path: Any) -> str | None:
    try:
        with open(recent_sidecar_path(path, _context_filename(path)), encoding="utf-8") as handle:
            cutoff = json.load(handle)
    except FileNotFoundError:
        return None
    if not isinstance(cutoff, str) or not re.fullmatch(RECENT_CONTEXT_PATTERN, cutoff):
        raise ValueError("invalid_recent_context")
    return cutoff


def _retired(context: str | None, cutoff: str | None) -> bool:
    if not context or not cutoff:
        return False
    source, _, serial = context.partition(":")
    owner, _, last = cutoff.partition(":")
    return source == owner and int(serial) <= int(last)


def is_retired_recent_context_unlocked(path: Any, context: str | None) -> bool:
    """Reject only pre-barrier connector writes for this particular recent file."""
    return bool(context) and _retired(context, _retired_context_unlocked(path))


def get_recent_pending_unlocked(path: Any) -> RecentPending:
    """Return a copy of the unpersisted batch while the path lock is held."""
    with _PENDING_GUARD:
        pending = RecentPending(_PENDING.get(_lock_key(path), ()))
    # A clear in another process cannot drop this batch directly. Even an
    # empty settlement can still target an identical row in the new persona.
    if pending.disk_boundary_context or any(getattr(row, "_recent_context", None) for row in pending):
        cutoff = _retired_context_unlocked(path)
        if cutoff:
            retire_boundary = _retired(pending.disk_boundary_context, cutoff)
            if retire_boundary:
                pending.clear_disk_boundary()
            kept = [row for row in pending if not _retired(getattr(row, "_recent_context", None), cutoff)]
            if retire_boundary or len(kept) != len(pending):
                pending[:] = kept
                set_recent_pending_unlocked(path, pending)
    return pending


def get_recent_pending(path: Any) -> RecentPending:
    """Return a copy of the unpersisted batch under the path lock."""
    with recent_file_access(path) as resolved_path:
        return get_recent_pending_unlocked(resolved_path)


def set_recent_pending_unlocked(path: Any, messages: list[Any]) -> None:
    """Replace the unpersisted batch while the path lock is held."""
    key = _lock_key(path)
    with _PENDING_GUARD:
        batch = RecentPending(messages)
        if batch or batch.disk_boundary_id:
            _PENDING[key] = batch
        else:
            _PENDING.pop(key, None)


def get_recent_content_version_unlocked(path: Any) -> int:
    """Return the process-local successful-write version while the file lock is held."""
    with _LOCKS_GUARD:
        key = _resolve_key_unlocked(_lock_key(path))
        return _CONTENT_VERSIONS.get(key, 0)


def merge_recent_pending_snapshot(snapshot: dict[Any, list[Any]]) -> None:
    """Restore pre-transaction messages without dropping batches queued later."""
    with recent_file_locks(list(snapshot)):
        for path, messages in snapshot.items():
            current = get_recent_pending_unlocked(path)
            restored = RecentPending(messages)
            restored.extend(current)
            if current.replaces_boundary:
                restored.copy_disk_boundary_from(current)
            set_recent_pending_unlocked(path, restored)


def redirect_recent_paths(source_paths: list[Any], target_path: Any) -> None:
    """Redirect stale source-path users after a committed character rename."""
    target_key = _lock_key(target_path)
    with _LOCKS_GUARD:
        target_key = _resolve_key_unlocked(target_key)
        for source_path in source_paths:
            source_key = _lock_key(source_path)
            if source_key != target_key:
                _REDIRECTS[source_key] = target_key


def _redirect_keys_touching_unlocked(keys: set[str]) -> set[str]:
    def _chain_touches_reused_path(start_key: str) -> bool:
        current = start_key
        seen: set[str] = set()
        while current not in seen:
            if current in keys:
                return True
            seen.add(current)
            target = _REDIRECTS.get(current)
            if target is None:
                return False
            current = target
        return False

    return {
        key for key in _REDIRECTS
        if _chain_touches_reused_path(key)
    }


def snapshot_recent_redirects(paths: list[Any]) -> dict[str, str]:
    """Snapshot every redirect chain that touches one of the supplied paths."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        return {
            key: _REDIRECTS[key]
            for key in _redirect_keys_touching_unlocked(keys)
        }


def clear_recent_redirects(paths: list[Any]) -> dict[str, str]:
    """Forget redirects when an authoritative restore/delete reuses old paths."""
    keys = {_lock_key(path) for path in paths}

    with _LOCKS_GUARD:
        remove_keys = _redirect_keys_touching_unlocked(keys)
        removed = {key: _REDIRECTS.pop(key) for key in remove_keys}
    return removed


def activate_recent_paths(
    paths: list[Any],
) -> tuple[dict[str, str], set[str], set[str], dict[str, tuple[int, int]]]:
    """Atomically activate reused names and invalidate accesses from older identities."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        redirect_keys = _redirect_keys_touching_unlocked(keys)
        activation_scope = keys | redirect_keys
        deletion_snapshot = activation_scope & _DELETED
        generation_snapshot = {}
        redirects = {key: _REDIRECTS.pop(key) for key in redirect_keys}
        _DELETED.difference_update(keys)
        for key in activation_scope:
            previous = _GENERATIONS.get(key, 0)
            activated = _next_generation_unlocked()
            generation_snapshot[key] = (previous, activated)
            _GENERATIONS[key] = activated
    return redirects, activation_scope, deletion_snapshot, generation_snapshot


def fence_recent_deletions_and_clear_redirects(
    paths: list[Any],
) -> tuple[dict[str, str], set[str], set[str]]:
    """Atomically fence deleted targets and every alias that resolves to them."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        redirect_keys = _redirect_keys_touching_unlocked(keys)
        deletion_scope = keys | redirect_keys
        deletion_snapshot = deletion_scope & _DELETED
        _DELETED.update(deletion_scope)
        redirects = {key: _REDIRECTS.pop(key) for key in redirect_keys}
    return redirects, deletion_scope, deletion_snapshot


def restore_recent_redirects(redirects: dict[str, str]) -> None:
    """Restore redirects removed by a transaction that subsequently rolled back."""
    with _LOCKS_GUARD:
        _REDIRECTS.update({
            _lock_key(source): _lock_key(target)
            for source, target in redirects.items()
        })


def restore_recent_registry_state(
    paths: list[Any], redirects: dict[str, str], deletion_snapshot: set[str],
    generation_snapshot: dict[str, tuple[int, int]] | None = None,
) -> None:
    """Atomically restore redirect, deletion, and identity-token state."""
    keys = {_lock_key(path) for path in paths}
    with _LOCKS_GUARD:
        if generation_snapshot is not None:
            conflicts = [
                key
                for key, (_, activated) in generation_snapshot.items()
                if _GENERATIONS.get(_lock_key(key), 0) != activated
            ]
            if conflicts:
                raise RecentGenerationConflictError(
                    "recent identity changed after this transaction activated it"
                )
        for key in _redirect_keys_touching_unlocked(keys):
            _REDIRECTS.pop(key, None)
        _REDIRECTS.update({
            _lock_key(source): _lock_key(target)
            for source, target in redirects.items()
        })
        _DELETED.difference_update(keys)
        _DELETED.update(deletion_snapshot)
        if generation_snapshot is None:
            for key in keys:
                _GENERATIONS[key] = _next_generation_unlocked()
        else:
            for key, (previous, _) in generation_snapshot.items():
                key = _lock_key(key)
                if previous:
                    _GENERATIONS[key] = previous
                else:
                    _GENERATIONS.pop(key, None)


@overload
def read_recent_text_unlocked(path: Any, *, encoding: str = "utf-8") -> str: ...


@overload
def read_recent_text_unlocked(path: Any, *, encoding: None) -> bytes: ...


def read_recent_text_unlocked(path: Any, *, encoding: str | None = "utf-8") -> str | bytes:
    """Read under the recent lock. Pass encoding=None to preserve undecodable bytes and newlines."""
    if encoding is None:
        with open(path, "rb") as handle:
            return handle.read()
    with open(path, "r", encoding=encoding) as handle:
        return handle.read()


def _same_recovery_backup(path: str, verified: os.stat_result) -> bool:
    current = os.stat(path, follow_symlinks=False)
    return (
        os.path.samestat(verified, current)
        and current.st_size == verified.st_size
        and current.st_mtime_ns == verified.st_mtime_ns
    )


def _renew_recovery_backup(path: str, raw: bytes) -> bool:
    """Invalidate older cleanup snapshots before relying on the same copy again."""
    from utils.file_utils import _fsync_directory

    with open(path, "rb") as previous:
        original = os.fstat(previous.fileno())
        if original.st_size != len(raw) or previous.read() != raw:
            return False

    # Close before utime for Windows. Keep mtime strictly increasing across
    # clock adjustments and retry at FAT's two-second granularity if needed.
    if not _same_recovery_backup(path, original):
        return False
    for step_ns in (1_000, 2_000_000_000):
        stamp = max(time.time_ns(), original.st_mtime_ns + step_ns)
        os.utime(
            path, ns=(original.st_atime_ns, stamp),
            follow_symlinks=os.utime not in os.supports_follow_symlinks,
        )
        current = os.stat(path, follow_symlinks=False)
        if not os.path.samestat(original, current) or current.st_size != len(raw):
            return False
        if current.st_mtime_ns > original.st_mtime_ns:
            break
    else:
        return False

    # Recheck the bytes after reopening and flush in place, including after
    # an earlier sync failure. Windows needs write access for FlushFileBuffers.
    with open(path, "r+b" if os.name == "nt" else "rb") as renewed:
        if not os.path.samestat(current, os.fstat(renewed.fileno())) or renewed.read() != raw:
            return False
        os.fsync(renewed.fileno())
    _fsync_directory(os.path.dirname(path) or ".")
    return _same_recovery_backup(path, current)


def backup_corrupt_recent_unlocked(path: Any, invalid_bytes: bytes) -> bool:
    """Preserve the exact bytes under the recent lock, without moving the original."""
    from utils.file_utils import atomic_write_bytes

    path = os.fspath(path)
    if os.path.islink(path) or os.path.basename(path) != "recent.json":
        return False
    raw = read_recent_text_unlocked(path, encoding=None)
    if raw != invalid_bytes:
        return False
    backup = f"{path}.corrupt.{hashlib.sha256(raw).hexdigest()[:16]}.bak"
    if os.path.islink(backup):
        return False
    if os.path.exists(backup):
        return os.path.isfile(backup) and _renew_recovery_backup(backup, raw)
    atomic_write_bytes(backup, raw, strict_dir_sync=True)
    return True


def read_recent_text(path: Any, *, encoding: str = "utf-8") -> str:
    """Read the raw file text under the file lock."""
    with recent_file_access(path) as resolved_path:
        return read_recent_text_unlocked(resolved_path, encoding=encoding)


def _write_receipts_filename(path: Any) -> str:
    return "." + os.path.basename(os.fspath(path)) + ".write-receipts.json"


def _recent_text_hash_unlocked(path: Any) -> str | None:
    try:
        text = read_recent_text_unlocked(path)
    except FileNotFoundError:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_recent_write_receipts_unlocked(path: Any) -> dict:
    try:
        with open(recent_sidecar_path(path, _write_receipts_filename(path)), encoding="utf-8") as handle:
            receipts = json.load(handle)
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        # A fixed code: decoder messages must not reach sync diagnostics.
        raise ValueError("invalid_recent_write_receipt") from None
    if not isinstance(receipts, dict) or any(
        not isinstance(value, dict) or set(value) != {"token", "before", "after", "applied"}
        or not isinstance(value["token"], str) or not isinstance(value["after"], str)
        or (value["before"] is not None and not isinstance(value["before"], str))
        or (value["applied"] is not None and type(value["applied"]) is not bool and value["applied"] != "conflict")
        for value in receipts.values()
    ):
        raise ValueError("invalid_recent_write_receipt")
    unresolved = [value for value in receipts.values() if value["applied"] is None]
    if unresolved:
        current = _recent_text_hash_unlocked(path)
        for value in unresolved:
            value["applied"] = current == value["after"] if current in (value["before"], value["after"]) else "conflict"
        write_recent_sidecar_unlocked(path, _write_receipts_filename(path), receipts)
    return receipts


def read_recent_write_receipt_unlocked(path: Any, key: str, token: str) -> bool:
    """Resolve a staged replacement before another writer can obscure its outcome."""
    receipt = _resolve_recent_write_receipts_unlocked(path).get(key)
    if receipt and receipt["token"] == token and receipt["applied"] == "conflict":
        raise ValueError("recent_write_receipt_conflict")
    return bool(receipt and receipt["token"] == token and receipt["applied"] is True)


def write_recent_payload_unlocked(path: Any, payload: Any, *, receipt: tuple[str, str] | None = None) -> None:
    """Serialize and atomically replace the file. The caller MUST already hold the lock.

    ``atomic_write_json`` creates the parent directory itself, so callers do not
    need a separate ``makedirs`` step.

    Callers replay their batch on a write failure. Once the history file is
    replaced, report publication to callers even if directory sync failed.

    Every rewrite of a recent file goes through here, so this is also where
    keyed entries leaving the file are recorded: before the replace, the keys
    of keyed entries present in the old file and absent from ``payload`` are
    written to the ``RETIRED_KEYS_FILENAME`` sidecar
    (:func:`retire_removed_keyed_entries`).
    """
    # Seal a prior replacement before any ordinary local edit. The receipt is
    # staged before os.replace, so a crash can be resolved from either file hash.
    # Keep one receipt per consumer; later edits retain its completed outcome.
    try:
        receipts = _resolve_recent_write_receipts_unlocked(path)
    except (OSError, ValueError):
        if receipt is not None:
            raise
        receipts = None
    if receipt is not None:
        key, token = receipt
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        receipts[key] = {"token": token, "before": _recent_text_hash_unlocked(path),
                         "after": hashlib.sha256(text.encode("utf-8")).hexdigest(), "applied": None}
        write_recent_sidecar_unlocked(
            path,
            _write_receipts_filename(path),
            receipts,
            strict_dir_sync=True,
        )
    retire_removed_keyed_entries(path, None, payload)
    atomic_write_json(path, payload, indent=2, ensure_ascii=False)
    with _LOCKS_GUARD:
        key = _resolve_key_unlocked(_lock_key(path))
        _CONTENT_VERSIONS[key] = _CONTENT_VERSIONS.get(key, 0) + 1
        listeners = tuple(_CHANGE_LISTENERS)
    for callback in listeners:
        try:
            callback(key)
        except Exception:
            # Optional hints must never turn a committed local save into a failure.
            pass


def recent_sidecar_path(path: Any, filename: str) -> str:
    """Return a sidecar file that lives next to (and moves with) this recent.json."""
    return os.path.join(os.path.dirname(os.fspath(path)), filename)


def write_recent_sidecar_unlocked(
    path: Any,
    filename: str,
    payload: Any,
    *,
    strict_dir_sync: bool = False,
) -> None:
    """Atomically replace a recent.json sidecar. The caller MUST already hold the lock.

    Sidecars (such as theater retraction tombstones) are serialized with the
    recent.json critical section so a check-then-write against the history file
    sees a consistent sidecar. They do not bump the recent content version.
    """
    extra = {"strict_dir_sync": True} if strict_dir_sync else {}
    atomic_write_json(
        recent_sidecar_path(path, filename),
        payload,
        indent=2,
        ensure_ascii=False,
        **extra,
    )


_RECOVERY_BACKUP_NAME = re.compile(r"recent\.json\.corrupt\.([0-9a-f]{16})\.bak")


def clear_recovery_backups_unlocked(
    path: str, *, retry_scope: dict[str, os.stat_result] | None = None,
) -> None:
    """Call only after publishing an explicit clear under the recent lock."""
    if os.path.basename(path) != "recent.json":
        return
    directory = os.path.dirname(path)
    scope = retry_scope
    try:
        if scope is None:
            # Capture the entire selection before the first unlink can fail.
            # DirEntry.stat can omit inode/device on Windows; match os.stat below.
            with os.scandir(directory) as entries:
                scope = {
                    entry.name: os.stat(entry.path, follow_symlinks=False)
                    for entry in entries
                    if _RECOVERY_BACKUP_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                }
        _clear_recovery_backups_unlocked(directory, scope)
    except OSError as exc:
        error = RecentBackupCleanupError(exc.errno, "Recovery backup cleanup incomplete")
        error.scope = scope
        raise error from exc


def _clear_recovery_backups_unlocked(directory: str, scope: dict[str, os.stat_result]) -> None:
    """Remove only this recent file's content-addressed backups under its lock."""
    from utils.file_utils import _fsync_directory

    for name, original in scope.items():
        match = _RECOVERY_BACKUP_NAME.fullmatch(name)
        if not match or not stat.S_ISREG(original.st_mode):
            continue
        target = os.path.join(directory, name)
        try:
            if not _same_recovery_backup(target, original):
                continue  # A later recovery can reuse an identical digest.
        except FileNotFoundError:
            continue
        # A collision was never ours to overwrite or remove.
        with open(target, "rb") as backup:
            verified = os.fstat(backup.fileno())
            if hashlib.file_digest(backup, "sha256").hexdigest()[:16] != match[1]:
                continue
        if not os.path.samestat(original, verified) or not _same_recovery_backup(target, original):
            raise OSError("Recovery backup changed during recent history clear")
        os.unlink(target)
    # An earlier unlink may already be visible even though its sync failed.
    _fsync_directory(directory)


def write_recent_payload(
    path: Any,
    payload: Any,
    *,
    expected_generation: tuple[str, int] | None = None,
    retire_context: str | None = None,
) -> None:
    """Authoritatively replace history. An explicit empty list also clears recovery copies."""
    with recent_file_access(
        path, expected_generation=expected_generation,
    ) as resolved_path:
        if retire_context and isinstance(payload, list) and not payload:
            # The persona change is already committed. Fence old writes even
            # if the owed clear needs a retry. This must work with undecodable
            # history and must not depend on optional sync write receipts.
            if not re.fullmatch(RECENT_CONTEXT_PATTERN, retire_context):
                raise ValueError("invalid_recent_context")
            write_recent_sidecar_unlocked(
                resolved_path, _context_filename(resolved_path), retire_context, strict_dir_sync=True,
            )
        write_recent_payload_unlocked(resolved_path, payload)
        set_recent_pending_unlocked(resolved_path, [])
        # Only a committed clear may erase the backups. Internal resets and
        # ordinary saves use the unlocked writer and must keep them.
        if isinstance(payload, list) and not payload:
            clear_recovery_backups_unlocked(resolved_path)


# ── keyed entries leaving recent.json ─────────────────────────────────────
# When keyed entries (visit diary records) leave recent.json through compression, trimming, clearing,
# memory-browser saves, cloud replacement, etc., record their keys in a sidecar as positive evidence
# they were written then removed. Keyed memory_server /cache retries treat them as written and never reinsert them.
# Keep recent.json's list-root format unchanged.

RETIRED_KEYS_FILENAME = "recent.retired_keys.json"
"""Sidecar ``{key: retired_at}`` of keyed entries that left this recent file."""

RECENT_IDEMPOTENCY_META_KEY = "idempotency_key"
"""Message metadata key carrying the idempotency key of a keyed ``/cache`` write."""

RECENT_SUMMARY_BOUNDARY_META_KEY = "summary_boundary_id"
"""Server-stamped boundary between settled history and the next session's live cache."""

RECENT_SYNC_ARRIVAL_META_KEY = "recent_sync_arrival"
"""Local marker for a dialogue row first inserted by sync, outside the live session."""

VISIT_DIARY_KEY_RE = re.compile(r"^visit-debrief:[A-Za-z0-9_-]{22}$")
"""Key format for one visit's diary (an assistant message), ``visit-debrief:{visit_id}``."""

OWNER_DM_MEMO_KEY_RE = re.compile(r"^owner-dm-memo:[A-Za-z0-9_.:-]{6,120}$")
"""Key format for an idempotent verified-owner DM consolidation memo written to ``recent.json``."""

KEYED_CACHE_KEY_RE = re.compile(
    r"^(?:visit-debrief:[A-Za-z0-9_-]{22}|owner-dm-memo:[A-Za-z0-9_.:-]{6,120})$"
)
"""All keyed assistant entries accepted by keyed ``/cache`` writes and tracked in ``recent.retired_keys.json``."""

_KEY_MARKER = '"' + RECENT_IDEMPOTENCY_META_KEY + '"'


def _entry_key(entry: Any) -> str | None:
    # Accept only visit diaries and verified-owner DM memos: AI messages with complete key formats.
    # Same-named caller metadata on ordinary messages proves nothing.
    if not isinstance(entry, dict):
        return None
    meta = entry.get("metadata")
    if not isinstance(meta, dict):
        data = entry.get("data")
        meta = data.get("metadata") if isinstance(data, dict) else None
    key = meta.get(RECENT_IDEMPOTENCY_META_KEY) if isinstance(meta, dict) else None
    kind = entry.get("type") or ("ai" if entry.get("role") == "assistant" else entry.get("role"))
    if kind != "ai" or not isinstance(key, str) or KEYED_CACHE_KEY_RE.fullmatch(key) is None:
        return None
    return key


def strip_idempotency_metadata(messages: Any) -> None:
    """Drop the reserved ``idempotency_key`` metadata from caller-supplied messages (in place).

    Only the keyed ``/cache`` path stamps it, on the server side; anything a
    caller sent on another write path would otherwise read as "this diary was
    already written" and settle a later real keyed write without storing it.
    """
    _strip_message_metadata(messages, RECENT_IDEMPOTENCY_META_KEY)


def strip_summary_boundary_metadata(messages: Any) -> None:
    """Remove caller-supplied hot-swap boundary and sync markers before storing messages."""
    _strip_message_metadata(messages, RECENT_SUMMARY_BOUNDARY_META_KEY)
    _strip_message_metadata(messages, RECENT_SYNC_ARRIVAL_META_KEY)


def replace_stored_summary_boundary(rows: list, target: int | None, boundary_id: str | None) -> None:
    """Restamp stored rows without discarding trusted sync arrival markers."""
    _strip_message_metadata(rows, RECENT_SUMMARY_BOUNDARY_META_KEY)
    if target is not None and boundary_id:
        row = rows[target]
        # Legacy deserialization reads data.metadata even when sync sees a
        # top-level metadata map. Both must describe the same settled turn.
        data = row["data"] if "type" in row else row
        if not isinstance(data.get("metadata"), dict):
            data["metadata"] = {}
        for meta in _message_metadata_maps(row):
            meta[RECENT_SUMMARY_BOUNDARY_META_KEY] = boundary_id


def _message_metadata_maps(message: Any) -> Iterator[dict]:
    # Accept top-level and persisted data.metadata without importing llm_client.
    if isinstance(message, dict):
        data = message.get("data")
        metas = [message.get("metadata"), data.get("metadata") if isinstance(data, dict) else None]
    else:
        metas = [getattr(message, "metadata", None)]
    for meta in metas:
        if isinstance(meta, dict):
            yield meta


def _strip_message_metadata(messages: Any, key: str) -> None:
    for message in messages or ():
        for meta in _message_metadata_maps(message):
            meta.pop(key, None)


def keyed_entry_keys(payload: Any) -> set[str]:
    """Idempotency keys of the keyed entries in a recent payload (a list of stored messages)."""
    if not isinstance(payload, list):
        return set()
    return {key for key in (_entry_key(entry) for entry in payload) if key is not None}


def _read_current_payload_unlocked(path: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        # If the old file is unreadable or invalid UTF-8, removed keys cannot be compared, but replacement writes must proceed
        # because cloud downloads intentionally overwrite corrupt recent.json files.
        return []
    if _KEY_MARKER not in text:
        # Most files contain no keyed entries; detect that without parsing.
        return []
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        # Corrupt old files cannot identify removed keys; write normally, since no entries were readable anyway.
        return []


def read_keyed_payload(path: Any) -> Any:
    """A recent payload read only for its keyed entries (``[]`` when absent, unreadable or without any).

    No lock: for files outside the live recent path (e.g. a staged cloud copy).
    """
    return _read_current_payload_unlocked(path)


def read_retired_keys_unlocked(path: Any) -> dict[str, float]:
    """The retired-key sidecar of ``path`` (``{}`` when absent). The caller MUST hold the lock.

    Raises ``ValueError`` when the sidecar exists but is not a JSON object,
    and ``OSError`` when it cannot be read: callers deciding "was this key
    ever written" must not read a damaged file as "never".
    """
    sidecar = recent_sidecar_path(path, RETIRED_KEYS_FILENAME)
    try:
        with open(sidecar, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{RETIRED_KEYS_FILENAME} is not an object")
    for key, stamp in data.items():
        # Also treat malformed entries, invalid keyed-cache keys or nonfinite timestamps as corrupt, never as proof of prior writes.
        if (
            not isinstance(key, str) or KEYED_CACHE_KEY_RE.fullmatch(key) is None
            or isinstance(stamp, bool) or not isinstance(stamp, (int, float))
            # All ints are finite; math.isfinite over huge ints raises OverflowError and blocks recent.json writes, so check floats only.
            or (isinstance(stamp, float) and not math.isfinite(stamp))
        ):
            raise ValueError(f"{RETIRED_KEYS_FILENAME} has a malformed entry")
    return data


def read_retired_keys(path: Any) -> dict[str, float]:
    """:func:`read_retired_keys_unlocked` under the file lock."""
    with recent_file_access(path) as resolved_path:
        return read_retired_keys_unlocked(resolved_path)


def retire_removed_keyed_entries(path: Any, old: Any, new: Any) -> list[str]:
    """Record the keys of keyed entries in ``old`` but not in ``new``. The caller MUST hold the lock.

    ``old=None`` reads the current file. The sidecar is written atomically
    BEFORE the caller replaces (or deletes, ``new=[]``) the recent file: a
    crash between the two leaves the key recorded and the entry possibly
    still there, both evidence that it was written. A key already recorded
    keeps its first ``retired_at``. A sidecar that cannot be read is left
    untouched (its readers keep failing closed) rather than replaced by an
    incomplete one. Returns the newly retired keys.
    """
    if old is None:
        old = _read_current_payload_unlocked(path)
    removed = keyed_entry_keys(old) - keyed_entry_keys(new)
    if not removed:
        return []
    try:
        data = read_retired_keys_unlocked(path)
    except (OSError, ValueError, RecursionError):
        # Corrupt/unreadable sidecars must not block recent.json writes, but do not overwrite them with a new sidecar containing only these entries;
        # that loses old-key evidence and lets retries restore removed diaries. Retain unchanged and fail closed on keyed reads.
        return []
    now = time.time()
    added = sorted(key for key in removed if key not in data)
    if not added:
        return []
    for key in added:
        data[key] = now
    write_recent_sidecar_unlocked(path, RETIRED_KEYS_FILENAME, data)
    return added


def prune_retired_keys(path: Any, should_drop) -> list[str]:
    """Drop sidecar records for which ``should_drop(key, retired_at)`` is true (under the file lock)."""
    with recent_file_access(path) as resolved_path:
        sidecar = recent_sidecar_path(resolved_path, RETIRED_KEYS_FILENAME)
        if not os.path.exists(sidecar):
            return []
        data = read_retired_keys_unlocked(resolved_path)
        dropped = [key for key, stamp in data.items() if should_drop(key, stamp)]
        if dropped:
            for key in dropped:
                data.pop(key, None)
            write_recent_sidecar_unlocked(resolved_path, RETIRED_KEYS_FILENAME, data)
        return dropped
