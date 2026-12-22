"""The host's side of the limits of a commission in a runtime that does not report its tokens (``_cb_budget_work``).

The runtime measures how long the commission works and how many messages it
is sent (``nekopower/acp/limits.py``) and asks the host's ``budget`` with a
``work`` payload when either reaches the limit. The user is asked as for
tokens, by a question of its own; refused, the task agent is told to hand
over in one more turn, and asked again after that the commission is stuck.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from config.prompts import prompts_nekopower_brain as brain_texts
from nekopower.host.conversation import RecentConversation
from nekopower.host.task_agents.types import _WORK_REASON
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, let_go, make_host, scripted_runtime, wait_status


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _host(hosts: list[Any], tmp_path: Path, llm: Any) -> Any:
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: llm), task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(), conversation=RecentConversation(),
    )
    hosts.append(host)
    return host


async def _at_work(hosts: list[Any], tmp_path: Path) -> tuple[Any, str, str, asyncio.Event]:
    """A commission at work, held in its first model request until the returned event is set."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        entered.set()
        await release.wait()

    llm = ScriptedLLM([[hold, call("report", {"status": "ready", "summary": "done"}, "call-r"), finish("tool_calls")]])
    host = _host(hosts, tmp_path, llm)
    commission_id = (await host.dispatch("tidy the folder", lanlan_name="Lan", lang="en")).commission_id
    await asyncio.wait_for(entered.wait(), 20)
    session_id = host.task_agents._sessions[commission_id].session_id
    return host, commission_id, session_id, release


async def test_reaching_a_limit_of_work_asks_the_user_and_an_allowance_lets_it_go_on(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    asking = asyncio.ensure_future(
        host.task_agents._cb_budget(session_id, {"work": {"measure": "time", "used": 4 * 3600.0, "more": 4 * 3600.0}})
    )
    waiting = await wait_status(host, commission_id, "waiting_user")
    question = waiting.question()
    assert question["category"] == "work_time_limit" and question["detail"] == {"used": "4", "more": "4"}
    assert await host.answer(commission_id, "yes", choice="once")
    assert await asyncio.wait_for(asking, 20) == {"allow": True}
    # Opened again (in a session begun anew, say): nothing was refused of it.
    assert await host.task_agents._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True}
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


async def test_refused_it_hands_over_in_one_turn_and_is_stuck_after_that(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    work = {"work": {"measure": "messages", "used": 60, "more": 60}}
    asking = asyncio.ensure_future(host.task_agents._cb_budget(session_id, work))
    question = (await wait_status(host, commission_id, "waiting_user")).question()
    assert question["category"] == "work_message_limit" and question["detail"] == {"used": "60", "more": "60"}
    assert await host.answer(commission_id, "no", choice="deny")
    assert await asyncio.wait_for(asking, 20) == {"notice": brain_texts.TASK_AGENT_WORK_WIND_UP}
    kept = await host.ledger.get(commission_id)
    # On record for this commission alone: the work it is part of is not refused more tokens by it.
    assert kept.usage_refused == 0 and kept.wind_up_left == 0
    assert commission_id in host.task_agents._refused_work and commission_id not in host.task_agents._refused_more
    # Opened again in a session begun anew: what the user said holds, and it is stuck, not given more.
    assert await host.task_agents._cb_budget(session_id, {"work": {"standing": True}}) == {"stop": True}
    blocked = await wait_status(host, commission_id, "blocked")
    assert blocked.status_reason == _WORK_REASON and "time or of messages" in blocked.result_summary
    release.set()
    await let_go(host)


def test_the_question_and_the_notice_are_written_in_every_language() -> None:
    for texts in brain_texts.PERMISSION_CATEGORY_TEXTS.values():
        for category in ("work_time_limit", "work_message_limit"):
            assert "{used}" in texts[category] and "{more}" in texts[category]
            assert texts[category].format(used="4", more="4")
    assert set(brain_texts.WORK_LIMIT_STOPPED_TEXT) == set(brain_texts.USAGE_LIMIT_STOPPED_TEXT)
