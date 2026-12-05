from __future__ import annotations

import json
from pathlib import Path

import pytest
import utils.config_manager as config_manager_module

from plugin.server.infrastructure import host_state_store as hss
from plugin.server.infrastructure import runtime_overrides as ro

_ORIGINAL_LOAD_FROM_DISK = ro._load_from_disk
_ORIGINAL_SAVE_TO_DISK = ro._save_to_disk


def test_runtime_preferences_do_not_request_unrelated_application_migrations(
    monkeypatch, tmp_path: Path
):
    requests = []

    class Manager:
        def assert_json_config_writable(self, _name):
            return None

    def get_manager(*, migrate=True):
        requests.append(migrate)
        return Manager()

    state_path = tmp_path / hss.HOST_STATE_FILENAME
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    monkeypatch.setattr(config_manager_module, "get_config_manager", get_manager)
    hss.get_host_state_store().reset_cache()

    _ORIGINAL_SAVE_TO_DISK({"alpha": {"auto_start": False}})
    assert _ORIGINAL_LOAD_FROM_DISK() == {"alpha": {"auto_start": False}}
    _ORIGINAL_SAVE_TO_DISK({"beta": True})
    assert _ORIGINAL_LOAD_FROM_DISK() == {"beta": True}
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["plugins"]["beta"]["runtime"]["enabled"] is True
    assert "alpha" not in saved["plugins"]
    assert requests == [False, False]


def test_normal_configuration_consumer_still_migrates_after_runtime_preferences(
    monkeypatch, tmp_path: Path
):
    migrations = []

    class Manager:
        def assert_json_config_writable(self, _name):
            return None

        def __getattr__(self, name):
            if name.startswith("migrate_"):
                return lambda: migrations.append(name)
            raise AttributeError(name)

    state_path = tmp_path / hss.HOST_STATE_FILENAME
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    manager = Manager()
    monkeypatch.setattr(config_manager_module, "_config_manager", manager)
    monkeypatch.setattr(config_manager_module, "_config_manager_migrated", False)
    hss.get_host_state_store().reset_cache()

    _ORIGINAL_SAVE_TO_DISK({"alpha": {"auto_start": False}})
    assert _ORIGINAL_LOAD_FROM_DISK() == {"alpha": {"auto_start": False}}
    assert not migrations
    assert config_manager_module.get_config_manager() is manager
    assert migrations == [
        "migrate_config_files",
        "migrate_default_card_faces",
        "migrate_memory_files",
        "migrate_openclaw_url_port",
        "migrate_renamed_tiers",
        "migrate_retired_model_ids",
        "migrate_legacy_documents_memory",
    ]


@pytest.mark.plugin_unit
def test_runtime_overrides_set_load_clear_roundtrip(_isolate_runtime_overrides):
    assert ro.load_runtime_overrides() == {}

    ro.set_runtime_override("alpha", False)
    ro.set_runtime_override("beta", True)
    assert ro.load_runtime_overrides() == {"alpha": False, "beta": True}
    assert ro.get_runtime_override("alpha") is False
    assert ro.get_runtime_override("beta") is True
    assert ro.get_runtime_override("missing") is None

    ro.clear_runtime_override("alpha")
    assert ro.load_runtime_overrides() == {"beta": True}
    assert ro.get_runtime_override("alpha") is None


@pytest.mark.plugin_unit
def test_runtime_overrides_persist_auto_start_alongside_enabled(_isolate_runtime_overrides):
    ro.set_runtime_override("alpha", True, auto_start=True)

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": True, "auto_start": True},
    }
    assert ro.get_runtime_override("alpha") is True
    assert ro.get_runtime_auto_start_override("alpha") is True

    ro.set_runtime_override("alpha", False, auto_start=False)

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": False, "auto_start": False},
    }
    assert ro.get_runtime_override("alpha") is False
    assert ro.get_runtime_auto_start_override("alpha") is False


@pytest.mark.plugin_unit
def test_runtime_overrides_keep_legacy_boolean_entries_compatible(monkeypatch):
    monkeypatch.setattr(ro, "_load_from_disk", lambda: {"legacy": False})
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("legacy") is False
    assert ro.get_runtime_auto_start_override("legacy") is None


