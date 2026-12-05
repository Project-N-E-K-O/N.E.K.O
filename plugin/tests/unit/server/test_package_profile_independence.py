"""Managed installs leave package profile exports independent of runtime state."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from plugin import settings
from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.neko_plugin_cli.public import build_bundle, build_plugin, inspect_package, unpack_package
from plugin.server.application.install_source import (
    InstallSourceManager, PluginDirectoryScanner, get_install_source_manager, set_global_manager,
)
from plugin.server.application.plugin_cli import service as cli
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import replace, transaction, uninstall
from plugin.server.application.plugins import operation_lock
from plugin.server.application.plugins.operation_lock import plugin_operation_lock
from plugin.server.infrastructure import (
    autostart_approvals,
    config_paths,
    config_resolver,
    host_state_store as host_state_store_module,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.plugin_permissions import PluginSource
from plugin.server.infrastructure import authoring_project_store

pytestmark = pytest.mark.plugin_unit
PLUGIN_ID = "profile_independence_demo"


def _source(root: Path, plugin_id: str = PLUGIN_ID, version: str = "1.0.0") -> Path:
    source = root / plugin_id
    source.mkdir(parents=True)
    (source / "plugin.toml").write_text(
        f'[plugin]\nid="{plugin_id}"\nname="Profile independence demo"\n'
        f'version="{version}"\ntype="plugin"\n', encoding="utf-8",
    )
    (source / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "config.example.toml").write_text('[settings]\nvalue="default"\n', encoding="utf-8")
    (source / "profiles.toml").write_text(
        '[config_profiles]\nactive="custom"\n[config_profiles.files]\ncustom="profiles/custom.toml"\n',
        encoding="utf-8",
    )
    (source / "profiles").mkdir()
    (source / "profiles/custom.toml").write_text('[settings]\nvalue="custom"\n', encoding="utf-8")
    return source


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    user, builtin, packages, profiles, storage = [
        tmp_path / name for name in ("installed", "builtin", "packages", "package-profiles", "runtime")
    ]
    for key, path in (
        ("USER_PLUGIN_CONFIG_ROOT", user), ("BUILTIN_PLUGIN_CONFIG_ROOT", builtin),
        ("USER_PLUGIN_PACKAGES_ROOT", packages), ("USER_PACKAGE_PROFILES_ROOT", profiles),
        ("PLUGIN_STATE_ROOT", storage / "plugins"),
    ):
        monkeypatch.setattr(settings, key, path)
    monkeypatch.setattr(settings, "get_user_plugin_exec_root", lambda **_kwargs: user)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: storage / "plugins")
    packages.mkdir()
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    # Keep the real user workbench out of discovery and install planning.
    monkeypatch.setattr(authoring_project_store, "list_records", lambda: [])
    host_state_store_module.reset_host_state_store_for_testing()
    autostart_approvals._reset_cache_for_testing()
    shared_store = host_state_store_module.get_host_state_store()
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginPermissionStore

    monkeypatch.setattr(
        permission_service,
        "permission_store",
        PluginPermissionStore(
            source_resolver=permission_service.current_source,
            host_state_store=shared_store,
        ),
    )

    def layout(plugin_id, installed_dir, **_kwargs):
        return resolve_plugin_layout(plugin_id, installed_dir, storage_root=storage)

    for module in (cli, config_paths, config_resolver):
        monkeypatch.setattr(module, "resolve_plugin_layout", layout)

    async def no_runtime(*_args, **_kwargs):
        return False

    async def no_refresh(*_args, **_kwargs):
        return None

    monkeypatch.setattr(replace, "_plugin_is_running", no_runtime)
    monkeypatch.setattr(replace, "_evict_replaced_plugin_modules", lambda _id: None)
    monkeypatch.setattr(replace, "_revoke_hot_reload_recovery", lambda _id: None)
    monkeypatch.setattr(cli, "_refresh_committed_market_install", no_refresh)
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json", builtin_root=builtin, user_root=user,
        scanner=PluginDirectoryScanner(builtin, user),
        host_state_store=shared_store,
    )
    previous = get_install_source_manager()
    manager.load()
    set_global_manager(manager)
    monkeypatch.setattr(transaction, "_default_is_running", no_runtime)
    monkeypatch.setattr(transaction, "_default_remove_runtime_metadata", lambda _id: None)
    monkeypatch.setattr(transaction, "_default_clear_llm_tools", lambda _id: None)
    monkeypatch.setattr(transaction, "_default_refresh_registry", no_refresh)
    try:
        yield SimpleNamespace(
            root=tmp_path, user=user, builtin=builtin, packages=packages, profiles=profiles,
            storage=storage, layout=layout, manager=manager, service=cli.PluginCliService(),
        )
    finally:
        set_global_manager(previous)


def _code_catalog(env) -> PluginCodeCatalog:
    return PluginCodeCatalog(
        user_exec_root=env.user,
        builtin_root=env.builtin,
        host_state_store=env.manager.host_state_store,
        project_records_provider=lambda: [],
    )


def _find_active_dir(env, plugin_id: str = PLUGIN_ID) -> Path | None:
    return _code_catalog(env).resolve_active_dir(plugin_id, include_projects=False)


def _active_dir(env, plugin_id: str = PLUGIN_ID) -> Path:
    active = _find_active_dir(env, plugin_id)
    assert active is not None, f"active plugin dir missing for {plugin_id}"
    return active


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["imported", "market"])
@pytest.mark.parametrize("history", ["absent", "orphan", "legacy", "owned"])
async def test_install_uninstall_reinstall_preserves_state_and_ignores_package_profiles(
    environment, channel, history,
):
    env = environment
    package = env.packages / f"{PLUGIN_ID}.neko-plugin"
    build_plugin(_source(env.root / "source"), package)
    assert inspect_package(package).profile_names == ["default.toml"]
    profile = env.profiles / PLUGIN_ID
    if history != "absent":
        profile.mkdir(parents=True)
        (profile / "default.toml").write_bytes(b"legacy package configuration\r\n")
        if history in {"legacy", "owned"}:
            old = env.user / PLUGIN_ID
            old.mkdir(parents=True)
            env.manager.record_import(
                directory_path=old, package_filename=package.name, package_sha256="a" * 64,
                package_id=PLUGIN_ID, profile_dir=str(profile),
            )
            env.manager.mark_removed(directory_path=old)
            old.rmdir()
            if history == "legacy":
                state_path = env.manager.host_state_store.path
                doc = json.loads(state_path.read_text(encoding="utf-8"))
                for row in doc.get("install_source_aux_entries", []):
                    row.pop("profile_installed", None)
                    row.pop("profile_dir", None)
                for pentry in doc.get("plugins", {}).values():
                    inst = pentry.get("install") if isinstance(pentry, dict) else None
                    if isinstance(inst, dict):
                        inst.pop("profile_installed", None)
                        inst.pop("profile_dir", None)
                state_path.write_text(json.dumps(doc), encoding="utf-8")
                env.manager.host_state_store.refresh_if_changed(force=True)
                env.manager.load()
    before = {p.name: p.read_bytes() for p in profile.iterdir()} if profile.exists() else None

    async def install():
        if channel == "imported":
            return await env.service.install(package=str(package), install_source="imported")
        uploaded = await env.service.upload_and_install(
            filename=package.name, package_path=str(package),
            install_source_override={
                "channel": "market", "mode": "install",
                "market_detail": {
                    "plugin_market_id": PLUGIN_ID, "version": "1.0.0",
                    "package_url": "https://example.invalid/demo.neko-plugin",
                    "expected_plugin_toml_id": PLUGIN_ID,
                },
            },
        )
        return uploaded["unpack"]

    first = await install()
    assert first["profile_dir"] is None
    first_dir = _active_dir(env)
    layout = env.layout(PLUGIN_ID, first_dir)
    config = config_resolver.resolve_plugin_config_from_path(
        PLUGIN_ID, config_path=layout.manifest_path, validate_schema=False,
    )
    assert config["effective_config"]["settings"]["value"] == "custom"
    layout.config_path.write_text('[settings]\nvalue="user edit"\n', encoding="utf-8")
    for path in (layout.data_dir / "journal.txt", layout.cache_dir / "derived.bin"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"user state")
    state_before = {p: p.read_bytes() for p in (layout.config_path, layout.data_dir / "journal.txt", layout.cache_dir / "derived.bin")}
    removed = await uninstall.uninstall_plugin(PLUGIN_ID)
    assert removed.deleted_from_disk and removed.deleted_profile_dir is None
    assert not first_dir.exists()
    second = await install()
    assert second["profile_dir"] is None
    second_dir = _active_dir(env)
    assert (second_dir / "profiles/custom.toml").is_file()
    assert {p: p.read_bytes() for p in state_before} == state_before
    assert ({p.name: p.read_bytes() for p in profile.iterdir()} if profile.exists() else None) == before
    if history == "absent":
        assert not env.profiles.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_staging", [False, True])
async def test_unused_package_profile_root_can_be_a_file(environment, use_staging):
    env = environment
    env.profiles.write_bytes(b"reserved path")
    package = env.packages / f"{PLUGIN_ID}.neko-plugin"
    build_plugin(_source(env.root / "source"), package)
    result = await env.service.install(
        package=str(package), use_staging=use_staging, install_source="imported",
    )
    assert result["profile_dir"] is None
    assert result["profiles_root"] is None
    assert env.profiles.read_bytes() == b"reserved path"
    assert (_active_dir(env) / "plugin.toml").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("next_version", ["1.0.0", "2.0.0"], ids=["reinstall", "upgrade"])
@pytest.mark.parametrize("fail_validation", [False, True], ids=["success", "rollback"])
async def test_local_replacement_keeps_runtime_and_named_profiles(
    environment, monkeypatch, next_version, fail_validation,
):
    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    target = _active_dir(env)
    named_profile = target / "profiles/custom.toml"
    named_profile.write_bytes(b'[settings]\nvalue="edited named profile"\n')
    layout = env.layout(PLUGIN_ID, target)
    config_resolver.resolve_plugin_config_from_path(
        PLUGIN_ID, config_path=layout.manifest_path, validate_schema=False,
    )
    layout.config_path.write_bytes(b'[settings]\nvalue="runtime edit"\n')
    sentinel = env.profiles / PLUGIN_ID / "default.toml"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"old package export")
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version=next_version), package)
    plan = await env.service.plan_install(package=str(package))
    assert plan["action"] == ("reinstall" if next_version == "1.0.0" else "upgrade")
    if fail_validation:
        def reject_new_code(_plugin_id, _plugin_dir):
            raise RuntimeError("injected post-install validation failure")

        monkeypatch.setattr(transaction, "validate_generation_manifest", reject_new_code)
    arguments = dict(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )
    if fail_validation:
        with pytest.raises(ServerDomainError) as captured:
            await env.service.install(**arguments)
        assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
        assert captured.value.details["stage"] == "validate"
        assert captured.value.details["rollback_status"] == "completed"
        assert named_profile.read_bytes() == b'[settings]\nvalue="edited named profile"\n'
    else:
        result = await env.service.install(**arguments)
        assert result["profile_dir"] is None
        migrated_profile = layout.config_path.parent / "profiles/custom.toml"
        assert migrated_profile.read_bytes() == b'[settings]\nvalue="edited named profile"\n'
    active_after = _active_dir(env)
    assert layout.config_path.read_bytes() == b'[settings]\nvalue="runtime edit"\n'
    assert sentinel.read_bytes() == b"old package export"
    assert (active_after / "plugin.toml").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("retained", [False, True])
async def test_degraded_lock_creates_no_package_profile_and_reimport_succeeds(
    environment, retained, monkeypatch
):
    from plugin.server.application.plugins import capability_analysis_service

    # This test moves the directory directly instead of using the uninstall transaction.
    monkeypatch.setattr(capability_analysis_service.analysis_service, "installed", lambda _root: None)
    env = environment
    package = env.packages / f"{PLUGIN_ID}.neko-plugin"
    build_plugin(_source(env.root / "source"), package)
    sentinel = env.profiles / PLUGIN_ID / "default.toml"
    if retained:
        sentinel.parent.mkdir(parents=True)
        sentinel.write_bytes(b"unowned legacy export")
    # A directory in place of the legacy lock enters uniform fail-closed
    # corrupt_locked on the shared HostStateStore: install refuses cleanly
    # without creating a package profile, and reimport succeeds once recovered.
    env.manager.lock_path.mkdir()
    env.manager.load()
    assert env.manager.is_degraded
    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(package=str(package), install_source="imported")
    assert captured.value.code == "PLUGIN_AUTOSTART_GATE_UNAVAILABLE"
    assert _find_active_dir(env) is None
    if retained:
        assert sentinel.read_bytes() == b"unowned legacy export"
    else:
        assert not env.profiles.exists()
    env.manager.lock_path.rmdir()
    env.manager.host_state_store.reset_cache()
    env.manager.load()
    assert not env.manager.is_degraded
    reinstalled = await env.service.install(package=str(package), install_source="imported")
    assert reinstalled["profile_dir"] is None
    assert (_active_dir(env) / "plugin.toml").is_file()
    if retained:
        assert sentinel.read_bytes() == b"unowned legacy export"
    else:
        assert not env.profiles.exists()


@pytest.mark.asyncio
async def test_bundle_installs_without_claiming_shared_package_profile(environment):
    env = environment
    package = env.packages / "demo.neko-bundle"
    build_bundle(
        [_source(env.root / "source-a", "profile_member_a"), _source(env.root / "source-b", "profile_member_b")],
        package, bundle_id="shared_profile_bundle",
    )
    sentinel = env.profiles / "shared_profile_bundle/default.toml"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"shared legacy export")
    result = await env.service.install(package=str(package), install_source="imported")
    assert result["installed_plugin_count"] == 2
    assert result["profile_dir"] is None
    assert sentinel.read_bytes() == b"shared legacy export"
    assert all((_active_dir(env, pid) / "plugin.toml").is_file() for pid in ("profile_member_a", "profile_member_b"))


@pytest.mark.asyncio
async def test_skipped_package_profile_is_still_hash_verified(environment):
    env = environment
    package = env.packages / f"{PLUGIN_ID}.neko-plugin"
    build_plugin(_source(env.root / "source"), package)
    # Corrupt the profile's existing member without duplicate ZIP entries.
    with zipfile.ZipFile(package) as archive:
        members = [(info, archive.read(info)) for info in archive.infolist()]
    with zipfile.ZipFile(package, "w") as archive:
        for info, content in members:
            archive.writestr(info, b"tampered" if info.filename == "payload/profiles/default.toml" else content)
    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(package=str(package))
    assert captured.value.code == "PLUGIN_PACKAGE_HASH_MISMATCH"
    assert not (env.user / PLUGIN_ID).exists()
    assert not env.profiles.exists()


def test_complete_unpack_still_exports_package_profiles(environment):
    env = environment
    package = env.packages / f"{PLUGIN_ID}.neko-plugin"
    build_plugin(_source(env.root / "source"), package)
    result = unpack_package(
        package, plugins_root=env.root / "unpacked-code", profiles_root=env.root / "unpacked-profiles",
    )
    assert result.profile_dir is not None
    assert (result.profile_dir / "default.toml").is_file()
    assert (env.root / "unpacked-code" / PLUGIN_ID / "profiles/custom.toml").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("record_fails", [False, True], ids=["recorded", "record_failed"])
async def test_local_upgrade_does_not_keep_grants_when_its_source_is_not_recorded(
    environment, monkeypatch, record_fails,
):
    """Grants follow the recorded package source.

    When the upgraded package commits atomically via ``HostStateStore``, its new
    fingerprint invalidates previous grants. When ``HostStateStore`` persistence
    fails during the atomic commit flip, the upgrade rolls back cleanly so the
    new code is never promoted under the previous package's grants.
    """
    from plugin.server.application.plugins import permission_service

    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    permission = "plugin_sdk.main_agent.memory:read"
    permission_service.decide_permission(PLUGIN_ID, permission, "granted")
    assert permission_service.permission_store.read(PLUGIN_ID)["source"]["channel"] == "imported"

    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))
    assert plan["action"] == "upgrade"
    if record_fails:
        def cannot_persist(*_args, **_kwargs):
            raise OSError("host state store is busy")

        monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_persist)
        with pytest.raises(ServerDomainError) as captured:
            await env.service.install(
                package=str(package), install_source="imported", confirm_upgrade=True,
                confirmation_token=plan["confirmation_token"],
            )
        assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
        assert captured.value.details["stage"] == "commit_flip"
        assert captured.value.details["rollback_status"] == "completed"
        assert 'version="1.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
        return

    result = await env.service.install(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )

    assert 'version="2.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
    assert not result.get("install_source_warning")
    assert permission not in permission_service.permission_store.read(PLUGIN_ID).get("permissions", {})


async def _installed_with_grant(env):
    """Install the first package as imported and grant it one permission."""
    from plugin.server.application.plugins import permission_service

    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    permission = "plugin_sdk.main_agent.memory:read"
    permission_service.decide_permission(PLUGIN_ID, permission, "granted")
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))
    return permission, package, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("record_fails", [False, True], ids=["recorded", "record_failed"])
async def test_running_local_upgrade_restarts_without_the_previous_grants(
    environment, monkeypatch, record_fails,
):
    """The source is settled atomically before restart, so new code never starts
    under the previous package's source or grants."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    if record_fails:
        def cannot_persist(*_args, **_kwargs):
            raise OSError("host state store is busy")

        monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_persist)

    seen_at_start: list[tuple[object, dict, str]] = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        active_toml = (_active_dir(env, plugin_id) / "plugin.toml").read_text(encoding="utf-8")
        seen_at_start.append(
            (permission_service.current_source(plugin_id), permission_service.permission_record(plugin_id), active_toml)
        )

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)

    if record_fails:
        with pytest.raises(ServerDomainError) as captured:
            await env.service.install(
                package=str(package), install_source="imported", confirm_upgrade=True,
                confirmation_token=plan["confirmation_token"],
            )
        assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
        assert captured.value.details["stage"] == "commit_flip"
        # Rollback restarts only the previous v1.0.0 package with its original source;
        # v2.0.0 never started.
        [(source_at_start, _record_at_start, active_toml)] = seen_at_start
        assert source_at_start == first_source
        assert 'version="1.0.0"' in active_toml
        return

    result = await env.service.install(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )

    assert result["restarted"] is True
    assert not result.get("install_source_warning")
    [(source_at_start, record_at_start, active_toml)] = seen_at_start
    assert 'version="2.0.0"' in active_toml
    assert source_at_start != first_source
    assert source_at_start.fingerprint == cli.PluginCliService._sha256_file(package)
    assert permission not in record_at_start.get("permissions", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", ["taken", "unavailable"])
async def test_failed_local_upgrade_restarts_the_previous_plugin_under_its_own_source(
    environment, monkeypatch, snapshot,
):
    """A replacement that commits atomically and then fails at restart flips
    ``HostStateStore`` back to the pre-commit entry (source + grants) before the
    previous plugin restarts, even without an external permission snapshot."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    if snapshot == "unavailable":
        monkeypatch.setattr(
            replace, "_snapshot_permissions",
            lambda _plugin_id: permission_service.PermissionSnapshot("unavailable"),
        )
    seen_at_restart: list[tuple[object, dict]] = []
    starts = 0

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        nonlocal starts
        starts += 1
        if starts == 1:
            raise RuntimeError("new package does not start")
        # The rollback restart, as start_plugin does it.
        permission_service.reconcile_permission_source(plugin_id)
        seen_at_restart.append(
            (permission_service.current_source(plugin_id), permission_service.permission_record(plugin_id))
        )

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    [(source_at_restart, record_at_restart)] = seen_at_restart
    assert source_at_restart == first_source
    assert record_at_restart["permissions"][permission]["state"] == "granted"
    assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert "source_rollback" not in captured.value.details
    # Under PluginInstallationTransaction, HostStateStore snapshots old_entry
    # atomically (install + permissions together), so rollback completes cleanly
    # regardless of external _snapshot_permissions.
    assert captured.value.details.get("rollback_status") == "completed"
    assert 'version="1.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
    assert permission_service.current_source(PLUGIN_ID) == first_source
    record = permission_service.permission_store.read(PLUGIN_ID)
    assert record["source"] == first_source.to_dict()
    assert record["permissions"][permission]["state"] == "granted"


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_writes", ["once", "always"])
async def test_local_upgrade_rollback_after_a_failed_lock_save(
    environment, monkeypatch, failing_writes,
):
    """When ``HostStateStore`` cannot be written during the commit flip, the
    in-memory and on-disk state still name the previous package and its grants."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    lock_before = env.manager.snapshot()
    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def write_fails(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 1 or failing_writes == "always":
            raise OSError("disk full")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(host_state_store_module, "atomic_write_json", write_fails)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert writes >= 1
    assert captured.value.details.get("rollback_status") == "completed"
    assert "source_rollback" not in captured.value.details
    assert env.manager.snapshot().entries == lock_before.entries
    assert permission_service.current_source(PLUGIN_ID) == first_source
    record = permission_service.permission_record(PLUGIN_ID)
    assert record["permissions"][permission]["state"] == "granted"


def test_failed_lock_save_keeps_the_previous_entries(environment, monkeypatch):
    """A ``HostStateStore`` write that cannot be saved leaves the in-memory lock
    as it was, for every writer that publishes a new lock."""
    env = environment
    plugin_dir = env.user / PLUGIN_ID
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        f'[plugin]\nid="{PLUGIN_ID}"\nversion="1.0.0"\n', encoding="utf-8",
    )
    env.manager.record_import(
        directory_path=plugin_dir, package_filename="a.neko-plugin", package_sha256="a" * 64,
    )
    before = env.manager.snapshot()

    def cannot_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_write)
    writers = {
        "record_import": lambda: env.manager.record_import(
            directory_path=plugin_dir, package_filename="b.neko-plugin", package_sha256="b" * 64,
        ),
        "record_market": lambda: env.manager.record_market(
            directory_path=plugin_dir, plugin_market_id="market-demo", version="2.0.0",
            package_url="https://example.invalid/demo.neko-plugin",
        ),
        "mark_removed": lambda: env.manager.mark_removed(directory_path=plugin_dir),
    }
    for name, write in writers.items():
        with pytest.raises(Exception):
            write()
        assert env.manager.snapshot() == before, name


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", ["taken", "unavailable"])
async def test_stopped_local_upgrade_rollback_accounts_for_dropped_grants(
    environment, monkeypatch, snapshot,
):
    """A pre-commit validation failure never touches ``HostStateStore``, so grants
    stay intact and rollback completes cleanly even without an external snapshot."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)

    def invalid_identity(_plugin_id, _plugin_dir):
        raise RuntimeError("installed identity does not match")

    monkeypatch.setattr(transaction, "validate_generation_manifest", invalid_identity)
    if snapshot == "unavailable":
        monkeypatch.setattr(
            replace, "_snapshot_permissions",
            lambda _plugin_id: permission_service.PermissionSnapshot("unavailable"),
        )

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    record = permission_service.permission_store.read(PLUGIN_ID)
    assert captured.value.details.get("rollback_status") == "completed"
    assert record["permissions"][permission]["state"] == "granted"


@pytest.mark.asyncio
async def test_local_upgrade_rollback_restores_a_row_naming_another_plugin_id(
    environment, monkeypatch,
):
    """The previous active entry in ``HostStateStore`` is untouched when a
    replacement fails validation and rolls back."""
    import dataclasses

    env = environment
    _permission, package, plan = await _installed_with_grant(env)
    active_dir = _active_dir(env)
    before = env.manager.entry_for_directory(active_dir)
    assert before is not None

    def invalid_identity(_plugin_id, _plugin_dir):
        raise RuntimeError("installed identity does not match")

    monkeypatch.setattr(transaction, "validate_generation_manifest", invalid_identity)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.details.get("rollback_status") == "completed"
    after = env.manager.entry_for_directory(_active_dir(env))
    assert after is not None
    assert dataclasses.replace(after, updated_at="") == dataclasses.replace(before, updated_at="")


@pytest.mark.asyncio
@pytest.mark.parametrize("record_fails", [False, True], ids=["rollback_flip_fails", "precommit_fails"])
async def test_local_upgrade_rollback_when_the_previous_lock_row_is_unknown(
    environment, monkeypatch, record_fails,
):
    """A pre-commit validation failure leaves ``HostStateStore`` untouched
    (``rollback_status == 'completed'``); a post-commit failure whose rollback
    flip cannot be persisted reports ``rollback_status == 'incomplete'``."""
    env = environment
    _permission, package, plan = await _installed_with_grant(env)

    if record_fails:
        def invalid_identity(_plugin_id, _plugin_dir):
            raise RuntimeError("installed identity does not match")

        monkeypatch.setattr(transaction, "validate_generation_manifest", invalid_identity)
    else:
        real_write = host_state_store_module.atomic_write_json
        writes = 0

        def fail_on_rollback_write(*args, **kwargs):
            nonlocal writes
            writes += 1
            if writes >= 2:
                raise OSError("disk full during rollback flip")
            return real_write(*args, **kwargs)

        async def running(_plugin_id):
            return True

        async def stop(_plugin_id):
            return None

        async def start(_plugin_id):
            raise RuntimeError("new package failed to start")

        monkeypatch.setattr(host_state_store_module, "atomic_write_json", fail_on_rollback_write)
        monkeypatch.setattr(replace, "_plugin_is_running", running)
        monkeypatch.setattr(replace, "_stop_plugin", stop)
        monkeypatch.setattr(replace, "_start_plugin", start)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    expected = "completed" if record_fails else "incomplete"
    assert captured.value.details.get("rollback_status") == expected


@pytest.mark.asyncio
async def test_stopped_local_upgrade_with_a_recorded_source_does_not_need_a_snapshot(
    environment, monkeypatch,
):
    """A stopped plugin whose replacement fails validation rolls back completely
    without needing an external permission snapshot."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)

    def invalid_identity(_plugin_id, _plugin_dir):
        raise RuntimeError("installed identity does not match")

    monkeypatch.setattr(transaction, "validate_generation_manifest", invalid_identity)
    monkeypatch.setattr(
        replace, "_snapshot_permissions",
        lambda _plugin_id: permission_service.PermissionSnapshot("unavailable"),
    )

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.details.get("rollback_status") == "completed"
    assert permission_service.current_source(PLUGIN_ID) == first_source
    record = permission_service.permission_record(PLUGIN_ID)
    assert record["permissions"][permission]["state"] == "granted"


