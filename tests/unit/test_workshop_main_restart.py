"""Main can restart on its own while a standalone Memory server keeps its holds."""

import asyncio
from collections import OrderedDict
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app.memory_server import external_import_routes, outbox_infra, review, runtime
from main_routers import characters_router, shared_state
from main_routers.characters_router import notify
from main_routers.workshop_router import unsubscribe
from memory import facts
from tests.unit.test_character_uid import _make_config_manager, bootstrap_local_cloudsave_environment
from tests.unit.test_memory_reload_shared_state import _patch_reload_surroundings
from tests.unit.test_workshop_memory_release import _install_sync, _request
from tests.unit.test_workshop_unsubscribe_theater_cascade import ITEM_ID, _install_unsubscribe
from utils import config_manager, internal_http_client, recent_file
from utils.config_manager import get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

NAME = "Lan"


def _new_manager(directory):
    manager = _make_config_manager(directory)
    bootstrap_local_cloudsave_environment(manager)
    return manager


def _fresh_main(monkeypatch, sync, manager):
    # Only Main restarts. Re-activating the same set of paths from the initial
    # counter reproduces a collision without picking a platform-specific ID.
    monkeypatch.setattr(recent_file, "_GENERATIONS", {})
    monkeypatch.setattr(recent_file, "_NEXT_GENERATION", 1)
    monkeypatch.setattr(recent_file, "_DELETED", set())
    monkeypatch.setattr(recent_file, "_REDIRECTS", {})
    monkeypatch.setattr(sync, "get_config_manager", lambda: manager)
    monkeypatch.setattr(sync, "_acknowledged_publications", {})
    monkeypatch.setattr(shared_state, "get_config_manager", lambda: manager)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: manager)
    monkeypatch.setattr(unsubscribe, "_released_derived_task_resume_tasks", {})


def _memory(monkeypatch, manager):
    reconcile = review.reconcile_character_derived_task_admission
    _patch_reload_surroundings(monkeypatch)
    monkeypatch.setattr(review, "reconcile_character_derived_task_admission", reconcile)
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    monkeypatch.setattr(outbox_infra, "_schedule_resumed_outbox_replay", Mock())
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(runtime, "_config_manager", manager)
    monkeypatch.setattr(runtime, "_construct_time_indexed_memory", lambda _recent: None)
    monkeypatch.setattr(facts, "get_config_manager", lambda: manager)
    monkeypatch.setattr(external_import_routes, "_IMPORT_PROGRESS", {})


async def _import(client, uid, text):
    # Reproduce a delayed, already-bound wire request. MEMORY.md needs no LLM.
    return await client.post("/internal/memory/import_external_markdown", json={
        "character_name": NAME, "target_identity": uid, "source_format": "openclaw",
        "imported_files": ["MEMORY.md"],
        "candidates": [{"target": "facts", "source_file": "MEMORY.md", "text": text}],
    })


@pytest.mark.parametrize("mode", ["same-generation-new-uid", "new-generation", "exit-before-retry"])
async def test_workshop_new_identity_recovers_across_main_only_restart(tmp_path, monkeypatch, mode):
    lost = mode == "exit-before-retry"
    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    _fresh_main(monkeypatch, sync, main)
    _memory(monkeypatch, _new_manager(tmp_path))
    offline = False
    release_generations = []

    class MemoryTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            if request.url.path == "/reload" and offline:
                raise httpx.ConnectError("Main lost the publication request")
            if request.url.path == "/release_character/" + NAME:
                release_generations.append(int(request.url.params["derived_task_claim_generation"]))
            return await super().handle_async_request(request)

    def transport(**kwargs):
        return MemoryTransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        old_uid = get_character_uid(main.load_characters()["猫娘"][NAME])
        assert old_uid
        # Preserve real Main release/reload and Memory's task registry. Only the
        # subscription, physical cleanup and launch-time services are simulated.
        with monkeypatch.context() as patch:
            router, steam = _install_unsubscribe(patch, main, candidate=NAME)
            patch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
            patch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
            result = await router.unsubscribe_workshop_item(_request())
            assert result["cleanup_summary"]["cleaned_characters"] == [NAME]
            assert steam == [ITEM_ID]
        assert review.is_character_publication_held(NAME)
        assert len(release_generations) == 1

        if lost:
            # The new UID was persisted but its activation could not reach
            # Memory. Exiting Main loses the in-memory retry task as well.
            offline = True
            monkeypatch.setattr(unsubscribe, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 3600)
            try:
                assert (await sync.sync_workshop_character_cards())["added"] == 1
            finally:
                pending = list(unsubscribe._released_derived_task_resume_tasks.values())
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            assert pending and review.is_character_publication_held(NAME)
            offline = False

        restarted = _new_manager(tmp_path)
        _fresh_main(monkeypatch, sync, restarted)
        if mode == "new-generation":
            # Other roles can consume counter values before the re-subscription.
            recent_file.activate_recent_paths([
                tmp_path / f"other-{n}" / "recent.json" for n in range(release_generations[0])
            ])
        result = await sync.sync_workshop_character_cards()
        assert result["added"] == (0 if lost else 1)
        new_uid = get_character_uid(restarted.load_characters()["猫娘"][NAME])
        assert new_uid and new_uid != old_uid
        generation = notify._capture_derived_task_claim_generation(NAME)
        if mode == "same-generation-new-uid":
            assert generation == release_generations[0]
        elif mode == "new-generation":
            assert generation != release_generations[0]
        assert not review.is_character_publication_held(NAME)
        target = Path(main.memory_dir) / NAME / "facts.json"
        late = await _import(client, old_uid, "Previous role.")
        assert late.status_code == 409 and late.json()["error_code"] == "external_import_target_changed"
        assert not target.exists()
        fresh = await _import(client, new_uid, "New role.")
        assert fresh.status_code == 200 and fresh.json()["added_facts"] == 1
        assert [row["text"] for row in json.loads(target.read_text(encoding="utf-8"))] == ["New role."]


