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

"""What is said to a task agent, from where the host says it will pass it on to where the agent has it.

``Given`` is one text a session was sent in its runtime, with all that goes
with it until the runtime says what became of it. A session keeps them in the
order they were sent (``_Session.given``), those its runtime refused taken out:
the runtime numbers what it is given, and never counted those, so what it
calls the n-th is the n-th here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nekopower.host import call_audit


@dataclass(slots=True, eq=False)
class Given:
    """One text the host sent to a session, and what was to become of it once the session took it."""

    # The number it was sent under, never given again, which the runtime says with a refusal:
    # the next text may be on its way before that is heard of.
    serial: int
    # Neither known to be taken nor refused: only such a one can still be refused.
    open: bool = True
    # What is told again with the next start should the session not take it; None for what
    # nothing else would tell again, or what is told by another way.
    kept: str | None = None
    # The wake requests whose text it brings, while the session is not known to have it, and,
    # once it is, those whose senders were not told yet that the turn is over (``_turn_over``).
    wakes: list[int] = field(default_factory=list)
    took: list[int] = field(default_factory=list)
    # Commissions copies of the session finished that it tells of, and those handed back to it, each
    # with the copy that did (``_tell_of_copies``): told again where the session does not take it.
    copies: list[str] = field(default_factory=list)
    handed_back: list[tuple[str, str]] = field(default_factory=list)
    # The audit of an answer from another session, and for one sent by itself its envelope.
    receipt: "tuple[call_audit.Call, Any] | None" = None
    # It brings what was read outside: a session that has it is known as one that does.
    tainted: bool = False
    # It tells the task agent that its preset was changed (``_Session.started_as``).
    tells_preset: bool = False
    # It is what a pull request is repaired by itself with (``_Session.pr_repair``).
    repairs: bool = False
    # What it brings of the task agent space: the marks to put down, and the keys of what was looked up ahead.
    space_marks: dict[str, Any] | None = None
    prefetched: tuple[str, ...] = ()


def given_as(session: Any, number: int | None) -> Given | None:
    """Return the text a runtime calls the ``number``-th it was given; None where there is none."""
    return session.given[number - 1] if number is not None and 0 < number <= len(session.given) else None


def taken_up_to(session: Any, upto: int) -> None:
    """The texts up to one are with the session: none of them is refused any more."""
    for given in session.given[:upto]:
        given.open = False


def turned_away(session: Any, serial: int | None) -> Given | None:
    """Take a text the session did not get out of those it was given, and return it.

    By the number it was sent under, and with no such number the last one
    sent, which is what a runtime that names none means. A number that is
    not known (the text was taken, or taken out before) takes nothing out.
    """
    if serial is None:
        found = session.given[-1] if session.given else None
    else:
        found = next((given for given in session.given if given.open and given.serial == serial), None)
    if found is None:
        return None
    session.given.remove(found)
    found.open = False
    if found.tells_preset:
        # The text that tells it of a change of its preset is the one it did not get: it is
        # not taken to know of it by whatever comes next, and is told with its next start.
        session.started_as = None
    return found


def refusal_of(session: Any, event: dict[str, Any]) -> Given | None:
    """Take the text a refusal is about out of those the session was given, and return it (``turned_away``).

    Refused, the session never took it. Which text it was, the runtime
    says (``serial``): the next one may have been sent before this was
    heard of, and is not the one that was refused. A refusal of anything
    but a text takes nothing out.
    """
    if event.get("command") not in ("prompt", "steer", "follow_up", "redirect"):
        return None
    serial = event.get("serial")
    return turned_away(session, serial if isinstance(serial, int) and not isinstance(serial, bool) else None)


def wakes_on_their_way(session: Any) -> list[int]:
    """Return the wake requests whose text the session was sent and is not known to have taken."""
    return [wake for given in session.given for wake in given.wakes]


def wakes_taken_back(session: Any) -> list[int]:
    """The same, and leave none of them with the session: whoever calls sees to them."""
    wakes = wakes_on_their_way(session)
    for given in session.given:
        given.wakes = []
    return wakes