@pytest.mark.asyncio
async def test_unrecorded_local_upgrade_drops_only_the_replaced_plugins_grants(
    environment, monkeypatch,
):
    """A replacement whose extracted manifest declares another plugin id is
    rejected during validation and never disturbs the other plugin's grants."""
    from plugin.server.application.plugins import permission_service

    env = environment
    _permission, package, plan = await _installed_with_grant(env)
    other = "plugin_sdk.main_agent.memory:read"
    permission_service.permission_store.decide("other_plugin", other, "granted", source=None)

    real_extract = cli.PluginCliService._extract_single_plugin_into_dir_sync

    def names_another_plugin(self, **kwargs):
        result = real_extract(self, **kwargs)
        target = Path(kwargs["dest_dir"])
        manifest = target / "plugin.toml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8").replace(f'id="{PLUGIN_ID}"', 'id="other_plugin"'),
            encoding="utf-8",
        )
        return result

    monkeypatch.setattr(cli.PluginCliService, "_extract_single_plugin_into_dir_sync", names_another_plugin)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert captured.value.details["stage"] == "validate"
    record = permission_service.permission_store.read("other_plugin")
    assert record["permissions"][other]["state"] == "granted"


def _market_generation_request(
    *,
    package: Path,
    market_detail: str,
) -> transaction.InstallTransactionRequest:
    package_sha256 = cli.PluginCliService._sha256_file(package)
    if market_detail == "complete":
        return transaction.InstallTransactionRequest(
            plugin_id=PLUGIN_ID,
            channel="market",
            reason="user_requested",
            source_detail={
                "plugin_market_id": "market-demo",
                "version": "2.0.0",
                "package_url": "https://example.invalid/demo.neko-plugin",
                "package_sha256": package_sha256,
            },
            package_id=PLUGIN_ID,
            profile_installed=False,
            reset_permissions_on_channel_change=True,
        )
    return transaction.InstallTransactionRequest(
        plugin_id=PLUGIN_ID,
        channel="imported",
        reason="user_requested",
        source_detail={
            "package_filename": package.name,
            "package_sha256": package_sha256,
        },
        package_id=PLUGIN_ID,
        profile_installed=False,
        reset_permissions_on_channel_change=True,
    )


