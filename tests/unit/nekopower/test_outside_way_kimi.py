# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The sessions of Kimi Code (``nekopower.outside.ways.kimi``), with its answers as its source has them; no program is started."""

from __future__ import annotations

import contextlib
import json
import os
import time
from typing import Any

import pytest

from nekopower.outside.follow import follow
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways import kimi
from nekopower.outside.ways.kimi import KimiWay, address_in, reading_of

NOW = 1_790_000_000.0
AT = "2026-12-21T08:00:00.000Z"
SECONDS = 1_797_840_000.0
PLACE = Place(kind="kimi-code", account="own", command=("kimi",), environment={"A": "b"})
ROW = Listed(foreign_id="s1", workdir="/one")


class Service:
    """The service on this computer: what each request is answered with, in its envelope."""

    alive = True

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers, self.asked = answers, []

    async def ask(self, method, path, *, params=None, body=None):
        self.asked.append((method, path, params if body is None else body))
        answer = self.answers[path.removeprefix("/api/v1")]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer if "code" in answer else {"code": 0, "msg": "success", "data": answer, "request_id": "r"}


class Talks:
    def __init__(self, *, command: Any = "[]", acp: Any = (), service: dict[str, Any] | None = None) -> None:
        self.command, self.over_acp, self.service = command, acp, Service(service or {})
        self.ran, self.names = [], []

    async def run(self, place, args, *, cwd="", timeout=0.0, ok=(0,)):
        self.ran.append(list(args))
        if isinstance(self.command, Exception):
            raise self.command
        return self.command

    @contextlib.asynccontextmanager
    async def acp(self, place, args, *, cwd="", name="acp"):
        self.ran.append(list(args))
        if isinstance(self.over_acp, Exception):
            raise self.over_acp
        yield self

    async def sessions(self, *, cwd=None, limit=0, since=None, meta=None):
        for item in self.over_acp:
            yield item

    @contextlib.asynccontextmanager
    async def talk(self, place, name, begin):
        self.names.append(name)
        yield self.service


def turn(number: int, *items: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "turn_id": f"t_{number}", "ordinal": number, "kind": "agent", "status": "ended", "outcome": "completed", "started_at": AT,
        "ended_at": AT, "steps": [], "items": list(items), **more,
    }


def item(sort: str, number: int, **more: Any) -> dict[str, Any]:
    return {"type": sort, "item_id": f"i{number}", "status": "ended", "outcome": "completed", "created_at": AT, **more}


