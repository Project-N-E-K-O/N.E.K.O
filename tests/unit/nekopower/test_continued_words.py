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

"""What the user said to a commission that did not get done is there for the one that goes on with it: each of it once.

What the earlier one's session never had is said as the user's words of now;
what it had is said as said before, and only to a session that holds nothing
of it. What an agent was told is read from the agent's side (``untold_world.py``).
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.unit.nekopower.host_fakes import wait_until
from tests.unit.nekopower.untold_world import ACP, BUILTIN, DSH, OUTSIDE, World, held, told_in

pytestmark = pytest.mark.integration_serial

WORK, A, B, C, D = "write the menu, one line only", "make it three lines", "keep the logo", "mind the margins", "in green"
ALL = (WORK, A, B, C, D)


@pytest.fixture
async def world(request: Any, tmp_path: Path, monkeypatch: Any) -> Any:
    made = World(request.param, tmp_path, monkeypatch)
    await made.open()
    yield made
    await made.aclose()


def runtimes(*names: str) -> Any:
    return pytest.mark.parametrize("world", names or (BUILTIN, DSH, ACP), indirect=True)


async def session_id(world: World) -> str:
    if world.name == OUTSIDE:
        return await world._theirs()
    if not await world.host.ledger.sessions_named("Shop site"):
        await world.host.open_session("Lan", "Shop site", runtime={ACP: "fake"}.get(world.name, world.name))
    (session,) = await world.host.ledger.sessions_named("Shop site")
    return session.id


async def hand_over(world: World, text: str, **more: str) -> str:
    return await world.host.commission_in_session(await session_id(world), text, **more)


async def add(world: World, commission_id: str, *said: str) -> None:
    for text in said:
        assert await world.host.tell(commission_id, text), text


async def undone(world: World, how: str = "acts") -> str:
    """One that had the work and ``A``, and ends by ``how`` with ``B`` waiting; returns its id."""
    world.script(held())
    commission_id = await hand_over(world, WORK)
    await world.at_turn(1)
    await add(world, commission_id, A)
    # (It acts on what it has before anything goes wrong: that is known to be with it.)
    world.let_go_to(held("acts" if how != "goes_away" else how))
    await world.at_turn(2)
    await add(world, commission_id, B)
    world.acted = True
    if how == "host":
        await world.went_away(cleanly=False)
        await world.open()
        # (What waits for it is read from the ledger where it is next looked for.)
        await world.status(commission_id, "failed")
        return commission_id
    if how == "stopped":
        await world.host.abort(commission_id)
        await world.status(commission_id, "cancelled")
        await world.released()
        return commission_id
    world.let_go()
    await world.failed(commission_id)
    return commission_id


async def last_brief(world: World) -> dict[str, Any]:
    """What a page's "try again" says once more: the last of what the latest turn began with."""
    entries = (await world.host.journal.page(await session_id(world), before=None, limit=200))["entries"]
    turn = [entry for entry in entries if entry["type"] == "turn"][-1]["id"]
    briefs: list[dict[str, Any]] = []
    for entry in entries:
        if entry["turn"] == turn and entry["type"] == "brief":
            briefs.append(entry)
        elif entry["turn"] == turn and entry["type"] != "turn":
            break
    return briefs[-1]


def heard_since(world: World, before: int = 0) -> str:
    """What the agent was told since it had heard so many messages, but for what names an earlier commission: its title is how what it was given begins."""
    # (Built in, the conversation holds the messages before it as well.)
    heard = world.heard()[-1:] if world.name == BUILTIN else world.heard()[before:]
    told = re.sub(r'(earlier commission,? )".*?"', r"\1", "\n".join(heard))
    framed = re.compile(r"[^\n]*you have worked before.*?(=+ [0-9a-f]{16} =+).*?\1", re.S)
    return framed.sub("", told)


async def goes_on(
    world: World, text: str = "", *, brief: dict[str, Any] | None = None, turns: tuple[Any, ...] = (), ends: str = "done",
) -> tuple[str, str]:
    """One that goes on with it, by what the user wrote or by "try again"; returns its id, and what its session was told."""
    said = {"text": text}
    if not text:
        brief = brief or await last_brief(world)
        said = {"text": brief["text"], "again": brief["id"]}
    before = 0 if world.name == BUILTIN else len(world.heard())
    world.script(*turns)
    commission_id = await hand_over(world, **said)
    await world.status(commission_id, ends)
    if ends != "done":
        await world.released()
    return commission_id, heard_since(world, before)


async def forgets(world: World, commission_id: str) -> None:
    await world.begins_anew(commission_id)
    if world.name == BUILTIN:
        world.models.clear()


def before_and_now(told: str) -> tuple[str, str]:
    """What it was told as said before, and all the rest."""
    found = re.search(r"said then and not now.*?^(=+ [0-9a-f]{16} =+)$(.*?)^\1$", told, re.M | re.S)
    return (found[2], told[:found.start()] + told[found.end():]) if found else ("", told)


@runtimes()
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
@pytest.mark.parametrize("how", ["acts", "goes_away", "host", "stopped"])
@pytest.mark.parametrize("typed", [False, True], ids=["try-again", "typed"])
async def test_each_thing_the_user_said_is_there_once(world: World, how: str, forgot: bool, typed: bool) -> None:
    if how == "goes_away" and world.name == BUILTIN:
        pytest.skip("it has no process of its own to lose")
    if how == "stopped" and not typed:
        pytest.skip("a page has no such button for what the user stopped")
    first = await undone(world, how)
    rows = await _states(world, first)
    if forgot:
        await forgets(world, first)
    again = "" if typed else (await last_brief(world))["text"]
    second, told = await goes_on(world, D if typed else "")
    before, now = before_and_now(told)
    given = D if typed else again
    had = [WORK, *(text for text in (A, B) if rows[text] in ("taken", "acted"))]
    waited = [text for text in (A, B) if rows[text] == "waiting"]
    assert B not in had and (how != "stopped" or not waited)
    # Its own words, and those nobody heard: now, once, in the order they were said.
    assert told_in([now], *ALL) == [text for text in ALL if text == given or text in waited]
    # What the earlier one had: as said before, once, and only to a session that holds nothing of it.
    assert told_in([before], *ALL) == ([text for text in had if text != given] if forgot else [])
    assert (await world.host.ledger.get(second)).continues == first
    await world.read_anew()


@runtimes()
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
@pytest.mark.parametrize("began", [False, True], ids=["never-began", "began"])
async def test_what_was_said_to_the_first_is_there_though_the_second_did_not_get_done_either(world: World, began: bool, forgot: bool) -> None:
    first = await undone(world)
    agents = world.host.task_agents
    if began:
        second, _told = await goes_on(world, C, turns=("acts",), ends="failed")
    else:
        pays = agents._pay_first_request

        async def nothing_left(_session: Any) -> bool:
            return False

        world.monkeypatch.setattr(agents, "_pay_first_request", nothing_left)
        second, told = await goes_on(world, C, ends="failed")
        assert world.name == BUILTIN or told_in([told], *ALL) == []
        world.monkeypatch.setattr(agents, "_pay_first_request", pays)
        # (That one never got to its session: the next goes on with the first by name.)
        assert [row.text for row in await world.host.ledger.to_tell_unsaid(second)] == [B]
    if forgot:
        await forgets(world, first)
    third, told = await goes_on(world, D)
    assert (await world.host.ledger.get(third)).continues == (second if began else first)
    before, now = before_and_now(told)
    assert told_in([now], *ALL) == ([D] if began else [B, C, D])
    assert told_in([before], *ALL) == ([] if not forgot else [WORK, A, B, C] if began else [WORK, A])
    # Once it got done, that is the end of it: nothing of all this is said to what comes after.
    fourth, told = await goes_on(world, "and a new one")
    assert told_in([told], *ALL) == [] and (await world.host.ledger.get(fourth)).continues == third


@runtimes(BUILTIN, ACP)
async def test_what_was_said_to_one_that_never_began_is_there_though_the_one_before_it_got_done(world: World) -> None:
    world.script()
    first = await hand_over(world, C)
    await world.status(first, "done")
    await world.released()
    agents = world.host.task_agents
    pays = agents._pay_first_request

    async def nothing_left(session: Any) -> bool:
        await add(world, session.commission_id, A, B)
        return False

    world.monkeypatch.setattr(agents, "_pay_first_request", nothing_left)
    second, _told = await goes_on(world, WORK, ends="failed")
    world.monkeypatch.setattr(agents, "_pay_first_request", pays)
    # (Its session never had it: "try again" goes on with the one that got done, of which nothing is said again.)
    third, told = await goes_on(world)
    assert [(await world.host.ledger.get(each)).continues for each in (second, third)] == [first, first]
    assert told_in([told], *ALL) == [WORK, A, B]


@runtimes(ACP)
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
async def test_what_changed_it_comes_after_what_is_said_once_more(world: World, forgot: bool) -> None:
    """Where the latest turn began with the work itself, that is what "try again" says: what was said later is no older for that."""
    world.script(held("acts"))
    first = await hand_over(world, WORK)
    await world.at_turn(1)
    await add(world, first, A, B)
    world.acted = True
    world.let_go()
    await world.failed(first)
    entries = (await world.host.journal.page(await session_id(world), before=None, limit=200))["entries"]
    if forgot:
        await forgets(world, first)
    _second, told = await goes_on(world, brief=next(entry for entry in entries if entry["type"] == "brief" and entry["text"] == WORK))
    assert told_in([told], *ALL) == [WORK, A, B]
    page = await world.host.journal.page(await session_id(world), before=None, limit=200)
    last = [entry for entry in page["entries"] if entry["type"] == "turn"][-1]["id"]
    assert [entry["text"] for entry in page["entries"] if entry["turn"] == last and entry["type"] == "brief"] == [WORK, A, B]


