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

"""Authoritative catalog over plugin code directories and compact ``.g/.v`` layout.

Consolidates discovery, path classification, generation allocation, and unmanaged
manual drop-in scanning over:

* ``USER_PLUGIN_EXEC_ROOT``:
  - Compact generation layout: ``<USER_PLUGIN_EXEC_ROOT>/.g/<8hex>/<plugin_id>/``
    (strictly preserves ``plugin_dir.name == plugin_id`` so Python package import
    semantics and compact Windows paths both hold).
  - Legacy flat layout: ``<USER_PLUGIN_EXEC_ROOT>/<plugin_id>/`` (lazy
    convergence — continues working until upgraded or replaced).
  - External shared vendor store: ``<USER_PLUGIN_EXEC_ROOT>/.v/<vendor_key>/``.
* ``BUILTIN_PLUGIN_CONFIG_ROOT``:
  - Built-in plugins: ``<BUILTIN_PLUGIN_CONFIG_ROOT>/<plugin_id>/``.
* Authoring workbench projects (``authoring_project_store``).
* ``HostStateStore`` (``plugin_host_state.json``) as the single control-plane
  source of truth for active user installations and ``pending_gc``.
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import tomllib
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from plugin import settings
from plugin.logging_config import get_logger
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
    iter_installs_in_doc,
    validate_relative_path,
)
from plugin.utils.long_path import is_symlink_or_junction, to_long_path

logger = get_logger("server.application.plugins.code_catalog")

GENERATIONS_DIR_NAME = ".g"
VENDORS_DIR_NAME = ".v"
GENERATION_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

PathClassification = Literal[
    "builtin",
    "user_gen",
    "user_legacy_flat",
    "project",
    "outside",
]
CandidateRootId = Literal["user", "builtin", "project"]


@dataclass(frozen=True, slots=True)
class PluginCodeCandidate:
    """One resolved plugin code location discovered by :class:`PluginCodeCatalog`."""

    plugin_id: str
    plugin_dir: Path
    manifest_path: Path
    kind: PathClassification
    root_id: CandidateRootId
    rel_code_path: str | None
    generation_id: str | None = None
    vendor_key: str | None = None
    channel: str | None = None
    project_id: str | None = None
    is_active: bool = False


def is_symlink_or_reparse_point(path: Path) -> bool:
    """Return True if ``path`` is a symlink or Windows directory junction."""
    return is_symlink_or_junction(path)


def _is_valid_plugin_dir_name(name: str) -> bool:
    """Return True for a legal single-segment plugin directory name."""
    if not name or name in {".", ".."}:
        return False
    if name.startswith((".", "_")):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return True


def is_valid_vendor_key(vendor_key: str) -> bool:
    """Return True for a legal single-segment external vendor key under ``.v/``."""
    if not isinstance(vendor_key, str) or not vendor_key:
        return False
    if vendor_key in {".", ".."} or vendor_key.startswith((".", "_")):
        return False
    if "/" in vendor_key or "\\" in vendor_key or "\x00" in vendor_key:
        return False
    return _SAFE_SEGMENT_RE.fullmatch(vendor_key) is not None


def same_physical_path(a: Path, b: Path) -> bool:
    """Return True if ``a`` and ``b`` refer to the same existing filesystem path."""
    try:
        left: Path | str = (
            to_long_path(a) if os.name == "nt" and len(os.fspath(a)) >= 240 else a
        )
        right: Path | str = (
            to_long_path(b) if os.name == "nt" and len(os.fspath(b)) >= 240 else b
        )
        return os.path.samefile(left, right)
    except OSError:
        return False


def _norm_compare(path: Path) -> str:
    text = unicodedata.normalize("NFC", os.path.normpath(str(path)))
    return os.path.normcase(text)


def _norm_segment(segment: str) -> str:
    text = unicodedata.normalize("NFC", segment)
    return os.path.normcase(text) if os.name == "nt" else text


def _extract_lexical_rel_parts(path_abs: Path, base: Path) -> tuple[str, ...] | None:
    try:
        parts = path_abs.relative_to(base).parts
    except ValueError:
        path_parts = path_abs.parts
        base_parts = base.parts
        if len(path_parts) <= len(base_parts):
            return None
        if any(
            _norm_segment(p_part) != _norm_segment(b_part)
            for p_part, b_part in zip(path_parts[: len(base_parts)], base_parts)
        ):
            return None
        parts = path_parts[len(base_parts) :]
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    return parts


def _relative_parts_strictly_under(path: Path, root: Path) -> tuple[str, ...] | None:
    """Return relative parts of ``path`` under ``root`` rejecting escapes & symlinks.

    Returns ``None`` if ``path`` equals ``root``, escapes ``root``, or traverses
    any symlink / reparse point either at ``path`` itself or at any component
    below ``root``.
    """
    if is_symlink_or_reparse_point(path):
        return None

    root_resolved = root.resolve(strict=False)
    if is_symlink_or_reparse_point(root_resolved):
        return None

    path_abs = Path(os.path.abspath(str(path)))
    root_abs = Path(os.path.abspath(str(root)))

    rel_parts = _extract_lexical_rel_parts(path_abs, root_abs)
    if rel_parts is None:
        rel_parts = _extract_lexical_rel_parts(path_abs, root_resolved)
    if not rel_parts or any(part in {"", ".", ".."} for part in rel_parts):
        return None

    # Verify zero symlinks or Windows junctions between root and target.
    cursor = root_resolved
    for part in rel_parts:
        cursor = cursor / part
        if is_symlink_or_reparse_point(cursor):
            return None

    if cursor == root_resolved:
        return None

    cursor_resolved = cursor.resolve(strict=False)
    if _extract_lexical_rel_parts(cursor_resolved, root_resolved) is None:
        return None

    return rel_parts


def _read_manifest_plugin_id(plugin_dir: Path) -> str | None:
    """Best-effort read of ``[plugin].id`` from ``plugin_dir/plugin.toml``."""
    manifest_path = plugin_dir / "plugin.toml"
    if is_symlink_or_reparse_point(manifest_path):
        return None
    try:
        with open(to_long_path(manifest_path), "rb") as handle:
            data = tomllib.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, Mapping):
        return None
    plugin_table = data.get("plugin")
    if not isinstance(plugin_table, Mapping):
        return None
    raw_id = plugin_table.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        return raw_id.strip()
    return None


def _has_regular_manifest(plugin_dir: Path) -> bool:
    manifest_path = plugin_dir / "plugin.toml"
    if is_symlink_or_reparse_point(manifest_path):
        return False
    try:
        metadata = os.lstat(to_long_path(manifest_path))
    except OSError:
        return False
    return stat.S_ISREG(metadata.st_mode)


def normalize_rel_key(rel_path: str) -> str:
    """Normalize a validated relative path for cross-platform set comparisons."""
    normalized = unicodedata.normalize("NFC", rel_path.replace("\\", "/").strip("/"))
    if os.name == "nt":
        return normalized.casefold()
    return normalized


_normalize_rel_key = normalize_rel_key


class PluginCodeCatalog:
    """Single authoritative catalog over plugin code roots and ``HostStateStore``."""

    def __init__(
        self,
        *,
        user_exec_root: Path | None = None,
        builtin_root: Path | None = None,
        host_state_store: HostStateStore | None = None,
        project_records_provider: Callable[[], list[Any]] | None = None,
    ) -> None:
        self._user_exec_root_override = (
            Path(user_exec_root).expanduser().resolve(strict=False)
            if user_exec_root is not None
            else None
        )
        self._builtin_root_override = (
            Path(builtin_root).expanduser().resolve(strict=False)
            if builtin_root is not None
            else None
        )
        self._store_override = host_state_store
        self._project_records_provider = project_records_provider

    # ------------------------------------------------------------------
    # Root & store resolution (lazy by default to respect runtime/test env)
    # ------------------------------------------------------------------

    @property
    def user_exec_root(self) -> Path:
        if self._user_exec_root_override is not None:
            return self._user_exec_root_override
        return settings.get_user_plugin_exec_root().resolve(strict=False)

    @property
    def builtin_root(self) -> Path:
        if self._builtin_root_override is not None:
            return self._builtin_root_override
        return Path(settings.BUILTIN_PLUGIN_CONFIG_ROOT).resolve(strict=False)

    @property
    def generations_root(self) -> Path:
        return self.user_exec_root / GENERATIONS_DIR_NAME

    @property
    def vendor_root(self) -> Path:
        return self.user_exec_root / VENDORS_DIR_NAME

    @property
    def host_state_store(self) -> HostStateStore:
        if self._store_override is not None:
            return self._store_override
        return get_host_state_store()

    def _list_project_records(self) -> list[Any]:
        if self._project_records_provider is not None:
            try:
                return list(self._project_records_provider())
            except Exception:
                return []
        try:
            from plugin.server.infrastructure.authoring_project_store import list_records

            return list(list_records())
        except Exception:
            return []

    def healthy_snapshot(self) -> dict[str, Any] | None:
        store = self.host_state_store
        try:
            store.refresh_if_changed()
            if store.corrupt_locked:
                return None
            return store.snapshot()
        except Exception:
            return None

    def _healthy_snapshot(self) -> dict[str, Any] | None:
        return self.healthy_snapshot()

    # ------------------------------------------------------------------
    # Path classification & containment
    # ------------------------------------------------------------------

    def classify_path(self, path: Path) -> PathClassification:
        """Classify ``path`` as builtin, user_gen, user_legacy_flat, project, or outside.

        Rejects symlinks, Windows junctions/reparse points, and path escapes.
        """
        candidate = Path(path)
        if is_symlink_or_reparse_point(candidate):
            return "outside"

        # 1. Compact generation dir under <user_exec_root>/.g/<8hex>/<plugin_id>
        user_parts = _relative_parts_strictly_under(candidate, self.user_exec_root)
        if (
            user_parts is not None
            and len(user_parts) == 3
            and user_parts[0] == GENERATIONS_DIR_NAME
            and GENERATION_ID_RE.fullmatch(user_parts[1]) is not None
            and _is_valid_plugin_dir_name(user_parts[2])
        ):
            return "user_gen"

        # 2. Built-in plugin dir under <builtin_root>/<plugin_id>
        builtin_parts = _relative_parts_strictly_under(candidate, self.builtin_root)
        if (
            builtin_parts is not None
            and len(builtin_parts) == 1
            and _is_valid_plugin_dir_name(builtin_parts[0])
        ):
            return "builtin"

        # 3. Legacy flat user dir under <user_exec_root>/<plugin_id>
        if (
            user_parts is not None
            and len(user_parts) == 1
            and _is_valid_plugin_dir_name(user_parts[0])
        ):
            return "user_legacy_flat"

        # 4. Registered authoring workbench project directory (exact match)
        candidate_key = _norm_compare(candidate.resolve(strict=False))
        for record in self._list_project_records():
            source_dir = getattr(record, "source_dir", None)
            if source_dir is None:
                continue
            source_path = Path(source_dir)
            if is_symlink_or_reparse_point(source_path):
                continue
            if _norm_compare(source_path.resolve(strict=False)) == candidate_key:
                return "project"

        return "outside"

    def is_managed_code_path(self, path: Path) -> bool:
        """Return True iff ``path`` is a managed builtin, ``.g`` generation, or flat user dir."""
        return self.classify_path(path) in {"builtin", "user_gen", "user_legacy_flat"}

    def is_user_managed_code_path(self, path: Path) -> bool:
        """Return True iff ``path`` is a writable user ``.g`` generation or flat user dir."""
        return self.classify_path(path) in {"user_gen", "user_legacy_flat"}

    def rel_code_path_for(self, path: Path) -> tuple[Literal["user", "builtin"], str]:
        """Return ``(root_id, posix_rel_code_path)`` for a managed code path."""
        kind = self.classify_path(path)
        if kind in {"user_gen", "user_legacy_flat"}:
            parts = _relative_parts_strictly_under(path, self.user_exec_root)
            if parts is None:
                raise ValueError(f"Path is not safely contained under user exec root: {path}")
            rel = "/".join(parts)
            validate_relative_path(rel, field_name="rel_code_path")
            return "user", rel
        if kind == "builtin":
            parts = _relative_parts_strictly_under(path, self.builtin_root)
            if parts is None:
                raise ValueError(f"Path is not safely contained under builtin root: {path}")
            rel = "/".join(parts)
            validate_relative_path(rel, field_name="rel_code_path")
            return "builtin", rel
        raise ValueError(f"Path is not a managed plugin code path ({kind}): {path}")

    def resolve_rel_code_path(
        self,
        rel_code_path: str,
        *,
        root_id: str = "user",
    ) -> Path:
        """Resolve a validated relative code path under ``user_exec_root`` or ``builtin_root``."""
        validated = validate_relative_path(rel_code_path, field_name="rel_code_path")
        segments = tuple(part for part in validated.replace("\\", "/").split("/") if part)
        if root_id == "user":
            root = self.user_exec_root
        elif root_id == "builtin":
            root = self.builtin_root
        else:
            raise ValueError(f"Unsupported root_id: {root_id!r}")

        target = root.joinpath(*segments)
        rel_parts = _relative_parts_strictly_under(target, root)
        if rel_parts is None:
            raise ValueError(f"Resolved code path escapes root or traverses symlink: {rel_code_path!r}")
        return target.resolve(strict=False)

    def resolve_vendor_dir(self, vendor_key: str) -> Path:
        """Resolve ``<user_exec_root>/.v/<vendor_key>`` after strict validation."""
        if not is_valid_vendor_key(vendor_key):
            raise ValueError(f"Invalid vendor_key: {vendor_key!r}")
        target = self.vendor_root / vendor_key
        rel_parts = _relative_parts_strictly_under(target, self.user_exec_root)
        if rel_parts is None or len(rel_parts) != 2 or rel_parts[0] != VENDORS_DIR_NAME:
            raise ValueError(f"Vendor path escapes root or traverses symlink: {vendor_key!r}")
        return target.resolve(strict=False)

    # ------------------------------------------------------------------
    # Generation allocation
    # ------------------------------------------------------------------

    def allocate_generation_dir(
        self,
        plugin_id: str,
        *,
        create: bool = True,
    ) -> tuple[str, Path]:
        """Allocate a fresh ``.g/<8hex>/<plugin_id>`` generation directory.

        Strictly preserves ``abs_path.name == plugin_id`` for Python module
        isolation and compact Windows paths.
        """
        normalized_id = str(plugin_id or "").strip()
        if not _is_valid_plugin_dir_name(normalized_id):
            raise ValueError(f"Invalid plugin_id for generation allocation: {plugin_id!r}")

        exec_root = self.user_exec_root
        gen_root = exec_root / GENERATIONS_DIR_NAME
        if is_symlink_or_reparse_point(exec_root) or is_symlink_or_reparse_point(gen_root):
            raise ValueError("Plugin execution root or .g directory must not be a symlink")

        for _ in range(32):
            gen_id = secrets.token_hex(4)
            gen_parent = gen_root / gen_id
            abs_path = gen_parent / normalized_id
            if os.path.lexists(to_long_path(gen_parent)):
                continue
            rel_code_path = f"{GENERATIONS_DIR_NAME}/{gen_id}/{normalized_id}"
            validate_relative_path(rel_code_path, field_name="rel_code_path")
            if create:
                os.makedirs(to_long_path(abs_path), exist_ok=False)
                if is_symlink_or_reparse_point(gen_root) or is_symlink_or_reparse_point(gen_parent):
                    raise ValueError("Generation directory traversed a symlink during creation")
            return rel_code_path, abs_path.resolve(strict=False)

        raise RuntimeError(f"Unable to allocate unique generation directory for plugin {normalized_id!r}")

    # ------------------------------------------------------------------
    # Discovery & unmanaged manual drop-in scanning
    # ------------------------------------------------------------------

    def pending_gc_rel_keys(self, snap: Mapping[str, Any] | None = None) -> set[str]:
        if snap is None:
            snap = self.healthy_snapshot()
        if snap is None:
            return set()
        result: set[str] = set()
        for item in snap.get("pending_gc") or ():
            if isinstance(item, Mapping):
                rel = item.get("rel_path")
                if isinstance(rel, str) and rel:
                    result.add(normalize_rel_key(rel))
        return result

    def _pending_gc_rel_keys(self, snap: Mapping[str, Any] | None) -> set[str]:
        if snap is None:
            return set()
        return self.pending_gc_rel_keys(snap)

    def _pending_gc_index(
        self, snap: Mapping[str, Any] | None
    ) -> tuple[set[str], dict[str, list[str]]]:
        if snap is None:
            return set(), {}
        exact: set[str] = set()
        by_norm: dict[str, list[str]] = {}
        for item in snap.get("pending_gc") or ():
            if isinstance(item, Mapping):
                rel = item.get("rel_path")
                if isinstance(rel, str) and rel:
                    rel_posix = rel.replace("\\", "/").strip("/")
                    if not rel_posix:
                        continue
                    exact.add(rel_posix)
                    by_norm.setdefault(normalize_rel_key(rel_posix), []).append(rel_posix)
        return exact, by_norm

    def _matches_pending_gc_norm(
        self,
        rel_key: str,
        abs_dir: Path | None,
        pending_gc_norm: dict[str, list[str]],
    ) -> bool:
        if abs_dir is None:
            return False
        for gc_rel in pending_gc_norm.get(rel_key, ()):
            try:
                gc_abs = self.resolve_rel_code_path(gc_rel, root_id="user")
            except ValueError:
                continue
            if same_physical_path(abs_dir, gc_abs):
                return True
        return False

    def is_pending_gc_path(
        self,
        rel_code_path: str,
        abs_dir: Path | None = None,
        *,
        snap: Mapping[str, Any] | None = None,
    ) -> bool:
        """Return True if *rel_code_path* (or an alias of the same physical dir) is in ``pending_gc``."""
        rel_posix = str(rel_code_path or "").replace("\\", "/").strip("/")
        if not rel_posix:
            return False
        effective_snap = snap if snap is not None else self.healthy_snapshot()
        exact, by_norm = self._pending_gc_index(effective_snap)
        if rel_posix in exact:
            return True
        norm_key = normalize_rel_key(rel_posix)
        if norm_key not in by_norm:
            return False
        target_dir = abs_dir
        if target_dir is None:
            try:
                target_dir = self.resolve_rel_code_path(rel_posix, root_id="user")
            except ValueError:
                return False
        return self._matches_pending_gc_norm(norm_key, target_dir, by_norm)

    def active_user_install_records(
        self,
        snap: Mapping[str, Any] | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """Return ``[(plugin_id, install_dict), ...]`` for active user installs."""
        if snap is None:
            snap = self.healthy_snapshot()
        if snap is None:
            return []
        records: list[tuple[str, dict[str, Any]]] = []
        seen_exact_rel: set[str] = set()
        seen_norm_dirs: dict[str, list[Path]] = {}

        for _install_key, inst in iter_installs_in_doc(
            snap, root_id="user", include_removed=False
        ):
            rel_raw = inst.get("rel_code_path")
            if not isinstance(rel_raw, str) or not rel_raw.strip():
                continue
            rel_posix = rel_raw.replace("\\", "/").strip("/")
            if rel_posix in seen_exact_rel:
                continue
            norm_key = normalize_rel_key(rel_posix)
            try:
                resolved_dir: Path | None = self.resolve_rel_code_path(
                    rel_posix, root_id="user"
                )
            except ValueError:
                resolved_dir = None
            if resolved_dir is not None and any(
                same_physical_path(resolved_dir, prev_dir)
                for prev_dir in seen_norm_dirs.get(norm_key, ())
            ):
                continue
            seen_exact_rel.add(rel_posix)
            if resolved_dir is not None:
                seen_norm_dirs.setdefault(norm_key, []).append(resolved_dir)
            raw_pid = inst.get("plugin_id")
            stem = Path(rel_posix).name
            effective_pid = (
                raw_pid.strip()
                if isinstance(raw_pid, str) and raw_pid.strip()
                else stem
            )
            records.append((effective_pid, dict(inst)))

        return records

    def _active_user_install_records(
        self,
        snap: Mapping[str, Any] | None,
    ) -> list[tuple[str, dict[str, Any]]]:
        if snap is None:
            return []
        return self.active_user_install_records(snap)

    def candidate_from_user_install(
        self,
        plugin_id: str,
        inst: Mapping[str, Any],
        *,
        pending_gc_keys: set[str] | None = None,
    ) -> PluginCodeCandidate | None:
        return self._candidate_from_user_install_impl(
            plugin_id,
            inst,
            pending_gc_keys=pending_gc_keys,
        )

    def _candidate_from_user_install_impl(
        self,
        plugin_id: str,
        inst: Mapping[str, Any],
        *,
        pending_gc_keys: set[str] | None = None,
        pending_gc_exact: set[str] | None = None,
        pending_gc_norm: dict[str, list[str]] | None = None,
    ) -> PluginCodeCandidate | None:
        rel_raw = inst.get("rel_code_path")
        if not isinstance(rel_raw, str) or not rel_raw:
            return None
        rel_posix = rel_raw.replace("\\", "/").strip("/")
        if not rel_posix:
            return None
        if pending_gc_keys is not None:
            if normalize_rel_key(rel_posix) in pending_gc_keys:
                return None
        elif pending_gc_exact is not None:
            if rel_posix in pending_gc_exact:
                return None
        else:
            snap = self.healthy_snapshot()
            pending_gc_exact, pending_gc_norm = self._pending_gc_index(snap)
            if rel_posix in pending_gc_exact:
                return None
        try:
            abs_dir = self.resolve_rel_code_path(rel_posix, root_id="user")
        except ValueError:
            return None
        if pending_gc_norm is not None and self._matches_pending_gc_norm(
            normalize_rel_key(rel_posix), abs_dir, pending_gc_norm
        ):
            return None
        if not abs_dir.is_dir() or is_symlink_or_reparse_point(abs_dir):
            return None
        if not _has_regular_manifest(abs_dir):
            return None
        kind = self.classify_path(abs_dir)
        if kind not in {"user_gen", "user_legacy_flat"}:
            return None

        gen_id: str | None = None
        if kind == "user_gen":
            parts = rel_posix.split("/")
            if len(parts) == 3:
                gen_id = parts[1]

        declared_id = _read_manifest_plugin_id(abs_dir) or plugin_id or abs_dir.name
        raw_vendor = inst.get("vendor_key")
        vendor_key = raw_vendor if isinstance(raw_vendor, str) and raw_vendor else None
        raw_channel = inst.get("channel")
        channel = raw_channel if isinstance(raw_channel, str) and raw_channel else None

        return PluginCodeCandidate(
            plugin_id=declared_id,
            plugin_dir=abs_dir,
            manifest_path=abs_dir / "plugin.toml",
            kind=kind,
            root_id="user",
            rel_code_path=rel_posix,
            generation_id=gen_id,
            vendor_key=vendor_key,
            channel=channel,
        )

    def _candidate_from_user_install(
        self,
        plugin_id: str,
        inst: Mapping[str, Any],
        *,
        pending_gc_keys: set[str],
    ) -> PluginCodeCandidate | None:
        return self.candidate_from_user_install(
            plugin_id,
            inst,
            pending_gc_keys=pending_gc_keys,
        )

    def scan_unmanaged_manual_dropins(
        self,
        snap: Mapping[str, Any] | None = None,
    ) -> list[Path]:
        """Scan immediate ``<exec_root>/<dir>/plugin.toml`` for untracked manual drop-ins.

        Strictly skips:
        - ``.``-prefixed directories (``.g``, ``.v``, ``.git``, etc.);
        - ``_``-prefixed directories (``_staging``, etc.);
        - symlinks / Windows reparse points (directory or ``plugin.toml``);
        - any path currently queued in ``HostStateStore.pending_gc``;
        - any flat directory already tracked as an active user install in
          ``HostStateStore``.
        """
        exec_root = self.user_exec_root
        if not exec_root.is_dir() or is_symlink_or_reparse_point(exec_root):
            return []

        effective_snap = snap if snap is not None else self.healthy_snapshot()
        pending_gc_exact, pending_gc_norm = self._pending_gc_index(effective_snap)
        user_records = (
            self.active_user_install_records(effective_snap)
            if effective_snap is not None
            else []
        )
        tracked_exact: set[str] = set()
        tracked_norm: dict[str, list[Path]] = {}
        for _pid, inst in user_records:
            rel_raw = inst.get("rel_code_path")
            if not isinstance(rel_raw, str) or not rel_raw:
                continue
            rel_posix = rel_raw.replace("\\", "/").strip("/")
            if not rel_posix:
                continue
            tracked_exact.add(rel_posix)
            try:
                tracked_abs = self.resolve_rel_code_path(rel_posix, root_id="user")
            except ValueError:
                continue
            tracked_norm.setdefault(normalize_rel_key(rel_posix), []).append(tracked_abs)

        dropins: list[Path] = []
        try:
            entries = sorted(os.scandir(to_long_path(exec_root)), key=lambda item: item.name)
        except OSError as exc:
            logger.warning("code_catalog: failed to scan user exec root {}: {}", exec_root, exc)
            return []

        for entry in entries:
            name = entry.name
            if not _is_valid_plugin_dir_name(name):
                continue
            child = exec_root / name
            if is_symlink_or_reparse_point(child):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if name in tracked_exact or name in pending_gc_exact:
                continue
            resolved = child.resolve(strict=False)
            rel_key = normalize_rel_key(name)
            if any(
                same_physical_path(resolved, tracked_abs)
                for tracked_abs in tracked_norm.get(rel_key, ())
            ):
                continue
            if self._matches_pending_gc_norm(rel_key, resolved, pending_gc_norm):
                continue
            if not _has_regular_manifest(child):
                continue
            dropins.append(resolved)

        return dropins

    def _scan_builtin_candidates(self) -> list[PluginCodeCandidate]:
        builtin_root = self.builtin_root
        if not builtin_root.is_dir() or is_symlink_or_reparse_point(builtin_root):
            return []

        candidates: list[PluginCodeCandidate] = []
        try:
            entries = sorted(os.scandir(to_long_path(builtin_root)), key=lambda item: item.name)
        except OSError as exc:
            logger.warning("code_catalog: failed to scan builtin root {}: {}", builtin_root, exc)
            return []

        for entry in entries:
            name = entry.name
            if not _is_valid_plugin_dir_name(name):
                continue
            child = builtin_root / name
            if is_symlink_or_reparse_point(child):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if not _has_regular_manifest(child):
                continue
            resolved = child.resolve(strict=False)
            plugin_id = _read_manifest_plugin_id(resolved) or name
            candidates.append(
                PluginCodeCandidate(
                    plugin_id=plugin_id,
                    plugin_dir=resolved,
                    manifest_path=resolved / "plugin.toml",
                    kind="builtin",
                    root_id="builtin",
                    rel_code_path=name,
                    channel="builtin",
                )
            )
        return candidates

    def _scan_project_candidates(self) -> list[PluginCodeCandidate]:
        candidates: list[PluginCodeCandidate] = []
        for record in self._list_project_records():
            source_dir = getattr(record, "source_dir", None)
            project_id = getattr(record, "project_id", None)
            if source_dir is None:
                continue
            source_path = Path(source_dir)
            if is_symlink_or_reparse_point(source_path) or not source_path.is_dir():
                continue
            if not _has_regular_manifest(source_path):
                continue
            resolved = source_path.resolve(strict=False)
            plugin_id = _read_manifest_plugin_id(resolved) or resolved.name
            candidates.append(
                PluginCodeCandidate(
                    plugin_id=plugin_id,
                    plugin_dir=resolved,
                    manifest_path=resolved / "plugin.toml",
                    kind="project",
                    root_id="project",
                    rel_code_path=None,
                    channel=None,
                    project_id=str(project_id) if project_id else None,
                )
            )
        return candidates

    def _collect_candidates(
        self,
        *,
        include_builtins: bool,
        include_projects: bool,
    ) -> list[PluginCodeCandidate]:
        """Collect valid candidates across selected roots in priority order."""
        snap = self.healthy_snapshot()
        pending_gc_exact, pending_gc_norm = self._pending_gc_index(snap)
        user_records = self.active_user_install_records(snap) if snap is not None else []

        ordered: list[PluginCodeCandidate] = []
        seen_exact_paths: set[str] = set()
        seen_norm_buckets: dict[str, list[Path]] = {}

        def _append(candidate: PluginCodeCandidate | None) -> None:
            if candidate is None:
                return
            exact_key = os.path.normpath(str(candidate.plugin_dir))
            if exact_key in seen_exact_paths:
                return
            norm_key = _norm_compare(candidate.plugin_dir)
            if any(
                same_physical_path(candidate.plugin_dir, prev_dir)
                for prev_dir in seen_norm_buckets.get(norm_key, ())
            ):
                return
            seen_exact_paths.add(exact_key)
            seen_norm_buckets.setdefault(norm_key, []).append(candidate.plugin_dir)
            ordered.append(candidate)

        # 1. Tracked active user installs (both .g/<8hex>/<id> and legacy flat)
        for pid, inst in user_records:
            _append(
                self._candidate_from_user_install_impl(
                    pid,
                    inst,
                    pending_gc_exact=pending_gc_exact,
                    pending_gc_norm=pending_gc_norm,
                )
            )

        # 2. Unmanaged manual drop-ins in user_exec_root
        dropin_snap: Mapping[str, Any] = snap if snap is not None else {}
        for dropin_dir in self.scan_unmanaged_manual_dropins(snap=dropin_snap):
            plugin_id = _read_manifest_plugin_id(dropin_dir) or dropin_dir.name
            _append(
                PluginCodeCandidate(
                    plugin_id=plugin_id,
                    plugin_dir=dropin_dir,
                    manifest_path=dropin_dir / "plugin.toml",
                    kind="user_legacy_flat",
                    root_id="user",
                    rel_code_path=dropin_dir.name,
                    channel="manual",
                )
            )

        # 3. Built-in plugins
        if include_builtins:
            for builtin_candidate in self._scan_builtin_candidates():
                _append(builtin_candidate)

        # 4. Authoring workbench projects (lowest precedence; never shadows managed)
        if include_projects:
            for project_candidate in self._scan_project_candidates():
                _append(project_candidate)

        return ordered

    def list_user_candidates(
        self,
        *,
        include_projects: bool = False,
    ) -> list[PluginCodeCandidate]:
        """Collect all valid user-space candidates (and optionally projects)."""
        return self._collect_candidates(
            include_builtins=False,
            include_projects=include_projects,
        )

    def list_all_candidates(
        self,
        *,
        include_projects: bool = True,
    ) -> list[PluginCodeCandidate]:
        """Collect all valid candidates across all roots in priority order."""
        return self._collect_candidates(
            include_builtins=True,
            include_projects=include_projects,
        )

    def _collect_all_candidates(
        self,
        *,
        include_projects: bool = True,
    ) -> list[PluginCodeCandidate]:
        return self.list_all_candidates(include_projects=include_projects)

    def list_effective_plugins(
        self,
        *,
        include_projects: bool = True,
    ) -> list[PluginCodeCandidate]:
        """Return one winning effective candidate per ``plugin_id``, sorted by ID."""
        winners: dict[str, PluginCodeCandidate] = {}
        for candidate in self._collect_all_candidates(include_projects=include_projects):
            if candidate.plugin_id in winners:
                continue
            winners[candidate.plugin_id] = PluginCodeCandidate(
                plugin_id=candidate.plugin_id,
                plugin_dir=candidate.plugin_dir,
                manifest_path=candidate.manifest_path,
                kind=candidate.kind,
                root_id=candidate.root_id,
                rel_code_path=candidate.rel_code_path,
                generation_id=candidate.generation_id,
                vendor_key=candidate.vendor_key,
                channel=candidate.channel,
                project_id=candidate.project_id,
                is_active=True,
            )
        return [winners[pid] for pid in sorted(winners)]

    def resolve_all_candidates(
        self,
        plugin_id: str,
        *,
        include_projects: bool = True,
    ) -> list[PluginCodeCandidate]:
        """Return all valid candidates matching ``plugin_id`` in effective priority order."""
        normalized = str(plugin_id or "").strip()
        if not normalized:
            return []
        matches: list[PluginCodeCandidate] = []
        for candidate in self._collect_all_candidates(include_projects=include_projects):
            if candidate.plugin_id != normalized:
                continue
            matches.append(
                PluginCodeCandidate(
                    plugin_id=candidate.plugin_id,
                    plugin_dir=candidate.plugin_dir,
                    manifest_path=candidate.manifest_path,
                    kind=candidate.kind,
                    root_id=candidate.root_id,
                    rel_code_path=candidate.rel_code_path,
                    generation_id=candidate.generation_id,
                    vendor_key=candidate.vendor_key,
                    channel=candidate.channel,
                    project_id=candidate.project_id,
                    is_active=len(matches) == 0,
                )
            )
        return matches

    def resolve_active_dir(
        self,
        plugin_id: str,
        *,
        include_projects: bool = True,
    ) -> Path | None:
        """Return the winning active directory for ``plugin_id``, or ``None``."""
        candidates = self.resolve_all_candidates(plugin_id, include_projects=include_projects)
        return candidates[0].plugin_dir if candidates else None

    def resolve_builtin_dir(self, plugin_id: str) -> Path | None:
        """Return the built-in directory for ``plugin_id`` if one exists."""
        normalized = str(plugin_id or "").strip()
        if not normalized:
            return None
        for candidate in self._scan_builtin_candidates():
            if candidate.plugin_id == normalized:
                return candidate.plugin_dir
        return None


def get_plugin_code_catalog() -> PluginCodeCatalog:
    """Return a lazily-bound :class:`PluginCodeCatalog` using current runtime settings."""
    return PluginCodeCatalog()


__all__ = [
    "CandidateRootId",
    "GENERATIONS_DIR_NAME",
    "GENERATION_ID_RE",
    "PathClassification",
    "PluginCodeCandidate",
    "PluginCodeCatalog",
    "VENDORS_DIR_NAME",
    "get_plugin_code_catalog",
    "is_symlink_or_reparse_point",
    "is_valid_vendor_key",
    "normalize_rel_key",
    "same_physical_path",
]
