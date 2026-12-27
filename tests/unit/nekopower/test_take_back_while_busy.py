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

"""What the user takes back while a task agent is at work is never heard by it; what cannot be had back is said as it would have been.

Two things have to say so before the user is told that it is taken back: the
runtime, that the agent never comes to it, and the ledger. In every runtime
(``untold_world.py``), and with whatever comes in between.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from nekopower.host.task_agents import _Session
from nekopower.host.task_agents.untold import SENT_AT_MOST, Given, Word, given_as, withdrawn
from tests.unit.nekopower.host_fakes import outbox, wait_until
from tests.unit.nekopower.test_untold_guards import (  # noqa: F401 - the fixture is used by its name
    A,
    B,
    BLUE,
    C,
    FIXED,
    FOUND,
    _rows,
    add,
    as_said,
    hands_back,
    runtimes,
    world,
)
from tests.unit.nekopower.untold_world import ACP, BUILTIN, DSH, Turn, World, held, told_in

pytestmark = pytest.mark.integration_serial


async def seq_of(world: World, commission_id: str, text: str) -> int:
    return [event.seq for event in await world.host.ledger.events(commission_id) if event.type == "told" and event.payload["text"] == text][-1]


async def take_back(world: World, commission_id: str, text: str) -> bool:
    return await answer(world, commission_id, text) == "back"


async def shown(world: World, commission_id: str) -> list[str]:
    """What a page shows as not heard yet: by the journal the same as by the ledger, which what can be had back goes by."""
    session_id = (await world.host.ledger.get(commission_id)).session_id
    while True:
        # (Read one after the other: what is put down in between is in one of them alone. What stands so on both sides of it is of one moment.)
        before = await world.host.ledger.unheard(commission_id)
        page = await world.host.journal.page(session_id, before=None, limit=200)
        unheard = await world.host.ledger.unheard(commission_id)
        if before == unheard:
            break
    marked = [entry for entry in page["entries"] if entry.get("unheard")]
    assert sorted(int(entry["id"].rpartition(":")[2]) for entry in marked) == sorted(unheard)
    return [entry["text"] for entry in marked]


async def answer(world: World, commission_id: str, text: str, *, seq: int | None = None) -> str:
    """What the user is told as they take it back, by a page or past it (``/take-back``): ``back``, ``kept`` (it is heard) or ``begun``.

    Nothing that is not shown as not heard is ever had back; and of what is shown so it is never said that it has begun.
    """
    seq = await seq_of(world, commission_id, text) if seq is None else seq
    marked = text in await shown(world, commission_id)
    took = await world.host.take_back(commission_id, seq)
    said = "back" if took else "kept" if seq in await world.host.ledger.unheard(commission_id) else "begun"
    assert marked or said == "begun", said
    return said


async def busy(world: World, *said: str, turn: str | None = None, then: tuple[str, ...] = ()) -> str:
    """One that is at its first turn, with this said to it since."""
    world.script(turn or held(), *then)
    commission_id = await world.dispatch()
    await world.at_turn(1)
    await add(world, commission_id, *said)
    # (Handed to the runtime, not only on its way there.)
    await wait_until(lambda: len(session(world).given) == 1 + len(said), what="all of it being with the runtime")
    return commission_id


def session(world: World) -> Any:
    (found,) = world.host.task_agents._sessions.values()
    return found


async def states(world: World, commission_id: str) -> dict[str, tuple[str, str]]:
    """What became of each thing the user said, and why."""
    return {text: (state, reason) for text, state, reason in await _rows(world, commission_id, "text", "state", "reason")}


TAKEN_BACK = ("void", "the user took it back")


# -- it waits behind what the agent is at --------------------------------------


@runtimes()
@pytest.mark.parametrize("back", [(A,), (B,), (C,), (A, C), (C, B), (A, B, C)], ids=["first", "second", "last", "both-ends", "from-behind", "all"])
async def test_what_the_user_takes_back_while_it_is_at_work_is_never_heard(world: World, back: tuple[str, ...]) -> None:
    """What else was said is, each as itself; and the commission is over once that is through, though the last word of all was taken back."""
    commission_id = await busy(world, A, B, C)
    for text in back:
        assert await take_back(world, commission_id, text)
        # Not twice.
        assert not await take_back_again(world, commission_id, text)
    left = [text for text in (A, B, C) if text not in back]
    assert await world.host.ledger.unheard(commission_id) == [await seq_of(world, commission_id, text) for text in left]
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B, C) == left
    became = await states(world, commission_id)
    assert {text: became[text][0] for text in left} == dict.fromkeys(left, "taken") and all(became[text] == TAKEN_BACK for text in back)
    assert await world.host.ledger.unheard(commission_id) == [] and await world.unsaid(commission_id) == []
    # No turn is made for what is not to be said.
    assert world.turns() == (2 if left else 1)


async def take_back_again(world: World, commission_id: str, text: str) -> bool:
    (seq,) = [seq for seq, said in await _rows(world, commission_id, "event_seq", "text") if said == text]
    return await world.host.take_back(commission_id, seq)


@runtimes()
async def test_what_it_was_handed_is_not_to_be_had_back(world: World) -> None:
    """From the moment it is, though a driver hears only at the end of the turn that the agent has it: a page is told by then."""
    commission_id = await busy(world, A, then=(held(),))
    world.let_go_to(held())
    await world.at_turn(2)
    await wait_until(lambda: heard_of(world, commission_id), what="it being on record that it was handed that")
    assert not await take_back(world, commission_id, A)
    assert (await states(world, commission_id))[A][0] == ("taken" if world.name == BUILTIN else "waiting")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)
    # On record once.
    rows = await world.host.ledger.run(
        lambda conn: conn.execute("SELECT COUNT(*) FROM events WHERE commission_id = ? AND type = 'waits_no_more'", (commission_id,)).fetchone()[0]
    )
    assert rows == 1


async def heard_of(world: World, commission_id: str) -> bool:
    return await world.host.ledger.unheard(commission_id) == []


# -- one before it was taken back ----------------------------------------------


@runtimes()
async def test_what_it_takes_after_something_was_taken_back_is_known_for_what_it_is(world: World) -> None:
    """The runtime counted what it gave back: what comes behind keeps its number, here as there."""
    commission_id = await busy(world, A, B, C)
    assert await take_back(world, commission_id, B)
    assert [given.words[0].text if given.words else None for given in session(world).given][1:] == [A, None, C]
    world.let_go_to(held())
    await world.at_turn(2)
    await wait_until(lambda: heard_of(world, commission_id), what="the last being with it")
    if world.name == BUILTIN:
        became = await states(world, commission_id)
        assert (became[A][0], became[B], became[C][0]) == ("taken", TAKEN_BACK, "taken")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C)
    became = await states(world, commission_id)
    assert (became[A][0], became[B], became[C][0]) == ("taken", TAKEN_BACK, "taken")


@runtimes(BUILTIN, DSH, ACP)
async def test_what_was_taken_back_is_not_taken_for_acted_on_by_a_report_that_counts_it(world: World) -> None:
    """It knew of all up to the third as it reported: the second is not among what it did."""
    agents, told = world.host.task_agents, []
    notes = agents._note_what_became
    world.monkeypatch.setattr(agents, "_note_what_became", lambda of, event: (told.append(event), notes(of, event))[1])
    commission_id = await busy(world, A, B, C)
    assert await take_back(world, commission_id, B)
    world.let_go_to(Turn("reports", says=BLUE))
    await world.status(commission_id, "done")
    assert [event["given"] for event in told if event["type"] == "report"] == [4]
    as_said(world.heard(), A, C)
    became = await states(world, commission_id)
    assert became[B] == TAKEN_BACK and {became[A][0], became[C][0]} <= {"taken", "acted"}


@runtimes()
async def test_what_was_taken_back_is_not_said_again_with_what_a_failed_turn_left(world: World) -> None:
    commission_id = await busy(world, A, B, C, turn=held("fails"))
    assert await take_back(world, commission_id, B)
    world.let_go()
    await world.failed(commission_id)
    assert await world.unsaid(commission_id) == [A, C]
    # What is left is said as it goes on, and is not to be had back any more: nobody could tell for sure that it was not handed on.
    assert await shown(world, commission_id) == [] and await answer(world, commission_id, A) == "begun"
    world.full()
    await add(world, commission_id, "go on")
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    assert await shown(world, commission_id) == ["go on"] and await answer(world, commission_id, A) == "begun"
    world.script()
    world.room()
    await world.status(commission_id, "done")
    as_said(world.heard(), A, C, "go on")


@runtimes(DSH, ACP)
async def test_what_an_agent_was_handed_in_a_turn_that_failed_is_not_to_be_had_back_as_it_goes_on(world: World) -> None:
    """It is told it again, not being known to have it; but it may have it in its session, and go by it whatever the user was told."""
    commission_id = await busy(world, A)
    world.let_go_to(held("fails"))
    await world.at_turn(2)
    await wait_until(lambda: heard_of(world, commission_id), what="it being on record that it was handed that")
    world.let_go()
    await world.failed(commission_id)
    assert await world.unsaid(commission_id) == [A]
    world.full()
    await add(world, commission_id, B)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    assert await world.host.ledger.unheard(commission_id) == [await seq_of(world, commission_id, B)]
    session_id = (await world.host.ledger.get(commission_id)).session_id
    page = await world.host.journal.page(session_id, before=None, limit=200)
    assert [entry["text"] for entry in page["entries"] if entry.get("unheard")] == [B]
    assert not await take_back(world, commission_id, A)
    before = len(world.heard())
    world.script()
    world.room()
    await world.status(commission_id, "done")
    assert told_in(world.heard()[before:], A, B) == [A, B]


# -- what comes in between ------------------------------------------------------


@runtimes()
async def test_what_a_runtime_gives_back_too_late_is_said_after_all(world: World) -> None:
    """The user was told that it is; and that it was given back does not count against it, should the runtime then turn it away."""
    world.monkeypatch.setattr("config.nekopower_settings.TAKE_BACK_ANSWER_SECONDS", 0.05)
    commission_id = await busy(world, A, B)
    runtime = world.host.task_agents._runtime_of(session(world))
    withdraws, asked = runtime.withdraw, []

    async def late(*args: Any) -> None:
        asked.append(args)

    world.monkeypatch.setattr(runtime, "withdraw", late)
    assert not await take_back(world, commission_id, A)
    assert await seq_of(world, commission_id, A) in await world.host.ledger.unheard(commission_id)
    refused = world.refuses_next()
    await withdraws(*asked[0])
    await wait_until(refused, what="it being sent once more, and turned away")
    world.let_go()
    await world.status(commission_id, "done")
    # (Behind what was said after it, and got through before.)
    as_said(world.heard(), B, A)
    assert {state for state, _reason in (await states(world, commission_id)).values()} == {"taken"}


@runtimes(BUILTIN, ACP)
async def test_what_a_runtime_cannot_be_asked_for_is_said_unless_it_can_be_the_next_time(world: World) -> None:
    """That it could not be asked is no failure of the user's: it is not taken back, and they may try again."""
    commission_id = await busy(world, A, B)

    async def broken(*_args: Any) -> None:
        raise OSError("the pipe is broken")

    with world.monkeypatch.context() as patched:
        patched.setattr(world.host.task_agents._runtime_of(session(world)), "withdraw", broken)
        assert not await take_back(world, commission_id, A) and not await take_back(world, commission_id, B)
    assert await world.host.ledger.unheard(commission_id) == [await seq_of(world, commission_id, text) for text in (A, B)]
    assert await take_back(world, commission_id, A)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), B)


