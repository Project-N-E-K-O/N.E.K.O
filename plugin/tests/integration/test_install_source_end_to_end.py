"""End-to-end integration tests for the install-source subsystem over HostStateStore."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

import plugin.settings as settings
from plugin.server.application.install_source.manager import (
    InstallSourceError,
    InstallSourceManager,
    _atomic_create_if_missing,
    classify_plugin_path,
    resolve_lock_path,
)
from plugin.server.application.install_source.models import (
    SourceDetailImported,
    SourceDetailMarket,
)
from plugin.server.application.install_source.reconciler import StartupReconciler
from plugin.server.application.install_source.scanner import (
    PluginDirectoryScanner,
)
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.gc import enqueue_pending_gc_in_draft
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_default_plugin_entry,
)

pytestmark = pytest.mark.plugin_unit


def _build_mgr(tmp_path: Path) -> tuple[InstallSourceManager, Path, Path, Path]:
    """Helper: set up builtin_root, user_root, host_state_path under tmp_path."""
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"
    lock_path = tmp_path / "plugins.lock.json"
    host_state_path = tmp_path / "plugin_host_state.json"
    builtin_root.mkdir(parents=True)
    user_root.mkdir(parents=True)
    store = HostStateStore(path=host_state_path)
    scanner = PluginDirectoryScanner(builtin_root, user_root, host_state_store=store)
    mgr = InstallSourceManager(
        lock_path=lock_path,
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=scanner,
        host_state_store=store,
    )
    return mgr, builtin_root, user_root, host_state_path


@pytest.mark.asyncio
async def test_first_startup_migration(tmp_path: Path) -> None:
    """First_Startup seeds HostStateStore with builtin + manual entries."""
    mgr, builtin_root, user_root, host_state_path = _build_mgr(tmp_path)
    (builtin_root / "core").mkdir()
    (user_root / "p1").mkdir()
    (user_root / "p2").mkdir()
    (user_root / "p1" / "plugin.toml").write_text(
        '[plugin]\nid = "p1"\n', encoding="utf-8"
    )
    await StartupReconciler(mgr).run()

    assert host_state_path.exists()
    doc = json.loads(host_state_path.read_text(encoding="utf-8"))
    assert doc["schema_version"] == 1
    entries_by_key = {(e.root_id, e.directory_name): e for e in mgr.list_entries()}
    assert entries_by_key[("builtin", "core")].channel == "builtin"
    assert entries_by_key[("user", "p1")].channel == "manual"
    assert entries_by_key[("user", "p1")].plugin_id == "p1"
    assert entries_by_key[("user", "p2")].channel == "manual"
    e = entries_by_key[("builtin", "core")]
    assert e.installed_at == e.updated_at == e.last_seen_at


def test_upload_and_install_records_source(tmp_path: Path) -> None:
    """record_import persists channel='imported' + sha256 + plugin_id without absolute paths."""
    mgr, _, user_root, host_state_path = _build_mgr(tmp_path)
    target = user_root / "uploaded_plugin"
    target.mkdir()
    (target / "plugin.toml").write_text(
        '[plugin]\nid = "uploaded_plugin"\n', encoding="utf-8"
    )
    mgr.record_import(
        directory_path=target,
        package_filename="uploaded_plugin.neko-plugin",
        package_sha256="d" * 64,
        package_id="uploaded-package",
        profile_dir=str(tmp_path / "profiles" / "custom" / "uploaded-package"),
    )
    entries = mgr.list_entries()
    assert len(entries) == 1
    e = entries[0]
    assert e.channel == "imported"
    assert e.reason == "user_requested"
    assert e.plugin_id == "uploaded_plugin"
    assert e.package_id == "uploaded-package"
    assert mgr.package_id_for_directory(target) == "uploaded-package"
    assert isinstance(e.source_detail, SourceDetailImported)
    assert e.source_detail.package_sha256 == "d" * 64
    # Zero absolute paths persisted inside plugin_host_state.json
    assert str(tmp_path) not in host_state_path.read_text(encoding="utf-8")


def test_market_install_single_write(tmp_path: Path) -> None:
    """record_market writes market directly, never goes through import."""
    mgr, _, user_root, host_state_path = _build_mgr(tmp_path)
    original_record_import = mgr.record_import
    import_calls: list[dict] = []

    def tracked_record_import(**kwargs):
        import_calls.append(kwargs)
        return original_record_import(**kwargs)

    mgr.record_import = tracked_record_import  # type: ignore[method-assign]
    target = user_root / "market_plugin"
    target.mkdir()
    mgr.record_market(
        directory_path=target,
        plugin_market_id="pid-1",
        version="1.0.0",
        package_url="https://m.example/pkg.neko-plugin",
        package_id="market-package",
    )
    assert len(import_calls) == 0
    assert host_state_path.is_file()
    e = mgr.list_entries()[0]
    assert e.channel == "market"
    assert e.package_id == "market-package"
    assert isinstance(e.source_detail, SourceDetailMarket)
    assert e.source_detail.plugin_market_id == "pid-1"
    assert e.source_detail.previous_version is None
    assert e.installed_at == e.updated_at


def test_plugins_endpoint_injects_install_source(tmp_path: Path) -> None:
    """to_api_view returns correct sub-object + default for unknown plugin_id."""
    mgr, _, user_root, _ = _build_mgr(tmp_path)
    target = user_root / "p"
    target.mkdir()
    mgr.record_import(
        directory_path=target,
        package_filename="p.neko-plugin",
        package_sha256="e" * 64,
    )
    view = mgr.to_api_view("p", directory_path=target)
    assert view["source"] == "imported"
    assert view["source_detail"]["package_sha256"] == "e" * 64

    view_miss = mgr.to_api_view("unknown")
    assert view_miss == {
        "source": "unknown",
        "reason": None,
        "installed_at": None,
        "source_detail": None,
    }


def test_soft_delete_via_reconcile(tmp_path: Path) -> None:
    """Disk directory disappears -> reconcile soft-deletes the entry."""
    mgr, _, user_root, _ = _build_mgr(tmp_path)
    (user_root / "p1").mkdir()
    (user_root / "p2").mkdir()
    mgr.reconcile()
    assert len(mgr.list_entries()) == 2

    (user_root / "p1").rmdir()
    mgr.reconcile()
    live = mgr.list_entries()
    assert len(live) == 1
    assert live[0].directory_name == "p2"
    all_entries = mgr.list_entries(include_removed=True)
    assert len(all_entries) == 2


def test_corrupt_host_state_fails_closed_read_only(tmp_path: Path) -> None:
    """Corrupt plugin_host_state.json enters fail-closed corrupt_locked degrade."""
    mgr, _, user_root, host_state_path = _build_mgr(tmp_path)
    host_state_path.write_text("{not valid json", encoding="utf-8")
    (user_root / "rebuild").mkdir()
    mgr.load()
    assert mgr.is_degraded is True
    assert host_state_path.read_text(encoding="utf-8") == "{not valid json"


def test_shared_state_keeps_explicit_execution_root_provenance_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same-named installs in distinct execution roots never share provenance."""
    builtin_root = tmp_path / "builtin"
    first_root = tmp_path / "exec-a" / "plugins"
    second_root = tmp_path / "exec-b" / "plugins"
    state_root = tmp_path / "state" / "plugins"
    builtin_root.mkdir()
    first_plugin = first_root / "same-name"
    second_plugin = second_root / "same-name"
    first_plugin.mkdir(parents=True)
    second_plugin.mkdir(parents=True)

    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    monkeypatch.setattr(settings, "get_plugins_directory", lambda: state_root)

    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(first_root))
    first_lock = resolve_lock_path()
    first_store = HostStateStore(path=tmp_path / "host_a.json")
    first_manager = InstallSourceManager(
        lock_path=first_lock,
        builtin_root=builtin_root,
        user_root=first_root,
        scanner=PluginDirectoryScanner(builtin_root, first_root, host_state_store=first_store),
        host_state_store=first_store,
    )
    first_manager.load()
    first_manager.record_market(
        directory_path=first_plugin,
        plugin_market_id="market-a",
        version="1.0.0",
        package_url="https://example.test/a.neko-plugin",
    )

    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(second_root))
    second_lock = resolve_lock_path()
    second_store = HostStateStore(path=tmp_path / "host_b.json")
    second_manager = InstallSourceManager(
        lock_path=second_lock,
        builtin_root=builtin_root,
        user_root=second_root,
        scanner=PluginDirectoryScanner(builtin_root, second_root, host_state_store=second_store),
        host_state_store=second_store,
    )
    second_manager.load()
    second_manager.record_market(
        directory_path=second_plugin,
        plugin_market_id="market-b",
        version="2.0.0",
        package_url="https://example.test/b.neko-plugin",
    )

    first_manager.reconcile()
    first_entry = first_manager.list_entries()[0]
    second_entry = second_manager.list_entries()[0]

    assert first_lock != second_lock
    assert isinstance(first_entry.source_detail, SourceDetailMarket)
    assert isinstance(second_entry.source_detail, SourceDetailMarket)
    assert first_entry.source_detail.plugin_market_id == "market-a"
    assert second_entry.source_detail.plugin_market_id == "market-b"
    assert first_entry.removed is False
    assert second_entry.removed is False


