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

"""Usage refusal and wind-up persistence across resting and host restarts."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest

import config.nekopower_settings as settings
from config.prompts import prompts_nekopower_brain as brain_texts
from nekopower.host.conversation import RecentConversation
from nekopower.host.ledger import Ledger
from nekopower.host.task_agents.types import _USAGE_REASON
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    outbox,
    scripted_runtime,
    scripts_by_commission,
    wait_status,
    wait_until,
)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


@pytest.fixture(autouse=True)
def _quick(monkeypatch: Any) -> None:
    """Keep wake coalescing and retries short in tests."""
    monkeypatch.setattr("config.nekopower_settings.WAKE_COALESCE_SECONDS", 0.0)
    monkeypatch.setattr("config.nekopower_settings.WAKE_MIN_DELAY_SECONDS", 3600.0)
    monkeypatch.setattr("config.nekopower_settings.WAKE_HELD_RETRY_SECONDS", 0.05)


def _host(hosts: list[Any], tmp_path: Path, llm: Any, **kwargs: Any) -> Any:
    pick = llm if callable(llm) else (lambda spec: llm)
    kwargs.setdefault("task_agent_model", fake_model)
    kwargs.setdefault("decision_llm", FakeDecisionLLM())
    kwargs.setdefault("conversation", RecentConversation())
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(pick), **kwargs)
    hosts.append(host)
    return host


async def _dispatch(host: Any, text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "en")
    return await host.dispatch(text, **kwargs)


def _used(prompt: int, completion: int) -> Any:
    from utils.llm_client import LLMStreamChunk

    return LLMStreamChunk(
        content="",
        usage_metadata={
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    )


def _wake(note: str = "check deployment", delay: int = 3600, call_id: str = "call-wake") -> Any:
    return call(
        "more_tools",
        {"tool": "schedule_wake", "arguments": {"delay_seconds": delay, "note": note}},
        call_id,
    )


def _report(status: str = "ready", summary: str = "done", call_id: str = "call-report") -> list[Any]:
    return [call("report", {"status": status, "summary": summary}, call_id), finish("tool_calls")]


def _gate() -> tuple[asyncio.Event, Any]:
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    return release, wait


def _user_messages(request: list[dict[str, Any]]) -> list[str]:
    return [
        str(message.get("content") or "")
        for message in request
        if message.get("role") == "user"
    ]


async def _resting(host: Any, commission_id: str) -> bool:
    commission = await host.ledger.get(commission_id)
    return commission is not None and commission.resting


async def _asked(host: Any, commission_id: str) -> dict[str, Any]:
    waiting = await wait_status(host, commission_id, "waiting_user")
    return waiting.question()


async def _trigger_wake_now(host: Any, commission_id: str) -> None:
    [wake] = await host.ledger.wakes_pending(commission_id=commission_id)
    await host.ledger.run(
        lambda conn: conn.execute("UPDATE wake_requests SET due_at = 0 WHERE id = ?", (wake.id,)) and None
    )


async def test_resting_commission_keeps_usage_refusal_in_same_process(hosts, tmp_path, monkeypatch):
    """_settle_hold on a resting commission keeps refusal/wind-up state so same-process wake skips asking."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 3)

    llm = ScriptedLLM(
        [
            [_wake("check whether deployment is done"), _used(500, 100), finish("tool_calls")],
            [say("Waiting for the wake."), _used(500, 100), finish()],
            # Woken in the same process: 2 remaining wrap-up requests, 3rd stops as blocked.
            [call("glob", {"pattern": "*.a"}, "call-w1"), _used(100, 10), finish("tool_calls")],
            [call("glob", {"pattern": "*.b"}, "call-w2"), _used(100, 10), finish("tool_calls")],
            [call("glob", {"pattern": "*.c"}, "call-w3"), _used(100, 10), finish("tool_calls")],
        ]
    )
    host = _host(hosts, tmp_path, llm)
    original_settle = host.task_agents._settle_hold
    seeded_before_settle = False

    async def seed_refusal_before_resting_settle(session_id: str) -> None:
        nonlocal seeded_before_settle
        cid = host.task_agents._held_by.get(session_id)
        if not seeded_before_settle and cid is not None:
            row = await host.ledger.get(cid)
            if row is not None and row.resting:
                seeded_before_settle = True
                await host.ledger.note_usage_refusal(cid, wind_up_left=2)
                host.task_agents._refused_more.add(cid)
                host.task_agents._winding_up[cid] = 2
                host.task_agents._usage_asks[cid] = asyncio.Lock()
        await original_settle(session_id)

    monkeypatch.setattr(host.task_agents, "_settle_hold", seed_refusal_before_resting_settle)

    root = (await _dispatch(host, "deploy the site")).commissions[0]
    await wait_until(lambda: _resting(host, root.id), what="commission entering rest")
    await let_go(host)

    # _settle_hold released the session hold for resting, yet kept both memory and ledger refusal state.
    assert seeded_before_settle is True
    assert root.id not in host.task_agents._held_by.values()
    assert root.id in host.task_agents._refused_more
    assert host.task_agents._winding_up[root.id] == 2
    assert root.id in host.task_agents._usage_asks
    resting_row = await host.ledger.get(root.id)
    assert resting_row is not None and resting_row.resting
    assert (resting_row.usage_refused, resting_row.wind_up_left) == (1, 2)

    await _trigger_wake_now(host, root.id)
    host.wakes.kick()

    stuck = await wait_status(host, root.id, "blocked")
    await let_go(host)
    # 2 initial requests + 2 remaining wrap-up requests; 3rd woken request stopped without re-asking.
    assert len(llm.requests) == 4
    assert await outbox(host, "question") == []
    assert _user_messages(llm.requests[2])[-1] == brain_texts.TASK_AGENT_USAGE_WIND_UP.format(requests=2)
    assert stuck.status_reason == _USAGE_REASON
    # Once ended, both persisted columns and in-memory tracking are cleared.
    assert stuck.usage_refused == 0 and stuck.wind_up_left is None
    assert host.task_agents._refused_more == set()
    assert host.task_agents._winding_up == {}
    assert host.task_agents._usage_asks == {}


