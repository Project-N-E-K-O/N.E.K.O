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

"""Task agents that change files side by side, and a leader's team (``tree_work.py``).

A member added beside the one that works in a project's directory has a git
worktree made for each commission and does not wait for the other; what it
changed is merged into the project's directory when it is done, once whoever
works there is between two steps; what clashes goes back to it a few times,
and past that the user decides. A leader starts a team for one commission
and keeps it. Most of this is told with a stand-in for the worktrees (a
directory each, landed by copying), so that what a merge comes to can be
said by the test; the last tests run git itself.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import types
import uuid
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.prompts import prompts_nekopower_brain as brain_texts
from nekopower.host.board import STATES
from nekopower.host.service import ProjectBusy
from nekopower.host.worktrees import (
    FileChange,
    MergeResult,
    Probe,
    ReconcileReport,
    Worktree,
    WorktreeError,
    WorktreeUnavailable,
)
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    allow_leaders,
    fake_model,
    make_host,
    outbox,
    scripted_runtime,
    scripts_by_commission,
    wait_until,
)
from tests.unit.nekopower.host_fakes import wait_status as _wait_status

pytestmark = pytest.mark.unit



async def wait_status(host: Any, commission_id: str, *statuses: str, timeout: float = 15.0) -> Any:
    """Wait until a commission has one of ``statuses``; for one that is done, until what landed it is through as well.

    A commission worked on in a worktree is done a moment before the
    worktree is removed: a test that looks at both waits for both.
    """
    commission = await _wait_status(host, commission_id, *statuses, timeout=timeout)
    if commission.status == "done":
        landings = host.task_agents._landings
        await wait_until(
            lambda: commission_id not in landings or landings[commission_id].done(), timeout=timeout,
            what="what landed its changes being through",
        )
    return commission


FIRST = "fix the header of the shop site"
SECOND = "repair the broken links in the footer on every page of the shop site"
# What the title of an inspector's commission begins with: its script is told by it (it
# comes before what it quotes of the commission it checks).
CHECK = "Check: "


@pytest.fixture(autouse=True)
def _one_after_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("config.nekopower_settings.TASK_AGENT_FORK_CONTINUE_ENABLED", False)
    monkeypatch.setattr("config.nekopower_settings.TASK_AGENT_REVIEW_ENABLED", False)
    # The shortest way to a project with a leader (``test_host_families.py``).
    monkeypatch.setattr(settings, "LEADER_IN_GIT_REPOSITORIES", True)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


class FakeTrees:
    """Stands in for ``WorktreeManager``: a worktree is a directory, and landing copies its files into the project's."""

    def __init__(self) -> None:
        self.unusable: str | None = None
        self.fail_create: Exception | None = None
        # Which makings fail so, counted from one; every one when none is named.
        self.fail_creates: set[int] = set()
        self.creates = 0
        # Set once a worktree is being made, which waits for ``create_gate`` when there is one.
        self.creating = asyncio.Event()
        self.create_gate: asyncio.Event | None = None
        # Whether a worktree that is there cannot be opened this moment (git does not answer).
        self.fail_open = False
        # Set once a worktree is being opened, which waits for ``open_gate`` when there is one.
        self.opening = asyncio.Event()
        self.open_gate: asyncio.Event | None = None
        # What the next merges come to; one that is not said copies the files and says ``landed``.
        self.results: list[Any] = []
        self.gate: asyncio.Event | None = None
        self.merging = asyncio.Event()
        self.made: list[Path] = []
        self.merged: list[str] = []
        self.prepared: list[str] = []
        self.removed: list[str] = []
        self.left_over: list[Path] = []
        self.reconciled: list[str] = []
        # What removing a worktree fails with (a file of it is in use), while it is set.
        self.fail_remove: Exception | None = None
        # What putting a clash into a worktree fails with, while it is set.
        self.fail_prepare: Exception | None = None
        # Set once a worktree is looked at for changes, which waits for ``changes_gate`` when there is one.
        self.checking = asyncio.Event()
        self.changes_gate: asyncio.Event | None = None

    async def probe(self, directory: Any) -> Probe:
        if self.unusable is not None:
            return Probe(self.unusable, f"{directory} will not do")
        return Probe(None, "", Path(directory), "")

    async def create(self, project_dir: Any, path: Any, start: Any = None) -> Worktree:
        del start
        self.creates += 1
        mine = self.creates
        self.creating.set()
        if self.create_gate is not None:
            await self.create_gate.wait()
        if self.fail_create is not None and (not self.fail_creates or mine in self.fail_creates):
            raise self.fail_create
        Path(path).mkdir(parents=True)
        self.made.append(Path(path))
        return Worktree(Path(path).name, Path(project_dir), Path(path), "", "start", uuid.uuid4().hex)

    async def open(self, project_dir: Any, path: Any) -> Worktree:
        if not Path(path).is_dir():
            raise WorktreeError(f"{path} is not a worktree")
        self.opening.set()
        if self.open_gate is not None:
            await self.open_gate.wait()
        if self.fail_open:
            raise WorktreeError("git did not answer")
        return Worktree(Path(path).name, Path(project_dir), Path(path), "", "start", "")

    async def has_changes(self, worktree: Worktree) -> bool:
        self.checking.set()
        if self.changes_gate is not None:
            await self.changes_gate.wait()
        return worktree.path.is_dir() and any(worktree.path.iterdir())

    async def merge_back(self, worktree: Worktree, landing: Any = None) -> MergeResult:
        del landing
        self.merged.append(worktree.id)
        self.merging.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.results:
            result = self.results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        files = []
        for file in sorted(worktree.path.rglob("*")):
            if file.is_file():
                name = file.relative_to(worktree.path)
                target = worktree.repo_root / name
                status = "modified" if target.exists() else "added"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)
                files.append(FileChange(name.as_posix(), status, 1, 0))
        if not files:
            return MergeResult("unchanged")
        return MergeResult("landed", files=tuple(files), lines_added=len(files))

    async def prepare_conflicts(self, worktree: Worktree, conflict: MergeResult) -> Worktree:
        assert conflict.status == "conflict"
        if self.fail_prepare is not None:
            raise self.fail_prepare
        self.prepared.append(worktree.id)
        return dataclasses.replace(worktree, start="start-2")

    async def remove(self, worktree: Worktree) -> None:
        if self.fail_remove is not None:
            raise self.fail_remove
        shutil.rmtree(worktree.path, ignore_errors=True)
        self.removed.append(worktree.id)

    async def reconcile(self, project_dir: Any, base_dir: Any, known: Any) -> ReconcileReport:
        self.reconciled.append(str(project_dir))
        report = ReconcileReport()
        report.kept.extend(path for path in self.left_over if path.name not in set(known))
        return report


def _host(hosts: list[Any], tmp_path: Path, pick: Any, **kwargs: Any) -> tuple[Any, FakeTrees]:
    """A host with no plugins whose worktrees are stand-ins; a project is in a git repository when a test says so."""
    pick = pick if callable(pick) else (lambda spec, llm=pick: llm)
    kwargs.setdefault("task_agent_model", fake_model)
    kwargs.setdefault("decision_llm", FakeDecisionLLM())
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(pick), **kwargs)
    trees = FakeTrees()
    host.task_agents.worktrees = trees
    host.task_agents.families._worktrees = trees

    async def nowhere(_directory: str) -> bool:
        return False

    host.task_agents.families._probe = nowhere
    # (Asked of the user first, who says yes here: no rule makes a leader by itself.)
    allow_leaders(host)
    hosts.append(host)
    return host, trees


async def _shop(hosts: list[Any], tmp_path: Path, pick: Any, allow: bool = True) -> tuple[Any, FakeTrees, Path]:
    """A host with the project "Shop site", which gets a leader with its first commission."""
    host, trees = _host(hosts, tmp_path, pick)
    workdir = tmp_path / "Shop site-files"
    workdir.mkdir()
    await host.space.touch_project("Shop site", workdir=str(workdir))

    async def probe(directory: str) -> bool:
        return directory == str(workdir)

    host.task_agents.families._probe = probe
    if allow:
        await host.permission_store.set_mode("open_session", "allow")
    return host, trees, workdir


async def _dispatch(host: Any, text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "en")
    receipt = await host.dispatch(text, **kwargs)
    await host.brain.settle()
    return receipt


def _report(summary: str = "done", status: str = "ready") -> list[Any]:
    return [call("report", {"status": status, "summary": summary}), finish("tool_calls")]


def _write(name: str, content: str = "x") -> list[Any]:
    return [call("write", {"file_path": name, "content": content}), finish("tool_calls")]


def _hand_over(**arguments: Any) -> list[list[Any]]:
    arguments.setdefault("description", "does the work")
    arguments.setdefault("brief", "Do what the commission says.")
    return [[call("hand_over", arguments), finish("tool_calls")], [say("handed over"), finish("stop")]]


def _by_role(leader: Any, members: Any) -> Any:
    by_commission = scripts_by_commission(members) if isinstance(members, dict) else None

    def pick(spec: Any) -> Any:
        if "hand_over" not in spec.disabled_tools:
            return leader
        return by_commission(spec) if by_commission is not None else members

    return pick


async def _events(host: Any, commission_id: str, kind: str) -> list[dict[str, Any]]:
    return [event.payload for event in await host.ledger.events(commission_id) if event.type == kind]


async def _session_of(host: Any, commission_id: str) -> Any:
    commission = await host.ledger.get(commission_id)
    return await host.ledger.get_session(commission.session_id)


def _said_to(llm: ScriptedLLM) -> str:
    """Everything a session's model was sent that is not its system prompt, as one text."""
    return json.dumps([message for request in llm.requests for message in request if message.get("role") != "system"])


def _gave_way(manager: Any) -> list[str]:
    """Record the worktrees whose landing gives way to more that was said (``_at_work_again``), from here on."""
    gave_way: list[str] = []
    at_work_again = manager._at_work_again

    async def recorded(row: Any) -> str:
        result = await at_work_again(row)
        gave_way.append(row.id)
        return result

    manager._at_work_again = recorded
    return gave_way


def _waiting_for_its_end(manager: Any) -> list[str]:
    """Record the commissions someone has come to wait for a landing to have put down as done, from here on."""
    waiting: list[str] = []
    written = manager._landing_end_written

    async def recorded(commission_id: str) -> None:
        if commission_id in manager._landing_ends:
            waiting.append(commission_id)
        await written(commission_id)

    manager._landing_end_written = recorded
    return waiting


async def _two_members(
    hosts: list[Any], tmp_path: Path, second: list[list[Any]], first: Any = None, **more: Any
) -> tuple[Any, FakeTrees, Path, Any, Any, dict[str, ScriptedLLM]]:
    """The shop with a member at work in its directory, and a second commission handed to a new member beside it.

    The first member's first request waits until ``host.release`` is
    set, and then reports; ``first``, given what waits so, returns
    another script for it. The second one's script is ``second``.
    """
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer")])
    members = {
        "the header": ScriptedLLM(first(wait) if first is not None else [[wait, *_report("header fixed")]]),
        "broken links": ScriptedLLM(second),
        **more,
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    host.release = release
    one = await _dispatch(host, FIRST)
    await wait_until(lambda: len(members["the header"].requests) >= 1, what="the first member being at work")
    two = await _dispatch(host, SECOND)
    return host, trees, workdir, one, two, members


# ---------------------------------------------------------------------------
# Who works in a worktree
# ---------------------------------------------------------------------------


async def test_a_member_added_beside_the_first_works_in_a_worktree_and_does_not_wait(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired")]
    )

    # At work at once, beside the first one: nothing waits.
    await wait_until(lambda: len(members["broken links"].requests) >= 2, what="the second member having written")
    assert host.task_agents.queued == []
    first, second = await _session_of(host, one.commission_id), await _session_of(host, two.commission_id)
    assert (first.seat, second.seat) == ("", "tree")
    (tree,) = await host.ledger.trees()
    assert (tree.commission_id, tree.session_id, tree.project, tree.project_dir) == (
        two.commission_id, second.id, "Shop site", str(workdir),
    )
    assert tree.id == two.commission_id[:12] and Path(tree.path) == host.paths.worktree_dir(tree.id)
    assert (Path(tree.workdir) / "links.txt").read_text() == "repaired" and not (workdir / "links.txt").exists()
    # The commission works there; its session keeps the project's directory as where it works.
    assert (await host.ledger.get(two.commission_id)).workdir == tree.workdir
    assert second.workdir == str(workdir) and (await _session_of(host, two.commission_id)).workdir == str(workdir)
    (made,) = await _events(host, two.commission_id, "tree_made")
    assert (made["tree"], made["path"]) == (tree.id, tree.path)
    # It was told where it works, and what is not there.
    told = _said_to(members["broken links"])
    assert "git worktree" in told and json.dumps(tree.workdir)[1:-1] in told and json.dumps(str(workdir))[1:-1] in told
    # Only the first one writes in the project's directory.
    assert host.task_agents._writes_in == {first.id: ("Shop site", first.id)}

    # It said it is done while the first one is in the middle of a step: landed once that one is through.
    await wait_until(lambda: two.commission_id in host.task_agents._dones, what="the second one saying it is done")
    assert trees.merged == [] and (await host.ledger.get(two.commission_id)).status == "working"
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")
    await wait_status(host, one.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "repaired"
    assert await host.ledger.trees() == [] and trees.removed == [tree.id] and not Path(tree.path).exists()
    (landed,) = await _events(host, two.commission_id, "landed")
    assert landed["files"] == [{"path": "links.txt", "status": "added", "added": 1, "deleted": 0}]
    assert (landed["more"], landed["lines_added"], landed["outside"]) == (0, 1, [])
    assert done.result_summary.startswith("links repaired") and "Merged into the project's directory" in done.result_summary
    assert "links.txt (new)" in done.result_summary


async def test_where_no_worktree_can_be_made_a_member_waits_its_turn_as_it_always_did(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer")])
    members = {
        "the header": ScriptedLLM([[wait, *_report("header fixed")]]),
        "broken links": ScriptedLLM([_write("links.txt"), _report("links repaired")]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    trees.unusable = "not_a_repository"

    one = await _dispatch(host, FIRST)
    await wait_until(lambda: len(members["the header"].requests) == 1, what="the first member being at work")
    two = await _dispatch(host, SECOND)
    await wait_until(lambda: host.task_agents.queued == [two.commission_id], what="the second one waiting")
    assert (await _session_of(host, two.commission_id)).seat == "tree"
    assert members["broken links"].requests == [] and trees.made == []

    release.set()
    await wait_status(host, one.commission_id, "done")
    done = await wait_status(host, two.commission_id, "done")
    # It worked in the project's directory itself, and nothing was landed.
    assert done.workdir == str(workdir) and (workdir / "links.txt").exists()
    assert trees.merged == [] and await host.ledger.trees() == []
    (why,) = await _events(host, two.commission_id, "tree_not_made")
    assert why["reason"] == "not_a_repository"
    assert done.result_summary == "links repaired"


async def test_a_member_whose_worktree_cannot_be_made_as_it_starts_takes_its_turn_in_the_directory(hosts, tmp_path):
    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer")])
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    hold = asyncio.Event()

    async def until_looked() -> None:
        await hold.wait()

    elsewhere = asyncio.Event()

    async def in_another_project() -> None:
        await elsewhere.wait()

    members = {
        "the header": ScriptedLLM([[wait, *_report("header fixed")]]),
        "broken links": ScriptedLLM([_write("links.txt"), [until_looked, *_report("links repaired")]]),
        "photo album": ScriptedLLM([[in_another_project, *_report("sorted")]]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    photos = tmp_path / "photos"
    photos.mkdir()
    await host.space.touch_project("Photo album", workdir=str(photos))
    # One that writes in another project is at work all the while: nobody of this project waits for it.
    other = await _dispatch(host, "sort the photos of the photo album by date")
    await wait_until(lambda: len(members["photo album"].requests) == 1, what="the other project's member being at work")
    # It looks as if one could be made, and the disk turns out to be full.
    trees.fail_create = WorktreeUnavailable("disk_space", "1 bytes free, 2 needed")

    one = await _dispatch(host, FIRST)
    await wait_until(lambda: len(members["the header"].requests) == 1, what="the first member being at work")
    two = await _dispatch(host, SECOND)

    async def not_made() -> list[dict[str, Any]]:
        return await _events(host, two.commission_id, "tree_not_made")

    await wait_until(not_made, what="the worktree not being made")
    (why,) = await not_made()
    assert (why["reason"], why["detail"]) == ("disk_space", "1 bytes free, 2 needed")
    # It had taken its place beside the other, and waits there for the one at work in the directory:
    # held to its turn from here on, as one that writes there.
    second = await _session_of(host, two.commission_id)
    assert host.task_agents._writes_in.get(second.id) == ("Shop site", second.id)
    await asyncio.sleep(0.5)
    assert members["broken links"].requests == [] and (await host.ledger.get(two.commission_id)).status == "queued"

    release.set()
    await wait_status(host, one.commission_id, "done")
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second one being at work")
    # At work in the directory now, it is still one that writes there: others wait for it.
    assert host.task_agents._writes_in.get(second.id) == ("Shop site", second.id)
    hold.set()
    done = await wait_status(host, two.commission_id, "done")
    assert done.workdir == str(workdir) and (workdir / "links.txt").exists() and trees.merged == []
    assert await host.ledger.trees() == []
    assert (await host.ledger.get(other.commission_id)).status == "working"
    elsewhere.set()
    await wait_status(host, other.commission_id, "done")


async def test_a_project_has_no_more_worktrees_than_it_may(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WORKTREES_PER_PROJECT", 0)
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt"), _report("links repaired")]
    )
    await wait_until(lambda: host.task_agents.queued == [two.commission_id], what="the second one waiting")
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    assert trees.made == [] and (workdir / "links.txt").exists()
    assert (await _events(host, two.commission_id, "tree_not_made"))[0]["reason"] == "too_many"


async def test_a_member_in_a_worktree_writes_there_and_not_in_its_projects_directory(hosts, tmp_path):
    # (Where the project's directory will be: known before anybody is at work.)
    there = tmp_path / "Shop site-files"
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        [_write(str(there / "links.txt"), "straight into the project"), _write("links.txt", "in my own"), _report("links repaired")],
    )
    assert workdir == there
    host.release.set()
    await wait_status(host, two.commission_id, "done")

    refused = _said_to(members["broken links"])
    assert "which you only read" in refused and "write the file at the same place below your own directory" in refused
    # What it wrote in its own directory is what landed.
    assert (workdir / "links.txt").read_text() == "in my own"


async def test_nobody_writes_in_the_worktree_of_another_and_what_is_there_is_read_without_asking(hosts, tmp_path):
    kept: dict[str, Any] = {}

    def into_the_other() -> list[Any]:
        return _write(str(kept["tree"] / "links.txt"), "mine now")

    def read_the_other() -> list[Any]:
        return [call("read", {"file_path": str(kept["tree"] / "links.txt")}), finish("tool_calls")]

    looked = asyncio.Event()

    async def until_looked() -> None:
        await looked.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), [until_looked, *_report("links repaired")]],
        first=lambda wait: [
            [wait, call("glob", {"pattern": "*.html"}), finish("tool_calls")], into_the_other, read_the_other,
            _report("header fixed"),
        ],
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second member having written")
    kept["tree"] = host.paths.worktree_dir(two.commission_id[:12])
    # Reading outside the working directory is asked about by default: not what another task agent left.
    assert await host.permission_store.mode("outside_read") != "allow"
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    looked.set()
    await wait_status(host, two.commission_id, "done")

    told = _said_to(members["the header"])
    assert "in the directory another task agent works in" in told
    assert "repaired" in told and "mine now" not in (workdir / "links.txt").read_text()
    events = await host.ledger.events(one.commission_id)
    assert [event for event in events if event.type == "status" and event.payload.get("to") == "waiting_user"] == []


async def test_a_task_agent_a_member_in_a_worktree_starts_works_there_with_it(hosts, tmp_path):
    there = tmp_path / "Shop site-files"
    helper = ScriptedLLM([
        _write(str(there / "styles.css"), "straight into the project"), _write("styles.css", "tidy"), _report("styles tidied"),
    ])
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            [call("subagent", {"description": "styles", "prompt": "Tidy the stylesheet. PART-STYLES"}), finish("tool_calls")],
            [say("waiting for it"), finish("stop")],
            _report("links repaired"),
        ],
        **{"PART-STYLES": helper},
    )
    assert workdir == there
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")

    (child,) = await host.ledger.select(parent_id=two.commission_id)
    # In the worktree of the member that started it: no other is made, and it does not write in the project either.
    assert child.workdir == str(host.paths.worktree_dir(two.commission_id[:12])) and len(trees.made) == 1
    assert "which you only read" in _said_to(helper)
    assert (workdir / "styles.css").read_text() == "tidy" and "styles.css (new)" in done.result_summary
    # Neither of the two was held to the turn of whoever writes in the project's directory.
    assert await _events(host, child.id, "queued") == []


async def test_a_commission_whose_worktree_is_gone_when_it_is_taken_up_again_gets_another(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"), _write("more.txt"), _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    # Somebody removed its directory by hand, and the host was started anew since.
    shutil.rmtree(tree.path)
    host.task_agents._tree_handles.clear()

    assert await host.tell(two.commission_id, "every page")
    done = await wait_status(host, two.commission_id, "done")

    assert await _events(host, two.commission_id, "tree_lost") == [{"tree": tree.id, "path": tree.path}]
    assert len(trees.made) == 2 and (workdir / "more.txt").exists() and not (workdir / "links.txt").exists()
    assert done.result_summary.startswith("all of them") and await host.ledger.trees() == []


@pytest.mark.parametrize("said", ["before that is looked at again", "as that is looked at again"])
@pytest.mark.parametrize("changed", [True, False], ids=["having changed files", "having changed none"])
async def test_one_that_goes_on_while_it_cannot_be_put_down_as_stuck_on_its_account_has_what_it_changes_landed(
    hosts, tmp_path, monkeypatch, changed, said,
):
    """It said that it is stuck, and let go of its worktree with that, before its account ran out in the same run."""
    begins = asyncio.Event()
    host, _trees, workdir, _one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            *([_write("links.txt", "half")] if changed else []), [begins.wait, *_report("which pages?", status="blocked")],
            _write("more.txt"), _report("all of them"),
        ],
    )
    agents, cid, saying, tried = host.task_agents, two.commission_id, [], []
    on_ended, writes, collects = agents._on_ended, agents._reporter.transition, agents._collect_report_media_artifacts

    async def ran_out(session: Any, event: dict[str, Any]) -> None:
        if session.commission_id == cid and event.get("reason") == "completed" and not tried and not saying:
            session.runtime_name = "builtin"
            event.update(reason="error", error="out of credit", code="account_quota")
        await on_ended(session, event)

    async def says() -> None:
        saying.append(None)
        saying[0] = await host.tell(cid, "every page")

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if commission_id == cid and status == "blocked" and values.get("reason") == "out of credit" and len(tried) < 3:
            tried.append(status)
            if len(tried) == 3 and said.startswith("before"):
                await says()
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def collecting(commission: Any, *args: Any, **more: Any) -> Any:
        if len(tried) == 3 and not saying:
            await says()
        return await collects(commission, *args, **more)

    monkeypatch.setattr(settings, "REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr(settings, "OUTBOX_RETRY_BASE_SECONDS", 0.05)
    monkeypatch.setattr(agents, "_on_ended", ran_out)
    monkeypatch.setattr(agents._reporter, "transition", writing)
    monkeypatch.setattr(agents, "_collect_report_media_artifacts", collecting)
    host.release.set()
    begins.set()

    done = await wait_status(host, cid, "done")
    assert (len(tried), saying) == (3, [True]) and done.result_summary.startswith("all of them")
    assert "every page" in _said_to(members["broken links"])
    # Not only said to be done.
    assert ((workdir / "more.txt").exists(), (workdir / "links.txt").exists()) == (True, changed)
    assert await host.ledger.trees() == []


# ---------------------------------------------------------------------------
# Landing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool",
    [("glob", {"pattern": "*.html"}), ("more_tools", {"tool": "list_agents", "arguments": {}})],
    ids=["a file tool", "a tool nobody rules on"],
)
async def test_a_landing_waits_until_whoever_works_in_the_directory_is_between_two_steps(hosts, tmp_path, tool):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), _report("links repaired")],
        # (Its first request: it is in the middle of a step until it is let go on, and then uses a tool:
        # one the host rules on, or one it is not asked about, which is held before the next request.)
        first=lambda wait: [
            [wait, call(*tool), finish("tool_calls")], [say("going on"), finish("stop")],
        ],
    )
    trees.gate = asyncio.Event()
    await wait_until(lambda: two.commission_id in host.task_agents._dones, what="the second one saying it is done")
    await asyncio.sleep(0.4)
    # In the middle of the first one's step nothing is merged.
    assert trees.merged == [] and len(members["the header"].requests) == 1

    host.release.set()
    await asyncio.wait_for(trees.merging.wait(), 10)
    # The merge is under way, and the first one is held before its next request.
    await asyncio.sleep(0.4)
    assert len(members["the header"].requests) == 1
    cards = {card["id"]: card for card in (await host.board())["projects"][0]["members"]}
    landing = cards[(await _session_of(host, two.commission_id)).id]
    assert (landing["state"], landing["tree"]["state"], landing["commission"]["status"]) == ("landing", "landing", "working")
    # What this process made is not taken for something an earlier one left.
    assert await host.task_agents.reconcile_trees() == {"removed": [], "kept": []}
    trees.gate.set()
    await wait_status(host, two.commission_id, "done")
    await wait_status(host, one.commission_id, "done")
    # It went on then, and was told what was merged into the directory it works in.
    told = _said_to(members["the header"])
    assert len(members["the header"].requests) >= 2
    assert "merged its changes into the directory you work in" in told and "links.txt (new)" in told
    assert await _events(host, one.commission_id, "told_of_landing")


