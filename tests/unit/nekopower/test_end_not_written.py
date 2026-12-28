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
NO_LOGO = "there is no logo"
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


async def test_what_it_came_to_is_told_where_the_ledger_comes_to_itself_as_it_is_given_up_on(world: World) -> None:
    """It takes that it failed by then, and would take that it is done: which it is."""
    from nekopower.host.task_agents import _END_LOOKS, _LOOKS

    agents, well = world.host.task_agents, []
    writes, gives_up = agents._reporter.transition, agents._given_up_on

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if not well:
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def giving_up(session: Any, event: dict[str, Any]) -> bool:
        if event.get(_LOOKS, 0) >= _END_LOOKS:
            well.append(True)
        return await gives_up(session, event)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(agents, "_given_up_on", giving_up)
    world.script(Turn("works", says=FIXED))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done", "failed")
    await world.released()
    assert ((await world.host.ledger.get(commission_id)).status, await told(world)) == ("done", [FIXED])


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


def said_as_it_is_looked_at_again(world: World, status: str, on_record: str, says: Any) -> tuple[list[str], list[Any]]:
    """Have how a run ended not be written at first, and the user begin to say something as that is given up on for the moment.

    What they say comes to be on record as that is looked at again: just
    before how it ended is, at the same moment, or once it is, as its
    session is closed or before. Returns how often it was tried, and their
    saying it.
    """
    agents, ledger, saying, tried = world.host.task_agents, world.host.ledger, [], []
    begun, goes_on = asyncio.Event(), asyncio.Event()
    writes, gets, collects, closes = agents._reporter.transition, ledger.get, agents._collect_report_media_artifacts, agents._close_session

    async def held_back() -> None:
        if saying and asyncio.current_task() is saying[0] and not goes_on.is_set():
            begun.set()
            await goes_on.wait()

    async def said() -> None:
        goes_on.set()
        await asyncio.wait_for(asyncio.shield(saying[0]), 10)

    async def getting(commission_id: str) -> Any:
        found = await gets(commission_id)
        if on_record != "with-that":
            # At work still, as whoever says it sees it.
            await held_back()
        return found

    def putting(puts: Any) -> Any:
        async def put(*args: Any, **more: Any) -> Any:
            row = await puts(*args, **more)
            # On record, and whoever says it does not know yet.
            await held_back()
            return row

        return put

    async def writing(commission_id: str, to: str, **values: Any) -> Any:
        if to != status or goes_on.is_set():
            return await writes(commission_id, to, **values)
        if len(tried) < AT_ONCE:
            tried.append(to)
            if len(tried) == AT_ONCE:
                world.script()
                saying.append(asyncio.ensure_future(says(commission_id)))
                await begun.wait()
            raise OSError("the disk is full")
        if on_record == "with-that":
            # (Written with nobody having waited to hear of it.)
            await said()
        moved = await writes(commission_id, to, **values)
        if on_record == "after-that":
            await said()
        return moved

    async def collecting(*args: Any, **more: Any) -> Any:
        # (Nothing else takes time between this and how it ended being written.)
        if len(tried) == AT_ONCE and not goes_on.is_set():
            if on_record == "before-that":
                await said()
            elif on_record == "with-that":
                asyncio.get_running_loop().call_later(0.05, goes_on.set)
        return await collects(*args, **more)

    async def closing(session: Any) -> None:
        if on_record == "as-it-is-closed" and not goes_on.is_set():
            await said()
        await closes(session)

    world.monkeypatch.setattr(ledger, "get", getting)
    world.monkeypatch.setattr(ledger, "to_tell_add", putting(ledger.to_tell_add))
    world.monkeypatch.setattr(ledger, "to_tell_answer", putting(ledger.to_tell_answer))
    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", collecting)
    world.monkeypatch.setattr(agents, "_close_session", closing)
    return tried, saying


async def stood(world: World, commission_id: str) -> list[str]:
    """How it has stood so far, by what is on record."""
    return [event.payload["to"] for event in await world.host.ledger.events(commission_id) if event.type == "status"]


