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

"""What is new of a session of another program since it was read last (``nekopower.outside.follow``), and histories
sent as ACP updates (``replay``)."""

from __future__ import annotations

import dataclasses

from nekopower.outside.follow import follow, latest
from nekopower.outside.replay import turns_of
from nekopower.outside.types import Item, Reading, Turn, seconds


def user(text: str, key: str = "u") -> Item:
    return Item(key=key, type="user", text=text, at=10.0)


def reply(text: str, key: str = "r") -> Item:
    return Item(key=key, type="reply", text=text, at=11.0)


def tool(state: str, key: str = "c", result: str = "") -> Item:
    return Item(key=key, type="tool", tool="shell", tool_kind="shell", args={"command": "ls"}, state=state, result=result, at=12.0)


def reading(*turns: Turn) -> Reading:
    return Reading(turns=turns)


def kinds(rows: list) -> list[str]:
    return [kind for kind, _payload in rows]


def test_a_session_read_first_is_written_whole_and_nothing_of_it_twice():
    whole = reading(Turn("1", (user("hi"), Item(key="t", type="thinking", text="hm"), tool("ok", result="a"), reply("done"))))
    first = follow({}, whole)
    assert kinds(first.rows) == [
        "turn_start", "told", "thinking", "thinking_end", "tool_start", "tool_end", "reply_start", "text", "ended",
    ]
    assert first.rows[1][1] == {"text": "hi", "human": True, "_at": 10.0}
    assert first.rows[2][1] == {"_untimed": True}
    again = follow(first.mark, whole)
    assert again.rows == [] and not again.broken and again.mark == first.mark


def test_a_turn_under_way_is_read_on_as_it_grows():
    opened = follow({}, reading(Turn("1", (user("hi"), reply("Hel"), ), end=None)))
    assert kinds(opened.rows) == ["turn_start", "told", "reply_start", "text"]
    grown = follow(opened.mark, reading(Turn("1", (user("hi"), reply("Hello"), tool("running")), end=None)))
    assert [(kind, payload.get("text")) for kind, payload in grown.rows] == [("text", "lo"), ("tool_start", None)]
    over = follow(grown.mark, reading(Turn("1", (user("hi"), reply("Hello"), tool("ok", result="x")), end="stopped")))
    assert kinds(over.rows) == ["tool_end", "ended"] and over.rows[-1][1]["reason"] == "aborted"
    assert follow(over.mark, reading(Turn("1", (user("hi"), reply("Hello"), tool("ok", result="x")), end="stopped"))).rows == []


def test_a_thought_that_may_go_on_waits_for_what_comes_after_it():
    thought = Item(key="t", type="thinking", text="hm")
    opened = follow({}, reading(Turn("1", (user("hi"), thought), end=None)))
    assert "thinking" not in kinds(opened.rows)
    assert kinds(follow(opened.mark, reading(Turn("1", (user("hi"), thought, reply("ok")), end=None))).rows)[:2] == ["thinking", "thinking_end"]


def test_a_turn_that_was_taken_for_over_and_went_on_is_told_as_one_more():
    first = follow({}, reading(Turn("1", (user("hi"), reply("a")))))
    more = follow(first.mark, reading(Turn("1", (user("hi"), reply("a"), tool("ok")))))
    assert kinds(more.rows) == ["turn_start", "tool_start", "tool_end", "ended"]


def test_what_was_changed_there_is_broken_and_not_written_after():
    first = follow({}, reading(Turn("1", (user("hi"), reply("a"))), Turn("2", (user("two", "u2"),))))
    assert follow(first.mark, reading(Turn("1", (user("hi"), reply("a"))))).broken
    assert follow(first.mark, reading(Turn("2", (user("another", "u2"),)))).broken


def test_turns_on_record_already_are_passed_over_and_the_mark_goes_on():
    first = follow({}, reading(Turn("1", (user("hi"),))))
    whole = reading(Turn("1", (user("hi"),)), Turn("2", (user("ours", "u2"), reply("ok"))), Turn("3", (user("theirs", "u3"),)))
    found = follow(first.mark, whole, passed=lambda _turns: ["2"])
    assert [payload.get("text") for kind, payload in found.rows if kind == "told"] == ["theirs"]
    # One that was passed over last, and grew: nothing of it is written after all.
    ours = follow(first.mark, reading(*whole.turns[:2]), passed=lambda _turns: ["2"])
    assert ours.rows == [] and follow(ours.mark, reading(*whole.turns[:2])).rows == []


