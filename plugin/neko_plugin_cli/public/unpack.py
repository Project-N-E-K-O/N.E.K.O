from __future__ import annotations

from pathlib import Path
import re
import shutil
import stat
import zipfile

from ..core import archive_utils as _core_archive_utils
from .models import UnpackedPlugin, UnpackResult
from .archive_utils import (
    collect_plugin_folders,
    compute_archive_payload_hash,
    read_manifest,
    read_metadata,
    safe_archive_path,
    validate_archive_structure,
    validate_package_type,
    validate_plugin_layout,
    validate_plugin_manifest_types,
    verify_payload_hash,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_PLUGINS_ROOT = _REPO_ROOT / "plugin" / "plugins"
_DEFAULT_PROFILES_ROOT = _REPO_ROOT / "plugin" / ".neko-package-profiles"
_SAFE_PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _ensure_within_root(root: Path, target: Path) -> Path:
    resolved_root = root.resolve()
    candidate = target
    # Reject any existing symlink segments between root and target before resolving.
    try:
        rel_raw = candidate.relative_to(root)
    except ValueError:
        rel_raw = None
    if rel_raw is not None:
        cursor = root
        for part in rel_raw.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"symlink path is not allowed under {resolved_root}: {cursor}")
    if candidate.is_symlink():
        raise ValueError(f"symlink path is not allowed: {candidate}")
    resolved_target = candidate.resolve()
    if resolved_target == resolved_root:
        raise ValueError(f"target path must be inside {resolved_root}, got {resolved_target}")
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"target path escapes root {resolved_root}: {resolved_target}") from exc
    return resolved_target


