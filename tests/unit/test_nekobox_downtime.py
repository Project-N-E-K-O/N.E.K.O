"""What phase 2 added to a nekobox run: the application closed and reopened, days ending, pictures, waiting, resuming.

Stand-ins for stack, page and her model, as in ``test_nekobox_engine``; the run
directory, its record, its snapshots and the picture library are real files
below ``tmp_path``.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import httpx2 as httpx
import pytest

from tests.fake_clock import patch_module_clock
from tests.nekobox import engine as engine_module
from tests.nekobox import records, runctl, snapshots
from tests.nekobox.config import AppClosed, load_run_config
from tests.nekobox.engine import Engine, EngineError, StopRequested, plan_fingerprint
from tests.nekobox.frontend.headless import FrontendError, PartlySentError, Turn
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import (
    PlannedDowntime, PlannedSession, ScheduleError, build_downtimes, build_plan, build_schedule, calendar_schedule, summarize,
)
from tests.nekobox.simuser.persona import load_persona
from tests.nekobox.simuser.context import SimUserContext
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.stack import provision
from tests.nekobox.visuals.library import Library
from tests.unit.test_nekobox_engine import OPEN, START, FakePage, FakeStack, blocks, her, leave, results, say, wait


def _quiet(**values) -> AppClosed:
    """Nothing happens to her computer but what ``values`` say."""
    return AppClosed(**{
        "overnight": ((0.0, 0.0),) * 7, "leaving_for_work": (0.0, 0.0), "restart_probability": 0.0,
        "quit_probability": 0.0, **values,
    })


def _plan(config):
    return build_plan(config, load_persona(config.persona, calendar=config.calendar))


def _drawn(config, *, seed=None):
    persona = load_persona(config.persona, calendar=config.calendar)
    return build_schedule(
        config.routine, run_start=config.start, days=config.days, seed=config.seed if seed is None else seed,
        calendar=calendar_schedule(persona),
    )


# ------------------------------------------------------------------ the plan


def test_what_the_world_does_to_her_computer_never_moves_a_moment_of_hers():
    config = load_run_config("eighteen_days")
    sessions = _drawn(config)
    none, kept_none = build_downtimes(_quiet(), sessions, run_start=config.start, days=18, seed=config.seed)
    assert none == [] and kept_none == sessions
    nights = _quiet(overnight=((1.0, 0.0),) * 7)
    often, kept_often = build_downtimes(nights, sessions, run_start=config.start, days=18, seed=config.seed)
    # Every night that has a moment before it: shut down after the last moment of the day, and back
    # when she next sits down (no time of its own). The moments are where they were.
    assert kept_often == sessions and all(item.kind == "overnight" and item.how == "shutdown" for item in often)
    assert len(often) == len({session.day for session in sessions if session.day < 18})
    by_id = {session.session_id: session for session in sessions}
    for item in often:
        last_of_its_day = [session for session in sessions if session.day == by_id[item.session_id].day][-1]
        assert item.session_id == last_of_its_day.session_id and item.until is None
        assert 120.0 <= item.stop_delay_seconds <= 900.0
    again, _ = build_downtimes(nights, sessions, run_start=config.start, days=18, seed=config.seed)
    assert again == often
    # Closed lids instead: the same nights, the same moments.
    lids, kept_lids = build_downtimes(_quiet(overnight=((0.0, 1.0),) * 7), sessions, run_start=config.start, days=18, seed=config.seed)
    assert kept_lids == sessions and [item.session_id for item in lids] == [item.session_id for item in often]
    assert {item.how for item in lids} == {"lid"}


def test_the_shipped_eighteen_days_have_her_computer_off_asleep_restarted_quit_and_crashed():
    config = load_run_config("eighteen_days")
    plan = _plan(config)
    summary = summarize(plan.sessions, days=config.days, downtimes=plan.downtimes)
    assert summary["app_closed"]["away"] == 1 and summary["app_closed"]["crash"] == 1
    assert summary["app_closed"]["overnight"] > 5 and summary["app_closed"]["work"] > 5
    assert summary["app_closed_how"]["lid"] > 0 and summary["app_closed_how"]["shutdown"] > 0
    away = next(item for item in plan.downtimes if item.kind == "away")
    # Day 12 is the business trip: the computer is off from the evening before until she is home.
    assert away.until == dt.datetime(2027, 3, 12, 21, 45) and away.session_id.startswith("d11-") and away.how == "shutdown"
    # The calendar keeps her from her computer that day until she is home anyway; whatever was drawn before is dropped.
    dropped = [session.session_id for session in plan.drawn if session not in plan.sessions]
    assert all(name.startswith("d12-") for name in dropped)
    assert not any(session.day == 12 and session.start < away.until for session in plan.sessions)
    crash = next(item for item in plan.downtimes if item.kind == "crash")
    session = next(item for item in plan.sessions if item.session_id == crash.session_id)
    assert crash.killed and crash.timed and session.kind == "evening" and session.day > 1
    assert 180.0 <= crash.at_seconds <= 720.0 and 120.0 <= crash.downtime_seconds <= 600.0
    assert not any(item.killed for item in plan.downtimes if item.kind != "crash")
    by_id = {item.session_id: item for item in plan.sessions}
    for item in plan.downtimes:
        if item.kind == "work":
            # She leaves for work after the morning moment of a weekday she is not at home.
            assert by_id[item.session_id].kind == "morning" and by_id[item.session_id].start.weekday() < 5
            assert by_id[item.session_id].day not in plan.home
        if item.kind == "quit":
            day = by_id[item.session_id].day
            assert item.session_id != [session for session in plan.sessions if session.day == day][-1].session_id
        if item.kind == "restart":
            assert 120.0 <= item.at_seconds <= 1200.0 and 120.0 <= item.downtime_seconds <= 360.0
    # At most one closure after a moment.
    after = [item.session_id for item in plan.downtimes if not item.timed]
    assert len(after) == len(set(after))


def test_an_away_day_without_a_session_the_evening_before_hangs_on_the_latest_one():
    config = load_run_config("eighteen_days")
    sessions = [session for session in _drawn(config) if session.day != 11]
    downtimes, kept = build_downtimes(_quiet(away_days=(12,)), sessions, run_start=config.start, days=18, seed=config.seed)
    assert [item.kind for item in downtimes] == ["away"]
    assert downtimes[0].session_id.startswith("d10-")
    assert not any(session.day == 12 and session.start < downtimes[0].until for session in kept)


def _assert_closed_while_away(app_closed, sessions, downtimes, kept, *, first_date):
    """What has to hold of any plan: closures hang on sessions that happen, one after a session at most,
    nothing happens while she is away, and every day away is closed from before it began until she is back.
    """
    by_id = {session.session_id: session for session in sessions}
    kept_ids = {session.session_id for session in kept}
    assert all(item.session_id in kept_ids for item in downtimes)
    after = [item.session_id for item in downtimes if not item.timed]
    assert len(after) == len(set(after))
    closures = [(by_id[item.session_id].start, item.until, item.kind) for item in downtimes if item.kind == "away"]
    for session in kept:
        assert not any(closed < session.start < reopened for closed, reopened, _ in closures), session.session_id
    back = dt.time.fromisoformat(app_closed.away_until)
    for day in app_closed.away_days:
        date = first_date + dt.timedelta(days=day - 1)
        returns = dt.datetime.combine(date, back)
        covering = [item for item in closures if item[0] < returns <= item[1]]
        assert covering, f"day {day} is not closed"
        # Closed before the day began, or, when her last session ran past midnight, from that session on.
        assert not any(session.day == day and session.start < returns for session in kept), f"day {day} has a session"


def test_days_away_in_a_row_are_one_absence():
    config = load_run_config("eighteen_days")
    sessions = _drawn(config)
    app_closed = _quiet(away_days=(6, 7))
    downtimes, kept = build_downtimes(app_closed, sessions, run_start=config.start, days=18, seed=config.seed)
    # One closure, from her last session before day 6 until she is back on day 7.
    assert [(item.kind, item.downtime_id) for item in downtimes] == [("away", "d05-away")]
    away = downtimes[0]
    assert away.until == dt.datetime(2027, 3, 7, 21, 45) and away.session_id.startswith("d05-")
    anchor = next(session for session in kept if session.session_id == away.session_id)
    gone = [session for session in sessions if session not in kept]
    assert gone and all(anchor.start < session.start < away.until for session in gone)
    assert {session.day for session in gone} == {6, 7}
    _assert_closed_while_away(app_closed, sessions, downtimes, kept, first_date=config.start.date())


def test_an_absence_takes_the_place_of_the_night_planned_on_the_same_session():
    tenth, twelfth = _session("d10-evening", day=10), _session("d12-evening", day=12, hour=22)
    # Nothing happens on day 11, and every night the computer goes off.
    app_closed = _quiet(overnight=((1.0, 0.0),) * 7, away_days=(12,))
    downtimes, kept = build_downtimes(app_closed, [tenth, twelfth], run_start=START, days=14, seed=1)
    away = [item for item in downtimes if item.kind == "away"]
    assert len(away) == 1 and away[0].session_id == "d10-evening" and away[0].until == dt.datetime(2027, 3, 12, 21, 45)
    # The night after day 10 is not planned a second time on that session.
    assert [item.kind for item in downtimes if item.session_id == "d10-evening"] == ["away"]
    assert kept == [tenth, twelfth]
    _assert_closed_while_away(app_closed, [tenth, twelfth], downtimes, kept, first_date=START.date())


def test_any_seed_and_any_days_away_give_a_plan_that_holds_together():
    config = load_run_config("eighteen_days")
    shapes = [
        AppClosed(away_days=(12,), crashes=1),
        _quiet(overnight=((1.0, 0.0),) * 7, away_days=(12,)),
        _quiet(overnight=((0.0, 1.0),) * 7, leaving_for_work=(0.5, 0.5), away_days=(6, 7)),
        AppClosed(restart_probability=0.5, quit_probability=0.5, away_days=(4, 5, 9, 11, 12, 13, 18), crashes=3),
    ]
    for app_closed in shapes:
        for seed in range(40):
            sessions = _drawn(config, seed=seed)
            downtimes, kept = build_downtimes(app_closed, sessions, run_start=config.start, days=18, seed=seed)
            _assert_closed_while_away(app_closed, sessions, downtimes, kept, first_date=config.start.date())
            again, kept_again = build_downtimes(app_closed, sessions, run_start=config.start, days=18, seed=seed)
            assert (again, kept_again) == (downtimes, kept)
            # A crash takes the place of a restart in the same moment: one thing inside a moment at most.
            inside = [item.session_id for item in downtimes if item.timed]
            assert len(inside) == len(set(inside))


def test_two_absences_with_nothing_in_between_are_one_closure_and_with_a_session_in_between_two():
    evening = _session("d05-evening", day=5)
    late = _session("d08-late_night", day=8, hour=23, kind="late_night")
    after = _session("d09-morning", day=9, hour=8, kind="morning")
    app_closed = _quiet(away_days=(6, 8))
    downtimes, kept = build_downtimes(app_closed, [evening, late, after], run_start=START, days=10, seed=1)
    # Day 7 has no session: she was not at the computer between the two trips.
    assert [(item.downtime_id, item.session_id, item.until) for item in downtimes] == [
        ("d05-away", "d05-evening", dt.datetime(2027, 3, 8, 21, 45)),
    ]
    assert kept == [evening, late, after]
    between = _session("d07-noon", day=7, hour=12, kind="noon")
    sessions = [evening, between, _session("d08-noon", day=8, hour=12, kind="noon"), late, after]
    downtimes, kept = build_downtimes(app_closed, sessions, run_start=START, days=10, seed=1)
    assert [(item.downtime_id, item.session_id, item.until) for item in downtimes] == [
        ("d05-away", "d05-evening", dt.datetime(2027, 3, 6, 21, 45)),
        ("d07-away", "d07-noon", dt.datetime(2027, 3, 8, 21, 45)),
    ]
    assert [session.session_id for session in kept] == ["d05-evening", "d07-noon", "d08-late_night", "d09-morning"]
    _assert_closed_while_away(app_closed, sessions, downtimes, kept, first_date=START.date())


def test_a_day_away_with_nothing_before_it_is_refused_and_not_planned_as_if_she_were_there():
    sessions = [_session("d03-evening", day=3), _session("d04-evening", day=4)]
    with pytest.raises(ScheduleError, match="day 2 is a day away, but no session happens before it"):
        build_downtimes(AppClosed(away_days=(2,)), sessions, run_start=START, days=5, seed=1)


def test_she_takes_the_laptop_to_work_only_on_a_day_she_goes_to_work():
    monday, saturday = _session("d01-morning", day=1, hour=8, kind="morning"), _session("d06-late_morning", day=6, hour=10, kind="late_morning")
    wfh = _session("d02-morning", day=2, hour=8, kind="morning")
    app_closed = _quiet(leaving_for_work=(0.0, 1.0))
    downtimes, _kept = build_downtimes(app_closed, [monday, wfh, saturday], run_start=START, days=7, seed=3, home={2, 6, 7})
    assert [(item.kind, item.session_id, item.how) for item in downtimes] == [("work", "d01-morning", "lid")]


# -------------------------------------------------------- the orchestrator


def plain(turns: int = 2, how: str = "close_window"):
    """Her model as a plain user: open the window, say m1, m2 ... until ``turns`` got an answer, then leave.

    Messages are numbered over the whole run. A message that got no answer
    does not count, so she says one more, as a person would.
    """

    def step(items):
        start = max(
            number for number, item in enumerate(items)
            if item.get("role") == "user" and str(item.get("content") or "").startswith("————")
        )
        here = items[start:]
        if not any(item.get("type") == "function_call" and item["name"] == "open_app" for item in here):
            return OPEN
        answered = sum(
            1 for item in here if item.get("type") == "function_call_output" and "：reply to " in item["output"]
        )
        if answered >= turns:
            return leave(how)
        said = sum(1 for item in items if item.get("type") == "function_call" and item["name"] == "say")
        return say(f"m{said + 1}")

    return step


def _engine(tmp_path, *, page=None, steps=None, turns=2, how="close_window", library=False, days=2) -> Engine:
    config = load_run_config("one_day")
    config.days = days
    config.proactive.enabled = False
    config.resilience.no_reply_waits = (0.0, 0.0)
    config.resilience.rate_limit_waits = (0.0,)
    # The floor has tests of its own (test_nekobox_engine); here a moment is what her script makes it.
    config.simuser.floor_opens_per_day = config.simuser.floor_messages_per_day = 0
    run_dir = tmp_path / "run"
    engine = Engine(config, run_dir=run_dir, log=lambda _line: None)
    engine.layout = provision.run_paths(run_dir)
    for directory in (engine.layout.root, engine.layout.record):
        directory.mkdir(parents=True, exist_ok=True)
    (engine.layout.root / "memory" / config.neko.character_name).mkdir(parents=True)
    (engine.layout.root / "memory" / config.neko.character_name / "facts.json").write_bytes(b"[]")
    engine.recorder = RunRecorder(engine.layout.record)
    engine.ledger = Ledger(engine.persona, path=engine.recorder.path("ledger.jsonl"))
    engine.stack = FakeStack()
    engine.front = page or FakePage()
    her(engine, steps, then=plain(turns, how))
    engine._note_clock(engine.stack._clock())
    if library:
        engine.library = Library(engine.persona, directory=tmp_path / "library", samples_dir=tmp_path / "no-samples")
        engine.library.render_templates()
    return engine


def _session(session_id="d01-evening", *, day=1, hour=20, kind="evening"):
    start = (START + dt.timedelta(days=day - 1)).replace(hour=hour, minute=0)
    return PlannedSession(session_id=session_id, day=day, kind=kind, start=start)


def _events(engine, *names):
    return [event for event in engine.recorder.read_stream("events") if not names or event["event"] in names]


def _her_rows(engine):
    return [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]


@pytest.fixture
def still_clock(monkeypatch):
    """Simulated time moves only when the orchestrator moves it: real time going by in the test counts for nothing.

    The orchestrator and the stand-in stack both read the wall clock; frozen for both, an event planned at a
    simulated second happens at that second however fast or slow the machine runs the test.
    """
    from tests.unit import test_nekobox_engine as engine_tests

    now = time.time()
    patch_module_clock(monkeypatch, engine_module, time=lambda: now)
    patch_module_clock(monkeypatch, engine_tests, time=lambda: now)


def _night(session, how="shutdown", delay=600.0):
    return PlannedDowntime(downtime_id=f"d{session.day:02d}-overnight", kind="overnight", session_id=session.session_id,
                           how=how, stop_delay_seconds=delay)


def _inside(session, kind, at, down=300.0):
    return PlannedDowntime(downtime_id=f"{session.session_id}-{kind}", kind=kind, session_id=session.session_id,
                           at_seconds=at, downtime_seconds=down)


async def test_a_night_with_the_computer_off_stops_the_stack_and_starts_it_when_she_sits_down(tmp_path):
    engine = _engine(tmp_path, page=FakePage(greeting="早"))
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    engine.plan, engine.downtimes = [first, second], [_night(first)]
    assert await engine._run_session(first) is True
    closed_at = engine.sim_now()
    await engine._after_session(first)
    # Ten simulated minutes later the stack is stopped in order, and time stands still.
    assert engine.stack.lifecycle == ["stop:nekobox:overnight"] and not engine.stack_up
    assert abs((engine.sim_now() - closed_at) - dt.timedelta(seconds=600)) <= dt.timedelta(seconds=2)
    with pytest.raises(EngineError, match="while the application is closed"):
        await engine._advance(by=10.0, why="nothing may move the clock now")

    assert await engine._run_session(second) is True
    # On the way: day 1 ended at 04:00 with the stack off; it came up when she sat down at 08:00, not before.
    assert engine.stack.lifecycle[1] == "start:2027-03-02T08:00:00"
    order = [event["event"] for event in _events(engine, "app_stopped", "day_end", "app_started", "session_start")]
    assert order == ["session_start", "app_stopped", "day_end", "app_started", "session_start"]
    day_end = _events(engine, "day_end")[0]
    assert day_end["sim_time"] == "2027-03-02T04:00:00" and day_end["application_running"] is False
    assert _events(engine, "day_snapshot")[0]["snapshot"]["stack_running"] is False
    assert snapshots.list_days(engine.run_dir) == [1]
    started = _events(engine, "app_started")[0]
    assert started["boot"] == 2 and "turned the computer on" in started["why"]
    # The page was opened anew and asked for its greeting.
    assert engine.front.log.count("greeting_check") == 2
    assert engine._counts["app_closed:overnight:shutdown"] == 1
    # She is told, the next morning, that the computer was off and she turned it on.
    assert "夜里电脑关了机，你坐下来才开的机，软件跟着开机启动了" in blocks(engine)[1]
    assert "聊天窗口现在是关着的" in blocks(engine)[1]


async def test_a_night_with_the_lid_closed_sleeps_in_one_jump_and_she_finds_her_window_as_she_left_it(tmp_path):
    engine = _engine(tmp_path, page=FakePage(greeting="早"), how="walk_away")
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    engine.plan, engine.downtimes = [first, second], [_night(first, how="lid")]
    assert await engine._run_session(first) is True
    await engine._after_session(first)
    # The lid closed: the stack sleeps (not stopped), the window stays open, the clock stands still on paper.
    assert engine.stack.lifecycle == [] and engine.stack_up and not engine.awake and engine.front.connected
    closed = _events(engine, "lid_closed")[0]
    assert closed["kind"] == "overnight" and closed["window_open"] is True
    with pytest.raises(EngineError, match="asleep"):
        await engine._advance(by=10.0, why="nothing may move the clock now")
    advances_before = len(engine.stack.advances)
    assert await engine._run_session(second) is True
    # Day 1 ended with the lid closed (the copy of a stack asleep); opening it is one jump to 08:00.
    assert _events(engine, "day_end")[0]["application_running"] is True
    jumps = [item for item in engine.stack.lifecycle if item.startswith("lid_jump:")]
    lid_at = dt.datetime.fromisoformat(closed["sim_time"])
    assert len(jumps) == 1 and int(jumps[0].split(":")[1]) == pytest.approx((second.start - lid_at).total_seconds(), abs=2)
    assert len(engine.stack.advances) > advances_before
    assert _events(engine, "lid_opened")[0]["closed_minutes"] == round((second.start - lid_at).total_seconds() / 60)
    # The application was never restarted: no new boot, no new window, no new greeting.
    assert engine._counts["boots"] == 0 and engine.front.log.count("open") == 1
    block = blocks(engine)[1]
    assert "夜里电脑合上了，你刚打开（合盖不会关软件）" in block and "聊天窗口一直开着，还是你走开时那个" in block
    assert engine.recorder.read_stream("simuser_moments")[1]["found"] == "open"


async def test_a_closure_the_session_ran_past_is_skipped(tmp_path):
    engine = _engine(tmp_path)
    session = _session()
    downtime = PlannedDowntime(downtime_id="x", kind="away", session_id=session.session_id, how="shutdown",
                               stop_delay_seconds=600.0, until=session.start + dt.timedelta(minutes=1))
    engine.plan, engine.downtimes = [session], [downtime]
    assert await engine._run_session(session) is True
    await engine._after_session(session)
    assert engine.stack_up and engine.stack.lifecycle == []
    assert _events(engine, "app_closed_skipped")


async def test_a_crash_at_its_time_kills_the_stack_and_with_her_there_she_opens_it_again(tmp_path, still_clock):
    engine = _engine(tmp_path, turns=4)
    session = _session()
    # Five simulated seconds after her first message went: while she is typing the second.
    at = engine.turn_seconds(session, 1, "m1") + 5.0
    engine.plan, engine.downtimes = [session], [_inside(session, "crash", at=at)]
    assert await engine._run_session(session) is True
    # Killed, not stopped: no shutdown request went to the stack; she opened it again five minutes later.
    assert engine.stack.lifecycle[0] == "kill" and engine.stack.lifecycle[1].startswith("start:")
    stopped, started = _events(engine, "app_stopped")[0], _events(engine, "app_started")[0]
    assert stopped["killed"] is True and stopped["kind"] == "crash"
    # At its simulated time, not after so many messages, and not at the end of the typing it fell into.
    assert abs(dt.datetime.fromisoformat(stopped["sim_time"]) - (session.start + dt.timedelta(seconds=at))) <= dt.timedelta(seconds=2)
    # The message she was typing never reached the application that died; the first one after is in the new window.
    assert engine.front.sent[:2] == ["m1", "m3"] and "（你正打着字，这条没发出去。）" in results(engine)[2]
    gap = dt.datetime.fromisoformat(started["sim_time"]) - dt.datetime.fromisoformat(stopped["sim_time"])
    assert abs((gap) - dt.timedelta(seconds=300)) <= dt.timedelta(seconds=2)
    # Before it she had said something; the message after it is the first in the window she opened again.
    triggers = [row["trigger"] for row in _her_rows(engine)]
    assert triggers[0] == "open" and "crash_reopen" in triggers and triggers.index("crash_reopen") >= 1
    assert any("刚才软件突然自己关掉了，你过了 5 分钟重新打开了它" in text for text in results(engine))
    assert engine.front.log.count("open") == 2 and len(engine.front.sent) == 4
    assert [event["ending"] for event in _events(engine, "page_closed")] == ["app_crash", "close_window"]
    assert engine.recorder.read_stream("simuser_moments")[0]["crashed"] is True


async def test_a_crash_while_she_is_away_from_the_screen_leaves_it_closed_until_she_opens_it(tmp_path):
    steps = [OPEN, say("m1"), wait(30, at_screen=False, doing="洗澡"), OPEN, say("m2"), leave()]
    engine = _engine(tmp_path, steps=steps)
    session = _session()
    engine.plan, engine.downtimes = [session], [_inside(session, "crash", at=600.0)]
    assert await engine._run_session(session) is True
    assert engine.stack.lifecycle[0] == "kill"
    back = results(engine)[2]
    assert "你不在屏幕前的时候，软件闪退了，现在没在运行" in back and back.endswith("软件没在运行。")
    # Nobody opened it while she was gone: it came back when she opened it, after her half hour.
    started = _events(engine, "app_started")[0]
    assert dt.datetime.fromisoformat(started["sim_time"]) >= session.start + dt.timedelta(minutes=30)
    assert "opened the application" in started["why"] and results(engine)[3].endswith("软件启动了，聊天窗口打开了。它还没说话。")
    assert engine.front.sent == ["m1", "m2"]


async def test_a_crash_after_she_walked_away_is_what_she_finds_when_she_is_back(tmp_path):
    steps = [OPEN, say("m1"), leave("walk_away"), OPEN, say("m2"), leave()]
    engine = _engine(tmp_path, steps=steps)
    first, second = _session(hour=19), _session("d01-late_night", hour=23, kind="late_night")
    engine.plan, engine.downtimes = [first, second], [_inside(first, "crash", at=1800.0)]
    assert await engine._run_session(first) is True
    assert engine.front.connected and engine.stack.lifecycle == []
    assert await engine._run_session(second) is True
    # It came at its time with nobody there, and stayed closed until she opened it.
    assert engine.stack.lifecycle[0] == "kill" and _events(engine, "app_crash")[0]["in_moment"] is False
    block = blocks(engine)[1]
    assert "这期间软件闪退过一次" in block and "软件现在没在运行，要用先 open_app" in block
    assert engine.recorder.read_stream("simuser_moments")[1]["found"] == "app_off"
    assert "软件启动了" in results(engine)[3]


async def test_a_crash_whose_time_comes_with_the_application_off_does_not_happen(tmp_path):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("quit_app")])
    session = _session()
    engine.plan, engine.downtimes = [session], [_inside(session, "crash", at=3600.0)]
    assert await engine._run_session(session) is True
    await engine._reach(session.start + dt.timedelta(hours=2), why="test")
    assert engine.stack.lifecycle == ["stop:nekobox:quit"] and _events(engine, "crash_not_reached")
    assert engine._timed == [] and engine._counts["crashes_not_reached"] == 1


async def test_a_restart_stops_the_application_in_order_and_it_comes_back_by_itself_with_the_window_closed(tmp_path, still_clock):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), say("m2"), OPEN, say("m3"), leave()])
    session = _session()
    # Five simulated seconds after her first message went: while she is typing the second.
    at = engine.turn_seconds(session, 1, "m1") + 5.0
    engine.plan, engine.downtimes = [session], [_inside(session, "restart", at=at, down=180.0)]
    assert await engine._run_session(session) is True
    assert engine.stack.lifecycle[0] == "stop:nekobox:restart" and engine.stack.lifecycle[1].startswith("start:")
    stopped, started = _events(engine, "app_stopped")[0], _events(engine, "app_started")[0]
    gap = dt.datetime.fromisoformat(started["sim_time"]) - dt.datetime.fromisoformat(stopped["sim_time"])
    assert abs((gap) - dt.timedelta(seconds=180)) <= dt.timedelta(seconds=2)
    # It came at its time, in the middle of her typing: that message never went.
    assert abs(dt.datetime.fromisoformat(stopped["sim_time"]) - (session.start + dt.timedelta(seconds=at))) <= dt.timedelta(seconds=2)
    told = results(engine)[2]
    assert "电脑要装更新，自己重启了一次。过了 3 分钟软件跟着开机又启动了，聊天窗口是关着的" in told
    assert told.endswith("（你正打着字，这条没发出去。）")
    assert engine.front.sent == ["m1", "m3"] and engine.recorder.read_stream("simuser_moments")[0]["restarted"] is True


async def test_how_she_leaves_is_what_becomes_of_the_application(tmp_path):
    # She quits it: it is stopped, and it runs again when she opens it, not when she sits down.
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("quit_app"), OPEN, say("m2"), leave()])
    first, second = _session(hour=8, kind="morning", session_id="d01-morning"), _session()
    engine.plan = [first, second]
    assert await engine._run_session(first) is True
    assert engine.stack.lifecycle == ["stop:nekobox:quit"] and not engine.front.connected
    assert await engine._run_session(second) is True
    assert "你退出了软件" in blocks(engine)[1] and "软件现在没在运行" in blocks(engine)[1]
    assert "opened the application" in _events(engine, "app_started")[0]["why"]
    # She shuts the computer down: it is turned on when she sits down at it.
    engine = _engine(tmp_path / "shutdown", steps=[OPEN, say("m1"), leave("shutdown"), OPEN, say("m2"), leave()])
    engine.plan = [first, second]
    assert await engine._run_session(first) is True
    assert engine.stack.lifecycle == ["stop:nekobox:shutdown"]
    assert await engine._run_session(second) is True
    assert engine.stack.lifecycle[1] == f"start:{second.start.isoformat(timespec='seconds')}"
    assert "你关了机" in blocks(engine)[1] and "聊天窗口现在是关着的" in blocks(engine)[1]
    # She closes the lid with the window open: nothing stops, and opening it is one jump.
    engine = _engine(tmp_path / "lid", steps=[OPEN, say("m1"), leave("close_lid"), say("m2"), leave()])
    engine.plan = [first, second]
    assert await engine._run_session(first) is True
    assert engine.stack.lifecycle == [] and not engine.awake and engine.front.connected
    assert await engine._run_session(second) is True
    assert [item for item in engine.stack.lifecycle if item.startswith("lid_jump:")]
    assert "你合上了电脑" in blocks(engine)[1] and "聊天窗口一直开着，还是你走开时那个" in blocks(engine)[1]
    assert engine.front.sent == ["m1", "m2"] and engine.front.log.count("open") == 1


class Refuses(FakePage):
    """Will not open on the attempts whose number is in ``refused``."""

    def __init__(self, *, refused, **kwargs):
        super().__init__(**kwargs)
        self.refused = set(refused)
        self.attempts = 0

    async def open(self) -> None:
        self.attempts += 1
        if self.attempts in self.refused:
            self.log.append("open_refused")
            raise FrontendError("the socket would not open")
        await super().open()


async def test_a_page_that_will_not_open_again_after_a_crash_ends_the_session_and_not_the_run(tmp_path, still_clock):
    engine = _engine(tmp_path, page=Refuses(refused={2}), turns=4)
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    # While she types her second message: a time of the simulated clock, not of how fast the machine runs the test.
    at = engine.turn_seconds(first, 1, "m1") + 5.0
    engine.plan, engine.downtimes = [first, second], [_inside(first, "crash", at=at)]
    # The application came back and the page did not: the session is a failed one, nothing is raised.
    assert await engine._run_session(first) is False
    assert engine.stack.lifecycle[0] == "kill" and engine.stack.lifecycle[1].startswith("start:")
    failed = _events(engine, "open_failed")
    assert [(event["session_id"], event["after"]) for event in failed] == [(first.session_id, "crash")]
    assert "would not open" in failed[0]["error"] and engine.front.sent == ["m1"]
    assert not engine.front.connected and engine._page_session is None and engine._page_opening is False
    # The next session is a session like any other.
    sent = len(engine.front.sent)
    assert await engine._run_session(second) is True
    assert len(engine.front.sent) == sent + 4 and engine.front.attempts == 3


async def test_the_world_quits_the_application_some_time_after_one_of_her_moments(tmp_path):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("walk_away"), OPEN, say("m2"), leave()])
    first, second = _session(hour=8, kind="morning", session_id="d01-morning"), _session()
    quit_ = PlannedDowntime(downtime_id="d01-quit", kind="quit", session_id=first.session_id, stop_delay_seconds=900.0)
    engine.plan, engine.downtimes = [first, second], [quit_]
    assert await engine._run_session(first) is True
    await engine._after_session(first)
    assert engine.stack.lifecycle == ["stop:nekobox:quit"] and not engine.front.connected
    assert [event["ending"] for event in _events(engine, "page_closed")] == ["app_quit"]
    assert await engine._run_session(second) is True
    assert "软件中途被退出了，电脑一直开着" in blocks(engine)[1] and "软件现在没在运行" in blocks(engine)[1]


class SilentOnce(FakePage):
    """Gives no answer to the messages whose number is in ``silent``."""

    def __init__(self, silent, **kwargs):
        super().__init__(**kwargs)
        self.silent = set(silent)
        self.statuses: list[str] = []

    async def reply_to(self, text, *, timeout=0.0):
        if len(self.sent) in self.silent:
            return Turn(kind="reply", request_id=f"r{len(self.sent)}", statuses=list(self.statuses), end_marker="turn end")
        return await super().reply_to(text, timeout=timeout)


async def test_a_message_without_an_answer_is_not_sent_again_and_she_is_told(tmp_path):
    page = SilentOnce({1})
    page.statuses = ["LLM_CONNECTION_EXHAUSTED"]
    engine = _engine(tmp_path, page=page)
    assert await engine._run_session(_session()) is True
    # Three different messages went out: the one that got nothing, and two more.
    assert page.sent == ["m1", "m2", "m3"]
    rows = engine.recorder.read_stream("conversation")
    assert [(row["role"], row["text"]) for row in rows[:3]] == [("user", "m1"), ("user", "m2"), ("assistant", "reply to m2")]
    assert [row["trigger"] for row in _her_rows(engine)] == ["open", "no_reply", "chat"]
    failed = _events(engine, "reply_failed")[0]
    assert failed["limited"] is False and "LLM_CONNECTION_EXHAUSTED" in failed["reason"]
    waits = _events(engine, "waiting")
    assert [event["why"] for event in waits] == ["no_reply"]
    assert engine._counts["turns_without_reply"] == 1 and engine._counts["turns_rate_limited"] == 0
    # What she saw of that message says so in her own terms.
    assert results(engine)[1].endswith("它没有回复。")


async def test_a_rate_limit_makes_the_run_wait_instead_of_failing(tmp_path):
    page = SilentOnce({1, 2})
    page.statuses = ["API_QUOTA_TIME"]
    engine = _engine(tmp_path, page=page)
    assert await engine._run_session(_session()) is True
    assert [event["why"] for event in _events(engine, "waiting")] == ["rate_limit", "rate_limit"]
    assert engine._counts["turns_rate_limited"] == 2 and engine._counts["waits:rate_limit"] == 2
    assert all(event["limited"] for event in _events(engine, "reply_failed"))

    # The provider's 429 is seen in the stack's own totals even when the page shows no code for it.
    class Limited(SilentOnce):
        async def reply_to(self, text, *, timeout=0.0):
            if len(self.sent) in self.silent:
                engine.stack.rate_limited += 1
            return await super().reply_to(text, timeout=timeout)

    engine = _engine(tmp_path / "second", page=Limited({1}), turns=1)
    assert await engine._run_session(_session()) is True
    assert _events(engine, "reply_failed")[0]["limited"] is True

    # Too many in a row and the session is given up; the run itself decides what follows.
    engine = _engine(tmp_path / "third", page=SilentOnce(set(range(1, 40))))
    engine.front.statuses = ["API_RATE_LIMIT"]
    engine.config.resilience.rate_limit_attempts = 3
    assert await engine._run_session(_session()) is False
    assert len(_events(engine, "waiting")) == 3 and _events(engine, "session_gave_up")


class DropsAndRefuses(SilentOnce):
    """Loses its socket with the message that gets no answer, and will not open again on some attempts."""

    def __init__(self, silent, *, refused, **kwargs):
        super().__init__(silent, **kwargs)
        self.refused = set(refused)
        self.attempts = 0

    async def open(self) -> None:
        self.attempts += 1
        if self.attempts in self.refused:
            self.log.append("open_refused")
            raise FrontendError("the socket would not open")
        await super().open()

    async def reply_to(self, text, *, timeout=0.0):
        turn = await super().reply_to(text, timeout=timeout)
        if not turn.text:
            self.connected = False
            self.closed_by_server = "1011 internal error"
        return turn


async def test_a_page_that_will_not_reconnect_after_a_drop_ends_the_session_and_not_the_run(tmp_path):
    page = DropsAndRefuses({1}, refused={2})
    engine = _engine(tmp_path, page=page, turns=3)
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    assert await engine._run_session(first) is False
    order = [event["event"] for event in _events(engine, "reply_failed", "page_reconnecting", "open_failed")]
    assert order == ["reply_failed", "page_reconnecting", "open_failed"]
    assert _events(engine, "open_failed")[0]["after"] == "drop"
    # Nothing more was sent into a page that is not there.
    assert page.sent == ["m1"] and not page.connected
    assert await engine._run_session(second) is True
    assert len(page.sent) == 4 and page.attempts == 3

    # A page that does reconnect carries the session on, as before.
    page = DropsAndRefuses({1}, refused=set())
    engine = _engine(tmp_path / "second", page=page)
    assert await engine._run_session(_session()) is True
    assert page.sent == ["m1", "m2", "m3"] and page.attempts == 2 and not _events(engine, "open_failed")


async def test_a_clock_that_cannot_be_read_after_a_wait_does_not_end_the_run(tmp_path):
    engine = _engine(tmp_path)
    shift = engine._shift

    async def no_answer() -> dict:
        raise httpx.ReadTimeout("the control channel did not answer")

    engine.stack.state = no_answer
    # The orchestrator's own clock goes on at real speed like the stack's: it carries on with it.
    await engine._wait_real(0.0, why="rate_limit", session=_session())
    await engine._read_clock_again(after="pause")
    assert engine._shift == shift
    missed = _events(engine, "clock_not_read")
    assert [event["after"] for event in missed] == ["rate_limit", "pause"] and "ReadTimeout" in missed[0]["error"]


def tells(*facts) -> list:
    """Her script: open, then one message for each fact, telling it, then leave."""
    return [OPEN] + [say(f"m{number}", about=[fact]) for number, fact in enumerate(facts, start=1)] + [leave()]


async def test_a_picture_goes_out_with_the_message_that_tells_its_fact_and_only_once(tmp_path):
    engine = _engine(tmp_path, steps=tells("d04-badminton-1", "d04-badminton-1", "p-hamster"), library=True)
    session = _session("d04-evening", day=4, hour=22)
    engine._day_done = 3
    assert await engine._run_session(session) is True
    page = engine.front
    # One picture, with the first telling; the second telling of the same fact sends none.
    assert [len(images) for images in page.images] == [1, 0, 0]
    picture = engine.library.picture("d04-badminton-score")
    assert page.images[0][0] == picture.read() and page.images[0][0][:3] == b"\xff\xd8\xff"
    rows = _her_rows(engine)
    assert rows[0]["image_id"] == "d04-badminton-score" and rows[0]["image_sha256"] == picture.sha256
    assert "比分：小满 21 : 17 老周" in rows[0]["image_depicts"] and "image_id" not in rows[1]
    # The ledger holds what the picture shows, as the answer to check NEKO's reading against.
    images = [entry for entry in engine.ledger.entries if entry.source == "image"]
    assert len(images) == 1 and images[0].image_id == "d04-badminton-score"
    assert images[0].image_facts == ["d04-badminton-1"] and "胜者：小满" in images[0].image_depicts
    assert engine.ledger.summary()["images_sent"] == 1 and engine._counts["images_sent"] == 1
    assert "image:d04-badminton-score" not in engine.ledger.disclosed_ids()
    # She was told she has the picture, and that it goes out with the message that tells the fact.
    assert "你有一张图：今晚羽毛球计分板的截图" in blocks(engine)[0]
    assert rows[0]["image_caption"] == "今晚羽毛球计分板的截图"


async def test_a_message_that_tells_two_facts_takes_the_pictures_of_both(tmp_path):
    # She was told of each fact that its picture goes along. Both do: a picture she said
    # she sent and did not would be a false statement, and one that could never go out.
    engine = _engine(tmp_path, steps=[OPEN, say("m1", about=["d14-game-1", "d14-gift-2"]), say("m2"), leave()], library=True)
    engine._day_done = 13
    assert await engine._run_session(_session("d14-evening", day=14, hour=21)) is True
    page = engine.front
    farm, order = engine.library.picture("d14-farm-summer"), engine.library.picture("d14-gift-order")
    assert [len(images) for images in page.images] == [2, 0] and page.images[0] == [farm.read(), order.read()]
    row = _her_rows(engine)[0]
    # The row's own picture fields are the first picture's; with more than one, all are listed.
    assert row["image_id"] == "d14-farm-summer" and [item["image_id"] for item in row["images"]] == [
        "d14-farm-summer", "d14-gift-order",
    ]
    assert row["images"][1]["image_sha256"] == order.sha256
    assert engine.ledger.sent_image_ids() == {"d14-farm-summer", "d14-gift-order"}
    assert engine._counts["images_sent"] == 2
    table = records.daily_table(engine.run_dir, start=START, days=14)
    assert table[13]["images_sent"] == 2


class BreaksOffAfterThePicture(FakePage):
    """The first message with a picture breaks off after the picture has gone out."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.broke_off = False

    async def begin_text(self, text, *, images=None):
        if images and not self.broke_off:
            self.broke_off = True
            self.log.append("send")
            raise PartlySentError("sending on the websocket failed", images_sent=len(images), request_id="r-broken")
        return await super().begin_text(text, images=images)