async def test_what_clashes_goes_back_to_the_task_agent_and_lands_once_it_is_merged(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "mine"), _report("links repaired"), _write("links.txt", "both"), _report("merged")],
    )
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")

    assert trees.merged == [two.commission_id[:12]] * 2 and trees.prepared == [two.commission_id[:12]]
    (clash,) = await _events(host, two.commission_id, "landing_conflict")
    assert (clash["conflicts"], clash["round"]) == (["links.txt"], 1)
    told = _said_to(members["broken links"])
    assert "these files clash with what is there by now: links.txt" in told and "try 1 of 3" in told
    assert "it is not the user's words" in told
    assert (workdir / "links.txt").read_text() == "both" and done.result_summary.startswith("merged")
    assert await host.ledger.trees() == []


async def _not_landed(hosts: list[Any], tmp_path: Path, results: list[Any], turns: int = 1) -> tuple[Any, ...]:
    """The shop with a second member whose changes are not landed: every merge comes to what ``results`` say."""
    script: list[list[Any]] = [_write("links.txt", "mine")]
    for _turn in range(turns):
        script.append(_report("links repaired"))
    host, trees, workdir, one, two, members = await _two_members(hosts, tmp_path, second=script)
    trees.results = list(results)
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    stuck = await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: host.task_agents._held_by == {}, what="every session being let go")
    return host, trees, workdir, two, members, stuck


async def test_after_three_tries_the_changes_stay_in_the_worktree_and_the_user_decides(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt", "footer.html"))
    host, trees, workdir, two, members, stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)

    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason, tree.rounds, tree.conflicts) == ("unlanded", "conflict", 3, ("links.txt", "footer.html"))
    assert len(trees.merged) == 4 and len(trees.prepared) == 3 and trees.removed == []
    assert [item["round"] for item in await _events(host, two.commission_id, "landing_conflict")] == [1, 2, 3]
    (left,) = await _events(host, two.commission_id, "not_landed")
    assert (left["reason"], left["conflicts"], left["rounds"], left["path"]) == (
        "conflict", ["links.txt", "footer.html"], 3, tree.workdir,
    )
    # Nothing of it is in the project, and the commission says why, and where the changes are.
    assert not (workdir / "links.txt").exists() and (Path(tree.workdir) / "links.txt").exists()
    assert stuck.status_reason == "what it changed was not landed in its project's directory"
    assert "3 tries at merging did not settle it" in stuck.result_summary and tree.workdir in stuck.result_summary
    # Its session is let go, and its project is in the middle of something until the user decided.
    assert await host._project_busy("Shop site") == "tree_not_landed"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with pytest.raises(ProjectBusy, match="tree_not_landed"):
        await host.set_project_workdir("Shop site", str(elsewhere))
    # Nor is it put away meanwhile, and that says why as well.
    with pytest.raises(ProjectBusy, match="tree_not_landed"):
        await host.archive_project("Shop site")
    listed = await host.worktrees(project="Shop site")
    assert [(item["id"], item["state"], item["title"]) for item in listed] == [(tree.id, "unlanded", stuck.title)]
    # What this process made is not gone through as something an earlier one left.
    assert await host.task_agents.reconcile_trees() == {"removed": [], "kept": []}
    # Frontend locales carry every treeNotLanded key in all 8 languages without legacy branding.
    locales_dir = Path(__file__).resolve().parents[3] / "static" / "locales"
    expected_keys = frozenset(brain_texts.TREE_NOT_LANDED_FALLBACK_EN)
    for lang in ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"):
        bundle = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        words = bundle["agent"]["hudNotice"]["treeNotLanded"]
        assert frozenset(words) == expected_keys, lang
        assert "猫爪" not in json.dumps(words, ensure_ascii=False), lang


async def test_the_user_has_a_worktree_landed_once_more_and_its_commission_is_done(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()

    answer = await host.land_worktree(tree.id)

    assert answer["status"] == "landed" and answer["files"][0]["path"] == "links.txt"
    assert (workdir / "links.txt").read_text() == "mine" and await host.ledger.trees() == []
    done = await wait_status(host, two.commission_id, "done")
    assert "merge the changes into the project's directory after all" in done.result_summary
    assert [item.get("by") for item in await _events(host, two.commission_id, "landed")] == ["user"]
    assert await host._project_busy("Shop site") is None
    with pytest.raises(LookupError):
        await host.land_worktree(tree.id)


async def test_tried_again_at_the_users_word_what_clashes_goes_back_to_the_task_agent_counted_anew(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    members["broken links"].turns.extend([[wait, *_write("links.txt", "both")], _report("merged by hand")])
    trees.results = [clash]

    answer = await host.land_worktree(tree.id)

    assert (answer["status"], answer["resolving"], answer["conflicts"]) == ("conflict", True, ["links.txt"])
    await wait_status(host, two.commission_id, "working")
    await wait_until(lambda: two.commission_id in host.task_agents._tree_of, what="it being back in its worktree")
    card = {item["id"]: item for item in (await host.board())["projects"][0]["members"]}[tree.session_id]
    assert (card["state"], card["tree"]["state"], card["tree"]["rounds"]) == ("resolving", "resolving", 1)
    hold.set()
    done = await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "both" and done.result_summary.startswith("merged by hand")
    told = _said_to(members["broken links"])
    assert "The user asked for the changes of this commission to be merged" in told
    # Counted from the first again: this was try 1, not a fourth.
    assert [item["round"] for item in await _events(host, two.commission_id, "landing_conflict")] == [1, 2, 3, 1]
    assert await host.ledger.trees() == []


async def test_the_user_discards_a_worktree_or_sees_to_it_personally(hosts, tmp_path):
    failed = MergeResult("failed", detail="links.txt could not be written", left_changed=("a.txt",), kept_copies="C:/kept")
    host, trees, workdir, two, _members, stuck = await _not_landed(hosts, tmp_path, [failed])
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "failed")
    (left,) = await _events(host, two.commission_id, "not_landed")
    assert (left["detail"], left["left_changed"], left["kept_copies"]) == ("links.txt could not be written", ["a.txt"], "C:/kept")
    assert "could not be written (links.txt could not be written)" in stuck.result_summary and "C:/kept" in stuck.result_summary

    # Left to the user: it stays, reminds of nothing, and does not keep the project where it is.
    kept = await host.keep_worktree(tree.id)
    assert kept["state"] == "kept" and Path(tree.path).is_dir()
    assert await host._project_busy("Shop site") is None
    assert await _events(host, two.commission_id, "tree_kept")
    with pytest.raises(ValueError, match="at_work"):
        await host.keep_worktree(tree.id)

    # Discarded after all: gone with what it held, and its commission is put down as stopped.
    assert await host.discard_worktree(tree.id) == {"removed": True}
    assert await host.ledger.trees() == [] and not Path(tree.path).exists() and trees.removed == [tree.id]
    assert (await host.ledger.get(two.commission_id)).status == "cancelled"
    assert await _events(host, two.commission_id, "tree_discarded")
    assert not (workdir / "links.txt").exists()


async def test_a_merge_that_raises_leaves_the_changes_for_the_user(hosts, tmp_path):
    host, trees, _workdir, two, _members, stuck = await _not_landed(hosts, tmp_path, [WorktreeError("git went away")])
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "failed") and "git went away" in stuck.result_summary


async def test_asked_first_nothing_lands_until_the_user_says_so(hosts, tmp_path):
    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer")])
    members = {
        "the header": ScriptedLLM([_report("header fixed")]),
        "broken links": ScriptedLLM([_write("links.txt", "repaired"), _report("links repaired")]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    # (With how many worktrees a project may have, which is no setting of the user's: for a page to say so.)
    most = settings.WORKTREES_PER_PROJECT
    assert await host.landing_settings() == {
        "mode": "auto", "inspect": False, "beside": "ask", "worktrees_per_project": most,
    }
    assert await host.set_landing_settings(mode="ask") == {
        "mode": "ask", "inspect": False, "beside": "ask", "worktrees_per_project": most,
    }
    for wrong, code in (({"mode": "later"}, "bad_mode"), ({"inspect": "yes"}, "bad_inspect")):
        with pytest.raises(ValueError, match=code):
            await host.set_landing_settings(**wrong)

    await wait_status(host, (await _dispatch(host, FIRST)).commission_id, "done")
    two = await _dispatch(host, SECOND)
    held = await wait_status(host, two.commission_id, "blocked")

    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("held", "ask") and trees.merged == []
    assert not (workdir / "links.txt").exists()
    assert await _events(host, two.commission_id, "landing_held") and not await _events(host, two.commission_id, "not_landed")
    assert held.result_summary.startswith("links repaired")
    assert "nothing is merged into the project's directory before the user says so" in held.result_summary
    await wait_until(lambda: host.task_agents._held_by == {}, what="every session being let go")
    cards = {card["id"]: card for card in (await host.board())["projects"][0]["members"]}
    assert (cards[tree.session_id]["state"], cards[tree.session_id]["tree"]["state"]) == ("held", "held")

    assert (await host.land_worktree(tree.id))["status"] == "landed"
    assert (workdir / "links.txt").read_text() == "repaired"
    assert (await wait_status(host, two.commission_id, "done")).status == "done"
    # The setting is kept in a file next to the ledger.
    assert json.loads(host.paths.landing_json().read_text(encoding="utf-8"))["mode"] == "ask"


@pytest.mark.parametrize("changed", [True, False])
async def test_a_task_agent_stopped_at_work_leaves_what_it_changed_for_the_user(hosts, tmp_path, changed):
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    script = [_write("links.txt", "half")] if changed else []
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[*script, [wait, *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == len(script) + 1, what="the second one at work")

    assert await host.abort(two.commission_id)
    await wait_until(lambda: two.commission_id not in host.task_agents._tree_of, what="its worktree being seen to")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="that being through")
    if changed:
        (tree,) = await host.ledger.trees()
        assert (tree.state, tree.reason) == ("unlanded", "stopped") and Path(tree.path).is_dir()
        assert (await _events(host, two.commission_id, "not_landed"))[0]["reason"] == "stopped"
    else:
        assert await host.ledger.trees() == [] and len(trees.removed) == 1
    assert trees.merged == [] and not (workdir / "links.txt").exists()
    hold.set()
    host.release.set()


async def test_a_commission_taken_up_again_goes_on_in_the_worktree_it_left(hosts, tmp_path):
    more = asyncio.Event()

    async def wait() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"),
                [wait, *_write("more.txt")], _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "stopped")

    assert await host.tell(two.commission_id, "every page")
    await wait_until(lambda: len(members["broken links"].requests) == 3, what="it being at work again")
    # At work in it again, and on record so: no longer the user's to decide on.
    again = await host.ledger.get_tree(tree.id)
    assert (again.state, again.reason, again.session_id) == ("active", "", tree.session_id)
    with pytest.raises(ValueError, match="at_work"):
        await host.land_worktree(tree.id)
    more.set()
    done = await wait_status(host, two.commission_id, "done")

    # The same worktree, with what it had changed before: both files landed.
    assert trees.made == [Path(tree.path)] and done.workdir == tree.workdir
    assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()
    assert await host.ledger.trees() == []


async def test_a_member_is_told_where_an_earlier_commission_left_what_was_not_landed(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer"), *_hand_over(to="Shop site/worker 2")])
    members = {
        "the header": ScriptedLLM([_report("header fixed")]),
        "broken links": ScriptedLLM([_write("links.txt", "mine"), *[_report("links repaired")] * 4]),
        "the sitemap": ScriptedLLM([_write("sitemap.txt"), _report("sitemap written")]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    trees.results = [clash] * 4
    await wait_status(host, (await _dispatch(host, FIRST)).commission_id, "done")
    two = await _dispatch(host, SECOND)
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: host.task_agents._held_by == {}, what="every session being let go")
    (left,) = await host.ledger.trees()

    three = await _dispatch(host, "write the sitemap of the shop site anew from the pages it has")
    done = await wait_status(host, three.commission_id, "done")

    # A worktree of its own, made anew: the one that was not landed stays as it is.
    assert done.session_id == left.session_id and len(trees.made) == 2 and (workdir / "sitemap.txt").exists()
    assert [(tree.id, tree.state) for tree in await host.ledger.trees()] == [(left.id, "unlanded")]
    told = _said_to(members["the sitemap"])
    assert "was not merged into the project's directory" in told and json.dumps(left.workdir)[1:-1] in told
    assert "these files clashed: links.txt" in told


async def test_what_is_on_record_of_worktrees_an_earlier_process_left_is_gone_through(hosts, tmp_path):
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()
    await host.space.touch_project("Site", workdir=str(home))
    base = host.paths.worktrees_dir()

    async def left(name: str, state: str, changed: bool, there: bool = True) -> None:
        path = base / name
        if there:
            path.mkdir(parents=True)
            if changed:
                (path / "a.txt").write_text("x")
        await host.ledger.add_tree(
            id=name, project="Site", project_dir=str(home), path=str(path), workdir=str(path), state=state
        )

    await left("atwork-changed", "active", True)
    await left("atwork-clean", "landing", False)
    await left("waiting-changed", "unlanded", True)
    await left("waiting-clean", "held", False)
    await left("gone", "resolving", True, there=False)
    unknown = base / "unknown"
    unknown.mkdir()
    (unknown / "b.txt").write_text("x")
    trees.left_over = [unknown]

    found = await host.task_agents.reconcile_trees()

    rows = {tree.id: (tree.state, tree.reason) for tree in await host.ledger.trees()}
    assert rows == {
        "atwork-changed": ("unlanded", "restart"),
        "waiting-changed": ("unlanded", ""),
        "unknown": ("unlanded", "restart"),
    }
    # (Which repository the one put on record now is of goes on record with it, as git says it.)
    assert (await host.ledger.get_tree("unknown")).repo_root == str(home)
    assert sorted(found["removed"]) == ["atwork-clean", "gone", "waiting-clean"]
    assert sorted(found["kept"]) == ["atwork-changed", "unknown", "waiting-changed"]
    assert sorted(trees.removed) == ["atwork-clean", "waiting-clean"] and trees.reconciled == [str(home)]


async def test_no_git_is_run_for_a_host_that_never_made_a_worktree(hosts, tmp_path):
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()
    await host.space.touch_project("Site", workdir=str(home))
    assert await host.task_agents.reconcile_trees() == {"removed": [], "kept": []}
    assert trees.reconciled == []


async def test_a_run_that_ends_without_a_report_lands_what_it_changed_as_well(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), [say("the links are repaired"), finish("stop")]]
    )
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "repaired" and done.result_summary.startswith("the links are repaired")
    assert done.status_reason == "the run completed" and await host.ledger.trees() == []


async def test_a_worktree_in_which_nothing_was_changed_is_removed_and_nothing_is_said_of_a_landing(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(hosts, tmp_path, second=[_report("nothing to repair")])
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")
    assert done.result_summary == "nothing to repair" and await _events(host, two.commission_id, "landed") == []
    assert len(trees.merged) == 1 and len(trees.removed) == 1 and await host.ledger.trees() == []


async def test_what_is_said_to_a_task_agent_while_its_changes_wait_to_land_is_done_first(hosts, tmp_path):
    more = asyncio.Event()

    async def wait() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), _report("links repaired"),
                [wait, *_write("sitemap.txt", "new")], [say("the sitemap is there as well"), finish("stop")]],
    )
    await wait_until(lambda: two.commission_id in host.task_agents._dones, what="the second one saying it is done")
    await wait_until(
        lambda: getattr(host.task_agents._sessions.get(two.commission_id), "idle", False), what="its run being over"
    )
    # The first one is in the middle of a step: nothing lands yet, and the user says more.
    assert trees.merged == []
    assert await host.tell(two.commission_id, "write the sitemap anew as well")
    await wait_until(lambda: len(members["broken links"].requests) == 3, what="it being at work again")
    # The directory is quiet now, and the task agent is in the middle of what was added: not landed under it.
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    await asyncio.sleep(0.6)
    assert trees.merged == [] and (await host.ledger.get(two.commission_id)).status == "working"
    more.set()
    done = await wait_status(host, two.commission_id, "done")

    # One landing, of all it changed, told with what it said last.
    assert len(trees.merged) == 1 and (workdir / "links.txt").exists() and (workdir / "sitemap.txt").exists()
    assert done.result_summary.startswith("the sitemap is there as well")


@pytest.mark.parametrize("asks", ["a question", "a permission"])
async def test_a_landing_does_not_wait_for_one_that_waits_for_the_user(hosts, tmp_path, asks):
    hold = asyncio.Event()

    async def until_asked() -> None:
        await hold.wait()

    def first(wait: Any) -> list[list[Any]]:
        if asks == "a question":
            return [[wait, *_report("which colour is the header to be?", status="waiting")]]
        # Writing outside its directory is asked about: it waits in the middle of a run.
        return [[wait, *_write(str(tmp_path / "outside.txt"))]]

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), [until_asked, *_report("links repaired")]],
        first=first,
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second member having written")
    host.release.set()
    await wait_status(host, one.commission_id, "waiting_user")
    hold.set()
    done = await wait_status(host, two.commission_id, "done")
    # The first one holds its place, and writes nothing while it waits to be answered.
    assert (await host.ledger.get(one.commission_id)).status == "waiting_user"
    assert (workdir / "links.txt").exists() and done.result_summary.startswith("links repaired")


