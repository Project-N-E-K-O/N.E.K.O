# -*- coding: utf-8 -*-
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

"""On-disk intent journal of the character rename / delete transactions.

Rename and delete change several stores in a row: the memory directory, the
card face, the theater files, the tombstones and characters.json. Their
rollback only covers failures the process lives through; when the process
dies between two steps nothing remembers which steps ran. This module keeps
the intent and the rollback backups next to each other on disk, and finishes
or undoes an interrupted operation at the next launch.

Layout, under ``<app_docs_dir>/.rollback_tmp/``::

    <prefix>journaled-<random>/
        journal.json    the intent, the progress and the backup map
        00/<name> ...   backups taken before the first destructive step
        late_*/...      backups taken while the operation ran

Lifecycle of one directory:

* created without ``journal.json``: backups are being taken, nothing has been
  changed yet;
* ``begin`` writes ``journal.json`` (state ``active``) before the first
  destructive step, ``advance`` notes every finished step;
* leaving the ``with`` block once the operation reached an outcome inside the
  process (committed, or failed and rolled back) removes the marker first and
  the backups after it;
* an ``active`` marker at launch means a process died mid-operation or the
  in-process rollback could not restore everything:
  :func:`recover_pending_character_operations` rolls it back when
  characters.json was not written yet and runs the remaining steps when it
  was. It reads the marker and the backups only, never process memory.

The same pattern as the storage-migration checkpoint
(``utils/storage/migration.py``) and the theater delete transaction
(``services/theater/numeric_v2_maintenance.py``).
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from utils.file_utils import (
    atomic_write_json,
    remove_directory_tree,
    rename_with_busy_retry,
    retry_with_directory_write_access,
)
from utils.logger_config import get_module_logger
from utils.storage import CHARACTER_BACKUP_DIRNAME as BACKUP_ROOT_DIRNAME

logger = get_module_logger(__name__, "Main")

JOURNAL_SCHEMA = "neko.character-operation.v1"
# Older launchers ignore unknown schemas. Only the rollback path needs the
# newer reader: v1 has no protection against replay over a later rename.
_ROLLBACK_SCHEMA = "neko.character-operation.v2"
_ROLLBACK_NOTE = "rollback.started"
_INCOMPLETE_NOTE = "rollback.incomplete"
_ROSTER_RESTORED_NOTE = "rollback.roster-restored"
JOURNAL_FILENAME = "journal.json"
# Directories created by this module carry the tag in their name. Directories
# without it were left by builds that predate the journal: their owner is
# unknown and they may hold the only copy of a memory, so recovery never
# touches them.
JOURNALED_DIR_TAG = "journaled-"
# Where a retry puts what it finds at a target it still has to restore (see
# ``_Recovery._set_aside``). The name carries no journal tag, so no launch
# takes it for a journal: it stays until a person looks at it.
SET_ASIDE_DIR_PREFIX = "set-aside-"
_RESCUE_STAGING_PREFIX = ".rescue-partial-"
_RESCUE_STAGING_PREFIXES = (_RESCUE_STAGING_PREFIX, "set-aside-partial-")
_RESCUE_RESERVATION = ".rescue-reserved-"
# A journal on its way to another data root (see
# ``carry_pending_character_operations``); only the finished copy gets the tag.
_CARRYING_DIR_PREFIX = "carrying-"
# A journal whose marker could not be written during recovery; kept, never scanned again.
_RETIRED_DIR_PREFIX = "unwritable-"
# An empty file beside a journal directory: a launch saw the journal but could
# neither write its marker nor rename the directory (see ``_leave_deferred_note``).
_DEFERRED_NOTE_SUFFIX = ".deferred"
# Written outside the old directory, so a partial deletion cannot erase
# the evidence that the new root has already taken over.
_HANDOVER_RECEIPT_SUFFIX = ".handed-over"
_HANDOVER_ORIGIN = "handover-source.json"
_HANDOVER_WITNESS = "handover-id.json"
_HANDOVER_TOKEN = re.compile("[0-9a-f]{32}")

OPERATION_RENAME = "rename"
OPERATION_DELETE = "delete"

STATE_ACTIVE = "active"
STATE_SETTLED = "settled"
STATE_ABANDONED = "abandoned"

STEP_PREPARED = "prepared"
# Noted when the in-process rollback starts. From then on characters.json no
# longer tells how far the operation got (the rollback rewrites it last), so
# a process that dies inside the rollback is rolled back at launch too.
STEP_ROLLING_BACK = "rolling_back"

# A launch that could not finish a recovery leaves the marker for the next
# one. After this many failed launches the marker is kept for manual recovery
# and no longer acted on: a restore that succeeds many sessions later would
# replace what those sessions wrote with the old backup.
MAX_RECOVERY_ATTEMPTS = 3

_TARGET_IN_DATA_ROOT = "data_root"
_TARGET_ABSOLUTE = "absolute"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _relative_under(root: Path, candidate: Path) -> PurePosixPath | None:
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        try:
            # Only the parent is resolved: the entry itself may be a symlink,
            # and it is the link that was backed up, not what it points at.
            relative = (candidate.parent.resolve() / candidate.name).relative_to(root.resolve())
        except (ValueError, OSError):
            return None
    posix = PurePosixPath(relative.as_posix())
    if not posix.parts or ".." in posix.parts:
        return None
    return posix


def _remove_path(path: Path, *, scratch_root: Path | None = None) -> None:
    if not os.path.lexists(path):
        return
    if path.is_dir() and not path.is_symlink():
        remove_directory_tree(path, scratch_root=scratch_root)
    else:
        path.unlink()


def _discard_scratch(directory: Path) -> None:
    """Best-effort cleanup of disposable copies, including read-only POSIX directories."""
    if os.name != "posix":
        shutil.rmtree(directory, ignore_errors=True)
        return

    def retry(remove, name, exc_info):
        error = exc_info[1]
        path = Path(name)
        if remove in (os.unlink, os.rmdir) and isinstance(error, PermissionError) and path != directory:
            try:
                retry_with_directory_write_access(path.parent, lambda: remove(path), error)
            except OSError:
                pass

    try:
        shutil.rmtree(directory, onerror=retry)
    except OSError:
        pass


def _put_back(previous: Path, target: Path, *, recovery: _Recovery | None = None) -> None:
    """Return an intact entry after failed publication, including an off-volume rescue copy."""
    try:
        rename_with_busy_retry(previous, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        restore_character_path(target, previous, recovery=recovery)
    _flush_directory(target.parent)


def restore_character_path(
    target: Path, backup: Path | None, *, set_aside: Callable[[Path], Path | None] | None = None,
    recovery: _Recovery | None = None,
) -> None:
    """Stage a complete snapshot on the destination volume before moving the live entry."""
    if backup is None:
        if set_aside:
            set_aside(target)
        elif recovery is not None and target.is_dir() and not target.is_symlink():
            recovery._discard_directory(target)
        else:
            _remove_path(target)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = (
        recovery._new_restore_scratch(target) if recovery is not None
        else Path(tempfile.mkdtemp(dir=target.parent, prefix=".neko_restore_"))
    )
    staged = scratch / "new"
    keep_previous = False
    try:
        if backup.is_dir() and not backup.is_symlink():
            shutil.copytree(backup, staged, symlinks=True)
        else:
            shutil.copy2(backup, staged, follow_symlinks=False)
        # A published entry may be handed back to writers even if the
        # following directory sync or journal update fails.
        _flush_tree(staged)
        previous = set_aside(target) if set_aside is not None else None
        try:
            if set_aside is None and os.path.lexists(target):
                # This also removes the old spelling on case-insensitive volumes.
                # Never fall back to a recursive delete if a handle blocks the move.
                previous = scratch / "old"
                keep_previous = True
                try:
                    rename_with_busy_retry(target, previous)
                except BaseException:
                    # An interruption can happen after the rename took effect.
                    try:
                        previous.lstat()
                    except FileNotFoundError:
                        previous = None
                        keep_previous = False
                    raise
            rename_with_busy_retry(staged, target)
        except BaseException as publish_error:
            if previous is not None and not os.path.lexists(target):
                try:
                    _put_back(previous, target, recovery=recovery)
                except OSError as restore_error:
                    if not isinstance(publish_error, Exception):
                        raise publish_error from restore_error
                    raise OSError(
                        f"Publishing snapshot failed ({publish_error}), "
                        f"putting back the original also failed ({restore_error})"
                    ) from restore_error
                keep_previous = False
            raise
        keep_previous = False
    finally:
        if keep_previous:
            if recovery is not None:
                # The original was moved out but neither replacement worked.
                # It may contain data that is absent from the snapshot.
                for entry in recovery.payload["restore_scratch"]:
                    if entry["scratch"] == scratch.name:
                        entry["rescue"] = True
            logger.error("Could not put back the original entry, kept in %s/old", scratch.name)
        else:
            _discard_scratch(scratch)


def _flush_file(path: Path) -> None:
    # Windows only flushes a handle opened for writing; elsewhere reading is enough.
    flags = (os.O_RDWR if os.name == "nt" else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except PermissionError:
        # The copy of a read-only file is read-only too.
        mode = stat.S_IMODE(os.lstat(path).st_mode)
        os.chmod(path, mode | stat.S_IWRITE)
        try:
            descriptor = os.open(path, flags)
        finally:
            os.chmod(path, mode)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


# Windows has no directory handle to flush; the entry of a new file goes to
# disk with the flush of the file itself there.
_DIRECTORY_SYNC_AVAILABLE = os.name != "nt"
_DIRECTORY_SYNC_UNSUPPORTED = frozenset(
    code
    for code in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if code is not None
)


def _flush_directory(path: Path) -> None:
    """Make the entry list of a directory durable (a new file or directory is an entry of its parent)."""
    if not _DIRECTORY_SYNC_AVAILABLE:
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    except OSError as exc:
        # Only "this filesystem cannot sync a directory" is let through. A real
        # I/O error has to stop the caller before it relies on the entry.
        if exc.errno not in _DIRECTORY_SYNC_UNSUPPORTED:
            raise
    finally:
        os.close(descriptor)


def _flush_parents(path: Path, up_to: Path | None) -> None:
    """Flush the directory holding ``path`` and, when given, every parent up to ``up_to``."""
    parent = path.parent
    _flush_directory(parent)
    while up_to is not None and parent != up_to and up_to in parent.parents:
        parent = parent.parent
        _flush_directory(parent)


def flush_restored_parent(target: Path) -> None:
    """Make a published name durable, including a removal of a formerly absent path."""
    try:
        _flush_directory(target.parent)
    except FileNotFoundError:
        # A path absent before and after the operation may have no parent.
        if os.path.lexists(target):
            raise


def _tombstone_for(state: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    if isinstance(state, dict):
        for entry in state.get("tombstones") or []:
            if isinstance(entry, dict) and str(entry.get("character_name") or "").strip() == name:
                return entry
    return None


def _raise_walk_error(error: OSError) -> None:
    raise error


def _same_snapshot_contents(live: Path, backup: Path) -> bool:
    """Compare bytes and directory entries without following links or caching file stats."""
    first, second = live.lstat(), backup.lstat()
    if stat.S_IFMT(first.st_mode) != stat.S_IFMT(second.st_mode):
        return False
    if stat.S_ISLNK(first.st_mode):
        return os.readlink(live) == os.readlink(backup)
    if stat.S_ISDIR(first.st_mode):
        entries = set(os.listdir(live))
        return entries == set(os.listdir(backup)) and all(
            _same_snapshot_contents(live / name, backup / name) for name in entries
        )
    if not stat.S_ISREG(first.st_mode) or first.st_size != second.st_size:
        return False
    with live.open("rb") as left, backup.open("rb") as right:
        while chunk := left.read(1024 * 1024):
            if chunk != right.read(len(chunk)):
                return False
        return not right.read(1)


def _only_initial_memory(directory: Path) -> bool:
    """Reading a character creates directories and may sync a card-only persona."""
    from utils.storage.migration import classify_entry_no_follow

    if classify_entry_no_follow(directory) != "dir":
        return False
    pending = [directory]
    while pending:
        for path in pending.pop().iterdir():
            kind = classify_entry_no_follow(path)
            if kind == "dir":
                pending.append(path)
                continue
            if kind != "file" or path != directory / "persona.json":
                return False
            try:
                persona = json.loads(path.read_text(encoding="utf-8"))
            except (UnicodeError, ValueError):
                return False
            if not isinstance(persona, dict) or set(persona) != {"neko", "master", "relationship"}:
                return False
            for section in persona.values():
                if not isinstance(section, dict) or set(section) != {"facts"} or not isinstance(section["facts"], list):
                    return False
                for fact in section["facts"]:
                    if not (
                        isinstance(fact, dict) and fact.get("source") == "character_card"
                        and fact.get("protected") is True and str(fact.get("id")).startswith("card_")
                    ):
                        return False
    return True


def _matches_original(target: Path, backup: Path | None) -> bool:
    if backup is None:
        return False
    try:
        # Even identical files need the original spelling for the card list.
        return target.name in os.listdir(target.parent) and _same_snapshot_contents(target, backup)
    except OSError:
        return False


def _measure_tree(path: Path) -> dict[str, int] | None:
    """Count what is under ``path`` (``None`` for a symlink or nothing).

    ``files`` and ``bytes`` cover regular files; ``entries`` counts every name,
    directories and symlinks included, so a backup that lost a link or an
    empty directory does not pass for whole either.
    """
    if not os.path.lexists(path) or path.is_symlink():
        return None
    files = size = 0
    entries = 1
    if path.is_dir():
        for current, dirnames, filenames in os.walk(path, onerror=_raise_walk_error):
            entries += len(dirnames) + len(filenames)
            for filename in filenames:
                file_path = Path(current) / filename
                if not file_path.is_symlink():
                    files += 1
                    size += os.lstat(file_path).st_size
    else:
        files, size = 1, os.lstat(path).st_size
    return {"files": files, "bytes": size, "entries": entries}


def _flush_tree(path: Path, *, up_to: Path | None = None) -> dict[str, int] | None:
    """Force a copied file or directory tree to disk, with the directory entries leading to it.

    The marker is flushed on every write, a plain copy is not: after a power
    loss the copy can be empty or cut short while the marker that vouches
    for it survived. So a backup is flushed before the marker names it (a
    rollback at launch replaces the live copy with it), and what a rollback
    put back is flushed before the marker calls that record done (the
    backup is deleted once every record is). ``up_to`` names the highest
    directory that was created along the way: every directory from the parent
    of ``path`` up to it is flushed too. Returns what ``_measure_tree`` sees
    afterwards, which the marker keeps as evidence of the whole backup.
    """
    if not os.path.lexists(path):
        return None
    if not path.is_symlink():
        if path.is_dir():
            # A directory that cannot be listed fails the flush; os.walk would skip it.
            for current, _dirnames, filenames in os.walk(path, onerror=_raise_walk_error):
                for filename in filenames:
                    file_path = Path(current) / filename
                    if not file_path.is_symlink():
                        _flush_file(file_path)
                _flush_directory(Path(current))
        else:
            _flush_file(path)
    _flush_parents(path, up_to)
    return _measure_tree(path)


def flush_tree(path: Path, *, up_to: Path | None = None) -> None:
    """Public form of the flush for a backup the caller copies itself before removing the original."""
    _flush_tree(Path(path), up_to=up_to)


def _deferred_note(directory: Path) -> Path:
    return directory.with_name(directory.name + _DEFERRED_NOTE_SUFFIX)


def _external_stop_note(directory: Path) -> Path:
    return directory.with_name(f"{directory.name}.{_INCOMPLETE_NOTE}")


def _leave_deferred_note(directory: Path) -> None:
    """Record outside the journal directory that a launch has seen it.

    The last resort when the marker cannot be written and the directory cannot
    be renamed either (a file in it is held open, say): the next launch still
    learns that the application may have run in between. If even this file
    cannot be created, nothing about the journal can be recorded at all. Also
    what a start of the servers without the launcher leaves, which recovers
    nothing (``defer_pending_character_operations``).
    """
    note = _deferred_note(directory)
    try:
        note.touch()
        _flush_directory(note.parent)
    except OSError:
        logger.error("character operation journal %s: no note could be left beside it", directory, exc_info=True)


def _write_journal(directory: Path, payload: dict[str, Any]) -> None:
    payload["updated_at"] = _utc_now_iso()
    # strict_dir_sync: without it a failed sync of the directory after the
    # replace is only logged, and the caller would go on relying on a marker
    # whose entry may not be on disk. Filesystems that cannot sync a directory
    # are still let through by atomic_write_json.
    atomic_write_json(
        directory / JOURNAL_FILENAME, payload, ensure_ascii=False, indent=2, strict_dir_sync=True,
    )


def _settle_directory(directory: Path) -> None:
    """Drop the marker, then the backups.

    The marker goes first: without it the directory is plain scratch space, so
    a removal interrupted halfway can never be mistaken for an interrupted
    operation and replayed over live data.
    """
    journal_path = directory / JOURNAL_FILENAME
    try:
        journal_path.unlink(missing_ok=True)
    except OSError:
        try:
            _write_journal(directory, {"schema": JOURNAL_SCHEMA, "state": STATE_SETTLED})
        except Exception:
            logger.error(
                "character operation journal %s could not be settled; remove it by hand",
                directory,
                exc_info=True,
            )
    _discard_scratch(directory)
    try:
        _deferred_note(directory).unlink(missing_ok=True)
    except OSError:
        # A leftover note without its journal directory means nothing.
        logger.debug("deferred note of %s could not be removed", directory, exc_info=True)


def migrate_renamed_card_file(old_path: Path, new_path: Path, backup_path: Path) -> str:
    """Move a character cover or metadata file to its new name without self-backing-up same-entry case renames.

    Shared by the rename transaction and its launch recovery, so it is safe to
    run again after it completed (the source is gone and nothing happens).
    """
    from utils.character_memory import (
        paths_refer_to_same_directory_entry,
        symlink_chain_reaches_path,
        two_step_samefile_rename,
    )

    if symlink_chain_reaches_path(old_path, new_path):
        raise ValueError(
            f"Refusing to rename symlink {old_path} onto its own target {new_path}"
        )
    if not old_path.exists():
        return "none"
    if paths_refer_to_same_directory_entry(old_path, new_path):
        if old_path.name != new_path.name:
            two_step_samefile_rename(old_path, new_path)
            return "samefile"
        return "none"
    if new_path.exists() or new_path.is_symlink():
        new_path.rename(backup_path)
        old_path.rename(new_path)
        return "backup_and_rename"
    old_path.rename(new_path)
    return "rename"


def _encode_target(data_root: Path, target: Path) -> dict[str, str]:
    relative = _relative_under(data_root, target)
    if relative is not None:
        # Relative to the data root: a storage-root migration moves the
        # whole tree and recovery has to follow it.
        return {"base": _TARGET_IN_DATA_ROOT, "path": relative.as_posix()}
    return {"base": _TARGET_ABSOLUTE, "path": str(target)}


def _cleanup_pending(payload: dict[str, Any]) -> bool:
    return bool(payload.get("detached") or payload.get("restore_scratch"))


class CharacterOperationJournal:
    """Backup directory of one rename / delete plus its on-disk intent marker.

    Used as ``with journal as backup_dir:`` in place of a
    ``tempfile.TemporaryDirectory``: the block yields the directory path. The
    difference is what survives a dying process.
    """

    def __init__(self, config_manager, prefix: str):
        self._config_manager = config_manager
        self._data_root = Path(getattr(config_manager, "app_docs_dir", ""))
        backup_root = self._data_root / BACKUP_ROOT_DIRNAME
        backup_root.mkdir(parents=True, exist_ok=True)
        self.path = Path(
            tempfile.mkdtemp(prefix=f"{prefix}{JOURNALED_DIR_TAG}", dir=str(backup_root))
        )
        self._payload: dict[str, Any] | None = None
        self._rollback_pending = False
        # Backups already flushed, with what was counted in each.
        self._flushed: dict[str, dict[str, int] | None] = {}
        self._lock = threading.Lock()

    def __enter__(self) -> str:
        return str(self.path)

    def __exit__(self, exc_type, exc, traceback) -> bool:
        # An unresolved rollback can return a normal HTTP error response.
        # It needs the same backups as a process killed in mid-transaction.
        if self._rollback_pending:
            return False
        if exc_type is None or issubclass(exc_type, (Exception, asyncio.CancelledError)):
            self.settle()
        return False

    @property
    def started(self) -> bool:
        return self._payload is not None

    def _encode_backup(self, backup: Path) -> str:
        relative = _relative_under(self.path, backup)
        if relative is None:
            raise ValueError(f"backup {backup} is outside the journal directory {self.path}")
        return relative.as_posix()

    def _encode_records(self, records, planned=()) -> list[dict[str, Any]]:
        encoded: list[dict[str, Any]] = []
        backed_up: set[str] = set()
        for record in records:
            target = _encode_target(self._data_root, Path(record["target"]))
            backup = record.get("backup")
            item: dict[str, Any] = {"target": target, "backup": None}
            if backup is not None:
                backed_up.add(json.dumps(target, sort_keys=True))
                encoded_backup = self._encode_backup(Path(backup))
                if encoded_backup not in self._flushed:
                    self._flushed[encoded_backup] = _flush_tree(Path(backup), up_to=self._data_root)
                item["backup"] = encoded_backup
                if self._flushed[encoded_backup] is not None:
                    # How many files and bytes the whole backup has: a backup
                    # that lost some of them later is not put back.
                    item["evidence"] = self._flushed[encoded_backup]
            encoded.append(item)
        for target_path, backup_path in planned:
            target = _encode_target(self._data_root, Path(target_path))
            key = json.dumps(target, sort_keys=True)
            if key in backed_up:
                continue
            encoded = [item for item in encoded if json.dumps(item["target"], sort_keys=True) != key]
            encoded.append({
                "target": target,
                "backup": self._encode_backup(Path(backup_path)),
                # Announced before the entry is moved into the backup
                # directory: when the backup is missing the move never
                # happened and the target is still the original.
                "planned": True,
            })
        return encoded

    def begin(
        self,
        operation: str,
        records,
        *,
        old_name: str,
        new_name: str = "",
        roster: dict[str, Any] | None = None,
        renamed_events: list | None = None,
        character_id: str = "",
        character_uid: str | None = None,
        unsafe_name_rescue: bool = False,
        tombstone_state: dict[str, Any] | None = None,
    ) -> None:
        """Persist the intent. Must return before the first destructive step.

        ``records`` is the snapshot list of the transaction (``target`` /
        ``backup`` paths). ``roster`` is the character roster of
        characters.json before the operation; the entry of ``old_name`` and
        its position are kept so a rollback can put it back.
        ``tombstone_state`` is the tombstone file as it was before a delete,
        ``None`` when the delete does not write one. Raises
        when the marker cannot be written, so the caller stops while nothing
        has changed yet.
        """
        roster_entry = None
        roster_index = -1
        if isinstance(roster, dict) and old_name in roster:
            roster_entry = roster[old_name]
            roster_index = list(roster).index(old_name)
        now = _utc_now_iso()
        payload = {
            "schema": JOURNAL_SCHEMA,
            "state": STATE_ACTIVE,
            "operation": operation,
            "step": STEP_PREPARED,
            "old_name": old_name,
            "new_name": new_name,
            "roster_entry": roster_entry,
            "roster_index": roster_index,
            "character_id": str(character_id or ""),
            "character_uid": str(character_uid or ""),
            "unsafe_name_rescue": bool(unsafe_name_rescue),
            "tombstone_captured": tombstone_state is not None,
            "tombstone_before": _tombstone_for(tombstone_state, old_name),
            "tombstone_after": None,
            "records": self._encode_records(records),
            "recovery_attempts": 0,
            "started_at": now,
            "updated_at": now,
        }
        if renamed_events is not None:
            payload["renamed_events"] = renamed_events
        with self._lock:
            # The journal directory is new, and the scratch directory may be:
            # their entries have to be on disk for a launch to find the marker.
            _flush_directory(self.path)
            _flush_parents(self.path, self._data_root)
            _write_journal(self.path, payload)
            self._payload = payload

    def sync_records(self, records, *, planned=()) -> None:
        """Persist the current backup map; call before removing what a new backup covers.

        ``planned`` announces ``(target, backup)`` pairs about to be created by
        moving the target into the backup directory. Raises when the marker
        cannot be written, so the caller does not remove an entry recovery
        would not know how to restore.
        """
        with self._lock:
            if self._payload is None:
                raise RuntimeError("character operation journal was not begun")
            payload = dict(self._payload)
            payload["records"] = self._encode_records(records, planned)
            _write_journal(self.path, payload)
            self._payload = payload

    def record_tombstone(self, state: dict[str, Any]) -> None:
        """Record this deletion's exact marker before it can reach the live file."""
        with self._lock:
            if self._payload is None or self._payload["operation"] != OPERATION_DELETE:
                raise RuntimeError("character deletion journal was not begun")
            self._payload["tombstone_after"] = _tombstone_for(state, self._payload["old_name"])
            _write_journal(self.path, self._payload)

    def remove_memory_directory(self, target: Path) -> None:
        """Keep detached memory under this operation's cleanup on any volume."""
        if self._payload is None:
            raise RuntimeError("character operation journal was not begun")
        with tempfile.TemporaryDirectory(dir=self.path, prefix="removed-") as scratch:
            try:
                rename_with_busy_retry(target, Path(scratch) / "old")
                return
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
        # A merge can detach a subdirectory. Keep scratch outside the
        # entire character tree, so a rollback cannot move it again.
        from utils.character_memory import iter_character_memory_roots

        for root in iter_character_memory_roots(self._config_manager):
            relative = _relative_under(root, target)
            if relative is not None:
                entry = root / relative.parts[0]
                break
        else:
            raise ValueError("memory directory is outside the known storage roots")
        prefix = f".neko_remove_{self.path.name}_"
        with tempfile.TemporaryDirectory(dir=root, prefix=prefix) as scratch:
            with self._lock:
                self._payload["detached"] = {
                    "target": _encode_target(self._data_root, entry), "scratch": Path(scratch).name,
                }
                _write_journal(self.path, self._payload)
            rename_with_busy_retry(target, Path(scratch) / "old")
        with self._lock:
            self._payload.pop("detached", None)

    def advance(self, step: str, records=None) -> None:
        """Note a finished step (and the backup map, when given). Best effort.

        Recovery decides from characters.json and the backups, not from this
        note, so a failed write here never fails the operation.
        """
        with self._lock:
            if self._payload is None:
                return
            payload = dict(self._payload)
            payload["step"] = step
            if step == STEP_ROLLING_BACK:
                payload["schema"] = _ROLLBACK_SCHEMA
            try:
                if records is not None:
                    payload["records"] = self._encode_records(records)
                _write_journal(self.path, payload)
            except Exception as exc:
                if step == STEP_ROLLING_BACK:
                    # The roster may already have the new name. If a crash
                    # leaves both directories, their presence alone cannot
                    # tell a rollback from a stray directory.
                    try:
                        (self.path / _ROLLBACK_NOTE).touch()
                        _flush_directory(self.path)
                    except OSError:
                        logger.warning("Could not mark rollback in %s", self.path.name)
                logger.warning(
                    "character operation journal %s could not note step %s: %r",
                    self.path.name, step, exc,
                )
                return
            self._payload = payload

    def defer_rollback(self, records, *, roster_restored: bool) -> None:
        """Keep a failed rollback for launch, protecting writes made before the retry."""
        with self._lock:
            if self._payload is None:
                return
            self._rollback_pending = True
            payload = dict(
                self._payload, schema=_ROLLBACK_SCHEMA, step=STEP_ROLLING_BACK,
                deferred=True, roster_restored=roster_restored,
            )
            published = []
            try:
                if not roster_restored and payload["operation"] == OPERATION_DELETE and not payload["tombstone_captured"]:
                    # Both roster writes can fail before replacement. With
                    # no tombstone file, remember whether the old entry is
                    # actually still live before handing control back.
                    recovery = _Recovery(self._config_manager, self.path, payload)
                    try:
                        payload["roster_restored"] = payload["old_name"] in recovery._read_characters()["猫娘"]
                    except _Undecidable:
                        # No marker distinguishes a later delete from this
                        # one. Retry files only if the character is still live.
                        payload["roster_unknown"] = True
                # Publish which paths are back in use in the first write.
                # "done" is stronger: the new directory entries are durable.
                restored = {
                    json.dumps(_encode_target(self._data_root, record["target"]), sort_keys=True): record["target"]
                    for record in records
                    if record.get("restored") or _matches_original(record["target"], record.get("backup"))
                }
                for item in payload["records"]:
                    target = restored.get(json.dumps(item["target"], sort_keys=True))
                    if target is not None:
                        item["published"] = True
                        published.append((item, target))
                _Recovery(self._config_manager, self.path, payload)._record_pending_targets()
                _write_journal(self.path, payload)
                self._payload = payload
            except Exception:
                if (
                    not published and roster_restored and self._payload["step"] == STEP_ROLLING_BACK
                    and not any(record.get("restored") for record in records)
                ):
                    # There are no published paths to remember, but a later
                    # deletion must still win even when tombstones are off.
                    try:
                        (self.path / _ROSTER_RESTORED_NOTE).touch()
                        _flush_directory(self.path)
                        return
                    except OSError:
                        pass  # Without evidence of roster restoration, stop replay below.
                # Without a durable publication map a retry could replace
                # files already returned to the application. Keep the backup
                # for manual recovery, just as for an unwritable launch.
                logger.error("Cannot persist rollback progress in %s, keeping backups", self.path.name)
                _retire_incomplete_rollback(self.path)
                return
            try:
                for item, target in published:
                    if item.get("backup") is None:
                        flush_restored_parent(target)
                    else:
                        os.lstat(target)
                        _flush_tree(target)
                    item["done"] = True
                _write_journal(self.path, payload)
                self._payload = payload
            except Exception as exc:
                logger.error("Could not record partial rollback in %s (%s)", self.path.name, type(exc).__name__)
                _leave_deferred_note(self.path)

    def restore_path(self, target: Path, backup: Path | None) -> None:
        """Register staging with the same journal the launcher will use."""
        if self._payload is None:
            raise RuntimeError("character operation journal was not begun")
        recovery = _Recovery(self._config_manager, self.path, self._payload, in_process=True)
        restore_character_path(target, backup, recovery=recovery)

    def settle(self) -> None:
        """The operation reached an outcome inside this process: drop marker and backups."""
        with self._lock:
            if self._payload and _cleanup_pending(self._payload):
                # A scratch cleanup error can outlive a successful
                # rollback. A retry must only clean scratch, never replay it.
                settled = dict(self._payload, schema=_ROLLBACK_SCHEMA, state=STATE_SETTLED)
                try:
                    _write_journal(self.path, settled)
                except Exception:
                    logger.error("Cannot record completed rollback in %s, keeping backups", self.path.name)
                    _retire_incomplete_rollback(self.path)
                    return
                try:
                    _Recovery(self._config_manager, self.path, settled)._clean_scratch()
                except Exception:
                    logger.warning("Character scratch cleanup pending in %s", self.path.name)
                    return
            self._payload = None
            _settle_directory(self.path)