@runtimes()
async def test_what_cannot_be_put_on_record_as_taken_back_is_said(world: World) -> None:
    commission_id = await busy(world, A, B)

    async def full(*_args: Any) -> bool:
        raise OSError("the disk is full")

    with world.monkeypatch.context() as patched:
        patched.setattr(world.host.ledger, "take_back_said", full)
        with pytest.raises(OSError):
            await take_back(world, commission_id, A)
    await wait_until(lambda: len(session(world).given) == 4, what="it being sent once more")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), B, A)


@runtimes()
@pytest.mark.parametrize("fails", [False, True], ids=["done", "fails"])
async def test_a_run_that_ends_as_that_is_put_on_record_finds_nothing_left_to_say(world: World, fails: bool) -> None:
    """Neither said nor shown as not said: what the runtime tells after it gave it back waits until that is written."""
    commission_id = await busy(world, A, turn=held("fails" if fails else "works"))
    takes_back, ends = world.host.ledger.take_back_said, world.host.task_agents._events

    async def writes(*args: Any) -> bool:
        world.let_go()
        await wait_until(lambda: any(event.get("type") == "ended" for event in ends._queue), timeout=30, what="its run being over")
        return await takes_back(*args)

    world.monkeypatch.setattr(world.host.ledger, "take_back_said", writes)
    assert await take_back(world, commission_id, A)
    await (world.failed(commission_id) if fails else world.status(commission_id, "done"))
    assert await world.unsaid(commission_id) == [] and told_in(world.heard(), A) == [] and world.turns() == 1


