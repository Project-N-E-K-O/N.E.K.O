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

"""What is to be said to a task agent, as the ledger keeps it (``to_tell``), and how an earlier ledger is given it."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from nekopower.host.ledger import Ledger, schema


@pytest.fixture
async def ledger(tmp_path):
    opened = Ledger(tmp_path / "ledger.db")
    await opened.open()
    yield opened
    await opened.close()


async def _commission(ledger: Ledger, title: str = "sort the photos", **more: Any) -> Any:
    made, _new = await ledger.create(
        lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", **more
    )
    made, _session = await ledger.give_session(made.id, kind="single", name=title, duty=title)
    return made


def _rows(path: Path, *columns: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT {', '.join(columns)} FROM to_tell ORDER BY id").fetchall()
    finally:
        conn.close()


async def test_a_sentence_is_on_record_with_the_event_that_shows_it_and_leaves_waiting_once(ledger):
    commission = await _commission(ledger)
    first = await ledger.to_tell_add(commission.id, "said", "use blue", noted=("told", {"text": "use blue"}))
    second = await ledger.to_tell_add(commission.id, "child", "the drafts are listed", tainted=True)

    [event] = [item for item in await ledger.events(commission.id) if item.type == "told"]
    assert (first.event_seq, second.event_seq, first.id < second.id) == (event.seq, None, True)
    assert [(item.text, item.tainted, item.state) for item in await ledger.to_tell_waiting(commission.id)] == [
        ("use blue", False, "waiting"), ("the drafts are listed", True, "waiting"),
    ]

    await ledger.to_tell_settle({first.id: ("taken", "", "s1"), second.id: ("acted", "", "s1")})
    # Whatever is said of them afterwards, they stay as they were settled.
    await ledger.to_tell_settle({first.id: ("void", "stopped", None), second.id: ("taken", "", "s2")})

    assert await ledger.to_tell_waiting(commission.id) == []
    # What a task agent handed back is in the conversation of the one that has it: not kept a second time.
    assert _rows(ledger.path, "text", "state", "session_id") == [("use blue", "taken", "s1"), ("", "acted", "s1")]
    with pytest.raises(ValueError):
        await ledger.to_tell_settle({first.id: ("waiting", "", None)})


async def test_what_was_said_goes_with_a_commission_that_is_over_and_stays_with_one_that_is_stuck(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue")

    await ledger.transition(commission.id, "failed", reason="the model cannot be reached")
    assert [item.text for item in await ledger.to_tell_waiting(commission.id)] == ["use blue"]
    await ledger.to_tell_add(commission.id, "said", "go on")
    await ledger.transition(commission.id, "queued", reason="taken up again")
    await ledger.transition(commission.id, "cancelled", reason="the user stopped it")

    assert await ledger.to_tell_waiting(commission.id) == []
    assert {row[0] for row in _rows(ledger.path, "state")} == {"void"}
    # And nothing is taken for one that is over: not the row, nor the event a page would show.
    before = len(await ledger.events(commission.id))
    assert await ledger.to_tell_add(commission.id, "said", "one more", noted=("told", {"text": "one more"})) is None
    assert len(await ledger.events(commission.id)) == before


async def test_what_was_said_waits_through_the_end_of_the_process(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = Ledger(path)
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue")
    await ledger.close()

    again = Ledger(path)
    try:
        assert (await again.get(commission.id)).status == "failed"
        assert [item.text for item in await again.to_tell_waiting(commission.id)] == ["use blue"]
    finally:
        await again.close()


async def test_how_it_ended_says_what_the_user_said_and_it_was_not_told_and_only_the_journal_is_shown_it(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    first = await ledger.to_tell_add(commission.id, "said", "use blue", noted=("told", {"text": "use blue"}))
    second = await ledger.to_tell_add(commission.id, "said", "keep the logo", noted=("told", {"text": "keep the logo"}))
    await ledger.to_tell_add(commission.id, "note", "mind the margins", noted=("told", {"text": "mind the margins", "human": False}))
    await ledger.to_tell_settle({first.id: ("taken", "", commission.session_id)}, {second.id: 1})
    # (In all: written once more, for not knowing whether it was, it counts no further.)
    for _time in range(2):
        await ledger.to_tell_settle({}, {second.id: 2})

    async def ends(status: str) -> Any:
        await ledger.transition(commission.id, status, reason="as it ends")
        # Whatever else reads the events of a commission is handed what it always was.
        assert not any("_untold" in event.payload for event in await ledger.events(commission.id))
        payload = await ledger.run(lambda conn: conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'status' ORDER BY seq DESC", (commission.id,)
        ).fetchone()["payload"])
        return json.loads(payload).get("_untold"), [(row.text, row.refused) for row in await ledger.to_tell_unsaid(commission.id)]

    assert await ledger.to_tell_unsaid(commission.id) == []
    assert await ends("failed") == ([second.event_seq], [("keep the logo", 2)])
    await ledger.transition(commission.id, "queued", reason="taken up again")
    await ledger.transition(commission.id, "working")
    assert await ledger.to_tell_unsaid(commission.id) == []
    assert await ends("done") == ([second.event_seq], [("keep the logo", 2)])


async def test_an_answer_is_shown_by_an_event_written_once_it_is_given(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "report", "question": "Which colour?", "id": "q1"}))
    answer = await ledger.to_tell_answer(commission.id, "q1", "blue")
    assert answer.event_seq is None
    seq = await ledger.to_tell_noted(commission.id, answer.id, "answered", {"text": "blue"})
    assert await ledger.to_tell_noted(commission.id, answer.id, "answered", {"text": "blue"}) == seq
    assert [event.seq for event in await ledger.events(commission.id) if event.type == "answered"] == [seq]
    # By that a page is told that it was not given after all, and a later process that it is shown already.
    assert [row.event_seq for row in await ledger.to_tell_waiting(commission.id)] == [seq]


async def test_what_the_user_stopped_is_not_shown_as_not_said(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue", noted=("told", {"text": "use blue"}))
    await ledger.transition(commission.id, "cancelled", reason="the user stopped it")
    assert await ledger.to_tell_unsaid(commission.id) == []


def test_what_was_said_goes_wherever_the_events_that_show_it_go():
    """It is what the user said, written down a second time: whatever removes the one removes the other, in one statement or the next."""
    sources = {path.name: path.read_text(encoding="utf-8") for path in Path(schema.__file__).parent.glob("*.py")}
    removes = {name: re.findall(r"(?:DELETE FROM|UPDATE) events\b|DELETE FROM commissions\b", source) for name, source in sources.items()}
    # What does is to see to ``to_tell`` as well, and is named here: what the user took back (``_take_back``), and that it had
    # a commission taken up again (``take_back_going_on``, which has the sentence taken back by the former).
    assert {name: found for name, found in removes.items() if found} == {"untold.py": ["UPDATE events"] * 2}


async def test_what_the_user_took_back_is_not_to_be_said_and_what_was_told_is_not_taken_back(ledger):
    commission = await _commission(ledger)
    told, waits = [await ledger.to_tell_add(commission.id, "said", "use blue", noted=("told", {"text": "use blue"})) for _time in range(2)]
    await ledger.to_tell_settle({told.id: ("taken", "", commission.session_id)})
    assert not await ledger.take_back_said(commission.id, told.event_seq)
    assert await ledger.take_back_said(commission.id, waits.event_seq) and not await ledger.take_back_said(commission.id, waits.event_seq)
    assert await ledger.to_tell_waiting(commission.id) == []
    assert _rows(ledger.path, "state", "reason") == [("taken", ""), ("void", "the user took it back")]
    # Nor is it shown as something it was not told.
    await ledger.transition(commission.id, "failed", reason="gone")
    assert await ledger.to_tell_unsaid(commission.id) == []


@pytest.mark.parametrize("taken_too", [False, True], ids=["handed-over", "back-from-a-copy"])
async def test_a_commission_goes_to_another_session_with_what_that_one_is_to_be_told(ledger, taken_too):
    commission = await _commission(ledger)
    was_in = commission.session_id
    await ledger.transition(commission.id, "working")
    says = [("said", "use blue"), ("child", "the drafts are listed"), ("note", "mind the margins"), ("child", "the logo is found"), ("said", "keep the logo")]
    rows = [await ledger.to_tell_add(commission.id, kind, text, tainted=kind == "child") for kind, text in says]
    await ledger.to_tell_settle({rows[0].id: ("taken", "", was_in), rows[1].id: ("taken", "", was_in)}, {rows[4].id: 1})
    other, _new = await ledger.create(lanlan_name="Lan", title="b", dispatch_text="b", source="dispatch", route="task_agent")
    other, _session = await ledger.give_session(other.id, kind="single", name="b", duty="b")

    async def moves(to: str, first: str) -> list[tuple[str, str, bool]]:
        stands = (await ledger.get(commission.id)).session_id
        moved = await ledger.to_tell_move(
            commission.id, to, first, out_of=stands, noted=("moved", {"to": to}), taken_too=taken_too, handed_by=was_in,
        )
        assert [(row.id, row.text) for row in moved] == [(row.id, row.text) for row in await ledger.to_tell_waiting(commission.id)]
        return [(row.kind, row.text, row.tainted) for row in moved]

    left = [("note", "mind the margins", False), ("child", "the logo is found", True), ("said", "keep the logo", False)]
    heard = [("said", "use blue", False)] if taken_too else []
    assert await moves(other.session_id, "it is about the shop") == [("host", "it is about the shop", False), *heard, *left]
    stands = await ledger.get(commission.id)
    assert (stands.session_id, stands.handed_by) == (other.session_id, was_in)
    # How often it was turned away goes with it.
    assert [row.refused for row in await ledger.to_tell_waiting(commission.id)][-2:] == [0, 1]
    # It goes on to the next with nothing in it twice, though each is said there by a second row of its own.
    assert await moves(was_in, "it is about the site") == [
        ("host", "it is about the site", False), ("host", "it is about the shop", False), *heard, *left,
    ]
    # What a task agent of its handed back is in the one row that is to be said, and no more in those it takes the place of.
    assert _rows(ledger.path, "text", "state").count(("the logo is found", "waiting")) == 1
    assert "the logo is found" not in [text for text, state in _rows(ledger.path, "text", "state") if state != "waiting"]
    assert [item.type for item in await ledger.events(commission.id)].count("moved") == 2


# What stands of a sentence as its commission leaves a session (design 02, 10.1), and whether the next is told it: handed
# over to another; and back from a copy.
_STANDS = {
    "waits": (("said", "redirect", "answer", "note", "child", "asked", "host"), "waiting", (True, True)),
    "was turned away": (("said", "child"), "refused", (True, True)),
    "is had by the one it leaves": (("said", "redirect", "answer", "note"), "taken", (False, True)),
    "was acted on there": (("said", "note"), "acted", (False, True)),
    "is had by the one it goes to": (("said", "answer", "note"), "main", (False, False)),
    "was taken back": (("said", "redirect"), "void", (False, False)),
}


@pytest.mark.parametrize("goes", ["handed-over", "back"])
async def test_what_the_next_session_is_told_of_what_was_said_to_a_commission(ledger, goes: str):
    way = ["handed-over", "back"].index(goes)
    commission = await _commission(ledger)
    main = commission.session_id
    copy = (await ledger.create_session(lanlan_name="Lan", kind="fork", forked_from=main, name="a-copy")).id
    await ledger.transition(commission.id, "working")
    await ledger.update(commission.id, session_id=copy)
    told, settled, refused = [], {}, {}
    for stands, (kinds, state, next_is_told) in _STANDS.items():
        for kind in kinds:
            row = await ledger.to_tell_add(commission.id, kind, f"{kind} that {stands}")
            if next_is_told[way]:
                told.append((row.kind, row.text, int(state == "refused")))
            if state == "refused":
                refused[row.id] = 1
            elif state != "waiting":
                settled[row.id] = ("taken" if state == "main" else state, "", {"main": main, "void": None}.get(state, copy))
    await ledger.to_tell_settle(settled, refused)
    moved = await ledger.to_tell_move(
        commission.id, main, "how it stands", out_of=copy, taken_too=goes == "back",
    )
    # What it is told first, and then each in the order it was said.
    assert [(row.kind, row.text, row.refused) for row in moved] == [("host", "how it stands", 0), *told]
    assert [row.id for row in await ledger.to_tell_waiting(commission.id)] == [row.id for row in moved]


@pytest.mark.parametrize("came_to", ["not-known", "nothing"])
async def test_an_answer_a_copy_was_given_goes_back_once_whatever_became_of_the_call(ledger, came_to: str):
    """It is there twice: to be said to the copy should the call come to nothing, and as what the copy was answered."""
    commission = await _commission(ledger)
    main = commission.session_id
    await ledger.transition(commission.id, "working")
    await ledger.update(commission.id, session_id="a-copy")
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "questions", "id": "q1"}))
    answer = await ledger.to_tell_answer(commission.id, "q1", "The user answered: blue")
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "answer", "blue", has_it="a-copy", again_of=answer.id)
    if came_to == "nothing":
        # Said to it after all.
        await ledger.to_tell_settle({answer.id: ("taken", "", "a-copy")})
    moved = await ledger.to_tell_move(commission.id, main, "how it stands", out_of="a-copy", taken_too=True)
    assert [row.text for row in moved] == ["how it stands", "blue"]


async def test_a_session_is_not_told_again_what_it_took_before_there_was_a_copy(ledger):
    """The commission went on in a copy, and comes back: of what was said to it, only the copy's part is new there. Twice, too."""
    commission = await _commission(ledger)
    main = commission.session_id
    await ledger.transition(commission.id, "working")
    before = await ledger.to_tell_add(commission.id, "said", "use blue")
    await ledger.to_tell_settle({before.id: ("taken", "", main)})
    heard = []
    for copy, text in (("a-copy", "keep the logo"), ("another-copy", "mind the margins")):
        await ledger.update(commission.id, session_id=copy)
        there = await ledger.to_tell_add(commission.id, "said", text)
        await ledger.to_tell_settle({there.id: ("taken", "", copy)})
        moved = await ledger.to_tell_move(commission.id, main, f"found in {copy}", out_of=copy, taken_too=True)
        heard.append([row.text for row in moved])
        await ledger.to_tell_settle({row.id: ("taken", "", main) for row in moved})
    assert heard == [["found in a-copy", "keep the logo"], ["found in another-copy", "mind the margins"]]