def test_mark_removed_flips_and_preserves_audit(tmp_path: Path) -> None:
    """mark_removed soft-deletes while preserving installed_at / source_detail."""
    mgr, _, user_root, _ = _build_mgr(tmp_path)
    target = user_root / "plugin_to_delete"
    target.mkdir()
    mgr.record_import(
        directory_path=target,
        package_filename="p.neko-plugin",
        package_sha256="f" * 64,
        package_id="deleted-package",
    )
    before = mgr.list_entries()[0]
    mgr.mark_removed(directory_path=target)

    all_entries = mgr.list_entries(include_removed=True)
    assert len(all_entries) == 1
    after = all_entries[0]
    assert after.removed is True
    assert after.removed_at is not None
    assert after.installed_at == before.installed_at
    assert after.source_detail == before.source_detail
    assert after.channel == "imported"
    assert mgr.list_entries() == []
    assert mgr.package_id_for_directory(target) == ""
    assert mgr.package_id_for_directory(target, include_removed=True) == "deleted-package"


def test_mark_removed_idempotent_and_builtin_locked(tmp_path: Path) -> None:
    """mark_removed: repeat call is a no-op; builtin rejected."""
    mgr, builtin_root, user_root, host_state_path = _build_mgr(tmp_path)
    target = user_root / "p"
    target.mkdir()
    mgr.record_import(
        directory_path=target,
        package_filename="p.neko-plugin",
        package_sha256="a" * 64,
    )
    mgr.mark_removed(directory_path=target)
    rev1 = mgr.state_rev
    removed_at1 = mgr.list_entries(include_removed=True)[0].removed_at
    time.sleep(0.02)
    mgr.mark_removed(directory_path=target)
    assert mgr.state_rev == rev1
    assert mgr.list_entries(include_removed=True)[0].removed_at == removed_at1
    assert host_state_path.is_file()

    builtin_target = builtin_root / "core"
    builtin_target.mkdir()
    with pytest.raises(InstallSourceError) as info:
        mgr.mark_removed(directory_path=builtin_target)
    assert info.value.code == "BUILTIN_CHANNEL_LOCKED"


