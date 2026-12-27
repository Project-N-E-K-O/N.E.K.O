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

"""The capability gateway, asked directly: tools, calls, permissions.

Nothing here opens a socket; ``test_host_gateway_http.py`` covers the listener
and a task agent using it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import create_autospec

import pytest

from config.prompts.prompts_nekopower_builtin import (
    BUILTIN_GROUP_GUIDANCE,
    BUILTIN_GROUP_SUMMARIES,
    TOOL_GROUP_ARGUMENT,
    TOOL_GROUPS_INTRO,
)
from nekopower.host.capabilities import (
    BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_HEADLESS_BROWSER,
    BUILTIN_GROUP_KEYBOARD_MOUSE,
    BUILTIN_GROUPS,
    BuiltinImage,
    BuiltinOutcome,
    builtin_tool,
)
from nekopower.host import call_audit
from nekopower.host.gateway import CALL_TOOL, SEARCH_TOOL
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, wait_until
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
async def host(server: FakePluginServer, tmp_path: Any) -> Any:
    built = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    yield built
    await built.shutdown()


def _returns(envelope: dict[str, Any]) -> Any:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        return envelope

    return handler


def _catalog(server: FakePluginServer) -> None:
    async def today(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"sunny in {args.get('city')}"})

    server.add_plugin(
        plugin(
            "weather",
            "Weather lookups",
            [
                entry(
                    "today",
                    "Today's weather for a city",
                    input_schema={"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
                ),
                entry("admin", "Reset the cache", metadata={"agent_hidden": True}),
            ],
        ),
        today=today,
    )
    server.add_plugin(
        plugin("lamp", "Controls the desk lamp", [entry("switch", "Turn the lamp on or off")]),
        switch=_returns(finish({"reply": "lamp is off"})),
    )
    server.add_plugin(plugin("radio", "Plays radio", [entry("play", "Play a station")], passive=True))


async def _commission(host: Any, **values: Any) -> Any:
    fields = {
        "lanlan_name": "Lan",
        "title": "plan the trip",
        "dispatch_text": "plan the trip",
        "user_text": "帮我规划一下行程",
        "source": "dispatch",
        "route": "task_agent",
        "conversation_id": "conv-3",
        "lang": "en",
    }
    fields.update(values)
    commission, _created = await host.ledger.create(**fields)
    await host.ledger.transition(commission.id, "working")
    return commission


def _grant(
    host: Any, commission: Any, *candidates: str, images: bool = False, loaded: tuple[str, ...] = BUILTIN_GROUPS
) -> Any:
    """Issue a token for a commission; ``images`` says whether its model sees pictures.

    ``loaded`` names the groups of built-in tools the task agent is taken to
    have loaded already, both unless said otherwise: most tests here are
    about what a call does once it is carried out. A token as it is issued
    has loaded none (``loaded=()``).
    """
    token = host.gateway.issue(commission.id, candidate_plugin_ids=candidates, supports_images=images)
    grant = host.gateway._grant(token)
    grant.loaded_groups.update(loaded)
    return grant


async def _rpc(host: Any, grant: Any, method: str, params: dict[str, Any] | None = None, request_id: Any = 1) -> Any:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return await host.gateway.handle(grant, message)


async def _call(host: Any, grant: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    answer = await _rpc(host, grant, "tools/call", {"name": name, "arguments": arguments or {}})
    return answer["result"]


def _text(result: dict[str, Any]) -> str:
    return "\n".join(item["text"] for item in result["content"])


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


async def test_parallel_gateway_calls_keep_their_own_plugin_runs(host, server):
    _catalog(server)
    commission = await _commission(host, session_id="stable-session")
    grant = _grant(host, commission)
    await asyncio.gather(
        _call(host, grant, "plugin__weather__today", {"city": "PrivateCity"}),
        _call(host, grant, "plugin__lamp__switch"),
    )
    records = await host.ledger.run(lambda db: call_audit.read_trace(db, commission.id, now=host.ledger._clock()))
    by_id = {r["call_id"]: r for r in records}
    children = [r for r in records if r["kind"] == "plugin"]
    assert len(children) == 2 and len({r["run_id"] for r in children}) == 2
    for child in children:
        gateway = by_id[child["parent_call_id"]]
        assert gateway["kind"] == "gateway" and gateway["target"] == child["target"]
        assert gateway["parent_call_id"] == commission.id and child["session_id"] == "stable-session"
    assert "PrivateCity" not in json.dumps(records)


async def test_initialize_ping_and_unknown_methods(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host))

    initialized = await _rpc(host, grant, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})
    newer = await _rpc(host, grant, "initialize", {"protocolVersion": "2099-01-01"})
    ping = await _rpc(host, grant, "ping")
    unknown = await _rpc(host, grant, "resources/list")

    assert initialized["result"]["protocolVersion"] == "2025-03-26"
    assert initialized["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert initialized["result"]["serverInfo"]["name"] == "nekopower-gateway"
    # A version it does not know is answered with the newest one it does.
    assert newer["result"]["protocolVersion"] == "2025-06-18"
    assert ping == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert unknown["error"]["code"] == -32601


async def test_notifications_get_no_answer_and_bad_messages_an_error(host, server):
    grant = _grant(host, await _commission(host))

    assert await host.gateway.handle(grant, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert (await host.gateway.handle(grant, {"id": 1, "method": "ping"}))["error"]["code"] == -32600
    assert (await host.gateway.handle(grant, "ping"))["error"]["code"] == -32600
    batch = await host.gateway.handle(
        grant,
        [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}],
    )
    assert batch == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


# ---------------------------------------------------------------------------
# What is offered
# ---------------------------------------------------------------------------


async def test_only_the_two_tools_are_listed_and_what_was_picked_for_a_commission_is_told_with_it(host, server):
    _catalog(server)
    commission = await _commission(host)
    grant = _grant(host, commission, "weather")
    plain = await _commission(host, title="something else")
    plain_grant = _grant(host, plain)

    tools = (await _rpc(host, grant, "tools/list"))["result"]["tools"]
    picked = await host.gateway.candidate_definitions(commission.id)

    # The tools are the same whatever was picked: a session takes several
    # commissions, and its tool definitions stay as they are.
    assert [tool["name"] for tool in tools] == [SEARCH_TOOL, CALL_TOOL]
    assert tools == (await _rpc(host, plain_grant, "tools/list"))["result"]["tools"]
    assert [item["name"] for item in picked] == ["plugin__weather__today"]
    weather = picked[0]
    assert weather["description"] == "weather: today. Today's weather for a city"
    assert weather["inputSchema"]["required"] == ["city"]
    # Nothing is told with a commission nothing was picked for, or one without a token.
    assert await host.gateway.candidate_definitions(plain.id) == []
    assert await host.gateway.candidate_definitions("no-such-commission") == []
    host.gateway.revoke(commission.id)
    assert await host.gateway.candidate_definitions(commission.id) == []


async def test_what_was_picked_is_called_by_name_through_the_call_tool_or_directly(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host), "weather")

    through = await _call(host, grant, CALL_TOOL, {"name": "plugin__weather__today", "arguments": {"city": "Lyon"}})
    # A client that lists none of them may still know the name.
    direct = await _call(host, grant, "plugin__weather__today", {"city": "Nice"})

    assert (through["isError"], direct["isError"]) == (False, False)
    assert [call["args"]["city"] for call in server.calls] == ["Lyon", "Nice"]


async def test_hidden_entries_and_passive_plugins_are_never_served(host, server):
    _catalog(server)
    commission = await _commission(host)
    grant = _grant(host, commission, "weather", "lamp", "radio")

    names = [item["name"] for item in await host.gateway.candidate_definitions(commission.id)]
    hidden = await _call(host, grant, "plugin__weather__admin")
    passive = await _call(host, grant, CALL_TOOL, {"name": "plugin__radio__play"})
    found = _text(await _call(host, grant, SEARCH_TOOL, {"query": "radio station cache reset"}))

    # What is told with the commission is what can be called, and nothing else.
    assert names == ["plugin__weather__today", "plugin__lamp__switch"]
    assert hidden["isError"] and "no capability named plugin__weather__admin" in _text(hidden)
    assert passive["isError"]
    assert "plugin__radio__play" not in found and "plugin__weather__admin" not in found
    assert server.calls == []


async def test_without_any_capability_the_two_tools_are_offered_all_the_same(host, server):
    grant = _grant(host, await _commission(host))

    # A session keeps the tools it was opened with, and what can be called changes while it
    # lasts: a plugin installed later is reached through these two.
    tools = (await _rpc(host, grant, "tools/list"))["result"]["tools"]
    assert [tool["name"] for tool in tools] == [SEARCH_TOOL, CALL_TOOL]
    # The plain search tool: no group of built-in tools is told of. It takes ``group`` all
    # the same, by itself: the session keeps this definition, and a group that is switched
    # on later is loaded through it.
    assert tools[0] == PLAIN_SEARCH_TOOL
    assert "required" not in tools[0]["inputSchema"] and "enum" not in tools[0]["inputSchema"]["properties"]["group"]
    found = await _call(host, grant, SEARCH_TOOL, {"query": "what the weather is"})
    # Said for now only: the session goes on, and what can be called changes.
    assert _text(found).startswith("No capabilities are available right now.")
    assert "search again when a later commission needs one" in _text(found)

    _catalog(server)
    host.registry.invalidate()
    assert (await _rpc(host, grant, "tools/list"))["result"]["tools"] == tools
    assert "plugin__weather__today" in _text(await _call(host, grant, SEARCH_TOOL, {"query": "what the weather is"}))


async def test_listed_tools_stay_within_the_token_budget(host, server):
    from config.nekopower_settings import GATEWAY_TOOL_DESCRIPTION_MAX_TOKENS, GATEWAY_TOOL_LIST_MAX_TOKENS
    from utils.tokenize import count_tokens

    entries = [entry(f"entry{n}", "does something " + "very specific " * 400) for n in range(60)]
    server.add_plugin(plugin("big", "A plugin with many entries", entries), entry59=_returns(finish({"reply": "ok"})))
    commission = await _commission(host)
    grant = _grant(host, commission, "big")

    tools = (await _rpc(host, grant, "tools/list"))["result"]["tools"]
    listed = await host.gateway.candidate_definitions(commission.id)

    assert all(item["name"].startswith("plugin__") for item in listed)
    assert 0 < len(listed) < 60
    assert count_tokens(json.dumps(listed, ensure_ascii=False)) <= GATEWAY_TOOL_LIST_MAX_TOKENS + 2 * len(listed)
    assert all(count_tokens(tool["description"]) <= GATEWAY_TOOL_DESCRIPTION_MAX_TOKENS for tool in listed)
    # What did not fit is still reachable.
    assert [tool["name"] for tool in tools] == [SEARCH_TOOL, CALL_TOOL]
    reachable = await _call(host, grant, CALL_TOOL, {"name": "plugin__big__entry59"})
    assert not reachable["isError"]


async def test_search_finds_capabilities_by_what_they_do(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host))

    found = _text(await _call(host, grant, SEARCH_TOOL, {"query": "turn off the lamp"}))
    nothing = _text(await _call(host, grant, SEARCH_TOOL, {"query": "zzz"}))

    definitions = [json.loads(line) for line in found.splitlines()]
    assert definitions[0]["name"] == "plugin__lamp__switch"
    assert definitions[0]["inputSchema"] == {"type": "object", "properties": {}}
    assert nothing == "No capability matches 'zzz'."


# ---------------------------------------------------------------------------
# Calling a plugin entry
# ---------------------------------------------------------------------------


async def test_call_goes_through_the_same_runs_request_with_ctx(host, server):
    _catalog(server)
    commission = await _commission(host)
    grant = _grant(host, commission, "weather")

    result = await _call(host, grant, "plugin__weather__today", {"city": "Paris"})

    assert result["isError"] is False
    assert _text(result).startswith("sunny in Paris")
    (request,) = server.run_requests
    assert set(request) == {"task_id", "plugin_id", "entry_id", "args"}
    assert (request["task_id"], request["plugin_id"], request["entry_id"]) == (commission.id, "weather", "today")
    assert request["args"]["city"] == "Paris"
    assert request["args"]["_ctx"] == {
        "lanlan_name": "Lan",
        "conversation_id": "conv-3",
        "latest_user_request": "帮我规划一下行程",
        "entry_timeout": None,
    }
    runs = [event.payload for event in await host.ledger.events(commission.id) if event.type == "plugin_run"]
    assert runs == [{"run_id": server.runs()[0].run_id, "plugin_id": "weather", "entry_id": "today", "via": "gateway"}]


async def test_capability_call_reaches_an_entry_that_was_not_listed(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host), "weather")

    result = await _call(host, grant, CALL_TOOL, {"name": "plugin__lamp__switch", "arguments": {}})

    assert _text(result).startswith("lamp is off")
    assert [call["entry_id"] for call in server.calls] == ["switch"]


async def test_a_token_that_only_reads_finds_capabilities_and_calls_none(host, server):
    _catalog(server)
    commission = await _commission(host)
    token = host.gateway.issue(commission.id, candidate_plugin_ids=("weather",), reads_only=True)
    grant = host.gateway._grant(token)
    assert grant.reads_only is True

    # The two tools are told of as to any session, and what there is can be looked for.
    listed = await _rpc(host, grant, "tools/list")
    assert [tool["name"] for tool in listed["result"]["tools"]] == [SEARCH_TOOL, CALL_TOOL]
    found = await _call(host, grant, SEARCH_TOOL, {"query": "lamp"})
    assert not found["isError"] and "plugin__lamp__switch" in _text(found)
    # Nothing is called, through the call tool or by its name, and no group of built-in tools is handed over.
    for name, arguments in (
        (CALL_TOOL, {"name": "plugin__lamp__switch", "arguments": {}}),
        ("plugin__weather__today", {"city": "Paris"}),
        (CALL_TOOL, {"name": "computer", "arguments": {"action": "type", "text": "x"}}),
        (SEARCH_TOOL, {"group": "computer"}),
    ):
        refused = await _call(host, grant, name, arguments)
        assert refused["isError"] and "only reads and answers" in _text(refused), name
    assert server.calls == [] and server.run_requests == [] and grant.loaded_groups == set()
    # Nor is anything ruled on ahead for a call it will not make.
    await host.gateway.clear_call(commission.id, "plugin__lamp__switch", {})
    assert grant.cleared == {}

    # The same commission with a token like any calls as before.
    grant = host.gateway._grant(host.gateway.issue(commission.id, candidate_plugin_ids=("weather",)))
    assert grant.reads_only is False
    result = await _call(host, grant, CALL_TOOL, {"name": "plugin__lamp__switch", "arguments": {}})
    assert _text(result).startswith("lamp is off")


async def test_capability_call_needs_a_name(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, CALL_TOOL, {"arguments": {}})

    assert result["isError"]


async def test_result_fields_the_entry_declares_are_all_a_task_agent_gets(host, server):
    server.add_plugin(
        plugin("memo", "Memos", [entry("list", "List memos", llm_result_fields=["summary"])]),
        list=_returns(finish({"summary": "2 memos", "internal": {"token": "secret"}})),
    )
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__list")

    assert _text(result) == "2 memos"


async def test_data_is_added_when_the_entry_declares_no_result_fields(host, server):
    described = entry("list", "List memos")
    del described["llm_result_fields"]
    server.add_plugin(plugin("memo", "Memos", [described]), list=_returns(finish({"items": ["milk", "eggs"]})))
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__list")

    assert _text(result) == 'done\n{"items": ["milk", "eggs"]}'


async def test_data_is_added_when_the_plugin_list_shows_no_result_fields(host, server):
    # ``GET /plugins`` lists ``[]`` for an entry that declares none.
    described = entry("list", "List memos")
    assert described["llm_result_fields"] == []
    server.add_plugin(plugin("memo", "Memos", [described]), list=_returns(finish({"items": ["milk", "eggs"]})))
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__list")

    assert _text(result) == 'done\n{"items": ["milk", "eggs"]}'


async def test_result_fields_are_read_before_the_call(host, server):
    async def listing(args: dict[str, Any]) -> dict[str, Any]:
        # The plugin is switched off while it runs: the list no longer shows it.
        server.catalog.clear()
        host.registry.invalidate()
        return finish({"summary": "2 memos", "internal": {"token": "secret"}})

    server.add_plugin(plugin("memo", "Memos", [entry("list", "List memos", llm_result_fields=["summary"])]), list=listing)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__list")

    assert _text(result) == "2 memos"


async def test_failed_run_is_an_error_result(host, server):
    server.add_plugin(plugin("memo", "Memos", [entry("list", "List memos")]), list=_returns(failure("storage offline")))
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__list")

    assert result["isError"] is True
    assert "storage offline" in _text(result)


async def test_confirmation_request_is_passed_to_the_task_agent_as_such(host, server):
    server.add_plugin(
        plugin("memo", "Memos", [entry("purge", "Delete all memos", llm_result_fields=["reply"])]),
        purge=_returns(finish({"needs_confirmation": True, "reply": "really delete 3 memos?"})),
    )
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__purge")

    assert result["isError"] is False
    assert _text(result) == (
        "[The plugin did not carry this out: it needs the user's confirmation or a clarification first.]\n"
        "really delete 3 memos?"
    )


async def test_deferred_result_is_marked(host, server):
    server.add_plugin(
        plugin("memo", "Memos", [entry("remind", "Remind later", llm_result_fields=["reply"])]),
        remind=_returns(finish({"deferred": True, "reply": "will remind at five"})),
    )
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__remind")

    assert _text(result) == "[Accepted; the plugin completes this later on its own.]\nwill remind at five"


async def test_result_text_is_capped_in_tokens(host, server):
    from config.nekopower_settings import GATEWAY_RESULT_MAX_TOKENS
    from utils.tokenize import count_tokens

    # No declared result fields: the data itself is handed over, and that is
    # where a result can get large.
    described = entry("dump", "Dump everything")
    del described["llm_result_fields"]
    server.add_plugin(plugin("memo", "Memos", [described]), dump=_returns(finish({"text": "word " * 20000})))
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__dump")

    text = _text(result)
    assert text.splitlines()[0] == "done"
    assert text.splitlines()[1].startswith('{"text": "word word')
    assert GATEWAY_RESULT_MAX_TOKENS - 50 <= count_tokens(text) <= GATEWAY_RESULT_MAX_TOKENS


async def test_a_commission_that_ended_can_call_nothing(host, server):
    _catalog(server)
    commission = await _commission(host)
    grant = _grant(host, commission, "weather")
    await host.ledger.transition(commission.id, "cancelled")

    result = await _call(host, grant, "plugin__weather__today", {"city": "Paris"})

    assert result["isError"] and "no longer under way" in _text(result)
    assert server.calls == []


async def test_tokens_are_per_commission_and_revocable(host, server):
    one = await _commission(host)
    two = await _commission(host, title="other")
    first = host.gateway.issue(one.id)
    second = host.gateway.issue(two.id)

    assert first != second
    assert host.gateway._grant(first).commission_id == one.id
    assert host.gateway._grant(second).commission_id == two.id
    assert host.gateway._grant("made-up") is None and host.gateway._grant(None) is None

    reissued = host.gateway.issue(one.id)
    assert host.gateway._grant(first) is None
    assert host.gateway._grant(reissued).commission_id == one.id
    host.gateway.revoke(one.id)
    assert host.gateway._grant(reissued) is None
    assert host.gateway._grant(second) is not None


# ---------------------------------------------------------------------------
# Permissions at the gateway's entry
# ---------------------------------------------------------------------------


class Asker:
    def __init__(self, choice: str) -> None:
        self.choice = choice
        self.asked: list[Any] = []

    async def __call__(self, commission_id: str, ask: Any) -> str:
        self.asked.append((commission_id, ask))
        return self.choice


def _mcp(server: FakePluginServer) -> None:
    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                # As the adapter registers them: named "[server] tool", reading ``summary``.
                entry("mcp_notes_search", "Search the notes", name="[notes] search", llm_result_fields=["summary"]),
                entry("mcp_notes_create", "Create a note", name="[notes] create", llm_result_fields=["summary"]),
                entry("mcp_calendar_today", "Today's events", name="[calendar] today", llm_result_fields=["summary"]),
                entry("connect_server", "Connect an MCP server", name="Connect"),
            ],
        ),
        mcp_notes_search=_returns(finish({"summary": "3 notes"})),
        mcp_notes_create=_returns(finish({"summary": "created"})),
        mcp_calendar_today=_returns(finish({"summary": "no events"})),
        connect_server=_returns(finish({"reply": "connected"})),
    )


async def test_plugin_entries_are_allowed_without_asking(host, server):
    _catalog(server)
    asker = Asker("deny")
    host.permissions.set_asker(asker)
    grant = _grant(host, await _commission(host), "weather")

    result = await _call(host, grant, "plugin__weather__today", {"city": "Paris"})

    assert not result["isError"]
    assert asker.asked == []


async def test_gateway_observes_the_plugin_switch_after_asking(host, server, monkeypatch):
    _catalog(server)
    await host.permission_store.set_mode("plugin_entry", "first_ask")
    enabled = True
    monkeypatch.setattr(host.gateway._registry, "plugins_enabled", lambda: enabled)

    async def switch_off(_cid, _question):
        nonlocal enabled
        enabled = False
        return "once"

    host.permissions.set_asker(switch_off)
    grant = _grant(host, await _commission(host), "weather")
    result = await _call(host, grant, "plugin__weather__today", {"city": "Paris"})
    assert result["isError"] and not server.run_requests


async def test_gateway_refuses_a_different_mcp_target_on_the_same_catalog_entry(host, server):
    _mcp(server)
    grant = _grant(host, await _commission(host))

    async def change_target(_cid, _question):
        registered = next(item for item in server.catalog if item["id"] == "mcp_adapter")
        target = next(item for item in registered["entries"] if item["id"] == "mcp_notes_search")
        target["name"] = "[other] search"
        host.catalog.invalidate()
        return "once"

    host.permissions.set_asker(change_target)
    result = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})
    assert result["isError"] and "approved plugin entry has changed" in _text(result)
    assert not server.run_requests


async def test_plugin_entries_can_be_forbidden_in_the_settings(host, server):
    _catalog(server)
    await host.permission_store.set_mode("plugin_entry", "deny")
    commission = await _commission(host)
    grant = _grant(host, commission, "weather")

    result = await _call(host, grant, "plugin__weather__today", {"city": "Paris"})

    assert result["isError"] and "the permission settings forbid this" in _text(result)
    assert server.calls == []
    denied = [event for event in await host.ledger.events(commission.id) if event.type == "capability_denied"]
    assert denied[0].payload["capability"] == "plugin:weather:today"


async def test_each_mcp_server_is_asked_about_once_when_always_is_chosen(host, server):
    _mcp(server)
    asker = Asker("always")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)

    first = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})
    second = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__create"})
    third = await _call(host, grant, CALL_TOOL, {"name": "mcp__calendar__today"})

    assert [_text(result) for result in (first, second, third)] == ["3 notes", "created", "no events"]
    assert [(cid, ask.category, ask.key) for cid, ask in asker.asked] == [
        (commission.id, "mcp_server", "notes"),
        (commission.id, "mcp_server", "calendar"),
    ]
    assert asker.asked[0][1].detail["capability"] == "mcp:notes:search"
    assert await host.permission_store.mode("mcp_server", "notes") == "allow"
    # The call itself is the adapter's entry, through the same runs request.
    assert [call["entry_id"] for call in server.calls] == ["mcp_notes_search", "mcp_notes_create", "mcp_calendar_today"]


async def test_declined_mcp_server_is_not_called(host, server):
    _mcp(server)
    host.permissions.set_asker(Asker("deny"))
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})

    assert result["isError"] and "the user declined" in _text(result)
    assert server.calls == []


async def test_the_adapters_own_entries_stay_plugin_entries(host, server):
    _mcp(server)
    asker = Asker("deny")
    host.permissions.set_asker(asker)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, CALL_TOOL, {"name": "plugin__mcp_adapter__connect_server"})

    assert _text(result).startswith("connected")
    assert asker.asked == []


async def test_the_adapters_entries_that_call_any_server_are_not_served(host, server):
    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                entry("mcp_notes_search", "Search the notes", name="[notes] search", llm_result_fields=["summary"]),
                entry("call_tool", "Call a tool of a configured MCP server", name="Call MCP Tool"),
                entry("gateway_invoke", "Call an MCP tool through Gateway Core", name="Gateway Invoke"),
            ],
        ),
        call_tool=_returns(finish({"summary": "called"})),
        gateway_invoke=_returns(finish({"summary": "called"})),
    )
    asker = Asker("deny")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission, "mcp_adapter")

    names = [item["name"] for item in await host.gateway.candidate_definitions(commission.id)]
    direct = await _call(host, grant, "plugin__mcp_adapter__call_tool", {"server_name": "notes", "tool_name": "search"})
    through = await _call(host, grant, CALL_TOOL, {"name": "plugin__mcp_adapter__gateway_invoke"})
    found = _text(await _call(host, grant, SEARCH_TOOL, {"query": "call MCP tool gateway invoke"}))

    # Each server's tools are served on their own, under that server's permission.
    assert names == ["mcp__notes__search"]
    assert direct["isError"] and through["isError"]
    assert "call_tool" not in found and "gateway_invoke" not in found
    assert server.calls == [] and asker.asked == []


async def test_entries_whose_names_differ_only_in_where_the_separator_falls_are_told_apart(host, server):
    server.add_plugin(plugin("a__b", "First", [entry("c", "First entry")]), c=_returns(finish({"reply": "first"})))
    server.add_plugin(plugin("a", "Second", [entry("b__c", "Second entry")]), b__c=_returns(finish({"reply": "second"})))
    commission = await _commission(host)
    grant = _grant(host, commission, "a__b", "a")

    tools = [item["name"] for item in await host.gateway.candidate_definitions(commission.id)]

    assert len(tools) == 2 and len(set(tools)) == 2
    answers = [_text(await _call(host, grant, name)).splitlines()[0] for name in tools]
    assert sorted(answers) == ["first", "second"]
    assert sorted((call["plugin_id"], call["entry_id"]) for call in server.calls) == [("a", "b__c"), ("a__b", "c")]


def test_tool_names_keep_the_parts_apart():
    from nekopower.host.capabilities import gateway_tool_name

    assert gateway_tool_name("plugin", "a__b", "c") != gateway_tool_name("plugin", "a", "b__c")
    assert gateway_tool_name("plugin", "a_", "b") != gateway_tool_name("plugin", "a", "_b")
    assert gateway_tool_name("plugin", "weather", "today") == "plugin__weather__today"


async def test_a_name_two_capabilities_share_is_served_for_neither(host, server):
    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [
                entry("mcp_notes_search", "Search the notes", name="[notes] search", llm_result_fields=["summary"]),
                entry("mcp_notes_search_2", "Search the notes again", name="[notes] search", llm_result_fields=["summary"]),
            ],
        ),
        mcp_notes_search=_returns(finish({"summary": "first"})),
        mcp_notes_search_2=_returns(finish({"summary": "second"})),
    )
    host.permissions.set_asker(Asker("once"))
    grant = _grant(host, await _commission(host), "mcp_adapter")

    result = await _call(host, grant, "mcp__notes__search")

    assert result["isError"] and "no capability named" in _text(result)
    assert server.calls == []


# ---------------------------------------------------------------------------
# The listener's edges, without a socket
# ---------------------------------------------------------------------------


async def test_revocation_then_disconnect_finishes_a_pending_audit_insert(host, server, monkeypatch):
    import threading

    _catalog(server)
    commission = await _commission(host)
    grant = _grant(host, commission)
    inserting = asyncio.Event()
    commit = threading.Event()
    loop = asyncio.get_running_loop()
    ensure = call_audit._ensure_commissions

    def pause_insert(*args, **kwargs):
        result = ensure(*args, **kwargs)
        loop.call_soon_threadsafe(inserting.set)
        assert commit.wait(5)
        return result

    monkeypatch.setattr(call_audit, "_ensure_commissions", pause_insert)
    incoming = asyncio.Queue()
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "plugin__weather__today"}}
    await incoming.put({"type": "http.request", "body": json.dumps(message).encode()})
    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [(b"authorization", f"Bearer {grant.token}".encode())]}

    async def send(response):
        pytest.fail(f"the disconnected client was sent {response['type']}")

    serving = asyncio.create_task(host.gateway._asgi(scope, incoming.get, send))
    try:
        await asyncio.wait_for(inserting.wait(), 3)
        (work,) = grant.in_flight
        host.gateway.revoke(commission.id)
        await asyncio.sleep(0)  # first cancellation reaches the pending audit insertion
        await incoming.put({"type": "http.disconnect"})
        await wait_until(lambda: work.cancelling() >= 2, what="the disconnect cancelling revoked work again")
    finally:
        commit.set()
        await asyncio.wait_for(serving, 3)
    assert work.cancelled() and not server.calls
    root, attempt = await host.ledger.run(lambda db: call_audit.read_trace(db, commission.id, now=host.ledger._clock()))
    assert (attempt["parent_call_id"], attempt["status"]) == (root["call_id"], "cancelled")
    assert attempt["ended_at"] is not None


async def test_a_token_replaced_while_the_body_arrives_is_refused(host, server):
    commission = await _commission(host)
    token = host.gateway.issue(commission.id)
    body_may_come = asyncio.Event()
    received: list[int] = []
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        received.append(1)
        if len(received) > 1:
            await asyncio.Event().wait()
        await body_may_come.wait()
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [(b"authorization", f"Bearer {token}".encode())]}
    serving = asyncio.ensure_future(host.gateway._asgi(scope, receive, send))
    await wait_until(lambda: received, what="the body being awaited")
    host.gateway.issue(commission.id)
    body_may_come.set()
    await asyncio.wait_for(serving, 5)

    assert sent[0]["status"] == 401


async def test_a_start_given_up_on_closes_its_listener(host, monkeypatch):
    import uvicorn

    serving: list[Any] = []
    ended: list[bool] = []

    async def serve(self: Any, sockets: Any = None) -> None:
        serving.append(self)
        try:
            while not self.should_exit:
                await asyncio.sleep(0.01)
        finally:
            ended.append(True)

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    starting = asyncio.ensure_future(host.gateway.start())
    try:
        await wait_until(lambda: serving, what="the listener being started")
        starting.cancel()
        await asyncio.gather(starting, return_exceptions=True)

        assert starting.cancelled()
        assert ended == [True]
        assert not host.gateway.started
    finally:
        for listener in serving:
            listener.should_exit = True


class _Listener:
    should_exit = False


async def test_stop_cancelled_while_waiting_for_the_listener_is_cancelled(host):
    listener_may_end = asyncio.Event()
    task = asyncio.ensure_future(listener_may_end.wait())
    host.gateway._server, host.gateway._serve_task, host.gateway._port = _Listener(), task, 1
    stopping = asyncio.ensure_future(host.gateway.stop())
    await asyncio.sleep(0.05)
    stopping.cancel()
    await asyncio.gather(stopping, return_exceptions=True)

    # The cancel reaches whoever called stop, and the listener is not left going.
    assert stopping.cancelled()
    await wait_until(task.done, what="the listener being closed")
    assert not host.gateway.started


async def test_a_listener_that_ends_cancelled_still_lets_stop_return(host):
    async def listener() -> None:
        await asyncio.sleep(0.05)
        raise asyncio.CancelledError

    task = asyncio.ensure_future(listener())
    host.gateway._server, host.gateway._serve_task, host.gateway._port = _Listener(), task, 1

    await asyncio.wait_for(host.gateway.stop(), 5)

    assert task.cancelled()
    assert not host.gateway.started


# ---------------------------------------------------------------------------
# A plugin that wants the user's confirmation
# ---------------------------------------------------------------------------


class UserAnswers:
    """Stands in for the waiting a task agent's own questions go through."""

    def __init__(self, text: str = "yes, delete them") -> None:
        self.text = text
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, commission_id: str, question: dict[str, Any]) -> dict[str, Any]:
        self.asked.append((commission_id, question))
        return {"text": self.text, "choice": None}