async def test_child_usage_refusal_persists_on_root_and_parent_winds_up_without_reasking(hosts, tmp_path, monkeypatch):
    """When a child triggers refusal while its parent idles, root persists usage_refused and winds up unasked."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 2)
    child_may_start = asyncio.Event()

    async def wait_for_parent_idle() -> None:
        await child_may_start.wait()

    scripts = {
        "deploy the site": ScriptedLLM(
            [
                [
                    call("subagent", {"description": "check logs", "prompt": "inspect build logs"}, "call-sub"),
                    _used(400, 100),
                    finish("tool_calls"),
                ],
                [say("Waiting for the child."), _used(100, 50), finish()],
                # Resumed with child's blocked report: must enter wind-up immediately without asking again.
                [
                    call("report", {"status": "blocked", "summary": "handed over after child refusal"}, "call-parent-end"),
                    _used(100, 20),
                    finish("tool_calls"),
                ],
            ]
        ),
        "inspect build logs": ScriptedLLM(
            [
                [
                    wait_for_parent_idle,
                    call("glob", {"pattern": "*.log"}, "call-child-1"),
                    _used(600, 100),
                    finish("tool_calls"),
                ],
                [
                    call("report", {"status": "blocked", "summary": "child stopped at budget"}, "call-child-end"),
                    _used(100, 10),
                    finish("tool_calls"),
                ],
            ]
        ),
    }
    host = _host(hosts, tmp_path, scripts_by_commission(scripts))

    root = (await _dispatch(host, "deploy the site")).commissions[0]
    await wait_until(
        lambda: root.id in host.task_agents._sessions and host.task_agents._sessions[root.id].idle,
        what="parent becoming idle while waiting for child",
    )
    (child,) = await host.ledger.select(parent_id=root.id)
    child_may_start.set()

    question = await _asked(host, child.id)
    assert question["category"] == "usage_limit"
    # Drain the single usage-limit question before denying so we can verify no second question is sent.
    await outbox(host, "question")
    assert await host.answer(child.id, "no", choice="deny")

    stuck_parent = await wait_status(host, root.id, "blocked")
    await let_go(host)
    assert stuck_parent.result_summary == "handed over after child refusal"
    assert await outbox(host, "question") == []
    assert _user_messages(scripts["deploy the site"].requests[2])[-1] == brain_texts.TASK_AGENT_USAGE_WIND_UP.format(
        requests=2
    )
    assert stuck_parent.usage_refused == 0 and stuck_parent.wind_up_left is None
    assert (await host.ledger.get(child.id)).wind_up_left is None
    assert host.task_agents._refused_more == set()
    assert host.task_agents._winding_up == {}


async def test_budget_callback_persists_wind_up_left_on_refusal_and_each_step(hosts, tmp_path, monkeypatch):
    """Real _cb_budget refusal and each _wind_up_step decrement persist wind_up_left while still working."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 3)

    entered = [asyncio.Event(), asyncio.Event(), asyncio.Event()]
    gates = [_gate(), _gate(), _gate()]

    def _pause(idx: int) -> Any:
        async def _wait() -> None:
            entered[idx].set()
            await gates[idx][1]()

        return _wait

    llm = ScriptedLLM(
        [
            [call("glob", {"pattern": "*.a"}, "call-1"), _used(900, 200), finish("tool_calls")],
            [_pause(0), call("glob", {"pattern": "*.b"}, "call-2"), _used(100, 10), finish("tool_calls")],
            [_pause(1), call("glob", {"pattern": "*.c"}, "call-3"), _used(100, 10), finish("tool_calls")],
            [_pause(2), call("glob", {"pattern": "*.d"}, "call-4"), _used(100, 10), finish("tool_calls")],
            [call("glob", {"pattern": "*.e"}, "call-5"), _used(100, 10), finish("tool_calls")],
        ]
    )
    host = _host(hosts, tmp_path, llm)
    cid = (await _dispatch(host, "tidy the folder")).commission_id

    question = await _asked(host, cid)
    assert question["category"] == "usage_limit"
    assert await host.answer(cid, "no", choice="deny")

    # Request 2 is the 1st of 3 wind-up requests: DB wind_up_left must be persisted as 2 while working.
    await wait_until(lambda: entered[0].is_set(), what="first wind-up request entering")
    row_step1 = await host.ledger.get(cid)
    assert row_step1 is not None and row_step1.status == "working"
    assert row_step1.usage_refused == 1 and row_step1.wind_up_left == 2
    assert host.task_agents._winding_up[cid] == 2
    gates[0][0].set()

    # Request 3 is the 2nd of 3 wind-up requests: _wind_up_step must persist wind_up_left == 1.
    await wait_until(lambda: entered[1].is_set(), what="second wind-up request entering")
    row_step2 = await host.ledger.get(cid)
    assert row_step2 is not None and row_step2.status == "working"
    assert row_step2.usage_refused == 1 and row_step2.wind_up_left == 1
    assert host.task_agents._winding_up[cid] == 1
    gates[1][0].set()

    # Request 4 is the 3rd of 3 wind-up requests: _wind_up_step must persist wind_up_left == 0.
    await wait_until(lambda: entered[2].is_set(), what="third wind-up request entering")
    row_step3 = await host.ledger.get(cid)
    assert row_step3 is not None and row_step3.status == "working"
    assert row_step3.usage_refused == 1 and row_step3.wind_up_left == 0
    assert host.task_agents._winding_up[cid] == 0
    gates[2][0].set()

    # Before request 5, _wind_up_step sees 0 left and ends the commission as blocked.
    blocked = await wait_status(host, cid, "blocked")
    await let_go(host)
    assert len(llm.requests) == 4
    assert blocked.status_reason == _USAGE_REASON
    assert blocked.usage_refused == 0 and blocked.wind_up_left is None
    assert host.task_agents._refused_more == set()
    assert host.task_agents._winding_up == {}


