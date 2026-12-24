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

from __future__ import annotations

import ctypes
import errno
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection

from utils.file_utils import PublishedFileSyncError, _fsync_directory, atomic_write_json, read_json
from utils.logger_config import get_module_logger
from . import CHARACTER_BACKUP_DIRNAME
from .file_metadata import windows_change_time_ns as _windows_change_time_ns
from .file_metadata import windows_file_id as _windows_file_id
from .policy import (
    POLICY_SELECTION_SOURCE_RECOVERED,
    is_runtime_root_available,
    normalize_runtime_root,
    paths_equal,
    get_storage_policy_path,
    load_storage_policy,
    resolve_anchor_root,
    save_storage_policy,
    validate_selected_root,
)
from .path_rewrite import WORKSHOP_CONFIG_PATH_FIELDS, rebase_runtime_bound_workshop_config_paths

logger = get_module_logger(__name__)

STORAGE_MIGRATION_VERSION = 2

STORAGE_MIGRATION_STATUS_PENDING = "pending"
STORAGE_MIGRATION_STATUS_PREFLIGHT = "preflight"
STORAGE_MIGRATION_STATUS_COPYING = "copying"
STORAGE_MIGRATION_STATUS_VERIFYING = "verifying"
STORAGE_MIGRATION_STATUS_COMMITTING = "committing"
STORAGE_MIGRATION_STATUS_RETAINING_SOURCE = "retaining_source"
STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED = "rollback_required"
STORAGE_MIGRATION_STATUS_FAILED = "failed"
STORAGE_MIGRATION_STATUS_COMPLETED = "completed"

ACTIVE_STORAGE_MIGRATION_STATUSES = frozenset(
    {
        STORAGE_MIGRATION_STATUS_PENDING,
        STORAGE_MIGRATION_STATUS_PREFLIGHT,
        STORAGE_MIGRATION_STATUS_COPYING,
        STORAGE_MIGRATION_STATUS_VERIFYING,
        STORAGE_MIGRATION_STATUS_COMMITTING,
        STORAGE_MIGRATION_STATUS_RETAINING_SOURCE,
        STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
    }
)
_TARGET_ACCEPTANCE_ERRORS = frozenset({"migration_source_missing", "migration_publish_conflict"})

_PLUGIN_EXEC_ENTRY = ".neko-plugin-installations/plugins"
_PLUGIN_HOST_STATE_ENTRY = "plugin_host_state.json"
_PLUGIN_STATE_ENTRIES = (_PLUGIN_HOST_STATE_ENTRY, "plugins.lock.json")
_PLUGIN_INSTALLATION_ENTRIES = (_PLUGIN_EXEC_ENTRY, *_PLUGIN_STATE_ENTRIES)
_MODEL_WORKSHOP_ENTRIES = ("model_workshop", "live2d", "vrm", "mmd")
_PLUGIN_SCOPED_LOCK_NAME = re.compile(
    r"(?:plugin_host_state\.[0-9a-f]{16}\.json|plugins\.[0-9a-f]{16}\.lock\.json)"
)
_PLUGIN_AUTOSTART_ENTRIES = (
    "config/plugin_runtime_overrides.json",
    "config/plugin_autostart_pending.json",
)
_PLUGIN_SECURITY_ENTRIES = (
    "config/plugin_permissions.json",
    "config/plugin_consents.json",
    "config/plugin_consents.imported.json",
    "config/plugin_permission_switch.json",
)

MIGRATED_RUNTIME_ENTRY_NAMES = (
    "config",
    "memory",
    # Sync originals, sealed batches, pending deletions and fixed consent are
    # durable user data, not a regenerable cache. Migration runs while servers
    # are stopped and verifies the complete SQLite files before publishing.
    # The external writer witness stays at anchor_root/state; moving it with
    # this directory would wrongly give a retained/copied root new authority.
    "chat_sync",
    # Unified knowledge: packs, retained originals, versions and durable jobs.
    # Its derived database moves while every server is stopped, as memory does.
    "knowledge",
    # NekoPower: what it keeps as plain files, each on its own (the ledger of
    # commissions with its write-ahead log, the permission settings, what
    # was learned about plugins and models, the model each role is sent to,
    # disk cleanup settings, the browser settings). Not the directory as a whole: below it are the
    # task agents' working directories (virtual environments,
    # ``node_modules``: full of links)
    # and the profile of the browser the browser tools start (lock links on
    # macOS and Linux), and one link fails a whole migration. Those two stay
    # in the old root; see ``DELIBERATELY_UNMIGRATED`` in
    # ``tests/unit/test_storage_runtime_entry_contract.py``. A commission
    # that was taken up before the move goes on in the session it had there:
    # the ledger records where that is (``Commission.session_dir``). The ledger's
    # write-ahead log is no entry of its own right: see ``_COMPANION_ENTRIES``.
    "nekopower/ledger.db",
    "nekopower/ledger.db-wal",
    "nekopower/permissions.json",
    "nekopower/plugin_short_descriptions.json",
    "nekopower/model_capabilities.json",
    "nekopower/role_models.json",
    "nekopower/usage_limit.json",
    "nekopower/work_limit.json",
    "nekopower/runtimes.json",
    "nekopower/landing.json",
    "nekopower/storage.json",
    "nekopower/browser.json",
    "nekopower/colony_layout.json",
    # What task agents keep for later commissions: rules, indexes, entries,
    # reviews, archived projects. Plain text the host alone writes, kept in
    # a directory of its own, apart from the session directories, so that it
    # can move as a whole (``nekopower.host.paths.SpacePaths``).
    "nekopower/task_agent_space",
    # Not ``plugin_dev`` (``utils.config_manager.get_plugin_dev_directory``), where
    # familiars write plugins: like the task agents' directories its sources
    # may hold links (virtual environments, ``node_modules``), and the
    # workbench records them by absolute path, so a moved copy would not be
    # the one registered. It stays in the old root; see
    # ``DELIBERATELY_UNMIGRATED`` in
    # ``tests/unit/test_storage_runtime_entry_contract.py``.
    "plugins",
    # What plugins publish for other plugins to read, one directory per
    # publishing plugin (``PluginBase.shared_path``). User data like the
    # plugins' own state, and moved the same way.
    "plugin_shared",
    # Installed code and its source records live outside the plugin state tree.
    *_PLUGIN_INSTALLATION_ENTRIES,
    # Screenshots saved by the web UI (utils/screenshot_store.py). They live
    # beside the Live2D tree, so a storage move carries them into the new root
    # where the seven-day cleanup watches them; any retained copy in the old
    # root is deleted wholesale by the storage page cleanup flow.
    "Pictures",
    "live2d",
    "vrm",
    "mmd",
    # Logical installation records must move with the model resources, while
    # all servers are stopped. The writer lock cannot be copied while owned.
    "model_workshop",
    "workshop",
    "theater",
    "character_cards",
    "card_faces",
    "jukebox",
    "avatar_tools",
    "user_stickers",
    "chat_avatars",
    "pngtuber",
    "emote_templates",
    "watch_together",
    # Theme Studio: the palette, the user's theme library, uploaded chat
    # backgrounds and the time-of-day schedule. User data, moved as a whole.
    "theme_studio",
    # Downloaded models (RapidOCR runtimes, memory embedding models): moved
    # so they keep working at the new root without downloading them again.
    "runtimes",
    "embedding_models",
    # Self-settings audit and rollback ledger (WAL-mode SQLite). Its write-ahead
    # log is paired via ``_COMPANION_ENTRIES`` so a log is never copied onto a
    # target's own ledger or left behind while its database moves.
    "self_settings_ledger.db",
    "self_settings_ledger.db-wal",
    # Mini-game scores. ``state`` itself never moves: at the anchor root it
    # holds the storage policy and this checkpoint. An entry below a top-level
    # directory is written with forward slashes and handled as one unit; the
    # directories above it are created as needed and must be real directories.
    "state/game_scores",
    "companion/hobbies",
)

# What v1 builds migrated. A v1 checkpoint is judged against these only:
# entries added since were never copied by it, so their retained copy may be
# the only one and must not be reported as something to delete by hand.
V1_MIGRATED_RUNTIME_ENTRY_NAMES = (
    "config",
    "memory",
    "plugins",
    "live2d",
    "vrm",
    "mmd",
    "workshop",
    "theater",
    "character_cards",
    "card_faces",
    "jukebox",
    "avatar_tools",
)

# Entries that are part of another one and go where that one goes, never
# decided on their own. A SQLite database's write-ahead log holds its latest
# commits and is replayed into whatever database file stands next to it:
# beside a database from the other root it would corrupt that database. So
# the log is copied only together with its database; where the target keeps
# its own database, its own log (or none) stays with it.
_COMPANION_ENTRIES = {
    "nekopower/ledger.db-wal": "nekopower/ledger.db",
    "self_settings_ledger.db-wal": "self_settings_ledger.db",
}

# Completed migrations may already have different plugin approvals and code
# at the target. Only move installed code as part of a full storage migration.
# The same goes for an entry and its companion: the catch-up publishes entry
# by entry, and stopped between the two it has nothing that finishes the
# pair or takes it back, so the half that arrived would be taken for the new
# root's own. A full migration moves both in one transaction. (A v1
# migration was made by a build from before there was any such pair; one
# found in its old root all the same stays there and is named by cleanup.)
_V1_CATCH_UP_ENTRIES = tuple(
    name for name in MIGRATED_RUNTIME_ENTRY_NAMES
    if name not in V1_MIGRATED_RUNTIME_ENTRY_NAMES
    and name not in _PLUGIN_INSTALLATION_ENTRIES
    # v1 already moved model directories; an independent catch-up could attach
    # the retained root's records to another root's models.
    and name != "model_workshop"
    and name not in _COMPANION_ENTRIES
    and name not in _COMPANION_ENTRIES.values()
)


def _is_migrated_runtime_entry(name: str) -> bool:
    return name in MIGRATED_RUNTIME_ENTRY_NAMES or _PLUGIN_SCOPED_LOCK_NAME.fullmatch(name) is not None


# A rollback build must understand what a newer writer may already have
# published, without taking ownership of new copies or retained-root cleanup.
_RECOVERY_ONLY_RUNTIME_ENTRY_NAMES = ("companion/hobbies",)


def _recovery_entries() -> tuple[str, ...]:
    """Fixed names recognized while recovering, including older catch-up leftovers."""
    return tuple(dict.fromkeys((*MIGRATED_RUNTIME_ENTRY_NAMES, *_RECOVERY_ONLY_RUNTIME_ENTRY_NAMES)))


def _is_recoverable_runtime_entry(name: str) -> bool:
    return _is_migrated_runtime_entry(name) or name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES


def _is_host_state_entry(name: str) -> bool:
    return name == _PLUGIN_HOST_STATE_ENTRY or (
        name.startswith("plugin_host_state.")
        and _PLUGIN_SCOPED_LOCK_NAME.fullmatch(name) is not None
    )


def migrated_runtime_entry_names(root: Path) -> tuple[str, ...]:
    """List fixed migration entries and the root's execution-scoped host-state and lock records."""
    try:
        with os.scandir(root) as entries:
            scoped_records = sorted(
                entry.name for entry in entries if _PLUGIN_SCOPED_LOCK_NAME.fullmatch(entry.name)
            )
    except (FileNotFoundError, NotADirectoryError):
        scoped_records = []
    return (*MIGRATED_RUNTIME_ENTRY_NAMES, *scoped_records)

# Top-level runtime entries the app recreates by itself. They are not
# migrated (logs follow the new root from the first start), and cleaning a
# non-anchor retained root removes them so the old root can go entirely.
REGENERABLE_RUNTIME_ENTRY_NAMES = (
    "logs",
    "plugin-runtime",
    # Fixed reaction clips are rebuilt on demand. Never remove the shared cache directory.
    "ambient_voice_cache",
    # One-time archive of legacy plugin control-plane JSON files moved aside
    # after importing into plugin_host_state.json.
    ".migrated-v1-archive",
    # Scratch space of config_manager's own data migration.
    ".mig-staging",
    # SQLite WAL shared-memory index for self_settings_ledger.db; recreated on open.
    "self_settings_ledger.db-shm",
)

_WINDOWS_IO_REPARSE_TAG_NAME_SURROGATE = 0x20000000
# Every migrated file is staged under ``<target>/<this>/<txid>/stage/`` before
# it is published, so both segments add to each staged path. Windows without
# long-path support fails at 260 characters, and a deep model or avatar-tool
# file that fits at its final location must still fit while staged: keep the
# prefix short (see ``_TRANSACTION_ID_PATH_CHARS``).
_MIGRATION_TRANSACTION_DIR = ".smtx"
_TRANSACTION_ID_PATH_CHARS = 12


class StorageMigrationError(RuntimeError):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = str(error_code or "storage_migration_failed").strip() or "storage_migration_failed"
        self.message = str(message or "Storage migration failed.").strip() or "Storage migration failed."


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalize_optional_path(value: Path | str | None) -> str:
    raw_value = str(value or "").strip()
    if not raw_value:
        return ""
    return str(normalize_runtime_root(raw_value))


def _normalize_selection_source(value: str) -> str:
    return str(value or "user_selected").strip() or "user_selected"


def _path_contains(parent: Path, child: Path) -> bool:
    try:
        child.relative_to(parent)
        return not paths_equal(parent, child)
    except ValueError:
        return False


CLEANUP_PRIVATE_PREFIX = ".neko-cleanup-"

# Stands for "/" in a private cleanup name, which always sits directly in the
# retained root; no migrated entry name contains it.
_PRIVATE_NAME_SEPARATOR = "+"


def private_cleanup_name(entry_name: str, suffix: str) -> str:
    """The private name a retained-root cleanup moves ``entry_name`` to."""
    return f"{CLEANUP_PRIVATE_PREFIX}{entry_name.replace('/', _PRIVATE_NAME_SEPARATOR)}-{suffix}"


def private_cleanup_entry_name(name: str) -> str | None:
    """The migrated entry a cleanup's private name belongs to; ``None`` otherwise.

    Retained-root cleanup renames an entry to ``.neko-cleanup-<entry>-<12 hex>``
    directly in the retained root (``/`` in a nested entry's name written as
    ``+``) before checking and deleting it, so a cleanup that stopped midway
    can leave one behind under that name.
    """
    if not name.startswith(CLEANUP_PRIVATE_PREFIX):
        return None
    entry_name, separator, suffix = name[len(CLEANUP_PRIVATE_PREFIX):].rpartition("-")
    if not separator or len(suffix) != 12 or any(char not in "0123456789abcdef" for char in suffix):
        return None
    entry_name = entry_name.replace(_PRIVATE_NAME_SEPARATOR, "/")
    return entry_name if _is_migrated_runtime_entry(entry_name) else None


def _entry_parents(root: Path, entry_name: str) -> list[Path]:
    """The directories between ``root`` and a (possibly nested) entry."""
    parts = entry_name.split("/")[:-1]
    return [root.joinpath(*parts[: index + 1]) for index in range(len(parts))]


def entry_parents_are_real_directories(root: Path, entry_name: str) -> bool:
    """Whether every directory above the entry is a real one, not a link.

    A link or junction there would take reads, writes and deletes of the
    entry into some other directory.
    """
    return all(classify_entry_no_follow(parent) == "dir" for parent in _entry_parents(root, entry_name))


def _has_linked_parent(root: Path, entry_name: str) -> bool:
    """Whether a directory above the entry exists but is not a real one.

    Parents not created yet (a fresh target) are fine here.
    """
    return any(
        os.path.lexists(parent) and classify_entry_no_follow(parent) != "dir"
        for parent in _entry_parents(root, entry_name)
    )


def ensure_entry_parents(root: Path, entry_name: str) -> None:
    """Create the directories above a nested entry; refuse a link among them."""
    for parent in _entry_parents(root, entry_name):
        if not os.path.lexists(parent):
            with suppress(FileExistsError):
                parent.mkdir()
        if classify_entry_no_follow(parent) != "dir":
            raise StorageMigrationError(
                "entry_parent_not_directory",
                f"迁移条目的上级不是普通目录（可能是链接或 junction），已停止: {parent}",
            )


def has_retained_character_backups(root: Path) -> bool:
    """A committed migration can still be waiting for the launcher's journal handover."""
    backup = root / CHARACTER_BACKUP_DIRNAME
    if _path_is_absent(backup):
        return False
    try:
        if classify_entry_no_follow(backup) != "dir":
            return True
        with os.scandir(backup) as entries:
            return next(entries, None) is not None
    except OSError:
        # An unreadable journal or a manual rescue copy may be the only copy.
        return True


def _character_backup_source_identity(root: Path, *, prepare: bool = False) -> dict[str, Any]:
    try:
        info = root.lstat()
    except OSError:
        return {}
    if not stat.S_ISDIR(info.st_mode) or _stat_is_reparse(info):
        return {}
    if info.st_ino:
        return {"dev": info.st_dev, "ino": info.st_ino}
    if not prepare:
        return {}

    # On filesystems without directory numbers, leave an exclusive, random
    # directory outside .rollback_tmp so the witness itself never counts as a backup.
    token = uuid.uuid4().hex
    witness = root / f".neko-character-source-{token}"
    witness.mkdir(mode=0o700)
    try:
        _fsync_directory(root)
    except OSError:
        with suppress(OSError):
            witness.rmdir()
        raise
    return {"witness": token}


def _character_backup_witness(checkpoint: dict[str, Any], root: Path) -> Path | None:
    identity = checkpoint.get("character_backup_source_identity")
    token = identity.get("witness") if isinstance(identity, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return None
    return root / f".neko-character-source-{token}"


def _retire_character_backup_witness(checkpoint: dict[str, Any], root: Path) -> bool:
    witness = _character_backup_witness(checkpoint, root)
    if witness is not None:
        with suppress(OSError):
            if character_backup_source_matches(checkpoint, root):
                witness.rmdir()  # Never remove contents added by another writer.
                return True
    return False


def character_backup_source_matches(checkpoint: dict[str, Any], source_root: Path | str) -> bool:
    """An unmounted volume can leave an ordinary empty directory at the old path."""
    if "character_backup_source_identity" not in checkpoint:
        return True  # Legacy records and already verified transfers.
    expected = checkpoint["character_backup_source_identity"]
    if isinstance(expected, dict) and "witness" in expected:
        root = Path(source_root)
        witness = _character_backup_witness(checkpoint, root)
        try:
            return (
                witness is not None
                and classify_entry_no_follow(root) == "dir"
                and classify_entry_no_follow(witness) == "dir"
            )
        except OSError:
            return False
    return bool(expected) and expected == _character_backup_source_identity(Path(source_root))


def _probe_character_backups(root: Path) -> bool | None:
    """An absent backup directory proves nothing if its volume disappeared."""
    try:
        before = root.lstat()
        if not stat.S_ISDIR(before.st_mode) or _stat_is_reparse(before):
            return True
        if has_retained_character_backups(root):
            return True
        return not os.path.samestat(before, root.lstat())
    except FileNotFoundError:
        return None
    except OSError:
        return True


def _character_backup_handover_pending(
    checkpoint: dict[str, Any] | None, current_root: Path | str, *, config_manager=None,
) -> bool:
    """Keep the last handover source until its backups are confirmed clear."""
    if not isinstance(checkpoint, dict) or checkpoint.get("accepted_existing_target") is True:
        return False
    if str(checkpoint.get("status") or "").strip().lower() != STORAGE_MIGRATION_STATUS_COMPLETED:
        return False
    if checkpoint.get("retained_source_mode") == "cleaned":
        return False
    target = checkpoint.get("target_root")
    source = checkpoint.get("retained_source_root") or checkpoint.get("source_root")
    if not source or not target or paths_equal(source, current_root):
        return False
    recorded = checkpoint.get("character_backup_handover_pending")
    # A failed withdrawal can leave just the removal intent on disk. Until
    # the original root is reachable, it may hold a late rescue copy.
    if checkpoint.get("retained_root_removal_started_at") and not checkpoint.get("retained_root_removed_at"):
        recorded = True
    # Selecting the recommended root while the committed target is offline
    # does not discharge an outstanding handover in the shared checkpoint.
    if recorded is not True and not paths_equal(target, current_root):
        # Older checkpoints have no pending flag. Only associate another
        # target with this root if it was the one we explicitly fell back from.
        state = config_manager.load_root_state() if config_manager is not None else {}
        previous = str(state.get("last_migration_result") or "")
        prefix = "recovered:selected_root_unavailable:"
        if not previous.startswith(prefix) or not paths_equal(previous[len(prefix):], target):
            return False
    if not character_backup_source_matches(checkpoint, source):
        return recorded is not False
    pending = _probe_character_backups(Path(source))
    if pending is None or not character_backup_source_matches(checkpoint, source):
        # An offline legacy source has no receipt. Only a previously verified
        # clean source can safely be forgotten while the disk is disconnected.
        return recorded is not False
    return pending


def check_character_backup_handover(
    checkpoint: dict[str, Any] | None, current_root: Path | str, *, config_manager=None,
) -> None:
    """Keep the launcher's last source/target pair until its character backups have arrived."""
    if _character_backup_handover_pending(checkpoint, current_root, config_manager=config_manager):
        raise StorageMigrationError(
            "migration_character_backup_pending",
            "上次迁移的角色备份尚未确认移交，暂时无法再次迁移。请保留旧目录及其备份，确认原存储位置可访问后重启应用。若问题持续，请检查文件占用和权限，并寻求帮助以人工核对未识别的备份。",
        )


def _with_character_backup_status(checkpoint: dict[str, Any], source: Path, pending: bool) -> dict[str, Any]:
    updated = {**checkpoint, "character_backup_handover_pending": pending}
    # A later launch still looks for late backups. Keep the identity even
    # after confirmation, until cleanup retires the old root.
    if "character_backup_source_identity" not in updated:
        # Upgrade legacy records on the first failed handover. A temporarily
        # unavailable source must not leave a permanently unmatchable identity.
        identity = _character_backup_source_identity(source, prepare=pending)
        if identity:
            updated["character_backup_source_identity"] = identity
    return updated


def record_character_backup_handover(
    config_manager, checkpoint: dict[str, Any], *, anchor_root: Path | str | None = None,
) -> None:
    """Refresh the last known state after a launcher retry, including unjournaled rescue copies."""
    from utils.root_state_lock import root_state_transaction

    source = checkpoint.get("retained_source_root") or checkpoint.get("source_root")
    if not source or checkpoint.get("retained_source_mode") == "cleaned":
        return
    with root_state_transaction():
        current = load_storage_migration(config_manager, anchor_root=anchor_root)
        if current is None or current != checkpoint:
            return  # Never overwrite a newer migration or a concurrent cleanup.
        pending = _probe_character_backups(Path(source))
        if pending is None or not character_backup_source_matches(current, source):
            return
        updated = _with_character_backup_status(current, Path(source), pending)
        if updated != current:
            save_storage_migration(config_manager, updated, anchor_root=anchor_root, strict_dir_sync=True)


def _has_private_cleanup_leftover(root: Path) -> bool:
    try:
        return any(private_cleanup_entry_name(child.name) for child in root.iterdir())
    except OSError:
        # Not listable right now: a leftover may still hide there, and the
        # cleanup is what reports that and stays pending.
        return True


def is_companion_runtime_entry(entry_name: str) -> bool:
    """Whether ``entry_name`` is a companion file (such as a WAL) paired with an owner entry."""
    return entry_name in _COMPANION_ENTRIES


def owner_has_nonempty_companion(root: Path, entry_name: str) -> bool:
    """Whether ``entry_name`` owns a companion entry that is present and non-empty under ``root``.

    Fails closed (returns ``True``) if a companion's parent is a link/junction,
    an unrecovered private-cleanup leftover for the companion sits in ``root``,
    or the companion's state cannot be read, so retained-root cleanup never
    deletes an owner while its companion may still hold uncheckpointed data.
    """
    companions = [
        companion_entry
        for companion_entry, owner_entry in _COMPANION_ENTRIES.items()
        if owner_entry == entry_name
    ]
    if not companions:
        return False
    companion_set = set(companions)
    try:
        for child in root.iterdir():
            if private_cleanup_entry_name(child.name) in companion_set and not _is_empty_file(child):
                return True
    except OSError:
        return True
    for companion_entry in companions:
        try:
            if _has_linked_parent(root, companion_entry):
                return True
            companion_path = root / companion_entry
            if _entry_exists(companion_path) and not _is_empty_file(companion_path):
                return True
        except (StorageMigrationError, OSError):
            return True
    return False


def is_retained_root_cleanup_available(
    retained_root: Path | str | None,
    *,
    current_root: Path | str,
    anchor_root: Path | str,
    target_root: Path | str | None = None,
    require_exists: bool = True,
    allow_anchor_root: bool = False,
) -> bool:
    raw_retained_root = str(retained_root or "").strip()
    if not raw_retained_root:
        return False

    normalized_retained_root = normalize_runtime_root(raw_retained_root)
    if require_exists and not normalized_retained_root.exists():
        return False

    normalized_current_root = normalize_runtime_root(current_root)
    normalized_anchor_root = normalize_runtime_root(anchor_root)
    if paths_equal(normalized_retained_root, normalized_current_root):
        return False
    if _path_contains(normalized_retained_root, normalized_current_root):
        return False
    if paths_equal(normalized_retained_root, normalized_anchor_root):
        if not allow_anchor_root:
            return False
        # An entry a stopped cleanup left under its private name still
        # needs this cleanup to be put back, even when it was the last one.
        try:
            names = migrated_runtime_entry_names(normalized_retained_root)
        except OSError:
            return True
        return (
            any((normalized_retained_root / name).exists() for name in names)
            or _has_private_cleanup_leftover(normalized_retained_root)
            or has_retained_character_backups(normalized_retained_root)
        )
    if _path_contains(normalized_retained_root, normalized_anchor_root):
        return False

    raw_target_root = str(target_root or "").strip()
    if raw_target_root:
        normalized_target_root = normalize_runtime_root(raw_target_root)
        if paths_equal(normalized_retained_root, normalized_target_root):
            return False
        if _path_contains(normalized_retained_root, normalized_target_root):
            return False

    return True


def _persist_migration_payload(
    config_manager,
    payload: dict[str, Any],
    *,
    anchor_root: Path | str | None = None,
    status: str | None = None,
    **updates: Any,
) -> dict[str, Any]:
    next_payload = dict(payload)
    if status is not None:
        next_payload["status"] = str(status or "").strip()
    for key, value in updates.items():
        if value is not None:
            next_payload[key] = value
    next_payload["updated_at"] = _utc_now_iso()
    # The backup host treats removal of the marker as permission to rotate.
    # The pending intent must precede the rename and the receipt must precede
    # marker removal, including when the anchor lives on a different volume.
    if updates.get("retaining_hobby") or updates.get("retained_hobby_receipts"):
        return save_storage_migration(
            config_manager, next_payload, anchor_root=anchor_root, strict_dir_sync=True,
        )
    return save_storage_migration(config_manager, next_payload, anchor_root=anchor_root)


def _remove_existing_path(path: Path) -> None:
    try:
        path_stat = path.lstat()
    except FileNotFoundError:
        return
    if _stat_is_reparse(path_stat) or stat.S_ISLNK(path_stat.st_mode):
        raise StorageMigrationError(
            "target_link_unsupported",
            f"迁移目标包含链接或重解析点，拒绝覆盖: {path}",
        )
    if stat.S_ISDIR(path_stat.st_mode):
        # The project pins Python 3.11, where rmtree takes ``onerror``.
        shutil.rmtree(path, onerror=_retry_after_clearing_read_only)
        return
    if stat.S_ISREG(path_stat.st_mode):
        try:
            path.unlink()
        except PermissionError:
            _retry_after_clearing_read_only(os.unlink, str(path), None)
        return
    raise StorageMigrationError(
        "target_special_file_unsupported",
        f"迁移目标不是普通文件或目录: {path}",
    )


def _retry_after_clearing_read_only(function: Callable[..., Any], path: str, _error: Any) -> None:
    """Make a failed removal possible, then retry it once.

    A read-only file cannot be deleted on Windows, and on POSIX an entry
    cannot be removed from a directory without write access to it. Copies
    keep the source's modes, so either can turn up mid-removal; stopping
    there would leave an entry half deleted and its evidence unmatchable.
    Only removals are retried; any other failure (say, a directory that
    cannot be listed) is raised as it was.
    """
    if function not in (os.unlink, os.remove, os.rmdir):
        error = _error[1] if isinstance(_error, tuple) else _error
        if isinstance(error, BaseException):
            raise error
        raise OSError(f"cannot remove {path}")
    failed = Path(path)
    for candidate in (failed.parent, failed):
        with suppress(OSError):
            candidate_stat = candidate.lstat()
            if stat.S_ISLNK(candidate_stat.st_mode) or _stat_is_reparse(candidate_stat):
                continue
            extra = stat.S_IWUSR | stat.S_IRUSR
            if stat.S_ISDIR(candidate_stat.st_mode):
                extra |= stat.S_IXUSR
            os.chmod(candidate, stat.S_IMODE(candidate_stat.st_mode) | extra)
    function(path)


_AT_FDCWD = -100
_LINUX_RENAME_NOREPLACE = 0x1
_DARWIN_RENAME_EXCL = 0x4
# What renameat2/renamex_np report when the filesystem cannot honour the flag,
# plus EPERM, which a seccomp filter (containers, sandboxes) returns for a
# blocked renameat2. A real permission problem fails the fallback as well.
_NO_REPLACE_UNSUPPORTED_ERRNOS = frozenset(
    {errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), errno.EPERM}
)


