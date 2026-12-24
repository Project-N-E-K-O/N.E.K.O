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

"""CodeBuddy's sessions, through the service it is started as, faked as its own description and documents have it."""

from __future__ import annotations

import contextlib
import time

import pytest

from nekopower.outside import types as outside_types
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways import codebuddy
from nekopower.outside.ways.codebuddy import CodeBuddyWay, address_in
from tests.fake_clock import patch_module_clock

PLACE = Place("codebuddy", "own", ("codebuddy",), {"PATH": "x", "CODEBUDDY_GATEWAY_PASSWORD": "the user's"})
LONG_AGO = 1766500000000
ROW = {
    "id": "s-1", "name": "Fix the build", "createdAt": LONG_AGO, "updatedAt": LONG_AGO + 60000, "messageCount": 4,
    "isCurrent": False, "projectId": "d-work-app", "cwd": "d:\\work\\app", "status": "idle",
}


class Service:
    """Answers by method and path; what is raised there is raised here."""

    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    async def ask(self, method, path, *, params=None, body=None):
        self.asked.append((method, path, dict(params or {}), body))
        answer = self.answers.get(f"{method} {path}")
        if answer is None:
            raise OutsideRefused("gone", "404 Cannot find it")
        if isinstance(answer, Exception):
            raise answer
        return answer


class AcpTalk:
    """Replays only after it has answered, as some versions do."""

    def __init__(self, sent):
        self.sent = sent
        self.asked = []

    @contextlib.contextmanager
    def listening(self, listener):
        self.listener = listener
        yield

    async def ask(self, method, params, *, timeout=0.0):
        import asyncio

        self.asked.append((method, params))
        loop = asyncio.get_running_loop()
        for update in self.sent:
            loop.call_soon(self.listener, "session/update", {"sessionId": params["sessionId"], "update": update})
        return {}


class Talks:
    def __init__(self, service, acp=None):
        self.service, self.agent = service, acp
        self.started = []

    @contextlib.asynccontextmanager
    async def talk(self, place, name, begin):
        self.begin = begin
        yield self.service

    @contextlib.asynccontextmanager
    async def acp(self, place, args, *, cwd="", name="acp"):
        self.started.append((place, tuple(args), cwd))
        yield self.agent


def said(kind, text, message, at=None):
    return {
        "sessionUpdate": kind, "content": {"type": "text", "text": text}, "messageId": message,
        "_meta": {"timestamp": at or LONG_AGO},
    }


HISTORY = [
    said("user_message_chunk", "Fix the build", "m1"),
    said("agent_thought_chunk", "Look first.", "m2"),
    {
        "sessionUpdate": "tool_call", "toolCallId": "c1", "toolName": "Bash", "title": "`make`", "kind": "execute",
        "input": {"command": "make"}, "status": "pending",
    },
    {
        "sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed",
        "content": [{"type": "content", "content": {"type": "text", "text": "built"}}],
    },
    # What an agent it set to work said is of another talk.
    {**said("user_message_chunk", "You are a helper", "x1"), "_meta": {"codebuddy.ai/parentToolCallId": "c1"}},
    {"sessionUpdate": "tool_call", "toolCallId": "c2", "_meta": {"codebuddy.ai/toolName": "Read"}, "kind": "read", "rawInput": {"file_path": "a"}},
    {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "failed", "toolResult": "no such file"},
    said("agent_message_chunk", "It builds ", "m3"),
    said("agent_message_chunk", "now.", "m3", LONG_AGO + 5000),
    {"sessionUpdate": "session_end", "stopReason": "end_turn"},
]
MORE = [
    said("user_message_chunk", "And the tests?", "m4"),
    {"sessionUpdate": "tool_call", "toolCallId": "c3", "toolName": "Bash", "kind": "execute", "status": "in_progress"},
]


def replay(updates):
    return {"data": {"sessionId": "s-1", "cwd": ROW["cwd"], "events": [{"type": "sessionUpdate", "update": each} for each in updates]}}


def way_with(answers, acp=None):
    service = Service(answers)
    return CodeBuddyWay(Talks(service, acp)), service


async def test_what_the_service_lists_is_told_the_latest_first_under_whatever_names_it_has():
    other = {"sessionId": "s-2", "title": "Older", "projectPath": "/w", "lastModified": "2025-12-20T10:00:00Z"}
    empty = {"id": "s-3", "name": "New", "messageCount": 0, "updatedAt": LONG_AGO}
    way, service = way_with({"GET /api/v1/sessions": {"data": {"sessions": [other, "?", {"name": "no id"}, empty, ROW]}}})

    told = await way.list(PLACE, since=None, limit=10, folders=(), archived=False)

    assert [(row.foreign_id, row.title, row.workdir) for row in told.rows] == [
        ("s-1", "Fix the build", "d:\\work\\app"), ("s-2", "Older", "/w"),
    ]
    assert told.rows[0].updated_at == (LONG_AGO + 60000) / 1000 and told.whole
    assert service.asked == [("GET", "/api/v1/sessions", {"cwd": "*"}, None)]
    recent = await way.list(PLACE, since=told.rows[0].updated_at, limit=10, folders=(), archived=False)
    assert [row.foreign_id for row in recent.rows] == ["s-1"]
    assert not (await way.list(PLACE, since=None, limit=1, folders=(), archived=False)).whole


