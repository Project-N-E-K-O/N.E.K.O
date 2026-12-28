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

"""What the user said to the commissions one goes on with, for the message that opens it.

A commission that did not get done is gone on with by one of its own
(``Commission.continues``). ``said_earlier`` puts together, from what the
ledger has of them (``Ledger.said_along``), each thing the user said to those,
once, whichever of them it was said to and however often it was passed on:
what none of their sessions had is said to this one as the user's words of
now, what they had is said to a session that holds none of it as said before
(``Word.heard``). Nothing is read or written here.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from nekopower.host.ledger import COMMISSION_OVER_REASON, GIVEN_BY_OTHERS, SAID_WITH_THE_NEXT_REASON, Commission, SaidTo, ToTell
from .untold import Word

_HAD = frozenset({"taken", "acted"})


@dataclass(slots=True, eq=False)
class Said:
    """One thing the user said, wherever along the commissions it was passed on since."""

    # The entry of the journal that shows it first: what it is known by.
    entry: str
    kind: str
    # What was said; of a commission she handed over, how she put it, and the user's own words.
    parts: tuple[str, ...]
    created_at: float
    # When it was first said, among all that was said (``SaidTo.said_at``); and which of the commissions it was said to last,
    # by the order they were filed in.
    at: int
    last: int
    # As it was put down first; None for what a commission was given.
    row: ToTell | None = None
    # The last of them whose session had it; None where none did. And whether, by what became of it last, it is still to be said; not where the user
    # stopped what it was said to, or took it back.
    heard_with: int | None = None
    waits: bool = False
    # Its rows that wait, with commissions that are over.
    waiting: list[int] = field(default_factory=list)
    # It is among what the commission itself is told, or was (not what was to be, and was heard elsewhere).
    is_its_own: bool = False
    # It was said before what the commission was given.
    is_before: bool = True
    # The one that heard it last did so in another conversation (``SaidTo.elsewhere``); None where that is not known.
    is_elsewhere: bool | None = False
    # It may be in the conversation this one is worked on in: said once more, it is to take no room from what is not.
    may_be_there: bool = False
    # It is what one of the commissions was given, and not only what one was told since.
    was_given: bool = False

    @property
    def text(self) -> str:
        """It as a task agent is told it."""
        if len(self.parts) < 2:
            return "".join(self.parts)
        from config.prompts.prompts_nekopower_brain import TASK_AGENT_COMMISSION_TEMPLATE

        task, words = self.parts
        return TASK_AGENT_COMMISSION_TEMPLATE.format(commission_id=self.entry.rpartition(":")[0], dispatch_text=task, user_text=words)

    @property
    def asked(self) -> dict[str, Any]:
        """What it is the answer to; empty for all else."""
        return (self.row.more.get("asked") or {}) if self.row is not None else {}

    def became(self, at: int, *, heard: bool, waits: bool) -> None:
        self.last, self.heard_with, self.waits = at, at if heard else self.heard_with, waits

    def shown(self) -> str:
        """The user's words, for a page: an answer is told the task agent as its runtime reads answers."""
        raw = (self.row.more.get("raw") or {}) if self.row is not None else {}
        return str((raw.get("shown") or {}).get("said") or self.parts[-1])

    def again(self) -> Word:
        """Return it as it is said once more, to a session that holds nothing of it."""
        if self.row is not None:
            word = Word.of(self.row)
            word.heard = True
            return word
        return Word(self.entry.rpartition(":")[0], self.kind, self.text, (0, 0), heard=True)

    def carried(self) -> dict[str, Any]:
        """Return the columns of the row by which another commission is told it (``Ledger.to_tell_carry``)."""
        row, more = self.row, {}
        if row is not None:
            more = {name: value for name, value in row.more.items() if name in ("raw", "asked")}
        if self.was_given:
            more["given"] = True
        return {
            # (To leave what it was at for this: there is nothing it is at any more.)
            "kind": "answer" if self.kind == "answer" else "said", "text": self.text, "created_at": self.created_at,
            "more": {**more, "of": self.entry, "earlier": "first" if self.is_before else "then"},
            **({"tainted": row.tainted, "question_id": row.question_id, "again_of": row.id} if row is not None else {}),
        }


@dataclass(slots=True)
class Earlier:
    """What ``said_earlier`` found, each in the order it was said."""

    # What none of the sessions had: to be said as the user's words of now.
    now: list[Said] = field(default_factory=list)
    # What one of them had, and is not in the conversation this one is worked on in.
    before: list[Said] = field(default_factory=list)
    # The rows of what is said already with what the commission was given, or was told since.
    over: list[int] = field(default_factory=list)
    # What it was made of.
    along: Sequence[SaidTo] = ()

    def leave_out(self, entries: Collection[str]) -> None:
        """Some of ``now`` is not said after all, for want of room, say: what that says once more is as it was before."""
        if entries:
            again = said_earlier(self.along, entries)
            self.before, self.over = again.before, again.over