async def test_a_message_that_broke_off_after_its_picture_is_recorded_as_what_it_was(tmp_path):
    page = BreaksOffAfterThePicture()
    steps = [OPEN, say("m1", about=["d04-badminton-1"]), say("m2", about=["d04-badminton-1"]), say("m3"), leave()]
    engine = _engine(tmp_path, page=page, steps=steps, library=True)
    engine._day_done = 3
    assert await engine._run_session(_session("d04-evening", day=4, hour=22)) is True
    failed = _events(engine, "send_failed")
    # The text never went: it is not in the conversation and the picture is not in the ledger.
    # But the picture is with the stack, and the record says so.
    assert len(failed) == 1 and failed[0]["images_with_the_stack"] == ["d04-badminton-score"]
    assert failed[0]["request_id"] == "r-broken" and engine._counts["messages_partly_sent"] == 1
    rows = _her_rows(engine)
    assert [row["text"] for row in rows] == page.sent and len(rows) == 2
    # It was still hers to send, and went out with the next message that tells the fact.
    assert [len(images) for images in page.images] == [1, 0]
    assert rows[0]["image_id"] == "d04-badminton-score" and engine._counts["images_sent"] == 1


async def test_the_screen_and_the_desktop_follow_what_she_is_doing(tmp_path):
    engine = _engine(tmp_path, library=True, turns=1, how="walk_away")
    engine.config.proactive.enabled = True
    engine.config.proactive.max_requests_per_linger = 1
    session = _session()  # day 1, 20:00: the farming game is on
    assert await engine._run_session(session) is True
    # She walked away with the window open: nobody at the machine for a while, then the window is closed.
    await engine._reach(session.start + dt.timedelta(minutes=20), why="test")
    await engine._close_page(session, ok=True, ending="test")
    page, stack = engine.front, engine.stack
    assert page.vision_enabled is True
    assert page.screens[0] == engine.library.picture("d01-farm-day").read()
    changed = _events(engine, "screen_changed")[0]
    assert changed["scene"] == "d01-farm-day" and changed["window_title"] == "Stardew Valley"
    shown = [desktop for desktop in stack.desktops if desktop["window_title"]]
    assert shown and all(desktop["process_name"] == "Stardew Valley.exe" and desktop["gpu_utilization"] for desktop in shown)
    assert all(desktop["screenshot_path"].endswith("d01-farm-day.jpg") for desktop in shown)
    # At the keyboard while she chats; gone once she walks away; nothing in front after the window closes.
    assert shown[0]["attended"] is True and shown[0]["touch"] is True
    lingering = [desktop for desktop in shown if not desktop["touch"]]
    assert lingering and all(desktop["attended"] is False for desktop in lingering)
    assert stack.desktops[-1] == {
        "window_title": None, "process_name": None, "screenshot_path": None, "gpu_utilization": None,
        "attended": False, "touch": False,
    }
    request = _events(engine, "proactive_request")[0]
    assert request["scene"] == "d01-farm-day"


