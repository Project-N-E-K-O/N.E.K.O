"""Confirmed local playback can ornament a new cover without starting classification."""

import asyncio
import base64
from datetime import timedelta
from unittest.mock import Mock

import pytest
from starlette.websockets import WebSocketState

from config.music_settings import MUSIC_CONTEXT_RECENT_SECONDS, MUSIC_MOOD_CACHE_TTL_SECONDS
from main_logic import hobby_ledger, music_context
from main_logic.hobby_ledger import HobbyLedger
from main_logic.music_playback import handle_music_playback_state
from main_logic.role_runtime import work_music
from tests.unit.test_installed_life import _handoff_controller, _show, _waiting_writer
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_installed_work import _say
from utils import music_mood


@pytest.fixture
def cache(monkeypatch):
    monkeypatch.setenv("NEKO_MUSIC_MOOD_ENABLED", "1")
    local = music_mood.MusicMoodClassifier()
    local.classify = Mock(side_effect=AssertionError("unexpected classification"))
    monkeypatch.setattr(music_mood, "classifier", local)
    yield local
    local.classify.assert_not_called()


def _play(owner, cache, category="joyful", *, number=1, state="playing", confidence=0.75, ttl=600, started=None):
    manager = owner.manager
    manager._toolkit_is_builtin = lambda: True
    track = dict(name="Private track", artist="Private artist", netease_id=number)
    key = music_mood.mood_track_id(number, track["name"], track["artist"])
    if category:
        data = dict(category=category, valence=0, arousal=0.5, confidence=confidence)
        result = music_mood.normalize(key, data, "lyrics_text_model")
        cache.cache[key] = (cache.clock() + ttl, "", result)
    assert handle_music_playback_state(manager, dict(
        state=state, track=track, playback_window_id="Private window",
        playback_id=f"Private playback {number}", playback_started_at=number if started is None else started,
    ), websocket=manager.websocket)


def _motifs(work):
    return {name for name, path in hobby_ledger._ORNAMENTS.items() if path in work.content}


@pytest.mark.asyncio
@pytest.mark.parametrize("opening", [True, False])
@pytest.mark.parametrize("ttl", [MUSIC_CONTEXT_RECENT_SECONDS, MUSIC_MOOD_CACHE_TTL_SECONDS])
async def test_long_playback_outlives_recent_history_but_still_needs_fresh_classification(
    desk, cache, monkeypatch, opening, ttl,
):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        assert HobbyLedger(*studio.identity).prefer("favorite", "cover")
        if not opening:
            _say(owner, "/neko work")
            await studio.settle()
            assert not _motifs(studio.work)

        cache.clock = lambda: now[0]
        # The client clock need not agree with the server clock.
        _play(owner, cache, "calm", ttl=ttl, started=4_000_000_000_000)
        receipt = owner.manager._music_confirmed_state
        monkeypatch.setattr(work_music, "time", lambda: receipt["confirmed_at"] + now[0])
        # A single playing receipt, no refresh while the song continues.
        now[0] += 900
        assert music_context.music_context_state(owner.manager, now=work_music.time()) is receipt
        if opening:
            _say(owner, "/neko work")
        else:
            studio._checkpoint()
        await studio.settle()
        assert studio.work.stage == (1 if opening else 2)
        assert _motifs(studio.work) == ({"waves"} if ttl > now[0] else set())
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_work_opens_distinct_covers_and_reopens_originals_next_day(desk, cache, tmp_path):
    open_role, _, now, day = desk
    completed = set()
    for category, expected in [(None, set()), ("joyful", {"bars"}), ("calm", {"waves"})]:
        root = tmp_path / str(category)
        owner, studio = open_role(root=root)
        ledger = HobbyLedger(*studio.identity)
        assert ledger.prefer("favorite", "cover")
        try:
            if category:
                _play(owner, cache, category)
            _say(owner, "/neko work")
            await studio.settle()
            first = studio.work
            assert _motifs(first) == expected
            now[0] += 900
        finally:
            await owner.aclose()
        day[0] += timedelta(days=1)
        other, resumed = open_role(root=root)
        try:
            _play(other, cache, "calm" if category == "joyful" else "joyful")
            _say(other, "/neko work")
            await resumed.settle()
            assert resumed.work.id == first.id and resumed.work.seconds == 900
            now[0] += 1800
            _say(other, "/neko leisure")
            await resumed.settle()
            saved = ledger.read()
            assert saved.complete and _motifs(saved) == expected
            completed.add(saved.content)
            other.manager.render_chat_blocks.assert_not_awaited()
            await _show(other, "/neko show cover")
            card, = other.manager.render_chat_blocks.await_args.args[0]
            assert base64.b64decode(card["url"].split(",")[1]).decode() == saved.content
            raw = ledger.path.read_bytes()
            assert all(value not in raw for value in (b"Private", b"netease:", b"joyful", b"calm"))
        finally:
            await other.aclose()
            day[0] -= timedelta(days=1)
    assert len(completed) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["same", "reenter", "restart", "switch", "window", "renewed", "reload"])
