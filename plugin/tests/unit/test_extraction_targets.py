"""Extraction targets: creation, failure and cleanup.

Every path that creates a directory for extracted members must leave nothing
behind when a later step fails, must never remove a directory it did not
create, and must not treat a directory it created itself as a conflict.
"""
from __future__ import annotations

import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from plugin.neko_plugin_cli.core.install import PackageInstaller
from plugin.neko_plugin_cli.public.unpack import PackageUnpacker

pytestmark = pytest.mark.plugin_unit


def plugin_toml(plugin_id: str) -> str:
    return f'[plugin]\nid = "{plugin_id}"\nname = "T"\nversion = "0.1.0"\nentry = "plugins.{plugin_id}:P"\n'


def package_entries(package_id: str, plugin_ids: tuple[str, ...], with_profile: bool) -> dict[str, str]:
    entries = {"manifest.toml": f'package_type = "bundle"\nid = "{package_id}"\n'}
    for plugin_id in plugin_ids:
        entries[f"payload/plugins/{plugin_id}/plugin.toml"] = plugin_toml(plugin_id)
        entries[f"payload/plugins/{plugin_id}/__init__.py"] = "class P: pass\n"
        entries[f"payload/plugins/{plugin_id}/payload.txt"] = f"bytes-{plugin_id}"
    if with_profile:
        entries["payload/profiles/default.toml"] = "profile-bytes"
    return entries