async def test_a_session_begun_anew_is_told_all_it_had_taken_and_what_waits(ledger):
    commission = await _commission(ledger)
    main = commission.session_id
    await ledger.transition(commission.id, "working")
    rows = [
        await ledger.to_tell_add(commission.id, kind, text)
        for kind, text in (("said", "one"), ("child", "two"), ("note", "three"), ("answer", "four"), ("said", "five"), ("said", "six"))
    ]

    async def anew(session: str = main) -> list[str] | None:
        moved = await ledger.to_tell_move(commission.id, session, None, out_of=session, taken_too=True)
        return None if moved is None else [row.text for row in moved]

    # It had taken nothing: all stands as it is.
    assert await anew() == [] and [row.id for row in await ledger.to_tell_waiting(commission.id)] == [row.id for row in rows]
    taken, acted = ("taken", "", main), ("acted", "", main)
    await ledger.to_tell_settle({rows[0].id: taken, rows[1].id: taken, rows[2].id: taken, rows[4].id: acted, rows[5].id: ("void", "", None)})
    # (Of what a task agent handed back the words are not kept.)
    assert await anew() == ["one", "three", "four", "five"] == [row.text for row in await ledger.to_tell_waiting(commission.id)]
    # Not taken since, it is not there a second time; and taken, it is said once more.
    assert await anew() == []
    await ledger.to_tell_settle({row.id: taken for row in await ledger.to_tell_waiting(commission.id)})
    assert await anew() == ["one", "three", "four", "five"]
    # Those are on record as told before; what waited is not.
    late = await ledger.to_tell_add(commission.id, "said", "seven")
    assert [row.more.get("heard") is True for row in await ledger.to_tell_waiting(commission.id)] == [True] * 4 + [False]
    await ledger.to_tell_settle({(await ledger.to_tell_waiting(commission.id))[0].id: taken})
    assert (await anew())[-1] == "seven"
    assert [(row.text, row.more.get("heard") is True) for row in await ledger.to_tell_waiting(commission.id)][-2:] == [("five", True), ("seven", False)]
    assert late.id not in [row.id for row in await ledger.to_tell_waiting(commission.id)]
    # It is in another session by now.
    assert await anew("another") is None