def _memo(server: FakePluginServer, data: dict[str, Any]) -> None:
    server.add_plugin(
        plugin("memo", "Memos", [entry("purge", "Delete all memos", llm_result_fields=["reply"])]),
        purge=_returns(finish(data)),
    )


async def test_a_plugins_request_for_confirmation_is_put_to_the_user_not_to_the_task_agent(host, server):
    _memo(server, {"needs_confirmation": True, "reply": "really delete 3 memos?"})
    user = UserAnswers("yes, delete them")
    host.gateway.set_ask_user(user)
    commission = await _commission(host)
    grant = _grant(host, commission)

    result = await _call(host, grant, "plugin__memo__purge")

    assert user.asked == [
        (
            commission.id,
            {
                "kind": "confirmation",
                "question": "really delete 3 memos?",
                "capability": "plugin:memo:purge",
                "title": "memo: purge",
            },
        )
    ]
    assert result["isError"] is False
    assert _text(result) == (
        "[The plugin did not carry this out: it needs the user's confirmation first. The user was asked and "
        'answered: "yes, delete them". Only if that is a go-ahead, call it again the way the plugin asks; '
        "otherwise leave it.]\nreally delete 3 memos?"
    )
    # The plugin was called once; calling it again is the task agent's next step.
    assert len(server.calls) == 1


async def test_confirm_required_status_is_a_request_for_confirmation_too(host, server):
    _memo(server, {"status": "confirm_required", "reply": "send the mail?"})
    user = UserAnswers("no")
    host.gateway.set_ask_user(user)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__purge")

    assert [question["question"] for _cid, question in user.asked] == ["send the mail?"]
    assert 'answered: "no"' in _text(result)


@pytest.mark.parametrize(
    "data",
    [
        {"action": "clarify", "reply": "which city?"},
        {"status": "clarify", "reply": "which city?"},
        {"status": "blocked", "reply": "not signed in"},
        # Marked as an observation only: nothing in it asks for anything.
        {"needs_confirmation": True, "observation_only": True, "reply": "noted"},
    ],
)
async def test_a_clarification_goes_back_to_the_task_agent_and_the_user_is_not_asked(host, server, data):
    _memo(server, data)
    user = UserAnswers()
    host.gateway.set_ask_user(user)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__purge")

    assert user.asked == []
    assert "The user was asked" not in _text(result)


async def test_deferred_result_is_not_put_to_the_user(host, server):
    _memo(server, {"deferred": True, "reply": "will remind at five"})
    user = UserAnswers()
    host.gateway.set_ask_user(user)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__purge")

    assert user.asked == []
    assert _text(result) == "[Accepted; the plugin completes this later on its own.]\nwill remind at five"


async def test_a_confirmation_that_cannot_be_asked_goes_back_to_the_task_agent_as_before(host, server):
    _memo(server, {"needs_confirmation": True, "reply": "really delete 3 memos?"})

    async def nobody(commission_id: str, question: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("the commission has no session to ask for")

    host.gateway.set_ask_user(nobody)
    grant = _grant(host, await _commission(host))

    result = await _call(host, grant, "plugin__memo__purge")

    assert _text(result) == (
        "[The plugin did not carry this out: it needs the user's confirmation or a clarification first.]\n"
        "really delete 3 memos?"
    )


async def test_the_question_put_to_the_user_is_capped_in_tokens(host, server):
    from config.nekopower_settings import GATEWAY_CONFIRMATION_QUESTION_MAX_TOKENS
    from utils.tokenize import count_tokens

    _memo(server, {"needs_confirmation": True, "reply": "confirm " + " ".join(f"word{n}" for n in range(2000))})
    user = UserAnswers()
    host.gateway.set_ask_user(user)
    grant = _grant(host, await _commission(host))

    await _call(host, grant, "plugin__memo__purge")

    assert count_tokens(user.asked[0][1]["question"]) <= GATEWAY_CONFIRMATION_QUESTION_MAX_TOKENS


# ---------------------------------------------------------------------------
# Built-in tools: keyboard and mouse, browser
# ---------------------------------------------------------------------------

COMPUTER = {
    "name": "computer",
    "description": "Operate the desktop with the mouse and the keyboard, one action per call.",
    "parameters": {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["screenshot", "click"]}},
        "required": ["action"],
    },
}
NAVIGATE = {
    "name": "browser_navigate_page",
    "description": "Go to a URL. Returns a snapshot of the loaded page.",
    "parameters": {"type": "object", "properties": {"url": {"type": "string"}}},
}
SCREENSHOT = {
    "name": "browser_take_screenshot",
    "description": "Take a screenshot of the page.",
    "parameters": {"type": "object", "properties": {}},
}
BUILTIN_NAMES = ["computer", "browser_navigate_page", "browser_take_screenshot"]


class Builtins:
    """A provider of three built-in tools whose calls are recorded.

    ``computer`` and ``browser_take_screenshot`` hand pictures back, so they
    need a model that sees them; ``browser_navigate_page`` does not.
    """

    def __init__(self) -> None:
        # name -> (group, definition, needs a model that sees pictures)
        self.definitions: dict[str, tuple[str, dict[str, Any], bool]] = {
            "computer": (BUILTIN_GROUP_KEYBOARD_MOUSE, COMPUTER, True),
            "browser_navigate_page": (BUILTIN_GROUP_BROWSER, NAVIGATE, False),
            "browser_take_screenshot": (BUILTIN_GROUP_BROWSER, SCREENSHOT, True),
        }
        self.switched_off: set[str] = set()
        # Why a tool that is switched off is, as the provider words it.
        self.reason = "switched off"
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.started = asyncio.Event()
        # Set to an event to keep a call going until the event is set.
        self.hold: asyncio.Event | None = None
        # Optional per-commission hold events for parallel browser tests.
        self.holds: dict[str, asyncio.Event] = {}
        self.started_commissions: dict[str, asyncio.Event] = {}
        self.cancelled: list[str] = []
        # A ``BuiltinOutcome`` to return, or an exception to raise.
        self.outcome: Any = None
        # Called at the start of every call; what it returns is kept in ``observed``.
        self.observe: Any = None
        self.observed: list[Any] = []

    def available(self) -> list[Any]:
        return [
            builtin_tool(
                group,
                definition,
                available=name not in self.switched_off,
                unavailable_reason=self.reason if name in self.switched_off else "",
                needs_images=needs_images,
            )
            for name, (group, definition, needs_images) in self.definitions.items()
        ]

    async def run(
        self, capability: Any, *, commission_id: str, arguments: dict[str, Any], reopen_agreement: Any = None,
        still_allowed: Any = None, require_open: bool = False,
    ) -> Any:
        if still_allowed is not None and not still_allowed():
            return BuiltinOutcome(False, "permission denied")
        if require_open and not self.open_for_reuse:
            return BuiltinOutcome(
                False,
                "The browser is no longer open. Nothing was done. Call the tool again when you still need the "
                "browser: the user is then asked before it is opened.",
            )
        self.calls.append((capability.tool_name, commission_id, dict(arguments)))
        self.reopened = [*self.reopened, reopen_agreement]
        if reopen_agreement is not None:
            # The call the user agreed to opens the browser again.
            self.closed_by_user = False
        if self.observe is not None:
            self.observed.append(self.observe())
        self.started.set()
        if commission_id in self.started_commissions:
            self.started_commissions[commission_id].set()
        hold = self.holds.get(commission_id, self.hold)
        if hold is not None:
            try:
                await hold.wait()
            except asyncio.CancelledError:
                self.cancelled.append(capability.tool_name)
                raise
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome or BuiltinOutcome(True, f"{capability.tool_name} done")

    async def released(self, group: str, commission_id: str) -> None:
        return None

    # Whether a visible browser window is already open or attached for ``auto`` reuse.
    open_for_reuse = False

    def browser_open_for_reuse(self) -> bool:
        return self.open_for_reuse and not self.closed_by_user

    # Whether the user closed the browser and has not agreed to another, as the real provider tells it.
    closed_by_user = False
    agreed = 0

    def browser_closed_by_user(self) -> bool:
        return self.closed_by_user

    # The agreement each call was carried out with, in order (None: none).
    reopened: list[Any] = []

    def browser_reopen_agreed(self) -> str:
        # Agreed to for one call: the browser stays closed until that call is carried out.
        self.agreed += 1
        return f"agreement-{self.agreed}"

    # What had been carried out each time a call of a browser tool was said to be over.
    over: list[int] = []
    # Which agreements were said to be over, in order.
    ended: list[Any] = []

    def browser_reopen_agreement_over(self, agreement: Any = None) -> None:
        self.over = [*self.over, len(self.calls)]
        self.ended = [*self.ended, agreement]