def _prepare_market_payload(env, package: Path):
    async def _prepare(new_plugin_dir: Path) -> dict[str, object]:
        return await asyncio.to_thread(
            env.service._extract_single_plugin_into_dir_sync,
            package=package,
            dest_dir=new_plugin_dir,
            plugins_root=env.user,
            expected_plugin_id=PLUGIN_ID,
            expected_package_id=PLUGIN_ID,
            forced_directory_name=PLUGIN_ID,
        )

    return _prepare


@pytest.mark.asyncio
@pytest.mark.parametrize("market_detail", ["complete", "incomplete"])
async def test_running_market_replacement_restarts_under_the_new_source(
    environment, monkeypatch, market_detail,
):
    """A Market package records its source atomically inside the replacement
    transaction before restart (with incomplete Market metadata falling back to
    the imported channel), so the new code starts without the previous grants."""
    from plugin.server.application.plugins import permission_service
    from plugin.server.routes import market_bridge

    env = environment
    permission, package, _plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    entry = env.manager.find_active_user_entry(PLUGIN_ID)
    active_dir = _active_dir(env)
    seen_at_start: list[tuple[object, dict]] = []
    lock_depths: list[bool] = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        lock_depths.append(operation_lock._OPERATION_DEPTH.get() > 0)
        seen_at_start.append(
            (permission_service.current_source(plugin_id), permission_service.permission_record(plugin_id))
        )

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)

    await market_bridge._replace_market_plugin_transaction(
        manager=env.manager,
        expected_plugin_id=PLUGIN_ID,
        original_entry=entry,
        original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
        installed_package_id=PLUGIN_ID,
        plugin_dir=active_dir,
        layout=env.layout(PLUGIN_ID, active_dir),
        prepare_payload=_prepare_market_payload(env, package),
        transaction_request=_market_generation_request(
            package=package, market_detail=market_detail,
        ),
        catalog=_code_catalog(env),
        host_state_store=env.manager.host_state_store,
    )

    assert lock_depths and all(lock_depths)
    [(source_at_start, record_at_start)] = seen_at_start
    expected = (
        PluginSource("market", "market-demo")
        if market_detail == "complete"
        else PluginSource("imported", cli.PluginCliService._sha256_file(package))
    )
    assert source_at_start == expected != first_source
    assert permission not in record_at_start.get("permissions", {})