@functools.lru_cache(maxsize=1)
def _native_no_replace_rename() -> Callable[[bytes, bytes], int] | None:
    try:
        if sys.platform.startswith("linux"):
            libc = ctypes.CDLL(None, use_errno=True)
            renameat2 = getattr(libc, "renameat2", None)
            if renameat2 is None:
                return None
            renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            renameat2.restype = ctypes.c_int
            return lambda source, target: renameat2(
                _AT_FDCWD, source, _AT_FDCWD, target, _LINUX_RENAME_NOREPLACE
            )
        if sys.platform == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            renamex_np = getattr(libc, "renamex_np", None)
            if renamex_np is None:
                return None
            renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            renamex_np.restype = ctypes.c_int
            return lambda source, target: renamex_np(source, target, _DARWIN_RENAME_EXCL)
    except (OSError, AttributeError):
        return None
    return None


def _rename_no_replace(source: Path, target: Path) -> bool:
    """Rename atomically, refusing an existing target, where the system can.

    Returns ``False`` when neither the OS nor the filesystem offers such a
    rename, and raises ``FileExistsError`` when ``target`` already exists.
    """
    rename = _native_no_replace_rename()
    if rename is None:
        return False
    if rename(os.fsencode(source), os.fsencode(target)) == 0:
        return True
    error = ctypes.get_errno()
    if error in _NO_REPLACE_UNSUPPORTED_ERRNOS:
        return False
    # OSError picks the subclass from errno: EEXIST raises FileExistsError.
    raise OSError(error, os.strerror(error), str(source), None, str(target))


def _publish_without_overwrite(
    staged: Path,
    target: Path,
    reserved: Callable[[os.stat_result], None] | None = None,
) -> None:
    """Move a staged entry into place, failing instead of replacing anything.

    Raises ``FileExistsError`` when something already occupies ``target`` --
    including an entry that appeared after the caller last checked.

    Where the name has to be reserved first, ``reserved`` gets the
    reservation's stat right after it is made, so a recovery can later tell
    that reservation from an empty entry someone else created. If it fails,
    the reservation is taken back before the error is passed on.
    """

    def _report_reservation(take_back: Callable[[Path], None]) -> None:
        if reserved is None:
            return
        try:
            reserved(target.lstat())
        except BaseException:
            with suppress(OSError):
                take_back(target)
            raise
    if os.name == "nt":
        # MoveFileEx without REPLACE_EXISTING refuses an existing target.
        os.rename(staged, target)
        return
    if stat.S_ISDIR(staged.lstat().st_mode):
        # A no-replace rename refuses even an empty directory, leaving no
        # window at all, where the kernel offers one for this filesystem.
        if _rename_no_replace(staged, target):
            return
        # rename(2) silently replaces an empty directory, so reserve the name
        # first: mkdir(2) is atomic and refuses anything already there. The
        # rename then replaces only our own empty reservation, and fails if
        # something was written into it meanwhile.
        os.mkdir(target)
        # rmdir only removes it while it is still empty.
        _report_reservation(os.rmdir)
        try:
            os.rename(staged, target)
        except OSError as exc:
            if exc.errno in {errno.EEXIST, errno.ENOTEMPTY, errno.ENOTDIR, errno.EISDIR}:
                raise FileExistsError(errno.EEXIST, "migration target already exists", str(target)) from exc
            raise
        return
    try:
        # link(2) is atomic and refuses an existing target.
        os.link(staged, target)
    except FileExistsError:
        raise
    except OSError:
        # Filesystems without hard links (FAT, exFAT): a rename that refuses
        # an existing target, where the kernel offers one for this
        # filesystem (Linux renameat2, macOS renamex_np).
        if _rename_no_replace(staged, target):
            return
        # Last resort: reserve the name with O_EXCL, which is atomic and
        # refuses anything already there, then replace that reservation.
        # A writer that opens the reservation in the instant before the
        # rename would lose its write; nothing atomic is left to use here.
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        _report_reservation(_unlink_if_empty)
        os.rename(staged, target)
        return
    os.unlink(staged)


def _unlink_if_empty(path: Path) -> None:
    if path.lstat().st_size == 0:
        os.unlink(path)


def _path_is_absent(path: Path) -> bool:
    """``True`` only when ``path`` is known not to exist.

    ``os.path.lexists`` also says ``False`` when the lookup itself fails (an
    ACL, a locked volume); that must not pass for "never written".
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _holds_only_own_publish_reservation(
    target: Path,
    staged: Path,
    expected_manifest: dict | None = None,
    reservation: dict | None = None,
) -> bool:
    """Whether an interrupted publish left nothing but its own traces at ``target``.

    While the staged copy is still in place the final move never happened,
    so the target holds at most the empty name reservation made just before
    it, or a hard link to the staged file. Anything else was put there from
    outside after the interruption and is not ours to delete.

    Windows publishes with one plain rename and never reserves or links, so
    anything there at all is someone else's. On POSIX a reservation is made
    only where the kernel lacks a no-replace rename for the filesystem, and
    ``reservation`` -- its device and inode, recorded right after it was
    made -- is what tells it from an empty entry someone else created. With
    no record (the process stopped in the instant between the two) an empty
    entry is someone else's.
    """
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        return True
    if os.name == "nt":
        return False
    if _stat_is_reparse(target_stat) or stat.S_ISLNK(target_stat.st_mode):
        return False
    is_own_reservation = (
        isinstance(reservation, dict)
        and reservation.get("dev") == target_stat.st_dev
        and reservation.get("ino") == target_stat.st_ino
    )
    if stat.S_ISDIR(target_stat.st_mode):
        return is_own_reservation and not any(target.iterdir())
    if not stat.S_ISREG(target_stat.st_mode):
        return False
    staged_stat = staged.lstat()
    if (target_stat.st_dev, target_stat.st_ino) == (staged_stat.st_dev, staged_stat.st_ino):
        # Our hard link (an empty staged file included) -- but the file was
        # visible under the target name, and a write through it would change
        # both names alike: it is still ours only while it holds exactly what
        # was staged.
        return expected_manifest is None or _snapshot_path(target) == expected_manifest
    # Otherwise only an empty file can be ours: the O_EXCL reservation.
    return target_stat.st_size == 0 and is_own_reservation


def _move_entry_keeping_mode(
    source: Path,
    destination: Path,
    *,
    overwrite: bool = True,
    reserved: Callable[[os.stat_result], None] | None = None,
    verify_moved: Callable[[], None] | None = None,
) -> None:
    """Move an entry to another parent directory, keeping its mode.

    On POSIX, moving a directory to a different parent needs write access to
    the directory itself (to update ``..``). A read-only directory -- one a
    previous migration published with the source's mode -- borrows owner
    write access for the move and gets its mode back afterwards.
    """
    source_stat = source.lstat()
    mode = stat.S_IMODE(source_stat.st_mode)
    borrowed = stat.S_ISDIR(source_stat.st_mode) and not mode & stat.S_IWUSR

    def move() -> None:
        if overwrite:
            os.replace(source, destination)
        else:
            _publish_without_overwrite(source, destination, reserved=reserved)

    if borrowed and verify_moved is not None and os.chmod in os.supports_fd:
        # A rejected destination may already belong to someone else. Restore
        # only the directory we opened, even when the rename changed its ID.
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(source, flags)
        try:
            os.chmod(descriptor, mode | stat.S_IWUSR)
            try:
                move()
            finally:
                os.chmod(descriptor, mode)
        finally:
            os.close(descriptor)
        verify_moved()
        return

    if borrowed:
        os.chmod(source, mode | stat.S_IWUSR)
    try:
        move()
    except BaseException:
        if borrowed:
            with suppress(OSError):
                os.chmod(source, mode)
        raise
    if verify_moved is not None:
        try:
            verify_moved()
        except (OSError, StorageMigrationError):
            # A transient read failure may leave the original at destination.
            # Never restore a mode by name alone after a failed verification.
            if borrowed and source_stat.st_ino:
                with suppress(OSError):
                    if os.path.samestat(source_stat, destination.lstat()):
                        os.chmod(destination, mode)
            raise
    if borrowed:
        os.chmod(destination, mode)


def move_entry_without_overwrite(
    source: Path, target: Path, *, reserved: Callable[[os.stat_result], None] | None = None,
) -> None:
    """Move an entry into place; ``FileExistsError`` instead of replacing anything."""
    if os.name == "posix":
        _move_entry_keeping_mode(source, target, overwrite=False, reserved=reserved)
    else:
        _publish_without_overwrite(source, target, reserved=reserved)


def remove_runtime_entry(path: Path) -> None:
    """Remove a real file or directory tree; links and special files raise."""
    _remove_existing_path(path)


def _stat_is_reparse(path_stat: os.stat_result) -> bool:
    """Whether a Windows ``lstat`` result is a link-like reparse point.

    Only name surrogates (symlinks, junctions, mount points) redirect to
    another path. Cloud-sync placeholders (OneDrive Files On-Demand), dedup
    files and app execution aliases also carry the reparse attribute but are
    ordinary data, so the attribute alone must not reject them.
    """
    tag = int(getattr(path_stat, "st_reparse_tag", 0) or 0)
    return bool(tag & _WINDOWS_IO_REPARSE_TAG_NAME_SURROGATE)


def _classify_no_follow(path: Path) -> tuple[str, os.stat_result]:
    try:
        path_stat = path.lstat()
    except FileNotFoundError as exc:
        raise StorageMigrationError(
            "source_entry_missing",
            f"迁移条目不存在: {path}",
        ) from exc
    if _stat_is_reparse(path_stat) or stat.S_ISLNK(path_stat.st_mode):
        raise StorageMigrationError(
            "path_link_unsupported",
            f"迁移不支持链接、junction 或重解析点: {path}",
        )
    if stat.S_ISDIR(path_stat.st_mode):
        return "dir", path_stat
    if stat.S_ISREG(path_stat.st_mode):
        return "file", path_stat
    raise StorageMigrationError(
        "path_special_file_unsupported",
        f"迁移不支持特殊文件: {path}",
    )


def _hash_regular_file(path: Path) -> tuple[int, str]:
    kind, before = _classify_no_follow(path)
    if kind != "file":
        raise StorageMigrationError("path_not_file", f"迁移清单需要普通文件: {path}")
    flags = os.O_RDONLY | int(getattr(os, "O_BINARY", 0))
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    digest = hashlib.sha256()
    size = 0
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise StorageMigrationError(
                "path_not_file",
                f"迁移清单打开的对象不是普通文件: {path}",
            )
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    finally:
        os.close(descriptor)
    after = path.lstat()
    before_identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    after_identity = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    if before_identity != after_identity or size != int(after.st_size):
        raise StorageMigrationError(
            "source_changed_during_migration",
            f"迁移源文件在读取期间发生变化: {path}",
        )
    return size, digest.hexdigest()


def _manifest_path(path: Path) -> dict[str, int | str]:
    kind, _root_stat = _classify_no_follow(path)
    records: list[tuple[str, str, int, str]] = []
    if kind == "file":
        size, digest = _hash_regular_file(path)
        records.append(("", "file", size, digest))
    else:
        records.append(("", "dir", 0, ""))
        pending = [path]
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise StorageMigrationError(
                    "manifest_read_failed",
                    f"无法读取迁移目录: {current}",
                ) from exc
            for child in children:
                child_path = Path(child.path)
                child_kind, _child_stat = _classify_no_follow(child_path)
                relative = child_path.relative_to(path).as_posix()
                if child_kind == "dir":
                    records.append((relative, "dir", 0, ""))
                    pending.append(child_path)
                else:
                    size, digest = _hash_regular_file(child_path)
                    records.append((relative, "file", size, digest))
    return _manifest_from_records(kind, records)


def _manifest_from_records(kind: str, records: list[tuple[str, str, int, str]]) -> dict[str, int | str]:
    records = sorted(records, key=lambda record: (record[0], record[1]))
    # A POSIX name that is not valid UTF-8 arrives as surrogate escapes;
    # surrogateescape turns those back into the original bytes, so every
    # name a filesystem allows gets a manifest (valid names are unaffected).
    encoded = json.dumps(
        records,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8", "surrogateescape")
    return {
        "kind": kind,
        "file_count": sum(1 for record in records if record[1] == "file"),
        "total_bytes": sum(record[2] for record in records if record[1] == "file"),
        "manifest_digest": hashlib.sha256(encoded).hexdigest(),
    }


def _copy_regular_file_no_follow(source_path: Path, target_path: Path) -> tuple[int, str]:
    """Copy one file; returns the size and SHA-256 of the bytes copied."""
    _kind, before = _classify_no_follow(source_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY | int(getattr(os, "O_BINARY", 0))
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    source_fd = os.open(source_path, flags)
    try:
        opened = os.fstat(source_fd)
        if not stat.S_ISREG(opened.st_mode):
            raise StorageMigrationError(
                "path_not_file",
                f"迁移源对象不是普通文件: {source_path}",
            )
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(os.dup(source_fd), "rb") as source_stream:
            with target_path.open("xb") as target_stream:
                # Hashed as it is copied: the manifest of what was copied
                # comes without reading the source a second time.
                while True:
                    chunk = source_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    digest.update(chunk)
                    target_stream.write(chunk)
                target_stream.flush()
                os.fsync(target_stream.fileno())
        shutil.copystat(source_path, target_path, follow_symlinks=False)
    finally:
        os.close(source_fd)
    after = source_path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) or size != int(after.st_size):
        raise StorageMigrationError(
            "source_changed_during_migration",
            f"迁移源文件在复制期间发生变化: {source_path}",
        )
    return size, digest.hexdigest()


def _copy_runtime_entry(
    source_path: Path,
    target_path: Path,
    manifest_out: dict[str, Any] | None = None,
) -> list[tuple[Path, int]]:
    """Copy one runtime entry without following links.

    Returns the directories (relative to ``target_path``) given owner write
    access only for the move, with the mode to put back once published.
    ``manifest_out["manifest"]`` receives the manifest of what was copied,
    hashed while copying.
    """
    _remove_existing_path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    kind, _source_stat = _classify_no_follow(source_path)
    records: list[tuple[str, str, int, str]] = []
    if kind == "file":
        size, digest = _copy_regular_file_no_follow(source_path, target_path)
        if manifest_out is not None:
            manifest_out["manifest"] = _manifest_from_records(kind, [("", "file", size, digest)])
        return []
    records.append(("", "dir", 0, ""))
    target_path.mkdir()
    pending = [(source_path, target_path)]
    created_dirs = [(source_path, target_path)]
    while pending:
        source_dir, target_dir = pending.pop()
        with os.scandir(source_dir) as iterator:
            children = sorted(iterator, key=lambda item: item.name)
        for child in children:
            child_source = Path(child.path)
            child_target = target_dir / child.name
            child_kind, _child_stat = _classify_no_follow(child_source)
            relative = child_source.relative_to(source_path).as_posix()
            if child_kind == "dir":
                child_target.mkdir()
                pending.append((child_source, child_target))
                created_dirs.append((child_source, child_target))
                records.append((relative, "dir", 0, ""))
            else:
                size, digest = _copy_regular_file_no_follow(child_source, child_target)
                records.append((relative, "file", size, digest))
    # Keep directory modes and timestamps as ``copytree`` did. Apply them
    # children first, after every file is in place: a read-only directory
    # could not receive its children, and writing a child would bump the
    # parent's mtime again. Until published, the owner keeps write access to
    # each directory: on POSIX, moving a directory to another parent needs
    # it (to update ``..``); the source mode is put back after publishing.
    widened: list[tuple[Path, int]] = []
    for source_dir, target_dir in reversed(created_dirs):
        shutil.copystat(source_dir, target_dir, follow_symlinks=False)
        mode = stat.S_IMODE(target_dir.lstat().st_mode)
        if not mode & stat.S_IWUSR:
            os.chmod(target_dir, mode | stat.S_IWUSR)
            widened.append((target_dir.relative_to(target_path), mode))
    if manifest_out is not None:
        manifest_out["manifest"] = _manifest_from_records(kind, records)
    return widened


def _copy_and_verify_entry(
    source_path: Path,
    staged_path: Path,
    *,
    expected_manifest: dict | None = None,
) -> tuple[dict[str, int | str], list[tuple[Path, int]]]:
    """Stage a copy and check it: the source is read once, the copy once.

    Returns the manifest of what was copied -- which the staged copy is
    verified to match -- and the widened directory modes. With
    ``expected_manifest`` (the source already read for a comparison) the
    copy must match that too.
    """
    copy_record: dict[str, Any] = {}
    widened = _copy_runtime_entry(source_path, staged_path, manifest_out=copy_record) or []
    copied_manifest = copy_record.get("manifest")
    if not isinstance(copied_manifest, dict) or _snapshot_path(staged_path) != copied_manifest:
        raise StorageMigrationError(
            "verification_failed",
            f"迁移 staging 校验失败：{staged_path.name}。",
        )
    if expected_manifest is not None and copied_manifest != expected_manifest:
        raise StorageMigrationError(
            "verification_failed",
            f"迁移 staging 校验失败：{staged_path.name}。",
        )
    return copied_manifest, widened


def _rewrite_migrated_runtime_config_paths(
    *,
    source_root: Path,
    target_root: Path,
    config_root: Path | None = None,
) -> None:
    workshop_config_path = (config_root or target_root) / "config" / "workshop_config.json"
    if not workshop_config_path.is_file():
        return

    try:
        payload = read_json(workshop_config_path)
    except Exception as exc:
        logger.warning("Failed to read migrated workshop_config for path rewrite: %s", exc)
        return

    rewritten_payload = rebase_runtime_bound_workshop_config_paths(
        payload,
        source_root=source_root,
        target_root=target_root,
    )
    if rewritten_payload is payload:
        return

    # The copy keeps the source's mode, and Windows refuses to replace a
    # read-only file; lift it for the write. The replacement is created
    # 0600, so the original mode goes back on afterwards in every case.
    original_mode = stat.S_IMODE(workshop_config_path.stat().st_mode)
    if not original_mode & stat.S_IWUSR:
        os.chmod(workshop_config_path, original_mode | stat.S_IWUSR)
    atomic_write_json(workshop_config_path, rewritten_payload, ensure_ascii=False, indent=2)
    os.chmod(workshop_config_path, original_mode)


def source_entries_referenced_by_config(*, config_root: Path, source_root: Path) -> set[str]:
    """Source entries the workshop paths in ``config_root`` point into."""
    return _source_entries_referenced_by_config(config_root=config_root, source_root=source_root)


def _source_entries_referenced_by_config(*, config_root: Path, source_root: Path) -> set[str]:
    """Source entries that ``config_root``'s workshop paths point into.

    Deleting any of them from the retained source would break this config.
    A path at the source root itself, or a config that cannot be read,
    counts as pointing at every entry.
    """
    workshop_config_path = config_root / "workshop_config.json"
    try:
        os.lstat(workshop_config_path)
    except (FileNotFoundError, NotADirectoryError):
        return set()
    except OSError:
        # Not knowing what it says is not knowing it points nowhere.
        return set(migrated_runtime_entry_names(source_root))
    if classify_entry_no_follow(workshop_config_path) != "file":
        # A link: what it points at can change while the config directory
        # does not, so what it references cannot be followed.
        return set(migrated_runtime_entry_names(source_root))
    try:
        payload = read_json(workshop_config_path)
    except Exception:
        return set(migrated_runtime_entry_names(source_root))
    # Rebasing onto a marker root shows which values sit under the source.
    marker_root = source_root / ".neko-config-reference-probe"
    rebased = rebase_runtime_bound_workshop_config_paths(
        payload,
        source_root=source_root,
        target_root=marker_root,
    )
    if rebased is payload or not isinstance(rebased, dict):
        return set()
    referenced: set[str] = set()
    for field in WORKSHOP_CONFIG_PATH_FIELDS:
        value = rebased.get(field)
        if value == (payload.get(field) if isinstance(payload, dict) else None):
            continue
        relative = Path(str(value)).relative_to(normalize_runtime_root(marker_root)).parts
        if not relative:
            return set(migrated_runtime_entry_names(source_root))
        for entry_name in migrated_runtime_entry_names(source_root):
            entry_parts = tuple(entry_name.split("/"))
            if relative[: len(entry_parts)] == entry_parts:
                referenced.add(entry_name)
    return referenced


def _metadata_fingerprint(path: Path, *, across_move: bool = False) -> str:
    """Digest of an entry's metadata, without reading any file.

    ``across_move`` leaves out what moving the entry itself changes -- the
    change time of the entry, and the mtime of a directory whose ``..`` a
    move rewrites -- so a staged entry can be compared with itself once
    published; everything inside still counts.

    Writing, creating, removing or renaming anything inside changes a size or
    an mtime, so comparing two fingerprints tells whether the entry was
    touched in between -- far cheaper than another content manifest. Neither
    can a write hide by setting the mtime back afterwards: the POSIX ctime
    (``st_ctime_ns``) and, on Windows, where that is the creation time, the
    NTFS change time are included, and setting timestamps updates both.
    """
    records: list[tuple[str, int, int, int, int, int]] = []
    pending = [(path, "")]
    try:
        while pending:
            current, relative = pending.pop()
            current_stat = current.lstat()
            is_dir = stat.S_ISDIR(current_stat.st_mode)
            moved_itself = across_move and relative == ""
            records.append(
                (
                    relative,
                    current_stat.st_mode,
                    0 if is_dir else current_stat.st_size,
                    0 if moved_itself and is_dir else current_stat.st_mtime_ns,
                    0 if moved_itself else current_stat.st_ctime_ns,
                    _windows_change_time_ns(current) if os.name == "nt" and not moved_itself else 0,
                )
            )
            if is_dir and not _stat_is_reparse(current_stat):
                with os.scandir(current) as iterator:
                    for child in iterator:
                        pending.append((Path(child.path), f"{relative}/{child.name}"))
    except OSError as exc:
        raise StorageMigrationError(
            "manifest_read_failed",
            f"无法读取迁移目录: {path}",
        ) from exc
    records.sort()
    encoded = json.dumps(records, separators=(",", ":")).encode("utf-8", "surrogateescape")
    return hashlib.sha256(encoded).hexdigest()


def _snapshot_path(path: Path) -> dict[str, int | str]:
    if not os.path.lexists(path):
        return {
            "kind": "missing",
            "file_count": 0,
            "total_bytes": 0,
            "manifest_digest": "",
        }
    return _manifest_path(path)


def classify_entry_no_follow(path: Path) -> str | None:
    """Return ``"file"``/``"dir"`` for a real entry, ``None`` for anything else.

    Links, junctions, special files and missing paths all give ``None``.
    """
    if not os.path.lexists(path):
        return None
    try:
        kind, _entry_stat = _classify_no_follow(path)
    except StorageMigrationError:
        return None
    return kind


def snapshot_runtime_entry(path: Path) -> dict[str, int | str]:
    """Content manifest of one runtime entry, the form copy evidence uses."""
    return _snapshot_path(path)


def metadata_fingerprint(path: Path) -> str:
    """Digest of an entry's metadata: whether it was touched since, unread."""
    return _metadata_fingerprint(path)


