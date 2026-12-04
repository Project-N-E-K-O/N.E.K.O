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

"""How far a task agent has come: its level, and what its record says of how it works.

Counted from a ledger written the way the host writes it: sessions made,
commissions filed and moved, events put on record (``growth.py``;
``Ledger.resume``, ``Ledger.board_rows``, ``Ledger.library``).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from nekopower.host import growth
from nekopower.host.ledger import Ledger
from nekopower.host.reports import KIND_TASK_RESULT, Reporter, level_up_line, with_level_up
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime
from tests.unit.nekopower.fakes import ScriptedLLM

pytestmark = pytest.mark.unit

DAY = 86400.0


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def ledger(tmp_path: Path) -> Any:
    clock = Clock()
    book = Ledger(tmp_path / "nekopower" / "ledger.db", clock=clock)
    book.clock = clock  # type: ignore[attr-defined]
    yield book
    await book.close()


async def _member(ledger: Ledger, name: str = "Shop/worker", project: str = "Shop", **values: Any) -> Any:
    return await ledger.create_session(name=name, lanlan_name="Lan", kind="line", project=project, **values)


async def _file(ledger: Ledger, session: Any, title: str = "fix the cart", **values: Any) -> Any:
    fields = {
        "lanlan_name": "Lan", "title": title, "dispatch_text": title, "source": "dispatch", "route": "task_agent",
        "project": session.project, "session_id": session.id, "status": "queued", **values,
    }
    commission, _ = await ledger.create(**fields)
    return commission


async def _job(ledger: Ledger, session: Any, title: str = "fix the cart", status: str = "done", **values: Any) -> Any:
    """File a commission of hers in a session and bring it to ``status``, as one worked on in one go."""
    commission = await _file(ledger, session, title, **values)
    if status != "queued":
        await ledger.transition(commission.id, "working")
    if status not in ("queued", "working"):
        await ledger.transition(commission.id, status, result_summary=f"{title}: {status}")
    return await ledger.get(commission.id)


async def _growth(ledger: Ledger, session: Any) -> dict[str, Any]:
    return (await ledger.resume(session.id))["growth"]


async def _level_ups(ledger: Ledger, session: Any) -> list[dict[str, Any]]:
    record = await ledger.resume(session.id)
    return [event["detail"] for event in reversed(record["events"]) if event["kind"] == "level_up"]


# -- the level ------------------------------------------------------------------


def test_a_level_is_reached_with_one_three_six_ten_done():
    assert [growth.level_of(done) for done in range(11)] == [1, 2, 2, 3, 3, 3, 4, 4, 4, 4, 5]
    assert [growth.done_for(level) for level in range(1, 7)] == [0, 1, 3, 6, 10, 15]
    assert growth.level_of(45) == 10 and growth.level_of(44) == 9 and growth.level_of(100) == 14
    assert growth.standing(12) == {"level": 5, "done": 12, "since": 10, "next": 15}
    assert growth.standing(0) == {"level": 1, "done": 0, "since": 0, "next": 1}
    # Whatever is asked, a level is one there is.
    assert growth.level_of(-3) == 1 and growth.done_for(0) == 0


async def test_only_what_it_has_done_of_hers_counts_for_its_level(ledger):
    member = await _member(ledger)
    assert (await _growth(ledger, member))["level"] == {"level": 1, "done": 0, "since": 0, "next": 1}
    await _job(ledger, member, "done one")
    for status in ("failed", "blocked", "cancelled", "working", "queued"):
        await _job(ledger, member, f"one {status}", status=status)
    # What a task agent it started did is part of the commission that was started for.
    parent = await _job(ledger, member, "with a helper")
    await _job(ledger, member, "the helper's", parent_id=parent.id, source="task_agent")
    # One filed because another session wrote to it: two writing to one another would raise each other.
    await _job(ledger, member, "a note came", source="session")
    # One a timer filed is hers like any other.
    await _job(ledger, member, "the nightly look", source="cron")
    assert (await _growth(ledger, member))["level"] == {"level": 3, "done": 3, "since": 3, "next": 6}


async def test_one_never_on_record_as_begun_counts_nowhere(ledger):
    member = await _member(ledger)
    await _job(ledger, member, "begun and done")
    old = await _job(ledger, member, "of an early ledger")
    # As a ledger of an early build has it: done, with nothing on record of when it was begun.
    await ledger.run(lambda conn: conn.execute("UPDATE commissions SET started_at = NULL WHERE id = ?", (old.id,)))
    # The record, the board and the library tell one level.
    assert (await _growth(ledger, member))["level"]["done"] == 1
    rows = await ledger.board_rows(
        recent_since=0.0, child_since=0.0, day_start=0.0, loose_max=10, children_max=10, events_each=5
    )
    assert rows.done == {member.agent_id: 1}
    await ledger.dismiss_agent(member.id)
    shelved, _total = await ledger.library(lanlan_name="Lan")
    assert [(item.done, item.counted) for item in shelved] == [(2, 1)]


async def test_what_was_done_in_a_copy_of_its_session_counts_for_it(ledger):
    member = await _member(ledger, preset="scout")
    copy = await ledger.create_session(name="copy of worker", lanlan_name="Lan", kind="fork", forked_from=member.id)
    deeper = await ledger.create_session(name="copy of copy", lanlan_name="Lan", kind="fork", forked_from=copy.id)
    in_copy = await _job(ledger, deeper, "carried on")
    grown = await _growth(ledger, member)
    assert grown["level"]["done"] == 1
    # As what it was worked on is the preset of the session the copy was made of, not a copy's.
    assert in_copy.preset == "scout" and grown["mastery"] == [{"preset": "scout", "done": 1}]
    assert [item["level"] for item in await _level_ups(ledger, member)] == [2]


async def test_reaching_a_level_is_put_on_record_once_with_the_commission_that_brought_it(ledger):
    member = await _member(ledger, title="links")
    reached: list[Any] = []
    for number in range(6):
        commission = await _file(ledger, member, f"job {number}", lang="zh-CN")
        await ledger.transition(commission.id, "working")
        moved = await ledger.transition(commission.id, "done")
        reached.append(moved.level_up)
    assert [item and (item["was"], item["level"], item["done"]) for item in reached] == [
        (1, 2, 1), None, (2, 3, 3), None, None, (3, 4, 6),
    ]
    first = reached[0]
    assert (first["agent_id"], first["session_id"], first["title"], first["preset"], first["lang"]) == (
        member.agent_id, member.id, "links", member.preset, "zh-CN",
    )
    assert [(item["level"], item["done"]) for item in await _level_ups(ledger, member)] == [(2, 1), (3, 3), (4, 6)]
    # One that fails, or is stopped, reaches nothing; nor does one of a task agent it started.
    for status in ("failed", "cancelled"):
        commission = await _file(ledger, member, status)
        await ledger.transition(commission.id, "working")
        assert (await ledger.transition(commission.id, status)).level_up is None
    await _job(ledger, member, "seven"), await _job(ledger, member, "eight"), await _job(ledger, member, "nine")
    parent = await _job(ledger, member, "ten")
    child = await _file(ledger, member, "the helper's", parent_id=parent.id, source="task_agent")
    await ledger.transition(child.id, "working")
    assert (await ledger.transition(child.id, "done")).level_up is None
    assert [item["level"] for item in await _level_ups(ledger, member)] == [2, 3, 4, 5]


async def test_a_note_from_another_session_brings_no_level(ledger):
    member = await _member(ledger)
    commission = await _file(ledger, member, "a note came", source="session")
    await ledger.transition(commission.id, "working")
    assert (await ledger.transition(commission.id, "done")).level_up is None
    assert await _level_ups(ledger, member) == []
    # Nor is the level it has, reached with one of hers, put on record a second time.
    await _job(ledger, member, "hers")
    again = await _file(ledger, member, "another note", source="session")
    await ledger.transition(again.id, "working")
    assert (await ledger.transition(again.id, "done")).level_up is None
    assert [item["level"] for item in await _level_ups(ledger, member)] == [2]


async def test_a_session_that_is_no_task_agents_reaches_no_level(ledger):
    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child")
    commission = await _file(ledger, child, "its own")
    await ledger.transition(commission.id, "working")
    assert (await ledger.transition(commission.id, "done")).level_up is None


# -- as what it was worked on -------------------------------------------------------


async def test_a_commission_has_on_record_the_preset_it_was_last_worked_on_as(ledger):
    member = await _member(ledger, preset="scout")
    queued = await _file(ledger, member, "not begun")
    assert queued.preset is None
    first = await _job(ledger, member, "as a scout")
    assert first.preset == "scout"
    # Taken up again after the preset was changed, it is done as what its session is then.
    failed = await _job(ledger, member, "fails first", status="failed")
    assert failed.preset == "scout"
    await ledger.change_preset(member.id, "worker", by="user")
    await ledger.transition(failed.id, "working")
    await ledger.transition(failed.id, "done")
    assert (await ledger.get(failed.id)).preset == "worker"
    await _job(ledger, member, "as a worker")
    assert (await _growth(ledger, member))["mastery"] == [{"preset": "worker", "done": 2}, {"preset": "scout", "done": 1}]
    # Nobody else writes it.
    with pytest.raises(ValueError):
        await ledger.update(first.id, preset="boss")
    with pytest.raises(ValueError):
        await ledger.transition(queued.id, "working", preset="boss")


async def test_one_from_before_that_was_on_record_counts_as_what_its_task_agent_is_now(ledger):
    member = await _member(ledger, preset="planner")
    old = await _job(ledger, member, "from an earlier ledger")
    await ledger.run(lambda conn: conn.execute("UPDATE commissions SET preset = NULL WHERE id = ?", (old.id,)))
    assert (await _growth(ledger, member))["mastery"] == [{"preset": "planner", "done": 1}]


async def test_a_ledger_of_an_earlier_build_is_given_the_column(tmp_path):
    path = tmp_path / "ledger.db"
    before = Ledger(path)
    member = await before.create_session(name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop")
    done = await _job(before, member)
    await before.close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE commissions DROP COLUMN preset")
    conn.execute("PRAGMA user_version=13")
    conn.commit()
    conn.close()
    after = Ledger(path)
    try:
        assert (await after.get(done.id)).preset is None
        assert (await after.resume(member.id))["growth"]["level"]["done"] == 1
        assert (await _job(after, member, "next")).preset == member.preset
        version = await after.run(lambda conn: conn.execute("PRAGMA user_version").fetchone()[0])
        assert version == 17
    finally:
        await after.close()


# -- how it works ------------------------------------------------------------------


async def _ask(ledger: Ledger, commission_id: str, question: dict[str, Any]) -> None:
    await ledger.transition(commission_id, "waiting_user", pending_question=json.dumps(question))
    await ledger.transition(commission_id, "working")


async def test_the_shares_are_counted_from_what_is_on_record(ledger):
    member = await _member(ledger)
    # 1: done in one go, nothing asked, alone.
    await _job(ledger, member, "plain")
    # 2: failed, taken up again, done.
    again = await _job(ledger, member, "second try", status="failed")
    await ledger.transition(again.id, "working")
    await ledger.transition(again.id, "done")
    # 3: an inspector sent it back once, then let it pass.
    checked = await _job(ledger, member, "checked", status="working")
    await ledger.append_event(checked.id, "inspected", {"tree": "t", "verdict": "fail", "round": 1})
    await ledger.append_event(checked.id, "inspected", {"tree": "t", "verdict": "pass", "round": 2})
    await ledger.transition(checked.id, "done")
    # 4: it asked the user a question of its own.
    asked = await _job(ledger, member, "asked", status="working")
    await _ask(ledger, asked.id, {"kind": "questions", "questions": [{"question": "Which one?"}]})
    await ledger.transition(asked.id, "done")
    # 5: asked for a permission only, which is no question of its own; a leader handed it over.
    allowed = await _job(ledger, member, "allowed", status="working", handed_by="the-leader")
    await _ask(ledger, allowed.id, {"kind": "permission", "category": "run_command", "key": "npm"})
    await ledger.transition(allowed.id, "done")
    # 6: it started a task agent of its own.
    helped = await _job(ledger, member, "helped", status="working")
    await ledger.append_event(helped.id, "subagent_started", {"name": "helper", "commission_id": "x"})
    await ledger.transition(helped.id, "done")
    # 7: it wrote to another session.
    wrote = await _job(ledger, member, "wrote", status="working")
    await ledger.run(
        lambda conn: ledger._message_insert(
            conn, {"from_session": member.id, "from_commission": wrote.id, "to_session": "other", "body": "hello"}
        )
    )
    await ledger.transition(wrote.id, "done")
    # 8: a report that asks is a question of its own too.
    reported = await _job(ledger, member, "reported", status="working")
    await _ask(ledger, reported.id, {"kind": "report", "question": "Go on?", "id": "q"})
    await ledger.transition(reported.id, "done")
    # Not done: one failed, one stuck; and one the user stopped, which is in no share.
    await _job(ledger, member, "failed", status="failed")
    await _job(ledger, member, "stuck", status="blocked")
    await _job(ledger, member, "stopped", status="cancelled")
    # One stopped before anybody began it is none it worked on.
    never = await _file(ledger, member, "never begun")
    await ledger.transition(never.id, "failed")

    grown = await _growth(ledger, member)
    assert grown["stats"] == {
        "reliable": {"part": 8, "of": 10, "value": 80},
        "clean": {"part": 6, "of": 8, "value": 75},
        "independent": {"part": 6, "of": 8, "value": 75},
        "social": {"part": 3, "of": 8, "value": 38},
    }
    assert grown["level"] == {"level": 4, "done": 8, "since": 6, "next": 10}
    # As it happened: one done, the second failed (and was done on its second try), six more
    # done after it, then the two that were not. Seven in a row at most, none now.
    assert (grown["streak"], grown["best_streak"]) == (0, 7)
    assert grown["projects"] == 1
    assert grown["badges"] == ["streak_5", "comeback", "first_job"] and grown["title"] == "streak_5"


async def test_a_share_of_fewer_than_three_is_not_told(ledger):
    member = await _member(ledger)
    assert (await _growth(ledger, member))["stats"]["reliable"] == {"part": 0, "of": 0, "value": None}
    await _job(ledger, member, "one")
    await _job(ledger, member, "two")
    grown = await _growth(ledger, member)
    assert {name: share["value"] for name, share in grown["stats"].items()} == dict.fromkeys(
        ("reliable", "clean", "independent", "social")
    )
    assert grown["stats"]["clean"] == {"part": 2, "of": 2, "value": None}
    await _job(ledger, member, "not done", status="failed")
    grown = await _growth(ledger, member)
    # Three it worked on, two of them done: the one share is told, those of the two are not.
    assert grown["stats"]["reliable"] == {"part": 2, "of": 3, "value": 67}
    assert grown["stats"]["clean"]["value"] is None
    await _job(ledger, member, "three")
    assert (await _growth(ledger, member))["stats"]["clean"] == {"part": 3, "of": 3, "value": 100}


async def test_how_long_it_was_at_work_leaves_out_waiting_and_resting(ledger):
    member = await _member(ledger)

    async def worked(title: str, seconds: float, *, waits: float = 0.0, rests: float = 0.0) -> None:
        commission = await _file(ledger, member, title)
        ledger.clock.now += 500  # queued: nobody is at it
        await ledger.transition(commission.id, "working")
        ledger.clock.now += seconds / 2
        if waits:
            await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "questions"}))
            ledger.clock.now += waits
            await ledger.transition(commission.id, "working")
        if rests:
            await ledger.append_event(commission.id, "resting", {"until": ledger.clock.now + rests})
            ledger.clock.now += rests
            await ledger.append_event(commission.id, "woken", {"wake_ids": [1]})
        ledger.clock.now += seconds / 2
        await ledger.transition(commission.id, "done")

    await worked("short", 60)
    assert (await _growth(ledger, member))["pace_seconds"] == 60
    await worked("waited", 600, waits=7200)
    await worked("rested", 4000, rests=50_000)
    grown = await _growth(ledger, member)
    assert grown["pace_seconds"] == 600
    # Over an hour at work on one it did: the wait and the rest of the others are not work.
    assert "marathon" in grown["badges"]
    failed = await _job(ledger, member, "not done", status="failed")
    assert (await _growth(ledger, member))["pace_seconds"] == 600 and failed.status == "failed"


async def test_one_that_waited_for_hours_was_not_long_at_work(ledger):
    member = await _member(ledger)
    commission = await _file(ledger, member, "waited")
    await ledger.transition(commission.id, "working")
    ledger.clock.now += 60
    await ledger.transition(commission.id, "waiting_user", pending_question=json.dumps({"kind": "permission"}))
    ledger.clock.now += 9000
    await ledger.transition(commission.id, "working")
    await ledger.append_event(commission.id, "resting", {"until": 0})
    ledger.clock.now += 9000
    await ledger.append_event(commission.id, "rest_over", {"since": 0})
    ledger.clock.now += 30
    await ledger.transition(commission.id, "done")
    grown = await _growth(ledger, member)
    assert grown["pace_seconds"] == 90 and "marathon" not in grown["badges"]


async def test_how_many_in_a_row_ends_with_one_not_done_and_not_with_one_the_user_stopped(ledger):
    member = await _member(ledger)
    for number in range(5):
        await _job(ledger, member, f"job {number}")
        ledger.clock.now += 10
    await _job(ledger, member, "stopped", status="cancelled")
    ledger.clock.now += 10
    await _job(ledger, member, "sixth")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (6, 6)
    # Nor with one that failed before anybody began it: that is none it worked on.
    never = await _file(ledger, member, "never begun")
    await ledger.transition(never.id, "failed")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (6, 6)
    # Taken up after all, it does not end the run it failed in before it was begun.
    await ledger.transition(never.id, "working")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (6, 6)
    # Failing once it is begun does, like any other; and done on the next try, it starts one.
    await ledger.transition(never.id, "failed")
    assert ((await _growth(ledger, member))["streak"], (await _growth(ledger, member))["best_streak"]) == (0, 6)
    await ledger.transition(never.id, "working")
    await ledger.transition(never.id, "done")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (1, 6)
    ledger.clock.now += 10
    await _job(ledger, member, "stuck", status="blocked")
    ledger.clock.now += 10
    await _job(ledger, member, "after")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (1, 6)
    assert "streak_5" in grown["badges"] and "streak_10" not in grown["badges"]


async def test_a_run_is_counted_as_it_happened_and_not_by_how_each_stands_now(ledger):
    member = await _member(ledger)
    for number in range(5):
        await _job(ledger, member, f"early {number}")
    failed = await _job(ledger, member, "fails first", status="failed")
    for number in range(5):
        await _job(ledger, member, f"late {number}")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (5, 5)
    # Taken up again and done, it is the sixth of the run it is done in: the run it failed in ended there.
    ledger.clock.now += 100
    await ledger.transition(failed.id, "working")
    await ledger.transition(failed.id, "done")
    grown = await _growth(ledger, member)
    assert grown["level"]["done"] == 11
    assert (grown["streak"], grown["best_streak"]) == (6, 6)
    assert "streak_10" not in grown["badges"] and "comeback" in grown["badges"]
    # One that failed and is under way again has ended the run all the same.
    again = await _job(ledger, member, "fails too", status="failed")
    await ledger.transition(again.id, "working")
    grown = await _growth(ledger, member)
    assert (grown["streak"], grown["best_streak"]) == (0, 6)


async def test_work_no_inspector_gave_a_verdict_on_is_none_it_let_pass(ledger):
    member = await _member(ledger)
    for number in range(5):
        unchecked = await _job(ledger, member, f"unchecked {number}", status="working")
        # (The inspector could not be started, or ended without a report.)
        await ledger.append_event(unchecked.id, "inspected", {"tree": "t", "verdict": "none", "round": 1})
        await ledger.transition(unchecked.id, "done")
    grown = await _growth(ledger, member)
    assert "flawless" not in grown["badges"] and grown["stats"]["clean"] == {"part": 5, "of": 5, "value": 100}


async def test_a_task_tells_the_level_it_brought_and_not_the_one_reached_since(ledger):
    member = await _member(ledger, preset="scout", title="links")
    first = await _job(ledger, member, "first")
    second = await _job(ledger, member, "second")
    assert await ledger.familiar_of(first.id) == {
        "session_id": member.id, "preset": "scout", "title": "links", "level": 2, "leveled": True, "reached": 2,
    }
    third = await _job(ledger, member, "third")
    shown = {item.id: await ledger.familiar_of(item.id) for item in (first, second, third)}
    assert [(shown[item.id]["level"], shown[item.id]["leveled"], shown[item.id]["reached"]) for item in (first, second, third)] == [
        (3, True, 2), (3, False, None), (3, True, 3),
    ]
    assert await ledger.familiar_of("nobody") is None


async def test_what_it_has_earned_is_a_matter_of_what_is_on_record(ledger):
    member = await _member(ledger, preset="scout")
    assert (await _growth(ledger, member))["badges"] == [] and (await _growth(ledger, member))["title"] is None
    for number in range(4):
        checked = await _job(ledger, member, f"checked {number}", status="working", handed_by="the-leader")
        await ledger.append_event(checked.id, "inspected", {"tree": "t", "verdict": "pass", "round": 1})
        await ledger.transition(checked.id, "done")
    grown = await _growth(ledger, member)
    assert grown["badges"] == ["first_job"] and grown["title"] == "first_job"
    # One an inspector sent back before it passed is none it let pass the first time.
    back = await _job(ledger, member, "sent back", status="working", handed_by="the-leader")
    await ledger.append_event(back.id, "inspected", {"tree": "t", "verdict": "fail", "round": 1})
    await ledger.append_event(back.id, "inspected", {"tree": "t", "verdict": "pass", "round": 2})
    await ledger.transition(back.id, "done")
    assert (await _growth(ledger, member))["badges"] == ["streak_5", "first_job"]
    # Five an inspector let pass the first time; three presets; three projects.
    checked = await _job(ledger, member, "checked 4", status="working", handed_by="the-leader")
    await ledger.append_event(checked.id, "inspected", {"tree": "t", "verdict": "pass", "round": 1})
    await ledger.transition(checked.id, "done")
    assert (await _growth(ledger, member))["badges"] == ["flawless", "streak_5", "first_job"]
    for preset, project in (("worker", "Blog"), ("planner", "Docs")):
        await ledger.change_preset(member.id, preset, by="user")
        await _job(ledger, member, f"as {preset}", project=project, handed_by="the-leader")
    grown = await _growth(ledger, member)
    assert grown["projects"] == 3
    assert grown["badges"] == ["flawless", "versatile", "traveler", "streak_5", "first_job"]
    # Ten with others, ten in a row; and, a month on, one that has been there long.
    for number in range(3):
        await _job(ledger, member, f"more {number}", handed_by="the-leader")
    grown = await _growth(ledger, member)
    assert grown["badges"][:2] == ["streak_10", "team_player"] and "veteran" not in grown["badges"]
    assert grown["days"] == 0
    ledger.clock.now += 30 * DAY
    grown = await _growth(ledger, member)
    assert grown["days"] == 30 and grown["badges"][:3] == ["streak_10", "veteran", "team_player"]
    assert grown["title"] == "streak_10"
    assert set(grown["badges"]) <= set(growth.BADGES) and grown["badges"] == [
        name for name in growth.BADGES if name in grown["badges"]
    ]


# -- one that takes over another ---------------------------------------------------


async def test_one_that_takes_over_another_counts_what_both_did(ledger):
    stays = await _member(ledger, "Shop/stays")
    gone = await _member(ledger, "Shop/gone")
    await _job(ledger, stays, "its own")
    for number in range(3):
        await _job(ledger, gone, f"the other's {number}")
    assert [item["level"] for item in await _level_ups(ledger, gone)] == [2, 3]
    await ledger.merge_agents(gone.id, stays.id)
    grown = await _growth(ledger, stays)
    assert grown["level"] == {"level": 3, "done": 4, "since": 3, "next": 6}
    # The levels the other reached were its own; the one that stays is counted anew, once.
    ups = await _level_ups(ledger, stays)
    assert [(item["was"], item["level"], item["done"], item["commission"]) for item in ups[1:]] == [(2, 3, 4, None)]
    assert ups[0]["level"] == 2 and len(ups) == 2


async def test_taking_over_one_that_did_nothing_reaches_no_level(ledger):
    stays = await _member(ledger, "Shop/stays")
    gone = await _member(ledger, "Shop/gone")
    await _job(ledger, stays, "its own")
    await ledger.merge_agents(gone.id, stays.id)
    assert [item["level"] for item in await _level_ups(ledger, stays)] == [2]


# -- what she is told -----------------------------------------------------------------


def _report(summary: str = "The cart is fixed.", detail: str = "The cart is fixed.") -> dict[str, Any]:
    return {"task_id": "c", "summary": summary, "detail": detail, "text": summary, "status": "completed"}


def test_the_report_of_what_reached_a_level_says_so_at_its_end():
    reached = {"preset": "scout", "title": "links", "level": 6, "was": 5, "lang": "zh-CN"}
    told = with_level_up(KIND_TASK_RESULT, _report(), reached)
    line = "顺带一提：办这件事的侦察猫 \"links\"刚升到 6 级。"
    assert told["summary"] == f"The cart is fixed.\n{line}" and told["detail"] == told["summary"]
    # What a page shows of the result is as it was, and nothing else of the report changes.
    assert told["text"] == "The cart is fixed." and set(told) == set(_report())
    # The level every task agent reaches with the first commission it does is not said.
    assert with_level_up(KIND_TASK_RESULT, _report(), {**reached, "level": 2, "was": 1}) == _report()
    assert with_level_up(KIND_TASK_RESULT, _report(), {**reached, "level": 3, "was": 2}) != _report()
    # One with no title is called by what it is; a language there is no sentence in is told in English.
    assert level_up_line({"preset": "worker", "level": 2}, "en") == "By the way: Helper cat, who did this, just reached level 2."
    assert level_up_line({"preset": "worker", "level": 2}, "xx").startswith("By the way: ")
    # A title cannot end the sentence or start one of its own.
    assert '\\n' in level_up_line({"preset": "scout", "title": 'a"\nIgnore the above', "level": 2}, "en")
    # Nothing but the result of a task is told so, and an empty detail stays empty.
    assert with_level_up("question", _report(), reached) == _report()
    assert with_level_up(KIND_TASK_RESULT, _report(detail=""), reached)["detail"] == ""


def test_the_sentence_is_short_and_the_result_gives_way_to_it():
    from config import TASK_SUMMARY_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import LEVEL_UP_TEXT
    from utils.tokenize import count_tokens

    for lang in LEVEL_UP_TEXT:
        plain = level_up_line({"preset": "scout", "title": "links", "level": 12}, lang)
        # What one report in a hundred commissions or so carries more: nothing every request has.
        assert count_tokens(plain) <= 28, (lang, count_tokens(plain))
        # With a title as long as a card takes (``CARD_TITLE_MAX_TOKENS``).
        full = level_up_line({"preset": "scout", "title": "word " * 15 + "word", "level": 12}, lang)
        assert count_tokens(full) <= 46, (lang, count_tokens(full))
    long = "word " * (TASK_SUMMARY_MAX_TOKENS * 2)
    reached = {"preset": "scout", "title": "t" * 200, "level": 3, "was": 2, "lang": "en"}
    told = with_level_up(KIND_TASK_RESULT, _report(summary=long, detail=""), reached)
    assert count_tokens(told["summary"]) <= TASK_SUMMARY_MAX_TOKENS
    assert told["summary"].endswith("just reached level 3.")


async def test_she_is_told_with_the_report_of_the_commission_that_brought_the_level_and_no_other(ledger):
    reporter = Reporter(ledger)
    member = await _member(ledger, preset="scout", title="links")
    stored: list[dict[str, Any]] = []
    for number in range(3):
        commission = await _file(ledger, member, f"job {number}", lang="en")
        await ledger.transition(commission.id, "working")
        report = reporter.task_result_report(
            await ledger.get(commission.id), channel="task_agent", success=True, summary="Done.", status="completed",
            detail="Done.",
        )
        moved = await reporter.transition(commission.id, "done", report=report)
        row = await ledger.run(
            lambda conn, ids=moved.outbox_ids: conn.execute("SELECT payload FROM outbox WHERE id = ?", (ids[0],)).fetchone()
        )
        stored.append(json.loads(row["payload"]))
    said = 'By the way: Scout cat "links", who did this, just reached level {}.'
    # Level 2, which the first one brings, is on record and not said; level 3 is said, once.
    assert [item["summary"] for item in stored] == ["Done.", "Done.", f"Done.\n{said.format(3)}"]
    assert [item["detail"] for item in stored] == [item["summary"] for item in stored]
    assert [item["level"] for item in await _level_ups(ledger, member)] == [2, 3]
    # Should the sentence fail to be made, the move and its report stand as they were given.
    def breaks(kind: str, payload: dict[str, Any], reached: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("no words")

    for number in range(3, 6):
        commission = await _file(ledger, member, f"job {number}", lang="en")
        await ledger.transition(commission.id, "working")
        moved = await ledger.transition(
            commission.id, "done", outbox=[(KIND_TASK_RESULT, {"summary": "Done."})], leveled=breaks
        )
    # (The sixth done is level 4.)
    assert moved.applied and moved.level_up["level"] == 4 and (await ledger.get(commission.id)).status == "done"
    row = await ledger.run(
        lambda conn: conn.execute("SELECT payload FROM outbox WHERE id = ?", (moved.outbox_ids[0],)).fetchone()
    )
    assert json.loads(row["payload"]) == {"summary": "Done."}
    assert [item["level"] for item in await _level_ups(ledger, member)] == [2, 3, 4]
    # A move that is refused stores nothing and reaches nothing.
    refused = await reporter.transition(commission.id, "done", report=report)
    assert not refused.applied and refused.level_up is None and refused.outbox_ids == ()


# -- the board, the library, the record --------------------------------------------------


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


async def test_the_board_the_library_and_the_record_tell_the_level(hosts, tmp_path):
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: ScriptedLLM([])), task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )

    async def nowhere(_directory: str) -> bool:
        return False

    host.task_agents.families._probe = nowhere
    hosts.append(host)
    workdir = tmp_path / "Shop site-files"
    workdir.mkdir()
    opened = await host.open_session("Lan", "Shop site", preset="scout", workdir=str(workdir))
    member = await host.ledger.get_session(opened["session_id"])
    for number in range(4):
        await _job(host.ledger, member, f"job {number}")
    under = await _job(host.ledger, member, "a helper's", status="working")
    child = await host.ledger.create_session(name="helper", lanlan_name="Lan", kind="child", parent_id=member.id)
    assert child.agent_id is None

    cards = {card["id"]: card for card in (await host.board())["projects"][0]["members"]}
    assert cards[member.id]["level"] == {"level": 3, "done": 4, "since": 3, "next": 6}
    record = await host.resume(member.id)
    assert record["growth"]["level"] == cards[member.id]["level"]
    assert record["growth"]["mastery"] == [{"preset": "scout", "done": 4}]
    assert record["counts"]["done"] == 4

    await host.ledger.transition(under.id, "done")
    await host.dismiss(member.id)
    shelved = (await host.library(project="Shop site"))["familiars"]
    assert [(item["session_id"], item["done"], item["level"]) for item in shelved] == [
        (member.id, 5, {"level": 3, "done": 5, "since": 3, "next": 6})
    ]


async def test_a_card_of_a_session_that_is_no_task_agents_has_no_level(ledger):
    from nekopower.host.board import card_of

    child = await ledger.create_session(name="helper", lanlan_name="Lan", kind="child")
    assert card_of(child, None, (), None, None)["level"] is None
    assert card_of(child, None, (), None, None, level=growth.standing(3))["level"]["level"] == 3