async def test_restart_does_not_release_another_operation_on_the_same_card(tmp_path, monkeypatch):
    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    _fresh_main(monkeypatch, sync, main)
    _memory(monkeypatch, _new_manager(tmp_path))
    monkeypatch.setattr(
        internal_http_client, "internal_service_transport", lambda **kw: httpx.ASGITransport(app=runtime.app),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1") as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        uid = get_character_uid(main.load_characters()["猫娘"][NAME])
        generation = notify._capture_derived_task_claim_generation(NAME)
        held = await client.post("/release_character/" + NAME, params={
            "hold_derived_task_admission": "true", "derived_task_claim_token": "peer",
            "derived_task_claim_generation": generation, "workshop_character_uid": uid,
        })
        assert held.status_code == 200 and review.is_character_publication_held(NAME)

        # A new Main has a different counter, but the published role did not change.
        _fresh_main(monkeypatch, sync, _new_manager(tmp_path))
        assert notify._capture_derived_task_claim_generation(NAME) != generation
        assert (await sync.sync_workshop_character_cards())["added"] == 0
        assert set(review.task_registry.admission_claims()[NAME]) == {"peer"}
        blocked = await _import(client, uid, "Must not pass a live publication hold.")
        assert blocked.status_code == 409
        assert not (Path(main.memory_dir) / NAME / "facts.json").exists()
        await review.release_character_derived_task_admission_claim(NAME, "peer")
        assert not review.is_character_publication_held(NAME)


async def test_workshop_with_an_unidentified_member_retains_the_full_roster(tmp_path, monkeypatch):
    from tests.unit.test_workshop_unsubscribe_theater_cascade import _workshop_character
    from utils import character_memory

    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    _fresh_main(monkeypatch, sync, main)
    registry = main.load_characters()
    old = _workshop_character("character_" + "1" * 32)
    old["_reserved"].pop("character_uid", None)
    peer = _workshop_character("character_" + "2" * 32)
    peer["_reserved"]["character_uid"] = "3" * 32
    registry["猫娘"].update({NAME: old, "Peer": peer})
    await main.asave_characters(registry)
    # Complete ordinary schema migration before comparing the two rosters.
    # The explicit startup UID backfill has not run on this legacy member.
    memory_manager = _new_manager(tmp_path)
    memory_manager.load_characters(require_authoritative=True)
    _memory(monkeypatch, memory_manager)
    before = main.load_characters()
    assert get_character_uid(before["猫娘"][NAME]) is None
    router, steam = _install_unsubscribe(monkeypatch, main, candidate=NAME)
    monkeypatch.setattr(router, "_collect_character_names_by_workshop_item_id", lambda *_: [NAME, "Peer"])
    monkeypatch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
    monkeypatch.setattr(
        internal_http_client, "internal_service_transport", lambda **kw: httpx.ASGITransport(app=runtime.app),
    )
    cleaned = Mock(return_value=([], None))
    monkeypatch.setattr(character_memory, "delete_character_memory_storage", cleaned)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app)) as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        result = await router.unsubscribe_workshop_item(_request())
    assert result["status"] == "accepted" and steam == [ITEM_ID]
    summary = result["cleanup_summary"]
    assert NAME in summary["release_warnings"]
    assert set(summary["retained_characters"]) == {NAME, "Peer"}
    assert summary["cleaned_characters"] == []
    assert main.load_characters() == before
    assert not any(review.is_character_publication_held(name) for name in (NAME, "Peer"))
    cleaned.assert_not_called()
