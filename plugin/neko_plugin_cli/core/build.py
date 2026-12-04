from __future__ import annotations

import hashlib
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path

from .models import BuildResult, PayloadBuildResult, PluginSource
from .normalize import normalize_relative_posix
from .build_rules import BuildRuleSet, load_build_rules, should_skip_path, walk_plugin_tree
from .dependencies import (
    validate_payload_dependency_layout,
    validate_source_dependency_layout,
    write_dependency_manifest,
)
from .lock_pack_checks import check_lock_for_pack, lock_installs_dependencies
from .metadata_probe import PACKAGED_METADATA_FILENAME, write_packaged_metadata
from .plugin_source import load_plugin_source
from .profile import write_bundle_profile, write_default_profile
from .toml_utils import escape_string
from .uv_lock_install import LOCK_FILE_NAME, VENDOR_DIR_NAME

_SCHEMA_VERSION = "1.0"
_SAFE_PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _record_staged_file(staged_files: list[Path], path: Path | None) -> None:
    """Append ``path`` unless that file is already staged.

    ``PayloadBuildResult`` only sorts its file list, it does not de-duplicate,
    so a path staged twice is counted twice.
    """
    if path is None:
        return
    resolved = path.resolve()
    if any(existing.resolve() == resolved for existing in staged_files):
        return
    staged_files.append(path)


def _settle_staged_metadata(
    staged_files: list[Path], plugin_payload_dir: Path, written: Path | None
) -> None:
    """Keep ``staged_files`` describing what is actually in the staging tree.

    A plugin tree can already carry ``plugin.meta.json``, so
    ``copy_plugin_runtime_files`` lists it before the probe runs. When the probe
    fails, that stale copy is deleted — and a path that no longer exists makes
    ``BuildResult._validate_layout`` raise ``FileNotFoundError`` with
    ``keep_staging=True``, after the archive has already been written (codex).
    """
    if written is not None:
        _record_staged_file(staged_files, written)
        return
    removed = (plugin_payload_dir / PACKAGED_METADATA_FILENAME).resolve()
    staged_files[:] = [
        path for path in staged_files if path.resolve() != removed
    ]


def _discard_probe_bytecode(plugin_payload_dir: Path) -> None:
    """Delete bytecode caches the metadata probe wrote into the staged tree.

    The copy pass already dropped every ``__pycache__``/``.pyc``/``.pyo`` from
    the source, so whatever is here now was produced by importing the staged
    tree. ``export_package`` archives the staging tree as-is, without the
    copy-pass rules, so anything left here would ship in the package.
    """
    # source_only applies only to the plugin's own package; dependencies under vendor/ still use normal imports by design and write
    # __pycache__. Direct PluginBuilder() callers use normal imports throughout the tree.
    for cache_dir in sorted(plugin_payload_dir.rglob("__pycache__"), reverse=True):
        if cache_dir.is_dir() and not cache_dir.is_symlink():
            shutil.rmtree(cache_dir)
    for path in plugin_payload_dir.rglob("*"):
        if path.suffix in (".pyc", ".pyo") and path.is_file():
            path.unlink()


def _validate_package_id(package_id: str, *, label: str = "package_id") -> str:
    value = package_id.strip()
    if not value:
        raise ValueError(f"{label} must not be empty")
    if not _SAFE_PACKAGE_ID_RE.fullmatch(value):
        raise ValueError(
            f"{label} must contain only ASCII letters, numbers, dots, underscores, or hyphens"
        )
    if value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"{label} must be a safe single path segment")
    return value


