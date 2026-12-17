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

"""Validate production frontend dist bundles for source-mode launchers.

Covers all three frontend build pipelines symmetrically:

* ``app-shell`` (``frontend/app-shell`` -> ``static/dist/app-shell``)
* ``react-neko-chat`` (``frontend/react-neko-chat`` -> ``static/react/neko-chat``)
* ``plugin-manager`` (``frontend/plugin-manager`` -> ``frontend/plugin-manager/dist``)

Checks required non-empty dist files, source-to-dist mtime freshness, and
template / ``domain-sources.json`` / built IIFE domain-registration consistency.
Frozen packaged distributions (Nuitka / PyInstaller) do not ship frontend source
trees and are unconditionally exempted when ``is_frozen=True``.
"""

from __future__ import annotations

import dataclasses
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from collections.abc import Iterable, Mapping, Sequence

#: Required non-empty outputs for ``frontend/app-shell``.
APP_SHELL_REQUIRED_FILES: tuple[str, ...] = (
    "neko-pet-shell.iife.js",
    "neko-chat-shell.iife.js",
    "neko-avatar-buttons-base.iife.js",
    "neko-minimized-preview.iife.js",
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

#: Issue codes indicating missing or empty dist artifacts.
MISSING_ISSUE_CODES: frozenset[str] = frozenset({
    "missing_output",
    "empty_output",
})

#: Issue codes indicating source inputs are newer than built dist outputs.
STALE_ISSUE_CODES: frozenset[str] = frozenset({
    "stale_bundle",
})

#: Issue codes indicating template / manifest / bundle contract incompatibility.
CONTRACT_ISSUE_CODES: frozenset[str] = frozenset({
    "manifest_missing",
    "manifest_invalid",
    "manifest_bundle_missing",
    "manifest_domain_missing_in_bundle",
    "template_asset_missing",
    "template_domain_undeclared",
    "template_missing_shell_bundle",
    "template_domain_missing_in_bundle",
})

#: Contract issue codes caused purely by source-authored template or manifest files
#: (rebuilding dist bundles cannot resolve these).
SOURCE_CONTRACT_ISSUE_CODES: frozenset[str] = frozenset({
    "manifest_missing",
    "manifest_invalid",
    "template_domain_undeclared",
    "template_missing_shell_bundle",
})

#: Directory names excluded when walking frontend source trees for mtime freshness.
_IGNORED_SOURCE_DIRS: frozenset[str] = frozenset({
    "node_modules",
    "dist",
    ".vite",
    ".cache",
    "coverage",
    "playwright-report",
    "test-results",
    "__pycache__",
    ".git",
    "tests",
    "__tests__",
    "e2e",
    "test",
})

#: Exact filenames excluded from source mtime freshness checks.
_IGNORED_SOURCE_FILENAMES: frozenset[str] = frozenset({
    ".ds_store",
    "thumbs.db",
    ".gitignore",
    ".editorconfig",
    ".gitattributes",
    ".prettierrc",
    ".prettierrc.json",
    "eslint.config.ts",
    "eslint.config.js",
    "eslint.config.mjs",
    "playwright.config.ts",
    "playwright.boot.config.ts",
    "tsconfig.tsbuildinfo",
    ".eslintcache",
    ".stylelintcache",
    ".prettiercache",
})

#: Environment files loaded by Vite production builds (``vite build``).
#: Other ``.env*`` files (e.g. ``.env.example``, ``.env.development``, ``.env.test``)
#: do not affect production dist bundles and remain ignored.
_PRODUCTION_ENV_FILENAMES: frozenset[str] = frozenset({
    ".env",
    ".env.local",
    ".env.production",
    ".env.production.local",
})

#: Test/doc file suffixes excluded from source mtime freshness checks.
_IGNORED_SOURCE_SUFFIXES: tuple[str, ...] = (
    ".md",
    ".log",
    ".tsbuildinfo",
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".test.mjs",
    ".test.cjs",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
    ".spec.jsx",
    ".spec.mjs",
    ".spec.cjs",
)

#: Environment variables for runtime launcher preflight control.
SKIP_CHECK_ENV = "NEKO_SKIP_FRONTEND_BUNDLE_CHECK"
STRICT_CHECK_ENV = "NEKO_STRICT_FRONTEND_BUNDLES"
DEV_BUNDLES_ENV = "NEKO_FRONTEND_DEV_BUNDLES"

_REGISTER_DOMAIN_CALL_RE = re.compile(
    r"(?:\??\.registerDomain|\??\.\[\s*['\"]registerDomain['\"]\s*\]|\[\s*['\"]registerDomain['\"]\s*\])"
    r"(?:\?\.)?\s*\(\s*"
    r"(?:"
    r"(?P<quote>['\"`])(?P<literal>[^'\"`\\\r\n]+)(?P=quote)"
    r"|(?P<obj>[A-Za-z_$][\w$]*)\.(?P<prop>[A-Za-z_$][\w$]*)"
    r"|(?P<ident>[A-Za-z_$][\w$]*)"
    r")\s*,"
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
        extra_source_dirs=("frontend/shared-contracts",),
        template_url_prefix="/static/dist/app-shell/",
        domain_manifest="frontend/app-shell/domain-sources.json",
    ),
    FrontendBundleSpec(
        name="react-neko-chat",
        source_dir="frontend/react-neko-chat",
        output_dir="static/react/neko-chat",
        required_files=REACT_CHAT_REQUIRED_FILES,
        extra_source_dirs=("frontend/shared/plugin-motifs",),
        template_url_prefix="/static/react/neko-chat/",
    ),
    FrontendBundleSpec(
        name="plugin-manager",
        source_dir="frontend/plugin-manager",
        output_dir="frontend/plugin-manager/dist",
        required_files=PLUGIN_MANAGER_REQUIRED_FILES,
        extra_source_dirs=(
            "frontend/shared/plugin-motifs",
            "static/assets/ui",
        ),
        extra_source_files=(
            "static/plugin-ui-sdk/display.js",
            "static/css/neko-ui.css",
            "static/neko-ui.js",
        ),
        extra_source_globs=(
            "static/assets/tutorial/highlight/*.png",
            "static/assets/tutorial/ghost-cursor/*.png",
        ),
        html_entrypoint="index.html",
        html_base_url_prefix="/ui/",
    ),
)