async def test_of_two_that_got_no_worktree_the_one_that_came_first_goes_first(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    leader_llm = ScriptedLLM(
        [*_hand_over(), *_hand_over(description="second writer"), *_hand_over(description="third writer")]
    )
    order: list[str] = []
    members = {
        "the header": ScriptedLLM([[wait, *_report("header fixed")]]),
        "broken links": ScriptedLLM([_write("links.txt"), _report("links repaired")]),
        "the sitemap": ScriptedLLM([_write("sitemap.txt"), _report("sitemap written")]),
    }
    by_commission = scripts_by_commission(members, order)

    def pick(spec: Any) -> Any:
        return leader_llm if "hand_over" not in spec.disabled_tools else by_commission(spec)

    host, trees, workdir = await _shop(hosts, tmp_path, pick)
    trees.fail_create = WorktreeUnavailable("disk_space", "full")

    one = await _dispatch(host, FIRST)
    await wait_until(lambda: len(members["the header"].requests) == 1, what="the first member being at work")
    two = await _dispatch(host, SECOND)
    three = await _dispatch(host, "write the sitemap of the shop site anew from the pages it has")
    for receipt in (two, three):
        await wait_until(lambda receipt=receipt: _events(host, receipt.commission_id, "tree_not_made"), what="no worktree")
    assert members["broken links"].requests == [] and members["the sitemap"].requests == []

    release.set()
    for receipt in (one, two, three):
        await wait_status(host, receipt.commission_id, "done")
    # Neither waited for the other for good, and they went one after the other.
    assert order == ["the header", "broken links", "the sitemap"]
    assert (workdir / "links.txt").exists() and (workdir / "sitemap.txt").exists() and trees.made == []


async def test_a_member_that_has_its_worktree_is_not_held_to_the_directorys_turn(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WORKTREES_PER_PROJECT", 1)
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt"), [wait, *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second member being at work")
    first, second = await _session_of(host, one.commission_id), await _session_of(host, two.commission_id)
    # The project has as many worktrees as it may, and this one is its own.
    await host.task_agents._note_writer(second.id)
    assert host.task_agents._writes_in == {first.id: ("Shop site", first.id)}
    hold.set()
    host.release.set()
    await wait_status(host, two.commission_id, "done")


async def test_a_project_given_another_directory_as_a_worktree_is_made_gets_none_from_the_old_one(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt"), _report("links repaired")]
    )
    del one
    # (The first test of this file has it made; here the session is found elsewhere once the row is written.)
    await wait_status(host, two.commission_id, "done", "working")
    host.release.set()
    await wait_status(host, two.commission_id, "done")

    from nekopower.host.ledger import Ledger

    add = Ledger.add_tree
    moved: list[str] = []

    async def moved_meanwhile(self: Any, **values: Any) -> Any:
        made = await add(self, **values)
        await self.update_session(values["session_id"], workdir=str(tmp_path))
        moved.append(values["id"])
        return made

    commission = await host.ledger.get(two.commission_id)
    kept = await host.ledger.get_session(commission.session_id)
    Ledger.add_tree = moved_meanwhile  # type: ignore[method-assign]
    try:
        row, why, _detail = await host.task_agents._make_tree(commission, kept, str(workdir))
    finally:
        Ledger.add_tree = add  # type: ignore[method-assign]
    assert (row, why) == (None, "moved") and moved and await host.ledger.trees() == [] and len(trees.made) == 1


async def test_a_worktree_left_half_made_is_made_anew_when_its_commission_starts(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt"), _report("links repaired")]
    )
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    commission = await host.ledger.get(two.commission_id)
    kept = await host.ledger.get_session(commission.session_id)
    path = host.paths.worktrees_dir() / "halfmade"
    await host.ledger.add_tree(
        id="halfmade", commission_id=commission.id, session_id=kept.id, project="Shop site",
        project_dir=str(workdir), path=str(path), workdir=str(path),
    )

    row = await host.task_agents._tree_to_work_in(commission, kept, str(workdir), True)

    assert row is not None and row.id == commission.id[:12] and row.state == "active"
    assert [tree.id for tree in await host.ledger.trees()] == [row.id]
    # Made anew as one that was never finished: nothing is said of a worktree that was lost.
    assert await _events(host, commission.id, "tree_lost") == []
    # One whose session is to have none, or cannot change files, gets none.
    await host.task_agents._remove_tree(row)
    assert await host.task_agents._tree_to_work_in(commission, kept, str(workdir), False) is None
    first = await host.ledger.get_session((await host.ledger.get(one.commission_id)).session_id)
    assert await host.task_agents._tree_to_work_in(commission, first, str(workdir), True) is None

    project_file = host.space._paths().project_file("Shop site")
    saved_settings = project_file.read_text(encoding="utf-8")
    created = trees.creates
    for invalid_settings in (
        '{"pr_delivery":',
        '[{"pr_delivery":{"remote":"origin"}}]',
        json.dumps({**json.loads(saved_settings), "pr_delivery": {"remote": "--invalid"}}),
    ):
        project_file.write_text(invalid_settings, encoding="utf-8")
        with pytest.raises(RuntimeError, match="delivery settings cannot be read"):
            await host.task_agents._tree_to_work_in(commission, kept, str(workdir), True)
        assert trees.creates == created and not await host.ledger.trees()
    project = await host.space.get_project("Shop site")
    assert project.workdir == str(workdir)
    await host.space.describe_project("Shop site", "Updated description", by="user")
    assert json.loads(project_file.read_text(encoding="utf-8"))["pr_delivery"] == {"remote": "--invalid"}
    repaired = await host.space.set_project_pr_delivery("Shop site", None)
    assert repaired.description == "Updated description" and repaired.invalid_pr_delivery is None
    assert json.loads(project_file.read_text(encoding="utf-8")).get("pr_delivery") is None

    project_file.write_text('{"description": "legacy",}', encoding="utf-8")
    local_tree = await host.task_agents._tree_to_work_in(commission, kept, str(workdir), True)
    assert local_tree is not None and not local_tree.pr_repository
    await host.task_agents._remove_tree(local_tree)
    project_file.write_text(saved_settings, encoding="utf-8")

    stray_commission = dataclasses.replace(commission, project="stray:notes")
    stray_session = dataclasses.replace(kept, project="stray:notes")
    stray_tree = await host.task_agents._tree_to_work_in(stray_commission, stray_session, str(workdir), True)
    assert stray_tree is not None and not stray_tree.pr_repository
    await host.task_agents._remove_tree(stray_tree)

    # One left half made under another session's name (the commission went on to this one since),
    # where no other can be made: this session has none, and is not taken for one that works in one.
    await host.ledger.add_tree(
        id="halfmade2", commission_id=commission.id, session_id="another-session", project="Shop site",
        project_dir=str(workdir), path=str(path), workdir=str(path),
    )
    trees.fail_create = WorktreeUnavailable("disk_space", "1 bytes free, 2 needed")
    assert await host.task_agents._tree_to_work_in(commission, kept, str(workdir), True) is None
    assert kept.id not in host.task_agents._tree_sessions and commission.id not in host.task_agents._tree_of
    assert await host.ledger.trees() == []


async def test_one_decision_on_a_worktree_at_a_time_and_none_on_one_that_is_gone(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    trees.gate = asyncio.Event()
    trees.merging.clear()
    # (As if an earlier process had made it.)
    host.task_agents._trees_mine.clear()
    landing = asyncio.ensure_future(host.land_worktree(tree.id))
    await asyncio.wait_for(trees.merging.wait(), 10)
    for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
        with pytest.raises(ValueError, match="busy"):
            await decide(tree.id)
    # Nor is it gone through meanwhile as one that was left at work.
    assert await host.task_agents.reconcile_trees() == {"removed": [], "kept": []}
    assert (await host.ledger.get_tree(tree.id)).state == "landing"
    trees.results = [MergeResult("failed", detail="the disk is full")]
    trees.gate.set()
    answer = await landing
    assert (answer["status"], answer["detail"]) == ("failed", "the disk is full")
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "failed")

    # Removed by hand since, and the host started anew: it cannot be landed, and can be taken off the record.
    shutil.rmtree(tree.path)
    host.task_agents._tree_handles.clear()
    with pytest.raises(ValueError, match="gone"):
        await host.land_worktree(tree.id)
    assert await host.discard_worktree(tree.id) == {"removed": True} and await host.ledger.trees() == []
    for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
        with pytest.raises(LookupError):
            await decide(tree.id)


async def test_what_was_left_over_is_looked_at_in_the_background_once_the_host_is_in_use(hosts, tmp_path):
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()
    await host.space.touch_project("Site", workdir=str(home))
    path = host.paths.worktrees_dir() / "leftclean"
    path.mkdir(parents=True)
    await host.ledger.add_tree(id="leftclean", project="Site", project_dir=str(home), path=str(path), workdir=str(path), state="active")
    assert host._trees_looked_at is None

    assert [item["id"] for item in await host.worktrees()] == ["leftclean"]
    await asyncio.wait_for(host._trees_looked_at, 10)
    assert await host.worktrees() == [] and trees.removed == ["leftclean"]


def test_files_outside_the_projects_directory_are_told_apart_and_long_lists_are_counted():
    from nekopower.host.tree_work import files_of, files_text, names_text, outside_of

    changed = [
        FileChange("site/a.txt", "modified", 2, 1), FileChange("site/new.txt", "added", 3, 0),
        FileChange("site/gone.txt", "deleted", 0, 4), FileChange("site/logo.png", "modified", None, None),
        FileChange("tools/build.py", "modified", 1, 1), FileChange("sitemap/x.txt", "added", 1, 0),
    ]
    assert outside_of(changed, "site") == ["tools/build.py", "sitemap/x.txt"]
    assert outside_of(changed, "") == []
    files, more = files_of(changed, 4)
    assert more == 2 and [item["path"] for item in files] == [item.path for item in changed[:4]]
    said = files_text(files, more, 300)
    assert said == "site/a.txt (+2 -1), site/new.txt (new), site/gone.txt (deleted), site/logo.png (binary) and 2 more"
    assert names_text(["a", "b", "c"], 2, 300) == "a, b and 1 more" and names_text(["a"], 2, 300) == "a"


async def test_every_new_kind_of_timeline_entry_says_what_a_page_shows(tmp_path):
    from nekopower.host.ledger import Ledger
    from nekopower.host.timeline import TIMELINE_KINDS

    ledger = Ledger(tmp_path / "ledger.db")
    try:
        commission, _created = await ledger.create(
            lanlan_name="Lan", title="redo the footer", dispatch_text="redo the footer", user_text="", source="dispatch",
            route="task_agent", project="Shop site",
        )
        said = [
            ("landed", {"tree": "abc", "files": [{"path": "a.txt", "status": "added", "added": 1, "deleted": 0}, "x"],
                        "more": 2, "lines_added": 1, "lines_deleted": 0, "skipped": ["big.bin"],
                        "outside": ["tools/build.py", 5], "by": "user"}),
            ("landing_conflict", {"tree": "abc", "conflicts": ["a.txt", 7], "round": 2}),
            ("not_landed", {"tree": "abc", "path": "C:/wt/abc", "reason": "conflict", "conflicts": ["a.txt"], "rounds": 3,
                            "detail": "secret detail", "left_changed": [], "kept_copies": ""}),
            ("landing_held", {"tree": "abc", "path": "C:/wt/abc", "reason": "ask"}),
            ("tree_discarded", {"tree": "abc", "path": "C:/wt/abc"}),
            ("tree_kept", {"tree": "abc", "path": "C:/wt/abc"}),
            ("team_formed", {"members": [{"name": "links", "preset": "worker", "commission_id": "c1", "writes": True}, 3],
                             "inspect": True}),
            ("inspected", {"tree": "abc", "verdict": "fail", "round": 1}),
            ("stall_reminded", {"members": 2}),
            # Kept in the ledger, and no line of the timeline.
            ("tree_made", {"tree": "abc", "path": "C:/wt/abc", "seconds": 1.0}),
            ("tree_not_made", {"reason": "not_a_repository", "detail": ""}),
            ("told_of_landing", {"tree": "abc", "text": "for your information"}),
            ("member_made", {"session": "s", "changes_files": True}),
        ]
        for kind, payload in said:
            await ledger.append_event(commission.id, kind, payload)
        page = await ledger.timeline(project="Shop site", limit=100)
    finally:
        await ledger.close()

    entries = {entry["kind"]: entry for entry in page["entries"]}
    assert [kind for kind, _payload in said[:9]] == [entry["kind"] for entry in page["entries"]][-9:]
    assert set(entries) <= set(TIMELINE_KINDS) and "tree_made" not in entries and "member_made" not in entries
    assert entries["landed"]["detail"] == {
        "tree": "abc", "files": [{"path": "a.txt", "status": "added", "added": 1, "deleted": 0}], "more": 2,
        "lines_added": 1, "lines_deleted": 0, "outside": ["tools/build.py"], "skipped": ["big.bin"], "by_user": True,
    }
    assert entries["landing_conflict"]["detail"] == {"tree": "abc", "conflicts": ["a.txt"], "round": 2, "by_user": False}
    assert entries["not_landed"]["detail"] == {
        "tree": "abc", "path": "C:/wt/abc", "reason": "conflict", "conflicts": ["a.txt"], "rounds": 3,
    }
    assert entries["not_landed"]["text"] == "C:/wt/abc" and "secret detail" not in json.dumps(page)
    assert entries["landing_held"]["detail"] == {"tree": "abc", "path": "C:/wt/abc", "reason": "ask"}
    for kind in ("tree_discarded", "tree_kept"):
        assert entries[kind]["peer"]["type"] == "user" and entries[kind]["detail"] == {"tree": "abc", "path": "C:/wt/abc"}
    assert entries["team_formed"]["detail"] == {
        "members": [{"name": "links", "preset": "worker", "commission_id": "c1", "writes": True}], "inspect": True,
    }
    assert entries["inspected"]["detail"] == {"tree": "abc", "verdict": "fail", "round": 1}
    assert entries["stall_reminded"]["detail"] == {"members": 2}


async def test_what_a_commission_that_is_over_changed_is_not_landed(hosts, tmp_path, monkeypatch):
    from nekopower.host.tree_work import _Done

    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "half"), [wait, *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second one at work")

    async def not_yet(_commission: Any) -> None:
        return None

    # Stopped, and what sees to its worktree has not come by yet: a landing that was under way lands nothing.
    monkeypatch.setattr(host.task_agents, "_tree_left", not_yet)
    assert await host.abort(two.commission_id)
    done = _Done(text="links repaired", reason="the task agent reported ready", delivery=None, sent=1)
    done.run_over.set()
    host.task_agents._dones[two.commission_id] = done
    assert await host.task_agents._land_once(two.commission_id, done) == "over"
    assert trees.merged == [] and not (workdir / "links.txt").exists()
    assert two.commission_id not in host.task_agents._dones
    hold.set()
    host.release.set()


async def test_a_member_that_only_reads_gets_no_worktree_beside_another(hosts, tmp_path):
    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(preset="scout", description="looks things up")])
    members = {
        "the header": ScriptedLLM([_report("header fixed")]),
        "broken links": ScriptedLLM([_report("three of them are broken")]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    await wait_status(host, (await _dispatch(host, FIRST)).commission_id, "done")
    two = await _dispatch(host, SECOND)
    done = await wait_status(host, two.commission_id, "done")

    scout = await host.ledger.get_session(done.session_id)
    # (Made as one that only reads: in the project's directory, where it is nobody to wait for.)
    assert (scout.preset, scout.seat) == ("scout", "") and trees.made == [] and done.workdir == str(workdir)
    assert await _events(host, two.commission_id, "tree_not_made") == []


@pytest.mark.parametrize("merged", ["some of it", "nothing else"])
async def test_what_is_never_carried_over_stays_in_its_worktree_for_the_user(hosts, tmp_path, merged):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    left = ("video.mp4", "vendor/")
    if merged == "some of it":
        trees.results = [MergeResult("landed", files=(FileChange("links.txt", "added", 1, 0),), lines_added=1, skipped=left)]
    else:
        trees.results = [MergeResult("unchanged", skipped=left)]
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")

    # The commission is done, and the worktree is kept: removed, what was not carried over would be gone.
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason, tree.conflicts) == ("unlanded", "skipped", left)
    assert trees.removed == [] and Path(tree.path).is_dir() and two.commission_id not in host.task_agents._tree_of
    assert "Not merged, being too large or a repository of their own: video.mp4, vendor/" in done.result_summary
    assert tree.workdir in done.result_summary
    assert ("Merged into the project's directory" in done.result_summary) == (merged == "some of it")
    landed = await _events(host, two.commission_id, "landed")
    assert [item["skipped"] for item in landed] == ([list(left)] if merged == "some of it" else [])
    (kept,) = await _events(host, two.commission_id, "not_landed")
    assert (kept["reason"], kept["conflicts"], kept["path"]) == ("skipped", list(left), tree.workdir)
    # Backend returns English fallback plus structured ui_notice; frontend locales cover all 8 languages.
    _told, shown, ui_notice = host.task_agents._landed_texts(
        tree, "zh", [{"path": "links.txt", "status": "added", "added": 1, "deleted": 0}], 2, ["tools/x.py"], left
    )
    assert shown.startswith("Merged into the project folder: links.txt and 2 more")
    assert "Of these, outside the project folder (elsewhere in its repository): tools/x.py" in shown
    assert f"Not merged (too large, or a repository of their own): video.mp4, vendor/. They are kept in: {tree.workdir}" in shown
    assert ui_notice and [p["key"] for p in ui_notice["parts"]] == [
        "agent.hudNotice.treeLanded.landed",
        "agent.hudNotice.treeLanded.outside",
        "agent.hudNotice.treeLanded.skipped",
    ]
    locales_dir = Path(__file__).resolve().parents[3] / "static" / "locales"
    expected_landed_keys = frozenset(brain_texts.TREE_LANDED_FALLBACK_EN)
    expected_not_landed_keys = frozenset(brain_texts.TREE_NOT_LANDED_FALLBACK_EN)
    for lang in ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"):
        bundle = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        assert frozenset(bundle["agent"]["hudNotice"]["treeLanded"]) == expected_landed_keys, lang
        assert frozenset(bundle["agent"]["hudNotice"]["treeNotLanded"]) == expected_not_landed_keys, lang

    # Tried again at the user's word, what is left is still not carried over: it stays, until it is discarded.
    trees.results = [MergeResult("unchanged", skipped=("video.mp4",))]
    answer = await host.land_worktree(tree.id)
    assert (answer["status"], answer["skipped"]) == ("unchanged", ["video.mp4"])
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason, tree.conflicts) == ("unlanded", "skipped", ("video.mp4",)) and trees.removed == []
    assert len(await _events(host, two.commission_id, "landed")) == len(landed)
    assert await host.discard_worktree(tree.id) == {"removed": True}
    assert (await host.ledger.get(two.commission_id)).status == "done" and await host.ledger.trees() == []


async def test_what_the_user_allows_during_a_landing_is_done_once_it_is_through(hosts, tmp_path):
    hold = asyncio.Event()

    async def until_asked() -> None:
        await hold.wait()

    outside = tmp_path / "outside.txt"
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), [until_asked, *_report("links repaired")]],
        # Writing outside its directory is asked about: it waits for the user in the middle of a run.
        first=lambda wait: [[wait, *_write(str(outside), "allowed")], _report("header fixed")],
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second member having written")
    host.release.set()
    await wait_status(host, one.commission_id, "waiting_user")
    trees.gate = asyncio.Event()
    hold.set()
    await asyncio.wait_for(trees.merging.wait(), 10)

    # Answered while the merge runs: what was allowed is not done under it.
    assert await host.answer(one.commission_id, "", choice="once")
    await asyncio.sleep(0.6)
    assert not outside.exists() and (await host.ledger.get(two.commission_id)).status == "working"
    trees.gate.set()
    await wait_status(host, two.commission_id, "done")
    await wait_status(host, one.commission_id, "done")
    assert outside.read_text() == "allowed"


@pytest.mark.parametrize(
    "first", ["going through what was left", "going through what was left and removing it", "the commission going on"]
)
async def test_a_worktree_is_in_one_hand_at_a_time_as_the_host_starts(hosts, tmp_path, first):
    more = asyncio.Event()

    async def wait() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"),
                [wait, *_write("more.txt")], _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    # As after the host was started anew with the commission's worktree left at work.
    host.task_agents._trees_mine.clear()
    host.task_agents._tree_handles.clear()
    await host.ledger.update_tree(tree.id, state="active")

    removing = first.endswith("removing it")
    if removing:
        # Nothing is in it any more: gone through, it is removed.
        (Path(tree.path) / "links.txt").unlink()
    if first.startswith("going through what was left"):
        trees.changes_gate = asyncio.Event()
        trees.checking.clear()
        going = asyncio.ensure_future(host.task_agents.reconcile_trees())
        await asyncio.wait_for(trees.checking.wait(), 10)
        telling = asyncio.ensure_future(host.tell(two.commission_id, "every page"))
        await asyncio.sleep(0.6)
        # The commission does not go on in it while it is gone through.
        assert tree.id in host.task_agents._trees_in_hand and two.commission_id not in host.task_agents._tree_of
        assert len(members["broken links"].requests) == 2
        trees.changes_gate.set()
        assert await going == ({"removed": [tree.id], "kept": []} if removing else {"removed": [], "kept": [tree.id]})
        assert await telling
    else:
        assert await host.tell(two.commission_id, "every page")
        await wait_until(lambda: len(members["broken links"].requests) == 3, what="it being at work again")
        # At work in it: what goes through those left over passes it by.
        assert await host.task_agents.reconcile_trees() == {"removed": [], "kept": []}
        assert (await host.ledger.get_tree(tree.id)).state == "active"
    more.set()
    done = await wait_status(host, two.commission_id, "done")

    if removing:
        # It found its worktree gone from the record once that was through, and went on in one made anew.
        assert trees.made == [Path(tree.path)] * 2 and trees.removed == [tree.id] * 2
        assert not (workdir / "links.txt").exists() and (workdir / "more.txt").exists()
    else:
        # The same worktree, with what it had changed before: nothing was removed under it, and both files landed.
        assert trees.made == [Path(tree.path)] and trees.removed == [tree.id]
        assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()
    assert done.result_summary.startswith("all of them") and await host.ledger.trees() == []


async def test_what_is_read_in_a_worktree_without_asking_is_the_projects_place_in_it(hosts, tmp_path):
    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    path = host.paths.worktrees_dir() / "abc"
    await host.ledger.add_tree(
        id="abc", session_id="s1", project="Site", project_dir=str(tmp_path / "repo" / "site"), path=str(path),
        workdir=str(path / "site"), state="active",
    )
    # A worktree is of the whole repository: what lies beside the project in it is no session's working directory.
    assert await host.task_agents._tree_places() == [("s1", str(path / "site"), None)]
    # Its own is not another's place to the session that works in it.
    assert await host.task_agents._tree_places(but="s1") == []


# ---------------------------------------------------------------------------
# The ledger, the board, the timeline
# ---------------------------------------------------------------------------


async def test_a_session_that_was_its_own_before_it_became_a_projects_stays_where_it_works(tmp_path):
    from nekopower.host.ledger import TREE_STATES, Ledger

    ledger = Ledger(tmp_path / "ledger.db")
    try:
        own = await ledger.create_session(name="report", lanlan_name="Lan", kind="single", workdir=str(tmp_path / "old"))
        fresh = await ledger.create_session(name="other", lanlan_name="Lan", kind="single")
        member = await ledger.create_session(
            name="Reports", lanlan_name="Lan", kind="line", project="Reports", workdir=str(tmp_path / "old")
        )
        await ledger.adopt([own.id, fresh.id], "Reports")
        seats = {item.id: item.seat for item in await ledger.members("Lan", "Reports")}
        assert seats == {own.id: "own", fresh.id: "", member.id: ""}

        # Whatever says that it moves: one on record as working in its own directory does not.
        before = await ledger.move_project("Reports", str(tmp_path / "new"), moves=lambda _id, _workdir: True)
        assert set(before) == {fresh.id, member.id}
        assert (await ledger.get_session(own.id)).workdir == str(tmp_path / "old")
        assert (await ledger.get_session(member.id)).workdir == str(tmp_path / "new")

        # A worktree that holds work not landed keeps the project where it is; one left to the user does not.
        tree = await ledger.add_tree(id="abc", project="Reports", project_dir="p", path="t", workdir="t", state="unlanded")
        assert TREE_STATES == ("making", "active", "landing", "resolving", "held", "unlanded", "kept", "pr_open", "discarding")
        assert await ledger.trees_pending("Reports")
        assert await ledger.move_project("Reports", str(tmp_path / "third"), moves=lambda _id, _workdir: True) is None
        await ledger.update_tree(tree.id, state="pr_open", pr_url="https://github.com/org/repo/pull/42")
        assert await ledger.trees_pending("Reports")
        assert await ledger.move_project("Reports", str(tmp_path / "third"), moves=lambda _id, _workdir: True) is None
        assert (await ledger.update_tree(tree.id, state="kept", was=("pr_open",))).state == "kept"
        assert await ledger.update_tree(tree.id, state="active", was=("unlanded",)) is None
        assert not await ledger.trees_pending("Reports")
        assert await ledger.move_project("Reports", str(tmp_path / "third"), moves=lambda _id, _workdir: True) is not None
        with pytest.raises(ValueError):
            await ledger.add_tree(id="abc", project_dir="p", path="t", workdir="t")
        with pytest.raises(ValueError):
            await ledger.update_tree(tree.id, state="nowhere")
        with pytest.raises(ValueError):
            await ledger.create_session(name="x", lanlan_name="Lan", seat="window")
        assert await ledger.drop_tree(tree.id) and not await ledger.drop_tree(tree.id)
    finally:
        await ledger.close()


async def test_the_board_and_the_timeline_tell_of_landings(hosts, tmp_path):
    assert STATES[5:] == ("landing", "resolving", "held", "unlanded")
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()

    cards = {card["id"]: card for card in (await host.board())["projects"][0]["members"]}
    card = cards[tree.session_id]
    assert card["state"] == "unlanded" and card["workdir"] == str(workdir)
    assert card["tree"] == {
        "id": tree.id, "path": tree.path, "workdir": tree.workdir, "state": "unlanded", "kind": "git", "rounds": 3, "checks": 0,
        "conflicts": ["links.txt"], "reason": "conflict", "project_dir": str(workdir), "commission_id": two.commission_id,
    }
    assert [other["tree"] for other in cards.values() if other["id"] != tree.session_id] == [None, None]

    await host.keep_worktree(tree.id)
    entries = (await host.timeline(project="Shop site"))["entries"]
    mine = [entry for entry in entries if entry["commission_id"] == two.commission_id]
    kinds = [entry["kind"] for entry in mine]
    assert [kind for kind in kinds if kind in ("landing_conflict", "not_landed", "tree_kept")] == [
        "landing_conflict", "landing_conflict", "landing_conflict", "not_landed", "tree_kept",
    ]
    left = next(entry for entry in mine if entry["kind"] == "not_landed")
    assert left["detail"] == {
        "tree": tree.id, "path": tree.workdir, "reason": "conflict", "conflicts": ["links.txt"], "rounds": 3,
    }
    first = next(entry for entry in mine if entry["kind"] == "landing_conflict")
    assert first["detail"] == {"tree": tree.id, "conflicts": ["links.txt"], "round": 1, "by_user": False}
    kept = next(entry for entry in mine if entry["kind"] == "tree_kept")
    assert kept["peer"]["type"] == "user" and kept["detail"] == {"tree": tree.id, "path": tree.workdir}
    # Kept by the user: the card says so, and is shown as the session stands.
    card = {item["id"]: item for item in (await host.board())["projects"][0]["members"]}[tree.session_id]
    assert card["tree"]["state"] == "kept" and card["state"] in ("idle", "asleep")


# ---------------------------------------------------------------------------
# What reviewers found
# ---------------------------------------------------------------------------


def test_conflict_markers_are_found_wherever_they_are_in_a_file(tmp_path, monkeypatch):
    from nekopower.host import tree_work

    monkeypatch.setattr(tree_work, "_MARKERS_CHUNK_BYTES", 16)

    def holds(data: bytes) -> bool:
        file = tmp_path / "f.txt"
        file.write_bytes(data)
        return tree_work._has_markers(file)

    assert holds(b"<<<<<<< ours\nmine\n")
    # Far into the file, beyond what is read at once.
    assert holds(b"line\n" * 40 + b">>>>>>> theirs\n")
    # The end of a line and the marker lie across two pieces, at every place they can.
    for before in range(8, 26):
        assert holds(b"a" * before + b"\n<<<<<<< ours\n"), before
    assert holds(b"one\r>>>>>>> theirs\rtwo")
    # Not at the start of a line: not a marker.
    assert not holds(b"see <<<<<<< here\n" * 5) and not holds(b"plain\n" * 30)
    assert not tree_work._has_markers(tmp_path / "missing.txt")


def _stand_ins(number: int, home: Path) -> tuple[Any, Any]:
    """A commission and its session, as far as making a worktree looks at them."""
    commission = types.SimpleNamespace(id=str(number) * 32, lanlan_name="Lan", project="Site")
    kept = types.SimpleNamespace(id=f"s{number}", project="Site", workdir=str(home), seat="tree")
    return commission, kept


