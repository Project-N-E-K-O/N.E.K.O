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


@pytest.mark.parametrize("change", ["turn", "input", "session", "reload", "retire"])
def test_successful_first_send_outlives_only_the_turn(monkeypatch, change):
    from main_logic.role_runtime import composition, runtime

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(music, "_resolve_track", resolved)
    owner = manager()
    owner.session = object()
    owner.lanlan_name = "A"
    owner.character_basic_config = {"A": {"_reserved": {"character_uid": "a" * 32}}}
    first = []

    async def receive(payload):
        first.append(payload["op"])
        if payload["op"] != "play":
            return
        if change == "input":
            runtime.interrupt(owner)
        elif change == "session":
            owner.session = object()
        elif change == "reload":
            owner._reload_generation = 1
        elif change == "retire":
            runtime.retire(owner)

    owner._music_playback_websocket = SimpleNamespace(send_json=receive)
    result = asyncio.run(music.play(owner, {"song": "A"}, lambda: bool(first) and change == "turn"))
    assert first == ["play"] and owner.sent == []
    assert result.status == "handed_to_player"
    assert not hasattr(owner, "_music_confirmed_state")
    if change in ("turn", "input"):
        assert owner._toolkit_music_handed_name == "A"
        assert asyncio.run(music.stop(owner, {}, lambda: False)).status == "stopped"
        assert owner._toolkit_music_handed_name is None
    else:
        assert getattr(owner, "_toolkit_music_handed_name", None) is None


@pytest.mark.parametrize("older", ["play", "stop"])
def test_late_send_cannot_replace_a_newer_song_or_repeat_on_another_window(monkeypatch, older):
    monkeypatch.setattr(music, "_resolve_track", resolved)
    owner = manager()
    owner._toolkit_music_handed_name = "previous"
    first = []

    async def receive(payload):
        first.append(payload.get("name", payload["op"]))
        if len(first) == 1:
            await music.play(owner, {"song": "B"}, lambda: False)

    owner._music_playback_websocket = SimpleNamespace(send_json=receive)
    result = asyncio.run(getattr(music, older)(owner, {"song": "A"}, lambda: False))
    assert first == ["A" if older == "play" else "stop", "B"]
    assert owner.sent == ["play"]
    assert owner._toolkit_music_handed_name == "B"
    assert result.status == ("handed_to_player" if older == "play" else "stopped")


def test_no_receipt_for_a_failed_first_send_overtaken_by_a_new_turn(monkeypatch):
    monkeypatch.setattr(music, "_resolve_track", resolved)
    owner = manager()
    stale = False

    async def fail(payload):
        nonlocal stale
        stale = True
        raise RuntimeError("closed")

    owner._music_playback_websocket = SimpleNamespace(send_json=fail)
    assert asyncio.run(music.play(owner, {"song": "A"}, lambda: stale)).status == "stale"
    assert owner.sent == []
    assert getattr(owner, "_toolkit_music_handed_name", None) is None


def test_second_send_cannot_restore_a_track_the_first_player_already_ended(monkeypatch):
    from main_logic.music_context import record_music_playback

    monkeypatch.setattr(music, "_resolve_track", resolved)
    owner = manager()
    owner._music_playback_websocket = owner.websocket

    async def receive(payload):
        record_music_playback(
            owner, state="ended", name=payload["name"], artist="", netease_id=None, owner_key=("w", "p"),
        )

    owner.websocket = SimpleNamespace(send_json=receive)
    assert asyncio.run(music.play(owner, {"song": "A"}, lambda: False)).status == "handed_to_player"
    assert owner.sent == ["play"]
    assert owner._toolkit_music_handed_name is None
