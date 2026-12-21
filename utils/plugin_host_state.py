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

"""Shared L1 stdlib-only primitives for ``plugin_host_state.json``.

Provides canonical path identity, scope hashing, location resolution, schema
validation, symlink/reparse-point checks, and fail-closed read-only lookup
helpers shared by ``plugin.server.infrastructure.host_state_store`` and
Main-side consumers such as ``services.theater.stage_media``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

HOST_STATE_FILENAME = "plugin_host_state.json"
HOST_STATE_SCHEMA_VERSION = 1
RUNTIME_POLICY_SCHEMA_VERSION = 1
DEFAULT_EXEC_ROOT_SCOPE = "default"

ENV_HOST_STATE_PATH = "NEKO_PLUGIN_HOST_STATE_PATH"
ENV_RUNTIME_POLICY_PATH = "NEKO_PLUGIN_RUNTIME_POLICY_PATH"
ENV_INSTALL_LOCK_PATH = "NEKO_PLUGIN_INSTALL_LOCK_PATH"
ENV_PLUGIN_CONFIG_ROOT = "PLUGIN_CONFIG_ROOT"

LEGAL_ROOT_IDS = frozenset({"builtin", "user"})
LEGAL_CHANNELS = frozenset({"builtin", "manual", "imported", "market"})
LEGAL_REASONS = frozenset({"user_requested", "auto_dependency"})
LEGAL_GRANT_STATES = frozenset({"granted", "denied", "undecided"})
LEGAL_AUTOSTART_GATES = frozenset({"none", "pending", "approved"})

REQUIRED_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "state_rev",
        "exec_root_scope",
        "permission_switch",
        "installs",
        "plugins",
        "vendor_refs",
        "pending_gc",
        "legacy_layout_migrated_ids",
    }
)

_PATH_SPLIT_RE = re.compile(r"[/\\]")
_GEN_DIR_RE = re.compile(r"^[0-9a-f]{8}$")
_LX_SYMLINK_REPARSE_TAG = 0xA000001D


class UnsupportedHostStateSchemaError(ValueError):
    """Raised when ``schema_version`` is newer than ``HOST_STATE_SCHEMA_VERSION``."""

    def __init__(self, found: int, *, supported: int = HOST_STATE_SCHEMA_VERSION) -> None:
        super().__init__(f"Unsupported host state schema_version: {found}")
        self.found = found
        self.supported = supported


class InvalidHostStateSchemaError(ValueError):
    """Raised when a ``plugin_host_state.json`` document fails schema validation."""


@dataclass(frozen=True, slots=True)
class HostStateLocation:
    exec_root: Path
    host_state_path: Path
    exec_root_scope: str


@dataclass(frozen=True, slots=True)
class HostStateReadResult:
    status: Literal["missing", "valid", "corrupt_or_unsupported"]
    document: dict[str, Any] | None = None
    reason: str | None = None


def is_symlink_or_reparse_point(path: str | os.PathLike[str]) -> bool:
    """Return True if ``path`` is a symlink, Windows junction, or link reparse point.

    OneDrive / Cloud Files placeholders carry ``FILE_ATTRIBUTE_REPARSE_POINT``
    with non-link reparse tags; those return ``False`` when ``st_reparse_tag``
    is non-zero and outside the symlink/mount-point/LX-symlink tag set.
    """
    try:
        if os.path.islink(path):
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(path):
            return True
        meta = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(getattr(meta, "st_mode", 0)):
        return True
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attrs = getattr(meta, "st_file_attributes", 0) or 0
    if not (reparse_attr and (attrs & reparse_attr)):
        return False
    reparse_tag = getattr(meta, "st_reparse_tag", None)
    if isinstance(reparse_tag, int) and reparse_tag != 0:
        link_tags = (
            getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
            getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
            _LX_SYMLINK_REPARSE_TAG,
        )
        return reparse_tag in link_tags
    # When st_reparse_tag is unavailable or 0, treat reparse points fail-closed.
    return True


def normalize_rel_key(rel_path: Any) -> str:
    """Normalize a relative install path for cross-platform key comparison."""
    text = unicodedata.normalize("NFC", str(rel_path or "").replace("\\", "/").strip("/"))
    return text.casefold() if os.name == "nt" else text


def filesystem_is_case_insensitive(path: Path) -> bool:
    """Probe the nearest existing ancestor without assuming platform defaults."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    while probe.parent != probe:
        name = probe.name
        for index, character in enumerate(name):
            swapped = character.swapcase()
            if swapped == character:
                continue
            alternate = probe.with_name(f"{name[:index]}{swapped}{name[index + 1:]}")
            try:
                return os.path.samefile(probe, alternate)
            except OSError:
                return False
        probe = probe.parent
    return False


