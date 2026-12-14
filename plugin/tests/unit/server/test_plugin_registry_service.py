from __future__ import annotations

import copy
from pathlib import Path
import shutil

import pytest

from plugin.server.application.plugins import registry_service as module
from plugin.server.infrastructure import runtime_overrides


pytestmark = pytest.mark.plugin_unit


class _AliveHost:
    def is_alive(self) -> bool:
        return True


def _write_packaged_metadata_fixture(plugin_dir: Path, *, entry_ids: list[str]) -> None:
    """Write the ``plugin.meta.json`` a real ``neko-plugin build`` would ship."""
    import json

    from plugin.server.infrastructure import packaged_metadata

    payload = {
        "schema_version": packaged_metadata.PACKAGED_METADATA_SCHEMA_VERSION,
        "sdk_version": packaged_metadata.SDK_VERSION,
        "source_sha256": packaged_metadata.compute_source_sha256(plugin_dir),
        "source_files": packaged_metadata.source_file_names(plugin_dir)[0],
        "source_bytes": packaged_metadata.source_stat_summary(plugin_dir).total_bytes,
        "entries": [
            {
                "id": entry_id,
                "name": entry_id.capitalize(),
                "description": "",
                "input_schema": {"type": "object", "properties": {}},
            }
            for entry_id in entry_ids
        ],
        # v3 always writes these three tables; any missing table means a broken package.
        "handlers": {},
        "entry_methods": {},
        "entries_config_sha256": packaged_metadata.entries_config_digest({}, {}),
    }
    (plugin_dir / packaged_metadata.PACKAGED_METADATA_FILENAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _write_plugin_fixture(tmp_path: Path, plugin_id: str) -> Path:
    root = tmp_path / "plugins"
    plugin_dir = root / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "__init__.py").write_text(
        "\n".join(
            [
                "from plugin.sdk.plugin.decorators import plugin_entry",
                "",
                "class DemoPlugin:",
                "    @plugin_entry(id='ping', name='Ping', description='Ping tool')",
                "    async def ping(self):",
                "        return {'ok': True}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f"id = '{plugin_id}'",
                f"name = '{plugin_id}'",
                "type = 'plugin'",
                f"entry = 'plugins.{plugin_id}:DemoPlugin'",
                "version = '0.1.0'",
                "",
                "[plugin_runtime]",
                "enabled = true",
                "auto_start = false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    # Packaged plugins carry their own metadata, which the host reads during refresh. Without this fixture file,
    # the registry cannot see any entries; refresh no longer imports plugins to query them.
    _write_packaged_metadata_fixture(plugin_dir, entry_ids=["ping"])
    return root


def _write_ordered_plugin_fixture(
    root: Path,
    plugin_id: str,
    *,
    dependencies_block: list[str] | None = None,
) -> Path:
    plugin_dir = root / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f"id = '{plugin_id}'",
                f"name = '{plugin_id}'",
                "type = 'plugin'",
                f"entry = '{plugin_id}.module:Plugin'",
                "version = '0.1.0'",
                *(dependencies_block or []),
                "",
                "[plugin_runtime]",
                "enabled = true",
                "auto_start = true",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return plugin_dir / "plugin.toml"


def _write_package_plugin_fixture(
    root: Path,
    directory_name: str,
    *,
    plugin_id: str | None = None,
    entry_package: str | None = None,
    source: str | None = None,
) -> Path:
    resolved_plugin_id = plugin_id or directory_name
    resolved_entry_package = entry_package or directory_name
    plugin_dir = root / directory_name
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "__init__.py").write_text(
        source
        or "\n".join(
            [
                "class DemoPlugin:",
                "    pass",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f"id = '{resolved_plugin_id}'",
                f"name = '{resolved_plugin_id}'",
                "type = 'plugin'",
                f"entry = 'plugins.{resolved_entry_package}:DemoPlugin'",
                "version = '0.1.0'",
                "",
                "[plugin_runtime]",
                "enabled = true",
                "auto_start = false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return plugin_dir / "plugin.toml"


@pytest.mark.asyncio
async def test_refresh_registry_syncs_metadata_and_marks_missing_running_plugin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _write_plugin_fixture(tmp_path, "demo_plugin")

    plugins_backup = copy.deepcopy(module.state.plugins)
    hosts_backup = dict(module.state.plugin_hosts)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["stale_plugin"] = {
                "id": "stale_plugin",
                "name": "stale_plugin",
                "config_path": str((tmp_path / "plugins" / "stale_plugin" / "plugin.toml").resolve()),
            }
            module.state.plugins["running_removed"] = {
                "id": "running_removed",
                "name": "running_removed",
                "config_path": str((tmp_path / "plugins" / "running_removed" / "plugin.toml").resolve()),
            }
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            module.state.plugin_hosts["running_removed"] = _AliveHost()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        service = module.PluginRegistryService()
        result = await service.refresh_registry()

        assert result["success"] is True
        assert result["added"] == ["demo_plugin"]
        assert result["removed"] == ["stale_plugin"]
        assert result["removed_running"] == ["running_removed"]

        with module.state.acquire_plugins_read_lock():
            demo_meta = dict(module.state.plugins["demo_plugin"])
            running_removed = dict(module.state.plugins["running_removed"])
            assert "demo_plugin_1" not in module.state.plugins

        assert demo_meta["runtime_enabled"] is True
        assert demo_meta["runtime_auto_start"] is False
        assert [entry["id"] for entry in demo_meta["entries_preview"]] == ["ping"]
        assert running_removed["runtime_source_missing"] is True
        assert "stale_plugin" not in module.state.plugins
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            module.state.plugin_hosts.update(hosts_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_applies_user_auto_start_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _write_plugin_fixture(tmp_path, "remembered_plugin")
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        runtime_overrides.set_runtime_override(
            "remembered_plugin",
            True,
            auto_start=True,
        )
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        await module.PluginRegistryService().refresh_registry()

        with module.state.acquire_plugins_read_lock():
            plugin_meta = dict(module.state.plugins["remembered_plugin"])
        assert plugin_meta["runtime_enabled"] is True
        assert plugin_meta["runtime_auto_start"] is True
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["unreadable-file", "invalid-plugin-entry"],
)
async def test_refresh_registry_uses_manifest_defaults_when_overrides_are_invalid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    import json

    from plugin.server.infrastructure.host_state_store import (
        make_default_permissions_entry,
        make_empty_host_state,
    )

    root = _write_plugin_fixture(tmp_path, "manifest_plugin")
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    host_state_path = tmp_path / "plugin_host_state.json"
    if case == "unreadable-file":
        host_state_path.write_text("{not json", encoding="utf-8")
    else:
        doc = make_empty_host_state()
        doc["plugins"]["manifest_plugin"] = {
            "runtime": {
                "enabled": False,
                "auto_start": "yes",
                "autostart_gate": "none",
            },
            "permissions": make_default_permissions_entry(),
        }
        host_state_path.write_text(json.dumps(doc), encoding="utf-8")

    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
    runtime_overrides.reset_cache_for_testing()
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

    try:
        await module.PluginRegistryService().refresh_registry()

        with module.state.acquire_plugins_read_lock():
            plugin_meta = dict(module.state.plugins["manifest_plugin"])
        assert plugin_meta["runtime_enabled"] is True
        assert plugin_meta["runtime_auto_start"] is False
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_plugin_returns_updated_status_for_existing_plugin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _write_plugin_fixture(tmp_path, "refresh_me")

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["refresh_me"] = {
                "id": "refresh_me",
                "name": "Old Name",
                "config_path": str((root / "refresh_me" / "plugin.toml").resolve()),
                "runtime_enabled": True,
                "runtime_auto_start": True,
                "entries_preview": [],
            }

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        service = module.PluginRegistryService()
        payload = await service.refresh_plugin("refresh_me")

        assert payload["success"] is True
        assert payload["plugin_id"] == "refresh_me"
        assert payload["status"] == "updated"

        with module.state.acquire_plugins_read_lock():
            refreshed = dict(module.state.plugins["refresh_me"])
        assert refreshed["name"] == "refresh_me"
        assert [entry["id"] for entry in refreshed["entries_preview"]] == ["ping"]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_plugin_checks_python_requirements_against_vendor_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _write_plugin_fixture(tmp_path, "vendor_refresh")
    plugin_dir = root / "vendor_refresh"
    vendor_dir = plugin_dir / "vendor"
    vendor_dir.mkdir()
    (plugin_dir / "pyproject.toml").write_text(
        '[project]\ndependencies = ["demo-lib>=2"]\n',
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def _fake_find_missing(requirements, *, search_paths=None):
        seen["requirements"] = list(requirements)
        seen["search_paths"] = list(search_paths or [])
        return []

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["vendor_refresh"] = {
                "id": "vendor_refresh",
                "name": "Vendor Refresh",
                "config_path": str((plugin_dir / "plugin.toml").resolve()),
            }

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
        monkeypatch.setattr(module, "_find_missing_python_requirements", _fake_find_missing)

        payload = await module.PluginRegistryService().refresh_plugin("vendor_refresh")

        assert payload["success"] is True
        assert seen["requirements"] == ["demo-lib>=2"]
        assert seen["search_paths"] == [vendor_dir]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_keeps_existing_metadata_when_config_parse_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    plugin_dir = root / "broken_plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin\nid='broken_plugin'\n", encoding="utf-8")

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["broken_plugin"] = {
                "id": "broken_plugin",
                "name": "Broken Plugin",
                "config_path": str(config_path.resolve()),
                "runtime_enabled": True,
                "runtime_auto_start": False,
            }

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        service = module.PluginRegistryService()
        result = await service.refresh_registry()

        assert result["success"] is False
        assert result["removed"] == []
        assert result["removed_running"] == []
        assert len(result["failed"]) == 1
        assert result["failed"][0]["config_path"] == str(config_path.resolve())

        with module.state.acquire_plugins_read_lock():
            preserved = dict(module.state.plugins["broken_plugin"])
        assert preserved["name"] == "Broken Plugin"
        assert "runtime_source_missing" not in preserved
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_marks_syntax_error_plugin_failed_without_aborting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    _write_package_plugin_fixture(root, "healthy_plugin")
    _write_package_plugin_fixture(
        root,
        "broken_plugin",
        source="def broken(:\n    pass\n",
    )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True
        with module.state.acquire_plugins_read_lock():
            healthy = dict(module.state.plugins["healthy_plugin"])
            broken = dict(module.state.plugins["broken_plugin"])

        # Refresh no longer imports plugins, so syntax errors cannot be detected at that stage: a broken plugin still
        # appears in the registry and fails only when actually started. This directly follows from avoiding imports.
        # This test now ensures it **remains listed**: failing to detect a broken plugin differs from omitting it
        # from the list, which makes users think it vanished.
        assert healthy.get("runtime_load_state") != "failed"
        assert broken.get("runtime_load_state") != "failed", (
            "刷新阶段判定了插件代码坏没坏，说明它又去 import 插件了"
        )
        assert broken.get("id") == "broken_plugin"
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_handles_import_stdout_without_trailing_newline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    _write_package_plugin_fixture(
        root,
        "noisy_plugin",
        source="\n".join(
            [
                "print('import noise', end='')",
                "",
                "class DemoPlugin:",
                "    pass",
                "",
            ]
        ),
    )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True
        with module.state.acquire_plugins_read_lock():
            plugin_meta = dict(module.state.plugins["noisy_plugin"])
        assert plugin_meta.get("runtime_load_state") != "failed"
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_marks_entry_directory_mismatch_failed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    _write_package_plugin_fixture(
        root,
        "repo_file_manager",
        plugin_id="file_manager",
        entry_package="file_manager",
    )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True
        with module.state.acquire_plugins_read_lock():
            plugin_meta = dict(module.state.plugins["file_manager"])

        assert plugin_meta["runtime_load_state"] == "failed"
        assert plugin_meta["runtime_load_error_type"] == "PluginEntryDirectoryMismatch"
        assert "repo_file_manager" in plugin_meta["runtime_load_error_message"]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_registry_prioritizes_entry_directory_mismatch_before_requirements(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    config_path = _write_package_plugin_fixture(
        root,
        "repo_file_manager",
        plugin_id="file_manager",
        entry_package="file_manager",
    )
    (config_path.parent / "pyproject.toml").write_text(
        '[project]\ndependencies = ["definitely-missing-lib>=1"]\n',
        encoding="utf-8",
    )
    requirements_checked = False

    def _fake_find_missing(requirements, *, search_paths=None):
        nonlocal requirements_checked
        requirements_checked = True
        return ["definitely-missing-lib>=1"]

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
        monkeypatch.setattr(module, "_find_missing_python_requirements", _fake_find_missing)

        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True
        assert requirements_checked is False
        with module.state.acquire_plugins_read_lock():
            plugin_meta = dict(module.state.plugins["file_manager"])

        assert plugin_meta["runtime_load_state"] == "failed"
        assert plugin_meta["runtime_load_error_type"] == "PluginEntryDirectoryMismatch"
        assert plugin_meta["runtime_load_error_phase"] == "entry_validation"
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_list_autostart_plugin_ids_uses_dependency_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    provider_config = _write_ordered_plugin_fixture(root, "provider")
    consumer_config = _write_ordered_plugin_fixture(
        root,
        "consumer",
        dependencies_block=[
            "",
            "dependencies = ['provider']",
        ],
    )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["consumer"] = {
                "id": "consumer",
                "type": "plugin",
                "config_path": str(consumer_config.resolve()),
                "runtime_enabled": True,
                "runtime_auto_start": True,
            }
            module.state.plugins["provider"] = {
                "id": "provider",
                "type": "plugin",
                "config_path": str(provider_config.resolve()),
                "runtime_enabled": True,
                "runtime_auto_start": True,
            }

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        service = module.PluginRegistryService()
        ordered = await service.list_autostart_plugin_ids()

        assert ordered == ["provider", "consumer"]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_refresh_plugin_marks_missing_simple_plugin_dependency_failed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _write_plugin_fixture(tmp_path, "consumer")
    config_path = root / "consumer" / "plugin.toml"
    config_path.write_text(
        "\n".join(
            [
                "[plugin]",
                "id = 'consumer'",
                "name = 'consumer'",
                "type = 'plugin'",
                "entry = 'consumer_entry:DemoPlugin'",
                "version = '0.1.0'",
                "dependencies = ['missing_provider']",
                "",
                "[plugin_runtime]",
                "enabled = true",
                "auto_start = false",
                "",
            ]
        ),
        encoding="utf-8",
    )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins["consumer"] = {
                "id": "consumer",
                "name": "consumer",
                "config_path": str(config_path.resolve()),
                "runtime_enabled": True,
                "runtime_auto_start": False,
            }

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        payload = await module.PluginRegistryService().refresh_plugin("consumer")

        assert payload["success"] is True
        with module.state.acquire_plugins_read_lock():
            refreshed = dict(module.state.plugins["consumer"])
        assert refreshed["runtime_load_state"] == "failed"
        assert refreshed["runtime_load_error_type"] == "DependencyCheckFailed"
        assert refreshed["runtime_load_error_phase"] == "dependency_check"
        assert "missing_provider" in refreshed["runtime_load_error_message"]
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
@pytest.mark.parametrize("directory", ["demo-x", "vendor-bundle"])
@pytest.mark.parametrize("setting", ["enabled", "auto_start"])
async def test_unique_manifest_keeps_declared_id_preferences(monkeypatch, tmp_path, directory, setting):
    root = tmp_path / "plugins"
    manifest = _write_ordered_plugin_fixture(root, "demo_x")
    manifest.parent.rename(root / directory)
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    if setting == "enabled":
        runtime_overrides.set_runtime_override("demo_x", False)
    else:
        runtime_overrides.set_runtime_auto_start_override("demo_x", False)
    registry = module.PluginRegistryService()
    assert (await registry.refresh_registry())["failed"] == []
    await registry.refresh_plugin("demo_x")
    with module.state.acquire_plugins_read_lock():
        meta = module.state.plugins["demo_x"]
        assert meta[f"runtime_{setting}"] is False
        assert meta["runtime_override_key"] == "demo_x"


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["legacy", "toggle", "restart"])
async def test_first_conflict_keeps_existing_noncanonical_install_preference(monkeypatch, tmp_path, first):
    from plugin.server.application.plugins import lifecycle_service

    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo_x")
    original = primary.parent.rename(root / "demo-x")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    registry = module.PluginRegistryService()
    if first == "legacy":
        runtime_overrides.set_runtime_override("demo_x", False)
    assert (await registry.refresh_registry())["failed"] == []
    if first == "toggle":
        monkeypatch.setattr(lifecycle_service, "PLUGIN_SYNC_AUTO_START_ON_TOGGLE", True)
        lifecycle_service._persist_user_runtime_intent("demo_x", False)
    if first == "restart":
        await lifecycle_service.PluginLifecycleService().set_plugin_auto_start("demo_x", False)
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        runtime_overrides.reset_cache_for_testing()
    shutil.copytree(original, primary.parent)
    field = "runtime_auto_start" if first == "restart" else "runtime_enabled"
    for _ in range(2):
        assert (await registry.refresh_registry())["failed"] == []
        with module.state.acquire_plugins_write_lock():
            assert {
                Path(meta["config_path"]).parent.name: meta[field]
                for meta in module.state.plugins.values()
            } == {"demo-x": False, "demo_x": True}
            module.state.plugins.clear()
        runtime_overrides.reset_cache_for_testing()


@pytest.mark.asyncio
@pytest.mark.parametrize("discovery", ["unrelated", "ordering", "original", "failed_scan"])
async def test_toggle_after_partial_discovery_updates_original_source(monkeypatch, tmp_path, discovery):
    from plugin.server.application.plugins import lifecycle_service

    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo_x")
    original = primary.parent.rename(root / "demo-x")
    _write_ordered_plugin_fixture(root, "independent")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    registry = module.PluginRegistryService()
    lifecycle = lifecycle_service.PluginLifecycleService()
    assert (await registry.refresh_registry())["failed"] == []
    await lifecycle.set_plugin_auto_start("demo_x", False)
    shutil.copytree(original, primary.parent)
    if discovery == "unrelated":
        await registry.refresh_plugin("independent")
    elif discovery == "original":
        await registry.refresh_plugin("demo_x")
    elif discovery == "failed_scan":
        build = module._build_discovery_record_safely

        def skip_demo(path, ctx):
            if ctx.pid == "demo_x":
                return None, module.PluginDiscoveryFailure(ctx.pid, path, "unreadable")
            return build(path, ctx)

        with monkeypatch.context() as fault:
            fault.setattr(module, "_build_discovery_record_safely", skip_demo)
            assert len((await registry.refresh_registry())["failed"]) == 2
    else:
        module._build_ordered_plugin_ids_sync()
    if discovery in ("unrelated", "ordering"):
        assert runtime_overrides.get_runtime_auto_start_override("demo_x") is False
    await lifecycle.set_plugin_auto_start("demo_x", True)
    assert (await registry.refresh_registry())["failed"] == []
    key = runtime_overrides.runtime_override_key("demo_x", original / "plugin.toml", conflicting=True)
    assert runtime_overrides.get_runtime_auto_start_override(key) is True
    assert runtime_overrides.get_runtime_auto_start_override("demo_x") is None
    with module.state.acquire_plugins_read_lock():
        assert all(meta["runtime_auto_start"] is True for meta in module.state.plugins.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["autostart", "start"])
async def test_unreadable_source_preferences_cannot_redirect_writes_to_bare_id(monkeypatch, tmp_path, action):
    from plugin.server.application.plugins import lifecycle_service
    from plugin.server.infrastructure.autostart_approvals import is_autostart_approved, mark_autostart_pending

    root = _write_plugin_fixture(tmp_path, "demo")
    manifest = root / "demo" / "plugin.toml"
    source = runtime_overrides.runtime_override_key("demo", manifest, conflicting=True)
    runtime_overrides.set_runtime_auto_start_override(source, False)
    assert mark_autostart_pending("demo")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    registry = module.PluginRegistryService()
    lifecycle = lifecycle_service.PluginLifecycleService()

    def unreadable():
        raise runtime_overrides.RuntimeOverrideReadError("temporary read failure")

    with monkeypatch.context() as fault:
        fault.setattr(runtime_overrides, "load_runtime_overrides", unreadable)
        assert (await registry.refresh_registry())["failed"] == []
    # Storage has recovered, but this registration still has no verified key.
    with pytest.raises(module.ServerDomainError) as error:
        if action == "autostart":
            await lifecycle.set_plugin_auto_start("demo", True)
        else:
            lifecycle_service._persist_user_runtime_intent("demo", True)
    assert error.value.code == "PLUGIN_RUNTIME_PREFERENCE_PERSIST_FAILED"
    assert runtime_overrides.get_runtime_override_entry("demo") is None
    assert runtime_overrides.get_runtime_auto_start_override(source) is False
    assert not is_autostart_approved("demo")

    assert (await registry.refresh_registry())["failed"] == []
    await lifecycle.set_plugin_auto_start("demo", True)
    assert (await registry.refresh_registry())["failed"] == []
    assert runtime_overrides.get_runtime_override_entry("demo") is None
    assert runtime_overrides.get_runtime_auto_start_override(source) is True
    assert is_autostart_approved("demo")
    with module.state.acquire_plugins_read_lock():
        assert module.state.plugins["demo"]["runtime_auto_start"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read", "write"])
async def test_unwritable_conflict_keeps_old_preferences_and_refreshes_other_plugins(monkeypatch, tmp_path, failure):
    from plugin.server.application.plugins import lifecycle_service

    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo_x")
    original = primary.parent.rename(root / "demo-x")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    registry = module.PluginRegistryService()
    assert (await registry.refresh_registry())["failed"] == []
    monkeypatch.setattr(lifecycle_service, "PLUGIN_SYNC_AUTO_START_ON_TOGGLE", True)
    lifecycle_service._persist_user_runtime_intent("demo_x", False)
    assert (await registry.refresh_registry())["failed"] == []
    assert runtime_overrides.get_runtime_override("demo_x") is False
    shutil.copytree(original, primary.parent)
    _write_ordered_plugin_fixture(root, "independent")

    def unwritable(_apply):
        raise runtime_overrides.RuntimeOverrideWriteError("disk full")

    def unreadable():
        raise runtime_overrides.RuntimeOverrideReadError("read failed")

    with monkeypatch.context() as blocked:
        if failure == "read":
            blocked.setattr(runtime_overrides, "_load_host_snapshot", unreadable)
        else:
            blocked.setattr(runtime_overrides, "_mutate_host_state", unwritable)
        result = await registry.refresh_registry()
        assert [failure["plugin_id"] for failure in result["failed"]] == ["demo_x"]
        assert ("read failed" if failure == "read" else "disk full") in result["failed"][0]["error"]
        assert "independent" in module._build_ordered_plugin_ids_sync()
        with pytest.raises(module.ServerDomainError) as exc:
            await registry.refresh_plugin("demo_x")
        assert exc.value.code == "PLUGIN_RUNTIME_PREFERENCE_PERSIST_FAILED"
        await registry.refresh_plugin("independent")
        with module.state.acquire_plugins_read_lock():
            assert set(module.state.plugins) == {"demo_x", "independent"}
            old = module.state.plugins["demo_x"]
            assert Path(old["config_path"]).parent == original
            assert old["runtime_enabled"] is False
            assert old["runtime_override_key"] == "demo_x"

    assert runtime_overrides.get_runtime_override("demo_x") is False
    assert (await registry.refresh_registry())["failed"] == []
    with module.state.acquire_plugins_read_lock():
        assert {
            Path(meta["config_path"]).parent.name: meta["runtime_enabled"]
            for meta in module.state.plugins.values()
        } == {"demo-x": False, "demo_x": True, "independent": True}


@pytest.mark.asyncio
async def test_alias_refresh_checks_declared_group_before_replacing_preferences(monkeypatch, tmp_path):
    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo")
    copy = shutil.copytree(primary.parent, root / "demo_copy") / "plugin.toml"
    _write_ordered_plugin_fixture(root, "independent")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    source = runtime_overrides.runtime_override_key("demo", copy, conflicting=True)
    runtime_overrides.set_runtime_override(source, False, auto_start=False)
    registry = module.PluginRegistryService()
    assert (await registry.refresh_registry())["failed"] == []

    damaged = tmp_path / "corrupt_host_state.json"
    damaged.write_text("{broken json", encoding="utf-8")
    store = runtime_overrides.HostStateStore(path=damaged)
    store.refresh_if_changed()
    assert store.corrupt_locked
    with monkeypatch.context() as fault:
        fault.setattr(runtime_overrides, "_store", lambda: store)
        with pytest.raises(module.ServerDomainError) as exc:
            await registry.refresh_plugin("demo_1")
        assert exc.value.code == "PLUGIN_RUNTIME_PREFERENCE_PERSIST_FAILED"
        await registry.refresh_plugin("independent")
    with module.state.acquire_plugins_read_lock():
        meta = module.state.plugins["demo_1"]
        assert Path(meta["config_path"]) == copy
        assert meta["runtime_override_key"] == source
        assert not meta["runtime_enabled"] and not meta["runtime_auto_start"]
    await registry.refresh_plugin("demo_1")
    with module.state.acquire_plugins_read_lock():
        assert module.state.plugins["demo_1"]["runtime_override_key"] == source


@pytest.mark.parametrize("conflicting", [False, True])
@pytest.mark.parametrize("readable", [False, True])
def test_parse_uses_single_preference_snapshot(monkeypatch, tmp_path, conflicting, readable):
    manifest = _write_ordered_plugin_fixture(tmp_path, "demo")
    source = runtime_overrides.runtime_override_key("demo", manifest, conflicting=True)
    reads = []

    def read():
        reads.append(True)
        if not readable:
            raise runtime_overrides.RuntimeOverrideReadError("read failed")
        return {source: {"enabled": False, "auto_start": False}} if len(reads) == 1 else {}

    monkeypatch.setattr(runtime_overrides, "load_runtime_overrides", read)
    ctx = module._parse_single_plugin_config(
        manifest, set(), module.logger, materialize_runtime_config=False, conflicting=conflicting,
    )
    assert ctx is not None
    assert ctx.runtime_override_key == (source if readable else "")
    assert (ctx.enabled, ctx.auto_start) == (not readable, not readable)
    assert len(reads) == 1


def test_conflicting_recheck_does_not_borrow_the_canonical_switches(tmp_path):
    manifest = _write_ordered_plugin_fixture(tmp_path, "demo")
    runtime_overrides.set_runtime_override("demo", True, auto_start=True)
    assert runtime_overrides.recheck_start_preferences(
        "demo", manifest, enabled=False, auto_start=False, conflicting=True,
    ) == (False, False)


def test_conflicting_owner_uses_the_same_snapshot_as_the_toggles(monkeypatch, tmp_path):
    owner = runtime_overrides.runtime_override_key("demo", tmp_path / "demo/plugin.toml", conflicting=True)
    runtime_overrides.set_runtime_override("demo", False, preference_source=owner)
    store = runtime_overrides._store()
    monkeypatch.setattr(store, "get_runtime_record", lambda _pid: pytest.fail("split owner read"))
    assert not runtime_overrides.separate_conflicting_preferences("demo", {owner}, registered_source=None)
    assert runtime_overrides.load_runtime_overrides() == {owner: False}


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["two-roots", "two-renamed", "canonical-and-copy", "removed-owner"])
async def test_cold_conflict_warns_only_for_unused_legacy_preferences(monkeypatch, tmp_path, caplog, layout):
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        directory = _write_plugin_fixture(root, "demo") / "demo"
        if layout == "two-renamed" or (layout == "canonical-and-copy" and root == second):
            directory.rename(directory.with_name("copy"))
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (first / "plugins", second / "plugins"))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    owner = None
    if layout == "removed-owner":
        owner = runtime_overrides.runtime_override_key(
            "demo", tmp_path / "deleted" / "demo" / "plugin.toml", conflicting=True,
        )
    runtime_overrides.set_runtime_auto_start_override("demo", True, preference_source=owner)
    runtime_overrides.reset_cache_for_testing()

    caplog.clear()
    assert (await module.PluginRegistryService().refresh_registry())["failed"] == []
    with module.state.acquire_plugins_read_lock():
        enabled = {
            Path(meta["config_path"]).parent.parent.parent: meta["runtime_auto_start"]
            for meta in module.state.plugins.values()
        }
    assert enabled == {first: layout == "canonical-and-copy", second: False}
    assert runtime_overrides.load_runtime_overrides() == {"demo": {"auto_start": True}}
    warnings = [r.getMessage() for r in caplog.records if "unassigned legacy preferences" in r.getMessage()]
    if layout == "canonical-and-copy":
        assert not warnings
    else:
        assert len(warnings) == 1
        assert "demo" in warnings[0] and str(tmp_path) not in warnings[0]


@pytest.mark.asyncio
async def test_kebab_copy_does_not_inherit_another_installs_preferences(monkeypatch, tmp_path):
    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo_x")
    shutil.copytree(primary.parent, root / "demo-x")
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    runtime_overrides.set_runtime_override("demo_x", False, auto_start=False)
    registry = module.PluginRegistryService()
    assert (await registry.refresh_registry())["failed"] == []
    with module.state.acquire_plugins_read_lock():
        assert {
            Path(meta["config_path"]).parent.name: meta["runtime_enabled"]
            for meta in module.state.plugins.values()
        } == {"demo_x": False, "demo-x": True}


@pytest.mark.asyncio
async def test_runtime_settings_follow_a_conflicting_source_after_renumbering(monkeypatch, tmp_path):
    from plugin.server.application.plugins import lifecycle_service

    root = tmp_path / "plugins"
    primary = _write_ordered_plugin_fixture(root, "demo")
    copy_dir = root / "demo_copy"
    shutil.copytree(primary.parent, copy_dir)
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    monkeypatch.setattr(lifecycle_service, "PLUGIN_SYNC_AUTO_START_ON_TOGGLE", True)
    registry = module.PluginRegistryService()
    lifecycle = lifecycle_service.PluginLifecycleService()

    async def rebuild():
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        runtime_overrides.reset_cache_for_testing()
        assert (await registry.refresh_registry())["failed"] == []

    def prefs():
        with module.state.acquire_plugins_read_lock():
            return {
                Path(meta["config_path"]).parent.name: (meta["runtime_enabled"], meta["runtime_auto_start"])
                for meta in module.state.plugins.values()
            }

    await rebuild()
    assert prefs() == {"demo": (True, True), "demo_copy": (True, True)}
    await lifecycle.set_plugin_auto_start("demo_1", False)
    await registry.refresh_plugin("demo_1")
    assert prefs() == {"demo": (True, True), "demo_copy": (True, False)}
    lifecycle_service._persist_user_runtime_intent("demo_1", False)
    await registry.refresh_registry()
    assert prefs() == {"demo": (True, True), "demo_copy": (False, False)}
    # A third copy takes the old suffix after a cold start.
    shutil.copytree(primary.parent, root / "demo_b")
    await rebuild()
    assert prefs() == {"demo": (True, True), "demo_b": (True, True), "demo_copy": (False, False)}
    # A failed approval must restore only the source-specific preferences.
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle_service, "is_autostart_approved", lambda key, **kw: key != "demo_2")
        patch.setattr(lifecycle_service, "clear_autostart_pending", lambda key: False)
        with pytest.raises(module.ServerDomainError) as error:
            await lifecycle.set_plugin_auto_start("demo_2", True)
        assert error.value.code == "PLUGIN_AUTOSTART_APPROVAL_PERSIST_FAILED"
    await rebuild()
    assert prefs() == {"demo": (True, True), "demo_b": (True, True), "demo_copy": (False, False)}
    await lifecycle.set_plugin_auto_start("demo_2", True)
    await lifecycle.set_plugin_auto_start("demo", False)
    await rebuild()
    assert prefs() == {"demo": (True, False), "demo_b": (True, True), "demo_copy": (True, True)}
    # After removing the original the first copy now runs under the base ID.
    shutil.rmtree(primary.parent)
    await rebuild()
    assert prefs() == {"demo_b": (True, True), "demo_copy": (True, True)}
    shutil.rmtree(root / "demo_b")
    await rebuild()
    assert prefs() == {"demo_copy": (True, True)}


@pytest.mark.asyncio
async def test_canonical_copies_in_two_custom_roots_keep_distinct_settings(monkeypatch, tmp_path):
    from plugin.server.application.plugins import lifecycle_service

    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        _write_ordered_plugin_fixture(root, "demo")
    monkeypatch.setattr(module.state, "plugins", {})
    monkeypatch.setattr(module.state, "_snapshot_cache", {})
    registry = module.PluginRegistryService()

    async def refresh(*roots):
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", roots)
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        runtime_overrides.reset_cache_for_testing()
        assert (await registry.refresh_registry())["failed"] == []
        with module.state.acquire_plugins_read_lock():
            return {
                Path(meta["config_path"]).parent.parent: meta["runtime_auto_start"]
                for meta in module.state.plugins.values()
            }

    assert await refresh(first, second) == {first: True, second: True}
    with module.state.acquire_plugins_read_lock():
        toggled = Path(module.state.plugins["demo_1"]["config_path"]).parent.parent
    await lifecycle_service.PluginLifecycleService().set_plugin_auto_start("demo_1", False)
    expected = {root: root != toggled for root in (first, second)}
    assert await refresh(first, second) == expected
    assert await refresh(second, first) == expected
    assert await refresh(toggled) == {toggled: False}


def test_runtime_preference_keys_preserve_canonical_install_identity(tmp_path):
    key = runtime_overrides.runtime_override_key
    assert key("demo", tmp_path / "builtin" / "demo" / "plugin.toml", conflicting=False) == "demo"
    assert key("demo", tmp_path / ".g" / "1234abcd" / "demo" / "plugin.toml", conflicting=False) == "demo"
    alias = key("demo", tmp_path / "demo_1" / "plugin.toml", conflicting=True)
    assert alias not in {"demo", "demo_1"}
    assert str(tmp_path) not in alias
    assert alias != key("different", tmp_path / "demo_1" / "plugin.toml", conflicting=True)


def test_conflicting_generation_keeps_settings_only_within_its_install_root(tmp_path):
    key = runtime_overrides.runtime_override_key

    def generation(root, version):
        return root / ".g" / version / "demo" / "plugin.toml"

    first = generation(tmp_path / "user", "11111111")
    second = generation(tmp_path / "user", "22222222")
    another = generation(tmp_path / "other", "22222222")
    runtime_overrides.set_runtime_auto_start_override(key("demo", first, conflicting=True), False)
    runtime_overrides.reset_cache_for_testing()
    assert runtime_overrides.get_runtime_auto_start_override(key("demo", second, conflicting=True)) is False
    assert runtime_overrides.get_runtime_auto_start_override(key("demo", another, conflicting=True)) is None
    assert key("demo", first, conflicting=True) == key("demo", second, conflicting=False)


@pytest.mark.asyncio
async def test_refresh_registry_registers_duplicate_declared_plugin_ids_with_runtime_suffix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "plugins"
    first_dir = root / "demo"
    second_dir = root / "demo_1"
    first_dir.mkdir(parents=True, exist_ok=True)
    second_dir.mkdir(parents=True, exist_ok=True)

    (tmp_path / "demo_entry.py").write_text(
        "\n".join(
            [
                "class DemoPlugin:",
                "    pass",
                "",
            ]
        ),
        encoding="utf-8",
    )
    for plugin_dir in (first_dir, second_dir):
        (plugin_dir / "plugin.toml").write_text(
            "\n".join(
                [
                    "[plugin]",
                    "id = 'demo'",
                    "name = 'demo'",
                    "type = 'plugin'",
                    "entry = 'demo_entry:DemoPlugin'",
                    "version = '0.1.0'",
                    "",
                    "[plugin_runtime]",
                    "enabled = true",
                    "auto_start = false",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)

    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()

        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (root,))

        service = module.PluginRegistryService()
        result = await service.refresh_registry()
        second_result = await service.refresh_registry()
        refreshed_duplicate = await service.refresh_plugin("demo_1")

        assert result["success"] is True
        assert result["failed"] == []
        assert result["added"] == ["demo", "demo_1"]
        assert second_result["success"] is True
        assert second_result["failed"] == []
        assert second_result["added"] == []
        assert second_result["unchanged"] == ["demo", "demo_1"]
        assert refreshed_duplicate["success"] is True
        assert refreshed_duplicate["plugin_id"] == "demo_1"
        assert refreshed_duplicate["status"] == "unchanged"

        with module.state.acquire_plugins_read_lock():
            first_meta = dict(module.state.plugins["demo"])
            second_meta = dict(module.state.plugins["demo_1"])

        assert Path(first_meta["config_path"]).parent.name == "demo"
        assert Path(second_meta["config_path"]).parent.name == "demo_1"
        assert first_meta["id"] == "demo"
        assert second_meta["id"] == "demo_1"
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_user_source_shadows_builtin_without_suffix_and_builtin_recovers_after_uninstall(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    builtin_root = tmp_path / "builtin" / "plugins"
    user_root = tmp_path / "user" / "plugins"
    (tmp_path / "shadow_entry.py").write_text(
        "class Plugin:\n    pass\n",
        encoding="utf-8",
    )

    def write_source(root: Path, version: str) -> Path:
        plugin_dir = root / "study_companion"
        plugin_dir.mkdir(parents=True)
        config = plugin_dir / "plugin.toml"
        config.write_text(
            "\n".join(
                [
                    "[plugin]",
                    "id = 'study_companion'",
                    "name = 'Study Companion'",
                    "type = 'plugin'",
                    "entry = 'shadow_entry:Plugin'",
                    f"version = '{version}'",
                    "",
                    "[plugin_runtime]",
                    "enabled = true",
                    "auto_start = false",
                ]
            ),
            encoding="utf-8",
        )
        return config

    builtin_config = write_source(builtin_root, "0.1.5")
    user_config = write_source(user_root, "0.1.6")
    hidden_staging = user_root / ".neko_override_staging_test"
    shutil.copytree(user_config.parent, hidden_staging)
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        monkeypatch.setattr(module, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_root, builtin_root))

        service = module.PluginRegistryService()
        installed = await service.refresh_registry()

        assert installed["success"] is True
        assert installed["shadowed"] == [
            {
                "plugin_id": "study_companion",
                "config_path": str(builtin_config),
                "source": "builtin",
            }
        ]
        with module.state.acquire_plugins_read_lock():
            market_meta = dict(module.state.plugins["study_companion"])
            assert "study_companion_1" not in module.state.plugins
        assert market_meta["version"] == "0.1.6"
        assert market_meta["runtime_override_key"] == "study_companion"
        assert market_meta["effective_source"] == "user"
        assert market_meta["builtin_version"] == "0.1.5"
        assert Path(market_meta["config_path"]) == user_config

        shutil.rmtree(user_config.parent)
        restored = await service.refresh_registry()

        assert restored["success"] is True
        with module.state.acquire_plugins_read_lock():
            builtin_meta = dict(module.state.plugins["study_companion"])
            assert "study_companion_1" not in module.state.plugins
        assert builtin_meta["version"] == "0.1.5"
        assert builtin_meta["runtime_override_key"] == "study_companion"
        assert builtin_meta["effective_source"] == "builtin"
        assert Path(builtin_meta["config_path"]) == builtin_config
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_noncanonical_user_conflict_keeps_builtin_declared_id_and_runtime_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    plugin_id = "demo"
    builtin_root = tmp_path / "builtin" / "plugins"
    user_root = tmp_path / "user" / "plugins"
    builtin_config = _write_package_plugin_fixture(builtin_root, plugin_id)
    user_config = _write_package_plugin_fixture(
        user_root,
        "old_name",
        plugin_id=plugin_id,
    )
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        monkeypatch.setattr(module, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_root, builtin_root))

        result = await module.PluginRegistryService().refresh_registry()
        _contexts, contexts_by_id = module._collect_plugin_contexts_from_roots_sync(
            (user_root, builtin_root),
        )

        assert result["success"] is True, result
        assert result["shadowed"] == []
        with module.state.acquire_plugins_read_lock():
            builtin_meta = dict(module.state.plugins[plugin_id])
            legacy_meta = dict(module.state.plugins[f"{plugin_id}_1"])
        assert Path(builtin_meta["config_path"]) == builtin_config
        assert builtin_meta["effective_source"] == "builtin"
        assert Path(legacy_meta["config_path"]) == user_config
        assert legacy_meta["effective_source"] == "user"
        assert contexts_by_id[plugin_id].toml_path == builtin_config
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_noncanonical_user_conflict_cannot_replace_canonical_user_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    plugin_id = "demo"
    builtin_root = tmp_path / "builtin" / "plugins"
    user_root = tmp_path / "user" / "plugins"
    builtin_config = _write_package_plugin_fixture(builtin_root, plugin_id)
    user_config = _write_package_plugin_fixture(user_root, plugin_id)
    legacy_config = _write_package_plugin_fixture(
        user_root,
        "old_name",
        plugin_id=plugin_id,
    )
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        monkeypatch.setattr(module, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_root, builtin_root))

        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True, result
        assert result["shadowed"] == [
            {
                "plugin_id": plugin_id,
                "config_path": str(builtin_config),
                "source": "builtin",
            }
        ]
        with module.state.acquire_plugins_read_lock():
            effective = dict(module.state.plugins[plugin_id])
            legacy = dict(module.state.plugins[f"{plugin_id}_1"])
        assert Path(effective["config_path"]) == user_config
        assert effective["effective_source"] == "user"
        assert Path(legacy["config_path"]) == legacy_config
        assert legacy["effective_source"] == "user"
        assert "shadowed_builtin_path" not in legacy
        assert "builtin_version" not in legacy
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_canonical_user_override_precedes_earlier_legacy_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    plugin_id = "demo"
    builtin_root = tmp_path / "builtin" / "plugins"
    user_root = tmp_path / "user" / "plugins"
    builtin_config = _write_package_plugin_fixture(builtin_root, plugin_id)
    legacy_config = _write_package_plugin_fixture(
        user_root,
        "aaa_legacy",
        plugin_id=plugin_id,
    )
    user_config = _write_package_plugin_fixture(user_root, plugin_id)
    plugins_backup = copy.deepcopy(module.state.plugins)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        monkeypatch.setattr(module, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_root, builtin_root))

        result = await module.PluginRegistryService().refresh_registry()
        _contexts, contexts_by_id = module._collect_plugin_contexts_from_roots_sync(
            (user_root, builtin_root),
        )

        assert result["success"] is True, result
        assert result["shadowed"] == [
            {
                "plugin_id": plugin_id,
                "config_path": str(builtin_config),
                "source": "builtin",
            }
        ]
        with module.state.acquire_plugins_read_lock():
            effective = dict(module.state.plugins[plugin_id])
            legacy = dict(module.state.plugins[f"{plugin_id}_1"])
        assert Path(effective["config_path"]) == user_config
        assert effective["effective_source"] == "user"
        assert Path(legacy["config_path"]) == legacy_config
        assert legacy["effective_source"] == "user"
        assert contexts_by_id[plugin_id].toml_path == user_config
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
@pytest.mark.parametrize("alias_running", [True, False])
async def test_override_refresh_preserves_only_running_config_path_alias(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    alias_running: bool,
) -> None:
    plugin_id = "study_companion"
    alias_id = f"{plugin_id}_1"
    builtin_root = tmp_path / "builtin" / "plugins"
    user_root = tmp_path / "user" / "plugins"
    (tmp_path / "alias_entry.py").write_text(
        "class Plugin:\n    pass\n",
        encoding="utf-8",
    )

    def write_source(root: Path, version: str) -> Path:
        plugin_dir = root / plugin_id
        plugin_dir.mkdir(parents=True)
        config_path = plugin_dir / "plugin.toml"
        config_path.write_text(
            "\n".join(
                [
                    "[plugin]",
                    f"id = '{plugin_id}'",
                    "name = 'Study Companion'",
                    "type = 'plugin'",
                    "entry = 'alias_entry:Plugin'",
                    f"version = '{version}'",
                    "",
                    "[plugin_runtime]",
                    "enabled = true",
                    "auto_start = false",
                ]
            ),
            encoding="utf-8",
        )
        return config_path

    builtin_config = write_source(builtin_root, "0.1.5")
    user_config = write_source(user_root, "0.1.6")
    plugins_backup = copy.deepcopy(module.state.plugins)
    hosts_backup = dict(module.state.plugin_hosts)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins[plugin_id] = {
                "id": plugin_id,
                "name": "Builtin Plugin",
                "config_path": str(builtin_config.resolve()),
                "runtime_enabled": True,
            }
            module.state.plugins[alias_id] = {
                "id": alias_id,
                "name": "Legacy Alias",
                "config_path": str(user_config.resolve()),
                "runtime_enabled": True,
            }
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            if alias_running:
                module.state.plugin_hosts[alias_id] = _AliveHost()
        stale_snapshot = module.state.get_plugins_snapshot_cached(force=True)
        assert alias_id in stale_snapshot

        monkeypatch.setattr(module, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
        monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_root, builtin_root))
        result = await module.PluginRegistryService().refresh_registry()

        assert result["success"] is True, result
        assert result["shadowed"] == [
            {
                "plugin_id": plugin_id,
                "config_path": str(builtin_config),
                "source": "builtin",
            }
        ]
        fresh_snapshot = module.state.get_plugins_snapshot_cached()
        canonical = fresh_snapshot[plugin_id]
        assert canonical["version"] == "0.1.6"
        assert canonical["effective_source"] == "user"
        assert Path(canonical["config_path"]) == user_config
        if alias_running:
            alias_meta = fresh_snapshot[alias_id]
            assert alias_meta["name"] == "Legacy Alias"
            assert alias_meta["runtime_source_missing"] is True
        else:
            assert alias_id not in fresh_snapshot
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            module.state.plugin_hosts.update(hosts_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup


@pytest.mark.asyncio
async def test_generation_switch_replaces_in_place_never_renames_and_clears_pending_gc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    user_exec_root = tmp_path / "exec"
    gen1_dir = user_exec_root / ".g" / "11111111" / "demo"
    gen2_dir = user_exec_root / ".g" / "22222222" / "demo"
    for target_dir, version in ((gen1_dir, "1.0.0"), (gen2_dir, "2.0.0")):
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "__init__.py").write_text("class DemoPlugin:\n    pass\n", encoding="utf-8")
        (target_dir / "plugin.toml").write_text(
            "\n".join(
                [
                    "[plugin]",
                    'id = "demo"',
                    'name = "demo"',
                    'type = "plugin"',
                    'entry = "plugins.demo:DemoPlugin"',
                    f'version = "{version}"',
                    "",
                    "[plugin_runtime]",
                    "enabled = true",
                    "auto_start = false",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        _write_packaged_metadata_fixture(target_dir, entry_ids=["ping"])

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    gen1_key = make_install_key("user", ".g/11111111/demo")
    gen2_key = make_install_key("user", ".g/22222222/demo")

    def _activate_gen1(doc: dict) -> None:
        doc.setdefault("installs", {})[gen1_key] = {
            "root_id": "user",
            "rel_code_path": ".g/11111111/demo",
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "vendor_key": None,
            "removed": False,
        }

    store.mutate(_activate_gen1)
    monkeypatch.setattr(
        "plugin.server.infrastructure.host_state_store.get_host_state_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.code_catalog.get_host_state_store",
        lambda: store,
    )
    monkeypatch.setattr(module, "PLUGIN_CONFIG_ROOTS", (user_exec_root,))

    plugins_backup = copy.deepcopy(module.state.plugins)
    hosts_backup = dict(module.state.plugin_hosts)
    cache_backup = copy.deepcopy(module.state._snapshot_cache)
    try:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()

        service = module.PluginRegistryService()
        first = await service.refresh_registry()
        assert first["success"] is True
        assert first["added"] == ["demo"]
        with module.state.acquire_plugins_read_lock():
            assert Path(module.state.plugins["demo"]["config_path"]).resolve() == (gen1_dir / "plugin.toml").resolve()
            assert "demo_1" not in module.state.plugins

        # Switch HostStateStore to gen2 while gen1 still lingers on disk in pending_gc.
        def _switch_to_gen2(doc: dict) -> None:
            doc["installs"][gen1_key]["removed"] = True
            doc["installs"][gen1_key]["removed_at"] = "2026-01-01T00:00:00Z"
            doc["installs"][gen2_key] = {
                "root_id": "user",
                "rel_code_path": ".g/22222222/demo",
                "plugin_id": "demo",
                "channel": "market",
                "reason": "user_requested",
                "vendor_key": None,
                "removed": False,
            }
            doc["pending_gc"] = [
                {
                    "kind": "code",
                    "rel_path": ".g/11111111/demo",
                    "plugin_id": "demo",
                    "enqueued_at": "2026-01-01T00:00:00Z",
                }
            ]

        store.mutate(_switch_to_gen2)

        upgraded = await service.refresh_registry()
        assert upgraded["success"] is True
        with module.state.acquire_plugins_read_lock():
            assert set(module.state.plugins.keys()) == {"demo"}
            assert "demo_1" not in module.state.plugins
            assert Path(module.state.plugins["demo"]["config_path"]).resolve() == (gen2_dir / "plugin.toml").resolve()
            assert module.state.plugins["demo"]["version"] == "2.0.0"

        # Uninstall gen2 into pending_gc while gen2/plugin.toml still sits briefly on disk.
        def _uninstall_gen2(doc: dict) -> None:
            doc["installs"][gen2_key]["removed"] = True
            doc["installs"][gen2_key]["removed_at"] = "2026-01-02T00:00:00Z"
            doc["pending_gc"].append(
                {
                    "kind": "code",
                    "rel_path": ".g/22222222/demo",
                    "plugin_id": "demo",
                    "enqueued_at": "2026-01-02T00:00:00Z",
                }
            )

        store.mutate(_uninstall_gen2)

        removed = await service.refresh_registry()
        assert removed["success"] is True
        assert removed["removed"] == ["demo"]
        with module.state.acquire_plugins_read_lock():
            assert "demo" not in module.state.plugins
    finally:
        with module.state.acquire_plugins_write_lock():
            module.state.plugins.clear()
            module.state.plugins.update(plugins_backup)
        with module.state.acquire_plugin_hosts_write_lock():
            module.state.plugin_hosts.clear()
            module.state.plugin_hosts.update(hosts_backup)
        with module.state._snapshot_cache_lock:
            module.state._snapshot_cache = cache_backup