def _story_package_fingerprints(theater: Path) -> tuple[dict[str, str], bool]:
    """Pin the published files before the application can reinstall a story."""
    packages = theater / "numeric_v2" / "packages"
    fingerprints = {}
    incomplete = False
    try:
        if _has_linked_parent(theater, "numeric_v2/packages"):
            return {}, True
        if _path_is_absent(packages):
            return {}, False
        if classify_entry_no_follow(packages) != "dir":
            return {}, True
        for package in packages.iterdir():
            if not package.match("*.json"):
                continue
            try:
                if classify_entry_no_follow(package) == "file":
                    fingerprints[package.name] = metadata_fingerprint(package)
                else:
                    incomplete = True
            except (OSError, StorageMigrationError):
                # Leave this package unverified without losing other stories.
                incomplete = True
    except (OSError, StorageMigrationError):
        incomplete = True
    return fingerprints, incomplete


def rewrite_migrated_config_paths(*, source_root: Path, target_root: Path, config_root: Path) -> None:
    """Rebase workshop paths in ``config_root/config`` the way migration does."""
    _rewrite_migrated_runtime_config_paths(
        source_root=source_root,
        target_root=target_root,
        config_root=config_root,
    )


def copy_evidence_entries(copied_entries: Any, *, recovery: bool = False) -> dict[str, dict[str, Any]]:
    """The per-entry copy evidence a checkpoint's ``copied_entries`` carries."""
    if not isinstance(copied_entries, dict):
        return {}
    known = _is_recoverable_runtime_entry if recovery else _is_migrated_runtime_entry
    return {
        str(entry_name): proof
        for entry_name, proof in copied_entries.items()
        if known(str(entry_name)) and isinstance(proof, dict)
    }


def _transaction_path(target_root: Path, txid: str) -> Path:
    # The txid comes from the checkpoint on disk and the result is deleted
    # recursively, so accept only the hex form this module generates.
    if len(txid) < _TRANSACTION_ID_PATH_CHARS or any(
        char not in "0123456789abcdef" for char in txid
    ):
        raise StorageMigrationError(
            "transaction_id_invalid",
            f"迁移检查点的事务编号无效: {txid!r}",
        )
    # Only one migration runs per target at a time, so a txid prefix is enough
    # to keep an interrupted transaction apart from the next one.
    return target_root / _MIGRATION_TRANSACTION_DIR / txid[:_TRANSACTION_ID_PATH_CHARS]


def _remove_transaction(transaction_root: Path) -> None:
    _ensure_transaction_parent(transaction_root)
    _remove_existing_path(transaction_root)
    # Drop the shared transaction parent too once nothing else is in it, so a
    # finished or rolled-back migration leaves no empty directory behind. A
    # parent that still holds another transaction refuses rmdir and stays.
    with suppress(OSError):
        transaction_root.parent.rmdir()


def _require_recovery_directory(path: Path) -> None:
    # Recovery may create absent parents but must not guess about inaccessible ones.
    if not _path_is_absent(path) and classify_entry_no_follow(path) != "dir":
        raise StorageMigrationError(
            "migration_rollback_required",
            f"迁移事务目录不是普通目录（可能是链接或 junction），已原样保留等待人工处理: {path}",
        )


def _require_recovery_parents(entry_name: str, *roots: Path) -> None:
    for root in roots:
        for parent in _entry_parents(root, entry_name):
            _require_recovery_directory(parent)


def _ensure_transaction_dirs_not_linked(transaction_root: Path) -> None:
    """Refuse a transaction whose own directories were replaced by links.

    Rollback moves entries out of ``backup`` and deletes from ``stage``;
    through a link or junction either would reach into another directory.
    Only the shared ``.smtx`` parent is checked elsewhere.
    """
    for path in (
        transaction_root,
        transaction_root / "stage",
        transaction_root / "backup",
        transaction_root / "trash",
    ):
        _require_recovery_directory(path)


