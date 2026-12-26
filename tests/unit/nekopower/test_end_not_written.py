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

"""A run is over, and how its commission ends cannot be put on record this moment: it ends all the same, once, and lets its place go.

The host and the drivers are the real ones (``untold_world.py``). What fails
is the one write that says how the commission stands.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest

from tests.unit.nekopower.host_fakes import outbox, wait_until
from tests.unit.nekopower.untold_world import ACP, BUILTIN, Turn, World, held, told_in

pytestmark = pytest.mark.integration_serial

A, FIXED, STUCK = "make it blue", "the footer is fixed", "the footer is not mine to change"
# As often as an end is tried before it is left to be looked at again.
AT_ONCE = 3


@pytest.fixture(params=[BUILTIN, ACP])
async def world(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    # (Nothing here is about how long the pauses are.)
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.02)
    made = World(request.param, tmp_path, monkeypatch)
    await made.open()
    yield made
    await made.aclose()


def unwritten(world: World, *statuses: str, times: float) -> list[str]:
    """Have the ledger not take that a commission becomes one of these, so many times; returns what it was asked."""
    reporter, tried = world.host.task_agents._reporter, []
    writes = reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status in statuses:
            tried.append(status)
            if len(tried) <= times:
                raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(reporter, "transition", writing)
    return tried


async def told(world: World) -> list[str]:
    """What the user is told came of it, each time they are."""
    return [row.payload["text"] for row in await outbox(world.host, "task_result")]


@pytest.mark.parametrize("times", [1, AT_ONCE + 1], ids=["once", "for-a-while"])
async def test_it_is_done_all_the_same(world: World, times: int) -> None:
    tried = unwritten(world, "done", times=times)
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    await world.released()
    assert (len(tried), await told(world), world.turns()) == (times + 1, [FIXED], 1)


async def test_what_can_never_be_written_is_not_left_at_work(world: World) -> None:
    unwritten(world, "done", times=float("inf"))
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    failed = await world.status(commission_id, "failed")
    await world.released()
    assert failed.status_reason == "what came of it could not be put on record"
    assert len(await told(world)) == 1


async def test_what_the_user_says_as_it_is_given_up_on_is_told_all_the_same(world: World) -> None:
    """They were told that it is passed on: the commission is not put down as failed over that."""
    agents, saying = world.host.task_agents, []
    writes, fails = agents._reporter.transition, agents._fail

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "done" and not saying:
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def failing(commission_id: str, *args: Any, **values: Any) -> Any:
        if not saying:
            saying.append(await world.host.tell(commission_id, A))
        return await fails(commission_id, *args, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(agents, "_fail", failing)
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done", "failed")
    await world.released()
    assert (saying, told_in(world.heard(), A), len(await told(world))) == ([True], [A], 1)
    assert (await world.host.ledger.get(commission_id)).status == "done"


async def test_a_ledger_that_takes_nothing_for_long_is_waited_for(world: World) -> None:
    """Longer than it takes to give up on an end that alone cannot be written: that it failed is not to be written either."""
    from nekopower.host.task_agents import _END_LOOKS

    tried = unwritten(world, "done", "failed", times=2 * AT_ONCE * (_END_LOOKS + 2))
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done", "failed")
    await world.released()
    assert {*tried} == {"done", "failed"} and len(await told(world)) == 1


@pytest.mark.parametrize("at_try", [1, AT_ONCE], ids=["between-two-tries", "before-it-is-looked-at-again"])
async def test_what_the_user_says_meanwhile_is_told_before_it_is_done(world: World, at_try: int) -> None:
    """They are not kept waiting for that to be written, and it is not put down as done with what they said unheard."""
    reporter, saying, tried = world.host.task_agents._reporter, [], []
    writes = reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "done":
            tried.append(status)
            if len(tried) == at_try:
                saying.append(asyncio.ensure_future(world.host.tell(commission_id, A)))
            if not (saying and saying[0].done()):
                raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(reporter, "transition", writing)
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    await world.released()
    assert await saying[0] is True
    assert (told_in(world.heard(), A), world.turns(), len(await told(world))) == ([A], 2, 1)


async def test_one_that_is_stuck_is_not_put_down_as_done(world: World) -> None:
    """It reported that; its run is over before that could be written, and an end with no such report would mean that it is done."""
    unwritten(world, "blocked", times=AT_ONCE + 1)
    world.script(Turn("is_stuck", says=STUCK))
    commission_id = await world.dispatch()
    await world.status(commission_id, "blocked", "done")
    await world.released()
    assert (await world.host.ledger.get(commission_id)).status == "blocked" and await told(world) == [STUCK]


async def test_one_that_asked_the_user_something_is_not_put_down_as_done(world: World) -> None:
    ledger, failed = world.host.ledger, []
    moves = ledger.transition

    async def not_once(commission_id: str, status: str, **values: Any) -> Any:
        if status == "waiting_user" and not failed:
            failed.append(status)
            raise OSError("the disk is full")
        return await moves(commission_id, status, **values)

    world.monkeypatch.setattr(ledger, "transition", not_once)
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user", "done")
    assert failed and (await ledger.get(commission_id)).status == "waiting_user"
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == [A]


async def test_what_the_user_says_as_that_is_asked_after_all_is_the_answer(world: World) -> None:
    """Taken in as something said to one at work, it would wait behind the question until they answer that as well."""
    agents, ledger, tried, saying, held_up = world.host.task_agents, world.host.ledger, [], [], []
    moves, waits = ledger.transition, agents._landing_end_written

    async def moving(commission_id: str, status: str, **values: Any) -> Any:
        if status == "waiting_user":
            tried.append(status)
            if len(tried) == 1:
                raise OSError("the disk is full")
            saying.append(asyncio.ensure_future(world.host.tell(commission_id, A)))
            await wait_until(lambda: held_up or saying[0].done(), what="that being said")
        return await moves(commission_id, status, **values)

    async def waited(of: str) -> None:
        if of in agents._landing_ends:
            held_up.append(of)
        await waits(of)

    world.monkeypatch.setattr(ledger, "transition", moving)
    world.monkeypatch.setattr(agents, "_landing_end_written", waited)
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    assert (len(tried), await saying[0], told_in(world.heard(), A)) == (2, True, [A])


async def test_a_run_that_failed_lets_its_place_go(world: World) -> None:
    tried = unwritten(world, "failed", times=AT_ONCE + 1)
    world.script("fails")
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    assert (len(tried), len(await told(world))) == (AT_ONCE + 2, 1)
    await world.goes_on(commission_id)


@pytest.mark.parametrize("at_try", [1, AT_ONCE], ids=["between-two-tries", "before-it-is-looked-at-again"])
async def test_what_the_user_says_as_its_process_is_gone_is_told_to_the_next(world: World, at_try: int) -> None:
    """Nothing begins another run in one that is gone: it is let go, and its commission taken up again with that. What it started goes on."""
    if world.name == BUILTIN:
        pytest.skip("it is worked on in no process of its own")
    agents, saying, tried = world.host.task_agents, [], []
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "failed" and commission_id == of and len(tried) < AT_ONCE:
            tried.append(status)
            if len(tried) == at_try:
                saying.append(asyncio.ensure_future(world.host.tell(commission_id, A)))
                await asyncio.sleep(0)
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.script(held("goes_away"))
    of = commission_id = await world.dispatch()
    await world.at_turn(1)
    child, _made = await world.host.ledger.create(
        lanlan_name="Lan", title="read the pages", dispatch_text="read the pages", source="task_agent", route="task_agent",
        parent_id=commission_id, status="working",
    )
    world.let_go_to()
    await world.at_turn(2)
    assert (await world.host.ledger.get(child.id)).status == "working"
    await world.host.ledger.transition(child.id, "done", reason="it is done")
    await world.host.task_agents._tell_parent(await world.host.ledger.get(child.id), "completed", "")
    await world.status(commission_id, "done")
    await world.released()
    assert (await saying[0], told_in(world.heard(), A)) == (True, [A])


async def test_a_failure_that_is_looked_at_again_is_counted_once(world: World) -> None:
    """With each look the pause before the next start in its session would double, and one error be many."""
    agents, starts, errors = world.host.task_agents, [], []
    notes = agents._start_failed
    world.monkeypatch.setattr(agents, "_start_failed", lambda *args: starts.append(args) or notes(*args))
    world.monkeypatch.setattr(agents, "_record_token_tracker_error", lambda **values: errors.append(values))
    tried = unwritten(world, "failed", times=2 * AT_ONCE)
    world.script("fails")
    ends = agents._act_on_end

    async def as_it_began(session: Any, event: dict[str, Any]) -> None:
        # (As where the host could not say that it may be worked on, or its model turned it down.)
        event.update({"inputs": 0, "model_error": True, "error_kind": "server"})
        session.opening_sent = True
        await ends(session, event)

    world.monkeypatch.setattr(agents, "_act_on_end", as_it_began)
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    kinds = [event.type for event in await world.host.ledger.events(commission_id)]
    assert len(tried) == 2 * AT_ONCE + 1
    assert (len(starts), len(errors), kinds.count("error_classified")) == (1, 1, 1)


async def test_what_was_reported_done_too_soon_is_told_once_though_its_row_could_not_be_written(world: World) -> None:
    """More was said to it by then, so it is a step on the way, and is kept as that: not acted on once more as its run ends."""
    if world.name == ACP:
        pytest.skip("its driver makes that of it itself")
    ledger, failed = world.host.ledger, []
    writes = ledger.append_event

    async def not_once(commission_id: str, kind: str, *args: Any, **values: Any) -> Any:
        if kind == "report" and not failed:
            failed.append(kind)
            raise OSError("the disk is full")
        return await writes(commission_id, kind, *args, **values)

    world.monkeypatch.setattr(ledger, "append_event", not_once)
    world.script(held("reports", says=FIXED), Turn("works", says="and it is blue"))
    commission_id = await world.dispatch()
    await world.at_turn(1)
    assert await world.host.tell(commission_id, A)
    world.let_go()
    await world.status(commission_id, "done")
    await world.released()
    (said,) = await told(world)
    assert failed and (said.count(FIXED), said.count("and it is blue")) == (1, 1)


async def test_a_report_that_is_acted_on_again_has_what_the_user_allowed_for_it(world: World) -> None:
    """Whether its pull request may be opened was asked, and is not asked a second time."""
    from nekopower.host.task_agents import _Session

    agents, allowed, landed = world.host.task_agents, lambda: True, []
    session = _Session("c1", session_id="s1", pr_repository="shop/site", pr_permit=allowed)

    async def fails(*_args: Any) -> None:
        raise OSError("the disk is full")

    async def lands(_session: Any, **how: Any) -> bool:
        landed.append(how["pr_permit"])
        return True

    async def well(*_args: Any) -> None:
        return None

    world.monkeypatch.setattr(agents, "_lands_first", lands)
    session.report_left = ({"type": "report", "status": "ready", "summary": FIXED, "create_pr": True}, session.sent)
    world.monkeypatch.setattr(agents, "_takes_its_question_back", fails)
    with pytest.raises(OSError):
        await agents._reported_after_all(session)
    world.monkeypatch.setattr(agents, "_takes_its_question_back", well)
    await agents._reported_after_all(session)
    assert landed == [allowed] and session.pr_permit is None


@pytest.mark.parametrize("how", ["fails", "is_stuck"])
async def test_what_the_user_says_as_a_worse_end_is_tried_again_is_told_all_the_same(world: World, how: str) -> None:
    """They were told that it is passed on, and are not made to say it again: that it failed, or is stuck, is not written over it."""
    agents, saying = world.host.task_agents, []
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status in ("failed", "blocked") and not saying:
            saying.append(await world.host.tell(commission_id, A))
            # (What made it fail is over by then.)
            world.script()
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def waits_no_longer(*_args: Any) -> None:
        # (Said as that is being written, it would wait for how it comes out: here that is what fails.)
        return None

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(agents, "_landing_end_written", waits_no_longer)
    world.monkeypatch.setattr(agents, "_nothing_more_said", lambda _of: contextlib.nullcontext())
    world.script(Turn(how, says=STUCK))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done", "failed", "blocked")
    await world.released()
    assert (await world.host.ledger.get(commission_id)).status == "done"
    assert (saying, told_in(world.heard(), A)) == ([True], [A])


async def test_a_session_that_went_meanwhile_leaves_its_commission_to_be_ended(world: World) -> None:
    """As one that is idle is closed by its runtime: nobody else would come by to say how it ended."""
    agents, over = world.host.task_agents, asyncio.Event()
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "done" and not over.is_set():
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await wait_until(lambda: any(live.held_end for live in agents._sessions.values()), timeout=30, what="its end being held")
    (session,) = agents._sessions.values()
    await agents._runtime_of(session).close(session.session_id)
    await world.released()
    over.set()
    await world.status(commission_id, "done")
    assert (await told(world), world.turns()) == ([FIXED], 1)
