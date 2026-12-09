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

"""The task list a leader shares with its team, as a page reads it (``board.read_team_tasks``, its route)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from nekopower.host.board import read_team_tasks
from nekopower.runtime.tools.tasks import TASKS_FILENAME, TaskDagStore
from tests.unit.nekopower.host_fakes import make_host

TOKEN = "token-of-this-launch"
HEADERS = {TOKEN_HEADER: TOKEN}
TASK_KEYS = {"id", "subject", "status", "owner", "blocked_by", "blocks", "description", "description_cut", "metadata"}
NOTHING = {"tasks": [], "more": 0, "updated_at": None, "revision": None}


def _board(path: Path) -> TaskDagStore:
    """The list as the leader and its members write it, through the task tools' own store."""
    return TaskDagStore(path, shared=True)


def _three(path: Path) -> None:
    store = _board(path)
    store.create(subject="Write the parser", description="Parse the CSV export.\nKeep the header row.", owner="scout")
    store.create(subject="Draw the chart", description="One bar per month.", blocked_by=["1"])
    store.create(subject="Check it", blocked_by=["1", "2"], owner="inspector")
    store.update(task_id="1", status="in_progress")


# ---------------------------------------------------------------------------
# Reading the file
# ---------------------------------------------------------------------------


def test_the_tasks_come_in_the_order_of_their_ids_with_what_a_page_shows_of_each(tmp_path):
    path = tmp_path / TASKS_FILENAME
    _three(path)

    found = read_team_tasks(path)

    assert set(found) == {"tasks", "more", "updated_at", "revision"}
    assert found["more"] == 0
    assert found["updated_at"] == pytest.approx(path.stat().st_mtime)
    assert [set(task) for task in found["tasks"]] == [TASK_KEYS] * 3
    first, second, third = found["tasks"]
    assert (first["id"], first["subject"], first["status"], first["owner"]) == ("1", "Write the parser", "in_progress", "scout")
    assert first["description"] == "Parse the CSV export.\nKeep the header row."
    assert first["blocks"] == ["2", "3"] and first["blocked_by"] == []
    # Nobody took the second one yet.
    assert (second["status"], second["owner"], second["blocked_by"], second["blocks"]) == ("pending", "", ["1"], ["3"])
    assert (third["blocked_by"], third["description"]) == (["1", "2"], "")
    assert not any(task["description_cut"] for task in found["tasks"])
    # Nothing of what the tools keep besides, nor how far the ids went.
    assert first["metadata"] == {} and "active_form" not in first


def test_of_the_metadata_only_what_the_host_keeps_of_a_member_is_given(tmp_path):
    path = tmp_path / TASKS_FILENAME
    store = _board(path)
    store.create(
        subject="Write the parser",
        owner="parser",
        metadata={
            "team_member": "c-parser", "team_state": "not_landed", "team_reason": "conflict",
            "notes": "a member's own note", "plan": {"steps": 3},
        },
    )
    store.create(subject="Odd ones", metadata={"team_member": 42, "team_state": "", "team_reason": "x" * 129})
    store.create(subject="Leader's own")

    hosted, odd, own = read_team_tasks(path)["tasks"]

    assert hosted["metadata"] == {"team_member": "c-parser", "team_state": "not_landed", "team_reason": "conflict"}
    # Not a string, empty, or longer than an id or a name is: left out.
    assert odd["metadata"] == {}
    assert own["metadata"] == {}


def test_a_list_that_did_not_change_since_the_revision_asked_with_is_not_read_again(tmp_path, monkeypatch):
    from nekopower.host import board

    path = tmp_path / TASKS_FILENAME
    _three(path)
    first = read_team_tasks(path)
    assert first["revision"]

    # Nothing of it is read or put together again: not a byte, not a token counted.
    monkeypatch.setattr(board.os, "read", lambda *_args, **_kwargs: pytest.fail("the list was read"))
    assert read_team_tasks(path, first["revision"]) == {"revision": first["revision"], "unchanged": True}
    monkeypatch.undo()

    _board(path).update(task_id="2", status="in_progress")
    again = read_team_tasks(path, first["revision"])
    assert again["revision"] != first["revision"] and "unchanged" not in again
    assert again["tasks"][1]["status"] == "in_progress"
    # A revision that is not one is read all the same.
    assert len(read_team_tasks(path, "made-up")["tasks"]) == 3