BUNDLE_SPECS_BY_NAME: dict[str, FrontendBundleSpec] = {
    spec.name: spec for spec in FRONTEND_BUNDLE_SPECS
}

BUNDLE_NAMES: tuple[str, ...] = tuple(spec.name for spec in FRONTEND_BUNDLE_SPECS)

__all__ = (
    "APP_SHELL_REQUIRED_FILES",
    "REACT_CHAT_REQUIRED_FILES",
    "PLUGIN_MANAGER_REQUIRED_FILES",
    "MISSING_ISSUE_CODES",
    "STALE_ISSUE_CODES",
    "CONTRACT_ISSUE_CODES",
    "SOURCE_CONTRACT_ISSUE_CODES",
    "SKIP_CHECK_ENV",
    "STRICT_CHECK_ENV",
    "DEV_BUNDLES_ENV",
    "FrontendBundleSpec",
    "FRONTEND_BUNDLE_SPECS",
    "BUNDLE_SPECS_BY_NAME",
    "BUNDLE_NAMES",
    "BundleIssue",
    "BundleValidationReport",
    "rebuild_command_hint",
    "bundle_names_for_projects",
    "parse_dev_bundles_env",
    "has_source_frontend_layout",
    "bundle_outputs_missing",
    "validate_frontend_bundles",
    "bundle_output_mtimes",
    "find_unrefreshed_stale_bundles",
    "format_bundle_issues",
    "format_launcher_warning_banner",
)


@dataclasses.dataclass(frozen=True)
class BundleIssue:
    """One concrete frontend dist validation problem."""

    bundle: str
    code: str
    summary: str
    path: str = ""
    detail: str = ""


@dataclasses.dataclass(frozen=True)
class BundleValidationReport:
    """Structured result of validating frontend dist bundles."""

    root: Path
    issues: tuple[BundleIssue, ...] = ()
    checked_bundles: tuple[str, ...] = ()
    skipped: bool = False
    skip_reason: str = ""
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return len(self.issues) == 0

    @property
    def has_missing_outputs(self) -> bool:
        return any(issue.code in MISSING_ISSUE_CODES for issue in self.issues)

    @property
    def has_stale_bundles(self) -> bool:
        return any(issue.code in STALE_ISSUE_CODES for issue in self.issues)

    @property
    def has_contract_mismatches(self) -> bool:
        return any(issue.code in CONTRACT_ISSUE_CODES for issue in self.issues)


@dataclasses.dataclass(frozen=True)
class _ParsedAssetRef:
    tag: str
    url: str
    init_domains: tuple[str, ...] = ()