async def test_only_a_blank_cover_in_its_first_seat_can_take_later_music(desk, cache, boundary):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        assert HobbyLedger(*studio.identity).prefer("favorite", "cover")
        _say(owner, "/neko work")
        await studio.settle()
        draft = studio.work
        assert draft.kind == "cover" and not _motifs(draft)
        now[0] += 300
        if boundary == "restart":
            await owner.aclose()
            owner, studio = open_role()
            _say(owner, "/neko work")
        elif boundary == "reenter":
            _say(owner, "/neko leisure")
            _say(owner, "/neko work")
        elif boundary == "switch":
            _say(owner, "/neko journal")
            await studio.settle()
            _say(owner, "/neko cover")
        elif boundary in ("window", "renewed"):
            _handoff_controller(owner, boundary)
        elif boundary == "reload":
            owner.manager._reload_generation = owner.reload_generation + 1
        await studio.settle()
        _play(owner, cache, "calm")
        cache.peek = Mock(wraps=cache.peek)
        now[0] += 600
        studio._checkpoint()
        await studio.settle()
        assert studio.work.id == draft.id and studio.work.seconds == 900
        assert _motifs(studio.work) == ({"waves"} if boundary == "same" else set())
        assert cache.peek.call_count == int(boundary == "same")
        _play(owner, cache, "joyful", number=2)
        now[0] += 900
        studio._checkpoint()
        await studio.settle()
        assert _motifs(studio.work) == ({"waves"} if boundary == "same" else set())
        assert cache.peek.call_count == int(boundary == "same")
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["none", "pause", "resume", "song", "window", "renewed", "reload"])
async def test_recheck_playback_after_waiting_for_the_write_lock(desk, cache, monkeypatch, boundary):
    open_role, _, _, _ = desk
    owner, studio = open_role()
    try:
        ledger = HobbyLedger(*studio.identity)
        assert ledger.prefer("favorite", "cover")
        _say(owner, "/neko desk")
        await studio.settle()
        _play(owner, cache)
        with _waiting_writer(ledger, monkeypatch) as waiting:
            _say(owner, "/neko work")
            await asyncio.wait_for(waiting.wait(), 2)
            if boundary in ("pause", "resume"):
                _play(owner, cache, state="paused")
                if boundary == "resume":
                    _play(owner, cache)
            elif boundary == "song":
                _play(owner, cache, "calm", number=2)
            elif boundary in ("window", "renewed"):
                _handoff_controller(owner, boundary)
            elif boundary == "reload":
                owner.manager._reload_generation = owner.reload_generation + 1
        await studio.settle()
        assert studio.work.kind == "cover"
        assert _motifs(ledger.read()) == ({"bars"} if boundary == "none" else set())
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", [
    "no_cache", "disabled", "weak", "paused", "buffering", "ended", "wrong_track", "error", "old_window",
    "disconnected", "client_state", "application_state", "future", "nonfinite", "bad_start",
])
async def test_unusable_music_does_not_block_work_or_colour_it(desk, cache, monkeypatch, boundary):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        assert HobbyLedger(*studio.identity).prefer("favorite", "cover")
        _play(owner, cache, None if boundary == "no_cache" else "joyful",
              state=boundary if boundary in ("paused", "buffering", "ended") else "playing",
              confidence=0.1 if boundary == "weak" else 0.75)
        if boundary == "disabled":
            monkeypatch.setenv("NEKO_MUSIC_MOOD_ENABLED", "0")
        elif boundary == "disconnected":
            music_context.clear_music_playback_connection(owner.manager, owner.manager.websocket)
        elif boundary in ("client_state", "application_state"):
            setattr(owner.manager.websocket, boundary, WebSocketState.DISCONNECTED)
        elif boundary == "future":
            owner.manager._music_confirmed_state["confirmed_at"] += 3600
        elif boundary == "nonfinite":
            owner.manager._music_confirmed_state["confirmed_at"] = float("-inf")
        elif boundary == "bad_start":
            owner.manager._music_confirmed_state["playback_started_at"] = float("inf")
        elif boundary == "wrong_track":
            cache.cache["netease:1"][2]["track_id"] = "netease:2"
        elif boundary == "error":
            cache.peek = Mock(side_effect=RuntimeError("cache unavailable"))
        elif boundary == "old_window":
            _handoff_controller(owner, "window")
        _say(owner, "/neko work")
        await studio.settle()
        now[0] += 900
        studio._checkpoint()
        await studio.settle()
        assert studio.work.kind == "cover" and studio.work.stage == 2 and studio.work.seconds == 900
        assert not _motifs(studio.work)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_explicit_cover_selection_uses_only_its_own_roles_playback(desk, cache):
    open_role, *_ = desk
    a, left = open_role()
    b, right = open_role("b")
    try:
        for owner in (a, b):
            _say(owner, "/neko work")
            _say(owner, "/neko journal")
        await asyncio.gather(left.settle(), right.settle())
        _play(a, cache, "intense")
        _play(b, cache, "tender", number=2)
        for owner in (a, b):
            _say(owner, "/neko cover")
        await asyncio.gather(left.settle(), right.settle())
        assert _motifs(left.work) == {"bars"}
        assert _motifs(right.work) == {"waves"}
    finally:
        await asyncio.gather(a.aclose(), b.aclose())
