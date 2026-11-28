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

"""Task agents that last: the row each has, being dismissed and recalled, and what one has done.

A project's leader, a member of a project and a task agent of one
commission each are a row of ``agents``, which their sessions belong to.
A member and one of a commission are shelved when the user dismisses
them, or when their last commission was over for
``SESSION_SINGLE_LIFETIME_DAYS`` days: they take no work until the user
recalls them, where they were or into another project
(``NekoPowerHost.dismiss``, ``recall``, ``library``, ``resume``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings as settings
from nekopower.host.ledger import AGENT_KINDS, Ledger
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime

pytestmark = pytest.mark.unit

DAY = 86400.0
LIFETIME = settings.SESSION_SINGLE_LIFETIME_DAYS * DAY
TOKEN = "console-token"
HEADERS = {TOKEN_HEADER: TOKEN}


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def ledger(tmp_path: Path) -> Any:
    clock = Clock()
    book = Ledger(tmp_path / "nekopower" / "ledger.db", clock=clock)
    book.clock = clock  # type: ignore[attr-defined]
    yield book
    await book.close()


async def _member(ledger: Ledger, name: str = "Shop/worker", project: str = "Shop", **values: Any) -> Any:
    return await ledger.create_session(name=name, lanlan_name="Lan", kind="line", project=project, **values)


async def _job(ledger: Ledger, session: Any, title: str = "fix the cart", status: str = "done", **values: Any) -> Any:
    """File a commission of hers in a session and bring it to ``status``."""
    fields = {
        "lanlan_name": "Lan", "title": title, "dispatch_text": title, "source": "dispatch", "route": "task_agent",
        "project": session.project, "session_id": session.id, "status": "queued", **values,
    }
    commission, _ = await ledger.create(**fields)
    if status != "queued":
        await ledger.transition(commission.id, "working")
    if status not in ("queued", "working"):
        await ledger.transition(commission.id, status, result_summary=f"{title}: {status}")
    return await ledger.get(commission.id)


# -- the row of a task agent --------------------------------------------------


async def test_every_session_that_is_a_task_agents_own_is_made_with_one_and_no_other_is(ledger):
    made = {
        kind: await ledger.create_session(name=f"one {kind}", lanlan_name="Lan", kind=kind, project="Shop")
        for kind in ("project", "line", "single", "child", "fork")
    }
    for kind, session in made.items():
        agent = await ledger.agent_of(session.id)
        if kind in AGENT_KINDS:
            assert session.agent_id == session.id
            assert (agent.id, agent.name, agent.session_id, agent.dismissed_at) == (session.id, session.name, session.id, None)
        else:
            assert session.agent_id is None and agent is None
    assert set(await ledger.agents_of(item.id for item in made.values())) == {made[kind].id for kind in AGENT_KINDS}


async def test_a_ledger_of_an_earlier_build_has_its_sessions_given_their_task_agents(tmp_path):
    path = tmp_path / "ledger.db"
    before = Ledger(path)
    member = await before.create_session(name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop")
    child = await before.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    await before.close()
    # As a build before this one left it: no task agents, and the version it wrote.
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM agents")
    conn.execute("UPDATE sessions SET agent_id = NULL")
    conn.execute("PRAGMA user_version=10")
    conn.commit()
    conn.close()

    for _ in range(2):  # opened again, nothing is left to do
        after = Ledger(path)
        agent = await after.agent_of(member.id)
        assert (agent.id, agent.name, agent.session_id) == (member.id, "Shop/worker", member.id)
        assert await after.agent_of(child.id) is None
        assert await after.session_alive(await after.get_session(member.id))
        assert await after.run(lambda conn: conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]) == 1
        await after.close()


# -- shelved, dismissed, recalled ---------------------------------------------


async def test_a_dismissed_task_agent_takes_no_work_until_it_is_recalled(ledger):
    member = await _member(ledger)
    assert await ledger.session_alive(member) and await ledger.shelved(member) == ""

    session, agent, changed = await ledger.dismiss_agent(member.id)
    assert changed and agent.dismissed_at == ledger.clock.now
    # (Read a moment before it was dismissed: asked of the ledger all the same.)
    assert not await ledger.session_alive(member)
    assert await ledger.shelved(member) == "dismissed"
    assert (await ledger.dismiss_agent(member.id))[2] is False

    ledger.clock.now += 60
    session, agent, changed = await ledger.recall_agent(member.id)
    assert changed and session.id == member.id
    assert (agent.dismissed_at, agent.recalled_at) == (None, ledger.clock.now)
    assert await ledger.session_alive(member)
    # One that takes work as it stands is left as it is.
    assert (await ledger.recall_agent(member.id))[2] is False


async def test_idle_for_the_lifetime_it_is_shelved_and_recalled_it_counts_from_then(ledger):
    member = await _member(ledger)
    await _job(ledger, member)
    ledger.clock.now += LIFETIME - 1
    assert await ledger.shelved(member) == ""
    ledger.clock.now += 1
    assert await ledger.shelved(member) == "idle"
    assert not await ledger.session_alive(member)

    session, agent, changed = await ledger.recall_agent(member.id)
    assert changed and session.id == member.id
    assert await ledger.session_alive(member)
    ledger.clock.now += LIFETIME - 1
    assert await ledger.session_alive(member)
    ledger.clock.now += 1
    assert await ledger.shelved(member) == "idle"


async def test_a_leader_is_never_shelved_and_only_its_own_session_dismisses_or_recalls_a_task_agent(ledger):
    leader = await ledger.create_session(name="Shop", lanlan_name="Lan", kind="project", project="Shop")
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=leader.id)
    ledger.clock.now += LIFETIME * 5
    assert await ledger.session_alive(leader) and await ledger.shelved(leader) == ""
    for session in (leader, child):
        with pytest.raises(ValueError, match="not_dismissable"):
            await ledger.dismiss_agent(session.id)
        with pytest.raises(ValueError, match="not_recallable"):
            await ledger.recall_agent(session.id)
    assert await ledger.dismiss_agent("nobody") == (None, None, False)
    assert await ledger.recall_agent("nobody") == (None, None, False)


@pytest.mark.parametrize("status", ["queued", "working", "waiting_user"])
async def test_one_with_a_commission_under_way_is_not_dismissed(ledger, status):
    member = await _member(ledger)
    commission = await _job(ledger, member, status="queued" if status == "queued" else "working")
    if status == "waiting_user":
        await ledger.transition(commission.id, "waiting_user")
    with pytest.raises(ValueError, match="at_work"):
        await ledger.dismiss_agent(member.id)
    assert (await ledger.agent_of(member.id)).dismissed_at is None


async def test_what_is_filed_in_a_dismissed_one_all_the_same_is_seen_through(ledger):
    # Whoever placed it read that the session takes work a moment before it was dismissed.
    member = await _member(ledger)
    await ledger.dismiss_agent(member.id)
    commission = await _job(ledger, member, status="queued")
    assert await ledger.session_alive(member) and await ledger.shelved(member) == ""
    await ledger.transition(commission.id, "working")
    await ledger.transition(commission.id, "done")
    assert not await ledger.session_alive(member)
    assert await ledger.shelved(member) == "dismissed"


async def test_one_with_work_in_a_worktree_that_is_not_landed_is_not_dismissed_nor_given_a_new_session(ledger, tmp_path):
    member = await _member(ledger)
    await ledger.add_tree(
        id="left", session_id=member.id, project="Shop", project_dir=str(tmp_path), path=str(tmp_path / "left"),
        workdir=str(tmp_path / "left"), state="unlanded",
    )
    with pytest.raises(ValueError, match="tree_not_landed"):
        await ledger.dismiss_agent(member.id)
    ledger.clock.now += LIFETIME
    with pytest.raises(ValueError, match="tree_not_landed"):
        await ledger.recall_agent(member.id, into={"kind": "line", "project": "Blog", "workdir": None, "seat": ""})
    assert (await ledger.agent_of(member.id)).session_id == member.id
    assert (await ledger.get_session(member.id)).name == "Shop/worker"
    # Where it is, it goes on with what it has: what clashes goes back to it.
    assert (await ledger.recall_agent(member.id))[2] is True
    # One the user sees to personally holds nothing back.
    await ledger.update_tree("left", state="kept")
    assert (await ledger.dismiss_agent(member.id))[2] is True


async def test_recalled_into_another_project_it_works_in_a_new_session_and_the_one_it_had_is_its_past(ledger):
    member = await _member(ledger, preset="scout", title="Cart keeper", title_by="user", duty="the cart", workdir="D:/shop")
    await ledger.write_card(member.id, by="self", duty="keeps the cart working")
    await ledger.write_card(member.id, by="review", summary="Fixed the cart twice.")
    await _job(ledger, member)
    await ledger.dismiss_agent(member.id)
    ledger.clock.now += 30

    made, agent, changed = await ledger.recall_agent(
        member.id, into={"kind": "line", "project": "Blog", "workdir": "D:/blog", "seat": "tree"}
    )
    assert changed and made.id != member.id
    assert (made.name, made.kind, made.project, made.workdir, made.seat) == ("Shop/worker", "line", "Blog", "D:/blog", "tree")
    assert (made.preset, made.title, made.title_by, made.duty, made.duty_by, made.summary, made.summary_by) == (
        "scout", "Cart keeper", "user", "keeps the cart working", "self", "Fixed the cart twice.", "review",
    )
    # Nothing of where it ran goes with it: that is settled anew, and nothing was said in it.
    assert (made.agent_id, made.model_ident, made.session_dir, made.preset_told) == (agent.id, "", None, "")
    assert (agent.session_id, agent.dismissed_at, agent.recalled_at) == (made.id, None, ledger.clock.now)
    assert await ledger.session_alive(made)

    past = await ledger.get_session(member.id)
    assert (past.name, past.project, past.agent_id) == ("Shop/worker (past)", "Shop", agent.id)
    assert not await ledger.session_alive(past) and await ledger.shelved(past) == "dismissed"
    for refused in (ledger.dismiss_agent, ledger.recall_agent):
        with pytest.raises(ValueError, match="not_"):
            await refused(past.id)
    # Its record is one, whichever of its sessions it is asked by.
    for session_id in (made.id, past.id):
        record = await ledger.resume(session_id)
        assert record["agent"].id == agent.id and record["session"].id == made.id
        assert [item.id for item in record["sessions"]] == [made.id, past.id]
        assert record["counts"] == {"done": 1}
        assert [event["kind"] for event in record["events"]] == ["recalled", "dismissed"]
    recalled = record["events"][0]
    assert recalled["session_id"] == made.id
    assert recalled["detail"] == {
        "by": "user", "from_session": past.id, "from_project": "Shop", "session": made.id, "project": "Blog",
    }


async def test_what_a_recalled_task_agents_new_session_is_given_is_checked(ledger):
    member = await _member(ledger)
    with pytest.raises(ValueError):
        await ledger.recall_agent(member.id, into={"kind": "project", "project": "Blog"})
    with pytest.raises(ValueError):
        await ledger.recall_agent(member.id, into={"kind": "line", "preset": "boss"})


async def test_dismissing_and_recalling_are_on_record_with_the_commission_last_filed_there(ledger):
    member = await _member(ledger)
    first = await _job(ledger, member, "first")
    ledger.clock.now += 1
    last = await _job(ledger, member, "last")
    await ledger.dismiss_agent(member.id)
    await ledger.recall_agent(member.id)

    def kinds(events: list[Any]) -> list[str]:
        return [event.type for event in events if event.type in ("dismissed", "recalled")]

    assert kinds(await ledger.events(first.id)) == []
    events = await ledger.events(last.id)
    assert kinds(events) == ["dismissed", "recalled"]
    assert [event.payload for event in events if event.type == "dismissed"] == [{"session": member.id, "by": "user"}]
    # One nothing was ever filed in has it on record with the task agent alone.
    fresh = await _member(ledger, "Shop/scout")
    await ledger.dismiss_agent(fresh.id)
    assert [event["kind"] for event in (await ledger.resume(fresh.id))["events"]] == ["dismissed"]


async def test_a_change_of_preset_is_on_record_with_a_task_agent_no_commission_was_ever_given(ledger):
    member = await _member(ledger)
    _, was, on = await ledger.change_preset(member.id, "scout", by="user")
    assert (was, on) == ("general", None)
    assert (await ledger.resume(member.id))["events"] == [
        {"at": ledger.clock.now, "kind": "duty_changed", "session_id": member.id,
         "detail": {"from": "general", "to": "scout", "by": "user"}}
    ]


# -- what one has done --------------------------------------------------------


async def test_what_a_task_agent_has_done_is_put_together_from_all_its_sessions_and_their_copies(ledger):
    member = await _member(ledger)
    done = await _job(ledger, member, "fix the cart")
    ledger.clock.now += 10
    failed = await _job(ledger, member, "ship it", status="failed")
    ledger.clock.now += 10
    # Carried on in a copy of its session: its own all the same.
    copy = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    beside = await _job(ledger, copy, "what does the cart cost")
    # A task agent it started, and a question another session asked a copy of it: neither is a commission of its own.
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    await _job(ledger, child, "look it up", parent_id=done.id)
    await _job(ledger, copy, "asked by another", parent_id=done.id, source="ask")
    # And another task agent's is not its.
    other = await _member(ledger, "Shop/other")
    await _job(ledger, other, "something else")
    await ledger.add_usage(session_id=member.id, commission_id=done.id, requests=2, tokens_in=100, tokens_out=10)
    ledger.clock.now += 10
    under_way = await _job(ledger, member, "one more", status="working")

    record = await ledger.resume(member.id, limit=3)
    assert record["counts"] == {"done": 2, "failed": 1, "working": 1}
    assert [item.id for item in record["jobs"]] == [under_way.id, beside.id, failed.id]
    assert record["more"] is True
    older = await ledger.resume(member.id, limit=3, before=record["next"])
    assert [item.id for item in older["jobs"]] == [done.id] and older["more"] is False
    assert (record["usage"]["requests"], record["usage"]["tokens_in"], record["usage"]["tokens_out"]) == (2, 100, 10)
    assert record["projects"] == [
        {"project": "Shop", "first_at": done.created_at, "last_at": under_way.updated_at, "done": 2, "commissions": 4}
    ]
    assert await ledger.resume(child.id) is None and await ledger.resume("nobody") is None


async def test_the_projects_a_task_agent_worked_for_are_those_of_its_commissions_wherever_it_is_now(ledger):
    member = await _member(ledger)
    await _job(ledger, member, "fix the cart")
    await ledger.dismiss_agent(member.id)
    ledger.clock.now += 100
    made, _, _ = await ledger.recall_agent(member.id, into={"kind": "line", "project": "Blog"})
    await _job(ledger, made, "write a post")
    await _job(ledger, made, "write another", status="cancelled")
    record = await ledger.resume(made.id)
    assert [(item["project"], item["done"], item["commissions"]) for item in record["projects"]] == [
        ("Blog", 1, 2), ("Shop", 1, 1),
    ]


# -- the library --------------------------------------------------------------


async def test_the_library_lists_those_that_take_no_work_the_one_shelved_last_first(ledger):
    old = await _member(ledger, "Shop/old")
    await _job(ledger, old)
    loose = await ledger.create_session(name="weather", lanlan_name="Lan", kind="single")
    ledger.clock.now += LIFETIME
    working = await _member(ledger, "Shop/working")
    dismissed = await _member(ledger, "Shop/dismissed")
    await ledger.dismiss_agent(dismissed.id)
    # Dismissed, with something filed in it since: it is at that, and not there to be recalled.
    busy = await _member(ledger, "Shop/busy")
    await ledger.dismiss_agent(busy.id)
    await _job(ledger, busy, status="working")
    elsewhere = await _member(ledger, "Blog/writer", project="Blog")
    await ledger.dismiss_agent(elsewhere.id)
    leader = await ledger.create_session(name="Shop", lanlan_name="Lan", kind="project", project="Shop")

    rows, total = await ledger.library(project="Shop")
    assert [(row.session.id, row.shelved, row.done) for row in rows] == [(dismissed.id, "dismissed", 0), (old.id, "idle", 1)]
    assert total == 2 and rows[0].since == ledger.clock.now and rows[1].since == old.last_active_at + 0.0
    assert [row.session.id for row in (await ledger.library(loose=True))[0]] == [loose.id]
    everyone, total = await ledger.library()
    assert {row.session.id for row in everyone} == {dismissed.id, old.id, loose.id, elsewhere.id} and total == 4
    assert working.id not in {row.session.id for row in everyone} and leader.id not in {row.session.id for row in everyone}
    page, total = await ledger.library(limit=1, offset=1)
    assert len(page) == 1 and total == 4
    assert (await ledger.library(lanlan_name="Someone else"))[1] == 0
    # Recalled, it is there no longer.
    await ledger.recall_agent(old.id)
    assert [row.session.id for row in (await ledger.library(project="Shop"))[0]] == [dismissed.id]


# -- the board ----------------------------------------------------------------


async def _on_board(ledger: Ledger, **more: Any) -> list[str]:
    rows = await ledger.board_rows(
        recent_since=ledger.clock.now - 3 * DAY, child_since=0.0, day_start=0.0, loose_max=10, children_max=5,
        events_each=5, **more,
    )
    assert {item.agent_id for item in rows.sessions if item.agent_id} == set(rows.agents)
    return [item.name for item in rows.sessions]


async def test_a_dismissed_task_agent_is_off_the_board_and_is_not_the_one_its_project_is_shown_with(ledger):
    earlier = await _member(ledger, "Shop/earlier")
    ledger.clock.now += 10 * DAY
    later = await _member(ledger, "Shop/later")
    loose = await ledger.create_session(name="weather", lanlan_name="Lan", kind="single")
    assert await _on_board(ledger) == ["Shop/later", "weather"]

    await ledger.dismiss_agent(later.id)
    await ledger.dismiss_agent(loose.id)
    # The project is shown with the one last in use that is still its member.
    assert await _on_board(ledger) == ["Shop/earlier"]
    # While something is under way in it, it is there all the same.
    await _job(ledger, later, status="working")
    assert await _on_board(ledger) == ["Shop/later", "Shop/earlier"]


async def test_a_recalled_task_agent_is_on_the_board_as_one_in_use(ledger):
    first = await _member(ledger, "Shop/first")
    loose = await ledger.create_session(name="weather", lanlan_name="Lan", kind="single")
    ledger.clock.now += 10 * DAY
    await _member(ledger, "Shop/second")
    assert await _on_board(ledger) == ["Shop/second"]
    await ledger.recall_agent(first.id)
    await ledger.recall_agent(loose.id)
    assert await _on_board(ledger) == ["Shop/second", "Shop/first", "weather"]
    # Into another project: the session it left is not shown there any more.
    ledger.clock.now += 10 * DAY
    made, _, _ = await ledger.recall_agent(first.id, into={"kind": "line", "project": "Blog"})
    assert await _on_board(ledger, project="Blog") == ["Shop/first"]
    assert await _on_board(ledger, project="Shop") == ["Shop/second"]


# -- the host -----------------------------------------------------------------


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


async def _shop(hosts: list[Any], tmp_path: Path, preset: str = "general") -> Any:
    """A host with the project "Shop site", the member the user opened it with, and a clock that is set."""
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: ScriptedLLM([])), task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )

    async def nowhere(_directory: str) -> bool:
        return False

    host.task_agents.families._probe = nowhere
    hosts.append(host)
    workdir = tmp_path / "Shop site-files"
    workdir.mkdir()
    opened = await host.open_session("Lan", "Shop site", preset=preset, workdir=str(workdir))
    host.member, host.workdir = opened["session_id"], workdir
    host.clock = Clock((await host.ledger.get_session(host.member)).last_active_at)
    host.ledger._clock = host.clock
    return host


async def _project(host: Any, tmp_path: Path, name: str) -> Path:
    workdir = tmp_path / f"{name}-files"
    workdir.mkdir()
    await host.open_session("Lan", name, preset="scout", workdir=str(workdir))
    return workdir


async def test_dismissed_and_recalled_soon_a_task_agent_goes_on_in_the_session_it_has(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    dismissed = await host.dismiss(host.member)
    assert dismissed["changed"] and dismissed["session_id"] == host.member
    assert [item["session_id"] for item in (await host.library("Shop site"))["familiars"]] == [host.member]

    host.clock.now += LIFETIME - 1
    recalled = await host.recall(host.member)
    assert recalled == {
        "session_id": host.member, "agent_id": host.member, "was": host.member, "project": "Shop site",
        "changed": True, "anew": False,
    }
    assert (await host.library("Shop site"))["total"] == 0
    assert (await host.recall(host.member))["changed"] is False


async def test_recalled_long_after_it_was_last_in_use_it_begins_a_new_session_where_it_was(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    await host.ledger.write_card(host.member, by="user", title="Cart keeper")
    host.clock.now += LIFETIME
    listed = (await host.library("Shop site"))["familiars"]
    assert [(item["session_id"], item["shelved"], item["title"], item["avatar"]) for item in listed] == [
        (host.member, "idle", "Cart keeper", "general")
    ]

    recalled = await host.recall(host.member)
    assert recalled["anew"] and recalled["changed"] and recalled["was"] == host.member
    made = await host.ledger.get_session(recalled["session_id"])
    assert (made.id != host.member, made.name, made.kind, made.project, made.workdir, made.title) == (
        True, "Shop site", "line", "Shop site", str(host.workdir), "Cart keeper",
    )
    # Sent to a model as one that is made, by its preset.
    assert made.model_ident
    assert not await host.ledger.session_alive(await host.ledger.get_session(host.member))
    assert await host.ledger.session_alive(made)
    record = await host.resume(host.member)
    assert record["agent"]["session_id"] == made.id and record["agent"]["shelved"] == ""
    assert [(item["id"], item["current"]) for item in record["sessions"]] == [(made.id, True), (host.member, False)]


async def test_recalled_into_another_project_it_is_a_member_of_that_one_with_the_place_a_new_one_would_get(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    blog = await _project(host, tmp_path, "Blog")
    await host.open_member("Lan", "Blog", preset="general")
    await host.dismiss(host.member)

    recalled = await host.recall(host.member, "Blog")
    assert recalled["anew"] and recalled["project"] == "Blog"
    made = await host.ledger.get_session(recalled["session_id"])
    # Beside a member that changes files in the project's directory, in a worktree of its own.
    assert (made.kind, made.project, made.workdir, made.seat, made.preset) == ("line", "Blog", str(blog), "tree", "general")
    assert [member.id for member in await host.ledger.members("Lan", "Shop site")] == [host.member]
    assert (await host.library("Shop site"))["total"] == 0
    assert (await host.resume(made.id))["events"][0]["detail"]["from_project"] == "Shop site"


async def test_what_is_not_recalled_and_why(hosts, tmp_path, monkeypatch):
    host = await _shop(hosts, tmp_path)
    await _project(host, tmp_path, "Blog")
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]
    with pytest.raises(LookupError):
        await host.recall("nobody")
    with pytest.raises(LookupError):
        await host.dismiss("nobody")
    for refused, code in ((host.recall, "not_recallable"), (host.dismiss, "not_dismissable")):
        with pytest.raises(ValueError, match=code):
            await refused(leader)

    await host.dismiss(host.member)
    with pytest.raises(LookupError, match="No such project"):
        await host.recall(host.member, "No such project")
    # As many members that take work as a project may have: not one more by recalling.
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 1)
    with pytest.raises(ValueError, match="too_many_members"):
        await host.recall(host.member, "Blog")
    assert (await host.recall(host.member))["changed"]  # it is the one its own project has
    await host.dismiss(host.member)
    await host.open_member("Lan", "Shop site", preset="scout")
    with pytest.raises(ValueError, match="too_many_members"):
        await host.recall(host.member)
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 12)

    # A preset the other project does not have: its own template.
    templates = host.paths.space().project_dir("Shop site") / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    (templates / "cart-keeper.md").write_text("---\nname: cart-keeper\ndescription: keeps the cart\n---\nKeep the cart.\n", "utf-8")
    assert (await host.recall(host.member))["changed"]
    await host.change_duty(host.member, "cart-keeper")
    await host.dismiss(host.member)
    with pytest.raises(ValueError, match="bad_preset"):
        await host.recall(host.member, "Blog")
    assert (await host.ledger.agent_of(host.member)).session_id == host.member

    # Its project is archived, and no other is named.
    await host.archive_project("Shop site")
    with pytest.raises(ValueError, match="project_archived"):
        await host.recall(host.member)


async def test_what_a_task_agent_has_done_is_shown_with_its_projects_and_how_each_commission_ended(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    member = await host.ledger.get_session(host.member)
    done = await _job(host.ledger, member, "fix the cart")
    await _job(host.ledger, member, "ship it", status="failed")
    loose, _ = await host.ledger.create(
        lanlan_name="Lan", title="a favour", dispatch_text="a favour", source="dispatch", route="task_agent",
        session_id=member.id, status="queued",
    )
    record = await host.resume(host.member)
    assert record["counts"] == {"all": 3, "done": 1, "failed": 1, "cancelled": 0, "blocked": 0, "under_way": 1}
    assert [(job["title"], job["status"], job["project"]) for job in record["jobs"]] == [
        ("a favour", "queued", None), ("ship it", "failed", "Shop site"), ("fix the cart", "done", "Shop site"),
    ]
    assert record["jobs"][2]["result"] == "fix the cart: done" and record["jobs"][2]["id"] == done.id
    assert [(item["project"], item["archived"], item["commissions"]) for item in record["projects"]] == [
        ("Shop site", False, 2), (None, False, 1),
    ]
    assert record["agent"]["name"] == "Shop site" and record["agent"]["project"] == "Shop site"
    assert await host.resume("nobody") is None


# -- the routes ---------------------------------------------------------------


async def test_the_routes_say_why_a_task_agent_is_not_dismissed_or_recalled(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:

        async def post(path: str, payload: Any = None) -> tuple[int, Any]:
            answer = await client.post(f"/console/familiars/{path}", headers=HEADERS, json=payload)
            body = answer.json()
            return answer.status_code, body.get("detail", {}).get("code") if answer.status_code != 200 else body

        assert await post("nobody/dismiss") == (404, "no_familiar")
        assert await post("nobody/recall") == (404, "no_familiar")
        commission = await _job(host.ledger, await host.ledger.get_session(host.member), status="working")
        assert await post(f"{host.member}/dismiss") == (409, "at_work")
        await host.ledger.transition(commission.id, "done")

        status, body = await post(f"{host.member}/dismiss")
        assert status == 200 and body["changed"] is True
        listed = (await client.get("/console/library", headers=HEADERS, params={"project": "Shop site"})).json()
        assert listed["total"] == 1 and listed["familiars"][0]["session_id"] == host.member
        assert (await client.get("/console/library", headers=HEADERS, params={"loose": "true"})).json()["total"] == 0
        assert await post(f"{host.member}/recall", {"project": "No such project"}) == (404, "no_project")
        assert await post(f"{host.member}/recall", {"project": 3}) == (400, "bad_text")
        status, body = await post(f"{host.member}/recall", {})
        assert status == 200 and (body["changed"], body["anew"]) == (True, False)

        record = (await client.get(f"/console/familiars/{host.member}/resume", headers=HEADERS)).json()
        assert record["counts"]["done"] == 1 and [event["kind"] for event in record["events"]] == ["recalled", "dismissed"]
        assert (await client.get("/console/familiars/nobody/resume", headers=HEADERS)).status_code == 404
        bad = await client.get(f"/console/familiars/{host.member}/resume", headers=HEADERS, params={"limit": 0})
        assert (bad.status_code, bad.json()["detail"]["code"]) == (400, "bad_page")
