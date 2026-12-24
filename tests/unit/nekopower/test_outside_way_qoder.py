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

"""Qoder's sessions over ACP, with an agent faked as its documents and others' notes of it have it."""

from __future__ import annotations

import contextlib

import pytest

from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.qoder import QoderWay, spellings

PLACE = Place("qoder", "own", ("qoder",), {"PATH": "x"})
AT = "2026-12-20T10:00:00Z"


def row(foreign_id, folder, title="", at=AT):
    return {"sessionId": foreign_id, "cwd": folder, "title": title, "updatedAt": at}


def chunk(kind, text):
    return {"sessionUpdate": kind, "content": {"type": "text", "text": text}}


class Agent:
    """Lists by the folder it is asked for, letter by letter; ``everywhere`` is what it tells when asked for none."""

    def __init__(self, by_folder=None, everywhere=(), sent=()):
        self.by_folder, self.everywhere, self.sent = by_folder or {}, everywhere, list(sent)
        self.asked = []

    async def sessions(self, *, cwd=None, limit=0, since=None, meta=None):
        self.asked.append(cwd)
        answer = self.everywhere if cwd is None else self.by_folder.get(cwd, ())
        if isinstance(answer, Exception):
            raise answer
        for item in answer:
            yield item

    async def loaded(self, foreign_id, cwd, *, timeout=0.0):
        self.asked.append(("session/load", foreign_id, cwd))
        return self.sent

    async def ask(self, method, params, *, timeout=0.0, missing="gone"):
        self.asked.append((method, params["sessionId"], params["cwd"]))
        if params["sessionId"] == "unknown":
            raise OutsideRefused("gone", "Session not found")
        self.by_folder[params["cwd"]] = [
            item for item in self.by_folder.get(params["cwd"], ()) if item["sessionId"] != params["sessionId"]
        ]
        return {}


class Talks:
    def __init__(self, agent):
        self.agent = agent
        self.started = []

    @contextlib.asynccontextmanager
    async def acp(self, place, args, *, cwd="", name="acp"):
        self.started.append((tuple(args), cwd))
        yield self.agent


async def listed_by(agent, folders=(), limit=10):
    return await QoderWay(Talks(agent)).list(PLACE, since=None, limit=limit, folders=folders, archived=False)


async def test_one_asking_is_enough_where_it_tells_of_every_folder():
    agent = Agent(everywhere=[
        row("a", "D:\\work\\app", "Fix the build"), row("b", "/srv/x", "Empty conversation", "2026-12-21T10:00:00Z"),
        {"title": "no id"},
    ])

    told = await listed_by(agent, ["D:/work/app"])

    assert [(item.foreign_id, item.title, item.workdir) for item in told.rows] == [
        ("b", "", "/srv/x"), ("a", "Fix the build", "D:\\work\\app"),
    ]
    # That these are all is written nowhere: whichever is not among them is not taken for gone.
    assert not told.whole and told.rows[0].updated_at - told.rows[1].updated_at == 86400.0
    assert agent.asked == [None]
    assert not (await listed_by(agent, limit=1)).whole


@pytest.mark.parametrize("everywhere", [(), OutsideRefused("gone", "Invalid params: cwd is required")])
async def test_else_one_folder_after_another_is_asked_for_in_each_way_it_may_be_written(everywhere):
    agent = Agent({"D:\\work\\app": [row("a", "D:\\work\\app")], "d:\\work\\app": [row("b", "d:\\work\\app")]}, everywhere)

    told = await listed_by(agent, ["D:/work/app", "/srv/none"])

    assert {item.foreign_id for item in told.rows} == {"a", "b"}
    # A session in a folder nobody named is not told: that one is missing says nothing.
    assert not told.whole and told.refused is None
    assert agent.asked == [None, "D:/work/app", "D:\\work\\app", "d:\\work\\app", "/srv/none"]


async def test_why_one_folder_was_not_told_is_told_with_the_others():
    told = await listed_by(Agent({"/a": [row("a", "/a")], "/b": OutsideRefused("failed", "its words")}), ["/a", "/b"])
    assert [item.foreign_id for item in told.rows] == ["a"] and told.refused.detail == "its words"


