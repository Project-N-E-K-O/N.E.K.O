"""Immediate changes on accepted text. All work facts use existing local state."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main_logic.proactive_chat.attention import Opportunity
from tests.unit.test_installed_work import _role, _say


@pytest.fixture
def leisure(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    now = [0.0]
    owner = _role()
    work = owner.component("work")
    work.clock = lambda: now[0]
    _say(owner, "/neko leisure")
    return owner, work, now


def test_leisure_holds_optional_openings_only(leisure):
    owner, work, now = leisure
    offered = Opportunity.capture(owner.manager)
    assert offered.allowed()
    work.observe("restful")
    assert not offered.allowed() and not Opportunity.capture(owner.manager).allowed()
    assert json.loads(_say(owner, "继续。")())["length"] == "brief"
    now[0] = 90
    assert Opportunity.capture(owner.manager).allowed()
    work.observe("playful")
    assert work.read()["initiative"] == "active"
    _say(owner, "不要更频繁")
    assert work.read()["initiative"] == "steady"
    _say(owner, "先别打扰我")
    assert not Opportunity.capture(owner.manager).allowed()
    _say(owner, "可以主动找我了")
    assert Opportunity.capture(owner.manager).allowed()
    owner.manager._master_emotion = SimpleNamespace(latest=SimpleNamespace(
        valence=-0.94, arousal=0.72, confidence=0.97))
    assert not Opportunity.capture(owner.manager).allowed()
    work.control("initiative", "active")
    assert Opportunity.capture(owner.manager).allowed()
    assert work.disposition() == "playful"


@pytest.mark.parametrize("cause", ["restful", "distressed"])
def test_declining_more_openings_cannot_raise_a_quiet_level(leisure, cause):
    owner, work, _ = leisure
    if cause == "restful":
        work.observe("restful")
    else:
        owner.manager._master_emotion = SimpleNamespace(latest=SimpleNamespace(
            valence=-0.94, arousal=0.72, confidence=0.97))
    assert work.read()["initiative"] == "quiet"
    _say(owner, "不要更频繁")
    assert work.read()["initiative"] == "quiet"
    assert not Opportunity.capture(owner.manager).allowed()
    work.control("initiative", "active")
    _say(owner, "不要更频繁")
    assert work.read()["initiative"] == "active"
    _say(owner, "先别打扰我")
    assert work.read()["initiative"] == "quiet"


@pytest.mark.parametrize("resume", [False, True])
def test_declining_more_openings_preserves_an_existing_quiet_window(leisure, resume):
    owner, work, now = leisure
    _say(owner, "先别打扰我")
    now[0] = 2
    _say(owner, "不要更频繁")
    now[0] = 3
    assert work.read()["initiative"] == "quiet"
    assert not Opportunity.capture(owner.manager).allowed()
    if resume:
        _say(owner, "可以主动找我了")
        assert Opportunity.capture(owner.manager).allowed()
        return

    now[0] = 89
    assert not Opportunity.capture(owner.manager).allowed()
    now[0] = 90
    assert Opportunity.capture(owner.manager).allowed()
    work.observe("playful")
    _say(owner, "不要更频繁")
    assert work.read()["initiative"] == "steady"


def test_feedback_expiry_is_independent_and_manual_choice_wins(leisure):
    owner, work, now = leisure
    _say(owner, "你插话太多了")
    now[0] = 30
    first = _say(owner, "说短点")
    assert json.loads(first())["length"] == "brief"
    assert not Opportunity.capture(owner.manager).allowed()
    now[0] = 90
    assert Opportunity.capture(owner.manager).allowed()
    assert json.loads(first())["length"] == "brief"
    now[0] = 120
    assert json.loads(first())["length"] == "default"
    _say(owner, "你插话太多了，回复太长了")
    assert work.read()["length"] == "brief" and not Opportunity.capture(owner.manager).allowed()
    _say(owner, "/neko length expanded")
    _say(owner, "你的回复太长了")
    assert work.read()["length"] == "expanded"
    _say(owner, "/neko work")
    _say(owner, "/neko leisure")
    assert Opportunity.capture(owner.manager).allowed()
    assert work.read()["length"] == "expanded"


@pytest.mark.parametrize("line", ["我不觉得你插话太多了", "你回复太长了这句话翻译一下", "“说短点”", "你回复太长了吗？"])
def test_no_guessing_from_quotes_questions_or_long_sentences(leisure, line):
    owner, work, _ = leisure
    _say(owner, line)
    assert work.read()["length"] == "default" and Opportunity.capture(owner.manager).allowed()


def test_work_music_uses_the_live_song_and_only_a_cached_mood(leisure, monkeypatch):
    from utils.music_mood import classifier

    owner, work, _ = leisure
    peek = Mock(return_value={"category": "joyful", "source": "lyrics_text_model", "confidence": 0.97})
    monkeypatch.setattr(classifier, "peek", peek)
    monkeypatch.setattr(classifier, "classify", Mock(side_effect=AssertionError("new request")))
    owner.manager._music_confirmed_state = {"state": "playing", "name": "A", "artist": "Local"}
    read = _say(owner, "/neko work")
    assert json.loads(read())["listening"] == {"title": "A", "artist": "Local", "mood": "joyful"}
    peek.return_value = None
    owner.manager._music_confirmed_state = {"state": "playing", "name": "B"}
    assert json.loads(read())["listening"] == {"title": "B"}
    owner.manager._music_confirmed_state["state"] = "paused"
    assert "listening" not in json.loads(read())
    assert peek.call_count == 2
    classifier.classify.assert_not_called()
