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

"""What the host said it would pass on to a task agent gets to it: none of it lost, none said twice, all in the order it was said.

From where the host says yes (``tell``, ``answer``, ``redirect``, a task
agent handing back) to where the agent has it, one test for each place where
that can break off, in every runtime where it can. What the agent was told is
read from the agent's side (``untold_world.py``), so these say nothing of how
the host keeps what it has still to say.

As a commission is done or fails, the host's index of what it is still to be
told is compared with the ledger it is read from (``World.read_anew``).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import outbox, scripted_runtime, scripts_by_commission, wait_status, wait_until
from tests.unit.nekopower.untold_world import ACP, BUILTIN, DSH, OUTSIDE, WORK, Turn, World, held, text_of, told_in

pytestmark = pytest.mark.integration_serial

A, B, C = "make it blue", "keep the logo", "mind the margins"
FOUND = "the old footer is in base.html"
# What it reports: of what it was handed, and of what was said to it after that.
FIXED, BLUE = "the footer is fixed", "the footer is blue now"


def as_said(heard: list[str], *said: str) -> None:
    """The agent was told all of this, as often as it is here and in this order, and nothing of it besides."""
    told = told_in(heard, *said)
    assert told == list(said), f"said {list(said)}, told {told}, last of all: {heard[-1][-400:] if heard else 'nothing'}"


def runtimes(*names: str) -> Any:
    """Once in each of these runtimes."""
    return pytest.mark.parametrize("world", names or (BUILTIN, DSH, ACP, OUTSIDE), indirect=True)


@pytest.fixture
async def world(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    name, switches = request.param if isinstance(request.param, tuple) else (request.param, {})
    made = World(name, tmp_path, monkeypatch, **switches)
    await made.open()
    yield made
    await made.aclose()


async def hands_back(world: World, commission_id: str, text: str, *, tainted: bool = False) -> None:
    """A task agent the commission started is done, and what it came to is handed on."""
    await world.host.task_agents._tell_parent(
        SimpleNamespace(parent_id=commission_id, name="agent-9", id="child", source="task_agent", session_id="", runtime=""),
        "completed", text, child_tainted=tainted,
    )


async def add(world: World, commission_id: str, *said: str) -> None:
    for text in said:
        assert await world.host.tell(commission_id, text), text


# -- it waits its turn, or is being set up ----------------------------------


@runtimes()
async def test_what_is_said_to_one_that_waits_its_turn(world: World) -> None:
    world.full()
    commission_id = await world.dispatch()
    # The same words twice are two things said.
    await add(world, commission_id, A, A, B)
    await world.host.brain.settle()
    await world.read_anew()
    world.room()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, A, B)


@runtimes()
@pytest.mark.parametrize("comes_up", [True, False], ids=["comes-up", "comes-to-nothing"])
async def test_what_is_said_as_its_session_is_set_up(world: World, comes_up: bool) -> None:
    """Said before its first message goes out; where none does, all of it is said as it is taken up again."""
    agents = world.host.task_agents
    pays, reached, go_on = agents._pay_first_request, asyncio.Event(), asyncio.Event()

    async def slowly(session: Any) -> bool:
        reached.set()
        await go_on.wait()
        return await pays(session) if comes_up else False

    world.monkeypatch.setattr(agents, "_pay_first_request", slowly)
    # (What the user hands a session itself is answered once it is under way: not waited for here.)
    handing_over = asyncio.ensure_future(world.dispatch())
    await wait_until(reached.is_set, what="its first message being about to go out")
    (commission_id,) = agents.running
    await add(world, commission_id, A, B)
    go_on.set()
    await handing_over
    if comes_up:
        await world.status(commission_id, "done")
        as_said(world.heard(), A, B)
        return
    await world.failed(commission_id)
    comes_up = True
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")


# -- it is at work -----------------------------------------------------------


@runtimes()
async def test_what_waits_behind_a_turn_that_fails(world: World) -> None:
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    if world.name != OUTSIDE:
        # (Nobody but the user says anything in a session the user began elsewhere.)
        await hands_back(world, commission_id, FOUND)
    await add(world, commission_id, B)
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), *([A, FOUND, B, "go on"] if world.name != OUTSIDE else [A, B, "go on"]))


@runtimes()
async def test_what_is_said_as_its_failure_is_written_down(world: World) -> None:
    agents = world.host.task_agents
    fails, said = agents._fail, []

    async def told_meanwhile(commission_id: str, *args: Any, **how: Any) -> Any:
        if not said:
            said.append(A)
            await add(world, commission_id, A)
        return await fails(commission_id, *args, **how)

    world.monkeypatch.setattr(agents, "_fail", told_meanwhile)
    world.script(held("fails"))
    given = world.given()
    commission_id = await world.dispatch()
    await world.at_turn(1)
    world.let_go()
    await world.failed(commission_id)
    # Not sent into the session that is about to be closed.
    assert said and [command for command, *_more in given] == ["prompt"]
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes()
async def test_what_it_took_in_an_earlier_turn_is_not_said_again(world: World) -> None:
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go_to(held(), "fails")
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")


@runtimes(DSH, ACP)
async def test_what_it_had_begun_to_act_on_is_not_said_again(world: World) -> None:
    world.script(held(), "acts")
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    await world.at_turn(2)
    await world.failed(commission_id)
    world.acted = True
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes()
async def test_what_its_runtime_turned_away_is_said_as_it_is_taken_up_again(world: World) -> None:
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    refused = world.refuses_next()
    await add(world, commission_id, A, B)
    await wait_until(refused, what="the first being turned away")
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")


@runtimes()
@pytest.mark.parametrize("reports", [False, True], ids=["its-last-words", "a-report"])
async def test_what_its_runtime_turned_away_is_said_before_it_is_done(world: World, reports: bool) -> None:
    """And the user is told once that it is done, with that in it; what it reported before it heard of that is told with it."""
    if world.name == OUTSIDE and reports:
        pytest.skip("a session the user began elsewhere is offered no tool to report with")
    world.script(*([held("reports", says=FIXED), Turn("reports", says=BLUE)] if reports else [held()]))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    world.let_go()
    done = await world.status(commission_id, "done")
    as_said(world.heard(), A)
    if reports:
        (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
        assert told_in([told], FIXED, BLUE) == [FIXED, BLUE] and BLUE in done.result_summary
        # And a page is shown the first as a step on the way.
        reported = [event.payload["status"] for event in await world.host.ledger.events(commission_id) if event.type == "report"]
        assert reported == ["progress", "ready"]


@runtimes(BUILTIN, DSH, ACP)
async def test_what_its_runtime_turned_away_twice_is_shown_as_not_said_where_it_is_done_all_the_same(world: World) -> None:
    """The only thing the user said, and was told would be passed on, that nobody is told for all that: it is on record, for a page to say so."""
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    refused = world.refuses_next(times=2)
    await add(world, commission_id, A)
    # (Once at once, and once more as its run is over.)
    world.let_go()
    await world.status(commission_id, "done")
    assert refused() and told_in(world.heard(), A) == []
    assert await world.unsaid(commission_id) == [A]
    assert await _rows(world, commission_id, "text", "state", "refused") == [(A, "void", 2)]


async def _rows(world: World, commission_id: str, *columns: str) -> list[tuple[Any, ...]]:
    """What the ledger has of all that was to be said to a commission."""
    return await world.host.ledger.run(lambda conn: [
        tuple(row) for row in conn.execute(f"SELECT {', '.join(columns)} FROM to_tell WHERE commission_id = ? ORDER BY id", (commission_id,))
    ])


@runtimes(BUILTIN)
async def test_a_second_report_in_the_same_words_does_not_take_the_place_of_the_first(world: World) -> None:
    agents, ends = world.host.task_agents, []
    collects = agents._collect_report_media_artifacts

    async def collected(commission: Any, *, text: str, explicit_paths: Any, **more: Any) -> Any:
        ends.append((text, list(explicit_paths)))
        return await collects(commission, text=text, explicit_paths=explicit_paths, **more)

    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    (session,) = agents._sessions.values()
    world.monkeypatch.setattr(agents, "_more_to_say", lambda _session: True)
    first = {"type": "report", "status": "ready", "summary": FIXED, "details": "in base.html", "artifacts": ["a.png"], "given": 1}
    assert (await agents._as_it_goes_on(session, first))["status"] == "progress"
    world.monkeypatch.undo()
    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", collected)
    await agents._on_report(session, {"type": "report", "status": "ready", "summary": FIXED, "artifacts": ["b.png"], "given": 1})
    assert ends == [(f"{FIXED}\nin base.html\n\n{FIXED}", ["a.png", "b.png"])]
    assert (await world.status(commission_id, "done")).result_summary


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("reports", [True, False], ids=["a-report", "its-last-words"])
async def test_what_is_said_as_it_reports_that_it_is_done_is_in_what_the_user_is_told(world: World, reports: bool) -> None:
    """In its runtime by then, and not looked at by the agent: told once, of all of it, whichever way it ends that."""
    agents = world.host.task_agents
    acts, said = agents._on_report, []

    async def told_first(session: Any, event: dict[str, Any]) -> None:
        if not said and event.get("status") == "ready":
            said.append(A)
            await add(world, session.commission_id, A)
        await acts(session, event)

    world.monkeypatch.setattr(agents, "_on_report", told_first)
    world.script(Turn("reports", says=FIXED), Turn("reports" if reports else "works", says=BLUE))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told_in([told], FIXED, BLUE) == [FIXED, BLUE]


@runtimes(BUILTIN)
async def test_what_somebody_else_said_meanwhile_was_passed_on(world: World) -> None:
    """It got stuck as something was said to it, and was taken up again with that for the next thing said: whoever said the first is not told otherwise."""
    agents, ledger = world.host.task_agents, world.host.ledger
    puts_down, looks, others = ledger.to_tell_add, agents._can_be_taken_up, []

    async def once_it_is_stuck(of: str, kind: str, text: str, **more: Any) -> Any:
        if text == A:
            world.let_go()
            await wait_status(world.host, of, "failed", timeout=30)
            await world.released()
        return await puts_down(of, kind, text, **more)

    async def as_another_comes_by(*args: Any) -> bool:
        if not others:
            others.append(B)
            world.script(held())
            await add(world, commission_id, B)
            await world.at_turn(2)
        return await looks(*args)

    world.monkeypatch.setattr(ledger, "to_tell_add", once_it_is_stuck)
    world.monkeypatch.setattr(agents, "_can_be_taken_up", as_another_comes_by)
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    assert await world.host.tell(commission_id, A)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, B)


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("first", ["in-its-queue", "on-its-way"])
async def test_each_of_what_it_reported_is_told_once_whoever_kept_it(world: World, first: str) -> None:
    """One is reported with something in its queue (a driver keeps that), one with something on its way to it (the host does), and then the last."""
    agents, last = world.host.task_agents, "the logo is where it was"
    acts, said, one = agents._on_report, [], BLUE if first == "in-its-queue" else FIXED

    async def told_first(session: Any, event: dict[str, Any]) -> None:
        if not said and event.get("status") == "ready" and one in event["summary"]:
            said.append(1)
            await add(world, session.commission_id, B if first == "in-its-queue" else A)
        await acts(session, event)

    world.monkeypatch.setattr(agents, "_on_report", told_first)
    turns = [Turn("reports", says=FIXED), Turn("reports", says=BLUE), Turn("reports", says=last)]
    at = 0 if first == "in-its-queue" else 1
    turns[at] = held("reports", says=str(turns[at].says))
    world.script(*turns)
    commission_id = await world.dispatch()
    await world.at_turn(at + 1)
    await add(world, commission_id, A if first == "in-its-queue" else B)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, B)
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told_in([told], FIXED, BLUE, last) == [FIXED, BLUE, last]


@runtimes(BUILTIN, DSH, ACP)
async def test_what_it_reported_done_is_told_where_what_was_said_then_comes_to_nothing(world: World) -> None:
    """It fails at what the user added as it reported: they are told of that, and of what is done, with what came of it."""
    agents, said, ends = world.host.task_agents, [], []
    acts, collects = agents._on_report, agents._collect_report_media_artifacts

    async def told_first(session: Any, event: dict[str, Any]) -> None:
        if not said:
            said.append(A)
            await add(world, session.commission_id, A)
            event = {**event, "artifacts": ["footer.png"]}
        await acts(session, event)

    async def collected(commission: Any, *, explicit_paths: Any, **more: Any) -> Any:
        ends.append(list(explicit_paths))
        return await collects(commission, explicit_paths=explicit_paths, **more)

    world.monkeypatch.setattr(agents, "_on_report", told_first)
    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", collected)
    world.script(Turn("reports", says=FIXED), "fails")
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told.startswith(FIXED) and "stopped on an error" in told
    assert ends == [["footer.png"]]


async def _has_reported(world: World, commission_id: str) -> Any:
    """Its session reported that it is done as more was to be said to it, which the host keeps; returns the session."""
    session = world.host.task_agents._sessions[commission_id]
    await world.host.task_agents._reported_too_soon(
        session, {"status": "ready", "summary": FIXED, "details": None, "delivery": "passive", "artifacts": ["footer.png"]}
    )
    return session




@pytest.fixture
def shown(monkeypatch: Any) -> list[str]:
    from nekopower.host.task_agents import TaskAgentManager

    files: list[str] = []
    collects = TaskAgentManager._collect_report_media_artifacts

    async def collected(self: Any, commission: Any, *, explicit_paths: Any, **more: Any) -> Any:
        files[:] = list(explicit_paths)
        return await collects(self, commission, explicit_paths=explicit_paths, **more)

    monkeypatch.setattr(TaskAgentManager, "_collect_report_media_artifacts", collected)
    return files


@runtimes()
async def test_what_a_commission_is_taken_up_again_for_is_taken_back(world: World) -> None:
    """With nothing left to go on with, it stands as it did; and with what is said after that, or besides, it goes on without it."""
    world.script("fails")
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    world.full()
    await add(world, commission_id, A)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    (seq,) = [event.seq for event in await world.host.ledger.events(commission_id) if event.type == "told"]
    assert await world.host.take_back(commission_id, seq)
    world.script()
    world.room()
    await world.host.task_agents.settle()
    assert (await world.host.ledger.get(commission_id)).status == "failed" and not world.host.task_agents.queued
    await world.read_anew()
    world.full()
    await add(world, commission_id, A, B)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place again")
    (seq, _other) = [event.seq for event in await world.host.ledger.events(commission_id) if event.type == "told"]
    assert await world.host.take_back(commission_id, seq)
    world.room()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B) == [B]


@runtimes()
@pytest.mark.parametrize("written", [True, False], ids=["written", "not-written"])
async def test_what_the_user_takes_back_before_it_began_is_not_said_but_is_where_that_cannot_be_written(world: World, written: bool) -> None:
    """It begins while that is written, and reads anew what is to be said: not said, or to the session it began in then, and once."""
    ledger = world.host.ledger
    takes_back = ledger.take_back_said
    world.full()
    commission_id = await world.dispatch()
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    await add(world, commission_id, A, B, C)
    first, second, third = [event.seq for event in await ledger.events(commission_id) if event.type == "told"]
    assert await world.host.take_back(commission_id, first)

    async def begins_first(*args: Any) -> bool:
        world.room()
        await world.at_turn(1)
        if written:
            return await takes_back(*args)
        raise OSError("the disk is full")

    world.monkeypatch.setattr(ledger, "take_back_said", begins_first)
    world.script(held())
    if written:
        assert await world.host.take_back(commission_id, second)
    else:
        # (It waits behind what its task agent is at now, and is to be had back from there: ``test_take_back_while_busy.py``.)
        with pytest.raises(OSError):
            await world.host.take_back(commission_id, second)
    # What it began with is not.
    assert not await world.host.take_back(commission_id, third)
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B, C) == ([C] if written else [C, B])


@runtimes(BUILTIN, DSH, ACP)
async def test_what_it_was_at_as_it_reported_done_is_not_shown_as_not_told(world: World) -> None:
    """An agent of a kind of its own says that it has a text only once it answered the turn, which is after it reported in it."""
    world.script(held(), Turn("reports", says=FIXED))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)
    assert await world.unsaid(commission_id) == []
    assert [state for (state,) in await _rows(world, commission_id, "state")] in (["taken"], ["acted"])


@runtimes(ACP)
async def test_what_was_said_while_its_report_waited_for_the_user_is_not_taken_for_done(world: World, monkeypatch) -> None:
    """They are asked whether it may go through (a pull request). Such a call goes on without the turn it was made in, which ends; it is at what they said since."""
    monkeypatch.setattr("config.nekopower_settings.ACP_TOOL_CALL_SECONDS", 0.2)
    world.script(Turn("reports", says=FIXED), held("reports", says=BLUE))
    asked, allowed, looks = asyncio.Event(), asyncio.Event(), world.host.task_agents._agents_still_at_work

    async def once_allowed(session_id: str, payload: dict[str, Any]) -> None:
        if payload.get("summary") == FIXED:
            asked.set()
            await allowed.wait()
        await looks(session_id, payload)

    monkeypatch.setattr(world.host.task_agents, "_agents_still_at_work", once_allowed)
    commission_id = await world.dispatch()
    await asyncio.wait_for(asked.wait(), 20)
    await add(world, commission_id, A)
    await world.at_turn(2)
    allowed.set()
    await wait_until(lambda: commission_id in world.host.task_agents._reported, what="its report being kept back")
    assert (await world.host.ledger.get(commission_id)).status == "working"
    assert await _rows(world, commission_id, "state") == [("waiting",)]
    world.let_go()
    await world.status(commission_id, "done")
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told_in([told], FIXED, BLUE) == [FIXED, BLUE] and await world.unsaid(commission_id) == []


@runtimes(BUILTIN)
async def test_what_it_reports_once_its_commission_failed_waits_for_that_to_go_on(world: World) -> None:
    """The next host says of what failed as the last one was shut down that it was not finished; this failed of something else."""
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session = world.host.task_agents._sessions[commission_id]
    await world.host.task_agents.interrupt(commission_id, "its runtime is started again")
    await world.host.task_agents._reported_too_soon(session, {"status": "ready", "summary": FIXED})
    await world.released()
    before = len(await outbox(world.host, "task_result"))
    await world.went_away(cleanly=True)
    await world.open()
    assert len(await outbox(world.host, "task_result")) == before
    await world.goes_on(commission_id)
    told = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert [FIXED in text for text in told] == [False] * before + [True]


# Each way a run ends after a report the host kept back (design 02, 10.1): all of that is told with how the commission ends.


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("goes", ["its-session-closed", "the-host-gone", "the-host-cut-off"])
async def test_what_it_reported_done_is_told_with_its_end_in_another_session(world: World, shown: list[str], goes: str) -> None:
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    session = await _has_reported(world, commission_id)
    if goes == "its-session-closed":
        # (As a runtime closes one that is idle for long, and not in the middle of its run.)
        await world.at_rest(commission_id)
        await world.host.task_agents._runtime_of(session).close(session.session_id)
        await world.released()
        world.script()
        assert await world.host.answer(commission_id, A)
    else:
        await world.went_away(cleanly=goes == "the-host-gone")
        await world.open()
        assert (await world.host.ledger.get(commission_id)).status == "failed"
        # The user is told of it with that it was not finished, should they leave it at that; and is once.
        (row,) = await outbox(world.host, "task_result")
        assert row.payload["summary"].startswith(FIXED) and row.payload["summary"] != FIXED and row.payload["ui_notice"]["prefix_text"] == FIXED
        # (Cut to its length there. Whole, it is with the commission.)
        assert (await world.host.ledger.get_commission_archive(commission_id)).full_result == FIXED
        await world.went_away(cleanly=True)
        await world.open()
        assert len(await outbox(world.host, "task_result")) == 1
        if goes == "the-host-gone":
            await world.goes_on(commission_id)
        else:
            # It reports once more with more to be said to it: that is told, and not what was.
            world.script(held())
            assert await world.host.tell(commission_id, "go on")
            await wait_until(lambda: any(each.ready for each in world.host.task_agents._sessions.values()), what="it going on")
            await world.host.task_agents._reported_too_soon(
                world.host.task_agents._sessions[commission_id], {"status": "ready", "summary": BLUE},
            )
            world.let_go()
            await world.status(commission_id, "done")
            (last,) = [row.payload["text"] for row in (await outbox(world.host, "task_result"))[1:]]
            assert told_in([last], FIXED, BLUE) == [BLUE]
            assert BLUE in (await world.host.ledger.get_commission_archive(commission_id)).full_result
    await world.status(commission_id, "done")
    (row,) = [row for row in await outbox(world.host, "task_result") if FIXED in row.payload["text"]]
    assert row.payload["text"].startswith(FIXED) and row.payload["delivery_mode"] == "passive" and shown == ["footer.png"]
    # However it was told, all of it is kept with what came of the commission.
    assert (await world.host.ledger.get_commission_archive(commission_id)).full_result.startswith(FIXED)
    assert (await world.host.ledger.get(commission_id)).result_summary.startswith(FIXED)
    # Once: it is told by then.
    assert (await world.host.ledger.get(commission_id)).reported == "" and world.host.task_agents._reported == {}


@runtimes(BUILTIN)
async def test_what_it_reports_as_its_end_is_put_together_is_told_too(world: World, shown: list[str]) -> None:
    """The files are gathered then, which takes a while."""
    agents = world.host.task_agents
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session, collects = await _has_reported(world, commission_id), agents._collect_report_media_artifacts
    once: list[int] = []

    async def reports_meanwhile(*args: Any, **more: Any) -> Any:
        if not once:
            once.append(1)
            await agents._reported_too_soon(session, {"status": "ready", "summary": BLUE, "artifacts": ["blue.png"]})
        return await collects(*args, **more)

    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", reports_meanwhile)
    await agents.interrupt(commission_id, "its runtime is started again")
    (row,) = await outbox(world.host, "task_result")
    assert told_in([row.payload["summary"]], FIXED, BLUE) == [FIXED, BLUE] and shown == ["footer.png", "blue.png"]
    assert (await world.host.ledger.get(commission_id)).reported == "" and agents._reported == {}


@runtimes(BUILTIN)
@pytest.mark.parametrize("ends", ["refused-too-often", "interrupted", "stopped"])
async def test_what_it_reported_done_is_told_where_the_host_ends_it_but_not_where_the_user_does(world: World, shown: list[str], ends: str) -> None:
    agents = world.host.task_agents
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session = await _has_reported(world, commission_id)
    if ends == "stopped":
        await world.host.abort(commission_id)
        await world.status(commission_id, "cancelled")
        await wait_until(lambda: not agents._reported, what="it being forgotten")
        assert [row for row in await outbox(world.host, "task_result") if FIXED in str(row.payload)] == []
        return
    if ends == "refused-too-often":
        assert await agents._stuck_over_refusals(session, 3, None) == {"stop": True}
    else:
        await agents.interrupt(commission_id, "its runtime is started again")
    (row,) = await outbox(world.host, "task_result")
    assert row.payload["text"].startswith(FIXED) and row.payload["text"] != FIXED and shown == ["footer.png"]
    # On the screen as well, ahead of why it stopped, and in what others read of it.
    assert row.payload["ui_notice"]["prefix_text"] == FIXED
    assert (await world.host.ledger.get(commission_id)).result_summary.startswith(FIXED)


@runtimes(BUILTIN)
async def test_why_it_stopped_is_told_however_much_it_reported_before(world: World) -> None:
    """What was done and why it stopped are both in each thing that is made of it, and none is longer than it may be."""
    from config import TASK_LARGE_DETAIL_MAX_TOKENS, TASK_SUMMARY_MAX_TOKENS
    from config.nekopower_settings import TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS, TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
    from utils.tokenize import count_tokens

    agents = world.host.task_agents
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session = agents._sessions[commission_id]
    much = " ".join(f"page {number} is done" for number in range(TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS))
    await agents._reported_too_soon(session, {"status": "ready", "summary": FIXED, "details": much})
    await agents.interrupt(commission_id, "its runtime is started again")
    (row,) = await outbox(world.host, "task_result")
    told, summary = row.payload, (await world.host.ledger.get(commission_id)).result_summary
    for part, limit in (
        (told["summary"], TASK_SUMMARY_MAX_TOKENS), (told["text"], TASK_SUMMARY_MAX_TOKENS), (told["detail"], TASK_LARGE_DETAIL_MAX_TOKENS),
        (told["spoken_brief"], TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS), (summary, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS),
    ):
        # (Said once, and last: why it stopped begins a paragraph of its own.)
        done, why = part.split("\n\n", 1)
        assert done.startswith(FIXED) and "page 0 is done" in done and "page" not in why and len(why) > 40
        assert count_tokens(part) <= limit + 1


@runtimes(BUILTIN)
async def test_whoever_waits_to_hear_of_a_turn_is_told_what_it_reported_before_it_ended_with_nothing_said(world: World) -> None:
    from nekopower.host.task_agents.untold import Given
    from nekopower.host.tree_work import _Done

    agents, heard = world.host.task_agents, []
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session = await _has_reported(world, commission_id)
    world.monkeypatch.setattr(agents, "_told", lambda said, _commission: heard.append(said) or (said, "done"))
    # What it changed in its worktree is being landed; the note that brought the turn asked to hear of it.
    agents._dones[commission_id] = _Done(text="", reason="", delivery=None, sent=session.sent, reported=agents._reported[commission_id])
    given = Given(99)
    given.took = [7]
    await agents._turn_over(session, "", only=given)
    assert heard and set(heard) == {FIXED}
    # It reported once more while that is landed: what is being landed is not the last of it.
    agents._dones[commission_id].text = "the first of it"
    await agents._reported_too_soon(session, {"status": "ready", "summary": BLUE})
    heard.clear()
    given.took = [7]
    await agents._turn_over(session, "", only=given)
    assert heard and set(heard) == {f"{FIXED}\n\n{BLUE}"}
    agents._dones.pop(commission_id)
    # And its card says what was done, though it ends with nothing said.
    world.let_go()
    await agents._end(commission_id, "done", reason="the run completed", text="")
    (row,) = await outbox(world.host, "task_result")
    assert row.payload["outcome_brief"] and row.payload["outcome_brief"] in FIXED


@runtimes(BUILTIN)
@pytest.mark.parametrize("ends", ["", "works", "reports"], ids=["at-work", "its-run-over", "it-reports"])
async def test_what_a_task_agent_handed_back_is_said_however_long_it_cannot_be_put_down(world: World, ends: str) -> None:
    """It hands it back once: nobody else comes by with it, and the one it is for is not over without it."""
    agents, ledger, failed, broken = world.host.task_agents, world.host.ledger, [], [1]
    adds = ledger.to_tell_add

    async def not_yet(of: str, kind: str, *args: Any, **more: Any) -> Any:
        if kind == "child" and (broken or len(failed) < 5):
            failed.append(1)
            raise OSError("the disk is full")
        return await adds(of, kind, *args, **more)

    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01,))
    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.05)
    world.monkeypatch.setattr(ledger, "to_tell_add", not_yet)
    world.script(held(ends or "works", says=FIXED))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await hands_back(world, commission_id, FOUND)
    if ends:
        world.let_go()
        (session,) = agents._sessions.values()
        await wait_until(lambda: session.held_end is not None, what="its run being over")
        assert (await ledger.get(commission_id)).status == "working"
        # (What it reported came to the host, which keeps it until the rest is done.)
        assert [kept["summary"] for kept in agents._reported.values()] == ([FIXED] if ends == "reports" else [])
    broken.clear()
    await wait_until(lambda: agents._untold.of(commission_id) or len(failed) >= 5 and not agents._results_to_come, what="it being put down after all")
    if not ends:
        world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), FOUND)


@runtimes(BUILTIN)
@pytest.mark.parametrize("answered", [False, True], ids=["asks-still", "answered-meanwhile"])
async def test_what_was_handed_back_says_that_it_is_no_answer_only_to_one_that_waits_for_one(world: World, answered: bool) -> None:
    from config.prompts.prompts_nekopower_sessions import NOT_THE_USERS_ANSWER

    agents, ledger, broken = world.host.task_agents, world.host.ledger, [1]
    adds = ledger.to_tell_add

    async def not_yet(of: str, kind: str, *args: Any, **more: Any) -> Any:
        if kind == "child" and broken:
            raise OSError("the disk is full")
        return await adds(of, kind, *args, **more)

    for name, value in (("REST_LOOK_RETRY_DELAYS", (0.01,)), ("OUTBOX_RETRY_BASE_SECONDS", 0.01), ("OUTBOX_RETRY_MAX_SECONDS", 0.05)):
        world.monkeypatch.setattr(f"config.nekopower_settings.{name}", value)
    world.monkeypatch.setattr(ledger, "to_tell_add", not_yet)
    world.script("asks", held())
    commission_id = await world.dispatch()
    await world.at_rest(commission_id)
    await world.status(commission_id, "waiting_user")
    await hands_back(world, commission_id, FOUND)
    if answered:
        assert await world.host.answer(commission_id, A)
        await world.at_turn(2)
    broken.clear()
    await wait_until(lambda: not agents._results_to_come, what="it being put down after all")
    world.let_go()
    if not answered:
        await wait_until(lambda: told_in(world.heard(), FOUND), what="it being said")
        await world.at_rest(commission_id)
        assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    (told,) = [text for text in world.heard() if FOUND in text]
    assert (NOT_THE_USERS_ANSWER.strip() in told) is not answered


@runtimes(BUILTIN)
async def test_an_answer_is_put_on_record_by_the_next_where_the_first_that_came_by_could_not(world: World) -> None:
    from nekopower.host.task_agents.untold import Word

    agents, ledger = world.host.task_agents, world.host.ledger
    notes, first, go_on = ledger.to_tell_noted, [], asyncio.Event()

    async def fails_late(*args: Any) -> int:
        if not first:
            first.append(1)
            await go_on.wait()
            raise OSError("the disk is full")
        return await notes(*args)

    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    row = await ledger.to_tell_answer(commission_id, (await ledger.get(commission_id)).question()["id"], A)
    word = Word.of(row)
    world.monkeypatch.setattr(ledger, "to_tell_noted", fails_late)
    at_once = asyncio.ensure_future(agents._note_answered(word))
    await wait_until(lambda: first, what="the first being at it")
    await agents._note_answered(word)
    go_on.set()
    with pytest.raises(OSError):
        await at_once
    assert word.noted and [event.payload["text"] for event in await ledger.events(commission_id) if event.type == "answered"] == [A]


@runtimes(BUILTIN)
async def test_what_it_reported_done_is_told_where_it_may_use_no_more(world: World) -> None:
    agents = world.host.task_agents
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    session = await _has_reported(world, commission_id)
    session.wind_up_left = 0
    assert await agents._wind_up_step(session) == {"stop": True}
    await world.status(commission_id, "blocked")
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told.startswith(FIXED) and told != FIXED


@runtimes()
@pytest.mark.parametrize("when", ["as-its-end-is-looked-at", "as-it-is-written-down", "as-that-cannot-be-written"])
async def test_what_is_said_as_it_is_put_down_as_done(world: World, when: str) -> None:
    """Whoever said it is told that it is passed on, and then it is before the commission is done; or that it is not.

    Not that it is not where the commission is at work after all, its end
    not to be written this moment; nor are they left waiting for that.
    """
    agents, answers, held_up = world.host.task_agents, [], []
    ends, writes, waits = agents._act_on_end, agents._reporter.transition, agents._landing_end_written

    async def tell() -> None:
        answers.append(await world.host.tell(commission_id, A))

    async def looked_at(session: Any, event: dict[str, Any]) -> None:
        if when == "as-its-end-is-looked-at" and not saying:
            saying.append(asyncio.ensure_future(tell()))
            await wait_until(lambda: answers, what="it being answered")
        await ends(session, event)

    async def written(of: str, status: str, **values: Any) -> Any:
        if when != "as-its-end-is-looked-at" and status == "done" and not saying:
            saying.append(asyncio.ensure_future(tell()))
            await wait_until(lambda: held_up, what="whoever says it being held up by that")
        if when == "as-that-cannot-be-written" and status == "done" and not answers:
            # (It is tried again soon: not to be written until they are answered.)
            raise OSError("the disk is full")
        return await writes(of, status, **values)

    async def waited(of: str) -> None:
        held_up.append(of)
        await waits(of)

    saying: list[Any] = []
    world.monkeypatch.setattr(agents, "_act_on_end", looked_at)
    world.monkeypatch.setattr(agents._reporter, "transition", written)
    world.monkeypatch.setattr(agents, "_landing_end_written", waited)
    world.script(held())
    commission_id = await world.dispatch()
    world.let_go()
    await world.status(commission_id, "done")
    await asyncio.gather(*saying)
    assert answers == [when != "as-it-is-written-down"]
    assert told_in(world.heard(), A) == ([A] if answers[0] else [])


# -- it waits for the user ---------------------------------------------------


@runtimes(BUILTIN, DSH, ACP)
async def test_what_waits_behind_a_question_comes_after_its_answer(world: World) -> None:
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    # What another task agent says is no answer: it waits for that.
    assert await world.host.task_agents.tell(commission_id, C, human=False)
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


async def _asks_with_that_unheard(world: World, *said: str, when: str = "before") -> str:
    """One that was told this (``when``: as it was at work, or as it had asked and the host did not know yet) and stands at a question now."""
    agents = world.host.task_agents
    handles, told = agents._handle, []

    async def as_it_asks(event: dict[str, Any]) -> None:
        if event.get("type") == "report" and not told:
            told.append(1)
            await add(world, commission_id, *said)
        await handles(event)

    world.script(held("asks"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    if when == "before":
        await add(world, commission_id, *said)
        await wait_until(lambda: [len(of.given) for of in agents._sessions.values()] == [1 + len(said)], what="its runtime having it")
    else:
        world.monkeypatch.setattr(agents, "_handle", as_it_asks)
    world.let_go_to()
    await world.status(commission_id, "waiting_user")
    await world.at_rest(commission_id)
    # Its question open, it does not go to work with that: what needs the user's word then would be refused.
    assert (world.turns(), (await world.host.ledger.get(commission_id)).status) == (1, "waiting_user")
    return commission_id


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("when", ["before", "as-it-asks"])
async def test_what_it_had_not_heard_as_it_asked_goes_with_the_answer(world: World, when: str) -> None:
    """In one message, in the order it was said; and nobody answers the question for the user, or takes it back."""
    commission_id = await _asks_with_that_unheard(world, A, B, when=when)
    given = world.given()
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    assert given == [("prompt", f"{A}\n\n{B}\n\n{C}", True, False)] and world.turns() == 2
    as_said(world.heard(), A, B, C)
    assert not [event for event in await world.host.ledger.events(commission_id) if event.type == "question_withdrawn"]


@runtimes(BUILTIN, DSH, ACP)
async def test_what_it_had_not_heard_as_it_asked_goes_with_the_answer_where_its_session_was_closed_meanwhile(world: World) -> None:
    commission_id = await _asks_with_that_unheard(world, A)
    (session,) = world.host.task_agents._sessions.values()
    await world.host.task_agents._runtime_of(session).close(session.session_id)
    await world.released()
    given = world.given()
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    assert [text for _command, text, *_more in given] == [f"{A}\n\n{C}"]
    as_said(world.heard(), A, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_that_was_on_its_way_to_a_session_that_closed_is_not_held_against_the_next(world: World) -> None:
    """The runtime closed the session, being idle for long, and turned the answer away: heard of only once the next session is there."""
    commission_id = await _asks_with_that_unheard(world, A)
    agents = world.host.task_agents
    (session,) = agents._sessions.values()
    await agents._runtime_of(session).close(session.session_id)
    await world.released()
    world.script(held())
    assert await world.host.answer(commission_id, C)
    await world.at_turn(2)
    agents._on_runtime_event({
        "type": "error", "session_id": session.session_id, "seq": 0, "command": "prompt", "message": "unknown session", "serial": 3,
    })
    await agents.settle()
    assert (await world.host.ledger.get(commission_id)).status == "working"
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_a_task_agent_hands_back_while_it_asks_brings_nothing_the_user_said(world: World) -> None:
    """It gets a turn by that, as it always did; what the user said waits for their answer all the same."""
    commission_id = await _asks_with_that_unheard(world, A)
    await hands_back(world, commission_id, FOUND)
    await wait_until(lambda: told_in(world.heard(), FOUND), what="it hearing of that")
    await wait_until(lambda: [of.run_ended for of in world.host.task_agents._sessions.values()] == [True], what="that turn being over")
    assert told_in(world.heard(), A) == [] and (await world.host.ledger.get(commission_id)).status == "waiting_user"
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    as_said(world.heard(), FOUND, A, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_one_that_asks_goes_no_further_until_that_is_on_record_however_long_it_takes(world: World) -> None:
    from nekopower.host.task_agents import TaskAgentManager

    ledger, go_on, reached = world.host.ledger, asyncio.Event(), asyncio.Event()
    moves = ledger.transition

    async def slowly(of: str, status: str, **values: Any) -> Any:
        if status == "waiting_user":
            reached.set()
            await go_on.wait()
        return await moves(of, status, **values)

    # (What else waits for the host to have caught up gives that up after a moment.)
    world.monkeypatch.setattr(TaskAgentManager._caught_up, "__defaults__", (0.01,))
    world.monkeypatch.setattr(ledger, "transition", slowly)
    world.script(held("asks"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go_to()
    await wait_until(reached.is_set, timeout=30, what="its question being put on record")
    await asyncio.sleep(0.3)
    assert world.turns() == 1
    go_on.set()
    await world.status(commission_id, "waiting_user")
    await world.at_rest(commission_id)
    assert world.turns() == 1 and await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("closed", [False, True], ids=["open", "session-closed"])
async def test_a_time_that_came_before_it_asked_is_told_once_the_user_answered(world: World, closed: bool) -> None:
    """It waited behind what the task agent was at, and is pending again: handed over anew, and once."""
    ledger, agents = world.host.ledger, world.host.task_agents
    world.monkeypatch.setattr("config.nekopower_settings.WAKE_HELD_RETRY_SECONDS", 0.05)
    world.script(held("asks"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    wake, _refusal = await ledger.wake_add(
        session_id=(await ledger.get(commission_id)).session_id, commission_id=commission_id, note=FOUND, due_at=ledger._clock(),
        pending_max=5, daily_max=5,
    )
    (session,) = agents._sessions.values()
    await wait_until(lambda: any(given.wakes for given in session.given), timeout=30, what="its runtime having it")
    world.let_go_to(held())
    await world.status(commission_id, "waiting_user")
    await world.at_rest(commission_id)
    if closed:
        await agents._runtime_of(session).close(session.session_id)
        await world.released()
    assert [each.id for each in await ledger.wakes_pending(commission_id=commission_id)] == [wake.id]
    # (Long enough for it to be looked at again a few times.)
    await asyncio.sleep(0.3)
    assert (world.turns(), (await ledger.get(commission_id)).status) == (1, "waiting_user")
    assert await world.host.answer(commission_id, C)
    await world.at_turn(2)

    async def handed_over() -> bool:
        return not await ledger.wakes_pending(commission_id=commission_id)

    await wait_until(handed_over, timeout=30, what="it being handed over")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), C, FOUND)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_a_task_agent_handed_back_before_it_asked_is_left_with_it(world: World) -> None:
    """It hears that next, without it being sent once more, and may find that it needs no answer; not what the user said."""
    given = world.given()
    world.script(held("asks"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    await hands_back(world, commission_id, FOUND)
    world.let_go_to(held())
    await world.at_turn(2)
    await world.status(commission_id, "waiting_user")
    assert [command for command, text, *_more in given if FOUND in text] == ["steer"]
    assert told_in(world.heard(), A, FOUND) == [FOUND]
    world.let_go()
    await wait_until(lambda: [of.run_ended for of in world.host.task_agents._sessions.values()] == [True], what="that turn being over")
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    as_said(world.heard(), FOUND, A, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_is_handed_back_as_an_answer_is_put_down_does_not_get_in_its_way(world: World) -> None:
    """Begun by that, a run would have the answer refused, and the commission fail."""
    commission_id = await _asks_with_that_unheard(world, A)
    agents = world.host.task_agents
    notes = agents._note_answered

    async def meanwhile(*args: Any, **more: Any) -> None:
        await notes(*args, **more)
        await hands_back(world, commission_id, FOUND)

    world.monkeypatch.setattr(agents, "_note_answered", meanwhile)
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C, FOUND)


@runtimes(DSH, ACP)
async def test_what_waits_for_the_answer_does_not_keep_one_going_that_gets_nowhere(world: World) -> None:
    """It went on by itself with its question open, and was refused time and again: nobody said how it is to go on."""
    commission_id = await _asks_with_that_unheard(world, A)
    agents = world.host.task_agents
    (session,) = agents._sessions.values()
    assert "allow" not in await agents._stuck_over_refusals(session, 3, session.sent)
    await world.status(commission_id, "blocked")
    await world.released()
    assert await world.unsaid(commission_id) == [A]
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes(BUILTIN, DSH, ACP)
async def test_a_question_is_put_though_what_it_did_not_hear_cannot_be_asked_back(world: World) -> None:
    """It hears that by itself then, as it would have; and the answer after it."""
    from nekopower.acp.driver import AcpRuntime
    from nekopower.runtime.core import InProcessRuntime

    async def fails(*_args: Any) -> None:
        raise OSError("the pipe is gone")

    world.monkeypatch.setattr(InProcessRuntime if world.name == BUILTIN else AcpRuntime, "withdraw", fails)
    world.script(held("asks"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_to_one_whose_session_was_closed_as_it_waited(world: World) -> None:
    world.script("asks")
    commission_id = await world.dispatch()
    await world.at_rest(commission_id)
    await world.status(commission_id, "waiting_user")
    (session,) = world.host.task_agents._sessions.values()
    # As a runtime closes one that is idle for long.
    await world.host.task_agents._runtime_of(session).close(session.session_id)
    await world.released()
    assert await world.host.task_agents.tell(commission_id, C, human=False)
    await world.read_anew()
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


@runtimes(BUILTIN)
async def test_an_answer_the_tool_that_asked_was_given_is_not_said_again(world: World) -> None:
    world.script("asks_with_a_tool", "fails")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    # One question takes one answer.
    assert not await world.host.answer(commission_id, B)
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), "go on")
    assert told_in(world.heard(), A) == []
    (model,) = world.models.values()
    assert A in str([message for message in model.requests[-1] if message["role"] == "tool"])


async def _asked_with_a_tool(world: World, *then: Any) -> tuple[str, Any]:
    """``(commission, session)`` that stands at a question a tool put."""
    world.script("asks_with_a_tool", *then)
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    (session,) = world.host.task_agents._sessions.values()
    return commission_id, session


# What may go wrong on each step an answer takes to the tool that asked (design 02, 10.1): it is put on record; given to the
# tool, the commission at work again; on its way there; and there once that call is over.


@runtimes(BUILTIN)
async def test_an_answer_that_cannot_be_put_on_record_is_not_taken_for_given(world: World) -> None:
    ledger = world.host.ledger
    puts, failed = ledger.to_tell_answer, []

    async def not_once(*args: Any, **more: Any) -> Any:
        if not failed:
            failed.append(1)
            raise OSError("the disk is full")
        return await puts(*args, **more)

    world.monkeypatch.setattr(ledger, "to_tell_answer", not_once)
    commission_id, _session = await _asked_with_a_tool(world)
    with pytest.raises(OSError):
        await world.host.answer(commission_id, A)
    # Whoever said it knows, and says it again: the question is open yet.
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    assert A in str(world.models.popitem()[1].requests[-1])


@runtimes(BUILTIN)
async def test_an_answer_as_the_idle_session_that_asked_is_closed_is_said(world: World) -> None:
    """Its closing begins while the answer is put on record: the tool there is not given it any more, but whoever goes on."""
    agents, ledger, closing = world.host.task_agents, world.host.ledger, []
    puts = ledger.to_tell_answer

    async def as_it_is_closed(*args: Any, **more: Any) -> Any:
        closing.append(asyncio.ensure_future(agents._unload_idle_waiter(commission_id, session, session.question_id)))
        await wait_until(lambda: session.unloaded_for_wait, what="it being closed")
        return await puts(*args, **more)

    commission_id, session = await _asked_with_a_tool(world)
    world.monkeypatch.setattr(ledger, "to_tell_answer", as_it_is_closed)
    assert await world.host.answer(commission_id, A)
    await asyncio.gather(*closing)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(BUILTIN)
async def test_an_answer_as_the_one_that_asked_fails_is_shown_as_not_said_until_it_goes_on(world: World) -> None:
    agents, ledger = world.host.task_agents, world.host.ledger
    puts = ledger.to_tell_answer

    async def as_it_fails(*args: Any, **more: Any) -> Any:
        row = await puts(*args, **more)
        await agents._fail(commission_id, "it is gone", said="run")
        await agents._close_session(session)
        return row

    commission_id, session = await _asked_with_a_tool(world)
    world.monkeypatch.setattr(ledger, "to_tell_answer", as_it_fails)
    await world.host.answer(commission_id, A)
    await world.failed(commission_id)
    assert await world.unsaid(commission_id) == [A]
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes(BUILTIN)
async def test_an_answer_to_an_earlier_question_is_no_answer_to_the_next(world: World) -> None:
    """The tool that asked came to nothing, and its session took no more: then it asks something else, and waits for that."""
    from nekopower.runtime.tools import host_tools

    renders, times = host_tools.render_answers, []

    def once_not(*args: Any, **more: Any) -> str:
        times.append(1)
        if len(times) == 2:
            raise RuntimeError("it could not be read")
        return renders(*args, **more)

    world.monkeypatch.setattr(host_tools, "render_answers", once_not)
    commission_id, session = await _asked_with_a_tool(world, "asks")
    refused = world.refuses_next()
    assert await world.host.answer(commission_id, A)
    await wait_until(lambda: refused() and session.awaiting_prompt and session.run_ended, what="its next question")
    await world.host.task_agents.settle()
    assert (await world.host.ledger.get(commission_id)).status == "waiting_user"
    assert await world.host.answer(commission_id, B)
    await world.status(commission_id, "done")
    assert sorted(told_in(world.heard(), A, B)) == sorted([A, B])


@runtimes(BUILTIN)
async def test_an_answer_whose_call_came_to_nothing_before_that_is_known_is_said(world: World) -> None:
    async def fails(*_args: Any) -> None:
        raise RuntimeError("the call is over")

    commission_id, _session = await _asked_with_a_tool(world)
    world.monkeypatch.setattr(world.host.task_agents, "_note_tool_answer", fails)
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(BUILTIN)
async def test_an_answer_a_copy_was_given_goes_back_though_its_words_could_not_be_put_on_record(world: World) -> None:
    agents, ledger = world.host.task_agents, world.host.ledger
    adds = ledger.to_tell_add

    async def not_that(*args: Any, **more: Any) -> Any:
        if more.get("has_it"):
            raise OSError("the disk is full")
        return await adds(*args, **more)

    commission_id, session = await _asked_with_a_tool(world, held())
    session.carries_on_for = "the-session"
    # (One of another call, whose end is still to come, has nothing to do with it.)
    other = SimpleNamespace(only_here=False, given_to=None)
    session.handed.append(("another-call", other))
    world.monkeypatch.setattr(ledger, "to_tell_add", not_that)
    assert await world.host.answer(commission_id, A)
    await world.at_turn(2)
    assert await _rows(world, commission_id, "kind", "state") == [("answer", "taken")] and not other.only_here
    session.carries_on_for = None


@runtimes(BUILTIN)
@pytest.mark.parametrize("written", [True, False], ids=["written", "not-written"])
async def test_an_answer_that_did_not_get_back_to_the_tool_that_asked_is_said(world: World, written: bool) -> None:
    """The commission could not be put down as at work again, or it is not known to have been: the call comes to nothing."""
    moves, failed = world.host.ledger.transition, []

    async def not_once(of: str, status: str, **values: Any) -> Any:
        if status == "working" and values.get("reason") == "the user answered" and not failed:
            failed.append(1)
            if written:
                await moves(of, status, **values)
            raise OSError("the disk is full")
        return await moves(of, status, **values)

    world.script("asks_with_a_tool")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    world.monkeypatch.setattr(world.host.ledger, "transition", not_once)
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    assert failed
    as_said(world.heard(), A)


@runtimes(BUILTIN)
async def test_an_answer_the_tool_that_asked_could_do_nothing_with_is_said(world: World) -> None:
    """Its call comes to nothing though it was given the answer; and the next question's answer is that one's alone."""
    from nekopower.runtime.tools import host_tools

    renders, times = host_tools.render_answers, []

    def once_not(*args: Any, **more: Any) -> str:
        times.append(1)
        if len(times) == 2:
            # (The host puts it into words first, for should it be said.)
            raise RuntimeError("it could not be read")
        return renders(*args, **more)

    world.monkeypatch.setattr(host_tools, "render_answers", once_not)
    world.script("asks_with_a_tool", "asks_with_a_tool")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    (session,) = world.host.task_agents._sessions.values()
    await wait_until(lambda: world.turns() >= 2 and session.question is not None, what="its next question")
    assert await world.host.answer(commission_id, B)
    await world.status(commission_id, "done")
    # (The second its tool gave it: that is not said besides.)
    assert told_in(world.heard(), A, B) == [A]
    assert await _rows(world, commission_id, "kind", "state") == [("answer", "taken"), ("answer", "taken")]


@runtimes(BUILTIN)
@pytest.mark.parametrize("gone", ["its-session", "the-host", "the-host-a-moment-later"])
async def test_an_answer_the_tool_that_asked_never_got_is_said(world: World, gone: str) -> None:
    """Its session was closed to give its place back as it waited; or the host is gone with the answer in its hand."""
    agents = world.host.task_agents
    world.script("asks_with_a_tool")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    if gone == "its-session":
        (session,) = agents._sessions.values()
        await agents._unload_idle_waiter(commission_id, session, session.question_id)
        await world.released()
        assert await world.host.answer(commission_id, A)
        await world.status(commission_id, "done")
        as_said(world.heard(), A)
        return
    never = asyncio.Event()

    async def cut_off(*_args: Any) -> None:
        await never.wait()

    if gone == "the-host":
        world.monkeypatch.setattr(agents, "_note_tool_answer", cut_off)
    else:
        # The answer is on its way back to the tool, and the session has nothing of it.
        moves, on_its_way = world.host.ledger.transition, asyncio.Event()

        async def until_then(of: str, status: str, **values: Any) -> Any:
            if status != "working":
                return await moves(of, status, **values)
            on_its_way.set()
            return await cut_off()

        world.monkeypatch.setattr(world.host.ledger, "transition", until_then)
    assert await world.host.answer(commission_id, A)
    if gone != "the-host":
        await wait_until(on_its_way.is_set, what="the answer being on its way back")
    await world.went_away(cleanly=False)
    await world.open()
    await world.status(commission_id, "failed")
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes(BUILTIN, DSH, ACP, )
async def test_an_answer_the_agent_did_not_take(world: World) -> None:
    """Its turn fails, or, built in (where it is taken before the model is asked), its runtime turns it away."""
    world.script("asks", "fails")
    commission_id = await world.dispatch()
    await world.at_rest(commission_id)
    await world.status(commission_id, "waiting_user")
    if world.name == BUILTIN:
        world.refuses_next("prompt")
    assert await world.host.answer(commission_id, A)
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes(DSH, ACP, )
async def test_an_answer_that_waits_for_a_turn_that_fails(world: World) -> None:
    """Given while the turn it was asked in is not over yet (built in, a question ends it at once)."""
    world.script(held("asks_and_fails"))
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


# -- the host goes away ------------------------------------------------------


@runtimes()
@pytest.mark.parametrize("cleanly", [True, False], ids=["shut-down", "cut-off"])
@pytest.mark.parametrize("at_work", [True, False], ids=["at-work", "queued"])
async def test_what_was_not_said_yet_as_the_host_went_away(world: World, cleanly: bool, at_work: bool) -> None:
    if at_work:
        world.script(held())
    else:
        world.full()
    commission_id = await world.dispatch()
    if at_work:
        await world.at_turn(1)
    await add(world, commission_id, A, B)
    await world.went_away(cleanly=cleanly)
    await world.open()
    await world.status(commission_id, "failed")
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")


@runtimes(BUILTIN, DSH, ACP, )
@pytest.mark.parametrize("closed", [False, True], ids=["on-its-way", "session-closed"])
async def test_an_answer_the_agent_had_not_taken_as_the_host_went_away(world: World, closed: bool) -> None:
    """Sent to its session, or waiting for a place where that was closed meanwhile: the host is gone before the agent has it."""
    world.script("asks")
    commission_id = await world.dispatch()
    await world.at_rest(commission_id)
    await world.status(commission_id, "waiting_user")
    (session,) = world.host.task_agents._sessions.values()
    runtime = world.host.task_agents._runtime_of(session)
    if closed:
        await runtime.close(session.session_id)
        await world.released()
        world.full()
    else:

        async def on_its_way(*_args: Any, **_more: Any) -> None:
            """It never gets there."""

        world.monkeypatch.setattr(runtime, "prompt", on_its_way)
    assert await world.host.answer(commission_id, A)
    await world.went_away(cleanly=False)
    await world.open()
    await world.status(commission_id, "failed")
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes(BUILTIN, DSH, ACP, )
async def test_what_came_from_outside_is_known_for_it_though_the_host_went_away(world: World) -> None:
    """What a task agent it started came to, having read the web: said to the session it is taken up in, which is known to hold it."""
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await hands_back(world, commission_id, FOUND, tainted=True)
    await world.went_away(cleanly=False)
    await world.open()
    await world.status(commission_id, "failed")
    await world.goes_on(commission_id)
    as_said(world.heard(), FOUND, "go on")
    assert await world.host.ledger.commission_is_space_tainted(commission_id)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_came_from_outside_is_known_for_it_where_the_turn_before_it_failed(world: World) -> None:
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await hands_back(world, commission_id, FOUND, tainted=True)
    world.let_go()
    await world.failed(commission_id)
    assert not await world.host.ledger.commission_is_space_tainted(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), FOUND, "go on")
    assert await world.host.ledger.commission_is_space_tainted(commission_id)


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("gone", ["", "closed", "cut-off"], ids=["written-later", "host-closed", "host-gone"])
async def test_what_it_has_where_that_cannot_be_written_down(world: World, gone: str) -> None:
    """Known for as long as the host is up, and written once it can be, as it is closed at the latest; said once more, and no oftener, by one that comes after a host that was cut off."""
    agents, ledger = world.host.task_agents, world.host.ledger
    settles, broken = ledger.to_tell_settle, [True]

    async def full(*settled: Any) -> None:
        if broken:
            raise OSError("the disk is full")
        await settles(*settled)

    world.monkeypatch.setattr(ledger, "to_tell_settle", full)
    world.monkeypatch.setattr("nekopower.host.outbox.retry_delay", lambda _failures: 600 if gone else 0.05)
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go_to(held(), "fails")
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.let_go()
    await wait_status(world.host, commission_id, "failed", timeout=30)
    await world.released()
    assert agents._settles
    if gone:
        if gone == "closed":
            broken.clear()
        await world.went_away(cleanly=gone == "closed")
        await world.open()
    # (Else it cannot be written yet as it is taken up again.)
    await world.goes_on(commission_id)
    assert told_in(world.heard(), A) == ([A, A] if gone == "cut-off" else [A])
    if not gone:
        broken.clear()
        await wait_until(lambda: not agents._settles, what="it being written down after all")


@runtimes(BUILTIN)
async def test_a_commission_stays_where_it_is_while_what_became_of_what_was_said_cannot_be_written(world: World) -> None:
    """The user took it back: by the ledger, which does not know of that yet, the next session would be told it."""
    agents, ledger = world.host.task_agents, world.host.ledger

    async def full(*_settled: Any) -> None:
        raise OSError("the disk is full")

    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    agents._settled(agents._untold.of(commission_id), "void", reason="the user had it do something else")
    is_in = (await ledger.get(commission_id)).session_id
    with world.monkeypatch.context() as broken:
        broken.setattr(ledger, "to_tell_settle", full)
        with pytest.raises(RuntimeError):
            await agents._moved_to(commission_id, "the-other", FOUND, out_of=is_in, tainted=False, taken_too=True)
    assert (await ledger.get(commission_id)).session_id == is_in
    assert await agents._moved_to(commission_id, "the-other", FOUND, out_of=is_in, tainted=False, taken_too=True)
    assert [word.text for word in agents._untold.of(commission_id)] == [FOUND]


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_is_given_however_long_the_ledger_cannot_be_written(world: World) -> None:
    """The user was told that it is passed on, and cannot answer once more."""
    agents, failed = world.host.task_agents, []
    says = agents._say_what_waits

    async def not_yet(*args: Any) -> bool:
        if len(failed) < 6:
            failed.append(1)
            raise OSError("the disk is full")
        return await says(*args)

    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    (session,) = agents._sessions.values()
    await wait_until(lambda: session.run_ended, what="the run that asked being over")
    await agents._close_session(session)
    await world.released()
    world.monkeypatch.setattr("nekopower.host.outbox.retry_delay", lambda _failures: 0.01)
    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    world.monkeypatch.setattr(agents, "_say_what_waits", not_yet)
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_is_shown_as_given_though_that_could_not_be_written_at_first(world: World) -> None:
    """Given once, and on record once: in the session that asked, and where it is not known whether that was written."""
    ledger, tries = world.host.ledger, []
    notes = ledger.to_tell_noted

    async def at_last(*args: Any) -> int:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("the disk is full")
        seq = await notes(*args)
        if len(tries) == 2:
            raise OSError("whether it was written is not known")
        return seq

    world.monkeypatch.setattr(ledger, "to_tell_noted", at_last)
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)
    answered = [event.payload["text"] for event in await ledger.events(commission_id) if event.type == "answered"]
    assert answered == [A] and len(tries) == 3


@runtimes(BUILTIN)
async def test_what_a_wake_request_brings_is_there_once_where_its_taking_up_failed(world: World) -> None:
    agents = world.host.task_agents
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")

    async def fails(*_args: Any) -> bool:
        raise OSError("the disk is full")

    world.monkeypatch.setattr(agents, "_say_what_waits", fails)
    for _time in range(2):
        with pytest.raises(OSError):
            await agents._woken(commission_id, "a time has come", [7])
    assert agents._untold.of(commission_id) == ()


@runtimes(ACP)
async def test_one_that_only_tries_again_by_itself_has_taken_nothing(world: World) -> None:
    """That it cannot reach its service is not its being at work on what it was sent: all of it is said once more, the commission itself too."""
    world.script("cannot_reach")
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    world.script(held())
    assert await world.host.tell(commission_id, A)
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.script("cannot_reach")
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")
    assert told_in(world.heard(), WORK)


@runtimes(DSH, ACP)
async def test_what_is_said_as_its_process_goes_away_waits_and_is_seen_to_wait(world: World) -> None:
    """Said once the process is gone and before the commission is down as failed: a page says that it was not told, until the user has it go on."""
    agents, said = world.host.task_agents, []
    ends = agents._act_on_end

    async def told_first(session: Any, event: dict[str, Any]) -> None:
        if not said:
            said.append(A)
            await add(world, session.commission_id, A)
        await ends(session, event)

    world.monkeypatch.setattr(agents, "_act_on_end", told_first)
    world.script(held("goes_away"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    world.let_go()
    await world.failed(commission_id)
    assert said and await world.unsaid(commission_id) == [A]
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")
    assert await world.unsaid(commission_id) == []


@pytest.mark.parametrize("world", [
    BUILTIN, DSH, ACP, pytest.param((ACP, {"FAKE_ACP_SESSIONS": "close"}), id="acp-takes-none-up"),
], indirect=True)
@pytest.mark.parametrize("times", [1, 2])
async def test_what_an_earlier_session_took_is_said_to_the_one_the_agent_begins_in_its_place(world: World, times: int) -> None:
    """All of it, in the order it was said and with what waits; the next time as well. Where the session is there, none of it (``test_what_*``)."""
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go_to(held(), "fails")
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.let_go()
    await world.failed(commission_id)
    if times == 2:
        await world.begins_anew(commission_id)
        world.script("fails")
        assert await world.host.tell(commission_id, C)
        await world.failed(commission_id)
    before = 0 if world.name == BUILTIN else len(world.heard())
    await world.begins_anew(commission_id)
    await world.goes_on(commission_id)
    last = world.heard()[before:]
    # (What it is about is said there anew as well, first.)
    said = "\n".join(last)
    assert WORK in said and said.index(WORK) < said.index(A)
    as_said(last, A, B, *([C] if times == 2 else []), "go on")


@pytest.mark.parametrize("comes_up", [True, False], ids=["comes-up", "comes-to-nothing"])
@runtimes(ACP)
async def test_what_is_said_as_a_session_is_begun_in_place_of_another_comes_after_what_that_one_took(world: World, comes_up: bool) -> None:
    """And whoever said it is told that it is said. Where its first message does not go out, all of it is said with the next, once."""
    agents, sent = world.host.task_agents, []
    says, pays, sends = agents._say_anew, agents._pay_first_request, agents._send
    world.script(held(), "fails")
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    await world.at_turn(2)
    await world.failed(commission_id)

    async def more_meanwhile(*args: Any) -> Any:
        await add(world, commission_id, B)
        return await says(*args)

    async def pays_if(session: Any) -> bool:
        return await pays(session) if comes_up else False

    async def noted(runtime: Any, session: Any, command: str, text: str, **more: Any) -> None:
        sent.append([word.text for word in more["words"]])
        await sends(runtime, session, command, text, **more)

    world.monkeypatch.setattr(agents, "_send", noted)
    world.monkeypatch.setattr(agents, "_say_anew", more_meanwhile)
    world.monkeypatch.setattr(agents, "_pay_first_request", pays_if)
    before = len(world.heard())
    await world.begins_anew(commission_id)
    world.script()
    if comes_up:
        await world.goes_on(commission_id)
        as_said(world.heard()[before:], A, "go on", B)
        assert sent == [[A, "go on"], [B]]
        return
    await world.host.tell(commission_id, "go on")
    await world.failed(commission_id)
    assert await world.unsaid(commission_id) == [A, "go on", B]
    world.monkeypatch.setattr(agents, "_say_anew", says)
    world.monkeypatch.setattr(agents, "_pay_first_request", pays)
    await world.goes_on(commission_id, C)
    as_said(world.heard()[before:], A, "go on", B, C)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_a_session_took_is_said_again_though_that_it_was_opened_is_not_on_record(world: World) -> None:
    """That could not be written until its process was gone."""
    ledger = world.host.ledger
    writes = ledger.append_event

    async def not_that(commission_id: str, kind: str, payload: Any = None, **more: Any) -> Any:
        if kind == "opened":
            raise OSError("the disk is full")
        return await writes(commission_id, kind, payload, **more)

    world.monkeypatch.setattr(ledger, "append_event", not_that)
    commission_id = await _took_and_failed(world, A)
    world.monkeypatch.setattr(ledger, "append_event", writes)
    assert not [event for event in await ledger.events(commission_id) if event.type == "opened"]
    before = 0 if world.name == BUILTIN else len(world.heard())
    await world.goes_on(commission_id)
    said = "\n".join(world.heard()[before:])
    as_said([said], A, "go on")
    assert WORK in said and said.index(WORK) < said.index(A)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_a_session_begun_anew_is_told_again_is_said_to_be_of_before_with_what_was_asked(world: World) -> None:
    """Some of it may be done: it is not to be done twice for being said twice. And an answer says nothing without its question."""
    world.script(Turn("asks"), held(), "fails")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.task_agents.answer(commission_id, A)
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.let_go()
    await world.failed(commission_id)
    await world.begins_anew(commission_id)
    before = 0 if world.name == BUILTIN else len(world.heard())
    await world.goes_on(commission_id)
    said = "\n".join(world.heard()[before:])
    (mark,) = set(re.findall(r"^=+ [0-9a-f]{16} =+$", said, re.M))
    opening, told, now = said.split(mark)
    assert WORK in opening and "said then and not now" in opening
    assert f"    You asked: Which colour?\n    The user answered: {A}\n" in told
    # (Of what was in the turn that failed it is not known whether it was told.)
    assert "go on" in now and A not in now and told_in([told, now], B) == [B]


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_that_comes_once_the_session_that_asked_is_gone_comes_with_the_question(world: World) -> None:
    """It is said now, and not of before."""
    agents = world.host.task_agents
    world.script(Turn("asks"))
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    await world.at_rest(commission_id)
    for session in list(agents._sessions.values()):
        await agents._runtime_of(session).close(session.session_id)
    await world.released()
    await world.begins_anew(commission_id)
    before = 0 if world.name == BUILTIN else len(world.heard())
    world.script()
    assert await agents.answer(commission_id, A)
    await world.status(commission_id, "done")
    said = "\n".join(world.heard()[before:])
    assert WORK in said and f"You asked: Which colour?\nThe user answered: {A}" in said and "said then and not now" not in said


@runtimes(OUTSIDE)
async def test_a_session_of_another_program_is_not_told_that_it_is_gone_where_only_the_hosts_note_of_it_is(world: World) -> None:
    """Removed, being old. The session is the user's own, and there: it has all that was said, and is told no word of the host's."""
    commission_id = await _took_and_failed(world, A)
    before = len(world.heard())
    await world.goes_on(commission_id)
    said = "\n".join(world.heard()[before:])
    assert told_in([said], A, "go on") == ["go on"] and "session that is gone" not in said and "=====" not in said


async def _took_and_failed(world: World, *said: str) -> str:
    """A commission whose session took what was said to it, and that failed; nothing of it is there any more."""
    world.script(held(), "fails")
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, *said)
    world.let_go()
    await world.failed(commission_id)
    # (What was in the turn that failed is not known to be with it: that is said again in any case.)
    await world.host.ledger.to_tell_settle({
        row.id: ("taken", "", (await world.host.ledger.get(commission_id)).session_id)
        for row in await world.host.ledger.to_tell_waiting(commission_id)
    })
    world.host.task_agents._untold.forget(commission_id)
    await world.begins_anew(commission_id)
    return commission_id


@runtimes(BUILTIN, DSH, ACP)
async def test_what_it_is_about_is_said_where_the_first_message_to_a_session_begun_anew_did_not_go_out(world: World) -> None:
    """The session is there the next time, and nothing was said in it."""
    agents = world.host.task_agents
    pays, commission_id = agents._pay_first_request, await _took_and_failed(world, A)

    async def pays_nothing(_session: Any) -> bool:
        return False

    before = 0 if world.name == BUILTIN else len(world.heard())
    world.monkeypatch.setattr(agents, "_pay_first_request", pays_nothing)
    await world.host.tell(commission_id, B)
    await world.failed(commission_id)
    world.monkeypatch.setattr(agents, "_pay_first_request", pays)
    await world.goes_on(commission_id)
    said = "\n".join(world.heard()[before:])
    as_said([said], A, B, "go on")
    assert WORK in said and said.index(WORK) < said.index(A)


@runtimes(BUILTIN, DSH, ACP)
async def test_what_was_said_to_one_commission_is_said_again_where_the_session_was_begun_anew_for_another(world: World) -> None:
    """Both are of the one session. The other goes on with it, and is told what the user said to it as said before (``test_continued_words.py``); taken up again itself, it is told that as its own."""
    commission_id = await _took_and_failed(world, A)
    before = 0 if world.name == BUILTIN else len(world.heard())
    world.script()
    other = await world.host.commission_in_session((await world.host.ledger.get(commission_id)).session_id, "list the pages")
    await world.status(other, "done")
    await world.released()
    assert told_in(world.heard()[before:], A) == [A]
    world.script("fails")
    await world.host.tell(commission_id, B)
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    said = "\n".join(world.heard()[before:])
    assert said.index("list the pages") < said.index(WORK) < said.index(A)
    # (What was in the turn that failed may be said once more: built in, it is known to be there.)
    assert told_in([said], A, B, "go on")[-1] == "go on" and told_in([said], A) == [A, A]


@runtimes(ACP)
@pytest.mark.parametrize("comes_up", [True, False], ids=["comes-up", "comes-to-nothing-first"])
async def test_what_the_user_said_earlier_is_not_said_again_as_if_they_spoke_now(world: World, comes_up: bool) -> None:
    """Its session was closed, idle, and is begun anew for what a task agent of its handed back: what they allow by speaking is not allowed."""
    agents, sent = world.host.task_agents, []
    pays, sends = agents._pay_first_request, agents._send

    async def noted(runtime: Any, session: Any, command: str, text: str, **more: Any) -> None:
        sent.append((command, more["human"]))
        await sends(runtime, session, command, text, **more)

    async def pays_nothing(_session: Any) -> bool:
        return False

    world.script(held(), held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    child, _made = await world.host.ledger.create(
        lanlan_name="Lan", title="read the pages", dispatch_text="read the pages", source="task_agent", route="task_agent",
        parent_id=commission_id, status="working",
    )
    world.child = child.id
    await add(world, commission_id, A)
    world.let_go()
    await world.at_rest(commission_id)
    (session,) = agents._sessions.values()
    await agents._runtime_of(session).close(session.session_id)
    await world.released()
    await world.begins_anew(commission_id)
    world.monkeypatch.setattr(agents, "_send", noted)
    before = len(world.heard())
    if not comes_up:
        world.monkeypatch.setattr(agents, "_pay_first_request", pays_nothing)
        await world.child_is_done(commission_id, FOUND)
        await world.failed(commission_id)
        world.monkeypatch.setattr(agents, "_pay_first_request", pays)
        # (Another task agent has something for it.)
        assert await agents.tell(commission_id, C, human=False)
    else:
        await world.child_is_done(commission_id, FOUND)
    await world.status(commission_id, "done")
    as_said(world.heard()[before:], A, FOUND, *([] if comes_up else [C]))
    assert sent == [("prompt", False)]


# -- its session is gone, or its place is another's ---------------------------


@runtimes(BUILTIN, DSH, ACP, )
async def test_what_is_said_as_its_idle_session_is_closed(world: World) -> None:
    """It waits for a task agent it started, its run over; its runtime closes the session as the user says more."""
    agents, ledger = world.host.task_agents, world.host.ledger
    commission_id = await world.dispatch_and_wait_for_a_child()
    await world.at_rest(commission_id)
    (session,) = agents._sessions.values()
    put_down, closed = ledger.to_tell_add, []

    async def closes_first(of: str, kind: str, text: str, **more: Any) -> Any:
        written = await put_down(of, kind, text, **more)
        if kind == "said" and not closed:
            closed.append(session)
            await agents._runtime_of(session).close(session.session_id)
            await world.released()
        return written

    world.monkeypatch.setattr(ledger, "to_tell_add", closes_first)
    await add(world, commission_id, A)
    assert closed
    await world.child_is_done(commission_id)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(ACP, )
async def test_what_waits_as_the_limit_of_its_work_stops_it(world: World) -> None:
    """Allowed no more, it has one turn to hand over in; what is said in that one waits as it is stopped."""
    from config import nekopower_settings

    world.monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    world.monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    await world.status(commission_id, "waiting_user")
    world.script(held())
    assert await world.host.answer(commission_id, "no", choice="deny")
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.let_go()
    await world.status(commission_id, "blocked")
    await world.released()
    world.monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, B, "go on")


@runtimes(BUILTIN, DSH, )
async def test_what_waits_as_the_limit_of_its_tokens_stops_it(world: World) -> None:
    """Allowed no more, and the requests it was left to hand over with used up: stopped, with what was said meanwhile not taken."""
    agents = world.host.task_agents
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    (session,) = agents._sessions.values()
    session.wind_up_left = 0
    await agents._wind_up_step(session)
    world.let_go()
    await world.status(commission_id, "blocked")
    await world.released()
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


# -- it goes to another session ----------------------------------------------


BRIEF = "Fix the footer only."


@pytest.fixture
async def led(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    """A project whose leader is at a commission, and is about to hand it over to a member it makes for it."""
    world = World(request.param, tmp_path, monkeypatch)
    await world.open()
    await world.host.permission_store.set_mode("open_session", "allow")
    await world.host.open_session("Lan", "Shop site", preset="boss", runtime=request.param)
    world.script(held("hands_over"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    yield SimpleNamespace(world=world, id=commission_id, leader=await world.session_of(commission_id))
    await world.aclose()


# Where a leader may be: one of the catalog's kinds is not offered the tool.
leaders = pytest.mark.parametrize("led", (BUILTIN, DSH), indirect=True)


@leaders
async def test_what_is_said_as_its_leader_hands_it_over_comes_after_the_brief(led: Any) -> None:
    world, agents = led.world, led.world.host.task_agents
    closes, said = agents._close_session, []

    async def told_first(session: Any) -> None:
        if not said:
            said.append(A)
            await add(world, led.id, A, B)
        await closes(session)

    world.monkeypatch.setattr(agents, "_close_session", told_first)
    world.let_go()
    await world.status(led.id, "done")
    assert said and told_in(world.heard(led.leader), A, B) == []
    as_said(world.heard(await world.session_of(led.id)), BRIEF, A, B)


@leaders
async def test_what_its_leader_had_not_taken_as_it_hands_it_over_is_said_to_the_member_after_the_brief(led: Any) -> None:
    await add(led.world, led.id, A, B)
    led.world.let_go()
    await led.world.status(led.id, "done")
    member = await led.world.session_of(led.id)
    assert member != led.leader
    as_said(led.world.heard(member), BRIEF, A, B)


@leaders
async def test_what_its_leader_reported_done_is_told_with_how_the_member_ends_it(led: Any) -> None:
    await _has_reported(led.world, led.id)
    led.world.let_go()
    await led.world.status(led.id, "done")
    (row,) = await outbox(led.world.host, "task_result")
    assert row.payload["text"].startswith(FIXED) and row.payload["text"] != FIXED


EXPORT, RENAME = "add the export", "rename the chart"


def conversation(model: ScriptedLLM) -> list[str]:
    """What the task agent of a scripted model was told: what is in the conversation it was last sent."""
    return [text for text in map(text_of, model.requests[-1]) if text]


@pytest.fixture
async def copied(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    """A commission carried on in a copy of its session, which another one holds.

    The copy is about to change something, and so to hand it back; or, with
    ``stuck``, to report that it cannot go on; or, with ``fails``, to fail
    once it has looked at something.
    """
    held_up, let_copy = asyncio.Event(), asyncio.Event()

    async def holds() -> None:
        await held_up.wait()

    async def waits() -> None:
        await let_copy.wait()

    def done(what: str, status: str = "ready") -> list[Any]:
        return [call("report", {"status": status, "summary": what}, f"call-{status}"), finish("tool_calls")]

    first = ScriptedLLM([[holds, *done("exported")]])
    second = ScriptedLLM([
        *([[waits, *done("It is in chart.py.", "blocked")]] if getattr(request, "param", "") == "stuck" else [
            [waits, call("glob", {"pattern": "*.py"}, "call-1"), finish("tool_calls")], [RuntimeError("the service is busy")],
        ] if getattr(request, "param", "") == "fails" else [
            [waits, call("write", {"file_path": "chart.py", "content": "x"}, "call-1"), finish("tool_calls")],
            [say("It is in chart.py."), finish()],
        ]),
        done("renamed"),
    ])
    made = World(BUILTIN, tmp_path, monkeypatch)
    host = await made.open(runtime_factory=scripted_runtime(scripts_by_commission({EXPORT: first, RENAME: second})))
    # (Only a session whose conversation is in a provider's cache is copied: the first one's is.)
    monkeypatch.setattr("config.nekopower_settings.TASK_AGENT_FORK_CONTINUE_HOT_SECONDS", 10**9)
    await host.open_session("Lan", "Shop site")
    holder = await made.dispatch(f"{EXPORT} in the shop site")
    await wait_until(lambda: first.requests, what="the session being held")
    host.task_agents._last_request_at[(await host.ledger.get(holder)).session_id] = asyncio.get_running_loop().time()
    commission_id = await made.dispatch(f"{RENAME} in the shop site")
    await wait_until(lambda: second.requests, what="the copy being at it")
    assert (await host.ledger.get_session((await host.ledger.get(commission_id)).session_id)).kind == "fork"
    yield SimpleNamespace(world=made, id=commission_id, model=second, hands_back=let_copy.set, frees=held_up.set)
    held_up.set()
    let_copy.set()
    await made.aclose()


async def test_what_was_said_to_one_that_waits_goes_along_into_a_copy(tmp_path: Path, monkeypatch: Any) -> None:
    """Only one that nobody was at yet is carried on in a copy: what waits then is what was added to it in the queue."""
    held_up = asyncio.Event()

    async def holds() -> None:
        await held_up.wait()

    def done(what: str) -> list[Any]:
        return [call("report", {"status": "ready", "summary": what}, "call-1"), finish("tool_calls")]

    first, second = ScriptedLLM([[holds, *done("exported")]]), ScriptedLLM([done("It is in chart.py.")])
    world = World(BUILTIN, tmp_path, monkeypatch)
    host = await world.open(runtime_factory=scripted_runtime(scripts_by_commission({EXPORT: first, RENAME: second})))
    monkeypatch.setattr("config.nekopower_settings.TASK_AGENT_FORK_CONTINUE_HOT_SECONDS", 10**9)
    agents, said = host.task_agents, []
    judges = agents._is_side_question

    async def added_first(commission_id: str, *still: Any) -> bool:
        if not said:
            said.append(A)
            await add(world, commission_id, A, B)
        return await judges(commission_id, *still)

    monkeypatch.setattr(agents, "_is_side_question", added_first)
    try:
        await host.open_session("Lan", "Shop site")
        holder = await world.dispatch(f"{EXPORT} in the shop site")
        await wait_until(lambda: first.requests, what="the session being held")
        main = (await host.ledger.get(holder)).session_id
        agents._last_request_at[main] = asyncio.get_running_loop().time()
        commission_id = await world.dispatch(f"{RENAME} in the shop site")
        ended = await world.status(commission_id, "done")
        assert (await host.ledger.get_session(ended.session_id)).forked_from == main
        as_said(conversation(second), A, B)
    finally:
        held_up.set()
        await world.aclose()


async def test_what_a_copy_reported_done_is_told_with_how_it_ends_in_the_session(copied: Any) -> None:
    await _has_reported(copied.world, copied.id)
    copied.hands_back()
    await copied.world.status(copied.id, "queued")
    copied.frees()
    await copied.world.status(copied.id, "done")
    (told,) = [row.payload["text"] for row in await outbox(copied.world.host, "task_result") if FIXED in row.payload["text"]]
    assert told.startswith(FIXED) and "renamed" in told


@pytest.mark.parametrize("copied", ["fails"], indirect=True)
@pytest.mark.parametrize("cleared", [False, True], ids=["there", "cleared"])
async def test_what_was_said_to_a_copy_that_failed_is_said_in_the_session(copied: Any, cleared: bool) -> None:
    """Also where what was said in the copy is gone by then, being old."""
    world, copy = copied.world, (await copied.world.host.ledger.get(copied.id)).session_id
    await add(world, copied.id, A, B)
    copied.hands_back()
    await world.status(copied.id, "failed")
    copied.frees()
    await world.released()
    if cleared:
        await world.host.ledger.mark_session_cleared(copy)
    await add(world, copied.id, "go on")
    await world.status(copied.id, "done")
    as_said(conversation(copied.model)[-1:], A, B, "go on")


async def test_what_was_said_to_a_copy_is_said_to_the_session_it_comes_back_to(copied: Any) -> None:
    await add(copied.world, copied.id, A, A, B)
    copied.hands_back()
    await copied.world.status(copied.id, "queued")
    await add(copied.world, copied.id, C)
    copied.frees()
    await copied.world.status(copied.id, "done")
    # After what the copy found, in the order it was said.
    as_said(conversation(copied.model), "It is in chart.py.", A, A, B, C)


async def test_what_a_task_agent_handed_back_to_a_copy_is_said_to_the_session_it_comes_back_to(copied: Any) -> None:
    agents, closes, said = copied.world.host.task_agents, copied.world.host.task_agents._close_session, []

    async def handed_first(session: Any) -> None:
        if not said and session.handing_back is not None:
            # On its way to the copy, which takes nothing any more.
            said.append(FOUND)
            await hands_back(copied.world, copied.id, FOUND)
        await closes(session)

    copied.world.monkeypatch.setattr(agents, "_close_session", handed_first)
    await add(copied.world, copied.id, A)
    copied.hands_back()
    await copied.world.status(copied.id, "queued")
    copied.frees()
    await copied.world.status(copied.id, "done")
    assert said
    as_said(conversation(copied.model), "It is in chart.py.", A, FOUND)


@pytest.mark.parametrize("copied", ["stuck"], indirect=True)
async def test_what_was_said_to_a_copy_that_got_stuck_is_said_as_it_is_taken_up_in_the_session(copied: Any) -> None:
    await add(copied.world, copied.id, A, B)
    copied.hands_back()
    await copied.world.status(copied.id, "blocked")
    copied.frees()
    await copied.world.released()
    await add(copied.world, copied.id, "go on")
    await copied.world.status(copied.id, "done")
    # (Told of the copy as of any that is over, too, before the commission is opened there.)
    as_said(conversation(copied.model)[-1:], "It is in chart.py.", A, B, "go on")


async def test_what_is_said_as_a_copy_is_on_its_way_back_is_said_in_the_session(copied: Any) -> None:
    """The copy is let go of, and the commission not the session's yet: it is not taken up in the copy for that."""
    ledger = copied.world.host.ledger
    updates, said = ledger.update_session, []

    async def said_meanwhile(session_id: str, **values: Any) -> Any:
        if values.get("status") == "closed" and not said:
            said.append(A)
            await add(copied.world, copied.id, A)
        return await updates(session_id, **values)

    copied.world.monkeypatch.setattr(ledger, "update_session", said_meanwhile)
    copied.hands_back()
    await wait_until(lambda: said, what="the copy being let go of")
    copied.frees()
    await copied.world.status(copied.id, "done")
    kept = await ledger.get_session((await ledger.get(copied.id)).session_id)
    assert kept.kind != "fork"
    as_said(conversation(copied.model)[-1:], "It is in chart.py.", A)