def _hobby_directory_info(path: Path) -> os.stat_result:
    _require_recovery_directory(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("Cannot identify the work directory")
    return info


def _hobby_identity(info: os.stat_result) -> dict[str, int]:
    return {"dev": info.st_dev, "ino": info.st_ino}


def _same_hobby_directory(info: os.stat_result, receipt: Any) -> bool:
    return (
        isinstance(receipt, dict)
        and bool(info.st_ino)
        and (info.st_dev, info.st_ino) == (receipt.get("dev"), receipt.get("ino"))
    )


def _hobby_file_witness(directory: Path) -> dict[str, Any] | None:
    """An optional second identity for a live rename on volumes that renumber directories."""
    with suppress(OSError), os.scandir(directory) as entries:
        for item in entries:
            with suppress(OSError):
                info = (directory / item.name).lstat()
                if stat.S_ISREG(info.st_mode) and info.st_ino and info.st_nlink == 1:
                    return {"name": item.name, **_hobby_identity(info)}
    return None


def _same_hobby_file(directory: Path, witness: Any) -> bool:
    if not isinstance(witness, dict):
        return False
    name = witness.get("name")
    if not isinstance(name, str) or not name or Path(name).name != name or name in {".", ".."}:
        return False
    with suppress(OSError):
        info = (directory / name).lstat()
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and _same_hobby_directory(info, witness)
    return False


def matches_retained_hobby(path: Path, receipt: dict[str, Any]) -> bool:
    """Do not advertise a replacement as the user's retained work."""
    try:
        info = _hobby_directory_info(path)
        if receipt.get("ino"):
            return _same_hobby_directory(info, receipt)
        return _same_hobby_file(path, receipt.get("file"))
    except (OSError, StorageMigrationError):
        return False


def _move_hobby_directory(
    source: Path,
    destination: Path,
    *,
    checkpoint: Callable[..., None],
    slot: str,
    token: str = "",
    **updates: Any,
) -> dict[str, Any]:
    """Only a returned rename can establish a new directory number.

    An interrupted rename must be resolved from its original identity.
    A reported failure before any move leaves nothing to resolve on restart.
    """
    info = _hobby_directory_info(source)
    before = _hobby_identity(info)
    borrowed = not info.st_mode & stat.S_IWUSR
    retaining = slot in ("stage", "trash")
    witness = _hobby_file_witness(source) if retaining else None
    pending = retaining or (slot == "withdraw" and borrowed)
    if pending:
        receipt = {**before, "slot": slot, "token": token}
        if borrowed:
            receipt["mode"] = stat.S_IMODE(info.st_mode)
        checkpoint(retaining_hobby=receipt, **updates)

    def record_reservation(directory: os.stat_result) -> None:
        # The fallback mkdir belongs to this restore, not the earlier publish.
        checkpoint(restoring_hobby={**before, "reservation": _hobby_identity(directory)})

    verified: dict[str, Any] | None = None

    def verify_retained() -> None:
        # Capture the first verified identity. Only this live move can use a
        # file witness when the volume changes the directory number.
        nonlocal verified
        current = _hobby_directory_info(destination)
        if not _same_hobby_directory(current, before) and not _same_hobby_file(destination, witness):
            raise OSError("Cannot identify the moved work directory")
        verified = _hobby_identity(current) if current.st_ino else {"file": witness}

    try:
        _move_entry_keeping_mode(
            source, destination, overwrite=slot == "withdraw",
            reserved=record_reservation if slot == "restore" else None,
            verify_moved=verify_retained if retaining else None,
        )
    except OSError as exc:
        if slot == "restore" and isinstance(exc, FileExistsError):
            raise StorageMigrationError(
                "migration_publish_conflict",
                "恢复期间出现新的作品目录，已保留新目录、原目标备份和迁移事务。",
            ) from exc
        if pending and (isinstance(exc, FileExistsError) or _path_is_absent(destination)):
            # This call failed before moving anything. Do not leave a pending
            # receipt needing an inode on a volume which reports zero.
            current = _hobby_directory_info(source)
            if stat.S_IMODE(current.st_mode) == stat.S_IMODE(info.st_mode):
                checkpoint(retaining_hobby={})
        raise
    if retaining:
        if verified is None:
            raise OSError("Missing verification for the moved work directory")
        # Persist the evidence before any further lookup. The confirmation
        # step still checks for a replacement before it can release backups.
        receipt["verified"] = verified
        checkpoint(retaining_hobby=receipt)
    if not _path_is_absent(source):
        raise OSError("Work directory still present after rename")
    if verified is not None:
        return verified
    after = _hobby_identity(_hobby_directory_info(destination))
    if slot == "restore" and before != after:
        checkpoint(restoring_hobby=after)
    elif slot == "withdraw" and pending:
        checkpoint(retaining_hobby={})
    return after


def _keep_hobby_copy(
    *,
    payload: dict[str, Any],
    transaction_root: Path,
    target_root: Path,
    checkpoint: Callable[..., None],
    slot: str | None = None,
) -> None:
    """Reconcile a stopped rename, or retain one work directory outside cleanup.

    The checkpoint records the directory identity before rename. It never
    grants ownership of an existing destination merely because its name fits.
    """
    entry = "companion/hobbies"
    parent = target_root / "companion"

    # The backup host sees the transaction, not necessarily the checkpoint
    # on the anchor volume. Fence both inventories before the rename begins.
    barrier = transaction_root / "hobby-handoff.pending"

    def confirm(path: Path, receipt: dict[str, Any]) -> None:
        if not isinstance(receipt, dict) or not matches_retained_hobby(path, receipt):
            raise OSError("Cannot confirm the retained work directory")
        kept = list(payload.get("retained_hobby_paths") or [])
        receipts = dict(payload.get("retained_hobby_receipts") or {})
        receipts[str(path)] = receipt
        _fsync_directory(parent)
        # Keep the active slot and token until the receipt has actually
        # synced. A restart must never infer the active copy from history.
        checkpoint(
            retained_hobby_paths=list(dict.fromkeys([*kept, str(path)])),
            retained_hobby_receipts=receipts,
        )
        checkpoint(retaining_hobby={})
        # A busy marker after the checkpoint write is a cleanup concern.
        # Transaction cleanup will retry it. Never report a second failed move.
        with suppress(OSError):
            barrier.rmdir()

    try:
        pending = payload.get("retaining_hobby")
        if slot is None:
            if not pending:
                # Older checkpoints may have cleared the token as part of
                # publishing the receipt. Sync those records, not a guessed
                # location: a completed copy may already have been archived.
                receipts = payload.get("retained_hobby_receipts")
                if receipts and not _path_is_absent(barrier):
                    checkpoint(retained_hobby_receipts=receipts)
                return
            slot = pending["slot"]
            if slot == "withdraw":
                _require_recovery_parents(entry, target_root, transaction_root / "trash")
                previous = target_root / entry
                destination = transaction_root / "trash" / entry
            else:
                token = pending["token"]
                if slot not in ("stage", "trash") or not re.fullmatch("[0-9a-f]{12}", token):
                    raise ValueError("Invalid pending work retention")
                _require_recovery_parents(entry, transaction_root / slot, target_root)
                previous = transaction_root / slot / entry
                destination = parent / f"hobbies.neko-kept-{token}"
                if "verified" in pending and not _path_is_absent(destination):
                    # If the rename was rolled back, only a matching original
                    # at the old slot can restart it via matches_pending below.
                    confirm(destination, pending["verified"])
                    return

            def matches_pending(path: Path) -> bool:
                info = _hobby_directory_info(path)
                if not _same_hobby_directory(info, pending):
                    return False
                # An interruption can land on either side of the rename.
                # Undo only this move's temporary owner-write bit.
                mode = pending.get("mode")
                if (
                    isinstance(mode, int)
                    and not mode & stat.S_IWUSR
                    and stat.S_IMODE(info.st_mode) == (mode | stat.S_IWUSR)
                ):
                    os.chmod(path, mode)
                return True

            still_at_source = not _path_is_absent(previous) and matches_pending(previous)
            if not still_at_source and not matches_pending(destination):
                raise OSError("Cannot identify the retained work directory")
            if still_at_source or slot == "withdraw":
                checkpoint(retaining_hobby={})
            else:
                confirm(destination, {"dev": pending["dev"], "ino": pending["ino"]})
            return

        original = transaction_root / slot / entry
        _require_recovery_parents(entry, transaction_root / slot, target_root)
        _require_recovery_directory(original)
        if slot == "stage" and payload.get("publishing_entry") != entry and not any(original.iterdir()):
            return
        ensure_entry_parents(target_root, entry)
        # Once all targets are restored, removing the stage must not make a
        # later recovery infer that the interrupted publish had succeeded.
        updates = {}
        if slot == "stage" and payload.get("publishing_entry") == entry:
            updates = {"publishing_entry": "", "publishing_target_existed": False, "publish_reservation": {}}
        for _ in range(3):
            token = uuid.uuid4().hex[:12]
            destination = parent / f"hobbies.neko-kept-{token}"
            if not _path_is_absent(destination):
                continue
            try:
                _require_recovery_directory(barrier)
                barrier.mkdir(exist_ok=True)
                _fsync_directory(transaction_root)
                receipt = _move_hobby_directory(
                    original, destination, checkpoint=checkpoint, slot=slot, token=token, **updates,
                )
            except FileExistsError:
                continue
            confirm(destination, receipt)
            return
        raise FileExistsError("No available work retention destination")
    except (OSError, StorageMigrationError, KeyError, ValueError, TypeError) as exc:
        raise StorageMigrationError(
            "migration_hobby_keep_failed",
            "未能确认作品已另存，已保留迁移事务，请核对后重试。",
        ) from exc


def _rollback_interrupted_publish(
    *,
    payload: dict[str, Any],
    target_root: Path,
    transaction_root: Path,
    checkpoint: Callable[..., None],
) -> None:
    """Restore the exact pre-publish target state recorded by the checkpoint.

    Whatever the target holds is moved whole into the transaction's trash --
    one rename, so the target is never left half removed -- right after it
    was checked. Work copies are kept separately before transaction cleanup.

    The checkpoint records an entry after the target
    went to the trash and before its backup is moved back. A backup only
    disappears through that move, so on a later run a marked entry without a
    backup is already restored, while an unmarked one has really lost its
    backup; a marked entry whose backup is still there has its target in the
    trash, and anything at the target was put there since.
    """
    _ensure_transaction_dirs_not_linked(transaction_root)
    backup_root = transaction_root / "backup"
    trash_root = transaction_root / "trash"

    def retain(slot: str | None = None) -> None:
        _keep_hobby_copy(
            payload=payload, transaction_root=transaction_root, target_root=target_root,
            checkpoint=checkpoint, slot=slot,
        )

    retain()  # Finish reporting a rename interrupted before its receipt.

    def _require_original(entry_name: str) -> None:
        # A recovered work may be the last complete copy if sync changed
        # the source after the initial inventory. Recheck just this entry.
        if entry_name not in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
            return
        source = str(payload.get("source_root") or "").strip()
        if not source or not _source_matches_checkpoint(
            payload, normalize_runtime_root(source), entry_name,
            require_manifest=True,
        ):
            raise StorageMigrationError(
                "migration_rollback_required",
                f"无法确认原始副本，已保留迁移事务，恢复原件后重试: {entry_name}",
            )

    def _move_into_trash(entry_name: str, target_entry: Path, target_proof: str | None) -> None:
        if not os.path.lexists(target_entry):
            return
        _require_original(entry_name)
        trash_entry = trash_root / entry_name
        trash_root.mkdir(exist_ok=True)
        ensure_entry_parents(trash_root, entry_name)
        if entry_name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
            if not _path_is_absent(trash_entry):
                retain("trash")
            if target_proof is not None and _target_entry_proof(target_entry) != target_proof:
                raise StorageMigrationError(
                    "migration_publish_conflict",
                    f"迁移目标在回滚前又被改动，已保留目标、备份与事务目录: {entry_name}",
                )
            _move_hobby_directory(target_entry, trash_entry, checkpoint=checkpoint, slot="withdraw")
        else:
            # Earlier attempts may have left the same non-work copy here.
            _remove_existing_path(trash_entry)
            _move_entry_keeping_mode(target_entry, trash_entry)

    restoring_entries = {
        str(entry) for entry in payload.get("restoring_entries") or []
    }
    published_entries = [
        str(entry)
        for entry in payload.get("published_entries") or []
        if _is_recoverable_runtime_entry(str(entry))
    ]
    publishing_entry = str(payload.get("publishing_entry") or "").strip()
    if not _is_recoverable_runtime_entry(publishing_entry):
        publishing_entry = ""
    original_entries = {
        str(entry)
        for entry in payload.get("original_target_entries") or []
        if _is_recoverable_runtime_entry(str(entry))
    }
    raw_modes = payload.get("original_target_modes")
    original_modes = {
        str(entry): mode
        for entry, mode in (raw_modes.items() if isinstance(raw_modes, dict) else [])
        if _is_recoverable_runtime_entry(str(entry)) and isinstance(mode, int)
    }

    def _restore_original_mode(entry_name: str, target_entry: Path) -> None:
        mode = original_modes.get(entry_name)
        if mode is not None and classify_entry_no_follow(target_entry) == "dir":
            os.chmod(target_entry, stat.S_IMODE(mode))

    published_manifests = {
        entry_name: proof.get("target_manifest")
        for entry_name, proof in copy_evidence_entries(payload.get("copied_entries"), recovery=True).items()
    }
    raw_staged_targets = payload.get("staged_target_manifests")
    staged_target_manifests = raw_staged_targets if isinstance(raw_staged_targets, dict) else {}

    def _published_manifest(name: str) -> dict[str, Any] | None:
        manifest = published_manifests.get(name) if name in published_entries else None
        return manifest if isinstance(manifest, dict) else staged_target_manifests.get(name)

    raw_reservation = payload.get("publish_reservation")
    reservation = raw_reservation if isinstance(raw_reservation, dict) else {}
    candidates = list(
        dict.fromkeys(
            entry_name
            for entry_name in [*published_entries, publishing_entry]
            if entry_name
        )
    )
    # Validate the whole rollback set before touching even its first entry.
    stage_root = transaction_root / "stage"
    for entry_name in candidates:
        _require_recovery_parents(entry_name, target_root, backup_root, stage_root, trash_root)

    for entry_name in reversed(candidates):
        target_entry = target_root / entry_name
        backup_entry = backup_root / entry_name
        was_published = entry_name in published_entries
        restoring_work = entry_name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES and entry_name in restoring_entries
        if restoring_work:
            # The retained copy and the original target are different
            # directories. Do not accept a replacement at either old name.
            original = backup_entry if not _path_is_absent(backup_entry) else target_entry
            receipt = payload.get("restoring_hobby")
            if not _same_hobby_directory(_hobby_directory_info(original), receipt):
                raise StorageMigrationError(
                    "migration_publish_conflict",
                    f"无法确认恢复中的原目标目录，已保留事务，请人工核对: {entry_name}",
                )
        target_existed = entry_name in original_entries
        if entry_name == publishing_entry and not was_published:
            target_existed = bool(payload.get("publishing_target_existed"))
        # The staged copy still being there means the final move never
        # happened, so what sits at the target now is not that copy.
        staged_entry = stage_root / entry_name

        def foreign_at_target() -> bool:
            # Evaluated only where it decides something: an original target
            # still in place may not even be listable, and is never touched.
            return (
                not was_published
                and os.path.lexists(staged_entry)
                and not _holds_only_own_publish_reservation(
                    target_entry,
                    staged_entry,
                    staged_target_manifests.get(entry_name),
                    reservation if reservation.get("entry") == entry_name else None,
                )
            )

        # Moved in but not yet recorded as published (the checkpoint write
        # failed or the process stopped right after the move): the staged
        # copy is gone, and the target must still be exactly that copy.
        moved_unrecorded = entry_name == publishing_entry and not was_published and not os.path.lexists(staged_entry)
        expected_manifest = _published_manifest(entry_name)
        target_proof = None
        if (
            (was_published or moved_unrecorded)
            # Once marked as restoring, the target is the restored original or
            # something put there since; both are handled below.
            and entry_name not in restoring_entries
            and os.path.lexists(target_entry)
        ):
            if not isinstance(expected_manifest, dict):
                raise StorageMigrationError(
                    "migration_rollback_required",
                    f"迁移事务缺少已发布目标清单，拒绝回滚: {entry_name}",
                )
            if entry_name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
                target_proof = _target_entry_proof(target_entry)
            if _snapshot_path(target_entry) != expected_manifest:
                # Written since it was published (a sync client while the app
                # was down): rolling back would delete those writes. Keep the
                # target, the backup and the transaction for a person to decide.
                raise StorageMigrationError(
                    "migration_publish_conflict",
                    f"迁移目标在发布后又被改动，已保留目标、备份与事务目录，等待人工处理: {entry_name}",
                )

        if target_existed and os.path.lexists(backup_entry):
            # The stage can still exist after switching from publish to
            # restore. Only the restore receipt can own a reservation then.
            if not restoring_work and foreign_at_target():
                # The original is in the backup and something new took its
                # place -- the conflict the publish step records, reached
                # here when recording it failed or the process stopped.
                # Restoring would delete the newcomer; keep both.
                raise StorageMigrationError(
                    "migration_publish_conflict",
                    f"迁移目标在发布期间被重新创建，原目标已在事务备份中，等待人工处理: {entry_name}",
                )
            if entry_name in restoring_entries and _same_file_no_follow(backup_entry, target_entry):
                # A file restore stopped between linking the backup into place
                # and unlinking it (POSIX): both names are the original. Finish.
                os.unlink(backup_entry)
                _restore_original_mode(entry_name, target_entry)
                continue
            if entry_name in restoring_entries:
                # A retry must not move a newcomer into trash. Only release
                # this restore's recorded, still-empty fallback reservation.
                saved = payload.get("restoring_hobby") if restoring_work else None
                reserved = saved.get("reservation") if isinstance(saved, dict) else None
                if not _path_is_absent(target_entry):
                    if not (
                        reserved and classify_entry_no_follow(target_entry) == "dir"
                        and _same_hobby_directory(target_entry.lstat(), reserved)
                        and not any(target_entry.iterdir())
                    ):
                        raise StorageMigrationError(
                            "migration_publish_conflict",
                            f"迁移目标在回滚期间被重新创建，原目标仍在事务备份中，等待人工处理: {entry_name}",
                        )
                    target_entry.rmdir()
                if reserved:
                    checkpoint(restoring_hobby={"dev": saved["dev"], "ino": saved["ino"]})
            else:
                _move_into_trash(entry_name, target_entry, target_proof)
                restoring_entries.add(entry_name)
                receipt = None
                if entry_name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
                    receipt = _hobby_identity(_hobby_directory_info(backup_entry))
                checkpoint(restoring_entries=sorted(restoring_entries), restoring_hobby=receipt)
            ensure_entry_parents(target_root, entry_name)
            if classify_entry_no_follow(backup_entry) == "file":
                # A file put at the target since the trash move (the mark is a
                # checkpoint write in between) would be silently replaced by
                # os.replace; a directory there makes the move fail instead.
                try:
                    _publish_without_overwrite(backup_entry, target_entry)
                except FileExistsError as exc:
                    raise StorageMigrationError(
                        "migration_publish_conflict",
                        f"迁移目标在回滚期间被重新创建，原目标仍在事务备份中，等待人工处理: {entry_name}",
                    ) from exc
            elif entry_name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
                _move_hobby_directory(backup_entry, target_entry, checkpoint=checkpoint, slot="restore")
            else:
                _move_entry_keeping_mode(backup_entry, target_entry)
            _restore_original_mode(entry_name, target_entry)
            continue
        if target_existed:
            if entry_name in restoring_entries and os.path.lexists(target_entry):
                # An earlier rollback moved this backup back and stopped
                # before removing the transaction.
                _restore_original_mode(entry_name, target_entry)
                continue
            if was_published or not os.path.lexists(target_entry):
                # Neither the backup nor the original at its place: it may
                # have been moved into the backup and lost since. Retrying
                # would treat it as never touched; keep the transaction.
                raise StorageMigrationError(
                    "migration_rollback_required",
                    f"迁移事务缺少目标备份，拒绝继续: {entry_name}",
                )
            # The checkpoint can precede the first replace. With no backup, the
            # target is still the original and must remain untouched -- apart
            # from its mode, which the move may have widened before stopping.
            _restore_original_mode(entry_name, target_entry)
            continue
        if foreign_at_target():
            # Interrupted between reserving the name and moving the copy in,
            # and something was written there since: leave it, as a publish
            # that fails on a newcomer does.
            continue
        _move_into_trash(entry_name, target_entry, target_proof)

    # A scan cannot prove no more writes will arrive. Move the directories
    # themselves out of recursive cleanup, including partial staged copies.
    for name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
        _require_recovery_parents(name, stage_root, trash_root)
        if not _path_is_absent(trash_root / name):
            _require_original(name)
            retain("trash")
        if not _path_is_absent(stage_root / name):
            retain("stage")
    _remove_transaction(transaction_root)


def _same_file_no_follow(first: Path, second: Path) -> bool:
    """Whether two names are hard links to one regular file."""
    try:
        first_stat = os.lstat(first)
        second_stat = os.lstat(second)
    except OSError:
        return False
    return (
        stat.S_ISREG(first_stat.st_mode)
        and stat.S_ISREG(second_stat.st_mode)
        and first_stat.st_ino != 0
        and (first_stat.st_dev, first_stat.st_ino) == (second_stat.st_dev, second_stat.st_ino)
    )


def _rollback_publish_or_require_recovery(
    *,
    payload: dict[str, Any],
    target_root: Path,
    transaction_root: Path,
    checkpoint: Callable[..., None],
) -> None:
    """Roll back, turning any failure into the retryable rollback state.

    A failed rollback can leave original target entries only in the
    transaction backup. ``migration_rollback_required`` keeps the checkpoint
    active so the next start tries the rollback again instead of treating the
    migration as finished.
    A publish conflict found on the way passes through unchanged: it needs a
    person, not another rollback attempt.
    """
    try:
        _rollback_interrupted_publish(
            payload=payload,
            target_root=target_root,
            transaction_root=transaction_root,
            checkpoint=checkpoint,
        )
    except StorageMigrationError as exc:
        if exc.error_code in {"migration_rollback_required", "migration_publish_conflict", "migration_hobby_keep_failed"}:
            raise
        raise StorageMigrationError(
            "migration_rollback_required",
            f"迁移目标回滚未完成: {exc.message}",
        ) from exc
    except Exception as exc:
        raise StorageMigrationError(
            "migration_rollback_required",
            f"迁移目标回滚未完成: {exc}",
        ) from exc


def _target_entry_proof(path: Path) -> str:
    """What a confirmed target entry is, still comparable once it is moved.

    The move-independent fingerprint leaves out the moved root's own change
    time; for a file entry that leaves mode, size and mtime only, and a
    same-sized rewrite with the mtime put back would pass. A file entry's
    content digest is added (one file of the target's, not migrated data).
    """
    proof = _metadata_fingerprint(path, across_move=True)
    if classify_entry_no_follow(path) == "file":
        try:
            proof += ":" + str(_manifest_path(path).get("manifest_digest") or "")
        except OSError as exc:
            # Locked for now (a Windows sharing violation): unreadable, which
            # every caller already treats as changed.
            raise StorageMigrationError("manifest_read_failed", f"无法读取迁移目标条目: {path}") from exc
    return proof


def _backups_written_since_moved(payload: dict[str, Any], transaction_root: Path) -> list[str]:
    """Backups no longer what the target held when they were moved in.

    A handle still open on an original target entry can write to it inside
    the backup; deleting the transaction would then drop that write.
    Unreadable counts as written -- it is no proof of the opposite.
    """
    recorded = payload.get("backup_fingerprints")
    if not isinstance(recorded, dict):
        return []
    written: list[str] = []
    for entry_name, expected in recorded.items():
        try:
            unchanged = _target_entry_proof(transaction_root / "backup" / str(entry_name)) == expected
        except StorageMigrationError:
            unchanged = False
        if not unchanged:
            written.append(str(entry_name))
    return written


def _remove_completed_transaction_leftover(payload: dict[str, Any] | None) -> None:
    """Retry removing a finished migration's transaction directory.

    Completion, and the cleanup after a PREFLIGHT/COPYING failure, only log a
    failed removal (a file may be locked on Windows), and a completed or
    failed checkpoint is never run again, so without this the overwritten
    original target or a staged copy could stay under ``.smtx`` forever.
    A failed checkpoint's transaction is removed only while its backup is
    empty: original target data in there is never thrown away.
    """
    if not isinstance(payload, dict) or payload.get("accepted_existing_target") is True:
        return
    status = str(payload.get("status") or "").strip().lower()
    if status not in {STORAGE_MIGRATION_STATUS_COMPLETED, STORAGE_MIGRATION_STATUS_FAILED}:
        return
    raw_target_root = str(payload.get("target_root") or "").strip()
    txid = str(payload.get("txid") or "").strip()
    if not raw_target_root or not txid:
        return
    try:
        transaction_root = _transaction_path(normalize_runtime_root(raw_target_root), txid)
        if not os.path.lexists(transaction_root):
            return
        # Nothing is looked at or moved through a link or junction: rescuing
        # from a linked trash would pull another directory's files in. The
        # shared .smtx parent first, or all of these would look like real
        # directories inside wherever it points.
        _ensure_transaction_parent(transaction_root)
        _ensure_transaction_dirs_not_linked(transaction_root)
        if status == STORAGE_MIGRATION_STATUS_FAILED:
            backup_root = transaction_root / "backup"
            if os.path.lexists(backup_root) and any(backup_root.iterdir()):
                return
        if status == STORAGE_MIGRATION_STATUS_COMPLETED and _backups_written_since_moved(payload, transaction_root):
            logger.warning("Kept a transaction whose backup was written to after the move: %s", transaction_root)
            return
        if status == STORAGE_MIGRATION_STATUS_COMPLETED:
            # Only a v1 catch-up moves anything into a completed checkpoint's
            # trash: the new root's empty scaffolding, which may have received
            # a file before the process stopped. That goes back first; if it
            # cannot, the transaction stays.
            trash_root = transaction_root / "trash"
            target_root = normalize_runtime_root(raw_target_root)
            rescues = []
            for entry_name in _recovery_entries():
                _require_recovery_parents(entry_name, trash_root)
                trashed = trash_root / entry_name
                if _path_is_absent(trashed):
                    continue
                _require_recovery_directory(trashed)
                if not _tree_has_user_file(trashed):
                    continue
                _require_recovery_parents(entry_name, target_root)
                rescues.append((entry_name, trashed))
            for entry_name, trashed in rescues:
                _require_recovery_directory(trashed)
                ensure_entry_parents(target_root, entry_name)
                if not _rescue_from_trash(trashed, target_root / entry_name):
                    logger.warning("Kept a transaction holding user data: %s", trashed)
                    return
        if _may_discard_staged_work(transaction_root, payload.get("source_root")):
            _remove_transaction(transaction_root)
    except Exception as exc:
        logger.warning("Failed to remove leftover storage migration transaction: %s", exc)


def _source_matches_checkpoint(
    payload: dict[str, Any], source_root: Path, name: str, *,
    require_manifest: bool = False,
) -> bool:
    _require_recovery_parents(name, source_root)
    entry = source_root / name
    if not os.path.lexists(entry):
        return False
    copied = payload.get("copied_entries")
    proof = copied.get(name) if isinstance(copied, dict) else None
    expected = proof.get("source_manifest") if isinstance(proof, dict) else None
    if not isinstance(expected, dict):
        staged = payload.get("staged_source_manifests")
        expected = staged.get(name) if isinstance(staged, dict) else None
    if not isinstance(expected, dict):
        return not require_manifest  # Preserve legacy existence-only preflight.
    return _matches_source_manifest(entry, expected, stable=require_manifest)


def _matches_source_manifest(entry: Path, expected: dict, *, stable: bool) -> bool:
    try:
        # A sync can change an already hashed file while another is being
        # read. At disposal only, bind that one read to a stable inventory.
        before = _metadata_fingerprint(entry) if stable else None
        actual = _snapshot_path(entry)
        if before is not None and _metadata_fingerprint(entry) != before:
            return False
    except (StorageMigrationError, OSError):
        return False
    return actual == expected


def _may_discard_staged_work(transaction_root: Path, source_root: Path | str | None) -> bool:
    """A failed or unfinished copy can be the last original, even before its receipt lands."""
    stage_root = transaction_root / "stage"
    try:
        _ensure_transaction_parent(transaction_root)
        _require_recovery_directory(transaction_root)
        _require_recovery_directory(stage_root)
        for name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
            _require_recovery_parents(name, stage_root)
            staged = stage_root / name
            if _path_is_absent(staged):
                continue
            _require_recovery_directory(staged)
            if not any(staged.iterdir()):
                continue
            if not source_root or not Path(source_root).is_absolute():
                return False
            source = Path(source_root)
            _require_recovery_parents(name, source)
            before = _metadata_fingerprint(staged)
            if not _matches_source_manifest(source / name, _snapshot_path(staged), stable=True):
                return False
            if _metadata_fingerprint(staged) != before:
                return False
    except (StorageMigrationError, OSError, ValueError, TypeError):
        return False
    return True


def _transaction_entries_diverged_from_source(
    *,
    payload: dict[str, Any],
    source_root: Path,
    transaction_root: Path,
) -> list[str]:
    """Entries this transaction published or staged that the source no
    longer holds as they were copied: gone, or changed since (a file inside
    removed or edited). The checkpoint records each entry's source manifest
    once staged, so this is a comparison, not a guess."""
    entries = [str(entry) for entry in payload.get("published_entries") or []]
    entries.append(str(payload.get("publishing_entry") or ""))
    # Staged entries are recorded once staged; the listing adds the one whose
    # record may not have landed yet.
    staged_records = payload.get("staged_source_manifests")
    if isinstance(staged_records, dict):
        entries.extend(str(name) for name, manifest in staged_records.items() if isinstance(manifest, dict))
    stage_root = transaction_root / "stage"
    if os.path.lexists(stage_root):
        try:
            listed = {child.name for child in stage_root.iterdir()}
            entries.extend(listed)
            for entry_name in _recovery_entries():
                if "/" not in entry_name or entry_name.split("/")[0] not in listed:
                    continue
                _require_recovery_parents(entry_name, stage_root)
                if not _path_is_absent(stage_root / entry_name):
                    entries.append(entry_name)
        except OSError as exc:
            # Cannot tell what the stage holds; it may be the only copy left.
            raise StorageMigrationError(
                "migration_stage_unreadable",
                f"迁移事务的暂存目录无法读取，迁移未完成，已保留目标与事务目录，可以读取后会继续处理: {stage_root}",
            ) from exc
    return [
        name for name in dict.fromkeys(entries)
        if _is_recoverable_runtime_entry(name) and not _source_matches_checkpoint(payload, source_root, name)
    ]


def _ensure_transaction_parent(transaction_root: Path) -> None:
    parent = transaction_root.parent
    if not os.path.lexists(parent):
        return
    # ``mkdir(parents=True)`` would follow a link or junction here and stage
    # the migration somewhere else entirely.
    kind, _parent_stat = _classify_no_follow(parent)
    if kind != "dir":
        raise StorageMigrationError(
            "target_special_file_unsupported",
            f"迁移事务目录不是普通目录: {parent}",
        )


def _entry_exists(path: Path) -> bool:
    """Whether ``path`` exists; a lookup that fails for another reason raises.

    ``os.path.lexists`` answers ``False`` then too (a parent without access,
    a locked volume), which would quietly leave the entry out of a migration.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise StorageMigrationError(
            "manifest_read_failed",
            f"无法确认迁移条目是否存在，已停止迁移: {path}",
        ) from exc
    return True


def _is_empty_file(path: Path) -> bool:
    """Whether ``path`` is a file of no bytes; a link is not followed."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(status.st_mode) and status.st_size == 0


def _iter_existing_runtime_entries(
    root: Path, *, excluded: tuple[str, ...] = (),
) -> list[str]:
    return [
        name
        for name in migrated_runtime_entry_names(root)
        if name not in excluded and _entry_exists(root / name)
    ]


def _is_strict_schema_version(value: Any, expected: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


_LEGAL_HOST_STATE_AUTOSTART_GATES = frozenset({"none", "pending", "approved"})


def _parse_host_state_autostart_settings(
    host_state_path: Path,
) -> dict[str, dict[str, bool | None]] | None:
    if classify_entry_no_follow(host_state_path) != "file":
        return None
    try:
        payload = read_json(host_state_path)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if not _is_strict_schema_version(payload.get("schema_version"), 1):
        return None
    if not isinstance(payload.get("installs"), dict):
        return None
    plugins = payload.get("plugins")
    if not isinstance(plugins, dict):
        return None
    normalized: dict[str, dict[str, bool | None]] = {}
    for plugin_id, record in plugins.items():
        if not isinstance(plugin_id, str) or not plugin_id or not isinstance(record, dict):
            return None
        runtime = record.get("runtime")
        if not isinstance(runtime, dict):
            return None
        enabled = runtime.get("enabled")
        auto_start = runtime.get("auto_start")
        if enabled is not None and not isinstance(enabled, bool):
            return None
        if auto_start is not None and not isinstance(auto_start, bool):
            return None
        gate = runtime.get("autostart_gate")
        if not isinstance(gate, str) or gate not in _LEGAL_HOST_STATE_AUTOSTART_GATES:
            return None
        is_pending = gate == "pending"
        if enabled is None and auto_start is None and not is_pending:
            continue
        normalized[plugin_id] = {
            "enabled": enabled,
            "auto_start": auto_start,
            "autostart_approved": not is_pending,
        }
    return normalized


def _read_plugin_autostart_settings(
    root: Path,
    *,
    host_state_entries: Collection[str] | None = None,
) -> dict[str, dict[str, bool | None]] | None:
    """Read normalized ``{plugin_id: {enabled, auto_start, autostart_approved}}`` for ``root``.

    Prefers ``plugin_host_state*.json`` entries when present and falls back to legacy
    ``config/plugin_runtime_overrides.json`` + ``config/plugin_autostart_pending.json``
    when absent. Returns ``None`` (fail-closed) on any symlinked parent/file,
    unreadable/malformed schema, or disagreement across multiple host state files.
    """
    candidate_entries = (
        tuple(dict.fromkeys(host_state_entries))
        if host_state_entries
        else (_PLUGIN_HOST_STATE_ENTRY,)
    )
    parsed_host_states: list[dict[str, dict[str, bool | None]]] = []
    for entry_name in candidate_entries:
        if _has_linked_parent(root, entry_name):
            return None
        host_state_path = root / entry_name
        try:
            has_host_state = _entry_exists(host_state_path)
        except StorageMigrationError:
            return None
        if not has_host_state:
            continue
        parsed = _parse_host_state_autostart_settings(host_state_path)
        if parsed is None:
            return None
        parsed_host_states.append(parsed)
    if parsed_host_states:
        first = parsed_host_states[0]
        if any(other != first for other in parsed_host_states[1:]):
            return None
        return first

    overrides_entry, pending_entry = _PLUGIN_AUTOSTART_ENTRIES
    for name in _PLUGIN_AUTOSTART_ENTRIES:
        if _has_linked_parent(root, name):
            return None

    overrides: dict[str, dict[str, bool | None]] = {}
    overrides_path = root / overrides_entry
    try:
        has_overrides = _entry_exists(overrides_path)
    except StorageMigrationError:
        return None
    if has_overrides:
        if classify_entry_no_follow(overrides_path) != "file":
            return None
        try:
            raw_overrides = read_json(overrides_path)
        except Exception:
            return None
        if not isinstance(raw_overrides, dict):
            return None
        if "schema_version" in raw_overrides and not _is_strict_schema_version(
            raw_overrides["schema_version"], 1
        ):
            return None
        for plugin_id, value in raw_overrides.items():
            if plugin_id == "schema_version":
                continue
            if not isinstance(plugin_id, str) or not plugin_id:
                return None
            if isinstance(value, bool):
                overrides[plugin_id] = {"enabled": value, "auto_start": None}
            elif isinstance(value, dict):
                if not value or set(value.keys()) - {"enabled", "auto_start"}:
                    return None
                enabled = value.get("enabled")
                auto_start = value.get("auto_start")
                if "enabled" in value and not isinstance(enabled, bool):
                    return None
                if "auto_start" in value and not isinstance(auto_start, bool):
                    return None
                overrides[plugin_id] = {"enabled": enabled, "auto_start": auto_start}
            else:
                return None

    pending: set[str] = set()
    pending_path = root / pending_entry
    try:
        has_pending = _entry_exists(pending_path)
    except StorageMigrationError:
        return None
    if has_pending:
        if classify_entry_no_follow(pending_path) != "file":
            return None
        try:
            raw_pending = read_json(pending_path)
        except Exception:
            return None
        if not isinstance(raw_pending, dict):
            return None
        if "schema_version" in raw_pending and not _is_strict_schema_version(
            raw_pending["schema_version"], 1
        ):
            return None
        if not isinstance(raw_pending.get("pending"), list):
            return None
        for item in raw_pending["pending"]:
            if not isinstance(item, str) or not item.strip():
                return None
            pending.add(item.strip())

    normalized = {}
    for plugin_id in set(overrides) | pending:
        entry = overrides.get(plugin_id, {})
        normalized[plugin_id] = {
            "enabled": entry.get("enabled"),
            "auto_start": entry.get("auto_start"),
            "autostart_approved": plugin_id not in pending,
        }
    return normalized


def _plugin_autostart_settings_match(
    source_root: Path,
    target_root: Path,
    *,
    host_state_entries: Collection[str] = (),
) -> bool:
    source_settings = _read_plugin_autostart_settings(
        source_root,
        host_state_entries=host_state_entries or None,
    )
    target_candidates = (
        tuple(dict.fromkeys(host_state_entries))
        if host_state_entries
        else None
    )
    target_settings = _read_plugin_autostart_settings(
        target_root,
        host_state_entries=target_candidates,
    )
    if source_settings is None or target_settings is None:
        return False
    return source_settings == target_settings


def _is_ignorable_content_name(name: str) -> bool:
    # The same names the cloud-save probe skips: dot-named files (.DS_Store,
    # atomic-write temporaries, locks) and Python caches are never user data.
    return name.startswith(".") or name == "__pycache__"


def _published_copy_has_files_source_lost(published: Path, source: Path) -> bool:
    """Whether the published copy holds a file the source no longer has.

    Only names are compared (no file is read): an edited file is still in
    the source, newer than the copy, but a removed one would then exist only
    in the copy. Unreadable counts as lost -- it is no proof of the opposite.
    """
    published_kind = classify_entry_no_follow(published)
    if published_kind == "file":
        # Replaced by a directory (or anything else): those bytes are gone
        # from the source.
        return classify_entry_no_follow(source) != "file"
    if published_kind != "dir":
        return False
    try:
        for current, dirnames, filenames in os.walk(published, followlinks=False):
            relative = Path(current).relative_to(published)
            # Same name is not enough: a file replaced by a directory or a
            # link is gone from the source just the same.
            for names, kind in ((filenames, "file"), (dirnames, "dir")):
                for name in names:
                    if classify_entry_no_follow(source / relative / name) != kind:
                        return True
    except OSError:
        return True
    return False


def _tree_has_user_file(
    path: Path, *, allowed_dot_dirs: frozenset[str] = frozenset()
) -> bool:
    """Whether a directory holds a user file anywhere below it.

    Empty subdirectories (an interrupted download, scaffolding) do not count;
    a link does, and so does a tree that cannot be read. ``allowed_dot_dirs``
    whitelists specific top-level dot-directories directly under ``path``
    (such as Tier-3 ``.g``/``.v`` under ``.neko-plugin-installations/plugins``).
    """

    def _raise(error: OSError) -> None:
        raise error

    root_path = Path(path)
    try:
        for dirpath, dirnames, filenames in os.walk(root_path, onerror=_raise):
            if any(not _is_ignorable_content_name(name) for name in filenames):
                return True
            at_root = Path(dirpath) == root_path
            kept: list[str] = []
            for name in dirnames:
                if _is_ignorable_content_name(name) and not (at_root and name in allowed_dot_dirs):
                    continue
                if os.path.islink(os.path.join(dirpath, name)):
                    return True
                kept.append(name)
            dirnames[:] = kept
    except OSError:
        return True
    return False


def root_has_migrated_entry_content(root: Path, names: Any = MIGRATED_RUNTIME_ENTRY_NAMES) -> bool:
    """Whether any of ``names`` under ``root`` holds user data."""
    try:
        from utils.cloudsave_runtime._shared import TRANSACTIONAL_RUNTIME_ENTRY_PATTERNS as transactional_patterns
    except Exception:
        transactional_patterns = {}
    for entry_name in names:
        entry = root / entry_name
        try:
            if not os.path.lexists(entry):
                continue
            if entry.is_symlink() or not entry.is_dir():
                return True
        except OSError:
            return True
        if entry_name == "model_workshop":
            from utils.model_workshop_storage import model_workshop_has_user_content

            if model_workshop_has_user_content(entry):
                return True
            continue
        # As in the cloud-save probe, a dot-named transaction entry directly
        # under the entry (an interrupted update's backup) may be the only
        # copy of something, so it counts.
        pattern = transactional_patterns.get(entry_name)
        if pattern is not None:
            try:
                if any(pattern.fullmatch(child.name) for child in entry.iterdir()):
                    return True
            except OSError:
                return True
        allowed_dot_dirs = (
            frozenset({".g", ".v"}) if entry_name == _PLUGIN_EXEC_ENTRY else frozenset()
        )
        if _tree_has_user_file(entry, allowed_dot_dirs=allowed_dot_dirs):
            return True
    return False


def _has_recovery_only_content(root: Path, *, managed: Collection[str] | None = None) -> bool:
    if managed is None:
        managed = MIGRATED_RUNTIME_ENTRY_NAMES
    for name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
        if name in managed:
            continue
        if _has_linked_parent(root, name) or (
            _entry_exists(root / name) and root_has_migrated_entry_content(root, (name,))
        ):
            return True
    return False


def root_has_user_content(root: Path, *, config_manager) -> bool:
    """Whether the target has data that needs confirmation before migration."""
    return _root_has_reusable_content(root, config_manager=config_manager) or _has_recovery_only_content(root)


def _root_has_reusable_content(root: Path, *, config_manager) -> bool:
    """Only data this build handles can make a target authoritative."""
    try:
        from utils.cloudsave_runtime import LEGACY_RUNTIME_DIR_NAMES, runtime_root_has_user_content

        if runtime_root_has_user_content(root, config_manager=config_manager):
            return True
        # Only the entries the probe above does not know: it has its own
        # rules for config and theater defaults that must stay in force.
        extra = [name for name in migrated_runtime_entry_names(root) if name not in LEGACY_RUNTIME_DIR_NAMES]
        return root_has_migrated_entry_content(root, extra)
    except Exception:
        if not root.exists() or not root.is_dir():
            return False
        try:
            # Dot-named entries (such as the migration transaction directory)
            # are not user content, matching runtime_root_has_user_content.
            return any(not child.name.startswith(".") for child in root.iterdir())
        except OSError:
            return False


def _ensure_target_root_writable(target_root: Path) -> None:
    target_root.mkdir(parents=True, exist_ok=True)
    probe_parent = target_root if target_root.exists() else target_root.parent
    if not os.access(str(probe_parent), os.R_OK | os.W_OK | os.X_OK):
        raise StorageMigrationError("target_not_writable", "目标路径当前不可写，无法执行关闭后的迁移。")


def get_storage_migration_path(
    config_manager,
    *,
    anchor_root: Path | str | None = None,
) -> Path:
    normalized_anchor_root = normalize_runtime_root(
        anchor_root or resolve_anchor_root(config_manager)
    )
    return normalized_anchor_root / "state" / "storage_migration.json"


def load_storage_migration(
    config_manager,
    *,
    anchor_root: Path | str | None = None,
    default: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    migration_path = get_storage_migration_path(config_manager, anchor_root=anchor_root)
    try:
        payload = read_json(migration_path)
    except FileNotFoundError:
        return default
    except Exception as exc:
        logger.warning("Failed to read storage_migration checkpoint: %s", exc)
        return default

    if not isinstance(payload, dict):
        logger.warning("storage_migration payload is not a dict: %s", migration_path)
        return default

    return payload


def is_legacy_unproven_checkpoint(payload: dict[str, Any] | None) -> bool:
    """Whether a completed checkpoint predates per-entry copy evidence.

    v1 builds migrated without recording ``copied_entries``. Retained-root
    cleanup cannot demand evidence such a checkpoint never had.
    """
    if not isinstance(payload, dict):
        return False
    try:
        version = int(payload.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    return version < STORAGE_MIGRATION_VERSION


def is_storage_migration_pending(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False

    status = str(payload.get("status") or "").strip().lower()
    if status not in ACTIVE_STORAGE_MIGRATION_STATUSES:
        return False

    source_root = str(payload.get("source_root") or "").strip()
    target_root = str(payload.get("target_root") or "").strip()
    return bool(source_root and target_root)


def build_pending_storage_migration_payload(
    *,
    source_root: Path | str,
    target_root: Path | str,
    selection_source: str,
    backup_root: Path | str | None = None,
    confirmed_existing_target_content: bool = False,
    txid: str | None = None,
) -> dict[str, Any]:
    timestamp = _utc_now_iso()
    return {
        "version": STORAGE_MIGRATION_VERSION,
        "txid": str(txid or uuid.uuid4().hex),
        "status": STORAGE_MIGRATION_STATUS_PENDING,
        "source_root": str(normalize_runtime_root(source_root)),
        "target_root": str(normalize_runtime_root(target_root)),
        "selection_source": _normalize_selection_source(selection_source),
        "confirmed_existing_target_content": bool(confirmed_existing_target_content),
        "backup_root": _normalize_optional_path(backup_root),
        "copied_entries": {},
        "published_entries": [],
        "publishing_entry": "",
        "publishing_target_existed": False,
        "restoring_entries": [],
        "error_code": "",
        "error_message": "",
        "requested_at": timestamp,
        "started_at": "",
        "updated_at": timestamp,
    }


def save_storage_migration(
    config_manager,
    payload: dict[str, Any],
    *,
    anchor_root: Path | str | None = None,
    strict_dir_sync: bool = False,
) -> dict[str, Any]:
    migration_path = get_storage_migration_path(config_manager, anchor_root=anchor_root)
    atomic_write_json(migration_path, payload, ensure_ascii=False, indent=2, strict_dir_sync=strict_dir_sync)
    return payload


def _transaction_leftovers_path(config_manager, *, anchor_root: Path | str | None) -> Path:
    return get_storage_migration_path(config_manager, anchor_root=anchor_root).with_name(
        "storage_migration_leftovers.json"
    )


def _transaction_leftover_side_path(leftovers_path: Path, txid: str) -> Path:
    """Where a record goes while the shared list cannot be read (a lock)."""
    return leftovers_path.with_name(f"storage_migration_leftovers.{txid}.json")


def _write_transaction_leftover_side_record(leftovers_path: Path, entry: dict[str, str]) -> None:
    try:
        atomic_write_json(_transaction_leftover_side_path(leftovers_path, entry["txid"]), [entry])
    except Exception as exc:
        logger.warning("Failed to remember a leftover migration transaction: %s", exc)


def _put_aside_malformed_leftovers(leftovers_path: Path) -> bool:
    """Move an unusable list out of the way for a person to look at."""
    try:
        os.replace(leftovers_path, leftovers_path.with_name(f"{leftovers_path.name}.corrupt-{uuid.uuid4().hex[:12]}"))
    except OSError as exc:
        logger.warning("Failed to put aside unreadable leftover migration transactions: %s", exc)
        return False
    return True


def _transaction_leftover_side_paths(leftovers_path: Path) -> list[Path]:
    try:
        return sorted(leftovers_path.parent.glob("storage_migration_leftovers.*.json"))
    except OSError:
        return []


def _remember_transaction_leftover(config_manager, *, anchor_root: Path | str | None) -> None:
    """Note the transaction a finished checkpoint about to be dropped points at.

    A failed or completed checkpoint is the only record of its transaction
    id; its removal is retried on every start. Once the checkpoint is
    deleted (recovery from a failed migration) or replaced by a new one, a
    transaction that could not be removed yet (a file locked on Windows)
    would stay under the target's ``.smtx`` for good without this.
    """
    try:
        payload = load_storage_migration(config_manager, anchor_root=anchor_root)
    except Exception:
        return
    if not isinstance(payload, dict) or payload.get("accepted_existing_target") is True:
        return
    status = str(payload.get("status") or "").strip().lower()
    raw_target_root = str(payload.get("target_root") or "").strip()
    txid = str(payload.get("txid") or "").strip()
    if status not in {STORAGE_MIGRATION_STATUS_COMPLETED, STORAGE_MIGRATION_STATUS_FAILED}:
        return
    if not raw_target_root or not txid:
        return
    target_root = normalize_runtime_root(raw_target_root)
    try:
        transaction_root = _transaction_path(target_root, txid)
    except StorageMigrationError:
        return
    # Skipped only when the target can be reached and the transaction is
    # known to be gone; an unplugged target may well still hold it.
    if classify_entry_no_follow(target_root) == "dir" and _path_is_absent(transaction_root):
        return
    leftovers_path = _transaction_leftovers_path(config_manager, anchor_root=anchor_root)
    entry = {"status": status, "target_root": raw_target_root, "txid": txid}
    if payload.get("source_root"):
        entry["source_root"] = payload["source_root"]
    if isinstance(payload.get("backup_fingerprints"), dict) and payload["backup_fingerprints"]:
        entry["backup_fingerprints"] = dict(payload["backup_fingerprints"])
    try:
        entries = read_json(leftovers_path)
    except FileNotFoundError:
        entries = []
    except ValueError:
        # Not JSON: rewritten from scratch below, after the old content is
        # put aside for a person to look at.
        entries = None
    except Exception as exc:
        # Unreadable for now (locked by a scanner or a sync client): writing
        # the list would drop every earlier record, so this one goes to a
        # file of its own, merged in on the next start.
        logger.warning("Failed to read leftover migration transactions: %s", exc)
        _write_transaction_leftover_side_record(leftovers_path, entry)
        return
    if not isinstance(entries, list):
        if not _put_aside_malformed_leftovers(leftovers_path):
            _write_transaction_leftover_side_record(leftovers_path, entry)
            return
        entries = []
    if entry not in entries:
        entries.append(entry)
        try:
            atomic_write_json(leftovers_path, entries)
        except Exception as exc:
            # Readable but not replaceable (a scanner holding it open): the
            # checkpoint is about to go, so the record must land somewhere.
            logger.warning("Failed to update leftover migration transactions: %s", exc)
            _write_transaction_leftover_side_record(leftovers_path, entry)


def remove_remembered_transaction_leftovers(config_manager, *, anchor_root: Path | str | None) -> None:
    """Retry removing transactions whose checkpoints are gone, by the same rules."""
    leftovers_path = _transaction_leftovers_path(config_manager, anchor_root=anchor_root)
    try:
        entries = read_json(leftovers_path)
    except FileNotFoundError:
        entries = []
    except ValueError:
        entries = None
    except Exception as exc:
        logger.warning("Failed to read leftover migration transactions: %s", exc)
        return
    if not isinstance(entries, list):
        # Unusable: put aside, so the records beside it are still merged in
        # and the list can be written again.
        if not _put_aside_malformed_leftovers(leftovers_path):
            return
        entries = []
    # Records written beside the list while it could not be read.
    side_paths = []
    for side_path in _transaction_leftover_side_paths(leftovers_path):
        try:
            side_entries = read_json(side_path)
        except Exception as exc:
            logger.warning("Failed to read a leftover migration transaction: %s", exc)
            continue
        side_paths.append(side_path)
        if isinstance(side_entries, list):
            entries.extend(item for item in side_entries if item not in entries)
    if not entries and not side_paths:
        try:
            os.unlink(leftovers_path)
        except FileNotFoundError:
            pass
        except Exception as exc:
            logger.warning("Failed to update leftover migration transactions: %s", exc)
        return
    kept = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_target_root = str(entry.get("target_root") or "").strip()
        if not raw_target_root:
            continue
        target_root = normalize_runtime_root(raw_target_root)
        if classify_entry_no_follow(target_root) != "dir":
            # Out of reach (an unplugged drive, an offline share): the record
            # is the only way back to it once the target returns.
            kept.append(entry)
            continue
        _remove_completed_transaction_leftover(entry)
        try:
            still_there = not _path_is_absent(_transaction_path(target_root, str(entry.get("txid") or "")))
        except StorageMigrationError:
            still_there = False
        if still_there:
            kept.append(entry)
    try:
        if kept:
            atomic_write_json(leftovers_path, kept)
        else:
            os.unlink(leftovers_path)
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning("Failed to update leftover migration transactions: %s", exc)
        return
    # Only once the list holds what they carried.
    for side_path in side_paths:
        try:
            os.unlink(side_path)
        except FileNotFoundError:
            pass
        except Exception as exc:
            logger.warning("Failed to remove a merged leftover migration transaction: %s", exc)


def _require_stopped_model_workshops(*roots: Path) -> None:
    """Keep lifecycle probing below the service layer and errors path-free."""
    from utils.model_workshop_storage import (
        ModelWorkshopStorageError,
        assert_model_workshop_stopped,
    )

    for root in roots:
        try:
            assert_model_workshop_stopped(root)
        except ModelWorkshopStorageError as exc:
            raise StorageMigrationError(str(exc), str(exc)) from exc


def require_paired_model_workshop_roots(source: Path, target: Path, *, reuse_target: bool) -> None:
    # Full overwrite selects source entries; legacy/recovery reuse keeps
    # existing target entries. A target-only entry is kept in either mode.
    from_source = {
        name for name in _MODEL_WORKSHOP_ENTRIES
        if os.path.lexists(source / name) and not (reuse_target and os.path.lexists(target / name))
    }
    _require_paired_model_workshop_entries(source, target, from_source)


def _require_paired_model_workshop_entries(source: Path, target: Path, from_source: Collection[str]) -> None:
    """Keep the selected registry and model directories from the same root."""
    from utils.model_workshop_storage import model_workshop_has_user_content

    def owner(name):
        if name in from_source:
            return source
        return target if os.path.lexists(target / name) else None

    registry_root = owner("model_workshop")
    if registry_root is None or not any(
        model_workshop_has_user_content(root / "model_workshop") for root in (source, target)
    ):
        return
    if any(owner(name) not in (None, registry_root) for name in _MODEL_WORKSHOP_ENTRIES[1:]):
        raise StorageMigrationError("model_workshop_root_conflict", "model_workshop_root_conflict")


def _target_work_receipts(
    root: Path, *, published: Collection[str] = (),
) -> dict[str, dict[str, Any]]:
    """Bind target approval to the observed directory and its contents."""
    receipts = {}
    for name in _RECOVERY_ONLY_RUNTIME_ENTRY_NAMES:
        if name in published:
            continue
        path = root / name
        if not _is_migrated_runtime_entry(name) or _has_linked_parent(root, name) or _path_is_absent(path):
            continue
        info = _hobby_directory_info(path)
        identity = _hobby_identity(info)
        proof = _target_entry_proof(path)
        if not _same_hobby_directory(_hobby_directory_info(path), identity):
            raise StorageMigrationError("target_confirmation_required", "目标作品目录已变更，请重新确认。")
        receipts[name] = {"identity": identity, "proof": proof}
    return receipts


def target_work_revision(root: Path, *, receipts: dict | None = None) -> str:
    """Opaque preview revision for this destination, including an empty work inventory."""
    if receipts is None:
        receipts = _target_work_receipts(root)
    preview = [os.path.normcase(str(normalize_runtime_root(root))), receipts]
    return hashlib.sha256(json.dumps(preview, sort_keys=True).encode("utf-8")).hexdigest()


def create_pending_storage_migration(
    config_manager,
    *,
    source_root: Path | str,
    target_root: Path | str,
    selection_source: str,
    anchor_root: Path | str | None = None,
    backup_root: Path | str | None = None,
    confirmed_existing_target_content: bool = False,
    expected_work_revision: str | None = None,
) -> dict[str, Any]:
    from utils.root_state_lock import root_state_transaction

    # Recheck before even recording leftovers: a rejected scheduling attempt
    # must not leave a checkpoint or enter maintenance. Main quiescence is a
    # separate higher-layer responsibility, never a service import from utils.
    with root_state_transaction():
        _require_stopped_model_workshops(Path(source_root), Path(target_root))
        payload = build_pending_storage_migration_payload(
            source_root=source_root,
            target_root=target_root,
            selection_source=selection_source,
            backup_root=backup_root,
            confirmed_existing_target_content=confirmed_existing_target_content,
        )
        if confirmed_existing_target_content or expected_work_revision is not None:
            destination = Path(payload["target_root"])
            receipts = _target_work_receipts(destination)
            # Direct callers capture consent here. A UI supplies the exact
            # revision it displayed. Older clients can still use empty targets.
            if expected_work_revision is not None and (
                expected_work_revision or root_has_migrated_entry_content(destination, receipts)
            ) and expected_work_revision != target_work_revision(destination, receipts=receipts):
                raise StorageMigrationError(
                    "target_confirmation_required", "目标作品已变更，请刷新页面并重新选择目录后确认。",
                )
            # No confirmation dialog is needed for an empty preview, but that
            # absence must still hold when a legacy target is selected later.
            payload["confirmed_target_work"] = receipts
        # Recheck under the root lock. A new migration replaces the only
        # checkpoint the launcher can use to resume a previous handover.
        try:
            previous = read_json(get_storage_migration_path(config_manager, anchor_root=anchor_root))
        except FileNotFoundError:
            previous = None
        check_character_backup_handover(previous, source_root, config_manager=config_manager)
        source_identity = _character_backup_source_identity(Path(payload["source_root"]))
        if source_identity:
            payload["character_backup_source_identity"] = source_identity
        _remember_transaction_leftover(config_manager, anchor_root=anchor_root)
        return save_storage_migration(config_manager, payload, anchor_root=anchor_root)


def load_retained_cleanup_checkpoint(config_manager, *, anchor_root: Path) -> dict[str, Any]:
    """Never replace a locked or malformed checkpoint with a cleanup-only record."""
    migration_payload = load_storage_migration(config_manager, anchor_root=anchor_root)
    if migration_payload is not None:
        return migration_payload
    if not _path_is_absent(get_storage_migration_path(config_manager, anchor_root=anchor_root)):
        raise OSError("Cannot read storage migration checkpoint")
    return {}


def record_retained_root_removal_started(config_manager, *, anchor_root: Path) -> None:
    """Record intent before removing regenerable entries, not proof of deletion."""
    migration_payload = load_retained_cleanup_checkpoint(config_manager, anchor_root=anchor_root)
    updated_payload = dict(migration_payload)
    updated_payload["retained_root_removal_started_at"] = _utc_now_iso()
    updated_payload.pop("retained_root_removed_at", None)
    source = migration_payload.get("retained_source_root") or migration_payload.get("source_root")
    if source and not character_backup_source_matches(migration_payload, source):
        raise OSError("Character backup source changed before removal")
    save_storage_migration(config_manager, updated_payload, anchor_root=anchor_root, strict_dir_sync=True)


def record_retained_root_removed(config_manager, *, anchor_root: Path) -> None:
    """Only a successful rmdir authorizes reconciliation of a missing source."""
    checkpoint = load_retained_cleanup_checkpoint(config_manager, anchor_root=anchor_root)
    if not checkpoint.get("retained_root_removal_started_at"):
        raise OSError("Missing retained root removal intent")
    checkpoint["retained_root_removed_at"] = _utc_now_iso()
    save_storage_migration(config_manager, checkpoint, anchor_root=anchor_root, strict_dir_sync=True)


def clear_retained_root_removal_started(
    config_manager, *, anchor_root: Path, character_backup_pending: bool = False,
) -> None:
    """Withdraw the root-removal record when the root turned out to stay."""
    migration_payload = load_retained_cleanup_checkpoint(config_manager, anchor_root=anchor_root)
    updated_payload = dict(migration_payload)
    updated_payload.pop("retained_root_removed_at", None)
    if migration_payload.get("retained_root_removal_started_at"):
        updated_payload["retained_root_removal_started_at"] = ""
    if character_backup_pending and migration_payload.get("character_backup_source_identity"):
        # Keep a late backup pending even if the old disk goes offline before
        # the next launcher retry. Never grant an unverified source an identity.
        updated_payload["character_backup_handover_pending"] = True
    if updated_payload != migration_payload:
        save_storage_migration(config_manager, updated_payload, anchor_root=anchor_root, strict_dir_sync=True)


def _remove_witnessed_root(checkpoint: dict[str, Any], root: Path, witness: Path) -> bool:
    """Keep a way to restore the original witness if the last rmdir loses a race."""
    directory_fd = None
    file_id = None
    try:
        if os.name == "nt":
            file_id = _windows_file_id(root)
        else:
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if not _retire_character_backup_witness(checkpoint, root):
            return False
        try:
            root.rmdir()
            return True
        except FileNotFoundError:
            raise
        except OSError:
            if has_retained_character_backups(root):
                # Never give a replacement directory the original token.
                if directory_fd is not None:
                    os.mkdir(witness.name, mode=0o700, dir_fd=directory_fd)
                    os.fsync(directory_fd)
                elif file_id and file_id == _windows_file_id(root):
                    witness.mkdir(mode=0o700)
                    _fsync_directory(root)
            return False
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def record_retained_cleanup_completed(config_manager, *, anchor_root: Path, retained_root: str) -> bool:
    """Record completion, or keep the handover pending if a backup arrived."""
    from utils.root_state_lock import root_state_transaction

    checkpoint = load_retained_cleanup_checkpoint(config_manager, anchor_root=anchor_root)
    root = Path(retained_root)
    witness = _character_backup_witness(checkpoint, root)
    removed = bool(checkpoint.get("retained_root_removed_at"))

    def keep_pending() -> bool:
        clear_retained_root_removal_started(config_manager, anchor_root=anchor_root, character_backup_pending=True)
        return False

    if not removed:
        if not character_backup_source_matches(checkpoint, root) or _probe_character_backups(root) is not False:
            return keep_pending()
        if witness is not None:
            # Keep the transfer pending across the final rmdir. If directory
            # sync fails after replace, the witness is still valid on retry.
            checkpoint["character_backup_handover_pending"] = True
            save_storage_migration(config_manager, checkpoint, anchor_root=anchor_root, strict_dir_sync=True)
            if not character_backup_source_matches(checkpoint, root) or _probe_character_backups(root) is not False:
                return keep_pending()
            if checkpoint.get("retained_root_removal_started_at") and not paths_equal(root, anchor_root):
                removed = _remove_witnessed_root(checkpoint, root, witness)
                if removed:
                    record_retained_root_removed(config_manager, anchor_root=anchor_root)
                elif _probe_character_backups(root) is not False:
                    return keep_pending()
            else:
                _retire_character_backup_witness(checkpoint, root)

    updated_payload = dict(checkpoint)
    updated_payload["backup_root"] = ""
    updated_payload["retained_source_root"] = ""
    updated_payload["retained_source_mode"] = "cleaned"
    updated_payload.pop("retained_root_removal_started_at", None)
    updated_payload.pop("retained_root_removed_at", None)
    updated_payload.pop("character_backup_handover_pending", None)
    updated_payload.pop("character_backup_source_identity", None)
    updated_payload.pop("retained_cleanup_verified_at", None)
    updated_payload["updated_at"] = _utc_now_iso()
    updated_payload["cleanup_completed_at"] = _utc_now_iso()
    save_storage_migration(config_manager, updated_payload, anchor_root=anchor_root)

    # Best effort: the cleanup itself is done, a flag that did not land must
    # not turn it into a failure.
    try:
        with root_state_transaction():
            root_state = config_manager.load_root_state()
            if isinstance(root_state, dict):
                updated_root_state = dict(root_state)
                updated_root_state["legacy_cleanup_pending"] = False
                if paths_equal(updated_root_state.get("last_migration_backup") or "", retained_root):
                    updated_root_state["last_migration_backup"] = ""
                config_manager.save_root_state(updated_root_state)
    except Exception as exc:
        logger.warning("Failed to clear the pending cleanup in root_state: %s", exc)
    return True


def _retained_root_holds_no_migrated_entries(retained_root: Path, *, checkpoint: dict[str, Any]) -> bool:
    """Whether the retained root is known to hold nothing left to clean up.

    Not knowing counts as holding something: a retained root that cannot be
    reached or listed may still hold data.
    """
    try:
        retained_stat = os.lstat(retained_root)
    except FileNotFoundError:
        # A failed rmdir followed by an unmount also leaves the parent
        # accessible. An intent alone cannot prove removal.
        if not checkpoint.get("retained_root_removed_at"):
            return False
        # Removed, not out of reach: an unplugged drive or an offline share
        # takes the parent directory with it.
        try:
            return stat.S_ISDIR(os.stat(retained_root.parent).st_mode)
        except OSError:
            return False
    except OSError:
        return False
    if not stat.S_ISDIR(retained_stat.st_mode) or _stat_is_reparse(retained_stat):
        return False
    # A root that still exists must be the original, even if removal began.
    if not character_backup_source_matches(checkpoint, retained_root):
        return False
    if has_retained_character_backups(retained_root):
        return False
    try:
        with os.scandir(retained_root) as iterator:
            names = [child.name for child in iterator]
    except OSError:
        return False
    if any(_is_migrated_runtime_entry(name) or private_cleanup_entry_name(name) is not None for name in names):
        return False
    return all(
        _path_is_absent(retained_root / entry_name)
        for entry_name in MIGRATED_RUNTIME_ENTRY_NAMES
        if "/" in entry_name
    )


def reconcile_finished_retained_cleanup(config_manager, *, anchor_root: Path | str) -> str:
    """Record a retained-root cleanup that finished without being recorded.

    The cleanup deletes first and records afterwards; a failed final write
    (a full or read-only disk) leaves the checkpoint pointing at a retained
    root with nothing left to clean, and every later cleanup request finds
    nothing to do. Returns the retained root it recorded as cleaned, or "".
    """
    normalized_anchor_root = normalize_runtime_root(anchor_root)
    payload = load_storage_migration(config_manager, anchor_root=normalized_anchor_root)
    if not isinstance(payload, dict) or is_storage_migration_pending(payload):
        return ""
    # An empty source says nothing about the transaction the user kept.
    if payload.get("accepted_existing_target") is True:
        return ""
    if str(payload.get("status") or "").strip() != STORAGE_MIGRATION_STATUS_COMPLETED:
        return ""
    if str(payload.get("retained_source_mode") or "").strip() == "cleaned":
        return ""
    retained_root = str(
        payload.get("retained_source_root")
        or payload.get("backup_root")
        or payload.get("source_root")
        or ""
    ).strip()
    if not retained_root:
        return ""
    current_root = str(getattr(config_manager, "app_docs_dir", "") or "").strip()
    if current_root and paths_equal(normalize_runtime_root(retained_root), normalize_runtime_root(current_root)):
        return ""
    if not _retained_root_holds_no_migrated_entries(normalize_runtime_root(retained_root), checkpoint=payload):
        return ""
    if not record_retained_cleanup_completed(
        config_manager,
        anchor_root=normalized_anchor_root,
        retained_root=retained_root,
    ):
        return ""
    return retained_root


def _rescue_from_trash(trashed: Path, target_entry: Path) -> bool:
    """Put user data found in the trash back next to where it came from.

    Under its own name when that is free; otherwise beside it as
    ``<name>.neko-kept-<12 hex>``. ``False`` when neither worked and it stays
    in the trash, which must then be kept.
    """
    for destination in (
        target_entry,
        target_entry.with_name(f"{target_entry.name}.neko-kept-{uuid.uuid4().hex[:12]}"),
    ):
        try:
            _publish_without_overwrite(trashed, destination)
        except OSError as exc:
            logger.warning("Could not put %s back at %s: %s", trashed, destination, exc)
            continue
        if destination != target_entry:
            logger.warning("Kept data that arrived during the v1 catch-up at %s", destination)
        return True
    return False


def catch_up_v1_migration(config_manager, *, anchor_root: Path | str) -> list[str]:
    """Copy over what a completed v1 migration never knew about.

    v1 builds migrated only ``V1_MIGRATED_RUNTIME_ENTRY_NAMES``. Entries added
    since (pngtuber, watch_together, ...) stayed in the old root while the app
    moved on to the new one, so to the user they were gone. Each is staged,
    checked and published without overwriting, as a migration does, and its
    copy evidence lets cleanup remove the old copy.

    The app creates some of these directories empty at every start, so an
    entry the new root holds without a single user file is only scaffolding:
    it goes to the transaction's trash and the old data takes its place. One
    with real data there is left alone on both sides and recorded in
    ``v1_catch_up_skipped``, for the storage page to point the user at.

    Runs once; an attempt stopped midway is safe to repeat (what was already
    published is found in the new root and left alone). Returns the entries
    copied.
    """
    normalized_anchor_root = normalize_runtime_root(anchor_root)
    payload = load_storage_migration(config_manager, anchor_root=normalized_anchor_root)
    if not isinstance(payload, dict) or is_storage_migration_pending(payload):
        return []
    if str(payload.get("status") or "").strip() != STORAGE_MIGRATION_STATUS_COMPLETED:
        return []
    if not is_legacy_unproven_checkpoint(payload) or str(payload.get("v1_catch_up_completed_at") or "").strip():
        return []
    if str(payload.get("retained_source_mode") or "").strip() == "cleaned":
        return []
    raw_source = str(
        payload.get("retained_source_root") or payload.get("backup_root") or payload.get("source_root") or ""
    ).strip()
    raw_target = str(payload.get("target_root") or "").strip()
    if not raw_source or not raw_target:
        return []
    source_root = normalize_runtime_root(raw_source)
    target_root = normalize_runtime_root(raw_target)
    if paths_equal(source_root, target_root) or _path_contains(source_root, target_root) or _path_contains(
        target_root, source_root
    ):
        return []
    # Only into the root the app really runs on now.
    committed_policy = load_storage_policy(config_manager)
    selected_root = str(committed_policy.get("selected_root") or "").strip() if isinstance(committed_policy, dict) else ""
    if not selected_root or not paths_equal(normalize_runtime_root(selected_root), target_root):
        return []
    # Out of reach now (an unplugged drive): try again on a later launch.
    if classify_entry_no_follow(source_root) != "dir" or classify_entry_no_follow(target_root) != "dir":
        return []

    copied_entries = dict(copy_evidence_entries(payload.get("copied_entries")))
    candidates = [
        entry_name
        for entry_name in _V1_CATCH_UP_ENTRIES
        if entry_name not in copied_entries
        and entry_parents_are_real_directories(source_root, entry_name)
        and _entry_exists(source_root / entry_name)
    ]
    copied: list[str] = []
    skipped: list[str] = []
    copied_source_fingerprints: dict[str, str] = {}
    copied_target_fingerprints: dict[str, str] = {}
    # Set when user data could not be put anywhere but the transaction.
    keep_transaction = False
    if candidates:
        # An earlier attempt's transaction may still hold user data its
        # rescue could not put back; replacing the id would lose track of it.
        _remember_transaction_leftover(config_manager, anchor_root=normalized_anchor_root)
        # Recorded first, so a stopped attempt's stage is found and removed
        # as a finished checkpoint's transaction leftover.
        txid = uuid.uuid4().hex
        payload = _persist_migration_payload(config_manager, payload, anchor_root=normalized_anchor_root, txid=txid)
        transaction_root = _transaction_path(target_root, txid)
        _ensure_transaction_parent(transaction_root)
        stage_root = transaction_root / "stage"
        try:
            for entry_name in candidates:
                target_entry = target_root / entry_name
                replaces_scaffold = os.path.lexists(target_entry)
                if replaces_scaffold and (
                    classify_entry_no_follow(target_entry) != "dir" or _tree_has_user_file(target_entry)
                ):
                    skipped.append(entry_name)
                    continue
                source_entry = source_root / entry_name
                fingerprint = _metadata_fingerprint(source_entry)
                staged_entry = stage_root / entry_name
                source_manifest, widened = _copy_and_verify_entry(source_entry, staged_entry)
                if _metadata_fingerprint(source_entry) != fingerprint:
                    raise StorageMigrationError(
                        "verification_failed",
                        f"补迁旧版本未迁移的数据时校验失败，已停止，原数据未受影响：{entry_name}。",
                    )
                ensure_entry_parents(target_root, entry_name)
                scaffold_in_trash = transaction_root / "trash" / entry_name
                if replaces_scaffold:
                    # Copied and verified first, so a failed copy never
                    # leaves the new root without the directory.
                    (transaction_root / "trash").mkdir(exist_ok=True)
                    ensure_entry_parents(transaction_root / "trash", entry_name)
                    _move_entry_keeping_mode(target_entry, scaffold_in_trash)
                    # Checked again now that nothing can write into it: a file
                    # that arrived since makes it the new root's own data.
                    if _tree_has_user_file(scaffold_in_trash):
                        skipped.append(entry_name)
                        if not _rescue_from_trash(scaffold_in_trash, target_entry):
                            keep_transaction = True
                        continue
                staged_fingerprint = _metadata_fingerprint(staged_entry, across_move=True)
                try:
                    _publish_without_overwrite(staged_entry, target_entry)
                except FileExistsError:
                    # Appeared meanwhile: the new root's own, left alone.
                    skipped.append(entry_name)
                    continue
                except BaseException:
                    if replaces_scaffold:
                        with suppress(OSError):
                            _publish_without_overwrite(scaffold_in_trash, target_entry)
                    raise
                if _metadata_fingerprint(target_entry, across_move=True) != staged_fingerprint:
                    # Written to the moment it went live: no proof of the copy,
                    # so the old copy stays.
                    for relative_dir, original_mode in widened:
                        with suppress(OSError):
                            os.chmod(target_entry / relative_dir, original_mode)
                    skipped.append(entry_name)
                    continue
                for relative_dir, original_mode in widened:
                    os.chmod(target_entry / relative_dir, original_mode)
                # The verified staged copy itself was moved into place.
                target_manifest = source_manifest
                copied_entries[entry_name] = {
                    "source_manifest": source_manifest,
                    "target_manifest": target_manifest,
                    "transaction": txid,
                }
                payload = _persist_migration_payload(
                    config_manager,
                    payload,
                    anchor_root=normalized_anchor_root,
                    copied_entries=dict(copied_entries),
                )
                copied.append(entry_name)
                copied_source_fingerprints[entry_name] = fingerprint
                copied_target_fingerprints[entry_name] = _metadata_fingerprint(target_entry, across_move=True)
        finally:
            if keep_transaction or not _may_discard_staged_work(transaction_root, source_root):
                # The next launch retries recovery with the recorded transaction id.
                logger.warning("v1 catch-up retained user data in %s", transaction_root)
            else:
                try:
                    _remove_transaction(transaction_root)
                except Exception as exc:
                    logger.warning("Failed to remove the v1 catch-up transaction: %s", exc)
    # Copied earlier, then changed while later entries were copied -- in the
    # old root (the new root holds an older copy) or in the new one (the
    # recorded target manifest no longer describes it): not proof, so the
    # old data is named instead.
    for entry_name in list(copied):
        try:
            unchanged = _metadata_fingerprint(source_root / entry_name) == copied_source_fingerprints[entry_name] and (
                _metadata_fingerprint(target_root / entry_name, across_move=True)
                == copied_target_fingerprints[entry_name]
            )
        except StorageMigrationError:
            unchanged = False
        if not unchanged:
            copied.remove(entry_name)
            copied_entries.pop(entry_name, None)
            skipped.append(entry_name)
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                copied_entries=dict(copied_entries),
            )
    # One that turned up in the old root meanwhile (a sync client) would
    # otherwise be neither copied nor named; the next launch takes it.
    turned_up = [
        entry_name
        for entry_name in _V1_CATCH_UP_ENTRIES
        if entry_name not in copied_entries
        and entry_name not in skipped
        and entry_name not in candidates
        and _entry_exists(source_root / entry_name)
    ]
    if turned_up:
        _persist_migration_payload(
            config_manager,
            payload,
            anchor_root=normalized_anchor_root,
            v1_catch_up_skipped=skipped,
        )
        return copied
    _persist_migration_payload(
        config_manager,
        payload,
        anchor_root=normalized_anchor_root,
        v1_catch_up_completed_at=_utc_now_iso(),
        v1_catch_up_skipped=skipped,
    )
    return copied


def v1_catch_up_unfinished_entries(payload: dict[str, Any] | None) -> list[str]:
    """Entries a v1 checkpoint's catch-up has not handled yet.

    Until it completes, every entry v1 did not know may still be waiting in
    the old root: cleanup reports them rather than treating the root as
    done, which would also end the catch-up for good.
    """
    if not isinstance(payload, dict) or not is_legacy_unproven_checkpoint(payload):
        return []
    if str(payload.get("v1_catch_up_completed_at") or "").strip():
        return []
    return list(_V1_CATCH_UP_ENTRIES)


def v1_catch_up_skipped_entries(payload: dict[str, Any] | None) -> list[str]:
    """Entries the v1 catch-up left in the old root: the new root had its own."""
    if not isinstance(payload, dict):
        return []
    return [
        str(entry_name)
        for entry_name in payload.get("v1_catch_up_skipped") or []
        if str(entry_name) in MIGRATED_RUNTIME_ENTRY_NAMES
    ]


def can_accept_paused_migration_target(payload: dict[str, Any] | None) -> bool:
    """Whether this checkpoint can be finalized using the target as it stands."""
    return bool(
        is_storage_migration_pending(payload)
        and payload.get("status") == STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED
        and str(payload.get("error_code") or "") in _TARGET_ACCEPTANCE_ERRORS
        and re.fullmatch(r"[0-9a-f]{12,64}", str(payload.get("txid") or ""))
    )


def migration_transaction_root(payload: dict[str, Any]) -> str:
    """Return the same native path used by recovery for a valid checkpoint."""
    target = str(payload.get("target_root") or "").strip()
    txid = str(payload.get("txid") or "")
    if not target or not re.fullmatch(r"[0-9a-f]{12,64}", txid):
        return ""
    return str(_transaction_path(Path(target), txid))


def _set_accepted_target_root_state(
    config_manager, *, source_root: str, target_root: str, restart_required: bool,
) -> None:
    from utils.cloudsave_runtime import ROOT_MODE_MAINTENANCE_READONLY, ROOT_MODE_NORMAL, set_root_mode

    # The live process still has the old root open. Only the launcher can
    # rebind to the target and enable writes there.
    if restart_required:
        set_root_mode(
            config_manager,
            ROOT_MODE_MAINTENANCE_READONLY,
            last_migration_source=target_root,
            last_migration_result=f"restart_rebind:{target_root}",
            last_migration_backup="",
            legacy_cleanup_pending=False,
        )
        return
    set_root_mode(
        config_manager,
        ROOT_MODE_NORMAL,
        current_root=target_root,
        last_known_good_root=target_root,
        last_migration_source=source_root,
        last_migration_result=f"completed:{target_root}",
        last_migration_backup="",
        legacy_cleanup_pending=False,
    )


def _recover_completed_accepted_target(config_manager, *, anchor_root: Path) -> None:
    """Repair the old crash window between checkpoint completion and root-state update."""
    from utils.cloudsave_runtime import ROOT_MODE_DEFERRED_INIT
    from utils.root_state_lock import root_state_transaction

    with root_state_transaction():
        state = config_manager.load_root_state()
        if state.get("mode") != ROOT_MODE_DEFERRED_INIT:
            return
        checkpoint = load_storage_migration(config_manager, anchor_root=anchor_root) or {}
        if (
            checkpoint.get("status") != STORAGE_MIGRATION_STATUS_COMPLETED
            or checkpoint.get("accepted_existing_target") is not True
            or not checkpoint.get("source_root")
            or not migration_transaction_root(checkpoint)
        ):
            return

        # A completed checkpoint may outlive this selection. Never rewrite
        # policy, revive an offline target or release another instance's fence.
        policy = load_storage_policy(config_manager) or {}
        source, target = checkpoint["source_root"], checkpoint["target_root"]
        if (
            not policy.get("first_run_completed")
            or not policy.get("selected_root")
            or not paths_equal(policy["selected_root"], target)
            or (policy.get("anchor_root") and not paths_equal(policy["anchor_root"], anchor_root))
            or not any(paths_equal(config_manager.app_docs_dir, root) for root in (source, target))
            or classify_entry_no_follow(Path(target)) != "dir"
            or not is_runtime_root_available(target)
        ):
            return
        _set_accepted_target_root_state(
            config_manager, source_root=source, target_root=target, restart_required=False,
        )


def accept_paused_migration_target(
    config_manager, *, anchor_root: Path, txid: str, restart_required: bool = True,
) -> dict[str, Any]:
    """Commit a confirmed target without publishing or deleting any transaction data."""
    from utils.root_state_lock import root_state_transaction

    with root_state_transaction():
        payload = load_storage_migration(config_manager, anchor_root=anchor_root)
        if not can_accept_paused_migration_target(payload) or payload.get("txid") != txid:
            raise StorageMigrationError("migration_accept_target_unavailable", "The paused migration has changed.")
        if (
            classify_entry_no_follow(Path(payload["target_root"])) != "dir"
            or not is_runtime_root_available(payload["target_root"])
        ):
            raise StorageMigrationError("selected_root_unavailable", "The migration target is unavailable.")
        target_root = validate_selected_root(
            config_manager,
            payload["target_root"],
            anchor_root=anchor_root,
            # The custom folder picker already normalized and resolved this root.
            selection_source=POLICY_SELECTION_SOURCE_RECOVERED,
        )
        if not paths_equal(target_root, payload["target_root"]):
            raise StorageMigrationError("selected_root_unavailable", "The migration target changed.")
        retained_transaction_root = _transaction_path(target_root, txid)

        # Persist the user's decision before touching the policy. If the process
        # stops between the two writes, startup finishes this decision instead
        # of retrying the old copy or rollback.
        if payload.get("accepted_existing_target") is not True:
            payload = _persist_migration_payload(
                config_manager, payload, anchor_root=anchor_root,
                accepted_existing_target=True,
            )
        policy = save_storage_policy(
            config_manager,
            selected_root=target_root,
            selection_source=POLICY_SELECTION_SOURCE_RECOVERED,
            anchor_root=anchor_root,
        )
        # Completion is the last write. If updating root_state fails, the
        # persisted decision is still pending and startup can retry it.
        _set_accepted_target_root_state(
            config_manager, source_root=payload["source_root"], target_root=str(target_root),
            restart_required=restart_required,
        )
        completed_at = _utc_now_iso()
        completed = _persist_migration_payload(
            config_manager, payload, anchor_root=anchor_root,
            status=STORAGE_MIGRATION_STATUS_COMPLETED,
            version=STORAGE_MIGRATION_VERSION,
            target_root=str(target_root),
            copied_entries={},
            backup_root="",
            retained_source_root="",
            retained_source_mode="",
            retained_transaction_root=str(retained_transaction_root),
            error_code="",
            error_message="",
            committed_at=completed_at,
            completed_at=completed_at,
        )
        return {
            "attempted": True,
            "completed": True,
            "payload": completed,
            "policy": policy,
            "source_root": completed["source_root"],
            "target_root": str(target_root),
            "anchor_root": str(anchor_root),
        }


def run_pending_storage_migration(
    config_manager,
    *,
    anchor_root: Path | str | None = None,
) -> dict[str, Any]:
    normalized_anchor_root = normalize_runtime_root(
        anchor_root or resolve_anchor_root(config_manager)
    )
    if hasattr(config_manager, "anchor_root"):
        config_manager.anchor_root = normalized_anchor_root

    migration_payload = load_storage_migration(
        config_manager,
        anchor_root=normalized_anchor_root,
    )
    if can_accept_paused_migration_target(migration_payload) and migration_payload.get("accepted_existing_target") is True:
        try:
            return accept_paused_migration_target(
                config_manager, anchor_root=normalized_anchor_root, txid=migration_payload["txid"],
                restart_required=False,
            )
        except Exception as exc:
            logger.warning("Failed to finish accepting the paused migration target: %s", exc)
            return {
                "attempted": True,
                "completed": False,
                "payload": migration_payload,
                "error_code": migration_payload["error_code"],
                "error_message": migration_payload.get("error_message", ""),
                "anchor_root": str(normalized_anchor_root),
            }
    try:
        remove_remembered_transaction_leftovers(config_manager, anchor_root=normalized_anchor_root)
    except Exception as exc:
        logger.warning("Failed to retry removing leftover migration transactions: %s", exc)
    if not is_storage_migration_pending(migration_payload):
        if (migration_payload or {}).get("accepted_existing_target") is True:
            try:
                _recover_completed_accepted_target(config_manager, anchor_root=normalized_anchor_root)
            except Exception as exc:
                logger.warning("Failed to recover the accepted migration target's root state: %s", exc)
        _remove_completed_transaction_leftover(migration_payload)
        try:
            if catch_up_v1_migration(config_manager, anchor_root=normalized_anchor_root):
                logger.info("Copied entries a v1 storage migration had left in the old root")
        except Exception as exc:
            logger.warning("Failed to copy what a v1 storage migration left behind: %s", exc)
        try:
            reconcile_finished_retained_cleanup(config_manager, anchor_root=normalized_anchor_root)
        except Exception as exc:
            logger.warning("Failed to reconcile a finished retained-root cleanup: %s", exc)
        # Both steps above may have updated the checkpoint.
        migration_payload = load_storage_migration(config_manager, anchor_root=normalized_anchor_root)
        return {
            "attempted": False,
            "completed": False,
            "payload": migration_payload,
            "anchor_root": str(normalized_anchor_root),
        }

    payload = dict(migration_payload or {})
    source_root: Path | None = None
    target_root: Path | None = None
    policy_payload: dict[str, Any] | None = None

    def _finish_failure(error_code: str, error_message: str) -> dict[str, Any]:
        nonlocal payload, policy_payload
        raw_payload_source_root = str(payload.get("source_root") or "").strip()
        if source_root is not None:
            recovery_source_root = str(source_root)
        else:
            fallback_root = str(getattr(config_manager, "app_docs_dir", "") or "").strip()
            recovery_source_root = raw_payload_source_root or fallback_root or str(normalized_anchor_root)
        failed = dict(payload)
        failed.pop("character_backup_source_identity", None)
        failed.pop("character_backup_handover_pending", None)
        previous = payload
        payload = _persist_migration_payload(
            config_manager,
            failed,
            anchor_root=normalized_anchor_root,
            status=STORAGE_MIGRATION_STATUS_FAILED,
            backup_root=recovery_source_root,
            error_code=error_code,
            error_message=error_message,
            failed_at=_utc_now_iso(),
        )

        if source_root is not None:
            _retire_character_backup_witness(previous, source_root)
            try:
                policy_payload = save_storage_policy(
                    config_manager,
                    selected_root=source_root,
                    selection_source=POLICY_SELECTION_SOURCE_RECOVERED,
                    anchor_root=normalized_anchor_root,
                )
            except Exception as policy_exc:
                logger.warning("Failed to persist recovered storage policy after migration failure: %s", policy_exc)

        try:
            from utils.cloudsave_runtime import ROOT_MODE_DEFERRED_INIT, set_root_mode

            set_root_mode(
                config_manager,
                ROOT_MODE_DEFERRED_INIT,
                current_root=recovery_source_root,
                last_known_good_root=recovery_source_root,
                last_migration_source=recovery_source_root,
                last_migration_result=f"failed:{error_code}",
                last_migration_backup=recovery_source_root,
                legacy_cleanup_pending=False,
            )
        except Exception as root_state_exc:
            logger.warning("Failed to persist recovery root_state after migration failure: %s", root_state_exc)

        return {
            "attempted": True,
            "completed": False,
            "payload": payload,
            "policy": policy_payload,
            "source_root": str(source_root) if source_root else "",
            "target_root": str(target_root) if target_root else "",
            "anchor_root": str(normalized_anchor_root),
            "error_code": error_code,
            "error_message": error_message,
        }

    def _finish_retryable(error_code: str, error_message: str) -> dict[str, Any]:
        nonlocal payload
        status = {
            "migration_rollback_required": STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
            "migration_source_missing": STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
            "migration_stage_unreadable": STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
            "migration_hobby_keep_failed": STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
            "migration_publish_conflict": STORAGE_MIGRATION_STATUS_ROLLBACK_REQUIRED,
            # Keep COMMITTING so the next start decides again from the policy.
            "migration_commit_ambiguous": STORAGE_MIGRATION_STATUS_COMMITTING,
        }.get(error_code, STORAGE_MIGRATION_STATUS_PENDING)
        payload = _persist_migration_payload(
            config_manager,
            payload,
            anchor_root=normalized_anchor_root,
            status=status,
            error_code=error_code,
            error_message=error_message,
        )
        return {
            "attempted": True,
            "completed": False,
            "payload": payload,
            "policy": policy_payload,
            "source_root": str(source_root) if source_root else "",
            "target_root": str(target_root) if target_root else "",
            "anchor_root": str(normalized_anchor_root),
            "error_code": error_code,
            "error_message": error_message,
        }

    def _record_rollback(**updates: Any) -> None:
        # Recovery and the outer retry handler share the same durable state.
        try:
            payload.update(_persist_migration_payload(
                config_manager, payload, anchor_root=normalized_anchor_root, **updates,
            ))
        except PublishedFileSyncError:
            # The replace succeeded. The retry handler must not overwrite
            # the published receipt with its previous in-memory image.
            payload.update(updates)
            raise

    def _finish_success(
        *,
        copied_entries: dict[str, dict[str, Any]],
        transaction_root: Path | None,
        persist_policy: bool,
        selection_source: str,
    ) -> dict[str, Any]:
        nonlocal payload, policy_payload
        assert source_root is not None and target_root is not None
        if persist_policy:
            assert transaction_root is not None
            try:
                policy_payload = save_storage_policy(
                    config_manager,
                    selected_root=target_root,
                    selection_source=selection_source,
                    anchor_root=normalized_anchor_root,
                )
            except Exception as exc:
                _rollback_publish_or_require_recovery(
                    payload=payload,
                    target_root=target_root,
                    transaction_root=transaction_root,
                    checkpoint=_record_rollback,
                )
                raise StorageMigrationError(
                    "policy_commit_failed",
                    f"存储策略提交失败，目标已恢复: {exc}",
                ) from exc
        else:
            policy_payload = load_storage_policy(config_manager)

        try:
            prior_version = int(payload.get("version") or 1)
        except (TypeError, ValueError):
            prior_version = 1
        # A v1 checkpoint finished from COMMITTING carries no copy evidence.
        # Keep it classified as v1 so retained-root cleanup can still prove
        # entries by comparing both sides instead of refusing for good.
        has_copy_evidence = bool(copy_evidence_entries(copied_entries))
        completed_version = (
            STORAGE_MIGRATION_VERSION
            if has_copy_evidence or prior_version >= STORAGE_MIGRATION_VERSION
            else prior_version
        )
        has_cleanup_basis = (
            has_copy_evidence or completed_version < STORAGE_MIGRATION_VERSION
        )

        try:
            from utils.cloudsave_runtime import ROOT_MODE_NORMAL, set_root_mode

            legacy_cleanup_pending = has_cleanup_basis and is_retained_root_cleanup_available(
                source_root,
                current_root=target_root,
                anchor_root=normalized_anchor_root,
                target_root=target_root,
                require_exists=False,
                allow_anchor_root=True,
            )
            set_root_mode(
                config_manager,
                ROOT_MODE_NORMAL,
                current_root=str(target_root),
                last_known_good_root=str(target_root),
                last_migration_source=str(source_root),
                last_migration_result=f"completed:{target_root}",
                last_migration_backup=str(source_root),
                legacy_cleanup_pending=legacy_cleanup_pending,
            )
        except Exception as exc:
            logger.warning("Failed to persist successful storage migration root_state: %s", exc)

        completed_at = _utc_now_iso()
        try:
            # When resuming a COMMITTING record without proof, the original
            # disk may already be gone. Explicit null never matches, unlike
            # the absent field on legacy, already completed handovers.
            payload.setdefault("character_backup_source_identity", None)
            pending = (
                _probe_character_backups(source_root) is not False
                or not character_backup_source_matches(payload, source_root)
            )
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                status=STORAGE_MIGRATION_STATUS_COMPLETED,
                character_backup_handover_pending=pending,
                backup_root=str(source_root),
                retained_source_root=str(source_root),
                retained_source_mode="manual_retention",
                error_code="",
                error_message="",
                committed_at=str(payload.get("committed_at") or completed_at),
                completed_at=completed_at,
                version=completed_version,
                copied_entries=copied_entries,
                published_entries=[],
                original_target_entries=[],
                original_target_modes={},
                publishing_entry="",
                publishing_target_existed=False,
                restoring_entries=[],
                publish_conflict_entry="",
                publish_reservation={},
                resuming_v1_copy=False,
                staged_source_manifests={},
                staged_target_manifests={},
            )
        except Exception as exc:
            logger.warning(
                "Storage policy committed but completion checkpoint is pending: %s",
                exc,
            )
            return {
                "attempted": True,
                "completed": False,
                "payload": payload,
                "policy": policy_payload,
                "source_root": str(source_root),
                "target_root": str(target_root),
                "anchor_root": str(normalized_anchor_root),
                "error_code": "migration_commit_pending",
                "error_message": "存储策略已提交，等待补齐迁移完成检查点。",
            }
        if transaction_root is not None:
            # The checks before committing cannot cover the writes since
            # (policy, root_state, this checkpoint): a backup written to
            # meanwhile stays, with its transaction.
            written = _backups_written_since_moved(payload, transaction_root)
            if written:
                logger.warning(
                    "Kept the migration transaction: its backup was written to after the move: %s",
                    ", ".join(written),
                )
            elif _may_discard_staged_work(transaction_root, source_root):
                try:
                    _remove_transaction(transaction_root)
                except Exception as exc:
                    logger.warning("Failed to remove completed storage migration transaction: %s", exc)
        return {
            "attempted": True,
            "completed": True,
            "payload": payload,
            "policy": policy_payload,
            "source_root": str(source_root),
            "target_root": str(target_root),
            "anchor_root": str(normalized_anchor_root),
        }

    transaction_root: Path | None = None

    staged_source_records: dict[str, dict[str, int | str]] = {}

    def _cleanup_unpublished_transaction() -> dict[str, Any] | None:
        if transaction_root is None:
            return
        status = str(payload.get("status") or "").strip().lower()
        if status not in {
            STORAGE_MIGRATION_STATUS_PREFLIGHT,
            STORAGE_MIGRATION_STATUS_COPYING,
        }:
            return
        if not _may_discard_staged_work(transaction_root, source_root):
            # A failed checkpoint write must not lose a verified manifest
            # otherwise the next launch may accept an empty source directory.
            if staged_source_records:
                payload["staged_source_manifests"] = dict(staged_source_records)
            return _finish_retryable(
                "migration_source_missing",
                "原始作品已变动或暂时无法核对，迁移未完成，已保留暂存作品。请恢复原始作品后重试。",
            )
        try:
            _remove_transaction(transaction_root)
        except Exception as cleanup_exc:
            logger.warning(
                "Failed to remove unpublished storage migration transaction: %s",
                cleanup_exc,
            )

    try:
        source_root = normalize_runtime_root(str(payload.get("source_root") or "").strip())
        target_root = normalize_runtime_root(str(payload.get("target_root") or "").strip())
        selection_source = _normalize_selection_source(str(payload.get("selection_source") or ""))
        checkpoint_status = str(payload.get("status") or "").strip().lower()
        try:
            checkpoint_version = int(payload.get("version") or 1)
        except (TypeError, ValueError):
            checkpoint_version = 1
        # v1 copied straight into the target. A v1 run that stopped in COPYING
        # left only its own partial copy there: never reuse it as an existing
        # target, overwrite it (replaced entries still go to the backup).
        # The first v2 attempt rewrites version and status, so the finding is
        # kept in the checkpoint: a second interruption must not lose it.
        resuming_v1_copy = payload.get("resuming_v1_copy") is True or (
            checkpoint_version < STORAGE_MIGRATION_VERSION
            and checkpoint_status == STORAGE_MIGRATION_STATUS_COPYING
        )

        if paths_equal(source_root, target_root):
            raise StorageMigrationError("target_matches_source", "目标路径与当前路径一致，不需要执行迁移。")
        if _path_contains(source_root, target_root) or _path_contains(target_root, source_root):
            raise StorageMigrationError("paths_nested", "源路径和目标路径不能互相包含，无法安全执行迁移。")

        txid = str(payload.get("txid") or "").strip()
        if not txid:
            # A v1 checkpoint has no transaction id. Record the new one before
            # any transaction directory exists: a later launch must find this
            # attempt's .smtx/<id> again rather than invent another id and
            # strand the staged copies and backups under the first.
            txid = uuid.uuid4().hex
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                txid=txid,
            )
        committed_policy = load_storage_policy(config_manager)
        policy_selected_root = (
            str(committed_policy.get("selected_root") or "").strip()
            if isinstance(committed_policy, dict)
            else ""
        )
        copied_checkpoint = payload.get("copied_entries")
        if (
            checkpoint_status == STORAGE_MIGRATION_STATUS_COMMITTING
            and policy_selected_root
            and paths_equal(policy_selected_root, target_root)
        ):
            # COMMITTING is written only after every entry is published, and
            # the policy already points at the target: the launcher may have
            # run services on it since. Never roll that back -- only finish
            # the checkpoint. Cleanup re-checks each entry before deleting.
            # The retained source is not needed for this, so a deleted or
            # unplugged source must not send the policy back to it.
            try:
                committed_transaction_root: Path | None = _transaction_path(target_root, txid)
            except StorageMigrationError:
                committed_transaction_root = None
            return _finish_success(
                copied_entries=(
                    dict(copied_checkpoint)
                    if isinstance(copied_checkpoint, dict)
                    else {}
                ),
                transaction_root=committed_transaction_root,
                persist_policy=False,
                selection_source=selection_source,
            )
        if checkpoint_status == STORAGE_MIGRATION_STATUS_COMMITTING:
            # Rolling back is safe only while the policy demonstrably still
            # selects the source (or was never written). An unreadable policy
            # or one naming another root may already be committed -- with
            # services writing to the target -- so wait instead of guessing.
            policy_absent = committed_policy is None and _path_is_absent(get_storage_policy_path(config_manager))
            policy_selects_source = bool(policy_selected_root) and paths_equal(
                policy_selected_root, source_root
            )
            if not (policy_absent or policy_selects_source):
                raise StorageMigrationError(
                    "migration_commit_ambiguous",
                    "无法确认存储策略是否已提交，暂不回滚，等待下次启动重试。",
                )
        transaction_root = _transaction_path(target_root, txid)
        _ensure_transaction_parent(transaction_root)
        source_root_present = source_root.exists() and source_root.is_dir()
        if os.path.lexists(transaction_root):
            _ensure_transaction_dirs_not_linked(transaction_root)
            # Rolling back restores the state before this migration, and that
            # state lived in the source. If the source -- or just one of the
            # entries this transaction published or staged -- is gone or no
            # longer what was copied, those copies may be the only complete
            # ones left: keep them all and stay retryable until the source is
            # restored or someone sorts it out.
            missing_source_entries = _transaction_entries_diverged_from_source(
                payload=payload,
                source_root=source_root,
                transaction_root=transaction_root,
            )
            if not source_root_present or missing_source_entries:
                raise StorageMigrationError(
                    "migration_source_missing",
                    "原始数据目录或其中的条目不存在，迁移未完成，已保留目标与事务目录，恢复后会继续处理: "
                    + (", ".join(missing_source_entries) or str(source_root)),
                )
        if not source_root_present:
            raise StorageMigrationError("source_root_missing", "原始数据目录不存在，无法继续迁移。")
        conflict_entry = str(payload.get("publish_conflict_entry") or "")
        if conflict_entry and os.path.lexists(transaction_root):
            # A rollback would delete what was recreated at the target; leave
            # every copy alone until someone resolves the conflict by hand.
            raise StorageMigrationError(
                "migration_publish_conflict",
                f"迁移目标在发布期间被重新创建，原目标已在事务备份中，等待人工处理: {conflict_entry}",
            )
        if os.path.lexists(transaction_root):
            _rollback_publish_or_require_recovery(
                payload=payload,
                target_root=target_root,
                transaction_root=transaction_root,
                checkpoint=_record_rollback,
            )
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                status=STORAGE_MIGRATION_STATUS_PENDING,
                copied_entries={},
                published_entries=[],
                original_target_entries=[],
                original_target_modes={},
                publishing_entry="",
                publishing_target_existed=False,
                restoring_entries=[],
                restoring_hobby={} if "restoring_hobby" in payload else None,
                error_code="",
                error_message="",
            )

        payload = _persist_migration_payload(
            config_manager,
            payload,
            anchor_root=normalized_anchor_root,
            status=STORAGE_MIGRATION_STATUS_PREFLIGHT,
            started_at=str(payload.get("started_at") or _utc_now_iso()),
            source_root=str(source_root),
            target_root=str(target_root),
            resuming_v1_copy=resuming_v1_copy,
            # Reaching here means no transaction is left (rolled back, or removed
            # by hand after a conflict): this attempt starts from a clean record,
            # so nothing a previous attempt left behind can steer a later rollback.
            publish_conflict_entry="",
            publish_reservation={},
            staged_source_manifests={},
            staged_target_manifests={},
            copied_entries={},
            published_entries=[],
            original_target_entries=[],
            original_target_modes={},
            publishing_entry="",
            publishing_target_existed=False,
            restoring_entries=[],
            error_code="",
            error_message="",
        )

        # Never switch roots while leaving the only copy of newer data behind.
        # This point follows a complete rollback. Conflicts, uncertain commits
        # and missing sources retain their original recovery paths above.
        # A sync may have removed the last work from the source after it
        # was checked. Keep the original root selected on a reader-only build.
        work_upgrade_required = (
            "migration_requires_newer_version",
            "当前版本无法迁移作品。请选回原始目录，更新到支持作品迁移的版本后再发起迁移。",
        )
        if _has_recovery_only_content(source_root) or (
            payload.get("retained_hobby_paths") and not _is_migrated_runtime_entry("companion/hobbies")
        ):
            return _finish_failure(*work_upgrade_required)

        target_has_reusable_content = _root_has_reusable_content(target_root, config_manager=config_manager)
        use_existing_target = (
            not resuming_v1_copy
            and target_has_reusable_content
            and selection_source in {"legacy", POLICY_SELECTION_SOURCE_RECOVERED}
        )

        # Only a writer reusing a legacy root may adopt its existing work.
        # A v1 partial copy never included work. Keep the original directory
        # identity and metadata so later arrivals cannot inherit this choice.
        confirmed = bool(payload.get("confirmed_existing_target_content"))
        if confirmed or "confirmed_target_work" in payload:
            # Older checkpoints may carry a broad confirmation but no work
            # receipt. They cannot authorize replacing an unseen work.
            original_work = payload.get("confirmed_target_work", {})
            if not isinstance(original_work, dict):
                raise StorageMigrationError("target_confirmation_required", "目标作品目录已变更，请重新确认。")
        else:
            original_work = _target_work_receipts(target_root) if use_existing_target else {}

        def _require_target_confirmation(verified: Collection[str] | None = None) -> None:
            # Compare the whole remaining inventory, including absence. Only
            # publications already verified by this transaction can be omitted.
            published = verified or ()
            expected = {key: value for key, value in original_work.items() if key not in published}
            current = _target_work_receipts(target_root, published=published)
            if current != expected:
                code = (
                    "target_confirmation_required"
                    if verified is None or current.keys() - expected.keys()
                    else "target_changed_during_migration"
                )
                raise StorageMigrationError(code, "目标作品目录已变更，请重新确认。")
            if not confirmed and (
                (target_has_reusable_content and not use_existing_target and not resuming_v1_copy)
                or _has_recovery_only_content(target_root, managed=(*original_work, *published))
            ):
                raise StorageMigrationError(
                    "target_confirmation_required",
                    "目标路径已经包含现有数据，需要先确认覆盖目标中的同名运行时数据目录。",
                )

        _require_target_confirmation()

        # Scheduling and copying are separate processes. Check ownership and
        # unfinished transactions again after shutdown, just before any copy.
        _require_stopped_model_workshops(source_root, target_root)
        require_paired_model_workshop_roots(source_root, target_root, reuse_target=use_existing_target)
        _ensure_target_root_writable(target_root)

        source_snapshots: dict[str, dict[str, int | str]] = {}
        # What the target holds before anything is staged: an entry appearing
        # while earlier (large) entries are being copied was never confirmed
        # for replacing either.
        target_entries_before_staging = set(_iter_existing_runtime_entries(target_root))
        source_entries_before_staging = _iter_existing_runtime_entries(source_root)
        excluded_source_entries: tuple[str, ...] = ()
        plugin_exec_entry = _PLUGIN_EXEC_ENTRY
        if use_existing_target and plugin_exec_entry in target_entries_before_staging:
            # Keep the recovered target's installation and approval state together.
            excluded_source_entries = _PLUGIN_INSTALLATION_ENTRIES
        elif plugin_exec_entry in target_entries_before_staging and plugin_exec_entry not in source_entries_before_staging:
            # A target-only install tree keeps its own host-state and lock records.
            excluded_source_entries = _PLUGIN_STATE_ENTRIES

        def _companion_conflict(companion_entry: str) -> StorageMigrationError:
            return StorageMigrationError(
                "companion_entry_conflict",
                "目标路径里留有账本上次没写完的日志，和要搬过去的账本不是一套，放在一起会损坏账本。"
                f"请选择空目录后重试: {companion_entry}",
            )

        for companion_entry, owner_entry in _COMPANION_ENTRIES.items():
            owner_is_copied = owner_entry in source_entries_before_staging and not (
                use_existing_target and owner_entry in target_entries_before_staging
            )
            if not owner_is_copied:
                # The target keeps its own (or there is none to copy): the
                # source's companion stays behind with what it belongs to.
                excluded_source_entries = (*excluded_source_entries, companion_entry)
            elif (
                companion_entry in target_entries_before_staging
                and (use_existing_target or companion_entry not in source_entries_before_staging)
                # One of no bytes holds nothing that could be replayed: it is
                # left where it is, unless the source has one to put there.
                and not (
                    companion_entry not in source_entries_before_staging
                    and _is_empty_file(target_root / companion_entry)
                )
            ):
                # What is copied would come to stand next to a companion the
                # target left behind (a reused target keeps what it holds,
                # and nothing takes away an entry the source does not have).
                raise _companion_conflict(companion_entry)
        existing_entries = [name for name in source_entries_before_staging if name not in excluded_source_entries]
        copied_install_entries = set(_PLUGIN_INSTALLATION_ENTRIES) & set(existing_entries)
        uncopied_install_entries = set(_PLUGIN_INSTALLATION_ENTRIES) - set(existing_entries)

        def _require_no_unpaired_target_installation() -> None:
            if copied_install_entries and any(
                _entry_exists(target_root / name) for name in uncopied_install_entries
            ):
                raise StorageMigrationError(
                    "plugin_installation_conflict",
                    "迁移会混用新旧目录的插件程序和安装来源记录，请选择空目录后重试。",
                )

        _require_no_unpaired_target_installation()
        # And what each of them was: the confirmation covered that version,
        # not one a sync client writes while the source is being staged.
        # Taken so it still compares once the entry sits in the backup.
        target_fingerprints_before_staging: dict[str, str | None] = {}
        for entry_name in target_entries_before_staging:
            try:
                target_fingerprints_before_staging[entry_name] = _target_entry_proof(target_root / entry_name)
            except StorageMigrationError:
                target_fingerprints_before_staging[entry_name] = None
        # Backups checked once moved; checked again before committing, as a
        # handle still open on them could write there meanwhile.
        moved_backup_fingerprints: dict[str, str] = {}

        # Even if there are no backups yet, the source may go offline after
        # commit. Wait until copying so cancelled requests leave no witness.
        if "character_backup_source_identity" not in payload:
            identity = _character_backup_source_identity(source_root, prepare=True)
            if not identity:
                raise StorageMigrationError("source_root_missing", "原始数据目录不存在，无法继续迁移。")
            payload["character_backup_source_identity"] = identity
        payload = _persist_migration_payload(
            config_manager,
            payload,
            anchor_root=normalized_anchor_root,
            status=STORAGE_MIGRATION_STATUS_COPYING,
            version=STORAGE_MIGRATION_VERSION,
        )
        _remove_existing_path(transaction_root)
        stage_root = transaction_root / "stage"
        backup_root = transaction_root / "backup"
        stage_root.mkdir(parents=True)
        backup_root.mkdir(parents=True)
        staged_manifests: dict[str, dict[str, int | str]] = {}
        widened_modes: dict[str, list[tuple[Path, int]]] = {}
        copied_entries: dict[str, dict[str, Any]] = {}
        entries_to_publish: list[str] = []
        original_target_entries: list[str] = []
        original_target_modes: dict[str, int] = {}
        identical_entries: dict[str, dict[str, Any]] = {}
        reused_target_manifests: dict[str, dict[str, int | str]] = {}
        # Target entries the migration keeps as they are instead of staging:
        # they must still be there when the roots are switched.
        reused_target_entries: set[str] = set()
        # What each reused entry was when it was taken as is: replaced by
        # something else since (a link, say), it is no longer that entry.
        reused_target_kinds: dict[str, str | None] = {}
        # Reused because it matched the source, its manifest becomes copy
        # evidence: edited since, that evidence would be stale.
        identical_target_fingerprints: dict[str, str] = {}
        if use_existing_target:
            # Entries only the target has never enter the loop below, yet are
            # kept just the same.
            reused_target_entries.update(
                set(_iter_existing_runtime_entries(target_root)) - set(existing_entries)
            )
            for entry_name in sorted(reused_target_entries):
                if _has_linked_parent(target_root, entry_name):
                    raise StorageMigrationError(
                        "path_link_unsupported",
                        f"沿用的目标条目的上级是链接或 junction，已停止迁移: {entry_name}",
                    )
                reused_target_kinds[entry_name] = classify_entry_no_follow(target_root / entry_name)
        source_fingerprints: dict[str, str] = {}
        for entry_name in existing_entries:
            source_entry = source_root / entry_name
            target_entry = target_root / entry_name
            if not entry_parents_are_real_directories(source_root, entry_name) or _has_linked_parent(
                target_root, entry_name
            ):
                # Through a linked parent the entry is somewhere else
                # entirely, as with a top-level entry that is a link -- on
                # the target too, where a reused entry is never published.
                raise StorageMigrationError(
                    "path_link_unsupported",
                    f"迁移条目的上级是链接或 junction，已停止迁移: {entry_name}",
                )
            # Taken before anything reads the entry, and compared once all
            # entries are staged: a write in between (a sync client, say)
            # would otherwise publish the copy taken before it.
            # Reusing a target, an entry it already holds is staged only when
            # it is config; nothing else there needs the fingerprint.
            if not (use_existing_target and os.path.lexists(target_entry)) or entry_name == "config":
                source_fingerprints[entry_name] = _metadata_fingerprint(source_entry)
            # Read up front only where it is compared before copying (an entry
            # the reused target already has); otherwise the copy hashes it.
            source_manifest: dict[str, int | str] | None = None
            if use_existing_target and os.path.lexists(target_entry):
                source_manifest = _snapshot_path(source_entry)
                source_snapshots[entry_name] = source_manifest
                target_manifest = _snapshot_path(target_entry)
                # Reusing an existing workbench must not make an empty config
                # directory authoritative. Even an empty subdirectory or a
                # zero-byte file rules out this exact scaffold.
                empty_workbench_config = (
                    entry_name == "config"
                    and "companion/hobbies" in target_entries_before_staging
                    and source_manifest["kind"] == "dir"
                    and target_manifest == _manifest_from_records("dir", [("", "dir", 0, "")])
                )
                if target_manifest != source_manifest and not empty_workbench_config:
                    # Existing legacy/recovered entries are authoritative. They
                    # do not prove the source copy and are not cleanup-safe.
                    reused_target_entries.add(entry_name)
                    reused_target_kinds[entry_name] = classify_entry_no_follow(target_entry)
                    continue
                if entry_name != "config":
                    reused_target_entries.add(entry_name)
                    reused_target_kinds[entry_name] = classify_entry_no_follow(target_entry)
                    identical_entries[entry_name] = {
                        "source_manifest": source_manifest,
                        "target_manifest": target_manifest,
                        "transaction": str(payload.get("txid") or ""),
                    }
                    identical_target_fingerprints[entry_name] = _metadata_fingerprint(target_entry)
                    continue
                # Stage the source config over an empty scaffold or an identical
                # config (its workshop paths may still need rebasing). Recheck
                # the target manifest before publishing in either case.
                reused_target_manifests[entry_name] = target_manifest
            staged_entry = stage_root / entry_name
            source_manifest, widened_modes[entry_name] = _copy_and_verify_entry(
                source_entry, staged_entry, expected_manifest=source_manifest
            )
            source_snapshots[entry_name] = source_manifest
            staged_manifest = source_manifest
            if entry_name == "config":
                # Verify the verbatim copy first; only then apply the one
                # intended change and take the manifest the target must match.
                _rewrite_migrated_runtime_config_paths(
                    source_root=source_root,
                    target_root=target_root,
                    config_root=stage_root,
                )
                staged_manifest = _snapshot_path(staged_entry)
            staged_manifests[entry_name] = staged_manifest
            staged_source_records[entry_name] = source_manifest
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                staged_source_manifests=dict(staged_source_records),
                # What the entry must look like once published: recovery
                # compares a target it moved in but had not yet recorded.
                staged_target_manifests=dict(staged_manifests),
            )
            entries_to_publish.append(entry_name)
            if os.path.lexists(target_entry):
                original_target_entries.append(entry_name)

        # Taken right before the kept target config is scanned for paths into
        # the source; set once that scan has run.
        kept_config_fingerprint: str | None = None
        # Each published entry as it was once in place; a write since (a sync
        # client, while later entries were published) would leave its
        # recorded target manifest describing something it no longer is.
        published_fingerprints: dict[str, str] = {}

        def _require_backup_unchanged(entry_name: str, expected: str | None) -> None:
            try:
                unchanged = _target_entry_proof(backup_root / entry_name) == expected
            except StorageMigrationError:
                unchanged = False
            if not unchanged:
                # Raised before anything is published for it: the rollback
                # puts the backup -- with that edit -- back in place.
                raise StorageMigrationError(
                    "target_changed_during_migration",
                    f"迁移目标的条目在挪进事务备份前后被改动，已停止迁移并放回原处: {entry_name}",
                )

        def _require_no_companion_left_by_the_target() -> None:
            # The look before staging was at what the target held then. While
            # the entries were copied:
            # 1) a reused target may have gained its own owner so the owner
            #    stayed reused while the source companion was still staged;
            # 2) a reused target may have lost its owner so the source owner
            #    was staged even though the source companion had been excluded;
            # 3) a companion may have come to be in the target (or one of no
            #    bytes been written into) next to an owner being published.
            for companion_entry, owner_entry in _COMPANION_ENTRIES.items():
                if companion_entry in entries_to_publish and owner_entry not in entries_to_publish:
                    raise _companion_conflict(companion_entry)
                if owner_entry not in entries_to_publish or companion_entry in entries_to_publish:
                    # The target keeps its own pair, or gets the whole of the source's.
                    continue
                if _has_linked_parent(source_root, companion_entry) or (
                    _entry_exists(source_root / companion_entry)
                    and not _is_empty_file(source_root / companion_entry)
                ):
                    raise StorageMigrationError(
                        "verification_failed",
                        f"迁移期间源端配对日志未能随账本一起暂存，已停止迁移，原始数据未受影响：{companion_entry}。",
                    )
                if not _entry_exists(target_root / companion_entry):
                    continue
                if companion_entry not in source_entries_before_staging and _is_empty_file(target_root / companion_entry):
                    continue
                raise _companion_conflict(companion_entry)

        def _require_sources_unchanged(published: Collection[str] = ()) -> None:
            for entry_name, expected in moved_backup_fingerprints.items():
                _require_backup_unchanged(entry_name, expected)
            _require_no_unpaired_target_installation()
            _require_no_companion_left_by_the_target()
            # A sync client may have populated the target while earlier entries
            # were copied. Use the entries selected for publication now.
            _require_paired_model_workshop_entries(source_root, target_root, entries_to_publish)
            if use_existing_target:
                kept_install_entries = reused_target_entries.difference(identical_entries).intersection(
                    _PLUGIN_INSTALLATION_ENTRIES
                )
                if kept_install_entries and any(name in entries_to_publish for name in _PLUGIN_INSTALLATION_ENTRIES):
                    raise StorageMigrationError(
                        "plugin_installation_conflict",
                        "目标路径的插件安装内容与原路径不同，请选择空目录后重试。",
                    )
                host_state_entries_to_publish = tuple(
                    name for name in entries_to_publish if _is_host_state_entry(name)
                )
                has_host_state_to_publish = bool(host_state_entries_to_publish)
                if (
                    has_host_state_to_publish
                    and "config" not in entries_to_publish
                    and any(
                        _has_linked_parent(target_root, name) or _entry_exists(target_root / name)
                        for name in _PLUGIN_SECURITY_ENTRIES
                    )
                ):
                    raise StorageMigrationError(
                        "plugin_installation_conflict",
                        "目标路径存在旧版插件权限或同意配置，与迁移的插件主机状态冲突，请选择空目录后重试。",
                    )
                if (
                    (plugin_exec_entry in entries_to_publish or has_host_state_to_publish)
                    and "config" not in entries_to_publish
                    and not (
                        has_host_state_to_publish
                        and not any(
                            _has_linked_parent(target_root, name) or _entry_exists(target_root / name)
                            for name in _PLUGIN_AUTOSTART_ENTRIES
                        )
                    )
                    and not _plugin_autostart_settings_match(
                        source_root,
                        target_root,
                        host_state_entries=host_state_entries_to_publish,
                    )
                ):
                    raise StorageMigrationError(
                        "plugin_installation_conflict",
                        "目标路径的插件自启动设置与原路径不同，请选择空目录后重试。",
                    )
            appeared = set(_iter_existing_runtime_entries(source_root, excluded=excluded_source_entries)) - set(existing_entries)
            if appeared:
                # Absent when the source was first listed, so never staged: the
                # target would go live without it.
                raise StorageMigrationError(
                    "verification_failed",
                    "迁移期间原始数据目录出现了新条目，已停止迁移，原始数据未受影响："
                    + ", ".join(sorted(appeared)) + "。",
                )
            for entry_name in entries_to_publish:
                if not os.path.lexists(source_root / entry_name):
                    # Gone from the source: the staged or published copy may
                    # be the only one left, so keep the transaction for
                    # recovery instead of undoing it.
                    raise StorageMigrationError(
                        "migration_source_missing",
                        "原始数据目录中的条目在迁移期间消失，迁移未完成，已保留目标与事务目录，恢复后会继续处理: "
                        + entry_name,
                    )
                try:
                    unchanged = _metadata_fingerprint(source_root / entry_name) == source_fingerprints.get(entry_name)
                except StorageMigrationError:
                    unchanged = False
                if not unchanged:
                    if entry_name in published and _published_copy_has_files_source_lost(
                        target_root / entry_name, source_root / entry_name
                    ):
                        # A file inside was removed after the entry went out:
                        # the published copy may now be its only one. Keep the
                        # transaction, as a restart's recovery would.
                        raise StorageMigrationError(
                            "migration_source_missing",
                            "原始数据目录中的条目在迁移期间少了文件，迁移未完成，已保留目标与事务目录，恢复后会继续处理: "
                            + entry_name,
                        )
                    raise StorageMigrationError(
                        "verification_failed",
                        f"迁移期间原始数据被修改，已停止迁移，原始数据未受影响：{entry_name}。",
                    )
            for entry_name in sorted(reused_target_entries):
                if not os.path.lexists(target_root / entry_name):
                    # Reused as the target's own copy, not staged: gone now,
                    # switching roots would leave it out.
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        f"沿用的目标在迁移期间少了条目，已停止迁移: {entry_name}",
                    )
                if _has_linked_parent(target_root, entry_name):
                    raise StorageMigrationError(
                        "path_link_unsupported",
                        f"沿用的目标条目的上级在迁移期间变成了链接或 junction，已停止迁移: {entry_name}",
                    )
                identical_fingerprint = identical_target_fingerprints.get(entry_name)
                if identical_fingerprint is not None:
                    try:
                        identical_unchanged = (
                            _metadata_fingerprint(target_root / entry_name) == identical_fingerprint
                        )
                    except StorageMigrationError:
                        identical_unchanged = False
                    if not identical_unchanged:
                        raise StorageMigrationError(
                            "target_changed_during_migration",
                            f"沿用的目标条目在迁移期间被改动，已停止迁移: {entry_name}",
                        )
                if classify_entry_no_follow(target_root / entry_name) != reused_target_kinds.get(entry_name):
                    # Replaced since it was taken as is (by a link, say): what
                    # is there now is not the entry that was reused.
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        f"沿用的目标条目在迁移期间被替换，已停止迁移: {entry_name}",
                    )
            for entry_name, published_fingerprint in published_fingerprints.items():
                try:
                    target_unchanged = (
                        _metadata_fingerprint(target_root / entry_name, across_move=True) == published_fingerprint
                    )
                except StorageMigrationError:
                    target_unchanged = False
                if not target_unchanged:
                    raise StorageMigrationError(
                        "verification_failed",
                        f"迁移发布的条目在提交前被改动，已停止迁移：{entry_name}。",
                    )
            if kept_config_fingerprint is not None:
                # Edited after it was scanned, the kept config may now point
                # at a source entry recorded as copy evidence, which cleanup
                # would then delete from under it.
                try:
                    config_unchanged = _metadata_fingerprint(target_root / "config") == kept_config_fingerprint
                except StorageMigrationError:
                    config_unchanged = False
                if not config_unchanged:
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        "沿用的目标 config 在迁移期间被修改，已停止迁移。",
                    )

            # A sync may have restored works which this build cannot stage.
            # The caller rolls back any entries already published.
            if _has_recovery_only_content(source_root):
                raise StorageMigrationError(*work_upgrade_required)
            _require_target_confirmation(published_fingerprints)

        _require_sources_unchanged()

        # Identical entries become copy evidence, so cleanup may delete their
        # source copy -- except where the target's own config, kept as it is
        # (it differs from the source, or the source has none), still points
        # into the source: that copy is still in use.
        referenced_by_kept_config: set[str] = set()
        if use_existing_target and "config" not in entries_to_publish:
            if os.path.lexists(target_root / "config"):
                kept_config_fingerprint = _metadata_fingerprint(target_root / "config")
            referenced_by_kept_config = _source_entries_referenced_by_config(
                config_root=target_root / "config",
                source_root=source_root,
            )
        # Nor where a companion of the entry stays behind in the source: the
        # identical file in the target is then not the whole of what the
        # source holds (a ledger's log has commits its database file lacks),
        # and cleanup would take the owner from under its companion.
        owners_of_companions_left_behind = {
            owner_entry
            for companion_entry, owner_entry in _COMPANION_ENTRIES.items()
            if companion_entry in excluded_source_entries
            and (
                _has_linked_parent(source_root, companion_entry)
                or (_entry_exists(source_root / companion_entry) and not _is_empty_file(source_root / companion_entry))
            )
        }
        for entry_name, proof in identical_entries.items():
            if entry_name not in referenced_by_kept_config and entry_name not in owners_of_companions_left_behind:
                copied_entries[entry_name] = proof

        # Reusing an existing target only makes sense if it still holds runtime
        # data. Check again here, after staging (whose conflict checks give the
        # more specific errors) and before anything is published: the target's
        # own entries -- the ones staging left alone -- may have gone in the
        # meantime, and a failure from VERIFYING on keeps the transaction for
        # recovery, so published entries and their backup would be stranded.
        # The dot-named transaction directory does not count as content.
        if use_existing_target and not _root_has_reusable_content(
            target_root, config_manager=config_manager
        ):
            raise StorageMigrationError(
                "target_missing_runtime",
                "目标路径没有可用数据，无法直接切换到现有目录。",
            )

        payload = _persist_migration_payload(
            config_manager,
            payload,
            anchor_root=normalized_anchor_root,
            status=STORAGE_MIGRATION_STATUS_VERIFYING,
            backup_root=str(source_root),
            copied_entries=copied_entries,
            original_target_entries=original_target_entries,
            published_entries=[],
        )

        published_entries: list[str] = []
        target_entries_at_staging = set(original_target_entries) & target_entries_before_staging
        try:
            for entry_name in entries_to_publish:
                target_entry = target_root / entry_name
                backup_entry = backup_root / entry_name
                ensure_entry_parents(target_root, entry_name)
                target_existed = os.path.lexists(target_entry)
                reused_manifest = reused_target_manifests.get(entry_name)
                if reused_manifest is not None and (
                    not target_existed or _snapshot_path(target_entry) != reused_manifest
                ):
                    # An empty or identical config changed or disappeared
                    # after staging. Do not replace it with the staged copy.
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        f"沿用的目标在迁移期间被改动，已停止迁移: {entry_name}",
                    )
                if target_existed and entry_name not in target_entries_at_staging:
                    # Appeared after staging (a sync client): nobody confirmed
                    # replacing it -- the confirmation covered what the target
                    # held then -- and reusing a target makes its entries
                    # authoritative anyway. Replaced by the source copy, it
                    # would go with the backup once the migration succeeds.
                    # Stop instead; nothing is published yet for it.
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        f"迁移目标在迁移期间出现了新条目，已停止迁移: {entry_name}",
                    )
                if target_existed:
                    try:
                        target_unchanged = _target_entry_proof(target_entry) == target_fingerprints_before_staging.get(
                            entry_name
                        )
                    except StorageMigrationError:
                        target_unchanged = False
                    if not target_unchanged:
                        # Edited since staging began: moved into the backup and
                        # dropped with it on success, that edit would be lost.
                        raise StorageMigrationError(
                            "target_changed_during_migration",
                            f"迁移目标的条目在迁移期间被改动，已停止迁移: {entry_name}",
                        )
                # Record what the target holds right now, not what staging saw:
                # an entry gone since has no original to restore.
                if not target_existed and entry_name in original_target_entries:
                    original_target_entries.remove(entry_name)
                # Moving a read-only directory into the backup widens its mode
                # for the move; record the original first, so a process exit
                # in between cannot leave it widened for good.
                original_target_modes.pop(entry_name, None)
                if target_existed and classify_entry_no_follow(target_entry) == "dir":
                    original_target_modes[entry_name] = stat.S_IMODE(target_entry.lstat().st_mode)
                payload = _persist_migration_payload(
                    config_manager,
                    payload,
                    anchor_root=normalized_anchor_root,
                    original_target_entries=list(original_target_entries),
                    original_target_modes=dict(original_target_modes),
                    publishing_entry=entry_name,
                    publishing_target_existed=target_existed,
                    publish_reservation={},
                )
                if target_existed:
                    _classify_no_follow(target_entry)
                    ensure_entry_parents(backup_root, entry_name)
                    _move_entry_keeping_mode(target_entry, backup_entry)
                    # Still at its place while the checkpoint was written: an
                    # edit then would be in the backup, gone with it on success.
                    _require_backup_unchanged(entry_name, target_fingerprints_before_staging.get(entry_name))
                    moved_backup_fingerprints[entry_name] = target_fingerprints_before_staging[entry_name]

                def _record_reservation(reservation_stat: os.stat_result, entry_name: str = entry_name) -> None:
                    nonlocal payload
                    payload = _persist_migration_payload(
                        config_manager,
                        payload,
                        anchor_root=normalized_anchor_root,
                        publish_reservation={
                            "entry": entry_name,
                            "dev": reservation_stat.st_dev,
                            "ino": reservation_stat.st_ino,
                        },
                    )

                # Nothing writes into the private stage; what the target holds
                # right after the move must still be exactly this.
                staged_fingerprint = _metadata_fingerprint(stage_root / entry_name, across_move=True)
                try:
                    _publish_without_overwrite(stage_root / entry_name, target_entry, reserved=_record_reservation)
                except FileExistsError as exc:
                    if target_existed:
                        # The original is in the backup and something new now
                        # sits at its place. Rolling back would delete the
                        # newcomer to restore the original; keep both and wait
                        # for a person to decide instead.
                        payload = _persist_migration_payload(
                            config_manager,
                            payload,
                            anchor_root=normalized_anchor_root,
                            publish_conflict_entry=entry_name,
                        )
                        raise StorageMigrationError(
                            "migration_publish_conflict",
                            f"迁移目标在发布期间被重新创建，原目标已在事务备份中，已停止迁移等待人工处理: {entry_name}",
                        ) from exc
                    if not target_existed:
                        # Nothing of ours is at the target: what is there
                        # appeared after the check above, so rollback must
                        # leave it alone rather than delete it as ours.
                        payload = _persist_migration_payload(
                            config_manager,
                            payload,
                            anchor_root=normalized_anchor_root,
                            publishing_entry="",
                            publishing_target_existed=False,
                        )
                    raise StorageMigrationError(
                        "target_changed_during_migration",
                        f"迁移目标在发布期间出现了新条目，已停止迁移: {entry_name}",
                    ) from exc
                published_entries.append(entry_name)
                # The publish moved the staged copy itself, verified just
                # before; reading it a third time would prove nothing more.
                actual_manifest = staged_manifests[entry_name]
                # A write right after it went live (a sync client) shows in the
                # metadata: then the staged manifest no longer describes it.
                if (
                    classify_entry_no_follow(target_entry) != actual_manifest.get("kind")
                    or _metadata_fingerprint(target_entry, across_move=True) != staged_fingerprint
                ):
                    raise StorageMigrationError(
                        "verification_failed",
                        f"迁移发布校验失败：{entry_name}。",
                    )
                # Children were recorded first, so a read-only parent is
                # restored only after everything below it.
                for relative_dir, original_mode in widened_modes.get(entry_name, []):
                    os.chmod(target_entry / relative_dir, original_mode)
                published_fingerprints[entry_name] = _metadata_fingerprint(target_entry, across_move=True)
                # Rollback still needs the published manifest; cleanup must not
                # delete a source entry the kept target config points into.
                if entry_name not in referenced_by_kept_config:
                    copied_entries[entry_name] = {
                        "source_manifest": source_snapshots[entry_name],
                        "target_manifest": actual_manifest,
                        "transaction": str(payload.get("txid") or ""),
                    }
                    if entry_name == "theater":
                        fingerprints, incomplete = _story_package_fingerprints(target_entry)
                        copied_entries[entry_name]["story_package_fingerprints"] = fingerprints
                        if incomplete:
                            copied_entries[entry_name]["story_package_fingerprints_incomplete"] = True
                payload = _persist_migration_payload(
                    config_manager,
                    payload,
                    anchor_root=normalized_anchor_root,
                    copied_entries=dict(copied_entries),
                    published_entries=list(published_entries),
                    backup_fingerprints=dict(moved_backup_fingerprints),
                    publishing_entry="",
                    publishing_target_existed=False,
                )
            # Publishing hashes every target and takes a while: a source
            # written meanwhile must not go live as its older copy. Raised
            # here, the publish is rolled back like any other failure.
            _require_sources_unchanged(published_entries)
            # Until the policy points at the target, a failed checkpoint
            # write must undo the publish like any other failure here.
            payload = _persist_migration_payload(
                config_manager,
                payload,
                anchor_root=normalized_anchor_root,
                status=STORAGE_MIGRATION_STATUS_COMMITTING,
                committed_at=_utc_now_iso(),
            )
        except Exception as exc:
            if isinstance(exc, StorageMigrationError) and exc.error_code in {
                "migration_publish_conflict",
                "migration_source_missing",
            }:
                raise
            _rollback_publish_or_require_recovery(
                payload=payload,
                target_root=target_root,
                transaction_root=transaction_root,
                checkpoint=_record_rollback,
            )
            raise

        return _finish_success(
            copied_entries=copied_entries,
            transaction_root=transaction_root,
            persist_policy=True,
            selection_source=selection_source,
        )
    except StorageMigrationError as exc:
        if exc.error_code not in {
            "migration_rollback_required",
            "migration_source_missing",
            "migration_stage_unreadable",
            "migration_hobby_keep_failed",
        }:
            pending = _cleanup_unpublished_transaction()
            if pending is not None:
                return pending
        if exc.error_code in {
            "migration_rollback_required",
            "migration_commit_ambiguous",
            "migration_source_missing",
            "migration_stage_unreadable",
            "migration_hobby_keep_failed",
            "migration_publish_conflict",
        }:
            return _finish_retryable(exc.error_code, exc.message)
        return _finish_failure(exc.error_code, exc.message)
    except Exception as exc:
        pending = _cleanup_unpublished_transaction()
        if pending is not None:
            return pending
        logger.exception("Unexpected storage migration failure")
        wrapped_exc = StorageMigrationError("storage_migration_unexpected", f"执行存储迁移时发生未预期错误: {exc}")
        return _finish_failure(wrapped_exc.error_code, wrapped_exc.message)