@runtimes(ACP, OUTSIDE)
async def test_what_the_user_wrote_anew_is_said_last_also_on_the_page(world: World) -> None:
    await undone(world)
    second, told = await goes_on(world, WORK)
    assert told_in([told], *ALL) == [B, WORK]
    # (One the user began in another program is told what they say, and no word of the host's.)
    assert world.name != OUTSIDE or told == f"{B}\n\n{WORK}"
    entries = (await world.host.journal.page(await session_id(world), before=None, limit=200))["entries"]
    briefs = [entry for entry in entries if entry["commission"] == second and entry["type"] == "brief"]
    assert [entry["text"] for entry in briefs] == [B, WORK]
    assert not any(entry.get("unheard") or entry.get("unsaid") for entry in briefs)


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("queued", [False, True], ids=["as-it-is-given", "while-it-waits"])
async def test_what_the_user_put_back_into_the_input_is_not_said_twice(world: World, queued: bool) -> None:
    await undone(world)
    if not queued:
        _second, told = await goes_on(world, f"{B}\n{D}")
        assert told_in([told], *ALL) == [B, D]
        return
    world.full()
    before = len(world.heard())
    second = await hand_over(world, D)
    await add(world, second, B)
    world.script()
    world.room()
    await world.status(second, "done")
    assert told_in([heard_since(world, before)], *ALL) == [D, B]


@runtimes(ACP)
async def test_what_goes_on_with_another_says_it_and_not_that_one_as_well(world: World) -> None:
    """Taken up again itself after all, it is told what is new, and not what its session had from the other."""
    first = await undone(world)
    await goes_on(world, C, turns=("acts",), ends="failed")
    before = len(world.heard())
    await world.goes_on(first, D)
    assert told_in(world.heard()[before:], A, B, C, D) == [D]


@runtimes()
async def test_one_begun_anew_once_more_is_told_all_of_it_again(world: World) -> None:
    """The same commission, taken up in yet another session: with what the one before it was told."""
    first = await undone(world)
    second, _told = await goes_on(world, C, turns=("acts",), ends="failed")
    await forgets(world, first)
    before = 0 if world.name == BUILTIN else len(world.heard())
    await world.goes_on(second, D)
    framed, now = before_and_now(heard_since(world, before))
    assert told_in([framed], *ALL) == [WORK, A, B] and told_in([now], *ALL) == [C, D]


@runtimes(ACP)
async def test_an_answer_nobody_heard_comes_with_what_was_asked(world: World) -> None:
    from nekopower.host.task_agents.untold import Word

    # (Its session read something outside: so may what it asks.)
    await world.host.ledger.update_session(await session_id(world), space_tainted=1)
    world.script("asks")
    first = await hand_over(world, WORK)
    await world.at_rest(first)
    await world.status(first, "waiting_user")
    (session,) = world.host.task_agents._sessions.values()

    async def on_its_way(*_args: Any, **_more: Any) -> None:
        """It never gets there."""

    world.monkeypatch.setattr(world.host.task_agents._runtime_of(session), "prompt", on_its_way)
    assert await world.host.answer(first, A)
    await world.went_away(cleanly=False)
    await world.open()
    await world.status(first, "failed")
    await forgets(world, first)
    agents, said = world.host.task_agents, []
    delivers = agents._answer_delivery

    @asynccontextmanager
    async def noted(session: Any, parts: Any) -> Any:
        async with delivers(session, parts) as render:
            yield lambda texts: said.append(list(texts)) or render(texts)

    world.monkeypatch.setattr(agents, "_answer_delivery", noted)
    _second, told = await goes_on(world, D)
    before, now = before_and_now(told)
    assert f"You asked: Which colour?\nThe user answered: {A}\n\n{D}" in now
    assert told_in([before], *ALL) == [WORK] and told_in([now], *ALL) == [A, D]
    # That it is of outside is seen by what decides which answers of others may go along, though it is told with the work itself.
    assert [part.tainted for part in said[0] if isinstance(part, Word) and D in part.text] == [True]
    # Nor does a page have to look for it: it stands with the answer there, and with nothing else.
    entries = (await world.host.journal.page(await session_id(world), before=None, limit=200))["entries"]
    assert [(entry["text"], entry.get("asked")) for entry in entries if entry["type"] == "brief"] == [(WORK, None), (A, "Which colour?"), (D, None)]


