from __future__ import annotations

import asyncio

import pytest

from plugin.server.application.install_source.reconciler import StartupReconciler
from plugin.server.application.plugins import operation_lock as operation_lock_module
from plugin.server.application.plugins.operation_lock import plugin_operation_lock


pytestmark = pytest.mark.plugin_unit


@pytest.mark.asyncio
async def test_startup_reconcile_waits_for_plugin_operation_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    manager = type(
        "Manager",
        (),
        {
            "load": lambda self: calls.append("load"),
            "reconcile": lambda self: calls.append("reconcile"),
        },
    )()
    monkeypatch.setattr(
        operation_lock_module,
        "_reload_install_source_manager_sync",
        lambda: None,
    )

    async with plugin_operation_lock.hold():
        task = asyncio.create_task(StartupReconciler(manager).run())
        await asyncio.sleep(0)
        assert calls == []

    await task
    assert calls == ["load", "reconcile"]


def test_install_source_manager_persists_to_host_state_without_absolute_paths(tmp_path):
    import json
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure.host_state_store import HostStateStore

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    user_root.mkdir()
    builtin_root.mkdir()
    host_state_path = tmp_path / "plugin_host_state.json"

    plugin_dir = user_root / "demo_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo_plugin"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root),
        host_state_store=HostStateStore(path=host_state_path),
    )
    manager.load()
    rev0 = manager.state_rev
    manager.record_import(
        directory_path=plugin_dir,
        package_filename="demo.neko",
        package_sha256="ab" * 32,
        profile_dir=str(tmp_path / "profiles" / "demo_plugin"),
    )
    manager.host_state_store.mutate(
        lambda draft: draft["legacy_layout_migrated_ids"].append("demo_plugin")
    )

    assert manager.state_rev > rev0
    assert host_state_path.is_file()
    raw = json.loads(host_state_path.read_text(encoding="utf-8"))
    install_rec = raw["installs"]["user:demo_plugin"]
    assert install_rec["rel_code_path"] == "demo_plugin"
    assert "profile_dir" not in install_rec
    assert raw["legacy_layout_migrated_ids"] == ["demo_plugin"]
    assert manager.list_legacy_layout_migrated_ids() == ["demo_plugin"]
    assert str(tmp_path) not in host_state_path.read_text(encoding="utf-8")


