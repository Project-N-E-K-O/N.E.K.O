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

Those marked as expected to fail tell what is lost, said twice, or turned round
today; the numbers are those of the note on how it is kept.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import scripted_runtime, scripts_by_commission, wait_until
from tests.unit.nekopower.untold_world import ACP, BUILTIN, DSH, OUTSIDE, WORK, World, held, text_of, told_in

pytestmark = pytest.mark.integration_serial

A, B, C = "make it blue", "keep the logo", "mind the margins"
FOUND = "the old footer is in base.html"


class NotAsSaid(AssertionError):
    """What the agent was told is not what was said to it. (Of its own, so that nothing else that goes wrong passes for it.)"""


def lost(number: int, what: str) -> Any:
    """What is lost today: number ``number`` of what is listed as lost in the note on how this is kept (section 2)."""
    return pytest.mark.xfail(strict=True, raises=NotAsSaid, reason=f"lost today, {number}: {what}")


def twice(number: int, what: str) -> Any:
    """What is said twice today, by the same note."""
    return pytest.mark.xfail(strict=True, raises=NotAsSaid, reason=f"said twice today, {number}: {what}")


def turned_round(number: int, what: str) -> Any:
    """What is said in another order than it was said in today; the first is by the same note, the others were found by these tests."""
    return pytest.mark.xfail(strict=True, raises=NotAsSaid, reason=f"turned round today, {number}: {what}")


def as_said(heard: list[str], *said: str) -> None:
    """The agent was told all of this, as often as it is here and in this order, and nothing of it besides."""
    told = told_in(heard, *said)
    if told != list(said):
        raise NotAsSaid(f"said {list(said)}, told {told}, last of all: {heard[-1][-400:] if heard else 'nothing'}")


def runtimes(*names: str, marked: dict[str, Any] | None = None) -> Any:
    """Once in each of these runtimes, with what is expected of one."""
    marked = marked or {}
    return pytest.mark.parametrize(
        "world", [pytest.param(name, id=name, marks=marked.get(name, ())) for name in names or (BUILTIN, DSH, ACP, OUTSIDE)],
        indirect=True,
    )


@pytest.fixture
async def world(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    made = World(request.param, tmp_path, monkeypatch)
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
    await asyncio.wait_for(reached.wait(), 20)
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


@runtimes(marked=dict.fromkeys((BUILTIN, DSH, ACP, OUTSIDE), twice(1, "said between the end of a run and the close of its session")))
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
    commission_id = await world.dispatch()
    await world.at_turn(1)
    world.let_go()
    await world.failed(commission_id)
    await world.goes_on(commission_id)
    as_said(world.heard(), A, "go on")


@runtimes()
async def test_what_it_took_in_an_earlier_turn_is_not_said_again(world: World) -> None:
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    world.script(held(), "fails")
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


_TURNED_AWAY = lost(3, "turned away, and the run goes to its end")


@runtimes(marked=dict.fromkeys((BUILTIN, DSH, ACP, OUTSIDE), _TURNED_AWAY))
async def test_what_its_runtime_turned_away_is_said_before_it_is_done(world: World) -> None:
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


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
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)


_ANSWER = lost(2, "the answer to a question, turned away or not taken as its turn fails")


@runtimes(BUILTIN, DSH, ACP, marked=dict.fromkeys((BUILTIN, DSH, ACP), _ANSWER))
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


@runtimes(DSH, ACP, marked=dict.fromkeys((DSH, ACP), _ANSWER))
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


_GONE = lost(1, "the process of the host ends")


@runtimes(marked=dict.fromkeys((BUILTIN, DSH, ACP, OUTSIDE), _GONE))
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


@runtimes(BUILTIN, DSH, ACP, marked=dict.fromkeys((BUILTIN, DSH, ACP), _GONE))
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


@runtimes(BUILTIN, DSH, ACP, marked=dict.fromkeys((BUILTIN, DSH, ACP), _GONE))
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


# -- its session is gone, or its place is another's ---------------------------


@runtimes(BUILTIN, DSH, ACP, marked=dict.fromkeys((BUILTIN, DSH, ACP), lost(7, "said at the very moment its idle session is closed")))
async def test_what_is_said_as_its_idle_session_is_closed(world: World) -> None:
    """It waits for a task agent it started, its run over; its runtime closes the session as the user says more."""
    agents, ledger = world.host.task_agents, world.host.ledger
    commission_id = await world.dispatch_and_wait_for_a_child()
    await world.at_rest(commission_id)
    (session,) = agents._sessions.values()
    append, closed = ledger.append_event, []

    async def closes_first(of: str, kind: str, payload: Any = None) -> int:
        written = await append(of, kind, payload)
        if kind == "told" and not closed:
            closed.append(session)
            await agents._runtime_of(session).close(session.session_id)
            await world.released()
        return written

    world.monkeypatch.setattr(ledger, "append_event", closes_first)
    await add(world, commission_id, A)
    assert closed
    await world.child_is_done(commission_id)
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(ACP, marked={ACP: lost(4, "waiting as the limit of its work stops it")})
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