@runtimes(ACP)
async def test_what_is_too_long_for_it_is_left_out_from_the_oldest_and_stays_not_heard(world: World) -> None:
    from config.nekopower_settings import TASK_AGENT_SAID_EARLIER_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import TASK_AGENT_SAID_EARLIER_LEFT_OUT as LEFT_OUT

    await undone(world)
    world.script(held("acts"))
    long = "the footer is to be blue " * (TASK_AGENT_SAID_EARLIER_MAX_TOKENS // 6 - 20)
    second = await hand_over(world, C)
    before = world.turns()
    await world.at_turn(before)
    await add(world, second, B + " as it is", long.strip())
    world.let_go()
    await world.failed(second)
    _third, told = await goes_on(world, D)
    assert LEFT_OUT not in told and told.count(long.strip()) == 1 and B + " as it is" in told
    # Of three as long, the last is what there is room for.
    world.script(held("acts"))
    fourth = await hand_over(world, C)
    await world.at_turn(world.turns())
    await add(world, fourth, "one " + long.strip(), "two " + long.strip())
    world.let_go()
    await world.failed(fourth)
    # (Nor does it bear on which tools are there from the first turn on.)
    from nekopower import device_intent

    looked_at, classify = [], device_intent.classify_device_intent
    world.monkeypatch.setattr(
        device_intent, "classify_device_intent", lambda text, **more: looked_at.append(text) or classify(text, **more),
    )
    fifth, told = await goes_on(world, D)
    assert LEFT_OUT in told and "two the footer" in told and "one the footer" not in told
    assert looked_at and "two the footer" in looked_at[0] and not any("one the footer" in text for text in looked_at)
    assert [row.text[:3] for row in await world.host.ledger.to_tell_waiting(fourth)] == ["one"]
    assert (await world.host.ledger.get(fifth)).status == "done"
    # One that is too long all by itself is not said by half: it waits where it was said, whole.
    world.script(held("acts"))
    sixth = await hand_over(world, C)
    await world.at_turn(world.turns())
    whole = f"{long}{long}and not the logo"
    await add(world, sixth, whole)
    world.let_go()
    await world.failed(sixth)
    _seventh, told = await goes_on(world, D)
    assert LEFT_OUT in told and "the footer is to be blue" not in told
    assert [row.text for row in await world.host.ledger.to_tell_waiting(sixth)] == [whole]


@runtimes(BUILTIN)
async def test_a_note_of_another_session_does_not_speak_for_the_user(world: World) -> None:
    """What nobody heard waits for the user to go on with it: a commission filed for somebody else's words is not told it as theirs."""
    first = await undone(world)
    note, _made = await world.host.ledger.create(
        lanlan_name="Lan", title="a note", dispatch_text="a note", source="session", route="task_agent",
        session_id=await session_id(world), continues=first,
    )
    from nekopower.host.task_agents.earlier import said_earlier

    found = said_earlier(await world.host.ledger.said_along(note.id))
    # (Nor what is in the conversation as it is.)
    assert (found.now, found.over, found.before) == ([], [], [])


@runtimes(ACP)
@pytest.mark.parametrize("typed", [False, True], ids=["try-again", "typed"])
async def test_what_was_said_while_it_waited_for_a_place_comes_last_on_the_page_as_it_does_for_the_agent(world: World, typed: bool) -> None:
    """What is carried along is put down once it starts: later than what was said while it waited, and said before that."""
    await undone(world)
    brief = await last_brief(world)
    said = {"text": D} if typed else {"text": brief["text"], "again": brief["id"]}
    before = len(world.heard())
    world.full()
    second = await hand_over(world, **said)
    await add(world, second, C)
    world.script()
    world.room()
    await world.status(second, "done")
    expected = [B, D, C] if typed else [brief["text"], *([B] if brief["text"] != B else []), C]
    assert told_in([heard_since(world, before)], *ALL) == expected
    assert (await last_brief(world))["text"] == C
    entries = (await world.host.journal.page(await session_id(world), before=None, limit=200))["entries"]
    assert [entry["text"] for entry in entries if entry["commission"] == second and entry["type"] == "brief"] == expected


@pytest.mark.parametrize("earlier", ["first", "then"])
@pytest.mark.parametrize("began", [False, True], ids=["being-set-up", "began"])
def test_what_is_carried_along_stands_before_what_was_said_meanwhile(earlier: str, began: bool) -> None:
    from nekopower.host.journal.entries import Facts, Row, normalize

    rows = [("created", {"source": "console"}), ("told", {"text": C, "queued": True, "_waits": True}),
            ("told", {"text": B, "queued": True, "_waits": True, "_earlier": earlier, "_said_at": 3.0}), *([("turn_start", {})] if began else [])]
    facts = Facts(id="c", source="console", dispatch_text=D, user_text=D, status="working")
    made = normalize(facts, [Row(rowid=at, seq=at, ts=float(at), type=kind, payload=payload) for at, (kind, payload) in enumerate(rows, start=10)])
    assert [entry["text"] for entry in made.entries if entry["type"] == "brief"] == ([B, D, C] if earlier == "first" else [D, B, C])
    # Each with when it was said; the turn is not as old as what was said to another.
    assert {entry["text"]: entry["at"] for entry in made.entries if entry["type"] == "brief"} == {D: 10.0, C: 11.0, B: 3.0}
    assert [entry["at"] for entry in made.entries if entry["type"] == "turn"] == ([11.0] if began else [])
    if not began:
        # A page that looks on puts each where its row says, and is told of every one that stands elsewhere now.
        briefs = [entry for entry in made.entries if entry["type"] == "brief"]
        assert len({entry["cursor"] for entry in briefs}) == 3
        assert all(entry["rev"] >= 12 for entry in briefs)


def test_a_page_has_all_that_was_asked_within_a_limit() -> None:
    from config.nekopower_settings import TASK_AGENT_ASKED_BEFORE_MAX_TOKENS
    from nekopower.host.journal.kinds import asked_of
    from utils.tokenize import count_tokens

    assert asked_of({"questions": [{"id": "a", "question": "Which colour?", "options": [{"label": "Red"}]}, {"question": "Which size?"}]}) == "Which colour?\nWhich size?"
    assert asked_of({"question": "Which?", "details": "the first, or the last"}) == "Which?\nthe first, or the last" and asked_of(None) == ""
    assert 0 < count_tokens(asked_of({"question": "which one " * 2000})) <= TASK_AGENT_ASKED_BEFORE_MAX_TOKENS


def test_a_question_takes_its_room_with_the_answer() -> None:
    from config.nekopower_settings import TASK_AGENT_ASKED_BEFORE_MAX_TOKENS, TASK_AGENT_SAID_EARLIER_MAX_TOKENS
    from nekopower.host.task_agents.earlier import Said, room_beside, within
    from nekopower.host.task_agents.untold import Word
    from utils.tokenize import count_tokens

    answer = Word("c", "answer", "yes", (1, 0), asked={"question": "which of them " * 1000}, earlier="first")
    room, alone = room_beside([answer, Word("c", "said", "all else is its own " * 1000, (2, 0))])
    assert not alone and room <= TASK_AGENT_SAID_EARLIER_MAX_TOKENS - TASK_AGENT_ASKED_BEFORE_MAX_TOKENS
    assert room_beside([]) == (TASK_AGENT_SAID_EARLIER_MAX_TOKENS, True)
    # Also where the answer itself has to be cut.
    (told,) = _along({"given": WORK, "said": [("a long answer " * 1000, "taken", "answer")]})
    told.rows[0].more["asked"] = answer.asked
    ((_each, text),), left_out = within([Said("c0:2", "answer", (str(told.rows[0].text),), 0.0, 0, 0, told.rows[0], heard_with=0)], 2400, cuts=True)
    assert left_out and 0 < count_tokens(text) <= TASK_AGENT_SAID_EARLIER_MAX_TOKENS - TASK_AGENT_ASKED_BEFORE_MAX_TOKENS


def _along(*told: dict[str, Any]) -> list[Any]:
    """Commissions as the ledger has them, the last being the one that goes on with the others; of each what was said to it, and what became of that."""
    from types import SimpleNamespace

    from nekopower.host.ledger import SaidTo, ToTell

    number, along = 0, []
    for at, one in enumerate(told):
        rows = []
        for place, (text, state, *more) in enumerate(one.get("said", ()), start=2):
            number += 1
            rows.append(ToTell(
                id=number, commission_id=f"c{at}", kind=(more or ["said"])[0], text=text, tainted=False, more={}, question_id=None, again_of=None,
                event_seq=place, state=state, reason="", session_id="s", created_at=0.0, settled_at=None, refused=0,
            ))
        commission: Any = SimpleNamespace(
            id=f"c{at}", session_id=one.get("session", "s"), source=one.get("source", "console"), parent_id=None, user_text=one["given"], dispatch_text=one.get("task", one["given"]),
            created_at=0.0, status=one.get("status", "failed"),
        )
        along.append(SaidTo(
            commission, f"c{at}:1", one.get("again", ""), one.get("opened", True), one.get("is_there", False), tuple(rows),
            filed_at=at * 100, said_at=tuple(one.get("at", range(at * 100 + 1, at * 100 + 1 + len(rows)))),
            **{name: frozenset(row.id for row in rows if row.text in one.get(name, ())) for name in ("elsewhere", "maybe_elsewhere")},
        ))
    return along


def _found(*told: dict[str, Any]) -> dict[str, list[str]]:
    from nekopower.host.task_agents.earlier import said_earlier

    found = said_earlier(_along(*told))
    return {
        "had": [each.text for each in found.before], "first": [each.text for each in found.now if each.is_before],
        "then": [each.text for each in found.now if not each.is_before], "over": found.over,  # type: ignore[dict-item]
    }


def test_the_same_words_said_again_to_a_later_one_are_said_once_and_last() -> None:
    blue, green = "make it blue", "make it green"
    # They changed their mind and back: what they said last is what they want.
    assert _found({"given": blue, "said": [(green, "taken")]}, {"given": blue, "status": "queued"})["had"] == [green]
    assert _found({"given": WORK, "said": [(blue, "taken"), (green, "taken"), (blue, "taken")]}, {"given": D, "status": "queued"})["had"] == [
        WORK, blue, green, blue,
    ]
    # Said once more by a page's button they are no later than they were.
    again = {"given": blue, "again": "c0:1", "status": "queued"}
    assert _found({"given": blue, "said": [(green, "waiting")]}, again) == {"had": [], "first": [], "then": [green], "over": []}
    assert _found({"given": blue, "said": [(green, "taken")]}, {"given": blue, "again": "c0:1"}, {"given": D, "status": "queued"})["had"] == [blue, green]


def test_what_was_said_once_more_and_taken_back_leaves_it_as_it_was_said_before() -> None:
    blue, green, new = "make it blue", "make it green", {"given": D, "status": "queued"}
    first = {"given": blue, "said": [(green, "taken")]}
    assert _found(first, {"given": "a border", "said": [(green, "void")]}, new)["had"] == [blue, green, "a border"]
    assert _found(first, {"given": "a border", "said": [(green, "taken")]}, new)["had"] == [blue, "a border", green]


def test_only_what_is_said_now_stands_for_what_was_said_before() -> None:
    from nekopower.host.task_agents.earlier import said_earlier

    green = "make it green"
    first = {"given": WORK, "said": [(green, "taken"), (A, "waiting")]}
    later = {"given": "a border", "said": [(f"{green}\n{A}\nand so on", "waiting")]}
    # Nobody but another session has filed it: the user is not speaking, and what waits goes on waiting.
    assert _found(first, later, {"given": D, "source": "session", "status": "queued"})["had"] == [WORK, green, "a border"]
    found = said_earlier(_along(first, later, {"given": D, "status": "queued"}))
    assert [each.text for each in found.before] == [WORK, "a border"] and len(found.over) == 1
    # There is no room for it: what it says once more is as it was.
    (long,) = found.now
    found.leave_out({long.entry})
    assert [each.text for each in found.before] == [WORK, green, "a border"] and found.over == []


def test_what_merely_stands_within_other_words_is_something_else() -> None:
    new = {"given": "make the logo bigger", "status": "queued"}
    assert _found({"given": WORK, "said": [("the logo", "waiting")]}, new)["first"] == ["the logo"]
    assert _found({"given": WORK, "said": [("the logo", "waiting")]}, {"given": "bigger\nthe logo", "status": "queued"}) == {
        "had": [WORK], "first": [], "then": [], "over": [1],
    }
    # Two questions answered alike were both answered.
    yes = {"given": WORK, "said": [("yes", "taken", "answer")]}
    assert _found(yes, {"given": "yes", "said": [("yes", "taken", "answer")]}, new)["had"] == [WORK, "yes", "yes", "yes"]


def test_what_the_user_called_off_is_not_said_after_all() -> None:
    new = {"given": D, "status": "queued"}
    assert _found({"given": WORK, "said": [(A, "taken"), (B, "void")], "status": "cancelled"}, new) == {"had": [WORK, A], "first": [], "then": [], "over": []}
    assert _found({"given": WORK, "opened": False, "status": "cancelled"}, new)["first"] == []
    # What nobody took of one whose start failed is said; so is what it was given itself.
    assert _found({"given": WORK, "opened": False, "said": [(A, "waiting")]}, new)["first"] == [WORK, A]
    # One that is under way again says its own.
    assert _found({"given": WORK, "said": [(A, "waiting")], "status": "working"}, new)["first"] == []


def test_what_the_conversation_holds_is_not_said_again_and_all_else_is() -> None:
    new = {"given": D, "status": "queued"}
    first, second = {"given": WORK, "said": [(A, "taken")]}, {"given": C}
    assert _found({**first, "is_there": True}, new)["had"] == []
    # Begun anew for the second, which was told the first with it.
    assert _found(first, {**second, "is_there": True}, new)["had"] == []
    # Worked on in a copy, or in another session, or begun anew and never opened: whatever is in the conversation, that is not.
    assert _found(first, second, new)["had"] == [WORK, A, C]


def test_what_the_conversation_may_hold_takes_no_room_from_what_it_does_not() -> None:
    from nekopower.host.task_agents.earlier import of_before, said_earlier
    from utils.tokenize import count_tokens

    def told(room: int, *, not_there: str, maybe: str, cuts: bool = False) -> tuple[list[str], bool]:
        one = {"given": WORK, "is_there": True, "said": [(A, "taken"), (B, "taken")], "elsewhere": [not_there], "maybe_elsewhere": [maybe]}
        kept, is_left_out = of_before(said_earlier(_along(one, {"given": D, "status": "queued"})).before, room, cuts=cuts)
        return [text for _each, text in kept], is_left_out

    both = count_tokens(A) + count_tokens(B)
    assert told(both, not_there=A, maybe=B) == told(both, not_there=B, maybe=A) == ([A, B], False)
    assert told(both - 1, not_there=A, maybe=B) == ([A], True) and told(both - 1, not_there=B, maybe=A) == ([B], True)
    # (What is said by half is what there would be without the other.)
    (part,), is_left_out = told(2, not_there=A, maybe=B, cuts=True)
    assert part and A.startswith(part) and is_left_out


def test_what_she_handed_over_is_said_with_the_task_and_not_by_the_words_that_led_to_it_alone() -> None:
    task, words = "convert the May report to PDF", "yes, do that one too"
    handed = {"given": words, "task": task, "source": "dispatch", "status": "failed"}
    both = f"Commission c0\n{task}\nWhat the user said: {words}"
    new = {"given": D, "status": "queued"}
    assert _found(handed, new)["had"] == [both]
    assert _found({**handed, "opened": False}, new)["first"] == [both]
    # A page's "try again" says the task: only their words are left to say.
    assert _found(handed, {"given": task, "again": "c0:1", "status": "queued"})["had"] == [words]
    assert _found({**handed, "given": task}, new)["had"] == [task]


def test_an_outline_tells_of_what_was_given_and_not_of_what_was_said_before_that() -> None:
    from nekopower.host.journal.entries import Facts, Row, normalize

    rows = [("created", {"source": "console"}), ("told", {"text": B, "queued": True, "_waits": True, "_earlier": "first"}), ("turn_start", {})]
    facts = Facts(id="c", source="console", dispatch_text=D, user_text=D, status="working")
    made = normalize(facts, [Row(rowid=at, seq=at, ts=float(at), type=kind, payload=payload) for at, (kind, payload) in enumerate(rows, start=10)])
    assert [outline["brief"] for outline in made.outlines] == [D]
    assert [entry.get("earlier") for entry in made.entries if entry["type"] == "brief"] == [True, None]


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("ends", ["taken-back", "switched-off", "stopped", "no-quota", "host-gone"])
async def test_what_one_was_to_be_told_waits_where_it_was_where_that_comes_to_nothing_before_it_is(world: World, ends: str) -> None:
    """The user goes on with it once more: it is said then, once, whatever became of the one in between."""
    first = await undone(world)
    agents, host = world.host.task_agents, world.host
    pays, on = agents._pay_first_request, True
    # (What is on the user's page as they hand it over: all that is said to it since is news to them.)
    seen = await host.ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]) + 1

    async def meanwhile(session: Any) -> bool:
        nonlocal on
        assert [word.text for word in agents._untold.of(session.commission_id)] == [B]
        if ends == "taken-back":
            await host.abort(session.commission_id, unless_told_since=(seen, ()))
            await host.was_taken_back(session.commission_id)
        elif ends == "stopped":
            await host.abort(session.commission_id)
        elif ends == "switched-off":
            on = False
        elif ends == "host-gone":
            await host.ledger.close()
        return ends not in ("no-quota", "host-gone")

    world.monkeypatch.setattr(host, "_agency_takes_work", lambda: on)
    world.monkeypatch.setattr(agents, "_pay_first_request", meanwhile)
    handed = asyncio.ensure_future(hand_over(world, D))
    done, _ = await asyncio.wait([handed], timeout=30)
    assert done
    if ends == "host-gone":
        assert handed.exception() is not None
        await host.shutdown()
        await world.open()
    else:
        assert (handed.exception() is not None) == (ends == "switched-off")
        await world.released()
        world.monkeypatch.setattr(agents, "_pay_first_request", pays)
        on = True
        await world.read_anew()
    assert [row.text for row in await world.host.ledger.to_tell_waiting(first)] == [B]
    _third, told = await goes_on(world, C)
    assert told_in([told], *ALL) == ([B, D, C] if ends in ("no-quota", "host-gone") else [B, C])
    assert await world.host.ledger.to_tell_waiting(first) == []
    await world.read_anew()


