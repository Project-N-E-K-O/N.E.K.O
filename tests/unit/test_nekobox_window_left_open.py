"""The window she walks away from, and her lunch break on a day at work (owner, 12-05).

A window she leaves open is not left open all night: after it has stood open
``routine.walk_away_linger_seconds`` with nobody at it, it is closed for her,
as one more thing that comes at its time between her moments. She is back at
the same window only when she is back sooner. On a day at work, whether she
closes the window when the lunch break is over is drawn per day from the seed.

Stand-ins for stack, page and her model as in ``test_nekobox_engine``; the run
directory and its record are real files below ``tmp_path``.
"""
from __future__ import annotations

import datetime as dt

import pytest

from tests.nekobox import snapshots
from tests.nekobox.config import Routine, RunConfigError, load_run_config, parse_run_config
from tests.nekobox.engine import Engine, plan_fingerprint, walk_away_linger_seconds
from tests.nekobox.frontend.headless import Turn
from tests.nekobox.schedule import BACK_TO_WORK_HOWS, PlannedSession, back_to_work, build_plan, summarize
from tests.nekobox.simuser.persona import load_persona
from tests.nekobox.simuser.simulated_user import BACK_TO_WORK_TEXT
from tests.unit.test_nekobox_downtime import _engine, _events, _inside, _night, _session
from tests.unit.test_nekobox_engine import OPEN, FakePage, FakeStack, blocks, her, leave, say, wait


def _close_time(engine: Engine, session: PlannedSession) -> float:
    """When the window she walked away from in ``session`` is to be closed for her: from when she left."""
    left = dt.datetime.fromisoformat(_events(engine, "her_leave")[-1]["sim_time"]).timestamp()
    return left + walk_away_linger_seconds(engine.config.seed, session.session_id, engine.config.routine.walk_away_linger_seconds)


def _at(event: dict) -> float:
    return dt.datetime.fromisoformat(event["sim_time"]).timestamp()


def _plan(config):
    return build_plan(config, load_persona(config.persona, calendar=config.calendar))


# ------------------------------------------------------------------- the window closed for her


class _OneOnItsWay(FakePage):
    """A message is still on its way when the window is closed: it comes out with the close."""

    async def close(self) -> list[Turn]:
        if self.connected:
            self._pushed.append(Turn(kind="unsolicited", text="on its way", end_marker="turn end"))
        return await super().close()


async def test_the_window_she_walked_away_from_is_closed_for_her_when_it_has_stood_open_long_enough(tmp_path):
    engine = _engine(tmp_path, page=_OneOnItsWay(), steps=[OPEN, say("m1"), leave("walk_away"), OPEN, say("m2"), leave()])
    engine.config.proactive.enabled = True
    engine.config.proactive.max_requests_per_linger = 2
    first, second = _session(hour=19), _session("d01-late_night", hour=23, kind="late_night")
    engine.plan = [first, second]
    assert await engine._run_session(first) is True
    # Open, nobody at it, and a time to close it: drawn for this moment, 35 to 90 minutes after she left.
    close_at = _close_time(engine, first)
    left = _at(_events(engine, "her_leave")[0])
    assert engine.front.connected and engine._window_close_at == pytest.approx(close_at)
    assert 35 * 60 <= close_at - left <= 90 * 60
    assert _events(engine, "window_left_open")[0]["closes_at"] == dt.datetime.fromtimestamp(close_at).isoformat(timespec="seconds")
    moments = engine.recorder.read_stream("simuser_moments")
    assert dt.datetime.fromisoformat(moments[0]["window_closes_at"]).timestamp() == pytest.approx(close_at, abs=1.0)
    await engine._reach(dt.datetime.fromtimestamp(close_at + 60), why="test")
    # Closed at its time; NEKO had spoken into it before that, and one more was on its way as it closed:
    # all of it is what she has not seen yet, kept with the rest of her state between moments.
    closed = _events(engine, "window_closed_for_her")
    assert len(closed) == 1 and _at(closed[0]) == pytest.approx(close_at, abs=1.0) and not engine.front.connected
    assert closed[0]["open_minutes"] == pytest.approx((close_at - left) / 60.0, abs=0.1)
    assert [event["ending"] for event in _events(engine, "page_closed")] == ["left_open_too_long"]
    assert engine._counts["windows_closed_for_her"] == 1 and engine._window_close_at is None
    requests = _events(engine, "proactive_request")
    assert len(requests) == 2 and all(_at(event) <= close_at for event in requests)
    assert [text for _epoch, _seq, text in engine._her["unseen"]] == ["are you there?", "are you there?", "on its way"]
    assert engine._fresh == []
    assert await engine._run_session(second) is True
    # She is told how long it stood open and when it was closed, and sees what came.
    block = blocks(engine)[1]
    minutes = round((close_at - left) / 60.0)
    closed_clock = dt.datetime.fromtimestamp(close_at).strftime("%H:%M")
    assert "你没关窗口就走开了" in block and f"你走开后聊天窗口又开了 {minutes} 分钟，{closed_clock} 关掉了。" in block
    assert "你走开之后它发来 3 条（你现在才看到）" in block
    assert block.endswith("聊天窗口现在是关着的。") and "还是你走开时那个" not in block
    # She opens it again: a new window.
    assert engine.recorder.read_stream("simuser_moments")[1]["found"] == "closed" and engine.front.log.count("open") == 2