@pytest.mark.parametrize("on_record", ["before-that", "with-that", "after-that", "as-it-is-closed"])
@pytest.mark.parametrize(
    ("turn", "status"), [("goes_away", "failed"), ("fails", "failed"), ("is_stuck", "blocked"), ("is_stuck_and_fails", "blocked")],
)
async def test_what_the_user_says_as_a_worse_end_is_put_down_at_last(world: World, turn: str, status: str, on_record: str) -> None:
    """Whichever comes first, they are not made to say it again."""
    if world.name == BUILTIN and turn in ("goes_away", "is_stuck_and_fails"):
        pytest.skip("it is worked on in no process of its own, and its turn is over with that report")
    tried, saying = said_as_it_is_looked_at_again(world, status, on_record, lambda of: world.host.tell(of, A))
    world.script(Turn(turn, says=STUCK))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    await world.released()
    assert (len(tried), await saying[0], told_in(world.heard(), A)) == (AT_ONCE, True, [A])
    # And they are told that it failed, or is stuck, only where it stood so by the time they said it.
    assert (status in await stood(world, commission_id)) == (on_record in ("after-that", "as-it-is-closed"))


@pytest.mark.parametrize("on_record", ["before-that", "with-that", "after-that", "as-it-is-closed"])
@pytest.mark.parametrize("says", ["answers", "has-it-do-something-else"])
async def test_what_they_answer_or_have_it_do_instead_then(world: World, says: str, on_record: str) -> None:
    """The same; but for one that is over by the time it is on record, that is no answer to anything and nothing it can do instead: they are told so."""
    if (world.name == ACP) != (says == "answers"):
        pytest.skip("nothing is said there after it asks" if says == "answers" else "it is not to be redirected")
    tried, saying = said_as_it_is_looked_at_again(
        world, "failed", on_record, lambda of: world.host.tell(of, A) if says == "answers" else world.host.task_agents.redirect(of, A),
    )
    world.script("asks_and_fails" if says == "answers" else "fails")
    commission_id = await world.dispatch()
    if on_record in ("before-that", "with-that"):
        await world.status(commission_id, "done")
        await world.released()
        assert (await saying[0], told_in(world.heard(), A), "failed" in await stood(world, commission_id)) == (True, [A], False)
    else:
        await world.failed(commission_id)
        assert (await saying[0], world.host.task_agents._untold.of(commission_id)) == (False, ())
    assert len(tried) == AT_ONCE