def test_record_market_captures_previous_version_on_upgrade(tmp_path: Path) -> None:
    """Market upgrade captures previous_version; same-version no-op; promotion=None."""
    mgr, _, user_root, _ = _build_mgr(tmp_path)
    target = user_root / "market_plugin"
    target.mkdir()
    mgr.record_market(
        directory_path=target,
        plugin_market_id="pid-1",
        version="1.0.0",
        package_url="https://m/pkg.neko-plugin",
    )
    assert mgr.list_entries()[0].source_detail.previous_version is None

    mgr.record_market(
        directory_path=target,
        plugin_market_id="pid-1",
        version="2.0.0",
        package_url="https://m/pkg-v2.neko-plugin",
    )
    e = mgr.list_entries()[0]
    assert e.source_detail.version == "2.0.0"
    assert e.source_detail.previous_version == "1.0.0"

    mgr.record_market(
        directory_path=target,
        plugin_market_id="pid-1",
        version="2.0.0",
        package_url="https://m/pkg-v2.neko-plugin",
    )
    assert mgr.list_entries()[0].source_detail.previous_version is None

    target2 = user_root / "promoted"
    target2.mkdir()
    mgr.record_import(
        directory_path=target2,
        package_filename="p.neko-plugin",
        package_sha256="a" * 64,
    )
    mgr.record_market(
        directory_path=target2,
        plugin_market_id="pid-2",
        version="1.0.0",
        package_url="https://m/p.neko-plugin",
    )
    e = next(x for x in mgr.list_entries() if x.directory_name == "promoted")
    assert e.source_detail.previous_version is None


def test_classify_plugin_path_handles_nfc_vs_nfd(tmp_path: Path) -> None:
    """Unicode NFD paths (macOS) classify identically to NFC."""
    import unicodedata

    user_root = tmp_path / "user"
    builtin_root = tmp_path / "builtin"
    user_root.mkdir()
    builtin_root.mkdir()

    name_nfc = "café"
    plugin_dir = user_root / name_nfc
    plugin_dir.mkdir()

    name_nfd = unicodedata.normalize("NFD", name_nfc)
    assert name_nfd != name_nfc
    query_dir = user_root / name_nfd

    root_id, directory_name = classify_plugin_path(
        query_dir, builtin_root=builtin_root, user_root=user_root,
    )
    assert root_id == "user"
    assert unicodedata.normalize("NFC", directory_name) == name_nfc