async def test_back_before_the_window_is_closed_she_is_at_the_same_window_and_how_she_leaves_decides_anew(tmp_path):
    steps = [
        OPEN, say("m1"), leave("walk_away"),
        say("m2"), wait(60), say("m3"), leave("close_window"),
        OPEN, say("m4"), leave("walk_away"),
    ]
    engine = _engine(tmp_path, steps=steps)
    first = _session(hour=19)
    # Back twenty minutes after she sat down the first time: the window has not stood open long enough.
    second = PlannedSession(session_id="d01-late_night", day=1, kind="late_night", start=first.start + dt.timedelta(minutes=20))
    third = _session("d02-morning", day=2, hour=8, kind="morning")
    engine.plan = [first, second, third]
    assert await engine._run_session(first) is True
    first_close = _close_time(engine, first)
    assert await engine._run_session(second) is True
    block = blocks(engine)[1]
    assert "聊天窗口一直开着，还是你走开时那个。" in block and "关掉了" not in block
    moments = engine.recorder.read_stream("simuser_moments")
    assert moments[1]["found"] == "open"
    # Her hour at the window took her past the time the first leaving drew: nothing closed it under her.
    assert engine.sim_epoch() > first_close and not _events(engine, "window_closed_for_her")
    assert engine.front.sent == ["m1", "m2", "m3"] and engine.front.log.count("open") == 1
    # She closed it herself this time: nothing is left to close for her, and the record says so.
    assert engine._window_close_at is None and moments[1]["window_closes_at"] is None
    assert [event["ending"] for event in _events(engine, "page_closed")] == ["close_window"]
    # The next morning she walks away from a new window: the time is drawn anew, for that moment, from that leaving.
    assert await engine._run_session(third) is True
    third_close = _close_time(engine, third)
    assert engine._window_close_at == pytest.approx(third_close)
    await engine._reach(dt.datetime.fromtimestamp(third_close + 600), why="test")
    closed = _events(engine, "window_closed_for_her")
    assert len(closed) == 1 and _at(closed[0]) == pytest.approx(third_close, abs=1.0)
    assert closed[0]["session_id"] == third.session_id and not engine.front.connected


async def test_a_close_that_comes_after_the_day_ends_comes_after_its_end_and_a_resume_keeps_it(tmp_path):
    first = _engine(tmp_path, steps=[OPEN, say("m1"), leave("walk_away")], days=2)
    first._started_real = 1.0
    late = PlannedSession(session_id="d01-late_night", day=1, kind="late_night", start=dt.datetime(2027, 3, 2, 3, 30))
    first.plan, first.downtimes = [late], []
    assert await first._run_session(late) is True
    close_at = _close_time(first, late)
    assert close_at > first.day_end(1).timestamp()
    # One stretch past both: the day's end comes first, then the close, at its time.
    await first._reach(dt.datetime(2027, 3, 2, 6, 0), why="test")
    order = [event["event"] for event in _events(first, "day_end", "window_closed_for_her")]
    assert order == ["day_end", "window_closed_for_her"]
    assert _events(first, "day_end")[0]["sim_time"] == "2027-03-02T04:00:00"
    assert _at(_events(first, "window_closed_for_her")[0]) == pytest.approx(close_at, abs=1.0)
    # The day ended with the window open: its checkpoint keeps the window and when it is to be closed.
    day, checkpoint = snapshots.latest_resumable(first.run_dir)
    assert day == 1 and checkpoint["window_session"] == late.session_id
    assert checkpoint["window_close_at"] == pytest.approx(close_at)
    closed_then = dict(first._her)

    # Resumed from that day's end: the window is put back and closed at the same time as before.
    second = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    second.plan, second.downtimes = first.plan, first.downtimes
    second._prepare_resume()
    second.stack, second.front = FakeStack(), FakePage()
    her(second, begin=False)
    second._take_up_her_side()
    await second._start_stack(second.sim_now(), why="resumed")
    await second._put_back_what_was_open()
    assert second.front.connected and second._window_close_at == pytest.approx(close_at)
    await second._reach(dt.datetime(2027, 3, 2, 6, 0), why="test")
    # The close before the resume went with the half day that was set aside; this one is the record's only.
    closed = _events(second, "window_closed_for_her")
    assert len(closed) == 1 and _at(closed[0]) == pytest.approx(close_at, abs=1.0)
    # What she knows of it between her moments goes into the checkpoint and comes back out of it.
    assert second._her["window_closed_at"] == closed_then["window_closed_at"] is not None
    third = Engine(second.config, run_dir=tmp_path / "third", log=lambda _line: None)
    third.recorder, third.ledger = second.recorder, second.ledger
    her(third, begin=False)
    third._resume_simuser = second._her_checkpoint()
    third._take_up_her_side()
    assert third._her["window_closed_at"] == second._her["window_closed_at"]