@runtimes()
async def test_one_that_is_stopped_as_its_runtime_is_asked_gives_nothing_back(world: World) -> None:
    """At once, and not after the time a runtime is waited for: it says nothing of it any more."""
    commission_id = await busy(world, A)
    runtime = world.host.task_agents._runtime_of(session(world))

    async def never(*_args: Any) -> None:
        await world.host.abort(commission_id)

    world.monkeypatch.setattr(runtime, "withdraw", never)
    world.monkeypatch.setattr("config.nekopower_settings.TAKE_BACK_ANSWER_SECONDS", 60.0)
    assert not await asyncio.wait_for(take_back(world, commission_id, A), 20)
    await world.status(commission_id, "cancelled")
    assert (await states(world, commission_id))[A] == ("void", "its commission is over") and told_in(world.heard(), A) == []


@runtimes(BUILTIN)
async def test_what_a_runtime_gave_back_as_the_host_shuts_down_is_not_taken_for_acted_on(world: World) -> None:
    """Nobody put it on record as taken back any more: it waits for the next process, whatever the session reported after that."""
    commission_id = await busy(world, A, B)
    agents, of = world.host.task_agents, session(world)
    agents._pump.cancel()
    await asyncio.wait([agents._pump])
    ids = {word.text: word.id for word in agents._untold.of(commission_id)}
    # As the runtime said it, and nobody got to it before the host shut down.
    for event in (
        {"type": "withdrawn", "serial": of.given[1].serial, "done": True},
        {"type": "report", "status": "ready", "summary": FIXED, "given": 3},
    ):
        agents._events.put_nowait({"session_id": of.session_id, **event})
    agents._owe_what_is_left()
    assert ids[A] not in agents._settles and agents._settles[ids[B]][0] == "acted"


@runtimes(DSH, ACP)
async def test_what_it_reported_done_before_the_rest_was_taken_back_is_how_it_ends(world: World) -> None:
    """More was waiting as it said so: a step on the way then. With that taken back it was the last of it, and the user is told once."""
    commission_id = await busy(world, A, turn=held("reports_early", says=FIXED))

    async def reported() -> bool:
        return any(event.type == "report" for event in await world.host.ledger.events(commission_id))

    world.let_go()
    await wait_until(reported, what="its report")
    assert await take_back(world, commission_id, A)
    world.let_end()
    done = await world.status(commission_id, "done")
    (told,) = [row.payload["text"] for row in await outbox(world.host, "task_result")]
    assert told_in([told], FIXED) == [FIXED] and FIXED in done.result_summary and world.turns() == 1


@runtimes(BUILTIN)
async def test_what_went_with_what_the_user_had_it_do_instead_is_not_to_be_had_back(world: World) -> None:
    """The runtime let go of it already: it is neither taken back nor said, as before."""
    commission_id = await busy(world, A, then=(held(),))
    assert await world.host.task_agents.redirect(commission_id, C)
    assert not await take_back(world, commission_id, A)
    # Nor is the user told that it is going to be heard.
    assert await shown(world, commission_id) == [] and await answer(world, commission_id, A) == "begun"
    await world.at_turn(2)
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), C)
    assert (await states(world, commission_id))[A] == ("void", "the user had it do something else")


