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

"""The sessions of Qwen Code (``nekopower.outside.ways.qwen``), with its answers as its source has them; no program is started."""

from __future__ import annotations

import contextlib
import json
import os
import time
from typing import Any

import pytest

from nekopower.acp.connection import AcpError
from nekopower.outside.follow import follow
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.qwen import QwenWay, _name_of, _project_of, reading_of

ONE, TWO, OLD = (f"{number}0000000-0000-4000-8000-000000000000" for number in (1, 2, 3))
NOW = 1_790_000_000.0


class Agent:
    """An agent over ACP: sessions by folder, and what each request is answered with."""

    def __init__(self, sessions: dict[str, Any] | None = None, **answers: Any) -> None:
        self.by_folder, self.answers, self.asked, self.alive = sessions or {}, answers, [], True

    async def sessions(self, *, cwd=None, limit=0, since=None, meta=None):
        self.asked.append(("session/list", cwd))
        told = self.by_folder.get(cwd, [])
        if isinstance(told, Exception):
            raise told
        for item in told[:limit or None]:
            yield item

    async def ask(self, method, params, *, timeout=0.0, missing="gone"):
        self.asked.append((method, params))
        answer = self.answers[method.rpartition("/")[2]]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer


class Talks:
    def __init__(self, agent: Agent) -> None:
        self.agent, self.started = agent, []

    @contextlib.asynccontextmanager
    async def acp(self, place, args, *, cwd="", name="acp"):
        self.started.append(args)
        yield self.agent


def way(agent: Agent) -> QwenWay:
    return QwenWay(Talks(agent))


def place(home) -> Place:
    return Place(kind="qwen-code", account="own", command=("qwen",), environment={}, home=home)


def kept(home, folder: str, session: str, changed: float, *records: dict[str, Any], archive: bool = False) -> str:
    """Put a session where Qwen Code keeps those of a folder."""
    chats = home / "projects" / _name_of(_project_of(folder)) / "chats" / ("archive" if archive else "")
    chats.mkdir(parents=True, exist_ok=True)
    file = chats / f"{session}.jsonl"
    first = {"uuid": "u0", "sessionId": session, "timestamp": "2026-12-20T08:00:00.000Z", "type": "system", "cwd": folder}
    file.write_text("not json\n" + "".join(json.dumps(record) + "\n" for record in (first, *records)), encoding="utf-8")
    os.utime(file, (changed, changed))
    return str(file)


def told(session: str, folder: str, at: str, **more: Any) -> dict[str, Any]:
    return {"sessionId": session, "cwd": folder, "updatedAt": at, "title": "fix it", "_meta": {"preview": "fix it", "createdAt": at}, **more}


def said(sent: str, record: str, **update: Any) -> dict[str, Any]:
    meta = {"timestamp": NOW * 1000, "qwenTranscript": {"sourceRecordIds": [record]}, **update.pop("meta", {})}
    return {"sessionUpdate": sent, "_meta": meta, **update}


def text(words: str) -> dict[str, Any]:
    return {"type": "text", "text": words}


HISTORY = [
    said("user_message_chunk", "r1", content=text("fix it")),
    said("agent_thought_chunk", "r2", content=text("hm")),
    said("tool_call", "r2", toolCallId="c1", title="ReadFile: a.py", kind="read", status="in_progress",
         rawInput={"path": "a.py"}, meta={"toolName": "read_file"}),
    said("tool_call_update", "r3", toolCallId="c1", status="completed", content=[{"type": "content", "content": text("one")}],
         meta={"toolName": "read_file"}),
    said("tool_call", "r4", toolCallId="c2", title="Agent: look", kind="other", status="in_progress", rawInput={}, meta={"toolName": "agent"}),
    said("tool_call_update", "r5", toolCallId="c2", status="failed", content=[{"type": "content", "content": text("no")}]),
    said("agent_message_chunk", "r6", content=text("fixed")),
    # What a request took is told as a reply that says nothing.
    said("agent_message_chunk", "r6", content=text(""), meta={"usage": {}}),
    # Not the user: a task in the background is over.
    said("user_message_chunk", "r7", content=text("task done"), meta={"source": "background_notification"}),
    said("user_message_chunk", "r8", content=text("and that")),
    said("tool_call", "r9", toolCallId="c3", title="Shell", kind="execute", status="in_progress",
         rawInput={"command": "make"}, meta={"toolName": "run_shell_command"}),
    said("tool_call_update", "r9", toolCallId="c3", status="failed", content=[{"type": "content", "content": text(
        "Tool result missing from saved history; the previous run likely ended before this tool completed.")}]),
]