async def test_two_that_start_at_once_do_not_both_take_the_last_room(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WORKTREES_PER_PROJECT", 1)
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()

    made = await asyncio.gather(
        *(host.task_agents._make_tree(*_stand_ins(number, home), str(home)) for number in (1, 2))
    )

    assert sorted(why for _row, why, _detail in made) == ["", "too_many"]
    assert len(await host.ledger.trees()) == 1 and len(trees.made) == 1


@pytest.mark.parametrize("first", ["one being made", "going through what was left"])
async def test_no_worktree_is_made_while_those_left_over_are_gone_through_nor_the_other_way_round(hosts, tmp_path, first):
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()
    await host.space.touch_project("Site", workdir=str(home))
    manager = host.task_agents
    if first == "one being made":
        trees.create_gate = asyncio.Event()
        making = asyncio.ensure_future(manager._make_tree(*_stand_ins(1, home), str(home)))
        await asyncio.wait_for(trees.creating.wait(), 10)
        going = asyncio.ensure_future(manager.reconcile_trees())
        await asyncio.sleep(0.6)
        # On record and not there yet: what goes through those left over waits until it stands.
        assert trees.reconciled == [] and not going.done()
        trees.create_gate.set()
        _row, why, _detail = await making
        assert why == "" and await going == {"removed": [], "kept": []}
        assert trees.reconciled == [str(home)] and [tree.state for tree in await host.ledger.trees()] == ["active"]
    else:
        left = host.paths.worktrees_dir() / "left"
        left.mkdir(parents=True)
        (left / "a.txt").write_text("x")
        await host.ledger.add_tree(
            id="left", project="Site", project_dir=str(home), path=str(left), workdir=str(left), state="active"
        )
        trees.changes_gate = asyncio.Event()
        going = asyncio.ensure_future(manager.reconcile_trees())
        await asyncio.wait_for(trees.checking.wait(), 10)
        making = asyncio.ensure_future(manager._make_tree(*_stand_ins(1, home), str(home)))
        await asyncio.sleep(0.6)
        assert trees.creates == 0 and not making.done()
        trees.changes_gate.set()
        assert (await going)["kept"] == ["left"]
        _row, why, _detail = await making
        assert why == "" and len(trees.made) == 1


async def test_a_landing_that_waits_for_a_run_goes_by_how_the_commission_said_it_is_done_last(hosts, tmp_path):
    from nekopower.host.tree_work import _Done

    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    landed: list[Any] = []

    async def land_once(_commission_id: str, done: Any) -> str:
        landed.append(done)
        manager._dones.pop("c1", None)
        return "over"

    manager._land_once = land_once
    first = _Done(text="first", reason="", delivery=None, sent=1)
    manager._dones["c1"] = first
    landing = asyncio.ensure_future(manager._land("c1"))
    await asyncio.sleep(0.2)
    # More was said to it before the run that said so was over: that run's end says it is done anew.
    second = _Done(text="second", reason="", delivery=None, sent=2)
    manager._replace_done("c1", second)
    await asyncio.sleep(0.2)
    assert landed == [] and not landing.done()
    second.run_over.set()
    await asyncio.wait_for(landing, 10)
    assert landed == [second]


@pytest.mark.parametrize(("ended", "told"), [
    # Its last words, and what a report handed over that was told as a step only.
    ({"text": "both", "artifacts": ["b.png"], "delivery": "passive"}, ("both", ("b.png",), "passive")),
    # Words alone: they are of work the first report's pictures do not show.
    ({"text": "both"}, ("both", (), "silent")),
    ({"text": ""}, ("first", ("a.png",), "silent")),
], ids=["handed-over", "words-alone", "says-nothing"])
async def test_a_later_run_of_what_is_being_landed_is_told_with_what_it_handed_over(hosts, tmp_path, ended: dict[str, Any], told: tuple[Any, ...]):
    from types import SimpleNamespace

    from nekopower.host.tree_work import _Done

    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    manager._dones["c1"] = _Done(text="first", reason="", delivery="silent", sent=1, artifacts=("a.png",))
    assert manager._run_over_in_tree(SimpleNamespace(commission_id="c1", sent=2, idle=False), ended)
    done = manager._dones.pop("c1")
    assert (done.text, done.artifacts, done.delivery) == told and done.run_over.is_set()


async def test_a_later_run_of_what_is_being_landed_is_told_with_what_the_host_kept_back_of_it(hosts, tmp_path):
    from nekopower.host.tree_work import _Done

    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    # (Told ahead of this as the commission ends, and the way that was wished for, ``_end``: here it takes the place of what
    # was to be told before.)
    for sent, words in ((3, "and that too"), (1, "")):
        manager._dones["c1"] = _Done(text="first", reason="", delivery=None, sent=1, artifacts=("a.png",))
        manager._reported["c1"] = {"status": "ready", "summary": "second", "delivery": "passive", "artifacts": ["b.png"]}
        assert manager._run_over_in_tree(types.SimpleNamespace(commission_id="c1", sent=sent, idle=False), {"text": words})
        done = manager._dones.pop("c1")
        assert (done.text, done.artifacts, done.delivery) == (words, (), None)
    # Reported before what is being landed, it is told ahead of that, which stands.
    manager._dones["c1"] = _Done(text="last", reason="", delivery=None, sent=1, reported=manager._reported["c1"])
    assert manager._run_over_in_tree(types.SimpleNamespace(commission_id="c1", sent=1, idle=False), {"text": ""})
    assert (manager._dones.pop("c1").text, manager._reported.pop("c1")["summary"]) == ("last", "second")


async def test_a_pull_request_nobody_allows_any_more_is_left_for_the_user(hosts, tmp_path, monkeypatch):
    from nekopower.host.tree_work import REASON_PR_APPROVAL, _Done

    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    first = _Done(
        text="ready", reason="the task agent reported ready", delivery=None, sent=1,
        pr_repository="github.com/example/project", pr_permit=lambda: True,
    )
    manager._dones["c1"] = first
    session = types.SimpleNamespace(commission_id="c1", sent=2, idle=False)

    assert manager._run_over_in_tree(session, {"text": "done with the added work"})
    latest = manager._dones["c1"]
    assert latest is not first
    # What was allowed was for what was done then. (That it is to be by one is on record with the worktree.)
    assert (latest.pr_repository, latest.pr_permit) == ("", None)
    assert latest.run_over.is_set() and session.idle

    async def retain(row, commission, done, reason):
        assert done is latest and reason == REASON_PR_APPROVAL
        return "retained"

    monkeypatch.setattr(manager, "_not_landed", retain)
    latest.pr_repository, row = first.pr_repository, types.SimpleNamespace(id="t1")
    assert await manager._land_as_task_pr(row, None, types.SimpleNamespace(id="c1"), latest) == "retained"


# How what was changed in a worktree that may go either way is landed (design 02, 10.1), by what its task agent does run by run:
# it reports that it is done and ``asks`` for a pull request, or asks for ``none``; it ends with ``words`` alone; it ``fails``, and
# the user has it go on. ``!``: the user says more as it reports, which is kept back; ``~``: once it is being landed; ``^``: once
# it is merged, as that is put on record; ``?``: an inspector sends it back; ``%``: it clashes with what is in the project by then.
@pytest.mark.parametrize(("runs", "goes"), [
    ("words", "merged"), ("none", "merged"), ("none! words", "merged"), ("none~ words", "merged"),
    ("asks! words", "waits"), ("asks~ words", "waits"), ("asks! fails words", "waits"), ("asks? words", "waits"),
    ("asks! none", "merged"), ("asks~ none! words", "merged"), ("asks~ none! asks! words", "waits"),
    ("none~ asks! words", "waits"), ("none~ asks", "by-pr"), ("asks", "by-pr"),
    # Merged once, or gone on with from what is there, a pull request would not have all of it: the user is told so.
    ("none^ none", "merged"), ("none^ words", "merged"), ("none^ asks", "not-all"), ("none^ asks! words", "not-all"),
    ("none^ asks! none", "merged"), ("none% none", "merged"), ("none% words", "merged"), ("none% asks", "not-all"),
    # In another session as well, which was not offered any.
    ("none^ fails asks", "not-all"), ("none^ fails none", "merged"),
])
async def test_what_a_worktree_holds_goes_the_way_its_task_agent_last_asked_for(hosts, tmp_path, monkeypatch, runs: str, goes: str):
    """By a pull request only where that was allowed for what it brings; else the user is asked, and it is not merged, which nobody chose."""
    from nekopower.host.ledger import TREE_WAITING_FOR_PR
    from nekopower.host.tree_work import CHECK_FAILED, CHECK_PASSED

    target, made = "github.com/example/project", {}

    async def fails() -> None:
        raise RuntimeError("the service is busy")

    async def may_go_either_way() -> None:
        host, commission_id = await asyncio.wait_for(asyncio.shield(made["ready"]), 20)
        host.task_agents._sessions[commission_id].pr_repository = target
        await host.ledger.update_tree(
            host.task_agents._tree_of[commission_id], pr_repository=target, pr_remote="origin", pr_base_branch="main", pr_optional=1,
        )

    def turn(run: str) -> list[Any]:
        if run == "words":
            return [say("tidied"), finish()]
        if run == "fails":
            return [fails]
        return [call("report", {"status": "ready", "summary": run, **({"create_pr": True} if run.startswith("asks") else {})}), finish("tool_calls")]

    steps = runs.split()
    made["ready"] = asyncio.get_running_loop().create_future()
    host, trees, workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [[may_go_either_way, *_write("links.txt", "repaired")], *map(turn, steps)],
    )
    agents, ledger, cid = host.task_agents, host.ledger, two.commission_id
    acts, reports, looks = agents._on_report, [step for step in steps if step[:4] in ("asks", "none")], []

    async def allowed(session_id: str, _payload: dict[str, Any]) -> None:
        agents._sessions[agents._held_by[session_id]].pr_permit = lambda: True

    late, merges = [], trees.merge_back

    def once_more_is_said(lands: Any) -> Any:
        async def landed(*args: Any, **more: Any) -> Any:
            # (Which way it goes is settled by then.)
            if late == ["~"]:
                late.clear()
                assert await host.tell(cid, "and more")
                host.release.set()
            return await lands(*args, **more)

        return landed

    async def told_too(session: Any, event: dict[str, Any]) -> None:
        said = reports.pop(0)[4:] if session.commission_id == cid and event.get("status") == "ready" else ""
        if said == "!":
            assert await host.tell(cid, "and more")
        await acts(session, event)
        if said in ("~", "^"):
            late.append(said)

    async def looked_at(_row: Any, _commission: Any) -> tuple[str, str]:
        looks.append(None)
        return (CHECK_FAILED, "one is broken still") if len(looks) == 1 else (CHECK_PASSED, "")

    if "?" in runs:
        monkeypatch.setattr(agents, "_inspect", looked_at)
        await host.set_landing_settings(inspect=True)
    async def merged(*args: Any, **more: Any) -> Any:
        result = await merges(*args, **more)
        if late == ["^"]:
            late.clear()
            assert await host.tell(cid, "and more")
        return result

    monkeypatch.setattr(trees, "merge_back", merged)
    if "%" in runs:
        trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
    if goes == "by-pr":
        trees.results = [MergeResult("landed", pr_url=f"https://{target}/pull/7")]
    if goes != "not-all":
        # (Of one that can go by none the user is not asked whether it may.)
        monkeypatch.setattr(agents, "_authorize_pr_report", allowed)
    for way in ("_merge_or_markers", "_land_as_task_pr"):
        monkeypatch.setattr(agents, way, once_more_is_said(getattr(agents, way)))
    monkeypatch.setattr(agents, "_on_report", told_too)
    made["ready"].set_result((host, cid))
    if "~" not in runs:
        # (Nothing is merged while the other one is in the middle of a step.)
        host.release.set()
    if "fails" in runs:
        await wait_status(host, cid, "failed")
        assert await host.tell(cid, "go on")
    if goes == "merged":
        await wait_status(host, cid, "done")
        assert len(trees.merged) == 1 + ("^" in runs) + ("%" in runs) and (workdir / "links.txt").exists()
        return
    await wait_status(host, cid, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    if goes == "not-all":
        # (It failed once, where it did: that is told as well.)
        *_failed, told = await _events(host, cid, "not_landed")
        assert len(_failed) == ("fails" in runs) and "would not be in it" in told["detail"] and (tree.state, tree.pr_target()) == ("unlanded", None)
        # The user may have the rest merged as well.
        assert (await agents.land_tree(tree.id))["status"] == "landed" and (workdir / "links.txt").exists()
        return
    assert not (workdir / "links.txt").exists()
    if goes == "by-pr":
        assert (tree.state, tree.pr_url) == (TREE_WAITING_FOR_PR, f"https://{target}/pull/7")
        return
    # Its card says where it would go, and merging it as ever is refused.
    assert trees.merged == [] and (tree.state, tree.reason, tree.pr_target()["repository"]) == ("held", "pr_approval", target)
    with pytest.raises(ValueError, match="pr_confirmation_required"):
        await agents.land_tree(tree.id)


@pytest.mark.parametrize("gone", ["its-session", "the-host"])
async def test_that_a_pull_request_was_asked_for_outlasts_whom_it_was_said_to(hosts, tmp_path, monkeypatch, gone: str):
    """It goes on in another session, or under the next host, and ends with nothing reported: left for the user, not merged."""
    target, held = "github.com/example/project", asyncio.Event()

    async def waits() -> None:
        await held.wait()

    host, trees, workdir, _one, two, members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [waits, say("never said"), finish()]],
    )
    agents, cid = host.task_agents, two.commission_id
    await wait_until(lambda: len(members["broken links"].requests) >= 2, what="it being at its next request")
    session = agents._sessions[cid]
    session.pr_repository = target
    await host.ledger.update_tree(agents._tree_of[cid], pr_repository=target, pr_remote="origin", pr_base_branch="main", pr_optional=1)
    # What it reported so was kept back, as more was to be said to it.
    await agents._note_pr_asked(session.session_id, True)
    await agents._reported_too_soon(session, {"status": "ready", "summary": "links repaired"})
    if gone == "the-host":
        await host.shutdown()
        host, _others = _host(hosts, tmp_path, ScriptedLLM([[say("tidied"), finish()]]))
        host.task_agents.worktrees = host.task_agents.families._worktrees = trees
        await host.ledger.open()
        assert (await host.ledger.get(cid)).status == "failed"
    else:
        members["broken links"].turns[:] = [[say("tidied"), finish()]]
        await agents.interrupt(cid, "its runtime is started again")
        await wait_until(lambda: cid not in agents._sessions, what="its session being gone")
        host.release.set()
    assert await host.tell(cid, "go on")
    await wait_status(host, cid, "blocked")
    (tree,) = await host.ledger.trees()
    assert trees.merged == [] and not (workdir / "links.txt").exists()
    assert (tree.state, tree.reason, tree.pr_target()["repository"]) == ("held", "pr_approval", target)


@pytest.mark.parametrize(("opened", "goes_on"), [(True, "opened"), (False, "merged"), (False, "opened")])
async def test_a_pull_request_the_user_opens_where_none_was_asked_for_is_their_own(hosts, tmp_path, monkeypatch, opened, goes_on):
    """By what they filled in; and where it cannot be opened, all they could do before they can do yet."""
    from nekopower.host.worktrees import PullRequest

    target, given = "github.com/example/project", []
    host, trees, workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await ledger.update_tree(tree.id, pr_repository=target, pr_remote="origin", pr_base_branch="main", pr_optional=1)
    merges = trees.merge_back

    async def merged(worktree: Any, landing: Any = None) -> Any:
        given.append(landing)
        if landing is None:
            return await merges(worktree)
        return MergeResult("landed", branch=landing.branch, pr_url=f"https://{target}/pull/7") if opened else MergeResult("failed", detail="refused")

    monkeypatch.setattr(trees, "merge_back", merged)
    mine = PullRequest(title="Links", branch="feature/links", base_branch="develop", draft=False)
    answer = await agents.land_tree(tree.id, landing=mine)
    assert given == [mine] and answer["status"] == ("landed" if opened else "failed")
    if opened:
        assert (await ledger.get(two.commission_id)).status == "done"
        return
    if goes_on == "merged":
        assert (await agents.land_tree(tree.id))["status"] == "landed" and (workdir / "links.txt").exists()
        return
    # Its task agent may ask for one yet.
    row = await ledger.get_tree(tree.id)
    assert (row.pr_repository, row.pr_optional, row.pr_asked) == (target, 1, 0)


@pytest.mark.parametrize(("stands", "asked", "then"), [
    (("there", 1, 0), True, ("there", 0, 1)), (("there", 1, 0), False, ("there", 1, 0)),
    (("there", 0, 1), True, ("there", 0, 1)), (("there", 0, 1), False, ("there", 1, 0)),
    # As its project or the user has it: no report changes that.
    (("there", 0, 0), True, ("there", 0, 0)), (("there", 0, 0), False, ("there", 0, 0)),
    # One that can go by none any more: that it was asked for is noted, for the user to be told; also by a session
    # that was offered none, going on after that.
    (("", 0, 0), True, ("", 0, 1)), (("", 0, 0), False, ("", 0, 0)), (("", 0, 1), False, ("", 0, 0)),
])
async def test_what_a_report_says_of_a_pull_request_changes_only_what_a_report_may(hosts, tmp_path, stands, asked, then):
    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    agents, ledger = host.task_agents, host.ledger
    row = await ledger.add_tree(
        id="t1", project_dir="p", path="w", workdir="w", pr_repository=stands[0], pr_optional=stands[1], pr_asked=stands[2],
    )
    agents._held_by["s1"], agents._tree_of["c1"] = "c1", row.id
    agents._sessions["c1"] = types.SimpleNamespace(pr_repository=stands[0])
    try:
        await agents._note_pr_asked("s1", asked)
    finally:
        agents._sessions.pop("c1"), agents._held_by.pop("s1"), agents._tree_of.pop("c1")
    row = await ledger.get_tree("t1")
    assert (row.pr_repository, row.pr_optional, row.pr_asked) == then and row.by_pr is (then[0] == "there" and not then[1])


@pytest.mark.parametrize(("stands", "fails"), [(("", 0, 1), "merging"), (("there", 1, 0), "a-clash")])
async def test_what_could_not_be_merged_at_the_users_word_may_go_every_way_it_might_before(hosts, tmp_path, monkeypatch, stands, fails):
    host, trees, _workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await ledger.update_tree(
        tree.id, pr_repository=stands[0], pr_optional=stands[1], pr_asked=stands[2], pr_remote="origin", pr_base_branch="main",
    )
    if fails == "merging":

        async def broken(*_args: Any, **_more: Any) -> Any:
            raise OSError("the disk is full")

        monkeypatch.setattr(trees, "merge_back", broken)
    else:
        trees.results, trees.fail_prepare = [MergeResult("conflict", conflicts=("links.txt",))], WorktreeError("git_failed", "in use")
    assert (await agents.land_tree(tree.id))["status"] == "failed"
    row = await ledger.get_tree(tree.id)
    assert (row.state, row.pr_repository, row.pr_optional, row.pr_asked) == ("unlanded", *stands)


@pytest.mark.parametrize("comes_to", ["landed", "there-already", "a-clash", "failed"])
async def test_the_user_may_have_merged_what_its_task_agent_wanted_a_pull_request_of(hosts, tmp_path, comes_to):
    """At their word alone. It goes by none after that, whatever was asked for; where nothing was merged, it might as before."""
    target = "github.com/example/project"
    host, trees, workdir, _one, two, members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    tree = await ledger.update_tree(tree.id, pr_repository=target, pr_remote="origin", pr_base_branch="main", pr_asked=1)
    assert tree.to_json()["pr_asked"] is True
    with pytest.raises(ValueError, match="pr_confirmation_required"):
        await agents.land_tree(tree.id)
    if comes_to == "failed":
        trees.results = [MergeResult("failed", detail="the disk is full")]
    if comes_to == "there-already":
        trees.results = [MergeResult("unchanged", skipped=("big.bin",))]
    if comes_to == "a-clash":
        trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
        members["broken links"].turns[:] = [[say("merged"), finish()]]
    answer = await host.land_worktree(tree.id, instead_of_pr=True)
    if comes_to == "there-already":
        # It stays for what is never carried over, and goes on from what its project has: no pull request would have all of it.
        row = await ledger.get_tree(tree.id)
        assert (answer["status"], answer["skipped"]) == ("unchanged", ["big.bin"])
        assert (row.state, row.reason, row.no_pr_any_more, row.pr_asked) == ("unlanded", "skipped", True, 0)
        return
    if comes_to == "failed":
        row = await ledger.get_tree(tree.id)
        assert answer["status"] == "failed" and not (workdir / "links.txt").exists()
        assert (row.state, row.pr_repository, row.pr_optional, row.pr_asked) == ("unlanded", target, 0, 1)
        return
    if comes_to == "a-clash":
        # Its task agent merges what clashed, and is not taken for one that wants what it can no longer have.
        assert (answer["status"], answer["resolving"]) == ("conflict", True)
        row = await ledger.get_tree(tree.id)
        assert row is None or (row.no_pr_any_more, row.pr_asked) == (True, 0)
        await wait_until(lambda: tree.id not in agents._trees_in_hand, what="its decision being through")
        return
    assert answer["status"] == "landed" and (workdir / "links.txt").exists()
    assert (await ledger.get(two.commission_id)).status == "done" and await ledger.get_tree(tree.id) is None


async def test_what_clashed_when_merged_instead_and_is_taken_up_by_nobody_is_the_users_to_merge_again(hosts, tmp_path, monkeypatch):
    """It goes on from what is in the project's directory by then, so that no pull request of before would have all of it: it stays without one."""
    host, trees, workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await ledger.update_tree(tree.id, pr_repository="github.com/example/project", pr_remote="origin", pr_base_branch="main", pr_asked=1)
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]

    async def nobody(_commission_id: str) -> bool:
        return False

    monkeypatch.setattr(agents, "_take_up_again", nobody)
    answer = await host.land_worktree(tree.id, instead_of_pr=True)
    assert (answer["status"], answer["resolving"], answer["conflicts"]) == ("conflict", False, ["links.txt"])
    row = await ledger.get_tree(tree.id)
    assert (row.state, row.reason, row.no_pr_any_more, row.pr_asked) == ("unlanded", "conflict", True, 0)
    # Merged like any other from here on.
    assert (await host.land_worktree(tree.id))["status"] == "landed" and (workdir / "links.txt").exists()
    assert (await ledger.get(two.commission_id)).status == "done" and await ledger.get_tree(tree.id) is None


async def test_what_clashed_when_merged_instead_is_not_merged_with_its_marks_where_that_was_cut_off(hosts, tmp_path, monkeypatch):
    """Its files hold the marks before its row says where it went from there: which of them clashed is on record by then."""
    host, trees, workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await ledger.update_tree(tree.id, pr_repository="github.com/example/project", pr_remote="origin", pr_base_branch="main", pr_asked=1)
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]

    async def cut_off(worktree: Any, _conflict: Any) -> Any:
        (worktree.path / "links.txt").write_text("<<<<<<< project\nbroken\n=======\nrepaired\n>>>>>>> worktree\n", encoding="utf-8")
        raise asyncio.CancelledError

    async def nobody(_commission_id: str) -> bool:
        return False

    monkeypatch.setattr(trees, "prepare_conflicts", cut_off)
    monkeypatch.setattr(agents, "_take_up_again", nobody)
    with pytest.raises(asyncio.CancelledError):
        await host.land_worktree(tree.id, instead_of_pr=True)
    tried = len(trees.merged)
    answer = await host.land_worktree(tree.id, instead_of_pr=True)
    assert (answer["status"], answer["conflicts"]) == ("conflict", ["links.txt"])
    assert len(trees.merged) == tried and not (workdir / "links.txt").exists()


@pytest.mark.parametrize("by", ["the host", "the user", "the user, for a branch"])
async def test_what_clashed_is_not_merged_with_its_marks_where_the_host_was_gone_before_the_rest_of_it(hosts, tmp_path, monkeypatch, by):
    """Its files hold the marks, and the next host has to know that: merged as they are, they would be in the project's."""
    from nekopower.host.worktrees import BranchCommit

    host, trees, workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired")],
    )
    clash, marked = MergeResult("conflict", conflicts=("links.txt",)), asyncio.Event()

    async def cut_off(worktree: Any, _conflict: Any) -> Any:
        (worktree.path / "links.txt").write_text("<<<<<<< project\nbroken\n=======\nrepaired\n>>>>>>> worktree\n", encoding="utf-8")
        marked.set()
        await asyncio.Event().wait()

    if by == "the host":
        trees.results = [clash]
        monkeypatch.setattr(trees, "prepare_conflicts", cut_off)
        host.release.set()
        await asyncio.wait_for(marked.wait(), 30)
    else:
        await host.set_landing_settings(mode="ask")
        host.release.set()
        await wait_status(host, two.commission_id, "blocked")
        (tree,) = await host.ledger.trees()
        agents = host.task_agents
        await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
        trees.results = [clash]
        monkeypatch.setattr(trees, "prepare_conflicts", cut_off)
        landing = BranchCommit(branch="links", message="repair the links") if by.endswith("branch") else None
        landed = asyncio.ensure_future(host.land_worktree(tree.id, landing=landing))
        await asyncio.wait_for(marked.wait(), 30)
        landed.cancel()
        await asyncio.wait([landed])
    await host.shutdown()

    host, _others = _host(hosts, tmp_path, ScriptedLLM([]))
    host.task_agents.worktrees = host.task_agents.families._worktrees = trees
    await host.ledger.open()
    await host.task_agents.reconcile_trees()
    (tree,), tried = await host.ledger.trees(), len(trees.merged)
    answer = await host.land_worktree(tree.id)
    assert (answer["status"], answer["conflicts"]) == ("conflict", ["links.txt"])
    assert len(trees.merged) == tried and not (workdir / "links.txt").exists()


@pytest.mark.parametrize(("stands", "refused"), [
    # As its project or the user has it: that is not its task agent's to be overruled in here.
    ({"pr_asked": 0}, "pr_confirmation_required"),
    # There is one already: what was changed since goes there, or it is let go.
    ({"pr_asked": 1, "pr_url": "https://github.com/example/project/pull/7"}, "pr_update_confirmation_required"),
])
async def test_what_is_to_go_by_a_pull_request_all_the_same_is_not_merged_instead(hosts, tmp_path, stands, refused):
    host, trees, _workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    tree = await ledger.update_tree(tree.id, pr_repository="github.com/example/project", pr_remote="origin", pr_base_branch="main", **stands)
    assert "pr_asked" not in tree.to_json()
    with pytest.raises(ValueError, match=refused):
        await agents.land_tree(tree.id, instead_of_pr=True)
    assert trees.merged == []


async def test_a_target_that_is_named_holds_also_where_a_merge_instead_is_asked_for(hosts, tmp_path, monkeypatch):
    from nekopower.host.worktrees import PullRequest

    host, trees, _workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await host.ledger.trees()
    agents, given = host.task_agents, []
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await host.ledger.update_tree(tree.id, pr_repository="github.com/example/project", pr_remote="origin", pr_base_branch="main", pr_asked=1)

    async def merged(_worktree: Any, landing: Any = None) -> Any:
        given.append(type(landing))
        return MergeResult("failed", detail="refused")

    monkeypatch.setattr(trees, "merge_back", merged)
    await host.land_worktree(tree.id, landing=PullRequest(title="Links"), instead_of_pr=True)
    assert given == [PullRequest]


@pytest.mark.parametrize(("noted", "answers"), [
    # A pull request clashed, and what clashed is still to be merged for it.
    ("has_pending_delivery", True),
    # It was opened, and the host went away before it had that on record.
    ("delivered_pr_url", "https://github.com/example/project/pull/7"),
    ("delivered_pr_url", OSError("the notes cannot be read")),
])
async def test_what_a_pull_request_was_begun_of_is_not_merged_instead_and_may_go_by_it_yet(hosts, tmp_path, monkeypatch, noted, answers):
    target = "github.com/example/project"
    host, trees, _workdir, _one, two, _members = await _two_members(
        hosts, tmp_path, [_write("links.txt", "repaired"), [say("done"), finish()]],
    )
    agents, ledger = host.task_agents, host.ledger
    await host.set_landing_settings(mode="ask")
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    (tree,) = await ledger.trees()
    await wait_until(lambda: tree.id not in agents._tree_of.values() and tree.id not in agents._trees_in_hand, what="its landing being through")
    await ledger.update_tree(tree.id, pr_repository=target, pr_remote="origin", pr_base_branch="main", pr_asked=1, conflicts=("links.txt",))

    async def told(_worktree: Any) -> Any:
        if isinstance(answers, Exception):
            raise answers
        return answers

    monkeypatch.setattr(trees, noted, told, raising=False)
    before = await ledger.get_tree(tree.id)
    with pytest.raises(ValueError, match="pr_begun"):
        await agents.land_tree(tree.id, instead_of_pr=True)
    after = await ledger.get_tree(tree.id)
    assert trees.merged == [] and (after.state, after.pr_repository, after.pr_asked) == (before.state, target, 1)


async def test_that_a_pull_request_waits_for_the_user_is_told_whatever_was_wished_of_an_earlier_report(hosts, tmp_path):
    """What was done so far might be told quietly; that is how the commission ends, and not that it is the user's turn."""
    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    agents, done = host.task_agents, []
    agents._reported["c1"], agents._tree_of["c1"] = {"status": "ready", "summary": "links repaired", "delivery": "silent"}, "t1"
    agents._replace_done, agents._landings["c1"] = lambda _commission, kept: done.append(kept), object()
    try:
        assert await agents._lands_first(types.SimpleNamespace(commission_id="c1", sent=1), text="tidied", reason="reported")
        agents._dones["c1"] = done[0]
        assert agents._run_over_in_tree(types.SimpleNamespace(commission_id="c1", sent=2, idle=False), {"text": "and more"})
    finally:
        for kept in (agents._reported, agents._tree_of, agents._landings, agents._dones):
            kept.clear()
    assert [each.delivery for each in done] == [None, None]


def _slow_to_stop(hold: asyncio.Event, gone: asyncio.Event | None = None) -> Any:
    """A step of a run that is over a while after it was told to stop: a second, or when ``gone`` is set."""

    async def stubborn() -> None:
        try:
            await hold.wait()
        except asyncio.CancelledError:
            if gone is None:
                await asyncio.sleep(1.0)
            else:
                await asyncio.wait_for(gone.wait(), 30)
            raise

    return stubborn


