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

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings as settings
from nekopower.host.ledger import AGENT_KINDS, Ledger
from config.prompts import prompts_nekopower_sessions as words
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    scripted_runtime,
    wait_status,
)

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
        for kind in ("project", "line", "single", "child", "fork", "dialogue", "outside")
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
    # As a build before this one left it: neither the tables of task agents, nor the column
    # that says whose a session is, nor its index; and the version that build wrote.
    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX sessions_by_agent")
    conn.execute("ALTER TABLE sessions DROP COLUMN agent_id")
    conn.execute("DROP TABLE agents")
    conn.execute("DROP TABLE agent_events")
    conn.execute("PRAGMA user_version=10")
    conn.commit()
    columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert "agent_id" not in columns and not {"agents", "agent_events"} & tables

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


async def test_a_leader_is_not_shelved_for_being_out_of_use_and_only_its_own_session_dismisses_or_recalls_a_task_agent(ledger):
    leader = await ledger.create_session(name="Shop", lanlan_name="Lan", kind="project", project="Shop")
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=leader.id)
    ledger.clock.now += LIFETIME * 5
    assert await ledger.session_alive(leader) and await ledger.shelved(leader) == ""
    # Asked of its row as the board asks it, as well.
    assert (await ledger.agent_of(leader.id)).shelved(leader, ledger.clock.now, LIFETIME) == ""
    # (It takes work as it stands: there is nothing to recall. Dismissing one: ``test_host_staff.py``.)
    assert (await ledger.recall_agent(leader.id))[2] is False
    with pytest.raises(ValueError, match="not_dismissable"):
        await ledger.dismiss_agent(child.id)
    with pytest.raises(ValueError, match="not_recallable"):
        await ledger.recall_agent(child.id)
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


async def test_one_with_a_commission_under_way_in_a_copy_of_its_session_is_not_dismissed(ledger):
    # Carried on in a copy while the session was at another, which is over by now: its work all
    # the same, and a copy is on the board under the session it was made of only.
    member = await _member(ledger)
    await _job(ledger, member)
    copy = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    beside = await _job(ledger, copy, "what does the cart cost", status="working")
    deeper = await ledger.create_session(name="deeper", lanlan_name="Lan", kind="fork", project="Shop", forked_from=copy.id)
    waiting = await _job(ledger, deeper, "and the shipping", status="queued")
    # (Another one's copy is not its.)
    other = await _member(ledger, "Shop/other")
    theirs = await ledger.create_session(name="theirs", lanlan_name="Lan", kind="fork", project="Shop", forked_from=other.id)
    await _job(ledger, theirs, "something else", status="working")
    for under_way in (beside, waiting):
        with pytest.raises(ValueError, match="at_work"):
            await ledger.dismiss_agent(member.id)
        assert (await ledger.agent_of(member.id)).dismissed_at is None
        if under_way.status == "queued":
            await ledger.transition(under_way.id, "working")
        await ledger.transition(under_way.id, "done")
    _, agent, changed = await ledger.dismiss_agent(member.id)
    assert changed and agent.dismissed_at is not None


async def test_one_with_a_commission_under_way_in_a_copy_of_its_session_is_not_given_a_new_session(ledger):
    # Out of use for long itself, while a copy of its session is still at something.
    member = await _member(ledger)
    await _job(ledger, member)
    copy = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    ledger.clock.now += LIFETIME
    beside = await _job(ledger, copy, "what does the cart cost", status="working")
    assert await ledger.shelved(member) == "idle"
    into = {"kind": "line", "project": "Blog", "workdir": None, "seat": ""}
    with pytest.raises(ValueError, match="at_work"):
        await ledger.recall_agent(member.id, into=into)
    # Nothing of it was written: it is where it was, under its name.
    kept = await ledger.get_session(member.id)
    assert (kept.name, (await ledger.agent_of(member.id)).session_id) == (member.name, member.id)
    assert [item.name for item in await ledger.members("Lan", "Blog")] == []
    # Once that is over it is; and one that goes on in the session it has was never held up by it.
    await ledger.transition(beside.id, "done")
    made, agent, changed = await ledger.recall_agent(member.id, into=into)
    assert changed and made.id != member.id and agent.session_id == made.id
    other = await _member(ledger, "Shop/other")
    await _job(ledger, other)
    theirs = await ledger.create_session(name="theirs", lanlan_name="Lan", kind="fork", project="Shop", forked_from=other.id)
    ledger.clock.now += LIFETIME
    await _job(ledger, theirs, "something else", status="working")
    assert (await ledger.recall_agent(other.id))[2] is True


