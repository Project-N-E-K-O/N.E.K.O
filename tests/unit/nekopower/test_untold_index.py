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

import ast
import dataclasses
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest

import nekopower
from nekopower.host.ledger import ToTell
from nekopower.host.task_agents import _Session, untold
from nekopower.host.task_agents.untold import SENT_AT_MOST, Given, Untold, Word, what_became_of
from nekopower.runtime import protocol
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
        # What a run that went well took was said before. What it never looked at is in one that follows.
        ({"type": "ended", "reason": "completed", "inputs": 2}, [], [], [], []),
        ({"type": "ended", "reason": "completed", "inputs": 2, "open_inputs": [2]}, [], [], [], []),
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
        ({"type": "something new"}, [], [], [], []),
    ],
)
def test_what_an_event_says_became_of_what_was_sent(event: dict[str, Any], taken: Any, acted: Any, back: Any, loose: Any):
    became = what_became_of(_given(), event)

    assert (became.taken, became.acted, became.back, became.loose) == (taken, acted, back, loose)


def test_only_these_events_say_anything_of_what_was_sent():
    """Of all there are: one that is new is to be thought about, and says nothing until then. (What was refused is told by ``refusal_of``.)"""
    kinds = {
        get_args(model.model_fields["type"].annotation)[0]
        for name, model in vars(protocol).items() if name.endswith("Event") and "type" in getattr(model, "model_fields", {})
    }
    assert {"text", "thinking", "usage", "work", "context", "started", "error"} < kinds

    def says(kind: str) -> bool:
        became = what_became_of(_given(), {"type": kind, "inputs": 1, "given": 3, "reason": "error", "error": "it broke"})
        return any((became.taken, became.acted, became.back, became.loose))

    assert {kind for kind in kinds if says(kind)} == {"taken", "tool_start", "tool_update", "tool_end", "report", "ended"}


def test_what_is_to_be_said_is_kept_nowhere_else():
    """Neither with a text on its way, which names the rows it brings, nor in any of the places there were for it."""
    assert not [each.name for each in dataclasses.fields(Given) if each.type in ("str", "str | None")]
    gone = ("_notes", "_carried", "_resume", "_answering_closed", "_answering_closed_refs", "_said_while_handed")
    source = "\n".join(path.read_text(encoding="utf-8") for path in Path(untold.__file__).parent.glob("*.py"))
    assert re.findall(rf"self\.({'|'.join(gone)})\b", source) == []


def test_the_tool_that_asked_has_the_answer_once_that_very_call_is_over_and_by_nothing_else():
    """Of each kind of event there is, by its name, and of what the host puts down of its own beside them: a new one says nothing."""
    session, answer = _given(), _word(9, "green", "answer")
    session.handed = [("call-1", answer)]
    kinds = {
        get_args(model.model_fields["type"].annotation)[0]
        for name, model in vars(protocol).items() if name.endswith("Event") and "type" in getattr(model, "model_fields", {})
    }
    assert {"usage", "work", "context", "retrying", "text", "tool_start", "tool_update", "ended", "taken"} < kinds

    def has_it(event: dict[str, Any]) -> bool:
        return what_became_of(session, event).answered == [answer]

    said = {"tool_call_id": "call-1", "tool_name": "ask_user_question", "is_error": False, "inputs": 1, "given": 3, "reason": "completed"}
    assert {kind for kind in {*kinds, "turn_start", "something new"} if has_it({**said, "type": kind})} == {"tool_end"}
    # Not another call that was made beside it, nor one that came to nothing, nor what a side question used.
    assert not has_it({**said, "type": "tool_end", "tool_call_id": "call-2"})
    assert not has_it({**said, "type": "tool_end", "is_error": True})
    # (That one is over with nothing told: it is said to the session.)
    assert what_became_of(session, {**said, "type": "tool_end", "is_error": True}).unanswered == [answer]
    assert {kind for kind in kinds if what_became_of(session, {**said, "type": kind}).unanswered} == set()
    assert not has_it({**said, "type": "usage", "ephemeral": True})
    # Nor is it known of a call whose number nobody gave.
    session.handed = [("", answer)]
    assert not has_it({"type": "tool_end"})


@pytest.mark.parametrize(("text", "before"), [("how it ended", ""), ("", "done before"), ("how it ended", "done before"),
                                              ("ended " * 300, "done"), ("ended", "done " * 300), ("ended " * 300, "done " * 300)])
def test_both_what_was_done_before_and_how_it_ended_have_their_room(text: str, before: str):
    from nekopower.runtime.reported import within
    from utils.tokenize import count_tokens, truncate_to_tokens

    told = within(60, text, before)
    assert count_tokens(told) <= 61 and all(part.split()[0] in told for part in (text, before) if part)
    if not before:
        # Nothing else is there: as it ever was.
        assert told == truncate_to_tokens(text, 60)
    if text and before:
        assert told.index(before.split()[0]) < told.index(text.split()[0])


