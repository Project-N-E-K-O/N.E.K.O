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

"""One-time fail-closed importer from legacy plugin control-plane JSON files.

Runs ONLY when ``plugin_host_state.json`` does not exist yet
(:func:`ensure_imported_or_load`).

Legacy files inspected:
* ``plugins.lock.json`` (or execution-root-scoped ``plugins.<16hex>.lock.json``)
* ``config/plugin_permissions.json``
* ``config/plugin_consents.json``
* ``config/plugin_consents.imported.json``
* ``config/plugin_autostart_pending.json``
* ``config/plugin_runtime_overrides.json``
* ``config/plugin_permission_switch.json``
* ``.neko-plugin-layout-v1.json``

Fail-closed invariants:
1. If ANY present security/runtime file (``plugin_permissions.json``,
   ``plugin_consents.json`` when active, ``plugin_autostart_pending.json``,
   ``plugin_runtime_overrides.json``, ``plugin_permission_switch.json``) or
   ``plugin_consents.imported.json`` stat check is unreadable, corrupt JSON,
   invalid schema, or has an unsupported newer schema version:
   - ABORT import;
   - DO NOT write ``plugin_host_state.json``;
   - DO NOT move/modify any legacy files;
   - place ``HostStateStore`` into ``corrupt_locked`` fail-closed mode.
2. Replicates the exact 3-way ``plugin_permissions.json`` x
   ``plugin_consents.json`` x ``plugin_consents.imported.json`` matrix:
   ``plugin_consents.json`` is imported ONLY when BOTH
   ``plugin_permissions.json`` and ``plugin_consents.imported.json`` are absent.
3. Converts negative ``plugin_autostart_pending.json`` into positive
   ``autostart_approved``: pending plugins -> ``False``; non-builtin user
   installs NOT in pending -> ``True``.
4. Imports legacy flat user installs as ``root_id="user"``,
   ``rel_code_path="<directory_name>"`` (in-place lazy convergence, zero
   absolute paths).
5. After atomic commit of ``plugin_host_state.json``, moves all migrated
   legacy files into ``<DATA_ROOT>/.migrated-v1-archive/<timestamp>/``
   preserving relative subpaths (e.g. ``config/...``), preventing revoked
   grants from ever being resurrected.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions import LEGACY_PERMISSION_NAMES
from plugin.server.application.install_source.manager import (
    InstallSourceError,
    _parse_lock,
    _serialize_source_detail_for_json,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    DEFAULT_EXEC_ROOT_SCOPE,
    ENV_INSTALL_LOCK_PATH,
    ENV_PLUGIN_CONFIG_ROOT,
    HOST_STATE_CORRUPT,
    HOST_STATE_READ_FAILED,
    HOST_STATE_UNSUPPORTED_VERSION,
    HostStateStore,
    build_host_state_error,
    make_default_plugin_entry,
    make_empty_host_state,
    validate_relative_path,
)
from utils.file_utils import (
    read_bytes_tolerating_replace,
    read_json_tolerating_replace,
    replace_with_busy_retry,
)

logger = get_logger("server.infrastructure.legacy_host_state_import")

ARCHIVE_DIRNAME = ".migrated-v1-archive"

LEGACY_LOCK_FILENAME = "plugins.lock.json"
LEGACY_PERMISSIONS_FILENAME = "plugin_permissions.json"
LEGACY_CONSENTS_FILENAME = "plugin_consents.json"
LEGACY_CONSENTS_MARKER_FILENAME = "plugin_consents.imported.json"
LEGACY_AUTOSTART_PENDING_FILENAME = "plugin_autostart_pending.json"
LEGACY_RUNTIME_OVERRIDES_FILENAME = "plugin_runtime_overrides.json"
LEGACY_PERMISSION_SWITCH_FILENAME = "plugin_permission_switch.json"
LEGACY_LAYOUT_LEDGER_FILENAME = ".neko-plugin-layout-v1.json"

_PERMISSIONS_SCHEMA_VERSION = 1
_CONSENTS_SCHEMA_VERSION = 2
_SWITCH_SCHEMA_VERSION = 1
_AUTOSTART_SCHEMA_VERSION = 1
_LAYOUT_LEDGER_VERSION = 1
_STORED_GRANT_STATES = frozenset({"granted", "denied", "undecided"})


@dataclass(frozen=True)
class LegacyImportResult:
    status: str
    archive_dir: Path | None = None
    archived_files: tuple[Path, ...] = ()
    imported_sources: tuple[str, ...] = ()
    error: ServerDomainError | None = None


class _ImportAbortError(Exception):
    def __init__(self, error: ServerDomainError) -> None:
        super().__init__(error.message)
        self.error = error


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _archive_timestamp() -> str:
    """Filesystem-safe UTC timestamp (no colons for Windows NTFS compatibility)."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


def _abort_read_failed(source_file: str, exc: Exception) -> _ImportAbortError:
    return _ImportAbortError(
        build_host_state_error(
            HOST_STATE_READ_FAILED,
            f"Legacy plugin state file {source_file} could not be read",
            503,
            retryable=True,
            extra_details={
                "source_file": source_file,
                "reason": type(exc).__name__,
            },
        )
    )


def _abort_corrupt(source_file: str, reason: str) -> _ImportAbortError:
    return _ImportAbortError(
        build_host_state_error(
            HOST_STATE_CORRUPT,
            f"Legacy plugin state file {source_file} is corrupt and cannot be imported",
            500,
            retryable=False,
            extra_details={
                "source_file": source_file,
                "reason": reason,
            },
        )
    )


