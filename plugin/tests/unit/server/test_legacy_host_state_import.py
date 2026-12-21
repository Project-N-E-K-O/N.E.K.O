from __future__ import annotations

import json
from pathlib import Path

import pytest

from plugin.sdk.shared.permissions import LEGACY_PERMISSION_NAMES
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import legacy_host_state_import as importer
from plugin.server.infrastructure.host_state_store import (
    ENV_HOST_STATE_PATH,
    ENV_INSTALL_LOCK_PATH,
    ENV_PLUGIN_CONFIG_ROOT,
    HOST_STATE_CORRUPT,
    HOST_STATE_FILENAME,
    HOST_STATE_READ_FAILED,
    HOST_STATE_UNSUPPORTED_VERSION,
    HostStateStore,
    compute_exec_root_scope,
    make_empty_host_state,
)
from plugin.server.infrastructure.legacy_host_state_import import (
    ARCHIVE_DIRNAME,
    LEGACY_AUTOSTART_PENDING_FILENAME,
    LEGACY_CONSENTS_FILENAME,
    LEGACY_CONSENTS_MARKER_FILENAME,
    LEGACY_LAYOUT_LEDGER_FILENAME,
    LEGACY_LOCK_FILENAME,
    LEGACY_PERMISSION_SWITCH_FILENAME,
    LEGACY_PERMISSIONS_FILENAME,
    LEGACY_RUNTIME_OVERRIDES_FILENAME,
    ensure_imported_or_load,
)

pytestmark = pytest.mark.plugin_unit

MEMORY_READ = LEGACY_PERMISSION_NAMES["memory.read"]
MESSAGES_PUSH = LEGACY_PERMISSION_NAMES["messages.push"]


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    path.write_text(text, encoding="utf-8")
    return path


def _make_store(tmp_path: Path) -> tuple[Path, Path, HostStateStore]:
    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    store = HostStateStore(path=data_root / HOST_STATE_FILENAME)
    return data_root, config_dir, store


# ---------------------------------------------------------------------------
# Trigger guards
# ---------------------------------------------------------------------------


def test_import_skipped_when_host_state_already_exists(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)

    existing = make_empty_host_state()
    existing["state_rev"] = 4
    existing["permission_switch"]["checks_disabled"] = False
    _write_json(store.path, existing)

    # Legacy file says checks_disabled=True, but must be ignored because host state exists;
    # leftover legacy files from an interrupted archive step are best-effort archived.
    legacy_switch = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": "2026-01-01T00:00:00Z"},
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "already_exists"
    assert store.state_rev == 4
    assert store.is_permission_checks_disabled() is False
    assert not legacy_switch.exists()
    assert result.archive_dir is not None
    assert (result.archive_dir / "config" / LEGACY_PERMISSION_SWITCH_FILENAME).is_file()