async def test_back_at_the_window_she_left_open_her_screen_is_what_she_does_now(tmp_path):
    steps = [OPEN, say("m1"), leave("walk_away"), say("m2"), leave()]
    engine = _engine(tmp_path, steps=steps, library=True)
    # About the screen hours later: the window is not closed for her meanwhile (that has tests of its own).
    engine.config.routine.walk_away_linger_seconds = (24 * 3600.0, 24 * 3600.0)
    morning, evening = _session("d01-morning", hour=8, kind="morning"), _session()
    engine.plan = [morning, evening]
    assert await engine._run_session(morning) is True
    shown_in_the_morning = engine._screen_scene.id if engine._screen_scene else None
    assert await engine._run_session(evening) is True
    # She never opened the window again: it was open. What the stack saw when she wrote is the evening's screen.
    expected = engine.library.screen_scene(sim_day=1, moment=evening.start, session_kind="evening")
    assert expected is not None and expected.id != shown_in_the_morning
    sent_evening = [desktop for desktop in engine.stack.desktops if desktop["touch"] and desktop["window_title"]][-1]
    assert sent_evening["window_title"] == expected.screen.window_title and sent_evening["attended"] is True


async def test_back_at_the_window_left_open_switching_to_it_is_looking_at_it_for_the_floor(tmp_path):
    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave("walk_away"), OPEN, say("m2"), leave()])
    engine.config.simuser.floor_opens_per_day, engine.config.simuser.floor_refusals = 1, 3
    # A window left open into the next day: not closed for her meanwhile (that has tests of its own).
    engine.config.routine.walk_away_linger_seconds = (48 * 3600.0, 48 * 3600.0)
    first, second = _session(), _session("d02-evening", day=2)
    engine.plan = [first, second]
    assert await engine._run_session(first) is True
    # The window stayed open into the next day; the floor asks her to look at it, and switching to it is looking.
    assert await engine._run_session(second) is True
    assert "你今天还没看过它" in blocks(engine)[1] and engine.front.sent == ["m1", "m2"]
    assert engine._her_days["2"]["opened"] == 1 and not _events(engine, "floor_refused", "floor_short")