async def test_one_that_gets_a_new_session_keeps_the_account_it_was_made_for_with_its_runtime(ledger):
    """One that was settled as it began, with a runtime nobody named, is settled anew: the runtime may be another by now."""
    into = {"kind": "line", "project": "Blog", "workdir": None, "seat": ""}
    for name, asked in (("Shop/asked", "codex"), ("Shop/unsaid", "")):
        member = await _member(ledger, name)
        await ledger.update_session(member.id, runtime="codex", wanted_runtime=asked, account="b3")
        await ledger.dismiss_agent(member.id)
        made, _, _ = await ledger.recall_agent(member.id, into=into)
        assert made.id != member.id and (made.wanted_runtime, made.account) == (asked, "b3" if asked else "")


async def test_the_card_of_a_session_its_task_agent_left_is_written_by_nobody(ledger):
    member = await _member(ledger, title="Cart keeper")
    await _job(ledger, member)
    helper = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    await ledger.dismiss_agent(member.id)
    # Dismissed, it is in the session it had: its card is written as before.
    assert (await ledger.write_card(member.id, by="user", duty="keeps the cart working"))[1] == ("duty",)
    made, _, _ = await ledger.recall_agent(member.id, into={"kind": "line", "project": "Blog", "workdir": None, "seat": ""})
    assert (made.title, made.duty) == ("Cart keeper", "keeps the cart working")
    for by, lines in (("user", {"title": "Somebody else"}), ("review", {"summary": "Did more."}), ("self", {"duty": "other things"})):
        with pytest.raises(ValueError, match="ended"):
            await ledger.write_card(member.id, by=by, **lines)
    past = await ledger.get_session(member.id)
    assert (past.title, past.duty, past.summary) == ("Cart keeper", "keeps the cart working", "")
    # Where it works now it is written, and so is that of a session that is no task agent's own.
    assert (await ledger.write_card(made.id, by="user", title="Blog keeper"))[1] == ("title",)
    assert (await ledger.write_card(helper.id, by="review", summary="Looked it up."))[1] == ("summary",)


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
        # (The one it did brought it to a level before it was dismissed.)
        assert [event["kind"] for event in record["events"]] == ["recalled", "dismissed", "level_up"]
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
    # Since when each is shelved: dismissed just now; out of use for the lifetime, as of now.
    assert total == 2 and rows[0].since == ledger.clock.now and rows[1].since == old.last_active_at + LIFETIME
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
    await _member(ledger, "Shop/earlier")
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


async def _shop(hosts: list[Any], tmp_path: Path, preset: str = "general", llm: Any = None) -> Any:
    """A host with the project "Shop site" and the member the user opened it with.

    Its ledger goes by a clock that is set, unless its task agents are
    to work (``llm``): what else goes by the time is not set with it.
    """
    talks_to = llm if llm is not None else ScriptedLLM([])
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: talks_to), task_agent_model=fake_model,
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
    if llm is None:
        host.clock = Clock((await host.ledger.get_session(host.member)).last_active_at)
        host.ledger._clock = host.clock
    return host


async def _age(host: Any, session_id: str, seconds: float) -> None:
    """Make a session one that was last in use ``seconds`` earlier than it was, for whatever clock asks."""
    await host.ledger.run(
        lambda conn: conn.execute("UPDATE sessions SET last_active_at = last_active_at - ? WHERE id = ?", (seconds, session_id))
    )


async def _done(host: Any, text: str) -> Any:
    receipt = await host.dispatch(text, lanlan_name="Lan", lang="en")
    await host.brain.settle()
    commission = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    return commission


def _report(summary: str) -> list[Any]:
    return [call("report", {"status": "ready", "summary": summary}), finish("tool_calls")]


