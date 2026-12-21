from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from plugin.core import host as host_module
from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    transaction as transaction_mod,
)
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionError,
    InstallTransactionRequest,
    PluginInstallationTransaction,
    plugin_is_running,
)
from plugin.server.infrastructure.config_paths import get_plugin_runtime_config_path
from plugin.server.infrastructure.config_profiles import load_profiles_cfg_from_file
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_install_key,
)
from plugin.settings import PluginExecStateRootCollisionError

pytestmark = pytest.mark.plugin_unit
OLD_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 1\n'
NEW_PLUGIN_MANIFEST = '[plugin]\nid = "demo"\nversion = 2\n'


@pytest.fixture(autouse=True)
def _default_replacement_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def not_running(_plugin_id: str) -> bool:
        return False

    async def no_op(_plugin_id: str) -> None:
        return None

    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(tmp_path / "plugins"))
    monkeypatch.setattr(transaction_mod, "plugin_is_running", not_running)
    monkeypatch.setattr(transaction_mod, "stop_plugin", no_op)
    monkeypatch.setattr(transaction_mod, "start_plugin", no_op)


async def _async_none(_plugin_dir: Path) -> None:
    return None


async def _async_true() -> bool:
    return True


async def _record(events: list[str], value: str) -> None:
    events.append(value)


def _make_tx_env(
    tmp_path: Path,
    *,
    host_state_store: HostStateStore | None = None,
) -> tuple[Path, HostStateStore, PluginCodeCatalog]:
    exec_root = tmp_path / "plugins"
    store = host_state_store or HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    return exec_root, store, catalog


def _seed_active_generation(
    catalog: PluginCodeCatalog,
    store: HostStateStore,
    *,
    plugin_id: str = "demo",
    manifest_text: str = OLD_PLUGIN_MANIFEST,
    channel: str = "market",
    source_detail: dict[str, Any] | None = None,
) -> tuple[str, Path]:
    rel_code_path, plugin_dir = catalog.allocate_generation_dir(plugin_id)
    (plugin_dir / "plugin.toml").write_text(manifest_text, encoding="utf-8")

    def _seed(draft: dict[str, Any]) -> None:
        installs = draft.setdefault("installs", {})
        installs[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "channel": channel,
            "reason": "user_requested",
            "source_detail": source_detail,
            "plugin_id": plugin_id,
            "removed": False,
        }

    store.mutate(_seed)
    return rel_code_path, plugin_dir


def _build_tx(
    catalog: PluginCodeCatalog,
    store: HostStateStore,
    *,
    check_root_separation: bool = False,
) -> PluginInstallationTransaction:
    return PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        check_root_separation=check_root_separation,
    )


@pytest.mark.asyncio
async def test_install_transaction_replaces_only_payload_and_preserves_external_user_state(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)
    (old_dir / "vendor").mkdir()
    (old_dir / "vendor" / "dependency.txt").write_text("old", encoding="utf-8")

    storage_root = tmp_path / "state"
    state_root = storage_root / "plugins" / "demo"
    expected_state = {
        state_root / "config" / "plugin.toml": "user_config = true\n",
        state_root / "data" / "database.txt": "user data\n",
        state_root / "cache" / "cached.txt": "cache data\n",
    }
    for path, content in expected_state.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        (new_plugin_dir / "vendor").mkdir()
        (new_plugin_dir / "vendor" / "dependency.txt").write_text(
            "new", encoding="utf-8"
        )
        return {"installed": True}

    tx = _build_tx(catalog, store, check_root_separation=True)
    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_payload,
        validate_channel_specific=_async_none,
    )

    assert result.plugin_dir != old_dir
    assert (result.plugin_dir / "plugin.toml").read_text(
        encoding="utf-8"
    ) == NEW_PLUGIN_MANIFEST
    assert (result.plugin_dir / "vendor" / "dependency.txt").read_text(
        encoding="utf-8"
    ) == "new"
    assert catalog.resolve_active_dir("demo", include_projects=False) == result.plugin_dir
    for path, content in expected_state.items():
        assert path.read_text(encoding="utf-8") == content


@pytest.mark.asyncio
async def test_install_transaction_invalidates_module_cache_before_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _seed_active_generation(catalog, store)
    events: list[str] = []

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        return {"installed": True}

    def evict(plugin_id: str) -> None:
        events.append(f"evict:{plugin_id}")

    monkeypatch.setattr(host_module, "evict_cached_plugin_modules", evict)
    monkeypatch.setattr(
        transaction_mod,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        transaction_mod,
        "stop_plugin",
        lambda plugin_id: _record(events, f"stop:{plugin_id}"),
    )
    monkeypatch.setattr(
        transaction_mod,
        "start_plugin",
        lambda plugin_id: _record(events, f"start:{plugin_id}"),
    )

    tx = _build_tx(catalog, store)
    await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_payload,
        validate_channel_specific=_async_none,
    )

    assert events == ["stop:demo", "evict:demo", "start:demo"]


