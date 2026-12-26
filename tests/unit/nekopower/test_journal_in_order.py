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
says them; the page is read as a page reads it.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Container
from types import SimpleNamespace
from typing import Any

import pytest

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

    def __init__(self, host: Any, monkeypatch: Any) -> None:
        self.host, self.manager, self.ledger = host, host.task_agents, host.ledger
        # Which writes fail (the first is 1), and what each was of.
        self.failing: Container[int] = ()
        self.wrote: list[str] = []
        self._begun = 0
        # What a page that looks on was handed as it was said.
        self.live: list[dict[str, Any]] = []
        self.manager.journal_hub = SimpleNamespace(delta=self.live.append)
        self._patch(monkeypatch)

    def _patch(self, monkeypatch: Any) -> None:
        row, rows, moves = self.ledger.append_event, self.ledger.append_events, self.manager._reporter.transition

        def writing(what: str) -> None:
            self.wrote.append(what)
            if len(self.wrote) in self.failing:
                raise OSError("the ledger is busy")

        async def one(commission_id: str, kind: str, *args: Any) -> int:
            writing(kind)
            return await row(commission_id, kind, *args)

        async def many(commission_id: str, items: Any) -> list[int]:
            writing("+".join(kind for kind, _payload in items))
            return await rows(commission_id, items)

        async def move(commission_id: str, to: str, **values: Any) -> Any:
            writing(to)
            return await moves(commission_id, to, **values)

        monkeypatch.setattr(self.ledger, "append_event", one)
        monkeypatch.setattr(self.ledger, "append_events", many)
        monkeypatch.setattr(self.manager._reporter, "transition", move)

    async def begin(self) -> Any:
        """Begin another, with a task agent it started at work: its runs end, and it is not done before that is."""
        from nekopower.host.task_agents import _Session

        self._begun += 1
        self.sid = (await self.host.open_session("Lan", f"Moving {self._begun}"))["session_id"]
        values = {"lanlan_name": "Lan", "title": "t", "dispatch_text": "t", "route": "task_agent", "status": "working"}
        self.cid = (await self.ledger.create(source="dispatch", session_id=self.sid, **values))[0].id
        self.child = (await self.ledger.create(source="task_agent", parent_id=self.cid, **values))[0].id
        self.session = _Session(self.cid, session_id=self.sid)
        self.session.ready = self.session.opening_sent = True
        was_sent(self.session, 1)
        self.manager._sessions[self.cid], self.manager._held_by[self.sid] = self.session, self.cid
        self.wrote.clear()
        self.live.clear()
        return self.session

    async def says(self, *events: dict[str, Any]) -> None:
        for event in events:
            # (One that fails does not stop the rest, as with whoever handles them.)
            with contextlib.suppress(OSError):
                await self.manager._handle({**event, "session_id": self.sid})

    async def is_over(self) -> None:
        """What is held of its end is looked at again until that is on record, and the session is closed with the ledger well again."""
        for _look in range(8):
            if self.session.held_end is None:
                break
            with contextlib.suppress(OSError):
                await self.manager._stands_by_now(self.session, self.session.held_end, self.session.sent)
        self.failing = range(0)
        await self.says(ended("closed"))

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
            shown.append((entry["type"], at, entry.get("code") or entry.get("text") or entry.get("result") or "", entry.get("state")))
        return shown


@pytest.fixture
async def course(tmp_path: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0, 0))
    # (Looked at again as the test says, and not by the clock.)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 1000)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 1000)
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(ScriptedLLM([])))
    made = Course(host, monkeypatch)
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
        for others in ((), (1,), (1, 2, 3), (2,), (1, 3)):
            failing = {first, *(first + other for other in others)}
            assert await shown(failing) == as_it_is, (failing, course.wrote)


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
        await manager._stands_by_now(course.session, course.session.held_end, course.session.sent)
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
