from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from plugin.neko_plugin_cli.public import build_plugin
from plugin.server.application.plugin_cli.service import (
    PluginCliService,
    _replacement_error_details,
)
from plugin.server.application.install_source.models import LockEntry
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionError,
    InstallTransactionRequest,
    PluginInstallationTransaction,
    transaction as replacement_transaction,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_install_key,
)

pytestmark = pytest.mark.plugin_unit


@pytest.fixture(autouse=True)
def _default_replacement_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    async def not_running(_plugin_id: str) -> bool:
        return False

    async def no_op(_plugin_id: str) -> None:
        return None

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", not_running)
    monkeypatch.setattr(replacement_transaction, "stop_plugin", no_op)
    monkeypatch.setattr(replacement_transaction, "start_plugin", no_op)


def _build_manual_takeover_manager(
    tmp_path: Path,
    *,
    plugins_root: Path,
    builtin_root: Path | None = None,
):
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
    )

    resolved_builtin = builtin_root or (tmp_path / "builtin")
    resolved_builtin.mkdir(parents=True, exist_ok=True)
    plugins_root.mkdir(parents=True, exist_ok=True)
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=resolved_builtin,
        user_root=plugins_root,
        scanner=PluginDirectoryScanner(resolved_builtin, plugins_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()
    mgr.reconcile()
    return mgr


def _manual_entry() -> LockEntry:
    return LockEntry(
        root_id="user",
        directory_name="demo",
        plugin_id="demo",
        channel="manual",
        reason="user_requested",
        installed_at="2026-08-29T00:00:00.000000Z",
        updated_at="2026-08-29T00:00:00.000000Z",
        last_seen_at="2026-08-29T00:00:00.000000Z",
    )


def _managed_entry(*, package_id: str = "demo") -> LockEntry:
    return replace(
        _manual_entry(),
        channel="imported",
        package_id=package_id,
    )


def _managed_manager(*, package_id: str = "demo") -> SimpleNamespace:
    entry = _managed_entry(package_id=package_id)
    return SimpleNamespace(
        entry_for_directory=lambda _path: entry,
        package_id_for_directory=lambda _path: entry.package_id,
    )


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (
            ValueError("payload hash mismatch between archive payload and metadata.toml"),
            "PLUGIN_PACKAGE_HASH_MISMATCH",
        ),
        (
            ValueError("plugin folder 'demo' does not match plugin.toml id 'other'"),
            "PLUGIN_PACKAGE_IDENTITY_MISMATCH",
        ),
        (
            ValueError(
                "package archive contains paths that are equivalent on common filesystems"
            ),
            "PLUGIN_PACKAGE_INVALID_ARCHIVE",
        ),
    ],
)
def test_package_validation_errors_use_stable_codes(
    error: Exception,
    expected_code: str,
) -> None:
    domain_error = PluginCliService()._domain_error_from_exception(error, action="inspect")

    assert domain_error.code == expected_code
    assert domain_error.status_code == 400


def _seed_active_generation(
    tmp_path: Path,
    plugin_id: str = "demo",
    version: str = "1.0.0",
) -> tuple[HostStateStore, PluginCodeCatalog, Path]:
    plugins_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=plugins_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    rel_code_path, target = catalog.allocate_generation_dir(plugin_id)
    (target / "plugin.toml").write_text(
        f'[plugin]\nid = "{plugin_id}"\nversion = "{version}"\n',
        encoding="utf-8",
    )

    def _seed(draft: dict[str, object]) -> None:
        installs = draft.setdefault("installs", {})
        assert isinstance(installs, dict)
        installs[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "channel": "imported",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": "2026-08-29T00:00:00.000000Z",
            "updated_at": "2026-08-29T00:00:00.000000Z",
            "last_seen_at": "2026-08-29T00:00:00.000000Z",
            "plugin_id": plugin_id,
            "removed": False,
        }

    store.mutate(_seed)
    return store, catalog, target


def test_hash_mismatch_reason_survives_upgrade_rollback() -> None:
    error = InstallTransactionError(
        stage="prepare",
        rollback_status="completed",
        cause=ServerDomainError(
            code="PLUGIN_PACKAGE_HASH_MISMATCH",
            message="package bytes do not match metadata",
            status_code=400,
        ),
    )

    assert _replacement_error_details(error) == {
        "stage": "prepare",
        "rollback_status": "completed",
        "cause_code": "PLUGIN_PACKAGE_HASH_MISMATCH",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["prepare", "validate_channel", "restart"])