def normalise_unicode_path_identity(path: Path) -> str:
    """Normalise Unicode only when alternate spellings name the same path."""
    comparable = os.path.normpath(str(path))
    nfc = unicodedata.normalize("NFC", comparable)
    for alternate in {nfc, unicodedata.normalize("NFD", comparable)}:
        if alternate == comparable:
            continue
        try:
            if os.path.samefile(comparable, alternate):
                return nfc
        except OSError:
            continue
    return comparable


def comparable_path_identity(path: Path, *, case_probe: Path | None = None) -> str:
    resolved = path.expanduser().resolve(strict=False)
    comparable = normalise_unicode_path_identity(resolved)
    if filesystem_is_case_insensitive(case_probe if case_probe is not None else resolved):
        comparable = comparable.casefold()
    return comparable


def compute_exec_root_scope(config_root: str | Path, *, case_probe: Path | None = None) -> str:
    """Return the stable 16-hex scope hash for an execution root.

    For a logical path, pass its physical directory as the case sensitivity probe.
    """
    comparable = comparable_path_identity(Path(config_root), case_probe=case_probe)
    return hashlib.sha256(comparable.encode("utf-8")).hexdigest()[:16]


def effective_exec_root_scope(
    execution_root: str,
    *,
    default_exec_root: Path | None = None,
) -> str:
    """Resolve ``exec_root_scope`` for an optional explicit ``PLUGIN_CONFIG_ROOT``."""
    if not execution_root:
        return DEFAULT_EXEC_ROOT_SCOPE
    if default_exec_root is not None:
        if comparable_path_identity(Path(execution_root)) == comparable_path_identity(
            default_exec_root
        ):
            return DEFAULT_EXEC_ROOT_SCOPE
    return compute_exec_root_scope(execution_root)


def _normalize_absolute_path(raw: str | None) -> Path | None:
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            return None
        return path.resolve(strict=False)
    except Exception:  # noqa: BLE001
        return None


def standard_runtime_root() -> Path:
    app_name = "N.E.K.O"
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base).expanduser().resolve(strict=False) / app_name
        return Path.home() / "AppData" / "Local" / app_name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / app_name
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return base.resolve(strict=False) / app_name


def resolve_storage_policy_path() -> Path:
    """Return the expected ``storage_policy.json`` path under the anchor root."""
    anchor_root = (
        _normalize_absolute_path(os.environ.get("NEKO_STORAGE_ANCHOR_ROOT"))
        or standard_runtime_root()
    )
    return anchor_root / "state" / "storage_policy.json"


def resolve_active_runtime_data_root() -> Path:
    """Resolve the active runtime data root from storage env/policy without L4 imports."""
    selected_root = _normalize_absolute_path(os.environ.get("NEKO_STORAGE_SELECTED_ROOT"))
    if selected_root is not None:
        return selected_root
    anchor_root = (
        _normalize_absolute_path(os.environ.get("NEKO_STORAGE_ANCHOR_ROOT"))
        or standard_runtime_root()
    )
    try:
        payload = json.loads(
            (anchor_root / "state" / "storage_policy.json").read_text(encoding="utf-8")
        )
    except Exception:  # noqa: BLE001
        payload = None
    if isinstance(payload, dict):
        policy_root = _normalize_absolute_path(payload.get("selected_root"))
        if policy_root is not None:
            return policy_root
    return anchor_root


def resolve_env_host_state_override(
    *,
    default_exec_root: Path | None = None,
) -> tuple[Path, str] | None:
    """Resolve explicit host-state path env overrides.

    Priority: ``NEKO_PLUGIN_HOST_STATE_PATH`` > ``NEKO_PLUGIN_RUNTIME_POLICY_PATH``
    > ``NEKO_PLUGIN_INSTALL_LOCK_PATH``.
    """
    execution_root = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()
    resolved_default_exec_root = (
        default_exec_root
        if default_exec_root is not None
        else (
            resolve_active_runtime_data_root() / ".neko-plugin-installations" / "plugins"
            if execution_root
            else None
        )
    )
    host_state_env = os.environ.get(ENV_HOST_STATE_PATH, "").strip()
    if host_state_env:
        return (
            Path(host_state_env).expanduser().resolve(),
            effective_exec_root_scope(execution_root, default_exec_root=resolved_default_exec_root),
        )
    runtime_policy_env = os.environ.get(ENV_RUNTIME_POLICY_PATH, "").strip()
    if runtime_policy_env:
        return (
            Path(runtime_policy_env).expanduser().resolve(),
            effective_exec_root_scope(execution_root, default_exec_root=resolved_default_exec_root),
        )
    install_lock_env = os.environ.get(ENV_INSTALL_LOCK_PATH, "").strip()
    if install_lock_env:
        lock_path = Path(install_lock_env).expanduser().resolve()
        if lock_path.name == "plugins.lock.json":
            sibling = lock_path.with_name(HOST_STATE_FILENAME)
        else:
            lock_scope = compute_exec_root_scope(lock_path)
            sibling = lock_path.with_name(f"plugin_host_state.{lock_scope}.json")
        return sibling, effective_exec_root_scope(
            execution_root,
            default_exec_root=resolved_default_exec_root,
        )
    return None