def test_no_legacy_files_initializes_empty_healthy_store(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "no_legacy_files"
    assert not store.corrupt_locked
    assert store.state_rev == 0
    assert not store.path.exists()


# ---------------------------------------------------------------------------
# Full happy-path migration + archiving + zero absolute paths
# ---------------------------------------------------------------------------


def test_full_legacy_import_converts_all_files_and_archives(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)

    lock_file = _write_json(
        data_root / LEGACY_LOCK_FILENAME,
        {
            "schema_version": 2,
            "updated_at": "2026-01-10T00:00:00.000000Z",
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "alpha_dir",
                    "plugin_id": "alpha",
                    "channel": "market",
                    "source": "market",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-02T00:00:00.000000Z",
                    "last_seen_at": "2026-01-03T00:00:00.000000Z",
                    "removed": False,
                    "profile_dir": str(tmp_path / "abs_profile_must_be_stripped"),
                    "source_detail": {
                        "plugin_market_id": "alpha",
                        "version": "1.0.0",
                        "channel": "stable",
                        "package_url": "https://market.example/alpha.zip",
                        "package_sha256": "a" * 64,
                        "payload_hash": "b" * 64,
                        "published_at": "2026-01-01T00:00:00.000000Z",
                    },
                },
                {
                    "root_id": "user",
                    "directory_name": "beta_dir",
                    "plugin_id": "beta",
                    "channel": "imported",
                    "source": "imported",
                    "reason": "user_requested",
                    "installed_at": "2026-01-05T00:00:00.000000Z",
                    "updated_at": "2026-01-05T00:00:00.000000Z",
                    "last_seen_at": "2026-01-05T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": {
                        "package_filename": "beta.neko-plugin",
                        "package_sha256": "c" * 64,
                    },
                },
                {
                    "root_id": "builtin",
                    "directory_name": "core_builtin",
                    "plugin_id": "core_builtin",
                    "channel": "builtin",
                    "source": "builtin",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": None,
                },
                {
                    "root_id": "user",
                    "directory_name": "removed_dir",
                    "plugin_id": "removed_plugin",
                    "channel": "manual",
                    "source": "manual",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": True,
                    "removed_at": "2026-01-04T00:00:00.000000Z",
                    "source_detail": None,
                },
            ],
        },
    )

    perms_file = _write_json(
        config_dir / LEGACY_PERMISSIONS_FILENAME,
        {
            "schema_version": 1,
            "imported_at": "2026-01-01T00:00:00+00:00",
            "legacy_import": {"status": "imported", "plugins": 1, "skipped": 0},
            "plugins": {
                "alpha": {
                    "source": {"channel": "market", "fingerprint": "fp-alpha"},
                    "legacy_denied": True,
                    "legacy_denial_superseded": True,
                    "grants_reset": {"at": "2026-01-02T00:00:00+00:00", "reason": "source_changed"},
                    "source_changed_at": "2026-01-02T00:00:00+00:00",
                    "permissions": {
                        MEMORY_READ: {
                            "state": "granted",
                            "condition": "in_use",
                            "scope": "all",
                            "decided_at": "2026-01-03T00:00:00+00:00",
                        }
                    },
                }
            },
        },
    )

    # beta is pending -> autostart_approved=False; alpha is NOT pending -> autostart_approved=True
    pending_file = _write_json(
        config_dir / LEGACY_AUTOSTART_PENDING_FILENAME,
        {"pending": ["beta"]},
    )

    overrides_file = _write_json(
        config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME,
        {
            "alpha": False,  # legacy boolean entry -> enabled=False, auto_start=None
            "beta": {"enabled": True, "auto_start": False},
        },
    )

    switch_file = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": "2026-01-06T00:00:00+00:00"},
    )

    ledger_file = _write_json(
        data_root / LEGACY_LAYOUT_LEDGER_FILENAME,
        {
            "version": 1,
            "entries": [
                {
                    "plugin_id": "alpha",
                    "old_path": str(tmp_path / "old" / "alpha"),
                    "new_path": str(data_root / ".neko-plugin-installations" / "plugins" / "alpha"),
                    "manifest_sha256": "0" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "beta",
                    "old_path": str(tmp_path / "old" / "beta"),
                    "new_path": str(data_root / ".neko-plugin-installations" / "plugins" / "beta"),
                    "manifest_sha256": "1" * 64,
                    "migrated_at": "2026-01-02T00:00:00Z",
                },
                {
                    "plugin_id": "other_root_only",
                    "old_path": str(tmp_path / "old" / "other_root_only"),
                    "new_path": str(tmp_path / "other_exec_root" / "other_root_only"),
                    "manifest_sha256": "2" * 64,
                    "migrated_at": "2026-01-03T00:00:00Z",
                },
            ],
        },
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert not store.corrupt_locked
    assert store.path.exists()
    assert store.state_rev == 1

    # Permission switch
    assert store.is_permission_checks_disabled() is True
    assert store.get_permission_switch() == {
        "checks_disabled": True,
        "updated_at": "2026-01-06T00:00:00+00:00",
    }

    # autostart_gate conversion
    assert (store.get_runtime_record("alpha", fail_closed=False) or {}).get("autostart_gate") != "pending"
    assert not ((store.get_runtime_record("beta", fail_closed=False) or {}).get("autostart_gate") != "pending")
    assert (store.get_runtime_record("core_builtin", fail_closed=False) or {}).get("autostart_gate") != "pending"
    assert (store.get_runtime_record("removed_plugin", fail_closed=False) or {}).get("autostart_gate") != "pending"
    assert (store.get_runtime_record("never_installed", fail_closed=False) or {}).get("autostart_gate") != "pending"

    # Runtime overrides
    assert store.get_runtime_record("alpha") == {
        "enabled": False,
        "auto_start": None,
        "autostart_gate": "approved",
    }
    assert store.get_runtime_record("beta") == {
        "enabled": True,
        "auto_start": False,
        "autostart_gate": "pending",
    }
    assert store.get_runtime_record("core_builtin") == {
        "enabled": None,
        "auto_start": None,
        "autostart_gate": "none",
    }

    # Install provenance (in-place rel_code_path, stripped profile_dir)
    alpha_install = store.get_install_record("alpha")
    assert alpha_install is not None
    assert alpha_install["root_id"] == "user"
    assert alpha_install["rel_code_path"] == "alpha_dir"
    assert alpha_install["channel"] == "market"
    assert "profile_dir" not in alpha_install
    assert store.get_install_record("removed_plugin") is None

    # Permissions (native v1 shape)
    alpha_perms = store.get_permissions_record("alpha")
    assert alpha_perms["source"] == {"channel": "market", "fingerprint": "fp-alpha"}
    assert alpha_perms["permissions"][MEMORY_READ]["state"] == "granted"
    assert alpha_perms["legacy_denied"] is True
    assert alpha_perms["legacy_denial_superseded"] is True
    assert alpha_perms["grants_reset"] == {
        "at": "2026-01-02T00:00:00+00:00",
        "reason": "source_changed",
    }
    assert alpha_perms["source_changed_at"] == "2026-01-02T00:00:00+00:00"

    # Layout migration ledger IDs
    assert store.list_legacy_layout_migrated_ids() == ["alpha", "beta"]

    # Zero absolute paths anywhere in persisted JSON text
    raw_text = store.path.read_text(encoding="utf-8")
    assert str(tmp_path) not in raw_text
    assert "abs_profile_must_be_stripped" not in raw_text

    # All migrated legacy files moved into <DATA_ROOT>/.migrated-v1-archive/<ts>/
    assert result.archive_dir is not None
    assert result.archive_dir.parent == data_root / ARCHIVE_DIRNAME
    for original in (lock_file, perms_file, pending_file, overrides_file, switch_file, ledger_file):
        assert not original.exists(), f"{original} should have been moved to archive"
    assert (result.archive_dir / LEGACY_LOCK_FILENAME).is_file()
    assert (result.archive_dir / "config" / LEGACY_PERMISSIONS_FILENAME).is_file()
    assert (result.archive_dir / "config" / LEGACY_AUTOSTART_PENDING_FILENAME).is_file()
    assert (result.archive_dir / "config" / LEGACY_RUNTIME_OVERRIDES_FILENAME).is_file()
    assert (result.archive_dir / "config" / LEGACY_PERMISSION_SWITCH_FILENAME).is_file()
    assert (result.archive_dir / LEGACY_LAYOUT_LEDGER_FILENAME).is_file()


# ---------------------------------------------------------------------------
# 3-way matrix: plugin_permissions.json x plugin_consents.json x .imported.json
# ---------------------------------------------------------------------------


def test_3way_matrix_imports_consents_only_when_both_perms_and_marker_absent(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    consents = _write_json(
        config_dir / LEGACY_CONSENTS_FILENAME,
        {
            "schema_version": 2,
            "plugins": {
                "approved_p": {
                    "decision": "approved",
                    "approved_capabilities": ["memory.read", "messages.push", "unknown.cap"],
                    "decided_at": "2026-01-02T03:04:05+00:00",
                },
                "denied_p": {
                    "decision": "denied",
                    "decided_at": "2026-01-03T00:00:00+00:00",
                },
            },
        },
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    approved_perms = store.get_permissions_record("approved_p")
    assert set(approved_perms["permissions"].keys()) == {MEMORY_READ, MESSAGES_PUSH}
    assert approved_perms["permissions"][MEMORY_READ] == {
        "state": "granted",
        "condition": "anytime",
        "legacy_any": True,
        "scope": "all",
        "decided_at": "2026-01-02T03:04:05+00:00",
    }
    assert approved_perms["legacy_denied"] is False

    denied_perms = store.get_permissions_record("denied_p")
    assert denied_perms["permissions"] == {}
    assert denied_perms["legacy_denied"] is True

    # Original consents moved to archive so future missing state cannot resurrect it
    assert not consents.exists()
    assert result.archive_dir is not None
    assert (result.archive_dir / "config" / LEGACY_CONSENTS_FILENAME).is_file()


def test_3way_matrix_ignores_consents_when_permissions_present(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    perms = _write_json(
        config_dir / LEGACY_PERMISSIONS_FILENAME,
        {"schema_version": 1, "plugins": {}},
    )
    consents = _write_json(
        config_dir / LEGACY_CONSENTS_FILENAME,
        {
            "schema_version": 2,
            "plugins": {
                "revoked_p": {
                    "decision": "approved",
                    "approved_capabilities": ["memory.read"],
                }
            },
        },
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert store.get_permissions_record("revoked_p")["permissions"] == {}
    assert not perms.exists()
    assert not consents.exists()
    assert (result.archive_dir / "config" / LEGACY_CONSENTS_FILENAME).is_file()


def test_3way_matrix_ignores_consents_when_marker_present(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    consents = _write_json(
        config_dir / LEGACY_CONSENTS_FILENAME,
        {
            "schema_version": 2,
            "plugins": {
                "revoked_p": {
                    "decision": "approved",
                    "approved_capabilities": ["memory.read"],
                }
            },
        },
    )
    marker = _write_json(
        config_dir / LEGACY_CONSENTS_MARKER_FILENAME,
        {"schema_version": 1, "imported_at": "2026-01-01T00:00:00+00:00"},
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert store.get_permissions_record("revoked_p")["permissions"] == {}
    assert not consents.exists()
    assert not marker.exists()
    assert (result.archive_dir / "config" / LEGACY_CONSENTS_FILENAME).is_file()
    assert (result.archive_dir / "config" / LEGACY_CONSENTS_MARKER_FILENAME).is_file()

    # Even if plugin_host_state.json is deleted later, revoked grants cannot resurrect
    store.path.unlink()
    store.reset_cache()
    second = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
    assert second.status == "no_legacy_files"
    assert store.get_permissions_record("revoked_p")["permissions"] == {}


# ---------------------------------------------------------------------------
# Strict Fail-Closed Import (corrupt / invalid / unsupported newer schema / OSError)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "payload", "expected_code"),
    [
        # plugin_permissions.json
        (LEGACY_PERMISSIONS_FILENAME, "{corrupt json", HOST_STATE_CORRUPT),
        (LEGACY_PERMISSIONS_FILENAME, {"schema_version": 2, "plugins": {}}, HOST_STATE_UNSUPPORTED_VERSION),
        (LEGACY_PERMISSIONS_FILENAME, {"schema_version": 1, "plugins": "not_a_dict"}, HOST_STATE_CORRUPT),
        (
            LEGACY_PERMISSIONS_FILENAME,
            {"schema_version": 1, "plugins": {"p": {"permissions": {"cap": {"state": "bogus"}}}}},
            HOST_STATE_CORRUPT,
        ),
        # plugin_consents.json (only newer schema_version fails closed; bad JSON/shape/records skip)
        (LEGACY_CONSENTS_FILENAME, {"schema_version": 3, "plugins": {}}, HOST_STATE_UNSUPPORTED_VERSION),
        # plugin_autostart_pending.json
        (LEGACY_AUTOSTART_PENDING_FILENAME, "{corrupt json", HOST_STATE_CORRUPT),
        (LEGACY_AUTOSTART_PENDING_FILENAME, {"schema_version": 2, "pending": []}, HOST_STATE_UNSUPPORTED_VERSION),
        (LEGACY_AUTOSTART_PENDING_FILENAME, {"pending": "not_a_list"}, HOST_STATE_CORRUPT),
        # plugin_runtime_overrides.json (top-level/schema strict; per-entry tolerant)
        (LEGACY_RUNTIME_OVERRIDES_FILENAME, "{corrupt json", HOST_STATE_CORRUPT),
        (LEGACY_RUNTIME_OVERRIDES_FILENAME, {"schema_version": 2}, HOST_STATE_UNSUPPORTED_VERSION),
        # plugin_permission_switch.json
        (LEGACY_PERMISSION_SWITCH_FILENAME, "{corrupt json", HOST_STATE_CORRUPT),
        (
            LEGACY_PERMISSION_SWITCH_FILENAME,
            {"schema_version": 2, "checks_disabled": True},
            HOST_STATE_UNSUPPORTED_VERSION,
        ),
        (
            LEGACY_PERMISSION_SWITCH_FILENAME,
            {"schema_version": 1, "checks_disabled": "yes"},
            HOST_STATE_CORRUPT,
        ),
    ],
)
def test_strict_fail_closed_import_aborts_and_locks_on_any_bad_security_or_runtime_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    payload: object,
    expected_code: str,
):
    from plugin.server.infrastructure import autostart_approvals

    data_root, config_dir, store = _make_store(tmp_path)

    # Also place a valid switch (checks_disabled=True) when testing other files to prove fail-closed overrides it.
    other_valid = None
    if filename != LEGACY_PERMISSION_SWITCH_FILENAME:
        other_valid = _write_json(
            config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
            {"schema_version": 1, "checks_disabled": True, "updated_at": None},
        )
    bad_file = _write_json(config_dir / filename, payload)

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "corrupt_locked"
    assert result.error is not None
    assert result.error.code == expected_code
    assert result.error.details["file"] == HOST_STATE_FILENAME
    assert result.error.details["source_file"] == filename

    # MUST NOT write plugin_host_state.json or move/archive any legacy files
    assert not store.path.exists()
    assert bad_file.exists()
    if other_valid is not None:
        assert other_valid.exists()
    assert not (data_root / ARCHIVE_DIRNAME).exists()

    # Uniform fail-closed behavior on store
    assert store.corrupt_locked is True
    assert store.is_permission_checks_disabled() is False
    monkeypatch.setattr(autostart_approvals, "_store", lambda: store)
    assert autostart_approvals.is_autostart_approved("alpha") is False
    with pytest.raises(ServerDomainError) as rt_exc:
        store.get_runtime_record("alpha", fail_closed=False)
    assert rt_exc.value.code == expected_code

    with pytest.raises(ServerDomainError) as perm_exc:
        store.get_permissions_record("alpha")
    assert perm_exc.value.code == expected_code
    assert perm_exc.value.details["file"] == HOST_STATE_FILENAME

    with pytest.raises(ServerDomainError) as mut_exc:
        store.mutate(lambda d: d["permission_switch"].__setitem__("checks_disabled", True))
    assert mut_exc.value.code == expected_code
    assert not store.path.exists()


def test_unreadable_legacy_file_aborts_import_and_locks(monkeypatch, tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    perms_file = _write_json(
        config_dir / LEGACY_PERMISSIONS_FILENAME,
        {"schema_version": 1, "plugins": {}},
    )

    orig_read = importer.read_json_tolerating_replace

    def _fail_on_perms(path, *args, **kwargs):
        if Path(path).name == LEGACY_PERMISSIONS_FILENAME:
            raise PermissionError("cannot read")
        return orig_read(path, *args, **kwargs)

    monkeypatch.setattr(importer, "read_json_tolerating_replace", _fail_on_perms)

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "corrupt_locked"
    assert result.error is not None
    assert result.error.code == HOST_STATE_READ_FAILED
    assert result.error.status_code == 503
    assert result.error.details["file"] == HOST_STATE_FILENAME
    assert result.error.details["source_file"] == LEGACY_PERMISSIONS_FILENAME
    assert not store.path.exists()
    assert perms_file.exists()


# ---------------------------------------------------------------------------
# Flat user installs & scoped lock compatibility
# ---------------------------------------------------------------------------


def test_flat_user_installs_imported_in_place_with_positive_autostart(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    user_exec_root = data_root / ".neko-plugin-installations" / "plugins"

    # Two legacy flat user installs without plugins.lock.json
    (user_exec_root / "flat_ok").mkdir(parents=True)
    (user_exec_root / "flat_ok" / "plugin.toml").write_text(
        '[plugin]\nid = "flat_ok"\nentry = "plugins.flat_ok:Main"\n',
        encoding="utf-8",
    )
    (user_exec_root / "flat_pending").mkdir(parents=True)
    (user_exec_root / "flat_pending" / "plugin.toml").write_text(
        '[plugin]\nid = "flat_pending"\nentry = "plugins.flat_pending:Main"\n',
        encoding="utf-8",
    )

    _write_json(config_dir / LEGACY_AUTOSTART_PENDING_FILENAME, {"pending": ["flat_pending"]})

    result = ensure_imported_or_load(
        store,
        data_root=data_root,
        config_dir=config_dir,
        user_exec_root=user_exec_root,
    )

    assert result.status == "imported"
    assert store.get_install_record("flat_ok")["root_id"] == "user"
    assert store.get_install_record("flat_ok")["rel_code_path"] == "flat_ok"
    assert store.get_install_record("flat_pending")["root_id"] == "user"
    assert store.get_install_record("flat_pending")["rel_code_path"] == "flat_pending"
    assert (store.get_runtime_record("flat_ok", fail_closed=False) or {}).get("autostart_gate") != "pending"
    assert not ((store.get_runtime_record("flat_pending", fail_closed=False) or {}).get("autostart_gate") != "pending")


def test_scoped_lock_imported_when_plugin_config_root_set(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_INSTALL_LOCK_PATH, raising=False)

    data_root = tmp_path / "data"
    state_root = data_root / "plugins"
    custom_exec = tmp_path / "custom_exec"
    custom_exec.mkdir(parents=True)
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(custom_exec))

    scope = compute_exec_root_scope(custom_exec)
    scoped_lock = _write_json(
        data_root / f"plugins.{scope}.lock.json",
        {
            "schema_version": 2,
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "scoped_p",
                    "plugin_id": "scoped_p",
                    "channel": "manual",
                    "source": "manual",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": None,
                }
            ],
        },
    )

    store = HostStateStore(state_root=state_root)
    result = ensure_imported_or_load(store, data_root=data_root)

    assert result.status == "imported"
    assert store.path.name == f"plugin_host_state.{scope}.json"
    assert store.snapshot()["exec_root_scope"] == scope
    assert store.get_install_record("scoped_p")["rel_code_path"] == "scoped_p"
    assert (store.get_runtime_record("scoped_p", fail_closed=False) or {}).get("autostart_gate") != "pending"
    assert not scoped_lock.exists()
    assert (result.archive_dir / f"plugins.{scope}.lock.json").is_file()


def test_import_race_does_not_overwrite_or_archive(monkeypatch, tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    legacy_switch = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )

    orig_commit = store.commit_imported_document

    def _race_commit(doc: dict) -> bool:
        # Simulate another process creating plugin_host_state.json just before publish
        winner = make_empty_host_state()
        winner["state_rev"] = 9
        winner["permission_switch"]["checks_disabled"] = False
        _write_json(store.path, winner)
        return orig_commit(doc)

    monkeypatch.setattr(store, "commit_imported_document", _race_commit)

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "raced_existing"
    assert store.state_rev == 9
    assert store.is_permission_checks_disabled() is False
    assert legacy_switch.exists()
    assert not (data_root / ARCHIVE_DIRNAME).exists()


# ---------------------------------------------------------------------------
# Regression tests for B1, V2, B6, B14
# ---------------------------------------------------------------------------


def test_b1_runtime_overrides_with_schema_version_1_imports_cleanly_and_invalid_aborts(
    tmp_path: Path,
):
    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(
        config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME,
        {"schema_version": 1, "alpha": True, "beta": {"auto_start": False}},
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    snap = store.snapshot()
    assert "schema_version" not in snap["plugins"]
    assert snap["plugins"]["alpha"]["runtime"]["enabled"] is True
    assert snap["plugins"]["beta"]["runtime"]["auto_start"] is False

    for bad_version in ("1", True, 0, -1):
        sub_root = tmp_path / f"bad_{type(bad_version).__name__}_{bad_version}"
        sub_cfg = sub_root / "config"
        sub_store = HostStateStore(path=sub_root / HOST_STATE_FILENAME)
        _write_json(
            sub_cfg / LEGACY_RUNTIME_OVERRIDES_FILENAME,
            {"schema_version": bad_version, "alpha": True},
        )
        res = ensure_imported_or_load(sub_store, data_root=sub_root, config_dir=sub_cfg)
        assert res.status == "corrupt_locked"
        assert res.error is not None
        assert res.error.code == HOST_STATE_CORRUPT
        assert not sub_store.path.exists()


def test_v2_legacy_consents_bind_install_sources_from_lock_and_flat_installs(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    user_exec_root = data_root / ".neko-plugin-installations" / "plugins"
    (user_exec_root / "flat_manual").mkdir(parents=True)
    (user_exec_root / "flat_manual" / "plugin.toml").write_text(
        '[plugin]\nid = "flat_manual"\nentry = "flat_manual:Main"\n',
        encoding="utf-8",
    )

    _write_json(
        data_root / LEGACY_LOCK_FILENAME,
        {
            "schema_version": 2,
            "updated_at": "2026-01-10T00:00:00.000000Z",
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "mkt_dir",
                    "plugin_id": "mkt_plugin",
                    "channel": "market",
                    "source": "market",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": {
                        "plugin_market_id": "market-id-123",
                        "version": "1.0.0",
                        "channel": "stable",
                        "package_url": "https://market.example/p.zip",
                        "package_sha256": "a" * 64,
                        "payload_hash": None,
                        "published_at": "2026-01-01T00:00:00.000000Z",
                    },
                },
                {
                    "root_id": "user",
                    "directory_name": "imp_dir",
                    "plugin_id": "imp_plugin",
                    "channel": "imported",
                    "source": "imported",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": {
                        "package_filename": "imp.neko-plugin",
                        "package_sha256": "f" * 64,
                    },
                },
                {
                    "root_id": "builtin",
                    "directory_name": "core_p",
                    "plugin_id": "core_p",
                    "channel": "builtin",
                    "source": "builtin",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-01T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": None,
                },
            ],
        },
    )
    _write_json(
        config_dir / LEGACY_CONSENTS_FILENAME,
        {
            "schema_version": 2,
            "plugins": {
                "mkt_plugin": {"decision": "approved", "approved_capabilities": ["memory.read"]},
                "imp_plugin": {"decision": "approved", "approved_capabilities": ["messages.push"]},
                "core_p": {"decision": "approved", "approved_capabilities": ["memory.read"]},
                "flat_manual": {"decision": "approved", "approved_capabilities": ["memory.read"]},
            },
        },
    )

    result = ensure_imported_or_load(
        store,
        data_root=data_root,
        config_dir=config_dir,
        user_exec_root=user_exec_root,
    )

    assert result.status == "imported"
    assert store.get_permissions_record("mkt_plugin")["source"] == {
        "channel": "market",
        "fingerprint": "market-id-123",
    }
    assert store.get_permissions_record("imp_plugin")["source"] == {
        "channel": "imported",
        "fingerprint": "f" * 64,
    }
    assert store.get_permissions_record("core_p")["source"] == {
        "channel": "builtin",
        "fingerprint": None,
    }
    assert store.get_permissions_record("flat_manual")["source"] == {
        "channel": "manual",
        "fingerprint": None,
    }


def test_b6_pending_autostart_without_install_record_stays_pending(monkeypatch, tmp_path: Path):
    from plugin.server.infrastructure import autostart_approvals

    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(config_dir / LEGACY_AUTOSTART_PENDING_FILENAME, {"pending": ["orphan_p"]})
    _write_json(config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME, {"orphan_p": True})

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
    assert result.status == "imported"

    monkeypatch.setattr(autostart_approvals, "_store", lambda: store)
    assert autostart_approvals.is_autostart_approved("orphan_p") is False
    assert "orphan_p" in autostart_approvals.get_autostart_pending_snapshot()


def test_b14_corrupt_lock_backs_up_continues_import_and_preserves_tombstones_and_aux_entries(
    monkeypatch, tmp_path: Path
):
    from plugin.server.application.install_source.manager import InstallSourceManager
    from utils.cloudsave_runtime import MaintenanceModeError

    # 1. Corrupt lock file is backed up beside data_root, valid sibling security files
    #    are imported intact, and InstallSourceManager.reconcile() rebuilds installs from disk.
    bad_root = tmp_path / "bad_lock"
    bad_cfg = bad_root / "config"
    bad_user_exec = bad_root / ".neko-plugin-installations" / "plugins"
    bad_builtin = tmp_path / "bad_builtin"
    bad_store = HostStateStore(path=bad_root / HOST_STATE_FILENAME)

    builtin_plugin_dir = bad_builtin / "builtin_p"
    builtin_plugin_dir.mkdir(parents=True)
    (builtin_plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "builtin_p"\nname = "Builtin Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    corrupt_lock = _write_json(bad_root / LEGACY_LOCK_FILENAME, "{broken lock json")
    sibling_switch = _write_json(
        bad_cfg / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )
    sibling_pending = _write_json(
        bad_cfg / LEGACY_AUTOSTART_PENDING_FILENAME,
        {"schema_version": 1, "pending": ["pending_p"]},
    )

    bad_res = ensure_imported_or_load(
        bad_store,
        data_root=bad_root,
        config_dir=bad_cfg,
        user_exec_root=bad_user_exec,
    )
    assert bad_res.status == "imported"
    assert not bad_store.corrupt_locked
    assert bad_store.path.exists()
    assert LEGACY_LOCK_FILENAME not in bad_res.imported_sources
    assert not corrupt_lock.exists()
    backups = list(bad_root.glob(f"{LEGACY_LOCK_FILENAME}.bak-*"))
    assert len(backups) == 1
    assert backups[0].parent == bad_root
    assert backups[0].read_text(encoding="utf-8") == "{broken lock json"
    assert not sibling_switch.exists()
    assert not sibling_pending.exists()
    assert bad_res.archive_dir is not None
    assert not (bad_res.archive_dir / backups[0].name).exists()
    assert (bad_res.archive_dir / "config" / LEGACY_PERMISSION_SWITCH_FILENAME).is_file()
    assert bad_store.is_permission_checks_disabled() is True
    assert (
        (bad_store.get_runtime_record("pending_p", fail_closed=False) or {}).get(
            "autostart_gate"
        )
        == "pending"
    )

    # Simulate a user plugin present on disk (not recovered from corrupt lock)
    user_disk_dir = bad_user_exec / "disk_p"
    user_disk_dir.mkdir(parents=True)
    (user_disk_dir / "plugin.toml").write_text(
        '[plugin]\nid = "disk_p"\nname = "Disk Plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    assert bad_store.get_install_record("disk_p") is None
    assert bad_store.get_install_record("builtin_p") is None

    mgr = InstallSourceManager(
        builtin_root=bad_builtin,
        user_root=bad_user_exec,
        host_state_store=bad_store,
    )
    mgr.reconcile()
    assert bad_store.get_install_record("disk_p") is not None
    assert bad_store.get_install_record("builtin_p") is not None

    # 1b. Scoped import pointing at shared default plugins.lock.json must NOT rename it.
    scoped_root = tmp_path / "scoped_corrupt_shared"
    scoped_state = scoped_root / "plugins"
    scoped_exec = tmp_path / "scoped_custom_exec"
    scoped_exec.mkdir(parents=True)
    shared_corrupt = _write_json(scoped_root / LEGACY_LOCK_FILENAME, "{broken shared lock")
    with monkeypatch.context() as mp:
        mp.delenv(ENV_HOST_STATE_PATH, raising=False)
        mp.delenv(ENV_INSTALL_LOCK_PATH, raising=False)
        mp.setenv(ENV_PLUGIN_CONFIG_ROOT, str(scoped_exec))
        scoped_store = HostStateStore(state_root=scoped_state)
        scoped_res = ensure_imported_or_load(
            scoped_store,
            data_root=scoped_root,
            lock_path=shared_corrupt,
            user_exec_root=scoped_exec,
        )
    assert scoped_res.status == "imported"
    assert shared_corrupt.exists()
    assert list(scoped_root.glob(f"{LEGACY_LOCK_FILENAME}.bak-*")) == []

    # 1c. Unreadable lock file (OSError) still aborts fail-closed.
    read_err_root = tmp_path / "read_err_lock"
    read_err_cfg = read_err_root / "config"
    read_err_store = HostStateStore(path=read_err_root / HOST_STATE_FILENAME)
    _write_json(read_err_root / LEGACY_LOCK_FILENAME, {"schema_version": 2, "entries": []})
    orig_read_bytes = importer.read_bytes_tolerating_replace

    def _fail_lock_read(path: Path, *args, **kwargs):
        if Path(path).parent == read_err_root and Path(path).name == LEGACY_LOCK_FILENAME:
            raise PermissionError("lock read denied")
        return orig_read_bytes(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(importer, "read_bytes_tolerating_replace", _fail_lock_read)
        err_res = ensure_imported_or_load(
            read_err_store,
            data_root=read_err_root,
            config_dir=read_err_cfg,
        )
    assert err_res.status == "corrupt_locked"
    assert err_res.error is not None
    assert err_res.error.code == HOST_STATE_READ_FAILED
    assert not read_err_store.path.exists()

    # 2. Preserves removed tombstones, last_seen_at, bundle_ref, and secondary entries.
    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(
        data_root / LEGACY_LOCK_FILENAME,
        {
            "schema_version": 2,
            "created_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-10T00:00:00.000000Z",
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "shared_user",
                    "plugin_id": "shared_p",
                    "channel": "manual",
                    "source": "manual",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-02T00:00:00.000000Z",
                    "last_seen_at": "2026-01-09T00:00:00.000000Z",
                    "removed": False,
                    "bundle_ref": "bundle-123",
                    "source_detail": None,
                },
                {
                    "root_id": "builtin",
                    "directory_name": "shared_builtin",
                    "plugin_id": "shared_p",
                    "channel": "builtin",
                    "source": "builtin",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-08T00:00:00.000000Z",
                    "removed": False,
                    "source_detail": None,
                },
                {
                    "root_id": "user",
                    "directory_name": "gone_dir",
                    "plugin_id": "gone_p",
                    "channel": "manual",
                    "source": "manual",
                    "reason": "user_requested",
                    "installed_at": "2026-01-01T00:00:00.000000Z",
                    "updated_at": "2026-01-01T00:00:00.000000Z",
                    "last_seen_at": "2026-01-03T00:00:00.000000Z",
                    "removed": True,
                    "removed_at": "2026-01-04T00:00:00.000000Z",
                    "source_detail": None,
                },
            ],
        },
    )

    replace_calls: list[Path] = []
    orig_replace = importer.replace_with_busy_retry

    def _spy_replace(src, dst):
        replace_calls.append(Path(src))
        return orig_replace(src, dst)

    monkeypatch.setattr(importer, "replace_with_busy_retry", _spy_replace)
    res = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
    assert res.status == "imported"
    assert len(replace_calls) == 1

    snap = store.snapshot()
    assert "install_source_aux_entries" not in snap
    primary = store.get_install_record("shared_p")
    assert primary is not None
    assert primary["root_id"] == "user"
    assert primary["last_seen_at"] == "2026-01-09T00:00:00.000000Z"
    assert primary["bundle_ref"] == "bundle-123"
    assert store.get_install_record("gone_p") is None
    assert snap["plugins"].get("gone_p") is None
    assert set(snap["installs"]) == {
        "user:shared_user",
        "builtin:shared_builtin",
        "user:gone_dir",
    }
    assert snap["installs"]["user:gone_dir"]["removed"] is True
    assert snap["installs"]["user:gone_dir"]["removed_at"] == "2026-01-04T00:00:00.000000Z"
    assert snap["installs"]["builtin:shared_builtin"]["plugin_id"] == "shared_p"
    assert snap["install_source_meta"] == {
        "created_at": "2026-01-01T00:00:00.000000Z",
        "updated_at": "2026-01-10T00:00:00.000000Z",
    }

    # 3. Leftover legacy file under maintenance mode is non-fatal on already_exists.
    leftover = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )
    monkeypatch.setattr(
        store,
        "_assert_writable",
        lambda *_a, **_k: (_ for _ in ()).throw(
            MaintenanceModeError("maintenance_readonly", operation="save", target="plugin_host_state.json")
        ),
    )
    already = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
    assert already.status == "already_exists"
    assert leftover.exists()


# ---------------------------------------------------------------------------
# Regression tests for P0-2, P0-3, P1-12, P1-14
# ---------------------------------------------------------------------------


def test_p0_2_cloud_reparse_point_accepted_while_junction_skipped(monkeypatch, tmp_path: Path):
    import os
    import stat
    from types import SimpleNamespace

    data_root, config_dir, store = _make_store(tmp_path)
    user_exec_root = data_root / ".neko-plugin-installations" / "plugins"

    cloud_dir = user_exec_root / "cloud_plugin"
    cloud_dir.mkdir(parents=True)
    (cloud_dir / "plugin.toml").write_text(
        '[plugin]\nid = "cloud_plugin"\nentry = "cloud_plugin:Main"\n',
        encoding="utf-8",
    )

    junction_dir = user_exec_root / "junction_plugin"
    junction_dir.mkdir(parents=True)
    (junction_dir / "plugin.toml").write_text(
        '[plugin]\nid = "junction_plugin"\nentry = "junction_plugin:Main"\n',
        encoding="utf-8",
    )

    from plugin.utils import long_path as lp

    orig_lstat = os.lstat
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    cloud_tag = 0x9000001A  # IO_REPARSE_TAG_CLOUD

    def _fake_lstat(path_arg, *args, **kwargs):
        name = Path(str(path_arg)).name
        if name == "cloud_plugin":
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_file_attributes=reparse_attr,
                st_reparse_tag=cloud_tag,
            )
        if name == "junction_plugin":
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_file_attributes=reparse_attr,
                st_reparse_tag=mount_tag,
            )
        return orig_lstat(path_arg, *args, **kwargs)

    monkeypatch.setattr(lp, "os", SimpleNamespace(**{**os.__dict__, "lstat": _fake_lstat}))
    monkeypatch.setattr(Path, "lstat", lambda self: _fake_lstat(self))

    result = ensure_imported_or_load(
        store,
        data_root=data_root,
        config_dir=config_dir,
        user_exec_root=user_exec_root,
    )
    assert result.status == "imported"
    assert store.get_install_record("cloud_plugin") is not None
    assert store.get_install_record("junction_plugin") is None


def test_p0_3_concurrent_import_serializes_and_missing_on_archive_is_benign(
    monkeypatch, tmp_path: Path
):
    import threading

    data_root, config_dir, store = _make_store(tmp_path)
    switch_file = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )

    barrier = threading.Barrier(4)
    results = []
    errors = []

    def _worker() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(
                ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
            )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    statuses = [r.status for r in results]
    assert statuses.count("imported") == 1
    assert statuses.count("already_exists") == 3
    assert not switch_file.exists()
    assert store.is_permission_checks_disabled() is True

    # Missing-on-archive race (FileNotFoundError during replace_with_busy_retry) is benign
    data_root2, config_dir2, store2 = _make_store(tmp_path / "race_archive")
    _write_json(
        config_dir2 / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )

    def _vanish_on_replace(src: Path, _dst: Path) -> None:
        Path(src).unlink(missing_ok=True)
        raise FileNotFoundError(str(src))

    monkeypatch.setattr(importer, "replace_with_busy_retry", _vanish_on_replace)
    res2 = ensure_imported_or_load(store2, data_root=data_root2, config_dir=config_dir2)
    assert res2.status == "imported"
    assert not store2.corrupt_locked
    assert store2.is_permission_checks_disabled() is True

    # Cross-process race: FileNotFoundError during Step 3 read when host_state_path now exists
    data_root3, config_dir3, store3 = _make_store(tmp_path / "race_step3")
    _write_json(
        config_dir3 / LEGACY_PERMISSIONS_FILENAME,
        {"schema_version": 1, "plugins": {}},
    )
    orig_read = importer.read_json_tolerating_replace

    def _race_vanish(path: Path, *args, **kwargs):
        if Path(path).name == LEGACY_PERMISSIONS_FILENAME:
            winner = make_empty_host_state()
            winner["state_rev"] = 5
            _write_json(store3.path, winner)
            raise FileNotFoundError(str(path))
        return orig_read(path, *args, **kwargs)

    monkeypatch.setattr(importer, "read_json_tolerating_replace", _race_vanish)
    res3 = ensure_imported_or_load(store3, data_root=data_root3, config_dir=config_dir3)
    assert res3.status == "raced_existing"
    assert not store3.corrupt_locked
    assert store3.state_rev == 5