def test_a_list_written_anew_as_large_and_at_the_same_time_is_not_taken_as_unchanged(tmp_path):
    path = tmp_path / TASKS_FILENAME
    store = _board(path)
    store.create(subject="Task A")
    first = read_team_tasks(path)
    stamp = path.stat()

    store.update(task_id="1", subject="Task B")
    # As large as before, and as the clock of a coarse file system would have it, written at the same time.
    assert path.stat().st_size == stamp.st_size
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    again = read_team_tasks(path, first["revision"])
    assert "unchanged" not in again and again["tasks"][0]["subject"] == "Task B"


def test_a_list_that_is_not_there_or_is_empty_has_no_tasks(tmp_path):
    path = tmp_path / TASKS_FILENAME
    assert read_team_tasks(path) == NOTHING

    path.write_bytes(b"  \n")
    empty = read_team_tasks(path)
    assert empty["tasks"] == [] and empty["more"] == 0

    path.write_bytes(json.dumps({"version": 1, "highest_id": 4, "tasks": []}).encode("utf-8"))
    assert read_team_tasks(path)["tasks"] == []


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"\xff\xfe\x00broken",
        json.dumps(["a list, not an object"]).encode("utf-8"),
        json.dumps({"highest_id": -1, "tasks": []}).encode("utf-8"),
        json.dumps({"highest_id": 1, "tasks": "one"}).encode("utf-8"),
        json.dumps({"highest_id": 1, "tasks": [{"id": "1"}]}).encode("utf-8"),
        # A dependency cycle: the task tools refuse to read such a list too.
        json.dumps(
            {
                "highest_id": 2,
                "tasks": [
                    {"id": "1", "subject": "a", "blocked_by": ["2"]},
                    {"id": "2", "subject": "b", "blocked_by": ["1"]},
                ],
            }
        ).encode("utf-8"),
    ],
    ids=["not-json", "not-utf8", "not-an-object", "bad-watermark", "tasks-not-a-list", "task-without-subject", "cycle"],
)
def test_a_list_that_is_not_one_is_shown_as_empty_and_raises_nothing(tmp_path, content):
    path = tmp_path / TASKS_FILENAME
    path.write_bytes(content)

    assert read_team_tasks(path) == NOTHING


def test_a_directory_where_the_list_would_be_is_shown_as_empty(tmp_path):
    path = tmp_path / TASKS_FILENAME
    path.mkdir()

    assert read_team_tasks(path) == NOTHING


def test_a_list_that_is_a_symbolic_link_is_not_followed(tmp_path):
    elsewhere = tmp_path / "elsewhere.json"
    _three(elsewhere)
    path = tmp_path / TASKS_FILENAME
    try:
        os.symlink(elsewhere, path)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links cannot be made here")

    assert read_team_tasks(path) == NOTHING


def test_a_list_too_large_to_read_is_shown_as_empty(tmp_path, monkeypatch):
    from config import nekopower_settings as settings

    path = tmp_path / TASKS_FILENAME
    _three(path)
    monkeypatch.setattr(settings, "TEAM_TASKS_FILE_MAX_BYTES", path.stat().st_size - 1)
    assert read_team_tasks(path) == NOTHING

    monkeypatch.setattr(settings, "TEAM_TASKS_FILE_MAX_BYTES", path.stat().st_size)
    assert len(read_team_tasks(path)["tasks"]) == 3


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_pipe_where_the_list_would_be_is_not_opened(tmp_path):
    path = tmp_path / TASKS_FILENAME
    os.mkfifo(path)

    # Opening it would wait for a writer that never comes.
    assert read_team_tasks(path) == NOTHING