def delete_storage_migration(
    config_manager,
    *,
    anchor_root: Path | str | None = None,
    keep_malformed_on_rebind: bool = False,
    rebind_target_root: Path | str | None = None,
    recovering_original_root: bool = False,
) -> None:
    from utils.root_state_lock import root_state_transaction

    # Carry the most recent confirmed handoff across checkpoint deletion.
    with root_state_transaction():
        migration_path = get_storage_migration_path(config_manager, anchor_root=anchor_root)
        try:
            payload = read_json(migration_path)
            if not isinstance(payload, dict):
                raise ValueError("Invalid migration checkpoint")
        except FileNotFoundError:
            return
        except (ValueError, RecursionError):
            # A verified original root is usable independently of a malformed
            # historical record. Leave the exact bytes and transaction in place.
            if keep_malformed_on_rebind:
                return
            raise
        if rebind_target_root is not None and _character_backup_handover_pending(payload, rebind_target_root):
            # Rebind needs no new checkpoint. Keep even an unverified legacy
            # source so the launcher can retry when the old disk reconnects.
            return
        if payload.get("retained_hobby_paths"):
            state = config_manager.load_raw_root_state()
            state["last_hobby_handoff"] = {
                key: payload[key]
                for key in ("target_root", "retained_hobby_paths", "retained_hobby_receipts")
                if key in payload
            }
            config_manager.save_root_state(state)
            try:
                _fsync_directory(Path(config_manager.root_state_path).parent)
            except OSError:
                # The location record is auxiliary. Keep its original checkpoint
                # if durability is uncertain, without vetoing a verified root.
                if recovering_original_root:
                    return
                raise
        _remember_transaction_leftover(config_manager, anchor_root=anchor_root)
        with suppress(FileNotFoundError):
            os.unlink(migration_path)
