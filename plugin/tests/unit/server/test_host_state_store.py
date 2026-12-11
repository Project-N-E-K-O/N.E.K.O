from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import autostart_approvals
from plugin.server.infrastructure import host_state_store as hss
from plugin.server.infrastructure.host_state_store import (
    DEFAULT_EXEC_ROOT_SCOPE,
    ENV_HOST_STATE_PATH,
    ENV_INSTALL_LOCK_PATH,
    ENV_PLUGIN_CONFIG_ROOT,
    HOST_STATE_CORRUPT,
    HOST_STATE_FILENAME,
    HOST_STATE_READ_FAILED,
    HOST_STATE_SCHEMA_VERSION,
    HOST_STATE_UNSUPPORTED_VERSION,
    HOST_STATE_WRITE_FAILED,
    LEGAL_AUTOSTART_GATES,
    HostStateStore,
    compute_exec_root_scope,
    find_install_by_rel_path_in_doc,
    get_install_record_in_doc,
    iter_installs_in_doc,
    make_default_plugin_entry,
    make_empty_host_state,
    make_install_key,
    resolve_host_state_location,
    resolve_host_state_path,
    validate_relative_path,
)
from utils.cloudsave_runtime import MaintenanceModeError

pytestmark = pytest.mark.plugin_unit


# ---------------------------------------------------------------------------
# Path resolution & 16-hex scope hashing
# ---------------------------------------------------------------------------


def test_resolve_path_defaults_to_state_root_parent(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_INSTALL_LOCK_PATH, raising=False)
    monkeypatch.delenv(ENV_PLUGIN_CONFIG_ROOT, raising=False)

    state_root = tmp_path / "data" / "plugins"
    path, scope = resolve_host_state_location(state_root=state_root)

    assert path == (tmp_path / "data" / HOST_STATE_FILENAME).resolve()
    assert scope == DEFAULT_EXEC_ROOT_SCOPE
    assert resolve_host_state_path(state_root=state_root) == path


def test_resolve_path_env_override_takes_highest_priority(monkeypatch, tmp_path: Path):
    custom_state = tmp_path / "override" / "my_state.json"
    custom_lock = tmp_path / "lock_dir" / "plugins.lock.json"
    custom_exec = tmp_path / "exec_root"
    monkeypatch.setenv(ENV_HOST_STATE_PATH, str(custom_state))
    monkeypatch.setenv(ENV_INSTALL_LOCK_PATH, str(custom_lock))
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(custom_exec))

    path, scope = resolve_host_state_location(state_root=tmp_path / "data" / "plugins")

    assert path == custom_state.resolve()
    assert scope == compute_exec_root_scope(custom_exec)


def test_resolve_path_install_lock_sibling_compat(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_PLUGIN_CONFIG_ROOT, raising=False)

    standard_lock = tmp_path / "isolated" / "plugins.lock.json"
    monkeypatch.setenv(ENV_INSTALL_LOCK_PATH, str(standard_lock))
    assert resolve_host_state_path() == (tmp_path / "isolated" / HOST_STATE_FILENAME).resolve()

    custom_lock_a = tmp_path / "shared" / "custom_a.lock.json"
    custom_lock_b = tmp_path / "shared" / "custom_b.lock.json"
    monkeypatch.setenv(ENV_INSTALL_LOCK_PATH, str(custom_lock_a))
    path_a = resolve_host_state_path()
    monkeypatch.setenv(ENV_INSTALL_LOCK_PATH, str(custom_lock_b))
    path_b = resolve_host_state_path()

    assert path_a.parent == custom_lock_a.parent.resolve()
    assert path_b.parent == custom_lock_b.parent.resolve()
    assert path_a != path_b
    assert path_a.name.startswith("plugin_host_state.")


def test_resolve_path_scoped_when_plugin_config_root_differs_from_default(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_INSTALL_LOCK_PATH, raising=False)

    data_root = tmp_path / "data"
    state_root = data_root / "plugins"
    default_exec = data_root / ".neko-plugin-installations" / "plugins"
    custom_exec = tmp_path / "custom_exec_plugins"
    custom_exec.mkdir(parents=True)

    # Explicit PLUGIN_CONFIG_ROOT equal to default -> unscoped filename.
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(default_exec))
    path_default, scope_default = resolve_host_state_location(state_root=state_root)
    assert path_default == (data_root / HOST_STATE_FILENAME).resolve()
    assert scope_default == DEFAULT_EXEC_ROOT_SCOPE

    # Explicit PLUGIN_CONFIG_ROOT differing from default -> 16-hex scoped filename.
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(custom_exec))
    path_scoped, scope_scoped = resolve_host_state_location(state_root=state_root)
    expected_scope = compute_exec_root_scope(str(custom_exec))
    assert len(expected_scope) == 16
    assert scope_scoped == expected_scope
    assert path_scoped == (data_root / f"plugin_host_state.{expected_scope}.json").resolve()


# ---------------------------------------------------------------------------
# Relative path validation (zero absolute paths / zero .. escapes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "good_path",
    [
        "my_plugin",
        "plugins/my_plugin",
        "releases/my_plugin/v1.0.0",
        "vendor/sha256_cp311",
    ],
)
def test_validate_relative_path_accepts_safe_relative_paths(good_path: str):
    assert validate_relative_path(good_path) == good_path


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        " leading_space",
        "trailing_space ",
        "/etc/passwd",
        "/abs/plugin",
        "\\abs\\plugin",
        "\\\\server\\share\\plugin",
        "C:\\Users\\demo\\plugin",
        "C:/Users/demo/plugin",
        "c:relative_drive",
        "..",
        "../outside",
        "a/../b",
        "a\\..\\b",
        "a/..",
        ".",
        "./plugin",
        "a/./b",
        "a//b",
        "a/",
        "bad\x00path",
        123,
        None,
    ],
)
def test_validate_relative_path_rejects_absolute_and_escape_paths(bad_path):
    with pytest.raises(ValueError):
        validate_relative_path(bad_path)