async def test_what_a_session_was_opened_with_is_not_there_once_it_was_begun_anew(ledger):
    """Of every commission of it; and only of that session. A row from before that was counted is of the first time."""
    one = await _commission(ledger)
    session = one.session_id
    two, _new = await ledger.create(lanlan_name="Lan", title="b", dispatch_text="b", source="dispatch", route="task_agent")
    await ledger.update(two.id, session_id=session)

    async def opened(commission_id: str, begun_anew: int) -> None:
        await ledger.append_event(commission_id, "opened", {"session_id": session, **({"begun_anew": begun_anew} if begun_anew else {})})

    async def there() -> tuple[bool, bool, str | None]:
        return (
            await ledger.opened_in(one.id, session, yet=True) is not None, await ledger.opened_in(two.id, session, yet=True) is not None,
            await ledger.opened_last(session, yet=True),
        )

    await opened(one.id, 0)
    assert await there() == (True, False, one.id)
    await ledger.update_session(session, begun_anew=1)
    assert await there() == (False, False, None)
    # (That it was, once, is known yet.)
    assert await ledger.opened_in(one.id, session) is not None and await ledger.opened_last(session) == one.id
    await opened(two.id, 1)
    assert await there() == (False, True, two.id)
    await opened(one.id, 1)
    assert await there() == (True, True, one.id)


