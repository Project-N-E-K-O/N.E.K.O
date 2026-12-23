"""A damaged Workshop UID must not prevent other published roles from resuming."""

import json

import httpx2 as httpx
import pytest

from app.memory_server import review, runtime
from main_routers import characters_router
from main_routers.characters_router import notify
from main_routers.workshop_router import unsubscribe
from tests.unit.test_workshop_main_restart import NAME, _fresh_main, _import, _memory, _new_manager
from tests.unit.test_workshop_memory_release import _install_sync, _request
from tests.unit.test_workshop_unsubscribe_theater_cascade import _install_unsubscribe, _workshop_character
from utils import character_memory, internal_http_client
from utils.config_manager import assign_new_character_uid, get_character_uid

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_duplicate_sibling_does_not_block_recreated_workshop_role(tmp_path, monkeypatch):
    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME])
    _fresh_main(monkeypatch, sync, main)
    _memory(monkeypatch, _new_manager(tmp_path))
    requests = []

    class MemoryTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            if request.url.path == "/reload":
                payload = json.loads(request.content)
                requests.append((payload.get("workshop_publication_uids"), payload["resume_derived_task_names"]))
            return await super().handle_async_request(request)

    def transport(**kwargs):
        return MemoryTransport(app=runtime.app)

    monkeypatch.setattr(internal_http_client, "internal_service_transport", transport)
    async with httpx.AsyncClient(transport=transport(), base_url="http://127.0.0.1") as client:
        monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: client)
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        retired = get_character_uid(main.load_characters()["猫娘"][NAME])
        with monkeypatch.context() as patch:
            router, _ = _install_unsubscribe(patch, main, candidate=NAME)
            patch.setattr(characters_router, "release_memory_server_character", notify.release_memory_server_character)
            patch.setattr(characters_router, "notify_memory_server_reload", notify.notify_memory_server_reload)
            result = await router.unsubscribe_workshop_item(_request())
            assert result["cleanup_summary"]["cleaned_characters"] == [NAME]

        roster = main.load_characters()
        peer = _workshop_character("character_" + "f" * 32)
        uid = "b" * 32
        peer["_reserved"]["character_uid"] = uid
        roster["猫娘"]["Peer"] = peer
        roster["猫娘"]["Duplicate"] = {"_reserved": {"character_uid": uid}}
        await main.asave_characters(roster)
        (tmp_path / "subscription" / "Peer.chara.json").write_text(
            json.dumps({"档案名": "Peer", "昵称": "Peer"}), encoding="utf-8",
        )
        await review.cancel_character_derived_tasks(
            "Peer", hold_until_publication=True, claim_token="older", workshop_character_uid="a" * 32,
        )
        _fresh_main(monkeypatch, sync, main)
        retries = []
        monkeypatch.setattr(unsubscribe, "_schedule_memory_retry", lambda key, recover: retries.append(recover))
        requests.clear()
        assert (await sync.sync_workshop_character_cards())["added"] == 1
        roster = main.load_characters()
        current = get_character_uid(roster["猫娘"][NAME])
        assert current and current != retired
        assert requests == [({NAME: current}, [NAME])]
        assert set(sync._acknowledged_publications) == {NAME}
        assert len(retries) == 1
        with pytest.raises(RuntimeError):
            await retries[0]()
        assert len(requests) == 1
        assert not review.is_character_publication_held(NAME)
        assert (await _import(client, retired, "Synthetic retired.")).status_code == 409
        assert (await _import(client, current, "Synthetic replacement.")).status_code == 200
        # An unfiltered caller still fails closed on the Memory side.
        assert not await runtime.reload_memory_components(workshop_publication_uids={NAME: current, "Peer": uid})
        assert review.is_character_publication_held("Peer")

        del roster["猫娘"]["Duplicate"]
        await main.asave_characters(roster)
        await retries[0]()
        assert requests == [({NAME: current}, [NAME]), ({"Peer": uid}, [])]
        assert set(sync._acknowledged_publications) == {NAME, "Peer"}
        assert not review.is_character_publication_held("Peer")


@pytest.mark.parametrize("recheck", ["fixed", "rescan", "deleted", "changed", "generation", "missing"])
async def test_deferred_new_card_keeps_its_own_identity_and_resume_right(tmp_path, monkeypatch, recheck):
    main, sync, _ = _install_sync(tmp_path, monkeypatch, [NAME, "Other"])
    retries, calls = [], []
    monkeypatch.setattr(unsubscribe, "_schedule_memory_retry", lambda key, recover: retries.append(recover))

    async def alter_roster_before_notification():
        roster = main.load_characters()
        card = roster["猫娘"][NAME]
        if recheck == "missing":
            del card["_reserved"]["character_uid"]
        else:
            roster["猫娘"]["Duplicate"] = {"_reserved": {"character_uid": get_character_uid(card)}}
        await main.asave_characters(roster)

    async def accept(**kwargs):
        assert sync._ugc_sync_lock.locked()
        calls.append((kwargs["workshop_publication_uids"], kwargs["resume_derived_task_names"]))
        return True

    monkeypatch.setattr(sync, "get_initialize_character_data", lambda: alter_roster_before_notification)
    monkeypatch.setattr(characters_router, "notify_memory_server_reload", accept)
    assert (await sync.sync_workshop_character_cards())["added"] == 2
    roster = main.load_characters()
    roles = roster["猫娘"]
    uid = get_character_uid(roles[NAME])
    assert calls == [({"Other": get_character_uid(roles["Other"])}, ["Other"])]
    if recheck == "missing":
        assert not uid and not retries
        return

    assert len(retries) == 1
    del roles["Duplicate"]
    if recheck == "deleted":
        del roles[NAME]
    if recheck == "changed":
        assign_new_character_uid(roles[NAME])
    if recheck == "generation":
        await character_memory.asave_characters_with_recent_activation(main, roster, NAME)
    else:
        await main.asave_characters(roster)
    if recheck == "rescan":
        # An intervening scan may check a persisted UID. It must not assume
        # authority to resume a generation or consume the original obligation.
        assert (await sync.sync_workshop_character_cards())["added"] == 0
        assert calls[1:] == [({NAME: uid}, [])]
    await retries[0]()
    if recheck in {"fixed", "rescan"}:
        assert calls[-1] == ({NAME: uid}, [NAME])
    else:
        assert len(calls) == 1