@runtimes(BUILTIN, ACP)
async def test_what_brings_something_besides_is_not_asked_back(world: World) -> None:
    """Whatever else goes with it would be lost with it: it is said, and all of that with it."""
    commission_id = await busy(world, A)
    asked: list[Any] = []
    world.monkeypatch.setattr(world.host.task_agents._runtime_of(session(world)), "withdraw", lambda *args: asked.append(args))
    session(world).given[1].tells_preset = True
    assert not await take_back(world, commission_id, A) and asked == []
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes(BUILTIN)
@pytest.mark.parametrize("times", [0, 1, 2])
async def test_a_redirect_that_was_turned_away_is_shown_as_told_once_it_is_said_however_often_that_failed(world: World, times: int) -> None:
    """A page lost it as it was refused: it is shown again as more that was said, also where its runtime was not to be reached at first."""
    agents, failed = world.host.task_agents, []
    commission_id = await busy(world)
    refused = world.refuses_next("redirect")
    runtime = agents._runtime_of(session(world))
    steers = runtime.steer

    async def not_at_first(*args: Any, **more: Any) -> None:
        if len(failed) < times:
            failed.append(1)
            raise OSError("the pipe is full")
        await steers(*args, **more)

    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    world.monkeypatch.setattr(runtime, "steer", not_at_first)
    assert await agents.redirect(commission_id, C)
    await wait_until(refused, what="that being turned away")
    world.let_go()
    await world.status(commission_id, "done")
    as_said(world.heard(), C)
    assert len(failed) == times
    assert [event.payload["text"] for event in await world.host.ledger.events(commission_id) if event.type == "told"] == [C]


@runtimes(BUILTIN)
async def test_what_came_before_a_redirect_that_was_turned_away_is_heard_and_not_to_be_had_back(world: World) -> None:
    """Whether it goes with that nobody could tell as the user said it: it is not shown again as not heard. What they said after it is."""
    commission_id = await busy(world, A)
    refused = world.refuses_next("redirect")
    assert await world.host.task_agents.redirect(commission_id, C)
    assert await shown(world, commission_id) == []
    await wait_until(refused, what="that being turned away")
    await add(world, commission_id, B)
    assert await shown(world, commission_id) == [B]
    assert (await answer(world, commission_id, A), await answer(world, commission_id, B)) == ("begun", "back")
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B, C) == [A, C]


@runtimes()
@pytest.mark.parametrize("times", [1, SENT_AT_MOST], ids=["once", "for-good"])
async def test_what_a_runtime_turned_away_is_taken_back_with_nobody_asked(world: World, times: int) -> None:
    """It is with the host alone. (Said once more before the commission is done there, it might be turned away again, and heard by nobody.)"""
    commission_id = await busy(world, B)
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    agents = world.host.task_agents
    word = next(word for word in agents._untold.of(commission_id) if word.text == A)
    await wait_until(lambda: word.back, what="that being known")
    word.times = times
    asked: list[Any] = []
    world.monkeypatch.setattr(agents._runtime_of(session(world)), "withdraw", lambda *args: asked.append(args))
    assert await answer(world, commission_id, A) == "back" and asked == []
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B) == [B] and (await states(world, commission_id))[A] == TAKEN_BACK
    assert await world.unsaid(commission_id) == []


@runtimes(BUILTIN)
@pytest.mark.parametrize("times", [1, SENT_AT_MOST], ids=["once", "for-good"])
@pytest.mark.parametrize("goes", [True, False], ids=["goes", "is-turned-away"])
async def test_what_was_turned_away_is_not_to_be_had_back_once_the_user_has_it_do_something_else(world: World, times: int, goes: bool) -> None:
    """As what was not: from there on nobody can tell the user what becomes of it, also where that is turned away as well."""
    commission_id = await busy(world, then=(held(),))
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    agents = world.host.task_agents
    word = next(word for word in agents._untold.of(commission_id) if word.text == A)
    await wait_until(lambda: word.back, what="that being known")
    word.times = times
    assert await shown(world, commission_id) == [A]
    instead = None if goes else world.refuses_next("redirect")
    assert await agents.redirect(commission_id, C)
    if instead is not None:
        await wait_until(instead, what="that being turned away")
    assert await shown(world, commission_id) == [] and await answer(world, commission_id, A) == "begun"
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), C) == [C]


@runtimes(BUILTIN)
@pytest.mark.parametrize("took", [True, False], ids=["taken-back", "not"])
async def test_asked_for_once_more_meanwhile_it_is_the_same_request_whatever_the_commission_is_at(world: World, took: bool) -> None:
    """What it is at is looked at once, by that one request: both are told what came of it. Another sentence is another."""
    agents = world.host.task_agents
    asked, go_on = [], asyncio.Event()

    async def looks(commission_id: str, seq: int) -> bool:
        asked.append((commission_id, seq))
        await go_on.wait()
        return took if seq == 1 else not took

    world.monkeypatch.setattr(agents, "_take_back_unheard", looks)
    first, second, other = (asyncio.ensure_future(agents.take_back("one", seq)) for seq in (1, 1, 2))
    await wait_until(lambda: len(asked) == 2, what="both being looked at")
    # Whoever asked first may leave: it goes on for the other.
    first.cancel()
    third = asyncio.ensure_future(agents.take_back("one", 1))
    await asyncio.sleep(0)
    go_on.set()
    assert await asyncio.gather(second, third, other) == [took, took, not took]
    assert asked == [("one", 1), ("one", 2)] and agents._takes_back == {}