@pytest.mark.skipif(not (hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK")), reason="no named pipes here")
def test_a_pipe_put_in_place_after_it_was_looked_at_does_not_hold_the_read_up(tmp_path, monkeypatch):
    from nekopower.host import board

    looked_at = tmp_path / "looked-at.json"
    _three(looked_at)
    path = tmp_path / TASKS_FILENAME
    os.mkfifo(path)
    looked = board.os.lstat
    # Looked at, it was a regular file; opened, it is a pipe nobody writes to.
    monkeypatch.setattr(board.os, "lstat", lambda where: looked(looked_at) if Path(where) == path else looked(where))

    assert read_team_tasks(path) == NOTHING


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="links are told apart by the file they lead to here")
def test_a_link_put_in_place_after_it_was_looked_at_is_not_followed(tmp_path, monkeypatch):
    from nekopower.host import board

    elsewhere = tmp_path / "elsewhere.json"
    _three(elsewhere)
    path = tmp_path / TASKS_FILENAME
    os.symlink(elsewhere, path)
    looked = board.os.lstat
    # Looked at, it was the very file the link now leads to.
    monkeypatch.setattr(board.os, "lstat", lambda where: looked(elsewhere) if Path(where) == path else looked(where))

    assert read_team_tasks(path) == NOTHING


def test_what_is_read_is_the_file_that_was_looked_at(tmp_path, monkeypatch):
    from nekopower.host import board

    path = tmp_path / TASKS_FILENAME
    _three(path)
    other = tmp_path / "other.json"
    other.write_bytes(b"{}")
    looked = board.os.lstat

    # Another file stood there when it was looked at (and passed): the one opened since is not that one.
    monkeypatch.setattr(board.os, "lstat", lambda where: looked(other) if Path(where) == path else looked(where))

    assert read_team_tasks(path) == NOTHING


def test_no_more_than_the_cap_is_read_though_the_file_grew_after_it_was_looked_at(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from config import nekopower_settings as settings
    from nekopower.host import board

    path = tmp_path / TASKS_FILENAME
    _three(path)
    monkeypatch.setattr(settings, "TEAM_TASKS_FILE_MAX_BYTES", path.stat().st_size - 1)
    told = board.os.fstat

    def small(fd: int) -> Any:
        found = told(fd)
        return SimpleNamespace(
            st_mode=found.st_mode, st_dev=found.st_dev, st_ino=found.st_ino, st_size=10,
            st_mtime=found.st_mtime, st_mtime_ns=found.st_mtime_ns,
        )

    # Small when it was looked at; larger than the cap by the time it is read.
    monkeypatch.setattr(board.os, "fstat", small)

    assert read_team_tasks(path) == NOTHING


def test_a_long_description_and_subject_are_cut_and_the_cut_is_told(tmp_path, monkeypatch):
    from config import nekopower_settings as settings

    path = tmp_path / TASKS_FILENAME
    store = _board(path)
    long_text = " ".join(f"step{number}" for number in range(400))
    store.create(subject="A subject of many words " * 20, description=long_text)
    store.create(subject="Short", description="Fits.")
    monkeypatch.setattr(settings, "TEAM_TASKS_DESCRIPTION_MAX_TOKENS", 30)
    monkeypatch.setattr(settings, "TEAM_TASKS_SUBJECT_MAX_TOKENS", 8)

    long_one, short_one = read_team_tasks(path)["tasks"]

    assert long_one["description_cut"] is True
    assert long_text.startswith(long_one["description"]) and len(long_one["description"]) < len(long_text)
    assert long_one["subject"] != "A subject of many words " * 20 and long_one["subject"].startswith("A subject")
    assert (short_one["description"], short_one["description_cut"], short_one["subject"]) == ("Fits.", False, "Short")


def test_a_brief_as_long_as_a_leader_may_write_one_comes_whole():
    from config import nekopower_settings as settings

    # What ``start_team`` keeps of a brief it gives a member is never cut again for the page.
    assert settings.TEAM_TASKS_DESCRIPTION_MAX_TOKENS >= settings.TEAM_PART_BRIEF_MAX_TOKENS


def test_only_so_many_tasks_are_given_and_the_rest_are_counted(tmp_path, monkeypatch):
    from config import nekopower_settings as settings

    path = tmp_path / TASKS_FILENAME
    store = _board(path)
    for number in range(1, 12):
        store.create(subject=f"Task {number}")
    monkeypatch.setattr(settings, "TEAM_TASKS_MAX_ROWS", 4)

    found = read_team_tasks(path)

    # By the number of the id, not by its spelling: "10" comes after "9".
    assert [task["id"] for task in found["tasks"]] == ["1", "2", "3", "4"]
    assert found["more"] == 7


def test_reading_the_list_changes_nothing_in_it(tmp_path):
    path = tmp_path / TASKS_FILENAME
    _three(path)
    before = path.read_bytes()
    stamp = path.stat().st_mtime_ns

    read_team_tasks(path)

    assert path.read_bytes() == before and path.stat().st_mtime_ns == stamp
    # No lock file was made beside it either: the tools' own lock is not taken.
    assert sorted(item.name for item in tmp_path.iterdir()) == sorted([TASKS_FILENAME, f".{TASKS_FILENAME}.lock"])


# ---------------------------------------------------------------------------
# Of a leader, through the host and its route
# ---------------------------------------------------------------------------


async def a_model() -> dict[str, Any]:
    return {"model": "agent-model", "base_url": "http://models.test/v1", "api_key": "k"}


@pytest.fixture
async def console(tmp_path: Path) -> Any:
    """``(client, host)``: a client of the routes, and the host behind them."""
    host = make_host(tmp_path, None, task_agent_model=a_model)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, open_directory=lambda _path: None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        yield client, host
    await host.shutdown()


async def _commission(host: Any, title: str, **values: Any) -> Any:
    values.setdefault("lanlan_name", "Lan")
    values.setdefault("source", "dispatch")
    commission, _created = await host.ledger.create(dispatch_text=title, title=title, route="task_agent", lang="en", **values)
    return commission


async def _leader_and_member(host: Any) -> tuple[Any, Any]:
    await host.space.touch_project("Budget app")
    commission = await _commission(host, "add a chart", project="Budget app")
    _commission_of_lead, lead = await host.ledger.give_session(commission.id, kind="project", name="Budget app", duty="lead")
    part = await _commission(host, "the parser", parent_id=commission.id, project="Budget app", name="scout", source="task_agent")
    _part, member = await host.ledger.give_session(part.id, kind="child", name="lead/scout", parent_id=lead.id, duty="parse")
    return lead, member


async def test_the_list_of_a_leader_is_read_from_its_session_directory(console):
    client, host = console
    lead, _member = await _leader_and_member(host)
    _three(Path(host.task_agents.session_dir_of(lead)) / TASKS_FILENAME)

    answer = await client.get(f"/console/familiars/{lead.id}/team-tasks", headers=HEADERS)

    assert answer.status_code == 200
    body = answer.json()
    assert body["success"] is True
    assert [(task["id"], task["owner"]) for task in body["tasks"]] == [("1", "scout"), ("2", ""), ("3", "inspector")]
    assert body["more"] == 0 and isinstance(body["updated_at"], float)
    unchanged = await client.get(
        f"/console/familiars/{lead.id}/team-tasks", params={"known_revision": body["revision"]}, headers=HEADERS
    )
    assert unchanged.json() == {"success": True, "revision": body["revision"], "unchanged": True}
    # Reading it started nothing.
    assert not host.task_agents.runtime_started and not host.gateway.started


async def test_a_leader_is_read_where_its_session_is_now_not_where_the_record_had_it(console, monkeypatch, tmp_path):
    import dataclasses

    client, host = console
    lead, _member = await _leader_and_member(host)
    # The data folder was moved by hand: the ledger still names the old place, the session is elsewhere now.
    recorded = tmp_path / "old-place"
    now = tmp_path / "moved" / lead.id
    _three(now / TASKS_FILENAME)
    read_session = host.ledger.get_session

    async def as_recorded(session_id: str) -> Any:
        found = await read_session(session_id)
        return dataclasses.replace(found, session_dir=str(recorded)) if found is not None and found.id == lead.id else found

    monkeypatch.setattr(host.ledger, "get_session", as_recorded)
    monkeypatch.setattr(host.task_agents, "session_dir_of", lambda session: now if session.session_dir == str(recorded) else None)

    answer = await client.get(f"/console/familiars/{lead.id}/team-tasks", headers=HEADERS)

    assert [task["id"] for task in answer.json()["tasks"]] == ["1", "2", "3"]


async def test_a_leader_whose_team_wrote_no_list_yet_has_an_empty_one(console):
    client, host = console
    lead, _member = await _leader_and_member(host)

    answer = await client.get(f"/console/familiars/{lead.id}/team-tasks", headers=HEADERS)

    assert (answer.status_code, answer.json()["tasks"], answer.json()["more"]) == (200, [], 0)


async def test_a_session_that_leads_no_team_has_no_list_though_it_keeps_tasks_of_its_own(console):
    client, host = console
    _lead, member = await _leader_and_member(host)
    # A member's own session directory may hold a list of its own: it is not its team's.
    _three(Path(host.task_agents.session_dir_of(member)) / TASKS_FILENAME)

    answer = await client.get(f"/console/familiars/{member.id}/team-tasks", headers=HEADERS)

    assert answer.status_code == 200
    assert {key: answer.json()[key] for key in NOTHING} == NOTHING


async def test_no_such_session_is_refused(console):
    client, _host = console

    missing = await client.get("/console/familiars/nobody/team-tasks", headers=HEADERS)

    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "no_familiar")


async def test_a_leader_whose_directory_cannot_be_worked_out_has_an_empty_list(console, monkeypatch):
    client, host = console
    lead, _member = await _leader_and_member(host)
    _three(Path(host.task_agents.session_dir_of(lead)) / TASKS_FILENAME)

    def unreadable(_session: Any) -> Any:
        raise OSError("the data folder is not there")

    monkeypatch.setattr(host.task_agents, "session_dir_of", unreadable)
    answer = await client.get(f"/console/familiars/{lead.id}/team-tasks", headers=HEADERS)

    assert (answer.status_code, answer.json()["tasks"]) == (200, [])
