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

"""Who works on a project, changed by the user and by its task agents.

The user dismisses and recalls a project's leader like any task agent
that lasts, and sets which model one task agent is sent to
(``NekoPowerHost.dismiss``, ``recall``, ``set_model``).
"""

from __future__ import annotations

import asyncio
import sqlite3
import types
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings as settings
from nekopower.host.ledger import Ledger
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from config.prompts import prompts_nekopower_sessions as words
from tests.unit.nekopower.host_fakes import let_go, scripts_by_commission, wait_status, wait_until
from tests.unit.nekopower.test_host_role_models import (
    AGENT_SLOT,
    OWN_SLOT,
    PLAIN_SLOT,
    SMALL_SLOT,
    _default_slots,
    _host,
    _manager,
    _own,
    _write_slots,
)

pytestmark = pytest.mark.unit

DAY = 86400.0
LIFETIME = settings.SESSION_SINGLE_LIFETIME_DAYS * DAY
TOKEN = "console-token"
HEADERS = {TOKEN_HEADER: TOKEN}
SMALL_TIER = {
    "model": "small-model", "base_url": "http://small.test/v1", "api_key": "sk-small-0003",
    "provider_type": "openai_compatible",
}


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


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


async def _leader(ledger: Ledger, project: str = "Shop", **values: Any) -> Any:
    return (await ledger.project_session("Lan", project, **values))[0]


async def _member(ledger: Ledger, name: str = "Shop/worker", project: str = "Shop", **values: Any) -> Any:
    return await ledger.create_session(name=name, lanlan_name="Lan", kind="line", project=project, **values)


async def _job(ledger: Ledger, session: Any, title: str = "fix the cart", status: str = "done") -> Any:
    commission, _ = await ledger.create(
        lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent",
        project=session.project, session_id=session.id, status="queued",
    )
    if status != "queued":
        await ledger.transition(commission.id, "working")
    if status not in ("queued", "working"):
        await ledger.transition(commission.id, status, result_summary=f"{title}: {status}")
    return await ledger.get(commission.id)


async def _on_board(ledger: Ledger, **more: Any) -> list[str]:
    now = ledger.clock.now  # type: ignore[attr-defined]
    rows = await ledger.board_rows(
        recent_since=now - 3 * DAY, child_since=now - DAY, day_start=now - DAY, loose_max=20, children_max=5,
        events_each=5, **more,
    )
    return [session.id for session in rows.sessions]


def _report(summary: str = "done") -> list[Any]:
    return [call("report", {"status": "ready", "summary": summary}), finish("tool_calls")]


# -- a project's leader, dismissed and recalled ------------------------------


async def test_a_dismissed_leader_leads_nothing_and_its_project_is_one_without_a_leader(ledger):
    leader = await _leader(ledger)
    member = await _member(ledger)
    assert (await ledger.lead_session("Lan", "Shop")).id == leader.id
    assert await ledger.leaders("Lan") == {"Shop": leader.id}

    session, agent, changed = await ledger.dismiss_agent(leader.id, by="user")
    assert (session.id, changed) == (leader.id, True) and agent.dismissed_at == ledger.clock.now
    assert await ledger.lead_session("Lan", "Shop") is None
    assert await ledger.leaders("Lan") == {}
    assert not await ledger.session_alive(leader) and not await ledger.goes_on_in(leader.id)
    assert await ledger.shelved(leader) == "dismissed"
    # Off the board, and in the library of its project (not among those of no project).
    assert await _on_board(ledger) == [member.id]
    rows, total = await ledger.library(lanlan_name="Lan", project="Shop")
    assert total == 1 and [(row.session.id, row.shelved) for row in rows] == [(leader.id, "dismissed")]
    assert (await ledger.library(lanlan_name="Lan", loose=True))[1] == 0
    # Its members are as they were.
    assert await ledger.session_alive(member)
    # Dismissed twice, it stands as it does.
    assert (await ledger.dismiss_agent(leader.id))[2] is False


async def test_a_leader_long_out_of_use_is_in_no_library_and_leads_all_the_same(ledger):
    leader = await _leader(ledger)
    ledger.clock.now += LIFETIME * 3
    assert (await ledger.library(lanlan_name="Lan", project="Shop"))[1] == 0
    assert (await ledger.library(lanlan_name="Lan"))[1] == 0
    assert (await ledger.lead_session("Lan", "Shop")).id == leader.id
    assert await _on_board(ledger) == [leader.id]


@pytest.mark.parametrize("status", ["queued", "working", "waiting_user"])
async def test_a_leader_with_a_commission_under_way_is_not_dismissed(ledger, status):
    leader = await _leader(ledger)
    commission = await _job(ledger, leader, status="working" if status == "waiting_user" else status)
    if status == "waiting_user":
        await ledger.transition(commission.id, "waiting_user")
    with pytest.raises(ValueError, match="at_work"):
        await ledger.dismiss_agent(leader.id)
    assert (await ledger.lead_session("Lan", "Shop")).id == leader.id


async def test_a_recalled_leader_leads_its_project_again(ledger):
    leader = await _leader(ledger)
    await ledger.dismiss_agent(leader.id)
    session, agent, changed = await ledger.recall_agent(leader.id)
    assert (session.id, changed, agent.dismissed_at) == (leader.id, True, None)
    assert (await ledger.lead_session("Lan", "Shop")).id == leader.id
    assert await ledger.session_alive(leader) and await _on_board(ledger) == [leader.id]


async def test_a_leader_is_not_recalled_beside_the_one_its_project_has_by_now(ledger):
    first = await _leader(ledger)
    await ledger.dismiss_agent(first.id)
    # The project gets another: the dismissed one is none (``project_session``).
    second, made = await ledger.project_session("Lan", "Shop")
    assert made and second.id != first.id and second.kind == "project" and second.name != first.name
    assert (await ledger.lead_session("Lan", "Shop")).id == second.id
    assert await ledger.leaders("Lan") == {"Shop": second.id}
    with pytest.raises(ValueError, match="leader_there"):
        await ledger.recall_agent(first.id)
    with pytest.raises(ValueError, match="leader_there"):
        await ledger.recall_agent(first.id, into={"kind": "project", "project": "Shop"})
    # Once that one is dismissed in its turn, the first leads again.
    await ledger.dismiss_agent(second.id)
    assert (await ledger.recall_agent(first.id))[2] is True
    assert (await ledger.lead_session("Lan", "Shop")).id == first.id
    with pytest.raises(ValueError, match="leader_there"):
        await ledger.recall_agent(second.id)


async def test_a_leader_is_recalled_to_lead_its_own_project_and_no_member_is_recalled_as_a_leader(ledger):
    leader = await _leader(ledger)
    member = await _member(ledger)
    for session in (leader, member):
        await ledger.dismiss_agent(session.id)
    for into in ({"kind": "line", "project": "Shop"}, {"kind": "project", "project": "Blog"}, {"kind": "single"}):
        with pytest.raises(ValueError, match="not_recallable"):
            await ledger.recall_agent(leader.id, into=into)
    with pytest.raises(ValueError, match="not_recallable"):
        await ledger.recall_agent(member.id, into={"kind": "project", "project": "Shop"})
    # Into a new session of its own project: that one leads, and the one it had is its past.
    made, agent, changed = await ledger.recall_agent(leader.id, into={"kind": "project", "project": "Shop"})
    assert changed and made.id != leader.id and (made.kind, made.project, made.name) == ("project", "Shop", leader.name)
    assert agent.session_id == made.id
    assert (await ledger.lead_session("Lan", "Shop")).id == made.id
    assert not await ledger.session_alive(await ledger.get_session(leader.id))
    assert (await ledger.get_session(leader.id)).name == f"{leader.name} (past)"


async def test_a_commission_given_to_the_leader_of_a_project_whose_leader_was_dismissed_gets_another(ledger):
    # (Whoever gives a commission to a leader has looked for one first: ``Families``. This is what
    # the ledger does with it all the same: the dismissed one is given nothing.)
    first = await _leader(ledger)
    await ledger.dismiss_agent(first.id)
    commission, _ = await ledger.create(
        lanlan_name="Lan", title="next", dispatch_text="next", source="dispatch", route="task_agent", project="Shop",
        status="queued",
    )
    _, session = await ledger.give_session(commission.id, kind="project", name="Shop")
    assert session.id != first.id and session.kind == "project"


async def test_the_user_dismisses_and_recalls_a_leader_and_its_members_take_the_work_meanwhile(hosts, tmp_path):
    llm = ScriptedLLM([_report("the cart adds up")])
    host = _host(hosts, tmp_path, lambda spec: llm, None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    opened = await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir))
    member = opened["session_id"]
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]

    dismissed = await host.dismiss(leader)
    assert dismissed["changed"] and dismissed["session_id"] == leader
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    listed = await host.library(project="Shop site")
    assert [item["session_id"] for item in listed["familiars"]] == [leader]
    board = await host.board(project="Shop site")
    assert [card["id"] for card in board["projects"][0]["members"]] == [member]

    # What comes for the project goes to its member, and no leader is made for it.
    receipt = await host.dispatch("Fix the cart of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert done.session_id == member
    assert await host.ledger.lead_session("Lan", "Shop site") is None

    recalled = await host.recall(leader)
    assert (recalled["changed"], recalled["anew"], recalled["session_id"]) == (True, False, leader)
    assert (await host.ledger.lead_session("Lan", "Shop site")).id == leader
    # Not into another project, shelved or not.
    await host.dismiss(leader)
    with pytest.raises(ValueError, match="not_recallable"):
        await host.recall(leader, "Blog")


async def test_a_leader_recalled_long_after_it_was_last_in_use_leads_in_a_new_session(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([]), None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir))
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]
    await host.dismiss(leader)
    await host.ledger.run(
        lambda conn: conn.execute("UPDATE sessions SET last_active_at = last_active_at - ? WHERE id = ?", (LIFETIME, leader))
    )
    recalled = await host.recall(leader)
    assert recalled["changed"] and recalled["anew"] and recalled["session_id"] != leader
    now = await host.ledger.get_session(recalled["session_id"])
    assert (now.kind, now.project, now.preset) == ("project", "Shop site", "boss")
    assert (await host.ledger.lead_session("Lan", "Shop site")).id == now.id
    # A project that got another leader meanwhile keeps that one.
    await host.dismiss(now.id)
    other = (await host.derive_leader("Shop site", "Lan"))["session_id"]
    assert other not in (leader, now.id)
    with pytest.raises(ValueError, match="leader_there"):
        await host.recall(now.id)


async def test_the_routes_dismiss_and_recall_a_leader_and_say_why_not(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([]), None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir))
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:

        async def post(path: str, payload: Any = None) -> tuple[int, Any]:
            answer = await client.post(f"/console/familiars/{path}", headers=HEADERS, json=payload)
            body = answer.json()
            return answer.status_code, body.get("detail", {}).get("code") if answer.status_code != 200 else body

        at_work = await _job(host.ledger, await host.ledger.get_session(leader), status="working")
        assert await post(f"{leader}/dismiss") == (409, "at_work")
        await host.ledger.transition(at_work.id, "done")
        status, body = await post(f"{leader}/dismiss")
        assert status == 200 and body["changed"] is True
        listed = (await client.get("/console/library", headers=HEADERS, params={"project": "Shop site"})).json()
        assert [item["session_id"] for item in listed["familiars"]] == [leader]
        assert listed["familiars"][0]["kind"] == "project"
        other = (await host.derive_leader("Shop site", "Lan"))["session_id"]
        assert await post(f"{leader}/recall", {}) == (409, "leader_there")
        assert (await post(f"{other}/dismiss"))[0] == 200
        status, body = await post(f"{leader}/recall", {})
        assert status == 200 and (body["changed"], body["session_id"]) == (True, leader)


# -- which model one task agent is sent to -----------------------------------