class _HtmlAssetParser(HTMLParser):
    """Extract script/link asset URLs and ``data-init-domain`` slots in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[_ParsedAssetRef] = []
        self.has_document_shell: bool = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in {"html", "head", "body"}:
            self.has_document_shell = True
            return
        if tag_lower not in {"script", "link"}:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_lower == "script":
            src = attr_map.get("src", "").strip()
            raw_domains = attr_map.get("data-init-domain", "").strip()
            domains = tuple(
                part.strip() for part in raw_domains.split(",") if part.strip()
            )
            if src or domains:
                self.refs.append(_ParsedAssetRef(tag="script", url=src, init_domains=domains))
        elif tag_lower == "link":
            href = attr_map.get("href", "").strip()
            if href:
                self.refs.append(_ParsedAssetRef(tag="link", url=href))


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def rebuild_command_hint(platform_name: str | None = None) -> str:
    """Return the platform-appropriate frontend build script command."""
    plat = sys.platform if platform_name is None else platform_name
    return "build_frontend.bat" if plat == "win32" else "./build_frontend.sh"


def bundle_names_for_projects(project_paths: Sequence[str]) -> tuple[str, ...]:
    """Map project names or repo-relative paths (e.g. ``frontend/plugin-manager``) to bundle names."""
    names: list[str] = []
    seen: set[str] = set()
    for raw in project_paths:
        normalized = raw.replace("\\", "/").strip().strip("/")
        candidate = normalized.rsplit("/", 1)[-1]
        if candidate in BUNDLE_SPECS_BY_NAME and candidate not in seen:
            seen.add(candidate)
            names.append(candidate)
    return tuple(names)


def parse_dev_bundles_env(raw: str | None) -> tuple[str, ...]:
    """Parse a comma-separated list of Vite-served bundle names from the environment."""
    if not raw:
        return ()
    parsed: list[str] = []
    seen: set[str] = set()
    for item in raw.split(","):
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        parsed.append(name)
    return tuple(parsed)


def _file_size_or_error(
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


def _safe_is_file(path: Path) -> bool:
    """Return True when ``path`` is a regular file, swallowing ``OSError``."""
    size, _ = _file_size_or_error(path)
    return size is not None


def has_source_frontend_layout(root: Path) -> bool:
    """True when ``root`` looks like a source checkout with frontend sources or templates."""
    if (root / "templates").is_dir():
        return True
    return any((root / spec.source_dir).is_dir() for spec in FRONTEND_BUNDLE_SPECS)


def _strip_url_query_and_fragment(url: str) -> str:
    no_fragment = url.split("#", 1)[0]
    return no_fragment.split("?", 1)[0].strip()


def _has_template_expression(text: str) -> bool:
    return "{{" in text or "{%" in text or "}}" in text or "%}" in text


def _safe_resolve_under(base: Path, relative_posix: str) -> Path | None:
    """Resolve ``relative_posix`` under ``base``; return None if invalid or escaping ``base``."""
    cleaned = relative_posix.replace("\\", "/").strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or cleaned.startswith("/")
        or re.match(r"^[A-Za-z]:", cleaned)
    ):
        return None
    try:
        base_resolved = base.resolve()
        candidate = (base_resolved / cleaned).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if not candidate.is_relative_to(base_resolved):
        return None
    return candidate


def _rel_posix(root: Path, target: Path) -> str:
    try:
        return target.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError, RuntimeError):
        return target.as_posix()


def _is_ignored_source_file(filename: str) -> bool:
    lowered = filename.lower()
    if lowered in _IGNORED_SOURCE_FILENAMES:
        return True
    if lowered.startswith(".env"):
        return lowered not in _PRODUCTION_ENV_FILENAMES
    return lowered.endswith(_IGNORED_SOURCE_SUFFIXES)


def _iter_bundle_source_files(
    root: Path,
    spec: FrontendBundleSpec,
    extra_manifest_sources: Sequence[str] = (),
) -> Iterable[Path]:
    """Yield build-affecting source files for ``spec``."""
    try:
        output_resolved: Path | None = (root / spec.output_dir).resolve()
    except (OSError, ValueError, RuntimeError):
        output_resolved = None
    seen: set[Path] = set()

    for rel_dir in (spec.source_dir, *spec.extra_source_dirs):
        base_dir = root / rel_dir
        if not base_dir.is_dir():
            continue
        for current_root, dirnames, filenames in os.walk(base_dir):
            current_path = Path(current_root)
            kept_dirs: list[str] = []
            for dirname in dirnames:
                lowered_dir = dirname.lower()
                if lowered_dir in _IGNORED_SOURCE_DIRS or lowered_dir.endswith(".cache"):
                    continue
                child = current_path / dirname
                try:
                    if output_resolved is not None and child.resolve() == output_resolved:
                        continue
                except (OSError, ValueError, RuntimeError):
                    continue
                kept_dirs.append(dirname)
            dirnames[:] = kept_dirs
            for filename in filenames:
                if _is_ignored_source_file(filename):
                    continue
                file_path = current_path / filename
                try:
                    resolved = file_path.resolve()
                except (OSError, ValueError, RuntimeError):
                    continue
                if resolved in seen:
                    continue
                seen.add(resolved)
                yield file_path

    for rel_file in (*spec.extra_source_files, *extra_manifest_sources):
        resolved_file = _safe_resolve_under(root, rel_file)
        if resolved_file is None or not _safe_is_file(resolved_file):
            continue
        if resolved_file not in seen:
            seen.add(resolved_file)
            yield resolved_file

    for pattern in spec.extra_source_globs:
        for matched in root.glob(pattern):
            if not _safe_is_file(matched):
                continue
            try:
                resolved = matched.resolve()
            except (OSError, ValueError, RuntimeError):
                continue
            if resolved not in seen:
                seen.add(resolved)
                yield matched


def _check_html_entrypoint_assets(
    root: Path,
    spec: FrontendBundleSpec,
    entrypoint_path: Path,
) -> list[BundleIssue]:
    """Verify assets referenced under ``spec.html_base_url_prefix`` in an HTML dist entrypoint."""
    prefix = spec.html_base_url_prefix
    if not prefix:
        return []
    try:
        html_text = entrypoint_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [
            BundleIssue(
                bundle=spec.name,
                code="missing_output",
                path=f"{spec.output_dir}/{spec.html_entrypoint}",
                summary=f"{spec.name} entrypoint unreadable: {spec.output_dir}/{spec.html_entrypoint}",
                detail=str(exc),
            )
        ]

    parser = _HtmlAssetParser()
    parser.feed(html_text)
    parser.close()

    output_dir = root / spec.output_dir
    issues: list[BundleIssue] = []
    seen_rel: set[str] = set()
    for ref in parser.refs:
        cleaned_url = _strip_url_query_and_fragment(ref.url)
        if not cleaned_url or not cleaned_url.startswith(prefix):
            continue
        rel_asset = cleaned_url[len(prefix):].lstrip("/")
        if not rel_asset or _has_template_expression(rel_asset) or rel_asset in seen_rel:
            continue
        seen_rel.add(rel_asset)
        target = _safe_resolve_under(output_dir, rel_asset)
        asset_rel_display = f"{spec.output_dir}/{rel_asset}"
        size, stat_err = (
            _file_size_or_error(target, check_readable=True)
            if target is not None
            else (None, None)
        )
        if size is None:
            is_unreadable = stat_err is not None and not isinstance(stat_err, FileNotFoundError)
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="missing_output",
                    path=asset_rel_display,
                    summary=(
                        f"{spec.name} entrypoint references unreadable dist asset: {asset_rel_display}"
                        if is_unreadable
                        else f"{spec.name} entrypoint references missing dist asset: {asset_rel_display}"
                    ),
                    detail=(
                        f"Referenced by {spec.output_dir}/{spec.html_entrypoint} ({stat_err})"
                        if stat_err is not None
                        else f"Referenced by {spec.output_dir}/{spec.html_entrypoint}"
                    ),
                )
            )
            continue
        if size == 0:
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="empty_output",
                    path=asset_rel_display,
                    summary=f"{spec.name} entrypoint references empty dist asset: {asset_rel_display}",
                    detail=f"Referenced by {spec.output_dir}/{spec.html_entrypoint}",
                )
            )
    return issues


def _check_spec_required_outputs(root: Path, spec: FrontendBundleSpec) -> list[BundleIssue]:
    """Verify every required dist file for ``spec`` exists and is non-empty."""
    issues: list[BundleIssue] = []
    output_dir = root / spec.output_dir
    for filename in spec.required_files:
        rel_path = f"{spec.output_dir}/{filename}"
        target = output_dir / filename
        size, stat_err = _file_size_or_error(target, check_readable=True)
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

    if spec.html_entrypoint and not issues:
        entrypoint = output_dir / spec.html_entrypoint
        if _safe_is_file(entrypoint):
            issues.extend(_check_html_entrypoint_assets(root, spec, entrypoint))

    return issues


def bundle_outputs_missing(
    root: Path,
    *,
    exclude_bundles: Sequence[str] = (),
) -> bool:
    """True when any required dist file (or entrypoint asset) is missing or empty."""
    excluded = set(exclude_bundles)
    for spec in FRONTEND_BUNDLE_SPECS:
        if spec.name in excluded:
            continue
        if _check_spec_required_outputs(root, spec):
            return True
    return False


def _required_output_mtimes_ns(root: Path, spec: FrontendBundleSpec) -> dict[str, int]:
    """Return ``{rel_path: mtime_ns}`` for each existing non-empty required output of ``spec``."""
    output_dir = root / spec.output_dir
    mtimes: dict[str, int] = {}
    for filename in spec.required_files:
        target = output_dir / filename
        try:
            st = target.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size == 0:
            continue
        mtimes[f"{spec.output_dir}/{filename}"] = st.st_mtime_ns
    return mtimes


def _oldest_required_output_mtime_ns(root: Path, spec: FrontendBundleSpec) -> tuple[int, str] | None:
    """Return ``(oldest_mtime_ns, rel_path)`` across existing required outputs for ``spec``."""
    mtimes = _required_output_mtimes_ns(root, spec)
    if not mtimes:
        return None
    rel_path, mtime_ns = min(mtimes.items(), key=lambda item: item[1])
    return (mtime_ns, rel_path)


def _source_mtime_bounds_ns(
    root: Path,
    spec: FrontendBundleSpec,
    *,
    clock_now_ns: int,
    extra_manifest_sources: Sequence[str] = (),
) -> tuple[tuple[int, str] | None, tuple[int, str] | None]:
    """Return ``(newest_non_future, newest_future)`` ``(mtime_ns, rel_path)`` pairs.

    Splitting non-future sources (``mtime_ns <= clock_now_ns``) from future-clock
    sources (``mtime_ns > clock_now_ns``) prevents a single future-timestamped
    file from masking a normal non-future source modification whose dist outputs
    were left unrefreshed.
    """
    newest_non_future: tuple[int, str] | None = None
    newest_future: tuple[int, str] | None = None
    for path in _iter_bundle_source_files(root, spec, extra_manifest_sources=extra_manifest_sources):
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        if mtime_ns > clock_now_ns:
            if newest_future is None or mtime_ns > newest_future[0]:
                newest_future = (mtime_ns, _rel_posix(root, path))
        else:
            if newest_non_future is None or mtime_ns > newest_non_future[0]:
                newest_non_future = (mtime_ns, _rel_posix(root, path))
    return newest_non_future, newest_future


def _bundle_registers_domain(bundle_text: str, domain: str) -> bool:
    """Return True when built JS bundle text registers ``domain`` via ``registerDomain``."""
    for match in _REGISTER_DOMAIN_CALL_RE.finditer(bundle_text):
        literal = match.group("literal")
        if literal is not None:
            if literal == domain:
                return True
            continue

        ident = match.group("ident")
        if ident is not None:
            assign_re = re.compile(
                rf"(?:^|[\s,;({{]){re.escape(ident)}\s*=\s*(?P<q>['\"`])(?P<val>[^'\"`\\\r\n]+)(?P=q)(?=$|[\s,;)}}\]])"
            )
            prefix_text = bundle_text[: match.start()]
            preceding = list(assign_re.finditer(prefix_text))
            if preceding:
                if preceding[-1].group("val") == domain:
                    return True
                continue
            # Fallback for hoisted `var ident = "..."` declared after the call site.
            for hoisted in assign_re.finditer(bundle_text, match.end()):
                if hoisted.group("val") == domain:
                    return True
            continue

        prop = match.group("prop")
        if prop is not None:
            prop_re = re.compile(
                rf"(?:^|[\s,{{])(?:['\"])?{re.escape(prop)}(?:['\"])?\s*:\s*(?P<q>['\"`])(?P<val>[^'\"`\\\r\n]+)(?P=q)(?=$|[\s,;}}])"
            )
            prefix_text = bundle_text[: match.start()]
            preceding_props = list(prop_re.finditer(prefix_text))
            if preceding_props and preceding_props[-1].group("val") == domain:
                return True
            if not preceding_props:
                for later in prop_re.finditer(bundle_text, match.end()):
                    if later.group("val") == domain:
                        return True
    return False


def _read_text_cached(path: Path, cache: dict[Path, str]) -> str | None:
    try:
        resolved = path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if resolved in cache:
        return cache[resolved]
    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError, RuntimeError):
        return None
    cache[resolved] = text
    return text


def _extract_manifest_bundle_paths(entry: dict[str, object]) -> list[str] | None:
    """Return declared bundle path(s) from a manifest entry, or None when malformed."""
    bundles: list[str] = []
    raw_single = entry.get("bundle")
    if raw_single is not None:
        if not isinstance(raw_single, str) or not raw_single.strip():
            return None
        bundles.append(raw_single.strip())
    raw_multi = entry.get("bundles")
    if raw_multi is not None:
        if not isinstance(raw_multi, list) or not raw_multi or not all(
            isinstance(item, str) and item.strip() for item in raw_multi
        ):
            return None
        bundles.extend(item.strip() for item in raw_multi)
    if not bundles:
        return None
    return list(dict.fromkeys(bundles))


def _load_and_validate_app_shell_manifest(
    root: Path,
    spec: FrontendBundleSpec,
    bundle_text_cache: dict[Path, str],
) -> tuple[dict[str, object] | None, list[str], list[BundleIssue]]:
    """Parse ``frontend/app-shell/domain-sources.json`` and verify its declared bundles.

    Returns ``(parsed_domains_map_or_None, extra_source_paths, issues)``.
    ``parsed_domains_map_or_None`` is ``None`` when the manifest file does not exist
    or could not be parsed cleanly.
    """
    if not spec.domain_manifest:
        return None, [], []
    manifest_path = root / spec.domain_manifest
    if not _safe_is_file(manifest_path):
        return None, [], []

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, [], [
            BundleIssue(
                bundle=spec.name,
                code="manifest_invalid",
                path=spec.domain_manifest,
                summary=f"{spec.name} domain manifest is unreadable or invalid JSON: {spec.domain_manifest}",
                detail=str(exc),
            )
        ]

    if not isinstance(raw, dict):
        return None, [], [
            BundleIssue(
                bundle=spec.name,
                code="manifest_invalid",
                path=spec.domain_manifest,
                summary=f"{spec.name} domain manifest must be a JSON object: {spec.domain_manifest}",
            )
        ]

    version = raw.get("version")
    if isinstance(version, bool) or not isinstance(version, (int, float)) or version != 1:
        return None, [], [
            BundleIssue(
                bundle=spec.name,
                code="manifest_invalid",
                path=spec.domain_manifest,
                summary=(
                    f"{spec.name} domain manifest has unsupported 'version' "
                    f"(expected 1): {spec.domain_manifest}"
                ),
            )
        ]

    directories = raw.get("directories")
    files = raw.get("files")
    if not isinstance(directories, dict) or not isinstance(files, dict):
        return None, [], [
            BundleIssue(
                bundle=spec.name,
                code="manifest_invalid",
                path=spec.domain_manifest,
                summary=(
                    f"{spec.name} domain manifest requires object mappings for "
                    f"'directories' and 'files': {spec.domain_manifest}"
                ),
            )
        ]

    if "domains" not in raw:
        domains: dict[str, object] = {}
    else:
        raw_domains = raw["domains"]
        if not isinstance(raw_domains, dict):
            return None, [], [
                BundleIssue(
                    bundle=spec.name,
                    code="manifest_invalid",
                    path=spec.domain_manifest,
                    summary=f"{spec.name} domain manifest 'domains' must be an object: {spec.domain_manifest}",
                )
            ]
        domains = raw_domains

    issues: list[BundleIssue] = []
    extra_sources: list[str] = []

    def _validate_declared_domain(domain_name: str, entry: object, context: str) -> None:
        if not isinstance(entry, dict):
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="manifest_invalid",
                    path=spec.domain_manifest or "",
                    summary=f"{spec.name} manifest entry '{context}' must be an object",
                )
            )
            return
        bundle_paths = _extract_manifest_bundle_paths(entry)
        if bundle_paths is None:
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="manifest_invalid",
                    path=spec.domain_manifest or "",
                    summary=f"{spec.name} manifest entry '{context}' missing valid 'bundle' path",
                )
            )
            return

        init_script = entry.get("initScript")
        if init_script is not None:
            if not isinstance(init_script, str) or not init_script.strip():
                issues.append(
                    BundleIssue(
                        bundle=spec.name,
                        code="manifest_invalid",
                        path=spec.domain_manifest or "",
                        summary=f"{spec.name} manifest entry '{context}' has invalid 'initScript'",
                    )
                )
            else:
                init_target = _safe_resolve_under(root, init_script)
                if init_target is None:
                    issues.append(
                        BundleIssue(
                            bundle=spec.name,
                            code="manifest_invalid",
                            path=init_script,
                            summary=f"{spec.name} manifest initScript path is invalid or escapes repo for domain '{domain_name}': {init_script}",
                        )
                    )
                else:
                    init_size, init_err = _file_size_or_error(init_target, check_readable=True)
                    if init_size is None or init_size == 0:
                        is_unreadable = init_err is not None and not isinstance(init_err, FileNotFoundError)
                        issues.append(
                            BundleIssue(
                                bundle=spec.name,
                                code="manifest_bundle_missing",
                                path=init_script,
                                summary=(
                                    f"{spec.name} manifest initScript unreadable for domain '{domain_name}': {init_script}"
                                    if is_unreadable
                                    else f"{spec.name} manifest initScript missing or empty for domain '{domain_name}': {init_script}"
                                ),
                                detail=str(init_err) if init_err is not None else "",
                            )
                        )

        for bundle_rel in bundle_paths:
            bundle_target = _safe_resolve_under(root, bundle_rel)
            if bundle_target is None:
                issues.append(
                    BundleIssue(
                        bundle=spec.name,
                        code="manifest_invalid",
                        path=bundle_rel,
                        summary=f"{spec.name} manifest bundle path is invalid or escapes repo for domain '{domain_name}': {bundle_rel}",
                    )
                )
                continue
            bundle_size, bundle_err = _file_size_or_error(bundle_target, check_readable=True)
            if bundle_size is None or bundle_size == 0:
                is_unreadable = bundle_err is not None and not isinstance(bundle_err, FileNotFoundError)
                issues.append(
                    BundleIssue(
                        bundle=spec.name,
                        code="manifest_bundle_missing",
                        path=bundle_rel,
                        summary=(
                            f"{spec.name} manifest bundle unreadable for domain '{domain_name}': {bundle_rel}"
                            if is_unreadable
                            else f"{spec.name} manifest bundle missing or empty for domain '{domain_name}': {bundle_rel}"
                        ),
                        detail=str(bundle_err) if bundle_err is not None else "",
                    )
                )
                continue
            text = _read_text_cached(bundle_target, bundle_text_cache)
            if text is None or not _bundle_registers_domain(text, domain_name):
                issues.append(
                    BundleIssue(
                        bundle=spec.name,
                        code="manifest_domain_missing_in_bundle",
                        path=bundle_rel,
                        summary=(
                            f"{spec.name} built bundle does not register manifest domain "
                            f"'{domain_name}': {bundle_rel}"
                        ),
                        detail=f"Declared in {spec.domain_manifest}; rebuild app-shell dist.",
                    )
                )

    for domain_name, entry in sorted(domains.items()):
        if not isinstance(domain_name, str) or not domain_name.strip():
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="manifest_invalid",
                    path=spec.domain_manifest,
                    summary=f"{spec.name} manifest contains an empty domain key",
                )
            )
            continue
        _validate_declared_domain(domain_name.strip(), entry, f"domains.{domain_name}")

    for dir_key, dir_entry in sorted(directories.items()):
        if not isinstance(dir_entry, dict):
            issues.append(
                BundleIssue(
                    bundle=spec.name,
                    code="manifest_invalid",
                    path=spec.domain_manifest,
                    summary=f"{spec.name} manifest directories entry '{dir_key}' must be an object",
                )
            )
            continue
        sources = dir_entry.get("sources")
        if isinstance(sources, list):
            extra_sources.extend(
                s.strip() for s in sources if isinstance(s, str) and s.strip()
            )
        dir_domains: list[str] = []
        single = dir_entry.get("domain")
        if isinstance(single, str) and single.strip():
            dir_domains.append(single.strip())
        multi = dir_entry.get("domains")
        if isinstance(multi, list):
            dir_domains.extend(
                item.strip() for item in multi if isinstance(item, str) and item.strip()
            )
        for domain_name in dict.fromkeys(dir_domains):
            if domain_name not in domains:
                _validate_declared_domain(domain_name, dir_entry, f"directories.{dir_key}")

    return domains, extra_sources, issues


def _validate_templates(
    root: Path,
    *,
    excluded_bundles: set[str],
    manifest_present: bool,
    manifest_domains: dict[str, object] | None,
    bundle_text_cache: dict[Path, str],
) -> list[BundleIssue]:
    """Validate template references to built dist assets and ``data-init-domain`` contracts."""
    templates_dir = root / "templates"
    if not templates_dir.is_dir():
        return []

    prefix_to_spec: list[tuple[str, FrontendBundleSpec]] = [
        (spec.template_url_prefix, spec)
        for spec in FRONTEND_BUNDLE_SPECS
        if spec.template_url_prefix and spec.name not in excluded_bundles
    ]
    if not prefix_to_spec:
        return []

    app_shell_spec = BUNDLE_SPECS_BY_NAME["app-shell"]
    check_app_shell = "app-shell" not in excluded_bundles
    issues: list[BundleIssue] = []
    reported_missing_manifest = False

    for html_path in sorted(templates_dir.rglob("*.html")):
        if not _safe_is_file(html_path):
            continue
        template_rel = _rel_posix(root, html_path)
        try:
            html_text = html_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        parser = _HtmlAssetParser()
        parser.feed(html_text)
        parser.close()

        loaded_shell_bundles: list[tuple[str, Path | None]] = []
        reported_missing_assets: set[tuple[str, str]] = set()

        for ref in parser.refs:
            cleaned_url = _strip_url_query_and_fragment(ref.url)
            matched_spec: FrontendBundleSpec | None = None
            matched_rel_asset: str | None = None
            for prefix, spec in prefix_to_spec:
                if cleaned_url.startswith(prefix):
                    matched_spec = spec
                    matched_rel_asset = cleaned_url[len(prefix):].lstrip("/")
                    break

            if matched_spec is not None and matched_rel_asset and not _has_template_expression(matched_rel_asset):
                asset_display = f"{matched_spec.output_dir}/{matched_rel_asset}"
                output_root = root / matched_spec.output_dir
                target = _safe_resolve_under(output_root, matched_rel_asset)
                target_size, target_err = (
                    _file_size_or_error(target, check_readable=True)
                    if target is not None
                    else (None, None)
                )
                exists_nonempty = bool(target_size and target_size > 0)
                if not exists_nonempty:
                    key = (template_rel, asset_display)
                    if key not in reported_missing_assets:
                        reported_missing_assets.add(key)
                        is_unreadable = target_err is not None and not isinstance(
                            target_err, FileNotFoundError
                        )
                        issues.append(
                            BundleIssue(
                                bundle=matched_spec.name,
                                code="template_asset_missing",
                                path=asset_display,
                                summary=(
                                    f"Template {template_rel} references unreadable "
                                    f"{matched_spec.name} dist asset: {asset_display}"
                                    if is_unreadable
                                    else f"Template {template_rel} references missing or empty "
                                    f"{matched_spec.name} dist asset: {asset_display}"
                                ),
                                detail=str(target_err) if is_unreadable else "",
                            )
                        )
                if (
                    matched_spec.name == "app-shell"
                    and ref.tag == "script"
                    and matched_rel_asset != "init.js"
                    and not ref.init_domains
                ):
                    loaded_shell_bundles.append((asset_display, target if exists_nonempty else None))

            if check_app_shell and ref.tag == "script" and ref.init_domains:
                if not manifest_present and not reported_missing_manifest and app_shell_spec.domain_manifest:
                    reported_missing_manifest = True
                    issues.append(
                        BundleIssue(
                            bundle=app_shell_spec.name,
                            code="manifest_missing",
                            path=app_shell_spec.domain_manifest,
                            summary=(
                                f"Template {template_rel} activates data-init-domain, "
                                f"but {app_shell_spec.domain_manifest} is missing"
                            ),
                        )
                    )
                for domain in ref.init_domains:
                    domain_undeclared = manifest_domains is not None and domain not in manifest_domains
                    if domain_undeclared:
                        issues.append(
                            BundleIssue(
                                bundle=app_shell_spec.name,
                                code="template_domain_undeclared",
                                path=template_rel,
                                summary=(
                                    f"Template {template_rel} activates data-init-domain='{domain}', "
                                    f"which is not declared in {app_shell_spec.domain_manifest}"
                                ),
                            )
                        )

                    if not loaded_shell_bundles:
                        if parser.has_document_shell:
                            issues.append(
                                BundleIssue(
                                    bundle=app_shell_spec.name,
                                    code="template_missing_shell_bundle",
                                    path=template_rel,
                                    summary=(
                                        f"Template {template_rel} activates data-init-domain='{domain}' "
                                        "before loading any /static/dist/app-shell/*.js bundle"
                                    ),
                                )
                            )
                        continue

                    # An undeclared domain cannot be produced by rebuilding dist;
                    # template_domain_undeclared already reports the root cause.
                    if domain_undeclared:
                        continue

                    # Skip bundle-content mismatch when a loaded bundle is itself missing
                    # (already reported as template_asset_missing).
                    if any(target is None for _, target in loaded_shell_bundles):
                        continue

                    registered = False
                    for _, target in loaded_shell_bundles:
                        assert target is not None
                        text = _read_text_cached(target, bundle_text_cache)
                        if text is not None and _bundle_registers_domain(text, domain):
                            registered = True
                            break
                    if not registered:
                        bundle_list = ", ".join(display for display, _ in loaded_shell_bundles)
                        issues.append(
                            BundleIssue(
                                bundle=app_shell_spec.name,
                                code="template_domain_missing_in_bundle",
                                path=loaded_shell_bundles[0][0],
                                summary=(
                                    f"Template {template_rel} activates data-init-domain='{domain}', "
                                    f"but loaded dist bundle(s) [{bundle_list}] do not register it"
                                ),
                                detail=(
                                    "Built app-shell bundle is stale or out of sync with template; "
                                    f"run {rebuild_command_hint()}."
                                ),
                            )
                        )

    return issues


def validate_frontend_bundles(
    root: Path,
    *,
    is_frozen: bool = False,
    check_missing: bool = True,
    check_freshness: bool = True,
    check_templates: bool = True,
    exclude_bundles: Sequence[str] = (),
    exclude_freshness_bundles: Sequence[str] = (),
    now_ns: int | None = None,
) -> BundleValidationReport:
    """Validate dist presence, source freshness, and template/manifest contracts.

    Parameters
    ----------
    root:
        Repository or bundle root directory.
    is_frozen:
        When True (packaged Nuitka/PyInstaller runtime), immediately return an OK
        skipped report because frontend source trees are not shipped in frozen builds.
    check_missing:
        When True, require every bundle's required dist files (and entrypoint assets)
        to exist and be non-empty.
    check_freshness:
        When True, flag bundles whose non-future build-affecting source inputs
        (``mtime_ns <= clock_now_ns``) are newer than their oldest existing required
        dist output. Sources carrying future timestamps ahead of the system clock
        emit non-blocking warnings instead of blocking ``stale_bundle`` issues so
        clock skew cannot deadlock rebuilds, strict preflight, or storage restarts.
    check_templates:
        When True, verify ``frontend/app-shell/domain-sources.json`` and HTML
        templates referencing built dist assets / ``data-init-domain`` attributes.
    exclude_bundles:
        Bundle names skipped from all checks.
    exclude_freshness_bundles:
        Bundle names skipped only from source-vs-dist mtime freshness checks
        (used by dev mode for bundles currently served live by Vite).
    now_ns:
        Optional reference wall-clock timestamp in nanoseconds (defaults to
        ``time.time_ns()``) used to separate ordinary sources from future-clock files.
    """
    if is_frozen:
        return BundleValidationReport(
            root=root,
            issues=(),
            checked_bundles=(),
            skipped=True,
            skip_reason="frozen",
        )

    clock_now_ns = time.time_ns() if now_ns is None else now_ns
    excluded = set(exclude_bundles)
    excluded_freshness = excluded | set(exclude_freshness_bundles)
    checked = tuple(name for name in BUNDLE_NAMES if name not in excluded)

    issues: list[BundleIssue] = []
    warnings: list[str] = []
    bundle_text_cache: dict[Path, str] = {}
    manifest_domains: dict[str, object] | None = None
    manifest_extra_sources: list[str] = []
    app_shell_manifest_rel = BUNDLE_SPECS_BY_NAME["app-shell"].domain_manifest
    manifest_present = bool(app_shell_manifest_rel and _safe_is_file(root / app_shell_manifest_rel))

    if check_templates and "app-shell" not in excluded:
        manifest_domains, manifest_extra_sources, manifest_issues = _load_and_validate_app_shell_manifest(
            root,
            BUNDLE_SPECS_BY_NAME["app-shell"],
            bundle_text_cache,
        )
        issues.extend(manifest_issues)

    for spec in FRONTEND_BUNDLE_SPECS:
        if spec.name in excluded:
            continue
        if check_missing:
            issues.extend(_check_spec_required_outputs(root, spec))
        if check_freshness and spec.name not in excluded_freshness:
            oldest_output = _oldest_required_output_mtime_ns(root, spec)
            if oldest_output is not None:
                extra_sources = manifest_extra_sources if spec.name == "app-shell" else ()
                newest_non_future, newest_future = _source_mtime_bounds_ns(
                    root,
                    spec,
                    clock_now_ns=clock_now_ns,
                    extra_manifest_sources=extra_sources,
                )
                if newest_non_future is not None and newest_non_future[0] > oldest_output[0]:
                    issues.append(
                        BundleIssue(
                            bundle=spec.name,
                            code="stale_bundle",
                            path=oldest_output[1],
                            summary=(
                                f"{spec.name} dist bundle is stale: source {newest_non_future[1]} "
                                f"is newer than dist {oldest_output[1]}"
                            ),
                            detail=f"Rebuild frontend dist with {rebuild_command_hint()}.",
                        )
                    )
                elif newest_future is not None and newest_future[0] > oldest_output[0]:
                    warnings.append(
                        f"{spec.name} source {newest_future[1]} has a future mtime ahead of the "
                        "system clock; ignoring future timestamp in freshness check"
                    )

    if check_templates:
        issues.extend(
            _validate_templates(
                root,
                excluded_bundles=excluded,
                manifest_present=manifest_present,
                manifest_domains=manifest_domains,
                bundle_text_cache=bundle_text_cache,
            )
        )

    return BundleValidationReport(
        root=root,
        issues=tuple(issues),
        checked_bundles=checked,
        skipped=False,
        warnings=tuple(warnings),
    )


def bundle_output_mtimes(root: Path) -> dict[str, dict[str, int]]:
    """Snapshot per-file ``{rel_path: mtime_ns}`` for each bundle's existing required dist outputs."""
    return {
        spec.name: _required_output_mtimes_ns(root, spec)
        for spec in FRONTEND_BUNDLE_SPECS
    }