async def test_one_that_was_stuck_before_its_run_failed_is_taken_up_again_with_what_the_user_says(world: World) -> None:
    """Which waits for the session it is in to be gone: that is not kept for them to say it there."""
    if world.name == BUILTIN:
        pytest.skip("its turn is over with that report")
    agents, saying, tried = world.host.task_agents, [], []
    writes = agents._reporter.transition

    async def writing(commission_id: str, to: str, **values: Any) -> Any:
        if to == "failed" and len(tried) < AT_ONCE:
            tried.append(to)
            if len(tried) == AT_ONCE:
                world.script()
                saying.append(await world.host.tell(commission_id, A))
            raise OSError("the disk is full")
        return await writes(commission_id, to, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.script(Turn("is_stuck_and_fails", says=STUCK))
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    await world.released()
    assert (len(tried), saying, told_in(world.heard(), A)) == (AT_ONCE, [True], [A])


@pytest.mark.parametrize("said", ["before-it-is-looked-at-again", "as-it-is-looked-at-again"])
async def test_one_that_is_stuck_on_its_account_is_at_work_again_with_what_the_user_says(world: World, said: str) -> None:
    """It was down as stuck before that, and stands so until the other is on record: never between the two, with nobody to start it."""
    from nekopower.host.runtimes import RuntimeUnavailable

    if world.name == BUILTIN:
        pytest.skip("its turn is over with that report")
    agents, ledger, saying, tried = world.host.task_agents, world.host.ledger, [], []
    writes, collects = agents._reporter.transition, agents._collect_report_media_artifacts

    async def writing(commission_id: str, to: str, **values: Any) -> Any:
        if to == "blocked" and "blocked" in await stood(world, commission_id) and len(tried) < AT_ONCE:
            tried.append(to)
            if len(tried) == AT_ONCE and said == "before-it-is-looked-at-again":
                world.script(Turn("is_stuck", says=NO_LOGO))
                saying.append(await world.host.tell(commission_id, A))
            raise OSError("the disk is full")
        return await writes(commission_id, to, **values)

    async def collecting(commission: Any, *args: Any, **more: Any) -> Any:
        if len(tried) == AT_ONCE and not saying:
            world.script(Turn("is_stuck", says=NO_LOGO))
            saying.append(await world.host.tell(commission.id, A))
        return await collects(commission, *args, **more)

    world.monkeypatch.setattr(agents, "_stuck_on_account", lambda session, _event: RuntimeUnavailable(
        session.runtime_name, "out of credit", "account_quota",
    ))
    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", collecting)
    world.script(Turn("is_stuck_and_fails", says=STUCK))
    commission_id = await world.dispatch()

    async def is_stuck_on_that() -> bool:
        return any(NO_LOGO in text for text in await told(world))

    # (Not once its session is gone: it is taken up again in another a moment after that.)
    await wait_until(is_stuck_on_that, timeout=30, what="its being at work again, and stuck on something else")
    await world.released()
    assert (saying, told_in(world.heard(), A), len(tried)) == ([True], [A], AT_ONCE)
    # And what it is stuck on since then is not taken for the account, which it was not put down as stuck on.
    stuck = await ledger.get(commission_id)
    assert (stuck.status, await agents.stuck_on_runtime(stuck)) == ("blocked", None)
    assert "runtime_unavailable" not in [event.type for event in await ledger.events(commission_id)]


@pytest.mark.parametrize("where", ["as-how-it-stands-is-read", "as-its-files-are-gathered"])
async def test_the_session_it_is_taken_up_in_meanwhile_is_not_closed(world: World, where: str) -> None:
    """The one its run failed in is gone by then, as one that is idle is closed by its runtime; the other has the same id."""
    agents, ledger, saying, over, looking = world.host.task_agents, world.host.ledger, [], asyncio.Event(), []
    writes, gets, collects, acts = agents._reporter.transition, ledger.get, agents._collect_report_media_artifacts, agents._act_on_end

    async def acting(*args: Any) -> None:
        looking.append(asyncio.current_task())
        try:
            await acts(*args)
        finally:
            looking.pop()

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "failed" and not over.is_set():
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    async def said(commission_id: str) -> None:
        # (By whoever looks at that end again, and not by who else reads the same.)
        if over.is_set() and not saying and asyncio.current_task() in looking:
            saying.append(None)
            world.script()
            saying[0] = await world.host.tell(commission_id, A)
            await wait_until(
                lambda: (live := agents._sessions.get(commission_id)) is not None and live.ready, timeout=30, what="its being taken up",
            )

    async def getting(commission_id: str) -> Any:
        found = await gets(commission_id)
        if where == "as-how-it-stands-is-read":
            await said(commission_id)
        return found

    async def collecting(commission: Any, *args: Any, **more: Any) -> Any:
        if where == "as-its-files-are-gathered":
            await said(commission.id)
        return await collects(commission, *args, **more)

    world.monkeypatch.setattr(agents, "_act_on_end", acting)
    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.monkeypatch.setattr(ledger, "get", getting)
    world.monkeypatch.setattr(agents, "_collect_report_media_artifacts", collecting)
    world.script(Turn("fails"))
    commission_id = await world.dispatch()
    await wait_until(lambda: any(live.held_end for live in agents._sessions.values()), timeout=30, what="its end being held")
    (session,) = agents._sessions.values()
    await agents._runtime_of(session).close(session.session_id)
    await world.released()
    over.set()
    await world.status(commission_id, "done", "failed", "cancelled")
    await world.released()
    assert (saying, told_in(world.heard(), A), (await stood(world, commission_id))[-1]) == ([True], [A], "done")


async def test_no_more_is_waited_for_than_tells_that_it_goes_on(world: World) -> None:
    """Whoever handles the events of every task agent is not held up by all that is said to one of them."""
    agents, loop, said = world.host.task_agents, asyncio.get_running_loop(), []
    first, later = loop.create_future(), loop.create_future()
    world.monkeypatch.setitem(agents._being_put_down, "c1", {first, later})
    loop.call_soon(lambda: said.append(A) or first.set_result(None))
    await asyncio.wait_for(agents._all_put_down("c1", lambda: bool(said)), 5)
    assert said == [A] and not later.done()


async def held_end(world: World, *statuses: str) -> tuple[Any, asyncio.Event]:
    """Have a run end, and how it ended wait to be written until the event is set; returns its session between two looks at that."""
    agents, writable = world.host.task_agents, asyncio.Event()
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status in statuses and not writable.is_set():
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.5)
    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.5)
    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    await wait_until(
        lambda: any(live.held_end and not live.settling for live in agents._sessions.values()), timeout=30, what="its end being held",
    )
    (session,) = agents._sessions.values()
    return session, writable