@pytest.fixture
async def builtin_host(server: FakePluginServer, tmp_path: Any) -> Any:
    provider = Builtins()
    built = make_host(tmp_path, server, decision_llm=FakeDecisionLLM(), builtins=provider)
    built.provider = provider
    yield built
    await built.shutdown()


@pytest.fixture
def short_wait(monkeypatch: Any) -> None:
    """A commission waits only a moment for a group another one occupies."""
    import config.nekopower_settings as settings

    monkeypatch.setattr(settings, "BUILTIN_OCCUPIED_WAIT_SECONDS", 0.05)


async def _tool_names(host: Any, grant: Any) -> list[str]:
    answer = await _rpc(host, grant, "tools/list")
    return [tool["name"] for tool in answer["result"]["tools"]]


async def test_declared_device_is_scoped_to_the_commission_and_still_needs_permission(builtin_host):
    host = builtin_host
    commission = await _commission(host)
    token = host.gateway.issue(commission.id, supports_images=True, first_turn_groups=("browser",))
    grant = host.gateway._grant(token)
    assert set(await _tool_names(host, grant)) == {SEARCH_TOOL, CALL_TOOL, "browser_navigate_page", "browser_take_screenshot"}
    assert not host.provider.calls and not grant.loaded_groups
    await host.permission_store.set_mode("browser", "deny")
    # Screenshot isn't a legacy first action. Seeing its schema doesn't authorize it.
    result = await _call(host, grant, "browser_take_screenshot")
    assert result["isError"] and "permission denied" in _text(result) and not host.provider.calls
    await host.permission_store.set_mode("browser", "allow")
    result = await _call(host, grant, "browser_take_screenshot")
    assert not result["isError"] and len(host.provider.calls) == 1 and not grant.loaded_groups
    next_token = host.gateway.issue(commission.id, supports_images=True)
    assert await _tool_names(host, host.gateway._grant(next_token)) == [SEARCH_TOOL, CALL_TOOL]


async def test_first_turn_listing_respects_availability_image_support_and_readonly_forks(builtin_host):
    host = builtin_host
    commission = await _commission(host)
    groups = BUILTIN_GROUPS
    token = host.gateway.issue(commission.id, first_turn_groups=groups)
    grant = host.gateway._grant(token)
    assert await _tool_names(host, grant) == [SEARCH_TOOL, CALL_TOOL, "browser_navigate_page"]
    host.provider.switched_off.add("browser_navigate_page")
    assert await _tool_names(host, grant) == [SEARCH_TOOL, CALL_TOOL]
    assert (await _call(host, grant, "browser_navigate_page"))["isError"]
    token = host.gateway.issue(commission.id, supports_images=True, first_turn_groups=groups, reads_only=True)
    assert await _tool_names(host, host.gateway._grant(token)) == [SEARCH_TOOL, CALL_TOOL]


def _cost(definition: dict[str, Any]) -> int:
    """The tokens one listed definition is counted as."""
    from utils.tokenize import count_tokens

    return count_tokens(json.dumps(definition, ensure_ascii=False))


async def test_compaction_keeps_only_groups_actually_used_and_rediscovery_restores_one(builtin_host):
    host = builtin_host
    commission = await _commission(host)
    token = host.gateway.issue(commission.id, supports_images=True, first_turn_groups=BUILTIN_GROUPS)
    grant = host.gateway._grant(token)
    await host.permission_store.set_mode("browser", "allow")

    async def listed(count, wanted=()):
        meta = {"nekopower/compactions": count, "nekopower/deviceIntent": list(wanted)}
        reply = await _rpc(host, grant, "tools/list", {"_meta": meta})
        return {item["name"] for item in reply["result"]["tools"]}

    assert {"computer", "browser_take_screenshot"} <= await listed(0)
    assert not (await _call(host, grant, "browser_take_screenshot"))["isError"]
    kept = await listed(1)
    assert "browser_take_screenshot" in kept and "computer" not in kept
    assert await listed(1) == kept
    assert await listed(2) == {SEARCH_TOOL, CALL_TOOL}
    assert await listed(1, ("browser",)) == {SEARCH_TOOL, CALL_TOOL}
    # Naming an old non-first tool no longer skips the group's guidance.
    refused = await _call(host, grant, "browser_take_screenshot")
    assert refused["isError"] and len(host.provider.calls) == 1
    assert not (await _call(host, grant, SEARCH_TOOL, {"group": "browser"}))["isError"]
    assert set(await _tool_names(host, grant)) == kept
    assert "computer" in await listed(3, ("keyboard_mouse",))
    assert await listed(4) == {SEARCH_TOOL, CALL_TOOL}


async def test_restored_compaction_count_alone_does_not_discard_a_used_group(builtin_host):
    host = builtin_host
    commission = await _commission(host)
    token = host.gateway.issue(commission.id, supports_images=True, first_turn_groups=("browser",))
    grant = host.gateway._grant(token)
    await host.permission_store.set_mode("browser", "allow")
    await _tool_names(host, grant)
    assert not (await _call(host, grant, "browser_take_screenshot"))["isError"]
    resumed = await host.gateway.tool_definitions(grant, compactions=100)
    assert "browser_take_screenshot" in {tool["name"] for tool in resumed}
    assert not (await _call(host, grant, "browser_take_screenshot"))["isError"]
    folded = await host.gateway.tool_definitions(grant, compactions=102, idle_device_cycle=True)
    assert {tool["name"] for tool in folded} == {SEARCH_TOOL, CALL_TOOL}


@pytest.mark.parametrize("idle_cycle", [False, True])
async def test_compaction_during_permission_preflight_and_device_execution(builtin_host, idle_cycle):
    host = builtin_host
    commission = await _commission(host)
    token = host.gateway.issue(commission.id, supports_images=True, first_turn_groups=("browser",))
    grant = host.gateway._grant(token)
    original = set(await _tool_names(host, grant))
    asked, answer = asyncio.Event(), asyncio.Event()

    async def ask(*_):
        asked.set()
        await answer.wait()
        return "once"

    async def listed(count):
        tools = await host.gateway.tool_definitions(grant, compactions=count, idle_device_cycle=idle_cycle)
        return {tool["name"] for tool in tools}

    host.permissions.set_asker(ask)
    preflight = asyncio.create_task(host.gateway.clear_call(commission.id, "browser_take_screenshot", {}))
    await asyncio.wait_for(asked.wait(), 5)
    assert await listed(1) == original
    answer.set()
    await preflight
    assert await listed(2) == original
    host.provider.hold = asyncio.Event()
    work = asyncio.create_task(_call(host, grant, "browser_take_screenshot"))
    try:
        await asyncio.wait_for(host.provider.started.wait(), 5)
        assert await listed(3) == original
        assert await listed(4) == original
    finally:
        host.provider.hold.set()
        assert not (await work)["isError"]
    assert await listed(5) == {SEARCH_TOOL, CALL_TOOL}


def _found(text: str) -> list[str]:
    """The names of the definitions a search returned."""
    return [json.loads(line)["name"] for line in text.splitlines() if line.startswith("{")]


# The search tool as it is offered when there is no group to load: what it
# was before the built-in tools came in groups, word for word.
PLAIN_SEARCH_TOOL = {
    "name": "capability_search",
    "description": (
        "Find further capabilities of the host (plugin entries and tools of connected services) "
        "by what they do. Returns their names, descriptions and argument schemas. Call one with "
        "capability_call."
    ),
    # ``group`` without a name to choose from: a group that is switched on while a session
    # lasts is named by a search result, and loaded with ``group`` alone.
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What the capability should do."},
            "group": {
                "type": "string",
                "description": "Instead of query: the tool group a search result names, to get its tools.",
            },
        },
    },
}
GROUPS_INTRO = TOOL_GROUPS_INTRO.format(call_tool="capability_call")
# The line about each group, ending in the call the group is started with.
GROUP_LINES = {
    "browser": (
        f"- browser: {BUILTIN_GROUP_SUMMARIES['browser']} "
        'First call: browser_navigate_page, arguments {"url": "..."}.'
    ),
    "desktop": (
        f"- desktop: {BUILTIN_GROUP_SUMMARIES['keyboard_mouse']} "
        'First call: computer, arguments {"action": "screenshot"}.'
    ),
}
LOADED_HEADER = (
    "The {name} tools follow, one definition per line. They are not tools of your own: call each "
    'through capability_call as {{"name": "<tool name>", "arguments": {{...}}}}.'
)


def _as_served(definition: dict[str, Any]) -> dict[str, Any]:
    """A built-in tool's definition the way the gateway hands it over."""
    return {
        "name": definition["name"],
        "description": definition["description"],
        "inputSchema": definition["parameters"],
    }


async def _search_tool(host: Any, grant: Any) -> dict[str, Any]:
    """The search tool as this commission is offered it."""
    tools = (await _rpc(host, grant, "tools/list"))["result"]["tools"]
    return next(tool for tool in tools if tool["name"] == SEARCH_TOOL)


async def _groups_on_offer(host: Any, grant: Any) -> list[str]:
    """The groups the search tool tells this commission of, as it names them."""
    search = await _search_tool(host, grant)
    # A line each in what the tool says of itself; the argument is not tied to them.
    assert "enum" not in search["inputSchema"]["properties"]["group"]
    return [line[2:].split(":")[0] for line in search["description"].splitlines() if line.startswith("- ")]


async def _load(host: Any, grant: Any, group: str) -> dict[str, Any]:
    return await _call(host, grant, SEARCH_TOOL, {"group": group})


@pytest.mark.parametrize("dsh_precheck", [False, True], ids=["builtin", "dsh"])
async def test_registered_browser_is_discovered_called_and_released_through_the_gateway(server, tmp_path, dsh_precheck):
    from nekopower.builtin.browser.tools import BrowserTools
    from nekopower.builtin.devices import BrowserDeviceProvider
    from nekopower.builtin.provider import BuiltinToolProvider

    registration = create_autospec(BrowserDeviceProvider, instance=True)
    driver = create_autospec(BrowserTools, instance=True)
    registration.tools.return_value = [({**NAVIGATE, "name": "browser_fixture"}, False)]
    registration.open_driver.return_value = driver
    driver.closed_by_user.return_value = False
    driver.window.return_value = None
    driver.call.return_value = BuiltinOutcome(True, "a page")
    def ports() -> set[int]:
        return {48911}

    devices = BuiltinToolProvider(state=lambda group: (True, ""), browser_provider=registration, own_ports=ports)
    host = make_host(tmp_path, server, builtins=devices)
    try:
        asker = Asker("once")
        host.permissions.set_asker(asker)
        commission = await _commission(host)
        grant = _grant(host, commission, loaded=())
        loaded = _served(_text(await _load(host, grant, "browser")))
        assert [item["name"] for item in loaded] == ["browser_fixture"]
        registration.open_driver.assert_not_called()
        arguments = {"name": "browser_fixture", "arguments": {"url": "https://example.org"}}
        if dsh_precheck:
            reply = await host.task_agents._cb_permission(
                commission.id, {"tool": CALL_TOOL, "category": "gateway", "arguments": arguments}
            )
            assert reply["allow"] is True
        result = await _call(host, grant, CALL_TOOL, arguments)
        assert _text(result) == "a page"
        assert len(asker.asked) == 1
        registration.open_driver.assert_called_once_with(own_ports=ports)
        assert driver.call.await_args.args == ("browser_fixture", arguments["arguments"])
        # Its operation receipt is released when the driver returns.
        assert driver.call.await_args.kwargs["refused"]() == "permission denied"
        assert host.leases.release(commission.id) == [BUILTIN_GROUP_BROWSER]
        await host.leases.settle()
        driver.released.assert_awaited_once_with(owner=commission.id)
    finally:
        await host.shutdown()


def _served(text: str) -> list[dict[str, Any]]:
    """The definitions in what loading a group, or a search, handed over."""
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


# -- what every request carries: one line about each group ---------------------


async def test_builtin_tools_are_not_listed_and_the_search_tool_tells_of_their_groups(builtin_host, server):
    _catalog(server)
    grant = _grant(builtin_host, await _commission(builtin_host), "weather", images=True, loaded=())

    tools = (await _rpc(builtin_host, grant, "tools/list"))["result"]["tools"]

    assert [tool["name"] for tool in tools] == [SEARCH_TOOL, CALL_TOOL]
    assert tools[0] == {
        "name": SEARCH_TOOL,
        "description": "\n".join(
            [PLAIN_SEARCH_TOOL["description"], GROUPS_INTRO, GROUP_LINES["browser"], GROUP_LINES["desktop"]]
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What the capability should do."},
                # Any name: the session keeps this definition, and a group that is switched
                # on while it lasts is named by a search result.
                "group": {
                    "type": "string",
                    "description": TOOL_GROUP_ARGUMENT,
                },
            },
        },
    }
    # Nothing of a built-in tool itself is in what every request carries:
    # not its definition, not its description, not how its group is used.
    # Of the browser's tools only the one a group is started with is named.
    sent = json.dumps(tools)
    for name, (_group, definition, _needs_images) in builtin_host.provider.definitions.items():
        assert f'"name": "{name}"' not in sent and definition["description"] not in sent
    assert sent.count("browser_") == 1 and "browser_take_screenshot" not in sent
    for guidance in BUILTIN_GROUP_GUIDANCE.values():
        assert guidance[:60] not in sent


async def test_without_a_group_to_load_the_search_tool_is_what_it_always_was(host, server):
    _catalog(server)
    grant = _grant(host, await _commission(host), "weather")

    tools = (await _rpc(host, grant, "tools/list"))["result"]["tools"]

    assert [tool["name"] for tool in tools] == [SEARCH_TOOL, CALL_TOOL]
    assert tools[0] == PLAIN_SEARCH_TOOL


async def test_the_groups_cost_the_plugin_entries_nothing_of_their_budget(builtin_host, server, monkeypatch):
    import config.nekopower_settings as settings

    _catalog(server)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, "weather", "lamp", images=True)

    async def picked() -> list[str]:
        return [item["name"] for item in await builtin_host.gateway.candidate_definitions(commission.id)]

    definitions = {item["name"]: item for item in await builtin_host.gateway.candidate_definitions(commission.id)}
    # Exactly the room the two plugin entries need.
    monkeypatch.setattr(
        settings,
        "GATEWAY_TOOL_LIST_MAX_TOKENS",
        _cost(definitions["plugin__weather__today"]) + _cost(definitions["plugin__lamp__switch"]),
    )

    assert await picked() == ["plugin__weather__today", "plugin__lamp__switch"]
    assert await _tool_names(builtin_host, grant) == [SEARCH_TOOL, CALL_TOOL]
    # One token less, and the second no longer fits.
    monkeypatch.setattr(settings, "GATEWAY_TOOL_LIST_MAX_TOKENS", settings.GATEWAY_TOOL_LIST_MAX_TOKENS - 1)
    assert await picked() == ["plugin__weather__today"]
    # Even with no room at all for plugin entries the groups are told of.
    monkeypatch.setattr(settings, "GATEWAY_TOOL_LIST_MAX_TOKENS", 1)
    assert await picked() == []
    assert await _tool_names(builtin_host, grant) == [SEARCH_TOOL, CALL_TOOL]
    assert await _groups_on_offer(builtin_host, grant) == ["browser", "desktop"]


async def test_builtins_alone_are_enough_for_a_gateway(builtin_host):
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)

    # The two tools a group is loaded and called through, and nothing else.
    assert await _tool_names(builtin_host, grant) == [SEARCH_TOOL, CALL_TOOL]
    assert await _groups_on_offer(builtin_host, grant) == ["browser", "desktop"]


async def test_without_a_provider_there_are_no_builtin_tools(host):
    grant = _grant(host, await _commission(host), images=True)

    assert await _tool_names(host, grant) == [SEARCH_TOOL, CALL_TOOL]
    assert await _groups_on_offer(host, grant) == []
    assert host.registry.builtins() == []
    asked = await _load(host, grant, "browser")
    assert asked["isError"] is True
    assert _text(asked) == (
        "The browser tools are not available right now: switched off. Go on without them, or report that the "
        "task needs them."
    )


async def test_the_task_brain_never_routes_to_a_builtin_directly(builtin_host, server):
    # Only task agents reach the built-in tools; the decision model is shown
    # plugins and nothing else.
    _catalog(server)

    shown = await builtin_host.registry.plugins()

    assert sorted(item["id"] for item in shown) == ["lamp", "weather"]
    assert [item.tool_name for item in builtin_host.registry.builtins()] == BUILTIN_NAMES
    assert all(not item.one_step for item in builtin_host.registry.builtins())


# -- loading a group --------------------------------------------------------------


async def test_loading_a_group_hands_over_how_it_is_used_and_then_its_tools_as_written(builtin_host):
    from config.nekopower_settings import GATEWAY_TOOL_DESCRIPTION_MAX_TOKENS
    from utils.tokenize import count_tokens

    # Longer than the description of a plugin entry may be.
    long_description = "Go to a URL. " + " ".join(f"detail{n}" for n in range(150))
    assert count_tokens(long_description) > GATEWAY_TOOL_DESCRIPTION_MAX_TOKENS
    navigate = {**NAVIGATE, "description": long_description}
    builtin_host.provider.definitions["browser_navigate_page"] = (BUILTIN_GROUP_BROWSER, navigate, False)
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    before = [event.type for event in await builtin_host.ledger.events(commission.id)]

    result = await _load(builtin_host, grant, "browser")

    assert result["isError"] is False and len(result["content"]) == 1
    header, guidance, definitions = _text(result).split("\n\n")
    assert header == LOADED_HEADER.format(name="browser")
    assert guidance == BUILTIN_GROUP_GUIDANCE["browser"]
    # Name, description and schema exactly as defined, one to a line, in the
    # order they are defined: nothing put in front, nothing cut, and none of
    # the other group's.
    assert [json.loads(line) for line in definitions.splitlines()] == [_as_served(navigate), _as_served(SCREENSHOT)]
    assert grant.loaded_groups == {"browser"}
    # Reading is all it was: nobody was asked, nothing ran, nothing is
    # occupied, and the ledger has no row for it.
    assert asker.asked == [] and builtin_host.provider.calls == []
    assert builtin_host.leases.occupied() == {}
    assert [event.type for event in await builtin_host.ledger.events(commission.id)] == before