def _places(told: SaidTo) -> list[int]:
    """Return when each of what was said to a commission was said: never before what stands before it there (an answer may be put on record late).

    But for what is carried along, which was said to another before; and what
    waits once more for a session begun anew is written behind what was said since (``again_of``).
    """
    own = [number for number, row in enumerate(told.rows) if "of" not in row.more and row.again_of is None]
    found = dict(zip(own, _in_order(told.filed_at, [told.said_at[number] for number in own])))
    return [found[number] if number in found else at if at is not None else told.filed_at for number, at in enumerate(told.said_at)]


def _in_order(filed_at: int, said_at: Sequence[int | None]) -> list[int]:
    places: list[int] = []
    after: int | None = None
    for at in reversed(said_at):
        after = at if after is None else after if at is None else min(at, after)
        places.append(filed_at if after is None else after)
    places.reverse()
    for number, place in enumerate(places[1:], start=1):
        places[number] = max(place, places[number - 1])
    return places


def _given(commission: Commission) -> tuple[str, ...]:
    """Return what a commission was given: the user's words; and before them how she put it, where she handed it over."""
    task, words = commission.dispatch_text, commission.user_text
    if commission.source == "console":
        # (As ``dispatch_text`` they are cut short.)
        return (words or task,)
    return (task,) if not words or _on_lines_of_its_own(words, task) else (words,) if _on_lines_of_its_own(task, words) else (task, words)


def _on_lines_of_its_own(text: str, whole: str) -> bool:
    """Whether a text holds all of another on lines of its own, as a page puts back into the input what was not heard."""
    return f"\n{text.strip()}\n" in f"\n{whole.strip()}\n"


def said_earlier(along: Sequence[SaidTo], left_out: Collection[str] = ()) -> Earlier:
    """Return what of the user's words the last of these commissions is to be told, those before it being the ones it goes on with.

    A page's "try again" files one with words that were said before
    (``SaidTo.again``): they stand where they were first said, what came after
    them being what they were changed by. What the user wrote anew was said last.
    ``left_out``: what nobody heard and is not said now either (``Earlier.leave_out``), by its entries.
    """
    if not along:
        return Earlier()
    said: list[Said] = []
    known: dict[str, Said] = {}
    given: Said | None = None
    itself = len(along) - 1
    for at, told in enumerate(along):
        commission = told.commission
        is_undone = commission.status in ("failed", "blocked")
        if commission.parent_id is None and commission.source not in GIVEN_BY_OTHERS:
            each = known.get(told.again)
            if each is None:
                each = Said(told.entry, "said", _given(commission), commission.created_at, told.filed_at, at)
                said.append(each)
            known[told.entry] = each
            each.was_given = True
            if at == itself:
                given = each
            else:
                # (That it was opened may not have got on record: what it had says so too.)
                has = told.opened or any(row.state in _HAD for row in told.rows)
                each.became(at, heard=has, waits=is_undone and not has)
        for row, place in zip(told.rows, _places(told)):
            entry = f"{commission.id}:{row.event_seq}" if row.event_seq is not None else f"{commission.id}/{row.id}"
            first = str(row.more.get("of") or "") or entry
            each = known.get(first) or known.get(entry)
            if each is None:
                each = known[first] = Said(first, row.kind, (str(row.text),), row.created_at, place, at, row, was_given=row.more.get("given") is True)
                said.append(each)
            known[entry] = each
            waits = row.state == "waiting" and is_undone and at != itself
            # (Carried along, it was in the message that opened this one. Stopped after that, it is as much heard as what this one was given.
            # Said to this one first, and by another that went on with it, it was heard, also where that is not among these: it got done, say.)
            was_told = row.state == "void" and (
                told.opened and row.reason == COMMISSION_OVER_REASON if "of" in row.more else row.reason == SAID_WITH_THE_NEXT_REASON
            )
            has = row.state in _HAD or was_told
            each.became(at, heard=has, waits=waits)
            if has:
                each.is_elsewhere = None if row.id in told.maybe_elsewhere else row.id in told.elsewhere
            if waits:
                each.waiting.append(row.id)
            each.is_its_own = each.is_its_own or (at == itself and row.state != "void")

    # One may have been taken up again itself after the next was filed, and told more: as they were said, and not one
    # commission after the other. (Of one of these alone it is the order of its rows.)
    said.sort(key=lambda each: each.at)
    words = _given(along[itself].commission) if given is not None else ()

    def is_there(heard: Said) -> bool | None:
        """Whether something that was heard is in the conversation this one is worked on in: with the one that heard it, or told with one opened there since; None where that is not known."""
        had, *since = along[heard.heard_with or 0:]
        if any(told.is_there and (told.opened_at is None or heard.at <= told.opened_at) for told in since):
            return True
        if not had.is_there or heard.is_elsewhere or had.there_upto is not None and heard.at > had.there_upto:
            return False
        return None if heard.is_elsewhere is None else True

    found = Earlier(along=along)
    where = said.index(given) if given is not None else len(said)
    for at, each in enumerate(said):
        if each.is_its_own:
            continue
        each.is_before = at <= where
        # Said once more since, to another one: put back into the input, or in the same words. (The same words twice to one
        # are two things said. And of two questions answered alike, both answers were given. What nobody heard counts only
        # where it is said now: not taken back, or called off, nor left where it waits.)
        since = [*(words if at <= where else ()), *(
            part for later in said[at + 1:]
            if later.last != each.last and later.kind != "answer" and (
                later.is_its_own or later.heard_with is not None or later.waits and given is not None and later.entry not in left_out
            )
            for part in later.parts
        )]
        left = tuple(part for part in each.parts if not any(_on_lines_of_its_own(part, whole) for whole in since))
        if not left and (each.kind != "answer" or each.heard_with is None):
            found.over += each.waiting
            continue
        each.parts = left or each.parts
        if each.heard_with is not None:
            there = is_there(each)
            if not there:
                each.may_be_there = there is None
                found.before.append(each)
        elif each.waits and given is not None:
            # (Not to one that nobody but another session, or a schedule, had filed: the user is not speaking then.)
            found.now.append(each)
    return found