@dataclass(slots=True)
class BuildPaths:
    """Resolved staging layout for a build operation."""

    staging_root: Path
    payload_dir: Path
    plugins_dir: Path
    profiles_dir: Path
    manifest_path: Path
    metadata_path: Path

    @classmethod
    def create(cls, *, package_id: str) -> BuildPaths:
        staging_root = Path(tempfile.mkdtemp(prefix=f"neko_build_{package_id}_")).resolve()
        try:
            payload_dir = staging_root / "payload"
            plugins_dir = payload_dir / "plugins"
            profiles_dir = payload_dir / "profiles"
            manifest_path = staging_root / "manifest.toml"
            metadata_path = staging_root / "metadata.toml"

            plugins_dir.mkdir(parents=True, exist_ok=True)
            profiles_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            shutil.rmtree(staging_root, ignore_errors=True)
            raise

        return cls(
            staging_root=staging_root,
            payload_dir=payload_dir,
            plugins_dir=plugins_dir,
            profiles_dir=profiles_dir,
            manifest_path=manifest_path,
            metadata_path=metadata_path,
        )


class PluginBuilder:
    """Service object that owns plugin and bundle packaging pipelines."""

    def __init__(
        self, *, source_only: bool = False, source_only_roots: tuple[Path, ...] = (),
        cancelled: Callable[[], bool] | None = None,
        include_vendor: bool = False,
        uv_executable: str | None = None,
        python: str | None = None,
        lock_tools_error: str | None = None,
        lock_env: Mapping[str, str] | None = None,
    ) -> None:
        self.source_only = source_only
        self.source_only_roots = frozenset(path.resolve() for path in source_only_roots)
        self.cancelled = cancelled
        # A plugin with a uv.lock is packed without vendor/ (the host installs
        # from the lock) unless the developer asks for it.
        self.include_vendor = include_vendor
        # uv for checking a lock is current (default: $UV or PATH) and the
        # Python the plugin runs on (default: this one).
        self.uv_executable = uv_executable
        self.python = python or sys.executable
        # The environment that uv runs in (default: this process's).
        self.lock_env = lock_env
        # Set when the caller could not provide those tools: a lock to check
        # is refused with this reason instead of checked with other ones.
        self.lock_tools_error = lock_tools_error
        # Problems of the last build that do not block it, one line each.
        self.warnings: list[str] = []

    def packs_from_lock(self, source: PluginSource) -> bool:
        """Whether ``source`` is packed with its uv.lock instead of vendor/.

        Only a plugin whose dependencies users' machines install from the
        lock: one with a uv.lock and dependencies the host does not provide.
        """
        return not self.include_vendor and lock_installs_dependencies(source.plugin_dir, source.pyproject_toml)

    def _validate_source(self, source: PluginSource) -> None:
        if not self.packs_from_lock(source):
            validate_source_dependency_layout(source)
            return
        validate_source_dependency_layout(source, vendored=False)
        self._check_lock(source)

    def _check_payload_lock(self, source: PluginSource, plugin_payload_dir: Path) -> None:
        """Check the lock of a plugin asked to ship vendor/ whose package ended up without it.

        Build rules can leave vendor/ out; the host then installs from the
        lock, which must pass the same checks as one packed without vendor/.
        """
        if self.packs_from_lock(source) or not lock_installs_dependencies(source.plugin_dir, source.pyproject_toml):
            return
        vendor = plugin_payload_dir / VENDOR_DIR_NAME
        if vendor.is_dir() and any(path.is_file() for path in vendor.rglob("*")):
            return
        self._check_lock(source)

    def _check_lock(self, source: PluginSource) -> None:
        if self.lock_tools_error is not None:
            raise ValueError(
                f"{source.plugin_id}: can not check its {LOCK_FILE_NAME}: {self.lock_tools_error}"
            )
        from .vendor_sync import _find_uv

        report = check_lock_for_pack(
            source.plugin_dir, uv=self.uv_executable or _find_uv(), python=self.python, env=self.lock_env,
        )
        self.warnings.extend(f"{source.plugin_id}: {warning}" for warning in report.warnings)
        if report.errors:
            raise ValueError(
                f"{source.plugin_id}: can not pack the plugin with its {LOCK_FILE_NAME} "
                "(users' machines install its dependencies from it):\n"
                + "\n".join(f"  - {error}" for error in report.errors)
            )

    def _check_cancelled(self) -> None:
        if self.cancelled is not None and self.cancelled():
            raise CancelledError("Plugin build canceled")

    def _source_import_options(self, source: PluginSource) -> dict[str, bool]:
        return {"source_only": True} if self.source_only or source.plugin_dir.resolve() in self.source_only_roots else {}

    def build_plugin(
        self,
        plugin_dir: str | Path,
        out_file: str | Path | None = None,
        *,
        keep_staging: bool = False,
    ) -> BuildResult:
        self._check_cancelled()
        self.warnings = []
        source = load_plugin_source(plugin_dir)
        paths = BuildPaths.create(package_id=source.plugin_id)
        try:
            payload = self.build_single_payload(source, paths)
            self._check_cancelled()
            self.write_manifest(
                package_type="plugin",
                package_id=source.plugin_id,
                package_name=source.name,
                version=source.version,
                package_description=source.description,
                paths=paths,
            )
            self.write_metadata(
                payload_hash=payload.payload_hash,
                source_kind="local",
                source_paths=[Path(source.plugin_id)],
                paths=paths,
            )

            package_path = (
                Path(out_file).expanduser().resolve()
                if out_file is not None
                else source.plugin_dir.parent / source.default_package_name
            )
            self.export_package(paths.staging_root, package_path)
            return self.build_result(
                package_id=source.plugin_id,
                package_type="plugin",
                plugin_ids=[source.plugin_id],
                package_name=source.name,
                version=source.version,
                payload=payload,
                package_path=package_path,
                paths=paths,
                keep_staging=keep_staging,
            )
        finally:
            if not keep_staging:
                shutil.rmtree(paths.staging_root, ignore_errors=True)

    def build_bundle(
        self,
        plugin_dirs: list[str | Path],
        out_file: str | Path | None = None,
        *,
        bundle_id: str | None = None,
        package_name: str | None = None,
        package_description: str | None = None,
        version: str = "0.1.0",
        keep_staging: bool = False,
    ) -> BuildResult:
        self.warnings = []
        sources = []
        for item in plugin_dirs:
            self._check_cancelled()
            sources.append(load_plugin_source(item))
        if len(sources) < 2:
            raise ValueError(
                f"bundle build requires at least two plugins, but only "
                f"{len(sources)} plugin(s) were provided. "
                f"Use build_plugin() for single-plugin builds."
            )

        plugin_ids = [source.plugin_id for source in sources]
        if len(set(plugin_ids)) != len(plugin_ids):
            seen: dict[str, int] = {}
            for pid in plugin_ids:
                seen[pid] = seen.get(pid, 0) + 1
            duplicates = [f"'{pid}' (x{count})" for pid, count in seen.items() if count > 1]
            raise ValueError(
                f"bundle build does not support duplicate plugin_ids. "
                f"Duplicates found: {', '.join(duplicates)}. "
                f"Each plugin in a bundle must have a unique [plugin].id in its plugin.toml."
            )

        resolved_bundle_id = _validate_package_id(
            bundle_id or self.build_bundle_id(plugin_ids),
            label="bundle_id",
        )
        resolved_package_name = (package_name or f"{resolved_bundle_id} bundle").strip()
        resolved_description = (package_description or f"Bundle package for {', '.join(plugin_ids)}").strip()
        resolved_version = version.strip() or "0.1.0"

        paths = BuildPaths.create(package_id=resolved_bundle_id)
        try:
            payload = self.build_bundle_payload(sources, paths)
            self._check_cancelled()
            self.write_manifest(
                package_type="bundle",
                package_id=resolved_bundle_id,
                package_name=resolved_package_name,
                version=resolved_version,
                package_description=resolved_description,
                paths=paths,
            )
            self.write_metadata(
                payload_hash=payload.payload_hash,
                source_kind="local_bundle",
                source_paths=[Path(source.plugin_id) for source in sources],
                paths=paths,
            )

            package_path = (
                Path(out_file).expanduser().resolve()
                if out_file is not None
                else sources[0].plugin_dir.parent / f"{resolved_bundle_id}-{resolved_version}.neko-bundle"
            )
            self.export_package(paths.staging_root, package_path)
            return self.build_result(
                package_id=resolved_bundle_id,
                package_type="bundle",
                plugin_ids=plugin_ids,
                package_name=resolved_package_name,
                version=resolved_version,
                payload=payload,
                package_path=package_path,
                paths=paths,
                keep_staging=keep_staging,
            )
        finally:
            if not keep_staging:
                shutil.rmtree(paths.staging_root, ignore_errors=True)

    def build_single_payload(
        self,
        source: PluginSource,
        paths: BuildPaths,
    ) -> PayloadBuildResult:
        self._check_cancelled()
        self._validate_source(source)
        build_rules = load_build_rules(source.pyproject_toml)
        plugin_payload_dir = paths.plugins_dir / source.plugin_id
        plugin_payload_dir.mkdir(parents=True, exist_ok=True)
        staged_files = self.copy_plugin_runtime_files(
            source.plugin_dir,
            plugin_payload_dir,
            rules=build_rules,
            skip_vendor=self.packs_from_lock(source),
        )
        self._check_payload_lock(source, plugin_payload_dir)
        self._check_cancelled()
        # Write before calculating payload_hash: plugin.meta.json is package content and must participate in
        # integrity checks. Plugins that cannot be imported yield None; packaging continues without metadata.
        staged_metadata = write_packaged_metadata(
            source_dir=source.plugin_dir,
            target_dir=plugin_payload_dir,
            **self._source_import_options(source),
        )
        self._check_cancelled()
        _discard_probe_bytecode(plugin_payload_dir)
        # Repository plugin directories already contain plugin.meta.json, copied and added to staged_files by copy_plugin_runtime_files.
        # This overwrites the same path; appending it again would
        # overcount staged_file_count and list the same file twice with --keep-staging (coderabbit).
        # Failed probing removes the old file, so remove its manifest entry as well (codex).
        _settle_staged_metadata(staged_files, plugin_payload_dir, staged_metadata)
        profile_files = write_default_profile(source, paths.profiles_dir)
        write_dependency_manifest([source], paths.payload_dir)
        validate_payload_dependency_layout(paths.payload_dir, [source.plugin_id])
        payload_hash = self.compute_payload_hash(paths.payload_dir)

        return PayloadBuildResult(
            staging_dir=paths.staging_root,
            payload_dir=paths.payload_dir,
            plugin_payload_dir=plugin_payload_dir,
            profiles_dir=paths.profiles_dir,
            staged_files=staged_files,
            profile_files=profile_files,
            payload_hash=payload_hash,
        )

    def build_bundle_payload(
        self,
        sources: list[PluginSource],
        paths: BuildPaths,
    ) -> PayloadBuildResult:
        for source in sources:
            self._check_cancelled()
            self._validate_source(source)
        staged_files: list[Path] = []
        for source in sources:
            self._check_cancelled()
            plugin_payload_dir = paths.plugins_dir / source.plugin_id
            plugin_payload_dir.mkdir(parents=True, exist_ok=True)
            build_rules = load_build_rules(source.pyproject_toml)
            staged_files.extend(
                self.copy_plugin_runtime_files(
                    source.plugin_dir,
                    plugin_payload_dir,
                    rules=build_rules,
                    skip_vendor=self.packs_from_lock(source),
                )
            )
            self._check_payload_lock(source, plugin_payload_dir)
            self._check_cancelled()
            staged_metadata = write_packaged_metadata(
                source_dir=source.plugin_dir,
                target_dir=plugin_payload_dir,
                **self._source_import_options(source),
            )
            self._check_cancelled()
            _discard_probe_bytecode(plugin_payload_dir)
            _settle_staged_metadata(staged_files, plugin_payload_dir, staged_metadata)

        profile_files = write_bundle_profile(sources, paths.profiles_dir)
        write_dependency_manifest(sources, paths.payload_dir)
        validate_payload_dependency_layout(
            paths.payload_dir,
            [source.plugin_id for source in sources],
        )
        payload_hash = self.compute_payload_hash(paths.payload_dir)

        return PayloadBuildResult(
            staging_dir=paths.staging_root,
            payload_dir=paths.payload_dir,
            plugin_payload_dir=paths.plugins_dir / sources[0].plugin_id,
            profiles_dir=paths.profiles_dir,
            staged_files=staged_files,
            profile_files=profile_files,
            payload_hash=payload_hash,
        )

    def copy_plugin_runtime_files(
        self,
        source_dir: Path,
        destination_dir: Path,
        *,
        rules: BuildRuleSet,
        skip_vendor: bool = False,
    ) -> list[Path]:
        copied: list[Path] = []
        for path in walk_plugin_tree(source_dir):
            self._check_cancelled()
            relative = path.relative_to(source_dir)
            if skip_vendor and relative.parts[0] == VENDOR_DIR_NAME:
                continue
            if self.should_skip(relative, is_dir=path.is_dir(), rules=rules):
                continue
            destination_path = destination_dir / relative
            if path.is_dir():
                destination_path.mkdir(parents=True, exist_ok=True)
                continue
            destination_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination_path)
            copied.append(destination_path.resolve())
        # The host installs from uv.lock, which needs pyproject.toml beside
        # it: build rules can not leave either out.
        if (source_dir / LOCK_FILE_NAME).is_file():
            for name in (LOCK_FILE_NAME, "pyproject.toml"):
                source_path, destination_path = source_dir / name, destination_dir / name
                if source_path.is_file() and not destination_path.exists():
                    shutil.copy2(source_path, destination_path)
                    copied.append(destination_path.resolve())
        return copied

    def should_skip(self, relative_path: Path, *, is_dir: bool, rules: BuildRuleSet) -> bool:
        return should_skip_path(relative_path, is_dir=is_dir, rules=rules)

    def write_manifest(
        self,
        *,
        package_type: str,
        package_id: str,
        package_name: str,
        version: str,
        package_description: str,
        paths: BuildPaths,
    ) -> None:
        lines = [
            f'schema_version = "{_SCHEMA_VERSION}"',
            f'package_type = "{escape_string(package_type)}"',
            "",
            f'id = "{escape_string(package_id)}"',
            f'package_name = "{escape_string(package_name)}"',
            f'version = "{escape_string(version)}"',
        ]

        if package_description:
            lines.append(f'package_description = "{escape_string(package_description)}"')

        lines.append("")
        # Force LF line endings regardless of platform.
        paths.manifest_path.write_text(
            "\n".join(lines), encoding="utf-8", newline="\n",
        )

    def write_metadata(
        self,
        *,
        payload_hash: str,
        source_kind: str,
        source_paths: list[Path],
        paths: BuildPaths,
    ) -> None:
        safe_sources = []
        for item in source_paths:
            item_path = Path(item)
            if item_path.is_absolute():
                safe_sources.append(item_path.name)
            else:
                safe_sources.append(item_path.as_posix())
        source_values = ", ".join(f'"{escape_string(item)}"' for item in safe_sources)
        content = "\n".join(
            [
                "[payload]",
                'hash_algorithm = "sha256"',
                f'hash = "{payload_hash}"',
                "",
                "[source]",
                f'kind = "{escape_string(source_kind)}"',
                f"paths = [{source_values}]",
                "",
            ]
        )
        # Force LF line endings regardless of platform.
        paths.metadata_path.write_text(content, encoding="utf-8", newline="\n")

    def export_package(self, staging_root: Path, package_path: Path) -> None:
        """Write the staging tree into a ZIP archive.

        Files are sorted by their NFC-normalized posix-relative path so that
        the archive entry order is identical on every platform.
        """
        self._check_cancelled()
        package_path.parent.mkdir(parents=True, exist_ok=True)
        file_entries = [
            (normalize_relative_posix(path, staging_root), path)
            for path in staging_root.rglob("*")
            if not path.is_dir()
        ]
        with tempfile.TemporaryDirectory(prefix=".neko-export-", dir=package_path.parent) as output:
            # Let ordinary archive creation apply the current umask, without
            # changing process-wide state or inheriting mkstemp's fixed 0600.
            temporary = Path(output) / "archive.tmp"
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for arcname, path in sorted(file_entries, key=lambda item: item[0]):
                    self._check_cancelled()
                    archive.write(path, arcname=arcname)
            try:
                mode = stat.S_IMODE(package_path.stat().st_mode)
            except FileNotFoundError:
                pass
            else:
                temporary.chmod(mode)
            # This is the commit point. Observe cancellation before replacing
            # the old package; no further cancellation check follows commit.
            self._check_cancelled()
            temporary.replace(package_path)

    def compute_payload_hash(self, payload_dir: Path) -> str:
        """Compute SHA-256 over all files under *payload_dir*.

        Uses the same algorithm as :func:`archive_utils.compute_archive_payload_hash`:
        entries are sorted by NFC-normalized posix-relative path (case-sensitive),
        and each entry contributes ``path + NUL + content + NUL`` to the digest.
        """
        digest = hashlib.sha256()
        file_entries = [
            (normalize_relative_posix(path, payload_dir), path)
            for path in payload_dir.rglob("*")
            if not path.is_dir()
        ]
        for relative, path in sorted(file_entries, key=lambda item: item[0]):
            self._check_cancelled()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    def build_result(
        self,
        *,
        package_id: str,
        package_type: str,
        plugin_ids: list[str],
        package_name: str,
        version: str,
        payload: PayloadBuildResult,
        package_path: Path,
        paths: BuildPaths,
        keep_staging: bool,
    ) -> BuildResult:
        return BuildResult(
            plugin_id=package_id,
            package_type=package_type,
            plugin_ids=plugin_ids,
            package_name=package_name,
            version=version,
            package_path=package_path,
            staging_dir=paths.staging_root if keep_staging else None,
            profile_files=payload.profile_files if keep_staging else [],
            staged_files=payload.staged_files if keep_staging else [],
            payload_hash=payload.payload_hash,
            warnings=list(self.warnings),
        )

    def build_bundle_id(self, plugin_ids: list[str]) -> str:
        return "__".join(sorted(plugin_ids))


def build_plugin(
    plugin_dir: str | Path,
    out_file: str | Path | None = None,
    *,
    keep_staging: bool = False,
    include_vendor: bool = False,
) -> BuildResult:
    """Public convenience wrapper for one-shot single-plugin builds."""

    return PluginBuilder(source_only=True, include_vendor=include_vendor).build_plugin(
        plugin_dir=plugin_dir,
        out_file=out_file,
        keep_staging=keep_staging,
    )


def build_bundle(
    plugin_dirs: list[str | Path],
    out_file: str | Path | None = None,
    *,
    bundle_id: str | None = None,
    package_name: str | None = None,
    package_description: str | None = None,
    version: str = "0.1.0",
    keep_staging: bool = False,
    include_vendor: bool = False,
) -> BuildResult:
    """Public convenience wrapper for one-shot multi-plugin bundle builds."""

    return PluginBuilder(source_only=True, include_vendor=include_vendor).build_bundle(
        plugin_dirs=plugin_dirs,
        out_file=out_file,
        bundle_id=bundle_id,
        package_name=package_name,
        package_description=package_description,
        version=version,
        keep_staging=keep_staging,
    )
