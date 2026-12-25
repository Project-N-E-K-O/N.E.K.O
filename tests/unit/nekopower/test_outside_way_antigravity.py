"""Antigravity's sessions, from a ``~/.gemini`` made up here as its documents and the projects that recorded it have it."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from pathlib import Path
import json
import os
import shutil
import sqlite3
import time

import pytest

from nekopower.outside.follow import follow
from nekopower.outside.types import Listed, OutsideRefused, Place, Reading
from nekopower.outside.ways import antigravity
from nekopower.outside.ways.antigravity import AntigravityWay, folder_of, turns_in

pytestmark = pytest.mark.unit

CLI, APP = "c0000000-0000-4000-8000-000000000001", "a0000000-0000-4000-8000-000000000001"
PUT_AWAY, DELETED = "c0000000-0000-4000-8000-000000000002", "c0000000-0000-4000-8000-000000000003"
ENDED = 1796990400.0  # 2026-12-11T12:00:00Z


def step(number, kind, content="", *, at=0, status="DONE", source="MODEL", **more):
    return {
        "step_index": number, "source": source, "type": kind, "status": status,
        "created_at": f"2026-12-11T12:00:{at:02d}Z", "content": content, **more,
    }


def said(number, text, at=0):
    return step(
        number, "USER_INPUT", f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe time\n</ADDITIONAL_METADATA>",
        at=at, source="USER_EXPLICIT",
    )


def answer(number, content="", *calls, at=0, **more):
    return step(number, "PLANNER_RESPONSE", content, at=at, tool_calls=[{"name": name, "args": args} for name, args in calls], **more)


def result(number, text, *, at=0, **more):
    head = f"Created At: 2026-12-11T13:00:{at:02d}+01:00\nCompleted At: 2026-12-11T13:00:{at + 1:02d}+01:00\n"
    return step(number, "GENERIC", head * 2 + text, at=at, **more)


FIRST = [
    said(0, "Fix the build"),
    answer(
        1, "Looking.", ("read_file", {"Path": "/w/gone.py"}), ("run_command", {"CommandLine": "make", "toolSummary": "Build it"}),
        ("edit_file", {"Path": "/w/a.py", "Target": "one", "Replacement": "two\nthree"}), at=1, thinking="First the file.\n\n",
    ),
    step(2, "SYSTEM_MESSAGE", (
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n"
        "[Message] timestamp=2026-12-11T12:00:02Z sender=x/task-1 priority=HIGH content=Task done\n</SYSTEM_MESSAGE>"
    ), at=2, source="SYSTEM"),
    result(3, "Encountered error in step execution: no such file", at=3, status="ERROR", error="no such file"),
    # The result of the second call is not on record: what comes is that of the third.
    result(5, "Edited", at=5),
    answer(6, "", ("run_command", {"CommandLine": "make"}), ("mcp_docs_find", {"q": "x"}), at=6),
    result(7, "The command failed with exit code: 2\nOutput:\nexited with code 0", at=7),
    result(8, "found", at=8),
    step(9, "CHECKPOINT", "What was done so far", at=10, source="SYSTEM"),
    answer(10, "It builds.", at=11),
]


def lines(*steps):
    return [json.dumps(each) + "\n" for each in steps]


def recorded(home, store, foreign_id, steps, *, name="transcript_full.jsonl", ago=3600.0):
    path = home / store / "brain" / foreign_id / ".system_generated" / "logs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines(*steps)), encoding="utf-8")
    os.utime(path, (time.time() - ago,) * 2)
    return path


def noted(home, store, foreign_id, text):
    path = home / store / "annotations" / f"{foreign_id}.pbtxt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class Talk:
    def __init__(self, rows=(), sent=()):
        self.rows, self.sent, self.opened = list(rows), list(sent), []

    async def sessions(self, *, cwd=None, limit=0, since=None):
        for row in self.rows:
            yield row

    async def loaded(self, foreign_id, cwd):
        self.opened.append((foreign_id, cwd))
        return self.sent


class Talks:
    def __init__(self, talk, clean=None):
        self.agent, self.clean, self.did = talk, clean, []

    @contextlib.asynccontextmanager
    async def acp(self, place, args, *, cwd="", name="acp"):
        self.did.append(("acp", tuple(args), name, dict(place.environment)))
        yield self.agent

    async def let_go(self, kind, account):
        self.did.append(("let_go", kind, account))

    async def run(self, place, args, *, timeout=0.0):
        self.did.append(("run", tuple(args)))
        return self.clean()


@pytest.fixture
def place(tmp_path):
    environment = {"PATH": "x", "ANTIGRAVITY_LS_ADDRESS": "http://127.0.0.1:1", "Antigravity_Csrf": "s"}
    return Place("antigravity", "own", ("agy",), environment, home=tmp_path / ".gemini")


@pytest.fixture
def home(place):
    """Two sessions of the command line, one of them archived, one it deleted; and what the index of the app has."""
    home = place.home
    for foreign_id in (CLI, PUT_AWAY, DELETED):
        recorded(home, "antigravity-cli", foreign_id, FIRST)
    (home / "antigravity-cli" / "conversations").mkdir()
    for name in (f"{CLI}.db", f"{PUT_AWAY}.db", f"{DELETED}.db-wal"):
        (home / "antigravity-cli" / "conversations" / name).write_bytes(b"x")
    noted(home, "antigravity-cli", PUT_AWAY, 'title:"x"  archived:true')
    noted(home, "antigravity-cli", CLI, 'title:"archived:true" last_user_view_time:{seconds:1}')
    recorded(home, "antigravity", APP, FIRST)
    noted(home, "antigravity", APP, r'last_user_view_time:{seconds:1} title: "Caf\303\251 \"two\""')
    index = home / "antigravity" / "conversation_summaries.db"
    # Left open, so that the rows are in the log beside it, as while the app runs.
    app = sqlite3.connect(index)
    app.execute("PRAGMA journal_mode=WAL")
    app.execute(
        "CREATE TABLE conversation_summaries (conversation_id text, title text, preview text, step_count integer, last_modified_time "
        "datetime, workspace_uris text, agent_name text, parent_conversation_id text, nesting_depth integer, app_data_dir text)"
    )
    plain = (APP, "Auto", "<USER_REQUEST>\nFix the build\n</USER_REQUEST>", 9, "2026-12-11 12:00:00.123456789+00:00",
             '["file:///d%3A/my%20work", "file:///d:/other"]', "", "", 0, "antigravity")
    others = {
        "child-by-depth": {8: 1}, "child-by-parent": {7: APP}, "child-by-name": {6: "research"}, "empty": {3: 0},
        "of-the-command-line": {9: "antigravity-cli"}, "without-a-record": {},
    }
    for foreign_id, changed in others.items():
        if foreign_id != "without-a-record":
            recorded(home, "antigravity", foreign_id, FIRST)
        app.execute(f"INSERT INTO conversation_summaries VALUES ({', '.join('?' * 10)})", tuple(
            foreign_id if number == 0 else changed.get(number, value) for number, value in enumerate(plain)
        ))
    app.execute(f"INSERT INTO conversation_summaries VALUES ({', '.join('?' * 10)})", plain)
    app.commit()
    yield home
    app.close()


ROWS = [
    {"sessionId": CLI, "cwd": "/D:/my%20work", "title": "Build", "updatedAt": "2026-12-11T12:01:00Z"},
    {"sessionId": PUT_AWAY, "cwd": "D:\\100%25", "title": "Old", "updatedAt": "2026-12-10T12:00:00Z"},
    {"sessionId": DELETED, "cwd": "/w", "title": "Deleted", "updatedAt": "2026-12-11T12:00:00Z"}, {"title": "no id"},
]


async def test_the_command_lines_sessions_come_over_acp_and_the_apps_from_a_copy_of_its_index(home, place, monkeypatch):
    way = AntigravityWay(Talks(Talk(ROWS)))
    beside = {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in (home / "antigravity").glob("conversation_summaries*")}

    told = await way.list(place, since=None, limit=10, folders=(), archived=True)

    assert told.whole and [(row.foreign_id, row.title, row.workdir, row.archived, row.only_read) for row in told.rows] == [
        (CLI, "Build", "D:\\my work", False, False), (APP, 'Café "two"', "d:\\my work", False, True),
        (PUT_AWAY, "Old", "D:\\100%25", True, False),
    ]
    assert told.rows[1].first_words == "Fix the build" and int(told.rows[1].updated_at) == int(ENDED)
    assert {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in beside} == beside and len(beside) == 3
    ((_acp, args, _name, environment),) = way.talks.did
    assert args == ("acp",) and environment == {"PATH": "x", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    assert [row.foreign_id for row in (await way.list(place, since=None, limit=10, folders=(), archived=False)).rows] == [CLI, APP]
    assert not (await way.list(place, since=None, limit=1, folders=(), archived=True)).whole
    # One it cannot have as it is leaves the others, and says that some are missing.
    copy = shutil.copyfile

    def written_to_meanwhile(source, target):
        copy(source, target)
        os.utime(source, ns=(time.time_ns(), time.time_ns() + len(copies) * 1_000))
        copies.append(source.name)

    copies = []
    monkeypatch.setattr(antigravity, "_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(shutil, "copyfile", written_to_meanwhile)
    partly = await way.list(place, since=None, limit=10, folders=(), archived=False)
    assert [row.foreign_id for row in partly.rows] == [CLI] and not partly.whole and len(copies) == 6
    assert partly.refused.code == "failed" and partly.refused.detail.startswith("antigravity: ")


def test_a_record_is_read_as_turns():
    (turn,) = turns_in(lines(*FIRST))

    assert turn.said == "Fix the build" and turn.end == "done" and turn.at == ENDED and turn.ended_at == ENDED + 11
    assert [(item.type, item.text) for item in turn.items if item.type != "tool"] == [
        ("user", "Fix the build"), ("thinking", "First the file."), ("reply", "Looking."), ("notice", "Task done"),
        ("compacted", "What was done so far"), ("reply", "It builds."),
    ]
    read, build, edit, again, plugin = [item for item in turn.items if item.type == "tool"]
    assert (read.tool, read.tool_kind, read.state, read.title) == ("read_file", "read", "failed", "/w/gone.py")
    assert read.result == "Encountered error in step execution: no such file" and read.at == ENDED + 3
    assert (build.tool_kind, build.state, build.title) == ("shell", "stopped", "Build it")
    assert edit.state == "ok" and [(file["path"], file["added"], file["deleted"]) for file in edit.files] == [("/w/a.py", 2, 1)]
    assert again.state == "failed" and again.exit_code == 2 and plugin.tool_kind == "plugin" and plugin.result == "found"


def test_the_last_turn_is_under_way_as_long_as_something_in_it_is():
    begun = [said(0, "Go"), answer(1, "", ("run_command", {"CommandLine": "make"}), ("read_file", {"Path": "a"}))]
    background = [*begun, result(2, "Running as a background task", status="RUNNING"), result(3, "a")]

    def ends(*steps, lately=None):
        turn = turns_in(lines(*steps), lately=lately)[-1]
        return turn.end, [item.state for item in turn.items if item.type == "tool"]

    assert ends(*begun) == (None, ["running", "running"]) and ends(*begun, lately=False) == ("stopped", ["stopped", "stopped"])
    assert ends(*begun, result(2, "", status="RUNNING")) == (None, ["running", "running"])
    # All have a result, and the model has not said anything about them.
    assert ends(*background) == ("done", ["ok", "ok"]) and ends(*background, lately=True) == (None, ["running", "ok"])
    assert ends(*background, answer(4, "Done."), lately=True) == ("done", ["ok", "ok"])
    assert ends(*begun, result(2, "Step was canceled", status="CANCELED"), result(3, "", status="CANCELED"))[0] == "stopped"
    (failed,) = turns_in(lines(said(0, "Go"), answer(1, "Well"), step(2, "ERROR_MESSAGE", error="Quota exceeded", source="SYSTEM")))
    assert (failed.end, failed.error, [item.type for item in failed.items]) == ("failed", "Quota exceeded", ["user", "reply"])


def test_what_was_read_before_keeps_its_keys_as_the_record_grows():
    more = [*FIRST, said(11, "And the tests?", 20), answer(12, "", ("run_command", {"CommandLine": "test"}), at=21)]
    whole = [*more, result(13, "Command exited with code 0.\n\nCommand output:\nok", at=22), answer(14, "They pass.", at=24)]
    mark, kinds = {}, []
    for steps in (FIRST[:2], FIRST[:4], FIRST, more, whole, whole):
        turns = turns_in(lines(*steps), lately=True)
        found = follow(mark, Reading(turns=tuple(turns)))
        assert not found.broken
        mark, kinds = found.mark, [*kinds, [kind for kind, _payload in found.rows]]

    assert kinds[1:] == [
        ["tool_end", "notice"],
        ["tool_end", "tool_start", "tool_end", "tool_start", "tool_end", "compacted", "reply_start", "text", "ended"],
        ["turn_start", "told", "tool_start"], ["tool_end", "reply_start", "text", "ended"], [],
    ]
    assert len({item.key for turn in turns for item in turn.items}) == sum(len(turn.items) for turn in turns)


def test_steps_written_anew_or_taken_back_and_lines_that_cannot_be_read():
    ran = [said(0, "Go"), answer(1, "", ("run_command", {}), ("read_file", {})), result(2, "", status="RUNNING"), result(3, "read")]
    (turn,) = turns_in(["", "[]\n", *lines(*ran, result(2, "built"), {"type": "NEW", "content": "odd"}), '{"step_index": 4, "ty'])
    assert [item.result or item.text for item in turn.items] == ["Go", "built", "read", "odd"]

    # The user went back to the second thing said, and said something else.
    before = turns_in(lines(*FIRST, said(11, "One"), answer(12, "1"), said(13, "Two")))
    after = turns_in(lines(*FIRST, said(11, "One"), answer(12, "1"), said(13, "Two"), said(11, "Three", 40), answer(12, "3")))
    assert [each.said for each in before] == ["Fix the build", "One", "Two"]
    assert [(each.said, each.items[-1].text) for each in after] == [("Fix the build", "It builds."), ("Three", "3")]
    assert before[0] == after[0] and before[1].key != after[1].key

    # In records of old a result goes by the name of its tool, and may be all there is of the call.
    (old,) = turns_in(lines(said(0, "Go"), step(1, "RUN_COMMAND", "done"), step(2, "PLANNER_RESPONSE", ["a", {"text": "b"}], tool_calls="?")))
    assert [(item.type, item.tool_kind, item.result or item.text) for item in old.items] == [
        ("user", "", "Go"), ("tool", "shell", "done"), ("reply", "", "a\nb"),
    ]


async def test_a_session_is_read_from_its_record_and_opened_only_where_it_has_none(home, place, tmp_path):
    way = AntigravityWay(Talks(Talk(ROWS, [
        {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "Hello"}},
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hi"}},
    ])))
    app = Listed(APP, only_read=True)

    stamp, reading = await way.stamp(place, app), await way.read(place, app)
    assert reading.turns == tuple(turns_in(lines(*FIRST))) and not way.talks.did
    recorded(home, "antigravity", APP, [*FIRST, said(11, "More")], ago=0.0)
    assert await way.stamp(place, app) != stamp and (await way.read(place, app)).turns[-1].end is None

    # The one with long texts cut short, where it has no other.
    recorded(home, "antigravity-cli", "short", FIRST[:1], name="transcript.jsonl")
    assert (await way.read(place, Listed("short"))).turns[0].said == "Fix the build"

    async def code_of(asking):
        with pytest.raises(OutsideRefused) as refused:
            await asking
        return refused.value.code

    assert await code_of(way.read(place, Listed("nowhere", only_read=True))) == "gone"
    assert await code_of(way.stamp(place, Listed("nowhere", only_read=True))) == "gone"
    assert await code_of(way.read(place, Listed("../antigravity", only_read=True))) == "failed"
    assert not way.talks.did
    assert await code_of(way.read(place, Listed("nowhere", workdir=str(tmp_path / "gone")))) == "folder_gone"
    assert await code_of(way.stamp(place, Listed("nowhere"))) == "gone"
    # Each time in a program begun for it: one that had it open does not see what came since.
    for _again in range(2):
        assert (await way.read(place, Listed("nowhere", workdir=str(tmp_path)))).turns[0].said == "Hello"
    names = [did[2] for did in way.talks.did]
    assert len(set(names)) == len(names) == 3 and way.talks.agent.opened[0] == ("nowhere", str(tmp_path))


async def test_a_session_of_the_command_line_is_deleted_with_its_own_command(home, place):
    body = home / "antigravity-cli" / "conversations" / f"{CLI}.db"
    way = AntigravityWay(Talks(Talk(), lambda: "Skipped 1 active conversation"))

    with pytest.raises(OutsideRefused) as open_elsewhere:
        await way.delete(place, Listed(CLI))
    assert open_elsewhere.value.code == "in_use" and "active" in open_elsewhere.value.detail
    # What was started here has it open no longer by then.
    assert way.talks.did == [("let_go", "antigravity", "own"), ("run", ("conversations", "clean", CLI, "--yes"))]

    def refuses():
        raise OutsideRefused("failed", "no such conversation")

    way.talks.clean = refuses
    with pytest.raises(OutsideRefused):
        await way.delete(place, Listed(CLI))
    way.talks.clean = lambda: body.unlink() or "Deleted 1"
    await way.delete(place, Listed(CLI))
    way.talks.clean = refuses
    await way.delete(place, Listed(CLI))
    # One of the server it had before is not known to that command, and is there all the same.
    (home / "antigravity-acp" / "conversations").mkdir(parents=True)
    (home / "antigravity-acp" / "conversations" / "former.db").write_bytes(b"x")
    with pytest.raises(OutsideRefused):
        await way.delete(place, Listed("former"))
    way.talks.did.clear()
    for listed, code in ((Listed(APP, only_read=True), "unsupported"), (Listed("--older-than"), "failed")):
        with pytest.raises(OutsideRefused) as refused:
            await way.delete(place, listed)
        assert refused.value.code == code and not way.talks.did


@pytest.mark.parametrize(("told", "folder"), [
    ("D:\\proj\\100%25", "D:\\proj\\100%25"), ("/D:/proj/a%20b", "D:\\proj\\a b"), ("file:///d%3A/proj", "d:\\proj"),
    ("file:///home/me/my%20work", "/home/me/my work"), ("/home/me/a%20b", "/home/me/a%20b"),
    ("file://server/share/x", "\\\\server\\share\\x"), ("vscode-remote://ssh-remote+host/w", ""), (None, ""),
])
def test_the_ways_a_folder_is_written(told, folder):
    assert folder_of(told) == folder


def test_whether_one_is_open_is_told_by_its_column_and_not_by_its_title():
    from nekopower.outside.ways.antigravity import is_active

    idle, busy = "0a1b2c3d-0000-4000-8000-000000000001", "0a1b2c3d-0000-4000-8000-000000000002"
    line = "{:<38}{:<10}{:<18}{:<9}{}".format
    heads = line("ID", "SIZE", "MODIFIED", "STATUS", "TITLE")
    rows = [
        line(idle, "21.6 MB", "2026-12-20 14:32", "idle", "Fix active users query"),
        line(busy, "1.2 MB", "2026-12-20 14:32", "active", "Something idle"),
    ]
    for table in ("\n".join([heads, *rows]), "\n".join(rows)):
        assert [is_active(table, each) for each in (idle, busy, "unknown")] == [False, True, False]


async def test_those_of_the_app_are_had_without_the_command_line(home, place):
    way, bare = AntigravityWay(Talks(Talk(ROWS))), replace(place, command=())
    told = await way.list(bare, since=None, limit=10, folders=(), archived=True)
    # What the command line left as it was removed is not told of, and is not gone for that.
    assert ([row.foreign_id for row in told.rows], told.whole, told.refused) == ([APP], False, None)
    assert (await way.read(bare, told.rows[0])).turns and await way.stamp(bare, told.rows[0])
    for name in ("antigravity-cli", "antigravity-acp"):
        shutil.rmtree(home / name, ignore_errors=True)
    assert (await way.list(bare, since=None, limit=10, folders=(), archived=True)).whole
    assert way.talks.did == []
    assert way.alone(home) and not way.alone(home / "antigravity")


async def test_why_there_is_no_command_line_is_said_of_what_needs_it(home, place, monkeypatch):
    way = AntigravityWay(Talks(Talk(ROWS)))
    with pytest.raises(OutsideRefused) as refused:
        await way.delete(replace(place, command=(), unfit=("too_old", "1.0")), Listed(CLI, title="", workdir=""))
    assert (refused.value.code, refused.value.detail) == ("too_old", "1.0")

    def denied(_path):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(Path, "exists", denied)
    assert antigravity._had_a_command_line(home)