def _said(request: list[dict[str, Any]]) -> str:
    return "\n".join(str(message["content"]) for message in request if message.get("role") == "user")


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
    # A leader takes work as it stands, and is not to lead another project (dismissing one: ``test_host_staff.py``).
    assert (await host.recall(leader))["changed"] is False
    with pytest.raises(ValueError, match="not_recallable"):
        await host.recall(leader, "Blog")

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
        assert record["counts"]["done"] == 1
        assert [event["kind"] for event in record["events"]] == ["recalled", "dismissed", "level_up"]
        assert (await client.get("/console/familiars/nobody/resume", headers=HEADERS)).status_code == 404
        bad = await client.get(f"/console/familiars/{host.member}/resume", headers=HEADERS, params={"limit": 0})
        assert (bad.status_code, bad.json()["detail"]["code"]) == (400, "bad_page")

        # Dismissed and long out of use, with a copy of its session at something: a new session is not for it yet.
        assert (await post(f"{host.member}/dismiss"))[0] == 200
        await _age(host, host.member, LIFETIME)
        copy = await host.ledger.create_session(
            name="copy", lanlan_name="Lan", kind="fork", project="Shop site", forked_from=host.member
        )
        beside = await _job(host.ledger, copy, status="working")
        assert await post(f"{host.member}/recall", {}) == (409, "at_work")
        await host.ledger.transition(beside.id, "done")
        status, body = await post(f"{host.member}/recall", {})
        assert status == 200 and (body["changed"], body["anew"]) == (True, True)
        # It works in the new one from here on: the card of the one it left is not the user's to write any more.
        left = await client.patch(f"/console/familiars/{host.member}/card", headers=HEADERS, json={"title": "Old"})
        assert (left.status_code, left.json()["detail"]["code"]) == (409, "card_ended")
        now = await client.patch(f"/console/familiars/{body['session_id']}/card", headers=HEADERS, json={"title": "New"})
        assert (now.status_code, now.json()["written"]) == (200, ["title"])


# -- told who it is, where nothing of it is in the conversation ---------------

KNOWN = words.AGENT_PAST_NOTICE.split("{nonce}")[0]
# What the note may come to, in tokens: measured, and two more.
NOTICE_MOST = 75


async def test_recalled_into_a_new_session_it_is_told_who_it_is_with_its_first_commission_there_and_once(hosts, tmp_path):
    llm = ScriptedLLM([_report("the cart adds up again"), _report("the footer is fine"), _report("still fine")])
    host = await _shop(hosts, tmp_path, llm=llm)
    first = await _done(host, "fix the cart of the Shop site")
    assert first.session_id == host.member
    # Its first commission ever: nothing to tell it of.
    assert KNOWN not in _said(llm.requests[0])
    await host.ledger.write_card(host.member, by="user", title="Cart keeper", duty="keeps the cart of the shop working")
    await _age(host, host.member, LIFETIME)
    assert (await host.board())["projects"][0]["members"][0]["shelved"] == "idle"

    recalled = await host.recall(host.member)
    assert recalled["anew"]
    card = (await host.board())["projects"][0]["members"][0]
    assert (card["id"], card["agent_id"], card["shelved"]) == (recalled["session_id"], host.member, "")

    second = await _done(host, "look at the footer of the Shop site")
    assert second.session_id == recalled["session_id"]
    said = _said(llm.requests[1])
    assert said.count(KNOWN) == 1
    for line in (
        "Addressed as: Shop site",
        "Known as: Cart keeper",
        "Takes: keeps the cart of the shop working",
        f'- "{first.title}" (done): the cart adds up again',
    ):
        assert line in said, line
    # After what the commission is, which it is background to.
    assert said.index("look at the footer") < said.index(KNOWN)

    third = await _done(host, "look at the footer of the Shop site once more")
    assert third.session_id == recalled["session_id"]
    # It is in its conversation by now: not said again.
    assert _said(llm.requests[2]).count(KNOWN) == 1


def _opens(ledger: Ledger) -> Any:
    """What puts the opening message of a commission together, over a ledger alone."""
    from nekopower.host.task_agents.opening import OpeningMixin

    class Opens(OpeningMixin):
        def __init__(self) -> None:
            self._ledger = ledger

    return Opens()


async def test_a_task_agent_is_told_of_the_commissions_it_finished_last_and_of_no_others(ledger, tmp_path):
    member = await _member(ledger, title="Cart keeper")
    jobs = []
    for number in range(5):
        ledger.clock.now += 10
        jobs.append(await _job(ledger, member, f"job {number}"))
    under_way = await _job(ledger, member, "at it now", status="working")
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    part = await _job(ledger, child, "a part of it", parent_id=jobs[0].id)
    leader = await ledger.create_session(name="Shop", lanlan_name="Lan", kind="project", project="Shop")
    led = await _job(ledger, leader, "handed out")
    later = await _job(ledger, leader, "handed out again", status="working")

    # A question another session asked a copy of it, answered last of all: none of its own.
    copy = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    ledger.clock.now += 10
    await _job(ledger, copy, "asked by another", parent_id=jobs[0].id, source="ask")
    opens = _opens(ledger)
    told = await opens._past_said(under_way, await ledger.get_session(member.id))
    assert [line.strip() for line in told.splitlines() if line.strip().startswith("- ")] == [
        f'- "job {number}" (done): job {number}: done' for number in (4, 3, 2)
    ]
    assert "Known as: Cart keeper" in told and "Takes:" not in told and "So far:" not in told
    # The one a commission follows up is told of on its own, with what came of it.
    follows = await _job(ledger, member, "more of job 4", status="queued", continues=jobs[4].id)
    told = await opens._past_said(follows, await ledger.get_session(member.id))
    assert '"job 4"' not in told and '"job 1"' in told
    # Not a task agent another one started, nor a leader; and not one that finished nothing.
    assert await opens._past_said(part, child) == ""
    assert await opens._past_said(later, leader) == "" and led.status == "done"
    fresh = await _member(ledger, "Shop/new")
    assert await opens._past_said(await _job(ledger, fresh, "its first", status="queued"), fresh) == ""