@pytest.mark.asyncio
async def test_install_transaction_rejects_shared_identity_mismatch_before_channel_validation(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(
        catalog,
        store,
        manifest_text='[plugin]\nid = "demo"\nversion = "1.0.0"\n',
    )
    channel_validation_called = False

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            '[plugin]\nid = "other"\nversion = "2.0.0"\n',
            encoding="utf-8",
        )
        return {"installed": True}

    async def validate_channel_specific(_new_plugin_dir: Path) -> None:
        nonlocal channel_validation_called
        channel_validation_called = True

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
            validate_channel_specific=validate_channel_specific,
        )

    assert exc_info.value.stage == "validate"
    assert exc_info.value.rollback_status == "completed"
    assert channel_validation_called is False
    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert 'id = "demo"' in (old_dir / "plugin.toml").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_install_transaction_rolls_back_new_payload_missing_plugin_table(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)
    channel_validation_called = False

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    async def validate_channel_specific(_new_plugin_dir: Path) -> None:
        nonlocal channel_validation_called
        channel_validation_called = True

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
            validate_channel_specific=validate_channel_specific,
        )

    assert exc_info.value.stage == "validate"
    assert exc_info.value.rollback_status == "completed"
    assert channel_validation_called is False
    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert (old_dir / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_install_transaction_invalidates_new_cache_before_rollback_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)
    events: list[str] = []
    start_attempts = 0

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        return {"installed": True}

    async def start(plugin_id: str) -> None:
        nonlocal start_attempts
        start_attempts += 1
        events.append(f"start:{plugin_id}")
        if start_attempts == 1:
            raise RuntimeError("replacement failed to start")

    def evict(plugin_id: str) -> None:
        events.append(f"evict:{plugin_id}")

    monkeypatch.setattr(host_module, "evict_cached_plugin_modules", evict)
    monkeypatch.setattr(
        transaction_mod,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        transaction_mod,
        "stop_plugin",
        lambda plugin_id: _record(events, f"stop:{plugin_id}"),
    )
    monkeypatch.setattr(transaction_mod, "start_plugin", start)

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError, match="restart"):
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
            validate_channel_specific=_async_none,
        )

    assert events == [
        "stop:demo",
        "evict:demo",
        "start:demo",
        "evict:demo",
        "start:demo",
    ]
    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert (old_dir / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_install_transaction_migrates_manifest_adjacent_user_profiles_to_state_dir(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)
    (old_dir / "profiles.toml").write_text(
        "[config_profiles]\nactive = 'dev'\n[config_profiles.files]\ndev = 'profiles/dev.toml'\n",
        encoding="utf-8",
    )
    (old_dir / "profiles").mkdir()
    (old_dir / "profiles" / "dev.toml").write_text(
        "[feature]\nenabled = true\n",
        encoding="utf-8",
    )

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        return {"installed": True}

    tx = _build_tx(catalog, store)
    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_payload,
        validate_channel_specific=_async_none,
    )

    layout = resolve_plugin_layout(
        "demo",
        result.plugin_dir,
        storage_root=tmp_path / "state",
    )
    assert (result.plugin_dir / "plugin.toml").read_text(
        encoding="utf-8"
    ) == NEW_PLUGIN_MANIFEST
    assert not (result.plugin_dir / "profiles.toml").exists()
    assert not (result.plugin_dir / "profiles").exists()
    assert load_profiles_cfg_from_file("demo", layout.config_path) == {
        "active": "dev",
        "files": {"dev": "profiles/dev.toml"},
    }


@pytest.mark.asyncio
async def test_install_transaction_initializes_runtime_config_from_old_payload_before_commit(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_manifest = (
        "[plugin]\n"
        'id = "demo"\n'
        'version = "1.0.0"\n'
        'entry = "plugins.demo:Demo"\n'
        "\n[demo]\n"
        'message = "user value"\n'
    )
    _seed_active_generation(catalog, store, manifest_text=old_manifest)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            "[plugin]\n"
            'id = "demo"\n'
            'version = "2.0.0"\n'
            'entry = "plugins.demo:Demo"\n',
            encoding="utf-8",
        )
        return {"installed": True}

    tx = _build_tx(catalog, store)
    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_payload,
        validate_channel_specific=_async_none,
    )

    runtime_config = get_plugin_runtime_config_path(
        "demo",
        manifest_path=result.plugin_dir / "plugin.toml",
    )
    runtime_text = runtime_config.read_text(encoding="utf-8")
    assert "[demo]" in runtime_text
    assert 'message = "user value"' in runtime_text
    assert "[plugin]" not in runtime_text


@pytest.mark.asyncio
async def test_install_transaction_rejects_exec_state_root_collision_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "plugins"
    exec_root = state_root / "exec"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    events: list[str] = []

    async def is_running(plugin_id: str) -> bool:
        events.append(f"running:{plugin_id}")
        return False

    async def prepare_payload(_new_plugin_dir: Path) -> dict[str, object]:
        events.append("prepare")
        return {"installed": True}

    monkeypatch.setattr(transaction_mod, "plugin_is_running", is_running)

    tx = _build_tx(catalog, store, check_root_separation=True)
    with pytest.raises(PluginExecStateRootCollisionError):
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
        )

    assert events == []
    assert not exec_root.exists()


@pytest.mark.asyncio
async def test_install_transaction_failure_rolls_back_when_rollback_observer_fails(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)

    async def fail_prepare(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text("new", encoding="utf-8")
        raise RuntimeError("install failed")

    def fail_observer() -> None:
        raise RuntimeError("observer failed")

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=fail_prepare,
            validate_channel_specific=_async_none,
            on_rollback_start=fail_observer,
        )

    assert exc_info.value.stage == "prepare"
    assert exc_info.value.rollback_status == "completed"
    assert str(exc_info.value.cause) == "install failed"
    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert (old_dir / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_plugin_is_running_propagates_registry_probe_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    def fail_probe(plugin_id: str) -> bool:
        raise RuntimeError(f"registry unavailable for {plugin_id}")

    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", fail_probe)

    with pytest.raises(RuntimeError, match="registry unavailable"):
        await plugin_is_running("demo")


@pytest.mark.asyncio
async def test_install_transaction_revokes_hot_reload_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _seed_active_generation(catalog, store)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        return {"installed": True}

    tx = _build_tx(catalog, store)
    await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_payload,
        validate_channel_specific=_async_none,
    )

    # The new package is a different source; a later edit must not start it.
    assert not lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_install_transaction_rollback_keeps_hot_reload_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _seed_active_generation(catalog, store)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text("version = 2\n", encoding="utf-8")
        return {"installed": True}

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
            validate_channel_specific=_async_none,
        )

    # The old generation stays active, so its pending recovery stays valid.
    assert exc_info.value.rollback_status == "completed"
    assert lifecycle_service.plugin_needs_hot_reload_recovery("demo")