def resolve_host_state_location_for_root(
    data_root: Path | str,
    *,
    honor_env_overrides: bool | None = True,
) -> HostStateLocation:
    """Resolve ``(exec_root, host_state_path, exec_root_scope)`` for ``data_root``.

    Honours ``NEKO_PLUGIN_HOST_STATE_PATH`` / ``NEKO_PLUGIN_RUNTIME_POLICY_PATH`` /
    ``NEKO_PLUGIN_INSTALL_LOCK_PATH`` / ``PLUGIN_CONFIG_ROOT`` when
    ``honor_env_overrides`` is ``True``, ignores them when ``False``, and applies
    them only when ``data_root`` matches the active runtime data root when
    ``honor_env_overrides`` is ``None``.
    """
    root = Path(data_root)
    default_exec_root = root / ".neko-plugin-installations" / "plugins"
    default_host_state = root / HOST_STATE_FILENAME
    host_state_override = os.environ.get(ENV_HOST_STATE_PATH, "").strip()
    runtime_policy_override = os.environ.get(ENV_RUNTIME_POLICY_PATH, "").strip()
    install_lock_override = os.environ.get(ENV_INSTALL_LOCK_PATH, "").strip()
    exec_root_override = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()

    if not (
        host_state_override
        or runtime_policy_override
        or install_lock_override
        or exec_root_override
    ):
        return HostStateLocation(
            exec_root=default_exec_root,
            host_state_path=default_host_state,
            exec_root_scope=DEFAULT_EXEC_ROOT_SCOPE,
        )
    if honor_env_overrides is False:
        return HostStateLocation(
            exec_root=default_exec_root,
            host_state_path=default_host_state,
            exec_root_scope=DEFAULT_EXEC_ROOT_SCOPE,
        )
    try:
        if honor_env_overrides is None:
            active_root = resolve_active_runtime_data_root()
            if comparable_path_identity(root) != comparable_path_identity(active_root):
                return HostStateLocation(
                    exec_root=default_exec_root,
                    host_state_path=default_host_state,
                    exec_root_scope=DEFAULT_EXEC_ROOT_SCOPE,
                )

        exec_root = (
            Path(exec_root_override).expanduser().resolve(strict=False)
            if exec_root_override
            else default_exec_root
        )
        env_override = resolve_env_host_state_override(default_exec_root=default_exec_root)
        if env_override is not None:
            host_state_path, scope = env_override
            return HostStateLocation(
                exec_root=exec_root,
                host_state_path=host_state_path,
                exec_root_scope=scope,
            )

        scope = effective_exec_root_scope(
            exec_root_override,
            default_exec_root=default_exec_root,
        )
        if scope == DEFAULT_EXEC_ROOT_SCOPE:
            return HostStateLocation(
                exec_root=exec_root,
                host_state_path=default_host_state,
                exec_root_scope=DEFAULT_EXEC_ROOT_SCOPE,
            )
        return HostStateLocation(
            exec_root=exec_root,
            host_state_path=(root / f"plugin_host_state.{scope}.json").resolve(strict=False),
            exec_root_scope=scope,
        )
    except Exception:  # noqa: BLE001
        return HostStateLocation(
            exec_root=default_exec_root,
            host_state_path=default_host_state,
            exec_root_scope=DEFAULT_EXEC_ROOT_SCOPE,
        )


def validate_relative_path(value: Any, *, field_name: str = "rel_path") -> str:
    """Validate that ``value`` is a safe relative path with zero absolute/escape forms."""
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{field_name} must be a non-empty relative path string")
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain NUL bytes")
    if value.startswith(("/", "\\")):
        raise ValueError(f"{field_name} must be relative, not absolute: {value!r}")

    win_path = PureWindowsPath(value)
    posix_path = PurePosixPath(value)
    if win_path.drive or win_path.root or win_path.is_absolute() or posix_path.is_absolute():
        raise ValueError(f"{field_name} must be relative, not absolute: {value!r}")

    segments = _PATH_SPLIT_RE.split(value)
    if not segments or any(seg in ("", ".", "..") for seg in segments):
        raise ValueError(f"{field_name} contains illegal path traversal or empty segment: {value!r}")
    return value


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_optional_str(value: Any, *, field_name: str) -> None:
    if value is not None and not isinstance(value, str):
        raise InvalidHostStateSchemaError(f"{field_name} must be str or null")


def make_install_key(root_id: str, rel_code_path: str) -> str:
    """Return canonical ``<root_id>:<normalized_rel_code_path>`` key for ``doc["installs"]``."""
    normalized_rel = str(rel_code_path or "").replace("\\", "/").strip("/")
    return f"{root_id}:{normalized_rel}"