# -- the user has it do something else instead --------------------------------


@runtimes(BUILTIN)
async def test_what_the_user_has_it_do_instead(world: World) -> None:
    """What it had not taken yet goes with what it was at; what is said after that is said after it."""
    world.script(held(), held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    await hands_back(world, commission_id, FOUND)
    assert await world.host.task_agents.redirect(commission_id, C)
    await add(world, commission_id, B)
    await world.at_turn(2)
    world.let_go()
    await world.status(commission_id, "done")
    # What nobody but a task agent of its said is not taken back by that.
    as_said(world.heard(), C, FOUND, B)
    assert told_in(world.heard(), A) == []
    assert await _rows(world, commission_id, "kind", "state") == [("said", "void"), ("child", "taken"), ("redirect", "taken"), ("said", "taken")]


@runtimes(BUILTIN)
@pytest.mark.parametrize("when", ["said-then", "on-its-way", "not-written"])
async def test_what_the_user_has_it_do_instead_as_it_is_put_down_as_done(world: World, when: str) -> None:
    """Said as that is written, or being put on record just then: they are told that it does not. And that it does, where its end cannot be written."""
    agents, ledger, held_up, on_record = world.host.task_agents, world.host.ledger, [], asyncio.Event()
    writes, adds, waits, instead = agents._reporter.transition, ledger.to_tell_add, agents._landing_end_written, []

    def redirects() -> None:
        instead.append(asyncio.ensure_future(agents.redirect(commission_id, C)))

    async def added(*args: Any, **more: Any) -> Any:
        if when == "on-its-way":
            await wait_until(lambda: agents._landing_ends, what="its end being written")
        row = await adds(*args, **more)
        on_record.set()
        return row

    async def waited(of: str) -> None:
        if of in agents._landing_ends:
            held_up.append(of)
        await waits(of)

    async def written(of: str, status: str, **values: Any) -> Any:
        if status == "done" and not held_up:
            if when != "on-its-way":
                redirects()
            await wait_until(lambda: held_up, what="it being held up by that")
        if when == "not-written" and status == "done" and not instead[0].done():
            # (It is tried again soon: not to be written until they are answered.)
            raise OSError("the disk is full")
        return await writes(of, status, **values)

    world.monkeypatch.setattr(ledger, "to_tell_add", added)
    world.monkeypatch.setattr(agents, "_landing_end_written", waited)
    world.monkeypatch.setattr(agents._reporter, "transition", written)
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    if when == "on-its-way":
        redirects()
    world.let_go()
    await world.status(commission_id, "done")
    (heard,) = await asyncio.gather(*instead)
    assert heard is (when == "not-written")
    assert told_in(world.heard(), C) == ([C] if heard else [])


# -- the ledger cannot be read as a turn ends ---------------------------------


def _unread_as_its_turn_fails(world: World, *, said_first: tuple[str, ...] = ()) -> None:
    """What the end of the first turn means cannot be made out; ``said_first``: said once it is over and before the host heard of that."""
    agents, ledger = world.host.task_agents, world.host.ledger
    get, handles, broken, test = ledger.get, agents._handle, [], asyncio.current_task()
    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.0,))

    async def once_unread(commission_id: str) -> Any:
        # (By the host, and not by the test as it looks how the commission stands.)
        if broken and len(broken) < 3 and asyncio.current_task() is not test:
            broken.append(commission_id)
            raise RuntimeError("the ledger cannot be read")
        return await get(commission_id)

    async def handled(event: dict[str, Any]) -> None:
        if event.get("type") == "ended" and event.get("reason") == "error" and not broken:
            (commission_id,) = agents.running
            await add(world, commission_id, *said_first)
            broken.append(commission_id)
            if world.name == BUILTIN:
                # (Its model is there again from here on: what is said once more is at once. It is at that till the test lets it go on.)
                world.script(held())
        await handles(event)

    world.monkeypatch.setattr(ledger, "get", once_unread)
    world.monkeypatch.setattr(agents, "_handle", handled)


