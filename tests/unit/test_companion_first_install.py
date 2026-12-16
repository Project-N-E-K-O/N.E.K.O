"""Synthetic first-run settings, before the main server loads work choices."""

import json

import pytest

from utils.config_manager import ConfigManager
from utils.preferences_sanitize import GLOBAL_CONVERSATION_KEY


pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def enable_runtime(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    monkeypatch.delenv("NEKO_FOCUS_TIMER", raising=False)


def fresh_manager(tmp_path, monkeypatch):
    """Use only the fixture's profile and bundled template, never the host's roots."""
    manager = ConfigManager.__new__(ConfigManager)
    manager.docs_dir = tmp_path
    root = tmp_path / "profile"
    manager.app_docs_dir = manager.anchor_root = manager.committed_selected_root = root
    manager.config_dir = root / "config"
    manager.memory_dir = root / "memory"
    manager.project_config_dir = tmp_path / "project" / "config"
    manager.project_memory_dir = tmp_path / "project" / "memory" / "store"
    manager._isolated_runtime = True
    manager._verbose = False
    manager._readable_docs_dir = None
    manager.recovery_committed_root_unavailable = False
    template = manager.project_config_dir / "characters" / "zh-CN.json"
    template.parent.mkdir(parents=True)
    template.write_text('{"catgirl":{"Lan":{}}}', encoding="utf-8")
    monkeypatch.setattr(manager, "_get_localized_characters_source", lambda: template)
    monkeypatch.setattr(manager, "get_legacy_app_root_candidates", lambda: [])
    return manager


def _launcher_layout(manager):
    from utils.cloudsave_runtime.bootstrap import build_default_cloudsave_manifest

    assert manager.ensure_cloudsave_structure()
    manager.local_state_dir.mkdir(exist_ok=True)
    state = dict(manager.build_default_root_state(), last_migration_result="no_legacy_root_found")
    manager.root_state_path.write_text(json.dumps(state), encoding="utf-8")
    manager.cloudsave_local_state_path.write_text("{}", encoding="utf-8")
    (manager.local_state_dir / "cloud_apply.lock").touch()
    manager.character_tombstones_state_path.write_text(
        json.dumps(manager.build_default_character_tombstones_state()), encoding="utf-8",
    )
    manager.cloudsave_manifest_path.write_text(json.dumps(build_default_cloudsave_manifest()), encoding="utf-8")
    logs = manager.app_docs_dir / "logs"
    logs.mkdir()
    (logs / "startup.log").touch()


@pytest.mark.parametrize("layout", ["empty", "directories", "launcher"])
def test_only_seed_a_new_profile_once(tmp_path, monkeypatch, layout):
    manager = fresh_manager(tmp_path, monkeypatch)
    if layout == "directories":
        manager.memory_dir.mkdir(parents=True)
        manager.config_dir.mkdir()
        manager.project_memory_dir.mkdir(parents=True)
        (manager.project_memory_dir / ".gitkeep").touch()
    if layout == "launcher":
        _launcher_layout(manager)
    manager.migrate_config_files()
    setting = manager.config_dir / "user_preferences.json"
    assert json.loads(setting.read_bytes()) == [{"model_path": GLOBAL_CONVERSATION_KEY, "companionHobbies": True}]
    setting.unlink()
    manager.migrate_config_files()
    assert not setting.exists()


@pytest.mark.parametrize("evidence", [
    "existing_settings", "missing_key", "project_pref", "history", "work", "prior_boot", "unknown_state",
    "legacy", "snapshot", "exported", "broken_manifest", "restored", "no_template",
])
def test_do_not_seed_an_existing_or_uncertain_profile(tmp_path, monkeypatch, evidence):
    manager = fresh_manager(tmp_path, monkeypatch)
    _launcher_layout(manager)
    setting = manager.config_dir / "user_preferences.json"
    old = '[{"model_path": "__global_conversation__", "companionHobbies": false}]'
    if evidence in ("existing_settings", "missing_key"):
        manager.config_dir.mkdir()
        if evidence == "missing_key":
            old = '[{"model_path": "__global_conversation__"}]'
        setting.write_text(old, encoding="utf-8")
    elif evidence == "project_pref":
        (manager.project_config_dir / setting.name).write_text(old, encoding="utf-8")
    elif evidence == "history":
        manager.memory_dir.mkdir()
        (manager.memory_dir / "old").touch()
    elif evidence == "work":
        (manager.app_docs_dir / "works.sqlite").touch()
    elif evidence == "prior_boot":
        state = json.loads(manager.root_state_path.read_bytes())
        state["last_successful_boot_at"] = "2026-12-10T13:00:00Z"
        manager.root_state_path.write_text(json.dumps(state), encoding="utf-8")
    elif evidence == "unknown_state":
        (manager.local_state_dir / "old.json").touch()
    elif evidence == "legacy":
        prior = tmp_path / "legacy"
        prior.mkdir()
        (prior / "config").mkdir()
        monkeypatch.setattr(manager, "get_legacy_app_root_candidates", lambda: [prior])
    elif evidence == "snapshot":
        (manager.cloudsave_profiles_dir / "old.json").touch()
    elif evidence == "exported":
        manifest = json.loads(manager.cloudsave_manifest_path.read_bytes())
        manifest["sequence_number"] = 1
        manager.cloudsave_manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif evidence == "broken_manifest":
        manager.cloudsave_manifest_path.write_text("{}", encoding="utf-8")
    elif evidence == "restored":
        manager.recovery_committed_root_unavailable = True
    elif evidence == "no_template":
        monkeypatch.setattr(manager, "_get_localized_characters_source", lambda: None)
    manager.migrate_config_files()
    if evidence in ("existing_settings", "missing_key", "project_pref"):
        assert setting.read_text(encoding="utf-8") == old
    else:
        assert not setting.exists()


def test_concurrent_setting_always_wins(tmp_path, monkeypatch):
    from utils.config_manager import migrations

    manager = fresh_manager(tmp_path, monkeypatch)
    initial = migrations.publish_without_replacing
    old = [{"model_path": GLOBAL_CONVERSATION_KEY, "companionHobbies": False}]

    def changed_before_publish(source, dest):
        dest.write_text(json.dumps(old), encoding="utf-8")
        initial(source, dest)

    monkeypatch.setattr(migrations, "publish_without_replacing", changed_before_publish)
    manager.migrate_config_files()
    assert json.loads((manager.config_dir / "user_preferences.json").read_bytes()) == old
    assert sorted(p.name for p in manager.config_dir.iterdir()) == ["characters.json", "user_preferences.json"]


@pytest.mark.parametrize("switch", ["NEKO_ROLE_RUNTIME", "NEKO_HOBBIES"])
def test_disabled_first_boot_does_not_seed_later(tmp_path, monkeypatch, switch):
    manager = fresh_manager(tmp_path, monkeypatch)
    monkeypatch.setenv(switch, "0")
    manager.migrate_config_files()
    monkeypatch.setenv(switch, "1")
    manager.migrate_config_files()
    assert not (manager.config_dir / "user_preferences.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["new", "legacy", "off", "off_env", "opt_in"])
async def test_first_work_uses_the_original_choice(tmp_path, monkeypatch, profile):
    from types import SimpleNamespace

    from main_logic.hobby_ledger import HobbyLedger
    from main_logic.role_runtime import runtime
    from tests.unit.test_installed_work import _say
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    path = config.config_dir / "user_preferences.json"
    if profile != "new":
        path.parent.mkdir(parents=True)
        entry = {"model_path": GLOBAL_CONVERSATION_KEY, "focusModeEnabled": True}
        if profile in ("off", "off_env"):
            entry["companionHobbies"] = False
        path.write_text(json.dumps([entry]), encoding="utf-8")
        if profile in ("off_env", "opt_in"):
            monkeypatch.setenv("NEKO_HOBBIES", "1")
    config.migrate_config_files()
    before = path.read_bytes() if path.exists() else None
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(path))
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    manager = SimpleNamespace(
        lanlan_name="a", lanlan_basic_config={"a": {"_reserved": {"character_uid": "a" * 32}}},
        _config_manager=config,
    )
    owner = runtime.get_runtime(manager)
    try:
        studio = owner.component("life")
        _say(owner, "/neko work")
        await studio.settle()
        assert not owner.component("work").timer.timer_in_use()
        expected = profile in ("new", "opt_in")
        assert (studio.work is not None) == expected
        assert HobbyLedger(*studio.identity, create=False).path.exists() == expected
    finally:
        await owner.aclose()
    assert (path.read_bytes() if path.exists() else None) == before
