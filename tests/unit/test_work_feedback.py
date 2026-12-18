"""Immediate stops and late decisions share a role-local clock and input scope."""

import asyncio

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main_logic.proactive_chat.attention import Opportunity
from main_logic.role_runtime import expression, runtime
from main_logic.role_runtime.install_work import capture_feedback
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


def _request(owner, text, **change):
    """Simulate the structured output, never classify the sample by its wording."""
    read = _say(owner, text)
    accept = capture_feedback(owner)
    assert accept is not None
    accept({"source": "request", **change})
    return read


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
    _request(owner, "不要更频繁", initiative="steady")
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
    _request(owner, "不要更频繁", initiative="steady")
    assert work.read()["initiative"] == "quiet"
    assert not Opportunity.capture(owner.manager).allowed()
    work.control("initiative", "active")
    _request(owner, "不要更频繁", initiative="steady")
    assert work.read()["initiative"] == "active"
    _say(owner, "先别打扰我")
    assert work.read()["initiative"] == "quiet"


@pytest.mark.parametrize("resume", [False, True])
def test_declining_more_openings_preserves_an_existing_quiet_window(leisure, resume):
    owner, work, now = leisure
    _say(owner, "先别打扰我")
    now[0] = 2
    _request(owner, "不要更频繁", initiative="steady")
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
    _request(owner, "不要更频繁", initiative="steady")
    assert work.read()["initiative"] == "steady"


def test_feedback_expiry_is_independent_and_manual_choice_wins(leisure):
    owner, work, now = leisure
    _request(owner, "你插话太多了", initiative="quiet")
    now[0] = 30
    first = _request(owner, "说短点", length="brief")
    assert json.loads(first())["length"] == "brief"
    assert not Opportunity.capture(owner.manager).allowed()
    now[0] = 90
    assert Opportunity.capture(owner.manager).allowed()
    assert json.loads(first())["length"] == "brief"
    now[0] = 120
    assert json.loads(first())["length"] == "default"
    _request(owner, "你插话太多了，回复太长了", initiative="quiet", length="brief")
    assert work.read()["length"] == "brief" and not Opportunity.capture(owner.manager).allowed()
    _say(owner, "/neko length expanded")
    _request(owner, "你的回复太长了", length="brief")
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


def test_ready_result_withdraws_only_the_old_opening(leisure):
    owner, work, now = leisure
    peer = _role("b")
    peer.component("work").select("leisure")
    _say(owner, "我想一个人待个十分钟。")
    earlier = Opportunity.capture(owner.manager)
    accept = capture_feedback(owner)
    again = capture_feedback(owner)
    now[0] = 4
    assert accept({"source": "request", "initiative": "quiet", "duration_s": 600})
    assert not again({"source": "request", "initiative": "active"})
    assert not earlier.current() and owner.input_revision == earlier.turn
    assert not Opportunity.capture(owner.manager).allowed()
    assert Opportunity.capture(peer.manager).allowed()
    now[0] = 600
    assert Opportunity.capture(owner.manager).allowed() and not earlier.current()
    assert work.read()["length"] == "default"


@pytest.mark.parametrize("case", [
    "other_input", "interrupt", "length_control", "switch_twice", "session_swap",
    "ended_and_reused", "reload", "retired", "late", "rollback",
])
def test_revoked_results_do_not_reappear(leisure, case):
    owner, work, now = leisure
    manager = owner.manager
    manager.session = original = SimpleNamespace()
    _say(owner, "这会儿多来陪我说会话")
    accept = capture_feedback(owner)
    if case == "other_input":
        _say(owner, "算了")
    elif case == "interrupt":
        runtime.interrupt(manager)
    elif case == "length_control":
        work.control("length", "natural")
    elif case == "switch_twice":
        work.select("work")
        work.select("leisure")
    elif case == "session_swap":
        manager.session = SimpleNamespace()
    elif case == "ended_and_reused":
        manager.session = None
        runtime.session_ended(manager, original)
        manager.session = original
    elif case == "reload":
        manager._reload_generation = owner.reload_generation + 1
    elif case == "retired":
        runtime.retire(manager)
    elif case == "late":
        now[0] = 90
    else:
        now[0] = -1
    assert not accept({"source": "request", "initiative": "active"})
    assert work.read()["initiative"] == "steady"