def _abort_unsupported_version(
    source_file: str,
    *,
    found: int,
    supported: int,
) -> _ImportAbortError:
    return _ImportAbortError(
        build_host_state_error(
            HOST_STATE_UNSUPPORTED_VERSION,
            f"Legacy plugin state file {source_file} was saved by a newer version and cannot be imported",
            500,
            retryable=False,
            extra_details={
                "source_file": source_file,
                "schema_version": found,
                "supported_schema_version": supported,
            },
        )
    )


def _check_file_exists_strict(path: Path, source_file: str) -> bool:
    """Return True if ``path`` exists, False if absent, or abort on OSError."""
    try:
        os.stat(path)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise _abort_read_failed(source_file, exc) from exc


def _read_json_strict(path: Path, source_file: str) -> Any:
    try:
        return read_json_tolerating_replace(path)
    except OSError as exc:
        raise _abort_read_failed(source_file, exc) from exc
    except (ValueError, UnicodeError) as exc:
        raise _abort_corrupt(source_file, f"invalid JSON: {type(exc).__name__}") from exc


def _is_link_or_junction(path: Path) -> bool:
    try:
        meta = path.lstat()
    except OSError:
        return True
    file_attributes = getattr(meta, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(meta.st_mode) or bool(file_attributes & reparse_attribute)


# ---------------------------------------------------------------------------
# Strict parsers for each legacy file
# ---------------------------------------------------------------------------


def _parse_legacy_permissions(path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    raw = _read_json_strict(path, LEGACY_PERMISSIONS_FILENAME)
    if not isinstance(raw, dict):
        raise _abort_corrupt(LEGACY_PERMISSIONS_FILENAME, "top-level value is not an object")

    version = raw.get("schema_version")
    if not _is_strict_int(version):
        raise _abort_corrupt(LEGACY_PERMISSIONS_FILENAME, "schema_version is missing or invalid")
    if version > _PERMISSIONS_SCHEMA_VERSION:
        raise _abort_unsupported_version(
            LEGACY_PERMISSIONS_FILENAME,
            found=version,
            supported=_PERMISSIONS_SCHEMA_VERSION,
        )
    if version != _PERMISSIONS_SCHEMA_VERSION:
        raise _abort_corrupt(LEGACY_PERMISSIONS_FILENAME, f"unsupported schema_version={version}")

    plugins_raw = raw.get("plugins")
    if not isinstance(plugins_raw, dict):
        raise _abort_corrupt(LEGACY_PERMISSIONS_FILENAME, "plugins field is missing or not an object")

    converted: dict[str, dict[str, Any]] = {}
    for plugin_id, record in plugins_raw.items():
        if not isinstance(plugin_id, str) or not plugin_id or not isinstance(record, dict):
            raise _abort_corrupt(LEGACY_PERMISSIONS_FILENAME, "invalid plugin permission record")

        source = record.get("source")
        if source is not None:
            if not isinstance(source, dict) or not isinstance(source.get("channel"), str):
                raise _abort_corrupt(
                    LEGACY_PERMISSIONS_FILENAME,
                    f"invalid source on plugin {plugin_id}",
                )
            fp = source.get("fingerprint")
            if fp is not None and not isinstance(fp, str):
                raise _abort_corrupt(
                    LEGACY_PERMISSIONS_FILENAME,
                    f"invalid source fingerprint on plugin {plugin_id}",
                )
            normalized_source: dict[str, Any] | None = {
                "channel": source["channel"],
                "fingerprint": fp,
            }
        else:
            normalized_source = None

        raw_perms = record.get("permissions", {})
        if not isinstance(raw_perms, dict):
            raise _abort_corrupt(
                LEGACY_PERMISSIONS_FILENAME,
                f"invalid permissions map on plugin {plugin_id}",
            )
        grants: dict[str, dict[str, Any]] = {}
        for perm_id, entry in raw_perms.items():
            if not isinstance(perm_id, str) or not perm_id or not isinstance(entry, dict):
                raise _abort_corrupt(
                    LEGACY_PERMISSIONS_FILENAME,
                    f"invalid permission entry on plugin {plugin_id}",
                )
            state = entry.get("state")
            if not isinstance(state, str) or state not in _STORED_GRANT_STATES:
                raise _abort_corrupt(
                    LEGACY_PERMISSIONS_FILENAME,
                    f"invalid permission state on plugin {plugin_id}.{perm_id}",
                )
            grants[perm_id] = copy.deepcopy(entry)

        raw_reset = record.get("grants_reset")
        perms_entry: dict[str, Any] = {
            "source": normalized_source,
            "grants": grants,
            "legacy_denied": bool(record.get("legacy_denied", False)),
            "legacy_denial_superseded": bool(record.get("legacy_denial_superseded", False)),
            "grants_reset": bool(raw_reset),
            "source_changed_at": (
                record["source_changed_at"]
                if isinstance(record.get("source_changed_at"), str)
                else None
            ),
        }
        if record.get("legacy_approved"):
            perms_entry["legacy_approved"] = True
        if isinstance(record.get("legacy_decided_at"), str) and record["legacy_decided_at"]:
            perms_entry["legacy_decided_at"] = record["legacy_decided_at"]
        if isinstance(raw_reset, dict):
            if isinstance(raw_reset.get("at"), str):
                perms_entry["grants_reset_at"] = raw_reset["at"]
            if isinstance(raw_reset.get("reason"), str):
                perms_entry["grants_reset_reason"] = raw_reset["reason"]
        if isinstance(record.get("updated_at"), str) and record["updated_at"]:
            perms_entry["updated_at"] = record["updated_at"]

        converted[plugin_id] = perms_entry

    meta: dict[str, Any] = {}
    if isinstance(raw.get("imported_at"), str):
        meta["imported_at"] = raw["imported_at"]
    if isinstance(raw.get("legacy_import"), dict):
        meta["legacy_import"] = copy.deepcopy(raw["legacy_import"])
    return converted, meta


def _parse_legacy_consents(
    path: Path,
    *,
    source_resolver: Callable[[str], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    raw = _read_json_strict(path, LEGACY_CONSENTS_FILENAME)
    if not isinstance(raw, dict):
        raise _abort_corrupt(LEGACY_CONSENTS_FILENAME, "top-level value is not an object")

    version = raw.get("schema_version")
    if not _is_strict_int(version):
        raise _abort_corrupt(LEGACY_CONSENTS_FILENAME, "schema_version is missing or invalid")
    if version > _CONSENTS_SCHEMA_VERSION:
        raise _abort_unsupported_version(
            LEGACY_CONSENTS_FILENAME,
            found=version,
            supported=_CONSENTS_SCHEMA_VERSION,
        )
    if version != _CONSENTS_SCHEMA_VERSION:
        raise _abort_corrupt(LEGACY_CONSENTS_FILENAME, f"unsupported schema_version={version}")

    plugins_raw = raw.get("plugins")
    if not isinstance(plugins_raw, dict):
        raise _abort_corrupt(LEGACY_CONSENTS_FILENAME, "plugins field is missing or not an object")

    now = _now_iso()
    converted: dict[str, dict[str, Any]] = {}
    for plugin_id, legacy in plugins_raw.items():
        if not isinstance(plugin_id, str) or not plugin_id or not isinstance(legacy, dict):
            raise _abort_corrupt(LEGACY_CONSENTS_FILENAME, "invalid legacy consent record")

        decision = legacy.get("decision")
        decided_at = legacy.get("decided_at")
        if not isinstance(decided_at, str) or not decided_at:
            decided_at = now

        grants: dict[str, dict[str, Any]] = {}
        legacy_denied = False
        legacy_approved = False

        if decision == "approved":
            names = legacy.get("approved_capabilities")
            if not isinstance(names, list):
                raise _abort_corrupt(
                    LEGACY_CONSENTS_FILENAME,
                    f"approved_capabilities must be a list for plugin {plugin_id}",
                )
            for name in names:
                if not isinstance(name, str):
                    raise _abort_corrupt(
                        LEGACY_CONSENTS_FILENAME,
                        f"non-string capability in approved_capabilities for plugin {plugin_id}",
                    )
                permission_id = LEGACY_PERMISSION_NAMES.get(name)
                if permission_id is None:
                    logger.warning(
                        "legacy_host_state_import: legacy capability {!r} has no permission mapping; skipped",
                        name,
                    )
                    continue
                grants[permission_id] = {
                    "state": "granted",
                    "condition": "anytime",
                    "legacy_any": True,
                    "scope": "all",
                    "decided_at": decided_at,
                }
            legacy_approved = True
        elif decision == "denied":
            legacy_denied = True
        else:
            raise _abort_corrupt(
                LEGACY_CONSENTS_FILENAME,
                f"invalid decision {decision!r} for plugin {plugin_id}",
            )

        bound_source: dict[str, Any] | None = None
        if source_resolver is not None:
            try:
                resolved_source = source_resolver(plugin_id)
                if resolved_source is not None:
                    if hasattr(resolved_source, "to_dict"):
                        bound_source = resolved_source.to_dict()
                    elif isinstance(resolved_source, dict):
                        bound_source = copy.deepcopy(resolved_source)
            except Exception as exc:
                logger.warning(
                    "legacy_host_state_import: source_resolver failed for {}: {}",
                    plugin_id,
                    type(exc).__name__,
                )

        entry: dict[str, Any] = {
            "source": bound_source,
            "grants": grants,
            "legacy_denied": legacy_denied,
            "legacy_denial_superseded": False,
            "grants_reset": False,
            "source_changed_at": None,
            "updated_at": now,
        }
        if legacy_approved:
            entry["legacy_approved"] = True
        if legacy_denied:
            entry["legacy_decided_at"] = decided_at
        converted[plugin_id] = entry

    return converted


def _parse_legacy_autostart_pending(path: Path) -> set[str]:
    raw = _read_json_strict(path, LEGACY_AUTOSTART_PENDING_FILENAME)
    if not isinstance(raw, dict):
        raise _abort_corrupt(LEGACY_AUTOSTART_PENDING_FILENAME, "top-level value is not an object")

    if "schema_version" in raw:
        version = raw["schema_version"]
        if not _is_strict_int(version):
            raise _abort_corrupt(LEGACY_AUTOSTART_PENDING_FILENAME, "invalid schema_version")
        if version > _AUTOSTART_SCHEMA_VERSION:
            raise _abort_unsupported_version(
                LEGACY_AUTOSTART_PENDING_FILENAME,
                found=version,
                supported=_AUTOSTART_SCHEMA_VERSION,
            )
        if version != _AUTOSTART_SCHEMA_VERSION:
            raise _abort_corrupt(
                LEGACY_AUTOSTART_PENDING_FILENAME, f"unsupported schema_version={version}"
            )

    if "pending" not in raw or not isinstance(raw["pending"], list):
        raise _abort_corrupt(
            LEGACY_AUTOSTART_PENDING_FILENAME, "pending field is missing or not a list"
        )

    pending: set[str] = set()
    for item in raw["pending"]:
        if not isinstance(item, str) or not item.strip():
            raise _abort_corrupt(
                LEGACY_AUTOSTART_PENDING_FILENAME,
                "pending list contains non-string or empty plugin id",
            )
        pending.add(item.strip())
    return pending


def _parse_legacy_runtime_overrides(path: Path) -> dict[str, dict[str, bool]]:
    raw = _read_json_strict(path, LEGACY_RUNTIME_OVERRIDES_FILENAME)
    if not isinstance(raw, dict):
        raise _abort_corrupt(LEGACY_RUNTIME_OVERRIDES_FILENAME, "top-level value is not an object")

    if "schema_version" in raw:
        version = raw["schema_version"]
        if not _is_strict_int(version):
            raise _abort_corrupt(LEGACY_RUNTIME_OVERRIDES_FILENAME, "invalid schema_version")
        if version > 1:
            raise _abort_unsupported_version(
                LEGACY_RUNTIME_OVERRIDES_FILENAME,
                found=version,
                supported=1,
            )
        if version != 1:
            raise _abort_corrupt(
                LEGACY_RUNTIME_OVERRIDES_FILENAME,
                f"unsupported schema_version={version}",
            )

    overrides: dict[str, dict[str, bool]] = {}
    for plugin_id, value in raw.items():
        if plugin_id == "schema_version":
            continue
        if not isinstance(plugin_id, str) or not plugin_id:
            raise _abort_corrupt(LEGACY_RUNTIME_OVERRIDES_FILENAME, "invalid plugin id key")
        if isinstance(value, bool):
            overrides[plugin_id] = {"enabled": value}
            continue
        if isinstance(value, dict):
            unknown = set(value.keys()) - {"enabled", "auto_start"}
            if unknown or not value:
                raise _abort_corrupt(
                    LEGACY_RUNTIME_OVERRIDES_FILENAME,
                    f"invalid override fields for plugin {plugin_id}: {sorted(str(k) for k in unknown)}",
                )
            parsed_entry: dict[str, bool] = {}
            for field in ("enabled", "auto_start"):
                if field in value:
                    if not isinstance(value[field], bool):
                        raise _abort_corrupt(
                            LEGACY_RUNTIME_OVERRIDES_FILENAME,
                            f"non-bool field {field} for plugin {plugin_id}",
                        )
                    parsed_entry[field] = value[field]
            overrides[plugin_id] = parsed_entry
            continue
        raise _abort_corrupt(
            LEGACY_RUNTIME_OVERRIDES_FILENAME,
            f"invalid override value for plugin {plugin_id}",
        )
    return overrides


def _parse_legacy_permission_switch(path: Path) -> dict[str, Any]:
    raw = _read_json_strict(path, LEGACY_PERMISSION_SWITCH_FILENAME)
    if not isinstance(raw, dict):
        raise _abort_corrupt(LEGACY_PERMISSION_SWITCH_FILENAME, "top-level value is not an object")

    if "schema_version" in raw:
        version = raw["schema_version"]
        if not _is_strict_int(version):
            raise _abort_corrupt(LEGACY_PERMISSION_SWITCH_FILENAME, "invalid schema_version")
        if version > _SWITCH_SCHEMA_VERSION:
            raise _abort_unsupported_version(
                LEGACY_PERMISSION_SWITCH_FILENAME,
                found=version,
                supported=_SWITCH_SCHEMA_VERSION,
            )
        if version != _SWITCH_SCHEMA_VERSION:
            raise _abort_corrupt(
                LEGACY_PERMISSION_SWITCH_FILENAME, f"unsupported schema_version={version}"
            )

    checks_disabled = raw.get("checks_disabled")
    if not isinstance(checks_disabled, bool):
        raise _abort_corrupt(
            LEGACY_PERMISSION_SWITCH_FILENAME, "checks_disabled is missing or not a bool"
        )

    updated_at = raw.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        raise _abort_corrupt(LEGACY_PERMISSION_SWITCH_FILENAME, "updated_at must be str or null")

    return {
        "checks_disabled": checks_disabled,
        "updated_at": updated_at,
    }


def _install_priority(record: dict[str, Any]) -> tuple[int, int, str]:
    """Match ``InstallSourceManager._entry_priority`` for primary/aux ordering."""
    return (
        1 if not bool(record.get("removed", False)) else 0,
        1 if record.get("root_id") == "user" else 0,
        str(record.get("updated_at") or ""),
    )


def _source_from_install_record(install: dict[str, Any] | None) -> dict[str, Any] | None:
    """Build a ``PluginPermissionStore`` source dict from an active install record."""
    if not isinstance(install, dict) or bool(install.get("removed", False)):
        return None
    channel = str(install.get("channel") or "")
    detail = install.get("source_detail")
    if channel == "market":
        fingerprint = (
            str(detail.get("plugin_market_id") or "")
            if isinstance(detail, dict)
            else ""
        )
        return {"channel": "market", "fingerprint": fingerprint} if fingerprint else None
    if channel == "imported":
        fingerprint = (
            str(detail.get("package_sha256") or "")
            if isinstance(detail, dict)
            else ""
        )
        return {"channel": "imported", "fingerprint": fingerprint} if fingerprint else None
    if channel in ("builtin", "manual"):
        return {"channel": channel, "fingerprint": None}
    return None


def _parse_legacy_lock_file(
    path: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Parse ``plugins.lock.json`` into ``(primary_installs, aux_by_pid, install_source_meta)``."""
    try:
        raw_bytes = read_bytes_tolerating_replace(path)
    except OSError as exc:
        raise _abort_read_failed(path.name, exc) from exc

    try:
        lock_file = _parse_lock(raw_bytes)
    except InstallSourceError as exc:
        raise _abort_corrupt(path.name, exc.message or exc.code) from exc

    # Extract optional bundle_ref from raw JSON entries (not carried by LockEntry).
    bundle_refs: dict[tuple[str, str], Any] = {}
    try:
        raw_json = json.loads(raw_bytes.decode("utf-8"))
        for raw_entry in raw_json.get("entries") or ():
            if isinstance(raw_entry, dict) and "bundle_ref" in raw_entry and raw_entry["bundle_ref"] is not None:
                key = (str(raw_entry.get("root_id") or ""), str(raw_entry.get("directory_name") or ""))
                bundle_refs[key] = copy.deepcopy(raw_entry["bundle_ref"])
    except Exception:
        pass

    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in lock_file.entries:
        plugin_id = (entry.plugin_id or entry.directory_name).strip()
        if not plugin_id:
            continue
        try:
            rel_code_path = validate_relative_path(
                entry.directory_name,
                field_name=f"plugins.{plugin_id}.install.rel_code_path",
            )
        except ValueError as exc:
            logger.warning(
                "legacy_host_state_import: skipping lock entry with unsafe path {}: {}",
                entry.directory_name,
                exc,
            )
            continue

        install_record: dict[str, Any] = {
            "root_id": entry.root_id,
            "rel_code_path": rel_code_path,
            "channel": entry.channel,
            "reason": entry.reason,
            "source_detail": _serialize_source_detail_for_json(entry.source_detail),
            "vendor_key": None,
            "installed_at": entry.installed_at,
            "updated_at": entry.updated_at,
            "last_seen_at": entry.last_seen_at,
            "plugin_id": entry.plugin_id,
            "removed": entry.removed,
        }
        if entry.removed:
            install_record["removed_at"] = entry.removed_at
        if entry.package_id:
            install_record["package_id"] = entry.package_id
        if entry.profile_installed is not None:
            install_record["profile_installed"] = entry.profile_installed
        if entry.primary_key in bundle_refs:
            install_record["bundle_ref"] = bundle_refs[entry.primary_key]
        grouped.setdefault(plugin_id, []).append(install_record)

    primary_installs: dict[str, dict[str, Any]] = {}
    aux_by_pid: dict[str, list[dict[str, Any]]] = {}
    for pid, candidates in sorted(grouped.items()):
        ordered = sorted(candidates, key=_install_priority, reverse=True)
        # Removed-only tombstones stay in install_source_aux_entries so
        # plugins[pid].install remains None for uninstalled plugins while
        # preserving tombstone metadata for InstallSourceManager & grant pruning.
        if bool(ordered[0].get("removed", False)):
            aux_by_pid[pid] = ordered
        else:
            primary_installs[pid] = ordered[0]
            if len(ordered) > 1:
                aux_by_pid[pid] = ordered[1:]

    meta: dict[str, Any] = {
        "updated_at": lock_file.updated_at,
        "created_at": lock_file.created_at,
    }
    return primary_installs, aux_by_pid, meta


def _parse_legacy_layout_ledger(path: Path) -> list[str]:
    """Extract unique sorted migrated plugin IDs from ``.neko-plugin-layout-v1.json``."""
    try:
        raw = read_json_tolerating_replace(path)
    except OSError as exc:
        raise _abort_read_failed(LEGACY_LAYOUT_LEDGER_FILENAME, exc) from exc
    except (ValueError, UnicodeError) as exc:
        logger.warning(
            "legacy_host_state_import: ignoring malformed {}: {}",
            LEGACY_LAYOUT_LEDGER_FILENAME,
            type(exc).__name__,
        )
        return []

    if (
        not isinstance(raw, dict)
        or raw.get("version") != _LAYOUT_LEDGER_VERSION
        or not isinstance(raw.get("entries"), list)
    ):
        logger.warning(
            "legacy_host_state_import: ignoring unsupported {} shape",
            LEGACY_LAYOUT_LEDGER_FILENAME,
        )
        return []

    ids: set[str] = set()
    for item in raw["entries"]:
        if isinstance(item, dict):
            pid = item.get("plugin_id")
            if isinstance(pid, str) and pid.strip():
                ids.add(pid.strip())
    return sorted(ids)


def _discover_flat_user_installs(user_exec_root: Path) -> dict[str, dict[str, Any]]:
    """Discover legacy flat user plugin directories under ``user_exec_root``."""
    discovered: dict[str, dict[str, Any]] = {}
    try:
        if not user_exec_root.is_dir():
            return discovered
        children = sorted(user_exec_root.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return discovered

    for child in children:
        if child.name.startswith("."):
            continue
        if _is_link_or_junction(child):
            continue
        if not child.is_dir():
            continue
        manifest_path = child / "plugin.toml"
        if not manifest_path.is_file():
            continue

        try:
            rel_code_path = validate_relative_path(
                child.name, field_name="flat_user_install.rel_code_path"
            )
        except ValueError:
            continue

        plugin_id = child.name
        try:
            parsed = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
            plugin_section = parsed.get("plugin")
            if isinstance(plugin_section, dict) and isinstance(plugin_section.get("id"), str):
                candidate_id = plugin_section["id"].strip()
                if candidate_id:
                    plugin_id = candidate_id
        except Exception:
            pass

        discovered[plugin_id] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "channel": "manual",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": None,
            "updated_at": None,
        }
    return discovered


# ---------------------------------------------------------------------------
# Path discovery & post-commit archiving
# ---------------------------------------------------------------------------


def _resolve_legacy_paths(
    store: HostStateStore,
    *,
    data_root: Path | None,
    config_dir: Path | None,
    lock_path: Path | None,
    user_exec_root: Path | None,
) -> tuple[Path, Path, Path, Path, Path]:
    """Return ``(data_root, config_dir, lock_path, layout_ledger_path, user_exec_root)``."""
    resolved_data_root = (
        Path(data_root).expanduser().resolve()
        if data_root is not None
        else store.path.parent.resolve()
    )

    if config_dir is not None:
        resolved_config_dir = Path(config_dir).expanduser().resolve()
    else:
        mgr = store._config_manager_override
        if mgr is not None and getattr(mgr, "config_dir", None) is not None:
            resolved_config_dir = Path(mgr.config_dir).expanduser().resolve()
        elif mgr is not None and callable(getattr(mgr, "get_runtime_config_path", None)):
            resolved_config_dir = (
                Path(mgr.get_runtime_config_path(LEGACY_PERMISSIONS_FILENAME)).parent.resolve()
            )
        else:
            resolved_config_dir = (resolved_data_root / "config").resolve()

    if lock_path is not None:
        resolved_lock_path = Path(lock_path).expanduser().resolve()
    else:
        env_lock = os.environ.get(ENV_INSTALL_LOCK_PATH, "").strip()
        if env_lock:
            resolved_lock_path = Path(env_lock).expanduser().resolve()
        elif store.exec_root_scope != DEFAULT_EXEC_ROOT_SCOPE:
            scoped_lock = (resolved_data_root / f"plugins.{store.exec_root_scope}.lock.json").resolve()
            env_exec_root = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()
            if scoped_lock.exists() or not env_exec_root:
                resolved_lock_path = scoped_lock
            else:
                legacy_root_lock = (
                    Path(env_exec_root).expanduser().resolve(strict=False).parent
                    / LEGACY_LOCK_FILENAME
                ).resolve(strict=False)
                resolved_lock_path = legacy_root_lock if legacy_root_lock.exists() else scoped_lock
        else:
            resolved_lock_path = (resolved_data_root / LEGACY_LOCK_FILENAME).resolve()

    resolved_ledger_path = (resolved_data_root / LEGACY_LAYOUT_LEDGER_FILENAME).resolve()

    if user_exec_root is not None:
        resolved_user_exec_root = Path(user_exec_root).expanduser().resolve()
    else:
        env_exec = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()
        if env_exec:
            resolved_user_exec_root = Path(env_exec).expanduser().resolve()
        else:
            resolved_user_exec_root = (
                resolved_data_root / ".neko-plugin-installations" / "plugins"
            ).resolve()

    return (
        resolved_data_root,
        resolved_config_dir,
        resolved_lock_path,
        resolved_ledger_path,
        resolved_user_exec_root,
    )


def _archive_migrated_files(
    *,
    data_root: Path,
    files: list[Path],
) -> tuple[Path | None, tuple[Path, ...]]:
    """Move migrated legacy files into ``<DATA_ROOT>/.migrated-v1-archive/<timestamp>/``."""
    existing = [p for p in files if p.exists()]
    if not existing:
        return None, ()

    archive_base = data_root / ARCHIVE_DIRNAME
    archive_dir = archive_base / _archive_timestamp()
    suffix = 1
    while archive_dir.exists():
        archive_dir = archive_base / f"{_archive_timestamp()}_{suffix}"
        suffix += 1
    archive_dir.mkdir(parents=True, exist_ok=True)

    resolved_data_root = data_root.resolve(strict=False)
    archived: list[Path] = []
    for src in existing:
        resolved_src = src.resolve(strict=False)
        try:
            rel_subpath = resolved_src.relative_to(resolved_data_root)
        except ValueError:
            rel_subpath = Path("external") / src.name

        dst = archive_dir / rel_subpath
        if dst.exists():
            counter = 1
            while dst.exists():
                dst = dst.with_name(f"{dst.stem}_{counter}{dst.suffix}")
                counter += 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            try:
                replace_with_busy_retry(src, dst)
            except OSError:
                shutil.move(str(src), str(dst))
            archived.append(dst)
        except OSError as exc:
            logger.warning(
                "legacy_host_state_import: failed to archive {} -> {}: {}",
                src,
                dst,
                type(exc).__name__,
            )

    return archive_dir, tuple(archived)


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


def ensure_imported_or_load(
    store: HostStateStore,
    *,
    data_root: Path | None = None,
    config_dir: Path | None = None,
    lock_path: Path | None = None,
    user_exec_root: Path | None = None,
    source_resolver: Callable[[str], Any] | None = None,
) -> LegacyImportResult:
    """Load ``plugin_host_state.json`` if it exists; otherwise run one-time legacy import.

    Guarantees:
    - Never runs legacy import once ``plugin_host_state.json`` already exists.
    - Aborts without writing ``plugin_host_state.json`` and places ``store`` into
      ``corrupt_locked`` if ANY active legacy security/runtime file is unreadable,
      corrupt, or has an unsupported newer schema version.
    - After atomic commit of ``plugin_host_state.json``, moves all migrated
      legacy files into ``<DATA_ROOT>/.migrated-v1-archive/<timestamp>/``.
    """
    host_state_path = store.path

    # 1. If plugin_host_state.json already exists (or cannot even be stat'd),
    #    load/validate it directly and never run legacy import.
    try:
        os.stat(host_state_path)
    except FileNotFoundError:
        pass
    except OSError:
        store.refresh_if_changed(force=True)
        return LegacyImportResult(status="corrupt_locked", error=store.corrupt_error)
    else:
        store.refresh_if_changed()
        if store.corrupt_locked:
            return LegacyImportResult(status="corrupt_locked", error=store.corrupt_error)
        # Best-effort sweep of leftover legacy files from an interrupted archive step.
        archive_dir: Path | None = None
        archived_files: tuple[Path, ...] = ()
        try:
            (
                resolved_data_root,
                resolved_config_dir,
                resolved_lock_path,
                resolved_ledger_path,
                _resolved_user_exec_root,
            ) = _resolve_legacy_paths(
                store,
                data_root=data_root,
                config_dir=config_dir,
                lock_path=lock_path,
                user_exec_root=user_exec_root,
            )
            leftover: list[Path] = []
            for candidate in (
                resolved_lock_path,
                resolved_config_dir / LEGACY_PERMISSIONS_FILENAME,
                resolved_config_dir / LEGACY_CONSENTS_FILENAME,
                resolved_config_dir / LEGACY_CONSENTS_MARKER_FILENAME,
                resolved_config_dir / LEGACY_AUTOSTART_PENDING_FILENAME,
                resolved_config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME,
                resolved_config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
                resolved_ledger_path,
            ):
                if candidate.exists():
                    leftover.append(candidate)
            if leftover:
                store._assert_writable(host_state_path.name)
                archive_dir, archived_files = _archive_migrated_files(
                    data_root=resolved_data_root,
                    files=leftover,
                )
        except Exception as exc:
            logger.warning(
                "legacy_host_state_import: leftover legacy archive skipped: err_type={}",
                type(exc).__name__,
            )
        return LegacyImportResult(
            status="already_exists",
            archive_dir=archive_dir,
            archived_files=archived_files,
        )

    # 2. Discover all legacy files.
    (
        resolved_data_root,
        resolved_config_dir,
        resolved_lock_path,
        resolved_ledger_path,
        resolved_user_exec_root,
    ) = _resolve_legacy_paths(
        store,
        data_root=data_root,
        config_dir=config_dir,
        lock_path=lock_path,
        user_exec_root=user_exec_root,
    )

    perms_path = resolved_config_dir / LEGACY_PERMISSIONS_FILENAME
    consents_path = resolved_config_dir / LEGACY_CONSENTS_FILENAME
    consents_marker_path = resolved_config_dir / LEGACY_CONSENTS_MARKER_FILENAME
    autostart_pending_path = resolved_config_dir / LEGACY_AUTOSTART_PENDING_FILENAME
    runtime_overrides_path = resolved_config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME
    perm_switch_path = resolved_config_dir / LEGACY_PERMISSION_SWITCH_FILENAME

    try:
        has_lock = _check_file_exists_strict(resolved_lock_path, resolved_lock_path.name)
        has_perms = _check_file_exists_strict(perms_path, LEGACY_PERMISSIONS_FILENAME)
        has_consents = _check_file_exists_strict(consents_path, LEGACY_CONSENTS_FILENAME)
        has_marker = _check_file_exists_strict(
            consents_marker_path, LEGACY_CONSENTS_MARKER_FILENAME
        )
        has_autostart_pending = _check_file_exists_strict(
            autostart_pending_path, LEGACY_AUTOSTART_PENDING_FILENAME
        )
        has_runtime_overrides = _check_file_exists_strict(
            runtime_overrides_path, LEGACY_RUNTIME_OVERRIDES_FILENAME
        )
        has_perm_switch = _check_file_exists_strict(
            perm_switch_path, LEGACY_PERMISSION_SWITCH_FILENAME
        )
        has_layout_ledger = _check_file_exists_strict(
            resolved_ledger_path, LEGACY_LAYOUT_LEDGER_FILENAME
        )

        flat_user_installs = _discover_flat_user_installs(resolved_user_exec_root)

        present_legacy_files: list[Path] = []
        for present, candidate in (
            (has_lock, resolved_lock_path),
            (has_perms, perms_path),
            (has_consents, consents_path),
            (has_marker, consents_marker_path),
            (has_autostart_pending, autostart_pending_path),
            (has_runtime_overrides, runtime_overrides_path),
            (has_perm_switch, perm_switch_path),
            (has_layout_ledger, resolved_ledger_path),
        ):
            if present:
                present_legacy_files.append(candidate)

        if not present_legacy_files and not flat_user_installs:
            store.refresh_if_changed()
            return LegacyImportResult(status="no_legacy_files")

        # 3. Parse all legacy files strictly BEFORE writing anything to disk.
        imported_sources: list[str] = []
        doc = make_empty_host_state(exec_root_scope=store.exec_root_scope)
        doc["state_rev"] = 1

        # 3a. Install lock + flat user installs (parsed BEFORE legacy consents
        #     so migrated consent records bind to their install source).
        lock_installs: dict[str, dict[str, Any]] = {}
        aux_by_pid: dict[str, list[dict[str, Any]]] = {}
        install_source_meta: dict[str, Any] | None = None
        if has_lock:
            lock_installs, aux_by_pid, install_source_meta = _parse_legacy_lock_file(
                resolved_lock_path
            )
            imported_sources.append(resolved_lock_path.name)

        merged_installs: dict[str, dict[str, Any]] = dict(lock_installs)
        for pid, flat_record in flat_user_installs.items():
            existing = merged_installs.get(pid)
            if existing is None or existing["root_id"] != "user":
                if existing is not None:
                    aux_by_pid.setdefault(pid, []).append(existing)
                    aux_by_pid[pid] = sorted(
                        aux_by_pid[pid], key=_install_priority, reverse=True
                    )
                merged_installs[pid] = flat_record

        aux_entries: list[dict[str, Any]] = []
        for pid in sorted(aux_by_pid):
            aux_entries.extend(aux_by_pid[pid])
        if aux_entries:
            doc["install_source_aux_entries"] = aux_entries
        if install_source_meta is not None:
            doc["install_source_meta"] = install_source_meta

        # 3b. Permission master switch
        if has_perm_switch:
            doc["permission_switch"] = _parse_legacy_permission_switch(perm_switch_path)
            imported_sources.append(LEGACY_PERMISSION_SWITCH_FILENAME)

        # 3c. 3-way matrix: plugin_permissions.json x plugin_consents.json x plugin_consents.imported.json
        # Import plugin_consents.json ONLY when BOTH plugin_permissions.json and
        # plugin_consents.imported.json are absent.
        def _consent_source_resolver(plugin_id: str) -> Any:
            if source_resolver is not None:
                resolved = source_resolver(plugin_id)
                if resolved is not None:
                    return resolved
            return _source_from_install_record(merged_installs.get(plugin_id))

        imported_permissions: dict[str, dict[str, Any]] = {}
        if has_perms:
            imported_permissions, perms_meta = _parse_legacy_permissions(perms_path)
            imported_sources.append(LEGACY_PERMISSIONS_FILENAME)
            if "imported_at" in perms_meta:
                doc["imported_at"] = perms_meta["imported_at"]
            if "legacy_import" in perms_meta:
                doc["legacy_import"] = perms_meta["legacy_import"]
        elif has_consents and not has_marker:
            imported_permissions = _parse_legacy_consents(
                consents_path, source_resolver=_consent_source_resolver
            )
            imported_sources.append(LEGACY_CONSENTS_FILENAME)
            doc["imported_at"] = _now_iso()
            doc["legacy_import"] = {
                "status": "imported",
                "plugins": len(imported_permissions),
                "skipped": 0,
            }
        elif has_marker:
            doc["imported_at"] = _now_iso()
            doc["legacy_import"] = {
                "status": "already_imported",
                "plugins": 0,
                "skipped": 0,
            }

        # 3d. Autostart pending list (negative -> positive conversion below)
        pending_autostart: set[str] = set()
        if has_autostart_pending:
            pending_autostart = _parse_legacy_autostart_pending(autostart_pending_path)
            imported_sources.append(LEGACY_AUTOSTART_PENDING_FILENAME)

        # 3e. Runtime overrides
        runtime_overrides: dict[str, dict[str, bool]] = {}
        if has_runtime_overrides:
            runtime_overrides = _parse_legacy_runtime_overrides(runtime_overrides_path)
            imported_sources.append(LEGACY_RUNTIME_OVERRIDES_FILENAME)

        # 3f. Layout migration ledger IDs
        if has_layout_ledger:
            doc["legacy_layout_migrated_ids"] = _parse_legacy_layout_ledger(resolved_ledger_path)
            imported_sources.append(LEGACY_LAYOUT_LEDGER_FILENAME)

        # 4. Assemble unified plugins map.
        all_plugin_ids = sorted(
            set(merged_installs.keys())
            | set(imported_permissions.keys())
            | set(runtime_overrides.keys())
            | set(pending_autostart)
        )
        for pid in all_plugin_ids:
            entry = make_default_plugin_entry()

            install = merged_installs.get(pid)
            if install is not None:
                entry["install"] = install

            override = runtime_overrides.get(pid)
            if override is not None:
                if "enabled" in override:
                    entry["runtime"]["enabled"] = override["enabled"]
                if "auto_start" in override:
                    entry["runtime"]["auto_start"] = override["auto_start"]

            # Convert negative pending list -> positive autostart_approved:
            # - pending list -> False (and autostart_pending=True)
            # - non-builtin active user installs NOT in pending -> True
            # - builtin or non-installed plugins -> False
            if pid in pending_autostart:
                entry["runtime"]["autostart_approved"] = False
                entry["runtime"]["autostart_pending"] = True
            elif (
                install is not None
                and install.get("root_id") == "user"
                and not bool(install.get("removed", False))
            ):
                entry["runtime"]["autostart_approved"] = True
            else:
                entry["runtime"]["autostart_approved"] = False

            perms = imported_permissions.get(pid)
            if perms is not None:
                entry["permissions"] = perms

            doc["plugins"][pid] = entry

    except _ImportAbortError as aborted:
        logger.error(
            "legacy_host_state_import: aborting import and entering corrupt_locked: code={} details={}",
            aborted.error.code,
            aborted.error.details,
        )
        store.enter_corrupt_locked(aborted.error, from_legacy_import=True)
        return LegacyImportResult(status="corrupt_locked", error=aborted.error)

    # 5. Atomically commit plugin_host_state.json (exclusive create, no overwrite).
    created = store.commit_imported_document(doc)
    if not created:
        return LegacyImportResult(status="raced_existing")

    # 6. Move all migrated legacy files into <DATA_ROOT>/.migrated-v1-archive/<timestamp>/.
    archive_dir, archived_files = _archive_migrated_files(
        data_root=resolved_data_root,
        files=present_legacy_files,
    )
    return LegacyImportResult(
        status="imported",
        archive_dir=archive_dir,
        archived_files=archived_files,
        imported_sources=tuple(imported_sources),
    )


__all__ = [
    "ARCHIVE_DIRNAME",
    "LEGACY_AUTOSTART_PENDING_FILENAME",
    "LEGACY_CONSENTS_FILENAME",
    "LEGACY_CONSENTS_MARKER_FILENAME",
    "LEGACY_LAYOUT_LEDGER_FILENAME",
    "LEGACY_LOCK_FILENAME",
    "LEGACY_PERMISSIONS_FILENAME",
    "LEGACY_PERMISSION_SWITCH_FILENAME",
    "LEGACY_RUNTIME_OVERRIDES_FILENAME",
    "LegacyImportResult",
    "ensure_imported_or_load",
]