@runtimes(BUILTIN, ACP)
async def test_what_the_user_stopped_once_it_had_begun_is_called_off_with_it(world: World) -> None:
    await undone(world)
    turns = world.turns()
    world.script(held())
    second = await hand_over(world, D)
    await world.at_turn(turns + 1)
    if world.name != BUILTIN:
        await wait_until_opened(world, second)
    await world.host.abort(second)
    await world.released()
    _third, told = await goes_on(world, C)
    assert told_in([told], *ALL) == [C]


async def wait_until_opened(world: World, commission_id: str) -> None:
    async def opened() -> bool:
        return any(event.type == "opened" for event in await world.host.ledger.events(commission_id))

    await wait_until(opened, what="its opening being on record")


@runtimes(BUILTIN, ACP)
async def test_a_commission_filed_for_a_note_does_not_stand_in_the_way(world: World) -> None:
    first = await undone(world)
    note, _made = await world.host.ledger.create(
        lanlan_name="Lan", title="a note", dispatch_text="a note", source="session", route="task_agent",
        session_id=await session_id(world), continues=first, status="done",
    )
    await world.host.ledger.append_event(note.id, "opened", {"session_id": await session_id(world)})
    third, told = await goes_on(world, D)
    assert (await world.host.ledger.get(third)).continues == note.id
    assert told_in([told], *ALL) == [B, D]


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("ends", ["no-quota", "stopped"])
async def test_a_session_begun_anew_that_was_told_nothing_holds_nothing(world: World, ends: str) -> None:
    first = await undone(world)
    await forgets(world, first)
    agents = world.host.task_agents
    pays = agents._pay_first_request

    async def not_now(session: Any) -> bool:
        if ends == "stopped":
            await world.host.abort(session.commission_id)
        return ends == "stopped"

    world.monkeypatch.setattr(agents, "_pay_first_request", not_now)
    second = await hand_over(world, C)
    await world.status(second, "failed", "cancelled")
    await world.released()
    world.monkeypatch.setattr(agents, "_pay_first_request", pays)
    _third, told = await goes_on(world, D)
    before, now = before_and_now(told)
    assert told_in([before], *ALL) == [WORK, A]
    assert told_in([now], *ALL) == ([B, C, D] if ends == "no-quota" else [B, D])
    assert "worked on above in this conversation" not in told and "The conversation it was worked on in is no longer kept" in told


@runtimes(ACP)
async def test_one_passed_by_as_the_one_before_it_was_taken_up_again_is_heard_too(world: World) -> None:
    first = await undone(world)
    world.script(held("acts"))
    second = await hand_over(world, C)
    await wait_until_opened(world, second)
    await add(world, second, "in capitals")
    world.let_go()
    await world.failed(second)
    world.script("acts")
    assert await world.host.tell(first, D)
    await world.failed(first)
    third, told = await goes_on(world, "and a border")
    assert (await world.host.ledger.get(third)).continues == first
    assert told_in([told], "in capitals", "and a border", *ALL) == ["in capitals", "and a border"]


@runtimes()
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
@pytest.mark.parametrize("how", ["its-process-went-away", "the-host-shut-down", "the-host-gone"])
@pytest.mark.parametrize("typed", [False, True], ids=["try-again", "typed"])
async def test_what_waited_for_an_answer_that_never_came_is_there_once(world: World, how: str, forgot: bool, typed: bool) -> None:
    """It had asked the user something, and what they had said before that waited with the host for the answer: all of that is with the next one, but for what they took back."""
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    agents, ledger = world.host.task_agents, world.host.ledger
    world.script(held("asks"))
    first = await hand_over(world, WORK)
    await world.at_turn(1)
    await add(world, first, A, C, B)
    await wait_until(lambda: [len(of.given) for of in agents._sessions.values()] == [4], what="its runtime having it")
    world.let_go_to()
    await world.status(first, "waiting_user")
    await world.at_rest(first)
    waited = await ledger.unheard(first)
    assert world.turns() == 1 and len(waited) == 3
    assert await world.host.take_back(first, waited[1])
    if how == "its-process-went-away":
        (session,) = agents._sessions.values()
        if world.name == BUILTIN:
            agents._on_runtime_event({"type": "ended", "session_id": session.session_id, "seq": 99, "reason": "error", "error": PROCESS_EXITED_ERROR})
        else:
            agents._runtime_of(session)._sessions[session.session_id].process.connection.kill()
        await world.failed(first)
    else:
        await world.went_away(cleanly=how == "the-host-shut-down")
        await world.open()
        await world.status(first, "failed")
    if forgot:
        await forgets(world, first)
    again = "" if typed else (await last_brief(world))["text"]
    second, told = await goes_on(world, D if typed else "")
    before, now = before_and_now(told)
    given = D if typed else again
    assert told_in([now], *ALL) == [text for text in ALL if text == given or text in (A, B)]
    assert told_in([before], *ALL) == ([WORK] if forgot and given != WORK else [])
    assert (await world.host.ledger.get(second)).continues == first and await world.host.ledger.unheard(second) == []
    await world.read_anew()