@pytest.mark.parametrize(("question", "asked"), [
    ({"kind": "report", "question": "Which one?", "details": "A: red. B: blue."}, {"question": "Which one?", "details": "A: red. B: blue."}),
    ({"kind": "report", "question": "Which one?", "details": None}, {"question": "Which one?"}),
    ({"kind": "questions", "questions": [{"id": "colour", "question": "Which colour?", "options": [{"label": "Red"}]}], "detail": {"tool": "x"}},
     {"questions": [{"id": "colour", "question": "Which colour?", "options": [{"label": "Red"}]}]}),
])
async def test_what_the_user_was_asked_is_kept_with_what_they_answered(ledger, question, asked):
    """For a session that did not ask it, whatever else is on record with the answer."""
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({**question, "id": "q1"}))
    row = await ledger.to_tell_answer(commission.id, "q1", "red", more={"raw": {"shown": {"resumed": True}}})
    assert row.more == {"asked": asked, "raw": {"shown": {"resumed": True}}}
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_settle({row.id: ("taken", "", commission.session_id)})
    (again,) = await ledger.to_tell_move(commission.id, commission.session_id, None, out_of=commission.session_id, taken_too=True)
    assert (again.text, again.more["asked"], again.more["heard"]) == ("red", asked, True)


@pytest.mark.parametrize("read_outside", [False, True])
async def test_what_a_session_that_read_outside_asked_brings_that_along(ledger, read_outside):
    """With the answer it is said to a session that read nothing: its own words may be what it read."""
    commission = await _commission(ledger)
    session = commission.session_id
    await ledger.transition(commission.id, "working")
    await ledger.update_session(session, space_tainted=int(read_outside))
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "report", "question": "Which one?", "id": "q1"}))
    row = await ledger.to_tell_answer(commission.id, "q1", "red")
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_settle({row.id: ("taken", "", session)})
    await ledger.mark_session_cleared(session)
    (again,) = await ledger.to_tell_move(commission.id, session, None, out_of=session, taken_too=True)
    assert (row.tainted, again.tainted) == (read_outside, read_outside)


