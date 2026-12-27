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

"""What is to be said to a task agent, from where the host says it will pass it on to where the agent has it.

The ledger has it (``ToTell``, a row for each thing said, written before
anyone is told that it will be passed on). ``Untold`` is the host's index of
the rows that wait, and says of each where it is this moment: with nobody,
or with a session that was sent it (``Word.given_to``) and did not say yet
what became of it, or turned it away (``Word.back``). It can be thrown away
and read again at any time (``TaskAgentManager._read_untold``): what a row
says is in the ledger, and where it was goes with the session that had it.

``Given`` is one text a session was sent in its runtime, with all that goes
with it until the runtime says what became of it. A session keeps them in the
order they were sent (``_Session.given``), those its runtime refused taken out:
the ``n``-th of them is the one the runtime calls its ``n``-th. One that was
taken back out of the runtime (``withdrawn``) was counted there: it leaves its
place empty, and those behind it stay what they are.

Whether a session has what it was sent is told in one place,
``what_became_of``, for every runtime.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Any

from nekopower.host.ledger import TO_TELL_BY_THE_USER, ToTell

if TYPE_CHECKING:
    from nekopower.host import call_audit

# What a session hears while it waits for the user's answer to what it reported: only what it had asked others for. The rest waits for that.
HEARD_BEFORE_THE_ANSWER = frozenset({"child", "asked", "host"})
# How often a session is sent the same thing at the most. Turned away, it is sent once more before
# the commission is done there; turned away again, it is not sent forever.
SENT_AT_MOST = 2


@dataclass(slots=True, eq=False)
class Word:
    """One thing to be said to a commission's task agent, and where it is this moment.

    A row of ``to_tell`` (``id``), or, without one, what wake requests bring
    (``wakes``): those are on record as handed to the commission themselves
    (``wake_requests``), are made pending again where it does not take
    them, and are not kept for it.
    """

    commission_id: str
    # Who said it (``TO_TELL_KINDS``; ``woken`` for what wake requests bring).
    kind: str
    text: str
    # Where it stands among what is said to the commission.
    order: tuple[int, int]
    id: int | None = None
    wakes: tuple[int, ...] = ()
    # It brings what was read outside.
    tainted: bool = False
    # Of an answer to a question another session asked: it was answered out of a dialogue's session.
    from_dialogue: bool = False
    # Of an answer: that it was given is on record as an event of the commission; and what of it only the tool
    # that asked can read, should that take it after all.
    noted: bool = False
    # The event that shows it, where there is one: what a page knows it by.
    event_seq: int | None = None
    question_id: str = ""
    # Of one given to a copy: what the user said is on record by this alone.
    only_here: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    # And what was asked: ``question`` or ``questions``, as the commission asked it.
    asked: dict[str, Any] = field(default_factory=dict)
    # The session it goes to did not ask that: it is told what was asked.
    asked_elsewhere: bool = False
    # A session has it.
    said: bool = False
    # What it says again, in another session. And whether the one it is about was told that already, and has it no more.
    again_of: int | None = None
    heard: bool = False
    # Of what the user said to a commission this one goes on with (``earlier.py``): whether that was before what this one
    # was given ("first") or after it ("then"). "" for all that is said to this one itself.
    earlier: str = ""
    # And where it was said first, by that entry of the journal; and whether that one was given it, and not told it since.
    carried_of: str = ""
    was_given: bool = False
    # The session it is with: sent to it, or being opened with it. And whether that one turned it away,
    # or failed over it.
    given_to: Any = None
    back: bool = False
    # How often it was turned away, by any session.
    refused: int = 0
    # How often the session it was sent to last was sent it.
    sent_to: Any = None
    times: int = 0

    @classmethod
    def of(cls, row: ToTell) -> "Word":
        """Return a row of the ledger as it is told."""
        return cls(
            row.commission_id, row.kind, row.text or "", (row.id, 0), id=row.id, tainted=row.tainted,
            from_dialogue=bool(row.more.get("from_dialogue")), noted=row.event_seq is not None, event_seq=row.event_seq,
            raw=row.more.get("raw") or {}, asked=row.more.get("asked") or {}, again_of=row.again_of, heard=row.more.get("heard") is True,
            refused=row.refused, question_id=row.question_id or "", earlier=str(row.more.get("earlier") or ""),
            carried_of=str(row.more.get("of") or ""), was_given=row.more.get("given") is True,
        )

    @property
    def by_the_user(self) -> bool:
        """Whether the user said it: it is told as a person's words, and allows what only those do."""
        return self.kind in TO_TELL_BY_THE_USER

    @property
    def spoken_now(self) -> bool:
        """Whether telling it is the user speaking: not where it only says again, to a session begun anew, what they said before."""
        return self.by_the_user and not self.heard

    @property
    def first_said(self) -> str:
        """Where it was said first, which all that say the same for a commission and those that go on with it have in common; "" where nothing shows it."""
        return self.carried_of or (f"{self.commission_id}:{self.event_seq}" if self.event_seq is not None else "")

    def answers(self, question_id: str | None) -> bool:
        """Whether it is the answer to this question; one to an earlier question, which its session did not get, is no answer to the next."""
        return self.kind == "answer" and bool(question_id) and self.question_id == question_id

    @property
    def of_the_work(self) -> bool:
        """Whether it says what the commission is about: not what another session or a wake request brought, nor what the host passes on."""
        return self.kind not in ("asked", "host", "woken")

    def give_to(self, session: Any) -> None:
        """It is with a session from here on: being sent to it, or to be said as it is opened."""
        self.given_to, self.back = session, False

    def sent(self, session: Any, *, taken_back: bool = False) -> None:
        """It was sent to a session; ``taken_back``: that did not go through, and counts for nothing."""
        if self.sent_to is not session:
            self.sent_to, self.times = session, 0
        self.times += -1 if taken_back else 1
        if taken_back:
            self.given_to = None


