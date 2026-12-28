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
from tests.support.cut_off_work import until_let_go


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
            # Let go once the first round was given up on: a machine that stands still must not let the reading win.
            self.let_go = asyncio.Event()

        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await until_let_go(self.let_go)
                self.let_go.clear()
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
        slow = Slow(json.dumps(said))
        host.brain._decision = LexicalDecisionModel(slow)
        before = len(await outbox(host, KIND_RECEIPT))
        assert (await _dispatch(host, "stop the footer one", lang="en")).kind == "received", reading
        slow.let_go.set()
        await host.brain.settle()
        late = (await outbox(host, KIND_RECEIPT))[before:]
        assert [(item.payload["receipt"], item.payload["delivery_mode"]) for item in late] == [("stopped", mode)], reading
        assert (RECEIPT_TEXTS["en"]["left_running"].split(":")[0] in late[0].payload["text"]) == (mode == "proactive")

    # Everything was stopped before a late stop that could not end all it ran is told: that is told
    # (as before), and what it said goes on only of what is still under way, looked at again: not
    # what was stopped with everything, but what that could not stop.
    monkeypatch.setattr("config.nekopower_settings.UNDER_WAY_READ_ROWS", 1)
    monkeypatch.setattr(host.brain._task_agents, "abort", not_closed)
    slow = Slow('{"does": "stop", "items": [1], "named": true, "scope": "these"}')
    host.brain._decision = LexicalDecisionModel(slow)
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
        slow.let_go.set()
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