@pytest.mark.asyncio
async def test_install_transaction_restored_state_keeps_recovery_despite_cache_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the active source decides: a cache eviction failure during rollback
    still leaves the original generation active in HostStateStore."""
    from plugin.server.application.plugins import lifecycle_service

    monkeypatch.setattr(lifecycle_service, "_hot_reload_failed", {"demo"})
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        return {"installed": True}

    async def fail_post_commit(_new_plugin_dir: Path) -> None:
        raise RuntimeError("post-commit validation failed")

    evict_calls = 0

    def eviction_fails_on_rollback(_plugin_id: str) -> None:
        nonlocal evict_calls
        evict_calls += 1
        if evict_calls >= 2:
            raise RuntimeError("module cache")

    monkeypatch.setattr(
        transaction_mod, "evict_replaced_plugin_modules", eviction_fails_on_rollback
    )
    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=prepare_payload,
            post_commit_validate=fail_post_commit,
        )

    assert exc_info.value.rollback_status == "incomplete"
    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert (old_dir / "plugin.toml").read_text(encoding="utf-8") == OLD_PLUGIN_MANIFEST
    assert lifecycle_service.plugin_needs_hot_reload_recovery("demo")


def _permission_sources(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Route permission source lookups to a value the test controls."""
    from plugin.server.application.plugins import permission_service

    holder: dict[str, object] = {"source": None}
    monkeypatch.setattr(
        permission_service, "current_source", lambda _plugin_id: holder["source"]
    )
    return holder


@pytest.mark.asyncio
async def test_committed_installs_persist_each_source_so_old_grants_stay_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.application.plugins.capability_analysis_service import (
        notify_install_committed_async,
    )
    from plugin.server.application.plugins.operation_lock import plugin_operation_lock
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    source_a = PluginSource("market", "a")
    source_b = PluginSource("imported", "b" * 64)
    holder = _permission_sources(monkeypatch)
    perm_store = permission_service.permission_store
    host_store = perm_store._host_state_store_override
    assert host_store is not None
    perm_store.decide(
        "demo", "plugin_sdk.main_agent.memory:read", "granted", source=source_a
    )

    _exec_root, store, catalog = _make_tx_env(tmp_path, host_state_store=host_store)
    _seed_active_generation(
        catalog,
        store,
        channel="market",
        source_detail={"plugin_market_id": "a"},
    )

    def installer(source: PluginSource, manifest: str):
        async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
            (new_plugin_dir / "plugin.toml").write_text(manifest, encoding="utf-8")
            holder["source"] = source
            return {
                "installed_plugins": [
                    {
                        "target_plugin_id": "demo",
                        "target_dir": str(new_plugin_dir),
                    }
                ]
            }

        return prepare_payload

    monkeypatch.setenv(
        "NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock")
    )

    tx = _build_tx(catalog, store)
    for channel, source, manifest in (
        ("imported", source_b, NEW_PLUGIN_MANIFEST),
        ("market", source_a, OLD_PLUGIN_MANIFEST),
    ):
        async with plugin_operation_lock.hold():
            result = await tx.install_or_replace(
                InstallTransactionRequest(
                    plugin_id="demo",
                    channel=channel,
                    reset_permissions_on_channel_change=True,
                ),
                prepare_payload=installer(source, manifest),
                validate_channel_specific=_async_none,
            )
            await notify_install_committed_async(dict(result.payload_result))
        assert perm_store.read("demo")["source"] == source.to_dict()

    assert perm_store.read("demo")["permissions"] == {}


@pytest.mark.asyncio
async def test_install_transaction_rollback_after_failed_restart_restores_permission_grants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    source_a = PluginSource("market", "a")
    holder = _permission_sources(monkeypatch)
    holder["source"] = source_a
    perm_store = permission_service.permission_store
    host_store = perm_store._host_state_store_override
    assert host_store is not None
    perm_store.decide(
        "demo", "plugin_sdk.main_agent.memory:read", "granted", source=source_a
    )
    before = perm_store.read("demo")

    _exec_root, store, catalog = _make_tx_env(tmp_path, host_state_store=host_store)
    _old_rel, old_dir = _seed_active_generation(
        catalog,
        store,
        channel="market",
        source_detail={"plugin_market_id": "a"},
    )
    attempts = 0

    async def prepare_payload(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        holder["source"] = PluginSource("imported", "b" * 64)
        return {"installed": True}

    async def start(plugin_id: str) -> None:
        nonlocal attempts
        attempts += 1
        permission_service.reconcile_permission_source(plugin_id)
        if attempts == 1:
            holder["source"] = source_a
            raise RuntimeError("replacement failed to start")

    monkeypatch.setattr(
        transaction_mod, "plugin_is_running", lambda _pid: _async_true()
    )
    monkeypatch.setattr(transaction_mod, "start_plugin", start)

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError, match="restart"):
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                source_detail={"package_sha256": "b" * 64},
                reset_permissions_on_channel_change=True,
            ),
            prepare_payload=prepare_payload,
            validate_channel_specific=_async_none,
        )

    assert catalog.resolve_active_dir("demo", include_projects=False) == old_dir
    assert perm_store.read("demo") == before