async def test_safe_upgrade_restores_old_directory_after_each_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    store, catalog, target = _seed_active_generation(tmp_path)
    profile = tmp_path / "profiles" / "demo"
    profile.mkdir(parents=True)
    (profile / "default.toml").write_text("version = 1\n", encoding="utf-8")
    storage_root = tmp_path / "state"
    expected_state = {
        storage_root / "plugins" / "demo" / "config" / "plugin.toml": "user_config = true\n",
        storage_root / "plugins" / "demo" / "data" / "value.txt": "user data\n",
        storage_root / "plugins" / "demo" / "cache" / "value.txt": "cache data\n",
    }
    for path, content in expected_state.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    calls: list[str] = []
    start_attempts = 0
    staged_dirs: list[Path] = []

    async def is_running(plugin_id: str) -> bool:
        assert plugin_id == "demo"
        return True

    async def stop(plugin_id: str) -> None:
        calls.append(f"stop:{plugin_id}")

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        staged_dirs.append(new_plugin_dir)
        if failure_stage == "prepare":
            raise RuntimeError("prepare failed")
        new_plugin_dir.mkdir(parents=True, exist_ok=True)
        (new_plugin_dir / "plugin.toml").write_text(
            '[plugin]\nid = "demo"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        return {"ok": True}

    async def validate_new(_new_plugin_dir: Path) -> None:
        if failure_stage == "validate_channel":
            raise RuntimeError("validate_channel failed")

    async def start(plugin_id: str) -> None:
        nonlocal start_attempts
        start_attempts += 1
        calls.append(f"start:{plugin_id}")
        if failure_stage == "restart" and start_attempts == 1:
            raise RuntimeError("restart failed")

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", is_running)
    monkeypatch.setattr(replacement_transaction, "stop_plugin", stop)
    monkeypatch.setattr(replacement_transaction, "start_plugin", start)
    monkeypatch.setattr(replacement_transaction, "evict_replaced_plugin_modules", lambda _pid: None)
    monkeypatch.setattr(replacement_transaction, "revoke_hot_reload_recovery", lambda _pid: None)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        check_root_separation=False,
    )

    with pytest.raises(InstallTransactionError, match=failure_stage):
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                migrate_profiles=False,
            ),
            prepare_payload=prepare_payload,
            validate_channel_specific=validate_new,
        )

    assert 'version = "1.0.0"' in (target / "plugin.toml").read_text(encoding="utf-8")
    assert catalog.resolve_active_dir("demo", include_projects=False) == target
    assert (profile / "default.toml").read_text(encoding="utf-8") == "version = 1\n"
    if failure_stage == "restart":
        assert "stop:demo" in calls
        assert "start:demo" in calls
    for path, content in expected_state.items():
        assert path.read_text(encoding="utf-8") == content
    assert len(staged_dirs) == 1
    assert not staged_dirs[0].exists()


@pytest.mark.asyncio
async def test_safe_upgrade_replaces_plugin_and_cleans_backup_on_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, catalog, old_dir = _seed_active_generation(tmp_path)
    calls: list[str] = []

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        new_plugin_dir.mkdir(parents=True, exist_ok=True)
        (new_plugin_dir / "plugin.toml").write_text(
            '[plugin]\nid = "demo"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        return {"ok": True}

    orig_gc_run = replacement_transaction.PluginGarbageCollector.run

    def record_gc_run(self):
        calls.append("cleanup:gc")
        return orig_gc_run(self)

    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "stop_plugin",
        lambda plugin_id: _record(calls, f"stop:{plugin_id}"),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "start_plugin",
        lambda plugin_id: _record(calls, f"start:{plugin_id}"),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "evict_replaced_plugin_modules",
        lambda plugin_id: calls.append(f"evict:{plugin_id}"),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "revoke_hot_reload_recovery",
        lambda _plugin_id: None,
    )
    monkeypatch.setattr(replacement_transaction.PluginGarbageCollector, "run", record_gc_run)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        check_root_separation=False,
    )
    result = await tx.install_or_replace(
        InstallTransactionRequest(
            plugin_id="demo",
            channel="imported",
            migrate_profiles=False,
        ),
        prepare_payload=prepare_payload,
    )

    assert result.restarted is True
    assert result.rollback_status == "not_needed"
    assert 'version = "2.0.0"' in (result.plugin_dir / "plugin.toml").read_text(encoding="utf-8")
    assert calls == ["stop:demo", "evict:demo", "start:demo", "cleanup:gc"]
    assert not old_dir.exists()


