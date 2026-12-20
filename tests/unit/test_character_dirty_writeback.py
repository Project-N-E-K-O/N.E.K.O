"""A failed character migration may retry only against its original disk input."""

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx2 as httpx
import pytest
from fastapi import FastAPI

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


@pytest.fixture
def legacy_api(registry, monkeypatch):
    """Run the real roster and checked delete routes, stopping at the delete transaction."""
    from main_routers.characters_router import crud
    from main_routers.visit_router import character_hooks

    manager, path, pending = registry
    # A normal GET can retry after the backoff, but must stay read-only here
    # until the file changes or a matching confirmation explicitly retries.
    monkeypatch.setattr(manager, "_characters_dirty_retry_at", float("inf"))
    app = FastAPI()
    app.include_router(crud.router)
    monkeypatch.setattr(crud, "character_config_mutation_lock", type(crud.character_config_mutation_lock)())
    monkeypatch.setattr(crud, "get_config_manager", lambda: manager)
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    acquire = Mock(return_value=[])
    visit = AsyncMock(return_value=None)
    delete = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(crud, "_acquire_character_mutation_barriers", acquire)
    monkeypatch.setattr(crud, "_release_character_mutation_barriers", Mock())
    monkeypatch.setattr(character_hooks, "begin_retire", visit)
    monkeypatch.setattr(crud, "_delete_catgirl_transaction", delete)
    return SimpleNamespace(
        client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test"),
        manager=manager, path=path, pending=pending, acquire=acquire, visit=visit, delete=delete,
    )


async def _legacy_card(client, language="zh-CN"):
    response = await client.get("/api/characters", params={"language": language})
    assert response.status_code == 200
    role = response.json()["猫娘"]["Legacy"]
    assert not get_reserved(role, "character_uid")
    return role


def _confirmation(role):
    revision = get_reserved(role, "delete_revision")
    assert isinstance(revision, str) and revision
    return {
        "name": "Legacy", "purpose": "confirmed",
        "expected_character_id": get_reserved(role, "character_id"),
        "expected_character_revision": revision,
    }


def _assert_refused(api, response, before):
    assert response.status_code == 409
    assert response.json()["error_code"] == "character_delete_target_changed"
    assert api.path.read_bytes() == before
    api.acquire.assert_not_called()
    api.visit.assert_not_awaited()
    api.delete.assert_not_awaited()


_CHECKED_DELETE = "/api/characters/catgirl/delete-checked"


@pytest.mark.asyncio
async def test_checked_delete_requires_the_shown_revision_before_retrying_a_pending_id(legacy_api):
    api = legacy_api
    before = api.path.read_bytes()
    async with api.client as client:
        shown = await _legacy_card(client)
        identity = {"name": "Legacy", "purpose": "confirmed", "expected_character_id": api.pending}
        with patch.object(api.manager, "save_characters", wraps=api.manager.save_characters) as save:
            _assert_refused(api, await client.post(_CHECKED_DELETE, json=identity), before)
            confirmed = _confirmation(shown)
            assert confirmed["expected_character_id"] == api.pending
            revision = confirmed["expected_character_revision"]
            stale = dict(confirmed, expected_character_revision=("1" if revision[0] == "0" else "0") + revision[1:])
            _assert_refused(api, await client.post(_CHECKED_DELETE, json=stale), before)
            save.assert_not_called()
            response = await client.post(_CHECKED_DELETE, json=confirmed)
            assert response.status_code == 200 and response.json()["success"]
            save.assert_called_once()
    api.delete.assert_awaited_once()
    assert b"delete_revision" not in api.path.read_bytes()
    assert get_reserved(json.loads(api.path.read_bytes())["猫娘"]["Legacy"], "character_id") == api.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", ["Legacy", "Lan"])
async def test_checked_delete_after_another_window_persists_the_pending_id(legacy_api, edited):
    api = legacy_api
    async with api.client as client:
        old = _confirmation(await _legacy_card(client))
        assert old["expected_character_id"] == api.pending
        raw = json.loads(api.path.read_bytes())
        raw["猫娘"][edited]["nickname"] = "replacement"
        api.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        # An ordinary roster read persists the original ID, even when the
        # same name now points at different contents. The ID alone is stale.
        refreshed = _confirmation(await _legacy_card(client))
        assert refreshed["expected_character_id"] == api.pending
        before = api.path.read_bytes()
        assert get_reserved(json.loads(before)["猫娘"]["Legacy"], "character_id") == api.pending
        assert b"delete_revision" not in before
        response = await client.post(_CHECKED_DELETE, json=old)
        if edited == "Legacy":
            assert old["expected_character_revision"] != refreshed["expected_character_revision"]
            _assert_refused(api, response, before)
            response = await client.post(_CHECKED_DELETE, json=refreshed)
        else:
            assert old == refreshed
        assert response.status_code == 200 and response.json()["success"]
        api.delete.assert_awaited_once()
        target = api.delete.await_args.args[1]["猫娘"]["Legacy"]
        assert target["nickname"] == ("replacement" if edited == "Legacy" else "before")
        assert get_reserved(target, "delete_revision") is None


@pytest.mark.asyncio
async def test_legacy_delete_revision_is_issued_before_persona_translation(legacy_api, monkeypatch):
    async def translate(data, *_args, **_kwargs):
        return {**data, "nickname": "translated"}

    monkeypatch.setattr("utils.language_utils.get_translation_service", lambda _: SimpleNamespace(translate_dict=translate))
    async with legacy_api.client as client:
        original = await _legacy_card(client)
        translated = await _legacy_card(client, "en")
        assert original["nickname"] == "before" and translated["nickname"] == "translated"
        assert _confirmation(original) == _confirmation(translated)
        response = await client.post(_CHECKED_DELETE, json=_confirmation(translated))
        assert response.status_code == 200
        legacy_api.delete.assert_awaited_once()
