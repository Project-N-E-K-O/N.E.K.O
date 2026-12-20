"""A Workshop deletion must drain foreground writes and keep deleted names fenced."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest

from main_routers import characters_router, shared_state
from main_routers.characters_router import notify
from tests.unit.test_workshop_unsubscribe_theater_cascade import (
    ITEM_ID,
    _Config,
    _DummyRequest,
    _install_unsubscribe,
    _workshop_character,
)
from utils import character_memory

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _request():
    return _DummyRequest({"item_id": ITEM_ID})


def _setup(tmp_path, monkeypatch):
    config = _Config(tmp_path, {
        "当前猫娘": "Other",
        "猫娘": {"Lan": _workshop_character("character_" + "1" * 32), "Other": {}},
    })
    router, calls = _install_unsubscribe(monkeypatch, config, candidate="Lan")
    return config, router, calls


@pytest.mark.parametrize("late_delivery", [False, True], ids=["already-admitted", "late-delivery"])
async def test_workshop_deletion_fences_foreground_import(tmp_path, monkeypatch, late_delivery):
    """Pause either a real admitted import or its delivery from Main to Memory."""
    from app.memory_server import external_import_routes, outbox_infra, review, runtime
    from main_routers.memory_router import import_legacy
    from memory import facts
    from tests.unit.test_character_uid import _backfilled_manager
    from tests.unit.test_memory_reload_shared_state import _patch_reload_surroundings
    from utils import config_manager, internal_http_client

    manager, _ = _backfilled_manager(tmp_path, {
        "Current": {"昵称": "Current"},
        "Lan": _workshop_character("character_" + "1" * 32),
    })
    router, steam = _install_unsubscribe(monkeypatch, manager, candidate="Lan")
    cleaned = Mock(return_value=([], None))
    monkeypatch.setattr(character_memory, "delete_character_memory_storage", cleaned)
    # Keep the actual Memory endpoints, roster reconciliation, task registry,
    # store replacement and fact writes. No Steam, SQLite, network or model.
    reconcile = review.reconcile_character_derived_task_admission
    _patch_reload_surroundings(monkeypatch)
    monkeypatch.setattr(external_import_routes, "_IMPORT_PROGRESS", {})
    monkeypatch.setattr(review, "reconcile_character_derived_task_admission", reconcile)
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    monkeypatch.setattr(outbox_infra, "_schedule_resumed_outbox_replay", Mock())
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    if not late_delivery:
        monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(runtime, "_config_manager", manager)
    monkeypatch.setattr(runtime, "_construct_time_indexed_memory", lambda _recent: None)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: manager)
    monkeypatch.setattr(shared_state, "get_config_manager", lambda: manager)
    monkeypatch.setattr(facts, "get_config_manager", lambda: manager)
    monkeypatch.setattr(runtime, "persona_manager", Mock())
    original = facts.FactStore()
    monkeypatch.setattr(runtime, "fact_store", original)
    monkeypatch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)

    paused, resume = asyncio.Event(), asyncio.Event()
    statuses = {}
    model_calls = []

    async def model(_store, *args, **kwargs):
        model_calls.append("called")
        paused.set()
        await resume.wait()
        return [{"entity": "master", "text": "Synthetic cat likes apricots", "importance": 7}]

    monkeypatch.setattr(facts.FactStore, "_allm_extract_facts", model)

    class MemoryTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            path = request.url.path
            if late_delivery and path == "/internal/memory/import_external_markdown":
                paused.set()
                await resume.wait()
            response = await super().handle_async_request(request)
            statuses[path] = response.status_code
            return response

    def transport(**_kwargs):
        return MemoryTransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    target = Path(manager.memory_dir) / "Lan" / "facts.json"
    request = _DummyRequest({
        "character_name": "Lan", "source_format": "openclaw",
        "files": [{"path": "workspace/memory/2026-07-12.md", "content": "The cat likes apricots."}],
        "acknowledge_warnings": True,
    })
    async with httpx.AsyncClient(transport=transport()) as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        work = asyncio.create_task(import_legacy.commit_external_memory_import(request))
        waiter = asyncio.create_task(paused.wait())
        try:
            await asyncio.wait({work, waiter}, return_when=asyncio.FIRST_COMPLETED, timeout=10)
            assert paused.is_set() and not work.done()
            assert runtime._active_character_requests.get("Lan", 0) == int(not late_delivery)
            result = await router.unsubscribe_workshop_item(_request())
            assert result["status"] == "accepted" and steam == [ITEM_ID]
            assert statuses["/release_character/Lan"] == (200 if late_delivery else 503)
            assert statuses["/reload"] == 200 and runtime.fact_store is not original
            assert review.is_character_publication_held("Lan") == late_delivery
            assert ("Lan" in manager.load_characters()["猫娘"]) != late_delivery
            assert not target.exists()
            resume.set()
            reply = await asyncio.wait_for(work, 10)
            if late_delivery:
                cleaned.assert_called_once()
                assert not model_calls and not target.exists()
                assert statuses["/internal/memory/import_external_markdown"] == 409
                assert reply.status_code >= 400
            else:
                cleaned.assert_not_called()
                assert result["cleanup_summary"]["retained_characters"] == ["Lan"]
                assert reply["added_facts"] == 1 and target.exists()
        finally:
            resume.set()
            waiter.cancel()
            await asyncio.gather(work, waiter, return_exceptions=True)


@pytest.mark.parametrize("mixed", [False, True], ids=["all-deleted", "one-survivor"])
async def test_cleanup_and_reload_failures_never_release_deleted_names(tmp_path, monkeypatch, mixed):
    config, router, steam = _setup(tmp_path, monkeypatch)
    if mixed:
        # Second provenance check drops a candidate that is now a local role.
        config.characters["猫娘"]["Yu"] = _workshop_character("character_" + "2" * 32)
        monkeypatch.setattr(router, "_scan_workshop_folder_character_names", lambda _path: ["Yu"])
        tokens = iter(("t", "survivor"))
        monkeypatch.setattr(characters_router, "create_derived_task_claim_token", lambda: next(tokens))

        async def release(name, **kwargs):
            if name == "Yu":
                config.characters["猫娘"]["Yu"] = {"昵称": "Yu"}
            return True

        monkeypatch.setattr(characters_router, "release_memory_server_character", release)
    monkeypatch.setattr(character_memory, "delete_character_memory_storage", Mock(side_effect=OSError("busy")))
    monkeypatch.setattr(router, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 0)
    reload_memory = AsyncMock(side_effect=[False, OSError("offline"), True])
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", reload_memory)
    result = await router.unsubscribe_workshop_item(_request())
    await asyncio.gather(*list(router._released_derived_task_resume_tasks.values()))

    assert result["status"] == "accepted" and steam == [ITEM_ID]
    assert result["cleanup_summary"]["cleaned_characters"] == ["Lan"]
    assert [error["stage"] for error in result["cleanup_summary"]["errors"]] == ["delete_memory"]
    assert reload_memory.await_count == 3
    for call in reload_memory.await_args_list:
        assert call.kwargs["release_derived_task_claims"] == ({"Yu": ("survivor",)} if mixed else {})
        assert call.kwargs["replay_released_outbox"] == mixed


@pytest.mark.parametrize("committed", [False, True], ids=["rollback", "error-after-save"])
async def test_save_error_releases_only_a_still_published_role(tmp_path, monkeypatch, committed):
    config, router, steam = _setup(tmp_path, monkeypatch)
    save = config.asave_characters

    async def fail(characters):
        if committed:
            await save(characters)
        raise OSError("configuration write failed")

    monkeypatch.setattr(config, "asave_characters", fail)
    response = await router.unsubscribe_workshop_item(_request())
    assert response.status_code == 500 and not steam
    kwargs = characters_router.notify_memory_server_reload.await_args.kwargs
    assert kwargs["release_derived_task_claims"] == ({} if committed else {"Lan": ("t",)})
    assert kwargs["replay_released_outbox"] != committed


@pytest.mark.parametrize("committed", [False, True], ids=["cancel-release", "cancel-after-save"])
async def test_cancellation_preserves_only_committed_deletion_holds(tmp_path, monkeypatch, committed):
    config, router, steam = _setup(tmp_path, monkeypatch)
    paused, resume = asyncio.Event(), asyncio.Event()
    save = config.asave_characters

    async def stop(*args, **kwargs):
        if committed:
            await save(*args, **kwargs)
        paused.set()
        await resume.wait()
        return True

    if committed:
        monkeypatch.setattr(config, "asave_characters", stop)
    else:
        monkeypatch.setattr(characters_router, "release_memory_server_character", stop)
    operation = asyncio.create_task(router.unsubscribe_workshop_item(_request()))
    try:
        await asyncio.wait_for(paused.wait(), 5)
        operation.cancel()
        await asyncio.sleep(0)
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert steam == ([ITEM_ID] if committed else [])
    assert ("Lan" in config.characters["猫娘"]) != committed
    kwargs = characters_router.notify_memory_server_reload.await_args.kwargs
    assert kwargs["release_derived_task_claims"] == ({} if committed else {"Lan": ("t",)})
    assert kwargs["replay_released_outbox"] != committed
    assert not router.character_config_mutation_lock.locked()


async def test_asset_only_unsubscribe_needs_no_memory_transaction(tmp_path, monkeypatch):
    config = _Config(tmp_path, {"当前猫娘": "Other", "猫娘": {"Other": {}}})
    router, steam = _install_unsubscribe(monkeypatch, config, candidate="Other")
    monkeypatch.setattr(router, "_collect_character_names_by_workshop_item_id", lambda *_: [])
    result = await router.unsubscribe_workshop_item(_request())
    assert result["status"] == "accepted" and steam == [ITEM_ID]
    assert not result["cleanup_summary"]["candidate_characters"]
    assert not config.saved
    characters_router.release_memory_server_character.assert_not_awaited()
    characters_router.notify_memory_server_reload.assert_not_awaited()


@pytest.mark.parametrize("changed", ["Lan", "NewMember"])
async def test_updated_workshop_membership_invalidates_the_whole_release(tmp_path, monkeypatch, changed):
    config, router, steam = _setup(tmp_path, monkeypatch)
    roles = config.characters["猫娘"]
    roles["Lan"]["_reserved"]["character_uid"] = "1" * 32
    roles["Yu"] = _workshop_character("character_" + "2" * 32)
    roles["Yu"]["_reserved"]["character_uid"] = "2" * 32
    monkeypatch.setattr(router, "_scan_workshop_folder_character_names", lambda _path: ["Yu"])
    cleaned = Mock(return_value=([], None))
    monkeypatch.setattr(character_memory, "delete_character_memory_storage", cleaned)
    sent = {}

    async def release(name, **kwargs):
        sent[name] = kwargs["workshop_character_uid"]
        if name == "Lan":
            roles[changed] = _workshop_character("character_" + "3" * 32)
            roles[changed]["_reserved"]["character_uid"] = "3" * 32
        return True

    monkeypatch.setattr(characters_router, "release_memory_server_character", release)
    result = await router.unsubscribe_workshop_item(_request())
    assert result["status"] == "accepted" and steam == [ITEM_ID]
    assert sent == {"Lan": "1" * 32, "Yu": "2" * 32}
    assert result["cleanup_summary"]["release_warnings"] == [changed]
    assert set(result["cleanup_summary"]["retained_characters"]) == {"Lan", "Yu", changed}
    assert not config.saved
    cleaned.assert_not_called()


def _install_sync(tmp_path, monkeypatch, names):
    from main_routers.workshop_router import sync_cards, unsubscribe
    from tests.unit.test_character_uid import _backfilled_manager

    manager, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}})
    folder = tmp_path / "subscription"
    folder.mkdir()
    for name in names:
        (folder / f"{name}.chara.json").write_text(
            json.dumps({"档案名": name, "昵称": name}), encoding="utf-8",
        )
    monkeypatch.setattr(sync_cards, "get_config_manager", lambda: manager)
    monkeypatch.setattr(sync_cards, "get_initialize_character_data", lambda: None)
    monkeypatch.setattr(sync_cards, "_ugc_sync_lock", asyncio.Lock())
    monkeypatch.setattr(sync_cards, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"publishedFileId": str(ITEM_ID), "installedFolder": str(folder)}],
    }))
    tasks = {}
    monkeypatch.setattr(unsubscribe, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(unsubscribe, "_released_derived_task_resume_tasks", tasks)
    return manager, sync_cards, tasks


@pytest.mark.parametrize(
    "single_item, peer", [(False, False), (True, False), (True, True)],
    ids=["automatic", "manual-sync", "same-generation-hold"],
)
async def test_reimport_retries_missed_publication_once(tmp_path, monkeypatch, single_item, peer):
    """An ordinary reload cannot clear an old deletion hold on its own."""
    from app.memory_server import review
    from utils.recent_file import capture_recent_generation

    manager, sync, retries = _install_sync(tmp_path, monkeypatch, ["Lan"])
    path = Path(manager.memory_dir) / "Lan" / "recent.json"
    old = capture_recent_generation(path)[1]
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    await review.cancel_character_derived_tasks(
        "Lan", hold_until_publication=True, claim_token="old-workshop", claim_generation=old,
    )
    calls = []

    async def notify(*, resume_derived_task_names, **kwargs):
        assert sync._ugc_sync_lock.locked()
        calls.append(list(resume_derived_task_names))
        if len(calls) == 1:
            return False
        generation = capture_recent_generation(path)[1]
        assert generation != old
        await review.reconcile_character_derived_task_admission(
            set(manager.load_characters()["猫娘"]), resume_names=set(resume_derived_task_names),
            resume_generations={"Lan": generation},
        )
        return True

    monkeypatch.setattr(characters_router, "notify_memory_server_reload", notify)
    options = {"target_item_id": ITEM_ID, "restore_deleted": True} if single_item else {}
    result = await sync.sync_workshop_character_cards(**options)
    assert result["added"] == 1 and result["errors"] == 0
    assert review.is_character_publication_held("Lan")
    assert len(retries) == 1
    if peer:
        await review.cancel_character_derived_tasks(
            "Lan", hold_until_publication=True, claim_token="other-owner",
            claim_generation=capture_recent_generation(path)[1],
        )
    await asyncio.wait_for(asyncio.gather(*list(retries.values())), 5)
    if peer:
        assert review.is_character_publication_held("Lan")
        assert set(review.task_registry.admission_claims()["Lan"]) == {"other-owner"}
        await review.release_character_derived_task_admission_claim("Lan", "other-owner")
    assert not review.is_character_publication_held("Lan")
    assert not retries
    again = await sync.sync_workshop_character_cards(**options)
    assert again["added"] == 0
    assert calls == [["Lan"], ["Lan"]]


@pytest.mark.parametrize("change", ["deleted", "uid", "legacy-no-uid", "generation", "all-gone"])
async def test_publication_retry_skips_changed_cards(tmp_path, monkeypatch, change):
    from utils.config_manager import assign_new_character_uid

    manager, sync, retries = _install_sync(tmp_path, monkeypatch, ["Lan", "Yu"])
    reload_memory = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", reload_memory)
    result = await sync.sync_workshop_character_cards()
    assert result["added"] == 2
    assert len(retries) == 1
    async with sync._ugc_sync_lock:
        registry = manager.load_characters()
        roles = registry["猫娘"]
        if change == "generation":
            await character_memory.asave_characters_with_recent_activation(manager, registry, "Lan")
        else:
            if change == "uid":
                assign_new_character_uid(roles["Lan"])
            elif change == "legacy-no-uid":
                del roles["Lan"]["_reserved"]["character_uid"]
            else:
                del roles["Lan"]
                if change == "all-gone":
                    del roles["Yu"]
            await manager.asave_characters(registry)
    await asyncio.wait_for(asyncio.gather(*list(retries.values())), 5)
    assert not retries
    names = [sorted(call.kwargs["resume_derived_task_names"]) for call in reload_memory.await_args_list]
    assert names == ([["Lan", "Yu"]] if change == "all-gone" else [["Lan", "Yu"], ["Yu"]])


@pytest.mark.parametrize("cancel", [False, True], ids=["acknowledged", "cancel-after-publish"])
async def test_sync_retries_only_an_unacknowledged_publication(tmp_path, monkeypatch, cancel):
    manager, sync, retries = _install_sync(tmp_path, monkeypatch, ["Lan"])
    started = asyncio.Event()
    calls = []

    async def notify(*, resume_derived_task_names, **kwargs):
        calls.append(list(resume_derived_task_names))
        if cancel and len(calls) == 1:
            started.set()
            await asyncio.Event().wait()
        return True

    monkeypatch.setattr(characters_router, "notify_memory_server_reload", notify)
    task = asyncio.create_task(sync.sync_workshop_character_cards())
    if cancel:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(retries) == 1
        await asyncio.wait_for(asyncio.gather(*list(retries.values())), 5)
    else:
        assert (await task)["added"] == 1
    assert "Lan" in manager.load_characters()["猫娘"]
    assert not retries
    assert calls == [["Lan"]] * (2 if cancel else 1)


@pytest.mark.parametrize("change", ["duplicate-uid", "replaced-during-reload"])
async def test_uncertain_identity_cannot_supersede_a_workshop_hold(tmp_path, monkeypatch, change):
    from app.memory_server import review, runtime
    from tests.unit.test_memory_reload_shared_state import _patch_reload_surroundings
    from utils import memory_summary_alerts

    manager, _, _ = _install_sync(tmp_path, monkeypatch, ["Lan"])
    registry = manager.load_characters()
    roles = registry["猫娘"]
    uid = "2" * 32
    roles["Lan"] = {"_reserved": {"character_uid": uid}}
    if change == "duplicate-uid":
        roles["Other"] = {"_reserved": {"character_uid": uid}}
    await manager.asave_characters(registry)
    reconcile = review.reconcile_character_derived_task_admission
    _patch_reload_surroundings(monkeypatch)
    monkeypatch.setattr(review, "reconcile_character_derived_task_admission", reconcile)
    monkeypatch.setattr(runtime, "_config_manager", manager)
    monkeypatch.setattr(runtime, "_construct_time_indexed_memory", lambda _recent: None)
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    await review.cancel_character_derived_tasks(
        "Lan", hold_until_publication=True, claim_token="deleted", claim_generation=1,
        workshop_character_uid="1" * 32,
    )
    await review.resume_character_derived_task_admission("Lan", published_generation=2)
    assert review.is_character_publication_held("Lan")

    async def change_during_rebuild(*args, **kwargs):
        roles["Lan"]["_reserved"]["character_uid"] = "3" * 32
        await manager.asave_characters(registry)
        return "", False, "", 0, 0

    reconcile_alerts = AsyncMock(side_effect=change_during_rebuild)
    monkeypatch.setattr(memory_summary_alerts, "areconcile_memory_config_signature", reconcile_alerts)
    assert not await runtime.reload_memory_components(workshop_publication_uids={"Lan": uid})
    assert reconcile_alerts.await_count == int(change == "replaced-during-reload")
    assert review.task_registry.workshop_holds("Lan") == {"deleted": "1" * 32}
    assert review.is_character_publication_held("Lan")