async def test_a_ledger_of_the_build_before_is_given_the_column_for_the_model_the_user_sets(tmp_path):
    path = tmp_path / "ledger.db"
    before = Ledger(path)
    member = await before.create_session(name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop")
    await before.close()
    # As the build before this one left it: without the column, and with the version it wrote.
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE sessions DROP COLUMN model_set")
    conn.execute("PRAGMA user_version=12")
    conn.commit()
    conn.close()
    for _ in range(2):  # opened again, nothing is left to do
        after = Ledger(path)
        kept = await after.get_session(member.id)
        assert kept.model_set == "" and kept.agent_id == member.id
        assert await after.run(lambda conn: conn.execute("PRAGMA user_version").fetchone()[0]) == 25
        await after.close()
    again = Ledger(path)
    assert (await again.set_model(member.id, "slot_x"))[0].model_set == "slot_x"
    await again.close()


async def test_no_member_of_a_ledger_of_the_build_before_is_left_on_record_as_one_that_only_reads(tmp_path):
    path = tmp_path / "ledger.db"
    before = Ledger(path)
    reader = await before.create_session(name="Shop/scout", lanlan_name="Lan", kind="line", project="Shop", seat="reads")
    tree = await before.create_session(name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop", seat="tree")
    await before.close()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version=12")
    conn.commit()
    conn.close()
    after = Ledger(path)
    try:
        # It works in its project's directory like any member there, and takes its turn by the
        # tools it starts with: nothing is left to be seen to once it starts with ones that change files.
        assert (await after.get_session(reader.id)).seat == "" and (await after.get_session(tree.id)).seat == "tree"
    finally:
        await after.close()


async def test_the_model_set_for_one_task_agent_is_on_its_row_and_on_record_with_it(ledger):
    member = await _member(ledger)
    columns = {"model_slot": "slot_x", "model_name": "own-model", "model_ident": "ident-own", "model_free": 0,
               "model_fallback": "", "model_tier": ""}
    kept, was = await ledger.set_model(member.id, "slot_x", was="", **columns)
    assert was == "" and (kept.model_set, kept.model_slot, kept.model_name) == ("slot_x", "slot_x", "own-model")
    # Set to the same again, nothing is written; read a while before, it is said so.
    assert (await ledger.set_model(member.id, "slot_x"))[0].model_set == "slot_x"
    with pytest.raises(ValueError, match="changed_meanwhile"):
        await ledger.set_model(member.id, "slot_y", was="")
    # A model chosen before the user set this one is not written over it.
    assert not await ledger.keep_model(member.id, member.preset, model_name="agent-model", model_ident="ident-agent")
    assert (await ledger.get_session(member.id)).model_name == "own-model"
    assert await ledger.keep_model(member.id, member.preset, model_set="slot_x", model_fallback="slot_changed")
    # Set to the same slot again, on record as fallen back to another slot of the same model:
    # all of what the slot resolves to is written, and nothing new is on record of a setting.
    assert await ledger.keep_model(
        member.id, member.preset, model_set="slot_x", model_slot="slot_y", model_fallback="slot_changed", model_free=1,
    )
    kept, was = await ledger.set_model(member.id, "slot_x", was="slot_x", **columns)
    assert was == "slot_x" and (kept.model_slot, kept.model_fallback, kept.model_free, kept.model_was) == ("slot_x", "", 0, "")
    assert len((await ledger.resume(member.id))["events"]) == 1
    # Taken away again.
    kept, was = await ledger.set_model(member.id, "", was="slot_x", model_slot="", model_name="agent-model", model_ident="ident-agent")
    assert was == "slot_x" and (kept.model_set, kept.model_name) == ("", "agent-model")
    record = await ledger.resume(member.id)
    assert [(event["kind"], event["detail"]["to"]) for event in record["events"]] == [("model_set", ""), ("model_set", "slot_x")]
    assert await ledger.set_model("nobody", "slot_x") == (None, "")


async def test_a_model_set_and_a_preset_changed_at_once_leave_nobody_with_the_model_of_the_other(ledger):
    member = await _member(ledger, preset="general")
    own = {"model_slot": "slot_x", "model_name": "own-model", "model_ident": "ident-own"}
    # The setting is taken away with the model of the preset it was read with, and the preset is another by now.
    await ledger.set_model(member.id, "slot_x", was="", preset="general", **own)
    await ledger.change_preset(member.id, "scout", by="user", was="general", model={}, model_set="slot_x")
    with pytest.raises(ValueError, match="changed_meanwhile"):
        await ledger.set_model(member.id, "", was="slot_x", preset="general", model_name="general-model", model_ident="ident-general")
    kept = await ledger.get_session(member.id)
    assert (kept.preset, kept.model_set, kept.model_name) == ("scout", "slot_x", "own-model")
    # Its preset is changed with the model of one that has none of its own, and the user set one since.
    with pytest.raises(ValueError, match="changed_meanwhile"):
        await ledger.change_preset(
            member.id, "planner", by="user", was="scout", model={"model_name": "planner-model", "model_ident": "ident-planner"},
            model_set="",
        )
    kept = await ledger.get_session(member.id)
    assert (kept.preset, kept.model_set, kept.model_name) == ("scout", "slot_x", "own-model")
    # Read as they stand, both are written.
    await ledger.change_preset(member.id, "planner", by="user", was="scout", model={}, model_set="slot_x")
    kept, _was = await ledger.set_model(member.id, "", was="slot_x", preset="planner", model_name="planner-model", model_ident="ident-planner")
    assert (kept.preset, kept.model_set, kept.model_name) == ("planner", "", "planner-model")


async def test_where_a_started_task_agent_last_ran_is_kept_when_the_user_sets_it_another_model(ledger):
    member = await _member(ledger, session_dir="somewhere")
    await ledger.keep_model(member.id, member.preset, model_name="agent-model", model_ident="ident-agent")
    kept, _ = await ledger.set_model(member.id, "slot_x", model_slot="slot_x", model_name="own", model_ident="ident-own")
    assert kept.model_was == "ident-agent"
    # Until a start sends it there.
    await ledger.model_ran(member.id, "ident-own")
    assert (await ledger.get_session(member.id)).model_was == ""


async def test_which_task_agents_a_model_is_set_for(ledger):
    leader = await _leader(ledger)
    member = await _member(ledger)
    loose = await ledger.create_session(name="loose", lanlan_name="Lan", kind="single")
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    copy = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", forked_from=member.id)
    for session in (leader, member, loose):
        assert (await ledger.set_model(session.id, "slot_x"))[0].model_set == "slot_x"
    for session in (child, copy):
        with pytest.raises(ValueError, match="not_settable"):
            await ledger.set_model(session.id, "slot_x")
    # Not for one that takes no work any more, nor for a session its task agent left.
    await ledger.dismiss_agent(member.id)
    with pytest.raises(ValueError, match="ended"):
        await ledger.set_model(member.id, "slot_y")
    made, _, _ = await ledger.recall_agent(member.id, into={"kind": "line", "project": "Blog"})
    with pytest.raises(ValueError, match="ended"):
        await ledger.set_model(member.id, "slot_y")
    # What the user set goes with it into the session it is recalled into.
    assert made.model_set == "slot_x"
    # Nobody who makes a session says what the user set for it.
    with pytest.raises(ValueError, match="unknown session fields"):
        await ledger.create_session(name="another", lanlan_name="Lan", kind="line", project="Shop", model_set="slot_x")


async def _shop(hosts: list[Any], tmp_path: Path, llm: Any = None, **tiers: Any) -> tuple[Any, Any, str]:
    manager = _manager(tmp_path, _default_slots(), **tiers)
    talks_to = llm if llm is not None else ScriptedLLM([])
    host = _host(hosts, tmp_path, lambda spec: talks_to, manager)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    opened = await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir))
    return host, manager, opened["session_id"]


async def test_one_task_agent_set_to_a_model_is_sent_there_whatever_its_preset_and_back_when_that_is_taken_away(
    hosts, tmp_path
):
    host, _manager_, member = await _shop(hosts, tmp_path, agent_small=SMALL_TIER)
    before = await host.ledger.get_session(member)
    assert (before.model_slot, before.model_name, before.model_set) == (AGENT_SLOT, "agent-model", "")

    answer = await host.set_model(member, OWN_SLOT)
    assert answer == {
        "session_id": member, "model_set": OWN_SLOT, "was": None, "model": "own-model", "changed": True, "at_work": False,
    }
    now = await host.ledger.get_session(member)
    assert (now.model_slot, now.model_name, now.model_set) == (OWN_SLOT, "own-model", OWN_SLOT)
    assert (await host.task_agents.session_model(now)).config["model"] == "own-model"
    card = (await host.board(project="Shop site"))["projects"][0]["members"][0]
    assert (card["model"], card["model_set"]) == ("own-model", OWN_SLOT)

    # Its preset is changed: the model it is sent to is not.
    await host.set_role_model("planner", SMALL_SLOT)
    changed = await host.change_duty(member, "planner")
    assert changed["changed"]
    now = await host.ledger.get_session(member)
    assert (now.preset, now.model_slot, now.model_name, now.model_set) == ("planner", OWN_SLOT, "own-model", OWN_SLOT)

    # Taken away, it goes by the preset it has now.
    answer = await host.set_model(member, None)
    assert (answer["model_set"], answer["was"], answer["changed"]) == (None, OWN_SLOT, True)
    now = await host.ledger.get_session(member)
    assert (now.model_slot, now.model_set) == (SMALL_SLOT, "")
    # And from here on a change of its preset takes the model along again.
    await host.change_duty(member, "general")
    assert (await host.ledger.get_session(member)).model_slot == AGENT_SLOT


async def test_a_slot_that_will_not_do_is_not_set_and_nothing_is_written(hosts, tmp_path):
    host, _manager_, member = await _shop(hosts, tmp_path)
    for value, code in ((PLAIN_SLOT, "capability_missing"), ("slot_" + "9" * 32, "slot_not_found"), ("  ", "bad_value")):
        with pytest.raises(ValueError, match=code):
            await host.set_model(member, value)
    with pytest.raises(LookupError):
        await host.set_model("nobody", OWN_SLOT)
    assert (await host.ledger.get_session(member)).model_set == ""
    # Without slots there is none to set it to.
    bare = _host(hosts, tmp_path / "bare", lambda spec: ScriptedLLM([]), None)
    (tmp_path / "bare-files").mkdir()
    opened = await bare.open_session("Lan", "Blog", preset="general", workdir=str(tmp_path / "bare-files"))
    with pytest.raises(ValueError, match="no_slots"):
        await bare.set_model(opened["session_id"], OWN_SLOT)