def _stops_without_waiting(host: Any) -> None:
    """Have the session of a task agent another one started closed without waiting until its run is over.

    As with a runtime that answers a close at once and ends the run in its own time (dsh's does):
    whoever stopped the task agent goes on while it is still on its way out. (The in-process
    runtime of these tests answers a close once the run is over.)
    """
    close = host.task_agents._close_session
    closing: list[asyncio.Future[Any]] = []

    async def close_session(session: Any) -> None:
        commission = await host.ledger.get(session.commission_id)
        if commission is None or commission.parent_id is None:
            await close(session)
        else:
            closing.append(asyncio.ensure_future(close(session)))

    host.task_agents._close_session = close_session


async def test_a_task_agent_a_member_started_in_its_worktree_is_stopped_before_what_they_changed_is_merged(hosts, tmp_path):
    hold, gone = asyncio.Event(), asyncio.Event()
    # Its run is over once ``gone`` is set, not after a time: it is still on its way out when
    # the one that stopped it says it is done, however long that one takes to say so.
    helper = ScriptedLLM([[_slow_to_stop(hold, gone), *_write("styles.css", "half")]])
    still_at_it: list[bool] = []

    async def until_it_works() -> None:
        await wait_until(lambda: len(helper.requests) >= 1, what="the task agent it started being at work")

    async def as_it_says_it_is_done() -> None:
        (child,) = await host.ledger.select(parent_id=two.commission_id)
        still_at_it.append(host.task_agents._at_it(child.id))
        gone.set()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            [call("subagent", {"description": "styles", "prompt": "Tidy the stylesheet. PART-STYLES"}), finish("tool_calls")],
            # It stops the one it started, which is at work, and says then that it is done. (Said with
            # that one at work, it would be refused.) That one's run is over a while after it was stopped.
            [until_it_works, call("more_tools", {"tool": "interrupt_agent", "arguments": {"agent": "agent-1"}}), finish("tool_calls")],
            [as_it_says_it_is_done, *_report("links repaired")],
        ],
        **{"PART-STYLES": helper},
    )
    _stops_without_waiting(host)
    seen: dict[str, Any] = {}
    merge_back = trees.merge_back

    async def merging(worktree: Any, landing: Any = None) -> Any:
        (child,) = await host.ledger.select(parent_id=two.commission_id)
        live = host.task_agents._sessions.get(child.id)
        seen.update(status=child.status, at_it=live is not None and not live.idle)
        return await merge_back(worktree, landing)

    trees.merge_back = merging
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    # Stopped, and still on its way out as the commission said it is done: out of the worktree before that was read.
    assert still_at_it == [True] and seen == {"status": "cancelled", "at_it": False}
    hold.set()


async def test_held_back_for_the_user_the_files_that_clashed_last_stay_on_record(hosts, tmp_path):
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "mine"), _report("links repaired"), [wait, *_write("links.txt", "both")], _report("merged")],
    )
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
    host.release.set()
    await wait_until(lambda: len(members["broken links"].requests) == 3, what="it merging what clashed")
    # The user wants to be asked first from now on.
    await host.set_landing_settings(mode="ask")
    hold.set()
    await wait_status(host, two.commission_id, "blocked")

    (tree,) = await host.ledger.trees()
    # What clashed is still looked at for markers when the user has it landed.
    assert (tree.state, tree.reason, tree.conflicts) == ("held", "ask", ("links.txt",))


async def test_a_worktree_is_looked_at_for_changes_once_the_run_that_was_stopped_is_over(hosts, tmp_path):
    hold = asyncio.Event()
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "half"), [_slow_to_stop(hold), *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second one at work")
    seen: list[bool] = []
    has_changes = trees.has_changes

    async def looking(worktree: Any) -> bool:
        live = host.task_agents._sessions.get(two.commission_id)
        seen.append(live is not None and not live.idle)
        return await has_changes(worktree)

    trees.has_changes = looking
    assert await host.abort(two.commission_id)
    await wait_until(lambda: seen, what="its worktree being looked at")
    assert seen == [False]
    await wait_until(lambda: not host.task_agents._tree_tasks, what="that being through")
    hold.set()
    host.release.set()


async def test_a_worktree_that_cannot_be_opened_this_moment_is_not_taken_for_one_that_is_gone(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"), _write("more.txt"), _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    # As after the host was started anew, with git not answering just now.
    manager = host.task_agents
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True

    # Gone through as the host starts, it stays on record as it is.
    assert await manager.reconcile_trees() == {"removed": [], "kept": [tree.id]}
    assert await host.ledger.get_tree(tree.id) == tree and trees.removed == []
    # It cannot be landed now, and is not said to be gone.
    with pytest.raises(ValueError, match="not_opened"):
        await host.land_worktree(tree.id)
    # Nor is it said to be discarded: nothing of it could be removed, and it stays on record.
    with pytest.raises(ValueError, match="not_opened"):
        await host.discard_worktree(tree.id)
    assert await host.ledger.get_tree(tree.id) == tree and await _events(host, two.commission_id, "tree_discarded") == []
    assert (await host.ledger.get(two.commission_id)).status == "blocked"
    # Its commission is not given another worktree in its place: it does not go on, and what it changed stays.
    await host.tell(two.commission_id, "every page")
    failed = await wait_status(host, two.commission_id, "failed")
    assert "cannot be opened just now" in failed.status_reason
    assert await _events(host, two.commission_id, "tree_lost") == [] and len(trees.made) == 1
    assert await host.ledger.get_tree(tree.id) is not None and (Path(tree.workdir) / "links.txt").exists()

    trees.fail_open = False
    await wait_until(lambda: host.task_agents._held_by == {}, what="every session being let go")
    assert await host.tell(two.commission_id, "every page")
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()


async def test_a_worktree_its_commission_goes_on_in_is_not_decided_on(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    # Its commission was taken up again this moment, and its row does not say so yet.
    host.task_agents._tree_of[two.commission_id] = tree.id
    for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
        with pytest.raises(ValueError, match="at_work"):
            await decide(tree.id)
    assert tree.id not in host.task_agents._trees_in_hand and trees.removed == []
    del host.task_agents._tree_of[two.commission_id]
    assert (await host.land_worktree(tree.id))["status"] == "landed"


async def test_a_commission_that_failed_goes_back_to_merge_what_clashes_at_the_users_word(hosts, tmp_path):
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [WorktreeError("git went away")])
    (tree,) = await host.ledger.trees()
    # As one that a host which ended under it left: failed, with what it changed kept.
    await host.ledger.transition(two.commission_id, "failed", reason="the host ended while it was worked on")
    members["broken links"].turns.extend([_write("links.txt", "both"), _report("merged by hand")])
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]

    answer = await host.land_worktree(tree.id)

    assert (answer["status"], answer["resolving"]) == ("conflict", True)
    done = await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "both" and done.result_summary.startswith("merged by hand")
    assert await host.ledger.trees() == []


def _end_fails_once(host: Any, commission_id: str) -> None:
    """Have putting a commission down as done fail once, as with a ledger that cannot be written this moment."""
    manager = host.task_agents
    end = manager._end
    failed: list[bool] = []

    async def failing(ended: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if ended == commission_id and status == "done" and not failed:
            failed.append(True)
            raise RuntimeError("the ledger cannot be written")
        return await end(ended, status, *args, **kwargs)

    manager._end = failing


@pytest.mark.parametrize("by", ["the host", "the user"])
async def test_a_commission_whose_end_cannot_be_put_on_record_once_it_landed_is_not_left_at_work(hosts, tmp_path, by):
    if by == "the host":
        host, trees, workdir, one, two, _members = await _two_members(
            hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
        )
        _end_fails_once(host, two.commission_id)
        host.release.set()
    else:
        clash = MergeResult("conflict", conflicts=("links.txt",))
        host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
        (tree,) = await host.ledger.trees()
        trees.merged.clear()
        _end_fails_once(host, two.commission_id)
        assert (await host.land_worktree(tree.id))["status"] == "landed"

    failed = await wait_status(host, two.commission_id, "failed")
    assert failed.status_reason == "what came of it could not be put on record"
    # What it changed is in the project, merged once, and its worktree is gone.
    assert (workdir / "links.txt").exists() and len(trees.merged) == 1 and await host.ledger.trees() == []
    await wait_until(lambda: two.commission_id not in host.task_agents._tree_of, what="its worktree being forgotten")


@pytest.mark.parametrize("owed", [False, True], ids=["written", "owed"])
@pytest.mark.parametrize("at", range(6))
async def test_what_is_said_as_a_landing_is_put_down_as_failed_takes_it_up_again(hosts, tmp_path, monkeypatch, at, owed):
    """That it is done could not be written, and its worktree is gone. Said at whichever look at the ledger from then on, it is heard, by a run nobody cuts off."""
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    host, trees, workdir, _one, two, members = await _two_members(hosts, tmp_path, second=[
        _write("links.txt", "repaired"), _report("links repaired"), _write("more.txt", "as well"), _report("that as well"),
    ])
    agents, looks, said, runs, moves = host.task_agents, [], [], host.ledger.run, host.task_agents._reporter.transition
    _end_fails_once(host, two.commission_id)
    end = agents._end

    async def ends(ended: str, status: str, *args: Any, **values: Any) -> Any:
        if ended == two.commission_id and status == "done" and not looks:
            looks.append(0)
        return await end(ended, status, *args, **values)

    async def looking(work: Any, **values: Any) -> Any:
        if looks and not said:
            looks.append(1)
            if len(looks) == at + 2:
                said.append(asyncio.ensure_future(host.tell(two.commission_id, "and that as well")))
        return await runs(work, **values)

    async def moving(commission_id: str, status: str, **values: Any) -> Any:
        if owed and commission_id == two.commission_id and status == "failed" and len(looks) < 40:
            looks.extend([1] * 10)
            raise OSError("the disk is full")
        return await moves(commission_id, status, **values)

    monkeypatch.setattr(agents, "_end", ends)
    monkeypatch.setattr(host.ledger, "run", looking)
    monkeypatch.setattr(agents._reporter, "transition", moving)
    host.release.set()
    await wait_until(lambda: said and said[0].done(), what="that being taken")
    assert said[0].result()
    await wait_status(host, two.commission_id, "done")
    assert str(members["broken links"].requests[-1]).count("and that as well") == 1
    assert (workdir / "links.txt").exists() and (workdir / "more.txt").exists()
    await wait_until(lambda: two.commission_id not in agents._tree_of, what="its worktree being forgotten")


async def test_one_that_is_at_work_on_what_clashed_is_not_stopped_over_what_could_not_be_written_after_that(hosts, tmp_path, monkeypatch):
    """It was told what clashed, and whoever told it failed right after: its next end lands it."""
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, _one, two, members = await _two_members(hosts, tmp_path, second=[
        _write("links.txt", "repaired"), _report("links repaired"), [wait, *_write("links.txt", "both")], _report("merged by hand"),
    ])
    trees.results, agents = [MergeResult("conflict", conflicts=("links.txt",))], host.task_agents
    says, told = agents._say_to, []

    async def saying(commission_id: str, *args: Any, **values: Any) -> Any:
        said = await says(commission_id, *args, **values)
        if commission_id == two.commission_id and not told:
            told.append(said)
            await wait_until(lambda: len(members["broken links"].requests) >= 3, what="it being at work on that")
            raise OSError("the disk is full")
        return said

    monkeypatch.setattr(agents, "_say_to", saying)
    host.release.set()
    await wait_until(lambda: told and two.commission_id not in agents._landings, what="its landing being given up")
    assert (await host.ledger.get(two.commission_id)).status == "working"
    hold.set()
    done = await wait_status(host, two.commission_id, "done")
    assert done.result_summary.startswith("merged by hand") and (workdir / "links.txt").read_text() == "both"


async def test_a_worktree_is_the_users_to_see_to_where_that_it_is_could_not_be_written_as_it_was(hosts, tmp_path, monkeypatch):
    """That its changes are left for the user could not be put on record, and its commission failed: nobody is at work in it any more."""
    host, trees, workdir, _one, two, _members = await _two_members(hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")])
    trees.results, updates, full = [MergeResult("failed", detail="links.txt could not be written")], host.ledger.update_tree, [1, 2]

    async def updating(tree_id: str, **values: Any) -> Any:
        if values.get("state") == "unlanded" and full:
            full.pop()
            raise OSError("the disk is full")
        return await updates(tree_id, **values)

    monkeypatch.setattr(host.ledger, "update_tree", updating)
    host.release.set()
    await wait_status(host, two.commission_id, "failed")
    await wait_until(lambda: two.commission_id not in host.task_agents._tree_of, what="its worktree being left")
    await wait_until(lambda: not host.task_agents._trees_in_hand, what="it being seen to")
    (tree,) = await host.ledger.trees()
    assert (await host.land_worktree(tree.id))["status"] == "landed" and (workdir / "links.txt").exists()


@pytest.mark.parametrize("reports", [True, False], ids=["reported", "just-ended"])
async def test_what_a_run_came_to_is_on_record_before_that_its_commission_is_done_with_it(hosts, tmp_path, monkeypatch, reports):
    """Whoever lands its changes writes nothing of its journal: a page has what was handed over with the report before the end."""
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    last = _report("links repaired") if reports else [say("links repaired"), finish()]
    host, _trees, _workdir, _one, two, _members = await _two_members(hosts, tmp_path, second=[_write("links.txt", "repaired"), last])
    manager, ledger, full = host.task_agents, host.ledger, []
    writes, over, later = ledger.append_events, manager._run_over_in_tree, manager._stands_later

    async def writing(commission_id: str, rows: Any) -> Any:
        # (Once it is worked on in its worktree: it was a leader's before that.)
        if commission_id == two.commission_id in manager._tree_of and any(row[0] in ("report", "ended") for row in rows):
            full[:] = full or [True]
        if commission_id == two.commission_id and full == [True]:
            raise OSError("the disk is full")
        return await writes(commission_id, rows)

    def well_again(then: Any) -> Any:
        # As late as it can be: as the landing is told that the run is over, or as this is left for later.
        def call(*args: Any) -> Any:
            if full:
                full[:] = [False]
            return then(*args)

        return call

    async def one(commission_id: str, kind: str, payload: Any = None) -> int:
        return (await writing(commission_id, [(kind, payload or {})]))[0]

    monkeypatch.setattr(ledger, "append_events", writing)
    monkeypatch.setattr(ledger, "append_event", one)
    monkeypatch.setattr(manager, "_run_over_in_tree", well_again(over))
    monkeypatch.setattr(manager, "_stands_later", well_again(later))
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    await manager.settle()
    assert full == [False]
    rows = [
        (event.type, event.payload.get("to") or event.payload.get("reason") or event.payload.get("status"))
        for event in await ledger.events(two.commission_id) if event.type in ("report", "ended", "status")
    ]
    before = rows[:rows.index(("status", "done"))]
    assert before[-1] == ("ended", "completed") and (("report", "ready") in before) is reports, rows


@pytest.mark.parametrize("lands", [True, False], ids=["landed", "left-for-the-user"])
async def test_a_commission_lets_its_place_go_though_nothing_of_how_its_landing_ended_can_be_written(hosts, tmp_path, monkeypatch, lands):
    """That it is done, that it waits for the user, that it failed: none of it. The last is written once the ledger can be."""
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.02)
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager, full = host.task_agents, [True]
    writes = manager._reporter.transition
    if not lands:
        await host.set_landing_settings(mode="ask")

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if full and commission_id == two.commission_id:
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def takes_anything() -> bool:
        return not full

    monkeypatch.setattr(manager._reporter, "transition", writing)
    monkeypatch.setattr(host.ledger, "takes_writes", takes_anything)
    host.release.set()
    await wait_until(lambda: manager._rows_owed, timeout=30, what="that it failed being owed")
    await wait_until(lambda: two.commission_id not in manager.running, timeout=30, what="its place being let go")
    assert (await host.ledger.get(two.commission_id)).status == "working"
    full.clear()
    failed = await wait_status(host, two.commission_id, "failed")
    assert failed.status_reason == "what came of it could not be put on record"
    assert len(trees.merged) == int(lands) and (workdir / "links.txt").exists() is lands


async def test_a_task_agent_stopped_while_its_worktree_cannot_be_opened_leaves_it_on_record(hosts, tmp_path):
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "half"), [wait, *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == 2, what="the second one at work")
    (tree,) = await host.ledger.trees()
    # The host has no hold of it any more, and git does not answer just now.
    host.task_agents._tree_handles.clear()
    trees.fail_open = True

    assert await host.abort(two.commission_id)
    await wait_until(lambda: two.commission_id not in host.task_agents._tree_of, what="its worktree being seen to")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="that being through")

    # Whether it holds changes could not be told: kept for the user, as one that does.
    (left,) = await host.ledger.trees()
    assert (left.state, left.reason) == ("unlanded", "stopped") and Path(tree.path).is_dir() and trees.removed == []
    hold.set()
    host.release.set()


async def test_a_worktree_the_user_sees_to_personally_is_not_taken_back_when_its_commission_goes_on(hosts, tmp_path):
    from nekopower.host.board import tree_of

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    assert two.commission_id in await host.task_agents._waits_in_tree()
    await host.keep_worktree(tree.id)
    # Seen to personally, it is not what its commission waits for the user over.
    assert two.commission_id not in await host.task_agents._waits_in_tree()
    mine = await host.ledger.get_tree(tree.id)
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    members["broken links"].turns.extend([[wait, *_write("more.txt", "more")], _report("all of them")])

    assert await host.tell(two.commission_id, "the other pages as well")
    await wait_until(lambda: len(trees.made) == 2, what="another worktree being made for it")
    await wait_status(host, two.commission_id, "working")

    # It goes on in one of its own, under another name; the user's is as the user left it.
    other = await host.ledger.get_tree(f"{tree.id}-2")
    assert other is not None and (other.state, other.commission_id) == ("active", two.commission_id)
    assert await host.ledger.get_tree(tree.id) == mine and mine.state == "kept"
    # Its card shows the one it works in, whichever is read first.
    commission = await host.ledger.get(two.commission_id)
    assert tree_of([mine, other], commission) == other and tree_of([other, mine], commission) == other
    # The run is at it in the one it works in, and not in the user's.
    await wait_until(lambda: len(members["broken links"].requests) == 6, what="it being at work again")
    assert await host.task_agents._still_at_it_in(other) and not await host.task_agents._still_at_it_in(mine)
    # A decision on the user's own is no reason to keep the commission, at work in the other, from
    # being ended with what started it.
    async with host.task_agents._tree_in_hand(mine.id, ("kept",)):
        assert two.commission_id not in await host.task_agents._waits_in_tree()
    hold.set()
    done = await wait_status(host, two.commission_id, "done")
    assert done.result_summary.startswith("all of them") and (workdir / "more.txt").read_text() == "more"
    # Nothing of the user's was merged, or removed.
    assert not (workdir / "links.txt").exists() and (Path(mine.workdir) / "links.txt").read_text() == "mine"
    assert await host.ledger.trees() == [mine] and trees.removed == [other.id]


@pytest.mark.parametrize("how", ["stopped meanwhile", "an error"])
async def test_a_start_that_comes_to_nothing_leaves_a_worktree_as_the_user_was_to_decide_on_it(hosts, tmp_path, how):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    transition = host.ledger.transition
    refused: list[str] = []

    async def stopped_meanwhile(commission_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and status == "working" and not refused:
            refused.append(status)
            if how == "an error":
                raise RuntimeError("the ledger cannot be written")
            return dataclasses.replace(await transition(commission_id, "blocked", reason="still"), applied=False)
        return await transition(commission_id, status, *args, **kwargs)

    host.ledger.transition = stopped_meanwhile
    await host.tell(two.commission_id, "try once more")
    await wait_until(lambda: refused and two.commission_id not in host.task_agents._tree_of, what="the start being given up")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")

    # Why it was not landed, and what clashed, still stand: the user decides on it as before.
    await wait_status(host, two.commission_id, "failed" if how == "an error" else "blocked")
    assert await host.ledger.get_tree(tree.id) == tree
    assert (tree.state, tree.reason, tree.rounds, tree.conflicts) == ("unlanded", "conflict", 3, ("links.txt",))
    assert (await host.land_worktree(tree.id))["status"] == "landed"


@pytest.mark.parametrize("kept", [False, True], ids=["one that waits for the user", "one the user sees to personally"])
async def test_a_decision_that_fails_after_the_merge_does_not_leave_the_worktree_as_being_landed(hosts, tmp_path, kept):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    if kept:
        await host.keep_worktree(tree.id)
    remove = host.task_agents._remove_tree

    async def failing(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("the ledger cannot be written")

    host.task_agents._remove_tree = failing
    with pytest.raises(RuntimeError, match="cannot be written"):
        await host.land_worktree(tree.id)

    # Merged, and not taken off the record: the user's to decide on again, at once (and still
    # the user's to see to personally, where it was).
    left = await host.ledger.get_tree(tree.id)
    assert (left.state, left.reason) == ("kept" if kept else "unlanded", "failed") and (workdir / "links.txt").exists()
    host.task_agents._remove_tree = remove
    assert await host.discard_worktree(tree.id) == {"removed": True}


async def test_a_worktree_left_to_the_user_as_its_commission_was_about_to_go_on_is_the_users(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    members["broken links"].turns.extend([_write("more.txt", "more"), _report("all of them")])
    # The user's decision on it is being carried out as the commission is taken up again.
    host.task_agents._trees_in_hand.add(tree.id)
    telling = asyncio.ensure_future(host.tell(two.commission_id, "the other pages as well"))
    await asyncio.sleep(0.6)
    assert trees.made == [Path(tree.path)] and len(members["broken links"].requests) == 5
    await host.ledger.update_tree(tree.id, state="kept")
    host.task_agents._trees_in_hand.discard(tree.id)

    assert await telling
    await wait_status(host, two.commission_id, "done")
    # It went on in another, and the user's was not merged.
    assert len(trees.made) == 2 and (workdir / "more.txt").exists() and not (workdir / "links.txt").exists()
    assert [(item.id, item.state) for item in await host.ledger.trees()] == [(tree.id, "kept")]


async def test_a_worktree_being_landed_at_the_users_word_keeps_its_commission_from_being_stopped_with_its_parent(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    trees.gate = asyncio.Event()
    trees.merging.clear()
    landing = asyncio.ensure_future(host.land_worktree(tree.id))
    await asyncio.wait_for(trees.merging.wait(), 10)

    # On record as being landed, which is not waiting for the user any more: still one of those
    # that are not ended with what started them.
    assert (await host.ledger.get_tree(tree.id)).state == "landing"
    assert two.commission_id in await manager._waits_in_tree()
    trees.gate.set()
    assert (await landing)["status"] == "landed"
    assert two.commission_id not in await manager._waits_in_tree()


async def test_a_worktree_its_commission_is_finding_again_is_passed_by_as_the_host_starts(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"), _write("more.txt"), _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    # As after the host was started anew: nothing of it is in hand, and git is slow to open it.
    manager = host.task_agents
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.open_gate = asyncio.Event()

    telling = asyncio.ensure_future(host.tell(two.commission_id, "every page"))
    await asyncio.wait_for(trees.opening.wait(), 10)
    # Its commission took it and is still finding it again: not gone through as one that was left.
    assert await asyncio.wait_for(manager.reconcile_trees(), 5) == {"removed": [], "kept": []}
    trees.open_gate.set()
    assert await telling
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()


async def test_a_card_shows_that_its_commission_waits_for_the_user_though_its_worktree_is_at_work(hosts, tmp_path):
    from nekopower.host.board import card_of

    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "mine"), _report("links repaired"), [wait, *_report("merged")]]
    )
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
    host.release.set()
    await wait_until(lambda: len(members["broken links"].requests) == 3, what="it merging what clashed")
    (tree,) = await host.ledger.trees()
    commission = await host.ledger.get(two.commission_id)
    session = await host.ledger.get_session(commission.session_id)
    assert tree.state == "resolving" and card_of(session, commission, (), None, None, tree=tree)["state"] == "resolving"
    # It asks the user something while it merges: the card says that it waits.
    asking = dataclasses.replace(commission, status="waiting_user")
    assert card_of(session, asking, (), None, None, tree=tree)["state"] == "waiting_user"
    hold.set()
    await wait_status(host, two.commission_id, "done")


async def test_a_worktree_being_seen_to_after_its_run_is_not_gone_on_in_until_that_is_through(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"), _write("more.txt"), _report("all of them")],
    )
    # Looking whether it holds changes takes a while.
    trees.changes_gate = asyncio.Event()
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await asyncio.wait_for(trees.checking.wait(), 10)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    assert tree.id in manager._trees_in_hand and tree.state == "active"

    # The user says more to it meanwhile: it does not go on in the worktree under the look.
    telling = asyncio.ensure_future(host.tell(two.commission_id, "every page"))
    await asyncio.sleep(0.8)
    assert len(members["broken links"].requests) == 2 and two.commission_id not in manager._tree_of
    trees.changes_gate.set()
    assert await telling
    done = await wait_status(host, two.commission_id, "done")

    # The same worktree, as the look left it: nothing was removed under the commission, and both files landed.
    assert trees.made == [Path(tree.path)] and trees.removed == [tree.id]
    assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()
    assert done.result_summary.startswith("all of them") and await host.ledger.trees() == []
    assert [item["reason"] for item in await _events(host, two.commission_id, "not_landed")] == ["stopped"]


async def test_a_worktree_taken_in_hand_as_its_commission_reads_it_again_is_waited_for(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    members["broken links"].turns.extend([_write("more.txt", "more"), _report("all of them")])
    manager = host.task_agents
    get_tree = host.ledger.get_tree
    taken: list[str] = []

    async def taken_meanwhile(tree_id: str) -> Any:
        row = await get_tree(tree_id)
        if not taken:
            # Somebody takes it in hand while the commission that is taken up again reads its row.
            taken.append(tree_id)
            manager._trees_in_hand.add(tree_id)
        return row

    host.ledger.get_tree = taken_meanwhile
    telling = asyncio.ensure_future(host.tell(two.commission_id, "the other pages as well"))
    await wait_until(lambda: taken, what="its row being read")
    await asyncio.sleep(0.6)
    # Not its own while it is in another hand: it has not gone on in it.
    assert two.commission_id not in manager._tree_of and len(members["broken links"].requests) == 5
    manager._trees_in_hand.discard(tree.id)
    assert await telling
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "more.txt").exists() and await host.ledger.trees() == []


async def test_a_worktree_that_stands_otherwise_once_it_was_looked_at_after_its_run_is_not_written_over(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "half"), _report("which pages?", status="blocked")]
    )
    trees.changes_gate = asyncio.Event()
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await asyncio.wait_for(trees.checking.wait(), 10)
    (tree,) = await host.ledger.trees()
    # It was put on record otherwise while the look took its time.
    await host.ledger.update_tree(tree.id, state="kept")
    trees.changes_gate.set()
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")

    assert (await host.ledger.get_tree(tree.id)).state == "kept" and tree.id not in host.task_agents._trees_in_hand
    assert await _events(host, two.commission_id, "not_landed") == []