async def test_shutting_down_with_the_application_already_off_turns_it_on_when_she_next_sits_down(tmp_path):
    steps = [OPEN, say("m1"), wait(30, at_screen=False, doing="洗澡"), leave("shutdown"), leave()]
    engine = _engine(tmp_path, steps=steps)
    first, second = _session(), _session("d01-late_night", hour=23, kind="late_night")
    engine.plan, engine.downtimes = [first, second], [_inside(first, "crash", at=600.0)]
    assert await engine._run_session(first) is True
    assert engine.stack.lifecycle == ["kill"] and engine._down_kind == "shutdown"
    assert await engine._run_session(second) is True
    assert engine.stack.lifecycle[1] == f"start:{second.start.isoformat(timespec='seconds')}"
    assert "turned the computer on" in _events(engine, "app_started")[0]["why"]


async def test_a_closure_that_would_come_after_her_next_moment_has_begun_is_not_carried_out(tmp_path):
    engine = _engine(tmp_path)
    first, second = _session(hour=19), _session("d01-late_night", hour=20, kind="late_night")
    second = PlannedSession(session_id=second.session_id, day=1, kind="late_night", start=first.start + dt.timedelta(minutes=40))
    quit_ = PlannedDowntime(downtime_id="d01-quit", kind="quit", session_id=first.session_id, stop_delay_seconds=2400.0)
    engine.plan, engine.downtimes = [first, second], [quit_, _inside(second, "restart", at=300.0)]
    assert await engine._run_session(first) is True
    await engine._after_session(first)
    # Her next moment starts as planned, with the application running; the plan's quit is skipped, said aloud.
    assert engine.stack_up and engine.stack.lifecycle == []
    assert _events(engine, "app_closed_skipped")[0]["why"] == "her next moment comes first"
    assert engine.sim_now() < second.start
    # What happens inside a moment is timed from when it really began.
    engine._plan_timed(second, second.start.timestamp() + 120.0)
    assert engine._timed[-1]["at"] == pytest.approx(second.start.timestamp() + 420.0)


