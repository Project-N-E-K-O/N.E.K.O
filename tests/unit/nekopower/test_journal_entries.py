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

"""What rows of the ledger come to as entries of a journal (``nekopower.host.journal.entries``), without a host.

docs/design/nekopower-agency/03-session-journal-and-stream.md section 13, rows made
into entries, and calls paired and bounded; and the lengths a page counts
(``journal.text``) and the kinds of calls (``journal.kinds``).
"""

from __future__ import annotations

import asyncio
import errno
import os
import threading
from pathlib import Path
from typing import Any

from nekopower.host.journal import kinds
from nekopower.host.journal.entries import Child, Facts, Row, normalize, reports_as_replies
from nekopower.host.journal.text import head, tail, units

CID = "c0ffee0000000001"


def _facts(**more: Any) -> Facts:
    values: dict[str, Any] = {"id": CID, "source": "dispatch", "dispatch_text": "tidy the notes", "status": "working"}
    values.update(more)
    return Facts(**values)


def _rows(*items: tuple[str, dict[str, Any]], start: int = 100) -> list[Row]:
    return [Row(start + at, at + 1, 1000.0 + at, kind, payload) for at, (kind, payload) in enumerate(items)]


def _by_type(made: Any, kind: str) -> list[dict[str, Any]]:
    return [entry for entry in made.entries if entry["type"] == kind]


def test_lengths_are_counted_as_a_page_counts_them():
    assert units("ab") == 2
    assert units("猫") == 1
    # Outside the basic plane: two, as JavaScript's length says.
    assert units("🐱") == 2 and len("🐱") == 1
    assert head("a🐱b", 2) == "a"  # never half of a pair
    assert head("a🐱b", 3) == "a🐱"
    assert tail("a🐱b", 2) == "b"
    assert tail("a🐱b", 3) == "🐱b"


def test_tools_go_by_kind_and_not_by_name():
    assert kinds.tool_kind("bash") == "shell"
    assert kinds.tool_kind("glob") == "search"
    assert kinds.tool_kind("something_new") == "other"
    assert kinds.tool_kind("anything", "edit") == "edit"
    assert kinds.tool_kind("anything", "not a kind") == "other"
    assert kinds.tool_kind("browser_click") == "plugin"
    assert kinds.subject_of("shell", {"command": "python wind.py"}) == "python wind.py"
    assert kinds.subject_of("read", {"file_path": "notes/a.md"}) == "notes/a.md"
    assert kinds.subject_of("edit", {"path": "x"}, title="Edit the header") == "Edit the header"


def test_what_a_commission_was_given_is_there_while_it_waits_and_is_the_same_entry_in_the_turn_it_begins():
    waits = _rows(("created", {}), ("queued", {"ahead": 1}), ("told", {"text": "the kitchen first", "queued": True}))
    facts = _facts(source="console", user_text="weigh them", status="queued")
    given, more = _by_type(normalize(facts, waits), "brief")
    assert (given["text"], given["given"], given["turn"], given["cursor"]) == ("weigh them", True, None, waits[0].rowid)
    # As new as anything of it: a page that is told of a later row only has it as well.
    assert given["rev"] == waits[-1].rowid
    assert (more["text"], more["turn"], "given" in more) == ("the kitchen first", None, False)
    begun = normalize(_facts(source="console", user_text="weigh them"), [*waits, Row(200, 9, 2000.0, "turn_start", {})])
    assert [(entry["id"], entry["turn"]) for entry in _by_type(begun, "brief")] == [(given["id"], begun.outlines[0]["turn"]), (more["id"], begun.outlines[0]["turn"])]
    # Both with when they were said, not with when work on them began.
    assert [entry["at"] for entry in _by_type(begun, "brief")] == [waits[0].ts, waits[2].ts]
    # Where it is not on record that it was filed, nothing is known of when it was said.
    (alone,) = _by_type(normalize(_facts(source="console", user_text="weigh them"), [Row(200, 9, 2000.0, "turn_start", {})]), "brief")
    assert alone["at"] == 2000.0
    # Of one that is over without a turn (from before those were written), nothing is made up.
    assert not _by_type(normalize(_facts(status="done"), waits[:1]), "brief")


def test_a_report_is_what_it_said_where_it_said_nothing_itself_after_it():
    say = ("text", {"text": "I look at the three files."})
    look = ("tool_start", {"tool_call_id": "a", "tool_name": "read", "args": {"file_path": "a.csv"}})
    done = ("text", {"text": "I am through."})
    answer = ("text", {"text": "It is silk."})
    calls = ("tool_start", {"tool_call_id": "r", "tool_name": "report", "args": {"status": "ready"}})
    ready = ("report", {"status": "ready", "summary": "silk (48)"})
    over = ("ended", {"reason": "completed"})

    def told(*rows: tuple[str, dict[str, Any]]) -> list[str]:
        made = normalize(_facts(), _rows(("turn_start", {}), *rows))
        replies = reports_as_replies(made.entries)
        assert made.outlines[0]["has_reply"] is (bool(replies) or bool(_by_type(made, "reply")))
        return [entry["text"] for entry in made.entries if entry["id"] in replies.values()]

    # Whatever it said before: what it is about to do, that it is through, right before it reports; or nothing.
    for before in ((look,), (say, look), (say, look, done), (done,), (look, answer)):
        assert told(*before, calls, ready, over) == ["silk (48)"], before
    # But the same word for word, but for the blanks around it, right before that; not so where it said something else since.
    same = ("text", {"text": "\n silk (48) \n"})
    assert told(look, same, calls, ready, over) == []
    assert told(same, look, calls, ready, over) == []
    assert told(same, look, done, calls, ready, over) == ["silk (48)"]
    # It said it itself after it reported, whatever it did then.
    assert told(say, look, calls, ready, answer, over) == []
    assert told(look, calls, ready, answer, ("plan", {"steps": []}), over) == []
    # What it reported last, where it reported twice; the one before that it may have said itself.
    assert told(look, calls, ready, calls, ("report", {"status": "blocked", "summary": "no, stuck"}), over) == ["no, stuck"]
    assert told(look, calls, ready, answer, calls, ("report", {"status": "ready", "summary": "linen (50)"}), over) == ["linen (50)"]
    # A question it puts to the user is what it said as well; how far it got, said along the way, is not.
    assert told(say, look, ("report", {"status": "waiting", "summary": "Which list?"}), ("asked", {"question_id": "q", "kind": "report"}), over) == ["Which list?"]
    assert told(say, look, ("report", {"status": "progress", "summary": "two of three read"}), over) == []
    # Until the turn is over it may still say it itself.
    assert told(say, look, calls, ready) == []


def test_a_report_is_no_reply_while_its_run_is_at_work_though_the_commission_is_over():
    """As the agents of other makers are read: done as they report, they say it once more, and only then their run ends."""
    rows = _rows(
        ("turn_start", {}), ("text", {"text": "I look at the three files."}), ("tool_start", {"tool_call_id": "a", "tool_name": "read"}),
        ("report", {"status": "ready", "summary": "silk (48)"}), ("status", {"from": "working", "to": "done"}),
        ("text", {"text": "It is silk."}), ("ended", {"reason": "completed"}),
    )

    def read(upto: int, here: bool = True) -> tuple[Any, bool, list[str], bool]:
        made = normalize(_facts(status="done", here=here), rows[:upto])
        (turn,), (outline,) = _by_type(made, "turn"), made.outlines
        assert turn.get("running") == outline.get("running")
        replies = reports_as_replies(made.entries)
        return turn["end"], turn.get("running", False), [entry["text"] for entry in made.entries if entry["id"] in replies.values()], outline["has_reply"]

    assert read(4) == (None, False, [], True)
    assert read(5) == ("done", True, [], True)
    assert read(6) == ("done", True, [], True)
    assert read(7) == ("done", False, [], True)
    # Where it says nothing more, the report is it as its run ends; a page that has the turn is told of that.
    silent = [*rows[:5], rows[6]]
    made = normalize(_facts(status="done", here=True), silent)
    assert list(reports_as_replies(made.entries).values()) == [_by_type(made, "report")[0]["id"]]
    assert _by_type(made, "turn")[0]["rev"] == rows[6].rowid and "running" not in _by_type(made, "turn")[0]
    # The host went away before the run ended: nothing more comes of it, and what it reported is not lost.
    assert read(5, here=False) == ("done", False, ["silk (48)"], True)


def test_why_a_turn_ended_has_a_code_where_the_host_puts_it_down_in_a_sentence_of_its_own():
    from nekopower.host.ledger import HOST_ENDED_REASON, HOST_SHUT_DOWN_REASON
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    def why(*rows: tuple[str, dict[str, Any]]) -> tuple[Any, ...]:
        (turn,) = _by_type(normalize(_facts(status="failed"), _rows(("turn_start", {}), *rows)), "turn")
        return turn["end"], turn.get("reason"), turn.get("code")

    gone = ("status", {"from": "working", "to": "failed", "reason": PROCESS_EXITED_ERROR})
    assert why(("ended", {"reason": "error", "error": PROCESS_EXITED_ERROR})) == ("failed", PROCESS_EXITED_ERROR, "process_exited")
    assert why(gone, ("ended", {"reason": "error", "error": PROCESS_EXITED_ERROR})) == ("failed", PROCESS_EXITED_ERROR, "process_exited")
    # Put down once its run was over.
    assert why(("ended", {"reason": "completed"}), gone) == ("failed", PROCESS_EXITED_ERROR, "process_exited")
    assert why(("status", {"from": "working", "to": "failed", "reason": HOST_ENDED_REASON})) == ("failed", HOST_ENDED_REASON, "host_ended")
    # Closed as it should be, whichever is on record first: that, or that the run was let go of.
    closed = ("status", {"from": "working", "to": "failed", "reason": HOST_SHUT_DOWN_REASON})
    for rows in ((closed,), (closed, ("ended", {"reason": "closed"})), (("ended", {"reason": "completed"}), closed)):
        assert why(*rows) == ("failed", HOST_SHUT_DOWN_REASON, "host_ended"), rows
    # Whatever else it says is said as it is; a code goes with the reason it is of, and no other.
    assert why(("ended", {"reason": "error", "error": "no such model"})) == ("failed", "no such model", None)
    ended = ("ended", {"reason": "error", "error": PROCESS_EXITED_ERROR})
    assert why(ended, ("runtime_unavailable", {"reason": "sign in", "code": "account_needs_login", "at_work": True})) == ("blocked", "sign in", "account_needs_login")
    assert why(ended, ("runtime_unavailable", {"reason": "not there", "at_work": True})) == ("blocked", "not there", None)