@pytest.mark.parametrize("asked", ["desktop", "keyboard_mouse", "Desktop", "  desktop "])
async def test_a_group_is_loaded_by_the_name_the_model_was_told_or_by_the_hosts_own(builtin_host, asked):
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    result = await _load(builtin_host, grant, asked)

    header, guidance, definitions = _text(result).split("\n\n")
    assert header == LOADED_HEADER.format(name="desktop")
    assert guidance == BUILTIN_GROUP_GUIDANCE["keyboard_mouse"]
    assert _served(definitions) == [_as_served(COMPUTER)]
    assert grant.loaded_groups == {"keyboard_mouse"}


async def test_group_wins_over_query_when_both_are_given(builtin_host):
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    result = await _call(builtin_host, grant, SEARCH_TOOL, {"query": "operate the desktop", "group": "browser"})

    assert _text(result).startswith(LOADED_HEADER.format(name="browser"))
    assert grant.loaded_groups == {"browser"}


@pytest.mark.parametrize("group", [None, "", "   ", 7, ["browser"]])
async def test_a_group_that_is_no_name_at_all_is_a_plain_search(builtin_host, group):
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    result = await _call(builtin_host, grant, SEARCH_TOOL, {"query": "zzz", "group": group})

    assert _text(result) == "No capability matches 'zzz'."
    assert grant.loaded_groups == set()


async def test_a_group_that_does_not_exist_is_answered_with_the_ones_on_offer(builtin_host):
    seeing = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    blind = _grant(builtin_host, await _commission(builtin_host, title="book the hotel"), images=False, loaded=())

    told_seeing = await _load(builtin_host, seeing, "files")
    told_blind = await _load(builtin_host, blind, "files")

    assert told_seeing["isError"] is True
    assert _text(told_seeing) == "no tool group named files; the groups on offer: browser, desktop"
    # Only what this commission's model can make something of.
    assert _text(told_blind) == "no tool group named files; the groups on offer: browser"
    assert seeing.loaded_groups == set() and blind.loaded_groups == set()


async def test_a_group_that_is_switched_off_is_not_told_of_and_cannot_be_loaded_or_called(builtin_host):
    builtin_host.provider.switched_off.add("computer")
    builtin_host.provider.reason = "no input can be sent on this computer"
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    search = await _search_tool(builtin_host, grant)
    loaded = await _load(builtin_host, grant, "desktop")
    direct = await _call(builtin_host, grant, "computer", {"action": "screenshot"})
    through = await _call(builtin_host, grant, CALL_TOOL, {"name": "computer", "arguments": {"action": "screenshot"}})
    found = _text(await _call(builtin_host, grant, SEARCH_TOOL, {"query": "operate the desktop with the mouse"}))

    assert search["description"].splitlines()[1:] == [GROUPS_INTRO, GROUP_LINES["browser"]]
    assert "enum" not in search["inputSchema"]["properties"]["group"]
    assert loaded["isError"] is True
    # With the provider's own words for why.
    assert _text(loaded) == (
        "The desktop tools are not available right now: no input can be sent on this computer. Go on without "
        "them, or report that the task needs them."
    )
    assert direct["isError"] is True and "no capability named computer" in _text(direct)
    assert through["isError"] is True and "no capability named computer" in _text(through)
    assert 'Tool group "desktop"' not in found and _served(found) == []
    assert grant.loaded_groups == set()
    assert builtin_host.provider.calls == [] and asker.asked == []


async def test_two_builtin_tools_of_one_name_are_served_for_neither(builtin_host):
    builtin_host.provider.definitions["again"] = (BUILTIN_GROUP_BROWSER, dict(COMPUTER), False)
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    groups = await _groups_on_offer(builtin_host, grant)
    loaded = _served(_text(await _load(builtin_host, grant, "browser")))
    result = await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    # A call by that name could reach the desktop or the browser. The
    # desktop is left without a tool, so it is not a group on offer.
    assert groups == ["browser"]
    assert [item["name"] for item in loaded] == ["browser_navigate_page", "browser_take_screenshot"]
    assert result["isError"] is True and "no capability named computer" in _text(result)
    assert builtin_host.provider.calls == []


async def test_a_group_larger_than_a_loaded_group_may_be_is_cut_and_the_log_says_so(
    builtin_host, monkeypatch, caplog
):
    import logging

    from utils.tokenize import count_tokens

    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    whole = _text(await _load(builtin_host, grant, "browser"))
    assert not caplog.records
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_TOOL_GROUP_MAX_TOKENS", count_tokens(whole) - 1)

    with caplog.at_level(logging.WARNING, logger="nekopower.host.gateway"):
        cut = _text(await _load(builtin_host, grant, "browser"))

    assert len(cut) < len(whole) and count_tokens(cut) < count_tokens(whole)
    assert [record.getMessage() for record in caplog.records] == [
        "the tools of the group browser do not fit what loading a group may hand over; cut"
    ]


# -- the first use of a group -------------------------------------------------------

CLICK = {
    "name": "browser_click",
    "description": "Clicks on the provided element",
    "parameters": {"type": "object", "properties": {"uid": {"type": "string"}}, "required": ["uid"]},
}
PICTURE = {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"}


@pytest.mark.parametrize(
    ("tool", "arguments", "group", "name"),
    [
        ("browser_navigate_page", {"url": "https://example.com"}, "browser", "browser"),
        ("browser_navigate_page", {"type": "url", "url": "https://example.com", "timeout": 5000}, "browser", "browser"),
        ("computer", {"action": "screenshot"}, "keyboard_mouse", "desktop"),
    ],
)
@pytest.mark.parametrize("through_the_call_tool", [True, False])
async def test_the_first_call_of_a_group_is_carried_out_and_answered_with_the_group_in_front(
    builtin_host, tool, arguments, group, name, through_the_call_tool
):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.observe = builtin_host.leases.occupied
    builtin_host.provider.outcome = BuiltinOutcome(True, "looked", images=(BuiltinImage("QUJD", "image/jpeg"),))
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())

    async def call() -> dict[str, Any]:
        if through_the_call_tool:
            return await _call(builtin_host, grant, CALL_TOOL, {"name": tool, "arguments": arguments})
        return await _call(builtin_host, grant, tool, arguments)

    result = await call()

    other = _grant(builtin_host, await _commission(builtin_host, title="book the hotel"), images=True, loaded=())
    whole = _text(await _load(builtin_host, other, name))
    # The group as loading it hands it over, in a block of its own, and then
    # what the call returned, text and picture, as any call returns them.
    assert result == {
        "content": [
            {"type": "text", "text": f"{whole}\n\nThis first call returned:"},
            {"type": "text", "text": "looked"},
            PICTURE,
        ],
        "isError": False,
    }
    # Carried out like any call: the user asked first, the group occupied,
    # the tool run once with what it was given.
    assert [ask.category for _cid, ask in asker.asked] == [group]
    assert builtin_host.provider.calls == [(tool, commission.id, arguments)]
    assert builtin_host.provider.observed == [{group: commission.id}]
    assert grant.loaded_groups == {group}

    # From then on a call comes back as itself.
    again = await call()

    assert again == {"content": [{"type": "text", "text": "looked"}, PICTURE], "isError": False}


@pytest.mark.parametrize("arguments", [{"action": "click"}, {}, {"action": "Screenshot"}, {"action": ["screenshot"]}])
async def test_only_looking_at_the_screen_is_the_first_call_of_the_desktop(builtin_host, arguments):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    refused = await _call(builtin_host, grant, CALL_TOOL, {"name": "computer", "arguments": arguments})

    # The one tool of the desktop does everything; what touches the screen
    # waits until how it is used was handed over.
    assert refused["isError"] is True
    assert _text(refused).startswith(
        "Nothing was done: computer is one of the desktop tools, which were not loaded yet."
    )
    assert builtin_host.provider.calls == [] and asker.asked == []
    assert builtin_host.leases.occupied() == {}


@pytest.mark.parametrize(
    "arguments",
    [
        {"type": "back"},
        {"type": "forward"},
        {"type": "reload"},
        {"type": "reload", "url": "https://example.com"},
        {"type": "URL", "url": "https://example.com"},
        {"type": "url"},
        {},
        {"url": "  "},
        {"url": ["https://example.com"]},
    ],
)
async def test_only_going_to_an_address_is_the_first_call_of_the_browser(builtin_host, arguments):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    refused = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_navigate_page", "arguments": arguments})

    # The tool goes back, forward and reloads too, on whatever page is
    # open; that, and a call without an address to go to, waits until how
    # the browser is used was handed over.
    assert refused["isError"] is True
    assert _text(refused).startswith(
        "Nothing was done: browser_navigate_page is one of the browser tools, which were not loaded yet."
    )
    assert builtin_host.provider.calls == [] and asker.asked == []
    assert builtin_host.leases.occupied() == {}
    # With the group in hand the same call is carried out.
    assert grant.loaded_groups == {"browser"}
    await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_navigate_page", "arguments": arguments})
    assert [(tool, given) for tool, _cid, given in builtin_host.provider.calls] == [
        ("browser_navigate_page", arguments)
    ]


async def test_a_group_handed_over_with_its_first_call_holds_only_what_the_model_can_use(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.definitions["browser_click"] = (BUILTIN_GROUP_BROWSER, CLICK, False)
    grant = _grant(builtin_host, await _commission(builtin_host), images=False, loaded=())

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    # Without the screenshot tool, as when the group is loaded by its name.
    opening, returned = result["content"]
    assert [item["name"] for item in _served(opening["text"])] == ["browser_navigate_page", "browser_click"]
    assert returned == {"type": "text", "text": "browser_navigate_page done"}


@pytest.mark.parametrize("why", ["declined", "failed"])
async def test_a_first_call_that_fails_is_answered_as_any_failed_call_and_hands_nothing_over(builtin_host, why):
    builtin_host.permissions.set_asker(Asker("deny" if why == "declined" else "once"))
    builtin_host.provider.outcome = BuiltinOutcome(
        False, "the page never loaded", images=(BuiltinImage("QUJD", "image/jpeg"),)
    )
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    arguments = {"url": "https://example.com"}

    result = await _call(builtin_host, grant, "browser_navigate_page", arguments)

    # Just what the call came to. No group in front of it: a runtime keeps
    # an error as one text, and would cut the group along with it.
    if why == "declined":
        said = [{"type": "text", "text": "permission denied: the user declined"}]
        assert builtin_host.provider.calls == [] and builtin_host.leases.occupied() == {}
    else:
        said = [{"type": "text", "text": "the page never loaded"}, PICTURE]
    assert result == {"content": said, "isError": True}
    assert grant.loaded_groups == set()

    # The group is still to be handed over, and comes with the first call that goes well.
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = None
    again = await _call(builtin_host, grant, "browser_navigate_page", arguments)

    assert again["isError"] is False
    assert again["content"][0]["text"].startswith(LOADED_HEADER.format(name="browser"))
    assert again["content"][1] == {"type": "text", "text": "browser_navigate_page done"}
    assert grant.loaded_groups == {"browser"}


async def test_after_a_first_call_that_failed_another_tool_of_the_group_is_refused_with_the_group(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(False, "the page never loaded")
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    builtin_host.provider.outcome = None

    refused = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})

    assert refused["isError"] is True and "which were not loaded yet" in _text(refused)
    assert BUILTIN_GROUP_GUIDANCE["browser"] in _text(refused)
    assert [name for name, _cid, _args in builtin_host.provider.calls] == ["browser_navigate_page"]


