"""The server's own install path with the checked extraction targets.

The service installs into a staging root, then moves each plugin to its final
name after a plain target check. Both steps use the functions this change
touches, so the default server install is exercised here end to end.
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugin.server.application.plugin_cli import service as service_module
from plugin.server.application.plugin_cli.service import PluginCliService
from plugin.server.domain.errors import ServerDomainError

pytestmark = pytest.mark.plugin_unit


def write_plugin_package(path: Path, plugin_id: str) -> None:
    plugin_toml = f'[plugin]\nid = "{plugin_id}"\nname = "T"\nversion = "0.1.0"\nentry = "plugins.{plugin_id}:P"\n'
    entries = {
        "manifest.toml": f'package_type = "plugin"\nid = "{plugin_id}"\n',
        f"payload/plugins/{plugin_id}/plugin.toml": plugin_toml,
        f"payload/plugins/{plugin_id}/__init__.py": "class P: pass\n",
        f"payload/plugins/{plugin_id}/payload.txt": "payload-bytes",
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def install_record_for(plugin_id: str, builtin_root: Path, user_root: Path):
    """An install-source manager that knows only the two roots of this test.

    The real one is a process-wide object that reads the plugin directories
    once, when it is built, so one built by an earlier test points at that
    test's directories. This one is given the roots used here and nothing is
    written to any durable install record.
    """
    entry = install_record_entry(plugin_id)
    return SimpleNamespace(
        is_degraded=False,
        builtin_root=builtin_root,
        user_root=user_root,
        entry_for_directory=lambda *args, **kwargs: None,
        record_market_install=lambda **kwargs: (entry, []),
        record_market_upgrade=lambda **kwargs: (entry, []),
        find_active_user_entry=lambda _plugin_id: None,
    )


def install_record_entry(plugin_id: str) -> SimpleNamespace:
    """The one record the stand-in manager reports for a plugin it has installed."""
    return SimpleNamespace(
        root_id="user",
        channel="market",
        directory_name=plugin_id,
        plugin_id=plugin_id,
        package_id=plugin_id,
    )


@pytest.fixture
def service_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep everything the service reads and writes under tmp_path."""
    import plugin.settings as settings

    roots = {
        "BUILTIN_PLUGIN_CONFIG_ROOT": tmp_path / "builtin",
        "USER_PLUGIN_CONFIG_ROOT": tmp_path / "installations" / "plugins",
        "USER_PLUGIN_PACKAGES_ROOT": tmp_path / "packages",
        "USER_PACKAGE_PROFILES_ROOT": tmp_path / "profiles",
        "PLUGIN_STATE_ROOT": tmp_path / "state",
    }
    for path in roots.values():
        path.mkdir(parents=True)
    for name, path in roots.items():
        monkeypatch.setattr(settings, name, path)
    builtin_root = roots["BUILTIN_PLUGIN_CONFIG_ROOT"]
    user_root = roots["USER_PLUGIN_CONFIG_ROOT"]
    manager = install_record_for("demo", builtin_root, user_root)
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)
    return user_root


def installed_names(result: dict[str, object]) -> list[str]:
    return sorted(str(item["target_plugin_id"]) for item in result["installed_plugins"])


def write_demo_package(tmp_path: Path, plugin_id: str = "demo") -> Path:
    package = tmp_path / "packages" / f"{plugin_id}.neko-plugin"
    write_plugin_package(package, plugin_id)
    return package


async def test_default_server_install_moves_the_plugin_into_place(tmp_path, service_roots):
    package = write_demo_package(tmp_path)

    result = await PluginCliService().install(package=str(package))

    assert installed_names(result) == ["demo"]
    assert (service_roots / "demo" / "payload.txt").read_text() == "payload-bytes"
    # nothing from the staging step is left next to the installed plugin
    assert sorted(p.name for p in service_roots.iterdir()) == ["demo"]


async def test_default_server_install_refuses_to_overwrite_an_installed_plugin(tmp_path, service_roots):
    package = write_demo_package(tmp_path)
    service = PluginCliService()
    await service.install(package=str(package))

    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(package=str(package))

    assert exc_info.value.status_code == 409
    assert (service_roots / "demo" / "payload.txt").read_text() == "payload-bytes"
    assert sorted(p.name for p in service_roots.iterdir()) == ["demo"]


async def test_default_server_install_honours_a_forced_directory_name(tmp_path, service_roots):
    package = write_demo_package(tmp_path)

    result = await PluginCliService().install(package=str(package), forced_directory_name="renamed_demo")

    assert installed_names(result) == ["renamed_demo"]
    assert (service_roots / "renamed_demo" / "payload.txt").read_text() == "payload-bytes"
    assert sorted(p.name for p in service_roots.iterdir()) == ["renamed_demo"]
