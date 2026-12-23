from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import utils.config_manager as config_manager_module
from utils import plugin_host_state

from plugin.server.infrastructure import host_state_store as hss
from plugin.server.infrastructure import runtime_overrides as ro


@pytest.fixture
def host_state_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_path = tmp_path / hss.HOST_STATE_FILENAME
    monkeypatch.setenv(hss.ENV_HOST_STATE_PATH, str(state_path))
    ro.reset_cache_for_testing()
    return state_path


@pytest.mark.parametrize("root_name", ["插件", "2026"])
@pytest.mark.parametrize("case_sensitive", [False, True])
def test_runtime_override_key_survives_move_to_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root_name: str, case_sensitive: bool,
) -> None:
    # Model D:\插件 or D:\2026. Once the flat directory is gone, no
    # ancestor below the drive has a letter the case probe can swap.
    root = tmp_path / "D" / root_name
    flat = root / "demo"
    flat.mkdir(parents=True)
    (flat / "plugin.toml").touch()
    native_probe = plugin_host_state.filesystem_is_case_insensitive

    def probe(path: Path) -> bool:
        if case_sensitive or not path.is_dir() or path == root:
            return False
        return native_probe(path) if os.name == "nt" else True

    monkeypatch.setattr(plugin_host_state, "filesystem_is_case_insensitive", probe)
    before = ro.runtime_override_key("demo", flat / "plugin.toml", conflicting=True)
    assert before == f"demo:source:{plugin_host_state.compute_exec_root_scope(flat)}"
    generation = root / ".g" / "a1b2c3d4" / "demo"
    generation.parent.mkdir(parents=True)
    flat.rename(generation)

    assert ro.runtime_override_key("demo", generation / "plugin.toml", conflicting=True) == before


def test_separating_preferences_preserves_approval_and_newer_explicit_choices(host_state_path, tmp_path):
    from plugin.server.infrastructure.autostart_approvals import is_autostart_approved, mark_autostart_pending

    source = ro.runtime_override_key("demo", tmp_path / "original" / "plugin.toml", conflicting=True)
    other = ro.runtime_override_key("demo", tmp_path / "copy" / "plugin.toml", conflicting=True)
    ro.set_runtime_override("demo", False, auto_start=False, preference_source=source)
    ro.set_runtime_auto_start_override(source, True)
    assert mark_autostart_pending("demo")
    ro.separate_conflicting_preferences("demo", {source, other}, registered_source=other)
    assert ro.get_runtime_override_entry("demo") is None
    assert ro.get_runtime_override_entry(other) is None
    assert ro.get_runtime_override_entry(source) == {"enabled": False, "auto_start": True}
    assert not is_autostart_approved("demo")
    assert is_autostart_approved(source)
    assert str(tmp_path) not in host_state_path.read_text(encoding="utf-8")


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
    ro.reset_cache_for_testing()

    ro.set_runtime_auto_start_override("alpha", False)
    assert ro.load_runtime_overrides() == {"alpha": {"auto_start": False}}
    ro.clear_runtime_override("alpha")
    ro.set_runtime_override("beta", True)
    assert ro.load_runtime_overrides() == {"beta": True}
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["plugins"]["beta"]["runtime"]["enabled"] is True
    assert "alpha" not in saved["plugins"]
    assert requests == [False, False, False]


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
    ro.reset_cache_for_testing()

    ro.set_runtime_auto_start_override("alpha", False)
    assert ro.load_runtime_overrides() == {"alpha": {"auto_start": False}}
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
def test_runtime_overrides_set_load_clear_roundtrip(host_state_path: Path):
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
def test_runtime_overrides_persist_auto_start_alongside_enabled(host_state_path: Path):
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
def test_runtime_overrides_keep_enabled_only_entries_compatible(host_state_path: Path):
    store = hss.HostStateStore(path=host_state_path)

    def _seed(draft: dict) -> None:
        entry = hss.make_default_plugin_entry()
        entry["runtime"]["enabled"] = False
        draft["plugins"]["legacy"] = entry

    store.mutate(_seed)
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("legacy") is False
    assert ro.get_runtime_auto_start_override("legacy") is None


@pytest.mark.plugin_unit
def test_runtime_overrides_set_no_op_when_unchanged(host_state_path: Path):
    ro.set_runtime_override("alpha", False)
    rev_after_first = hss.get_host_state_store().state_rev
    ro.set_runtime_override("alpha", False)  # Same value: do not write again
    assert hss.get_host_state_store().state_rev == rev_after_first
    ro.set_runtime_override("alpha", True)   # Toggled value: write it
    assert hss.get_host_state_store().state_rev == rev_after_first + 1


@pytest.mark.plugin_unit
def test_runtime_overrides_ignore_blank_plugin_id(host_state_path: Path):
    ro.set_runtime_override("", False)
    ro.clear_runtime_override("")
    assert ro.get_runtime_override("") is None
    assert ro.load_runtime_overrides() == {}


@pytest.mark.plugin_unit
def test_set_runtime_override_holds_cache_lock_during_disk_write(
    host_state_path: Path, monkeypatch
):
    """Regression: set/clear must serialize the mutation under _cache_lock."""
    lock_held_during_mutate: list[bool] = []
    original_mutate = hss.HostStateStore.mutate

    def _spy(self, fn, *, skip_if_unchanged=False):
        acquired = ro._cache_lock.acquire(blocking=False)
        lock_held_during_mutate.append(not acquired)
        if acquired:
            ro._cache_lock.release()
        return original_mutate(self, fn, skip_if_unchanged=skip_if_unchanged)

    monkeypatch.setattr(hss.HostStateStore, "mutate", _spy)

    ro.set_runtime_override("alpha", False)
    ro.clear_runtime_override("alpha")

    assert lock_held_during_mutate == [True, True]