class _Undecidable(Exception):
    """characters.json does not say which way to go; keep everything and do not count an attempt."""


class _Unrecoverable(Exception):
    """Retrying cannot help (a backup or a path is unusable); keep everything for manual recovery."""


class _TheaterConflict(_Unrecoverable):
    """Theater files and their shared index must stay out of this rollback."""


def _run_coroutine(coroutine):
    # On a helper thread: asyncio.run() on the calling thread would leave it
    # without a default event loop, and the caller is the launcher's main
    # thread, which goes on to start the servers. Whatever the coroutine
    # raises comes back out of result().
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="character-operation-recovery") as pool:
        return pool.submit(asyncio.run, coroutine).result()


def _is_contained_relative(text: str) -> bool:
    """Whether ``text`` is a relative path that cannot leave its base, under POSIX and Windows rules alike."""
    posix, native = PurePosixPath(text), PureWindowsPath(text)
    return bool(posix.parts) and not (
        posix.is_absolute()
        # "C:name" and a leading backslash are not absolute for pathlib, yet joining them replaces the base.
        or native.drive
        or native.root
        or ".." in posix.parts
        or ".." in native.parts
    )


def _is_plain_name(name: Any) -> bool:
    return (
        isinstance(name, str)
        and bool(name.strip())
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
        and name == Path(name).name
    )