def its_process_dies(world: World, session: Any) -> None:
    world.host.task_agents._runtime_of(session)._sessions[session.session_id].process.connection.kill()


@pytest.mark.parametrize(
    ("turn", "status", "says"),
    [
        (Turn("works", says=FIXED), "done", [FIXED]), (Turn("reports", says=FIXED), "done", [FIXED]),
        (Turn("is_stuck", says=STUCK), "blocked", [STUCK]), (Turn("fails"), "failed", ["out of sorts"]), (Turn("stops"), "cancelled", []),
    ],
    ids=["done", "reported", "stuck", "failed", "stopped"],
)
async def test_how_it_ended_stands_though_its_process_goes_before_that_is_written(
    world: World, turn: Turn, status: str, says: list[str],
) -> None:
    """What it came to is what the user is told, and not that a process went away which had nothing left to do."""
    if world.name == BUILTIN:
        pytest.skip("it is worked on in no process of its own")
    world.script(turn)
    commission_id, (session, writable) = (await asyncio.gather(world.dispatch(), held_end(world, status)))
    its_process_dies(world, session)
    await world.released()
    writable.set()
    await world.status(commission_id, status)
    words = await told(world)
    assert len(words) == len(says) and all(each in word for each, word in zip(says, words))
    assert (await world.host.ledger.get(commission_id)).status_reason != "the runtime process exited"


async def test_a_question_is_put_though_the_process_that_asked_goes_before_that_is_written(world: World) -> None:
    """And its answer takes the commission up again."""
    if world.name == BUILTIN:
        pytest.skip("it is worked on in no process of its own")
    ledger, writable = world.host.ledger, asyncio.Event()
    moves = ledger.transition

    async def moving(commission_id: str, status: str, **values: Any) -> Any:
        if status == "waiting_user" and not writable.is_set():
            raise OSError("the disk is full")
        return await moves(commission_id, status, **values)

    world.monkeypatch.setattr(ledger, "transition", moving)
    world.script("asks")
    commission_id, (session, _writable) = await asyncio.gather(world.dispatch(), held_end(world))
    its_process_dies(world, session)
    await world.released()
    writable.set()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == [A]


@pytest.mark.parametrize("then", ["the-user-says-more", "it-reports-again"])
async def test_what_it_reported_done_is_told_though_it_went_on_before_that_was_written(world: World, then: str) -> None:
    """With what comes of that, as what it reports before it knows of all that was said is."""
    agents = world.host.task_agents
    world.script(Turn("reports", says=FIXED))
    commission_id, (session, writable) = await asyncio.gather(world.dispatch(), held_end(world, "done"))
    last = "and it is blue"
    if then == "the-user-says-more":
        world.script(Turn("works", says=last))
        assert await world.host.tell(commission_id, A)
        await world.at_turn(2)
    else:
        of = {"session_id": session.session_id, "given": session.sent}
        for event in ({"type": "report", "status": "ready", "summary": last}, {"type": "ended", "reason": "completed", "text": "", "inputs": session.sent}):
            agents._events.put_nowait({**event, **of})
        await agents.settle()
    writable.set()
    await world.status(commission_id, "done")
    await world.released()
    (said,) = await told(world)
    assert (said.count(FIXED), said.count(last)) == (1, 1) and said.index(FIXED) < said.index(last)


