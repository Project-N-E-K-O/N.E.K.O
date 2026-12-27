"""Synthetic first-run settings, before the main server loads work choices."""

import json

import pytest

from utils.config_manager import ConfigManager
from utils.conversation_settings_constants import FIRST_WORK_MARKER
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


@pytest.mark.parametrize("choice", [True, False])
def test_first_work_default_is_not_user_content(tmp_path, monkeypatch, choice):
    from utils.cloudsave_runtime.legacy_migration import runtime_root_has_user_content

    manager = fresh_manager(tmp_path, monkeypatch)
    manager.migrate_config_files()
    assert not runtime_root_has_user_content(manager.app_docs_dir, config_manager=manager)

    settings = manager.config_dir / "user_preferences.json"
    settings.write_text(json.dumps([{
        "model_path": GLOBAL_CONVERSATION_KEY, "companionHobbies": choice,
    }]), encoding="utf-8")
    assert runtime_root_has_user_content(manager.app_docs_dir, config_manager=manager)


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
    assert not (manager.config_dir / "user_preferences.json").exists()
    marker = manager.config_dir / FIRST_WORK_MARKER
    assert marker.read_bytes() == b""
    marker.unlink()
    manager.migrate_config_files()
    assert not marker.exists()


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
    assert not (manager.config_dir / FIRST_WORK_MARKER).exists()
    if evidence in ("existing_settings", "missing_key", "project_pref"):
        assert setting.read_text(encoding="utf-8") == old
    else:
        assert not setting.exists()


@pytest.mark.asyncio
async def test_concurrent_setting_always_wins(tmp_path, monkeypatch):
    from main_logic.role_runtime.install_work import selected
    from utils import preferences
    from utils.config_manager import migrations

    manager = fresh_manager(tmp_path, monkeypatch)
    initial = migrations._seed_first_work
    old = [{"model_path": GLOBAL_CONVERSATION_KEY, "companionHobbies": False}]
    setting = manager.config_dir / "user_preferences.json"

    def changed_before_publish(directory):
        setting.write_text(json.dumps(old), encoding="utf-8")
        initial(directory)

    monkeypatch.setattr(migrations, "_seed_first_work", changed_before_publish)
    manager.migrate_config_files()
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(setting))
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(setting))
    assert not await selected("hobbies")
    assert json.loads(setting.read_bytes()) == old


