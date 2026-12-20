"""A delayed locale read must not hydrate a replacement with the old character's preference."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest
from fastapi import HTTPException

from app.memory_server import locale_state, review, routes, runtime
from main_routers import characters_router
from main_routers.characters_router import language_preference, notify
from main_routers.workshop_router import unsubscribe
from tests.unit.test_workshop_main_restart import _fresh_main, _memory, _new_manager
from tests.unit.test_workshop_memory_release import _install_sync, _request
from tests.unit.test_workshop_unsubscribe_theater_cascade import _install_unsubscribe
from utils import character_memory, internal_http_client
from utils.config_manager import get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.mark.parametrize("transition", ["hold", "republished"])
async def test_preference_read_rechecks_publication_after_io(monkeypatch, transition):
    name = "LocaleReader"
    held = set()
    monkeypatch.setattr(review, "_publication_held_derived_task_names", held)
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(review, "_capture_character_admission_generation", lambda _: 0)

    async def delayed_read(*args):
        if transition == "hold":
            held.add(name)
        else:
            # A standalone Memory server can republish without a local
            # generation change and without any outstanding claim by now.
            routes._replace_locale_identity(name)
        return "ja", 1

    monkeypatch.setattr(routes, "_prompt_locale_io", delayed_read)
    with pytest.raises(HTTPException) as error:
        await routes.get_prompt_locale_preference(name)
    assert error.value.status_code == 409
    assert error.value.detail["error_code"] == "language_preference_superseded"


async def test_workshop_replacement_cannot_inherit_cached_language_before_reload(tmp_path, monkeypatch):
    name = "Lan"
    manager, sync, _ = _install_sync(tmp_path, monkeypatch, [name])
    _fresh_main(monkeypatch, sync, manager)
    _memory(monkeypatch, _new_manager(tmp_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    monkeypatch.setattr(locale_state, "_character_locale_admission_orders", {})
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(language_preference, "get_config_manager", lambda: manager)
    monkeypatch.setattr(language_preference, "aload_ui_language_override", AsyncMock(return_value="en"))
    monkeypatch.setattr(sync, "_ugc_sync_lock", character_memory.character_config_mutation_lock)
    fail_reload = False
    delay_read = False
    captured, deliver = asyncio.Event(), asyncio.Event()

    class Transport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            if fail_reload and request.url.path == "/reload":
                raise httpx.ConnectError("synthetic lost reload")
            response = await super().handle_async_request(request)
            if delay_read and request.url.path == "/prompt-locale/" + name and not captured.is_set():
                assert response.status_code == 200
                captured.set()
                await deliver.wait()
            return response

    def transport(**kwargs):
        return Transport(app=runtime.app)

    async def stop_retries():
        tasks = list(unsubscribe._released_derived_task_resume_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with (
        httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as client,
        asyncio.TaskGroup() as group,
    ):
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        monkeypatch.setattr(language_preference, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        old_uid = get_character_uid(manager.load_characters()["猫娘"][name])
        assert await routes._write_new_dialog_locale(name, "ko", None, locale_admission_order=1)
        read = language_preference.get_character_language_preference
        assert (await read(name))["language"] == "ko"
        sidecar = Path(manager.memory_dir) / name / "prompt_locale.json"
        assert sidecar.is_relative_to(tmp_path) and sidecar.is_file()

        def archive_test_locale(_manager, character, **kwargs):
            assert character == name
            sidecar.rename(tmp_path / "retired-locale.json")
            return [sidecar], None

        # One response was produced before deletion but still has not
        # reached Main. It must not survive Main's identity recheck either.
        delay_read = True
        old_read = group.create_task(read(name))
        await asyncio.wait_for(captured.wait(), timeout=5)
        assert not character_memory.character_config_mutation_lock.locked()
        fail_reload = True
        with monkeypatch.context() as patch:
            router, steam = _install_unsubscribe(patch, manager, candidate=name)
            patch.setattr(router, "character_config_mutation_lock", character_memory.character_config_mutation_lock)
            patch.setattr(router, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 3600)
            patch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
            patch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
            patch.setattr(character_memory, "delete_character_memory_storage", archive_test_locale)
            try:
                result = await router.unsubscribe_workshop_item(_request())
                assert result["status"] == "accepted" and len(steam) == 1
                assert result["cleanup_summary"]["cleaned_characters"] == [name]
            finally:
                await stop_retries()

        monkeypatch.setattr(unsubscribe, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 3600)
        try:
            assert (await sync.sync_workshop_character_cards())["added"] == 1
            assert get_character_uid(manager.load_characters()["猫娘"][name]) != old_uid
            assert review.is_character_publication_held(name)
            assert not sidecar.exists()
            deliver.set()
            stale = await asyncio.wait_for(old_read, timeout=5)
            assert stale.status_code == 409
            assert json.loads(stale.body)["error_code"] == "language_preference_superseded"
            # A fresh Main request for the new UID cannot accept the old
            # name-keyed cache while Memory is waiting for its reload.
            blocked = await read(name)
            assert blocked.status_code == 409
            assert json.loads(blocked.body)["error_code"] == "language_preference_superseded"
        finally:
            await stop_retries()

        fail_reload = False
        manager = _new_manager(tmp_path)
        _fresh_main(monkeypatch, sync, manager)
        assert (await sync.sync_workshop_character_cards())["added"] == 0
        assert not review.is_character_publication_held(name)
        fresh = await read(name)
        assert fresh["language"] is None and fresh["effective_language"] == "en"
        assert not sidecar.exists()
        assert await routes._write_new_dialog_locale(name, "ja", None, locale_admission_order=2)
        assert (await read(name))["language"] == "ja"
