from __future__ import annotations

from pathlib import Path
import shutil
import zipfile

from .models import UnpackedPlugin, UnpackResult
from ..core.fs_links import is_link
from ..core.install import PackageInstaller
from ..core.install_targets import check_target, CreatedTargets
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
            manifest = read_manifest(archive)
            package_type = self.require_string(manifest, "package_type")
            # The id names the profile directory: an unchecked "../" would
            # write every profile member outside profiles_root.
            package_id = PackageInstaller().validate_package_id(self.require_string(manifest, "id"))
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
            profile_dir = self.extract_members(
                archive,
                folder_mapping=folder_mapping,
                plugins_root=plugins_root_path,
                profiles_root=profiles_root_path,
                package_id=package_id,
                on_conflict=on_conflict,
                preflighted_target=profile_dir,
            )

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

    def plan_plugin_targets(
        self,
        plugin_folders: list[str],
        plugins_root: Path,
        *,
        on_conflict: str,
    ) -> dict[str, Path]:
        mapping: dict[str, Path] = {}
        for folder in plugin_folders:
            target_dir = self.resolve_plugin_target_dir(plugins_root / folder)
            mapping[folder] = target_dir
        return mapping

    @staticmethod
    def resolve_plugin_target_dir(target_dir: Path) -> Path:
        return check_target(target_dir, target_dir.parent, label="plugin target")

    def extract_members(
        self,
        archive: zipfile.ZipFile,
        *,
        folder_mapping: dict[str, Path],
        plugins_root: Path,
        profiles_root: Path,
        package_id: str,
        on_conflict: str,
        preflighted_target: Path | None,
    ) -> Path | None:
        """Create the target directories, then write every member into them.

        Plugins and profiles share one record of what this unpack created: a
        later failure undoes exactly that, and a directory created for the
        plugins is reused for the profiles when the two are the same.
        """
        created = CreatedTargets()
        try:
            PackageInstaller.create_target_dirs(folder_mapping, plugins_root, created)
            self.extract_plugins(archive, folder_mapping)
            return self.extract_profiles(
                archive,
                profiles_root=profiles_root,
                package_id=package_id,
                on_conflict=on_conflict,
                preflighted_target=preflighted_target,
                created=created,
            )
        except BaseException:
            created.undo()
            raise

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
            self.extract_member(archive, name, target_path)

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
        return self.resolve_target_dir(profiles_root / package_id, on_conflict=on_conflict)

    def extract_profiles(
        self,
        archive: zipfile.ZipFile,
        *,
        profiles_root: Path,
        package_id: str,
        on_conflict: str,
        preflighted_target: Path | None = None,
        created: CreatedTargets,
    ) -> Path | None:
        profile_names = [
            name for name in archive.namelist()
            if len(safe_archive_path(name).parts) >= 3 and safe_archive_path(name).parts[:2] == ("payload", "profiles")
        ]
        if not profile_names:
            return None

        target_dir = preflighted_target or self.resolve_target_dir(
            profiles_root / package_id,
            on_conflict=on_conflict,
        )
        # Recorded by ``created`` the moment it exists, so a member that fails
        # to be written afterwards still has this directory undone.
        target_dir = created.create(target_dir, profiles_root, label="profile target")
        for name in profile_names:
            path = safe_archive_path(name)
            relative_parts = path.parts[2:]
            if not relative_parts:
                continue
            target_path = target_dir.joinpath(*relative_parts)
            self.extract_member(archive, name, target_path)
        return target_dir

    def extract_member(self, archive: zipfile.ZipFile, member_name: str, target_path: Path) -> None:
        info = archive.getinfo(member_name)
        if info.is_dir():
            target_path.mkdir(parents=True, exist_ok=True)
            return
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as src, target_path.open("wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)

    def resolve_target_dir(self, desired: Path, *, on_conflict: str) -> Path:
        if on_conflict == "fail":
            return check_target(desired, desired.parent, label="profile target")
        if on_conflict == "rename":
            return self.resolve_unique_dir(desired)
        raise ValueError(f"unsupported conflict strategy: {on_conflict}")

    def resolve_unique_dir(self, desired: Path) -> Path:
        root = desired.parent
        candidate = desired
        counter = 0
        # An existing plain directory only shifts the name; a link is refused
        # whichever suffix it sits on, since it would redirect the extraction.
        while candidate.exists() and not is_link(candidate):
            counter += 1
            candidate = desired.with_name(f"{desired.name}_{counter}")
        return check_target(candidate, root, label="profile target")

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