def test_mutate_rejects_bad_paths_without_writing_or_locking(tmp_path: Path):
    store = HostStateStore(path=tmp_path / HOST_STATE_FILENAME)
    alpha_key = make_install_key("user", "alpha")

    def _seed(draft: dict) -> None:
        draft["installs"][alpha_key] = {
            "plugin_id": "alpha",
            "root_id": "user",
            "rel_code_path": "alpha",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {"plugin_market_id": "alpha", "version": "1.0.0"},
            "vendor_key": "vk1",
            "installed_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        draft["plugins"]["alpha"] = make_default_plugin_entry()

    store.mutate(_seed)
    assert store.state_rev == 1

    # Reject absolute rel_code_path
    with pytest.raises(ValueError):
        store.mutate(lambda d: d["installs"][alpha_key].__setitem__("rel_code_path", "/abs/alpha"))

    # Reject .. traversal in rel_vendor_path
    with pytest.raises(ValueError):
        store.mutate(
            lambda d: d["vendor_refs"].__setitem__(
                "vk2",
                {
                    "lock_sha256": "abc",
                    "python_tag": "cp311",
                    "rel_vendor_path": "../escape",
                    "created_at": "2026-01-01T00:00:00Z",
                },
            )
        )

    # Reject Windows drive path in pending_gc[].rel_path
    with pytest.raises(ValueError):
        store.mutate(
            lambda d: d["pending_gc"].append(
                {
                    "kind": "code",
                    "rel_path": "D:\\escape\\dir",
                    "enqueued_at": "2026-01-01T00:00:00Z",
                }
            )
        )

    # Reject legacy profile_dir inside install
    with pytest.raises(ValueError):
        store.mutate(
            lambda d: d["installs"][alpha_key].__setitem__("profile_dir", "/abs/profile")
        )

    assert not store.corrupt_locked
    assert store.state_rev == 1
    assert store.get_install_record("alpha")["rel_code_path"] == "alpha"


# ---------------------------------------------------------------------------
# Schema v1 round-trip, state_rev monotonicity & hot reads
# ---------------------------------------------------------------------------


def test_full_schema_v1_roundtrip_and_monotonic_state_rev(tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)
    demo_key = make_install_key("user", "releases/demo/1")

    def _populate(draft: dict) -> str:
        draft["permission_switch"] = {
            "checks_disabled": True,
            "updated_at": "2026-02-01T00:00:00+00:00",
        }
        draft["installs"][demo_key] = {
            "plugin_id": "demo",
            "root_id": "user",
            "rel_code_path": "releases/demo/1",
            "channel": "market",
            "reason": "user_requested",
            "source_detail": {"plugin_market_id": "demo", "version": "1.2.3"},
            "vendor_key": "sha_cp311",
            "installed_at": "2026-02-01T00:00:00Z",
            "updated_at": "2026-02-01T00:00:00Z",
        }
        entry = make_default_plugin_entry()
        entry["runtime"] = {
            "enabled": True,
            "auto_start": False,
            "autostart_gate": "approved",
        }
        entry["permissions"] = {
            "source": {"channel": "market", "fingerprint": "fp-1"},
            "permissions": {
                "memory.read": {
                    "state": "granted",
                    "condition": "in_use",
                    "scope": "all",
                    "decided_at": "2026-02-01T00:00:00+00:00",
                }
            },
            "legacy_denied": False,
            "legacy_denial_superseded": False,
            "grants_reset": None,
            "source_changed_at": None,
        }
        draft["plugins"]["demo"] = entry
        draft["vendor_refs"]["sha_cp311"] = {
            "lock_sha256": "deadbeef" * 8,
            "python_tag": "cp311",
            "rel_vendor_path": "vendors/sha_cp311",
            "created_at": "2026-02-01T00:00:00Z",
        }
        draft["pending_gc"].append(
            {
                "kind": "release",
                "rel_path": "releases/demo/0",
                "enqueued_at": "2026-02-01T00:00:00Z",
            }
        )
        draft["legacy_layout_migrated_ids"] = ["demo"]
        # Even if caller attempts to reset state_rev, mutate enforces monotonicity.
        draft["state_rev"] = 0
        return "ok"

    assert store.mutate(_populate) == "ok"
    assert store.state_rev == 1
    assert store.is_permission_checks_disabled() is True
    assert store.get_runtime_record("demo")["autostart_gate"] == "approved"

    # skip_if_unchanged leaves state_rev intact
    store.mutate(lambda _d: None, skip_if_unchanged=True)
    assert store.state_rev == 1

    # Fresh instance reads back exact state
    reloaded = HostStateStore(path=state_path)
    snap = reloaded.snapshot()
    assert snap["schema_version"] == HOST_STATE_SCHEMA_VERSION
    assert snap["state_rev"] == 1
    assert reloaded.is_permission_checks_disabled() is True
    assert reloaded.get_runtime_record("demo")["autostart_gate"] == "approved"
    assert reloaded.get_permissions_record("demo")["permissions"]["memory.read"]["state"] == "granted"
    assert reloaded.get_install_by_key(demo_key)["rel_code_path"] == "releases/demo/1"
    assert reloaded.find_install_by_rel_path("user", "releases\\demo\\1")[0] == demo_key
    assert reloaded.get_vendor_ref("sha_cp311")["rel_vendor_path"] == "vendors/sha_cp311"
    assert reloaded.list_pending_gc() == [
        {"kind": "release", "rel_path": "releases/demo/0", "enqueued_at": "2026-02-01T00:00:00Z"}
    ]
    assert reloaded.list_legacy_layout_migrated_ids() == ["demo"]


def test_hot_reads_perform_zero_disk_io_after_initial_load(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)
    store.mutate(lambda d: d["permission_switch"].__setitem__("checks_disabled", True))

    def _fail_io(*_args, **_kwargs):
        raise AssertionError("hot read must not touch disk")

    monkeypatch.setattr(hss, "_stat_signature", _fail_io)
    monkeypatch.setattr(hss, "read_json_tolerating_replace", _fail_io)
    monkeypatch.setattr(autostart_approvals, "_store", lambda: store)

    assert store.state_rev == 1
    assert store.is_permission_checks_disabled() is True
    assert autostart_approvals.is_autostart_approved("missing") is True
    assert autostart_approvals.get_autostart_pending_snapshot() == frozenset()
    assert store.get_permissions_record("missing")["permissions"] == {}
    assert store.get_runtime_record("missing")["autostart_gate"] == "none"
    assert store.get_legacy_import_metadata() == (None, None)
    assert store.loaded_cache_state() == (state_path.resolve(), 1, False)
    assert store.get_install_record("missing") is None
    assert store.iter_installs() == []
    assert store.snapshot()["state_rev"] == 1


def test_refresh_if_changed_uses_stat_signature_and_picks_up_external_writes(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)
    store.mutate(lambda d: d["permission_switch"].__setitem__("checks_disabled", False))

    read_calls = 0
    orig_read = hss.read_json_tolerating_replace

    def _counting_read(path, *args, **kwargs):
        nonlocal read_calls
        read_calls += 1
        return orig_read(path, *args, **kwargs)

    monkeypatch.setattr(hss, "read_json_tolerating_replace", _counting_read)

    # Unchanged file signature -> zero JSON reads
    assert store.refresh_if_changed() is False
    assert read_calls == 0

    # External process replaces file with state_rev=7
    external_doc = make_empty_host_state()
    external_doc["state_rev"] = 7
    external_doc["permission_switch"]["checks_disabled"] = True
    tmp_ext = tmp_path / "ext.tmp"
    tmp_ext.write_text(json.dumps(external_doc), encoding="utf-8")
    os.replace(tmp_ext, state_path)

    assert store.refresh_if_changed() is True
    assert read_calls == 1
    assert store.state_rev == 7
    assert store.is_permission_checks_disabled() is True

    # Subsequent mutate refreshes and bumps from 7 -> 8
    store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("p1"))
    assert store.state_rev == 8
    assert store.list_legacy_layout_migrated_ids() == ["p1"]