def test_p1_12_legacy_parser_tolerances_and_unsupported_version_mapping(tmp_path: Path):
    # 1. Lock missing schema_version defaults to 1; autostart pending tolerates {} and blanks;
    #    runtime_overrides strips unknown extra keys cleanly.
    data_root, config_dir, store = _make_store(tmp_path / "tolerant")
    _write_json(
        data_root / LEGACY_LOCK_FILENAME,
        {
            "updated_at": "2026-01-01T00:00:00.000000Z",
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "p1",
                    "plugin_id": "p1",
                    "channel": "manual",
                }
            ],
        },
    )
    _write_json(
        config_dir / LEGACY_AUTOSTART_PENDING_FILENAME,
        {"pending": ["", "   ", "p1"]},
    )
    _write_json(
        config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME,
        {
            "p1": {"enabled": False, "unknown_flag": "legacy"},
            "p_extra_only": {"unknown_only": 123},
        },
    )

    res = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)
    assert res.status == "imported"
    assert store.get_install_record("p1") is not None
    assert not ((store.get_runtime_record("p1", fail_closed=False) or {}).get("autostart_gate") != "pending")
    assert store.get_runtime_record("p1") == {
        "enabled": False,
        "auto_start": None,
        "autostart_gate": "pending",
    }
    assert store.get_plugin_entry("p_extra_only") is None

    # Empty {} plugin_autostart_pending.json is also tolerated cleanly.
    data_root_empty, config_dir_empty, store_empty = _make_store(tmp_path / "empty_pending")
    _write_json(config_dir_empty / LEGACY_AUTOSTART_PENDING_FILENAME, {})
    res_empty = ensure_imported_or_load(
        store_empty, data_root=data_root_empty, config_dir=config_dir_empty
    )
    assert res_empty.status == "imported"
    assert not store_empty.corrupt_locked

    # 2. Unsupported lock schema_version > 2 maps to HOST_STATE_UNSUPPORTED_VERSION.
    bad_root, bad_cfg, bad_store = _make_store(tmp_path / "unsupported_lock")
    lock_v9 = _write_json(
        bad_root / LEGACY_LOCK_FILENAME,
        {"schema_version": 9, "entries": []},
    )
    res_bad = ensure_imported_or_load(bad_store, data_root=bad_root, config_dir=bad_cfg)
    assert res_bad.status == "corrupt_locked"
    assert res_bad.error is not None
    assert res_bad.error.code == HOST_STATE_UNSUPPORTED_VERSION
    assert res_bad.error.details["schema_version"] == 9
    assert not bad_store.path.exists()
    assert lock_v9.exists()