async def test_what_was_left_over_is_looked_at_though_the_host_was_first_used_with_no_loop_running(hosts, tmp_path):
    host, trees = _host(hosts, tmp_path, ScriptedLLM([]))
    home = tmp_path / "site"
    home.mkdir()
    await host.space.touch_project("Site", workdir=str(home))
    path = host.paths.worktrees_dir() / "leftclean"
    path.mkdir(parents=True)
    await host.ledger.add_tree(id="leftclean", project="Site", project_dir=str(home), path=str(path), workdir=str(path), state="active")
    # As after it was first used before any loop ran: in use, and nothing gone through yet.
    host._used = True
    assert host._trees_looked_at is None

    assert [item["id"] for item in await host.worktrees()] == ["leftclean"]
    looked = host._trees_looked_at
    await asyncio.wait_for(looked, 10)
    assert await host.worktrees() == [] and trees.removed == ["leftclean"]
    # Once: used again, it is not gone through anew.
    assert host._trees_looked_at is looked and trees.reconciled == [str(home)]


async def test_asked_first_what_was_said_to_it_meanwhile_is_done_before_it_is_held_back(hosts, tmp_path):
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), _report("links repaired"),
                _write("sitemap.txt", "new"), _report("the sitemap is there as well")],
    )
    await host.set_landing_settings(mode="ask")
    manager = host.task_agents
    get = manager.landing.get
    reading, read = asyncio.Event(), asyncio.Event()

    async def slow() -> Any:
        # The setting takes a while to read, the first time.
        if not reading.is_set():
            reading.set()
            await read.wait()
        return await get()

    manager.landing.get = slow
    await asyncio.wait_for(reading.wait(), 10)
    assert await host.tell(two.commission_id, "write the sitemap anew as well")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="it being at work again")
    read.set()
    held = await wait_status(host, two.commission_id, "blocked")

    # Held back once, with all it changed, told with what it said last.
    assert held.result_summary.startswith("the sitemap is there as well")
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("held", "ask") and (Path(tree.workdir) / "sitemap.txt").exists()
    assert len(await _events(host, two.commission_id, "landing_held")) == 1 and trees.merged == []
    host.release.set()


async def test_a_worktree_is_not_the_users_to_decide_on_before_its_commission_is_put_down_as_stuck(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    trees.results = [MergeResult("failed", detail="the disk is full")]
    manager = host.task_agents
    end = manager._end
    ending, go = asyncio.Event(), asyncio.Event()

    async def slow(commission_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and status == "blocked":
            ending.set()
            await go.wait()
        return await end(commission_id, status, *args, **kwargs)

    manager._end = slow
    host.release.set()
    await asyncio.wait_for(ending.wait(), 10)
    (tree,) = await host.ledger.trees()
    # On record as not landed, with its commission still at work: no decision is taken on it yet.
    assert tree.state == "unlanded" and (await host.ledger.get(two.commission_id)).status == "working"
    for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
        with pytest.raises(ValueError, match="busy"):
            await decide(tree.id)
    go.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: tree.id not in manager._trees_in_hand, what="its worktree being out of hand")
    assert (await host.land_worktree(tree.id))["status"] == "landed"
    await wait_status(host, two.commission_id, "done")


@pytest.mark.parametrize("decision", ["landed", "clashes", "clashes where it was merely left", "discarded", "reviewing"])
async def test_what_is_decided_on_a_worktree_the_user_kept_does_not_settle_a_commission_stuck_over_another(
    hosts, tmp_path, decision
):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (first,) = await host.ledger.trees()
    await host.keep_worktree(first.id)
    await host.set_landing_settings(mode="ask")
    members["broken links"].turns.extend([_write("more.txt", "more"), _report("all of them")])
    assert await host.tell(two.commission_id, "the other pages as well")

    async def second_held() -> Any:
        row = await host.ledger.get_tree(f"{first.id}-2")
        return row if row is not None and row.state == "held" else None

    await wait_until(second_held, what="its other worktree being held back")
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._trees_in_hand, what="nothing being in hand")
    second = await second_held()

    # The commission is stuck over the second one: what becomes of the first settles the first alone.
    requests = 7
    if decision == "landed":
        assert (await host.land_worktree(first.id))["status"] == "landed" and (workdir / "links.txt").exists()
        assert await host.ledger.get_tree(first.id) is None
    elif decision == "clashes":
        trees.results = [clash]
        answer = await host.land_worktree(first.id)
        assert (answer["status"], answer["resolving"]) == ("conflict", False)
        # Still the user's to see to personally: its commission does not go back into it.
        left = await host.ledger.get_tree(first.id)
        assert (left.state, left.reason, left.conflicts) == ("kept", "conflict", ("links.txt",))
    elif decision == "clashes where it was merely left":
        # (On record as one that was left, and not the user's to see to: nothing leaves a commission
        # a second worktree so today. Its commission is stuck over the other one all the same.)
        await host.ledger.update_tree(first.id, state="unlanded", reason="conflict")
        trees.results = [clash]
        answer = await host.land_worktree(first.id)
        assert (answer["status"], answer["resolving"]) == ("conflict", False)
        left = await host.ledger.get_tree(first.id)
        assert (left.state, left.reason) == ("unlanded", "conflict")
    elif decision == "reviewing":
        old_pr = await host.ledger.update_tree(
            first.id, state="pr_open", pr_repository="github.com/example/demo",
            pr_url="https://github.com/example/demo/pull/10",
        )
        assert not await host.ledger.awaits_project_pr(two.commission_id)
        members["broken links"].turns.extend([_write("third.txt", "in the second worktree"), _report("updated again")])
        assert await host.tell(two.commission_id, "one more page")
        await wait_until(lambda: (Path(second.workdir) / "third.txt").is_file(), what="work resuming in the second tree")
        await wait_status(host, two.commission_id, "blocked")
        assert await host.ledger.get_tree(first.id) == old_pr
        assert (await host.ledger.get(two.commission_id)).workdir == second.workdir
        second = await second_held()
        requests = 9
    else:
        assert await host.discard_worktree(first.id) == {"removed": True}
    assert (await host.ledger.get(two.commission_id)).status == "blocked"
    assert await host.ledger.get_tree(second.id) == second and len(members["broken links"].requests) == requests

    # Landed, the second one does: the commission is done.
    assert (await host.land_worktree(second.id))["status"] == "landed"
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "more.txt").read_text() == "more"


async def test_a_worktree_in_which_a_run_cannot_be_stopped_in_time_is_kept_as_it_is(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    monkeypatch.setattr(tree_work, "_GONE_SECONDS", 0.3)
    hold, gone = asyncio.Event(), asyncio.Event()
    # (It changed nothing: looked at, the worktree would be removed.)
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path, second=[[_slow_to_stop(hold, gone), *_report("links repaired")]]
    )
    await wait_until(lambda: len(members["broken links"].requests) == 1, what="the second one at work")
    manager = host.task_agents
    # (Stopping it comes back once its run is gone, which takes a while.)
    stopping = asyncio.ensure_future(host.abort(two.commission_id))

    async def kept_for_the_user() -> Any:
        rows = await host.ledger.trees()
        return rows if rows and rows[0].state == "unlanded" else None

    await wait_until(kept_for_the_user, what="its worktree being kept")
    # Still at it when the wait was over: not looked at, and kept for the user.
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "stopped") and trees.removed == [] and not trees.checking.is_set()
    # Nor decided on while its run is still on its way out.
    assert manager._at_it(two.commission_id) and not stopping.done()
    try:
        for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
            with pytest.raises(ValueError, match="at_work"):
                await decide(tree.id)
    finally:
        # (Its run goes now, and not before: the three were refused while it was still there.)
        gone.set()
    assert await stopping
    await wait_until(lambda: not manager._at_it(two.commission_id), what="its run being over")
    await wait_until(lambda: not manager._tree_tasks, what="what was under way being through")
    assert await host.discard_worktree(tree.id) == {"removed": True}
    hold.set()
    host.release.set()


async def test_what_a_member_changed_is_not_merged_while_a_task_agent_it_started_cannot_be_stopped(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    # (Not waited for at all: it is still at it when it is first looked at.)
    monkeypatch.setattr(tree_work, "_GONE_SECONDS", 0.0)
    hold = asyncio.Event()
    helper = ScriptedLLM([[_slow_to_stop(hold), *_write("styles.css", "half")]])

    async def until_it_works() -> None:
        await wait_until(lambda: len(helper.requests) >= 1, what="the task agent it started being at work")

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            [call("subagent", {"description": "styles", "prompt": "Tidy the stylesheet. PART-STYLES"}), finish("tool_calls")],
            _write("links.txt", "repaired"),
            # It stops the one it started and says then that it is done; that one's run is not over by then.
            [until_it_works, call("more_tools", {"tool": "interrupt_agent", "arguments": {"agent": "agent-1"}}), finish("tool_calls")],
            _report("links repaired"),
        ],
        **{"PART-STYLES": helper},
    )
    _stops_without_waiting(host)
    host.release.set()
    stuck = await wait_status(host, two.commission_id, "blocked")

    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason) == ("unlanded", "failed") and trees.merged == [] and not (workdir / "links.txt").exists()
    assert "could not be stopped in its worktree" in stuck.result_summary
    hold.set()


async def test_a_card_of_a_session_that_is_summed_up_says_so_though_a_worktree_of_its_waits(hosts, tmp_path):
    from nekopower.host.board import card_of

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    session = await host.ledger.get_session(tree.session_id)
    assert card_of(session, None, (), None, None, tree=tree)["state"] == "unlanded"
    summed_up = dataclasses.replace(session, status="compacting")
    assert card_of(summed_up, None, (), None, None, tree=tree)["state"] == "compacting"


@pytest.mark.parametrize("later", ["git removes it", "git cannot open it any more"])
async def test_a_worktree_the_user_discards_that_cannot_be_removed_then_does_not_come_back(hosts, tmp_path, monkeypatch, later):
    monkeypatch.setattr(settings, "WORKTREES_PER_PROJECT", 1)
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    assert not await manager.tree_possible("Shop site", str(workdir))
    # A file of it is in use (an editor has it open).
    trees.fail_remove = WorktreeError("a file of it is in use")

    assert await host.discard_worktree(tree.id) == {"removed": False}

    # Discarded for the user: shown nowhere, in nobody's way, and no room taken; on record as one to remove.
    assert await host.worktrees() == [] and await host._project_busy("Shop site") is None
    assert (await host.ledger.get(two.commission_id)).status == "cancelled"
    assert (await host.ledger.get_tree(tree.id)).state == "discarding" and Path(tree.path).is_dir()
    assert await manager.tree_possible("Shop site", str(workdir))
    cards = [card for project in (await host.board())["projects"] for card in project["members"]]
    assert [card["tree"] for card in cards if card["tree"] is not None] == []
    from nekopower.host.board import tree_of

    discarded = await host.ledger.get_tree(tree.id)
    assert tree_of([discarded], await host.ledger.get(two.commission_id)) is None and tree_of([discarded], None) is None
    for decide in (host.land_worktree, host.discard_worktree, host.keep_worktree):
        with pytest.raises(ValueError, match="at_work"):
            await decide(tree.id)

    # As the host starts anew: removed, whatever it holds, and not taken for one that was left with changes.
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_remove = None
    trees.fail_open = later != "git removes it"
    if later == "git removes it":
        assert await manager.reconcile_trees() == {"removed": [tree.id], "kept": []}
        assert await host.ledger.trees() == [] and not Path(tree.path).exists() and trees.removed == [tree.id]
    else:
        # Not known to be what was discarded (another may have been put there since): left alone,
        # still shown nowhere, and tried again the next time.
        assert await manager.reconcile_trees() == {"removed": [], "kept": []}
        assert (await host.ledger.get_tree(tree.id)).state == "discarding" and Path(tree.path).is_dir()
        assert await host.worktrees() == [] and trees.removed == []


async def test_a_worktree_the_user_kept_is_not_landed_where_its_project_no_longer_works(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    await host.keep_worktree(tree.id)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # Seen to personally, it does not keep the project where it is.
    await host.set_project_workdir("Shop site", str(elsewhere))
    trees.merged.clear()

    with pytest.raises(ValueError, match="moved"):
        await host.land_worktree(tree.id)
    # (Told by the project's record where it has no leader whose session says so.)
    solo, there = tmp_path / "solo", tmp_path / "solo-moved"
    solo.mkdir()
    there.mkdir()
    await host.space.touch_project("Solo", workdir=str(there))
    moved = host.task_agents._project_moved
    assert await moved(types.SimpleNamespace(project="Solo", project_dir=str(solo))) is True
    assert await moved(types.SimpleNamespace(project="Solo", project_dir=str(there))) is False
    # Nothing was merged into the directory the project left, and it can still be discarded.
    assert trees.merged == [] and not (workdir / "links.txt").exists() and not (elsewhere / "links.txt").exists()
    assert (await host.ledger.get_tree(tree.id)).state == "kept"
    assert await host.discard_worktree(tree.id) == {"removed": True}


async def test_nothing_is_said_to_be_landed_where_the_user_has_a_worktree_landed_that_changes_nothing(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    trees.results = [MergeResult("unchanged")]

    answer = await host.land_worktree(tree.id)

    assert (answer["status"], answer["files"]) == ("unchanged", []) and await host.ledger.trees() == []
    assert await _events(host, two.commission_id, "landed") == []
    await wait_status(host, two.commission_id, "done")


async def test_a_member_that_changes_files_gets_a_worktree_beside_one_that_does_and_none_beside_one_that_only_reads(
    hosts, tmp_path
):
    host, trees, workdir = await _shop(hosts, tmp_path, ScriptedLLM([]))
    # The first member only reads: nobody waits for it, and nobody needs a worktree because of it.
    reader = await host.open_member("Lan", "Shop site", preset="scout")
    first = await host.open_member("Lan", "Shop site", preset="general")
    second = await host.open_member("Lan", "Shop site", preset="general")
    assert (reader["seat"], first["seat"], second["seat"]) == ("", "", "tree")


async def test_a_project_that_cannot_be_given_another_directory_after_all_says_why(hosts, tmp_path, monkeypatch):
    host, trees, workdir = await _shop(hosts, tmp_path, ScriptedLLM([]))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    path = host.paths.worktrees_dir() / "since"

    async def nothing_in_the_way(_project: str) -> None:
        # Nothing was in the way when it was looked at; a worktree waits for the user a moment later.
        await host.ledger.add_tree(
            id="since", project="Shop site", project_dir=str(workdir), path=str(path), workdir=str(path), state="unlanded"
        )
        return None

    monkeypatch.setattr(host, "_project_busy", nothing_in_the_way)
    with pytest.raises(ProjectBusy, match="tree_not_landed"):
        await host.set_project_workdir("Shop site", str(elsewhere))
    assert (await host.space.get_project("Shop site")).workdir == str(workdir)


async def test_conflict_markers_are_not_told_of_under_a_run_that_began_meanwhile(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "mine"), _report("links repaired"), _write("links.txt", "both"), _report("merged")],
    )
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]
    manager = host.task_agents
    stale = manager._stale
    looked: list[Any] = []
    markers = {"left": True}

    def has_markers(path: Any) -> bool:
        looked.append(path)
        return markers["left"]

    monkeypatch.setattr(tree_work, "_has_markers", has_markers)
    # More is said to it while the files are read for markers (as what tells a landing of that says).
    manager._stale = lambda commission_id, done: bool(looked) or stale(commission_id, done)
    host.release.set()
    await wait_until(lambda: looked, what="the files being read for markers")
    await asyncio.sleep(0.6)
    # Not told as one more clash under the run that began: counted once, and the commission is at work.
    assert [item["round"] for item in await _events(host, two.commission_id, "landing_conflict")] == [1]
    assert (await host.ledger.get(two.commission_id)).status == "working"
    markers["left"] = False
    manager._stale = stale
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "both"


async def test_what_is_said_to_a_task_agent_while_its_changes_are_merged_is_done_in_the_same_worktree(hosts, tmp_path):
    more = asyncio.Event()

    async def wait() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), _report("links repaired"),
                [wait, *_write("sitemap.txt", "new")], _report("the sitemap is there as well")],
    )
    trees.gate = asyncio.Event()
    host.release.set()
    await asyncio.wait_for(trees.merging.wait(), 10)
    # The merge is under way, and the user says more.
    assert await host.tell(two.commission_id, "write the sitemap anew as well")
    await wait_until(lambda: len(members["broken links"].requests) == 3, what="it being at work again")
    trees.gate.set()
    await wait_until(lambda: (workdir / "links.txt").exists(), what="what it had changed being landed")
    await asyncio.sleep(0.5)

    # Landed, and its worktree is not removed under the run that does what was added.
    (tree,) = await host.ledger.trees()
    assert tree.state == "active" and trees.removed == [] and Path(tree.path).is_dir()
    assert (await host.ledger.get(two.commission_id)).status == "working"
    more.set()
    done = await wait_status(host, two.commission_id, "done")
    assert (workdir / "sitemap.txt").exists() and done.result_summary.startswith("the sitemap is there as well")
    assert len(trees.merged) == 2 and trees.removed == [tree.id] and await host.ledger.trees() == []
    assert len(await _events(host, two.commission_id, "landed")) == 2


async def test_what_clashes_and_cannot_be_said_to_the_task_agent_is_left_for_the_user(hosts, tmp_path):
    # The work itself is not worth a word, says its task agent.
    quietly = [call("report", {"status": "ready", "summary": "links repaired", "delivery": "silent"}), finish("tool_calls")]
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "mine"), quietly]
    )
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]

    async def nobody_hears(*_args: Any, **_kwargs: Any) -> bool:
        return False

    host.task_agents._say_to = nobody_hears
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")

    # Not left at work for nobody: the user decides on it, and is told so there and then.
    (tree,) = await host.ledger.trees()
    assert (tree.state, tree.reason, tree.rounds, tree.conflicts) == ("unlanded", "conflict", 1, ("links.txt",))
    (told,) = [row.payload for row in await outbox(host, "task_result") if row.payload["task_id"] == two.commission_id]
    assert (told["status"], told["delivery_mode"]) == ("blocked", "proactive")


@pytest.mark.parametrize(
    "why",
    [
        "the merge cannot be written", "it clashes", "some of it is never carried over",
        "where its project works cannot be read", "its project's record cannot be read", "its project is put away",
    ],
)
async def test_a_worktree_the_user_kept_stays_the_users_where_it_cannot_be_landed(hosts, tmp_path, monkeypatch, why):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    await host.keep_worktree(tree.id)
    trees.merged.clear()
    if why == "the merge cannot be written":
        trees.results = [MergeResult("failed", detail="the project's files are in the middle of a rebase")]
        answer = await host.land_worktree(tree.id)
        assert (answer["status"], answer["detail"]) == ("failed", "the project's files are in the middle of a rebase")
        reason = "failed"
    elif why == "some of it is never carried over":
        (Path(tree.workdir) / "video.mp4").write_bytes(b"too large to carry over")

        async def all_but_the_video(worktree: Any, landing: Any = None) -> Any:
            shutil.copyfile(worktree.path / "links.txt", workdir / "links.txt")
            return MergeResult("landed", files=(FileChange("links.txt", "added", 1, 0),), lines_added=1, skipped=("video.mp4",))

        monkeypatch.setattr(trees, "merge_back", all_but_the_video)
        answer = await host.land_worktree(tree.id)
        assert (answer["status"], answer["skipped"]) == ("landed", ["video.mp4"])
        # What could be carried over is in the project; the rest is where it was, in the worktree that stays.
        assert (workdir / "links.txt").exists() and not (workdir / "video.mp4").exists()
        assert (Path(tree.workdir) / "video.mp4").read_bytes() == b"too large to carry over"
        reason = "skipped"
    elif why == "it clashes":
        # Its commission is stuck over it, and is not handed it back all the same: the user's to merge.
        trees.results = [clash]
        answer = await host.land_worktree(tree.id)
        assert (answer["status"], answer["resolving"]) == ("conflict", False) and trees.prepared == [tree.id] * 3
        assert (await host.ledger.get(two.commission_id)).status == "blocked"
        reason = "conflict"
    else:
        read_project = host.space.read_project

        async def unread(name: str) -> Any:
            if why == "its project is put away":
                return None, True
            if why == "its project's record cannot be read":
                # (What stands in for it names no directory.)
                return types.SimpleNamespace(workdir=""), False
            raise OSError("the record cannot be read just now") if name == "Shop site" else await read_project(name)

        monkeypatch.setattr(host.space, "read_project", unread)
        # Not merged on a guess of where the project works: asked again later, or told that it went.
        with pytest.raises(ValueError, match="moved" if why == "its project is put away" else "busy"):
            await host.land_worktree(tree.id)
        assert trees.merged == []
        reason = "conflict"
    # Still the user's to see to personally, whatever came of it: its commission does not go back into it.
    left = await host.ledger.get_tree(tree.id)
    assert (left.state, left.reason) == ("kept", reason)
    assert (workdir / "links.txt").exists() == (why == "some of it is never carried over")