@runtimes(BUILTIN, ACP)
async def test_what_is_said_to_one_at_rest_with_no_session_can_be_had_back_until_it_has_a_place(world: World) -> None:
    """Nobody was sent it: that it goes from being at work to waiting for its turn says nothing of that."""
    commission_id = await world.dispatch_and_wait_for_a_child()
    await world.at_rest(commission_id)
    agents, of = world.host.task_agents, session(world)
    await agents._runtime_of(of).close(of.session_id)
    await world.released()
    world.full()
    await add(world, commission_id, A, B)
    await wait_until(lambda: agents.queued, what="it waiting for a place")
    assert await shown(world, commission_id) == [A, B]
    # (The last of them stays: it is all there is to go on with.)
    assert (await answer(world, commission_id, A), await answer(world, commission_id, B)) == ("back", "kept")
    world.room()
    await world.child_is_done(commission_id)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B) == [B]


async def _asks(world: World, asks: str, *said: str) -> str:
    """One that stands at a question, and had not heard this as it asked."""
    commission_id = await busy(world, *said, turn=held(asks))
    world.let_go_to()
    await world.status(commission_id, "waiting_user")
    if asks == "asks":
        await world.at_rest(commission_id)
    return commission_id


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("closed", [False, True], ids=["open", "session-closed"])
async def test_what_waits_for_the_users_answer_is_shown_as_not_heard_and_can_be_had_back(world: World, closed: bool) -> None:
    """For as long as they did not answer, whether or not its session is there yet; and none of it once they did."""
    commission_id = await _asks(world, "asks", A, B)
    if closed:
        await world.host.task_agents._runtime_of(session(world)).close(session(world).session_id)
        await world.released()
    assert await shown(world, commission_id) == [A, B]
    assert await take_back(world, commission_id, A) and not await take_back_again(world, commission_id, A)
    assert await shown(world, commission_id) == [B]
    assert (world.turns(), (await world.host.ledger.get(commission_id)).status) == (1, "waiting_user")
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B, C) == [B, C]
    assert (await states(world, commission_id))[A] == TAKEN_BACK and await world.host.ledger.unheard(commission_id) == []


@runtimes(BUILTIN)
async def test_what_waits_behind_a_tool_that_asked_can_be_had_back_once_its_session_was_closed(world: World) -> None:
    commission_id = await _asks(world, "asks_with_a_tool", A)
    agents, of = world.host.task_agents, session(world)
    await agents._unload_idle_waiter(commission_id, of, of.question_id)
    await world.released()
    assert await shown(world, commission_id) == [A] and await take_back(world, commission_id, A)
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == []


@runtimes(BUILTIN, DSH, ACP)
@pytest.mark.parametrize("comes", ["later", "as-its-run-ends"])
async def test_what_waits_for_the_users_answer_can_be_had_back_while_it_looks_at_what_was_handed_back(world: World, comes: str) -> None:
    """Also where the end of the run it asked in is held for that turn: what waits for the answer has no part in it."""
    agents, given = world.host.task_agents, []
    handles = agents._handle

    async def as_it_ends(event: dict[str, Any]) -> None:
        if event.get("type") == "ended" and not given:
            given.append(1)
            await hands_back(world, commission_id, FOUND)
        await handles(event)

    commission_id = await busy(world, A, turn=held("asks"))
    if comes == "as-its-run-ends":
        world.monkeypatch.setattr(agents, "_handle", as_it_ends)
    world.let_go_to(held())
    await world.status(commission_id, "waiting_user")
    await world.at_rest(commission_id)
    if comes == "later":
        await hands_back(world, commission_id, FOUND)
    await world.at_turn(2)
    await agents.settle()
    assert (session(world).held_end is not None) is (comes == "as-its-run-ends")
    assert await take_back(world, commission_id, A)
    world.let_go()
    await wait_until(lambda: session(world).run_ended, what="that turn being over")
    assert await world.host.answer(commission_id, C)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, FOUND, C) == [FOUND, C]


@runtimes(BUILTIN, DSH, ACP)
async def test_what_is_taken_back_as_the_user_answers_is_heard_or_not_as_they_are_told(world: World) -> None:
    commission_id = await _asks(world, "asks", A, B)
    (answered, back) = await asyncio.gather(world.host.answer(commission_id, C), take_back_again(world, commission_id, A))
    await world.status(commission_id, "done")
    assert answered and told_in(world.heard(), A, B, C) == ([B, C] if back else [A, B, C])


@runtimes()
async def test_what_a_run_is_held_open_for_is_heard(world: World) -> None:
    """Its end waits for what was turned away to be said once more: had back now, nobody would end it."""
    commission_id = await busy(world)
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    agents = world.host.task_agents
    says, reached, go_on = agents._say_what_waits, asyncio.Event(), asyncio.Event()

    async def slowly(*args: Any) -> bool:
        reached.set()
        await go_on.wait()
        return await says(*args)

    world.monkeypatch.setattr(agents, "_say_what_waits", slowly)
    of = session(world)
    world.let_go()
    await wait_until(lambda: of.held_end is not None and reached.is_set(), timeout=30, what="the end of its run being held")
    assert await answer(world, commission_id, A) == "kept"
    go_on.set()
    await world.status(commission_id, "done")
    as_said(world.heard(), A)