@pytest.mark.asyncio
async def test_failed_market_replacement_restarts_the_previous_plugin_under_its_own_source(
    environment, monkeypatch,
):
    """A Market replacement that rolls back atomically flips ``HostStateStore``
    back to the previous entry before the previous plugin restarts, so that
    start sees its own source and grants."""
    from plugin.server.application.plugins import permission_service
    from plugin.server.routes import market_bridge

    env = environment
    permission, package, _plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    entry = env.manager.find_active_user_entry(PLUGIN_ID)
    active_dir = _active_dir(env)
    seen_at_restart: list[tuple[object, dict]] = []
    starts = 0

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        nonlocal starts
        starts += 1
        if starts == 1:
            raise RuntimeError("new package does not start")
        permission_service.reconcile_permission_source(plugin_id)
        seen_at_restart.append(
            (permission_service.current_source(plugin_id), permission_service.permission_record(plugin_id))
        )

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)

    with pytest.raises(replace.ReplacePluginError):
        await market_bridge._replace_market_plugin_transaction(
            manager=env.manager,
            expected_plugin_id=PLUGIN_ID,
            original_entry=entry,
            original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
            installed_package_id=PLUGIN_ID,
            plugin_dir=active_dir,
            layout=env.layout(PLUGIN_ID, active_dir),
            prepare_payload=_prepare_market_payload(env, package),
            transaction_request=_market_generation_request(
                package=package, market_detail="complete",
            ),
            catalog=_code_catalog(env),
            host_state_store=env.manager.host_state_store,
        )

    [(source_at_restart, record_at_restart)] = seen_at_restart
    assert source_at_restart == first_source
    assert record_at_restart["permissions"][permission]["state"] == "granted"
    assert permission_service.current_source(PLUGIN_ID) == first_source