def test_what_the_user_took_back_before_it_began_leaves_nothing_in_the_journal():
    rows = _rows(
        ("created", {}), ("queued", {"ahead": 1}), ("told", {"text": "the kitchen first", "queued": True}),
        ("status", {"from": "queued", "to": "cancelled", "reason": "stopped"}), ("taken_back", {"all": True}),
        # Whatever comes of the stop after that is not told either.
        ("ended", {"reason": "error", "error": "closed"}),
    )
    stopped = normalize(_facts(status="cancelled"), rows[:-2])
    assert [entry["end"] for entry in _by_type(stopped, "turn")] == ["stopped"]
    assert normalize(_facts(status="cancelled"), rows).entries == []
    # Begun by then, it is one that was stopped.
    at_work = _rows(("created", {}), ("turn_start", {}), ("status", {"from": "working", "to": "cancelled"}), ("taken_back", {"all": True}), ("ended", {"reason": "closed"}))
    assert [entry["end"] for entry in _by_type(normalize(_facts(status="cancelled"), at_work), "turn")] == ["stopped"]


def test_what_a_commission_handed_over_is_with_its_last_report_from_when_it_ended():
    made_then = [{"filename": "map.png", "mime": "image/png", "size_bytes": 2048, "sha256": "ab" * 32}, {"filename": None, "mime": None}]
    rows = _rows(
        ("turn_start", {}), ("report", {"status": "ready", "summary": "first"}), ("report", {"status": "ready", "summary": "drawn"}),
        ("report", {"status": "progress", "summary": "tidying up"}), ("ended", {"reason": "done"}), ("status", {"from": "working", "to": "done", "_made": made_then}),
    )
    made = normalize(_facts(status="done"), rows)
    first, last, progress = _by_type(made, "report")
    assert (first["artifacts"], progress["artifacts"]) == ([], [])
    assert last["artifacts"] == [
        {"id": "a0-" + "ab" * 8, "name": "map.png", "mime": "image/png", "bytes": 2048},
        {"id": "a1-item", "name": "image", "mime": "", "bytes": 0},
    ]
    # On record as it ended: a page that has the report from before is told of it anew.
    assert last["rev"] == rows[-1].rowid > progress["rev"]
    # Not while it is still at work, nor where there is no report to show it with.
    assert _by_type(normalize(_facts(), rows[:-1]), "report")[1]["artifacts"] == []
    assert _by_type(normalize(_facts(status="done"), [rows[0], *rows[4:]]), "report") == []


def test_what_was_handed_over_stays_with_the_end_it_came_with():
    drawn = [{"filename": "map.png", "mime": "image/png", "size_bytes": 2048, "sha256": "ab" * 32}]
    rows = _rows(
        ("turn_start", {}), ("report", {"status": "blocked", "summary": "stuck"}), ("ended", {"reason": "blocked"}),
        ("status", {"from": "working", "to": "blocked", "_made": drawn}),
        ("told", {"text": "go on", "resumed": True}), ("status", {"from": "blocked", "to": "working"}), ("turn_start", {}),
        ("report", {"status": "ready", "summary": "done"}), ("ended", {"reason": "done"}), ("status", {"from": "working", "to": "done"}),
    )
    for upto in (4, 8, 10):
        first, *second = _by_type(normalize(_facts(status="done"), rows[:upto]), "report")
        assert ([item["name"] for item in first["artifacts"]], first["rev"]) == (["map.png"], rows[3].rowid)
        assert [entry["artifacts"] for entry in second] == ([] if upto == 4 else [[]])
    # Nor is it told of a report from before that end, where there is none of this one.
    again = [*rows[:7], *_rows(("ended", {"reason": "done"}), ("status", {"from": "working", "to": "done", "_made": [*drawn, *drawn]}), start=107)]
    assert [len(entry["artifacts"]) for entry in _by_type(normalize(_facts(status="done"), again), "report")] == [1]


def test_a_request_for_approval_is_said_by_its_command_alone():
    view = kinds.ask_view(
        {"id": "q1", "kind": "permission", "category": "run_command", "detail": {"command": "rm -r old/", "cwd": "D:/x"}}
    )
    assert view == {"kind": "permission", "tool_kind": "shell", "summary": "rm -r old/", "question_id": "q1"}
    asked = kinds.ask_view({"id": "q2", "kind": "questions", "questions": [{"question": "Which one?"}]})
    assert asked["summary"] == "Which one?" and asked["tool_kind"] is None


def test_a_run_comes_to_a_turn_with_what_was_said_thought_and_done_in_it():
    rows = _rows(
        ("created", {"source": "dispatch"}),
        ("status", {"from": "queued", "to": "working"}),
        ("turn_start", {}),
        ("opened", {"session_id": "s"}),
        ("thinking", {}),
        ("thinking_end", {"of": 5, "text": "first look", "size": 10, "full": False}),
        ("reply_start", {}),
        ("text", {"text": "Hello "}),
        ("text", {"text": "there."}),
        ("usage", {"input": 100, "output": 10, "total_tokens": 110}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "ls"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "one\n", "offset": 0}),
        ("tool_end", {"tool_call_id": "a", "tool_name": "bash", "is_error": False, "text": "one\ntwo\n", "exit_code": 0}),
        ("tool_start", {"tool_call_id": "r", "tool_name": "report", "args": {"status": "ready"}}),
        ("report", {"status": "ready", "summary": "done it"}),
        ("status", {"from": "working", "to": "done"}),
        ("tool_end", {"tool_call_id": "r", "tool_name": "report", "is_error": False, "text": "ok"}),
        ("ended", {"reason": "completed"}),
    )
    made = normalize(_facts(status="done"), rows)
    assert [entry["type"] for entry in made.entries] == ["turn", "brief", "thinking", "reply", "tool", "report"]
    turn = made.entries[0]
    assert turn["id"] == f"{CID}/3" and turn["end"] == "done" and turn["rev"] == rows[-1].rowid
    assert turn["usage"] == {"requests": 1, "tokens": 110}
    # The turn begins no later than what it was told.
    brief = made.entries[1]
    assert brief["cursor"] >= turn["cursor"] and brief["turn"] == turn["id"]
    assert (brief["from"], brief["human"], brief["text"]) == ("character", False, "tidy the notes")
    thought = made.entries[2]
    assert (thought["text"], thought["full"], thought["rev"]) == ("first look", None, rows[5].rowid)
    reply = made.entries[3]
    assert reply["id"] == f"{CID}:7" and reply["text"] == "Hello there." and reply["rev"] == rows[8].rowid
    tool = made.entries[4]
    assert (tool["tool_kind"], tool["state"], tool["subject"], tool["exit_code"]) == ("shell", "ok", "ls", 0)
    assert tool["result"] == "one\ntwo\n" and tool["rev"] == rows[12].rowid
    # The report is told by its entry, not by the call that made it.
    assert made.entries[5]["status"] == "done"
    outline = made.outlines[0]
    assert outline["kinds"] == {"thinking": 1, "shell": 1} and outline["has_reply"] and outline["rev"] == turn["rev"]
    assert made.rev == turn["rev"]


def test_that_it_tries_again_is_an_entry_of_its_own_between_what_came_before_and_after():
    rows = _rows(
        ("turn_start", {}),
        ("retrying", {}),
        ("reply_start", {}),
        ("text", {"text": "Half a sen"}),
        ("retrying", {}),
        ("text", {"text": "A whole one."}),
        ("ended", {"reason": "completed"}),
    )
    made = normalize(_facts(), rows)
    assert [entry["type"] for entry in made.entries] == ["turn", "brief", "retrying", "reply", "retrying", "reply"]
    first = _by_type(made, "retrying")[0]
    # What stands of it is when, and in which turn: a page has the words.
    assert first == {
        "type": "retrying", "id": f"{CID}:2", "cursor": rows[1].rowid, "rev": rows[1].rowid, "at": rows[1].ts, "turn": f"{CID}/1", "commission": CID,
    }
    # No step of the work.
    assert made.outlines[0]["steps"] == 0 and made.outlines[0]["kinds"] == {}