async def _said(ledger, commission_id: str, text: str, kind: str = "said") -> int:
    """Something is said to a commission; returns the row that shows it."""
    return (await ledger.to_tell_add(commission_id, kind, text, noted=("told", {"text": text}))).event_seq


@pytest.mark.parametrize("was", ["failed", "blocked"])
async def test_one_taken_up_again_stands_as_before_once_what_it_was_for_is_taken_back(ledger, was):
    """Not where there is more to go on with since; what had waited before set nothing going, and waits on. Any number of times."""
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await _said(ledger, commission.id, "left from before")
    await ledger.transition(commission.id, was, reason="the scales are locked")
    stood = await ledger.get(commission.id)
    for more in (None, ("child", "the drafts are listed"), ("said", "and the small ones"), None):
        go_on = await _said(ledger, commission.id, "try again")
        await ledger.transition(commission.id, "queued", reason="taken up again; waiting for a place", taken_up_for=go_on)
        if more is not None:
            row = await ledger.to_tell_add(commission.id, *more, noted=("told", {"text": more[1]}) if more[0] == "said" else None)
            assert await ledger.take_back_going_on(commission.id, go_on) == (True, None)
            assert (await ledger.get(commission.id)).status == "queued"
            # The last of it, whichever that is.
            go_on = await _said(ledger, commission.id, "try again")
            await ledger.to_tell_settle({row.id: ("void", "", None)})
        # Something is there that is on no record here.
        spare = await _said(ledger, commission.id, "or not")
        assert await ledger.take_back_going_on(commission.id, spare, more=True) == (True, None)
        taken, stands = await ledger.take_back_going_on(commission.id, go_on)
        assert taken is True
        assert (stands.status, stands.status_reason, stands.ended_at) == (was, "the scales are locked", stood.ended_at)
        assert [row.text for row in await ledger.to_tell_waiting(commission.id)] == ["left from before"]
        # As if nobody had said anything: whoever reads how it went comes to its end.
        assert [event.payload["to"] for event in await ledger.events(commission.id) if event.type == "status"] == ["working", was]
        assert await ledger.take_back_going_on(commission.id, go_on) == (False, None)
    # Taken up for something the host has for it to do, it goes on with that, whenever the user said what they take back.
    for before in (True, False):
        host = await ledger.to_tell_add(commission.id, "host", "what it changed clashes: merge it")
        besides = await _said(ledger, commission.id, "try again") if before else None
        await ledger.transition(commission.id, "queued")
        besides = besides or await _said(ledger, commission.id, "try again")
        assert await ledger.take_back_going_on(commission.id, besides) == (True, None)
        assert (await ledger.get(commission.id)).status == "queued"
        await ledger.to_tell_settle({host.id: ("void", "", None)})
        await ledger.transition(commission.id, was, reason="the scales are locked")