@pytest.mark.asyncio
async def test_rollback_keeps_targets_that_were_not_backed_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, catalog, target = _seed_active_generation(tmp_path)
    profile = tmp_path / "profiles" / "demo"
    profile.mkdir(parents=True)
    (profile / "default.toml").write_text("user_value = true\n", encoding="utf-8")

    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )

    async def fail_install(_new_plugin_dir: Path) -> dict[str, object]:
        raise RuntimeError("boom")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        check_root_separation=False,
    )
    with pytest.raises(InstallTransactionError, match="prepare"):
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                migrate_profiles=False,
            ),
            prepare_payload=fail_install,
        )

    assert 'version = "1.0.0"' in (target / "plugin.toml").read_text(encoding="utf-8")
    assert (profile / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"


@pytest.mark.asyncio
async def test_safe_upgrade_removes_profile_created_by_failed_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation failure restores the original code directory and cleans up staged replacement."""
    store, catalog, target = _seed_active_generation(tmp_path)
    staged_dirs: list[Path] = []

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        staged_dirs.append(new_plugin_dir)
        new_plugin_dir.mkdir(parents=True, exist_ok=True)
        (new_plugin_dir / "plugin.toml").write_text(
            '[plugin]\nid = "demo"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        (new_plugin_dir / "new_only.txt").write_text("new", encoding="utf-8")
        return {"ok": True}

    async def validate_new(_new_plugin_dir: Path) -> None:
        raise RuntimeError("validation failed")

    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "stop_plugin",
        lambda _plugin_id: _async_none(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "start_plugin",
        lambda _plugin_id: _async_none(),
    )

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        check_root_separation=False,
    )
    with pytest.raises(InstallTransactionError, match="validate_channel"):
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                migrate_profiles=False,
            ),
            prepare_payload=prepare_payload,
            validate_channel_specific=validate_new,
        )

    assert 'version = "1.0.0"' in (target / "plugin.toml").read_text(encoding="utf-8")
    assert not (target / "new_only.txt").exists()
    assert len(staged_dirs) == 1
    assert not staged_dirs[0].exists()


async def _async_none() -> None:
    return None


async def _async_true() -> bool:
    return True


async def _async_false() -> bool:
    return False


async def _record(calls: list[str], value: str) -> None:
    calls.append(value)


def _write_plugin(root: Path, plugin_id: str, version: str) -> Path:
    plugin_dir = root / plugin_id
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        (
            "[plugin]\n"
            f'id = "{plugin_id}"\n'
            f'name = "{plugin_id}"\n'
            f'version = "{version}"\n'
            'type = "plugin"\n\n'
            f"[{plugin_id}]\n"
            "enabled = true\n"
        ),
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    return plugin_dir


def _rewrite_package_manifest_id(package_path: Path, package_id: str) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(package_path) as src:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "manifest.toml":
                manifest = data.decode("utf-8")
                data = manifest.replace('id = "demo"', f'id = "{package_id}"', 1).encode("utf-8")
            entries.append((info, data))

    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info, data in entries:
            dst.writestr(info, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("initially_pending", [False, True])
@pytest.mark.parametrize("fail_stage", ["prepare", "post_commit"])
async def test_manifestless_rollback_restores_preferences_independently_of_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    initially_pending: bool,
    fail_stage: str,
) -> None:
    """Manifestless replacement gates autostart atomically in CommitFlip and restores exact state on rollback."""
    from copy import deepcopy

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module
    from plugin.server.infrastructure import (
        autostart_approvals,
        host_state_store as hss,
        runtime_overrides,
    )

    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    target = plugins_root / "demo"
    (target / "data").mkdir(parents=True)
    sentinel = target / "data" / "user.txt"
    sentinel.write_text("retained", encoding="utf-8")

    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    hss.reset_host_state_store_for_testing()
    autostart_approvals._reset_cache_for_testing()
    runtime_overrides.reset_cache_for_testing()

    initial = {"demo": {"enabled": False, "auto_start": True}, "unrelated": False}
    runtime_overrides.set_runtime_override("demo", False, auto_start=True)
    runtime_overrides.set_runtime_override("unrelated", False)
    if initially_pending:
        assert autostart_approvals.mark_autostart_pending("demo") is True
    else:
        assert autostart_approvals.clear_autostart_pending("demo") is True

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")
    monkeypatch.setattr(plugin_settings, "PLUGIN_STATE_ROOT", tmp_path / "state")
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: _managed_manager())

    service = PluginCliService()
    if fail_stage == "prepare":
        def failed_extract(**_kwargs):
            raise RuntimeError("synthetic extract failure")

        monkeypatch.setattr(service, "_extract_single_plugin_into_dir_sync", failed_extract)
    else:
        evict_calls = {"count": 0}

        def fail_post_commit_evict(plugin_id: str) -> None:
            evict_calls["count"] += 1
            if evict_calls["count"] == 1:
                assert autostart_approvals.is_autostart_approved(plugin_id) is False
                assert runtime_overrides.get_runtime_auto_start_override(plugin_id) is False
                raise RuntimeError("synthetic post-commit failure")

        monkeypatch.setattr(
            replacement_transaction, "evict_replaced_plugin_modules", fail_post_commit_evict
        )

    plan = await service.plan_install(package=str(package_path))
    assert plan["manifestless_state"] is True
    with pytest.raises(ServerDomainError) as exc_info:
        await PluginCliService.install.__wrapped__(
            service,
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )
    assert exc_info.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert exc_info.value.details["rollback_status"] == "completed"
    expected = deepcopy(initial)
    assert runtime_overrides.load_runtime_overrides() == expected
    runtime_overrides.reset_cache_for_testing()
    assert runtime_overrides.load_runtime_overrides() == expected
    autostart_approvals._reset_cache_for_testing()
    assert autostart_approvals.is_autostart_approved("demo") is (not initially_pending)
    assert not list((plugins_root / ".g").glob("*/demo"))
    assert sentinel.read_text(encoding="utf-8") == "retained"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target_version", "expected_operation"),
    [
        ("2.0.0", "upgrade"),
        ("1.0.0", "reinstall"),
        ("0.5.0", "downgrade"),
    ],
)
async def test_service_replaces_with_new_same_or_old_version_without_touching_user_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_version: str,
    expected_operation: str,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", target_version)
    (source / "data").mkdir()
    (source / "data" / "resource.json").write_text("new-package-resource\n", encoding="utf-8")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / f"demo-{target_version}.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    installed_plugin = _write_plugin(plugins_root, "demo", "1.0.0")
    (installed_plugin / "data").mkdir()
    (installed_plugin / "data" / "resource.json").write_text(
        "old-package-resource\n",
        encoding="utf-8",
    )
    (installed_plugin / "data" / "removed.json").write_text(
        "removed-package-resource\n",
        encoding="utf-8",
    )
    profiles_root = tmp_path / "profiles"
    storage_root = tmp_path / "state"
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(storage_root))

    expected_state = {
        storage_root / "plugins" / "demo" / "config" / "plugin.toml": "user_config = true\n",
        storage_root / "plugins" / "demo" / "data" / "value.txt": "user data\n",
        storage_root / "plugins" / "demo" / "cache" / "value.txt": "cache data\n",
    }
    for path, content in expected_state.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    assert plan["action"] == expected_operation

    result = await service.install(
        package=str(package_path),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )

    assert result["operation"] == expected_operation
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.name == "demo"
    assert installed_dir.parent.parent == plugins_root / ".g"
    installed_manifest = (installed_dir / "plugin.toml").read_text(encoding="utf-8")
    assert f'version = "{target_version}"' in installed_manifest
    assert (installed_dir / "data" / "resource.json").read_text(
        encoding="utf-8"
    ) == "new-package-resource\n"
    assert not (installed_dir / "data" / "removed.json").exists()
    for path, content in expected_state.items():
        assert path.read_text(encoding="utf-8") == content


@pytest.mark.asyncio
async def test_service_rejects_changed_target_before_stopping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    target = _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "profiles"

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "demo"\nversion = "1.0.1"\n',
        encoding="utf-8",
    )
    stop_calls: list[str] = []

    async def unexpected_stop(plugin_id: str) -> None:
        stop_calls.append(plugin_id)

    monkeypatch.setattr(replacement_transaction, "stop_plugin", unexpected_stop)
    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

    assert exc_info.value.code == "PLUGIN_UPGRADE_PLAN_CHANGED"
    assert stop_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "unsafe_value"),
    [("directory_name", "../outside"), ("package_id", "../outside")],
)
async def test_service_rejects_unsafe_upgrade_plan_paths_before_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    unsafe_value: str,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "profiles"

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    plan[field] = unsafe_value

    async def unsafe_plan_install(**_kwargs: object) -> dict[str, object]:
        return plan

    backup_attempted = False

    async def unexpected_upgrade(**_kwargs: object) -> object:
        nonlocal backup_attempted
        backup_attempted = True
        return object()

    monkeypatch.setattr(service, "plan_install", unsafe_plan_install)
    monkeypatch.setattr(
        replacement_transaction.PluginInstallationTransaction,
        "install_or_replace",
        unexpected_upgrade,
    )

    with pytest.raises(ValueError, match=field):
        await service.install(
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

    assert backup_attempted is False


@pytest.mark.asyncio
async def test_service_backs_up_profile_by_package_id_during_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(source, package_path)
    _rewrite_package_manifest_id(package_path, "demo-package")

    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "profiles"
    profile_dir = profiles_root / "demo-package"
    profile_dir.mkdir(parents=True)
    (profile_dir / "default.toml").write_text("old_profile = true\n", encoding="utf-8")
    (profile_dir / "custom.toml").write_text("custom = true\n", encoding="utf-8")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(package_id="demo-package"),
    )

    async def not_running(_plugin_id: str) -> bool:
        return False

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", not_running)

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    assert plan["package_id"] == "demo-package"
    result = await service.install(
        package=str(package_path),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )

    assert result["operation"] == "upgrade"
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.name == "demo"
    assert installed_dir.parent.parent == plugins_root / ".g"
    assert 'version = "2.0.0"' in (installed_dir / "plugin.toml").read_text(encoding="utf-8")
    assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "old_profile = true\n"
    assert (profile_dir / "custom.toml").read_text(encoding="utf-8") == "custom = true\n"


@pytest.mark.asyncio
async def test_service_uses_custom_profile_root_with_recorded_package_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(source, package_path)
    _rewrite_package_manifest_id(package_path, "demo-package")

    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "current_profiles"
    custom_profiles_root = tmp_path / "recorded_profiles" / "custom"
    profile_dir = custom_profiles_root / "demo-package"
    profile_dir.mkdir(parents=True)
    (profile_dir / "custom.toml").write_text("custom = true\n", encoding="utf-8")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(package_id="demo-package"),
    )

    async def not_running(_plugin_id: str) -> bool:
        return False

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", not_running)

    service = PluginCliService()
    plan = await service.plan_install(
        package=str(package_path),
        profiles_root=str(custom_profiles_root),
        _allow_external_profiles_root=True,
    )

    assert plan["action"] == "upgrade"
    assert plan["installed_package_id"] == "demo-package"

    result = await service.install(
        package=str(package_path),
        profiles_root=str(custom_profiles_root),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
        _allow_external_profiles_root=True,
    )

    assert result["operation"] == "upgrade"
    assert (profile_dir / "custom.toml").read_text(encoding="utf-8") == "custom = true\n"


@pytest.mark.asyncio
async def test_service_rejects_legacy_package_rename_despite_stale_incoming_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(source, package_path)
    _rewrite_package_manifest_id(package_path, "new-package")

    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "profiles"
    stale_profile = profiles_root / "new-package"
    stale_profile.mkdir(parents=True)
    (stale_profile / "default.toml").write_text("stale = true\n", encoding="utf-8")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(package_id=""),
    )

    plan = await PluginCliService().plan_install(package=str(package_path))

    assert plan["action"] == "blocked"
    assert plan["reason"] == "package_id_change"
    assert plan["installed_package_id"] == "demo"
    assert (stale_profile / "default.toml").read_text(encoding="utf-8") == "stale = true\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("source_state", ["manager_missing", "entry_missing"])
async def test_local_replacement_fails_closed_when_manifest_ownership_is_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_state: str,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")
    manager = (
        None
        if source_state == "manager_missing"
        else SimpleNamespace(entry_for_directory=lambda _path: None)
    )
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    plan = await PluginCliService().plan_install(package=str(package_path))

    assert plan["action"] == "blocked"
    assert plan["reason"] == "install_source_ownership_unknown"
    assert plan["confirmation_token"] == ""
    assert plan["current_source"] == "unknown"


@pytest.mark.asyncio
async def test_local_manual_takeover_fails_closed_when_install_source_is_degraded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)
    manager._enter_degraded_locked("test_degraded")
    manager.reconcile()

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    plan = await PluginCliService().plan_install(package=str(package_path))

    assert plan["action"] == "blocked"
    assert plan["reason"] == "install_source_read_only"
    assert plan["confirmation_token"] == ""
    assert plan["current_source"] == "manual"
    assert plan["target_source"] == "imported"


@pytest.mark.asyncio
async def test_local_package_manual_takeover_requires_bound_plan_and_records_imported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    (manual_dir / "manual.py").write_text("ORIGINAL = True\n", encoding="utf-8")
    profiles_root = tmp_path / "profiles"
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))

    assert plan["reason"] == "manual_takeover"
    assert plan["current_source"] == "manual"
    assert plan["target_source"] == "imported"
    assert len(str(plan["confirmation_token"])) == 64

    result = await service.install(
        package=str(package_path),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )

    assert result["operation"] == "upgrade"
    entry = manager.find_active_user_entry("demo")
    assert entry is not None and entry.channel == "imported"
    assert not (manual_dir / "manual.py").exists()


@pytest.mark.asyncio
async def test_local_manual_takeover_reloads_ownership_inside_operation_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    sentinel = manual_dir / "manual.py"
    sentinel.write_text("ORIGINAL = True\n", encoding="utf-8")
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)
    load_calls = 0

    def reload_changed_owner() -> None:
        nonlocal load_calls
        load_calls += 1
        manager.host_state_store.mutate(
            lambda draft: draft["installs"][make_install_key("user", "demo")].update(
                {"channel": "imported", "package_id": "demo"}
            )
        )

    monkeypatch.setattr(manager, "load", reload_changed_owner)

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

    assert exc_info.value.code == "PLUGIN_UPGRADE_PLAN_CHANGED"
    assert load_calls == 1
    assert sentinel.read_text(encoding="utf-8") == "ORIGINAL = True\n"


@pytest.mark.asyncio
async def test_local_manual_takeover_leaves_unowned_package_profile_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    profile_dir = tmp_path / "profiles" / "demo"
    profile_dir.mkdir(parents=True)
    sentinel = profile_dir / "custom.toml"
    sentinel.write_text("belongs_to_user = true\n", encoding="utf-8")
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(
        plugin_settings,
        "USER_PACKAGE_PROFILES_ROOT",
        profile_dir.parent,
    )
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    monkeypatch.setattr(
        replacement_transaction, "plugin_is_running", lambda _plugin_id: _async_false(),
    )
    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))

    assert plan["action"] == "upgrade"
    assert plan["reason"] == "manual_takeover"
    result = await service.install(
        package=str(package_path), confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )
    assert result["profile_dir"] is None
    entry = manager.find_active_user_entry("demo")
    assert entry is not None and entry.channel == "imported"
    assert sentinel.read_text(encoding="utf-8") == "belongs_to_user = true\n"
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.is_dir()
    assert installed_dir.name == "demo"
    assert installed_dir.parent.parent == plugins_root / ".g"


@pytest.mark.asyncio
async def test_local_manual_takeover_revalidates_backup_after_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    sentinel = manual_dir / "manual.py"
    sentinel.write_text("confirmed = true\n", encoding="utf-8")
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(
        plugin_settings,
        "USER_PACKAGE_PROFILES_ROOT",
        tmp_path / "profiles",
    )
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )

    async def mutate_while_stopping(_plugin_id: str) -> None:
        sentinel.write_text("edited_during_stop = true\n", encoding="utf-8")

    monkeypatch.setattr(replacement_transaction, "stop_plugin", mutate_while_stopping)
    monkeypatch.setattr(
        replacement_transaction,
        "start_plugin",
        lambda _plugin_id: _async_none(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

    assert exc_info.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert sentinel.read_text(encoding="utf-8") == "edited_during_stop = true\n"
    entry = manager.find_active_user_entry("demo")
    assert entry is not None and entry.channel == "manual"


@pytest.mark.asyncio
async def test_local_package_takes_over_exact_manual_slot_alongside_builtin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    builtin_root = tmp_path / "builtin"
    builtin_dir = _write_plugin(builtin_root, "demo", "0.5.0")
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    (manual_dir / "manual.py").write_text("ORIGINAL = True\n", encoding="utf-8")
    manager = _build_manual_takeover_manager(
        tmp_path,
        plugins_root=plugins_root,
        builtin_root=builtin_root,
    )

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", tmp_path / "profiles")
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    result = await service.install(
        package=str(package_path),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )

    assert plan["action"] == "upgrade"
    assert plan["reason"] == "manual_takeover"
    assert result["operation"] == "upgrade"
    entry = manager.find_active_user_entry("demo")
    assert entry is not None and entry.channel == "imported"
    installed_dir = Path(result["installed_plugins"][0]["target_dir"])
    assert installed_dir.name == "demo"
    assert installed_dir.parent.parent == plugins_root / ".g"
    assert 'version = "2.0.0"' in (installed_dir / "plugin.toml").read_text(encoding="utf-8")
    assert 'version = "0.5.0"' in (builtin_dir / "plugin.toml").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_failed_local_manual_takeover_restores_directory_and_lock_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", "2.0.0")
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / "demo.neko-plugin"
    build_plugin(source, package_path)
    plugins_root = tmp_path / "plugins"
    manual_dir = _write_plugin(plugins_root, "demo", "1.0.0")
    sentinel = manual_dir / "manual.py"
    sentinel.write_text("ORIGINAL = True\n", encoding="utf-8")
    profiles_root = tmp_path / "profiles"
    manager = _build_manual_takeover_manager(tmp_path, plugins_root=plugins_root)
    original_entry = manager.find_active_user_entry("demo")
    assert original_entry is not None

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    async def running(_plugin_id: str) -> bool:
        return True

    async def stop(_plugin_id: str) -> None:
        return None

    async def fail_start(_plugin_id: str) -> None:
        raise RuntimeError("restart failed")

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", running)
    monkeypatch.setattr(replacement_transaction, "stop_plugin", stop)
    monkeypatch.setattr(replacement_transaction, "start_plugin", fail_start)

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))
    with pytest.raises(ServerDomainError) as exc_info:
        await service.install(
            package=str(package_path),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )

    assert exc_info.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert sentinel.read_text(encoding="utf-8") == "ORIGINAL = True\n"
    assert manager.find_active_user_entry("demo") == original_entry
    assert not (profiles_root / "demo").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("target_version", ["2.0.0", "1.0.0", "0.5.0"])
async def test_service_blocks_package_id_change_before_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_version: str,
) -> None:
    source = _write_plugin(tmp_path / "source", "demo", target_version)
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    package_path = packages_root / f"demo-{target_version}.neko-plugin"
    build_plugin(source, package_path)
    _rewrite_package_manifest_id(package_path, "new-package")

    plugins_root = tmp_path / "plugins"
    _write_plugin(plugins_root, "demo", "1.0.0")
    profiles_root = tmp_path / "profiles"
    old_profile = profiles_root / "old-package"
    old_profile.mkdir(parents=True)
    (old_profile / "default.toml").write_text("user_value = true\n", encoding="utf-8")

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", tmp_path / "builtin")
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(
        service_module,
        "get_install_source_manager",
        lambda: _managed_manager(package_id="old-package"),
    )

    service = PluginCliService()
    plan = await service.plan_install(package=str(package_path))

    assert plan["action"] == "blocked"
    assert plan["reason"] == "package_id_change"
    assert plan["package_id"] == "new-package"
    assert plan["installed_package_id"] == "old-package"
    assert (old_profile / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"


def test_is_manifestless_state_directory_allows_onedrive_cloud_placeholder_but_rejects_junction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import stat
    from plugin.server.application.plugin_cli.install_plan import is_manifestless_state_directory

    state_dir = tmp_path / "demo"
    cfg_dir = state_dir / "config"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "user.toml"
    cfg_file.write_text("k = 1\n", encoding="utf-8")

    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    cloud_tag = 0x9000001A
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    real_lstat = Path.lstat
    active_tag = cloud_tag

    def fake_lstat(self: Path):
        st = real_lstat(self)
        if self in {state_dir, cfg_dir, cfg_file}:
            attrs = (getattr(st, "st_file_attributes", 0) or 0) | reparse_flag
            tag = active_tag if self == cfg_dir else cloud_tag
            return SimpleNamespace(
                st_mode=st.st_mode,
                st_file_attributes=attrs,
                st_reparse_tag=tag,
            )
        return st

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.setattr(os.path, "islink", lambda _p: False)
    if hasattr(os.path, "isjunction"):
        monkeypatch.setattr(os.path, "isjunction", lambda _p: False)

    assert is_manifestless_state_directory(state_dir) is True

    active_tag = junction_tag
    assert is_manifestless_state_directory(state_dir) is False


@pytest.mark.asyncio
async def test_local_replacement_without_install_source_binds_unbound_grants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    plugins_root = tmp_path / "plugins"
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    profiles_root = tmp_path / "profiles"

    v1_pkg = packages_root / "demo-1.0.0.neko-plugin"
    v2_pkg = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(_write_plugin(tmp_path / "src_v1", "demo", "1.0.0"), v1_pkg)
    build_plugin(_write_plugin(tmp_path / "src_v2", "demo", "2.0.0"), v2_pkg)
    v1_sha = hashlib.sha256(v1_pkg.read_bytes()).hexdigest()

    import plugin.settings as plugin_settings

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(plugin_settings, "PLUGIN_STATE_ROOT", tmp_path / "state")

    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=plugins_root,
        scanner=PluginDirectoryScanner(builtin_root, plugins_root),
    )
    set_global_manager(manager)
    try:
        service = PluginCliService()
        await service.install(package=str(v1_pkg), install_source="imported")
        permission_service.permission_store.decide(
            "demo",
            "plugin_sdk.main_agent.memory:read",
            "granted",
            source=None,
        )
        assert permission_service.permission_store.read("demo").get("source") is None

        plan = await service.plan_install(package=str(v2_pkg))
        await service.install(
            package=str(v2_pkg),
            confirm_upgrade=True,
            confirmation_token=str(plan["confirmation_token"]),
        )
    finally:
        set_global_manager(None)

    bound = permission_service.permission_store.read("demo")
    assert bound.get("source") == PluginSource("imported", v1_sha).to_dict()


@pytest.mark.asyncio
async def test_local_replacement_without_install_source_resets_permissions_on_channel_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.infrastructure.host_state_store import make_default_permissions_entry

    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    plugins_root = tmp_path / "plugins"
    packages_root = tmp_path / "packages"
    packages_root.mkdir()
    profiles_root = tmp_path / "profiles"

    state_dir = plugins_root / "demo" / "config"
    state_dir.mkdir(parents=True)
    (state_dir / "user.toml").write_text("keep = true\n", encoding="utf-8")

    v2_pkg = packages_root / "demo-2.0.0.neko-plugin"
    build_plugin(_write_plugin(tmp_path / "src_v2", "demo", "2.0.0"), v2_pkg)

    store = HostStateStore(path=tmp_path / "host_state.json")

    def _seed(draft: dict[str, object]) -> None:
        plugins = draft.setdefault("plugins", {})
        assert isinstance(plugins, dict)
        perms = make_default_permissions_entry()
        perms["permissions"] = {
            "plugin_sdk.main_agent.memory:read": {
                "state": "granted",
                "condition": "in_use",
                "decided_at": "2026-08-29T00:00:00Z",
            }
        }
        plugins["demo"] = {
            "runtime": {"enabled": True, "auto_start": True, "autostart_gate": "approved"},
            "permissions": perms,
            "capability_analysis": {},
        }
        installs = draft.setdefault("installs", {})
        assert isinstance(installs, dict)
        installs[make_install_key("user", ".g/11111111/demo")] = {
            "root_id": "user",
            "rel_code_path": ".g/11111111/demo",
            "channel": "manual",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": "2026-08-29T00:00:00.000000Z",
            "updated_at": "2026-08-29T00:00:00.000000Z",
            "last_seen_at": "2026-08-29T00:00:00.000000Z",
            "plugin_id": "demo",
            "removed": False,
        }

    store.mutate(_seed)

    import plugin.settings as plugin_settings
    import plugin.server.application.plugin_cli.service as service_module

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", plugins_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(plugin_settings, "PLUGIN_STATE_ROOT", tmp_path / "state")
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: None)
    monkeypatch.setattr(service_module, "get_host_state_store", lambda: store)

    service = PluginCliService()
    plan = await service.plan_install(package=str(v2_pkg))
    assert plan["manifestless_state"] is True

    await service.install(
        package=str(v2_pkg),
        confirm_upgrade=True,
        confirmation_token=str(plan["confirmation_token"]),
    )

    after = store.snapshot()
    assert after["plugins"]["demo"]["permissions"]["permissions"] == {}