def test_what_the_user_said_and_it_was_not_told_as_it_ended_is_marked_until_it_goes_on():
    started = [("turn_start", {}), ("told", {"text": "make it blue"}), ("told", {"text": "keep the logo"})]
    failed = [("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [3]}), ("ended", {"reason": "error"})]
    goes_on = [("status", {"from": "failed", "to": "queued", "reason": "again"}), ("status", {"from": "queued", "to": "working", "reason": "taken up"})]

    def said(made: Any) -> list[tuple[str, bool, int]]:
        return [(entry["text"], entry.get("unsaid", False), entry["rev"]) for entry in _by_type(made, "brief")[1:]]

    rows = _rows(*started, *failed, *goes_on)
    stuck = normalize(_facts(), rows[:5])
    # (As new as the row that says so: a page that looks on is told.)
    assert said(stuck) == [("make it blue", False, rows[1].rowid), ("keep the logo", True, rows[3].rowid)]
    assert _by_type(stuck, "turn")[0]["end"] == "failed"
    again = normalize(_facts(), rows)
    assert said(again) == [("make it blue", False, rows[1].rowid), ("keep the logo", False, rows[5].rowid)]
    # What it was redirected with is shown only from the turn it begins.
    redirected = normalize(_facts(), _rows(
        ("turn_start", {}), ("redirected", {"text": "write a summary"}),
        ("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [2]}), ("ended", {"reason": "error"}),
    ))
    assert [(text, unsaid) for text, unsaid, _rev in said(redirected)] == [("write a summary", True)]
    # An answer is shown with what it answers, and so is that it was not told.
    asked = [
        ("turn_start", {}), ("status", {"from": "working", "to": "waiting_user", "reason": "asks"}),
        ("asked", {"question_id": "q1", "kind": "report", "summary": "Which colour?"}),
        ("status", {"from": "waiting_user", "to": "queued", "reason": "answered"}), ("answered", {"text": "blue", "resumed": True}),
        ("status", {"from": "queued", "to": "failed", "reason": "gone", "_untold": [5]}),
    ]
    rows = _rows(*asked, ("status", {"from": "failed", "to": "queued", "reason": "again"}))
    assert [(ask["answer"], ask.get("unsaid")) for ask in _by_type(normalize(_facts(), rows[:6]), "ask")] == [("blue", True)]
    assert [(ask["answer"], ask.get("unsaid")) for ask in _by_type(normalize(_facts(), rows), "ask")] == [("blue", None)]
    # Given to the tool that asked, which came to nothing with it: it is the answer it was, and no second thing the user said.
    given = [
        *asked[:3], ("tool_answered", {"text": "blue", "choice": ""}), ("status", {"from": "waiting_user", "to": "working", "reason": "answered"}),
        ("answered", {"text": "blue", "resumed": True, "_question": "q1"}), ("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [6]}),
    ]
    made = normalize(_facts(), _rows(*given))
    assert [(ask["answer"], ask.get("unsaid")) for ask in _by_type(made, "ask")] == [("blue", True)] and said(made) == []
    # So it is where the next was asked by then, which waits on for an answer of its own.
    late = [
        *given[:5], ("status", {"from": "working", "to": "waiting_user", "reason": "asks"}),
        ("asked", {"question_id": "q2", "kind": "report", "summary": "Which font?"}),
        ("answered", {"text": "blue", "resumed": True, "_question": "q1"}),
    ]
    for ends, stands, state in (("failed", {"_untold": [8]}, "withdrawn"), ("working", {}, "answered")):
        made = normalize(_facts(), _rows(*late, ("status", {"from": "waiting_user", "to": ends, "reason": "so", **stands})))
        assert [(ask.get("answer"), ask.get("unsaid"), ask["state"]) for ask in _by_type(made, "ask")] == [
            ("blue", True if stands else None, "answered"), (None, None, state),
        ]
        assert said(made) == []
    # Done, nobody is told it any more.
    done = normalize(_facts(), _rows(*started, ("status", {"from": "working", "to": "done", "reason": "ok", "_untold": [2, 3]}), ("ended", {"reason": "completed"})))
    assert [unsaid for _text, unsaid, _rev in said(done)] == [True, True]


def test_what_nobody_is_told_after_all_is_shown_as_that_whatever_the_commission_becomes():
    rows = _rows(
        ("turn_start", {}), ("told", {"text": "one", "_waits": True}), ("status", {"from": "working", "to": "waiting_user", "reason": "asks"}),
        ("asked", {"question_id": "q1", "kind": "report", "summary": "Which colour?"}), ("status", {"from": "waiting_user", "to": "queued", "reason": "answered"}),
        ("answered", {"text": "blue", "resumed": True}), ("told", {"text": "two", "_waits": True}),
        ("waits_no_more", {"of": [2], "void": True}), ("waits_no_more", {"of": [6], "void": True}),
        ("status", {"from": "queued", "to": "failed", "reason": "gone", "_untold": [7]}), ("status", {"from": "failed", "to": "queued", "reason": "again"}),
    )

    def shown(upto: int) -> dict[str, tuple[Any, Any, int]]:
        made = normalize(_facts(), rows[:upto])
        return {entry.get("answer") or entry["text"]: (entry.get("unheard"), entry.get("unsaid"), entry["rev"]) for kind in ("brief", "ask") for entry in _by_type(made, kind)}

    # As new as the row that says so, and each by itself.
    assert shown(8)["one"] == (None, True, rows[7].rowid) and shown(8)["blue"][1] is None and shown(8)["two"][:2] == (True, None)
    assert shown(9)["blue"][1:] == (True, rows[8].rowid)
    assert [shown(10)[text][1] for text in ("one", "blue", "two")] == [True, True, True]
    # Taken up again, what waited is about to be heard; what was given up is not.
    assert [shown(11)[text][:2] for text in ("one", "blue", "two")] == [(None, True), (None, True), (True, None)]


def test_what_the_user_said_is_shown_as_not_heard_until_it_is_on_record_that_it_waits_no_more():
    said = [("told", {"text": text, "_waits": True}) for text in ("make it blue", "keep the logo", "mind the margins")]

    def shown(made: Any) -> list[tuple[str, bool, int]]:
        return [(entry["text"], entry.get("unheard", False), entry["rev"]) for entry in _by_type(made, "brief")[1:]]

    rows = _rows(("turn_start", {}), *said, ("waits_no_more", {"of": [2, 4]}), ("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [3]}))
    at_work = normalize(_facts(), rows[:4])
    assert shown(at_work) == [(text, True, row.rowid) for text, row in zip(("make it blue", "keep the logo", "mind the margins"), rows[1:4], strict=True)]
    # As new as the row that says so: a page that looks on is told.
    heard = normalize(_facts(), rows[:5])
    assert shown(heard) == [("make it blue", False, rows[4].rowid), ("keep the logo", True, rows[2].rowid), ("mind the margins", False, rows[4].rowid)]
    # Over, or stuck, nobody is about to hear the rest: that it was not said is told by another mark.
    over = normalize(_facts(), rows)
    assert [(text, unheard) for text, unheard, _rev in shown(over)] == [(text, False) for text in ("make it blue", "keep the logo", "mind the margins")]
    assert [entry["text"] for entry in _by_type(over, "brief") if entry.get("unsaid")] == ["keep the logo"]
    # Taken up again it is about to be heard, and is to be had back; not what the agent was handed, whatever came of that.
    goes_on = ("status", {"from": "failed", "to": "queued", "reason": "again"})
    again = normalize(_facts(), _rows(("turn_start", {}), *said, ("waits_no_more", {"of": [2, 4]}), ("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [3, 4]}), goes_on))
    assert [(text, unheard) for text, unheard, _rev in shown(again)] == [("make it blue", False), ("keep the logo", True), ("mind the margins", False)]
    # What was handed over may be put on record only once it is over: that says nothing of the rest.
    late = _rows(("turn_start", {}), *said, ("status", {"from": "working", "to": "failed", "reason": "gone", "_untold": [3, 4]}), ("waits_no_more", {"of": [2]}))
    assert not any(unheard for _text, unheard, _rev in shown(normalize(_facts(), late)))
    # Nor is any of it newer for that: a page is told of nothing.
    assert _by_type(normalize(_facts(), late), "brief") == _by_type(normalize(_facts(), late[:-1]), "brief")
    # Of one that was done nothing is still to be said.
    done = normalize(_facts(), _rows(("turn_start", {}), *said, ("status", {"from": "working", "to": "done", "reason": "ok"}), ("status", {"from": "done", "to": "queued", "reason": "again"})))
    assert not any(unheard for _text, unheard, _rev in shown(done))
    # What was put on record before anybody kept that is shown as it was.
    assert shown(normalize(_facts(), _rows(("turn_start", {}), ("told", {"text": "make it blue"}))))[0][1] is False


def test_what_the_user_took_back_is_gone_from_its_turn_and_a_page_that_has_it_is_told():
    said = ("taken_back", {"text": "make it blue", "_waits": True})
    more = ("told", {"text": "keep the logo", "_waits": True})
    rows = _rows(("turn_start", {}), said, more, ("taken_back", {"of": 2}))
    made = normalize(_facts(), rows)
    gone, stays = _by_type(made, "brief")[1:]
    # In its place still, with nothing of what was said, and as new as its being taken back.
    assert (gone["id"], gone["gone"], gone["text"], gone["turn"], gone["cursor"], gone["rev"]) == (f"{CID}:2", True, "", f"{CID}/1", rows[1].rowid, rows[3].rowid)
    assert "unheard" not in gone and (stays["text"], stays["unheard"], stays["rev"]) == ("keep the logo", True, rows[2].rowid)
    assert made.outlines[0]["rev"] == rows[3].rowid
    # It began the turn it was said before: a page has it in that by now.
    before = normalize(_facts(), _rows(said, ("turn_start", {}), ("taken_back", {"of": 1})))
    assert [entry["turn"] for entry in _by_type(before, "brief") if entry.get("gone")] == [f"{CID}/2"]
    # Taken back before any began, it is nowhere, nor in the one that does.
    never = normalize(_facts(), _rows(said, ("taken_back", {"of": 1}), more, ("turn_start", {})))
    assert [entry["text"] for entry in _by_type(never, "brief")][1:] == ["keep the logo"]


def test_a_call_without_an_end_is_interrupted_with_its_turn_and_one_without_a_start_is_passed_over():
    rows = _rows(
        ("turn_start", {}),
        ("tool_end", {"tool_call_id": "late", "tool_name": "read", "is_error": False, "text": "x"}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "read", "args": {"path": "a.md"}}),
        ("ended", {"reason": "aborted"}),
    )
    made = normalize(_facts(), rows)
    tool = _by_type(made, "tool")
    assert len(tool) == 1 and tool[0]["state"] == "interrupted" and tool[0]["rev"] == rows[-1].rowid
    assert _by_type(made, "turn")[0]["end"] == "stopped"


def test_a_turn_without_its_end_goes_on_and_one_the_host_left_ends_as_the_commission_did():
    open_turn = normalize(_facts(), _rows(("turn_start", {}), ("reply_start", {}), ("text", {"text": "hi"})))
    assert _by_type(open_turn, "turn")[0]["end"] is None
    left = normalize(
        _facts(status="failed"),
        _rows(("turn_start", {}), ("status", {"from": "working", "to": "failed", "reason": "the host process ended"})),
    )
    turn = _by_type(left, "turn")[0]
    assert turn["end"] == "failed" and turn["reason"] == "the host process ended"


def test_a_turn_read_as_ended_with_its_commission_that_goes_on_after_all_is_newer_than_that_read():
    rows = _rows(
        ("turn_start", {}),
        ("thinking", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "ls"}}),
        ("status", {"from": "working", "to": "blocked", "reason": "no room"}),
        # Taken up again before its run said it ended.
        ("status", {"from": "blocked", "to": "queued"}),
    )
    read = normalize(_facts(status="blocked"), rows[:4])
    (turn_read,), (thought_read,), (call_read,) = (_by_type(read, kind) for kind in ("turn", "thinking", "tool"))
    assert (turn_read["end"], call_read["state"]) == ("blocked", "interrupted") and thought_read["ended_at"] is not None
    after = normalize(_facts(status="queued"), rows)
    (turn,), (thought,), (call,) = (_by_type(after, kind) for kind in ("turn", "thinking", "tool"))
    # Told to a page that read it ended: it goes on.
    assert (turn["end"], thought["ended_at"], call["state"]) == (None, None, "running")
    assert turn["rev"] == thought["rev"] == call["rev"] == rows[-1].rowid
    assert rows[-1].rowid > max(turn_read["rev"], thought_read["rev"], call_read["rev"])


def test_a_question_is_answered_or_withdrawn_in_its_entry():
    asked = ("asked", {"question_id": "q1", "kind": "permission", "tool_kind": "shell", "summary": "rm -r old/"})
    answered = normalize(
        _facts(), _rows(("turn_start", {}), asked, ("tool_answered", {"question_kind": "permission", "choice": "once"}))
    )
    ask = _by_type(answered, "ask")[0]
    assert (ask["state"], ask["choice"], ask["tool_kind"], ask["summary"]) == ("answered", "once", "shell", "rm -r old/")
    withdrawn = normalize(_facts(), _rows(("turn_start", {}), asked, ("question_withdrawn", {"question": "x"})))
    ask = _by_type(withdrawn, "ask")[0]
    assert ask["state"] == "withdrawn" and ask["rev"] > ask["cursor"]


def test_a_question_says_since_when_nobody_waits_for_its_answer():
    """By the first row that says so: what it was answered may be put on record later, or never."""
    def asked(name: str) -> tuple[str, dict[str, Any]]:
        return ("asked", {"question_id": name, "kind": "report", "summary": "Which file?"})

    waits, goes_on = ("status", {"from": "working", "to": "waiting_user"}), ("status", {"from": "waiting_user", "to": "working"})
    rows = _rows(
        ("turn_start", {}), asked("q1"), waits, goes_on, ("answered", {"text": "the second"}),
        asked("q2"), ("tool_answered", {"text": "blue"}), asked("q3"), asked("q4"), ("question_withdrawn", {"question": "x"}), asked("q5"),
    )
    asks = _by_type(normalize(_facts(status="waiting_user"), rows), "ask")
    assert [ask["ended_at"] for ask in asks] == [rows[at].ts for at in (3, 6, 8, 9)] + [None]
    # Put on record once its commission had gone on already: nobody is known to have waited for it.
    late = _by_type(normalize(_facts(), [*rows[:5], *_rows(asked("q2"), start=200)]), "ask")[1]
    assert (late["state"], late["ended_at"]) == ("withdrawn", late["at"])


def test_a_commission_that_never_got_to_work_has_a_turn_stuck_with_its_code():
    rows = _rows(
        ("created", {"source": "console"}),
        ("runtime_unavailable", {"wanted": "dsh", "reason": "dsh is not installed", "code": "runtime_not_installed"}),
        ("status", {"from": "queued", "to": "blocked", "reason": "stuck"}),
    )
    made = normalize(_facts(source="console", dispatch_text="sort it by weight", status="blocked"), rows)
    assert [entry["type"] for entry in made.entries] == ["turn", "brief"]
    turn, brief = made.entries
    assert (turn["end"], turn["code"], turn["reason"]) == ("blocked", "runtime_not_installed", "dsh is not installed")
    assert turn["cursor"] == brief["cursor"]  # the same row: the turn first
    assert (brief["from"], brief["human"], brief["text"]) == ("user", True, "sort it by weight")
    # Taken up again: a turn of its own after it.
    again = normalize(
        _facts(source="console", dispatch_text="sort it by weight"),
        [*rows, *_rows(("runtime_changed", {"runtime": "builtin"}), ("turn_start", {}), ("reply_start", {}), start=200)],
    )
    assert [entry["type"] for entry in again.entries if entry["type"] == "turn"] == ["turn", "turn"]
    assert again.outlines[-1]["end"] is None


def test_a_commission_that_ended_before_it_got_to_work_has_a_turn_with_what_it_was_given_and_why():
    failed = _rows(
        ("created", {"source": "console"}),
        ("status", {"from": "queued", "to": "failed", "reason": "the task agent could not be started: cannot start"}),
    )
    made = normalize(_facts(source="console", dispatch_text="sort the list", status="failed"), failed)
    assert [entry["type"] for entry in made.entries] == ["turn", "brief"]
    turn, brief = made.entries
    assert (turn["end"], turn["reason"]) == ("failed", "the task agent could not be started: cannot start")
    assert (brief["text"], brief["turn"]) == ("sort the list", turn["id"])
    # What is written of it after (its run's end, why it could not start) is of that turn: no other.
    for after in (("ended", {"reason": "error", "error": "cannot start"}), ("runtime_unavailable", {"reason": "dsh is not installed", "code": "runtime_not_installed"})):
        later = normalize(_facts(source="console", dispatch_text="sort the list", status="failed"), [*failed, *_rows(after, start=200)])
        assert len(_by_type(later, "turn")) == 1 and len(_by_type(later, "brief")) == 1
    blocked = _by_type(normalize(_facts(source="console", dispatch_text="sort the list"), [*failed, *_rows(("runtime_unavailable", {"reason": "dsh is not installed", "code": "runtime_not_installed"}), start=200)]), "turn")[0]
    assert (blocked["end"], blocked["code"], blocked["reason"]) == ("blocked", "runtime_not_installed", "dsh is not installed")
    # Stopped while it waited for a place, with something said to it meanwhile: all of it, and that it was stopped.
    stopped = normalize(
        _facts(source="console", dispatch_text="sort the list", status="cancelled"),
        _rows(
            ("created", {"source": "console"}),
            ("notice", {"code": "queued"}),
            ("told", {"text": "by weight"}),
            ("status", {"from": "queued", "to": "cancelled", "reason": "stopped by the user"}),
        ),
    )
    turn = _by_type(stopped, "turn")[0]
    assert (turn["end"], turn.get("reason")) == ("stopped", None)
    assert [entry["text"] for entry in _by_type(stopped, "brief")] == ["sort the list", "by weight"]
    assert all(entry["turn"] == turn["id"] for entry in _by_type(stopped, "brief"))
    # Taken up again with more said, and refused then for want of its runtime: a turn of its own, with what was said.
    again = normalize(
        _facts(source="console", dispatch_text="sort the list", status="blocked"),
        [*failed, *_rows(
            ("told", {"text": "try again please"}),
            ("status", {"from": "failed", "to": "queued"}),
            ("runtime_unavailable", {"reason": "dsh is not installed", "code": "runtime_not_installed"}),
            ("status", {"from": "queued", "to": "blocked", "reason": "stuck"}),
            start=200,
        )],
    )
    first, second = _by_type(again, "turn")
    assert (first["end"], first["reason"]) == ("failed", "the task agent could not be started: cannot start")
    assert (second["end"], second["code"]) == ("blocked", "runtime_not_installed")
    assert [(entry["text"], entry["turn"]) for entry in _by_type(again, "brief")] == [("sort the list", first["id"]), ("try again please", second["id"])]
    # Taken up again with more said, and ending again before it got to work (the host shut down): a turn of its own.
    ended_again = normalize(
        _facts(source="console", dispatch_text="sort the list", status="cancelled"),
        [*failed, *_rows(
            ("told", {"text": "once more"}),
            ("status", {"from": "failed", "to": "queued"}),
            ("status", {"from": "queued", "to": "cancelled", "reason": "the host was shut down"}),
            start=200,
        )],
    )
    first, second = _by_type(ended_again, "turn")
    assert (first["end"], second["end"]) == ("failed", "stopped")
    assert [(entry["text"], entry["turn"]) for entry in _by_type(ended_again, "brief")] == [("sort the list", first["id"]), ("once more", second["id"])]
    # Done, said more to and stopped while it waited for its next run: as it was, the turn it had is not touched.
    waited = normalize(
        _facts(status="cancelled"),
        _rows(
            ("turn_start", {}),
            ("ended", {"reason": "completed"}),
            ("status", {"from": "working", "to": "waiting_user"}),
            ("status", {"from": "waiting_user", "to": "cancelled"}),
        ),
    )
    assert [turn["end"] for turn in _by_type(waited, "turn")] == ["done"]
    # Done without a turn of its own (handled elsewhere): as it was, nothing made up for it.
    assert not _by_type(normalize(_facts(status="done"), _rows(("created", {}), ("status", {"from": "queued", "to": "done"}))), "turn")


def test_what_the_user_said_to_a_question_is_shown_where_the_row_keeps_it_apart_from_what_its_runtime_was_given():
    asked = ("asked", {"question_id": "q1", "kind": "questions", "summary": "Which colour?"})
    given = '{"answers":[{"id":"a","selected":["Blue"]}]}'
    rows = _rows(("turn_start", {}), asked, ("status", {"from": "working", "to": "waiting_user"}), ("ended", {"reason": "completed"}))
    answered = [*rows, *_rows(("status", {"from": "waiting_user", "to": "working"}), ("answered", {"text": given, "resumed": True, "said": "Blue"}), start=200)]
    assert _by_type(normalize(_facts(), answered), "ask")[0]["answer"] == "Blue"
    # A row that keeps nothing apart: as written.
    plain = [*rows, *_rows(("status", {"from": "waiting_user", "to": "working"}), ("answered", {"text": "the blue one"}), start=200)]
    assert _by_type(normalize(_facts(), plain), "ask")[0]["answer"] == "the blue one"


def test_a_started_task_agent_is_on_the_call_that_says_it_started_it():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "subagent", "args": {"description": "count the boxes"}}),
        ("tool_start", {"tool_call_id": "b", "tool_name": "subagent", "args": {"description": "weigh the boxes"}}),
        ("subagent_started", {"name": "Counter", "commission_id": "k1", "tool_call_id": "a"}),
        ("subagent_started", {"name": "Weigher", "commission_id": "k2", "tool_call_id": "b"}),
    )
    first, second = _by_type(normalize(_facts(), rows), "tool")
    assert (first["child"]["name"], second["child"]["name"]) == ("Counter", "Weigher")


def test_what_was_said_between_runs_is_what_the_next_turn_was_started_with():
    rows = _rows(
        ("turn_start", {}),
        ("ended", {"reason": "completed"}),
        ("told", {"text": "and the kitchen", "resumed": True}),
        ("woken", {"wake_ids": [1]}),
        ("turn_start", {}),
        ("reply_start", {}),
    )
    made = normalize(_facts(), rows)
    turns = _by_type(made, "turn")
    given, told = _by_type(made, "brief")
    assert (given["text"], given["turn"]) == ("tidy the notes", turns[0]["id"])
    assert told["turn"] == turns[1]["id"] and turns[1]["cursor"] == told["cursor"]
    assert (told["from"], told["human"]) == ("user", True)
    woken = _by_type(made, "notice")[0]
    assert woken["code"] == "woken" and woken["turn"] is None


def test_a_started_task_agent_is_on_the_call_that_started_it_and_makes_it_newer():
    child = Child("k1", "s-child", "Worker", "worker", "worker", "builtin", "done", rev=900)
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "subagent", "args": {"description": "count the boxes"}}),
        ("subagent_started", {"name": "Worker", "commission_id": "k1", "tool_call_id": "a"}),
    )
    made = normalize(_facts(), rows, {"k1": child})
    tool = _by_type(made, "tool")[0]
    assert tool["child"] == {
        "session_id": "s-child", "name": "Worker", "preset": "worker", "avatar": "worker", "runtime": "builtin", "state": "done",
    }
    assert tool["rev"] == 900 and made.outlines[0]["rev"] == 900