async def test_resting_commission_keeps_wind_up_left_across_host_restart(hosts, tmp_path, monkeypatch):
    """Persisted usage_refused and wind_up_left survive rest + host restart with exact remaining steps."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 3)

    first_llm = ScriptedLLM(
        [
            [_wake("check deployment"), _used(500, 100), finish("tool_calls")],
            [say("Waiting for the wake."), _used(500, 100), finish()],
        ]
    )
    first = _host(hosts, tmp_path, first_llm)
    receipt = await _dispatch(first, "deploy the site")
    await wait_until(lambda: _resting(first, receipt.commission_id), what="commission coming to rest")
    await let_go(first)

    # Record refusal with 2 wrap-up requests left while resting, then shut down the host completely.
    standing = await first.ledger.note_usage_refusal(receipt.commission_id, wind_up_left=2)
    assert standing is not None and standing.refused is True and standing.wind_up_left == 2
    await first.shutdown()
    hosts.remove(first)

    # Fresh host on the same database: empty in-memory refusal and wind-up sets.
    second_llm = ScriptedLLM(
        [
            [call("glob", {"pattern": "*.a"}, "call-w1"), _used(100, 10), finish("tool_calls")],
            [call("glob", {"pattern": "*.b"}, "call-w2"), _used(100, 10), finish("tool_calls")],
            [call("glob", {"pattern": "*.c"}, "call-w3"), _used(100, 10), finish("tool_calls")],
        ]
    )
    second = _host(hosts, tmp_path, second_llm)
    assert second.task_agents._refused_more == set()
    assert second.task_agents._winding_up == {}

    kept = await second.ledger.get(receipt.commission_id)
    assert kept is not None
    assert (kept.status, kept.resting, kept.usage_refused, kept.wind_up_left) == ("working", True, 1, 2)

    await _trigger_wake_now(second, receipt.commission_id)
    second.start()

    blocked = await wait_status(second, receipt.commission_id, "blocked")
    await let_go(second)

    # Only the 2 remaining wrap-up requests ran; the 3rd was stopped without asking the user.
    assert len(second_llm.requests) == 2
    assert await outbox(second, "question") == []
    assert _user_messages(second_llm.requests[0])[-1] == brain_texts.TASK_AGENT_USAGE_WIND_UP.format(requests=2)
    assert blocked.status_reason == _USAGE_REASON
    assert blocked.usage_refused == 0 and blocked.wind_up_left is None
    assert second.task_agents._refused_more == set()
    assert second.task_agents._winding_up == {}


async def test_resting_commission_with_zero_wind_up_left_blocks_immediately_after_restart(hosts, tmp_path, monkeypatch):
    """When wind_up_left == 0 was persisted before restart, waking stops immediately with 0 requests."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)

    first_llm = ScriptedLLM(
        [
            [_wake("check deployment"), _used(500, 100), finish("tool_calls")],
            [say("Waiting for the wake."), _used(500, 100), finish()],
        ]
    )
    first = _host(hosts, tmp_path, first_llm)
    receipt = await _dispatch(first, "deploy the site")
    await wait_until(lambda: _resting(first, receipt.commission_id), what="commission coming to rest")
    await let_go(first)

    await first.ledger.note_usage_refusal(receipt.commission_id, wind_up_left=0)
    await first.shutdown()
    hosts.remove(first)

    second_llm = ScriptedLLM([_report("ready", "should never execute")])
    second = _host(hosts, tmp_path, second_llm)
    await _trigger_wake_now(second, receipt.commission_id)
    second.start()

    blocked = await wait_status(second, receipt.commission_id, "blocked")
    await let_go(second)

    assert len(second_llm.requests) == 0
    assert await outbox(second, "question") == []
    assert blocked.status_reason == _USAGE_REASON
    assert blocked.usage_refused == 0 and blocked.wind_up_left is None