async def test_what_a_task_agent_is_told_of_itself_stays_small(ledger, monkeypatch):
    from utils.tokenize import count_tokens

    # The note is the host's, said once where a conversation begins with nothing of its task
    # agent's earlier work in it. Measured 73.
    # (The name of its marker is made up anew each time and counts a few tokens more or less: one that is set.)
    monkeypatch.setattr("secrets.token_hex", lambda _bytes=8: "0123456789abcdef")
    measured = count_tokens(words.AGENT_PAST_NOTICE.format(nonce="0123456789abcdef"))
    assert measured <= NOTICE_MOST, measured

    async def told(name: str, card: dict[str, str], jobs: list[tuple[str, str]]) -> int:
        member = await _member(ledger, name, **card)
        for title, result in jobs:
            done = await _job(ledger, member, title, status="working")
            await ledger.transition(done.id, "done", result_summary=result)
        now = await _job(ledger, member, "now", status="queued")
        return count_tokens(await _opens(ledger)._past_said(now, await ledger.get_session(member.id)))

    # Its name, a card of ordinary length and three commissions. Measured 236 (about 250 with a marker made up as usual).
    ordinary = await told(
        "Shop/ordinary",
        {
            "title": "Cart keeper",
            "duty": "Keeps the checkout and cart of the shop site working",
            "summary": "Fixed the cart total twice, moved the coupon logic into its own module, and added tests "
            "for the tax rounding.",
        },
        [
            ("fix the cart total", "The cart total now includes shipping; cart.js and its tests changed, all 14 tests pass."),
            ("add coupon codes", "Coupons are applied before tax; coupons.js added, checkout page shows the discount line."),
            ("round tax to cents", "Tax is rounded half up per line; three tests added."),
        ],
    )
    assert ordinary <= 238, ordinary
    # Every line as long as it gets: cut to the cap, whatever is on record. Measured 381 (about 396).
    long = "word " * 400
    longest = await told("Shop/longest", {"title": "t " * 30, "duty": long, "summary": long}, [(long, long)] * 3)
    assert ordinary < longest <= 383, longest


# -- who a commission goes to -------------------------------------------------


async def test_a_dismissed_member_is_given_nothing_and_another_takes_what_would_have_gone_on_in_it(hosts, tmp_path):
    llm = ScriptedLLM([_report("the cart adds up again"), _report("and the footer")])
    host = await _shop(hosts, tmp_path, llm=llm)
    first = await _done(host, "fix the cart of the Shop site")
    assert first.session_id == host.member
    await host.dismiss(host.member)

    second = await _done(host, "fix the cart of the Shop site again")
    assert second.session_id != host.member
    taker = await host.ledger.get_session(second.session_id)
    assert (taker.kind, taker.project) == ("line", "Shop site")
    # It is on the board in the dismissed one's stead, which is in the library.
    assert [card["id"] for card in (await host.board())["projects"][0]["members"]] == [taker.id]
    assert [item["session_id"] for item in (await host.library("Shop site"))["familiars"]] == [host.member]
    # On the timeline of its project, with the commission it worked on last.
    (entry,) = [item for item in (await host.timeline(project="Shop site"))["entries"] if item["kind"] == "dismissed"]
    assert (entry["session_id"], entry["commission_id"], entry["peer"]["type"], entry["detail"]) == (
        host.member, first.id, "user", {"by": "user"},
    )

    await host.recall(host.member)
    (entry,) = [item for item in (await host.timeline(project="Shop site"))["entries"] if item["kind"] == "recalled"]
    assert entry["detail"] == {"by": "user", "to": host.member, "project": "Shop site"}


# -- what a review found ------------------------------------------------------


