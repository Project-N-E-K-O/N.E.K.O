"""Unit tests for PluginGarbageCollector, MAX_PATH GC, runtime cache purge, and 2-phase PluginInstallationTransaction."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest

from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.gc import (
    PluginGarbageCollector,
    drain_legacy_uninstall_artifacts_sync,
    enqueue_pending_gc_in_draft,
    purge_uninstalled_runtime_caches,
    reclaim_untracked_generations_sync,
)
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionError,
    InstallTransactionRequest,
    PluginInstallationTransaction,
    UninstallTransactionError,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_default_plugin_entry,
    make_install_key,
)
from plugin.utils.long_path import to_long_path


def _write_manifest(plugin_dir: Path, plugin_id: str, *, version: str = "1.0.0") -> Path:
    os.makedirs(to_long_path(plugin_dir), exist_ok=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    return manifest


def _make_env(tmp_path: Path):
    exec_root = tmp_path / "exec"
    builtin_root = tmp_path / "builtin"
    runtime_data_root = tmp_path / "runtime_data"
    store = HostStateStore(path=tmp_path / "plugin_host_state.json")
    catalog = PluginCodeCatalog(
        user_exec_root=exec_root,
        builtin_root=builtin_root,
        host_state_store=store,
        project_records_provider=list,
    )
    gc = PluginGarbageCollector(catalog=catalog, host_state_store=store)
    return exec_root, builtin_root, runtime_data_root, store, catalog, gc


def _seed_active_gen(
    store: HostStateStore,
    catalog: PluginCodeCatalog,
    plugin_id: str,
    *,
    channel: str = "market",
    version: str = "1.0.0",
    vendor_key: str | None = None,
) -> tuple[str, Path]:
    rel_path, plugin_dir = catalog.allocate_generation_dir(plugin_id)
    _write_manifest(plugin_dir, plugin_id, version=version)

    def _mut(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_path)] = {
            "root_id": "user",
            "rel_code_path": rel_path,
            "channel": channel,
            "reason": "user_requested",
            "source_detail": {"version": version} if channel == "market" else None,
            "vendor_key": vendor_key,
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "plugin_id": plugin_id,
            "removed": False,
        }
        entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
        entry.setdefault("permissions", {})["permissions"] = {
            "system.network:connect": {"state": "granted"}
        }
        entry["runtime"]["enabled"] = True
        entry["runtime"]["autostart_gate"] = "approved"

    store.mutate(_mut)
    return rel_path, plugin_dir


class TestPluginGarbageCollector:
    def test_gc_drains_pending_gc_including_max_path_tree_and_prunes_empty_gen_parent(
        self, tmp_path: Path
    ):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)

        rel_old, old_dir = catalog.allocate_generation_dir("deep_plugin")
        _write_manifest(old_dir, "deep_plugin")

        # Build a nested directory tree exceeding Windows MAX_PATH (260 chars).
        deep = old_dir
        for idx in range(12):
            deep = deep / f"segment_{idx:02d}_{'a' * 20}"
        os.makedirs(to_long_path(deep), exist_ok=True)
        deep_file = deep / "payload_file.bin"
        assert len(str(deep_file)) > 270
        with open(to_long_path(deep_file), "wb") as handle:
            handle.write(b"long-path-bytes")

        store.mutate(lambda d: enqueue_pending_gc_in_draft(d, rel_old, kind="code_gen"))

        report = gc.run()
        assert rel_old in report.pending_gc_deleted
        assert report.pending_gc_failed == ()
        assert not os.path.lexists(to_long_path(old_dir))
        # Empty .g/<8hex> parent should also be pruned.
        assert not os.path.lexists(to_long_path(old_dir.parent))
        assert store.list_pending_gc() == []

    def test_gc_retains_pending_gc_when_delete_fails_and_cleans_on_retry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        _exec, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        rel_old, old_dir = catalog.allocate_generation_dir("locked_plugin")
        _write_manifest(old_dir, "locked_plugin")
        store.mutate(lambda d: enqueue_pending_gc_in_draft(d, rel_old, kind="code_gen"))

        import plugin.server.application.plugins.gc as gc_mod

        real_delete = gc_mod._delete_target_long
        monkeypatch.setattr(
            gc_mod,
            "_delete_target_long",
            lambda _target: (_ for _ in ()).throw(PermissionError("WinError 32 locked")),
        )
        first = gc.run()
        assert rel_old in first.pending_gc_failed
        assert len(store.list_pending_gc()) == 1
        assert old_dir.exists()

        # Retry once lock is released
        monkeypatch.setattr(gc_mod, "_delete_target_long", real_delete)
        second = gc.run()
        assert rel_old in second.pending_gc_deleted
        assert store.list_pending_gc() == []
        assert not old_dir.exists()

    def test_gc_sweeps_orphan_generations_and_unreferenced_vendors_preserving_active(
        self, tmp_path: Path
    ):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)

        active_vendor = "cp312-aaaa11112222"
        orphan_vendor = "cp312-deadbeef0000"
        (exec_root / ".v" / active_vendor).mkdir(parents=True)
        (exec_root / ".v" / orphan_vendor).mkdir(parents=True)
        # Fresh in-flight staging dir should be preserved under default staging grace
        staging_vendor = exec_root / ".v" / ".staging-12345678"
        staging_vendor.mkdir(parents=True)

        _rel_active, active_dir = _seed_active_gen(
            store, catalog, "active_p", vendor_key=active_vendor
        )
        store.mutate(
            lambda d: d["vendor_refs"].update(
                {
                    active_vendor: {
                        "lock_sha256": "a" * 64,
                        "python_tag": "cp312-win_amd64",
                        "rel_vendor_path": f".v/{active_vendor}",
                        "created_at": "2026-01-01T00:00:00.000000Z",
                    },
                    orphan_vendor: {
                        "lock_sha256": "b" * 64,
                        "python_tag": "cp312-win_amd64",
                        "rel_vendor_path": f".v/{orphan_vendor}",
                        "created_at": "2026-01-01T00:00:00.000000Z",
                    },
                }
            )
        )

        # Create an orphan generation simulating crash-before-flip
        _rel_orphan, orphan_dir = catalog.allocate_generation_dir("crashed_p")
        _write_manifest(orphan_dir, "crashed_p")

        # Default grace (300s) protects fresh orphans even when active gens exist.
        fresh_report = gc.run()
        assert fresh_report.orphan_generations_deleted == ()
        assert fresh_report.orphan_vendors_deleted == ()
        assert orphan_dir.parent.is_dir()
        assert (exec_root / ".v" / orphan_vendor).is_dir()

        report = gc.run(orphan_grace_seconds=0.0)
        assert f".g/{orphan_dir.parent.name}" in report.orphan_generations_deleted
        assert f".v/{orphan_vendor}" in report.orphan_vendors_deleted
        assert orphan_vendor in report.orphan_vendor_refs_pruned

        assert active_dir.is_dir()
        assert (exec_root / ".v" / active_vendor).is_dir()
        assert staging_vendor.is_dir()
        assert not orphan_dir.parent.exists()
        assert not (exec_root / ".v" / orphan_vendor).exists()
        assert store.get_vendor_ref(active_vendor) is not None
        assert store.get_vendor_ref(orphan_vendor) is None

    def test_gc_is_fail_closed_when_host_state_corrupt_locked(self, tmp_path: Path):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel, orphan_dir = catalog.allocate_generation_dir("keep_on_corrupt")
        _write_manifest(orphan_dir, "keep_on_corrupt")
        store.path.write_text("{not valid json", encoding="utf-8")

        report = gc.run()
        assert report.skipped_corrupt_state is True
        assert orphan_dir.is_dir()

    def test_gc_skips_orphan_sweep_when_host_state_file_missing(self, tmp_path: Path):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel, gen_dir = catalog.allocate_generation_dir("keep_when_missing")
        _write_manifest(gen_dir, "keep_when_missing")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)
        assert not store.path.exists()

        report = gc.run()
        assert report.total_deleted == 0
        assert gen_dir.is_dir()
        assert vendor_dir.is_dir()
        assert not store.path.exists()

    def test_gc_aborts_when_cloudsave_write_fence_active(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from utils.cloudsave_runtime._shared import MaintenanceModeError

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel, orphan_dir = catalog.allocate_generation_dir("keep_on_fence")
        _write_manifest(orphan_dir, "keep_on_fence")
        store.mutate(lambda _d: None)
        monkeypatch.setattr(
            store,
            "_assert_writable",
            lambda _target="gc": (_ for _ in ()).throw(
                MaintenanceModeError("maintenance_readonly", operation="save", target="gc")
            ),
        )

        report = gc.run()
        assert report.skipped_corrupt_state is True
        assert report.total_deleted == 0
        assert orphan_dir.is_dir()

    def test_gc_unlinks_readonly_vendor_lock_marker_before_deleting_orphan_vendor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import stat as stat_mod
        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, _catalog, gc = _make_env(tmp_path)
        store.mutate(lambda _d: None)
        orphan_vendor = exec_root / ".v" / "cp312-deadbeef9999"
        orphan_vendor.mkdir(parents=True)
        marker = orphan_vendor / ".neko-uv-lock.json"
        marker.write_text('{"lock_sha256": "abc"}', encoding="utf-8")
        os.chmod(marker, stat_mod.S_IREAD)
        dll_file = orphan_vendor / "native.pyd"
        dll_file.write_bytes(b"binary")

        # Even if directory removal fails on a locked file, marker must already be unlinked
        def _fail_dir_delete(_target: Path) -> bool:
            assert not marker.exists()
            raise PermissionError("WinError 32 locked dll")

        monkeypatch.setattr(gc_mod, "_delete_target_long", _fail_dir_delete)
        report = gc.run(orphan_grace_seconds=0.0)
        assert report.orphan_vendors_deleted == ()
        assert not marker.exists()
        assert dll_file.is_file()

    @pytest.mark.asyncio
    async def test_lifecycle_startup_skips_gc_when_host_state_import_deferred(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        from plugin.server import lifecycle as lifecycle_mod
        from plugin.server.infrastructure import host_state_store as hss_mod
        from plugin.server.infrastructure import legacy_host_state_import as import_mod
        from plugin.server.infrastructure import permission_switch as switch_mod
        from plugin.server.application.plugins import permission_push as push_mod
        from utils.cloudsave_runtime._shared import MaintenanceModeError

        svc = lifecycle_mod.ServerLifecycleService()
        gc_calls: list[str] = []

        class _FakeGC:
            def run(self):
                gc_calls.append("run")
                return gc_mod_report()

        def gc_mod_report():
            from plugin.server.application.plugins.gc import GarbageCollectReport

            return GarbageCollectReport()

        async def _noop_async(*_a, **_kw):
            return None

        monkeypatch.setattr(
            import_mod,
            "ensure_imported_or_load",
            lambda _store: (_ for _ in ()).throw(
                MaintenanceModeError("maintenance_readonly", operation="save", target="plugin_host_state.json")
            ),
        )
        monkeypatch.setattr(hss_mod, "get_host_state_store", lambda: object())
        monkeypatch.setattr(switch_mod.switch_store, "load", lambda: None)
        monkeypatch.setattr(push_mod.permission_push_service, "start", lambda: None)
        monkeypatch.setattr(svc._hot_reload_service, "wait_for_stopped", _noop_async)
        monkeypatch.setattr(svc._hot_reload_service, "start", lambda: False)
        monkeypatch.setattr(lifecycle_mod, "emit_lifecycle_event", lambda _e: None)
        monkeypatch.setattr(svc, "_clear_runtime_state", lambda: None)

        from plugin.server.application.plugins.layout_migration import LayoutMigrationResult

        async def _empty_migrate():
            return LayoutMigrationResult()

        monkeypatch.setattr(lifecycle_mod, "migrate_legacy_plugin_layout", _empty_migrate)
        monkeypatch.setattr(lifecycle_mod, "PluginGarbageCollector", _FakeGC)
        monkeypatch.setattr(lifecycle_mod, "get_install_source_manager", lambda: None)
        monkeypatch.setattr(lifecycle_mod, "_ensure_plugin_router_started", _noop_async)
        monkeypatch.setattr(svc, "ensure_delivery_path_started", _noop_async)
        monkeypatch.setattr(svc, "_refresh_registry_and_start_autostart_plugins", _noop_async)
        monkeypatch.setattr(lifecycle_mod.status_manager, "start_status_consumer", _noop_async)
        monkeypatch.setattr(lifecycle_mod.metrics_collector, "start", _noop_async)

        await svc.startup()
        assert svc._host_state_ready is False
        assert gc_calls == []

    def test_purge_uninstalled_runtime_caches_removes_meta_and_capability_report(
        self, tmp_path: Path
    ):
        rt_root = tmp_path / "runtime"
        meta_dir = rt_root / "plugin-runtime" / "meta-cache" / "alpha"
        meta_dir.mkdir(parents=True)
        (meta_dir / "abc.json").write_text("{}", encoding="utf-8")

        other_meta = rt_root / "plugin-runtime" / "meta-cache" / "beta"
        other_meta.mkdir(parents=True)
        (other_meta / "xyz.json").write_text("{}", encoding="utf-8")

        reports_dir = rt_root / "plugin-runtime" / "capability-reports"
        reports_dir.mkdir(parents=True)
        alpha_report = reports_dir / f"{hashlib.sha256(b'alpha').hexdigest()}.json"
        beta_report = reports_dir / f"{hashlib.sha256(b'beta').hexdigest()}.json"
        alpha_report.write_text('{"status": "ok"}', encoding="utf-8")
        beta_report.write_text('{"status": "ok"}', encoding="utf-8")

        res = purge_uninstalled_runtime_caches("alpha", runtime_data_root=rt_root)
        assert res == {"meta_cache_removed": True, "capability_report_removed": True}
        assert not meta_dir.exists()
        assert not alpha_report.exists()
        assert other_meta.is_dir()
        assert beta_report.is_file()

    def test_reclaim_untracked_generations_recovers_missing_host_state_and_locks_autostart(
        self, tmp_path: Path
    ):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        assert not store.path.exists()

        rel_older, older_dir = catalog.allocate_generation_dir("demo")
        _write_manifest(older_dir, "demo", version="1.0.0")
        rel_newer, newer_dir = catalog.allocate_generation_dir("demo")
        _write_manifest(newer_dir, "demo", version="2.0.0")

        # Make newer_dir deterministically newer by mtime
        os.utime(older_dir, (1_700_000_000, 1_700_000_000))
        os.utime(newer_dir, (1_700_000_100, 1_700_000_100))

        reclaimed = reclaim_untracked_generations_sync(
            user_exec_root=exec_root,
            host_state_store=store,
        )
        assert reclaimed == (rel_newer,)
        assert store.path.exists()

        snap = store.snapshot()
        inst = snap["installs"][make_install_key("user", rel_newer)]
        assert inst["channel"] == "manual"
        assert inst["removed"] is False
        assert inst["plugin_id"] == "demo"
        assert snap["plugins"]["demo"]["runtime"]["autostart_gate"] == "pending"
        assert (store.get_runtime_record("demo", fail_closed=False) or {}).get("autostart_gate") == "pending"

        # Subsequent GC pass preserves the recovered generation and sweeps only the superseded older one
        report = gc.run(orphan_grace_seconds=0.0)
        assert newer_dir.is_dir()
        assert not older_dir.parent.exists()
        assert f".g/{older_dir.parent.name}" in report.orphan_generations_deleted

    def test_gc_unified_grace_protects_fresh_orphans_and_sweeps_aged_with_zero_active_gens(
        self, tmp_path: Path
    ):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        # Empty host state file (0 active gens)
        store.mutate(lambda _d: None)
        assert store.path.exists()

        _rel_valid, valid_dir = catalog.allocate_generation_dir("recovered_p")
        _write_manifest(valid_dir, "recovered_p", version="1.0.0")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        # Fresh orphans are protected by default orphan_grace_seconds=300.0
        report = gc.run()
        assert report.total_deleted == 0
        assert valid_dir.is_dir()
        assert vendor_dir.is_dir()
        # GC must not mutate HostStateStore to re-register entries during gc.run()
        assert store.get_install_record("recovered_p") is None

        # Aged orphans past 300s grace are swept consistently even with 0 active gens
        old_ts = time.time() - 400.0
        os.utime(valid_dir.parent, (old_ts, old_ts))
        os.utime(vendor_dir, (old_ts, old_ts))
        aged_report = gc.run()
        assert f".g/{valid_dir.parent.name}" in aged_report.orphan_generations_deleted
        assert f".v/{vendor_dir.name}" in aged_report.orphan_vendors_deleted
        assert not valid_dir.parent.exists()
        assert not vendor_dir.exists()

    def test_drain_legacy_uninstall_artifacts_handles_committed_and_ignores_uncommitted_backups(
        self, tmp_path: Path
    ):
        import json

        exec_root, _builtin, _rt, store, _catalog, gc = _make_env(tmp_path)
        store.mutate(lambda _d: None)
        backups_root = exec_root / ".uninstall-backups"

        tx_committed = "a" * 32
        committed_dir = backups_root / tx_committed
        committed_payload = committed_dir / "payload" / "old_plugin"
        committed_payload.mkdir(parents=True)
        (committed_payload / "mod.py").write_text("x = 1\n", encoding="utf-8")
        (committed_dir / "committed.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "transaction_id": tx_committed,
                    "original_dir": str(exec_root.resolve(strict=False) / "old_plugin"),
                    "staged_dir": str(committed_dir.resolve(strict=False) / "payload" / "old_plugin"),
                }
            ),
            encoding="utf-8",
        )

        tx_uncommitted = "b" * 32
        uncommitted_dir = backups_root / tx_uncommitted
        (uncommitted_dir / "payload" / "wip_plugin").mkdir(parents=True)

        gc.run()
        assert not committed_dir.exists()
        assert uncommitted_dir.is_dir()

        # Once the uncommitted backup is gone, draining removes .uninstall-backups too
        (uncommitted_dir / "payload" / "wip_plugin").rmdir()
        (uncommitted_dir / "payload").rmdir()
        uncommitted_dir.rmdir()
        tx_committed_2 = "c" * 32
        committed_dir_2 = backups_root / tx_committed_2
        (committed_dir_2 / "payload" / "other_plugin").mkdir(parents=True)
        (committed_dir_2 / "committed.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "transaction_id": tx_committed_2,
                    "original_dir": str(exec_root.resolve(strict=False) / "other_plugin"),
                    "staged_dir": str(committed_dir_2.resolve(strict=False) / "payload" / "other_plugin"),
                }
            ),
            encoding="utf-8",
        )
        drained = drain_legacy_uninstall_artifacts_sync(
            user_exec_root=exec_root,
            state_root=tmp_path / "state_root" / "plugins",
            user_config_root=tmp_path / "cfg_root" / "plugins",
        )
        assert drained == 1
        assert not backups_root.exists()

    def test_drain_legacy_uninstall_artifacts_drains_package_profile_cleanup_json(
        self, tmp_path: Path
    ):
        import json

        data_root = tmp_path / "data"
        state_root = data_root / "plugins"
        user_config_root = data_root / ".neko-plugin-installations" / "plugins"
        state_root.mkdir(parents=True)
        user_config_root.mkdir(parents=True)

        staging_dir = (data_root / f".demo.deleting-{'d' * 32}").resolve(strict=False)
        staging_dir.mkdir(parents=True)
        (staging_dir / "profile.toml").write_text("k = 'v'\n", encoding="utf-8")

        cleanup_manifest = data_root / "package_profile_cleanup.json"
        cleanup_manifest.write_text(
            json.dumps([str(staging_dir)]),
            encoding="utf-8",
        )

        drained = drain_legacy_uninstall_artifacts_sync(
            user_exec_root=user_config_root,
            state_root=state_root,
            user_config_root=user_config_root,
        )
        assert drained == 1
        assert not staging_dir.exists()
        assert not cleanup_manifest.exists()

    def test_drain_legacy_package_profile_cleanup_dict_schema_and_partial_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import json
        import plugin.server.application.plugins.gc as gc_mod

        data_root = tmp_path / "data"
        state_root = data_root / "plugins"
        user_config_root = data_root / ".neko-plugin-installations" / "plugins"
        state_root.mkdir(parents=True)
        user_config_root.mkdir(parents=True)

        ok_dir = (data_root / f".alpha.deleting-{'a' * 32}").resolve(strict=False)
        locked_dir = (data_root / f".beta.deleting-{'b' * 32}").resolve(strict=False)
        ok_dir.mkdir(parents=True)
        locked_dir.mkdir(parents=True)
        (ok_dir / "p.toml").write_text("k = '1'\n", encoding="utf-8")
        (locked_dir / "p.toml").write_text("k = '2'\n", encoding="utf-8")

        cleanup_manifest = data_root / "package_profile_cleanup.json"
        cleanup_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "staged_paths": [str(ok_dir), str(locked_dir)],
                }
            ),
            encoding="utf-8",
        )

        real_rmtree = gc_mod.rmtree_long

        def _fail_on_locked(target: Path) -> None:
            if Path(target).resolve(strict=False) == locked_dir:
                raise PermissionError("locked profile dir")
            real_rmtree(target)

        monkeypatch.setattr(gc_mod, "rmtree_long", _fail_on_locked)
        partial = drain_legacy_uninstall_artifacts_sync(
            user_exec_root=user_config_root,
            state_root=state_root,
            user_config_root=user_config_root,
        )
        assert partial == 1
        assert not ok_dir.exists()
        assert locked_dir.is_dir()
        assert json.loads(cleanup_manifest.read_text(encoding="utf-8")) == {
            "schema_version": 1,
            "staged_paths": [str(locked_dir)],
        }

        monkeypatch.setattr(gc_mod, "rmtree_long", real_rmtree)
        rest = drain_legacy_uninstall_artifacts_sync(
            user_exec_root=user_config_root,
            state_root=state_root,
            user_config_root=user_config_root,
        )
        assert rest == 1
        assert not locked_dir.exists()
        assert not cleanup_manifest.exists()

    def test_drain_legacy_package_profile_cleanup_rejects_out_of_root_paths(
        self, tmp_path: Path
    ):
        import json

        data_root = tmp_path / "data"
        state_root = data_root / "plugins"
        user_config_root = data_root / ".neko-plugin-installations" / "plugins"
        state_root.mkdir(parents=True)
        user_config_root.mkdir(parents=True)

        outside_root = tmp_path / "outside"
        outside_dir = (outside_root / f".victim.deleting-{'f' * 32}").resolve(strict=False)
        outside_dir.mkdir(parents=True)
        sentinel = outside_dir / "keep.txt"
        sentinel.write_text("must-survive", encoding="utf-8")

        traversal_raw = str(data_root / ".." / "outside" / f".victim.deleting-{'f' * 32}")
        in_root_dir = (data_root / f".ok.deleting-{'e' * 32}").resolve(strict=False)
        in_root_dir.mkdir(parents=True)
        (in_root_dir / "old.toml").write_text("k = 'v'\n", encoding="utf-8")

        cleanup_manifest = data_root / "package_profile_cleanup.json"
        cleanup_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "staged_paths": [str(outside_dir), traversal_raw, str(in_root_dir)],
                }
            ),
            encoding="utf-8",
        )

        drained = drain_legacy_uninstall_artifacts_sync(
            user_exec_root=user_config_root,
            state_root=state_root,
            user_config_root=user_config_root,
        )
        assert drained == 1
        assert not in_root_dir.exists()
        assert outside_dir.is_dir()
        assert sentinel.read_text(encoding="utf-8") == "must-survive"
        assert json.loads(cleanup_manifest.read_text(encoding="utf-8")) == {
            "schema_version": 1,
            "staged_paths": [str(outside_dir), traversal_raw],
        }

    def test_gc_drains_legacy_uninstall_artifacts_when_host_state_file_missing(
        self, tmp_path: Path
    ):
        import json

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel, gen_dir = catalog.allocate_generation_dir("keep_when_missing")
        _write_manifest(gen_dir, "keep_when_missing")

        backups_root = exec_root / ".uninstall-backups"
        tx_id = "e" * 32
        committed_dir = backups_root / tx_id
        (committed_dir / "payload" / "legacy_p").mkdir(parents=True)
        (committed_dir / "committed.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "transaction_id": tx_id,
                    "original_dir": str(exec_root.resolve(strict=False) / "legacy_p"),
                    "staged_dir": str(committed_dir.resolve(strict=False) / "payload" / "legacy_p"),
                }
            ),
            encoding="utf-8",
        )
        assert not store.path.exists()

        report = gc.run()
        assert report.total_deleted == 0
        assert not backups_root.exists()
        assert gen_dir.is_dir()

    def test_gc_preserves_generations_when_gen_root_scandir_raises_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        store.mutate(lambda _d: None)
        _rel_valid, valid_dir = catalog.allocate_generation_dir("keep_on_scandir_err")
        _write_manifest(valid_dir, "keep_on_scandir_err")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        gen_root_norm = os.path.normcase(os.path.normpath(str(to_long_path(exec_root / ".g"))))
        real_scandir = gc_mod.os.scandir

        def _failing_scandir(path="."):
            if os.path.normcase(os.path.normpath(str(path))) == gen_root_norm:
                raise PermissionError("transient EACCES on .g")
            return real_scandir(path)

        monkeypatch.setattr(gc_mod.os, "scandir", _failing_scandir)
        report = gc.run(orphan_grace_seconds=0.0)
        assert report.total_deleted == 0
        assert valid_dir.is_dir()
        assert vendor_dir.is_dir()

    @pytest.mark.parametrize("failure_mode", ["manifest_open", "manifest_lstat", "dir_lstat"])
    def test_gc_preserves_generations_when_candidate_manifest_or_lstat_raises_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
    ):
        import builtins

        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel_valid, valid_dir = catalog.allocate_generation_dir("keep_on_stat_or_read_err")
        _write_manifest(valid_dir, "keep_on_stat_or_read_err")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        manifest_norm = os.path.normcase(
            os.path.normpath(str(to_long_path(valid_dir / "plugin.toml")))
        )
        valid_dir_norm = os.path.normcase(os.path.normpath(str(to_long_path(valid_dir))))

        if failure_mode == "manifest_open":
            real_open = builtins.open

            def _failing_open(file, *args, **kwargs):
                if os.path.normcase(os.path.normpath(str(file))) == manifest_norm:
                    raise PermissionError("transient EACCES reading plugin.toml")
                return real_open(file, *args, **kwargs)

            monkeypatch.setattr(gc_mod, "open", _failing_open, raising=False)
        else:
            target_norm = manifest_norm if failure_mode == "manifest_lstat" else valid_dir_norm
            real_lstat = gc_mod.os.lstat

            def _failing_lstat(path, *args, **kwargs):
                if os.path.normcase(os.path.normpath(str(path))) == target_norm:
                    raise PermissionError(f"transient EACCES on {failure_mode}")
                return real_lstat(path, *args, **kwargs)

            monkeypatch.setattr(gc_mod.os, "lstat", _failing_lstat)

        assert (
            reclaim_untracked_generations_sync(
                user_exec_root=exec_root,
                host_state_store=store,
            )
            == ()
        )
        assert not store.path.exists()
        store.mutate(lambda _d: None)
        report = gc.run()
        assert report.total_deleted == 0
        assert valid_dir.is_dir()
        assert vendor_dir.is_dir()

    @pytest.mark.parametrize("failure_mode", ["gen_root", "gen_dir", "plugin_dir"])
    def test_gc_preserves_generations_on_single_shot_dir_lstat_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
    ):
        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel_valid, valid_dir = catalog.allocate_generation_dir("keep_on_single_stat_err")
        _write_manifest(valid_dir, "keep_on_single_stat_err")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        targets = {
            "gen_root": exec_root / ".g",
            "gen_dir": valid_dir.parent,
            "plugin_dir": valid_dir,
        }
        target_norm = os.path.normcase(os.path.normpath(str(to_long_path(targets[failure_mode]))))
        real_lstat = gc_mod.os.lstat
        failed_once = {"done": False}

        def _single_shot_lstat(path, *args, **kwargs):
            if (
                not failed_once["done"]
                and os.path.normcase(os.path.normpath(str(path))) == target_norm
            ):
                failed_once["done"] = True
                raise PermissionError(f"single-shot transient EACCES on {failure_mode}")
            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(gc_mod.os, "lstat", _single_shot_lstat)

        assert (
            reclaim_untracked_generations_sync(
                user_exec_root=exec_root,
                host_state_store=store,
            )
            == ()
        )
        assert failed_once["done"] is True
        assert not store.path.exists()

        store.mutate(lambda _d: None)
        if failure_mode in {"gen_root", "gen_dir"}:
            failed_once["done"] = False
            report = gc.run(orphan_grace_seconds=0.0)
            assert failed_once["done"] is True
        else:
            report = gc.run()
        assert report.total_deleted == 0
        assert valid_dir.is_dir()
        assert vendor_dir.is_dir()

    def test_gc_unrelated_pending_gc_does_not_disable_untracked_generation_protection(
        self, tmp_path: Path
    ):
        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel_valid, valid_dir = catalog.allocate_generation_dir("keep_untracked")
        _write_manifest(valid_dir, "keep_untracked")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        stale_flat = exec_root / "stale_flat_plugin"
        stale_flat.mkdir(parents=True)
        (stale_flat / "mod.py").write_text("x = 1\n", encoding="utf-8")
        store.mutate(lambda d: enqueue_pending_gc_in_draft(d, "stale_flat_plugin", kind="code_gen"))

        report = gc.run()
        assert report.pending_gc_deleted == ("stale_flat_plugin",)
        assert report.orphan_generations_deleted == ()
        assert report.orphan_vendors_deleted == ()
        assert not stale_flat.exists()
        assert valid_dir.is_dir()
        assert vendor_dir.is_dir()

        # Explicit 0.0 grace sweeps consistently regardless of active generation count
        sweep_report = gc.run(orphan_grace_seconds=0.0)
        assert f".g/{valid_dir.parent.name}" in sweep_report.orphan_generations_deleted
        assert f".v/{vendor_dir.name}" in sweep_report.orphan_vendors_deleted
        assert not valid_dir.parent.exists()
        assert not vendor_dir.exists()


class TestPluginInstallationTransaction:
    @pytest.mark.asyncio
    async def test_upgrade_commits_atomically_and_gcs_old_only_after_poststart(
        self, tmp_path: Path
    ):
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        events: list[str] = []

        async def _is_running(_pid: str) -> bool:
            return True

        async def _stop(pid: str) -> None:
            events.append(f"stop:{pid}")

        async def _start(pid: str) -> None:
            # Critical invariant: old_dir MUST STILL EXIST during PostStart so rollback is possible!
            assert old_dir.is_dir()
            events.append(f"start:{pid}")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=_is_running,
            stop_plugin=_stop,
            start_plugin=_start,
            refresh_registry=None,
            evict_modules=lambda pid: events.append(f"evict:{pid}"),
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            revoke_hot_reload_recovery=lambda pid: events.append(f"revoke:{pid}"),
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {"version": "2.0.0"}

        result = await tx.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )

        assert result.restarted is True
        assert result.rollback_status == "not_needed"
        assert result.old_rel_code_path == old_rel
        assert result.rel_code_path != old_rel
        assert result.plugin_dir.is_dir()
        assert store.get_install_record("demo")["rel_code_path"] == result.rel_code_path
        # Old generation was garbage-collected AFTER PostStart succeeded.
        assert not old_dir.exists()
        assert store.list_pending_gc() == []
        assert events == ["stop:demo", "evict:demo", "start:demo", "revoke:demo"]

    @pytest.mark.asyncio
    async def test_crash_before_flip_preserves_old_state_and_orphan_swept_by_gc(
        self, tmp_path: Path
    ):
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        created_new_dir: list[Path] = []

        async def _failing_prepare(new_dir: Path) -> dict:
            created_new_dir.append(new_dir)
            _write_manifest(new_dir, "demo", version="2.0.0")
            raise RuntimeError("simulated crash during unpack")

        with pytest.raises(InstallTransactionError) as exc_info:
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_failing_prepare,
            )

        assert exc_info.value.stage == "prepare"
        assert exc_info.value.rollback_status == "completed"
        assert store.get_install_record("demo")["rel_code_path"] == old_rel
        assert old_dir.is_dir()
        assert not created_new_dir[0].exists()

        # Also simulate an abrupt SIGKILL leaving an uncleaned .g/<8hex> orphan before flip
        _orphan_rel, orphan_dir = catalog.allocate_generation_dir("demo")
        _write_manifest(orphan_dir, "demo", version="2.1.0")
        report = gc.run(orphan_grace_seconds=0.0)
        assert f".g/{orphan_dir.parent.name}" in report.orphan_generations_deleted
        assert old_dir.is_dir()

    @pytest.mark.asyncio
    async def test_crash_after_flip_poststart_failure_rolls_back_atomically(
        self, tmp_path: Path
    ):
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        start_calls: list[str] = []

        async def _start(pid: str) -> None:
            current_rel = store.get_install_record(pid)["rel_code_path"]
            start_calls.append(current_rel)
            if current_rel != old_rel:
                raise RuntimeError("new generation crashed on startup")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(True),
            stop_plugin=lambda _pid: _async_val(None),
            start_plugin=_start,
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        created_new_dir: list[Path] = []

        async def _prepare(new_dir: Path) -> dict:
            created_new_dir.append(new_dir)
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {"version": "2.0.0"}

        with pytest.raises(InstallTransactionError) as exc_info:
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
            )

        assert exc_info.value.stage == "restart"
        assert exc_info.value.rollback_status == "completed"
        # First start attempted the new gen; rollback flipped back and restarted old_rel!
        assert len(start_calls) == 2
        assert start_calls[0] != old_rel
        assert start_calls[1] == old_rel
        # HostStateStore is atomically back at old_rel, old_dir intact, broken new_dir GC'd!
        assert store.get_install_record("demo")["rel_code_path"] == old_rel
        assert store.get_permissions_record("demo")["permissions"]["system.network:connect"]["state"] == "granted"
        assert old_dir.is_dir()
        assert not created_new_dir[0].exists()
        assert store.list_pending_gc() == []

    @pytest.mark.asyncio
    async def test_uninstall_clears_state_purges_caches_and_restores_builtin_when_present(
        self, tmp_path: Path
    ):
        _exec, builtin_root, rt_root, store, catalog, gc = _make_env(tmp_path)
        _old_rel, old_dir = _seed_active_gen(store, catalog, "override_p", channel="market")
        _write_manifest(builtin_root / "override_p", "override_p", version="0.9.0")

        # Seed runtime caches
        meta_dir = rt_root / "plugin-runtime" / "meta-cache" / "override_p"
        meta_dir.mkdir(parents=True)
        (meta_dir / "cache.json").write_text("{}", encoding="utf-8")
        reports_dir = rt_root / "plugin-runtime" / "capability-reports"
        reports_dir.mkdir(parents=True)
        report_file = reports_dir / f"{hashlib.sha256(b'override_p').hexdigest()}.json"
        report_file.write_text('{"status": "ok"}', encoding="utf-8")

        restarted: list[str] = []
        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(True),
            stop_plugin=lambda _pid: _async_val(None),
            start_plugin=lambda pid: _async_append(restarted, pid),
            refresh_registry=lambda: _async_val(None),
            evict_modules=lambda _pid: None,
            remove_runtime_metadata=lambda _pid: None,
            clear_llm_tools=lambda _pid: None,
            revoke_hot_reload_recovery=lambda _pid: None,
            forget_consent=lambda _pid: None,
            schedule_capability_analysis=lambda _pid: None,
            forget_capability_analysis=lambda _pid: None,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        result = await tx.uninstall("override_p")
        assert result.deleted_from_disk is True
        assert result.restored_builtin is True
        assert result.preference_action == "preserved"
        assert result.runtime_restart == "succeeded"
        assert result.cleanup_pending is False
        assert restarted == ["override_p"]
        assert not old_dir.exists()
        assert not meta_dir.exists()
        assert not report_file.exists()
        assert store.get_install_record("override_p") is None
        assert (store.get_permissions_record("override_p").get("permissions") or {}) == {}
        assert store.get_runtime_record("override_p")["enabled"] is True
        assert store.list_pending_gc() == []

    @pytest.mark.asyncio
    async def test_uninstall_rejects_manual_and_builtin_ownership(self, tmp_path: Path):
        _exec, builtin_root, rt_root, store, catalog, gc = _make_env(tmp_path)
        _seed_active_gen(store, catalog, "manual_p", channel="manual")
        _write_manifest(builtin_root / "builtin_p", "builtin_p")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        with pytest.raises(UninstallTransactionError) as manual_exc:
            await tx.uninstall("manual_p")
        assert manual_exc.value.code == "PLUGIN_MANUAL_NOT_MANAGED"
        assert manual_exc.value.status_code == 409

        with pytest.raises(UninstallTransactionError) as builtin_exc:
            await tx.uninstall("builtin_p")
        assert builtin_exc.value.code == "PLUGIN_UNINSTALL_BUILTIN_FORBIDDEN"
        assert builtin_exc.value.status_code == 403

    @pytest.mark.asyncio
    async def test_uninstall_without_builtin_clears_runtime_overrides_and_plugin_entry(
        self, tmp_path: Path
    ):
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        _old_rel, old_dir = _seed_active_gen(store, catalog, "solo_user_p", channel="imported")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=lambda: _async_val(None),
            evict_modules=lambda _pid: None,
            remove_runtime_metadata=lambda _pid: None,
            clear_llm_tools=lambda _pid: None,
            revoke_hot_reload_recovery=lambda _pid: None,
            forget_consent=lambda _pid: None,
            forget_capability_analysis=lambda _pid: None,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        result = await tx.uninstall("solo_user_p")
        assert result.deleted_from_disk is True
        assert result.restored_builtin is False
        assert result.preference_action == "cleared"
        assert result.runtime_restart == "not_needed"
        assert not old_dir.exists()
        assert store.get_plugin_entry("solo_user_p") is None
        assert store.list_pending_gc() == []

    @pytest.mark.asyncio
    async def test_uninstall_runtime_alias_clears_declared_id_owner_and_deletes_dir(
        self, tmp_path: Path
    ):
        exec_root, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        alias_dir = exec_root / "demo_1"
        manifest = _write_manifest(alias_dir, "demo", version="1.0.0")

        def _seed_alias(draft: dict) -> None:
            draft.setdefault("installs", {})[make_install_key("user", "demo_1")] = {
                "root_id": "user",
                "rel_code_path": "demo_1",
                "channel": "market",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": None,
                "installed_at": "2026-01-01T00:00:00.000000Z",
                "updated_at": "2026-01-01T00:00:00.000000Z",
                "last_seen_at": "2026-01-01T00:00:00.000000Z",
                "plugin_id": "demo",
                "removed": False,
            }
            draft["plugins"].setdefault("demo", make_default_plugin_entry())

        store.mutate(_seed_alias)

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=lambda: _async_val(None),
            evict_modules=lambda _pid: None,
            remove_runtime_metadata=lambda _pid: None,
            clear_llm_tools=lambda _pid: None,
            revoke_hot_reload_recovery=lambda _pid: None,
            forget_consent=lambda _pid: None,
            forget_capability_analysis=lambda _pid: None,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        result = await tx.uninstall("demo_1", config_path=manifest)
        assert result.deleted_from_disk is True
        assert result.cleanup_pending is False
        assert result.preference_action == "cleared"
        assert not alias_dir.exists()
        assert store.get_plugin_entry("demo") is None
        assert store.list_pending_gc() == []

    @pytest.mark.asyncio
    async def test_hard_crash_after_flip_before_gc_drains_on_next_startup_collect_now(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        _exec, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op.lock"))
        old_rel, old_dir = _seed_active_gen(store, catalog, "crash_after_p", version="1.0.0")
        new_rel, new_dir = catalog.allocate_generation_dir("crash_after_p")
        _write_manifest(new_dir, "crash_after_p", version="2.0.0")

        # Simulate process dying immediately after the atomic HostStateStore flip before GC ran.
        def _flip(draft: dict) -> None:
            installs = draft.setdefault("installs", {})
            old_inst = installs.pop(make_install_key("user", old_rel))
            old_inst["rel_code_path"] = new_rel
            installs[make_install_key("user", new_rel)] = old_inst
            enqueue_pending_gc_in_draft(draft, old_rel, kind="code_gen")

        store.mutate(_flip)
        assert old_dir.is_dir()
        assert new_dir.is_dir()

        # Next startup GC runs asynchronously via collect_now() under plugin_operation_lock
        report = await gc.collect_now()
        assert old_rel in report.pending_gc_deleted
        assert not old_dir.exists()
        assert new_dir.is_dir()
        assert catalog.resolve_active_dir("crash_after_p") == new_dir
        assert store.list_pending_gc() == []


async def _async_val(value):
    return value


async def _async_append(target: list[str], item: str) -> None:
    target.append(item)


class TestTransactionHardeningTrack1B:
    @pytest.mark.asyncio
    async def test_b2_failed_rollback_flip_does_not_run_gc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        gc_calls = 0

        def _counting_gc() -> object:
            nonlocal gc_calls
            gc_calls += 1
            return gc.run()

        monkeypatch.setattr(gc, "run", _counting_gc)

        real_mutate = store.mutate
        mutate_calls = 0

        def _fail_second_mutate(fn, **kwargs):
            nonlocal mutate_calls
            mutate_calls += 1
            if mutate_calls == 2:
                raise OSError("rollback disk full")
            return real_mutate(fn, **kwargs)

        monkeypatch.setattr(store, "mutate", _fail_second_mutate)

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        async def _fail_post(_new_dir: Path) -> None:
            raise RuntimeError("post commit failed")

        with pytest.raises(InstallTransactionError) as exc_info:
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
                post_commit_validate=_fail_post,
            )

        assert exc_info.value.rollback_status == "incomplete"
        assert gc_calls == 0
        # old_dir MUST NOT be deleted when RollbackFlip failed!
        assert old_dir.is_dir()
        assert store.get_install_record("demo")["rel_code_path"] != old_rel

    @pytest.mark.asyncio
    async def test_b8_refresh_registry_default_vs_explicit_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import plugin.server.application.plugins.installation_transactions.transaction as tx_mod

        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        default_calls = 0

        async def _fake_default_refresh() -> None:
            nonlocal default_calls
            default_calls += 1

        monkeypatch.setattr(tx_mod, "_default_refresh_registry", _fake_default_refresh)

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="1.0.0")
            return {}

        tx_default = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )
        await tx_default.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )
        assert default_calls == 1

        tx_none = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )
        await tx_none.install_or_replace(
            InstallTransactionRequest(plugin_id="demo", channel="market"),
            prepare_payload=_prepare,
        )
        assert default_calls == 1

    @pytest.mark.asyncio
    async def test_b9_channel_change_resets_and_notifies_on_commit_and_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plugin.server.infrastructure import plugin_permissions

        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        _seed_active_gen(store, catalog, "demo", channel="imported", version="1.0.0")

        reset_calls: list[str] = []
        notified: list[frozenset[str]] = []

        def _fake_reset(draft: dict, pid: str) -> bool:
            reset_calls.append(pid)
            perms = draft["plugins"][pid].setdefault("permissions", {})
            perms["permissions"] = {}
            perms["grants_reset"] = {"at": "2026-01-01T00:00:00Z", "reason": "source_changed"}
            return True

        def _fake_notify(pids: frozenset[str]) -> None:
            notified.append(pids)

        monkeypatch.setattr(
            plugin_permissions,
            "reset_permissions_for_source_change_in_draft",
            _fake_reset,
            raising=False,
        )
        monkeypatch.setattr(
            plugin_permissions,
            "notify_permissions_changed",
            _fake_notify,
            raising=False,
        )

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        # Post-commit fails -> reset on commit, then restored on rollback -> notified twice!
        async def _fail_post(_new_dir: Path) -> None:
            assert (store.get_permissions_record("demo").get("permissions") or {}) == {}
            assert notified == [frozenset({"demo"})]
            raise RuntimeError("reject upgrade")

        with pytest.raises(InstallTransactionError):
            await tx.install_or_replace(
                InstallTransactionRequest(
                    plugin_id="demo",
                    channel="market",
                    reset_permissions_on_channel_change=True,
                ),
                prepare_payload=_prepare,
                post_commit_validate=_fail_post,
            )

        assert reset_calls == ["demo"]
        assert notified == [frozenset({"demo"}), frozenset({"demo"})]
        assert (
            store.get_permissions_record("demo")["permissions"]["system.network:connect"]["state"]
            == "granted"
        )

        # Same-channel upgrade with reset_permissions_on_channel_change=True does NOT reset
        reset_calls.clear()
        notified.clear()
        await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="imported",
                reset_permissions_on_channel_change=True,
            ),
            prepare_payload=_prepare,
        )
        assert reset_calls == []
        assert notified == []

    @pytest.mark.asyncio
    async def test_b16_post_stop_pre_commit_deferred_profile_migration_and_displaced_gc(
        self, tmp_path: Path
    ) -> None:
        exec_root, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        displaced_dir = exec_root / "demo"
        _write_manifest(displaced_dir, "demo", version="0.5.0")

        migrated_manifests: list[Path] = []
        events: list[str] = []

        def _record_migrate(_pid: str, manifest_path: Path) -> bool:
            migrated_manifests.append(manifest_path)
            events.append(f"migrate:{manifest_path.parent.name}")
            return True

        async def _stop(pid: str) -> None:
            events.append(f"stop:{pid}")

        async def _start(pid: str) -> None:
            events.append(f"start:{pid}")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(True),
            stop_plugin=_stop,
            start_plugin=_start,
            refresh_registry=None,
            evict_modules=lambda _pid: events.append("evict"),
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=_record_migrate,
            revoke_hot_reload_recovery=lambda _pid: None,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        # 1. Fail in post_stop_pre_commit -> new_manifest_path NEVER migrated, displaced_dir kept, plugin restarted!
        async def _failing_hook(new_dir: Path) -> None:
            events.append("post_stop_pre_commit")
            assert store.get_install_record("demo")["rel_code_path"] == old_rel
            assert new_dir.is_dir()
            raise RuntimeError("pre-commit hook failed")

        with pytest.raises(InstallTransactionError) as exc_info:
            await tx.install_or_replace(
                InstallTransactionRequest(
                    plugin_id="demo",
                    channel="market",
                    displaced_rel_code_path="demo",
                ),
                prepare_payload=_prepare,
                post_stop_pre_commit=_failing_hook,
            )

        assert exc_info.value.stage == "post_stop_pre_commit"
        assert exc_info.value.rollback_status == "completed"
        assert migrated_manifests == [old_dir / "plugin.toml"]
        assert events == ["migrate:demo", "stop:demo", "post_stop_pre_commit", "start:demo"]
        assert displaced_dir.is_dir()

        # 2. Fail post-commit -> displaced_rel_code_path is removed from pending_gc on rollback!
        migrated_manifests.clear()
        events.clear()

        async def _ok_hook(_new_dir: Path) -> None:
            events.append("post_stop_pre_commit")

        async def _fail_post(_new_dir: Path) -> None:
            pending_rels = [item["rel_path"] for item in store.list_pending_gc()]
            assert "demo" in pending_rels
            assert old_rel in pending_rels
            raise RuntimeError("post commit reject")

        with pytest.raises(InstallTransactionError):
            await tx.install_or_replace(
                InstallTransactionRequest(
                    plugin_id="demo",
                    channel="market",
                    displaced_rel_code_path="demo",
                ),
                prepare_payload=_prepare,
                post_stop_pre_commit=_ok_hook,
                post_commit_validate=_fail_post,
            )

        assert store.list_pending_gc() == []
        assert displaced_dir.is_dir()

        # 3. Succeed -> both old_dir and displaced_dir are GC'd, new_manifest_path migrated after commit!
        migrated_manifests.clear()
        events.clear()
        res = await tx.install_or_replace(
            InstallTransactionRequest(
                plugin_id="demo",
                channel="market",
                displaced_rel_code_path="demo",
            ),
            prepare_payload=_prepare,
            post_stop_pre_commit=_ok_hook,
        )
        assert not old_dir.exists()
        assert not displaced_dir.exists()
        assert migrated_manifests == [old_dir / "plugin.toml", res.plugin_dir / "plugin.toml"]
        assert events.index("post_stop_pre_commit") > events.index("stop:demo")

    @pytest.mark.asyncio
    async def test_b25_cancelled_error_triggers_full_rollback_and_reraises(
        self, tmp_path: Path
    ) -> None:
        import asyncio

        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        restarted: list[str] = []

        assert not hasattr(PluginInstallationTransaction.install_or_replace, "__wrapped__")

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(True),
            stop_plugin=lambda _pid: _async_val(None),
            start_plugin=lambda pid: _async_append(restarted, pid),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        created_dirs: list[Path] = []

        async def _prepare(new_dir: Path) -> dict:
            created_dirs.append(new_dir)
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        # 1. Pre-commit cancellation cleans uncommitted generation, restarts plugin, re-raises
        async def _cancel_pre_commit(_new_dir: Path) -> None:
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
                post_stop_pre_commit=_cancel_pre_commit,
            )

        assert store.get_install_record("demo")["rel_code_path"] == old_rel
        assert old_dir.is_dir()
        assert not created_dirs[0].exists()
        assert restarted == ["demo"]

        # 2. Post-commit cancellation triggers full rollback and re-raises CancelledError
        created_dirs.clear()
        restarted.clear()

        async def _cancel_post(_new_dir: Path) -> None:
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
                post_commit_validate=_cancel_post,
            )

        assert store.get_install_record("demo")["rel_code_path"] == old_rel
        assert old_dir.is_dir()
        assert not created_dirs[0].exists()
        assert restarted == ["demo"]
        assert store.list_pending_gc() == []

    @pytest.mark.asyncio
    async def test_failed_post_commit_validate_does_not_leak_new_profiles_toml(
        self, tmp_path: Path
    ) -> None:
        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        _old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")
        profiles_dir = tmp_path / "state" / "demo" / "config"
        leaked_profiles = profiles_dir / "profiles.toml"

        def _migrate_profiles(_pid: str, manifest_path: Path) -> bool:
            if manifest_path.parent != old_dir:
                profiles_dir.mkdir(parents=True, exist_ok=True)
                leaked_profiles.write_text('[profiles.default]\nkey = "new"\n', encoding="utf-8")
                return True
            return False

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=_migrate_profiles,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        async def _prepare(new_dir: Path) -> dict:
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        async def _fail_post(_new_dir: Path) -> None:
            raise RuntimeError("post commit rejected")

        with pytest.raises(InstallTransactionError) as exc_info:
            await tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
                post_commit_validate=_fail_post,
            )

        assert exc_info.value.stage == "post_commit_validate"
        assert exc_info.value.rollback_status == "completed"
        assert not leaked_profiles.exists()

    @pytest.mark.asyncio
    async def test_cancellation_during_commit_mutate_and_gc_run_maintains_consistency(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        import threading

        _exec, _builtin, rt_root, store, catalog, gc = _make_env(tmp_path)
        old_rel, old_dir = _seed_active_gen(store, catalog, "demo", version="1.0.0")

        # 1. Cancel while store.mutate(_apply_commit_flip) is in-flight in worker thread.
        entered_commit = threading.Event()
        release_commit = threading.Event()
        real_mutate = store.mutate
        mutate_count = 0

        def _blocking_commit_mutate(fn, **kwargs):
            nonlocal mutate_count
            mutate_count += 1
            if mutate_count == 1:
                entered_commit.set()
                assert release_commit.wait(timeout=5.0)
            return real_mutate(fn, **kwargs)

        monkeypatch.setattr(store, "mutate", _blocking_commit_mutate)

        tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=store,
            gc=gc,
            is_running=lambda _pid: _async_val(False),
            refresh_registry=None,
            evict_modules=lambda _pid: None,
            dependencies_pending_fn=lambda *_a, **_kw: False,
            reusable_vendor_key_fn=lambda *_a, **_kw: None,
            migrate_profiles_fn=lambda _pid, _mp: False,
            runtime_data_root=rt_root,
            check_root_separation=False,
        )

        new_dirs: list[Path] = []

        async def _prepare(new_dir: Path) -> dict:
            new_dirs.append(new_dir)
            _write_manifest(new_dir, "demo", version="2.0.0")
            return {}

        task1 = asyncio.create_task(
            tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
            )
        )
        assert await asyncio.to_thread(entered_commit.wait, 5.0)
        task1.cancel()
        await asyncio.sleep(0.02)
        release_commit.set()
        with pytest.raises(asyncio.CancelledError):
            await task1

        assert store.get_install_record("demo")["rel_code_path"] == old_rel
        assert old_dir.is_dir()
        assert not new_dirs[0].exists()
        assert store.list_pending_gc() == []

        # 2. Cancel while post-commit gc.run() is in-flight in worker thread:
        #    gc_future completes before rollback checks, keeping HostStateStore <-> disk consistent.
        monkeypatch.setattr(store, "mutate", real_mutate)
        entered_gc = threading.Event()
        release_gc = threading.Event()
        real_gc_run = gc.run
        gc_finished = threading.Event()

        def _blocking_gc_run(*args, **kwargs):
            entered_gc.set()
            assert release_gc.wait(timeout=5.0)
            try:
                return real_gc_run(*args, **kwargs)
            finally:
                gc_finished.set()

        monkeypatch.setattr(gc, "run", _blocking_gc_run)
        new_dirs.clear()

        task2 = asyncio.create_task(
            tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
            )
        )
        assert await asyncio.to_thread(entered_gc.wait, 5.0)
        task2.cancel()
        await asyncio.sleep(0.02)
        release_gc.set()
        with pytest.raises(asyncio.CancelledError):
            await task2

        assert gc_finished.is_set()
        active_rel = store.get_install_record("demo")["rel_code_path"]
        active_dir = catalog.resolve_rel_code_path(active_rel, root_id="user")
        _root_id, new_rel = catalog.rel_code_path_for(new_dirs[0])
        assert active_rel == new_rel
        assert active_dir.is_dir()
        assert not old_dir.exists()
        assert new_dirs[0].is_dir()
        assert store.list_pending_gc() == []

        # 3. Cancel while gc.run() fails inside post-commit GC -> drains gc_future and settles
        #    forward on the already-committed new generation with old_dir queued in pending_gc.
        monkeypatch.setattr(gc, "run", real_gc_run)
        active_rel_before = store.get_install_record("demo")["rel_code_path"]
        active_dir_before = catalog.resolve_rel_code_path(active_rel_before, root_id="user")
        entered_gc_fail = threading.Event()
        release_gc_fail = threading.Event()
        gc_call_idx = 0

        def _failing_first_gc(*args, **kwargs):
            nonlocal gc_call_idx
            gc_call_idx += 1
            if gc_call_idx == 1:
                entered_gc_fail.set()
                assert release_gc_fail.wait(timeout=5.0)
                raise OSError("transient gc failure")
            return real_gc_run(*args, **kwargs)

        monkeypatch.setattr(gc, "run", _failing_first_gc)
        new_dirs.clear()

        task3 = asyncio.create_task(
            tx.install_or_replace(
                InstallTransactionRequest(plugin_id="demo", channel="market"),
                prepare_payload=_prepare,
            )
        )
        assert await asyncio.to_thread(entered_gc_fail.wait, 5.0)
        task3.cancel()
        await asyncio.sleep(0.02)
        release_gc_fail.set()
        with pytest.raises(asyncio.CancelledError):
            await task3

        _root_id, new_rel3 = catalog.rel_code_path_for(new_dirs[0])
        assert store.get_install_record("demo")["rel_code_path"] == new_rel3
        assert new_dirs[0].is_dir()
        assert active_dir_before.is_dir()
        assert any(
            entry.get("rel_path") == active_rel_before for entry in store.list_pending_gc()
        )
        # Subsequent GC run cleanly reclaims the displaced old generation.
        real_gc_run()
        assert not active_dir_before.exists()
        assert store.list_pending_gc() == []

    def test_delete_target_long_propagates_lstat_permission_error_and_retains_pending_gc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _active_rel, _active_dir = _seed_active_gen(store, catalog, "active_p")
        locked_rel, locked_dir = catalog.allocate_generation_dir("locked_p")
        _write_manifest(locked_dir, "locked_p")
        store.mutate(lambda d: enqueue_pending_gc_in_draft(d, locked_rel, kind="code_gen"))

        # Absent target is confirmed absent without raising
        assert gc_mod._delete_target_long(exec_root / "does_not_exist") is True

        locked_norm = os.path.normcase(os.path.normpath(str(to_long_path(locked_dir))))
        real_lstat = gc_mod.os.lstat

        def _perm_lstat(path, *args, **kwargs):
            if os.path.normcase(os.path.normpath(str(path))) == locked_norm:
                raise PermissionError("EACCES during lstat")
            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(gc_mod.os, "lstat", _perm_lstat)
        with pytest.raises(PermissionError):
            gc_mod._delete_target_long(locked_dir)

        report = gc.run()
        assert report.pending_gc_deleted == ()
        assert report.pending_gc_failed == (locked_rel,)
        assert [item["rel_path"] for item in store.list_pending_gc()] == [locked_rel]

    def test_partial_generation_scan_error_aborts_reclaim_and_orphan_sweep(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import plugin.server.application.plugins.gc as gc_mod

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        _rel_ok, ok_dir = catalog.allocate_generation_dir("ok_plugin")
        _write_manifest(ok_dir, "ok_plugin")
        _rel_bad, bad_dir = catalog.allocate_generation_dir("bad_plugin")
        _write_manifest(bad_dir, "bad_plugin")
        vendor_dir = exec_root / ".v" / "cp312-abcd12345678"
        vendor_dir.mkdir(parents=True)

        bad_gen_norm = os.path.normcase(os.path.normpath(str(to_long_path(bad_dir.parent))))
        real_scandir = gc_mod.os.scandir

        def _partial_scandir(path="."):
            if os.path.normcase(os.path.normpath(str(path))) == bad_gen_norm:
                raise PermissionError("transient EACCES on second generation")
            return real_scandir(path)

        monkeypatch.setattr(gc_mod.os, "scandir", _partial_scandir)

        # Partial scan must abort reclaim conservatively even though ok_dir was scanned
        assert (
            gc_mod._scan_valid_generation_candidates(exec_root / ".g", set()) is None
        )
        assert (
            reclaim_untracked_generations_sync(
                user_exec_root=exec_root,
                host_state_store=store,
            )
            == ()
        )
        assert not store.path.exists()

        # Fresh orphans are protected under default 300s grace
        store.mutate(lambda _d: None)
        report = gc.run()
        assert report.total_deleted == 0
        assert ok_dir.is_dir()
        assert bad_dir.is_dir()
        assert vendor_dir.is_dir()

        # And gen_root scandir OSError aborts even with orphan_grace_seconds=0.0
        gen_root_norm = os.path.normcase(os.path.normpath(str(to_long_path(exec_root / ".g"))))

        def _gen_root_scandir(path="."):
            if os.path.normcase(os.path.normpath(str(path))) == gen_root_norm:
                raise PermissionError("transient EACCES on .g")
            return real_scandir(path)

        monkeypatch.setattr(gc_mod.os, "scandir", _gen_root_scandir)
        abort_report = gc.run(orphan_grace_seconds=0.0)
        assert abort_report.total_deleted == 0
        assert ok_dir.is_dir()
        assert bad_dir.is_dir()
        assert vendor_dir.is_dir()

    def test_reclaim_untracked_generations_binds_reusable_external_vendor_key(
        self, tmp_path: Path
    ) -> None:
        from plugin.neko_plugin_cli.core import uv_lock_install as lock_install
        from plugin.server.application.plugin_lock_dependencies import make_vendor_key

        exec_root, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        rel_gen, gen_dir = catalog.allocate_generation_dir("locked_dep_p")
        _write_manifest(gen_dir, "locked_dep_p", version="1.0.0")
        (gen_dir / "pyproject.toml").write_text(
            '[project]\nname = "locked-dep-p"\nversion = "1"\ndependencies = ["demo-lib==1"]\n',
            encoding="utf-8",
        )
        lock_text = "version = 1\n"
        (gen_dir / "uv.lock").write_bytes(lock_text.encode("utf-8"))
        digest = hashlib.sha256(lock_text.encode("utf-8")).hexdigest()
        expected_vendor_key = make_vendor_key(digest)
        vendor_dir = exec_root / ".v" / expected_vendor_key
        dist_info = vendor_dir / "demo_lib-1.dist-info"
        dist_info.mkdir(parents=True)
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n",
            encoding="utf-8",
        )
        lock_install.write_lock_marker(vendor_dir, digest)

        reclaimed = reclaim_untracked_generations_sync(
            user_exec_root=exec_root,
            host_state_store=store,
        )
        assert reclaimed == (rel_gen,)
        inst = store.snapshot()["installs"][make_install_key("user", rel_gen)]
        assert inst["vendor_key"] == expected_vendor_key

        report = gc.run()
        assert report.orphan_vendors_deleted == ()
        assert vendor_dir.is_dir()

    @pytest.mark.asyncio
    async def test_collect_now_holds_operation_lock_until_worker_finishes_on_cancel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        import threading
        from plugin.server.application.plugins.operation_lock import plugin_operation_lock

        _exec, _builtin, _rt, store, catalog, gc = _make_env(tmp_path)
        monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / ".op.lock"))
        store.mutate(lambda _d: None)

        entered_run = threading.Event()
        release_run = threading.Event()
        exited_run = threading.Event()
        real_run = gc.run

        def _blocking_run(*args, **kwargs):
            entered_run.set()
            assert release_run.wait(timeout=5.0)
            try:
                return real_run(*args, **kwargs)
            finally:
                exited_run.set()

        monkeypatch.setattr(gc, "run", _blocking_run)

        collect_task = asyncio.create_task(gc.collect_now())
        assert await asyncio.to_thread(entered_run.wait, 5.0)

        second_acquired = asyncio.Event()

        async def _contender() -> None:
            async with plugin_operation_lock.hold():
                assert exited_run.is_set()
                second_acquired.set()

        contender_task = asyncio.create_task(_contender())
        await asyncio.sleep(0.02)

        collect_task.cancel()
        await asyncio.sleep(0.05)
        # Lock must remain held until gc.run() finishes in the worker thread.
        assert not collect_task.done()
        assert not second_acquired.is_set()

        release_run.set()
        with pytest.raises(asyncio.CancelledError):
            await collect_task

        await asyncio.wait_for(contender_task, timeout=5.0)
        assert exited_run.is_set()
        assert second_acquired.is_set()
