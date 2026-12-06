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

"""Unified local control-plane store (``plugin_host_state.json``).

Consolidates machine-local plugin host state into a single atomic JSON file
with ``schema_version = 1``:

* Permission master switch (``permission_switch``)
* Top-level install provenance records (``installs``, keyed by ``<root_id>:<rel_code_path>``)
* Per-plugin runtime overrides/autostart gate, and permission grants (``plugins``)
* Shared vendor environment references (``vendor_refs``)
* Deferred garbage collection queue (``pending_gc``)
* Legacy layout migration ledger IDs (``legacy_layout_migrated_ids``)

Key architectural invariants:

1. **Zero absolute paths inside the document**: ``rel_code_path``,
   ``rel_vendor_path``, and ``pending_gc[].rel_path`` must be relative paths
   with no drive/UNC prefix and no ``..`` traversal segments.
2. **O(1) zero-I/O hot reads**: Once loaded, reads serve from the in-memory
   snapshot without touching the disk. ``refresh_if_changed()`` uses the
   file signature ``(st_mtime_ns, st_size, st_ino)`` to reload only when the
   file on disk actually changed.
3. **Atomic mutations with write fence**: ``mutate(fn)`` acquires an
   ``RLock``, refreshes from disk, checks ``assert_cloudsave_writable`` via
   ``ConfigManager`` when available, clones state, runs ``fn(draft)``,
   validates the draft (including relative paths), bumps ``state_rev``,
   atomically writes via exclusive temp file + ``fsync`` + ``os.replace`` +
   parent-dir ``fsync``, and rolls back in-memory state on any error.
4. **Uniform fail-closed ``corrupt_locked``**: If ``plugin_host_state.json``
   (or a security/runtime legacy file during initial import) is unreadable,
   corrupt JSON, invalid schema, or has ``schema_version > 1``, the store
   enters ``corrupt_locked`` mode:
   - refuses all ``mutate()`` overwrites;
   - forces ``checks_disabled = False``;
   - forces ``autostart_approved = False`` for every plugin;
   - raises a structured ``ServerDomainError`` (with
     ``details={"file": "plugin_host_state.json", ...}``) on permission
     lookups and mutations.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import unicodedata
from contextlib import suppress
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Mapping, TypeVar

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from utils.file_utils import (
    _create_exclusive_temp_file,
    _sync_replaced_file,
    atomic_write_json,
    publish_without_replacing,
    read_json_tolerating_replace,
)

logger = get_logger("server.infrastructure.host_state_store")

HOST_STATE_FILENAME = "plugin_host_state.json"
HOST_STATE_SCHEMA_VERSION = 1
DEFAULT_EXEC_ROOT_SCOPE = "default"

ENV_HOST_STATE_PATH = "NEKO_PLUGIN_HOST_STATE_PATH"
ENV_INSTALL_LOCK_PATH = "NEKO_PLUGIN_INSTALL_LOCK_PATH"
ENV_PLUGIN_CONFIG_ROOT = "PLUGIN_CONFIG_ROOT"

# Stable error codes for control-plane failures.
HOST_STATE_READ_FAILED = "PLUGIN_HOST_STATE_READ_FAILED"
HOST_STATE_CORRUPT = "PLUGIN_HOST_STATE_CORRUPT"
HOST_STATE_UNSUPPORTED_VERSION = "PLUGIN_HOST_STATE_UNSUPPORTED_VERSION"
HOST_STATE_WRITE_FAILED = "PLUGIN_HOST_STATE_WRITE_FAILED"
HOST_STATE_READ_ERROR_CODES = frozenset(
    {HOST_STATE_READ_FAILED, HOST_STATE_CORRUPT, HOST_STATE_UNSUPPORTED_VERSION}
)

_LEGAL_ROOT_IDS = frozenset({"builtin", "user"})
_LEGAL_CHANNELS = frozenset({"builtin", "manual", "imported", "market"})
_LEGAL_REASONS = frozenset({"user_requested", "auto_dependency"})
_LEGAL_GRANT_STATES = frozenset({"granted", "denied", "undecided"})
LEGAL_AUTOSTART_GATES = frozenset({"none", "pending", "approved"})
_PATH_SPLIT_RE = re.compile(r"[/\\]")

_REQUIRED_TOP_LEVEL_KEYS = frozenset(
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

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Internal validation exceptions
# ---------------------------------------------------------------------------


class _UnsupportedSchemaVersionError(ValueError):
    def __init__(self, found: int, *, supported: int = HOST_STATE_SCHEMA_VERSION) -> None:
        super().__init__(f"Unsupported host state schema_version: {found}")
        self.found = found
        self.supported = supported


class _InvalidHostStateSchemaError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Path identity & canonical scope resolution (also used by resolve_lock_path)
# ---------------------------------------------------------------------------


def _filesystem_is_case_insensitive(path: Path) -> bool:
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


def _normalise_unicode_path_identity(path: Path) -> str:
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


def _comparable_path_identity(path: Path) -> str:
    resolved = path.expanduser().resolve(strict=False)
    comparable = _normalise_unicode_path_identity(resolved)
    if _filesystem_is_case_insensitive(resolved):
        comparable = comparable.casefold()
    return comparable


def compute_exec_root_scope(config_root: str | Path) -> str:
    """Return the stable 16-hex scope hash for an execution root.

    Single canonical implementation also used by ``resolve_lock_path`` so
    ``plugin_host_state.<scope>.json`` aligns byte-for-byte with scoped
    ``plugins.<scope>.lock.json``.
    """
    comparable = _comparable_path_identity(Path(config_root))
    return hashlib.sha256(comparable.encode("utf-8")).hexdigest()[:16]


def resolve_host_state_location(*, state_root: Path | None = None) -> tuple[Path, str]:
    """Resolve ``(host_state_path, exec_root_scope)``.

    Resolution priority:

    1. ``NEKO_PLUGIN_HOST_STATE_PATH`` (explicit override).
    2. ``NEKO_PLUGIN_INSTALL_LOCK_PATH`` (compatibility sibling override):
       when set without ``NEKO_PLUGIN_HOST_STATE_PATH``, places the host state
       beside the overridden lock file (``plugin_host_state.json`` for
       ``plugins.lock.json``, or ``plugin_host_state.<16hex>.json`` keyed by
       the custom lock path to prevent collisions in shared temp directories).
    3. ``<state_root.parent>/plugin_host_state.<16hex_scope>.json`` when an
       explicit ``PLUGIN_CONFIG_ROOT`` differs from the default user plugin
       execution root (``<state_root.parent>/.neko-plugin-installations/plugins``).
    4. ``<state_root.parent>/plugin_host_state.json`` (default).
    """
    execution_root = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()

    def _effective_scope(default_exec_root: Path | None = None) -> str:
        if not execution_root:
            return DEFAULT_EXEC_ROOT_SCOPE
        if default_exec_root is not None:
            if _comparable_path_identity(Path(execution_root)) == _comparable_path_identity(
                default_exec_root
            ):
                return DEFAULT_EXEC_ROOT_SCOPE
        return compute_exec_root_scope(execution_root)

    host_state_env = os.environ.get(ENV_HOST_STATE_PATH, "").strip()
    if host_state_env:
        resolved = Path(host_state_env).expanduser().resolve()
        return resolved, _effective_scope()

    install_lock_env = os.environ.get(ENV_INSTALL_LOCK_PATH, "").strip()
    if install_lock_env:
        lock_path = Path(install_lock_env).expanduser().resolve()
        if lock_path.name == "plugins.lock.json":
            sibling = lock_path.with_name(HOST_STATE_FILENAME)
        else:
            lock_scope = compute_exec_root_scope(lock_path)
            sibling = lock_path.with_name(f"plugin_host_state.{lock_scope}.json")
        return sibling, _effective_scope()

    if state_root is None:
        from plugin.settings import get_plugin_state_root

        resolved_state_root = get_plugin_state_root()
    else:
        resolved_state_root = Path(state_root).expanduser().resolve()

    data_root = resolved_state_root.parent.resolve()
    default_exec_root = (data_root / ".neko-plugin-installations" / "plugins").resolve(strict=False)
    scope = _effective_scope(default_exec_root)
    if scope == DEFAULT_EXEC_ROOT_SCOPE:
        return (data_root / HOST_STATE_FILENAME).resolve(), scope
    return (data_root / f"plugin_host_state.{scope}.json").resolve(), scope


def resolve_host_state_path(*, state_root: Path | None = None) -> Path:
    """Resolve the absolute filesystem path of ``plugin_host_state.json``."""
    path, _scope = resolve_host_state_location(state_root=state_root)
    return path


# ---------------------------------------------------------------------------
# Relative path & schema validation
# ---------------------------------------------------------------------------


def validate_relative_path(value: Any, *, field_name: str = "rel_path") -> str:
    """Validate that ``value`` is a safe relative path with zero absolute/escape forms.

    Rejects:
    - non-strings, empty strings, leading/trailing whitespace, NUL bytes;
    - POSIX absolute paths (``/foo``);
    - Windows absolute, drive-relative, and UNC paths (``C:\\foo``, ``C:/foo``,
      ``C:foo``, ``\\\\server\\share\\x``, ``\\foo``);
    - any ``..``, ``.``, or empty path segment (``a/../b``, ``./a``, ``a//b``).
    """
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


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_optional_str(value: Any, *, field_name: str) -> None:
    if value is not None and not isinstance(value, str):
        raise _InvalidHostStateSchemaError(f"{field_name} must be str or null")


def make_install_key(root_id: str, rel_code_path: str) -> str:
    """Return canonical ``<root_id>:<normalized_rel_code_path>`` key for ``doc["installs"]``."""
    normalized_rel = str(rel_code_path or "").replace("\\", "/").strip("/")
    return f"{root_id}:{normalized_rel}"


def _normalize_rel_code_path_for_compare(rel_code_path: Any) -> str:
    return HostStateStore.normalize_rel_key(rel_code_path)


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

    target = _normalize_rel_code_path_for_compare(normalized_rel)
    if not target:
        return None
    matches = [
        (key, inst)
        for key, inst in iter_installs_in_doc(
            doc, root_id=root_id, include_removed=include_removed
        )
        if _normalize_rel_code_path_for_compare(inst.get("rel_code_path")) == target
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


def _validate_install_record(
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
        raise _InvalidHostStateSchemaError(f"{prefix} must be object")
    if not isinstance(install, dict):
        raise _InvalidHostStateSchemaError(
            f"{prefix} must be object or null" if allow_null else f"{prefix} must be object"
        )

    root_id = install.get("root_id")
    if not isinstance(root_id, str) or root_id not in _LEGAL_ROOT_IDS:
        raise _InvalidHostStateSchemaError(f"{prefix}.root_id is invalid")

    try:
        validate_relative_path(
            install.get("rel_code_path"),
            field_name=f"{prefix}.rel_code_path",
        )
    except ValueError as exc:
        raise _InvalidHostStateSchemaError(str(exc)) from exc

    channel = install.get("channel")
    if not isinstance(channel, str) or channel not in _LEGAL_CHANNELS:
        raise _InvalidHostStateSchemaError(f"{prefix}.channel is invalid")

    reason = install.get("reason")
    if reason is not None and (not isinstance(reason, str) or reason not in _LEGAL_REASONS):
        raise _InvalidHostStateSchemaError(f"{prefix}.reason is invalid")

    source_detail = install.get("source_detail")
    if source_detail is not None and not isinstance(source_detail, dict):
        raise _InvalidHostStateSchemaError(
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
        raise _InvalidHostStateSchemaError(f"{prefix}.removed must be bool")
    if "profile_dir" in install:
        raise _InvalidHostStateSchemaError(
            f"{prefix} must not contain absolute path field profile_dir"
        )


def _validate_runtime_record(runtime: Any, *, plugin_id: str) -> None:
    if not isinstance(runtime, dict):
        raise _InvalidHostStateSchemaError(f"plugins.{plugin_id}.runtime must be an object")
    for legacy_key in ("autostart_approved", "autostart_pending"):
        if legacy_key in runtime:
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.runtime.{legacy_key} is not supported in host state v1"
            )
    for opt_bool in ("enabled", "auto_start"):
        val = runtime.get(opt_bool)
        if val is not None and not isinstance(val, bool):
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.runtime.{opt_bool} must be bool or null"
            )
    gate = runtime.get("autostart_gate")
    if not isinstance(gate, str) or gate not in LEGAL_AUTOSTART_GATES:
        raise _InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.runtime.autostart_gate must be one of {sorted(LEGAL_AUTOSTART_GATES)}"
        )


def _validate_permissions_record(permissions: Any, *, plugin_id: str) -> None:
    if not isinstance(permissions, dict):
        raise _InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions must be an object")
    for legacy_key in ("grants", "grants_reset_at", "grants_reset_reason"):
        if legacy_key in permissions:
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.{legacy_key} is not supported in host state v1"
            )

    source = permissions.get("source")
    if source is not None:
        if not isinstance(source, dict) or not isinstance(source.get("channel"), str):
            raise _InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions.source is invalid")
        fp = source.get("fingerprint")
        if fp is not None and not isinstance(fp, str):
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.source.fingerprint must be str or null"
            )

    grants = permissions.get("permissions")
    if not isinstance(grants, dict):
        raise _InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.permissions.permissions must be an object"
        )
    for perm_id, entry in grants.items():
        if not isinstance(perm_id, str) or not perm_id or not isinstance(entry, dict):
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.permissions contains invalid entry"
            )
        state = entry.get("state")
        if not isinstance(state, str) or state not in _LEGAL_GRANT_STATES:
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.permissions.{perm_id}.state is invalid"
            )

    for bool_field in ("legacy_denied", "legacy_denial_superseded"):
        if bool_field not in permissions or not isinstance(permissions.get(bool_field), bool):
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.permissions.{bool_field} must be bool"
            )

    if "grants_reset" not in permissions:
        raise _InvalidHostStateSchemaError(
            f"plugins.{plugin_id}.permissions.grants_reset is required"
        )
    grants_reset = permissions.get("grants_reset")
    if grants_reset is not None:
        if not isinstance(grants_reset, dict):
            raise _InvalidHostStateSchemaError(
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

    Raises ``_UnsupportedSchemaVersionError`` for ``schema_version > 1`` and
    ``_InvalidHostStateSchemaError`` (subclass of ``ValueError``) for any
    malformed schema, wrong type, or absolute/escape path.
    """
    if not isinstance(raw, dict):
        raise _InvalidHostStateSchemaError("Host state document must be a JSON object")

    version = raw.get("schema_version")
    if not _is_strict_int(version):
        raise _InvalidHostStateSchemaError("schema_version must be an integer")
    if version > HOST_STATE_SCHEMA_VERSION:
        raise _UnsupportedSchemaVersionError(version)
    if version != HOST_STATE_SCHEMA_VERSION:
        raise _InvalidHostStateSchemaError(f"Invalid schema_version: {version}")

    if "install_source_aux_entries" in raw:
        raise _InvalidHostStateSchemaError(
            "install_source_aux_entries is not supported in host state v1"
        )

    missing = _REQUIRED_TOP_LEVEL_KEYS - set(raw.keys())
    if missing:
        raise _InvalidHostStateSchemaError(f"Missing required top-level keys: {sorted(missing)}")

    state_rev = raw.get("state_rev")
    if not _is_strict_int(state_rev) or state_rev < 0:
        raise _InvalidHostStateSchemaError("state_rev must be a non-negative integer")

    if not isinstance(raw.get("exec_root_scope"), str):
        raise _InvalidHostStateSchemaError("exec_root_scope must be a string")

    perm_switch = raw.get("permission_switch")
    if not isinstance(perm_switch, dict):
        raise _InvalidHostStateSchemaError("permission_switch must be an object")
    if "checks_disabled" not in perm_switch or not isinstance(perm_switch.get("checks_disabled"), bool):
        raise _InvalidHostStateSchemaError("permission_switch.checks_disabled must be bool")
    _validate_optional_str(perm_switch.get("updated_at"), field_name="permission_switch.updated_at")

    installs = raw.get("installs")
    if not isinstance(installs, dict):
        raise _InvalidHostStateSchemaError("installs must be an object")
    for install_key, inst in installs.items():
        if not isinstance(install_key, str) or not install_key:
            raise _InvalidHostStateSchemaError("installs keys must be non-empty strings")
        if not isinstance(inst, dict):
            raise _InvalidHostStateSchemaError(f"installs.{install_key} must be object")
        if not isinstance(inst.get("plugin_id"), str):
            raise _InvalidHostStateSchemaError(
                f"installs.{install_key}.plugin_id must be a string"
            )
        _validate_install_record(
            inst,
            plugin_id=str(inst.get("plugin_id") or install_key),
            field_prefix=f"installs.{install_key}",
            allow_null=False,
        )
        expected_key = make_install_key(inst["root_id"], inst["rel_code_path"])
        if install_key != expected_key:
            raise _InvalidHostStateSchemaError(
                f"installs.{install_key} key does not match {expected_key!r}"
            )

    plugins = raw.get("plugins")
    if not isinstance(plugins, dict):
        raise _InvalidHostStateSchemaError("plugins must be an object")
    for plugin_id, record in plugins.items():
        if not isinstance(plugin_id, str) or not plugin_id:
            raise _InvalidHostStateSchemaError("plugins keys must be non-empty strings")
        if not isinstance(record, dict):
            raise _InvalidHostStateSchemaError(f"plugins.{plugin_id} must be an object")
        if "install" in record:
            raise _InvalidHostStateSchemaError(
                f"plugins.{plugin_id}.install is not supported in host state v1"
            )
        if "runtime" not in record:
            raise _InvalidHostStateSchemaError(f"plugins.{plugin_id}.runtime is required")
        _validate_runtime_record(record.get("runtime"), plugin_id=plugin_id)
        if "permissions" not in record:
            raise _InvalidHostStateSchemaError(f"plugins.{plugin_id}.permissions is required")
        _validate_permissions_record(record.get("permissions"), plugin_id=plugin_id)

    vendor_refs = raw.get("vendor_refs")
    if not isinstance(vendor_refs, dict):
        raise _InvalidHostStateSchemaError("vendor_refs must be an object")
    for vendor_key, ref in vendor_refs.items():
        if not isinstance(vendor_key, str) or not vendor_key or not isinstance(ref, dict):
            raise _InvalidHostStateSchemaError("vendor_refs contains an invalid entry")
        for req_str in ("lock_sha256", "python_tag", "created_at"):
            if not isinstance(ref.get(req_str), str):
                raise _InvalidHostStateSchemaError(f"vendor_refs.{vendor_key}.{req_str} must be str")
        try:
            validate_relative_path(
                ref.get("rel_vendor_path"),
                field_name=f"vendor_refs.{vendor_key}.rel_vendor_path",
            )
        except ValueError as exc:
            raise _InvalidHostStateSchemaError(str(exc)) from exc

    pending_gc = raw.get("pending_gc")
    if not isinstance(pending_gc, list):
        raise _InvalidHostStateSchemaError("pending_gc must be a list")
    for idx, item in enumerate(pending_gc):
        if not isinstance(item, dict):
            raise _InvalidHostStateSchemaError(f"pending_gc[{idx}] must be an object")
        if not isinstance(item.get("kind"), str) or not item["kind"]:
            raise _InvalidHostStateSchemaError(f"pending_gc[{idx}].kind must be a non-empty str")
        if not isinstance(item.get("enqueued_at"), str):
            raise _InvalidHostStateSchemaError(f"pending_gc[{idx}].enqueued_at must be str")
        try:
            validate_relative_path(
                item.get("rel_path"),
                field_name=f"pending_gc[{idx}].rel_path",
            )
        except ValueError as exc:
            raise _InvalidHostStateSchemaError(str(exc)) from exc

    migrated_ids = raw.get("legacy_layout_migrated_ids")
    if not isinstance(migrated_ids, list) or any(
        not isinstance(item, str) or not item for item in migrated_ids
    ):
        raise _InvalidHostStateSchemaError(
            "legacy_layout_migrated_ids must be a list of non-empty strings"
        )

    if "install_source_meta" in raw:
        install_source_meta = raw.get("install_source_meta")
        if not isinstance(install_source_meta, dict):
            raise _InvalidHostStateSchemaError("install_source_meta must be an object")
        _validate_optional_str(
            install_source_meta.get("updated_at"),
            field_name="install_source_meta.updated_at",
        )
        _validate_optional_str(
            install_source_meta.get("created_at"),
            field_name="install_source_meta.created_at",
        )

    return raw


# ---------------------------------------------------------------------------
# Structured error builders
# ---------------------------------------------------------------------------


def build_host_state_error(
    code: str,
    message: str,
    status_code: int,
    *,
    retryable: bool,
    extra_details: dict[str, Any] | None = None,
) -> ServerDomainError:
    details: dict[str, Any] = {
        "file": HOST_STATE_FILENAME,
        "corrupt_locked": True,
        "retryable": retryable,
    }
    if extra_details:
        details.update(extra_details)
    # Keep "file" pinned to plugin_host_state.json for uniform caller handling.
    details["file"] = HOST_STATE_FILENAME
    return ServerDomainError(code=code, message=message, status_code=status_code, details=details)


def _error_from_load_exception(exc: Exception) -> ServerDomainError:
    if isinstance(exc, _UnsupportedSchemaVersionError):
        return build_host_state_error(
            HOST_STATE_UNSUPPORTED_VERSION,
            "Plugin host state was saved by a newer version of N.E.K.O and cannot be read by this version",
            500,
            retryable=False,
            extra_details={
                "schema_version": exc.found,
                "supported_schema_version": exc.supported,
            },
        )
    if isinstance(exc, OSError):
        return build_host_state_error(
            HOST_STATE_READ_FAILED,
            "Plugin host state could not be read",
            503,
            retryable=True,
            extra_details={"reason": type(exc).__name__},
        )
    return build_host_state_error(
        HOST_STATE_CORRUPT,
        "Plugin host state is damaged and cannot be read",
        500,
        retryable=False,
        extra_details={"reason": str(exc) or type(exc).__name__},
    )


def _stat_signature(path: Path) -> tuple[int, int, int]:
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _atomic_create_json_if_missing(path: Path, data: dict[str, Any]) -> bool:
    """Atomically write ``data`` to ``path`` ONLY if ``path`` does not already exist.

    Uses exclusive temp file creation + ``flush`` + ``os.fsync`` +
    ``publish_without_replacing`` + parent directory ``fsync``. Returns
    ``True`` if this call created ``path``, or ``False`` if another writer
    created ``path`` first.
    """
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = _create_exclusive_temp_file(path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        try:
            publish_without_replacing(temp_path, path)
        except FileExistsError:
            with suppress(OSError):
                os.remove(temp_path)
            return False
    except BaseException:
        with suppress(OSError):
            os.remove(temp_path)
        raise
    _sync_replaced_file(path, strict=False)
    return True


# ---------------------------------------------------------------------------
# HostStateStore
# ---------------------------------------------------------------------------


class HostStateStore:
    """Atomic, cached, fail-closed store for ``plugin_host_state.json``."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        state_root: Path | None = None,
        config_manager: Any = None,
        exec_root_scope: str | None = None,
    ) -> None:
        self._path_override = Path(path).expanduser().resolve() if path is not None else None
        self._state_root_override = (
            Path(state_root).expanduser().resolve() if state_root is not None else None
        )
        self._config_manager_override = config_manager
        self._exec_root_scope_override = exec_root_scope

        self._lock = threading.RLock()
        self._import_lock = threading.RLock()
        self._loaded_path: Path | None = None
        self._loaded_scope: str | None = None
        self._file_sig: tuple[int, int, int] | None = None
        self._sig_invalidated: bool = False
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_epoch: int = 0
        self._corrupt_locked: bool = False
        self._corrupt_from_legacy_import: bool = False
        self._corrupt_error: ServerDomainError | None = None
        self._importing_legacy: bool = False
        self._untracked_generation_reclaim_pending: bool = False

    @staticmethod
    def normalize_rel_key(rel_code_path: Any) -> str:
        """Normalize a relative install path for cross-platform key comparison."""
        normalized = unicodedata.normalize(
            "NFC", str(rel_code_path or "").replace("\\", "/").strip("/")
        )
        if os.name == "nt":
            normalized = normalized.casefold()
        return normalized

    # ------------------------------------------------------------------
    # Location & write fence helpers
    # ------------------------------------------------------------------

    def _resolve_location(self) -> tuple[Path, str]:
        if self._path_override is not None:
            scope = self._exec_root_scope_override
            if scope is None:
                exec_root = os.environ.get(ENV_PLUGIN_CONFIG_ROOT, "").strip()
                if not exec_root:
                    scope = DEFAULT_EXEC_ROOT_SCOPE
                else:
                    default_exec_root = (
                        self._path_override.parent / ".neko-plugin-installations" / "plugins"
                    ).resolve(strict=False)
                    if _comparable_path_identity(Path(exec_root)) == _comparable_path_identity(
                        default_exec_root
                    ):
                        scope = DEFAULT_EXEC_ROOT_SCOPE
                    else:
                        scope = compute_exec_root_scope(exec_root)
            return self._path_override, scope
        path, scope = resolve_host_state_location(state_root=self._state_root_override)
        if self._exec_root_scope_override is not None:
            scope = self._exec_root_scope_override
        return path, scope

    @property
    def path(self) -> Path:
        resolved, _scope = self._resolve_location()
        return resolved

    @property
    def exec_root_scope(self) -> str:
        _resolved, scope = self._resolve_location()
        return scope

    @property
    def corrupt_locked(self) -> bool:
        with self._lock:
            return self._corrupt_locked

    @property
    def corrupt_error(self) -> ServerDomainError | None:
        with self._lock:
            return self._corrupt_error

    @property
    def state_rev(self) -> int:
        with self._lock:
            self._ensure_loaded_locked()
            if self._corrupt_locked or self._snapshot is None:
                return 0
            return int(self._snapshot["state_rev"])

    @property
    def snapshot_epoch(self) -> int:
        """Monotonic in-memory epoch incremented whenever the cached snapshot changes."""
        with self._lock:
            return self._snapshot_epoch

    def mark_untracked_generation_reclaim_pending(self) -> None:
        """Mark that startup should reclaim untracked ``.g`` generations."""
        with self._lock:
            self._untracked_generation_reclaim_pending = True

    def consume_untracked_generation_reclaim_pending(self) -> bool:
        """Return and clear the pending untracked-generation reclaim flag."""
        with self._lock:
            pending = self._untracked_generation_reclaim_pending
            self._untracked_generation_reclaim_pending = False
            return pending

    def loaded_cache_state(self) -> tuple[Path | None, int | None, bool]:
        """Return ``(loaded_path, cached_state_rev, corrupt_locked)`` without disk I/O."""
        with self._lock:
            rev = (
                int(self._snapshot["state_rev"])
                if not self._corrupt_locked and self._snapshot is not None
                else None
            )
            return self._loaded_path, rev, self._corrupt_locked

    def _resolve_config_manager(self) -> Any:
        if self._config_manager_override is not None:
            return self._config_manager_override
        try:
            from utils.config_manager import get_config_manager
        except Exception:
            return None
        try:
            return get_config_manager(migrate=False)
        except TypeError:
            return get_config_manager()
        except Exception:
            return None

    def _assert_writable(self, target_name: str = HOST_STATE_FILENAME) -> None:
        """Run ``assert_cloudsave_writable`` via ``ConfigManager`` when available.

        Honors both ``ConfigManager.assert_json_config_writable`` and test
        monkeypatches on ``utils.cloudsave_runtime.assert_cloudsave_writable``
        or ``utils.config_manager.get_config_manager``.
        """
        manager = self._resolve_config_manager()
        if manager is None:
            return
        assert_method = getattr(manager, "assert_json_config_writable", None)
        if callable(assert_method):
            assert_method(target_name)
            return
        if callable(getattr(manager, "load_root_state", None)):
            from utils.cloudsave_runtime import assert_cloudsave_writable

            assert_cloudsave_writable(manager, operation="save", target=target_name)

    # ------------------------------------------------------------------
    # Loading & cache invalidation
    # ------------------------------------------------------------------

    def enter_corrupt_locked(
        self,
        error: ServerDomainError,
        *,
        from_legacy_import: bool = False,
        file_sig: tuple[int, int, int] | None = None,
    ) -> None:
        """Place the store into uniform fail-closed ``corrupt_locked`` mode."""
        with self._lock:
            path, scope = self._resolve_location()
            self._loaded_path = path
            self._loaded_scope = scope
            self._file_sig = file_sig
            self._sig_invalidated = False
            self._snapshot = None
            self._snapshot_epoch += 1
            self._corrupt_locked = True
            self._corrupt_from_legacy_import = from_legacy_import
            self._corrupt_error = error

    def reset_cache(self) -> None:
        """Clear in-memory snapshot and ``corrupt_locked`` state (for tests / reload)."""
        with self._lock:
            self._loaded_path = None
            self._loaded_scope = None
            self._file_sig = None
            self._sig_invalidated = False
            self._snapshot = None
            self._snapshot_epoch += 1
            self._corrupt_locked = False
            self._corrupt_from_legacy_import = False
            self._corrupt_error = None
            self._untracked_generation_reclaim_pending = False

    def _ensure_loaded_locked(self) -> None:
        if self._path_override is None and self._loaded_path is not None:
            path, _scope = self._resolve_location()
            if path != self._loaded_path:
                self.refresh_if_changed()
                return
        if self._snapshot is not None or self._corrupt_locked:
            return
        self.refresh_if_changed()

    def refresh_if_changed(self, *, force: bool = False) -> bool:
        """Refresh the in-memory snapshot from disk when ``(mtime_ns, st_size, st_ino)`` changed.

        Returns ``True`` if the in-memory state was loaded or updated, ``False``
        if the cached signature matched and disk parsing was skipped.
        """
        with self._lock:
            path, scope = self._resolve_location()
            path_changed = self._loaded_path is not None and self._loaded_path != path

            if path_changed:
                self._file_sig = None
                self._sig_invalidated = False
                self._snapshot = None
                self._snapshot_epoch += 1
                self._corrupt_locked = False
                self._corrupt_from_legacy_import = False
                self._corrupt_error = None

            try:
                sig = _stat_signature(path)
            except FileNotFoundError:
                if self._corrupt_locked and not force:
                    # Stay fail-closed once locked until a valid host state
                    # file appears or an explicit reset/force reload occurs.
                    return False
                if (
                    self._loaded_path == path
                    and self._file_sig is None
                    and not self._sig_invalidated
                    and self._snapshot is not None
                    and not force
                ):
                    return False
                self._loaded_path = path
                self._loaded_scope = scope
                self._file_sig = None
                self._sig_invalidated = False
                self._snapshot = make_empty_host_state(exec_root_scope=scope)
                self._snapshot_epoch += 1
                self._corrupt_locked = False
                self._corrupt_from_legacy_import = False
                self._corrupt_error = None
                return True
            except OSError as exc:
                logger.error("host_state_store: failed to stat {}: {}", path, type(exc).__name__)
                self.enter_corrupt_locked(_error_from_load_exception(exc))
                return True

            if (
                not force
                and self._loaded_path == path
                and self._file_sig == sig
                and (self._snapshot is not None or self._corrupt_locked)
            ):
                return False

            try:
                raw = read_json_tolerating_replace(path)
                validated = validate_host_state_document(raw)
            except (OSError, ValueError, UnicodeError) as exc:
                logger.error(
                    "host_state_store: entering corrupt_locked for {}: {}",
                    path.name,
                    type(exc).__name__,
                )
                error = _error_from_load_exception(exc)
                retryable = bool(error.details.get("retryable", False))
                self.enter_corrupt_locked(
                    error,
                    from_legacy_import=False,
                    file_sig=None if retryable else sig,
                )
                return True

            self._loaded_path = path
            self._loaded_scope = scope
            self._file_sig = sig
            self._sig_invalidated = False
            self._snapshot = validated
            self._snapshot_epoch += 1
            self._corrupt_locked = False
            self._corrupt_from_legacy_import = False
            self._corrupt_error = None
            return True

    def _commit_written_cache_locked(
        self,
        path: Path,
        scope: str,
        expected_doc: dict[str, Any],
    ) -> None:
        """Record ``_file_sig`` only when the on-disk file still matches ``expected_doc``."""
        self._loaded_path = path
        self._loaded_scope = scope
        self._corrupt_locked = False
        self._corrupt_from_legacy_import = False
        self._corrupt_error = None
        self._snapshot = expected_doc
        self._snapshot_epoch += 1
        try:
            sig_before = _stat_signature(path)
            on_disk = read_json_tolerating_replace(path)
            sig_after = _stat_signature(path)
        except (OSError, ValueError, UnicodeError):
            self._file_sig = None
            self._sig_invalidated = True
            return
        if sig_before == sig_after and on_disk == expected_doc:
            self._file_sig = sig_after
            self._sig_invalidated = False
        else:
            # Another writer replaced the file concurrently; clear _file_sig so
            # the next refresh_if_changed() reloads instead of sticking.
            self._file_sig = None
            self._sig_invalidated = True

    def commit_imported_document(self, document: dict[str, Any]) -> bool:
        """Atomically publish a freshly imported document iff ``plugin_host_state.json`` is absent.

        Returns ``True`` if this call created ``plugin_host_state.json``, or
        ``False`` if another writer created it first (in which case the store
        reloads the existing file).
        """
        with self._lock:
            path, scope = self._resolve_location()
            candidate = copy.deepcopy(document)
            candidate["schema_version"] = HOST_STATE_SCHEMA_VERSION
            if not candidate.get("exec_root_scope"):
                candidate["exec_root_scope"] = scope
            if not _is_strict_int(candidate.get("state_rev")) or candidate["state_rev"] < 1:
                candidate["state_rev"] = 1
            validate_host_state_document(candidate)

            self._assert_writable(path.name)

            try:
                created = _atomic_create_json_if_missing(path, candidate)
            except OSError as exc:
                logger.error(
                    "host_state_store: failed to commit imported {}: {}",
                    path.name,
                    type(exc).__name__,
                )
                raise ServerDomainError(
                    HOST_STATE_WRITE_FAILED,
                    "Plugin host state could not be saved",
                    503,
                    details={"file": HOST_STATE_FILENAME, "retryable": True},
                ) from exc

            if not created:
                self.refresh_if_changed(force=True)
                return False

            self._commit_written_cache_locked(path, scope, candidate)
            return True

    def ensure_imported_or_load(self, **kwargs: Any) -> Any:
        """Run one-time legacy import if ``plugin_host_state.json`` is absent, else load it."""
        from plugin.server.infrastructure.legacy_host_state_import import (
            ensure_imported_or_load as _ensure_imported_or_load,
        )

        return _ensure_imported_or_load(self, **kwargs)

    # ------------------------------------------------------------------
    # Hot reads (O(1) zero-I/O after initial load)
    # ------------------------------------------------------------------

    def _require_healthy_snapshot_locked(self) -> dict[str, Any]:
        self._ensure_loaded_locked()
        if self._corrupt_locked:
            assert self._corrupt_error is not None
            raise self._corrupt_error
        assert self._snapshot is not None
        return self._snapshot

    def snapshot(self) -> dict[str, Any]:
        """Return a detached copy of the cached state; raises when ``corrupt_locked``."""
        with self._lock:
            return copy.deepcopy(self._require_healthy_snapshot_locked())

    def is_permission_checks_disabled(self) -> bool:
        """O(1) hot read of the permission master switch. Fail-closed to ``False``."""
        with self._lock:
            self._ensure_loaded_locked()
            if self._corrupt_locked or self._snapshot is None:
                return False
            return bool(self._snapshot["permission_switch"]["checks_disabled"])

    def get_permission_switch(self) -> dict[str, Any]:
        """Return the permission master switch record. Fail-closed to checks enabled."""
        with self._lock:
            self._ensure_loaded_locked()
            if self._corrupt_locked or self._snapshot is None:
                return {"checks_disabled": False, "updated_at": None}
            return copy.deepcopy(self._snapshot["permission_switch"])

    def is_autostart_approved(self, plugin_id: str) -> bool:
        """O(1) hot read of autostart gate approval. Fail-closed to ``False``."""
        normalized = str(plugin_id or "").strip()
        if not normalized:
            return False
        with self._lock:
            self._ensure_loaded_locked()
            if self._corrupt_locked or self._snapshot is None:
                return False
            entry = self._snapshot["plugins"].get(normalized)
            if not isinstance(entry, dict):
                return True
            runtime = entry.get("runtime")
            if not isinstance(runtime, dict):
                return True
            return runtime.get("autostart_gate") != "pending"

    def get_permissions_record(self, plugin_id: str) -> dict[str, Any]:
        """O(1) hot read of a plugin's permission record.

        Raises the structured ``ServerDomainError`` (with
        ``details={"file": "plugin_host_state.json", ...}``) when
        ``corrupt_locked``.
        """
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            entry = snap["plugins"].get(plugin_id)
            if not isinstance(entry, dict):
                return make_default_permissions_entry()
            return copy.deepcopy(entry["permissions"])

    def get_runtime_record(self, plugin_id: str, *, fail_closed: bool = True) -> dict[str, Any]:
        """O(1) hot read of a plugin's runtime record.

        When ``corrupt_locked``: returns default fail-closed runtime record
        if ``fail_closed=True``, or raises ``corrupt_error`` if
        ``fail_closed=False``.
        """
        with self._lock:
            self._ensure_loaded_locked()
            if self._corrupt_locked:
                if fail_closed:
                    return make_default_runtime_entry()
                assert self._corrupt_error is not None
                raise self._corrupt_error
            assert self._snapshot is not None
            entry = self._snapshot["plugins"].get(plugin_id)
            if not isinstance(entry, dict):
                return make_default_runtime_entry()
            return copy.deepcopy(entry["runtime"])

    def iter_installs(
        self,
        *,
        root_id: str | None = None,
        include_removed: bool = False,
        plugin_id: str | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """O(1) hot read of matching ``(install_key, install_record)`` entries; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            return iter_installs_in_doc(
                snap,
                root_id=root_id,
                include_removed=include_removed,
                plugin_id=plugin_id,
            )

    def get_install_by_key(self, install_key: str) -> dict[str, Any] | None:
        """O(1) hot read of an install record by canonical ``install_key``; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            inst = snap["installs"].get(install_key)
            return copy.deepcopy(inst) if isinstance(inst, dict) else None

    def get_install_record(
        self, plugin_id: str, *, root_id: str | None = None
    ) -> dict[str, Any] | None:
        """O(1) hot read of a plugin's active install record; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            return get_install_record_in_doc(snap, plugin_id, root_id=root_id)

    def find_install_by_rel_path(
        self,
        root_id: str,
        rel_code_path: str,
        *,
        include_removed: bool = False,
    ) -> tuple[str, dict[str, Any]] | None:
        """O(1) hot lookup of ``(install_key, install_record)`` by ``(root_id, rel_code_path)``; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            return find_install_by_rel_path_in_doc(
                snap,
                root_id,
                rel_code_path,
                include_removed=include_removed,
            )

    def get_plugin_entry(self, plugin_id: str) -> dict[str, Any] | None:
        """O(1) hot read of a full plugin entry; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            entry = snap["plugins"].get(plugin_id)
            return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def get_vendor_ref(self, vendor_key: str) -> dict[str, Any] | None:
        """O(1) hot read of a vendor ref; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            ref = snap["vendor_refs"].get(vendor_key)
            return copy.deepcopy(ref) if isinstance(ref, dict) else None

    def list_pending_gc(self) -> list[dict[str, Any]]:
        """O(1) hot read of pending GC entries; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            return copy.deepcopy(snap["pending_gc"])

    def list_legacy_layout_migrated_ids(self) -> list[str]:
        """O(1) hot read of migrated legacy layout plugin IDs; raises when ``corrupt_locked``."""
        with self._lock:
            snap = self._require_healthy_snapshot_locked()
            return list(snap["legacy_layout_migrated_ids"])

    # ------------------------------------------------------------------
    # Atomic mutation
    # ------------------------------------------------------------------

    def mutate(
        self,
        fn: Callable[[dict[str, Any]], T],
        *,
        skip_if_unchanged: bool = False,
    ) -> T:
        """Atomically read-modify-write ``plugin_host_state.json``.

        Steps under ``self._lock``:
        1. ``refresh_if_changed()`` to pick up any external disk changes.
        2. Refuse immediately with ``self._corrupt_error`` if ``corrupt_locked``.
        3. Check ``assert_cloudsave_writable`` via ``ConfigManager`` when available.
        4. Clone current snapshot into ``draft`` and execute ``fn(draft)``.
        5. Enforce monotonic ``state_rev`` increment and validate schema + relative paths.
        6. Atomically write via temp file + ``fsync`` + ``os.replace`` + parent dir ``fsync``.
        7. On any error, leave on-disk file and in-memory snapshot untouched.
        """
        with self._import_lock:
            with self._lock:
                path, scope = self._resolve_location()
                if not self._corrupt_locked and not self._importing_legacy and not path.exists():
                    self._importing_legacy = True
                    try:
                        import_result = self.ensure_imported_or_load()
                    finally:
                        self._importing_legacy = False
                    if getattr(import_result, "status", None) == "corrupt_locked":
                        err = getattr(import_result, "error", None) or self._corrupt_error
                        assert err is not None
                        raise err
                self.refresh_if_changed()
                if self._corrupt_locked:
                    assert self._corrupt_error is not None
                    raise self._corrupt_error

                assert self._snapshot is not None
                path, scope = self._resolve_location()

                draft = copy.deepcopy(self._snapshot)
                result = fn(draft)

                if skip_if_unchanged and draft == self._snapshot:
                    return result

                self._assert_writable(path.name)

                # Enforce schema_version, scope, and strict monotonic state_rev.
                draft["schema_version"] = HOST_STATE_SCHEMA_VERSION
                if not draft.get("exec_root_scope"):
                    draft["exec_root_scope"] = scope
                base_rev = int(self._snapshot["state_rev"])
                draft["state_rev"] = base_rev + 1

                validate_host_state_document(draft)

                try:
                    atomic_write_json(
                        path,
                        draft,
                        ensure_ascii=False,
                        indent=2,
                        strict_dir_sync=False,
                    )
                except OSError as exc:
                    logger.error(
                        "host_state_store: atomic write failed for {}: {}",
                        path.name,
                        type(exc).__name__,
                    )
                    raise ServerDomainError(
                        HOST_STATE_WRITE_FAILED,
                        "Plugin host state could not be saved",
                        503,
                        details={"file": HOST_STATE_FILENAME, "retryable": True},
                    ) from exc

                # Commit cache only after durable disk replacement succeeded.
                self._commit_written_cache_locked(path, scope, draft)
                return result


def maintenance_mode_error_types() -> tuple[type[BaseException], ...]:
    """Return ``(MaintenanceModeError,)`` when cloudsave runtime is importable."""
    try:
        from utils.cloudsave_runtime._shared import MaintenanceModeError

        return (MaintenanceModeError,)
    except Exception:
        return ()


# ---------------------------------------------------------------------------
# Process-level singleton
# ---------------------------------------------------------------------------

_store_singleton_lock = threading.Lock()
_host_state_store: HostStateStore | None = None


def get_host_state_store() -> HostStateStore:
    """Return the process-wide ``HostStateStore`` singleton."""
    global _host_state_store
    with _store_singleton_lock:
        if _host_state_store is None:
            _host_state_store = HostStateStore()
        return _host_state_store


def reset_host_state_store_for_testing() -> None:
    """Reset the process-wide ``HostStateStore`` singleton (tests only)."""
    global _host_state_store
    with _store_singleton_lock:
        if _host_state_store is not None:
            _host_state_store.reset_cache()
        _host_state_store = None


__all__ = [
    "DEFAULT_EXEC_ROOT_SCOPE",
    "ENV_HOST_STATE_PATH",
    "ENV_INSTALL_LOCK_PATH",
    "ENV_PLUGIN_CONFIG_ROOT",
    "HOST_STATE_CORRUPT",
    "HOST_STATE_FILENAME",
    "HOST_STATE_READ_ERROR_CODES",
    "HOST_STATE_READ_FAILED",
    "HOST_STATE_SCHEMA_VERSION",
    "HOST_STATE_UNSUPPORTED_VERSION",
    "HOST_STATE_WRITE_FAILED",
    "HostStateStore",
    "LEGAL_AUTOSTART_GATES",
    "build_host_state_error",
    "compute_exec_root_scope",
    "find_install_by_rel_path_in_doc",
    "get_host_state_store",
    "get_install_record_in_doc",
    "iter_installs_in_doc",
    "maintenance_mode_error_types",
    "make_default_permissions_entry",
    "make_default_plugin_entry",
    "make_default_runtime_entry",
    "make_empty_host_state",
    "make_install_key",
    "reset_host_state_store_for_testing",
    "resolve_host_state_location",
    "resolve_host_state_path",
    "validate_host_state_document",
    "validate_relative_path",
]