class Untold:
    """What commissions are still to be told, of each in the order it was said (see the module docstring)."""

    def __init__(self) -> None:
        self._words: dict[str, list[Word]] = {}
        # Counts what wake requests brought: each stands behind what was there as it came.
        self._woken = 0

    def add(self, word: Word) -> Word:
        """Put one among those of its commission, where it belongs; one that is there already stays as it is."""
        words = self._words.setdefault(word.commission_id, [])
        for known in words:
            if known.id is not None and known.id == word.id:
                return known
        bisect.insort(words, word, key=lambda each: each.order)
        return word

    def woken(self, commission_id: str, text: str, wakes: Iterable[int]) -> Word:
        """Put what wake requests bring behind all that waits for a commission."""
        self._woken += 1
        last = max((word.order[0] for word in self.of(commission_id)), default=0)
        return self.add(Word(commission_id, "woken", text, (last, self._woken), wakes=tuple(wakes)))

    def of(self, commission_id: str) -> tuple[Word, ...]:
        """Return all a commission is not known to have, whoever has it this moment."""
        return tuple(self._words.get(commission_id, ()))

    def waiting(self, commission_id: str, session: Any = None) -> list[Word]:
        """Return what waits to be said to a commission whose session is ``session`` (None: it has none).

        What another session was sent waits: that one is gone, or is being let go of.
        """
        return [word for word in self.of(commission_id) if session is None or word.given_to is not session or word.back]

    def sayable(self, session: Any) -> list[Word]:
        """Return those of ``waiting`` this session can still be told (``SENT_AT_MOST``)."""
        return [
            word for word in self.waiting(session.commission_id, session)
            if word.sent_to is not session or word.times < SENT_AT_MOST
        ]

    def holds(self, word: Word) -> bool:
        """Whether something is still to be told."""
        return any(known is word for known in self._words.get(word.commission_id, ()))

    def drop(self, words: Iterable[Word]) -> None:
        """Take out what is not to be told any more, or was told."""
        for word in words:
            left = [known for known in self._words.get(word.commission_id, ()) if known is not word]
            if left:
                self._words[word.commission_id] = left
            else:
                self._words.pop(word.commission_id, None)

    def settle(self, rows: Iterable[int]) -> None:
        """Take out what waits by these rows of the ledger, whichever commissions it is of: they were settled there."""
        rows = set(rows)
        self.drop([word for words in list(self._words.values()) for word in words if word.id in rows])

    def elsewhere(self, word: Word) -> list[Word]:
        """Return what says the same thing with other commissions (``Word.first_said``), before or since."""
        first = word.first_said
        return [other for words in list(self._words.values()) for other in words if first and other is not word and other.first_said == first]

    def nowhere_else(self, word: Word) -> None:
        """Take out what says the same thing with other commissions: a session has it, or the user took it back."""
        self.drop(self.elsewhere(word))

    def stand_anew(self, commission_id: str, rows: Iterable[ToTell]) -> list[Word]:
        """Have what is to be said to a commission stand as it was put down anew (``Ledger.to_tell_move`` with nothing said first); returns what a session had already, and is said again.

        What waited is the same thing yet, for whoever has it in hand (it is
        on its way to say it, or waits to see whether it is said).
        """
        rows, words = list(rows), self._words.setdefault(commission_id, [])
        waited, again = {word.id: word for word in words if word.id is not None}, []
        for word in words:
            if word.id is None:
                # Before the first that waits and came after it, as it was; and so behind what a session had taken by then,
                # which was not among these any more as it came.
                after = min((known for known in waited if known > word.order[0]), default=None)
                before = (row.id for row in rows if after is None or (row.again_of or 0) < after)
                word.order = (max(before, default=0), word.order[1])
        for row in rows:
            word = waited.get(row.again_of)
            if word is None:
                again.append(Word.of(row))
            else:
                word.id, word.order, word.again_of = row.id, (row.id, 0), row.again_of
        words += again
        words.sort(key=lambda each: each.order)
        return again

    def forget(self, commission_id: str) -> None:
        """Take out all of a commission."""
        self._words.pop(commission_id, None)


