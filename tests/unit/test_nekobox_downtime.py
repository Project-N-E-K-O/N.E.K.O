"""What phase 2 added to a nekobox run: the application closed and reopened, days ending, pictures, waiting, resuming.

Stand-ins for stack, page and user, as in ``test_nekobox_engine``; the run
directory, its record, its snapshots and the picture library are real files
below ``tmp_path``.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from tests.nekobox import runctl, snapshots
from tests.nekobox.config import AppClosed, load_run_config
from tests.nekobox.engine import Engine, EngineError, StopRequested, plan_fingerprint
from tests.nekobox.frontend.headless import Turn
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedDowntime, PlannedSession, build_downtimes, build_schedule, summarize
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.simulated_user import SimUserMessage, build_turn_prompt, TurnContext
from tests.nekobox.stack import provision
from tests.nekobox.visuals.library import Library
from tests.unit.test_nekobox_engine import START, FakePage, FakeStack, FakeUser


def _plan(config):
    return build_schedule(
        config.routine, run_start=config.start, days=config.days, seed=config.seed,
        close_linger_seconds=config.proactive.linger_seconds,
        walk_away_linger_seconds=config.routine.walk_away_linger_seconds,
    )


# ------------------------------------------------------------------ the plan


def test_closing_the_application_never_moves_a_session():
    config = load_run_config("eighteen_days")
    sessions = _plan(config)
    none, kept_none = build_downtimes(AppClosed(overnight_probability=0.0), sessions, run_start=config.start, days=18, seed=config.seed)
    assert none == [] and kept_none == sessions
    often, kept_often = build_downtimes(AppClosed(overnight_probability=1.0), sessions, run_start=config.start, days=18, seed=config.seed)
    # Every night that has a session before it; the sessions are where they were.
    assert kept_often == sessions and all(item.kind == "overnight" for item in often)
    nights = {session.day for session in sessions if session.day < 18}
    assert len(often) == len(nights)
    by_id = {session.session_id: session for session in sessions}
    for item in often:
        last_of_its_day = [session for session in sessions if session.day == by_id[item.session_id].day][-1]
        assert item.session_id == last_of_its_day.session_id
        assert item.until.time() == dt.time(7, 20) and item.until.date() == config.start.date() + dt.timedelta(days=last_of_its_day.day)
        assert 120.0 <= item.stop_delay_seconds <= 900.0
    again, _ = build_downtimes(AppClosed(overnight_probability=1.0), sessions, run_start=config.start, days=18, seed=config.seed)
    assert again == often


def test_the_shipped_eighteen_days_close_the_application_in_all_three_ways():
    config = load_run_config("eighteen_days")
    sessions = _plan(config)
    downtimes, kept = build_downtimes(config.app_closed, sessions, run_start=config.start, days=config.days, seed=config.seed)
    summary = summarize(kept, days=config.days, downtimes=downtimes)
    assert summary["app_closed"] == {"overnight": 4, "away": 1, "crash": 1}
    away = next(item for item in downtimes if item.kind == "away")
    # Day 12 is the business trip: closed from the evening before until she is home.
    assert away.until == dt.datetime(2027, 3, 12, 21, 45) and away.session_id.startswith("d11-")
    dropped = [session.session_id for session in sessions if session not in kept]
    assert dropped and all(name.startswith("d12-") for name in dropped) and 12 in summary["days_without_sessions"]
    crash = next(item for item in downtimes if item.kind == "crash")
    session = next(item for item in kept if item.session_id == crash.session_id)
    assert crash.killed and session.kind == "evening" and session.day > 1
    assert 2 <= crash.after_turn <= session.planned_turns - 2 and 120.0 <= crash.downtime_seconds <= 600.0
    assert not any(item.killed for item in downtimes if item.kind != "crash")


def test_an_away_day_without_a_session_the_evening_before_hangs_on_the_latest_one():
    config = load_run_config("eighteen_days")
    sessions = [session for session in _plan(config) if session.day != 11]
    downtimes, kept = build_downtimes(
        AppClosed(overnight_probability=0.0, away_days=(12,)), sessions, run_start=config.start, days=18, seed=config.seed
    )
    assert [item.kind for item in downtimes] == ["away"]
    assert downtimes[0].session_id.startswith("d10-") and not any(session.day == 12 for session in kept)


# -------------------------------------------------------- the orchestrator


def _engine(tmp_path, *, page=None, user=None, library=False, days=2) -> Engine:
    config = load_run_config("one_day")
    config.days = days
    config.proactive.enabled = False
    config.resilience.no_reply_waits = (0.0, 0.0)
    config.resilience.rate_limit_waits = (0.0,)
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
    engine.simuser = user or FakeUser()
    engine._note_clock(engine.stack._clock())
    if library:
        engine.library = Library(engine.persona, directory=tmp_path / "library", samples_dir=tmp_path / "no-samples")
        engine.library.render_templates()
    return engine


def _session(session_id="d01-evening", *, day=1, hour=20, kind="evening", turns=2, ending="close", linger=300.0):
    start = (START + dt.timedelta(days=day - 1)).replace(hour=hour, minute=0)
    return PlannedSession(session_id=session_id, day=day, kind=kind, start=start, planned_turns=turns, ending=ending, linger_seconds=linger)


def _events(engine, *names):
    return [event for event in engine.recorder.read_stream("events") if not names or event["event"] in names]


async def test_a_night_with_the_computer_off_stops_the_stack_and_starts_it_at_the_reopening(tmp_path):
    engine = _engine(tmp_path, page=FakePage(greeting="早"))
    first, second = _session(), _session("d02-morning", day=2, hour=8, kind="morning")
    engine.plan = [first, second]
    engine.downtimes = [
        PlannedDowntime(downtime_id="d01-overnight", kind="overnight", session_id=first.session_id,
                        stop_delay_seconds=600.0, until=dt.datetime(2027, 3, 2, 7, 20)),
    ]
    assert await engine._run_session(first) is True
    closed_at = engine.sim_now()
    await engine._after_session(first)
    # Ten simulated minutes later the stack is stopped in order, and time stands still.
    assert engine.stack.lifecycle == ["stop:nekobox:overnight"] and not engine.stack_up
    assert engine.sim_now() - closed_at == pytest.approx(dt.timedelta(seconds=600), abs=dt.timedelta(seconds=2))
    with pytest.raises(EngineError, match="while the application is closed"):
        await engine._advance(by=10.0, why="nothing may move the clock now")

    assert await engine._run_session(second) is True
    # On the way: day 1 ended at 04:00 with the stack off, then it came up at 07:20 exactly.
    assert engine.stack.lifecycle[1] == "start:2027-03-02T07:20:00"
    order = [event["event"] for event in _events(engine, "app_stopped", "day_end", "app_started", "session_start")]
    assert order == ["session_start", "app_stopped", "day_end", "app_started", "session_start"]
    day_end = _events(engine, "day_end")[0]
    assert day_end["sim_time"] == "2027-03-02T04:00:00" and day_end["application_running"] is False
    assert _events(engine, "day_snapshot")[0]["snapshot"]["stack_running"] is False
    assert snapshots.list_days(engine.run_dir) == [1]
    started = _events(engine, "app_started")[0]
    assert started["boot"] == 2 and "overnight" in started["why"]
    # Nothing was asked of the stack between the stop and the start.
    stopped_epoch = dt.datetime.fromisoformat(_events(engine, "app_stopped")[0]["sim_time"]).timestamp()
    assert not [row for row in engine.recorder.read_stream("advances")
                if stopped_epoch < dt.datetime.fromisoformat(row["sim_after"]).timestamp() < dt.datetime(2027, 3, 2, 7, 20).timestamp()]
    # The page was opened anew and asked for its greeting.
    assert engine.front.log.count("greeting_check") == 2
    assert engine._counts["boots"] == 1 and engine._counts["app_closed:overnight"] == 1


async def test_a_closure_the_session_ran_past_is_skipped(tmp_path):
    engine = _engine(tmp_path)
    session = _session()
    downtime = PlannedDowntime(downtime_id="x", kind="overnight", session_id=session.session_id,
                               stop_delay_seconds=600.0, until=session.start + dt.timedelta(minutes=1))
    engine.plan, engine.downtimes = [session], [downtime]
    assert await engine._run_session(session) is True
    await engine._after_session(session)
    assert engine.stack_up and engine.stack.lifecycle == []
    assert _events(engine, "app_closed_skipped")


async def test_a_crash_in_mid_session_kills_the_stack_and_the_conversation_goes_on_after_it(tmp_path):
    user = FakeUser()
    engine = _engine(tmp_path, user=user)
    session = _session(turns=4)
    crash = PlannedDowntime(downtime_id="d01-crash", kind="crash", session_id=session.session_id, after_turn=2, downtime_seconds=300.0)
    engine.plan, engine.downtimes = [session], [crash]
    assert await engine._run_session(session) is True
    # Killed, not stopped: no shutdown request went to the stack.
    assert engine.stack.lifecycle[0] == "kill" and engine.stack.lifecycle[1].startswith("start:")
    stopped, started = _events(engine, "app_stopped")[0], _events(engine, "app_started")[0]
    assert stopped["killed"] is True and stopped["kind"] == "crash"
    gap = dt.datetime.fromisoformat(started["sim_time"]) - dt.datetime.fromisoformat(stopped["sim_time"])
    assert gap == pytest.approx(dt.timedelta(seconds=300), abs=dt.timedelta(seconds=2))
    # Two exchanges before, the rest after; she is told the application closed on her.
    triggers = [context[0] for context in user.contexts]
    assert triggers == ["open", "chat", "crash_reopen", "chat"]
    assert engine.front.log.count("open") == 2 and len(engine.front.sent) == 4
    closings = [event["ending"] for event in _events(engine, "page_closed")]
    assert closings == ["app_crash", "close"]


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
    user = FakeUser()
    page = SilentOnce({1})
    page.statuses = ["LLM_CONNECTION_EXHAUSTED"]
    engine = _engine(tmp_path, page=page, user=user)
    assert await engine._run_session(_session(turns=2)) is True
    # Three different messages went out: the one that got nothing, and two more.
    assert page.sent == ["m1", "m2", "m3"]
    assert [context[0] for context in user.contexts] == ["open", "no_reply", "chat"]
    rows = engine.recorder.read_stream("conversation")
    assert [(row["role"], row["text"]) for row in rows[:3]] == [("user", "m1"), ("user", "m2"), ("assistant", "reply to m2")]
    assert rows[1]["trigger"] == "no_reply"
    failed = _events(engine, "reply_failed")[0]
    assert failed["limited"] is False and "LLM_CONNECTION_EXHAUSTED" in failed["reason"]
    waits = _events(engine, "waiting")
    assert [event["why"] for event in waits] == ["no_reply"]
    assert engine._counts["turns_without_reply"] == 1 and engine._counts["turns_rate_limited"] == 0
    # The simulated user's prompt for that turn says so in her own terms.
    context = TurnContext(session_id="s", session_kind="evening", sim_now=START, sim_day=1, turn_index=2,
                          planned_turns=3, character_name="奈奈", trigger="no_reply")
    prompt, _offered = build_turn_prompt(engine.persona, Ledger(engine.persona), context, [])
    assert "没有得到回复" in prompt


async def test_a_rate_limit_makes_the_run_wait_instead_of_failing(tmp_path):
    page = SilentOnce({1, 2})
    page.statuses = ["API_QUOTA_TIME"]
    engine = _engine(tmp_path, page=page)
    assert await engine._run_session(_session(turns=2)) is True
    assert [event["why"] for event in _events(engine, "waiting")] == ["rate_limit", "rate_limit"]
    assert engine._counts["turns_rate_limited"] == 2 and engine._counts["waits:rate_limit"] == 2
    assert all(event["limited"] for event in _events(engine, "reply_failed"))

    # The provider's 429 is seen in the stack's own totals even when the page shows no code for it.
    class Limited(SilentOnce):
        async def reply_to(self, text, *, timeout=0.0):
            if len(self.sent) in self.silent:
                engine.stack.rate_limited += 1
            return await super().reply_to(text, timeout=timeout)

    engine = _engine(tmp_path / "second", page=Limited({1}))
    assert await engine._run_session(_session(turns=1)) is True
    assert _events(engine, "reply_failed")[0]["limited"] is True

    # Too many in a row and the session is given up; the run itself decides what follows.
    engine = _engine(tmp_path / "third", page=SilentOnce(set(range(1, 40))))
    engine.front.statuses = ["API_RATE_LIMIT"]
    engine.config.resilience.rate_limit_attempts = 3
    assert await engine._run_session(_session(turns=2)) is False
    assert len(_events(engine, "waiting")) == 3 and _events(engine, "session_gave_up")


class Tells(FakeUser):
    """Tells the facts it is given, one message each, then leaves."""

    def __init__(self, *facts):
        super().__init__()
        self.facts = list(facts)

    async def next_message(self, context, dialogue, *, pictures=None):
        message = await super().next_message(context, dialogue, pictures=pictures)
        index = len(self.contexts) - 1
        message.revealed = [self.facts[index]] if index < len(self.facts) else []
        return message


async def test_a_picture_goes_out_with_the_message_that_tells_its_fact_and_only_once(tmp_path):
    user = Tells("d04-badminton-1", "d04-badminton-1", "p-hamster")
    engine = _engine(tmp_path, user=user, library=True)
    session = _session("d04-evening", day=4, hour=22, turns=3)
    engine._day_done = 3
    assert await engine._run_session(session) is True
    page = engine.front
    # One picture, with the first telling; the second telling of the same fact sends none.
    assert [len(images) for images in page.images] == [1, 0, 0]
    picture = engine.library.picture("d04-badminton-score")
    assert page.images[0][0] == picture.read() and page.images[0][0][:3] == b"\xff\xd8\xff"
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert rows[0]["image_id"] == "d04-badminton-score" and rows[0]["image_sha256"] == picture.sha256
    assert "比分：小满 21 : 17 老周" in rows[0]["image_depicts"] and "image_id" not in rows[1]
    # The ledger holds what the picture shows, as the answer to check NEKO's reading against.
    images = [entry for entry in engine.ledger.entries if entry.source == "image"]
    assert len(images) == 1 and images[0].image_id == "d04-badminton-score"
    assert images[0].image_facts == ["d04-badminton-1"] and "胜者：小满" in images[0].image_depicts
    assert engine.ledger.summary()["images_sent"] == 1 and engine._counts["images_sent"] == 1
    assert "image:d04-badminton-score" not in engine.ledger.disclosed_ids()
    # She was told she has the picture, until it was sent.
    assert "d04-badminton-1" in user.pictures_offered[0] and "d04-badminton-1" not in user.pictures_offered[1]
    # What she sees of the conversation afterwards says a picture went with that message.
    assert engine.dialogue[0]["image"] == "今晚羽毛球计分板的截图"


async def test_the_screen_and_the_desktop_follow_what_she_is_doing(tmp_path):
    engine = _engine(tmp_path, library=True)
    engine.config.proactive.enabled = True
    engine.config.proactive.max_requests_per_linger = 1
    session = _session(turns=1, ending="walk_away", linger=400.0)  # day 1, 20:00: the farming game is on
    assert await engine._run_session(session) is True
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


async def test_without_a_library_nothing_is_shown_and_nothing_is_sent(tmp_path):
    user = Tells("d04-badminton-1")
    engine = _engine(tmp_path, user=user)
    assert await engine._run_session(_session(turns=1)) is True
    assert engine.front.images == [[]] and engine.front.screens == [] and engine.front.vision_enabled is False
    assert user.pictures_offered == [{}]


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


async def test_a_run_resumes_from_the_end_of_its_last_whole_day(tmp_path):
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
    await first._reach(first.day_end(1), why="test")
    assert snapshots.list_days(first.run_dir) == [1]
    said_on_day_one = len(first.recorder.read_stream("conversation"))
    rng_then = first.rng.getstate()
    counts_then = {key: value for key, value in first._counts.items() if not key.endswith("_real_ms")}

    # Day 2 gets half way: more is said, memory moves on, then the orchestrator dies.
    assert await first._run_session(first.plan[1]) is True
    facts.write_bytes(json.dumps([{"id": "fact_1", "text": "第一天记下的"}, {"id": "fact_2", "text": "第二天的半截"}], ensure_ascii=False).encode("utf-8"))
    first.ledger.record_improvised("第二天才说的事", sim_time=first.sim_now(), sim_day=2,
                                   session_id="d02", turn_index=1, message="m")
    first.rng.random()
    assert len(first.recorder.read_stream("conversation")) > said_on_day_one

    second = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    second._build_plan()
    second._prepare_resume()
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
    assert len(second.dialogue) == said_on_day_one and second.dialogue[0]["text"] == "m1"
    # The ledger is read back, and the next fact she makes up continues its numbering.
    assert [entry.text for entry in second.ledger.entries] == ["小满的同事老周请了奶茶"]
    entry = second.ledger.record_improvised("续跑之后说的", sim_time=second.sim_now(), sim_day=2,
                                            session_id="d02", turn_index=1, message="m")
    assert entry.fact_id == "improvised-2"
    resumed = [event for event in second.recorder.read_stream("events") if event["event"] == "run_resumed"][0]
    assert resumed["from_day"] == 1 and resumed["cut_back"]["conversation.jsonl"] > 0
    # The record still says that day 1 ended, and what its snapshot held.
    kept = [event for event in second.recorder.read_stream("events") if event["event"] in ("day_end", "day_snapshot")]
    assert [(event["event"], event["day"]) for event in kept] == [("day_end", 1), ("day_snapshot", 1)]
    assert kept[1]["read_back"] is True and kept[1]["snapshot"]["counts"]["facts"] == 1

    # A plan that is no longer the one the run was stopped in is refused, not silently walked.
    third = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    third._build_plan()
    third.plan = third.plan[:-1]
    assert plan_fingerprint(third.plan, third.downtimes) != plan_fingerprint(second.plan, second.downtimes)
    with pytest.raises(EngineError, match="not the plan this run was stopped in"):
        third._prepare_resume()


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
