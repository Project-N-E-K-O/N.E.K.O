#!/usr/bin/env python3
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

"""Run several N.E.K.O instances (one per character) on the same machine.

This is the companion tool for the ``feat/multi-instance-local-visit`` work:

* each **profile** is a complete, isolated N.E.K.O runtime: its own data root
  (``data/`` -> config, memory, plugins, ...), runtime state / single-instance
  lock directory (``runtime/``), Electron user-data directory (``userdata/``)
  and a block of four server ports;
* a profile is initialised from an existing data root (normally your everyday
  N.E.K.O data root) and trimmed to **one character** (the current one), so the
  per-role windows stay independent and the instance loads only that role;
* the tool can start a profile (a small long-lived *owner* process keeps
  ``launcher.py`` as its child — the runtime never outlives its parent — and
  the command returns once the launcher record and the HTTP health check both
  prove this instance is ready), optionally start the desktop shell for it
  (``--shell``), and stop it again.  Stopping asks the backend to shut down
  gracefully through its authenticated runtime-shutdown endpoint first.

A ready storage policy is written for new profiles. Without
``state/storage_policy.json`` (``first_run_completed: true``) a fresh data
root starts in ``limited-mode`` waiting for the storage-location selection.

Typical use::

    # one isolated profile per character, sharing the everyday config
    uv run python scripts/multi_instance.py init momo --role MOMO
    uv run python scripts/multi_instance.py init yui  --role YUI
    # start both (first one waits until its HTTP API answers)
    uv run python scripts/multi_instance.py launch momo --open-browser
    uv run python scripts/multi_instance.py launch yui  --open-browser
    # or start N profiles + the desktop shell for each (source installs where
    # the shell attaches to an already running backend)
    uv run python scripts/multi_instance.py launch all --shell "C:\\path\\to\\N.E.K.O.exe"

See ``scripts/multi_instance.md`` for the local-visit walkthrough and design
notes. The manifest lives in ``<root>/profiles.json``; nothing here touches
the default N.E.K.O data root except reading config and the anchor's
``state/subscriptions.json`` from it on ``init``.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "N.E.K.O"
MANIFEST_NAME = "profiles.json"
LAUNCHER_RECORD_NAME = "launcher.json"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
RESERVED_PROFILE_NAMES = frozenset({"all"})
UID_RE = re.compile(r"^[0-9a-f]{32}$")
# ``ps -o lstart=`` with LC_ALL=C, e.g. "Wed Dec 23 10:00:00 2026".  New
# macOS tokens are prefixed with ``utc:``; unprefixed ones come from older
# manifests and have no recorded timezone.
PS_UTC_TOKEN_PREFIX = "utc:"
PS_LSTART_RE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"\d{1,2}\s+\d{1,2}:\d{2}:\d{2}\s+\d{4}$"
)
BASE_PORT = 49111
PORT_STRIDE = 100
PORT_KEYS = ("MAIN_SERVER_PORT", "MEMORY_SERVER_PORT", "TOOL_SERVER_PORT", "USER_PLUGIN_SERVER_PORT")
PORT_DELTAS = {"MAIN_SERVER_PORT": 0, "MEMORY_SERVER_PORT": 1, "TOOL_SERVER_PORT": 4, "USER_PLUGIN_SERVER_PORT": 5}
CONFIG_FILES = ("characters.json", "core_config.json", "user_preferences.json", "voice_storage.json")
ASSET_DIRS = ("live2d", "vrm", "mmd", "pngtuber", "character_cards", "card_faces", "avatar_tools", "workshop")
WORKSHOP_CONFIG_NAME = "workshop_config.json"
WORKSHOP_CONFIG_PATH_FIELDS = (
    "default_workshop_folder", "user_mod_folder", "user_workshop_folder", "steam_workshop_path",
)
# Managed per-instance data that a configured Workshop folder must not overlap.
PRIVATE_DATA_DIRS = ("config", "state", "memory")
PROCESS_FIELDS = (("owner_pid", "owner_token"), ("pid", "pid_token"), ("shell_pid", "shell_token"))
GRACEFUL_SHUTDOWN_TIMEOUT = 50.0
OWNER_MAX_RELAUNCHES = 5
OWNER_RELAUNCH_READY_TIMEOUT = 120.0
OWNER_REGISTER_WAIT_S = 3.0
LAUNCHER_REGISTRATION_WAIT_S = 5.0
REBUILD_JOURNAL_PREFIX = ".rebuild-"
REMOVE_JOURNAL_PREFIX = ".remove-"
PORT_HANDOFF_JOURNAL_PREFIX = ".ports-"

# Local requests (health / runtime shutdown) must never go through an HTTP proxy.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ── Platform paths ───────────────────────────────────────────────────────────

def default_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "N.E.K.O-instances"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "N.E.K.O-instances"
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "N.E.K.O-instances"


def default_data_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / APP_NAME


def default_electron_config() -> Path | None:
    """The everyday Electron ``core_config.txt`` (used as a template)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        p = Path(base) / APP_NAME / "core_config.txt"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / APP_NAME / "core_config.txt"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
        p = Path(base) / APP_NAME / "core_config.txt"
    return p if p.is_file() else None


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _policy_selected_root_text(data_root: Path) -> str | None:
    try:
        policy = _read_json(data_root / "state" / "storage_policy.json")
    except (OSError, ValueError):
        return None
    if not isinstance(policy, dict):
        return None
    raw = str(policy.get("selected_root") or "").strip()
    return raw or None


def _committed_selected_root(data_root: Path) -> Path | None:
    """Read an absolute committed selected_root without probing its directory."""
    raw = _policy_selected_root_text(data_root)
    if raw is None:
        return None
    try:
        candidate = Path(raw).expanduser()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_absolute():
        return None
    return candidate


def _committed_anchor_root(data_root: Path) -> Path | None:
    """Read an absolute committed anchor_root without probing its directory."""
    try:
        policy = _read_json(data_root / "state" / "storage_policy.json")
    except (OSError, ValueError):
        return None
    if not isinstance(policy, dict):
        return None
    raw = str(policy.get("anchor_root") or "").strip()
    if not raw:
        return None
    try:
        candidate = Path(raw).expanduser()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_absolute():
        return None
    return candidate


def _selected_root_from_default_policy() -> Path | None:
    policy_path = default_data_root() / "state" / "storage_policy.json"
    try:
        policy = _read_json(policy_path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"storage policy is unreadable or invalid: {policy_path} ({exc}); "
            "fix it or pass --from-data explicitly"
        ) from exc
    if not isinstance(policy, dict):
        raise SystemExit(
            f"storage policy is not a JSON object: {policy_path}; "
            "fix it or pass --from-data explicitly"
        )
    if "selected_root" not in policy:
        return None
    raw = policy.get("selected_root")
    if not isinstance(raw, str) or not raw.strip():
        raise SystemExit(
            f"storage policy has an invalid selected_root: {raw!r}; "
            "fix it or pass --from-data explicitly"
        )
    raw = raw.strip()
    try:
        candidate = Path(raw).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(
            f"committed storage root is invalid: {raw!r} ({exc}); "
            "fix it or pass --from-data explicitly"
        ) from exc
    if not candidate.is_absolute():
        raise SystemExit(
            f"committed storage root is not an absolute path: {candidate}; "
            "fix it or pass --from-data explicitly"
        )
    try:
        available = candidate.is_dir()
    except OSError as exc:
        raise SystemExit(
            f"committed storage root is unavailable: {candidate} ({exc}); "
            "restore that directory or pass --from-data explicitly"
        ) from exc
    if not available:
        raise SystemExit(
            f"committed storage root is unavailable: {candidate}; "
            "restore that directory or pass --from-data explicitly"
        )
    return candidate


def _selected_root_from_profile_policy(profile: dict[str, Any]) -> Path | None:
    raw_data_root = str(profile.get("data_root") or "").strip()
    if not raw_data_root:
        return None
    try:
        data_root = Path(raw_data_root)
    except (TypeError, ValueError):
        return None
    return _committed_selected_root(data_root)


def default_source_data_root() -> Path:
    selected = _selected_root_from_default_policy()
    return selected if selected is not None else default_data_root()


def _is_within(path: Any, parent: Any) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except (OSError, ValueError):
        return False


# ── Manifest ─────────────────────────────────────────────────────────────────

def load_manifest(root: Path) -> dict[str, Any]:
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {"version": 1, "profiles": {}}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
        raise SystemExit(f"{path}: unexpected manifest shape")
    return data


def _restrict_file_permissions(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def save_manifest(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    path = root / MANIFEST_NAME
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fd = -1
            fh.write(payload)
    except BaseException:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    # The manifest stores shutdown/owner tokens.  Create the temporary file as
    # 0600 from the start (umask can only remove bits); keep the chmod as a
    # fallback for a pre-existing temp file, since os.open's mode only applies
    # when the file is created.  Windows relies on the per-user ACL inherited
    # by the default %LOCALAPPDATA% profile root.
    _restrict_file_permissions(tmp, 0o600)
    for attempt in range(6):
        try:
            tmp.replace(path)
            break
        except PermissionError:
            # Windows can briefly deny replacing a manifest that another
            # process (status / test polling) is reading at that instant.
            if attempt == 5:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.02 * (attempt + 1))


@contextmanager
def _manifest_lock(root: Path) -> Iterator[None]:
    """Cross-process lock around every read-modify-write of the manifest."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / (MANIFEST_NAME + ".lock")
    fh = open(lock_path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            deadline = time.monotonic() + 20.0
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise SystemExit(f"timed out waiting for manifest lock: {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def update_manifest(root: Path, mutate: Callable[[dict[str, Any]], Any]) -> Any:
    """Locked read → mutate → write. Never keep the dict across a wait."""
    with _manifest_lock(root):
        manifest = load_manifest(root)
        result = mutate(manifest)
        save_manifest(root, manifest)
        return result


def _update_profile_fields(manifest: dict[str, Any], name: str, fields: dict[str, Any]) -> bool:
    profile = manifest["profiles"].get(name)
    if profile is None:
        return False
    profile.update(fields)
    return True


def _rebuild_journal_path(root: Path, name: str) -> Path:
    return root / f"{REBUILD_JOURNAL_PREFIX}{name}.json"


def _remove_rebuild_journal(root: Path, name: str, build_id: str) -> None:
    """Remove the journal only while it still belongs to *build_id*."""
    with _manifest_lock(root):
        journal_path = _rebuild_journal_path(root, name)
        try:
            journal = read_json(journal_path)
        except (OSError, ValueError):
            return
        new_entry = journal.get("new_entry") if isinstance(journal, dict) else None
        if not isinstance(new_entry, dict) or new_entry.get("build_id") != build_id:
            return
        try:
            journal_path.unlink()
        except OSError:
            pass


def _cleanup_recovery_path(path: Path | None, label: str, journal_path: Path) -> None:
    """Remove one transaction path; a failed removal blocks the command."""
    if path is None or not path.exists():
        return
    try:
        shutil.rmtree(path)
    except OSError:
        pass
    if path.exists():
        raise SystemExit(
            f"cannot clean up {label} {path} while recovering {journal_path.name}; "
            "fix the filesystem problem and retry"
        )


def _unlink_journal(journal_path: Path) -> None:
    try:
        journal_path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise SystemExit(
            f"cannot remove journal {journal_path}: {exc}; fix the filesystem problem and retry"
        ) from exc


def _discard_port_journal(journal_path: Path) -> bool:
    """Best-effort cleanup: a committed port handoff must not kill the owner."""
    try:
        journal_path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        print(
            f"[multi-instance] warning: cannot remove port handoff journal "
            f"{journal_path}: {exc}; kept for later cleanup",
            file=sys.stderr,
        )
        return False


def _resolve_rebuild_journal_locked(
    root: Path, manifest: dict[str, Any], journal_path: Path, *, allow_live: bool = False,
) -> None:
    """Recover one transaction.  Caller holds the manifest lock."""
    try:
        journal = read_json(journal_path)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"cannot read rebuild journal {journal_path}: {exc}; fix it before running commands"
        ) from exc
    if not isinstance(journal, dict):
        raise SystemExit(f"malformed rebuild journal {journal_path}; fix it before running commands")
    name = str(journal.get("name") or "")
    if not NAME_RE.fullmatch(name) or journal_path.name != f"{REBUILD_JOURNAL_PREFIX}{name}.json":
        raise SystemExit(f"rebuild journal has an unexpected name: {journal_path}")

    def owned_path(raw: Any, prefix: str) -> Path | None:
        if not raw:
            return None
        try:
            path = Path(str(raw))
            if path.parent.resolve() != root.resolve():
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        return path if path.name.startswith(prefix) else None

    staging = owned_path(journal.get("staging"), f".{name}.staging-")
    if staging is None:
        raise SystemExit(f"rebuild journal has no valid staging path: {journal_path}")
    backup_raw = journal.get("backup")
    backup = owned_path(backup_raw, f".{name}.old-") if backup_raw else None
    if backup_raw and backup is None:
        raise SystemExit(f"rebuild journal has an invalid backup path: {journal_path}")

    target = root / name
    new_entry = journal.get("new_entry")
    current = manifest["profiles"].get(name)
    if "old_existed" in journal:
        old_existed = bool(journal.get("old_existed"))
        old_build_id = journal.get("old_build_id")
    elif current is None:
        raise SystemExit(
            f"rebuild journal {journal_path} predates old-entry fields and the profile is "
            "no longer registered; keep the backup and resolve it manually"
        )
    else:
        # Backward compatibility with journals written before old-entry fields.
        old_existed = True
        old_build_id = current.get("build_id") if isinstance(current, dict) else None
    committed = (
        isinstance(new_entry, dict)
        and bool(new_entry.get("build_id"))
        and isinstance(current, dict)
        and current.get("build_id") == new_entry.get("build_id")
    )
    if committed:
        _cleanup_recovery_path(staging, "staging directory", journal_path)
        _cleanup_recovery_path(backup, "backup directory", journal_path)
        _unlink_journal(journal_path)
        return

    if current is None:
        rollback_allowed = not old_existed
    else:
        rollback_allowed = bool(old_existed) and current.get("build_id") == old_build_id
    if not rollback_allowed:
        # The manifest moved on (profile removed, or rebuilt by another
        # generation): never restore old data over that decision; only remove
        # this transaction's leftovers.
        _cleanup_recovery_path(staging, "staging directory", journal_path)
        _cleanup_recovery_path(backup, "backup directory", journal_path)
        _unlink_journal(journal_path)
        return

    if isinstance(current, dict):
        live, unverified = _role_views(current)
        if unverified:
            raise SystemExit(
                _unverified_message(name, unverified)
                + f" (rebuild journal {journal_path.name} and backup kept for retry)"
            )
        if live:
            if allow_live:
                # `stop` may proceed so the verified processes can shut down;
                # the journal stays for the next command to retry recovery.
                return
            raise SystemExit(
                f"cannot recover interrupted rebuild of {name!r}: recorded process(es) are still "
                "running (" + ", ".join(f"{lbl} pid {pid}" for lbl, pid in live) + "); "
                f"stop them before continuing; rebuild journal {journal_path.name} and backup kept for retry"
            )

    rollback_error: OSError | None = None
    if backup is not None and backup.exists():
        if target.exists():
            _cleanup_recovery_path(target, "incomplete profile directory", journal_path)
        try:
            os.replace(backup, target)
        except OSError as exc:
            rollback_error = exc
    elif current is None and target.exists() and staging is not None and not staging.exists():
        # A brand-new profile was installed but never committed.
        _cleanup_recovery_path(target, "uncommitted profile directory", journal_path)
    elif current is not None and not target.exists():
        raise SystemExit(
            f"cannot recover interrupted rebuild of {name!r}: profile directory {target} is missing "
            "and no backup is available"
        )
    if rollback_error is not None:
        detail = f"backup kept at {backup}" if backup is not None else "no backup available"
        raise SystemExit(
            f"cannot recover interrupted rebuild of {name!r}: {rollback_error} ({detail}); "
            "fix the filesystem problem and retry"
        )
    _cleanup_recovery_path(staging, "staging directory", journal_path)
    _unlink_journal(journal_path)


def _recover_pending_rebuilds(root: Path, *, allow_live: bool = False) -> None:
    """Finish or roll back an init whose process died during its swap.

    The swap happens under the manifest lock: old directory → backup, staging
    → profile directory, manifest commit, then journal removal.  If the process
    dies between those steps, the journal left behind identifies the exact
    directories involved.  Recovery under the lock either cleans up a committed
    transaction (manifest already has the new build_id) or restores the old
    backup when the manifest still belongs to the old build.  Any unreadable
    journal or failed cleanup/restore aborts the command and keeps the journal.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        return
    with _manifest_lock(root):
        journals = sorted(root.glob(f"{REBUILD_JOURNAL_PREFIX}*.json"))
        if not journals:
            return
        manifest = load_manifest(root)
        for journal_path in journals:
            _resolve_rebuild_journal_locked(root, manifest, journal_path, allow_live=allow_live)


def _remove_journal_path(root: Path, name: str) -> Path:
    return root / f"{REMOVE_JOURNAL_PREFIX}{name}.json"


def _resolve_remove_journal_locked(
    root: Path, manifest: dict[str, Any], journal_path: Path, *, allow_live: bool = False,
) -> None:
    """Finish a committed profile removal whose process died mid-transaction."""
    try:
        journal = read_json(journal_path)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"cannot read removal journal {journal_path}: {exc}; fix it before running commands"
        ) from exc
    if not isinstance(journal, dict):
        raise SystemExit(f"malformed removal journal {journal_path}; fix it before running commands")
    name = str(journal.get("name") or "")
    if not NAME_RE.fullmatch(name) or journal_path.name != f"{REMOVE_JOURNAL_PREFIX}{name}.json":
        raise SystemExit(f"removal journal has an unexpected name: {journal_path}")
    expected_build = journal.get("build_id")
    current = manifest["profiles"].get(name)
    target = root / name
    if current is not None:
        if current.get("build_id") != expected_build:
            raise SystemExit(
                f"pending removal of {name!r} conflicts with the current profile build; "
                f"resolve {journal_path.name} manually"
            )
        live, unverified = _role_views(current)
        if unverified:
            raise SystemExit(
                _unverified_message(name, unverified)
                + f" (removal journal {journal_path.name} kept for retry)"
            )
        if live:
            if allow_live:
                # Let a verified `stop` shut the processes down first; keep the
                # removal journal for the next command to finish the removal.
                return
            raise SystemExit(
                f"pending removal of {name!r} but recorded process(es) are still running ("
                + ", ".join(f"{lbl} pid {pid}" for lbl, pid in live)
                + f"); stop them before continuing; removal journal {journal_path.name} kept for retry"
            )
    if target.exists():
        try:
            shutil.rmtree(target)
        except OSError:
            pass
        if target.exists():
            raise SystemExit(
                f"cannot finish pending removal of {name!r}: directory {target} could not be deleted; "
                "removal journal kept for retry"
            )
    if current is not None:
        manifest["profiles"].pop(name, None)
        save_manifest(root, manifest)
    _unlink_journal(journal_path)