@runtimes()
async def test_what_waits_where_the_ledger_cannot_be_read_as_a_turn_fails(world: World) -> None:
    _unread_as_its_turn_fails(world)
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    if world.name == BUILTIN:
        await world.at_rest(commission_id)
        await add(world, commission_id, B)
        world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, *([B] if world.name == BUILTIN else []))


@runtimes(DSH, ACP, OUTSIDE, )
async def test_what_is_said_as_its_turn_failed_where_the_ledger_cannot_be_read(world: World) -> None:
    _unread_as_its_turn_fails(world, said_first=(A,))
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


# -- where nothing goes wrong ---------------------------------------------------


def _handed_back(heard: list[str], text: str) -> str:
    """What a task agent handed back, as the one that started it is told it; the mark around it as it was made."""
    from config.prompts import prompts_nekopower_sessions as words

    (nonce,) = {found for told in heard if text in told for found in re.findall(r"\b[0-9a-f]{16}\b", told)}
    return words.frame(words.CHILD_RESULT_FRAME.format(name="agent-9", status="completed", nonce=nonce), text, nonce)


@runtimes()
async def test_what_is_said_goes_out_word_for_word(world: World) -> None:
    """In as many texts and in the same order, each as a person's or not, and with no turn more than that takes."""
    given, note = world.given(), "the menu is mine"
    world.full()
    commission_id = await world.dispatch()
    await add(world, commission_id, A, B)
    world.script(held())
    world.room()
    await world.at_turn(1)
    ((command, opening, human, opens),) = given
    assert (command, human, opens) == ("prompt", True, True)
    if world.name == OUTSIDE:
        # Nothing but what the user said.
        assert opening == f"{WORK}\n\n{A}\n\n{B}"
    else:
        assert opening.startswith(f"Commission {commission_id}\n{WORK}\n") and opening.endswith(f"\n\n{A}\n\n{B}")
    await add(world, commission_id, C)
    then = [("steer", C, True, False)]
    if world.name != OUTSIDE:
        await hands_back(world, commission_id, FOUND)
        assert await world.host.task_agents.tell(commission_id, note, human=False)
        handed = _handed_back([text for _command, text, *_more in given], FOUND)
        then += [("steer", handed, False, False), ("steer", note, False, False)]
    assert given[1:] == then
    world.let_go()
    await world.status(commission_id, "done")
    assert (given[1:], world.turns()) == (then, 2)
    if world.name != BUILTIN:
        # What waited for the turn to be over goes to the agent as one message.
        assert world.heard()[1] == "\n\n".join(text for _command, text, *_more in then)


@runtimes(BUILTIN, DSH, ACP)
async def test_an_answer_goes_out_word_for_word_and_what_waited_behind_it(world: World) -> None:
    given = world.given()
    world.script("asks", held())
    commission_id = await world.dispatch()
    await world.at_rest(commission_id)
    await world.status(commission_id, "waiting_user")
    assert await world.host.task_agents.tell(commission_id, C, human=False)
    assert await world.host.answer(commission_id, A)
    await world.at_turn(2)
    await wait_until(lambda: len(given) == 3, what="what waited being sent")
    assert given[1:] == [("prompt", A, True, False), ("steer", C, False, False)]
    world.let_go()
    await world.status(commission_id, "done")


@runtimes()
async def test_what_takes_one_up_goes_out_word_for_word(world: World) -> None:
    given = world.given()
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A, B)
    world.let_go()
    await world.failed(commission_id)
    turns = world.turns()
    await world.goes_on(commission_id)
    # One message, with what was kept ahead of what is said now; what the commission is, it knows.
    assert given[3:] == [("prompt", f"{A}\n\n{B}\n\ngo on", True, False)]
    assert world.turns() == turns + 1
