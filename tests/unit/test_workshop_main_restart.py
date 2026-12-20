"""Main can restart on its own while a standalone Memory server keeps its holds."""

import asyncio
from collections import OrderedDict
import json
from pathlib import Path
from unittest.mock import Mock

import httpx2 as httpx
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


@pytest.mark.parametrize("peer", [False, True], ids=["retained", "concurrent-hold"])
async def test_unconfirmed_release_withdraws_only_its_token_on_main_restart(tmp_path, monkeypatch, peer):
    from main_routers.workshop_router import memory_release_intent as intents

    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    _fresh_main(monkeypatch, sync, main)
    _memory(monkeypatch, _new_manager(tmp_path))
    offline = False
    releases = []
    withdrawals = []

    class MemoryTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            if request.url.path == "/reload" and offline:
                raise httpx.ConnectError("Rollback never reached Memory")
            if request.url.path == "/reload":
                withdrawal = json.loads(request.content)["release_derived_task_claims"]
                if withdrawal:
                    withdrawals.append(withdrawal)
            result = await super().handle_async_request(request)
            if request.url.path == "/release_character/" + NAME:
                assert result.status_code == 200
                releases.append(request.url.params["derived_task_claim_token"])
                raise httpx.ConnectError("Memory committed but Main lost the response")
            return result

    def transport(**kwargs):
        return MemoryTransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        uid = get_character_uid(main.load_characters()["猫娘"][NAME])
        assert (await _import(client, uid, "Synthetic original.")).status_code == 200
        facts_path = Path(main.memory_dir) / NAME / "facts.json"
        original = facts_path.read_bytes()
        router, steam = _install_unsubscribe(monkeypatch, main, candidate=NAME)
        monkeypatch.setattr(characters_router, "create_derived_task_claim_token", notify.create_derived_task_claim_token)
        monkeypatch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
        monkeypatch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
        monkeypatch.setattr(router, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 3600)
        offline = True
        result = await router.unsubscribe_workshop_item(_request())
        assert result["cleanup_summary"]["retained_characters"] == [NAME]
        assert result["cleanup_summary"]["cleaned_characters"] == []
        assert steam == [ITEM_ID] and len(releases) == 1
        assert review.task_registry.workshop_holds(NAME) == {releases[0]: uid}
        records = intents._pending(main)
        assert len(records) == 1 and records[0].is_relative_to(main.local_state_dir)
        assert main.local_state_dir.is_relative_to(tmp_path)
        pending = list(router._released_derived_task_resume_tasks.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        restarted = _new_manager(tmp_path)
        _fresh_main(monkeypatch, sync, restarted)
        monkeypatch.setattr(router, "_pending_retained", {})
        if peer:
            await review.cancel_character_derived_tasks(
                NAME, hold_until_publication=True, claim_token="peer", workshop_character_uid=uid,
            )
        # A temporary failure after restart still leaves the exact withdrawal on disk.
        with pytest.raises(RuntimeError):
            await intents.recover_pending_releases(restarted)
        assert intents._pending(restarted) == records
        assert (await _import(client, uid, "Synthetic blocked.")).status_code == 409
        offline = False
        monkeypatch.setattr(router, "_RESUME_RETRY_INITIAL_DELAY_SECONDS", 0)
        recovery = router.schedule_workshop_claim_recovery(restarted)
        assert router.schedule_workshop_claim_recovery(restarted) is recovery
        await asyncio.wait_for(recovery, timeout=5)
        await intents.recover_pending_releases(restarted)
        assert withdrawals == [{NAME: releases}]
        assert not intents._pending(restarted)
        assert get_character_uid(restarted.load_characters()["猫娘"][NAME]) == uid
        assert facts_path.read_bytes() == original
        if peer:
            assert review.task_registry.workshop_holds(NAME) == {"peer": uid}
            assert (await _import(client, uid, "Synthetic peer.")).status_code == 409
            await review.release_character_derived_task_admission_claim(NAME, "peer")
        assert not review.is_character_publication_held(NAME)
        assert (await _import(client, uid, "Synthetic recovered.")).status_code == 200


async def test_failed_intent_write_never_sends_release_but_allows_steam(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from main_routers.workshop_router import memory_release_intent as intents

    manager, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", AsyncMock(return_value=True))
    assert (await sync.sync_workshop_character_cards())["added"] == 1
    before = manager.load_characters()
    router, steam = _install_unsubscribe(monkeypatch, manager, candidate=NAME)
    release = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "release_memory_server_character", release)
    monkeypatch.setattr(intents, "atomic_write_json", Mock(side_effect=OSError("disk full")))
    result = await router.unsubscribe_workshop_item(_request())
    assert steam == [ITEM_ID]
    assert result["cleanup_summary"]["retained_characters"] == [NAME]
    assert result["cleanup_summary"]["release_warnings"] == [NAME]
    assert manager.load_characters() == before
    release.assert_not_awaited()
    assert not intents._pending(manager)


@pytest.mark.parametrize("transition", ["retained", "deleted", "replaced", "damaged", "substituted"])
async def test_recovery_waits_for_the_owner_and_rechecks_the_roster(tmp_path, monkeypatch, transition):
    from unittest.mock import AsyncMock
    from main_routers.workshop_router import memory_release_intent as intents

    manager, _, _ = _install_sync(tmp_path, monkeypatch, [])
    registry = manager.load_characters()
    name = "Current"
    uid = get_character_uid(registry["猫娘"][name])
    assert uid
    token = notify.create_derived_task_claim_token()
    activity = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", activity)
    intent = intents.begin_release(manager, {name: uid}, {name: token})
    try:
        with pytest.raises(RuntimeError):
            await intents.recover_pending_releases(manager)
        activity.assert_not_awaited()
        assert intent.path.is_file()
        if transition == "deleted":
            del registry["猫娘"][name]
            await manager.asave_characters(registry)
        if transition == "replaced":
            registry["猫娘"][name]["_reserved"]["character_uid"] = "e" * 32
            await manager.asave_characters(registry)
    finally:
        # Simulate process death without an opportunity to settle the record.
        intent.finish(False)
    if transition == "damaged":
        intent.path.write_bytes(b"{")
    if transition == "substituted":
        record = json.loads(intent.path.read_text(encoding="utf8"))
        record["claims"][name][1] = "different-token"
        intent.path.write_text(json.dumps(record), encoding="utf8")
    await intents.recover_pending_releases(manager)
    if transition == "retained":
        activity.assert_awaited_once()
        assert activity.await_args.kwargs["release_derived_task_claims"] == {name: (token,)}
    else:
        activity.assert_not_awaited()
    assert intent.path.exists() == (transition in {"damaged", "substituted"})


@pytest.mark.parametrize("invalid", ["", "missing", 12, {}, "a" * 33])
async def test_unverified_workshop_identity_never_sends_a_release(monkeypatch, invalid):
    client = Mock()
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", client)
    assert not await notify.release_memory_server_character(
        NAME, workshop_character_uid=invalid, hold_derived_task_admission=True,
    )
    client.assert_not_called()


@pytest.mark.parametrize("problem", ["no-uid", "duplicate", "damaged"])
async def test_uncertain_sibling_does_not_block_an_independent_withdrawal(tmp_path, monkeypatch, problem):
    from unittest.mock import AsyncMock
    from main_routers.workshop_router import memory_release_intent as intents

    manager, _, _ = _install_sync(tmp_path, monkeypatch, [])
    roster = manager.load_characters()
    roles = roster["猫娘"]
    uid = get_character_uid(roles["Current"])
    peer = "b" * 32
    entries = {"Current": uid, "Peer": peer}
    claim = intents.begin_release(manager, entries, {"Current": "a-token", "Peer": "b-token"})
    claim.finish(False)
    roles["Peer"] = {"_reserved": {"character_uid": peer}}
    if problem == "duplicate":
        roles["Other"] = roles["Peer"]
    elif problem == "damaged":
        roles["Peer"] = "damaged"
    else:
        roles["Peer"] = {}
    path = Path(manager.get_runtime_config_path("characters.json"))
    path.write_text(json.dumps(roster), encoding="utf-8")
    activity = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", activity)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await intents.recover_pending_releases(manager)
    activity.assert_awaited_once()
    assert activity.await_args.kwargs["release_derived_task_claims"] == {"Current": ("a-token",)}
    assert json.loads(claim.path.read_text(encoding="utf-8"))["claims"] == {"Peer": [peer, "b-token"]}
    roles.pop("Other", None)
    roles["Peer"] = {"_reserved": {"character_uid": peer}}
    path.write_text(json.dumps(roster), encoding="utf-8")
    await intents.recover_pending_releases(_new_manager(tmp_path))
    assert activity.await_count == 2
    assert activity.await_args.kwargs["release_derived_task_claims"] == {"Peer": ("b-token",)}
    assert not claim.path.exists()


async def test_recovery_checkpoint_failure_leaves_original_transaction_for_next_main(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from main_routers.workshop_router import memory_release_intent as intents

    manager, _, _ = _install_sync(tmp_path, monkeypatch, [])
    registry = manager.load_characters()
    uid = get_character_uid(registry["猫娘"]["Current"])
    peer_uid = "d" * 32
    registry["猫娘"]["Peer"] = {}
    path = Path(manager.get_runtime_config_path("characters.json"))
    path.write_text(json.dumps(registry), encoding="utf-8")
    intent = intents.begin_release(
        manager, {"Current": uid, "Peer": peer_uid}, {"Current": "owner", "Peer": "peer"},
    )
    intent.finish(False)
    original = intent.path.read_bytes()
    withdrawn = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", withdrawn)
    with monkeypatch.context() as patch:
        patch.setattr(intents, "atomic_write_json", Mock(side_effect=OSError("checkpoint failed")))
        with pytest.raises(RuntimeError):
            await intents.recover_pending_releases(manager)
    assert intent.path.read_bytes() == original
    withdrawn.assert_awaited_once()
    restarted = _new_manager(tmp_path)
    with pytest.raises(RuntimeError):
        await intents.recover_pending_releases(restarted)
    assert [call.kwargs["release_derived_task_claims"] for call in withdrawn.await_args_list] == [
        {"Current": ("owner",)}, {"Current": ("owner",)},
    ]
    assert intents._pending(restarted) == [intent.path]
    assert json.loads(intent.path.read_text(encoding="utf-8"))["claims"] == {"Peer": [peer_uid, "peer"]}


async def test_recovery_stays_with_the_runtime_root_and_survives_cancellation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from main_routers.workshop_router import memory_release_intent as intents

    manager, _, _ = _install_sync(tmp_path, monkeypatch, [])
    uid = get_character_uid(manager.load_characters()["猫娘"]["Current"])
    intent = intents.begin_release(manager, {"Current": uid}, {"Current": "owner"})
    intent.finish(False)
    other = SimpleNamespace(local_state_dir=manager.local_state_dir, app_docs_dir=tmp_path / "other")
    assert not intents._pending(other)
    entered = asyncio.Event()

    async def offline(**kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(characters_router, "notify_memory_server_reload", offline)
    task = asyncio.create_task(intents.recover_pending_releases(manager))
    await asyncio.wait_for(entered.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert intent.path.is_file()
    recovered = AsyncMock(return_value=True)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", recovered)
    await intents.recover_pending_releases(_new_manager(tmp_path))
    recovered.assert_awaited_once()
    assert not intent.path.exists()
