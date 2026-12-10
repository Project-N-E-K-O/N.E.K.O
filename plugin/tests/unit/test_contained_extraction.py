"""Regression tests: package extraction must never write outside its roots.

A link planted at an install target defeats the plain ``exists()`` guard: a
dangling link reports False, and ``resolve()`` then maps every extracted
member to wherever the link points. The result validation only runs after the
files are written. These tests pin the three shapes of that escape.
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

PLUGIN_TOML = '[plugin]\nid = "testplug"\nname = "T"\nversion = "0.1.0"\nentry = "plugins.testplug:P"\n'
PROFILE_TOML = "payload/profiles/default.toml"


def write_package(path: Path, *, package_id: str = "testpkg", with_profile: bool = False) -> None:
    entries = {
        "payload/plugins/testplug/plugin.toml": PLUGIN_TOML,
        "payload/plugins/testplug/__init__.py": "class P: pass\n",
        "payload/plugins/testplug/evil.txt": "payload-bytes",
    }
    if with_profile:
        entries[PROFILE_TOML] = "profile-bytes"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.toml", f'package_type = "plugin"\nid = "{package_id}"\n')
        for name, content in entries.items():
            archive.writestr(name, content)


def plant_link(link: Path, target: Path) -> None:
    """A directory junction on Windows needs no privilege; elsewhere a symlink."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def planted_root(tmp_path: Path, target: Path) -> Path:
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    plant_link(plugins_root / "testplug", target)
    return plugins_root


def install_escapes(plugins_root: Path, package: Path) -> bool:
    try:
        PackageInstaller().install_package(package, plugins_root=plugins_root)
    except (ValueError, FileExistsError):
        return False
    return True


def test_install_rejects_link_to_outside_root(tmp_path):
    outside = tmp_path / "escape-target"
    plugins_root = planted_root(tmp_path, outside)
    package = tmp_path / "test.neko-plugin"
    write_package(package)

    with pytest.raises(FileExistsError):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert not (outside / "evil.txt").exists()


def test_install_rejects_link_to_free_name_inside_root(tmp_path):
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    plant_link(plugins_root / "testplug", plugins_root / "other")
    package = tmp_path / "test.neko-plugin"
    write_package(package)

    with pytest.raises(FileExistsError):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert not (plugins_root / "other").exists()


def test_unpack_rejects_link_to_outside_root(tmp_path):
    outside = tmp_path / "escape-target"
    plugins_root = planted_root(tmp_path, outside)
    package = tmp_path / "test.neko-plugin"
    write_package(package)

    with pytest.raises(FileExistsError):
        PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=tmp_path / "profiles")

    assert not (outside / "evil.txt").exists()


def test_unpack_rejects_profile_link_to_outside_root(tmp_path):
    outside = tmp_path / "escape-target"
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    plant_link(profiles_root / "testpkg", outside)
    package = tmp_path / "test.neko-plugin"
    write_package(package, with_profile=True)

    with pytest.raises(FileExistsError):
        PackageUnpacker().unpack_package(package, plugins_root=tmp_path / "plugins", profiles_root=profiles_root)

    assert not (outside / "default.toml").exists()


def test_unpack_rejects_manifest_id_that_escapes_profiles_root(tmp_path):
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package, package_id="../escaped", with_profile=True)

    with pytest.raises(ValueError, match="safe package id"):
        PackageUnpacker().unpack_package(package, plugins_root=tmp_path / "plugins", profiles_root=profiles_root)

    assert not (tmp_path / "escaped").exists()


def test_install_inside_root_still_succeeds(tmp_path):
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package)

    result = PackageInstaller().install_package(package, plugins_root=plugins_root)

    target = result.installed_plugins[0].target_dir
    assert (target / "evil.txt").read_bytes() == b"payload-bytes"


def test_unpack_inside_roots_still_succeeds(tmp_path):
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugins_root.mkdir()
    profiles_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package, with_profile=True)

    result = PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=profiles_root)

    target = result.installed_plugins[0].target_dir
    assert (target / "evil.txt").read_bytes() == b"payload-bytes"
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_unpack_rename_keeps_shifting_past_existing_plain_dirs(tmp_path):
    """on_conflict="rename" must still move past an ordinary occupied profile directory."""
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    (profiles_root / "testpkg").mkdir()
    (profiles_root / "testpkg_1").mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package, with_profile=True)

    result = PackageUnpacker().unpack_package(
        package, plugins_root=tmp_path / "plugins", profiles_root=profiles_root, on_conflict="rename"
    )

    assert result.profile_dir.name == "testpkg_2"
    assert (result.profile_dir / "default.toml").read_bytes() == b"profile-bytes"


def test_unpack_rename_refuses_link_on_any_suffix(tmp_path):
    """A link is refused even when a later suffix would have been free."""
    outside = tmp_path / "escape-target"
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    plant_link(profiles_root / "testpkg", outside)
    package = tmp_path / "test.neko-plugin"
    write_package(package, with_profile=True)

    with pytest.raises(FileExistsError):
        PackageUnpacker().unpack_package(
            package, plugins_root=tmp_path / "plugins", profiles_root=profiles_root, on_conflict="rename"
        )

    assert not (outside / "default.toml").exists()

def _failing_profile_unpack(monkeypatch):
    """Make the profile step fail after the plugin trees were extracted."""
    def fail(self, archive, **kwargs):
        raise OSError("profile step failed")
    monkeypatch.setattr(PackageUnpacker, "extract_profiles", fail)


def test_unpack_removes_its_own_plugin_dirs_when_a_later_step_fails(tmp_path, monkeypatch):
    """A failed unpack must not leave plugin trees that block the retry."""
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package)
    _failing_profile_unpack(monkeypatch)

    with pytest.raises(OSError, match="profile step failed"):
        PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=profiles_root)

    assert list(plugins_root.iterdir()) == []
    monkeypatch.undo()
    result = PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=profiles_root)
    assert (result.installed_plugins[0].target_dir / "evil.txt").read_bytes() == b"payload-bytes"


def test_unpack_keeps_profile_dir_it_did_not_create(tmp_path):
    """An existing profile directory is reported as a conflict and must survive."""
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugins_root.mkdir()
    profiles_root.mkdir()
    existing = profiles_root / "testpkg"
    existing.mkdir()
    (existing / "user.toml").write_text("keep me")
    package = tmp_path / "test.neko-plugin"
    write_package(package, with_profile=True)

    with pytest.raises(FileExistsError):
        PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=profiles_root)

    assert (existing / "user.toml").read_text() == "keep me"
    assert list(plugins_root.iterdir()) == []


def test_install_removes_its_dirs_when_extraction_fails(tmp_path, monkeypatch):
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package)

    def fail(self, archive, folder_mapping):
        raise OSError("disk full")
    monkeypatch.setattr(PackageInstaller, "extract_plugins", fail)

    with pytest.raises(OSError, match="disk full"):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert list(plugins_root.iterdir()) == []


def test_install_refuses_target_created_after_the_check(tmp_path, monkeypatch):
    """A directory that appears between planning and creation is not written through."""
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    package = tmp_path / "test.neko-plugin"
    write_package(package)
    original = PackageInstaller.resolve_plugin_target_dir

    def plant_after_check(target_dir, *, reserved_names=None):
        resolved = original(target_dir, reserved_names=reserved_names)
        plant_link(target_dir, tmp_path / "escape-target")
        return resolved
    monkeypatch.setattr(PackageInstaller, "resolve_plugin_target_dir", staticmethod(plant_after_check))

    with pytest.raises(FileExistsError):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert not (tmp_path / "escape-target").exists()