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

"""What an agent's call that says no location is asked about (``nekopower.acp.permissions.requests_of``).

Claude Code gives the directory of a ``Grep`` in what the tool is given
(``rawInput.path``) and says no location of it. A read or a search goes by
that path as by a location it said; a write or a command never does.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp.permissions import CallFacts, requests_of
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import wait_status
from tests.unit.nekopower.test_host_session_messages import _let_go
from tests.unit.nekopower.test_host_space_wiring import _Asker, _dispatch, _host, _report, _space_root, hosts  # noqa: F401


def _asked(workdir: Path, kind: str, raw_input: Any, **more: Any) -> list[tuple[str, str | None, str]]:
    return [
        (request["category"], request.get("path"), request["default"])
        for request in requests_of(CallFacts(title="x", kind=kind, raw_input=raw_input, **more), str(workdir))
    ]


@pytest.mark.parametrize("kind", ["read", "search"])
def test_a_read_or_a_search_that_says_no_location_is_about_the_path_it_is_given(tmp_path: Path, kind: str) -> None:
    work, beside = tmp_path / "work", tmp_path / "beside"
    inside, outside = ("workdir_files", "allow"), ("outside_read", "ask")
    for given, (category, default), path in (
        (str(work / "notes"), inside, work / "notes"),
        (str(work), inside, work),
        ("notes", inside, work / "notes"),
        ("notes/../notes/a.md", inside, work / "notes" / "a.md"),
        (str(beside), outside, beside),
        # Out of it by the way back, and beside it with a name that begins the same.
        ("../beside", outside, beside),
        (str(work / ".." / "beside"), outside, beside),
        (str(tmp_path / "work-old"), outside, tmp_path / "work-old"),
    ):
        assert _asked(work, kind, {"path": given, "pattern": "x"}) == [(category, str(path), default)], given
        # Claude Code takes it by this name as well.
        assert _asked(work, kind, {"file_path": given, "pattern": "x"}) == [(category, str(path), default)], given
    # Where the call names a directory it runs in, a path from there is not known, whichever way that is written; a whole one is.
    for name in ("cwd", "workdir", "working_directory"):
        for runs in (beside, work, work / "link" / "..", "."):
            assert _asked(work, kind, {"path": "notes", name: str(runs)}) == [("outside_read", None, "ask")], (name, runs)
        assert _asked(work, kind, {"path": str(work / "notes"), name: str(beside)}) == [("workdir_files", str(work / "notes"), "allow")]
        assert _asked(work, kind, {"path": str(beside), name: str(work)}) == [("outside_read", str(beside), "ask")]


def test_a_path_back_out_of_a_link_is_let_by_only_where_it_leads_inside(tmp_path: Path) -> None:
    work, beside = tmp_path / "work", tmp_path / "beside"
    for each in (work, beside / "deep"):
        each.mkdir(parents=True)
    (work / "a.md").write_text("inside", encoding="utf-8")
    (beside / "a.md").write_text("outside", encoding="utf-8")
    link = work / "link"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(beside / "deep"), str(link))
    else:
        link.symlink_to(beside / "deep", target_is_directory=True)
    given = os.path.join("link", "..", "a.md")
    # What a program that opens it as it is given finds there differs by system.
    with open(os.path.join(work, given), encoding="utf-8") as opened:
        inside = opened.read() == "inside"
    assert _asked(work, "search", {"path": given}) == [("workdir_files", str(work / "a.md"), "allow") if inside else ("outside_read", None, "ask")]
    # Through the link it is what it leads to, on every system.
    assert _asked(work, "search", {"path": "link"}) == [("outside_read", str(link), "ask")]


@pytest.mark.parametrize("given", [
    None, {}, {"pattern": "x"}, {"path": ""}, {"path": "  "}, {"path": None}, {"path": ["notes"]}, {"path": 7}, {"path": "file:///etc/passwd"}, ["notes"],
    {"path": "notes", "file_path": "notes"}, {"path": "notes", "file_path": "/etc/passwd"}, {"file_path": ["notes"]},
], ids=str)
def test_one_that_is_given_no_path_is_asked_about_as_one_outside(tmp_path: Path, given: Any) -> None:
    for kind in ("read", "search"):
        assert _asked(tmp_path, kind, given) == [("outside_read", None, "ask")]


def test_what_it_says_it_reads_counts_before_what_it_is_given(tmp_path: Path) -> None:
    said = str(tmp_path.parent / "beside")
    assert _asked(tmp_path, "search", {"path": str(tmp_path)}, locations=[said]) == [("outside_read", said, "ask")]
    # Said to be nowhere, as Claude Code does of a search: the path it is given.
    facts = CallFacts()
    facts.merge({"kind": "search", "locations": [], "rawInput": {"path": "notes", "pattern": "x"}})
    (request,) = requests_of(facts, str(tmp_path))
    assert (request["tool"], request["category"], request["path"]) == ("grep", "workdir_files", str(tmp_path / "notes"))


@pytest.mark.parametrize("kind", ["edit", "delete", "move"])
def test_a_write_that_says_no_location_is_asked_about_as_one_outside_whatever_path_it_is_given(tmp_path: Path, kind: str) -> None:
    for given in (str(tmp_path / "a.txt"), "a.txt", str(tmp_path.parent / "a.txt")):
        assert _asked(tmp_path, kind, {"path": given}) == [("outside_write", None, "ask")]
        assert _asked(tmp_path, kind, {"file_path": given}) == [("outside_write", None, "ask")]


def test_a_call_that_runs_a_command_is_not_taken_for_one_that_reads_where_it_is_given(tmp_path: Path) -> None:
    given = {"path": str(tmp_path / "notes"), "command": "cat a.md"}
    assert _asked(tmp_path, "execute", given) == [("run_command", None, "ask")]
    # Said to read or to search, and with a command: as that, and as something read outside.
    for kind in ("read", "search"):
        assert _asked(tmp_path, kind, given) == [("outside_read", None, "ask"), ("run_command", None, "ask")]
    # Of no known kind, or a service's tool, it is asked about each time, as ever.
    assert _asked(tmp_path, "other", {"path": str(tmp_path)}) == [("other", None, "ask")]
    assert _asked(tmp_path, "search", {"path": str(tmp_path)}, name="mcp__files__search") == [("other", None, "ask")]


async def test_the_host_rules_on_a_search_by_the_path_it_is_given(hosts, tmp_path) -> None:  # noqa: F811
    from config.prompts import prompts_nekopower_sessions as words
    from config.prompts.prompts_nekopower_space import SPACE_WRITE_REFUSED

    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "one"), _report("ready", "two")]))
    await host.space.file_entry(None, title="Use uv", content="Run Python through uv.")
    other = await wait_status(host, (await _dispatch(host, "build the site")).commission_id, "done")
    mine = await wait_status(host, (await _dispatch(host, "paint the fence")).commission_id, "done")
    await _let_go(host)
    asker = _Asker("deny")
    host.permissions.set_asker(asker)
    place = await host.ledger.get_session(other.session_id)

    async def ruling(path: Path | str | None, kind: str = "search") -> list[dict[str, Any]]:
        facts = CallFacts(title="Grep", name="Grep", kind=kind, raw_input={"pattern": "uv", **({"path": str(path)} if path else {})})
        return [await host.task_agents._cb_permission(mine.session_id, request) for request in requests_of(facts, str(mine.workdir))]

    # Its own folder, the notes task agents share, and what another session worked on: nobody is asked.
    for path in (mine.workdir, _space_root(tmp_path), place.workdir):
        assert [ruled["allow"] for ruled in await ruling(path)] == [True], path
    # The record of another session is not searched, and nobody is asked about that either.
    journal = Path(place.session_dir) / "journal"
    journal.mkdir(parents=True, exist_ok=True)
    assert await ruling(journal) == [{"allow": False, "reason": words.SESSION_RECORD_SEARCH_REFUSED}]
    assert asker.asked == []
    # Elsewhere the user is asked, and told where; with no path they are asked as before.
    assert [ruled["allow"] for path in (tmp_path / "elsewhere", None) for ruled in await ruling(path)] == [False, False]
    assert [(ask.category, (ask.detail or {}).get("path")) for ask in asker.asked] == [
        ("outside_read", str(tmp_path / "elsewhere")), ("outside_read", None),
    ]
    # A write there is no less asked about for the path it is given; one that says where it writes is refused as before.
    asker.asked.clear()
    assert [ruled["allow"] for ruled in await ruling(_space_root(tmp_path), "edit")] == [False]
    assert [ask.category for ask in asker.asked] == ["outside_write"]
    said = requests_of(CallFacts(title="Edit", kind="edit", locations=[str(_space_root(tmp_path) / "MEMORY.md")]), str(mine.workdir))
    assert [await host.task_agents._cb_permission(mine.session_id, request) for request in said] == [{"allow": False, "reason": SPACE_WRITE_REFUSED}]