@pytest.mark.parametrize(
    ("how", "delay", "closed_first"),
    [("lid", 600.0, False), ("shutdown", 600.0, False), ("lid", 3 * 3600.0, True), ("shutdown", 3 * 3600.0, True)],
)
async def test_the_lid_or_the_shutdown_and_the_close_whichever_comes_first_counts(tmp_path, how, delay, closed_first):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("walk_away"), leave()])
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    engine.plan, engine.downtimes = [first, second], [_night(first, how=how, delay=delay)]
    assert await engine._run_session(first) is True
    close_at = _close_time(engine, first)
    await engine._after_session(first)
    # Whichever came first, nothing is left to close for her once the night has come.
    assert engine._window_close_at is None
    assert await engine._run_session(second) is True
    closed = _events(engine, "window_closed_for_her")
    block = blocks(engine)[1]
    found = engine.recorder.read_stream("simuser_moments")[1]["found"]
    if closed_first:
        # Closed for her at its time; the night came after, to a closed window.
        assert len(closed) == 1 and _at(closed[0]) == pytest.approx(close_at, abs=1.0)
        night = _events(engine, "lid_closed" if how == "lid" else "app_stopped")[0]
        assert _at(night) > close_at
        if how == "lid":
            assert night["window_open"] is False
        assert "关掉了" in block and found == "closed"
    else:
        # The night came first: nothing is closed for her afterwards.
        assert closed == [] and engine._window_close_at is None and "关掉了" not in block
        if how == "lid":
            # The window stayed open under the closed lid: she finds it as she left it.
            assert found == "open" and "聊天窗口一直开着，还是你走开时那个。" in block
        else:
            # It went with the application.
            assert found == "closed" and "夜里电脑关了机" in block
    assert ("夜里电脑合上了" if how == "lid" else "夜里电脑关了机") in block


async def test_a_crash_with_nobody_there_before_the_close_takes_the_window_and_the_close_with_it(tmp_path):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("walk_away"), leave()])
    first, second = _session(hour=19), _session("d01-late_night", hour=23, kind="late_night")
    engine.plan, engine.downtimes = [first, second], [_inside(first, "crash", at=20 * 60.0)]
    assert await engine._run_session(first) is True
    close_at = _close_time(engine, first)
    await engine._reach(first.start + dt.timedelta(minutes=25), why="test")
    # Killed under it: the window went with the application, and nothing is left to close for her.
    assert engine.stack.lifecycle == ["kill"] and not engine.front.connected
    assert engine._window_close_at is None
    assert await engine._run_session(second) is True
    assert engine.sim_epoch() > close_at and not _events(engine, "window_closed_for_her")
    block = blocks(engine)[1]
    assert "这期间软件闪退过一次" in block and "关掉了" not in block


# ------------------------------------------------------------------- the lunch break on a day at work