@runtimes()
async def test_what_waited_for_an_answer_and_the_answer_are_there_once_where_the_host_went_away_as_they_were_sent(world: World) -> None:
    world.script(held("asks"))
    first = await hand_over(world, WORK)
    await world.at_turn(1)
    await add(world, first, A, B)
    world.let_go_to()
    await world.status(first, "waiting_user")
    await world.at_rest(first)
    (session,) = world.host.task_agents._sessions.values()

    async def on_its_way(*_args: Any, **_more: Any) -> None:
        """It never gets there."""

    world.monkeypatch.setattr(world.host.task_agents._runtime_of(session), "prompt", on_its_way)
    assert await world.host.answer(first, C)
    await world.went_away(cleanly=False)
    await world.open()
    await world.status(first, "failed")
    _second, told = await goes_on(world, D)
    assert told_in([told], *ALL) == [A, B, C, D]
    await world.read_anew()


def test_what_was_said_to_one_taken_up_again_after_the_next_was_filed_is_said_after_what_that_one_was_told() -> None:
    blue, green = "make it blue", "make it green"
    first, new = {"given": WORK, "said": [(A, "taken"), (blue, "taken")], "at": (1, 250)}, {"given": D, "status": "queued"}
    assert _found(first, {"given": C, "said": [(green, "taken")]}, new)["had"] == [WORK, A, C, green, blue]
    # An answer put on record late, or not at all yet, stands where it was asked for all the same.
    late = {"given": WORK, "said": [(A, "taken"), (blue, "taken", "answer"), (B, "taken")]}
    for at in ((1, 250, 3), (1, None, 3), (None, None, None)):
        assert _found({**late, "at": at}, {"given": C}, new)["had"] == [WORK, A, blue, B, C]


@runtimes(ACP)
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
async def test_each_is_heard_once_whichever_of_the_two_is_gone_on_with_first(world: World, forgot: bool) -> None:
    """One carried it and failed before it was opened; the one before it, taken up again itself, says it. Then so does nobody else."""
    first = await undone(world)
    agents = world.host.task_agents
    pays = agents._pay_first_request

    async def nothing_left(_session: Any) -> bool:
        return False

    world.monkeypatch.setattr(agents, "_pay_first_request", nothing_left)
    second, _told = await goes_on(world, C, ends="failed")
    world.monkeypatch.setattr(agents, "_pay_first_request", pays)
    before = len(world.heard())
    world.script("acts")
    assert await world.host.tell(first, "in blue")
    await world.failed(first)
    assert await world.host.ledger.to_tell_waiting(second) == []
    if forgot:
        await forgets(world, first)
    await world.goes_on(second, D)
    told = "\n".join(world.heard()[before:])
    framed, _now = before_and_now(told)
    assert told_in([told], B, C, D, "in blue") == [B, "in blue", C, *([B, "in blue"] if forgot else []), D]
    assert told_in([framed], B, "in blue") == ([B, "in blue"] if forgot else [])
    await world.read_anew()


def _starts_come_to(world: World, ends: str, *said: str) -> None:
    """From here on the user says these as a start is under way, and then it comes to nothing: no quota is left, or they stop it or take it back. "": starts go through again."""
    agents = world.host.task_agents
    pays = getattr(agents, "pays_as_ever", agents._pay_first_request)

    async def not_now(session: Any) -> bool:
        await add(world, session.commission_id, *said)
        if ends != "no-quota":
            await world.host.abort(session.commission_id)
        if ends == "taken-back":
            await world.host.was_taken_back(session.commission_id)
        return ends != "no-quota"

    world.monkeypatch.setattr(agents, "pays_as_ever", pays, raising=False)
    world.monkeypatch.setattr(agents, "_pay_first_request", not_now if ends else pays)


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("ends", ["taken-back", "stopped", "no-quota"])
async def test_what_the_very_first_was_given_is_there_though_the_next_came_to_nothing_too(world: World, ends: str) -> None:
    """Nothing was ever opened in the session: each goes on with the one filed last, whatever became of that."""
    _starts_come_to(world, "no-quota", A)
    first = await hand_over(world, WORK)
    await world.status(first, "failed")
    await world.released()
    _starts_come_to(world, ends)
    second = await hand_over(world, C)
    await world.status(second, "failed", "cancelled")
    await world.released()
    _starts_come_to(world, "")
    third, told = await goes_on(world, D)
    assert (await world.host.ledger.get(third)).continues == second
    assert told_in([told], *ALL) == [WORK, A, *([C] if ends == "no-quota" else []), D]


@runtimes(BUILTIN, ACP)
async def test_what_one_was_given_is_said_nowhere_else_once_that_begins_after_all(world: World) -> None:
    _starts_come_to(world, "no-quota")
    first = await hand_over(world, WORK)
    await world.status(first, "failed")
    await world.released()
    second = await hand_over(world, C)
    await world.status(second, "failed")
    await world.released()
    assert [row.text for row in await world.host.ledger.to_tell_waiting(second)] == [WORK]
    _starts_come_to(world, "")
    world.script("acts")
    world.acted = True
    assert await world.host.tell(first, A)
    await world.failed(first)
    assert await world.host.ledger.to_tell_waiting(second) == []
    before = len(world.heard())
    if world.name != BUILTIN:
        assert told_in([heard_since(world)], *ALL) == [WORK, A]
    await world.goes_on(second, D)
    assert told_in([heard_since(world, before)], *ALL) == [C, D]


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
async def test_what_went_out_with_one_stopped_as_it_began_is_with_its_session(world: World, forgot: bool) -> None:
    """Before its agent put out anything, too: it has what it was sent."""
    first = await undone(world)
    turns = world.turns()
    world.script(held())
    second = await hand_over(world, D)
    await world.at_turn(turns + 1)
    if world.name != BUILTIN:
        await wait_until_opened(world, second)
    else:
        # (That its session has the message is heard of after the model was asked.)
        await wait_until(lambda: world.host.task_agents._sessions[second].taken >= 1, what="its opening being taken")
    await world.host.abort(second)
    await world.released()
    await wait_until_opened(world, second)
    assert await world.host.ledger.to_tell_waiting(first) == []
    if forgot:
        await forgets(world, first)
    third, told = await goes_on(world, C)
    before, now = before_and_now(told)
    assert (await world.host.ledger.get(third)).continues == second
    assert told_in([before], *ALL) == ([WORK, A, B, D] if forgot else []) and told_in([now], *ALL) == [C]
    assert ("worked on above in this conversation" in told) != forgot
    await world.read_anew()


async def _stopped_before_that_is_heard_of(world: World, text: str, *, puts_out: str = "") -> str:
    """Hand over one that is stopped with its model at work and before its session says that it has what it was given: that is said once it is in the transcript. (``puts_out``: something the model says before that, and is heard of after the stop.)"""
    from nekopower.runtime.session import SessionRecorder

    agents, turns, appends = world.host.task_agents, world.turns(), SessionRecorder._append

    def is_stopped() -> bool:
        return any(each.stands is not None and each.stands.status == "cancelled" for each in agents._sessions.values())

    async def once_stopped(recorder: Any, entry: Any) -> None:
        nonlocal puts_out
        await wait_until(is_stopped, timeout=30, what="the stop being on record")
        if puts_out:
            session = agents._sessions[commission_id]
            said, puts_out = {"type": "text", "session_id": session.session_id, "delta": puts_out}, ""
            agents._events.put_nowait(said)
        await appends(recorder, entry)

    world.monkeypatch.setattr(SessionRecorder, "_append", once_stopped)
    world.script(held())
    commission_id = await hand_over(world, text)
    await world.at_turn(turns + 1)
    assert agents._sessions[commission_id].taken == 0
    await world.host.abort(commission_id)
    await world.released()
    world.monkeypatch.setattr(SessionRecorder, "_append", appends)
    return commission_id


@runtimes(BUILTIN)
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
async def test_what_went_out_is_with_its_session_too_where_that_is_heard_of_only_after_the_stop(world: World, forgot: bool) -> None:
    first = await undone(world)
    second = await _stopped_before_that_is_heard_of(world, D)
    assert await world.host.ledger.to_tell_waiting(first) == []
    await world.read_anew()
    if forgot:
        await forgets(world, first)
    third, told = await goes_on(world, C)
    before, now = before_and_now(told)
    assert (await world.host.ledger.get(third)).continues == second
    assert told_in([before], *ALL) == ([WORK, A, B, D] if forgot else []) and told_in([now], *ALL) == [C]
    assert told_in(world.heard(), B) == [B]


@runtimes(BUILTIN)
async def test_what_went_out_is_said_nowhere_else_also_where_its_model_was_heard_first(world: World) -> None:
    """By what the model says it is on record already that the stopped one had begun."""
    first = await undone(world)
    second = await _stopped_before_that_is_heard_of(world, D, puts_out="on it")
    opened = [event for event in await world.host.ledger.events(second) if event.type == "opened"]
    assert len(opened) == 1 and await world.host.ledger.to_tell_waiting(first) == []
    await world.read_anew()
    _third, told = await goes_on(world, C)
    assert told_in([told], *ALL) == [C]


@runtimes(BUILTIN)
@pytest.mark.parametrize("puts_out", ["", "on it"], ids=["nothing-heard", "its-model-heard-first"])
async def test_what_went_out_with_one_stopped_before_that_was_heard_of_was_said_before_in_a_copy(world: World, puts_out: str) -> None:
    first, source, ledger = await undone(world), await session_id(world), world.host.ledger
    copy = (await world.host.fork_session(source)).id
    await _stopped_before_that_is_heard_of(world, D, puts_out=puts_out)
    world.script()
    made, _ = await ledger.create(
        lanlan_name="Lan", title=C, dispatch_text=C, user_text=C, source="console", route="task_agent", session_id=copy, continues=first, delivery="silent",
    )
    await world.host.task_agents.submit(made)
    await world.status(made.id, "done")
    before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy)[-1]))
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([B], [C])