async def test_the_projects_are_found_from_its_directory_and_each_is_asked_for(tmp_path):
    worktree = os.path.join("D:\\one" if os.name == "nt" else "/one", ".qwen", "worktrees", "w")
    root = _project_of(worktree)
    kept(tmp_path, worktree, ONE, NOW)
    kept(tmp_path, "/two", TWO, NOW - 9 * 86400)
    kept(tmp_path, "/two", OLD, NOW - 100, {
        "type": "user", "message": {"parts": [{"text": "an old\nthing"}]},
    }, {"type": "system", "subtype": "custom_title", "systemPayload": {"customTitle": "Old"}}, archive=True)
    agent = Agent({
        root: [told(ONE, worktree, "2026-12-21T08:00:00Z")],
        "/three": [told(TWO, "/three", "2026-12-20T08:00:00Z", title="Named", _meta={"preview": "x", "titleSource": "manual"})],
    })
    listing = await way(agent).list(place(tmp_path), since=NOW - 86400, limit=10, folders=["/two", "/three"], archived=True)
    # ``/two`` was not changed since, and is known not to have been; nobody knows of ``/three`` but the host.
    assert agent.asked == [("session/list", root), ("session/list", "/three")]
    by_id = {row.foreign_id: row for row in listing.rows}
    assert listing.whole and set(by_id) == {ONE, TWO, OLD}
    assert (by_id[ONE].title, by_id[ONE].first_words, by_id[ONE].workdir) == ("", "fix it", worktree)
    assert by_id[ONE].updated_at == by_id[ONE].created_at == 1_797_840_000.0
    assert by_id[TWO].title == "Named"
    assert by_id[OLD] == Listed(
        foreign_id=OLD, title="Old", workdir="/two", created_at=1_797_753_600.0, updated_at=NOW - 100, archived=True, first_words="an old thing",
    )


async def test_nothing_is_taken_for_gone_where_those_put_away_could_not_be_looked_for(tmp_path, monkeypatch):
    from nekopower.outside.ways import qwen

    kept(tmp_path, "/one", ONE, NOW)
    kept(tmp_path, "/one", TWO, NOW, archive=True)
    agent = Agent({"/one": [told(ONE, "/one", "2026-12-21T08:00:00Z")]})
    scandir = os.scandir

    def denied(path):
        if str(path).endswith("archive"):
            raise PermissionError(13, "denied")
        return scandir(path)

    assert (await way(agent).list(place(tmp_path), since=None, limit=0, folders=[], archived=True)).whole
    monkeypatch.setattr(qwen.os, "scandir", denied)
    # The other may be one that was in use when it was listed last.
    listing = await way(agent).list(place(tmp_path), since=None, limit=0, folders=[], archived=True)
    assert [row.foreign_id for row in listing.rows] == [ONE] and not listing.whole and not listing.archived_whole
    assert (await way(agent).list(place(tmp_path), since=None, limit=0, folders=[], archived=False)).whole


async def test_why_one_project_was_not_told_is_told_with_the_others(tmp_path):
    agent = Agent({"/one": [told(ONE, "/one", "2026-12-21T08:00:00Z")], "/two": OutsideRefused("failed", "its words"), "/gone": OutsideRefused("gone")})
    listing = await way(agent).list(place(None), since=None, limit=10, folders=["/one", "/two", "/gone"], archived=False)
    assert [row.foreign_id for row in listing.rows] == [ONE] and not listing.whole
    assert (listing.refused.code, listing.refused.detail) == ("failed", "its words")
    # That there is nothing in a folder is no trouble.
    assert (await way(agent).list(place(None), since=None, limit=10, folders=["/one", "/gone"], archived=False)).refused is None


