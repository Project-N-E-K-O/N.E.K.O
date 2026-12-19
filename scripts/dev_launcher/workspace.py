"""Resolve this checkout's npm workspace and its installed build dependencies."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path

from utils.frontend_outputs import (
    FRONTEND_WORKSPACE_INPUTS,
    FRONTEND_WORKSPACE_LOCKFILE,
    FRONTEND_WORKSPACE_MANIFESTS,
    FRONTEND_WORKSPACES,
    has_frontend_workspace,
)

# LaunchState already uses repository-relative paths for outstanding installs.
WORKSPACE_ROOT = "."


def install_project(repo: Path, relative: str) -> str:
    """Map all workspace packages to one durable npm install obligation."""
    if relative in FRONTEND_WORKSPACES and has_frontend_workspace(repo):
        return WORKSPACE_ROOT
    return relative


def workspace_root(directory: Path) -> Path | None:
    if directory.parent.name == "frontend" and f"frontend/{directory.name}" in FRONTEND_WORKSPACES:
        directory = directory.parent.parent
    return directory if has_frontend_workspace(directory) else None


def workspace_inputs_changed(paths: Sequence[str]) -> bool:
    # Removing the old member lockfiles also invalidates the pre-workspace tree.
    return any(
        path in FRONTEND_WORKSPACE_INPUTS
        or (path.endswith("/package-lock.json") and path.rsplit("/", 1)[0] in FRONTEND_WORKSPACES)
        for path in paths
    )


def _object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return value


def _dependency_ready(repo: Path, directory: Path, name: str, packages: dict) -> bool:
    # Do not reach outside the checkout via an invalid dependency key.
    parts = name.split("/")
    if len(parts) != (2 if name.startswith("@") else 1) or any(
        part in ("", ".", "..") or "\\" in part or ":" in part for part in parts
    ):
        return False
    # Match Node's nearest package, including a nested version when two
    # workspaces use different Vite majors. A stale nearer copy shadows a hoist.
    while True:
        modules = directory / "node_modules"
        package = modules / name
        locked = packages.get(package.relative_to(repo).as_posix())
        if locked is not None or package.is_dir():
            if not isinstance(locked, dict):
                return False
            if locked.get("link"):
                target = locked.get("resolved")
                return target in FRONTEND_WORKSPACES and package.samefile(repo / target)
            installed = _object(package / "package.json")
            if not locked.get("version") or installed.get("version") != locked["version"]:
                return False
            executable = {"vite": "vite", "typescript": "tsc"}.get(name)
            if executable:
                shim = executable + (".cmd" if os.name == "nt" else "")
                return (modules / ".bin" / shim).is_file()
            return True
        if directory == repo:
            return False
        directory = directory.parent


def workspace_dependencies_ready(repo: Path) -> bool:
    """Check direct dependencies against the root lock, including local links."""
    if not (repo / "node_modules").is_dir():
        return False
    try:
        packages = _object(repo / FRONTEND_WORKSPACE_LOCKFILE)["packages"]
        if not isinstance(packages, dict):
            return False
        for relative in FRONTEND_WORKSPACE_MANIFESTS:
            path = repo / relative
            manifest = _object(path)
            lock_key = "" if path.parent == repo else path.parent.relative_to(repo).as_posix()
            locked = packages[lock_key]
            if not isinstance(locked, dict):
                return False
            if not lock_key:
                members = manifest.get("workspaces")
                if (
                    not isinstance(members, list)
                    or members != locked.get("workspaces")
                    or len(members) != len(FRONTEND_WORKSPACES)
                    or any(member not in members for member in FRONTEND_WORKSPACES)
                ):
                    return False
            elif (
                # npm omits a member's name in the lock when it matches its directory.
                manifest.get("name") != locked.get("name", path.parent.name)
                or manifest.get("version") != locked.get("version")
            ):
                return False
            for field in ("dependencies", "devDependencies"):
                dependencies = manifest.get(field, {})
                if not isinstance(dependencies, dict) or dependencies != locked.get(field, {}):
                    return False
                if not all(_dependency_ready(repo, path.parent, name, packages) for name in dependencies):
                    return False
    except (KeyError, OSError, ValueError):
        return False
    return True
