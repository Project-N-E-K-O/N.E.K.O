"""The server's install paths with the checked extraction targets.

The service extracts into a staging root via ``install_package()``, then
promotes each plugin into an immutable generation directory under ``.g/``.
Both the default generation-transaction path and the staging-sync path use
the functions this change touches, so server installs are exercised here
end to end.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from plugin.server.application.install_source import (
    InstallSourceManager,
    set_global_manager,
)
from plugin.server.application.plugin_cli import service as service_module
from plugin.server.application.plugin_cli.service import PluginCliService
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import HostStateStore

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


@pytest.fixture
def service_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep everything the service reads and writes under tmp_path."""
    import plugin.settings as settings

    user_root = tmp_path / "installations" / "plugins"
    roots = {
        "BUILTIN_PLUGIN_CONFIG_ROOT": tmp_path / "builtin",
        "USER_PLUGIN_CONFIG_ROOT": user_root,
        "USER_PLUGIN_EXEC_ROOT": user_root,
        "USER_PLUGIN_PACKAGES_ROOT": tmp_path / "packages",
        "USER_PACKAGE_PROFILES_ROOT": tmp_path / "profiles",
        "PLUGIN_STATE_ROOT": tmp_path / "state",
    }
    for path in roots.values():
        path.mkdir(parents=True, exist_ok=True)
    for name, path in roots.items():
        monkeypatch.setattr(settings, name, path)
    # Keep env-backed root getters aligned with the patched module attributes.
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(user_root))
    monkeypatch.setenv("PLUGIN_PACKAGES_ROOT", str(roots["USER_PLUGIN_PACKAGES_ROOT"]))
    monkeypatch.setenv("PACKAGE_PROFILES_ROOT", str(roots["USER_PACKAGE_PROFILES_ROOT"]))
    assert settings.get_user_plugin_exec_root() == user_root.resolve()

    builtin_root = roots["BUILTIN_PLUGIN_CONFIG_ROOT"]
    host_store = HostStateStore(path=tmp_path / "host_state.json")
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        host_state_store=host_store,
    )
    monkeypatch.setattr(service_module, "get_host_state_store", lambda: host_store)
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)
    set_global_manager(manager)
    try:
        yield user_root
    finally:
        set_global_manager(None)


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
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.name == "demo"
    assert installed_dir.parent.parent == service_roots / ".g"
    assert (installed_dir / "payload.txt").read_text() == "payload-bytes"
    # nothing from the staging step is left next to the generations root
    assert sorted(p.name for p in service_roots.iterdir()) == [".g"]


async def test_default_server_install_refuses_to_overwrite_an_installed_plugin(tmp_path, service_roots):
    package = write_demo_package(tmp_path)
    service = PluginCliService()
    first = await service.install(package=str(package))
    installed_dir = Path(first["installed_plugins"][0]["target_dir"])

    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(package=str(package))

    assert exc_info.value.status_code == 409
    assert (installed_dir / "payload.txt").read_text() == "payload-bytes"
    assert sorted(p.name for p in service_roots.iterdir()) == [".g"]
    assert list((service_roots / ".g").iterdir()) == [installed_dir.parent]


async def test_staged_server_install_honours_a_forced_directory_name(tmp_path, service_roots):
    package = write_demo_package(tmp_path)
    staged_root = service_roots / "staged"
    staged_root.mkdir()

    result = await PluginCliService().install(
        package=str(package),
        plugins_root=str(staged_root),
        forced_directory_name="renamed_demo",
    )

    assert installed_names(result) == ["renamed_demo"]
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.name == "renamed_demo"
    assert installed_dir.parent.parent == staged_root / ".g"
    assert (installed_dir / "payload.txt").read_text() == "payload-bytes"
    assert sorted(p.name for p in staged_root.iterdir()) == [".g"]