async def test_the_one_thing_it_has_to_go_on_with_is_not_taken_back_where_it_had_not_ended_before(ledger):
    """It had rested, say, its session closed: there is no end for it to stand at again. Nothing is written."""
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    go_on = await _said(ledger, commission.id, "try again")
    await ledger.transition(commission.id, "queued", taken_up_for=go_on)
    events = [event.type for event in await ledger.events(commission.id)]
    assert await ledger.take_back_going_on(commission.id, go_on) == (None, None)
    assert [event.type for event in await ledger.events(commission.id)] == events
    assert [row.text for row in await ledger.to_tell_waiting(commission.id)] == ["try again"]


async def test_when_the_user_said_something_is_when_they_did(ledger, monkeypatch):
    """Not when they were asked, nor when it went to another session."""
    now = [100.0]
    monkeypatch.setattr(ledger, "_clock", lambda: now[0])
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "report", "question": "Which colour?", "id": "q1"}))
    now[0] = 200.0
    await ledger.to_tell_answer(commission.id, "q1", "blue")
    now[0] = 300.0
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_move(commission.id, "the-other", "it is about the shop", out_of=commission.session_id)
    now[0] = 400.0
    await ledger.transition(commission.id, "failed", reason="gone")
    assert [(row.text, row.created_at) for row in await ledger.to_tell_unsaid(commission.id)] == [("blue", 200.0)]