async def test_a_first_call_that_is_stopped_has_handed_nothing_over(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.hold = asyncio.Event()
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    arguments = {"url": "https://example.com"}

    stopped = asyncio.ensure_future(_call(builtin_host, grant, "browser_navigate_page", arguments))
    await asyncio.wait_for(builtin_host.provider.started.wait(), 5)
    stopped.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopped

    assert builtin_host.provider.cancelled == ["browser_navigate_page"]
    # The answer the group would have come with never reached the task agent.
    assert grant.loaded_groups == set()
    builtin_host.provider.hold = None
    again = await _call(builtin_host, grant, "browser_navigate_page", arguments)
    assert again["content"][0]["text"].startswith(LOADED_HEADER.format(name="browser"))
    assert grant.loaded_groups == {"browser"}


# -- a group handed over while the calls of one reply are carried out ----------

NOT_READ = (
    "Nothing was done: {tool} is one of the {name} tools, which reached you with an earlier result of this "
    "same turn, after this call was written. Read how they are used there, then call it again."
)


async def _call_in(
    host: Any, grant: Any, reply: Any, name: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A call that names the model reply it was written in, as a task agent's runtime does."""
    params = {"name": name, "arguments": arguments or {}, "_meta": {"nekopower/reply": reply}}
    return (await _rpc(host, grant, "tools/call", params))["result"]


@pytest.mark.parametrize("handed_over_by", ["a call that was refused", "loading it by its name", "its first call"])
async def test_a_call_written_in_the_reply_a_group_was_handed_over_in_waits_for_the_next_reply(
    builtin_host, handed_over_by
):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.definitions["browser_click"] = (BUILTIN_GROUP_BROWSER, CLICK, False)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    if handed_over_by == "a call that was refused":
        click = {"name": "browser_click", "arguments": {"uid": "1_1"}}
        first = await _call_in(builtin_host, grant, 7, CALL_TOOL, click)
        assert first["isError"] is True and BUILTIN_GROUP_GUIDANCE["browser"] in _text(first)
    elif handed_over_by == "loading it by its name":
        first = await _call_in(builtin_host, grant, 7, SEARCH_TOOL, {"group": "browser"})
        assert first["isError"] is False and BUILTIN_GROUP_GUIDANCE["browser"] in _text(first)
    else:
        first = await _call_in(builtin_host, grant, 7, "browser_navigate_page", {"url": "https://example.com"})
        assert first["isError"] is False and BUILTIN_GROUP_GUIDANCE["browser"] in first["content"][0]["text"]
    done, asked = list(builtin_host.provider.calls), len(asker.asked)
    reload = {"name": "browser_navigate_page", "arguments": {"type": "reload"}}

    # Two more calls of the same reply: the model wrote them before the
    # answer with the group reached it.
    waiting = [
        await _call_in(builtin_host, grant, 7, CALL_TOOL, reload),
        await _call_in(builtin_host, grant, 7, "browser_click", {"uid": "1_2"}),
    ]

    # Not carried out, and told why in a line. The group is in the earlier
    # answer; it is not sent a second time.
    assert waiting == [
        _refusal(NOT_READ.format(tool="browser_navigate_page", name="browser")),
        _refusal(NOT_READ.format(tool="browser_click", name="browser")),
    ]
    assert builtin_host.provider.calls == done and len(asker.asked) == asked

    # In the next reply the same call is carried out.
    again = await _call_in(builtin_host, grant, 8, CALL_TOOL, reload)

    assert again == {"content": [{"type": "text", "text": "browser_navigate_page done"}], "isError": False}
    assert builtin_host.provider.calls[len(done) :] == [("browser_navigate_page", commission.id, {"type": "reload"})]


def _refusal(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


async def test_the_first_call_of_a_group_is_carried_out_in_the_reply_the_group_was_handed_over_in(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    refused = await _call_in(builtin_host, grant, 3, CALL_TOOL, {"name": "browser_take_screenshot"})
    assert refused["isError"] is True and BUILTIN_GROUP_GUIDANCE["browser"] in _text(refused)
    arguments = {"url": "https://example.com"}

    # The step a model writes from the line about the group needs no
    # reading. The group went back with the refusal and is not sent again.
    opened = await _call_in(builtin_host, grant, 3, "browser_navigate_page", arguments)

    assert opened == {"content": [{"type": "text", "text": "browser_navigate_page done"}], "isError": False}
    assert builtin_host.provider.calls == [("browser_navigate_page", commission.id, arguments)]


@pytest.mark.parametrize(
    "meta", [None, {}, {"nekopower/reply": None}, {"nekopower/reply": True}, {"nekopower/reply": [7]}, {"reply": 7}, "7"]
)
async def test_a_client_that_names_no_reply_has_a_group_in_hand_as_soon_as_it_was_handed_over(builtin_host, meta):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        params = {"name": name, "arguments": arguments, **({} if meta is None else {"_meta": meta})}
        return (await _rpc(builtin_host, grant, "tools/call", params))["result"]

    refused = await call(CALL_TOOL, {"name": "browser_take_screenshot"})
    again = await call("browser_take_screenshot", {})

    # Any MCP client can call the gateway; one that does not say which
    # reply a call is of is taken to have read what it was sent.
    assert refused["isError"] is True and "which were not loaded yet" in _text(refused)
    assert again["isError"] is False


async def test_replies_are_told_apart_by_whatever_a_client_names_them_and_a_second_load_changes_nothing(
    builtin_host,
):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    loaded = await _call_in(builtin_host, grant, "reply-a", SEARCH_TOOL, {"group": "browser"})
    waiting = await _call_in(builtin_host, grant, "reply-a", "browser_take_screenshot")
    done = await _call_in(builtin_host, grant, "reply-b", "browser_take_screenshot")
    # Loaded once more, in a later reply (its conversation was summarized,
    # say): the group has been in hand since the first time.
    again = await _call_in(builtin_host, grant, "reply-c", SEARCH_TOOL, {"group": "browser"})
    after = await _call_in(builtin_host, grant, "reply-c", "browser_take_screenshot")
    # And one that names no reply is carried out as well.
    unnamed = await _call(builtin_host, grant, "browser_take_screenshot")

    assert (loaded["isError"], waiting["isError"], done["isError"]) == (False, True, False)
    assert _text(waiting) == NOT_READ.format(tool="browser_take_screenshot", name="browser")
    assert again["isError"] is False and BUILTIN_GROUP_GUIDANCE["browser"] in _text(again)
    assert (after["isError"], unnamed["isError"]) == (False, False)


async def test_a_group_whose_first_call_is_not_on_offer_is_told_of_without_one(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    # A provider whose browser has no tool by the name of the first call.
    del builtin_host.provider.definitions["browser_navigate_page"]
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    search = await _search_tool(builtin_host, grant)
    refused = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})

    assert search["description"].splitlines()[1:] == [
        GROUPS_INTRO,
        f"- browser: {BUILTIN_GROUP_SUMMARIES['browser']}",
        GROUP_LINES["desktop"],
    ]
    assert refused["isError"] is True and "which were not loaded yet" in _text(refused)
    assert builtin_host.provider.calls == []


# -- any other call before its group was loaded ---------------------------------------


@pytest.mark.parametrize("through_the_call_tool", [True, False])
async def test_a_call_before_its_group_was_loaded_is_not_carried_out_and_is_answered_with_the_group(
    builtin_host, through_the_call_tool
):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    before = [event.type for event in await builtin_host.ledger.events(commission.id)]
    arguments = {"fullPage": True}

    async def call() -> dict[str, Any]:
        if through_the_call_tool:
            return await _call(
                builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot", "arguments": arguments}
            )
        return await _call(builtin_host, grant, "browser_take_screenshot", arguments)

    refused = await call()

    assert refused["isError"] is True and len(refused["content"]) == 1
    said, handed_over = _text(refused).split("\n\n", 1)
    assert said == (
        "Nothing was done: browser_take_screenshot is one of the browser tools, which were not loaded yet. "
        "Read how they are used below, then call it again."
    )
    # Nothing was: nobody was asked, the tool did not run, the browser is
    # not occupied, and the ledger has no row for it.
    assert asker.asked == [] and builtin_host.provider.calls == []
    assert builtin_host.leases.occupied() == {}
    assert [event.type for event in await builtin_host.ledger.events(commission.id)] == before
    # What it is handed is what loading the group hands over, to the letter.
    other = _grant(builtin_host, await _commission(builtin_host, title="book the hotel"), images=True, loaded=())
    assert handed_over == _text(await _load(builtin_host, other, "browser"))

    # So the same call goes through the second time.
    again = await call()

    assert again == {"content": [{"type": "text", "text": "browser_take_screenshot done"}], "isError": False}
    assert builtin_host.provider.calls == [("browser_take_screenshot", commission.id, arguments)]
    assert [ask.category for _cid, ask in asker.asked] == ["browser"]
    assert builtin_host.leases.occupied() == {"browser": commission.id}


async def test_a_group_handed_over_in_place_of_a_call_holds_only_what_the_model_can_use(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.definitions["browser_click"] = (BUILTIN_GROUP_BROWSER, CLICK, False)
    grant = _grant(builtin_host, await _commission(builtin_host), images=False, loaded=())

    refused = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_click", "arguments": {"uid": "1_2"}})

    # Without the screenshot tool, as when the group is loaded by its name.
    _said, handed_over = _text(refused).split("\n\n", 1)
    assert [item["name"] for item in _served(handed_over)] == ["browser_navigate_page", "browser_click"]
    assert handed_over == _text(await _load(builtin_host, grant, "browser"))
    assert builtin_host.provider.calls == []


async def test_a_candidate_plugin_named_like_no_plugin_does_not_list_the_builtin_tools(builtin_host, server):
    _catalog(server)
    # What a task brain that picked nothing might hand over.
    grant = _grant(builtin_host, await _commission(builtin_host), "None", "", images=True, loaded=())

    assert await _tool_names(builtin_host, grant) == [SEARCH_TOOL, CALL_TOOL]


async def test_one_group_handed_over_leaves_the_other_still_to_be_loaded(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    await _load(builtin_host, grant, "browser")

    browser = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})
    desktop = await _call(builtin_host, grant, CALL_TOOL, {"name": "computer", "arguments": {"action": "click"}})

    assert browser["isError"] is False
    assert desktop["isError"] is True
    assert _text(desktop).startswith(
        "Nothing was done: computer is one of the desktop tools, which were not loaded yet."
    )
    assert BUILTIN_GROUP_GUIDANCE["keyboard_mouse"] in _text(desktop)
    assert [name for name, _cid, _args in builtin_host.provider.calls] == ["browser_take_screenshot"]
    assert grant.loaded_groups == {"browser", "keyboard_mouse"}


async def test_what_was_loaded_through_one_token_does_not_count_for_another(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    commission = await _commission(builtin_host)
    other = await _commission(builtin_host, title="book the hotel")
    first = _grant(builtin_host, commission, images=True, loaded=())
    others = _grant(builtin_host, other, images=True, loaded=())
    await _load(builtin_host, first, "browser")
    assert (await _call(builtin_host, first, "browser_take_screenshot"))["isError"] is False

    # Another commission's task agent has not read it.
    assert "which were not loaded yet" in _text(await _call(builtin_host, others, "browser_take_screenshot"))
    # Nor has the next session of the same commission, as far as the gateway
    # can tell: its token starts with nothing loaded.
    renewed = _grant(builtin_host, commission, images=True, loaded=())
    assert renewed.loaded_groups == set()
    assert "which were not loaded yet" in _text(await _call(builtin_host, renewed, "browser_take_screenshot"))

    assert [cid for _name, cid, _args in builtin_host.provider.calls] == [commission.id]


async def _call_after(
    host: Any, grant: Any, compactions: Any, name: str, arguments: dict[str, Any] | None = None, reply: Any = None
) -> dict[str, Any]:
    """A call that says how often its conversation has been summed up, as a task agent's runtime does."""
    meta: dict[str, Any] = {"nekopower/compactions": compactions}
    if reply is not None:
        meta["nekopower/reply"] = reply
    params = {"name": name, "arguments": arguments or {}, "_meta": meta}
    return (await _rpc(host, grant, "tools/call", params))["result"]


async def test_a_group_is_handed_over_anew_once_the_conversation_it_was_in_was_summed_up(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.definitions["browser_click"] = (BUILTIN_GROUP_BROWSER, CLICK, False)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    loaded = await _call_after(builtin_host, grant, 0, SEARCH_TOOL, {"group": "browser"}, reply=1)
    carried_out = await _call_after(builtin_host, grant, 0, "browser_click", {"uid": "1_1"}, reply=2)
    assert (loaded["isError"], carried_out["isError"]) == (False, False)
    calls_before = len(builtin_host.provider.calls)

    # The conversation was summed up: how the group is used and its tools'
    # definitions are no longer in it, so the call is not carried out and
    # is answered with the group, as before it was first loaded.
    refused = await _call_after(builtin_host, grant, 1, "browser_click", {"uid": "1_1"}, reply=3)
    assert refused["isError"] is True
    assert "which were not loaded yet" in _text(refused)
    assert "browser_click" in [item["name"] for item in _served(_text(refused))]
    assert len(builtin_host.provider.calls) == calls_before
    # From the next reply on it is in hand again, and stays so while nothing more is summed up.
    for reply in (4, 5):
        again = await _call_after(builtin_host, grant, 1, "browser_click", {"uid": "1_1"}, reply=reply)
        assert again["isError"] is False
    assert len(builtin_host.provider.calls) == calls_before + 2
    assert grant.loaded_groups == {BUILTIN_GROUP_BROWSER} and grant.compactions == 1


async def test_the_first_call_after_a_summary_brings_the_group_back_with_its_result(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    await _call_after(builtin_host, grant, 3, SEARCH_TOOL, {"group": "browser"}, reply=1)
    assert grant.loaded_groups == {BUILTIN_GROUP_BROWSER}

    result = await _call_after(builtin_host, grant, 4, "browser_navigate_page", {"type": "url", "url": "https://example.com"}, reply=2)

    # The group's first call is carried out as always, with the group in front of what it returns.
    assert result["isError"] is False
    assert "browser_navigate_page" in [item["name"] for item in _served(result["content"][0]["text"])]
    assert grant.loaded_groups == {BUILTIN_GROUP_BROWSER}


@pytest.mark.parametrize("named", [None, "one", True, 1.5])
async def test_a_client_that_says_nothing_of_summaries_keeps_what_it_was_handed(builtin_host, named):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    await _call_after(builtin_host, grant, 0, SEARCH_TOOL, {"group": "browser"})

    # What is no count is no word about summaries (dsh sums up on its own and names none).
    params = {"name": "browser_take_screenshot", "arguments": {}}
    if named is not None:
        params["_meta"] = {"nekopower/compactions": named}
    result = (await _rpc(builtin_host, grant, "tools/call", params))["result"]

    assert result["isError"] is False
    assert grant.loaded_groups == {BUILTIN_GROUP_BROWSER} and grant.compactions == 0


async def test_the_count_a_new_token_first_hears_takes_nothing_away(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    # A session that was summed up before this commission began: its first call names a count above none.
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())
    grant.loaded_groups.add(BUILTIN_GROUP_BROWSER)

    result = await _call_after(builtin_host, grant, 7, "browser_take_screenshot")

    assert result["isError"] is False and grant.compactions == 7


@pytest.mark.parametrize("tool", ["browser_navigate_page", "browser_take_screenshot"])
async def test_a_call_before_its_group_was_loaded_is_told_first_that_the_commission_is_over(builtin_host, tool):
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    await builtin_host.ledger.transition(commission.id, "cancelled", reason="test")

    # The group's first call and any other alike.
    result = await _call(builtin_host, grant, tool)

    assert result == {"content": [{"type": "text", "text": "this commission is no longer under way"}], "isError": True}
    assert grant.loaded_groups == set() and builtin_host.provider.calls == []


# -- finding a group by what it does -------------------------------------------------


async def test_a_search_finds_a_builtin_tool_as_its_group_and_says_how_to_load_it(builtin_host, server):
    _catalog(server)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    by_tool = _text(await _call(builtin_host, grant, SEARCH_TOOL, {"query": "screenshot"}))
    by_summary = _text(await _call(builtin_host, grant, SEARCH_TOOL, {"query": "operating websites"}))
    lamp = _text(await _call(builtin_host, grant, SEARCH_TOOL, {"query": "lamp"}))

    pointer = f'Tool group "browser": {BUILTIN_GROUP_SUMMARIES["browser"]} Load it with capability_search, group "browser".'
    # Found by what one of its tools says, and by what is said of the group.
    assert by_tool == pointer and by_summary == pointer
    # Never a built-in tool's own definition: of no use without the rest.
    assert _served(by_tool) == []
    # A search by description loads nothing.
    assert grant.loaded_groups == set()
    # Plugin entries are found as they always were.
    assert [item["name"] for item in _served(lamp)] == ["plugin__lamp__switch"]
    assert "Tool group" not in lamp


async def test_a_group_counts_as_one_of_the_results_a_search_returns(builtin_host, server, monkeypatch):
    _catalog(server)
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_SEARCH_RESULTS", 1)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    # Both groups and a plugin entry match; the best one is all that is returned.
    text = _text(await _call(builtin_host, grant, SEARCH_TOOL, {"query": "desktop mouse keyboard page lamp"}))

    assert text.splitlines() == [
        f'Tool group "desktop": {BUILTIN_GROUP_SUMMARIES["keyboard_mouse"]} Load it with capability_search, group "desktop".'
    ]


# -- tools that need a model that sees pictures -------------------------------


async def test_a_tool_that_needs_pictures_is_kept_from_a_model_that_cannot_see_them(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=False, loaded=())

    search = await _search_tool(builtin_host, grant)
    browser = await _load(builtin_host, grant, "browser")
    desktop = await _load(builtin_host, grant, "desktop")
    direct = await _call(builtin_host, grant, "computer", {"action": "screenshot"})
    through = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})
    found = _text(
        await _call(builtin_host, grant, SEARCH_TOOL, {"query": "screenshot of the page, operate the desktop"})
    )

    # The desktop's only tool works from pictures: the group is not told of.
    assert search["description"].splitlines()[1:] == [GROUPS_INTRO, GROUP_LINES["browser"]]
    assert "enum" not in search["inputSchema"]["properties"]["group"]
    # The browser is handed over without its screenshot tool.
    assert browser["isError"] is False
    assert [item["name"] for item in _served(_text(browser))] == ["browser_navigate_page"]
    # Said as what it is, not as a group or a tool that does not exist.
    assert desktop["isError"] is True and _text(desktop).startswith(
        "The desktop tools work from pictures, and the model in use does not take pictures"
    )
    assert direct["isError"] is True and _text(direct).startswith(
        "computer works from pictures, and the model in use does not take pictures"
    )
    assert through["isError"] is True and _text(through).startswith("browser_take_screenshot works from pictures")
    unknown = await _call(builtin_host, grant, "computer_use_legacy", {})
    assert unknown["isError"] is True and "no capability named computer_use_legacy" in _text(unknown)
    assert 'Tool group "desktop"' not in found and "browser_take_screenshot" not in found
    assert grant.loaded_groups == {"browser"}
    assert builtin_host.provider.calls == [] and asker.asked == []


async def test_a_tool_that_needs_pictures_is_offered_to_a_model_that_sees_them(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    grant = _grant(builtin_host, await _commission(builtin_host), images=True, loaded=())

    groups = await _groups_on_offer(builtin_host, grant)
    browser = _served(_text(await _load(builtin_host, grant, "browser")))
    desktop = _served(_text(await _load(builtin_host, grant, "desktop")))
    direct = await _call(builtin_host, grant, "computer", {"action": "screenshot"})
    through = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})

    assert groups == ["browser", "desktop"]
    assert [item["name"] for item in browser] == ["browser_navigate_page", "browser_take_screenshot"]
    assert [item["name"] for item in desktop] == ["computer"]
    assert direct["isError"] is False and through["isError"] is False
    assert [name for name, _cid, _args in builtin_host.provider.calls] == ["computer", "browser_take_screenshot"]


async def test_a_model_found_not_to_take_pictures_loses_the_picture_tools_of_a_group_it_loaded(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())
    await _load(builtin_host, grant, "browser")
    await _load(builtin_host, grant, "desktop")

    builtin_host.gateway.images_refused(commission.id)
    screenshot = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_take_screenshot"})
    computer = await _call(builtin_host, grant, CALL_TOOL, {"name": "computer", "arguments": {"action": "click"}})
    navigate = await _call(builtin_host, grant, CALL_TOOL, {"name": "browser_navigate_page"})

    # Having loaded the group does not keep a tool that works from pictures.
    assert screenshot["isError"] is True and _text(screenshot).startswith("browser_take_screenshot works from pictures")
    assert computer["isError"] is True and _text(computer).startswith("computer works from pictures")
    assert navigate["isError"] is False
    assert [name for name, _cid, _args in builtin_host.provider.calls] == ["browser_navigate_page"]
    # Loaded anew, the group comes without them.
    assert [item["name"] for item in _served(_text(await _load(builtin_host, grant, "browser")))] == [
        "browser_navigate_page"
    ]


async def test_a_new_token_for_the_commission_decides_anew_whether_its_model_sees_pictures(builtin_host):
    commission = await _commission(builtin_host)

    seeing = _grant(builtin_host, commission, images=True)
    assert await _groups_on_offer(builtin_host, seeing) == ["browser", "desktop"]
    blind = _grant(builtin_host, commission, images=False)
    assert await _groups_on_offer(builtin_host, blind) == ["browser"]
    # Without a word about it, a model is not taken to see pictures.
    unsaid = builtin_host.gateway._grant(builtin_host.gateway.issue(commission.id))
    assert await _groups_on_offer(builtin_host, unsaid) == ["browser"]
    assert unsaid.loaded_groups == set()


# -- calls ---------------------------------------------------------------------


async def test_a_builtin_call_asks_first_and_then_runs_for_the_commission(builtin_host):
    asked: list[Any] = []

    async def asker(commission_id: str, ask: Any) -> str:
        # What had run and what was occupied when the user was asked.
        asked.append((commission_id, ask, list(builtin_host.provider.calls), builtin_host.leases.occupied()))
        return "once"

    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission)
    before = [event.type for event in await builtin_host.ledger.events(commission.id)]

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    ((asked_for, ask, ran_before, occupied_before),) = asked
    assert (asked_for, ask.category, ask.key) == (commission.id, "browser", None)
    assert ask.detail == {
        "tool": "browser_navigate_page",
        "capability": "builtin:browser:browser_navigate_page",
        "title": "browser_navigate_page",
    }
    assert ran_before == [] and occupied_before == {}
    assert builtin_host.provider.calls == [
        ("browser_navigate_page", commission.id, {"url": "https://example.com"})
    ]
    assert result == {"content": [{"type": "text", "text": "browser_navigate_page done"}], "isError": False}
    root, device = await builtin_host.ledger.run(
        lambda db: call_audit.read_trace(db, commission.id, now=builtin_host.ledger._clock())
    )
    assert (device["parent_call_id"], device["kind"], device["status"]) == (root["call_id"], "device", "completed")
    assert "example.com" not in json.dumps(device)
    # Existing HUD events remain separate from the compact host audit.
    assert [event.type for event in await builtin_host.ledger.events(commission.id)] == before


async def test_a_declined_builtin_is_not_run(builtin_host):
    builtin_host.permissions.set_asker(Asker("deny"))
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)

    result = await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    assert result["isError"] is True and "the user declined" in _text(result)
    assert builtin_host.provider.calls == []
    root, device = await builtin_host.ledger.run(
        lambda db: call_audit.read_trace(db, commission.id, now=builtin_host.ledger._clock())
    )
    assert (device["parent_call_id"], device["status"], device["reason"]) == (root["call_id"], "denied", "user")
    # Declined before the desktop was occupied.
    assert builtin_host.leases.occupied() == {}
    denied = [
        event.payload
        for event in await builtin_host.ledger.events(commission.id)
        if event.type == "capability_denied"
    ]
    assert denied == [
        {"capability": "builtin:keyboard_mouse:computer", "reason": "permission denied: the user declined"}
    ]


async def test_the_desktop_and_the_browser_are_asked_about_separately(builtin_host):
    asker = Asker("session")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)

    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    await _call(builtin_host, grant, "browser_take_screenshot")
    await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    # Once for each group, not once for each tool.
    assert [ask.category for _cid, ask in asker.asked] == ["browser", "keyboard_mouse"]
    assert len(builtin_host.provider.calls) == 3


