"""Compare the declared metadata of an installed plugin and a verified Market archive."""

from __future__ import annotations

import hashlib
import re
import stat
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from pydantic import BaseModel

from plugin.core.permission_declarations import parse_permission_declarations
from plugin.neko_plugin_cli.core.archive_utils import (
    MAX_ARCHIVE_TOML_BYTES,
    load_toml_from_bytes,
    read_archive_toml,
)
from plugin.neko_plugin_cli.core.lock_pack_checks import excluding_python_requirement
from plugin.neko_plugin_cli.core.uv_lock_install import LOCK_FILE_NAME


_PermissionScopes = dict[str, tuple[str, bool, frozenset[str]]]
_UndeclaredPermissionChange = Literal["while_in_use_only", "anytime_available"]
_LOCK_PACKAGE_HEADER = re.compile(rb"(?m)^[ \t]*\[\[package\]\][ \t]*(?:#[^\r\n]*)?\r?$")


class PermissionChange(BaseModel):
    id: str
    change: Literal["added", "removed", "changed"]


class MarketUpgradePreview(BaseModel):
    current_version: str
    target_version: str
    permission_changes: list[PermissionChange] | None
    undeclared_permission_change: _UndeclaredPermissionChange | None = None
    lock_changed: bool
    python_version: str
    excluding_python_requirement: str | None
    lock_python_check_incomplete: bool = False


@dataclass(frozen=True)
class _PermissionSnapshot:
    declared: bool
    scopes: _PermissionScopes


@dataclass(frozen=True)
class InstalledUpgradeInputs:
    permissions: _PermissionSnapshot | None
    unparsed_manifest_sha256: str | None
    lock_sha256: str | None

    @classmethod
    def read(cls, plugin_dir: Path) -> InstalledUpgradeInputs:
        permissions = None
        manifest_sha256 = None
        manifest_path = plugin_dir / "plugin.toml"
        if (manifest := _open_installed_file(manifest_path)) is not None:
            with manifest:
                raw = manifest.read(MAX_ARCHIVE_TOML_BYTES + 1)
            if len(raw) > MAX_ARCHIVE_TOML_BYTES:
                raise ValueError(f"Cannot preview local {manifest_path.name}")
            try:
                permissions = _permission_snapshot(load_toml_from_bytes(raw, source_name=manifest_path.name))
            except ValueError:
                pass
            if permissions is None:
                manifest_sha256 = hashlib.sha256(raw).hexdigest()

        lock_sha256 = None
        if (lock := _open_installed_file(plugin_dir / LOCK_FILE_NAME)) is not None:
            with lock:
                lock_sha256 = hashlib.file_digest(lock, "sha256").hexdigest()
        return cls(permissions, manifest_sha256, lock_sha256)


def _open_installed_file(path: Path) -> BinaryIO | None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"Cannot preview local {path.name}")
    return path.open("rb")


def _permission_snapshot(manifest: dict[str, object]) -> _PermissionSnapshot | None:
    declarations, issues = parse_permission_declarations(manifest)
    if any(issue.severity == "error" for issue in issues):
        return None
    scopes = {
        permission: (declaration.level, declaration.background, frozenset(declaration.hosts))
        for permission, declaration in declarations.items.items()
    }
    return _PermissionSnapshot(declared=declarations.status == "declared", scopes=scopes)


def _permission_changes(
    before: _PermissionSnapshot | None, after: _PermissionSnapshot | None,
) -> list[PermissionChange] | None:
    if before is None or after is None:
        return None
    old_scopes, new_scopes = before.scopes, after.scopes
    changes = [
        PermissionChange(id=permission, change="added")
        for permission in new_scopes.keys() - old_scopes.keys()
    ] + [
        PermissionChange(id=permission, change="removed")
        for permission in old_scopes.keys() - new_scopes.keys()
    ]
    for permission in old_scopes.keys() & new_scopes.keys():
        if old_scopes[permission] != new_scopes[permission]:
            changes.append(PermissionChange(id=permission, change="changed"))
    return sorted(changes, key=lambda item: item.id)


def _read_lock_preview(
    archive: zipfile.ZipFile, member_name: str,
) -> tuple[str | None, dict[str, object] | None]:
    try:
        lock = archive.open(member_name)
    except KeyError:
        return None, {}
    with lock:
        prefix = lock.read(MAX_ARCHIVE_TOML_BYTES + 1)
        digest = hashlib.sha256(prefix)
        while chunk := lock.read(1024 * 1024):
            digest.update(chunk)
    if len(prefix) <= MAX_ARCHIVE_TOML_BYTES:
        return digest.hexdigest(), load_toml_from_bytes(prefix, source_name=member_name)

    # uv writes its top-level requires-python before the package array. Keep
    # the full digest while limiting TOML parsing to that header for large locks.
    if first_package := _LOCK_PACKAGE_HEADER.search(prefix):
        try:
            return digest.hexdigest(), load_toml_from_bytes(prefix[:first_package.start()], source_name=member_name)
        except ValueError:
            pass
    return digest.hexdigest(), None


def build_upgrade_preview(
    installed: InstalledUpgradeInputs,
    package_path: Path,
    archive_path: str,
    *,
    current_version: str,
    target_version: str,
) -> MarketUpgradePreview:
    with zipfile.ZipFile(package_path) as archive:
        manifest = read_archive_toml(archive, f"{archive_path}/plugin.toml", required=True)
        assert manifest is not None
        pyproject = read_archive_toml(archive, f"{archive_path}/pyproject.toml", required=False)
        lock_sha256, lock = _read_lock_preview(archive, f"{archive_path}/{LOCK_FILE_NAME}")
    before, after = installed.permissions, _permission_snapshot(manifest)
    undeclared_permission_change: _UndeclaredPermissionChange | None = None
    if before is not None and after is not None and before.declared != after.declared:
        # A manifest without declarations lets inferred permissions be granted any time.
        undeclared_permission_change = "while_in_use_only" if after.declared else "anytime_available"
    version = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
    return MarketUpgradePreview(
        current_version=current_version,
        target_version=target_version,
        permission_changes=_permission_changes(before, after),
        undeclared_permission_change=undeclared_permission_change,
        lock_changed=installed.lock_sha256 != lock_sha256,
        python_version=".".join(map(str, version)),
        excluding_python_requirement=excluding_python_requirement(lock or {}, version, pyproject),
        lock_python_check_incomplete=lock is None,
    )