def test_those_a_team_call_starts_are_all_on_it_and_none_on_a_call_that_starts_none():
    sent = ("tool_start", {"tool_call_id": "m", "tool_name": "send_message", "args": {"to": "site", "message": "hi"}})
    sent_end = ("tool_end", {"tool_call_id": "m", "tool_name": "send_message", "is_error": False, "text": "Queued."})
    team = ("tool_start", {"tool_call_id": "t", "tool_name": "start_team", "args": {"parts": []}})
    rows = _rows(
        ("turn_start", {}), sent, sent_end, team,
        ("subagent_started", {"name": "A", "commission_id": "k1", "tool_call_id": "t"}),
        ("subagent_started", {"name": "B", "commission_id": "k2", "tool_call_id": "t"}),
    )
    made = normalize(_facts(), rows)
    message, started = _by_type(made, "tool")
    assert "child" not in message
    assert started["child"]["name"] == "A" and [each["name"] for each in started["children"]] == ["A", "B"]
    # The line that sums it up counts all of a team; the note to another session is one of its own.
    assert made.outlines[0]["kinds"]["agent"] == 2 + (message["tool_kind"] == "agent")


def test_the_line_that_sums_a_turn_up_counts_no_file_as_changed_that_could_not_be():
    def edit(number: int, *, wrong: bool) -> list[tuple[str, dict[str, Any]]]:
        call_id = f"e{number}"
        return [
            ("tool_start", {"tool_call_id": call_id, "tool_name": "edit", "args": {"file_path": "a.md"}}),
            ("tool_end", {"tool_call_id": call_id, "tool_name": "edit", "is_error": wrong, "text": "held open" if wrong else "ok"}),
        ]

    kinds_of = lambda *items: normalize(_facts(), _rows(("turn_start", {}), *items)).outlines[0]["kinds"]  # noqa: E731
    assert kinds_of(*edit(1, wrong=True)) == {}
    assert kinds_of(*edit(1, wrong=True), *edit(2, wrong=False)) == {"edit": 1}