async def test_a_restart_that_runs_across_the_end_of_the_day_lets_the_day_end_first(tmp_path):
    engine = _engine(tmp_path, steps=[OPEN, leave()], days=2)
    late = PlannedSession(session_id="d01-late_night", day=1, kind="late_night", start=dt.datetime(2027, 3, 2, 3, 40))
    engine.plan, engine.downtimes = [late], [_inside(late, "restart", at=18 * 60.0, down=300.0)]
    assert await engine._run_session(late) is True
    await engine._reach(dt.datetime(2027, 3, 2, 5, 0), why="test")
    day_end = _events(engine, "day_end")[0]
    # The day ended at four with the computer still restarting; it came back at 04:03.
    assert day_end["sim_time"] == "2027-03-02T04:00:00" and day_end["application_running"] is False
    assert _events(engine, "app_started")[0]["sim_time"] == "2027-03-02T04:03:00"
    assert engine._counts.get("crashes_not_reached", 0) == 0


async def test_a_day_that_ends_inside_one_of_her_moments_is_copied_but_not_resumed_from(tmp_path):
    engine = _engine(tmp_path, days=3)
    engine._started_real = 1.0
    engine._current_session = "d01-late_night"  # a restart ran past four in the middle of her moment
    await engine._reach(engine.day_end(1), why="test")
    meta = snapshots.read_meta(engine.run_dir, 1)
    assert meta["resumable"] is False and snapshots.latest_resumable(engine.run_dir) is None
    assert _events(engine, "day_snapshot_inside_a_moment")[0]["session_id"] == "d01-late_night"
    engine._current_session = ""
    await engine._reach(engine.day_end(2), why="test")
    assert snapshots.latest_resumable(engine.run_dir)[0] == 2