def words(said: str, number: int = 0, origin: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    return item("user_message", number, text=said, origin=origin or {"kind": "user"}, placement="opener", **more)


LISTED = [
    {"id": "s1", "title": "One", "workDir": "/one", "createdAt": NOW * 1000, "updatedAt": NOW * 1000, "archived": False, "lastPrompt": "later"},
    {"id": "s2", "workDir": "/two", "createdAt": 1, "updatedAt": NOW * 1000 - 5000, "archived": True, "lastPrompt": "and\nthat"},
    {"title": "no id"}, "junk",
]


async def test_what_the_command_and_acp_tell_is_put_together():
    over_acp = [
        {"sessionId": "s1", "cwd": "/one", "title": "other", "updatedAt": AT},
        {"sessionId": "s3", "cwd": "/three", "title": None, "updatedAt": AT}, {"cwd": "/no id"},
    ]
    talks = Talks(command="[warn] an older config\n" + json.dumps(LISTED, indent=2), acp=over_acp)
    listing = await KimiWay(talks).list(PLACE, since=NOW - 3600, limit=5, folders=[], archived=True)
    assert talks.ran == [["session", "list", "--all", "--json", "--archived", "--limit", "6"], ["acp"]]
    # An archived one that was made over ACP is told by neither of the two.
    assert listing.whole and not listing.archived_whole and listing.rows == (
        Listed(foreign_id="s3", workdir="/three", updated_at=SECONDS),
        Listed(foreign_id="s1", title="One", workdir="/one", created_at=NOW, updated_at=NOW),
        Listed(foreign_id="s2", workdir="/two", created_at=1.0, updated_at=NOW - 5, archived=True, first_words="and that"),
    )


async def test_one_of_the_two_that_fails_does_not_keep_the_other_from_telling():
    old = OutsideRefused("failed", "error: unknown command 'session'")
    listing = await KimiWay(Talks(command=old, acp=[{"sessionId": "s3", "cwd": "/three", "updatedAt": AT}])).list(
        PLACE, since=None, limit=5, folders=[], archived=False)
    assert [row.foreign_id for row in listing.rows] == ["s3"] and not listing.whole
    # And why the others are not there is told with them.
    assert listing.refused is not None and listing.refused.code == "too_old"
    with pytest.raises(OutsideRefused) as refused:
        await KimiWay(Talks(command=old, acp=OutsideRefused("failed", "gone wrong"))).list(PLACE, since=None, limit=5, folders=[], archived=False)
    assert refused.value.code == "too_old"


async def test_a_command_that_tells_no_list_did_not_tell_that_there_is_nothing():
    listing = await KimiWay(Talks(command='{"error": "busy"}', acp=[{"sessionId": "s3", "cwd": "/three", "updatedAt": AT}])).list(
        PLACE, since=None, limit=5, folders=[], archived=False)
    assert [row.foreign_id for row in listing.rows] == ["s3"] and not listing.whole and listing.refused.code == "failed"


def test_the_service_says_in_one_line_where_it_is():
    line = '{"origin":"http://127.0.0.1:54123","ws_url":"ws://127.0.0.1:54123/api/v1/ws","token":"abc","kimi_agent_protocol_version":"1.0.0"}'
    assert address_in(line) == ("http://127.0.0.1:54123", {"Authorization": "Bearer abc"})
    assert [address_in(other) for other in ("", "server ready", "[1]", '{"origin": 1, "token": "x"}', '{"level": "info"}')] == [None] * 5


async def test_it_is_started_without_a_browser_and_without_the_tasks_of_a_session(monkeypatch):
    started = []

    async def served(place, args, *, ready, environment):
        started.append((args, environment))
        raise OutsideRefused("failed", "error: unknown option '--json'")

    class Begins(Talks):
        @contextlib.asynccontextmanager
        async def talk(self, place, name, begin):
            yield await begin()

    monkeypatch.setattr(kimi, "served", served)
    with pytest.raises(OutsideRefused) as refused:
        await KimiWay(Begins()).rename(PLACE, ROW, "t")
    assert refused.value.code == "too_old"
    assert started == [(("web", "--port", "0", "--json"), {"A": "b", "KIMI_DISABLE_CRON": "1", "KIMI_MCP_STARTUP_WAIT_MS": "0"})]


async def test_a_session_is_read_from_its_end_back_to_its_beginning():
    first = turn(
        0, words("fix it", attachments=[{"kind": "file", "name": "a.log", "ordinal": 1}]),
        words("go on", 9, {"kind": "goal"}), item("reasoning", 1, text="hm"),
        item("tool_call", 2, name="Read", input={"path": "a.py"}, output="one", fields={}),
        item("tool_call", 3, name="Bash", input={"command": "make"}, error="no", outcome="failed", fields={"exit_code": 2}),
        item("tool_call", 4, name="Edit", input={}, display={"kind": "file_io", "operation": "edit", "path": "a.py", "before": "x", "after": "y"}),
        item("tool_call", 5, name="TodoList", input={"todos": []}, display={"kind": "todo_list", "items": [{"title": "a", "status": "done"}]}),
        item("notification", 6, title="Task over", body="it ended"), item("assistant_message", 7, text="fixed"), {"type": "new", "item_id": "x"},
    )
    second = turn(1, item("system", 1, kind="compaction", trigger="auto", summary="so far"), kind="system")
    third = turn(2, words("the skill", 0, {"kind": "skill", "name": "review", "args": "main"}), outcome="failed", error={"code": "c", "message": "no quota"})
    path = "/sessions/s1/agents/main/turns"
    talks = Talks(service={path: [{"turns": [third], "has_more": True}, {"turns": [first, second, "junk"], "has_more": False}]})
    reading = await KimiWay(talks).read(PLACE, ROW)
    assert [asked[2] for asked in talks.service.asked] == [{"page_size": 200}, {"page_size": 200, "before_ordinal": 2}]
    assert [(told.key, told.end, told.error, told.at) for told in reading.turns] == [
        ("t_0", "done", "", SECONDS), ("t_1", "done", "", SECONDS), ("t_2", "failed", "no quota", SECONDS),
    ]
    said, thought, read, ran, edited, plan, notice, reply = reading.turns[0].items
    assert said.text == "fix it\n[a.log]" and thought.type == "thinking" and notice.text == "Task over\nit ended" and reply.text == "fixed"
    assert (read.tool, read.tool_kind, read.state, read.result, read.args) == ("Read", "read", "ok", "one", {"path": "a.py"})
    assert (ran.tool_kind, ran.state, ran.result, ran.exit_code, ran.key) == ("shell", "failed", "no", 2, "t_0/i3")
    assert (edited.files[0]["path"], edited.files[0]["added"], edited.files[0]["deleted"]) == ("a.py", 1, 1)
    assert plan.steps == ({"text": "a", "status": "completed"},)
    assert reading.turns[1].items[0].type == "compacted" and reading.turns[2].said == "/review main"
    assert not reading.cut


def test_a_turn_another_kimi_is_at_goes_on_and_keeps_its_key():
    broken_off = {"outcome": "interrupted", "end_reason": "aborted"}
    run = item("tool_call", 1, name="Bash", input={"command": "make"}, outcome="interrupted")
    going = reading_of([turn(0, words("fix it"), run, **broken_off)], lately=True)
    assert (going.turns[0].end, going.turns[0].items[1].state) == (None, "running")
    over = reading_of([turn(0, words("fix it"), {**run, "outcome": "completed", "output": "made"}, item("assistant_message", 2, text="done"))])
    after = follow(follow({}, going).mark, over)
    assert not after.broken and [kind for kind, _payload in after.rows] == ["tool_end", "reply_start", "text", "ended"]
    left = reading_of([turn(0, words("fix it"), run, **broken_off)])
    assert (left.turns[0].end, left.turns[0].items[1].state) == ("stopped", "stopped")


async def test_one_that_was_written_to_since_is_read_with_another_service(tmp_path):
    file = tmp_path / "sessions" / "wd_one" / "s1" / "agents" / "main" / "wire.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text("{}\n", encoding="utf-8")
    os.utime(file, (NOW, NOW))
    here = Place(kind="kimi-code", account="own", command=("kimi",), environment={}, home=tmp_path)
    talks = Talks(service={
        "/sessions/s1/agents/main/turns": {"turns": [turn(0, words("a"))], "has_more": False}, "/sessions/s2": {"code": 40401, "msg": "no"},
    })
    way = KimiWay(talks)
    stamp = await way.stamp(here, ROW)
    assert stamp == await way.stamp(here, ROW) and talks.names == []
    await way.read(here, ROW)
    await way.read(here, ROW)
    file.write_text("{}\n{}\n", encoding="utf-8")
    os.utime(file, (time.time() - 60, time.time() - 60))
    assert await way.stamp(here, ROW) != stamp
    await way.read(here, ROW)
    assert talks.names == ["web:0", "web:0", "web:1"]
    with pytest.raises(OutsideRefused) as refused:
        await way.stamp(here, Listed(foreign_id="s2"))
    assert refused.value.code == "gone"


async def test_a_session_is_renamed_archived_and_deleted_and_why_not():
    talks = Talks(service={
        "/sessions/s1/profile": {"session": {}, "agent": {}}, "/sessions/s1:archive": {"archived": True}, "/sessions/s1:restore": {"id": "s1"},
        "/sessions/s1:delete": [{"deleted": True}, {"code": 40401, "msg": "session s1 does not exist"}],
    })
    way = KimiWay(talks)
    await way.rename(PLACE, ROW, "New")
    await way.archive(PLACE, ROW, True)
    await way.archive(PLACE, ROW, False)
    await way.delete(PLACE, ROW)
    # Gone already.
    await way.delete(PLACE, ROW)
    assert talks.service.asked[:4] == [
        ("POST", "/api/v1/sessions/s1/profile", {"title": "New"}), ("POST", "/api/v1/sessions/s1:archive", {}),
        ("POST", "/api/v1/sessions/s1:restore", {}), ("POST", "/api/v1/sessions/s1:delete", {}),
    ]
    for answer, code in (
        ({"code": 40931, "msg": "This session is in use by another Kimi Code process."}, "in_use"), ({"code": 50001, "msg": "?"}, "failed"),
        ({"code": 40113, "msg": "no model"}, "not_signed_in"), (OutsideRefused("gone", "404 Not Found"), "too_old"),
    ):
        talks.service.answers["/sessions/s1:delete"] = answer
        with pytest.raises(OutsideRefused) as refused:
            await way.delete(PLACE, ROW)
        assert refused.value.code == code and refused.value.detail
