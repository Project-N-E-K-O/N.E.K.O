"""A delete confirmation belongs to the selected card, including unsafe-name rescue."""

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_routers.characters_router import crud
from main_routers.visit_router import character_hooks
from tests.unit.test_character_uid import _backfilled_manager
from utils.config_manager import get_character_uid, get_reserved

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
BASE = "/api/characters/catgirl/"


@pytest.fixture
def cards(tmp_path, monkeypatch):
    manager, path = _backfilled_manager(tmp_path, {"Current": {}, "Lan": {}, ".": {}})
    assert path.is_relative_to(tmp_path)
    registry = manager.load_characters()
    app = FastAPI()
    app.include_router(crud.router)
    lock = type(crud.character_config_mutation_lock)()
    monkeypatch.setattr(crud, "character_config_mutation_lock", lock)
    monkeypatch.setattr(crud, "get_config_manager", lambda: manager)
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    acquire = Mock(return_value=[])
    visit = AsyncMock(return_value=None)
    delete = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(crud, "_acquire_character_mutation_barriers", acquire)
    monkeypatch.setattr(crud, "_release_character_mutation_barriers", Mock())
    monkeypatch.setattr(character_hooks, "begin_retire", visit)
    monkeypatch.setattr(crud, "_delete_catgirl_transaction", delete)
    # No test should reach a real delete or rewrite the runtime roster.
    save = Mock(side_effect=AssertionError("unexpected migration or save"))
    monkeypatch.setattr(manager, "save_characters", save)
    monkeypatch.setattr(manager, "asave_characters", AsyncMock(side_effect=save))
    return SimpleNamespace(
        manager=manager, path=path, registry=registry, roles=registry["猫娘"], lock=lock,
        acquire=acquire, visit=visit, delete=delete, save=save, app=app,
    )


async def _send(cards, name, **fields):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cards.app), base_url="http://test") as client:
        if name == ".":
            return await client.post(BASE + "delete", json={"name": name, **fields})
        return await client.delete(BASE + name, params=fields)


def _assert_untouched(cards, response, before):
    assert response.status_code == 409
    assert response.json()["error_code"] == "character_delete_target_changed"
    assert response.json()["success"] is False
    assert cards.path.read_bytes() == before
    cards.save.assert_not_called()
    cards.acquire.assert_not_called()
    cards.visit.assert_not_awaited()
    cards.delete.assert_not_awaited()


@pytest.mark.parametrize("name", ["Lan", "."])
async def test_waiting_delete_must_not_follow_a_same_name_replacement(cards, monkeypatch, name):
    # The UI has confirmed the original UID. A concurrent replacement wins
    # the roster lock before the DELETE or the legacy-name POST can enter.
    selected = get_character_uid(cards.roles[name])
    waiting = asyncio.Event()
    acquire = cards.lock.acquire

    async def wait_for_roster():
        waiting.set()
        return await acquire()

    async with cards.lock:
        monkeypatch.setattr(cards.lock, "acquire", wait_for_roster)
        request = asyncio.create_task(_send(cards, name, expected_character_uid=selected))
        await asyncio.wait_for(waiting.wait(), timeout=3)
        assert not request.done()
        previous = cards.path.stat()
        raw = cards.path.read_bytes()
        assert raw.count(selected.encode()) == 1
        before = raw.replace(selected.encode(), b"0" * 32)
        cards.path.write_bytes(before)
        # A same-size rewrite in one timestamp tick must beat the read cache.
        os.utime(cards.path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    _assert_untouched(cards, await request, before)


def _publish(cards):
    payload = json.dumps(cards.registry, ensure_ascii=False).encode()
    cards.path.write_bytes(payload)
    return payload


async def test_reselecting_the_new_owner_from_a_refreshed_roster_succeeds(cards):
    async def listed_role():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cards.app), base_url="http://test") as client:
            result = await client.get("/api/characters", params={"language": "zh-CN"})
            assert result.status_code == 200
            return result.json()["猫娘"]["Lan"]

    # A card initially lacking a UID can later receive one at startup.
    cards.roles["Lan"]["_reserved"].pop("character_uid")
    _publish(cards)
    old_role = await listed_role()
    selected = get_reserved(old_role, "character_id")
    assert selected and get_character_uid(old_role) is None
    cards.roles["Lan"]["_reserved"]["character_uid"] = "1" * 32
    before = _publish(cards)
    _assert_untouched(cards, await _send(cards, "Lan", expected_character_id=selected), before)

    current_uid = get_character_uid(await listed_role())
    assert current_uid == "1" * 32
    result = await _send(cards, "Lan", expected_character_uid=current_uid)
    assert result.status_code == 200
    cards.visit.assert_awaited_once_with(cards.manager, "Lan", current_uid)
    cards.delete.assert_awaited_once()