async def test_a_project_all_of_which_is_too_old_to_be_shown_is_not_asked_for(tmp_path):
    kept(tmp_path, "/one", ONE, NOW)
    kept(tmp_path, "/two", TWO, NOW - 5000)
    agent = Agent({"/one": [told(ONE, "/one", "2026-12-21T08:00:00Z")], "/two": [told(TWO, "/two", "2026-12-20T08:00:00Z")]})
    listing = await way(agent).list(place(tmp_path), since=None, limit=1, folders=[], archived=False)
    assert agent.asked == [("session/list", "/one")] and len(listing.rows) == 1 and not listing.whole
    # One project that cannot be told of does not keep the others from it.
    agent.by_folder["/one"] = OutsideRefused("failed", "settings")
    listing = await way(agent).list(place(tmp_path), since=None, limit=0, folders=[], archived=False)
    assert [row.foreign_id for row in listing.rows] == [TWO] and not listing.whole


async def test_a_session_is_read_page_by_page_without_opening_it(tmp_path):
    kept(tmp_path, "/one", ONE, NOW)
    events = [{"v": 1, "type": "session_update", "data": update} for update in HISTORY]
    changed = "2026-12-21T08:00:00Z"
    agent = Agent(transcript=[
        {"events": events[:4], "nextCursor": "next", "hasMore": True, "lastUpdated": changed},
        {"events": [*events[4:], "junk"], "hasMore": False, "lastUpdated": changed},
    ])
    row = Listed(foreign_id=ONE, workdir="/one")
    reading = await way(agent).read(place(tmp_path), row)
    assert [params.get("cursor") for _method, params in agent.asked] == [None, "next"]
    first, second = reading.turns
    assert (first.said, first.end, first.at) == ("fix it", "done", NOW)
    assert [(item.type, item.tool, item.tool_kind, item.state, item.result) for item in first.items[1:]] == [
        ("thinking", "", "", "ok", ""), ("tool", "read_file", "read", "ok", "one"), ("tool", "agent", "agent", "failed", "no"),
        ("reply", "", "", "ok", ""),
    ]
    assert first.items[-1].text == "fixed"
    # Written to long ago, and without an end: it was broken off.
    assert (second.end, second.items[-1].state, second.items[-1].tool) == ("stopped", "stopped", "run_shell_command")


def test_the_last_turn_is_under_way_while_the_session_is_written_to():
    going = reading_of(HISTORY, lately=True)
    assert (going.turns[-1].end, going.turns[-1].items[-1].state) == (None, "running")
    assert [turn.key for turn in going.turns] == [turn.key for turn in reading_of(HISTORY).turns] == ["turn:r1", "turn:r8"]
    more = [
        *HISTORY[:-1], said("tool_call_update", "r10", toolCallId="c3", status="completed", content=[{"type": "content", "content": text("made")}]),
        said("agent_message_chunk", "r11", content=text("done")),
    ]
    after = follow(follow({}, going).mark, reading_of(more, lately=True))
    assert not after.broken and [kind for kind, _payload in after.rows] == ["tool_end", "reply_start", "text", "ended"]
    stopped = reading_of([*HISTORY, said("agent_message_chunk", "r12", content=text(""), meta={"promptCancelled": {"promptId": "p"}})], lately=True)
    assert stopped.turns[-1].end == "stopped"


async def test_whether_a_session_changed_is_seen_from_its_file(tmp_path):
    file = kept(tmp_path, "/one", ONE, NOW)
    row, agent = Listed(foreign_id=ONE, workdir="/one"), Agent({"/one": [told(ONE, "/one", "2026-12-21T08:00:00Z")]})
    stamp = await way(agent).stamp(place(tmp_path), row)
    assert stamp == await way(agent).stamp(place(tmp_path), row)
    os.utime(file, (time.time(), time.time()))
    assert await way(agent).stamp(place(tmp_path), row) != stamp and agent.asked == []
    # Kept elsewhere, by its settings: its list tells.
    assert await way(agent).stamp(place(tmp_path / "other"), row) == "2026-12-21T08:00:00Z"
    with pytest.raises(OutsideRefused) as refused:
        await way(agent).stamp(place(tmp_path), Listed(foreign_id=TWO, workdir="/one"))
    assert refused.value.code == "gone"


