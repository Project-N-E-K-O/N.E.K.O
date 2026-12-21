"""Checked and historical local deletes share the chat-sync commit boundary."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from main_routers.characters_router import _temporary_profiles as profiles
from main_routers.characters_router import crud
from main_routers.visit_router import character_hooks
from services.chat_sync.ledger import ChatDomain
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_chat_sync_runtime import OWNER, setup_runtime
from tests.unit.test_temporary_profile_lifecycle import (
    BASE, DELETE, ORIGINAL_TRANSACTION, client, create, lifecycle,  # noqa: F401
)
from utils.config_manager import get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("intent", ["confirmed", "rollback", "name-only"])
async def test_local_delete_tombstones_only_the_committed_owner(tmp_path, lifecycle, monkeypatch, intent):
    app, manager, _, _ = lifecycle
    monkeypatch.setattr(crud, "_delete_catgirl_transaction", ORIGINAL_TRANSACTION)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {})
    remove = AsyncMock()
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: remove)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    runtime, service, _ = setup_runtime(tmp_path)
    notifications = []

    async def on_deleted(config_manager, uid):
        names = (await config_manager.aload_characters())["猫娘"]
        notifications.append((config_manager, uid, "A" in names))
        return await runtime.on_character_deleted(uid)

    monkeypatch.setattr(crud._chat_sync_host, "_on_character_deleted", on_deleted)
    try:
        async with client(app) as editor:
            receipt = await create(editor, "A")
            uid = receipt["expected_character_uid"]
            sibling = (await create(editor, "B"))["expected_character_uid"]
            for owner in (uid, sibling):
                runtime.state.activate(runtime.state.prepare_binding(ChatDomain(OWNER, owner)), owner)
            if intent != "rollback":
                # A saved card no longer belongs to its temporary creator.
                saved = await editor.put(BASE + "/A", json={"档案名": "A", "昵称": "Adopted"})
                assert saved.status_code == 200, saved.text

            path = manager.get_runtime_config_path("characters.json")
            before = path.read_bytes()
            bindings = runtime.state.bindings()
            tombstones = manager.load_character_tombstones_state()
            crud.notify_memory_server_reload.reset_mock()
            wrong = dict(receipt, purpose="confirmed", expected_character_uid=sibling)
            stale = dict(wrong, expected_character_uid="0" * 32)
            rejected = [wrong, stale] if intent == "rollback" else [wrong, stale, receipt]
            for body in rejected:
                refused = await editor.post(DELETE, json=body)
                assert refused.status_code == 409, refused.text
                assert refused.json()["error_code"] == "character_delete_target_changed"
            assert path.read_bytes() == before
            assert manager.load_character_tombstones_state() == tombstones
            assert runtime.state.bindings() == bindings
            assert notifications == []
            character_hooks.begin_retire.assert_not_awaited()
            crud.release_memory_server_character.assert_not_awaited()
            crud.notify_memory_server_reload.assert_not_awaited()
            remove.assert_not_awaited()

            if intent == "name-only":
                response = await editor.delete(BASE + "/A")
            else:
                response = await editor.post(DELETE, json=dict(receipt, purpose=intent))
            assert response.status_code == 200 and response.json()["success"], response.text
            assert notifications == [(manager, uid, False)]
            after = (await manager.aload_characters())["猫娘"]
            assert "A" not in after and get_character_uid(after["B"]) == sibling
            assert uid not in profiles._pending
            binding = runtime.state.binding(uid)
            assert binding["enabled"] == 0 and binding["local_deleted_at"] == runtime.test_clock[0]
            assert not binding["delete_cleanup_pending"]
            assert runtime.state.binding(sibling) == next(row for row in bindings if row["character_uid"] == sibling)
            assert service.requests == []  # Local deletion must not delete the remote copy.
    finally:
        await runtime.close()


async def test_cancelled_rescue_after_config_commit_retires_receipt_and_notifies_sync(lifecycle, monkeypatch):
    app, manager, _, _ = lifecycle
    monkeypatch.setattr(crud, "_delete_catgirl_transaction", ORIGINAL_TRANSACTION)
    uid = "e" * 32
    data = await manager.aload_characters()
    role = {"_reserved": {"character_uid": uid, "character_id": "character_" + "f" * 32}}
    data["猫娘"]["."] = role
    await manager.asave_characters(data)
    profiles.track_placeholder(manager, ".", role)
    remove = AsyncMock(side_effect=asyncio.CancelledError)
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: remove)
    monkeypatch.setattr(crud._chat_sync_host, "_on_character_deleted", notify)
    async with client(app) as editor:
        with pytest.raises(asyncio.CancelledError):
            await editor.post(DELETE, json={"name": ".", "purpose": "confirmed", "expected_character_uid": uid})
    remove.assert_awaited_once_with(".")
    assert "." not in (await manager.aload_characters())["猫娘"]
    assert uid not in profiles._pending
    notify.assert_awaited_once_with(manager, uid)
