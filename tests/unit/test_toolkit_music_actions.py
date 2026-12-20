"""Role-owned music effects, including the interval between two windows."""

import asyncio
from types import SimpleNamespace

import pytest

from main_logic.toolkit import music

pytestmark = pytest.mark.unit


def manager():
    sent = []

    async def send(payload):
        sent.append(payload["op"])

    return SimpleNamespace(websocket=SimpleNamespace(send_json=send), sent=sent)


async def resolved(song, artist):
    return "ok", {"name": song, "url": "/synthetic"}


def test_reload_completed_during_resolution_does_not_leak_to_the_reconnected_player(monkeypatch):
    owner = manager()

    async def reconnect(song, artist):
        owner._reload_generation = 1
        return await resolved(song, artist)

    monkeypatch.setattr(music, "_resolve_track", reconnect)
    result = asyncio.run(music.play(owner, {"song": "A"}, lambda: False))
    assert result.status == "stale"
    assert owner.sent == []


def test_stop_while_first_window_receives_play_also_supersedes_the_second_window(monkeypatch):
    owner = manager()
    first = []

    async def interrupt(payload):
        first.append(payload["op"])
        if first == ["play"]:
            await music.stop(owner, {}, lambda: False)

    owner._music_playback_websocket = SimpleNamespace(send_json=interrupt)
    monkeypatch.setattr(music, "_resolve_track", resolved)
    asyncio.run(music.play(owner, {"song": "A"}, lambda: False))
    assert first == ["play", "stop"]
    assert owner.sent == ["stop"]
    assert owner._toolkit_music_handed_name is None
    result = asyncio.run(music.play(owner, {"song": "A"}, lambda: False))
    assert result.status == "handed_to_player"
    assert owner.sent == ["stop", "play"]


def test_reloading_owner_skips_lookup_and_stop(monkeypatch):
    owner = manager()
    owner._reload_pending = True
    monkeypatch.setattr(music, "_resolve_track", lambda *_: pytest.fail("unexpected search"))
    assert asyncio.run(music.play(owner, {"song": "A"}, lambda: False)).status == "stale"
    assert asyncio.run(music.stop(owner, {}, lambda: False)).status == "stale"
    assert owner.sent == []
    assert not hasattr(owner, "_toolkit_music_stop_generation")