async def test_a_stop_meant_for_one_run_ends_nothing_of_a_later_one(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.task_brain import NotThisRun

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort the photos", dispatch_text="sort the photos", source="dispatch", route="task_agent"
    )
    ended: list[str] = []

    class TaskAgents:
        async def abort(self, commission_id: str) -> None:
            ended.append("task agent")

    async def cancel_commission(*_args: Any, **_kwargs: Any) -> int:
        ended.append("plugin run")
        return 1

    monkeypatch.setattr(host.brain, "_task_agents", TaskAgents())
    monkeypatch.setattr(host.brain._runner, "active_runs", lambda _commission_id: ["run"])
    monkeypatch.setattr(host.brain._runner, "cancel_commission", cancel_commission)
    await host.ledger.transition(commission.id, "working", reason="test")
    first = await host.run_of(commission.id)
    for status in ("failed", "working"):
        await host.ledger.transition(commission.id, status, reason="test")
    second = await host.run_of(commission.id)

    with pytest.raises(NotThisRun):
        await host.abort(commission.id, run=first)
    assert ((await host.ledger.get(commission.id)).status, ended) == ("working", [])

    assert (await host.abort(commission.id, run=second)).status == "cancelled"
    assert ended == ["plugin run", "task agent"]
    # Stopped once more, what is left of that run is closed again; what another left is none of its business.
    ended.clear()
    assert (await host.abort(commission.id, run=second)).status == "cancelled"
    assert ended == ["plugin run", "task agent"]
    ended.clear()
    with pytest.raises(NotThisRun):
        await host.abort(commission.id, run=first)
    assert ended == []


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
    let_go = asyncio.Event()  # Once the first round was given up on.

    class Slow(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await until_let_go(let_go)
                raise RuntimeError("the model did not answer")
            return await super().complete(tier, messages)

    host.brain._decision = LexicalDecisionModel(Slow())

    async def request(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(dispatch_text="ok", active=[working], task_agent_available=True)

    monkeypatch.setattr(host.brain, "_request", request)

    receipt = await host.brain.dispatch("ok", lanlan_name="Lan", lang="en")
    assert receipt.kind == "received"
    let_go.set()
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
    let_go = asyncio.Event()  # Once the first round was given up on.

    class Slow(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await until_let_go(let_go)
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
    let_go.set()
    await host.brain.settle()

    # What the round came to is over with the stop of everything: nothing of it is told now.
    assert await outbox(host, KIND_RECEIPT) == []

    # Nor when everything is stopped after the round is over but before its receipt is written.
    async def stop_now(*_args: Any, **_kwargs: Any) -> Any:
        return working, True, None

    let_go.clear()

    class Quick(FakeDecisionLLM):
        async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
            if tier == "under_way":
                await until_let_go(let_go)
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
    let_go.set()
    await host.brain.settle()
    assert await outbox(host, KIND_RECEIPT) == []
    monkeypatch.setattr(host.brain, "_spawn", spawn)
    host.brain._decision = LexicalDecisionModel(Slow())
    let_go.clear()

    # Not a stop that could not confirm what it ran ended: stopping everything does not take that
    # one up again, and she says so.
    async def stop_not_confirmed(*_args: Any, **_kwargs: Any) -> Any:
        return working, True, RuntimeError("the plugin server is down")

    monkeypatch.setattr(host.brain, "_stop", stop_not_confirmed)
    assert (await host.brain.dispatch("stop it", lanlan_name="Lan", lang="en")).kind == "received"
    let_go.set()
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
    decisions.choices = [{"answers": 1, "choice": "once", "has_note": False}]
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
    """Whether the commission is deferred and its timer is set.

    The deadline is stored first. A test that went on in between would have the
    timer it changes or checks replaced by the one still to be set.
    """
    commission = await host.ledger.get(commission_id)
    return (
        commission is not None
        and commission.deferred_until is not None
        and commission_id in host.brain._deferred_timers
    )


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
        ("zh", "没有任务记录。任务记录只包含已交办的任务；查资料、看状态或办事若有对应工具请直接调用，没有再派发。"),
        (
            "en",
            "There is no task on record. Task records only cover assigned tasks; "
            "for lookups, status checks, or actions, use a matching tool directly if available, "
            "and dispatch otherwise.",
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

    dispatch_verbs = {
        "zh": "派发",
        "zh-TW": "派發",
        "en": "dispatch",
        "ja": "任せてください",
        "ko": "맡기세요",
        "ru": "поручите",
        "es": "encárgalo",
        "pt": "encarregue",
    }
    assert set(QUERY_TEXTS) == set(dispatch_verbs)
    for lang, words in QUERY_TEXTS.items():
        # The fact first, as before; then what to use instead.
        assert words["empty_asked"].startswith(words["empty"]), lang
        assert len(words["empty_asked"]) > len(words["empty"]) + 10, lang
        assert count_tokens(words["empty_asked"]) <= 60, lang
        assert dispatch_verbs[lang] in words["empty_asked"], lang
        assert words["empty_asked"].count(dispatch_verbs[lang]) == 1, lang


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
        "disabled", "low_disk", "low_disk_project", "not_installed", "not_enabled", "denied", "no_match", "stopped", "pr_under_review",
        "pr_delivery_new_task_only", "pr_delivery_needs_task_agent", "pr_delivery_unconfirmed",
    }
    assert set(RECEIPT_TEXTS["en"]) == {
        "accepted", "received", "duplicate", "no_capability", "stopped", "told", "answered",
        "ambiguous", "nothing_active", "unclear_answer", "joined", "unread", "narrowed", "stop_failed", "by_buttons",
        "stop_unconfirmed", "left_running", "left_running_more", "also_new", "also_new_not_dispatched",
    }
    from nekopower.host.task_brain import Receipt
    from tests.unit.nekopower.test_host_decision import commission

    c1 = commission("c1", "run build")
    c2 = commission("c2", "check weather")
    combined = Receipt(
        kind="answered",
        commissions=[c1],
        also_receipt=Receipt(kind="accepted", commissions=[c2]),
    )
    deferred = Receipt(kind="unclear_answer", commissions=[c1], also_new_not_dispatched=True)
    for lang in languages:
        text_combined = combined.text(lang)
        assert "run build" in text_combined and "check weather" in text_combined
        assert RECEIPT_TEXTS[lang]["also_new_not_dispatched"] in deferred.text(lang)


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
    shown_ids = [line.split("[", 1)[1].split("]", 1)[0] for line in shown_rows]
    assert len(answer.commissions) == len(shown_ids)
    assert all(c.id.startswith(short_id) for c, short_id in zip(answer.commissions, shown_ids))
    assert len({c.id for c in answer.commissions}) == len(shown_ids)
    assert "abc123" in lines[0]
    expected_omitted = 9 - len(shown_rows)
    assert lines[-1] == QUERY_TEXTS["en"]["more"].format(count=expected_omitted)
    assert len(answer.text.splitlines()) == len(shown_rows) + 2

    # With sufficient budget, all 8 capped rows render and QueryAnswer.commissions returns all 8 in exact order.
    monkeypatch.setattr(settings, "QUERY_RESULT_MAX_TOKENS", 600)
    full_answer = await host.brain.query("", lanlan_name="Lan", lang="en", commission_id="abc123")
    full_lines = [line for line in full_answer.text.splitlines() if line.strip()]
    full_rows = [line for line in full_lines if line.startswith("- ")]
    full_ids = [line.split("[", 1)[1].split("]", 1)[0] for line in full_rows]
    assert len(full_rows) == 8
    assert len(full_answer.commissions) == 8
    assert all(c.id.startswith(short_id) for c, short_id in zip(full_answer.commissions, full_ids))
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



@pytest.mark.parametrize(("original", "allowed"), [
    ("用 PR 交付 Demo 的登录修复", True),
    ("Use GitHub to deliver the login fix", True),
    ("Deliver the login fixes as PRs", True),
    ("Demo のログインを直してＰＲで納品して", True),
    ("Исправь вход и сделай пулл-реквест", True),
    ("Исправь вход и открой пулреквест", True),
    ("Fix reports under prs_test", False),
    ("Fix the login", False),
    ("", False),
])
async def test_pr_auto_permission_uses_only_the_users_own_words(server, hosts, tmp_path, original, allowed):
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm, task_agent_model=fake_model)
    receipt = await host.dispatch(
        "Fix the login and open a PR", user_text=original, lanlan_name="Lan", lang="en",
    )

    assert receipt.kind == "accepted"
    commission = await host.ledger.get(receipt.commission_id)
    assert bool(commission.pr_auto_allowed) is allowed
    assert commission.pr_delivery_requested == 0


@pytest.mark.parametrize(("routing", "original", "new_task"), [
    ("continue", "Fix login and open a PR", True),
    ("tell", "Fix login on GitHub", True),
    ("continue", "Try the login fix again", False),
])
async def test_failed_task_followup_can_get_new_pr_permission(
    server, hosts, tmp_path, monkeypatch, routing, original, new_task,
):
    from nekopower.host.decision import Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    session = await host.ledger.create_session(lanlan_name="Lan", name="Login", kind="single", workdir=str(tmp_path))
    earlier, _ = await host.ledger.create(
        lanlan_name="Lan", title="Login fix", dispatch_text="Fix the login", source="dispatch",
        route="task_agent", session_id=session.id,
    )
    assert (await host.ledger.transition(earlier.id, "failed")).applied

    async def triage(request: Any) -> Triage:
        return Triage(kind=routing, targets=[earlier.id])

    told: list[str] = []
    followed: list[dict[str, Any]] = []

    async def tell(commission_id: str, text: str, **kwargs: Any) -> bool:
        told.append(commission_id)
        return True

    async def second_round(commission: Any, request: Any, decision: Any, *, follows: dict[str, Any]) -> None:
        followed.append(follows)

    monkeypatch.setattr(host.brain._decision, "triage", triage)
    monkeypatch.setattr(host.brain, "tell", tell)
    monkeypatch.setattr(host.brain, "_second_round", second_round)
    receipt = await _dispatch(host, "Fix the login and open a PR", user_text=original)
    await host.brain.settle()

    if new_task:
        assert receipt.kind == "accepted" and receipt.commission_id != earlier.id
        assert (await host.ledger.get(receipt.commission_id)).pr_auto_allowed == 1
        assert followed == [{"continues": earlier.id, "project": earlier.project}]
        assert not told
    else:
        assert (receipt.kind, receipt.commission_id) == ("told", earlier.id)
        assert told == [earlier.id]
        assert not followed
    assert (await host.ledger.get(earlier.id)).pr_auto_allowed == 0


async def test_pr_auto_permission_does_not_override_plugin_routing(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "上海"})])
    host = _host(hosts, tmp_path, server, llm, task_agent_model=fake_model)
    receipt = await host.dispatch(
        "查上海天气", user_text="用 GitHub 交付 Demo 登录修复；另外查上海天气", lanlan_name="Lan",
    )

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.route == "plugin"
    assert done.pr_delivery_requested == 0
    assert llm.count("fine") == 1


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