async def test_a_replay_is_read_as_turns_with_the_same_keys_each_time():
    way, _service = way_with({"GET /api/v1/sessions/s-1/replay": replay(HISTORY)})
    listed = Listed("s-1", workdir=ROW["cwd"], updated_at=time.time())

    reading, again = await way.read(PLACE, listed), await way.read(PLACE, listed)

    (turn,) = reading.turns
    assert again == reading and not reading.cut
    assert turn.said == "Fix the build" and turn.end == "done" and turn.at == LONG_AGO / 1000
    assert [(item.type, item.tool, item.state) for item in turn.items] == [
        ("user", "", "ok"), ("thinking", "", "ok"), ("tool", "Bash", "ok"), ("tool", "Read", "failed"), ("reply", "", "ok"),
    ]
    assert turn.items[2].args == {"command": "make"} and turn.items[2].result == "built"
    assert turn.items[3].result == "no such file" and turn.items[4].text == "It builds now."


async def test_the_last_turn_is_under_way_where_only_it_has_no_end_and_the_session_was_written_to_lately():
    way, _service = way_with({"GET /api/v1/sessions/s-1/replay": replay([*HISTORY, *MORE])})

    now = await way.read(PLACE, Listed("s-1", updated_at=time.time()))
    later = await way.read(PLACE, Listed("s-1", updated_at=LONG_AGO / 1000))

    assert [turn.end for turn in now.turns] == ["done", None] and now.turns[1].items[1].state == "running"
    assert [turn.end for turn in later.turns] == ["done", "done"] and later.turns[1].items[1].state == "stopped"
    assert [turn.key for turn in now.turns] == [turn.key for turn in later.turns]


async def test_where_the_service_has_no_replay_the_session_is_opened_in_its_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(codebuddy, "_QUIET_SECONDS", 0.05)
    agent = AcpTalk([*HISTORY, {"sessionUpdate": "session_info_update", "_meta": {"codebuddy.ai/historyReplay": "end"}}])
    way, _service = way_with({}, agent)

    reading = await way.read(PLACE, Listed("s-1", workdir=str(tmp_path)))

    assert [turn.said for turn in reading.turns] == ["Fix the build"] and not reading.cut
    ((place, args, folder),) = way.talks.started
    assert args[0] == "--acp" and "--no-session-persistence" in args and folder == str(tmp_path)
    assert place.environment["CODEBUDDY_SESSION_MAX_ITEMS"] == "1000"
    agent.sent = [said("user_message_chunk", str(number), f"n{number}") for number in range(1000)]
    assert (await way.read(PLACE, Listed("s-1", workdir=str(tmp_path)))).cut
    with pytest.raises(OutsideRefused) as gone:
        await way.read(PLACE, Listed("s-1", workdir=str(tmp_path / "gone")))
    assert gone.value.code == "folder_gone"


async def test_a_session_is_renamed_and_deleted_with_the_folder_it_is_in():
    way, service = way_with({
        "POST /api/v1/sessions/s-1/rename": {}, "DELETE /api/v1/sessions/s-1": {}, "GET /api/v1/sessions": [ROW],
    })
    listed = Listed("s-1", workdir=ROW["cwd"])

    await way.rename(PLACE, listed, "New name")
    await way.delete(PLACE, listed)
    stamp = await way.stamp(PLACE, listed)

    where = {"cwd": ROW["cwd"]}
    assert service.asked[0] == ("POST", "/api/v1/sessions/s-1/rename", where, {"name": "New name"})
    assert service.asked[1] == ("DELETE", "/api/v1/sessions/s-1", where, None)
    ROW_LATER = {**ROW, "updatedAt": LONG_AGO + 90000}
    service.answers["GET /api/v1/sessions"] = [ROW_LATER]
    assert stamp and stamp != await way.stamp(PLACE, listed)


async def test_what_goes_wrong_there_is_told_for_what_it_is():
    way, service = way_with({"GET /api/v1/sessions": {"data": {"sessions": []}}})
    listed = Listed("s-1", workdir=ROW["cwd"])

    async def code_of(asking):
        with pytest.raises(OutsideRefused) as refused:
            await asking
        return refused.value.code

    # Not known, and not listed: gone already.
    await way.delete(PLACE, listed)
    assert await code_of(way.stamp(PLACE, listed)) == "gone"
    service.answers["DELETE /api/v1/sessions/s-1"] = OutsideRefused("failed", '400 {"error":{"code":"SESSION_DELETE_CURRENT"}}')
    refused = await code_of(way.delete(PLACE, listed))
    assert refused == "in_use"
    service.answers["GET /api/v1/sessions/s-1/replay"] = OutsideRefused("gone", '404 {"error":{"code":"SESSION_NOT_FOUND"}}')
    assert await code_of(way.read(PLACE, listed)) == "gone"
    # The password that is refused is the one made up here.
    service.answers["GET /api/v1/sessions"] = OutsideRefused("not_signed_in", "401 AUTH_INVALID")
    assert await code_of(way.list(PLACE, since=None, limit=1, folders=(), archived=False)) == "failed"
    service.answers["GET /api/v1/sessions"] = {"data": {"nothing": "known"}}
    assert await code_of(way.list(PLACE, since=None, limit=1, folders=(), archived=False)) == "failed"


