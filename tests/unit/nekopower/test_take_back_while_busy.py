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
    _rows,
    add,
    as_said,
    runtimes,
    world,
)
from tests.unit.nekopower.untold_world import ACP, BUILTIN, DSH, Turn, World, held, told_in

pytestmark = pytest.mark.integration_serial


async def seq_of(world: World, commission_id: str, text: str) -> int:
    return [event.seq for event in await world.host.ledger.events(commission_id) if event.type == "told" and event.payload["text"] == text][-1]


async def take_back(world: World, commission_id: str, text: str) -> bool:
    return await world.host.take_back(commission_id, await seq_of(world, commission_id, text))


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
    # Nobody is about to hear them, stuck as it is.
    assert await world.host.ledger.unheard(commission_id) == []
    await world.goes_on(commission_id)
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
    assert await world.host.ledger.unheard(commission_id) == []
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
async def test_what_came_before_a_redirect_that_was_turned_away_is_still_to_be_heard(world: World) -> None:
    commission_id = await busy(world, A)
    refused = world.refuses_next("redirect")
    assert await world.host.task_agents.redirect(commission_id, C)
    await wait_until(refused, what="that being turned away")

    async def waits() -> bool:
        return await world.host.ledger.unheard(commission_id) == [await seq_of(world, commission_id, A)]

    await wait_until(waits, what="that being on record")
    assert await take_back(world, commission_id, A)
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, C) == [C]


@runtimes()
async def test_what_a_runtime_turned_away_for_good_is_taken_back_with_nobody_asked(world: World) -> None:
    """It is with the host alone, and would not be said here any more."""
    commission_id = await busy(world, B)
    refused = world.refuses_next()
    await add(world, commission_id, A)
    await wait_until(refused, what="it being turned away")
    agents = world.host.task_agents
    word = next(word for word in agents._untold.of(commission_id) if word.text == A)
    await wait_until(lambda: word.back, what="that being known")
    asked: list[Any] = []
    world.monkeypatch.setattr(agents._runtime_of(session(world)), "withdraw", lambda *args: asked.append(args))
    # Once more it is sent before the commission is done there, and until then it is not to be had back.
    assert not await take_back(world, commission_id, A)
    word.times = SENT_AT_MOST
    assert await take_back(world, commission_id, A) and asked == []
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A, B) == [B] and (await states(world, commission_id))[A] == TAKEN_BACK
    assert await world.unsaid(commission_id) == []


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