@pytest.mark.plugin_unit
def test_runtime_overrides_set_no_op_when_unchanged(_isolate_runtime_overrides, monkeypatch):
    write_calls: list[dict[str, bool]] = []

    original_save = ro._save_to_disk

    def _spy_save(overrides):
        write_calls.append(dict(overrides))
        original_save(overrides)

    monkeypatch.setattr(ro, "_save_to_disk", _spy_save)
    ro.reset_cache_for_testing()

    ro.set_runtime_override("alpha", False)
    ro.set_runtime_override("alpha", False)  # Same value: do not write again
    ro.set_runtime_override("alpha", True)   # Toggled value: write it

    assert [list(call.items()) for call in write_calls] == [
        [("alpha", False)],
        [("alpha", True)],
    ]


@pytest.mark.plugin_unit
def test_runtime_overrides_ignore_blank_plugin_id(_isolate_runtime_overrides):
    ro.set_runtime_override("", False)
    ro.clear_runtime_override("")
    assert ro.get_runtime_override("") is None
    assert ro.load_runtime_overrides() == {}


@pytest.mark.plugin_unit
def test_coerce_overrides_skips_invalid_entries_and_keeps_valid_entries():
    assert ro._coerce_overrides(
        {
            "good": True,
            "bad_entry": "yes",
            "bad_fields": {"enabled": "yes"},
            "mixed": {"enabled": False, "auto_start": "yes", "legacy": True},
        }
    ) == {
        "good": True,
    }


@pytest.mark.plugin_unit
def test_coerce_overrides_handles_non_mapping():
    with pytest.raises(ro.RuntimeOverrideReadError, match="JSON object"):
        ro._coerce_overrides([1, 2, 3])
    with pytest.raises(ro.RuntimeOverrideReadError, match="JSON object"):
        ro._coerce_overrides(None)


@pytest.mark.plugin_unit
def test_set_runtime_override_holds_cache_lock_during_disk_write(
    _isolate_runtime_overrides, monkeypatch
):
    """Regression: set/clear must serialize the disk write under _cache_lock.

    Releasing the lock before writing lets two concurrent toggles capture
    independent snapshots, then race on `_save_to_disk` order — the second
    write wins and the first toggle's plugin_id silently disappears.
    """
    lock_held_during_save: list[bool] = []
    original_save = ro._save_to_disk

    def _spy(overrides):
        # On a non-reentrant Lock, a non-blocking acquire from the holder thread
        # still returns False — so this is True iff the lock is currently held.
        acquired = ro._cache_lock.acquire(blocking=False)
        lock_held_during_save.append(not acquired)
        if acquired:
            ro._cache_lock.release()
        original_save(overrides)

    monkeypatch.setattr(ro, "_save_to_disk", _spy)
    ro.reset_cache_for_testing()

    ro.set_runtime_override("alpha", False)
    ro.clear_runtime_override("alpha")

    assert lock_held_during_save == [True, True]