async def test_what_it_refuses_for_every_folder_is_told_at_once():
    agent = Agent(everywhere=OutsideRefused("not_signed_in", "sign in first"))
    with pytest.raises(OutsideRefused) as refused:
        await listed_by(agent, ["/a", "/b"])
    assert refused.value.code == "not_signed_in" and agent.asked == [None]

    broken = OutsideRefused("failed", "internal error")
    with pytest.raises(OutsideRefused) as refused:
        await listed_by(Agent({"/a": broken}, broken), ["/a"])
    assert refused.value.detail == "internal error"


async def test_a_history_is_read_as_turns_in_the_folder_it_was_in(tmp_path):
    folder = str(tmp_path)
    agent = Agent(sent=[
        chunk("user_message_chunk", "Fix the build"),
        chunk("agent_thought_chunk", "Look first."),
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "name": "Bash", "title": "make", "kind": "execute", "rawInput": {"command": "make"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed", "rawOutput": {"output": "built"}},
        {"sessionUpdate": "tool_call", "toolCallId": "c2", "name": "Read", "kind": "read"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "failed", "rawOutput": "no such file"},
        chunk("agent_message_chunk", "It builds now."),
        chunk("user_message_chunk", "And the tests?"),
        {"sessionUpdate": "tool_call", "toolCallId": "c3", "name": "Bash", "kind": "execute", "status": "in_progress"},
    ])
    way = QoderWay(Talks(agent))
    listed = Listed("a", workdir=folder)

    reading, again = await way.read(PLACE, listed), await way.read(PLACE, listed)

    assert [turn.key for turn in reading.turns] == [turn.key for turn in again.turns]
    first, last = reading.turns
    assert [(item.type, item.tool, item.state) for item in first.items] == [
        ("user", "", "ok"), ("thinking", "", "ok"), ("tool", "Bash", "ok"), ("tool", "Read", "failed"), ("reply", "", "ok"),
    ]
    assert first.items[2].result == "built" and first.items[4].text == "It builds now."
    # It does not tell that a turn is still under way: what of it has no end is left without one.
    assert last.said == "And the tests?" and last.items[1].state == "stopped"
    args, cwd = way.talks.started[0]
    assert args[0] == "--acp" and args[args.index("--setting-sources") + 1] == "user" and cwd == folder
    with pytest.raises(OutsideRefused) as refused:
        await way.read(PLACE, Listed("a", workdir=str(tmp_path / "gone")))
    assert refused.value.code == "folder_gone"


async def test_its_stamp_is_when_it_was_changed_last_and_one_no_longer_listed_is_gone():
    way = QoderWay(Talks(Agent({"/a": [row("s", "/a")]})))

    assert await way.stamp(PLACE, Listed("s", workdir="/a")) == AT
    with pytest.raises(OutsideRefused) as refused:
        await way.stamp(PLACE, Listed("other", workdir="/a"))
    assert refused.value.code == "gone"


async def test_deleting_one_it_does_not_know_is_no_failure_unless_it_still_lists_it(tmp_path):
    folder, missing = str(tmp_path), str(tmp_path / "gone")
    agent = Agent({folder: [row("s", folder)], missing: [row("unknown", missing)]})
    way = QoderWay(Talks(agent))

    await way.delete(PLACE, Listed("s", workdir=folder))
    assert agent.by_folder[folder] == [] and way.talks.started[0][1] == folder
    await way.delete(PLACE, Listed("unknown", workdir=folder))
    with pytest.raises(OutsideRefused) as refused:
        await way.delete(PLACE, Listed("unknown", workdir=missing))
    assert refused.value.code == "folder_gone"


def test_the_ways_a_folder_may_be_written():
    assert spellings("d:/work/app/") == ("d:/work/app/", "D:\\work\\app", "d:\\work\\app")
    assert spellings("D:\\") == ("D:\\", "d:\\")
    assert spellings("/home/me/app") == ("/home/me/app",)