def _recover_pending_removals(root: Path, *, allow_live: bool = False) -> None:
    root = Path(root).resolve()
    if not root.is_dir():
        return
    with _manifest_lock(root):
        journals = sorted(root.glob(f"{REMOVE_JOURNAL_PREFIX}*.json"))
        if not journals:
            return
        manifest = load_manifest(root)
        for journal_path in journals:
            _resolve_remove_journal_locked(root, manifest, journal_path, allow_live=allow_live)


def _port_handoff_journal_path(root: Path, name: str) -> Path:
    return root / f"{PORT_HANDOFF_JOURNAL_PREFIX}{name}.json"


def _validated_handoff_ports(journal_path: Path, raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise SystemExit(f"malformed port handoff journal {journal_path}; fix it before running commands")
    ports: dict[str, int] = {}
    for key in PORT_KEYS:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise SystemExit(
                f"malformed port handoff journal {journal_path}: invalid {key}"
            )
        ports[key] = value
    return ports


def _restore_committed_electron_ports(
    profile: dict[str, Any], journal_path: Path,
) -> None:
    """Repair a partial Electron port write from the manifest's committed ports.

    A journal must not be replayed onto a newer launcher, but discarding it
    while core_config.txt/port_config.json hold a partial older write would
    leave them inconsistent with the manifest until the next successful launch.
    """
    committed = profile.get("ports")
    if not isinstance(committed, dict) or not committed:
        _discard_port_journal(journal_path)
        return
    try:
        _write_electron_ports(profile, committed)
    except OSError as exc:
        raise OSError(
            f"cannot restore committed Electron ports for {profile.get('name')!r}: {exc}; "
            f"port handoff journal {journal_path.name} kept for retry"
        ) from exc
    _discard_port_journal(journal_path)


def _resolve_port_handoff_locked(
    root: Path, manifest: dict[str, Any], journal_path: Path, *, allow_stopped: bool = False,
) -> None:
    """Finish an Electron config + manifest port handoff interrupted mid-commit."""
    try:
        journal = read_json(journal_path)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"cannot read port handoff journal {journal_path}: {exc}; fix it before running commands"
        ) from exc
    if not isinstance(journal, dict):
        raise SystemExit(f"malformed port handoff journal {journal_path}; fix it before running commands")
    name = str(journal.get("name") or "")
    if not NAME_RE.fullmatch(name) or journal_path.name != f"{PORT_HANDOFF_JOURNAL_PREFIX}{name}.json":
        raise SystemExit(f"port handoff journal has an unexpected name: {journal_path}")
    instance_id = journal.get("instance_id")
    if not isinstance(instance_id, str) or not instance_id.strip():
        raise SystemExit(f"malformed port handoff journal {journal_path}: missing instance_id")
    journal_build = journal.get("build_id")
    if journal_build is not None and not isinstance(journal_build, str):
        raise SystemExit(f"malformed port handoff journal {journal_path}: invalid build_id")
    journal_launcher_pid = journal.get("launcher_pid")
    if journal_launcher_pid is not None and (
        isinstance(journal_launcher_pid, bool)
        or not isinstance(journal_launcher_pid, int)
        or journal_launcher_pid <= 0
    ):
        raise SystemExit(
            f"malformed port handoff journal {journal_path}: invalid launcher_pid"
        )
    journal_launcher_token = journal.get("launcher_token")
    if journal_launcher_token is not None and not isinstance(journal_launcher_token, str):
        raise SystemExit(
            f"malformed port handoff journal {journal_path}: invalid launcher_token"
        )
    ports = _validated_handoff_ports(journal_path, journal.get("ports"))
    current = manifest["profiles"].get(name)
    matches_instance = (
        isinstance(current, dict)
        and str(current.get("instance_id") or "") == instance_id
    )
    current_launcher_pid = current.get("pid") if isinstance(current, dict) else None
    current_launcher_token = current.get("pid_token") if isinstance(current, dict) else None
    journal_identity_complete = (
        journal_launcher_pid is not None and journal_launcher_token not in (None, "")
    )
    current_identity_complete = (
        current_launcher_pid not in (None, "", 0)
        and current_launcher_token not in (None, "")
    )
    launcher_matches = (
        journal_identity_complete
        and current_identity_complete
        and current_launcher_pid == journal_launcher_pid
        and str(current_launcher_token or "") == str(journal_launcher_token or "")
    )
    # Only a complete identity in both places can prove that the still
    # registered launcher is a different generation.  Missing identity fields
    # are "unknown", not proof of replacement: the original launcher may have
    # exited and the owner may have cleared its pid/token while keeping the
    # instance id.  Such journals stay for ready-record or post-stop recovery.
    confirmed_successor = (
        matches_instance and journal_identity_complete
        and current_identity_complete and not launcher_matches
    )
    # Stop clears the generation id after stopping the verified processes.  A
    # journal that belongs to that stopped build can still repair its Electron
    # config; post-stop recovery also accepts older journals without build_id.
    matches_stopped = (
        isinstance(current, dict)
        and not str(current.get("instance_id") or "")
        and (
            (journal_build is not None and journal_build == str(current.get("build_id") or ""))
            or (allow_stopped and journal_build is None)
        )
    )
    if matches_stopped:
        apply_journal = True
    elif launcher_matches:
        apply_journal = True
    elif confirmed_successor:
        apply_journal = False
    elif not matches_instance:
        # The profile was removed or moved to a new generation.
        apply_journal = False
    elif not _ready_launcher_matches_journal(current, ports):
        # Identity is incomplete or the launcher exited; no successor was
        # proven.  Keep the journal for a later ready record or post-stop
        # recovery instead of replaying or discarding it.
        return
    else:
        apply_journal = True
    if not apply_journal:
        # Do not replay the old ports, but repair any partial Electron write
        # from the manifest's last committed ports before discarding the log.
        if isinstance(current, dict):
            _restore_committed_electron_ports(current, journal_path)
        else:
            _discard_port_journal(journal_path)
        return
    try:
        _write_electron_ports(current, ports)
        current["ports"] = ports
        save_manifest(root, manifest)
    except OSError as exc:
        raise OSError(
            f"cannot complete port handoff for {name!r}: {exc}; "
            f"port handoff journal {journal_path.name} kept for retry"
        ) from exc
    _discard_port_journal(journal_path)


def _recover_pending_port_handoffs(
    root: Path, *, allow_live: bool = False, allow_stopped: bool = False,
) -> None:
    root = Path(root).resolve()
    if not root.is_dir():
        return
    with _manifest_lock(root):
        journals = sorted(root.glob(f"{PORT_HANDOFF_JOURNAL_PREFIX}*.json"))
        if not journals:
            return
        manifest = load_manifest(root)
        for journal_path in journals:
            try:
                _resolve_port_handoff_locked(
                    root, manifest, journal_path, allow_stopped=allow_stopped,
                )
            except OSError as exc:
                if not allow_live:
                    raise SystemExit(
                        f"{exc}; fix it before running commands"
                    ) from exc
                print(
                    f"[multi-instance] warning: {exc}; continuing without repairing ports",
                    file=sys.stderr,
                )


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ── Local HTTP ───────────────────────────────────────────────────────────────

def http_get_json(url: str, timeout: float = 2.0) -> Any | None:
    try:
        with _LOCAL_OPENER.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _post_json(
    url: str, payload: Any, headers: dict[str, str] | None = None, timeout: float = 5.0,
) -> tuple[int, Any]:
    body = json.dumps(payload if payload is not None else {}).encode("utf-8")
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=body, headers=request_headers, method="POST")
    try:
        with _LOCAL_OPENER.open(request, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw) if raw.strip() else None
            except ValueError:
                parsed = None
            return int(getattr(resp, "status", 0) or 0), parsed
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", "replace")
            parsed = json.loads(raw) if raw.strip() else None
        except Exception:
            parsed = None
        return int(exc.code), parsed
    except (OSError, ValueError, http.client.HTTPException):
        return 0, None


