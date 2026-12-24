"""Normal role registration and ordinary work commands, with no live services."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import expression, install_work, runtime


def _role(key="a"):
    manager = SimpleNamespace(
        lanlan_name=key,
        character_basic_config={key: {"_reserved": {"character_uid": key * 32}}},
        user_language="zh-CN", send_status=AsyncMock(return_value=True),
    )
    owner = runtime.get_runtime(manager)
    if owner is not None:
        expression.install(owner)
        install_work.install(owner)
    return owner


def _say(owner, text, source="text"):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, text, source)


def test_work_not_loaded_when_explicitly_disabled(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert _role() is None


def test_independent_modes_and_read_only_transcription(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    a, b = _role(), _role("b")
    av, bv = a.component("work"), b.component("work")
    a.manager._master_emotion = SimpleNamespace(latest=SimpleNamespace(
        valence=-0.65, arousal=0.42, confidence=0.77, source_excerpt="private"))
    stale = _say(a, "一起工作吧")
    assert json.loads(stale())["initiative"] == "quiet"
    assert json.loads(stale())["user_affect"]["valence"] == -0.65
    assert "private" not in stale() and av.disposition() is None
    a.manager._master_emotion.latest = None
    assert "user_affect" not in json.loads(stale())
    assert bv.read()["mode"] is None
    _say(a, "/neko leisure", "voice")
    assert stale() is None and av.mode == "work"
    _say(b, "/neko length brief")
    _say(b, "/neko leisure")
    bv.observe("playful")
    assert bv.read()["initiative"] == "active"
    assert bv.read()["length"] == "brief"
    bv.clock = lambda: bv._expires
    assert bv.read()["initiative"] == "steady"
    bv.control("quiet", True)
    latest = _say(b, "/neko game together")
    assert json.loads(latest())["initiative"] == "quiet"
    assert av.read()["length"] == "default"
    runtime.retire(b.manager)
    assert latest() is None and a.current()


# Adding 90 and taking it away again rounds above this reading.
ROUNDED_TICK = 8102.2


def test_a_disposition_counts_on_the_tick_it_was_observed(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    assert (ROUNDED_TICK + 90.0) - 90.0 > ROUNDED_TICK
    desk = _role().component("work")
    now = [ROUNDED_TICK]
    desk.clock = lambda: now[0]
    desk.observe("playful")
    assert desk.disposition() == "playful"
    now[0] = ROUNDED_TICK - 1
    assert desk.disposition() is None
    now[0] = ROUNDED_TICK + 90.0
    assert desk.disposition() is None


@pytest.mark.asyncio
async def test_timer_pauses_stops_and_publishes_only_one_notification(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    now = [0.0]
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now[0]))
    a = _role()
    desk = a.component("work")
    response = _say(a, "/neko focus")
    assert json.loads(response())["timer_request"] == "pending"
    await desk._pending
    assert json.loads(response())["remaining_s"] == 1500
    now[0] = 100
    desk.control("pause")
    now[0] += 40
    assert desk.read()["work"]["remaining_s"] == 1400
    desk.control("resume")
    now[0] += 1400
    desk._elapsed()
    await desk._notify
    desk._elapsed()
    assert desk.read()["work"]["phase"] == "rest"
    a.manager.send_status.assert_awaited_once_with("这轮专注结束啦，伸个懒腰吧。")
    _say(a, "/neko rest")
    await desk._pending
    _say(a, "/neko leisure")
    assert desk.read()["work"] is None and desk._wake is None
    _say(a, "/neko focus")
    await a.aclose()
    await asyncio.sleep(0)
    assert desk._wake is None and desk.timer.interval() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("phase, outcome", [
    ("focus", "resume"), ("rest", "resume"), ("focus", "expire"), ("rest", "retire"),
])
async def test_deadline_during_reload_keeps_only_the_original_window(monkeypatch, phase, outcome):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    now = 0.0
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now))
    owner = _role()
    desk = owner.component("work")
    try:
        _say(owner, "/neko " + phase)
        await desk._pending
        now = desk.timer.read().deadline
        original_wake = desk._wake
        owner.manager._reload_pending = True
        desk._elapsed()
        retry = desk._wake
        assert retry is not None and retry is not original_wake
        owner.manager.send_status.assert_not_awaited()
        if outcome == "retire":
            runtime.retire(owner.manager)
            assert retry.cancelled()
            return
        if outcome == "expire":
            now += 30
            desk._elapsed()
            assert desk._wake is None
        else:
            now += 10
        owner.manager._reload_pending = False
        desk._elapsed()
        if outcome == "resume":
            await desk._notify
            desk._elapsed()
            owner.manager.send_status.assert_awaited_once()
        else:
            owner.manager.send_status.assert_not_awaited()
        assert desk._wake is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_explicit_off_keeps_seated_work_available(monkeypatch):
    from utils import preferences

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_FOCUS_TIMER", raising=False)
    local = AsyncMock(return_value={"companionFocus": False})
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", local)
    a = _role()
    _say(a, "/neko work")
    reader = _say(a, "/neko focus")
    desk = a.component("work")
    await desk._pending
    assert json.loads(reader())["timer_request"] == "not_started"
    assert desk.mode == "work" and not desk.timer.timer_in_use()
    await a.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["work", "leisure", "game"])
async def test_default_work_context_only_on_requests(monkeypatch, mode):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    owner = _role()
    try:
        desk = owner.component("work")
        assert json.loads(_say(owner, "/neko " + mode)())["mode"] == mode
        ordinary = _say(owner, "今天的云很好看")
        assert expression.with_advice(TurnContext(), ordinary).request_ephemeral() is None

        assert json.loads(_say(owner, "/neko length brief")())["length"] == "brief"
        for source in ("text", "voice"):
            reader = _say(owner, "为什么天空是蓝色的？", source)
            for base in (TurnContext(), TurnContext(ephemeral=HumanMessage(content="recall"))):
                assert expression.with_advice(base, reader).request_ephemeral() is base.ephemeral
        assert desk.read()["mode"] == mode and desk.read()["length"] == "brief"
        assert json.loads(_say(owner, "/neko desk")())["length"] == "brief"
        assert json.loads(_say(owner, "你的作品做到哪了？")())["mode"] == mode
        assert json.loads(_say(owner, "番茄钟还剩多久？")())["mode"] == mode
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_feedback_keeps_local_state_and_respects_context_policy(monkeypatch, explicit):
    if explicit:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    else:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    owner = _role()
    try:
        _say(owner, "/neko leisure")
        assert json.loads(_say(owner, "说短点")())["length"] == "brief"
        assert json.loads(_say(owner, "先别打扰我")())["initiative"] == "quiet"
        expression.register(owner, "topic", lambda turn: lambda: "topic fact")
        projected = _say(owner, "另一件事").project(1536).splitlines()
        assert projected[0] == "topic fact"
        if explicit:
            assert json.loads(projected[1])["reply_length"] == "brief"
        else:
            assert len(projected) == 1
        assert owner.component("work").read()["initiative"] == "quiet"
    finally:
        await owner.aclose()


# ---------------------------------------------------------------------------
# Merged from test_work_action_settings.py
# ---------------------------------------------------------------------------

# Local desk controls and saved proactive preferences have separate lifetimes.

from main_logic.proactive_chat.attention import Opportunity
from main_logic.self_settings import service
from main_logic.self_settings.registry import SETTING_SPECS
from tests.unit.test_self_settings import isolated_env


@pytest.mark.asyncio
async def test_persistent_preset_and_temporary_role_pause_do_not_overwrite_each_other(isolated_env, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = isolated_env["mgr"]
    manager.character_basic_config = {"Lanlan": {"_reserved": {"character_uid": "a" * 32}}}
    owner = runtime.get_runtime(manager)
    prefs = isolated_env["prefs"]

    async def apply(preset):
        result = await service._apply_setting_mutation(
            SETTING_SPECS["proactive.mode"], preset, character_name="Lanlan", lang="zh",
            via="tool", session_manager=isolated_env["sm"], ledger=isolated_env["ledger"],
        )
        assert result["success"]

    try:
        _say(owner, "/neko leisure")
        _say(owner, "/neko proactive pause")
        await apply("frequent")
        assert prefs.settings["proactiveChatEnabled"] is True
        assert not Opportunity.capture(manager).allowed()
        await apply("off")
        before = prefs.snapshot()
        _say(owner, "/neko proactive resume")
        _say(owner, "/neko length brief")
        assert owner.component("work").read()["length"] == "brief"
        assert prefs.settings["proactiveChatEnabled"] is False
        assert prefs.snapshot() == before
    finally:
        await owner.aclose()
