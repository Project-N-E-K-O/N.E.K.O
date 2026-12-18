"""Ordinary openings up to the local decision, without delivery or generation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_chat import contracts, decisions, service
from main_logic.proactive_chat.attention import DispatchSkipped, Opportunity
from main_logic.role_runtime import expression, install_work, runtime
from tests.unit.test_installed_work import _say
from tests.unit.test_proactive_attention import _manager, pool


@pytest.fixture
def clock(pool, monkeypatch):
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_: None)
    monkeypatch.setattr(service, "_should_fetch_activity_snapshot", lambda *_: False)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    monkeypatch.setattr(service, "OmniRealtimeClient", SimpleNamespace)
    yield [0.0]
    assert pool.snapshot()["proactive"]["attempts"] == 0


def _desk(clock, name="Yui", key="a"):
    manager = _manager(name, key)
    manager.is_active, manager.session = True, SimpleNamespace()
    owner = runtime.get_runtime(manager)
    expression.install(owner)
    install_work.install(owner)
    work = owner.component("work")
    work.clock = lambda: clock[0]
    work.select("leisure")
    return work


async def _opening(work):
    manager = work.owner.manager
    name = manager.lanlan_name
    checks = []

    async def stop_before_delivery(*, still_allowed, **kwargs):
        checks.append([still_allowed() for _ in range(3)])
        return False

    manager.trigger_voice_proactive_nudge = stop_before_delivery
    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name=name, voice_mode=True),
        config_manager=SimpleNamespace(), session_manager={name: manager},
        character_data=("Local", name, None, None, None, {}, None, None, None),
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=SimpleNamespace,
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
    )
    assert manager.state.phase.value == "idle"
    if not checks:
        reason = (contracts.PROACTIVE_REASON_PASS_DISABLED if work.read()["initiative"] == "quiet"
                  else contracts.PROACTIVE_REASON_PASS_THROTTLED)
        assert result.body["reason_code"] == reason
        return False
    assert checks == [[True, True, True]]
    return True


_TIMES = [0, 15, 30, 45, 60]


@pytest.mark.asyncio
@pytest.mark.parametrize("placeholder", ["music", "meme"])
async def test_empty_feed_and_context_do_not_claim_a_leisure_opening(clock, monkeypatch, placeholder):
    from main_logic.proactive_chat import sources

    desk = _desk(clock)
    try:
        command = contracts.ProactiveChatCommand(lanlan_name="Yui")
        monkeypatch.setattr(sources, "fetch_neko_community_feed", AsyncMock(return_value={
            "success": True, "posts": [],
        }))
        _, community = await sources._fetch_source("community", command=command, lanlan_name="Yui", log=None)
        assert community and community["links"] == []
        legacy = decisions._select_weighted_sources(
            "Yui", ["community"], {"community": community}, has_reminiscence=False,
        )
        assert legacy.weights == {"community": 1.0} and not legacy.suppressed
        for available, reflection in [
            ({"community": community}, False),
            ({"community": dict(community, formatted_content="No posts")}, False),
            ({}, True),
        ]:
            with pytest.raises(DispatchSkipped) as empty:
                decisions._select_weighted_sources(
                    "Yui", list(available), available, has_reminiscence=reflection,
                    opening=Opportunity.capture(desk.owner.manager),
                )
            assert empty.value.reason == contracts.PROACTIVE_REASON_PASS_SOURCE_EMPTY

        clock[0] = 15
        _, deferred = await sources._fetch_source(placeholder, command=command, lanlan_name="Yui", log=None)
        selection = decisions._select_weighted_sources(
            "Yui", [placeholder], {placeholder: deferred}, has_reminiscence=False,
            opening=Opportunity.capture(desk.owner.manager),
        )
        assert selection.weights.keys() - selection.suppressed == {placeholder}
    finally:
        await desk.owner.aclose()


@pytest.mark.asyncio
async def test_steady_reflection_cannot_displace_the_only_renderable_topic(clock, monkeypatch):
    desk = _desk(clock)
    monkeypatch.setattr(decisions, "_recent_proactive_chat_entries", lambda _: [
        (decisions.time.time(), "recent", "home"),
    ])
    monkeypatch.setattr(decisions, "_reminiscence_usage_entries", lambda _: [])
    home = {"links": [{"title": "Local candidate", "url": "https://example.invalid/item"}]}
    try:
        selection = decisions._select_weighted_sources(
            "Yui", ["home"], {"home": home}, has_reminiscence=True,
            opening=Opportunity.capture(desk.owner.manager),
        )
        assert selection.weights["reminiscence"] > selection.weights["home"]
        assert "home" not in selection.suppressed
        assert "reminiscence" not in selection.suppressed
        selected = service._round_robin_phase1_links(["home"], {"home": home}, total=1)
        assert selected["home"][0]["title"] == "Local candidate"
    finally:
        await desk.owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual, mood, expected", [
    ("quiet", "playful", []),
    ("silent", "playful", []),
    ("steady", None, [0, 45]),
    ("active", None, _TIMES),
    ("default", "playful", _TIMES),
    ("default", "restful", []),
    ("steady", "playful", [0, 45]),
    ("active", "restful", _TIMES),
    ("default", "distressed", []),
    ("active", "distressed", _TIMES),
    ("work", "playful", []),
])
async def test_service_opens_at_the_effective_leisure_pace(clock, manual, mood, expected):
    desk = _desk(clock)
    try:
        if mood == "distressed":
            desk.owner.manager._master_emotion = SimpleNamespace(latest=SimpleNamespace(
                valence=-0.94, arousal=0.72, confidence=0.97))
        elif mood:
            desk.observe(mood)
        if manual == "silent":
            desk.control("quiet", True)
        elif manual == "work":
            desk.control("initiative", "active")
            desk.select("work")
        else:
            desk.control("initiative", manual)
        admitted = []
        for now in _TIMES:
            clock[0] = now
            if await _opening(desk):
                admitted.append(now)
        assert admitted == expected
    finally:
        await desk.owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mood", ["playful", "restful"])
async def test_role_mood_expires_to_steady_without_changing_a_peer(clock, mood):
    desk, peer = _desk(clock), _desk(clock, "Pine", "b")
    try:
        desk.observe(mood)
        peer.control("initiative", "active")
        for now in (0, 15):
            clock[0] = now
            assert await _opening(desk) is (mood == "playful")
            assert await _opening(peer)
        clock[0] = 89.999
        assert desk.disposition() == mood
        for offset in _TIMES:
            clock[0] = 90 + offset
            assert desk.disposition() is None
            assert await _opening(desk) is (offset in (0, 45))
            assert await _opening(peer)
    finally:
        await desk.owner.aclose()
        await peer.owner.aclose()


@pytest.mark.asyncio
async def test_feedback_limits_new_candidates_not_queries_or_replies(clock):
    desk = _desk(clock)
    try:
        desk.observe("playful")
        assert await _opening(desk)
        _say(desk.owner, "不要更频繁")
        accept = install_work.capture_feedback(desk.owner)
        assert accept({"source": "request", "initiative": "steady"})
        # A new playful observation does not undo the user's request.
        clock[0] = 15
        desk.observe("playful")
        assert not await _opening(desk)
        clock[0] = 45
        opening = Opportunity.capture(desk.owner.manager)
        assert opening.current() and opening.allowed() and opening.allowed()
        assert await _opening(desk)
        clock[0] = 75
        assert not await _opening(desk)
        clock[0] = 90
        assert desk.read()["initiative"] == "active"
        assert await _opening(desk)
    finally:
        await desk.owner.aclose()


@pytest.mark.asyncio
async def test_text_candidates_keep_the_freshest_available_source_and_share_voice_spacing(clock, monkeypatch):
    desk = _desk(clock)
    weights = {"home": 0.3, "music": 0.4, "meme": 0.2, "news": 0.1}
    sources = {name: ["local"] for name in weights}
    monkeypatch.setattr(decisions, "_compute_source_weights", lambda name, candidates: weights)

    def shortlist(*, followup=False):
        opening = Opportunity.capture(desk.owner.manager)
        selection = decisions._select_weighted_sources(
            "Yui", list(sources), sources, has_reminiscence=False, opening=opening, followup=followup,
        )
        return selection.weights.keys() - selection.suppressed

    try:
        assert shortlist() == {"music"}
        clock[0] = 15
        assert not await _opening(desk)
        assert shortlist(followup=True) == {"home", "music", "meme"}
        clock[0] = 45
        sources["music"] = []
        assert shortlist() == {"home"}
        desk.observe("playful")
        clock[0] = 60
        sources["music"] = ["local"]
        assert shortlist() == {"home", "music", "meme"}
        clock[0] = 75
        assert await _opening(desk)
        with pytest.raises(DispatchSkipped) as refusal:
            shortlist()
        assert refusal.value.reason == contracts.PROACTIVE_REASON_PASS_THROTTLED
        clock[0] = 90
        sources.clear()
        with pytest.raises(DispatchSkipped) as empty:
            shortlist()
        assert empty.value.reason == contracts.PROACTIVE_REASON_PASS_SOURCE_EMPTY
        # A decayed candidate alone must not consume the last available opening.
        sources.update(dict.fromkeys(weights, None))
        sources["news"] = ["old"]
        with pytest.raises(DispatchSkipped) as decayed:
            shortlist()
        assert decayed.value.reason == contracts.PROACTIVE_REASON_PASS_SOURCE_EMPTY
        assert await _opening(desk)
    finally:
        await desk.owner.aclose()