def _manifest_extra_source_paths(root: Path, spec: FrontendBundleSpec) -> list[str]:
    """Read ``directories[*].sources`` from ``spec.domain_manifest`` if valid."""
    if not spec.domain_manifest:
        return []
    manifest_path = root / spec.domain_manifest
    if not _safe_is_file(manifest_path):
        return []
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    directories = raw.get("directories")
    if not isinstance(directories, dict):
        return []
    extra: list[str] = []
    for dir_entry in directories.values():
        if not isinstance(dir_entry, dict):
            continue
        sources = dir_entry.get("sources")
        if isinstance(sources, list):
            extra.extend(s.strip() for s in sources if isinstance(s, str) and s.strip())
    return extra


def find_unrefreshed_stale_bundles(
    root: Path,
    *,
    before_output_mtimes: Mapping[str, Mapping[str, int]],
    now_ns: int | None = None,
) -> tuple[list[BundleIssue], list[str]]:
    """Distinguish silent-exit-0 unrefreshed bundles from future-mtime/mid-build staleness.

    Returns ``(blocking_issues, warnings)`` across all frontend bundles.
    Checks each required dist output file individually against the newest
    non-future source (``mtime_ns <= clock_now_ns``): if any required output
    that already existed before the build lags behind a non-future source and
    its own timestamp did not advance (``post_mtime <= pre_mtime``), emits a
    blocking ``stale_bundle`` issue for that output—even when sibling outputs
    in the same bundle were refreshed or another source file carries a future
    timestamp. Only when every required output lagging behind non-future
    sources genuinely advanced (or was newly created during the build) or when
    only future-clock sources are ahead of dist does this helper emit a
    warning and accept the exit-0 build result.
    """
    clock_now_ns = time.time_ns() if now_ns is None else now_ns
    issues: list[BundleIssue] = []
    warnings: list[str] = []

    for spec in FRONTEND_BUNDLE_SPECS:
        post_outputs = _required_output_mtimes_ns(root, spec)
        if not post_outputs:
            continue
        extra_sources = _manifest_extra_source_paths(root, spec) if spec.name == "app-shell" else ()
        newest_non_future, newest_future = _source_mtime_bounds_ns(
            root,
            spec,
            clock_now_ns=clock_now_ns,
            extra_manifest_sources=extra_sources,
        )
        pre_outputs = before_output_mtimes.get(spec.name, {})

        if newest_non_future is not None:
            unrefreshed_stale: list[str] = []
            refreshed_stale: list[tuple[str, int]] = []
            for rel_path, post_mtime in post_outputs.items():
                if post_mtime >= newest_non_future[0]:
                    continue
                pre_mtime = pre_outputs.get(rel_path)
                if pre_mtime is not None and post_mtime <= pre_mtime:
                    unrefreshed_stale.append(rel_path)
                else:
                    refreshed_stale.append((rel_path, post_mtime))

            if unrefreshed_stale:
                for rel_path in unrefreshed_stale:
                    issues.append(
                        BundleIssue(
                            bundle=spec.name,
                            code="stale_bundle",
                            path=rel_path,
                            summary=(
                                f"{spec.name} dist bundle was not refreshed by build script: "
                                f"source {newest_non_future[1]} is newer than dist {rel_path}"
                            ),
                            detail=f"Rebuild frontend dist with {rebuild_command_hint()}.",
                        )
                    )
                continue

            if refreshed_stale:
                oldest_refreshed_rel, _ = min(refreshed_stale, key=lambda item: item[1])
                warnings.append(
                    f"{spec.name} dist {oldest_refreshed_rel} was updated during build, "
                    f"but source {newest_non_future[1]} is still newer (mid-build edit or clock skew); "
                    "accepting exit-0 build result"
                )

        if newest_future is not None and min(post_outputs.values()) < newest_future[0]:
            warnings.append(
                f"{spec.name} source {newest_future[1]} has a future mtime ahead of the system clock; "
                "accepting exit-0 build result without blocking"
            )

    return issues, warnings


