"""Bound confirmation evidence for replacing a manually maintained plugin."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any

from plugin.server.application.install_source.models import LockEntry
from plugin.utils.long_path import to_long_path

ManualTakeoverRecord = LockEntry | Mapping[str, Any]


def _field(entry: ManualTakeoverRecord, name: str, default: Any = "") -> Any:
    if isinstance(entry, Mapping):
        return entry.get(name, default)
    return getattr(entry, name, default)


def is_manual_takeover_entry(entry: ManualTakeoverRecord | None) -> bool:
    """Return whether ``entry`` is the active manual user candidate."""
    if entry is None:
        return False
    return bool(
        not bool(_field(entry, "removed", False))
        and _field(entry, "root_id", "") == "user"
        and _field(entry, "channel", "") == "manual"
    )


def manual_takeover_snapshot_sha256(
    *,
    entry: ManualTakeoverRecord,
    target_dir: Path,
) -> str:
    """Fingerprint exact ownership plus all on-disk content being replaced."""
    directory_name = (
        _field(entry, "directory_name", None)
        if not isinstance(entry, Mapping)
        else entry.get("directory_name", entry.get("rel_code_path", ""))
    )
    evidence = {
        "root_id": _field(entry, "root_id", ""),
        "channel": _field(entry, "channel", ""),
        "directory_name": directory_name or "",
        "plugin_id": _field(entry, "plugin_id", ""),
        "updated_at": _field(entry, "updated_at", ""),
        "removed": bool(_field(entry, "removed", False)),
        "content_sha256": _replaceable_content_sha256(target_dir),
    }
    encoded = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def local_manual_takeover_confirmation_token(
    *,
    package_path: Path,
    target_dir: Path,
    entry: ManualTakeoverRecord,
    snapshot_sha256: str | None = None,
) -> str:
    """Bind a local-package confirmation to package, target and ownership."""
    digest = hashlib.sha256()
    with open(to_long_path(package_path), "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    for value in (
        str(target_dir.resolve()),
        snapshot_sha256
        or manual_takeover_snapshot_sha256(entry=entry, target_dir=target_dir),
    ):
        digest.update(b"\0")
        digest.update(value.encode("utf-8"))
    return digest.hexdigest()


def _replaceable_content_sha256(target_dir: Path) -> str:
    digest = hashlib.sha256()
    root = target_dir.resolve()
    if not os.path.isdir(to_long_path(root)):
        raise FileNotFoundError(root)

    def visit(directory: Path, relative_parent: Path) -> None:
        with os.scandir(to_long_path(directory)) as scanner:
            entries = sorted(
                scanner,
                key=lambda item: (item.name.casefold(), item.name),
            )
        for item in entries:
            relative_path = relative_parent / item.name
            metadata = item.stat(follow_symlinks=False)
            file_attributes = getattr(metadata, "st_file_attributes", 0)
            reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            is_link = item.is_symlink() or bool(file_attributes & reparse_attribute)

            digest.update(b"\0path\0")
            digest.update(relative_path.as_posix().encode("utf-8"))
            if is_link:
                digest.update(b"\0link\0")
                try:
                    target = os.readlink(item.path)
                except OSError:
                    target = (
                        f"{metadata.st_mode}:{metadata.st_size}:{metadata.st_mtime_ns}"
                    )
                digest.update(str(target).encode("utf-8"))
            elif item.is_dir(follow_symlinks=False):
                digest.update(b"\0dir")
                visit(directory / item.name, relative_path)
            elif item.is_file(follow_symlinks=False):
                digest.update(b"\0file\0")
                with open(to_long_path(directory / item.name), "rb") as handle:
                    for chunk in iter(lambda: handle.read(65536), b""):
                        digest.update(chunk)
            else:
                digest.update(
                    f"\0special\0{metadata.st_mode}:{metadata.st_size}".encode("utf-8")
                )

    visit(root, Path())
    return digest.hexdigest()