def test_v1_schema_helpers_and_strict_validation(tmp_path: Path):
    assert LEGAL_AUTOSTART_GATES == frozenset({"none", "pending", "approved"})
    assert make_install_key("user", ".g\\1234\\Demo\\") == "user:.g/1234/Demo"

    doc = make_empty_host_state()
    doc["install_source_meta"] = {
        "updated_at": "2026-01-01T00:00:00Z",
        "created_at": None,
    }
    doc["installs"]["builtin:demo_builtin"] = {
        "plugin_id": "demo",
        "root_id": "builtin",
        "rel_code_path": "demo_builtin",
        "channel": "builtin",
        "reason": "user_requested",
        "source_detail": None,
        "vendor_key": None,
        "installed_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "last_seen_at": "2026-01-01T00:00:00Z",
        "removed": False,
    }
    doc["installs"]["user:DemoUser"] = {
        "plugin_id": "demo",
        "root_id": "user",
        "rel_code_path": "DemoUser",
        "channel": "manual",
        "reason": "user_requested",
        "source_detail": None,
        "vendor_key": None,
        "installed_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
        "removed": False,
    }
    assert hss.validate_host_state_document(doc) is doc

    # Helper lookups prefer user over builtin and return detached copies
    assert len(iter_installs_in_doc(doc)) == 2
    assert len(iter_installs_in_doc(doc, root_id="builtin")) == 1
    assert get_install_record_in_doc(doc, "demo")["root_id"] == "user"
    assert get_install_record_in_doc(doc, "demo", root_id="builtin")["root_id"] == "builtin"
    found = find_install_by_rel_path_in_doc(doc, "user", "DemoUser")
    assert found is not None and found[0] == "user:DemoUser"
    if os.name == "nt":
        assert find_install_by_rel_path_in_doc(doc, "user", "demouser")[0] == "user:DemoUser"

    # Reject legacy install_source_aux_entries and plugins.<id>.install
    bad_aux = make_empty_host_state()
    bad_aux["install_source_aux_entries"] = []
    with pytest.raises(ValueError, match="install_source_aux_entries"):
        hss.validate_host_state_document(bad_aux)

    bad_plugin_install = make_empty_host_state()
    bad_plugin_install["plugins"]["p"] = {**make_default_plugin_entry(), "install": None}
    with pytest.raises(ValueError, match="install"):
        hss.validate_host_state_document(bad_plugin_install)

    # Reject mismatched install_key
    bad_key = make_empty_host_state()
    bad_key["installs"]["user:wrong"] = dict(doc["installs"]["user:DemoUser"])
    with pytest.raises(ValueError, match="does not match"):
        hss.validate_host_state_document(bad_key)

    # Reject legacy runtime/permission keys
    bad_rt = make_empty_host_state()
    bad_rt["plugins"]["p"] = make_default_plugin_entry()
    bad_rt["plugins"]["p"]["runtime"]["autostart_approved"] = True
    with pytest.raises(ValueError, match="autostart_approved"):
        hss.validate_host_state_document(bad_rt)

    bad_gate = make_empty_host_state()
    bad_gate["plugins"]["p"] = make_default_plugin_entry()
    bad_gate["plugins"]["p"]["runtime"]["autostart_gate"] = "bogus"
    with pytest.raises(ValueError, match="autostart_gate"):
        hss.validate_host_state_document(bad_gate)

    bad_perms = make_empty_host_state()
    bad_perms["plugins"]["p"] = make_default_plugin_entry()
    bad_perms["plugins"]["p"]["permissions"]["grants"] = {}
    with pytest.raises(ValueError, match="grants"):
        hss.validate_host_state_document(bad_perms)

    bad_meta = make_empty_host_state()
    bad_meta["install_source_meta"] = {"updated_at": 123}
    with pytest.raises(ValueError, match="install_source_meta.updated_at"):
        hss.validate_host_state_document(bad_meta)