@pytest.mark.plugin_unit
def test_runtime_override_read_error_is_not_treated_as_empty_or_cached(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / hss.HOST_STATE_FILENAME
    state_path.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    monkeypatch.setattr(ro, "_load_from_disk", _ORIGINAL_LOAD_FROM_DISK)
    hss.get_host_state_store().reset_cache()
    ro.reset_cache_for_testing()

    with pytest.raises(ro.RuntimeOverrideReadError, match="Failed to load"):
        ro.load_runtime_overrides()

    doc = hss.make_empty_host_state()
    entry = hss.make_default_plugin_entry()
    entry["runtime"]["enabled"] = True
    doc["plugins"]["recovered"] = entry
    state_path.write_text(json.dumps(doc), encoding="utf-8")
    hss.get_host_state_store().refresh_if_changed(force=True)
    ro.reset_cache_for_testing()
    assert ro.load_runtime_overrides() == {"recovered": True}


@pytest.mark.plugin_unit
def test_runtime_override_getters_fall_back_when_file_is_unreadable(monkeypatch):
    monkeypatch.setattr(
        ro,
        "_load_from_disk",
        lambda: (_ for _ in ()).throw(ro.RuntimeOverrideReadError("invalid json")),
    )
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("demo") is None
    assert ro.get_runtime_auto_start_override("demo") is None


@pytest.mark.plugin_unit
def test_tolerated_invalid_entries_cannot_be_silently_overwritten(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / hss.HOST_STATE_FILENAME
    corrupt_payload = json.dumps(
        {
            "schema_version": 1,
            "state_rev": 1,
            "exec_root_scope": "default",
            "permission_switch": {"checks_disabled": False, "updated_at": None},
            "plugins": {
                "invalid": {
                    "install": None,
                    "runtime": {"enabled": "yes", "auto_start": None, "autostart_approved": False},
                    "permissions": hss.make_default_permissions_entry(),
                }
            },
            "vendor_refs": {},
            "pending_gc": [],
            "legacy_layout_migrated_ids": [],
        }
    )
    state_path.write_text(corrupt_payload, encoding="utf-8")
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    monkeypatch.setattr(ro, "_load_from_disk", _ORIGINAL_LOAD_FROM_DISK)
    monkeypatch.setattr(ro, "_save_to_disk", _ORIGINAL_SAVE_TO_DISK)
    hss.get_host_state_store().reset_cache()
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("invalid") is None
    assert ro.get_runtime_auto_start_override("invalid") is None
    with pytest.raises(ro.RuntimeOverridePersistenceError):
        ro.set_runtime_override("valid", False)
    assert state_path.read_text(encoding="utf-8") == corrupt_payload


@pytest.mark.plugin_unit
def test_load_runtime_overrides_returns_independent_nested_snapshot(
    _isolate_runtime_overrides,
):
    ro.set_runtime_override("demo", True, auto_start=True)

    snapshot = ro.load_runtime_overrides()
    assert isinstance(snapshot["demo"], dict)
    snapshot["demo"]["auto_start"] = False

    assert ro.load_runtime_overrides() == {
        "demo": {"enabled": True, "auto_start": True},
    }


@pytest.mark.plugin_unit
def test_migrate_runtime_override_commits_all_source_removals_and_target_update_once(
    _isolate_runtime_overrides,
    monkeypatch,
):
    ro.set_runtime_override("original", False, auto_start=False)
    ro.set_runtime_override("intermediate", False, auto_start=False)
    saved: list[dict[str, ro.RuntimeOverride]] = []
    original_save = ro._save_to_disk

    def _spy_save(overrides):
        saved.append(dict(overrides))
        original_save(overrides)

    monkeypatch.setattr(ro, "_save_to_disk", _spy_save)

    ro.migrate_runtime_override(
        ("original", "intermediate"),
        "renamed",
        True,
        auto_start=True,
    )

    assert saved == [{"renamed": {"enabled": True, "auto_start": True}}]
    assert ro.load_runtime_overrides() == {
        "renamed": {"enabled": True, "auto_start": True},
    }


@pytest.mark.plugin_unit
def test_runtime_override_write_error_does_not_commit_cache(
    _isolate_runtime_overrides,
    monkeypatch,
):
    ro.set_runtime_override("alpha", True, auto_start=True)

    def _fail_save(_overrides):
        raise ro.RuntimeOverrideWriteError("disk full")

    monkeypatch.setattr(ro, "_save_to_disk", _fail_save)

    with pytest.raises(ro.RuntimeOverrideWriteError, match="disk full"):
        ro.set_runtime_override("alpha", False, auto_start=False)

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": True, "auto_start": True},
    }


@pytest.mark.plugin_unit
def test_b17_single_plugin_mutate_preserves_external_host_state_updates(
    monkeypatch, tmp_path: Path
):
    state_path = tmp_path / hss.HOST_STATE_FILENAME
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    monkeypatch.setattr(ro, "_load_from_disk", _ORIGINAL_LOAD_FROM_DISK)
    monkeypatch.setattr(ro, "_save_to_disk", _ORIGINAL_SAVE_TO_DISK)
    hss.get_host_state_store().reset_cache()
    ro.reset_cache_for_testing()

    ro.set_runtime_override("alpha", True)

    # Another writer (or store instance) updates beta & alpha's autostart_approved directly on disk.
    external = hss.HostStateStore(path=state_path)
    def _external_update(draft: dict) -> None:
        alpha = draft["plugins"]["alpha"]
        alpha["runtime"]["autostart_approved"] = True
        beta = hss.make_default_plugin_entry()
        beta["runtime"]["enabled"] = False
        beta["runtime"]["auto_start"] = True
        draft["plugins"]["beta"] = beta

    external.mutate(_external_update)

    # Updating alpha via runtime_overrides must not overwrite beta or alpha.autostart_approved.
    ro.set_runtime_auto_start_override("alpha", False)
    ro.clear_runtime_override("missing_plugin")

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": True, "auto_start": False},
        "beta": {"enabled": False, "auto_start": True},
    }
    final_store = hss.HostStateStore(path=state_path)
    assert final_store.is_autostart_approved("alpha") is True
