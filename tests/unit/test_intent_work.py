"""Run the actual work actions after a synthetic semantic decision, with no model I/O."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from main_logic.proactive_chat.attention import Opportunity
from main_logic.role_runtime import expression, install_work, intent_work, runtime
from tests.unit.test_installed_work import _role, _say

pytestmark = pytest.mark.unit


@pytest.fixture
async def workspace(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    owner = _role()
    desk = owner.component("work")
    now = [400.007]
    desk.clock = desk.timer._clock = lambda: now[0]
    try:
        yield owner, desk, now
    finally:
        await owner.aclose()


def _offer(owner, line, source="text"):
    runtime.interrupt(owner.manager)
    turn = expression.Turn(owner, line, source, owner.input_revision)
    owner.component("expression").prepare(turn)
    return intent_work.capture(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("line, source", [
    ("一起工作吧", "text"), ("陪我把给甲方的最后两张图赶出来", "voice"),
])
async def test_request_moves_to_work_without_arming_a_timer(workspace, line, source):
    owner, desk, _ = workspace
    _say(owner, "/neko leisure")
    offer = _offer(owner, line, source)
    assert desk.mode == "leisure"
    opening = Opportunity.capture(owner.manager)
    assert await offer.apply("work_start", {}, "request")
    assert desk.mode == "work" and not desk.timer.timer_in_use()
    assert not opening.current() and not Opportunity.capture(owner.manager).allowed()
    assert await _offer(owner, "忙完了，咱们放松一会").apply("work_leisure", {}, "request")
    assert desk.mode == "leisure" and Opportunity.capture(owner.manager).allowed()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase, seconds", [("focus", 900), ("rest", 300)])
async def test_timer_receipts_follow_real_state(workspace, phase, seconds):
    owner, desk, now = workspace
    offer = _offer(owner, "先给我留一小段时间", "voice")
    receipt = await offer.apply("work_timer", {"operation": phase, "duration_s": seconds}, "request")
    assert f"00:{seconds // 60:02}:00" in receipt
    assert desk.timer.interval().phase == phase and desk.timer.interval().remaining_s == seconds
    now[0] += 30
    assert await _offer(owner, "先停在这儿").apply("work_timer", {"operation": "pause"}, "request")
    assert desk._wake is None and desk.timer.read().paused
    now[0] += 20
    assert await _offer(owner, "接着刚才的").apply("work_timer", {"operation": "resume"}, "request")
    assert desk.timer.interval().remaining_s == pytest.approx(seconds - 30, rel=0, abs=1e-9)
    assert await _offer(owner, "不用再算时间了").apply("work_timer", {"operation": "stop"}, "request")
    assert desk.mode == "work" and not desk.timer.timer_in_use() and desk._wake is None
    assert not await _offer(owner, "再停一次").apply("work_timer", {"operation": "stop"}, "request")


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [
    {"operation": "focus"}, {"operation": "rest", "duration_s": None},
    {"operation": "focus", "duration_s": 0}, {"operation": "focus", "duration_s": True},
    {"operation": "focus", "duration_s": "15"}, {"operation": "stop", "duration_s": 60},
])
async def test_missing_or_ambiguous_timer_data_never_uses_the_default(workspace, args):
    owner, desk, _ = workspace
    assert await _offer(owner, "能帮我掐个时间吗").apply("work_timer", args, "request") is None
    assert desk.mode is None and not desk.timer.timer_in_use()
    install_work.selected.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_new_start_receipt_for_an_existing_timer(workspace):
    owner, desk, _ = workspace
    started = await _offer(owner, "来一轮专注").apply(
        "work_timer", {"operation": "focus", "duration_s": "default"}, "request",
    )
    assert "00:25:00" in started
    first = desk.timer.interval()
    refused = await _offer(owner, "重新计十秒").apply(
        "work_timer", {"operation": "focus", "duration_s": 10}, "request",
    )
    assert refused is None  # A repeated semantic start must not replace a running interval.
    assert first == desk.timer.interval()
    install_work.selected.assert_awaited_once_with("focus")
    install_work.selected.return_value = False
    reader = _say(owner, "/neko focus")
    await desk._pending
    assert json.loads(reader())["timer_request"] == "not_started"
    assert first == desk.timer.interval()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["other_input", "session_ended", "mode", "reload"])
async def test_slow_preference_read_cannot_commit_after_change(workspace, change):
    owner, desk, _ = workspace
    started, release = asyncio.Event(), asyncio.Event()

    async def selected(_):
        started.set()
        await release.wait()
        return True

    owner.manager.session = object()
    install_work.selected.side_effect = selected
    task = asyncio.create_task(_offer(owner, "开个十五分钟的表").apply(
        "work_timer", {"operation": "focus", "duration_s": 900}, "request",
    ))
    try:
        await asyncio.wait_for(started.wait(), 1)
        if change == "other_input":
            _say(owner, "不需要了")
        elif change == "session_ended":
            runtime.session_ended(owner.manager, owner.manager.session)
        elif change == "mode":
            desk.select("leisure")
        else:
            owner.manager._reload_generation = owner.reload_generation + 1
    finally:
        release.set()
    assert await task is None and not desk.timer.timer_in_use() and desk.mode != "work"


@pytest.mark.asyncio
async def test_pause_on_deadline_keeps_the_earned_reminder(workspace):
    owner, desk, now = workspace
    await _offer(owner, "给我五分钟").apply(
        "work_timer", {"operation": "focus", "duration_s": 300}, "request",
    )
    wake = desk._wake
    now[0] = desk.timer.interval().deadline
    assert not desk.control("pause") and not wake.cancelled()
    desk._elapsed()
    await desk._notify
    desk._elapsed()
    owner.manager.send_status.assert_awaited_once()


@pytest.mark.asyncio
async def test_only_temporary_adjustments_can_be_autonomous(workspace):
    owner, desk, now = workspace
    _say(owner, "/neko leisure")
    for key, args in (
        ("work_length", {"length": "expanded"}),
        ("work_start", {}),
        ("work_timer", {"operation": "rest", "duration_s": 300}),
    ):
        assert await _offer(owner, "累了").apply(key, args, "context") is None
    assert desk.mode == "leisure" and not desk.timer.timer_in_use() and desk.length == "default"
    offer = _offer(owner, "窗边有只鸟")
    assert await offer.apply("work_feedback", {"length": "brief", "duration_s": 10}, "context") is None
    assert desk.read()["length"] == "brief"
    now[0] += 10
    assert desk.read()["length"] == "default"
    assert await _offer(owner, "之后请把前因后果讲全").apply("work_length", {"length": "expanded"}, "request")
    assert await _offer(owner, "我想歇歇").apply(
        "work_feedback", {"length": "brief", "initiative": "quiet"}, "request",
    )
    assert desk.read()["length"] == "expanded" and desk.read()["initiative"] == "quiet"
    assert await _offer(owner, "这会儿你可以随时叫我啦").apply(
        "work_feedback", {"initiative": "resume"}, "request",
    )
    assert desk.read()["initiative"] == "steady"

@pytest.mark.asyncio
async def test_disabled_preference_cannot_report_a_successful_start(workspace):
    owner, desk, _ = workspace
    install_work.selected.return_value = False
    result = await _offer(owner, "来一轮专注").apply(
        "work_timer", {"operation": "focus", "duration_s": "default"}, "request",
    )
    assert "未能" in result and desk.mode is None and not desk.timer.timer_in_use()


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["running", "paused", "bookmark"])
async def test_leisure_never_discards_a_live_timer_or_bookmark(workspace, held):
    from unittest.mock import Mock

    owner, desk, _ = workspace
    _say(owner, "/neko work")
    bookmark = None
    if held == "bookmark":
        bookmark = Mock()
        desk.timer.replace_bookmark(bookmark)
    else:
        _say(owner, "/neko focus")
        await desk._pending
        if held == "paused":
            desk.control("pause")
    assert not desk.can_leave_work()
    before = desk.timer.read()
    receipt = await _offer(owner, "放松一下").apply("work_leisure", {}, "request")
    assert "仍在工作模式" in receipt
    assert desk.mode == "work" and before == desk.timer.read()
    if bookmark is not None:
        bookmark.close.assert_not_called()
    _say(owner, "/neko leisure")
    assert desk.mode == "leisure" and desk.can_leave_work()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["text", "voice"])
@pytest.mark.parametrize("stop, resume", [
    ("先别打扰我", "可以主动找我了"),
    ("please stay quiet for now!", "You can talk to me again."),
    ("等我忙完手上这点再说", "回来啦，你刚想说什么？"),
])
async def test_semantic_pace_changes_wait_for_the_same_decision(workspace, source, stop, resume):
    owner, desk, _ = workspace
    _say(owner, "/neko leisure")
    pause = _offer(owner, stop, source)
    assert "work_feedback" in pause.options
    assert desk.read()["initiative"] == "steady"
    assert await pause.apply("work_feedback", {"initiative": "quiet"}, "request")
    again = _offer(owner, resume, source)
    assert desk.read()["initiative"] == "quiet"
    assert await again.apply("work_feedback", {"initiative": "resume"}, "request")
    assert desk.read()["initiative"] == "steady"


@pytest.mark.asyncio
async def test_explicit_pace_commands_are_local_text_only_and_keep_manual_silence(workspace):
    owner, desk, _ = workspace
    _say(owner, "/neko leisure")
    for line, source in (("/neko quiet", "voice"), ("/neko quiet?", "text"), ("“/neko quiet”", "text")):
        _offer(owner, line, source)
        assert desk.read()["initiative"] == "steady"
    assert _offer(owner, "/neko quiet") is None
    assert desk.read()["initiative"] == "quiet"
    assert _offer(owner, "/neko resume") is None
    assert desk.read()["initiative"] == "steady"
    desk.control("quiet", True)
    _say(owner, "/neko quiet")
    _say(owner, "/neko resume")
    assert desk.read()["initiative"] == "quiet"
    desk.control("quiet", False)
    assert desk.read()["initiative"] == "steady"


@pytest.mark.asyncio
@pytest.mark.parametrize("run_expiry", [False, True])
async def test_expired_bookmark_no_longer_blocks_a_scene_change(workspace, run_expiry):
    owner, desk, now = workspace
    _say(owner, "/neko work")
    note = install_work.work_note.Bookmark(desk, "A live note")
    desk.timer.replace_bookmark(note)
    assert not desk.can_leave_work() and note.current(desk)
    now[0] += install_work.work_note._LIFETIME
    if run_expiry:
        note.close()  # The timer callback clears the body, leaving the stored object.
    assert desk.timer.bookmark is note and not note.current(desk)
    receipt = await _offer(owner, "忙完了").apply("work_leisure", {}, "request")
    assert desk.mode == "leisure" and "已进入休闲" in receipt
    assert not note.body and desk.timer.bookmark is None and desk.can_leave_work()


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [
    "expiry", "query", "leisure", "stop", "replace", "swap", "end", "reload", "peer", "new_start",
])
async def test_pending_command_only_yields_to_replacement_or_lost_ownership(workspace, event):
    owner, desk, now = workspace
    manager = owner.manager
    manager.session = original = object()
    entered, release = asyncio.Event(), asyncio.Event()
    if event == "expiry":
        _say(owner, "/neko focus")
        await desk._pending

    async def selected(_):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return True

    install_work.selected.side_effect = selected
    _say(owner, "/neko rest")
    first = desk._pending
    try:
        await asyncio.wait_for(entered.wait(), 1)
        if event == "expiry":
            now[0] = desk.timer.interval().deadline
            desk._elapsed()
        elif event == "query":
            _say(owner, "/neko timer")
        elif event == "leisure":
            result = await _offer(owner, "放松一下").apply("work_leisure", {}, "request")
            assert desk.mode == "leisure" and "已进入休闲" in result
        elif event == "stop":
            _say(owner, "/neko timer stop")
        elif event == "replace":
            _say(owner, "/neko focus")
            await desk._pending
        elif event == "new_start":
            await _offer(owner, "换成一轮专注").apply(
                "work_timer", {"operation": "focus", "duration_s": 45}, "request",
            )
        elif event == "swap":
            manager.session = object()
        elif event == "end":
            manager.session = None
            runtime.session_ended(manager, original)
            manager.session = original
        elif event == "reload":
            manager._reload_generation = owner.reload_generation + 1
        elif event == "peer":
            runtime.session_ended(manager, object())
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
    interval = desk.timer.interval()
    if event in ("query", "expiry", "peer"):
        assert interval and interval.phase == "rest" and interval.remaining_s == 300
    elif event in ("replace", "new_start"):
        assert interval and interval.phase == "focus"
        assert interval.remaining_s == (1500 if event == "replace" else 45)
    else:
        assert interval is None


@pytest.mark.asyncio
async def test_new_explicit_quiet_request_can_shorten_a_prior_one(workspace):
    owner, desk, now = workspace
    _say(owner, "/neko leisure")
    for duration in (1800, 60):
        offer = _offer(owner, "临时调整")
        assert await offer.apply("work_feedback", {"initiative": "quiet", "duration_s": duration}, "request")
        now[0] += 10
    for level, source in (("quiet", "context"), ("steady", "request")):
        assert not await _offer(owner, "下一轮").apply(
            "work_feedback", {"initiative": level, "duration_s": 1}, source,
        )
    now[0] += 49
    assert desk.read()["initiative"] == "quiet"
    now[0] += 1
    assert desk.read()["initiative"] == "steady"


@pytest.mark.asyncio
async def test_explicit_stop_cannot_be_reinterpreted_by_the_same_turn(workspace):
    owner, desk, now = workspace
    _say(owner, "/neko leisure")
    _say(owner, "/neko quiet")
    assert install_work.capture_feedback(owner) is None
    now[0] += 89
    assert desk.read()["initiative"] == "quiet"
    now[0] += 1
    assert desk.read()["initiative"] == "steady"


@pytest.mark.asyncio
async def test_timer_focus_uses_the_interval_identity_and_not_ticks_or_passive_work_mode(workspace):
    owner, desk, now = workspace
    _say(owner, "/neko work")
    first = _offer(owner, "hello")
    assert not first.focus and first.event is None
    await first.apply("work_timer", {"operation": "focus", "duration_s": 180}, "request")
    live = _offer(owner, "hello")
    assert live.focus and live.event == ("timer", desk.timer.interval().revision)
    now[0] += 5
    assert _offer(owner, "hello").event == live.event
    desk.control("pause")
    paused = _offer(owner, "hello")
    assert paused.focus and paused.event is None
    desk.control("resume")
    assert _offer(owner, "hello").event != live.event
    now[0] += 200
    stopped = _offer(owner, "hello")
    assert not stopped.focus and stopped.event is None