@pytest.mark.asyncio
async def test_committed_install_reconciles_by_manifest_id_not_directory_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import permission_service
    from plugin.server.application.plugins.capability_analysis_service import (
        notify_install_committed_async,
    )

    seen: list[str] = []
    monkeypatch.setattr(
        permission_service, "current_source", lambda plugin_id: seen.append(plugin_id)
    )
    target = tmp_path / "plugins" / "renamed_folder"
    target.mkdir(parents=True)
    (target / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    broken = tmp_path / "plugins" / "broken"
    broken.mkdir()
    (broken / "plugin.toml").write_text("not toml [", encoding="utf-8")

    await notify_install_committed_async(
        {
            "installed_plugins": [
                {"target_plugin_id": "renamed_folder", "target_dir": str(target)},
                {"target_plugin_id": "broken", "target_dir": str(broken)},
            ]
        }
    )

    # Grants are keyed by the manifest id; an unreadable manifest is skipped.
    assert seen == ["demo"]


_LOCK_TEXT = "version = 1\n"
_PYPROJECT_TEXT = '[project]\nname = "demo"\nversion = "1"\ndependencies = ["demo-lib==1"]\n'


def _populate_external_vendor(exec_root: Path, lock_text: str) -> str:
    """Seed an external ``.v/<vendor_key>/`` dir satisfying ``_PYPROJECT_TEXT``."""
    import hashlib
    from plugin.neko_plugin_cli.core import uv_lock_install as lock_install
    from plugin.server.application.plugin_lock_dependencies import make_vendor_key

    digest = hashlib.sha256(lock_text.encode("utf-8")).hexdigest()
    vendor_key = make_vendor_key(digest)
    vendor_dir = exec_root / ".v" / vendor_key
    dist = vendor_dir / "demo_lib-1.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n",
        encoding="utf-8",
    )
    lock_install.write_lock_marker(vendor_dir, digest)
    return vendor_key


@pytest.mark.asyncio
async def test_generation_upgrade_with_unchanged_lock_reuses_external_vendor_and_restarts(
    tmp_path: Path,
) -> None:
    exec_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    expected_vendor_key = _populate_external_vendor(exec_root, _LOCK_TEXT)
    started: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(pid: str) -> None:
        started.append(pid)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    async def prepare_new(gen_dir: Path) -> dict[str, object]:
        (gen_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (gen_dir / "pyproject.toml").write_text(_PYPROJECT_TEXT, encoding="utf-8")
        (gen_dir / "uv.lock").write_bytes(_LOCK_TEXT.encode("utf-8"))
        return {"installed": True}

    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_new,
    )

    assert result.rollback_status == "not_needed"
    assert result.vendor_key == expected_vendor_key
    assert result.restarted is True
    assert started == ["demo"]
    assert not (result.plugin_dir / "vendor").exists()
    assert store.get_install_record("demo")["vendor_key"] == expected_vendor_key


@pytest.mark.asyncio
async def test_generation_upgrade_with_changed_lock_stays_installed_and_stopped(
    tmp_path: Path,
) -> None:
    exec_root = tmp_path / "plugins"
    store = HostStateStore(path=tmp_path / "host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=tmp_path / "builtin",
        host_state_store=store,
    )
    _populate_external_vendor(exec_root, _LOCK_TEXT)
    started: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(pid: str) -> None:
        started.append(pid)
        raise AssertionError("should not restart when new uv.lock deps are pending")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        revoke_hot_reload_recovery=lambda _pid: None,
        check_root_separation=False,
    )

    async def prepare_new(gen_dir: Path) -> dict[str, object]:
        (gen_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        (gen_dir / "pyproject.toml").write_text(_PYPROJECT_TEXT, encoding="utf-8")
        (gen_dir / "uv.lock").write_text(_LOCK_TEXT + "# new\n", encoding="utf-8")
        return {"installed": True}

    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_new,
    )

    assert result.rollback_status == "not_needed"
    assert result.vendor_key is None
    assert result.restarted is False
    assert started == []
    assert (result.plugin_dir / "plugin.toml").read_text(
        encoding="utf-8"
    ) == NEW_PLUGIN_MANIFEST