@pytest.mark.parametrize("switch", ["NEKO_ROLE_RUNTIME", "NEKO_HOBBIES"])
def test_disabled_first_boot_does_not_seed_later(tmp_path, monkeypatch, switch):
    manager = fresh_manager(tmp_path, monkeypatch)
    monkeypatch.setenv(switch, "0")
    manager.migrate_config_files()
    monkeypatch.setenv(switch, "1")
    manager.migrate_config_files()
    assert not (manager.config_dir / "user_preferences.json").exists()
    assert not (manager.config_dir / FIRST_WORK_MARKER).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [
    "new", "legacy", "off", "off_env", "opt_in", "reopen", "model_only", "old_after_setup",
    "empty_after_setup", "off_after_setup", "no_links",
])
async def test_first_work_uses_the_original_choice(tmp_path, monkeypatch, profile):
    from types import SimpleNamespace

    from main_logic.hobby_ledger import HobbyLedger
    from main_logic.role_runtime import runtime
    from tests.unit.test_installed_work import _say
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    path = config.config_dir / "user_preferences.json"
    if profile in ("legacy", "off", "off_env", "opt_in"):
        path.parent.mkdir(parents=True)
        entry = {"model_path": GLOBAL_CONVERSATION_KEY, "focusModeEnabled": True}
        if profile in ("off", "off_env"):
            entry["companionHobbies"] = False
        path.write_text(json.dumps([entry]), encoding="utf-8")
        if profile in ("off_env", "opt_in"):
            monkeypatch.setenv("NEKO_HOBBIES", "1")
    if profile == "no_links":
        import os
        from unittest.mock import Mock

        with monkeypatch.context() as fs:
            fs.setattr(os, "link", Mock(side_effect=OSError("hard links unsupported")))
            config.migrate_config_files()
    else:
        config.migrate_config_files()
    if profile in ("reopen", "model_only", "old_after_setup", "empty_after_setup", "off_after_setup"):
        if profile != "reopen":
            entry = {"model_path": GLOBAL_CONVERSATION_KEY}
            if profile == "model_only":
                entry["model_path"] = "example"
            if profile == "old_after_setup":
                entry["companionFocus"] = True
            if profile == "off_after_setup":
                entry["companionHobbies"] = False
                monkeypatch.setenv("NEKO_HOBBIES", "1")
            path.write_text(json.dumps([entry]), encoding="utf-8")
        config.migrate_config_files()
    before = path.read_bytes() if path.exists() else None
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(path))
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    if profile in ("new", "reopen", "model_only", "no_links"):
        assert preferences.load_global_conversation_settings(strict=True) == {}
    manager = SimpleNamespace(
        lanlan_name="a", character_basic_config={"a": {"_reserved": {"character_uid": "a" * 32}}},
        _config_manager=config,
    )
    owner = runtime.get_runtime(manager)
    try:
        studio = owner.component("life")
        now = 0
        studio.desk.clock = lambda: now
        _say(owner, "/neko work")
        await studio.settle()
        assert not owner.component("work").timer.timer_in_use()
        expected = profile in ("new", "opt_in", "reopen", "no_links", "model_only")
        assert (studio.work is not None) == expected
        assert HobbyLedger(*studio.identity, create=False).path.exists() == expected
        if profile == "new":
            original = studio.work
            first = _say(owner, "/neko desk")
            await studio.settle()
            assert json.loads(first())["title"] == original.title
            now = 30
            _say(owner, "/neko leisure")
            await studio.settle()
            now = 330
            _say(owner, "/neko work")
            await studio.settle()
            resumed = _say(owner, "/neko desk")
            await studio.settle()
            assert json.loads(resumed())["title"] == original.title
            assert studio.work.id == original.id and studio.work.seconds == 30
            assert studio.pending_seconds() == 0 and not studio.desk.timer.timer_in_use()
    finally:
        await owner.aclose()
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [
    "fresh", "model_only", "legacy", "old_after_setup", "on", "off", "runtime_off", "process_off",
    "ui_first", "flags_first", "invalid_hobby_with_language",
])
async def test_first_global_save_keeps_the_work_choice_after_reopen(tmp_path, monkeypatch, profile):
    from types import SimpleNamespace

    from main_logic.role_runtime import runtime
    from tests.unit.test_installed_work import _say
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    path = config.config_dir / "user_preferences.json"
    if profile == "legacy":
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps([{"model_path": GLOBAL_CONVERSATION_KEY}]), encoding="utf-8")
    config.migrate_config_files()
    if profile != "legacy":
        assert not path.exists()
    if profile in ("model_only", "old_after_setup"):
        model = "example" if profile == "model_only" else GLOBAL_CONVERSATION_KEY
        path.write_text(json.dumps([{"model_path": model}]), encoding="utf-8")
    monkeypatch.setattr(preferences, "_config_manager", config)
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    if profile in ("ui_first", "flags_first"):
        before = preferences.load_global_conversation_settings_snapshot()
        assert before.revision == 0 and "companionHobbies" not in before.settings
        if profile == "ui_first":
            assert preferences.save_ui_language_override("ja")
        else:
            assert preferences.save_global_entry_flags({"exampleLocalFlag": False})
        seeded = preferences.load_global_conversation_settings_snapshot()
        assert seeded.settings["companionHobbies"] is True
        stale = preferences.save_global_conversation_settings_versioned(
            {"companionHobbies": False}, expected_revision=before.revision,
        )
        assert stale.conflict and not stale.success
        assert stale.snapshot == seeded and seeded.revision == 1
    patch = {"userLanguage": "zh-CN"}
    if profile in ("on", "off"):
        patch["companionHobbies"] = profile == "on"
    elif profile == "invalid_hobby_with_language":
        patch["companionHobbies"] = "invalid"
    with monkeypatch.context() as saved:
        if profile == "runtime_off":
            saved.setenv("NEKO_ROLE_RUNTIME", "0")
        if profile in ("process_off", "on"):
            saved.setenv("NEKO_HOBBIES", "0")
        result = preferences.save_global_conversation_settings_versioned(patch)
    assert result.success
    assert result.snapshot.revision == (2 if profile in ("ui_first", "flags_first") else 1)
    expected = profile in ("fresh", "model_only", "on", "ui_first", "flags_first", "invalid_hobby_with_language")
    drafts = []
    for _ in range(2):
        config.migrate_config_files()
        manager = SimpleNamespace(
            lanlan_name="a", character_basic_config={"a": {"_reserved": {"character_uid": "a" * 32}}},
            _config_manager=config,
        )
        owner = runtime.get_runtime(manager)
        try:
            studio = owner.component("life")
            _say(owner, "/neko work")
            await studio.settle()
            drafts.append(studio.work.id if studio.work else None)
        finally:
            await owner.aclose()
    assert [bool(draft) for draft in drafts] == [expected, expected]
    assert drafts[0] == drafts[1]
    stored = preferences.load_global_conversation_settings(strict=True)
    assert stored == result.snapshot.settings
    assert stored["userLanguage"] == "zh-CN"
    assert stored.get("companionHobbies") is (
        None if profile in ("legacy", "old_after_setup", "runtime_off", "process_off") else expected
    )


