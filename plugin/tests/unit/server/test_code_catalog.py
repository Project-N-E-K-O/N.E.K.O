"""Unit tests for PluginCodeCatalog, compact .g/.v layout, manual drop-ins, and external vendor mount/audit."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from plugin.core.host import (
    _prepare_child_plugin_vendor_path,
    resolve_child_plugin_external_vendor_dir,
)
from plugin.core.system_audit import SystemAuditor
from plugin.neko_plugin_cli.core.uv_lock_install import (
    runtime_python_tag,
    write_lock_marker,
)
from plugin.server.application.plugin_lock_dependencies import (
    _bind_vendor_in_host_state,
    dependencies_pending,
    make_vendor_key,
    resolve_reusable_vendor_key,
)
from plugin.server.application.plugins.code_catalog import (
    GENERATION_ID_RE,
    PluginCodeCatalog,
)
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    make_install_key,
)


def _write_manifest(plugin_dir: Path, plugin_id: str, *, version: str = "1.0.0") -> Path:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        f'[plugin]\nid = "{plugin_id}"\nname = "{plugin_id}"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    return manifest


def _make_store(tmp_path: Path) -> HostStateStore:
    return HostStateStore(path=tmp_path / "plugin_host_state.json")


def _record_user_install(
    store: HostStateStore,
    plugin_id: str,
    rel_code_path: str,
    *,
    channel: str = "market",
    vendor_key: str | None = None,
) -> None:
    def _mut(draft: dict) -> None:
        draft.setdefault("installs", {})[make_install_key("user", rel_code_path)] = {
            "root_id": "user",
            "rel_code_path": rel_code_path,
            "channel": channel,
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": vendor_key,
            "installed_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "last_seen_at": "2026-01-01T00:00:00.000000Z",
            "plugin_id": plugin_id,
            "removed": False,
        }

    store.mutate(_mut)


class TestCompactLayoutAndClassification:
    def test_allocate_generation_dir_preserves_plugin_id_and_compact_format(self, tmp_path: Path):
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        store = _make_store(tmp_path)
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=list,
        )

        rel_path, abs_path = catalog.allocate_generation_dir("my_plugin")
        parts = rel_path.split("/")
        assert len(parts) == 3
        assert parts[0] == ".g"
        assert GENERATION_ID_RE.fullmatch(parts[1]) is not None
        assert parts[2] == "my_plugin"
        assert abs_path.name == "my_plugin"
        assert abs_path.is_dir()
        assert catalog.classify_path(abs_path) == "user_gen"
        assert catalog.is_managed_code_path(abs_path) is True
        assert catalog.is_user_managed_code_path(abs_path) is True
        assert catalog.rel_code_path_for(abs_path) == ("user", rel_path)
        assert catalog.resolve_rel_code_path(rel_path, root_id="user") == abs_path

    @pytest.mark.parametrize("bad_id", ["", ".", "..", ".hidden", "_priv", "a/b", "a\\b", "a\x00b"])
    def test_allocate_generation_dir_rejects_illegal_plugin_ids(self, tmp_path: Path, bad_id: str):
        catalog = PluginCodeCatalog(
            user_exec_root=tmp_path / "exec",
            builtin_root=tmp_path / "builtin",
            host_state_store=_make_store(tmp_path),
            project_records_provider=list,
        )
        with pytest.raises(ValueError):
            catalog.allocate_generation_dir(bad_id)

    def test_classify_path_distinguishes_all_five_kinds_and_rejects_escapes(self, tmp_path: Path):
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        project_dir = tmp_path / "projects" / "dev_plugin"
        outside_dir = tmp_path / "elsewhere" / "foo"
        project_dir.mkdir(parents=True)
        outside_dir.mkdir(parents=True)

        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=_make_store(tmp_path),
            project_records_provider=lambda: [
                SimpleNamespace(project_id="proj-1", source_dir=project_dir)
            ],
        )

        _rel, gen_dir = catalog.allocate_generation_dir("alpha")
        flat_dir = exec_root / "legacy_beta"
        flat_dir.mkdir(parents=True)
        builtin_dir = builtin_root / "core_gamma"
        builtin_dir.mkdir(parents=True)
        vendor_dir = exec_root / ".v" / "cp312-abcdef012345"
        vendor_dir.mkdir(parents=True)

        assert catalog.classify_path(gen_dir) == "user_gen"
        assert catalog.classify_path(flat_dir) == "user_legacy_flat"
        assert catalog.classify_path(builtin_dir) == "builtin"
        assert catalog.classify_path(project_dir) == "project"
        assert catalog.classify_path(outside_dir) == "outside"
        # Internal roots and deeper subdirs must NOT classify as managed code paths.
        assert catalog.classify_path(exec_root) == "outside"
        assert catalog.classify_path(exec_root / ".g") == "outside"
        assert catalog.classify_path(gen_dir.parent) == "outside"
        assert catalog.classify_path(gen_dir / "nested") == "outside"
        assert catalog.classify_path(vendor_dir) == "outside"
        assert catalog.classify_path(exec_root / ".hidden") == "outside"
        assert catalog.classify_path(exec_root / "_staging") == "outside"

        assert catalog.is_managed_code_path(gen_dir) is True
        assert catalog.is_managed_code_path(flat_dir) is True
        assert catalog.is_managed_code_path(builtin_dir) is True
        assert catalog.is_managed_code_path(project_dir) is False
        assert catalog.is_managed_code_path(outside_dir) is False

    def test_symlink_is_rejected_as_outside(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=_make_store(tmp_path),
            project_records_provider=list,
        )
        _rel, gen_dir = catalog.allocate_generation_dir("sym_plugin")

        # Simulate a symlink/reparse point via monkeypatch (portable on Windows without admin).
        import plugin.server.application.plugins.code_catalog as cc_mod

        real_check = cc_mod.is_symlink_or_reparse_point
        monkeypatch.setattr(
            cc_mod,
            "is_symlink_or_reparse_point",
            lambda p: True if Path(p).resolve(strict=False) == gen_dir else real_check(p),
        )
        assert catalog.classify_path(gen_dir) == "outside"
        assert catalog.is_managed_code_path(gen_dir) is False

    def test_onedrive_cloud_reparse_point_is_not_misclassified_as_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import stat
        import plugin.utils.long_path as long_path_mod

        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=_make_store(tmp_path),
            project_records_provider=list,
        )
        _rel, gen_dir = catalog.allocate_generation_dir("cloud_plugin")
        _write_manifest(gen_dir, "cloud_plugin")

        reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        monkeypatch.setattr(long_path_mod, "_FILE_ATTRIBUTE_REPARSE_POINT", reparse_attr)
        monkeypatch.setattr(long_path_mod.os.path, "islink", lambda _p: False)
        if hasattr(long_path_mod.os.path, "isjunction"):
            monkeypatch.setattr(long_path_mod.os.path, "isjunction", lambda _p: False)

        # Simulate OneDrive cloud placeholder tag (IO_REPARSE_TAG_CLOUD = 0x9000001A)
        cloud_stat = SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_attr,
            st_reparse_tag=0x9000001A,
        )
        real_lstat = long_path_mod.os.lstat
        monkeypatch.setattr(
            long_path_mod.os,
            "lstat",
            lambda p: cloud_stat if Path(str(p).removeprefix("\\\\?\\")) == gen_dir else real_lstat(p),
        )
        monkeypatch.setattr(
            Path,
            "lstat",
            lambda self: cloud_stat if self == gen_dir else real_lstat(self),
        )
        assert catalog.classify_path(gen_dir) == "user_gen"

        # Real mount point junction (IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003) is still rejected
        junction_stat = SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_attr,
            st_reparse_tag=0xA0000003,
        )
        monkeypatch.setattr(
            long_path_mod.os,
            "lstat",
            lambda p: junction_stat if Path(str(p).removeprefix("\\\\?\\")) == gen_dir else real_lstat(p),
        )
        monkeypatch.setattr(
            Path,
            "lstat",
            lambda self: junction_stat if self == gen_dir else real_lstat(self),
        )
        assert catalog.classify_path(gen_dir) == "outside"


class TestDiscoveryAndManualDropins:
    def test_scan_unmanaged_manual_dropins_filters_hidden_underscore_pending_gc_and_tracked(
        self, tmp_path: Path
    ):
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        store = _make_store(tmp_path)
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=list,
        )

        # Valid unmanaged drop-in
        dropin = exec_root / "manual_drop"
        _write_manifest(dropin, "manual_drop")

        # Already tracked legacy flat install -> must NOT appear as unmanaged drop-in
        tracked_flat = exec_root / "tracked_flat"
        _write_manifest(tracked_flat, "tracked_flat")
        _record_user_install(store, "tracked_flat", "tracked_flat", channel="imported")

        # Queued in pending_gc -> must be skipped
        pending_dir = exec_root / "deleting_soon"
        _write_manifest(pending_dir, "deleting_soon")
        store.mutate(
            lambda d: d["pending_gc"].append(
                {
                    "kind": "code_gen",
                    "rel_path": "deleting_soon",
                    "enqueued_at": "2026-01-01T00:00:00.000000Z",
                }
            )
        )

        # Compact generation dir under .g -> .g is dot-prefixed so skipped
        rel_gen, gen_dir = catalog.allocate_generation_dir("gen_plugin")
        _write_manifest(gen_dir, "gen_plugin")
        _record_user_install(store, "gen_plugin", rel_gen, channel="market")

        # Hidden, underscore, vendor, and manifestless dirs -> skipped
        _write_manifest(exec_root / ".dot_plugin", "dot_plugin")
        _write_manifest(exec_root / "_staging_plugin", "staging_plugin")
        (exec_root / ".v" / "cp312-111122223333").mkdir(parents=True)
        (exec_root / "no_manifest_dir").mkdir(parents=True)

        dropins = catalog.scan_unmanaged_manual_dropins()
        assert dropins == [dropin.resolve(strict=False)]

    def test_effective_priority_user_gen_over_builtin_and_project(self, tmp_path: Path):
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        project_dir = tmp_path / "projects" / "demo"
        store = _make_store(tmp_path)
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=lambda: [
                SimpleNamespace(project_id="p1", source_dir=project_dir)
            ],
        )

        # Same plugin_id exists as builtin, project, and active user .g generation
        _write_manifest(builtin_root / "demo", "demo", version="1.0.0")
        _write_manifest(project_dir, "demo", version="0.1.0")
        rel_gen, gen_dir = catalog.allocate_generation_dir("demo")
        _write_manifest(gen_dir, "demo", version="2.0.0")
        _record_user_install(store, "demo", rel_gen, channel="market")

        # Builtin-only plugin
        _write_manifest(builtin_root / "only_builtin", "only_builtin")

        candidates = catalog.resolve_all_candidates("demo")
        assert [c.kind for c in candidates] == ["user_gen", "builtin", "project"]
        assert candidates[0].is_active is True
        assert all(not c.is_active for c in candidates[1:])
        assert catalog.resolve_active_dir("demo") == gen_dir

        effective = {c.plugin_id: c for c in catalog.list_effective_plugins()}
        assert set(effective.keys()) == {"demo", "only_builtin"}
        assert effective["demo"].kind == "user_gen"
        assert effective["only_builtin"].kind == "builtin"


class TestExternalVendorMountAndAudit:
    def test_external_vendor_sys_path_and_system_audit_read_only_exemption(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        exec_root = tmp_path / "exec"
        state_root = tmp_path / "state" / "plugins"
        state_root.mkdir(parents=True)
        host_state_path = tmp_path / "plugin_host_state.json"

        monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_root))
        monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(host_state_path))
        from plugin.server.infrastructure.host_state_store import (
            get_host_state_store,
            reset_host_state_store_for_testing,
        )

        reset_host_state_store_for_testing()
        try:
            store = get_host_state_store()
            catalog = PluginCodeCatalog(user_exec_root=exec_root, host_state_store=store)
            rel_gen, gen_dir = catalog.allocate_generation_dir("vendor_demo")
            manifest = _write_manifest(gen_dir, "vendor_demo")

            lock_bytes = b'version = 1\n'
            (gen_dir / "uv.lock").write_bytes(lock_bytes)
            (gen_dir / "pyproject.toml").write_text(
                '[project]\nname = "vendor-demo"\nversion = "1.0.0"\ndependencies = []\n',
                encoding="utf-8",
            )
            digest = hashlib.sha256(lock_bytes).hexdigest()
            vendor_key = make_vendor_key(digest)
            assert vendor_key.startswith(f"cp{sys.version_info.major}{sys.version_info.minor}-")
            assert len(vendor_key.split("-", 1)[1]) == 12

            vendor_dir = exec_root / ".v" / vendor_key
            vendor_dir.mkdir(parents=True)
            write_lock_marker(vendor_dir, digest, python=runtime_python_tag())
            sample_wheel_data = vendor_dir / "pkg_data.txt"
            sample_wheel_data.write_text("hello", encoding="utf-8")

            # Also create a pre-packaged bundled fallback dir to verify both mount with .v first
            bundled_dir = gen_dir / "vendor"
            bundled_dir.mkdir()

            _record_user_install(store, "vendor_demo", rel_gen, channel="market")
            _bind_vendor_in_host_state(
                plugin_id="vendor_demo",
                plugin_dir=gen_dir,
                vendor_key=vendor_key,
                lock_digest=digest,
                store=store,
                catalog=catalog,
            )

            # Verify HostStateStore binding & reusable vendor lookup
            assert store.get_install_record("vendor_demo")["vendor_key"] == vendor_key
            assert store.get_vendor_ref(vendor_key)["rel_vendor_path"] == f".v/{vendor_key}"
            assert resolve_reusable_vendor_key(gen_dir, store=store, user_exec_root=exec_root) == vendor_key
            assert (
                dependencies_pending(
                    gen_dir,
                    plugin_id="vendor_demo",
                    store=store,
                    user_exec_root=exec_root,
                )
                is False
            )

            # Verify host.py child vendor resolution & sys.path mounting
            resolved_ext = resolve_child_plugin_external_vendor_dir(manifest)
            assert resolved_ext == vendor_dir.resolve(strict=False)

            saved_sys_path = list(sys.path)
            try:
                _prepare_child_plugin_vendor_path(manifest, MagicMock())
                assert sys.path[0] == str(vendor_dir.resolve(strict=False))
                assert str(bundled_dir) in sys.path
            finally:
                sys.path[:] = saved_sys_path

            # Verify SystemAuditor exempts .v/<vendor_key>/ for READS, NOT WRITES
            auditor = SystemAuditor(plugin_dir=gen_dir, read_exempt_dirs=[resolved_ext])
            norm_data = os.path.normcase(os.path.realpath(str(sample_wheel_data)))
            assert auditor._exempt(norm_data, read=True) is True
            assert auditor._exempt(norm_data, read=False) is False
        finally:
            reset_host_state_store_for_testing()


class TestCodeCatalogSecurityAndAuxEntries:
    def test_normalize_rel_key_normalizes_nfc_slashes_and_windows_case(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import unicodedata
        from plugin.server.application.plugins import code_catalog as cc_mod

        nfd = unicodedata.normalize("NFD", "café\\Plugin_A/")
        nfc = unicodedata.normalize("NFC", "café/Plugin_A")
        assert cc_mod.normalize_rel_key(nfd) == (
            nfc.casefold() if os.name == "nt" else nfc
        )
        monkeypatch.setattr(cc_mod.os, "name", "posix")
        assert cc_mod.normalize_rel_key(nfd) == nfc

    def test_relative_parts_rejects_intermediate_symlink_even_inside_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import plugin.server.application.plugins.code_catalog as cc_mod

        exec_root = tmp_path / "exec"
        real_gen = exec_root / ".g" / "11223344" / "DemoPlugin"
        real_gen.mkdir(parents=True)
        sym_gen_parent = exec_root / ".g" / "deadbeef"
        sym_target_dir = sym_gen_parent / "DemoPlugin"
        sym_target_dir.mkdir(parents=True)

        real_check = cc_mod.is_symlink_or_reparse_point

        def fake_is_link(p: Path) -> bool:
            if Path(p) == sym_gen_parent:
                return True
            return real_check(p)

        monkeypatch.setattr(cc_mod, "is_symlink_or_reparse_point", fake_is_link)
        # Even if resolve() maps sym_target_dir cleanly under exec_root, intermediate symlink fails!
        assert cc_mod._relative_parts_strictly_under(sym_target_dir, exec_root) is None
        # Real path preserves exact component casing (not lowercased on Windows).
        parts = cc_mod._relative_parts_strictly_under(real_gen, exec_root)
        assert parts == (".g", "11223344", "DemoPlugin")
        if os.name == "nt":
            mixed_root = Path(str(exec_root).lower())
            assert cc_mod._relative_parts_strictly_under(real_gen, mixed_root) == (
                ".g",
                "11223344",
                "DemoPlugin",
            )

    def test_active_user_install_records_and_public_api_include_aux_entries(
        self, tmp_path: Path
    ) -> None:
        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        store = _make_store(tmp_path)
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=list,
        )

        rel_primary, primary_dir = catalog.allocate_generation_dir("demo")
        _write_manifest(primary_dir, "demo", version="1.0.0")
        alias_dir = exec_root / "demo_1"
        _write_manifest(alias_dir, "demo", version="1.1.0")
        _write_manifest(builtin_root / "core_only", "core_only")

        _record_user_install(store, "demo", rel_primary, channel="market")
        store.mutate(
            lambda d: d.setdefault("installs", {}).update(
                {
                    make_install_key("user", "demo_1"): {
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
                    },
                    make_install_key("user", "demo_removed"): {
                        "root_id": "user",
                        "rel_code_path": "demo_removed",
                        "channel": "market",
                        "reason": "user_requested",
                        "source_detail": None,
                        "vendor_key": None,
                        "installed_at": "2026-01-01T00:00:00.000000Z",
                        "updated_at": "2026-01-01T00:00:00.000000Z",
                        "last_seen_at": "2026-01-01T00:00:00.000000Z",
                        "plugin_id": "demo",
                        "removed": True,
                    },
                }
            )
        )

        # Also verify defensive filtering on snapshots with invalid rel_code_path
        assert (
            catalog.active_user_install_records(
                {
                    "plugins": {},
                    "installs": {
                        "user:": {"root_id": "user", "rel_code_path": "", "removed": False},
                        "user:bad": {"root_id": "user", "rel_code_path": None, "removed": False},
                    },
                }
            )
            == []
        )

        assert catalog.healthy_snapshot() is not None
        assert catalog.pending_gc_rel_keys() == set()
        records = catalog.active_user_install_records()
        assert [r[1]["rel_code_path"] for r in records] == [rel_primary, "demo_1"]
        # demo_1 is tracked via installs, so it is NOT scanned as an unmanaged manual drop-in!
        assert catalog.scan_unmanaged_manual_dropins() == []
        user_candidates = catalog.list_user_candidates()
        assert [c.rel_code_path for c in user_candidates] == [rel_primary, "demo_1"]
        assert all(c.root_id == "user" for c in user_candidates)
        all_candidates = catalog.list_all_candidates()
        assert [c.plugin_id for c in all_candidates] == ["demo", "demo", "core_only"]

    def test_collect_candidates_reuses_single_snapshot_for_dropins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import MappingProxyType

        exec_root = tmp_path / "exec"
        builtin_root = tmp_path / "builtin"
        dropin_dir = exec_root / "drop_demo"
        _write_manifest(dropin_dir, "drop_demo")
        store = _make_store(tmp_path)
        catalog = PluginCodeCatalog(
            user_exec_root=exec_root,
            builtin_root=builtin_root,
            host_state_store=store,
            project_records_provider=list,
        )

        # Direct Mapping snapshot reuse does not call healthy_snapshot().
        monkeypatch.setattr(
            catalog,
            "healthy_snapshot",
            lambda: (_ for _ in ()).throw(AssertionError("unexpected snapshot fetch")),
        )
        direct_snap = MappingProxyType({"installs": {}, "pending_gc": []})
        assert catalog.scan_unmanaged_manual_dropins(snap=direct_snap) == [
            dropin_dir.resolve(strict=False)
        ]

        # _collect_candidates must fetch healthy_snapshot() once and reuse it for drop-ins.
        snap_pending = MappingProxyType(
            {
                "installs": {},
                "pending_gc": [
                    {
                        "kind": "code",
                        "rel_path": "drop_demo",
                        "enqueued_at": "2026-01-01T00:00:00Z",
                    }
                ],
            }
        )
        snap_clear = MappingProxyType({"installs": {}, "pending_gc": []})
        sequence = [snap_pending, snap_clear]
        calls = {"count": 0}

        def _advancing_snapshot():
            idx = calls["count"]
            calls["count"] += 1
            return sequence[min(idx, len(sequence) - 1)]

        monkeypatch.setattr(catalog, "healthy_snapshot", _advancing_snapshot)
        assert catalog.list_user_candidates() == []
        assert calls["count"] == 1

        # Reverse order: snapshot 1 clear -> snapshot 2 marks pending_gc; drop-in still classifies against snapshot 1.
        sequence[:] = [snap_clear, snap_pending]
        calls["count"] = 0
        candidates = catalog.list_all_candidates(include_projects=False)
        assert calls["count"] == 1
        assert [c.plugin_id for c in candidates] == ["drop_demo"]
        assert candidates[0].channel == "manual"