async def test_a_session_is_renamed_and_deleted_and_why_not(tmp_path):
    kept(tmp_path, "/one", ONE, NOW)
    row, gone = Listed(foreign_id=ONE, workdir="/one"), Listed(foreign_id=TWO, workdir="/one")
    agent = Agent(renameSession={"success": True}, deleteSession={"success": True})
    await way(agent).rename(place(tmp_path), row, "x" * 300)
    await way(agent).delete(place(tmp_path), row)
    (_rename, named), (_delete, deleted) = agent.asked
    assert (len(named["title"]), named["cwd"]) == (200, "/one") and deleted == {"sessionId": ONE, "cwd": "/one"}
    agent.answers = {"renameSession": {"success": False}, "deleteSession": {"success": False}}
    await way(agent).delete(place(tmp_path), gone)
    for work, code in (
        (way(agent).delete(place(tmp_path), row), "failed"), (way(agent).rename(place(tmp_path), row, "t"), "failed"),
        (way(agent).rename(place(tmp_path), gone, "t"), "gone"),
        (way(agent).delete(place(tmp_path), Listed(foreign_id="../../x", workdir="/one")), "failed"),
    ):
        with pytest.raises(OutsideRefused) as refused:
            await work
        assert refused.value.code == code


def answered(code: int, *, told_as: str = "failed") -> OutsideRefused:
    """A refusal as a talk raises it."""
    refused = OutsideRefused(told_as, "its words")
    refused.__cause__ = AcpError(code, "its words")
    return refused


async def test_its_refusals_have_the_code_a_page_has_words_for(tmp_path):
    kept(tmp_path, "/one", ONE, NOW)
    kept(tmp_path, "/one", OLD, NOW, archive=True)
    here = str(tmp_path)
    page = {"events": [{"data": HISTORY[0]}], "hasMore": False}
    # Written anew between two pages: read from the start again, once.
    agent = Agent(transcript=[answered(-32010), page])
    assert len((await way(agent).read(place(tmp_path), Listed(foreign_id=ONE, workdir=here))).turns) == 1
    for session, folder, answers, code in (
        (ONE, here, [answered(-32601, told_as="too_old")], "too_old"),
        (ONE, here, [answered(-32002, told_as="gone")], "gone"),
        (ONE, here, [answered(-32010), answered(-32010)], "failed"),
        (ONE, os.path.join(here, "gone"), [answered(-32603)], "folder_gone"),
        (OLD, "/one", [], "unsupported"),
    ):
        with pytest.raises(OutsideRefused) as refused:
            await way(Agent(transcript=answers)).read(place(tmp_path), Listed(foreign_id=session, workdir=folder))
        assert refused.value.code == code
    with pytest.raises(OutsideRefused) as refused:
        await way(Agent(deleteSession=answered(-32020))).delete(place(tmp_path), Listed(foreign_id=ONE, workdir="/one"))
    assert (refused.value.code, refused.value.detail) == ("in_use", "its words")


@pytest.mark.parametrize("what", ["chats", "archive", "file"])
def test_what_cannot_be_looked_into_is_not_what_is_not_there(tmp_path, monkeypatch, what):
    from nekopower.outside.ways import qwen

    kept(tmp_path, "/one", ONE, NOW)
    shelved = kept(tmp_path, "/two", TWO, NOW, archive=True)
    assert (qwen._kept_in(tmp_path, None, True).whole, qwen._kept_in(tmp_path, None, True).archived_whole) == (True, True)
    scandir, beginning = os.scandir, qwen._beginning

    def denied(path):
        if str(path).endswith(what):
            raise PermissionError(13, "denied")
        return scandir(path)

    def unreadable(path):
        if what == "file" and str(path) == shelved:
            raise PermissionError(13, "denied")
        return beginning(path)

    monkeypatch.setattr(qwen.os, "scandir", denied)
    monkeypatch.setattr(qwen, "_beginning", unreadable)
    told = qwen._kept_in(tmp_path, None, True)
    assert (told.whole, told.archived_whole) == (what != "chats", what == "chats")
    # One of which nothing could be told is asked for as any other the host knows the folder of.
    assert bool(told.names) is (what != "chats")