@pytest.mark.parametrize("name", ["Lan", "."])
@pytest.mark.parametrize("identity", ["uid", "legacy-id", "omitted"])
async def test_matching_card_uses_authoritative_roster_under_lock(cards, monkeypatch, name, identity):
    role = cards.roles[name]
    fields = {}
    if identity == "uid":
        fields["expected_character_uid"] = get_character_uid(role)
    if identity == "legacy-id":
        role["_reserved"].pop("character_uid")
        fields["expected_character_id"] = get_reserved(role, "character_id")
    # A change to another card is not a reason to reject a valid confirmation.
    cards.roles["Current"]["nickname"] = "New"
    _publish(cards)
    loaded = []
    original = crud._aload_authoritative_characters

    async def load(manager):
        assert cards.lock.locked()
        result = await original(manager)
        loaded.append(result)
        return result

    monkeypatch.setattr(crud, "_aload_authoritative_characters", load)
    response = await _send(cards, name, **fields)
    assert response.status_code == 200 and response.json()["success"]
    assert len(loaded) == 1
    cards.visit.assert_awaited_once_with(cards.manager, name, get_character_uid(role))
    cards.delete.assert_awaited_once_with(cards.manager, loaded[0], name)
    assert cards.delete.await_args.args[1] is loaded[0]
    cards.save.assert_not_called()


async def test_python_call_without_query_arguments_is_still_name_only(cards, monkeypatch):
    serialized = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(crud, "_delete_catgirl_by_name_serialized", serialized)
    assert await crud.delete_catgirl("Lan") == {"success": True}
    serialized.assert_awaited_once_with("Lan")


@pytest.mark.parametrize("name", ["Lan", "."])
async def test_explicit_empty_invalid_or_ambiguous_identity_cannot_downgrade(cards, name):
    before = cards.path.read_bytes()
    uid = get_character_uid(cards.roles[name])
    local_id = get_reserved(cards.roles[name], "character_id")
    for fields in (
        {"expected_character_uid": ""},
        {"expected_character_uid": " "},
        {"expected_character_uid": "invalid"},
        {"expected_character_id": ""},
        {"expected_character_id": "invalid"},
        {"expected_character_uid": uid, "expected_character_id": local_id},
        # A current UID may not be bypassed using just the valid local ID.
        {"expected_character_id": local_id},
        # Lists in the body, repeated keys on the query string.
        {"expected_character_uid": ["", uid]},
    ):
        _assert_untouched(cards, await _send(cards, name, **fields), before)


@pytest.mark.parametrize("key", ["expected_character_uid", "expected_character_id"])
async def test_body_null_is_not_omission(cards, key):
    before = cards.path.read_bytes()
    _assert_untouched(cards, await _send(cards, ".", **{key: None}), before)