def test_p1_14_scoped_archive_isolation_default_exec_lock_and_config_manager_fallback(
    monkeypatch, tmp_path: Path
):
    monkeypatch.delenv(ENV_HOST_STATE_PATH, raising=False)
    monkeypatch.delenv(ENV_INSTALL_LOCK_PATH, raising=False)

    # 1. Scoped PLUGIN_CONFIG_ROOT must ONLY archive scoped lock + backups, never shared config files.
    data_root = tmp_path / "scoped_case" / "data"
    state_root = data_root / "plugins"
    config_dir = data_root / "config"
    custom_exec = tmp_path / "scoped_case" / "custom_exec"
    custom_exec.mkdir(parents=True)
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(custom_exec))

    scope = compute_exec_root_scope(custom_exec)
    scoped_lock = _write_json(
        data_root / f"plugins.{scope}.lock.json",
        {"schema_version": 2, "entries": []},
    )
    scoped_bak = _write_json(
        data_root / f"plugins.{scope}.lock.json.bak-12345",
        "{corrupt}",
    )
    shared_default_lock = _write_json(
        data_root / LEGACY_LOCK_FILENAME,
        {"schema_version": 2, "entries": []},
    )
    shared_perms = _write_json(
        config_dir / LEGACY_PERMISSIONS_FILENAME,
        {"schema_version": 1, "plugins": {}},
    )
    shared_switch = _write_json(
        config_dir / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )
    shared_ledger = _write_json(
        data_root / LEGACY_LAYOUT_LEDGER_FILENAME,
        {"version": 1, "entries": []},
    )

    scoped_store = HostStateStore(state_root=state_root)
    res_scoped = ensure_imported_or_load(scoped_store, data_root=data_root)
    assert res_scoped.status == "imported"
    assert not scoped_lock.exists()
    assert not scoped_bak.exists()
    # Shared files must remain untouched for the default host state store!
    assert shared_default_lock.exists()
    assert shared_perms.exists()
    assert shared_switch.exists()
    assert shared_ledger.exists()

    # Subsequent already_exists call on scoped store must also leave shared files untouched.
    res_again = ensure_imported_or_load(scoped_store, data_root=data_root)
    assert res_again.status == "already_exists"
    assert shared_default_lock.exists()
    assert shared_perms.exists()
    assert shared_switch.exists()
    assert shared_ledger.exists()

    # 2. Explicit PLUGIN_CONFIG_ROOT equal to default exec root still finds plugins.<16hex>.lock.json.
    data_root2 = tmp_path / "explicit_default" / "data"
    state_root2 = data_root2 / "plugins"
    default_exec2 = data_root2 / ".neko-plugin-installations" / "plugins"
    default_exec2.mkdir(parents=True)
    monkeypatch.setenv(ENV_PLUGIN_CONFIG_ROOT, str(default_exec2))
    explicit_scope2 = compute_exec_root_scope(default_exec2)
    scoped_default_lock = _write_json(
        data_root2 / f"plugins.{explicit_scope2}.lock.json",
        {
            "schema_version": 2,
            "entries": [
                {
                    "root_id": "user",
                    "directory_name": "default_scoped_p",
                    "plugin_id": "default_scoped_p",
                    "channel": "manual",
                }
            ],
        },
    )
    default_store = HostStateStore(state_root=state_root2)
    res_def = ensure_imported_or_load(default_store, data_root=data_root2)
    assert res_def.status == "imported"
    assert default_store.get_install_record("default_scoped_p") is not None
    assert not scoped_default_lock.exists()

    # 3. Custom NEKO_PLUGIN_HOST_STATE_PATH must NOT fall back to global ConfigManager.
    monkeypatch.delenv(ENV_PLUGIN_CONFIG_ROOT, raising=False)
    custom_root = tmp_path / "custom_env_state"
    monkeypatch.setenv(ENV_HOST_STATE_PATH, str(custom_root / HOST_STATE_FILENAME))
    global_cfg = tmp_path / "global_cm" / "config"
    _write_json(
        global_cfg / LEGACY_PERMISSION_SWITCH_FILENAME,
        {"schema_version": 1, "checks_disabled": True, "updated_at": None},
    )
    env_store = HostStateStore()
    monkeypatch.setattr(
        env_store,
        "_resolve_config_manager",
        lambda: type("CM", (), {"config_dir": global_cfg})(),
    )
    res_env = ensure_imported_or_load(env_store)
    assert res_env.status == "no_legacy_files"
    assert (global_cfg / LEGACY_PERMISSION_SWITCH_FILENAME).exists()


