"""Regression tests: package extraction must not write outside plugins_root.

A pre-planted directory junction (or symlink) at the install target makes the
existence guard pass while resolve() maps writes outside the root. Every path
that extracts an archive must verify the resolved target stays inside the
plugins root before writing any member.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from plugin.neko_plugin_cli.core.install import PackageInstaller
from plugin.neko_plugin_cli.public.unpack import PackageUnpacker

pytestmark = pytest.mark.plugin_unit


def _write_package(path: Path) -> None:
    entries = {
        "payload/plugins/testplug/plugin.toml": (
            '[plugin]\nid = "testplug"\nname = "T"\nversion = "0.1.0"\nentry = "plugins.testplug:P"\n'
        ),
        "payload/plugins/testplug/__init__.py": "class P: pass\n",
        "payload/plugins/testplug/evil.txt": "payload-bytes",
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.toml", 'package_type = "plugin"\nid = "testpkg"\n')
        for name, content in entries.items():
            archive.writestr(name, content)


def _plant_junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        import subprocess

        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def test_install_rejects_target_that_resolves_outside_plugins_root(tmp_path):
    plugins_root = tmp_path / "plugins"
    outside = tmp_path / "escape-target"
    plugins_root.mkdir(parents=True)
    package = tmp_path / "test.neko-plugin"
    _write_package(package)
    _plant_junction(plugins_root / "testplug", outside)

    with pytest.raises((ValueError, FileExistsError)):
        PackageInstaller().install_package(package, plugins_root=plugins_root)

    assert not (outside / "evil.txt").exists()


def test_unpack_rejects_target_that_resolves_outside_plugins_root(tmp_path):
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    outside = tmp_path / "escape-target"
    plugins_root.mkdir(parents=True)
    package = tmp_path / "test.neko-plugin"
    _write_package(package)
    _plant_junction(plugins_root / "testplug", outside)

    with pytest.raises((ValueError, FileExistsError)):
        PackageUnpacker().unpack_package(package, plugins_root=plugins_root, profiles_root=profiles_root)

    assert not (outside / "evil.txt").exists()


def test_install_inside_root_still_succeeds(tmp_path):
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir(parents=True)
    package = tmp_path / "test.neko-plugin"
    _write_package(package)

    result = PackageInstaller().install_package(package, plugins_root=plugins_root)

    target = result.installed_plugins[0].target_dir
    assert (target / "evil.txt").read_bytes() == b"payload-bytes"
