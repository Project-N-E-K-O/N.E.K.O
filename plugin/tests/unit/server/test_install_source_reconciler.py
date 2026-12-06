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


@pytest.mark.asyncio
async def test_startup_reconcile_holds_operation_lock_until_worker_exits_on_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from plugin.server.application.plugins import permission_service

    entered = threading.Event()
    release = threading.Event()
    events: list[str] = []
    prune_called = False

    def _reconcile() -> None:
        entered.set()
        assert release.wait(timeout=5.0)
        events.append("reconcile_done")

    manager = type(
        "Manager",
        (),
        {
            "load": lambda self: None,
            "reconcile": lambda self: _reconcile(),
        },
    )()
    monkeypatch.setattr(
        operation_lock_module,
        "_reload_install_source_manager_sync",
        lambda: None,
    )

    def _unexpected_prune(_manager) -> None:
        nonlocal prune_called
        prune_called = True

    monkeypatch.setattr(
        permission_service,
        "prune_uninstalled_plugin_grants",
        _unexpected_prune,
    )

    task = asyncio.create_task(
        StartupReconciler(manager, prune_uninstalled_grants=True).run()
    )
    assert await asyncio.to_thread(entered.wait, 2.0)

    task.cancel()

    async def _acquire_next() -> None:
        async with plugin_operation_lock.hold():
            events.append("next_lock_acquired")

    second_task = asyncio.create_task(_acquire_next())
    await asyncio.sleep(0.05)
    assert not task.done()
    assert "next_lock_acquired" not in events

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(second_task, timeout=2.0)
    assert events == ["reconcile_done", "next_lock_acquired"]
    assert prune_called is False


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

    # 1b. fail_mode="write" (HOST_STATE_WRITE_FAILED) preserves _profile_dirs until commit,
    #     and recovers via BOTH snapshot() and direct _mutate_single_entry (record_import).
    stale_dir = user_root / "GonePlugin"
    stale_dir.mkdir()
    (stale_dir / "plugin.toml").write_text(
        '[plugin]\nid = "gone_plugin"\nname = "Gone"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    manager.record_import(
        directory_path=stale_dir,
        package_filename="gone.neko-plugin",
        package_sha256="bb" * 32,
        profile_dir=str(tmp_path / "profiles" / "gone_plugin"),
    )
    import shutil

    shutil.rmtree(stale_dir)
    stale_prof_key = ("user", HostStateStore.normalize_rel_key("GonePlugin"))
    assert stale_prof_key in manager._profile_dirs

    fail_mode["on"] = "write"
    degraded_write = manager.reconcile()
    assert manager.is_degraded is True
    assert any(e.directory_name == "DemoPlugin" for e in degraded_write.entries)
    # _profile_dirs must NOT be popped when mutate() fails!
    assert stale_prof_key in manager._profile_dirs

    # Recover directly via _mutate_single_entry (record_import) without calling snapshot() first
    fail_mode["on"] = None
    entry = manager.record_import(
        directory_path=plugin_dir,
        package_filename="demo.neko-plugin",
        package_sha256="cc" * 32,
    )
    assert manager.is_degraded is False
    assert entry.channel == "imported"

    # Now reconcile() succeeds and pops the removed plugin's _profile_dirs entry
    manager.reconcile()
    assert stale_prof_key not in manager._profile_dirs

    # Non-recoverable degraded state must STILL strictly reject writes
    with manager._lock:
        manager._enter_degraded_locked("test_degraded", recoverable=False)
    with pytest.raises(mgr_mod.InstallSourceError) as ro_exc:
        manager.record_import(
            directory_path=plugin_dir,
            package_filename="demo.neko-plugin",
            package_sha256="dd" * 32,
        )
    assert ro_exc.value.code == "INSTALL_SOURCE_READ_ONLY"
    with manager._lock:
        manager._read_only = False
        manager._degrade_reason = None
        manager._degrade_recoverable = False

    # 2. normalize_rel_key matching (case-insensitive on Windows) + active-vs-removed priority
    if os.name == "nt":
        # Seed a stale removed "CasePlugin" BEFORE an active "caseplugin" Market row;
        # reconcile() must keep the active Market row instead of letting the removed row steal disc_by_norm.
        def _seed_collision(d):
            d["installs"][make_install_key("user", "CasePlugin")] = {
                "plugin_id": "case_plugin",
                "root_id": "user",
                "rel_code_path": "CasePlugin",
                "channel": "manual",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": None,
                "installed_at": "2026-01-01T00:00:00.000000Z",
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "last_seen_at": "2026-01-01T00:00:00.000000Z",
                "removed": True,
                "removed_at": "2026-01-02T00:00:00.000000Z",
            }
            d["installs"][make_install_key("user", "caseplugin")] = {
                "plugin_id": "case_plugin",
                "root_id": "user",
                "rel_code_path": "caseplugin",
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
                "updated_at": "2026-01-03T00:00:00.000000Z",
                "last_seen_at": "2026-01-03T00:00:00.000000Z",
                "removed": False,
            }

        case_dir = user_root / "caseplugin"
        case_dir.mkdir()
        (case_dir / "plugin.toml").write_text(
            '[plugin]\nid = "case_plugin"\nname = "Case"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
            encoding="utf-8",
        )
        store.mutate(_seed_collision)
        reconciled_collision = manager.reconcile()
        active_case = [
            e for e in reconciled_collision.entries if not e.removed and e.plugin_id == "case_plugin"
        ]
        assert len(active_case) == 1
        assert active_case[0].channel == "market"
        found = manager.entry_for_directory(user_root / "CASEPLUGIN")
        assert found is not None
        assert found.channel == "market"