async def test_which_task_agent_a_session_is_one_of_is_not_for_whoever_makes_it_to_say(ledger):
    member = await _member(ledger)
    with pytest.raises(ValueError, match="agent_id"):
        await ledger.create_session(name="another", lanlan_name="Lan", kind="line", project="Shop", agent_id=member.id)
    with pytest.raises(ValueError, match="agent_id"):
        await ledger.create_session(name="another", lanlan_name="Lan", kind="line", project="Shop", agent_id="nobody")
    assert [item.name for item in await ledger.members("Lan", "Shop")] == ["Shop/worker"]
    # Nor of the leader a project is given.
    with pytest.raises(ValueError, match="agent_id"):
        await ledger.project_session("Lan", "Shop", agent_id=member.id)
    assert await ledger.lead_session("Lan", "Shop") is None
    leader, made = await ledger.project_session("Lan", "Shop", title="Keeper")
    assert made and leader.agent_id == leader.id and (await ledger.agent_of(leader.id)).session_id == leader.id


async def test_the_preset_of_a_session_its_task_agent_left_or_was_dismissed_from_is_not_changed(ledger):
    member = await _member(ledger)
    await ledger.dismiss_agent(member.id)
    with pytest.raises(ValueError, match="ended"):
        await ledger.change_preset(member.id, "scout", by="user")
    # While something filed in it all the same is under way, it is at work as any other.
    commission = await _job(ledger, member, status="working")
    assert (await ledger.change_preset(member.id, "scout", by="user"))[1] == "general"
    await ledger.transition(commission.id, "done")

    made, _, _ = await ledger.recall_agent(member.id, into={"kind": "line", "project": "Blog"})
    with pytest.raises(ValueError, match="ended"):
        await ledger.change_preset(member.id, "planner", by="user")
    # Nothing of it is on record, with the session or with the task agent; the one it works in is changed.
    assert (await ledger.get_session(member.id)).preset == "scout"
    assert [event["kind"] for event in (await ledger.resume(made.id))["events"]].count("duty_changed") == 1
    assert (await ledger.change_preset(made.id, "planner", by="user"))[0].preset == "planner"


async def test_a_project_is_shown_with_the_member_last_in_use_and_a_recall_is_a_use(ledger):
    first = await _member(ledger, "Shop/first")
    ledger.clock.now += DAY
    await _member(ledger, "Shop/second")
    ledger.clock.now += 10 * DAY
    assert await _on_board(ledger) == ["Shop/second"]
    await ledger.recall_agent(first.id)
    # Long after either was at anything: the one recalled, which takes work, and not the one that is idle.
    ledger.clock.now += 4 * DAY
    assert await _on_board(ledger) == ["Shop/first"]


async def test_the_library_is_in_the_order_they_were_shelved_in_a_recall_counted(ledger):
    recalled = await _member(ledger, "Shop/recalled")
    await _job(ledger, recalled)
    start = ledger.clock.now
    ledger.clock.now = start + 5 * DAY
    await ledger.dismiss_agent(recalled.id)
    ledger.clock.now = start + 6 * DAY
    await ledger.recall_agent(recalled.id)
    ledger.clock.now = start + 10 * DAY
    dismissed = await _member(ledger, "Shop/dismissed")
    await ledger.dismiss_agent(dismissed.id)
    # Out of use for the lifetime since it was recalled: shelved on the thirteenth day, after the other.
    ledger.clock.now = start + 14 * DAY
    rows, _ = await ledger.library(project="Shop")
    assert [(row.session.name, row.shelved, row.since) for row in rows] == [
        ("Shop/recalled", "idle", start + 6 * DAY + LIFETIME),
        ("Shop/dismissed", "dismissed", start + 10 * DAY),
    ]


async def test_how_a_task_agent_stands_is_read_with_its_record(ledger):
    member = await _member(ledger)
    assert (await ledger.resume(member.id))["shelved"] == ""
    await ledger.dismiss_agent(member.id)
    record = await ledger.resume(member.id)
    assert (record["shelved"], record["agent"].dismissed_at) == ("dismissed", ledger.clock.now)
    await _job(ledger, member, status="working")
    assert (await ledger.resume(member.id))["shelved"] == ""
    leader = await ledger.create_session(name="Shop", lanlan_name="Lan", kind="project", project="Shop")
    ledger.clock.now += LIFETIME * 3
    assert (await ledger.resume(leader.id))["shelved"] == ""


