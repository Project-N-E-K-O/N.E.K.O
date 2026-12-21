"""A card or model saved from another window is no longer an abandoned placeholder."""

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_routers.characters_router import _temporary_profiles as temporary
from main_routers.characters_router import cards, live2d_models

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _request(payload):
    return SimpleNamespace(json=AsyncMock(return_value=payload), query_params={})


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    lock = asyncio.Lock()
    roles = {
        name: {"_reserved": {"character_uid": digit * 32, "character_id": "character_" + digit * 32}}
        for name, digit in (("Lan", "a"), ("Other", "b"))
    }
    manager = SimpleNamespace(
        get_runtime_config_path=lambda filename: tmp_path / filename,
        aload_characters=AsyncMock(side_effect=lambda: {"猫娘": deepcopy(roles)}),
    )
    monkeypatch.setattr(temporary, "_pending", {})
    for module in (cards, live2d_models):
        monkeypatch.setattr(module, "character_config_mutation_lock", lock)
        monkeypatch.setattr(module, "get_config_manager", lambda: manager)
    monkeypatch.setattr(cards, "get_init_one_catgirl", lambda: AsyncMock())

    def pending(name):
        # Check the original snapshot, so an avatar edit cannot itself retire the receipt.
        return temporary.is_unchanged_placeholder(manager, name, roles[name])

    async def publish(characters):
        assert lock.locked()
        assert not pending("Lan")
        assert pending("Other")
        assert characters["猫娘"]["Lan"]["_reserved"]["character_uid"] == "a" * 32

    manager.asave_characters = AsyncMock(side_effect=publish)
    for name, role in roles.items():
        temporary.track_placeholder(manager, name, role)
    return SimpleNamespace(manager=manager, roles=roles, pending=pending)


async def test_saving_the_same_card_retires_only_its_receipt_before_publication(profiles):
    result = await cards.save_character_card(_request({"character_card_name": "Lan", "charaData": {"name": "Lan"}}))
    assert result["success"]
    profiles.manager.asave_characters.assert_awaited_once_with({"猫娘": profiles.roles})
    assert not profiles.pending("Lan")


@pytest.mark.parametrize("payload", [
    {"model_type": "pngtuber", "idle_image": "/user_pngtuber/avatar/idle.png"},
    {"live2d_idle_animation": ""},
])
async def test_model_save_retires_the_receipt_before_publication(profiles, payload):
    response = await live2d_models.update_catgirl_l2d("Lan", _request({**payload, "apply_runtime": False}))
    assert response.status_code == 200 and json.loads(response.body)["success"]
    profiles.manager.asave_characters.assert_awaited_once()
    assert not profiles.pending("Lan")


async def test_invalid_model_does_not_adopt_a_placeholder(profiles):
    response = await live2d_models.update_catgirl_l2d("Lan", _request({"model_type": "pngtuber"}))
    assert response.status_code == 400
    profiles.manager.asave_characters.assert_not_awaited()
    assert profiles.pending("Lan")


async def test_skipped_idle_update_does_not_adopt_a_placeholder(profiles):
    role = profiles.roles["Lan"]
    role["_reserved"]["avatar"] = {"model_type": "live3d"}
    temporary.track_placeholder(profiles.manager, "Lan", role)
    response = await live2d_models.update_catgirl_l2d("Lan", _request({"live2d_idle_animation": ""}))
    assert json.loads(response.body)["skipped"] == "current_model_is_not_live2d"
    profiles.manager.asave_characters.assert_not_awaited()
    assert profiles.pending("Lan")


async def test_an_interrupted_save_never_rearms_the_old_receipt(profiles):
    profiles.manager.asave_characters.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await cards.save_character_card(_request({"character_card_name": "Lan", "charaData": {"name": "Lan"}}))
    assert not profiles.pending("Lan")
    assert profiles.pending("Other")