def format_bundle_issues(report: BundleValidationReport, *, max_issues: int = 12) -> tuple[str, ...]:
    """Render concise, single-line human-readable diagnostics for a validation report."""
    lines = [f"[{issue.bundle}:{issue.code}] {issue.summary}" for issue in report.issues[:max_issues]]
    remaining = len(report.issues) - max_issues
    if remaining > 0:
        lines.append(f"... and {remaining} more frontend bundle issue(s)")
    return tuple(lines)


def format_launcher_warning_banner(
    report: BundleValidationReport,
    *,
    strict: bool = False,
) -> str:
    """Build a high-visibility diagnostic banner for ``launcher.py`` startup logs."""
    level = "ERROR" if strict else "WARNING"
    hint = rebuild_command_hint()
    lines = [
        "=" * 60,
        f"[Launcher] {level}: Frontend dist bundle validation failed ({len(report.issues)} issue(s))",
        "-" * 60,
    ]
    for item in format_bundle_issues(report):
        lines.append(f"  * {item}")
    lines.append("-" * 60)
    if report.issues and all(issue.code in SOURCE_CONTRACT_ISSUE_CODES for issue in report.issues):
        lines.append(
            "  Fix: check and fix templates/*.html or frontend/app-shell/domain-sources.json "
            "(rebuilding dist cannot resolve source contract mismatches)."
        )
    else:
        lines.append(f"  Fix: run `{hint}` in the repository root to rebuild frontend dist bundles.")
    if strict:
        lines.append(
            f"  Startup aborted because {STRICT_CHECK_ENV}=1 is enabled. "
            f"Unset {STRICT_CHECK_ENV} or set {SKIP_CHECK_ENV}=1 to bypass."
        )
    else:
        lines.append(
            f"  Continuing in degraded mode; set {STRICT_CHECK_ENV}=1 to fail fast "
            f"or {SKIP_CHECK_ENV}=1 to silence this check."
        )
    lines.append("=" * 60)
    return "\n".join(lines)