async def test_a_dismissed_task_agent_of_one_commission_that_becomes_a_projects_stays_shelved_there(ledger):
    loose = await ledger.create_session(name="weather", lanlan_name="Lan", kind="single")
    await _job(ledger, loose, "the weather")
    await ledger.dismiss_agent(loose.id)
    (adopted,) = await ledger.adopt([loose.id], "Weather")
    assert (adopted.kind, adopted.project, adopted.agent_id) == ("line", "Weather", loose.id)
    assert not await ledger.session_alive(adopted)
    assert [row.session.id for row in (await ledger.library(project="Weather"))[0]] == [loose.id]
    assert (await ledger.library(loose=True))[1] == 0


async def test_the_record_of_a_leader_says_which_project_it_leads(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]
    record = await host.resume(leader)
    assert (record["agent"]["kind"], record["agent"]["project"], record["agent"]["shelved"]) == ("project", "Shop site", "")
    await host.dismiss(host.member)
    record = await host.resume(host.member)
    assert (record["agent"]["project"], record["agent"]["shelved"]) == ("Shop site", "dismissed")
    assert record["agent"]["dismissed_at"] == host.clock.now


async def test_a_member_left_with_the_leaders_preset_is_not_recalled_into_another_project_as_that(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    await _project(host, tmp_path, "Blog")
    # As a ledger of long ago left the one session its project had.
    await host.ledger.run(lambda conn: conn.execute("UPDATE sessions SET preset = 'boss' WHERE id = ?", (host.member,)))
    await host.dismiss(host.member)
    with pytest.raises(ValueError, match="bad_preset"):
        await host.recall(host.member, "Blog")
    assert (await host.ledger.agent_of(host.member)).session_id == host.member
    assert [member.id for member in await host.ledger.members("Lan", "Blog")] != [host.member]
    # Where it was, it goes on as it did.
    assert (await host.recall(host.member))["changed"]


async def test_members_the_user_dismissed_do_not_count_towards_a_project_getting_a_leader(hosts, tmp_path):
    llm = ScriptedLLM([_report("the cart adds up again")])
    host = await _shop(hosts, tmp_path, llm=llm)
    other = (await host.open_member("Lan", "Shop site", preset="general"))["session_id"]
    await host.dismiss(host.member)
    await host.dismiss(other)

    done = await _done(host, "fix the cart of the Shop site")
    # A member of its own does it: the two that were dismissed are not who a third would be counted from.
    taker = await host.ledger.get_session(done.session_id)
    assert taker.id not in (host.member, other) and (taker.kind, taker.project) == ("line", "Shop site")
    assert await host.ledger.lead_session("Lan", "Shop site") is None


async def test_one_whose_preset_starts_from_nothing_it_noted_before_is_not_told_what_it_did(hosts, tmp_path):
    llm = ScriptedLLM([_report("the cart was looked at"), _report("the footer was looked at")])
    host = await _shop(hosts, tmp_path, preset="inspector", llm=llm)
    first = await _done(host, "look at the cart of the Shop site")
    assert first.session_id == host.member
    await _age(host, host.member, LIFETIME)
    recalled = await host.recall(host.member)
    assert recalled["anew"]
    second = await _done(host, "look at the footer of the Shop site")
    assert second.session_id == recalled["session_id"]
    assert KNOWN not in _said(llm.requests[1])


async def test_where_its_card_is_long_the_commissions_it_finished_are_what_is_kept_whole(ledger, monkeypatch):
    from utils.tokenize import count_tokens, truncate_to_tokens

    monkeypatch.setattr("secrets.token_hex", lambda _bytes=8: "0123456789abcdef")
    long = "word " * 400

    async def told(name: str, jobs: list[tuple[str, str]]) -> list[str]:
        # A card whose every line is as long as the ledger keeps one.
        member = await _member(ledger, name, title="t " * 30, duty=long, summary=long)
        for title, result in jobs:
            ledger.clock.now += 10
            done = await _job(ledger, member, title, status="working")
            await ledger.transition(done.id, "done", result_summary=result)
        now = await _job(ledger, member, "now", status="queued")
        said = await _opens(ledger)._past_said(now, await ledger.get_session(member.id))
        assert count_tokens(said) <= 383, count_tokens(said)
        return [line.strip() for line in said.splitlines()]

    # Three commissions of ordinary length: each of them whole, the latest first; its card is what is cut.
    ordinary = [
        ("fix the cart total", "The cart total now includes shipping; cart.js and its tests changed, all 14 tests pass."),
        ("add coupon codes", "Coupons are applied before tax; coupons.js added, checkout page shows the discount line."),
        ("round tax to cents", "Tax is rounded half up per line; three tests added."),
    ]
    lines = await told("Shop/long card", ordinary)
    assert [line for line in lines if line.startswith("- ")] == [
        f'- "{title}" (done): {result}' for title, result in reversed(ordinary)
    ]
    assert "Addressed as: Shop/long card" in lines and any(line.startswith("Takes: word") for line in lines)
    summary = next(line for line in lines if line.startswith("So far: "))
    assert 5 < len(summary.split()) < 160, summary
    # Every commission as long as one gets as well: the latest is there whole all the same, and something of its card.
    lines = await told("Shop/all long", [(f"{number} {long}", f"{number} {long}") for number in range(3)])
    whole = '- "{}" (done): {}'.format(
        truncate_to_tokens(" ".join(f"2 {long}".split()), settings.AGENT_PAST_TITLE_MAX_TOKENS),
        truncate_to_tokens(" ".join(f"2 {long}".split()), settings.AGENT_PAST_RESULT_MAX_TOKENS),
    )
    assert [line for line in lines if line.startswith("- ")] == [whole]
    assert any(line.startswith("Known as: t t") for line in lines) and any(line.startswith("Takes: word") for line in lines)


async def test_recalled_where_it_was_a_member_does_not_share_the_directory_with_one_added_meanwhile(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    assert (await host.ledger.get_session(host.member)).seat == ""
    await host.dismiss(host.member)
    # Added while it took no work: the project's directory is that one's.
    added = await host.open_member("Lan", "Shop site")
    assert (await host.ledger.get_session(added["session_id"])).seat == ""

    # Going on in the session it has, it has a worktree made for each commission from here on.
    recalled = await host.recall(host.member)
    assert (recalled["changed"], recalled["anew"]) == (True, False)
    assert (await host.ledger.get_session(host.member)).seat == "tree"

    # And so it does in a new session, long out of use.
    await host.ledger.update_session(host.member, seat="")
    await host.dismiss(host.member)
    await _age(host, host.member, LIFETIME)
    recalled = await host.recall(host.member)
    assert recalled["anew"] and (await host.ledger.get_session(recalled["session_id"])).seat == "tree"
    # With nobody else in the directory it works there as before.
    await host.dismiss(added["session_id"])
    await host.dismiss(recalled["session_id"])
    await host.ledger.update_session(recalled["session_id"], seat="")
    again = await host.recall(recalled["session_id"])
    assert (await host.ledger.get_session(again["session_id"])).seat == ""


async def test_a_member_its_leader_made_as_one_that_reads_is_still_that_in_the_session_it_is_recalled_into(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    leader, _ = await host.ledger.project_session("Lan", "Shop site")
    reader = await host.ledger.create_session(
        name="Shop site/reader", lanlan_name="Lan", kind="line", project="Shop site", seat="reads", parent_id=leader.id,
        workdir=str(host.workdir),
    )
    await _age(host, reader.id, LIFETIME)
    recalled = await host.recall(reader.id)
    made = await host.ledger.get_session(recalled["session_id"])
    # (A row of an earlier build: carried over as it is, and seated should it start with tools that change files.)
    assert recalled["anew"] and (made.kind, made.seat, made.parent_id) == ("line", "reads", leader.id)


async def test_one_dismissed_with_something_still_under_way_is_on_the_board_as_dismissed(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    await host.dismiss(host.member)
    commission = await _job(host.ledger, await host.ledger.get_session(host.member), status="working")
    card = (await host.board())["projects"][0]["members"][0]
    assert (card["id"], card["shelved"], card["commission"]["id"]) == (host.member, "dismissed", commission.id)
    # One that was only long out of use is at what it has in hand, and is not shelved.
    await host.ledger.transition(commission.id, "done")
    await host.recall(host.member)
    await host.ledger.run(lambda conn: conn.execute("UPDATE agents SET recalled_at = NULL WHERE id = ?", (host.member,)))
    await _age(host, host.member, 2 * LIFETIME)
    assert (await host.board())["projects"][0]["members"][0]["shelved"] == "idle"
    await _job(host.ledger, await host.ledger.get_session(host.member), status="working")
    assert (await host.board())["projects"][0]["members"][0]["shelved"] == ""


async def test_what_was_over_before_it_was_begun_is_not_what_a_task_agent_is_told_it_did(ledger):
    member = await _member(ledger)
    never = await _job(ledger, member, "never begun", status="queued")
    await ledger.transition(never.id, "cancelled")
    assert await ledger.past_of(member.id, limit=3) == []
    done = await _job(ledger, member)
    assert [item.id for item in await ledger.past_of(member.id, limit=3)] == [done.id]


async def test_it_starts_without_being_told_who_it_is_where_that_cannot_be_put_together(ledger, monkeypatch):
    member = await _member(ledger)
    await _job(ledger, member)
    now = await _job(ledger, member, "now", status="queued")
    assert await _opens(ledger)._past_said(now, await ledger.get_session(member.id))

    def broken(*_given: Any, **_more: Any) -> int:
        raise RuntimeError("no tokenizer")

    monkeypatch.setattr("utils.tokenize.count_tokens", broken)
    assert await _opens(ledger)._past_said(now, await ledger.get_session(member.id)) == ""


async def test_recalled_into_a_new_session_it_works_where_its_files_are_by_now(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    loose = await host.ledger.create_session(name="weather", lanlan_name="Lan", kind="single")
    here = host.task_agents._paths.session_dir(loose.id, None)
    (here / "work").mkdir(parents=True)
    (here / "work" / "notes.txt").write_text("kept", encoding="utf-8")
    # On record where the data folder was before the user moved it by hand: nothing is there any more.
    was = tmp_path / "data as it was" / "sessions" / loose.id
    await host.ledger.update_session(loose.id, session_dir=str(was), workdir=str(was / "work"))
    await _age(host, loose.id, LIFETIME)
    recalled = await host.recall(loose.id)
    made = await host.ledger.get_session(recalled["session_id"])
    assert recalled["anew"] and Path(made.workdir) == here / "work" and (Path(made.workdir) / "notes.txt").exists()
    # A project's directory is the user's, and is written as it was.
    before = (await host.ledger.get_session(host.member)).workdir
    await _age(host, host.member, LIFETIME)
    recalled = await host.recall(host.member)
    assert recalled["anew"] and (await host.ledger.get_session(recalled["session_id"])).workdir == before


async def test_what_was_worked_on_in_a_session_is_not_gone_on_with_once_its_task_agent_was_dismissed_or_left(ledger):
    member = await _member(ledger)
    done = await _job(ledger, member)
    # A copy the host made to carry a commission on in, and one made by other means.
    carried = await ledger.create_session(name="carried", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    beside = await _job(ledger, carried, "what does the cart cost")
    await ledger.append_event(beside.id, "carried_on_in_copy", {"session_id": carried.id})
    other = await ledger.create_session(name="other copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=member.id)
    assert await ledger.carried_on_in(carried.id) and not await ledger.carried_on_in(other.id)
    for session in (member, carried, other):
        assert await ledger.goes_on_in(session.id)
    assert not await ledger.goes_on_in(None) and not await ledger.goes_on_in("nobody")

    await ledger.dismiss_agent(member.id)
    # The copy is alive as ever; what follows the commission carried on in it would be the member's.
    assert await ledger.session_alive(await ledger.get_session(carried.id))
    assert not await ledger.goes_on_in(member.id) and not await ledger.goes_on_in(carried.id)
    # (Not one that is not moved out of the copy, nor what was worked on in a copy made by other means.)
    assert await ledger.goes_on_in(carried.id, out_of_copy=False) and await ledger.goes_on_in(other.id)
    # Nor while a commission filed in it a moment before is seen through there.
    seen = await _job(ledger, member, "one more", status="working")
    assert await ledger.session_alive(await ledger.get_session(member.id))
    assert not await ledger.goes_on_in(member.id) and not await ledger.goes_on_in(carried.id)
    await ledger.transition(seen.id, "done")

    await ledger.recall_agent(member.id)
    assert await ledger.goes_on_in(member.id) and await ledger.goes_on_in(carried.id)
    # Recalled into another session, the one it left is gone on with in nothing.
    await ledger.dismiss_agent(member.id)
    into = {"kind": "line", "project": "Blog", "workdir": None, "seat": ""}
    with pytest.raises(ValueError, match="seat"):
        await ledger.recall_agent(member.id, into=into, seat="tree")
    made, _, _ = await ledger.recall_agent(member.id, into=into)
    assert await ledger.goes_on_in(made.id)
    assert not await ledger.goes_on_in(member.id) and not await ledger.goes_on_in(carried.id)
    assert done.session_id == member.id


async def test_it_is_recalled_where_the_record_has_it_working_when_where_that_is_by_now_cannot_be_looked_up(hosts, tmp_path):
    host = await _shop(hosts, tmp_path)
    before = (await host.ledger.get_session(host.member)).workdir
    await _age(host, host.member, LIFETIME)

    def unreadable(_session: Any) -> Any:
        raise PermissionError("the data folder cannot be read")

    host.task_agents._session_dir_of = unreadable
    recalled = await host.recall(host.member)
    assert recalled["anew"] and (await host.ledger.get_session(recalled["session_id"])).workdir == before