def test_b15_mutate_does_not_bypass_deferred_legacy_import(monkeypatch, tmp_path: Path):
    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True)
    legacy_switch = config_dir / "plugin_permission_switch.json"
    legacy_switch.write_text(
        json.dumps({"schema_version": 1, "checks_disabled": True, "updated_at": None}),
        encoding="utf-8",
    )

    state_path = data_root / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)

    def _blocked(_cm, *, operation="write", target=""):
        raise MaintenanceModeError("maintenance_readonly", operation=operation, target=target)

    monkeypatch.setattr("utils.cloudsave_runtime.assert_cloudsave_writable", _blocked)
    with pytest.raises(MaintenanceModeError):
        store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("p1"))
    assert not state_path.exists()
    assert legacy_switch.exists()

    # Once maintenance mode clears, mutate imports legacy files BEFORE applying mutation.
    monkeypatch.undo()
    store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("p1"))
    assert state_path.exists()
    assert store.is_permission_checks_disabled() is True
    assert store.list_legacy_layout_migrated_ids() == ["p1"]


# ---------------------------------------------------------------------------
# Write fence (assert_cloudsave_writable) & rollback on write failure
# ---------------------------------------------------------------------------


def test_mutate_honors_cloudsave_write_fence_monkeypatch(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)

    def _blocked_fence(_cm, *, operation="write", target=""):
        raise MaintenanceModeError("maintenance_readonly", operation=operation, target=target)

    monkeypatch.setattr("utils.cloudsave_runtime.assert_cloudsave_writable", _blocked_fence)

    with pytest.raises(MaintenanceModeError):
        store.mutate(lambda d: d["permission_switch"].__setitem__("checks_disabled", True))

    assert not state_path.exists()
    assert store.state_rev == 0
    assert store.is_permission_checks_disabled() is False


def test_mutate_honors_custom_config_manager_and_minimal_stub(tmp_path: Path):
    calls: list[str] = []

    class CustomCM:
        def assert_json_config_writable(self, filename: str) -> None:
            calls.append(filename)

    store = HostStateStore(path=tmp_path / HOST_STATE_FILENAME, config_manager=CustomCM())
    store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("a"))
    assert calls == [HOST_STATE_FILENAME]

    class MinimalStubCM:
        pass

    store2 = HostStateStore(path=tmp_path / "s2.json", config_manager=MinimalStubCM())
    store2.mutate(lambda d: d["legacy_layout_migrated_ids"].append("b"))
    assert store2.state_rev == 1


def test_mutate_rolls_back_in_memory_state_on_write_error(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)
    store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("initial"))
    assert store.state_rev == 1

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(hss, "atomic_write_json", _boom)

    with pytest.raises(ServerDomainError) as exc_info:
        store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("lost"))

    assert exc_info.value.code == HOST_STATE_WRITE_FAILED
    assert exc_info.value.status_code == 503
    assert store.state_rev == 1
    assert store.list_legacy_layout_migrated_ids() == ["initial"]
    on_disk = json.loads(state_path.read_text(encoding="utf-8"))
    assert on_disk["state_rev"] == 1
    assert on_disk["legacy_layout_migrated_ids"] == ["initial"]


# ---------------------------------------------------------------------------
# Uniform fail-closed corrupt_locked
# ---------------------------------------------------------------------------


def _assert_fail_closed_locked(
    store: HostStateStore,
    state_path: Path,
    expected_code: str,
    original_bytes: bytes,
) -> None:
    assert store.corrupt_locked is True
    assert store.corrupt_error is not None
    assert store.corrupt_error.code == expected_code
    assert store.corrupt_error.details["file"] == HOST_STATE_FILENAME
    assert store.corrupt_error.details["corrupt_locked"] is True

    # Forced fail-closed booleans & records
    assert store.is_permission_checks_disabled() is False
    assert store.get_permission_switch() == {"checks_disabled": False, "updated_at": None}
    assert store.get_runtime_record("any_plugin")["autostart_gate"] == "none"

    with pytest.raises(ServerDomainError) as rt_exc:
        store.get_runtime_record("any_plugin", fail_closed=False)
    assert rt_exc.value.code == expected_code

    with pytest.raises(ServerDomainError) as meta_exc:
        store.get_legacy_import_metadata()
    assert meta_exc.value.code == expected_code

    # Structured error on permission lookup
    with pytest.raises(ServerDomainError) as perm_exc:
        store.get_permissions_record("any_plugin")
    assert perm_exc.value.code == expected_code
    assert perm_exc.value.details["file"] == HOST_STATE_FILENAME

    # Mutate refuses overwrite and leaves damaged bytes untouched
    with pytest.raises(ServerDomainError) as mut_exc:
        store.mutate(lambda d: d["permission_switch"].__setitem__("checks_disabled", True))
    assert mut_exc.value.code == expected_code
    assert state_path.read_bytes() == original_bytes