def test_rejected_or_empty_first_save_does_not_materialize_a_default(tmp_path, monkeypatch):
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    config.migrate_config_files()
    path = config.config_dir / "user_preferences.json"
    monkeypatch.setattr(preferences, "_config_manager", config)
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    save = preferences.save_global_conversation_settings_versioned
    assert save({"userLanguage": "zh-CN"}, expected_revision=1).conflict
    assert preferences.save_ui_language_override(None)
    assert preferences.save_global_entry_flags({})
    assert preferences.save_global_entry_flags({"exampleLocalFlag": None})
    for patch in ({}, {"companionHobbies": "invalid"}, {"userLanguage": 1}):
        assert not path.exists()
        assert save(patch).snapshot.settings == {}
    assert not path.exists()
    assert save({"userLanguage": "zh-CN"}).snapshot.settings["companionHobbies"] is True
    assert save({"companionHobbies": False}).snapshot.settings["companionHobbies"] is False
    assert save({"userLanguage": "en"}).snapshot.settings["companionHobbies"] is False


@pytest.mark.parametrize("profile", ["unmarked", "NEKO_ROLE_RUNTIME", "NEKO_HOBBIES"])
def test_empty_save_without_a_work_default_keeps_the_ordinary_revision(tmp_path, monkeypatch, profile):
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    if profile == "unmarked":
        config.memory_dir.mkdir(parents=True)
        (config.memory_dir / "existing").touch()
    config.migrate_config_files()
    assert (config.config_dir / FIRST_WORK_MARKER).exists() == (profile != "unmarked")
    if profile != "unmarked":
        monkeypatch.setenv(profile, "0")
    path = config.config_dir / "user_preferences.json"
    monkeypatch.setattr(preferences, "_config_manager", config)
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    result = preferences.save_global_conversation_settings_versioned({})
    assert result.success and result.snapshot.revision == 1
    assert path.is_file() and preferences.load_global_conversation_settings(strict=True) == {}