def test_those_a_piece_of_code_starts_are_all_on_the_call_it_is():
    """An agent of another maker calls the host's tools from code, as often as it likes in one call of its own."""
    code = {"code": "for (const part of parts) await tools.host.hand_to_partner(part)"}
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "c", "tool_name": "execute", "args": code}),
        ("subagent_started", {"name": "A", "commission_id": "k1", "tool_call_id": "c"}),
        ("subagent_started", {"name": "B", "commission_id": "k2", "tool_call_id": "c"}),
        ("tool_end", {"tool_call_id": "c", "tool_name": "execute", "is_error": False, "text": "done"}),
        # Of the next call of that id, which is not written yet.
        ("subagent_started", {"name": "C", "commission_id": "k3", "tool_call_id": "c"}),
        # A tool that starts one: a second said of the same call is none of its.
        ("tool_start", {"tool_call_id": "d", "tool_name": "subagent", "args": {"description": "count"}}),
        ("subagent_started", {"name": "D", "commission_id": "k4", "tool_call_id": "d"}),
        ("subagent_started", {"name": "E", "commission_id": "k5", "tool_call_id": "d"}),
    )
    started, one = _by_type(normalize(_facts(), rows), "tool")
    assert started["child"]["name"] == "A" and [each["name"] for each in started["children"]] == ["A", "B"]
    assert one["child"]["name"] == "D" and "children" not in one


def test_a_task_agent_said_to_be_started_by_a_call_not_written_yet_is_on_that_call_once_it_is():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "subagent", "args": {"description": "count the boxes"}}),
        # Its row is written as the call is made; the call, as its runtime puts it out, a moment later.
        ("subagent_started", {"name": "Weigher", "commission_id": "k2", "tool_call_id": "b"}),
        ("tool_start", {"tool_call_id": "b", "tool_name": "subagent", "args": {"description": "weigh the boxes"}}),
        ("subagent_started", {"name": "Counter", "commission_id": "k1", "tool_call_id": "a"}),
    )
    first, second = _by_type(normalize(_facts(), rows), "tool")
    assert (first["child"]["name"], second["child"]["name"]) == ("Counter", "Weigher")
    assert "children" not in first
    # Read in between, before the call of that id is: on no other call meanwhile (nothing to take back after).
    (meanwhile,) = _by_type(normalize(_facts(), rows[:3]), "tool")
    assert "child" not in meanwhile and meanwhile["rev"] == rows[1].rowid


def test_task_agents_are_on_the_calls_said_to_start_them_or_on_none():
    calls = (
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "toolu_x", "tool_name": "subagent", "args": {"description": "count"}}),
        ("tool_start", {"tool_call_id": "toolu_y", "tool_name": "subagent", "args": {"description": "weigh"}}),
    )
    ends = (("tool_end", {"tool_call_id": "toolu_x", "tool_name": "subagent", "is_error": False, "text": "done"}), ("ended", {"reason": "completed"}))
    # Rows from before it was said which call it was; and as dsh names its calls to the host, by the
    # number of the request (no call is of that id): none is guessed.
    for counter, weigher in (({}, {}), ({"tool_call_id": "7"}, {"tool_call_id": "8"})):
        rows = _rows(
            *calls,
            ("subagent_started", {"name": "Counter", "commission_id": "k1", **counter}),
            ("subagent_started", {"name": "Weigher", "commission_id": "k2", **weigher}),
            *ends,
        )
        for upto in range(3, len(rows) + 1):
            assert not any("child" in call for call in _by_type(normalize(_facts(), rows[:upto]), "tool")), upto


def test_who_answers_a_question_is_on_the_call_that_asked_and_on_no_other():
    ask = {"tool_name": "more_tools", "args": {"tool": "ask_session", "arguments": {}}}
    calls = (
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "s", "tool_name": "subagent", "args": {"description": "count"}}),
        ("tool_start", {"tool_call_id": "a", **ask}),
        ("tool_start", {"tool_call_id": "b", **ask}),
    )
    # Side by side, on record the other way round than they were asked.
    rows = _rows(
        *calls,
        ("subagent_started", {"name": "ask-2", "commission_id": "k2", "asks": "s2", "tool_call_id": "b"}),
        ("subagent_started", {"name": "ask-1", "commission_id": "k1", "asks": "s1", "tool_call_id": "a"}),
    )
    assert [call.get("child", {}).get("name") for call in _by_type(normalize(_facts(), rows), "tool")] == [None, "ask-1", "ask-2"]
    # A row from before it was said which call it was: on none, and not on one that started another.
    rows = _rows(*calls, ("subagent_started", {"name": "ask-1", "commission_id": "k1", "asks": "s1"}))
    assert not any("child" in call for call in _by_type(normalize(_facts(), rows), "tool"))


def test_a_task_agent_is_not_on_an_earlier_call_whose_id_was_given_again():
    call = {"tool_call_id": "call_0", "tool_name": "subagent"}
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {**call, "args": {"description": "count"}}),
        ("tool_end", {**call, "is_error": True, "text": "no room"}),
        # Written before the call it is of, which has the id of the one that is over.
        ("subagent_started", {"name": "Weigher", "commission_id": "k2", "tool_call_id": "call_0"}),
        ("tool_start", {**call, "args": {"description": "weigh"}}),
    )
    over, at_work = _by_type(normalize(_facts(), rows), "tool")
    assert "child" not in over and at_work["child"]["name"] == "Weigher"
    # Nor on a call of a later turn: what was left of a turn that is over is of none.
    later = _rows(
        *((row.type, row.payload) for row in rows[:4]),
        ("ended", {"reason": "aborted"}),
        ("turn_start", {}),
        ("tool_start", {**call, "args": {"description": "sort"}}),
    )
    assert not any("child" in each for each in _by_type(normalize(_facts(), later), "tool"))


def test_a_call_written_late_as_its_commission_is_stopped_has_the_task_agent_it_started():
    stopped = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "subagent", "args": {"description": "count"}}),
        ("subagent_started", {"name": "Weigher", "commission_id": "k2", "tool_call_id": "b"}),
        ("status", {"from": "working", "to": "cancelled"}),
        ("tool_start", {"tool_call_id": "b", "tool_name": "subagent", "args": {"description": "weigh"}}),
        ("ended", {"reason": "aborted"}),
    )
    (read,) = _by_type(normalize(_facts(status="cancelled"), stopped[:4]), "tool")
    assert "child" not in read
    first, second = _by_type(normalize(_facts(status="cancelled"), stopped), "tool")
    # What a page read of it is never newer than what it reads after: nothing to take back.
    assert "child" not in first and second["child"]["name"] == "Weigher" and first["rev"] > read["rev"]


def test_what_the_user_redirected_it_with_begins_the_turn_after_the_one_it_ended():
    redirected = (
        ("turn_start", {}),
        ("opened", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "ls"}}),
        ("redirected", {"text": "do it otherwise", "spare_background_jobs": True}),
        ("ended", {"reason": "aborted", "redirected": True}),
    )
    made = normalize(_facts(), _rows(*redirected, ("turn_start", {}), ("reply_start", {}), ("text", {"text": "On it."})))
    first, second = _by_type(made, "turn")
    assert first["end"] == "stopped"
    said = [entry for entry in _by_type(made, "brief") if entry["text"] == "do it otherwise"]
    assert len(said) == 1 and (said[0]["from"], said[0]["human"]) == ("user", True)
    assert said[0]["turn"] == second["id"] and said[0]["cursor"] == second["cursor"]
    assert [entry["type"] for entry in made.entries if entry["turn"] == second["id"]] == ["turn", "brief", "reply"]
    # Redirected to, a run that ended before it got to work is a turn with those words all the same.
    stopped = normalize(_facts(), _rows(*redirected, ("ended", {"reason": "aborted"})))
    turns = _by_type(stopped, "turn")
    assert len(turns) == 2 and turns[1]["end"] == "stopped"
    assert [entry["text"] for entry in _by_type(stopped, "brief") if entry["turn"] == turns[1]["id"]] == ["do it otherwise"]
    # The commission ended before the run it was redirected to began: stopped after the run was
    # redirected, while it was (its run is told so as it ends), and done meanwhile.
    for ending in (
        (("status", {"from": "working", "to": "cancelled"}),),
        (("status", {"from": "working", "to": "cancelled"}), ("ended", {"reason": "aborted"})),
        (("status", {"from": "working", "to": "done"}),),
    ):
        items = [*redirected[:4], *ending] if ending[-1][0] == "ended" else [*redirected, *ending]
        made = normalize(_facts(status=ending[0][1]["to"]), _rows(*items))
        turns = _by_type(made, "turn")
        assert len(turns) == 2 and turns[1]["end"] == ("done" if ending[0][1]["to"] == "done" else "stopped"), ending
        assert [entry["text"] for entry in _by_type(made, "brief") if entry["turn"] == turns[1]["id"]] == ["do it otherwise"]
    # Said while no run was at work: what the next one is started with.
    idle = normalize(
        _facts(),
        _rows(("turn_start", {}), ("ended", {"reason": "completed"}), ("redirected", {"text": "and the kitchen"}), ("turn_start", {})),
    )
    turns = _by_type(idle, "turn")
    assert [(entry["text"], entry["turn"]) for entry in _by_type(idle, "brief")] == [
        ("tidy the notes", turns[0]["id"]), ("and the kitchen", turns[1]["id"]),
    ]


