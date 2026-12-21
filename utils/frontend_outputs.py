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

"""Required frontend files shared by the launcher and standalone main server."""

from __future__ import annotations

import dataclasses
from pathlib import Path
import stat
import sys

SKIP_CHECK_ENV = "NEKO_SKIP_FRONTEND_BUNDLE_CHECK"

#: Required non-empty outputs for ``frontend/app-shell``.
APP_SHELL_REQUIRED_FILES: tuple[str, ...] = (
    "neko-pet-shell.iife.js",
    "neko-chat-shell.iife.js",
    "neko-avatar-buttons-base.iife.js",
    "neko-minimized-preview.iife.js",
    "neko-guide-core.iife.js",
    "neko-chat-sync.iife.js",
    "neko-drawing-guess.iife.js",
    "neko-visit-persona.iife.js",
    "neko-terminal-boot.iife.js",
    "neko-prompt-shared.iife.js",
    "neko-agent-hud.iife.js",
    "neko-crop-overlay.iife.js",
    "neko-screen-inspection.js",
    "neko-settings-window.iife.js",
    "neko-storage-location.iife.js",
    "init.js",
)

#: Required non-empty outputs for ``frontend/react-neko-chat``.
REACT_CHAT_REQUIRED_FILES: tuple[str, ...] = (
    "neko-chat-window.iife.js",
    "neko-chat-window.css",
)

#: Required non-empty outputs for ``frontend/plugin-manager``.
PLUGIN_MANAGER_REQUIRED_FILES: tuple[str, ...] = (
    "index.html",
)


@dataclasses.dataclass(frozen=True)
class FrontendBundleSpec:
    """Declarative build-input and dist-output contract for one frontend bundle."""

    name: str
    source_dir: str
    output_dir: str
    required_files: tuple[str, ...]
    extra_source_dirs: tuple[str, ...] = ()
    extra_source_files: tuple[str, ...] = ()
    extra_source_globs: tuple[str, ...] = ()
    template_url_prefix: str | None = None
    domain_manifest: str | None = None
    html_entrypoint: str | None = None
    html_base_url_prefix: str | None = None


FRONTEND_BUNDLE_SPECS: tuple[FrontendBundleSpec, ...] = (
    FrontendBundleSpec(
        name="app-shell",
        source_dir="frontend/app-shell",
        output_dir="static/dist/app-shell",
        required_files=APP_SHELL_REQUIRED_FILES,
        extra_source_dirs=("frontend/shared-contracts", "frontend/shared-yui-guide"),
        template_url_prefix="/static/dist/app-shell/",
        domain_manifest="frontend/app-shell/domain-sources.json",
    ),
    FrontendBundleSpec(
        name="react-neko-chat",
        source_dir="frontend/react-neko-chat",
        output_dir="static/react/neko-chat",
        required_files=REACT_CHAT_REQUIRED_FILES,
        extra_source_dirs=("frontend/shared/plugin-motifs", "frontend/shared-contracts"),
        template_url_prefix="/static/react/neko-chat/",
    ),
    FrontendBundleSpec(
        name="plugin-manager",
        source_dir="frontend/plugin-manager",
        output_dir="frontend/plugin-manager/dist",
        required_files=PLUGIN_MANAGER_REQUIRED_FILES,
        extra_source_dirs=(
            "frontend/shared/plugin-motifs",
            "frontend/shared-yui-guide",
            "plugin/sdk/hosted-ui",
            "static/assets/ui",
        ),
        extra_source_files=(
            "static/plugin-ui-sdk/display.js",
            "static/css/neko-ui.css",
            "static/neko-ui.js",
            "static/avatar/avatar-ui-icons.js",
        ),
        extra_source_globs=(
            "static/assets/tutorial/highlight/*.png",
            "static/assets/tutorial/ghost-cursor/*.png",
        ),
        html_entrypoint="index.html",
        html_base_url_prefix="/ui/",
    ),
)


# npm resolves one dependency tree for all build targets and their local
# packages. Keep this list usable during startup without Node or package I/O.
FRONTEND_WORKSPACES: tuple[str, ...] = (
    *(spec.source_dir for spec in FRONTEND_BUNDLE_SPECS),
    "frontend/shared-contracts",
    "frontend/shared-yui-guide",
)
FRONTEND_WORKSPACE_MANIFESTS: tuple[str, ...] = (
    "package.json",
    *(f"{workspace}/package.json" for workspace in FRONTEND_WORKSPACES),
)
FRONTEND_WORKSPACE_LOCKFILE = "package-lock.json"
FRONTEND_WORKSPACE_INPUTS = (*FRONTEND_WORKSPACE_MANIFESTS, FRONTEND_WORKSPACE_LOCKFILE)


@dataclasses.dataclass(frozen=True)
class BundleIssue:
    """One concrete frontend dist validation problem."""

    bundle: str
    code: str
    summary: str
    path: str = ""
    detail: str = ""


def rebuild_command_hint(platform_name: str | None = None) -> str:
    """Return the platform-appropriate frontend build script command."""
    plat = sys.platform if platform_name is None else platform_name
    return "build_frontend.bat" if plat == "win32" else "./build_frontend.sh"


def has_frontend_workspace(root: Path) -> bool:
    """Recognize the root install layout, including an incomplete checkout."""
    return (root / "frontend").is_dir() and (
        (root / "package.json").is_file() or (root / FRONTEND_WORKSPACE_LOCKFILE).is_file()
    )


def has_source_frontend_layout(root: Path) -> bool:
    """True when ``root`` looks like a source checkout with frontend sources or templates."""
    if (root / "templates").is_dir():
        return True
    return any((root / spec.source_dir).is_dir() for spec in FRONTEND_BUNDLE_SPECS)


def file_size_or_error(
    path: Path,
    *,
    check_readable: bool = False,
) -> tuple[int | None, OSError | None]:
    """Return ``(st_size, None)`` for a regular file, optionally verifying openability."""
    try:
        st = path.stat()
    except OSError as exc:
        return None, exc
    if not stat.S_ISREG(st.st_mode):
        return None, None
    if check_readable:
        try:
            with path.open("rb"):
                pass
        except OSError as exc:
            return None, exc
    return st.st_size, None


def required_file_issues(root: Path, spec: FrontendBundleSpec) -> list[BundleIssue]:
    """Verify every required dist file for ``spec`` exists and is non-empty."""
    issues: list[BundleIssue] = []
    output_dir = root / spec.output_dir
    for filename in spec.required_files:
        rel_path = f"{spec.output_dir}/{filename}"
        target = output_dir / filename
        size, stat_err = file_size_or_error(target, check_readable=True)
        if size is None:
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="missing_output",
                    path=rel_path,
                    summary=(
                        f"{spec.name} dist output unreadable: {rel_path}"
                        if stat_err is not None and not isinstance(stat_err, FileNotFoundError)
                        else f"{spec.name} missing required dist output: {rel_path}"
                    ),
                    detail=(
                        str(stat_err)
                        if stat_err is not None and not isinstance(stat_err, FileNotFoundError)
                        else ""
                    ),
                )
            )
            continue
        if size == 0:
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="empty_output",
                    path=rel_path,
                    summary=f"{spec.name} dist output is empty (0 bytes): {rel_path}",
                )
            )
    return issues