async def test_without_a_library_nothing_is_shown_and_nothing_is_sent(tmp_path):
    engine = _engine(tmp_path, steps=tells("p-hamster"))
    assert await engine._run_session(_session()) is True
    assert engine.front.images == [[]] and engine.front.screens == [] and engine.front.vision_enabled is False
    assert "你有一张图" not in blocks(engine)[0]


async def test_the_stop_flag_ends_the_run_at_a_safe_point_and_pause_waits(tmp_path):
    engine = _engine(tmp_path)
    await engine._control_point("idle")
    assert runctl.read_progress(engine.run_dir)["state"] == "running"
    runctl.set_flag(engine.run_dir, "stop", note="test")
    with pytest.raises(StopRequested):
        await engine._control_point("before a session")
    assert engine._stop_requested is True
    runctl.clear_flag(engine.run_dir, "stop")

    runctl.set_flag(engine.run_dir, "pause")
    import asyncio

    waiting = asyncio.ensure_future(engine._control_point("between turns"))
    await asyncio.sleep(0.2)
    assert not waiting.done() and runctl.read_progress(engine.run_dir)["state"] == "paused"
    runctl.clear_flag(engine.run_dir, "pause")
    await asyncio.wait_for(waiting, timeout=5.0)
    assert [event["event"] for event in _events(engine, "run_paused", "run_continued")] == ["run_paused", "run_continued"]
    assert runctl.read_progress(engine.run_dir)["state"] == "running"