def _backup_story_id(folder: str, backup: Path, directory: Path, journal: dict) -> str:
    """Find the installed story that owns a missing theater file."""
    from services.theater.numeric_v2_archive import (
        PUBLIC_ARCHIVE_QUARANTINE_DIRNAME,
        SESSION_QUARANTINE_DIRNAME,
        NumericV2ArchiveError,
        NumericV2ArchiveStore,
        _QUARANTINED_ARCHIVE_KEY_RE,
        _QUARANTINED_SESSION_NAME_RE,
    )
    from services.theater.numeric_v2_store import _read_numeric_v2_session_summary

    if folder == "sessions":
        summary = _read_numeric_v2_session_summary(backup, raise_on_io_error=True)
        return summary["story_id"] if summary else ""
    if folder in ("public_archives", "end_receipts"):
        # Public archives, staged archives and ending receipts identify the
        # story directly. A session pointer only names a receipt.
        payload = NumericV2ArchiveStore._read(backup)
        return str((payload or {}).get("story_id") or "").strip()
    if folder not in (PUBLIC_ARCHIVE_QUARANTINE_DIRNAME, SESSION_QUARANTINE_DIRNAME):
        return ""

    # Quarantine can contain invalid JSON. Scoped theater deletes also
    # recognize the original basename or session ID in this case.
    try:
        identity = NumericV2ArchiveStore._read(backup)
    except NumericV2ArchiveError as exc:
        if isinstance(exc.__cause__, OSError):
            raise
        identity = None
    if folder == SESSION_QUARANTINE_DIRNAME:
        identity = NumericV2ArchiveStore._quarantined_session_identity(identity)
        match = _QUARANTINED_SESSION_NAME_RE.fullmatch(backup.name)
    else:
        match = _QUARANTINED_ARCHIVE_KEY_RE.search(backup.name)
    # Deleting a character can also collect unowned quarantine entries.
    # A story ID alone cannot tell us whose forget marker guards the file.
    owner = str(journal.get("character_id") or "")
    name = str(journal.get("old_name") or "")
    attributed = NumericV2ArchiveStore._character_attribution(identity, owner, name)
    if attributed is False or not (owner or name):
        raise ValueError("quarantined theater backup does not match character")
    story = NumericV2ArchiveStore._payload_text(identity, "story_id")
    # Even a named character's copy may have the wrong story ID. If a
    # session backup exists, a later forget protects the session's story.
    session_id = NumericV2ArchiveStore._payload_text(identity, "session_id")
    for record in journal["records"]:
        raw = record.get("target") if isinstance(record, dict) else None
        if not isinstance(raw, dict) or raw.get("base") != _TARGET_IN_DATA_ROOT:
            continue
        target = PurePosixPath(str(raw.get("path") or ""))
        source = record.get("backup")
        if target.parent != PurePosixPath("theater/numeric_v2/sessions"):
            continue
        if not isinstance(source, str) or not _is_contained_relative(source):
            continue
        key = target.stem if folder == SESSION_QUARANTINE_DIRNAME else NumericV2ArchiveStore._session_key(target.stem)
        if session_id != target.stem and not (match and match.group(1) == key):
            continue
        summary = _read_numeric_v2_session_summary(directory / PurePosixPath(source), raise_on_io_error=True)
        if (
            not summary or summary["session_id"] != target.stem or not summary["story_id"]
            or (session_id and session_id != target.stem)
            or (story and story != summary["story_id"])
            or not NumericV2ArchiveStore._character_attribution(summary, owner, name)
        ):
            raise ValueError("quarantined theater backup conflicts with its session")
        story, attributed = summary["story_id"], True
    if story and attributed:
        return story
    raise ValueError("cannot attribute quarantined theater backup")