def test_runtime_overrides_tolerates_flawed_entries_while_importing_valid_ones(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(
        config_dir / LEGACY_RUNTIME_OVERRIDES_FILENAME,
        {
            "schema_version": 1,
            "": True,
            "bad_scalar": "yes",
            "bad_list": [True],
            "bad_enabled": {"enabled": "not_a_bool", "auto_start": True},
            "bad_autostart": {"enabled": True, "auto_start": "no"},
            "unknown_only": {"unknown_key": 123},
            "ok_bool": True,
            "ok_dict": {"auto_start": False},
            "ok_unknown_plus_valid": {"enabled": False, "unknown_flag": "legacy"},
        },
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert not store.corrupt_locked
    plugins = store.snapshot()["plugins"]
    assert set(plugins.keys()) == {"ok_bool", "ok_dict", "ok_unknown_plus_valid"}
    assert plugins["ok_bool"]["runtime"] == {
        "enabled": True,
        "auto_start": None,
        "autostart_gate": "none",
    }
    assert plugins["ok_dict"]["runtime"] == {
        "enabled": None,
        "auto_start": False,
        "autostart_gate": "none",
    }
    assert plugins["ok_unknown_plus_valid"]["runtime"] == {
        "enabled": False,
        "auto_start": None,
        "autostart_gate": "none",
    }


@pytest.mark.parametrize(
    "payload",
    [
        "{corrupt json",
        [1, 2, 3],
        {"schema_version": 1, "plugins": {}},
        {"schema_version": "2", "plugins": {}},
        {"schema_version": 2, "plugins": "not_a_dict"},
        {"schema_version": 2},
    ],
)
def test_legacy_consents_bad_json_or_shape_skipped_without_corrupt_lock(
    tmp_path: Path,
    payload: object,
):
    data_root, config_dir, store = _make_store(tmp_path)
    consents_file = _write_json(config_dir / LEGACY_CONSENTS_FILENAME, payload)

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert not store.corrupt_locked
    assert store.snapshot()["plugins"] == {}
    assert not consents_file.exists()
    assert result.archive_dir is not None
    assert (result.archive_dir / "config" / LEGACY_CONSENTS_FILENAME).is_file()


def test_legacy_consents_skips_malformed_plugin_records_while_keeping_valid_ones(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(
        config_dir / LEGACY_CONSENTS_FILENAME,
        {
            "schema_version": 2,
            "plugins": {
                "": {"decision": "approved", "approved_capabilities": ["memory.read"]},
                "not_a_dict": ["approved"],
                "bad_decision": {"decision": "bogus"},
                "bad_caps_type": {"decision": "approved", "approved_capabilities": "memory.read"},
                "bad_cap_item": {"decision": "approved", "approved_capabilities": ["memory.read", 123]},
                "good_approved": {
                    "decision": "approved",
                    "approved_capabilities": ["memory.read", "unknown.cap"],
                    "decided_at": "2026-01-02T03:04:05+00:00",
                },
                "good_denied": {
                    "decision": "denied",
                    "decided_at": "2026-01-03T00:00:00+00:00",
                },
            },
        },
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert not store.corrupt_locked
    plugins = store.snapshot()["plugins"]
    assert set(plugins.keys()) == {"good_approved", "good_denied"}
    assert set(store.get_permissions_record("good_approved")["permissions"].keys()) == {MEMORY_READ}
    assert store.get_permissions_record("good_denied")["legacy_denied"] is True


def test_autostart_pending_skips_non_string_items_cleanly(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    _write_json(
        config_dir / LEGACY_AUTOSTART_PENDING_FILENAME,
        {"schema_version": 1, "pending": [123, None, {"id": "x"}, "  ", "valid_pending"]},
    )

    result = ensure_imported_or_load(store, data_root=data_root, config_dir=config_dir)

    assert result.status == "imported"
    assert not store.corrupt_locked
    assert set(store.snapshot()["plugins"].keys()) == {"valid_pending"}
    assert not ((store.get_runtime_record("valid_pending", fail_closed=False) or {}).get("autostart_gate") != "pending")


def test_ledger_entry_belongs_to_exec_root_accepts_only_flat_or_valid_gen_paths(tmp_path: Path):
    data_root, config_dir, store = _make_store(tmp_path)
    exec_root = data_root / ".neko-plugin-installations" / "plugins"
    other_exec = tmp_path / "other_exec"

    _write_json(
        data_root / LEGACY_LAYOUT_LEDGER_FILENAME,
        {
            "version": 1,
            "entries": [
                {
                    "plugin_id": "flat_ok",
                    "old_path": str(tmp_path / "old" / "flat_ok"),
                    "new_path": str(exec_root / "flat_ok"),
                    "manifest_sha256": "0" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "gen_ok",
                    "old_path": str(tmp_path / "old" / "gen_ok"),
                    "new_path": str(exec_root / ".g" / "a1b2c3d4" / "gen_ok"),
                    "manifest_sha256": "1" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "nested_reject",
                    "old_path": str(tmp_path / "old" / "nested_reject"),
                    "new_path": str(exec_root / "team" / "nested_reject"),
                    "manifest_sha256": "2" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "bad_gen_id",
                    "old_path": str(tmp_path / "old" / "bad_gen_id"),
                    "new_path": str(exec_root / ".g" / "not-hex8" / "bad_gen_id"),
                    "manifest_sha256": "3" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "upper_gen_id",
                    "old_path": str(tmp_path / "old" / "upper_gen_id"),
                    "new_path": str(exec_root / ".g" / "A1B2C3D4" / "upper_gen_id"),
                    "manifest_sha256": "4" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "gen_too_deep",
                    "old_path": str(tmp_path / "old" / "gen_too_deep"),
                    "new_path": str(exec_root / ".g" / "a1b2c3d4" / "team" / "gen_too_deep"),
                    "manifest_sha256": "5" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "wrong_dir_name",
                    "old_path": str(tmp_path / "old" / "wrong_dir_name"),
                    "new_path": str(exec_root / ".g" / "a1b2c3d4" / "other_name"),
                    "manifest_sha256": "6" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "plugin_id": "outside_root",
                    "old_path": str(tmp_path / "old" / "outside_root"),
                    "new_path": str(other_exec / "outside_root"),
                    "manifest_sha256": "7" * 64,
                    "migrated_at": "2026-01-01T00:00:00Z",
                },
            ],
        },
    )

    result = ensure_imported_or_load(
        store,
        data_root=data_root,
        config_dir=config_dir,
        user_exec_root=exec_root,
    )

    assert result.status == "imported"
    assert store.list_legacy_layout_migrated_ids() == ["flat_ok", "gen_ok"]