@runtimes(BUILTIN, DSH, marked=dict.fromkeys((BUILTIN, DSH), lost(4, "waiting as the limit of its tokens stops it")))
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


def leaders(*, marked: Any = ()) -> Any:
    """Where a leader may be: one of the catalog's kinds is not offered the tool."""
    return pytest.mark.parametrize("led", [pytest.param(name, id=name, marks=marked) for name in (BUILTIN, DSH)], indirect=True)


@leaders()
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


@leaders(marked=lost(5, "sent to the leader and not taken as it hands the commission over"))
async def test_what_its_leader_had_not_taken_as_it_hands_it_over_is_said_to_the_member(led: Any) -> None:
    await add(led.world, led.id, A, B)
    led.world.let_go()
    await led.world.status(led.id, "done")
    member = await led.world.session_of(led.id)
    assert member != led.leader
    as_said(led.world.heard(member), A, B)


EXPORT, RENAME = "add the export", "rename the chart"


def conversation(model: ScriptedLLM) -> list[str]:
    """What the task agent of a scripted model was told: what is in the conversation it was last sent."""
    return [text for text in map(text_of, model.requests[-1]) if text]


@pytest.fixture
async def copied(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    """A commission carried on in a copy of its session, which another one holds.

    The copy is about to change something, and so to hand it back; or, with
    ``stuck``, to report that it cannot go on.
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


async def test_what_was_said_to_a_copy_is_said_to_the_session_it_comes_back_to(copied: Any) -> None:
    await add(copied.world, copied.id, A, A, B)
    copied.hands_back()
    await copied.world.status(copied.id, "queued")
    await add(copied.world, copied.id, C)
    copied.frees()
    await copied.world.status(copied.id, "done")
    # After what the copy found, in the order it was said.
    as_said(conversation(copied.model), "It is in chart.py.", A, A, B, C)


@lost(6, "handed back by a task agent and not taken by the copy as that hands the commission back")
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


@turned_round(2, "what is told again of a copy that got stuck comes after the words that take it up")
@pytest.mark.parametrize("copied", ["stuck"], indirect=True)
async def test_what_was_said_to_a_copy_that_got_stuck_is_said_as_it_is_taken_up_in_the_session(copied: Any) -> None:
    await add(copied.world, copied.id, A, B)
    copied.hands_back()
    await copied.world.status(copied.id, "blocked")
    copied.frees()
    await copied.world.released()
    await add(copied.world, copied.id, "go on")
    await copied.world.status(copied.id, "done")
    as_said(conversation(copied.model), A, B, "go on")


# -- the user has it do something else instead --------------------------------


@runtimes(BUILTIN)
async def test_what_the_user_has_it_do_instead(world: World) -> None:
    """What it had not taken yet goes with what it was at; what is said after that is said after it."""
    world.script(held(), held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    assert await world.host.task_agents.redirect(commission_id, C)
    await add(world, commission_id, B)
    await world.at_turn(2)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), C, B)
    assert told_in(world.heard(), A) == []


# -- the ledger cannot be read as a turn ends ---------------------------------


def _unread_as_its_turn_fails(world: World, *, said_first: tuple[str, ...] = ()) -> None:
    """What the end of the first turn means cannot be made out; ``said_first``: said once it is over and before the host heard of that."""
    agents, ledger = world.host.task_agents, world.host.ledger
    get, handles, broken = ledger.get, agents._handle, []
    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.0,))

    async def once_unread(commission_id: str) -> Any:
        if broken and len(broken) < 3:
            broken.append(commission_id)
            raise RuntimeError("the ledger cannot be read")
        return await get(commission_id)

    async def handled(event: dict[str, Any]) -> None:
        if event.get("type") == "ended" and event.get("reason") == "error" and not broken:
            (commission_id,) = agents.running
            await add(world, commission_id, *said_first)
            broken.append(commission_id)
        await handles(event)

    world.monkeypatch.setattr(ledger, "get", once_unread)
    world.monkeypatch.setattr(agents, "_handle", handled)


@runtimes(marked={BUILTIN: turned_round(3, "left in the runtime's own queue by the turn that failed, it comes after what sets the next one going")})
async def test_what_waits_where_the_ledger_cannot_be_read_as_a_turn_fails(world: World) -> None:
    _unread_as_its_turn_fails(world)
    world.script(held("fails"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, A)
    world.let_go()
    if world.name == BUILTIN:
        await world.at_rest(commission_id)
        world.script()
        await add(world, commission_id, B)
    await world.status(commission_id, "done")
    as_said(world.heard(), A, *([B] if world.name == BUILTIN else []))


@runtimes(DSH, ACP, OUTSIDE, marked=dict.fromkeys((DSH, ACP, OUTSIDE), twice(3, "said as its turn was over and the host had not heard so yet")))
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