async def test_ask_permission_forwards_verbatim_user_text_only_when_has_note_is_true(server, hosts, tmp_path):
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), task_agent_model=fake_model)
    mgr = host.task_agents
    assert mgr is not None

    told: list[tuple[str, str]] = []

    async def fake_tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append((commission_id, text))
        return True

    mgr.tell = fake_tell  # type: ignore[method-assign]

    async def run_ask(
        cid: str,
        *,
        text: str,
        choice: str,
        user_text: str | None = None,
        has_note: bool = False,
    ) -> str:
        c, _ = await host.ledger.create(
            lanlan_name="Lan", title=f"task-{cid}", dispatch_text="run", source="dispatch", route="task_agent"
        )
        await host.ledger.transition(c.id, "working")
        mgr._sessions[c.id] = _Session(c.id)
        ask = PermissionAsk(category="run_command", key="run_command:rm", detail={"command": "rm -rf tmp"}, options=("once", "deny"))
        task = asyncio.create_task(mgr.ask_permission(c.id, ask))
        await wait_until(lambda: mgr._sessions[c.id].question is not None, what="permission question pending")
        ok = await mgr.answer(c.id, text, choice, user_text=user_text, has_note=has_note)
        assert ok is True
        return await task

    # 1. Pure approval (has_note=False) -> no tell().
    assert await run_ask("1", text="行", choice="once", user_text="行", has_note=False) == "once"
    assert told == []

    # 2. Approval with constraint (has_note=True) -> verbatim raw_user_text (CRLF normalized, spaces preserved).
    raw_constraint = "可以，但别删备份\r\n    保留  /tmp/keep  目录"
    from nekopower.host.task_agents.types import _PERMISSION_NOTE_PREFIX

    assert await run_ask("2", text="同意但保留备份", choice="once", user_text=raw_constraint, has_note=True) == "once"
    assert len(told) == 1
    assert told[-1][1] == f"{_PERMISSION_NOTE_PREFIX}可以，但别删备份\n    保留  /tmp/keep  目录"

    # 3. Denial with alternative direction (has_note=True) -> returns "deny" and forwards framed verbatim raw utterance.
    assert await run_ask("3", text="别删了，改名吧", choice="deny", user_text="别删了，改名吧", has_note=True) == "deny"
    assert len(told) == 2
    assert told[-1][1] == f"{_PERMISSION_NOTE_PREFIX}别删了，改名吧"

    # 4. Button click (empty text, no user_text, has_note=False) -> no tell().
    assert await run_ask("4", text="", choice="once") == "once"
    assert len(told) == 2

    # 5. Paraphrase-only reply (has_note=True, explicit empty user_text="") -> never forwards main-dialogue paraphrase.
    assert (
        await run_ask("5", text="the user agrees, only delete tmp", choice="once", user_text="", has_note=True)
        == "once"
    )
    assert len(told) == 2

    # 6. Oversized user_text (> DISPATCH_USER_TEXT_MAX_TOKENS) -> safely skipped by budget guard.
    from config.nekopower_settings import DISPATCH_USER_TEXT_MAX_TOKENS

    huge_note = "keep backups " * (DISPATCH_USER_TEXT_MAX_TOKENS + 50)
    assert await run_ask("6", text="yes", choice="once", user_text=huge_note, has_note=True) == "once"
    assert len(told) == 2


