"""Edges of a nekobox run that only show when something goes wrong at an awkward moment.

A stack killed in the middle of a line, a record shorter than its checkpoint
says, a process id handed to another program, a pause that outlasts an idle
window, an answer of the wrong shape from a model. No stack, no network:
the orchestrator runs on the stand-ins of the other nekobox tests.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import re
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from tests.nekobox import keys, mcp_server, records, runctl, snapshots
from tests.nekobox.clock.sim_clock import SimClock
from tests.nekobox.config import RunConfigError
from tests.nekobox.engine import Engine, _Moment, title_is_from
from tests.nekobox.simuser.simulated_user import SimUserMessage
from tests.nekobox.stack import instrument
from tests.nekobox.visuals import generate, templates
from tests.nekobox.visuals.library import Library, _read_manifest
from tests.unit.test_nekobox_downtime import SilentOnce, _engine, _events, _session
from tests.unit.test_nekobox_engine import START, FakePage
from tests.unit.test_nekobox_visuals import FakeProvider, key_file, persona  # noqa: F401 - fixtures

CHAT_URL = "https://www.example.invalid/text/v1/chat/completions"


# ------------------------------------------------------------------ the orchestrator


def _moment() -> _Moment:
    return _Moment(session=_session(), started=0.0, deadline=float("inf"))


async def test_a_message_that_went_out_is_on_record_before_anything_else_is_waited_for(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page)
    await engine._open_page(_session())
    sent = []
    real_begin, real_desktop = page.begin_text, engine.stack.desktop

    async def begin_text(text, *, images=None):
        sent.append(text)
        return await real_begin(text, images=images)

    async def desktop(**fields):
        if sent:
            raise asyncio.CancelledError()  # Ctrl-C, in the first thing that waits after the send
        return await real_desktop(**fields)

    page.begin_text, engine.stack.desktop = begin_text, desktop
    with pytest.raises(asyncio.CancelledError):
        await engine._send(_session(), SimUserMessage(text="m1"), _moment())
    # The stack has the message; so does the record.
    rows = engine.recorder.read_stream("conversation")
    assert [(row["role"], row["text"]) for row in rows] == [("user", "m1")] and sent == ["m1"]


async def test_a_count_that_could_not_be_read_does_not_make_a_turn_look_rate_limited(tmp_path):
    engine = _engine(tmp_path, page=SilentOnce({1}))
    engine.stack.rate_limited = 3  # limits met earlier in this boot
    await engine._open_page(_session())
    real_state, reads = engine.stack.state, []

    async def state() -> dict:
        reads.append(1)
        if len(reads) == 1:
            raise httpx.ReadTimeout("the control channel did not answer")
        return await real_state()

    engine.stack.state = state
    outcome = await engine._send(_session(), SimUserMessage(text="m1"), _moment())
    # No reply, and nothing says a limit was met this time: the reading before the
    # send failed, and the 3 after it is not "3 more than nothing".
    assert outcome.replied is False and outcome.limited is False and len(reads) >= 2
    assert _events(engine, "reply_failed")[0]["limited"] is False
    # Two readings that both worked, the second higher: that is a limit.
    engine = _engine(tmp_path / "second", page=SilentOnce({1}))
    await engine._open_page(_session())
    real_reply = engine.front.reply_to

    async def reply_to(text, *, timeout=0.0):
        engine.stack.rate_limited += 1
        return await real_reply(text, timeout=timeout)

    engine.front.reply_to = reply_to
    assert (await engine._send(_session(), SimUserMessage(text="m1"), _moment())).limited is True


async def test_a_pause_that_outlasts_the_idle_window_sends_no_request_into_it(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page)
    engine.config.proactive.enabled = True
    engine.config.proactive.max_requests_per_linger = 5
    session = _session(linger=300.0)
    await engine._open_page(session)
    engine._last_user_message_epoch = engine.sim_epoch() - 600.0

    async def paused_for_an_hour(where: str) -> None:
        # Simulated time goes on at real speed while a run is paused.
        engine.stack.sim_epoch += 3600.0
        engine._note_clock(engine.stack._clock())

    engine._control_point = paused_for_an_hour
    await engine._idle(session, 300.0, attended=True, until=engine.sim_epoch() + 3 * 3600.0)
    assert page.log.count("proactive") == 0 and not _events(engine, "proactive_request")


async def test_a_day_whose_stack_did_not_settle_is_copied_but_not_resumed_from(tmp_path):
    engine = _engine(tmp_path, days=3)
    engine._started_real = 1.0
    engine.plan = [_session(), _session("d02-evening", day=2)]

    async def still_busy(max_real_seconds=30.0) -> dict:
        return {"quiet": False, "clock": engine.stack._clock()}

    real_quiet, engine.stack.wait_quiet = engine.stack.wait_quiet, still_busy
    await engine._reach(engine.day_end(1), why="test")
    meta = snapshots.read_meta(engine.run_dir, 1)
    # What the day came to is kept; a copy taken under a stack at work is not a state to go back to.
    assert meta["quiet"] is False and meta["resumable"] is False and snapshots.latest_resumable(engine.run_dir) is None
    assert _events(engine, "day_snapshot_while_busy") and engine._counts["snapshots_while_busy"] == 1
    engine.stack.wait_quiet = real_quiet
    await engine._reach(engine.day_end(2), why="test")
    assert snapshots.read_meta(engine.run_dir, 2)["quiet"] is True and snapshots.latest_resumable(engine.run_dir)[0] == 2
    with pytest.raises(snapshots.SnapshotError, match="cannot carry a checkpoint"):
        snapshots.take(engine.run_dir, engine.layout.root, day=3, sim_time="t", character_name="x",
                       stack_running=True, checkpoint={"version": 1}, quiet=False)


async def test_a_day_copied_while_something_was_written_under_the_copy_is_taken_again(tmp_path, monkeypatch):
    # The stack is quiet when the copy starts, and nothing holds it still while the copy is made:
    # its timers go on, and one may write to memory or call a model in that moment. A copy made
    # across such a write does not go with the sizes its checkpoint took of the record.
    engine = _engine(tmp_path, days=4)
    engine._started_real = 1.0
    engine.plan = [_session(), _session("d02-evening", day=2), _session("d03-evening", day=3)]
    name = engine.config.neko.character_name
    facts = engine.layout.root / "memory" / name / "facts.json"
    facts.parent.mkdir(parents=True, exist_ok=True)
    facts.write_bytes(b"[]")
    real_take = snapshots.take
    under_the_copy = []  # what the stack does while each copy is made, in turn
    to_go_back_to = []  # the day a resume would start from, right after each copy and before it was looked at

    def take(run_dir, root, **arguments):
        meta = real_take(run_dir, root, **arguments)
        latest = snapshots.latest_resumable(run_dir)
        to_go_back_to.append(latest[0] if latest else None)
        if under_the_copy:
            under_the_copy.pop(0)()
        return meta

    def append(path, data):
        with path.open("ab") as handle:
            handle.write(data)

    monkeypatch.setattr(snapshots, "take", take)

    # Memory is written while day 1 is copied. The day is taken again, and the copy with nothing
    # written under it is the one kept: it can be resumed from, and it has what was written.
    under_the_copy[:] = [lambda: facts.write_bytes(json.dumps([{"id": "fact_1", "text": "拷到一半写下的"}], ensure_ascii=False).encode("utf-8"))]
    await engine._reach(engine.day_end(1), why="test")
    meta = snapshots.read_meta(engine.run_dir, 1)
    assert meta["quiet"] is True and meta["resumable"] is True and engine._counts["snapshots_retaken"] == 1
    seen = _events(engine, "day_snapshot_written_under")
    assert len(seen) == 1 and seen[0]["written"] == [f"memory/{name}/facts.json"] and seen[0]["attempt"] == 1
    kept = snapshots.day_dir(engine.run_dir, 1) / "root" / "memory" / name / "facts.json"
    assert json.loads(kept.read_bytes())[0]["id"] == "fact_1"

    # A model call that comes back while day 2 is copied shows in the record, not in the data root.
    under_the_copy[:] = [lambda: append(engine.layout.record / "clock_journal.txt", b"a line more\n")]
    await engine._reach(engine.day_end(2), why="test")
    assert snapshots.read_meta(engine.run_dir, 2)["resumable"] is True and engine._counts["snapshots_retaken"] == 2
    assert _events(engine, "day_snapshot_written_under")[-1]["written"] == ["record/clock_journal.txt"]

    # Written under every copy: after the last try the day is kept like one of a stack that was
    # not quiet, for what it shows, and a resume would start from the day before.
    under_the_copy[:] = [lambda: append(facts, b" ")] * 3
    await engine._reach(engine.day_end(3), why="test")
    meta = snapshots.read_meta(engine.run_dir, 3)
    assert meta["quiet"] is False and meta["resumable"] is False and snapshots.latest_resumable(engine.run_dir)[0] == 2
    assert engine._counts["snapshots_retaken"] == 5 and engine._counts["snapshots_while_busy"] == 1
    assert not under_the_copy and [event["attempt"] for event in _events(engine, "day_snapshot_written_under")[-3:]] == [1, 2, 3]
    # A copy is not one to go back to before it was looked at. Killed between the copy and the look,
    # the run is resumed from the day before, never from a copy that may be half and half: two copies
    # of day 1, two of day 2, four of day 3, and right after each the place to go back to was the old one.
    assert to_go_back_to == [None, None, 1, 1, 2, 2, 2, 2]
    with pytest.raises(snapshots.SnapshotError, match="cannot carry a checkpoint"):
        snapshots.make_resumable(engine.run_dir, 3, {"version": 1})


def test_what_a_watch_over_the_data_root_goes_by(tmp_path):
    root = tmp_path / "root"
    for name in ("memory/a.json", "memory/time.db", "memory/time.db-wal", "memory/time.db-shm", "memory/x.lock", "logs/app.log"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"1")
    before = snapshots.root_state(root)
    assert sorted(before) == ["memory/a.json", "memory/time.db", "memory/time.db-wal"]
    # A database's shared-memory file is written to by whoever reads it (the copy included), a
    # lock is taken and given back, a log only grows: none of them is a write under the copy.
    for name in ("memory/time.db-shm", "memory/x.lock", "logs/app.log"):
        (root / name).write_bytes(b"22")
    # Reading a database that had no write-ahead log beside it leaves an empty one there. The copy
    # a snapshot makes is such a reading, and what it leaves is not a write under the copy.
    (root / "memory/other.db").write_bytes(b"1")
    before = snapshots.root_state(root)
    (root / "memory/other.db-wal").write_bytes(b"")
    assert snapshots.written_between(before, snapshots.root_state(root)) == []
    (root / "memory/other.db-wal").write_bytes(b"frames")
    assert snapshots.written_between(before, snapshots.root_state(root)) == ["memory/other.db-wal"]
    (root / "memory/other.db-wal").unlink()
    # A write to a database shows in its log first; one in progress, in its temporary file.
    (root / "memory/time.db-wal").write_bytes(b"22")
    (root / "memory/new.json.tmp").write_bytes(b"1")
    (root / "memory/a.json").unlink()
    assert snapshots.written_between(before, snapshots.root_state(root)) == [
        "memory/a.json", "memory/new.json.tmp", "memory/time.db-wal",
    ]


async def test_days_gone_through_and_days_with_a_snapshot_are_told_apart(tmp_path):
    engine = _engine(tmp_path, days=2)
    engine._started_real = 1.0
    engine.config.snapshots.enabled = False
    await engine._reach(engine.day_end(1), why="test")
    progress = runctl.read_progress(engine.run_dir)
    assert progress["days_done"] == 1 and progress["days_snapshotted"] == 0
    engine.config.snapshots.enabled = True
    await engine._reach(engine.day_end(2), why="test")
    assert runctl.read_progress(engine.run_dir)["days_snapshotted"] == 1


async def test_a_wake_origin_is_not_numbered_for_good_before_its_record_is_written(tmp_path):
    engine = _engine(tmp_path)

    async def wakes(since=0) -> dict:
        return {"next": since + 1, "origins": ["memory.idle_loop"], "wakes": [[START.timestamp(), 0]]}

    engine.stack.wakes = wakes
    real_append, failing = engine.recorder.append, [True]

    def append(stream, row):
        if stream == "wakes" and failing:
            failing.clear()
            raise OSError("disk full")
        return real_append(stream, row)

    engine.recorder.append = append
    with pytest.raises(OSError):
        await engine._collect_from_child()
    # Nothing is remembered that no record explains, and the wake-ups are still to be fetched.
    assert engine._wake_origins == [] and engine._wake_origin_index == {} and engine._wake_cursor == 0
    await engine._collect_from_child()
    rows = engine.recorder.read_stream("wakes")
    assert rows[-1]["new_origins"] == {"0": "memory.idle_loop"} and engine._wake_origins == ["memory.idle_loop"]


async def test_a_stop_asked_for_while_the_orchestrator_was_getting_ready_is_not_thrown_away(tmp_path, monkeypatch):
    from tests.nekobox import engine as engine_module

    def harness(where, while_preparing):
        engine = _engine(where)
        stack, page = engine.stack, engine.front
        guard = SimpleNamespace(roots=lambda: [], take_recorded=lambda: [])
        monkeypatch.setattr(engine_module.stack_process, "arm_write_guard", lambda: guard)
        monkeypatch.setattr(
            engine_module.stack_process, "reserve_ports", lambda plan, base: ({}, SimpleNamespace(release=lambda: None))
        )
        monkeypatch.setattr(engine_module.stack_process, "StackProcess", lambda *args, **kwargs: stack)
        monkeypatch.setattr(engine_module, "HeadlessFrontend", lambda *args, **kwargs: page)
        engine.prepare = while_preparing
        engine.config.snapshots.enabled = False
        engine.config.days = 1
        engine.plan = [_session()]
        engine._summarize = lambda **fields: {"failure": fields["failure"]}
        ran = []

        async def run_session(session) -> bool:
            ran.append(session.session_id)
            return True

        engine._run_session = run_session
        return engine, ran

    # A stop left by an earlier leg of the run, from before this orchestrator came up: done with.
    engine, ran = harness(tmp_path / "old", lambda: None)
    stale = runctl.set_flag(engine.run_dir, "stop", note="asked of the leg before")
    os.utime(stale, (engine._came_up_real - 60.0, engine._came_up_real - 60.0))
    assert (await engine.run())["failure"] == "" and ran == ["d01-evening"]
    assert not runctl.flag_is_set(engine.run_dir, "stop")

    # One asked for while this orchestrator was getting ready is its to honour: before the
    # application is started at all, and no session is run.
    engine, ran = harness(tmp_path / "new", lambda: None)
    engine.prepare = lambda: runctl.set_flag(engine.run_dir, "stop", note="asked while it was preparing")
    summary = await engine.run()
    assert summary["failure"].startswith("stopped on request") and "before the application was started" in summary["failure"]
    assert ran == [] and not [step for step in engine.stack.lifecycle if step.startswith("start:")]
    assert runctl.read_progress(engine.run_dir)["state"] == "stopped"


def test_clearing_an_old_stop_does_not_take_a_new_one_with_it(tmp_path, monkeypatch):
    run = tmp_path / "run"
    came_up = 1_800_000_000.0
    # Old: removed. Nothing there: nothing done.
    old = runctl.set_flag(run, "stop", note="for the leg before")
    os.utime(old, (came_up - 60.0, came_up - 60.0))
    assert runctl.clear_flag_set_before(run, "stop", came_up) is True and not runctl.flag_is_set(run, "stop")
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False
    # Set since: kept, whole, and nothing is left lying beside it.
    new = runctl.set_flag(run, "stop", note="for this one")
    os.utime(new, (came_up + 5.0, came_up + 5.0))
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False and runctl.flag_is_set(run, "stop")
    assert json.loads(new.read_bytes())["note"] == "for this one"
    assert sorted(item.name for item in runctl.control_dir(run).iterdir()) == ["stop"]

    # An old flag is there, and a new request arrives in the instant after the old one was
    # looked at: the request stays. (Looked at in place and then removed, it would go too.)
    os.utime(new, (came_up - 60.0, came_up - 60.0))
    real_replace = os.replace
    arrivals = []

    def replace(source, target):
        real_replace(source, target)
        if not arrivals:
            arrivals.append("the old flag has just been taken aside")
            runctl.set_flag(run, "stop", note="arrived in between")  # itself a write beside and a move

    monkeypatch.setattr(runctl.os, "replace", replace)
    assert runctl.clear_flag_set_before(run, "stop", came_up) is True
    monkeypatch.setattr(runctl.os, "replace", real_replace)
    assert runctl.flag_is_set(run, "stop") and json.loads(new.read_bytes())["note"] == "arrived in between"
    assert sorted(item.name for item in runctl.control_dir(run).iterdir()) == ["stop"]

    # The same moment, with a flag that is new itself: it is on its way back when a newer
    # request takes its place. The newer one is what stays, with what it says.
    os.utime(new, (came_up + 5.0, came_up + 5.0))
    arrivals.clear()
    monkeypatch.setattr(runctl.os, "replace", replace)
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False
    monkeypatch.setattr(runctl.os, "replace", real_replace)
    assert json.loads(new.read_bytes())["note"] == "arrived in between"
    assert sorted(item.name for item in runctl.control_dir(run).iterdir()) == ["stop"]

    # On a file system without links the flag goes back by being created anew, exclusively:
    # as it was when nothing came in between, and not at all over a request that did.
    def no_links(source, target):
        raise OSError(1, "links are not supported here")

    monkeypatch.setattr(runctl.os, "link", no_links)
    runctl.set_flag(run, "stop", note="still wanted")
    os.utime(new, (came_up + 5.0, came_up + 5.0))
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False
    assert json.loads(new.read_bytes())["note"] == "still wanted"
    # It is the flag it was, set when it was set: asked again, the answer is the same.
    assert new.stat().st_mtime == came_up + 5.0
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False

    def no_links_and_a_newer_request(source, target):
        runctl.set_flag(run, "stop", note="newer")
        raise OSError(1, "links are not supported here")

    monkeypatch.setattr(runctl.os, "link", no_links_and_a_newer_request)
    assert runctl.clear_flag_set_before(run, "stop", came_up) is False
    assert json.loads(new.read_bytes())["note"] == "newer"
    # The newer request keeps the time it was made, too: the flag that gave way does not leave its own on it.
    assert new.stat().st_mtime != came_up + 5.0
    assert sorted(item.name for item in runctl.control_dir(run).iterdir()) == ["stop"]


def test_a_stop_put_back_by_creating_it_anew_gets_its_time_through_the_handle(tmp_path, monkeypatch):
    # Without links, and where a rename would write over a taken name, the flag goes back as a
    # new file with the old time. The time is set through the handle of that new file. Set
    # through the name, it would land on a newer request that took the name in between, and an
    # orchestrator that came up between the two requests would then take the newer one for old.
    run = tmp_path / "run"
    came_up = 1_800_000_000.0
    flag = runctl.set_flag(run, "stop", note="still wanted")
    os.utime(flag, (came_up + 5.0, came_up + 5.0))
    real_utime, by_handle_for_real = os.utime, os.utime in os.supports_fd
    targets, newer_time = [], []

    def no_links(source, target):
        raise OSError(1, "links are not supported here")

    def utime(target, *args, **kwargs):
        targets.append(target)
        if not by_handle_for_real:
            return  # Windows: the name cannot change hands while the handle is open, and no time is set through one
        runctl.set_flag(run, "stop", note="newer")  # the name changes hands before the time is set
        newer_time.append(flag.stat().st_mtime_ns)
        real_utime(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runctl.os, "link", no_links)
        patch.setattr(runctl, "RENAME_REFUSES_A_TAKEN_NAME", False)
        patch.setattr(runctl.os, "supports_fd", set(os.supports_fd) | {utime})
        patch.setattr(runctl.os, "utime", utime)
        assert runctl.clear_flag_set_before(run, "stop", came_up) is False
    assert targets and all(isinstance(target, int) for target in targets), targets
    assert sorted(item.name for item in runctl.control_dir(run).iterdir()) == ["stop"]
    if by_handle_for_real:
        assert json.loads(flag.read_bytes())["note"] == "newer"
        assert flag.stat().st_mtime_ns == newer_time[0] and flag.stat().st_mtime != came_up + 5.0
    else:
        assert json.loads(flag.read_bytes())["note"] == "still wanted"


def test_a_window_title_is_the_library_s_only_when_it_is_that_title():
    known = {"Stardew Valley", "运营后台 - 订单概览", 'He said "hi" - Notes', "x" * 150}
    assert title_is_from("Stardew Valley", known) and title_is_from("Stardew Valley (gaming/game)", known)
    # Sharing a beginning with a library title is another window.
    assert not title_is_from("Stardew Valley Wiki - Browser", known)
    assert not title_is_from("Stardew", known) and not title_is_from("运营后台", known)
    # Cut where the pattern that finds titles stops: at its length, or at a character it does not cross.
    assert title_is_from("x" * 120, known) and not title_is_from("x" * 119, known)
    assert title_is_from("He said ", known) and not title_is_from("He sa", known)
    # A window the product has no name for is named by its process, in lower case. The simulated
    # desktop gave it that process name, so it is the library's; another program's is not.
    processes = {"potplayermini64.exe", "chrome.exe"}
    assert title_is_from("potplayermini64.exe (entertainment/video)", known, processes)
    assert title_is_from("PotPlayerMini64.exe", known, processes)
    assert not title_is_from("potplayermini64.exe (entertainment/video)", known)
    assert not title_is_from("notepad.exe (work/editor)", known, processes)
    assert not title_is_from("potplayermini64.exe - some real file.mkv", known, processes)


def test_only_what_was_sent_to_the_model_counts_as_what_the_stack_was_shown(tmp_path):
    engine = _engine(tmp_path, library=True)
    lines = [
        # The model talks about a window title in its reply; the prompt showed the library's.
        {"request": {"messages": [{"role": "user", "content": "window_title: Stardew Valley"}]},
         "response": {"text": "window_title: Somebody's real browser tab - Chrome"}},
        {"request": {"messages": [{"role": "user", "content": "active_window: Stardew Valley Wiki - Browser"}]}, "response": None},
        # The product naming the window by the process the library gave it.
        {"request": {"messages": [{"role": "user", "content": "active_window: potplayermini64.exe (entertainment/video)"}]}, "response": None},
    ]
    (engine.layout.record / "neko_llm_calls.jsonl").write_bytes(
        "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode("utf-8") + b'{"request": {"mess'
    )
    evidence = engine._prompt_evidence()
    assert evidence["requests_recorded"] == 3 and evidence["requests_with_reply_recorded"] == 1
    assert evidence["window_titles_not_from_library"] == ["Stardew Valley Wiki - Browser"]
    assert evidence["window_titles_in_prompts"]["potplayermini64.exe (entertainment/video)"] == 1
    assert "Somebody's real browser tab - Chrome" not in evidence["window_titles_in_prompts"]


def test_a_library_title_with_a_quote_in_it_is_still_the_library_s_in_a_prompt(tmp_path):
    engine = _engine(tmp_path)
    quoted = 'He said "hi" - Notes'
    engine.library = SimpleNamespace(scenes=[SimpleNamespace(screen=SimpleNamespace(window_title=quoted))])
    lines = [
        {"request": {"messages": [{"role": "user", "content": f"window_title: {quoted}"}]}, "response": None},
        {"request": {"messages": [{"role": "user", "content": "window_title: He said goodbye"}]}, "response": None},
    ]
    (engine.layout.record / "neko_llm_calls.jsonl").write_bytes(
        "".join(json.dumps(line, ensure_ascii=False) + chr(10) for line in lines).encode("utf-8")
    )
    evidence = engine._prompt_evidence()
    # The pattern stops at the quote, and what it found ends in the space before it.
    assert "He said " in evidence["window_titles_in_prompts"]
    assert evidence["window_titles_not_from_library"] == ["He said goodbye"]


def test_two_readers_that_both_find_an_orchestrator_ended_do_not_trip_over_each_other(monkeypatch):
    class Ended:
        def poll(self):
            # The other reader lets go of it between this reader's look and its own letting go.
            runctl._children.pop(21, None)
            return 0

    monkeypatch.setattr(runctl, "_children", {21: Ended()})
    runctl._collect_ended_children()
    monkeypatch.setattr(runctl, "_children", {21: Ended()})
    assert runctl._pid_alive(21) is False and runctl._children == {}


def test_a_run_configuration_that_is_not_an_object_is_refused_as_a_configuration(tmp_path):
    run = tmp_path / "run"
    (run / "record").mkdir(parents=True)
    (run / "record" / "run_config.json").write_bytes(b"[]")
    with pytest.raises(RunConfigError):
        Engine.for_resume(run)


# ------------------------------------------------------------------- run control


def test_a_process_id_given_to_another_program_is_not_the_orchestrator(tmp_path, monkeypatch):
    run = tmp_path / "run"
    mine = runctl.process_started(os.getpid())
    assert mine is not None
    runctl.write_progress(run, {"state": "running", "pid": os.getpid(), "pid_started": mine})
    assert runctl.read_progress(run)["state"] == "running"
    # The same number, a process created at another time: the orchestrator is gone.
    runctl.write_progress(run, {"state": "running", "pid": os.getpid(), "pid_started": mine - 3600.0})
    assert runctl.read_progress(run)["state"] == "died"
    assert runctl.process_started(2 ** 22 + 31337) is None
    # A progress file of before this was noted has only the number. A Python process with that
    # number may be the orchestrator; anything else is not. Stand-ins, so that the answer does
    # not depend on what this test run itself was started through.
    import psutil

    runctl.write_progress(run, {"state": "running", "pid": os.getpid()})

    def process_like(executable, name):
        class Process:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def status(self) -> str:
                return psutil.STATUS_RUNNING

            def exe(self) -> str:
                if executable is None:
                    raise psutil.AccessDenied(self.pid)
                return executable

            def name(self) -> str:
                if name is None:
                    raise psutil.AccessDenied(self.pid)
                return name

        return Process

    expected = [
        (("/usr/bin/python3.11", "python3.11"), "running"),
        # Started through a launcher script: the process carries the script's name, the interpreter runs.
        (("/venv/bin/python3", "pytest"), "running"),
        (("C:/Windows/notepad.exe", "notepad.exe"), "died"),
        # Only the executable can say that it is not Python. When that cannot be read, the name
        # does not settle it (it may be a launcher script's): not called dead on a guess.
        ((None, "python.exe"), "running"),
        ((None, "pytest"), "running"),
        ((None, "notepad.exe"), "running"),
        ((None, None), "running"),
        (("", "notepad.exe"), "running"),
    ]
    for (executable, name), state in expected:
        monkeypatch.setattr(psutil, "Process", process_like(executable, name))
        assert runctl.read_progress(run)["state"] == state, (executable, name)


def test_whether_a_run_can_be_resumed_is_asked_of_its_lock_when_it_has_one(tmp_path):
    run = tmp_path / "run"
    # Of before the lock: the progress file is all there is to go by.
    runctl.write_progress(run, {"state": "running", "pid": os.getpid()})
    assert runctl.orchestrator_at_work(run) is True
    runctl.write_progress(run, {"state": "stopped", "pid": 0})
    assert runctl.orchestrator_at_work(run) is False
    # With the lock: "running" under a number another program has now does not keep the run from
    # being taken up, and "stopped" does not let it be taken up from under an orchestrator at work.
    runctl.write_progress(run, {"state": "running", "pid": os.getpid(), "owner_lock": True})
    assert runctl.orchestrator_at_work(run) is False
    held = runctl.hold_run(run)
    try:
        runctl.write_progress(run, {"state": "stopped", "pid": 0, "owner_lock": True})
        assert runctl.orchestrator_at_work(run) is True
    finally:
        held.release()
    # Asking does not keep the lock.
    assert runctl.orchestrator_at_work(run) is False
    again = runctl.hold_run(run)
    assert again is not None
    again.release()


async def test_an_orchestrator_says_in_its_progress_that_it_holds_the_lock_and_waits_out_someone_asking(tmp_path, monkeypatch):
    from tests.nekobox import engine as engine_module

    engine = _engine(tmp_path)
    monkeypatch.setattr(engine_module, "OWNERSHIP_RETRY_SECONDS", 0.0)
    # Somebody asking whether the run can be resumed has the lock for an instant.
    asking = [runctl.hold_run(engine.run_dir)]
    real_hold = runctl.hold_run

    def hold_run(run_dir):
        if asking:
            asking.pop().release()
            return None
        return real_hold(run_dir)

    monkeypatch.setattr(runctl, "hold_run", hold_run)
    engine._take_ownership()
    try:
        engine._write_progress("running")
        assert runctl.read_progress(engine.run_dir)["owner_lock"] is True
        assert runctl.orchestrator_at_work(engine.run_dir) is True
    finally:
        engine._release_ownership()
    monkeypatch.setattr(runctl, "hold_run", real_hold)
    assert runctl.orchestrator_at_work(engine.run_dir) is False


def test_a_progress_file_that_is_not_a_progress_document_is_unknown_not_a_crash(tmp_path):
    run = tmp_path / "run"
    (run / "record").mkdir(parents=True)
    for content in (b"[]", b'"finished"', b"7", b"{not json"):
        (run / "record" / runctl.PROGRESS_FILE).write_bytes(content)
        assert runctl.read_progress(run)["state"] == "unknown"
    (run / "record" / runctl.PROGRESS_FILE).write_bytes(b'{"state": "running", "pid": "many", "pid_started": {}}')
    assert runctl.read_progress(run)["state"] == "died"
    # A state that is not a word, a process id that no process can have.
    for content in (b'{"state": [], "pid": 123}', b'{"state": {"a": 1}}', b'{"pid": 5}'):
        (run / "record" / runctl.PROGRESS_FILE).write_bytes(content)
        assert runctl.read_progress(run)["state"] == "unknown" and runctl.orchestrator_at_work(run) is False
    (run / "record" / runctl.PROGRESS_FILE).write_bytes(b'{"state": "running", "pid": 1e999}')
    died = runctl.read_progress(run)
    # It died before its first day ended: said so, and not offered a resume that would be refused.
    assert died["state"] == "died" and "no snapshot it can be resumed from" in died["note"]
    # A day copied while the stack was still at work is a snapshot, and not one to resume from.
    snapshots.take(run, run / "root", day=1, sim_time="t", character_name="x", stack_running=True, quiet=False)
    assert "no snapshot it can be resumed from" in runctl.read_progress(run)["note"]
    snapshots.take(run, run / "root", day=2, sim_time="t", character_name="x", stack_running=True, checkpoint={"version": 1})
    assert "can be resumed from the end of day 2" in runctl.read_progress(run)["note"]
    # A checkpoint that cannot be read does not stop the question of how the run is.
    (snapshots.day_dir(run, 2) / "checkpoint.json").write_bytes(b"{half a checkpo")
    unreadable = runctl.read_progress(run)
    assert unreadable["state"] == "died" and "could not be read" in unreadable["note"]


def test_a_run_is_named_by_its_name_or_the_start_of_it_and_by_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(tmp_path))
    runs = tmp_path / "runs"
    for name in ("night1-20261204-010000", "night2-20261204-020000", "noon-20261204-120000"):
        (runs / name / "record").mkdir(parents=True)
    assert runctl.resolve_run_dir("noon").name == "noon-20261204-120000"
    # Dots inside a name are the name's own.
    (runs / "late..shift-20261204-230000" / "record").mkdir(parents=True)
    assert runctl.resolve_run_dir("late..shift-20261204-230000").name == "late..shift-20261204-230000"
    assert runctl.resolve_run_dir("late..").name == "late..shift-20261204-230000"
    assert runctl.resolve_run_dir("night1-20261204-010000").name == "night1-20261204-010000"
    with pytest.raises(runctl.RunControlError, match="matches 2 runs"):
        runctl.resolve_run_dir("night")
    # A pattern is not a name, and neither is the runs directory itself.
    for not_a_name in ("night?", "n*", "[n]oon", ".", "..", "", "../runs", ".." + chr(92) + "runs", "a/b"):
        with pytest.raises(runctl.RunControlError):
            runctl.resolve_run_dir(not_a_name)


def test_orchestrators_that_ended_are_let_go_of_whatever_their_runs_say(tmp_path, monkeypatch):
    class Ended:
        def poll(self):
            return 0

    class Running:
        def poll(self):
            return None

    monkeypatch.setattr(runctl, "_children", {11: Ended(), 12: Running(), 13: Ended()})
    run = tmp_path / "run"
    runctl.write_progress(run, {"state": "finished", "pid": 11})
    assert runctl.read_progress(run)["state"] == "finished"
    assert sorted(runctl._children) == [12]


# -------------------------------------------------------------- record and snapshots


def test_a_record_shorter_than_its_checkpoint_is_noticed_before_anything_is_put_back(tmp_path):
    record = tmp_path / "record"
    record.mkdir()
    (record / "conversation.jsonl").write_bytes(b'{"seq": 1}\n{"seq": 2}\n')
    (record / "events.jsonl").write_bytes(b'{"event": "a"}\n')
    (record / "plan.json").write_bytes(b"{}")
    offsets = snapshots.stream_offsets(record)
    snapshots.check_streams(record, offsets)  # as long as it was: fine
    with (record / "events.jsonl").open("ab") as handle:
        handle.write(b'{"event": "b"}\n')
    snapshots.check_streams(record, offsets)  # longer: fine, that is what gets cut back
    (record / "conversation.jsonl").write_bytes(b'{"seq": 1}\n')
    (record / "events.jsonl").unlink()
    with pytest.raises(snapshots.SnapshotError) as caught:
        snapshots.check_streams(record, offsets)
    assert "conversation.jsonl has 11 bytes, the checkpoint has 22" in str(caught.value)
    assert "events.jsonl is missing" in str(caught.value)
    # A file a resume does not go by is not asked about, and neither is one that was empty then.
    snapshots.check_streams(record, {"plan.json": 99, "late.jsonl": 0}, keep=frozenset({"plan.json"}))


def test_an_empty_data_root_is_a_state_that_can_be_put_back(tmp_path):
    run_dir = tmp_path / "run"
    root = run_dir / "root"
    root.mkdir(parents=True)
    meta = snapshots.take(run_dir, root, day=1, sim_time="t", character_name="奈奈", stack_running=False,
                          checkpoint={"version": 1})
    assert meta["resumable"] is True and (snapshots.day_dir(run_dir, 1) / "root").is_dir()
    (root / "written_later.json").write_bytes(b"{}")
    snapshots.restore_root(run_dir, root, 1)
    assert list(root.iterdir()) == []


def test_a_database_that_cannot_be_backed_up_is_copied_with_its_side_files(tmp_path):
    source = tmp_path / "root" / "time_indexed.db"
    source.parent.mkdir()
    source.write_bytes(b"not a database, or one this build cannot read")
    source.with_name("time_indexed.db-wal").write_bytes(b"committed, not merged yet")
    target = tmp_path / "copy" / "time_indexed.db"
    target.parent.mkdir()
    snapshots._copy_sqlite(source, target)
    assert target.read_bytes() == source.read_bytes()
    assert target.with_name("time_indexed.db-wal").read_bytes() == b"committed, not merged yet"


def test_a_database_below_a_directory_with_a_hash_in_its_name_is_read_over_mcp(tmp_path):
    path = tmp_path / "run #7" / "time_indexed.db"
    path.parent.mkdir()
    database = sqlite3.connect(path)
    database.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, text TEXT)")
    database.execute("INSERT INTO turns (text) VALUES ('hello')")
    database.commit()
    database.close()
    assert mcp_server._read_sqlite(path, None, 10)["tables"] == [{"table": "turns", "rows": 1}]
    assert mcp_server._read_sqlite(path, "turns", 10)["rows"] == [{"id": 1, "text": "hello"}]


def test_most_of_a_key_left_where_a_text_was_cut_is_taken_out_too(monkeypatch):
    secret = "correct horse battery staple 0451"
    monkeypatch.setattr(keys, "_handed_out", {secret})
    marks = mcp_server._CUT_MARKS
    # The stack cuts what it records without knowing this machine's keys.
    cut_by_the_stack = "p" * 40 + secret[:-1] + "...<1 more chars>"
    assert keys.scrub_cut_off(cut_by_the_stack, marks) == "p" * 40 + "<redacted>...<1 more chars>"
    cleaned = mcp_server.redact({"response": {"text": cut_by_the_stack}, "other": "q" + secret[:12] + "…<21 more chars>"})
    assert "correct" not in json.dumps(cleaned, ensure_ascii=False)
    # A few characters that happen to begin a key are left alone, and so is a text that was not cut there.
    assert keys.scrub_cut_off("the " + secret[:5] + "...<9 more chars>", marks) == "the corre...<9 more chars>"
    assert keys.scrub_cut_off("no mark after " + secret[:20], marks) == "no mark after " + secret[:20]
    monkeypatch.setattr(keys, "_handed_out", set())
    assert keys.scrub_cut_off(cut_by_the_stack, marks) == cut_by_the_stack


def test_the_stack_s_files_take_a_new_line_after_one_a_kill_left_unfinished(tmp_path):
    body = json.dumps({"model": "m", "messages": []}).encode()
    first = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=1)
    first.end(first.begin("POST", CHAT_URL, body), status=200)
    first._prompt_file.close()
    first._index_file.close()
    # Killed in the middle of the next call's lines.
    for name in (instrument.LLM_CALLS_FILE, instrument.LLM_CALLS_INDEX_FILE):
        with (tmp_path / name).open("ab") as handle:
            handle.write(b'{"seq": 2, "half of a li')
    second = instrument.CallTracker(own_ports={1}, record_dir=str(tmp_path), record_prompts=True, boot=2)
    number = second.begin("POST", CHAT_URL, body)
    second.end(number, status=200)
    second._prompt_file.close()
    second._index_file.close()
    index = list(records.iter_jsonl(tmp_path / instrument.LLM_CALLS_INDEX_FILE))
    # The call after the kill is on lines of its own, in both files, and found by its number.
    assert [(row["boot"], row["seq"]) for row in index] == [(1, 1), (2, number)]
    with (tmp_path / instrument.LLM_CALLS_FILE).open("rb") as handle:
        handle.seek(index[-1]["offset"])
        assert json.loads(handle.read(index[-1]["length"]))["seq"] == number
    # The highest number is found wherever in the file it stands.
    far = tmp_path / "far.jsonl"
    far.write_bytes(b'{"seq": 9000}\n' + b"".join(b'{"seq": %d, "pad": "%s"}\n' % (n, b"x" * 400) for n in range(1, 900)))
    assert far.stat().st_size > 256 * 1024 and instrument._last_recorded_seq(str(far)) == 9000


def test_the_clock_journal_takes_a_new_line_after_one_a_kill_left_unfinished(tmp_path):
    journal = tmp_path / "clock_journal.txt"
    journal.write_bytes(b"100.0 1000.0\n200.0 ")  # killed while writing the second boundary
    clock = SimClock()
    assert clock.attach_journal(journal) == 1
    clock._note_shift(300.0, 9000.0)
    clock.flush_journal()
    clock._note_shift(400.0, 9500.0)
    clock.flush_journal()
    assert journal.read_bytes() == b"100.0 1000.0\n200.0 \n300.0 9000.0\n400.0 9500.0\n"
    assert SimClock().attach_journal(journal) == 3


# --------------------------------------------------------------------------- pictures


def test_a_budget_that_is_not_a_number_of_dollars_is_refused(persona, tmp_path, key_file):  # noqa: F811
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    for budget in (float("nan"), float("inf"), -1.0):
        provider = FakeProvider()
        with pytest.raises(generate.GenerateError, match="number of dollars"):
            asyncio.run(generate.generate(
                library, only=["d01-hamster-photo"], budget_usd=budget, transport=httpx.MockTransport(provider),
                log=lambda _l: None,
            ))
        assert provider.image_requests == [] and provider.describe_requests == 0


class OddDescriptions(FakeProvider):
    """Answers the vision request with whatever ``observed`` it is given."""

    def __init__(self, observed) -> None:
        super().__init__()
        self.observed = observed

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/images/generations"):
            return super().__call__(request)
        self.describe_requests += 1
        content = self.observed if isinstance(self.observed, str) else json.dumps({"observed": self.observed}, ensure_ascii=False)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cache_write_tokens": 1000}},
        })


@pytest.mark.parametrize("observed", ['{"observed": "一块橙色"}', [], ["  "], [1, 2], "not json at all", '{"seen": []}'])
def test_a_description_of_the_wrong_shape_is_not_kept_as_what_the_picture_shows(persona, tmp_path, key_file, observed):  # noqa: F811
    directory = tmp_path / "lib"
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    only = ["d01-hamster-photo"]
    provider = OddDescriptions(observed)
    result = asyncio.run(generate.generate(library, only=only, transport=httpx.MockTransport(provider), log=lambda _l: None))
    # Not filed as described: the picture is kept and only the describing is done again.
    assert result["made"] == [] and "only needs describing" in result["stopped"]
    assert "d01-hamster-photo" not in _read_manifest(directory) and generate.plan(library, only=only).paid_for == only
    # The answer that could not be used was paid for all the same.
    image = 1132 * 30 / 1e6 + 90 * 5 / 1e6
    assert result["spent_usd"] == pytest.approx(image + (1000 * 2.5 + 100 * 10) / 1e6, abs=1e-4)


def test_a_library_sees_the_pictures_a_generation_pass_has_just_made(persona, tmp_path, key_file):  # noqa: F811
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    assert library.picture("d01-hamster-photo") is None  # looked up, and remembered as missing
    asyncio.run(generate.generate(
        library, only=["d01-hamster-photo"], transport=httpx.MockTransport(FakeProvider()), log=lambda _l: None,
    ))
    picture = library.picture("d01-hamster-photo")
    assert picture is not None and picture.depicts == ("一块橙色", "没有文字")


def test_the_sum_and_the_goal_of_a_farm_day_do_not_share_a_line():
    def params(count: int, goal: bool) -> dict:
        made = {"date_label": "第2年 夏 第9天", "earnings": [[f"作物{number}", 100 * number] for number in range(1, count + 1)]}
        if goal:
            made["goal"] = {"label": "修温室", "have": 23500, "need": 35000}
        return made

    sum_ink = (150, 60, 30)
    for count in (3, 4, 5, 6):
        image, depicts = templates.render("farm_day", params(count, goal=True))
        assert any("合计" in line for line in depicts) and any("目标" in line for line in depicts)
        # The sum's own colour is nowhere on the lines the goal is drawn on.
        on_goal_lines = [
            (x, y) for y in range(560, 604) for x in range(200, 1090, 2) if image.getpixel((x, y)) == sum_ink
        ]
        assert on_goal_lines == [], count
        # ... and it is somewhere above them: it was drawn.
        assert any(image.getpixel((x, y)) == sum_ink for y in range(300, 560) for x in range(220, 420, 2)), count
    # More lines than fit above the goal are refused instead of drawn over it; without a goal there is more room.
    with pytest.raises(templates.TemplateError, match="do not fit above the goal"):
        templates.render("farm_day", params(7, goal=True))
    templates.render("farm_day", params(7, goal=False))
    with pytest.raises(templates.TemplateError, match="do not fit"):
        templates.render("farm_day", params(8, goal=False))


def test_the_marks_of_a_cut_text_are_the_ones_the_recorders_leave():
    # The pattern the redaction goes by has to match what the stack and the server write where they cut.
    cut = instrument._truncate("x" * 30, 10)
    assert re.fullmatch(r"x{10}" + mcp_server._CUT_MARKS.pattern, cut)
    assert mcp_server._CUT_MARKS.search(mcp_server._shorten("y" * 30, 10))
    assert base64.b64encode(b"ok")  # the picture stand-ins of the other tests are importable here
    assert dt.datetime(2027, 3, 1) < START
    assert SimUserMessage is not None


def test_a_launch_is_told_by_its_token_whatever_process_id_the_launcher_holds(tmp_path, monkeypatch):
    # On Windows the python.exe of a virtual environment is a redirector that starts the interpreter
    # as a child of its own. The launcher holds the redirector's process id; the orchestrator writes
    # down its own. So the launcher hands the orchestrator a token, and the run directory carries it.
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(tmp_path / "data"))
    started = []

    class Redirector:
        pid = 1000

        def __init__(self, command, **options):
            started.append(options["env"])

        def poll(self):
            return None

    monkeypatch.setattr(runctl.subprocess, "Popen", Redirector)
    monkeypatch.setattr(runctl, "_children", {})
    launched = runctl.spawn(["run", "--config", "one_day"], log_name="run-one_day")
    token = launched["launch"]
    assert launched["pid"] == 1000 and len(token) == 32 and started[0][runctl.LAUNCH_TOKEN_ENV] == token
    assert runctl.spawn(["run"], log_name="again")["launch"] != token  # one for every launch
    assert not runctl.gone(1000) and runctl.gone(999)

    # The orchestrator, a process with another id, writes the token into the directory it takes.
    monkeypatch.setenv(runctl.LAUNCH_TOKEN_ENV, token)
    first = _engine(tmp_path / "engine")
    probe = Engine(first.config, run_dir=first.run_dir, log=lambda _line: None, resume=True)
    probe._take_ownership()
    try:
        assert runctl.launch_of(first.run_dir) == token
        assert json.loads((runctl.control_dir(first.run_dir) / runctl.LAUNCH_FILE).read_bytes())["pid"] == os.getpid() != 1000
    finally:
        probe._release_ownership()
    # Started by hand, with nobody looking for it: nothing is written.
    monkeypatch.delenv(runctl.LAUNCH_TOKEN_ENV)
    plain = tmp_path / "plain"
    runctl.note_launch(plain)
    assert runctl.launch_of(plain) == "" and not runctl.control_dir(plain).exists()


async def test_a_stack_that_will_not_die_at_the_end_does_not_cost_the_run_its_summary(tmp_path, monkeypatch):
    from tests.fake_clock import patch_module_clock
    from tests.nekobox.stack import process

    # Asked to stop, then killed, and still there after the wait: said as the one kind of error a
    # caller expects from the stack, with the handle kept so that it goes on counting as alive.
    class WillNotDie:
        pid = 4242
        returncode = None
        killed = 0

        def poll(self):
            return None

        def kill(self):
            self.killed += 1

        def wait(self, timeout=None):
            raise process.subprocess.TimeoutExpired("python", timeout)

    class NoChannel:
        async def post(self, *_arguments, **_options):
            raise httpx.ConnectError("the control channel is gone")

    ticks = iter(range(0, 10_000, 5))
    patch_module_clock(monkeypatch, process, monotonic=lambda: next(ticks))
    stack = object.__new__(process.StackProcess)
    stack.process, stack._log_handle, stack._client = WillNotDie(), None, NoChannel()
    with pytest.raises(process.StackError, match="still running 10 s after it was killed"):
        await stack.stop()
    assert stack.process is not None and stack.process.killed == 1

    # The end of a run takes that as said: once, and the summary is still written after it.
    engine = _engine(tmp_path)
    asked = []

    async def stop(**_options):
        asked.append("stop")
        raise process.StackError("the stack (pid 4242) was still running 10 s after it was killed")

    engine.stack.stop = stop
    assert await engine._wind_down() == (None, {})
    assert asked == ["stop"]
    # (This stand-in stack has no token figures to give, which is said first, as in every such test.)
    assert [event["step"] for event in _events(engine, "wind_down_failed")][-1] == "stopping the stack"
    assert [event["step"] for event in _events(engine, "wind_down_failed")].count("stopping the stack") == 1

    # And the run does not then say that it ended well, or that the application is closed: its
    # sessions were all done, the stack is still there.
    from tests.nekobox import engine as engine_module

    whole = _engine(tmp_path / "whole")
    guard = SimpleNamespace(roots=lambda: [], take_recorded=lambda: [])
    monkeypatch.setattr(engine_module.stack_process, "arm_write_guard", lambda: guard)
    monkeypatch.setattr(
        engine_module.stack_process, "reserve_ports", lambda plan, base: ({}, SimpleNamespace(release=lambda: None))
    )
    stack, page = whole.stack, whole.front
    monkeypatch.setattr(engine_module.stack_process, "StackProcess", lambda *args, **kwargs: stack)
    monkeypatch.setattr(engine_module, "HeadlessFrontend", lambda *args, **kwargs: page)
    whole.prepare = lambda: None
    whole.config.snapshots.enabled = False
    whole.config.days = 1
    whole.plan = [_session()]
    whole._summarize = lambda **fields: {"failure": fields["failure"]}

    async def went_well(session) -> bool:
        return True

    whole._run_session = went_well
    stack.stop = stop
    summary = await whole.run()
    assert summary["failure"].startswith("the stack could not be stopped: the stack (pid 4242) was still running")
    progress = runctl.read_progress(whole.run_dir)
    assert progress["state"] == "failed" and progress["application_running"] is True

    # A stop was asked for, and then the stack could not be stopped: both are said, and the run
    # ends as failed, not as "stopped". (A stop that is carried out ends as stopped; see above.)
    asked_to_stop = _engine(tmp_path / "asked_to_stop")
    stack, page = asked_to_stop.stack, asked_to_stop.front
    monkeypatch.setattr(engine_module.stack_process, "StackProcess", lambda *args, **kwargs: stack)
    monkeypatch.setattr(engine_module, "HeadlessFrontend", lambda *args, **kwargs: page)
    asked_to_stop.prepare = lambda: runctl.set_flag(asked_to_stop.run_dir, "stop", note="asked while it was preparing")
    asked_to_stop.config.snapshots.enabled = False
    asked_to_stop.config.days = 1
    asked_to_stop.plan = [_session()]
    asked_to_stop._summarize = lambda **fields: {"failure": fields["failure"]}
    asked_to_stop._run_session = went_well
    stack.stop = stop
    summary = await asked_to_stop.run()
    assert summary["failure"].startswith("stopped on request") and "; the stack could not be stopped: " in summary["failure"]
    # (Asked before the application was started here, so nothing says it is running: what is looked
    # at is the state the run ends in.)
    assert runctl.read_progress(asked_to_stop.run_dir)["state"] == "failed"

    # The command line goes by the same: a stop that was carried out is exit code 4, one after
    # which the stack is still there is a failure.
    from tests.nekobox import __main__ as cli

    def ending(**fields):
        base = {"failure": "", "stopped_on_request": False, "stack_left_running": False, "real_data": {"clean": True}}
        result = {**base, **fields}

        async def run():
            return result

        return lambda: SimpleNamespace(run=run, run_dir=tmp_path)

    monkeypatch.setattr(cli, "_print_summary", lambda summary: None)
    assert cli._run_engine(ending()) == 0
    assert cli._run_engine(ending(failure="stopped on request", stopped_on_request=True)) == 4
    assert cli._run_engine(ending(
        failure="stopped on request; the stack could not be stopped: still running", stopped_on_request=True, stack_left_running=True,
    )) == 1


def test_the_index_of_memory_cuts_with_a_mark_and_takes_out_what_looks_like_a_key(monkeypatch):
    monkeypatch.setattr(keys, "_handed_out", set())
    shaped = "sk-" + "a1B2" * 8
    # A key nobody here was told of, standing where the shown part ends: cut first, a few characters
    # of it would stay and no longer look like a key to whoever reads the index out.
    long_text = "x" * (snapshots.SHOWN_TEXT_CHARS - 20) + " " + shaped + " " + "y" * 100
    assert shaped[:12] in long_text[: snapshots.SHOWN_TEXT_CHARS] and shaped not in long_text[: snapshots.SHOWN_TEXT_CHARS]
    entry = snapshots._indexed({"id": "fact_1", "text": long_text})
    assert shaped[:8] not in entry["text"] and "<redacted>" in entry["text"]
    assert mcp_server._CUT_MARKS.search(entry["text"]) and entry["text"].endswith(" more chars>")
    # Short enough to be shown whole: nothing is added.
    assert snapshots._indexed({"id": "fact_2", "text": "她养了一只仓鼠"})["text"] == "她养了一只仓鼠"
    # An index of an earlier version shows the same part without the mark: that alone is no rewording.
    earlier = {"text": entry["text"][: snapshots.SHOWN_TEXT_CHARS], "digest": "d"}
    assert snapshots._reworded(earlier, entry) is False
    assert snapshots._reworded({"text": "y" + earlier["text"][1:], "digest": "d"}, entry) is True


def test_what_must_not_be_shown_cannot_be_searched_for_either(tmp_path):
    run = tmp_path / "run"
    record = run / "record"
    record.mkdir(parents=True)
    secret = "correct horse battery staple 0451"
    (record / "run_config.json").write_bytes(json.dumps({"neko": {"character_name": "奈奈"}}).encode("utf-8"))
    said = {"seq": 1, "sim_time": "2027-03-01T20:00:00", "sim_day": 1, "session_id": "d01", "role": "user", "kind": "message",
            "text": f"我的密码是 {secret}，别告诉别人"}
    (record / "conversation.jsonl").write_bytes((json.dumps(said, ensure_ascii=False) + "\n").encode("utf-8"))
    memory = run / "root" / "memory" / "奈奈"
    memory.mkdir(parents=True)
    (memory / "notes.txt").write_bytes(f"note: {secret}".encode("utf-8"))

    def clean(text):
        return text.replace(secret, "<redacted>")

    # Found piece by piece, a secret that is never shown would still be given away: by whether there is a hit.
    for piece in ("correct", "horse battery", "0451"):
        assert records.search(run, piece, clean=clean)["total"] == 0
    found = records.search(run, "密码", clean=clean)
    assert found["total"] == 1 and "<redacted>" in found["hits"][0]["text"] and secret not in json.dumps(found, ensure_ascii=False)
    # Without anything to take out, the same pieces are found: in what was said and in the file.
    assert {hit["where"] for hit in records.search(run, "correct")["hits"]} == {"conversation", "memory_file"}


def test_log_files_rotated_after_a_checkpoint_are_found(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    for name in ("N.E.K.O_Main_20270301.log", "N.E.K.O_Main_20270301.log.1", "N.E.K.O_Memory_20270301.log", "other.log.1", "N.E.K.O_Main_20270301.log.old"):
        (logs / name).write_bytes(b"line\n")
    known = {"N.E.K.O_Main_20270301.log": 5, "N.E.K.O_Memory_20270301.log": 5}
    assert snapshots.rotated_since(logs, known) == ["N.E.K.O_Main_20270301.log.1"]
    # One the checkpoint knows itself was rotated before it, and is cut back like any other file.
    assert snapshots.rotated_since(logs, {**known, "N.E.K.O_Main_20270301.log.1": 5}) == []
    assert snapshots.rotated_since(tmp_path / "no such directory", known) == []


def test_every_user_of_a_machine_has_port_locks_of_their_own(monkeypatch, tmp_path):
    from tests.nekobox import paths

    # One temporary directory for all users: a directory made by the first is not one the next can
    # write a lock file into, and every port would read as taken to that user.
    monkeypatch.delenv(paths.PORT_LOCKS_ENV, raising=False)
    monkeypatch.setattr(paths.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(paths.getpass, "getuser", lambda: "ann")
    hers = paths.port_locks_dir()
    monkeypatch.setattr(paths.getpass, "getuser", lambda: "DOMAIN\\bob smith")
    his = paths.port_locks_dir()
    assert hers == tmp_path / "nekobox_port_locks_ann" and his == tmp_path / "nekobox_port_locks_DOMAIN_bob_smith"

    def nobody():
        raise KeyError("no such user")

    monkeypatch.setattr(paths.getpass, "getuser", nobody)
    assert paths.port_locks_dir().name.startswith("nekobox_port_locks_") and paths.port_locks_dir().parent == tmp_path
    # Said outright, the place is the one said.
    monkeypatch.setenv(paths.PORT_LOCKS_ENV, str(tmp_path / "shared"))
    assert paths.port_locks_dir() == (tmp_path / "shared").resolve()