def test_corrupt_json_enters_uniform_fail_closed_locked(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    raw = b"{not valid json"
    state_path.write_bytes(raw)

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()
    _assert_fail_closed_locked(store, state_path, HOST_STATE_CORRUPT, raw)
    monkeypatch.setattr(autostart_approvals, "_store", lambda: store)
    assert autostart_approvals.is_autostart_approved("any_plugin") is False
    assert autostart_approvals.get_autostart_pending_snapshot() == frozenset()


def test_newer_schema_version_enters_corrupt_locked(tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    doc = make_empty_host_state()
    doc["schema_version"] = 2
    doc["permission_switch"]["checks_disabled"] = True
    raw = json.dumps(doc).encode("utf-8")
    state_path.write_bytes(raw)

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()
    _assert_fail_closed_locked(store, state_path, HOST_STATE_UNSUPPORTED_VERSION, raw)
    assert store.corrupt_error.details["schema_version"] == 2
    assert store.corrupt_error.details["supported_schema_version"] == HOST_STATE_SCHEMA_VERSION


def test_tampered_absolute_path_on_disk_enters_corrupt_locked(tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    doc = make_empty_host_state()
    doc["installs"]["user:/etc/evil"] = {
        "plugin_id": "evil",
        "root_id": "user",
        "rel_code_path": "/etc/evil",
        "channel": "manual",
        "reason": "user_requested",
        "source_detail": None,
        "vendor_key": None,
        "installed_at": None,
        "updated_at": None,
    }
    entry = make_default_plugin_entry()
    entry["runtime"]["autostart_gate"] = "approved"
    doc["plugins"]["evil"] = entry
    raw = json.dumps(doc).encode("utf-8")
    state_path.write_bytes(raw)

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()
    _assert_fail_closed_locked(store, state_path, HOST_STATE_CORRUPT, raw)


def test_unreadable_file_enters_corrupt_locked_read_failed(monkeypatch, tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    raw = json.dumps(make_empty_host_state()).encode("utf-8")
    state_path.write_bytes(raw)

    def _fail_read(_path, *_args, **_kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(hss, "read_json_tolerating_replace", _fail_read)

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()
    _assert_fail_closed_locked(store, state_path, HOST_STATE_READ_FAILED, raw)
    assert store.corrupt_error.status_code == 503
    assert store.corrupt_error.details["retryable"] is True


def test_corrupt_locked_recovers_when_repaired_file_replaces_disk(tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    state_path.write_text("{broken", encoding="utf-8")

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()
    assert store.corrupt_locked is True

    repaired = make_empty_host_state()
    repaired["state_rev"] = 3
    repaired["permission_switch"]["checks_disabled"] = True
    tmp_good = tmp_path / "good.tmp"
    tmp_good.write_text(json.dumps(repaired), encoding="utf-8")
    os.replace(tmp_good, state_path)

    assert store.refresh_if_changed() is True
    assert store.corrupt_locked is False
    assert store.state_rev == 3
    assert store.is_permission_checks_disabled() is True


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_concurrent_mutations_serialize_without_lost_updates(tmp_path: Path):
    store = HostStateStore(path=tmp_path / HOST_STATE_FILENAME)
    errors: list[BaseException] = []

    def _worker(worker_id: int) -> None:
        try:
            for step in range(5):
                tag = f"w{worker_id}-{step}"
                store.mutate(lambda d, t=tag: d["legacy_layout_migrated_ids"].append(t))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert store.state_rev == 20
    assert len(store.list_legacy_layout_migrated_ids()) == 20
    on_disk = json.loads(store.path.read_text(encoding="utf-8"))
    assert on_disk["state_rev"] == 20
    assert len(on_disk["legacy_layout_migrated_ids"]) == 20


def test_normalize_rel_key_and_path_override_default_scope(monkeypatch, tmp_path: Path):
    normalized = HostStateStore.normalize_rel_key("\\releases\\MyPlugin\\")
    if os.name == "nt":
        assert normalized == "releases/myplugin"
    else:
        assert normalized == "releases/MyPlugin"

    data_root = tmp_path / "data"
    default_exec = data_root / ".neko-plugin-installations" / "plugins"
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(default_exec))

    store = HostStateStore(path=data_root / HOST_STATE_FILENAME)
    assert store.exec_root_scope == DEFAULT_EXEC_ROOT_SCOPE
    assert hasattr(store, "_import_lock")


def test_concurrent_mutate_and_ensure_imported_do_not_deadlock(tmp_path: Path):
    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "plugin_permission_switch.json").write_text(
        json.dumps({"schema_version": 1, "checks_disabled": True, "updated_at": None}),
        encoding="utf-8",
    )
    store = HostStateStore(path=data_root / HOST_STATE_FILENAME)
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _run_import() -> None:
        try:
            barrier.wait(timeout=5)
            store.ensure_imported_or_load(data_root=data_root, config_dir=config_dir)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _run_mutate() -> None:
        try:
            barrier.wait(timeout=5)
            store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("concurrent_p"))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_run_import, daemon=True)
    t2 = threading.Thread(target=_run_mutate, daemon=True)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors
    assert store.is_permission_checks_disabled() is True
    assert store.list_legacy_layout_migrated_ids() == ["concurrent_p"]


def test_refresh_if_changed_retries_retryable_read_error_but_caches_corrupt_sig(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / HOST_STATE_FILENAME
    seed = make_empty_host_state()
    seed["state_rev"] = 2
    state_path.write_text(
        __import__("json").dumps(seed, indent=2),
        encoding="utf-8",
    )

    store = HostStateStore(path=state_path)
    real_read = hss.read_json_tolerating_replace
    attempts = {"count": 0}

    def _transient_permission_error(path: Path):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PermissionError("file temporarily locked")
        return real_read(path)

    monkeypatch.setattr(hss, "read_json_tolerating_replace", _transient_permission_error)
    assert store.refresh_if_changed() is True
    assert store.corrupt_locked is True
    assert store.corrupt_error is not None
    assert store.corrupt_error.details["retryable"] is True
    assert store._file_sig is None

    # Next refresh_if_changed() retries despite identical stat signature and recovers.
    assert store.refresh_if_changed() is True
    assert store.corrupt_locked is False
    assert store.state_rev == 2
    assert attempts["count"] == 2

    # Non-retryable corrupt JSON caches file_sig so unchanged file is not re-parsed.
    state_path.write_text("{not valid json", encoding="utf-8")
    parse_calls = {"count": 0}

    def _counting_corrupt_read(path: Path):
        parse_calls["count"] += 1
        return real_read(path)

    monkeypatch.setattr(hss, "read_json_tolerating_replace", _counting_corrupt_read)
    assert store.refresh_if_changed() is True
    assert store.corrupt_locked is True
    assert store.corrupt_error is not None
    assert store.corrupt_error.details["retryable"] is False
    assert store._file_sig is not None
    assert parse_calls["count"] == 1

    assert store.refresh_if_changed() is False
    assert parse_calls["count"] == 1


def test_snapshot_epoch_increments_across_load_import_reset_and_mutate(tmp_path: Path):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)
    epochs = [store.snapshot_epoch]

    assert store.refresh_if_changed() is True
    epochs.append(store.snapshot_epoch)

    store.mutate(lambda d: d["legacy_layout_migrated_ids"].append("a"))
    epochs.append(store.snapshot_epoch)

    store.reset_cache()
    epochs.append(store.snapshot_epoch)

    assert store.refresh_if_changed() is True
    epochs.append(store.snapshot_epoch)

    import_store = HostStateStore(path=tmp_path / "import_state.json")
    e0 = import_store.snapshot_epoch
    assert import_store.commit_imported_document(make_empty_host_state()) is True
    assert import_store.snapshot_epoch > e0

    assert epochs == sorted(epochs)
    assert len(set(epochs)) == len(epochs)


def test_reclaim_pending_flag_and_legacy_import_ledger_and_archive_guards(
    monkeypatch, tmp_path: Path
):
    from plugin.server.infrastructure import legacy_host_state_import as imp

    # 1. Pending flag set/consume lifecycle
    store = HostStateStore(path=tmp_path / "clean" / HOST_STATE_FILENAME)
    assert store.consume_untracked_generation_reclaim_pending() is False
    res_empty = imp.ensure_imported_or_load(
        store,
        data_root=tmp_path / "clean",
        config_dir=tmp_path / "clean" / "config",
    )
    assert res_empty.status == "no_legacy_files"
    assert store.consume_untracked_generation_reclaim_pending() is True
    assert store.consume_untracked_generation_reclaim_pending() is False

    # 2. Ledger path filtering by resolved_user_exec_root (including uninstalled target dir)
    data_root = tmp_path / "scoped"
    exec_a = tmp_path / "exec_a"
    exec_b = tmp_path / "exec_b"
    exec_a.mkdir(parents=True)
    exec_b.mkdir(parents=True)
    ledger_path = data_root / imp.LEGACY_LAYOUT_LEDGER_FILENAME
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(
        __import__("json").dumps(
            {
                "version": 1,
                "entries": [
                    {"plugin_id": "only_a", "new_path": str(exec_a / "only_a")},
                    {"plugin_id": "in_b_uninstalled", "new_path": str(exec_b / "in_b_uninstalled")},
                    {"plugin_id": "in_b_gen", "new_path": str(exec_b / ".g" / "1234abcd" / "in_b_gen")},
                    {"plugin_id": "wrong_name", "new_path": str(exec_b / "other_dir")},
                    {"plugin_id": "escaped", "new_path": str(exec_b / ".." / "exec_a" / "escaped")},
                ],
            }
        ),
        encoding="utf-8",
    )
    store_b = HostStateStore(path=data_root / "plugin_host_state.b.json")
    res_b = imp.ensure_imported_or_load(
        store_b,
        data_root=data_root,
        config_dir=data_root / "config",
        user_exec_root=exec_b,
    )
    assert res_b.status == "imported"
    assert store_b.list_legacy_layout_migrated_ids() == ["in_b_gen", "in_b_uninstalled"]
    assert store_b.consume_untracked_generation_reclaim_pending() is True

    # Subsequent already_exists call does NOT re-arm pending reclaim flag
    res_again = imp.ensure_imported_or_load(
        store_b,
        data_root=data_root,
        config_dir=data_root / "config",
        user_exec_root=exec_b,
    )
    assert res_again.status == "already_exists"
    assert store_b.consume_untracked_generation_reclaim_pending() is False

    # 3. _archive_migrated_files handles OSError when creating archive_dir
    src_file = tmp_path / "legacy_to_archive.json"
    src_file.write_text("{}", encoding="utf-8")
    orig_mkdir = Path.mkdir

    def _fail_archive_mkdir(self: Path, *args, **kwargs):
        if imp.ARCHIVE_DIRNAME in self.parts:
            raise PermissionError("cannot create archive dir")
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _fail_archive_mkdir)
    archive_dir, archived = imp._archive_migrated_files(
        data_root=tmp_path,
        files=[src_file],
    )
    assert archive_dir is None
    assert archived == ()
    assert src_file.exists()


def test_find_install_by_rel_path_prefers_exact_key_over_newer_nfc_nfd_alias(tmp_path: Path):
    import unicodedata

    nfc_rel = unicodedata.normalize("NFC", ".g/11223344/café")
    nfd_rel = unicodedata.normalize("NFD", ".g/11223344/café")
    assert nfc_rel != nfd_rel

    doc = make_empty_host_state()
    nfc_key = make_install_key("user", nfc_rel)
    nfd_key = make_install_key("user", nfd_rel)
    doc["installs"][nfc_key] = {
        "plugin_id": "demo_nfc",
        "root_id": "user",
        "rel_code_path": nfc_rel,
        "channel": "imported",
        "reason": "user_requested",
        "source_detail": {"package_filename": "nfc.neko", "package_sha256": "aa" * 32},
        "vendor_key": None,
        "installed_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "removed": False,
    }
    doc["installs"][nfd_key] = {
        "plugin_id": "demo_nfd",
        "root_id": "user",
        "rel_code_path": nfd_rel,
        "channel": "market",
        "reason": "user_requested",
        "source_detail": {"plugin_market_id": "mkt-nfd", "version": "1.0.0"},
        "vendor_key": None,
        "installed_at": "2026-02-01T00:00:00Z",
        "updated_at": "2026-02-01T00:00:00Z",
        "removed": False,
    }
    assert hss.validate_host_state_document(doc) is doc

    found_nfc = find_install_by_rel_path_in_doc(doc, "user", nfc_rel)
    assert found_nfc is not None
    assert found_nfc[0] == nfc_key
    assert found_nfc[1]["plugin_id"] == "demo_nfc"

    found_nfd = find_install_by_rel_path_in_doc(doc, "user", nfd_rel)
    assert found_nfd is not None
    assert found_nfd[0] == nfd_key
    assert found_nfd[1]["plugin_id"] == "demo_nfd"

    # Respect include_removed rules when exact key is marked removed.
    doc["installs"][nfc_key]["removed"] = True
    fallback = find_install_by_rel_path_in_doc(doc, "user", nfc_rel, include_removed=False)
    assert fallback is not None
    assert fallback[0] == nfd_key
    assert fallback[1]["plugin_id"] == "demo_nfd"

    exact_removed = find_install_by_rel_path_in_doc(doc, "user", nfc_rel, include_removed=True)
    assert exact_removed is not None
    assert exact_removed[0] == nfc_key
    assert exact_removed[1]["plugin_id"] == "demo_nfc"

    # Also verify through HostStateStore hot lookup.
    doc["installs"][nfc_key]["removed"] = False
    store = HostStateStore(path=tmp_path / HOST_STATE_FILENAME)
    assert store.commit_imported_document(doc) is True
    store_found = store.find_install_by_rel_path("user", nfc_rel)
    assert store_found is not None
    assert store_found[0] == nfc_key
    assert store_found[1]["plugin_id"] == "demo_nfc"


def test_resolve_location_caches_and_invalidates_on_reset_env_and_policy_change(
    monkeypatch, tmp_path: Path
):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_INSTALL_LOCK_PATH, raising=False)
    monkeypatch.delenv(ENV_PLUGIN_CONFIG_ROOT, raising=False)
    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)

    anchor_root = tmp_path / "anchor"
    policy_path = anchor_root / "state" / "storage_policy.json"
    policy_path.parent.mkdir(parents=True)
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    policy_path.write_text(json.dumps({"selected_root": str(root_a)}), encoding="utf-8")
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(anchor_root))

    calls = {"count": 0}

    def _counting_resolve(*, state_root=None):
        calls["count"] += 1
        data = json.loads(policy_path.read_text(encoding="utf-8"))
        return Path(data["selected_root"]) / HOST_STATE_FILENAME, DEFAULT_EXEC_ROOT_SCOPE

    monkeypatch.setattr(hss, "resolve_host_state_location", _counting_resolve)

    store = HostStateStore()
    assert store.path == root_a / HOST_STATE_FILENAME
    assert store.exec_root_scope == DEFAULT_EXEC_ROOT_SCOPE
    assert store.path == root_a / HOST_STATE_FILENAME
    assert calls["count"] == 1

    # Updating storage_policy.json invalidates location cache without explicit reset.
    policy_path.write_text(
        json.dumps({"selected_root": str(root_b), "extra": "changed"}),
        encoding="utf-8",
    )
    assert store.path == root_b / HOST_STATE_FILENAME
    assert calls["count"] == 2

    # Explicit reset_cache clears cached location too.
    store.reset_cache()
    assert store.path == root_b / HOST_STATE_FILENAME
    assert calls["count"] == 3