@runtimes()
@pytest.mark.parametrize("gives", [True, False], ids=["given-back", "kept"])
async def test_asked_for_twice_at_once_it_is_taken_back_once_and_both_are_told_the_same(world: World, gives: bool) -> None:
    commission_id = await busy(world, A)
    runtime = world.host.task_agents._runtime_of(session(world))
    withdraws, asked, go_on = runtime.withdraw, [], asyncio.Event()

    async def slowly(*args: Any) -> None:
        asked.append(args)
        await go_on.wait()
        if gives:
            await withdraws(*args)

    world.monkeypatch.setattr(runtime, "withdraw", slowly)
    world.monkeypatch.setattr("config.nekopower_settings.TAKE_BACK_ANSWER_SECONDS", 5.0 if gives else 0.05)
    both = [asyncio.ensure_future(answer(world, commission_id, A)) for _ in range(2)]
    await wait_until(lambda: asked, what="its runtime being asked")
    await asyncio.sleep(0.05)
    go_on.set()
    assert await asyncio.gather(*both) == ["back" if gives else "kept"] * 2 and len(asked) == 1
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == ([] if gives else [A])


@runtimes(BUILTIN)
async def test_asked_for_twice_while_it_waits_for_a_place_both_are_told_the_same(world: World) -> None:
    ledger = world.host.ledger
    takes_back, go_on = ledger.take_back_said, asyncio.Event()

    async def slowly(*args: Any) -> bool:
        await go_on.wait()
        return await takes_back(*args)

    world.full()
    commission_id = await world.dispatch()
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    await add(world, commission_id, A, B)
    world.monkeypatch.setattr(ledger, "take_back_said", slowly)
    first = asyncio.ensure_future(answer(world, commission_id, A))
    await wait_until(lambda: world.host.task_agents._taking_back, what="it being taken back")
    second = asyncio.ensure_future(answer(world, commission_id, A))
    await asyncio.sleep(0.05)
    go_on.set()
    assert await asyncio.gather(first, second) == ["back", "back"]
    world.room()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B) == [B]


# -- whoever could say that it was heard is gone ------------------------------------


@runtimes()
@pytest.mark.parametrize("cleanly", [True, False], ids=["shut-down", "gone"])
async def test_what_was_said_as_the_host_went_away_is_said_again_and_never_to_be_had_back(world: World, cleanly: bool) -> None:
    """Its task agent may have taken it with nobody left to put that down. What waited for a place was sent to nobody, and is."""
    commission_id = await busy(world, A)
    waiting = ""
    if world.name != "outside":
        world.host.task_agents._max_concurrent = 1
        other = (await world.host.open_session("Lan", "Another", runtime={ACP: "fake"}.get(world.name, world.name)))["session_id"]
        waiting = await world.host.commission_in_session(other, "count the pages")
        await add(world, waiting, C)
        assert await shown(world, waiting) == [C]
    await world.went_away(cleanly=cleanly)
    world.let_go()
    await world.open()
    world.script()
    world.full()
    await add(world, commission_id, B)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    assert await shown(world, commission_id) == [B]
    assert (await answer(world, commission_id, A), await answer(world, commission_id, B)) == ("begun", "back")
    if waiting:
        await add(world, waiting, B)
        # (Read in from the ledger as it starts: until then it is heard. What is said now is to be had back.)
        assert await shown(world, waiting) == [C, B] and await answer(world, waiting, C) in ("back", "kept")


@runtimes(BUILTIN)
async def test_what_a_runtime_had_as_its_process_went_away_is_not_to_be_had_back(world: World) -> None:
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    commission_id = await busy(world, A)
    of = session(world)
    # As the child's end is told: by the host's side of it, which does not know what the child had taken.
    world.host.task_agents._on_runtime_event({"type": "ended", "session_id": of.session_id, "seq": 99, "reason": "error", "error": PROCESS_EXITED_ERROR})
    await world.status(commission_id, "failed")
    world.full()
    await add(world, commission_id, B)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    assert await shown(world, commission_id) == [B] and await answer(world, commission_id, A) == "begun"
    world.let_go()


@runtimes(BUILTIN)
async def test_what_a_leader_took_as_it_was_handing_its_commission_over_is_not_to_be_had_back(world: World) -> None:
    """The one it goes to is told it as well; this one has it all the same."""
    commission_id = await busy(world, A, B)
    of = session(world)
    of.handing_over = ("a", "Another", "brief", "worker", False, None)
    world.host.task_agents._on_runtime_event({"type": "taken", "session_id": of.session_id, "seq": 99, "inputs": 2})

    async def noted() -> bool:
        return await shown(world, commission_id) == [B]

    await wait_until(noted, what="that being put down")
    assert (await states(world, commission_id))[A][0] == "waiting" and await answer(world, commission_id, A) == "begun"
    # What it did not take goes to the other one, and is heard there.
    assert await answer(world, commission_id, B) == "kept"
    of.handing_over = None
    world.let_go()