async def test_a_task_agent_set_to_a_slot_that_breaks_goes_on_with_its_presets_default_and_keeps_what_was_set(
    hosts, tmp_path
):
    llm = ScriptedLLM([_report("first"), _report("second")])
    host, manager, member = await _shop(hosts, tmp_path, llm)
    await host.set_model(member, OWN_SLOT)
    # The slot is removed from the panel.
    slots = _default_slots()
    del slots[OWN_SLOT]
    _write_slots(manager, slots)
    receipt = await host.dispatch("Fix the cart of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    now = await host.ledger.get_session(member)
    assert (now.model_slot, now.model_name, now.model_fallback, now.model_set) == (
        AGENT_SLOT, "agent-model", "slot_not_found", OWN_SLOT,
    )
    card = (await host.board(project="Shop site"))["projects"][0]["members"][0]
    assert (card["model_fallback"], card["model_set"]) == ("slot_not_found", OWN_SLOT)
    # The slot is in the panel again, and the user sets it to the same once more: sent there
    # from its next start, with nothing new on record of what they set.
    _write_slots(manager, _default_slots())
    events = len((await host.resume(member))["events"])
    again = await host.set_model(member, OWN_SLOT)
    now = await host.ledger.get_session(member)
    assert (again["model_set"], again["changed"]) == (OWN_SLOT, False)
    assert (now.model_slot, now.model_name, now.model_fallback, now.model_set) == (OWN_SLOT, "own-model", "", OWN_SLOT)
    assert len((await host.resume(member))["events"]) == events
    receipt = await host.dispatch("Fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert (await host.ledger.get_session(member)).model_name == "own-model"


async def test_a_setting_taken_away_while_the_presets_model_cannot_be_chosen_leaves_none_on_record(
    hosts, tmp_path, monkeypatch
):
    host, _manager_, member = await _shop(hosts, tmp_path, ScriptedLLM([_report("first")]))
    await host.set_model(member, OWN_SLOT)
    assert (await host.ledger.get_session(member)).model_name == "own-model"

    async def fails(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the settings cannot be read")

    monkeypatch.setattr(host.task_agents, "_choose_model", fails)
    changed = await host.set_model(member, None)
    now = await host.ledger.get_session(member)
    # Nothing of the model the user had set is kept: a start would go on with it otherwise.
    assert (changed["model_set"], now.model_set, now.model_slot, now.model_name, now.model_ident) == (None, "", "", "", "")
    monkeypatch.undo()
    receipt = await host.dispatch("Fix the cart of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert (await host.ledger.get_session(member)).model_name == "agent-model"


async def test_a_model_set_that_cannot_be_used_for_now_is_tried_again_by_one_that_was_never_settled(
    hosts, tmp_path, monkeypatch
):
    from nekopower.host.role_models import SlotUnavailable

    opened_with: list[str] = []
    llm = ScriptedLLM([_report("first"), _report("second")])
    manager = _manager(tmp_path, _default_slots())

    def pick(spec: Any) -> Any:
        opened_with.append(spec.model.model)
        return llm

    host = _host(hosts, tmp_path, pick, manager)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    member = (await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir)))["session_id"]
    await host.set_model(member, OWN_SLOT)
    # As one recalled into a new session: what was set goes along, and nothing is on record of a model yet.
    await host.ledger.update_session(member, model_slot="", model_name="", model_ident="")
    roles = host.task_agents.role_models
    slot = roles.slot

    async def unreadable(slot_id: str) -> Any:
        if slot_id == OWN_SLOT:
            raise SlotUnavailable("model_config_unreadable")
        return await slot(slot_id)

    monkeypatch.setattr(roles, "slot", unreadable)
    receipt = await host.dispatch("Fix the cart of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    # Sent to its preset's default this once, and not settled there: what was set is tried again.
    now = await host.ledger.get_session(member)
    assert opened_with == ["agent-model"] and (now.model_set, now.model_ident) == (OWN_SLOT, "")
    monkeypatch.undo()
    receipt = await host.dispatch("Fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert opened_with == ["agent-model", "own-model"]
    assert (await host.ledger.get_session(member)).model_name == "own-model"


async def test_what_the_user_set_goes_with_a_task_agent_into_the_project_it_is_recalled_into(hosts, tmp_path):
    host, _manager_, member = await _shop(hosts, tmp_path)
    (tmp_path / "blog").mkdir()
    await host.open_session("Lan", "Blog", preset="scout", workdir=str(tmp_path / "blog"))
    await host.set_model(member, OWN_SLOT)
    await host.dismiss(member)
    recalled = await host.recall(member, "Blog")
    now = await host.ledger.get_session(recalled["session_id"])
    assert recalled["anew"] and (now.project, now.model_set, now.model_slot, now.model_name) == (
        "Blog", OWN_SLOT, OWN_SLOT, "own-model",
    )


async def test_a_run_under_way_goes_on_with_the_model_it_was_opened_with_and_the_next_is_sent_to_the_one_set(
    hosts, tmp_path
):
    opened_with: list[str] = []

    class Talks(ScriptedLLM):
        pass

    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    llm = Talks([[wait, *_report("first")], _report("second")])
    manager = _manager(tmp_path, _default_slots())

    def pick(spec: Any) -> Any:
        opened_with.append(spec.model.model)
        return llm

    host = _host(hosts, tmp_path, pick, manager)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    member = (await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir)))["session_id"]
    first = await host.dispatch("Fix the cart of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, first.commission_id, "working")
    await wait_until(lambda: len(llm.requests) == 1, what="the first request")
    # Set while its run is under way: said so, and the run is neither stopped nor opened anew.
    changed = await host.set_model(member, OWN_SLOT)
    assert (changed["at_work"], changed["model_set"]) == (True, OWN_SLOT)
    assert (await host.ledger.get(first.commission_id)).status == "working" and opened_with == ["agent-model"]
    release.set()
    done = await wait_status(host, first.commission_id, "done")
    await let_go(host)
    assert done.result_summary == "first" and opened_with == ["agent-model"]
    second = await host.dispatch("Fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, second.commission_id, "done")
    await let_go(host)
    assert opened_with == ["agent-model", "own-model"]
    assert (await host.ledger.get_session(member)).model_was == ""


async def test_the_route_sets_a_model_for_one_task_agent_and_says_why_not(hosts, tmp_path):
    host, _manager_, member = await _shop(hosts, tmp_path)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:

        async def post(path: str, payload: Any = None) -> tuple[int, Any]:
            answer = await client.post(f"/console/familiars/{path}", headers=HEADERS, json=payload)
            body = answer.json()
            return answer.status_code, body.get("detail", {}).get("code") if answer.status_code != 200 else body

        assert await post("nobody/model", {"slot": OWN_SLOT}) == (404, "no_familiar")
        assert await post(f"{member}/model", {"slot": 3}) == (400, "bad_value")
        assert await post(f"{member}/model", {"slot": PLAIN_SLOT}) == (400, "capability_missing")
        status, body = await post(f"{member}/model", {"slot": OWN_SLOT})
        assert status == 200 and (body["model_set"], body["model"], body["changed"]) == (OWN_SLOT, "own-model", True)
        status, body = await post(f"{member}/model", {"slot": None})
        assert status == 200 and (body["model_set"], body["was"]) == (None, OWN_SLOT)
        await host.dismiss(member)
        assert await post(f"{member}/model", {"slot": OWN_SLOT}) == (409, "ended")
    # (Kept for the linter: slots a test above writes anew.)
    assert _own().model == "own-model"


# -- a rule of the host would give a project a leader: the user is asked first ---


async def _in_a_repository(hosts: list[Any], tmp_path: Path, monkeypatch: Any, llm: Any = None) -> tuple[Any, Clock]:
    """A host with the project "Shop site" in a git repository, where the settings say such a one is to have a leader."""
    monkeypatch.setattr(settings, "LEADER_IN_GIT_REPOSITORIES", True)
    host = _host(hosts, tmp_path, lambda spec: llm if llm is not None else ScriptedLLM([_report()]), None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    await host.space.touch_project("Shop site", workdir=str(workdir))

    async def probe(directory: str) -> bool:
        return directory == str(workdir)

    host.task_agents.families._probe = probe
    clock = Clock(host.ledger._clock())
    host.ledger._clock = clock
    host.task_agents.families._clock = clock
    return host, clock


async def _asked(host: Any, text: str) -> tuple[Any, dict[str, Any]]:
    receipt = await host.dispatch(text, lanlan_name="Lan", lang="en")
    await host.brain.settle()
    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    return receipt, waiting.question()


async def _settled(host: Any, commission_id: str) -> Any:
    """Wait until a commission that was asked about is given its session, or is over."""
    for _ in range(500):
        commission = await host.ledger.get(commission_id)
        if commission_id not in host.task_agents._asking_beside and (
            commission.session_id or commission.status not in ("queued", "waiting_user")
        ):
            return commission
        await asyncio.sleep(0.02)
    raise AssertionError(f"commission {commission_id} was not settled")


async def _staffing(host: Any, commission_id: str) -> list[dict[str, Any]]:
    return [event.payload for event in await host.ledger.events(commission_id) if event.type == "staffing"]


async def test_no_rule_gives_a_project_a_leader_before_the_user_said_so(hosts, tmp_path, monkeypatch):
    from nekopower.host.reports import describe_permission

    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    receipt, question = await _asked(host, "fix the header of the Shop site")

    # Asked before it starts anywhere, with nothing to allow it for good.
    assert (question["kind"], question["category"], question["options"]) == ("permission", "staffing", ["once", "deny"])
    assert question["detail"] == {
        "tool": "staff", "action": "leader", "title": "Shop site", "project": "Shop site", "reason": "git", "by": "host",
    }
    assert describe_permission(question, "en").startswith("give the project Shop site a boss cat")
    assert "猫老大" in describe_permission(question, "zh") and "Shop site" in describe_permission(question, "zh")
    waiting = await host.ledger.get(receipt.commission_id)
    assert waiting.session_id is None and waiting.started_at is None
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert await host.ledger.members("Lan", "Shop site") == []

    assert await host.answer(receipt.commission_id, "yes", choice="once")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    leader = await host.ledger.lead_session("Lan", "Shop site")
    assert leader is not None and done.session_id == leader.id
    assert await _staffing(host, receipt.commission_id) == [
        {"action": "leader", "project": "Shop site", "reason": "git", "by": "host", "outcome": "allowed"}
    ]
    derived = [e.payload for e in await host.ledger.events(receipt.commission_id) if e.type == "leader_derived"]
    assert derived == [{"project": "Shop site", "reason": "git", "session_id": leader.id, "asked": True}]
    (entry,) = [item for item in (await host.timeline(project="Shop site"))["entries"] if item["kind"] == "staffing"]
    assert (entry["commission_id"], entry["text"], entry["peer"]["type"]) == (receipt.commission_id, "", "user")
    assert entry["detail"] == {
        "action": "leader", "project": "Shop site", "allowed": True, "by": "host", "reason": "git",
        "member_session_id": None, "into": "",
    }
    # With a leader there, nothing is asked: what comes is the leader's.
    again = await host.dispatch("fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    assert (await wait_status(host, again.commission_id, "done")).session_id == leader.id


async def test_declined_the_commission_goes_to_a_member_and_nobody_is_asked_again_for_a_while(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([_report("header fixed"), _report("footer fixed"), _report("menu fixed")])
    host, clock = await _in_a_repository(hosts, tmp_path, monkeypatch, llm)
    receipt, _question = await _asked(host, "fix the header of the Shop site")

    assert await host.answer(receipt.commission_id, "no", choice="deny")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    (member,) = await host.ledger.members("Lan", "Shop site")
    assert done.session_id == member.id and done.result_summary == "header fixed"
    assert [item["outcome"] for item in await _staffing(host, receipt.commission_id)] == ["declined"]
    assert not await host.task_agents.families.may_ask_for_leader("Lan", "Shop site")

    # The same rule is met by the next one: placed as in a project that is to have no leader, with nobody asked.
    second = await host.dispatch("fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    assert (await wait_status(host, second.commission_id, "done")).session_id == member.id
    await let_go(host)
    assert await _staffing(host, second.commission_id) == []

    # Once the while is over, they are asked again.
    clock.now += settings.STAFFING_DECLINED_COOLDOWN_SECONDS + 1
    assert await host.task_agents.families.may_ask_for_leader("Lan", "Shop site")
    third, question = await _asked(host, "fix the menu of the Shop site")
    assert question["category"] == "staffing"
    assert await host.answer(third.commission_id, "no", choice="deny")
    assert (await wait_status(host, third.commission_id, "done")).session_id == member.id


async def test_a_commission_stopped_while_the_user_is_asked_about_a_leader_starts_nowhere(hosts, tmp_path, monkeypatch):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    receipt, _question = await _asked(host, "fix the header of the Shop site")

    await host.abort(receipt.commission_id)
    stopped = await _settled(host, receipt.commission_id)
    assert stopped.status == "cancelled" and stopped.session_id is None
    assert await host.ledger.lead_session("Lan", "Shop site") is None and await host.ledger.members("Lan", "Shop site") == []
    # Nothing is on record of an answer nobody gave, and the next one is asked about.
    assert await _staffing(host, receipt.commission_id) == []
    assert not await host.answer(receipt.commission_id, "yes", choice="once")
    assert await host.task_agents.families.may_ask_for_leader("Lan", "Shop site")
    assert host.task_agents._leader_rulings == {} and receipt.commission_id not in host.task_agents._candidates


async def test_what_is_said_to_a_commission_while_the_user_is_asked_about_a_leader_goes_along_with_it(
    hosts, tmp_path, monkeypatch
):
    llm = ScriptedLLM([_report("header fixed")])
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch, llm)
    receipt, question = await _asked(host, "fix the header of the Shop site")

    # No answer to what is asked (that is a choice): said to the work, when it is given.
    assert await host.tell(receipt.commission_id, "keep the logo where it is")
    still = await host.ledger.get(receipt.commission_id)
    assert (still.status, still.question()["id"]) == ("waiting_user", question["id"])
    assert await host.answer(receipt.commission_id, "no", choice="deny")
    await wait_status(host, receipt.commission_id, "done")
    assert any("keep the logo where it is" in str(message["content"]) for request in llm.requests for message in request)


async def test_a_project_whose_leader_the_user_dismissed_is_not_asked_about_another(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([_report("first"), _report("second")])
    host, clock = await _in_a_repository(hosts, tmp_path, monkeypatch, llm)
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]
    await host.dismiss(leader)
    clock.now += settings.STAFFING_DECLINED_COOLDOWN_SECONDS * 3

    # The rule is met, and nobody is asked: the user said what the project is to have.
    assert not await host.task_agents.families.may_ask_for_leader("Lan", "Shop site")
    receipt = await host.dispatch("fix the header of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    (member,) = await host.ledger.members("Lan", "Shop site")
    assert done.session_id == member.id and await host.ledger.lead_session("Lan", "Shop site") is None
    # Recalled, it leads again, and what comes is its own.
    await host.recall(leader)
    again = await host.dispatch("fix the footer of the Shop site", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    assert (await wait_status(host, again.commission_id, "done")).session_id == leader


async def test_a_leader_the_user_made_while_they_were_asked_has_the_commission_whatever_they_answer(
    hosts, tmp_path, monkeypatch
):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    receipt, _question = await _asked(host, "fix the header of the Shop site")
    leader = (await host.derive_leader("Shop site", "Lan"))["session_id"]

    # What they were asked is answered by that: taken back, with nothing left for them to answer.
    done = await wait_status(host, receipt.commission_id, "done")
    assert not await host.answer(receipt.commission_id, "no", choice="deny")
    # Placed as things stand: the project has a leader by now, and its commissions are the leader's.
    assert done.session_id == leader and await host.ledger.members("Lan", "Shop site") == []
    derived = [e.payload for e in await host.ledger.events(receipt.commission_id) if e.type == "leader_derived"]
    assert derived == []
    # Nothing is on record of an answer of theirs, and nothing holds another question back.
    assert await _staffing(host, receipt.commission_id) == []
    assert host.task_agents._leader_asks == {} and host.task_agents._asking_beside == {}


async def test_a_leader_made_and_dismissed_while_they_were_asked_stands_against_a_yes_that_comes_later(
    hosts, tmp_path, monkeypatch
):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    receipt, _question = await _asked(host, "fix the header of the Shop site")
    # (Made beside what the pages make one by, which takes the question back: here it stays to be answered.)
    made, _ = await host.task_agents.families.derive_leader("Lan", "Shop site")
    leader = made.id
    await host.dismiss(leader)

    assert await host.answer(receipt.commission_id, "yes", choice="once")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    # No second leader beside the one they dismissed: it goes to a member, as in a project whose leader was dismissed.
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert done.session_id != leader and (await host.ledger.get_session(done.session_id)).kind == "line"
    assert [e.payload for e in await host.ledger.events(receipt.commission_id) if e.type == "leader_derived"] == []


async def test_a_commission_asked_about_is_handed_over_again_as_it_was_handed_over(hosts, tmp_path, monkeypatch):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    agents = host.task_agents
    handed: list[dict[str, Any]] = []
    submit = agents.submit

    async def spied(commission: Any, **kwargs: Any) -> bool:
        handed.append(kwargs)
        return await submit(commission, **kwargs)

    monkeypatch.setattr(agents, "submit", spied)
    results: list[tuple[bool, bool]] = []

    async def on_launch_result(started: bool, queued: bool) -> None:
        results.append((started, queued))

    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="dispatch", route="task_agent", project="Shop site", lang="en",
    )
    asked_whether_wanted: list[int] = []

    def still_wanted() -> bool:
        asked_whether_wanted.append(len(handed))
        return True

    assert await agents.submit(commission, wait=False, still_wanted=still_wanted)
    await wait_status(host, commission.id, "waiting_user")
    assert await host.answer(commission.id, "no", choice="deny")
    await wait_status(host, commission.id, "done")
    await let_go(host)
    # The second time, by what asked: with all it was handed over with the first time, the same
    # and not only by name. (None of the rest was given: a commission handed over with those is
    # not asked about at all, see the next test.)
    assert len(handed) == 2 and handed[1]["wait"] is False and handed[1]["still_wanted"] is still_wanted
    assert [handed[1][name] for name in ("queued_still_wanted", "queued_still_ready", "on_handoff", "on_launch_result")] == [None] * 4
    # And it is gone by the second time: whether it is still wanted is asked once it was placed.
    assert 2 in asked_whether_wanted


@pytest.mark.parametrize("how", ["scheduled", "told_how_it_started", "not_wanted_any_more"])
async def test_work_nobody_waits_beside_is_not_held_for_a_question_about_a_leader(hosts, tmp_path, monkeypatch, how):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    results: list[tuple[bool, bool]] = []

    async def on_launch_result(started: bool, queued: bool) -> None:
        results.append((started, queued))

    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="cron" if how == "scheduled" else "dispatch", route="task_agent", project="Shop site", lang="en",
    )
    more: dict[str, Any] = {}
    if how == "told_how_it_started":
        more["on_launch_result"] = on_launch_result
    if how == "not_wanted_any_more":
        more["still_wanted"] = lambda: False
    taken = await host.task_agents.submit(commission, **more)
    # A scheduled run's claim is let go of as soon as it is handed over, and whoever handed it
    # over is told how it started: nobody is asked, and it goes to a member as in a project
    # that is to have no leader. What is not wanted any more is not asked about either.
    assert host.task_agents._asking_beside == {} and await _staffing(host, commission.id) == []
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    if how == "not_wanted_any_more":
        assert taken is False
        return
    done = await wait_status(host, commission.id, "done")
    await let_go(host)
    assert taken is True and (await host.ledger.get_session(done.session_id)).kind == "line"
    if how == "told_how_it_started":
        assert results and results[0][0] is True


async def test_one_that_never_started_and_is_taken_up_again_is_placed_without_anybody_being_asked(
    hosts, tmp_path, monkeypatch
):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="dispatch", route="task_agent", project="Shop site", lang="en",
    )
    # As after a restart: nothing of it is known here, and the rule that would have the user asked is met.
    assert await host.task_agents._know_session(commission.id)
    placed = await host.ledger.get(commission.id)
    assert placed.session_id and (await host.ledger.get_session(placed.session_id)).kind == "line"
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert placed.status == "queued" and host.task_agents._leader_rulings == {} and await _staffing(host, commission.id) == []


async def test_a_commission_the_user_is_asked_about_ends_with_the_host(hosts, tmp_path, monkeypatch):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    receipt, _question = await _asked(host, "fix the header of the Shop site")
    task_agents = host.task_agents
    await task_agents.shutdown()
    ended = await host.ledger.get(receipt.commission_id)
    assert ended.status == "failed" and ended.session_id is None
    assert receipt.commission_id not in task_agents._asking_beside


# -- one member merged into another ------------------------------------------


async def test_merged_a_member_is_no_task_agent_of_its_own_and_all_it_did_is_the_others(ledger):
    stays = await _member(ledger, "Shop/worker", summary="Keeps the cart.")
    gone = await _member(ledger, "Shop/worker 2", title="Pages", duty="Fixes the pages", summary="Did the header.")
    await _job(ledger, stays, "fix the cart")
    ledger.clock.now += 10
    theirs = await _job(ledger, gone, "fix the header")
    await _job(ledger, gone, "ship the footer", status="failed")
    await ledger.add_usage(session_id=gone.id, commission_id=theirs.id, requests=3, tokens_in=50, tokens_out=5)
    await ledger.change_preset(gone.id, "scout", by="user")
    ledger.clock.now += 10

    now, was, passed = await ledger.merge_agents(gone.id, stays.id, by="session")

    assert (now.id, was.id, passed) == (stays.id, gone.id, ())
    # It is no task agent any more: not shelved, not recalled, not dismissed, and given nothing.
    assert await ledger.run(lambda conn: conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]) == 1
    assert (await ledger.agent_of(gone.id)).id == stays.id and was.agent_id == stays.id
    assert not await ledger.session_alive(was) and not await ledger.goes_on_in(gone.id)
    assert (await ledger.library(lanlan_name="Lan", project="Shop"))[1] == 0
    for refused, code in ((ledger.recall_agent, "not_recallable"), (ledger.dismiss_agent, "not_dismissable")):
        with pytest.raises(ValueError, match=code):
            await refused(gone.id)
    assert await _on_board(ledger) == [stays.id]
    # What it did is what the other did: its commissions, what they used, and what was on record of it.
    record = await ledger.resume(stays.id)
    assert record["counts"] == {"done": 2, "failed": 1}
    assert record["usage"]["requests"] == 3
    assert {item.id for item in record["sessions"]} == {stays.id, gone.id}
    kinds = [event["kind"] for event in record["events"]]
    # (The level the one that stays had reached with what it did itself; two done between them reach no other.)
    assert kinds == ["merged", "duty_changed", "level_up"]
    merged = record["events"][0]["detail"]
    assert (merged["name"], merged["duty"], merged["commissions"], merged["by"], merged["told"]) == (
        "Shop/worker 2", "Fixes the pages", 0, "session", False,
    )
    # Read by the session it worked in, its record is the other's as well.
    assert (await ledger.resume(gone.id))["counts"] == record["counts"]
    # The card of the one that stays says what the other took and did; its own lines otherwise.
    assert now.summary == "Keeps the cart. / Shop/worker 2: Fixes the pages Did the header."
    assert (now.name, now.title, now.duty, now.preset) == (stays.name, stays.title, stays.duty, stays.preset)
    # Nothing was said in one of them that is in the other: the session it worked in is as it was.
    assert (was.name, was.session_dir, was.summary) == (gone.name, gone.session_dir, "Did the header.")


async def test_what_was_queued_for_a_merged_member_and_never_started_passes_to_the_other_in_its_order(ledger):
    stays = await _member(ledger, "Shop/worker")
    gone = await _member(ledger, "Shop/worker 2")
    mine = await _job(ledger, stays, "fix the cart", status="queued")
    ledger.clock.now += 1
    first = await _job(ledger, gone, "fix the header", status="queued")
    ledger.clock.now += 1
    second = await _job(ledger, gone, "fix the footer", status="queued")

    now, _was, passed = await ledger.merge_agents(gone.id, stays.id)

    assert passed == (first.id, second.id)
    assert [(await ledger.get(item.id)).session_id for item in (mine, first, second)] == [stays.id] * 3
    for item in (first, second):
        (noted,) = [event.payload for event in await ledger.events(item.id) if event.type == "merged"]
        assert noted == {"from": gone.id, "to": stays.id, "name": "Shop/worker 2", "by": "user"}
    assert (await ledger.resume(now.id))["events"][0]["detail"]["commissions"] == 2


@pytest.mark.parametrize("how", ["working", "waiting_user", "in_a_copy"])
async def test_a_member_with_a_commission_that_was_started_and_is_under_way_is_not_merged(ledger, how):
    stays = await _member(ledger, "Shop/worker")
    gone = await _member(ledger, "Shop/worker 2")
    where = gone
    if how == "in_a_copy":
        where = await ledger.create_session(name="copy", lanlan_name="Lan", kind="fork", project="Shop", forked_from=gone.id)
    commission = await _job(ledger, where, status="working")
    if how == "waiting_user":
        await ledger.transition(commission.id, "waiting_user")
    with pytest.raises(ValueError, match="at_work"):
        await ledger.merge_agents(gone.id, stays.id)
    assert (await ledger.agent_of(gone.id)).id == gone.id
    await ledger.transition(commission.id, "working")
    await ledger.transition(commission.id, "done")
    assert (await ledger.merge_agents(gone.id, stays.id))[0].id == stays.id


async def test_a_member_with_work_in_a_worktree_that_is_not_landed_is_not_merged(ledger, tmp_path):
    stays = await _member(ledger, "Shop/worker")
    gone = await _member(ledger, "Shop/worker 2")
    await ledger.add_tree(
        id="left", session_id=gone.id, project="Shop", project_dir=str(tmp_path), path=str(tmp_path / "left"),
        workdir=str(tmp_path / "left"), state="unlanded",
    )
    with pytest.raises(ValueError, match="tree_not_landed"):
        await ledger.merge_agents(gone.id, stays.id)
    # A worktree of the one that stays is its own business.
    with pytest.raises(ValueError, match="tree_not_landed"):
        await ledger.merge_agents(gone.id, stays.id, by="session")
    await ledger.update_tree("left", state="kept")
    await ledger.add_tree(
        id="mine", session_id=stays.id, project="Shop", project_dir=str(tmp_path), path=str(tmp_path / "mine"),
        workdir=str(tmp_path / "mine"), state="unlanded",
    )
    assert (await ledger.merge_agents(gone.id, stays.id))[0].id == stays.id


async def test_which_task_agents_are_merged_and_into_which(ledger):
    stays = await _member(ledger, "Shop/worker")
    gone = await _member(ledger, "Shop/worker 2")
    elsewhere = await _member(ledger, "Blog/worker", project="Blog")
    leader = await _leader(ledger)
    loose = await ledger.create_session(name="loose", lanlan_name="Lan", kind="single")
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=stays.id)
    for one, other in (
        (gone, gone), (gone, elsewhere), (elsewhere, stays), (gone, leader), (leader, stays), (loose, stays),
        (gone, loose), (child, stays), (gone, child),
    ):
        with pytest.raises(ValueError, match="not_mergeable"):
            await ledger.merge_agents(one.id, other.id)
    assert await ledger.merge_agents("nobody", stays.id) == (None, None, ())
    assert await ledger.merge_agents(gone.id, "nobody") == (None, None, ())
    # Not into one that takes no work; one that takes none itself is merged all the same (what it did is kept so).
    await ledger.dismiss_agent(stays.id)
    with pytest.raises(ValueError, match="ended"):
        await ledger.merge_agents(gone.id, stays.id)
    await ledger.recall_agent(stays.id)
    await ledger.dismiss_agent(gone.id)
    assert (await ledger.merge_agents(gone.id, stays.id))[0].id == stays.id
    # A session its task agent left is not one to merge, nor to merge into.
    again = await _member(ledger, "Shop/worker 3")
    with pytest.raises(ValueError, match="not_mergeable"):
        await ledger.merge_agents(gone.id, again.id)
    with pytest.raises(ValueError, match="not_mergeable"):
        await ledger.merge_agents(again.id, gone.id)


async def test_every_session_a_merged_task_agent_worked_in_is_the_others(ledger):
    stays = await _member(ledger, "Shop/worker")
    gone = await _member(ledger, "Blog/worker", project="Blog")
    await _job(ledger, gone, "write the first post")
    await ledger.dismiss_agent(gone.id)
    here, _, _ = await ledger.recall_agent(gone.id, into={"kind": "line", "project": "Shop"})
    await _job(ledger, here, "fix the header")

    await ledger.merge_agents(here.id, stays.id)

    record = await ledger.resume(stays.id)
    assert {item.id for item in record["sessions"]} == {stays.id, gone.id, here.id}
    assert record["counts"] == {"done": 2}
    assert {item["project"] for item in record["projects"]} == {"Shop", "Blog"}
    # (It had done nothing itself: the two the other did bring it to a level as they become its own.)
    assert [event["kind"] for event in record["events"]] == ["level_up", "merged", "recalled", "dismissed"]


async def test_the_summary_the_user_wrote_is_not_added_to_and_a_long_one_keeps_room_for_what_was_taken(ledger):
    stays = await _member(ledger, "Shop/worker")
    await ledger.write_card(stays.id, by="user", summary="Mine alone.")
    gone = await _member(ledger, "Shop/worker 2", duty="Fixes the pages")
    assert (await ledger.merge_agents(gone.id, stays.id))[0].summary == "Mine alone."

    long = await _member(ledger, "Shop/worker 3", summary=" ".join(["word"] * 400))
    other = await _member(ledger, "Shop/worker 4", duty="Fixes the pages")
    now, _, _ = await ledger.merge_agents(other.id, long.id)
    assert now.summary.endswith("/ Shop/worker 4: Fixes the pages") and now.summary.startswith("word word")


async def test_a_session_is_told_of_what_was_merged_into_it_until_it_is_on_record_as_told_and_not_of_what_it_asked_for(ledger):
    stays = await _member(ledger, "Shop/worker")
    await _job(ledger, stays, "fix the cart")
    ledger.clock.now += 10
    first = await _member(ledger, "Shop/worker 2", duty="Fixes the pages")
    second = await _member(ledger, "Shop/worker 3", duty="Writes the posts")
    await ledger.merge_agents(first.id, stays.id)
    # (One it asked for itself: it was told with the answer.)
    await ledger.merge_agents(second.id, stays.id, by="session", told=True)

    since = await ledger.merged_since(stays.id)
    assert [(item["name"], item["duty"]) for item in since] == [("Shop/worker 2", "Fixes the pages")]
    # A commission that started in it since is nothing to go by: its start may have failed before
    # anything was said to it. It is left to tell until it is on record as told.
    ledger.clock.now += 10
    await _job(ledger, stays, "fix the header", status="working")
    assert [item["name"] for item in await ledger.merged_since(stays.id)] == ["Shop/worker 2"]
    await ledger.merged_told([item["event_id"] for item in since])
    assert await ledger.merged_since(stays.id) == []
    # (Noted twice, or of a row that is none, nothing happens.)
    await ledger.merged_told([since[0]["event_id"], 10**9])
    assert await ledger.merged_since("nobody") == []


async def _two_members(hosts: list[Any], tmp_path: Path, scripts: dict[str, Any]) -> tuple[Any, str, str]:
    """A host with the project "Shop site" and two members that work in its directory, one after the other."""
    host = _host(hosts, tmp_path, scripts_by_commission(scripts), None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    stays = (await host.open_session("Lan", "Shop site", preset="general", workdir=str(workdir)))["session_id"]
    gone = (await host.open_member("Lan", "Shop site", preset="general", title="Pages", duty="Fixes the pages"))["session_id"]
    # (In the project's directory like the first: one of the two works there at a time.)
    await host.ledger.update_session(gone, seat="")
    return host, stays, gone


async def _file(host: Any, session_id: str, text: str) -> Any:
    """File a commission of hers for a member and hand it to the task agents."""
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title=text, dispatch_text=text, source="dispatch", route="task_agent", project="Shop site",
        session_id=session_id, lang="en",
    )
    await host.task_agents.submit(commission)
    return commission


def _user_said(request: list[dict[str, Any]]) -> str:
    return "\n".join(str(message["content"]) for message in request if message.get("role") == "user")


async def test_what_waited_for_a_merged_member_is_done_by_the_other_which_is_told_of_it_once(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    scripts = {
        "the cart": ScriptedLLM([[wait, *_report("cart fixed")]]),
        "the header": ScriptedLLM([_report("header fixed")]),
        "the footer": ScriptedLLM([_report("footer fixed")]),
    }
    host, stays, gone = await _two_members(hosts, tmp_path, scripts)
    first = await _file(host, stays, "fix the cart")
    await wait_status(host, first.id, "working")
    # Queued for the other member, which waits for the one that works in the project's directory.
    waiting = await _file(host, gone, "fix the header")
    assert (await host.ledger.get(waiting.id)).status == "queued" and waiting.id in host.task_agents._queue

    merged = await host.merge(gone, stays)

    assert merged == {"session_id": stays, "merged": gone, "name": merged["name"], "commissions": [waiting.id]}
    assert host.task_agents._session_of[waiting.id] == stays and host.task_agents._merging == set()
    assert (await host.ledger.get(waiting.id)).session_id == stays
    assert [card["id"] for card in (await host.board(project="Shop site"))["projects"][0]["members"]] == [stays]
    assert (await host.library(project="Shop site"))["total"] == 0
    release.set()
    await wait_status(host, first.id, "done")
    done = await wait_status(host, waiting.id, "done")
    await let_go(host)
    assert (done.session_id, done.result_summary) == (stays, "header fixed")
    # It is told whom it took over with the commission that starts next in its session, and once.
    told = _user_said(scripts["the header"].requests[0])
    assert words.AGENT_MERGED_NOTICE.split("{nonce}")[0] in told
    assert f"Was addressed as: {merged['name']} (session {gone})" in told and "Took: Fixes the pages" in told
    assert "Commissions that waited for it and wait for you now: 1" in told
    later = await _file(host, stays, "fix the footer")
    await wait_status(host, later.id, "done")
    last = [message for message in scripts["the footer"].requests[0] if message.get("role") == "user"][-1]
    assert words.AGENT_MERGED_NOTICE.split("{nonce}")[0] not in str(last["content"])
    # What the one that went had done is the other's record.
    record = await host.resume(stays)
    assert [event["kind"] for event in record["events"] if event["kind"] != "level_up"][0] == "merged"


async def test_what_passes_to_the_one_that_stays_waits_behind_what_waits_for_it_already(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    scripts = {
        "the cart": ScriptedLLM([[wait, *_report("cart fixed")]]),
        "the header": ScriptedLLM([_report("header fixed")]),
        "the footer": ScriptedLLM([_report("footer fixed")]),
        "the links": ScriptedLLM([_report("links fixed")]),
    }
    host, stays, gone = await _two_members(hosts, tmp_path, scripts)
    first = await _file(host, stays, "fix the cart")
    await wait_status(host, first.id, "working")
    # Filed for the one that goes before anything waited for the one that stays, and after.
    header = await _file(host, gone, "fix the header")
    footer = await _file(host, stays, "fix the footer")
    links = await _file(host, gone, "fix the links")
    agents = host.task_agents
    assert list(agents._queue) == [header.id, footer.id, links.id]

    await host.merge(gone, stays)

    # Behind what waited for the one that stays, in the order they waited in.
    assert list(agents._queue) == [footer.id, header.id, links.id]
    assert {agents._session_of[item.id] for item in (header, footer, links)} == {stays}
    release.set()
    done = [await wait_status(host, item.id, "done") for item in (footer, header, links)]
    await let_go(host)
    assert [item.started_at for item in done] == sorted(item.started_at for item in done)
    assert [item.session_id for item in done] == [stays, stays, stays]


async def test_a_member_the_user_is_asked_about_another_beside_is_not_merged_until_that_is_answered(hosts, tmp_path):
    from nekopower.host.task_agents.types import _Beside

    host, stays, gone = await _two_members(hosts, tmp_path, {})
    agents = host.task_agents
    # What waits for it is at no session on record while the user is asked whether another is to
    # do it, and goes back to it when they say no.
    agents._asking_beside["c-asked"] = _Beside(gone, asyncio.get_running_loop().create_future())
    with pytest.raises(ValueError, match="at_work"):
        await host.merge(gone, stays)
    assert (await host.ledger.agent_of(gone)).id == gone
    agents._asking_beside.pop("c-asked")
    # Nor is one merged that a commission is on its way to: handed over to it, and not there yet.
    agents._sessions["c-handed"] = types.SimpleNamespace(handing_over=(gone, "Shop site/general", "brief", "general", False, None))
    with pytest.raises(ValueError, match="at_work"):
        await host.merge(gone, stays)
    agents._sessions.pop("c-handed")
    # Nor while it is handed on, the session that handed it over being let go of already.
    agents._handing_to["c-handed"] = gone
    with pytest.raises(ValueError, match="at_work"):
        await host.merge(gone, stays)
    agents._handing_to.pop("c-handed")
    # Asked of the one that stays, nothing stands in the way: what waits for that one goes on waiting for it.
    agents._asking_beside["c-asked"] = _Beside(stays, asyncio.get_running_loop().create_future())
    assert (await host.merge(gone, stays))["session_id"] == stays
    agents._asking_beside.pop("c-asked")


async def test_a_merge_whose_request_is_given_up_is_gone_through_to_the_end(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    scripts = {
        "the cart": ScriptedLLM([[wait, *_report("cart fixed")]]),
        "the header": ScriptedLLM([_report("header fixed")]),
    }
    host, stays, gone = await _two_members(hosts, tmp_path, scripts)
    first = await _file(host, stays, "fix the cart")
    await wait_status(host, first.id, "working")
    waiting = await _file(host, gone, "fix the header")
    agents = host.task_agents
    written = asyncio.Event()
    go_on = asyncio.Event()
    merge_agents = host.ledger.merge_agents

    async def slow(*args: Any, **kwargs: Any) -> Any:
        merged = await merge_agents(*args, **kwargs)
        written.set()
        await go_on.wait()
        return merged

    host.ledger.merge_agents = slow  # type: ignore[method-assign]
    asked = asyncio.ensure_future(host.merge(gone, stays))
    await written.wait()
    # Whoever asked stops waiting once the record is written, and before what waits here was moved.
    asked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asked
    # Nothing starts in the session of the one that goes until that is done.
    assert gone in agents._merging and agents._session_of[waiting.id] == gone
    # (And the host waits for it before it closes the ledger, should it shut down meanwhile.)
    assert len(agents._merges) == 1
    go_on.set()
    await wait_until(lambda: gone not in agents._merging, what="the merge being gone through")
    assert agents._merges == set()
    assert agents._session_of[waiting.id] == stays and (await host.ledger.get(waiting.id)).session_id == stays
    release.set()
    done = await wait_status(host, waiting.id, "done")
    await let_go(host)
    assert done.session_id == stays


async def test_a_merge_under_way_is_gone_through_before_the_host_closes_its_ledger(hosts, tmp_path, monkeypatch):
    host, stays, gone = await _two_members(hosts, tmp_path, {})
    agents = host.task_agents
    written = asyncio.Event()
    go_on = asyncio.Event()
    merge_agents = host.ledger.merge_agents

    async def slow(*args: Any, **kwargs: Any) -> Any:
        merged = await merge_agents(*args, **kwargs)
        written.set()
        await go_on.wait()
        return merged

    host.ledger.merge_agents = slow  # type: ignore[method-assign]
    # (As long as a start is waited for is a moment here: a merge is waited for longer than that.)
    from nekopower.host import task_agents as task_agents_facade

    monkeypatch.setattr(task_agents_facade, "_SHUTDOWN_START_WAIT_SECONDS", 0.05)
    asked = asyncio.ensure_future(host.merge(gone, stays))
    closing: asyncio.Future[Any] | None = None
    try:
        # (Should the merge fail before it is written, that is what the test fails with.)
        await wait_until(lambda: written.is_set() or asked.done(), what="the merge being written")
        if asked.done():
            await asked
        closing = asyncio.ensure_future(agents.shutdown())
        # It is waited for, however long it takes, and not cancelled.
        await asyncio.sleep(0.5)
        assert not closing.done() and not asked.done() and len(agents._merges) == 1
        go_on.set()
        await asyncio.wait_for(closing, 10)
        assert (await asked)["session_id"] == stays and agents._merges == set() and agents._merging == set()
    finally:
        # Whatever came of it: the merge is let through, and nothing made here is left behind.
        go_on.set()
        ours = [task for task in (asked, closing, *agents._merges) if task is not None]
        _done, left = await asyncio.wait(ours, timeout=10)
        for task in left:
            # (Stuck somewhere else: not left for the host of the test to wait for as it closes.)
            task.cancel()
        if left:
            await asyncio.wait(left, timeout=10)


async def test_a_member_whose_commission_is_being_opened_is_at_work_and_is_not_merged(hosts, tmp_path):
    host, stays, gone = await _two_members(hosts, tmp_path, {"the header": ScriptedLLM([_report("header fixed")])})
    # Held by a commission that takes its place this moment: on record it is still queued and never started.
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header", dispatch_text="fix the header", source="dispatch",
        route="task_agent", project="Shop site", session_id=gone, lang="en",
    )
    with pytest.raises(LookupError):
        await host.merge("nobody", stays)
    with pytest.raises(LookupError):
        await host.merge(gone, "nobody")
    host.task_agents._session_of[commission.id] = gone
    # Nothing that waits for a member starts there while it is being merged.
    host.task_agents._merging.add(gone)
    assert not host.task_agents._session_free_for(commission.id) and not host.task_agents._take_place(commission.id)
    host.task_agents._merging.discard(gone)
    assert host.task_agents._take_place(commission.id)
    with pytest.raises(ValueError, match="at_work"):
        await host.merge(gone, stays)
    assert (await host.ledger.agent_of(gone)).id == gone
    host.task_agents._discard(commission.id)


async def test_what_a_task_agent_is_told_of_one_merged_into_it_stays_small(ledger, monkeypatch):
    from utils.tokenize import count_tokens

    from nekopower.host.task_agents.opening import OpeningMixin

    class Opens(OpeningMixin):
        def __init__(self, book: Ledger) -> None:
            self._ledger = book
            self._merged_ids: dict[str, list[int]] = {}

    stays = await _member(ledger, "Shop/worker")
    one = await _member(ledger, "Shop/worker 2", title="Pages", duty="Fixes the pages of the shop", summary="Did the header and the footer.")
    await _job(ledger, one, "fix the header", status="queued")
    await ledger.merge_agents(one.id, stays.id)
    commission, _ = await ledger.create(
        lanlan_name="Lan", title="next", dispatch_text="next", source="dispatch", route="task_agent", session_id=stays.id,
    )
    monkeypatch.setattr("secrets.token_hex", lambda _n=8: "0" * 16)
    opens = Opens(ledger)
    # Nothing is kept of an earlier look once this one is begun, whatever comes of it (a task agent
    # another one started is told of none).
    part, _ = await ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        session_id=stays.id, parent_id=commission.id,
    )
    opens._merged_ids[part.id] = [1]
    assert await opens._took_over_said(part, await ledger.get_session(stays.id)) == [] and part.id not in opens._merged_ids
    # What cannot be put together is not kept as told of: it is left for the next commission.
    with monkeypatch.context() as broken:
        broken.setattr(words, "AGENT_MERGED_NAME", "{nothing_by_this_name}")
        opens._merged_ids[commission.id] = [1]
        assert await opens._took_over_said(commission, await ledger.get_session(stays.id)) == []
        assert commission.id not in opens._merged_ids
    (said,) = await opens._took_over_said(commission, await ledger.get_session(stays.id))
    # Which of them it told of is kept, to be put on record once the message was taken.
    assert opens._merged_ids[commission.id] == [item["event_id"] for item in await ledger.merged_since(stays.id)]
    # Once for a merge, with the commission that starts next in its session. Measured: the host's
    # note 99; with a card of usual length 197, of which the id of the session it worked in (32
    # characters, random) is some 20: counted with a fixed one in its place, not to go by chance.
    assert count_tokens(words.AGENT_MERGED_NOTICE.format(nonce="0" * 16)) <= 101
    assert one.id in said and count_tokens(said.replace(one.id, "0123456789abcdef" * 2)) <= 201
    # With every line of the card as long as it may be, what it said is within its cap.
    long = await _member(ledger, "Shop/worker 3", title="t " * 40, duty="d " * 200, summary="s " * 600)
    await ledger.merge_agents(long.id, stays.id)
    told = await Opens(ledger)._took_over_said(commission, await ledger.get_session(stays.id))
    assert len(told) == 2 and count_tokens(told[1]) <= 101 + settings.AGENT_MERGED_MAX_TOKENS + 24
    # Of no more than a few at a time, and of none for a task agent another one started or a question asked of a copy.
    for number in range(4, 8):
        more = await _member(ledger, f"Shop/worker {number}", duty="more")
        await ledger.merge_agents(more.id, stays.id)
    assert len(await Opens(ledger)._took_over_said(commission, await ledger.get_session(stays.id))) == settings.AGENT_MERGED_TOLD
    child, _ = await ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        session_id=stays.id, parent_id=commission.id,
    )
    assert await Opens(ledger)._took_over_said(child, await ledger.get_session(stays.id)) == []


async def test_the_route_merges_two_members_and_says_why_not(hosts, tmp_path):
    host, stays, gone = await _two_members(hosts, tmp_path, {})

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:

        async def post(path: str, payload: Any = None) -> tuple[int, Any]:
            answer = await client.post(f"/console/familiars/{path}", headers=HEADERS, json=payload)
            body = answer.json()
            return answer.status_code, body.get("detail", {}).get("code") if answer.status_code != 200 else body

        assert await post(f"{gone}/merge", {"into": "nobody"}) == (404, "no_familiar")
        assert await post(f"{gone}/merge", {"into": gone}) == (400, "not_mergeable")
        assert await post(f"{gone}/merge", {"into": "  "}) == (400, "not_mergeable")
        at_work = await _job(host.ledger, await host.ledger.get_session(gone), status="working")
        assert await post(f"{gone}/merge", {"into": stays}) == (409, "at_work")
        await host.ledger.transition(at_work.id, "done")
        await host.dismiss(stays)
        assert await post(f"{gone}/merge", {"into": stays}) == (409, "ended")
        await host.recall(stays)
        status, body = await post(f"{gone}/merge", {"into": stays})
        assert status == 200 and (body["session_id"], body["merged"], body["commissions"]) == (stays, gone, [])
        assert await post(f"{gone}/merge", {"into": stays}) == (400, "not_mergeable")


# -- what a task agent proposes itself: the group ``staff`` of ``more_tools`` -----


def _more(tool: str, **arguments: Any) -> list[Any]:
    return [call("more_tools", {"tool": tool, "arguments": arguments}), finish("tool_calls")]


END = [say("that is all"), finish("stop")]


def _tool_results(request: list[dict[str, Any]]) -> str:
    return "\n".join(str(message["content"]) for message in request if message.get("role") == "tool")


class _Picks:
    """Scripts by what a session may do: one for those without the tools that write, one for the others; the specs are kept."""

    def __init__(self, reader: Any, writer: Any) -> None:
        self.reader, self.writer, self.specs = reader, writer, []

    def __call__(self, spec: Any) -> Any:
        self.specs.append(spec)
        return self.reader if "write" in spec.disabled_tools else self.writer


async def _planned(hosts: list[Any], tmp_path: Path, planner: Any, worker: Any = None) -> tuple[Any, str, _Picks]:
    """A host with the project "Shop site" whose one member is a planner: it reads, and changes nothing."""
    picks = _Picks(planner, worker if worker is not None else ScriptedLLM([_report("cart fixed")]))
    host = _host(hosts, tmp_path, picks, None)
    workdir = tmp_path / "shop"
    workdir.mkdir()
    member = (await host.open_session("Lan", "Shop site", preset="planner", workdir=str(workdir)))["session_id"]
    return host, member, picks


async def _send(host: Any, text: str) -> Any:
    receipt = await host.dispatch(text, lanlan_name="Lan", lang="en")
    await host.brain.settle()
    return receipt


async def test_a_session_reads_what_the_tools_of_a_group_take_when_it_asks_and_not_before(hosts, tmp_path):
    from config.prompts.prompts_nekopower_tools import NEKOPOWER_TOOL_SCHEMAS, ON_DEMAND_GROUPS
    from nekopower.runtime.tools.host_tools import more_tools_schema
    from utils.tokenize import count_tokens

    turns = [
        [call("more_tools", {"group": "staff"}), finish("tool_calls")],
        [call("more_tools", {"group": "nothing"}), finish("tool_calls")],
        [call("more_tools", {"tool": "vanish", "arguments": {}}), finish("tool_calls")],
        [call("more_tools", {"tool": "retire", "arguments": {"member": "Shop site/worker"}}), finish("tool_calls")],
        _report("looked"),
    ]
    llm = ScriptedLLM(turns)
    host, _member, picks = await _planned(hosts, tmp_path, llm)
    receipt = await _send(host, "look at how the Shop site is staffed")
    await wait_status(host, receipt.commission_id, "done")

    # Every request carries one definition: its head, and a line for each group the session has. (A
    # planner starts no task agents, so it has nothing that looks after them; it reads only, so
    # it has not the group plugins either.) Measured: 281 (276 before cron, 255 before tasks).
    import json

    head = NEKOPOWER_TOOL_SCHEMAS["more_tools"]
    (offered,) = [tool["function"] for tool in llm.overrides[0]["tools"] if tool["function"]["name"] == "more_tools"]
    definition = {"name": "more_tools", "description": offered["description"], "parameters": offered["parameters"]}
    assert set(head) == set(definition) and definition["parameters"] == head["parameters"]
    assert count_tokens(json.dumps(definition, ensure_ascii=False)) <= 285
    assert "more_tools" not in picks.specs[0].disabled_tools
    lines = definition["description"].split("\n")
    assert lines[0] == head["description"]
    assert [line.split(":", 1)[0] for line in lines[1:]] == ["- sessions", "- goal", "- staff", "- tasks"]
    assert all(
        line == f"- {name}: {ON_DEMAND_GROUPS[name]['line']}"
        for line, name in zip(lines[1:], ("sessions", "goal", "staff", "tasks"))
    )
    # With every group there is, as a session that starts task agents carries it. Measured: 394
    # (319 before the group plugins, 314 before cron, 293 with four groups).
    whole = more_tools_schema(head, {name: group["tools"] for name, group in ON_DEMAND_GROUPS.items()})
    assert count_tokens(json.dumps(whole, ensure_ascii=False)) <= 400
    assert list(ON_DEMAND_GROUPS) == ["sessions", "agents", "goal", "staff", "tasks", "plugins"]
    assert {name: set(group["tools"]) for name, group in ON_DEMAND_GROUPS.items()} == {
        "sessions": {"list_sessions", "read_session", "message_session", "ask_session", "schedule_wake", "cron"},
        "agents": {"list_agents", "send_message", "interrupt_agent"},
        "goal": {"create_goal", "get_goal", "update_goal"},
        "staff": {"hand", "open", "merge", "retire", "duty", "leader", "project"},
        "tasks": {"task_create", "task_update", "task_list", "task_get"},
        "plugins": {
            "plugin_list", "plugin_create", "plugin_adopt", "plugin_check", "plugin_run", "plugin_try", "plugin_dev_mode",
        },
    }
    # Asked for, the group is read whole: what is said of it, and each tool with what it takes. Measured: 1409.
    read = _tool_results(llm.requests[1])
    assert read.startswith("Group staff. ") and "retire: Have a member of your project" in read
    assert '"required":["member","reason"]' in read
    assert count_tokens(read) <= 1415
    # What is no group and no tool is said so, and so is what a tool is called without.
    said = _tool_results(llm.requests[-1])
    assert "no group 'nothing'; the groups are: sessions, goal, staff, tasks" in said
    assert "no tool 'vanish'" in said
    assert "retire needs reason." in said and "retire: Have a member" in said


async def test_a_member_that_plans_hands_its_commission_to_a_new_one_that_carries_it_out(hosts, tmp_path):
    from nekopower.host.reports import describe_permission

    planner = ScriptedLLM(
        [
            _more("hand", description="Carries the plan out", brief="Plan: change cart.js, then run the tests."),
            END,
            _more("hand", to="Shop site/worker", description="d", brief="Same again for the footer."),
            END,
        ]
    )
    worker = ScriptedLLM([_report("cart fixed"), _report("footer fixed")])
    host, member, picks = await _planned(hosts, tmp_path, planner, worker)
    # Where each commission is on its way to while it is handed on, its own session being let go of.
    agents = host.task_agents
    on_the_way: list[dict[str, str]] = []
    hand_on = agents._hand_on

    async def spied(session: Any) -> None:
        on_the_way.append(dict(agents._handing_to))
        await hand_on(session)

    agents._hand_on = spied  # type: ignore[method-assign]

    receipt = await _send(host, "plan and fix the cart of the Shop site")
    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    # Asked as for any new task agent that lasts: who starts it, which kind it is to be, for what.
    assert (question["category"], question["options"]) == ("open_session", ["always", "session", "once", "deny"])
    assert question["detail"] == {
        "tool": "hand_over", "title": "Carries the plan out <- plan and fix the cart of the Shop site",
        "preset": "worker", "by": "Shop site",
    }
    assert describe_permission(question, "zh").startswith("「Shop site」想召唤一只猫小弟来办这件事")
    assert await host.answer(receipt.commission_id, "yes", choice="once")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)

    made = await host.ledger.get_session(done.session_id)
    # Another member, and no hand of the one that started it: it has what its own preset has.
    assert (made.kind, made.preset, made.parent_id, made.id != member) == ("line", "worker", None, True)
    assert done.handed_by == member and done.result_summary == "cart fixed"
    # While it was handed on, it was known to be on its way to that member (which is not merged
    # meanwhile, ``merge``); nothing is kept of that afterwards.
    assert on_the_way == [{receipt.commission_id: made.id}] and agents._handing_to == {}
    opened = picks.specs[-1]
    assert opened.session_id == made.id and not {"write", "edit", "pwsh", "bash"} & set(opened.disabled_tools) - {"bash"}
    assert "Plan: change cart.js" in _said_in(worker.requests[0])
    # The one that handed it over is free, and is no leader for having done so.
    assert (await host.ledger.get_session(member)).kind == "line" and host.task_agents._held_by == {}

    # To a member that is there, nobody is asked.
    second = await _send(host, "plan and fix the footer of the Shop site")
    again = await wait_status(host, second.commission_id, "done")
    assert (again.session_id, again.result_summary) == (made.id, "footer fixed")
    assert [event for event in await host.ledger.events(second.commission_id) if event.type == "status"
            and event.payload.get("to") == "waiting_user"] == []


def _said_in(request: list[dict[str, Any]]) -> str:
    return "\n".join(str(message["content"]) for message in request if message.get("role") == "user")


async def test_a_member_made_for_a_commission_is_not_merged_while_it_is_made_ready_for_it(hosts, tmp_path):
    planner = ScriptedLLM([_more("hand", description="Carries the plan out", brief="Plan: change cart.js."), END])
    worker = ScriptedLLM([_report("cart fixed")])
    host, member, _picks = await _planned(hosts, tmp_path, planner, worker)
    await host.permission_store.set_mode("open_session", "allow")
    agents = host.task_agents
    settling = asyncio.Event()
    go_on = asyncio.Event()
    settle = agents.settle_model

    async def slow(session: Any) -> None:
        if session.id != member:
            settling.set()
            await go_on.wait()
        await settle(session)

    agents.settle_model = slow  # type: ignore[method-assign]
    receipt = await _send(host, "plan and fix the cart of the Shop site")
    await settling.wait()
    (made,) = [item for item in await host.ledger.members("Lan", "Shop site") if item.id != member]
    # Made, and not yet marked as where the commission goes: merged now, the commission would
    # be handed to a session that is no task agent's own any more.
    with pytest.raises(ValueError, match="at_work"):
        await agents.merge(made.id, member, by="user")
    go_on.set()
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert done.session_id == made.id and (await host.ledger.agent_of(made.id)).id == made.id
    assert agents._made_for_hand_over == set() and agents._handing_to == {}


async def test_a_member_does_not_hand_a_commission_to_itself_and_a_session_of_no_project_hands_none_over(hosts, tmp_path):
    planner = ScriptedLLM([_more("hand", to="Shop site", description="d", brief="b"), _report("kept")])
    host, _member, _picks = await _planned(hosts, tmp_path, planner)
    receipt = await _send(host, "plan the cart of the Shop site")
    await wait_status(host, receipt.commission_id, "done")
    assert "the commission is yours already" in _tool_results(planner.requests[-1])

    loose = ScriptedLLM([_more("hand", description="d", brief="b"), _report("kept")])
    other = _host(hosts, tmp_path / "other", lambda spec: loose, None)
    receipt = await other.dispatch("what is the weather tomorrow", lanlan_name="Lan", lang="en")
    await other.brain.settle()
    await wait_status(other, receipt.commission_id, "done")
    assert "only the lead or a member of a project hands a commission over" in _tool_results(loose.requests[-1])


async def _staffed(hosts: list[Any], tmp_path: Path, turns: list[Any]) -> tuple[Any, str, str, ScriptedLLM]:
    """A host with the project "Shop site" and two members; the first is at a commission, with ``turns`` to take."""
    llm = ScriptedLLM(turns)
    host, stays, gone = await _two_members(hosts, tmp_path, {"the cart": llm})
    return host, stays, gone, llm


async def _proposed(host: Any, session_id: str) -> tuple[Any, dict[str, Any]]:
    commission = await _file(host, session_id, "fix the cart")
    waiting = await wait_status(host, commission.id, "waiting_user")
    return commission, waiting.question()


async def test_a_member_proposes_a_merge_and_the_user_is_asked_each_time(hosts, tmp_path):
    from nekopower.host.reports import describe_permission

    host, stays, gone, llm = await _staffed(
        hosts, tmp_path, [_more("merge", member="Shop site/general", reason="its pages are part of the cart now"), _report("merged")]
    )
    name = (await host.ledger.get_session(gone)).name
    assert name == "Shop site/general"
    commission, question = await _proposed(host, stays)

    # Nothing allows it for good: this once, or not.
    assert (question["category"], question["options"]) == ("staffing", ["once", "deny"])
    assert question["detail"] == {
        "tool": "staff", "action": "merge", "title": "its pages are part of the cart now", "by": "Shop site",
        "member": name, "into": "Shop site", "project": "Shop site", "member_id": gone, "into_id": stays,
    }
    assert describe_permission(question, "zh").startswith("「Shop site」提议把「Shop site/general」并进「Shop site」")
    assert describe_permission(question, "en").startswith("merge Shop site/general into Shop site")
    assert (await host.ledger.agent_of(gone)).id == gone
    assert await host.answer(commission.id, "yes", choice="once")
    await wait_status(host, commission.id, "done")
    await let_go(host)

    assert (await host.ledger.agent_of(gone)).id == stays
    told = _tool_results(llm.requests[-1])
    assert f"Merged: {name} is no task agent of its own any more." in told and "Fixes the pages" in told
    assert await _staffing(host, commission.id) == [
        {
            "action": "merge", "project": "Shop site", "member": gone, "by": "session", "outcome": "allowed",
            "name": name, "into": "Shop site",
        }
    ]
    # Both are entries of the commission it was proposed with: what the user said, and what came of it.
    entries = {item["kind"]: item for item in (await host.timeline(project="Shop site"))["entries"]}
    assert (entries["staffing"]["text"], entries["staffing"]["peer"]["type"]) == (name, "user")
    assert entries["staffing"]["detail"] == {
        "action": "merge", "project": "Shop site", "allowed": True, "by": "session", "reason": "",
        "member_session_id": gone, "into": "Shop site",
    }
    assert (entries["merged"]["text"], entries["merged"]["peer"]["session_id"]) == (name, stays)
    assert entries["merged"]["detail"] == {"from": gone, "by": "session"}
    # It asked for it and was told with the answer: not told again with its next commission.
    assert await host.ledger.merged_since(stays) == []
    assert [e for e in (await host.resume(stays))["events"] if e["kind"] == "merged"][0]["detail"]["by"] == "session"


async def test_declined_nothing_is_changed_and_the_same_is_not_put_to_the_user_again_that_day(hosts, tmp_path):
    turns = [
        _more("retire", member="Shop site/general", reason="it has nothing to do"),
        _more("retire", member="Shop site/general", reason="really nothing"),
        _report("went on"),
    ]
    host, stays, gone, llm = await _staffed(hosts, tmp_path, turns)
    commission, question = await _proposed(host, stays)
    assert (question["category"], question["detail"]["action"], question["detail"]["member_id"]) == ("staffing", "retire", gone)
    assert await host.answer(commission.id, "no", choice="deny")
    await wait_status(host, commission.id, "done")
    await let_go(host)

    assert (await host.ledger.agent_of(gone)).dismissed_at is None
    said = _tool_results(llm.requests[-1])
    assert "the user did not allow it" in said and "the user declined this lately" in said
    # Asked once: the second was refused with nobody asked.
    asked = [event for event in await host.ledger.events(commission.id) if event.type == "status" and event.payload.get("to") == "waiting_user"]
    assert len(asked) == 1
    assert [item["outcome"] for item in await _staffing(host, commission.id)] == ["declined"]


async def test_a_member_retires_another_once_the_user_allowed_it_and_not_one_that_has_work(hosts, tmp_path):
    turns = [_more("retire", member="Shop site/general", reason="its area is gone"), _report("done")]
    host, stays, gone, llm = await _staffed(hosts, tmp_path, turns)
    commission, question = await _proposed(host, stays)
    assert question["detail"]["action"] == "retire"
    assert await host.answer(commission.id, "yes", choice="once")
    await wait_status(host, commission.id, "done")
    await let_go(host)
    agent = await host.ledger.agent_of(gone)
    assert agent.dismissed_at is not None
    assert "takes no more work from here on" in _tool_results(llm.requests[-1])
    assert [item["session_id"] for item in (await host.library(project="Shop site"))["familiars"]] == [gone]
    assert [e for e in (await host.resume(gone))["events"] if e["kind"] == "dismissed"][0]["detail"]["by"] == "session"


async def test_what_cannot_be_done_is_said_without_the_user_being_asked(hosts, tmp_path):
    turns = [
        _more("retire", member="Shop site", reason="r"),
        _more("retire", member="nobody", reason="r"),
        _more("merge", member="Shop site/general", into="Shop site/general", reason="r"),
        _more("duty", member="Shop site/general", preset="lead", reason="r"),
        _more("project", name="Another", description="d"),
        _more("retire", member="Shop site/general", reason="r"),
        _report("nothing changed"),
    ]
    host, stays, gone, llm = await _staffed(hosts, tmp_path, turns)
    # The other member has something under way: it is not one to retire, and nobody is asked whether.
    busy = await _job(host.ledger, await host.ledger.get_session(gone), "wait for the pages", status="queued")
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "done")
    said = _tool_results(llm.requests[-1])
    assert "retire is not for yourself" in said
    assert "no member of this project is called 'nobody'; its members are: Shop site/general" in said
    assert "cannot be merged so" in said
    assert "the preset 'lead' cannot be given" in said
    assert "only a session that belongs to no project makes one of its work" in said
    assert "has a commission it began and has not finished" in said
    assert [event for event in await host.ledger.events(commission.id) if event.type == "status"
            and event.payload.get("to") == "waiting_user"] == []
    assert await _staffing(host, commission.id) == []
    assert (await host.ledger.get(busy.id)).session_id == gone


async def test_a_member_proposes_another_preset_for_itself_and_is_one_from_its_next_start(hosts, tmp_path):
    planner = ScriptedLLM([_more("duty", preset="general", reason="the plan is made; it is to be carried out"), _report("planned")])
    worker = ScriptedLLM([_report("cart fixed")])
    host, member, picks = await _planned(hosts, tmp_path, planner, worker)
    receipt = await _send(host, "plan the cart of the Shop site")
    question = (await wait_status(host, receipt.commission_id, "waiting_user")).question()
    # A change of its preset, put as that: asked once, and not again as another task agent that changes files.
    assert (question["category"], question["options"]) == ("staffing", ["once", "deny"])
    assert (question["detail"]["action"], question["detail"]["preset"], question["detail"]["member_id"]) == ("duty", "general", member)
    assert await host.answer(receipt.commission_id, "yes", choice="once")
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert (await host.ledger.get_session(member)).preset == "general"
    assert "is a general from its next start" in _tool_results(planner.requests[-1])
    asked = [event for event in await host.ledger.events(receipt.commission_id) if event.type == "status" and event.payload.get("to") == "waiting_user"]
    assert len(asked) == 1
    # From its next start it has the tools that write.
    second = await _send(host, "fix the cart of the Shop site")
    await wait_status(host, second.commission_id, "done")
    assert picks.specs[-1].session_id == member and "write" not in picks.specs[-1].disabled_tools


async def test_a_member_asks_for_a_leader_and_a_no_holds_for_the_rule_as_well(hosts, tmp_path):
    host, stays, _gone, llm = await _staffed(
        hosts, tmp_path, [_more("leader", reason="three of us and the work overlaps"), _report("asked")]
    )
    commission, question = await _proposed(host, stays)
    assert (question["category"], question["detail"]["action"], question["detail"]["reason"]) == ("staffing", "leader", "asked")
    assert await host.answer(commission.id, "no", choice="deny")
    await wait_status(host, commission.id, "done")
    await let_go(host)
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    # Declined for the project: no rule asks about one either, for a while.
    assert not await host.task_agents.families.may_ask_for_leader("Lan", "Shop site")

    # Allowed (another host, another project of the name): the project gets its leader.
    (tmp_path / "second").mkdir()
    other, stays2, _gone2, llm2 = await _staffed(
        hosts, tmp_path / "second", [_more("leader", reason="the work overlaps"), _report("led")]
    )
    commission2, _question2 = await _proposed(other, stays2)
    assert await other.answer(commission2.id, "yes", choice="once")
    await wait_status(other, commission2.id, "done")
    leader = await other.ledger.lead_session("Lan", "Shop site")
    assert leader is not None and leader.kind == "project"
    derived = [e.payload for e in await other.ledger.events(commission2.id) if e.type == "leader_derived"]
    assert derived == [{"project": "Shop site", "reason": "asked", "session_id": leader.id, "asked": True}]
    # The one that asked goes on as a member, with the commission it is at.
    assert (await other.ledger.get_session(stays2)).kind == "line" and (await other.ledger.get(commission2.id)).session_id == stays2
    assert "The project has a lead now" in _tool_results(llm2.requests[-1])


async def test_a_leader_made_and_dismissed_while_a_member_asked_for_one_is_not_made_anew(hosts, tmp_path):
    host, stays, _gone, llm = await _staffed(hosts, tmp_path, [_more("leader", reason="too much comes in"), _report("went on")])
    commission, question = await _proposed(host, stays)
    assert question["detail"]["action"] == "leader"
    made, _ = await host.task_agents.families.derive_leader("Lan", "Shop site")
    await host.dismiss(made.id)
    assert await host.answer(commission.id, "yes", choice="once")
    await wait_status(host, commission.id, "done")
    await let_go(host)
    # No other is made beside the one they dismissed, whatever they said to what was asked before that.
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert "is not asked again so soon" in _tool_results(llm.requests[-1])
    assert [e.payload for e in await host.ledger.events(commission.id) if e.type == "leader_derived"] == []


async def test_a_leader_made_and_dismissed_as_the_one_a_member_asked_for_is_made_is_not_made_anew(hosts, tmp_path, monkeypatch):
    host, stays, _gone, llm = await _staffed(hosts, tmp_path, [_more("leader", reason="too much comes in"), _report("went on")])
    commission, _question = await _proposed(host, stays)
    families = host.task_agents.families
    projects, raced = families._projects, []

    async def meanwhile():
        known = await projects()
        if not raced:
            # They said yes, and make a leader and dismiss it before the one asked for is made
            # (the project is looked up first, with nothing held).
            raced.append(True)
            made = await host.ledger.project_session("Lan", "Shop site")
            await host.dismiss(made[0].id)
        return known

    assert await host.answer(commission.id, "yes", choice="once")
    monkeypatch.setattr(families, "_projects", meanwhile)
    await wait_status(host, commission.id, "done")
    await let_go(host)
    assert raced == [True]
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert "is not asked again so soon" in _tool_results(llm.requests[-1])
    assert [e.payload for e in await host.ledger.events(commission.id) if e.type == "leader_derived"] == []


async def test_a_session_of_no_project_makes_a_project_of_its_work_once_the_user_allowed_it(hosts, tmp_path):
    llm = ScriptedLLM([_more("project", name="Weekly report", description="The sales report, every week"), _report("report written")])
    host = _host(hosts, tmp_path, lambda spec: llm, None)
    receipt = await host.dispatch("write the weekly sales report", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    question = (await wait_status(host, receipt.commission_id, "waiting_user")).question()
    assert (question["category"], question["options"]) == ("staffing", ["once", "deny"])
    assert (question["detail"]["action"], question["detail"]["member"], question["detail"]["title"]) == (
        "project", "Weekly report", "The sales report, every week",
    )
    assert await host.answer(receipt.commission_id, "yes", choice="once")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)

    session = await host.ledger.get_session(done.session_id)
    assert (session.kind, session.project, done.project) == ("line", "Weekly report", "Weekly report")
    assert [item.name for item in await host.space.list_projects()] == ["Weekly report"]
    assert "The project Weekly report is made" in _tool_results(llm.requests[-1])
    formed = [e.payload for e in await host.ledger.events(receipt.commission_id) if e.type == "family_formed"]
    assert formed == [{"project": "Weekly report", "members": [session.id], "by": "session"}]


async def test_as_many_are_proposed_for_a_project_in_a_day_as_may_be_and_no_more(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STAFFING_PER_PROJECT_DAILY", 1)
    turns = [
        _more("retire", member="Shop site/general", reason="r"),
        _more("leader", reason="r"),
        _report("went on"),
    ]
    host, stays, _gone, llm = await _staffed(hosts, tmp_path, turns)
    commission, _question = await _proposed(host, stays)
    assert await host.answer(commission.id, "no", choice="deny")
    await wait_status(host, commission.id, "done")
    assert "as many changes to who works on this project were proposed today as may be (1)" in _tool_results(llm.requests[-1])
    assert len(await _staffing(host, commission.id)) == 1
    # Nothing is counted as being asked about once it was answered.
    assert host.task_agents._staff_asking == {}


async def test_the_same_kind_proposed_twice_at_once_for_a_commission_is_put_to_the_user_once(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}
    agents = host.task_agents
    first = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    await wait_status(host, commission.id, "waiting_user")
    # The second comes while the user is asked about the first, of which nothing is on record yet.
    with pytest.raises(RuntimeError, match="proposed for this commission already|once"):
        await agents._cb_staff(stays, arguments)
    assert await host.answer(commission.id, "yes", choice="once")
    assert "takes no more work from here on" in (await first)["message"]
    assert len(await _staffing(host, commission.id)) == 1 and agents._staff_proposing == set()
    release.set()
    await wait_status(host, commission.id, "done")


async def test_a_member_a_commission_is_on_its_way_to_is_not_retired_by_the_user_or_by_another(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    agents = host.task_agents
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}
    proposed = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    await wait_status(host, commission.id, "waiting_user")
    # A commission is handed over to it while the user is asked: it has none on record yet.
    agents._handing_to["c-handed"] = gone
    assert await host.answer(commission.id, "yes", choice="once")
    with pytest.raises(RuntimeError):
        await proposed
    with pytest.raises(ValueError, match="at_work"):
        await host.dismiss(gone)
    assert (await host.ledger.agent_of(gone)).dismissed_at is None
    agents._handing_to.pop("c-handed")
    assert (await host.dismiss(gone))["changed"] is True
    release.set()
    await wait_status(host, commission.id, "done")


@pytest.mark.parametrize("how", ["dismissed", "merged"])
async def test_a_member_dismissed_or_merged_as_a_commission_is_handed_to_it_is_not_handed_it(hosts, tmp_path, monkeypatch, how):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    agents = host.task_agents
    alive, looked = host.ledger.session_alive, []

    async def stale(session, *args, **kwargs):
        answer = await alive(session, *args, **kwargs)
        if session is not None and session.id == gone and not looked:
            # Found to take work, and gone a moment later: before anything says a commission
            # is on its way to it.
            looked.append(answer)
            if how == "dismissed":
                await host.dismiss(gone)
            else:
                await host.merge(gone, stays)
        return answer

    monkeypatch.setattr(host.ledger, "session_alive", stale)
    with pytest.raises(RuntimeError, match="takes no more work"):
        await agents._cb_hand_over(stays, {"to": "Shop site/general", "description": "d", "brief": "the footer"})
    assert looked == [True]
    # Nothing is marked as handed over, and nothing says a commission is on its way to it.
    assert agents._sessions[commission.id].handing_over is None and not agents.on_its_way_to(gone)
    release.set()
    assert (await wait_status(host, commission.id, "done")).session_id == stays


async def test_a_member_is_not_made_for_a_hand_over_once_the_project_has_as_many_as_it_may_by_the_time_they_answer(
    hosts, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 3)
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, _gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    handing = asyncio.ensure_future(
        host.task_agents._cb_hand_over(stays, {"description": "Fixes the footer", "brief": "the footer"})
    )
    # Room for one more as it asks; the user opens one themselves before they answer.
    assert (await wait_status(host, commission.id, "waiting_user")).question()["category"] == "open_session"
    await host.open_member("Lan", "Shop site", preset="general", title="Docs", duty="Writes the docs")
    assert await host.answer(commission.id, "yes", choice="once")
    with pytest.raises(RuntimeError, match="has 3 members that take work, which is as many as it may have"):
        await handing
    assert len(await host.ledger.members("Lan", "Shop site")) == 3
    assert host.task_agents._sessions[commission.id].handing_over is None
    assert host.task_agents._made_for_hand_over == set()
    release.set()
    await wait_status(host, commission.id, "done")


async def test_asked_about_a_leader_and_not_wanted_any_more_by_the_answer_it_gets_none_and_fails(hosts, tmp_path, monkeypatch):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="dispatch", route="task_agent", project="Shop site", lang="en",
    )
    wanted = [True]
    assert await host.task_agents.submit(commission, still_wanted=lambda: wanted[0])
    await wait_status(host, commission.id, "waiting_user")
    # Switched off while they were asked; they say yes all the same.
    wanted[0] = False
    assert await host.answer(commission.id, "yes", choice="once")
    failed = await wait_status(host, commission.id, "failed")
    await let_go(host)
    assert not failed.session_id
    assert any("not wanted any more" in str(e.payload) for e in await host.ledger.events(commission.id))
    assert await host.ledger.lead_session("Lan", "Shop site") is None
    assert await host.ledger.members("Lan", "Shop site") == []
    assert host.task_agents._leader_rulings == {} and host.task_agents._asking_beside == {}


async def test_asked_about_a_leader_and_not_placed_it_is_told_why_though_that_was_not_to_be_written_at_once(hosts, tmp_path, monkeypatch):
    """On record it is queued still, and that it failed is owed: that is not for want of anybody who wants it."""
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="dispatch", route="task_agent", project="Shop site", lang="en",
    )
    agents, full = host.task_agents, [True]
    place, moves, looked = agents.families.place, agents._reporter.transition, asyncio.Event()

    async def out_of_order(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("derive") is not None:
            raise RuntimeError("its place is out of order")
        return await place(*args, **kwargs)

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if full and status == "failed":
            raise OSError("the disk is full")
        return await moves(commission_id, status, **values)

    async def takes_anything() -> bool:
        return not full

    monkeypatch.setattr(agents.families, "place", out_of_order)
    monkeypatch.setattr(agents._reporter, "transition", writing)
    monkeypatch.setattr(host.ledger, "takes_writes", takes_anything)
    asks = agents._ask_for_leader

    async def asking(*args: Any, **values: Any) -> None:
        try:
            await asks(*args, **values)
        finally:
            looked.set()

    monkeypatch.setattr(agents, "_ask_for_leader", asking)
    assert await agents.submit(commission)
    await wait_status(host, commission.id, "waiting_user")
    assert await host.answer(commission.id, "no", choice="deny")
    await asyncio.wait_for(looked.wait(), 15)
    full.clear()
    failed = await wait_status(host, commission.id, "failed")
    assert "out of order" in failed.status_reason
    await let_go(host)


async def test_asked_about_a_leader_and_not_wanted_any_more_as_it_is_placed_it_is_not_left_queued(hosts, tmp_path, monkeypatch):
    host, _clock = await _in_a_repository(hosts, tmp_path, monkeypatch)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header of the Shop site", dispatch_text="fix the header of the Shop site",
        source="dispatch", route="task_agent", project="Shop site", lang="en",
    )
    wanted = [True]
    families = host.task_agents.families
    place = families.place

    async def meanwhile(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("derive") is not None:
            # Wanted still when they answered, and switched off while it is placed with what they said.
            wanted[0] = False
        return await place(*args, **kwargs)

    assert await host.task_agents.submit(commission, still_wanted=lambda: wanted[0])
    await wait_status(host, commission.id, "waiting_user")
    monkeypatch.setattr(families, "place", meanwhile)
    assert await host.answer(commission.id, "no", choice="deny")
    # Not started and not queued, and not left as it was with nobody to end it either.
    await wait_status(host, commission.id, "failed")
    await let_go(host)
    assert any("not wanted any more" in str(e.payload) for e in await host.ledger.events(commission.id))
    agents = host.task_agents
    assert commission.id not in agents._queue and commission.id not in agents._session_of
    assert agents._leader_rulings == {} and agents._asking_beside == {}


async def test_what_the_user_is_being_asked_about_counts_towards_how_many_are_proposed_in_a_day(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STAFFING_PER_PROJECT_DAILY", 1)
    host, stays, _gone, llm = await _staffed(
        hosts, tmp_path, [_more("retire", member="Shop site/general", reason="r"), _report("went on")]
    )
    # Another member of the project proposed one a moment ago, and the user has not answered it yet:
    # nothing of it is on record, and this one is not put beside it all the same.
    host.task_agents._staff_asking[("Lan", "Shop site")] = 1
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "done")
    assert "as many changes to who works on this project were proposed today as may be (1)" in _tool_results(llm.requests[-1])
    assert await _staffing(host, commission.id) == []
    assert host.task_agents._staff_asking == {("Lan", "Shop site"): 1}


async def test_one_answered_and_not_on_record_yet_counts_towards_how_many_are_proposed_in_a_day(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STAFFING_PER_PROJECT_DAILY", 1)
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, _gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    agents = host.task_agents
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}
    proposed = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    await wait_status(host, commission.id, "waiting_user")

    # What the user says is put on record a moment after they said it.
    writing, written = asyncio.Event(), asyncio.Event()
    append_event = host.ledger.append_event

    async def slow(commission_id, kind, *args, **kwargs):
        if kind == "staffing":
            writing.set()
            await written.wait()
        return await append_event(commission_id, kind, *args, **kwargs)

    monkeypatch.setattr(host.ledger, "append_event", slow)
    assert await host.answer(commission.id, "no", choice="deny")
    await asyncio.wait_for(writing.wait(), 10)
    # Answered, and not on record yet: counted as asked about still, and another commission of
    # the project that proposes this moment waits for the record and is counted against it.
    assert agents._staff_asking == {("Lan", "Shop site"): 1}
    other, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the footer", dispatch_text="fix the footer", source="dispatch",
        route="task_agent", project="Shop site", lang="en",
    )
    second = asyncio.ensure_future(agents._may_staff(other, {"action": "leader", "project": "Shop site"}))
    await asyncio.sleep(0.05)
    assert not second.done()
    written.set()
    with pytest.raises(RuntimeError, match=r"as may be \(1\)"):
        await asyncio.wait_for(second, 10)
    with pytest.raises(RuntimeError):
        await proposed
    assert await _staffing(host, other.id) == [] and len(await _staffing(host, commission.id)) == 1
    assert agents._staff_asking == {} and agents._staff_proposing == set()
    release.set()
    await wait_status(host, commission.id, "done")


async def test_the_same_kind_proposed_again_while_the_first_is_put_on_record_is_put_to_the_user_once(hosts, tmp_path, monkeypatch):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    agents = host.task_agents
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}
    first = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    await wait_status(host, commission.id, "waiting_user")

    writing, written = asyncio.Event(), asyncio.Event()
    append_event = host.ledger.append_event

    async def slow(commission_id, kind, *args, **kwargs):
        if kind == "staffing":
            writing.set()
            await written.wait()
        return await append_event(commission_id, kind, *args, **kwargs)

    monkeypatch.setattr(host.ledger, "append_event", slow)
    assert await host.answer(commission.id, "yes", choice="once")
    await asyncio.wait_for(writing.wait(), 10)
    # Answered, and not on record yet: the same proposed this moment is not put to them again.
    assert agents._staff_proposing == {(commission.id, "retire")}
    again = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    await asyncio.sleep(0.05)
    assert not again.done()
    written.set()
    with pytest.raises(RuntimeError, match="proposed for this commission already"):
        await asyncio.wait_for(again, 10)
    assert "takes no more work from here on" in (await first)["message"]
    assert len(await _staffing(host, commission.id)) == 1 and agents._staff_proposing == set()
    assert (await host.ledger.agent_of(gone)).dismissed_at is not None
    release.set()
    await wait_status(host, commission.id, "done")