async def test_resting_commission_with_refused_root_enters_wind_up_without_asking_after_restart(
    hosts, tmp_path, monkeypatch
):
    """When usage_refused=1 and wind_up_left=None survive restart, waking skips asking and starts wind-up."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 2)

    first_llm = ScriptedLLM(
        [
            [_wake("check deployment"), _used(500, 100), finish("tool_calls")],
            [say("Waiting for the wake."), _used(500, 100), finish()],
        ]
    )
    first = _host(hosts, tmp_path, first_llm)
    receipt = await _dispatch(first, "deploy the site")
    await wait_until(lambda: _resting(first, receipt.commission_id), what="commission coming to rest")
    await let_go(first)

    # Refusal noted on root without a wind_up_left yet (e.g. a child triggered refusal before root ran).
    standing = await first.ledger.note_usage_refusal(receipt.commission_id)
    assert standing is not None and standing.refused is True and standing.wind_up_left is None
    await first.shutdown()
    hosts.remove(first)

    second_llm = ScriptedLLM(
        [
            [
                call("report", {"status": "blocked", "summary": "handed over cleanly"}, "call-w1"),
                _used(100, 10),
                finish("tool_calls"),
            ]
        ]
    )
    second = _host(hosts, tmp_path, second_llm)
    await _trigger_wake_now(second, receipt.commission_id)
    second.start()

    blocked = await wait_status(second, receipt.commission_id, "blocked")
    await let_go(second)

    assert len(second_llm.requests) == 1
    assert await outbox(second, "question") == []
    assert _user_messages(second_llm.requests[0])[-1] == brain_texts.TASK_AGENT_USAGE_WIND_UP.format(requests=2)
    assert blocked.result_summary == "handed over cleanly"
    assert blocked.usage_refused == 0 and blocked.wind_up_left is None
    assert second.task_agents._refused_more == set()
    assert second.task_agents._winding_up == {}


async def test_aborting_resting_commission_clears_persisted_and_in_memory_usage_refusal(hosts, tmp_path, monkeypatch):
    """Cancelling a resting commission (not in _sessions or _held_by) clears both DB and memory."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)

    llm = ScriptedLLM(
        [
            [_wake("check deployment"), _used(500, 100), finish("tool_calls")],
            [say("Waiting for the wake."), _used(500, 100), finish()],
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "deploy the site")
    cid = receipt.commission_id
    await wait_until(lambda: _resting(host, cid), what="commission coming to rest")
    await let_go(host)

    # Confirm the resting commission neither holds a runtime session nor holds its session lock.
    assert cid not in host.task_agents._sessions
    assert cid not in host.task_agents._held_by.values()

    await host.ledger.note_usage_refusal(cid, wind_up_left=2)
    host.task_agents._refused_more.add(cid)
    host.task_agents._winding_up[cid] = 2
    host.task_agents._usage_asks[cid] = asyncio.Lock()

    await host.abort(cid)
    cancelled = await wait_status(host, cid, "cancelled")
    await let_go(host)

    assert cancelled.usage_refused == 0 and cancelled.wind_up_left is None
    assert cid not in host.task_agents._refused_more
    assert cid not in host.task_agents._winding_up
    assert cid not in host.task_agents._usage_asks


async def test_resuming_blocked_commission_starts_a_new_round_and_asks_fresh(hosts, tmp_path, monkeypatch):
    """Taking up a blocked commission after a refused round starts a fresh round and asks again."""
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_LIMIT_TOKENS", 1_000)
    monkeypatch.setattr(settings, "TASK_AGENT_USAGE_WIND_UP_REQUESTS", 2)

    llm = ScriptedLLM(
        [
            [call("glob", {"pattern": "*.none"}, "call-1"), _used(900, 200), finish("tool_calls")],
            [
                call("report", {"status": "blocked", "summary": "half done"}, "call-2"),
                _used(100, 20),
                finish("tool_calls"),
            ],
            [
                call("report", {"status": "ready", "summary": "all done"}, "call-3"),
                _used(100, 20),
                finish("tool_calls"),
            ],
        ]
    )
    host = _host(hosts, tmp_path, llm)
    cid = (await _dispatch(host, "sort the photos")).commission_id
    await _asked(host, cid)
    assert await host.answer(cid, "no", choice="deny")

    blocked = await wait_status(host, cid, "blocked")
    await let_go(host)
    assert blocked.usage_refused == 0 and blocked.wind_up_left is None

    # Even if a stale DB value lingered on a blocked row, resuming transitions out of ENDED_STATUSES and clears it.
    await host.ledger.run(
        lambda conn: conn.execute(
            "UPDATE commissions SET usage_refused = 1, wind_up_left = 1 WHERE id = ?", (cid,)
        )
        and None
    )

    assert await host.tell(cid, "finish the rest")
    question = await _asked(host, cid)
    assert question["category"] == "usage_limit"
    reopened = await host.ledger.get(cid)
    assert reopened is not None and reopened.usage_refused == 0 and reopened.wind_up_left is None

    assert await host.answer(cid, "yes", choice="once")
    done = await wait_status(host, cid, "done")
    assert done.result_summary == "all done"


async def test_ledger_usage_refusal_and_allow_usage_invariants(tmp_path):
    """Verify Ledger state-table invariants U0-U6 for usage_refused and wind_up_left."""
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        root, _ = await ledger.create(
            lanlan_name="Lan",
            title="root task",
            dispatch_text="do root work",
            user_text="do root work",
            source="dispatch",
            route="task_agent",
        )
        child, _ = await ledger.create(
            lanlan_name="Lan",
            title="child task",
            dispatch_text="do child work",
            user_text="",
            source="task_agent",
            route="task_agent",
            parent_id=root.id,
        )
        await ledger.transition(root.id, "working", reason="started")
        await ledger.transition(child.id, "working", reason="started")
        await ledger.add_usage(commission_id=child.id, tokens_in=1_200)

        # U0: child refusal sets usage_refused=1 on root and wind_up_left on child only.
        standing_child = await ledger.note_usage_refusal(child.id, wind_up_left=2)
        assert standing_child is not None
        assert (standing_child.root, standing_child.refused, standing_child.wind_up_left) == (root.id, True, 2)
        standing_root = await ledger.usage_standing(root.id)
        assert standing_root is not None
        assert (standing_root.refused, standing_root.wind_up_left) == (True, None)

        # U1: set_usage_wind_up decrements live commission.
        assert await ledger.set_usage_wind_up(child.id, 1) is True
        assert (await ledger.get(child.id)).wind_up_left == 1

        # U3: resting round trip working -> queued -> working preserves both columns.
        await ledger.note_usage_refusal(root.id, wind_up_left=2)
        await ledger.transition(root.id, "queued", reason="woken")
        await ledger.transition(root.id, "working", reason="resumed")
        root_after_wake = await ledger.get(root.id)
        assert root_after_wake is not None
        assert (root_after_wake.usage_refused, root_after_wake.wind_up_left) == (1, 2)

        # U4: allow_usage clears usage_refused on root and wind_up_left across the whole tree.
        allowed = await ledger.allow_usage(child.id, 1_000)
        assert allowed is not None and allowed.refused is False and allowed.wind_up_left is None
        assert (await ledger.get(root.id)).usage_refused == 0
        assert (await ledger.get(root.id)).wind_up_left is None
        assert (await ledger.get(child.id)).wind_up_left is None

        # Child ending clears child wind_up_left without clearing root's usage_refused.
        await ledger.note_usage_refusal(child.id, wind_up_left=2)
        await ledger.transition(child.id, "blocked", reason="stopped")
        assert (await ledger.get(child.id)).wind_up_left is None
        assert (await ledger.get(root.id)).usage_refused == 1
        # Ended commissions refuse new wind_up_left writes.
        assert await ledger.set_usage_wind_up(child.id, 3) is False
        assert (await ledger.get(child.id)).wind_up_left is None

        # U5: ending root clears both usage_refused and wind_up_left.
        await ledger.note_usage_refusal(root.id, wind_up_left=1)
        await ledger.transition(root.id, "blocked", reason="done winding up")
        root_ended = await ledger.get(root.id)
        assert root_ended is not None and root_ended.usage_refused == 0 and root_ended.wind_up_left is None

        # note_usage_refusal on an already-ended root is a no-op.
        after_ended = await ledger.note_usage_refusal(root.id, wind_up_left=2)
        assert after_ended is not None and after_ended.refused is False and after_ended.wind_up_left is None

        # Insert path rejects reserved usage-limit fields.
        for field_name, field_value in (("usage_allowed", 100), ("usage_refused", 1), ("wind_up_left", 2)):
            with pytest.raises(ValueError, match="usage-limit fields"):
                await ledger.create(
                    lanlan_name="Lan",
                    title="bad insert",
                    dispatch_text="bad insert",
                    user_text="bad insert",
                    source="dispatch",
                    route="task_agent",
                    **{field_name: field_value},
                )
    finally:
        await ledger.close()


async def test_ledger_v20_upgrade_adds_usage_refusal_columns_in_place(tmp_path):
    """Opening an existing v20 DB lacking usage_refused/wind_up_left adds both via _add_columns."""
    db_path = tmp_path / "v20-legacy.db"
    first = Ledger(db_path)
    commission, _ = await first.create(
        lanlan_name="Lan",
        title="legacy task",
        dispatch_text="do legacy work",
        user_text="do legacy work",
        source="dispatch",
        route="task_agent",
    )
    await first.close()

    # Simulate a pre-PR v20 database without the two new columns.
    conn = sqlite3.connect(db_path)
    try:
        cols = [
            row[1]
            for row in conn.execute("PRAGMA table_info(commissions)").fetchall()
            if row[1] not in ("usage_refused", "wind_up_left")
        ]
        col_list = ", ".join(cols)
        conn.execute(f"CREATE TABLE commissions_old AS SELECT {col_list} FROM commissions")
        conn.execute("DROP TABLE commissions")
        conn.execute("ALTER TABLE commissions_old RENAME TO commissions")
        conn.execute("PRAGMA user_version = 20")
        conn.commit()
    finally:
        conn.close()

    reopened = Ledger(db_path)
    try:
        row = await reopened.get(commission.id)
        assert row is not None
        assert row.usage_refused == 0 and row.wind_up_left is None
        version = await reopened.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
        assert version == 20
        await reopened.transition(commission.id, "working", reason="started")
        standing = await reopened.note_usage_refusal(commission.id, wind_up_left=2)
        assert standing is not None and standing.refused is True and standing.wind_up_left == 2
    finally:
        await reopened.close()
