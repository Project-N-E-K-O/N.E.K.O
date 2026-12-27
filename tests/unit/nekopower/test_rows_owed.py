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

"""What the ledger does not take when it is told, and nobody comes back to, is written once it can be (``_put_down_at_last``).

One test for each thing that is owed so: until it is written nobody is held up
by it, and whoever goes on with the commission meanwhile is not overtaken by it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nekopower.host.task_agents import _OWED_TRIES
from tests.unit.nekopower.host_fakes import outbox, wait_until
from tests.unit.nekopower.untold_world import BUILTIN, WORK, Turn, World, held, told_in

pytestmark = pytest.mark.integration_serial

A, FIXED = "make it blue", "the footer is fixed"


class Disk:
    """What the ledger takes: everything, or not what ``refused`` says; how often it was asked for that.

    While it is ``full`` the host finds that nothing can be written, however long a test takes (``_OWED_TRIES``).
    """

    def __init__(self, world: World, method: str, refused: Any = lambda *_args: True, *, of: Any = None) -> None:
        of = of or world.host.ledger
        writes, self.full, self.asked = getattr(of, method), True, 0

        async def writing(*args: Any, **values: Any) -> Any:
            if refused(*args):
                self.asked += 1
                if self.full:
                    raise OSError("the disk is full")
            return await writes(*args, **values)

        world.monkeypatch.setattr(of, method, writing)
        if method != "run":

            async def takes_anything() -> bool:
                return not self.full

            world.monkeypatch.setattr(world.host.ledger, "takes_writes", takes_anything)


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: Any) -> Any:
    # (Nothing here is about how long the pauses are.)
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.02)
    made = World(BUILTIN, tmp_path, monkeypatch)
    await made.open()
    yield made
    await made.aclose()


async def nothing_owed(world: World) -> None:
    await wait_until(lambda: not world.host.task_agents._rows_owed, what="what is owed being written")


async def busy(world: World, *said: str) -> Any:
    """A commission in the middle of its first turn, with this said to it since; returns its place."""
    world.script(held())
    commission_id = await world.dispatch()
    await world.at_turn(1)
    for text in said:
        assert await world.host.tell(commission_id, text)
    (session,) = world.host.task_agents._sessions.values()
    await wait_until(lambda: len(session.given) == 1 + len(said), what="all of it being with the runtime")
    return session


# -- that it failed ----------------------------------------------------------


def _will_not_start(world: World) -> list[int]:
    from nekopower.runtime.core import InProcessRuntime

    tries, starts = [], InProcessRuntime.start

    async def start(runtime: Any, *args: Any, **values: Any) -> Any:
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("it did not come up")
        return await starts(runtime, *args, **values)

    world.monkeypatch.setattr(InProcessRuntime, "start", start)
    return tries


async def test_one_that_could_not_be_started_lets_its_place_go_before_that_is_on_record(world: World) -> None:
    agents = world.host.task_agents
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    assert not agents.running
    disk.full = False
    await world.status(commission_id, "failed")
    await nothing_owed(world)
    # Once, however often it was tried.
    assert len(await outbox(world.host, "task_result")) == 1
    assert [failed for failed, _until in agents._starts_failed.values()] == [1]


async def test_one_that_goes_on_meanwhile_is_not_put_down_as_failed(world: World) -> None:
    agents = world.host.task_agents
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    world.script(held())
    assert await world.host.tell(commission_id, A)
    await world.at_turn(1)
    disk.full = False
    await nothing_owed(world)
    assert (await world.host.ledger.get(commission_id)).status == "working"
    world.let_go()
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == [A]


async def test_one_that_goes_on_as_that_it_failed_is_about_to_be_written_is_not_put_down_as_failed(world: World) -> None:
    """Said once it was looked at whether it goes on, and before the ledger has it: what it goes by is looked at again right before that."""
    agents, ledger = world.host.task_agents, world.host.ledger
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    world.script(held())
    reads, said = ledger.get_commission_archive, []

    async def as_it_is_told(of: str) -> Any:
        if of == commission_id and not said:
            said.append(True)
            assert await world.host.tell(commission_id, A)
            await world.at_turn(1)
            # (Not before: one that had looked already as this was put in place would write it, and nobody would be told.)
            disk.full = False
        return await reads(of)

    world.monkeypatch.setattr(ledger, "get_commission_archive", as_it_is_told)
    await world.at_turn(1)
    await world.status(commission_id, "working")
    world.let_go()
    await world.status(commission_id, "done")
    assert said and told_in(world.heard(), A) == [A]
    assert "failed" not in [event.payload["to"] for event in await ledger.events(commission_id) if event.type == "status"]


async def test_what_two_say_at_once_is_not_given_up_by_one_as_the_other_has_it_come_along(world: World) -> None:
    """Whoever was told it, who found the commission at work; and whoever wrote that it failed, who finds it queued again."""
    agents = world.host.task_agents
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    queues, says, held_up, go, queued = agents._queue_again, agents._say, asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def queueing(*args: Any, **values: Any) -> bool:
        held_up.set()
        await go.wait()
        done = await queues(*args, **values)
        queued.set()
        return done

    async def saying(*args: Any, **values: Any) -> bool:
        said = await says(*args, **values)
        if not said and not go.is_set():
            # It is down as failed: looked at once more only when the other has queued it.
            go.set()
            await queued.wait()
        return said

    world.monkeypatch.setattr(agents, "_queue_again", queueing)
    world.monkeypatch.setattr(agents, "_say", saying)
    telling = asyncio.ensure_future(world.host.tell(commission_id, A))
    await asyncio.wait_for(held_up.wait(), 10)
    disk.full = False
    assert await asyncio.wait_for(telling, 10)
    await world.status(commission_id, "done")
    assert told_in(world.heard(), A) == [A]


async def test_one_that_went_on_and_waits_with_no_session_open_is_not_put_down_as_failed(world: World) -> None:
    """Nobody is at it, nor on the way to it: as before that it failed. That is not owed any more once it had a place again."""
    agents = world.host.task_agents
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    # (The next try is as late as it may be.)
    writes = agents._write_rows_owed

    async def later(*_args: Any, **_values: Any) -> bool:
        return False

    world.monkeypatch.setattr(agents, "_write_rows_owed", later)
    world.script("asks")
    assert await world.host.tell(commission_id, A)
    await world.status(commission_id, "waiting_user")
    await wait_until(lambda: agents._sessions[commission_id].run_ended, what="the asking run ending")
    await agents._builtin_runtime.close(agents._sessions[commission_id].session_id)
    await wait_until(lambda: commission_id not in agents._sessions, what="its idle session being closed")
    disk.full = False
    assert await writes() and not agents._rows_owed
    assert (await world.host.ledger.get(commission_id)).status == "waiting_user"
    assert not await outbox(world.host, "task_result")


async def test_whoever_puts_down_that_it_failed_is_told_whether_that_was_written(world: World) -> None:
    """One that goes on is left as it is, and so is what it started: not written is not the same as nothing having failed."""
    agents, ledger = world.host.task_agents, world.host.ledger
    commission_id = (await busy(world)).commission_id
    assert not await agents._fail(commission_id, "it went wrong", said="run", unless=lambda: True)
    assert (await ledger.get(commission_id)).status == "working" and not agents._rows_owed
    assert await agents._fail(commission_id, "it went wrong", said="run", unless=lambda: False)
    assert (await ledger.get(commission_id)).status == "failed"
    world.let_go()


@pytest.mark.parametrize("at", range(8))
async def test_what_is_said_as_that_it_failed_is_written_later_takes_it_up_again(world: World, at: int) -> None:
    """At whichever look at the ledger, the very write of it included: heard once, by a run that goes on to its end."""
    agents, ledger = world.host.task_agents, world.host.ledger
    _will_not_start(world)
    disk = Disk(world, "transition", lambda _of, status: status == "failed", of=agents._reporter)
    commission_id = await world.dispatch()
    await wait_until(lambda: agents._rows_owed, what="that it failed being owed")
    runs, looks, said = ledger.run, [], []

    async def looking(work: Any, **values: Any) -> Any:
        if not disk.full and not said:
            looks.append(1)
            if len(looks) == at + 1:
                said.append(asyncio.ensure_future(world.host.tell(commission_id, A)))
        return await runs(work, **values)

    world.monkeypatch.setattr(ledger, "run", looking)
    disk.full = False
    await wait_until(lambda: said and said[0].done(), what="that being taken")
    assert said[0].result()
    await world.status(commission_id, "done")
    await nothing_owed(world)
    assert (await ledger.get(commission_id)).status == "done" and told_in(world.heard(), A) == [A]


async def test_a_session_is_free_again_though_that_its_work_was_not_handed_over_could_not_be_written(world: World) -> None:
    host = world.host
    session_id = (await host.open_session("Lan", "Moving"))["session_id"]
    submit = host.task_agents.submit

    async def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("the ledger could not be read")

    disk = Disk(world, "transition", lambda _of, status: status == "failed")
    world.monkeypatch.setattr(host.task_agents, "submit", broken)
    with pytest.raises(RuntimeError, match="could not be read"):
        await host.commission_in_session(session_id, "one")
    world.monkeypatch.setattr(host.task_agents, "submit", submit)
    with pytest.raises(ValueError, match="session_busy"):
        await host.commission_in_session(session_id, "two")
    disk.full = False
    await nothing_owed(world)
    await world.status(await host.commission_in_session(session_id, "two"), "done")
    assert [each.status for each in sorted(await host.ledger.select(session_id=session_id), key=lambda each: each.created_at)] == ["failed", "done"]


async def test_what_is_said_to_work_that_was_not_handed_over_takes_it_up_once_that_is_on_record(world: World) -> None:
    """The user was told that it is passed on, and is not made to say it again."""
    host = world.host
    session_id = (await host.open_session("Lan", "Moving"))["session_id"]
    submit = host.task_agents.submit

    async def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("the ledger could not be read")

    disk = Disk(world, "transition", lambda _of, status: status == "failed")
    world.monkeypatch.setattr(host.task_agents, "submit", broken)
    with pytest.raises(RuntimeError, match="could not be read"):
        await host.commission_in_session(session_id, "one")
    world.monkeypatch.setattr(host.task_agents, "submit", submit)
    (filed,) = await host.ledger.select(session_id=session_id)
    assert await host.tell(filed.id, A)
    disk.full = False
    await nothing_owed(world)
    await world.status(filed.id, "done")
    assert told_in(world.heard(), A) == [A]


# -- what it is told and tells -----------------------------------------------


async def test_what_it_was_handed_is_not_to_be_had_back_though_that_could_not_be_put_down(world: World) -> None:
    """Its session went without its commission being over, and what it had waits to be said again: it may act on it all the same."""
    agents, ledger = world.host.task_agents, world.host.ledger
    disk = Disk(world, "waits_no_more")
    session = await busy(world, A)
    commission_id = session.commission_id
    (seq,) = await ledger.unheard(commission_id)
    await agents._note_handed(session, [2])
    world.full()
    world.host.task_agents._on_runtime_event({"type": "ended", "session_id": session.session_id, "seq": 99, "reason": "closed"})
    await wait_until(lambda: commission_id in agents.queued, what="it waiting for a place")
    assert not await world.host.take_back(commission_id, seq)
    disk.full = False
    assert not await world.host.take_back(commission_id, seq) and not await ledger.unheard(commission_id)
    await nothing_owed(world)
    world.let_go()


async def test_the_user_is_told_what_is_asked_though_that_could_not_be_written_as_it_was(world: World) -> None:
    disk = Disk(world, "question", of=world.host.task_agents._reporter)
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    await wait_until(lambda: disk.asked > 1, what="it being tried again")
    assert not await outbox(world.host, "question")
    disk.full = False
    await nothing_owed(world)
    assert len(await outbox(world.host, "question")) == 1


async def test_a_question_that_is_on_record_after_all_is_not_told_twice(world: World) -> None:
    """Whoever wrote it was cut off, or told that it failed, once it was written."""
    ledger, tries = world.host.ledger, []
    writes = ledger.outbox_add

    async def written_all_the_same(*args: Any, **values: Any) -> int:
        item = await writes(*args, **values)
        tries.append(item)
        if len(tries) == 1:
            raise OSError("the disk went away")
        return item

    world.monkeypatch.setattr(ledger, "outbox_add", written_all_the_same)
    world.script("asks")
    await world.status(await world.dispatch(), "waiting_user")
    await wait_until(lambda: len(tries) > 1, what="it being tried again")
    await nothing_owed(world)
    assert len(await outbox(world.host, "question")) == 1 and tries[0] == tries[1]


async def test_what_the_user_takes_back_waits_for_nothing_else_that_is_owed_and_writes_none_of_it(world: World) -> None:
    """That its task agent was not handed it is all that it goes by; the rest is written by one alone, and not by two at once."""
    session = await busy(world, A)
    commission_id, agents, tries = session.commission_id, world.host.task_agents, []

    async def never() -> None:
        tries.append(asyncio.current_task())
        raise OSError("the disk is full")

    agents._owe_row(commission_id, "question told", never)
    await wait_until(lambda: tries, what="it being tried")
    (seq,) = await world.host.ledger.unheard(commission_id)
    assert await world.host.take_back(commission_id, seq)
    assert set(tries) == {agents._returning}
    agents._rows_owed.clear()
    world.let_go()


async def test_what_is_answered_by_then_is_not_told_as_a_question(world: World) -> None:
    disk = Disk(world, "question", of=world.host.task_agents._reporter)
    world.script("asks")
    commission_id = await world.dispatch()
    await world.status(commission_id, "waiting_user")
    assert await world.host.answer(commission_id, A)
    await world.status(commission_id, "done")
    disk.full = False
    await nothing_owed(world)
    assert not await outbox(world.host, "question")


# -- what limits it ----------------------------------------------------------


async def test_that_the_user_refused_more_is_on_record_once_it_can_be(world: World) -> None:
    agents, ledger = world.host.task_agents, world.host.ledger
    disk = Disk(world, "set_usage_wind_up")
    commission_id = (await busy(world)).commission_id
    agents._winding_up[commission_id] = 3
    await agents._persist_usage_wind_up(commission_id, 3)
    # (It has one less by the time that is written.)
    agents._winding_up[commission_id] = 2
    disk.full = False
    await nothing_owed(world)
    assert (await ledger.get(commission_id)).wind_up_left == 2
    world.let_go()


@pytest.mark.parametrize("what", ["wind up", "usage refused"])
async def test_what_the_user_refused_and_allows_by_then_is_not_put_down_as_refused(world: World, what: str) -> None:
    agents, ledger = world.host.task_agents, world.host.ledger
    disk = Disk(world, "set_usage_wind_up" if what == "wind up" else "note_usage_refusal")
    commission_id = (await busy(world)).commission_id
    agents._winding_up[commission_id] = 0
    await (agents._persist_usage_wind_up(commission_id, 0) if what == "wind up" else agents._persist_usage_refusal(commission_id, wind_up_left=0))
    assert agents._rows_owed
    agents._winding_up.pop(commission_id)
    disk.full = False
    await nothing_owed(world)
    stands = await ledger.get(commission_id)
    assert (stands.wind_up_left, stands.usage_refused) == (None, 0)
    world.let_go()


async def test_what_the_last_turn_used_counts_though_the_host_shuts_down_before_it_came_to_that(world: World) -> None:
    agents, ledger = world.host.task_agents, world.host.ledger
    session = await busy(world)
    used = (await ledger.get(session.commission_id)).tokens
    agents._pump.cancel()
    await asyncio.gather(agents._pump, return_exceptions=True)
    of = {"session_id": session.session_id, "seq": 99}
    for event in (
        {"type": "usage", "input": 40, "output": 2}, {"type": "work", "seconds": 60.0, "messages": 3},
        {"type": "work", "seconds": 90.0, "messages": 4}, {"type": "context", "used": 3000, "window": 200_000},
    ):
        agents._events.put_nowait({**of, **event})
    agents._owe_what_is_left()
    await agents._settle_at_close(5.0)
    await agents._settle_usage()
    assert (await ledger.get(session.commission_id)).tokens == used + 42
    assert await ledger.last_event_of(session.commission_id, "work") == {"seconds": 90.0, "messages": 4}
    world.let_go()


# -- and it is not owed for good ---------------------------------------------


async def test_what_is_never_taken_is_given_up_where_the_ledger_takes_other_things(world: World) -> None:
    agents, tries = world.host.task_agents, []

    async def never() -> None:
        tries.append(1)
        raise OSError("not that")

    assert not await agents._put_down_at_last("c1", "that", never)
    await nothing_owed(world)
    assert len(tries) == 1 + _OWED_TRIES


async def test_what_cannot_be_written_for_what_it_is_is_not_tried_for_long(world: World) -> None:
    tries = []

    async def never() -> None:
        tries.append(1)
        "\ud83d".encode()

    await world.host.task_agents._put_down_at_last("c1", "that", never)
    await nothing_owed(world)
    assert len(tries) == 2


async def test_what_there_is_no_room_for_is_waited_for_too(world: World) -> None:
    """The ledger itself says so: a page it has already can be written over, and none is added. That is the disk, and not this row."""
    agents, ledger = world.host.task_agents, world.host.ledger
    world.script("ends")
    commission_id = await world.dispatch()
    await world.status(commission_id, "done")
    tries = []

    def rooms(more: int) -> Any:
        return lambda conn: conn.execute(f"PRAGMA max_page_count = {conn.execute('PRAGMA page_count').fetchone()[0] + more}").fetchone()

    async def write() -> None:
        tries.append(1)
        await ledger.append_event(commission_id, "notice", {"text": "x" * 400_000})

    await ledger.run(rooms(0))
    assert await ledger.takes_writes()
    agents._owe_row(commission_id, "a long one", write)
    await wait_until(lambda: len(tries) > _OWED_TRIES + 3 or not agents._rows_owed, what="it being tried for long")
    assert agents._rows_owed
    await ledger.run(rooms(10_000))
    await nothing_owed(world)
    assert len((await ledger.last_event_of(commission_id, "notice"))["text"]) == 400_000


async def test_a_ledger_that_takes_nothing_at_all_is_waited_for(world: World) -> None:
    agents, ledger, tries = world.host.task_agents, world.host.ledger, []

    async def write() -> None:
        tries.append(1)
        await ledger.run(lambda _conn: None)

    disk = Disk(world, "run")
    await agents._put_down_at_last("c1", "that", write)
    await wait_until(lambda: len(tries) > 2 * _OWED_TRIES, what="it being tried for long")
    assert agents._rows_owed
    disk.full = False
    await nothing_owed(world)


async def test_why_it_failed_is_left_out_where_the_ledger_cannot_take_the_words(world: World) -> None:
    """Rather than leave it at work for nobody."""
    agents = world.host.task_agents
    writes = agents._reporter.transition

    async def writing(commission_id: str, status: str, **values: Any) -> Any:
        if status == "failed" and "\ud83d" in values.get("reason", ""):
            values["reason"].encode()
        return await writes(commission_id, status, **values)

    world.monkeypatch.setattr(agents._reporter, "transition", writing)

    async def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("half \ud83d")

    world.monkeypatch.setattr(agents, "_give_session", broken)
    receipt = await world.host.dispatch(WORK, lanlan_name="Lan", lang="en")
    failed = await world.status(receipt.commission_id, "failed")
    assert failed.status_reason == "what came of it could not be put on record"