async def _goes_on_in(world: World, place: str, text: str, continues: str) -> str:
    """Have one that goes on with another be worked on in a session, a copy say; returns its id."""
    made, _ = await world.host.ledger.create(
        lanlan_name="Lan", title=text, dispatch_text=text, user_text=text, source="console", route="task_agent", session_id=place, continues=continues, delivery="silent",
    )
    await world.host.task_agents.submit(made)
    return made.id


async def _stopped_off_the_record(world: World, text: str, continues: str, place: str) -> str:
    """Have one that goes on with another be stopped just as its session said that it has what it was given, with a ledger that does not take that it had begun; returns its id."""
    ledger, agents, turns = world.host.ledger, world.host.task_agents, world.turns()
    appends, takes = ledger.append_event, agents._on_taken

    async def not_that(of: str, kind: str, *args: Any, **values: Any) -> Any:
        if kind == "opened":
            raise OSError("the disk is full")
        return await appends(of, kind, *args, **values)

    async def as_it_is_stopped(session: Any, event: Any) -> None:
        await wait_until(lambda: session.stands is not None and session.stands.status == "cancelled", timeout=30, what="the stop being on record")
        await takes(session, event)

    world.monkeypatch.setattr(ledger, "append_event", not_that)
    world.monkeypatch.setattr(agents, "_on_taken", as_it_is_stopped)
    world.script(held())
    commission_id = await _goes_on_in(world, place, text, continues)
    await world.at_turn(turns + 1)
    await wait_until(lambda: agents._sessions[commission_id].taken >= 1, what="its opening being taken")
    await world.host.abort(commission_id)
    await world.released()
    world.monkeypatch.setattr(ledger, "append_event", appends)
    world.monkeypatch.setattr(agents, "_on_taken", takes)
    await world.read_anew()
    assert not any(event.type == "opened" for event in await ledger.events(commission_id))
    return commission_id


async def _done_in(world: World, place: str, text: str, continues: str) -> list[str]:
    """Have one that goes on with another be done in a session; returns what that has heard, but for what names an earlier commission."""
    world.script()
    await world.status(await _goes_on_in(world, place, text, continues), "done")
    await world.released()
    return [re.sub(r'(earlier commission,? )".*?"', r"\1", each) for each in world.heard(place)]


@runtimes(BUILTIN)
@pytest.mark.parametrize("where", ["in-the-session", "in-a-copy-of-before", "in-a-copy-of-after", "begun-anew", "had-in-a-copy"])
async def test_what_a_stopped_one_had_was_said_though_it_is_not_on_record_that_it_had_begun(world: World, where: str) -> None:
    """Stopped as its session said that it has it, with a ledger that did not take that it had begun: the session does not hear it twice, and nobody misses it."""
    first, source = await undone(world), await session_id(world)
    place = (await world.host.fork_session(source)).id if where == "in-a-copy-of-before" else source
    second = await _stopped_off_the_record(world, D, first, (await world.host.fork_session(source)).id if where == "had-in-a-copy" else source)
    assert await world.host.ledger.to_tell_waiting(first) == [] and (await _states(world, second))[B] == "taken"
    if where == "in-a-copy-of-after":
        place = (await world.host.fork_session(source)).id
    if where == "begun-anew":
        await forgets(world, first)
    heard = await _done_in(world, place, C, first)
    before, now = before_and_now(heard[-1])
    # (The titles of what it did before are told one begun anew too: only what was said to these is looked for.)
    assert told_in([now], A, B, C) == [C]
    # (Of a copy it is not known whether it was made before that was taken: said once more at worst.)
    assert told_in([before], A, B, C) == {"in-the-session": [], "begun-anew": [A, B]}.get(where, [B])
    assert B in told_in(heard, B)


@runtimes(BUILTIN)
@pytest.mark.parametrize("made", ["before", "after"])
async def test_what_may_be_in_a_copy_already_does_not_crowd_out_what_is_not(world: World, made: str) -> None:
    """What a stopped one had is said once more in a copy, not knowing whether that has it: not in the room of what another copy heard, and this one did not."""
    from config.nekopower_settings import TASK_AGENT_SAID_EARLIER_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import TASK_AGENT_SAID_EARLIER_LEFT_OUT as LEFT_OUT
    from utils.tokenize import count_tokens, truncate_to_tokens

    first, source = await undone(world), await session_id(world)
    await world.released()
    assert B in told_in(await _done_in(world, (await world.host.fork_session(source)).id, C, first), B)
    # Taken up again itself, it is told more, which takes all the room there is, and waits.
    long = truncate_to_tokens("the footer is to be blue " * TASK_AGENT_SAID_EARLIER_MAX_TOKENS, TASK_AGENT_SAID_EARLIER_MAX_TOKENS - 1).strip()
    assert 0 <= TASK_AGENT_SAID_EARLIER_MAX_TOKENS - count_tokens(long) < count_tokens(B)
    turns = world.turns()
    world.script(held("acts"))
    assert await world.host.tell(first, "go on with it")
    await world.at_turn(turns + 1)
    await add(world, first, long)
    world.let_go()
    await world.failed(first)
    await world.released()
    copy = (await world.host.fork_session(source)).id if made == "before" else ""
    second = await _stopped_off_the_record(world, D, first, source)
    assert (await _states(world, second))[long] == "taken" and told_in(world.heard(source)[-1:], B, long) == [long]
    copy = copy or (await world.host.fork_session(source)).id
    heard = await _done_in(world, copy, "and a border", first)
    before, _now = before_and_now(heard[-1])
    assert told_in([before], B, long) == [B] and LEFT_OUT in heard[-1]
    assert told_in(heard, B, long) == ([B] if made == "before" else [long, B])


@runtimes(BUILTIN)
@pytest.mark.parametrize("why", ["the-disk-is-full", "the-host-shuts-down"])
async def test_what_went_out_is_said_once_more_where_it_is_not_on_record_that_the_stopped_one_had_begun(world: World, why: str) -> None:
    """Called off all the same, it would be lost to a copy: nothing says that it was said."""
    first, ledger = await undone(world), world.host.ledger
    appends, writing = ledger.append_event, asyncio.Event()

    async def not_this(of: str, kind: str, *args: Any, **values: Any) -> Any:
        if kind == "opened":
            writing.set()
            if why == "the-disk-is-full":
                raise OSError("the disk is full")
            await asyncio.Event().wait()
        return await appends(of, kind, *args, **values)

    world.monkeypatch.setattr(ledger, "append_event", not_this)
    stopped = asyncio.ensure_future(_stopped_before_that_is_heard_of(world, D))
    await asyncio.wait_for(writing.wait(), 30)
    if why == "the-host-shuts-down":
        await world.went_away(cleanly=True)
    await stopped
    world.monkeypatch.setattr(ledger, "append_event", appends)
    if why == "the-host-shuts-down":
        await world.open()
    assert [row.text for row in await world.host.ledger.to_tell_waiting(first)] == [B]
    third, told = await goes_on(world, C)
    assert (await world.host.ledger.get(third)).continues == first
    assert told_in([told], *ALL) == [B, C]


@runtimes(BUILTIN)
async def test_that_the_stopped_one_had_begun_does_not_get_on_record_after_the_next_one_did(world: World) -> None:
    """It would pass for the one its session was at last: a copy that goes on with that knows nothing of what was said to the next."""
    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    world.monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.02)
    await undone(world)
    source, ledger = await session_id(world), world.host.ledger
    appends, takes, refused = ledger.append_event, ledger.takes_writes, []

    async def not_of_that_one(of: str, kind: str, *args: Any, **values: Any) -> Any:
        if kind == "opened" and of in (refused or [of]):
            refused[:] = [of]
            raise OSError("the disk is full")
        return await appends(of, kind, *args, **values)

    async def takes_nothing() -> bool:
        return False

    world.monkeypatch.setattr(ledger, "append_event", not_of_that_one)
    world.monkeypatch.setattr(ledger, "takes_writes", takes_nothing)
    second = await _stopped_before_that_is_heard_of(world, D)
    turns = world.turns()
    world.script(held("acts"))
    third = await hand_over(world, C)
    await world.at_turn(turns + 1)
    await add(world, third, "in capitals")
    world.let_go()
    await world.status(third, "failed")
    await world.released()
    copy = (await world.host.fork_session(source)).id
    assert refused == [second]
    world.monkeypatch.setattr(ledger, "append_event", appends)
    world.monkeypatch.setattr(ledger, "takes_writes", takes)
    await wait_until(lambda: not world.host.task_agents._rows_owed, what="what is owed being written")
    world.script()
    # (As it is filed in the session, and worked on in a copy of that.)
    made, _ = await ledger.create(
        lanlan_name="Lan", title="and a border", dispatch_text="and a border", user_text="and a border", source="console", route="task_agent",
        session_id=copy, continues=await ledger.opened_last(source), delivery="silent",
    )
    await world.host.task_agents.submit(made)
    await world.status(made.id, "done")
    before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy)[-1]))
    assert (told_in([before], *ALL), told_in([now], "in capitals", "and a border", *ALL)) == ([], ["in capitals", "and a border"])
    assert {B, C} <= set(told_in(world.heard(copy), *ALL))