async def test_a_browser_the_user_closed_is_asked_about_before_a_call_opens_it_again(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    assert asker.asked == []

    builtin_host.provider.closed_by_user = True
    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com/next"})

    # Asked although the browser is allowed for good, with the two answers there are to this.
    assert [(cid, ask.category, ask.options) for cid, ask in asker.asked] == [
        (commission.id, "browser_reopen", ("once", "deny"))
    ]
    assert asker.asked[0][1].detail == {
        "tool": "browser_navigate_page",
        "capability": "builtin:browser:browser_navigate_page",
    }
    assert result.get("isError") is not True and builtin_host.provider.agreed == 1
    assert len(builtin_host.provider.calls) == 2
    # The agreement went with the very call it was given for, and with no other.
    assert builtin_host.provider.reopened == [None, "agreement-1"]
    # Open again, it is a browser like before: not asked about until it is closed again.
    await _call(builtin_host, grant, "browser_take_screenshot")
    assert len(asker.asked) == 1 and len(builtin_host.provider.calls) == 3
    builtin_host.provider.closed_by_user = True
    await _call(builtin_host, grant, "browser_take_screenshot")
    assert [ask.category for _cid, ask in asker.asked] == ["browser_reopen", "browser_reopen"]


@pytest.mark.parametrize(
    ("answer", "told", "reason"),
    [
        ("deny", "does not want it opened again", "permission denied: the user declined"),
        (
            RuntimeError("the commission has no session"),
            "could not be asked whether it may be opened again",
            "permission denied: the request for approval could not be answered",
        ),
    ],
)
async def test_a_browser_the_user_closed_stays_closed_when_they_do_not_agree(builtin_host, answer, told, reason):
    await builtin_host.permission_store.set_mode("browser", "allow")

    async def asker(commission_id: str, ask: Any) -> str:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True and told in _text(result)
    assert _text(result).startswith("The user closed the browser")
    # Nothing was carried out, the browser was not occupied, and it is still one to ask about.
    assert builtin_host.provider.calls == [] and builtin_host.provider.agreed == 0
    assert builtin_host.provider.closed_by_user is True
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None
    denied = [
        event.payload for event in await builtin_host.ledger.events(commission.id) if event.type == "capability_denied"
    ]
    assert denied == [{"capability": "builtin:browser:browser_navigate_page", "reason": reason}]


async def test_the_provider_is_told_when_a_call_of_a_browser_tool_is_over_however_it_ended(
    builtin_host, short_wait, monkeypatch
):
    await builtin_host.permission_store.set_mode("browser", "allow")
    await builtin_host.permission_store.set_mode("keyboard_mouse", "allow")
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    grant = _grant(builtin_host, first, images=True)
    builtin_host.provider.closed_by_user = True

    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    assert builtin_host.provider.over == [1]

    # The desktop is none of the browser's business; nor is a call of a browser tool that nothing
    # was agreed for (it must not end an agreement another call is waiting with).
    await _call(builtin_host, grant, "computer", {"action": "screenshot"})
    await _call(builtin_host, grant, "browser_take_screenshot")
    assert builtin_host.provider.over == [1] and len(builtin_host.provider.calls) == 3
    builtin_host.leases.release(first.id)
    monkeypatch.setattr(builtin_host.leases, "_shared_groups", frozenset())
    await builtin_host.leases.acquire(BUILTIN_GROUP_BROWSER, first.id, title=first.title)

    # Another task's call, which the user agrees to and which never gets the browser: it stays in use.
    other = await _commission(builtin_host, title="book the hotel")
    other_grant = _grant(builtin_host, other, images=True)
    builtin_host.provider.closed_by_user = True
    result = await _call(builtin_host, other_grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True and "in use by another task" in _text(result)
    assert builtin_host.provider.agreed == 2 and len(builtin_host.provider.calls) == 3
    # Said to be over all the same, with nothing carried out for it.
    assert builtin_host.provider.over == [1, 3]

    # A call that is refused before anything is agreed to is not one to end.
    builtin_host.permissions.set_asker(Asker("deny"))
    builtin_host.provider.closed_by_user = True
    await _call(builtin_host, other_grant, "browser_navigate_page", {"url": "https://example.com"})
    assert builtin_host.provider.over == [1, 3]
    # Each call ended the agreement that was given for it.
    assert builtin_host.provider.ended == ["agreement-1", "agreement-2"]


async def test_a_call_that_ends_late_ends_its_own_agreement_and_not_the_one_given_since(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    grant = _grant(builtin_host, first, images=True)
    builtin_host.provider.closed_by_user = True
    # The first call takes its time (waiting on its own hold while another task runs concurrently).
    hold_first = asyncio.Event()
    builtin_host.provider.holds[first.id] = hold_first
    builtin_host.provider.started_commissions[first.id] = asyncio.Event()
    waiting = asyncio.ensure_future(_call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"}))
    await asyncio.wait_for(builtin_host.provider.started_commissions[first.id].wait(), 5.0)

    # Meanwhile the user closes the window again, and agrees to another task opening it.
    other = await _commission(builtin_host, title="book the hotel")
    other_grant = _grant(builtin_host, other, images=True)
    hold_other = asyncio.Event()
    builtin_host.provider.holds[other.id] = hold_other
    builtin_host.provider.started_commissions[other.id] = asyncio.Event()
    builtin_host.provider.closed_by_user = True
    second = asyncio.ensure_future(
        _call(builtin_host, other_grant, "browser_navigate_page", {"url": "https://example.com/hotel"})
    )
    await asyncio.wait_for(builtin_host.provider.started_commissions[other.id].wait(), 5.0)
    assert builtin_host.provider.agreed == 2 and builtin_host.provider.ended == []

    hold_first.set()
    await asyncio.wait_for(waiting, 5.0)

    # What the first call ended is only the agreement it was given, by its name.
    assert builtin_host.provider.ended == ["agreement-1"]
    hold_other.set()
    await asyncio.wait_for(second, 5.0)
    assert builtin_host.provider.ended == ["agreement-1", "agreement-2"]


async def test_a_provider_that_fails_when_told_of_the_agreement_does_not_fail_the_call(builtin_host, monkeypatch):
    await builtin_host.permission_store.set_mode("browser", "allow")
    builtin_host.permissions.set_asker(Asker("once"))

    def broken(self: Any) -> None:
        raise RuntimeError("the provider is in a bad way")

    monkeypatch.setattr(Builtins, "browser_reopen_agreed", broken)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    # The call goes on to the provider, whose own word it then is.
    assert result.get("isError") is not True and len(builtin_host.provider.calls) == 1


async def test_the_browser_forbidden_in_the_settings_while_the_user_was_asked_stays_closed(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")

    async def asker(commission_id: str, ask: Any) -> str:
        # The answer is long in coming, and the settings are changed meanwhile.
        await builtin_host.permission_store.set_mode("browser", "deny")
        return "once"

    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True
    assert _text(result) == "permission denied: the permission settings forbid this"
    # The newer setting wins over the answer: nothing was carried out, and nothing agreed to.
    assert builtin_host.provider.calls == [] and builtin_host.provider.agreed == 0
    assert builtin_host.provider.closed_by_user is True
    denied = [
        event.payload for event in await builtin_host.ledger.events(commission.id) if event.type == "capability_denied"
    ]
    assert denied == [
        {
            "capability": "builtin:browser:browser_navigate_page",
            "reason": "permission denied: the permission settings forbid this",
        }
    ]


async def test_the_permission_for_the_browser_given_in_the_same_call_stands_for_opening_it_again(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    # One question, not two in a row.
    assert [ask.category for _cid, ask in asker.asked] == ["browser"]
    assert result.get("isError") is not True and builtin_host.provider.agreed == 1
    assert len(builtin_host.provider.calls) == 1 and builtin_host.provider.reopened == ["agreement-1"]


async def test_a_refused_permission_for_the_browser_is_not_followed_by_a_question_about_opening_it(builtin_host):
    asker = Asker("deny")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True and [ask.category for _cid, ask in asker.asked] == ["browser"]
    assert builtin_host.provider.agreed == 0 and builtin_host.provider.calls == []


async def test_the_desktop_is_not_asked_about_for_a_browser_the_user_closed(builtin_host):
    await builtin_host.permission_store.set_mode("keyboard_mouse", "allow")
    asker = Asker("deny")
    builtin_host.permissions.set_asker(asker)
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)
    builtin_host.provider.closed_by_user = True

    result = await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    assert result.get("isError") is not True and asker.asked == []
    assert builtin_host.provider.closed_by_user is True


async def test_a_provider_that_does_not_say_whether_the_browser_was_closed_is_called_as_before(builtin_host, monkeypatch):
    await builtin_host.permission_store.set_mode("browser", "allow")
    monkeypatch.delattr(Builtins, "browser_closed_by_user")
    monkeypatch.delattr(Builtins, "browser_reopen_agreed")
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result.get("isError") is not True and len(builtin_host.provider.calls) == 1


async def test_a_group_allowed_once_is_not_asked_about_again_until_the_run_is_over(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)

    for _step in range(3):
        await _call(builtin_host, grant, "computer", {"action": "screenshot"})
    assert [ask.category for _cid, ask in asker.asked] == ["keyboard_mouse"]

    builtin_host.permissions.end_run(commission.id)
    await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    assert [ask.category for _cid, ask in asker.asked] == ["keyboard_mouse", "keyboard_mouse"]
    assert len(builtin_host.provider.calls) == 4


@pytest.mark.parametrize("mode", ["auto", "first_ask", "always_ask"])
async def test_the_browser_asks_at_most_once_per_commission_across_runs_and_children(builtin_host, mode):
    await builtin_host.permission_store.set_mode("browser", mode)
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    lead = await _commission(builtin_host)
    child = await _commission(
        builtin_host, title="read subpage", parent_id=lead.id, name="agent-1", source="task_agent"
    )
    lead_grant = _grant(builtin_host, lead, images=True)
    child_grant = _grant(builtin_host, child, images=True)

    await _call(builtin_host, lead_grant, "browser_navigate_page", {"url": "https://example.com"})
    builtin_host.permissions.end_run(lead.id)
    await _call(builtin_host, lead_grant, "browser_take_screenshot")
    await _call(builtin_host, child_grant, "browser_navigate_page", {"url": "https://example.com/2"})

    expected_options = ("once", "deny") if mode == "always_ask" else ("always", "once", "deny")
    assert [(cid, ask.category, ask.options) for cid, ask in asker.asked] == [(lead.id, "browser", expected_options)]
    assert len(builtin_host.provider.calls) == 3

    # Ending the commission lets a brand-new commission ask once again.
    builtin_host.leases.release(lead.id)
    builtin_host.leases.release(child.id)
    builtin_host.permissions.end_session(lead.id)
    await builtin_host.ledger.transition(lead.id, "done", reason="test")
    other = await _commission(builtin_host, title="second task")
    await _call(builtin_host, _grant(builtin_host, other, images=True), "browser_navigate_page", {"url": "https://example.com"})
    assert len(asker.asked) == 2


async def test_auto_reuses_an_open_visible_browser_across_commissions_without_asking(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    first = await _commission(builtin_host)
    first_grant = _grant(builtin_host, first, images=True)
    await _call(builtin_host, first_grant, "browser_navigate_page", {"url": "https://example.com"})
    assert len(asker.asked) == 1
    builtin_host.leases.release(first.id)
    builtin_host.permissions.end_session(first.id)
    await builtin_host.ledger.transition(first.id, "done", reason="test")

    # The visible window stayed open: under auto, a new commission reuses it without asking.
    builtin_host.provider.open_for_reuse = True
    second = await _commission(builtin_host, title="check another page")
    result = await _call(
        builtin_host, _grant(builtin_host, second, images=True), "browser_navigate_page", {"url": "https://example.com/b"}
    )
    assert result.get("isError") is not True and len(asker.asked) == 1
    builtin_host.leases.release(second.id)
    builtin_host.permissions.end_session(second.id)
    await builtin_host.ledger.transition(second.id, "done", reason="test")

    # Explicit first_ask and always_ask still ask once per new commission even while the window is open.
    await builtin_host.permission_store.set_mode("browser", "first_ask")
    third = await _commission(builtin_host, title="third task")
    await _call(builtin_host, _grant(builtin_host, third, images=True), "browser_navigate_page", {"url": "https://example.com/c"})
    assert len(asker.asked) == 2
    builtin_host.leases.release(third.id)
    builtin_host.permissions.end_session(third.id)
    await builtin_host.ledger.transition(third.id, "done", reason="test")

    await builtin_host.permission_store.set_mode("browser", "always_ask")
    fourth = await _commission(builtin_host, title="fourth task")
    fourth_grant = _grant(builtin_host, fourth, images=True)
    await _call(builtin_host, fourth_grant, "browser_navigate_page", {"url": "https://example.com/d"})
    builtin_host.permissions.end_run(fourth.id)
    await _call(builtin_host, fourth_grant, "browser_take_screenshot")
    assert len(asker.asked) == 3


async def test_auto_reuse_refuses_when_browser_closes_while_waiting_for_the_lease(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.leases._shared_groups = frozenset()
    builtin_host.provider.open_for_reuse = True
    holder = await _commission(builtin_host, title="holding browser")
    waiter = await _commission(builtin_host, title="waiting for browser")
    await _call(builtin_host, _grant(builtin_host, holder, images=True), "browser_navigate_page", {"url": "https://example.com"})

    entering_lease = asyncio.Event()
    original_acquire = builtin_host.leases.acquire

    async def tracked_acquire(group: str, commission_id: str, **kwargs: Any) -> Any:
        if commission_id == waiter.id:
            entering_lease.set()
        return await original_acquire(group, commission_id, **kwargs)

    builtin_host.leases.acquire = tracked_acquire
    waiting = asyncio.ensure_future(
        _call(builtin_host, _grant(builtin_host, waiter, images=True), "browser_navigate_page", {"url": "https://example.com/2"})
    )
    await asyncio.wait_for(entering_lease.wait(), 5)
    while not builtin_host.leases._waiters:
        await asyncio.sleep(0)
    assert asker.asked == []
    builtin_host.provider.open_for_reuse = False
    builtin_host.leases.release(holder.id)
    result = await asyncio.wait_for(waiting, 5)

    assert result["isError"] is True and "no longer open" in _text(result)
    assert len(builtin_host.provider.calls) == 1
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None


async def test_auto_reuse_cleared_call_refuses_if_the_browser_closes_before_execution(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.open_for_reuse = True
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    arguments = {"url": "https://example.com"}

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", arguments)
    assert asker.asked == []

    # The browser disconnects before the cleared call arrives: refused, never silently started.
    builtin_host.provider.open_for_reuse = False
    result = await _call(builtin_host, grant, "browser_navigate_page", arguments)
    assert result["isError"] is True and "no longer open" in _text(result)
    assert builtin_host.provider.calls == []

    # Retrying asks the user once and then proceeds.
    retry = await _call(builtin_host, grant, "browser_navigate_page", arguments)
    assert retry.get("isError") is not True and [ask.category for _cid, ask in asker.asked] == ["browser"]
    assert len(builtin_host.provider.calls) == 1


async def test_auto_reuse_cleared_call_refuses_if_setting_tightens_to_first_ask(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.open_for_reuse = True
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    arguments = {"url": "https://example.com"}

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", arguments)
    await builtin_host.permission_store.set_mode("browser", "first_ask")
    result = await _call(builtin_host, grant, "browser_navigate_page", arguments)

    assert result["isError"] is True and "permission settings forbid" in _text(result)
    assert builtin_host.provider.calls == []


def test_browser_refusal_constants_are_shared_between_capabilities_and_browser_tools():
    from nekopower.builtin.browser import tools as browser_tools
    from nekopower.host.capabilities import BROWSER_CLOSED_BY_USER, BROWSER_NO_LONGER_OPEN

    assert browser_tools.CLOSED_BY_USER is BROWSER_CLOSED_BY_USER
    assert browser_tools.NO_LONGER_OPEN is BROWSER_NO_LONGER_OPEN


async def test_auto_reuse_still_asks_after_commission_receives_external_input(builtin_host):
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.open_for_reuse = True
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)

    builtin_host.permissions.received_external_input(commission.id)
    first = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    second = await _call(builtin_host, grant, "browser_take_screenshot")

    assert first.get("isError") is not True and second.get("isError") is not True
    assert [(cid, ask.category) for cid, ask in asker.asked] == [(commission.id, "browser")]
    assert len(builtin_host.provider.calls) == 2


async def test_auto_reuse_refusal_and_provider_closed_by_user_audit_and_release_lease(builtin_host):
    from nekopower.host.capabilities import BROWSER_CLOSED_BY_USER, BROWSER_NO_LONGER_OPEN

    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    builtin_host.provider.open_for_reuse = True

    # 1. Pre-check refusal when browser closes between clear_call and execution records capability_denied.
    c1 = await _commission(builtin_host, title="closed before run")
    g1 = _grant(builtin_host, c1, images=True)
    args = {"url": "https://example.com"}
    await builtin_host.gateway.clear_call(c1.id, "browser_navigate_page", args)
    builtin_host.provider.open_for_reuse = False
    refused_closed = await _call(builtin_host, g1, "browser_navigate_page", args)
    assert refused_closed["isError"] is True and "no longer open" in _text(refused_closed)
    denied_c1 = [
        event.payload for event in await builtin_host.ledger.events(c1.id) if event.type == "capability_denied"
    ]
    assert denied_c1 == [{"capability": "builtin:browser:browser_navigate_page", "reason": "browser_closed"}]
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None

    # 2. Pre-check refusal when user closed the browser between clear_call and execution records browser_reopen.
    builtin_host.provider.open_for_reuse = True
    builtin_host.provider.closed_by_user = False
    c2 = await _commission(builtin_host, title="user closed before run")
    g2 = _grant(builtin_host, c2, images=True)
    await builtin_host.gateway.clear_call(c2.id, "browser_navigate_page", args)
    builtin_host.provider.closed_by_user = True
    refused_reopen = await _call(builtin_host, g2, "browser_navigate_page", args)
    assert refused_reopen["isError"] is True and "closed by the user" in _text(refused_reopen)
    denied_c2 = [
        event.payload for event in await builtin_host.ledger.events(c2.id) if event.type == "capability_denied"
    ]
    assert denied_c2 == [{"capability": "builtin:browser:browser_navigate_page", "reason": "browser_reopen"}]
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None

    # 3. Pre-execution race where provider refuses on require_open with structured denied_reason="browser_reopen"
    # releases the lease and records capability_denied with reason="browser_reopen".
    builtin_host.provider.open_for_reuse = True
    builtin_host.provider.closed_by_user = False
    builtin_host.provider.outcome = BuiltinOutcome(False, BROWSER_CLOSED_BY_USER, denied_reason="browser_reopen")
    c3 = await _commission(builtin_host, title="user closed before handler")
    g3 = _grant(builtin_host, c3, images=True)
    race_result = await _call(builtin_host, g3, "browser_navigate_page", args)
    assert race_result["isError"] is True and _text(race_result) == BROWSER_CLOSED_BY_USER
    denied_c3 = [
        event.payload for event in await builtin_host.ledger.events(c3.id) if event.type == "capability_denied"
    ]
    assert denied_c3 == [{"capability": "builtin:browser:browser_navigate_page", "reason": "browser_reopen"}]
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None

    # 4. Pre-execution race where provider refuses on require_open with denied_reason="browser_closed"
    # releases the lease and records capability_denied with reason="browser_closed".
    builtin_host.provider.outcome = BuiltinOutcome(False, BROWSER_NO_LONGER_OPEN, denied_reason="browser_closed")
    c4 = await _commission(builtin_host, title="browser disconnected before handler")
    g4 = _grant(builtin_host, c4, images=True)
    race_closed = await _call(builtin_host, g4, "browser_navigate_page", args)
    assert race_closed["isError"] is True and _text(race_closed) == BROWSER_NO_LONGER_OPEN
    denied_c4 = [
        event.payload for event in await builtin_host.ledger.events(c4.id) if event.type == "capability_denied"
    ]
    assert denied_c4 == [{"capability": "builtin:browser:browser_navigate_page", "reason": "browser_closed"}]
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None

    # 5. PR #4231 Optional #1: mid-call disconnect (denied_reason=None) records failed execution,
    # emits NO capability_denied, does not claim "Nothing was done", and still releases the lease.
    from nekopower.host.capabilities import BROWSER_CLOSED_DURING_CALL_BY_USER

    builtin_host.provider.outcome = BuiltinOutcome(False, BROWSER_CLOSED_DURING_CALL_BY_USER)
    c5 = await _commission(builtin_host, title="user closed during handler")
    g5 = _grant(builtin_host, c5, images=True)
    mid_call = await _call(builtin_host, g5, "browser_navigate_page", args)
    assert mid_call["isError"] is True
    assert _text(mid_call) == BROWSER_CLOSED_DURING_CALL_BY_USER
    assert "Nothing was done" not in _text(mid_call)
    assert [e for e in await builtin_host.ledger.events(c5.id) if e.type == "capability_denied"] == []
    records_c5 = await builtin_host.ledger.run(
        lambda db: call_audit.read_trace(db, c5.id, now=builtin_host.ledger._clock())
    )
    assert any(r["kind"] == "device" and r["status"] == "failed" for r in records_c5)
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None
    assert denied_c4 == [{"capability": "builtin:browser:browser_navigate_page", "reason": "browser_closed"}]
    assert builtin_host.leases.holder(BUILTIN_GROUP_BROWSER) is None


async def test_a_builtin_that_fails_is_an_error_result(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(False, "the page never loaded")
    grant = _grant(builtin_host, await _commission(builtin_host))

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result == {"content": [{"type": "text", "text": "the page never loaded"}], "isError": True}


@pytest.mark.parametrize(("success", "text"), [(True, "done"), (False, "failed")])
async def test_an_outcome_without_text_still_says_how_it_ended(builtin_host, success, text):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(success, "")
    grant = _grant(builtin_host, await _commission(builtin_host))

    result = await _call(builtin_host, grant, "browser_navigate_page")

    assert result == {"content": [{"type": "text", "text": text}], "isError": not success}


async def test_a_builtin_that_raises_is_an_error_result_without_its_text(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = RuntimeError("secret screen contents")
    grant = _grant(builtin_host, await _commission(builtin_host))

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True
    assert "secret screen contents" not in _text(result)
    assert _text(result) == "browser_navigate_page failed: RuntimeError"


async def test_stopping_the_commission_stops_a_builtin_call_under_way(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.hold = asyncio.Event()
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)

    call = asyncio.ensure_future(_call(builtin_host, grant, "computer", {"action": "click"}))
    grant.in_flight.add(call)
    await asyncio.wait_for(builtin_host.provider.started.wait(), 5)
    builtin_host.gateway.revoke(commission.id)
    with pytest.raises(asyncio.CancelledError):
        await call

    assert builtin_host.provider.cancelled == ["computer"]


async def test_builtin_result_text_is_capped_in_tokens(builtin_host):
    from config.nekopower_settings import GATEWAY_RESULT_MAX_TOKENS
    from utils.tokenize import count_tokens

    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(True, " ".join(f"line{n}" for n in range(20000)))
    grant = _grant(builtin_host, await _commission(builtin_host))

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert GATEWAY_RESULT_MAX_TOKENS - 50 <= count_tokens(_text(result)) <= GATEWAY_RESULT_MAX_TOKENS


# -- pictures in a result --------------------------------------------------------


async def test_a_result_with_pictures_is_one_text_block_followed_by_image_blocks(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(
        True, "clicked", images=(BuiltinImage("QUJD", "image/jpeg"), BuiltinImage("REVG", "image/png"))
    )
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)

    result = await _call(builtin_host, grant, "computer", {"action": "click"})

    assert result == {
        "content": [
            {"type": "text", "text": "clicked"},
            {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"},
            {"type": "image", "data": "REVG", "mimeType": "image/png"},
        ],
        "isError": False,
    }


async def test_a_step_that_failed_still_hands_its_picture_back(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.outcome = BuiltinOutcome(
        False, "nothing to click there", images=(BuiltinImage("QUJD", "image/jpeg"),)
    )
    grant = _grant(builtin_host, await _commission(builtin_host), images=True)

    result = await _call(builtin_host, grant, "computer", {"action": "click"})

    assert result == {
        "content": [
            {"type": "text", "text": "nothing to click there"},
            {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"},
        ],
        "isError": True,
    }


async def test_pictures_are_left_out_for_a_model_that_cannot_see_them_and_the_text_says_so(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    # A tool such a model is offered hands a picture back all the same.
    builtin_host.provider.outcome = BuiltinOutcome(True, "loaded", images=(BuiltinImage("QUJD", "image/jpeg"),))
    grant = _grant(builtin_host, await _commission(builtin_host), images=False)

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result == {
        "content": [
            {"type": "text", "text": "loaded\n[A picture was returned, but this model cannot see pictures.]"}
        ],
        "isError": False,
    }


# -- one commission at a time on the desktop and in the browser -------------------


async def test_a_builtin_call_occupies_its_group_before_it_runs_and_keeps_it(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    builtin_host.provider.observe = builtin_host.leases.occupied
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)

    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    # Occupied by the time the tool ran, and still: the next step finds the
    # page as this one left it.
    assert builtin_host.provider.observed == [{"browser": commission.id}]
    held = builtin_host.leases.holder("browser")
    assert (held.team, held.title, held.members) == (commission.id, "plan the trip", {commission.id})
    assert builtin_host.leases.holder("keyboard_mouse") is None

    await _call(builtin_host, grant, "computer", {"action": "screenshot"})

    assert builtin_host.leases.occupied() == {"browser": commission.id, "keyboard_mouse": commission.id}


async def test_a_group_another_task_occupies_is_left_alone_and_the_task_agent_is_told_who_has_it(
    builtin_host, short_wait
):
    tool, group, what = "computer", "keyboard_mouse", "desktop"
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    first_grant = _grant(builtin_host, first, images=True)
    second_grant = _grant(builtin_host, second, images=True)
    await _call(builtin_host, first_grant, tool)

    result = await asyncio.wait_for(_call(builtin_host, second_grant, tool), 10)

    assert result["isError"] is True
    text = _text(result)
    assert text.startswith(f"The {what} is in use by another task (plan the trip) and did not come free in time.")
    assert "Nothing was done." in text
    # Only the first commission's step ran, and it still has the group.
    assert [(name, cid) for name, cid, _args in builtin_host.provider.calls] == [(tool, first.id)]
    assert builtin_host.leases.occupied() == {group: first.id}
    occupied = [
        event.payload for event in await builtin_host.ledger.events(second.id) if event.type == "builtin_occupied"
    ]
    assert occupied == [{"capability": f"builtin:{group}:{tool}", "by": first.id}]


async def test_multiple_tasks_share_the_browser_concurrently_through_the_gateway(builtin_host, short_wait):
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    first_grant = _grant(builtin_host, first, images=True)
    second_grant = _grant(builtin_host, second, images=True)

    res1 = await _call(builtin_host, first_grant, "browser_navigate_page", {"url": "https://a.example"})
    res2 = await asyncio.wait_for(
        _call(builtin_host, second_grant, "browser_navigate_page", {"url": "https://b.example"}), 10
    )

    assert res1["isError"] is False and res2["isError"] is False
    assert builtin_host.leases.occupied_teams("browser") == [first.id, second.id]
    assert [(name, cid) for name, cid, _args in builtin_host.provider.calls] == [
        ("browser_navigate_page", first.id),
        ("browser_navigate_page", second.id),
    ]


async def test_the_browser_being_occupied_does_not_keep_another_task_from_the_desktop(builtin_host, short_wait):
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    await _call(builtin_host, _grant(builtin_host, first, images=True), "browser_navigate_page")

    result = await asyncio.wait_for(
        _call(builtin_host, _grant(builtin_host, second, images=True), "computer", {"action": "screenshot"}), 10
    )

    assert result["isError"] is False
    assert builtin_host.leases.occupied() == {"browser": first.id, "keyboard_mouse": second.id}


async def test_a_commission_waiting_for_a_group_gets_it_when_the_other_commission_ends(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    await _call(builtin_host, _grant(builtin_host, first, images=True), "computer", {"action": "screenshot"})

    waiting = asyncio.ensure_future(
        _call(builtin_host, _grant(builtin_host, second, images=True), "computer", {"action": "screenshot"})
    )
    await wait_until(lambda: builtin_host.leases._waiters, what="the second commission waiting for the desktop")
    assert len(builtin_host.provider.calls) == 1
    await builtin_host.ledger.transition(first.id, "done", reason="test")

    result = await asyncio.wait_for(waiting, 10)
    assert result["isError"] is False
    assert [cid for _name, cid, _args in builtin_host.provider.calls] == [first.id, second.id]
    assert builtin_host.leases.occupied() == {"keyboard_mouse": second.id}


@pytest.mark.parametrize("status", ["cancelled", "waiting_user"])
async def test_a_commission_that_stopped_working_while_it_waited_for_a_group_does_not_run_the_tool(
    builtin_host, status
):
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    await _call(builtin_host, _grant(builtin_host, first, images=True), "computer", {"action": "screenshot"})
    waiting = asyncio.ensure_future(
        _call(builtin_host, _grant(builtin_host, second, images=True), "computer", {"action": "screenshot"})
    )
    await wait_until(lambda: builtin_host.leases._waiters, what="the second commission waiting for the desktop")

    # Stopped, or asking the user something, by the time its turn comes.
    await builtin_host.ledger.transition(second.id, status, reason="test")
    await builtin_host.ledger.transition(first.id, "done", reason="test")
    result = await asyncio.wait_for(waiting, 10)

    assert result["isError"] is True and "no longer under way" in _text(result)
    assert [cid for _name, cid, _args in builtin_host.provider.calls] == [first.id]
    # The desktop it was handed is given straight back.
    assert builtin_host.leases.occupied() == {}


async def test_revoking_desktop_approval_while_queued_keeps_the_next_provider_call_from_running(builtin_host):
    builtin_host.permissions.set_asker(Asker("session"))
    holder = await _commission(builtin_host)
    other = await _commission(builtin_host, title="second desktop task")
    await _call(builtin_host, _grant(builtin_host, holder, images=True), "computer", {"action": "screenshot"})
    other_grant = _grant(builtin_host, other, images=True)
    await _call(builtin_host, other_grant, "browser_navigate_page")
    waiting = asyncio.create_task(_call(builtin_host, other_grant, "computer", {"action": "screenshot"}))
    await wait_until(lambda: builtin_host.leases._waiters, what="second task waiting at the device")
    await builtin_host.permission_store.set_mode("keyboard_mouse", "deny")
    await builtin_host.ledger.transition(holder.id, "done", reason="test")
    result = await asyncio.wait_for(waiting, 10)
    assert result["isError"] and "permission denied" in _text(result)
    assert [cid for _, cid, _ in builtin_host.provider.calls] == [holder.id, other.id]
    assert builtin_host.leases.occupied() == {"browser": other.id}


async def test_decline_inside_provider_queue_keeps_parallel_browser_call_occupied(builtin_host, monkeypatch):
    host = builtin_host
    await host.permission_store.set_mode("browser", "allow")
    commission = await _commission(host)
    grant = _grant(host, commission)
    running, finish = asyncio.Event(), asyncio.Event()

    async def run(tool, *, commission_id, arguments, still_allowed):
        assert still_allowed()
        if arguments["url"] == "queued":
            return BuiltinOutcome(False, "permission denied")
        running.set()
        await finish.wait()
        return BuiltinOutcome(True, "finished")

    monkeypatch.setattr(host.provider, "run", run)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(_call(host, grant, "browser_navigate_page", {"url": "active"}))
        await running.wait()
        denied = await _call(host, grant, "browser_navigate_page", {"url": "queued"})
        assert denied["isError"] and host.leases.occupied() == {"browser": commission.id}
        finish.set()
    assert host.leases.occupied() == {"browser": commission.id}


async def test_stopping_a_commission_stops_its_call_that_waits_for_a_group(builtin_host):
    builtin_host.permissions.set_asker(Asker("once"))
    first = await _commission(builtin_host)
    second = await _commission(builtin_host, title="book the hotel")
    await _call(builtin_host, _grant(builtin_host, first, images=True), "computer", {"action": "screenshot"})
    second_grant = _grant(builtin_host, second, images=True)
    waiting = asyncio.ensure_future(_call(builtin_host, second_grant, "computer", {"action": "screenshot"}))
    second_grant.in_flight.add(waiting)
    await wait_until(lambda: builtin_host.leases._waiters, what="the second commission waiting for the desktop")

    builtin_host.gateway.revoke(second.id)
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert builtin_host.leases._waiters == set()
    assert builtin_host.leases.occupied() == {"keyboard_mouse": first.id}
    assert len(builtin_host.provider.calls) == 1


async def test_browser_upload_file_checks_outside_read_only_for_files_outside_workdir(builtin_host, tmp_path):
    upload_def = {
        "name": "browser_upload_file",
        "description": "Upload a file.",
        "parameters": {
            "type": "object",
            "properties": {"uid": {"type": "string"}, "filePath": {"type": "string"}},
            "required": ["uid", "filePath"],
        },
    }
    builtin_host.provider.definitions["browser_upload_file"] = (BUILTIN_GROUP_BROWSER, upload_def, False)
    builtin_host.registry.invalidate()
    await builtin_host.permission_store.set_mode("browser", "allow")

    workdir = tmp_path / "work"
    workdir.mkdir()
    inside = workdir / "notes.txt"
    inside.write_text("hi", encoding="utf-8")
    outside_dir = tmp_path / "secret"
    outside_dir.mkdir()
    outside = outside_dir / "doc.pdf"
    outside.write_bytes(b"%PDF")

    commission = await _commission(builtin_host, workdir=str(workdir))
    grant = _grant(builtin_host, commission)

    # Inside workdir (even as a relative path): no outside_read prompt; passed resolved.
    asker = Asker("deny")
    builtin_host.permissions.set_asker(asker)
    ok = await _call(builtin_host, grant, "browser_upload_file", {"uid": "1_1", "filePath": "notes.txt"})
    assert ok["isError"] is False
    assert asker.asked == []
    assert builtin_host.provider.calls[-1][2]["filePath"] == str(inside.resolve())

    # Outside workdir: denied when outside_read is declined.
    denied = await _call(builtin_host, grant, "browser_upload_file", {"uid": "1_1", "filePath": str(outside)})
    assert denied["isError"] is True
    assert [(ask.category, ask.key, ask.detail.get("path")) for _cid, ask in asker.asked] == [
        ("outside_read", None, str(outside.resolve()))
    ]
    assert len(builtin_host.provider.calls) == 1

    # Approved once: allowed and forwarded with the resolved path.
    asker_ok = Asker("once")
    builtin_host.permissions.set_asker(asker_ok)
    allowed = await _call(builtin_host, grant, "browser_upload_file", {"uid": "1_1", "filePath": str(outside)})
    assert allowed["isError"] is False
    assert [(ask.category, ask.key, ask.detail.get("path")) for _cid, ask in asker_ok.asked] == [
        ("outside_read", None, str(outside.resolve()))
    ]
    assert builtin_host.provider.calls[-1][2]["filePath"] == str(outside.resolve())


async def test_nekos_own_data_is_not_uploaded_unasked_from_a_working_directory_that_holds_it(
    builtin_host, tmp_path, monkeypatch
):
    upload_def = {
        "name": "browser_upload_file",
        "description": "Upload a file.",
        "parameters": {
            "type": "object",
            "properties": {"uid": {"type": "string"}, "filePath": {"type": "string"}},
            "required": ["uid", "filePath"],
        },
    }
    builtin_host.provider.definitions["browser_upload_file"] = (BUILTIN_GROUP_BROWSER, upload_def, False)
    builtin_host.registry.invalidate()
    await builtin_host.permission_store.set_mode("browser", "allow")
    docs = tmp_path / "docs"
    data = docs / "N.E.K.O"
    monkeypatch.setattr(builtin_host.paths, "data_roots", lambda: (data,))
    monkeypatch.setattr(builtin_host.paths, "memory_dir", lambda: data / "memory")
    plain, memory, settings, left, beyond = (
        docs / "a.txt", data / "memory" / "Lan" / "facts.json", data / "config" / "core.json",
        data / "left" / "1.txt", tmp_path / "b.txt",
    )
    for path in (plain, memory, settings, left, beyond):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    await builtin_host.ledger.create_session(name="other", lanlan_name="Lan", kind="single", workdir=str(left.parent))
    commission = await _commission(builtin_host, workdir=str(docs))
    grant = _grant(builtin_host, commission)

    async def upload(path: Any, answer: str) -> tuple[bool, list[tuple[Any, ...]]]:
        asker = Asker(answer)
        builtin_host.permissions.set_asker(asker)
        result = await _call(builtin_host, grant, "browser_upload_file", {"uid": "1_1", "filePath": str(path)})
        return result["isError"], [
            (ask.category, ask.detail["path"], ask.detail.get("own_data"), ask.options) for _cid, ask in asker.asked
        ]

    assert await upload(plain, "deny") == (False, [])
    narrow = ("session", "once", "deny")
    # What another session left there is read unasked, but not sent out: nor is it from any other working directory.
    for path in (memory, settings, left):
        assert await upload(path, "deny") == (True, [("outside_read", str(path.resolve()), True, narrow)])
    assert len(builtin_host.provider.calls) == 1
    # A yes to files outside is none to it, and a yes to one file of it is none to another.
    assert await upload(beyond, "session") == (False, [("outside_read", str(beyond.resolve()), None, ("always", *narrow))])
    assert await upload(beyond, "deny") == (False, [])
    assert await upload(memory, "session") == (False, [("outside_read", str(memory.resolve()), True, narrow)])
    assert await upload(memory, "deny") == (False, [])
    assert (await upload(settings, "deny"))[0] is True
    # A yes for the session is over once either rule was tightened, also when that was undone since.
    store = builtin_host.permission_store
    assert await upload(memory, "deny") == (False, [])
    await store.set_mode("workdir_files", "deny")
    await store.set_mode("workdir_files", "auto")
    assert (await upload(memory, "deny"))[0] is True
    # Nor is a yes to a file outside one to it, where the file has become that since.
    await builtin_host.gateway.clear_call(commission.id, "browser_upload_file", {"uid": "1_1", "filePath": str(beyond)})
    with monkeypatch.context() as patched:
        patched.setattr(builtin_host.paths, "memory_dir", lambda: beyond.parent)
        result = await _call(builtin_host, grant, "browser_upload_file", {"uid": "1_1", "filePath": str(beyond)})
    assert result["isError"] and "changed after approval" in _text(result)
    # Files of the working directory forbidden, it is not sent out either, whatever is allowed outside.
    await builtin_host.permission_store.set_mode("outside_read", "allow")
    assert await upload(settings, "once") == (False, [])
    await store.set_mode("workdir_files", "deny")
    assert await upload(settings, "once") == (True, [])
    # Asked about under one of the two, and the other forbidden before it is sent: while the question
    # is open, while the call waits to be made, and while it waits for the browser.
    calls = len(builtin_host.provider.calls)
    arguments = {"uid": "1_1", "filePath": str(settings)}

    async def forbid() -> None:
        await store.set_mode("outside_read", "deny")

    class Forbids(Asker):
        async def __call__(self, commission_id: str, ask: Any) -> str:
            await forbid()
            return await super().__call__(commission_id, ask)

    occupy = builtin_host.leases.acquire

    async def acquire(*args: Any, **more: Any) -> Any:
        held = await occupy(*args, **more)
        await forbid()
        return held

    for when in ("asked", "cleared", "waits"):
        await store.set_mode("workdir_files", "always_ask")
        await store.set_mode("outside_read", "allow")
        asker = Forbids("once") if when == "asked" else Asker("once")
        builtin_host.permissions.set_asker(asker)
        with monkeypatch.context() as patched:
            if when == "cleared":
                await builtin_host.gateway.clear_call(commission.id, "browser_upload_file", arguments)
                await forbid()
            elif when == "waits":
                patched.setattr(builtin_host.leases, "acquire", acquire)
            result = await _call(builtin_host, grant, "browser_upload_file", arguments)
        assert result["isError"] and "the permission settings forbid this" in _text(result), when
        assert [ask.category for _cid, ask in asker.asked] == ["workdir_files"], when
    assert len(builtin_host.provider.calls) == calls


# When something changes after the user allowed an upload (or while they are asked), and what does.
UPLOAD_MOMENTS = ("while it is asked", "before the call comes", "while the browser is another's", "as its turn comes")
UPLOAD_CHANGES = (
    "files inside are forbidden", "files outside are forbidden", "inside, and allowed again", "outside, and allowed again",
    "the file leads to the memory", "the memory is kept where the file is", "the file leads to a session's record", "the file is gone",
)
# What is seen as it is sent is what was allowed, or it is not sent. One is seen by nobody: where N.E.K.O keeps its
# data is read from the disk, and the last look, in the browser's own queue, may not wait for one.
UPLOADED_ALL_THE_SAME = {("as its turn comes", "the memory is kept where the file is")}


@pytest.mark.parametrize("change", UPLOAD_CHANGES)
@pytest.mark.parametrize("moment", UPLOAD_MOMENTS)
async def test_a_file_is_uploaded_only_while_it_is_what_was_allowed(builtin_host, tmp_path, monkeypatch, moment, change):
    from nekopower.builtin.browser.session import BrowserError, file_to_upload
    from nekopower.host.capabilities import BuiltinOutcome

    upload_def = {
        "name": "browser_upload_file",
        "description": "Upload a file.",
        "parameters": {
            "type": "object",
            "properties": {"uid": {"type": "string"}, "filePath": {"type": "string"}},
            "required": ["uid", "filePath"],
        },
    }
    host, store = builtin_host, builtin_host.permission_store
    host.provider.definitions["browser_upload_file"] = (BUILTIN_GROUP_BROWSER, upload_def, False)
    host.registry.invalidate()
    await store.set_mode("browser", "allow")
    docs, beyond, places = tmp_path / "docs", tmp_path / "beyond", {}
    data = docs / "N.E.K.O"
    record = data / "nekopower" / "task_agents" / "projects" / "p" / "sessions" / "s-other"
    for name, folder in (("memory", data / "memory"), ("beyond", beyond), ("record", record)):
        folder.mkdir(parents=True)
        (folder / "transcript.jsonl").write_text(name, encoding="utf-8")
        places[name] = folder
    monkeypatch.setattr(host.paths, "data_roots", lambda: (data,))
    monkeypatch.setattr(host.paths, "memory_dir", lambda: places["memory"])
    await host.ledger.create_session(name="other", lanlan_name="Lan", kind="single", session_dir=str(record))
    # The settings are changed on N.E.K.O's own data, which goes by both; a file on one that is nobody's.
    about_settings = change in UPLOAD_CHANGES[:4]
    file = (places["memory"] if about_settings else beyond) / "transcript.jsonl"
    arguments = {"uid": "1_1", "filePath": str(file)}

    async def happens(now: str) -> None:
        if now != moment:
            return
        if about_settings:
            rule = "workdir_files" if change.startswith(("files inside", "inside")) else "outside_read"
            await store.set_mode(rule, "deny")
            if change.endswith("allowed again"):
                await store.set_mode(rule, "auto")
        elif change == "the memory is kept where the file is":
            places["memory"] = beyond
        else:
            file.unlink()
            if change != "the file is gone":
                beyond.rmdir()
                _link_directory(beyond, places["memory"] if change.endswith("the memory") else record)

    class Changes(Asker):
        async def __call__(self, commission_id: str, ask: Any) -> str:
            await happens(UPLOAD_MOMENTS[0])
            return await super().__call__(commission_id, ask)

    occupy, sent = host.leases.acquire, []

    async def acquire(*args: Any, **more: Any) -> Any:
        held = await occupy(*args, **more)
        await happens(UPLOAD_MOMENTS[2])
        return held

    async def run(_capability: Any, *, arguments: Any, still_allowed: Any, **_more: Any) -> Any:
        # As the browser does: it waits for its turn, asks once more, and looks at the file before it takes it.
        await happens(UPLOAD_MOMENTS[3])
        if not still_allowed():
            return BuiltinOutcome(False, "permission denied", denied_reason="settings")
        try:
            sent.append(file_to_upload(arguments["filePath"]))
        except BrowserError as exc:
            return BuiltinOutcome(False, str(exc))
        return BuiltinOutcome(True, "File uploaded.")

    monkeypatch.setattr(host.leases, "acquire", acquire)
    monkeypatch.setattr(host.provider, "run", run)
    asker = Changes("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host, workdir=str(docs))
    grant = _grant(host, commission)
    await host.gateway.clear_call(commission.id, "browser_upload_file", arguments)
    await happens(UPLOAD_MOMENTS[1])
    result = await _call(host, grant, "browser_upload_file", arguments)
    assert len(asker.asked) == 1
    uploaded = (moment, change) in UPLOADED_ALL_THE_SAME
    assert (bool(sent), result["isError"]) == (uploaded, not uploaded)


def _link_directory(link: Any, target: Any) -> None:
    import os

    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


async def test_browser_upload_file_rejects_target_changed_between_approval_and_execution(
    builtin_host, tmp_path, monkeypatch
):
    from nekopower.host import gateway as gateway_module

    upload_def = {
        "name": "browser_upload_file",
        "description": "Upload a file.",
        "parameters": {
            "type": "object",
            "properties": {"uid": {"type": "string"}, "filePath": {"type": "string"}},
            "required": ["uid", "filePath"],
        },
    }
    builtin_host.provider.definitions["browser_upload_file"] = (BUILTIN_GROUP_BROWSER, upload_def, False)
    builtin_host.registry.invalidate()
    await builtin_host.permission_store.set_mode("browser", "allow")

    workdir = tmp_path / "work"
    workdir.mkdir()
    inside = workdir / "report.txt"
    inside.write_text("safe", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    commission = await _commission(builtin_host, workdir=str(workdir))
    grant = _grant(builtin_host, commission)

    # Pre-approve via clear_call while report.txt resolves inside workdir (no outside_read needed).
    arguments = {"uid": "1_1", "filePath": "report.txt"}
    await builtin_host.gateway.clear_call(commission.id, "browser_upload_file", arguments)

    # Simulate symlink swap after approval so the same filePath now resolves outside workdir.
    monkeypatch.setattr(gateway_module, "_resolve_upload_path", lambda raw, wd: (str(outside.resolve()), True))

    blocked = await _call(builtin_host, grant, "browser_upload_file", arguments)
    assert blocked["isError"] is True
    assert "changed after approval" in _text(blocked)
    assert builtin_host.provider.calls == []


async def test_a_task_agent_uses_the_group_the_commission_that_started_it_occupies(builtin_host, short_wait):
    builtin_host.permissions.set_asker(Asker("once"))
    lead = await _commission(builtin_host)
    child = await _commission(
        builtin_host, title="look up trains", parent_id=lead.id, name="agent-1", source="task_agent"
    )
    await _call(builtin_host, _grant(builtin_host, lead), "browser_navigate_page")

    result = await asyncio.wait_for(
        _call(builtin_host, _grant(builtin_host, child), "browser_navigate_page"), 10
    )

    assert result["isError"] is False
    held = builtin_host.leases.holder("browser")
    assert (held.team, held.members) == (lead.id, {lead.id, child.id})
    assert [cid for _name, cid, _args in builtin_host.provider.calls] == [lead.id, child.id]


# ---------------------------------------------------------------------------
# A call ruled on before it is made (for a runtime whose client gives a call little time)
# ---------------------------------------------------------------------------


async def test_a_call_ruled_on_before_it_is_made_asks_the_user_once(host, server):
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)

    # Before the call: the user is asked now, for as long as it takes.
    await host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "mcp__notes__search"})
    assert [(ask.category, ask.key) for _cid, ask in asker.asked] == [("mcp_server", "notes")]
    assert server.calls == []

    result = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})

    # The call is carried out on that answer and asks nobody a second time.
    assert _text(result) == "3 notes" and len(asker.asked) == 1
    # "Once" was for that call: the next one is asked about again.
    await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})
    assert len(asker.asked) == 2


async def test_a_call_refused_before_it_is_made_is_answered_as_one_refused_at_the_entry(host, server):
    _mcp(server)
    asker = Asker("deny")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)

    await host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "mcp__notes__search"})
    result = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})

    assert result["isError"] and "the user declined" in _text(result)
    assert server.calls == [] and len(asker.asked) == 1
    denied = [event for event in await host.ledger.events(commission.id) if event.type == "capability_denied"]
    assert len(denied) == 1


async def test_a_call_allowed_before_it_is_made_is_refused_when_the_settings_forbid_it_since(host, server):
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)

    await host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "mcp__notes__search"})
    # Denied after the user allowed it and before the call came: the settings win.
    await host.permission_store.set_mode("mcp_server", "deny", key="notes")
    result = await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})

    assert result["isError"] and "the permission settings forbid this" in _text(result)
    assert server.calls == [] and len(asker.asked) == 1 and grant.cleared == {}
    denied = [event for event in await host.ledger.events(commission.id) if event.type == "capability_denied"]
    assert len(denied) == 1


