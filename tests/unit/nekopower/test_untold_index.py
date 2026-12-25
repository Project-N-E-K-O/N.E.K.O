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

"""What waits to be said to a task agent, and what an event of its session says became of what it was sent (``untold.py``)."""

from __future__ import annotations

from typing import Any

import pytest

from nekopower.host.task_agents import _Session
from nekopower.host.task_agents.untold import SENT_AT_MOST, Given, Untold, Word, what_became_of
from nekopower.runtime.protocol import PROCESS_EXITED_ERROR


def _word(number: int, text: str = "", kind: str = "said", of: str = "c") -> Word:
    return Word(of, kind, text or f"word {number}", (number, 0), id=number)


def test_what_waits_is_in_the_order_it_was_said_whenever_it_comes_to_be_known():
    index = Untold()
    for number in (3, 1, 2):
        index.add(_word(number))
    # What a wake request brings stands behind what was there as it came.
    index.woken("c", "a time has come", [7])
    index.add(_word(4))
    # One that is there already stays the one it is, with what is known of where it is.
    first = index.of("c")[0]
    assert index.add(_word(1)) is first

    assert [word.id for word in index.of("c")] == [1, 2, 3, None, 4]
    index.drop([first])
    assert [word.id for word in index.of("c")] == [2, 3, None, 4] and not index.holds(first)
    index.forget("c")
    assert index.of("c") == ()


def test_what_a_session_was_sent_waits_again_where_that_turned_it_away_or_is_gone():
    index, here, elsewhere = Untold(), _Session("c"), _Session("c")
    one, two, three = (index.add(_word(number)) for number in (1, 2, 3))
    for word in (one, two):
        word.give_to(here)
        word.sent(here)
    two.back = True

    assert index.waiting("c", here) == [two, three]
    # To another session, and with none, all of it is still to be said.
    assert index.waiting("c", elsewhere) == index.waiting("c") == [one, two, three]


def test_a_session_is_sent_the_same_thing_so_often_and_another_one_anew():
    index, here, elsewhere = Untold(), _Session("c"), _Session("c")
    word = index.add(_word(1))
    for _time in range(SENT_AT_MOST):
        assert index.sayable(here) == [word]
        word.give_to(here)
        word.sent(here)
        word.back = True
    # It waits yet, and is not sent there forever.
    assert index.sayable(here) == [] and index.waiting("c", here) == [word]
    assert index.sayable(elsewhere) == [word]
    # What did not go through counts for nothing.
    word.give_to(elsewhere)
    word.sent(elsewhere)
    word.sent(elsewhere, taken_back=True)
    assert (word.given_to, word.times) == (None, 0)


ONE, TWO, THREE = (_word(number) for number in (1, 2, 3))


def _given() -> _Session:
    return _Session("c", given=[Given(number, words=(word,)) for number, word in enumerate((ONE, TWO, THREE), 1)])


@pytest.mark.parametrize(
    ("event", "taken", "acted", "back", "loose"),
    [
        ({"type": "taken", "inputs": 1}, [ONE], [], [], []),
        ({"type": "taken", "inputs": 3}, [ONE, THREE], [], [], []),
        # At the first thing it was given, though its runtime says so only later.
        ({"type": "tool_start"}, [], [ONE], [], []),
        ({"type": "report", "status": "progress"}, [], [ONE], [], []),
        ({"type": "ended", "reason": "completed", "inputs": 2}, [ONE, TWO], [], [], []),
        ({"type": "ended", "reason": "completed", "inputs": 2, "open_inputs": [2]}, [ONE], [], [], []),
        # What it was handed and did not answer; and what waited behind that.
        ({"type": "ended", "reason": "error", "inputs": 2, "open_inputs": [1, 2]}, [], [], [ONE, TWO], [THREE]),
        ({"type": "ended", "reason": "error", "inputs": 2, "open_inputs": [1, 2], "worked_on": [1]}, [], [ONE], [TWO], [THREE]),
        # The third came once the run had ended: it is in a run of its own.
        ({"type": "ended", "reason": "error", "inputs": 1, "open_inputs": [1], "given": 2}, [], [], [ONE], [TWO]),
        ({"type": "ended", "reason": "aborted", "inputs": 3}, [], [], [], [ONE, TWO, THREE]),
        # One that says nothing of what it was given has the first; not so of a process that went away.
        ({"type": "ended", "reason": "error", "error": "it broke"}, [ONE], [], [], [TWO, THREE]),
        ({"type": "ended", "reason": "error", "error": PROCESS_EXITED_ERROR}, [], [], [], [ONE, TWO, THREE]),
        # Stopped for what the user said instead: what waits there goes on.
        ({"type": "ended", "reason": "aborted", "redirected": True, "inputs": 1}, [], [], [], []),
        ({"type": "ended", "reason": "closed"}, [], [], [], []),
        # What it says, and what its runtime tells of itself, is no sign that it took anything.
        *(({"type": kind}, [], [], [], []) for kind in ("text", "thinking", "usage", "work", "context", "started", "something new")),
    ],
)
def test_what_an_event_says_became_of_what_was_sent(event: dict[str, Any], taken: Any, acted: Any, back: Any, loose: Any):
    became = what_became_of(_given(), event)

    assert (became.taken, became.acted, became.back, became.loose) == (taken, acted, back, loose)


def test_what_a_session_still_takes_once_it_handed_the_commission_over_is_not_told_to_the_other_one():
    session = _given()
    session.handing_over = ("s2", "worker", ONE, "general", False, False)

    became = what_became_of(session, {"type": "taken", "inputs": 1})

    assert became.taken == []