@runtimes(DSH, ACP)
async def test_what_an_agent_may_never_have_come_to_as_it_was_stopped_is_said_after_all(world: World) -> None:
    """An agent of another maker answers a turn it was stopped in, also where it had not begun it: that is no sign that it has what it was given."""
    first = await undone(world)
    turns = world.turns()
    world.script(held("cannot_reach"))
    second = await hand_over(world, D)
    await world.at_turn(turns + 1)
    await world.host.abort(second)
    await world.released()
    assert not any(event.type == "opened" for event in await world.host.ledger.events(second))
    assert [row.text for row in await world.host.ledger.to_tell_waiting(first)] == [B]
    third, told = await goes_on(world, C)
    assert (await world.host.ledger.get(third)).continues == first
    assert told_in([told], *ALL) == [B, C]


@runtimes(BUILTIN, ACP)
@pytest.mark.parametrize("typed", [False, True], ids=["try-again", "typed"])
async def test_what_nobody_began_is_taken_along_whatever_its_length(world: World, typed: bool) -> None:
    from config.nekopower_settings import TASK_AGENT_SAID_EARLIER_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import TASK_AGENT_SAID_EARLIER_LEFT_OUT as LEFT_OUT

    long = ("the footer is to be blue " * (TASK_AGENT_SAID_EARLIER_MAX_TOKENS // 5)).strip()
    _starts_come_to(world, "no-quota", A)
    first = await hand_over(world, long)
    await world.status(first, "failed")
    await world.released()
    # (It comes to nothing once more: what it carries is told of as what it is then as well.)
    _starts_come_to(world, "no-quota")
    await world.status(await hand_over(world, C), "failed")
    await world.released()
    _starts_come_to(world, "")
    _third, told = await goes_on(world, D if typed else "")
    assert told.count(long) == 1 and told_in([told], *ALL) == ([A, C, D] if typed else [A, C]) and LEFT_OUT not in told


@runtimes(BUILTIN, ACP)
async def test_what_was_added_and_then_given_once_more_is_taken_along_whatever_its_length(world: World) -> None:
    from config.nekopower_settings import TASK_AGENT_SAID_EARLIER_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import TASK_AGENT_SAID_EARLIER_LEFT_OUT as LEFT_OUT

    long = ("the footer is to be blue " * (TASK_AGENT_SAID_EARLIER_MAX_TOKENS // 5)).strip()
    _starts_come_to(world, "no-quota", long)
    first = await hand_over(world, WORK)
    await world.status(first, "failed")
    await world.released()
    (added,) = [row for row in await world.host.ledger.to_tell_waiting(first) if row.text == long]
    # "Try again", which comes to nothing as well: that is what this one was given.
    _starts_come_to(world, "no-quota")
    await world.status(await hand_over(world, long, again=f"{first}:{added.event_seq}"), "failed")
    await world.released()
    _starts_come_to(world, "")
    _third, told = await goes_on(world, D)
    assert told.count(long) == 1 and told_in([told], *ALL) == [WORK, D] and LEFT_OUT not in told


@runtimes()
async def test_a_session_begun_anew_that_was_told_nothing_yet_hears_which_rules_changed(world: World) -> None:
    first, agents = await undone(world), world.host.task_agents
    await forgets(world, first)
    _starts_come_to(world, "no-quota")
    await world.status(await hand_over(world, C), "failed")
    await world.released()
    _starts_come_to(world, "")

    async def news(*_args: Any, **_more: Any) -> tuple[str, None]:
        return "The rules changed since.", None

    world.monkeypatch.setattr(agents, "_space_updates_notice", news)
    _third, told = await goes_on(world, D)
    assert "The rules changed since." in told


@runtimes(ACP)
async def test_what_the_ledger_does_not_have_it_say_stands_for_nothing(world: World) -> None:
    """The one that was given it has been taken up again itself, just now."""
    first = await undone(world)
    _starts_come_to(world, "no-quota")
    second = await hand_over(world, f"{B}\nand so on")
    await world.status(second, "failed")
    await world.released()
    _starts_come_to(world, "")

    async def takes_none(_commission_id: str, _said: Any) -> list[Any]:
        return []

    world.monkeypatch.setattr(world.host.ledger, "to_tell_carry", takes_none)
    _third, told = await goes_on(world, D)
    assert told_in([told], B, D) == [D]
    assert [row.text for row in await world.host.ledger.to_tell_waiting(first)] == [B]


@runtimes(BUILTIN, ACP)
async def test_what_one_that_got_done_said_for_another_is_still_that_ones(world: World) -> None:
    """The very first is taken up again itself after that, and its session holds nothing any more: those passed by are told of with all that was said to them."""
    _starts_come_to(world, "no-quota")
    first = await hand_over(world, WORK)
    await world.status(first, "failed")
    await world.released()
    _starts_come_to(world, "")
    turns = world.turns()
    world.script(held("acts"))
    second = await hand_over(world, C)
    await world.at_turn(turns + 1)
    await add(world, second, B)
    world.let_go()
    await world.failed(second)
    await world.released()
    _third, told = await goes_on(world, D)
    assert told_in([told], *ALL) == [B, D]
    world.script("acts")
    assert await world.host.tell(first, A)
    await world.failed(first)
    await world.released()
    await forgets(world, first)
    before, now = before_and_now((await goes_on(world, "and a border"))[1])
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([WORK, C, B, A], [])


@runtimes(BUILTIN, ACP)
async def test_what_one_was_told_as_it_was_taken_up_again_stands_where_it_was_said(world: World) -> None:
    """In a session begun anew: what it had before waits once more then, by rows behind that one."""
    first = await undone(world)
    world.script("acts")
    second = await hand_over(world, C)
    await world.failed(second)
    await world.released()
    await forgets(world, first)
    world.script("acts")
    assert await world.host.tell(first, D)
    await world.failed(first)
    await world.released()
    await forgets(world, first)
    before, now = before_and_now((await goes_on(world, "and a border"))[1])
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([*ALL], [])


@runtimes(ACP)
async def test_each_is_known_for_the_same_though_it_was_put_down_anew_in_between(world: World) -> None:
    """The one before it goes on in a session begun anew: all it had waits once more, by rows of their own (``to_tell_move``)."""
    first = await undone(world)
    _starts_come_to(world, "no-quota")
    second = await hand_over(world, C)
    await world.status(second, "failed")
    await world.released()
    _starts_come_to(world, "")
    await forgets(world, first)
    before = len(world.heard())
    world.script("acts")
    assert await world.host.tell(first, D)
    await world.failed(first)
    assert told_in([heard_since(world, before)], *ALL) == [WORK, A, B, D]
    assert await world.host.ledger.to_tell_waiting(second) == []
    assert world.host.task_agents._untold.of(second) == ()
    # (What that one was given nobody else has.)
    before = len(world.heard())
    await world.goes_on(second, "and a border")
    assert told_in([heard_since(world, before)], B, C) == [C]


@runtimes(BUILTIN)
async def test_a_copy_holds_what_was_there_as_it_was_made_until_it_is_begun_anew_itself(world: World) -> None:
    ledger, first = world.host.ledger, await undone(world)
    source = await session_id(world)

    async def had(copy: Any) -> list[str]:
        from nekopower.host.task_agents.earlier import said_earlier

        made, _ = await ledger.create(
            lanlan_name="Lan", title=D, dispatch_text=D, user_text=D, source="console", route="task_agent", session_id=copy.id, continues=first,
        )
        return [each.text for each in said_earlier(await ledger.said_along(made.id)).before]

    copy = await ledger.create_session(name="Shop site/copy", lanlan_name="Lan", kind="fork", forked_from=source)
    assert await had(copy) == []
    await ledger.update_session(copy.id, begun_anew=1)
    assert await had(copy) == [WORK, A]
    # A copy of a copy holds what that held; and it is still there once the session all were made of is begun anew.
    kept = await ledger.create_session(name="Shop site/kept", lanlan_name="Lan", kind="fork", forked_from=source)
    again = await ledger.create_session(name="Shop site/kept/again", lanlan_name="Lan", kind="fork", forked_from=kept.id)
    assert (await had(kept), await had(again)) == ([], [])
    await ledger.update_session(source, begun_anew=1)
    assert (await had(kept), await had(again)) == ([], [])
    # Since then it took one that it handed over to a member: a copy made now holds that, and nothing of before.
    member = await ledger.create_session(name="Shop site/member", lanlan_name="Lan")
    handed, _ = await ledger.create(lanlan_name="Lan", title=C, dispatch_text=C, source="console", route="task_agent", session_id=source)
    await ledger.append_event(handed.id, "opened", {"session_id": source, "begun_anew": 1})
    await ledger.run(lambda conn: conn.execute("UPDATE commissions SET session_id = ?, handed_by = ? WHERE id = ?", (member.id, source, handed.id)))
    assert await had(await ledger.create_session(name="Shop site/later", lanlan_name="Lan", kind="fork", forked_from=source)) == [WORK, A]
    # Opened there only after the copy was made, it is not in that.
    early = await ledger.create_session(name="Shop site/early", lanlan_name="Lan", kind="fork", forked_from=source)
    await ledger.run(lambda conn: conn.execute("UPDATE sessions SET forked_event_rowid = 1 WHERE id = ?", (early.id,)))
    assert await had(early) == [WORK, A]


@runtimes(BUILTIN, ACP)
async def test_what_was_to_be_told_one_the_user_stops_is_said_by_nobody_else_either(world: World) -> None:
    """The next one was to say it, and came to nothing; the first is taken up again itself, and stopped before it has it."""
    first = await undone(world)
    _starts_come_to(world, "no-quota")
    second = await hand_over(world, C)
    await world.status(second, "failed")
    await world.released()
    assert [row.text for row in await world.host.ledger.to_tell_waiting(second)] == [B]
    _starts_come_to(world, "stopped")
    await world.host.tell(first, D)
    await world.status(first, "cancelled")
    await world.released()
    assert await world.host.ledger.to_tell_waiting(second) == []
    await wait_until(lambda: world.host.task_agents._untold.of(second) == (), what="the index having it as the ledger does")
    _starts_come_to(world, "")
    before = len(world.heard())
    world.script("acts")
    assert await world.host.tell(second, "and a border")
    await world.failed(second)
    assert told_in([heard_since(world, before)], *ALL) == [C]
    await world.read_anew()
    # Nor is it among what was heard, though that one has begun since.
    await world.released()
    await forgets(world, second)
    before, now = before_and_now((await goes_on(world, "in two columns"))[1])
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([WORK, A, C], [])


@runtimes(BUILTIN)
@pytest.mark.parametrize("forgot", [False, True], ids=["remembers", "forgot"])
async def test_in_a_copy_all_stands_as_it_was_said_though_one_of_them_is_not_among_those_it_goes_on_with(world: World, forgot: bool) -> None:
    """Said to one whose start failed in the session the copy was made of, and carried along there."""
    await undone(world)
    source, ledger = await session_id(world), world.host.ledger
    _starts_come_to(world, "no-quota")
    await world.status(await hand_over(world, C), "failed")
    await world.released()
    _starts_come_to(world, "")
    world.script("acts")
    third = await hand_over(world, D)
    await world.failed(third)
    await world.released()
    copy = await world.host.fork_session(source)
    if forgot:
        await ledger.mark_session_cleared(copy.id)
        for file in Path((await ledger.get_session(copy.id)).session_dir).glob("*.jsonl"):
            file.unlink()
    world.script()
    made, _ = await ledger.create(
        lanlan_name="Lan", title="and a border", dispatch_text="and a border", user_text="and a border", source="console", route="task_agent",
        session_id=copy.id, continues=third, delivery="silent",
    )
    await world.host.task_agents.submit(made)
    await world.status(made.id, "done")
    before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy.id)[-1]))
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([*ALL] if forgot else [], [])


@runtimes(BUILTIN)
@pytest.mark.parametrize("since", [False, True], ids=["first-in-the-copy", "second-in-the-copy"])
async def test_what_is_said_after_a_copy_was_made_is_not_in_that(world: World, since: bool) -> None:
    """Said to the one it goes on with, in the session the copy was made of, and heard there."""
    first, source, ledger = await undone(world), await session_id(world), world.host.ledger
    copy = (await world.host.fork_session(source)).id

    async def in_the_copy(text: str, goes_on_with: str, *turns: Any) -> tuple[str, str]:
        world.script(*turns)
        made, _ = await ledger.create(
            lanlan_name="Lan", title=text, dispatch_text=text, user_text=text, source="console", route="task_agent", session_id=copy,
            continues=goes_on_with, delivery="silent",
        )
        await world.host.task_agents.submit(made)
        await world.status(made.id, "failed" if turns else "done")
        await world.released()
        return made.id, re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy)[-1])

    if since:
        first_there, told = await in_the_copy(C, first, "acts")
        assert told_in([told], *ALL) == [B, C]
    world.script("acts")
    assert await world.host.tell(first, D)
    await world.failed(first)
    await world.released()
    before, now = before_and_now((await in_the_copy("and a border", first_there if since else first))[1])
    assert (told_in([before], A, C, D), told_in([now], *ALL)) == ([D], [])


