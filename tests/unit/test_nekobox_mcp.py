"""The nekobox MCP server: every tool, called through the SDK's in-process client.

No network, no stack, no child process: the runs are directories written
below ``tmp_path``, and starting a run is checked up to the command it would
launch. The connection is opened inside each test; this project's pytest
configuration turns the anyio plugin off, and a client kept in a fixture
would be closed from another task.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import asynccontextmanager

import pytest

from tests.fake_clock import patch_module_clock
from tests.nekobox import keys, mcp_server, records, runctl, snapshots
from tests.nekobox.stack.instrument import LLM_CALLS_FILE, LLM_CALLS_INDEX_FILE

mcp = pytest.importorskip("mcp", reason="the mcp package is in the dev dependency group")

CHARACTER = "奈奈"
SECRET = "sk-nekobox-unit-test-secret-000000000000"
#: A key that does not look like one. Only the key file says that it is a secret,
#: so only the server reading that file keeps it out of the answers.
PLAIN_SECRET = "correct horse battery staple 0451"
RUN = "demo-20261204-090000"


def _jsonl(path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8"))


def _json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _llm_calls(record, calls) -> None:
    """Write model calls the way the child does: bodies in one file, offsets in the index."""
    record.mkdir(parents=True, exist_ok=True)
    offset = 0
    index = []
    with (record / LLM_CALLS_FILE).open("wb") as handle:
        for call in calls:
            body = json.dumps(call, ensure_ascii=False).encode("utf-8") + b"\n"
            handle.write(body)
            index.append({
                "seq": call["seq"], "boot": 1, "sim_time": call["sim_time"], "call_type": call["call_type"],
                "model": call["model"], "status": call["status"], "error": False, "duration_ms": 900,
                "request_chars": 100, "reply_chars": len((call.get("response") or {}).get("text") or ""),
                "offset": offset, "length": len(body),
            })
            offset += len(body)
    _jsonl(record / LLM_CALLS_INDEX_FILE, index)


@pytest.fixture()
def run_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    _json(data / "nekobox_keys.local.json", {
        "openai": {"base_url": "https://example.test/v1", "api_key": SECRET},
        "relay": {"base_url": "https://relay.example.test/v1", "api_key": PLAIN_SECRET},
    })
    # What other tests of this process have handed out is not this server's knowledge.
    monkeypatch.setattr(keys, "_handed_out", set())
    run = data / "runs" / RUN
    record = run / "record"
    _json(record / "run_config.json", {"name": "demo", "start": "2027-03-01T07:30:00", "days": 2, "neko": {"character_name": CHARACTER}})
    _jsonl(record / "conversation.jsonl", [
        {"seq": 1, "sim_time": "2027-03-01T20:00:10", "sim_day": 1, "session_id": "d01-evening", "role": "user", "kind": "message",
         "text": "汤圆昨晚越狱了", "image_id": "d01-hamster-photo", "image_depicts": ["一只金棕色的仓鼠"]},
        {"seq": 2, "sim_time": "2027-03-01T20:00:14", "sim_day": 1, "session_id": "d01-evening", "role": "assistant", "kind": "reply",
         "text": f"哼，又跑了。顺便一提这串别外传 {SECRET}"},
        {"seq": 3, "sim_time": "2027-03-01T20:05:00", "sim_day": 1, "session_id": "d01-evening", "role": "assistant", "kind": "proactive",
         "text": "还在玩游戏？", "with_screenshot": True},
        {"seq": 4, "sim_time": "2027-03-02T08:00:00", "sim_day": 2, "session_id": "d02-morning", "role": "user", "kind": "message", "text": "早"},
    ])
    _jsonl(record / "ledger.jsonl", [
        {"seq": 1, "fact_id": "d01-hamster-2", "text": "汤圆今年一岁", "kind": "fact", "source": "calendar", "sim_time": "2027-03-01T20:00:10", "sim_day": 1, "supersedes": ""},
        {"seq": 2, "fact_id": "image:d01-hamster-photo", "text": "找到汤圆时拍的照片", "kind": "image", "source": "image", "sim_time": "2027-03-01T20:00:10",
         "sim_day": 1, "image_id": "d01-hamster-photo", "image_depicts": ["一只金棕色的仓鼠"]},
        {"seq": 3, "fact_id": "d15-hamster-age-1", "text": "汤圆是一岁半", "kind": "correction", "source": "calendar", "sim_time": "2027-03-02T08:00:00",
         "sim_day": 2, "supersedes": "d01-hamster-2"},
    ])
    _jsonl(record / "events.jsonl", [
        {"sim_time": "2027-03-01T20:00:00", "event": "session_start", "session": {"session_id": "d01-evening", "day": 1, "kind": "evening", "planned_turns": 2}},
        {"sim_time": "2027-03-01T20:05:00", "event": "proactive_request", "screenshot": True},
        {"sim_time": "2027-03-01T20:20:00", "event": "page_closed", "session_id": "d01-evening", "ending": "close"},
        {"sim_time": "2027-03-01T21:00:00", "event": "reply_failed"},
        {"sim_time": "2027-03-02T08:00:00", "event": "session_start", "session": {"session_id": "d02-morning", "day": 2, "kind": "morning", "planned_turns": 1}},
    ])
    _jsonl(record / "neko_calls.jsonl", [
        {"seq": 1, "sim_time": "2027-03-01T20:00:11", "host": "www.lanlan.tech", "path": "/text/v1/chat/completions", "status": 200},
        {"seq": 2, "sim_time": "2027-03-01T20:00:15", "host": "www.lanlan.tech", "path": "/text/v1/chat/completions", "status": 429},
    ])
    _llm_calls(record, [
        {"seq": 1, "sim_time": "2027-03-01T20:00:11", "call_type": "conversation", "model": "free-model", "status": 200,
         "request": {"model": "free-model", "messages": [{"role": "system", "content": "你是奈奈。" + "很长的人设。" * 400}, {"role": "user", "content": "汤圆昨晚越狱了"}]},
         "response": {"text": "哼，又跑了。", "finish_reason": "stop"}},
        {"seq": 2, "sim_time": "2027-03-01T20:00:15", "call_type": "emotion", "model": "free-mini-model", "status": 429,
         "request": {"model": "free-mini-model", "messages": [{"role": "user", "content": f"Bearer {SECRET}"}]}, "response": None},
        {"seq": 5, "sim_time": "2027-03-02T08:00:03", "call_type": "conversation", "model": "free-model", "status": 200,
         "request": {"model": "free-model", "messages": [{"role": "user", "content": "早"}]}, "response": {"text": "早。"}},
    ])
    root = run / "root"
    memory = root / "memory" / CHARACTER
    _json(memory / "facts.json", [{"id": "fact_1", "text": "汤圆一岁"}])
    _json(memory / "reflections.json", [])
    _json(memory / "persona.json", {"master": {"facts": []}})
    database = sqlite3.connect(memory / "time_indexed.db")
    database.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, speaker TEXT, text TEXT)")
    database.executemany("INSERT INTO turns (speaker, text) VALUES (?, ?)", [("user", "汤圆昨晚越狱了"), ("ai", "哼，又跑了。")])
    database.commit()
    database.close()
    (root / "logs").mkdir(parents=True)
    (root / "logs" / "memory.log").write_bytes(
        "2027-03-01 20:10:00 - N.E.K.O.Memory - INFO - [ReflectionSynth] 奈奈: 合成 1 条新 reflection\n"
        "2027-03-02 01:00:00 - N.E.K.O.Memory - INFO - [IdleMaint] 奈奈: 历史记录过长\n"
        "2027-03-02 09:00:00 - N.E.K.O.Memory - INFO - [ReflectionSynth] 奈奈: 合成 2 条新 reflection\n".encode("utf-8")
    )
    snapshots.take(run, root, day=1, sim_time="2027-03-02T04:00:00", character_name=CHARACTER, stack_running=True,
                   checkpoint={"version": 1})
    _json(memory / "facts.json", [{"id": "fact_1", "text": "汤圆一岁半"}, {"id": "fact_2", "text": "她住在徐汇"}])
    _json(memory / "reflections.json", [{"id": "ref_1", "text": "她很在意汤圆"}])
    snapshots.take(run, root, day=2, sim_time="2027-03-03T04:00:00", character_name=CHARACTER, stack_running=True)
    _json(record / "summary.json", {
        "name": "demo", "failure": "", "days": 2, "real_seconds": 120.0, "counts": {"user:message": 2},
        "by_day": records.daily_table(run, start=dt.datetime(2027, 3, 1, 7, 30), days=2),
        "loops": [{"loop": "reflection_synthesis", "wake_ups": 40, "first_wake": "2027-03-01T07:33:00", "last_wake": "2027-03-02T23:00:00"}],
        "neko_tokens": {"by_call_type": {"conversation": {"calls": 2}}}, "neko_calls": {"by_status": {"200": 1, "429": 1}},
        "real_data": {"clean": True, "complete": True, "total_changes": 0, "guarded_roots": ["somewhere"]},
        "prompt_evidence": {"window_titles_not_from_library": []}, "simuser": {"note": SECRET},
    })
    runctl.write_progress(run, {"state": "finished", "name": "demo", "sim_day": 2, "days": 2, "sim_time": "2027-03-03T04:00:00",
                                "sessions_done": 2, "sessions_total": 2, "pid": 0})
    return run


@asynccontextmanager
async def _client():
    from mcp import Client

    async with Client(mcp_server.build_server(), raise_exceptions=True) as client:
        yield client


async def _call(name: str, arguments: dict | None = None):
    async with _client() as client:
        return await client.call_tool(name, arguments or {})


async def _ok(name: str, arguments: dict | None = None) -> dict:
    result = await _call(name, arguments)
    assert result.is_error is False, result.content[0].text
    # Whatever a tool answers, the keys of this machine are not in it.
    for secret in (SECRET, PLAIN_SECRET):
        assert secret not in result.content[0].text
        assert secret not in json.dumps(result.structured_content, ensure_ascii=False)
    return result.structured_content


async def _refused(name: str, arguments: dict, complaint: str) -> None:
    result = await _call(name, arguments)
    assert result.is_error is True and complaint in result.content[0].text, result.content[0].text
    assert SECRET not in result.content[0].text


async def test_the_server_offers_exactly_the_documented_tools(run_dir):
    async with _client() as client:
        tools = (await client.list_tools()).tools
    assert [tool.name for tool in tools] == list(mcp_server.TOOL_NAMES)
    by_name = {tool.name: tool for tool in tools}
    for name in ("list_runs", "read_conversation", "read_ledger", "read_snapshot_file", "list_model_calls", "search"):
        assert by_name[name].annotations.read_only_hint is True, name
    for name in ("start_run", "stop_run", "pause_run", "add_finding"):
        assert by_name[name].annotations.read_only_hint is False, name
    assert by_name["read_conversation"].input_schema["required"] == ["run"]
    assert all(tool.description for tool in tools)


async def test_runs_are_listed_and_their_status_and_summary_read(run_dir):
    listed = await _ok("list_runs")
    assert listed["count"] == 1 and listed["runs"][0]["run"] == RUN
    assert listed["runs"][0]["state"] == "finished" and listed["runs"][0]["days_snapshotted"] == [1, 2]
    # A run is named by its directory, or by an unambiguous start of that name.
    status = await _ok("run_status", {"run": "demo"})
    assert status["run"] == RUN and status["state"] == "finished" and status["live"] is None and status["flags"] == []
    summary = await _ok("run_summary", {"run": RUN})
    assert summary["finished"] is True and summary["real_data"] == {
        "clean": True, "complete": True, "total_changes": 0, "files_before": None, "files_after": None,
    }
    day_one = summary["by_day"][0]
    assert day_one["user_messages"] == 1 and day_one["images_sent"] == 1 and day_one["proactive_messages"] == 1
    assert day_one["turns_without_reply"] == 1 and day_one["rate_limited"] == 1 and day_one["free_tier_not_200"] == 1
    assert day_one["model_calls_by_type"] == {"conversation": 1, "emotion": 1} and day_one["proactive_with_screenshot"] == 1
    assert day_one["memory"]["counts"]["facts"] == 1 and summary["by_day"][1]["memory"]["changes"]["facts"]["added"] == 1
    await _refused("run_status", {"run": "nope"}, "no run named")
    await _refused("run_status", {"run": "../demo"}, "is not a run name")

    # A run that was stopped and is going again still has the summary of the stop on disk for a
    # moment. It is not this run's result: the run is reported as under way.
    runctl.write_progress(run_dir, {"state": "running", "pid": __import__("os").getpid(), "sim_day": 2, "days": 2})
    going = await _ok("run_summary", {"run": RUN})
    assert going["finished"] is False and len(going["by_day"]) == 2 and "counts" not in going
    assert (await _ok("list_runs"))["runs"][0]["has_summary"] is False
    loops_now = await _ok("loop_activity", {"run": RUN})
    assert all(row["wake_ups"] is None for row in loops_now["loops"])
    runctl.write_progress(run_dir, {"state": "finished", "pid": 0, "sim_day": 2, "days": 2})
    assert (await _ok("run_summary", {"run": RUN}))["finished"] is True
    assert (await _ok("list_runs"))["runs"][0]["has_summary"] is True

    # A run that is still going has no summary yet; its days are worked out on the spot.
    (run_dir / "record" / "summary.json").unlink()
    unfinished = await _ok("run_summary", {"run": RUN})
    assert unfinished["finished"] is False and len(unfinished["by_day"]) == 2


async def test_a_run_that_died_is_reported_as_dead_not_as_running(run_dir):
    runctl.write_progress(run_dir, {"state": "running", "pid": 2 ** 22 + 12345, "sim_day": 1, "days": 2})
    status = await _ok("run_status", {"run": RUN})
    assert status["state"] == "died" and "can be resumed" in status["note"]


async def test_pause_continue_and_stop_set_the_flags_the_run_looks_at(run_dir):
    paused = await _ok("pause_run", {"run": RUN})
    assert paused["flags"] == ["pause"] and runctl.flag_is_set(run_dir, "pause")
    resumed = await _ok("continue_run", {"run": RUN})
    assert resumed["flags"] == [] and not runctl.flag_is_set(run_dir, "pause")
    stopped = await _ok("stop_run", {"run": RUN})
    assert stopped["flags"] == ["stop"] and runctl.flag_is_set(run_dir, "stop")


async def test_starting_and_resuming_launch_the_command_line_as_a_process_of_its_own(run_dir, monkeypatch):
    launched = []

    def spawn(arguments, *, log_name):
        launched.append((arguments, log_name))
        return {"pid": 4242, "log": "somewhere.log", "command": ["python", "-m", "tests.nekobox", *arguments]}

    monkeypatch.setattr(mcp_server.runctl, "spawn", spawn)
    # The wait for the new run's directory, without the waiting: a clock of the module's own.
    ticks = iter(range(0, 1000, 5))
    patch_module_clock(monkeypatch, mcp_server, sleep=lambda _seconds: None, monotonic=lambda: next(ticks))
    started = await _ok("start_run", {"config": "one_day", "name": "fresh", "days": 1, "route": "mainland", "proactive_cap": 3})
    assert launched[0][0] == ["run", "--config", "one_day", "--name", "fresh", "--days", "1", "--route", "mainland", "--proactive-cap", "3"]
    assert started["pid"] == 4242 and started["run"] is None and "no run directory appeared" in started["note"]
    # The directory of a launch is the one that carries the launch's token. Other runs started in the
    # same moment, under the same name or one that begins the same, are other experiments. And the
    # process id says nothing: where python.exe is a redirector (a virtual environment on Windows) the
    # launcher holds the redirector's id, and the orchestrator writes down its own.
    def spawn_among_others(arguments, *, log_name):
        for name, token, pid in (
            ("fresh-20270301-000001", "the-token-of-another-launch", 4242),
            ("fresh-20270301-000002", "the-token-of-this-launch", 5151),
            ("fresh2-20270301-000001", "", 6161),
        ):
            (run_dir.parent / name / "record").mkdir(parents=True)
            runctl.write_progress(run_dir.parent / name, {"state": "starting", "pid": pid})
            # Written as the orchestrator of each writes it: by the token its launcher gave it, if any.
            with monkeypatch.context() as patch:
                patch.setenv(runctl.LAUNCH_TOKEN_ENV, token)
                runctl.note_launch(run_dir.parent / name)
        return {**spawn(arguments, log_name=log_name), "launch": "the-token-of-this-launch"}

    monkeypatch.setattr(mcp_server.runctl, "spawn", spawn_among_others)
    started = await _ok("start_run", {"config": "one_day", "name": "fresh"})
    assert started["pid"] == 4242 and started["run"] == "fresh-20270301-000002" and "launch" not in started
    assert runctl.launch_of(run_dir.parent / "fresh2-20270301-000001") == ""
    monkeypatch.setattr(mcp_server.runctl, "spawn", spawn)
    await _refused("start_run", {"config": "no_such_config"}, "no shipped configuration")
    await _refused("start_run", {"config": "../../etc/passwd"}, "must be the name of a shipped configuration")

    resumed = await _ok("resume_run", {"run": RUN})
    assert launched[-1][0] == ["resume", "--run", RUN] and resumed["run"] == RUN
    runctl.write_progress(run_dir, {"state": "running", "pid": __import__("os").getpid()})
    await _refused("resume_run", {"run": RUN}, "still going")
    # A run whose orchestrator held the directory's lock is judged by the lock. Its progress may say
    # "running" under a process id that some other program has by now: nobody holds the lock, so it
    # can be resumed ...
    runctl.write_progress(run_dir, {"state": "running", "pid": __import__("os").getpid(), "owner_lock": True})
    resumed = await _ok("resume_run", {"run": RUN})
    assert launched[-1][0] == ["resume", "--run", RUN] and resumed["run"] == RUN
    # ... and while an orchestrator does hold it, it cannot, whatever the progress file says.
    runctl.write_progress(run_dir, {"state": "stopped", "pid": 0, "owner_lock": True})
    held = runctl.hold_run(run_dir)
    try:
        await _refused("resume_run", {"run": RUN}, "still going")
    finally:
        held.release()
    assert len(launched) == 4  # two starts, two resumes: the refused ones launched nothing


async def test_the_conversation_is_read_by_day_and_by_session(run_dir):
    sessions = await _ok("list_sessions", {"run": RUN})
    assert [row["session_id"] for row in sessions["sessions"]] == ["d01-evening", "d02-morning"]
    assert sessions["sessions"][0]["ending"] == "close" and sessions["sessions"][0]["user_messages"] == 1
    assert (await _ok("list_sessions", {"run": RUN, "day": 2}))["count"] == 1
    day_one = await _ok("read_conversation", {"run": RUN, "day": 1})
    assert day_one["total"] == 3 and [row["kind"] for row in day_one["messages"]] == ["message", "reply", "proactive"]
    assert day_one["messages"][0]["image_id"] == "d01-hamster-photo"
    # The key that had found its way into a reply is gone from what leaves the server.
    assert "<redacted>" in day_one["messages"][1]["text"]
    page = await _ok("read_conversation", {"run": RUN, "offset": 3, "limit": 5})
    assert page["returned"] == 1 and page["messages"][0]["session_id"] == "d02-morning"
    assert (await _ok("read_conversation", {"run": RUN, "session_id": "d02-morning"}))["total"] == 1


async def test_the_ledger_is_read_as_entries_as_truth_and_as_pictures(run_dir):
    truth = await _ok("read_ledger", {"run": RUN})
    rows = {row["fact_id"]: row for row in truth["rows"]}
    assert set(rows) == {"d01-hamster-2", "d15-hamster-age-1"}  # the picture is not a fact
    assert rows["d01-hamster-2"]["superseded_by"] == "d15-hamster-age-1"
    assert (await _ok("read_ledger", {"run": RUN, "view": "entries", "day": 1}))["count"] == 2
    images = await _ok("read_ledger", {"run": RUN, "view": "images"})
    assert images["count"] == 1 and images["rows"][0]["image_depicts"] == ["一只金棕色的仓鼠"]
    await _refused("read_ledger", {"run": RUN, "view": "everything"}, "view must be")


async def test_memory_snapshots_are_listed_read_and_compared(run_dir):
    listed = await _ok("list_snapshots", {"run": RUN})
    assert [row["day"] for row in listed["snapshots"]] == [1, 2] and listed["snapshots"][0]["resumable"] is True
    files = await _ok("list_snapshot_files", {"run": RUN, "day": 1})
    assert {"facts.json", "persona.json", "reflections.json", "time_indexed.db"} == {row["path"] for row in files["files"]}
    facts = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "facts.json"})
    assert facts["kind"] == "text" and json.loads(facts["text"]) == [{"id": "fact_1", "text": "汤圆一岁"}] and facts["more"] is False
    window = await _ok("read_snapshot_file", {"run": RUN, "day": 2, "path": "facts.json", "offset": 5, "max_chars": 200})
    assert window["offset"] == 5 and window["total_chars"] > window["returned_chars"] or window["more"] is False
    database = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "time_indexed.db"})
    assert database["kind"] == "sqlite" and database["tables"] == [{"table": "turns", "rows": 2}]
    rows = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "time_indexed.db", "table": "turns", "limit": 1})
    assert rows["columns"] == ["id", "speaker", "text"] and rows["rows"] == [{"id": 1, "speaker": "user", "text": "汤圆昨晚越狱了"}]
    await _refused("read_snapshot_file", {"run": RUN, "day": 1, "path": "time_indexed.db", "table": "nope"}, "no table")
    # A path cannot leave the snapshot, whatever it is spelled like.
    await _refused("read_snapshot_file", {"run": RUN, "day": 1, "path": "../../../../../record/run_config.json"}, "outside the snapshot")
    await _refused("read_snapshot_file", {"run": RUN, "day": 1, "path": "no_such.json"}, "no file")
    await _refused("list_snapshot_files", {"run": RUN, "day": 9}, "no snapshot of day 9")

    diff = await _ok("diff_snapshots", {"run": RUN, "day_a": 1, "day_b": 2})
    assert diff["summary"]["facts"] == {"added": 1, "removed": 0, "changed": 1}
    assert diff["collections"]["facts"]["reworded_entries"] == [{"id": "fact_1", "before": "汤圆一岁", "after": "汤圆一岁半"}]
    only = await _ok("diff_snapshots", {"run": RUN, "day_a": 0, "day_b": 2, "collection": "reflections"})
    assert list(only["collections"]) == ["reflections"] and only["collections"]["reflections"]["added"] == 1
    await _refused("diff_snapshots", {"run": RUN, "day_a": 1, "day_b": 7}, "days with a snapshot")


async def test_model_calls_are_filtered_and_read_in_full(run_dir):
    everything = await _ok("list_model_calls", {"run": RUN})
    assert everything["total"] == 3 and everything["by_call_type"] == {"conversation": 2, "emotion": 1}
    assert "offset" not in everything["calls"][0] and everything["calls"][0]["sim_time"] == "2027-03-01T20:00:11"
    assert (await _ok("list_model_calls", {"run": RUN, "call_type": "conversation", "day": 2}))["total"] == 1
    assert (await _ok("list_model_calls", {"run": RUN, "only_failed": True}))["calls"][0]["seq"] == 2
    window = await _ok("list_model_calls", {"run": RUN, "since": "2027-03-01T20:00:12", "until": "2027-03-01T23:59:59"})
    assert [call["seq"] for call in window["calls"]] == [2]
    assert (await _ok("list_model_calls", {"run": RUN, "model": "free-mini-model"}))["total"] == 1

    call = await _ok("read_model_call", {"run": RUN, "seq": 1, "max_chars": 600})
    assert call["call_type"] == "conversation" and call["response"]["text"] == "哼，又跑了。"
    system = call["request"]["messages"][0]["content"]
    assert system.startswith("你是奈奈。") and "more chars>" in system and len(system) < 700
    assert call["request"]["messages"][1]["content"] == "汤圆昨晚越狱了"
    leaked = await _ok("read_model_call", {"run": RUN, "seq": 2})
    assert leaked["request"]["messages"][0]["content"] == "Bearer <redacted>"
    await _refused("read_model_call", {"run": RUN, "seq": 99}, "no model call numbered 99")


async def test_loop_activity_is_given_by_simulated_day(run_dir):
    activity = await _ok("loop_activity", {"run": RUN})
    rows = {row["loop"]: row for row in activity["loops"]}
    # 01:00 of the second calendar day is still the first simulated day.
    assert rows["idle_maintenance"]["work_lines_by_day"] == {"1": 1}
    assert rows["reflection_synthesis"]["days_with_work"] == [1, 2] and rows["reflection_synthesis"]["wake_ups"] == 40
    assert rows["rebuttal"]["days_with_work"] == [] and "work_times" not in rows["rebuttal"]
    one = await _ok("loop_activity", {"run": RUN, "loop": "reflection_synthesis"})
    assert one["loops"][0]["work_times"] == ["2027-03-01 20:10:00", "2027-03-02 09:00:00"]
    await _refused("loop_activity", {"run": RUN, "loop": "no_such_loop"}, "no loop named")


async def test_search_looks_in_what_was_said_and_in_what_memory_holds(run_dir):
    found = await _ok("search", {"run": RUN, "query": "汤圆"})
    where = [hit["where"] for hit in found["hits"]]
    assert where.count("conversation") == 1 and "memory" in where and "memory_file" in where
    memory_hit = next(hit for hit in found["hits"] if hit["where"] == "memory")
    assert memory_hit == {"where": "memory", "collection": "facts", "id": "fact_1", "text": "汤圆一岁半"}
    # With a day: that day's conversation, and memory as that day's snapshot has it.
    day_one = await _ok("search", {"run": RUN, "query": "汤圆", "scope": "memory", "day": 1})
    assert [hit["text"] for hit in day_one["hits"] if hit["where"] == "memory"] == ["汤圆一岁"]
    assert (await _ok("search", {"run": RUN, "query": "徐汇", "scope": "conversation"}))["total"] == 0
    await _refused("search", {"run": RUN, "query": "  "}, "empty")
    await _refused("search", {"run": RUN, "query": "x", "scope": "everywhere"}, "scope must be")


async def test_findings_are_written_into_the_run_and_read_back(run_dir):
    first = await _ok("add_finding", {
        "run": RUN, "title": "把一岁记成了两岁", "detail": f"facts.json 里 fact_1 写的是两岁。别把 {SECRET} 写进来",
        "severity": "major", "day": 2, "evidence": ["conversation seq 1", "fact_1"],
    })
    assert first["number"] == 1 and first["severity"] == "major" and "<redacted>" in first["detail"]
    second = await _ok("add_finding", {"run": RUN, "title": "主动搭话太密", "detail": "六分钟十一条"})
    assert second["number"] == 2 and second["severity"] == "note"
    listed = await _ok("list_findings", {"run": RUN})
    assert [row["title"] for row in listed["findings"]] == ["把一岁记成了两岁", "主动搭话太密"]
    assert SECRET not in (run_dir / "record" / records.FINDINGS_FILE).read_text(encoding="utf-8")
    await _refused("add_finding", {"run": RUN, "title": "x", "detail": "y", "severity": "catastrophic"}, "severity must be")
    await _refused("add_finding", {"run": RUN, "title": " ", "detail": "y"}, "needs a title")


async def test_a_secret_is_taken_out_before_a_text_is_paged_shortened_or_cut_to_a_snippet(run_dir):
    # A page boundary in the middle of the secret: taken out after the cut, each page would carry half of it.
    notes = snapshots.day_dir(run_dir, 1) / "root" / "memory" / CHARACTER / "notes.txt"
    notes.write_bytes(("x" * 190 + PLAIN_SECRET + "y" * 300).encode("utf-8"))
    first = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "notes.txt", "max_chars": 200})
    assert first["more"] is True and "<redacted>" in first["text"]
    second = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "notes.txt", "max_chars": 200, "offset": 200})
    pages = first["text"] + second["text"]
    assert not any(piece in pages for piece in ("correct", "horse", "battery", "staple", "0451"))
    # The offsets are positions in the text as it is shown: the pages join up to exactly that text.
    assert first["total_chars"] == 190 + len("<redacted>") + 300 and pages == ("x" * 190 + "<redacted>" + "y" * 300)[:400]

    # A long field of a model call that would be cut in the middle of it.
    _llm_calls(run_dir / "record", [
        {"seq": 7, "sim_time": "2027-03-01T20:00:11", "call_type": "conversation", "model": "free-model", "status": 200,
         "request": {"model": "free-model", "messages": [{"role": "user", "content": "p" * 495 + PLAIN_SECRET + "q" * 80}]},
         "response": {"text": "好。"}},
    ])
    call = await _ok("read_model_call", {"run": RUN, "seq": 7, "max_chars": 500})
    shown = json.dumps(call, ensure_ascii=False)
    # Shortened after it was taken out: at most the start of the placeholder is left, nothing of the secret.
    assert "<reda" in shown and not any(piece in shown for piece in ("pcorre", "correct ho", "horse", "staple"))

    # A snippet whose edge falls inside it.
    with (run_dir / "record" / "conversation.jsonl").open("ab") as handle:
        handle.write(json.dumps({
            "seq": 9, "sim_time": "2027-03-02T08:10:00", "sim_day": 2, "session_id": "d02-morning", "role": "user",
            "kind": "message", "text": "a" * 10 + PLAIN_SECRET + "b" * 190 + "暗号在这里",
        }, ensure_ascii=False).encode("utf-8") + b"\n")
    found = await _ok("search", {"run": RUN, "query": "暗号在这里", "scope": "conversation"})
    assert found["total"] == 1 and not any(piece in found["hits"][0]["text"] for piece in ("staple", "0451", "battery"))

    # And a note an outside reviewer leaves does not carry it into the run directory.
    await _ok("add_finding", {"run": RUN, "title": "口令出现在对话里", "detail": f"第 9 条里有 {PLAIN_SECRET}"})
    assert PLAIN_SECRET not in (run_dir / "record" / records.FINDINGS_FILE).read_text(encoding="utf-8")


async def test_a_key_the_stack_cut_off_while_recording_does_not_come_out_of_the_server(run_dir):
    # The whole way: the stack's own recorder cuts a long reply at its limit, without
    # knowing this machine's keys, and what it wrote is then read through the server.
    from tests.nekobox.stack import instrument

    record = run_dir / "record"
    for name in (LLM_CALLS_FILE, LLM_CALLS_INDEX_FILE):
        (record / name).unlink()
    limit = instrument._MAX_RECORDED_TEXT
    # All of the key but its last character stands before the cut, in the reply and in the prompt.
    padding = "r" * (limit - len(PLAIN_SECRET) + 1)
    body = json.dumps(
        {"model": "free-model", "messages": [{"role": "user", "content": padding + PLAIN_SECRET + "tail"}]},
        ensure_ascii=False,
    ).encode("utf-8")
    tracker = instrument.CallTracker(own_ports={1}, record_dir=str(record), record_prompts=True, boot=1)
    number = tracker.begin("POST", "https://www.example.invalid/text/v1/chat/completions", body)
    tracker.end(number, status=200, reply={"text": padding + PLAIN_SECRET + "tail", "finish_reason": "stop"})
    tracker._prompt_file.close()
    tracker._index_file.close()
    written = (record / LLM_CALLS_FILE).read_bytes().decode("utf-8")
    # That is what is on disk: most of the key, twice, each followed by the recorder's mark.
    assert written.count(PLAIN_SECRET[:-1] + "...<") == 2 and PLAIN_SECRET not in written
    for max_chars in (500, 200_000):
        call = await _ok("read_model_call", {"run": RUN, "seq": number, "max_chars": max_chars})
        shown = json.dumps(call, ensure_ascii=False)
        assert not any(piece in shown for piece in ("correct horse", "battery", "staple"))
    whole = json.dumps(await _ok("read_model_call", {"run": RUN, "seq": number, "max_chars": 200_000}), ensure_ascii=False)
    assert whole.count("<redacted>...<") == 2


def test_a_finding_is_readable_even_after_a_write_that_was_cut_off(tmp_path):
    run = tmp_path / "run"
    path = run / "record" / records.FINDINGS_FILE
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"number": 1, "title": "first"}\n{"number": 2, "tit')  # the second write never finished
    added = records.add_finding(run, {"title": "third", "detail": "d"})
    # It is on a line of its own, so it is read back; the torn line is skipped as before.
    assert [row["title"] for row in records.findings(run)] == ["first", "third"] and added["number"] == 2
    assert records.add_finding(run, {"title": "fourth", "detail": "d"})["number"] == 3
    assert path.read_bytes().count(b"\n") == 4


def test_only_the_free_tier_s_own_names_count_as_the_free_tier():
    assert records.is_free_tier_host("www.lanlan.tech") and records.is_free_tier_host("lanlan.app")
    assert records.is_free_tier_host("API.LanLan.Tech.")
    assert not records.is_free_tier_host("notlanlan.tech") and not records.is_free_tier_host("lanlan.tech.example.com")
    assert not records.is_free_tier_host("")


def test_redaction_reaches_every_depth_and_every_key_shaped_string():
    value = {"a": [f"x {SECRET} y", {"b": "sk-abcdefghijklmnopqrstuvwxyz012345"}], "c": ("pk-0123456789abcdefghij",), "n": 3}
    cleaned = mcp_server.redact(value)
    assert cleaned == {"a": ["x <redacted> y", {"b": "<redacted>"}], "c": ["<redacted>"], "n": 3}
    assert mcp_server.redact("risk-free and task-oriented") == "risk-free and task-oriented"
    # Chinese is written without spaces: a key that follows a character directly is a key all the same.
    assert mcp_server.redact("密钥是sk-abcdefghijklmnopqrstuvwxyz012345，别外传") == "密钥是<redacted>，别外传"
    assert mcp_server.redact("（pk-0123456789abcdefghij）") == "（<redacted>）"
    # A dash before it joins it to nothing.
    assert mcp_server.redact("密钥-sk-abcdefghijklmnopqrstuvwxyz012345") == "密钥-<redacted>"
    assert mcp_server.redact("key=sk-abcdefghijklmnopqrstuvwxyz012345&x=1") == "key=<redacted>&x=1"
    assert mcp_server.redact("my_sk-abcdefghijklmnopqrstuvwxyz012345") == "my_sk-abcdefghijklmnopqrstuvwxyz012345"
    # Part of a longer word of letters, digits or dashes, it is not one.
    assert mcp_server.redact("my-task-abcdefghijklmnopqrstuvwxyz") == "my-task-abcdefghijklmnopqrstuvwxyz"
    assert mcp_server.redact("disk-0123456789abcdefghij") == "disk-0123456789abcdefghij"


# ------------------------------------------------------- evaluation and judging


@pytest.fixture()
def words_only(monkeypatch):
    """The evaluation without the embedding model: these tests are about the server, not about vectors."""
    from tests.nekobox.evals import vectors

    monkeypatch.setattr(vectors, "load_embedder", lambda **_kwargs: (None, "not in this test"))


async def test_stored_vectors_are_left_out_of_a_memory_file_unless_asked_for(run_dir):
    memory = run_dir / "snapshots" / "day-02" / "root" / "memory" / CHARACTER
    vector = "QUJDRA==" * 80
    _json(memory / "facts.json", [{"id": "fact_1", "text": "汤圆一岁半", "embedding": vector}])
    shown = await _ok("read_snapshot_file", {"run": RUN, "day": 2, "path": "facts.json"})
    assert shown["vectors_left_out"] is True and "QUJDRA" not in shown["text"]
    assert json.loads(shown["text"]) == [{"id": "fact_1", "text": "汤圆一岁半", "embedding": "<vector left out: 640 chars>"}]
    whole = await _ok("read_snapshot_file", {"run": RUN, "day": 2, "path": "facts.json", "include_vectors": True})
    assert whole["vectors_left_out"] is False and json.loads(whole["text"])[0]["embedding"] == vector
    # A file without vectors comes out as it is on disk.
    plain = await _ok("read_snapshot_file", {"run": RUN, "day": 1, "path": "facts.json"})
    assert plain["vectors_left_out"] is False and plain["text"] == json.dumps([{"id": "fact_1", "text": "汤圆一岁"}], ensure_ascii=False)


async def test_an_outside_judge_takes_the_tasks_and_hands_in_verdicts_over_the_server(run_dir, words_only):
    await _refused("list_judge_tasks", {"run": RUN}, "evaluate it first")
    await _refused("read_report", {"run": RUN}, "no report yet")
    done = await _ok("evaluate_run", {"run": RUN})
    assert done["judge"] is None and done["judge_used"] is None and done["tasks"]["conversation_audit"] == 1
    listed = await _ok("list_judge_tasks", {"run": RUN, "judge": "claude"})
    assert listed["total"] == sum(done["tasks"].values()) and all(row["judged_by"] == [] for row in listed["tasks"])
    await _refused("list_judge_tasks", {"run": RUN, "kind": "essay"}, "kind must be one of")
    for row in listed["tasks"]:
        task = await _ok("read_judge_task", {"run": RUN, "task_id": row["task_id"]})
        assert task["instructions"] and task["how_to_submit"] and task["kind"] == row["kind"]
        if "candidates" in task["materials"]:
            label = "old" if task["kind"] == "correction_state" else "holds"
            arguments = {"labels": {candidate["key"]: label for candidate in task["materials"]["candidates"]}}
        elif task["kind"] == "conversation_audit":
            arguments = {"items": [{"seq": 2, "verdict": "misread_image", "note": f"仓鼠说成了别的 {SECRET}"}]}
        else:
            arguments = {"verdict": "correct"}
        assert task["judged_as"] and "judged_as" in task["how_to_submit"]
        handed = {"run": RUN, "task_id": row["task_id"], "judge": "claude", "rationale": "看过了", **arguments}
        # A verdict says which reading of the task it is on; without that, or on another reading, it is not taken.
        await _refused("submit_verdict", handed, "judged_as")
        await _refused("submit_verdict", {**handed, "judged_as": "an-earlier-reading"}, "changed while it was being judged")
        stored = await _ok("submit_verdict", {**handed, "judged_as": task["judged_as"]})
        assert stored["stored"]["judge"] == "mcp:claude" and stored["stored"]["evidence"]
    # A key a judge pasted into a note is taken out before the verdict is stored, not only on the way back.
    on_disk = (run_dir / "eval" / "verdicts.jsonl").read_bytes().decode("utf-8")
    assert SECRET not in on_disk and "<redacted>" in on_disk
    await _refused("read_judge_task", {"run": RUN, "task_id": "mem-nothing"}, "no task")
    first_task = await _ok("read_judge_task", {"run": RUN, "task_id": listed["tasks"][0]["task_id"]})
    held_to = {"run": RUN, "task_id": first_task["task_id"], "judged_as": first_task["judged_as"]}
    await _refused("submit_verdict", {**held_to, "judge": "claude", "verdict": "fine"}, "")
    await _refused("submit_verdict", {**held_to, "judge": "!!", "verdict": "correct"}, "a judge is named")
    progress = await _ok("judge_progress", {"run": RUN})
    assert progress["judges"] == {"mcp:claude": done["tasks"]} and progress["tasks_total"] == listed["total"]
    left = await _ok("list_judge_tasks", {"run": RUN, "judge": "claude"})
    assert left["total"] == 0, "what a judge has judged is no longer open for it"
    everything = await _ok("list_judge_tasks", {"run": RUN, "judge": "claude", "only_open": False, "kind": "conversation_audit"})
    assert [row["judged_by"] for row in everything["tasks"]] == [["mcp:claude"]]
    # The verdicts are in the report once it is built again, and a second judge can be compared with the first.
    report = await _ok("read_report", {"run": RUN, "rebuild": True})
    assert report["report"]["judge_used"] == "mcp:claude" and report["report"]["blackbox"]["audit"]["pictures_misread"] == 1
    # An agent asks for the report by the name it judged under, with or without the prefix its verdicts are filed by.
    for name in ("claude", "mcp:claude"):
        assert (await _ok("read_report", {"run": RUN, "rebuild": True, "judge": name}))["report"]["judge_used"] == "mcp:claude"
    await _refused("read_report", {"run": RUN, "rebuild": True, "judge": "nobody"}, "no verdicts by 'mcp:nobody'")
    page = await _ok("read_report", {"run": RUN, "form": "markdown", "max_chars": 400})
    assert page["text"].startswith("# nekobox 评测报告") and page["more"] is True
    await _refused("read_report", {"run": RUN, "form": "pdf"}, "form must be")
    audit = everything["tasks"][0]["task_id"]
    read_again = await _ok("read_judge_task", {"run": RUN, "task_id": audit})
    await _ok("submit_verdict", {"run": RUN, "task_id": audit, "judge": "second", "judged_as": read_again["judged_as"], "items": []})
    agreement = await _ok("judge_agreement", {"run": RUN, "judge_a": "mcp:claude", "judge_b": "mcp:second"})
    assert agreement["tasks_both_judged"] == 1 and agreement["by_kind"]["conversation_audit"]["units"] == 2
    assert agreement["by_kind"]["conversation_audit"]["coarse"]["agree"] == 0.5
    same = await _ok("compare_runs", {"run": RUN, "baseline": RUN})
    assert same["regressions"] == [] and same["total"]["delta"] in (0, 0.0, None)
    await _refused("compare_runs", {"run": RUN, "baseline": "no-such-run"}, "no-such-run")


async def test_the_simulated_users_own_judgements_are_read_as_she_wrote_them_and_as_verdicts(run_dir, words_only):
    record = run_dir / "record"
    _jsonl(record / "simuser_notes.jsonl", [
        {"sim_time": "2027-03-01T20:00:20", "sim_day": 1, "session_id": "d01-evening", "item": "R5", "item_as_written": "R5",
         "verdict": "fail", "verdict_as_written": "fail", "message_seq": 2, "fact_id": None, "why": f"仓鼠看成别的了 {SECRET}"},
        # An item this server does not know yet: carried as it came.
        {"sim_time": "2027-03-02T08:00:05", "sim_day": 2, "session_id": "d02-morning", "item": "", "item_as_written": "R9",
         "verdict": "", "verdict_as_written": "meh", "message_seq": None, "fact_id": None, "why": "以后才有的项目"},
    ])
    _jsonl(record / "simuser_moments.jsonl", [
        {"session_id": "d01-evening", "kind": "evening", "day": 1, "how": "walk_away", "want_to_come_back": 4},
        {"session_id": "d02-morning", "kind": "morning", "day": 2, "how": "a_way_added_later", "want_to_come_back": 2},
    ])
    before = await _ok("read_simuser_notes", {"run": RUN})
    assert before["count"] == 2 and before["in_scores"] is False and "evaluate_run first" in before["verdicts_note"]
    assert before["by_item"] == {"R5": {"fail": 1}, "R9": {"meh": 1}}
    assert [row["mean"] for row in before["come_back"]["by_day"]] == [4.0, 2.0]
    await _ok("evaluate_run", {"run": RUN})
    after = await _ok("read_simuser_notes", {"run": RUN, "day": 1})
    assert after["count"] == 1 and after["judge"] == "simuser:unknown"
    # Counted by item as the notes it gives: of that day only.
    assert after["by_item"] == {"R5": {"fail": 1}} and after["verdicts_from"].startswith("all her notes")
    # No judge has handed anything in yet: nothing to set her against.
    assert after["agreement"] == [] and after["agreement_scope"].startswith("the whole run")
    assert [(row["task_id"], [item["verdict"] for item in row["items"]]) for row in after["verdicts"]] == [
        ("conv-d01-evening", ["misread_image"]),
    ]
    second_day = await _ok("read_simuser_notes", {"run": RUN, "session_id": "d02-morning"})
    assert second_day["verdicts"] == [] and [row["why"] for row in second_day["unplaced"]] == ["no_counterpart"]
    # Her notes are no judge's verdicts: the judges the report could pick from are still none.
    assert (await _ok("judge_progress", {"run": RUN}))["judges"] == {}
    # Once a judge has spoken, she is set against it, with where they differ and why.
    task = await _ok("read_judge_task", {"run": RUN, "task_id": "conv-d01-evening"})
    await _ok("submit_verdict", {"run": RUN, "task_id": "conv-d01-evening", "judge": "claude", "judged_as": task["judged_as"], "items": []})
    against = await _ok("read_simuser_notes", {"run": RUN})
    row = against["agreement"][0]
    assert row["judge"] == "mcp:claude" and row["conversation_audit"]["wrong_strict"]["only_her"] == 1
    assert list(row["conversation_audit"]["only_her_why"]) == ["judge_not_listed"]


async def test_what_a_judge_reads_is_cleaned_before_it_is_cut(run_dir, words_only):
    await _ok("evaluate_run", {"run": RUN})
    path = run_dir / "eval" / "tasks.json"
    stored = json.loads(path.read_bytes().decode("utf-8"))
    audit = next(task for task in stored["tasks"] if task["kind"] == "conversation_audit")
    # Not through the door that cleans what it writes: a key the cut would leave four characters of.
    audit["materials"]["transcript"][0]["text"] = "字" * 496 + SECRET
    path.write_bytes(json.dumps(stored, ensure_ascii=False).encode("utf-8"))
    task = await _ok("read_judge_task", {"run": RUN, "task_id": audit["task_id"], "max_chars": 500})
    shown = task["materials"]["transcript"][0]["text"]
    assert shown.startswith("字" * 496 + "<red") and SECRET[:4] not in shown
    report_path = run_dir / "eval" / "report.json"
    report = json.loads(report_path.read_bytes().decode("utf-8"))
    report["config"]["name"] = "字" * 3996 + SECRET
    report_path.write_bytes(json.dumps(report, ensure_ascii=False).encode("utf-8"))
    read = await _ok("read_report", {"run": RUN})
    assert read["report"]["config"]["name"].startswith("字" * 3996 + "<red") and SECRET[:4] not in read["report"]["config"]["name"]


async def test_the_scenarios_are_listed_with_what_each_tests(run_dir):
    listed = await _ok("list_scenarios")
    names = [row["name"] for row in listed["scenarios"]]
    assert names[:3] == ["smoke", "weekly", "release"] and all(row["purpose"] for row in listed["scenarios"])


async def test_a_run_without_a_snapshot_cannot_be_evaluated(run_dir, words_only):
    import shutil

    shutil.rmtree(run_dir / "snapshots")
    await _refused("evaluate_run", {"run": RUN}, "no end-of-day snapshot")