@pytest.mark.asyncio
@pytest.mark.parametrize("market_detail", ["complete", "incomplete"])
async def test_market_replacement_rolls_back_when_its_source_cannot_be_recorded(
    environment, monkeypatch, market_detail,
):
    """A Market package whose atomic ``HostStateStore`` commit fails never
    starts the new code under the previous package's grants."""
    from plugin.server.application.plugins import permission_service
    from plugin.server.routes import market_bridge

    env = environment
    permission, package, _plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    entry = env.manager.find_active_user_entry(PLUGIN_ID)
    active_dir = _active_dir(env)
    started_versions: list[str] = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        permission_service.reconcile_permission_source(plugin_id)
        started_versions.append((_active_dir(env, plugin_id) / "plugin.toml").read_text(encoding="utf-8"))

    def cannot_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_write)

    with pytest.raises(replace.ReplacePluginError) as captured:
        await market_bridge._replace_market_plugin_transaction(
            manager=env.manager,
            expected_plugin_id=PLUGIN_ID,
            original_entry=entry,
            original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
            installed_package_id=PLUGIN_ID,
            plugin_dir=active_dir,
            layout=env.layout(PLUGIN_ID, active_dir),
            prepare_payload=_prepare_market_payload(env, package),
            transaction_request=_market_generation_request(
                package=package, market_detail=market_detail,
            ),
            catalog=_code_catalog(env),
            host_state_store=env.manager.host_state_store,
        )

    assert captured.value.stage == "commit_flip"
    assert len(started_versions) == 1 and 'version="1.0.0"' in started_versions[0]
    assert permission_service.current_source(PLUGIN_ID) == first_source
    record = permission_service.permission_record(PLUGIN_ID)
    assert record["permissions"][permission]["state"] == "granted"