async def test_what_was_ruled_on_does_not_wait_for_its_call_for_ever(host, server, monkeypatch):
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_CLEARED_CALL_SECONDS", 0.05)
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)

    await host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "mcp__notes__search"})
    assert len(grant.cleared) == 1
    await asyncio.sleep(0.3)

    # Dropped when its time was up, not when a call came by.
    assert grant.cleared == {}
    # A call that comes after that is ruled on like any other.
    await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search"})
    assert len(asker.asked) == 2 and grant.cleared == {}


async def test_what_was_ruled_on_is_for_the_call_the_user_was_asked_about_and_no_other(host, server):
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    grant = _grant(host, commission)
    asked_about = {"name": "mcp__notes__search", "arguments": {"query": "milk", "limit": 3}}

    await host.gateway.clear_call(commission.id, CALL_TOOL, asked_about)
    # The turn was stopped and that call never came; another one of the same tool does.
    await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search", "arguments": {"query": "passwords"}})

    # "This once" was not for it: it is asked about itself, and what was ruled on still waits.
    assert len(asker.asked) == 2 and len(grant.cleared) == 1

    # The call the user was asked about, however its arguments are ordered, is carried out on that answer.
    await _call(host, grant, CALL_TOOL, {"name": "mcp__notes__search", "arguments": {"limit": 3, "query": "milk"}})
    assert len(asker.asked) == 2 and grant.cleared == {}