def test_what_it_was_redirected_with_and_its_runtime_refused_is_not_shown_as_said_to_it():
    refused = ("error", {"command": "redirect", "message": "the conversation is being summed up; nothing can be redirected now"})
    begun = (("turn_start", {}), ("opened", {}), ("redirected", {"text": "do it otherwise"}))
    over = (("status", {"from": "working", "to": "done"}), ("ended", {"reason": "completed"}))
    # Refused while a run was at work, which goes to its end: the one turn, and that it was refused.
    made = normalize(_facts(status="done"), _rows(*begun, refused, *over))
    assert [turn["end"] for turn in _by_type(made, "turn")] == ["done"]
    assert [entry["text"] for entry in _by_type(made, "brief")] == ["tidy the notes"]
    assert [entry["code"] for entry in _by_type(made, "notice")] == ["runtime_error"]
    # Nor does it begin a turn that comes later; one said again after that, and taken, does.
    again = (("redirected", {"text": "the short way"}), ("ended", {"reason": "aborted", "redirected": True}), ("turn_start", {}))
    made = normalize(_facts(), _rows(*begun, refused, *again))
    first, second = _by_type(made, "turn")
    assert [(entry["text"], entry["turn"]) for entry in _by_type(made, "brief")] == [
        ("tidy the notes", first["id"]), ("the short way", second["id"]),
    ]
    # Two at about the same time, the first of them refused as the second is on its way: the one it names.
    two = (
        ("redirected", {"text": "do it otherwise", "serial": 2}), ("redirected", {"text": "the short way", "serial": 3}),
        ("error", {**refused[1], "serial": 2}), ("ended", {"reason": "aborted", "redirected": True}), ("turn_start", {}),
    )
    made = normalize(_facts(), _rows(*begun[:2], *two))
    assert [entry["text"] for entry in _by_type(made, "brief")] == ["tidy the notes", "the short way"]
    # A runtime that names none means the last.
    made = normalize(_facts(), _rows(*begun[:2], *two[:2], refused, *two[3:]))
    assert [entry["text"] for entry in _by_type(made, "brief")] == ["tidy the notes", "do it otherwise"]
    # Refused while none was at work: at no time shown, so that nothing is to be taken back.
    idle = _rows(
        ("turn_start", {}), ("ended", {"reason": "completed"}), ("redirected", {"text": "and the kitchen"}), refused, ("turn_start", {}),
    )
    for upto in (3, 4, 5):
        made = normalize(_facts(), idle[:upto])
        assert [entry["text"] for entry in _by_type(made, "brief")] == ["tidy the notes"], upto


def test_what_it_was_redirected_with_is_not_lost_where_its_host_went_away_and_says_so_where_it_was_shut_down():
    from nekopower.host.ledger import HOST_ENDED_REASON

    begun = (("turn_start", {}), ("opened", {}), ("redirected", {"text": "do it otherwise"}))
    # Gone before the run at work ended for it: put on record as failed as the host starts again.
    gone = normalize(_facts(status="failed"), _rows(*begun, ("status", {"from": "working", "to": "failed", "reason": HOST_ENDED_REASON})))
    # Shut down as it was redirected: its run ends for the redirect, and the next one is closed at once.
    shut = normalize(
        _facts(status="failed"),
        _rows(
            *begun,
            ("status", {"from": "working", "to": "failed", "reason": "the host was shut down"}),
            ("ended", {"reason": "aborted", "redirected": True}),
            ("ended", {"reason": "closed"}),
        ),
    )
    for made, reason in ((gone, HOST_ENDED_REASON), (shut, "the host was shut down")):
        first, second = _by_type(made, "turn")
        assert (first["end"], first["reason"]) == (second["end"], second["reason"]) == ("failed", reason)
        assert [(entry["text"], entry["turn"]) for entry in _by_type(made, "brief")] == [
            ("tidy the notes", first["id"]), ("do it otherwise", second["id"]),
        ]


def test_a_turn_begins_with_what_the_commission_was_given_and_then_what_was_said_in_the_order_it_was():
    waited = _rows(
        ("created", {"source": "dispatch"}),
        ("told", {"text": "extra 1"}),
        ("told", {"text": "extra 2"}),
        ("turn_start", {}),
        ("opened", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "ls"}}),
    )
    made = normalize(_facts(), waited)
    assert [entry.get("text", entry["type"]) for entry in made.entries] == ["turn", "tidy the notes", "extra 1", "extra 2", "tool"]
    assert made.outlines[0]["brief"] == "tidy the notes"
    # Told of at one row, all of it: a page that puts what comes later after what is at the same place has it so too.
    assert {entry["rev"] for entry in normalize(_facts(), waited[:4]).entries} == {waited[3].rowid}
    assert [entry.get("text", entry["type"]) for entry in normalize(_facts(), waited[:4]).entries] == ["turn", "tidy the notes", "extra 1", "extra 2"]
    # Redirected before more was said to it: in that order as well.
    made = normalize(
        _facts(),
        _rows(
            ("turn_start", {}),
            ("redirected", {"text": "do it otherwise"}),
            ("ended", {"reason": "aborted", "redirected": True}),
            ("told", {"text": "extra 1"}),
            ("told", {"text": "extra 2"}),
            ("turn_start", {}),
        ),
    )
    second = _by_type(made, "turn")[1]
    assert [entry["text"] for entry in made.entries if entry["turn"] == second["id"] and entry["type"] == "brief"] == [
        "do it otherwise", "extra 1", "extra 2",
    ]
    assert made.outlines[1]["brief"] == "do it otherwise"


def test_taken_up_again_after_the_user_answered_and_failing_to_start_is_a_turn_of_its_own():
    rows = _rows(
        ("turn_start", {}),
        ("opened", {}),
        ("report", {"status": "waiting", "summary": "Which list?"}),
        ("status", {"from": "working", "to": "waiting_user"}),
        ("asked", {"question_id": "q1", "kind": "report", "summary": "Which list?"}),
        ("ended", {"reason": "completed"}),
        ("status", {"from": "waiting_user", "to": "working"}),
        ("answered", {"text": "the blue one"}),
        ("status", {"from": "working", "to": "failed", "reason": "could not be started"}),
    )
    made = normalize(_facts(status="failed"), rows)
    first, second = _by_type(made, "turn")
    # The run that was over stays as it ended; the start after the answer is what failed.
    assert first["end"] == "done" and "reason" not in first
    assert (second["end"], second["reason"]) == ("failed", "could not be started")
    assert _by_type(made, "ask")[0]["answer"] == "the blue one"


def test_what_it_was_given_comes_before_a_question_asked_at_its_first_step():
    rows = _rows(
        ("turn_start", {}),
        ("status", {"from": "queued", "to": "working"}),
        # Written as it is asked, before what the run was given is noted.
        ("asked", {"question_id": "q1", "kind": "questions", "summary": "Which list?"}),
        ("opened", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "ask_user_question", "args": {}}),
    )
    made = normalize(_facts(), rows)
    assert [entry["type"] for entry in made.entries] == ["turn", "brief", "ask", "tool"]
    assert made.outlines[0]["first"] == made.entries[0]["cursor"]


def test_what_a_copy_was_answered_is_on_its_question_and_not_said_again():
    rows = _rows(
        ("turn_start", {}),
        ("asked", {"question_id": "q1", "kind": "questions", "summary": "Which colour?"}),
        ("status", {"from": "working", "to": "waiting_user"}),
        ("tool_answered", {"question_kind": "questions", "choice": "", "text": "Blue"}),
        ("status", {"from": "waiting_user", "to": "working"}),
        # Put on record to go back with the commission it is a copy for.
        ("answered", {"text": "b1", "asked_by_tool": True, "said": "Blue"}),
    )
    made = normalize(_facts(), rows)
    assert [(ask["state"], ask["answer"]) for ask in _by_type(made, "ask")] == [("answered", "Blue")]
    assert [entry["text"] for entry in _by_type(made, "brief")] == ["tidy the notes"]


def test_a_runtime_of_another_kind_is_heard_out_by_what_it_says():
    rows = _rows(
        ("turn_start", {}),
        ("plan", {"steps": [{"text": "look", "status": "completed"}, {"text": "write", "status": "pending"}]}),
        ("notice", {"code": "mode_changed", "level": "warn", "params": {"mode": "auto"}, "detail": "mode auto"}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "fs/write", "tool_kind": "edit", "title": "Edit main.py", "args": {}}),
        (
            "tool_end",
            {
                "tool_call_id": "a", "tool_name": "fs/write", "is_error": False, "text": "", "denied": False,
                "files": [{"path": "main.py", "status": "modified", "added": 3, "deleted": 1, "patch": "@@"}],
            },
        ),
        ("tool_start", {"tool_call_id": "b", "tool_name": "fs/rm", "tool_kind": "edit", "args": {"path": "x"}}),
        ("tool_end", {"tool_call_id": "b", "tool_name": "fs/rm", "is_error": True, "text": "no", "denied": True}),
    )
    made = normalize(_facts(), rows)
    plan = _by_type(made, "plan")[0]
    assert plan["steps"] == [{"text": "look", "status": "completed"}, {"text": "write", "status": "pending"}]
    notice = _by_type(made, "notice")[0]
    assert (notice["code"], notice["level"], notice["params"]) == ("mode_changed", "warn", {"mode": "auto"})
    first, second = _by_type(made, "tool")
    assert (first["tool_kind"], first["subject"], first["files"][0]["added"]) == ("edit", "Edit main.py", 3)
    assert second["state"] == "denied"
    # The one that was not allowed changed nothing.
    assert made.outlines[0]["files_changed"] == 1 and made.outlines[0]["kinds"]["edit"] == 1