@pytest.mark.asyncio
async def test_local_upgrade_rolls_back_when_it_can_neither_record_nor_drop(
    environment, monkeypatch,
):
    """When ``HostStateStore`` cannot persist the atomic commit flip, the
    replacement rolls back before starting the new code and restarts only v1."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)

    def cannot_write(*_args, **_kwargs):
        raise OSError("host state store is busy")

    started_versions: list[str] = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        started_versions.append((_active_dir(env, plugin_id) / "plugin.toml").read_text(encoding="utf-8"))

    monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_write)
    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.code == "PLUGIN_UPGRADE_ROLLED_BACK"
    assert captured.value.details["stage"] == "commit_flip"
    assert captured.value.details.get("rollback_status") == "completed"
    assert len(started_versions) == 1 and 'version="1.0.0"' in started_versions[0]
    assert permission_service.current_source(PLUGIN_ID) == first_source
    record = permission_service.permission_record(PLUGIN_ID)
    assert record["permissions"][permission]["state"] == "granted"


@pytest.mark.asyncio
async def test_rollback_keeps_the_new_source_while_the_new_code_stays_on_disk(
    environment, monkeypatch,
):
    """When the rollback flip cannot revert ``HostStateStore`` back to v1, the
    active generation and source keep naming v2 and nothing is restarted."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    first_source = permission_service.current_source(PLUGIN_ID)
    seen_at_restart: list[tuple[object, dict]] = []
    starts = 0

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        nonlocal starts
        starts += 1
        if starts == 1:
            raise RuntimeError("new package does not start")
        permission_service.reconcile_permission_source(plugin_id)
        seen_at_restart.append(
            (permission_service.current_source(plugin_id), permission_service.permission_record(plugin_id))
        )

    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def fail_rollback_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes >= 2:
            raise OSError("disk full during rollback flip")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", fail_rollback_write)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    active_after = _active_dir(env)
    assert captured.value.details.get("rollback_status") == "incomplete"
    assert 'version="2.0.0"' in (active_after / "plugin.toml").read_text(encoding="utf-8")
    # Rollback flip failed so v2 remains active: nothing restarts, and the store
    # names the v2 package whose grants do not include v1's permission.
    assert seen_at_restart == []
    row = env.manager.entry_for_directory(active_after)
    assert row is not None
    assert row.source_detail.package_sha256 == cli.PluginCliService._sha256_file(package)
    assert permission_service.current_source(PLUGIN_ID) != first_source
    assert permission not in permission_service.permission_record(PLUGIN_ID).get("permissions", {})


