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
import time
from collections.abc import Iterable, Mapping, Sequence

from utils.frontend_outputs import (
    APP_SHELL_REQUIRED_FILES,
    FRONTEND_BUNDLE_SPECS,
    FRONTEND_WORKSPACE_INPUTS,
    PLUGIN_MANAGER_REQUIRED_FILES,
    REACT_CHAT_REQUIRED_FILES,
    SKIP_CHECK_ENV,
    BundleIssue,
    FrontendBundleSpec,
    file_size_or_error as _file_size_or_error,
    has_frontend_workspace,
    has_source_frontend_layout,
    rebuild_command_hint,
    required_file_issues,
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
    "template_host_plan_invalid",
    "template_domain_missing_in_bundle",
})

#: Contract issue codes caused purely by source-authored template or manifest files
#: (rebuilding dist bundles cannot resolve these).
SOURCE_CONTRACT_ISSUE_CODES: frozenset[str] = frozenset({
    "manifest_missing",
    "manifest_invalid",
    "template_domain_undeclared",
    "template_missing_shell_bundle",
    "template_host_plan_invalid",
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
    init_selector: str | None = None
    in_head: bool = False
    synchronous: bool = False
    shell_dependency: bool = False


class _HtmlAssetParser(HTMLParser):
    """Extract script/link asset URLs and ``data-init-domain`` slots in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[_ParsedAssetRef] = []
        self.has_document_shell: bool = False
        self.in_head = False

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in {"html", "head", "body"}:
            self.has_document_shell = True
            self.in_head = tag_lower == "head"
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
            if src or "data-init-domain" in attr_map or "data-shell-dependency" in attr_map:
                # Match the load/error filter in app-shell/src/entries/init.ts.
                classic = attr_map.get("type", "").lower() in {"", "text/javascript", "application/javascript"}
                self.refs.append(_ParsedAssetRef(
                    tag="script", url=src, init_domains=domains, in_head=self.in_head,
                    init_selector=attr_map.get("data-init-domain"),
                    synchronous=classic and not {"async", "defer", "nomodule"}.intersection(attr_map),
                    shell_dependency="data-shell-dependency" in attr_map,
                ))
        elif tag_lower == "link":
            href = attr_map.get("href", "").strip()
            if href:
                self.refs.append(_ParsedAssetRef(tag="link", url=href))


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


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


def _safe_is_file(path: Path) -> bool:
    """Return True when ``path`` is a regular file, swallowing ``OSError``."""
    size, _ = _file_size_or_error(path)
    return size is not None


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

    # A workspace install can change hoisting for every application. Watch the
    # root lock and all manifests without traversing the repository root or
    # node_modules. Legacy checkouts keep their per-project freshness rules.
    workspace_inputs = FRONTEND_WORKSPACE_INPUTS if has_frontend_workspace(root) else ()
    for rel_file in (*workspace_inputs, *spec.extra_source_files, *extra_manifest_sources):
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
    issues = required_file_issues(root, spec)
    if spec.html_entrypoint and not issues:
        output_dir = root / spec.output_dir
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


def _registered_domains(bundle_text: str) -> frozenset[str]:
    """Collect the literal and minified registration forms emitted by the shell build."""
    names: set[str] = set()
    for match in _REGISTER_DOMAIN_CALL_RE.finditer(bundle_text):
        literal = match.group("literal")
        if literal is not None:
            names.add(literal)
            continue

        ident = match.group("ident")
        if ident is not None:
            value_re = re.compile(
                rf"(?:^|[\s,;({{]){re.escape(ident)}\s*=\s*(?P<q>['\"`])(?P<val>[^'\"`\\\r\n]+)(?P=q)(?=$|[\s,;)}}\]])"
            )
        else:
            prop = match.group("prop")
            value_re = re.compile(
                rf"(?:^|[\s,{{])(?:['\"])?{re.escape(prop)}(?:['\"])?\s*:\s*(?P<q>['\"`])(?P<val>[^'\"`\\\r\n]+)(?P=q)(?=$|[\s,;}}])"
            )
        # The nearest preceding assignment wins. Only fall back to hoisted
        # declarations when no value was bound before this call site.
        previous = None
        for assignment in value_re.finditer(bundle_text, 0, match.start()):
            previous = assignment.group("val")
        if previous is not None:
            names.add(previous)
        else:
            names.update(item.group("val") for item in value_re.finditer(bundle_text, match.end()))
    return frozenset(names)


def _bundle_domains(path: Path, cache: dict[Path, frozenset[str]]) -> frozenset[str]:
    """Scan each built IIFE once per preflight, shared by manifest and template checks."""
    try:
        resolved = path.resolve()
        if resolved not in cache:
            cache[resolved] = _registered_domains(resolved.read_text(encoding="utf-8", errors="replace"))
        return cache[resolved]
    except (OSError, ValueError, RuntimeError):
        return frozenset()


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


_HOST_TEMPLATES = {"templates/index.html": "pet-all", "templates/chat.html": "chat-all"}
_SHELL_INIT = "/static/dist/app-shell/init.js"
_HostPlan = tuple[tuple[str | None, tuple[str, ...]], ...]


@dataclasses.dataclass(frozen=True)
class _AppShellManifest:
    domains: dict[str, object]
    host_plans: dict[str, _HostPlan]


def _parse_host_plans(raw: dict[str, object]) -> dict[str, _HostPlan]:
    if "hostPlans" not in raw:
        return {}
    plans = raw["hostPlans"]
    if not isinstance(plans, dict) or not plans or set(plans) - set(_HOST_TEMPLATES.values()):
        raise ValueError("hostPlans must map host names to ordered startup steps")
    result: dict[str, _HostPlan] = {}
    for host, steps in plans.items():
        if not isinstance(steps, list) or len(steps) < 2:
            raise ValueError(f"hostPlans.{host} requires an initial phase followed by dependencies")
        ordered: list[tuple[str | None, tuple[str, ...]]] = []
        anchors: set[str] = set()
        activated: set[str] = set()
        for index, step in enumerate(steps):
            where = f"hostPlans.{host}[{index}]"
            if not isinstance(step, dict) or "after" not in step:
                raise ValueError(f"{where} must declare 'after'")
            after = step["after"]
            if index == 0:
                if after is not None:
                    raise ValueError(f"{where} must start synchronously with 'after' set to null")
            else:
                # init.ts compares a script's URL.pathname against the literal plan key.
                if (
                    not isinstance(after, str)
                    or not after.startswith("/static/")
                    or _strip_url_query_and_fragment(after) != after
                    or any(part in {".", ".."} for part in after.split("/"))
                    or "\\" in after
                ):
                    raise ValueError(f"{where} must name a /static/ script path without query or fragment")
                if after in anchors:
                    raise ValueError(f"{where} repeats the script anchor '{after}'")
                anchors.add(after)
            names = step.get("domains")
            if not isinstance(names, list) or not names or not all(
                isinstance(name, str) and name and name == name.strip() for name in names
            ):
                raise ValueError(f"{where}.domains must be a nonempty list of domain names")
            for name in names:
                if name in activated:
                    raise ValueError(f"{where} repeats initialization of '{name}'")
                activated.add(name)
            ordered.append((after, tuple(names)))
        result[host] = tuple(ordered)
    return result


def _host_domain_slots(
    template: str, refs: list[_ParsedAssetRef], plans: dict[str, _HostPlan],
) -> dict[int, tuple[str, ...]] | None:
    """Place immediate activation on init.js and later activations on their dependencies."""
    expected = _HOST_TEMPLATES.get(template)
    if not expected:
        if any(name in plans for ref in refs for name in ref.init_domains):
            raise ValueError("uses a host plan reserved for index.html or chat.html")
        return None
    if expected not in plans:
        raise ValueError(f"has no hostPlans entry for '{expected}'")

    entries: list[int] = []
    anchors: dict[str, list[int]] = {}
    other_host = "chat" if expected == "pet-all" else "pet"
    for index, ref in enumerate(refs):
        if ref.tag != "script":
            continue
        url = _strip_url_query_and_fragment(ref.url)
        if url == _SHELL_INIT or ref.init_selector is not None:
            entries.append(index)
        if url:
            # Even an unmarked copy would execute a second time. Count by
            # path first, then check the unique script against the runtime filter.
            anchors.setdefault(url, []).append(index)
        if url.startswith("/static/dist/app-shell/") and url != _SHELL_INIT:
            if not ref.synchronous or len(anchors[url]) != 1:
                raise ValueError(f"must load '{url}' exactly once as a synchronous classic script")
        if url == f"/static/dist/app-shell/neko-{other_host}-shell.iife.js":
            raise ValueError(f"loads '{url}' for the wrong host '{expected}'")

    if len(entries) != 1:
        raise ValueError(f"must have exactly one init.js entry for '{expected}' in the head")
    position = entries[0]
    entry = refs[position]
    if (
        _strip_url_query_and_fragment(entry.url) != _SHELL_INIT
        or entry.init_selector != expected
        or not entry.synchronous
        or not entry.in_head
        or entry.shell_dependency
    ):
        raise ValueError(f"must load synchronous init.js with data-init-domain='{expected}' in the head")

    plan = plans[expected]
    slots = {position: plan[0][1]}
    for after, domains in plan[1:]:
        assert after is not None
        matches = anchors.get(after, [])
        if len(matches) != 1:
            raise ValueError(f"requires exactly one script '{after}' for '{expected}' (found {len(matches)})")
        dependency = refs[matches[0]]
        if not dependency.shell_dependency or not dependency.synchronous:
            raise ValueError(f"requires a synchronous classic script '{after}' marked data-shell-dependency")
        if matches[0] <= position:
            raise ValueError(f"loads '{after}' out of order for '{expected}'")
        position = matches[0]
        slots[position] = domains
    for index, ref in enumerate(refs):
        if ref.shell_dependency and index not in slots:
            raise ValueError(f"has an unexpected data-shell-dependency marker on '{ref.url}'")
    return slots


def _load_and_validate_app_shell_manifest(
    root: Path,
    spec: FrontendBundleSpec,
    registration_cache: dict[Path, frozenset[str]],
) -> tuple[_AppShellManifest | None, list[str], list[BundleIssue]]:
    """Parse ``frontend/app-shell/domain-sources.json`` and verify its declared bundles.

    Return parsed domains and optional host plans, extra source paths and issues.
    An absent or unreadable manifest has no parsed value.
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
            if domain_name not in _bundle_domains(bundle_target, registration_cache):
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

    try:
        plans = _parse_host_plans(raw)
    except ValueError as error:
        issues.append(BundleIssue(
            bundle=spec.name, code="manifest_invalid", path=spec.domain_manifest,
            summary=f"{spec.name} manifest {error}",
        ))
        plans = {}
    return _AppShellManifest(domains, plans), extra_sources, issues


def _validate_templates(
    root: Path,
    *,
    excluded_bundles: set[str],
    manifest_present: bool,
    manifest: _AppShellManifest | None,
    registration_cache: dict[Path, frozenset[str]],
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
    manifest_domains = manifest.domains if manifest is not None else None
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
        # Jinja comments may contain retired script tags and never reach the browser.
        parser.feed(re.sub(r"\{#.*?#\}", "", html_text, flags=re.DOTALL))
        parser.close()

        slots = None
        if check_app_shell and manifest and manifest.host_plans:
            try:
                slots = _host_domain_slots(template_rel, parser.refs, manifest.host_plans)
            except ValueError as error:
                issues.append(BundleIssue(
                    bundle=app_shell_spec.name, code="template_host_plan_invalid", path=template_rel,
                    summary=f"Template {template_rel} {error}",
                ))
                # Still check dist assets. The host selector itself is not a JS domain.
                slots = {}

        loaded_shell_bundles: list[tuple[str, Path | None]] = []
        reported_missing_assets: set[tuple[str, str]] = set()

        for index, ref in enumerate(parser.refs):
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
                    and (slots is None or ref.synchronous)
                    and not ref.init_domains
                ):
                    loaded_shell_bundles.append((asset_display, target if exists_nonempty else None))

            # A dependency may itself register a domain. Check the activation
            # after accounting for the script at the current position.
            domains = ref.init_domains if slots is None else slots.get(index, ())
            if check_app_shell and ref.tag == "script" and domains:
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
                for domain in domains:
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
                        if domain in _bundle_domains(target, registration_cache):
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
    registration_cache: dict[Path, frozenset[str]] = {}
    manifest: _AppShellManifest | None = None
    manifest_extra_sources: list[str] = []
    app_shell_manifest_rel = BUNDLE_SPECS_BY_NAME["app-shell"].domain_manifest
    manifest_present = bool(app_shell_manifest_rel and _safe_is_file(root / app_shell_manifest_rel))

    if check_templates and "app-shell" not in excluded:
        manifest, manifest_extra_sources, manifest_issues = _load_and_validate_app_shell_manifest(
            root,
            BUNDLE_SPECS_BY_NAME["app-shell"],
            registration_cache,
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
                manifest=manifest,
                registration_cache=registration_cache,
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
    issues = report.issues
    limit = max(0, max_issues)
    if len(issues) > limit:
        # A single package can emit more files than fit in the launcher banner.
        # Show each affected package before filling spare slots with sibling outputs.
        seen: set[str] = set()
        first: list[BundleIssue] = []
        siblings: list[BundleIssue] = []
        for issue in issues:
            if issue.bundle in seen:
                siblings.append(issue)
            else:
                seen.add(issue.bundle)
                first.append(issue)
        issues = tuple((first + siblings)[:limit])
    lines = [f"[{issue.bundle}:{issue.code}] {issue.summary}" for issue in issues]
    remaining = len(report.issues) - len(lines)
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