def test_whether_she_closes_the_window_back_to_work_after_lunch_is_drawn_per_working_day_the_same_each_time():
    config = load_run_config("eighteen_days")
    seen: set[str] = set()
    mixed = []
    for seed in range(1, 7):
        config.seed = seed
        plan, again = _plan(config), _plan(config)
        assert [session.to_dict() for session in plan.sessions] == [session.to_dict() for session in again.sessions]
        for session in plan.sessions:
            if session.kind == "noon" and session.day not in plan.home:
                assert session.back_to_work in BACK_TO_WORK_HOWS
            else:
                # A lunch break at home (working from home) is not going back to work, nor is any other moment.
                assert session.back_to_work == ""
        drawn_here = {session.back_to_work for session in plan.sessions if session.back_to_work}
        seen |= drawn_here
        if drawn_here == set(BACK_TO_WORK_HOWS):
            mixed.append(seed)
    assert seen == set(BACK_TO_WORK_HOWS) and mixed
    # A lunch break at home is not going back to work, whatever the draw.
    lunches = [PlannedSession(session_id=f"d0{day}-noon", day=day, kind="noon", start=dt.datetime(2027, 3, day, 12, 30)) for day in (1, 2)]
    assert [session.back_to_work for session in back_to_work(lunches, home={2}, seed=7, close_probability=1.0)] == ["close_window", ""]
    config.seed = mixed[0]
    plan = _plan(config)
    marked = [session.back_to_work for session in plan.sessions if session.back_to_work]
    # It is in the plan and in its fingerprint; the chance decides it, and nothing else of the plan moves.
    assert all("back_to_work" in session.to_dict() for session in plan.sessions)
    assert summarize(plan.sessions, days=config.days)["back_to_work"] == {how: marked.count(how) for how in BACK_TO_WORK_HOWS}
    stripped = [{key: value for key, value in session.to_dict().items() if key != "back_to_work"} for session in plan.sessions]
    for chance, only in ((0.0, "walk_away"), (1.0, "close_window")):
        config.routine.back_to_work_close_probability = chance
        other = _plan(config)
        assert {session.back_to_work for session in other.sessions if session.back_to_work} == {only}
        assert [{key: value for key, value in session.to_dict().items() if key != "back_to_work"} for session in other.sessions] == stripped
        assert other.downtimes == plan.downtimes
        assert plan_fingerprint(other.sessions, other.downtimes) != plan_fingerprint(plan.sessions, plan.downtimes)


@pytest.mark.parametrize("how", BACK_TO_WORK_HOWS)
async def test_her_lunch_block_on_a_day_at_work_ends_with_how_she_leaves_it(tmp_path, how):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave(how), leave()])
    noon = PlannedSession(session_id="d01-noon", day=1, kind="noon", start=dt.datetime(2027, 3, 1, 12, 20), back_to_work=how)
    evening = _session()
    engine.plan = [noon, evening]
    assert await engine._run_session(noon) is True
    assert await engine._run_session(evening) is True
    lunch, home = blocks(engine)
    assert lunch.endswith("\n" + BACK_TO_WORK_TEXT[how]) and "午休完" not in home
    assert [moment["back_to_work"] for moment in engine.recorder.read_stream("simuser_moments")] == [how, None]


# ------------------------------------------------------------------- the configuration


def test_how_long_the_window_stands_open_is_a_range_in_the_routine_and_drawn_per_moment():
    assert Routine().walk_away_linger_seconds == (2100.0, 5400.0) and Routine().back_to_work_close_probability == 0.5
    raw = {"name": "x", "start": "2027-03-01T07:30:00"}
    config = parse_run_config({**raw, "routine": {"walk_away_linger_seconds": [600, 1200], "back_to_work_close_probability": 0.25}})
    assert config.routine.walk_away_linger_seconds == (600, 1200) and config.routine.back_to_work_close_probability == 0.25
    for routine, message in (
        ({"walk_away_linger_seconds": [-60, 600]}, "nothing negative"),
        ({"walk_away_linger_seconds": [1200, 600]}, "wrong way round"),
        ({"back_to_work_close_probability": 1.5}, "between 0 and 1"),
    ):
        with pytest.raises(RunConfigError, match=message):
            parse_run_config({**raw, "routine": routine})
    drawn = [walk_away_linger_seconds(7, f"d{day:02d}-evening", (2100.0, 5400.0)) for day in range(1, 30)]
    assert all(2100.0 <= seconds <= 5400.0 for seconds in drawn) and len(set(drawn)) == len(drawn)
    assert drawn == [walk_away_linger_seconds(7, f"d{day:02d}-evening", (2100.0, 5400.0)) for day in range(1, 30)]
    assert walk_away_linger_seconds(8, "d01-evening", (2100.0, 5400.0)) != drawn[0]