def write_package(
    path: Path,
    *,
    package_id: str = "testpkg",
    plugin_ids: tuple[str, ...] = ("testplug",),
    with_profile: bool = False,
) -> None:
    entries = package_entries(package_id, plugin_ids, with_profile)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def plant_link(link: Path, target: Path) -> None:
    """A directory junction on Windows needs no privilege; elsewhere a symlink."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def make_roots(tmp_path: Path, *, same_root: bool = False) -> tuple[Path, Path]:
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    if same_root:
        return plugins_root, plugins_root
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    return plugins_root, profiles_root


def unpack(package: Path, plugins_root: Path, profiles_root: Path, *, on_conflict: str = "fail"):
    return PackageUnpacker().unpack_package(
        package, plugins_root=plugins_root, profiles_root=profiles_root, on_conflict=on_conflict
    )


def fail_on_plugin_member(monkeypatch) -> None:
    """Fail while the first plugin member is written, after the target directory exists."""
    real_open = Path.open

    def failing_open(self, mode="r", *args, **kwargs):
        if "w" in mode and self.name == "payload.txt":
            raise OSError("disk full while writing a member")
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)


def fail_on_profile_member(monkeypatch) -> None:
    """Fail while a profile member is written, after the profile directory exists."""
    real_member = PackageUnpacker.extract_member

    def failing_member(self, archive, member_name, target_path):
        if member_name.startswith("payload/profiles/"):
            raise OSError("profile member write failed")
        return real_member(self, archive, member_name, target_path)

    monkeypatch.setattr(PackageUnpacker, "extract_member", failing_member)


def names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


# ---- A. several target directories -----------------------------------------------------------------


def test_bundle_second_target_taken_leaves_no_first_dir_behind(tmp_path, monkeypatch):
    """A and B are planned, then another process takes B: A must not remain and B must be kept."""
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "bundle.neko-plugin"
    write_package(package, plugin_ids=("plug_a", "plug_b"))
    original = PackageUnpacker.resolve_plugin_target_dir

    def take_second_after_check(target_dir):
        resolved = original(target_dir)
        if target_dir.name == "plug_b":
            target_dir.mkdir()
            (target_dir / "theirs.txt").write_text("other process")
        return resolved

    monkeypatch.setattr(PackageUnpacker, "resolve_plugin_target_dir", staticmethod(take_second_after_check))

    with pytest.raises(FileExistsError):
        unpack(package, plugins_root, profiles_root)

    assert names(plugins_root) == ["plug_b"]
    assert (plugins_root / "plug_b" / "theirs.txt").read_text() == "other process"


def test_bundle_first_target_taken_creates_nothing(tmp_path, monkeypatch):
    plugins_root, _ = make_roots(tmp_path)
    package = tmp_path / "bundle.neko-plugin"
    write_package(package, plugin_ids=("plug_a", "plug_b"))
    original = PackageInstaller.resolve_plugin_target_dir

    def take_first_after_check(target_dir, *, reserved_names=None):
        resolved = original(target_dir, reserved_names=reserved_names)
        if target_dir.name == "plug_a":
            target_dir.mkdir()
        return resolved

    monkeypatch.setattr(PackageInstaller, "resolve_plugin_target_dir", staticmethod(take_first_after_check))

    with pytest.raises(FileExistsError):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert names(plugins_root) == ["plug_a"]


@pytest.mark.parametrize("via_unpack", [False, True], ids=["install", "unpack"])
def test_bundle_later_mkdir_error_removes_earlier_dirs(tmp_path, monkeypatch, via_unpack):
    """Creating the second directory fails for a reason other than a conflict (disk full, no permission)."""
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "bundle.neko-plugin"
    write_package(package, plugin_ids=("plug_a", "plug_b"))
    real_mkdir = Path.mkdir

    def failing_on_second(self, *args, **kwargs):
        if self.name == "plug_b":
            raise OSError(28, "No space left on device")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_on_second)

    if via_unpack:
        with pytest.raises(OSError, match="No space left"):
            unpack(package, plugins_root, profiles_root)
    else:
        with pytest.raises(OSError, match="No space left"):
            PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert names(plugins_root) == []
    monkeypatch.undo()
    result = unpack(package, plugins_root, profiles_root)
    assert [item.target_dir.name for item in result.installed_plugins] == ["plug_a", "plug_b"]


# ---- B. the profile directory ----------------------------------------------------------------------


def test_profile_member_write_fails_removes_profile_dir_and_retry_succeeds(tmp_path, monkeypatch):
    """The profile directory is created, then one of its members fails to be written."""
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)
    fail_on_profile_member(monkeypatch)

    with pytest.raises(OSError, match="profile member write failed"):
        unpack(package, plugins_root, profiles_root)

    assert names(plugins_root) == []
    assert names(profiles_root) == []
    monkeypatch.undo()
    result = unpack(package, plugins_root, profiles_root)
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_profile_dir_taken_before_creation_is_kept(tmp_path, monkeypatch):
    """The profile directory appears between preflight and creation: it belongs to someone else."""
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)
    real_create = PackageInstaller.create_target_dirs

    def take_profile_then_create(folder_mapping, plugins_root_arg, created):
        (profiles_root / "testpkg").mkdir()
        (profiles_root / "testpkg" / "theirs.txt").write_text("other process")
        return real_create(folder_mapping, plugins_root_arg, created)

    monkeypatch.setattr(PackageInstaller, "create_target_dirs", staticmethod(take_profile_then_create))

    with pytest.raises(FileExistsError):
        unpack(package, plugins_root, profiles_root)

    assert (profiles_root / "testpkg" / "theirs.txt").read_text() == "other process"
    assert names(plugins_root) == []


def test_package_without_profile_creates_no_profile_dir(tmp_path):
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package)

    result = unpack(package, plugins_root, profiles_root)

    assert result.profile_dir is None
    assert names(profiles_root) == []


# ---- C. plugin directory and profile directory are the same ----------------------------------------


def test_same_roots_share_one_directory(tmp_path):
    """plugins_root == profiles_root and the package id equals the plugin folder name."""
    plugins_root, profiles_root = make_roots(tmp_path, same_root=True)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, package_id="testplug", plugin_ids=("testplug",), with_profile=True)

    result = unpack(package, plugins_root, profiles_root)

    target = result.installed_plugins[0].target_dir
    assert target == result.profile_dir
    assert (target / "payload.txt").read_bytes() == b"bytes-testplug"
    assert (target / "default.toml").read_bytes() == b"profile-bytes"


def test_same_roots_profile_write_fails_removes_shared_dir_and_retry_succeeds(tmp_path, monkeypatch):
    plugins_root, profiles_root = make_roots(tmp_path, same_root=True)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, package_id="testplug", plugin_ids=("testplug",), with_profile=True)
    fail_on_profile_member(monkeypatch)

    with pytest.raises(OSError, match="profile member write failed"):
        unpack(package, plugins_root, profiles_root)

    assert names(plugins_root) == []
    monkeypatch.undo()
    result = unpack(package, plugins_root, profiles_root)
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_same_roots_different_names_write_two_directories(tmp_path):
    """Same roots, but the package id differs from the plugin folder name."""
    plugins_root, profiles_root = make_roots(tmp_path, same_root=True)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, package_id="testpkg", plugin_ids=("plug_a",), with_profile=True)

    result = unpack(package, plugins_root, profiles_root)

    assert result.installed_plugins[0].target_dir.name == "plug_a"
    assert result.profile_dir.name == "testpkg"
    assert names(plugins_root) == ["plug_a", "testpkg"]
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_same_roots_existing_plain_directory_is_a_conflict_and_is_kept(tmp_path):
    """Same roots and the shared name is already taken by an ordinary directory."""
    plugins_root, profiles_root = make_roots(tmp_path, same_root=True)
    (plugins_root / "testplug").mkdir()
    (plugins_root / "testplug" / "user.toml").write_text("keep me")
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, package_id="testplug", plugin_ids=("testplug",), with_profile=True)

    with pytest.raises(FileExistsError):
        unpack(package, plugins_root, profiles_root)

    assert names(plugins_root) == ["testplug"]
    assert (plugins_root / "testplug" / "user.toml").read_text() == "keep me"


def test_same_roots_bundle_writes_each_plugin_and_the_profile_apart(tmp_path):
    """Same roots with two plugins: three distinct directories, none shared by mistake."""
    plugins_root, profiles_root = make_roots(tmp_path, same_root=True)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, package_id="testpkg", plugin_ids=("plug_a", "plug_b"), with_profile=True)

    result = unpack(package, plugins_root, profiles_root)

    assert [item.target_dir.name for item in result.installed_plugins] == ["plug_a", "plug_b"]
    assert result.profile_dir.name == "testpkg"
    assert names(plugins_root) == ["plug_a", "plug_b", "testpkg"]


# ---- D. behaviour that must not change -------------------------------------------------------------


def test_separate_roots_write_plugin_and_profile_apart(tmp_path):
    plugins_root, profiles_root = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)

    result = unpack(package, plugins_root, profiles_root)

    assert (result.installed_plugins[0].target_dir / "payload.txt").read_bytes() == b"bytes-testplug"
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_link_at_target_is_refused_and_nothing_is_written(tmp_path):
    outside = tmp_path / "escape-target"
    plugins_root, profiles_root = make_roots(tmp_path)
    plant_link(plugins_root / "testplug", outside)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)

    with pytest.raises(FileExistsError):
        unpack(package, plugins_root, profiles_root)

    assert not outside.exists()


def test_existing_plain_profile_dir_is_kept(tmp_path):
    plugins_root, profiles_root = make_roots(tmp_path)
    (profiles_root / "testpkg").mkdir()
    (profiles_root / "testpkg" / "user.toml").write_text("keep me")
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)

    with pytest.raises(FileExistsError):
        unpack(package, plugins_root, profiles_root)

    assert (profiles_root / "testpkg" / "user.toml").read_text() == "keep me"
    assert names(plugins_root) == []


def test_rename_moves_past_an_occupied_directory(tmp_path):
    plugins_root, profiles_root = make_roots(tmp_path)
    (profiles_root / "testpkg").mkdir()
    package = tmp_path / "pkg.neko-plugin"
    write_package(package, with_profile=True)

    result = unpack(package, plugins_root, profiles_root, on_conflict="rename")

    assert result.profile_dir.name == "testpkg_1"
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


# ---- E. the installer on its own -------------------------------------------------------------------


def test_install_member_write_fails_removes_dirs_and_retry_succeeds(tmp_path, monkeypatch):
    plugins_root, _ = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package)
    fail_on_plugin_member(monkeypatch)

    with pytest.raises(OSError, match="disk full"):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert names(plugins_root) == []
    monkeypatch.undo()
    result = PackageInstaller().install_package(package, plugins_root=plugins_root)
    assert (result.installed_plugins[0].target_dir / "payload.txt").read_bytes() == b"bytes-testplug"


def test_install_target_taken_after_check_is_refused_and_kept(tmp_path, monkeypatch):
    outside = tmp_path / "escape-target"
    plugins_root, _ = make_roots(tmp_path)
    package = tmp_path / "pkg.neko-plugin"
    write_package(package)
    original = PackageInstaller.resolve_plugin_target_dir

    def plant_after_check(target_dir, *, reserved_names=None):
        resolved = original(target_dir, reserved_names=reserved_names)
        plant_link(target_dir, outside)
        return resolved

    monkeypatch.setattr(PackageInstaller, "resolve_plugin_target_dir", staticmethod(plant_after_check))

    with pytest.raises(FileExistsError):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert not outside.exists()