@dataclass(slots=True, eq=False)
class Given:
    """One text the host sent to a session, and what was to become of it once the session took it."""

    # The number it was sent under, never given again, which the runtime says with a refusal:
    # the next text may be on its way before that is heard of.
    serial: int
    # Neither known to be taken nor refused: only such a one can still be refused.
    open: bool = True
    # What it says of what was to be told; none for what is told by another way.
    words: tuple[Word, ...] = ()
    # The wake requests whose text it brings, while the session is not known to have it, and,
    # once it is, those whose senders were not told yet that the turn is over (``_turn_over``).
    wakes: list[int] = field(default_factory=list)
    took: list[int] = field(default_factory=list)
    # Commissions copies of the session finished that it tells of, and those handed back to it, each
    # with the copy that did (``_tell_of_copies``): told again where the session does not take it.
    copies: list[str] = field(default_factory=list)
    handed_back: list[tuple[str, str]] = field(default_factory=list)
    # The audit of an answer from another session.
    receipt: "call_audit.Call | None" = None
    # It brings what was read outside: a session that has it is known as one that does.
    tainted: bool = False
    # It tells the task agent that its preset was changed (``_Session.started_as``).
    tells_preset: bool = False
    # It is what a pull request is repaired by itself with (``_Session.pr_repair``).
    repairs: bool = False
    # What it brings of the task agent space: the marks to put down, and the keys of what was looked up ahead.
    space_marks: dict[str, Any] | None = None
    prefetched: tuple[str, ...] = ()
    # The place of one that the runtime gave back unread: nothing else is known of it any more.
    withdrawn: bool = False

    def is_only(self, word: Word) -> bool:
        """Whether it may still be refused, and brings this and nothing whatever besides."""
        return self._is(Given(self.serial, words=(word,)))

    @property
    def waits_for_the_answer(self) -> bool:
        """Whether it is to wait where the session comes to stand at a question it put to the user, and can: it may still be refused, and
        brings one thing that is not ``HEARD_BEFORE_THE_ANSWER``, or what wake requests do, and nothing whatever besides."""
        if self.wakes:
            return self._is(Given(self.serial, wakes=self.wakes))
        return len(self.words) == 1 and self.is_only(self.words[0]) and self.words[0].kind not in HEARD_BEFORE_THE_ANSWER

    def _is(self, bare: "Given") -> bool:
        return all(getattr(self, each.name) == getattr(bare, each.name) for each in fields(self))


def given_as(session: Any, number: int | None) -> Given | None:
    """Return the text a runtime calls the ``number``-th it was given; None where there is none."""
    return session.given[number - 1] if number is not None and 0 < number <= len(session.given) else None


def taken_up_to(session: Any, upto: int) -> None:
    """The texts up to one are with the session: none of them is refused any more."""
    for given in session.given[:upto]:
        given.open = False


def texts_of(session: Any) -> frozenset[int]:
    """Return which texts a session was sent and has, or may have, by the numbers they were sent under."""
    return frozenset(given.serial for given in session.given if not given.withdrawn)


def sent_since(session: Any, had: frozenset[int]) -> bool:
    """Whether a session was sent something besides those it ``had`` (``texts_of``). That it has fewer says nothing: one was turned away, or taken back."""
    return not texts_of(session) <= had


def turned_away(session: Any, serial: int | None) -> Given | None:
    """Take a text the session did not get out of those it was given, and return it.

    By the number it was sent under, and with no such number the last one
    sent, which is what a runtime that names none means. A number that is
    not known (the text was taken, or taken out before) takes nothing out.
    """
    if serial is None:
        found = next((given for given in reversed(session.given) if not given.withdrawn), None)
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