class PackageUnpacker:
    """Extract packaged plugins into the runtime plugin directory safely."""

    def unpack_package(
        self,
        package_path: str | Path,
        *,
        plugins_root: str | Path | None = None,
        profiles_root: str | Path | None = None,
        on_conflict: str = "fail",
    ) -> UnpackResult:
        package_path = Path(package_path).expanduser().resolve()
        plugins_root_path = Path(plugins_root).expanduser().resolve() if plugins_root is not None else _DEFAULT_PLUGINS_ROOT
        profiles_root_path = Path(profiles_root).expanduser().resolve() if profiles_root is not None else _DEFAULT_PROFILES_ROOT
        plugins_root_path.mkdir(parents=True, exist_ok=True)
        profiles_root_path.mkdir(parents=True, exist_ok=True)
        on_conflict = self.normalize_conflict_strategy(on_conflict)

        with zipfile.ZipFile(package_path) as archive:
            validate_archive_structure(archive)
            self._validate_no_symlink_members(archive)
            manifest = read_manifest(archive)
            package_type = self.require_string(manifest, "package_type")
            package_id = self.validate_package_id(self.require_string(manifest, "id"))
            metadata = read_metadata(archive)
            plugin_folders = collect_plugin_folders(archive)
            validate_package_type(package_type, plugin_folders)
            validate_plugin_layout(archive, plugin_folders)
            validate_plugin_manifest_types(archive, plugin_folders)
            payload_hash = compute_archive_payload_hash(archive)
            payload_hash_verified = verify_payload_hash(metadata, payload_hash)
            if payload_hash_verified is False:
                raise ValueError("payload hash mismatch between archive payload and metadata.toml")
            folder_mapping = self.plan_plugin_targets(
                plugin_folders,
                plugins_root_path,
                on_conflict=on_conflict,
            )
            profile_dir = self.preflight_profile_target(
                archive,
                profiles_root=profiles_root_path,
                package_id=package_id,
                on_conflict=on_conflict,
            )
            candidate_targets = [
                *folder_mapping.values(),
                *((profile_dir,) if profile_dir is not None else ()),
            ]
            owned_dirs: list[Path] = []
            try:
                for target in candidate_targets:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.mkdir(parents=False, exist_ok=False)
                    owned_dirs.append(target)
                self.extract_plugins(archive, folder_mapping)
                profile_dir = self.extract_profiles(
                    archive,
                    profiles_root=profiles_root_path,
                    package_id=package_id,
                    on_conflict=on_conflict,
                    preflighted_target=profile_dir,
                )
            except BaseException:
                for target in owned_dirs:
                    shutil.rmtree(target, ignore_errors=True)
                raise

        return UnpackResult(
            package_path=package_path,
            package_type=package_type,
            package_id=package_id,
            plugins_root=plugins_root_path,
            profiles_root=profiles_root_path,
            installed_plugins=[
                UnpackedPlugin(
                    source_folder=source_folder,
                    target_plugin_id=target_dir.name,
                    target_dir=target_dir,
                    renamed=(target_dir.name != source_folder),
                )
                for source_folder, target_dir in sorted(folder_mapping.items())
            ],
            profile_dir=profile_dir,
            metadata_found=(metadata is not None),
            payload_hash=payload_hash,
            payload_hash_verified=payload_hash_verified,
            conflict_strategy=on_conflict,
        )

    @staticmethod
    def _validate_no_symlink_members(archive: zipfile.ZipFile) -> None:
        """Reject any symlink entry in the archive before writing any files."""
        for info in archive.infolist():
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError(
                    f"refusing to extract symlink archive member: {info.filename}"
                )

    def plan_plugin_targets(
        self,
        plugin_folders: list[str],
        plugins_root: Path,
        *,
        on_conflict: str,
    ) -> dict[str, Path]:
        mapping: dict[str, Path] = {}
        for folder in plugin_folders:
            self.validate_package_id(folder)
            target_dir = self.resolve_plugin_target_dir(plugins_root / folder, root=plugins_root)
            mapping[folder] = target_dir
        return mapping

    @staticmethod
    def resolve_plugin_target_dir(target_dir: Path, *, root: Path | None = None) -> Path:
        base_root = root if root is not None else target_dir.parent
        resolved = _ensure_within_root(base_root, target_dir)
        if resolved.exists():
            raise FileExistsError(f"plugin target already exists: {resolved.name}")
        return resolved

    def extract_plugins(self, archive: zipfile.ZipFile, folder_mapping: dict[str, Path]) -> None:
        for name in archive.namelist():
            path = safe_archive_path(name)
            if len(path.parts) < 4 or path.parts[:2] != ("payload", "plugins"):
                continue
            source_folder = path.parts[2]
            target_root = folder_mapping.get(source_folder)
            if target_root is None:
                continue
            relative_parts = path.parts[3:]
            if not relative_parts:
                continue
            target_path = target_root.joinpath(*relative_parts)
            self.extract_member(archive, name, target_path, root=target_root)

    def preflight_profile_target(
        self,
        archive: zipfile.ZipFile,
        *,
        profiles_root: Path,
        package_id: str,
        on_conflict: str,
    ) -> Path | None:
        profile_names = [
            name
            for name in archive.namelist()
            if len(safe_archive_path(name).parts) >= 3
            and safe_archive_path(name).parts[:2] == ("payload", "profiles")
        ]
        if not profile_names:
            return None
        self.validate_package_id(package_id)
        return self.resolve_target_dir(profiles_root / package_id, on_conflict=on_conflict, root=profiles_root)

    def extract_profiles(
        self,
        archive: zipfile.ZipFile,
        *,
        profiles_root: Path,
        package_id: str,
        on_conflict: str,
        preflighted_target: Path | None = None,
    ) -> Path | None:
        profile_names = [
            name for name in archive.namelist()
            if len(safe_archive_path(name).parts) >= 3 and safe_archive_path(name).parts[:2] == ("payload", "profiles")
        ]
        if not profile_names:
            return None

        self.validate_package_id(package_id)
        target_dir = preflighted_target or self.resolve_target_dir(
            profiles_root / package_id,
            on_conflict=on_conflict,
            root=profiles_root,
        )
        _ensure_within_root(profiles_root, target_dir)
        for name in profile_names:
            path = safe_archive_path(name)
            relative_parts = path.parts[2:]
            if not relative_parts:
                continue
            target_path = target_dir.joinpath(*relative_parts)
            self.extract_member(archive, name, target_path, root=target_dir)
        return target_dir

    def extract_member(
        self,
        archive: zipfile.ZipFile,
        member_name: str,
        target_path: Path,
        *,
        root: Path | None = None,
    ) -> None:
        info = archive.getinfo(member_name)
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ValueError(f"refusing to extract symlink archive member: {member_name}")
        if root is not None:
            _ensure_within_root(root, target_path)
        elif target_path.is_symlink():
            raise ValueError(f"refusing to write through symlink target: {target_path}")
        if info.is_dir():
            target_path.mkdir(parents=True, exist_ok=True)
            return
        max_bytes = _core_archive_utils.MAX_ARCHIVE_MEMBER_BYTES
        if info.file_size > max_bytes:
            raise ValueError(
                f"archive member {member_name!r} exceeds the "
                f"{max_bytes}-byte read limit"
            )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if target_path.is_symlink():
            raise ValueError(f"refusing to write through symlink target: {target_path}")
        try:
            with target_path.open("wb") as dst:
                for chunk in _core_archive_utils._iter_archive_member_chunks(
                    archive,
                    member_name,
                    max_bytes=max_bytes,
                ):
                    dst.write(chunk)
        except Exception:
            target_path.unlink(missing_ok=True)
            raise

    def resolve_target_dir(
        self,
        desired: Path,
        *,
        on_conflict: str,
        root: Path | None = None,
    ) -> Path:
        base_root = root if root is not None else desired.parent
        _ensure_within_root(base_root, desired)
        if on_conflict == "fail":
            if desired.exists():
                raise FileExistsError(f"target already exists: {desired}")
            return desired.resolve()
        if on_conflict == "rename":
            return self.resolve_unique_dir(desired, root=base_root)
        raise ValueError(f"unsupported conflict strategy: {on_conflict}")

    def resolve_unique_dir(self, desired: Path, *, root: Path | None = None) -> Path:
        base_root = root if root is not None else desired.parent
        resolved = _ensure_within_root(base_root, desired)
        if not resolved.exists():
            return resolved
        counter = 1
        while True:
            candidate = desired.with_name(f"{desired.name}_{counter}")
            resolved_candidate = _ensure_within_root(base_root, candidate)
            if not resolved_candidate.exists():
                return resolved_candidate
            counter += 1

    @staticmethod
    def validate_package_id(package_id: str) -> str:
        if (
            package_id in {".", ".."}
            or "/" in package_id
            or "\\" in package_id
            or package_id.endswith(".")
            or not _SAFE_PACKAGE_ID_RE.fullmatch(package_id)
        ):
            raise ValueError(
                "manifest.toml field 'id' must be a safe package id containing only "
                "A-Z, a-z, 0-9, '.', '_' or '-'. Path separators and traversal segments "
                f"are not allowed, got {package_id!r}."
            )
        return package_id

    def require_string(self, data: dict[str, object], key: str) -> str:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"manifest field '{key}' must be a non-empty string")
        return value.strip()

    def normalize_conflict_strategy(self, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"rename", "fail"}:
            raise ValueError("on_conflict must be either 'rename' or 'fail'")
        return normalized


def unpack_package(
    package_path: str | Path,
    *,
    plugins_root: str | Path | None = None,
    profiles_root: str | Path | None = None,
    on_conflict: str = "fail",
) -> UnpackResult:
    """Public convenience wrapper for archive extraction into runtime directories."""

    return PackageUnpacker().unpack_package(
        package_path=package_path,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
        on_conflict=on_conflict,
    )