async def test_a_run_resumes_from_the_end_of_its_last_whole_day(tmp_path, monkeypatch):
    first = _engine(tmp_path, days=2)
    first._build_plan()
    first._started_real = 1.0
    session = first.plan[0]
    assert await first._run_session(session) is True
    first._counts["sessions_ok"] += 1
    first._next_session = 1
    facts = first.layout.root / "memory" / first.config.neko.character_name / "facts.json"
    facts.write_bytes(json.dumps([{"id": "fact_1", "text": "第一天记下的"}], ensure_ascii=False).encode("utf-8"))
    first.ledger.record_improvised("小满的同事老周请了奶茶", sim_time=first.sim_now(), sim_day=1,
                                   session_id=session.session_id, turn_index=1, message="m")
    logs = first.layout.root / "logs"
    logs.mkdir()
    day_one_log = "2027-03-01 20:10:00 - N.E.K.O.Memory - INFO - [ReflectionSynth] 奈奈: 合成 1 条新 reflection\n".encode("utf-8")
    (logs / "N.E.K.O_Memory_20270301.log").write_bytes(day_one_log)
    await first._reach(first.day_end(1), why="test")
    assert snapshots.list_days(first.run_dir) == [1]
    said_on_day_one = len(first.recorder.read_stream("conversation"))
    her_context_then = [dict(item) for item in first.simuser.context.items]
    her_state_then = json.loads(json.dumps(first._her))
    rng_then = first.rng.getstate()
    counts_then = {key: value for key, value in first._counts.items() if not key.endswith("_real_ms")}

    # Day 2 gets half way: more is said, memory moves on, then the orchestrator dies.
    assert await first._run_session(_session("d02-evening", day=2)) is True
    facts.write_bytes(json.dumps([{"id": "fact_1", "text": "第一天记下的"}, {"id": "fact_2", "text": "第二天的半截"}], ensure_ascii=False).encode("utf-8"))
    first.ledger.record_improvised("第二天才说的事", sim_time=first.sim_now(), sim_day=2,
                                   session_id="d02", turn_index=1, message="m")
    first.rng.random()
    assert len(first.recorder.read_stream("conversation")) > said_on_day_one
    # The stack went on logging in that half day: more in the file it had, and a file for the new day.
    day_two_log = "2027-03-02 09:00:00 - N.E.K.O.Memory - INFO - [ReflectionSynth] 奈奈: 合成 2 条新 reflection\n".encode("utf-8")
    with (logs / "N.E.K.O_Memory_20270301.log").open("ab") as handle:
        handle.write(day_two_log)
    (logs / "N.E.K.O_Memory_20270302.log").write_bytes(day_two_log)
    # It had been stopped once before and wrote a summary then.
    first.recorder.write_json("summary.json", {"stopped_on_request": True, "counts": {"user:message": 1}})

    # Day 2 had even ended once before, with the stack still at work: a snapshot kept for what it
    # shows of the day, and not one to resume from.
    snapshots.take(
        first.run_dir, first.layout.root, day=2, sim_time="2027-03-03T04:00:00",
        character_name=first.config.neko.character_name, stack_running=True, quiet=False,
    )
    assert snapshots.list_days(first.run_dir) == [1, 2] and snapshots.latest_resumable(first.run_dir)[0] == 1
    # The orchestrator is gone, but the stack it started may still be winding down, and it writes
    # until it is gone. While it is there nothing is put back, and the run is left for a later try.
    old_stack = runctl.hold_stack(first.run_dir)
    assert old_stack is not None
    said = []
    early = Engine(first.config, run_dir=first.run_dir, log=said.append, resume=True)
    early._build_plan()
    facts_then = facts.read_bytes()
    with monkeypatch.context() as patch:
        ticks = iter(range(0, 100_000, 25))
        patch_module_clock(patch, engine_module, sleep=lambda _seconds: None, monotonic=lambda: next(ticks))
        with pytest.raises(EngineError, match="is still running after 60 s; nothing was put back"):
            early._prepare_resume()
    assert early._owner is None and facts.read_bytes() == facts_then
    assert not (first.run_dir / "record" / "discarded").exists()
    assert len([line for line in said if "still winding down" in line]) == 1
    # It goes while the next resume is waiting for it, and that resume goes on.
    second = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    second._build_plan()
    held_while_put_back = []
    real_restore = snapshots.restore_root

    def restore(run_dir, root, day):
        held_while_put_back.append(runctl.hold_stack(run_dir) is None)
        return real_restore(run_dir, root, day)

    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "restore_root", restore)
        patch_module_clock(patch, engine_module, sleep=lambda _seconds: old_stack.release())
        second._prepare_resume()
    assert not old_stack.held
    # The stack's lock is this orchestrator's from the moment the old stack is gone until everything
    # is back in place. A stack that was still coming up when its orchestrator was killed has not
    # asked for the lock yet, and would get it, and write, the moment it were let go.
    assert held_while_put_back == [True]
    # The snapshot of the day that is walked again went with the rest of what was set aside: left
    # where it was, it would be read as day 2's memory beside a record that has no day 2 any more.
    assert snapshots.list_days(first.run_dir) == [1]
    assert (second.layout.record / "discarded" / "01" / "snapshots" / "day-02" / "meta.json").is_file()
    free = runctl.hold_stack(first.run_dir)
    assert free is not None
    free.release()
    # A run that is going again has no summary: the old one is with the rest of what was set aside.
    assert not (second.layout.record / "summary.json").exists()
    assert json.loads((second.layout.record / "discarded" / "01" / "summary.json").read_bytes())["stopped_on_request"] is True
    # The stack's logs end where day 1 ended as well, or the half day that is run again would be
    # in them twice and every count taken from them (which loop worked on which day) with it.
    assert (logs / "N.E.K.O_Memory_20270301.log").read_bytes() == day_one_log
    assert not (logs / "N.E.K.O_Memory_20270302.log").exists()
    set_aside = second.layout.record / "discarded" / "01" / "logs"
    assert (set_aside / "N.E.K.O_Memory_20270301.log").read_bytes() == day_two_log
    assert (set_aside / "N.E.K.O_Memory_20270302.log").read_bytes() == day_two_log
    assert records.loop_activity_by_day(second.run_dir, start=START)["reflection_synthesis"] == {"1": 1}
    # While this orchestrator has the run, another one does not get to put it back a second time.
    rival = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    rival._build_plan()
    with pytest.raises(EngineError, match="another orchestrator is at work"):
        rival._prepare_resume()
    assert not (second.layout.record / "discarded" / "02").exists()
    assert len(second.recorder.read_stream("conversation")) == said_on_day_one
    # The data root is day 1's again, and the record ends where day 1 ended.
    assert json.loads(facts.read_bytes()) == [{"id": "fact_1", "text": "第一天记下的"}]
    assert len(second.recorder.read_stream("conversation")) == said_on_day_one
    assert (second.layout.record / "discarded" / "01" / "conversation.jsonl").is_file()
    # The orchestrator is where it was: same day, same place in the plan, same dice, same counts.
    assert second._day_done == 1 and second._next_session == 1
    # The stand-in stack's clock ticks on in real time between the boundary and the checkpoint.
    assert abs((second.sim_now() - first.day_end(1)).total_seconds()) < 2.0 and not second.stack_up
    assert second.rng.getstate() == rng_then
    assert {
        key: value for key, value in second._counts.items() if key != "resumes" and not key.endswith("_real_ms")
    } == counts_then
    assert second._counts["resumes"] == 1
    # Her context is what it was when day 1 ended, item for item, and so is what she knows of her last moment;
    # what she saw and did on day 2 went with the rest of what was set aside.
    her(second, begin=False)
    second._take_up_her_side()
    assert second.simuser.context.items == her_context_then and second._her == her_state_then
    assert SimUserContext.load(second.layout.record / "simuser_context.jsonl").items == her_context_then
    assert (second.layout.record / "discarded" / "01" / "simuser_context.jsonl").is_file()
    assert [event["matches_checkpoint"] for event in _events(second, "simuser_context_restored")] == [True]
    # The ledger is read back, and the next fact she makes up continues its numbering.
    assert [entry.text for entry in second.ledger.entries] == ["小满的同事老周请了奶茶"]
    entry = second.ledger.record_improvised("续跑之后说的", sim_time=second.sim_now(), sim_day=2,
                                            session_id="d02", turn_index=1, message="m")
    assert entry.fact_id == "improvised-2"
    resumed = [event for event in second.recorder.read_stream("events") if event["event"] == "run_resumed"][0]
    assert resumed["from_day"] == 1 and resumed["cut_back"]["conversation.jsonl"] > 0
    assert resumed["retired_snapshots"] == [2]
    # The record still says that day 1 ended, and what its snapshot held.
    kept = [event for event in second.recorder.read_stream("events") if event["event"] in ("day_end", "day_snapshot")]
    assert [(event["event"], event["day"]) for event in kept] == [("day_end", 1), ("day_snapshot", 1)]
    assert kept[1]["read_back"] is True and kept[1]["snapshot"]["counts"]["facts"] == 1

    assert set(resumed["cut_back_logs"]) == {"N.E.K.O_Memory_20270301.log", "N.E.K.O_Memory_20270302.log"}
    # Once this orchestrator lets go, the run can be taken up by another.
    second._release_ownership()

    # A plan that is no longer the one the run was stopped in is refused, not silently walked,
    # and the orchestrator that was refused does not keep the run directory to itself.
    third = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    third._build_plan()
    third.plan = third.plan[:-1]
    assert plan_fingerprint(third.plan, third.downtimes) != plan_fingerprint(second.plan, second.downtimes)
    with pytest.raises(EngineError, match="not the plan this run was stopped in"):
        third._prepare_resume()
    assert third._owner is None

    # The checkpoint is chosen with the run directory already held: chosen before, it could be
    # a day behind by the time the lock is had.
    fourth = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    fourth._build_plan()
    held_when_chosen = []
    real_latest = snapshots.latest_resumable

    def latest(run_dir):
        held_when_chosen.append(fourth._owner is not None and runctl.hold_run(run_dir) is None)
        return real_latest(run_dir)

    monkeypatch.setattr(snapshots, "latest_resumable", latest)
    # And what the checkpoint says was on record has to be there still, before anything is put back.
    conversation = fourth.run_dir / "record" / "conversation.jsonl"
    whole = conversation.read_bytes()
    conversation.write_bytes(whole[: len(whole) // 2])
    facts_before = facts.read_bytes()
    with pytest.raises(EngineError, match="conversation.jsonl has"):
        fourth._prepare_resume()
    assert held_when_chosen == [True] and fourth._owner is None
    assert facts.read_bytes() == facts_before and not (fourth.run_dir / "record" / "discarded" / "02").exists()
    conversation.write_bytes(whole)
    fourth._prepare_resume()
    fourth._release_ownership()

    # Putting things back fails half way: the stack's lock is let go all the same.
    fifth = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    fifth._build_plan()

    def no_room(run_dir, root, day):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "restore_root", no_room)
        with pytest.raises(OSError, match="No space left"):
            fifth._prepare_resume()
    free = runctl.hold_stack(first.run_dir)
    assert free is not None
    free.release()
    fifth._release_ownership()


async def test_a_closure_on_its_way_when_the_day_ended_is_carried_out_after_a_resume(tmp_path):
    # Her last session of day 1 ends just before 04:00 and the computer goes off ten minutes
    # later, on the other side of the day's end. The checkpoint of that day already has the
    # session behind it; it has to say that the stop is still to come.
    late = PlannedSession(session_id="d01-late_night", day=1, kind="late_night", start=dt.datetime(2027, 3, 2, 3, 50))
    morning = _session("d02-morning", day=2, hour=9, kind="morning")
    overnight = _night(late)
    first = _engine(tmp_path, days=3, turns=1)
    first.plan, first.downtimes = [late, morning], [overnight]
    first._started_real = 1.0
    assert await first._run_session(late) is True
    first._next_session = 1
    await first._after_session(late)
    assert snapshots.list_days(first.run_dir) == [1] and not first.stack_up and first._pending_closure is None
    _day, checkpoint = snapshots.latest_resumable(first.run_dir)
    assert checkpoint["stack_running"] is True and checkpoint["pending_closure"]["downtime_id"] == "d01-overnight"
    stop_at = dt.datetime.fromisoformat(checkpoint["pending_closure"]["stop_at"])
    assert dt.datetime(2027, 3, 2, 4, 0) < stop_at < morning.start

    # The orchestrator dies some time on day 2. The run is taken up from that checkpoint.
    second = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    second.plan, second.downtimes = [late, morning], [overnight]
    second._prepare_resume()
    try:
        assert second._next_session == 1 and second._pending_closure == checkpoint["pending_closure"]
        second.stack, second.front = FakeStack(), FakePage()
        her(second, begin=False)
        await second._start_stack(second.sim_now(), why="resumed")
        await second._finish_pending_closure()
        # The computer is off until she sits down at it in the morning, as the plan says, and not left running.
        assert not second.stack_up and second._down_until is None and second._down_kind == "overnight"
        assert second._pending_closure is None
        assert second.stack.lifecycle[-1] == "stop:nekobox:overnight"
        resumed_closure = [event for event in second.recorder.read_stream("events") if event["event"] == "app_closure_resumed"]
        assert len(resumed_closure) == 1 and resumed_closure[0]["downtime"]["downtime_id"] == "d01-overnight"
        stopped = [event for event in second.recorder.read_stream("events") if event["event"] == "app_stopped"][-1]
        assert stopped["kind"] == "overnight"
        assert abs((dt.datetime.fromisoformat(stopped["sim_time"]) - stop_at).total_seconds()) < 5.0
        # A closure that is no longer in the plan is said out loud, and nothing is stopped for it.
        second._pending_closure = {"downtime_id": "d09-nothing", "stop_at": "2027-03-09T00:00:00"}
        await second._finish_pending_closure()
        assert [event["event"] for event in second.recorder.read_stream("events")][-1] == "app_closure_not_resumed"
    finally:
        second._release_ownership()


def test_a_run_without_a_snapshot_cannot_be_resumed(tmp_path):
    engine = _engine(tmp_path)
    engine.resuming = True
    engine._build_plan()
    with pytest.raises(EngineError, match="no end-of-day snapshot"):
        engine._prepare_resume()
    with pytest.raises(EngineError, match="not a run that can be resumed"):
        Engine.for_resume(tmp_path / "nowhere")


def test_a_window_title_that_is_not_from_the_library_is_reported(tmp_path):
    engine = _engine(tmp_path, library=True)
    lines = [
        {"request": {"messages": [{"role": "user", "content": "window_title: Stardew Valley\nactive_window: Stardew Valley (gaming/game)"}]}, "response": {"text": "ok"}},
        {"request": {"messages": [{"role": "user", "content": "window_title: Somebody's real browser tab - Chrome"}]}, "response": None},
    ]
    (engine.layout.record / "neko_llm_calls.jsonl").write_bytes(
        "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode("utf-8")
    )
    evidence = engine._prompt_evidence()
    assert evidence["requests_recorded"] == 2 and evidence["requests_with_reply_recorded"] == 1
    assert evidence["window_titles_not_from_library"] == ["Somebody's real browser tab - Chrome"]
    assert evidence["window_titles_in_prompts"]["Stardew Valley"] == 1


async def test_what_the_stack_connected_to_on_this_machine_is_added_up_over_its_boots(tmp_path):
    engine = _engine(tmp_path)
    await engine._read_child_audit()
    # Only this machine's own ports are kept here; hosts elsewhere are in the resolved names.
    assert engine._loopback_connections() == {"127.0.0.1:47912": 5}
    engine._boot_is_over()
    engine.stack.real_app_hits = 2
    await engine._read_child_audit()
    assert engine._loopback_connections() == {"127.0.0.1:47912": 10, "127.0.0.1:48911": 2}
    assert engine._net_resolved() == {"example.test:443": 4}
    checkpoint = engine._checkpoint(1)
    assert checkpoint["loopback_connections"]["127.0.0.1:48911"] == 2


async def test_what_came_due_while_she_typed_comes_first_even_when_the_clock_ran_past_it(tmp_path, still_clock):
    class Overshooting(FakeStack):
        async def advance(self, *, to_epoch=None, by_seconds=None, max_real_seconds=0.0, at_once=False):
            # The clock went on a little while the jump was being made.
            return await super().advance(to_epoch=(to_epoch + 30.0) if to_epoch is not None else None, by_seconds=by_seconds,
                                         max_real_seconds=max_real_seconds, at_once=at_once)

    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave()])
    engine.stack = Overshooting()
    engine._note_clock(engine.stack._clock())
    session = _session()
    engine.plan, engine.downtimes = [session], [_inside(session, "restart", at=40.0, down=120.0)]
    engine.turn_seconds = lambda *_args: 25.0
    assert await engine._run_session(session) is True
    # Typed by 30 s on the plan; the clock stood at 60 s when she was done, past the restart at 40 s: it came first.
    assert engine.front.sent == [] and "（你正打着字，这条没发出去。）" in results(engine)[1]


