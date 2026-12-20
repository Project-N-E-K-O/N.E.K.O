"""Helpers for loading legacy split JS parts and migrated app-shell TS domains in tests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_FILENAME = "parts-manifest.json"
DOMAIN_SOURCES_PATH = REPO_ROOT / "frontend" / "app-shell" / "domain-sources.json"
_TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts"})

_ACTIVATE_DOMAIN_JS = """(domainName) => {
  const registry = window.__NEKO_APP_SHELL__;
  if (!registry || typeof registry.initDomain !== 'function') {
    throw new Error(
      `[app-shell] window.__NEKO_APP_SHELL__ is not defined before initializing domain "${domainName}".`
    );
  }
  return registry.initDomain(domainName);
}"""


def production_frontend_script_paths() -> list[Path]:
    """Scan real implementations once, whether loaded directly or via an app-shell entry."""
    static = REPO_ROOT / "static"
    generated = static / "dist" / "app-shell"
    paths = {path for path in static.rglob("*.js") if generated not in path.parents}
    for path in (REPO_ROOT / "frontend/app-shell/src").rglob("*"):
        if path.suffix in {".ts", ".js"} and not path.name.endswith((".d.ts", ".test.ts", ".test.js")):
            paths.add(path)
    return sorted(paths)


def _normalize_repo_rel_key(target: Path, repo_root: Path) -> str | None:
    try:
        rel = target.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return None
    posix = rel.as_posix().rstrip("/")
    return posix if posix and posix != "." else None


def load_domain_sources_manifest(manifest_path: Path | None = None) -> dict[str, Any]:
    """Load and validate ``frontend/app-shell/domain-sources.json``."""
    resolved_manifest = manifest_path if manifest_path is not None else DOMAIN_SOURCES_PATH
    if not resolved_manifest.is_file():
        return {"version": 1, "domains": {}, "directories": {}, "files": {}}
    data = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and data.get("version") == 1, (
        f"invalid domain-sources manifest version in {resolved_manifest}"
    )
    directories = data.get("directories")
    files = data.get("files")
    domains = data.get("domains", {})
    assert isinstance(directories, dict), (
        f"invalid directories map in {resolved_manifest}"
    )
    assert isinstance(files, dict), (
        f"invalid files map in {resolved_manifest}"
    )
    assert isinstance(domains, dict), (
        f"invalid domains map in {resolved_manifest}"
    )
    return {
        "version": 1,
        "domains": domains,
        "directories": directories,
        "files": files,
    }


def _load_manifest_part_paths(directory: Path) -> tuple[Path, ...] | None:
    manifest_path = directory / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and isinstance(data.get("parts"), list), (
        f"invalid parts manifest format in {manifest_path}"
    )
    raw_parts = data["parts"]
    assert raw_parts, f"parts manifest must not be empty: {manifest_path}"
    seen: set[str] = set()
    resolved: list[Path] = []
    for entry in raw_parts:
        assert isinstance(entry, str) and entry.endswith(".js"), (
            f"invalid part filename {entry!r} in {manifest_path}"
        )
        assert Path(entry).name == entry and "/" not in entry and "\\" not in entry, (
            f"manifest part must be a flat filename, got {entry!r} in {manifest_path}"
        )
        assert entry not in seen, f"duplicate part {entry!r} in {manifest_path}"
        seen.add(entry)
        part_path = directory / entry
        assert part_path.is_file(), f"manifest part missing on disk: {part_path}"
        resolved.append(part_path)
    disk_names = {path.name for path in directory.glob("*.js")}
    unlisted = sorted(disk_names - seen)
    assert not unlisted, f"unlisted JavaScript parts in {directory}: {unlisted}"
    return tuple(resolved)


def _lookup_directory_entry(
    directory: Path,
    *,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
    root = repo_root if repo_root is not None else REPO_ROOT
    rel_key = _normalize_repo_rel_key(directory, root)
    if rel_key is None:
        return None
    manifest = load_domain_sources_manifest(manifest_path)
    entry = manifest["directories"].get(rel_key)
    if entry is None:
        return None
    assert isinstance(entry, dict), (
        f"invalid domain-sources directory entry for {rel_key!r}"
    )
    return rel_key, entry, manifest


def _remaining_unmigrated_disk_js_parts(
    directory: Path,
    *,
    dir_key: str,
    repo_root: Path,
    manifest_files: dict[str, Any],
    migrated_paths: tuple[Path, ...],
) -> tuple[Path, ...]:
    if not directory.is_dir():
        return ()
    migrated_set = {path.resolve() for path in migrated_paths}
    remaining: list[Path] = []
    for path in sorted(directory.glob("*.js")):
        rel_key = _normalize_repo_rel_key(path, repo_root)
        if rel_key is not None and rel_key in manifest_files:
            mapped = manifest_files[rel_key]
            assert isinstance(mapped, str) and mapped.strip(), (
                f"invalid migrated file mapping for {rel_key!r}"
            )
            abs_mapped = _resolve_repo_relative_path(
                mapped, repo_root, f"migrated file mapping for {rel_key!r}"
            )
            assert abs_mapped.is_file(), (
                f"migrated part file missing on disk for {rel_key!r}: {abs_mapped}"
            )
            assert abs_mapped.resolve() in migrated_set, (
                f"coexisting legacy file {rel_key!r} is mapped in domain-sources.json['files'] "
                f"to {mapped!r}, which is not listed in directories[{dir_key!r}]['sources']"
            )
            # Coexistence window (e.g. 1B-C4b): legacy .js is verified to be represented
            # by an active entry in directories[dir_key]['sources'].
            continue
        remaining.append(path)
    return tuple(remaining)


def _resolve_repo_relative_path(rel_path: str, repo_root: Path, label: str) -> Path:
    resolved_root = repo_root.resolve()
    resolved = (resolved_root / rel_path).resolve()
    assert resolved.is_relative_to(resolved_root) and resolved != resolved_root, (
        f"{label} escapes repository root: {rel_path!r}"
    )
    return resolved


def _resolve_directory_migrated_sources(
    rel_key: str,
    entry: dict[str, Any],
    repo_root: Path,
) -> tuple[Path, ...]:
    sources = entry.get("sources")
    assert isinstance(sources, list) and sources, (
        f"domain-sources entry for {rel_key!r} must declare a non-empty 'sources' list"
    )
    resolved: list[Path] = []
    for source_rel in sources:
        assert isinstance(source_rel, str) and source_rel.strip(), (
            f"invalid migrated source entry {source_rel!r} for {rel_key!r}"
        )
        src_path = _resolve_repo_relative_path(
            source_rel, repo_root, f"migrated source for {rel_key!r}"
        )
        assert src_path.is_file(), f"migrated source missing on disk: {src_path}"
        resolved.append(src_path)
    return tuple(resolved)


def resolve_migrated_part_path(
    path: Path,
    *,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> Path:
    """Resolve a legacy static JS path to its migrated TS source when mapped."""
    root = repo_root if repo_root is not None else REPO_ROOT
    rel_key = _normalize_repo_rel_key(path, root)
    if rel_key is not None:
        manifest = load_domain_sources_manifest(manifest_path)
        mapped = manifest["files"].get(rel_key)
        if mapped is not None:
            assert isinstance(mapped, str) and mapped.strip(), (
                f"invalid migrated file mapping for {rel_key!r}"
            )
            resolved = _resolve_repo_relative_path(
                mapped, root, f"migrated file mapping for {rel_key!r}"
            )
            assert resolved.is_file(), (
                f"migrated part file missing on disk for {rel_key!r}: {resolved}"
            )
            return resolved
    return path


def domain_source_paths(
    directory: Path,
    *,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[Path, ...]:
    """Return ordered source paths for a legacy JS directory or migrated app-shell domain."""
    root = repo_root if repo_root is not None else REPO_ROOT
    migrated = _lookup_directory_entry(
        directory, repo_root=root, manifest_path=manifest_path
    )
    migrated_paths = (
        _resolve_directory_migrated_sources(migrated[0], migrated[1], root)
        if migrated is not None
        else None
    )
    manifest_paths = _load_manifest_part_paths(directory)

    if migrated is not None and migrated_paths is not None:
        remaining_paths = (
            manifest_paths
            if manifest_paths is not None
            else _remaining_unmigrated_disk_js_parts(
                directory,
                dir_key=migrated[0],
                repo_root=root,
                manifest_files=migrated[2]["files"],
                migrated_paths=migrated_paths,
            )
        )
        seen: set[Path] = set()
        combined: list[Path] = []
        for candidate in (*migrated_paths, *remaining_paths):
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                combined.append(candidate)
        return tuple(combined)
    if manifest_paths is not None:
        return manifest_paths
    part_paths = tuple(sorted(directory.glob("*.js")))
    assert part_paths, f"no JavaScript parts found under {directory}"
    return part_paths


def read_visit_chat_sources() -> str:
    """Read the visit coordinator and its message and invitation modules in domain order."""
    paths = domain_source_paths(REPO_ROOT / "static" / "app" / "app-react-chat-window")
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in paths
        if path.stem == "visit-chat" or path.stem.startswith("visit-chat-")
    )


def js_part_paths(
    directory: Path,
    *,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[Path, ...]:
    """Return ordered legacy JS part paths; reject directories migrated in domain-sources.json."""
    root = repo_root if repo_root is not None else REPO_ROOT
    migrated = _lookup_directory_entry(
        directory, repo_root=root, manifest_path=manifest_path
    )
    if migrated is not None:
        raise AssertionError(
            f"Directory {migrated[0]!r} is registered in domain-sources.json; "
            "js_part_paths() only returns legacy .js files. Use domain_source_paths() "
            "for source listing, read_js_parts() for static text contracts, or "
            "add_js_parts() for Chromium."
        )
    return domain_source_paths(directory, repo_root=root, manifest_path=manifest_path)


def read_js_parts(
    directory: Path,
    *,
    encoding: str = "utf-8",
    contract_view: bool = True,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> str:
    """Read and concatenate source text for a legacy JS directory or migrated TS domain."""
    source = "\n".join(
        path.read_text(encoding=encoding).replace("\r\n", "\n")
        for path in domain_source_paths(
            directory, repo_root=repo_root, manifest_path=manifest_path
        )
    )
    if contract_view:
        # Parts share promoted bindings through a closure-captured `I` object.
        # Static contracts continue to assert the original identifier-level
        # behavior; runtime harnesses load the real files via add_js_parts().
        source = re.sub(
            r"""\brequireBinding\(\s*I\s*,\s*(['"])([A-Za-z_$][\w$]*)\1\s*\)""",
            r"\2",
            source,
        )
        return source.replace("I.", "")
    return source


def read_path_or_parts(
    path: Path,
    *,
    encoding: str = "utf-8",
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> str:
    """Read a legacy single file, a legacy directory, or its migrated TS equivalent."""
    if _lookup_directory_entry(path, repo_root=repo_root, manifest_path=manifest_path) is not None:
        return read_js_parts(
            path, encoding=encoding, repo_root=repo_root, manifest_path=manifest_path
        )
    if path.is_dir():
        return read_js_parts(
            path, encoding=encoding, repo_root=repo_root, manifest_path=manifest_path
        )
    resolved = resolve_migrated_part_path(
        path, repo_root=repo_root, manifest_path=manifest_path
    )
    return resolved.read_text(encoding=encoding)


def _assert_browser_injectable_bundle(bundle: Path, label: str) -> None:
    assert bundle.suffix.lower() not in _TS_SUFFIXES, (
        f"Refusing to inject TypeScript source into Chromium via page.add_script_tag "
        f"for {label}: {bundle}. Inject the built static/dist/app-shell/*.iife.js bundle instead."
    )
    assert bundle.is_file() and bundle.stat().st_size > 0, (
        f"Built app-shell bundle missing or empty for {label}: {bundle}. "
        "Run 'npm ci && npm run build --workspace frontend/app-shell' before running browser tests."
    )


def _resolve_domain_bundle_entry(
    domain: str,
    *,
    repo_root: Path,
    manifest_path: Path | None,
) -> tuple[Path, Path | None]:
    manifest = load_domain_sources_manifest(manifest_path)
    domain_entry = manifest["domains"].get(domain)
    if domain_entry is None:
        for dir_entry in manifest["directories"].values():
            if not isinstance(dir_entry, dict):
                continue
            entry_domains = dir_entry.get("domains")
            if dir_entry.get("domain") == domain or (
                isinstance(entry_domains, list) and domain in entry_domains
            ):
                domain_entry = dir_entry
                break
    assert isinstance(domain_entry, dict), (
        f"Domain {domain!r} is not declared in domain-sources.json (neither under 'domains' nor 'directories')."
    )
    bundle_rel = domain_entry.get("bundle")
    assert isinstance(bundle_rel, str) and bundle_rel.strip(), (
        f"Domain {domain!r} entry in domain-sources.json must specify a non-empty 'bundle' path."
    )
    init_rel = domain_entry.get("initScript")
    init_path = (
        _resolve_repo_relative_path(init_rel, repo_root, f"initScript for domain {domain!r}")
        if isinstance(init_rel, str) and init_rel.strip()
        else None
    )
    return (
        _resolve_repo_relative_path(bundle_rel, repo_root, f"bundle for domain {domain!r}"),
        init_path,
    )


def add_migrated_domain_bundle(
    page: Any,
    domain: str,
    *,
    bundle_path: Path | None = None,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> None:
    """Inject a built app-shell IIFE bundle into Playwright and activate ``domain``."""
    root = repo_root if repo_root is not None else REPO_ROOT
    if bundle_path is not None:
        resolved_bundle = bundle_path.resolve()
        init_path = None
    else:
        resolved_bundle, init_path = _resolve_domain_bundle_entry(
            domain, repo_root=root, manifest_path=manifest_path
        )

    _assert_browser_injectable_bundle(resolved_bundle, f"domain {domain!r}")
    if init_path is not None:
        _assert_browser_injectable_bundle(init_path, f"initScript for domain {domain!r}")

    page.add_script_tag(path=str(resolved_bundle))
    page.evaluate(_ACTIVATE_DOMAIN_JS, domain)


def add_js_parts(
    page: Any,
    directory: Path,
    *,
    repo_root: Path | None = None,
    manifest_path: Path | None = None,
) -> None:
    """Inject legacy JS parts or, for migrated domains, the built IIFE bundle + initDomain."""
    root = repo_root if repo_root is not None else REPO_ROOT
    migrated = _lookup_directory_entry(
        directory, repo_root=root, manifest_path=manifest_path
    )
    if migrated is not None:
        rel_key, entry, manifest = migrated
        bundle_rel = entry.get("bundle")
        assert isinstance(bundle_rel, str) and bundle_rel.strip(), (
            f"Migrated directory {rel_key!r} must specify a built 'bundle' path in domain-sources.json."
        )
        bundle = _resolve_repo_relative_path(
            bundle_rel, root, f"bundle for directory {rel_key!r}"
        )
        _assert_browser_injectable_bundle(bundle, f"directory {rel_key!r}")

        init_rel = entry.get("initScript")
        if isinstance(init_rel, str) and init_rel.strip():
            _assert_browser_injectable_bundle(
                _resolve_repo_relative_path(
                    init_rel, root, f"initScript for directory {rel_key!r}"
                ),
                f"initScript for directory {rel_key!r}",
            )

        raw_domains = entry.get("domains")
        if raw_domains is not None:
            assert isinstance(raw_domains, list) and raw_domains, (
                f"Migrated directory {rel_key!r} 'domains' must be a non-empty list."
            )
            domains_to_init: list[str] = []
            for item in raw_domains:
                assert isinstance(item, str) and item.strip(), (
                    f"Migrated directory {rel_key!r} 'domains' entries must be non-empty strings, got {item!r}."
                )
                domains_to_init.append(item.strip())
        else:
            single_domain = entry.get("domain")
            assert isinstance(single_domain, str) and single_domain.strip(), (
                f"Migrated directory {rel_key!r} must specify 'domain' or 'domains'."
            )
            domains_to_init = [single_domain.strip()]

        migrated_paths = _resolve_directory_migrated_sources(rel_key, entry, root)
        remaining_manifest_parts = _load_manifest_part_paths(directory)
        remaining_js_parts = (
            remaining_manifest_parts
            if remaining_manifest_parts is not None
            else _remaining_unmigrated_disk_js_parts(
                directory,
                dir_key=rel_key,
                repo_root=root,
                manifest_files=manifest["files"],
                migrated_paths=migrated_paths,
            )
        )
        for part_path in remaining_js_parts:
            assert part_path.suffix.lower() not in _TS_SUFFIXES, (
                f"Refusing to inject TypeScript source into Chromium via page.add_script_tag: {part_path}"
            )

        page.add_script_tag(path=str(bundle))
        for domain_name in domains_to_init:
            page.evaluate(_ACTIVATE_DOMAIN_JS, domain_name)
        for part_path in remaining_js_parts:
            page.add_script_tag(path=str(part_path))
        return

    for part_path in js_part_paths(
        directory, repo_root=root, manifest_path=manifest_path
    ):
        assert part_path.suffix.lower() not in _TS_SUFFIXES, (
            f"Refusing to inject TypeScript source into Chromium via page.add_script_tag: {part_path}"
        )
        page.add_script_tag(path=str(part_path))