async def test_asked_ahead_of_the_call_the_call_is_answered_by_what_the_user_said(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}

    # A runtime that gives a call little time asks first (``_rule_on_host_tool``): the user is asked now.
    ruling = asyncio.ensure_future(host.task_agents._rule_on_host_tool(commission.id, {"tool": "more_tools", "arguments": arguments}))
    await wait_status(host, commission.id, "waiting_user")
    assert await host.answer(commission.id, "yes", choice="once")
    assert (await ruling)["allow"] is True
    # Nothing is changed by asking; the call that follows is, and asks nobody again.
    assert (await host.ledger.agent_of(gone)).dismissed_at is None
    answered = await host.task_agents._cb_staff(stays, arguments)
    assert "takes no more work from here on" in answered["message"]
    assert (await host.ledger.agent_of(gone)).dismissed_at is not None
    asked = [event for event in await host.ledger.events(commission.id) if event.type == "status" and event.payload.get("to") == "waiting_user"]
    assert len(asked) == 1 and len(await _staffing(host, commission.id)) == 1
    release.set()
    await wait_status(host, commission.id, "done")


async def test_a_call_that_comes_too_late_for_what_was_allowed_ahead_of_it_has_the_user_asked_anew(hosts, tmp_path):
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, gone, _llm = await _staffed(hosts, tmp_path, [[wait, *_report("done")]])
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    arguments = {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "its area is gone"}}
    agents = host.task_agents
    ruling = asyncio.ensure_future(agents._rule_on_host_tool(commission.id, {"tool": "more_tools", "arguments": arguments}))
    await wait_status(host, commission.id, "waiting_user")
    assert await host.answer(commission.id, "yes", choice="once")
    await ruling
    # The call does not follow in time: what was allowed holds no longer.
    detail, decision, _until = agents._staff_rulings[commission.id]
    agents._staff_rulings[commission.id] = (detail, decision, 0.0)
    call = asyncio.ensure_future(agents._cb_staff(stays, arguments))
    # Asked anew, and not refused as proposed for this commission already.
    await wait_status(host, commission.id, "waiting_user")
    assert (await host.ledger.agent_of(gone)).dismissed_at is None
    assert await host.answer(commission.id, "yes", choice="once")
    assert "takes no more work from here on" in (await call)["message"]
    assert (await host.ledger.agent_of(gone)).dismissed_at is not None
    assert [item["outcome"] for item in await _staffing(host, commission.id)] == ["allowed", "allowed"]
    release.set()
    await wait_status(host, commission.id, "done")


async def test_a_task_agent_another_one_started_and_a_copy_propose_nothing(hosts, tmp_path):
    from config.nekopower_settings import TASK_AGENT_FORK_WITHHELD_TOOLS
    from nekopower.host.task_agents.types import _CHILD_DISABLED_TOOLS

    # Without the group, by its name: what finds and reads other sessions they keep.
    assert "staff" in _CHILD_DISABLED_TOOLS and "staff" in TASK_AGENT_FORK_WITHHELD_TOOLS
    assert "more_tools" not in _CHILD_DISABLED_TOOLS and "more_tools" not in TASK_AGENT_FORK_WITHHELD_TOOLS
    host, stays, _gone, _llm = await _staffed(hosts, tmp_path, [_report("done")])
    # Called for a session that is at nothing, or by one that is no task agent's own: refused.
    with pytest.raises(RuntimeError):
        await host.task_agents._cb_staff(stays, {"tool": "retire", "arguments": {"member": "Shop site/general", "reason": "r"}})
