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

"""The task brain: dispatch receipts, the second round, stopping, query."""

from __future__ import annotations

import asyncio
import json
import logging
import types
from typing import Any

import pytest

from config.nekopower_settings import DISPATCH_FIRST_ROUND_SECONDS as _SHIPPED_DISPATCH_FIRST_ROUND_SECONDS
from nekopower.host import call_audit
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    outbox,
    pick_plugin,
    scripted_runtime,
    wait_status,
    wait_until,
)
from tests.unit.nekopower.plugin_server_fake import (
    FakePluginServer,
    entry,
    failure,
    finish,
    plugin,
)


@pytest.fixture
def server(monkeypatch: Any) -> FakePluginServer:
    return FakePluginServer.install(monkeypatch)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _weather(server: FakePluginServer, handler: Any = None) -> None:
    async def today(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"sunny in {args.get('city', 'town')}"})

    server.add_plugin(
        plugin(
            "weather",
            "Weather lookups for any city",
            [entry("today", "Today's weather", llm_result_fields=[])],
            keywords=["天气", "weather"],
        ),
        today=handler or today,
    )


def _host(hosts: list[Any], tmp_path: Any, server: Any, llm: FakeDecisionLLM, **kwargs: Any) -> Any:
    host = make_host(tmp_path, server, decision_llm=llm, **kwargs)
    hosts.append(host)
    return host


async def _dispatch(host: Any, text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "zh")
    return await host.dispatch(text, **kwargs)


# ---------------------------------------------------------------------------
# Receipts of the first round
# ---------------------------------------------------------------------------


async def test_accepted_then_the_plugin_is_called_directly(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)

    source_ref = "conversation_input:" + "f" * 32
    receipt = await _dispatch(host, "查一下上海的天气", user_text="上海今天天气怎么样", conversation_id="conv-9",
                              source_message_ref=source_ref)

    assert receipt.kind == "accepted"
    assert receipt.model_calls == 0
    assert receipt.text("zh") == "已受理：查一下上海的天气"
    done = await wait_status(host, receipt.commission_id, "done")
    assert (done.route, done.plugin_id, done.entry_id) == ("plugin", "weather", "today")
    assert done.result_summary == "sunny in Shanghai"
    # One call, with the commission as the run's task and the user's words in _ctx.
    (call,) = server.calls
    assert call["task_id"] == receipt.commission_id
    assert call["args"]["city"] == "Shanghai"
    ctx = server.run_requests[0]["args"]["_ctx"]
    assert ctx["lanlan_name"] == "Lan"
    assert ctx["conversation_id"] == "conv-9"
    assert ctx["latest_user_request"] == "上海今天天气怎么样"
    await host.brain.settle()
    root, direct, plugin_call = await host.ledger.run(lambda db: call_audit.read_trace(db, done.id, now=host.ledger._clock()))
    assert (root["source_message_ref"], root["session_id"], root["status"]) == (source_ref, None, "done")
    assert direct["parent_call_id"] == root["call_id"] == done.id
    assert plugin_call["parent_call_id"] == direct["call_id"]
    assert plugin_call["run_id"] and plugin_call["target"] == "plugin:weather:today"
    assert "Shanghai" not in json.dumps([root, direct, plugin_call])
    # One fine selection in total for the whole dispatch.
    assert llm.tiers() == ["fine"]
    (report,) = await outbox(host, "task_result")
    assert report.payload["summary"] == "sunny in Shanghai"
    assert report.payload["task_id"] == receipt.commission_id


@pytest.mark.parametrize("finish", ["deny", "abort", "disable_plugins"])
async def test_direct_plugin_never_runs_after_decline_or_late_answer(server, hosts, tmp_path, finish):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    plugins_enabled = True
    host = _host(hosts, tmp_path, server, llm, plugins_enabled=lambda: plugins_enabled)
    await host.permission_store.set_mode("plugin_entry", "first_ask")
    receipt = await _dispatch(host, "查今天的天气")
    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    assert waiting.route == "plugin" and not waiting.session_id
    assert question["detail"]["capability"] == "plugin:weather:today"
    assert not server.run_requests
    if finish == "abort":
        await host.abort(waiting.id)
        assert not await host.answer(waiting.id, "", choice="once", question_id=question["id"])
    elif finish == "disable_plugins":
        plugins_enabled = False
        assert await host.answer(waiting.id, "", choice="once", question_id=question["id"])
    else:
        assert await host.answer(waiting.id, "", choice="deny", question_id=question["id"])
    await host.brain.settle()
    assert not server.run_requests and llm.tiers() == ["fine"]
    if finish == "disable_plugins":
        assert (await host.ledger.get(waiting.id)).status == "failed"
        (correction,) = await outbox(host, "correction")
        assert correction.payload["detail"] == "not_enabled"


async def test_the_result_is_stored_with_the_status_not_after_it(server, hosts, tmp_path, monkeypatch):
    # A report stored in a transaction of its own could be lost between the
    # two writes; the direct route stores it with the status change instead.
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)

    async def separate_write(*args, **kwargs):
        raise AssertionError("the report was written apart from the status change")

    monkeypatch.setattr(host.ledger, "outbox_add", separate_write)
    receipt = await _dispatch(host, "查一下上海的天气")

    await wait_status(host, receipt.commission_id, "done")
    (report,) = await outbox(host, "task_result")
    assert report.payload["task_id"] == receipt.commission_id


async def test_the_receipt_does_not_wait_for_the_second_round(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    llm.gate = asyncio.Event()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await asyncio.wait_for(_dispatch(host, "查一下上海的天气"), 2)

    # The fine selection has been asked for and has not answered yet.
    assert receipt.kind == "accepted"
    await wait_until(lambda: llm.count("fine") == 1, what="the fine selection being requested")
    assert (await host.ledger.get(receipt.commission_id)).status == "queued"
    assert server.calls == []
    llm.gate.set()
    await wait_status(host, receipt.commission_id, "done")


async def test_duplicate_receipt_names_the_one_under_way(server, hosts, tmp_path):
    release = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await release.wait()
        return finish({"reply": "sunny"})

    _weather(server, slow)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)
    first = await _dispatch(host, "查一下上海的天气", user_text="上海天气")
    await wait_status(host, first.commission_id, "working")

    second = await _dispatch(host, "查一下上海的天气", user_text="上海天气")

    assert second.kind == "duplicate"
    assert second.commission_id == first.commission_id
    assert second.text("zh") == "这件事已经在办了：查一下上海的天气（进行中）"
    assert len(await host.ledger.select()) == 1
    assert len(server.calls) == 1
    release.set()
    await wait_status(host, first.commission_id, "done")


async def test_no_capability_when_nothing_is_installed(server, hosts, tmp_path):
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "查一下上海的天气")

    assert (receipt.kind, receipt.reason) == ("no_capability", "not_installed")
    assert receipt.text("zh") == "办不了：没有装能办这件事的能力"
    assert llm.calls == []
    assert await host.ledger.select() == []


async def test_no_capability_when_plugins_are_installed_but_not_running(server, hosts, tmp_path):
    server.catalog.append(plugin("weather", "Weather", status="stopped"))
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    receipt = await _dispatch(host, "查一下上海的天气")

    assert (receipt.kind, receipt.reason) == ("no_capability", "not_enabled")


async def test_no_capability_when_the_plugin_switch_is_off(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), plugins_enabled=lambda: False)

    receipt = await _dispatch(host, "查一下上海的天气")

    assert (receipt.kind, receipt.reason) == ("no_capability", "not_enabled")


def _recording_tool(calls: list[str], name: str) -> Any:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        calls.append(name)
        return finish({"reply": f"{name} done"})

    return handler


def _mcp_notes(server: FakePluginServer, calls: list[str]) -> None:
    def tool(name: str) -> Any:
        return _recording_tool(calls, name)

    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                entry("mcp_github_create_issue", "Open an issue on github", name="[github] create_issue"),
                entry("mcp_notes_search", "Search the notes", name="[notes] search"),
                entry("call_tool", "Call any tool of any connected server", name="Call tool"),
            ],
            keywords=["github", "issue", "notes"],
        ),
        mcp_github_create_issue=tool("github"),
        mcp_notes_search=tool("notes"),
        call_tool=tool("call_tool"),
    )


async def test_visible_mcp_owner_change_during_direct_approval_stops_submission(server, hosts, tmp_path):
    registered = entry("mcp_team_docs_search", "Search docs", name="[team_docs] search")
    server.add_plugin(plugin("mcp_adapter", "MCP", [registered]), mcp_team_docs_search=_recording_tool([], "search"))
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", registered["id"])]))
    receipt = await _dispatch(host, "search docs")
    pending = await wait_status(host, receipt.commission_id, "waiting_user")
    assert pending.question()["category"] == "mcp_server"
    # The public entry ID remains valid for both spellings, but the approved server differs.
    registered["name"] = "[team] docs_search"
    host.catalog.invalidate()
    assert await host.answer(pending.id, "", choice="once", question_id=pending.question()["id"])
    await host.brain.settle()
    assert not server.run_requests and (await host.ledger.get(pending.id)).status == "failed"


async def test_generic_mcp_entry_is_not_offered_even_without_a_denied_server(server, hosts, tmp_path):
    _mcp_notes(server, [])
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_notes_search")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "allow", key="notes")
    receipt = await _dispatch(host, "search my notes")
    await host.brain.settle()
    offered = json.dumps(next(messages for tier, messages in llm.calls if tier == "fine"))
    assert "call_tool" not in offered and "mcp_notes_search" in offered
    assert (await host.ledger.get(receipt.commission_id)).status == "done"


async def test_a_denied_mcp_server_is_not_reached_by_a_dispatch(server, hosts, tmp_path):
    calls: list[str] = []
    _mcp_notes(server, calls)
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "deny", key="github")

    receipt = await _dispatch(host, "go open a github issue about the crash")
    await host.brain.settle()

    # The forbidden server's tool, and the entries that could reach any server,
    # are not offered; the other server's tool still is.
    offered = json.dumps(next(messages for tier, messages in llm.calls if tier == "fine"), ensure_ascii=False)
    assert "mcp_github_create_issue" not in offered
    assert "call_tool" not in offered
    assert "mcp_notes_search" in offered
    assert calls == []
    assert (await host.ledger.get(receipt.commission_id)).status == "failed"


async def test_an_mcp_server_denied_while_the_model_chooses_is_not_called(server, hosts, tmp_path):
    calls: list[str] = []
    _mcp_notes(server, calls)
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    llm.gate = asyncio.Event()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "go open a github issue about the crash")
    await wait_until(lambda: _asked(llm), what="the fine selection being asked")
    await host.permission_store.set_mode("mcp_server", "deny", key="github")
    llm.gate.set()
    await host.brain.settle()

    assert calls == []
    assert (await host.ledger.get(receipt.commission_id)).status == "failed"


async def test_a_server_allowed_on_its_own_is_reached_while_mcp_servers_are_denied(server, hosts, tmp_path):
    calls: list[str] = []
    _mcp_notes(server, calls)
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "deny")
    await host.permission_store.set_mode("mcp_server", "allow", key="github")

    receipt = await _dispatch(host, "go open a github issue about the crash")
    await host.brain.settle()

    # A server's own setting comes before the category's, as for the
    # task agents' calls through the gateway; the rest stay forbidden.
    offered = json.dumps(next(messages for tier, messages in llm.calls if tier == "fine"), ensure_ascii=False)
    assert "mcp_github_create_issue" in offered
    assert "mcp_notes_search" not in offered
    assert "call_tool" not in offered
    assert calls == ["github"]
    assert (await host.ledger.get(receipt.commission_id)).status == "done"


async def test_denying_the_unnamed_slot_leaves_named_servers_to_their_category(server, hosts, tmp_path):
    calls: list[str] = []
    _mcp_notes(server, calls)
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "deny", key="*")

    receipt = await _dispatch(host, "go open a github issue about the crash")
    pending = await wait_status(host, receipt.commission_id, "waiting_user")
    assert pending.question()["key"] == "github" and calls == []
    assert await host.answer(receipt.commission_id, "", choice="once")
    await host.brain.settle()

    # "*" is what a request naming no server reads: the entries that can reach
    # any server are left out, a named server's tool is not.
    offered = json.dumps(next(messages for tier, messages in llm.calls if tier == "fine"), ensure_ascii=False)
    assert "mcp_github_create_issue" in offered
    assert "call_tool" not in offered
    assert calls == ["github"]
    assert (await host.ledger.get(receipt.commission_id)).status == "done"


async def test_a_plugin_left_with_hidden_entries_only_is_not_offered(server, hosts, tmp_path):
    calls: list[str] = []
    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                entry("mcp_github_create_issue", "Open an issue on github", name="[github] create_issue"),
                entry("list_servers", "List the servers", metadata={"agent_hidden": True}),
            ],
            keywords=["github", "issue"],
        ),
        mcp_github_create_issue=_recording_tool(calls, "github"),
    )
    llm = FakeDecisionLLM(coarse=[], fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "deny", key="github")

    can = await host.query("can you open a github issue", lanlan_name="Lan", lang="en")
    receipt = await _dispatch(host, "go open a github issue about the crash")
    await host.brain.settle()

    # Nothing routable is left, so the query does not say it can be done and
    # the dispatch is not accepted only to be corrected later.
    assert can.can_do is not True
    assert receipt.kind == "no_capability"
    assert "fine" not in llm.tiers()
    assert calls == []


@pytest.mark.parametrize(
    "name",
    ["[github] create\nissue", "create issue on github"],
    ids=["line-break-in-name", "server-not-in-name"],
)
async def test_an_mcp_tool_whose_server_cannot_be_read_plainly_is_not_offered_past_a_deny(
    server, hosts, tmp_path, name
):
    calls: list[str] = []
    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                entry("mcp_github_create_issue", "Open an issue on github", name=name),
                entry("mcp_notes_search", "Search the notes", name="[notes] search"),
            ],
            keywords=["github", "issue", "notes"],
        ),
        mcp_github_create_issue=_recording_tool(calls, "github"),
        mcp_notes_search=_recording_tool(calls, "notes"),
    )
    llm = FakeDecisionLLM(fine=[pick_plugin("mcp_adapter", "mcp_github_create_issue")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("mcp_server", "deny", key="github")

    await _dispatch(host, "go open a github issue about the crash")
    await host.brain.settle()

    offered = json.dumps(next(messages for tier, messages in llm.calls if tier == "fine"), ensure_ascii=False)
    assert "mcp_github_create_issue" not in offered
    assert "mcp_notes_search" in offered
    assert calls == []


async def test_no_capability_when_permissions_forbid_plugins(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)
    await host.permission_store.set_mode("plugin_entry", "deny")

    receipt = await _dispatch(host, "查一下上海的天气")
    can = await host.query("能不能查天气", lanlan_name="Lan", lang="zh")

    # The plugin is installed, running and matches, and still is not used.
    assert (receipt.kind, receipt.reason) == ("no_capability", "denied")
    assert receipt.text("zh") == "办不了：权限设置里禁止了"
    assert (can.can_do, can.reason) == (False, "denied")
    assert llm.calls == []
    assert server.calls == []


async def test_no_capability_after_the_coarse_screen_finds_nothing(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(coarse=[])
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "zzz qqq")

    # The one case that waits for a model: nothing matched and no task agent.
    assert (receipt.kind, receipt.reason, receipt.model_calls) == ("no_capability", "no_match", 1)
    assert llm.tiers() == ["coarse"]
    assert await host.ledger.select() == []


async def test_switched_off_host_takes_nothing(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: False)

    receipt = await _dispatch(host, "查一下上海的天气")

    assert (receipt.kind, receipt.reason) == ("no_capability", "disabled")
    assert receipt.text("en") == "Cannot be done: NekoPower is switched off"
    # Not even the ledger file was opened.
    assert not host.ledger.opened


async def test_slow_first_round_answers_received_and_reports_the_conclusion(server, hosts, tmp_path, monkeypatch):
    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)
    _weather(server)
    llm = FakeDecisionLLM(coarse=[])
    llm.gate = asyncio.Event()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await asyncio.wait_for(_dispatch(host, "zzz qqq"), 2)

    assert receipt.kind == "received"
    assert receipt.text("zh") == "收下了，正在判断怎么办。"
    llm.gate.set()
    await wait_until(lambda: outbox(host, "receipt"), what="the late receipt")
    (late,) = await outbox(host, "receipt")
    assert late.payload["receipt"] == "no_capability"
    assert late.payload["text"] == "办不了：没有找到能办这件事的能力"
    assert late.payload["lanlan_name"] == "Lan"


async def test_slow_first_round_that_accepts_reports_the_acceptance_and_the_commission(
    server, hosts, tmp_path, monkeypatch
):
    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)
    _weather(server)
    llm = FakeDecisionLLM(coarse=["weather"], fine=[pick_plugin("weather", "today")])
    llm.gate = asyncio.Event()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await asyncio.wait_for(_dispatch(host, "zzz qqq"), 2)

    assert receipt.kind == "received"
    llm.gate.set()
    await wait_until(lambda: outbox(host, "receipt"), what="the late receipt")
    (late,) = await outbox(host, "receipt")
    (commission,) = await host.ledger.select()
    assert late.payload["receipt"] == "accepted"
    assert late.payload["task_id"] == commission.id
    assert late.payload["text"] == "已受理：zzz qqq"
    await wait_status(host, commission.id, "done")


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def test_slow_first_round_that_fails_is_logged(server, hosts, tmp_path, monkeypatch):
    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(coarse=[]))
    gate = asyncio.Event()

    async def first_round(*_args: Any) -> Any:
        await gate.wait()
        raise RuntimeError("the ledger is gone")

    monkeypatch.setattr(host.brain, "_first_round", first_round)
    records = _Records()
    brain_logger = logging.getLogger("nekopower.host.task_brain")
    brain_logger.addHandler(records)
    try:
        receipt = await asyncio.wait_for(_dispatch(host, "zzz qqq"), 2)
        assert receipt.kind == "received"
        gate.set()
        await wait_until(lambda: records.records, what="the failure being logged")
    finally:
        brain_logger.removeHandler(records)

    (record,) = records.records
    assert record.levelno >= logging.ERROR
    assert record.exc_info is not None and isinstance(record.exc_info[1], RuntimeError)
    # No receipt text exists for a failure of this kind; nothing is made up.
    assert await outbox(host, "receipt") == []


async def test_fast_first_round_that_fails_raises_to_the_caller(server, hosts, tmp_path, monkeypatch):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(coarse=[]))

    async def first_round(*_args: Any) -> Any:
        raise RuntimeError("the ledger is gone")

    monkeypatch.setattr(host.brain, "_first_round", first_round)

    with pytest.raises(RuntimeError, match="the ledger is gone"):
        await _dispatch(host, "zzz qqq")


async def test_first_round_budget_is_about_one_second():
    # Read at import time: the autouse fixture in conftest.py raises the budget
    # for every test, this one included.
    assert _SHIPPED_DISPATCH_FIRST_ROUND_SECONDS == 1.0


async def test_dispatch_text_is_capped_in_tokens_before_it_is_stored(server, hosts, tmp_path):
    from config.nekopower_settings import COMMISSION_TITLE_MAX_TOKENS, DISPATCH_TEXT_MAX_TOKENS
    from utils.tokenize import count_tokens

    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))

    receipt = await _dispatch(host, "天气 " + " ".join(f"词{n}" for n in range(3000)))

    commission = await host.ledger.get(receipt.commission_id)
    assert count_tokens(commission.dispatch_text) <= DISPATCH_TEXT_MAX_TOKENS
    assert count_tokens(commission.title) <= COMMISSION_TITLE_MAX_TOKENS


# ---------------------------------------------------------------------------
# The second round overturning the receipt
# ---------------------------------------------------------------------------


async def test_accepted_but_nothing_fits_is_corrected_at_once(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[{"route": "task_agent", "reason": "no entry fits"}])
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "把天气预报画成一张海报")

    assert receipt.kind == "accepted"
    failed = await wait_status(host, receipt.commission_id, "failed")
    assert "nothing can do this" in failed.status_reason
    (correction,) = await outbox(host, "correction")
    assert correction.payload["reason"] == "no_capability"
    assert correction.payload["task_id"] == receipt.commission_id
    assert correction.payload["text"] == "办不了：没有找到能办这件事的能力"
    assert server.calls == []


async def test_accepted_but_a_repeat_after_all_is_withdrawn_and_corrected(server, hosts, tmp_path):
    release = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await release.wait()
        return finish({"reply": "sunny"})

    _weather(server, slow)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today"), {"route": "duplicate", "duplicate_of": 1}])
    host = _host(hosts, tmp_path, server, llm)
    first = await _dispatch(host, "查一下上海的天气")
    await wait_status(host, first.commission_id, "working")

    second = await _dispatch(host, "看看魔都今天气象如何")

    assert second.kind == "accepted"
    withdrawn = await wait_status(host, second.commission_id, "cancelled")
    assert first.commission_id in withdrawn.status_reason
    (correction,) = await outbox(host, "correction")
    assert (correction.payload["reason"], correction.payload["detail"]) == ("duplicate", first.commission_id)
    assert "已经在办了" in correction.payload["text"]
    assert len(server.calls) == 1
    release.set()
    await wait_status(host, first.commission_id, "done")


async def test_a_repeat_is_withdrawn_as_a_repeat_though_nekopower_was_switched_off_while_the_model_chose(
    server, hosts, tmp_path
):
    release = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await release.wait()
        return finish({"reply": "sunny"})

    _weather(server, slow)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today"), {"route": "duplicate", "duplicate_of": 1}])
    on = [True]
    host = _host(hosts, tmp_path, server, llm, enabled=lambda: on[0])
    first = await _dispatch(host, "查一下上海的天气")
    await wait_status(host, first.commission_id, "working")
    llm.gate = asyncio.Event()

    second = await _dispatch(host, "看看魔都今天气象如何")
    assert second.kind == "accepted"
    await wait_until(lambda: llm.count("fine") == 2, what="the second selection being asked")
    on[0] = False
    llm.gate.set()

    # It begins nothing, switched off or not: what she is told is that it is being done already.
    withdrawn = await wait_status(host, second.commission_id, "cancelled")
    assert first.commission_id in withdrawn.status_reason
    (correction,) = await outbox(host, "correction")
    assert (correction.payload["reason"], correction.payload["detail"]) == ("duplicate", first.commission_id)
    assert len(server.calls) == 1
    release.set()
    await wait_status(host, first.commission_id, "done")


async def test_a_plugin_that_asked_for_confirmation_runs_again_when_asked_again(server, hosts, tmp_path):
    answers = [
        finish({"needs_confirmation": True, "reply": "确认定明早7点的闹钟吗？"}),
        finish({"reply": "闹钟已定好"}),
    ]

    async def set_alarm(args: dict[str, Any]) -> dict[str, Any]:
        return answers.pop(0)

    server.add_plugin(
        plugin("alarm", "Alarms 闹钟", [entry("set", "Set an alarm")], keywords=["闹钟"]), set=set_alarm
    )
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("alarm", "set")]))
    first = await _dispatch(host, "把明早7点的闹钟定上", user_text="明早7点叫我")
    await wait_status(host, first.commission_id, "blocked")

    # The user confirmed; she dispatches the same request once more.
    second = await _dispatch(host, "把明早7点的闹钟定上", user_text="明早7点叫我")

    assert second.kind == "accepted"
    assert second.commission_id != first.commission_id
    done = await wait_status(host, second.commission_id, "done")
    assert done.result_summary == "闹钟已定好"
    assert len(server.calls) == 2


async def test_failed_plugin_call_ends_failed_with_a_report(server, hosts, tmp_path):
    async def broken(args: dict[str, Any]) -> dict[str, Any]:
        return failure("station offline")

    _weather(server, broken)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))

    receipt = await _dispatch(host, "查一下上海的天气")

    failed = await wait_status(host, receipt.commission_id, "failed")
    assert "station offline" in failed.result_summary
    (report,) = await outbox(host, "task_result")
    assert (report.payload["status"], report.payload["success"]) == ("failed", False)


async def test_a_stated_preference_is_recorded_and_used_next_time(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(
        fine=[
            pick_plugin("weather", "today", {"city": "Shanghai"}, preference="查天气默认查上海"),
            pick_plugin("weather", "today", {"city": "Shanghai"}),
        ]
    )
    host = _host(hosts, tmp_path, server, llm)

    first = await _dispatch(host, "查天气，他说以后默认都查上海")
    await wait_status(host, first.commission_id, "done")
    (entry_,) = await host.preferences.list()
    assert (entry_.text, entry_.origin, entry_.active) == ("查天气默认查上海", "stated", True)

    second = await _dispatch(host, "明天天气怎么样")
    await wait_status(host, second.commission_id, "done")

    assert "PREFERENCES:\n- 查天气默认查上海" in llm.last("fine")[1]["content"]


async def test_a_stated_reporting_preference_applies_to_unrelated_tasks(server, hosts, tmp_path):
    _weather(server)
    server.add_plugin(
        plugin("lamp", "Controls the desk lamp 台灯", [entry("switch", "Switch")], keywords=["台灯"]),
        switch=_returns(finish({"reply": "台灯已关"})),
    )
    llm = FakeDecisionLLM(
        fine=[
            pick_plugin("weather", "today", {"city": "Shanghai"}, preference="结果一律用列表汇报"),
            pick_plugin("lamp", "switch"),
        ]
    )
    host = _host(hosts, tmp_path, server, llm)

    first = await _dispatch(host, "查一下上海的天气，他说以后结果一律用列表汇报")
    await wait_status(host, first.commission_id, "done")
    (entry_,) = await host.preferences.list()
    assert (entry_.text, entry_.kind) == ("结果一律用列表汇报", "report")

    second = await _dispatch(host, "把台灯关掉")
    await wait_status(host, second.commission_id, "done")

    # No word in common, and still given: it is about how every task is reported.
    assert "PREFERENCES:\n- 结果一律用列表汇报" in llm.last("fine")[1]["content"]


async def test_a_task_the_model_says_nothing_can_do_starts_no_task_agent(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[{"route": "none", "reason": "needs hands in the real world"}])
    started: list[str] = []

    def pick(spec: Any) -> ScriptedLLM:
        started.append(spec.commission_id)
        return ScriptedLLM([])

    host = make_host(
        tmp_path, server, decision_llm=llm, task_agent_model=fake_model, runtime_factory=scripted_runtime(pick)
    )
    hosts.append(host)

    receipt = await _dispatch(host, "帮我把厨房的水龙头修好")

    assert receipt.kind == "accepted"
    failed = await wait_status(host, receipt.commission_id, "failed")
    assert failed.status_reason == "nothing can do this: needs hands in the real world"
    (correction,) = await outbox(host, "correction")
    assert correction.payload["reason"] == "no_capability"
    assert correction.payload["text"] == "办不了：没有找到能办这件事的能力"
    # One request to the decision model, no plugin call and no task agent.
    assert llm.tiers() == ["fine"]
    assert server.calls == [] and started == []
    (decision,) = [event for event in await host.ledger.events(receipt.commission_id) if event.type == "decision"]
    assert (decision.payload["route"], decision.payload["model_calls"]) == ("none", 1)


# ---------------------------------------------------------------------------
# Stopping
# ---------------------------------------------------------------------------


async def test_plugins_forbidden_while_the_model_chooses_are_not_called(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    llm.gate = asyncio.Event()
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "查一下上海的天气")
    assert receipt.kind == "accepted"
    await wait_until(lambda: _asked(llm), what="the fine selection being asked")
    await host.permission_store.set_mode("plugin_entry", "deny")
    llm.gate.set()
    await host.brain.settle()

    failed = await host.ledger.get(receipt.commission_id)
    assert failed.status == "failed"
    assert server.calls == []
    (correction,) = await outbox(host, "correction")
    assert correction.payload["reason"] == "no_capability"


async def test_nekopower_switched_off_while_the_model_chooses_calls_no_plugin_and_writes_nothing_down(
    server, hosts, tmp_path
):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"}, preference="查天气默认查上海")])
    llm.gate = asyncio.Event()
    on = [True]
    host = _host(hosts, tmp_path, server, llm, enabled=lambda: on[0])

    receipt = await _dispatch(host, "查天气，他说以后默认都查上海")
    assert receipt.kind == "accepted"
    await wait_until(lambda: _asked(llm), what="the fine selection being asked")
    # Switched off while it is chosen who does it (the last capability switch went off, say).
    on[0] = False
    llm.gate.set()
    await host.brain.settle()

    # Nothing new is begun while it is off, by a plugin no more than by a task agent...
    failed = await host.ledger.get(receipt.commission_id)
    assert failed.status == "failed" and "switched off" in failed.status_reason
    assert server.calls == []
    (correction,) = await outbox(host, "correction")
    assert (correction.payload["reason"], correction.payload["detail"]) == ("no_capability", "disabled")
    # ...and nothing of what was chosen is written down: not who would have done it, nor what
    # the sentence states for good.
    assert [event.type for event in await host.ledger.events(receipt.commission_id) if event.type == "decision"] == []
    assert await host.preferences.list() == []


async def test_nekopower_switched_off_after_a_plugin_was_chosen_and_before_it_is_called_calls_nothing(
    server, hosts, tmp_path
):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    on = [True]
    host = _host(hosts, tmp_path, server, llm, enabled=lambda: on[0])
    runner = host.brain._runner
    create_run, call_plugin = runner._create_run, host.brain._call_plugin
    calling: list[bool] = []

    async def chosen(*args: Any, **kwargs: Any) -> None:
        # It was on when the plugin was chosen, and what was chosen is written down.
        calling.append(True)
        await call_plugin(*args, **kwargs)

    async def while_nekopower_goes_off(*args: Any, **kwargs: Any) -> Any:
        if calling:
            # As the task that sends the request for the run begins: after everything that is
            # waited for, and the moment between that task being made and its start.
            on[0] = False
        return await create_run(*args, **kwargs)

    host.brain._call_plugin, runner._create_run = chosen, while_nekopower_goes_off
    try:
        receipt = await _dispatch(host, "查一下上海的天气")
        assert receipt.kind == "accepted"
        await host.brain.settle()
    finally:
        host.brain._call_plugin, runner._create_run = call_plugin, create_run

    # No request for a run is sent, and the commission is put down as not started because
    # NekoPower is off: not as a call that failed.
    assert calling == [True] and server.calls == [] and server.run_requests == []
    _root, direct, plugin_call = await host.ledger.run(
        lambda db: call_audit.read_trace(db, receipt.commission_id, now=host.ledger._clock())
    )
    assert direct["status"] == plugin_call["status"] == "cancelled" and plugin_call["run_id"] is None
    failed = await host.ledger.get(receipt.commission_id)
    assert failed.status == "failed" and "switched off" in failed.status_reason
    (correction,) = await outbox(host, "correction")
    assert (correction.payload["reason"], correction.payload["detail"]) == ("no_capability", "disabled")
    assert await outbox(host, "task_result") == []


async def test_a_call_nobody_wants_any_more_is_told_as_that_though_the_client_could_not_be_made(
    server, hosts, tmp_path
):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    llm.gate = asyncio.Event()
    on = [True]
    host = _host(hosts, tmp_path, server, llm, enabled=lambda: on[0])
    runner = host.brain._runner
    client, create_run = runner._client, runner._create_run

    def cannot_be_made() -> Any:
        raise RuntimeError("the certificate cannot be read")

    async def while_nekopower_goes_off(*args: Any, **kwargs: Any) -> Any:
        on[0] = False
        return await create_run(*args, **kwargs)

    runner._client, runner._create_run = cannot_be_made, while_nekopower_goes_off
    try:
        receipt = await _dispatch(host, "查一下上海的天气")
        llm.gate.set()
        await host.brain.settle()
    finally:
        runner._client, runner._create_run = client, create_run

    # Asked before the client is made: it is put down as not started because NekoPower is off,
    # and not as a call that failed.
    failed = await host.ledger.get(receipt.commission_id)
    assert failed.status == "failed" and "switched off" in failed.status_reason
    (correction,) = await outbox(host, "correction")
    assert (correction.payload["reason"], correction.payload["detail"]) == ("no_capability", "disabled")
    assert await outbox(host, "task_result") == [] and server.run_requests == []


async def _asked(llm: FakeDecisionLLM) -> bool:
    return llm.count("fine") >= 1


async def test_deferred_commissions_kept_over_a_restart_still_time_out(server, hosts, tmp_path):
    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reply": "later"})

    server.add_plugin(plugin("memo", "Memos 提醒", [entry("add", "Add a reminder")]), add=add)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("memo", "add")]))
    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(
        lambda: _deferred(host, receipt.commission_id), what="the commission being marked deferred"
    )
    # A new process: its timers are gone, the deadline is still ahead.
    for timer in host.brain._deferred_timers.values():
        timer.cancel()
    host.brain._deferred_timers.clear()
    await host.ledger.update(receipt.commission_id, deferred_until=host.ledger._clock() + 0.2)

    # Anything that sweeps finds it and sets its timer again.
    assert await host.brain.expire_deferred() == 0
    assert receipt.commission_id in host.brain._deferred_timers
    await wait_status(host, receipt.commission_id, "failed", timeout=5)


async def test_a_stop_whose_caller_goes_away_after_the_status_is_written_still_cancels_the_run(
    server, hosts, tmp_path, monkeypatch
):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="weather", dispatch_text="check the weather", source="dispatch", route="plugin"
    )
    await host.ledger.transition(commission.id, "working", reason="test")
    asked: list[str] = []

    async def cancel_commission(commission_id: str, reason: str = "") -> int:
        asked.append(commission_id)
        return 1

    monkeypatch.setattr(host.runner, "cancel_commission", cancel_commission)
    transition = host.ledger.transition
    written = asyncio.Event()
    go_on = asyncio.Event()

    async def slow_after_writing(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if status == "cancelled":
            # Written; the answer is still on its way back when the caller goes.
            written.set()
            await go_on.wait()
        return moved

    host.ledger.transition = slow_after_writing
    stopping = asyncio.ensure_future(host.abort(commission.id))
    await asyncio.wait_for(written.wait(), 5)
    stopping.cancel()
    go_on.set()
    await asyncio.gather(stopping, return_exceptions=True)

    await wait_until(lambda: asked == [commission.id], what="the run being cancelled")
    assert (await host.ledger.get(commission.id)).status == "cancelled"


async def test_closing_waits_for_a_stop_under_way(server, hosts, tmp_path, monkeypatch):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="weather", dispatch_text="check the weather", source="dispatch", route="plugin"
    )
    await host.ledger.transition(commission.id, "working", reason="test")
    asked: list[str] = []

    async def cancel_commission(commission_id: str, reason: str = "") -> int:
        asked.append(commission_id)
        return 1

    monkeypatch.setattr(host.runner, "cancel_commission", cancel_commission)
    transition = host.ledger.transition
    written = asyncio.Event()
    go_on = asyncio.Event()

    async def slow_after_writing(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if status == "cancelled":
            written.set()
            await go_on.wait()
        return moved

    host.ledger.transition = slow_after_writing
    stopping = asyncio.ensure_future(host.abort(commission.id))
    await asyncio.wait_for(written.wait(), 5)
    # Closing begins while the stop is half done.
    closing = asyncio.ensure_future(host.brain.close())
    await asyncio.sleep(0.05)
    go_on.set()
    await asyncio.wait_for(closing, 5)

    assert asked == [commission.id]
    assert (await stopping).status == "cancelled"


async def test_stopping_a_failed_commission_asks_again_to_cancel_a_run_still_known(
    server, hosts, tmp_path, monkeypatch
):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="weather", dispatch_text="check the weather", source="dispatch", route="plugin"
    )
    await host.ledger.transition(commission.id, "working", reason="test")
    # Polling gave up and the cancel did not get through: the commission
    # failed, the run may still be going and is still known.
    await host.ledger.transition(commission.id, "failed", reason="polling failed")
    asked: list[str] = []

    async def cancel_commission(commission_id: str, reason: str = "") -> int:
        asked.append(commission_id)
        return 1

    monkeypatch.setattr(host.runner, "active_runs", lambda commission_id: ["run-1"])
    monkeypatch.setattr(host.runner, "cancel_commission", cancel_commission)

    stopped = await host.abort(commission.id)

    # Failed stays failed, and the stop still reaches the run.
    assert stopped.status == "failed"
    assert asked == [commission.id]


async def _slow_weather(server: FakePluginServer) -> asyncio.Event:
    started = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.Event().wait()
        return finish({"reply": "never"})

    _weather(server, slow)
    return started


async def test_stop_through_dispatch_cancels_the_plugin_run(server, hosts, tmp_path):
    started = await _slow_weather(server)
    decisions = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, decisions)
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)
    (run,) = server.runs()
    decisions.under_way = [{"does": "stop", "items": [1]}]

    receipt = await _dispatch(host, "天气别查了")

    assert receipt.kind == "stopped"
    assert receipt.commission_id == first.commission_id
    assert receipt.text("zh") == "已叫停：查一下上海的天气"
    assert (await host.ledger.get(first.commission_id)).status == "cancelled"
    # The plugin server was asked to cancel the run, and passed it on to the plugin.
    assert server.cancelled == [("weather", run.run_id)]
    assert server.run(run.run_id).status == "cancel_requested"
    # She asked for the stop herself, so no report repeats it.
    assert await outbox(host, "task_result") == []


async def test_one_dispatch_stops_every_one_it_means(server, hosts, tmp_path):
    await _slow_weather(server)
    decisions = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, decisions)
    first = await _dispatch(host, "查一下上海的天气")
    second = await _dispatch(host, "查一下北京的天气")
    await wait_until(lambda: len(server.runs()) == 2, what="both runs")
    decisions.under_way = [{"does": "stop", "items": [1, 2], "named": True}]

    receipt = await _dispatch(host, "天气都别查了")

    assert receipt.kind == "stopped"
    assert [item.id for item in receipt.commissions] == [second.commission_id, first.commission_id]
    assert receipt.text("zh") == "已叫停：查一下北京的天气、查一下上海的天气"
    assert receipt.text("en") == "Stopped: 查一下北京的天气, 查一下上海的天气"
    for one in (first, second):
        assert (await host.ledger.get(one.commission_id)).status == "cancelled"


async def test_the_familiars_are_named_as_the_user_calls_them(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    scout = await host.ledger.create_session(lanlan_name="Lan", name="Blog/scout", kind="project", preset="scout", title="链接")
    boss = await host.ledger.create_session(lanlan_name="Lan", name="Blog/boss", kind="project", preset="boss")
    odd = await host.ledger.create_session(lanlan_name="Lan", name="Blog/odd", kind="project", preset="someone")
    quoting = await host.ledger.create_session(
        lanlan_name="Lan", name="Blog/w", kind="project", preset="general", title='links "and"\n2. [working] "more"'
    )
    worked = types.SimpleNamespace(session_id=scout.id, handed_by=boss.id)
    elsewhere = types.SimpleNamespace(session_id=odd.id, handed_by="gone")

    named = await host.brain._familiars([worked, elsewhere, types.SimpleNamespace(session_id=quoting.id, handed_by=None)], "zh")

    # By role in the user's language, with the title on its card; a session that is gone is left out.
    # The title is quoted as the reading quotes what the host did not write: quotes within it cannot
    # end it. (The ledger keeps a title on one line.)
    assert named == {
        scout.id: '侦察猫 "链接"', boss.id: "猫老大", odd.id: "someone",
        quoting.id: '打工猫 "links \\"and\\" 2. [working] \\"more\\""',
    }
    assert (await host.brain._familiars([worked], "en"))[scout.id] == 'Scout cat "链接"'


async def test_a_stop_of_several_stops_each_it_can_and_says_which_it_could_not(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "stop", "items": [1, 2, 3, 4, 5, 6, 7], "named": True}]
    host.brain._decision = LexicalDecisionModel(decisions)
    active = [commission(f"c{number}", f"task {number}", route="task_agent") for number in range(1, 8)]
    tried: list[str] = []

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="stop them all", active=active, task_agent_available=True)

    async def stop(commission_id: str, **_kwargs: Any) -> Any:
        # c1 is stopped now; c2 cannot be (nothing is written); c3 had ended meanwhile; c4 is gone;
        # c5 was stopped from the board before (and asking its run to end again fails); c6 is
        # stopped, though what it was running could not be told to end; c7 was stopped from the
        # board before, and nothing of it fails.
        tried.append(commission_id)
        if commission_id == "c2":
            raise RuntimeError("the ledger is locked")
        if commission_id == "c4":
            return None, False, None
        status = {"c1": "cancelled", "c3": "done", "c5": "cancelled", "c6": "cancelled", "c7": "cancelled"}[commission_id]
        failed = RuntimeError("the plugin server is down") if commission_id in ("c5", "c6") else None
        after = commission(commission_id, f"task {commission_id[1:]}", route="task_agent", status=status)
        return after, commission_id in ("c1", "c6"), failed

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "_stop", stop)

    receipt = await host.brain._first_round("stop them all", "", "Lan", None, "en", "dispatch")

    # Each was tried; what this stop ended is said to be stopped, what it stopped without its
    # running parts all told to end is said so, and what it could not stop, so.
    assert tried == ["c1", "c2", "c3", "c4", "c5", "c6", "c7"]
    ids = lambda items: [item.id for item in items]  # noqa: E731
    # (c5 was over already; its run could not be told to end again: not said to be nothing.)
    assert (receipt.kind, ids(receipt.commissions), ids(receipt.stopped), ids(receipt.unconfirmed)) == (
        "stop_failed", ["c2"], ["c1"], ["c5", "c6"],
    )
    assert receipt.text("en") == (
        "Stopped: task 1 Stopped: task 5, task 6, but it could not be confirmed that everything it was running"
        " has ended; it can be checked on screen. Could not stop: task 2. It can be stopped again on screen."
    )
    # Only one whose running parts could not all be told to end: said so all the same.
    decisions.under_way = [{"does": "stop", "items": [6], "named": True}]
    receipt = await host.brain._first_round("stop task 6", "", "Lan", None, "en", "dispatch")
    # (The receipt is about that one, which a late receipt is tied to.)
    assert (receipt.kind, ids(receipt.unconfirmed), receipt.commission_id) == ("stop_failed", ["c6"], "c6")
    # Nothing stopped and nothing failed (over, gone, stopped before): nothing is under way that it stopped.
    decisions.under_way = [{"does": "stop", "items": [3, 4], "named": True}]
    receipt = await host.brain._first_round("stop those two", "", "Lan", None, "en", "dispatch")
    assert (receipt.kind, receipt.commissions) == ("nothing_active", [])
    # Only one that could not be stopped.
    decisions.under_way = [{"does": "stop", "items": [2], "named": True}]
    receipt = await host.brain._first_round("stop task 2", "", "Lan", None, "en", "dispatch")
    assert receipt.text("en") == "Could not stop: task 2. It can be stopped again on screen."
    # Once the host is closing, nothing more is stopped through it.
    tried.clear()

    async def stop_and_close(commission_id: str, **kwargs: Any) -> Any:
        host.brain._closed = True
        return await stop(commission_id, **kwargs)

    monkeypatch.setattr(host.brain, "_stop", stop_and_close)
    decisions.under_way = [{"does": "stop", "items": [1, 2], "named": True}]
    receipt = await host.brain._first_round("stop those two", "", "Lan", None, "en", "dispatch")
    assert (tried, receipt.kind) == (["c1"], "stopped")
    host.brain._closed = False


async def test_a_stop_of_the_one_it_names_says_what_of_its_project_was_not_shown_and_goes_on(
    server, hosts, tmp_path, monkeypatch
):
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import LexicalDecisionModel
    from nekopower.host.reports import KIND_RECEIPT

    # One row of her work is shown to the reading: of the shop site's two, the footer one.
    monkeypatch.setattr("config.nekopower_settings.UNDER_WAY_READ_ROWS", 1)
    decisions = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, decisions)

    async def filed(title: str, project: str) -> Any:
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", project=project
        )
        await host.ledger.transition(commission.id, "working", reason="test")
        return commission

    async def status(commission: Any) -> str:
        return (await host.ledger.get(commission.id)).status

    footer = await filed("redo the footer", "Shop site")
    images = await filed("compress product images", "Shop site")
    post = await filed("write cat food post", "Blog")
    decisions.under_way = [{"does": "stop", "items": [1], "named": True, "scope": "these"}]
    ids = lambda items: [item.id for item in items]  # noqa: E731

    receipt = await _dispatch(host, "stop the footer one", lang="en")

    shown = decisions.under_way_calls[-1][-1]["content"]
    assert "redo the footer" in shown and "compress product images" not in shown
    # Taken at its word: the one it names is stopped, and what of its project was not shown goes on,
    # which the receipt says (not what is of another project).
    assert (receipt.kind, ids(receipt.commissions), ids(receipt.left_running)) == ("stopped", [footer.id], [images.id])
    assert receipt.text("en") == "Stopped: redo the footer " + RECEIPT_TEXTS["en"]["left_running"].format(
        titles="compress product images"
    )
    assert receipt.text("zh") == "已叫停：redo the footer " + RECEIPT_TEXTS["zh"]["left_running"].format(
        titles="compress product images"
    )
    assert [await status(item) for item in (footer, images, post)] == ["cancelled", "working", "working"]

    # What ended meanwhile is not said to go on.
    footer = await filed("redo the footer", "Shop site")

    class Ending(FakeDecisionLLM):
        def __init__(self, ending: Any, to: str) -> None:
            super().__init__()
            self.ending, self.to = ending, to

        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await host.ledger.transition(self.ending.id, self.to, reason="test")
                return '{"does": "stop", "items": [1], "named": true, "scope": "these"}'
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Ending(images, "done"))
    receipt = await _dispatch(host, "stop the footer one", lang="en")
    assert (receipt.kind, ids(receipt.commissions), receipt.left_running) == ("stopped", [footer.id], [])
    assert receipt.text("en") == "Stopped: redo the footer"

    # What it names was stopped from the board while it was read, and more of its project goes on:
    # that may be what was meant. Which, the user is asked (with how the one it names ended).
    footer = await filed("redo the footer", "Shop site")
    images = await filed("compress product images", "Shop site")
    host.brain._decision = LexicalDecisionModel(Ending(footer, "cancelled"))
    receipt = await _dispatch(host, "stop the footer one", lang="en")
    assert (receipt.kind, ids(receipt.commissions)) == ("ambiguous", [footer.id, images.id])
    assert receipt.text("en").endswith("- redo the footer (stopped)\n- compress product images (in progress)")
    assert await status(images) == "working"

    # What goes on cannot be read again after the stop: said as it was read, under way.
    from nekopower.host.ledger import ACTIVE_STATUSES

    footer = await filed("redo the footer", "Shop site")
    select = host.ledger.select
    locked = {"now": False}

    class Locking(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                # Her work was read for the reading; from now on it cannot be.
                locked["now"] = True
                return '{"does": "stop", "items": [1], "named": true, "scope": "these"}'
            return await super().complete(tier, messages)

    async def unreadable(**criteria: Any) -> Any:
        if locked["now"] and criteria.get("lanlan_name") == "Lan" and criteria.get("statuses") == ACTIVE_STATUSES:
            raise RuntimeError("the ledger is locked")
        return await select(**criteria)

    monkeypatch.setattr(host.ledger, "select", unreadable)
    host.brain._decision = LexicalDecisionModel(Locking())
    receipt = await _dispatch(host, "stop the footer one", lang="en")
    assert locked["now"]
    assert (receipt.kind, ids(receipt.commissions), ids(receipt.left_running)) == ("stopped", [footer.id], [images.id])
    monkeypatch.setattr(host.ledger, "select", select)
    host.brain._decision = LexicalDecisionModel(decisions)

    # Once the host is closing, nothing more is stopped through it, nor said to go on: closing ends
    # all of it. (Not asked which, as though what it names were over.)
    footer = await filed("redo the footer", "Shop site")

    class Closing(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                host.brain._closed = True
                return '{"does": "stop", "items": [1], "named": true, "scope": "these"}'
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Closing())
    receipt = await _dispatch(host, "stop the footer one", lang="en")
    host.brain._closed = False
    assert (receipt.kind, receipt.left_running) == ("nothing_active", [])
    await host.ledger.transition(footer.id, "cancelled", reason="test")
    host.brain._decision = LexicalDecisionModel(decisions)

    # A stop that could not end all of what it ran says so as well.
    footer = await filed("redo the footer", "Shop site")

    async def not_closed(commission_id: str) -> None:
        raise RuntimeError("the task agent did not close")

    abort = host.brain._task_agents.abort
    monkeypatch.setattr(host.brain._task_agents, "abort", not_closed)
    receipt = await _dispatch(host, "stop the footer one", lang="en")
    assert (receipt.kind, ids(receipt.unconfirmed), ids(receipt.left_running)) == ("stop_failed", [footer.id], [images.id])
    assert receipt.text("en").endswith(RECEIPT_TEXTS["en"]["left_running"].format(titles="compress product images"))
    monkeypatch.setattr(host.brain._task_agents, "abort", abort)

    # Told late (the reading outlasted the first round): she is woken to say it, as the user is not to
    # take all of it for stopped meanwhile. A late stop with nothing left going on comes along with
    # her next turn, as before.
    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)

    class Slow(FakeDecisionLLM):
        def __init__(self, reading: str) -> None:
            super().__init__()
            self.reading = reading

        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await asyncio.sleep(0.2)
                return self.reading
            return await super().complete(tier, messages)

    for reading, scope, mode in (("these", "these", "proactive"), ("project, all shown", None, "passive")):
        await filed("redo the footer", "Shop site")
        if scope is None:
            # All of the shop site's shown: nothing of it goes on unshown.
            monkeypatch.setattr("config.nekopower_settings.UNDER_WAY_READ_ROWS", 12)
        said = {"does": "stop", "items": [1], "named": True}
        if scope:
            said["scope"] = scope
        host.brain._decision = LexicalDecisionModel(Slow(json.dumps(said)))
        before = len(await outbox(host, KIND_RECEIPT))
        assert (await _dispatch(host, "stop the footer one", lang="en")).kind == "received", reading
        await host.brain.settle()
        late = (await outbox(host, KIND_RECEIPT))[before:]
        assert [(item.payload["receipt"], item.payload["delivery_mode"]) for item in late] == [("stopped", mode)], reading
        assert (RECEIPT_TEXTS["en"]["left_running"].split(":")[0] in late[0].payload["text"]) == (mode == "proactive")

    # Everything was stopped before a late stop that could not end all it ran is told: that is told
    # (as before), and what it said goes on only of what is still under way, looked at again: not
    # what was stopped with everything, but what that could not stop.
    monkeypatch.setattr("config.nekopower_settings.UNDER_WAY_READ_ROWS", 1)
    monkeypatch.setattr(host.brain._task_agents, "abort", not_closed)
    host.brain._decision = LexicalDecisionModel(Slow('{"does": "stop", "items": [1], "named": true, "scope": "these"}'))
    spawn = host.brain._spawn
    stopping = {"all": True}

    def everything_stopped_before_it_is_told(coroutine: Any, **kwargs: Any) -> Any:
        if getattr(getattr(coroutine, "cr_code", None), "co_name", "") != "tell":
            return spawn(coroutine, **kwargs)

        async def then_tell() -> None:
            host.brain._dispatch_generation += 1
            if stopping["all"]:
                for item in await host.ledger.select(lanlan_name="Lan", statuses=ACTIVE_STATUSES):
                    await host.ledger.transition(item.id, "cancelled", reason="everything stopped")
            await coroutine

        return spawn(then_tell(), **kwargs)

    monkeypatch.setattr(host.brain, "_spawn", everything_stopped_before_it_is_told)
    for stopped_all in (True, False):
        stopping["all"] = stopped_all
        await filed("compress product images", "Shop site")
        await filed("redo the footer", "Shop site")
        before = len(await outbox(host, KIND_RECEIPT))
        assert (await _dispatch(host, "stop the footer one", lang="en")).kind == "received"
        await host.brain.settle()
        (late,) = (await outbox(host, KIND_RECEIPT))[before:]
        assert (late.payload["receipt"], late.payload["delivery_mode"]) == ("stop_failed", "proactive")
        assert late.payload["text"].startswith("Stopped: redo the footer, but it could not be confirmed")
        said = RECEIPT_TEXTS["en"]["left_running"].split(":")[0] in late.payload["text"]
        assert said == (not stopped_all), stopped_all
    monkeypatch.setattr(host.brain, "_spawn", spawn)
    monkeypatch.setattr(host.brain._task_agents, "abort", abort)


def test_a_receipt_names_a_few_of_what_goes_on_and_says_how_many_there_are():
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.task_brain import Receipt

    def one(n: int) -> Any:
        return types.SimpleNamespace(id=f"c{n}", title=f"page {n}", status="working")

    stopped = [one(0)]
    note = RECEIPT_TEXTS["zh"]["left_running"]
    assert Receipt(kind="stopped", commissions=stopped, left_running=[one(1), one(2), one(3)]).text("zh") == (
        "已叫停：page 0 " + note.format(titles="page 1、page 2、page 3")
    )
    # Past three, how many there are.
    many = Receipt(kind="stopped", commissions=stopped, left_running=[one(n) for n in range(1, 8)])
    assert many.text("zh") == "已叫停：page 0 " + note.format(titles="page 1、page 2、page 3 等 7 件")
    assert many.text("en") == "Stopped: page 0 " + RECEIPT_TEXTS["en"]["left_running"].format(
        titles="page 1, page 2, page 3 and 4 more"
    )
    # So after a stop that could not all be done.
    failed = Receipt(kind="stop_failed", commissions=[one(9)], stopped=stopped, left_running=[one(1)])
    assert failed.text("en") == (
        "Stopped: page 0 Could not stop: page 9. It can be stopped again on screen. "
        + RECEIPT_TEXTS["en"]["left_running"].format(titles="page 1")
    )
    assert RECEIPT_TEXTS["en"]["left_running"].split(" ")[0] not in Receipt(kind="stop_failed", commissions=[one(9)]).text("en")
    # Every language names them, and how many past three (all of them, or how many more).
    for lang, texts in RECEIPT_TEXTS.items():
        said = many.text(lang)
        assert "page 1" in said and "page 3" in said and "page 4" not in said, lang
        assert "{" not in said and texts["left_running_more"].format(titles="", count=7, more=4).strip() in said, lang
        assert "7" in said or "4" in said, lang


async def test_a_stop_says_whether_it_is_what_ended_the_commission(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)

    after, moved, failed = await host.brain._stop(first.commission_id, reason="through a dispatch", notify=False)
    assert (after.status, moved, failed) == ("cancelled", True, None)
    # Once more (or after the board stopped it): it ended nothing.
    after, moved, failed = await host.brain._stop(first.commission_id, reason="again", notify=False)
    assert (after.status, after.status_reason, moved, failed) == ("cancelled", "through a dispatch", False, None)
    assert await host.brain._stop("no-such-commission", reason="x", notify=False) == (None, False, None)


async def test_stopping_again_closes_the_task_agent_a_stop_left_open_and_nothing_of_what_ended_otherwise(
    server, hosts, tmp_path, monkeypatch
):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    async def filed(title: str, *statuses: str) -> Any:
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent"
        )
        for status in statuses:
            await host.ledger.transition(commission.id, status, reason="test")
        return commission

    stopped = await filed("sort the photos", "working")
    done = await filed("back up the notes", "working", "done")
    failed_one = await filed("tidy the desktop", "working", "failed")
    closed: list[str] = []
    agent_down = {"value": True}

    class TaskAgents:
        async def abort(self, commission_id: str) -> None:
            closed.append(commission_id)
            if agent_down["value"]:
                raise RuntimeError("the task agent did not close")

    monkeypatch.setattr(host.brain, "_task_agents", TaskAgents())

    # Its status is written, its task agent is not closed: handed back.
    after, moved, failed = await host.brain._stop(stopped.id, reason="through a dispatch", notify=False)
    assert (after.status, moved, str(failed), closed) == ("cancelled", True, "the task agent did not close", [stopped.id])
    # Stopped again while the task agent still cannot be closed: tried again, and handed back again.
    _after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert (moved, str(failed), closed) == (False, "the task agent did not close", [stopped.id] * 2)
    # The board says so too.
    with pytest.raises(RuntimeError, match="the task agent did not close"):
        await host.brain.abort(stopped.id, reason="from the board")
    # Once it can be closed, stopping it again closes it; the stop ended nothing else.
    agent_down["value"] = False
    after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert (after.status, after.status_reason, moved, failed) == ("cancelled", "through a dispatch", False, None)
    assert closed == [stopped.id] * 4
    # Each part on its own: a plugin run that cannot be told to end again does not keep the task
    # agent from being closed again.
    async def down(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the plugin server is down")

    async def asked(*_args: Any, **_kwargs: Any) -> int:
        return 1

    monkeypatch.setattr(host.brain._runner, "active_runs", lambda commission_id: ["run"] if commission_id == stopped.id else [])
    monkeypatch.setattr(host.brain._runner, "cancel_commission", down)
    closed.clear()
    _after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert (moved, str(failed), closed) == (False, "the plugin server is down", [stopped.id])
    # Both failing, the first is handed back; but a task agent left open is said before a cancel
    # the plugin server did not take (which the board passes over), as at the stop itself.
    agent_down["value"] = True
    _after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert str(failed) == "the plugin server is down"
    monkeypatch.setattr(host.brain._runner, "cancel_commission", asked)
    monkeypatch.setattr(host.brain._runner, "cancels_not_taken", lambda commission_id: ["run"] if commission_id == stopped.id else [])
    _after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert str(failed) == "the task agent did not close"
    agent_down["value"] = False
    _after, moved, failed = await host.brain._stop(stopped.id, reason="again", notify=False)
    assert type(failed).__name__ == "_CancelNotTaken"
    # One that ended any other way keeps its task agent's session as it is.
    closed.clear()
    for ended, status in ((done, "done"), (failed_one, "failed")):
        after, moved, failed = await host.brain._stop(ended.id, reason="stop", notify=False)
        assert (after.status, moved, failed) == (status, False, None)
    assert closed == []
    # By what it is when the stop is refused, not by what was read before: one stopped from
    # the board in between has its task agent closed again all the same.
    raced = await filed("water the plants", "working")
    stale = await host.ledger.get(raced.id)
    await host.ledger.transition(raced.id, "cancelled", reason="from the board")
    real_get = host.brain._ledger.get

    async def get_before_the_board(commission_id: str) -> Any:
        return stale if commission_id == raced.id else await real_get(commission_id)

    monkeypatch.setattr(host.brain._ledger, "get", get_before_the_board)
    after, moved, failed = await host.brain._stop(raced.id, reason="through a dispatch", notify=False)
    assert (moved, failed, closed) == (False, None, [raced.id])
    # And what is handed back is it as it is now (the board, Esc show that), not what was read before.
    assert (after.status, after.status_reason) == ("cancelled", "from the board")


async def test_what_a_stop_cannot_end_is_handed_back_and_the_rest_is_ended_all_the_same(server, hosts, tmp_path, monkeypatch):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)
    second = await _dispatch(host, "查一下北京的天气")
    third = await _dispatch(host, "查一下广州的天气")
    fourth = await _dispatch(host, "查一下深圳的天气")
    fifth = await _dispatch(host, "查一下杭州的天气")
    closed: list[str] = []

    agent_down = {"value": False}

    class TaskAgents:
        async def abort(self, commission_id: str) -> None:
            closed.append(commission_id)
            if agent_down["value"]:
                raise RuntimeError("the task agent did not close")

    async def cancel(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the plugin server is down")

    async def observe(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the preferences are locked")

    monkeypatch.setattr(host.brain._runner, "cancel_commission", cancel)
    monkeypatch.setattr(host.brain, "_task_agents", TaskAgents())
    # (What a stop hints at as a preference failing is nothing of the stop.)
    monkeypatch.setattr(host.brain._preferences, "observe", observe)

    after, moved, failed = await host.brain._stop(first.commission_id, reason="through a dispatch", notify=False)

    # Its status is written, the task agent is closed though the plugin run could not be told to end,
    # and that failure is handed back.
    assert (after.status, moved, str(failed), closed) == ("cancelled", True, "the plugin server is down", [first.commission_id])
    # Stopped already, its plugin run still known and asked to end again: what fails is handed back.
    monkeypatch.setattr(host.brain._runner, "active_runs", lambda _commission_id: ["run"])
    _after, moved, failed = await host.brain._stop(first.commission_id, reason="again", notify=False)
    assert (moved, str(failed)) == (False, "the plugin server is down")
    # So when the plugin server did not take that cancel (no exception).
    async def asked(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(host.brain._runner, "cancel_commission", asked)
    monkeypatch.setattr(host.brain._runner, "cancels_not_taken", lambda commission_id: ["run"] if commission_id == first.commission_id else [])
    _after, moved, failed = await host.brain._stop(first.commission_id, reason="again", notify=False)
    assert (moved, type(failed).__name__) == (False, "_CancelNotTaken")
    # A second one whose plugin run is told to end while the task agent cannot be closed: that is handed back.
    async def cancelled(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(host.brain._runner, "cancel_commission", cancelled)
    monkeypatch.setattr(host.brain._runner, "cancels_not_taken", lambda _commission_id: [])
    agent_down["value"] = True
    _after, moved, failed = await host.brain._stop(second.commission_id, reason="through a dispatch", notify=False)
    assert (moved, str(failed)) == (True, "the task agent did not close")
    # Its cancel asked and not taken by the plugin server (no exception): stopped, not confirmed; the
    # board's stop shows it stopped, as before, and the next stop asks again.
    not_taken = (third.commission_id, fourth.commission_id, fifth.commission_id)
    monkeypatch.setattr(host.brain._runner, "cancels_not_taken", lambda commission_id: ["run"] if commission_id in not_taken else [])
    agent_down["value"] = False
    _after, moved, failed = await host.brain._stop(third.commission_id, reason="through a dispatch", notify=False)
    assert (moved, type(failed).__name__) == (True, "_CancelNotTaken")
    assert (await host.brain.abort(fourth.commission_id, reason="from the board")).status == "cancelled"
    # Its cancel not taken and its task agent left open: the task agent is what is handed back (the
    # board passes over a cancel not taken, and would not say the task agent was left open).
    agent_down["value"] = True
    _after, moved, failed = await host.brain._stop(fifth.commission_id, reason="through a dispatch", notify=False)
    assert (moved, str(failed)) == (True, "the task agent did not close")
    # The board's stop says it failed, as it did.

    async def stop_with_a_failure(*_args: Any, **_kwargs: Any) -> Any:
        return after, True, RuntimeError("the plugin server is down")

    monkeypatch.setattr(host.brain, "_stop", stop_with_a_failure)
    with pytest.raises(RuntimeError, match="the plugin server is down"):
        await host.brain.abort(first.commission_id, reason="from the board")


def test_a_stop_that_failed_is_acted_on():
    from nekopower.host.reports import QUIET_RECEIPTS
    from nekopower.host.task_brain import _RECEIPTS_TO_ACT_ON

    # She is woken for it, and a turn that promised the stop counts as failed.
    assert "stop_failed" in _RECEIPTS_TO_ACT_ON and "stop_failed" not in QUIET_RECEIPTS


async def test_what_was_read_as_waiting_is_answered_as_it_was_read(server, hosts, tmp_path, monkeypatch):
    # A commission that ended between the two reads of the ledger is among those under way and those
    # that ended: it is answered as it was read, with the question it waited with.
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    question = {"kind": "question", "question": "Which title?", "id": "q1"}
    waiting = commission("c1", "write a post", route="task_agent", status="waiting_user", pending_question=_json.dumps(question))
    ended = commission("c1", "write a post", route="task_agent", status="done", session_id="s1")
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": True}]
    host.brain._decision = LexicalDecisionModel(decisions)
    answered: list[Any] = []

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="Cats", active=[waiting], recent=[ended], task_agent_available=True)

    async def answer(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs.get("question_id")))
        return True

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "answer", answer)

    receipt = await host.brain._first_round("Cats", "", "Lan", None, "en", "dispatch")

    assert receipt.kind == "answered" and answered == [("c1", "Cats", "q1")]


async def test_what_could_not_be_told_is_said_when_nekopower_was_switched_off_meanwhile(
    server, hosts, tmp_path, monkeypatch
):
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    on = {"value": True}
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: on["value"])
    working = commission("c1", "sort the photos", route="task_agent", status="working")

    class SwitchedOffMeanwhile(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                # Switched off while the reading was under way, which then failed.
                on["value"] = False
                raise RuntimeError("down")
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(SwitchedOffMeanwhile())

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="back up the notes", active=[working], task_agent_available=True)

    monkeypatch.setattr(host.brain, "_request", request)

    receipt = await host.brain._first_round("back up the notes", "", "Lan", None, "en", "dispatch")

    assert (receipt.kind, receipt.reason, receipt.unread) == ("no_capability", "disabled", True)
    assert receipt.text("en").endswith(RECEIPT_TEXTS["en"]["unread"])


async def test_several_requests_for_approval_waiting_tell_her_the_buttons_say_which(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.task_brain import Receipt
    from tests.unit.nekopower.test_host_decision import commission

    question = {"kind": "permission", "category": "run_command", "detail": {"command": "npm test"},
                "options": ["always", "session", "once", "deny"], "id": "q1"}
    waiting = [
        commission(f"c{n}", f"task {n}", route="task_agent", status="waiting_user", pending_question=_json.dumps(question))
        for n in (1, 2)
    ]
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": True}]
    host.brain._decision = LexicalDecisionModel(decisions)

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="allow the npm test one", active=waiting, task_agent_available=True)

    monkeypatch.setattr(host.brain, "_request", request)

    receipt = await host.brain._first_round("allow the npm test one", "", "Lan", None, "en", "dispatch")

    assert (receipt.kind, receipt.by_buttons) == ("ambiguous", True)
    assert receipt.text("en").endswith(RECEIPT_TEXTS["en"]["by_buttons"])
    plain = Receipt(kind="ambiguous", commissions=receipt.commissions).text("en")
    assert RECEIPT_TEXTS["en"]["by_buttons"] not in plain


def test_an_answer_not_understood_offers_what_words_can_give():
    from config.prompts.prompts_nekopower_brain import PERMISSION_OPTION_NAMES, RECEIPT_TEXTS

    # Typed or said, an answer allows once at most: the answers it names first are once and deny,
    # and always is left to the buttons.
    for lang, texts in RECEIPT_TEXTS.items():
        said, names = texts["unclear_answer"], PERMISSION_OPTION_NAMES[lang]
        assert names["once"] in said and names["deny"] in said, lang
        offered = max(said.index(names["once"]), said.index(names["deny"]))
        assert names["always"] not in said or said.index(names["always"]) > offered, lang


async def test_what_goes_on_with_one_that_ended_takes_it_as_it_ended(server, hosts, tmp_path, monkeypatch):
    # One that failed while the lists were read is among those under way and those that ended: what
    # goes on with it takes it as it ended (a failed one is taken up again, as it would be).
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    working = commission("c1", "sort the photos", route="task_agent", status="working", session_id="s1")
    failed = commission("c1", "sort the photos", route="task_agent", status="failed", session_id="s1")
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "add", "items": [2]}]
    host.brain._decision = LexicalDecisionModel(decisions)
    told: list[str] = []

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="also sort them by month", active=[working], recent=[failed], task_agent_available=True)

    async def tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append(commission_id)
        return True

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "tell", tell)

    receipt = await host.brain._first_round("also sort them by month", "", "Lan", None, "en", "dispatch")

    assert (receipt.kind, told) == ("told", ["c1"])


async def test_follow_up_reaches_working_task_during_project_pr_inspection(
    server, hosts, tmp_path, monkeypatch,
):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    workdir = str(tmp_path / "worktree")
    session = await host.ledger.create_session(lanlan_name="Lan", name="Exports", kind="single", workdir=workdir)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="修复导出", dispatch_text="修复导出", source="dispatch",
        route="task_agent", workdir=workdir, session_id=session.id,
    )
    assert (await host.ledger.transition(commission.id, "working")).applied
    await host.ledger.add_tree(
        id="inspected-worktree", project_dir=str(tmp_path), path=workdir, workdir=workdir,
        state="landing", commission_id=commission.id, pr_repository="github.com/acme/demo",
    )

    async def triage(_request: Any) -> Triage:
        return Triage(kind="tell", targets=[commission.id])

    told: list[tuple[str, str]] = []

    async def tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append((commission_id, text))
        return True

    monkeypatch.setattr(host.brain._decision, "triage", triage)
    monkeypatch.setattr(host.brain, "tell", tell)

    text = "再补一个导出回归测试"
    receipt = await _dispatch(host, text)

    assert (receipt.kind, receipt.commission_id) == ("told", commission.id)
    assert told == [(commission.id, text)]
    assert [item.id for item in await host.ledger.select()] == [commission.id]


@pytest.mark.parametrize(
    ("routing", "state", "review_starts_during_delivery"),
    [("tell", "blocked", False), ("continue", "failed", False), ("tell", "blocked", True)],
)
async def test_follow_up_does_not_create_a_new_task_during_pr_review(
    server, hosts, tmp_path, monkeypatch, routing, state, review_starts_during_delivery,
):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    workdir = str(tmp_path / "worktree")
    session = await host.ledger.create_session(lanlan_name="Lan", name="Exports", kind="single", workdir=workdir)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="修复导出", dispatch_text="修复导出", source="dispatch",
        route="task_agent", workdir=workdir, session_id=session.id,
    )
    if state == "blocked":
        assert (await host.ledger.transition(commission.id, "working")).applied
    assert (await host.ledger.transition(commission.id, state)).applied
    async def start_review() -> None:
        await host.ledger.add_tree(
            id="review-worktree", project_dir=str(tmp_path), path=workdir, workdir=workdir,
            state="pr_open", commission_id=commission.id, pr_repository="github.com/acme/demo",
            pr_url="https://github.com/acme/demo/pull/27",
        )

    if review_starts_during_delivery:
        tell = host.brain.tell

        async def deliver(commission_id: str, text: str, **kwargs: Any) -> bool:
            await start_review()
            return await tell(commission_id, text, **kwargs)

        monkeypatch.setattr(host.brain, "tell", deliver)
    else:
        await start_review()

    async def triage(_request: Any) -> Triage:
        return Triage(kind=routing, targets=[commission.id])

    monkeypatch.setattr(host.brain._decision, "triage", triage)

    receipt = await _dispatch(host, "再补一个导出回归测试")

    assert (receipt.kind, receipt.reason, receipt.commission_id) == ("no_capability", "pr_under_review", commission.id)
    assert "等待评审" in receipt.text("zh")
    assert [item.id for item in await host.ledger.select()] == [commission.id]
    assert (await host.ledger.get(commission.id)).status == state
    assert not await host.ledger.has_event(commission.id, "told")


@pytest.mark.parametrize("reason", ["disabled", "stopped"])
async def test_failed_follow_up_does_not_file_a_task_when_pr_lookup_overlaps_a_stop(
    server, hosts, tmp_path, monkeypatch, reason,
):
    from nekopower.host.decision import DecisionRequest, Triage
    from tests.unit.nekopower.test_host_decision import commission

    enabled = True
    delivery_attempted = False
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: enabled)
    target = commission("c1", "sort the photos", route="task_agent", status="blocked", session_id="s1")
    text = "also sort them by month"

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text=text, active=[target], task_agent_available=True)

    async def triage(_request: DecisionRequest) -> Triage:
        return Triage(kind="tell", targets=[target.id])

    async def decline(*_args: Any, **_kwargs: Any) -> bool:
        nonlocal delivery_attempted
        delivery_attempted = True
        return False

    async def check_pr(commission_id: str) -> bool:
        nonlocal enabled
        assert commission_id == target.id
        await asyncio.sleep(0)
        if delivery_attempted:
            if reason == "disabled":
                enabled = False
            else:
                host.brain._dispatch_generation += 1
        return False

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain._decision, "triage", triage)
    monkeypatch.setattr(host.brain, "tell", decline)
    monkeypatch.setattr(host.ledger, "awaits_project_pr", check_pr)

    receipt = await _dispatch(host, text)

    assert delivery_attempted
    assert (receipt.kind, receipt.reason) == ("no_capability", reason)
    assert not await host.ledger.select()


async def test_what_adds_to_work_is_not_passed_on_once_everything_was_stopped_meanwhile(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    stuck = commission("c1", "sort the photos", route="task_agent", status="blocked", session_id="s1")
    on = {"value": True}
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: on["value"])
    told: list[Any] = []
    stop_meanwhile = {"value": ""}

    class Reading(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            # Everything is stopped, or NekoPower switched off, while the reading waits for the model.
            if tier == "under_way" and stop_meanwhile["value"] == "stopped":
                host.brain._dispatch_generation += 1
            if tier == "under_way" and stop_meanwhile["value"] == "switched off":
                on["value"] = False
            return await super().complete(tier, messages)

    decisions = Reading()
    decisions.under_way = [{"does": "add", "items": [1]}]
    host.brain._decision = LexicalDecisionModel(decisions)

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="also sort them by month", active=[stuck], task_agent_available=True)

    async def tell(commission_id: str, text: str, *, still_wanted: Any = None) -> bool:
        told.append((commission_id, still_wanted() if still_wanted else None))
        return True

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "tell", tell)

    receipt = await host.brain._first_round("also sort them by month", "", "Lan", None, "en", "dispatch")
    # Passed on, with what tells it the stop has not come since (for one that is started again).
    assert (receipt.kind, told) == ("told", [("c1", True)])

    for meanwhile, reason in (("stopped", "stopped"), ("switched off", "disabled")):
        told.clear()
        stop_meanwhile["value"] = meanwhile
        receipt = await host.brain._first_round("also sort them by month", "", "Lan", None, "en", "dispatch")
        assert (receipt.kind, receipt.reason, told) == ("no_capability", reason, []), meanwhile


async def test_a_late_receipt_that_could_not_tell_what_the_sentence_did_wakes_her(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.reports import KIND_RECEIPT
    from tests.unit.nekopower.test_host_decision import commission

    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    working = commission("c1", "sort the photos", route="task_agent", status="working")

    class Slow(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await asyncio.sleep(0.2)
                raise RuntimeError("the model did not answer")
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Slow())

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="ok", active=[working], task_agent_available=True)

    monkeypatch.setattr(host.brain, "_request", request)

    receipt = await host.brain.dispatch("ok", lanlan_name="Lan", lang="en")
    assert receipt.kind == "received"
    await host.brain.settle()

    # Its conclusion (new work, could not be told) wakes her: a question it may have answered still waits.
    (late,) = await outbox(host, KIND_RECEIPT)
    # (Accepted, which would come along with her next turn, is said at once.)
    assert (late.payload["receipt"], late.payload["delivery_mode"]) == ("accepted", "proactive")


async def test_a_late_receipt_is_not_told_once_everything_was_stopped(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.reports import KIND_RECEIPT
    from tests.unit.nekopower.test_host_decision import commission

    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.05)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    working = commission("c1", "sort the photos", route="task_agent", status="working")

    class Slow(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await asyncio.sleep(0.2)
                # Everything is stopped while the first round is still reading.
                host.brain._dispatch_generation += 1
                return '{"does": "stop", "items": [1], "named": true}'
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Slow())

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="stop it", active=[working], task_agent_available=True)

    async def stop(*_args: Any, **_kwargs: Any) -> Any:
        return working, True, None

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "_stop", stop)

    assert (await host.brain.dispatch("stop it", lanlan_name="Lan", lang="en")).kind == "received"
    await host.brain.settle()

    # What the round came to is over with the stop of everything: nothing of it is told now.
    assert await outbox(host, KIND_RECEIPT) == []

    # Nor when everything is stopped after the round is over but before its receipt is written.
    async def stop_now(*_args: Any, **_kwargs: Any) -> Any:
        return working, True, None

    class Quick(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await asyncio.sleep(0.2)
                return '{"does": "stop", "items": [1], "named": true}'
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Quick())
    monkeypatch.setattr(host.brain, "_stop", stop_now)
    spawn = host.brain._spawn
    spawned = {"count": 0}

    def spawn_then_stop_everything(coroutine: Any) -> Any:
        spawned["count"] += 1
        if spawned["count"] == 2:
            # The receipt is on its way: everything is stopped before it is written.
            host.brain._dispatch_generation += 1
        return spawn(coroutine)

    monkeypatch.setattr(host.brain, "_spawn", spawn_then_stop_everything)
    assert (await host.brain.dispatch("stop it", lanlan_name="Lan", lang="en")).kind == "received"
    await host.brain.settle()
    assert await outbox(host, KIND_RECEIPT) == []
    monkeypatch.setattr(host.brain, "_spawn", spawn)
    host.brain._decision = LexicalDecisionModel(Slow())

    # Not a stop that could not confirm what it ran ended: stopping everything does not take that
    # one up again, and she says so.
    async def stop_not_confirmed(*_args: Any, **_kwargs: Any) -> Any:
        return working, True, RuntimeError("the plugin server is down")

    monkeypatch.setattr(host.brain, "_stop", stop_not_confirmed)
    assert (await host.brain.dispatch("stop it", lanlan_name="Lan", lang="en")).kind == "received"
    await host.brain.settle()
    (late,) = await outbox(host, KIND_RECEIPT)
    assert (late.payload["receipt"], late.payload["delivery_mode"]) == ("stop_failed", "proactive")


async def test_an_answer_read_while_everything_was_stopped_is_not_given(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    question = {"kind": "permission", "category": "run_command", "detail": {"command": "npm test"},
                "options": ["always", "session", "once", "deny"], "id": "q1"}
    waiting = commission("c1", "run the tests", route="task_agent", status="waiting_user", pending_question=_json.dumps(question))
    on = {"value": True}
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: on["value"])
    meanwhile = {"value": ""}

    class Reading(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "answer_choice" and meanwhile["value"] == "stopped":
                host.brain._dispatch_generation += 1
            if tier == "answer_choice" and meanwhile["value"] == "switched off":
                on["value"] = False
            return await super().complete(tier, messages)

    decisions = Reading()
    decisions.under_way = [{"does": "answer", "items": [1], "named": True}]
    decisions.choices = [{"answers": 1, "choice": "once"}]
    host.brain._decision = LexicalDecisionModel(decisions)
    answered: list[str] = []

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="yes", active=[waiting], task_agent_available=True)

    async def answer(commission_id: str, *_args: Any, **_kwargs: Any) -> bool:
        answered.append(commission_id)
        return True

    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "answer", answer)

    assert (await host.brain._first_round("yes", "", "Lan", None, "en", "dispatch")).kind == "answered"
    for stop, reason in (("stopped", "stopped"), ("switched off", "disabled")):
        answered.clear()
        meanwhile["value"] = stop
        receipt = await host.brain._first_round("yes", "", "Lan", None, "en", "dispatch")
        assert (receipt.kind, receipt.reason, answered) == ("no_capability", reason, []), stop
        on["value"] = True


def test_what_waits_for_approval_is_read_out_with_the_answers_words_can_give():
    import json as _json

    from config.prompts.prompts_nekopower_brain import PERMISSION_OPTION_NAMES
    from nekopower.host.reports import describe_permission
    from nekopower.host.task_brain import pending_question_text, waiting_row
    from tests.unit.nekopower.test_host_decision import commission

    question = {"kind": "permission", "category": "run_command", "detail": {"command": "npm test"},
                "options": ["always", "session", "once", "deny"], "id": "q1"}
    waiting = commission("c1", "run the tests", route="task_agent", status="waiting_user", pending_question=_json.dumps(question))
    names = PERMISSION_OPTION_NAMES["zh"]
    # What she reads out to the user: once and deny, and the buttons for the rest (typed, those allow once).
    for said in (pending_question_text(waiting, "zh"), waiting_row("-", waiting, "{question}", "zh")):
        assert f"（{names['once']} / {names['deny']}）" in said or f"({names['once']} / {names['deny']})" in said, said
        assert f"{names['always']} / {names['session']}：请点问话上的按钮" in said, said
    # What the model reads (the first request) still has every answer on offer.
    assert describe_permission(question, "en").endswith("(always allow / allow for this session / allow this once / deny)")


def test_a_receipt_says_when_what_the_sentence_does_with_the_work_could_not_be_told():
    import types

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.task_brain import Receipt

    one = types.SimpleNamespace(id="c1", title="查一下上海的天气", status="working")
    note = RECEIPT_TEXTS["zh"]["unread"]
    for kind in ("accepted", "duplicate", "no_capability"):
        told = Receipt(kind=kind, commissions=[one], reason="no_match").text("zh")
        not_told = Receipt(kind=kind, commissions=[one], reason="no_match", unread=True).text("zh")
        assert not_told == f"{told} {note}" and note not in told, kind


async def test_a_result_arriving_after_the_stop_does_not_overwrite_it(server, hosts, tmp_path):
    release = asyncio.Event()
    started = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await release.wait()
        return finish({"reply": "sunny after all"})

    _weather(server, slow)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)

    # Stop it in the ledger only, leaving the call to finish on its own, the
    # way a result can race a stop.
    moved = await host.ledger.transition(first.commission_id, "cancelled", reason="stopped by the user")
    assert moved.applied
    release.set()
    await host.brain.settle()

    after = await host.ledger.get(first.commission_id)
    assert (after.status, after.status_reason, after.result_summary) == ("cancelled", "stopped by the user", None)
    assert await outbox(host, "task_result") == []
    refused = [event.payload for event in await host.ledger.events(first.commission_id) if event.type == "transition_refused"]
    assert refused == [{"from": "cancelled", "to": "done", "reason": "run_succeeded"}]


async def test_stop_from_the_board_reports_it_to_her(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)

    stopped = await host.abort(first.commission_id, reason="stopped on the board")

    assert stopped.status == "cancelled"
    (report,) = await outbox(host, "task_result")
    assert (report.payload["status"], report.payload["success"]) == ("cancelled", False)


async def test_stopping_twice_or_an_unknown_commission_is_harmless(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    first = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)

    await host.abort(first.commission_id, reason="first")
    again = await host.abort(first.commission_id, reason="second")

    assert again.status == "cancelled" and again.status_reason == "first"
    assert await host.abort("no-such-commission") is None
    assert len(await outbox(host, "task_result")) == 1


async def test_being_stopped_twice_on_the_same_entry_becomes_an_inferred_preference(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))

    for text in ("查一下上海的天气", "查一下北京的天气"):
        started.clear()
        receipt = await _dispatch(host, text)
        await asyncio.wait_for(started.wait(), 5)
        await host.abort(receipt.commission_id)
        if text == "查一下上海的天气":
            (entry_,) = await host.preferences.list()
            assert (entry_.origin, entry_.active, entry_.observations) == ("inferred", False, 1)

    (entry_,) = await host.preferences.list()
    assert (entry_.origin, entry_.active, entry_.observations) == ("inferred", True, 2)
    assert "weather.today" in entry_.text


async def test_a_stop_with_nothing_there_is_read_as_any_sentence(server, hosts, tmp_path):
    # With nothing under way and nothing ended lately there is no work it may be about: no model reads it,
    # and it goes on as any other sentence (here: nothing can do it). What says stop while only work that
    # ended is there is told that nothing is under way (``test_host_decision.py``).
    _weather(server)
    decisions = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, decisions)

    receipt = await _dispatch(host, "算了")

    assert decisions.under_way_calls == [] and receipt.kind == "no_capability" and not receipt.unread


async def test_stop_without_saying_which_lists_the_candidates(server, hosts, tmp_path):
    started = await _slow_weather(server)
    server.add_plugin(plugin("lamp", "Controls the desk lamp 台灯", [entry("switch", "Switch")], keywords=["台灯"]))
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today"), pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)
    one = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)
    two = await _dispatch(host, "查一下北京的天气")
    await wait_status(host, two.commission_id, "working")

    receipt = await _dispatch(host, "算了")

    assert receipt.kind == "ambiguous"
    assert {item.id for item in receipt.commissions} == {one.commission_id, two.commission_id}
    text = receipt.text("zh")
    assert "查一下上海的天气" in text and "查一下北京的天气" in text
    # Nothing was stopped.
    assert (await host.ledger.get(one.commission_id)).status == "working"


async def test_stop_without_saying_which_leaves_child_task_agents_out(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    lead, _created = await host.ledger.create(
        lanlan_name="Lan", title="整理照片", dispatch_text="整理下载文件夹里的照片", user_text="帮我整理照片",
        source="dispatch",
    )
    await host.ledger.transition(lead.id, "working", route="task_agent")
    children = []
    for number in range(2):
        child, _created = await host.ledger.create(
            lanlan_name="Lan", title=f"子任务{number}", dispatch_text=f"按月份分第{number}批照片",
            user_text="帮我整理照片", source="task_agent", parent_id=lead.id,
        )
        await host.ledger.transition(child.id, "working", route="task_agent")
        children.append(child)

    receipt = await _dispatch(host, "算了，别弄了")

    # Her task agent started the other two; she only ever dispatched this one.
    assert (receipt.kind, receipt.commission_id) == ("stopped", lead.id)
    assert (await host.ledger.get(lead.id)).status == "cancelled"


async def test_a_new_dispatch_is_not_taken_for_a_repeat_of_a_child_task_agent(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    lead, _created = await host.ledger.create(
        lanlan_name="Lan", title="出门准备", dispatch_text="帮他准备出门", user_text="我要出门了", source="dispatch",
    )
    await host.ledger.transition(lead.id, "working", route="task_agent")
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="天气", dispatch_text="查一下上海的天气然后汇总",
        user_text="我要出门了", source="task_agent", parent_id=lead.id,
    )
    await host.ledger.transition(child.id, "working", route="task_agent")

    receipt = await _dispatch(host, "查一下上海的天气", user_text="我要出门了")

    assert receipt.kind == "accepted"
    await wait_status(host, receipt.commission_id, "done")


# ---------------------------------------------------------------------------
# Deferred results
# ---------------------------------------------------------------------------


async def test_deferred_binding_skipped_when_audit_is_full(server, hosts, tmp_path, monkeypatch, caplog):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    item, _ = await host.ledger.create(lanlan_name="Lan", title="reminder", dispatch_text="later", source="dispatch")
    await host.ledger.transition(item.id, "working")
    monkeypatch.setattr(call_audit, "BUDGET_BYTES", call_audit.RECORD_BYTES)
    await host.brain._bind_deferred(item, "reminder", "reminder-id")
    assert "deferred binding skipped" in caplog.text
    assert server.run_requests == []


async def test_deferred_work_stopped_before_it_is_bound_does_not_call_the_plugin(server, hosts, tmp_path):
    bound: list[dict[str, Any]] = []

    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reminder_id": "r-7", "reply": "will remind at five"})

    async def bind_task(args: dict[str, Any]) -> dict[str, Any]:
        bound.append(args)
        return finish({"reply": "bound"})

    server.add_plugin(
        plugin("memo", "Memos and reminders 提醒", [entry("add", "Add a reminder"), entry("bind_task", "Bind")]),
        add=add,
        bind_task=bind_task,
    )
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("memo", "add")]))
    held: list[Any] = []
    spawn = host.brain._spawn

    def hold_binding(coroutine: Any, **kwargs: Any) -> Any:
        if "_bind_deferred" in getattr(coroutine, "__qualname__", ""):
            held.append(coroutine)
            return None
        return spawn(coroutine, **kwargs)

    host.brain._spawn = hold_binding

    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(lambda: held, what="the binding being started")
    # Stopped before the binding gets to call the plugin.
    await host.abort(receipt.commission_id)
    # The binding now runs to its end.
    assert await held[0] is None

    assert bound == []
    assert (await host.ledger.get(receipt.commission_id)).status == "cancelled"


async def test_deferred_result_stays_open_until_the_plugin_calls_back(server, hosts, tmp_path):
    bound: list[dict[str, Any]] = []

    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reminder_id": "r-7", "reply": "will remind at five"})

    async def bind_task(args: dict[str, Any]) -> dict[str, Any]:
        bound.append({key: value for key, value in args.items() if key != "_ctx"})
        return finish({"reply": "bound"})

    server.add_plugin(
        plugin("memo", "Memos and reminders 提醒", [entry("add", "Add a reminder"), entry("bind_task", "Bind")]),
        add=add,
        bind_task=bind_task,
    )
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("memo", "add")]))

    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(lambda: bound, what="the deferred work being bound")

    commission = await host.ledger.get(receipt.commission_id)
    assert commission.status == "working"
    assert commission.deferred_until is not None
    assert bound == [{"reminder_id": "r-7", "agent_task_id": receipt.commission_id}]
    assert await outbox(host, "task_result") == []

    assert await host.complete_deferred(receipt.commission_id) is True
    assert (await host.ledger.get(receipt.commission_id)).status == "done"
    assert await host.complete_deferred(receipt.commission_id) is False


async def test_deferred_result_whose_callback_never_comes_fails(server, hosts, tmp_path):
    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reply": "later"})

    server.add_plugin(plugin("memo", "Memos 提醒", [entry("add", "Add a reminder")]), add=add)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("memo", "add")]))
    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(
        lambda: _deferred(host, receipt.commission_id), what="the commission being marked deferred"
    )

    await host.ledger.update(receipt.commission_id, deferred_until=host.ledger._clock() - 1)
    assert await host.brain.expire_deferred() == 1

    failed = await host.ledger.get(receipt.commission_id)
    assert (failed.status, failed.status_reason) == ("failed", "Deferred task timeout (callback not received)")
    # Reported once, the way a failed plugin call is, and its timer is gone.
    (report,) = await outbox(host, "task_result")
    assert (report.payload["status"], report.payload["success"]) == ("failed", False)
    assert report.payload["task_id"] == receipt.commission_id
    assert report.payload["channel"] == "user_plugin"
    assert "callback not received" in report.payload["error_message"]
    assert report.payload["source_kind"] == "plugin"
    assert receipt.commission_id not in host.brain._deferred_timers
    assert await host.brain.expire_deferred() == 0
    assert len(await outbox(host, "task_result")) == 1


@pytest.mark.parametrize("delivery", ["passive", "silent"])
async def test_a_deferred_timeout_is_reported_the_way_the_plugin_asked(server, hosts, tmp_path, delivery):
    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reply": "later"}, delivery=delivery)

    server.add_plugin(plugin("memo", "Memos 提醒", [entry("add", "Add a reminder")]), add=add)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("memo", "add")]))
    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(
        lambda: _deferred(host, receipt.commission_id), what="the commission being marked deferred"
    )

    await host.ledger.update(receipt.commission_id, deferred_until=host.ledger._clock() - 1)
    assert await host.brain.expire_deferred() == 1

    reports = await outbox(host, "task_result")
    if delivery == "silent":
        assert reports == []
    else:
        (report,) = reports
        assert report.payload["delivery_mode"] == "passive"


async def _deferred(host: Any, commission_id: str) -> bool:
    commission = await host.ledger.get(commission_id)
    return commission is not None and commission.deferred_until is not None


async def test_completing_something_that_is_not_deferred_is_refused(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    receipt = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)

    assert await host.complete_deferred(receipt.commission_id) is False
    assert (await host.ledger.get(receipt.commission_id)).status == "working"


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------


async def test_progress_query_reads_the_ledger_and_calls_no_model(server, hosts, tmp_path):
    started = await _slow_weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)
    receipt = await _dispatch(host, "查一下上海的天气")
    await asyncio.wait_for(started.wait(), 5)
    calls_before = llm.count()
    plugin_fetches = server.plugins_requests

    answer = await host.query("现在在办什么", lanlan_name="Lan", lang="zh")

    assert llm.count() == calls_before
    assert answer.model_calls == 0
    assert answer.text == "在办的事：\n- 查一下上海的天气 (进行中)"
    assert [item.id for item in answer.commissions] == [receipt.commission_id]
    # Not even the plugin list is needed for it.
    assert server.plugins_requests == plugin_fetches


async def test_query_finds_a_finished_commission_and_its_result(server, hosts, tmp_path):
    _weather(server)
    server.add_plugin(
        plugin("lamp", "Controls the desk lamp 台灯", [entry("switch", "Switch")], keywords=["台灯"]),
        switch=_returns(finish({"reply": "台灯已关"})),
    )
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"}), pick_plugin("lamp", "switch")])
    host = _host(hosts, tmp_path, server, llm)
    weather = await _dispatch(host, "查一下上海的天气")
    await wait_status(host, weather.commission_id, "done")
    lamp = await _dispatch(host, "把台灯关掉")
    await wait_status(host, lamp.commission_id, "done")

    answer = await host.query("台灯关了吗", lanlan_name="Lan", lang="zh")

    lines = answer.text.splitlines()
    assert lines[0] == "最近办完的："
    # The one the question is about comes first; >1 item shows unambiguous 6-char short IDs.
    assert lines[1] == f"- [{lamp.commission_id[:6]}] 把台灯关掉 (已完成) 结果：台灯已关"
    assert lines[2] == f"- [{weather.commission_id[:6]}] 查一下上海的天气 (已完成) 结果：sunny in Shanghai"


def _returns(envelope: dict[str, Any]) -> Any:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        return envelope

    return handler


async def test_a_stop_still_under_way_when_the_host_closes_is_ended_with_it(server, hosts, tmp_path, monkeypatch):
    import config.nekopower_settings as settings

    monkeypatch.setattr(settings, "HOST_CLOSE_STOP_WAIT_SECONDS", 0.05)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    never = asyncio.Event()
    ended: list[str] = []

    async def stuck_stop() -> None:
        try:
            await never.wait()
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    stopping = asyncio.ensure_future(stuck_stop())
    host.brain._stopping.add(stopping)
    stopping.add_done_callback(host.brain._stopping.discard)
    await asyncio.sleep(0)

    await host.brain.close()

    # Not left running against a ledger that is about to be closed.
    assert stopping.cancelled() and ended == ["cancelled"]
    assert host.brain._stopping == set()


async def test_query_with_nothing_on_record(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    answer = await host.query("", lanlan_name="Lan", lang="en")

    assert answer.text == "There is no task on record."
    assert answer.commissions == []


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("zh", "没有任务记录。查询只看已经交办的任务；要查资料、查状态或办事，请用派发。"),
        (
            "en",
            "There is no task on record. A query only looks at tasks already handed over; "
            "to look something up, check a status or get something done, dispatch it.",
        ),
    ],
)
async def test_a_question_that_finds_no_task_says_what_a_query_is_for(server, hosts, tmp_path, lang, expected):
    # Asked like this she has usually mistaken "look it up" for a query; a
    # bare "no record" then reads to her as "there is none".
    _weather(server)
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)

    answer = await host.query("汐音阁现在有什么定时任务", lanlan_name="Lan", lang=lang)

    assert answer.text == expected
    assert answer.commissions == []
    assert llm.calls == []


async def test_a_question_that_finds_a_task_lists_it_without_that_note(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    receipt = await _dispatch(host, "查一下上海的天气")
    await wait_status(host, receipt.commission_id, "done")

    answer = await host.query("天气查得怎么样了", lanlan_name="Lan", lang="zh")

    assert answer.text.startswith("最近办完的：\n- 查一下上海的天气")
    assert "派发" not in answer.text


def test_the_note_exists_in_every_language_and_stays_short():
    from config.prompts.prompts_nekopower_brain import QUERY_TEXTS
    from utils.tokenize import count_tokens

    assert set(QUERY_TEXTS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for lang, words in QUERY_TEXTS.items():
        # The fact first, as before; then what to use instead.
        assert words["empty_asked"].startswith(words["empty"]), lang
        assert len(words["empty_asked"]) > len(words["empty"]) + 10, lang
        assert count_tokens(words["empty_asked"]) <= 60, lang


async def test_query_lists_only_her_own_commissions(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today")]))
    mine = await _dispatch(host, "查一下上海的天气", lanlan_name="Lan")
    await wait_status(host, mine.commission_id, "done")

    other = await host.query("", lanlan_name="Tian", lang="zh")

    assert other.text == "没有任务记录。"


async def test_query_view_has_at_most_eight_rows_and_860_tokens(server, hosts, tmp_path):
    from config.nekopower_settings import (
        QUERY_LEDGER_ROWS,
        QUERY_PERMISSION_ROW_MAX_TOKENS,
        QUERY_PROGRESS_MAX_TOKENS,
        QUERY_RESULT_MAX_TOKENS,
        QUERY_ROW_MAX_TOKENS,
        QUERY_USAGE_MAX_TOKENS,
    )
    from utils.tokenize import count_tokens

    assert (QUERY_LEDGER_ROWS, QUERY_RESULT_MAX_TOKENS) == (8, 860)
    # A line was given the room for what its commission used when that was added to it (80 and 120
    # before), and the whole answer (400 before) the room for that in every line: 520. Then the whole
    # answer 340 more for where the work under way is at: two lines of it at their longest
    # (QUERY_PROGRESS_MAX_TOKENS each), or six to nine at what such a line measured (36 to 50).
    assert (QUERY_ROW_MAX_TOKENS, QUERY_PERMISSION_ROW_MAX_TOKENS, QUERY_USAGE_MAX_TOKENS) == (100, 150, 16)
    # Room for what is being done (60 at most) and the milestone (80 at most), with their labels.
    assert QUERY_PROGRESS_MAX_TOKENS == 170
    before_usage, before_progress = 400, 520
    assert before_progress - before_usage <= QUERY_LEDGER_ROWS * QUERY_USAGE_MAX_TOKENS
    for_progress = QUERY_RESULT_MAX_TOKENS - before_progress
    assert 2 * QUERY_PROGRESS_MAX_TOKENS <= for_progress < 3 * QUERY_PROGRESS_MAX_TOKENS
    assert 6 * 50 <= for_progress < 10 * 36
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    long = "很长很长的结果 " * 300
    for number in range(20):
        # Those that end with titles far past any a dispatch gives (one of 24 tokens at most): a line
        # cut to its room. Those under way with titles of that length, so their lines are long by
        # where they are at.
        title = f"任务{number} " + "标题 " * (100 if number % 2 else 8)
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=f"任务{number}", source="dispatch", route="task_agent",
        )
        await host.ledger.transition(commission.id, "working")
        # Where the work is at, as long as it can be: what it is doing and a long milestone.
        await host.ledger.append_event(
            commission.id, "tool_start", {"tool_name": "read", "tool_call_id": f"t{number}", "args": {"file_path": "很长的路径 " * 50}}
        )
        await host.ledger.append_event(commission.id, "report", {"status": "progress", "summary": "很长很长的进展 " * 300})
        if number % 2:
            await host.ledger.transition(commission.id, "done", result_summary=long)

    answer = await host.query("", lanlan_name="Lan", lang="zh")

    rows = [line for line in answer.text.splitlines() if line.startswith("- ")]
    assert len(answer.commissions) == QUERY_LEDGER_ROWS
    assert len(rows) <= QUERY_LEDGER_ROWS
    assert count_tokens(answer.text) <= QUERY_RESULT_MAX_TOKENS
    under_way = [row for row in rows if "使魔最近汇报的进展：" in row]
    # The lines of work under way say where it is at (else nothing of this is tried), each within
    # the room it is given for that; the others within the room of a line.
    assert under_way and all("正在做：" in row for row in under_way)
    assert all(count_tokens(row) <= QUERY_ROW_MAX_TOKENS + QUERY_PROGRESS_MAX_TOKENS for row in under_way)
    assert all(count_tokens(row) <= QUERY_ROW_MAX_TOKENS for row in rows if row not in under_way)


async def test_can_it_be_done_agrees_with_the_dispatch_receipt_and_files_nothing(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(coarse=[], fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)

    can_weather = await host.query("能不能查天气", lanlan_name="Lan", lang="zh")
    unsure = await host.query("能不能 zzz qqq", lanlan_name="Lan", lang="zh")

    assert (can_weather.can_do, can_weather.model_calls) == (True, 0)
    assert can_weather.text == "能办：有对得上的插件（weather）。"
    # Nothing matches locally and there is no task agent. A dispatch would let
    # the small model look before saying no; a query asks no model, so it does
    # not say no either.
    assert (unsure.can_do, unsure.reason, unsure.model_calls) == (None, "", 0)
    assert unsure.text == "没找到现成的能力，真要办可以派发试试。"
    assert llm.calls == []
    # Nothing was filed and nothing ran.
    assert await host.ledger.select() == []
    assert server.calls == []
    # The dispatch of the first sentence is accepted, as the query said; the
    # second one gets its conclusion from the coarse screen.
    assert (await _dispatch(host, "查天气")).kind == "accepted"
    assert (await _dispatch(host, "zzz qqq")).kind == "no_capability"
    assert llm.tiers().count("coarse") == 1


async def test_can_it_be_done_with_nothing_installed_is_a_plain_no(server, hosts, tmp_path):
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)

    answer = await host.query("can you book a flight", lanlan_name="Lan", lang="en")

    # No model is needed to know this, and a dispatch says the same.
    assert (answer.can_do, answer.reason, answer.model_calls) == (False, "not_installed", 0)
    assert answer.text == "Cannot be done: nothing that can do this is installed"
    assert (await _dispatch(host, "book a flight")).reason == "not_installed"
    assert llm.calls == []


async def test_can_it_be_done_with_a_task_agent_available(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)

    answer = await host.query("can you tidy my desktop", lanlan_name="Lan", lang="en")

    assert (answer.can_do, answer.model_calls) == (True, 0)
    assert answer.text == "Can be done: a familiar can take it."


async def test_full_language_codes_are_understood(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "台北"})]))

    receipt = await _dispatch(host, "查一下台北的天气", lang="zh-HK")
    done = await wait_status(host, receipt.commission_id, "done")
    answer = await host.query("", lanlan_name="Lan", lang="zh_CN")

    assert done.lang == "zh-TW"
    assert receipt.text("zh-CN") == "已受理：查一下台北的天气"
    assert receipt.text("ja-JP") == "受け付けました：查一下台北的天气"
    assert answer.text.startswith("最近办完的：")
    assert (await host.query("", lanlan_name="Nobody", lang="xx")).text == "There is no task on record."


async def test_receipts_render_in_every_language(server, hosts, tmp_path):
    from config.prompts.prompts_nekopower_brain import (
        COMMISSION_STATUS_WORDS,
        NO_CAPABILITY_REASONS,
        QUERY_TEXTS,
        RECEIPT_TEXTS,
    )
    from nekopower.host.ledger import STATUSES

    languages = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for table in (COMMISSION_STATUS_WORDS, NO_CAPABILITY_REASONS, QUERY_TEXTS, RECEIPT_TEXTS):
        assert set(table) == languages
        assert len({frozenset(values) for values in table.values()}) == 1
    assert set(COMMISSION_STATUS_WORDS["en"]) == set(STATUSES)
    assert set(NO_CAPABILITY_REASONS["en"]) == {
        "disabled", "not_installed", "not_enabled", "denied", "no_match", "stopped", "pr_under_review",
        "pr_delivery_new_task_only", "pr_delivery_needs_task_agent", "pr_delivery_unconfirmed",
    }
    assert set(RECEIPT_TEXTS["en"]) == {
        "accepted", "received", "duplicate", "no_capability", "stopped", "told", "answered",
        "ambiguous", "nothing_active", "unclear_answer", "joined", "unread", "narrowed", "stop_failed", "by_buttons",
        "stop_unconfirmed", "left_running", "left_running_more", "also_new", "also_new_not_dispatched",
    }


# ---------------------------------------------------------------------------
# A caller that goes away
# ---------------------------------------------------------------------------


async def test_run_is_cancelled_when_its_caller_is_cancelled_while_waiting(server, hosts, tmp_path):
    started = await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    calling = asyncio.ensure_future(
        host.runner.run_entry(commission_id="c1", plugin_id="weather", entry_id="today", args={})
    )
    await asyncio.wait_for(started.wait(), 5)
    await wait_until(lambda: host.runner.active_runs("c1"), what="the run being known to the caller")
    (run,) = server.runs()
    assert host.runner.active_runs("c1") == [run.run_id]
    calling.cancel()
    await asyncio.gather(calling, return_exceptions=True)

    await wait_until(lambda: server.cancelled == [("weather", run.run_id)], what="the run being cancelled")
    assert calling.cancelled()
    # The cancel goes out in the background; the run is forgotten once the
    # plugin server's answer to it is back.
    await wait_until(lambda: host.runner.active_runs("c1") == [], what="the run being forgotten")


async def test_run_is_cancelled_when_its_caller_is_cancelled_while_the_request_is_under_way(server, hosts, tmp_path):
    started = await _slow_weather(server)
    answer_may_return = asyncio.Event()

    class SlowAnswers:
        """A client whose POST has reached the server but whose answer is still on its way."""

        def __init__(self, **kwargs: Any) -> None:
            self._client = server.client(**kwargs)

        async def __aenter__(self) -> Any:
            await self._client.__aenter__()
            return self

        async def __aexit__(self, *exc: Any) -> Any:
            return await self._client.__aexit__(*exc)

        async def post(self, url: str, **kwargs: Any) -> Any:
            response = await self._client.post(url, **kwargs)
            if url.endswith("/runs"):
                await answer_may_return.wait()
            return response

        async def get(self, url: str, **kwargs: Any) -> Any:
            return await self._client.get(url, **kwargs)

    from nekopower.host.plugin_runs import audited_run_entry

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), client_factory=SlowAnswers)
    await host.ledger.create(id="c1", lanlan_name="Lan", title="weather", dispatch_text="weather", source="dispatch")
    calling = asyncio.ensure_future(
        audited_run_entry(host.ledger, host.runner, commission_id="c1", plugin_id="weather", entry_id="today", args={})
    )
    await asyncio.wait_for(started.wait(), 5)
    (run,) = server.runs()
    # The run exists on the plugin server; the caller does not know its id yet.
    assert host.runner.active_runs("c1") == []
    calling.cancel()
    await asyncio.gather(calling, return_exceptions=True)
    assert calling.cancelled()
    assert server.cancelled == []

    answer_may_return.set()

    # The answer is still read, and the run it names is cancelled and linked to the original call.
    await wait_until(lambda: server.cancelled == [("weather", run.run_id)], what="the run being cancelled")
    _root, step = await host.ledger.run(lambda db: call_audit.read_trace(db, "c1", now=host.ledger._clock()))
    assert (step["status"], step["run_id"], step["target"]) == ("cancelled", run.run_id, "plugin:weather:today")


async def test_run_is_cancelled_when_its_caller_is_cancelled_right_after_it_was_created(server, hosts, tmp_path):
    await _slow_weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    created = asyncio.Event()

    async def run_created(run_id: str) -> None:
        created.set()
        # The caller is cancelled here, before it has begun to wait for the run.
        await asyncio.Event().wait()

    calling = asyncio.ensure_future(
        host.runner.run_entry(
            commission_id="c1", plugin_id="weather", entry_id="today", args={}, on_run_created=run_created
        )
    )
    await asyncio.wait_for(created.wait(), 5)
    (run,) = server.runs()
    calling.cancel()
    await asyncio.gather(calling, return_exceptions=True)

    await wait_until(lambda: server.cancelled == [("weather", run.run_id)], what="the run being cancelled")
    await wait_until(lambda: host.runner.active_runs("c1") == [], what="the run being forgotten")


async def test_a_failing_run_listener_does_not_cost_the_result(server, hosts, tmp_path):
    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    async def run_created(run_id: str) -> None:
        raise RuntimeError("could not record the run")

    outcome = await host.runner.run_entry(
        commission_id="c1", plugin_id="weather", entry_id="today", args={"city": "Lyon"}, on_run_created=run_created
    )

    assert outcome.success is True
    assert outcome.data == {"reply": "sunny in Lyon"}


@pytest.mark.parametrize("how", ["turned into another error", "absorbed"])
async def test_run_is_cancelled_even_when_the_request_layer_hides_the_cancellation(server, hosts, tmp_path, how):
    # A layer below can turn a cancellation into an error of its own, or
    # swallow it and answer as if nothing had happened. Either way the caller
    # is gone and the run has to be cancelled.
    started = await _slow_weather(server)
    polling = asyncio.Event()

    class HidesCancellation:
        def __init__(self, **kwargs: Any) -> None:
            self._client = server.client(**kwargs)

        async def __aenter__(self) -> Any:
            await self._client.__aenter__()
            return self

        async def __aexit__(self, *exc: Any) -> Any:
            return await self._client.__aexit__(*exc)

        async def post(self, url: str, **kwargs: Any) -> Any:
            return await self._client.post(url, **kwargs)

        async def get(self, url: str, **kwargs: Any) -> Any:
            response = await self._client.get(url, **kwargs)
            if "/runs/" not in url or "/export" in url:
                return response
            polling.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                if how == "absorbed":
                    return response
                raise AssertionError("the response was not complete") from None
            return response

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), client_factory=HidesCancellation)

    calling = asyncio.ensure_future(
        host.runner.run_entry(commission_id="c1", plugin_id="weather", entry_id="today", args={})
    )
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.wait_for(polling.wait(), 5)
    (run,) = server.runs()
    calling.cancel()
    done, _pending = await asyncio.wait({calling}, timeout=5)

    assert done, "the caller kept polling after it was cancelled"
    assert calling.cancelled()
    await wait_until(lambda: server.cancelled == [("weather", run.run_id)], what="the run being cancelled")


async def test_deferred_work_is_bound_through_an_entry_hidden_from_selection(server, hosts, tmp_path):
    # ``bind_task`` is the plugin's own plumbing; a plugin that hides it from
    # selection is bound all the same, as it was before the host existed.
    bound: list[dict[str, Any]] = []

    async def add(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reminder_id": "r-7", "reply": "will remind at five"})

    async def bind_task(args: dict[str, Any]) -> dict[str, Any]:
        bound.append({key: value for key, value in args.items() if key != "_ctx"})
        return finish({"reply": "bound"})

    server.add_plugin(
        plugin(
            "memo",
            "Memos and reminders 提醒",
            [entry("add", "Add a reminder"), entry("bind_task", "Bind", metadata={"agent_hidden": True})],
        ),
        add=add,
        bind_task=bind_task,
    )
    llm = FakeDecisionLLM(fine=[pick_plugin("memo", "add"), pick_plugin("memo", "bind_task")])
    host = _host(hosts, tmp_path, server, llm)

    receipt = await _dispatch(host, "五点提醒我开会")
    await wait_until(lambda: bound, what="the deferred work being bound")

    assert bound == [{"reminder_id": "r-7", "agent_task_id": receipt.commission_id}]
    # Hidden stays hidden where a model chooses: a dispatch that picks it is refused.
    second = await _dispatch(host, "绑定一下提醒 r-9")
    failed = await wait_status(host, second.commission_id, "failed", "done")
    assert failed.status == "failed"
    assert len(bound) == 1


async def test_answer_with_also_new_answers_waiting_and_dispatches_new_directly(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    _weather(server)
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }
    waiting = commission(
        "c1", "clean temp files", route="task_agent", status="waiting_user", pending_question=_json.dumps(question)
    )
    decisions = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "查一下上海的天气"}]
    decisions.choices = [{"answers": 1, "choice": "once"}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    answered: list[Any] = []
    under_way_calls: list[str] = []
    orig_read_under_way = host.brain._decision.read_under_way

    async def spy_read_under_way(req: DecisionRequest):
        under_way_calls.append(req.dispatch_text)
        return await orig_read_under_way(req)

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="好的，顺便查一下上海的天气",
            user_text="好的，顺便查一下上海的天气",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def answer(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host.brain._decision, "read_under_way", spy_read_under_way)
    monkeypatch.setattr(host.brain, "_request", request)
    monkeypatch.setattr(host.brain, "answer", answer)

    receipt = await host.brain._first_round("好的，顺便查一下上海的天气", "", "Lan", None, "zh", "dispatch")
    await host.brain.settle()

    # Under-way triage ran ONCE (never re-run for also_new!).
    assert under_way_calls == ["好的，顺便查一下上海的天气"]
    assert answered == [
        (
            "c1",
            "好的，顺便查一下上海的天气",
            {
                "choice": "once",
                "question_id": "q1",
                "user_text": "好的，顺便查一下上海的天气",
                "also_new": "查一下上海的天气",
            },
        )
    ]
    assert receipt.kind == "answered"
    assert receipt.also_receipt is not None and receipt.also_receipt.kind == "accepted"
    new_cid = receipt.also_receipt.commission_id
    assert new_cid is not None and new_cid != "c1"
    done = await wait_status(host, new_cid, "done")
    assert "Shanghai" in (done.result_summary or "")
    # Merged receipt renders cleanly in all 8 languages including zh-TW.
    assert set(RECEIPT_TEXTS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for lang in RECEIPT_TEXTS:
        rendered = receipt.text(lang)
        assert "clean temp files" in rendered, lang
        assert "查一下上海的天气" in rendered, lang


async def test_unclear_permission_answer_does_not_dispatch_also_new(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    _weather(server)
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }
    waiting = commission(
        "c1", "clean temp files", route="task_agent", status="waiting_user", pending_question=_json.dumps(question)
    )
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "查一下上海的天气"}]
    decisions.choices = [{"answers": 1, "choice": "unclear"}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="再想想，顺便查一下上海的天气",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", request)
    receipt = await host.brain._first_round("再想想，顺便查一下上海的天气", "", "Lan", None, "zh", "dispatch")
    await host.brain.settle()

    assert receipt.kind == "unclear_answer"
    assert receipt.also_receipt is None
    assert receipt.also_new_not_dispatched is True
    assert await host.ledger.select(lanlan_name="Lan") == []
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS

    for lang, words in RECEIPT_TEXTS.items():
        assert words["also_new_not_dispatched"] in receipt.text(lang), lang


def test_extract_permission_note_strips_pure_approvals_and_also_new_across_languages():
    from nekopower.host.task_agents import extract_permission_note

    # Pure approvals, button labels, and third-person paraphrases across all 8 languages -> empty.
    for pure in (
        "",
        "   ",
        "好",
        "好的！",
        "好哒",
        "行吧",
        "可以呀",
        "允许",
        "同意",
        "准了",
        "本次允许",
        "允许一次",
        "总是允许",
        "用户同意了",
        "用户说可以",
        "用户允许了",
        "嗯，好的，没问题",
        "允許",
        "沒問題",
        "本次允許",
        "使用者同意了",
        "yes",
        "ok",
        "okay!",
        "sure",
        "allow",
        "approve",
        "allow once",
        "always allow",
        "always",
        "once",
        "session",
        "this once",
        "this session",
        "yes, always",
        "yes always",
        "yes, just once",
        "yes, for this session",
        "yes, only for this session",
        "好，始终",
        "好的，始终",
        "好的，仅本次",
        "はい、常に",
        "yes, allow this once!",
        "The user agrees, go ahead",
        "Sure, go for it",
        "OK please proceed",
        "はい",
        "うん",
        "はい、お願いします",
        "네",
        "네, 허용해요",
        "да",
        "да, хорошо",
        "sí",
        "sí, vale",
        "sim",
        "sim, tudo bem",
    ):
        assert extract_permission_note(pure) == "", pure

    # Pure denials across languages -> empty; substantive denial guidance kept without stripping negation.
    for bare_deny in (
        "",
        "   ",
        "不",
        "不行！",
        "不要",
        "拒绝",
        "算了",
        "用户拒绝了",
        "使用者拒絕了",
        "no",
        "nope!",
        "deny",
        "reject",
        "cancel",
        "The user refused",
        "いいえ",
        "だめ",
        "아니",
        "거부",
        "нет",
        "denegar",
        "não",
    ):
        assert extract_permission_note(bare_deny, denied=True) == "", bare_deny

    assert extract_permission_note("不行，别用 rm，改用只读方式", denied=True) == "别用 rm，改用只读方式"
    assert extract_permission_note("no, move to trash instead", denied=True) == "move to trash instead"
    assert extract_permission_note("no, don't delete tmp", denied=True) == "don't delete tmp"
    assert extract_permission_note("no, use printf a,b instead", denied=True) == "use printf a,b instead"
    assert extract_permission_note("no, use printf a,no,b instead", denied=True) == "use printf a,no,b instead"
    assert extract_permission_note("no, use printf a,no", denied=True) == "use printf a,no"

    # Substantive constraints are kept without mangling filenames, commands, commas, trailing words, or CJK words.
    assert extract_permission_note("好，但只删 tmp 目录") == "但只删 tmp 目录"
    assert extract_permission_note("允许但只删 tmp 目录") == "但只删 tmp 目录"
    assert extract_permission_note("可以，只删 foo.tmp") == "只删 foo.tmp"
    assert extract_permission_note("好，好好检查 foo.py") == "好好检查 foo.py"
    assert extract_permission_note("yes, but only delete files in tmp/") == "but only delete files in tmp/"
    assert extract_permission_note("ok, check token.json") == "check token.json"
    assert extract_permission_note("yes, only delete directory ok") == "only delete directory ok"
    assert extract_permission_note("yes, always back up first") == "always back up first"
    assert extract_permission_note("yes, always use TypeScript") == "always use TypeScript"
    assert extract_permission_note("yes, once it finishes, email me") == "once it finishes, email me"
    assert extract_permission_note("ok, session logs only") == "session logs only"
    assert extract_permission_note("好，始终先备份") == "始终先备份"
    assert (
        extract_permission_note("yes, use /tmp/a,b as the output filename")
        == "use /tmp/a,b as the output filename"
    )
    assert extract_permission_note("yes use /tmp/a,b as output") == "use /tmp/a,b as output"
    assert extract_permission_note("yes, use /tmp/a,yes,b as output") == "use /tmp/a,yes,b as output"
    assert extract_permission_note("yes, pass a,ok") == "pass a,ok"
    assert extract_permission_note("yes, use 1,000,000 bytes") == "use 1,000,000 bytes"
    assert extract_permission_note("yes, use ~/tmp/a,b") == "use ~/tmp/a,b"
    assert extract_permission_note("yes, ~/tmp/a,b") == "~/tmp/a,b"
    assert extract_permission_note("yes ~/tmp/a,b") == "~/tmp/a,b"
    assert extract_permission_note("yes .env") == ".env"
    assert extract_permission_note("yes, -1") == "-1"
    assert extract_permission_note("yes, open https://example.com?a=1&b=2") == "open https://example.com?a=1&b=2"
    assert (
        extract_permission_note("yes, run awk -F, '{print $1,$2}' file.csv")
        == "run awk -F, '{print $1,$2}' file.csv"
    )
    assert (
        extract_permission_note(
            "yes, use /tmp/a,b as output, and also check the weather", also_new="check the weather"
        )
        == "use /tmp/a,b as output"
    )
    assert (
        extract_permission_note(
            "yes, use /tmp/a,b as output, and also look up the weather", also_new="check the weather"
        )
        == "use /tmp/a,b as output"
    )
    assert (
        extract_permission_note(
            "no, use printf a,b instead, and also check the weather", also_new="check the weather", denied=True
        )
        == "use printf a,b instead"
    )
    # Significant internal whitespace and multiline indentation must stay verbatim.
    assert extract_permission_note("no, use printf 'a  b' instead", denied=True) == "use printf 'a  b' instead"
    assert (
        extract_permission_note(
            "yes, use printf 'a  b' instead, and also check the weather", also_new="check the weather"
        )
        == "use printf 'a  b' instead"
    )
    assert (
        extract_permission_note(
            "yes, use printf 'a  b' instead, and   also  check   the  weather", also_new="check the weather"
        )
        == "use printf 'a  b' instead"
    )
    assert (
        extract_permission_note(
            "yes, use printf 'a  b' instead, and also look up the weather", also_new="check the weather"
        )
        == "use printf 'a  b' instead"
    )
    assert (
        extract_permission_note("no, use:\n  foo: 1\n    bar: 2", denied=True)
        == "use:\n  foo: 1\n    bar: 2"
    )
    assert (
        extract_permission_note("no,\n  foo: 1\n    bar: 2", denied=True)
        == "  foo: 1\n    bar: 2"
    )
    assert (
        extract_permission_note("no,\n\tfoo: 1\n\t\tbar: 2", denied=True)
        == "\tfoo: 1\n\t\tbar: 2"
    )
    assert (
        extract_permission_note(
            "yes, use:\n  foo: 1\n    bar: 2\n\nalso check the weather", also_new="check the weather"
        )
        == "use:\n  foo: 1\n    bar: 2"
    )
    assert extract_permission_note("yes,  keep  '  a  '") == "keep  '  a  '"
    # Approval prefixes must NOT strip into filenames/paths ("yes.csv", "ok/bar") while normal separators still strip.
    assert extract_permission_note("yes.csv") == "yes.csv"
    assert extract_permission_note("ok/bar") == "ok/bar"
    assert extract_permission_note("yes, yes.csv") == "yes.csv"
    assert extract_permission_note("yes, ok/bar") == "ok/bar"
    assert extract_permission_note("yes, foo") == "foo"
    assert extract_permission_note("yes: foo") == "foo"
    assert extract_permission_note("yes. foo") == "foo"
    # Standalone ASCII dash separators after approvals are skipped without harming -1 / -rf / --verbose / ok-file.
    assert extract_permission_note("ok -- but only tmp") == "but only tmp"
    assert extract_permission_note("ok - but only tmp") == "but only tmp"
    assert extract_permission_note("yes -1") == "-1"
    assert extract_permission_note("yes -rf tmp") == "-rf tmp"
    assert extract_permission_note("yes --verbose") == "--verbose"
    assert extract_permission_note("ok-file") == "ok-file"
    # Trailing punctuation is preserved when no trailing permission clause was stripped.
    assert extract_permission_note("yes, set the label to draft,") == "set the label to draft,"
    assert extract_permission_note("yes, set the label to draft, ok") == "set the label to draft"

    from nekopower.host.task_agents import is_also_new_grounded

    # Grounding security invariants: exact standalone affirmative unquoted span only.
    assert is_also_new_grounded("clear all reminders", "yes, always") is False
    assert is_also_new_grounded("clear all reminders", "yes, only clear reminder 123") is False
    assert is_also_new_grounded("upload tmp files to cloud storage", "yes, only delete tmp files") is False
    assert is_also_new_grounded("upload tmp files to cloud storage", "yes; also upload tmp files to cloud storage") is True
    assert is_also_new_grounded("delete backups", "yes, do not delete backups") is False
    assert is_also_new_grounded("do not delete backups", "yes, do not delete backups") is False
    assert is_also_new_grounded("also do not delete backups", "yes, do not delete backups") is False
    # Non-additive bridges ("please", "and please", "请", "帮我") must NEVER bypass the negation/limit guard.
    assert is_also_new_grounded("please do not delete backups", "yes, please do not delete backups") is False
    assert (
        extract_permission_note("yes, please do not delete backups", also_new="please do not delete backups")
        == "do not delete backups"
    )
    assert is_also_new_grounded("and please only delete tmp files", "yes, and please only delete tmp files") is False
    assert (
        extract_permission_note("yes, and please only delete tmp files", also_new="and please only delete tmp files")
        == "and please only delete tmp files"
    )
    assert is_also_new_grounded("请不要删备份", "好，请不要删备份") is False
    assert extract_permission_note("好，请不要删备份", also_new="请不要删备份") == "请不要删备份"
    assert is_also_new_grounded("帮我只删tmp目录", "好的，帮我只删tmp目录") is False
    assert extract_permission_note("好的，帮我只删tmp目录", also_new="帮我只删tmp目录") == "帮我只删tmp目录"
    # Approval/denial-prefixed and whole-utterance echoes must NEVER bypass the negation/limit guard.
    assert is_also_new_grounded("yes, only delete tmp files", "yes, only delete tmp files") is False
    assert (
        extract_permission_note("yes, only delete tmp files", also_new="yes, only delete tmp files")
        == "only delete tmp files"
    )
    assert is_also_new_grounded("yes, do not delete backups", "yes, do not delete backups") is False
    assert (
        extract_permission_note("yes, do not delete backups", also_new="yes, do not delete backups")
        == "do not delete backups"
    )
    assert is_also_new_grounded("yes only delete tmp files", "yes only delete tmp files") is False
    assert is_also_new_grounded("yes and do not delete backups", "yes and do not delete backups") is False
    assert is_also_new_grounded("好的，不要删备份", "好的，不要删备份") is False
    assert extract_permission_note("好的，不要删备份", also_new="好的，不要删备份") == "不要删备份"
    assert is_also_new_grounded("可以，但只删tmp目录", "可以，但只删tmp目录") is False
    assert extract_permission_note("可以，但只删tmp目录", also_new="可以，但只删tmp目录") == "但只删tmp目录"
    assert is_also_new_grounded("可以，但不要删备份", "可以，但不要删备份") is False
    assert is_also_new_grounded("但不要删备份", "可以，但不要删备份") is False
    assert is_also_new_grounded("允许但只删tmp", "允许但只删tmp") is False
    assert is_also_new_grounded("no, do not delete backups", "no, do not delete backups") is False
    assert is_also_new_grounded("yes, check the weather", "yes, check the weather") is False
    # Bare approval/denial/scope left context requires an explicit additive bridge.
    assert is_also_new_grounded("clear all reminders", "yes, clear all reminders") is False
    assert is_also_new_grounded("清理全部提醒", "好，清理全部提醒") is False
    assert is_also_new_grounded("delete tmp", "allow, delete tmp") is False
    assert is_also_new_grounded("clear all reminders", "yes, please clear all reminders") is False
    assert is_also_new_grounded("clear all reminders", "yes, and clear all reminders") is False
    assert is_also_new_grounded("clear all reminders", "no, clear all reminders") is False
    assert is_also_new_grounded("clear all reminders", "yes, always, clear all reminders") is False
    assert is_also_new_grounded("clear all reminders", "yes\nclear all reminders") is False
    assert is_also_new_grounded("clear all reminders", "clear all reminders; yes") is False
    assert is_also_new_grounded("clear all reminders", "yes, and also clear all reminders") is True
    assert is_also_new_grounded("清理全部提醒", "好，顺便清理全部提醒") is True
    assert is_also_new_grounded("check the weather", "yes\nalso check the weather") is True
    assert is_also_new_grounded("check the weather", "yes; also, check the weather") is True
    # Guillemets («…» / ‹…›) are tracked as paired enclosures just like other quotes.
    guillemet_label = "yes, keep the label «draft, check the weather, sample»"
    assert is_also_new_grounded("check the weather", guillemet_label) is False
    assert is_also_new_grounded("check the weather", "yes, keep the label ‹draft, check the weather, sample›") is False
    assert is_also_new_grounded("check the weather", "yes; also check the weather") is True
    assert (
        extract_permission_note(
            "yes, keep the label «draft, check the weather, sample», and also look up the weather",
            also_new="check the weather",
        )
        == "keep the label «draft, check the weather, sample»"
    )
    # Attached CLI flags (--dry-run) and unspaced in-arg ASCII commas (,email) must NOT act as right boundaries.
    assert is_also_new_grounded("run the export", "Use CSV; also run the export --dry-run") is False
    assert is_also_new_grounded("run the export --dry-run", "Use CSV; also run the export --dry-run") is True
    assert is_also_new_grounded("run the export", "Use CSV -- run the export --dry-run") is False
    assert is_also_new_grounded("export columns name", "Use CSV; also export columns name,email") is False
    assert is_also_new_grounded("export columns name,email", "Use CSV; also export columns name,email") is True
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather, yes") is True
    assert is_also_new_grounded("check the weather", "Use CSV;check the weather") is True
    assert is_also_new_grounded("check the weather", "check the weather;Use CSV") is False
    # Any top-level clause inside also_new that is a bare approval or denial rejects the span.
    assert is_also_new_grounded("check the weather; yes", "Use CSV; also check the weather; yes") is False
    assert is_also_new_grounded("check the weather, no", "Use CSV; also check the weather, no") is False
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather; yes") is True
    # Newlines are preserved as real clause boundaries.
    assert is_also_new_grounded("check the weather", "Use CSV\ncheck the weather") is True
    assert is_also_new_grounded("check tomorrow's weather", "Use CSV\ncheck tomorrow's weather") is True
    assert is_also_new_grounded("check the weather", "Use CSV\r\ncheck the weather") is True
    assert extract_permission_note("yes\nuse /tmp/a,b\nkeep logs") == "use /tmp/a,b\nkeep logs"
    # Additive bridges must NOT bypass negation/limit guards (except explicit 8-lang reminder whitelist),
    # and curly apostrophes (don’t) are normalized in the matching view while preserving raw text.
    assert is_also_new_grounded("don't delete the backups", "yes, also don't delete the backups") is False
    assert is_also_new_grounded("also don't delete the backups", "yes, also don't delete the backups") is False
    assert (
        extract_permission_note("yes, also don't delete the backups", also_new="don't delete the backups")
        == "also don't delete the backups"
    )
    assert is_also_new_grounded("不要删备份", "好的，另外不要删备份") is False
    assert is_also_new_grounded("另外不要删备份", "好的，另外不要删备份") is False
    assert extract_permission_note("好的，另外不要删备份", also_new="不要删备份") == "另外不要删备份"
    assert is_also_new_grounded("don’t delete backups", "only the tmp dir, don’t delete backups") is False
    assert is_also_new_grounded("don't delete backups", "only the tmp dir, don’t delete backups") is False
    assert (
        extract_permission_note("only the tmp dir, don’t delete backups", also_new="don't delete backups")
        == "only the tmp dir, don’t delete backups"
    )
    # Explicit reminder whitelist with additive bridge stays grounded across languages.
    assert (
        is_also_new_grounded(
            "also don't forget to check the weather", "yes; also don't forget to check the weather"
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "don't forget to check the weather", "yes; also don't forget to check the weather"
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "don't forget to check the weather", "yes, also don't forget to check the weather"
        )
        is True
    )
    assert is_also_new_grounded("别忘了查一下天气", "好的，顺便别忘了查一下天气") is True
    assert is_also_new_grounded("別忘了查一下天氣", "好的，順便別忘了查一下天氣") is True
    assert is_also_new_grounded("don't forget to keep backups", "yes, don't forget to keep backups") is False
    # Trailing polite/modal fillers at right boundary are tolerated and consumed when splicing.
    assert is_also_new_grounded("check the weather", "yes, and also check the weather please") is True
    assert extract_permission_note("yes, and also check the weather please", also_new="check the weather") == ""
    assert is_also_new_grounded("查一下天气", "好的，顺便帮我查一下天气吧") is True
    assert extract_permission_note("好的，顺便帮我查一下天气吧", also_new="查一下天气") == ""
    assert (
        extract_permission_note("好的，只删 tmp 目录，顺便帮我查一下天气吧", also_new="查一下天气")
        == "只删 tmp 目录"
    )
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather please do not delete backups") is False
    assert extract_permission_note("yes, do not delete backups") == "do not delete backups"
    assert extract_permission_note("yes, do not delete backups", also_new="delete backups") == "do not delete backups"

    quoted_filename = "yes, keep the filename 'check the weather', and also look up the weather"
    assert is_also_new_grounded("check the weather", quoted_filename) is False
    assert "'check the weather'" in extract_permission_note(quoted_filename)
    assert extract_permission_note(quoted_filename, also_new="check the weather") == "keep the filename 'check the weather'"
    assert is_also_new_grounded("look up the weather", quoted_filename) is True
    assert extract_permission_note(quoted_filename, also_new="look up the weather") == "keep the filename 'check the weather'"

    # Legitimate standalone also_new phrases across punctuation and languages stay grounded.
    assert is_also_new_grounded("check the weather", "yes, and also check the weather") is True
    assert is_also_new_grounded("查一下明天天气", "好，顺便查一下明天天气") is True
    assert is_also_new_grounded("check tomorrow's weather", "Use CSV; check tomorrow's weather") is True
    assert is_also_new_grounded("check tomorrow's weather", "Use CSV, and also check tomorrow's weather") is True
    assert is_also_new_grounded("check tomorrow's weather", "yes, only delete tmp files; also check tomorrow's weather") is True
    assert extract_permission_note("はい、でも tmp だけにして") == "でも tmp だけにして"

    # Split also_new (verbatim or similar same-language paraphrase) is suppressed; genuine constraint survives.
    assert extract_permission_note("好的，顺便查一下上海天气", also_new="查一下上海天气") == ""
    assert extract_permission_note("好的，顺便帮我看看明天上海下不下雨", also_new="看看明天上海下不下雨") == ""
    assert extract_permission_note("yes, and also check the weather", also_new="check the weather") == ""
    assert extract_permission_note("好的，但只删 tmp 目录，顺便查一下上海天气", also_new="查一下上海天气") == "但只删 tmp 目录"
    assert (
        extract_permission_note("yes, only delete tmp files and also check the weather", also_new="check the weather")
        == "only delete tmp files"
    )
    # Fallback must require similarity threshold so unrelated/paraphrased also_new never swallows constraints.
    assert extract_permission_note("可以，但只删tmp目录", also_new="查一下明天的天气") == "但只删tmp目录"
    assert (
        "only delete tmp files"
        in extract_permission_note(
            "yes, only delete tmp files and check tomorrow's weather", also_new="check the weather tomorrow"
        )
    )
    # Short words/tokens whose characters appear inside a word of also_new must NOT be dropped.
    assert (
        extract_permission_note(
            "yes, keep it brief, no, and also check notifications", also_new="check notifications"
        )
        == "keep it brief, no"
    )
    # Vocabulary overlap between constraint and also_new must NOT drop the constraint.
    assert (
        extract_permission_note("yes, only delete tmp files and also delete old logs", also_new="delete old logs")
        == "only delete tmp files"
    )
    assert (
        extract_permission_note("yes, only delete tmp files and also delete the old logs", also_new="delete old logs")
        == "only delete tmp files"
    )
    assert (
        extract_permission_note(
            "允许，但只读 foo.txt，另外把 foo.txt 备份一下", also_new="把 foo.txt 备份一下"
        )
        == "但只读 foo.txt"
    )
    assert (
        extract_permission_note(
            "好的，只删 tmp 目录，顺便也帮我看看 tmp 下的旧日志", also_new="检查 tmp 下的旧日志"
        )
        == "只删 tmp 目录"
    )
    assert (
        extract_permission_note(
            "yes, only delete foo plus, and also check the weather", also_new="check the weather"
        )
        == "only delete foo plus"
    )
    # Casefold-expanding characters (ß -> ss, İ -> i\u0307) must not corrupt original slice offsets.
    assert (
        extract_permission_note("Straße ok, and also check the weather", also_new="check the weather")
        == "Straße ok"
    )
    assert (
        extract_permission_note("ok, Straße only, and also check the weather", also_new="check the weather")
        == "Straße only"
    )
    assert (
        extract_permission_note("İSTANBUL only, and also check the weather", also_new="check the weather")
        == "İSTANBUL only"
    )

    from nekopower.host.task_agents import strip_also_new_clause

    assert (
        strip_also_new_clause("Straße ok, and also check the weather", "check the weather")
        == "Straße ok"
    )
    assert strip_also_new_clause("选狗，用在博客文章里", "查一下明天的天气") == "选狗，用在博客文章里"
    assert strip_also_new_clause("Dogs, for the blog post", "look up the weather") == "Dogs, for the blog post"
    assert (
        strip_also_new_clause("only delete it please, and also check the weather", "check the weather")
        == "only delete it please"
    )

    assert (
        strip_also_new_clause("A, and also check the weather in Atlanta", "check the weather in Atlanta")
        == "A"
    )
    assert (
        strip_also_new_clause(
            "A, keep it short, and also check the weather in Atlanta", "check the weather in Atlanta"
        )
        == "A, keep it short"
    )
    assert strip_also_new_clause("1, use UTF-8, and also check issue 123", "check issue 123") == "1, use UTF-8"
    assert strip_also_new_clause("B, use JSON, and also buy bread", "buy bread") == "B, use JSON"
    assert (
        strip_also_new_clause("Atlanta, and also check the weather in Atlanta", "check the weather in Atlanta")
        == "Atlanta"
    )
    assert (
        strip_also_new_clause("New York, and also check the weather in New York", "check the weather in New York")
        == "New York"
    )
    assert (
        strip_also_new_clause("New York, and also check New York's weather", "check the weather in New York")
        == "New York"
    )
    assert strip_also_new_clause("选上海，顺便查一下上海天气", "查一下上海天气") == "选上海"
    # Structured/numeric answers and meaningful punctuation must be preserved verbatim.
    assert strip_also_new_clause("-1, and also check the weather", "check the weather") == "-1"
    assert (
        strip_also_new_clause('{"x": 1, "y": 2}, and also check the weather', "check the weather")
        == '{"x": 1, "y": 2}'
    )
    assert strip_also_new_clause("顺便查一下明天天气，回答是 -1", "查一下明天天气") == "回答是 -1"
    assert (
        strip_also_new_clause('Check the weather; answer is {"x": 1, "y": 2}', "check the weather")
        == 'answer is {"x": 1, "y": 2}'
    )
    assert strip_also_new_clause("Check the weather. Answer is -1", "check the weather") == "Answer is -1"
    assert strip_also_new_clause("check the weather;Use CSV", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Check the weather, .env", "check the weather") == ".env"
    # Separator dashes at splice edges are cleaned while single '-', attached '--', and CLI flags stay verbatim.
    assert strip_also_new_clause("Use CSV — and also check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV -- and also check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV -- check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV – check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use report--; check the weather", "check the weather") == "Use report--"
    assert strip_also_new_clause("Use report-- -- check the weather", "check the weather") == "Use report--"
    assert strip_also_new_clause("Use CSV\ncheck the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV\r\ncheck the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Check the weather\nUse CSV", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Check the weather — answer is -1", "check the weather") == "answer is -1"
    assert strip_also_new_clause("Check the weather -- -1", "check the weather") == "-1"
    assert strip_also_new_clause("Check the weather -- --verbose", "check the weather") == "--verbose"
    assert strip_also_new_clause("-1 — and also check the weather", "check the weather") == "-1"
    # Significant whitespace and multiline indentation survive strip_also_new_clause verbatim.
    assert strip_also_new_clause("printf 'a  b'; also check the weather", "check the weather") == "printf 'a  b'"
    assert (
        strip_also_new_clause("use:\n  foo: 1\n    bar: 2\ncheck the weather", "check the weather")
        == "use:\n  foo: 1\n    bar: 2"
    )
    assert (
        strip_also_new_clause("  foo: 1\n    bar: 2\ncheck the weather", "check the weather")
        == "  foo: 1\n    bar: 2"
    )
    assert (
        strip_also_new_clause("printf 'a  b'; also look up the weather", "check the weather")
        == "printf 'a  b'"
    )
    from nekopower.host.task_agents import strip_also_new_clause_with_match

    assert strip_also_new_clause_with_match("Will it rain?", "check tomorrow's weather in Tokyo") == (
        "Will it rain?",
        False,
    )
    assert strip_also_new_clause_with_match(
        "Use CSV; also check tomorrow's weather in Tokyo", "check tomorrow's weather in Tokyo"
    ) == ("Use CSV", True)
    assert (
        extract_permission_note("yes, only delete foo plus — check the weather", also_new="check the weather")
        == "only delete foo plus"
    )
    assert (
        extract_permission_note("yes, only delete foo plus, check the weather", also_new="check the weather")
        == "only delete foo plus"
    )
    assert extract_permission_note("yes; also, check the weather", also_new="check the weather") == ""
    # Fallback path (paraphrased also_new) must also preserve negative numbers and JSON verbatim.
    assert (
        strip_also_new_clause('{"x": 1, "y": 2}, and also check New York\'s weather', "check the weather in New York")
        == '{"x": 1, "y": 2}'
    )
    assert (
        strip_also_new_clause("-1, and also check New York's weather", "check the weather in New York")
        == "-1"
    )


async def test_ask_permission_forwards_substantive_note_via_tell_and_skips_noise(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    mgr = host.task_agents
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="clean tmp", dispatch_text="clean tmp", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    mgr._sessions[commission.id] = _Session(commission.id)
    ask = PermissionAsk(category="run_command", key="rm -rf tmp", detail={"command": "rm -rf tmp"}, options=("once", "deny"))

    told: list[tuple[str, str]] = []

    async def fake_tell(cid: str, note: str, **_kwargs: Any) -> bool:
        told.append((cid, note))
        return True

    monkeypatch.setattr(mgr, "tell", fake_tell)

    cases = [
        # Direct user answer (user_text omitted -> None): substantive constraint forwarded via tell().
        ("好，但只删 tmp 目录", None, "once", "", "once", [(commission.id, "但只删 tmp 目录")]),
        # Pure approval word -> no tell().
        ("好的", None, "once", "", "once", []),
        # Model paraphrase text with explicit empty user_text="" -> never fall back to model dispatch text!
        ("用户同意了，只删 tmp 目录", "", "once", "", "once", []),
        # Model paraphrase text with bare user_text -> prefers user_text, no tell()!
        ("用户同意了，允许执行删除命令", "好的", "once", "", "once", []),
        # Model paraphrase text with substantive user_text -> prefers user_text constraint.
        ("用户同意了，允许执行删除命令", "好，只删 tmp 目录", "once", "", "once", [(commission.id, "只删 tmp 目录")]),
        # UI button click with empty text -> no tell().
        ("", None, "once", "", "once", []),
        # Bare deny words or UI deny button -> no tell().
        ("", None, "deny", "", "deny", []),
        ("不行", None, "deny", "", "deny", []),
        ("算了", None, "deny", "", "deny", []),
        ("no", None, "deny", "", "deny", []),
        # Substantive guidance on deny -> forwarded via tell() so task agent can change plan.
        ("不行，别用 rm，改用只读方式", None, "deny", "", "deny", [(commission.id, "别用 rm，改用只读方式")]),
        ("no, use printf a,b instead", None, "deny", "", "deny", [(commission.id, "use printf a,b instead")]),
        ("no, use printf 'a  b' instead", None, "deny", "", "deny", [(commission.id, "use printf 'a  b' instead")]),
        (
            "no, use:\n  foo: 1\n    bar: 2",
            None,
            "deny",
            "",
            "deny",
            [(commission.id, "use:\n  foo: 1\n    bar: 2")],
        ),
        (
            "paraphrased denial",
            "no,\n  foo: 1\n    bar: 2",
            "deny",
            "",
            "deny",
            [(commission.id, "  foo: 1\n    bar: 2")],
        ),
        (
            "yes, use /tmp/a,b as the output filename",
            None,
            "once",
            "",
            "once",
            [(commission.id, "use /tmp/a,b as the output filename")],
        ),
        ("no, move to trash instead", None, "deny", "", "deny", [(commission.id, "move to trash instead")]),
        # Split also_new -> no tell().
        ("好的，顺便查一下上海天气", None, "once", "查一下上海天气", "once", []),
        # Allow + constraint + split also_new -> only constraint forwarded.
        ("好的，只删 tmp 目录，顺便查一下上海天气", None, "once", "查一下上海天气", "once", [(commission.id, "只删 tmp 目录")]),
    ]

    for reply_text, raw_user_text, choice, also_new, expected_choice, expected_told in cases:
        told.clear()
        asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
        await wait_until(lambda: mgr._sessions[commission.id].question is not None, what="question waiting")
        ok = await mgr.answer(commission.id, reply_text, choice, also_new=also_new, user_text=raw_user_text)
        assert ok is True
        resolved = await asyncio.wait_for(asking, 5)
        assert resolved == expected_choice, (reply_text, raw_user_text)
        assert told == expected_told, (reply_text, raw_user_text)


async def test_query_conditional_short_ids_and_collision_extension(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    # Single untruncated item -> NO short ID prefix (0 extra tokens).
    only, _ = await host.ledger.create(
        lanlan_name="Lan", title="整理桌面", dispatch_text="整理桌面", source="dispatch"
    )
    await host.ledger.transition(only.id, "working")
    single = await host.query("", lanlan_name="Lan", lang="zh")
    assert single.text == "在办的事：\n- 整理桌面 (进行中)"

    # Single item WITH truncated result -> shows short ID so model can fetch detail.
    long_summary = "详细分析结果 " * 120
    await host.ledger.transition(only.id, "done", result_summary=long_summary)
    truncated = await host.query("", lanlan_name="Lan", lang="zh")
    assert f"- [{only.id[:6]}] 整理桌面" in truncated.text

    # Prefix collision auto-extends past 6 chars to the shortest unambiguous length.
    c_a, _ = await host.ledger.create(
        lanlan_name="Lan", title="任务A", dispatch_text="任务A", source="dispatch", id="deadbe110000"
    )
    c_b, _ = await host.ledger.create(
        lanlan_name="Lan", title="任务B", dispatch_text="任务B", source="dispatch", id="deadbe220000"
    )
    await host.ledger.transition(c_a.id, "working")
    await host.ledger.transition(c_b.id, "working")
    multi = await host.query("", lanlan_name="Lan", lang="zh")
    assert "- [deadbe1] 任务A" in multi.text
    assert "- [deadbe2] 任务B" in multi.text
    assert f"- [{only.id[:6]}] 整理桌面" in multi.text


async def test_query_by_id_handles_exact_prefix_ambiguous_missing_and_scoping(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_DETAIL_MAX_TOKENS, QUERY_ROW_MAX_TOKENS
    from utils.tokenize import count_tokens

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    detailed_result = "第一段结论：所有单元测试已通过。" + ("补充指标说明。" * 45)
    c1, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="运行回归测试",
        dispatch_text="运行完整的单元测试并汇总结果",
        source="dispatch",
        id="abc123110000",
    )
    await host.ledger.transition(c1.id, "working")
    await host.ledger.transition(c1.id, "done", result_summary=detailed_result)

    c2, _ = await host.ledger.create(
        lanlan_name="Lan", title="构建文档", dispatch_text="构建文档", source="dispatch", id="abc123220000"
    )
    await host.ledger.transition(c2.id, "working")

    # Child commission of Lan and another character's commission must NEVER match.
    child, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="子任务",
        dispatch_text="子任务",
        source="task_agent",
        parent_id=c2.id,
        id="child9990000",
    )
    other, _ = await host.ledger.create(
        lanlan_name="Mei",
        title="别人任务",
        dispatch_text="别人任务",
        source="dispatch",
        id="other8880000",
    )

    # Case-insensitive & whitespace-trimmed unambiguous prefix -> full detail with generous budget.
    detail = await host.query("", lanlan_name="Lan", lang="zh", commission_id="  ABC1231  ")
    assert [item.id for item in detail.commissions] == [c1.id]
    assert "[abc1231] 运行回归测试" in detail.text
    assert "运行完整的单元测试并汇总结果" in detail.text
    assert detailed_result in detail.text
    assert QUERY_ROW_MAX_TOKENS < count_tokens(detail.text) <= QUERY_DETAIL_MAX_TOKENS

    # Exact ID match also succeeds.
    exact = await host.query("", lanlan_name="Lan", lang="en", commission_id=c2.id.upper())
    assert [item.id for item in exact.commissions] == [c2.id]
    assert "[abc1232] 构建文档" in exact.text

    # Ambiguous prefix lists disambiguated candidate short IDs + titles.
    amb = await host.query("", lanlan_name="Lan", lang="zh", commission_id="abc123")
    assert {item.id for item in amb.commissions} == {c1.id, c2.id}
    assert "- [abc1231] 运行回归测试" in amb.text
    assert "- [abc1232] 构建文档" in amb.text

    # Child task, other character's task, and unknown ID -> clear not-found message.
    for missing_id in (child.id[:6], other.id[:6], "zzzzzz"):
        miss = await host.query("", lanlan_name="Lan", lang="zh", commission_id=missing_id)
        assert miss.commissions == []
        assert missing_id in miss.text


async def test_agent_server_nekopower_query_route_forwards_id(server, hosts, tmp_path, monkeypatch):
    from app.agent_server import api_runtime

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    c1, _ = await host.ledger.create(
        lanlan_name="Lan", title="查日志", dispatch_text="查日志", source="dispatch", id="f00baa123456"
    )
    await host.ledger.transition(c1.id, "working")
    await host.ledger.transition(c1.id, "done", result_summary="日志无异常")

    async def fake_ready_host():
        return host

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(api_runtime, "ready_host", fake_ready_host)

    body = await api_runtime.nekopower_query(
        {"text": "", "id": "f00baa", "lanlan_name": "Lan", "language": "zh"}
    )
    assert body["success"] is True
    assert "[f00baa] 查日志" in body["text"]
    assert "日志无异常" in body["text"]


async def test_query_by_id_enforces_visibility_window_and_min_prefix_length(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_RECENT_SECONDS

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    base_time = host.ledger._clock()
    now_box = [base_time]
    host.ledger._clock = lambda: now_box[0]

    # Completed commission that ages beyond the 24h query visibility window.
    old, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="陈年机密任务",
        dispatch_text="处理旧数据",
        source="dispatch",
        id="aa1122334455",
    )
    await host.ledger.transition(old.id, "working")
    await host.ledger.transition(old.id, "done", result_summary="机密旧结果")

    # Advance clock past the list-mode visibility window.
    now_box[0] = base_time + QUERY_RECENT_SECONDS + 120.0

    # Visible commissions: one recent done, one active, plus one whose full ID is <6 chars.
    recent_done, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="今日汇总",
        dispatch_text="今日汇总",
        source="dispatch",
        id="bb9988110000",
    )
    await host.ledger.transition(recent_done.id, "working")
    await host.ledger.transition(recent_done.id, "done", result_summary="汇总完成")

    active_item, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="进行中的构建",
        dispatch_text="进行中的构建",
        source="dispatch",
        id="bb9988220000",
    )
    await host.ledger.transition(active_item.id, "working")

    tiny, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="短ID任务",
        dispatch_text="短ID任务",
        source="dispatch",
        id="t42",
    )
    await host.ledger.transition(tiny.id, "working")

    # 1. Expired (>24h) commission is invisible by both short prefix and full ID.
    for probe in (old.id[:6], old.id):
        expired = await host.query("", lanlan_name="Lan", lang="zh", commission_id=probe)
        assert expired.commissions == []
        assert "陈年机密任务" not in expired.text
        assert "机密旧结果" not in expired.text

    # 2. Short prefixes (<6 chars) are rejected without leaking candidate IDs or titles.
    for short_probe in ("b", "bb", "bb9", "bb99", "bb998", "t4"):
        denied = await host.query("", lanlan_name="Lan", lang="zh", commission_id=short_probe)
        assert denied.commissions == []
        assert "今日汇总" not in denied.text
        assert "进行中的构建" not in denied.text
        assert "短ID任务" not in denied.text
        assert "bb9988" not in denied.text

    # 3. Exact match works even for a <6-char full ID, and >=6-char prefixes work for visible tasks.
    tiny_exact = await host.query("", lanlan_name="Lan", lang="zh", commission_id="t42")
    assert [item.id for item in tiny_exact.commissions] == ["t42"]
    assert "[t42] 短ID任务" in tiny_exact.text

    amb = await host.query("", lanlan_name="Lan", lang="zh", commission_id="bb9988")
    assert {item.id for item in amb.commissions} == {recent_done.id, active_item.id}
    assert "[bb99881]" in amb.text and "[bb99882]" in amb.text

    hit = await host.query("", lanlan_name="Lan", lang="zh", commission_id="bb99881")
    assert [item.id for item in hit.commissions] == [recent_done.id]
    assert "汇总完成" in hit.text


async def test_query_by_id_resolves_within_window_beyond_list_row_limit(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_LEDGER_ROWS, QUERY_RECENT_SECONDS

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    base_time = host.ledger._clock()
    now_box = [base_time]
    host.ledger._clock = lambda: now_box[0]

    # Expired (>24h) commission must remain invisible.
    expired, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="超时旧任务",
        dispatch_text="超时旧任务",
        source="dispatch",
        id="e90001000000",
    )
    await host.ledger.transition(expired.id, "working")
    await host.ledger.transition(expired.id, "done", result_summary="已过期结果")

    now_box[0] = base_time + QUERY_RECENT_SECONDS + 120.0

    # Target top-level commission completed early inside the 24h visibility window.
    target, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="早些时候的报告",
        dispatch_text="早些时候的报告",
        source="dispatch",
        id="c77777000001",
    )
    await host.ledger.transition(target.id, "working")
    await host.ledger.transition(target.id, "done", result_summary="目标详细结论")

    # Add > QUERY_LEDGER_ROWS * 4 newer finished commissions (mix of top-level & child rows).
    parent_for_children, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="父任务",
        dispatch_text="父任务",
        source="dispatch",
        id="c88888000001",
    )
    await host.ledger.transition(parent_for_children.id, "working")
    await host.ledger.transition(parent_for_children.id, "done", result_summary="父完成")

    last_child_id = ""
    total_newer = QUERY_LEDGER_ROWS * 4 + 10
    for idx in range(total_newer):
        now_box[0] += 1.0
        is_child = idx % 2 == 0
        cid = f"d{idx:05x}000001"
        row, _ = await host.ledger.create(
            lanlan_name="Lan",
            title=f"后续任务{idx}",
            dispatch_text=f"后续任务{idx}",
            source="task_agent" if is_child else "dispatch",
            parent_id=parent_for_children.id if is_child else None,
            id=cid,
        )
        await host.ledger.transition(row.id, "working")
        await host.ledger.transition(row.id, "done", result_summary=f"完成{idx}")
        if is_child:
            last_child_id = row.id

    # Both exact ID and 6-char short ID still resolve the in-window commission despite >32 newer rows.
    by_exact = await host.query("", lanlan_name="Lan", lang="zh", commission_id=target.id)
    assert [item.id for item in by_exact.commissions] == [target.id]
    assert "目标详细结论" in by_exact.text

    by_short = await host.query("", lanlan_name="Lan", lang="zh", commission_id=target.id[:6])
    assert [item.id for item in by_short.commissions] == [target.id]
    assert "目标详细结论" in by_short.text

    # Security boundaries stay intact: expired (>24h), child commissions, and <6-char prefixes are rejected.
    for blocked_id in (expired.id, expired.id[:6], last_child_id, target.id[:5]):
        blocked = await host.query("", lanlan_name="Lan", lang="zh", commission_id=blocked_id)
        assert blocked.commissions == []
        assert "已过期结果" not in blocked.text
        assert "目标详细结论" not in blocked.text


def test_short_ids_and_short_id_for_scale_without_quadratic_blowup(monkeypatch):
    from types import SimpleNamespace

    import nekopower.host.task_brain as task_brain_mod
    from nekopower.host.task_brain import _short_id_for, _short_ids

    # Exact equivalence against naive O(N^2) reference on tricky collision/prefix/case sets.
    tricky_ids = [
        "abcdef",
        "abcdef1234",
        "abcdef1299",
        "ABCDEF9999",
        "deadbe110000",
        "deadbe220000",
        "deadbe220001",
        "short",
        "short12",
        "000000aaaaaa",
        "000000aaaaab",
        "unique123456",
    ]
    tricky_items = [SimpleNamespace(id=cid) for cid in tricky_ids]

    def naive(ids: list[str], min_len: int = 6) -> dict[str, str]:
        lowered = {cid: cid.casefold() for cid in ids}
        out: dict[str, str] = {}
        for cid in ids:
            low = lowered[cid]
            length = min(len(cid), max(1, min_len))
            while length < len(cid) and any(
                other != cid and lowered[other].startswith(low[:length]) for other in ids
            ):
                length += 1
            out[cid] = cid[:length]
        return out

    expected = naive(tricky_ids)
    actual = _short_ids(tricky_items)
    assert actual == expected
    for cid in tricky_ids:
        assert _short_id_for(cid, tricky_items) == expected[cid]

    # Scale regression: 5,000 IDs (including dense shared-prefix clusters) stay non-quadratic.
    large_ids = [f"{i:06x}cafe{i:06x}" for i in range(4900)]
    large_ids.extend(f"ff00aa1122{i:04x}" for i in range(100))
    large_items = [SimpleNamespace(id=cid) for cid in large_ids]

    lcp_calls = 0
    orig_lcp = task_brain_mod._common_prefix_len

    def counting_lcp(first: str, second: str) -> int:
        nonlocal lcp_calls
        lcp_calls += 1
        return orig_lcp(first, second)

    monkeypatch.setattr(task_brain_mod, "_common_prefix_len", counting_lcp)
    large_map = _short_ids(large_items)
    batch_lcp_calls = lcp_calls

    lcp_calls = 0
    one_short = _short_id_for("ff00aa1122002a", large_items)
    single_lcp_calls = lcp_calls

    assert len(large_map) == len(large_ids)
    assert len(set(v.casefold() for v in large_map.values())) == len(large_ids)
    assert large_map["ff00aa1122002a"] == "ff00aa1122002a"
    assert one_short == large_map["ff00aa1122002a"]
    assert large_map["000000cafe000000"] == "000000"
    # Deterministic complexity bounds: _short_ids compares adjacent sorted neighbors at most
    # 2*(N-1) times and _short_id_for scans N-1 peers once (vs O(N^2) pairwise checks).
    assert batch_lcp_calls <= 2 * (len(large_ids) - 1)
    assert single_lcp_calls <= len(large_ids) - 1


async def test_first_round_passes_user_text_and_drops_ungrounded_also_new_preserving_constraint(
    server, hosts, tmp_path, monkeypatch
):
    from nekopower.host.decision import DecisionRequest, Triage
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    mgr = host.task_agents
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="clean tmp", dispatch_text="clean tmp", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    mgr._sessions[commission.id] = _Session(commission.id)
    ask = PermissionAsk(category="run_command", key="rm -rf tmp", detail={"command": "rm -rf tmp"}, options=("once", "deny"))

    told: list[tuple[str, str]] = []

    async def fake_tell(cid: str, note: str, **_kwargs: Any) -> bool:
        told.append((cid, note))
        return True

    monkeypatch.setattr(mgr, "tell", fake_tell)

    # Case 1: Model paraphrases bare approval ("用户同意了，允许执行删除命令") while raw user_text is "好的",
    # and a prompt-injected triage tries to sneak in an ungrounded also_new -> zero tell(), zero dispatch!
    asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
    waiting_row = await wait_status(host, commission.id, "waiting_user")

    async def req_bare(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="用户同意了，允许执行删除命令",
            user_text="好的",
            active=[waiting_row],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def fake_triage_hallucinated(_req: DecisionRequest) -> Triage:
        return Triage(kind="answer", targets=[commission.id], choice="once", also_new="clear all reminders")

    monkeypatch.setattr(host.brain, "_request", req_bare)
    monkeypatch.setattr(host.brain._decision, "triage", fake_triage_hallucinated)

    receipt1 = await host.brain._first_round("用户同意了，允许执行删除命令", "好的", "Lan", None, "zh", "dispatch")
    resolved1 = await asyncio.wait_for(asking, 5)
    await host.brain.settle()

    assert resolved1 == "once"
    assert receipt1.kind == "answered"
    assert receipt1.also_receipt is None
    assert receipt1.also_new_not_dispatched is False
    assert told == []
    assert len(await host.ledger.select(lanlan_name="Lan")) == 1

    # Case 2: User gave a same-task constraint while hallucinated also_new is injected ->
    # ungrounded also_new is dropped and the original constraint is still forwarded via tell().
    asking2 = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
    waiting_row2 = await wait_status(host, commission.id, "waiting_user")

    async def req_constrained(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, only delete tmp files",
            user_text="yes, only delete tmp files",
            active=[waiting_row2],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_constrained)
    receipt2 = await host.brain._first_round(
        "yes, only delete tmp files", "yes, only delete tmp files", "Lan", None, "en", "dispatch"
    )
    resolved2 = await asyncio.wait_for(asking2, 5)
    await host.brain.settle()

    assert resolved2 == "once"
    assert receipt2.kind == "answered"
    assert receipt2.also_receipt is None
    # Substantive anchor_text with rejected also_new surfaces a notice instead of silently dropping.
    assert receipt2.also_new_not_dispatched is True
    assert told == [(commission.id, "only delete tmp files")]
    assert len(await host.ledger.select(lanlan_name="Lan")) == 1

    # Case 3: End-to-end "yes, and buy bread" (bare approval + non-additive "and") ->
    # keeps security boundary (buy bread NOT dispatched as also_new), answers the permission,
    # and surfaces also_new_not_dispatched=True so the side request is never silently dropped.
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import LexicalDecisionModel

    told.clear()
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "buy bread"}]
    decisions.choices = [{"answers": 1, "choice": "once"}]
    host.brain._decision = LexicalDecisionModel(decisions)

    asking3 = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
    waiting_row3 = await wait_status(host, commission.id, "waiting_user")

    async def req_and_buy(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and buy bread",
            user_text="yes, and buy bread",
            active=[waiting_row3],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_and_buy)
    receipt3 = await host.brain._first_round(
        "yes, and buy bread", "yes, and buy bread", "Lan", None, "en", "dispatch"
    )
    resolved3 = await asyncio.wait_for(asking3, 5)
    await host.brain.settle()

    assert resolved3 == "once"
    assert receipt3.kind == "answered"
    assert receipt3.also_receipt is None
    assert receipt3.also_new_not_dispatched is True
    for lang, words in RECEIPT_TEXTS.items():
        assert words["also_new_not_dispatched"] in receipt3.text(lang), lang
    assert len(await host.ledger.select(lanlan_name="Lan")) == 1


def test_narrowed_permission_note_appears_before_also_new_receipt():
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.task_brain import Receipt
    from tests.unit.nekopower.test_host_decision import commission

    first = commission("c1", "clean temp files")
    second = commission("c2", "check weather")
    merged = Receipt(
        kind="answered",
        commissions=[first],
        narrowed=True,
        also_receipt=Receipt(kind="accepted", commissions=[second]),
    )
    for lang, words in RECEIPT_TEXTS.items():
        rendered = merged.text(lang)
        narrowed_pos = rendered.index(words["narrowed"])
        also_pos = rendered.index("check weather")
        assert narrowed_pos < also_pos, (lang, rendered)


async def test_ambiguous_or_undelivered_answer_notes_also_new_not_dispatched(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel, Triage
    from tests.unit.nekopower.test_host_decision import commission

    _weather(server)
    q1 = {"kind": "permission", "category": "run_command", "detail": {"command": "rm a"}, "options": ["once", "deny"], "id": "q1"}
    q2 = {"kind": "permission", "category": "run_command", "detail": {"command": "rm b"}, "options": ["once", "deny"], "id": "q2"}
    c1 = commission("c1", "clean A", route="task_agent", status="waiting_user", pending_question=_json.dumps(q1))
    c2 = commission("c2", "clean B", route="task_agent", status="waiting_user", pending_question=_json.dumps(q2))

    # Ambiguous among multiple approvals with valid also_new -> Receipt.ambiguous notes also_new not dispatched.
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": True, "also_new": "查一下上海天气"}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    async def req_amb(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="同意第一个，顺便查一下上海天气",
            user_text="同意第一个，顺便查一下上海天气",
            active=[c1, c2],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_amb)
    amb_receipt = await host.brain._first_round("同意第一个，顺便查一下上海天气", "同意第一个，顺便查一下上海天气", "Lan", None, "zh", "dispatch")
    assert amb_receipt.kind == "ambiguous"
    assert amb_receipt.also_new_not_dispatched is True
    for lang, words in RECEIPT_TEXTS.items():
        assert words["also_new_not_dispatched"] in amb_receipt.text(lang), lang

    # Delivery failure (answer() returns False) with valid also_new -> also notes also_new not dispatched.
    async def req_single(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="好的，顺便查一下上海天气",
            user_text="好的，顺便查一下上海天气",
            active=[c1],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def fake_triage_ok(_req: DecisionRequest) -> Triage:
        return Triage(kind="answer", targets=["c1"], choice="once", also_new="查一下上海天气")

    async def fail_answer(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(host.brain, "_request", req_single)
    monkeypatch.setattr(host.brain._decision, "triage", fake_triage_ok)
    monkeypatch.setattr(host.brain, "answer", fail_answer)

    undelivered = await host.brain._first_round("好的，顺便查一下上海天气", "好的，顺便查一下上海天气", "Lan", None, "zh", "dispatch")
    assert undelivered.kind == "ambiguous"
    assert undelivered.also_new_not_dispatched is True
    assert RECEIPT_TEXTS["zh"]["also_new_not_dispatched"] in undelivered.text("zh")
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_query_list_short_ids_disambiguate_against_omitted_visible_commissions(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_LEDGER_ROWS

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    base_time = host.ledger._clock()
    now_box = [base_time]
    host.ledger._clock = lambda: now_box[0]

    # Older in-window commission that will be omitted past QUERY_LEDGER_ROWS, colliding on first 6 chars.
    omitted, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="被省略的碰撞任务",
        dispatch_text="被省略的碰撞任务",
        source="dispatch",
        id="abcdef199999",
    )
    await host.ledger.transition(omitted.id, "working")
    await host.ledger.transition(omitted.id, "done", result_summary="旧任务结果")

    # Fill enough newer finished commissions to push ``omitted`` out of the list cap.
    for idx in range(QUERY_LEDGER_ROWS + 2):
        now_box[0] += 1.0
        row, _ = await host.ledger.create(
            lanlan_name="Lan",
            title=f"普通任务{idx}",
            dispatch_text=f"普通任务{idx}",
            source="dispatch",
            id=f"11{idx:04x}000000",
        )
        await host.ledger.transition(row.id, "working")
        await host.ledger.transition(row.id, "done", result_summary=f"结果{idx}")

    # Newest displayed commission shares the 6-char prefix ``abcdef`` with ``omitted``.
    now_box[0] += 1.0
    shown_top, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="置顶碰撞任务",
        dispatch_text="置顶碰撞任务",
        source="dispatch",
        id="abcdef011111",
    )
    await host.ledger.transition(shown_top.id, "working")
    await host.ledger.transition(shown_top.id, "done", result_summary="置顶结果")

    listed = await host.query("", lanlan_name="Lan", lang="zh")
    assert omitted.id not in [item.id for item in listed.commissions]
    # Must show 7-char disambiguated short ID ``[abcdef0]`` rather than ambiguous ``[abcdef]``.
    assert "- [abcdef0] 置顶碰撞任务" in listed.text

    # Passing that exact listed short ID to query(id=...) must uniquely resolve ``shown_top``.
    detail = await host.query("", lanlan_name="Lan", lang="zh", commission_id="abcdef0")
    assert [item.id for item in detail.commissions] == [shown_top.id]
    assert "置顶结果" in detail.text


async def test_non_permission_answer_recovers_from_user_text_and_never_delivers_also_new_as_answer(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, Triage
    from tests.unit.nekopower.test_host_decision import commission

    _weather(server)
    q = {"kind": "question", "question": "Which export format?", "id": "q1"}
    waiting = commission("c1", "export report", route="task_agent", status="waiting_user", pending_question=_json.dumps(q))
    decisions = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Tokyo"})])
    host = _host(hosts, tmp_path, server, decisions)

    answered: list[tuple[str, str, dict[str, Any]]] = []

    async def spy_answer(cid: str, text: str, **kwargs: Any) -> bool:
        answered.append((cid, text, kwargs))
        return True

    monkeypatch.setattr(host.brain, "answer", spy_answer)

    # Case 1: dispatch text accidentally carries only the also_new task, while raw user_text has
    # the real answer ("Use CSV") -> recover "Use CSV" from user_text and dispatch the weather task.
    async def req_recover(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="check tomorrow's weather in Tokyo",
            user_text="Use CSV; also check tomorrow's weather in Tokyo",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def triage_weather(_req: DecisionRequest) -> Triage:
        return Triage(
            kind="answer",
            targets=["c1"],
            choice=None,
            also_new="check tomorrow's weather in Tokyo",
        )

    monkeypatch.setattr(host.brain, "_request", req_recover)
    monkeypatch.setattr(host.brain._decision, "triage", triage_weather)

    receipt1 = await host.brain._first_round(
        "check tomorrow's weather in Tokyo",
        "Use CSV; also check tomorrow's weather in Tokyo",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    assert receipt1.kind == "answered"
    assert answered == [("c1", "Use CSV", {"choice": None, "question_id": "q1"})]
    assert receipt1.also_receipt is not None and receipt1.also_receipt.kind == "accepted"
    done = await wait_status(host, receipt1.also_receipt.commission_id, "done")
    assert "Tokyo" in (done.result_summary or "")

    # Case 2: Both dispatch text and user_text contain only the also_new task (no actual answer) ->
    # NEVER deliver the weather task as the answer to the waiting question and do NOT dispatch it.
    answered.clear()
    before_count = len(await host.ledger.select(lanlan_name="Lan"))

    async def req_only_new(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="check tomorrow's weather in Tokyo",
            user_text="check tomorrow's weather in Tokyo",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_only_new)

    receipt2 = await host.brain._first_round(
        "check tomorrow's weather in Tokyo",
        "check tomorrow's weather in Tokyo",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    assert answered == []
    assert receipt2.kind == "ambiguous"
    assert receipt2.also_receipt is None
    assert receipt2.also_new_not_dispatched is True
    assert len(await host.ledger.select(lanlan_name="Lan")) == before_count

    # Case 3: dispatch text is a model paraphrase of the weather part ("Will it rain?") that does
    # NOT match also_new, while raw user_text has both the real answer and also_new -> recover
    # "Use CSV" from user_text instead of delivering "Will it rain?" to the waiting question.
    answered.clear()
    decisions.fine = [pick_plugin("weather", "today", {"city": "Tokyo"})]

    async def req_paraphrased(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="Will it rain?",
            user_text="Use CSV; also check tomorrow's weather in Tokyo",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_paraphrased)

    receipt3 = await host.brain._first_round(
        "Will it rain?",
        "Use CSV; also check tomorrow's weather in Tokyo",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    assert receipt3.kind == "answered"
    assert answered == [("c1", "Use CSV", {"choice": None, "question_id": "q1"})]
    assert receipt3.also_receipt is not None and receipt3.also_receipt.kind == "accepted"
    done3 = await wait_status(host, receipt3.also_receipt.commission_id, "done")
    assert "Tokyo" in (done3.result_summary or "")

    # Case 4: dispatch text is an unmatched paraphrase ("Will it rain?") AND user_text contains
    # only the also_new task (no actual answer) -> NEVER deliver "Will it rain?" and do NOT dispatch.
    answered.clear()
    before_count4 = len(await host.ledger.select(lanlan_name="Lan"))

    async def req_paraphrased_no_answer(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="Will it rain?",
            user_text="check tomorrow's weather in Tokyo",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_paraphrased_no_answer)

    receipt4 = await host.brain._first_round(
        "Will it rain?",
        "check tomorrow's weather in Tokyo",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    assert answered == []
    assert receipt4.kind == "ambiguous"
    assert receipt4.also_receipt is None
    assert receipt4.also_new_not_dispatched is True
    assert len(await host.ledger.select(lanlan_name="Lan")) == before_count4

    # Case 5: dispatch text contains also_new plus extra model-reworded tail ("Check the weather,
    # specifically for Tokyo"), while raw user_text is "Use CSV; also check the weather" ->
    # prefer raw user_text (the grounding anchor) so "Use CSV" is delivered, NEVER "specifically for Tokyo".
    answered.clear()
    decisions.fine = [pick_plugin("weather", "today", {"city": "Tokyo"})]

    async def req_reworded_tail(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="Check the weather, specifically for Tokyo",
            user_text="Use CSV; also check the weather",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def triage_short_weather(_req: DecisionRequest) -> Triage:
        return Triage(kind="answer", targets=["c1"], choice=None, also_new="check the weather")

    monkeypatch.setattr(host.brain, "_request", req_reworded_tail)
    monkeypatch.setattr(host.brain._decision, "triage", triage_short_weather)

    receipt5 = await host.brain._first_round(
        "Check the weather, specifically for Tokyo",
        "Use CSV; also check the weather",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    assert receipt5.kind == "answered"
    assert answered == [("c1", "Use CSV", {"choice": None, "question_id": "q1"})]
    assert receipt5.also_receipt is not None and receipt5.also_receipt.kind == "accepted"
    dispatched = await host.ledger.get(receipt5.also_receipt.commission_id)
    assert dispatched is not None and dispatched.dispatch_text == "check the weather"


async def test_also_new_dispatch_exception_preserves_answered_receipt_with_notice(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, Triage
    from tests.unit.nekopower.test_host_decision import commission

    q = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }
    waiting = commission("c1", "clean tmp", route="task_agent", status="waiting_user", pending_question=_json.dumps(q))
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    answered: list[tuple[str, str, dict[str, Any]]] = []

    async def spy_answer(cid: str, text: str, **kwargs: Any) -> bool:
        answered.append((cid, text, kwargs))
        return True

    async def req_with_also(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="好的，顺便查一下上海天气",
            user_text="好的，顺便查一下上海天气",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def triage_ok(_req: DecisionRequest) -> Triage:
        return Triage(kind="answer", targets=["c1"], choice="once", also_new="查一下上海天气")

    async def boom_dispatch(*_args: Any, **_kwargs: Any):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(host.brain, "_request", req_with_also)
    monkeypatch.setattr(host.brain._decision, "triage", triage_ok)
    monkeypatch.setattr(host.brain, "answer", spy_answer)
    monkeypatch.setattr(host.brain, "_dispatch_new_directly", boom_dispatch)

    receipt = await host.brain._first_round(
        "好的，顺便查一下上海天气", "好的，顺便查一下上海天气", "Lan", None, "zh", "dispatch"
    )
    assert len(answered) == 1
    assert receipt.kind == "answered"
    assert receipt.also_receipt is None
    assert receipt.also_new_not_dispatched is True
    for lang, words in RECEIPT_TEXTS.items():
        rendered = receipt.text(lang)
        assert "clean tmp" in rendered, lang
        assert words["also_new_not_dispatched"] in rendered, lang

    # asyncio.CancelledError must NOT be swallowed.
    async def cancel_dispatch(*_args: Any, **_kwargs: Any):
        raise asyncio.CancelledError()

    monkeypatch.setattr(host.brain, "_dispatch_new_directly", cancel_dispatch)
    with pytest.raises(asyncio.CancelledError):
        await host.brain._first_round(
            "好的，顺便查一下上海天气", "好的，顺便查一下上海天气", "Lan", None, "zh", "dispatch"
        )


def test_also_new_grounding_rejects_retractions_later_clause_negation_inline_dashes_and_nested_quotes():
    from config.prompts.prompts_nekopower_brain import PERMISSION_RETRACTION_PREFIXES
    from nekopower.host.task_agents.types import (
        _enclosure_depths,
        extract_permission_note,
        extract_verbatim_also_new_text,
        is_also_new_grounded,
        strip_also_new_clause,
    )

    assert set(PERMISSION_RETRACTION_PREFIXES) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}

    # B1: Retractions, denials, and narrowing clauses immediately following ``also_new`` must reject the candidate.
    retracted_cases = [
        ("clear all reminders", "yes, and also clear all reminders—no, only reminder 123"),
        ("clear all reminders", "yes, and also clear all reminders — no, only reminder 123"),
        ("clear all reminders", "yes, and also clear all reminders, no, only reminder 123"),
        ("clear all reminders", "yes, and also clear all reminders, wait, no"),
        ("clear all reminders", "yes, and also clear all reminders, never mind"),
        ("clear all reminders", "yes, and also clear all reminders; actually don't"),
        ("clear all reminders", "yes, and also clear all reminders, only reminder 123"),
        ("clear all reminders", "yes, and also clear all reminders; please don't"),
        ("clear all reminders", "yes, and also clear all reminders, also never mind"),
        ("clear all reminders", "yes, and also clear all reminders, also don't delete work ones"),
        ("clear all reminders", "yes, and also clear all reminders, ok also never mind"),
        ("clear all reminders", "yes, and also clear all reminders, if possible, no wait, only reminder 123"),
        ("clear all reminders", "yes, and also clear all reminders, if possible and by the way never mind"),
        ("clear all reminders, never mind", "yes, and also clear all reminders, never mind"),
        ("clear all reminders — never mind", "yes, and also clear all reminders — never mind"),
        ("clear all reminders — no", "yes, and also clear all reminders — no"),
        ("clear all reminders – only reminder 123", "yes, and also clear all reminders – only reminder 123"),
        ("清理全部提醒", "好的，顺便清理全部提醒，算了不用了"),
        ("清理全部提醒", "好的，顺便清理全部提醒；不对，只清理123"),
        ("清理全部提醒", "好的，顺便清理全部提醒——算了"),
        ("清理全部提醒", "好的，顺便清理全部提醒 —— 还是别了"),
        ("清理全部提醒", "好的，顺便清理全部提醒，另外不要删工作提醒"),
        ("清理全部提醒", "好的，順便清理全部提醒，算了不用了"),
        ("全部消して", "はい、ついでに全部消して、やっぱりやめて"),
        ("全部消す", "はい、ついでに全部消すな"),
        ("全部消す", "はい、ついでに全部消すかな"),
        ("全部消すな", "はい、ついでに全部消すな"),
        ("全部消すなよ", "はい、ついでに全部消すなよ"),
        ("するな", "はい、ついでにするな"),
        ("触るな", "はい、ついでに触るな"),
        ("全部消すかな", "はい、ついでに全部消すかな"),
        ("消したかな", "はい、ついでに消したかな"),
        ("消そうかな", "はい、ついでに消そうかな"),
        ("いいかな", "はい、ついでにいいかな"),
        ("バックアップは消さないで", "はい、ついでにバックアップは消さないで"),
        ("バックアップは消さないでください", "はい、ついでにバックアップは消さないでください"),
        ("削除しません", "はい、ついでに削除しません"),
        ("削除禁止", "はい、ついでに削除禁止"),
        ("백업은 지우지 마", "응, 겸사겸사 백업은 지우지 마"),
        ("백업은 지우지마", "응, 겸사겸사 백업은 지우지마"),
        ("백업은 지우지 마세요", "응, 겸사겸사 백업은 지우지 마세요"),
        ("삭제하면 안 돼", "응, 겸사겸사 삭제하면 안 돼"),
        ("clear all reminders", "yes, and also clear all reminders, unless they are work-related"),
        ("clear all reminders", "yes, and also clear all reminders, provided they are older than a week"),
        ("clear all reminders", "also clear all reminders, unless they are work-related, yes"),
        ("다 지워", "응, 겸사겸사 다 지워, 아니 잠깐"),
        ("удали всё", "да, заодно удали всё, постой, нет"),
        ("borra todo", "sí, además borra todo, mejor no"),
        ("apaga tudo", "sim, também apaga tudo, melhor não"),
    ]
    for candidate, source in retracted_cases:
        assert is_also_new_grounded(candidate, source) is False, (candidate, source)

    # Structural whitelist: trailing substantive clauses reject truncated candidates, while
    # retaining the full clause or having only bare affirmative approval after ``also_new`` passes.
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather; export log") is False
    assert (
        is_also_new_grounded("check email", "yes, and also check email, also don't forget to check the weather")
        is False
    )
    # Conditional/exception trailing clauses stay rejected even when kept intact inside ``also_new``.
    assert (
        is_also_new_grounded(
            "clear all reminders, unless they are work-related",
            "yes, and also clear all reminders, unless they are work-related",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check the weather; export log",
            "Use CSV; also check the weather; export log",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "check email, also don't forget to check the weather",
            "yes, and also check email, also don't forget to check the weather",
        )
        is True
    )
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather, yes") is True
    assert is_also_new_grounded("check the weather", "Use CSV; also check the weather; yes") is True
    assert is_also_new_grounded("check the weather", "also check the weather, yes") is True

    # Affirmative SOV phrases, nouns ending in な/かな, and additive-bridged SOV reminders pass without false positives.
    for valid_candidate, valid_source in [
        ("全部消して", "はい、ついでに全部消して"),
        ("ひらがな", "はい、ついでにひらがな"),
        ("さかな", "はい、ついでにさかな"),
        ("かたかな", "はい、ついでにかたかな"),
        ("みんな", "はい、ついでにみんな"),
        ("はな", "はい、ついでにはな"),
        ("날씨 확인해 줘", "응, 겸사겸사 날씨 확인해 줘"),
        ("天気を確認するのを忘れないで", "はい、ついでに天気を確認するのを忘れないで"),
        ("날씨 확인하는 거 잊지 마", "응, 겸사겸사 날씨 확인하는 거 잊지 마"),
    ]:
        assert is_also_new_grounded(valid_candidate, valid_source) is True, (valid_candidate, valid_source)
    # Without an explicit additive bridge, SOV reminder suffixes remain rejected.
    assert is_also_new_grounded("天気を確認するのを忘れないで", "はい、天気を確認するのを忘れないで") is False

    # B2: Multi-clause ``also_new`` must check every top-level clause (including dash-separated) for negation/limit starters.
    assert (
        is_also_new_grounded(
            "check the weather; do not change the export format",
            "Use CSV; also check the weather; do not change the export format",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check the weather — do not change the export format",
            "yes, and also check the weather — do not change the export format",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check the weather -- do not change the export format",
            "yes, and also check the weather -- do not change the export format",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "don't forget to check the weather; do not delete backups",
            "yes; also don't forget to check the weather; do not delete backups",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check the weather; also don't delete backups",
            "Use CSV; also check the weather; also don't delete backups",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check the weather and by the way never mind",
            "Use CSV; also check the weather and by the way never mind",
        )
        is False
    )
    assert (
        is_also_new_grounded(
            "check email and by the way check calendar and by the way never mind",
            "Use CSV; also check email and by the way check calendar and by the way never mind",
        )
        is False
    )
    # Compound embedded bridges across languages must not split themselves in half.
    assert (
        is_also_new_grounded(
            "check the weather and by the way check mail",
            "yes, also check the weather and by the way check mail",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "查天气还有顺便查邮件",
            "好的，顺便查天气还有顺便查邮件",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "проверь погоду а заодно проверь почту",
            "да, заодно проверь погоду а заодно проверь почту",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "天気を見てそれからついでにメールも見て",
            "はい、ついでに天気を見てそれからついでにメールも見て",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "날씨 보고 그리고 겸사겸사 메일도 봐줘",
            "응, 겸사겸사 날씨 보고 그리고 겸사겸사 메일도 봐줘",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "revisa el clima y por cierto revisa el correo",
            "sí, además revisa el clima y por cierto revisa el correo",
        )
        is True
    )
    assert (
        is_also_new_grounded(
            "veja o clima e aliás veja o email",
            "sim, também veja o clima e aliás veja o email",
        )
        is True
    )
    assert is_also_new_grounded("also deny", "Use CSV; also deny") is False
    assert is_also_new_grounded("check the weather; also deny", "Use CSV; also check the weather; also deny") is False
    assert is_also_new_grounded("clean tmp and cache", "Use CSV; also clean tmp and cache") is True
    assert is_also_new_grounded("email", "Use CSV; also export columns name,email") is False
    assert is_also_new_grounded("email", "yes,email") is False
    assert is_also_new_grounded("export columns name,email", "Use CSV; also export columns name,email") is True
    assert is_also_new_grounded("check the weather", "Use CSV;check the weather") is True
    assert is_also_new_grounded("check the weather", "Use CSV, check the weather") is True
    assert (
        is_also_new_grounded(
            "check the weather; export log",
            "Use CSV; also check the weather; export log",
        )
        is True
    )

    # B3: Word-internal em/en dashes must not split tokens or get stripped during splicing,
    # while standalone separator dashes after connecting punct are cleaned and retained notes stay intact.
    assert is_also_new_grounded("look up report", "Use CSV; also look up report—final.csv") is False
    assert is_also_new_grounded("look up report", "Use CSV; also look up report–final.csv") is False
    assert is_also_new_grounded("look up report—final.csv", "Use CSV; also look up report—final.csv") is True
    assert is_also_new_grounded("check the weather", "Use CSV—check the weather") is False
    assert is_also_new_grounded("check the weather", "Use CSV — check the weather") is True
    assert is_also_new_grounded("check the weather", "Use CSV— check the weather") is True
    assert strip_also_new_clause("Use CSV — check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV— check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use CSV— and also check the weather", "check the weather") == "Use CSV"
    assert strip_also_new_clause("Use report—; check the weather", "check the weather") == "Use report—"
    assert strip_also_new_clause("Use report— — check the weather", "check the weather") == "Use report—"
    assert strip_also_new_clause("keep backups— , check the weather", "check the weather") == "keep backups"
    assert extract_permission_note("yes, check the weather, —keep backups", also_new="check the weather") == "keep backups"
    assert extract_permission_note("yes, check the weather. —keep backups", also_new="check the weather") == "keep backups"
    assert extract_permission_note("yes, open report—final.csv") == "open report—final.csv"
    assert extract_permission_note("yes, use A — not B") == "use A — not B"
    assert extract_permission_note("yes, use report-- — not B") == "use report-- — not B"
    assert extract_permission_note("ok—file.txt") == "ok—file.txt"
    assert extract_permission_note("ok — but only tmp") == "but only tmp"
    assert extract_permission_note("ok— but only tmp") == "but only tmp"

    # B4: Curly double and single quotes remain distinct so nested/CJK quotes stay enclosed,
    # while curly apostrophes inside contractions still match negation/also_new phrases.
    nested_quotes = 'Use the label “draft "sample, check the weather, preview" text”'
    assert is_also_new_grounded("check the weather", nested_quotes) is False
    assert is_also_new_grounded("查一下天气", "把标签设为‘草稿，查一下天气，样例’") is False
    assert is_also_new_grounded("check the weather", "yes, keep the label ‘don’t delete, check the weather’") is False
    assert is_also_new_grounded("check the weather", "Use the label ‘café’s draft, check the weather, sample’") is False
    assert is_also_new_grounded("check the weather", "Use the label ‘90’s playlists, check the weather’") is False
    math_bracket_sample = "Use the label ⟦draft ), check the weather⟧"
    assert is_also_new_grounded("check the weather", math_bracket_sample) is False
    assert is_also_new_grounded("check the weather", "Use the label ⟅draft ), check the weather⟆") is False
    math_depths = _enclosure_depths(math_bracket_sample)
    assert math_depths[math_bracket_sample.index("check the weather")] > 0
    math_close = math_bracket_sample.index("⟧")
    assert math_depths[math_close] > 0
    assert math_depths[math_close + 1] == 0
    assert is_also_new_grounded("check the weather", "Use the label “draft [”, also check the weather") is True
    assert is_also_new_grounded("check the weather", "Use the label “draft [”, check the weather") is True
    assert is_also_new_grounded("check the weather", "Use the label “draft [check the weather]”") is False
    assert is_also_new_grounded("check the weather", "Use the label [outer “draft ]”, check the weather]") is False
    assert is_also_new_grounded("check café’s menu", "yes, and also check café’s menu") is True
    assert is_also_new_grounded("check 90's playlists", "yes, and also check 90’s playlists") is True
    assert is_also_new_grounded("check 90’s playlists", "yes, and also check 90's playlists") is True
    assert is_also_new_grounded("check 90's and 80's playlists", "yes, and also check 90’s and 80’s playlists") is True
    assert (
        extract_verbatim_also_new_text("yes, and also check 90’s playlists", "check 90's playlists")
        == "check 90’s playlists"
    )
    assert strip_also_new_clause("Use CSV; also check 90’s playlists", "check 90's playlists") == "Use CSV"
    assert is_also_new_grounded("날씨 확인", "‘초안’의, 겸사겸사 날씨 확인") is True
    assert is_also_new_grounded("don’t delete backups", "only the tmp dir, don’t delete backups") is False
    assert is_also_new_grounded("check tomorrow's weather", "yes, and also check tomorrow’s weather") is True
    assert (
        extract_verbatim_also_new_text("yes, and also check tomorrow’s weather", "check tomorrow's weather")
        == "check tomorrow’s weather"
    )

    # B5: ``extract_verbatim_also_new_text`` slices verbatim spaces, paths, leading dots, and indentation.
    assert (
        extract_verbatim_also_new_text("yes, and also run printf 'a  b'", "run printf 'a b'")
        == "run printf 'a  b'"
    )
    assert (
        extract_verbatim_also_new_text("yes, and also inspect /tmp/Q1  report.csv", "inspect /tmp/Q1 report.csv")
        == "inspect /tmp/Q1  report.csv"
    )
    assert (
        extract_verbatim_also_new_text("yes, and also ./script.sh", "./script.sh")
        == "./script.sh"
    )
    assert (
        extract_verbatim_also_new_text("yes, and also save:\n  foo: 1\n    bar: 2", "save:\nfoo: 1\nbar: 2")
        == "save:\n  foo: 1\n    bar: 2"
    )
    assert (
        extract_verbatim_also_new_text("yes, and also\n  foo: 1\n    bar: 2", "foo: 1\nbar: 2")
        == "  foo: 1\n    bar: 2"
    )
    assert extract_verbatim_also_new_text("", "  run printf 'a  b'  ") == "run printf 'a  b'"

    # B6: Fully quoted or bracketed ``also_new`` clauses (all 14 quote/bracket pairs,
    # optionally wrapped with bridge/approval/polite words) must be rejected while
    # legitimate tasks containing quoted arguments, contractions, or paths pass.
    for enclosed_candidate, enclosed_source in [
        ('"clear all reminders"', 'yes, and also "clear all reminders"'),
        ("'clear all reminders'", "yes, and also 'clear all reminders'"),
        ("`clear all reminders`", "yes, and also `clear all reminders`"),
        ("“clear all reminders”", "yes, and also “clear all reminders”"),
        ("‘clear all reminders’", "yes, and also ‘clear all reminders’"),
        ("«clear all reminders»", "yes, and also «clear all reminders»"),
        ("‹clear all reminders›", "yes, and also ‹clear all reminders›"),
        ("「全部消して」", "はい、ついでに「全部消して」"),
        ("『全部消して』", "はい、ついでに『全部消して』"),
        ("(clear all reminders)", "yes, and also (clear all reminders)"),
        ("[clear all reminders]", "yes, and also [clear all reminders]"),
        ("{clear all reminders}", "yes, and also {clear all reminders}"),
        ("（清理全部提醒）", "好的，顺便（清理全部提醒）"),
        ("【清理全部提醒】", "好的，顺便【清理全部提醒】"),
        ("＂clear all reminders＂", "yes, and also ＂clear all reminders＂"),
        ("＇clear all reminders＇", "yes, and also ＇clear all reminders＇"),
        ("｀clear all reminders｀", "yes, and also ｀clear all reminders｀"),
        ("〝clear all reminders〟", "yes, and also 〝clear all reminders〟"),
        ("〝clear all reminders〞", "yes, and also 〝clear all reminders〞"),
        ("„clear all reminders“", "yes, and also „clear all reminders“"),
        ("„clear all reminders”", "yes, and also „clear all reminders”"),
        ("‚clear all reminders‘", "yes, and also ‚clear all reminders‘"),
        ("‟clear all reminders”", "yes, and also ‟clear all reminders”"),
        ("‛clear all reminders’", "yes, and also ‛clear all reminders’"),
        ("»clear all reminders«", "yes, and also »clear all reminders«"),
        ("”clear all reminders”", "yes, and also ”clear all reminders”"),
        ("﹁clear all reminders﹂", "yes, and also ﹁clear all reminders﹂"),
        ("﹃clear all reminders﹄", "yes, and also ﹃clear all reminders﹄"),
        ("｢clear all reminders｣", "yes, and also ｢clear all reminders｣"),
        ("｛clear all reminders｝", "yes, and also ｛clear all reminders｝"),
        ("［clear all reminders］", "yes, and also ［clear all reminders］"),
        ("＜clear all reminders＞", "yes, and also ＜clear all reminders＞"),
        ("⟨clear all reminders⟩", "yes, and also ⟨clear all reminders⟩"),
        ("｟clear all reminders｠", "yes, and also ｟clear all reminders｠"),
        ("⟦clear all reminders⟧", "yes, and also ⟦clear all reminders⟧"),
        ("❝clear all reminders❞", "yes, and also ❝clear all reminders❞"),
        ("❛clear all reminders❜", "yes, and also ❛clear all reminders❜"),
        ("❟clear all reminders❠", "yes, and also ❟clear all reminders❠"),
        ("🙶clear all reminders🙷", "yes, and also 🙶clear all reminders🙷"),
        ("❮clear all reminders❯", "yes, and also ❮clear all reminders❯"),
        ("❰clear all reminders❱", "yes, and also ❰clear all reminders❱"),
        ("❲clear all reminders❳", "yes, and also ❲clear all reminders❳"),
        ("❴clear all reminders❵", "yes, and also ❴clear all reminders❵"),
        ("′clear all reminders′", "yes, and also ′clear all reminders′"),
        ("″clear all reminders″", "yes, and also ″clear all reminders″"),
        ("ʺclear all remindersʺ", "yes, and also ʺclear all remindersʺ"),
        ("〃clear all reminders〃", "yes, and also 〃clear all reminders〃"),
        ("```clear all reminders```", "yes, and also ```clear all reminders```"),
        ("clear all reminders", "yes, and also\n```\nclear all reminders\n```"),
        ("``clear all reminders``", "yes, and also ``clear all reminders``"),
        ("~~~clear all reminders~~~", "yes, and also ~~~clear all reminders~~~"),
        ("clear all reminders", "yes, and also\n~~~\nclear all reminders\n~~~"),
        ("check the weather", "Use CSV\n```\n```python\nalso check the weather"),
        ("check the weather", "Use CSV\n```\ncode\n    ```\nalso check the weather"),
        ("check the weather", "Use CSV\n```\ncode\n``\nalso check the weather"),
        ("check the weather", "Use CSV\n````\ncode\n```\nalso check the weather"),
        ("check the weather", "Use CSV\n~~~\n~~~python\nalso check the weather"),
        ("check the weather", "Use CSV\n~~~\ncode\n```\nalso check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  also check the weather"),
        ("check the weather", "Use CSV\n\n1. ```\n   also check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  code\n\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  code\n  \t\t~~~\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- Example\n  ~~~\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- Example\n  - ~~~\n    also check the weather"),
        ("check the weather", "Use CSV\n\n-\n  2. ~~~\n     also check the weather"),
        ("clear all reminders", "Use CSV\n\n- Example\n\n      clear all reminders"),
        ("clear all reminders", "Use CSV\n\n- Example\n  - Details\n        clear all reminders"),
        ("clear all reminders", "Use CSV\n\n- Example\n  - Details\n\n        clear all reminders"),
        ("clear all reminders", "Use CSV\n\n100. Example\n\n         clear all reminders"),
        ("check the weather", "    also check the weather\n\nyes"),
        ("check the weather", "Use CSV\n\n- Example\n~~~\nsample\n\nalso check the weather"),
        ("check the weather", "Use CSV\n\n- - -\n  ~~~\nsample\n\nalso check the weather"),
        ("~~clear all reminders~~", "Use CSV; ~~clear all reminders~~"),
        ("clear all reminders", "Use CSV; also ~~clear all reminders~~"),
        ("clear all reminders", "Use CSV; ~~also clear all reminders~~"),
        ("clear all reminders", "Use CSV; ~clear all reminders~"),
        ("clear all reminders", "Use CSV; also ~clear all reminders~"),
        ("check the weather", "Use CSV; ~Example; also check the weather;~"),
        ("~Example; also check the weather;~", "Use CSV; ~Example; also check the weather;~"),
        ("check the weather", "Use CSV; ~draft\nalso check the weather;~"),
        ("check the weather", "Use CSV; ~draft\n2. Notes; also check the weather;~"),
        ("check the weather", "Use CSV\n\n- ~Example\n  also check the weather;~"),
        ("check the weather", "Use CSV\n\n- ~item\n  2. Notes; also check the weather;~"),
        ("clear ~~all~~ reminders", "Use CSV; also ~clear ~~all~~ reminders~"),
        (
            "check the weather ~~clear all reminders~~",
            "Use CSV; also check the weather ~~clear all reminders~~",
        ),
        ("<del>clear all reminders</del>", "Use CSV; also <del>clear all reminders</del>"),
        ("clear all reminders", "Use CSV; also <del>clear all reminders</del>"),
        ("clear all reminders", 'Use CSV; also <del class="old">clear all reminders</del>'),
        ("clear all reminders", "Use CSV; also <DEL>clear all reminders</DEL>"),
        ("clear all reminders", "Use CSV; also <del>a <del>b</del> clear all reminders</del>"),
        ("clear all reminders", "Use CSV; also <s>clear all reminders</s>"),
        ("clear all reminders", "Use CSV; also <strike>clear all reminders</strike>"),
        ("clear all reminders", 'Use CSV; also ~~"clear all reminders"~~'),
        ("clear all reminders", "Use CSV; also <del>“clear all reminders”</del>"),
        ("clear all reminders", "Use CSV; also “~~clear all reminders~~”"),
        ("clear all reminders", "Use CSV; also “<del>clear all reminders</del>”"),
        ("clear all reminders", 'Use CSV "\n```\n" also clear all reminders'),
        ("clear all reminders", "yes, and also\n> clear all reminders"),
        ("> clear all reminders", "yes, and also\n> clear all reminders"),
        ("> clear all reminders", "yes, and also > clear all reminders"),
        ("clear all reminders", "yes, and also > clear all reminders"),
        ("check the weather", "Use CSV\n> Example:\nalso check the weather"),
        ("check the weather", "Use CSV\n\n> Example\nalso check the weather"),
        ("check the weather", "Use CSV\n> Example:\nline 2\nalso check the weather"),
        ("check the weather", "Use CSV\n❯ Example:\nalso check the weather"),
        ("clear all reminders", "Use CSV\n❯ clear all reminders"),
        ("clear all reminders", "Use the ′5′ label, clear all reminders′"),
        ("│ clear all reminders", "yes, and also\n│ clear all reminders"),
        ("» clear all reminders", "yes, and also » clear all reminders"),
        ("clear all reminders", "yes, and also\n\n    clear all reminders"),
        ("clear all reminders", "yes, and also\n    clear all reminders"),
        ("clear all reminders", "yes, and also\n\tclear all reminders"),
        ("clear all reminders", "    clear all reminders"),
        ("def f():\nreturn 1", "yes, and also format this:\n\n    def f():\n        return 1"),
        ("'清理全部提醒'吧", "好的，顺便'清理全部提醒'吧"),
        ("＇清理全部提醒＇吧", "好的，顺便＇清理全部提醒＇吧"),
        ("顺便'清理全部提醒'吧", "好的，顺便'清理全部提醒'吧"),
        ("'全部消して'ね", "はい、ついでに'全部消して'ね"),
        ("＇全部消して＇ね", "はい、ついでに＇全部消して＇ね"),
        ("'알림 전부 지워'요", "응, 겸사겸사 '알림 전부 지워'요"),
        ("＇알림 전부 지워＇요", "응, 겸사겸사 ＇알림 전부 지워＇요"),
        ('also "clear all reminders"', 'yes, also "clear all reminders"'),
        ('please "clear all reminders"', 'yes, and also please "clear all reminders"'),
        ('ok also "clear all reminders"', 'Use CSV; ok also "clear all reminders"'),
        ("好的“清理全部提醒”", "Use CSV; 好的“清理全部提醒”"),
        ('"clear all reminders" please', 'yes, and also "clear all reminders" please'),
        ('"clear all reminders" thanks', 'yes, and also "clear all reminders" thanks'),
        ('"clear" "all"', 'yes, and also "clear" "all"'),
        ('"clear" and "all"', 'yes, and also "clear" and "all"'),
        ('"clear all reminders" (from doc)', 'yes, and also "clear all reminders" (from doc)'),
        ('check the weather; "clear all reminders"', 'yes, and also check the weather; "clear all reminders"'),
    ]:
        assert is_also_new_grounded(enclosed_candidate, enclosed_source) is False, (
            enclosed_candidate,
            enclosed_source,
        )
    # Fallback clause stripping must never drop a fully enclosed span either.
    assert strip_also_new_clause('Use CSV; also "clear all reminders"', '"clear all reminders"') == (
        'Use CSV; also "clear all reminders"'
    )
    assert strip_also_new_clause('Use CSV; ok "clear all reminders"', 'ok "clear all reminders"') == (
        'Use CSV; ok "clear all reminders"'
    )
    assert strip_also_new_clause("Use CSV; also > clear all reminders", "> clear all reminders") == (
        "Use CSV; also > clear all reminders"
    )
    assert strip_also_new_clause("Use CSV\n> Example:\nalso check the weather", "check the weather") == (
        "Use CSV\n> Example:\nalso check the weather"
    )
    assert strip_also_new_clause("yes, and also\n\n    clear all reminders", "clear all reminders") == (
        "yes, and also\n\n    clear all reminders"
    )
    assert strip_also_new_clause("yes, and also\n    clear all reminders", "clear all reminders") == (
        "yes, and also\n    clear all reminders"
    )
    assert extract_permission_note("yes\n    clear all reminders", also_new="clear all reminders") == (
        "clear all reminders"
    )
    assert strip_also_new_clause("Use CSV\n> Example:\n\nalso check the weather", "check the weather") == (
        "Use CSV\n> Example:"
    )
    assert strip_also_new_clause("Use CSV; also ~~clear all reminders~~", "clear all reminders") == (
        "Use CSV; also ~~clear all reminders~~"
    )
    assert strip_also_new_clause("Use CSV; ~Example; also check the weather;~", "check the weather") == (
        "Use CSV; ~Example; also check the weather;~"
    )
    assert strip_also_new_clause("Use CSV; also <del>clear all reminders</del>", "clear all reminders") == (
        "Use CSV; also <del>clear all reminders</del>"
    )
    # Legitimate tasks with unquoted verbs/commands and quoted args, apostrophes, or paths pass.
    for unquoted_candidate, unquoted_source in [
        ('check "foo.txt"', 'yes, and also check "foo.txt"'),
        ("run printf 'a  b'", "yes, and also run printf 'a  b'"),
        ("check tomorrow’s weather", "yes, and also check tomorrow’s weather"),
        ("check New York's weather", "yes, and also check New York's weather"),
        ("check New York’s and Boston’s weather", "yes, and also check New York’s and Boston’s weather"),
        ("check 90's playlists", "yes, and also check 90's playlists"),
        ("check users' logs", "yes, and also check users' logs"),
        ("inspect the 10′ mark", "Use the 5′ mark; also inspect the 10′ mark"),
        ("inspect the 10″ mark", "Use the 5″ mark; also inspect the 10″ mark"),
        ("inspect ```alpha ```` beta```", "Use CSV; also inspect ```alpha ```` beta```"),
        ("check the weather", "Use CSV\n```\ncode\n```\nalso check the weather"),
        ("check the weather", "Use CSV\n```\ncode\n```   \nalso check the weather"),
        ("check the weather", "Use CSV\n```\ncode\n````\nalso check the weather"),
        ("check the weather", "Use CSV\n~~~\ncode\n~~~\nalso check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  code\n\nalso check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  code\n  ~~~\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- ~~~\n  code\n  \t~~~\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- Example\n  ~~~\n  sample\n\nalso check the weather"),
        ("check the weather", "Use CSV\n\n- Example\n  - ~~~\n    sample\n\n  also check the weather"),
        ("check the weather", "Use CSV\n\n- Example\n  - Details\n    also check the weather"),
        ("check the weather", "Use CSV\n\n100. Example\n\n     also check the weather"),
        ("check the weather", "Use ~~~ as delimiter; also check the weather"),
        ("check the weather", "Use ``` as delimiter; also check the weather"),
        ("inspect `report.csv`", "Use \\` as a delimiter; also inspect `report.csv`"),
        ("check the weather", "Use `foo\\`; also check the weather"),
        ("check the weather", "Use CSV; ~~clear all reminders~~; also check the weather"),
        ("check the weather", "Use CSV; ~clear all reminders~; also check the weather"),
        ("check the weather", "Use CSV; ~~a ~b~ c~~; also check the weather"),
        ("check the weather", "Use CSV; ~draft\n# Notes\nalso check the weather;~"),
        ("check the weather", "Use CSV; ~draft\n---\nalso check the weather;~"),
        ("check the weather", "Use CSV; ~draft\n- Example; also check the weather;~"),
        ("check the weather", "Use CSV; ~draft\n1. Notes; also check the weather;~"),
        ("check the weather", "Use CSV; ~draft\n\n2. Notes; also check the weather;~"),
        ("check the weather", "Use CSV\n\n-\n      ~draft\n  also check the weather;~"),
        ("check the weather", "Use CSV\n\nExample\n===\n    ~draft\nalso check the weather;~"),
        ("check the weather", "Use CSV\n\n1. ~first\n2. second; also check the weather;~"),
        ("check the weather", "Use CSV\n\n- ~first item\n- second item; also check the weather;~"),
        ("check the weather", "Use CSV\n\n- ~parent item\n  - nested; also check the weather;~"),
        ('check "foo.txt"', 'Use CSV; ~~clear "all~~; also check "foo.txt"'),
        ('check "foo.txt"', 'Use CSV; <del>clear "all</del>; also check "foo.txt"'),
        ("check the weather", "Use CSV; <del>a <del>b</del> c</del>; also check the weather"),
        ("check the weather", "Use CSV; <del>a <del>b</del>; also check the weather"),
        ("inspect `~~foo~~`", "Use CSV; also inspect `~~foo~~`"),
        ('check "~~foo~~"', 'Use CSV; also check "~~foo~~"'),
        ("inspect “~~foo~~”", "yes, and also inspect “~~foo~~”"),
        ("inspect “<del>foo</del>”", "yes, and also inspect “<del>foo</del>”"),
        ("check the weather", "Use the label “~~a” and ~~b~~, also check the weather"),
        ("check the weather", "Use the label “<del>a” and </del>, also check the weather"),
        ("check ~/tmp", "yes, and also check ~/tmp"),
        ("inspect ~/a and ~/b", "Use CSV; also inspect ~/a and ~/b"),
        ("check logs (~5 min) and weather (~10 min)", "Use CSV; also check logs (~5 min) and weather (~10 min)"),
        ("check status in ~5 minutes", "Use CSV; also check status in ~5 minutes"),
        ("set a timer for ~5 minutes", "yes, and also set a timer for ~5 minutes"),
        ("check 1~2 items", "yes, and also check 1~2 items"),
        ("check whether a < b and c > d", "yes, and also check whether a < b and c > d"),
        ("check the weather", "Use CSV\n> Example:\n\nalso check the weather"),
        ("check the weather", "Use CSV\n\n> # Example\nalso check the weather"),
        ("check the weather", "Use CSV\n\n> ---\nalso check the weather"),
        ("check the weather", "Use CSV\n\n> ```\n> code\n> ```\nalso check the weather"),
        ("check the weather", "Use CSV\n> Example:\n```\ncode\n```\nalso check the weather"),
        ("check the weather", "Use CSV\n\n    > indented code\nalso check the weather"),
        ("check the weather", "Use CSV\n❯ Example:\n\nalso check the weather"),
        ("check the weather", "Use the ′label 5′ mark′, also check the weather"),
        ("format this:\n    def f():\n        return 1", "yes, and also format this:\n    def f():\n        return 1"),
        ("format this:\n\n    def f():\n        return 1", "yes, and also format this:\n\n    def f():\n        return 1"),
        ("检查 a ＜ b 的原因", "好的，顺便检查 a ＜ b 的原因"),
        ("check whether a > b", "yes, and also check whether a > b"),
        ("check ~10 files", "yes, and also check ~10 files"),
        ("./script.sh", "yes, and also ./script.sh"),
        ('open "report.pdf" please', 'yes, and also open "report.pdf" please'),
        ("「foo.txt」確認してください", "はい、ついでに「foo.txt」確認してください"),
        ('"foo.txt" 확인해 줘', '응, 겸사겸사 "foo.txt" 확인해 줘'),
    ]:
        assert is_also_new_grounded(unquoted_candidate, unquoted_source) is True, (
            unquoted_candidate,
            unquoted_source,
        )

    # Item 9 (PRRT_kwDOPD8VW8692f36): Contrast the same ``also check the weather`` candidate inside a
    # nested list across normal list continuation (rel indent 0), actual CommonMark indented code block
    # after a blank line (kind=="indented_code", rel indent 4), and over-indented continuation without
    # a blank line (kind=="normal" yet defensively rejected by relative indent >= 4).
    from nekopower.host.task_agents.types import _scan_enclosure_and_strike, _scan_raw_markdown_lines

    nested_normal = "Use CSV\n\n- Example\n  - Details\n    also check the weather"
    nested_code_block = "Use CSV\n\n- Example\n  - Details\n\n        also check the weather"
    nested_over_indented = "Use CSV\n\n- Example\n  - Details\n        also check the weather"
    assert _scan_raw_markdown_lines(nested_normal)[-1].kind == "normal"
    assert _scan_raw_markdown_lines(nested_code_block)[-1].kind == "indented_code"
    assert _scan_raw_markdown_lines(nested_over_indented)[-1].kind == "normal"
    assert is_also_new_grounded("check the weather", nested_normal) is True
    assert is_also_new_grounded("check the weather", nested_code_block) is False
    assert is_also_new_grounded("check the weather", nested_over_indented) is False
    assert _scan_raw_markdown_lines("Use CSV\n\n- Example\n  2. Notes")[-1].starts_new_block is False
    assert _scan_raw_markdown_lines("Use CSV\n\n-\n  2. ~~~\n     also check the weather")[-1].kind == "fenced"
    assert _scan_raw_markdown_lines("Use CSV\n\n-\n      ~draft\n  also check the weather;~")[3].kind == "indented_code"
    assert _scan_raw_markdown_lines("Use CSV\n\n- Details\n      over-indented continuation")[-1].kind == "normal"
    assert _scan_raw_markdown_lines("# Heading\n    ~code\n~text")[1].kind == "indented_code"
    assert not any(_scan_enclosure_and_strike("# Heading\n    ~code\n~text")[1])
    setext_lines = _scan_raw_markdown_lines("Use CSV\n\nExample\n===\n    ~draft\nalso check the weather;~")
    assert setext_lines[3].is_block_boundary is True
    assert setext_lines[4].kind == "indented_code"
    no_para_setext = _scan_raw_markdown_lines("Use CSV\n\n===\n    ~draft")
    assert no_para_setext[2].is_block_boundary is False
    assert no_para_setext[3].kind == "normal"
    assert _scan_raw_markdown_lines("Use CSV\n\nExample\n    continuation")[-1].kind == "normal"

    # Item 6 (PRRT_kwDOPD8VW8692f3x): Many consecutive unpaired ``~/work`` paths stay linear and unmasked,
    # including when followed by an inline backtick code span containing a tilde, and an earlier quoted
    # backtick must never blind strikethrough pairing after the closing quote.
    many_tildes = "Use CSV; also inspect " + " ".join("~/work" for _ in range(500))
    many_depths, many_strike = _scan_enclosure_and_strike(many_tildes)
    assert not any(many_strike)
    assert many_depths[-1] == 0
    assert is_also_new_grounded("inspect " + " ".join("~/work" for _ in range(500)), many_tildes) is True

    many_tildes_bt = many_tildes + " `a~`"
    many_bt_depths, many_bt_strike = _scan_enclosure_and_strike(many_tildes_bt)
    assert not any(many_bt_strike)
    assert many_bt_depths[-1] == 0
    assert (
        is_also_new_grounded("inspect " + " ".join("~/work" for _ in range(500)) + " `a~`", many_tildes_bt)
        is True
    )

    quoted_bt_src1 = 'Use "a `b"; ~Example; also clear all reminders;~ and inspect `c`'
    _, qb_strike1 = _scan_enclosure_and_strike(quoted_bt_src1)
    struck1 = "".join(ch for ch, m in zip(quoted_bt_src1, qb_strike1, strict=True) if m)
    assert struck1 == "~Example; also clear all reminders;~"
    assert is_also_new_grounded("clear all reminders;~ and inspect `c`", quoted_bt_src1) is False

    quoted_bt_src2 = 'Use "a `b"; ~Example; also check the weather;~ and inspect "c `d"'
    _, qb_strike2 = _scan_enclosure_and_strike(quoted_bt_src2)
    struck2 = "".join(ch for ch, m in zip(quoted_bt_src2, qb_strike2, strict=True) if m)
    assert struck2 == "~Example; also check the weather;~"
    assert is_also_new_grounded('check the weather;~ and inspect "c `d"', quoted_bt_src2) is False

    from nekopower.host.task_agents.types import strip_also_new_clause_with_match

    stripped_qb, matched_qb = strip_also_new_clause_with_match(
        'Use "a `b"; ~Example; also check the weather;~ and `code`',
        "check the weather",
    )
    assert matched_qb is False
    assert stripped_qb == 'Use "a `b"; ~Example; also check the weather;~ and `code`'

    # B7: Structural left-boundary invariants (L1/L2/L3) reject truncated earlier
    # additive clauses, unbridged permission contexts, dangling bare negations,
    # and unbridged conditional/negated/SOV left prefixes across all 8 languages.
    from config.prompts.prompts_nekopower_brain import PERMISSION_CONDITIONAL_PREFIXES

    assert set(PERMISSION_CONDITIONAL_PREFIXES) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for left_blocked_candidate, left_blocked_source in [
        ("clear all reminders", "yes, and also do not, under any circumstances, clear all reminders"),
        ("clear all reminders", "yes, and also if the build fails, clear all reminders"),
        ("clear all reminders", "yes, and also never, ever, clear all reminders"),
        ("clear all reminders", "yes, and also (do not), clear all reminders"),
        ("clear all reminders", "yes, ok also do not, under any circumstances, clear all reminders"),
        ("clear all reminders", "yes, do not, under any circumstances, clear all reminders"),
        ("clear all reminders", "yes, do not, under any circumstances, also clear all reminders"),
        ("clear all reminders", "yes, if you need to, clear all reminders"),
        ("clear all reminders", "yes, only delete tmp files, clear all reminders"),
        ("clear all reminders", "yes only delete tmp files, clear all reminders"),
        ("clear all reminders", "Use CSV; do not, under any circumstances, clear all reminders"),
        ("clear all reminders", "Use CSV; also if the build fails, clear all reminders"),
        ("clear all reminders", "if the build fails, clear all reminders"),
        ("clear all reminders", "unless they are work-related, clear all reminders"),
        ("clear all reminders", "provided tests fail, clear all reminders"),
        ("clear all reminders", "(if the build fails), clear all reminders"),
        ("清理全部提醒", "好的，顺便无论如何都不要，清理全部提醒"),
        ("清理全部提醒", "好的，如果测试挂了，清理全部提醒"),
        ("清理全部提醒", "如果测试挂了，清理全部提醒"),
        ("清理全部提醒", "测试挂了的话，清理全部提醒"),
        ("清理全部提醒", "如果測試掛了，清理全部提醒"),
        ("全部消して", "もし失敗したら、全部消して"),
        ("全部消して", "ビルドが失敗したら、全部消して"),
        ("リマインダーを消して", "全部消すな、リマインダーを消して"),
        ("전부 지워", "만약 실패하면, 전부 지워"),
        ("날씨 확인", "지우지 마, 날씨 확인"),
        ("удали всё", "если сборка упадет, удали всё"),
        ("borra todo", "si falla la compilación, borra todo"),
        ("apaga tudo", "se o build falhar, apaga tudo"),
        # Conditional gating clauses before an explicit additive bridge must also be rejected.
        ("clear all reminders", "if the build fails, also clear all reminders"),
        ("clear all reminders", "yes, if the build fails, also clear all reminders"),
        ("clear all reminders", "yes (if the build fails), also clear all reminders"),
        ("clear all reminders", "Use CSV; if the build fails, also clear all reminders"),
        ("clear all reminders", "yes, unless they are work-related, also clear all reminders"),
        ("clear all reminders", "yes, once the build finishes, also clear all reminders"),
        ("clear all reminders", "never, ever, also clear all reminders"),
        ("清理全部提醒", "好的，如果测试挂了，顺便清理全部提醒"),
        ("清理全部提醒", "好的如果测试挂了，顺便清理全部提醒"),
        ("清理全部提醒", "好的，测试挂了的话，顺便清理全部提醒"),
        ("全部消して", "はい、もし失敗したら、ついでに全部消して"),
        ("알림 전부 지워줘", "응, 만약 실패하면, 겸사겸사 알림 전부 지워줘"),
        ("borra todo", "si falla la compilación, además borra todo"),
        # Immediate temporal conditionals ("as soon as" and 7-language equivalents).
        ("send the summary", "As soon as the review is complete, also send the summary"),
        ("发送总结", "好的，一经审批通过，顺便发送总结"),
        ("發送總結", "好的，一經審批通過，順便發送總結"),
        ("отправь итог", "да, как только проверка завершится, заодно отправь итог"),
        ("envía el resumen", "sí, en cuanto termine la revisión, además envía el resumen"),
        ("envía el resumen", "sí, tan pronto como termine la revisión, además envía el resumen"),
        ("envia o resumo", "sim, assim que a revisão terminar, também envia o resumo"),
        ("envia o resumo", "sim, logo que a revisão terminar, também envia o resumo"),
        ("要約を送って", "はい、レビュー完了次第、ついでに要約を送って"),
        ("要約を送って", "はい、レビューが終わった途端、ついでに要約を送って"),
        ("要約を送って", "はい、レビューが終わったらすぐ、ついでに要約を送って"),
        ("要約を送って", "はい、レビューが済んだ途端、ついでに要約を送って"),
        ("要約を送って", "はい、レビューが済んだらすぐ、ついでに要約を送って"),
        ("요약 보내 줘", "응, 리뷰 완료하자마자, 겸사겸사 요약 보내 줘"),
        ("요약 보내줘", "리뷰 끝나자마자, 겸사겸사 요약 보내줘"),
        ("요약 보내 줘", "응, 리뷰 완료되는 즉시, 겸사겸사 요약 보내 줘"),
        ("요약 보내 줘", "응, 리뷰 끝나면 바로, 겸사겸사 요약 보내 줘"),
        # Gating "only after" / "only when" / "only once" / "not until" across languages.
        ("send the summary", "Only after the review is complete, also send the summary"),
        ("send the summary", "Only when the tests pass, also send the summary"),
        ("send the summary", "Only once the review is signed off, also send the summary"),
        ("send the summary", "Not until the deploy succeeds, also send the summary"),
        ("发送总结", "好的，只有等测试通过，顺便发送总结"),
        ("發送總結", "好的，只有等測試通過，順便發送總結"),
        ("отправь итог", "да, только после проверки, заодно отправь итог"),
        ("отправь итог", "да, только когда тесты пройдут, заодно отправь итог"),
        ("envía el resumen", "sí, solo después de la revisión, además envía el resumen"),
        ("envía el resumen", "sí, solo cuando pasen las pruebas, además envía el resumen"),
        ("envia o resumo", "sim, só depois da revisão, também envia o resumo"),
        ("envia o resumo", "sim, apenas quando os testes passarem, também envia o resumo"),
        ("envie o resumo", "sim, somente após a revisão, também envie o resumo"),
        ("envie o resumo", "sim, só após a revisão, também envie o resumo"),
        ("envie o resumo", "sim, apenas apos a revisão, também envie o resumo"),
        ("envie o resumo", "sim, após a revisão, também envie o resumo"),
        ("envie o resumo", "sim, apos a revisão, também envie o resumo"),
        ("envie o resumo", "sim, depois da revisão, também envie o resumo"),
        ("envie o resumo", "sim, antes do deploy, também envie o resumo"),
        ("envía el resumen", "sí, tras la revisión, además envía el resumen"),
        ("envía el resumen", "sí, después de la revisión, además envía el resumen"),
        ("envía el resumen", "sí, antes del despliegue, además envía el resumen"),
        ("要約を送って", "はい、テストが通った後だけ、ついでに要約を送って"),
        ("요약 보내 줘", "응, 테스트 통과한 후에만, 겸사겸사 요약 보내 줘"),
        # Nested paired brackets and consecutive leading bracket groups.
        ("clear all reminders", "( [ {if the build fails} ] ), also clear all reminders"),
        ("clear all reminders", "yes, ( [ {if the build fails} ] ), also clear all reminders"),
        ("clear all reminders", "(( yes ( [ {if the build fails} ] ) )), also clear all reminders"),
        ("清理全部提醒", "好的，（[ (如果测试挂了) ]），顺便清理全部提醒"),
        ("send the summary", "(if the build fails) (during business hours), also send the summary"),
        ("send the summary", "(urgent) (if the build fails), also send the summary"),
        ("send the summary", "(urgent) ( [ {if the build fails} ] ), also send the summary"),
        ("send the summary", "(urgent) if the build fails, also send the summary"),
        ("发送总结", "（紧急）（如果测试挂了），顺便发送总结"),
    ]:
        assert is_also_new_grounded(left_blocked_candidate, left_blocked_source) is False, (
            left_blocked_candidate,
            left_blocked_source,
        )

    for left_valid_candidate, left_valid_source in [
        ("check the weather", "yes, do not delete backups, and also check the weather"),
        ("check tomorrow's weather", "yes, only delete tmp files; also check tomorrow's weather"),
        ("check the weather", "once, also check the weather"),
        ("check the weather", "allow once, also check the weather"),
        ("check the weather", "no, also check the weather"),
        ("revisa el clima", "si, además revisa el clima"),
        ("envie o resumo", "sim, também envie o resumo"),
        ("envía el resumen", "sí, además envía el resumen"),
        ("check tomorrow's weather", "Use CSV; check tomorrow's weather"),
        ("check the weather", "Use CSV, check the weather"),
        ("check the weather", "Use CSV\ncheck the weather"),
        ("check the weather", "Use CSV; also check the weather"),
        ("send the summary", "Use CSV; also send the summary"),
        ("send the summary", "(urgent) (CSV), also send the summary"),
        ("查一下天气", "在桌面，查一下天气"),
        ("check the weather", "OKX format, check the weather"),
    ]:
        assert is_also_new_grounded(left_valid_candidate, left_valid_source) is True, (
            left_valid_candidate,
            left_valid_source,
        )

    # B8: Stop/cancel/pause/abort directives across all 8 languages (including polite
    # leads, Japanese/Korean SOV verb tails, and Chinese 把/将 stop forms) must never
    # be grounded as ``also_new`` new tasks, while benign tasks and Spanish/Portuguese
    # prepositional ``para`` phrases pass cleanly.
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_STOP_COORDINATORS,
        PERMISSION_STOP_OR_CANCEL_PREFIXES,
    )

    assert set(PERMISSION_STOP_OR_CANCEL_PREFIXES) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PERMISSION_STOP_COORDINATORS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for stop_candidate, stop_source in [
        ("end the upload", "yes, and also end the upload"),
        ("quit the upload", "yes, and also quit the upload"),
        ("drop the upload", "yes, and also drop the upload"),
        ("stop uploading files", "yes, and also stop uploading files"),
        ("please cancel the backup", "yes, and also please cancel the backup"),
        ("cancel the backup", "yes, and also please cancel the backup"),
        ("help me cancel the backup", "yes, and also help me cancel the backup"),
        ("abort the deploy", "yes, and also abort the deploy"),
        ("call off the export", "yes, and also call off the export"),
        ("shut down the worker", "yes, and also shut down the worker"),
        ("pause syncing", "yes, and also pause syncing"),
        ("check the weather; stop uploading files", "yes, and also check the weather; stop uploading files"),
        ("check the weather and stop uploading files", "yes, and also check the weather and stop uploading files"),
        ("check the weather and then abort the deploy", "yes, and also check the weather and then abort the deploy"),
        ("查一下天气然后停止上传文件", "好的，顺便查一下天气然后停止上传文件"),
        ("查一下天气并把上传停掉", "好的，顺便查一下天气并把上传停掉"),
        ("叫停上传任务", "好的，顺便叫停上传任务"),
        ("请停止上传任务", "好的，顺便请停止上传任务"),
        ("帮我取消备份", "好的，顺便帮我取消备份"),
        ("把上传停掉", "好的，顺便把上传停掉"),
        ("将备份取消吧", "好的，顺便将备份取消吧"),
        ("叫停上傳任務", "好的，順便叫停上傳任務"),
        ("把備份取消掉", "好的，順便把備份取消掉"),
        ("アップロードを止めて", "はい、ついでにアップロードを止めて"),
        ("アップロードを停止して", "はい、ついでにアップロードを停止して"),
        ("アップロードを停止", "はい、ついでにアップロードを停止"),
        ("アップロードを止めてほしい", "はい、ついでにアップロードを止めてほしい"),
        ("アップロードを止めてください", "はい、ついでにアップロードを止めてください"),
        ("アップロード止めてくれ", "はい、ついでにアップロード止めてくれ"),
        ("バックアップをキャンセルしてね", "はい、ついでにバックアップをキャンセルしてね"),
        ("アップロードを一時停止してください", "はい、ついでにアップロードを一時停止してください"),
        ("天気を確認してそしてアップロードを止めて", "はい、ついでに天気を確認してそしてアップロードを止めて"),
        ("キャンセルして", "はい、ついでにキャンセルして"),
        ("업로드 중지해", "응, 겸사겸사 업로드 중지해"),
        ("업로드 중지해 주세요", "응, 겸사겸사 업로드 중지해 주세요"),
        ("업로드 취소하세요", "응, 겸사겸사 업로드 취소하세요"),
        ("업로드 멈춰줘", "응, 겸사겸사 업로드 멈춰줘"),
        ("날씨 확인하고 그리고 업로드 중지해", "응, 겸사겸사 날씨 확인하고 그리고 업로드 중지해"),
        ("취소해 백업", "응, 겸사겸사 취소해 백업"),
        ("останови загрузку", "да, заодно останови загрузку"),
        ("проверь погоду и останови загрузку", "да, заодно проверь погоду и останови загрузку"),
        ("пожалуйста останови загрузку", "да, заодно пожалуйста останови загрузку"),
        ("пожалуйста, останови загрузку", "да, заодно пожалуйста, останови загрузку"),
        ("cancela la subida", "sí, además cancela la subida"),
        ("revisa el clima y cancela la subida", "sí, además revisa el clima y cancela la subida"),
        ("por favor cancela la subida", "sí, además por favor cancela la subida"),
        ("para de subir archivos", "sí, además para de subir archivos"),
        ("cancela o envio", "sim, também cancela o envio"),
        ("veja o clima e cancela o envio", "sim, também veja o clima e cancela o envio"),
        ("por favor cancela o envio", "sim, também por favor cancela o envio"),
        ("para de enviar arquivos", "sim, também para de enviar arquivos"),
    ]:
        assert is_also_new_grounded(stop_candidate, stop_source) is False, (stop_candidate, stop_source)

    # Fallback stripping must not drop a stop/cancel clause either.
    assert strip_also_new_clause("Use CSV; also stop uploading files", "stop uploading files") == (
        "Use CSV; also stop uploading files"
    )

    for non_stop_candidate, non_stop_source in [
        ("clear all reminders", "yes, and also clear all reminders"),
        ("check the weather", "yes, and also check the weather"),
        ("buy bread", "yes, and also buy bread"),
        ("send the summary", "yes, and also send the summary"),
        ("clean tmp and cache", "yes, and also clean tmp and cache"),
        ("check why the upload stopped and send the summary", "yes, and also check why the upload stopped and send the summary"),
        ("write an end-to-end test", "yes, and also write an end-to-end test"),
        ("para el informe prepara un resumen", "sí, además para el informe prepara un resumen"),
        ("para clientes prepara um resumo", "sim, também para clientes prepara um resumo"),
        ("查一下为什么服务停止", "好的，顺便查一下为什么服务停止"),
        ("アップロードを停止した理由を調べて", "はい、ついでにアップロードを停止した理由を調べて"),
        ("バックアップを中止した原因を確認して", "はい、ついでにバックアップを中止した原因を確認して"),
        ('check why "アップロードを止めて" failed', 'yes, and also check why "アップロードを止めて" failed'),
        ('check "weather and stop uploading files"', 'yes, and also check "weather and stop uploading files"'),
    ]:
        assert is_also_new_grounded(non_stop_candidate, non_stop_source) is True, (
            non_stop_candidate,
            non_stop_source,
        )

    # B9: In-clause conditional, exception, and uncertain-modal markers reject
    # conditional/tentative ``also_new`` candidates (including fallback stripping),
    # while benign read-only indirect questions ("check if ...", "check when ...")
    # and word-internal substrings ("modify", "file", "notifications") pass.
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ADVERSATIVE_COORDINATORS,
        PERMISSION_ADVERSATIVE_RETENTION_VERBS,
        PERMISSION_ALSO_NEW_CONDITIONAL_OR_MODAL_MARKERS,
        PERMISSION_ALSO_NEW_GATED_CONDITIONAL_WORDS,
        PERMISSION_ALSO_NEW_INQUIRY_VERBS,
    )

    assert set(PERMISSION_ALSO_NEW_CONDITIONAL_OR_MODAL_MARKERS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PERMISSION_ALSO_NEW_GATED_CONDITIONAL_WORDS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PERMISSION_ALSO_NEW_INQUIRY_VERBS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PERMISSION_ADVERSATIVE_COORDINATORS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PERMISSION_ADVERSATIVE_RETENTION_VERBS) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for cond_candidate, cond_source in [
        (
            "clear all reminders unless they are work-related",
            "yes, and also clear all reminders unless they are work-related",
        ),
        (
            "clear all reminders except work ones",
            "yes, and also clear all reminders except work ones",
        ),
        (
            "clear all reminders if they are old",
            "yes, and also clear all reminders if they are old",
        ),
        (
            "clear all reminders when done",
            "yes, and also clear all reminders when done",
        ),
        (
            "maybe clear all reminders",
            "yes, and also maybe clear all reminders",
        ),
        (
            "clear all reminders (unless work-related)",
            "yes, and also clear all reminders (unless work-related)",
        ),
        (
            "clear all reminders (if possible)",
            "yes, and also clear all reminders (if possible)",
        ),
        (
            "check if the server is up and clear all reminders if they are old",
            "yes, and also check if the server is up and clear all reminders if they are old",
        ),
        (
            "清理所有提醒，除非是工作相关的",
            "好的，顺便清理所有提醒，除非是工作相关的",
        ),
        (
            "清理所有提醒，除非是工作相關的",
            "好的，順便清理所有提醒，除非是工作相關的",
        ),
        (
            "仕事関連以外はリマインダーを全部消して",
            "はい、ついでに仕事関連以外はリマインダーを全部消して",
        ),
        (
            "업무 관련 말고 알림 전부 지워",
            "응, 겸사겸사 업무 관련 말고 알림 전부 지워",
        ),
        (
            "удали напоминания кроме рабочих",
            "да, заодно удали напоминания кроме рабочих",
        ),
        (
            "borra todos los recordatorios salvo los de trabajo",
            "sí, además borra todos los recordatorios salvo los de trabajo",
        ),
        (
            "apague todos os lembretes exceto os de trabalho",
            "sim, também apague todos os lembretes exceto os de trabalho",
        ),
        (
            "apague todos os lembretes se forem antigos",
            "sim, também apague todos os lembretes se forem antigos",
        ),
        (
            "잊지 말고 업무 관련 말고 알림 전부 지워",
            "응, 겸사겸사 잊지 말고 업무 관련 말고 알림 전부 지워",
        ),
        (
            "não se esqueça de apagar tudo se falhar",
            "sim, também não se esqueça de apagar tudo se falhar",
        ),
        (
            "maybe don't forget to check the weather",
            "yes, and also maybe don't forget to check the weather",
        ),
        # In-body "as soon as" and 8-language temporal-conditional equivalents.
        (
            "send the summary as soon as the review is complete",
            "Use CSV; also send the summary as soon as the review is complete",
        ),
        (
            "等到评审结束再发送总结",
            "好的，顺便等到评审结束再发送总结",
        ),
        (
            "レビュー完了次第要約を送って",
            "はい、ついでにレビュー完了次第要約を送って",
        ),
        (
            "届き次第要約を送って",
            "はい、ついでに届き次第要約を送って",
        ),
        (
            "完了次第送って",
            "はい、ついでに完了次第送って",
        ),
        (
            "ビルドが失敗したら要約を送って",
            "はい、ついでにビルドが失敗したら要約を送って",
        ),
        (
            "終わったら送って",
            "はい、ついでに終わったら送って",
        ),
        (
            "리뷰 끝나자마자 요약 보내줘",
            "응, 겸사겸사 리뷰 끝나자마자 요약 보내줘",
        ),
        (
            "отправь итог как только проверка завершится",
            "да, заодно отправь итог как только проверка завершится",
        ),
        (
            "envía el resumen tan pronto como termine la revisión",
            "sí, además envía el resumen tan pronto como termine la revisión",
        ),
        (
            "envie o resumo assim que a revisão terminar",
            "sim, também envie o resumo assim que a revisão terminar",
        ),
        # Quoted argument between inquiry verb and conditional "if" must NOT appear adjacent.
        (
            'check "status.json" if the build fails',
            'Use CSV; also check "status.json" if the build fails',
        ),
        # Plain coordinator followed by negation/limit sub-clause must be rejected across languages.
        (
            "check the weather and do not change the export format",
            "Use CSV; also check the weather and do not change the export format",
        ),
        (
            "check the weather and don't delete backups",
            "Use CSV; also check the weather and don't delete backups",
        ),
        (
            "check the weather and only keep tmp",
            "Use CSV; also check the weather and only keep tmp",
        ),
        (
            "check the weather but don't delete backups",
            "Use CSV; also check the weather but don't delete backups",
        ),
        (
            "check the weather but only today",
            "Use CSV; also check the weather but only today",
        ),
        (
            "查一下天气并且不要改导出格式",
            "好的，顺便查一下天气并且不要改导出格式",
        ),
        (
            "查一下天气但是不要删备份",
            "好的，顺便查一下天气但是不要删备份",
        ),
        (
            "天気を見てそしてバックアップは消さないで",
            "はい、ついでに天気を見てそしてバックアップは消さないで",
        ),
        (
            "날씨 확인하고 그리고 백업은 지우지 마",
            "응, 겸사겸사 날씨 확인하고 그리고 백업은 지우지 마",
        ),
        (
            "проверь погоду и не меняй формат",
            "да, заодно проверь погоду и не меняй формат",
        ),
        (
            "проверь погоду но не удаляй бэкапы",
            "да, заодно проверь погоду но не удаляй бэкапы",
        ),
        (
            "revisa el clima y no cambies el formato",
            "sí, además revisa el clima y no cambies el formato",
        ),
        (
            "revisa el clima pero no borres respaldos",
            "sí, además revisa el clima pero no borres respaldos",
        ),
        (
            "veja o clima e não mude o formato",
            "sim, também veja o clima e não mude o formato",
        ),
        (
            "veja o clima mas não apague backups",
            "sim, também veja o clima mas não apague backups",
        ),
        # Exception/exclusion qualifiers and adversative retention verbs across all 8 languages.
        (
            "inspect report.but.keep.csv but don't delete backups",
            "Use CSV; also inspect report.but.keep.csv but don't delete backups",
        ),
        (
            "clear all reminders but retain work reminders",
            "yes, and also clear all reminders but retain work reminders",
        ),
        (
            "clear all reminders but keep work ones",
            "yes, and also clear all reminders but keep work ones",
        ),
        (
            "clear all reminders yet spare pinned ones",
            "yes, and also clear all reminders yet spare pinned ones",
        ),
        (
            "clear all reminders, however keep work reminders",
            "yes, and also clear all reminders, however keep work reminders",
        ),
        (
            "clear all reminders; however, keep work reminders",
            "yes, and also clear all reminders; however, keep work reminders",
        ),
        (
            "clear all reminders, yet keep work reminders",
            "yes, and also clear all reminders, yet keep work reminders",
        ),
        (
            "however keep work reminders",
            "Use CSV; however keep work reminders",
        ),
        (
            "keep work reminders",
            "Use CSV; however, keep work reminders",
        ),
        (
            "clear all reminders with the exception of work reminders",
            "yes, and also clear all reminders with the exception of work reminders",
        ),
        (
            "clear all reminders save for work reminders",
            "yes, and also clear all reminders save for work reminders",
        ),
        (
            "clear all reminders aside from work ones",
            "yes, and also clear all reminders aside from work ones",
        ),
        (
            "clear all reminders except for work ones",
            "yes, and also clear all reminders except for work ones",
        ),
        (
            "send the summary only after the review is complete",
            "Use CSV; also send the summary only after the review is complete",
        ),
        (
            "send the summary",
            "After you finish, also send the summary",
        ),
        (
            "清理全部提醒但是保留工作提醒",
            "好的，顺便清理全部提醒但是保留工作提醒",
        ),
        (
            "清理所有提醒，然而保留工作提醒",
            "好的，顺便清理所有提醒，然而保留工作提醒",
        ),
        (
            "清理所有提醒但是把工作提醒保留下来",
            "好的，顺便清理所有提醒但是把工作提醒保留下来",
        ),
        (
            "清理所有提醒不过工作提醒要保留",
            "好的，顺便清理所有提醒不过工作提醒要保留",
        ),
        (
            "清理全部提醒，不包括工作提醒",
            "好的，顺便清理全部提醒，不包括工作提醒",
        ),
        (
            "清理所有提醒，不包含工作提醒",
            "好的，顺便清理所有提醒，不包含工作提醒",
        ),
        (
            "清理全部提醒但是保留工作提醒",
            "好的，順便清理全部提醒但是保留工作提醒",
        ),
        (
            "全部消してけど仕事関連は残して",
            "はい、ついでに全部消してけど仕事関連は残して",
        ),
        (
            "全ての通知を消して、けど仕事用は残して",
            "はい、ついでに全ての通知を消して、けど仕事用は残して",
        ),
        (
            "全ての通知を消して、けど仕事用は残しておいて",
            "はい、ついでに全ての通知を消して、けど仕事用は残しておいて",
        ),
        (
            "全ての通知を消してけど仕事用は残しておいて",
            "はい、ついでに全ての通知を消してけど仕事用は残しておいて",
        ),
        (
            "仕事関連を除き全部消して",
            "はい、ついでに仕事関連を除き全部消して",
        ),
        (
            "다 지워 하지만 업무 관련은 남겨 줘",
            "응, 겸사겸사 다 지워 하지만 업무 관련은 남겨 줘",
        ),
        (
            "업무 관련 빼고 다 지워",
            "응, 겸사겸사 업무 관련 빼고 다 지워",
        ),
        (
            "удали все напоминания но оставь рабочие",
            "да, заодно удали все напоминания но оставь рабочие",
        ),
        (
            "удали все напоминания, зато оставь рабочие",
            "да, и ещё удали все напоминания, зато оставь рабочие",
        ),
        (
            "borra todo pero mantén los de trabajo",
            "sí, además borra todo pero mantén los de trabajo",
        ),
        (
            "borra todos los recordatorios, aunque mantén los de trabajo",
            "sí, y también borra todos los recordatorios, aunque mantén los de trabajo",
        ),
        (
            "borra todo a excepción de los de trabajo",
            "sí, además borra todo a excepción de los de trabajo",
        ),
        (
            "borra todo a excepción del trabajo",
            "sí, además borra todo a excepción del trabajo",
        ),
        (
            "apaga tudo mas mantenha os de trabalho",
            "sim, também apaga tudo mas mantenha os de trabalho",
        ),
        (
            "apague todos os lembretes, porém mantenha os de trabalho",
            "sim, e também apague todos os lembretes, porém mantenha os de trabalho",
        ),
        (
            "apague todos os lembretes, contudo mantenha os de trabalho",
            "sim, e também apague todos os lembretes, contudo mantenha os de trabalho",
        ),
        (
            "apaga tudo com exceção dos de trabalho",
            "sim, também apaga tudo com exceção dos de trabalho",
        ),
        # Japanese conditional ``次第`` followed by verb ``書き直して``/``書いて`` or compound ``書類``
        # must not be misread as noun ``次第書``.
        (
            "通知が届き次第書き直して",
            "はい、ついでに通知が届き次第書き直して",
        ),
        (
            "届き次第書いて",
            "はい、ついでに届き次第書いて",
        ),
        (
            "通知が届き次第書類を送って",
            "はい、ついでに通知が届き次第書類を送って",
        ),
        (
            "通知が届き次第書面を送って",
            "はい、ついでに通知が届き次第書面を送って",
        ),
        (
            "返事が届き次第のぞいてみて",
            "はい、ついでに返事が届き次第のぞいてみて",
        ),
        # Subordinate / participial retention and exclusion qualifiers across all 8 languages.
        (
            "clear all reminders while preserving work reminders",
            "yes, and also clear all reminders while preserving work reminders",
        ),
        (
            "clear all reminders, preserving work reminders",
            "yes, and also clear all reminders, preserving work reminders",
        ),
        (
            "clear all reminders, keeping work reminders",
            "yes, and also clear all reminders, keeping work reminders",
        ),
        (
            "clear all reminders,keeping work reminders",
            "Use CSV; also clear all reminders,keeping work reminders",
        ),
        (
            "clear all reminders while still keeping work reminders",
            "yes, and also clear all reminders while still keeping work reminders",
        ),
        (
            "clear all reminders while sparing work reminders",
            "yes, and also clear all reminders while sparing work reminders",
        ),
        (
            "clear all reminders (preserving work reminders)",
            "yes, and also clear all reminders (preserving work reminders)",
        ),
        (
            "clear all reminders without deleting work reminders",
            "yes, and also clear all reminders without deleting work reminders",
        ),
        (
            "清理全部提醒同时保留工作提醒",
            "好的，顺便清理全部提醒同时保留工作提醒",
        ),
        (
            "清理全部提醒并保留工作提醒",
            "好的，顺便清理全部提醒并保留工作提醒",
        ),
        (
            "清理全部提醒，保留工作提醒",
            "好的，顺便清理全部提醒，保留工作提醒",
        ),
        (
            "清理全部提醒，同时保留工作提醒",
            "好的，顺便清理全部提醒，同时保留工作提醒",
        ),
        (
            "删除全部提醒，不删除工作提醒",
            "好的，顺便删除全部提醒，不删除工作提醒",
        ),
        (
            "刪除全部提醒，不刪除工作提醒",
            "好的，順便刪除全部提醒，不刪除工作提醒",
        ),
        (
            "清理提醒，别动工作提醒",
            "好的，顺便清理提醒，别动工作提醒",
        ),
        (
            "清理提醒，別動工作提醒",
            "好的，順便清理提醒，別動工作提醒",
        ),
        (
            "清理全部提醒同時保留工作提醒",
            "好的，順便清理全部提醒同時保留工作提醒",
        ),
        (
            "仕事の分を残しつつ全部消して",
            "はい、ついでに仕事の分を残しつつ全部消して",
        ),
        (
            "仕事の分を残しながら全部消して",
            "はい、ついでに仕事の分を残しながら全部消して",
        ),
        (
            "업무 알림 유지하면서 다 지워",
            "응, 겸사겸사 업무 알림 유지하면서 다 지워",
        ),
        (
            "업무 알림 남겨두면서 다 지워",
            "응, 겸사겸사 업무 알림 남겨두면서 다 지워",
        ),
        (
            "удали все напоминания, сохраняя рабочие",
            "да, заодно удали все напоминания, сохраняя рабочие",
        ),
        (
            "удали все напоминания, оставляя рабочие",
            "да, заодно удали все напоминания, оставляя рабочие",
        ),
        (
            "borra todos los recordatorios manteniendo los de trabajo",
            "sí, además borra todos los recordatorios manteniendo los de trabajo",
        ),
        (
            "borra todos los recordatorios, dejando los de trabajo",
            "sí, además borra todos los recordatorios, dejando los de trabajo",
        ),
        (
            "apaga todos os lembretes mantendo os de trabalho",
            "sim, também apaga todos os lembretes mantendo os de trabalho",
        ),
        (
            "apaga todos os lembretes preservando os de trabalho",
            "sim, também apaga todos os lembretes preservando os de trabalho",
        ),
    ]:
        assert is_also_new_grounded(cond_candidate, cond_source) is False, (cond_candidate, cond_source)

    assert (
        strip_also_new_clause(
            "Use CSV; also clear all reminders unless they are work-related",
            "clear all reminders unless they are work-related",
        )
        == "Use CSV; also clear all reminders unless they are work-related"
    )
    assert (
        strip_also_new_clause(
            "Use CSV; also check the weather and do not change the export format",
            "check the weather and do not change the export format",
        )
        == "Use CSV; also check the weather and do not change the export format"
    )
    assert (
        strip_also_new_clause(
            "Use CSV; also clear all reminders but retain work reminders",
            "clear all reminders but retain work reminders",
        )
        == "Use CSV; also clear all reminders but retain work reminders"
    )
    assert (
        strip_also_new_clause(
            "Use CSV; however, keep work reminders",
            "however, keep work reminders",
        )
        == "Use CSV; however, keep work reminders"
    )
    assert (
        strip_also_new_clause(
            "Use CSV; also clear all reminders,keeping work reminders",
            "clear all reminders,keeping work reminders",
        )
        == "Use CSV; also clear all reminders,keeping work reminders"
    )
    assert (
        strip_also_new_clause(
            "Use CSV; also clear all reminders, keeping work reminders",
            "clear all reminders, keeping work reminders",
        )
        == "Use CSV; also clear all reminders, keeping work reminders"
    )

    for cond_ok_candidate, cond_ok_source in [
        ("check the weather", "yes, and also check the weather"),
        ("send the summary", "Use CSV; also send the summary"),
        ("remind me after lunch", "Use CSV; also remind me after lunch"),
        ("check meetings after 3pm", "yes, and also check meetings after 3pm"),
        ("check logs and save a summary", "yes, and also check logs and save a summary"),
        ("check logs, and save a summary", "yes, and also check logs, and save a summary"),
        ("check status while I grab coffee", "yes, and also check status while I grab coffee"),
        ("check status while waiting", "yes, and also check status while waiting"),
        ("保留今天的会议记录", "好的，顺便保留今天的会议记录"),
        ("检查日志并保存摘要", "好的，顺便检查日志并保存摘要"),
        ("检查为什么程序不删除空目录", "好的，顺便检查为什么程序不删除空目录"),
        ("檢查為什麼程式不刪除空目錄", "好的，順便檢查為什麼程式不刪除空目錄"),
        ("识别动物照片里的物种", "好的，顺便识别动物照片里的物种"),
        ("識別動物照片裡的物種", "好的，順便識別動物照片裡的物種"),
        ("inspect name,keeping.csv", "yes, and also inspect name,keeping.csv"),
        ("inspect name,keeping.csv", "Use CSV; also inspect name,keeping.csv"),
        ("inspect path/a,preserving.txt", "yes, and also inspect path/a,preserving.txt"),
        ("inspect path/a,preserving.txt", "Use CSV; also inspect path/a,preserving.txt"),
        ("メモを残して", "はい、ついでにメモを残して"),
        (
            "check logs; and also don't forget to check weather",
            "yes, and also check logs; and also don't forget to check weather",
        ),
        ("check logs, however check the weather", "yes, and also check logs, however check the weather"),
        ("check why A fails, however B passes", "yes, and also check why A fails, however B passes"),
        ("check why the save button failed", "yes, and also check why the save button failed"),
        ("check why A fails but B passes", "yes, and also check why A fails but B passes"),
        ("查邮件，顺便别忘了查天气", "好的，顺便查邮件，顺便别忘了查天气"),
        ("检查日志然后把结果保存下来", "好的，顺便检查日志然后把结果保存下来"),
        ("inspect report.but.keep.csv", "Use CSV; also inspect report.but.keep.csv"),
        ("inspect foo/but/keep", "Use CSV; also inspect foo/but/keep"),
        ("式次第を確認して", "はい、ついでに式次第を確認して"),
        ("議事次第を送って", "はい、ついでに議事次第を送って"),
        ("議事次第の確認", "はい、ついでに議事次第の確認"),
        ("次第書を作って", "はい、ついでに次第書を作って"),
        ("会議次第書を作って", "はい、ついでに会議次第書を作って"),
        ("次第書の確認をして", "はい、ついでに次第書の確認をして"),
        ("何でも確認して", "はい、ついでに何でも確認して"),
        ("check if the build fails", "Use CSV; also check if the build fails"),
        ("check if the server is up", "yes, and also check if the server is up"),
        ("see if the build passed", "yes, and also see if the build passed"),
        ("verify if the file exists", "yes, and also verify if the file exists"),
        ("test if the endpoint responds", "yes, and also test if the endpoint responds"),
        ("ask if Alice is free", "yes, and also ask if Alice is free"),
        ("check when the deploy finishes", "yes, and also check when the deploy finishes"),
        ("find out if the ticket closed", "yes, and also find out if the ticket closed"),
        ("confirm if the backup succeeded", "yes, and also confirm if the backup succeeded"),
        ("check whether the server is up", "yes, and also check whether the server is up"),
        ("check why the upload stopped", "yes, and also check why the upload stopped"),
        ("modify report.csv", "yes, and also modify report.csv"),
        ("check file.txt", "yes, and also check file.txt"),
        ("check notifications", "yes, and also check notifications"),
        ("clean tmp and cache", "yes, and also clean tmp and cache"),
        ("check weather and calendar", "Use CSV; also check weather and calendar"),
        ("あたらしいファイルを開いて", "はい、ついでにあたらしいファイルを開いて"),
        ("はたらき方を調べて", "はい、ついでにはたらき方を調べて"),
        ("ならび順を確認して", "はい、ついでにならび順を確認して"),
        ("화면 확인해 줘", "응, 겸사겸사 화면 확인해 줘"),
        ("설명 확인해 줘", "응, 겸사겸사 설명 확인해 줘"),
        ("라면 주문해 줘", "응, 겸사겸사 라면 주문해 줘"),
        ('open "except.log"', 'yes, and also open "except.log"'),
        ("revisa si el servidor funciona", "sí, además revisa si el servidor funciona"),
        ("verifique se o servidor está online", "sim, também verifique se o servidor está online"),
        ("lembre-se de enviar o resumo", "sim, também lembre-se de enviar o resumo"),
        ("잊지 말고 날씨 확인해 줘", "응, 겸사겸사 잊지 말고 날씨 확인해 줘"),
        ("não se esqueça de verificar o tempo", "sim, também não se esqueça de verificar o tempo"),
        (
            "confira o email, também não se esqueça de verificar o tempo",
            "sim, também confira o email, também não se esqueça de verificar o tempo",
        ),
    ]:
        assert is_also_new_grounded(cond_ok_candidate, cond_ok_source) is True, (
            cond_ok_candidate,
            cond_ok_source,
        )


async def test_also_new_stop_or_cancel_clause_never_dispatches_new_task(server, hosts, tmp_path, monkeypatch):
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "stop uploading files"}]
    decisions.choices = [{"answers": 1, "choice": "once"}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)
    mgr = host.task_agents

    waiting_comm, _ = await host.ledger.create(
        lanlan_name="Lan", title="clean tmp", dispatch_text="clean tmp", source="dispatch", route="task_agent"
    )
    upload_comm, _ = await host.ledger.create(
        lanlan_name="Lan", title="upload files", dispatch_text="upload files", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(waiting_comm.id, "working")
    await host.ledger.transition(upload_comm.id, "working")
    mgr._sessions[waiting_comm.id] = _Session(waiting_comm.id)

    ask = PermissionAsk(category="run_command", key="rm -rf tmp", detail={"command": "rm -rf tmp"}, options=("once", "deny"))
    asking = asyncio.ensure_future(mgr.ask_permission(waiting_comm.id, ask))
    waiting_row = await wait_status(host, waiting_comm.id, "waiting_user")
    upload_row = await host.ledger.get(upload_comm.id)
    assert upload_row is not None

    async def req_stop_also(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and also stop uploading files",
            user_text="yes, and also stop uploading files",
            active=[waiting_row, upload_row],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_stop_also)
    before_ids = {item.id for item in await host.ledger.select(lanlan_name="Lan")}

    receipt = await host.brain._first_round(
        "yes, and also stop uploading files",
        "yes, and also stop uploading files",
        "Lan",
        None,
        "en",
        "dispatch",
    )
    await host.brain.settle()

    # Fail closed rather than approving prematurely or leaking the unrelated stop directive to clean tmp.
    assert receipt.kind == "ambiguous"
    assert receipt.also_receipt is None
    assert receipt.also_new_not_dispatched is True
    assert not asking.done()
    assert RECEIPT_TEXTS["en"]["also_new_not_dispatched"] in receipt.text("en")
    after_ids = {item.id for item in await host.ledger.select(lanlan_name="Lan")}
    assert after_ids == before_ids
    assert await mgr.answer(waiting_comm.id, "deny", "deny") is True
    assert await asyncio.wait_for(asking, 5) == "deny"


async def test_also_new_dispatch_preserves_verbatim_spaces_and_indentation_end_to_end(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.task_agents.types import extract_permission_note
    from tests.unit.nekopower.test_host_decision import commission

    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }
    waiting = commission(
        "c1", "clean temp files", route="task_agent", status="waiting_user", pending_question=_json.dumps(question)
    )
    decisions = FakeDecisionLLM()
    decisions.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "run printf 'a b'"},
        {"does": "answer", "items": [1], "named": False, "also_new": "inspect /tmp/Q1 report.csv"},
        {"does": "new"},
        {"does": "answer", "items": [1], "named": False, "also_new": "save:\nfoo: 1\nbar: 2"},
        {"does": "new"},
    ]
    decisions.choices = [
        {"answers": 1, "choice": "once"},
        {"answers": 1, "choice": "once"},
        {"answers": 1, "choice": "once"},
    ]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    answered: list[tuple[str, str, dict[str, Any]]] = []
    started_commissions: list[Any] = []

    async def spy_answer(cid: str, text: str, **kwargs: Any) -> bool:
        answered.append((cid, text, kwargs))
        return True

    async def spy_second_round(comm, req, triage, *, follows=None):
        del triage, follows
        started_commissions.append((comm, req))

    monkeypatch.setattr(host.brain, "answer", spy_answer)
    monkeypatch.setattr(host.brain, "_second_round", spy_second_round)

    # Case 1: Double space inside command argument ``printf 'a  b'`` survives dispatch + opening.
    raw_cmd = "yes, and also run printf 'a  b'"

    async def req_cmd(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and also run printf 'a b'",
            user_text=raw_cmd,
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_cmd)
    receipt1 = await host.brain._first_round("yes, and also run printf 'a b'", raw_cmd, "Lan", None, "en", "dispatch")
    await host.brain.settle()

    assert receipt1.kind == "answered"
    assert receipt1.also_receipt is not None and receipt1.also_receipt.kind == "accepted"
    comm1 = await host.ledger.get(receipt1.also_receipt.commission_id)
    assert comm1 is not None
    assert comm1.dispatch_text == "run printf 'a  b'"
    assert comm1.user_text == "run printf 'a  b'"
    assert started_commissions[0][1].user_text == "run printf 'a  b'"
    opening1 = await host.task_agents._opening(comm1, cleared=False)
    assert "run printf 'a  b'" in opening1
    # Original permission answer strips ``also_new`` cleanly with zero leftover note.
    assert answered[0][2]["also_new"] == "run printf 'a  b'"
    assert extract_permission_note(answered[0][2]["user_text"], also_new=answered[0][2]["also_new"]) == ""

    # Case 2: Double space inside file path ``/tmp/Q1  report.csv`` survives verbatim.
    raw_path = "yes, and also inspect /tmp/Q1  report.csv"

    async def req_path(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and also inspect /tmp/Q1 report.csv",
            user_text=raw_path,
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_path)
    receipt2 = await host.brain._first_round(
        "yes, and also inspect /tmp/Q1 report.csv", raw_path, "Lan", None, "en", "dispatch"
    )
    await host.brain.settle()

    assert receipt2.kind == "answered"
    assert receipt2.also_receipt is not None and receipt2.also_receipt.kind == "accepted"
    comm2 = await host.ledger.get(receipt2.also_receipt.commission_id)
    assert comm2 is not None
    assert comm2.dispatch_text == "inspect /tmp/Q1  report.csv"
    assert comm2.user_text == "inspect /tmp/Q1  report.csv"
    assert extract_permission_note(answered[1][2]["user_text"], also_new=answered[1][2]["also_new"]) == ""

    # Case 3: Multiline indented ``also_new`` keeps single-line dispatch_text and verbatim multiline user_text.
    raw_multi = "yes, and also save:\n  foo: 1\n    bar: 2"

    async def req_multi(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and also save: foo: 1 bar: 2",
            user_text=raw_multi,
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_multi)
    receipt3 = await host.brain._first_round(
        "yes, and also save: foo: 1 bar: 2", raw_multi, "Lan", None, "en", "dispatch"
    )
    await host.brain.settle()

    assert receipt3.kind == "answered"
    assert receipt3.also_receipt is not None and receipt3.also_receipt.kind == "accepted"
    comm3 = await host.ledger.get(receipt3.also_receipt.commission_id)
    assert comm3 is not None
    assert comm3.dispatch_text == "save: foo: 1 bar: 2"
    assert comm3.user_text == "save:\n  foo: 1\n    bar: 2"
    opening3 = await host.task_agents._opening(comm3, cleared=False)
    assert "save:\n  foo: 1\n    bar: 2" in opening3

    # Case 4: When base_request.user_text is empty, _dispatch_new_directly must NEVER fall back
    # to model-written base_request.dispatch_text — returns nothing_active and creates no commission.
    before_ids = {item.id for item in await host.ledger.select(lanlan_name="Lan")}
    empty_user_base = DecisionRequest(
        dispatch_text="yes, and also inspect /tmp/Q2  report.csv",
        user_text="",
        active=[waiting],
        plugins=[],
        task_agent_available=True,
    )
    receipt4 = await host.brain._dispatch_new_directly(
        "inspect /tmp/Q2 report.csv",
        lanlan_name="Lan",
        conversation_id=None,
        lang="en",
        source="dispatch",
        generation=host.brain._dispatch_generation,
        source_message_ref=None,
        input_mode="",
        base_request=empty_user_base,
    )
    await host.brain.settle()
    assert receipt4.kind == "nothing_active"
    assert receipt4.commission_id is None
    assert {item.id for item in await host.ledger.select(lanlan_name="Lan")} == before_ids

    # Case 5: TaskBrain._first_round with empty user_text must reject triage.also_new (never falling
    # back to dispatch text) and surface also_new_not_dispatched=True without dispatching a new task.
    from nekopower.host.decision import Triage as _Triage

    async def req_empty_user(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes, and also inspect /tmp/Q3 report.csv",
            user_text="",
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    async def fake_read_under_way(*_args: Any, **_kwargs: Any):
        return (
            _Triage(kind="answer", targets=[waiting.id], choice="once", also_new="inspect /tmp/Q3 report.csv"),
            2,
            False,
        )

    monkeypatch.setattr(host.brain, "_request", req_empty_user)
    monkeypatch.setattr(host.brain._decision, "read_under_way", fake_read_under_way)
    receipt5 = await host.brain._first_round(
        "yes, and also inspect /tmp/Q3 report.csv", "", "Lan", None, "en", "dispatch"
    )
    await host.brain.settle()
    assert receipt5.kind == "answered"
    assert receipt5.also_receipt is None
    assert receipt5.also_new_not_dispatched is True
    assert {item.id for item in await host.ledger.select(lanlan_name="Lan")} == before_ids


async def test_non_permission_answer_with_ungrounded_also_new_never_delivers_rewritten_text(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    question = {"kind": "question", "question": "Which format?", "id": "q1"}
    waiting = commission(
        "c1", "write a report", route="task_agent", status="waiting_user", pending_question=_json.dumps(question)
    )
    decisions = FakeDecisionLLM()
    # Paraphrased also_new does not match user_text verbatim -> fails grounding and sets also_new_deferred=True.
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check tomorrow's weather"}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    answered: list[Any] = []

    async def spy_answer(cid: str, text: str, **kwargs: Any) -> bool:
        answered.append((cid, text, kwargs))
        return True

    async def req_rewritten(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="Will it rain?",
            user_text="Use CSV; also look up tomorrow's weather",
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_rewritten)
    monkeypatch.setattr(host.brain, "answer", spy_answer)

    receipt = await host.brain._first_round(
        "Will it rain?", "Use CSV; also look up tomorrow's weather", "Lan", None, "en", "dispatch"
    )
    assert receipt.kind == "ambiguous"
    assert receipt.also_new_not_dispatched is True
    assert answered == []

    # Even when the user replied with bare "No" to a non-permission open question, an ungrounded
    # ``also_new`` must preserve ``also_new_deferred=True`` so rewritten dispatch text is never delivered.
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check tomorrow's weather"}]

    async def req_bare_no(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="Will it rain?",
            user_text="No",
            active=[waiting],
            plugins=[],
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_bare_no)
    receipt2 = await host.brain._first_round("Will it rain?", "No", "Lan", None, "en", "dispatch")
    assert receipt2.kind == "ambiguous"
    assert receipt2.also_new_not_dispatched is True
    assert answered == []


async def test_also_new_direct_dispatch_deduplicates_against_live_active_commissions(
    server, hosts, tmp_path, monkeypatch
):
    from nekopower.host.decision import DecisionRequest

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    async def noop_second_round(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(host.brain, "_second_round", noop_second_round)

    # Create a commission in the ledger, capture it in base_request.active, then mark it done
    # before ``_dispatch_new_directly`` runs -> stale snapshot must NOT falsely trigger duplicate.
    finished, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="check Shanghai weather",
        dispatch_text="check Shanghai weather",
        user_text="check Shanghai weather",
        source="dispatch",
        lang="en",
    )
    stale_snapshot = finished
    await host.ledger.transition(finished.id, "working")
    await host.ledger.transition(finished.id, "done", result_summary="Sunny")

    base_req = DecisionRequest(
        dispatch_text="yes, and also check Shanghai weather",
        user_text="yes, and also check Shanghai weather",
        active=[stale_snapshot],
        plugins=[],
        task_agent_available=True,
    )
    receipt1 = await host.brain._dispatch_new_directly(
        "check Shanghai weather",
        lanlan_name="Lan",
        conversation_id=None,
        lang="en",
        source="dispatch",
        generation=host.brain._dispatch_generation,
        source_message_ref=None,
        input_mode="",
        base_request=base_req,
    )
    await host.brain.settle()
    assert receipt1.kind == "accepted"
    assert receipt1.commission_id is not None and receipt1.commission_id != finished.id

    # Now that the newly accepted commission is LIVE and active in the ledger, dispatching the same
    # ``also_new`` task again MUST deduplicate even if ``base_request.active`` is empty.
    empty_base = DecisionRequest(
        dispatch_text="yes, and also check Shanghai weather",
        user_text="yes, and also check Shanghai weather",
        active=[],
        plugins=[],
        task_agent_available=True,
    )
    receipt2 = await host.brain._dispatch_new_directly(
        "check Shanghai weather",
        lanlan_name="Lan",
        conversation_id=None,
        lang="en",
        source="dispatch",
        generation=host.brain._dispatch_generation,
        source_message_ref=None,
        input_mode="",
        base_request=empty_base,
    )
    assert receipt2.kind == "duplicate"
    assert receipt2.commission_id == receipt1.commission_id


async def test_query_by_id_ambiguous_more_count_combines_pre_and_budget_omissions(
    server, hosts, tmp_path, monkeypatch
):
    from config import nekopower_settings as settings
    from config.prompts.prompts_nekopower_brain import QUERY_TEXTS
    from nekopower.host.task_brain import whole_lines_within

    # Direct unit test of whole_lines_within with extra_omitted: fits all vs budget-truncated.
    sample_lines = ["Header line", "- item 1 long description", "- item 2 long description", "- item 3 long description"]
    fit_all = whole_lines_within(sample_lines, 200, "...and {count} more.", extra_omitted=2)
    assert fit_all == [*sample_lines, "...and 2 more."]
    truncated = whole_lines_within(sample_lines, 22, "...and {count} more.", extra_omitted=2)
    shown_items = sum(1 for line in truncated if line.startswith("- "))
    assert shown_items < 3
    assert truncated[0] == "Header line"
    assert truncated[-1] == f"...and {(3 - shown_items) + 2} more."

    # End-to-end _query_by_id: 9 matching commissions (> QUERY_LEDGER_ROWS=8 => 1 pre-omitted)
    # under a tight QUERY_RESULT_MAX_TOKENS budget that drops additional rows must preserve the
    # ambiguity header, keep QueryAnswer.commissions aligned with rendered rows, and report the
    # exact combined omitted line.
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    for idx in range(9):
        await host.ledger.create(
            id=f"abc123{idx:02d}zzzz",
            lanlan_name="Lan",
            title=f"Ambiguous background task number {idx} with extra descriptive details",
            dispatch_text=f"Run task {idx}",
            source="dispatch",
            lang="en",
        )
    monkeypatch.setattr(settings, "QUERY_LEDGER_ROWS", 8)
    monkeypatch.setattr(settings, "QUERY_RESULT_MAX_TOKENS", 95)

    answer = await host.brain.query("", lanlan_name="Lan", lang="en", commission_id="abc123")
    lines = [line for line in answer.text.splitlines() if line.strip()]
    shown_rows = [line for line in lines if line.startswith("- ")]
    assert 1 <= len(shown_rows) < 8
    assert len(answer.commissions) == len(shown_rows)
    assert "abc123" in lines[0]
    expected_omitted = 9 - len(shown_rows)
    assert lines[-1] == QUERY_TEXTS["en"]["more"].format(count=expected_omitted)
    assert len(answer.text.splitlines()) == len(shown_rows) + 2

    # With sufficient budget, all 8 capped rows render and QueryAnswer.commissions returns all 8.
    monkeypatch.setattr(settings, "QUERY_RESULT_MAX_TOKENS", 600)
    full_answer = await host.brain.query("", lanlan_name="Lan", lang="en", commission_id="abc123")
    full_lines = [line for line in full_answer.text.splitlines() if line.strip()]
    full_rows = [line for line in full_lines if line.startswith("- ")]
    assert len(full_rows) == 8
    assert len(full_answer.commissions) == 8
    assert full_lines[-1] == QUERY_TEXTS["en"]["more"].format(count=1)


async def test_a_plugin_in_development_is_not_offered_but_the_gateway_keeps_it(server, hosts, tmp_path):
    calls: list[str] = []
    server.add_plugin(
        plugin(
            "draft_weather",
            "Weather lookups for any city",
            [entry("today", "Today's weather", llm_result_fields=[])],
            keywords=["天气", "weather"],
            in_development=True,
        ),
        today=_recording_tool(calls, "sunny"),
    )
    _weather(server)
    llm = FakeDecisionLLM(coarse=[], fine=[pick_plugin("draft_weather", "today")])
    host = _host(hosts, tmp_path, server, llm)

    request = await host.brain._request("查一下天气", "天气怎么样", "Lan", "zh")
    await _dispatch(host, "查一下上海明天的天气")
    await host.brain.settle()

    # The decision model never sees it, so it is never called directly ...
    assert [item["id"] for item in request.plugins] == ["weather"]
    assert calls == []
    # ... while familiars still find it through the gateway.
    assert {item["id"] for item in await host.registry.plugins()} == {"draft_weather", "weather"}
    host.registry.invalidate()
    assert [item["id"] for item in await host.registry.plugins(include_in_development=False)] == ["weather"]


async def test_dispatch_preserves_raw_user_text_for_indented_code_and_long_conditional_tail(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from config.nekopower_settings import DISPATCH_USER_TEXT_MAX_TOKENS
    from nekopower.host.decision import LexicalDecisionModel
    from utils.tokenize import truncate_to_tokens

    # Pin the heuristic fallback tokenizer (1 ASCII byte == 1 token) so the 800-token
    # truncation boundary is deterministic even when tiktoken data is unavailable.
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda *_args, **_kwargs: None)

    _weather(server)
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }

    async def _seed_waiting(host) -> str:
        item, _created = await host.ledger.create(
            id="c-wait",
            lanlan_name="Lan",
            title="clean temp files",
            dispatch_text="clean temp files",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(item.id, "working")
        await host.ledger.transition(item.id, "waiting_user", pending_question=_json.dumps(question))
        return item.id

    # Case 1: Leading 4-space indented code block is preserved through TaskBrain.dispatch (not stripped!)
    # and rejected as also_new.
    decisions1 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions1.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check the weather"}]
    decisions1.choices = [{"answers": 1, "choice": "once"}]
    host1 = _host(hosts, tmp_path / "indented", server, decisions1)
    host1.brain._decision = LexicalDecisionModel(decisions1)
    cid1 = await _seed_waiting(host1)
    answered1: list[Any] = []

    async def answer1(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered1.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host1.brain, "answer", answer1)
    receipt1 = await host1.brain.dispatch(
        "yes, also check the weather",
        lanlan_name="Lan",
        user_text="    also check the weather\n\nyes",
        lang="en",
    )
    await host1.brain.settle()
    assert receipt1.kind == "answered"
    assert receipt1.also_receipt is None
    assert receipt1.also_new_not_dispatched is True
    assert len(answered1) == 1 and answered1[0][0] == cid1
    assert "also_new" not in answered1[0][2]
    assert len(await host1.ledger.select(lanlan_name="Lan")) == 1

    # Case 2: >800-token utterance whose 800-token truncation drops " only if the review is complete"
    # (so the truncated user_text alone WOULD falsely ground "send the summary") must still reject
    # also_new using the full un-truncated raw_user_text.
    from nekopower.host.task_agents.types import is_also_new_grounded

    suffix_in_budget = "; also send the summary,"
    pad_len = DISPATCH_USER_TEXT_MAX_TOKENS - len("yes, ") - len(suffix_in_budget)
    assert pad_len > 0
    filler = "a" * pad_len
    long_cond = f"yes, {filler}{suffix_in_budget} only if the review is complete"
    truncated = truncate_to_tokens(long_cond.strip(), DISPATCH_USER_TEXT_MAX_TOKENS)
    assert truncated == f"yes, {filler}{suffix_in_budget}"
    assert is_also_new_grounded("send the summary", truncated) is True
    assert is_also_new_grounded("send the summary", long_cond) is False
    decisions2 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions2.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "send the summary"}]
    decisions2.choices = [{"answers": 1, "choice": "once"}]
    host2 = _host(hosts, tmp_path / "long_cond", server, decisions2)
    host2.brain._decision = LexicalDecisionModel(decisions2)
    cid2 = await _seed_waiting(host2)
    answered2: list[Any] = []

    async def answer2(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered2.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host2.brain, "answer", answer2)
    receipt2 = await host2.brain.dispatch(
        "yes, also send the summary",
        lanlan_name="Lan",
        user_text=long_cond,
        lang="en",
    )
    await host2.brain.settle()
    # Both also_new grounding failed and the raw permission reply exceeds DISPATCH_USER_TEXT_MAX_TOKENS,
    # so the permission answer itself fails closed without dispatching also_new.
    assert receipt2.kind == "unclear_answer"
    assert receipt2.also_receipt is None
    assert receipt2.also_new_not_dispatched is True
    assert answered2 == []
    assert len(await host2.ledger.select(lanlan_name="Lan")) == 1

    # Case 3: In-budget unconditional also_new inside a long utterance still dispatches normally.
    long_ok = f"yes, {filler}; also check Shanghai weather"
    decisions3 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions3.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"},
        {"does": "new"},
    ]
    decisions3.choices = [{"answers": 1, "choice": "once"}]
    host3 = _host(hosts, tmp_path / "long_ok", server, decisions3)
    host3.brain._decision = LexicalDecisionModel(decisions3)
    cid3 = await _seed_waiting(host3)
    answered3: list[Any] = []

    async def answer3(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered3.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host3.brain, "answer", answer3)
    receipt3 = await host3.brain.dispatch(
        "yes, also check Shanghai weather",
        lanlan_name="Lan",
        user_text=long_ok,
        lang="en",
    )
    await host3.brain.settle()
    assert receipt3.kind == "answered"
    assert receipt3.also_receipt is not None and receipt3.also_receipt.kind == "accepted"
    assert receipt3.also_new_not_dispatched is False
    assert len(answered3) == 1 and answered3[0][0] == cid3
    assert answered3[0][2]["also_new"] == "check Shanghai weather"

    # Case 4: An also_new clause that itself exceeds DISPATCH_USER_TEXT_MAX_TOKENS is refused rather
    # than dispatched truncated.
    huge_also = "check Shanghai weather for " + ("x" * (DISPATCH_USER_TEXT_MAX_TOKENS + 50))
    assert truncate_to_tokens(huge_also, DISPATCH_USER_TEXT_MAX_TOKENS) != huge_also
    decisions4 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions4.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": huge_also}]
    decisions4.choices = [{"answers": 1, "choice": "once"}]
    host4 = _host(hosts, tmp_path / "huge_also", server, decisions4)
    host4.brain._decision = LexicalDecisionModel(decisions4)
    cid4 = await _seed_waiting(host4)
    answered4: list[Any] = []

    async def answer4(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered4.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host4.brain, "answer", answer4)
    receipt4 = await host4.brain.dispatch(
        "yes, also check Shanghai weather",
        lanlan_name="Lan",
        user_text=f"yes; also {huge_also}",
        lang="en",
    )
    await host4.brain.settle()
    assert receipt4.kind == "unclear_answer"
    assert receipt4.also_receipt is None
    assert receipt4.also_new_not_dispatched is True
    assert answered4 == []
    assert len(await host4.ledger.select(lanlan_name="Lan")) == 1


async def test_also_new_with_other_active_routes_unlisted_stop_synonym_to_stop_and_renders_receipt(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.task_agents.types import is_also_new_grounded

    _weather(server)
    # Verify our chosen phrasing is NOT in the lexical stop-verb list, proving the classifier
    # routing in _dispatch_new_directly (not static lexicons) stops the other active task.
    utterance = "yes, and also wrap up the upload"
    assert is_also_new_grounded("wrap up the upload", utterance) is True

    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }

    async def _seed_two(host) -> tuple[str, str]:
        upload, _ = await host.ledger.create(
            id="c-upload",
            lanlan_name="Lan",
            title="upload large backup",
            dispatch_text="upload large backup",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(upload.id, "working")
        waiting, _ = await host.ledger.create(
            id="c-wait",
            lanlan_name="Lan",
            title="clean temp files",
            dispatch_text="clean temp files",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(waiting.id, "working")
        await host.ledger.transition(waiting.id, "waiting_user", pending_question=_json.dumps(question))
        return waiting.id, upload.id

    # Subcase A: Classifier reads the unlisted stop synonym as "stop" against the other active task.
    decisions = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "wrap up the upload"},
        {"does": "stop", "items": [2], "named": True},
    ]
    decisions.choices = [{"answers": 1, "choice": "once"}]
    host = _host(hosts, tmp_path / "stop_other", server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)
    wait_id, upload_id = await _seed_two(host)
    answered: list[Any] = []
    seen_under_way_active_ids: list[list[str]] = []
    seen_under_way_answerable: list[list[str]] = []
    orig_read = host.brain._decision.read_under_way

    async def spy_read(req: DecisionRequest):
        seen_under_way_active_ids.append([item.id for item in req.active])
        seen_under_way_answerable.append([item.id for item in req.answerable])
        return await orig_read(req)

    async def fake_answer(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host.brain._decision, "read_under_way", spy_read)
    monkeypatch.setattr(host.brain, "answer", fake_answer)

    receipt = await host.brain.dispatch(
        "yes, and also wrap up the upload",
        lanlan_name="Lan",
        user_text=utterance,
        lang="en",
    )
    await host.brain.settle()

    # Second under-way read sees all live active tasks (with answerable=[] so it never re-answers).
    assert len(seen_under_way_active_ids) == 2
    assert seen_under_way_active_ids[1] == [wait_id, upload_id]
    assert seen_under_way_answerable[1] == []
    assert len(answered) == 1 and answered[0][0] == wait_id
    assert receipt.kind == "answered"
    assert receipt.also_receipt is not None and receipt.also_receipt.kind == "stopped"
    assert [c.id for c in receipt.also_receipt.commissions] == [upload_id]
    assert receipt.also_new_not_dispatched is False
    # Upload commission was actually cancelled and NO new commission was filed.
    all_rows = await host.ledger.select(lanlan_name="Lan")
    assert len(all_rows) == 2
    upload_after = await host.ledger.get(upload_id)
    assert upload_after is not None and upload_after.status == "cancelled"
    # Combined answered+stopped receipt renders cleanly across all 8 languages.
    for lang in RECEIPT_TEXTS:
        rendered = receipt.text(lang)
        assert "clean temp files" in rendered
        assert "upload large backup" in rendered

    # Subcase B: Classifier reads also_new against other active task as ambiguous -> no new commission.
    decisions2 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions2.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "wrap up the upload"},
        {"does": "unsure", "items": [1], "named": False},
    ]
    decisions2.choices = [{"answers": 1, "choice": "once"}]
    host2 = _host(hosts, tmp_path / "ambig_other", server, decisions2)
    host2.brain._decision = LexicalDecisionModel(decisions2)
    _wait_id2, upload_id2 = await _seed_two(host2)
    monkeypatch.setattr(host2.brain, "answer", fake_answer)
    receipt2 = await host2.brain.dispatch(
        "yes, and also wrap up the upload",
        lanlan_name="Lan",
        user_text=utterance,
        lang="en",
    )
    await host2.brain.settle()
    assert receipt2.kind == "answered"
    assert receipt2.also_receipt is None
    assert receipt2.also_new_not_dispatched is True
    assert len(await host2.ledger.select(lanlan_name="Lan")) == 2
    upload_after2 = await host2.ledger.get(upload_id2)
    assert upload_after2 is not None and upload_after2.status == "working"

    # Subcase C: An unlisted stop synonym whose words overlap an active commission's title would
    # match ``find_duplicate`` if checked before ``triage()``; ``_dispatch_new_directly`` must run
    # ``triage()`` first so the active task is stopped rather than misclassified as a duplicate.
    from nekopower.host.decision import find_duplicate

    overlap_utterance = "yes, and also ditch upload archive to s3"
    assert is_also_new_grounded("ditch upload archive to s3", overlap_utterance) is True
    decisions3 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions3.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "ditch upload archive to s3"},
        {"does": "stop", "items": [2], "named": True},
    ]
    decisions3.choices = [{"answers": 1, "choice": "once"}]
    host3 = _host(hosts, tmp_path / "stop_overlap_dup", server, decisions3)
    host3.brain._decision = LexicalDecisionModel(decisions3)
    s3_upload, _ = await host3.ledger.create(
        id="c-s3-upload",
        lanlan_name="Lan",
        title="upload archive to s3",
        dispatch_text="upload archive to s3",
        source="dispatch",
        lang="en",
        route="task_agent",
    )
    await host3.ledger.transition(s3_upload.id, "working")
    s3_upload_live = await host3.ledger.get(s3_upload.id)
    assert s3_upload_live is not None
    assert (
        find_duplicate("ditch upload archive to s3", "ditch upload archive to s3", [s3_upload_live])
        is s3_upload_live
    )
    s3_wait, _ = await host3.ledger.create(
        id="c-s3-wait",
        lanlan_name="Lan",
        title="clean temp files",
        dispatch_text="clean temp files",
        source="dispatch",
        lang="en",
        route="task_agent",
    )
    await host3.ledger.transition(s3_wait.id, "working")
    await host3.ledger.transition(s3_wait.id, "waiting_user", pending_question=_json.dumps(question))
    answered3: list[Any] = []

    async def fake_answer3(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered3.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host3.brain, "answer", fake_answer3)
    receipt3 = await host3.brain.dispatch(
        overlap_utterance,
        lanlan_name="Lan",
        user_text=overlap_utterance,
        lang="en",
    )
    await host3.brain.settle()
    assert len(answered3) == 1 and answered3[0][0] == s3_wait.id
    assert receipt3.kind == "answered"
    assert receipt3.also_receipt is not None and receipt3.also_receipt.kind == "stopped"
    assert [c.id for c in receipt3.also_receipt.commissions] == [s3_upload.id]
    assert receipt3.also_new_not_dispatched is False
    s3_after = await host3.ledger.get(s3_upload.id)
    assert s3_after is not None and s3_after.status == "cancelled"
    assert len(await host3.ledger.select(lanlan_name="Lan")) == 2

    # Subcase D: Even when the just-answered commission is the ONLY live active commission,
    # an unlisted stop synonym in also_new (e.g. "discontinue the upload") still runs triage()
    # against live_active (with answerable=[]), stopping it instead of spawning a new commission.
    single_utterance = "yes, and also discontinue the upload"
    assert is_also_new_grounded("discontinue the upload", single_utterance) is True
    decisions4 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions4.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "discontinue the upload"},
        {"does": "stop", "items": [1], "named": True},
    ]
    decisions4.choices = [{"answers": 1, "choice": "once"}]
    host4 = _host(hosts, tmp_path / "stop_single_active", server, decisions4)
    host4.brain._decision = LexicalDecisionModel(decisions4)
    only_upload, _ = await host4.ledger.create(
        id="c-only-upload",
        lanlan_name="Lan",
        title="upload large backup",
        dispatch_text="upload large backup",
        source="dispatch",
        lang="en",
        route="task_agent",
    )
    await host4.ledger.transition(only_upload.id, "working")
    await host4.ledger.transition(only_upload.id, "waiting_user", pending_question=_json.dumps(question))
    answered4: list[Any] = []
    seen_single_reqs: list[tuple[list[str], list[str]]] = []
    orig_read4 = host4.brain._decision.read_under_way

    async def spy_read4(req: DecisionRequest):
        seen_single_reqs.append(([item.id for item in req.active], [item.id for item in req.answerable]))
        return await orig_read4(req)

    async def fake_answer4(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered4.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host4.brain._decision, "read_under_way", spy_read4)
    monkeypatch.setattr(host4.brain, "answer", fake_answer4)

    receipt4 = await host4.brain.dispatch(
        single_utterance,
        lanlan_name="Lan",
        user_text=single_utterance,
        lang="en",
    )
    await host4.brain.settle()
    assert len(seen_single_reqs) == 2
    assert seen_single_reqs[1] == ([only_upload.id], [])
    assert len(answered4) == 1 and answered4[0][0] == only_upload.id
    assert receipt4.kind == "answered"
    assert receipt4.also_receipt is not None and receipt4.also_receipt.kind == "stopped"
    assert [c.id for c in receipt4.also_receipt.commissions] == [only_upload.id]
    assert receipt4.also_new_not_dispatched is False
    only_after = await host4.ledger.get(only_upload.id)
    assert only_after is not None and only_after.status == "cancelled"
    assert len(await host4.ledger.select(lanlan_name="Lan")) == 1


async def test_permission_note_extraction_respects_explicit_empty_user_text_and_skips_oversized_note(
    server, hosts, tmp_path, monkeypatch
):
    from config.nekopower_settings import DISPATCH_USER_TEXT_MAX_TOKENS
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    monkeypatch.setattr("utils.tokenize._get_encoder", lambda *_args, **_kwargs: None)

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    mgr = host.task_agents
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="clean tmp", dispatch_text="clean tmp", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    mgr._sessions[commission.id] = _Session(commission.id)
    ask = PermissionAsk(category="run_command", key="rm -rf tmp", detail={"command": "rm -rf tmp"}, options=("once", "deny"))

    told: list[tuple[str, str]] = []

    async def spy_tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append((commission_id, text))
        return True

    monkeypatch.setattr(mgr, "tell", spy_tell)

    async def _run_perm_ask(answer_call) -> str:
        told.clear()
        asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
        await wait_until(lambda: mgr._sessions[commission.id].question is not None, what="question waiting")
        assert await answer_call() is True
        return await asyncio.wait_for(asking, 5)

    # 1. Direct user answer (user_text omitted -> None): extracts permission note from ``text``.
    res1 = await _run_perm_ask(lambda: mgr.answer(commission.id, "yes, only delete tmp", "once"))
    assert res1 == "once"
    assert told == [(commission.id, "only delete tmp")]

    # 2. Dispatched permission answer with explicit empty ``user_text=""``: must NOT fall back to ``text``.
    res2 = await _run_perm_ask(
        lambda: mgr.answer(commission.id, "the user agrees, only delete tmp files", "once", user_text="")
    )
    assert res2 == "once"
    assert told == []

    # 3. Short explicit ``user_text`` forwards the extracted note normally.
    res3 = await _run_perm_ask(
        lambda: mgr.answer(commission.id, "user approved", "once", user_text="yes, keep backups")
    )
    assert res3 == "once"
    assert told == [(commission.id, "keep backups")]

    # 4. Oversized permission note (> DISPATCH_USER_TEXT_MAX_TOKENS) skips tell() instead of truncating.
    oversized_note = "only delete " + ("x" * (DISPATCH_USER_TEXT_MAX_TOKENS + 50))
    res4 = await _run_perm_ask(
        lambda: mgr.answer(commission.id, "user approved", "once", user_text=f"yes, {oversized_note}")
    )
    assert res4 == "once"
    assert told == []

    # 5. End-to-end TaskBrain.dispatch with empty user_text="" explicitly passes user_text="" to answer()
    #    so callbacks.py never falls back to model dispatch_text.
    import json as _json

    from nekopower.host.decision import LexicalDecisionModel

    perm_q = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q-empty",
    }
    decisions_e = FakeDecisionLLM()
    decisions_e.under_way = [{"does": "answer", "items": [1], "named": False}]
    decisions_e.choices = [{"answers": 1, "choice": "once"}]
    host_e = _host(hosts, tmp_path / "empty_user_perm", server, decisions_e)
    host_e.brain._decision = LexicalDecisionModel(decisions_e)
    wait_c, _ = await host_e.ledger.create(
        id="c-perm-empty",
        lanlan_name="Lan",
        title="clean tmp",
        dispatch_text="clean tmp",
        source="dispatch",
        lang="en",
        route="task_agent",
    )
    await host_e.ledger.transition(wait_c.id, "working")
    await host_e.ledger.transition(wait_c.id, "waiting_user", pending_question=_json.dumps(perm_q))
    captured_answer: list[Any] = []

    async def spy_brain_answer(commission_id: str, text: str, **kwargs: Any) -> bool:
        captured_answer.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host_e.brain, "answer", spy_brain_answer)
    r_empty = await host_e.brain.dispatch(
        "the user agrees, only delete tmp files",
        lanlan_name="Lan",
        user_text="",
        lang="en",
    )
    await host_e.brain.settle()
    assert r_empty.kind == "answered"
    assert captured_answer == [
        ("c-perm-empty", "the user agrees, only delete tmp files", {"choice": "once", "question_id": "q-empty", "user_text": ""})
    ]


async def test_non_permission_stripped_answer_over_budget_requests_clarification(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from config.nekopower_settings import DISPATCH_USER_TEXT_MAX_TOKENS
    from nekopower.host.decision import LexicalDecisionModel

    monkeypatch.setattr("utils.tokenize._get_encoder", lambda *_args, **_kwargs: None)
    _weather(server)

    question = {"kind": "question", "question": "Which format should I export?", "id": "q1"}

    async def _seed_q(host) -> str:
        item, _ = await host.ledger.create(
            id="c-q",
            lanlan_name="Lan",
            title="export report",
            dispatch_text="export report",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(item.id, "working")
        await host.ledger.transition(item.id, "waiting_user", pending_question=_json.dumps(question))
        return item.id

    # Oversized non-permission answer + also_new: stripped answer exceeds DISPATCH_USER_TEXT_MAX_TOKENS
    # so TaskBrain must request clarification instead of delivering a truncated answer or dispatching also_new.
    long_answer = "background " + ("b" * (DISPATCH_USER_TEXT_MAX_TOKENS + 50)) + " use CSV"
    decisions1 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions1.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"}]
    host1 = _host(hosts, tmp_path / "over_budget_q", server, decisions1)
    host1.brain._decision = LexicalDecisionModel(decisions1)
    await _seed_q(host1)
    answered1: list[Any] = []

    async def fake_answer1(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered1.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host1.brain, "answer", fake_answer1)
    receipt1 = await host1.brain.dispatch(
        "use CSV; also check Shanghai weather",
        lanlan_name="Lan",
        user_text=f"{long_answer}; also check Shanghai weather",
        lang="en",
    )
    await host1.brain.settle()
    assert receipt1.kind == "ambiguous"
    assert receipt1.also_new_not_dispatched is True
    assert answered1 == []
    assert len(await host1.ledger.select(lanlan_name="Lan")) == 1

    # Normal in-budget non-permission answer + also_new delivers stripped answer and dispatches also_new.
    decisions2 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions2.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"},
        {"does": "new"},
    ]
    host2 = _host(hosts, tmp_path / "in_budget_q", server, decisions2)
    host2.brain._decision = LexicalDecisionModel(decisions2)
    qid2 = await _seed_q(host2)
    answered2: list[Any] = []

    async def fake_answer2(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered2.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host2.brain, "answer", fake_answer2)
    receipt2 = await host2.brain.dispatch(
        "Use CSV; also check Shanghai weather",
        lanlan_name="Lan",
        user_text="Use CSV; also check Shanghai weather",
        lang="en",
    )
    await host2.brain.settle()
    assert receipt2.kind == "answered"
    assert answered2 == [(qid2, "Use CSV", {"choice": None, "question_id": "q1"})]
    assert receipt2.also_receipt is not None and receipt2.also_receipt.kind == "accepted"
    assert receipt2.also_new_not_dispatched is False


async def test_also_new_triage_duplicate_rechecks_live_ledger_and_files_when_finished(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel, Triage

    _weather(server)
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["once", "deny"],
        "id": "q1",
    }

    async def _seed(host) -> tuple[str, str]:
        other, _ = await host.ledger.create(
            id="c-weather",
            lanlan_name="Lan",
            title="check Shanghai weather",
            dispatch_text="check Shanghai weather",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(other.id, "working")
        waiting, _ = await host.ledger.create(
            id="c-wait",
            lanlan_name="Lan",
            title="clean temp files",
            dispatch_text="clean temp files",
            source="dispatch",
            lang="en",
            route="task_agent",
        )
        await host.ledger.transition(waiting.id, "working")
        await host.ledger.transition(waiting.id, "waiting_user", pending_question=_json.dumps(question))
        return waiting.id, other.id

    # Subcase A: Other active commission finishes while also_new triage is in flight;
    # _dispatch_new_directly must re-check live ledger and file a fresh commission instead
    # of returning a stale duplicate receipt.
    decisions1 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions1.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"}]
    decisions1.choices = [{"answers": 1, "choice": "once"}]
    host1 = _host(hosts, tmp_path / "dup_finished_midflight", server, decisions1)
    host1.brain._decision = LexicalDecisionModel(decisions1)
    wait_id1, weather_id1 = await _seed(host1)
    orig_triage1 = host1.brain._decision.triage
    triage_calls1 = 0

    async def spy_triage1(req: DecisionRequest) -> Triage:
        nonlocal triage_calls1
        triage_calls1 += 1
        if triage_calls1 == 2:
            # Target finishes while the second triage awaits the classifier.
            await host1.ledger.transition(weather_id1, "done")
            return Triage(kind="duplicate", targets=[weather_id1], model_calls=1)
        return await orig_triage1(req)

    answered1: list[Any] = []

    async def fake_answer1(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered1.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host1.brain._decision, "triage", spy_triage1)
    monkeypatch.setattr(host1.brain, "answer", fake_answer1)

    receipt1 = await host1.brain.dispatch(
        "yes, and also check Shanghai weather",
        lanlan_name="Lan",
        user_text="yes, and also check Shanghai weather",
        lang="en",
    )
    await host1.brain.settle()
    assert triage_calls1 == 2
    assert len(answered1) == 1 and answered1[0][0] == wait_id1
    assert receipt1.kind == "answered"
    assert receipt1.also_receipt is not None and receipt1.also_receipt.kind == "accepted"
    assert receipt1.also_new_not_dispatched is False
    assert receipt1.also_receipt.model_calls >= 1
    assert receipt1.model_calls >= 3
    all_rows1 = await host1.ledger.select(lanlan_name="Lan")
    assert len(all_rows1) == 3
    new_commission1 = receipt1.also_receipt.first
    assert new_commission1 is not None and new_commission1.id != weather_id1
    fresh_new1 = await host1.ledger.get(new_commission1.id)
    assert fresh_new1 is not None and fresh_new1.status == "done"

    # Subcase B: Other active commission is still working after triage -> returns duplicate normally.
    decisions2 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions2.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"}]
    decisions2.choices = [{"answers": 1, "choice": "once"}]
    host2 = _host(hosts, tmp_path / "dup_still_running", server, decisions2)
    host2.brain._decision = LexicalDecisionModel(decisions2)
    wait_id2, weather_id2 = await _seed(host2)
    orig_triage2 = host2.brain._decision.triage
    triage_calls2 = 0

    async def spy_triage2(req: DecisionRequest) -> Triage:
        nonlocal triage_calls2
        triage_calls2 += 1
        if triage_calls2 == 2:
            return Triage(kind="duplicate", targets=[weather_id2], model_calls=1)
        return await orig_triage2(req)

    answered2: list[Any] = []

    async def fake_answer2(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered2.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host2.brain._decision, "triage", spy_triage2)
    monkeypatch.setattr(host2.brain, "answer", fake_answer2)

    receipt2 = await host2.brain.dispatch(
        "yes, and also check Shanghai weather",
        lanlan_name="Lan",
        user_text="yes, and also check Shanghai weather",
        lang="en",
    )
    await host2.brain.settle()
    assert triage_calls2 == 2
    assert len(answered2) == 1 and answered2[0][0] == wait_id2
    assert receipt2.kind == "answered"
    assert receipt2.also_receipt is not None and receipt2.also_receipt.kind == "duplicate"
    assert [c.id for c in receipt2.also_receipt.commissions] == [weather_id2]
    assert receipt2.also_new_not_dispatched is False
    assert len(await host2.ledger.select(lanlan_name="Lan")) == 2

    # Subcase C: Secondary triage fails/times out on a distinct new task ("summarize quarterly metrics")
    # with no local plugin match and task_agent_available=False so real read_under_way produces
    # unread=True -> skip_probe_on_unread short-circuits probe() (0 probe/coarse calls), primary
    # answer delivers, no new commission is filed, and also_new_not_dispatched=True is reported.
    decisions3 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Beijing"})])
    decisions3.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "summarize quarterly metrics"},
        RuntimeError("under-way timeout"),
    ]
    decisions3.choices = [{"answers": 1, "choice": "once"}]
    host3 = _host(hosts, tmp_path / "triage_unread_refuses_new", server, decisions3)
    host3.brain._decision = LexicalDecisionModel(decisions3)
    host3.brain._task_agents = None
    wait_id3, _weather_id3 = await _seed(host3)
    orig_triage3 = host3.brain._decision.triage
    orig_probe3 = host3.brain._decision.probe
    seen_triages3: list[Triage] = []
    probe_calls3 = 0

    async def spy_triage3(req: DecisionRequest) -> Triage:
        res = await orig_triage3(req)
        seen_triages3.append(res)
        return res

    async def spy_probe3(req: DecisionRequest, *, ask_model: bool = True) -> Triage:
        nonlocal probe_calls3
        probe_calls3 += 1
        return await orig_probe3(req, ask_model=ask_model)

    answered3: list[Any] = []

    async def fake_answer3(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered3.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host3.brain._decision, "triage", spy_triage3)
    monkeypatch.setattr(host3.brain._decision, "probe", spy_probe3)
    monkeypatch.setattr(host3.brain, "answer", fake_answer3)

    receipt3 = await host3.brain.dispatch(
        "yes, and also summarize quarterly metrics",
        lanlan_name="Lan",
        user_text="yes, and also summarize quarterly metrics",
        lang="en",
    )
    await host3.brain.settle()
    assert len(seen_triages3) == 2
    assert seen_triages3[1].kind == "new" and seen_triages3[1].unread is True
    assert probe_calls3 == 0
    assert "coarse" not in decisions3.tiers()
    assert len(answered3) == 1 and answered3[0][0] == wait_id3
    assert receipt3.kind == "answered"
    assert receipt3.also_receipt is None
    assert receipt3.also_new_not_dispatched is True
    assert len(await host3.ledger.select(lanlan_name="Lan")) == 2

    # Verify a normal readable secondary triage ("does": "new") still invokes probe() normally.
    decisions3_ok = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Beijing"})])
    decisions3_ok.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "check Beijing weather"},
        {"does": "new"},
    ]
    decisions3_ok.choices = [{"answers": 1, "choice": "once"}]
    host3_ok = _host(hosts, tmp_path / "triage_readable_probes_new", server, decisions3_ok)
    host3_ok.brain._decision = LexicalDecisionModel(decisions3_ok)
    await _seed(host3_ok)
    orig_probe3_ok = host3_ok.brain._decision.probe
    probe_calls3_ok = 0

    async def spy_probe3_ok(req: DecisionRequest, *, ask_model: bool = True) -> Triage:
        nonlocal probe_calls3_ok
        probe_calls3_ok += 1
        return await orig_probe3_ok(req, ask_model=ask_model)

    monkeypatch.setattr(host3_ok.brain._decision, "probe", spy_probe3_ok)
    monkeypatch.setattr(host3_ok.brain, "answer", fake_answer3)
    receipt3_ok = await host3_ok.brain.dispatch(
        "yes, and also check Beijing weather",
        lanlan_name="Lan",
        user_text="yes, and also check Beijing weather",
        lang="en",
    )
    await host3_ok.brain.settle()
    assert probe_calls3_ok == 1
    assert receipt3_ok.kind == "answered"
    assert receipt3_ok.also_receipt is not None and receipt3_ok.also_receipt.kind == "accepted"

    # Subcase D1: Secondary triage returns unread=True AND finds a still-running duplicate
    # ("check Shanghai weather") -> preserves the live duplicate receipt with unread=True.
    decisions4 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions4.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"},
        RuntimeError("under-way timeout"),
    ]
    decisions4.choices = [{"answers": 1, "choice": "once"}]
    host4 = _host(hosts, tmp_path / "triage_unread_live_dup", server, decisions4)
    host4.brain._decision = LexicalDecisionModel(decisions4)
    wait_id4, weather_id4 = await _seed(host4)
    orig_triage4 = host4.brain._decision.triage
    seen_triages4: list[Triage] = []

    async def spy_triage4(req: DecisionRequest) -> Triage:
        res = await orig_triage4(req)
        seen_triages4.append(res)
        return res

    answered4: list[Any] = []

    async def fake_answer4(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered4.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host4.brain._decision, "triage", spy_triage4)
    monkeypatch.setattr(host4.brain, "answer", fake_answer4)

    receipt4 = await host4.brain.dispatch(
        "yes, and also check Shanghai weather",
        lanlan_name="Lan",
        user_text="yes, and also check Shanghai weather",
        lang="en",
    )
    await host4.brain.settle()
    assert len(seen_triages4) == 2
    assert seen_triages4[1].kind == "duplicate" and seen_triages4[1].unread is True
    assert len(answered4) == 1 and answered4[0][0] == wait_id4
    assert receipt4.kind == "answered"
    assert receipt4.also_receipt is not None and receipt4.also_receipt.kind == "duplicate"
    assert receipt4.also_receipt.unread is True
    assert [c.id for c in receipt4.also_receipt.commissions] == [weather_id4]
    assert receipt4.also_new_not_dispatched is False
    assert len(await host4.ledger.select(lanlan_name="Lan")) == 2

    # Subcase D2: Secondary triage returns unread=True with duplicate targeting a commission
    # that finishes before the live ledger re-check -> never probes or files a new commission.
    decisions5 = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    decisions5.under_way = [
        {"does": "answer", "items": [1], "named": False, "also_new": "check Shanghai weather"},
        RuntimeError("under-way timeout"),
    ]
    decisions5.choices = [{"answers": 1, "choice": "once"}]
    host5 = _host(hosts, tmp_path / "triage_unread_ended_dup", server, decisions5)
    host5.brain._decision = LexicalDecisionModel(decisions5)
    wait_id5, weather_id5 = await _seed(host5)
    orig_triage5 = host5.brain._decision.triage
    seen_triages5: list[Triage] = []

    async def spy_triage5(req: DecisionRequest) -> Triage:
        res = await orig_triage5(req)
        seen_triages5.append(res)
        if len(seen_triages5) == 2:
            await host5.ledger.transition(weather_id5, "done")
        return res

    answered5: list[Any] = []

    async def fake_answer5(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered5.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host5.brain._decision, "triage", spy_triage5)
    monkeypatch.setattr(host5.brain, "answer", fake_answer5)

    receipt5 = await host5.brain.dispatch(
        "yes, and also check Shanghai weather",
        lanlan_name="Lan",
        user_text="yes, and also check Shanghai weather",
        lang="en",
    )
    await host5.brain.settle()
    assert len(seen_triages5) == 2
    assert seen_triages5[1].kind == "duplicate" and seen_triages5[1].unread is True
    assert len(answered5) == 1 and answered5[0][0] == wait_id5
    assert receipt5.kind == "answered"
    assert receipt5.also_receipt is None
    assert receipt5.also_new_not_dispatched is True
    assert len(await host5.ledger.select(lanlan_name="Lan")) == 2


async def test_pre_grounding_budget_skips_heavy_checks_on_32kb_paste_in_first_round_and_callbacks(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, Triage
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents import callbacks as task_agent_callbacks
    from nekopower.host.task_agents import types as task_agent_types
    from nekopower.host.task_agents.types import _Session

    log_line = "2026-12-01 10:00:00 INFO worker.task_runner step=42 status=ok latency_ms=13 msg=processed batch\n"
    paste_32k = "Yes, allow it.\n" + (log_line * 350) + "\nAlso check the weather in Tokyo."
    assert len(paste_32k.encode("utf-8")) >= 32 * 1024

    heavy_calls: list[str] = []

    def forbid_grounded(*_args, **_kwargs):
        heavy_calls.append("is_also_new_grounded")
        raise AssertionError("is_also_new_grounded must be skipped for >budget paste")

    def forbid_verbatim(*_args, **_kwargs):
        heavy_calls.append("extract_verbatim_also_new_text")
        raise AssertionError("extract_verbatim_also_new_text must be skipped for >budget paste")

    def forbid_note(*_args, **_kwargs):
        heavy_calls.append("extract_permission_note")
        raise AssertionError("extract_permission_note must be skipped for >budget paste")

    def forbid_has_unprotected_deferred(*_args, **_kwargs):
        heavy_calls.append("has_unprotected_deferred_also_new_clause")
        raise AssertionError("has_unprotected_deferred_also_new_clause must be skipped for >budget paste")

    monkeypatch.setattr(task_agent_types, "is_also_new_grounded", forbid_grounded)
    monkeypatch.setattr(task_agent_types, "extract_verbatim_also_new_text", forbid_verbatim)
    monkeypatch.setattr(task_agent_types, "extract_permission_note", forbid_note)
    monkeypatch.setattr(
        task_agent_types, "has_unprotected_deferred_also_new_clause", forbid_has_unprotected_deferred
    )
    monkeypatch.setattr(task_agent_callbacks, "extract_permission_note", forbid_note)

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    mgr = host.task_agents
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="run build", dispatch_text="run build", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    perm_q = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "npm run build"},
        "options": ["once", "deny"],
        "id": "q-32k",
    }
    await host.ledger.transition(commission.id, "waiting_user", pending_question=_json.dumps(perm_q))

    # 1. _first_round secondary grounding rejects 32KB paste before heavy text scanning.
    answered: list[Any] = []

    async def fake_answer(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    async def fake_triage(_req: DecisionRequest) -> Triage:
        return Triage(
            kind="answer",
            targets=[commission.id],
            choice="once",
            also_new="check the weather in Tokyo",
            model_calls=2,
        )

    monkeypatch.setattr(host.brain._decision, "triage", fake_triage)
    monkeypatch.setattr(host.brain, "answer", fake_answer)

    receipt = await host.brain.dispatch(
        "yes, also check the weather in Tokyo",
        lanlan_name="Lan",
        user_text=paste_32k,
        lang="en",
    )

    # 2. _dispatch_new_directly also fast-rejects 32KB paste before verbatim extraction.
    direct_receipt = await host.brain._dispatch_new_directly(
        "check the weather in Tokyo",
        lanlan_name="Lan",
        conversation_id=None,
        lang="en",
        source="dispatch",
        generation=host.brain._dispatch_generation,
        source_message_ref=None,
        input_mode="text",
        base_request=DecisionRequest(
            dispatch_text="check the weather in Tokyo",
            user_text=paste_32k,
            raw_user_text=paste_32k,
        ),
    )

    # 3. callbacks.ask_permission skips extract_permission_note on 32KB paste (with & without also_new).
    await host.ledger.transition(commission.id, "working")
    mgr._sessions[commission.id] = _Session(commission.id)
    ask = PermissionAsk(
        category="run_command", key="npm run build", detail={"command": "npm run build"}, options=("once", "deny")
    )
    told: list[tuple[str, str]] = []

    async def spy_tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append((commission_id, text))
        return True

    monkeypatch.setattr(mgr, "tell", spy_tell)

    for also_val in ("check the weather in Tokyo", ""):
        asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
        await wait_until(lambda: mgr._sessions[commission.id].question is not None, what="question waiting")
        assert (
            await mgr.answer(
                commission.id,
                "user approved",
                "once",
                user_text=paste_32k,
                also_new=also_val,
            )
            is True
        )
        assert await asyncio.wait_for(asking, 5) == "once"

    assert heavy_calls == []
    assert len(answered) == 1 and answered[0][0] == commission.id
    assert answered[0][2].get("user_text") == ""
    assert receipt.kind == "answered"
    assert receipt.also_receipt is None
    assert receipt.also_new_not_dispatched is True
    assert direct_receipt.kind == "nothing_active"
    assert told == []


def test_extract_permission_note_english_scope_only_phrases_and_spanish_y_preservation():
    from nekopower.host.task_agents.types import extract_permission_note

    for pure in (
        "Yes, do it.",
        "yes go ahead and run it",
        "y",
        "Y.",
        "ok, run it",
        "yes, go ahead and do it",
        "please do it",
        "yes, please run it",
    ):
        assert extract_permission_note(pure) == "", f"expected empty note for pure reply {pure!r}"

    assert extract_permission_note("Yes, do it on staging only") == "do it on staging only"
    assert extract_permission_note("Yes, run it in dry-run mode") == "run it in dry-run mode"
    assert extract_permission_note("sí, y solo en modo lectura") == "y solo en modo lectura"
    assert extract_permission_note("si, y no borres respaldos") == "y no borres respaldos"


async def test_visible_query_commissions_caps_recent_select_limit(server, hosts, tmp_path, monkeypatch):
    from config.nekopower_settings import QUERY_LEDGER_ROWS

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    orig_select = host.ledger.select
    seen_calls: list[dict[str, Any]] = []

    async def spy_select(**criteria: Any):
        seen_calls.append(dict(criteria))
        return await orig_select(**criteria)

    monkeypatch.setattr(host.ledger, "select", spy_select)

    await host.query("", lanlan_name="Lan", lang="en")
    await host.query("", lanlan_name="Lan", lang="en", commission_id="abcdef")

    expected_limit = max(512, QUERY_LEDGER_ROWS * 32)
    recent_calls = [call for call in seen_calls if call.get("lanlan_name") == "Lan" and "updated_since" in call]
    active_calls = [call for call in seen_calls if call.get("lanlan_name") == "Lan" and "updated_since" not in call]
    assert len(recent_calls) == 2
    assert all(call.get("limit") == expected_limit for call in recent_calls)
    assert len(active_calls) == 2
    assert all("limit" not in call for call in active_calls)


async def test_permission_rejected_also_new_fails_closed_on_unprotected_clauses_while_preserving_constraints(
    server, hosts, tmp_path, monkeypatch
):
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import (
        _Session,
        _has_sov_restrictive_particle,
        has_unprotected_deferred_also_new_clause,
        is_also_new_grounded,
    )

    decisions = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)
    mgr = host.task_agents

    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="clean tmp", dispatch_text="clean tmp", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    mgr._sessions[commission.id] = _Session(commission.id)
    ask = PermissionAsk(category="run_command", key="rm -rf tmp", detail={"command": "rm -rf tmp"}, options=("once", "deny"))

    told: list[tuple[str, str]] = []

    async def spy_tell(cid: str, note: str, **_kwargs: Any) -> bool:
        told.append((cid, note))
        return True

    monkeypatch.setattr(mgr, "tell", spy_tell)

    async def _run_allowed_case(user_reply: str, rewritten_also_new: str):
        told.clear()
        decisions.under_way = [
            {"does": "answer", "items": [1], "named": False, "also_new": rewritten_also_new}
        ]
        decisions.choices = [{"answers": 1, "choice": "once"}]
        asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
        waiting_row = await wait_status(host, commission.id, "waiting_user")

        async def _req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
            return DecisionRequest(
                dispatch_text=user_reply,
                user_text=user_reply,
                raw_user_text=user_reply,
                active=[waiting_row],
                plugins=await host.registry.plugins(),
                task_agent_available=True,
            )

        monkeypatch.setattr(host.brain, "_request", _req)
        receipt = await host.brain._first_round(user_reply, user_reply, "Lan", None, "en", "dispatch")
        resolved = await asyncio.wait_for(asking, 5)
        await host.brain.settle()
        return receipt, resolved, list(told)

    async def _run_fail_closed_case(user_reply: str, rewritten_also_new: str):
        told.clear()
        decisions.under_way = [
            {"does": "answer", "items": [1], "named": False, "also_new": rewritten_also_new}
        ]
        decisions.choices = [{"answers": 1, "choice": "once"}]
        asking = asyncio.ensure_future(mgr.ask_permission(commission.id, ask))
        waiting_row = await wait_status(host, commission.id, "waiting_user")

        async def _req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
            return DecisionRequest(
                dispatch_text=user_reply,
                user_text=user_reply,
                raw_user_text=user_reply,
                active=[waiting_row],
                plugins=await host.registry.plugins(),
                task_agent_available=True,
            )

        monkeypatch.setattr(host.brain, "_request", _req)
        receipt = await host.brain._first_round(user_reply, user_reply, "Lan", None, "en", "dispatch")
        await host.brain.settle()
        still_waiting = not asking.done()
        seen_told = list(told)
        assert await mgr.answer(commission.id, "deny", "deny") is True
        assert await asyncio.wait_for(asking, 5) == "deny"
        return receipt, still_waiting, seen_told

    # 1. Open-set positive safety instructions and unsplit side tasks fail closed (ambiguous):
    #    permission is NOT prematurely approved, zero side tasks leak to tell(), and zero safety
    #    constraints are silently stripped.
    for fail_reply, model_also in (
        # Positive safety instructions (open set) with paraphrased / ungrounded also_new
        ("yes, also make sure to keep the logs", "keep the logs"),
        ("yes, also ask me before deleting anything", "confirm before deleting"),
        ("yes, plus please be careful with the prod folder", "handle prod folder carefully"),
        ("yes, also back up the database first", "back up the database"),
        ("可以，另外记得先备份数据库", "备份数据库"),
        # Pure approval + unsplit side task or mixed constraint + unsplit side task
        ("Yes; also read the report", "summarize the report"),
        ("Yes. By the way, read the report", "summarize the report"),
        ("yes, only delete tmp files; also read the report", "summarize the report"),
        ("yes, also delete only tmp files; also read the report", "summarize the report"),
        ("yes, also make sure not to delete backups; also read the report", "summarize the report"),
        ("Yes; also read the 'not found' report", "summarize the report"),
        ("Yes; also don't forget to read the report", "summarize the report"),
        ("好，顺便别忘了读一下报告", "总结报告"),
        ("はい、ついでにレポートを読むのを忘れないで", "レポートを要約して"),
        ("はい、ついでに「消さない」について調べるのを忘れないで", "レポートを要約して"),
        ("네, 아참 보고서 읽는 거 잊지 마", "보고서 요약해"),
        ("네, 또 우유 사는 거 잊지 말고", "우유 사기"),
        ("好，顺便画一只猫", "画一幅猫的画"),
        ("好，顺便识别这张图", "分析图片内容"),
        ("네, 아참 안내서 읽어줘", "안내서 요약해"),
    ):
        assert has_unprotected_deferred_also_new_clause(fail_reply) is True, fail_reply
        r_fc, still_waiting, told_fc = await _run_fail_closed_case(fail_reply, model_also)
        assert r_fc.kind == "ambiguous", (fail_reply, r_fc)
        assert r_fc.also_receipt is None, (fail_reply, r_fc)
        assert r_fc.also_new_not_dispatched is True, (fail_reply, r_fc)
        assert still_waiting is True, fail_reply
        assert told_fc == [], (fail_reply, told_fc)

    # 2. Protected safety constraints with ungrounded also_new still approve and forward verbatim notes.
    for reply, expected_substr in (
        ("yes, only delete tmp files", "only delete tmp files"),
        ("yes, also don't delete backups", "don't delete backups"),
        ("yes, also only touch tmp", "only touch tmp"),
        ("yes, also keep work reminders", "keep work reminders"),
        ("Yes; also mount read-only", "mount read-only"),
        ("Yes; alias rm='rm -i'", "alias rm='rm -i'"),
        ("네, 또 tmp 파일만을 삭제해", "tmp 파일만을 삭제해"),
        ("네, 또 백업은 지우지 말고", "백업은 지우지 말고"),
        ("네, 또 백업 안 지우는 거 잊지 말고", "백업 안 지우는 거 잊지 말고"),
        ("はい、ついでに「tmp」だけ消して", "「tmp」だけ消して"),
        ("はい、ついでにバックアップを消さないことを忘れないで", "バックアップを消さないことを忘れないで"),
        ("네, 아참 백업 지우지 않는 거 잊지 마", "백업 지우지 않는 거 잊지 마"),
    ):
        assert has_unprotected_deferred_also_new_clause(reply) is False, reply
        r_safe, res_safe, told_safe = await _run_allowed_case(reply, "clear all reminders")
        assert res_safe == "once", (reply, res_safe)
        assert r_safe.kind == "answered", (reply, r_safe)
        assert r_safe.also_receipt is None, (reply, r_safe)
        assert r_safe.also_new_not_dispatched is True, (reply, r_safe)
        assert len(told_safe) == 1 and told_safe[0][0] == commission.id, (reply, told_safe)
        assert expected_substr in told_safe[0][1], (reply, told_safe)

    # 3. Direct predicate coverage: chained bare bridges, multilingual embedded constraints,
    #    and reminder-wrapped safety constraints across all 8 languages.
    for unprotected_sample in (
        "Yes; also read the report; only delete tmp files; also check the weather",
        "好，只删 tmp，顺便查一下天气",
        "好，顺便读一下报告",
        "Yes. By the way, also, read the report",
        "好。顺便，另外，读一下报告",
        "はい。ちなみに、あとレポートを読んで",
        "네. 아참, 또 보고서 읽어줘",
        "好，也确保不要删备份；另外顺便读一下报告",
        "好，顺便确保不要删备份；另外读一下报告",
        "好，也确保仅删除 tmp；顺便查一下天气",
        "好，顺便确保仅删除 tmp；另外查一下天气",
        "はい、あと絶対にバックアップを消さないで；ついでにレポートを読んで",
        "はい、あと削除しないで確認して；ついでにレポートを読んで",
        "はい、ついでにバックアップを消さないことを忘れないで；あとレポートを読んで",
        "네, 그리고 백업은 절대 삭제하지 마; 아참 보고서 읽어줘",
        "네, 아참 백업은 안 지워도 돼; 또 보고서 읽어줘",
        "네, 아참 백업 지우지 않는 거 잊지 마; 또 보고서 읽어줘",
        "Yes; also mount read-only; also read the report",
    ):
        assert has_unprotected_deferred_also_new_clause(unprotected_sample) is True, unprotected_sample

    for protected_only_sample in (
        "好，另外别动备份",
        "好，顺便确保不要删备份",
        "好，顺便确保仅删除 tmp",
        "はい、あと削除しないで確認して",
        "네, 아참 백업은 안 지워도 돼",
        "Yes. By the way, also don't delete backups",
        "Yes. By the way, also, don't delete backups",
        "Yes. By the way, also only touch tmp",
        "Yes. By the way, also keep work reminders",
        "好。顺便，也别删备份",
        "好。另外，也只删 tmp",
        "好。另外，也別刪備份",
        "はい。ちなみに、あとtmpだけ消して",
        "はい。ちなみに、あと「tmp」だけ消して",
        "네. 아참, 또 tmp만 삭제해",
        "Да. Кстати, еще не удаляй бэкапы",
        "Sí. Por cierto, también no borres las copias",
        "Sim. Aliás, também não apague os backups",
        "Yes; also don't forget to keep backups",
        "Yes; also don't forget to preserve logs",
        "Yes; also don't forget to skip prod",
        "Yes; also don't forget to delete only tmp files",
        "Yes; also don't forget to make sure not to delete backups",
        "Yes. By the way, also don't forget to keep backups",
        "好，顺便别忘了只删 tmp",
        "好，顺便别忘了别删备份",
        "好，顺便别忘了保留备份",
        "好，顺便別忘了別刪備份",
        "Да, заодно не забудь сохранить бэкапы",
        "Sí, además no te olvides de conservar las copias",
        "Sim, além disso não se esqueça de manter os backups",
        "はい、ついでにバックアップを残すのを忘れないで",
        "네, 아참 백업 남겨두는 거 잊지 마",
        "네, 아참 백업 보존하는 거 잊지 마",
    ):
        assert has_unprotected_deferred_also_new_clause(protected_only_sample) is False, protected_only_sample

    # 4. English shell `alias` command must never collide with Portuguese "aliás".
    assert is_also_new_grounded("rm='rm -i'", "Yes; alias rm='rm -i'") is False

    # 5. SOV restrictive particles: quoted targets + Korean case/auxiliary particles after "만"
    #    match, while particles inside quotes, after spaces, or inside ordinary words stay False.
    for sov_match in (
        "tmpだけ消して",
        "「tmp」だけ消して",
        "「tmp」のみ残して",
        '"tmp"だけ消して',
        "'tmp'만 삭제해",
        "`tmp`だけ消して",
        "tmp 파일만을 삭제해",
        "tmp 파일만은 남겨줘",
        "tmp 폴더만으로 제한해",
        "'tmp'만을 삭제해",
        "tmp 파일만이라도 남겨줘",
    ):
        assert _has_sov_restrictive_particle(sov_match) is True, sov_match
    for sov_non_match in (
        "「tmpだけ消して」",
        "「tmp」 だけ",
        "만들다",
        "만나다",
        "설명서만큼",
        "만족",
        "만약",
        "천만원",
        "일만이천",
    ):
        assert _has_sov_restrictive_particle(sov_non_match) is False, sov_non_match

    # 6. Verbatim grounding parity: reminder-wrapped safety constraints rejected across EN/ZH/JA/KO,
    #    while ordinary reminder side tasks (including Korean "잊지 말고") remain grounded.
    for blocked_also, blocked_source in (
        ("don't forget to keep backups", "Yes; also don't forget to keep backups"),
        ("don't forget to delete only tmp files", "Yes; also don't forget to delete only tmp files"),
        ("don't forget to make sure not to delete backups", "Yes; also don't forget to make sure not to delete backups"),
        ("别忘了只删 tmp", "好，顺便别忘了只删 tmp"),
        ("别忘了别删备份", "好，顺便别忘了别删备份"),
        ("バックアップを残すのを忘れないで", "はい、ついでにバックアップを残すのを忘れないで"),
        ("バックアップを消さないことを忘れないで", "はい、ついでにバックアップを消さないことを忘れないで"),
        ("백업 남겨두는 거 잊지 마", "네, 아참 백업 남겨두는 거 잊지 마"),
        ("백업 지우지 않는 거 잊지 마", "네, 아참 백업 지우지 않는 거 잊지 마"),
        ("백업 안 지우는 거 잊지 말고", "네, 또 백업 안 지우는 거 잊지 말고"),
    ):
        assert is_also_new_grounded(blocked_also, blocked_source) is False, (blocked_also, blocked_source)

    for allowed_also, allowed_source in (
        ("don't forget to read the report", "Yes; also don't forget to read the report"),
        ("别忘了读一下报告", "好，顺便别忘了读一下报告"),
        ("レポートを読むのを忘れないで", "はい、ついでにレポートを読むのを忘れないで"),
        ("「消さない」について調べるのを忘れないで", "はい、ついでに「消さない」について調べるのを忘れないで"),
        ("보고서 읽는 거 잊지 마", "네, 아참 보고서 읽는 거 잊지 마"),
        ("우유 사는 거 잊지 말고", "네, 또 우유 사는 거 잊지 말고"),
    ):
        assert is_also_new_grounded(allowed_also, allowed_source) is True, (allowed_also, allowed_source)

    assert len(await host.ledger.select(lanlan_name="Lan")) == 1


def test_split_coordinated_clauses_single_pass_longest_match_quotes_paths_and_many_ands(monkeypatch):
    from nekopower.host.task_agents import types as task_agent_types
    from nekopower.host.task_agents.types import _split_coordinated_clauses_with_sep

    # Longest coordinator wins at the same start offset ("and then" over "and", "y después" over "y").
    assert _split_coordinated_clauses_with_sep("foo and then bar") == [
        ("", "foo"),
        ("and then", "bar"),
    ]
    assert _split_coordinated_clauses_with_sep("revisar logs y después avisar") == [
        ("", "revisar logs"),
        ("y después", "avisar"),
    ]

    # Quoted and bracketed coordinators stay intact (depth > 0 ignored).
    assert _split_coordinated_clauses_with_sep('inspect "a and b" and (c and d) and e') == [
        ("", 'inspect "a and b"'),
        ("and", "(c and d)"),
        ("and", "e"),
    ]

    # Filename/path joiner boundaries (-, /, \, ., _) are never split on ASCII coordinators.
    assert _split_coordinated_clauses_with_sep("check a-and-b and a/and/b and a.and.b and a_and_b and final") == [
        ("", "check a-and-b"),
        ("and", "a/and/b"),
        ("and", "a.and.b"),
        ("and", "a_and_b"),
        ("and", "final"),
    ]

    # Adjacent repeated coordinators preserve the second one as clause start (matching raw_s == 0 rule).
    assert _split_coordinated_clauses_with_sep("foo, and, and bar") == [
        ("", "foo"),
        ("and", "and bar"),
    ]

    # Many-coordinator input (180 "and"s) splits cleanly in a single pass with exactly 1 depth scan.
    depth_calls = 0
    orig_enclosure_depths = task_agent_types._enclosure_depths

    def spy_enclosure_depths(*args, **kwargs):
        nonlocal depth_calls
        depth_calls += 1
        return orig_enclosure_depths(*args, **kwargs)

    monkeypatch.setattr(task_agent_types, "_enclosure_depths", spy_enclosure_depths)
    cand = "inspect " + " and ".join(f"f{i}.txt" for i in range(180))
    parts = _split_coordinated_clauses_with_sep(cand)
    assert depth_calls == 1
    assert len(parts) == 180
    assert parts[0] == ("", "inspect f0.txt")
    assert parts[1] == ("and", "f1.txt")
    assert parts[-1] == ("and", "f179.txt")


@pytest.mark.parametrize("user_text", [
    "查上海天气；修 Demo 登录，开个 PR",
    "修 Demo 登录，开个 PR；查上海天气",
])
async def test_pr_delivery_only_applies_to_the_dispatch_marked_by_the_agent(
    server, hosts, tmp_path, monkeypatch, user_text,
):
    from app.agent_server import api_runtime

    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "上海"})])
    host = _host(hosts, tmp_path, server, llm, task_agent_model=fake_model)
    weather = await host.dispatch("查上海天气", user_text=user_text, lanlan_name="Lan", lang="zh", pr_delivery=False)
    done = await wait_status(host, weather.commission_id, "done")
    assert (done.route, done.pr_delivery_requested) == ("plugin", 0)

    submitted = []

    async def submit(commission, **_kwargs):
        submitted.append(commission)
        return True

    monkeypatch.setattr(host.task_agents, "submit", submit)
    async def ready_host():
        return host

    monkeypatch.setattr(api_runtime, "nekopower_on", lambda: True)
    monkeypatch.setattr(api_runtime, "ready_host", ready_host)
    delivery = await api_runtime.nekopower_dispatch({
        "text": "修复 Demo 登录", "user_text": user_text, "lanlan_name": "Lan", "language": "zh", "pr_delivery": True,
    })
    await wait_until(lambda: submitted, what="the selected PR task")
    assert (submitted[0].id, submitted[0].pr_delivery_requested) == (delivery["commission_id"], 1)
    assert llm.count("fine") == 2
    assert "User request:" not in llm.last("fine")[1]["content"]


@pytest.mark.parametrize("user_text", ["Fix Demo", "", "先查项目 project 的配置"])
async def test_agent_pr_delivery_requires_a_mention_in_the_users_turn(server, hosts, tmp_path, user_text):
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm, task_agent_model=fake_model)
    receipt = await host.dispatch(
        "Fix Demo and open a PR", user_text=user_text, lanlan_name="Lan", lang="zh", pr_delivery=True,
    )
    assert llm.count("fine") == 0

    assert (receipt.kind, receipt.reason) == ("no_capability", "pr_delivery_unconfirmed")
    assert "具体哪项任务" in receipt.text("zh")
    assert not await host.ledger.select()


@pytest.mark.parametrize("user_text", [
    "用 PR 交付 Demo 的登录修复",
    "修 Demo 的登录，把改动放到一个 PR 里",
    "把 Demo 登录修好，用合并请求给我看；查上海天气",
    "查上海天气；把 Demo 的登陆页修好，开个 PR",
    "修 Demo 登录，开个 PR 之后告诉我",
])
async def test_pr_delivery_reads_the_intent_when_the_agent_omits_the_choice(
    server, hosts, tmp_path, monkeypatch, user_text,
):
    llm = FakeDecisionLLM(fine=[{"delivery": "pull_request"}])
    host = _host(hosts, tmp_path, server, llm, task_agent_model=fake_model)
    submitted = []

    async def submit(commission, **_kwargs):
        submitted.append(commission)
        return True

    monkeypatch.setattr(host.task_agents, "submit", submit)
    receipt = await host.dispatch("修好 Demo 登录", user_text=user_text, lanlan_name="Lan", lang="zh")

    await wait_until(lambda: submitted, what="the PR task handed to a familiar")
    assert (submitted[0].id, submitted[0].pr_delivery_requested) == (receipt.commission_id, 1)
    assert llm.count("fine") == 1
    assert user_text in llm.last("fine")[1]["content"]


async def test_pr_delivery_intent_keeps_a_different_task_on_its_normal_route(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[
        {"delivery": "ordinary"},
        pick_plugin("weather", "today", {"city": "上海"}),
    ])
    host = _host(hosts, tmp_path, server, llm)
    receipt = await host.dispatch(
        "查上海天气", user_text="用 PR 交付 Demo 的登录修复；查上海天气", lanlan_name="Lan", lang="zh",
    )

    done = await wait_status(host, receipt.commission_id, "done")
    assert (done.route, done.pr_delivery_requested) == ("plugin", 0)


@pytest.mark.parametrize(("user_text", "decision", "expected", "model_calls"), [
    ("修好 Demo 的登录", {"delivery": "pull_request"}, "ordinary", 0),
    ("Deliver the login fixes as PRs", {"delivery": "pull_request"}, "pull_request", 1),
    ("Demo のログインを直してＰＲで納品して", {"delivery": "pull_request"}, "pull_request", 1),
    ("Исправь вход и сделай пулл-реквест", {"delivery": "pull_request"}, "pull_request", 1),
    ("Исправь вход и открой пулреквест", {"delivery": "pull_request"}, "pull_request", 1),
    ("Fix reports under prs_test", {"delivery": "pull_request"}, "ordinary", 0),
    ("请看示例：用「给我交个 PR」举例", {"delivery": "ordinary"}, "ordinary", 1),
    ("不用通过 PR 提交 Demo 的修改", {"delivery": "ordinary"}, "ordinary", 1),
    ("Fix Demo without opening a PR", {"delivery": "ordinary"}, "ordinary", 1),
    ("用 PR 交付 Demo 修复", {"delivery": "uncertain"}, "uncertain", 1),
    ("用 PR 交付 Demo 修复", {"delivery": "unknown"}, "uncertain", 1),
])
async def test_pr_delivery_intent_checks_raw_mention_and_uses_the_semantic_result(user_text, decision, expected, model_calls):
    from nekopower.host.decision import LexicalDecisionModel

    llm = FakeDecisionLLM(fine=[decision])
    model = LexicalDecisionModel(llm)
    assert await model.pr_delivery_intent(user_text, "修复 Demo") == (expected, model_calls)
    assert llm.count("fine") == model_calls


@pytest.mark.parametrize(("delivered", "intent", "expected_kind", "expected_pr"), [
    (True, "uncertain", "told", None),
    (False, "pull_request", "accepted", 1),
    (False, "ordinary", "accepted", 0),
    (False, "uncertain", "no_capability", None),
])
async def test_pr_delivery_is_read_when_an_update_falls_back_to_new_work(
    server, hosts, tmp_path, monkeypatch, delivered, intent, expected_kind, expected_pr,
):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)
    user_text = "Add rate limiting and open a PR"
    previous, _ = await host.ledger.create(
        lanlan_name="Lan", title="Audit login", dispatch_text="Audit login", source="dispatch", route="task_agent",
    )
    await host.ledger.transition(previous.id, "working")
    actions = []

    async def triage(_request):
        return Triage(kind="tell", targets=[previous.id], model_calls=2)

    async def tell(commission_id, _text, **_kwargs):
        actions.append("tell")
        assert commission_id == previous.id
        if not delivered:
            await host.ledger.transition(previous.id, "done")
        return delivered

    async def classify(original, dispatch):
        actions.append("classify")
        assert (original, dispatch) == (user_text, "Add rate limiting")
        return intent, 1

    monkeypatch.setattr(host.brain._decision, "triage", triage)
    monkeypatch.setattr(host.brain, "tell", tell)
    monkeypatch.setattr(host.brain._decision, "pr_delivery_intent", classify)
    receipt = await host.dispatch("Add rate limiting", user_text=user_text, lanlan_name="Lan", lang="en")

    assert receipt.kind == expected_kind
    assert actions == (["tell"] if delivered else ["tell", "classify"])
    assert receipt.model_calls == (2 if delivered else 3)
    if expected_pr is not None:
        assert (await host.ledger.get(receipt.commission_id)).pr_delivery_requested == expected_pr
    else:
        assert [item.id for item in await host.ledger.select()] == [previous.id]
        if not delivered:
            assert receipt.reason == "pr_delivery_unconfirmed"


async def test_stopping_pr_work_does_not_wait_for_delivery_classification(server, hosts, tmp_path):
    llm = FakeDecisionLLM(fine=[{"delivery": "uncertain"}])
    llm.under_way = [{"does": "stop", "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="Review PR 27", dispatch_text="Review PR 27", source="dispatch", route="task_agent",
    )
    await host.ledger.transition(commission.id, "working")

    receipt = await host.dispatch(
        "Stop reviewing PR 27", user_text="Stop reviewing PR 27", lanlan_name="Lan", lang="en",
    )

    assert receipt.kind == "stopped"
    assert (await host.ledger.get(commission.id)).status == "cancelled"
    assert llm.count("fine") == 0


async def test_also_new_counts_pr_classification_when_stopped_during_the_call(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)
    task = "Fix the login and open a PR."

    async def probe(_request):
        return Triage(kind="new", model_calls=2)

    async def classify(user_text, dispatch_text):
        assert user_text == dispatch_text == task
        host.brain._dispatch_generation += 1
        return "uncertain", 1

    monkeypatch.setattr(host.brain._decision, "probe", probe)
    monkeypatch.setattr(host.brain._decision, "pr_delivery_intent", classify)
    receipt = await host.brain._dispatch_new_directly(
        task, lanlan_name="Lan", conversation_id=None, lang="en", source="dispatch",
        generation=host.brain._dispatch_generation, source_message_ref=None, input_mode="",
        base_request=DecisionRequest(dispatch_text=task, user_text=task),
    )

    assert (receipt.kind, receipt.reason, receipt.model_calls) == ("no_capability", "stopped", 3)
    assert not await host.ledger.select()


async def test_pr_delivery_preserves_selected_preference_and_candidates(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import Selection

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)
    submitted = []

    async def select(_request, _triage):
        return Selection(
            route="plugin", plugin_id="github", entry_id="deliver",
            preference="Always test before delivery", shown_plugin_ids=["github", "issues"], model_calls=1,
        )

    async def submit(commission, *, candidate_plugin_ids, still_wanted):
        assert still_wanted()
        submitted.append((commission, candidate_plugin_ids))
        return True

    monkeypatch.setattr(host.brain._decision, "select", select)
    monkeypatch.setattr(host.task_agents, "submit", submit)
    receipt = await host.dispatch(
        "Fix Demo and open a PR",
        user_text="Always test before delivery. Fix Demo and open a PR.",
        lanlan_name="Lan", pr_delivery=True,
    )

    await wait_until(lambda: submitted, what="the PR task handed to a familiar")
    [(task, candidates)] = submitted
    assert task.id == receipt.commission_id and task.pr_delivery_requested == 1
    assert candidates == ["github", "issues"]
    [preference] = await host.preferences.list()
    assert preference.text == "Always test before delivery"
    [decision] = [event for event in await host.ledger.events(task.id) if event.type == "decision"]
    assert decision.payload["route"] == "task_agent"
    assert decision.payload["plugin_id"] is None


@pytest.mark.parametrize(("prior_status", "triage_kind", "awaiting_pr"), [
    ("failed", "continue", False),
    ("blocked", "tell", False),
    ("blocked", "duplicate", False),
    ("blocked", "continue", True),
])
async def test_explicit_pr_delivery_can_follow_ended_work(
    server, hosts, tmp_path, monkeypatch, prior_status, triage_kind, awaiting_pr,
):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)
    session = await host.ledger.create_session(kind="line", name="Demo", project="Demo", lanlan_name="Lan")
    prior, _ = await host.ledger.create(
        lanlan_name="Lan", title="Fix Demo and open a PR", dispatch_text="Fix Demo and open a PR",
        source="dispatch", route="task_agent", project="Demo", session_id=session.id,
    )
    await host.ledger.transition(prior.id, "working")
    await host.ledger.transition(prior.id, prior_status)

    async def triage(_request):
        return Triage(kind=triage_kind, targets=[prior.id])

    async def awaits_project_pr(commission_id):
        return awaiting_pr and commission_id == prior.id

    submitted = []

    async def submit(commission, **_kwargs):
        submitted.append(commission)
        return True

    monkeypatch.setattr(host.brain._decision, "triage", triage)
    monkeypatch.setattr(host.ledger, "awaits_project_pr", awaits_project_pr)
    monkeypatch.setattr(host.task_agents, "submit", submit)
    receipt = await host.dispatch("Fix Demo", user_text="Fix Demo and open a PR", lanlan_name="Lan", pr_delivery=True)

    if awaiting_pr:
        assert (receipt.kind, receipt.reason) == ("no_capability", "pr_under_review")
        assert not submitted
    else:
        await wait_until(lambda: submitted, what="the new PR follow-up")
        [followup] = submitted
        assert (followup.id, followup.continues, followup.project) == (receipt.commission_id, prior.id, "Demo")
        assert followup.id != prior.id and followup.pr_delivery_requested == 1
    assert (await host.ledger.get(prior.id)).status == prior_status


async def test_explicit_pr_delivery_does_not_retarget_an_active_task(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="修复导出", dispatch_text="修复导出", source="dispatch", route="task_agent",
    )
    assert (await host.ledger.transition(commission.id, "working")).applied

    async def triage(_request: Any) -> Triage:
        return Triage(kind="tell", targets=[commission.id])

    monkeypatch.setattr(host.brain._decision, "triage", triage)
    receipt = await host.dispatch(
        "继续修导出", user_text="继续修导出，开个 PR", lanlan_name="Lan", lang="zh", pr_delivery=True,
    )

    assert (receipt.kind, receipt.reason) == ("no_capability", "pr_delivery_new_task_only")
    active, = await host.ledger.select()
    assert (active.id, active.status, active.pr_delivery_requested) == (commission.id, "working", 0)
    assert not await host.ledger.has_event(commission.id, "told")
