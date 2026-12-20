"""A failed character migration may retry only against its original disk input."""

import json
import os
from unittest.mock import patch

import pytest

from tests.unit.test_character_uid import _make_config_manager
from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
from utils.config_manager import get_reserved

pytestmark = pytest.mark.unit


@pytest.fixture
def registry(tmp_path):
    manager = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(manager)
    path = manager.get_runtime_config_path("characters.json")
    assert path.is_relative_to(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    roles = {
        "Current": {"_reserved": {"character_id": "character_" + "1" * 32}},
        "Legacy": {"nickname": "before"},
        "Lan": {
            "nickname": "friend",
            "_reserved": {"character_uid": "a" * 32, "character_id": "character_" + "2" * 32},
        },
    }
    path.write_text(json.dumps({"当前猫娘": "Current", "猫娘": roles}, ensure_ascii=False), encoding="utf-8")
    with patch.object(manager, "save_characters", side_effect=PermissionError("temporary fence")):
        first = manager.load_characters()
    assert manager._characters_dirty
    return manager, path, get_reserved(first["猫娘"]["Legacy"], "character_id")


def _replace_in_same_tick(path, old, new):
    before = path.stat()
    original = path.read_bytes()
    assert original.count(old) == 1 and len(old) == len(new)
    rewritten = original.replace(old, new)
    path.write_bytes(rewritten)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    return rewritten


@pytest.mark.parametrize("authoritative", [True, False])
@pytest.mark.parametrize("old,new", [(b"a" * 32, b"b" * 32), (b"friend", b"edited")])
def test_dirty_retry_preserves_same_signature_external_changes(registry, authoritative, old, new):
    manager, path, pending = registry
    _replace_in_same_tick(path, old, new)
    if not authoritative:
        manager._characters_dirty_retry_at = 0
    result = manager.load_characters(require_authoritative=authoritative)
    assert new in path.read_bytes()
    assert json.loads(path.read_bytes()) == result
    assert get_reserved(result["猫娘"]["Legacy"], "character_id") == pending
    assert not manager._characters_dirty


def test_pending_id_can_retry_before_backoff_only_for_its_own_card(registry):
    manager, path, pending = registry
    before = path.read_bytes()
    with patch.object(manager, "save_characters", wraps=manager.save_characters) as save:
        assert not manager.retry_pending_character_id("Lan", pending)
        assert not manager.retry_pending_character_id("Legacy", "character_" + "0" * 32)
        assert not manager.retry_pending_character_id("Missing", pending)
        assert not manager.retry_pending_character_id("Current", "character_" + "1" * 32)
        assert manager.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"] == pending
        save.assert_not_called()
        assert path.read_bytes() == before
        assert manager.retry_pending_character_id("Legacy", pending)
        assert not manager.retry_pending_character_id("Legacy", pending)
        save.assert_called_once()
    assert not manager._characters_dirty
    assert get_reserved(json.loads(path.read_bytes())["猫娘"]["Legacy"], "character_id") == pending


@pytest.mark.parametrize("old,new", [(b"before", b"newone"), (b"friend", b"edited")])
def test_pending_retry_refuses_changed_disk_without_running_migration(registry, old, new):
    manager, path, pending = registry
    rewritten = _replace_in_same_tick(path, old, new)
    with patch.object(manager, "save_characters") as save:
        assert not manager.retry_pending_character_id("Legacy", pending)
        save.assert_not_called()
    assert manager._characters_dirty
    assert path.read_bytes() == rewritten


def test_reused_id_after_a_changed_source_is_not_a_fresh_confirmation(registry):
    manager, path, pending = registry
    rewritten = _replace_in_same_tick(path, b"before", b"newone")
    with patch.object(manager, "save_characters", side_effect=PermissionError("still fenced")):
        manager.load_characters(require_authoritative=False)
        manager._characters_dirty_retry_at = 0
        reloaded = manager.load_characters()
    assert reloaded["猫娘"]["Legacy"]["nickname"] == "newone"
    assert get_reserved(reloaded["猫娘"]["Legacy"], "character_id") == pending
    with patch.object(manager, "save_characters") as save:
        assert not manager.retry_pending_character_id("Legacy", pending)
        save.assert_not_called()
    assert path.read_bytes() == rewritten


def test_rejected_write_keeps_pending_identity_for_a_later_retry(registry):
    manager, path, pending = registry
    before = path.read_bytes()
    with patch.object(manager, "save_characters", side_effect=PermissionError("still fenced")):
        with pytest.raises(PermissionError):
            manager.retry_pending_character_id("Legacy", pending)
    assert manager._characters_dirty and path.read_bytes() == before
    assert manager.retry_pending_character_id("Legacy", pending)
    assert get_reserved(json.loads(path.read_bytes())["猫娘"]["Legacy"], "character_id") == pending


@pytest.mark.parametrize("change", ["duplicate", "uid", "missing"])
def test_pending_retry_requires_the_live_cache_to_still_have_one_owner(registry, change):
    manager, path, pending = registry
    before = path.read_bytes()
    with manager._characters_cache_lock:
        roles = manager._characters_cache["猫娘"]
        if change == "duplicate":
            roles["Current"]["_reserved"]["character_id"] = pending
        elif change == "uid":
            roles["Legacy"]["_reserved"]["character_uid"] = "b" * 32
        else:
            del roles["Legacy"]
    with patch.object(manager, "save_characters") as save:
        assert not manager.retry_pending_character_id("Legacy", pending)
        save.assert_not_called()
    assert path.read_bytes() == before


@pytest.mark.parametrize("external_selection", [False, True])
def test_dirty_current_repair_rechecks_the_persisted_selection(registry, external_selection):
    manager, path, pending = registry
    assert manager.retry_pending_character_id("Legacy", pending)
    data = json.loads(path.read_bytes())
    data["当前猫娘"] = "Off"
    manager.save_characters(data)
    with patch.object(manager, "save_characters", side_effect=PermissionError("selection temporarily fenced")):
        manager.get_character_data()
    assert manager._characters_dirty
    if external_selection:
        _replace_in_same_tick(path, b'"Off"', b'"Lan"')
    result = manager.load_characters(require_authoritative=True)
    assert result["当前猫娘"] == ("Lan" if external_selection else "Current")
    assert json.loads(path.read_bytes()) == result