def test_old_session_exit_cannot_cancel_the_next_session(leisure):
    owner, work, _ = leisure
    owner.manager.session = previous = SimpleNamespace()
    _say(owner, "我还没想好")
    first = capture_feedback(owner)
    owner.manager.session = SimpleNamespace()
    _say(owner, "能多来点话题吗")
    second = capture_feedback(owner)
    runtime.session_ended(owner.manager, previous)
    assert not first({"source": "context", "initiative": "quiet"})
    assert second({"source": "request", "initiative": "active"})
    assert work.read()["initiative"] == "active"


def test_context_cannot_undo_explicit_feedback_or_manual_settings(leisure):
    owner, work, now = leisure
    _request(owner, "主动一点，先这样保持半小时", initiative="active", duration_s=1800)
    _say(owner, "聊会儿")
    assert capture_feedback(owner)({"source": "context", "initiative": "steady", "length": "brief"})
    assert work.read()["initiative"] == "active" and work.read()["length"] == "brief"
    now[0] = 90
    assert work.read()["initiative"] == "active" and work.read()["length"] == "default"
    _request(owner, "还是照旧吧", initiative="resume")
    assert work.read()["initiative"] == "steady"
    _say(owner, "/neko length expanded")
    assert capture_feedback(owner) is None
    work.control("initiative", "steady")
    _say(owner, "今天好累")
    assert not capture_feedback(owner)({"source": "context", "initiative": "quiet", "length": "brief"})
    assert work.read()["initiative"] == "steady" and work.read()["length"] == "expanded"
    work.control("length", "default")
    work.control("initiative", "default")
    assert work.read()["initiative"] == "steady" and work.read()["length"] == "default"


@pytest.mark.parametrize("decision", [
    "好啊", {}, {"source": "request", "initiative": "active", "length": "x"},
    {"source": "context", "length": "brief", "duration_s": 91},
    {"source": "context", "initiative": "resume", "length": "natural"},
    {"source": "request", "initiative": "quiet", "duration_s": 1801},
    {"source": "request", "initiative": "quiet", "duration_s": True},
    {"source": "request", "initiative": "quiet", "permanent": True},
])
def test_invalid_receipts_are_atomic_and_consumed(leisure, decision):
    owner, work, _ = leisure
    _say(owner, "今天咋样")
    accept = capture_feedback(owner)
    before = work.revision
    assert not accept(decision) and work.revision == before
    assert not accept({"source": "request", "length": "brief"})
    assert work.read()["initiative"] == "steady" and work.read()["length"] == "default"


@pytest.mark.asyncio
async def test_voice_stop_does_not_wait_for_a_reader_and_can_be_extended(leisure):
    owner, work, now = leisure
    owner.manager.session = SimpleNamespace()
    expression.capture_voice_input(owner.manager)("先别出声。")
    await asyncio.sleep(0)  # Original call_soon for accepted transcripts.
    assert work.read()["initiative"] == "quiet"
    assert capture_feedback(owner)({"source": "request", "initiative": "quiet", "duration_s": 120})
    now[0] = 100
    assert work.read()["initiative"] == "quiet"
    _say(owner, "先别打扰我")
    assert not capture_feedback(owner)({"source": "request", "initiative": "active"})
    _say(owner, "晚点去散步")
    assert not capture_feedback(owner)({"source": "context", "initiative": "active"})
    assert work.read()["initiative"] == "quiet"
    _request(owner, "来和我聊聊天吧", initiative="active")
    assert work.read()["initiative"] == "active"
    expression.capture_voice_input(owner.manager)("先别打扰我")
    _say(owner, "改主意了")
    await asyncio.sleep(0)
    assert work.read()["initiative"] == "active"


def test_callback_cannot_be_captured_after_a_manual_change(leisure):
    owner, work, _ = leisure
    _say(owner, "今天好冷")
    work.control("quiet", True)
    assert capture_feedback(owner) is None
    _say(owner, "/neko work")
    _say(owner, "今天好冷")
    assert capture_feedback(owner) is None
    assert work.read()["initiative"] == "quiet"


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