@runtimes(BUILTIN)
@pytest.mark.parametrize("handing", ["handing_over", "handing_back"])
async def test_what_a_session_may_have_as_its_process_went_away_while_it_hands_on_is_not_to_be_had_back(world: World, handing: str) -> None:
    """Its commission goes on elsewhere, and is not down as failed: that alone says that it may have it."""
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    commission_id = await busy(world, A, B)
    of, agents = session(world), world.host.task_agents
    assert await shown(world, commission_id) == [A, B]

    async def goes_on(session: Any) -> None:
        """(Where it goes is for the tests of that.)"""

    world.monkeypatch.setattr(agents, "_handed_over", goes_on)
    world.monkeypatch.setattr(agents, "_handed_back", goes_on)
    setattr(of, handing, ("a", "Another", "brief", "worker", False, None))
    agents._on_runtime_event({"type": "ended", "session_id": of.session_id, "seq": 99, "reason": "error", "error": PROCESS_EXITED_ERROR})

    async def noted() -> bool:
        return await shown(world, commission_id) == []

    await wait_until(noted, what="that being put down")
    stands = await world.host.ledger.get(commission_id)
    assert stands.status == "working" and (await states(world, commission_id))[A][0] == "waiting"
    assert (await answer(world, commission_id, A), await answer(world, commission_id, B)) == ("begun", "begun")
    setattr(of, handing, None)
    world.let_go()


async def test_what_was_said_before_anybody_kept_that_is_neither_shown_nor_to_be_had_back(tmp_path, monkeypatch) -> None:
    """A ledger of an earlier build says of none of it whether it was handed on."""
    made = World(BUILTIN, tmp_path, monkeypatch)
    await made.open()
    try:
        made.full()
        commission_id = await made.dispatch()
        await wait_until(lambda: made.host.task_agents.queued, what="it waiting for a place")
        await add(made, commission_id, A)
        await made.host.ledger.run(lambda conn: conn.execute(
            "UPDATE events SET payload = json_remove(payload, '$._waits') WHERE commission_id = ? AND type = 'told'", (commission_id,)
        ))
        assert await shown(made, commission_id) == [] and await answer(made, commission_id, A) == "begun"
        made.room()
        await made.status(commission_id, "done")
        as_said(made.heard(), A)
    finally:
        await made.aclose()


async def test_a_runtime_that_cannot_give_anything_back_is_not_asked(tmp_path, monkeypatch) -> None:
    made = World(BUILTIN, tmp_path, monkeypatch)
    await made.open()
    try:
        commission_id = await busy(made, A)
        monkeypatch.delattr("nekopower.runtime.core.InProcessRuntime.withdraw")
        assert not await take_back(made, commission_id, A)
        made.let_go()
        await made.status(commission_id, "done")
        as_said(made.heard(), A)
    finally:
        await made.aclose()


@runtimes(DSH, ACP)
async def test_what_was_handed_with_that_not_put_down_is_not_to_be_had_back_once_the_turn_failed(world: World) -> None:
    """Asked for meanwhile its runtime does not give it back; and with the turn that failed it is put down that it waits no more."""
    ledger = world.host.ledger
    puts_down = ledger.waits_no_more

    async def full(*_args: Any) -> None:
        raise OSError("the disk is full")

    world.monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", ())
    commission_id = await busy(world, A)
    world.monkeypatch.setattr(ledger, "waits_no_more", full)
    world.let_go_to(held("fails"))
    await world.at_turn(2)
    assert await shown(world, commission_id) == [A] and await answer(world, commission_id, A) == "kept"
    world.let_go()
    await world.failed(commission_id)
    world.monkeypatch.setattr(ledger, "waits_no_more", puts_down)
    world.full()
    await add(world, commission_id, B)
    await wait_until(lambda: world.host.task_agents.queued, what="it waiting for a place")
    assert await shown(world, commission_id) == [B] and await answer(world, commission_id, A) == "begun"


# -- its session is being set up -------------------------------------------------


@runtimes()
async def test_what_is_said_as_its_session_is_set_up_is_taken_back_but_not_what_that_is_for(world: World) -> None:
    """What waited as it was taken up is that start's to say; what the user added since is not."""
    agents = world.host.task_agents
    pays, reached, go_on = agents._pay_first_request, asyncio.Event(), asyncio.Event()

    async def slowly(session: Any) -> bool:
        reached.set()
        await go_on.wait()
        return await pays(session)

    world.script("fails")
    commission_id = await world.dispatch()
    await world.failed(commission_id)
    before = len(world.heard())
    world.monkeypatch.setattr(agents, "_pay_first_request", slowly)
    world.script()
    going_on = asyncio.ensure_future(world.host.tell(commission_id, A))
    await wait_until(reached.is_set, what="its first message being about to go out")
    await add(world, commission_id, B, C)
    assert not await take_back(world, commission_id, A)
    assert await take_back(world, commission_id, B)
    go_on.set()
    assert await going_on
    await world.status(commission_id, "done")
    as_said(world.heard()[before if world.name != BUILTIN else 0:], A, C)
    assert (await states(world, commission_id))[B] == TAKEN_BACK


