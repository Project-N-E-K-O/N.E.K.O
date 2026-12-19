"""An old card window must never clear the next owner's recent history."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.memory_server import locale_state, routes, runtime
from main_routers import characters_router
from main_routers.characters_router import language_preference as preference, notify
from main_routers.system_router import _shared as system
from main_routers.workshop_router import meta, unsubscribe
from tests.unit.test_workshop_main_restart import _fresh_main, _memory, _new_manager
from tests.unit.test_workshop_memory_release import _install_sync, _request
from tests.unit.test_workshop_unsubscribe_theater_cascade import ITEM_ID, _install_unsubscribe
from utils import character_memory, internal_http_client
from utils.config_manager import get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
URL = "/api/characters/character/Lan/language-preference"


@pytest.fixture
def card_window(monkeypatch):
    app = FastAPI()
    app.include_router(preference.router)
    monkeypatch.setattr(system, "AUTOSTART_CSRF_TOKEN", "test-token")
    monkeypatch.setattr(meta, "_session_deleted_names", set())
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost:48911",
        headers={"Origin": "http://localhost:48911", "X-CSRF-Token": "test-token"},
    )


def _assert_conflict(response):
    assert response.status_code == 409
    assert response.json()["error_code"] == "language_preference_superseded"


@pytest.mark.parametrize("uid", [None, "", " ", "F" * 32, 42, []])
async def test_explicit_bad_uid_never_falls_back_to_name(card_window, monkeypatch, uid):
    apply = AsyncMock()
    monkeypatch.setattr(preference, "apply_character_language_preference", apply)
    async with card_window:
        _assert_conflict(await card_window.put(URL, json={"language": "ja", "character_uid": uid}))
    apply.assert_not_awaited()


@pytest.mark.parametrize("same_owner", [True, False])
async def test_legacy_put_rechecks_uid_even_when_recent_generation_is_unchanged(
    tmp_path, monkeypatch, card_window, same_owner,
):
    manager, _, _ = _install_sync(tmp_path, monkeypatch, ["Lan"])
    data = manager.load_characters()
    data["猫娘"]["Lan"] = {"_reserved": {"character_uid": "a" * 32}}
    await manager.asave_characters(data)
    monkeypatch.setattr(preference, "get_config_manager", lambda: manager)
    monkeypatch.setattr(preference, "get_session_manager", dict)
    persist = AsyncMock(return_value={"success": True, "language": "ja", "changed": False})
    monkeypatch.setattr(preference, "_request_memory_prompt_locale", persist)
    ready = asyncio.Event()
    capture = preference._queued_write_identity

    async def observed(name):
        snapshot = await capture(name)
        ready.set()
        return snapshot

    monkeypatch.setattr(preference, "_queued_write_identity", observed)
    async with card_window:
        async with character_memory.character_config_mutation_lock:
            pending = asyncio.create_task(card_window.put(URL, json={"language": "ja"}))
            await asyncio.wait_for(ready.wait(), 5)
            if not same_owner:
                data["猫娘"]["Lan"]["_reserved"]["character_uid"] = "b" * 32
                await manager.asave_characters(data)
        response = await pending
    if same_owner:
        assert response.status_code == 200
        assert response.json()["character_uid"] == "a" * 32
        persist.assert_awaited_once_with("PUT", "Lan", language="ja")
    else:
        _assert_conflict(response)
        persist.assert_not_awaited()


async def test_queued_put_cannot_clear_new_workshop_card(tmp_path, monkeypatch, card_window):
    """Queue a replacement then an old window's PUT during a real Memory release."""
    manager, sync, _ = _install_sync(tmp_path, monkeypatch, ["Lan"])
    _fresh_main(monkeypatch, sync, manager)
    _memory(monkeypatch, _new_manager(tmp_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    monkeypatch.setattr(locale_state, "_character_locale_admission_orders", {})
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(preference, "get_config_manager", lambda: manager)
    monkeypatch.setattr(preference, "get_session_manager", dict)
    monkeypatch.setattr(preference, "aload_ui_language_override", AsyncMock(return_value="en"))
    lock = character_memory.character_config_mutation_lock
    monkeypatch.setattr(sync, "_ugc_sync_lock", lock)

    def transport(**kwargs):
        return httpx.ASGITransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as memory, card_window:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: memory)
        monkeypatch.setattr(preference, "get_internal_http_client", lambda: memory)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        old_uid = get_character_uid(manager.load_characters()["猫娘"]["Lan"])
        assert await routes._write_new_dialog_locale("Lan", "ko", None, locale_admission_order=1)
        first = (await card_window.get(URL)).json()
        assert old_uid and first["character_uid"] == old_uid and first["language"] == "ko"
        recent = Path(manager.memory_dir) / "Lan" / "recent.json"
        assert recent.is_relative_to(tmp_path)
        greeting = [{"role": "assistant", "content": "new card greeting"}]

        async def initialize():
            assert get_character_uid(manager.load_characters()["猫娘"]["Lan"]) != old_uid
            recent.parent.mkdir(parents=True, exist_ok=True)
            recent.write_text(json.dumps(greeting), encoding="utf-8")

        released, resume, adding, writing = (asyncio.Event() for _ in range(4))

        async def pause_release(*args, **kwargs):
            ok = await notify.release_memory_server_character(*args, **kwargs)
            released.set()
            await resume.wait()
            return ok

        async def subscriptions():
            adding.set()
            return {"success": True, "items": [
                {"publishedFileId": str(ITEM_ID + 1), "installedFolder": str(tmp_path / "subscription")},
            ]}

        validate = preference._validate_local_mutation_request

        def observe_put(*args, **kwargs):
            result = validate(*args, **kwargs)
            writing.set()
            return result

        # Keep real tombstones, file transactions and HTTP notification. Only
        # the Steam SDK, startup services and the new greeting are stand-ins.
        tombstone = unsubscribe._write_deleted_character_tombstone
        originals = {
            key: getattr(character_memory, key)
            for key in (
                "begin_character_recent_transaction", "delete_character_memory_storage",
                "finalize_character_recent_delete", "release_character_recent_transaction",
            )
        }
        with monkeypatch.context() as patch:
            router, steam = _install_unsubscribe(patch, manager, candidate="Lan")
            for attr, original in originals.items():
                patch.setattr(character_memory, attr, original)
            patch.setattr(router, "_write_deleted_character_tombstone", tombstone)
            patch.setattr(router, "character_config_mutation_lock", lock)
            patch.setattr(characters_router, "release_memory_server_character", pause_release)
            patch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
            patch.setattr(sync, "get_initialize_character_data", lambda: initialize)
            patch.setattr(sync, "get_subscribed_workshop_items", subscriptions)
            patch.setattr(preference, "_validate_local_mutation_request", observe_put)
            async with asyncio.TaskGroup() as group:
                remove = group.create_task(router.unsubscribe_workshop_item(_request()))
                try:
                    await asyncio.wait_for(released.wait(), 5)
                    add = group.create_task(sync.api_sync_single_workshop_character_card(str(ITEM_ID + 1)))
                    await asyncio.wait_for(adding.wait(), 5)
                    save = group.create_task(card_window.put(URL, json={"language": "ja"}))
                    await asyncio.wait_for(writing.wait(), 5)
                    assert lock.locked() and get_character_uid(manager.load_characters()["猫娘"]["Lan"]) == old_uid
                finally:
                    resume.set()
            assert remove.result()["cleanup_summary"]["cleaned_characters"] == ["Lan"]
            assert steam == [ITEM_ID] and add.result()["added"] == 1
            _assert_conflict(save.result())

        # A newer page can send the ID it saw even after the lock is free.
        for retry in (False, True):
            response = await card_window.put(URL, json={
                "language": "ja", "character_uid": old_uid, "retry_cleanup_only": retry,
            })
            _assert_conflict(response)
        current = (await card_window.get(URL)).json()
        assert current["character_uid"] != old_uid and current["language"] is None
        assert json.loads(recent.read_text(encoding="utf-8")) == greeting
        assert not recent.with_name("prompt_locale.json").exists()
        valid = await card_window.put(URL, json={"language": "ko", "character_uid": current["character_uid"]})
        assert valid.status_code == 200 and valid.json()["character_uid"] == current["character_uid"]


async def test_lock_handoff_cannot_let_an_old_window_write_the_next_uid(tmp_path, monkeypatch, card_window):
    # asyncio.Lock.locked() can be false while the previous owner has
    # already woken a waiter and the waiter is entitled to acquire first.
    manager, _, _ = _install_sync(tmp_path, monkeypatch, ["Lan"])
    data = manager.load_characters()
    data["猫娘"]["Lan"] = {"_reserved": {"character_uid": "a" * 32}}
    await manager.asave_characters(data)
    monkeypatch.setattr(preference, "get_config_manager", lambda: manager)
    monkeypatch.setattr(preference, "get_session_manager", dict)
    persist = AsyncMock(return_value={"success": True, "language": "ja", "changed": False})
    monkeypatch.setattr(preference, "_request_memory_prompt_locale", persist)
    lock = character_memory.character_config_mutation_lock

    async def replace():
        async with lock:
            data["猫娘"]["Lan"]["_reserved"]["character_uid"] = "b" * 32
            await manager.asave_characters(data)

    async with card_window:
        async with lock:
            replacing = asyncio.create_task(replace())
            await asyncio.sleep(0)
        assert not lock.locked() and not replacing.done()
        response = await card_window.put(URL, json={"language": "ja"})
        await replacing
    _assert_conflict(response)
    persist.assert_not_awaited()


async def test_legacy_card_without_uid_is_writable_only_when_identity_is_uncontested(
    tmp_path, monkeypatch, card_window,
):
    manager, _, _ = _install_sync(tmp_path, monkeypatch, ["Lan"])
    data = manager.load_characters()
    data["猫娘"]["Lan"] = {"昵称": "Lan"}
    await manager.asave_characters(data)
    assert not get_character_uid(manager.load_characters()["猫娘"]["Lan"])
    monkeypatch.setattr(preference, "get_config_manager", lambda: manager)
    monkeypatch.setattr(preference, "get_session_manager", dict)
    persist = AsyncMock(return_value={"success": True, "language": "ja", "changed": False})
    monkeypatch.setattr(preference, "_request_memory_prompt_locale", persist)
    async with card_window:
        async with character_memory.character_config_mutation_lock:
            _assert_conflict(await asyncio.wait_for(card_window.put(URL, json={"language": "ja"}), 5))
        persist.assert_not_awaited()
        allowed = await card_window.put(URL, json={"language": "ja"})
        assert allowed.status_code == 200
        assert "character_uid" not in allowed.json()
        persist.assert_awaited_once_with("PUT", "Lan", language="ja")