@pytest.mark.parametrize("identity", ["uid", "legacy-id"])
@pytest.mark.parametrize("change", ["duplicate", "replacement", "missing", "no-id"])
async def test_unconfirmed_target_cannot_trigger_migration(cards, monkeypatch, identity, change):
    role = cards.roles["Lan"]
    key = "character_uid" if identity == "uid" else "character_id"
    if identity == "legacy-id":
        role["_reserved"].pop("character_uid")
    selected = get_reserved(role, key)
    if change == "duplicate":
        cards.roles["."]["_reserved"][key] = selected
    elif change == "replacement":
        role["_reserved"][key] = ("character_" if identity == "legacy-id" else "") + "0" * 32
    elif change == "missing":
        del cards.roles["Lan"]
    else:
        del role["_reserved"][key]
        role[key] = selected  # user-authored data cannot establish ownership
    # The ordinary loader would generate and persist a new ID for this sibling.
    cards.roles["Current"]["_reserved"].pop("character_id")
    before = _publish(cards)
    load = AsyncMock(side_effect=AssertionError("stale identity reached migrating loader"))
    monkeypatch.setattr(crud, "_aload_authoritative_characters", load)
    response = await _send(cards, "Lan", **{"expected_" + key: selected})
    _assert_untouched(cards, response, before)
    load.assert_not_awaited()


async def test_authoritative_snapshot_is_rechecked_before_retiring_visits(cards, monkeypatch):
    selected = get_character_uid(cards.roles["Lan"])
    before = cards.path.read_bytes()
    cards.roles["Lan"]["_reserved"]["character_uid"] = "0" * 32
    load = AsyncMock(return_value=cards.registry)
    monkeypatch.setattr(crud, "_aload_authoritative_characters", load)
    _assert_untouched(cards, await _send(cards, "Lan", expected_character_uid=selected), before)
    load.assert_awaited_once_with(cards.manager)


@pytest.mark.parametrize("name", ["  Lan", "Lan  ", "  Lan  "])
@pytest.mark.parametrize("identity", ["uid", "legacy-id"])
async def test_checked_delete_matches_the_exact_padded_key_beside_its_trimmed_sibling(cards, name, identity):
    padded = cards.roles.pop(".")
    cards.roles[name] = padded
    if identity == "legacy-id":
        padded["_reserved"].pop("character_uid")
    before = _publish(cards)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cards.app), base_url="http://test") as client:
        roster = await client.get("/api/characters", params={"language": "zh-CN"})
        listed = roster.json()["猫娘"]
        assert name in listed and "Lan" in listed
        body = {"name": name, "purpose": "confirmed"}
        selected = listed[name]["_reserved"]
        if identity == "uid":
            body["expected_character_uid"] = selected["character_uid"]
        else:
            body["expected_character_id"] = selected["character_id"]
            body["expected_character_revision"] = selected["delete_revision"]

        response = await client.post(BASE + "delete-checked", json=body)
        assert response.status_code == 200 and response.json()["success"], response.text
        cards.visit.assert_awaited_once_with(cards.manager, name, get_character_uid(padded))
        cards.delete.assert_awaited_once()
        assert cards.delete.await_args.args[2] == name
        assert cards.path.read_bytes() == before


async def test_checked_delete_never_resolves_a_padded_name_to_the_trimmed_owner(cards):
    cards.roles["  Lan"] = cards.roles.pop(".")
    before = _publish(cards)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cards.app), base_url="http://test") as client:
        payload = {"name": "  Lan", "purpose": "confirmed", "expected_character_uid": get_character_uid(cards.roles["Lan"])}
        _assert_untouched(cards, await client.post(BASE + "delete-checked", json=payload), before)


async def test_body_delete_rejects_blank_names_and_keeps_legacy_name_trimming(cards):
    cards.roles["  Lan"] = cards.roles.pop(".")
    before = _publish(cards)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cards.app), base_url="http://test") as client:
        blank = {"name": " \t\u3000"}
        checked = {**blank, "purpose": "confirmed", "expected_character_uid": get_character_uid(cards.roles["Lan"])}
        for endpoint, payload in [("delete", blank), ("delete-checked", checked)]:
            assert (await client.post(BASE + endpoint, json=payload)).status_code == 400
        assert cards.path.read_bytes() == before
        cards.delete.assert_not_awaited()
        cards.visit.assert_not_awaited()
        response = await client.post(BASE + "delete", json={"name": "  Lan"})
        assert response.status_code == 200
        cards.delete.assert_awaited_once()
        assert cards.delete.await_args.args[2] == "Lan"
