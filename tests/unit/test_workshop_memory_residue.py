"""Workshop card restore may replace a UID, never adopt its old memory."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest

from app.memory_server import locale_state, review, routes, runtime
from main_routers import characters_router
from main_routers.characters_router import language_preference, notify
from main_routers.workshop_router import meta, unsubscribe
from tests.unit.test_workshop_main_restart import _fresh_main, _memory, _new_manager
from tests.unit.test_workshop_memory_release import _install_sync, _request
from tests.unit.test_workshop_unsubscribe_theater_cascade import ITEM_ID, _install_unsubscribe
from utils import character_memory, internal_http_client
from utils.config_manager import get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def isolated_tombstones(monkeypatch):
    monkeypatch.setattr(meta, "_session_deleted_names", set())


@pytest.mark.parametrize("other_item, locked", [(False, True), (True, True), (True, False)])
async def test_workshop_restore_after_windows_file_lock(tmp_path, monkeypatch, other_item, locked):
    if locked and os.name != "nt":
        pytest.skip("Windows open handles deny deletion")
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

    def transport(**kwargs):
        return httpx.ASGITransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        monkeypatch.setattr(language_preference, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        old_uid = get_character_uid(manager.load_characters()["猫娘"][name])
        assert await routes._write_new_dialog_locale(name, "ko", None, locale_admission_order=1)
        sidecar = Path(manager.memory_dir) / name / "prompt_locale.json"
        assert sidecar.is_relative_to(tmp_path)
        original = sidecar.read_bytes()

        # Use the test Steam client, but keep all filesystem and Memory operations real.
        tombstone = unsubscribe._write_deleted_character_tombstone
        originals = {
            key: getattr(character_memory, key)
            for key in (
                "begin_character_recent_transaction", "delete_character_memory_storage",
                "finalize_character_recent_delete", "release_character_recent_transaction",
            )
        }
        with monkeypatch.context() as patch, (sidecar.open("rb") if locked else nullcontext()):
            router, steam = _install_unsubscribe(patch, manager, candidate=name)
            patch.setattr(router, "_write_deleted_character_tombstone", tombstone)
            patch.setattr(router, "character_config_mutation_lock", character_memory.character_config_mutation_lock)
            patch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
            patch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
            for attr, original_function in originals.items():
                patch.setattr(character_memory, attr, original_function)
            result = await router.unsubscribe_workshop_item(_request())
            assert steam == [ITEM_ID] and result["status"] == "accepted"
            assert result["cleanup_summary"]["cleaned_characters"] == [name]
            errors = result["cleanup_summary"]["errors"]
            assert [error["stage"] for error in errors] == (["delete_memory"] if locked else [])
        assert review.is_character_publication_held(name)
        assert name in sync._load_deleted_character_names(manager)
        item = sync.get_subscribed_workshop_items.return_value["items"][0]
        if other_item:
            item["publishedFileId"] = str(ITEM_ID + 1)
        restore = await sync.api_sync_single_workshop_character_card(item["publishedFileId"])
        if locked:
            assert restore.status_code == 422
            assert json.loads(restore.body)["memory_conflict_names"] == [name]
            assert review.is_character_publication_held(name)
            assert name not in manager.load_characters()["猫娘"]
            assert name in sync._load_deleted_character_names(manager)
            assert sidecar.read_bytes() == original
        else:
            assert restore["added"] == 1
            assert get_character_uid(manager.load_characters()["猫娘"][name]) != old_uid
            assert not review.is_character_publication_held(name)
            assert name not in sync._load_deleted_character_names(manager)
            assert not sidecar.exists()
            assert (await language_preference.get_character_language_preference(name))["language"] is None


@pytest.mark.parametrize("entry", ["Lan/facts.json", "recent_Lan.json", "semantic_memory_Lan/data"])
async def test_automatic_sync_preserves_orphan_and_adds_only_clean_roles(tmp_path, monkeypatch, entry):
    manager, sync, _ = _install_sync(tmp_path, monkeypatch, ["Lan", "Yu"])
    target = Path(manager.memory_dir) / entry
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"old")
    (Path(manager.memory_dir) / "Yu").mkdir(exist_ok=True)
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", publish)
    result = await sync.sync_workshop_character_cards()
    assert result["added"] == result["skipped"] == 1
    assert set(manager.load_characters()["猫娘"]) == {"Current", "Yu"}
    assert target.read_bytes() == b"old"
    assert publish.await_args.kwargs["resume_derived_task_names"] == ["Yu"]
    assert set(publish.await_args.kwargs["workshop_publication_uids"]) == {"Yu"}