@pytest.mark.parametrize(("status", "given", "acted"), [
    ("ready", 2, 2), ("ready", None, 1), ("ready", 0, 1), ("ready", 9, 3),
    # It may know of what it did not come to.
    ("progress", 2, 1), ("blocked", 2, 1), ("failed", 2, 1), ("waiting", 2, 1),
])
def test_only_a_report_that_all_is_done_says_so_of_all_it_knew_of(status: str, given: int | None, acted: int):
    words = [Word("c1", "said", f"text {number}", (number, 0), id=number) for number in range(1, 4)]
    session = SimpleNamespace(given=[Given(number, words=(word,)) for number, word in enumerate(words, 1)], handed=[], handing_over=None)
    event = {"type": "report", "status": status, **({} if given is None else {"given": given})}
    assert what_became_of(session, event).acted == words[:acted]


def test_what_the_user_was_told_of_already_is_kept_and_not_told_again_whatever_is_reported_after():
    from nekopower.runtime.reported import after, kept_of, together, told_by_now, whole_of

    first = {"status": "ready", "summary": "drew it", "details": "on paper", "delivery": "passive", "artifacts": ["a.png"]}
    kept = kept_of(told_by_now(first))
    assert after(kept, "")["text"] == "" and after(whole_of(kept), "") == {"text": "drew it\non paper", "artifacts": ["a.png"], "delivery": "passive"}
    more = together(kept, {"status": "ready", "summary": "and in blue", "artifacts": ["b.png"]})
    assert after(more, "")["text"] == "and in blue"
    assert after(whole_of(more), "it is done") == {
        "text": "drew it\n\nand in blue\non paper\n\nit is done", "artifacts": ["a.png", "b.png"], "delivery": "passive",
    }
    # And once more, that told as well.
    again = kept_of(told_by_now(more))
    assert after(again, "")["text"] == "" and after(whole_of(again), "")["artifacts"] == ["a.png", "b.png"]


def _calls(*names: str) -> set[tuple[str, str, str]]:
    """Where these are called in all that runs in the host's process or beside it: the call, the file, and the function it is in."""
    root, found = Path(nekopower.__file__).parent.parent, set()
    for path in (path for part in ("nekopower", "app", "main_logic", "main_routers", "plugin") for path in (root / part).rglob("*.py")):
        source = path.read_text(encoding="utf-8", errors="replace")
        if not any(name in source for name in names):
            continue
        for function in ast.walk(ast.parse(source)):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found |= {
                    (node.func.attr, path.relative_to(root).as_posix(), function.name) for node in ast.walk(function)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in names
                }
    return found


def test_whatever_is_to_be_said_comes_in_by_one_of_these():
    """Each sees to it that whoever says something is told that it is passed on only where it is, also as the commission is put down as done.

    By how that ends, which it waits for (``_landing_end_written``). A new
    one is to do so as well, and to be named here.
    """
    agents = "nekopower/host/task_agents"
    assert _calls("to_tell_add") == {
        ("to_tell_add", f"{agents}/steering.py", "_put_down"),
        ("to_tell_add", f"{agents}/steering.py", "redirect"),
        # (What the tool that asked has already.)
        ("to_tell_add", f"{agents}/callbacks.py", "_cb_ask_user"),
    }
    assert _calls("_put_down") == {
        ("_put_down", f"{agents}/steering.py", "tell"),
        ("_put_down", f"{agents}/runtime_events.py", "_tell_parent"),
        # (Within that, by itself: it is done again later where it cannot be written.)
        ("_put_down", f"{agents}/runtime_events.py", "put_down"),
        # What the host itself has to say of the worktree: nobody is told that it is passed on.
        ("_put_down", "nekopower/host/tree_work.py", "_say_to"),
        ("_put_down", "nekopower/host/tree_work.py", "_landed_at_the_users_word"),
    }
    # An answer takes the place its question made for it, which is gone once the commission waits no more: in one transaction.
    assert _calls("to_tell_answer") == {("to_tell_answer", f"{agents}/steering.py", "_put_down_answer")}
    assert _calls("to_tell_move") == {
        ("to_tell_move", f"{agents}/steering.py", "_moved_to"),
        # (Its session begun anew by its runtime.)
        ("to_tell_move", f"{agents}/steering.py", "_say_anew"),
    }
    # What was said to an earlier commission, for the one that goes on with it: before that one has a session, let alone an end.
    assert _calls("to_tell_carry") == {("to_tell_carry", f"{agents}/opening.py", "_carry_along")}
    waits = {function for _call, _file, function in _calls("_landing_end_written", "_still_at_work")}
    assert {"tell", "_pass_on", "redirect", "_tell_parent"} <= waits
    # Nor does anything write the table itself.
    root = Path(nekopower.__file__).parent.parent
    writes = {
        path.relative_to(root).as_posix() for part in ("nekopower", "app", "main_logic", "main_routers", "plugin") for path in (root / part).rglob("*.py")
        if re.search(r"(?:INTO|UPDATE|FROM) to_tell\b", path.read_text(encoding="utf-8", errors="replace"))
    }
    assert writes == {"nekopower/host/ledger/untold.py"}