@pytest.mark.parametrize("initial", [None, {}, {"companionHobbies": False}, {"companionHobbies": True}])
def test_mixed_first_writes_preserve_the_original_choice_and_revision(tmp_path, monkeypatch, initial):
    from utils import preferences

    config = fresh_manager(tmp_path, monkeypatch)
    config.migrate_config_files()
    path = config.config_dir / "user_preferences.json"
    monkeypatch.setattr(preferences, "_config_manager", config)
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    if initial is not None:
        path.write_text(json.dumps([{"model_path": GLOBAL_CONVERSATION_KEY, **initial}]), encoding="utf-8")
    assert preferences.save_global_entry_flags({"exampleLocalFlag": False})
    assert preferences.save_ui_language_override("ja")
    expected = True if initial is None else initial.get("companionHobbies")
    flags = preferences.load_global_entry_flags()
    assert flags.get("companionHobbies") is expected
    assert flags["exampleLocalFlag"] is False and flags["uiLanguage"] == "ja"
    save = preferences.save_global_conversation_settings_versioned
    revision = 1 if initial is None else 0
    assert preferences.load_global_conversation_settings_snapshot().revision == revision
    saved = save({"userLanguage": "en"}, expected_revision=revision)
    assert saved.success and saved.snapshot.revision == revision + 1
    unchanged = save({"userLanguage": "en"}, expected_revision=revision + 1)
    assert unchanged.success and unchanged.snapshot == saved.snapshot
    assert preferences.save_ui_language_override(None)
    assert preferences.save_global_entry_flags({"exampleLocalFlag": None})
    flags = preferences.load_global_entry_flags()
    assert "exampleLocalFlag" not in flags and "uiLanguage" not in flags
    assert flags.get("companionHobbies") is expected
    assert preferences.load_global_conversation_settings_snapshot().revision == revision + 1
    assert sum(row.get("model_path") == GLOBAL_CONVERSATION_KEY for row in json.loads(path.read_bytes())) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["new", "existing", "enabled", "disabled", "runtime_off"])
async def test_default_runtime_work_and_timer_respect_profile_choices(tmp_path, monkeypatch, profile):
    from types import SimpleNamespace

    from main_logic.hobby_ledger import HobbyLedger
    from main_logic.role_runtime import runtime
    from tests.unit.test_installed_work import _say
    from utils import preferences

    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    if profile == "runtime_off":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    config = fresh_manager(tmp_path, monkeypatch)
    path = config.config_dir / "user_preferences.json"
    if profile in ("existing", "enabled", "disabled"):
        path.parent.mkdir(parents=True)
        choice = {"model_path": GLOBAL_CONVERSATION_KEY}
        if profile != "existing":
            choice.update(companionHobbies=profile == "enabled", companionFocus=profile == "enabled")
        path.write_text(json.dumps([choice]), encoding="utf-8")
    before = path.read_bytes() if path.exists() else None
    config.migrate_config_files()
    monkeypatch.setattr(preferences, "_get_active_preferences_path", lambda: str(path))
    monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(path))
    manager = SimpleNamespace(
        lanlan_name="a", character_basic_config={"a": {"_reserved": {"character_uid": "a" * 32}}},
        _config_manager=config,
    )
    owner = runtime.get_runtime(manager)
    if profile == "runtime_off":
        assert owner is None
        assert not (config.config_dir / FIRST_WORK_MARKER).exists()
        assert not path.exists()
        return
    try:
        desk, studio = owner.component("work"), owner.component("life")
        _say(owner, "/neko work")
        await studio.settle()
        assert desk.mode == "work" and not desk.timer.timer_in_use()
        draft = studio.work
        expected = profile in ("new", "enabled")
        assert (draft is not None) == expected
        assert HobbyLedger(*studio.identity, create=False).path.exists() == expected
        for mode in ("leisure", "game"):
            _say(owner, "/neko " + mode)
            await studio.settle()
            assert desk.mode == mode
        timer = _say(owner, "/neko focus")
        await desk._pending
        await studio.settle()
        if profile == "disabled":
            assert json.loads(timer())["timer_request"] == "not_started"
            assert desk.mode == "game" and not desk.timer.timer_in_use()
        else:
            assert json.loads(timer())["timer_request"] == "running"
            assert desk.mode == "work" and desk.timer.timer_in_use()
        if draft is not None:
            assert studio.work.id == draft.id
    finally:
        await owner.aclose()
    assert (path.read_bytes() if path.exists() else None) == before