@pytest.mark.asyncio
async def test_no_restart_when_neither_source_nor_grants_nor_code_could_be_settled(
    environment, monkeypatch,
):
    """When post-commit verification fails and the rollback ``HostStateStore``
    flip also fails, nothing is restarted and rollback is reported incomplete."""
    env = environment
    _permission, package, plan = await _installed_with_grant(env)
    starts: list[str] = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        starts.append((_active_dir(env, plugin_id) / "plugin.toml").read_text(encoding="utf-8"))
        raise RuntimeError("new package failed to start")

    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def fail_rollback_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes >= 2:
            raise OSError("host state store unavailable during rollback")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", fail_rollback_write)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.details.get("rollback_status") == "incomplete"
    assert 'version="2.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
    # Only the initial v2 start attempt occurred; rollback never restarted v1.
    assert len(starts) == 1 and 'version="2.0.0"' in starts[0]


@pytest.mark.asyncio
async def test_rollback_does_not_restart_the_previous_plugin_without_its_source(
    environment, monkeypatch,
):
    """When the previous ``HostStateStore`` entry cannot be flipped back, the
    previous plugin is not restarted and the rollback is reported incomplete."""
    env = environment
    _permission, package, plan = await _installed_with_grant(env)
    starts = 0

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(_plugin_id):
        nonlocal starts
        starts += 1
        if starts == 1:
            raise RuntimeError("new package does not start")

    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def cannot_restore_flip(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes >= 2:
            raise OSError("host state store is busy")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", cannot_restore_flip)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert starts == 1
    assert captured.value.details.get("rollback_status") == "incomplete"


@pytest.mark.asyncio
async def test_manifestless_replacement_rollback_soft_deletes_the_recorded_row(
    environment, monkeypatch,
):
    """A code-less state directory has no install entry; a failed replacement
    rolls back cleanly so no active install entry or source remains."""
    from plugin.server.application.plugins import permission_service

    env = environment
    state_file = env.user / PLUGIN_ID / "data" / "user.db"
    state_file.parent.mkdir(parents=True)
    state_file.write_bytes(b"state")
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement"), package)
    plan = await env.service.plan_install(package=str(package))
    assert plan["reason"] == "manifestless_state"
    assert env.manager.entry_for_directory(env.user / PLUGIN_ID, include_removed=True) is None

    def invalid_identity(_plugin_id, _plugin_dir):
        raise RuntimeError("installed identity does not match")

    monkeypatch.setattr(transaction, "validate_generation_manifest", invalid_identity)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert captured.value.details.get("rollback_status") == "completed"
    assert "source_rollback" not in captured.value.details
    assert not (env.user / PLUGIN_ID / "plugin.toml").exists()
    assert _find_active_dir(env) is None
    assert state_file.read_bytes() == b"state"
    assert env.manager.entry_for_directory(env.user / PLUGIN_ID) is None
    assert permission_service.current_source(PLUGIN_ID) is None


@pytest.mark.asyncio
async def test_local_upgrade_binds_a_source_less_record_before_replacing(environment):
    """A grant record without a source is bound to the installed package
    first, so the upgraded package is a source change, not a first binding."""
    from plugin.server.application.plugins import permission_service

    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    permission = "plugin_sdk.main_agent.memory:read"
    permission_service.permission_store.decide(PLUGIN_ID, permission, "granted", source=None)
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))

    result = await env.service.install(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )

    assert not result.get("install_source_warning")
    record = permission_service.permission_store.read(PLUGIN_ID)
    assert record["source"] == permission_service.current_source(PLUGIN_ID).to_dict()
    assert permission not in record["permissions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("install_source", ["imported", None])
async def test_local_upgrade_stops_unchanged_when_the_binding_cannot_be_saved(
    environment, monkeypatch, install_source,
):
    """Only a replacement that records a new source binds first; one that
    records none keeps the current source and is not stopped by the store."""
    from plugin.server.application.plugins import permission_service

    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))

    def cannot_bind(_plugin_id, _source):
        raise ServerDomainError("PLUGIN_PERMISSIONS_WRITE_FAILED", "store unavailable", 503)

    monkeypatch.setattr(permission_service.permission_store, "bind_unbound_source", cannot_bind)

    arguments = dict(
        package=str(package), install_source=install_source, confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )
    if install_source is None:
        await env.service.install(**arguments)
        assert 'version="2.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
        return
    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(**arguments)

    assert captured.value.code == "PLUGIN_PERMISSIONS_WRITE_FAILED"
    assert 'version="1.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code", ["PLUGIN_PERMISSIONS_CORRUPT", "PLUGIN_PERMISSIONS_UNSUPPORTED_VERSION"]
)
async def test_local_upgrade_does_not_report_grants_of_an_unusable_store(
    environment, monkeypatch, code,
):
    """A damaged or newer permission store holds no usable grant: binding and
    dropping both treat it as nothing left to clear."""
    from plugin.server.application.plugins import permission_service

    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))

    def unusable(*_args, **_kwargs):
        raise ServerDomainError(code, "permission store unusable", 500)

    monkeypatch.setattr(permission_service.permission_store, "bind_unbound_source", unusable)
    monkeypatch.setattr(permission_service, "drop_grants_on_source_change", unusable)

    assert permission_service.forget_plugin_grants((PLUGIN_ID,)) is True
    result = await env.service.install(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )

    assert "could not be cleared" not in str(result.get("install_source_warning") or "")
    assert 'version="2.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_local_upgrade_binds_from_the_lock_entry_while_the_registry_is_busy(
    environment, monkeypatch,
):
    """The binding before a local upgrade reads the target directory's lock
    entry, so a registry lookup that times out does not let the upgraded
    package take over a source-less grant."""
    from plugin.server.application.plugins import permission_service

    env = environment
    first_package = env.packages / "original.neko-plugin"
    build_plugin(_source(env.root / "original"), first_package)
    await env.service.install(package=str(first_package), install_source="imported")
    previous = env.manager.entry_for_directory(_active_dir(env))
    assert previous is not None
    permission = "plugin_sdk.main_agent.memory:read"
    permission_service.permission_store.decide(PLUGIN_ID, permission, "granted", source=None)
    package = env.packages / "replacement.neko-plugin"
    build_plugin(_source(env.root / "replacement", version="2.0.0"), package)
    plan = await env.service.plan_install(package=str(package))

    def busy(_plugin_id):
        raise TimeoutError("registry read lock busy")

    monkeypatch.setattr(config_paths, "_registered_plugin_config_candidates", busy)
    assert permission_service.current_source(PLUGIN_ID) is None

    result = await env.service.install(
        package=str(package), install_source="imported", confirm_upgrade=True,
        confirmation_token=plan["confirmation_token"],
    )

    assert not result.get("install_source_warning")
    record = permission_service.permission_store.read(PLUGIN_ID)
    assert record["source"] == {
        "channel": "imported",
        "fingerprint": previous.source_detail.package_sha256,
    }
    current = env.manager.entry_for_directory(_active_dir(env))
    assert current is not None
    assert current.source_detail.package_sha256 != previous.source_detail.package_sha256
    synced = permission_service.permission_store.sync_source(
        PLUGIN_ID,
        PluginSource("imported", current.source_detail.package_sha256),
    )
    assert permission not in synced.get("permissions", {})