@runtimes(BUILTIN)
@pytest.mark.parametrize("copy_first", [False, True], ids=["the-session-first", "the-copy-first"])
@pytest.mark.parametrize("came_to_nothing", [False, True], ids=["", "one-that-came-to-nothing-between"])
async def test_a_copy_and_the_session_it_was_made_of_each_get_all_of_it(world: World, copy_first: bool, came_to_nothing: bool) -> None:
    """``B`` waits as the copy is made: the one says it now, and the other that it was said."""
    first, source, ledger = await undone(world), await session_id(world), world.host.ledger
    copy = (await world.host.fork_session(source)).id
    last = {source: first, copy: first}

    async def goes_on_in(place: str, text: str, ends: str = "done") -> None:
        made, _ = await ledger.create(
            lanlan_name="Lan", title=text, dispatch_text=text, user_text=text, source="console", route="task_agent", session_id=place,
            continues=last[place], delivery="silent",
        )
        last[place] = made.id
        world.script()
        await world.host.task_agents.submit(made)
        await world.status(made.id, ends)
        await world.released()

    if came_to_nothing:
        # (It was to say it there as well.)
        _starts_come_to(world, "no-quota")
        await goes_on_in(copy, "in two columns", "failed")
        _starts_come_to(world, "")
    one, other = (copy, source) if copy_first else (source, copy)
    for place, text, before_that, said in ((one, C, [], [B, C]), (other, D, [B], [D]), (one, "and a border", [], []), (other, "and a border", [], [])):
        await goes_on_in(place, text)
        before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(place)[-1]))
        assert (told_in([before], *ALL), told_in([now], *ALL)) == (before_that, said), (place == copy, text)


@runtimes(BUILTIN)
async def test_what_the_one_was_told_as_the_other_was_about_to_be_was_said_before_in_that(world: World) -> None:
    """The copy finds it waiting, and by the time it is to say it the session it was made of has it."""
    first, source, ledger = await undone(world), await session_id(world), world.host.ledger
    copy = (await world.host.fork_session(source)).id
    carries, seconds = ledger.to_tell_carry, []

    async def meanwhile(commission_id: str, said: Any) -> Any:
        said = list(said)
        if (await ledger.get(commission_id)).session_id == copy:
            seconds.append(await hand_over(world, D))
            await world.status(seconds[0], "done")
        return await carries(commission_id, said)

    world.monkeypatch.setattr(ledger, "to_tell_carry", meanwhile)
    world.script()
    made, _ = await ledger.create(
        lanlan_name="Lan", title=C, dispatch_text=C, user_text=C, source="console", route="task_agent", session_id=copy, continues=first, delivery="silent",
    )
    await world.host.task_agents.submit(made)
    await world.status(made.id, "done")
    assert (await ledger.get(*seconds)).continues == first
    assert B in told_in(world.heard(source)[-1:], *ALL)
    before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy)[-1]))
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([B], [C])


@runtimes(BUILTIN, ACP)
async def test_what_is_carried_along_is_in_the_index_before_it_is_looked_up_what_became_of_the_rest(world: World) -> None:
    """Of two things that wait the user takes one back as the next is to be told both: what is awaited then finds the other where it belongs."""
    world.script(held())
    first = await hand_over(world, WORK)
    await world.at_turn(1)
    await add(world, first, A)
    world.let_go_to(held("acts"))
    await world.at_turn(2)
    await add(world, first, B, "in capitals")
    world.acted = True
    world.let_go()
    await world.failed(first)
    ledger, agents = world.host.ledger, world.host.task_agents
    carries, looks, kept = ledger.to_tell_carry, ledger.said_along, []

    async def one_taken_back(commission_id: str, said: Any) -> Any:
        (row,) = [row for row in await ledger.to_tell_waiting(first) if row.text == B]
        assert await ledger.take_back_said(first, row.event_seq)
        agents._untold.settle([row.id])
        world.monkeypatch.setattr(ledger, "said_along", looked_up)
        return await carries(commission_id, said)

    async def looked_up(commission_id: str) -> Any:
        kept.append([word.text for word in agents._untold.of(commission_id)])
        return await looks(commission_id)

    world.monkeypatch.setattr(ledger, "to_tell_carry", one_taken_back)
    _second, told = await goes_on(world, C)
    assert kept == [["in capitals"]]
    assert told_in([told], "in capitals", *ALL) == ["in capitals", C]


@runtimes(BUILTIN)
async def test_what_try_again_said_in_the_one_is_said_before_in_the_other(world: World) -> None:
    first, source, ledger = await undone(world), await session_id(world), world.host.ledger
    copy = (await world.host.fork_session(source)).id
    shown = (await world.host.journal.page(source, before=None, limit=200))["entries"]
    (brief,) = [each for each in shown if each["type"] == "brief" and each["text"] == B]
    _second, told = await goes_on(world, brief=brief)
    assert told_in([told], *ALL) == [B]
    world.script()
    made, _ = await ledger.create(
        lanlan_name="Lan", title=C, dispatch_text=C, user_text=C, source="console", route="task_agent", session_id=copy, continues=first, delivery="silent",
    )
    await world.host.task_agents.submit(made)
    await world.status(made.id, "done")
    before, now = before_and_now(re.sub(r'(earlier commission,? )".*?"', r"\1", world.heard(copy)[-1]))
    assert (told_in([before], *ALL), told_in([now], *ALL)) == ([B], [C])


async def _states(world: World, commission_id: str) -> dict[str, str]:
    def read(conn: Any) -> dict[str, str]:
        return {row["text"]: row["state"] for row in conn.execute("SELECT text, state FROM to_tell WHERE commission_id = ?", (commission_id,))}

    return await world.host.ledger.run(read)