async def test_a_commission_that_is_over_or_was_moved_already_is_not_moved(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue")
    was_in, before = commission.session_id, len(await ledger.events(commission.id))
    # Somebody who looked before it was moved comes by after that.
    assert await ledger.to_tell_move(commission.id, "the-other", "it is about the shop", out_of="a-copy", noted=("moved", {})) is None
    assert ((await ledger.get(commission.id)).session_id, len(await ledger.events(commission.id))) == (was_in, before)
    await ledger.transition(commission.id, "cancelled", reason="the user stopped it")
    assert await ledger.to_tell_move(commission.id, "the-other", "it is about the shop", out_of=was_in) is None
    assert _rows(ledger.path, "text", "state") == [("use blue", "void")]
    assert (await ledger.get(commission.id)).session_id == was_in


async def _ledger_of_24(path: Path) -> dict[str, Any]:
    """Leave a ledger as version 24 kept it, with commissions something was said to; returns them by name.

    Version 25 adds one table and changes no other: without that table it is a ledger of 24.
    """
    ledger = Ledger(path)
    made: dict[str, Any] = {}
    # (Its session was given its work.)
    stuck = made["stuck"] = await _commission(ledger, "stuck")
    await ledger.append_event(stuck.id, "opened", {"session_id": stuck.session_id})
    await ledger.append_event(stuck.id, "told", {"text": "use blue"})
    await ledger.append_event(stuck.id, "told", {"text": "the build is stale", "human": False})
    await ledger.append_event(stuck.id, "answered", {"text": "the second one"})
    await ledger.append_event(stuck.id, "told", {"text": "  "})
    await ledger.append_event(stuck.id, "ended", {"reason": "error"})
    # Said once that was over: nothing took it.
    await ledger.append_event(stuck.id, "told", {"text": "the key is in the vault"})
    await ledger.transition(stuck.id, "blocked", reason="it needs a key")
    # Never had a place: its session heard nothing.
    waiting = made["waiting"] = await _commission(ledger, "waiting")
    await ledger.append_event(waiting.id, "told", {"text": "in the attic folder", "queued": True})
    # Opened in a copy of its session, and moved to the session itself since.
    moved = made["moved"] = await _commission(ledger, "moved")
    await ledger.append_event(moved.id, "opened", {"session_id": "the-copy"})
    await ledger.append_event(moved.id, "told", {"text": "keep the logo"})
    await ledger.append_event(moved.id, "ended", {"reason": "error"})
    await ledger.transition(moved.id, "failed", reason="out of quota")
    # Stands at a question it put to the user.
    asking = made["asking"] = await _commission(ledger, "asking")
    await ledger.append_event(asking.id, "opened", {"session_id": asking.session_id})
    await ledger.transition(asking.id, "working")
    await ledger.transition(asking.id, "waiting_user", pending_question=json.dumps({"kind": "report", "question": "Which colour?", "id": "q1"}))
    over = made["over"] = await _commission(ledger, "over")
    await ledger.append_event(over.id, "told", {"text": "thanks"})
    await ledger.transition(over.id, "working")
    await ledger.transition(over.id, "done")
    await ledger.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE to_tell")
    conn.execute("PRAGMA user_version=24")
    conn.commit()
    conn.close()
    return made


_FILLED = [
    ("stuck", "said", "use blue", "taken"),
    ("stuck", "note", "the build is stale", "taken"),
    ("stuck", "answer", "the second one", "taken"),
    ("stuck", "said", "the key is in the vault", "waiting"),
    ("waiting", "said", "in the attic folder", "waiting"),
    ("moved", "said", "keep the logo", "waiting"),
]


def _filled(path: Path, made: dict[str, Any]) -> list[tuple[Any, ...]]:
    names = {item.id: name for name, item in made.items()}
    found = [(names[row[0]], *row[1:]) for row in _rows(path, "commission_id", "kind", "text", "state")]
    order = list(made)
    return sorted(found, key=lambda row: order.index(row[0]))


async def test_what_was_said_in_an_earlier_ledger_is_given_its_rows(tmp_path):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)

    ledger = Ledger(path)
    await ledger.open()
    try:
        assert _filled(path, made) == _FILLED
        # Where it was taken is on record too, and which event showed it.
        [(session_id, seq)] = [
            row[1:] for row in _rows(path, "text", "session_id", "event_seq") if row[0] == "the second one"
        ]
        [answered] = [item.seq for item in await ledger.events(made["stuck"].id) if item.type == "answered"]
        assert (session_id, seq) == (made["stuck"].session_id, answered)
        # One that was queued as that build ended is failed by this one, and is told it once it is taken up again.
        assert (await ledger.get(made["waiting"].id)).status == "failed"
        assert [item.text for item in await ledger.to_tell_waiting(made["waiting"].id)] == ["in the attic folder"]
        # So is one that stood at a question as that build ended: nothing is left that an answer would go to, and
        # what the user says to it is told it as it is taken up again.
        assert (await ledger.get(made["asking"].id)).status == "failed"
        assert await ledger.to_tell_waiting(made["asking"].id) == []
        assert await ledger.to_tell_add(made["asking"].id, "said", "green") is not None
        assert [item.text for item in await ledger.to_tell_waiting(made["asking"].id)] == ["green"]
        await ledger.to_tell_settle({(await ledger.to_tell_waiting(made["asking"].id))[0].id: ("void", "", None)})
    finally:
        await ledger.close()

    # Opened again, nothing is given a second time.
    again = Ledger(path)
    await again.open()
    await again.close()
    assert _filled(path, made) == [*_FILLED, ("asking", "said", "green", "void")]