class _Recovery:
    def __init__(
        self, config_manager, directory: Path, payload: dict[str, Any], *,
        deferred: bool = False, in_process: bool = False,
    ):
        from services.theater.paths import theater_root

        self.config_manager = config_manager
        self.theater_index = theater_root(config_manager) / "numeric_v2" / "story_sessions.json"
        self.directory = directory
        self.payload = payload
        # An earlier launch already started on this journal, so the application
        # may have run since: nothing found at a target is deleted (see _set_aside).
        self.deferred = deferred
        self.in_process = in_process
        self.data_root = Path(config_manager.app_docs_dir)
        self.operation = str(payload.get("operation") or "")
        self.old_name = payload.get("old_name")
        self.new_name = payload.get("new_name")

    def run(self) -> str:
        if self.operation not in (OPERATION_RENAME, OPERATION_DELETE):
            raise _Unrecoverable(f"unknown operation {self.operation!r}")
        if not isinstance(self.old_name, str) or not self.old_name:
            raise _Unrecoverable("journal names no character")
        characters = self._read_characters()
        names = characters["猫娘"]
        if (self.payload.get("roster_restored") or self.payload.get("roster_unknown")) and self.old_name not in names:
            raise _Unrecoverable("character changed after the failed rollback")
        # Once the in-process rollback had started, characters.json may hold
        # either state while the files are already partly restored: finish
        # the rollback instead of building on them.
        rollback_started = (
            self.payload.get("step") == STEP_ROLLING_BACK
            or (self.directory / _ROLLBACK_NOTE).is_file()
        )
        if self.operation == OPERATION_RENAME:
            if not isinstance(self.new_name, str) or not self.new_name:
                raise _Unrecoverable("rename journal names no target")
            has_old, has_new = self.old_name in names, self.new_name in names
            if has_old == has_new:
                raise _Undecidable(
                    "characters.json holds both names" if has_old else "characters.json holds neither name"
                )
            present = self.new_name if has_new else self.old_name
            self._require_same_character(names[present], present)
            if has_new and not rollback_started and self._renamed_memory_is_missing():
                # The roster is written after the memory moved. Her memory under
                # neither name while its backup exists means the in-process
                # rollback had begun (older builds cleared the new name first) and its
                # note never reached the disk: completing the rename now would
                # drop the only copy left.
                rollback_started = True
                # Inferred rather than recorded, so as careful as after a
                # deferred launch: what stands at a target is kept aside.
                self.deferred = True
            if has_new and not rollback_started:
                self._finish_rename()
                return "completed"
            self._roll_back(characters if has_new else None)
            return "rolled_back"
        if self.old_name in names:
            self._require_same_character(names[self.old_name], self.old_name)
        if self.old_name not in names and not rollback_started:
            self._finish_delete(names)
            return "completed"
        if self.old_name not in names:
            from utils.config_manager import get_reserved

            expected = str(self.payload.get("character_id") or "").strip()
            if expected and any(
                str(get_reserved(card, "character_id", default="") or "").strip() == expected
                for card in names.values()
            ):
                raise _Unrecoverable("character was renamed after the failed deletion")
        if self.payload.get("tombstone_captured"):
            current = _tombstone_for(self.config_manager.load_character_tombstones_state(), self.old_name)
            if "tombstone_after" not in self.payload and (not self.deferred or self.old_name in names):
                # Legacy journals recorded only the previous marker. Pin
                # the observed one before the first fallible file restore.
                self.payload["tombstone_after"] = current
                _write_journal(self.directory, self.payload)
            elif self.deferred and current not in (
                self.payload.get("tombstone_before"), self.payload.get("tombstone_after"),
            ):
                raise _Unrecoverable("a later deletion owns the current tombstone")
        self._roll_back(None if self.old_name in names else characters)
        return "rolled_back"

    def _new_restore_scratch(self, target: Path) -> Path:
        # Always stage next to the target, even on a separate project volume.
        # Persist ownership before either the snapshot or the original enters it.
        encoded = _encode_target(self.data_root, target)
        scratch = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".neko_restore_{self.directory.name}_"))
        self.payload.setdefault("restore_scratch", []).append({"target": encoded, "scratch": scratch.name})
        try:
            _write_journal(self.directory, self.payload)
        except OSError:
            if self.in_process:
                # The live transaction still owns this scratch in memory.
                # A busy journal must not block restoring the character.
                logger.warning("Could not persist restore scratch for %s; continuing live rollback", self.directory.name)
                return scratch
            scratch.rmdir()
            raise
        return scratch

    def _discard_directory(self, target: Path) -> None:
        scratch = self._new_restore_scratch(target)
        try:
            rename_with_busy_retry(target, scratch / "old")
        finally:
            _discard_scratch(scratch)

    def _clean_scratch(self) -> None:
        from utils.storage.migration import classify_entry_no_follow, remove_runtime_entry

        for entry in self.payload.get("restore_scratch", []):
            name = entry["scratch"]
            if not _is_plain_name(name) or not name.startswith(f".neko_restore_{self.directory.name}_"):
                raise _Unrecoverable("invalid restore scratch location")
            target = self._decode_target(entry["target"])
            scratch = target.parent / name
            try:
                scratch.lstat()
            except FileNotFoundError:
                continue
            if classify_entry_no_follow(scratch) != "dir":
                raise _Unrecoverable("invalid restore scratch directory")
            # Both entries also survive a crash between the two renames,
            # before the exception handler can record the rescue flag.
            remaining = os.listdir(scratch)
            if "old" in remaining and (entry.get("rescue") or "new" in remaining):
                if self._set_aside(scratch / "old", original=target) is None:
                    raise OSError("could not preserve the displaced original")
            remove_runtime_entry(scratch)

        detached = self.payload.get("detached")
        if detached is None:
            return
        from utils.character_memory import iter_character_memory_roots

        target = self._decode_target(detached["target"])
        name = detached["scratch"]
        if (
            target.parent not in iter_character_memory_roots(self.config_manager)
            or not _is_plain_name(name)
            or not name.startswith(f".neko_remove_{self.directory.name}_")
        ):
            raise _Unrecoverable("invalid detached memory location")
        scratch = target.parent / name
        remove_runtime_entry(scratch)

    def _renamed_memory_is_missing(self) -> bool:
        memory_dir = getattr(self.config_manager, "memory_dir", None)
        if not memory_dir or not (_is_plain_name(self.old_name) and _is_plain_name(self.new_name)):
            return False
        if os.path.lexists(Path(memory_dir) / self.new_name):
            return False
        old_directory = os.path.normcase(os.path.abspath(Path(memory_dir) / self.old_name))
        for item in self.payload.get("records") or []:
            if not isinstance(item, dict) or item.get("backup") is None:
                continue
            try:
                target = self._decode_target(item.get("target"))
            except _Unrecoverable:
                continue
            if os.path.normcase(os.path.abspath(target)) == old_directory:
                return True
        return False

    def _require_same_character(self, entry: Any, name: str) -> None:
        """Refuse to act when the roster entry called ``name`` is not the journaled character.

        A name can be given to another character while a journal waits (the
        old one deleted, a new one created). Her memory must never be replaced
        by a backup of somebody else's.
        """
        from utils.config_manager import get_reserved

        expected = str(self.payload.get("character_id") or "").strip()
        actual = str(get_reserved(entry, "character_id", default="") or "").strip() if isinstance(entry, dict) else ""
        if expected and actual != expected:
            raise _Unrecoverable(f"the roster entry {name!r} belongs to another character")
        # A later round trip preserves both the ID and the name. The roster
        # may still hold our own rename event if restoring it failed, or the
        # original entry if the launcher's previous attempt got that far.
        if "roster_restored" in self.payload or (self.deferred and "renamed_events" in self.payload):
            if name == self.old_name:
                saved = get_reserved(self.payload.get("roster_entry"), "ai_context", "rename_events", default=[])
            else:
                saved = self.payload.get("renamed_events")
            if saved is None or get_reserved(entry, "ai_context", "rename_events", default=[]) != saved:
                raise _Unrecoverable("character changed after the failed rollback")

    def _read_characters(self) -> dict[str, Any]:
        # The file itself, not load_characters(): that one answers with the
        # default roster when the file is missing or broken, and a default
        # roster would send every interrupted rename down the wrong branch.
        path = Path(self.config_manager.get_runtime_config_path("characters.json"))
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise _Undecidable(f"characters.json is unreadable: {exc!r}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("猫娘"), dict):
            raise _Undecidable("characters.json holds no character roster")
        return data

    # -- rollback -----------------------------------------------------

    def _decode_target(self, raw: Any) -> Path:
        if not isinstance(raw, dict):
            raise _Unrecoverable("journal record without a target")
        base, text = raw.get("base"), str(raw.get("path") or "")
        if not text:
            raise _Unrecoverable("journal record without a target path")
        if base == _TARGET_IN_DATA_ROOT:
            if not _is_contained_relative(text):
                raise _Unrecoverable(f"journal target {text!r} leaves the data root")
            return self.data_root.joinpath(*PurePosixPath(text).parts)
        if base == _TARGET_ABSOLUTE:
            # Only the project (seed) memory root lies outside the data root.
            target = Path(text)
            project_memory = getattr(self.config_manager, "project_memory_dir", None)
            if project_memory and _relative_under(Path(project_memory), target) is not None:
                return target
        raise _Unrecoverable(f"journal target {text!r} is outside the known storage roots")

    def _decode_backup(self, raw: Any) -> Path | None:
        if raw is None:
            return None
        if not _is_contained_relative(str(raw)):
            raise _Unrecoverable(f"journal backup {raw!r} leaves the journal directory")
        return self.directory.joinpath(*PurePosixPath(str(raw)).parts)

    def _mark_done(self, item: dict[str, Any]) -> None:
        # Persisted per record: a later attempt then leaves alone what this one
        # already restored, including everything written to it since.
        item["done"] = True
        _write_journal(self.directory, self.payload)

    def _set_aside_destination(self, original: Path) -> Path:
        relative = _relative_under(self.data_root, original)
        suffix = self.directory.name.split(JOURNALED_DIR_TAG, 1)[-1]
        kept_root = self.directory.parent / f"{SET_ASIDE_DIR_PREFIX}{suffix}"
        destination = kept_root.joinpath(*(relative.parts if relative is not None else (original.name,)))
        candidate, number = destination, 1
        while os.path.lexists(candidate):
            number += 1
            candidate = destination.with_name(f"{destination.name}.{number}")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def _preserve_corrupt_index(self, index: Path) -> None:
        # Keep the live index in place until the filtered replacement is durable.
        candidate = self._set_aside_destination(index)
        shutil.copy2(index, candidate)
        _flush_tree(candidate, up_to=self.directory.parent)

    def _set_aside(self, target: Path, *, original: Path | None = None) -> Path | None:
        """Move what stands at ``target`` out of the way and keep it.

        An earlier launch left this journal in place and the application ran
        since: whatever is at a target that still has to be restored may have
        been written in between, so it is not deleted.
        """
        if not os.path.lexists(target):
            return
        candidate = self._set_aside_destination(original or target)
        try:
            rename_with_busy_retry(target, candidate, replace=True)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Another filesystem: the copy has to be whole and on disk before
            # the original goes.
            if target.is_dir() and not target.is_symlink():
                shutil.copytree(target, candidate, symlinks=True)
            else:
                shutil.copy2(target, candidate, follow_symlinks=False)
            _flush_tree(candidate, up_to=self.directory.parent)
            if target.is_dir() and not target.is_symlink():
                self._discard_directory(target)
            else:
                _remove_path(target)
        # Both ends of the move reach the disk before the record is marked
        # done: the kept copy with the new directories leading to it, and the
        # entry it left.
        try:
            _flush_tree(candidate, up_to=self.directory.parent)
            _flush_directory(target.parent)
        except OSError:
            if not os.path.lexists(target):
                _put_back(candidate, target, recovery=self)
            raise
        logger.warning(
            "character operation recovery found %s in place of what it has to restore; kept as %s",
            target, candidate,
        )
        return candidate

    def _character_paths(self, name: str) -> set[str]:
        from utils.character_memory import list_character_memory_paths

        targets = {str(path) for path in list_character_memory_paths(self.config_manager, name)}
        memory = getattr(self.config_manager, "memory_dir", None)
        if memory:
            targets.add(str(Path(memory) / name))
        faces = getattr(self.config_manager, "card_faces_dir", None)
        if faces:
            targets.add(str(Path(faces) / f"{name}.png"))
            targets.add(str(self.config_manager.card_face_meta_path(name)))
        return targets

    def _story_forget_marker(self, story_id: str) -> str:
        from services.theater.numeric_v2_archive import NumericV2ArchiveStore

        owner = str(self.payload.get("character_id") or "")
        if not owner:
            return ""
        store = NumericV2ArchiveStore(self.theater_index.parent.parent)
        marker = store.forget_marker(story_id, owner)
        if marker:
            # The original marker can itself be restored on an earlier
            # attempt. That is not a new forget by the user.
            path = store._forget_marker_path(story_id, owner)
            encoded = _encode_target(self.data_root, path)
            for item in self.payload["records"]:
                if item["target"] == encoded and _matches_original(path, self._decode_backup(item.get("backup"))):
                    return ""
        return marker

    def _pending_snapshot(self, target: Path, backup: Path | None) -> dict[str, int | str]:
        from utils.storage.migration import metadata_fingerprint, snapshot_runtime_entry

        snapshot = snapshot_runtime_entry(target)
        if snapshot["kind"] == "missing" and backup is not None and target.parent.parent == self.theater_index.parent:
            # The session and its slot can be restored ahead of a cold
            # archive. Each missing file needs its own deletion guard.
            from services.theater.numeric_v2_registry import NumericV2PackageRegistry

            story_id = _backup_story_id(target.parent.name, backup, self.directory, self.payload)
            registry = NumericV2PackageRegistry(self.theater_index.parent / "packages")
            if story_id and (marker := self._story_forget_marker(story_id)):
                snapshot["forget_marker"] = marker
            if story_id and registry.package_file_exists(story_id):
                snapshot["story_package"] = metadata_fingerprint(registry.package_path(story_id))
        return snapshot

    def _record_pending_targets(self) -> None:
        """Either name may be live after a failed rollback. Record even missing entries."""
        from utils.storage.migration import StorageMigrationError

        # Only the shared index is merged by slot. The sessions it references
        # and the other character-owned files are restored as whole entries.
        for item in self.payload["records"]:
            target = self._decode_target(item["target"])
            if not item.get("published") and target != self.theater_index:
                try:
                    backup = self._decode_backup(item.get("backup"))
                    item["pending_snapshot"] = self._pending_snapshot(target, backup)
                except (OSError, ValueError, StorageMigrationError):
                    # A locked entry or unreadable session cannot establish a baseline.
                    item["pending_snapshot"] = None

    def _check_active_targets(self, records, name: str) -> list[Path]:
        """Do not replace new writes, even when the roster already has the original name."""
        from utils.character_memory import paths_refer_to_same_directory_entry

        targets = self._character_paths(name) if _is_plain_name(name) else set()
        # A fallback marker confirms the roster but carries no file hashes.
        # Restore missing originals, never assume a live copy is disposable.
        roster_only = (self.directory / _ROSTER_RESTORED_NOTE).is_file()
        pending_index = any(target == self.theater_index and not item.get("done") for item, target, _ in records)
        initialized = []
        for item, target, backup in records:
            if target == self.theater_index:
                continue
            # A later story deletion removes both the file and its slot.
            # Check before skipping published files: the index may still
            # need a merge even when the session itself was already synced.
            theater_file = self.theater_index.parent in target.parents
            if not os.path.lexists(target):
                if not theater_file or backup is None:
                    continue
                if item.get("done") and not (pending_index and target.parent == self.theater_index.parent / "sessions"):
                    continue
                if item.get("published") or roster_only:
                    raise _TheaterConflict("theater data was removed after the failed character operation")
                if "pending_snapshot" in item:
                    previous = item["pending_snapshot"]
                    if previous is None or previous != self._pending_snapshot(target, backup):
                        raise _TheaterConflict("cannot confirm the missing theater file still belongs to this rollback")
                continue
            exact = str(target) in targets
            if item.get("published"):
                # Published originals stay in place. Only switching away from
                # a separate new-name entry could orphan its later writes.
                if name == self.old_name or not exact:
                    continue
            elif "pending_snapshot" not in item and not roster_only:
                continue  # Legacy journal: keep the unverified entry aside.
            # A case-only rename can have one record under the old spelling.
            # A case-sensitive volume can instead have two distinct entries.
            if not theater_file and not exact and not any(
                str(target).casefold() == path.casefold() and paths_refer_to_same_directory_entry(target, Path(path))
                for path in targets
            ):
                continue
            if (
                not theater_file and (backup is None or not item.get("published"))
                and target.name.casefold() == name.casefold()
                and _only_initial_memory(target)
            ):
                if backup is None:
                    initialized.append(target)
                # With a backup, the normal restore itself sets this entry aside.
                continue
            # An unregistered destination could already contain mergeable
            # memory. A published copy is safe only while it still matches.
            if item.get("published") or "pending_snapshot" not in item:
                unchanged = backup is not None and _same_snapshot_contents(target, backup)
            else:
                unchanged = item["pending_snapshot"] == self._pending_snapshot(target, backup)
                # A previous launch can die after publishing the backup but
                # before recording progress. Recognize only an exact copy
                # with its original spelling, then finish the pending sync.
                if not unchanged and _matches_original(target, backup):
                    item["published"] = True
                    continue
            if not unchanged:
                if theater_file:
                    raise _TheaterConflict("theater progress changed after the failed character operation")
                raise _Unrecoverable("new data appeared under the active character")
        return initialized

    @staticmethod
    def _check_backups(records, conflict=_Unrecoverable) -> None:
        # Validate each group before touching it: a path under the other
        # spelling may be the only remaining copy.
        for item, target, backup in records:
            if item.get("done") or backup is None:
                continue
            try:
                backup.lstat()
            except FileNotFoundError:
                if item.get("planned"):
                    continue
                raise conflict(f"backup missing for {target}") from None
            if isinstance(item.get("evidence"), dict) and _measure_tree(backup) != item["evidence"]:
                raise conflict(f"backup incomplete for {target}")

    def _roll_back(self, characters_to_restore: dict[str, Any] | None) -> None:
        """Put every recorded target back; ``characters_to_restore`` is characters.json when it needs its entry back."""
        if characters_to_restore is not None and not isinstance(self.payload.get("roster_entry"), dict):
            raise _Unrecoverable("journal holds no roster entry to put back")
        raw_records = self.payload.get("records")
        if not isinstance(raw_records, list):
            raise _Unrecoverable("journal holds no backup map")
        records = []
        for item in raw_records:
            if not isinstance(item, dict):
                raise _Unrecoverable("journal record is not an object")
            records.append((item, self._decode_target(item.get("target")), self._decode_backup(item.get("backup"))))
        # Deepest target first, like the in-process restore.
        records.sort(key=lambda record: len(record[1].parts), reverse=True)

        index = self.theater_index
        initialized = []
        theater_error: Exception | None = None
        if self.deferred:
            # A different character may have created this shared index since
            # rollback. It is neither evidence of new chats nor ours to move.
            records = [row for row in records if row[1] != index or row[2] is not None]
            active_name = self.old_name if characters_to_restore is None else self.new_name
            # A deleted story or an unowned quarantine file must not strand
            # memory and card backups. Check those paths independently, and
            # never restore a slot without checking its sessions as a group.
            personal = [row for row in records if index.parent not in row[1].parents]
            theater = [row for row in records if index.parent in row[1].parents]
            self._check_backups(personal)
            initialized = self._check_active_targets(personal, active_name)
            if theater and not self.payload.get("theater_conflict"):
                from utils.storage.migration import StorageMigrationError

                try:
                    self._check_backups(theater, _TheaterConflict)
                    self._check_active_targets(theater, active_name)
                except _TheaterConflict as exc:
                    # A retry after a busy memory file must not later undo a
                    # deletion, even if the user reinstalls the same story.
                    self.payload["theater_conflict"] = str(exc)
                    _write_journal(self.directory, self.payload)
                except (OSError, ValueError, StorageMigrationError) as exc:
                    # An unreadable session may be available next launch. Keep
                    # the whole theater group pending until we can verify it.
                    theater_error = exc
            if self.payload.get("theater_conflict") or theater_error is not None:
                records = personal
        else:
            self._check_backups(records)

        deferred = self.deferred
        failures: list[BaseException] = []
        for item, target, backup in records:
            if item.get("done") or backup is None:
                continue
            try:
                if os.path.lexists(backup):
                    # A previous rollback may have published this path before
                    # losing its final sync. Retry the sync, keeping new writes
                    # active. If publication did not survive, restore normally.
                    if not item.get("published") or not os.path.lexists(target):
                        if deferred and target == index:
                            from services.theater.numeric_v2_store import restore_missing_character_slots

                            restore_missing_character_slots(
                                target, backup,
                                character_id=str(self.payload.get("character_id") or ""),
                                session_ids={p.stem for _, p, b in records if b and p.parent == index.parent / "sessions"},
                                preserve_corrupt=self._preserve_corrupt_index,
                            )
                        else:
                            restore_character_path(
                                target, backup, set_aside=self._set_aside if deferred else None, recovery=self,
                            )
                        item["published"] = True
                    _flush_tree(target)
                self._mark_done(item)
            except Exception as exc:  # noqa: BLE001 - collected, the first one is raised below
                failures.append(exc)
        if failures:
            # Entries the operation created are only removed once everything
            # it took away is back.
            raise failures[0]
        # Already-published records can be marked done. Preserve even the
        # generated files before switching away from their name.
        for target in initialized:
            self._set_aside(target)
        if characters_to_restore is not None:
            self._restore_roster(characters_to_restore)
        # A following cleanup or tombstone write can still fail. Once the
        # roster is back, its later absence belongs to another operation.
        if not self.payload.get("roster_restored"):
            self.payload["roster_restored"] = True
            _write_journal(self.directory, self.payload)
        for item, target, backup in records:
            if item.get("done") or backup is not None:
                continue
            try:
                if not item.get("published"):
                    if deferred:
                        self._set_aside(target)
                    else:
                        try:
                            _remove_path(target, scratch_root=self.directory)
                        except OSError as exc:
                            if exc.errno != errno.EXDEV:
                                raise
                            self._discard_directory(target)
                    item["published"] = True
                flush_restored_parent(target)
                self._mark_done(item)
            except Exception as exc:  # noqa: BLE001 - collected, the first one is raised below
                failures.append(exc)
        if self.operation == OPERATION_DELETE:
            try:
                self._restore_tombstone()
            except Exception as exc:  # noqa: BLE001 - collected, the first one is raised below
                failures.append(exc)
        if failures:
            raise failures[0]
        if theater_error is not None:
            raise theater_error
        if self.payload.get("theater_conflict"):
            self._clean_scratch()
            raise _Unrecoverable(f"character restored, theater backups retained: {self.payload['theater_conflict']}")

    def _restore_roster(self, characters: dict[str, Any]) -> None:
        # Only this character's entry, at its old position: the rest of the
        # file is taken as it is on disk now.
        entry = self.payload["roster_entry"]
        items = list(characters["猫娘"].items())
        if self.operation == OPERATION_RENAME:
            # The rename moved the entry to the end under its new name.
            if "renamed_events" in self.payload:
                from utils.config_manager import delete_reserved, get_reserved, set_reserved

                # Undo only the history change made by this rename. Profile
                # edits saved under the new name must follow it back.
                previous_events = get_reserved(entry, "ai_context", "rename_events")
                entry = characters["猫娘"][self.new_name]
                if previous_events is None:
                    delete_reserved(entry, "ai_context", "rename_events")
                else:
                    set_reserved(entry, "ai_context", "rename_events", previous_events)
            items = [(name, value) for name, value in items if name != self.new_name]
            if characters.get("当前猫娘") == self.new_name:
                characters["当前猫娘"] = self.old_name
        try:
            index = int(self.payload.get("roster_index"))
        except (TypeError, ValueError):
            index = -1
        if not 0 <= index <= len(items):
            index = len(items)
        items.insert(index, (self.old_name, entry))
        characters["猫娘"] = dict(items)
        # Undoing a write that already happened, like the in-process rollback.
        self.config_manager.save_characters(characters, bypass_write_fence=True)

    def _restore_tombstone(self) -> None:
        # Only this character's entry: the rest of the file may be newer than
        # the journal when an earlier launch could not finish the recovery.
        if not self.payload.get("tombstone_captured"):
            return
        before = self.payload.get("tombstone_before")
        state = self.config_manager.load_character_tombstones_state()
        entries = list(state.get("tombstones") or []) if isinstance(state, dict) else []
        current = [
            entry for entry in entries
            if isinstance(entry, dict) and str(entry.get("character_name") or "").strip() == self.old_name
        ]
        if current == ([before] if isinstance(before, dict) else []):
            return
        kept = [entry for entry in entries if entry not in current]
        if isinstance(before, dict):
            kept.append(before)
            kept.sort(key=lambda entry: str(entry.get("character_name") or "") if isinstance(entry, dict) else "")
        restored = dict(state) if isinstance(state, dict) else {}
        restored["tombstones"] = kept
        self.config_manager.save_character_tombstones_state(restored)

    # -- roll forward -------------------------------------------------

    def _finish_rename(self) -> None:
        old_name, new_name = self.old_name, self.new_name
        if not (_is_plain_name(old_name) and _is_plain_name(new_name)):
            raise _Unrecoverable("rename journal holds a name that is not a plain file name")
        memory_dir = getattr(self.config_manager, "memory_dir", None)
        if memory_dir:
            from utils.character_memory import paths_refer_to_same_directory_entry

            leftover = Path(memory_dir) / old_name
            # A rename that only changes the case of the name leaves one
            # directory that answers to both names where the filesystem
            # ignores case; that is the renamed memory, not a leftover.
            renamed_in_place = paths_refer_to_same_directory_entry(leftover, Path(memory_dir) / new_name)
            if (
                not renamed_in_place
                and leftover.is_dir()
                and not leftover.is_symlink()
                and any(leftover.iterdir())
            ):
                # The roster was written after the memory moved, so memory
                # still under the old name means something else happened.
                raise _Undecidable(f"memory is still present under the old name {old_name!r}")
        failures: list[BaseException] = []

        def attempt(step) -> None:
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - every step runs, the first failure is raised last
                failures.append(exc)

        attempt(self._rebind_theater)

        def migrate_cards() -> None:
            faces_dir = Path(self.config_manager.card_faces_dir)
            meta_path = self.config_manager.card_face_meta_path
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            migrate_renamed_card_file(
                faces_dir / f"{old_name}.png",
                faces_dir / f"{new_name}.png",
                faces_dir / f"{new_name}.png.conflict-{stamp}.bak",
            )
            migrate_renamed_card_file(
                Path(meta_path(old_name)),
                Path(meta_path(new_name)),
                Path(meta_path(f"{new_name}.conflict-{stamp}.bak")),
            )

        attempt(migrate_cards)

        def rename_greeting() -> None:
            from utils.new_character_greeting_state import rename_pending

            _run_coroutine(rename_pending(self.config_manager, old_name, new_name))

        attempt(rename_greeting)
        if failures:
            raise failures[0]

    def _rebind_theater(self) -> None:
        character_id = str(self.payload.get("character_id") or "").strip()
        if not character_id:
            return
        from services.theater.paths import theater_root

        root = theater_root(self.config_manager)
        if not (root / "numeric_v2").is_dir():
            # No theater data at all: nothing to rebind, nothing to import.
            return
        from services.theater.numeric_v2_archive import NumericV2ArchiveStore
        from services.theater.numeric_v2_identity import numeric_v2_catgirl_binding
        from services.theater.numeric_v2_store import update_numeric_v2_character_bindings

        _run_coroutine(update_numeric_v2_character_bindings(
            root,
            character_id=character_id,
            legacy_catgirl_name=self.old_name,
            catgirl_binding=numeric_v2_catgirl_binding(self.config_manager, self.new_name),
        ))
        NumericV2ArchiveStore(root).update_character_binding(
            character_id=character_id,
            legacy_catgirl_name=self.old_name,
            catgirl_name=self.new_name,
        )

    def _finish_delete(self, names: dict[str, Any]) -> None:
        failures: list[BaseException] = []
        character_uid = str(self.payload.get("character_uid") or "").strip()
        if character_uid:
            # Only the first recovery knows that no subsequent re-import
            # could have created a new intent for the deleted UID.
            if not self.deferred and (self.data_root / "chat_sync" / "state.sqlite3").is_file():
                try:
                    from services.chat_sync.runtime import notify_local_character_deleted
                    from utils.config_manager.reserved_schema import get_character_uid, is_valid_character_uid

                    live = {get_character_uid(card) if isinstance(card, dict) else None for card in names.values()}
                    if is_valid_character_uid(character_uid) and None not in live and character_uid not in live:
                        _run_coroutine(notify_local_character_deleted(self.config_manager, character_uid))
                except Exception:
                    # Optional sync must not hold up recovery of the local roster.
                    logger.warning("Could not resume chat sync cleanup for a recovered deletion")
            try:
                from utils.chat_avatar_store import remove_record
                from utils.config_manager.storage_roots import chat_avatar_directory

                remove_record(chat_avatar_directory(self.config_manager), character_uid)
            except Exception as exc:  # noqa: BLE001 - every step runs, the first failure is raised last
                failures.append(exc)
        if not self.payload.get("unsafe_name_rescue"):
            try:
                from utils.new_character_greeting_state import remove_pending

                _run_coroutine(remove_pending(self.config_manager, self.old_name))
            except Exception as exc:  # noqa: BLE001 - every step runs, the first failure is raised last
                failures.append(exc)
        if failures:
            raise failures[0]


def _retire_directory(directory: Path) -> Path:
    """Rename a journal directory so that no launch scans it again; its content is kept."""
    retired = directory.with_name(directory.name.replace(JOURNALED_DIR_TAG, _RETIRED_DIR_PREFIX, 1))
    try:
        os.replace(directory, retired)
    except OSError:
        logger.error("character operation journal %s could not be taken out of the scan", directory, exc_info=True)
        return directory
    return retired


def _retire_incomplete_rollback(directory: Path) -> None:
    """Stop an outdated marker from replaying over the live application."""
    if _retire_directory(directory) != directory:
        return
    for note in (directory / _INCOMPLETE_NOTE, _external_stop_note(directory)):
        try:
            note.touch()
            _flush_directory(note.parent)
            return
        except OSError:
            continue
    logger.error("Cannot mark incomplete rollback in %s or its parent", directory.name)
    _leave_deferred_note(directory)


def _recover_directory(config_manager, directory: Path) -> dict[str, Any]:
    report: dict[str, Any] = {"directory": directory.name}
    journal_path = directory / JOURNAL_FILENAME
    if not os.path.lexists(journal_path):
        # begin() never ran: the process died while backups were being taken,
        # before anything was changed.
        _discard_scratch(directory)
        report["outcome"] = "discarded"
        return report
    try:
        payload = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        logger.warning("character operation journal %s is unreadable; leaving it in place: %r", directory, exc)
        report["outcome"] = "unreadable"
        return report
    if not isinstance(payload, dict) or payload.get("schema") not in (JOURNAL_SCHEMA, _ROLLBACK_SCHEMA):
        logger.warning("character operation journal %s has an unknown schema; leaving it in place", directory)
        report["outcome"] = "unreadable"
        return report
    state = payload.get("state")
    if (directory / _INCOMPLETE_NOTE).is_file() or _external_stop_note(directory).is_file():
        report.update({"outcome": "abandoned", "reason": "rollback progress unknown", "path": str(directory)})
        return report
    if state == STATE_SETTLED:
        if _cleanup_pending(payload):
            _Recovery(config_manager, directory, payload)._clean_scratch()
        _preserve_handover_origin(directory)
        _settle_directory(directory)
        report["outcome"] = "discarded"
        return report
    report.update({
        "operation": payload.get("operation"),
        "old_name": payload.get("old_name"),
        "new_name": payload.get("new_name"),
        "step": payload.get("step"),
    })
    if state == STATE_ABANDONED:
        logger.warning(
            "character operation journal %s was given up on (%s); its backups are kept for manual recovery",
            directory, payload.get("last_error"),
        )
        report.update({"outcome": "abandoned", "reason": str(payload.get("last_error") or "")[:200], "path": str(directory)})
        return report
    if state != STATE_ACTIVE:
        logger.warning("character operation journal %s has unknown state %r; leaving it in place", directory, state)
        report["outcome"] = "unreadable"
        return report

    # The attempt goes into the marker before anything is touched. Whatever
    # happens next (a failure, an undecidable roster, the launcher dying
    # halfway), the following launch knows that this one started and that the
    # application may have run in between, and counts it.
    if (directory / _ROSTER_RESTORED_NOTE).is_file():
        payload.update(deferred=True, roster_restored=True)
    was_deferred = bool(payload.get("deferred")) or os.path.lexists(_deferred_note(directory))
    try:
        attempts = int(payload.get("recovery_attempts") or 0) + 1
    except (TypeError, ValueError):
        attempts = MAX_RECOVERY_ATTEMPTS + 1
    payload["recovery_attempts"] = attempts
    payload["deferred"] = True
    if attempts > MAX_RECOVERY_ATTEMPTS:
        # Earlier launches used up the attempts without being able to say so.
        payload["state"] = STATE_ABANDONED
    try:
        _write_journal(directory, payload)
    except Exception:  # noqa: BLE001 - handled by taking the journal out of the scan
        # A journal that cannot record the attempt is not acted on at all: the
        # next launch would take its targets for untouched since the operation.
        logger.error("character operation journal %s cannot be written; it is kept and no longer scanned", directory, exc_info=True)
        retired = _retire_directory(directory)
        if retired == directory:
            # Still in the scan and still saying nothing of this launch.
            _leave_deferred_note(directory)
        report.update({"outcome": "abandoned", "reason": "the journal cannot be written", "path": str(retired)})
        return report
    if payload["state"] == STATE_ABANDONED:
        report.update({"outcome": "abandoned", "reason": str(payload.get("last_error") or "")[:200], "path": str(directory)})
        return report

    try:
        recovery = _Recovery(config_manager, directory, payload, deferred=was_deferred)
        outcome = recovery.run()
    except Exception as exc:  # noqa: BLE001 - recovery must never fail the launch
        # A launch that cannot decide counts like one that failed: a journal
        # must not stay ready to act for weeks while the roster changes under it.
        undecided = isinstance(exc, _Undecidable)
        abandoned = isinstance(exc, _Unrecoverable) or attempts >= MAX_RECOVERY_ATTEMPTS
        payload["last_error"] = str(exc)[:500] if undecided else repr(exc)[:500]
        if abandoned:
            payload["state"] = STATE_ABANDONED
        try:
            _write_journal(directory, payload)
        except Exception:  # noqa: BLE001 - the attempt itself is already on disk
            logger.warning("character operation journal %s could not record how the recovery ended", directory, exc_info=True)
            if abandoned:
                directory = _retire_directory(directory)
        logger.log(
            logging.WARNING if undecided else logging.ERROR,
            "interrupted character %s of %r could not be recovered (launch %d, %s): %s; backups stay in %s",
            payload.get("operation"), payload.get("old_name"), attempts,
            "giving up" if abandoned else "will try again at the next launch", payload["last_error"], directory,
            exc_info=not undecided,
        )
        report.update({
            "outcome": "abandoned" if abandoned else ("undecided" if undecided else "failed"),
            "reason": payload["last_error"][:200],
            "path": str(directory),
        })
        return report

    # Recovery runs before the launcher retries handover. Keep any proof
    # of publication outside the journal before consuming its backups.
    if _cleanup_pending(payload) or os.path.lexists(directory / _HANDOVER_ORIGIN):
        # Rename and delete share this final step. If a lock still blocks
        # cleanup the next launch must retry only scratch removal.
        payload["state"] = STATE_SETTLED
        _write_journal(directory, payload)
        recovery._clean_scratch()
    _preserve_handover_origin(directory)
    _settle_directory(directory)
    logger.warning(
        "interrupted character %s of %r was %s at launch",
        payload.get("operation"), payload.get("old_name"),
        "rolled back" if outcome == "rolled_back" else "completed",
    )
    report["outcome"] = outcome
    return report


def recover_pending_character_operations(config_manager) -> list[dict[str, Any]]:
    """Finish or undo character renames / deletes a previous process died in the middle of.

    Call it before any server opens character files. With nothing pending it
    costs one directory listing. It never raises: a recovery that fails is
    logged and its marker and backups stay where they are. Returns one report
    per journal directory found.
    """
    reports: list[dict[str, Any]] = []
    try:
        data_root = getattr(config_manager, "app_docs_dir", None)
        if not isinstance(data_root, (str, os.PathLike)) or not str(data_root):
            return reports
        backup_root = Path(data_root) / BACKUP_ROOT_DIRNAME
        try:
            directories = sorted(
                entry for entry in backup_root.iterdir()
                if JOURNALED_DIR_TAG in entry.name and entry.is_dir() and not entry.is_symlink()
            )
        except OSError:
            return reports
        for directory in directories:
            try:
                reports.append(_recover_directory(config_manager, directory))
            except Exception as exc:  # noqa: BLE001 - one journal must not stop the others
                logger.error("character operation journal %s failed to recover", directory, exc_info=True)
                reports.append({"directory": directory.name, "outcome": "failed", "reason": repr(exc)[:200]})
    except Exception:  # noqa: BLE001 - recovery must never fail the launch
        logger.error("character operation recovery failed", exc_info=True)
    return reports


_PENDING = "pending"
_CLOSED = "closed"
_UNKNOWN = "unknown"


def _handover_state(directory: Path) -> str:
    """Whether the journal in ``directory`` still waits to be recovered there.

    ``_CLOSED`` also covers a missing marker and one that does not parse: the
    only writer that can leave it half-written is ``_close_journal_in_place``,
    which runs after the copy for the new root is complete. A missing marker
    lets nothing partial through either: a staged copy is published only when
    it has its own marker, which it gets last. ``_UNKNOWN`` is a marker that
    could not be read at all; nothing is decided on it.
    """
    try:
        payload = json.loads((directory / JOURNAL_FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _CLOSED
    except OSError:
        return _UNKNOWN
    except (UnicodeError, ValueError):
        return _CLOSED
    if isinstance(payload, dict) and (
        payload.get("state") in (STATE_ACTIVE, STATE_ABANDONED)
        or (payload.get("state") == STATE_SETTLED and _cleanup_pending(payload))
    ):
        return _PENDING
    return _CLOSED


def defer_pending_character_operations(config_manager) -> int:
    """Note beside every journal still waiting that the application starts without recovering it.

    For the ways of starting the servers that do not go through the launcher
    (a container, each server started by hand). Nothing recovers there, so
    the application runs on the half-done state and may write where a journal
    would restore. With the note, a recovery by a later launch keeps aside
    what it finds at a target instead of deleting it, exactly as after a
    launch that had already started on the journal. Behind the launcher every
    journal still waiting says so in its marker already, and the note changes
    nothing. One directory listing when nothing waits. Never raises; returns
    how many notes it left.
    """
    noted = 0
    try:
        data_root = getattr(config_manager, "app_docs_dir", None)
        if not isinstance(data_root, (str, os.PathLike)) or not str(data_root):
            return noted
        try:
            directories = sorted(
                entry for entry in (Path(data_root) / BACKUP_ROOT_DIRNAME).iterdir()
                if JOURNALED_DIR_TAG in entry.name and entry.is_dir() and not entry.is_symlink()
            )
        except OSError:
            return noted
        for directory in directories:
            note = _deferred_note(directory)
            if _handover_state(directory) == _CLOSED or os.path.lexists(note):
                continue
            _leave_deferred_note(directory)
            if os.path.lexists(note):
                noted += 1
                logger.warning(
                    "character operation journal %s is still waiting and nothing recovers it in this start; "
                    "noted, so that a later recovery keeps what is written from now on",
                    directory,
                )
    except Exception:  # noqa: BLE001 - never fails the start of a server
        logger.error("pending character operation journals could not be noted", exc_info=True)
    return noted


def _close_journal_in_place(directory: Path) -> None:
    """Durably turn the marker in ``directory`` into a settled one and keep everything else.

    For handing a journal over to another root: its backups are still the
    source of the copy being published, so nothing is removed here (unlike
    ``_settle_directory``, which is for an operation that reached its outcome).
    The marker is rewritten in place rather than unlinked or replaced: no
    directory entry changes, so flushing the file makes it final on every
    platform, also across a power loss.
    """
    content = json.dumps(
        {"schema": JOURNAL_SCHEMA, "state": STATE_SETTLED, "updated_at": _utc_now_iso()},
    ).encode("utf-8")
    with open(directory / JOURNAL_FILENAME, "r+b") as marker:
        marker.write(content)
        marker.truncate()
        marker.flush()
        os.fsync(marker.fileno())


def _skip_marker_of(directory: Path):
    """An ``ignore`` for ``shutil.copytree`` that leaves out the marker of ``directory`` itself."""
    top = os.path.normcase(os.path.abspath(directory))

    def ignore(folder, names):
        if os.path.normcase(os.path.abspath(folder)) != top:
            return []
        return [name for name in names if name == JOURNAL_FILENAME]

    return ignore


def _rebase_story_packages(payload: dict, directory: Path, staging: Path, fingerprints: dict[str, str]) -> bool:
    """Transfer only verified package identities to the copied data root."""
    if payload.get("schema") != _ROLLBACK_SCHEMA or payload.get("state") != STATE_ACTIVE:
        return False
    from services.theater.numeric_v2_registry import NumericV2PackageRegistry
    from utils.storage.migration import StorageMigrationError, metadata_fingerprint

    packages = Path("theater") / "numeric_v2" / "packages"
    source = NumericV2PackageRegistry(directory.parent.parent / packages)
    copied = NumericV2PackageRegistry(staging.parent.parent / packages)
    changed = False
    for item in payload.get("records") or ():
        snapshot = item.get("pending_snapshot") if isinstance(item, dict) else None
        if not isinstance(snapshot, dict) or not snapshot.get("story_package") or item.get("done"):
            continue
        backup = str(item.get("backup") or "")
        if not _is_contained_relative(backup) or not isinstance(item.get("target"), dict):
            continue
        folder = PurePosixPath(str(item["target"].get("path") or "")).parent.name
        try:
            story_id = _backup_story_id(folder, staging / PurePosixPath(backup), staging, payload)
            if not story_id or not source.package_file_exists(story_id) or not copied.package_file_exists(story_id):
                continue
            original, replica = source.package_path(story_id), copied.package_path(story_id)
            # A migration copies bytes and mtime, but not change/creation
            # time. Check both ends before handing the guard to the new
            # file. A reinstall can have byte-identical package contents.
            # A failed handover may be retried long after the application
            # used the new root. Only the migration can vouch for its copy.
            fingerprint = fingerprints.get(replica.name)
            if (
                fingerprint and metadata_fingerprint(replica) == fingerprint
                and metadata_fingerprint(original) == snapshot["story_package"]
                and original.stat().st_mtime_ns == replica.stat().st_mtime_ns
                and _same_snapshot_contents(original, replica)
                and metadata_fingerprint(replica) == fingerprint
                and metadata_fingerprint(original) == snapshot["story_package"]
            ):
                snapshot["story_package"] = fingerprint
                changed = True
        except (OSError, ValueError, StorageMigrationError):
            # If the copy cannot be proven, keep the old guard and backups.
            continue
    return changed


def _stage_marker(directory: Path, staging: Path, fingerprints: dict[str, str] | None) -> None:
    """Give a staged copy its marker, whole and flushed or not at all.

    It goes in after everything else is copied and on disk. A staged copy
    that has a marker is therefore whole, also when its source has since
    been cleaned away and can no longer vouch for it.
    """
    # Publish the source identity together with the copy. Only its final
    # name, never the staging path, can vouch for a completed handover.
    atomic_write_json(staging / _HANDOVER_ORIGIN, _handover_identity(directory, prepare=True), strict_dir_sync=True)
    partial = staging / (JOURNAL_FILENAME + ".partial")
    shutil.copyfile(directory / JOURNAL_FILENAME, partial)
    if isinstance(fingerprints, dict) and fingerprints:
        payload = json.loads(partial.read_text(encoding="utf-8"))
        if _rebase_story_packages(payload, directory, staging, fingerprints):
            partial.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _flush_file(partial)
    os.replace(partial, staging / JOURNAL_FILENAME)
    _flush_tree(staging / JOURNAL_FILENAME)


def _handover_receipt(directory: Path) -> Path:
    return directory.with_name(directory.name + _HANDOVER_RECEIPT_SUFFIX)


def _read_handover_witness(witness: Path) -> str:
    from utils.storage.migration import classify_entry_no_follow

    try:
        if classify_entry_no_follow(witness) != "file":
            raise FileNotFoundError
        payload = json.loads(witness.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        # The directory itself still exists. Never treat a vanished witness
        # as permission to discard the only proof of publication.
        raise ValueError("missing handover witness") from exc
    except ValueError as exc:
        raise ValueError("invalid handover witness") from exc
    token = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not _HANDOVER_TOKEN.fullmatch(token):
        raise ValueError("invalid handover witness")
    return token


def _handover_identity(directory: Path, *, prepare: bool = False) -> dict | None:
    original = directory.lstat()
    identity = {"journal": directory.name, "device": original.st_dev, "inode": original.st_ino}
    if not original.st_ino:
        # On volumes without a usable directory ID, bind the staged proof
        # to a unique file inside the original. Never create it on retry.
        witness = directory / _HANDOVER_WITNESS
        if prepare:
            atomic_write_json(witness, {"id": os.urandom(16).hex()}, strict_dir_sync=True)
        try:
            identity["witness"] = _read_handover_witness(witness)
        except ValueError as exc:
            if prepare:
                raise
            logger.error("Keeping character backup %s: %s", directory.name, str(exc))
            return None
    return identity


def _preserve_handover_origin(destination: Path) -> Path:
    """Keep the proof of publication until the old root has its receipt."""
    origin = destination / _HANDOVER_ORIGIN
    saved = destination.with_name(destination.name + ".received")
    try:
        origin.lstat()
    except FileNotFoundError:
        return saved
    _flush_directory(destination.parent)
    os.replace(origin, saved)
    _flush_directory(destination.parent)
    return saved


def _confirm_handover(directory: Path, destination: Path) -> None:
    """Record publication before attempting any cleanup in the old root."""
    from utils.storage.migration import classify_entry_no_follow

    if classify_entry_no_follow(destination.parent) != "dir":
        return
    if os.path.lexists(destination) and classify_entry_no_follow(destination) != "dir":
        return
    saved = _preserve_handover_origin(destination)
    try:
        saved.lstat()
    except FileNotFoundError:
        # The old root may already have its receipt, but a busy backup
        # prevented retirement after the publication proof was removed.
        _discard_carried_source(directory)
        return
    if classify_entry_no_follow(saved) != "file":
        return
    proof = json.loads(saved.read_text(encoding="utf-8"))
    try:
        identity = _handover_identity(directory)
    except FileNotFoundError:
        saved.unlink()
        return  # An interrupted handover can finish after the source is gone.
    if identity is None or proof != identity or _handover_state(directory) != _CLOSED:
        return
    atomic_write_json(_handover_receipt(directory), proof, strict_dir_sync=True)
    saved.unlink()
    try:
        _discard_carried_source(directory)
    except (OSError, ValueError, RuntimeError):
        logger.warning("Carried character journal %s still needs source cleanup", directory.name, exc_info=True)


def _remove_empty_note(note: Path) -> None:
    from utils.storage.migration import classify_entry_no_follow

    if classify_entry_no_follow(note) == "file" and note.lstat().st_size == 0:
        note.unlink()


def _finish_witness_cleanup(retiring: Path, token: str) -> None:
    """Only the matching witness and an empty directory can be removed here."""
    from utils.storage.migration import classify_entry_no_follow

    try:
        retiring.lstat()
    except FileNotFoundError:
        return
    if classify_entry_no_follow(retiring) != "dir":
        raise ValueError("invalid character handover cleanup directory")
    witness = retiring / _HANDOVER_WITNESS
    try:
        witness.lstat()
    except FileNotFoundError:
        pass  # A previous attempt already removed the witness.
    else:
        if _read_handover_witness(witness) != token:
            raise ValueError("character handover identity changed")
        witness.unlink()
    retiring.rmdir()


def _discard_carried_source(directory: Path) -> None:
    """Retry only the exact source whose publication was confirmed."""
    from utils.storage.migration import classify_entry_no_follow, remove_runtime_entry

    receipt = _handover_receipt(directory)
    if classify_entry_no_follow(receipt) != "file":
        return
    proof = json.loads(receipt.read_text(encoding="utf-8"))
    if not isinstance(proof, dict) or proof.get("journal") != directory.name:
        return
    token = proof.get("witness")
    retiring = None
    if proof.get("inode") == 0:
        if not isinstance(token, str) or not _HANDOVER_TOKEN.fullmatch(token):
            return
        retiring = directory.with_name(".retiring-" + token)
    try:
        directory.lstat()
    except FileNotFoundError:
        pass
    else:
        # A settled, torn or absent journal alone is not proof of publication.
        # Never apply a stale receipt to a replacement or a pending journal.
        if (
            classify_entry_no_follow(directory) != "dir"
            or proof != _handover_identity(directory)
            or _handover_state(directory) != _CLOSED
        ):
            return
        if retiring is None:
            remove_runtime_entry(directory)
        else:
            try:
                retiring.lstat()
            except FileNotFoundError:
                pass
            else:
                return
            # A locked child must not strand the rest without its witness.
            for child in directory.iterdir():
                if child.name != _HANDOVER_WITNESS:
                    remove_runtime_entry(child)
            # Transfer the identity to the directory name before unlinking
            # the witness. A failed rmdir must never target a new journal.
            directory.rename(retiring)
            _flush_directory(directory.parent)
    if retiring is not None:
        _finish_witness_cleanup(retiring, token)
    for note in (_deferred_note(directory), _external_stop_note(directory)):
        _remove_empty_note(note)
    _flush_directory(directory.parent)
    receipt.unlink()


def _retry_carried_cleanup(source: Path) -> None:
    """Finish interrupted retirement even if the new journal was already recovered."""
    from utils.storage.migration import StorageMigrationError, classify_entry_no_follow

    if classify_entry_no_follow(source) != "dir":
        return
    for entry in sorted(source.iterdir()):
        if JOURNALED_DIR_TAG not in entry.name:
            continue
        try:
            if entry.name.endswith(_HANDOVER_RECEIPT_SUFFIX):
                # A remaining journal is handled with its target proof below.
                directory = source / entry.name.removesuffix(_HANDOVER_RECEIPT_SUFFIX)
                try:
                    directory.lstat()
                except FileNotFoundError:
                    _discard_carried_source(directory)
                continue
            # Older builds could leave empty external notes without a journal.
            for suffix in (_DEFERRED_NOTE_SUFFIX, "." + _INCOMPLETE_NOTE):
                if entry.name.endswith(suffix):
                    try:
                        (source / entry.name.removesuffix(suffix)).lstat()
                    except FileNotFoundError:
                        _remove_empty_note(entry)
                    break
        except (OSError, ValueError, StorageMigrationError):
            logger.warning("Character handover cleanup still pending for %s", entry.name, exc_info=True)


def _publish_staged_journals(source: Path, target: Path) -> int:
    """Give staged copies whose hand-over was cut short their journal name.

    A copy is staged under a name no launch scans and gets its marker last,
    so one that has a marker is whole. Its source is closed only after that,
    and the copy gets its name only after the source is closed. So a staged
    copy with a marker whose source is closed, or gone, is the only thing
    left to publish: the launcher died, or the rename failed, between the
    two steps.

    A source that reads as closed is closed once more first. The call that
    wrote it may have failed, or died, before the write reached the disk, and
    reading the marker back cannot tell; published on that, a power loss could
    bring the old journal back as pending next to its copy. The marker of the
    copy is flushed once more for the same reason: seeing it is not knowing
    that it is on disk, and after the copy has its name nothing flushes it.
    """
    published = 0
    try:
        staged = sorted(
            entry for entry in target.iterdir()
            if _CARRYING_DIR_PREFIX in entry.name and entry.is_dir() and not entry.is_symlink()
        )
    except OSError:
        return published
    for staging in staged:
        name = staging.name.replace(_CARRYING_DIR_PREFIX, JOURNALED_DIR_TAG, 1)
        destination = target / name
        if (
            # Still pending in the old root (copied afresh below), or unreadable there.
            _handover_state(source / name) != _CLOSED
            or os.path.lexists(destination)
            or not os.path.lexists(staging / JOURNAL_FILENAME)
        ):
            continue
        try:
            try:
                # Written and flushed again; a failure keeps the copy staged.
                _close_journal_in_place(source / name)
            except FileNotFoundError:
                # Gone with the old root. Only that: a marker that cannot be
                # looked up may still be there, and pending.
                pass
            # The marker of the copy can be visible without being on disk (the
            # flush after it went in may have failed); flushed again as well.
            _flush_tree(staging / JOURNAL_FILENAME)
            # Launches may have gone by since the copy was made, so it is
            # recovered the careful way: nothing found at a target is deleted.
            _deferred_note(destination).touch()
            _flush_directory(target)
            os.replace(staging, destination)
            _flush_directory(target)
            published += 1
            _confirm_handover(source / name, destination)
            logger.warning("character operation journal %s: interrupted hand-over to the new storage root finished", destination)
        except Exception:  # noqa: BLE001 - one journal must not stop the others
            logger.error("staged character operation journal %s could not be published", staging, exc_info=True)
    return published


def _rescue_manifest(root: Path) -> dict[str, tuple[str, str]]:
    """Preserve links as links in manual backups. Never traverse a junction."""
    from utils.storage.migration import classify_entry_no_follow, snapshot_runtime_entry

    entries = {}
    pending = [root]
    while pending:
        path = pending.pop()
        name = path.relative_to(root).as_posix()  # Keep exact spelling on Windows.
        info = path.lstat()
        if path != root and stat.S_ISLNK(info.st_mode):
            is_directory = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_DIRECTORY
            entries[name] = ("dir-link" if is_directory else "link", os.readlink(path))
            continue
        kind = classify_entry_no_follow(path)
        if kind == "dir":
            entries[name] = ("dir", "")
            pending.extend(path.iterdir())
        elif kind == "file" and path != root:
            snapshot = snapshot_runtime_entry(path)
            if snapshot["kind"] != "file":
                raise ValueError("rescue file disappeared")
            entries[name] = ("file", str(snapshot["manifest_digest"]))
        else:
            raise ValueError("rescue copy has a missing or unsupported entry")
    return entries


def _remove_rescue_entry(root: Path, path: Path, copy: Path, kind: str) -> None:
    def remove() -> None:
        if kind == "dir":
            path.rmdir()
        else:
            # An earlier unlink or a permission retry may have blocked
            # while either copy changed.
            if not _same_snapshot_contents(path, copy):
                raise ValueError("rescue copy changed during cleanup")
            path.unlink()

    try:
        remove()
    except PermissionError as exc:
        if path == root:
            raise  # Never change the permissions of the shared backup root.
        if os.name == "nt":
            from utils.storage.migration import classify_entry_no_follow

            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if kind != "file" or mode & stat.S_IWRITE or info.st_nlink != 1 or classify_entry_no_follow(path) != "file":
                raise
            path.chmod(mode | stat.S_IWRITE)
            try:
                remove()
            finally:
                if os.path.lexists(path) and os.path.samestat(info, path.lstat()):
                    path.chmod(mode)
            return

        retry_with_directory_write_access(path.parent, remove, exc)


def _remove_copied_rescue(source: Path, destination: Path) -> bool:
    """Retire only entries verified against a durable copy, including after a restart."""
    if source.samefile(destination):
        return False
    entries = _rescue_manifest(source)
    copied = _rescue_manifest(destination)
    if not entries.items() <= copied.items():
        return False
    # A readable target left by a previous process may never have been synced.
    _flush_tree(destination, up_to=destination.parent.parent)
    for name, (kind, _) in reversed(entries.items()):
        _remove_rescue_entry(source, source / name, destination / name, kind)
    _flush_directory(source.parent)
    return True


def _reservation_identity(name: str, info: os.stat_result) -> dict:
    return {"name": name, "device": info.st_dev, "inode": info.st_ino, "ctime_ns": info.st_ctime_ns}


def _publish_rescue(source: Path, destination: Path) -> None:
    """Record the temporary mkdir used on POSIX without atomic no-replace rename."""
    from utils.storage.migration import move_entry_without_overwrite

    marker = destination.with_name(_RESCUE_RESERVATION + destination.name)
    recorded = False

    def reserved(info: os.stat_result) -> None:
        nonlocal recorded
        if not info.st_ino:
            return
        if os.path.lexists(marker):
            raise FileExistsError(marker)
        atomic_write_json(marker, _reservation_identity(destination.name, info), strict_dir_sync=True)
        recorded = True

    move_entry_without_overwrite(source, destination, reserved=reserved)
    if recorded:
        _flush_directory(destination.parent)
        marker.unlink()


def _recover_rescue_reservations(root: Path) -> None:
    from utils.storage.migration import classify_entry_no_follow

    if classify_entry_no_follow(root) != "dir":
        return
    for marker in root.iterdir():
        if not marker.name.startswith(_RESCUE_RESERVATION) or classify_entry_no_follow(marker) != "file":
            continue
        name = marker.name.removeprefix(_RESCUE_RESERVATION)
        if not _is_rescue_name(name):
            continue
        destination = root / name
        try:
            proof = json.loads(marker.read_text(encoding="utf-8"))
            if (
                not isinstance(proof, dict) or proof.get("name") != name or not proof.get("inode")
                or set(proof) != {"name", "device", "inode", "ctime_ns"}
            ):
                continue
            try:
                info = destination.lstat()
            except FileNotFoundError:
                pass
            else:
                if proof == _reservation_identity(name, info):
                    if classify_entry_no_follow(destination) != "dir":
                        continue
                    if not any(destination.iterdir()):
                        destination.rmdir()
                        _flush_directory(root)
            marker.unlink()
        except (OSError, ValueError):
            logger.warning("Character rescue reservation cleanup deferred", exc_info=True)


def _carry_rescue_directory(source: Path, destination: Path) -> None:
    """Move a non-replayable backup, resuming interrupted cross-volume cleanup."""
    from utils.storage.migration import classify_entry_no_follow

    destination.parent.mkdir(parents=True, exist_ok=True)
    if classify_entry_no_follow(source.parent) != "dir" or classify_entry_no_follow(destination.parent) != "dir":
        raise ValueError("invalid rescue copy directory")
    try:
        destination.lstat()
    except FileNotFoundError:
        if source.lstat().st_dev == destination.parent.lstat().st_dev:
            try:
                _publish_rescue(source, destination)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
            else:
                _flush_directory(destination.parent)
                _flush_directory(source.parent)
                return
        # Never let an incomplete cross-volume copy occupy the final name.
        manifest = _rescue_manifest(source)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=_RESCUE_STAGING_PREFIX) as scratch:
            staged = Path(scratch) / "copy"
            # On POSIX copytree creates links before it applies read-only
            # directory modes. Only Windows needs the saved directory flag
            # to recreate a dangling link without opening its referent.
            links = set()
            if os.name == "nt":
                links = {source / name for name, (kind, _) in manifest.items() if kind in ("link", "dir-link")}

            def skip_links(folder, names):
                return [name for name in names if Path(folder) / name in links]

            shutil.copytree(source, staged, symlinks=True, ignore=skip_links if links else None)
            for link in links:
                relative = link.relative_to(source)
                kind, referent = manifest[relative.as_posix()]
                (staged / relative).symlink_to(referent, target_is_directory=kind == "dir-link")
            if _rescue_manifest(staged) != manifest:
                raise ValueError("incomplete rescue copy")
            _flush_tree(staged, up_to=destination.parent.parent)
            _publish_rescue(staged, destination)
    else:
        if (
            classify_entry_no_follow(destination) != "dir"
            or destination.name not in os.listdir(destination.parent)
        ):
            return

    if not _remove_copied_rescue(source, destination):
        if (
            classify_entry_no_follow(destination) == "dir" and not source.samefile(destination)
            and not any(destination.iterdir()) and any(source.iterdir())
        ):
            print(
                f"[Launcher] Keep the source backup {source}. Check the empty destination {destination}. "
                "Only if you confirm it is empty, move it aside and restart the app."
            )
            return
        logger.warning("Keeping an unverified character rescue copy")


def _is_rescue_name(name: str) -> bool:
    return (
        JOURNALED_DIR_TAG not in name and _CARRYING_DIR_PREFIX not in name
        and not name.startswith((*_RESCUE_STAGING_PREFIXES, _RESCUE_RESERVATION))
        and (name.startswith((SET_ASIDE_DIR_PREFIX, "neko-rename-character-", "neko-delete-character-"))
             or _RETIRED_DIR_PREFIX in name)
    )


def _is_rescue_directory(path: Path) -> bool:
    from utils.storage.migration import classify_entry_no_follow

    return _is_rescue_name(path.name) and classify_entry_no_follow(path) == "dir"


def _clean_rescue_staging(*roots: Path) -> None:
    """A hard exit skips TemporaryDirectory cleanup. Never trust a prefix alone."""
    from utils.storage.migration import classify_entry_no_follow

    entries = [
        entry for root in roots
        if classify_entry_no_follow(root) == "dir" for entry in root.iterdir()
    ]
    for scratch in entries:
        if not scratch.name.startswith(_RESCUE_STAGING_PREFIXES) or classify_entry_no_follow(scratch) != "dir":
            continue
        try:
            copy = scratch / "copy"
            children = list(scratch.iterdir())
            if children:
                if children != [copy] or classify_entry_no_follow(copy) != "dir":
                    continue
                if not any(copy.iterdir()):
                    copy.rmdir()
                elif not any(_remove_copied_rescue(copy, other) for other in entries if _is_rescue_directory(other)):
                    continue
            scratch.rmdir()
        except (OSError, ValueError, RuntimeError):
            logger.warning("Character rescue staging cleanup deferred", exc_info=True)


def carry_pending_character_operations(
    source_root, target_root, *, story_package_fingerprints: dict[str, str] | None = None,
) -> int:
    """Move journals that are still pending from a migrated-away data root to the new one.

    A storage migration does not copy the scratch directory. A journal whose
    recovery could not finish before the migration would stay in the old root,
    where no later launch looks, while the new root holds the same half-done
    state. Journal targets are relative to the data root, so the journal
    describes the new root just as well. Never raises; returns how many
    journals became pending in the new root.

    Per journal: copy it under a staging name and flush it (its marker last),
    close the marker in the old root (durably, its backups untouched), give
    the copy its name, and only then remove the old directory. A journal is
    therefore never pending in both roots, which is what would let its old
    backups be put back twice; whatever step fails, a complete set of backups
    remains under one of the two; and a hand-over cut short after the old
    marker was closed is finished by the next call.
    """
    carried = 0
    try:
        source = Path(source_root) / BACKUP_ROOT_DIRNAME
        target = Path(target_root) / BACKUP_ROOT_DIRNAME
        if os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(target)):
            return carried
        _retry_carried_cleanup(source)
        carried += _publish_staged_journals(source, target)
        try:
            directories = sorted(
                entry for entry in source.iterdir()
                if JOURNALED_DIR_TAG in entry.name and entry.is_dir() and not entry.is_symlink()
            )
        except OSError:
            _recover_rescue_reservations(target)
            _clean_rescue_staging(target)
            return carried
        for directory in directories:
            destination = target / directory.name
            try:
                state = _handover_state(directory)
                if state == _CLOSED:
                    _confirm_handover(directory, destination)
                if state != _PENDING:
                    continue
                if os.path.lexists(destination):
                    raise FileExistsError(os.fspath(destination))
                staging = target / directory.name.replace(JOURNALED_DIR_TAG, _CARRYING_DIR_PREFIX, 1)
                # An earlier copy that was cut short: its source is still pending.
                _remove_path(staging)
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(directory, staging, symlinks=True, ignore=_skip_marker_of(directory))
                if _external_stop_note(directory).is_file():
                    # Carry the stop with the copy, even across a crash
                    # between closing the old journal and publishing it.
                    (staging / _INCOMPLETE_NOTE).touch()
                if os.path.lexists(_deferred_note(directory)):
                    # Before the copy can become visible: a journal that could
                    # not record a launch must never be scanned without its note.
                    _deferred_note(destination).touch()
                _flush_tree(staging, up_to=Path(target_root))
                _stage_marker(directory, staging, story_package_fingerprints)
                # Closed before the copy becomes visible: published while still
                # pending in the old root, the journal could be recovered here
                # and then carried over again. A failure leaves the old root
                # whole and pending, and the staged copy is made afresh.
                _close_journal_in_place(directory)
                if _handover_state(directory) != _CLOSED:
                    raise OSError(f"the journal in {directory} could not be closed")
                os.replace(staging, destination)
                _flush_directory(target)
                carried += 1
                # Only now: until the copy had its name these were the backups.
                _confirm_handover(directory, destination)
                logger.warning("character operation journal %s moved with the storage migration to %s", directory, destination)
            except Exception:  # noqa: BLE001 - one journal must not stop the others
                logger.error("character operation journal %s could not follow the storage migration", directory, exc_info=True)
        # Manual rescue copies, including pre-journal rename/delete backups,
        # follow the migration without ever becoming replayable journals.
        _recover_rescue_reservations(source)
        _recover_rescue_reservations(target)
        for kept in sorted(entry for entry in source.iterdir() if _is_rescue_directory(entry)):
            try:
                _carry_rescue_directory(kept, target / kept.name)
            except Exception:  # noqa: BLE001 - best effort, the directory stays where it is
                logger.error("set-aside directory %s could not follow the storage migration", kept, exc_info=True)
        _clean_rescue_staging(source, target)
    except Exception:  # noqa: BLE001 - never fails the launch
        logger.error("carrying character operation journals failed", exc_info=True)
    return carried


__all__ = [
    "BACKUP_ROOT_DIRNAME",
    "CharacterOperationJournal",
    "JOURNALED_DIR_TAG",
    "JOURNAL_FILENAME",
    "JOURNAL_SCHEMA",
    "MAX_RECOVERY_ATTEMPTS",
    "OPERATION_DELETE",
    "OPERATION_RENAME",
    "SET_ASIDE_DIR_PREFIX",
    "carry_pending_character_operations",
    "defer_pending_character_operations",
    "flush_tree",
    "migrate_renamed_card_file",
    "recover_pending_character_operations",
    "restore_character_path",
]