async def test_the_service_is_started_with_a_password_of_its_own_that_is_on_no_command_line(monkeypatch):
    started = {}

    async def served(place, args, *, environment, ready):
        started.update(args=args, environment=environment, ready=ready)
        return Service({"GET /api/v1/sessions": []})

    monkeypatch.setattr(codebuddy, "served", served)
    way, _service = way_with({"GET /api/v1/sessions": []})
    await way.list(PLACE, since=None, limit=1, folders=(), archived=False)
    await way.talks.begin()

    environment = started["environment"]
    password = environment["CODEBUDDY_GATEWAY_PASSWORD"]
    assert started["args"][0] == "--serve" and "--open" not in started["args"] and password not in started["args"]
    assert len(password) > 30 and password != "the user's" and environment["CODEBUDDY_GATEWAY_AUTH"] == "password"
    # Else it would delete what is older than 30 days, and do what is due on its own.
    assert environment["CODEBUDDY_SESSION_HISTORY_CLEANUP"] == "0" and environment["CODEBUDDY_DISABLE_CRON"] == "1"
    address, headers = started["ready"]("  Endpoint    http://127.0.0.1:8321")
    assert address == "http://127.0.0.1:8321" and headers["Authorization"] == f"Bearer {password}"
    assert started["ready"]("Using the proxy http://127.0.0.1:7890") is None


@pytest.mark.parametrize(("line", "address"), [
    ("  Endpoint    http://127.0.0.1:8321", "http://127.0.0.1:8321"),
    ("\x1b[36m  Web UI \x1b[0m  \x1b]8;;http://localhost:51862/?password=x\x07http://localhost:51862/?password=x\x1b]8;;\x07", "http://localhost:51862"),
    ("  Endpoint    http://192.168.1.4:8321", None),
    ("  Config      ~/.codebuddy/settings.json", None),
])
def test_the_line_that_says_where_the_service_is(line, address):
    assert address_in(line) == address


def test_each_account_has_its_own_sessions_as_they_go_with_its_directory():
    from nekopower.acp.accounts import _WAYS

    assert "CODEBUDDY_CONFIG_DIR" in _WAYS["codebuddy"].home
    assert (CodeBuddyWay.abilities.shares, CodeBuddyWay.shared_folders) == ("links", ("projects",))


async def test_whether_it_is_being_written_to_is_told_by_the_service_and_not_by_the_list():
    now = {**ROW, "updatedAt": time.time() * 1000}
    way, _service = way_with({
        "GET /api/v1/sessions": {"data": {"sessions": [now]}}, "GET /api/v1/sessions/s-1/replay": replay([*HISTORY, *MORE]),
    })
    # Listed a good while ago: a page that shows one asks for no list.
    reading = await way.read(PLACE, Listed("s-1", workdir=ROW["cwd"], updated_at=LONG_AGO / 1000))
    assert [turn.end for turn in reading.turns] == ["done", None]

async def test_that_nothing_came_for_long_moves_the_stamp_as_the_turn_is_over_by_then(monkeypatch):
    way, _service = way_with({
        "GET /api/v1/sessions": [ROW], "GET /api/v1/sessions/s-1/replay": replay([*HISTORY, *MORE]),
    })
    listed, seen = Listed("s-1", workdir=ROW["cwd"]), []
    for later in (60, 599, 601):
        patch_module_clock(monkeypatch, outside_types, time=lambda later=later: ROW["updatedAt"] / 1000 + later)
        patch_module_clock(monkeypatch, codebuddy, time=lambda later=later: ROW["updatedAt"] / 1000 + later)
        seen.append((await way.stamp(PLACE, listed), (await way.read(PLACE, listed)).turns[-1].end))
    assert seen[0] == seen[1] and seen[1][1] is None
    assert seen[2][0] != seen[1][0] and seen[2][1] == "done"


async def test_the_stamp_moves_by_whatever_name_the_time_has():
    row = {"id": "s-1", "name": "x", "modifiedAt": LONG_AGO, "messageCount": 4, "status": "idle", "cwd": ROW["cwd"]}
    way, service = way_with({"GET /api/v1/sessions": [row]})
    first = await way.stamp(PLACE, Listed("s-1", workdir=ROW["cwd"]))
    service.answers["GET /api/v1/sessions"] = [{**row, "modifiedAt": LONG_AGO + 1000}]
    assert await way.stamp(PLACE, Listed("s-1", workdir=ROW["cwd"])) != first