async def test_an_upgrade_that_is_cut_off_is_made_again(tmp_path, monkeypatch):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)
    write, written = Ledger._to_tell, []

    def cut_off(self: Any, *args: Any, **values: Any) -> Any:
        if len(written) == 2:
            raise OSError("the disk is full")
        written.append(1)
        return write(self, *args, **values)

    with monkeypatch.context() as patched:
        patched.setattr(Ledger, "_to_tell", cut_off)
        with pytest.raises(OSError):
            await Ledger(path).open()
    conn = sqlite3.connect(path)
    try:
        # None of it is there, and it is an earlier ledger yet.
        assert conn.execute("SELECT COUNT(*) FROM to_tell").fetchone()[0] == 0
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 24
    finally:
        conn.close()

    ledger = Ledger(path)
    await ledger.open()
    await ledger.close()
    assert _filled(path, made) == _FILLED


async def test_a_ledger_that_went_back_to_the_earlier_build_is_given_what_was_said_there(tmp_path):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)
    ledger = Ledger(path)
    await ledger.open()
    await ledger.to_tell_add(made["stuck"].id, "said", "one more thing", noted=("told", {"text": "one more thing"}))
    await ledger.close()

    # The earlier build knows nothing of the table, leaves it as it is and writes its own version.
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version=24")
    for seq, kind, text in ((90, "told", "said to the earlier build"), (91, "ended", ""), (92, "told", "and after that")):
        conn.execute(
            "INSERT INTO events (commission_id, seq, ts, type, payload) VALUES (?, ?, 5.0, ?, ?)",
            (made["stuck"].id, seq, kind, json.dumps({"text": text})),
        )
    conn.execute("UPDATE commissions SET status = 'done' WHERE id = ?", (made["waiting"].id,))
    conn.commit()
    conn.close()

    again = Ledger(path)
    await again.open()
    await again.close()
    assert _filled(path, made) == [
        *_FILLED[:4],
        # That build was not told of it: it waits yet.
        ("stuck", "said", "one more thing", "waiting"),
        ("stuck", "said", "said to the earlier build", "taken"),
        ("stuck", "said", "and after that", "waiting"),
        # Over by then.
        ("waiting", "said", "in the attic folder", "void"),
        _FILLED[5],
    ]