def test_deferred_load_import_recovery_and_exact_identity_samefile_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import json
    import os
    from plugin.server.application.install_source import manager as mgr_mod
    from plugin.server.application.install_source.manager import InstallSourceManager
    from plugin.server.application.install_source.scanner import PluginDirectoryScanner
    from plugin.server.infrastructure.host_state_store import (
        HostStateStore,
        make_install_key,
    )

    class _FakeMaintenanceError(Exception):
        pass

    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True)
    user_root = tmp_path / "user_plugins"
    builtin_root = tmp_path / "builtin_plugins"
    user_root.mkdir()
    builtin_root.mkdir()

    # Seed a legacy plugins.lock.json next to plugin_host_state.json (which does not exist yet).
    legacy_lock = data_root / "plugins.lock.json"
    legacy_lock.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "entries": [
                    {
                        "root_id": "user",
                        "directory_name": "legacy_mkt",
                        "plugin_id": "legacy_mkt",
                        "channel": "market",
                        "reason": "user_requested",
                        "installed_at": "2026-01-01T00:00:00.000000Z",
                        "updated_at": "2026-01-01T00:00:00.000000Z",
                        "last_seen_at": "2026-01-01T00:00:00.000000Z",
                        "removed": False,
                        "source_detail": {
                            "plugin_market_id": "mkt-legacy",
                            "version": "1.0.0",
                            "channel": "stable",
                            "package_url": "https://example.invalid/legacy.zip",
                            "package_sha256": "11" * 32,
                            "payload_hash": None,
                            "published_at": "2026-01-01T00:00:00.000000Z",
                            "previous_version": None,
                        },
                    }
                ],
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "created_at": "2026-01-01T00:00:00.000000Z",
            }
        ),
        encoding="utf-8",
    )

    store = HostStateStore(path=data_root / "plugin_host_state.json")
    monkeypatch.setattr(
        mgr_mod,
        "_maintenance_mode_error_types",
        lambda: (_FakeMaintenanceError,),
    )
    fenced = {"on": True}
    monkeypatch.setattr(
        store,
        "_assert_writable",
        lambda *_a, **_k: (_ for _ in ()).throw(_FakeMaintenanceError("maint_fence"))
        if fenced["on"]
        else None,
    )

    manager = InstallSourceManager(
        lock_path=legacy_lock,
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    manager.load()
    assert manager.is_degraded is True
    assert manager._needs_import_recovery is True
    assert not store.path.exists()

    # While fenced, snapshot() stays degraded.
    manager.snapshot()
    assert manager.is_degraded is True
    assert manager._needs_import_recovery is True

    # Once fence clears, snapshot() completes deferred legacy import & clears degraded state.
    fenced["on"] = False
    snap = manager.snapshot()
    assert manager.is_degraded is False
    assert manager._needs_import_recovery is False
    assert store.path.exists()
    assert any(
        e.directory_name == "legacy_mkt" and e.channel == "market" for e in snap.entries
    )

    # Exact identity guard: when two distinct directories normalize to the same target_norm
    # and os.path.samefile returns False, _mutate_single_entry must NOT steal the other's record.
    dir_nfc = user_root / "caf\u00e9"
    dir_nfd = user_root / "cafe\u0301"
    dir_nfc.mkdir(exist_ok=True)
    dir_nfd.mkdir(exist_ok=True)
    store.mutate(
        lambda d: d["installs"].__setitem__(
            make_install_key("user", "caf\u00e9"),
            {
                "plugin_id": "cafe_nfc",
                "root_id": "user",
                "rel_code_path": "caf\u00e9",
                "channel": "market",
                "reason": "user_requested",
                "source_detail": {
                    "plugin_market_id": "mkt-cafe",
                    "version": "1.0.0",
                    "channel": "stable",
                    "package_url": "https://example.invalid/cafe.zip",
                    "package_sha256": "ee" * 32,
                    "payload_hash": None,
                    "published_at": "2026-01-01T00:00:00.000000Z",
                    "previous_version": None,
                },
                "vendor_key": "vk-cafe",
                "installed_at": "2026-01-01T00:00:00.000000Z",
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "last_seen_at": "2026-01-01T00:00:00.000000Z",
                "removed": False,
            },
        )
    )
    # Simulate a case/Unicode-sensitive filesystem where caf\u00e9 and cafe\u0301 are distinct dirs.
    monkeypatch.setattr(os.path, "samefile", lambda _a, _b: False)
    imported_nfd = manager.record_import(
        directory_path=dir_nfd,
        package_filename="nfd.neko-plugin",
        package_sha256="ff" * 32,
        plugin_id="cafe_nfd",
    )
    assert imported_nfd.directory_name == "cafe\u0301"
    doc = store.snapshot()
    assert make_install_key("user", "caf\u00e9") in doc["installs"]
    assert make_install_key("user", "cafe\u0301") in doc["installs"]
    assert doc["installs"][make_install_key("user", "caf\u00e9")]["vendor_key"] == "vk-cafe"


def test_reconcile_prefers_active_exact_key_over_missing_unicode_aliased_active_record(
    tmp_path,
) -> None:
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

    # Only the NFD directory exists on disk.
    nfd_dir = user_root / "cafe\u0301"
    nfd_dir.mkdir()
    (nfd_dir / "plugin.toml").write_text(
        '[plugin]\nid = "cafe_nfd"\nname = "Cafe"\nentry = "main:Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    nfc_key = make_install_key("user", "caf\u00e9")
    nfd_key = make_install_key("user", "cafe\u0301")

    def _seed(draft):
        draft.setdefault("installs", {})[nfc_key] = {
            "plugin_id": "cafe_nfc",
            "root_id": "user",
            "rel_code_path": "caf\u00e9",
            "channel": "manual",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": "vk-nfc",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "removed": False,
        }
        draft["installs"][nfd_key] = {
            "plugin_id": "cafe_nfd",
            "root_id": "user",
            "rel_code_path": "cafe\u0301",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": "mkt-cafe",
                "version": "1.2.0",
                "channel": "stable",
                "package_url": "https://example.invalid/cafe.zip",
                "package_sha256": "aa" * 32,
                "payload_hash": None,
                "published_at": "2026-01-01T00:00:00.000000Z",
                "previous_version": None,
            },
            "vendor_key": "vk-nfd",
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-02T00:00:00.000000Z",
            "last_seen_at": "2026-01-02T00:00:00.000000Z",
            "removed": False,
        }

    store.mutate(_seed)
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root, host_state_store=store),
        host_state_store=store,
    )
    manager.load()
    manager.reconcile()

    doc = store.snapshot()
    assert doc["installs"][nfc_key]["removed"] is True
    assert doc["installs"][nfd_key]["removed"] is False
    assert doc["installs"][nfd_key]["channel"] == "market"
    assert doc["installs"][nfd_key]["vendor_key"] == "vk-nfd"
    assert doc["installs"][nfd_key]["source_detail"]["plugin_market_id"] == "mkt-cafe"