@pytest.mark.parametrize("written", [True, False], ids=["written", "not-written"])
@runtimes(ACP)
async def test_what_is_taken_back_as_a_session_is_begun_in_place_of_another_is_not_read_in_again(world: World, written: bool) -> None:
    """What waits is put down anew then, this as well where that is written first: it is not said all the same. Where it cannot be written, it is, once."""
    agents, ledger = world.host.task_agents, world.host.ledger
    says, takes_back, anew = agents._say_anew, ledger.take_back_said, asyncio.Event()
    taking: list[Any] = []
    commission_id = await busy(world, C)
    # (It took that in a turn that went well: a session begun in place of this one is told it again.)
    world.let_go_to(held(), "fails")
    await world.at_turn(2)
    await add(world, commission_id, A)
    world.let_go()
    await world.failed(commission_id)

    async def wanted_back_meanwhile(*args: Any) -> Any:
        await add(world, commission_id, B)
        taking.append(asyncio.ensure_future(take_back(world, commission_id, B)))
        await wait_until(lambda: agents._taking_back, what="it being taken back")
        again = await says(*args)
        anew.set()
        assert C in [word.text for word in again]
        return again

    async def after_that(*args: Any) -> bool:
        await anew.wait()
        if not written:
            raise OSError("the disk is full")
        return await takes_back(*args)

    world.monkeypatch.setattr(agents, "_say_anew", wanted_back_meanwhile)
    world.monkeypatch.setattr(ledger, "take_back_said", after_that)
    before = len(world.heard())
    await world.begins_anew(commission_id)
    await world.goes_on(commission_id)
    if written:
        assert await taking[0]
    else:
        with pytest.raises(OSError):
            await taking[0]
    as_said(world.heard()[before:], C, A, "go on", *([] if written else [B]))
    # (By the row it has now: no other says that it is still to be said.)
    waiting = await _rows(world, commission_id, "text", "state")
    assert [text for text, state in waiting if state == "waiting"] == []
    assert told_in(world.heard(), B) == ([] if written else [B])


@pytest.mark.parametrize("written", [True, False], ids=["written", "not-written"])
async def test_what_is_taken_back_as_its_commission_goes_to_another_session_does_not_go_along(tmp_path, monkeypatch, written: bool) -> None:
    """What waits is put down anew for that one, this as well where that is written first: it is not said there. Where it cannot be written, it is, in its place."""
    made = World(BUILTIN, tmp_path, monkeypatch)
    await made.open()
    try:
        agents, ledger = made.host.task_agents, made.host.ledger
        made.full()
        commission_id = await made.dispatch()
        await wait_until(lambda: agents.queued, what="it waiting for a place")
        await add(made, commission_id, A, B)
        takes_back, moved = ledger.take_back_said, asyncio.Event()

        async def after_that(*args: Any) -> bool:
            await moved.wait()
            if not written:
                raise OSError("the disk is full")
            return await takes_back(*args)

        monkeypatch.setattr(ledger, "take_back_said", after_that)
        taking = asyncio.ensure_future(take_back(made, commission_id, A))
        await wait_until(lambda: agents._taking_back, what="it being taken back")
        session_id = (await ledger.get(commission_id)).session_id
        other = (await made.host.open_session("Lan", "Another"))["session_id"]
        assert other != session_id
        assert await agents._moved_to(commission_id, other, "what came of it there", out_of=session_id, tainted=False)
        # (Also read anew meanwhile, by the row it has now.)
        await agents._read_untold(commission_id)
        assert [word.text for word in agents._untold.of(commission_id)] == ["what came of it there", B]
        moved.set()
        if written:
            assert await taking
        else:
            with pytest.raises(OSError):
                await taking
        await made.read_anew()
        made.room()
        done = await made.status(commission_id, "done")
        assert done.session_id == other and told_in(made.heard(other), A, B) == ([B] if written else [A, B])
    finally:
        await made.aclose()


# -- what a text brings, and where it stood ---------------------------------------


def _word() -> Word:
    return Word("c", "said", A, (1, 0), id=1, event_seq=1)


def test_only_a_text_that_brings_this_and_nothing_besides_is_asked_back() -> None:
    """Whatever else goes with it, also what is added to ``Given`` one day, would be lost with it."""
    word = _word()
    assert Given(3, words=(word,)).is_only(word)
    assert not Given(3, words=(word, _word())).is_only(word) and not Given(3, words=(_word(),)).is_only(word)
    besides = {
        "open": False, "wakes": [1], "took": [1], "copies": ["c2"], "handed_back": [("c2", "s")], "receipt": object(), "tainted": True,
        "tells_preset": True, "repairs": True, "space_marks": {"a": 1}, "prefetched": ("a",), "withdrawn": True,
    }
    assert besides.keys() == {field.name for field in dataclasses.fields(Given)} - {"serial", "words"}
    for name, value in besides.items():
        assert not dataclasses.replace(Given(3, words=(word,)), **{name: value}).is_only(word), name


def test_what_was_given_back_leaves_its_place_empty() -> None:
    held_by, words = _Session("c"), [_word() for _ in range(3)]
    for serial, word in zip((4, 6, 7), words, strict=True):
        word.give_to(held_by)
        word.sent(held_by)
        held_by.given.append(Given(serial, words=(word,)))
    assert withdrawn(held_by, 6).words == (words[1],) and withdrawn(held_by, 6) is None
    # Of the one that is gone nothing is left but its place; the others are who they were.
    assert given_as(held_by, 2) is not None and given_as(held_by, 2).words == () and not given_as(held_by, 2).open
    assert given_as(held_by, 3).words == (words[2],) and held_by.sent == 3
    # Its having been sent does not count; that it was refused never did.
    assert words[1].times == 0 and words[1].refused == 0 and words[2].times == 1
    assert withdrawn(held_by, 7).words == (words[2],) and held_by.sent == 1
    assert withdrawn(held_by, 5) is None
