"""Exercise temporary creation, adoption and deletion through real in-process HTTP routes."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_routers.characters_router import _temporary_profiles as profiles
from main_routers.characters_router import crud
from main_routers.visit_router import character_hooks
from tests.unit.test_character_uid import _backfilled_manager
from utils.config_manager import get_character_uid, set_reserved

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
BASE = "/api/characters/catgirl"
DELETE = BASE + "/delete-checked"
ORIGINAL_TRANSACTION = crud._delete_catgirl_transaction


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    manager, path = _backfilled_manager(tmp_path, {"Current": {}})
    assert path.is_relative_to(tmp_path)
    app = FastAPI()
    app.include_router(crud.router)
    lock = type(crud.character_config_mutation_lock)()
    monkeypatch.setattr(crud, "character_config_mutation_lock", lock)
    monkeypatch.setattr(profiles, "_pending", {})
    monkeypatch.setattr(crud, "get_config_manager", lambda: manager)
    monkeypatch.setattr(crud, "_get_new_catgirl_default_voice_id", lambda: "voice")
    monkeypatch.setattr(crud, "_mark_new_character_greeting_pending_safe", AsyncMock(return_value=(True, None)))
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "_visit_name_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(crud, "_available_character_name", lambda cm, roster, name: name)
    init = AsyncMock()
    monkeypatch.setattr(crud, "get_init_one_catgirl", lambda: init)
    monkeypatch.setattr(crud, "_refresh_catgirl_context_after_profile_change",
                        AsyncMock(return_value={"session_restarted": False}))

    async def publish(cm, characters, *_names):
        assert cm is manager and lock.locked()
        await cm.asave_characters(characters)
        return False

    monkeypatch.setattr(crud, "asave_characters_with_recent_activation", publish)
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud, "_acquire_character_mutation_barriers", Mock(return_value=[]))
    monkeypatch.setattr(crud, "_release_character_mutation_barriers", Mock())
    monkeypatch.setattr(character_hooks, "begin_retire", AsyncMock(return_value=None))
    delete = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(crud, "_delete_catgirl_transaction", delete)
    return app, manager, init, delete


def client(app):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def create(session, name, *, temporary=True, **data):
    headers = {"X-Neko-Temporary-Profile": "1"} if temporary else {}
    response = await session.post(BASE, headers=headers, json={"档案名": name, **data})
    assert response.status_code == 200, response.text
    return {"name": name, "purpose": "rollback", "expected_character_uid": response.json()["character_uid"]}


@pytest.mark.parametrize("save", ["same", "different", "response-lost", "completed-before-refresh"])
async def test_later_card_editor_adopts_one_of_several_pending_profiles(lifecycle, save):
    app, manager, init, delete = lifecycle
    async with client(app) as creator, client(app) as editor:
        first, second, third = [await create(creator, key) for key in "ABC"]
        entered, release = asyncio.Event(), asyncio.Event()

        async def refresh(*args, **kwargs):
            entered.set()
            await release.wait()

        if save == "response-lost":
            init.side_effect = RuntimeError("runtime refresh failed")
        if save == "completed-before-refresh":
            init.side_effect = refresh
        body = {"档案名": "A"}
        if save == "different":
            body["昵称"] = "Saved"
        task = asyncio.create_task(editor.put(BASE + "/A", json=body))
        if save == "completed-before-refresh":
            try:
                await asyncio.wait_for(entered.wait(), 4)
                result = await creator.post(DELETE, json=first)
                assert result.status_code == 409
            finally:
                release.set()
                await task
        response = await task
        assert response.status_code == (500 if save == "response-lost" else 200), response.text
        role = (await manager.aload_characters())["猫娘"]["A"]
        assert get_character_uid(role) == first["expected_character_uid"]
        if save == "different":
            assert role["昵称"] == "Saved"
        assert (await creator.post(DELETE, json=first)).status_code == 409
        delete.assert_not_awaited()
        for receipt in (third, second):
            assert (await creator.post(DELETE, json=receipt)).status_code == 200
        assert [call.args[2] for call in delete.await_args_list] == ["C", "B"]
        # Manual confirmation can still delete an adopted role.
        assert (await editor.post(DELETE, json={**first, "purpose": "confirmed"})).status_code == 200
        assert delete.await_args.args[2] == "A"


@pytest.mark.parametrize("case", ["normal", "populated", "restart", "changed", "evicted"])
async def test_rollback_requires_a_live_unchanged_placeholder(lifecycle, monkeypatch, case):
    app, manager, _, delete = lifecycle
    async with client(app) as session:
        data = {"昵称": "not empty"} if case == "populated" else {}
        first = await create(session, "A", temporary=case != "normal", **data)
        if case == "restart":
            profiles._pending.clear()
        if case == "evicted":
            monkeypatch.setattr(profiles, "_MAX_PENDING", 1)
            await create(session, "B")
        if case == "changed":
            saved = await manager.aload_characters()
            saved["猫娘"]["A"]["昵称"] = "Changed"
            await manager.asave_characters(saved)
        assert (await session.post(DELETE, json=first)).status_code == 409
        delete.assert_not_awaited()


async def test_profile_update_and_cleanup_do_not_follow_a_reused_name(lifecycle):
    app, manager, _, delete = lifecycle
    async with client(app) as session:
        receipt = await create(session, "A")
        params = {"expected_character_uid": receipt["expected_character_uid"]}
        saved = await manager.aload_characters()
        saved["猫娘"]["A"]["_reserved"]["character_uid"] = "e" * 32
        await manager.asave_characters(saved)
        url = BASE + "/A/profile/checked"
        for query in ({}, params, {"expected_character_uid": ["e" * 32, "e" * 32]}):
            response = await session.put(url, params=query, json={"昵称": "Wrong"})
            assert response.status_code == 409
        assert (await session.post(DELETE, json=receipt)).status_code == 409
        assert "昵称" not in (await manager.aload_characters())["猫娘"]["A"]
        delete.assert_not_awaited()


async def test_checked_save_disables_rollback_and_never_writes_control_fields(lifecycle):
    app, manager, _, delete = lifecycle
    async with client(app) as session:
        receipt = await create(session, "A")
        response = await session.put(
            BASE + "/A/profile/checked", params={"expected_character_uid": receipt["expected_character_uid"]},
            json={"档案名": "A", "昵称": "Saved"},
        )
        assert response.status_code == 200
        role = (await manager.aload_characters())["猫娘"]["A"]
        assert role["昵称"] == "Saved" and "expected_character_uid" not in role
        assert (await session.post(DELETE, json=receipt)).status_code == 409
        delete.assert_not_awaited()


@pytest.mark.parametrize("different", [False, True])
async def test_adopted_card_cannot_be_overwritten_with_a_stale_creation_receipt(lifecycle, different):
    app, manager, _, _ = lifecycle
    async with client(app) as creator, client(app) as editor:
        first = await create(creator, "A")
        await create(creator, "B")
        await create(creator, "C")
        body = {"档案名": "A"}
        if different:
            body["昵称"] = "Saved"
        assert (await editor.put(BASE + "/A", json=body)).status_code == 200
        before = await manager.aload_characters()
        response = await creator.put(
            BASE + "/A/profile/checked", params={"expected_character_uid": first["expected_character_uid"]},
            json={"档案名": "A", "昵称": "Stale"},
        )
        assert response.status_code == 409
        assert await manager.aload_characters() == before


async def test_model_selection_protects_the_role_but_allows_completing_its_empty_profile(lifecycle):
    app, manager, _, delete = lifecycle
    async with client(app) as session:
        receipt = await create(session, "A")
        async with crud.character_config_mutation_lock:
            roster = await manager.aload_characters()
            role = roster["猫娘"]["A"]
            profiles.protect_model_selection(role)
            role["_reserved"]["avatar"] = {"model_type": "live3d"}
            await manager.asave_characters(roster)
        assert (await session.post(DELETE, json=receipt)).status_code == 409
        delete.assert_not_awaited()
        response = await session.put(
            BASE + "/A/profile/checked", params={"expected_character_uid": receipt["expected_character_uid"]},
            json={"昵称": "Completed"},
        )
        assert response.status_code == 200
        current = (await manager.aload_characters())["猫娘"]["A"]
        assert current["昵称"] == "Completed"
        assert current["_reserved"]["avatar"]["model_type"] == "live3d"


async def test_failed_numeric_preflight_can_retry_only_until_a_confirmed_delete(lifecycle, monkeypatch, tmp_path):
    app, _, _, delete = lifecycle
    monkeypatch.setattr(crud, "assert_cloudsave_writable", Mock())
    monkeypatch.setattr(crud, "theater_root", lambda _: tmp_path)
    monkeypatch.setattr(crud, "chat_avatar_directory", lambda _: tmp_path)
    collect = AsyncMock(side_effect=OSError("archive busy"))
    monkeypatch.setattr(crud, "collect_numeric_v2_character_purge", collect)
    async with client(app) as session:
        receipt = await create(session, "A")
        delete.side_effect = ORIGINAL_TRANSACTION
        failed = await session.post(DELETE, json=receipt)
        assert failed.status_code == 500 and failed.json()["success"] is False
        collect.assert_awaited_once()
        def commit(_manager, characters, name):
            crud._observe_character_delete_commit(characters["猫娘"][name])
            return {"success": True}

        delete.side_effect = commit
        assert (await session.post(DELETE, json=receipt)).status_code == 200
        # The transaction spy still leaves the same UID on disk.
        assert (await session.post(DELETE, json=receipt)).status_code == 409
        assert delete.await_count == 2


@pytest.mark.parametrize("legacy", [True, False])
async def test_only_a_saved_legacy_role_refreshes_the_delete_confirmation(lifecycle, legacy):
    app, manager, _, delete = lifecycle
    async with client(app) as editor:
        await create(editor, "A", temporary=False)
        if legacy:
            registry = await manager.aload_characters()
            registry["猫娘"]["A"]["_reserved"].pop("character_uid")
            await manager.asave_characters(registry)

        async def selected():
            response = await editor.get("/api/characters", params={"language": "zh-CN"})
            return response.json()["猫娘"]["A"]["_reserved"]

        before = await selected()
        response = await editor.put(BASE + "/A", json={"昵称": "Edited"})
        assert response.status_code == 200
        if not legacy:
            assert "delete_snapshot" not in response.json()
            return
        after = await selected()
        snapshot = response.json()["delete_snapshot"]
        assert snapshot == {
            "character_id": before["character_id"],
            "previous_revision": before["delete_revision"],
            "delete_revision": after["delete_revision"],
        }
        assert snapshot["previous_revision"] != snapshot["delete_revision"]
        body = {"name": "A", "purpose": "confirmed", "expected_character_id": snapshot["character_id"]}
        stale = await editor.post(DELETE, json={**body, "expected_character_revision": before["delete_revision"]})
        assert stale.status_code == 409
        delete.assert_not_awaited()
        fresh = await editor.post(DELETE, json={**body, "expected_character_revision": snapshot["delete_revision"]})
        assert fresh.status_code == 200
        delete.assert_awaited_once()


@pytest.mark.parametrize("legacy", [True, False], ids=["local-id", "uid"])
async def test_editor_save_chain_keeps_delete_confirmation_current(lifecycle, monkeypatch, legacy):
    from main_routers.characters_router import live2d_models, voice_registry

    app, manager, init, delete = lifecycle
    for module in (voice_registry, live2d_models):
        monkeypatch.setattr(module, "get_config_manager", lambda: manager)
        monkeypatch.setattr(module, "character_config_mutation_lock", crud.character_config_mutation_lock)
        monkeypatch.setattr(module, "get_init_one_catgirl", lambda: init)
    monkeypatch.setattr(voice_registry, "get_session_manager", lambda: {})
    monkeypatch.setattr(manager, "validate_voice_id", lambda value: value == "new-voice")

    async with client(app) as editor:
        created = await create(editor, "A", temporary=False)
        registry = await manager.aload_characters()
        role = registry["猫娘"]["A"]
        if legacy:
            role["_reserved"].pop("character_uid")
        set_reserved(role, "avatar", "model_type", "live2d")
        await manager.asave_characters(registry)

        async def selected():
            response = await editor.get("/api/characters", params={"language": "zh-CN"})
            assert response.status_code == 200
            return response.json()["猫娘"]["A"]["_reserved"]

        current = await selected()
        confirmation = {**created, "purpose": "confirmed"}
        if legacy:
            confirmation = {
                "name": "A",
                "purpose": "confirmed",
                "expected_character_id": current["character_id"],
                "expected_character_revision": current["delete_revision"],
            }

        for method, path, payload in (
            ("PUT", "/A", {"昵称": "Edited"}),
            ("PUT", "/voice_id/A", {"voice_id": "new-voice"}),
            ("POST", "/A/unregister_voice", None),
            ("PUT", "/l2d/A", {"live2d_idle_animation": "motions/wait.motion3.json"}),
        ):
            response = await editor.request(method, BASE + path, json=payload)
            assert response.status_code == 200, path
            saved = response.json()
            assert saved["success"], path
            if path != "/A":
                assert saved["idle_animation_updated" if path == "/l2d/A" else "voice_id_changed"], path
            current = await selected()
            if not legacy:
                assert "delete_snapshot" not in saved
                assert current["character_uid"] == confirmation["expected_character_uid"]
                continue
            receipt = saved.get("delete_snapshot")
            assert receipt == {
                "character_id": confirmation["expected_character_id"],
                "previous_revision": confirmation["expected_character_revision"],
                "delete_revision": current["delete_revision"],
            }, path
            assert current["character_id"] == receipt["character_id"]
            assert (await editor.post(DELETE, json=confirmation)).status_code == 409
            delete.assert_not_awaited()
            confirmation["expected_character_revision"] = receipt["delete_revision"]

        assert (await editor.post(DELETE, json=confirmation)).status_code == 200
        delete.assert_awaited_once()


async def test_committed_cancellation_cannot_rearm_placeholder_cleanup(lifecycle):
    app, _, _, delete = lifecycle

    def cancel_after_commit(_manager, characters, name):
        crud._observe_character_delete_commit(characters["猫娘"][name])
        raise asyncio.CancelledError

    async with client(app) as session:
        receipt = await create(session, "A")
        delete.side_effect = cancel_after_commit
        with pytest.raises(asyncio.CancelledError):
            await crud._delete_catgirl_by_name("A", receipt["expected_character_uid"], rollback=True)
        assert (await session.post(DELETE, json=receipt)).status_code == 409
        delete.assert_awaited_once()


async def test_checked_endpoint_never_falls_back_to_an_unconditional_request(lifecycle):
    app, _, _, delete = lifecycle
    async with client(app) as session:
        receipt = await create(session, "A")
        for fields in (
            {"purpose": "confirmed"}, {"expected_character_uid": receipt["expected_character_uid"]},
            {"purpose": "rollback", "expected_character_id": "character_" + "a" * 32},
            {**receipt, "purpose": "unexpected"}, {**receipt, "expected_character_uid": None},
        ):
            assert (await session.post(DELETE, json={"name": "A", **fields})).status_code == 409
        assert (await session.post(BASE + "/delete", json=receipt)).status_code == 409
        delete.assert_not_awaited()
    # A backend predating the checked routes must never hit a name-only handler.
    legacy = FastAPI()
    legacy.router.routes.extend(route for route in crud.router.routes if "checked" not in getattr(route, "path", ""))
    async with client(legacy) as session:
        for name in ("A", ".", "voice_id"):
            request = {**receipt, "name": name}
            assert (await session.post(DELETE, json=request)).status_code in (404, 405)
        result = await session.put(BASE + "/voice_id/profile/checked", json={"档案名": "voice_id"})
        assert result.status_code in (404, 405)
        delete.assert_not_awaited()
        assert (await session.post(BASE + "/delete", json={"name": "A"})).status_code == 200
        delete.assert_awaited_once()
