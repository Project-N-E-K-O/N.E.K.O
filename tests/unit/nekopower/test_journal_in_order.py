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

"""Rows of a session's journal that cannot be written wait, in their order: what a page shows is what it would show otherwise.

Every write of a course of two turns fails in turn, once and several times,
running or with one between that does not, whatever it writes. The events are handed to the host as a runtime
says them; the page is read as a page reads it. So for what a commission
comes to: how it stands, and what the user is told.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Container
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nekopower.host.task_agents import _NEXT
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import make_host, scripted_runtime, was_sent

pytestmark = pytest.mark.integration_serial

LONG = 5000  # More than waits to be written as one row.


def say(text: str) -> dict[str, Any]:
    return {"type": "text", "delta": f"{text} "}


def tool(call_id: str) -> list[dict[str, Any]]:
    of = {"tool_name": "glob", "tool_call_id": call_id}
    return [
        {"type": "tool_start", "args": {}, **of}, {"type": "tool_update", "text": f"found by {call_id}", **of},
        {"type": "tool_end", "text": f"all of {call_id}", **of},
    ]


def ended(reason: str, **more: Any) -> dict[str, Any]:
    return {"type": "ended", "reason": reason, "text": "", "inputs": 1, "given": 1, **more}


USED = {"type": "usage", "input_tokens": 1, "output_tokens": 1}


class Course:
    """A commission, and a session that says things of it, to a host whose ledger can be made to take no row for a while."""

    def __init__(self, host: Any, monkeypatch: Any, work: Path) -> None:
        self.host, self.manager, self.ledger, self.work = host, host.task_agents, host.ledger, work
        # Which writes fail (the first is 1), and what each was of.
        self.failing: Container[int] = ()
        # Or every one of these kinds.
        self.refused: frozenset[str] = frozenset()
        # Or every one that is longer than what is left on the disk.
        self.room = 1_000_000
        self.wrote: list[str] = []
        self._begun = 0
        # Whoever comes by later for the end of a run (``_stands_later``): called as a test says, and not by the clock.
        self.due: list[Any] = []
        # What a page that looks on was handed as it was said.
        self.live: list[dict[str, Any]] = []
        self.manager.journal_hub = SimpleNamespace(delta=self.live.append)
        self._patch(monkeypatch)

    def _patch(self, monkeypatch: Any) -> None:
        row, rows, moves = self.ledger.append_event, self.ledger.append_events, self.manager._reporter.transition

        def writing(what: str, whole: Any = None) -> None:
            self.wrote.append(what)
            if len(self.wrote) in self.failing or self.refused & {*what.split("+")} or len(json.dumps(whole, default=str)) > self.room:
                raise OSError("the ledger is busy")

        async def one(commission_id: str, kind: str, *args: Any) -> int:
            writing(kind, args)
            return await row(commission_id, kind, *args)

        async def many(commission_id: str, items: Any) -> list[int]:
            writing("+".join(kind for kind, _payload in items), items)
            return await rows(commission_id, items)

        async def move(commission_id: str, to: str, **values: Any) -> Any:
            writing(to, values)
            return await moves(commission_id, to, **values)

        async def takes_writes() -> bool:
            with contextlib.suppress(OSError):
                writing("anything")
                return True
            return False

        updates = self.ledger.update

        async def update(commission_id: str, **values: Any) -> Any:
            writing("update")
            return await updates(commission_id, **values)

        monkeypatch.setattr(self.ledger, "takes_writes", takes_writes, raising=False)
        monkeypatch.setattr(self.ledger, "update", update)
        monkeypatch.setattr(self.ledger, "append_event", one)
        monkeypatch.setattr(self.ledger, "append_events", many)
        monkeypatch.setattr(self.manager._reporter, "transition", move)

    async def begin(self) -> Any:
        """Begin another, with a task agent it started at work: its runs end, and it is not done before that is."""
        from nekopower.host.task_agents import _Session

        self._begun += 1
        self.sid = (await self.host.open_session("Lan", f"Moving {self._begun}"))["session_id"]
        self.work.mkdir(exist_ok=True)
        self.made = self.work / "out.md"
        self.made.write_text("made", encoding="utf-8")
        values = {"lanlan_name": "Lan", "title": "t", "dispatch_text": "t", "route": "task_agent", "status": "working", "workdir": str(self.work)}
        self.cid = (await self.ledger.create(source="dispatch", session_id=self.sid, **values))[0].id
        self.child = (await self.ledger.create(source="task_agent", parent_id=self.cid, **values))[0].id
        self.session = _Session(self.cid, session_id=self.sid)
        self.session.ready = self.session.opening_sent = True
        was_sent(self.session, 1)
        self.manager._sessions[self.cid], self.manager._held_by[self.sid] = self.session, self.cid
        self.wrote.clear()
        self.live.clear()
        self.due.clear()
        return self.session

    async def says(self, *events: dict[str, Any]) -> None:
        for event in events:
            # (One that fails does not stop the rest, as with whoever handles them.)
            with contextlib.suppress(OSError):
                await self.manager._handle({**event, "session_id": self.sid})

    async def is_over(self) -> None:
        """What is held of its end is looked at again until that is on record, and the session is closed with the ledger well again."""
        for _look in range(25):
            if not self.due:
                break
            with contextlib.suppress(OSError):
                await self.due.pop(0)()
        assert not self.due, "it is looked at for ever"
        self.failing = range(0)
        await self.says(ended("closed"))

    async def came_to(self) -> tuple[Any, ...]:
        """How the commission stands, whether it asks the user something, and what they were told came of it."""
        commission = await self.ledger.get(self.cid)
        told = await self.ledger.run(lambda conn: conn.execute(
            "SELECT payload FROM outbox WHERE commission_id = ? AND kind = 'task_result' ORDER BY id", (self.cid,)
        ).fetchall())
        return commission.status, commission.status_reason, bool(commission.pending_question), [json.loads(row[0])["text"] for row in told]

    async def page(self, *, all_there: bool = True) -> list[tuple[Any, ...]]:
        """What a page shows of it: each entry with the turn it is in. What was handed on as it was said is in the entry it was said to be of (``all_there``)."""
        turns: list[str] = []
        shown = []
        entries = (await self.host.journal.page(self.sid, before=None, limit=200))["entries"]
        by_id = {entry["id"]: entry for entry in entries}
        for piece in self.live if all_there else ():
            entry, at = by_id[piece["entry"]], piece["offset"]
            assert piece["turn"] in (None, entry["turn"])
            if piece["type"] == "reply":
                assert entry["text"][at : at + len(piece["text"])] == piece["text"]
        for entry in entries:
            if entry["type"] == "turn":
                turns.append(entry["id"])
                shown.append(("turn", len(turns), entry["end"], entry["usage"]["requests"]))
                continue
            at = turns.index(entry["turn"]) + 1 if entry["turn"] in turns else None
            if entry["type"] == "report":
                shown.append(("files", at, [each["name"] for each in entry["artifacts"]]))
            shown.append((entry["type"], at, entry.get("code") or entry.get("text") or entry.get("result") or "", entry.get("state")))
        return shown


@pytest.fixture
async def course(tmp_path: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0, 0))
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(ScriptedLLM([])))
    made = Course(host, monkeypatch, tmp_path / "work")
    loop = asyncio.get_running_loop()
    call_later = loop.call_later

    def later(delay: float, call: Any, *args: Any, **values: Any) -> Any:
        if args and isinstance(args[0], dict) and _NEXT in args[0]:
            return made.due.append(args[0][_NEXT])
        return call_later(delay, call, *args, **values)

    monkeypatch.setattr(loop, "call_later", later)
    yield made
    await host.shutdown()


# How the second of the two turns ends.
LAST = {
    "done": ended("completed"), "failed": ended("error", error="out of sorts"), "stopped": ended("aborted"),
    "gone": ended("error", error="the runtime process exited", inputs=None),
}


@pytest.mark.parametrize("last", list(LAST))
async def test_a_page_shows_the_same_whichever_write_failed(course: Course, last: str) -> None:
    async def shown(failing: Container[int]) -> list[tuple[Any, ...]]:
        course.failing = range(0)
        await course.begin()
        course.failing = failing
        await course.says(say("one"), say("two"), *tool("a"), say("then"), {"type": "retrying"}, say("three"), USED, ended("completed"))
        await course.says(say("four"), say("five"), USED)
        course.failing, failing_still = range(0), course.failing
        await course.ledger.transition(course.child, "done", reason="it is done")
        course.failing = failing_still
        await course.says(say("six"), LAST[last])
        await course.is_over()
        return await course.page()

    as_it_is = await shown(range(0))
    writes = list(course.wrote)
    assert [entry for entry in as_it_is if entry[0] == "turn"] == [
        ("turn", 1, "done", 1), ("turn", 2, {"gone": "failed"}.get(last, last), 1),
    ] and "opened" in writes and len(writes) > 15
    for first in range(1, len(writes) + 1):
        for others in ((), (1, 2, 3), (1, 3)):
            failing = {first, *(first + other for other in others)}
            assert await shown(failing) == as_it_is, (failing, course.wrote)


# How a run ends; and what became, by then or after it, of something the user said that it had not come to.
ENDS = {
    "done": {"reason": "completed"}, "failed": {"reason": "error", "error": "out of sorts"}, "stopped": {"reason": "aborted"},
    "gone": {"reason": "error", "error": "the runtime process exited", "inputs": None},
    "no-account": {"reason": "error", "error": "nothing is left of it", "code": "account_quota"},
}
COURSES = [
    *((report, "nothing", end) for report in ("", "ready", "blocked", "waiting") for end in ("done", "failed", "stopped", "gone")),
    *((report, "taken-back", "done") for report in ("ready", "blocked", "waiting")),
    *((report, "refused", end) for report in ("", "blocked") for end in ("failed", "stopped")),
    *((report, "nothing", "no-account") for report in ("", "blocked")),
    # It asked, and then needed no answer.
    ("waiting ready", "nothing", "done"),
]


@pytest.mark.parametrize(("report", "unread", "end"), COURSES, ids=["-".join(each) for each in COURSES])
async def test_it_comes_to_the_same_whichever_write_failed(course: Course, report: str, unread: str, end: str) -> None:
    """How it stands, what the user is told, and what a page shows with what was handed over."""

    async def comes_to(failing: Container[int]) -> tuple[Any, ...]:
        course.failing = ()
        session = await course.begin()
        session.runtime_name = "builtin"
        await course.ledger.transition(course.child, "done", reason="it is done")
        course.failing = failing
        await course.says(say("one"))
        if unread != "nothing":
            was_sent(session, 2, serials={session.serial + 1: 2})
        said = session.serial
        for status in report.split():
            await course.says({"type": "report", "status": status, "summary": f"it is {status}", "artifacts": [str(course.made)], "given": 1})
        if unread == "taken-back":
            await course.says({"type": "withdrawn", "serial": said, "done": True})
        await course.says({**ended("", text="last words", given=len(session.given)), **ENDS[end]})
        if unread == "refused":
            await course.says({"type": "error", "command": "steer", "serial": said, "message": "no"})
        await course.is_over()
        return *await course.came_to(), await course.page()

    as_it_is = await comes_to(())
    writes = list(course.wrote)
    if report:
        assert ("files", 1, [] if report == "waiting" else ["out.md"]) in as_it_is[-1]
    # (Longer than it is tried at once, too, where nothing it reported has to wait for the end of its run by that.)
    for first in range(1, len(writes) + 1):
        for others in ((), (1,), (2,), *(() if report else (range(1, 7),))):
            failing = {first, *(first + other for other in others)}
            assert await comes_to(failing) == as_it_is, (failing, course.wrote)


async def _a_report_and_its_end(course: Course) -> tuple[Any, ...]:
    await course.begin()
    await course.ledger.transition(course.child, "done", reason="it is done")
    await course.says(say("one"), {"type": "report", "status": "ready", "summary": "it is ready", "artifacts": [str(course.made)], "given": 1})
    await course.says(ended("completed", text="last words"))
    await course.is_over()
    return *await course.came_to(), await course.page(all_there=False)


async def test_nothing_is_let_go_of_for_as_long_as_the_ledger_takes_nothing(course: Course) -> None:
    """A disk that is full: longer than it takes to give up on an end that alone cannot be written. (That a transaction can be begun says nothing.)"""
    from nekopower.host.task_agents import _END_LOOKS

    as_it_is = await _a_report_and_its_end(course)
    course.failing = range(2, 2 + 8 * (_END_LOOKS + 3))
    assert await _a_report_and_its_end(course) == as_it_is
    assert len(course.wrote) > 8 * (_END_LOOKS + 3)


async def test_what_it_reported_done_is_not_forgotten_where_that_it_failed_is_not_written_either(course: Course) -> None:
    """It went on after each of two reports, the later of which is on no record: told with what came of it, once that can be written."""
    from nekopower.host.task_agents import _END_LOOKS

    await course.begin()
    await course.ledger.transition(course.child, "done", reason="it is done")
    course.refused = frozenset({"done", "failed"})
    await course.says(say("one"), {"type": "report", "status": "ready", "summary": "it is ready", "given": 1})
    was_sent(course.session, 2)
    await course.says({"type": "taken", "inputs": 2}, say("two"), {"type": "report", "status": "ready", "summary": "so is the other", "given": 2})
    course.refused |= {"update"}
    was_sent(course.session, 3)
    await course.says({"type": "taken", "inputs": 3}, ended("completed", text="and that too", inputs=3, given=3))
    assert [part in (await course.ledger.get(course.cid)).reported for part in ("it is ready", "so is the other")] == [True, False]
    for _look in range(_END_LOOKS + 2):
        with contextlib.suppress(OSError):
            await course.due.pop(0)()
    assert "failed" in course.wrote
    course.refused = frozenset()
    await course.is_over()
    status, _why, _asked, told = await course.came_to()
    assert (status, told) == ("done", ["it is ready\n\nso is the other\n\nand that too"])


async def test_what_went_wrong_is_on_the_page_though_there_is_no_room_for_all_of_it(course: Course) -> None:
    """How it begins, that is; and half a character in it, which can never be written, keeps nothing off the page."""
    await course.begin()
    course.room = 3000
    await course.says(say("one"), ended("error", error="no such model \ud83d" + " and so on" * 1000))
    await course.is_over()
    assert (await course.came_to())[0] == "failed"
    (turn,) = [each for each in (await course.host.journal.page(course.sid, before=None, limit=200))["entries"] if each["type"] == "turn"]
    assert turn["end"] == "failed" and turn["reason"].startswith("no such model ? and so on") and len(turn["reason"]) == 200


async def test_a_commission_lets_its_place_go_though_there_is_no_room_for_its_last_words(course: Course) -> None:
    """A disk with little left: it takes that a turn ended, and not with what words."""
    await course.begin()
    await course.ledger.transition(course.child, "done", reason="it is done")
    course.room = 3000
    await course.says(say("one"), ended("completed", text="last words " * 1000))
    await course.is_over()
    status, why, _asked, _told = await course.came_to()
    assert (status, why) == ("failed", "what came of it could not be put on record")
    assert [entry[:3] for entry in await course.page(all_there=False) if entry[0] in ("turn", "reply")] == [("turn", 1, "failed"), ("reply", 1, "one ")]


@pytest.mark.parametrize("written", range(6))
async def test_what_is_left_of_the_journal_is_written_at_once_or_not_at_all(course: Course, written: int) -> None:
    """Whichever write is the last the ledger takes: where a turn begins, once on record, is not written with the next try again."""
    await course.begin()
    course.failing = range(1, 1000)
    await course.says(say("one"), *tool("a"), {**ended("completed"), "text": "half \ud83d"})
    waits = list(course.session.unwritten)
    assert waits[0].kind == "turn_start" and waits[-1].payload["text"] == "half \ud83d"
    course.failing = range(len(course.wrote) + 1 + written, 1000)
    done = await course.manager._without_what_waits(course.session)
    assert done is bool(written) and course.session.unwritten == ([] if done else waits)
    course.failing = ()
    await course.says(ended("closed"))
    assert [entry[:3] for entry in await course.page(all_there=False) if entry[0] == "turn"] == [("turn", 1, "done")]


async def test_what_a_run_it_began_by_itself_has_is_not_let_go_of_with_the_one_before(course: Course) -> None:
    """The end of that one is looked at again meanwhile, and cannot be written then either."""
    from config.nekopower_settings import BUILTIN_GROUP_BROWSER

    await course.begin()
    await course.ledger.transition(course.child, "done", reason="it is done")
    course.refused = frozenset({"done"})
    leases = course.host.leases
    await leases.acquire(BUILTIN_GROUP_BROWSER, course.cid)
    await course.says(say("one"), ended("completed"))
    assert not leases.holders(BUILTIN_GROUP_BROWSER)
    await course.says(say("two"))
    await leases.acquire(BUILTIN_GROUP_BROWSER, course.cid)
    looked = len(course.wrote)
    for _look in range(2):
        with contextlib.suppress(OSError):
            await course.due.pop(0)()
    assert "done" in course.wrote[looked:] and leases.holders(BUILTIN_GROUP_BROWSER)
    course.refused = frozenset()
    await course.is_over()
    assert (await course.came_to())[0] == "done" and not leases.holders(BUILTIN_GROUP_BROWSER)


async def test_a_commission_ends_as_it_did_though_its_words_cannot_be_written(course: Course) -> None:
    """They alone, however often: the page says that something is missing, and what it came to is told."""
    as_it_is = await _a_report_and_its_end(course)
    course.refused = frozenset({"text"})
    status, why, asked, told, page = await _a_report_and_its_end(course)
    assert (status, asked, told) == (as_it_is[0], as_it_is[2], as_it_is[3])
    assert [entry[:3] for entry in page if entry[0] in ("turn", "notice")] == [("turn", 1, "done"), ("notice", 1, "not_on_record")]


@pytest.mark.parametrize("no_room", ["for-its-journal", "for-what-it-is-stuck-on"])
async def test_one_that_is_stuck_once_more_does_not_stand_as_waiting_for_its_turn(course: Course, no_room: str) -> None:
    """It said it is stuck, and then its account ran out; there is no room to say so. Nothing would ever take it from there."""
    session = await course.begin()
    session.runtime_name = "builtin"
    await course.ledger.transition(course.child, "done", reason="it is done")
    await course.says(say("one"), {"type": "report", "status": "blocked", "summary": "it is stuck", "given": 1})
    assert (await course.came_to())[0] == "blocked"
    course.room = 3000
    long = " and so on" * 1000
    words, error = (long, "nothing is left of it") if no_room == "for-its-journal" else ("last words", "nothing is left of it" + long)
    await course.says(ended("error", text=words, error=error, code="account_quota"))
    if no_room == "for-its-journal":
        assert (await course.came_to())[0] == "blocked"
    await course.is_over()
    status, why, _asked, _told = await course.came_to()
    assert (status, why) == (
        ("blocked", "nothing is left of it") if no_room == "for-its-journal" else ("failed", "what came of it could not be put on record")
    )


async def test_a_turn_ends_on_the_page_though_there_is_no_room_for_its_words_as_its_session_is_closed(course: Course) -> None:
    """As where the user stopped it: nobody comes by for what waits any more."""
    await course.begin()
    course.room = 3000
    await course.says(say("one"), *tool("a"), say("two" * LONG), ended("closed"))
    assert course.cid not in course.manager._sessions and course.session.unwritten == []
    page = await course.page(all_there=False)
    assert [entry[:3] for entry in page if entry[0] in ("turn", "notice")] == [("turn", 1, "closed"), ("notice", 1, "not_on_record")]


async def test_the_last_words_of_a_session_that_is_closed_are_tried_again(course: Course) -> None:
    """As where the user stops it: nothing more of it comes for them to go with."""
    await course.begin()
    await course.says(say("one"))
    course.failing = range(len(course.wrote) + 1, len(course.wrote) + 3)
    await course.says(ended("closed"))
    assert [entry[:3] for entry in await course.page() if entry[0] in ("turn", "reply")] == [("turn", 1, "closed"), ("reply", 1, "one ")]


@pytest.mark.parametrize("held", ["nothing", "for-another-run", "to-be-looked-at", "and-taken-over"])
async def test_what_was_to_be_kept_whole_takes_no_room_once_nobody_writes_the_rows_it_is_of(course: Course, held: str) -> None:
    """The ledger takes nothing until the session is closed. Rows are kept past that only where the end of its run is, and somebody comes by for it."""
    await course.begin()
    if held == "for-another-run":
        # The run ended having taken fewer texts than it was sent, and the next never came.
        was_sent(course.session, 2)
    await course.ledger.transition(course.child, "done", reason="it is done")
    await course.says(say("one"))
    course.failing = range(len(course.wrote) + 1, 1000)
    start, *_rest = tool("a")
    await course.says({**start, "args": {"pattern": "x" * LONG}})
    texts, manager = course.manager.journal_texts, course.manager
    assert sum(texts._unwritten.values()) > LONG
    if held != "nothing":
        await course.says(ended("completed"))
        assert course.session.held_end is not None
    await course.says(ended("closed"))
    waits = held in ("to-be-looked-at", "and-taken-over")
    assert course.cid not in manager._sessions and bool(texts._unwritten) is bool(course.session.unwritten) is waits
    if held == "and-taken-over":
        manager._requeueing.add(course.cid)
    if waits:
        course.failing = () if held == "to-be-looked-at" else course.failing
        await course.due.pop(0)()
        assert not texts._unwritten and course.session.unwritten == []
        manager._requeueing.discard(course.cid)
        written = "tool" in [entry[0] for entry in await course.page(all_there=False)]
        assert written is (held == "to-be-looked-at")


async def test_where_too_much_waits_the_page_says_that_something_is_missing(course: Course, monkeypatch: Any) -> None:
    """The oldest is let go of, and a page is told so where it was; where a turn begins and ends is shown all the same."""
    monkeypatch.setattr("nekopower.host.task_agents.runtime_events._UNWRITTEN_MAX", 8)
    await course.begin()
    course.failing = range(1, 1000)
    await course.says(say("one"), *tool("a"), say("two"), ended("completed"), say("three"), *tool("b"), say("four"), USED)
    assert len(course.session.unwritten) <= 8
    course.failing = range(0)
    await course.says(say("five"), ended("completed"))
    page = await course.page(all_there=False)
    assert [entry[:3] for entry in page if entry[0] in ("turn", "notice", "reply")] == [
        ("turn", 1, "done"), ("notice", 1, "not_on_record"), ("turn", 2, "done"), ("notice", 2, "not_on_record"),
        ("reply", 2, "four "), ("reply", 2, "five "),
    ]


@pytest.mark.parametrize("busy", [False, True], ids=["at-once", "after-a-while"])
async def test_what_can_never_be_written_keeps_nothing_else_off_the_page(course: Course, busy: bool) -> None:
    """Half a character, say: it alone is let go of, and the page says so where it was."""
    await course.begin()
    course.failing = range(1, 6) if busy else range(0)
    await course.says(say("one"), *tool("a"), say("half \ud83d"), *tool("b"), say("two"), {**ended("completed"), "text": "half \ud83d"})
    course.failing = range(0)
    await course.says(say("three"), ended("completed"))
    assert [entry[:3] for entry in await course.page(all_there=False) if entry[0] != "brief"] == [
        ("turn", 1, "done"), ("reply", 1, "one "), ("tool", 1, "all of a"), ("reply", 1, ""), ("notice", 1, "not_on_record"),
        ("tool", 1, "all of b"),
        ("reply", 1, "two "), ("turn", 2, "done"), ("reply", 2, "three "),
    ]


@pytest.mark.parametrize("why", ["cannot-be-written", "too-much-waits"])
async def test_what_is_said_after_something_missing_is_not_shown_as_more_of_what_was_said_before_it(course: Course, monkeypatch: Any, why: str) -> None:
    """A page that looks on is handed the words of a reply as they come, by the entry they are of. The gap ends that one, and the next is not known yet."""
    await course.begin()
    await course.says(say("one" * LONG))
    if why == "cannot-be-written":
        await course.says(say("half \ud83d" * LONG))
    else:
        monkeypatch.setattr("nekopower.host.task_agents.runtime_events._UNWRITTEN_MAX", 4)
        course.failing = range(1, 1000)
        await course.says(*(say(letter * LONG) for letter in "abcde"))
        course.failing = ()
    assert course.live and course.session.reply_id is not None
    course.live.clear()
    await course.says(say("two"), say("three" * 1000), say("four"), ended("completed"))
    replies = [entry[2] for entry in await course.page() if entry[0] == "reply"]
    assert replies[0].startswith("one") and "two" not in replies[0]
    assert "two three" in replies[-1] and replies[-1].endswith("three four ")


async def test_a_session_may_be_let_go_of_as_its_rows_are_written(course: Course, monkeypatch: Any) -> None:
    """By another than who writes them: what waited is gone then, and that is no fault."""
    await course.begin()
    course.failing = {1}
    await course.says(say("half \ud83d"))
    writes = course.ledger.append_events

    async def let_go_of(commission_id: str, items: Any) -> Any:
        written = await writes(commission_id, items)
        course.manager._nobody_writes_what_waits(course.session)
        return written

    monkeypatch.setattr(course.ledger, "append_events", let_go_of)
    assert await course.manager._flush(course.session)
    assert course.session.unwritten == []


async def test_long_words_wait_for_the_row_their_turn_begins_with(course: Course) -> None:
    """They are written as they come, being more than waits for the next row: not ahead of that one."""
    await course.begin()
    course.failing = range(1, 3)
    await course.says(*(say(letter * LONG) for letter in "abc"), ended("completed"))
    rows = await course.ledger.run(lambda conn: [tuple(row) for row in conn.execute(
        "SELECT type, payload FROM events WHERE commission_id = ? AND type IN ('turn_start', 'text') ORDER BY seq", (course.cid,)
    )])
    assert rows[0][0] == "turn_start" and "".join(json.loads(payload).get("text", "") for _kind, payload in rows) == "".join(
        f"{letter * LONG} " for letter in "abc"
    )
