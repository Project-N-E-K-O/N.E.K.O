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

"""Two layers, each with its own tools: a task agent started with ``subagent`` is one piece of work, and what lasts is the task agents' own.

What a session is offered by name and what it reaches through
``more_tools``; that nothing waits for a task agent with a tool, and what
keeps a session from reporting over the heads of those it started; what
the host tells a task agent with a commission that it would otherwise
have to think of looking for; a member opened for a piece of work of its
own; and what every request carries, as measured.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config import nekopower_settings as settings
from config.prompts import prompts_nekopower_brain as texts
from config.prompts import prompts_nekopower_sessions as words
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, more, say
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    scripted_runtime,
    scripts_by_commission,
    wait_status,
    wait_until,
)
from tests.unit.nekopower.test_host_tree_work import (  # noqa: F401 - the fixtures are used by name
    _by_role,
    _hand_over,
    _one_after_the_other,
    _said_to,
    _shop,
    hosts,
)

pytestmark = pytest.mark.unit

# A turn that ends a run without a report: what a session does when only waiting remains.
END = [say("waiting for what was started"), finish("stop")]
COUNT = "tell me how many files are in the folder"


def _report(summary: str, status: str = "ready") -> list[Any]:
    return [call("report", {"status": status, "summary": summary}), finish("tool_calls")]


def _host(hosts: list[Any], tmp_path: Path, pick: Any) -> Any:
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(pick),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    hosts.append(host)
    return host


async def _dispatch(host: Any, text: str) -> Any:
    receipt = await host.dispatch(text, lanlan_name="Lan", lang="en")
    await host.brain.settle()
    return receipt


def _gate() -> tuple[asyncio.Event, Any]:
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    return release, wait


def _tools_told(llm: ScriptedLLM) -> dict[str, dict[str, Any]]:
    return {tool["function"]["name"]: tool["function"] for tool in llm.overrides[0]["tools"]}


async def _event_payloads(host: Any, commission_id: str, kind: str) -> list[dict[str, Any]]:
    return [event.payload for event in await host.ledger.events(commission_id) if event.type == kind]


# ---------------------------------------------------------------------------
# One tool starts a task agent; nothing waits for one
# ---------------------------------------------------------------------------


async def test_a_session_cannot_report_its_commission_done_while_a_task_agent_it_started_is_at_work(hosts, tmp_path):
    go, wait = _gate()
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
        # Too early: the part is still being worked on.
        _report("there are some files"),
        END,
        _report("there are 3 files"),
    ])
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, COUNT)
    await wait_until(lambda: len(parent.requests) >= 3, what="the session having been refused its report")

    # Not done, and nobody was stopped: the part goes on. No leader and no team are needed for it.
    assert (await host.ledger.get(receipt.commission_id)).status == "working"
    (started,) = await host.ledger.select(parent_id=receipt.commission_id)
    assert started.status == "working"
    told = _said_to(parent)
    assert "not reported: 1 of the task agents you started for this commission are still at work (agent-1)" in told
    assert "End your turn without a report" in told and "wait_agent" not in told

    go.set()
    done = await wait_status(host, receipt.commission_id, "done")
    # What it handed back started the next turn, and the report after it went through.
    assert done.result_summary == "there are 3 files"
    brought = json.dumps(parent.requests[3])
    assert "[child task agent agent-1 finished: completed]" in brought
    # It asked the user nothing: what is handed back comes as it is.
    assert "this is not the answer" not in brought
    assert (await host.ledger.get(started.id)).status == "done"


def _asking_run_over(host: Any, commission_id: str) -> bool:
    return bool(getattr(host.task_agents._sessions.get(commission_id), "run_ended", False))


_MEANWHILE = ("nothing", "the user answers as the question is taken back", "that it was taken back cannot be put on record at once")


@pytest.mark.parametrize("meanwhile", _MEANWHILE)
async def test_a_session_that_said_it_waits_for_what_it_started_is_done_by_its_report_once_that_is_back(hosts, tmp_path, monkeypatch, meanwhile):
    go, wait = _gate()
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
        # With no tool to wait with, it says that it waits: which waits for the user.
        _report("waiting for the count", status="waiting"),
        # Given a turn by what was handed back, with nobody having answered: it reports.
        _report("there are 3 files"),
    ])
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, COUNT)

    # Let through: a question to the user is one, whatever the session started is at.
    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    assert (waiting.question() or {}).get("question") == "waiting for the count"
    assert "not reported" not in _said_to(parent)
    await wait_until(lambda: _asking_run_over(host, receipt.commission_id), what="the asking run ending")
    answered: list[bool] = []
    if meanwhile == "the user answers as the question is taken back":
        transition = host.ledger.transition

        async def answered_meanwhile(commission_id: str, status: str, **kwargs: Any) -> Any:
            if kwargs.get("reason") == "the task agent went on without the answer":
                answered.append(await host.answer(commission_id, "never mind"))
            return await transition(commission_id, status, **kwargs)

        monkeypatch.setattr(host.ledger, "transition", answered_meanwhile)
    refused: list[str] = []
    if meanwhile == _MEANWHILE[2]:
        append_event = host.ledger.append_event

        async def not_this_one(commission_id: str, kind: str, payload: Any = None) -> Any:
            if kind == "question_withdrawn" and not refused:
                refused.append(kind)
                raise RuntimeError("the ledger is locked")
            return await append_event(commission_id, kind, payload)

        monkeypatch.setattr(host.ledger, "append_event", not_this_one)

    go.set()
    # The commission does not stay at a question nobody needs answered: the report takes the
    # question back, and stands.
    done = await wait_status(host, receipt.commission_id, "done")
    # An answer that comes in that very moment is turned away: taken, it would be kept for
    # the end of a run whose commission is over by then, and reach nobody.
    assert answered == ([False] if meanwhile == _MEANWHILE[1] else [])
    assert done.result_summary == "there are 3 files" and done.question() is None
    brought = json.dumps(parent.requests[2])
    assert "[child task agent agent-1 finished: completed]" in brought
    # Told, with what was handed back, that it is no answer to what it asked.
    assert "this is not the answer" in brought and "withdraws your question" in brought
    events = await host.ledger.events(receipt.commission_id)
    # Once: what is not on record at once waits, and is written ahead of how the commission ended.
    kinds = [event.type for event in events]
    assert [event.payload["report"] for event in events if event.type == "question_withdrawn"] == ["ready"]
    assert len(refused) == (meanwhile == _MEANWHILE[2])
    ends = max(at for at, event in enumerate(events) if event.type == "status" and event.payload.get("to") == "done")
    assert kinds.index("question_withdrawn") < ends
    assert "transition_refused" not in [event.type for event in events]


async def test_what_the_user_answered_meanwhile_is_not_passed_over_by_a_report(hosts, tmp_path):
    counted, count = _gate()
    reported, report = _gate()
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the photos", "prompt": "Count the photos."}), finish("tool_calls")],
        _report("Sort them by month or by place?", status="waiting"),
        # Given a turn by the count. The user answers while that run goes on, and it reports all the same.
        [report, *_report("sorted 120 photos by place")],
        # The answer is its next work.
        _report("sorted 120 photos by month"),
    ])
    child = ScriptedLLM([[count, say("120 photos"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _asking_run_over(host, receipt.commission_id), what="the asking run ending")
    counted.set()
    await wait_until(lambda: len(parent.requests) == 3, what="the count giving the session a turn")
    assert await host.answer(receipt.commission_id, "by month") is True
    reported.set()

    done = await wait_status(host, receipt.commission_id, "done")
    # The question was answered: it is not taken back, and what the user said is acted on.
    assert done.result_summary == "sorted 120 photos by month"
    assert {"role": "user", "content": "by month"} in parent.requests[3]
    assert "question_withdrawn" not in [event.type for event in await host.ledger.events(receipt.commission_id)]


async def test_a_session_that_waits_for_the_user_with_nothing_at_work_reports_so_as_ever(hosts, tmp_path):
    parent = ScriptedLLM([_report("which folder do you mean?", status="waiting")])
    host = _host(hosts, tmp_path, lambda spec: parent)

    receipt = await _dispatch(host, COUNT)

    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    # Nothing it started is at work: a question for the user is a question, as it always was.
    assert waiting.status == "waiting_user" and "not reported" not in _said_to(parent)
    assert await host.abort(receipt.commission_id)


async def test_a_session_that_gives_its_commission_up_stops_the_task_agents_it_started(hosts, tmp_path):
    hold, wait = _gate()
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
        _report("the folder cannot be read", status="blocked"),
    ])
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, COUNT)

    # Giving up is let through, and stops what was started, as it always did.
    stuck = await wait_status(host, receipt.commission_id, "blocked")
    (started,) = await host.ledger.select(parent_id=receipt.commission_id)
    await wait_status(host, started.id, "cancelled")
    assert stuck.result_summary == "the folder cannot be read"
    hold.set()


async def test_only_the_task_agents_a_session_started_itself_keep_it_from_reporting(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM())
    manager = host.task_agents

    def of(**values: Any) -> Any:
        return SimpleNamespace(**{"id": "c1", "parent_id": "p1", "source": "task_agent", **values})

    assert manager._started_by_its_parent(of())
    # A copy of another session that answers a question it asked: it may go on without the answer.
    assert not manager._started_by_its_parent(of(source="ask"))
    # An inspector the host started for what it changed.
    manager._inspections["c1"] = asyncio.get_running_loop().create_future()
    assert not manager._started_by_its_parent(of())
    manager._inspections.clear()
    assert not manager._started_by_its_parent(of(parent_id=None))


async def test_a_session_is_reminded_once_when_what_it_started_is_over_and_nothing_told_it_so(hosts, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "TEAM_STALL_SECONDS", 0.2)
    hold, wait = _gate()
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
        END,
        _report("nothing came of it: the count was stopped"),
    ])
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, COUNT)
    await wait_until(lambda: len(child.requests) == 1, what="the task agent being at work")
    await wait_until(
        lambda: getattr(host.task_agents._sessions.get(receipt.commission_id), "idle", False),
        what="the session having ended its turn, to wait for what it started",
    )
    (started,) = await host.ledger.select(parent_id=receipt.commission_id)
    # A copy of another session is answering a question it asked: none of what it started, so
    # it neither holds the reminder back nor is named in it.
    parent_commission = await host.ledger.get(receipt.commission_id)
    await host.ledger.create(
        lanlan_name="Lan", title="which port?", dispatch_text="which port?", user_text="", source="ask",
        route="task_agent", parent_id=receipt.commission_id, name="asked", project=parent_commission.project,
    )
    # Stopped by the user: no report of its own tells the session, which has no tool to look with.
    assert await host.abort(started.id)

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "nothing came of it: the count was stopped"
    told = _said_to(parent)
    assert "Every task agent you started for this commission is over" in told and "agent-1 (cancelled)" in told
    assert "asked (" not in told
    assert await _event_payloads(host, receipt.commission_id, "stall_reminded") == [{"members": 1}]
    hold.set()


async def test_a_task_agent_another_one_started_only_finds_and_reads_other_sessions(hosts, tmp_path):
    parent = ScriptedLLM([
        [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
        END,
        _report("there are 3 files"),
    ])
    child = ScriptedLLM([
        [more("send_message", {"agent": "lead", "message": "half way"}, "c1"), finish("tool_calls")],
        [more("merge", {"member": "x", "reason": "y"}, "c2"), finish("tool_calls")],
        [say("3 files"), finish()],
    ])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, COUNT)
    await wait_status(host, receipt.commission_id, "done")

    # The one that starts task agents: one tool for it, and five groups of what is needed now and then.
    mine = _tools_told(parent)
    assert "subagent" in mine
    assert [line.split(":")[0] for line in mine["more_tools"]["description"].split("\n")[1:]] == [
        "- sessions", "- agents", "- goal", "- staff", "- tasks", "- plugins",
    ]
    # The one it started: no task agents of its own to look after, no goal, no say in who works
    # on a project; and it writes to nobody, the one that started it included. It hands back once.
    theirs = _tools_told(child)
    assert "subagent" not in theirs
    lines = theirs["more_tools"]["description"].split("\n")[1:]
    assert [line.split(":")[0] for line in lines] == ["- sessions"]
    assert lines[0].endswith(" Not for this session: message_session, ask_session, schedule_wake, cron.")
    refused = [message["content"] for message in child.requests[2] if message.get("role") == "tool"]
    assert "send_message is not available right now" in refused[0] and "merge is not available right now" in refused[1]
    # What it said last is what the one that started it gets, whole and once.
    assert json.dumps(parent.requests[-1]).count("3 files") == 1


# ---------------------------------------------------------------------------
# What the host says with a commission
# ---------------------------------------------------------------------------


def test_a_member_that_changes_no_files_is_told_what_to_do_with_a_commission_that_needs_a_change():
    from nekopower.host.task_agents.opening import OpeningMixin
    from nekopower.host.templates import builtin_templates

    made = builtin_templates()
    commission = SimpleNamespace(parent_id=None, source="user")
    member = SimpleNamespace(kind="line", project="Shop site")

    said = OpeningMixin._changes_nothing_said(commission, member, made["planner"])
    assert said == texts.MEMBER_CHANGES_NOTHING.format(preset="planner")
    assert "more_tools, tool hand" in said and "not from the user" in said
    assert OpeningMixin._changes_nothing_said(commission, member, made["scout"]).startswith("A note from the host")
    # One that can change files, also through the shell alone, is told nothing.
    for preset in ("worker", "general", "inspector"):
        assert OpeningMixin._changes_nothing_said(commission, member, made[preset]) == ""
    # Nor a task agent another one started (it hands its result back), a copy that answers a
    # question, a leader (its role says how it hands work out), or a session of no project.
    planner = made["planner"]
    assert OpeningMixin._changes_nothing_said(SimpleNamespace(parent_id="p", source="task_agent"), member, planner) == ""
    assert OpeningMixin._changes_nothing_said(SimpleNamespace(parent_id=None, source="ask"), member, planner) == ""
    assert OpeningMixin._changes_nothing_said(commission, SimpleNamespace(kind="project", project="Shop site"), made["boss"]) == ""
    assert OpeningMixin._changes_nothing_said(commission, SimpleNamespace(kind="single", project=None), planner) == ""


async def test_a_planner_that_is_a_member_reads_it_with_the_commission_it_is_handed(hosts, tmp_path):
    lead = ScriptedLLM(_hand_over(preset="planner", description="plans the header", brief="Plan it. PLAN-HEADER"))
    planner = ScriptedLLM([_report("a plan: three steps")])
    host, _trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, planner))

    receipt = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, receipt.commission_id, "done")

    opening = json.dumps([message for message in planner.requests[0] if message.get("role") == "user"])
    assert "as planner you change no files and run no commands" in opening
    assert "hand it over to a member that can do the rest" in opening
    # The lead, which changes no files either, is told how it hands work out by its role, not by this.
    assert "you change no files and run no commands" not in _said_to(lead)


async def test_a_commission_taken_as_new_work_names_the_sessions_that_may_bear_on_it(hosts, tmp_path):
    scripts = {
        "photos": ScriptedLLM([_report("sorted 12 photos by month")]),
        "weather": ScriptedLLM([_report("the chart is drawn")]),
    }
    host = _host(hosts, tmp_path, scripts_by_commission(scripts))
    first = await _dispatch(host, "sort the photos in my downloads folder")
    await wait_status(host, first.commission_id, "done")
    second = await _dispatch(host, "draw a chart of the weather this week")
    done = await wait_status(host, second.commission_id, "done")
    earlier = await host.ledger.get_session((await host.ledger.get(first.commission_id)).session_id)
    own = await host.ledger.get_session(done.session_id)
    assert earlier.id != own.id
    manager = host.task_agents

    async def said(action: str, candidates: list[Any]) -> str:
        await host.ledger.append_event(second.commission_id, "orchestrated", {"action": action, "candidates": candidates})
        return await manager._related_said(await host.ledger.get(second.commission_id), own)

    enough = settings.ORCHESTRATOR_MIN_HITS
    best = [
        [f"agent:{earlier.id}", 0.8, enough],
        # Itself, one that is gone, the same one again, one that shares too little: none of them a line.
        [f"agent:{own.id}", 0.7, enough],
        ["agent:nobody", 0.6, enough],
        [f"agent:{earlier.id}", 0.5, enough],
        ["project:Nothing there", 0.4, enough],
    ]
    note = await said("summon_stray", best)
    intro, marker, body, closing = note.splitlines()
    assert intro.startswith("A note from the host, not from the user: this commission was taken as new work.")
    # How it is read is said as it is called: the argument is the session, by its id.
    assert 'more_tools with tool read_session and arguments {"session": its id}' in intro
    assert marker.startswith("========")
    first_title = (await host.ledger.get(first.commission_id)).title
    # One line, for the one session that is neither this one nor gone, between the two marker lines.
    expected_line = words.RELATED_SESSION_LINE.format(name=earlier.name, id=earlier.id, title=first_title)
    if earlier.workdir:
        expected_line += f", workdir: {earlier.workdir}"
    assert body.strip() == expected_line
    assert closing == marker and own.id not in note
    # Not where it goes on in a session that did the work, or to a leader that knows the project.
    assert await said("continue", best) == ""
    assert await said("to_leader", best) == ""
    # Nor on a match of too few words.
    assert await said("summon_stray", [[f"agent:{earlier.id}", 0.8, enough - 1]]) == ""
    # A new member of a project is told as well; where it was put elsewhere than first decided, by where it went.
    assert (await said("summon_in_project", best)).splitlines()[2] == body
    await host.ledger.append_event(
        second.commission_id, "orchestrated", {"action": "continue", "candidates": best, "placed": {"action": "summon_stray", "session": own.id}}
    )
    assert (await manager._related_said(await host.ledger.get(second.commission_id), own)) != ""
    # A task agent another one started has its part from that one; a note from another session says what it is.
    commission = await host.ledger.get(second.commission_id)
    assert await manager._related_said(SimpleNamespace(parent_id="p", source="task_agent", id=commission.id), own) == ""
    assert await manager._related_said(SimpleNamespace(parent_id=None, source="session", id=commission.id), own) == ""


async def test_what_the_host_says_with_a_commission_is_in_the_message_that_opens_it(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([_report("the chart is drawn")])
    host = _host(hosts, tmp_path, lambda spec: llm)

    async def related(commission: Any, session: Any) -> str:
        return "RELATED-SESSIONS-NOTE"

    monkeypatch.setattr(host.task_agents, "_related_said", related)
    monkeypatch.setattr(host.task_agents, "_changes_nothing_said", lambda commission, session, template: "CHANGES-NOTHING-NOTE")

    receipt = await _dispatch(host, "draw a chart of the weather this week")
    await wait_status(host, receipt.commission_id, "done")

    opening = llm.requests[0][-1]["content"]
    assert opening.count("RELATED-SESSIONS-NOTE") == 1 and opening.count("CHANGES-NOTHING-NOTE") == 1
    # After what the commission is, and before the language it is answered in.
    assert opening.index("draw a chart") < opening.index("RELATED-SESSIONS-NOTE") < opening.index("Write everything meant for the user")


# ---------------------------------------------------------------------------
# A member opened for a piece of work of its own
# ---------------------------------------------------------------------------

OPEN = {"preset": "scout", "description": "finds the fonts", "brief": "Find which fonts the shop site uses. PART-FONTS"}


async def test_a_member_opens_another_for_a_piece_of_work_of_its_own_and_is_woken_with_what_came_of_it(hosts, tmp_path):
    lead = ScriptedLLM(_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"))
    member = ScriptedLLM([
        [more("open", OPEN), finish("tool_calls")],
        # Only waiting for it remains: the turn ends, with no report.
        END,
        _report("the header is fixed, with the two fonts the site uses"),
    ])
    scout = ScriptedLLM([_report("two fonts: Inter and Lora")])
    host, trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, {"PART-FONTS": scout, "header": member}))
    # No worktree can be made in this project. One that only reads waits for nobody, and is opened all the same.
    trees.unusable = "not a git repository"

    receipt = await _dispatch(host, "fix the header of the shop site")
    done = await wait_status(host, receipt.commission_id, "done")

    assert done.result_summary == "the header is fixed, with the two fonts the site uses"
    members = await host.ledger.members("Lan", "Shop site")
    opened = next(item for item in members if item.preset == "scout")
    opener = await host.ledger.get_session(done.session_id)
    # A member like any other: of the project, with the preset and the card it was opened with,
    # and nobody's task agent (the one that opened it is no leader).
    assert (opened.kind, opened.project, opened.duty, opened.parent_id) == ("line", "Shop site", "finds the fonts", None)
    assert opener.kind == "line" and opener.id != opened.id
    assert await _event_payloads(host, receipt.commission_id, "member_opened") == [
        {"session": opened.id, "name": opened.name, "preset": "scout", "changes_files": False}
    ]
    # What the one that opened it is told: who it is, and that it is woken with what comes of it.
    told = _said_to(member)
    assert f"Opened {opened.name} and gave it its brief." in told and "you are woken once" in told
    # One that only reads is in nobody's way in the project's directory: it starts at once.
    assert "it starts once your turn is over" not in told
    # Its work is the brief, as a note of the session that opened it: no word of the user's.
    brief = json.dumps([message for message in scout.requests[0] if message.get("role") == "user"])
    assert "Find which fonts the shop site uses. PART-FONTS" in brief and opener.name in brief
    # It works on a commission of its own, which is not the opener's.
    theirs = [item for item in await host.ledger.select(session_id=opened.id)]
    assert len(theirs) == 1 and theirs[0].id != receipt.commission_id and theirs[0].status == "done"
    assert theirs[0].source == "session" and theirs[0].parent_id is None
    # And the opener was woken with what came of it, before it reported.
    assert "two fonts: Inter and Lora" in json.dumps(member.requests[-1])


@pytest.mark.parametrize("beside", ["nothing else", "a question it asked being answered"])
async def test_a_session_that_waits_for_a_member_it_opened_is_not_told_that_all_it_started_is_over(hosts, tmp_path, monkeypatch, beside):
    monkeypatch.setattr(settings, "TEAM_STALL_SECONDS", 0.2)
    counted, count = _gate()
    found, find = _gate()
    lead = ScriptedLLM(_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"))
    member = ScriptedLLM([
        [call("subagent", {"description": "counts the pages", "prompt": "Count the pages. PART-COUNT"}), finish("tool_calls")],
        [more("open", OPEN), finish("tool_calls")],
        # It waits for both.
        END,
        # The count is back. The member it opened is not: it waits on.
        END,
        _report("the header is fixed, with the two fonts the site uses"),
    ])
    counter = ScriptedLLM([[count, say("3 pages"), finish()]])
    scout = ScriptedLLM([[find, *_report("two fonts: Inter and Lora")]])
    scripts = {"PART-COUNT": counter, "PART-FONTS": scout, "header": member}
    host, _trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, scripts))

    def at_rest() -> bool:
        live = host.task_agents._sessions.get(receipt.commission_id)
        return live is None or bool(live.idle)

    receipt = await _dispatch(host, "fix the header of the shop site")
    await wait_until(lambda: len(member.requests) >= 3 and len(scout.requests) == 1, what="both being at work")
    if beside == "a question it asked being answered":
        # A copy of another session answers a question it asked. With that at work the session
        # is kept open when its turn is over, and its commission does not rest: what leaves a
        # resting commission alone does not hold the reminder back here.
        asking = await host.ledger.get(receipt.commission_id)
        await host.ledger.create(
            lanlan_name="Lan", title="which port?", dispatch_text="which port?", user_text="", source="ask",
            route="task_agent", parent_id=receipt.commission_id, name="asked", project=asking.project,
        )
    counted.set()
    await wait_until(lambda: len(member.requests) >= 4 and at_rest(), what="the count being back, and the turn after it over")
    # Every task agent it started is over, and the commission stands: but not still. Longer
    # than a session is left alone before it is reminded of that.
    await asyncio.sleep(settings.TEAM_STALL_SECONDS * 4)

    # Not told to carry on or report: the member it opened is at work, and wakes it. (Told so,
    # it would report, and the commission would be over before what it waits for is back.)
    assert "Every task agent you started for this commission is over" not in _said_to(member)
    assert await _event_payloads(host, receipt.commission_id, "stall_reminded") == []
    stands = await host.ledger.get(receipt.commission_id)
    assert len(member.requests) == 4 and stands.status == "working"
    assert stands.resting is (beside == "nothing else")

    found.set()
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "the header is fixed, with the two fonts the site uses"
    assert "two fonts: Inter and Lora" in json.dumps(member.requests[-1])


@pytest.mark.parametrize("why", ["declined", "no brief", "too long", "no project", "full"])
async def test_no_member_is_opened_where_it_may_not_be(hosts, tmp_path, monkeypatch, why):
    arguments = dict(OPEN)
    if why == "no brief":
        arguments["brief"] = "   "
    if why == "too long":
        arguments["brief"] = "word " * (settings.SESSION_MESSAGE_MAX_TOKENS + 50)
    if why == "full":
        monkeypatch.setattr(settings, "PROJECT_MEMBERS_MAX", 1)
    member = ScriptedLLM([[more("open", arguments), finish("tool_calls")], _report("the header is fixed")])
    if why == "no project":
        host = _host(hosts, tmp_path, lambda spec: member)
    else:
        lead = ScriptedLLM(_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"))
        host, _trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, member))
    if why == "declined":
        # Asked as for any new member, and the user says no. (The first member was allowed.)
        allowed: list[str] = []
        check = host.task_agents._permissions.check

        async def once(commission_id: str, category: str, **kwargs: Any) -> Any:
            from nekopower.host.permissions import PermissionDecision

            if category == "open_session":
                allowed.append((kwargs.get("detail") or {}).get("tool", ""))
                if allowed[-1] == "open":
                    return PermissionDecision(False, "not now")
            return await check(commission_id, category, **kwargs)

        monkeypatch.setattr(host.task_agents._permissions, "check", once)

    receipt = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, receipt.commission_id, "done")

    refused = next(message["content"] for message in member.requests[1] if message.get("role") == "tool")
    expected = {
        "declined": "the user did not allow another member to be opened for this (not now)",
        "no brief": "open needs brief",
        "too long": "tokens long and",
        "no project": "this is for the lead or a member of a project",
        "full": "which is as many as it may have",
    }[why]
    assert expected in refused
    if why != "no project":
        # Nobody was made, and nothing was written to anybody.
        assert [item.preset for item in await host.ledger.members("Lan", "Shop site")] == ["worker"]
    if why == "declined":
        assert allowed == ["hand_over", "open"]


class _ReadsOnlyByNow:
    """A preset as it is read after it was changed to one that changes no files, for a session opened before that."""

    changes_files = False

    def __init__(self, real: Any) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


_AFTER = "it starts once your turn is over"


@pytest.mark.parametrize("place", ["none of its own", "none, and its opener's preset reads only by now", "a worktree of its own"])
async def test_a_member_that_changes_files_where_its_opener_does_starts_once_the_openers_turn_is_over(hosts, tmp_path, monkeypatch, place):
    holder: dict[str, Any] = {}

    async def preset_changed() -> None:
        # The opener's preset was changed while this run goes on, to one that changes no files.
        # The run has the tools it was opened with, and changes files all the same.
        manager = holder["host"].task_agents
        real = manager._template_of

        async def as_it_reads_now(session: Any) -> Any:
            found = await real(session)
            return _ReadsOnlyByNow(found) if session.kind == "line" else found

        monkeypatch.setattr(manager, "_template_of", as_it_reads_now)

    opening = [more("open", {**OPEN, "preset": "worker"}), finish("tool_calls")]
    lead = ScriptedLLM(_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"))
    member = ScriptedLLM([
        [preset_changed, *opening] if "reads only" in place else opening,
        # Only waiting for it remains: the turn ends, with no report.
        END,
        _report("the header is fixed, with the two fonts the site uses"),
    ])
    opened = ScriptedLLM([_report("two fonts: Inter and Lora")])
    host, trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, {"PART-FONTS": opened, "header": member}))
    holder["host"] = host
    if place != "a worktree of its own":
        # No worktree can be made in this project: both change files in its directory, one at a time.
        trees.unusable = "not a git repository"

    receipt = await _dispatch(host, "fix the header of the shop site")
    done = await wait_status(host, receipt.commission_id, "done")

    # Opened all the same, and told when it starts where it cannot work beside its opener.
    told = _said_to(member)
    assert "and gave it its brief" in told
    assert (_AFTER in told) is (place != "a worktree of its own")
    # Neither waited for the other in vain. The opener's commission rested once its turn was
    # over, and held no place in the directory; the member did its work, and what came of it
    # woke the opener, which reported then.
    assert done.result_summary == "the header is fixed, with the two fonts the site uses"
    assert "two fonts: Inter and Lora" in json.dumps(member.requests[-1])
    assert len(member.requests) == 3 and len(opened.requests) == 1


async def test_a_member_opened_by_one_that_had_to_do_without_a_worktree_starts_after_its_turn_as_well(hosts, tmp_path):
    lead = ScriptedLLM([
        *_hand_over(description="fixes the footer", brief="Fix it. PART-FOOTER"),
        *_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"),
    ])
    first = ScriptedLLM([_report("the footer is fixed")])
    second = ScriptedLLM([
        [more("open", {**OPEN, "preset": "worker"}), finish("tool_calls")],
        END,
        _report("the header is fixed, with the two fonts the site uses"),
    ])
    opened = ScriptedLLM([_report("two fonts: Inter and Lora")])
    scripts = {"PART-FONTS": opened, "PART-FOOTER": first, "PART-HEADER": second}
    host, trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, scripts))
    trees.unusable = "not a git repository"

    for part in ("footer", "header"):
        receipt = await _dispatch(host, f"fix the {part} of the shop site")
        done = await wait_status(host, receipt.commission_id, "done")

    # The second member is one that is to work in a worktree of its own, beside the first. None
    # could be made for this commission: it changed files in the project's directory, as the
    # first does. So does the one it opens: told so by where it works now, not by its seat.
    seats = sorted((member.preset, member.seat) for member in await host.ledger.members("Lan", "Shop site"))
    assert seats == [("worker", ""), ("worker", "tree"), ("worker", "tree")]
    assert _AFTER in _said_to(second)
    assert done.result_summary == "the header is fixed, with the two fonts the site uses"
    assert "two fonts: Inter and Lora" in json.dumps(second.requests[-1])


async def test_a_member_whose_brief_could_not_be_handed_to_it_is_removed_and_the_call_counts_as_failed(hosts, tmp_path, monkeypatch):
    lead = ScriptedLLM(_hand_over(description="fixes the header", brief="Fix it. PART-HEADER"))
    member = ScriptedLLM([[more("open", OPEN), finish("tool_calls")], _report("the header is fixed")])
    host, _trees, _workdir = await _shop(hosts, tmp_path, _by_role(lead, member))

    async def refuses(session_id: str, payload: dict[str, Any], action: Any = None) -> dict[str, Any]:
        raise RuntimeError("you wrote 30 notes this hour")

    monkeypatch.setattr(host.task_agents, "_cb_session_send", refuses)

    receipt = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, receipt.commission_id, "done")

    # The empty member shell is removed immediately so it does not hold a project slot,
    # no member_opened event is emitted, and the opener is told why briefing failed.
    assert sorted(item.preset for item in await host.ledger.members("Lan", "Shop site")) == ["worker"]
    assert await _event_payloads(host, receipt.commission_id, "member_opened") == []
    said = next(message["content"] for message in member.requests[1] if message.get("role") == "tool")
    assert "its brief could not be handed to it (you wrote 30 notes this hour)" in said
    assert "empty member was removed" in said
    # As a call that failed: nothing was set going that could be waited for, so a turn that
    # ended with nothing said after it would be one that came to nothing (the runtime looks
    # past calls that failed when it tells whether only waiting remains).
    ends = [event.payload for event in await host.ledger.events(receipt.commission_id) if event.type == "tool_end"]
    assert [end["is_error"] for end in ends if end["tool_name"] == "more_tools"] == [True]


# ---------------------------------------------------------------------------
# What every request carries
# ---------------------------------------------------------------------------


def _head(
    disabled: set[str],
    body: str,
    *,
    top_level: bool,
    task_board_path: Path | None = None,
) -> tuple[int, dict[str, int]]:
    """Count what every request of such a session begins with: its system prompt and its tool definitions."""
    from nekopower.runtime.host import HOST_CALLS
    from nekopower.runtime.prompt import build_system_prompt
    from nekopower.runtime.protocol import RuntimeLimits
    from nekopower.runtime.tools import build_tools
    from nekopower.runtime.tools.base import SessionInbox, SpillStore, ToolContext
    from nekopower.runtime.tools.goal import GoalState
    from nekopower.runtime.tools.jobs import JobRegistry
    from nekopower.runtime.tools.todo import TodoState
    from utils.tokenize import count_tokens

    workdir = "C:/work/project"
    context = ToolContext(
        session_id="budget",
        workdir=Path(workdir),
        spill=SpillStore(Path(workdir) / "outputs"),
        host=SimpleNamespace(capabilities=frozenset(HOST_CALLS)),
        limits=RuntimeLimits(),
        supports_images=True,
        platform="win32",
        inbox=SessionInbox(),
        jobs=JobRegistry(lambda job: None),
        todos=TodoState(),
        goals=GoalState(default_rounds=20, max_rounds=100),
        emit_report=lambda payload: None,
        top_level=top_level,
        task_board_path=task_board_path,
    )
    tools = build_tools(context, disabled=disabled)
    system = build_system_prompt(
        tool_names=[tool.name for tool in tools], workdir=workdir, platform="win32", instructions=body or None
    )
    each = {
        tool.name: count_tokens(
            json.dumps({"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)}, ensure_ascii=False)
        )
        for tool in tools
    }
    return count_tokens(system) + sum(each.values()), each


def test_what_every_request_of_a_session_carries_stays_within_what_was_measured():
    from nekopower.host.task_agents import _CHILD_DISABLED_TOOLS
    from nekopower.host.templates import builtin_templates

    made = builtin_templates()
    not_a_leader = {"hand_over", "start_team"}
    # The system prompt (what every session is told, a paragraph for each tool, and what the
    # preset says of the role) and the tool definitions, on Windows, with every tool the host
    # carries out and a model that reads pictures; without what the host says of the project
    # and the task agents' space, which is the same on both sides of a change here.
    # Measured (with on-demand cron + tasks group in more_tools + optional active_form on todo_write
    # + read_image visual self-check guidance & top-level report.artifacts;
    # before more_tools in parentheses):
    # lead 10328 (12387), general 10455 (12529), worker 10548 (12622), scout 7388 (9471),
    # planner 7402 (9485), inspector 8629 (10712); started by another: worker 9398 (10741),
    # scout 7170 (8513); team member with shared task board: team worker 9419, team scout 7201.
    heads = {"lead": _head(set(made["boss"].withheld()), made["boss"].body, top_level=True)}
    for name in ("general", "worker", "scout", "planner", "inspector"):
        heads[name] = _head(set(made[name].withheld()) | not_a_leader, made[name].body, top_level=True)
    shared_board = Path("C:/work/project/tasks.json")
    for name in ("worker", "scout"):
        under = made[name].under(made["general"])
        child_disabled = set(under.withheld()) | not_a_leader | set(_CHILD_DISABLED_TOOLS)
        heads[f"child {name}"] = _head(child_disabled, under.body, top_level=False)
        team_disabled = child_disabled | ({"task_create", "task_update"} if name == "scout" else set())
        heads[f"team {name}"] = _head(team_disabled, under.body, top_level=False, task_board_path=shared_board)
    # With the group plugins (one line of more_tools, 75 tokens, for a session no other started
    # that may write): lead 10403, general 10530, worker 10623, inspector 8712 (83: without
    # plugin_create, said in the line); scout and planner (they read only) and started by
    # another (none of them has the group): as above.
    # With the optional ``topic`` parameter on ``note_lesson`` (+44 tokens for roles offered
    # ``note_lesson``): lead 10447, general 10574, worker 10667, child worker 9442, team worker 9463.
    # With ``report.artifacts`` saying that files other than pictures are taken too, and which (84
    # tokens, 34 before): lead 10517, general 10644, worker 10737, scout 7458, planner 7472,
    # inspector 8782; those started by another have no such parameter.
    most = {
        "lead": 10545, "general": 10672, "worker": 10765, "scout": 7486, "planner": 7500, "inspector": 8810,
        "child worker": 9470, "child scout": 7195, "team worker": 9490, "team scout": 7225,
    }
    assert {name: total for name, (total, _each) in heads.items() if total > most[name]} == {}

    # One tool starts a task agent. Measured: 709 (706 before: it says what the tool that
    # waited used to be for, that the result is brought and the turn ends).
    _total, each = heads["general"]
    assert each["subagent"] <= 715
    # more_tools, with a line for each of the six groups. Measured: 394 (319 before the group
    # plugins, 314 before cron, 293 with four groups); standalone child: 188 (181 before cron);
    # team worker with shared tasks group: 209; read-only team scout: 219.
    assert each["more_tools"] <= 400
    assert heads["child worker"][1]["more_tools"] <= 192
    assert heads["team worker"][1]["more_tools"] <= 214
    assert heads["team scout"][1]["more_tools"] <= 224
    # None of what it reaches is carried by a request until its group is asked for.
    assert not {"list_sessions", "read_session", "message_session", "ask_session", "schedule_wake", "cron"} & set(each)
    assert not {"list_agents", "send_message", "interrupt_agent", "wait_agent"} & set(each)
    assert not {"create_goal", "get_goal", "update_goal"} & set(each)
    assert not {"task_create", "task_update", "task_list", "task_get"} & set(each)


def test_a_group_is_read_whole_within_what_was_measured_and_the_hosts_notes_are_short():
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS
    from nekopower.runtime.tools.base import define_tool
    from nekopower.runtime.tools.host_tools import group_text
    from utils.tokenize import count_tokens

    async def nothing(args: dict[str, Any], call: Any) -> str:
        return ""

    def read(name: str) -> int:
        group = ON_DEMAND_GROUPS[name]
        tools = {tool: define_tool({"name": tool, **schema}, nothing) for tool, schema in group["tools"].items()}
        return count_tokens(group_text(name, group["guidance"], tools))

    # What comes into the conversation once, when a group is asked for. Measured: sessions
    # 1398 (1098 before on-demand cron tool), agents 396, goal 438, staff 1409 (1350 before
    # `plugin` of its tool project), tasks 738, plugins 790.
    most = {"sessions": 1410, "agents": 402, "goal": 445, "staff": 1420, "tasks": 750, "plugins": 800}
    assert {name: read(name) for name in ON_DEMAND_GROUPS if read(name) > most[name]} == {}
    # What the host says with a commission, each once. Measured: a report refused 76; the
    # sessions that may bear on it 94 and at most two lines of 280 together (with workdir); what a member
    # that changes no files is told 80; what opens a commission that was handed over 111.
    assert count_tokens(texts.AGENTS_STILL_AT_WORK.format(count=2, names="agent-1, agent-2")) <= 80
    assert count_tokens(words.RELATED_SESSIONS_NOTICE.format(nonce="0" * 16)) <= 98
    assert count_tokens(texts.MEMBER_CHANGES_NOTHING.format(preset="planner")) <= 85
    assert count_tokens(texts.TASK_AGENT_HANDED_OVER.format(nonce="0" * 16)) <= 115
    # What is added to a result brought to a session that stands at a question to the user
    # (only then). Measured: 40.
    assert count_tokens(words.NOT_THE_USERS_ANSWER) <= 42
    # What is added to what an opener is told where the member it opened starts after its
    # turn (only then). Measured: 28.
    assert count_tokens(texts.STAFF_OPENED_AFTER_YOUR_TURN) <= 30
    assert settings.RELATED_SESSIONS_SHOWN == 2 and settings.RELATED_SESSIONS_MAX_TOKENS <= 280


async def test_where_the_runtime_asks_first_only_a_change_to_who_works_on_a_project_is_put_to_the_user(hosts, tmp_path, monkeypatch):
    hold, wait = _gate()
    llm = ScriptedLLM([[wait, *_report("the chart is drawn")]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    receipt = await _dispatch(host, "draw a chart of the weather this week")
    await wait_until(lambda: len(llm.requests) == 1, what="the session being at work")
    manager = host.task_agents
    asked: list[tuple[str, bool]] = []

    async def staff(session_id: str, payload: dict[str, Any], *, ahead: bool = False) -> dict[str, Any]:
        asked.append((payload["tool"], ahead))
        return {}

    monkeypatch.setattr(manager, "_cb_staff", staff)

    async def rule(tool: str) -> dict[str, Any]:
        call = {"tool": "more_tools", "arguments": {"tool": tool, "arguments": {"member": "x", "reason": "y"}}}
        return await manager._rule_on_host_tool(receipt.commission_id, call)

    # dsh gives a call less than a minute, so what may wait for the user is asked ahead of the
    # call. Of what is reached through more_tools that is the group staff, and nothing else:
    # finding a session, a goal, or a look at the task agents it started waits for nobody.
    for tool in ("list_sessions", "read_session", "schedule_wake", "list_agents", "get_goal", "no_such_tool", ""):
        assert (await rule(tool))["allow"] is True
    assert asked == []
    for tool in ("merge", "open", "hand"):
        assert (await rule(tool))["allow"] is True
    assert asked == [("merge", True), ("open", True), ("hand", True)]
    # Reading a group asks nothing either.
    read = {"tool": "more_tools", "arguments": {"group": "staff"}}
    assert (await manager._rule_on_host_tool(receipt.commission_id, read))["allow"] is True and len(asked) == 3
    hold.set()
    await wait_status(host, receipt.commission_id, "done")