async def test_first_round_permission_answer_propagates_has_note_and_ignores_extra_also_new(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "rm -rf tmp"},
        "options": ["always", "session", "once", "deny"],
        "id": "q1",
    }
    waiting = commission(
        "c1", "clean temp files", route="task_agent", status="waiting_user", pending_question=_json.dumps(question)
    )
    decisions = FakeDecisionLLM()
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": "清空所有提醒"}]
    decisions.choices = [{"answers": 1, "choice": "always", "has_note": True}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    raw_reply = "以后都允许，但每次保留  /tmp/keep"
    answered: list[Any] = []

    async def req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="用户同意，但每次保留 /tmp/keep",
            user_text=raw_reply,
            raw_user_text=raw_reply,
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def ans(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host.brain, "_request", req)
    monkeypatch.setattr(host.brain, "answer", ans)

    receipt = await host.brain._first_round(
        "用户同意，但每次保留 /tmp/keep",
        raw_reply,
        "Lan",
        None,
        "zh",
        "dispatch",
        raw_user_text=raw_reply,
    )
    await host.brain.settle()

    assert receipt.kind == "answered"
    assert receipt.narrowed is True
    assert receipt.model_calls == 2
    assert answered == [
        (
            "c1",
            "用户同意，但每次保留 /tmp/keep",
            {
                "choice": "once",
                "question_id": "q1",
                "user_text": raw_reply,
                "has_note": True,
            },
        )
    ]
    # No extra commission was filed from the ignored "also_new" field.
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_first_round_oversized_permission_reply_fails_closed(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from config.nekopower_settings import DISPATCH_USER_TEXT_MAX_TOKENS
    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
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
    decisions.under_way = [{"does": "answer", "items": [1], "named": False}]
    decisions.choices = [{"answers": 1, "choice": "once", "has_note": True}]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    huge_raw = "yes, " + ("keep backups " * (DISPATCH_USER_TEXT_MAX_TOKENS + 50))
    answered: list[Any] = []

    async def req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="yes",
            user_text="yes",
            raw_user_text=huge_raw,
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def ans(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host.brain, "_request", req)
    monkeypatch.setattr(host.brain, "answer", ans)

    receipt = await host.brain._first_round(
        "yes",
        "yes",
        "Lan",
        None,
        "en",
        "dispatch",
        raw_user_text=huge_raw,
    )
    assert receipt.kind == "unclear_answer"
    assert receipt.model_calls == 1
    assert answered == []
    assert not decisions.choice_calls


async def test_first_round_permission_note_without_raw_user_text_fails_closed(server, hosts, tmp_path, monkeypatch):
    import json as _json

    from nekopower.host.decision import DecisionRequest, Triage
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
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    class StubDecision:
        async def triage(self, _req: DecisionRequest) -> Triage:
            return Triage(kind="answer", targets=["c1"], choice="once", has_note=True, model_calls=2)

    host.brain._decision = StubDecision()
    answered: list[Any] = []

    async def req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="可以，但保留备份",
            user_text="",
            raw_user_text="",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    async def ans(commission_id: str, text: str, **kwargs: Any) -> bool:
        answered.append((commission_id, text, kwargs))
        return True

    monkeypatch.setattr(host.brain, "_request", req)
    monkeypatch.setattr(host.brain, "answer", ans)

    receipt = await host.brain._first_round("可以，但保留备份", "", "Lan", None, "zh", "dispatch")
    assert receipt.kind == "unclear_answer"
    assert receipt.model_calls == 2
    assert answered == []


async def test_permission_reply_with_independent_also_new_routes_to_direct_plugin_and_forwards_verdicts(
    server, hosts, tmp_path
):
    from nekopower.host.decision import LexicalDecisionModel
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _PERMISSION_NOTE_PREFIX, _Session

    _weather(server)
    decisions = FakeDecisionLLM(
        fine=[{"route": "plugin", "plugin_id": "weather", "entry_id": "today", "plugin_args": {"city": "上海"}}]
    )
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": False,
            "split_reason": "approves once and separately asks for tomorrow's weather",
            "also_new_task": "查一下明天上海天气",
        }
    ]
    host = _host(hosts, tmp_path, server, decisions, task_agent_model=fake_model)
    host.brain._decision = LexicalDecisionModel(decisions)
    mgr = host.task_agents
    assert mgr is not None

    told: list[tuple[str, str]] = []

    async def fake_tell(commission_id: str, text: str, **_kwargs: Any) -> bool:
        told.append((commission_id, text))
        return True

    mgr.tell = fake_tell  # type: ignore[method-assign]

    c1, _ = await host.ledger.create(
        lanlan_name="Lan", title="run build", dispatch_text="run build", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(c1.id, "working")
    mgr._sessions[c1.id] = _Session(c1.id)
    ask = PermissionAsk(category="run_command", key="run_command:build", detail={"command": "npm run build"}, options=("once", "deny"))
    ask_task = asyncio.create_task(mgr.ask_permission(c1.id, ask))
    await wait_until(lambda: mgr._sessions[c1.id].question is not None, what="permission question pending")

    raw_utterance = "好的，顺便查一下明天上海天气"
    receipt = await host.brain.dispatch(raw_utterance, lanlan_name="Lan", user_text=raw_utterance, lang="zh")
    assert await ask_task == "once"
    await host.brain.settle()

    # Target 1 received small-model verdict + independent-handling notice (without
    # prematurely claiming Target 2 is already dispatched) + verbatim utterance.
    assert len(told) == 1
    assert told[0][0] == c1.id
    assert told[0][1].startswith(_PERMISSION_NOTE_PREFIX.rstrip("\n"))
    assert "handled independently by host" in told[0][1]
    assert "already dispatched" not in told[0][1]
    assert "approves once and separately asks for tomorrow's weather" in told[0][1]
    assert "查一下明天上海天气" in told[0][1]
    assert told[0][1].endswith(raw_utterance)

    # Combined single-turn receipt covers both permission answer and Target 2 acceptance.
    assert receipt.kind == "answered"
    assert receipt.also_new_not_dispatched is False
    assert receipt.also_receipt is not None and receipt.also_receipt.kind == "accepted"
    rendered = receipt.text("zh")
    assert "run build" in rendered and "查一下明天上海天气" in rendered

    # Target 2 ran fine selection with small-model verdict + verbatim utterance and executed direct plugin.
    fine_user = decisions.last("fine")[1]["content"]
    assert "SPLIT_FROM_PERMISSION_REPLY:" in fine_user
    assert "ORIGINAL_USER_UTTERANCE: 好的，顺便查一下明天上海天气" in fine_user
    assert "approves once and separately asks for tomorrow's weather" in fine_user
    runs = server.runs()
    assert len(runs) == 1 and runs[0].plugin_id == "weather" and runs[0].entry_id == "today"
    # Direct plugin path drops ephemeral _also_new_context once handed off (not leaked in TaskAgentManager).
    assert mgr._also_new_context == {}


async def test_permission_reply_with_independent_also_new_routes_to_task_agent_and_verifies_opening(
    server, hosts, tmp_path
):
    from nekopower.host.decision import LexicalDecisionModel
    from nekopower.host.permissions import PermissionAsk
    from nekopower.host.task_agents.types import _Session

    decisions = FakeDecisionLLM(fine=[{"route": "task_agent"}])
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": True,
            "split_reason": "allows PR review approval with note and adds an independent note summary task",
            "also_new_task": "整理一下桌面笔记",
        }
    ]
    host = _host(hosts, tmp_path, server, decisions, task_agent_model=fake_model)
    host.brain._decision = LexicalDecisionModel(decisions)
    mgr = host.task_agents
    assert mgr is not None

    submitted_openings: list[tuple[str, str, int]] = []

    async def fake_submit(commission, **_kwargs: Any) -> None:
        opening = await mgr._opening(commission, cleared=False)
        submitted_openings.append((commission.id, opening, commission.pr_auto_allowed))

    mgr.submit = fake_submit  # type: ignore[method-assign]
    mgr.tell = lambda *_a, **_k: asyncio.sleep(0, result=True)  # type: ignore[method-assign]

    c1, _ = await host.ledger.create(
        lanlan_name="Lan", title="review PR", dispatch_text="review PR", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(c1.id, "working")
    mgr._sessions[c1.id] = _Session(c1.id)
    ask = PermissionAsk(category="run_command", key="run_command:git", detail={"command": "git status"}, options=("once", "deny"))
    ask_task = asyncio.create_task(mgr.ask_permission(c1.id, ask))
    await wait_until(lambda: mgr._sessions[c1.id].question is not None, what="permission question pending")

    raw_utterance = "这个 PR 可以先跑，别改配置；另外帮我整理一下桌面笔记"
    receipt = await host.brain.dispatch(raw_utterance, lanlan_name="Lan", user_text=raw_utterance, lang="zh")
    assert await ask_task == "once"
    await host.brain.settle()

    assert receipt.kind == "answered"
    assert receipt.also_receipt is not None and receipt.also_receipt.kind == "accepted"
    assert len(submitted_openings) == 1
    c2_id, opening_text, c2_pr_allowed = submitted_openings[0]
    assert "整理一下桌面笔记" in opening_text
    assert "allows PR review approval with note and adds an independent note summary task" in opening_text
    assert raw_utterance in opening_text
    assert "Verify the requested task above against the user's verbatim full utterance" in opening_text
    # "PR" belonged to Target 1's clause, NOT Target 2's extracted clause -> must not inherit pr_auto_allowed.
    assert c2_pr_allowed == 0
    assert c2_id in mgr._also_new_context

    # Simulate host restart (in-memory _also_new_context cleared): _opening recovers split context from ledger.
    mgr._also_new_context.clear()
    c2_row = await host.ledger.get(c2_id)
    assert c2_row is not None
    c2_events = await host.ledger.events(c2_id)
    assert [e.type for e in c2_events[:2]] == ["created", "also_new_split"]
    restarted_opening = await mgr._opening(c2_row, cleared=True)
    assert "allows PR review approval with note and adds an independent note summary task" in restarted_opening
    assert raw_utterance in restarted_opening


async def test_file_new_commission_persists_also_new_split_atomically_on_failure(server, hosts, tmp_path, monkeypatch):
    from nekopower.host.decision import DecisionRequest, SplitTaskContext, Triage

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    orig_event = host.ledger._event

    def fail_on_split(conn: Any, commission_id: str, kind: str, payload: dict[str, Any]) -> None:
        if kind == "also_new_split":
            raise RuntimeError("simulated split event write failure")
        orig_event(conn, commission_id, kind, payload)

    monkeypatch.setattr(host.ledger, "_event", fail_on_split)

    req = DecisionRequest(
        dispatch_text="查天气",
        user_text="查天气",
        raw_user_text="好的，顺便查天气",
        active=[],
        plugins=await host.registry.plugins(),
        task_agent_available=True,
    )
    split_ctx = SplitTaskContext(
        split_reason="separate weather request",
        original_user_text="好的，顺便查天气",
        permission_choice="once",
    )
    with pytest.raises(RuntimeError, match="simulated split event write failure"):
        await host.brain._file_new_commission(
            "查天气",
            "查天气",
            lanlan_name="Lan",
            conversation_id=None,
            lang="zh",
            source="dispatch",
            source_message_ref=None,
            input_mode="text",
            request=req,
            triage=Triage(kind="new", model_calls=1),
            calls=1,
            split_context=split_ctx,
        )

    # Transaction rolled back completely: no orphan queued commission left behind.
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_permission_reply_also_new_big_model_can_overrule_false_split_and_deferred_cases_never_file(
    server, hosts, tmp_path, monkeypatch
):
    import json as _json

    from nekopower.host.decision import DecisionRequest, LexicalDecisionModel
    from tests.unit.nekopower.test_host_decision import commission

    async def run_backup(_args: dict[str, Any]) -> dict[str, Any]:
        return finish({"ok": True})

    server.add_plugin(
        plugin("backup", "Back up files", [entry("run", "Run backup")], keywords=["backup", "备份"]),
        run=run_backup,
    )

    # 1. Big model select() sees ORIGINAL_USER_UTTERANCE and overrules false split with route="none"
    # (and any preference returned on that rejected split must NOT be persisted).
    q = {"kind": "permission", "category": "run_command", "detail": {"command": "rm -rf tmp"}, "options": ["once", "deny"], "id": "q1"}
    waiting = commission("c1", "clean temp files", route="task_agent", status="waiting_user", pending_question=_json.dumps(q))
    decisions = FakeDecisionLLM(
        fine=[
            {
                "route": "none",
                "preference": "always back up before deleting",
                "reason": "actually a precondition on the waiting approval",
            }
        ]
    )
    decisions.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": False,
            "split_reason": "looks like a backup task",
            "also_new_task": "先把备份做好",
        }
    ]
    host = _host(hosts, tmp_path, server, decisions)
    host.brain._decision = LexicalDecisionModel(decisions)

    async def req(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="可以，但先把备份做好再删",
            user_text="可以，但先把备份做好再删",
            raw_user_text="可以，但先把备份做好再删",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req)
    monkeypatch.setattr(host.brain, "answer", lambda *_a, **_k: asyncio.sleep(0, result=True))

    receipt = await host.brain._first_round(
        "可以，但先把备份做好再删",
        "可以，但先把备份做好再删",
        "Lan",
        None,
        "zh",
        "dispatch",
        raw_user_text="可以，但先把备份做好再删",
    )
    await host.brain.settle()
    assert receipt.kind == "answered"
    assert receipt.also_receipt is not None and receipt.also_receipt.kind == "accepted"
    # Overruled by big-model select() -> no plugin run executed, commission marked failed,
    # and preference on the rejected split was NOT persisted.
    assert server.runs() == []
    c2 = await host.ledger.get(receipt.also_receipt.commission_id)
    assert c2 is not None and c2.status == "failed"
    assert await host.preferences.render("always back up before deleting") == ""

    # 1b. Model-paraphrased PR keyword NOT in verbatim user words must NOT grant pr_auto_allowed;
    # verbatim double-space path and verbatim PR keyword ARE preserved/honored.
    decisions_pr_fake = FakeDecisionLLM(fine=[{"route": "task_agent"}])
    decisions_pr_fake.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions_pr_fake.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": False,
            "split_reason": "separate notes cleanup",
            "also_new_task": "整理 GitHub 项目笔记 /tmp/Q1  report.csv",
        }
    ]
    host.brain._decision = LexicalDecisionModel(decisions_pr_fake)

    async def req_no_pr(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="同意，另外整理项目笔记 /tmp/Q1  report.csv",
            user_text="同意，另外整理项目笔记 /tmp/Q1  report.csv",
            raw_user_text="同意，另外整理项目笔记 /tmp/Q1  report.csv",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_no_pr)
    r_fake_pr = await host.brain._first_round(
        "同意，另外整理项目笔记 /tmp/Q1  report.csv",
        "同意，另外整理项目笔记 /tmp/Q1  report.csv",
        "Lan",
        None,
        "zh",
        "dispatch",
        raw_user_text="同意，另外整理项目笔记 /tmp/Q1  report.csv",
    )
    assert r_fake_pr.also_receipt is not None and r_fake_pr.also_receipt.commission_id is not None
    c_fake_pr = await host.ledger.get(r_fake_pr.also_receipt.commission_id)
    assert c_fake_pr is not None
    assert c_fake_pr.pr_auto_allowed == 0
    assert "/tmp/Q1  report.csv" in c_fake_pr.dispatch_text and "/tmp/Q1  report.csv" in c_fake_pr.user_text

    # Verbatim user PR clause grants pr_auto_allowed=1.
    decisions_pr_real = FakeDecisionLLM(fine=[{"route": "task_agent"}])
    decisions_pr_real.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions_pr_real.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": False,
            "split_reason": "separate bugfix PR",
            "also_new_task": "帮我修这个 bug 并开个 PR",
        }
    ]
    host.brain._decision = LexicalDecisionModel(decisions_pr_real)

    async def req_real_pr(*_args: Any, **_kwargs: Any) -> DecisionRequest:
        return DecisionRequest(
            dispatch_text="同意，另外帮我修这个 bug 并开个 PR",
            user_text="同意，另外帮我修这个 bug 并开个 PR",
            raw_user_text="同意，另外帮我修这个 bug 并开个 PR",
            active=[waiting],
            plugins=await host.registry.plugins(),
            task_agent_available=True,
        )

    monkeypatch.setattr(host.brain, "_request", req_real_pr)
    r_real_pr = await host.brain._first_round(
        "同意，另外帮我修这个 bug 并开个 PR",
        "同意，另外帮我修这个 bug 并开个 PR",
        "Lan",
        None,
        "zh",
        "dispatch",
        raw_user_text="同意，另外帮我修这个 bug 并开个 PR",
    )
    assert r_real_pr.also_receipt is not None and r_real_pr.also_receipt.commission_id is not None
    c_real_pr = await host.ledger.get(r_real_pr.also_receipt.commission_id)
    assert c_real_pr is not None and c_real_pr.pr_auto_allowed == 1
    await host.brain.settle()
    monkeypatch.setattr(host.brain, "_request", req)

    # 2. Failed permission delivery -> Target 2 is NEVER filed and receipt sets also_new_not_dispatched=True.
    decisions2 = FakeDecisionLLM()
    decisions2.under_way = [{"does": "answer", "items": [1], "named": False, "also_new": True}]
    decisions2.choices = [
        {
            "answers": 1,
            "relation": "independent_new_task",
            "choice": "once",
            "has_note": False,
            "split_reason": "separate weather query",
            "also_new_task": "查天气",
        }
    ]
    host.brain._decision = LexicalDecisionModel(decisions2)
    monkeypatch.setattr(host.brain, "answer", lambda *_a, **_k: asyncio.sleep(0, result=False))
    before_count = len(await host.ledger.select(lanlan_name="Lan"))
    receipt_undelivered = await host.brain._first_round(
        "好的，顺便查天气", "好的，顺便查天气", "Lan", None, "zh", "dispatch", raw_user_text="好的，顺便查天气"
    )
    assert receipt_undelivered.kind == "ambiguous"
    assert receipt_undelivered.also_new_not_dispatched is True
    assert len(await host.ledger.select(lanlan_name="Lan")) == before_count