def test_lock_entry_lookup_does_not_trust_a_degraded_lock(environment, monkeypatch):
    env = environment
    target = env.user / PLUGIN_ID
    entry = SimpleNamespace(plugin_id=PLUGIN_ID)
    manager = SimpleNamespace(is_degraded=False, entry_for_directory=lambda _path: entry)

    assert cli._lock_entry_for_plugin(manager, target, PLUGIN_ID) is entry
    assert cli._lock_entry_for_plugin(manager, target, "another") is None
    manager.is_degraded = True
    assert cli._lock_entry_for_plugin(manager, target, PLUGIN_ID) is None
    assert cli._lock_entry_for_plugin(None, target, PLUGIN_ID) is None


@pytest.mark.asyncio
async def test_local_rollback_that_leaves_the_new_code_drops_the_grants_again(
    environment, monkeypatch,
):
    """When a local replacement commits v2 and post-commit restart + rollback
    flip both fail (leaving v2 active), nothing restarts and v1's grants cannot
    apply to the v2 package."""
    from plugin.server.application.plugins import permission_service

    env = environment
    permission, package, plan = await _installed_with_grant(env)
    starts = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        starts.append(plugin_id)
        if len(starts) == 1:
            raise RuntimeError("new package failed to start")
        raise AssertionError("rollback must not restart after failed flip")

    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def fail_rollback_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes >= 2:
            raise OSError("store is busy during rollback flip")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", fail_rollback_write)

    with pytest.raises(ServerDomainError) as captured:
        await env.service.install(
            package=str(package), install_source="imported", confirm_upgrade=True,
            confirmation_token=plan["confirmation_token"],
        )

    assert starts == [PLUGIN_ID]
    assert captured.value.details.get("rollback_status") == "incomplete"
    assert 'version="2.0.0"' in (_active_dir(env) / "plugin.toml").read_text(encoding="utf-8")
    # Reconciling grants against the active v2 source drops v1's permission.
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", real_write)
    assert permission not in permission_service.permission_record(PLUGIN_ID).get("permissions", {})


@pytest.mark.asyncio
async def test_market_rollback_that_leaves_the_new_code_drops_the_grants(
    environment, monkeypatch,
):
    """When a Market replacement commits v2 (resetting channel permissions
    atomically in ``HostStateStore``) and rollback flip fails, nothing restarts
    and the previous package's grants are already cleared."""
    from plugin.server.application.plugins import permission_service
    from plugin.server.routes import market_bridge

    env = environment
    permission, package, _plan = await _installed_with_grant(env)
    entry = env.manager.find_active_user_entry(PLUGIN_ID)
    active_dir = _active_dir(env)
    starts = []

    async def running(_plugin_id):
        return True

    async def stop(_plugin_id):
        return None

    async def start(plugin_id):
        starts.append(plugin_id)
        if len(starts) == 1:
            raise RuntimeError("new Market package failed to start")
        raise AssertionError("rollback must not restart after failed flip")

    real_write = host_state_store_module.atomic_write_json
    writes = 0

    def fail_rollback_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes >= 2:
            raise OSError("disk full during rollback flip")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(replace, "_plugin_is_running", running)
    monkeypatch.setattr(replace, "_stop_plugin", stop)
    monkeypatch.setattr(replace, "_start_plugin", start)
    monkeypatch.setattr(host_state_store_module, "atomic_write_json", fail_rollback_write)

    with pytest.raises(replace.ReplacePluginError) as captured:
        await market_bridge._replace_market_plugin_transaction(
            manager=env.manager,
            expected_plugin_id=PLUGIN_ID,
            original_entry=entry,
            original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
            installed_package_id=PLUGIN_ID,
            plugin_dir=active_dir,
            layout=env.layout(PLUGIN_ID, active_dir),
            prepare_payload=_prepare_market_payload(env, package),
            transaction_request=_market_generation_request(
                package=package, market_detail="complete",
            ),
            catalog=_code_catalog(env),
            host_state_store=env.manager.host_state_store,
        )

    assert starts == [PLUGIN_ID]
    assert captured.value.rollback_status == "incomplete"
    assert permission_service.current_source(PLUGIN_ID) == PluginSource("market", "market-demo")
    assert permission not in permission_service.permission_store.read(PLUGIN_ID).get("permissions", {})