@pytest.mark.plugin_unit
def test_runtime_override_read_error_is_not_treated_as_empty_or_cached(
    host_state_path: Path,
):
    host_state_path.write_text("{broken json", encoding="utf-8")
    ro.reset_cache_for_testing()

    with pytest.raises(ro.RuntimeOverrideReadError, match="Failed to load"):
        ro.load_runtime_overrides()

    doc = hss.make_empty_host_state()
    entry = hss.make_default_plugin_entry()
    entry["runtime"]["enabled"] = True
    doc["plugins"]["recovered"] = entry
    host_state_path.write_text(json.dumps(doc), encoding="utf-8")
    ro.reset_cache_for_testing()
    assert ro.load_runtime_overrides() == {"recovered": True}


@pytest.mark.plugin_unit
def test_runtime_override_getters_fall_back_when_file_is_unreadable(host_state_path: Path):
    host_state_path.write_text("{broken json", encoding="utf-8")
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("demo") is None
    assert ro.get_runtime_auto_start_override("demo") is None
    # A display default is safe to read but cannot identify a write target.
    manifest = host_state_path.parent / "demo" / "plugin.toml"
    with pytest.raises(ro.RuntimeOverrideReadError):
        ro.runtime_override_key("demo", manifest, conflicting=False)


@pytest.mark.plugin_unit
def test_tolerated_invalid_entries_cannot_be_silently_overwritten(
    host_state_path: Path,
):
    corrupt_payload = json.dumps(
        {
            "schema_version": 1,
            "state_rev": 1,
            "exec_root_scope": "default",
            "permission_switch": {"checks_disabled": False, "updated_at": None},
            "installs": {},
            "plugins": {
                "invalid": {
                    "runtime": {"enabled": "yes", "auto_start": None, "autostart_gate": "none"},
                    "permissions": hss.make_default_permissions_entry(),
                }
            },
            "vendor_refs": {},
            "pending_gc": [],
            "legacy_layout_migrated_ids": [],
        }
    )
    host_state_path.write_text(corrupt_payload, encoding="utf-8")
    ro.reset_cache_for_testing()

    assert ro.get_runtime_override("invalid") is None
    assert ro.get_runtime_auto_start_override("invalid") is None
    with pytest.raises(ro.RuntimeOverridePersistenceError):
        ro.set_runtime_override("valid", False)
    assert host_state_path.read_text(encoding="utf-8") == corrupt_payload


@pytest.mark.plugin_unit
def test_load_runtime_overrides_returns_independent_nested_snapshot(
    host_state_path: Path,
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
    host_state_path: Path,
):
    ro.set_runtime_override("original", False, auto_start=False)
    ro.set_runtime_override("intermediate", False, auto_start=False)
    rev_before = hss.get_host_state_store().state_rev

    ro.migrate_runtime_override(
        ("original", "intermediate"),
        "renamed",
        True,
        auto_start=True,
    )

    assert hss.get_host_state_store().state_rev == rev_before + 1
    assert ro.load_runtime_overrides() == {
        "renamed": {"enabled": True, "auto_start": True},
    }


@pytest.mark.plugin_unit
def test_runtime_override_write_error_does_not_commit_cache(
    host_state_path: Path,
    monkeypatch,
):
    ro.set_runtime_override("alpha", True, auto_start=True)

    def _fail_mutate(self, *_args, **_kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(hss.HostStateStore, "mutate", _fail_mutate)

        with pytest.raises(ro.RuntimeOverrideWriteError, match="Failed to persist"):
            ro.set_runtime_override("alpha", False, auto_start=False)

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": True, "auto_start": True},
    }


@pytest.mark.plugin_unit
def test_b17_single_plugin_mutate_preserves_external_host_state_updates(
    host_state_path: Path,
):
    ro.set_runtime_override("alpha", True)

    # Another writer (or store instance) updates beta & alpha's autostart_gate directly on disk.
    external = hss.HostStateStore(path=host_state_path)

    def _external_update(draft: dict) -> None:
        alpha = draft["plugins"]["alpha"]
        alpha["runtime"]["autostart_gate"] = "approved"
        beta = hss.make_default_plugin_entry()
        beta["runtime"]["enabled"] = False
        beta["runtime"]["auto_start"] = True
        draft["plugins"]["beta"] = beta

    external.mutate(_external_update)

    # Updating alpha via runtime_overrides must not overwrite beta or alpha.autostart_gate.
    ro.set_runtime_auto_start_override("alpha", False)
    ro.clear_runtime_override("missing_plugin")

    assert ro.load_runtime_overrides() == {
        "alpha": {"enabled": True, "auto_start": False},
        "beta": {"enabled": False, "auto_start": True},
    }
    final_store = hss.HostStateStore(path=host_state_path)
    assert final_store.get_runtime_record("alpha")["autostart_gate"] == "approved"
    assert (final_store.get_runtime_record("alpha", fail_closed=False) or {}).get("autostart_gate") != "pending"