def _needs(kind: str, text: str, asked: dict[str, Any]) -> int:
    """Return how many tokens one of these comes to as it is said: an answer is said with what was asked."""
    from utils.tokenize import count_tokens
    from .types import asked_in_words

    question = asked_in_words(asked) if kind == "answer" else ""
    return count_tokens(text) + (count_tokens(question) if question else 0)


def room_beside(opening: Iterable[Word]) -> tuple[int, bool]:
    """Return how many tokens are left for what the user said earlier beside what of it is among these already; and whether none is.

    What a commission was given and nobody began is what there is to do: it goes along whatever its length, and counts for nothing here.
    """
    from config.nekopower_settings import TASK_AGENT_SAID_EARLIER_MAX_TOKENS

    along = [word for word in opening if word.earlier]
    return TASK_AGENT_SAID_EARLIER_MAX_TOKENS - sum(_needs(word.kind, word.text, word.asked) for word in along if not word.was_given), not along


def within(said: Iterable[Said], room: int, *, cuts: bool = False) -> tuple[list[tuple[Said, str]], bool]:
    """Return the latest of these that fit in ``room`` tokens, in their order, each with its text; and whether some is left out.

    Whole ones: of what nobody heard, half a sentence would pass for all of
    it. With ``cuts``, where even the last does not fit, as much of that as
    does (it was heard once, whole).
    """
    from utils.tokenize import truncate_to_tokens

    kept: list[tuple[Said, str]] = []
    said = list(said)
    for each in reversed(said):
        needs = _needs(each.kind, each.text, each.asked)
        if needs > room:
            # (What was asked is said with an answer all the same.)
            cut = truncate_to_tokens(each.text, room - _needs(each.kind, "", each.asked)) if cuts and not kept else ""
            return [*([(each, cut)] if cut else []), *reversed(kept)], True
        kept.append((each, each.text))
        room -= needs
    return kept[::-1], False


def of_before(said: Sequence[Said], room: int, *, cuts: bool = False) -> tuple[list[tuple[Said, str]], bool]:
    """Return what there is room for of what was heard before, as ``within`` does: what may be in the conversation already comes after all that is not, and is told in its order all the same."""
    kept, is_left_out = within([each for each in said if not each.may_be_there], room, cuts=cuts)
    if maybe := [each for each in said if each.may_be_there]:
        room -= sum(_needs(each.kind, text, each.asked) for each, text in kept)
        more, are_left_out = within(maybe, room, cuts=cuts and not kept)
        told = {id(each): text for each, text in (*kept, *more)}
        kept, is_left_out = [(each, told[id(each)]) for each in said if id(each) in told], is_left_out or are_left_out
    return kept, is_left_out