async def test_a_commission_is_done_before_its_worktree_is_removed(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    seen: list[tuple[str, bool]] = []
    remove = trees.remove

    async def removing(worktree: Any) -> None:
        commission = await host.ledger.get(two.commission_id)
        (row,) = await host.ledger.trees()
        seen.append((commission.status, two.commission_id in host.task_agents._tree_of))
        # On record as one to remove, and shown nowhere: not one that waits, should the host end this moment.
        assert row.state == "discarding" and await host.worktrees() == []
        assert not await host.ledger.trees_pending("Shop site")
        await remove(worktree)

    trees.remove = removing
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    await wait_until(lambda: seen, what="its worktree being removed")
    # Done by then, and its worktree no longer its own: what is said to it now begins no run in a directory that goes.
    assert seen == [("done", False)]
    await wait_until(lambda: not host.task_agents._tree_tasks, what="that being through")
    assert await host.ledger.trees() == [] and (workdir / "links.txt").exists()


async def test_a_worktree_whose_repository_is_gone_can_still_be_discarded(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    # (As git leaves a worktree: the file that says which one a directory is.)
    (Path(tree.path) / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    # The user moved the repository elsewhere, and the host was started anew since: git opens the worktree no more.
    elsewhere = tmp_path / "moved"
    shutil.move(str(workdir), str(elsewhere))
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True

    # Gone through as the host starts, it stays for the user to decide on; it cannot be landed any more.
    assert await manager.reconcile_trees() == {"removed": [], "kept": [tree.id]}
    with pytest.raises(ValueError, match="gone"):
        await host.land_worktree(tree.id)
    with pytest.raises(ProjectBusy, match="tree_not_landed"):
        await host.set_project_workdir("Shop site", str(elsewhere))
    # Discarded, it goes with its record, and is in nobody's way.
    assert await host.discard_worktree(tree.id) == {"removed": True}
    assert await host.ledger.trees() == [] and not Path(tree.path).exists()
    assert (await host.ledger.get(two.commission_id)).status == "cancelled"
    await host.set_project_workdir("Shop site", str(elsewhere))


def test_a_session_that_is_still_being_opened_has_no_run_under_way(hosts, tmp_path):
    host, _trees = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    manager._sessions["opening"] = types.SimpleNamespace(ready=False, idle=False)
    manager._sessions["running"] = types.SimpleNamespace(ready=True, idle=False)
    manager._sessions["between"] = types.SimpleNamespace(ready=True, idle=True)
    try:
        assert [manager._at_it(name) for name in ("opening", "running", "between", "nowhere")] == [False, True, False, False]
    finally:
        for name in ("opening", "running", "between"):
            del manager._sessions[name]


async def test_what_is_left_of_a_discarded_worktree_is_removed_only_where_it_still_says_it_is_that(hosts, tmp_path):
    from nekopower.host.tree_work import _says_it_is

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    # (As git leaves it: the file that says which worktree a directory is.)
    assert not _says_it_is(path, tree.id, tree.repo_root)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/another\n", encoding="utf-8")
    assert not _says_it_is(path, tree.id, tree.repo_root)
    # (Nor a worktree of that name of another repository, or of one that only begins with the same letters.)
    for other in (tmp_path / "another repository", Path(str(workdir) + " too")):
        (path / ".git").write_text(f"gitdir: {other.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
        assert not _says_it_is(path, tree.id, tree.repo_root)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    assert _says_it_is(path, tree.id, tree.repo_root)
    # (Which repository it is of is on record from when it was made, as git named it: a project that
    # is a directory of its repository, or is reached by a link of another name, is of that one.)
    assert tree.repo_root == str(workdir)
    inside = dataclasses.replace(tree, project_dir=str(tmp_path / "a link to pages"), workdir=str(path / "site" / "pages"))
    assert _says_it_is(path, tree.id, inside.repo_root)
    # (Nor a worktree of that name of a repository this one lies in, or of one that lies in this one.)
    for other in (workdir.parent, workdir / "site"):
        (path / ".git").write_text(f"gitdir: {other.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
        assert not _says_it_is(path, tree.id, tree.repo_root)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    # (Written relative to where the file is, as git does where it is set to: the same worktree.)
    relative = os.path.relpath(workdir / ".git" / "worktrees" / tree.id, path).replace(os.sep, "/")
    (path / ".git").write_text(f"gitdir: {relative}\n", encoding="utf-8")
    assert not Path(relative).is_absolute() and _says_it_is(path, tree.id, tree.repo_root)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    # (A record that does not say which the repository was says nothing for any directory.)
    assert not _says_it_is(path, tree.id, "") and not _says_it_is(path, tree.id, None)
    assert await manager._remove_what_is_left(dataclasses.replace(tree, repo_root="")) is None and (path / ".git").exists()
    # (Nor is a directory anywhere but where the host keeps its worktrees removed, whatever it says, or empty as it may be.)
    for what in ("says so", "empty"):
        outside = tmp_path / "elsewhere" / what / tree.id
        outside.mkdir(parents=True)
        if what == "says so":
            (outside / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
        there = dataclasses.replace(tree, path=str(outside), workdir=str(outside))
        assert await manager._remove_what_is_left(there) is None and outside.is_dir()
    # (One whose repository keeps its git directory elsewhere does not say which repository it is of.)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/modules/worktrees/{tree.id}\n", encoding="utf-8")
    assert not _says_it_is(path, tree.id, tree.repo_root)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    # The repository is gone, and so is the worktree: the user put another directory in its place.
    shutil.rmtree(workdir)
    shutil.rmtree(path)
    path.mkdir()
    (path / "notes.txt").write_text("the user's own")
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True

    # Discarded: off the record and in nobody's way, and what is there now is not touched.
    assert await host.discard_worktree(tree.id) == {"removed": False}
    assert await host.ledger.trees() == [] and (path / "notes.txt").read_text() == "the user's own"
    assert (await host.ledger.get(two.commission_id)).status == "cancelled"


async def test_a_worktree_the_user_kept_is_not_landed_while_its_project_is_being_given_another_directory(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    await host.keep_worktree(tree.id)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # The change is half way: the project's sessions work in the new directory, and its record does not say so yet.
    (leader,) = [row.session for row in await host.ledger.find_sessions(project="Shop site", kind="project", commissions_each=0)]
    await host.ledger.update_session(leader.id, workdir=str(elsewhere))
    assert (await host.space.get_project("Shop site")).workdir == str(workdir)
    trees.merged.clear()

    with pytest.raises(ValueError, match="moved"):
        await host.land_worktree(tree.id)
    assert trees.merged == [] and (await host.ledger.get_tree(tree.id)).state == "kept"


async def test_a_commission_is_not_put_down_as_done_under_a_run_that_began_as_its_end_was_written(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    update_tree = host.ledger.update_tree
    began: list[Any] = []
    asking: list[Any] = []
    held_until: list[bool] = []
    waiting = _waiting_for_its_end(manager)

    async def as_a_run_begins(tree_id: str, **values: Any) -> Any:
        if values.get("state") == "discarding" and not began:
            # Landed, and about to be put down as done: its runtime begins a run by itself at this very
            # moment (as when a command it left running ends), which nothing the host holds back stops.
            # (Word of its start comes another way, and has not been taken in: the host has it as idle.)
            began.append(manager._sessions[two.commission_id])
            assert began[0].idle
            # It asks before its first request, as every run does, and is held there until the write is
            # through: it changes nothing in a worktree that is on record as one to remove.
            session_id = began[0].session_id
            assert manager._at_work_in(session_id) == two.commission_id
            asking.append(asyncio.ensure_future(manager._pause_for_landing(session_id)))
            await wait_until(lambda: waiting, timeout=5, what="the run that began being held")
            assert not asking[0].done()
        elif values.get("state") == "active" and asking and not held_until:
            # Its worktree is put back on record as one it is at work in: the run is held until that is written.
            await asyncio.sleep(0.05)
            held_until.append(not asking[0].done())
        return await update_tree(tree_id, **values)

    host.ledger.update_tree = as_a_run_begins
    host.release.set()

    async def at_work_again() -> bool:
        rows = await host.ledger.trees()
        return bool(began) and bool(rows) and rows[0].state == "active"

    await wait_until(at_work_again, what="the landing giving way")
    await asyncio.wait_for(asking[0], 5)
    assert held_until == [True]
    # Landed, and neither done nor without its worktree: the run that began goes on in it.
    (tree,) = await host.ledger.trees()
    assert (await host.ledger.get(two.commission_id)).status == "working"
    assert trees.removed == [] and two.commission_id in manager._tree_of and manager._landing_ends == {}
    assert (workdir / "links.txt").exists() and len(await _events(host, two.commission_id, "landed")) == 1
    # That run is over, with nothing more said: landed as it stands, and done.
    began[0].idle = True
    await wait_status(host, two.commission_id, "done")
    assert await host.ledger.trees() == [] and trees.removed == [tree.id]


async def test_what_is_left_of_a_discarded_worktree_and_cannot_be_removed_now_is_removed_later(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    (path / "notes").mkdir()
    (path / "notes" / "draft.txt").write_text("a draft")
    (path / "held.txt").write_text("open in an editor")
    shutil.rmtree(workdir)
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True
    # A file of it is in use: that one stays this time, and the rest goes.
    remove_entry = tree_work._remove_entry
    monkeypatch.setattr(
        tree_work, "_remove_entry", lambda entry: None if entry.name == "held.txt" else remove_entry(entry)
    )

    assert await host.discard_worktree(tree.id) == {"removed": False}
    # Still the worktree's own directory, and it still says so: on record as one to remove, shown nowhere.
    assert (await host.ledger.get_tree(tree.id)).state == "discarding"
    assert sorted(entry.name for entry in path.iterdir()) == [".git", "held.txt"]
    assert await host.worktrees() == [] and (await host.ledger.get(two.commission_id)).status == "cancelled"
    assert await manager.reconcile_trees() == {"removed": [], "kept": []}
    assert (await host.ledger.get_tree(tree.id)).state == "discarding"

    # As the host next starts, with the file let go of: removed, with its record.
    monkeypatch.setattr(tree_work, "_remove_entry", remove_entry)
    assert await manager.reconcile_trees() == {"removed": [tree.id], "kept": []}
    assert await host.ledger.trees() == [] and not path.exists()


async def test_a_landing_gives_way_at_once_to_more_the_user_said_and_stops_nothing_that_was_started_for_it(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    stale = manager._stale
    said = {"more": True}
    ended: list[str] = []
    end_what_it_started = manager._end_what_it_started

    async def ending(commission_id: str) -> None:
        ended.append(commission_id)
        await end_what_it_started(commission_id)

    manager._end_what_it_started = ending
    # More was said to it by the time its changes are to be landed (as what tells a landing of that says).
    manager._stale = lambda commission_id, done: (said["more"] and commission_id == two.commission_id) or stale(commission_id, done)
    gave_way = _gave_way(manager)
    host.release.set()
    await wait_until(lambda: gave_way, what="its landing giving way")

    # Nothing it may have started for that was stopped, and nothing landed: at work, in its worktree.
    (tree,) = await host.ledger.trees()
    assert two.commission_id not in ended and trees.merged == [] and tree.state == "active"
    assert (await host.ledger.get(two.commission_id)).status == "working"
    said["more"] = False
    await wait_status(host, two.commission_id, "done")
    assert two.commission_id in ended and (workdir / "links.txt").exists()


async def test_a_worktree_of_the_same_name_of_another_repository_is_not_removed_for_the_one_that_was_discarded(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    # The repository went, and a worktree of the same name, of another repository, stands where this one stood.
    other = tmp_path / "another repository"
    (path / ".git").write_text(f"gitdir: {other.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    (path / "theirs.txt").write_text("the other repository's work")
    shutil.rmtree(workdir)
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True

    # Discarded: off the record, and what is there now is not touched.
    assert await host.discard_worktree(tree.id) == {"removed": False}
    assert await host.ledger.trees() == [] and (path / "theirs.txt").read_text() == "the other repository's work"
    assert (path / ".git").exists()


async def _said_as_its_end_is_written(hosts: list[Any], tmp_path: Path, second: list[list[Any]]) -> tuple[Any, ...]:
    """Two members, the second with its changes about to land, and a record of what is sent to which session."""
    host, trees, workdir, one, two, members = await _two_members(hosts, tmp_path, second=second)
    manager = host.task_agents
    send_text = manager._send
    sent: list[tuple[str, str]] = []

    async def recorded(runtime: Any, session: Any, command: str, text: Any, **kwargs: Any) -> Any:
        sent.append((session.commission_id, command))
        return await send_text(runtime, session, command, text, **kwargs)

    manager._send = recorded
    return host, trees, one, two, members, sent


async def test_nothing_is_said_to_a_commission_while_a_landing_writes_that_it_is_done(hosts, tmp_path):
    host, _trees, one, two, _members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    transition = manager._reporter.transition
    kept_back: list[Any] = []
    saying: list[Any] = []
    handed: list[str] = []
    waiting = _waiting_for_its_end(manager)
    child = dataclasses.replace(await host.ledger.get(one.commission_id), parent_id=two.commission_id)

    async def as_more_is_said(commission_id: str, target: str, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and target == "done":
            # Whether more was said to it was looked at a moment ago; this is said before the write is through.
            live = manager._sessions[two.commission_id]
            kept_back.extend((live, live.settling))
            saying.append(asyncio.ensure_future(manager.tell(two.commission_id, "and the footer too")))
            saying.append(asyncio.ensure_future(manager._tell_parent(child, "done", "the footer is found")))
            # Each of them has come to where it waits for the write, and none is through.
            await wait_until(lambda: len(waiting) == 3, timeout=5, what="all that is said having come to wait")
            assert not any(said.done() for said in saying)
            # Nor is anything handed on to it (a note from another session, a time that has come), be
            # its session gone from its runtime just then.
            stands, place = await host.ledger.get(two.commission_id), await host.ledger.get_session(live.session_id)
            del manager._sessions[two.commission_id]
            try:
                handed.append((await manager._hand_to(stands, place, [])).outcome)
            finally:
                manager._sessions[two.commission_id] = live
        return await transition(commission_id, target, **kwargs)

    update_tree = host.ledger.update_tree

    async def as_it_is_put_down_as_one_to_remove(tree_id: str, **values: Any) -> Any:
        if values.get("state") == "discarding":
            # Earlier still: as its worktree is put on record as one that a host that starts would remove.
            saying.append(asyncio.ensure_future(manager.tell(two.commission_id, "and the header as well")))
            await wait_until(lambda: len(waiting) == 1, timeout=5, what="what is said having come to wait")
            assert not saying[0].done()
        return await update_tree(tree_id, **values)

    host.ledger.update_tree = as_it_is_put_down_as_one_to_remove
    manager._reporter.transition = as_more_is_said
    host.release.set()
    await wait_status(host, two.commission_id, "done")
    first, told, _ = await asyncio.wait_for(asyncio.gather(*saying), 5)

    # Not passed on, so it is work of its own; and no run of a commission that is done began.
    assert first is False and told is False and (two.commission_id, "steer") not in sent
    assert handed == ["held"]
    assert await _events(host, two.commission_id, "told") == []
    # What waits to be handed to its session was kept back meanwhile, as while the end of a run is looked at.
    live, settling = kept_back
    assert settling >= 1 and live.settling == 0 and manager._landing_ends == {}
    assert await host.ledger.trees() == []


async def _being_said_as_its_end_is_written(
    host: Any, trees: Any, two: Any, kind: str = "said", says: Any = None
) -> tuple[Any, asyncio.Event]:
    """Begin to say something to a commission whose changes are being merged; it is put on record once the event is set."""
    manager, wanted = host.task_agents, kind
    put_down = host.ledger.to_tell_add
    hold, writing = asyncio.Event(), asyncio.Event()

    async def slow_to_write(commission_id: str, kind: str, text: str, **more: Any) -> Any:
        if commission_id == two.commission_id and kind == wanted:
            writing.set()
            await hold.wait()
        return await put_down(commission_id, kind, text, **more)

    host.ledger.to_tell_add = slow_to_write
    trees.gate = asyncio.Event()
    host.release.set()
    await asyncio.wait_for(trees.merging.wait(), 15)
    saying = asyncio.ensure_future(says() if says is not None else manager.tell(two.commission_id, "and the footer too"))
    await asyncio.wait_for(writing.wait(), 5)
    trees.gate.set()
    return saying, hold


async def test_what_was_being_said_to_a_commission_as_a_landing_began_to_write_that_it_is_done_starts_no_run_of_it(hosts, tmp_path):
    host, trees, _one, two, _members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    transition = manager._reporter.transition
    waiting = _waiting_for_its_end(manager)
    saying, hold = await _being_said_as_its_end_is_written(host, trees, two)

    async def as_it_is_put_on_record(commission_id: str, target: str, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and target == "done":
            # What was said is on record now, and is about to be steered in: the write is under way.
            del sent[:]
            hold.set()
            await wait_until(lambda: waiting, timeout=5, what="what was being said having come to wait")
            assert not saying.done() and len(await _events(host, two.commission_id, "told")) == 1
        return await transition(commission_id, target, **kwargs)

    manager._reporter.transition = as_it_is_put_on_record
    await wait_status(host, two.commission_id, "done")

    assert await asyncio.wait_for(saying, 5) is False and (two.commission_id, "steer") not in sent
    assert len(await _events(host, two.commission_id, "told")) == 1 and await host.ledger.trees() == []


async def test_what_was_kept_back_while_a_landing_was_to_write_that_a_commission_is_done_is_said_where_it_goes_on(hosts, tmp_path):
    host, trees, _one, two, members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired"), _report("the footer too")]
    )
    manager = host.task_agents
    end, stale = manager._end, manager._stale
    waiting = _waiting_for_its_end(manager)
    saying, hold = await _being_said_as_its_end_is_written(host, trees, two)
    first = manager._dones[two.commission_id]
    ending: list[str] = []

    async def not_written(commission_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and status == "done" and not ending:
            # It went on meanwhile (as what tells a landing of that says): its end is not written after all.
            ending.append(status)
            hold.set()
            await wait_until(lambda: waiting, timeout=5, what="what was being said having come to wait")
            assert not saying.done()
        return await end(commission_id, status, *args, **kwargs)

    manager._end = not_written
    manager._stale = lambda commission_id, done: (done is first and bool(ending)) or stale(commission_id, done)

    # Still at work, in its worktree: what was said is passed on to it there, and it is done with that too.
    assert await asyncio.wait_for(saying, 5) is True and (two.commission_id, "steer") in sent
    done = await wait_status(host, two.commission_id, "done")
    assert "the footer too" in done.result_summary and "and the footer too" in _said_to(members["broken links"])
    assert len(await _events(host, two.commission_id, "told")) == 1 and await host.ledger.trees() == []


async def test_what_was_handed_back_as_a_landing_began_to_write_that_a_commission_is_done_is_said_to_it(hosts, tmp_path):
    """Whoever hands it back does not wait for how that ends: it is said once that was given up for it, and the commission is done then."""
    host, trees, one, two, members, _sent = await _said_as_its_end_is_written(
        hosts, tmp_path, [_write("links.txt", "repaired"), _report("links repaired"), _report("the footer too")]
    )
    manager = host.task_agents
    end, ending = manager._end, []
    child = dataclasses.replace(await host.ledger.get(one.commission_id), parent_id=two.commission_id)
    saying, hold = await _being_said_as_its_end_is_written(
        host, trees, two, kind="child", says=lambda: manager._tell_parent(child, "done", "the footer is found")
    )

    async def as_it_is_put_on_record(commission_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and status == "done" and not ending:
            ending.append(status)
            hold.set()
            await asyncio.wait_for(asyncio.shield(saying), 5)
        return await end(commission_id, status, *args, **kwargs)

    manager._end = as_it_is_put_on_record
    await wait_status(host, two.commission_id, "done")
    assert ending and "the footer is found" in _said_to(members["broken links"])
    assert await host.ledger.trees() == []


async def test_what_did_not_land_is_not_settled_under_a_run_that_began_while_it_was_merged(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "mine"), _report("links repaired")]
    )
    manager = host.task_agents
    stale = manager._stale
    merged: list[str] = []
    merge_back = trees.merge_back

    async def clashing(worktree: Any, landing: Any = None) -> Any:
        # More is said to it while the merge runs (as what tells a landing of that says); the merge
        # clashes, which changes nothing in the project.
        del landing
        merged.append(worktree.id)
        return MergeResult("conflict", conflicts=("links.txt",))

    trees.merge_back = clashing
    manager._stale = lambda commission_id, done: bool(merged) or stale(commission_id, done)
    gave_way = _gave_way(manager)
    host.release.set()
    await wait_until(lambda: gave_way, what="its landing giving way")

    # Neither sent back to merge what clashed nor put down as stuck: at work, in its worktree, on what was added.
    (tree,) = await host.ledger.trees()
    assert merged == [tree.id] and not (workdir / "links.txt").exists()
    assert (tree.state, tree.rounds) == ("active", 0) and trees.prepared == []
    assert (await host.ledger.get(two.commission_id)).status == "working"
    assert await _events(host, two.commission_id, "landing_conflict") == []
    trees.merge_back = merge_back
    merged.clear()
    manager._stale = stale
    await wait_status(host, two.commission_id, "done")


async def test_a_landing_stands_though_whoever_works_beside_it_could_not_be_told(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )

    async def nobody_is_told(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("the session's record cannot be read just now")

    host.task_agents._tell_beside = nobody_is_told
    host.release.set()
    done = await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "repaired" and "Merged into the project's directory" in done.result_summary
    assert await host.ledger.trees() == []


async def test_a_commission_does_not_go_on_in_a_worktree_a_task_agent_it_started_is_still_at_work_in(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    monkeypatch.setattr(tree_work, "_GONE_SECONDS", 0.3)
    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "half"), _report("which pages?", status="blocked"), _write("more.txt"), _report("all of them")],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    # A task agent it had started was stopped with it, could not be stopped in time, and is still at it in there.
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="styles", dispatch_text="tidy the styles", source="task_agent", route="task_agent",
        parent_id=two.commission_id, project="Shop site", workdir=tree.workdir,
    )
    await host.ledger.transition(child.id, "cancelled", reason="its parent was stopped")
    manager._sessions[child.id] = types.SimpleNamespace(ready=True, idle=False)
    try:
        await host.tell(two.commission_id, "every page")
        failed = await wait_status(host, two.commission_id, "failed")
        assert "still at work in the directory" in failed.status_reason
        assert len(members["broken links"].requests) == 2 and two.commission_id not in manager._tree_of
        assert await host.ledger.get_tree(tree.id) == tree
    finally:
        del manager._sessions[child.id]
    await wait_until(lambda: manager._held_by == {}, what="every session being let go")
    assert await host.tell(two.commission_id, "every page")
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "links.txt").read_text() == "half" and (workdir / "more.txt").exists()


async def test_a_worktree_the_user_kept_is_not_landed_while_its_project_is_half_way_to_another_directory_with_no_leader_to_tell(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    await host.keep_worktree(tree.id)
    manager = host.task_agents
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    move_project = host.ledger.move_project
    tried: list[Any] = []

    async def as_the_user_lands_it(project: str, *args: Any, **kwargs: Any) -> Any:
        # The sessions are written, and the record is not yet: nothing on record tells of the change
        # where the project has no leader (as here, for what this looks at: nobody's session says so).
        moved = await move_project(project, *args, **kwargs)
        leaders = await host.ledger.find_sessions(project=project, kind="project", commissions_each=0)
        for item in leaders:
            await host.ledger.update_session(item.session.id, workdir=str(workdir))
        trees.merged.clear()
        try:
            await host.land_worktree(tree.id)
        except ValueError as refused:
            tried.append(str(refused))
        tried.append((await host.ledger.get_tree(tree.id)).state)
        for item in leaders:
            await host.ledger.update_session(item.session.id, workdir=str(elsewhere))
        return moved

    host.ledger.move_project = as_the_user_lands_it
    await host.set_project_workdir("Shop site", str(elsewhere))

    # Refused for now, and left as it was: nothing went into the directory the project is leaving.
    assert tried == ["busy", "kept"] and trees.merged == []
    assert manager._projects_changing == set()
    # The change is through: not merged into the old directory after it either.
    with pytest.raises(ValueError, match="moved"):
        await host.land_worktree(tree.id)


async def test_a_worktree_is_not_put_down_as_one_to_remove_once_more_was_said_while_it_was_merged(hosts, tmp_path):
    more = asyncio.Event()

    async def wait_for_more() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "repaired"), _report("links repaired"), [wait_for_more, *_report("the footer too")]],
    )
    manager = host.task_agents
    update_tree = host.ledger.update_tree
    states: list[Any] = []

    async def recorded(tree_id: str, **values: Any) -> Any:
        states.append(values.get("state"))
        return await update_tree(tree_id, **values)

    host.ledger.update_tree = recorded
    trees.gate = asyncio.Event()
    host.release.set()
    await asyncio.wait_for(trees.merging.wait(), 15)
    # More is said to it while its changes are merged: a run begins in its worktree.
    assert await manager.tell(two.commission_id, "and the footer too")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="the run that began being at work")
    del states[:]
    trees.gate.set()
    await wait_until(lambda: "active" in states, what="the landing giving way")

    # Landed, and the worktree is the one it works in: at no moment one that a host that starts now would remove.
    assert "discarding" not in states and trees.removed == []
    assert (await host.ledger.get(two.commission_id)).status == "working"
    assert len(await _events(host, two.commission_id, "landed")) == 1
    more.set()
    await wait_status(host, two.commission_id, "done")
    assert await host.ledger.trees() == []


async def test_a_commission_goes_on_in_its_worktree_beside_a_task_agent_it_started_that_is_at_work_as_it_should_be(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    monkeypatch.setattr(tree_work, "_GONE_SECONDS", 0.3)
    go = asyncio.Event()

    async def wait_to_go() -> None:
        await go.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            _write("links.txt", "half"), _report("which pages?", status="blocked"),
            [wait_to_go, *_write("more.txt")], _report("all of them"),
        ],
    )
    host.release.set()
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    # A task agent it started is at work in there, as it should be (not one that would not stop).
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="styles", dispatch_text="tidy the styles", source="task_agent", route="task_agent",
        parent_id=two.commission_id, project="Shop site", workdir=tree.workdir,
    )
    manager._sessions[child.id] = types.SimpleNamespace(ready=True, idle=False)
    try:
        # Taken up again (as the result of another one it started would take it up): it starts beside that one.
        assert await host.tell(two.commission_id, "every page")
        await wait_until(lambda: len(members["broken links"].requests) >= 3, timeout=5, what="its going on beside it")
        assert (await host.ledger.get(two.commission_id)).status == "working"
        assert manager._tree_of[two.commission_id] == tree.id
    finally:
        del manager._sessions[child.id]
    await host.ledger.transition(child.id, "cancelled", reason="done with")
    go.set()
    await wait_status(host, two.commission_id, "done")
    assert (workdir / "more.txt").exists()


async def test_a_landing_that_waits_for_what_its_commission_started_gives_way_at_once_to_more_the_user_said(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    # (So long that waiting it out fails this test.)
    monkeypatch.setattr(tree_work, "_GONE_SECONDS", 60.0)
    start, more = asyncio.Event(), asyncio.Event()

    async def wait_to_start() -> None:
        await start.wait()

    async def wait_for_more() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            [wait_to_start, *_write("links.txt", "repaired")], _report("links repaired"),
            [wait_for_more, *_report("the footer too")],
        ],
    )
    manager = host.task_agents
    await wait_until(lambda: len(members["broken links"].requests) >= 1, what="the second one being at work")
    (tree,) = await host.ledger.trees()

    async def state_is(state: str) -> bool:
        row = await host.ledger.get_tree(tree.id)
        return row is not None and row.state == state

    # A task agent it started is over on record, and still on its way out of the worktree.
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="styles", dispatch_text="tidy the styles", source="task_agent", route="task_agent",
        parent_id=two.commission_id, project="Shop site", workdir=tree.workdir,
    )
    await host.ledger.transition(child.id, "cancelled", reason="stopped")
    manager._sessions[child.id] = types.SimpleNamespace(ready=True, idle=False)
    try:
        host.release.set()
        start.set()
        # Its landing waits for that one; meanwhile the user says more to it, and it is at work on that.
        await wait_until(lambda: state_is("landing"), what="its landing waiting")
        assert await manager.tell(two.commission_id, "and the footer too")
        await wait_until(lambda: len(members["broken links"].requests) >= 3, what="the run that began being at work")
    finally:
        del manager._sessions[child.id]
    # That one is gone: the landing gives way now, and does not wait for the commission's own run as for one that would not stop.
    await wait_until(lambda: state_is("active"), timeout=5, what="the landing giving way")
    assert trees.merged == [] and (await host.ledger.get(two.commission_id)).status == "working"
    more.set()
    await wait_status(host, two.commission_id, "done")
    assert await host.ledger.trees() == []


async def test_a_worktree_the_user_kept_is_not_landed_where_it_cannot_be_read_whether_its_project_is_half_way_elsewhere(hosts, tmp_path):
    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    await host.keep_worktree(tree.id)
    find_sessions = host.ledger.find_sessions
    trees.merged.clear()

    async def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("the ledger cannot be read just now")

    host.ledger.find_sessions = unreadable
    try:
        with pytest.raises(ValueError, match="busy"):
            await host.land_worktree(tree.id)
    finally:
        host.ledger.find_sessions = find_sessions
    assert trees.merged == [] and (await host.ledger.get_tree(tree.id)).state == "kept"


async def test_what_is_left_of_a_discarded_worktree_is_still_removed_where_only_its_empty_directory_stayed(hosts, tmp_path, monkeypatch):
    from nekopower.host import tree_work

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    shutil.rmtree(workdir)
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True
    # All in it goes, the file that says whose it is last; the directory itself is in use (a shell stands in it).
    remove_empty = tree_work._remove_empty
    monkeypatch.setattr(tree_work, "_remove_empty", lambda _path: None)

    assert await host.discard_worktree(tree.id) == {"removed": False}
    assert (await host.ledger.get_tree(tree.id)).state == "discarding" and path.is_dir() and list(path.iterdir()) == []
    # Nothing says whose it is any more, and it is not forgotten for that: tried again as the host next starts.
    assert await manager.reconcile_trees() == {"removed": [], "kept": []}
    assert (await host.ledger.get_tree(tree.id)).state == "discarding" and path.is_dir()

    monkeypatch.setattr(tree_work, "_remove_empty", remove_empty)
    assert await manager.reconcile_trees() == {"removed": [tree.id], "kept": []}
    assert await host.ledger.trees() == [] and not path.exists()


async def test_what_did_not_land_with_no_round_left_is_not_settled_under_what_the_user_said_while_it_was_merged(hosts, tmp_path):
    from config import nekopower_settings as settings

    start, more = asyncio.Event(), asyncio.Event()

    async def wait_to_start() -> None:
        await start.wait()

    async def wait_for_more() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[
            [wait_to_start, *_write("links.txt", "mine")], _report("links repaired"),
            [wait_for_more, *_report("the footer too")],
        ],
    )
    manager = host.task_agents
    await wait_until(lambda: len(members["broken links"].requests) >= 1, what="the second one being at work")
    (tree,) = await host.ledger.trees()
    # It was sent back to merge what clashed as often as it may be.
    await host.ledger.update_tree(tree.id, rounds=settings.LANDING_CONFLICT_ROUNDS)
    gave_way = _gave_way(manager)
    clash = MergeResult("conflict", conflicts=("links.txt",))
    trees.results = [clash]
    trees.gate = asyncio.Event()
    host.release.set()
    start.set()
    await asyncio.wait_for(trees.merging.wait(), 15)
    # The user says more to it while its changes are merged: a run begins in its worktree; the merge clashes.
    assert await manager.tell(two.commission_id, "and the footer too")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="the run that began being at work")
    trees.gate.set()
    await wait_until(lambda: gave_way, what="its landing giving way")

    # Not put down as stuck, with no round left though: at work on what was said, in its worktree.
    assert (await host.ledger.get(two.commission_id)).status == "working"
    assert await _events(host, two.commission_id, "not_landed") == [] and trees.prepared == []
    assert (await host.ledger.get_tree(tree.id)).state == "active" and not (workdir / "links.txt").exists()
    # Landed once that run is over.
    more.set()
    done = await wait_status(host, two.commission_id, "done")
    assert "the footer too" in done.result_summary and (workdir / "links.txt").read_text() == "mine"


async def test_what_is_said_to_a_commission_while_its_changes_are_left_for_the_user_takes_it_up_again_once_that_is_written(hosts, tmp_path):
    start = asyncio.Event()

    async def wait_to_start() -> None:
        await start.wait()

    host, trees, _one, two, members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path,
        [[wait_to_start, *_write("links.txt", "repaired")], _report("links repaired"), _report("the footer too")],
    )
    manager = host.task_agents
    await host.set_landing_settings(mode="ask")
    update_tree, transition = host.ledger.update_tree, manager._reporter.transition
    waiting = _waiting_for_its_end(manager)
    saying: list[Any] = []
    stuck: list[list[tuple[str, str]]] = []

    async def as_it_is_left(tree_id: str, **values: Any) -> Any:
        if values.get("state") == "held" and not saying:
            # Left for the user, and about to be put down as stuck: the user says more to it at this very moment.
            del sent[:]
            saying.append(asyncio.ensure_future(manager.tell(two.commission_id, "and the footer too")))
            await wait_until(lambda: waiting, timeout=5, what="what is said having come to wait")
            assert not saying[0].done()
        return await update_tree(tree_id, **values)

    async def as_it_is_stuck(commission_id: str, target: str, **kwargs: Any) -> Any:
        if commission_id == two.commission_id and target == "blocked":
            stuck.append(list(sent))
        return await transition(commission_id, target, **kwargs)

    host.ledger.update_tree = as_it_is_left
    manager._reporter.transition = as_it_is_stuck
    host.release.set()
    start.set()
    await wait_until(lambda: saying, what="its changes being left for the user")

    # Nothing was steered into the session that the end of this closes; said once it is stuck, it takes it up again.
    assert await asyncio.wait_for(saying[0], 15) is True and stuck[0] == []
    await wait_until(lambda: len(stuck) == 2, what="it being done with what was said, and left for the user again")
    assert "and the footer too" in _said_to(members["broken links"])
    left = await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not manager._landing_ends, what="what keeps back what is said to it being lifted")
    assert "the footer too" in left.result_summary
    (tree,) = await host.ledger.trees()
    assert tree.state == "held" and len(await _events(host, two.commission_id, "landing_held")) == 2