def fetch_health(port: Any, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        return None
    data = http_get_json(f"http://127.0.0.1:{port_i}/health", timeout=timeout)
    return data if isinstance(data, dict) else None


def _health_matches(health: Any, expected_instance_id: Any) -> bool:
    return (
        isinstance(health, dict)
        and health.get("service") == "main"
        and str(health.get("instance_id") or "") == str(expected_instance_id)
    )


# ── Processes ────────────────────────────────────────────────────────────────

def _ps_query(pid: int) -> tuple[str, str | None]:
    """Return ``(state, lstart)`` from ``ps`` with LC_ALL=C and TZ=UTC.

    ``state`` is ``alive`` (with the raw lstart text), ``dead`` for a zombie,
    or ``unknown`` when the query itself failed (timeout, permission, missing
    ps, ...).  The caller must not turn ``unknown`` into "the process exited".
    """
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        res = subprocess.run(
            ["ps", "-o", "stat=,lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
            env=env,
        )
    except Exception:
        return ("unknown", None)
    if res.returncode != 0:
        return ("unknown", None)
    text = res.stdout.strip()
    if not text:
        return ("unknown", None)
    state, _, started = text.partition(" ")
    if state.startswith("Z"):
        return ("dead", None)
    started = started.strip()
    if not started:
        return ("unknown", None)
    return ("alive", started)


def _ps_start_token(pid: int) -> str | None:
    """Raw fallback start token for systems without /proc (macOS and friends)."""
    state, started = _ps_query(pid)
    return started if state == "alive" else None


def _ps_start_state(pid: int) -> tuple[str, str | None]:
    state, started = _ps_query(pid)
    if state == "alive" and started:
        return ("alive", PS_UTC_TOKEN_PREFIX + started)
    return (state, None)


def _looks_like_ps_start_token(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return bool(PS_LSTART_RE.match(" ".join(value.split())))


def _ps_token_origin(value: Any) -> str | None:
    """Return ``utc`` for a marked ps token, ``legacy`` for an unmarked one."""
    if not isinstance(value, str):
        return None
    if value.startswith(PS_UTC_TOKEN_PREFIX):
        body = value[len(PS_UTC_TOKEN_PREFIX):]
        return "utc" if _looks_like_ps_start_token(body) else None
    return "legacy" if _looks_like_ps_start_token(value) else None


def _posix_pid_exists(pid: int) -> bool | None:
    """Probe existence with ``kill(pid, 0)`` (POSIX only).

    True also covers a zombie or an unreadable process; False confirms there
    is no such process; None means the probe itself was inconclusive.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _windows_start_state(pid: int) -> tuple[str, str | None]:
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # ERROR_INVALID_PARAMETER (87) means the PID does not exist;
            # access denied/transient failures are "cannot verify", not dead.
            # _process_liveness may still prove a recycled PID with the
            # psutil system-process-table creation time fallback.
            return ("dead", None) if ctypes.get_last_error() == 87 else ("unknown", None)
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return ("unknown", None)
            if code.value != 259:
                return ("dead", None)  # not STILL_ACTIVE
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not k32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_time),
                ctypes.byref(kernel), ctypes.byref(user),
            ):
                return ("unknown", None)
            return ("alive", f"{creation.dwHighDateTime:08x}{creation.dwLowDateTime:08x}")
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ("unknown", None)


_WINDOWS_FILETIME_EPOCH_DELTA_S = 11644473600.0
_WINDOWS_FILETIME_TICKS_PER_S = 10_000_000
_WINDOWS_CREATE_TIME_TOLERANCE_S = 2.0


def _windows_filetime_seconds(value: Any) -> float | None:
    """Convert a recorded Windows FILETIME token into Unix seconds."""
    text = str(value).strip().lower()
    if len(text) != 16 or any(ch not in "0123456789abcdef" for ch in text):
        return None
    try:
        ticks = int(text, 16)
    except ValueError:
        return None
    if ticks <= 0:
        return None
    return ticks / _WINDOWS_FILETIME_TICKS_PER_S - _WINDOWS_FILETIME_EPOCH_DELTA_S


def _windows_fallback_creation_time(pid: int) -> float | None:
    """Creation time via psutil, which can query the system process table.

    Used only after OpenProcess was denied/otherwise failed.  ``None`` means
    the fallback itself could not provide a time.
    """
    if sys.platform != "win32":
        return None
    try:
        import psutil
        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _windows_fallback_proves_recycled(pid: int, token: Any) -> bool:
    recorded = _windows_filetime_seconds(token)
    if recorded is None:
        return False
    actual = _windows_fallback_creation_time(pid)
    if actual is None:
        return False
    return abs(actual - recorded) > _WINDOWS_CREATE_TIME_TOLERANCE_S


def _posix_start_state(pid: int) -> tuple[str, str | None]:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    else:
        try:
            after = stat.rsplit(")", 1)[1].split()
        except IndexError:
            return ("unknown", None)
        if not after:
            return ("unknown", None)
        if after[0] in ("Z", "X", "x"):
            return ("dead", None)  # zombie / dead
        if len(after) <= 19 or not after[19]:
            return ("unknown", None)
        return ("alive", after[19])  # field 22: starttime, stable for the process lifetime

    # No /proc entry or unreadable /proc: distinguish "gone" from "cannot
    # query" before falling back to ps (macOS has no /proc at all).
    exists = _posix_pid_exists(pid)
    if exists is False:
        return ("dead", None)
    state, token = _ps_start_state(pid)
    if state == "dead":
        return ("dead", None)  # ps explicitly reports a zombie
    if state == "alive":
        return ("alive", token)
    return ("unknown", None)


def _proc_start_state(pid: Any) -> tuple[str, str | None]:
    """Return ``(state, token)`` for ``pid``: alive, dead, or unknown.

    ``dead`` means the process is confirmed absent/gone/zombie.  ``unknown``
    means the OS query failed (permission, timeout, ps error, unreadable
    /proc) and the caller must not treat it as exited.
    """
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return ("dead", None)
    if pid_i <= 0:
        return ("dead", None)
    if sys.platform == "win32":
        return _windows_start_state(pid_i)
    return _posix_start_state(pid_i)


def _proc_start_token(pid: Any) -> str | None:
    """A value identifying *this incarnation* of ``pid`` (process creation time).

    ``None`` means the process is dead or its identity could not be queried;
    callers that must distinguish those cases use :func:`_proc_start_state`.
    """
    state, token = _proc_start_state(pid)
    return token if state == "alive" else None


def _process_liveness(pid: Any, token: Any) -> str:
    """Classify a recorded process as ``alive``, ``dead`` or ``unknown``.

    ``unknown`` is used when the process existence query itself failed, and
    when a token's origin is ambiguous.  New macOS ``ps`` tokens are marked
    ``utc:``.  Unmarked lstart tokens may be old local-time tokens or
    unmarked UTC tokens from an earlier revision, so a match against either
    query cannot prove identity; they never authorize a signal.  A mismatch
    between two same-format non-ps tokens is still proof of a recycled PID.
    """
    if pid in (None, "", 0):
        return "dead"
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return "dead"
    if pid_i <= 0:
        return "dead"
    state, current = _proc_start_state(pid_i)
    if state == "dead":
        return "dead"
    if state == "unknown":
        # Windows can deny OpenProcess for a system-owned PID.  A psutil
        # creation-time lookup may still show that the PID was reincarnated
        # long after the recorded FILETIME; a matching (or unavailable) time
        # stays unknown and never authorizes a signal.
        if _windows_fallback_proves_recycled(pid_i, token):
            return "dead"
        return "unknown"
    if token in (None, ""):
        return "unknown"
    current_text = str(current)
    stored_text = str(token)
    stored_origin = _ps_token_origin(stored_text)
    current_origin = _ps_token_origin(current_text)
    if current_text == stored_text:
        # Unmarked ps tokens have no reliable timezone origin.
        return "unknown" if stored_origin == "legacy" else "alive"
    if stored_origin is None and current_origin is None:
        return "dead"
    if stored_origin != current_origin:
        return "unknown"
    if stored_origin == "utc":
        stored_body = stored_text[len(PS_UTC_TOKEN_PREFIX):]
        current_body = current_text[len(PS_UTC_TOKEN_PREFIX):]
        if " ".join(stored_body.split()) == " ".join(current_body.split()):
            return "alive"
        return "dead"
    return "unknown"


def _alive(pid: Any, token: Any = None) -> bool:
    """True only when *pid* is alive **and** its start token matches ours."""
    return _process_liveness(pid, token) == "alive"


def _role_states(profile: dict[str, Any]) -> list[tuple[str, int | None, str]]:
    """Query each recorded role exactly once and return its liveness state."""
    states: list[tuple[str, int | None, str]] = []
    for label, kp, kt in (("owner", "owner_pid", "owner_token"),
                          ("backend", "pid", "pid_token"),
                          ("shell", "shell_pid", "shell_token")):
        pid_raw = profile.get(kp)
        if pid_raw in (None, "", 0):
            states.append((label, None, "dead"))
            continue
        try:
            pid = int(pid_raw)
        except (TypeError, ValueError):
            states.append((label, None, "dead"))
            continue
        if pid <= 0:
            states.append((label, None, "dead"))
            continue
        states.append((label, pid, _process_liveness(pid, profile.get(kt))))
    return states


def _role_views(
    profile: dict[str, Any],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Return ``(live, unverified)`` from one query per role."""
    live: list[tuple[str, int]] = []
    unverified: list[tuple[str, int]] = []
    for label, pid, state in _role_states(profile):
        if pid is None:
            continue
        if state == "alive":
            live.append((label, pid))
        elif state == "unknown":
            unverified.append((label, pid))
    return live, unverified


def _live_roles(profile: dict[str, Any]) -> list[tuple[str, int]]:
    return _role_views(profile)[0]


def _unverified_live_roles(profile: dict[str, Any]) -> list[tuple[str, int]]:
    """Recorded live processes whose identity cannot be verified.

    This covers a missing start token, an unmarked legacy macOS ``ps`` token
    with no reliable timezone origin, and any process-existence query that
    failed.  Such a PID is never signalled, but it also must not be treated as
    dead: destructive commands refuse while one is still alive.
    """
    return _role_views(profile)[1]


def _launch_reservation_info(profile: dict[str, Any]) -> tuple[str, int] | None:
    """Return ``(state, pid)`` while a launch command still holds its reservation.

    A launch records its own process identity before spawning the owner/backend, so
    two launches cannot both pass the unlocked liveness check and then overwrite the
    process records of the other.  ``live`` means the start token matches; ``unknown``
    means the PID is alive but has no recorded/verifiable token (missing or legacy)
    and is therefore still blocking.
    """
    pid, token = profile.get("launch_pid"), profile.get("launch_token")
    if pid in (None, "", 0):
        return None
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None
    state = _process_liveness(pid_i, token)
    if state == "alive":
        return ("live", pid_i)
    if state == "unknown":
        return ("unknown", pid_i)
    return None


def _unverified_message(name: str, unverified: list[tuple[str, int]]) -> str:
    detail = ", ".join(f"{label} pid {pid}" for label, pid in unverified)
    return (f"{name or '?'}: recorded process(es) have no start token, an unverifiable "
            f"legacy token, or an unreadable identity query and may still be alive ({detail}); "
            "refusing destructive action. Verify those processes have exited, then remove "
            "their pid fields from the manifest.")


def _clear_profile_process_fields(
    root: Path, name: str, snapshot: dict[str, Any], labels_to_clear: set[str], *,
    clear_instance: bool,
) -> None:
    """Clear fields only when the manifest still holds the snapshot's processes."""
    def mutate(manifest: dict[str, Any]) -> None:
        entry = manifest["profiles"].get(name)
        if not entry:
            return
        for label, kp, kt in (("owner", "owner_pid", "owner_token"),
                              ("backend", "pid", "pid_token"),
                              ("shell", "shell_pid", "shell_token")):
            if (label in labels_to_clear
                    and entry.get(kp) == snapshot.get(kp)
                    and entry.get(kt) == snapshot.get(kt)):
                entry[kp] = None
                entry[kt] = None
        if not clear_instance or entry.get("instance_id") != snapshot.get("instance_id"):
            return
        reservation = _launch_reservation_info(entry)
        if reservation is not None and reservation[1] != os.getpid():
            return
        for _label, kp, kt in (("owner", "owner_pid", "owner_token"),
                               ("backend", "pid", "pid_token"),
                               ("shell", "shell_pid", "shell_token")):
            if (entry.get(kp) not in (None, snapshot.get(kp))
                    or entry.get(kt) not in (None, snapshot.get(kt))):
                return
        for kp in ("launch_pid", "launch_token"):
            if entry.get(kp) not in (None, snapshot.get(kp)):
                return
        entry["instance_id"] = None
        entry["shutdown_token"] = None
        entry["stopping"] = False
        entry["launch_pid"] = None
        entry["launch_token"] = None

    update_manifest(root, mutate)


def _terminate(pid: int, token: str, *, group: bool) -> None:
    if not _alive(pid, token):
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    import signal

    def _signal(sig: int) -> None:
        try:
            if group:
                pgid = os.getpgid(pid)
                if pgid == pid:
                    os.killpg(pgid, sig)
                    return
            os.kill(pid, sig)
        except OSError:
            pass

    _signal(signal.SIGTERM)
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline and _alive(pid, token):
        time.sleep(0.1)
    if _alive(pid, token):
        _signal(signal.SIGKILL)


def _graceful_backend_shutdown(profile: dict[str, Any], *, timeout: float = GRACEFUL_SHUTDOWN_TIMEOUT) -> bool:
    """Ask the backend to shut down through its authenticated runtime endpoint.

    Returns True only when the request was accepted and owner + backend have
    exited before ``timeout``.  Any failure returns False so the caller falls
    back to terminating the process tree.
    """
    token = str(profile.get("shutdown_token") or "")
    if not token:
        return False

    def _states() -> tuple[str, str]:
        return (
            _process_liveness(profile.get("owner_pid"), profile.get("owner_token")),
            _process_liveness(profile.get("pid"), profile.get("pid_token")),
        )

    owner_state, backend_state = _states()
    if "unknown" in (owner_state, backend_state):
        return False
    if owner_state != "alive" and backend_state != "alive":
        return True
    ports = profile.get("ports") if isinstance(profile.get("ports"), dict) else {}
    try:
        port = int(ports.get("MAIN_SERVER_PORT"))
    except (TypeError, ValueError):
        return False
    headers = {"X-Neko-Runtime-Shutdown-Token": token}
    instance_id = str(profile.get("instance_id") or "")
    if instance_id:
        headers["X-Neko-Instance-Id"] = instance_id
    # The port may belong to another listener after a delegated storage restart or
    # if the manifest is stale.  Never hand the shutdown credential to an endpoint
    # that has not proved it is this instance's main service.
    health = fetch_health(port)
    if instance_id:
        if not _health_matches(health, instance_id):
            return False
    elif not (isinstance(health, dict) and health.get("service") == "main"):
        return False
    status, body = _post_json(f"http://127.0.0.1:{port}/api/runtime/shutdown", {}, headers)
    if status not in (200, 202) or not isinstance(body, dict) or body.get("success") is not True:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        owner_state, backend_state = _states()
        if owner_state != "alive" and backend_state != "alive":
            if "unknown" not in (owner_state, backend_state):
                return True
            # A transient identity-query failure must not cut the graceful
            # exit wait short; keep waiting until the deadline and let the
            # caller re-check the final states before falling back.
        time.sleep(0.25)
    return False


def _shutdown_profile(profile: dict[str, Any], root: Path, *, timeout: float = 12.0) -> bool:
    """Stop owner/backend/shell (token-verified), gracefully when possible."""
    name = profile.get("name")
    role_states = _role_states(profile)
    unverified = [
        (label, pid) for label, pid, state in role_states
        if state == "unknown" and pid is not None
    ]
    if unverified:
        print(_unverified_message(str(name or "?"), unverified), file=sys.stderr)
        return False
    reservation = _launch_reservation_info(profile)
    if reservation is not None and reservation[1] != os.getpid():
        print(f"{name or '?'}: launch pid {reservation[1]} is still in progress; "
              "not stopping", file=sys.stderr)
        return False
    if name:
        def _mark_stopping(manifest: dict[str, Any]) -> bool:
            entry = manifest["profiles"].get(name)
            if not isinstance(entry, dict):
                return False
            if entry.get("instance_id") != profile.get("instance_id"):
                return False
            if entry.get("build_id") != profile.get("build_id"):
                return False
            # The owner may register a successor PID before committing the
            # actual ports.  Never send this snapshot's shutdown request to a
            # stale port: abort and let the caller re-read the manifest.
            if entry.get("ports") != profile.get("ports"):
                return False
            for kp, kt in (("owner_pid", "owner_token"),
                           ("pid", "pid_token"),
                           ("shell_pid", "shell_token"),
                           ("launch_pid", "launch_token")):
                if entry.get(kp) != profile.get(kp) or entry.get(kt) != profile.get(kt):
                    return False
            entry["stopping"] = True
            return True

        if not update_manifest(root, _mark_stopping):
            print(f"{name}: profile changed while stopping; abandoning stop", file=sys.stderr)
            return False
    graceful = False
    live_backend = any(
        label in ("owner", "backend") and state == "alive"
        for label, _pid, state in role_states
    )
    if live_backend and profile.get("shutdown_token"):
        shutdown_profile = profile
        ready_ports = _ready_launcher_ports(profile)
        if ready_ports is not None and ready_ports != profile.get("ports"):
            expected = str(profile.get("instance_id") or "")
            health = fetch_health(ready_ports["MAIN_SERVER_PORT"])
            if expected and _health_matches(health, expected):
                # The successor is ready on alternate ports before the owner
                # could commit them; shut it down gracefully on those ports.
                shutdown_profile = dict(profile, ports=ready_ports)
        try:
            graceful = _graceful_backend_shutdown(shutdown_profile)
        except Exception as exc:  # noqa: BLE001 - fall back to the process tree
            print(f"warning: graceful shutdown request failed: {exc}", file=sys.stderr)
            graceful = False
    for label, kp, kt, group in (("owner", "owner_pid", "owner_token", True),
                                 ("backend", "pid", "pid_token", False),
                                 ("shell", "shell_pid", "shell_token", True)):
        pid, tok = profile.get(kp), profile.get(kt)
        if not pid:
            continue
        if not tok:
            if _process_liveness(pid, None) != "dead":
                print(f"warning: {label} pid {pid} has no recorded start token; not signalling it",
                      file=sys.stderr)
            continue
        if not _alive(pid, tok):
            continue
        if graceful and label in ("owner", "backend"):
            # The graceful request already stopped these; if one is somehow
            # still alive, fall through to the timeout/failure path below.
            continue
        if graceful and label == "shell":
            _terminate(int(pid), str(tok), group=group)
            continue
        _terminate(int(pid), str(tok), group=group)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and _live_roles(profile):
        time.sleep(0.2)
    still: list[tuple[str, int]] = []
    seen_roles: set[str] = set()
    for label, pid, state in _role_states(profile):
        # alive or unknown must both keep the record; only confirmed dead may
        # be cleared below.
        if state != "dead" and pid is not None:
            still.append((label, pid))
            seen_roles.add(label)
    if name:
        try:
            current = load_manifest(root)["profiles"].get(name)
        except (OSError, ValueError, SystemExit):
            current = None
        if (
            isinstance(current, dict)
            and current.get("instance_id") == profile.get("instance_id")
            and current.get("build_id") == profile.get("build_id")
        ):
            # A shell/backend/owner may have been registered after this call
            # took its snapshot.  Re-read every role before deciding that stop
            # succeeded; never report success while a successor is still live.
            for label, pid, state in _role_states(current):
                if state != "dead" and pid is not None and label not in seen_roles:
                    still.append((label, pid))
                    seen_roles.add(label)
    still_labels = {label for label, _ in still}
    dead_labels = {"owner", "backend", "shell"} - still_labels
    if name:
        _clear_profile_process_fields(root, name, profile, dead_labels, clear_instance=not still)
    if still:
        print(f"{name or '?'}: still running after stop: "
              + ", ".join(f"{lbl} pid {pid}" for lbl, pid in still), file=sys.stderr)
        return False
    return True


# ── Ports ────────────────────────────────────────────────────────────────────

def port_is_free(port: int) -> bool:
    for family, addr in ((socket.AF_INET, "127.0.0.1"),):
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex((addr, port)) == 0:
                return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


def ports_for_base(base: int) -> dict[str, int]:
    return {key: base + PORT_DELTAS[key] for key in PORT_KEYS}


def _profile_ports_used(profile: dict[str, Any]) -> set[int]:
    used: set[int] = set()
    for value in (profile.get("ports") or {}).values():
        try:
            used.add(int(value))
        except (TypeError, ValueError):
            pass
    try:
        used.update(ports_for_base(int(profile.get("port_base"))).values())
    except (TypeError, ValueError):
        pass
    return used


def _validate_port_base_range(base: Any) -> None:
    if (not isinstance(base, int) or isinstance(base, bool) or base < 1
            or base + max(PORT_DELTAS.values()) > 65535):
        raise SystemExit("--port-base must keep base..base+5 within 1..65535")


def _port_base_conflicts(base: int, manifest: dict[str, Any], *, ignore: str | None = None) -> list[tuple[str, list[int]]]:
    ports = set(ports_for_base(base).values())
    conflicts: list[tuple[str, list[int]]] = []
    for name, profile in manifest["profiles"].items():
        if name == ignore:
            continue
        overlap = ports & _profile_ports_used(profile)
        if overlap:
            conflicts.append((name, sorted(overlap)))
    return conflicts


def _busy_ports(base: int) -> list[int]:
    return [port for port in sorted(set(ports_for_base(base).values())) if not port_is_free(port)]


def choose_port_base(manifest: dict[str, Any], *, ignore: str | None = None) -> int:
    used = {
        int(profile.get("port_base", BASE_PORT))
        for name, profile in manifest["profiles"].items()
        if name != ignore
    }
    occupied: set[int] = set()
    for name, profile in manifest["profiles"].items():
        if name != ignore:
            occupied |= _profile_ports_used(profile)
    base = BASE_PORT
    max_base = 65535 - max(PORT_DELTAS.values())
    while base <= max_base:
        ports = ports_for_base(base)
        values = set(ports.values())
        if (base not in used and not (values & occupied)
                and all(port_is_free(port) for port in values)):
            return base
        base += PORT_STRIDE
    raise SystemExit("no free port block within 1..65535; pass --port-base explicitly")


# ── Launcher record / readiness ──────────────────────────────────────────────

def launcher_record_path(profile: dict[str, Any]) -> Path:
    return Path(profile["runtime_dir"]) / LAUNCHER_RECORD_NAME


def read_launcher_record(profile: dict[str, Any]) -> dict[str, Any] | None:
    try:
        record = read_json(launcher_record_path(profile))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _ports_from_launcher_record(
    record: dict[str, Any], fallback_ports: dict[str, Any],
) -> dict[str, int] | None:
    raw_ports = record.get("ports") if isinstance(record.get("ports"), dict) else {}
    internal = record.get("internal_ports") if isinstance(record.get("internal_ports"), dict) else {}
    resolved: dict[str, int] = {}
    for key in ("MAIN_SERVER_PORT", "MEMORY_SERVER_PORT", "TOOL_SERVER_PORT"):
        try:
            value = int(raw_ports.get(key))
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        resolved[key] = value
    try:
        plugin_port = int(internal.get("USER_PLUGIN_SERVER_PORT"))
    except (TypeError, ValueError):
        try:
            plugin_port = int((fallback_ports or {}).get("USER_PLUGIN_SERVER_PORT"))
        except (TypeError, ValueError):
            return None
    resolved["USER_PLUGIN_SERVER_PORT"] = plugin_port
    return resolved


def _launcher_record_pid(record: dict[str, Any]) -> int | None:
    try:
        pid = int(record.get("pid"))
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _launcher_record_parent_pid(record: dict[str, Any]) -> int | None:
    """The Windows venv python.exe wrapper may be the manifest-registered pid."""
    try:
        pid = int(record.get("parent_pid"))
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _ready_launcher_info(
    profile: dict[str, Any],
) -> tuple[dict[str, Any], int, dict[str, int]] | None:
    """The live ready launcher record (identity + ports) of this generation."""
    instance_id = str(profile.get("instance_id") or "")
    if not instance_id or not str(profile.get("runtime_dir") or "").strip():
        return None
    record = read_launcher_record(profile)
    if not isinstance(record, dict) or record.get("state") != "ready":
        return None
    if str(record.get("instance_id") or "") != instance_id:
        return None
    record_pid = _launcher_record_pid(record)
    if record_pid is None or _proc_start_state(record_pid)[0] == "dead":
        return None
    ports = _ports_from_launcher_record(record, profile.get("ports") or {})
    if ports is None:
        return None
    return record, record_pid, ports


def _ready_launcher_ports(profile: dict[str, Any]) -> dict[str, int] | None:
    """Ports from a ready launcher record of this generation, if any.

    During an owner relaunch the successor may already be ready on alternate
    ports while the manifest still has the pre-restart ports.  A stop must use
    those actual ports to issue an orderly shutdown rather than falling back to
    killing the process because the stale port fails its health check.
    """
    info = _ready_launcher_info(profile)
    return info[2] if info is not None else None


def _ready_launcher_matches_journal(
    profile: dict[str, Any], ports: dict[str, int],
) -> bool:
    """Whether the current live ready launcher reports the journal's ports.

    Used only while the journal's launcher identity is incomplete (legacy
    journal or the original launcher exited and its pid/token were cleared).
    A real successor may have a different ready record, in which case the
    journal must stay untouched instead of being replayed or discarded.
    """
    info = _ready_launcher_info(profile)
    if info is None:
        return False
    record, record_pid, record_ports = info
    if record_ports != ports:
        return False
    current_pid = profile.get("pid")
    if current_pid not in (None, "", 0):
        try:
            current_pid_i = int(current_pid)
        except (TypeError, ValueError):
            return False
        accepted = {record_pid}
        parent_pid = _launcher_record_parent_pid(record)
        if parent_pid is not None:
            accepted.add(parent_pid)
        if current_pid_i not in accepted:
            return False
    return True


def wait_for_launch_ready(
    profile: dict[str, Any],
    expected_instance_id: str,
    timeout: float,
    *,
    watch_pid: int | None = None,
) -> tuple[dict[str, Any], dict[str, int]] | None:
    """Wait until *our* launcher record is ready and /health confirms its id."""
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        if watch_pid is not None and _process_liveness(watch_pid, None) == "dead":
            return None
        record = read_launcher_record(profile)
        if (
            isinstance(record, dict)
            and record.get("state") == "ready"
            and str(record.get("instance_id") or "") == str(expected_instance_id)
            and _launcher_record_pid(record) is not None
        ):
            ports = _ports_from_launcher_record(record, profile.get("ports") or {})
            if ports is not None:
                health = fetch_health(ports["MAIN_SERVER_PORT"])
                if _health_matches(health, expected_instance_id):
                    return record, ports
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    return None


# ── Profile initialisation ───────────────────────────────────────────────────

def _pick_role(chars: dict[str, Any], role: str, keep_roles: bool, *, mutate: bool) -> dict[str, Any]:
    nekos = chars.get("猫娘")
    if not isinstance(nekos, dict) or not nekos:
        raise SystemExit("characters.json has no 猫娘 entries")
    if role not in nekos:
        raise SystemExit(f"role {role!r} not found; available: {', '.join(nekos)}")
    if not mutate:
        return chars
    if not keep_roles:
        chars["猫娘"] = {role: nekos[role]}
    chars["当前猫娘"] = role
    return chars


def _load_electron_template(explicit: str | None) -> dict[str, Any]:
    tpl_path = Path(explicit).expanduser().resolve() if explicit else default_electron_config()
    if tpl_path and tpl_path.is_file():
        try:
            loaded = read_json(tpl_path)
            if isinstance(loaded, dict):
                return loaded
        except (OSError, ValueError):
            pass
    return {}


def _write_electron_ports(profile: dict[str, Any], ports: dict[str, int]) -> None:
    user_data = Path(profile["user_data_dir"])
    core_path = user_data / "core_config.txt"
    try:
        core = read_json(core_path)
    except FileNotFoundError:
        core = {}
    except (OSError, ValueError) as exc:
        raise OSError(f"cannot read {core_path}: {exc}") from exc
    if not isinstance(core, dict):
        raise OSError(f"{core_path}: unexpected Electron config shape")
    core["customPorts"] = ports
    core["customUrls"] = None
    core["apiBaseUrl"] = f"http://localhost:{ports['MAIN_SERVER_PORT']}/"
    write_json(core_path, core)
    write_json(user_data / "port_config.json", ports)


def _commit_launch_ready(
    root: Path, name: str, instance_id: str, actual_ports: dict[str, int],
    *, observed_launcher_pid: int, observed_parent_pid: int | None = None,
    expected_owner_pid: int | None = None, expected_owner_token: str | None = None,
) -> dict[str, Any] | None:
    """Commit actual ports + Electron config only if this launch still owns the profile.

    ``observed_launcher_pid``/``observed_parent_pid`` come from the ready
    record; the manifest may register either the launcher pid or its Windows
    venv wrapper parent, but the registered identity must be one we actually
    observed -- never just whatever launcher the manifest names at commit time.
    When the instance and expected owner still match but the owner has not
    registered its new launcher yet, release the lock and retry briefly rather
    than abandoning a first launch; a registered but different launcher is a
    confirmed successor and is rejected immediately.
    """
    if isinstance(observed_launcher_pid, bool):
        return None
    try:
        observed_pid = int(observed_launcher_pid)
    except (TypeError, ValueError):
        return None
    if observed_pid <= 0:
        return None
    observed_pids = {observed_pid}
    if observed_parent_pid is not None:
        if isinstance(observed_parent_pid, bool):
            return None
        try:
            parent_pid = int(observed_parent_pid)
        except (TypeError, ValueError):
            return None
        if parent_pid > 0:
            observed_pids.add(parent_pid)
    expected_owner_pid_i: int | None = None
    if expected_owner_pid is not None:
        if isinstance(expected_owner_pid, bool):
            return None
        try:
            expected_owner_pid_i = int(expected_owner_pid)
        except (TypeError, ValueError):
            return None
        if expected_owner_pid_i <= 0:
            return None
    deadline = time.monotonic() + max(0.0, float(LAUNCHER_REGISTRATION_WAIT_S))
    while True:
        with _manifest_lock(root):
            manifest = load_manifest(root)
            entry = manifest["profiles"].get(name)
            if not isinstance(entry, dict) or str(entry.get("instance_id") or "") != str(instance_id):
                return None
            if entry.get("stopping"):
                return None
            if expected_owner_pid_i is not None:
                try:
                    current_owner_pid = int(entry.get("owner_pid"))
                except (TypeError, ValueError):
                    return None
                if current_owner_pid != expected_owner_pid_i:
                    return None
                if (
                    expected_owner_token is not None
                    and str(entry.get("owner_token") or "") != str(expected_owner_token)
                ):
                    return None
            raw_pid = entry.get("pid")
            if raw_pid in (None, "", 0):
                if expected_owner_pid_i is None:
                    return None
                # The owner registered itself but not its launcher yet.  The
                # lock must be released while waiting so the owner can record
                # the new launcher pid; do not wait through a changed owner.
            else:
                try:
                    current_pid = int(raw_pid)
                except (TypeError, ValueError):
                    return None
                if current_pid not in observed_pids:
                    # The ready record belongs to a previous launcher; an owner
                    # storage relaunch may have registered a successor with the
                    # same instance id.  Never bind the old ports to it.
                    return None
                journal_path = _port_handoff_journal_path(root, name)
                write_json(journal_path, {
                    "name": name,
                    "instance_id": instance_id,
                    "build_id": entry.get("build_id"),
                    "launcher_pid": current_pid,
                    "launcher_token": entry.get("pid_token"),
                    "ports": actual_ports,
                })
                _write_electron_ports(entry, actual_ports)
                entry["ports"] = actual_ports
                entry["launch_pid"] = None
                entry["launch_token"] = None
                save_manifest(root, manifest)
                _discard_port_journal(journal_path)
                return dict(entry)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def _begin_launch_generation(
    root: Path,
    name: str,
    instance_id: str,
    *,
    expected_build_id: str | None,
    expected_instance_id: str | None,
    launch_pid: int,
    launch_token: str,
) -> bool:
    """Reserve a new generation in one manifest transaction.

    The unlocked checks in ``cmd_launch`` can race another launch or a rebuild.
    Re-check the expected build/generation, both pending journals, every verified
    or unverified recorded process, and any still-active launch reservation while
    holding the manifest lock before clearing process records.
    """
    def mutate(manifest: dict[str, Any]) -> bool:
        entry = manifest["profiles"].get(name)
        if not isinstance(entry, dict):
            return False
        if entry.get("build_id") != expected_build_id:
            return False
        if entry.get("instance_id") != expected_instance_id:
            return False
        if (_rebuild_journal_path(root, name).exists()
                or _remove_journal_path(root, name).exists()):
            return False
        live, unverified = _role_views(entry)
        if live or unverified:
            return False
        if _launch_reservation_info(entry) is not None:
            return False
        entry.update({
            "instance_id": instance_id,
            "shutdown_token": None,
            "stopping": False,
            "owner_pid": None,
            "owner_token": None,
            "pid": None,
            "pid_token": None,
            "shell_pid": None,
            "shell_token": None,
            "launch_pid": launch_pid,
            "launch_token": launch_token,
        })
        return True

    return bool(update_manifest(root, mutate))


def _spawn_shell_for_generation(
    root: Path, name: str, instance_id: str, shell_path: Path, shell_env: dict[str, str],
) -> subprocess.Popen | None:
    """Start the shell and record its PID under one lock, verifying the generation."""
    with _manifest_lock(root):
        manifest = load_manifest(root)
        entry = manifest["profiles"].get(name)
        if not isinstance(entry, dict) or str(entry.get("instance_id") or "") != str(instance_id):
            return None
        if entry.get("stopping"):
            return None
        shell_kwargs: dict[str, Any] = {
            "cwd": str(shell_path.parent), "env": shell_env,
        }
        if sys.platform != "win32":
            shell_kwargs["start_new_session"] = True
        sproc = subprocess.Popen([str(shell_path)], **shell_kwargs)
        shell_token = _proc_start_token(sproc.pid) or ""
        entry["shell_pid"] = sproc.pid
        entry["shell_token"] = shell_token
        try:
            save_manifest(root, manifest)
        except Exception:
            try:
                if shell_token:
                    _terminate(sproc.pid, shell_token, group=True)
                else:
                    sproc.kill()
            except Exception:
                pass
            raise
        return sproc


def _copy_private_file(src: Path, dst: Path) -> None:
    """Copy a config file without ever exposing its bytes at a wider mode."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(dst, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            fd = -1
            shutil.copyfileobj(inp, out)
        _restrict_file_permissions(dst, 0o600)
    except BaseException:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        raise


def _workshop_path_inside_source(
    value: Any, source: Path,
) -> tuple[Path, Path] | None:
    """Return ``(resolved path, relative path)`` when a value is under source."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        candidate = Path(stripped).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        relative = candidate.relative_to(source)
    except ValueError:
        return None
    return candidate, relative


def _rebase_workshop_config_paths(
    config: dict[str, Any], *, source_root: Path, target_root: Path,
) -> dict[str, Any]:
    """Rewrite Workshop paths inside the source data root to the target root.

    External user-selected Workshop locations are kept verbatim. The target
    must be the profile's final data directory: the staging directory is
    renamed after the manifest commit and would leave dead paths.
    """
    try:
        source = source_root.expanduser().resolve(strict=False)
        target = target_root.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return dict(config)
    updated = dict(config)
    for field_name in WORKSHOP_CONFIG_PATH_FIELDS:
        resolved = _workshop_path_inside_source(config.get(field_name), source)
        if resolved is None:
            continue
        _candidate, relative = resolved
        updated[field_name] = str(target / relative)
    return updated


def _workshop_dirs_inside_source(
    config: dict[str, Any], *, source_root: Path,
) -> list[tuple[Path, Path]]:
    """Return existing configured Workshop directories under the source root."""
    try:
        source = source_root.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return []
    dirs: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for field_name in WORKSHOP_CONFIG_PATH_FIELDS:
        resolved = _workshop_path_inside_source(config.get(field_name), source)
        if resolved is None:
            continue
        candidate, relative = resolved
        # Lower-cased everywhere: macOS volumes are usually case-insensitive too.
        if not relative.parts or relative.parts[0].lower() in PRIVATE_DATA_DIRS:
            raise SystemExit(
                f"--copy-assets cannot copy {field_name}={config[field_name]!r}: that folder also "
                "holds config or memory; move the models to their own folder first"
            )
        try:
            if not candidate.is_dir():
                continue
        except OSError:
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        dirs.append((candidate, relative))
    return dirs


def _load_source_workshop(
    source: Path,
) -> tuple[dict[str, Any] | None, list[tuple[Path, Path]]]:
    """Validate the source Workshop config; return it and the folders to copy."""
    path = source / "config" / WORKSHOP_CONFIG_NAME
    if not path.is_file():
        return None, []
    try:
        config = read_json(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"source {WORKSHOP_CONFIG_NAME} is unreadable: {path} ({exc})") from exc
    if not isinstance(config, dict):
        raise SystemExit(f"source {WORKSHOP_CONFIG_NAME} is not a JSON object: {path}")
    return config, _workshop_dirs_inside_source(config, source_root=source)


def _stage_profile_dir(
    root: Path, name: str, source: Path, chars: dict[str, Any], uid: str | None,
    args: argparse.Namespace, *, build_id: str, subscription_source: Path,
    workshop: tuple[dict[str, Any] | None, list[tuple[Path, Path]]] = (None, []),
) -> Path:
    """Build the new profile tree in a staging directory, outside the lock."""
    staging = root / f".{name}.staging-{os.getpid()}-{build_id}"
    try:
        if staging.exists():
            shutil.rmtree(staging)
        # The whole staged tree is owner-only from the first mkdir, before any
        # copied config content (API keys) is written.  It is renamed as the
        # final profile directory, so the same boundary survives the swap.
        staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        _restrict_file_permissions(staging, 0o700)
        data_root = staging / "data"
        runtime_dir = staging / "runtime"
        user_data = staging / "userdata"
        for d in (data_root / "config", data_root / "state", runtime_dir, user_data):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            _restrict_file_permissions(d, 0o700)

        # Config files: copy the ones that exist. Memory is intentionally not
        # copied: each character keeps its own history from now on.
        for config_name in CONFIG_FILES:
            src = source / "config" / config_name
            if src.is_file() and config_name != "characters.json":
                _copy_private_file(src, data_root / "config" / config_name)
        write_json(data_root / "config" / "characters.json", chars)

        # Subscription plans/tiers/API keys live in the *anchor's* local state.
        # When storage was relocated the anchor is still the default data root,
        # while the config files come from selected_root; copy the two from
        # their respective roots instead of assuming they share one.
        subscriptions = subscription_source / "state" / "subscriptions.json"
        if subscriptions.is_file():
            _copy_private_file(subscriptions, data_root / "state" / "subscriptions.json")

        if args.copy_assets:
            # Local Workshop models are addressed through workshop_config.json.
            # Copy every configured directory that lives inside the source data
            # root; never leave the config pointing at the source profile (or at
            # our staging dir).
            workshop_config, workshop_dirs = workshop
            copied_asset_sources: list[Path] = []
            for asset_name in ASSET_DIRS:
                src = source / asset_name
                if not src.is_dir():
                    continue
                dst = (data_root / asset_name).resolve()
                if _is_within(dst, src):
                    raise SystemExit(f"data root must not be inside source asset dir: {src}")
                shutil.copytree(src, dst, dirs_exist_ok=True)
                copied_asset_sources.append(src.resolve())
            if workshop_config is not None:
                for src_dir, relative in workshop_dirs:
                    if any(
                        src_dir == copied or _is_within(src_dir, copied)
                        for copied in copied_asset_sources
                    ):
                        continue
                    dst = (data_root / relative).resolve()
                    if _is_within(dst, src_dir):
                        raise SystemExit(f"data root must not be inside source Workshop dir: {src_dir}")
                    shutil.copytree(src_dir, dst, dirs_exist_ok=True)
                rebased_workshop_config = _rebase_workshop_config_paths(
                    workshop_config, source_root=source, target_root=root / name / "data",
                )
                workshop_config_dst = data_root / "config" / WORKSHOP_CONFIG_NAME
                write_json(workshop_config_dst, rebased_workshop_config)
                _restrict_file_permissions(workshop_config_dst, 0o600)

        # A ready storage policy: without it the first launch waits for the
        # storage-location selection (limited mode, 409 storage_startup_blocked).
        write_json(data_root / "state" / "storage_policy.json", {
            "version": 1,
            "anchor_root": str(root / name / "data"),
            "selected_root": str(root / name / "data"),
            "selection_source": "default",
            "cloudsave_strategy": "fixed_anchor",
            "first_run_completed": True,
            "updated_at": utc_now(),
        })

        # Optional visit persona (reviewed) so a local visit can start immediately.
        if args.visit_persona and uid:
            zero = "0" * 64
            write_json(data_root / "config" / "visit_persona" / f"{uid}.json", {
                "text": args.visit_persona,
                "source_card_hash": zero,
                "generated_at": time.time(),
                "edited": True,
                "reviewed": True,
                "private_sections": [],
                "scan_card_hash": zero,
                "scan_complete": True,
            })
        return staging
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _holds_files(folder: Path) -> bool:
    """Whether anything but empty folders is inside; ``OSError`` if that is unknown."""
    def _fail(exc: OSError) -> None:
        raise exc

    for base, dirs, files in os.walk(folder, onerror=_fail):
        # Linked folders are not entered, so a link counts by itself.
        if files or any(os.path.islink(os.path.join(base, name)) for name in dirs):
            return True
    return False


def _refuse_memory_loss(
    profile: dict[str, Any], prof_dir: Path, args: argparse.Namespace,
) -> None:
    """A rebuild starts from empty memory: refuse unless there provably is none."""
    if args.discard_memory:
        return
    data_root = prof_dir / "data"
    committed = _committed_selected_root(data_root)
    # The same places a launch may resolve the data root from, manifest cache included.
    roots = dict.fromkeys(Path(root) for root in (
        data_root, committed, profile.get("storage_selected_root"),
    ) if root)
    found: list[str] = []
    if committed is None and data_root.is_dir():
        # The cache may lag behind a finished move, so it cannot stand in here.
        found.append(f"unknown data root ({data_root / 'state' / 'storage_policy.json'} "
                     "is missing or invalid)")
    for root in roots:
        memory = root / "memory"
        try:
            if _holds_files(memory):
                found.append(str(memory))
        except FileNotFoundError as exc:
            # No memory folder yet -- unless a moved data root is just not mounted.
            if not _is_within(root, prof_dir) and not root.is_dir():
                found.append(f"{memory} (cannot be checked: {exc})")
        except OSError as exc:
            found.append(f"{memory} (cannot be checked: {exc})")
    if found:
        raise SystemExit(
            f"profile {args.name!r} has chat memory that a rebuild would leave behind or delete: "
            f"{', '.join(found)}; back it up if needed, then pass --discard-memory to rebuild anyway"
        )


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if not NAME_RE.fullmatch(args.name):
        raise SystemExit(
            "profile name must be 1-32 chars [A-Za-z0-9_-] and start with a letter or digit"
        )
    if args.name in RESERVED_PROFILE_NAMES:
        raise SystemExit(f"profile name {args.name!r} is reserved for `launch all`/`stop all`")
    initial = load_manifest(root)
    existing = initial["profiles"].get(args.name)
    if existing is not None and not args.force:
        raise SystemExit(f"profile {args.name!r} already exists (use --force to rebuild)")

    prof_dir = root / args.name
    if args.from_data:
        source = Path(args.from_data).expanduser().resolve()
        subscription_source = source
    else:
        source = default_source_data_root()
        # subscriptions.json belongs to the anchor, not the relocated
        # selected_root that holds config/ when storage was moved.  The
        # policy's committed anchor_root wins over the default data root.
        subscription_source = (
            _committed_anchor_root(default_data_root()) or default_data_root()
        )

    # Validate everything that can be checked without touching the profile
    # first; a bad role/source/port must not stop a running instance.
    if _is_within(source, prof_dir):
        raise SystemExit(f"source data root is inside target profile directory: {source}")
    if _is_within(prof_dir, source):
        raise SystemExit(f"profile directory must not be inside the source data root: {prof_dir}")
    if prof_dir.exists() and existing is None:
        raise SystemExit(
            f"refusing to overwrite directory not created by this tool: {prof_dir} "
            "(it is not registered in the manifest; move or remove it yourself)"
        )

    chars_path = source / "config" / "characters.json"
    if not chars_path.is_file():
        raise SystemExit(f"source data root has no config/characters.json: {source}")
    chars = _pick_role(read_json(chars_path), args.role, args.keep_roles, mutate=True)
    workshop = _load_source_workshop(source) if args.copy_assets else (None, [])
    if existing is not None:
        _refuse_memory_loss(existing, prof_dir, args)

    base = args.port_base
    if base is not None:
        _validate_port_base_range(base)
        conflicts = _port_base_conflicts(base, initial, ignore=args.name if args.force else None)
        if conflicts:
            detail = "; ".join(f"{n}: {p}" for n, p in conflicts)
            raise SystemExit(f"--port-base {base} overlaps registered profile(s): {detail}")
        self_live_same_base = (
            existing is not None and args.force
            and int(existing.get("port_base") or 0) == base
            and bool(_live_roles(existing))
        )
        if not self_live_same_base:
            busy = _busy_ports(base)
            if busy:
                raise SystemExit(f"--port-base {base}: port(s) already in use: {busy}")

    # From the manifest names only: unregistered directory protection above
    # already ran, and the role/source checks above all ran before this stop.
    existing_live: list[tuple[str, int]] = []
    if existing is not None:
        existing_live, unverified = _role_views(existing)
        if unverified:
            raise SystemExit(_unverified_message(args.name, unverified))
        reservation = _launch_reservation_info(existing)
        if reservation is not None:
            raise SystemExit(
                f"profile {args.name!r}: launch pid {reservation[1]} is still in progress; "
                "wait for it to finish before rebuilding"
            )
    if existing_live:
        if not _shutdown_profile(dict(existing), root):
            raise SystemExit(f"profile {args.name!r} is running and could not be stopped; nothing rebuilt")

    raw_uid = None
    reserved = (chars["猫娘"][args.role] or {}).get("_reserved") if not args.keep_roles else None
    if isinstance(reserved, dict):
        raw_uid = str(reserved.get("character_uid") or "") or None
    uid = raw_uid if raw_uid and UID_RE.fullmatch(raw_uid) else None
    if raw_uid and uid is None:
        print(f"warning: ignoring invalid character_uid {raw_uid!r}", file=sys.stderr)

    template = _load_electron_template(args.electron_config)
    root.mkdir(parents=True, exist_ok=True)
    build_id = uuid.uuid4().hex
    staging = _stage_profile_dir(
        root, args.name, source, chars, uid, args, build_id=build_id,
        subscription_source=subscription_source, workshop=workshop,
    )
    backup: Path | None = None
    journal_path = _rebuild_journal_path(root, args.name)
    try:
        with _manifest_lock(root):
            manifest = load_manifest(root)
            pending_rebuild = _rebuild_journal_path(root, args.name)
            if pending_rebuild.exists():
                _resolve_rebuild_journal_locked(root, manifest, pending_rebuild)
            pending_remove = _remove_journal_path(root, args.name)
            if pending_remove.exists():
                _resolve_remove_journal_locked(root, manifest, pending_remove)
            manifest = load_manifest(root)
            current = manifest["profiles"].get(args.name)
            if current is not None and not args.force:
                raise SystemExit(f"profile {args.name!r} already exists (use --force to rebuild)")
            if prof_dir.exists() and current is None:
                raise SystemExit(f"refusing to overwrite directory not created by this tool: {prof_dir}")
            if current is not None:
                current_live, unverified = _role_views(current)
                if unverified:
                    raise SystemExit(_unverified_message(args.name, unverified))
                reservation = _launch_reservation_info(current)
                if reservation is not None:
                    raise SystemExit(
                        f"profile {args.name!r}: launch pid {reservation[1]} is still in progress; "
                        "wait for it to finish before rebuilding"
                    )
                if current_live:
                    raise SystemExit(f"profile {args.name!r} is running; stop it before rebuilding")
                # The instance may have written its first memory before it stopped.
                _refuse_memory_loss(current, prof_dir, args)

            if base is not None:
                conflicts = _port_base_conflicts(base, manifest, ignore=args.name if args.force else None)
                if conflicts:
                    detail = "; ".join(f"{n}: {p}" for n, p in conflicts)
                    raise SystemExit(f"--port-base {base} overlaps registered profile(s): {detail}")
                busy = _busy_ports(base)
                if busy:
                    raise SystemExit(f"--port-base {base}: port(s) already in use: {busy}")
            else:
                base = choose_port_base(manifest, ignore=args.name if args.force else None)
            ports = ports_for_base(base)

            # Electron-facing config (small files; done under the lock).
            core = dict(template)
            core["customPorts"] = ports
            core["customUrls"] = None
            core["apiBaseUrl"] = f"http://localhost:{ports['MAIN_SERVER_PORT']}/"
            write_json(staging / "userdata" / "core_config.txt", core)
            write_json(staging / "userdata" / "port_config.json", ports)

            entry = {
                "name": args.name,
                "role": args.role,
                "character_uid": uid,
                "port_base": base,
                "ports": ports,
                "data_root": str(prof_dir / "data"),
                "storage_selected_root": str(prof_dir / "data"),
                "runtime_dir": str(prof_dir / "runtime"),
                "user_data_dir": str(prof_dir / "userdata"),
                "build_id": build_id,
                "instance_id": None,
                "shutdown_token": None,
                "stopping": False,
                "owner_pid": None,
                "owner_token": None,
                "pid": None,
                "pid_token": None,
                "shell_pid": None,
                "shell_token": None,
                "launch_pid": None,
                "launch_token": None,
                "created_at": utc_now(),
                "source_data_root": str(source),
            }

            if prof_dir.exists():
                backup = root / f".{args.name}.old-{os.getpid()}-{build_id}"
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                    if backup.exists():
                        raise SystemExit(f"cannot clear stale backup directory: {backup}")

            # Write the journal inside the same lock as the swap + manifest
            # commit; a crash at any point leaves a record that the next
            # command's recovery pass can roll back (or finish cleaning up).
            write_json(journal_path, {
                "name": args.name,
                "target": str(prof_dir),
                "staging": str(staging),
                "backup": str(backup) if backup is not None else None,
                "old_existed": current is not None,
                "old_build_id": current.get("build_id") if isinstance(current, dict) else None,
                "new_entry": entry,
            })
            try:
                if backup is not None:
                    os.replace(prof_dir, backup)
                os.replace(staging, prof_dir)
                manifest["profiles"][args.name] = entry
                save_manifest(root, manifest)
            except Exception:
                rollback_error: OSError | None = None
                if backup is not None and backup.exists():
                    if prof_dir.exists():
                        shutil.rmtree(prof_dir, ignore_errors=True)
                    try:
                        os.replace(backup, prof_dir)
                    except OSError as exc:
                        rollback_error = exc
                elif current is None and prof_dir.exists() and not staging.exists():
                    try:
                        shutil.rmtree(prof_dir)
                    except OSError:
                        pass
                    if prof_dir.exists():
                        rollback_error = OSError(
                            f"could not remove uncommitted profile directory {prof_dir}"
                        )
                if rollback_error is None:
                    try:
                        journal_path.unlink()
                    except OSError:
                        pass
                raise
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    if backup is not None and backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    if not staging.exists() and not (backup is not None and backup.exists()):
        # Remove the journal under the lock and only if it still describes this
        # build: an overlapping init may have replaced it with its own journal.
        _remove_rebuild_journal(root, args.name, build_id)

    print(f"profile {args.name!r}: role={args.role} uid={uid or '-'}")
    print(f"  source   : {source}")
    print(f"  data     : {prof_dir / 'data'}")
    print(f"  runtime  : {prof_dir / 'runtime'}")
    print(f"  electron : {prof_dir / 'userdata'}")
    print(f"  ports    : main={ports['MAIN_SERVER_PORT']} memory={ports['MEMORY_SERVER_PORT']} "
          f"tool={ports['TOOL_SERVER_PORT']} plugin={ports['USER_PLUGIN_SERVER_PORT']}")
    return 0


# ── Launch / owner helper ────────────────────────────────────────────────────

def _backend_python(explicit: str | None) -> str:
    if explicit:
        return explicit
    candidates = [
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv" / "bin" / "python",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return sys.executable


def _profile_env(
    profile: dict[str, Any], *, social_base: str | None, livekit_dev_url: str | None,
    allow_cloudsave: bool, instance_id: str = "", shutdown_token: str = "",
) -> dict[str, str]:
    env = os.environ.copy()
    for key, value in profile["ports"].items():
        env[f"NEKO_{key}"] = str(value)
    # The anchor's storage_policy.json is the commit point for a storage move.
    # The manifest cache may lag behind if the owner died or its write failed
    # after the move committed, so prefer the policy at launch time.
    policy_selected = _selected_root_from_profile_policy(profile)
    if policy_selected is not None:
        try:
            available = policy_selected.is_dir()
        except OSError as exc:
            raise SystemExit(
                f"committed storage root is unavailable: {policy_selected} ({exc})"
            ) from exc
        if not available:
            raise SystemExit(f"committed storage root is unavailable: {policy_selected}")
    selected_root = str(
        policy_selected
        if policy_selected is not None
        else (profile.get("storage_selected_root") or profile["data_root"])
    )
    env["NEKO_STORAGE_SELECTED_ROOT"] = selected_root
    env["NEKO_STORAGE_ANCHOR_ROOT"] = profile["data_root"]
    env.pop("NEKO_STORAGE_CLOUDSAVE_ROOT", None)
    env.pop("NEKO_STORAGE_RUNTIME_LAYOUT", None)
    env["NEKO_RUNTIME_STATE_DIR"] = profile["runtime_dir"]
    env["NEKO_USER_DATA_DIR"] = profile["user_data_dir"]
    env["PYTHONUTF8"] = "1"
    env["NEKO_OWNER_RELAUNCH"] = "1"
    env.pop("NEKO_BEHIND_PROXY", None)
    env.pop("NEKO_MERGED", None)
    env.pop("NEKO_OWNER_PID", None)
    env.pop("NEKO_OWNER_START_TOKEN", None)
    if instance_id:
        env["NEKO_INSTANCE_ID"] = instance_id
    else:
        env.pop("NEKO_INSTANCE_ID", None)
    if shutdown_token:
        env["NEKO_RUNTIME_SHUTDOWN_TOKEN"] = shutdown_token
    else:
        env.pop("NEKO_RUNTIME_SHUTDOWN_TOKEN", None)
    if allow_cloudsave:
        env.pop("NEKO_CLOUDSAVE_DISABLED", None)
    else:
        env["NEKO_CLOUDSAVE_DISABLED"] = "1"
    env["NEKO_DO_NOT_TRACK"] = "1"
    if social_base:
        env["NEKO_SOCIAL_BASE_URL"] = social_base
    if livekit_dev_url:
        env["NEKO_VISIT_DEV_LIVEKIT_URL"] = livekit_dev_url
    return env


def _storage_restart_pending(data_root: Any) -> bool:
    try:
        state = read_json(Path(str(data_root)) / "state" / "root_state.json")
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict):
        return False
    result = str(state.get("last_migration_result") or "").strip()
    return (
        str(state.get("mode") or "").strip() == "maintenance_readonly"
        and result.startswith(("restart_pending:", "restart_rebind:"))
    )


def _owner_stop_requested(root: Path, name: str) -> bool:
    try:
        entry = load_manifest(root)["profiles"].get(name)
    except (OSError, ValueError, SystemExit):
        return True
    return bool(entry and entry.get("stopping"))


def _owner_generation_matches(root: Path, name: str, instance_id: str) -> bool:
    try:
        entry = load_manifest(root)["profiles"].get(name)
    except (OSError, ValueError, SystemExit):
        return False
    return (
        isinstance(entry, dict)
        and str(entry.get("instance_id") or "") == str(instance_id)
    )


def _owner_register(
    root: Path, name: str, instance_id: str, fields: dict[str, Any],
) -> bool:
    """Record owner/launcher process fields only while the generation still exists."""
    def mutate(manifest: dict[str, Any]) -> bool:
        entry = manifest["profiles"].get(name)
        if not isinstance(entry, dict):
            return False
        if instance_id and str(entry.get("instance_id") or "") != str(instance_id):
            return False
        if entry.get("stopping"):
            return False
        if (_rebuild_journal_path(root, name).exists()
                or _remove_journal_path(root, name).exists()):
            return False
        entry.update(fields)
        return True

    return bool(update_manifest(root, mutate))


def _owner_register_fallback(
    root: Path, name: str, instance_id: str, fields: dict[str, Any],
) -> bool:
    """Late CLI registration; never overwrite a live owner or a pending transaction."""
    def mutate(manifest: dict[str, Any]) -> bool:
        entry = manifest["profiles"].get(name)
        if not isinstance(entry, dict):
            return False
        if str(entry.get("instance_id") or "") != str(instance_id):
            return False
        if entry.get("stopping"):
            return False
        if (_rebuild_journal_path(root, name).exists()
                or _remove_journal_path(root, name).exists()):
            return False
        owner_pid = entry.get("owner_pid")
        if owner_pid:
            if entry.get("owner_token") and _alive(owner_pid, entry.get("owner_token")):
                return True
            if _process_liveness(owner_pid, None) != "dead":
                return True
        entry.update(fields)
        return True

    return bool(update_manifest(root, mutate))


def _persist_storage_selected_root(
    root: Path, name: str, instance_id: str, selected_root: str,
) -> bool:
    """Remember a committed storage move for future `launch` commands."""
    def mutate(manifest: dict[str, Any]) -> bool:
        entry = manifest["profiles"].get(name)
        if not isinstance(entry, dict):
            return False
        current = str(entry.get("instance_id") or "")
        if current and current != str(instance_id):
            return False
        entry["storage_selected_root"] = selected_root
        return True

    return bool(update_manifest(root, mutate))


def _apply_layout_env(env: dict[str, str], layout: Any) -> str | None:
    """Apply a committed storage layout to the next launcher environment."""
    if not isinstance(layout, dict):
        return None
    selected = str(layout.get("selected_root") or "").strip()
    if selected:
        try:
            selected = str(Path(selected).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            pass
        env["NEKO_STORAGE_SELECTED_ROOT"] = selected
    anchor = str(layout.get("policy_anchor_root") or layout.get("anchor_root") or "").strip()
    if anchor:
        env["NEKO_STORAGE_ANCHOR_ROOT"] = anchor
    cloudsave = str(layout.get("cloudsave_root") or "").strip()
    if cloudsave:
        env["NEKO_STORAGE_CLOUDSAVE_ROOT"] = cloudsave
    else:
        env.pop("NEKO_STORAGE_CLOUDSAVE_ROOT", None)
    env.pop("NEKO_STORAGE_RUNTIME_LAYOUT", None)
    return selected or None


def _owner_ready_timeout() -> float:
    raw = os.environ.get("NEKO_OWNER_RELAUNCH_READY_TIMEOUT", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return OWNER_RELAUNCH_READY_TIMEOUT


def _handoff_relaunched_ports(
    root: Path, name: str, instance_id: str, profile: dict[str, Any], env: dict[str, str],
    child_pid: int, *, owner_pid: int, owner_token: str,
) -> bool:
    """Run the same record + health handoff for a launcher started by the owner."""
    result = wait_for_launch_ready(
        profile, instance_id, _owner_ready_timeout(), watch_pid=child_pid,
    )
    if result is None:
        return False
    _record, actual_ports = result
    observed_launcher_pid = _launcher_record_pid(_record)
    if observed_launcher_pid is None:
        return False
    try:
        committed = _commit_launch_ready(
            root, name, instance_id, actual_ports,
            observed_launcher_pid=observed_launcher_pid,
            observed_parent_pid=_launcher_record_parent_pid(_record),
            expected_owner_pid=owner_pid,
            expected_owner_token=owner_token,
        )
    except OSError as exc:
        print(f"_owner: could not commit relaunched ports: {exc}", file=sys.stderr)
        return False
    if committed is None:
        return False
    for key, value in actual_ports.items():
        env[f"NEKO_{key}"] = str(value)
    if isinstance(profile.get("ports"), dict):
        profile["ports"] = actual_ports
    print(f"[multi-instance] relaunched launcher ready: main={actual_ports['MAIN_SERVER_PORT']}",
          flush=True)
    return True


def _pump_launcher_stdout(stream: Any, state: dict[str, Any]) -> None:
    """Forward launcher output to the owner's log and watch for a relaunch event."""
    try:
        while True:
            raw = stream.readline()
            if not raw:
                break
            try:
                sys.stdout.write(raw)
                sys.stdout.flush()
            except Exception:
                pass
            stripped = raw.strip()
            if not stripped.startswith("NEKO_EVENT "):
                continue
            try:
                envelope = json.loads(stripped[len("NEKO_EVENT "):])
            except ValueError:
                continue
            if not isinstance(envelope, dict):
                continue
            payload = envelope.get("payload")
            if (envelope.get("event") == "storage_migration_restart"
                    and isinstance(payload, dict)
                    and payload.get("relaunch") == "owner"):
                state["relaunch"] = True
                layout = payload.get("layout")
                state["layout"] = layout if isinstance(layout, dict) else None
    except Exception:
        pass


def cmd_owner(args: argparse.Namespace) -> int:
    """Long-lived owner process for one profile's launcher (hidden command).

    The launcher watches its parent's lifetime and stops when that parent
    exits, so the CLI cannot start ``launcher.py`` as its own child and return.
    This helper stays alive for the launcher's whole lifetime, records every
    launcher generation in the manifest, and restarts the launcher when the
    backend asks for a storage-location restart.
    """
    root = Path(args.root).resolve()
    profile = load_manifest(root)["profiles"].get(args.name)
    if not profile:
        print(f"_owner: unknown profile {args.name}", file=sys.stderr)
        return 2
    instance_id = getattr(args, "instance_id", "") or ""
    # The token is generated here (not passed on a command line) and recorded
    # in the manifest so a later `stop` can authenticate itself to the backend.
    shutdown_token = getattr(args, "shutdown_token", "") or secrets.token_hex(32)
    env = _profile_env(
        profile,
        social_base=args.social_base or None,
        livekit_dev_url=args.livekit_dev_url or None,
        allow_cloudsave=args.allow_cloudsave,
        instance_id=instance_id,
        shutdown_token=shutdown_token,
    )
    self_token = _proc_start_token(os.getpid()) or ""
    if not _owner_register(root, args.name, instance_id, {
        "owner_pid": os.getpid(),
        "owner_token": self_token,
        "shutdown_token": shutdown_token,
    }):
        print(f"_owner: profile {args.name!r} is gone or its launch generation changed; exiting",
              file=sys.stderr)
        return 1

    last_child_pid: int | None = None
    rc = 0
    relaunches = 0
    while True:
        state = {"relaunch": False, "layout": None}
        # The interpreter may put a wrapper between us and launcher.py (a Windows
        # venv's python.exe does). Without our pid the launcher would watch that
        # wrapper, and outlive us if we are killed alone.
        env["NEKO_OWNER_PID"] = str(os.getpid())
        try:
            child = subprocess.Popen(
                [_backend_python(args.python or None), "launcher.py"],
                cwd=str(REPO_ROOT), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
        except OSError as exc:
            print(f"_owner: failed to start launcher.py: {exc}", file=sys.stderr)
            rc = 1
            break
        last_child_pid = child.pid
        child_token = _proc_start_token(child.pid) or ""
        if not _owner_register(root, args.name, instance_id, {
            "pid": child.pid,
            "pid_token": child_token,
        }):
            print(f"_owner: profile {args.name!r} is gone or its launch generation changed; "
                  "stopping launcher", file=sys.stderr)
            try:
                if child_token:
                    _terminate(child.pid, child_token, group=False)
                else:
                    child.kill()
            except Exception:
                pass
            try:
                child.wait(timeout=5)
            except Exception:
                pass
            rc = 1
            break
        reader = threading.Thread(
            target=_pump_launcher_stdout, args=(child.stdout, state), daemon=True,
        )
        reader.start()
        if relaunches > 0:
            timeout = _owner_ready_timeout()
            if timeout > 0:
                warned = False
                while child.poll() is None:
                    if _handoff_relaunched_ports(
                        root, args.name, instance_id, profile, env, child.pid,
                        owner_pid=os.getpid(), owner_token=self_token,
                    ):
                        break
                    if child.poll() is not None:
                        break
                    if not warned:
                        print(f"[multi-instance] relaunched launcher not ready within "
                              f"{timeout:g}s; keeping the port handoff retry active",
                              file=sys.stderr)
                        warned = True
                    time.sleep(1.0)
        rc = child.wait()
        reader.join(timeout=2.0)
        if reader.is_alive():
            # Closing a pipe while its reader thread is blocked in readline() can
            # wait forever for the buffer lock.  Let the daemon reader finish when
            # the last inherited write end closes instead of closing it here.
            print("[multi-instance] owner: launcher stdout reader still open; "
                  "leaving it to drain asynchronously", file=sys.stderr)
        layout = state.get("layout")
        if isinstance(layout, dict):
            selected = _apply_layout_env(env, layout)
            if selected:
                try:
                    persisted = _persist_storage_selected_root(
                        root, args.name, instance_id, selected,
                    )
                except OSError as exc:
                    print(f"_owner: could not persist selected storage root: {exc}",
                          file=sys.stderr)
                    persisted = False
                if not persisted:
                    print("_owner: selected storage root was not saved "
                          "(profile changed or manifest update failed)", file=sys.stderr)
        if (_owner_stop_requested(root, args.name)
                or not _owner_generation_matches(root, args.name, instance_id)):
            break
        relaunch_due = state["relaunch"] or _storage_restart_pending(profile.get("data_root"))
        if relaunches < OWNER_MAX_RELAUNCHES and relaunch_due:
            # Refresh the replacement environment from the committed policy even
            # when the restart marker (not an event with a layout) triggered this
            # generation.  A root_state-only restart must not carry the old
            # selected root forward.
            latest = load_manifest(root)["profiles"].get(args.name)
            if (
                not isinstance(latest, dict)
                or str(latest.get("instance_id") or "") != str(instance_id)
            ):
                break
            profile = latest
            policy_selected = _selected_root_from_profile_policy(profile)
            if policy_selected is not None and not isinstance(layout, dict):
                try:
                    _persist_storage_selected_root(
                        root, args.name, instance_id, str(policy_selected),
                    )
                except OSError as exc:
                    print(f"_owner: could not persist policy-selected storage root: {exc}",
                          file=sys.stderr)
            env = _profile_env(
                profile,
                social_base=args.social_base or None,
                livekit_dev_url=args.livekit_dev_url or None,
                allow_cloudsave=args.allow_cloudsave,
                instance_id=instance_id,
                shutdown_token=shutdown_token,
            )
            if isinstance(layout, dict):
                _apply_layout_env(env, layout)
            relaunches += 1
            print(f"[multi-instance] storage restart delegated to owner; relaunching launcher ({relaunches})",
                  flush=True)
            time.sleep(0.5)
            continue
        break

    def _clear(manifest: dict[str, Any]) -> None:
        entry = manifest["profiles"].get(args.name)
        if not entry:
            return
        if entry.get("owner_pid") == os.getpid():
            entry["owner_pid"] = None
            entry["owner_token"] = None
            entry["shutdown_token"] = None
        if last_child_pid is not None and entry.get("pid") == last_child_pid:
            entry["pid"] = None
            entry["pid_token"] = None

    try:
        update_manifest(root, _clear)
    except Exception:
        pass
    return int(rc)


def _cleanup_failed_launch(root: Path, name: str, instance_id: str) -> None:
    """Clean up only the generation this command started."""
    current = load_manifest(root)["profiles"].get(name)
    if not current:
        return
    if current.get("instance_id") != instance_id:
        print(f"{name}: another launch now owns this profile; leaving it alone", file=sys.stderr)
        return
    _shutdown_profile(dict(current), root)


def cmd_launch(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    shell_path: Path | None = None
    if args.shell:
        shell_path = Path(os.path.expanduser(args.shell)).resolve()
        if not shell_path.is_file():
            raise SystemExit(f"shell executable not found: {shell_path}")
    manifest = load_manifest(root)
    names = list(manifest["profiles"]) if args.name == "all" else [args.name]
    if not names:
        raise SystemExit("no profiles; run `init` first")
    rc = 0
    script = Path(__file__).resolve()
    for name in names:
        profile = load_manifest(root)["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            rc = 1
            continue
        reservation = _launch_reservation_info(profile)
        if reservation is not None:
            print(f"{name}: launch pid {reservation[1]} is still in progress; "
                  "refusing a concurrent launch", file=sys.stderr)
            rc = 1
            continue
        live, unverified = _role_views(profile)
        if unverified:
            print(_unverified_message(name, unverified), file=sys.stderr)
            rc = 1
            continue
        if live and not args.force:
            print(f"{name}: already running ({', '.join(f'{lbl} pid {pid}' for lbl, pid in live)}); "
                  "use --force to restart")
            continue
        if live:
            if not _shutdown_profile(dict(profile), root):
                print(f"{name}: could not stop the running instance", file=sys.stderr)
                rc = 1
                continue
            profile = load_manifest(root)["profiles"].get(name)
            if not profile:
                print(f"{name}: profile disappeared during restart", file=sys.stderr)
                rc = 1
                continue

        expected_build_id = profile.get("build_id")
        expected_instance_id = profile.get("instance_id")
        instance_id = uuid.uuid4().hex
        launch_token = _proc_start_token(os.getpid()) or ""
        if not _begin_launch_generation(
            root, name, instance_id,
            expected_build_id=expected_build_id,
            expected_instance_id=expected_instance_id,
            launch_pid=os.getpid(),
            launch_token=launch_token,
        ):
            print(f"{name}: profile is gone, being changed, or a launch/transaction is "
                  "pending; try again", file=sys.stderr)
            rc = 1
            continue
        # Do not delete a stale launcher record here: acquire_single_instance()
        # clears it after taking the lock, and deleting it unconditionally
        # could remove the record of another live instance.  Readiness below
        # only accepts a record carrying this launch's fresh instance id.

        log_dir = root / name / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        owner_cmd = [
            sys.executable, str(script), "--root", str(root), "_owner", name,
            "--python", args.python or "",
            "--social-base", args.social_base or "",
            "--livekit-dev-url", args.livekit_dev_url or "",
            "--instance-id", instance_id,
        ]
        if args.allow_cloudsave:
            owner_cmd.append("--allow-cloudsave")
        out = open(log_dir / "launcher.out.log", "a", encoding="utf-8")
        err = open(log_dir / "launcher.err.log", "a", encoding="utf-8")
        kwargs: dict[str, Any] = {
            "cwd": str(REPO_ROOT), "env": os.environ.copy(),
            "stdout": out, "stderr": err, "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            # CREATE_NO_WINDOW (not DETACHED_PROCESS): the owner itself gets no
            # console either way, but with DETACHED_PROCESS its console child
            # (launcher.py) is launched with no console available and Windows
            # allocates it a new visible console window.  A hidden console is
            # inherited by every descendant instead.
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            kwargs["start_new_session"] = True
        try:
            owner = subprocess.Popen(owner_cmd, **kwargs)
        finally:
            out.close()
            err.close()
        owner_token = _proc_start_token(owner.pid) or ""
        # The owner records its own identity (on Windows a venv python.exe is
        # a stub that launches the real interpreter, so the Popen pid may not
        # be the process that runs _owner).  Fall back to the Popen pid only
        # if the owner has not managed to register itself.
        registered = False
        register_deadline = time.monotonic() + OWNER_REGISTER_WAIT_S
        while time.monotonic() < register_deadline:
            current = load_manifest(root)["profiles"].get(name) or {}
            if current.get("owner_pid") and _alive(current.get("owner_pid"), current.get("owner_token")):
                registered = True
                break
            if owner.poll() is not None:
                break
            time.sleep(0.1)
        if not registered:
            if owner.poll() is not None:
                print(f"{name}: owner helper exited before registering; abandoning launch",
                      file=sys.stderr)
                _cleanup_failed_launch(root, name, instance_id)
                rc = 1
                continue
            if not _owner_register_fallback(root, name, instance_id, {
                "owner_pid": owner.pid,
                "owner_token": owner_token,
            }):
                print(f"{name}: profile changed, a transaction is pending, or the owner "
                      "helper exited; abandoning launch", file=sys.stderr)
                if owner_token:
                    _terminate(owner.pid, owner_token, group=True)
                else:
                    owner.kill()
                _cleanup_failed_launch(root, name, instance_id)
                rc = 1
                continue
        current = load_manifest(root)["profiles"].get(name) or {}
        if str(current.get("instance_id") or "") != str(instance_id):
            print(f"{name}: profile changed before the launch was registered; abandoning",
                  file=sys.stderr)
            if not registered and owner_token and _alive(owner.pid, owner_token):
                _terminate(owner.pid, owner_token, group=True)
            _cleanup_failed_launch(root, name, instance_id)
            rc = 1
            continue
        effective_owner = int(current.get("owner_pid") or owner.pid)
        expected_owner_token = current.get("owner_token")
        preview_port = int(profile["ports"]["MAIN_SERVER_PORT"])
        print(f"{name}: owner pid={effective_owner}, waiting for http://127.0.0.1:{preview_port} ...",
              flush=True)

        result = wait_for_launch_ready(profile, instance_id, float(args.wait), watch_pid=effective_owner)
        if result is None:
            print(f"{name}: backend did NOT become ready within {args.wait}s (see {log_dir})",
                  file=sys.stderr)
            _cleanup_failed_launch(root, name, instance_id)
            rc = 1
            continue
        _record, actual_ports = result
        if not registered:
            # The helper may have registered its own pid only after our
            # fallback wrote the launcher-wrapper pid.  Readiness proves the
            # helper started the launcher, so pin its identity now rather than
            # treating the expected fallback replacement as an owner change.
            current = load_manifest(root)["profiles"].get(name) or {}
            effective_owner = int(current.get("owner_pid") or owner.pid)
            expected_owner_token = current.get("owner_token")
        observed_launcher_pid = _launcher_record_pid(_record)
        try:
            committed = _commit_launch_ready(
                root, name, instance_id, actual_ports,
                observed_launcher_pid=observed_launcher_pid,
                observed_parent_pid=_launcher_record_parent_pid(_record),
                expected_owner_pid=effective_owner,
                expected_owner_token=expected_owner_token,
            )
        except OSError as exc:
            print(
                f"{name}: failed to commit ready ports: {exc}; the backend was left "
                "running. Run `status` and `stop` before retrying the launch.",
                file=sys.stderr,
            )
            rc = 1
            continue
        if committed is None:
            print(f"{name}: profile or launcher changed (or launcher registration "
                  "timed out) while launching; abandoning this port commit without "
                  "stopping the current instance. The backend may still be running; "
                  "run `status` and `stop` before retrying the launch.",
                  file=sys.stderr)
            rc = 1
            continue
        profile = committed
        main_port = int(actual_ports["MAIN_SERVER_PORT"])
        print(f"{name}: backend ready (role={profile['role']}, main={main_port})")
        url = f"http://127.0.0.1:{main_port}/"
        if args.shell and shell_path is not None:
            # The shell must see exactly the same isolated profile as the
            # backend (ports, storage, runtime, userdata, visit endpoints,
            # cloud save/tracking switches), but never the shutdown token.
            shell_env = _profile_env(
                profile,
                social_base=args.social_base or None,
                livekit_dev_url=args.livekit_dev_url or None,
                allow_cloudsave=args.allow_cloudsave,
            )
            try:
                sproc = _spawn_shell_for_generation(
                    root, name, instance_id, shell_path, shell_env,
                )
            except OSError as exc:
                print(f"{name}: failed to start shell: {exc}", file=sys.stderr)
                rc = 1
                continue
            if sproc is None:
                print(f"{name}: profile is stopping or changed while launching; skipping shell",
                      file=sys.stderr)
                rc = 1
                continue
            print(f"{name}: shell pid={sproc.pid} (attaches to the backend on port {main_port})")
        elif args.open_browser and not args.no_browser:
            webbrowser.open(url)
            print(f"{name}: opened {url}")
        else:
            print(f"{name}: open {url} in a browser")
    return rc


def cmd_stop(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    names = list(manifest["profiles"]) if args.name == "all" else [args.name]
    rc = 0
    for name in names:
        profile = load_manifest(root)["profiles"].get(name)
        if not profile:
            print(f"unknown profile: {name}", file=sys.stderr)
            rc = 1
            continue
        live, unverified = _role_views(profile)
        if unverified:
            print(_unverified_message(name, unverified), file=sys.stderr)
            rc = 1
            continue
        reservation = _launch_reservation_info(profile)
        if reservation is not None:
            print(f"{name}: launch pid {reservation[1]} is still in progress; "
                  "not stopping", file=sys.stderr)
            rc = 1
            continue
        if not live:
            print(f"{name}: not running")
            _clear_profile_process_fields(
                root, name, profile, {"owner", "backend", "shell"}, clear_instance=True,
            )
            continue
        label = ", ".join(f"{lbl} pid {pid}" for lbl, pid in live)
        if _shutdown_profile(dict(profile), root):
            print(f"{name}: stopped {label}")
        else:
            print(f"{name}: could not stop {label}", file=sys.stderr)
            rc = 1
    return rc


def cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest = load_manifest(root)
    if not manifest["profiles"]:
        print("no profiles")
        return 0
    for name, profile in manifest["profiles"].items():
        live_list, unverified = _role_views(profile)
        live = dict(live_list)
        expected = str(profile.get("instance_id") or "")
        port = int(profile["ports"]["MAIN_SERVER_PORT"])
        health = None
        identity_ok = False
        ready_ports = _ready_launcher_ports(profile)
        if ready_ports is not None:
            candidate = ready_ports["MAIN_SERVER_PORT"]
            health = fetch_health(candidate)
            if expected:
                if _health_matches(health, expected):
                    port = candidate
                    identity_ok = True
            elif isinstance(health, dict) and health.get("service") == "main":
                port = candidate
                identity_ok = True
        if not identity_ok:
            port = int(profile["ports"]["MAIN_SERVER_PORT"])
            health = fetch_health(port)
            if expected:
                identity_ok = _health_matches(health, expected)
            else:
                identity_ok = isinstance(health, dict) and health.get("service") == "main"
        backend_alive = "owner" in live or "backend" in live
        if unverified:
            state = "unverified"
        elif backend_alive and identity_ok:
            state = "running"
        elif backend_alive:
            state = "starting" if health is None else "port-conflict"
        elif identity_ok:
            state = "untracked"
        else:
            state = "stopped"
        pids = " ".join(f"{lbl}={pid}" for lbl, pid in live.items()) or "pids=-"
        if unverified:
            pids += " unverified=" + ",".join(f"{lbl}:{pid}" for lbl, pid in unverified)
        print(f"{name:12} role={profile['role']:8} main={port} {state} {pids}")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    profile = load_manifest(root)["profiles"].get(args.name)
    if not profile:
        raise SystemExit(f"unknown profile: {args.name}")
    live, unverified = _role_views(profile)
    if unverified:
        raise SystemExit(_unverified_message(args.name, unverified))
    reservation = _launch_reservation_info(profile)
    if reservation is not None:
        raise SystemExit(
            f"profile {args.name!r}: launch pid {reservation[1]} is still in progress; "
            "not removing"
        )
    stopped = False
    if live:
        if not args.force:
            raise SystemExit("profile is running; stop it first or pass --force")
        if not _shutdown_profile(dict(profile), root):
            raise SystemExit("could not stop the running profile; nothing removed")
        stopped = True
    snapshot_instance_id = profile.get("instance_id")
    snapshot_build_id = profile.get("build_id")
    with _manifest_lock(root):
        manifest = load_manifest(root)
        journal_path = _rebuild_journal_path(root, args.name)
        if journal_path.exists():
            _resolve_rebuild_journal_locked(root, manifest, journal_path)
        remove_journal = _remove_journal_path(root, args.name)
        if remove_journal.exists():
            _resolve_remove_journal_locked(root, manifest, remove_journal)
            manifest = load_manifest(root)
        current = manifest["profiles"].get(args.name)
        if current:
            current_live, unverified = _role_views(current)
            if unverified:
                raise SystemExit(_unverified_message(args.name, unverified))
            reservation = _launch_reservation_info(current)
            if reservation is not None:
                raise SystemExit(
                    f"profile {args.name!r}: launch pid {reservation[1]} started while removing; "
                    "nothing removed"
                )
            if current_live:
                raise SystemExit("profile started again while removing; stop it first")
        if current is not None:
            if current.get("build_id") != snapshot_build_id:
                raise SystemExit("profile was rebuilt while removing; try again")
            if current.get("instance_id") != snapshot_instance_id:
                # A successful stop of *this* call clears instance_id to None.
                # Any other id is a concurrent new launch generation.
                if not (stopped and current.get("instance_id") is None):
                    raise SystemExit("profile changed while removing; try again")
        target = root / args.name
        # Commit point for removal: the journal marks this profile as being
        # removed before any file is deleted.  If the process dies between the
        # directory deletion and the manifest update, the next command either
        # finishes the removal or blocks while the journal cannot be resolved.
        write_json(remove_journal, {
            "name": args.name,
            "build_id": current.get("build_id") if isinstance(current, dict) else snapshot_build_id,
            "instance_id": current.get("instance_id") if isinstance(current, dict) else snapshot_instance_id,
        })
        if target.exists():
            try:
                shutil.rmtree(target)
            except OSError as exc:
                if target.exists():
                    raise SystemExit(
                        f"could not remove profile directory completely: {target} ({exc}); "
                        "manifest entry and removal journal kept for retry"
                    ) from exc
        if target.exists():
            raise SystemExit(
                f"could not remove profile directory completely: {target}; "
                "manifest entry and removal journal kept for retry"
            )
        manifest["profiles"].pop(args.name, None)
        save_manifest(root, manifest)
        _unlink_journal(remove_journal)
    print(f"removed profile {args.name}")
    return 0


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run multiple isolated N.E.K.O instances (one per character).")
    parser.add_argument("--root", default=str(default_root()), help=f"profiles root (default {default_root()})")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create an isolated profile for one character")
    p_init.add_argument("name")
    p_init.add_argument("--role", required=True, help="character name from 猫娘")
    p_init.add_argument("--from-data", default=None,
                        help="source data root (default: the everyday N.E.K.O data root, following state/storage_policy.json)")
    p_init.add_argument("--keep-roles", action="store_true", help="do not trim 猫娘 to the single role")
    p_init.add_argument("--copy-assets", action="store_true", help="copy live2d/vrm/mmd/pngtuber/character_cards/... and local workshop models from the source")
    p_init.add_argument("--visit-persona", default=None, help="write a reviewed visit persona with this text (needs character_uid)")
    p_init.add_argument("--port-base", type=int, default=None, help="first port of the block (default: next free at 49111+100n)")
    p_init.add_argument("--electron-config", default=None, help="core_config.txt template for the shell's userData")
    p_init.add_argument("--force", action="store_true",
                        help="rebuild the profile directory (stops it first if running; unregistered directories are never removed)")
    p_init.add_argument("--discard-memory", action="store_true",
                        help="with --force: allow the rebuild to drop chat memory the profile already has")
    p_init.set_defaults(func=cmd_init)

    p_launch = sub.add_parser("launch", help="launch one profile (or `all`)")
    p_launch.add_argument("name", help="profile name, or `all`")
    p_launch.add_argument("--python", default=None, help="python executable for the backend (default: .venv python)")
    p_launch.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the backend API")
    p_launch.add_argument("--shell", default=None, help="desktop shell executable to start for this profile (N.E.K.O.exe)")
    p_launch.add_argument("--open-browser", action="store_true", help="open the profile URL in the browser (no --shell)")
    p_launch.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    p_launch.add_argument("--force", action="store_true", help="stop a running profile (owner, backend and shell) and restart")
    p_launch.add_argument("--social-base", default=None, help="NEKO_SOCIAL_BASE_URL (e.g. local Visit Servers)")
    p_launch.add_argument("--livekit-dev-url", default=None, help="NEKO_VISIT_DEV_LIVEKIT_URL (e.g. ws://127.0.0.1:7880)")
    p_launch.add_argument("--allow-cloudsave", action="store_true", help="do not set NEKO_CLOUDSAVE_DISABLED for this profile")
    p_launch.set_defaults(func=cmd_launch)

    p_owner = sub.add_parser("_owner", help=argparse.SUPPRESS)
    p_owner.add_argument("name")
    p_owner.add_argument("--python", default=None)
    p_owner.add_argument("--social-base", default=None)
    p_owner.add_argument("--livekit-dev-url", default=None)
    p_owner.add_argument("--instance-id", default="")
    p_owner.add_argument("--allow-cloudsave", action="store_true")
    p_owner.set_defaults(func=cmd_owner)

    p_stop = sub.add_parser("stop", help="stop one profile (or `all`)")
    p_stop.add_argument("name", help="profile name, or `all`")
    p_stop.set_defaults(func=cmd_stop)

    p_status = sub.add_parser("status", help="show profile state")
    p_status.set_defaults(func=cmd_status)

    p_remove = sub.add_parser("remove", help="delete a profile directory")
    p_remove.add_argument("name")
    p_remove.add_argument("--force", action="store_true")
    p_remove.set_defaults(func=cmd_remove)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    allow_live = args.command == "stop"
    _recover_pending_rebuilds(root, allow_live=allow_live)
    _recover_pending_removals(root, allow_live=allow_live)
    # `status` only reads; it must stay usable while the Electron files are locked.
    _recover_pending_port_handoffs(root, allow_live=args.command in ("stop", "status"))
    rh = int(args.func(args) or 0)
    if allow_live and rh == 0:
        # The verified processes should be gone now; retry any recovery that
        # was skipped above so `stop` leaves the profile consistent.
        _recover_pending_rebuilds(root)
        _recover_pending_removals(root)
        _recover_pending_port_handoffs(root, allow_live=True, allow_stopped=True)
    return rh


if __name__ == "__main__":
    raise SystemExit(main())