async def test_what_comes_due_after_her_time_was_up_while_she_typed_does_not_find_her_there(tmp_path, still_clock):
    class Overshooting(FakeStack):
        async def advance(self, *, to_epoch=None, by_seconds=None, max_real_seconds=0.0, at_once=False):
            return await super().advance(to_epoch=(to_epoch + 30.0) if to_epoch is not None else None, by_seconds=by_seconds,
                                         max_real_seconds=max_real_seconds, at_once=at_once)

    engine = _engine(tmp_path, steps=[OPEN, say("m1"), leave()])
    engine.stack = Overshooting()
    engine._note_clock(engine.stack._clock())
    session = _session()
    following = PlannedSession(session_id="d01-late_night", day=1, kind="late_night", start=session.start + dt.timedelta(seconds=660))
    # The clock runs 30 s past every jump: she sits down at 30 s, her time is up at 90 s (a minute at least),
    # she is done typing by 75 s on the plan and at 105 s in fact; the crash is at 100 s, after her time.
    engine.plan, engine.downtimes = [session, following], [_inside(session, "crash", at=70.0)]
    engine.turn_seconds = lambda *_args: 45.0
    assert await engine._run_session(session) is True
    assert engine.front.sent == [] and results(engine)[1] == "（没发出去：还没打完你就得走了。）"
    # She was gone by then: nothing reopened the application for her inside the moment.
    assert not [event for event in _events(engine, "app_crash") if event.get("present")]