def withdrawn(session: Any, serial: int) -> Given | None:
    """Return a text the runtime gave back unread, by the number it was sent under, and leave its place among those the session was given empty.

    The runtime counted it, unlike one it refused: every later one keeps its
    number. Sent once more, it is a text of its own.
    """
    for at, given in enumerate(session.given):
        if given.serial == serial and not given.withdrawn:
            session.given[at] = Given(serial, open=False, withdrawn=True)
            for word in given.words:
                # As if it had not been sent: that it was does not count against its being said (``SENT_AT_MOST``).
                word.times -= 1
            return given
    return None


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


@dataclass(slots=True)
class Became:
    """What became of what a session was sent, as an event of it says (``what_became_of``)."""

    # In its conversation; or acted on, though nothing says that it is.
    taken: list[Word] = field(default_factory=list)
    acted: list[Word] = field(default_factory=list)
    # With the agent as its turn failed, and not known to have got there.
    back: list[Word] = field(default_factory=list)
    # Never handed to the agent: it waited behind the turn that failed, or was stopped.
    loose: list[Word] = field(default_factory=list)
    # Answers that the tool which asked has; and those it was given and came to nothing with.
    answered: list[Word] = field(default_factory=list)
    unanswered: list[Word] = field(default_factory=list)


# What shows that the task agent is at the first thing it was given, though its runtime says so only later.
_ACTS = frozenset({"tool_start", "tool_update", "tool_end", "report"})


def what_became_of(session: Any, event: dict[str, Any]) -> Became:
    """Return what an event of a session says became of what it was sent; nothing for one that says nothing of it.

    The one place where that is told, for every runtime. A built-in session
    says of each text that it took it, before its model is asked. A driver
    says so once the agent answered the turn it was in, and with a turn that
    failed, which texts were in it (``open_inputs``) and which of those the
    agent had begun to act on (``worked_on``). The end of a run that went well
    says nothing: what it took was said before, and what came as it ended is
    in a run that follows. Nor does an event that is not named
    here: what a runtime tells of itself (``work``, ``context``) is no sign
    that it took anything.

    An answer that is given to the tool which asked, and not as a text, is
    with the session once that very call is over and went well: what else
    the session does meanwhile (another call, a side question) is no sign of it.
    Where that call came to nothing, the session has none of it, and it is to be said.

    What was refused is told by ``refusal_of``. Nothing is changed here.
    """
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    became, kind, sent = Became(), event.get("type"), session.given
    if kind == "tool_end":
        its = [word for call_id, word in session.handed if call_id and call_id == event.get("tool_call_id")]
        became.answered, became.unanswered = ([], its) if event.get("is_error") is True else (its, [])
    if not sent or session.handing_over is not None or event.get("redirected") is True:
        # (Handed over, the commission is another session's: what this one still takes is not told to
        # that one. And a run stopped for what the user said instead goes on with what waits there.)
        return became

    def words(*numbers: int) -> list[Word]:
        found = (given_as(session, number) for number in numbers)
        return [word for given in found if given is not None for word in given.words]

    def named(name: str) -> list[int]:
        listed = event.get(name)
        return [each for each in (listed if isinstance(listed, list) else ()) if _whole(each) is not None]

    if kind == "taken":
        number = _whole(event.get("inputs"))
        if number is not None:
            # (And the first with it: it is at no later one without that.)
            became.taken = words(*sorted({1, number}))
    elif kind in _ACTS:
        # (And with a report that it is done, all it knew of as it said so (``given``): it answers the turn that brought
        # them only after that. One that says anything else may know of what it did not come to.)
        knew = _whole(event.get("given")) if kind == "report" and event.get("status") == "ready" else None
        became.acted = words(*range(1, max(1, knew or 1) + 1))
    elif kind == "ended":
        if event.get("reason") in ("error", "aborted"):
            still_open, acted = named("open_inputs"), named("worked_on")
            became.acted = words(*acted)
            if event.get("inputs") is None and event.get("error") != PROCESS_EXITED_ERROR:
                # It says nothing of what it was given: taken to have what it was given first.
                became.taken = words(1)
            reached = _whole(event.get("given"))
            # (One with a higher number came once the run had ended, and is in a run of its own.)
            for number in range(1, (len(sent) if reached is None else min(reached, len(sent))) + 1):
                where = became.back if number in still_open else became.loose
                where.extend(word for word in words(number) if word not in became.acted and word not in became.taken)
    return became


def _whole(value: Any) -> int | None:
    """Return the whole number an event carries; None for anything else (a boolean is not one)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None