def test_only_the_latest_of_a_long_session_is_kept():
    many = reading(*(Turn(str(number), (user(f"{number}", f"u{number}"),)) for number in range(50)))
    kept = latest(many, 10)
    assert kept.cut and [turn.key for turn in kept.turns] == ["47", "48", "49"]
    assert latest(many, 1000) is many


def _say(kind: str, text: str, message: str = "") -> dict:
    return {"sessionUpdate": kind, "content": {"type": "text", "text": text}, **({"messageId": message} if message else {})}


def test_a_replayed_history_is_read_as_turns_with_the_same_keys_each_time():
    sent = [
        _say("user_message_chunk", "go", "m1"), _say("agent_thought_chunk", "hm"),
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "ls", "kind": "execute", "status": "pending", "rawInput": {"command": "ls"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed", "rawOutput": {"stdout": "a", "exitCode": 0}},
        _say("agent_message_chunk", "do", "m2"), _say("agent_message_chunk", "ne", "m2"),
        _say("user_message_chunk", "again"),
        {"sessionUpdate": "tool_call", "toolCallId": "c2", "title": "rm", "kind": "execute", "status": "failed"},
    ]
    read = turns_of(sent)
    assert [[(item.type, item.text) for item in turn.items] for turn in read.turns] == [
        [("user", "go"), ("thinking", "hm"), ("tool", ""), ("reply", "done")], [("user", "again"), ("tool", "")],
    ]
    call, failed = read.turns[0].items[2], read.turns[1].items[1]
    assert (call.tool, call.tool_kind, call.state, call.result, call.exit_code) == ("shell", "shell", "ok", "a", 0)
    assert failed.state == "failed"
    assert [turn.key for turn in turns_of(sent).turns] == [turn.key for turn in read.turns]
    # The same words said twice are two turns.
    assert len({turn.key for turn in turns_of([_say("user_message_chunk", "x"), _say("agent_message_chunk", "y")] * 2).turns}) == 2


def test_times_are_read_as_they_come():
    assert seconds(1_766_500_000_000) == seconds(1_766_500_000) == 1_766_500_000.0
    assert seconds("2026-12-24T00:00:00Z") == seconds("2026-12-24T08:00:00+08:00")
    assert seconds(None) is seconds("soon") is seconds(True) is seconds(0) is None
    assert dataclasses.replace(user("x"), at=seconds("2026-12-24T00:00:00.5Z")).at % 1 == 0.5


def test_a_tool_that_was_read_at_work_gets_its_result_later():
    from nekopower.outside.replay import turns_of

    begun = [
        {"sessionUpdate": "user_message_chunk", "messageId": "u1", "content": {"type": "text", "text": "do"}},
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "Bash", "kind": "execute", "status": "in_progress"},
    ]
    done = {
        "sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed",
        "content": [{"type": "content", "content": {"type": "text", "text": "OUTPUT"}}],
    }
    first = follow({}, turns_of(begun))
    second = follow(first.mark, turns_of([*begun, done]))
    assert [payload["text"] for kind, payload in second.rows if kind == "tool_end"] == ["OUTPUT"]
    # Told once: read again, there is nothing new.
    assert follow(second.mark, turns_of([*begun, done])).rows == []


def test_one_that_goes_on_after_it_was_taken_for_over_begins_anew_once_there_is_something_to_write():
    over = follow({}, reading(Turn("1", (user("hi"), tool("stopped")), end="stopped")))
    # At work again, and nothing new in it yet.
    again = follow(over.mark, reading(Turn("1", (user("hi"), tool("running")), end=None)))
    assert again.rows == [] and not again.broken
    ended = follow(again.mark, reading(Turn("1", (user("hi"), tool("ok", result="a"), reply("done")))))
    assert kinds(ended.rows) == ["turn_start", "tool_end", "reply_start", "text", "ended"]