@pytest.mark.asyncio
async def test_upgrade_to_package_with_bundled_vendor_keeps_shipped_vendor(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _old_rel, old_dir = _seed_active_generation(catalog, store)
    (old_dir / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")

    async def prepare_new(new_plugin_dir: Path) -> dict[str, object]:
        (new_plugin_dir / "plugin.toml").write_text(
            NEW_PLUGIN_MANIFEST, encoding="utf-8"
        )
        (new_plugin_dir / "uv.lock").write_text(_LOCK_TEXT, encoding="utf-8")
        (new_plugin_dir / "vendor").mkdir()
        (new_plugin_dir / "vendor" / "dependency.txt").write_text(
            "shipped", encoding="utf-8"
        )
        return {"installed": True}

    tx = _build_tx(catalog, store)
    result = await tx.install_or_replace(
        InstallTransactionRequest(plugin_id="demo", channel="market"),
        prepare_payload=prepare_new,
        validate_channel_specific=_async_none,
    )

    assert (result.plugin_dir / "vendor" / "dependency.txt").read_text(
        encoding="utf-8"
    ) == "shipped"
    assert not (result.plugin_dir / "vendor" / ".neko-uv-lock.json").exists()


@pytest.mark.asyncio
async def test_displaced_install_record_is_popped_on_commit_and_restored_on_rollback(
    tmp_path: Path,
) -> None:
    exec_root, store, catalog = _make_tx_env(tmp_path)
    displaced_dir = exec_root / "demo"
    displaced_dir.mkdir(parents=True)
    (displaced_dir / "plugin.toml").write_text(OLD_PLUGIN_MANIFEST, encoding="utf-8")
    displaced_key = make_install_key("user", "demo")
    store.mutate(
        lambda d: d.setdefault("installs", {}).update(
            {
                displaced_key: {
                    "root_id": "user",
                    "rel_code_path": "demo",
                    "channel": "manual",
                    "reason": "user_requested",
                    "source_detail": None,
                    "plugin_id": "demo",
                    "removed": False,
                }
            }
        )
    )

    async def prepare_new(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {"installed": True}

    async def fail_post_commit(_new_dir: Path) -> None:
        assert displaced_key not in store.snapshot()["installs"]
        raise RuntimeError("reject replacement")

    tx = _build_tx(catalog, store)
    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="market",
                displaced_rel_code_path="demo",
            ),
            prepare_payload=prepare_new,
            post_commit_validate=fail_post_commit,
        )

    assert exc_info.value.stage == "post_commit_validate"
    assert isinstance(exc_info.value.cause, RuntimeError)
    assert str(exc_info.value.cause) == "reject replacement"
    assert displaced_key in store.snapshot()["installs"]
    assert displaced_dir.is_dir()

    result = await tx.install_or_replace(
        InstallTransactionRequest(
            plugin_id="demo",
            channel="market",
            displaced_rel_code_path="demo",
        ),
        prepare_payload=prepare_new,
    )

    snap = store.snapshot()
    assert displaced_key not in snap["installs"]
    assert make_install_key("user", result.rel_code_path) in snap["installs"]
    assert not displaced_dir.exists()


@pytest.mark.asyncio
async def test_cancel_during_partial_gc_deletion_does_not_rollback_to_broken_old_dir(
    tmp_path: Path,
) -> None:
    import asyncio
    import threading
    from plugin.server.application.plugins.gc import PluginGarbageCollector

    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    (old_dir / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")

    gc = PluginGarbageCollector(catalog=catalog, host_state_store=store)
    entered_gc = threading.Event()
    release_gc = threading.Event()

    def _partial_failing_gc_run() -> None:
        entered_gc.set()
        assert release_gc.wait(timeout=5.0)
        (old_dir / "mod.py").unlink()
        raise PermissionError("locked plugin.toml after partial delete")

    gc.run = _partial_failing_gc_run  # type: ignore[method-assign]

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        gc=gc,
        refresh_registry=None,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    task = asyncio.create_task(
        tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )
    )
    assert await asyncio.to_thread(entered_gc.wait, 5.0)
    task.cancel()
    await asyncio.sleep(0.02)
    release_gc.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Old dir still exists on disk, but lost mod.py -> must NOT roll back to broken old_rel!
    assert old_dir.is_dir()
    assert not (old_dir / "mod.py").exists()
    _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
    assert store.get_install_record("demo")["rel_code_path"] == new_rel
    assert store.get_install_record("demo")["rel_code_path"] != old_rel
    assert new_dirs[0].is_dir()


@pytest.mark.asyncio
async def test_rollback_after_new_host_started_stops_new_host_before_flip_and_restart(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    events: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(pid: str) -> None:
        active_rel = store.get_install_record(pid)["rel_code_path"]
        events.append(f"stop:{active_rel}")

    async def _start(pid: str) -> None:
        active_rel = store.get_install_record(pid)["rel_code_path"]
        events.append(f"start:{active_rel}")

    def _fail_post_start_migrate(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent != old_dir:
            raise RuntimeError("migrate failed after new host started")
        return False

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: events.append("evict"),
        migrate_profiles_fn=_fail_post_start_migrate,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "completed"
    _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
    assert events == [
        f"stop:{old_rel}",
        "evict",
        f"start:{new_rel}",
        f"stop:{new_rel}",
        "evict",
        f"start:{old_rel}",
    ]
    assert store.get_install_record("demo")["rel_code_path"] == old_rel
    assert old_dir.is_dir()
    assert not new_dirs[0].exists()


@pytest.mark.asyncio
async def test_rollback_skips_old_restart_and_gc_when_stopping_new_host_fails(
    tmp_path: Path,
) -> None:
    from plugin.server.application.plugins.gc import PluginGarbageCollector

    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    gc = PluginGarbageCollector(catalog=catalog, host_state_store=store)
    gc_calls = 0
    real_gc_run = gc.run

    def _counting_gc_run():
        nonlocal gc_calls
        gc_calls += 1
        return real_gc_run()

    gc.run = _counting_gc_run  # type: ignore[method-assign]

    stop_calls = 0
    started_rels: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(pid: str) -> None:
        nonlocal stop_calls
        stop_calls += 1
        if stop_calls == 2:
            raise RuntimeError("failed to stop newly started host")

    async def _start(pid: str) -> None:
        started_rels.append(store.get_install_record(pid)["rel_code_path"])

    def _fail_post_start_migrate(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent != old_dir:
            raise RuntimeError("post-start migrate failed")
        return False

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        gc=gc,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        migrate_profiles_fn=_fail_post_start_migrate,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

    _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "incomplete"
    assert stop_calls == 2
    # Old host must NOT be started while the new host is still running
    assert started_rels == [new_rel]
    # GC must NOT delete new_dir while the new host is still alive
    assert gc_calls == 0
    assert new_dirs[0].is_dir()
    assert old_dir.is_dir()
    assert store.get_install_record("demo")["rel_code_path"] == new_rel
    assert all(item["rel_path"] != new_rel for item in store.list_pending_gc())
    # Running GC afterwards must still preserve the still-running new generation.
    real_gc_run()
    assert new_dirs[0].is_dir()


@pytest.mark.asyncio
async def test_rollback_cleans_newly_created_profiles_toml_on_migrate_cancel(
    tmp_path: Path,
) -> None:
    import asyncio
    import threading

    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    profiles_path = tmp_path / "state" / "plugins" / "demo" / "config" / "profiles.toml"
    assert not profiles_path.exists()

    entered_migrate = threading.Event()
    release_migrate = threading.Event()
    migrate_finished = threading.Event()

    def _blocking_migrate(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent == old_dir:
            return False
        entered_migrate.set()
        assert release_migrate.wait(timeout=5.0)
        try:
            profiles_path.parent.mkdir(parents=True, exist_ok=True)
            profiles_path.write_text('[config_profiles]\nactive = "new"\n', encoding="utf-8")
            return True
        finally:
            migrate_finished.set()

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        migrate_profiles_fn=_blocking_migrate,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    task = asyncio.create_task(
        tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )
    )
    assert await asyncio.to_thread(entered_migrate.wait, 5.0)
    task.cancel()
    await asyncio.sleep(0.02)
    release_migrate.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert migrate_finished.is_set()
    assert not profiles_path.exists()
    assert store.get_install_record("demo")["rel_code_path"] == old_rel
    assert old_dir.is_dir()
    assert not new_dirs[0].exists()


@pytest.mark.asyncio
async def test_rollback_preserves_preexisting_profiles_toml(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    profiles_path = tmp_path / "state" / "plugins" / "demo" / "config" / "profiles.toml"
    profiles_path.parent.mkdir(parents=True, exist_ok=True)
    original_content = '[config_profiles]\nactive = "existing"\n'
    profiles_path.write_text(original_content, encoding="utf-8")

    def _fail_migrate_profiles(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent == old_dir:
            return False
        raise RuntimeError("migrate profiles failed")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        migrate_profiles_fn=_fail_migrate_profiles,
        check_root_separation=False,
    )

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "completed"
    assert profiles_path.is_file()
    assert profiles_path.read_text(encoding="utf-8") == original_content
    assert store.get_install_record("demo")["rel_code_path"] == old_rel
    assert old_dir.is_dir()


@pytest.mark.asyncio
async def test_rollback_deletes_new_profiles_toml_before_restarting_old_host(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    profiles_path = tmp_path / "state" / "plugins" / "demo" / "config" / "profiles.toml"
    assert not profiles_path.exists()

    events: list[tuple[str, bool]] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(_pid: str) -> None:
        current_rel = store.get_install_record("demo")["rel_code_path"]
        events.append((current_rel, profiles_path.exists()))

    def _create_profiles_then_fail(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent == old_dir:
            return False
        profiles_path.parent.mkdir(parents=True, exist_ok=True)
        profiles_path.write_text('[config_profiles]\nactive = "new"\n', encoding="utf-8")
        raise RuntimeError("migrate profiles failed after writing profiles.toml")

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        migrate_profiles_fn=_create_profiles_then_fail,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

    _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "completed"
    assert not profiles_path.exists()
    assert events == [(new_rel, False), (old_rel, False)]


@pytest.mark.asyncio
async def test_rollback_marks_incomplete_and_skips_old_restart_when_profiles_unlink_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    profiles_path = tmp_path / "state" / "plugins" / "demo" / "config" / "profiles.toml"
    assert not profiles_path.exists()

    started_rels: list[str] = []

    async def _is_running(_pid: str) -> bool:
        return True

    async def _stop(_pid: str) -> None:
        return None

    async def _start(_pid: str) -> None:
        started_rels.append(store.get_install_record("demo")["rel_code_path"])

    def _create_profiles_then_fail(_pid: str, manifest_path: Path) -> bool:
        if manifest_path.parent == old_dir:
            return False
        profiles_path.parent.mkdir(parents=True, exist_ok=True)
        profiles_path.write_text('[config_profiles]\nactive = "new"\n', encoding="utf-8")
        raise RuntimeError("migrate profiles failed after writing profiles.toml")

    orig_unlink = Path.unlink

    def _fail_profiles_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == profiles_path:
            raise PermissionError("locked profiles.toml")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _fail_profiles_unlink)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        is_running=_is_running,
        stop_plugin=_stop,
        start_plugin=_start,
        refresh_registry=None,
        evict_modules=lambda _pid: None,
        migrate_profiles_fn=_create_profiles_then_fail,
        check_root_separation=False,
    )

    new_dirs: list[Path] = []

    async def _prepare(new_dir: Path) -> dict[str, object]:
        new_dirs.append(new_dir)
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

    _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "incomplete"
    # Old host must NOT be restarted with the new generation's profiles.toml still on disk.
    assert started_rels == [new_rel]
    assert profiles_path.is_file()
    assert store.get_install_record("demo")["rel_code_path"] == old_rel
    assert old_dir.is_dir()


@pytest.mark.asyncio
async def test_rollback_restores_duplicate_normalized_install_record_for_same_plugin(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    nfc_rel = ".g/11111111/caf\u00e9"
    nfd_rel = ".g/11111111/cafe\u0301"
    nfc_dir = catalog.user_exec_root / ".g" / "11111111" / "caf\u00e9"
    nfc_dir.mkdir(parents=True, exist_ok=True)
    (nfc_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    nfc_key = make_install_key("user", nfc_rel)
    dup_key = make_install_key("user", nfd_rel)
    assert dup_key != nfc_key

    def _seed_dups(draft: dict) -> None:
        draft["installs"][nfc_key] = {
            "root_id": "user",
            "rel_code_path": nfc_rel,
            "plugin_id": "demo",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": "mkt-demo",
                "version": "1.0.0",
                "channel": "stable",
                "package_url": "https://example.invalid/demo.zip",
                "package_sha256": "11" * 32,
                "payload_hash": None,
                "published_at": "2026-01-01T00:00:00Z",
            },
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-01-01T00:00:00Z",
            "removed": False,
        }
        draft["installs"][dup_key] = {
            "root_id": "user",
            "rel_code_path": nfd_rel,
            "plugin_id": "demo",
            "channel": "imported",
            "reason": "user_requested",
            "source_detail": {
                "package_sha256": "ee" * 32,
                "imported_at": "2026-01-01T00:00:00Z",
            },
            "vendor_key": None,
            "installed_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-01-01T00:00:00Z",
            "removed": False,
        }

    store.mutate(_seed_dups)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        migrate_profiles_fn=lambda _pid, _mp: False,
        check_root_separation=False,
    )

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    post_commit_keys: list[str] = []

    async def _fail_validate(_new_dir: Path) -> None:
        post_commit_keys[:] = list(store.snapshot()["installs"].keys())
        raise RuntimeError("boom after commit flip")

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
            post_commit_validate=_fail_validate,
        )

    assert nfc_key not in post_commit_keys
    assert dup_key not in post_commit_keys
    assert exc_info.value.rollback_status == "completed"
    doc = store.snapshot()
    assert nfc_key in doc["installs"]
    assert dup_key in doc["installs"]
    assert doc["installs"][dup_key]["channel"] == "imported"
    assert nfc_dir.is_dir()


@pytest.mark.asyncio
async def test_rollback_preserves_profiles_toml_when_precheck_exists_raises_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    profiles_path = tmp_path / "state" / "plugins" / "demo" / "config" / "profiles.toml"
    profiles_path.parent.mkdir(parents=True, exist_ok=True)
    original_content = '[config_profiles]\nactive = "keep-me"\n'
    profiles_path.write_text(original_content, encoding="utf-8")

    new_migrate_calls = 0

    def _migrate(_pid: str, manifest_path: Path) -> bool:
        nonlocal new_migrate_calls
        if manifest_path.parent != old_dir:
            new_migrate_calls += 1
        return False

    orig_exists = Path.exists
    raise_once = {"flag": True}

    def _flaky_exists(self: Path) -> bool:
        if self == profiles_path and raise_once["flag"]:
            raise_once["flag"] = False
            raise PermissionError("transient stat failure")
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", _flaky_exists)

    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        refresh_registry=None,
        migrate_profiles_fn=_migrate,
        check_root_separation=False,
    )

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    with pytest.raises(InstallTransactionError) as exc_info:
        await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market", migrate_profiles=True),
            prepare_payload=_prepare,
        )

    assert exc_info.value.stage == "migrate_profiles"
    assert exc_info.value.rollback_status == "completed"
    assert new_migrate_calls == 0
    assert profiles_path.is_file()
    assert profiles_path.read_text(encoding="utf-8") == original_content
    assert store.get_install_record("demo")["rel_code_path"] == old_rel


@pytest.mark.asyncio
async def test_b1_bundle_registration_failure_rolls_back_generation_dirs_and_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1 regression: failed bundle HostStateStore registration rolls back promoted .g/ dirs and raises."""
    from plugin import settings
    from plugin.neko_plugin_cli.public import build_bundle
    from plugin.server.application.plugin_cli import service as cli_service
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import (
        authoring_project_store,
        autostart_approvals,
        host_state_store as hss,
    )

    user_root = tmp_path / "user"
    builtin_root = tmp_path / "builtin"
    packages_root = tmp_path / "packages"
    profiles_root = tmp_path / "profiles"
    state_root = tmp_path / "state"
    for d in (user_root, builtin_root, packages_root, profiles_root, state_root):
        d.mkdir(parents=True, exist_ok=True)

    for key, val in (
        ("USER_PLUGIN_CONFIG_ROOT", user_root),
        ("BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root),
        ("USER_PLUGIN_PACKAGES_ROOT", packages_root),
        ("USER_PACKAGE_PROFILES_ROOT", profiles_root),
        ("PLUGIN_STATE_ROOT", state_root),
    ):
        monkeypatch.setattr(settings, key, val)
    monkeypatch.setattr(settings, "get_user_plugin_exec_root", lambda **_k: user_root)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_root)
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    monkeypatch.setattr(authoring_project_store, "list_records", lambda: [])
    hss.reset_host_state_store_for_testing()
    autostart_approvals._reset_cache_for_testing()

    sources = []
    for pid in ("bundle_alpha", "bundle_beta"):
        src = tmp_path / "src" / pid
        src.mkdir(parents=True)
        (src / "plugin.toml").write_text(
            f'[plugin]\nid = "{pid}"\nname = "{pid}"\nversion = "1.0.0"\ntype = "plugin"\n',
            encoding="utf-8",
        )
        (src / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        sources.append(src)
    bundle_path = packages_root / "pair.neko-bundle"
    build_bundle(sources, bundle_path, bundle_id="pair_bundle")

    store = hss.get_host_state_store()
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: None)

    def _fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("simulated disk write fence")

    monkeypatch.setattr(hss, "atomic_write_json", _fail_write)

    with pytest.raises(ServerDomainError) as exc_info:
        await cli_service.PluginCliService().install(
            package=str(bundle_path),
            install_source="imported",
        )

    assert exc_info.value.code == hss.HOST_STATE_WRITE_FAILED
    generations_root = user_root / ".g"
    if generations_root.exists():
        assert not any(generations_root.iterdir())
    assert store.get_install_record("bundle_alpha") is None
    assert store.get_install_record("bundle_beta") is None


@pytest.mark.asyncio
async def test_b7_same_channel_fingerprint_change_resets_permissions_in_commit_flip(
    tmp_path: Path,
) -> None:
    """B7 regression: same-channel fingerprint changes reset permission grants atomically in CommitFlip."""
    from plugin.server.infrastructure.host_state_store import (
        make_default_permissions_entry,
        make_default_plugin_entry,
    )

    _exec_root, store, catalog = _make_tx_env(tmp_path)
    _seed_active_generation(
        catalog,
        store,
        channel="imported",
        source_detail={"package_filename": "a.neko-plugin", "package_sha256": "a" * 64},
    )

    def _grant(draft: dict) -> None:
        entry = draft.setdefault("plugins", {}).setdefault(
            "demo", make_default_plugin_entry()
        )
        perms = make_default_permissions_entry()
        perms["source"] = {"channel": "imported", "fingerprint": "a" * 64}
        perms["permissions"] = {
            "plugin_sdk.main_agent.memory:read": {
                "state": "granted",
                "condition": "in_use",
                "decided_at": "2026-08-29T00:00:00Z",
            }
        }
        entry["permissions"] = perms

    store.mutate(_grant)
    tx = _build_tx(catalog, store)

    async def _prepare(new_dir: Path) -> dict[str, object]:
        (new_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
        return {}

    # Same fingerprint preserves grants
    await tx.install_or_replace(
        InstallTransactionRequest(
            plugin_id="demo",
            channel="imported",
            source_detail={"package_filename": "a.neko-plugin", "package_sha256": "a" * 64},
            reset_permissions_on_channel_change=True,
        ),
        prepare_payload=_prepare,
    )
    snap_same = store.snapshot()
    assert "plugin_sdk.main_agent.memory:read" in snap_same["plugins"]["demo"]["permissions"]["permissions"]

    # Different same-channel fingerprint resets grants atomically
    await tx.install_or_replace(
        InstallTransactionRequest(
            plugin_id="demo",
            channel="imported",
            source_detail={"package_filename": "b.neko-plugin", "package_sha256": "b" * 64},
            reset_permissions_on_channel_change=True,
        ),
        prepare_payload=_prepare,
    )
    snap_diff = store.snapshot()
    assert snap_diff["plugins"]["demo"]["permissions"]["permissions"] == {}


@pytest.mark.asyncio
async def test_uninstall_preserves_consent_when_another_active_generation_exists(
    tmp_path: Path,
) -> None:
    _exec_root, store, catalog = _make_tx_env(tmp_path)
    old_rel, old_dir = _seed_active_generation(catalog, store)
    other_rel, other_dir = catalog.allocate_generation_dir("demo")
    (other_dir / "plugin.toml").write_text(NEW_PLUGIN_MANIFEST, encoding="utf-8")
    store.mutate(
        lambda d: d.setdefault("installs", {}).__setitem__(
            make_install_key("user", other_rel),
            {
                "plugin_id": "demo",
                "root_id": "user",
                "rel_code_path": other_rel,
                "channel": "manual",
                "reason": "user_requested",
                "removed": False,
            },
        )
    )

    forgot: list[str] = []
    tx = PluginInstallationTransaction(
        catalog=catalog,
        host_state_store=store,
        forget_consent=lambda pid: forgot.append(pid),
        refresh_registry=None,
        check_root_separation=False,
    )
    await tx.uninstall(plugin_id="demo", plugin_dir=old_dir, verify_ownership=False)
    assert forgot == []


@pytest.mark.asyncio
async def test_default_single_plugin_install_populates_imported_source_detail_for_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import plugin.settings as settings
    from plugin.neko_plugin_cli.public import pack_plugin
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        get_install_source_manager,
    )
    from plugin.server.application.plugin_cli import service as cli_service
    from plugin.server.application.plugins import permission_service
    from plugin.server.infrastructure import (
        authoring_project_store,
        autostart_approvals,
        host_state_store as hss,
    )
    from plugin.server.infrastructure.plugin_permissions import PluginSource

    user_root = tmp_path / "user"
    builtin_root = tmp_path / "builtin"
    packages_root = tmp_path / "packages"
    profiles_root = tmp_path / "profiles"
    state_root = tmp_path / "state"
    for d in (user_root, builtin_root, packages_root, profiles_root, state_root):
        d.mkdir(parents=True, exist_ok=True)

    for key, val in (
        ("USER_PLUGIN_CONFIG_ROOT", user_root),
        ("BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root),
        ("USER_PLUGIN_PACKAGES_ROOT", packages_root),
        ("USER_PACKAGE_PROFILES_ROOT", profiles_root),
        ("PLUGIN_STATE_ROOT", state_root),
    ):
        monkeypatch.setattr(settings, key, val)
    monkeypatch.setattr(settings, "get_user_plugin_exec_root", lambda **_k: user_root)
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_root)
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(tmp_path / "plugin_host_state.json"))
    monkeypatch.setattr(authoring_project_store, "list_records", lambda: [])
    hss.reset_host_state_store_for_testing()
    autostart_approvals._reset_cache_for_testing()

    src = tmp_path / "src" / "default_pkg"
    src.mkdir(parents=True)
    (src / "plugin.toml").write_text(
        '[plugin]\nid = "default_pkg"\nname = "Default"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    (src / "__init__.py").write_text("V = 1\n", encoding="utf-8")
    pkg1 = packages_root / "default_pkg_v1.neko-plugin"
    pack_plugin(src, pkg1)

    store = hss.get_host_state_store()
    mgr = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    mgr.load()
    monkeypatch.setattr(cli_service, "get_install_source_manager", lambda: mgr)
    monkeypatch.setattr(
        "plugin.server.application.install_source.get_install_source_manager",
        lambda: mgr,
    )

    svc = cli_service.PluginCliService()
    res = await svc.install(package=str(pkg1))
    assert res.get("install_source_warning") is None

    rec = store.get_install_record("default_pkg")
    assert rec is not None
    assert rec["channel"] == "imported"
    assert isinstance(rec["source_detail"], dict)
    assert rec["source_detail"]["package_filename"] == "default_pkg_v1.neko-plugin"
    assert len(rec["source_detail"]["package_sha256"]) == 64

    permission_service._source_cache.clear()
    src = permission_service.current_source("default_pkg")
    assert src == PluginSource("imported", rec["source_detail"]["package_sha256"])
    _ = get_install_source_manager()