def test_store_view_hot_reads_do_not_block_behind_mutate_fsync_and_return_detached_copies(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / HOST_STATE_FILENAME
    store = HostStateStore(path=state_path)

    def _seed(draft: dict) -> None:
        entry = make_default_plugin_entry()
        entry["runtime"]["autostart_gate"] = "pending"
        entry["permissions"]["permissions"]["fs.read"] = {"state": "granted"}
        draft["plugins"]["demo"] = entry
        draft["permission_switch"]["checks_disabled"] = False

    store.mutate(_seed)
    assert store._view.autostart_pending == frozenset({"demo"})

    # Mutating returned single-plugin records must not mutate the cached _StoreView.
    perm_rec = store.get_permissions_record("demo")
    perm_rec["permissions"]["fs.read"]["state"] = "denied"
    rt_rec = store.get_runtime_record("demo")
    rt_rec["autostart_gate"] = "approved"
    assert store.get_permissions_record("demo")["permissions"]["fs.read"]["state"] == "granted"
    assert store.get_runtime_record("demo")["autostart_gate"] == "pending"

    write_started = threading.Event()
    allow_write_finish = threading.Event()
    real_atomic_write = hss.atomic_write_json

    def _slow_atomic_write(path, data, **kwargs):
        write_started.set()
        assert allow_write_finish.wait(timeout=5)
        return real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(hss, "atomic_write_json", _slow_atomic_write)

    def _update(draft: dict) -> None:
        draft["permission_switch"]["checks_disabled"] = True
        draft["plugins"]["demo"]["runtime"]["autostart_gate"] = "approved"

    mut_thread = threading.Thread(target=lambda: store.mutate(_update), daemon=True)
    mut_thread.start()
    assert write_started.wait(timeout=5)

    # Hot reads must return immediately from the pre-commit _StoreView without blocking on self._lock.
    read_done = threading.Event()
    observed: dict[str, object] = {}

    def _reader() -> None:
        observed["checks_disabled"] = store.is_permission_checks_disabled()
        observed["rev"] = store.state_rev
        observed["perm"] = store.get_permissions_record("demo")
        observed["rt"] = store.get_runtime_record("demo")
        observed["cache"] = store.loaded_cache_state()
        observed["legacy"] = store.get_legacy_import_metadata()
        read_done.set()

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()
    assert read_done.wait(timeout=2), "hot read blocked behind mutate fsync"
    assert observed["checks_disabled"] is False
    assert observed["rev"] == 1
    assert observed["rt"]["autostart_gate"] == "pending"
    assert observed["cache"] == (state_path.resolve(), 1, False)
    assert observed["legacy"] == (None, None)

    allow_write_finish.set()
    mut_thread.join(timeout=5)
    assert not mut_thread.is_alive()

    assert store.is_permission_checks_disabled() is True
    assert store.state_rev == 2
    assert store.get_runtime_record("demo")["autostart_gate"] == "approved"
    assert store._view.autostart_pending == frozenset()


def test_get_legacy_import_metadata_returns_detached_copy_without_full_doc_deepcopy(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / HOST_STATE_FILENAME
    doc = make_empty_host_state()
    doc["imported_at"] = "2026-03-01T00:00:00Z"
    doc["legacy_import"] = {"status": "imported", "plugins": 2, "skipped": 0}
    state_path.write_text(json.dumps(doc), encoding="utf-8")

    store = HostStateStore(path=state_path)
    store.refresh_if_changed()

    deepcopy_targets: list[object] = []
    real_deepcopy = hss.copy.deepcopy

    def _spy_deepcopy(obj, *args, **kwargs):
        deepcopy_targets.append(obj)
        return real_deepcopy(obj, *args, **kwargs)

    monkeypatch.setattr(hss.copy, "deepcopy", _spy_deepcopy)

    imported_at, info = store.get_legacy_import_metadata()
    assert imported_at == "2026-03-01T00:00:00Z"
    assert info == {"status": "imported", "plugins": 2, "skipped": 0}
    # Must never deepcopy the full snapshot document.
    assert all(target is not store._view.snapshot for target in deepcopy_targets)

    # Returned dict is detached from cached view.
    assert info is not None
    info["plugins"] = 999
    _, info2 = store.get_legacy_import_metadata()
    assert info2 == {"status": "imported", "plugins": 2, "skipped": 0}


def test_runtime_policy_path_override_treats_explicit_default_exec_root_as_default_scope(
    monkeypatch, tmp_path: Path
):
    """Explicit default PLUGIN_CONFIG_ROOT under NEKO_PLUGIN_RUNTIME_POLICY_PATH matches omitted scope."""
    from utils.plugin_host_state import (
        DEFAULT_EXEC_ROOT_SCOPE,
        compute_exec_root_scope,
        resolve_env_host_state_override,
        resolve_host_state_location_for_root,
    )

    data_root = tmp_path / "data"
    state_root = data_root / "state"
    default_exec_root = data_root / ".neko-plugin-installations" / "plugins"
    custom_exec_root = tmp_path / "custom_plugins_root"
    policy_override = tmp_path / "override_runtime_policy.json"

    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(data_root))
    monkeypatch.setenv("NEKO_PLUGIN_RUNTIME_POLICY_PATH", str(policy_override))
    monkeypatch.delenv("NEKO_PLUGIN_HOST_STATE_PATH", raising=False)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)

    # 1. Omitted PLUGIN_CONFIG_ROOT -> default scope.
    monkeypatch.delenv("PLUGIN_CONFIG_ROOT", raising=False)
    loc_omitted = resolve_host_state_location_for_root(data_root, honor_env_overrides=True)
    path_omitted, scope_omitted = hss.resolve_host_state_location(state_root=state_root)
    assert loc_omitted.exec_root_scope == DEFAULT_EXEC_ROOT_SCOPE
    assert scope_omitted == DEFAULT_EXEC_ROOT_SCOPE
    assert path_omitted == policy_override.resolve()

    # 2. Explicit PLUGIN_CONFIG_ROOT pointing at the default exec root -> STILL default scope!
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(default_exec_root))
    loc_explicit_default = resolve_host_state_location_for_root(data_root, honor_env_overrides=True)
    path_explicit_default, scope_explicit_default = hss.resolve_host_state_location(
        state_root=state_root
    )
    direct_override = resolve_env_host_state_override()
    assert loc_explicit_default.exec_root_scope == DEFAULT_EXEC_ROOT_SCOPE
    assert scope_explicit_default == DEFAULT_EXEC_ROOT_SCOPE
    assert path_explicit_default == policy_override.resolve()
    assert direct_override is not None
    assert direct_override[1] == DEFAULT_EXEC_ROOT_SCOPE

    # 3. Genuine custom PLUGIN_CONFIG_ROOT -> retains hashed custom scope!
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(custom_exec_root))
    expected_custom_scope = compute_exec_root_scope(custom_exec_root)
    loc_custom = resolve_host_state_location_for_root(data_root, honor_env_overrides=True)
    _, scope_custom = hss.resolve_host_state_location(state_root=state_root)
    assert loc_custom.exec_root_scope == expected_custom_scope
    assert scope_custom == expected_custom_scope

    # 4. Broken SDK plugins dir (e.g. symlink loop raising RuntimeError from get_plugin_state_root)
    #    must not block explicit NEKO_PLUGIN_HOST_STATE_PATH + PLUGIN_CONFIG_ROOT resolution.
    import plugin.settings as plugin_settings_mod

    monkeypatch.setattr(
        plugin_settings_mod,
        "get_plugin_state_root",
        lambda: (_ for _ in ()).throw(RuntimeError("Symlink loop")),
    )
    explicit_state = tmp_path / "explicit_host_state.json"
    monkeypatch.setenv("NEKO_PLUGIN_HOST_STATE_PATH", str(explicit_state))
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(default_exec_root))
    p_sym, s_sym = hss.resolve_host_state_location()
    assert p_sym == explicit_state.resolve()
    assert s_sym == DEFAULT_EXEC_ROOT_SCOPE

    # 5. Dynamic storage_policy.json switch invalidates cached scope on HostStateStore even
    #    when NEKO_PLUGIN_HOST_STATE_PATH is fixed and NEKO_STORAGE_SELECTED_ROOT is unset.
    anchor_root = tmp_path / "anchor"
    root_a = tmp_path / "data_a"
    root_b = tmp_path / "data_b"
    policy_file = anchor_root / "state" / "storage_policy.json"
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text(json.dumps({"selected_root": str(root_a)}), encoding="utf-8")

    monkeypatch.delenv("NEKO_STORAGE_SELECTED_ROOT", raising=False)
    monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(anchor_root))
    exec_a = root_a / ".neko-plugin-installations" / "plugins"
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(exec_a))

    store_dyn = HostStateStore()
    assert store_dyn.path == explicit_state.resolve()
    assert store_dyn.exec_root_scope == DEFAULT_EXEC_ROOT_SCOPE

    # Switch storage_policy.json to root_b (with distinct file length/mtime) -> exec_a is now custom!
    policy_file.write_text(
        json.dumps({"selected_root": str(root_b), "switched": True}),
        encoding="utf-8",
    )
    assert store_dyn.exec_root_scope == compute_exec_root_scope(exec_a)

    # 6. Unresolvable explicit state_root (e.g. symlink loop raising RuntimeError) must not
    #    block explicit NEKO_PLUGIN_HOST_STATE_PATH + PLUGIN_CONFIG_ROOT resolution.
    resolve_hits = {"n": 0}
    orig_path_resolve = Path.resolve
    target_state_str = str(state_root)

    def _failing_state_root_resolve(self: Path, strict: bool = False) -> Path:
        if str(self) == target_state_str:
            resolve_hits["n"] += 1
            raise RuntimeError("Symlink loop in explicit state_root")
        return orig_path_resolve(self, strict=strict)

    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(data_root))
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(default_exec_root))
    with monkeypatch.context() as mp_res:
        mp_res.setattr(Path, "resolve", _failing_state_root_resolve)
        p_broken, s_broken = hss.resolve_host_state_location(state_root=state_root)
    assert resolve_hits["n"] >= 1
    assert p_broken == explicit_state.resolve()
    assert s_broken == DEFAULT_EXEC_ROOT_SCOPE