def test_a_long_text_is_a_preview_with_where_its_whole_is():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": "{...", "_full": {"args": 9000}}),
        ("tool_end", {"tool_call_id": "a", "tool_name": "bash", "is_error": False, "text": "head…", "_tail": "…tail", "_full": {"result": 50000}}),
        ("thinking", {}),
        ("thinking_end", {"of": 4, "text": "begins", "size": 7000, "full": True}),
    )
    made = normalize(_facts(), rows)
    tool = _by_type(made, "tool")[0]
    assert tool["args_full"] == {"commission": CID, "seq": 2, "field": "args", "size": 9000}
    assert tool["result_full"] == {"commission": CID, "seq": 2, "field": "result", "size": 50000}
    # Of a command, how its output ends.
    assert tool["result"] == "…tail"
    assert _by_type(made, "thinking")[0]["full"] == {"commission": CID, "seq": 4, "field": "text", "size": 7000}


def test_the_output_of_a_call_still_running_says_where_it_stands_in_all_of_it():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "x" * 4000, "offset": 6000}),
    )
    tool = _by_type(normalize(_facts(), rows), "tool")[0]
    assert tool["state"] == "running" and len(tool["result"]) == 4000
    assert tool["result_full"] == {"commission": CID, "seq": 2, "field": "output", "size": 10000}


def test_a_question_is_over_as_of_the_row_its_commission_stops_waiting_and_its_answer_comes_after():
    rows = _rows(
        ("turn_start", {}),
        ("asked", {"question_id": "q1", "kind": "report", "summary": "Which file?"}),
        ("status", {"from": "working", "to": "waiting_user"}),
        ("status", {"from": "waiting_user", "to": "working"}),
        ("answered", {"text": "the second"}),
    )
    leaving = normalize(_facts(), rows[:4])
    ask = _by_type(leaving, "ask")[0]
    # Over at the row that took the question off its commission: never after the row of its session.
    assert (ask["state"], ask["rev"]) == ("answered", rows[3].rowid)
    ask = _by_type(normalize(_facts(), rows), "ask")[0]
    assert (ask["state"], ask["answer"], ask["rev"]) == ("answered", "the second", rows[4].rowid)
    # No brief of its own: the answer is the question's.
    assert [entry["text"] for entry in _by_type(normalize(_facts(), rows), "brief")] == ["tidy the notes"]
    stopped = normalize(_facts(status="cancelled"), [*rows[:3], *_rows(("status", {"from": "waiting_user", "to": "cancelled"}), start=200)])
    assert _by_type(stopped, "ask")[0]["state"] == "withdrawn"


def test_the_output_of_a_call_still_running_is_not_said_to_be_whole_where_it_may_have_been_cut():
    from nekopower.host.journal.entries import _OUTPUT_KEPT_MAX

    big = _OUTPUT_KEPT_MAX // 3 + 1
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "x" * 4000, "offset": big}),
    )
    tool = _by_type(normalize(_facts(), rows), "tool")[0]
    assert tool["result_full"] is None and len(tool["result"]) == 4000


def test_what_is_kept_of_output_as_it_runs_is_as_long_as_one_whole_may_be():
    from config.nekopower_settings import JOURNAL_FULL_TEXT_MAX_BYTES
    from nekopower.host.journal.entries import _OUTPUT_KEPT_MAX

    assert _OUTPUT_KEPT_MAX == JOURNAL_FULL_TEXT_MAX_BYTES


def test_output_a_piece_of_which_was_left_out_of_the_whole_is_not_said_to_be_whole():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "x" * 4000, "offset": 0, "kept": False}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "y" * 4000, "offset": 4000, "kept": True}),
    )
    tool = _by_type(normalize(_facts(), rows), "tool")[0]
    assert tool["result_full"] is None and tool["result"] == "x" * 0 + tool["result"][-4000:] and tool["result"].endswith("y")
    # Where the output stands is said all the same: a page has it as far as that, and takes no piece of it twice.
    assert tool["result_size"] == 8000


