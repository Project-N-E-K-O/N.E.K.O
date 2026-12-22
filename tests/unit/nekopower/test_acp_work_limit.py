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
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    scripted_runtime,
    wait_status,
    wait_until,
)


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


async def test_an_agent_that_goes_while_the_user_is_asked_for_more_leaves_no_question_behind(hosts, tmp_path, monkeypatch) -> None:
    """The question the host asks the user at a limit is taken back when the agent's process goes (the run ends in an error)."""
    import os
    import sys

    from config import nekopower_settings
    from nekopower import runtime_drivers
    from nekopower.acp.catalog import Detect, Kind
    from nekopower.acp.driver import AcpLaunch
    from nekopower.acp.provider import AcpKindDriver

    fake = Path(__file__).with_name("fake_acp.py")
    home = tmp_path / "agent-home"

    class FakeKind(AcpKindDriver):
        """A kind of the catalog whose program is the fake agent."""

        def installed(self) -> bool:
            return True

        def launch(self) -> Any:
            # Its answer takes longer than the time the commission may work.
            return AcpLaunch(argv=(sys.executable, str(fake)), env={"FAKE_ACP_HOME": str(home), "FAKE_ACP_ECHO_SECONDS": "30"})

    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none")
    driver = FakeKind(kind, environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), driver))
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    waiting = await wait_status(host, commission_id, "waiting_user", timeout=30)
    assert waiting.question()["category"] == "work_time_limit"
    # The user has not answered when the agent's process goes.
    runtime = host.task_agents.runtime_instance("fake")
    session_id = host.task_agents._sessions[commission_id].session_id
    runtime._sessions[session_id].process.connection.kill()

    async def moved_on() -> bool:
        commission = await host.ledger.get(commission_id)
        return commission is not None and commission.status != "waiting_user"

    await wait_until(moved_on, timeout=20, what="the commission leaving its question")
    kept = await host.ledger.get(commission_id)
    # Not left at a question nobody can answer usefully: it failed with its run.
    assert (kept.status, kept.question()) == ("failed", None)

    def asking_over() -> bool:
        lock = host.task_agents._usage_asks.get(commission_id)
        return lock is None or not lock.locked()

    # The host's asking is over (a moment after: it hears the question was taken back), holding no next one up,
    # and nothing of it is left as the user's refusal once the commission is over.
    await wait_until(asking_over, timeout=5, what="the host's asking being over")
    assert commission_id not in host.task_agents._refused_work
    await let_go(host)