def test_install_source_manager_reads_sync_and_writes_are_single_entry_scoped(tmp_path):
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    user_root.mkdir()
    builtin_root.mkdir()
    host_state_path = tmp_path / "plugin_host_state.json"
    store = HostStateStore(path=host_state_path)

    plugin_a = user_root / "alpha_plugin"
    plugin_a.mkdir()
    (plugin_a / "plugin.toml").write_text(
        '[plugin]\nid = "alpha_plugin"\nname = "Alpha"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    plugin_b = user_root / "beta_plugin"
    plugin_b.mkdir()
    (plugin_b / "plugin.toml").write_text(
        '[plugin]\nid = "beta_plugin"\nname = "Beta"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    manager.load()

    # Simulate an out-of-band HostStateStore commit for alpha_plugin (e.g. CommitFlip).
    def _seed_alpha(draft):
        draft.setdefault("installs", {})[make_install_key("user", "alpha_plugin")] = {
            "root_id": "user",
            "rel_code_path": "alpha_plugin",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": "mkt-alpha",
                "version": "1.2.3",
                "channel": "stable",
                "package_url": "https://example.invalid/alpha.zip",
                "package_sha256": "cd" * 32,
                "payload_hash": None,
                "published_at": "2026-01-01T00:00:00.000000Z",
                "previous_version": None,
            },
            "vendor_key": "vk-alpha",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-02T00:00:00.000000Z",
            "last_seen_at": "2026-01-02T00:00:00.000000Z",
            "plugin_id": "alpha_plugin",
            "removed": False,
            "package_id": "pkg-alpha",
        }
        draft["install_source_meta"] = {
            "updated_at": "2026-01-02T00:00:00.000000Z",
            "created_at": "2026-01-01T00:00:00.000000Z",
        }

    store.mutate(_seed_alpha)

    # Active read paths must observe alpha_plugin immediately via snapshot().
    assert manager.find_active_user_entry("alpha_plugin") is not None
    assert manager.find_active_market_entry("mkt-alpha") is not None
    assert manager.entry_for_directory(plugin_a) is not None
    assert manager.package_id_for_directory(plugin_a) == "pkg-alpha"

    # Writing beta_plugin must NOT wipe alpha_plugin's install record or vendor_key.
    manager.record_import(
        directory_path=plugin_b,
        package_filename="beta.neko-plugin",
        package_sha256="ef" * 32,
        package_id="pkg-beta",
    )
    snap = store.snapshot()
    assert snap["installs"][make_install_key("user", "alpha_plugin")]["vendor_key"] == "vk-alpha"
    assert snap["installs"][make_install_key("user", "alpha_plugin")]["package_id"] == "pkg-alpha"
    assert snap["installs"][make_install_key("user", "beta_plugin")]["channel"] == "imported"


def test_install_source_manager_degrade_guards(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from plugin.server.application.install_source import manager as mgr_mod
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure.host_state_store import HostStateStore

    class _FakeMaintenanceError(Exception):
        pass

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    user_root.mkdir()
    builtin_root.mkdir()
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )

    monkeypatch.setattr(
        mgr_mod,
        "_maintenance_mode_error_types",
        lambda: (_FakeMaintenanceError,),
    )
    monkeypatch.setattr(
        store,
        "refresh_if_changed",
        lambda: (_ for _ in ()).throw(_FakeMaintenanceError("maintenance_readonly")),
    )
    manager.load()
    assert manager.is_degraded is True

    # Degraded mode must refuse disk writes (mutators raise LOCK_READ_ONLY; reconcile stays in-memory).
    plugin_x = user_root / "degraded_plugin"
    plugin_x.mkdir()
    with pytest.raises(mgr_mod.InstallSourceError) as exc_info:
        manager.record_import(
            directory_path=plugin_x,
            package_filename="degraded.neko-plugin",
            package_sha256="aa" * 32,
        )
    assert exc_info.value.code == "INSTALL_SOURCE_READ_ONLY"
    reconciled = manager.reconcile()
    assert any(e.directory_name == "degraded_plugin" for e in reconciled.entries)
    assert not store.path.exists()


def test_p1_15_recovers_from_transient_write_failure_and_reconcile_catches_maint_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import os
    from plugin.server.application.install_source import manager as mgr_mod
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure.host_state_store import (
        HOST_STATE_WRITE_FAILED,
        HostStateStore,
        make_install_key,
    )

    class _FakeMaintenanceError(Exception):
        pass

    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    user_root.mkdir()
    builtin_root.mkdir()
    plugin_dir = user_root / "DemoPlugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo_plugin"\nname = "Demo"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    manager.load()

    # 1. reconcile() catches *maint_errors (non-RuntimeError custom maintenance error)
    monkeypatch.setattr(
        mgr_mod,
        "_maintenance_mode_error_types",
        lambda: (_FakeMaintenanceError,),
    )
    orig_mutate = store.mutate
    fail_mode = {"on": "maint"}

    def _failing_mutate(fn, **kwargs):
        if fail_mode["on"] == "maint":
            raise _FakeMaintenanceError("maintenance_active")
        if fail_mode["on"] == "write":
            raise mgr_mod.ServerDomainError(
                HOST_STATE_WRITE_FAILED, "transient write failure", 503
            )
        return orig_mutate(fn, **kwargs)

    monkeypatch.setattr(store, "mutate", _failing_mutate)
    # Also simulate write fence active via _assert_writable during maintenance
    write_fenced = {"on": True}
    monkeypatch.setattr(
        store,
        "_assert_writable",
        lambda *_a, **_k: (_ for _ in ()).throw(_FakeMaintenanceError("still_fenced"))
        if write_fenced["on"]
        else None,
    )

    degraded_snap = manager.reconcile()
    assert manager.is_degraded is True
    assert any(e.directory_name == "DemoPlugin" for e in degraded_snap.entries)

    # While write fence is STILL active, snapshot() must keep _read_only=True
    manager.snapshot()
    assert manager.is_degraded is True

    # Once transient write failure & fence clear, snapshot() clears _read_only=False
    fail_mode["on"] = None
    write_fenced["on"] = False
    recovered = manager.snapshot()
    assert manager.is_degraded is False
    assert recovered.entries == ()

    # Subsequent reconcile() persists cleanly
    reconciled = manager.reconcile()
    assert any(e.directory_name == "DemoPlugin" for e in reconciled.entries)

    # 2. normalize_rel_key matching (case-insensitive on Windows)
    if os.name == "nt":
        # Seed a mixed-case entry and lookup with lowercase path
        store.mutate(
            lambda d: d["installs"].__setitem__(
                make_install_key("user", "CasePlugin"),
                {
                    "plugin_id": "case_plugin",
                    "root_id": "user",
                    "rel_code_path": "CasePlugin",
                    "channel": "market",
                    "reason": "user_requested",
                    "source_detail": {
                        "plugin_market_id": "mkt-case",
                        "version": "1.0.0",
                        "channel": "stable",
                        "package_url": "https://example.invalid/case.zip",
                        "package_sha256": "aa" * 32,
                        "payload_hash": None,
                        "published_at": "2026-01-01T00:00:00.000000Z",
                        "previous_version": None,
                    },
                    "vendor_key": "vk-case",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                },
            )
        )
        found = manager.entry_for_directory(user_root / "caseplugin")
        assert found is not None
        assert found.channel == "market"