def test_what_waits_is_the_same_thing_yet_as_it_is_put_down_anew():
    """Among what a session had already, each in its place, what wake requests brought too; whoever has one in hand has it still."""
    def row(number: int, text: str, again_of: int | None = None) -> ToTell:
        return ToTell(
            id=number, commission_id="c1", kind="said", text=text, tainted=False, more={}, question_id=None, again_of=again_of,
            event_seq=None, state="waiting", reason="", refused=0, session_id=None, created_at=0.0, settled_at=None,
        )

    index = Untold()
    # (Its session had taken the first by then.)
    index.woken("c1", "woken after one", [7])
    two = index.add(Word.of(row(2, "two")))
    woken = index.woken("c1", "woken after two", [8])
    index.add(Word.of(row(4, "four")))
    again = index.stand_anew("c1", [row(5, "one", 1), row(6, "two", 2), row(7, "three", 3), row(8, "four", 4)])
    assert [word.text for word in again] == ["one", "three"]
    assert [word.text for word in index.of("c1")] == ["one", "woken after one", "two", "three", "woken after two", "four"]
    assert index.holds(two) and (two.id, two.again_of) == (6, 2) and index.holds(woken)
    # Said since, it is behind all of them.
    index.add(Word.of(row(9, "nine")))
    assert [word.text for word in index.of("c1")][-1] == "nine"
    # Nothing else waits: behind all that was taken.
    index.woken("c3", "woken", [9])
    index.stand_anew("c3", [row(5, "one", 1), row(6, "two", 2)])
    assert [word.text for word in index.of("c3")] == ["one", "two", "woken"]
    # Of a commission nothing waited for.
    assert [word.text for word in index.stand_anew("c2", [row(5, "one", 1)])] == ["one"] == [word.text for word in index.of("c2")]


def test_what_was_said_before_stands_apart_from_what_is_said_now():
    from nekopower.host.task_agents.types import said_together

    def word(text: str, *, heard: bool = True, kind: str = "said", **more: Any) -> Word:
        return Word("c1", kind, text, (1, 0), heard=heard, **more)

    # An answer given now, to what this session did not ask.
    late = word("B", heard=False, kind="answer", asked={"question": "Which one?", "details": "A: rebuild it. B: leave it."})
    assert said_together([late]) == "B"
    late.asked_elsewhere = True
    assert said_together(["the work", late]) == "the work\n\nYou asked: Which one?\nA: rebuild it. B: leave it.\nThe user answered: B"
    # Nothing said before: as it always was.
    assert said_together(["the work", word("now", heard=False), "more"]) == "the work\n\nnow\n\nmore"
    colours = {"questions": [
        {"id": "colour", "question": "Which colour?", "options": [{"label": "Red"}, "Blue", 3]}, {"id": "why", "question": "And why?"}, "broken",
    ]}
    said = said_together([
        "the work", word("mail the draft\nto Tom"), word("no, leave it", kind="answer", asked={"question": "Delete the old one?"}),
        word("{\"answers\": []}", kind="answer", asked=colours), word("yes", kind="answer"), word("fix the typo too", heard=False),
    ])
    work, rest = said.split("\n\n", 1)
    (mark,) = set(re.findall(r"^=+ [0-9a-f]{16} =+$", rest, re.M))
    intro, before, now = rest.split(f"{mark}\n" if f"{mark}\n" in rest else mark, 2)
    assert work == "the work" and "said then and not now" in intro and mark.strip("= ") in intro
    # What it cannot tell to be done it neither does again nor leaves unsaid; by no tool's name, which some have not.
    assert "ask the user, or say in your report what you did not do again and why" in " ".join(intro.split())
    assert "ask_user_question" not in intro
    assert now.strip() == "fix the typo too"
    assert before == "".join(f"    {line}\n" for line in [
        "mail the draft", "to Tom", "", "You asked: Delete the old one?", "The user answered: no, leave it", "",
        "You asked: [colour] Which colour? (options: Red; Blue; 3)", "[why] And why?", "The user answered: {\"answers\": []}", "",
        "The user answered something you had asked: yes",
    ])


def test_the_host_never_looks_into_what_a_runtime_has_waiting():
    """What is there is with the session, by the host's own index, and what becomes of it the runtime says (``ended``)."""
    source = "\n".join(path.read_text(encoding="utf-8") for path in Path(untold.__file__).parent.glob("*.py"))
    assert re.findall(r"has_queued\w*|queued_messages|has_pending_input|\.harness\b|runtime\w*\._sessions", source) == []


def test_what_a_session_still_takes_once_it_handed_the_commission_over_is_not_told_to_the_other_one():
    session = _given()
    session.handing_over = ("s2", "worker", "fix the footer", "general", False, False)

    became = what_became_of(session, {"type": "taken", "inputs": 1})

    assert became.taken == []