def iter_installs_in_doc(
    doc: Mapping[str, Any],
    *,
    root_id: str | None = None,
    include_removed: bool = False,
    plugin_id: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Return detached ``(install_key, install_record)`` pairs matching optional filters."""
    installs = doc.get("installs")
    if not isinstance(installs, Mapping):
        return []
    results: list[tuple[str, dict[str, Any]]] = []
    for install_key, inst in installs.items():
        if not isinstance(install_key, str) or not isinstance(inst, Mapping):
            continue
        if root_id is not None and inst.get("root_id") != root_id:
            continue
        if not include_removed and bool(inst.get("removed", False)):
            continue
        if plugin_id is not None and inst.get("plugin_id") != plugin_id:
            continue
        results.append((install_key, copy.deepcopy(dict(inst))))
    return results


def get_install_record_in_doc(
    doc: Mapping[str, Any],
    plugin_id: str,
    *,
    root_id: str | None = None,
) -> dict[str, Any] | None:
    """Return active non-removed install matching ``plugin_id`` (preferring ``user`` over ``builtin``)."""
    if not plugin_id:
        return None
    candidates = iter_installs_in_doc(
        doc, root_id=root_id, include_removed=False, plugin_id=plugin_id
    )
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            1 if item[1].get("root_id") == "user" else 0,
            str(item[1].get("updated_at") or ""),
            item[0],
        ),
        reverse=True,
    )
    return candidates[0][1]


def find_install_by_rel_path_in_doc(
    doc: Mapping[str, Any],
    root_id: str,
    rel_code_path: str,
    *,
    include_removed: bool = False,
) -> tuple[str, dict[str, Any]] | None:
    """Find ``(install_key, install_record)`` matching ``(root_id, rel_code_path)``."""
    normalized_rel = str(rel_code_path or "").replace("\\", "/").strip("/")
    if not normalized_rel:
        return None
    installs = doc.get("installs")
    if isinstance(installs, Mapping):
        exact_key = make_install_key(root_id, normalized_rel)
        exact_inst = installs.get(exact_key)
        if (
            isinstance(exact_inst, Mapping)
            and exact_inst.get("root_id") == root_id
            and (include_removed or not bool(exact_inst.get("removed", False)))
        ):
            return exact_key, copy.deepcopy(dict(exact_inst))

    target = normalize_rel_key(normalized_rel)
    if not target:
        return None
    matches = [
        (key, inst)
        for key, inst in iter_installs_in_doc(
            doc, root_id=root_id, include_removed=include_removed
        )
        if normalize_rel_key(inst.get("rel_code_path")) == target
    ]
    if not matches:
        return None
    matches.sort(
        key=lambda item: (
            1 if not bool(item[1].get("removed", False)) else 0,
            str(item[1].get("updated_at") or ""),
            item[0],
        ),
        reverse=True,
    )
    return matches[0]


def make_default_runtime_entry() -> dict[str, Any]:
    return {
        "enabled": None,
        "auto_start": None,
        "autostart_gate": "none",
    }


def make_default_permissions_entry() -> dict[str, Any]:
    return {
        "source": None,
        "permissions": {},
        "legacy_denied": False,
        "legacy_denial_superseded": False,
        "grants_reset": None,
        "source_changed_at": None,
    }


def make_default_plugin_entry() -> dict[str, Any]:
    return {
        "runtime": make_default_runtime_entry(),
        "permissions": make_default_permissions_entry(),
    }


def make_empty_host_state(*, exec_root_scope: str = DEFAULT_EXEC_ROOT_SCOPE) -> dict[str, Any]:
    return {
        "schema_version": HOST_STATE_SCHEMA_VERSION,
        "state_rev": 0,
        "exec_root_scope": exec_root_scope,
        "permission_switch": {
            "checks_disabled": False,
            "updated_at": None,
        },
        "installs": {},
        "plugins": {},
        "vendor_refs": {},
        "pending_gc": [],
        "legacy_layout_migrated_ids": [],
    }


def validate_install_record(
    install: Any,
    *,
    plugin_id: str,
    field_prefix: str | None = None,
    allow_null: bool = True,
) -> None:
    prefix = field_prefix or f"plugins.{plugin_id}.install"
    if install is None:
        if allow_null:
            return
        raise InvalidHostStateSchemaError(f"{prefix} must be object")
    if not isinstance(install, dict):
        raise InvalidHostStateSchemaError(
            f"{prefix} must be object or null" if allow_null else f"{prefix} must be object"
        )

    root_id = install.get("root_id")
    if not isinstance(root_id, str) or root_id not in LEGAL_ROOT_IDS:
        raise InvalidHostStateSchemaError(f"{prefix}.root_id is invalid")

    try:
        validate_relative_path(
            install.get("rel_code_path"),
            field_name=f"{prefix}.rel_code_path",
        )
    except ValueError as exc:
        raise InvalidHostStateSchemaError(str(exc)) from exc

    channel = install.get("channel")
    if not isinstance(channel, str) or channel not in LEGAL_CHANNELS:
        raise InvalidHostStateSchemaError(f"{prefix}.channel is invalid")

    reason = install.get("reason")
    if reason is not None and (not isinstance(reason, str) or reason not in LEGAL_REASONS):
        raise InvalidHostStateSchemaError(f"{prefix}.reason is invalid")

    source_detail = install.get("source_detail")
    if source_detail is not None and not isinstance(source_detail, dict):
        raise InvalidHostStateSchemaError(
            f"{prefix}.source_detail must be object or null"
        )

    _validate_optional_str(install.get("vendor_key"), field_name=f"{prefix}.vendor_key")
    _validate_optional_str(
        install.get("installed_at"), field_name=f"{prefix}.installed_at"
    )
    _validate_optional_str(install.get("updated_at"), field_name=f"{prefix}.updated_at")
    _validate_optional_str(install.get("last_seen_at"), field_name=f"{prefix}.last_seen_at")
    _validate_optional_str(install.get("removed_at"), field_name=f"{prefix}.removed_at")
    if "removed" in install and not isinstance(install.get("removed"), bool):
        raise InvalidHostStateSchemaError(f"{prefix}.removed must be bool")
    if "profile_dir" in install:
        raise InvalidHostStateSchemaError(
            f"{prefix} must not contain absolute path field profile_dir"
        )


def validate_runtime_record(runtime: Any, *, plugin_id: str) -> None:
    if not isinstance(runtime, dict):
        raise InvalidHostStateSchemaError(f"plugins.{plugin_id}.runtime must be an object")
    for legacy_key in ("autostart_approved", "autostart_pending"):
        if legacy_key in runtime:
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.runtime.{legacy_key} is not supported in host state v1"
            )
    for opt_bool in ("enabled", "auto_start"):
        val = runtime.get(opt_bool)
        if val is not None and not isinstance(val, bool):
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.runtime.{opt_bool} must be bool or null"
            )
    gate = runtime.get("autostart_gate")
    if not isinstance(gate, str) or gate not in LEGAL_AUTOSTART_GATES:
        raise InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.runtime.autostart_gate must be one of {sorted(LEGAL_AUTOSTART_GATES)}"
        )


def validate_permissions_record(permissions: Any, *, plugin_id: str) -> None:
    if not isinstance(permissions, dict):
        raise InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions must be an object")
    for legacy_key in ("grants", "grants_reset_at", "grants_reset_reason"):
        if legacy_key in permissions:
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.{legacy_key} is not supported in host state v1"
            )

    source = permissions.get("source")
    if source is not None:
        if not isinstance(source, dict) or not isinstance(source.get("channel"), str):
            raise InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions.source is invalid")
        fp = source.get("fingerprint")
        if fp is not None and not isinstance(fp, str):
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.source.fingerprint must be str or null"
            )

    grants = permissions.get("permissions")
    if not isinstance(grants, dict):
        raise InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.permissions.permissions must be an object"
        )
    for perm_id, entry in grants.items():
        if not isinstance(perm_id, str) or not perm_id or not isinstance(entry, dict):
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.permissions contains invalid entry"
            )
        state = entry.get("state")
        if not isinstance(state, str) or state not in LEGAL_GRANT_STATES:
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.permissions.{perm_id}.state is invalid"
            )

    for bool_field in ("legacy_denied", "legacy_denial_superseded"):
        if bool_field not in permissions or not isinstance(permissions.get(bool_field), bool):
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.{bool_field} must be bool"
            )

    if "grants_reset" not in permissions:
        raise InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.permissions.grants_reset is required"
        )
    grants_reset = permissions.get("grants_reset")
    if grants_reset is not None:
        if not isinstance(grants_reset, dict):
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.grants_reset must be object or null"
            )
        _validate_optional_str(
            grants_reset.get("at"),
            field_name=f"plugins.{plugin_id}.permissions.grants_reset.at",
        )
        _validate_optional_str(
            grants_reset.get("reason"),
            field_name=f"plugins.{plugin_id}.permissions.grants_reset.reason",
        )

    _validate_optional_str(
        permissions.get("source_changed_at"),
        field_name=f"plugins.{plugin_id}.permissions.source_changed_at",
    )


def validate_host_state_document(raw: Any) -> dict[str, Any]:
    """Strictly validate a ``plugin_host_state.json`` v1 document.

    Raises ``UnsupportedHostStateSchemaError`` for ``schema_version > 1`` and
    ``InvalidHostStateSchemaError`` (subclass of ``ValueError``) for any
    malformed schema, wrong type, or absolute/escape path.
    """
    if not isinstance(raw, dict):
        raise InvalidHostStateSchemaError("Host state document must be a JSON object")

    version = raw.get("schema_version")
    if not is_strict_int(version):
        raise InvalidHostStateSchemaError("schema_version must be an integer")
    if version > HOST_STATE_SCHEMA_VERSION:
        raise UnsupportedHostStateSchemaError(version)
    if version != HOST_STATE_SCHEMA_VERSION:
        raise InvalidHostStateSchemaError(f"Invalid schema_version: {version}")

    if "install_source_aux_entries" in raw:
        raise InvalidHostStateSchemaError(
            "install_source_aux_entries is not supported in host state v1"
        )

    missing = REQUIRED_TOP_LEVEL_KEYS - set(raw.keys())
    if missing:
        raise InvalidHostStateSchemaError(f"Missing required top-level keys: {sorted(missing)}")

    state_rev = raw.get("state_rev")
    if not is_strict_int(state_rev) or state_rev < 0:
        raise InvalidHostStateSchemaError("state_rev must be a non-negative integer")

    if not isinstance(raw.get("exec_root_scope"), str):
        raise InvalidHostStateSchemaError("exec_root_scope must be a string")

    perm_switch = raw.get("permission_switch")
    if not isinstance(perm_switch, dict):
        raise InvalidHostStateSchemaError("permission_switch must be an object")
    if "checks_disabled" not in perm_switch or not isinstance(
        perm_switch.get("checks_disabled"), bool
    ):
        raise InvalidHostStateSchemaError("permission_switch.checks_disabled must be bool")
    _validate_optional_str(
        perm_switch.get("updated_at"), field_name="permission_switch.updated_at"
    )

    installs = raw.get("installs")
    if not isinstance(installs, dict):
        raise InvalidHostStateSchemaError("installs must be an object")
    for install_key, inst in installs.items():
        if not isinstance(install_key, str) or not install_key:
            raise InvalidHostStateSchemaError("installs keys must be non-empty strings")
        if not isinstance(inst, dict):
            raise InvalidHostStateSchemaError(f"installs.{install_key} must be object")
        if not isinstance(inst.get("plugin_id"), str):
            raise InvalidHostStateSchemaError(
                f"installs.{install_key}.plugin_id must be a string"
            )
        validate_install_record(
            inst,
            plugin_id=str(inst.get("plugin_id") or install_key),
            field_prefix=f"installs.{install_key}",
            allow_null=False,
        )
        expected_key = make_install_key(inst["root_id"], inst["rel_code_path"])
        if install_key != expected_key:
            raise InvalidHostStateSchemaError(
                f"installs.{install_key} key does not match {expected_key!r}"
            )

    plugins = raw.get("plugins")
    if not isinstance(plugins, dict):
        raise InvalidHostStateSchemaError("plugins must be an object")
    for plugin_id, record in plugins.items():
        if not isinstance(plugin_id, str) or not plugin_id:
            raise InvalidHostStateSchemaError("plugins keys must be non-empty strings")
        if not isinstance(record, dict):
            raise InvalidHostStateSchemaError(f"plugins.{plugin_id} must be an object")
        if "install" in record:
            raise InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.install is not supported in host state v1"
            )
        if "runtime" not in record:
            raise InvalidHostStateSchemaError(f"plugins.{plugin_id}.runtime is required")
        validate_runtime_record(record.get("runtime"), plugin_id=plugin_id)
        if "permissions" not in record:
            raise InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions is required")
        validate_permissions_record(record.get("permissions"), plugin_id=plugin_id)

    vendor_refs = raw.get("vendor_refs")
    if not isinstance(vendor_refs, dict):
        raise InvalidHostStateSchemaError("vendor_refs must be an object")
    for vendor_key, ref in vendor_refs.items():
        if not isinstance(vendor_key, str) or not vendor_key or not isinstance(ref, dict):
            raise InvalidHostStateSchemaError("vendor_refs contains an invalid entry")
        for req_str in ("lock_sha256", "python_tag", "created_at"):
            if not isinstance(ref.get(req_str), str):
                raise InvalidHostStateSchemaError(
                    f"vendor_refs.{vendor_key}.{req_str} must be str"
                )
        try:
            validate_relative_path(
                ref.get("rel_vendor_path"),
                field_name=f"vendor_refs.{vendor_key}.rel_vendor_path",
            )
        except ValueError as exc:
            raise InvalidHostStateSchemaError(str(exc)) from exc

    pending_gc = raw.get("pending_gc")
    if not isinstance(pending_gc, list):
        raise InvalidHostStateSchemaError("pending_gc must be a list")
    for idx, item in enumerate(pending_gc):
        if not isinstance(item, dict):
            raise InvalidHostStateSchemaError(f"pending_gc[{idx}] must be an object")
        if not isinstance(item.get("kind"), str) or not item["kind"]:
            raise InvalidHostStateSchemaError(f"pending_gc[{idx}].kind must be a non-empty str")
        if not isinstance(item.get("enqueued_at"), str):
            raise InvalidHostStateSchemaError(f"pending_gc[{idx}].enqueued_at must be str")
        try:
            validate_relative_path(
                item.get("rel_path"),
                field_name=f"pending_gc[{idx}].rel_path",
            )
        except ValueError as exc:
            raise InvalidHostStateSchemaError(str(exc)) from exc

    migrated_ids = raw.get("legacy_layout_migrated_ids")
    if not isinstance(migrated_ids, list) or any(
        not isinstance(item, str) or not item for item in migrated_ids
    ):
        raise InvalidHostStateSchemaError(
            "legacy_layout_migrated_ids must be a list of non-empty strings"
        )

    if "install_source_meta" in raw:
        install_source_meta = raw.get("install_source_meta")
        if not isinstance(install_source_meta, dict):
            raise InvalidHostStateSchemaError("install_source_meta must be an object")
        _validate_optional_str(
            install_source_meta.get("updated_at"),
            field_name="install_source_meta.updated_at",
        )
        _validate_optional_str(
            install_source_meta.get("created_at"),
            field_name="install_source_meta.created_at",
        )

    if "runtime_policy" in raw:
        validate_runtime_policy_section(raw.get("runtime_policy"))

    return raw


def validate_runtime_policy_section(runtime_policy: Any) -> None:
    """Strictly validate the optional ``runtime_policy`` section of ``plugin_host_state.json``."""
    import math as _math

    if not isinstance(runtime_policy, dict):
        raise InvalidHostStateSchemaError("runtime_policy must be an object")
    if "fault_events" in runtime_policy:
        raise InvalidHostStateSchemaError(
            "runtime_policy.fault_events must live in state/runtime_fault_events.json, not plugin_host_state.json"
        )
    if "schema_version" not in runtime_policy:
        raise InvalidHostStateSchemaError("runtime_policy.schema_version is required")
    rp_ver = runtime_policy.get("schema_version")
    if not is_strict_int(rp_ver):
        raise InvalidHostStateSchemaError("runtime_policy.schema_version must be an integer")
    if rp_ver > RUNTIME_POLICY_SCHEMA_VERSION:
        raise UnsupportedHostStateSchemaError(
            rp_ver,
            supported=RUNTIME_POLICY_SCHEMA_VERSION,
        )
    if rp_ver != RUNTIME_POLICY_SCHEMA_VERSION:
        raise InvalidHostStateSchemaError(f"Invalid runtime_policy.schema_version: {rp_ver}")
    for bool_key in ("shared_host_enabled", "marketplace_fault_reporting_enabled"):
        if bool_key in runtime_policy and not isinstance(runtime_policy.get(bool_key), bool):
            raise InvalidHostStateSchemaError(f"runtime_policy.{bool_key} must be bool")
    if "min_market_reputation_score" in runtime_policy:
        score = runtime_policy.get("min_market_reputation_score")
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or (isinstance(score, float) and not _math.isfinite(score))
            or not (0 <= score <= 100)
        ):
            raise InvalidHostStateSchemaError(
                "runtime_policy.min_market_reputation_score must be a finite number in [0, 100]"
            )
    for map_key in ("pools", "user_overrides", "watchdog_demotions", "market_reputations"):
        if map_key in runtime_policy:
            table = runtime_policy.get(map_key)
            if not isinstance(table, dict):
                raise InvalidHostStateSchemaError(f"runtime_policy.{map_key} must be an object")
            for k, v in table.items():
                if not isinstance(k, str) or not k or not isinstance(v, dict):
                    raise InvalidHostStateSchemaError(
                        f"runtime_policy.{map_key} contains an invalid entry"
                    )
    _validate_optional_str(
        runtime_policy.get("updated_at"),
        field_name="runtime_policy.updated_at",
    )


def forget_runtime_policy_plugin_in_draft(draft: dict[str, Any], plugin_id: str) -> bool:
    """Remove per-plugin scheduling overrides, demotions, and market reputations from a host-state draft."""
    pid = str(plugin_id or "").strip()
    if not pid:
        return False
    runtime_policy = draft.get("runtime_policy")
    if not isinstance(runtime_policy, dict):
        return False
    changed = False
    for section in ("user_overrides", "watchdog_demotions", "market_reputations"):
        table = runtime_policy.get(section)
        if isinstance(table, dict) and pid in table:
            table.pop(pid, None)
            changed = True
    return changed


def load_host_state_readonly(path: Path | str) -> HostStateReadResult:
    """Read and validate ``plugin_host_state.json`` without modifying disk or locking."""
    target = Path(path)
    if is_symlink_or_reparse_point(target):
        return HostStateReadResult(status="corrupt_or_unsupported", reason="symlink_or_reparse_point")
    if not target.exists():
        return HostStateReadResult(status="missing")
    if not target.is_file():
        return HostStateReadResult(status="corrupt_or_unsupported", reason="not_a_file")
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        doc = validate_host_state_document(raw)
    except FileNotFoundError:
        return HostStateReadResult(status="missing")
    except (OSError, ValueError, UnicodeError) as exc:
        return HostStateReadResult(
            status="corrupt_or_unsupported",
            reason=str(exc) or type(exc).__name__,
        )
    return HostStateReadResult(status="valid", document=doc)


def safe_resolve_user_plugin_dir(exec_root: Path, rel_code_path: str) -> Path | None:
    """Resolve a validated relative user plugin path strictly inside ``exec_root``.

    Accepts ``.g/<8hex>/<dir>`` and legacy flat ``<dir>``; rejects ``.v/``,
    dot/underscore segments, absolute/drive paths, ``..`` traversal, and any
    symlink or Windows reparse point along the path.
    """
    if (
        not isinstance(rel_code_path, str)
        or not rel_code_path
        or rel_code_path.strip() != rel_code_path
    ):
        return None
    if "\x00" in rel_code_path or rel_code_path.startswith(("/", "\\")):
        return None
    win_path = PureWindowsPath(rel_code_path)
    if (
        win_path.drive
        or win_path.root
        or win_path.is_absolute()
        or PurePosixPath(rel_code_path).is_absolute()
    ):
        return None

    parts = _PATH_SPLIT_RE.split(rel_code_path)
    if not parts or any(seg in ("", ".", "..") for seg in parts):
        return None

    if len(parts) == 3 and parts[0] == ".g":
        if _GEN_DIR_RE.fullmatch(parts[1]) is None or parts[2].startswith((".", "_")):
            return None
    elif len(parts) == 1:
        if parts[0].startswith((".", "_")):
            return None
    else:
        return None

    if is_symlink_or_reparse_point(exec_root):
        return None
    try:
        exec_resolved = exec_root.resolve(strict=False)
    except OSError:
        return None
    if is_symlink_or_reparse_point(exec_resolved):
        return None

    cursor = exec_root
    for part in parts:
        cursor = cursor / part
        if is_symlink_or_reparse_point(cursor):
            return None
    try:
        resolved = cursor.resolve(strict=False)
        resolved.relative_to(exec_resolved)
    except (OSError, ValueError):
        return None
    if resolved == exec_resolved:
        return None
    return cursor


def find_active_user_plugin_dirs(
    user_root: Path | str,
    plugin_id: str,
    *,
    honor_env_overrides: bool | None = None,
) -> list[Path]:
    """Return ordered active user plugin candidate directories (fail-closed on corrupt state).

    When ``plugin_host_state.json`` is ``corrupt_or_unsupported``, returns ``[]``
    instead of falling back to the legacy flat directory. Flat fallback is only
    returned when ``plugin_host_state.json`` is ``missing`` or ``valid`` (and
    not marked ``pending_gc``).
    """
    if not user_root or not plugin_id:
        return []
    loc = resolve_host_state_location_for_root(
        user_root, honor_env_overrides=honor_env_overrides
    )
    read_result = load_host_state_readonly(loc.host_state_path)
    if read_result.status == "corrupt_or_unsupported":
        return []

    pending_gc_keys: set[str] = set()
    matched_installs: list[tuple[tuple[str, int, str], Path]] = []

    if read_result.status == "valid" and read_result.document is not None:
        doc = read_result.document
        for item in doc["pending_gc"]:
            pending_gc_keys.add(normalize_rel_key(item["rel_path"]))
        for install_key, inst in doc["installs"].items():
            if bool(inst.get("removed", False)) or inst.get("root_id") != "user":
                continue
            rel_raw = inst["rel_code_path"]
            raw_pid = inst.get("plugin_id")
            stem = PurePosixPath(rel_raw.replace("\\", "/")).name
            effective_pid = (
                raw_pid.strip() if isinstance(raw_pid, str) and raw_pid.strip() else stem
            )
            if effective_pid != plugin_id:
                continue
            if normalize_rel_key(rel_raw) in pending_gc_keys:
                continue
            candidate_dir = safe_resolve_user_plugin_dir(loc.exec_root, rel_raw)
            if candidate_dir is None:
                continue
            is_gen = len(_PATH_SPLIT_RE.split(rel_raw)) == 3
            matched_installs.append(
                (
                    (str(inst.get("updated_at") or ""), 1 if is_gen else 0, str(install_key)),
                    candidate_dir,
                )
            )

    matched_installs.sort(key=lambda item: item[0], reverse=True)
    candidates = [item[1] for item in matched_installs]
    if normalize_rel_key(plugin_id) not in pending_gc_keys:
        legacy_dir = safe_resolve_user_plugin_dir(loc.exec_root, plugin_id)
        if legacy_dir is not None and legacy_dir not in candidates:
            candidates.append(legacy_dir)
    return candidates
