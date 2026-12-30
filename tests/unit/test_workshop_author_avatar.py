import asyncio
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from main_routers.workshop_router import author_avatar, ugc
from steamworks import _native_avatar


OWNER = "76561198000000001"
pytestmark = pytest.mark.unit


@pytest.fixture
def steam(monkeypatch):
    client = SimpleNamespace(run_callbacks=Mock())
    monkeypatch.setattr(author_avatar, "get_steamworks", lambda: client)
    monkeypatch.setattr(author_avatar, "_avatars", {})
    monkeypatch.setattr(author_avatar, "_unavailable", {})
    monkeypatch.setattr(ugc, "_ugc_details_cache", {42: {"steamIDOwner": OWNER}})
    # Tests must never call a developer's real Steam client.
    monkeypatch.setattr(_native_avatar, "load_library", Mock(side_effect=OSError))
    return client


@pytest.mark.parametrize("version", ["v017", "v018"])
async def test_workshop_avatar_waits_for_steam_and_shares_png_by_owner(steam, monkeypatch, version):
    def size(utils, image, width, height):
        width._obj.value = height._obj.value = 64
        return True

    def rgba(utils, image, buffer, length):
        buffer[:] = bytes((32, 16, 64, 255)) * (64 * 64)
        return True

    lib = SimpleNamespace(
        SteamAPI_SteamUtils_v010=Mock(return_value=22),
        SteamAPI_ISteamFriends_RequestUserInformation=Mock(return_value=True),
        SteamAPI_ISteamFriends_GetMediumFriendAvatar=Mock(side_effect=[0, 77]),
        SteamAPI_ISteamUtils_GetImageSize=Mock(side_effect=size),
        SteamAPI_ISteamUtils_GetImageRGBA=Mock(side_effect=rgba),
    )
    setattr(lib, f"SteamAPI_SteamFriends_{version}", Mock(return_value=11))
    monkeypatch.setattr(_native_avatar, "load_library", lambda: lib)

    first, second = await asyncio.gather(
        author_avatar.get_workshop_author_avatar(OWNER),
        author_avatar.get_workshop_author_avatar(OWNER),
    )
    assert first.status_code == second.status_code == 200
    assert first.media_type == "image/png"
    assert first.body == second.body
    with Image.open(io.BytesIO(first.body)) as png:
        assert png.size == (64, 64)
        assert png.getpixel((0, 0)) == (32, 16, 64, 255)
    steam.run_callbacks.assert_called_once()
    lib.SteamAPI_ISteamFriends_RequestUserInformation.assert_called_once_with(11, int(OWNER), False)
    lib.SteamAPI_ISteamUtils_GetImageRGBA.assert_called_once()


@pytest.mark.parametrize("owner", ["invalid", "76561198000000002"])
async def test_workshop_avatar_skips_invalid_or_unknown_owners(steam, owner):
    response = await author_avatar.get_workshop_author_avatar(owner)
    assert response.status_code == 404
    _native_avatar.load_library.assert_not_called()


@pytest.mark.parametrize("failure", ["offline", "missing_library", "no_avatar", "timeout"])
async def test_workshop_avatar_falls_back_without_caching_a_broken_image(steam, monkeypatch, failure):
    if failure == "offline":
        monkeypatch.setattr(author_avatar, "get_steamworks", lambda: None)
    elif failure in ("no_avatar", "timeout"):
        monkeypatch.setattr(_native_avatar, "request_avatar", lambda owner: failure == "timeout")
        monkeypatch.setattr(_native_avatar, "read_medium_avatar", lambda owner: None)
        monkeypatch.setattr(author_avatar, "_AVATAR_TIMEOUT", 0.05)

    response = await author_avatar.get_workshop_author_avatar(OWNER)
    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    assert OWNER not in author_avatar._avatars
    assert OWNER in author_avatar._unavailable