def test_classify_plugin_path_case_insensitive_match(tmp_path: Path) -> None:
    user_root = tmp_path / "MyPlugins"
    user_root.mkdir()
    (user_root / "cool_plugin").mkdir()

    root_id, directory_name = classify_plugin_path(
        user_root / "cool_plugin",
        builtin_root=tmp_path / "builtin",
        user_root=user_root,
    )
    assert root_id == "user"
    assert directory_name == "cool_plugin"


def test_classify_plugin_path_rejects_lookalike_prefix(tmp_path: Path) -> None:
    user_root = tmp_path / "ba"
    user_root.mkdir()
    impostor = tmp_path / "bar" / "plugin"
    impostor.parent.mkdir()
    impostor.mkdir()

    with pytest.raises(InstallSourceError) as info:
        classify_plugin_path(
            impostor,
            builtin_root=tmp_path / "builtin",
            user_root=user_root,
        )
    assert info.value.code == "PATH_OUTSIDE_ROOTS"


def test_atomic_create_if_missing_preserves_existing_file(tmp_path: Path) -> None:
    lock_path = tmp_path / "plugins.lock.json"
    lock_path.write_bytes(b"existing-admin-bytes")
    assert _atomic_create_if_missing(lock_path, b"new-bytes") is False
    assert lock_path.read_bytes() == b"existing-admin-bytes"


@pytest.mark.asyncio
async def test_scanner_and_reconciler_handle_generations_vendors_pending_gc_and_manual_dropins(
    tmp_path: Path,
) -> None:
    """Scanner tracks active .g/<8hex>/<id>, detects manual drop-ins & deletions, and ignores .g/.v/pending_gc."""
    mgr, builtin_root, user_root, _ = _build_mgr(tmp_path)
    store = mgr.host_state_store
    catalog = PluginCodeCatalog(
        user_exec_root=user_root,
        builtin_root=builtin_root,
        host_state_store=store,
    )

    # 1. Active .g/<8hex>/<id> plugin
    rel_gen, gen_dir = catalog.allocate_generation_dir("gen_plugin")
    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "gen_plugin"\n', encoding="utf-8")

    # 2. External .v/<vendor_key> dir (must NEVER be scanned as a plugin)
    vendor_dir = user_root / ".v" / "cp311-abcdef012345"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "plugin.toml").write_text('[plugin]\nid = "fake_vendor"\n', encoding="utf-8")

    # 3. Orphan unreferenced .g/<8hex>/<id> dir (must NEVER be scanned as manual drop-in)
    orphan_dir = user_root / ".g" / "deadbeef" / "orphan_plugin"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "plugin.toml").write_text('[plugin]\nid = "orphan_plugin"\n', encoding="utf-8")

    # 4. Flat directory queued in pending_gc (must be skipped)
    pending_dir = user_root / "dying_plugin"
    pending_dir.mkdir()
    (pending_dir / "plugin.toml").write_text('[plugin]\nid = "dying_plugin"\n', encoding="utf-8")

    # 5. Legitimate unmanaged manual drop-in
    manual_dir = user_root / "hand_dropped"
    manual_dir.mkdir()
    (manual_dir / "plugin.toml").write_text('[plugin]\nid = "hand_dropped"\n', encoding="utf-8")

    def _seed(draft: dict) -> None:
        entry = draft["plugins"].setdefault("gen_plugin", make_default_plugin_entry())
        entry["install"] = {
            "root_id": "user",
            "rel_code_path": rel_gen,
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {
                "plugin_market_id": "m-gen",
                "version": "1.0.0",
                "package_url": "https://example.test/gen.neko",
            },
            "vendor_key": None,
            "installed_at": "2026-08-29T00:00:00.000000Z",
            "updated_at": "2026-08-29T00:00:00.000000Z",
            "last_seen_at": "2026-08-29T00:00:00.000000Z",
            "plugin_id": "gen_plugin",
            "removed": False,
        }
        enqueue_pending_gc_in_draft(draft, "dying_plugin", kind="code_gen")

    store.mutate(_seed)
    await StartupReconciler(mgr).run()

    live = {e.directory_name: e for e in mgr.list_entries()}
    assert set(live) == {rel_gen, "hand_dropped"}
    assert live[rel_gen].channel == "market"
    assert live[rel_gen].plugin_id == "gen_plugin"
    assert live["hand_dropped"].channel == "manual"
    assert live["hand_dropped"].plugin_id == "hand_dropped"

    # Manually deleting the .g/<8hex>/<id> directory on disk causes reconcile to soft-delete it.
    import shutil

    shutil.rmtree(gen_dir)
    await StartupReconciler(mgr).run()

    live_after = {e.directory_name: e for e in mgr.list_entries()}
    assert set(live_after) == {"hand_dropped"}
    all_after = {e.directory_name: e for e in mgr.list_entries(include_removed=True)}
    assert all_after[rel_gen].removed is True