async def test_the_end_of_an_earlier_run_is_not_looked_at_for_ever(world: World) -> None:
    """Another run came after it, whose end was put on record, and the session is gone with that."""
    from nekopower.host.task_agents import _DUE

    agents, looked = world.host.task_agents, []
    looks = agents._stands_by_now
    world.monkeypatch.setattr(agents, "_stands_by_now", lambda *of: looked.append(of) or looks(*of))
    world.script(Turn("works", says=FIXED))
    commission_id, (session, writable) = await asyncio.gather(world.dispatch(), held_end(world, "done"))
    world.script("fails")
    assert await world.host.tell(commission_id, A)
    await world.failed(commission_id)
    # Looked at a last time by now, or a moment later.
    await wait_until(lambda: _DUE not in (session.held_end or {}), what="nobody coming by for it any more")
    await agents.settle()
    assert session.unwritten == []
    writable.set()
    # (Longer than it would be before it is looked at again.)
    times = len(looked)
    await asyncio.sleep(0.8)
    assert len(looked) == times and (await world.host.ledger.get(commission_id)).status == "failed"


async def test_one_that_is_stuck_is_not_done_for_what_the_user_said_and_took_back(world: World) -> None:
    """They said it as that it is stuck was tried again: that is not written over it, and stands once they have it back."""
    if world.name == BUILTIN:
        pytest.skip("its turn is over with that report")
    agents, taking = world.host.task_agents, []
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "blocked" and not taking:
            assert await world.host.tell(commission_id, A)
            (seq,) = await world.host.ledger.unheard(commission_id)
            taking.append(asyncio.ensure_future(world.host.take_back(commission_id, seq)))
            raise OSError("the disk is full")
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)
    world.script(Turn("is_stuck_early", says=STUCK))
    commission_id = await world.dispatch()
    await wait_until(lambda: taking and taking[0].done(), timeout=30, what="its being taken back")
    world.let_end()
    await world.status(commission_id, "blocked", "done")
    await world.released()
    assert (taking[0].result(), (await world.host.ledger.get(commission_id)).status, await told(world)) == (True, "blocked", [STUCK])


async def test_what_its_session_turned_away_once_is_said_before_it_is_down_as_failed(world: World) -> None:
    """They were told that it is passed on: that it failed is not written before that was tried again."""
    world.script("fails")
    commission_id, (session, writable) = await asyncio.gather(world.dispatch(), held_end(world, "failed"))
    refused = world.refuses_next()
    world.script()
    assert await world.host.tell(commission_id, A)
    await wait_until(refused, what="it being turned away")
    writable.set()
    await world.status(commission_id, "done", "failed")
    await world.released()
    assert ((await world.host.ledger.get(commission_id)).status, told_in(world.heard(), A)) == ("done", [A])


@pytest.mark.parametrize("then", ["says-more", "stops-it"])
async def test_one_that_is_to_go_on_elsewhere_and_cannot_be_queued_for_a_while(world: World, then: str) -> None:
    if world.name == BUILTIN:
        pytest.skip("it is worked on in no process of its own")
    ledger, tried = world.host.ledger, []
    moves = ledger.transition

    async def moving(commission_id: str, status: str, **values: Any) -> Any:
        if status == "queued":
            tried.append(status)
            if len(tried) <= 6:
                raise OSError("the disk is full")
        return await moves(commission_id, status, **values)

    world.monkeypatch.setattr(ledger, "transition", moving)
    world.script("goes_away")
    commission_id = (await asyncio.gather(world.dispatch(), held_end(world, "failed")))[0]
    world.script()
    assert await world.host.tell(commission_id, A)
    await wait_until(lambda: tried, timeout=30, what="its being queued again")
    if then == "stops-it":
        await world.host.abort(commission_id)
        await world.status(commission_id, "cancelled")
        assert told_in(world.heard(), A) == []
    else:
        assert await world.host.tell(commission_id, "keep the logo")
        await world.status(commission_id, "done")
        assert told_in(world.heard(), A, "keep the logo") == [A, "keep the logo"]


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
    session.report_left = ({"type": "report", "status": "ready", "summary": FIXED, "create_pr": True}, frozenset())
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
