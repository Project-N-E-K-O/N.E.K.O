"""Compare the declared metadata of an installed plugin and a verified Market archive."""

from __future__ import annotations

import stat
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from plugin.core.permission_declarations import PermissionDeclaration, parse_permission_declarations
from plugin.neko_plugin_cli.core.archive_utils import (
    MAX_ARCHIVE_TOML_BYTES,
    load_toml_from_bytes,
    read_archive_member_limited,
    read_archive_toml,
)
from plugin.neko_plugin_cli.core.lock_pack_checks import excluding_python_requirement
from plugin.neko_plugin_cli.core.uv_lock_install import LOCK_FILE_NAME


class PermissionChange(BaseModel):
    id: str
    change: Literal["added", "removed", "changed"]


class MarketUpgradePreview(BaseModel):
    current_version: str
    target_version: str
    permission_changes: list[PermissionChange] | None
    lock_changed: bool
    python_version: str
    excluding_python_requirement: str | None


@dataclass(frozen=True)
class InstalledUpgradeInputs:
    manifest: bytes | None
    lock: bytes | None

    @classmethod
    def read(cls, plugin_dir: Path) -> InstalledUpgradeInputs:
        return cls(
            manifest=_read_installed_file(plugin_dir / "plugin.toml"),
            lock=_read_installed_file(plugin_dir / LOCK_FILE_NAME),
        )


def _read_installed_file(path: Path) -> bytes | None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_ARCHIVE_TOML_BYTES:
        raise ValueError(f"Cannot preview local {path.name}")
    with path.open("rb") as handle:
        raw = handle.read(MAX_ARCHIVE_TOML_BYTES + 1)
    if len(raw) > MAX_ARCHIVE_TOML_BYTES:
        raise ValueError(f"Cannot preview local {path.name}")
    return raw


def _declared_permissions(
    manifest: dict[str, object],
) -> dict[str, PermissionDeclaration] | None:
    declarations, issues = parse_permission_declarations(manifest)
    if any(issue.severity == "error" for issue in issues):
        return None
    return declarations.items


def _permission_changes(
    installed: bytes | None, candidate: dict[str, object],
) -> list[PermissionChange] | None:
    if installed is None:
        return None
    try:
        before = _declared_permissions(load_toml_from_bytes(installed, source_name="plugin.toml"))
    except ValueError:
        return None
    after = _declared_permissions(candidate)
    if before is None or after is None:
        return None
    changes = [
        PermissionChange(id=permission, change="added")
        for permission in after.keys() - before.keys()
    ] + [
        PermissionChange(id=permission, change="removed")
        for permission in before.keys() - after.keys()
    ]
    for permission in before.keys() & after.keys():
        old, new = before[permission], after[permission]
        if (old.level, old.background, set(old.hosts)) != (new.level, new.background, set(new.hosts)):
            changes.append(PermissionChange(id=permission, change="changed"))
    return sorted(changes, key=lambda item: item.id)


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
        lock_file = f"{archive_path}/{LOCK_FILE_NAME}"
        lock_bytes = read_archive_member_limited(
            archive, lock_file, required=False, max_bytes=MAX_ARCHIVE_TOML_BYTES,
        )
    lock = load_toml_from_bytes(lock_bytes, source_name=lock_file) if lock_bytes is not None else {}
    version = (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
    return MarketUpgradePreview(
        current_version=current_version,
        target_version=target_version,
        permission_changes=_permission_changes(installed.manifest, manifest),
        lock_changed=installed.lock != lock_bytes,
        python_version=".".join(map(str, version)),
        excluding_python_requirement=excluding_python_requirement(lock, version, pyproject),
    )