def test_how_far_the_output_of_a_call_has_come_is_said_while_it_runs_and_not_once_it_is_over():
    from nekopower.host.journal.entries import _OUTPUT_KEPT_MAX

    start = ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make"}})
    rows = _rows(("turn_start", {}), start)
    assert _by_type(normalize(_facts(), rows), "tool")[0]["result_size"] == 0
    # Kept whole, too long to be kept whole, or with nothing of it beyond the preview.
    for text, offset, size in (("x" * 4000, 6000, 10000), ("x" * 4000, _OUTPUT_KEPT_MAX // 3 + 1, _OUTPUT_KEPT_MAX // 3 + 4001), ("ok", 0, 2)):
        rows = _rows(("turn_start", {}), start, ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": text, "offset": offset}))
        assert _by_type(normalize(_facts(), rows), "tool")[0]["result_size"] == size
    running = _rows(("turn_start", {}), start, ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "x" * 4000, "offset": 6000}))
    over = [*running, *_rows(("tool_end", {"tool_call_id": "a", "tool_name": "bash", "text": "done"}), start=200)]
    left = [*running, *_rows(("turn_start", {}), start=200)]
    for ended in (over, left):
        tool = _by_type(normalize(_facts(), ended), "tool")[0]
        assert tool["ended_at"] is not None and tool["result_size"] is None


def test_a_call_whose_id_is_given_again_is_whole_or_not_by_its_own_pieces():
    rows = _rows(
        ("turn_start", {}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "x" * 4000, "offset": 0, "kept": False}),
        ("tool_end", {"tool_call_id": "a", "tool_name": "bash", "text": "done"}),
        ("tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "make again"}}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "z" * 4000, "offset": 0, "kept": True}),
        ("tool_update", {"tool_call_id": "a", "tool_name": "bash", "text": "w" * 4000, "offset": 4000, "kept": True}),
    )
    first, second = _by_type(normalize(_facts(), rows), "tool")
    assert first["result_full"] is None
    assert second["result_full"] is not None and "x" not in second["result"]


def test_a_whole_is_read_back_as_it_was_written_and_a_full_directory_is_counted_before_anything_is_taken(tmp_path, monkeypatch):
    import asyncio

    from config import nekopower_settings
    from nekopower.host.journal.fulltext import JOURNAL_DIR_NAME, FullTexts

    async def go() -> None:
        texts = FullTexts()
        try:
            session = tmp_path / "s1"
            assert await texts.keeps(session, "one\r\ntwo\r\n")
            texts.put(session, CID, 3, "result", "one\r\ntwo\r\n")
            read = await texts.read(session, CID, 3, "result", 0)
            assert read == {"text": "one\r\ntwo\r\n", "next": None, "size": 10}
            # A directory that holds all it may when first written to in this process: nothing more is taken.
            full = tmp_path / "s2"
            (full / JOURNAL_DIR_NAME).mkdir(parents=True)
            (full / JOURNAL_DIR_NAME / "old.txt").write_bytes(b"x" * 100)
            monkeypatch.setattr(nekopower_settings, "JOURNAL_SESSION_MAX_BYTES", 120)
            assert not await texts.keeps(full, "y" * 50)
            # Cleaned meanwhile: counted anew, and taken.
            (full / JOURNAL_DIR_NAME / "old.txt").unlink()
            assert await texts.keeps(full, "y" * 50)
            texts.put(full, CID, 4, "result", "y" * 50)
            # Full by the count and cleaned with nothing refused in between: taken the first time asked.
            assert await texts.keeps(full, "z" * 70)  # 50 + 70 = 120: full
            texts.put(full, CID, 5, "result", "z" * 70)
            assert (await texts.read(full, CID, 5, "result", 0))["size"] == 70
            for kept in (full / JOURNAL_DIR_NAME).iterdir():
                kept.unlink()
            assert await texts.keeps(full, "w" * 30)
            texts.put(full, CID, 6, "result", "w" * 30)

            # Taken but not yet handed over (calls of one flush): counted with what is on disk.
            other = tmp_path / "s3"
            assert await texts.keeps(other, "a" * 70)
            assert not await texts.keeps(other, "b" * 70)  # 70 + 70 > 120, though nothing is on disk yet
            texts.put(other, CID, 7, "output", "a" * 70, append=True)
            assert await texts.keeps(other, "c" * 50)  # 70 + 50 = 120

            # Taken, and its row not written after all: given back, counted or not.
            given = tmp_path / "s4"
            assert await texts.keeps(given, "d" * 70)
            texts.forgo(given, "d" * 70)
            assert await texts.keeps(given, "e" * 70)
            texts.forgo(given, "e" * 70)
            assert await texts.keeps(given, "f" * 100)
        finally:
            texts.close()

    asyncio.run(go())


async def test_a_whole_that_could_not_be_written_is_none_and_nothing_is_added_to_it(tmp_path, monkeypatch):
    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    try:
        session = tmp_path / "s1"
        failing = {"left": 1}
        real_open = open

        def flaky(*args: Any, **kwargs: Any) -> Any:
            if failing["left"]:
                failing["left"] -= 1
                raise OSError("the disk said no")
            return real_open(*args, **kwargs)

        monkeypatch.setattr(fulltext, "open", flaky, raising=False)
        texts.put(session, CID, 3, "output", "first ", append=True, opens=True)
        texts.put(session, CID, 3, "output", "second", append=True, opens=False)
        assert await texts.read(session, CID, 3, "output", 0) is None
        # Pieces of a whole written as they come are read back whole.
        texts.put(session, CID, 4, "output", "first ", append=True, opens=True)
        texts.put(session, CID, 4, "output", "second", append=True, opens=False)
        assert (await texts.read(session, CID, 4, "output", 0))["text"] == "first second"
    finally:
        texts.close()


async def test_output_that_grew_longer_than_one_whole_may_be_is_not_read_as_if_it_ended_there(tmp_path, monkeypatch):
    from config import nekopower_settings
    from nekopower.host.journal.fulltext import FullTexts

    monkeypatch.setattr(nekopower_settings, "JOURNAL_FULL_TEXT_MAX_BYTES", 10)
    texts = FullTexts()
    try:
        session = tmp_path / "s1"
        texts.put(session, CID, 3, "output", "first ", append=True, opens=True)
        assert (await texts.read(session, CID, 3, "output", 0))["text"] == "first "
        texts.put(session, CID, 3, "output", "second", append=True, opens=False)
        assert await texts.read(session, CID, 3, "output", 0) is None
        # Nor what comes after it, though that would fit.
        texts.put(session, CID, 3, "output", "end", append=True, opens=False)
        assert await texts.read(session, CID, 3, "output", 0) is None
    finally:
        texts.close()


async def test_a_whole_left_in_part_that_could_not_be_removed_is_none_either(tmp_path, monkeypatch):
    from pathlib import Path

    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    try:
        session = tmp_path / "s1"
        texts.put(session, CID, 5, "output", "first ", append=True, opens=True)
        assert (await texts.read(session, CID, 5, "output", 0))["text"] == "first "
        real_open, real_unlink = open, Path.unlink

        def refused_open(*args: Any, **kwargs: Any) -> Any:
            raise OSError("the disk said no")

        def refused_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            raise OSError("held open elsewhere")

        # A piece that cannot be added, and what is there cannot be removed.
        monkeypatch.setattr(fulltext, "open", refused_open, raising=False)
        monkeypatch.setattr(Path, "unlink", refused_unlink)
        texts.put(session, CID, 5, "output", "second", append=True, opens=False)
        await texts.written_out()
        monkeypatch.setattr(fulltext, "open", real_open, raising=False)
        monkeypatch.setattr(Path, "unlink", real_unlink)
        # The first piece alone is no whole: not read as one, and nothing more is added to it.
        assert await texts.read(session, CID, 5, "output", 0) is None
        texts.put(session, CID, 5, "output", "third", append=True, opens=False)
        assert await texts.read(session, CID, 5, "output", 0) is None
    finally:
        texts.close()


async def test_a_whole_written_at_once_is_never_there_in_part_under_its_name(tmp_path, monkeypatch):
    from pathlib import Path

    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    try:
        session = tmp_path / "s1"
        real_open = open

        def half(path: Any, mode: str = "r", **kwargs: Any) -> Any:
            class Half:
                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *_exc: Any) -> bool:
                    return False

                def write(self, text: str) -> None:
                    # The disk fills up half way.
                    with real_open(path, mode, **kwargs) as out:
                        out.write(text[: len(text) // 2])
                    raise OSError("no room left")

            return Half()

        def refused(self: Path, *args: Any, **kwargs: Any) -> None:
            raise OSError("read only now")

        # Written in part, and then nothing can be removed or marked any more (the disk went read only).
        monkeypatch.setattr(fulltext, "open", half, raising=False)
        monkeypatch.setattr(Path, "unlink", refused)
        monkeypatch.setattr(Path, "touch", refused)
        texts.put(session, CID, 6, "result", "a long result that is cut in two")
        await texts.written_out()
        monkeypatch.undo()
        assert await texts.read(session, CID, 6, "result", 0) is None
        assert not (session / fulltext.JOURNAL_DIR_NAME / fulltext.name_of(CID, 6, "result")).exists()
    finally:
        texts.close()


async def _moved(texts: Any, commission_id: str, was: Any, now: Any) -> None:
    texts.move(commission_id, lambda: (was, now))
    await texts.written_out()
    # What each of the two holds is known to have changed on the event loop, once told so.
    await asyncio.sleep(0)


async def test_what_was_handed_over_before_a_commission_moved_goes_with_it_and_nothing_of_another(tmp_path):
    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    held = threading.Event()
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        texts._pool().submit(held.wait)
        # The writing thread is behind: all of it is handed over, and none of it written yet.
        texts.put(was, CID, 3, "args", "its arguments")
        texts.put(was, CID, 3, "output", "first ", append=True, opens=True)
        # One whose id begins with the other's.
        texts.put(was, f"{CID}-4", 5, "args", "another's")
        texts.move(CID, lambda: (was, now))
        texts.put(now, CID, 9, "result", "written in the other")
        held.set()
        assert (await texts.read(now, CID, 3, "args", 0))["text"] == "its arguments"
        assert (await texts.read(now, CID, 3, "output", 0))["text"] == "first "
        assert (await texts.read(now, CID, 9, "result", 0))["text"] == "written in the other"
        assert [item.name for item in (was / fulltext.JOURNAL_DIR_NAME).iterdir()] == [fulltext.name_of(f"{CID}-4", 5, "args")]
        # Nothing kept of it there: nothing is made of that here.
        await _moved(texts, CID, was, tmp_path / "s3")
        assert not (tmp_path / "s3").exists()
    finally:
        held.set()
        texts.close()


async def test_a_whole_goes_to_another_volume_whole_and_one_that_cannot_go_stays_where_it_is(tmp_path, monkeypatch):
    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    replace = os.replace
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        texts.put(was, CID, 3, "args", "its arguments")
        await texts.written_out()

        def across(source: Any, target: Any) -> None:
            if Path(source).parent != Path(target).parent:
                raise OSError(errno.EXDEV, "another volume")
            replace(source, target)

        monkeypatch.setattr(fulltext.os, "replace", across)
        await _moved(texts, CID, was, now)
        assert (await texts.read(now, CID, 3, "args", 0))["text"] == "its arguments"
        assert not list((was / fulltext.JOURNAL_DIR_NAME).iterdir())
        assert [item.name for item in (now / fulltext.JOURNAL_DIR_NAME).iterdir()] == [fulltext.name_of(CID, 3, "args")]

        def refused(source: Any, target: Any) -> None:
            raise PermissionError("held open elsewhere")

        monkeypatch.setattr(fulltext.os, "replace", refused)
        await _moved(texts, CID, now, was)
        assert await texts.read(was, CID, 3, "args", 0) is None
        assert (await texts.read(now, CID, 3, "args", 0))["text"] == "its arguments"
    finally:
        monkeypatch.undo()
        texts.close()


async def test_a_whole_that_comes_back_to_where_one_of_it_was_left_behind_is_read_again(tmp_path, monkeypatch):
    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    replace, unlink = os.replace, Path.unlink
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        texts.put(was, CID, 3, "args", "its arguments")
        await texts.written_out()
        left = was / fulltext.JOURNAL_DIR_NAME / fulltext.name_of(CID, 3, "args")

        def across(source: Any, target: Any) -> None:
            if Path(source).parent != Path(target).parent:
                raise OSError(errno.EXDEV, "another volume")
            replace(source, target)

        def held_open(self: Path, *args: Any, **kwargs: Any) -> None:
            if self == left:
                raise PermissionError("held open elsewhere")
            unlink(self, *args, **kwargs)

        monkeypatch.setattr(fulltext.os, "replace", across)
        monkeypatch.setattr(Path, "unlink", held_open)
        await _moved(texts, CID, was, now)
        # Copied to the other volume, and the one it was copied from could not be removed: known to be none.
        assert (await texts.read(now, CID, 3, "args", 0))["text"] == "its arguments"
        assert left.exists() and await texts.read(was, CID, 3, "args", 0) is None
        monkeypatch.undo()
        await _moved(texts, CID, now, was)
        assert (await texts.read(was, CID, 3, "args", 0))["text"] == "its arguments"
    finally:
        monkeypatch.undo()
        texts.close()


async def test_what_came_with_a_commission_counts_in_what_its_session_holds(tmp_path, monkeypatch):
    from config import nekopower_settings
    from nekopower.host.journal.fulltext import FullTexts

    monkeypatch.setattr(nekopower_settings, "JOURNAL_SESSION_MAX_BYTES", 100)
    texts = FullTexts()
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        for place, seq in ((was, 3), (now, 4)):
            assert await texts.keeps(place, "x" * 60)
            texts.put(place, f"{CID}{seq}", seq, "args", "x" * 60)
        await _moved(texts, f"{CID}3", was, now)
        # 120 of 100 in the one: all that came stays, and nothing more is kept; the other is empty again.
        assert (await texts.read(now, f"{CID}3", 3, "args", 0))["size"] == 60
        assert not await texts.keeps(now, "y")
        assert await texts.keeps(was, "z" * 100)
    finally:
        texts.close()


async def test_what_is_on_its_way_with_a_commission_counts_in_what_its_session_holds_already(tmp_path, monkeypatch):
    from config import nekopower_settings
    from nekopower.host.journal.fulltext import FullTexts

    monkeypatch.setattr(nekopower_settings, "JOURNAL_SESSION_MAX_BYTES", 100)
    texts = FullTexts()
    held = threading.Event()
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        for place, seq in ((was, 3), (now, 4)):
            assert await texts.keeps(place, "x" * 60)
            texts.put(place, f"{CID}{seq}", seq, "args", "x" * 60)
        await texts.written_out()
        texts._pool().submit(held.wait)
        # The writing thread is behind: what comes is not there yet, and no room is given away that it takes.
        texts.move(f"{CID}3", lambda: (was, now))
        asked = asyncio.ensure_future(texts.keeps(now, "y" * 30))
        await asyncio.sleep(0)
        assert not asked.done()
        held.set()
        assert not await asked
        # One that was being counted as the commission moved was counted without what came: not gone by either.
        held.clear()
        there = tmp_path / "s3"
        texts.put(there, f"{CID}5", 5, "args", "x" * 30)
        texts._pool().submit(held.wait)
        asked = asyncio.ensure_future(texts.keeps(there, "y" * 5))
        await asyncio.sleep(0)
        texts.move(f"{CID}3", lambda: (now, there))
        held.set()
        assert await asked
        await texts.written_out()
        await asyncio.sleep(0)
        assert not await texts.keeps(there, "y" * 10)
    finally:
        held.set()
        texts.close()


async def test_one_known_to_be_there_in_part_is_not_taken_for_a_whole_where_its_commission_goes(tmp_path):
    from nekopower.host.journal import fulltext
    from nekopower.host.journal.fulltext import FullTexts

    texts = FullTexts()
    try:
        was, now = tmp_path / "s1", tmp_path / "s2"
        texts.put(was, CID, 5, "output", "first ", append=True, opens=True)
        await texts.written_out()
        fulltext._broken_mark(was / fulltext.JOURNAL_DIR_NAME / fulltext.name_of(CID, 5, "output")).touch()
        await _moved(texts, CID, was, now)
        assert await texts.read(now, CID, 5, "output", 0) is None
    finally:
        texts.close()