async def test_what_was_ruled_on_is_for_that_capability_of_that_commission(host, server):
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    other = await _commission(host, title="another one", dispatch_text="another one")
    grant, other_grant = _grant(host, commission), _grant(host, other)

    await host.gateway.clear_call(commission.id, "mcp__notes__search", {})
    await _call(host, other_grant, CALL_TOOL, {"name": "mcp__notes__search"})
    await _call(host, grant, CALL_TOOL, {"name": "mcp__calendar__today"})

    # Neither took what was ruled on for the first commission's search.
    assert [(cid, ask.key) for cid, ask in asker.asked] == [
        (commission.id, "notes"),
        (other.id, "notes"),
        (commission.id, "calendar"),
    ]
    assert [capability_id for capability_id, _digest in grant.cleared] == ["mcp:notes:search"]


async def test_nothing_is_ruled_on_for_a_call_that_will_carry_nothing_out(builtin_host, server):
    _mcp(server)
    asker = Asker("deny")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True, loaded=())

    await builtin_host.gateway.clear_call(commission.id, SEARCH_TOOL, {"query": "notes"})
    await builtin_host.gateway.clear_call(commission.id, CALL_TOOL, {"arguments": {}})
    await builtin_host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "no_such_capability"})
    # A tool of a group that was not handed over: the call hands the group over instead.
    await builtin_host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "browser_take_screenshot"})
    await builtin_host.gateway.clear_call("no-such-commission", CALL_TOOL, {"name": "mcp__notes__search"})
    assert asker.asked == [] and grant.cleared == {}

    # The group's first call is carried out, so it is ruled on.
    await builtin_host.gateway.clear_call(
        commission.id, CALL_TOOL, {"name": "browser_navigate_page", "arguments": {"url": "https://example.com"}}
    )
    assert [ask.category for _cid, ask in asker.asked] == ["browser"]


async def test_a_commission_that_is_over_is_asked_nothing(host, server):
    _mcp(server)
    asker = Asker("once")
    host.permissions.set_asker(asker)
    commission = await _commission(host)
    _grant(host, commission)
    await host.ledger.transition(commission.id, "done")

    await host.gateway.clear_call(commission.id, CALL_TOOL, {"name": "mcp__notes__search"})

    assert asker.asked == []


async def test_a_browser_the_user_closed_is_asked_about_before_the_call_that_opens_it(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})

    # Asked now; nothing was carried out and the browser is still closed.
    assert [ask.category for _cid, ask in asker.asked] == ["browser_reopen"]
    assert builtin_host.provider.calls == [] and builtin_host.provider.closed_by_user is True

    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    # The call opens it on the agreement given before, and the user is not asked again.
    assert result.get("isError") is not True and len(asker.asked) == 1
    assert builtin_host.provider.reopened == ["agreement-1"] and builtin_host.provider.agreed == 1
    assert builtin_host.provider.ended == ["agreement-1"]


async def test_a_refusal_to_open_the_browser_again_given_before_the_call_is_what_the_call_is_told(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    asker = Asker("deny")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})
    result = await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})

    assert result["isError"] is True and "does not want it opened again" in _text(result)
    assert builtin_host.provider.calls == [] and len(asker.asked) == 1


async def test_an_agreement_given_before_a_call_that_never_comes_ends(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    builtin_host.permissions.set_asker(Asker("once"))
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})
    # Ruled on again before the first call came: the earlier agreement is over.
    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})
    assert builtin_host.provider.ended == ["agreement-1"]
    assert [capability_id for capability_id, _digest in grant.cleared] == ["builtin:browser:browser_navigate_page"]

    # The commission's token is taken back: so is what waited for its call.
    builtin_host.gateway.revoke(commission.id)
    assert builtin_host.provider.ended == ["agreement-1", "agreement-2"] and grant.cleared == {}
    assert builtin_host.provider.calls == []


async def test_an_agreement_whose_call_never_comes_ends_when_its_time_is_up(builtin_host, monkeypatch):
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_CLEARED_CALL_SECONDS", 0.05)
    await builtin_host.permission_store.set_mode("browser", "allow")
    asker = Asker("once")
    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})
    assert builtin_host.provider.ended == []
    await asyncio.sleep(0.3)

    # No call came, and none had to come by for the agreement to end.
    assert builtin_host.provider.ended == ["agreement-1"] and grant.cleared == {}
    # The call that comes now opens nothing on the strength of it: the user is asked again.
    await _call(builtin_host, grant, "browser_navigate_page", {"url": "https://example.com"})
    assert [ask.category for _cid, ask in asker.asked] == ["browser_reopen", "browser_reopen"]


async def test_a_ruling_that_was_taken_or_replaced_is_not_dropped_again_when_its_time_is_up(builtin_host, monkeypatch):
    # The rulings' time runs out when the test says so, not when the event loop gets round to it.
    loop = asyncio.get_running_loop()
    schedule = loop.call_later
    timers: list[tuple[asyncio.TimerHandle, Any, tuple[Any, ...]]] = []

    def held(delay: float, callback: Any, *args: Any, **kwargs: Any) -> asyncio.TimerHandle:
        if callback == builtin_host.gateway._drop_cleared:
            timers.append((schedule(3600, callback, *args), callback, args))
            return timers[-1][0]
        return schedule(delay, callback, *args, **kwargs)

    def run_out(index: int) -> None:
        """A ruling's time is up: what was set for then runs, as the event loop would run it, unless it was cancelled."""
        handle, callback, args = timers[index]
        if not handle.cancelled():
            handle.cancel()
            callback(*args)

    monkeypatch.setattr(loop, "call_later", held)
    await builtin_host.permission_store.set_mode("browser", "allow")
    builtin_host.permissions.set_asker(Asker("once"))
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True
    arguments = {"url": "https://example.com"}

    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", arguments)
    # Ruled on again for the same call: the earlier ruling is over, and its time running out later ends nothing more.
    await builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", arguments)
    run_out(0)
    assert builtin_host.provider.ended == ["agreement-1"] and len(grant.cleared) == 1

    result = await _call(builtin_host, grant, "browser_navigate_page", arguments)
    run_out(1)

    # Taken by its call: the agreement ended with the call, once.
    assert len(timers) == 2
    assert result.get("isError") is not True and builtin_host.provider.reopened == ["agreement-2"]
    assert builtin_host.provider.ended == ["agreement-1", "agreement-2"] and grant.cleared == {}


async def test_a_token_taken_back_while_the_user_is_asked_leaves_nothing_waiting(builtin_host):
    await builtin_host.permission_store.set_mode("browser", "allow")
    asked = asyncio.Event()
    answer = asyncio.Event()

    async def asker(commission_id: str, ask: Any) -> str:
        asked.set()
        await answer.wait()
        return "once"

    builtin_host.permissions.set_asker(asker)
    commission = await _commission(builtin_host)
    grant = _grant(builtin_host, commission, images=True)
    builtin_host.provider.closed_by_user = True

    clearing = asyncio.ensure_future(
        builtin_host.gateway.clear_call(commission.id, "browser_navigate_page", {"url": "https://example.com"})
    )
    await asyncio.wait_for(asked.wait(), 5)
    builtin_host.gateway.revoke(commission.id)
    answer.set()
    await asyncio.wait_for(clearing, 5)

    assert grant.cleared == {} and builtin_host.provider.ended == ["agreement-1"]


async def test_headless_browser_track_has_independent_permissions_lease_and_upload_gate(
    server: FakePluginServer, tmp_path: Any
) -> None:
    builtins = Builtins()
    builtins.definitions["headless_navigate_page"] = (
        BUILTIN_GROUP_HEADLESS_BROWSER,
        {**NAVIGATE, "name": "headless_navigate_page"},
        False,
    )
    builtins.definitions["headless_upload_file"] = (
        BUILTIN_GROUP_HEADLESS_BROWSER,
        {
            "name": "headless_upload_file",
            "description": "Upload a local file to a file input.",
            "parameters": {"type": "object", "properties": {"uid": {"type": "string"}, "filePath": {"type": "string"}}},
        },
        False,
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM(), builtins=builtins)
    try:
        asker = Asker("always")
        host.permissions.set_asker(asker)
        # Everyday window is marked open/closed-by-user to prove headless never consults everyday reuse/reopen.
        builtins.open_for_reuse = True
        builtins.closed_by_user = True
        await host.permission_store.set_mode("headless_browser", "auto")
        await host.permission_store.set_mode("browser", "auto")

        # 1. Headless on "auto" still asks user (never silently reuses everyday window!)
        c1 = await _commission(host, title="headless check")
        g1 = _grant(host, c1, images=True)
        res_h = await _call(host, g1, "headless_navigate_page", {"url": "http://localhost:5173"})
        assert res_h.get("isError") is not True
        assert [ask.category for _cid, ask in asker.asked] == ["headless_browser"]
        assert await host.permission_store.mode("headless_browser") == "allow"
        assert await host.permission_store.mode("browser") == "first_ask" or await host.permission_store.mode("browser") == "auto"

        # 2. Everyday browser stays gated even after headless_browser became "always" allow.
        asker.asked.clear()
        asker.choice = "deny"
        c2 = await _commission(host, title="everyday browser")
        g2 = _grant(host, c2, images=True)
        res_b = await _call(host, g2, "browser_navigate_page", {"url": "https://example.com"})
        assert res_b["isError"] is True
        assert [ask.category for _cid, ask in asker.asked] == ["browser"]

        # 3. headless_upload_file still enforces outside_read before running.
        outside = tmp_path / "secret.txt"
        outside.write_text("hi", encoding="utf-8")
        asker.asked.clear()
        c3 = await _commission(host, title="headless upload")
        g3 = _grant(host, c3, images=True)
        denied_upload = await _call(host, g3, "headless_upload_file", {"uid": "1_1", "filePath": str(outside)})
        assert denied_upload["isError"] is True
        assert [ask.category for _cid, ask in asker.asked] == ["outside_read"]
    finally:
        await host.shutdown()