async def test_what_did_not_land_is_not_settled_under_what_the_user_said_while_what_clashed_was_put_into_its_worktree(hosts, tmp_path):
    more = asyncio.Event()

    async def wait_for_more() -> None:
        await more.wait()

    host, trees, workdir, one, two, members = await _two_members(
        hosts, tmp_path,
        second=[_write("links.txt", "mine"), _report("links repaired"), [wait_for_more, *_report("the footer too")]],
    )
    manager = host.task_agents
    gave_way = _gave_way(manager)
    trees.results = [MergeResult("conflict", conflicts=("links.txt",))]

    async def changed_under_it(worktree: Any, conflict: Any) -> Any:
        # The user says more to it while what clashed is put into its worktree: a run begins there, and
        # what was to be put into it cannot be, the worktree having changed.
        assert await manager.tell(two.commission_id, "and the footer too")
        await wait_until(lambda: len(members["broken links"].requests) >= 3, what="the run that began being at work")
        raise WorktreeError("the worktree changed after the merge was tried; merge again")

    trees.prepare_conflicts = changed_under_it
    host.release.set()
    await wait_until(lambda: gave_way, what="its landing giving way")

    # Not put down as stuck over that: at work on what was said, in its worktree.
    assert (await host.ledger.get(two.commission_id)).status == "working"
    assert await _events(host, two.commission_id, "not_landed") == []
    more.set()
    done = await wait_status(host, two.commission_id, "done")
    assert "the footer too" in done.result_summary and (workdir / "links.txt").read_text() == "mine"


async def test_a_member_that_does_without_a_worktree_for_the_commission_it_is_at_writes_in_its_projects_directory(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    await wait_until(lambda: two.commission_id in manager._tree_of, what="it having its worktree")
    member = await _session_of(host, two.commission_id)
    assert member.id in manager._tree_sessions and await manager._works_in_tree(member)
    # A commission of its rests, keeping its worktree, and another goes on in its session meanwhile for
    # which none could be made: that one changes files in the project's directory itself.
    manager._direct_now.add(member.id)
    try:
        assert member.id in manager._tree_sessions and not await manager._works_in_tree(member)
    finally:
        manager._direct_now.discard(member.id)
    host.release.set()
    await wait_status(host, two.commission_id, "done")


async def test_what_is_left_of_a_discarded_worktree_is_not_removed_through_a_link_left_in_its_place(hosts, tmp_path):
    import sys

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    # The user moved the worktree elsewhere, to keep what it holds, and left a link to it where it stood.
    backup = tmp_path / "kept elsewhere"
    shutil.move(str(path), str(backup))
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(backup), str(path))
    else:
        path.symlink_to(backup, target_is_directory=True)
    shutil.rmtree(workdir)
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True
    kept = sorted(entry.name for entry in backup.iterdir())
    try:
        assert (path / ".git").exists() and await manager._remove_what_is_left(tree) is None
        # Discarded: off the record, and nothing of what the link leads to is touched.
        assert await host.discard_worktree(tree.id) == {"removed": False}
        assert await host.ledger.trees() == [] and sorted(entry.name for entry in backup.iterdir()) == kept
    finally:
        if sys.platform == "win32":
            path.rmdir()
        else:
            path.unlink()


@pytest.mark.parametrize("there", ["a worktree of another repository", "what is left with nothing to tell whose it is"])
async def test_a_discarded_worktree_whose_place_another_directory_took_is_not_told_of_as_removed(hosts, tmp_path, monkeypatch, there):
    from nekopower.host import tree_work

    clash = MergeResult("conflict", conflicts=("links.txt",))
    host, trees, workdir, two, _members, _stuck = await _not_landed(hosts, tmp_path, [clash] * 4, turns=4)
    (tree,) = await host.ledger.trees()
    manager = host.task_agents
    path = Path(tree.path)
    (path / ".git").write_text(f"gitdir: {workdir.as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    (path / "held.txt").write_text("open in an editor")
    shutil.rmtree(workdir)
    manager._trees_mine.clear()
    manager._tree_handles.clear()
    trees.fail_open = True
    remove_entry = tree_work._remove_entry
    monkeypatch.setattr(tree_work, "_remove_entry", lambda entry: None if entry.name == "held.txt" else remove_entry(entry))
    assert await host.discard_worktree(tree.id) == {"removed": False}
    assert (await host.ledger.get_tree(tree.id)).state == "discarding"
    monkeypatch.setattr(tree_work, "_remove_entry", remove_entry)
    if there == "a worktree of another repository":
        # Before the host next starts the user put a directory of another repository there.
        (path / ".git").write_text(f"gitdir: {(tmp_path / 'another').as_posix()}/.git/worktrees/{tree.id}\n", encoding="utf-8")
    else:
        # (As an earlier build could leave it: files, and the one that said whose they are gone.)
        (path / ".git").unlink()

    # Off the record, and not told of as removed: it is there, and is not the host's to remove.
    assert await manager.reconcile_trees() == {"removed": [], "kept": []}
    assert await host.ledger.trees() == [] and (path / "held.txt").exists()


async def test_what_was_being_said_to_a_commission_as_its_changes_began_to_be_left_for_the_user_takes_it_up_again(hosts, tmp_path):
    start, reached, go = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait_to_start() -> None:
        await start.wait()

    host, trees, _one, two, members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path,
        [[wait_to_start, *_write("links.txt", "repaired")], _report("links repaired"), _report("the footer too")],
    )
    manager = host.task_agents
    await host.set_landing_settings(mode="ask")
    put_down, update_tree, chosen = host.ledger.to_tell_add, host.ledger.update_tree, manager.landing.get
    waiting = _waiting_for_its_end(manager)
    hold, writing = asyncio.Event(), asyncio.Event()

    async def before_it_is_left() -> Any:
        # (Its changes are about to be left for the user: held here until something is being said to it.)
        reached.set()
        await go.wait()
        return await chosen()

    async def slow_to_write(commission_id: str, kind: str, text: str, **more: Any) -> Any:
        if commission_id == two.commission_id and kind == "said" and not hold.is_set():
            writing.set()
            await hold.wait()
        return await put_down(commission_id, kind, text, **more)

    async def as_it_is_left(tree_id: str, **values: Any) -> Any:
        if values.get("state") == "held" and not hold.is_set():
            # What was being said is on record now, and is about to be steered in: it comes to wait instead.
            del sent[:]
            hold.set()
            await wait_until(lambda: waiting, timeout=5, what="what was being said having come to wait")
            assert not saying.done()
        return await update_tree(tree_id, **values)

    manager.landing.get = before_it_is_left
    host.ledger.to_tell_add = slow_to_write
    host.ledger.update_tree = as_it_is_left
    host.release.set()
    start.set()
    await asyncio.wait_for(reached.wait(), 15)
    saying = asyncio.ensure_future(manager.tell(two.commission_id, "and the footer too"))
    await asyncio.wait_for(writing.wait(), 5)
    go.set()

    # Not steered into the session that the end of this closes, and not lost: it takes the commission up again.
    assert await asyncio.wait_for(saying, 15) is True
    await wait_until(lambda: "and the footer too" in _said_to(members["broken links"]), what="its being told so")
    left = await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="its having gone on")
    await wait_until(lambda: not manager._landing_ends, what="what keeps back what is said to it being lifted")
    # (On record as said once: taken up again, it is not put on record a second time.)
    assert len(await _events(host, two.commission_id, "told")) == 1
    del left


async def test_what_is_said_to_a_commission_that_came_to_be_stuck_while_it_was_put_on_record_takes_it_up_again(hosts, tmp_path):
    start, reached, go = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait_to_start() -> None:
        await start.wait()

    host, trees, _one, two, members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path,
        [[wait_to_start, *_write("links.txt", "repaired")], _report("links repaired"), _report("the footer too")],
    )
    manager = host.task_agents
    await host.set_landing_settings(mode="ask")
    put_down, chosen, wrap_up = host.ledger.to_tell_add, manager.landing.get, manager._wrap_up_in_tree
    hold, writing = asyncio.Event(), asyncio.Event()
    steered: list[bool] = []

    async def before_it_is_left() -> Any:
        reached.set()
        await go.wait()
        return await chosen()

    async def slow_to_write(commission_id: str, kind: str, text: str, **more: Any) -> Any:
        if commission_id == two.commission_id and kind == "said" and not hold.is_set():
            writing.set()
            await hold.wait()
        return await put_down(commission_id, kind, text, **more)

    async def before_its_session_is_closed(commission_id: str) -> None:
        if commission_id == two.commission_id and not hold.is_set():
            # Stuck on record, and nothing keeps what is said back any more; its session is still open,
            # a moment before it is closed. What was being said is on record now.
            assert manager._landing_ends == {} and (await host.ledger.get(commission_id)).status == "blocked"
            del sent[:]
            hold.set()
            await asyncio.sleep(0.05)
            steered.append((two.commission_id, "steer") in sent)
        await wrap_up(commission_id)

    manager.landing.get = before_it_is_left
    host.ledger.to_tell_add = slow_to_write
    manager._wrap_up_in_tree = before_its_session_is_closed
    host.release.set()
    start.set()
    await asyncio.wait_for(reached.wait(), 15)
    saying = asyncio.ensure_future(manager.tell(two.commission_id, "and the footer too"))
    await asyncio.wait_for(writing.wait(), 5)
    go.set()

    # Not steered into the session that is about to be closed: it takes the commission up again, said once.
    assert await asyncio.wait_for(saying, 15) is True
    await wait_until(lambda: steered, what="its session being seen to")
    assert steered == [False]
    await wait_until(lambda: "and the footer too" in _said_to(members["broken links"]), what="its being told so")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="its having gone on")
    await wait_status(host, two.commission_id, "blocked")
    assert len(await _events(host, two.commission_id, "told")) == 1


async def test_nothing_is_handed_on_to_a_commission_that_is_over_while_its_session_is_still_open(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(
        hosts, tmp_path, second=[_write("links.txt", "repaired"), _report("links repaired")]
    )
    manager = host.task_agents
    await wait_until(lambda: two.commission_id in manager._tree_of, what="it having its worktree")
    live = manager._sessions[two.commission_id]
    stands, place = await host.ledger.get(two.commission_id), await host.ledger.get_session(live.session_id)
    was = live.stands
    # As a landing leaves it once its changes are left for the user: stuck on record, its session not closed yet.
    live.stands = dataclasses.replace(stands, status="blocked")
    try:
        assert (await manager._hand_to(stands, place, [])).outcome == "held"
    finally:
        live.stands = was
    host.release.set()
    await wait_status(host, two.commission_id, "done")


async def test_what_is_said_to_a_commission_whose_session_began_to_close_as_it_was_put_on_record_is_not_steered_into_it(hosts, tmp_path):
    hold = asyncio.Event()

    async def wait() -> None:
        await hold.wait()

    host, trees, _one, two, members, sent = await _said_as_its_end_is_written(
        hosts, tmp_path, [[wait, *_write("links.txt", "repaired")], _report("links repaired")]
    )
    manager = host.task_agents
    await wait_until(lambda: len(members["broken links"].requests) >= 1, what="the second one being at work")
    live = manager._sessions[two.commission_id]
    put_down = host.ledger.to_tell_add

    async def as_it_begins_to_close(commission_id: str, kind: str, text: str, **more: Any) -> Any:
        if commission_id == two.commission_id and kind == "said":
            # Its session is on its way out by the time this is on record (it is being closed to rest, say).
            live.closing = True
            del sent[:]
        return await put_down(commission_id, kind, text, **more)

    host.ledger.to_tell_add = as_it_begins_to_close
    try:
        # On record: it is said where the commission goes on.
        assert await manager.tell(two.commission_id, "and the footer too") is True
        assert (two.commission_id, "steer") not in sent
    finally:
        live.closing = False
        host.ledger.to_tell_add = put_down
    host.release.set()
    hold.set()
    await wait_status(host, two.commission_id, "done")
    assert "and the footer too" in _said_to(members["broken links"])


async def test_a_member_that_has_a_worktree_for_its_commission_is_no_longer_one_that_does_without(hosts, tmp_path):
    release, go = asyncio.Event(), asyncio.Event()

    async def wait() -> None:
        await release.wait()

    async def wait_to_go() -> None:
        await go.wait()

    leader_llm = ScriptedLLM([*_hand_over(), *_hand_over(description="second writer")])
    members = {
        "the header": ScriptedLLM([[wait, *_report("header fixed")]]),
        "broken links": ScriptedLLM([
            _write("links.txt", "half"), _report("which pages?", status="blocked"),
            [wait_to_go, *_write("more.txt")], _report("all of them"),
        ]),
    }
    host, trees, workdir = await _shop(hosts, tmp_path, _by_role(leader_llm, members))
    manager = host.task_agents
    make_tree = manager._make_tree
    made: list[tuple[bool, bool]] = []

    async def having_done_without(commission: Any, kept: Any, home: str) -> Any:
        # (It did without one for the commission it was at before this, and counted as one that
        # writes in the project's directory then.)
        manager._direct_now.add(kept.id)
        row = await make_tree(commission, kept, home)
        made.append((kept.id in manager._direct_now, kept.id in manager._tree_sessions))
        return row

    manager._make_tree = having_done_without
    await _dispatch(host, FIRST)
    await wait_until(lambda: len(members["the header"].requests) >= 1, what="the first member being at work")
    two = await _dispatch(host, SECOND)
    release.set()
    await wait_status(host, two.commission_id, "blocked")
    # One was made for it: from the moment it is its own, it is not counted as writing in the directory.
    assert made == [(False, True)]
    await wait_until(lambda: not manager._tree_tasks, what="its worktree being seen to")
    member = await _session_of(host, two.commission_id)
    # Likewise where it goes on in the worktree its commission left.
    manager._direct_now.add(member.id)
    assert await host.tell(two.commission_id, "every page")
    await wait_until(lambda: len(members["broken links"].requests) >= 3, what="its going on in its worktree")
    assert member.id not in manager._direct_now and member.id in manager._tree_sessions
    assert await manager._works_in_tree(member)
    go.set()
    await wait_status(host, two.commission_id, "done")


async def test_a_start_that_read_a_members_seat_before_it_was_made_one_that_only_reads_makes_no_worktree(hosts, tmp_path):
    host, trees, workdir, one, two, _members = await _two_members(hosts, tmp_path, [_report("links repaired")])
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    await wait_status(host, two.commission_id, "done")
    # The member as a start of it read it: one that changes files, in a worktree of its own.
    as_read = await _session_of(host, two.commission_id)
    assert as_read.seat == "tree" and await host.ledger.trees() == []
    made_before = trees.creates

    changed = await host.change_duty(as_read.id, "scout")

    assert (changed["preset"], changed["seat"]) == ("scout", "")
    # What that start goes on to do: no worktree is put on record for it, nor made.
    commission = await host.ledger.get(two.commission_id)
    made, why, _detail = await host.task_agents._make_tree(commission, as_read, str(workdir))
    assert (made, why) == (None, "seat_changed")
    assert await host.ledger.trees() == [] and trees.creates == made_before


async def test_a_member_at_work_in_the_directory_is_waited_for_until_that_run_is_over_whatever_seat_it_is_given(
    hosts, tmp_path
):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    llm = ScriptedLLM([[wait, *_write("a.txt")], _report("header fixed"), _write("b.txt"), _report("footer fixed")])
    host, _trees, workdir = await _shop(hosts, tmp_path, llm)
    manager = host.task_agents
    first = (await host.open_member("Lan", "Shop site", preset="general"))["session_id"]
    other = (await host.open_member("Lan", "Shop site", preset="scout"))["session_id"]

    async def filed_in(session_id: str, text: str) -> Any:
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=text, dispatch_text=text, source="dispatch", route="task_agent", lang="en",
            project="Shop site",
        )
        commission = await host.ledger.update(commission.id, session_id=session_id)
        assert await manager.submit(commission)
        return commission

    one = await filed_in(first, "fix the header")
    await wait_until(lambda: len(llm.requests) >= 1, what="the first member being at work")
    # Made one that only reads while it is at work, and the other one that changes files: that one
    # works in the project's directory, and waits for the run that still does.
    assert (await host.change_duty(first, "scout"))["at_work"]
    assert (await host.change_duty(other, "general"))["seat"] == ""
    # Made one that changes files again before its run is over: beside the other now, so in a
    # worktree of its own from its next commission on. The run it is at is where it was.
    again = await host.change_duty(first, "general")
    assert (again["seat"], again["at_work"]) == ("tree", True)
    assert manager._writes_in.get(first) == ("Shop site", first)

    two = await filed_in(other, "fix the footer")
    await manager.settle()
    assert manager.queued == [two.id] and len(llm.requests) == 1 and not (workdir / "b.txt").exists()
    release.set()
    await wait_status(host, one.id, "done")
    await wait_status(host, two.id, "done")
    assert (workdir / "a.txt").exists() and (workdir / "b.txt").exists()
    # Over, it is one that works in a worktree: nobody waits for it in the directory any more.
    await wait_until(lambda: first not in manager._direct_now, what="its run in the directory being over")


@pytest.mark.parametrize("pending_state", ["pending", "error", "clean"])
async def test_clean_worktree_after_run_checks_pending_delivery_before_removal(
    hosts, tmp_path, pending_state
):
    go = asyncio.Event()

    async def wait_to_report() -> None:
        await go.wait()

    host, trees, _workdir, one, two, _members = await _two_members(
        hosts,
        tmp_path,
        second=[[wait_to_report, *_report("which pages?", status="blocked")]],
    )
    checked: list[str] = []

    async def fake_has_pending_delivery(worktree: Worktree) -> bool:
        checked.append(worktree.id)
        if pending_state == "error":
            raise OSError("delivery metadata unreadable")
        return pending_state == "pending"

    trees.has_pending_delivery = fake_has_pending_delivery
    go.set()
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="its worktree being seen to")

    tree_id = two.commission_id[:12]
    assert checked == [tree_id]
    if pending_state in {"pending", "error"}:
        (tree,) = await host.ledger.trees()
        assert (tree.id, tree.state, tree.reason) == (tree_id, "unlanded", "stopped")
        assert trees.removed == [] and Path(tree.path).is_dir()
    else:
        assert await host.ledger.trees() == []
        assert trees.removed == [tree_id] and not host.paths.worktree_dir(tree_id).exists()


@pytest.mark.parametrize("pending_state", ["pending", "error"])
async def test_auto_complete_and_manual_land_preserve_worktree_with_pending_delivery(
    hosts, tmp_path, pending_state
):
    go = asyncio.Event()

    async def wait_to_report() -> None:
        await go.wait()

    # Clean worktree finishes with status="ready" (auto-complete returns unchanged from WorkingFiles)
    # while has_pending_delivery() reports an unfinished PR delivery (or fails to read metadata).
    host, trees, _workdir, one, two, _members = await _two_members(
        hosts,
        tmp_path,
        second=[[wait_to_report, *_report("nothing new to edit")]],
    )
    checked: list[str] = []

    async def fake_has_pending_delivery(worktree: Worktree) -> bool:
        checked.append(worktree.id)
        if pending_state == "error":
            raise OSError("delivery metadata unreadable")
        return True

    trees.has_pending_delivery = fake_has_pending_delivery
    go.set()
    host.release.set()
    await wait_status(host, one.commission_id, "done")
    stuck = await wait_status(host, two.commission_id, "blocked")
    await wait_until(lambda: not host.task_agents._tree_tasks, what="auto-complete landing settling")

    tree_id = two.commission_id[:12]
    assert tree_id in checked
    (tree,) = await host.ledger.trees()
    assert (tree.id, tree.state, tree.reason) == (tree_id, "unlanded", "failed")
    assert trees.removed == [] and Path(tree.path).is_dir()
    assert "pending pull request delivery" in stuck.result_summary

    # Manual land_worktree with default WorkingFiles must also keep the worktree while PR delivery is pending.
    manual = await host.land_worktree(tree.id)
    assert manual["status"] == "failed" and "pending pull request delivery" in manual["detail"]
    (still_there,) = await host.ledger.trees()
    assert still_there.id == tree_id and still_there.state == "unlanded" and trees.removed == [] and Path(tree.path).is_dir()

    # If the worktree was previously kept, a blocked manual land_worktree must restore "kept" (not stay "landing").
    kept = await host.keep_worktree(tree.id)
    assert kept["state"] == "kept"
    manual_kept = await host.land_worktree(tree.id)
    assert manual_kept["status"] == "failed" and "pending pull request delivery" in manual_kept["detail"]
    (still_kept,) = await host.ledger.trees()
    assert still_kept.id == tree_id and still_kept.state == "kept" and trees.removed == []
    # Not stuck in "landing": explicit discard succeeds without ValueError("at_work").
    assert await host.discard_worktree(tree.id) == {"removed": True}
