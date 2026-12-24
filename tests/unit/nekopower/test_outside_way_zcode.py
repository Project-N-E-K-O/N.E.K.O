"""ZCode's sessions over its own ``app-server``, with a server faked as its published source has it (4.2.0, ``82a618d``)."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path

import pytest

from nekopower.outside import types as outside_types
from nekopower.acp.connection import METHOD_NOT_FOUND, AcpError
from nekopower.outside.follow import follow
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.zcode import ZcodeTalk, ZcodeWay, _Connection
from tests.fake_clock import patch_module_clock

PLACE = Place("zcode", "own", ("zcode",), {"PATH": "x"})
SESSION = Listed("sess_1", workdir="D:\\work\\app")
AT = 1766000000000


def row(session_id, updated_at=AT, **more):
    folder = {"workspacePath": "D:\\work\\app", "workspaceKey": "D:\\work\\app"}
    return {
        "sessionId": session_id, "workspace": folder, "sessionKind": "interactive", "title": "Fix the build",
        "titleSource": "generated", "mode": "build", "status": "idle", "createdAt": AT - 5000, "updatedAt": updated_at, **more,
    }


def user(message_id, text, at=AT):
    return {"info": {"messageId": message_id, "role": "user", "time": {"created": at}}, "parts": [
        {"type": "text", "partId": f"{message_id}-r", "text": "<system-reminder>", "synthetic": True},
        {"type": "text", "partId": f"{message_id}-t", "text": text},
    ]}


def answer(message_id, *parts, at=AT + 1000, completed=AT + 2000, **info):
    told = {"created": at, **({"completed": completed} if completed else {})}
    return {"info": {"messageId": message_id, "role": "assistant", "time": told, **info}, "parts": [
        {"partId": f"{message_id}-{index}", **part} for index, part in enumerate(parts)
    ]}


def tool(name, status, given, **state):
    return {"type": "tool", "tool": name, "callId": f"call-{name}", "state": {"status": status, "input": given, **state}}


class Server:
    """Answers each method with what is put for it: a value, or a function of the parameters."""

    def __init__(self, **answers):
        self.answers = {name.replace("__", "/"): value for name, value in answers.items()}
        self.greeting = {"worktreeCwd": True}
        self.asked = []

    async def ask(self, method, params, *, timeout=0.0, missing="too_old"):
        self.asked.append((method, params))
        value = self.answers.get(method, {})
        value = value(params) if callable(value) else value
        if isinstance(value, Exception):
            raise value
        return value


class Talks:
    def __init__(self, server):
        self.server = server

    @contextlib.asynccontextmanager
    async def talk(self, place, name, begin):
        yield self.server


def way(**answers):
    server = Server(**answers)
    return ZcodeWay(Talks(server)), server


async def listed_by(zcode, since=None, limit=10):
    return await zcode.list(PLACE, since=since, limit=limit, folders=(), archived=True)


async def turns_of(*messages):
    zcode, _server = way(session__messages={"messages": list(messages)})
    return (await zcode.read(PLACE, SESSION)).turns


async def test_every_session_is_asked_for_at_once_and_is_whole_where_no_more_are_told():
    rows = [
        row("b", AT + 1000), row("a", titleSource="default", title="New session"), {"title": "no id"}, "broken",
        row("c", AT - 9_000_000, titleSource="first_input", title="fix  this"),
    ]
    zcode, server = way(session__list={"sessions": rows})

    told = await listed_by(zcode)

    assert server.asked == [("session/list", {"limit": 11})]
    assert [(item.foreign_id, item.title, item.workdir, item.first_words) for item in told.rows] == [
        ("b", "Fix the build", "D:\\work\\app", ""), ("a", "", "D:\\work\\app", ""), ("c", "fix  this", "D:\\work\\app", "fix this"),
    ]
    assert told.whole and (told.rows[0].created_at, told.rows[0].updated_at) == (AT / 1000 - 5, AT / 1000 + 1)
    # More than is wanted: not whole. One older than is wanted: all that are later are there.
    few = await listed_by(zcode, limit=2)
    assert not few.whole and len(few.rows) == 2
    recent = await listed_by(zcode, since=AT / 1000 - 60, limit=2)
    assert recent.whole and [item.foreign_id for item in recent.rows] == ["b", "a"]


async def test_a_turn_is_what_the_user_said_and_all_that_was_done_about_it():
    changed = {"kind": "file_diff", "filePath": "a.py", "additions": 1, "deletions": 1, "structuredPatch": [
        {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-a", "+b"]},
    ]}
    first, second = await turns_of(
        user("m1", "fix it"),
        answer(
            "m2", {"type": "reasoning", "text": "Look first."},
            tool("Edit", "completed", {"file_path": "a.py"}, output="Updated", title="Edit", startedAt=AT + 1500, metadata={"display": changed}),
            tool("Bash", "completed", {"command": "make"}, output="Exit code 2\nno rule", title="Build", metadata={"providerIsError": True}),
            tool("mcp__notes__find", "error", {"q": "x"}, error="no such note"),
            tool("TodoWrite", "completed", {"todos": [{"content": "build", "status": "in_progress"}]}, output="ok", title="", metadata={}),
            finish="tool-calls",
        ),
        {"info": {"messageId": "m3", "role": "assistant", "time": {"created": AT}}, "parts": [
            {"type": "timeline", "timelineType": "context_compaction", "partId": "x"}, {"type": "timeline", "timelineType": "model_change"},
        ]},
        answer("m4", {"type": "text", "text": "Done."}, finish="stop", completed=AT + 4000),
        user("m5", "and now?", AT + 5000),
        answer("m6", at=AT + 6000, completed=AT + 7000, error={"name": "AI_APICallError", "data": {"message": "quota used up"}}),
    )

    assert (first.key, first.said, first.end, first.at, first.ended_at) == ("m1", "fix it", "done", AT / 1000, AT / 1000 + 4)
    _said, thought, edit, bash, found, plan, summary, reply = first.items
    assert (thought.type, thought.text, summary.type, reply.type, reply.text) == ("thinking", "Look first.", "compacted", "reply", "Done.")
    assert (edit.tool, edit.tool_kind, edit.state, edit.result, edit.title, edit.at) == ("Edit", "edit", "ok", "Updated", "", AT / 1000 + 1.5)
    assert edit.files == ({
        "path": "a.py", "status": "modified", "added": 1, "deleted": 1, "patch": "--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,1 @@\n-a\n+b\n",
    },)
    assert (bash.tool_kind, bash.state, bash.exit_code, bash.title, bash.args) == ("shell", "failed", 2, "Build", {"command": "make"})
    assert (found.tool_kind, found.state, found.result) == ("plugin", "failed", "no such note")
    assert plan.steps == ({"text": "build", "status": "in_progress"},)
    assert (second.key, second.end, second.error) == ("m5", "failed", "quota used up")


async def test_a_turn_under_way_grows_with_the_same_keys_and_one_that_fell_silent_was_cut_off():
    now = int(time.time() * 1000)
    asked = user("m1", "go", now - 3000)
    calling = answer("m2", {"type": "text", "text": "Trying."}, tool("Bash", "running", {"command": "make"}), at=now - 2000, completed=None)
    done = answer("m2", {"type": "text", "text": "Trying."}, tool("Bash", "completed", {"command": "make"}, output="ok"), at=now - 2000, completed=now)

    before, after = await turns_of(asked, calling), await turns_of(asked, done)
    assert before[0].end is None and before[0].items[-1].state == "running"
    # What it calls something for is still to come.
    assert after[0].end is None and [item.key for item in after[0].items] == [item.key for item in before[0].items]
    over = await turns_of(asked, done, answer("m3", {"type": "text", "text": "Built."}, at=now, completed=now))
    written = follow({}, reading_of(before))
    more = follow(follow(written.mark, reading_of(after)).mark, reading_of(over))
    assert not more.broken and [kind for kind, _row in more.rows] == ["reply_start", "text", "ended"]

    (silent,) = await turns_of(user("m1", "go"), answer("m2", tool("Bash", "running", {"command": "make"}), completed=None))
    assert silent.end == "stopped" and silent.items[-1].state == "stopped"
    (stopped,) = await turns_of(asked, answer("m2", error={"name": "AbortError", "data": {"message": "aborted", "turnResult": "cancelled"}}))
    assert (stopped.end, stopped.error) == ("stopped", "")


def reading_of(turns):
    from nekopower.outside.types import Reading

    return Reading(turns=tuple(turns))


async def test_a_long_session_is_read_page_by_page_and_anew_where_it_changed_meanwhile():
    messages, moved = [user(f"m{number}", f"say {number}") for number in range(450)], []

    def page(params):
        assert (params["direction"], params["limit"]) == ("forward", 200)
        after = params.get("afterMessageId")
        if after and not moved:
            moved.append(after)
            return OutsideRefused("failed", "Message cursor is no longer available")
        begin = next((index + 1 for index, message in enumerate(messages) if message["info"]["messageId"] == after), 0)
        return {"messages": messages[begin:begin + 200]}

    zcode, server = way(session__messages=page)
    turns = (await zcode.read(PLACE, SESSION)).turns
    assert [turn.said for turn in turns] == [f"say {number}" for number in range(450)] and moved == ["m199"]
    # It is not taken up for being read.
    assert {method for method, _params in server.asked} == {"session/messages"}


async def test_the_stamp_moves_with_the_session_and_one_that_is_not_told_is_gone():
    zcode, server = way(session__list=lambda params: {"sessions": [row("sess_1")] if params == {"sessionIds": ["sess_1"]} else []})
    assert (await zcode.stamp(PLACE, SESSION)).startswith(f"{AT}:")
    with pytest.raises(OutsideRefused) as gone:
        await zcode.stamp(PLACE, Listed("sess_2"))
    assert gone.value.code == "gone"


async def test_a_command_takes_the_session_up_and_lets_go_of_it_again():
    zcode, server = way(session__resume={"session": row("sess_1")}, v4__command={"status": "accepted"})
    await zcode.rename(PLACE, SESSION, "Another name")
    (up, resumed), (sent, command), (let_go, released) = server.asked
    assert (up, resumed, sent) == ("session/resume", {"sessionId": "sess_1"}, "v4/command")
    assert (command["type"], command["payload"], command["sessionId"]) == ("renameSession", {"title": "Another name"}, "sess_1")
    assert (let_go, released) == ("session/releaseUnderDirectory", {"directory": "D:\\work\\app"})

    server.answers["v4/command"] = {"status": "rejected", "reasonCode": "guard.busy"}
    server.greeting = {}
    with pytest.raises(OutsideRefused, match="guard.busy"):
        await zcode.delete(PLACE, SESSION)
    assert server.asked[-1] == ("session/close", {"sessionId": "sess_1"})
    # One that is not there any more is as good as deleted; not so for a name.
    server.answers["session/resume"] = OutsideRefused("gone", "Session not found")
    await zcode.delete(PLACE, SESSION)
    with pytest.raises(OutsideRefused):
        await zcode.rename(PLACE, SESSION, "x")


@pytest.mark.parametrize(("code", "expected"), [
    (-32004, "gone"), (-32010, "in_use"), (-32031, "not_signed_in"), (-32602, "too_old"), (METHOD_NOT_FOUND, "too_old"), (-32603, "failed"),
])
async def test_what_it_refuses_with_is_told_as_why_in_its_own_words(code, expected):
    talk = ZcodeTalk()

    async def refuse(method, params, *, timeout=None):
        raise AcpError(code, "its own words")

    talk._connection.request = refuse
    with pytest.raises(OutsideRefused) as refused:
        await talk.ask("session/list", {})
    assert (refused.value.code, refused.value.detail) == (expected, "its own words")


def test_its_messages_do_not_say_what_they_are_and_every_account_has_the_same_sessions():
    connection = _Connection(on_notification=lambda *_: None, on_request=None)
    connection._process = object()
    connection.notify("session/stop", {"sessionId": "a"})
    assert connection._outbox.get_nowait() == b'{"method": "session/stop", "params": {"sessionId": "a"}}\n'

    zcode, _server = way()
    assert (zcode.abilities.archives, zcode.abilities.deletes, zcode.abilities.shares) == (False, "hidden", "already")

async def test_that_nothing_came_for_long_moves_the_stamp(monkeypatch):
    zcode, _server = way(session__list=lambda _params: {"sessions": [row("sess_1")]})
    stamps = []
    for later in (60, 1799, 1801, 3601, 90000):
        patch_module_clock(monkeypatch, outside_types, time=lambda later=later: AT / 1000 + later)
        stamps.append(await zcode.stamp(PLACE, SESSION))
    assert [stamps.index(stamp) for stamp in stamps] == [0, 0, 2, 3, 3]


@pytest.mark.parametrize("answer", [{}, {"sessions": None}, {"sessions": {}}, None])
async def test_an_answer_without_a_list_is_not_one_with_nothing_in_it(answer):
    zcode, _server = way(session__list=answer)
    for asks in (lambda: listed_by(zcode), lambda: zcode.stamp(PLACE, SESSION)):
        with pytest.raises(OutsideRefused) as refused:
            await asks()
        # Not that it is gone, either.
        assert refused.value.code == "failed"
    zcode, _server = way(session__list={"sessions": []})
    assert (await listed_by(zcode)).whole
