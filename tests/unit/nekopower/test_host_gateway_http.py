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

"""The capability gateway over its real listener, and a task agent using it.

These tests open a loopback socket, so they run in the serial shard.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any
from unittest.mock import create_autospec

import httpx2 as httpx
import pytest

from config.prompts import prompts_nekopower as texts
from config.prompts.prompts_nekopower_builtin import BROWSER_TOOL_NAMES, BROWSER_TOOLS, BUILTIN_GROUP_GUIDANCE
from nekopower.host.capabilities import (
    BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_KEYBOARD_MOUSE,
    BuiltinImage,
    BuiltinOutcome,
    builtin_tool,
)
from nekopower.runtime.loop.messages import ImageContent
from nekopower.runtime.tools.gateway import GatewayClient, GatewayError, GatewayResult
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    scripted_runtime,
    wait_status,
    wait_until,
)
from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish as plugin_finish, plugin

pytestmark = pytest.mark.integration_serial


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
        return plugin_finish({"reply": f"sunny in {args.get('city')}"})

    server.add_plugin(
        plugin(
            "weather",
            "Weather lookups",
            [
                entry(
                    "today",
                    "Today's weather for a city",
                    input_schema={"type": "object", "properties": {"city": {"type": "string"}}},
                    llm_result_fields=["reply"],
                )
            ],
        ),
        today=handler or today,
    )


async def _working_commission(host: Any) -> Any:
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="trip", dispatch_text="plan the trip", user_text="plan my trip", source="dispatch", route="task_agent"
    )
    await host.ledger.transition(commission.id, "working")
    return commission


async def _post(url: str, token: str | None, body: Any, **headers: str) -> httpx.Response:
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(proxy=None, trust_env=False, timeout=10) as client:
        if isinstance(body, (bytes, str)):
            return await client.post(url, content=body, headers=headers)
        return await client.post(url, json=body, headers=headers)


# ---------------------------------------------------------------------------
# The listener
# ---------------------------------------------------------------------------


async def test_listener_starts_on_first_use_on_the_loopback_address(server, hosts, tmp_path):
    host = make_host(tmp_path, server)
    hosts.append(host)
    assert not host.gateway.started

    url = await host.gateway.start()

    assert url.startswith("http://127.0.0.1:") and url.endswith("/mcp")
    assert await host.gateway.start() == url
    # The port it picked, for whoever has to know it (the browser is kept away from it).
    assert host.gateway.port == int(url.split(":")[2].split("/")[0])
    await host.gateway.stop()
    assert not host.gateway.started
    with pytest.raises(httpx.HTTPError):
        await _post(url, "x", {"jsonrpc": "2.0", "id": 1, "method": "ping"})


async def test_requests_without_a_known_token_are_refused(server, hosts, tmp_path):
    host = make_host(tmp_path, server)
    hosts.append(host)
    url = await host.gateway.start()
    token = host.gateway.issue((await _working_commission(host)).id)
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    assert (await _post(url, None, ping)).status_code == 401
    assert (await _post(url, "not-the-token", ping)).status_code == 401
    assert (await _post(url, token, ping)).json() == {"jsonrpc": "2.0", "id": 1, "result": {}}


async def test_only_post_to_the_mcp_path_from_this_machine(server, hosts, tmp_path):
    host = make_host(tmp_path, server)
    hosts.append(host)
    url = await host.gateway.start()
    token = host.gateway.issue((await _working_commission(host)).id)
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx.AsyncClient(proxy=None, trust_env=False, timeout=10) as client:
        get = await client.get(url, headers=headers)
        elsewhere = await client.post(url.replace("/mcp", "/other"), json=ping, headers=headers)
    foreign = await _post(url, token, ping, Origin="https://evil.example")
    local = await _post(url, token, ping, Origin="http://127.0.0.1:5173")
    garbage = await _post(url, token, b"{not json")
    notification = await _post(url, token, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    assert (get.status_code, get.headers["allow"]) == (405, "POST")
    assert elsewhere.status_code == 404
    # A web page cannot drive the gateway, even if it got hold of a token.
    assert foreign.status_code == 403
    assert local.status_code == 200
    assert garbage.status_code == 400 and garbage.json()["error"]["code"] == -32700
    assert (notification.status_code, notification.content) == (202, b"")


async def test_runtime_client_lists_and_calls_tools(server, hosts, tmp_path):
    _weather(server)
    host = make_host(tmp_path, server)
    hosts.append(host)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, candidate_plugin_ids=["weather"]))

    definitions = await client.connect()
    result = await client.call("plugin__weather__today", {"city": "Lyon"})

    assert [definition["name"] for definition in definitions] == ["capability_search", "capability_call"]
    assert [item["name"] for item in await host.gateway.candidate_definitions(commission.id)] == [
        "plugin__weather__today"
    ]
    assert (result.text, result.images, result.is_error) == ("sunny in Lyon", (), False)
    assert server.run_requests[0]["task_id"] == commission.id
    assert server.run_requests[0]["args"]["_ctx"]["latest_user_request"] == "plan my trip"


class Desk:
    """A provider of two built-in tools: one that hands a screenshot back, one that answers in text."""

    COMPUTER = {
        "name": "computer",
        "description": "Operate the desktop, one action per call.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"]},
    }
    SNAPSHOT = {
        "name": "browser_take_snapshot",
        "description": "Read the page as text.",
        "parameters": {"type": "object", "properties": {}},
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.released_groups: list[tuple[str, str]] = []
        # Called at the start of every call; what it returns is kept in ``observed``.
        self.observe: Any = None
        self.observed: list[Any] = []

    def available(self) -> list[Any]:
        return [
            builtin_tool(BUILTIN_GROUP_KEYBOARD_MOUSE, self.COMPUTER, needs_images=True),
            builtin_tool(BUILTIN_GROUP_BROWSER, self.SNAPSHOT),
        ]

    async def run(self, capability: Any, *, commission_id: str, arguments: dict[str, Any], still_allowed=None) -> BuiltinOutcome:
        if still_allowed is not None and not still_allowed():
            return BuiltinOutcome(False, "permission denied")
        self.calls.append((capability.tool_name, commission_id, dict(arguments)))
        if self.observe is not None:
            self.observed.append(self.observe())
        if capability.tool_name == "computer":
            return BuiltinOutcome(True, f"did {arguments.get('action')}", images=(BuiltinImage("QUJD", "image/jpeg"),))
        return BuiltinOutcome(True, "heading: Opening hours")

    async def released(self, group: str, commission_id: str) -> None:
        self.released_groups.append((group, commission_id))


async def _allow_once(commission_id: str, ask: Any) -> str:
    return "once"


@pytest.mark.parametrize("sees_pictures", [True, False])
async def test_runtime_client_gets_the_pictures_of_a_builtin_tool_only_if_its_model_sees_them(
    server, hosts, tmp_path, sees_pictures
):
    host = make_host(tmp_path, server, builtins=Desk())
    hosts.append(host)
    host.permissions.set_asker(_allow_once)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, supports_images=sees_pictures))

    definitions = await client.connect()
    names = [definition["name"] for definition in definitions]
    click = {"name": "computer", "arguments": {"action": "click"}}

    # Neither group's tools are listed: they are loaded and called through these two.
    assert names == ["capability_search", "capability_call"]
    told = definitions[0]["description"].splitlines()
    groups = [line[2:].split(":")[0] for line in told if line.startswith("- ")]
    # The argument takes any name: a group that is switched on later is loaded with this definition too.
    assert "enum" not in definitions[0]["inputSchema"]["properties"]["group"]
    loaded = await client.call("capability_search", {"group": "desktop"})
    if sees_pictures:
        assert groups == ["browser", "desktop"]
        assert not loaded.is_error and _guidance("keyboard_mouse") in loaded.text
        # The model has read that and answers with a call.
        client.next_reply()
        result = await client.call("capability_call", click)
        # The picture arrives as the runtime hands it to its model.
        assert result == GatewayResult("did click", (ImageContent(data="QUJD", mime_type="image/jpeg"),), False)
    else:
        assert groups == ["browser"]
        assert loaded.is_error and loaded.text.startswith("The desktop tools work from pictures")
        result = await client.call("capability_call", click)
        assert result.is_error and result.text.startswith("computer works from pictures")
        assert result.images == ()


class ShippedBrowser:
    """The browser tools as they are shipped; every call answers with the page it was given."""

    def __init__(self, page: str) -> None:
        self.page = page
        # Set to what a call is to fail with.
        self.error: str | None = None

    def available(self) -> list[Any]:
        return [builtin_tool(BUILTIN_GROUP_BROWSER, definition) for definition in BROWSER_TOOLS]

    async def run(self, capability: Any, *, commission_id: str, arguments: dict[str, Any], still_allowed=None) -> BuiltinOutcome:
        if still_allowed is not None and not still_allowed():
            return BuiltinOutcome(False, "permission denied")
        if self.error is not None:
            return BuiltinOutcome(False, self.error)
        return BuiltinOutcome(True, self.page)

    async def released(self, group: str, commission_id: str) -> None:
        return None


async def test_the_tools_handed_over_with_a_long_first_page_are_whole_after_the_runtime_cut_old_results(
    server, hosts, tmp_path
):
    from nekopower.runtime.context import ContextPolicy, Row, kind_of, prune_rows
    from nekopower.runtime.loop.messages import AssistantMessage, TextContent, ToolCall, ToolResultMessage, UserMessage
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.tools.gateway import build_gateway_tools
    from utils.tokenize import count_tokens

    # A page snapshot longer than the gateway lets a result be.
    page = "PAGE-START " + " ".join(f'uid=1_{n} link "item {n}"' for n in range(1500))
    host = make_host(tmp_path, server, builtins=ShippedBrowser(page))
    hosts.append(host)
    host.permissions.set_asker(_allow_once)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, supports_images=True))
    tools = {tool.name: tool for tool in build_gateway_tools(client, await client.connect())}
    opened = {"name": "browser_navigate_page", "arguments": {"url": "https://example.com"}}

    # The call the line about the browser names, made the way the runtime's own tool makes it.
    outcome = await tools["capability_call"].execute("call-1", opened)

    # It comes back as two blocks: the group, and what the call returned.
    group = (await client.call("capability_search", {"group": "browser"})).text
    handed_over, returned = outcome.content
    assert handed_over == TextContent(text=f"{group}\n\nThis first call returned:\n")
    assert returned.text.startswith("PAGE-START")
    # Together they are far over what the runtime leaves of an old result,
    # the group by itself is under it.
    model = ModelConfig(model="any", api_key="key")
    policy = ContextPolicy(window=model.context_window, max_output=model.max_output_tokens)
    assert count_tokens(handed_over.text) < policy.prune_threshold_tokens < count_tokens(returned.text)

    # The conversation has gone on, and old results are cut down.
    messages = [
        UserMessage(content="open the page"),
        AssistantMessage(content=[ToolCall(id="call-1", name="capability_call", arguments=opened)]),
        ToolResultMessage(tool_call_id="call-1", tool_name="capability_call", content=outcome.content),
        AssistantMessage(content=[TextContent(text="The page is open.")]),
    ]
    rows = [Row(f"e{index}", kind_of(message), message) for index, message in enumerate(messages)]
    pruned = prune_rows(rows, policy, include_latest=False)

    assert pruned is not None
    kept, cut = pruned[2].message.content
    # How the group is used and every definition are there to the letter;
    # only the page lost its middle.
    assert kept == handed_over
    definitions = kept.text.split("\n\n")[2]
    assert [json.loads(line)["name"] for line in definitions.splitlines()] == list(BROWSER_TOOL_NAMES)
    assert BUILTIN_GROUP_GUIDANCE["browser"] in kept.text
    assert cut.text.startswith("PAGE-START") and texts.PRUNED_MIDDLE_MARKER in cut.text
    assert count_tokens(cut.text) <= policy.prune_threshold_tokens


@pytest.mark.parametrize("links", [3, 1500])
async def test_the_tools_handed_over_with_a_first_page_arrive_whole_in_the_smallest_window_there_is(
    server, hosts, tmp_path, links
):
    from nekopower.runtime.context import ContextManager, ContextPolicy
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.tools.base import SpillStore
    from nekopower.runtime.tools.gateway import build_gateway_tools
    from utils.tokenize import count_tokens

    async def no_summary(messages: Any, max_tokens: int) -> Any:
        raise AssertionError("nothing is summarized here")

    # A page of a few links, and one longer than the gateway lets a result be.
    page = "PAGE-START " + " ".join(f'uid=1_{n} link "item {n}"' for n in range(links))
    host = make_host(tmp_path, server, builtins=ShippedBrowser(page))
    hosts.append(host)
    host.permissions.set_asker(_allow_once)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, supports_images=True))
    tools = {tool.name: tool for tool in build_gateway_tools(client, await client.connect())}
    opened = {"name": "browser_navigate_page", "arguments": {"url": "https://example.com"}}
    # The smallest window a model may have, and the least it may be given
    # to answer in: one result is capped at a quarter of the window, and
    # the browser tools alone are over that.
    model = ModelConfig(model="any", api_key="key", context_window=4_000, max_output_tokens=256)
    policy = ContextPolicy(window=model.context_window, max_output=model.max_output_tokens)
    saved_to = tmp_path / "saved-results"
    manager = ContextManager(
        policy=policy, spill=SpillStore(saved_to), summarize=no_summary, new_entry_id=lambda: "entry"
    )

    # The first call of the group, made by the runtime's own tool, and its
    # result capped the way a session caps every result.
    outcome = await tools["capability_call"].execute("call-1", opened)
    capped = await manager.cap_tool_result("capability_call", "call-1", outcome)

    handed_over, returned = outcome.content
    assert policy.result_cap < count_tokens(handed_over.text) <= policy.prune_threshold_tokens
    kept, page_kept = capped.content
    # The tools and how they are used are there to the letter.
    assert kept == handed_over
    definitions = kept.text.split("\n\n")[2]
    assert [json.loads(line)["name"] for line in definitions.splitlines()] == list(BROWSER_TOOL_NAMES)
    assert BUILTIN_GROUP_GUIDANCE["browser"] in kept.text
    if links == 3:
        # A short page is whole behind them, and nothing was saved.
        assert page_kept == returned
        assert not saved_to.exists() or not list(saved_to.iterdir())
    else:
        # A long one keeps its head and tail in what the tools left of the
        # cap, and is saved whole.
        assert page_kept.text.startswith("PAGE-START") and texts.SPILL_GAP in page_kept.text
        assert count_tokens(page_kept.text) < policy.result_cap
        (saved,) = saved_to.iterdir()
        assert saved.read_text(encoding="utf-8") == returned.text


async def test_a_first_call_that_fails_with_a_long_error_brings_no_group_and_the_next_one_brings_it_whole(
    server, hosts, tmp_path
):
    from nekopower.runtime.tools.base import ToolError
    from nekopower.runtime.tools.gateway import build_gateway_tools
    from utils.tokenize import count_tokens

    browser = ShippedBrowser("PAGE-START the page")
    # An error that quotes what it was given, as long as that was: far more
    # than the runtime leaves of an old result.
    browser.error = "This address cannot be opened: https://example.com/" + "/".join(f"part{n}" for n in range(1500))
    assert count_tokens(browser.error) > 2_048
    host = make_host(tmp_path, server, builtins=browser)
    hosts.append(host)
    host.permissions.set_asker(_allow_once)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    token = host.gateway.issue(commission.id, supports_images=True)
    client = GatewayClient(url, token)
    tools = {tool.name: tool for tool in build_gateway_tools(client, await client.connect())}
    opened = {"name": "browser_navigate_page", "arguments": {"url": "https://example.com"}}

    with pytest.raises(ToolError) as failed:
        await tools["capability_call"].execute("call-1", opened)

    # The error and nothing else. The runtime keeps an error as one text:
    # with the group in front of it, the group would be cut along with it.
    assert str(failed.value).startswith("This address cannot be opened:")
    assert "tools follow" not in str(failed.value)
    assert BUILTIN_GROUP_GUIDANCE["browser"] not in str(failed.value)
    assert host.gateway._grant(token).loaded_groups == set()

    # The call that goes well brings the group, as a block of its own.
    browser.error = None
    outcome = await tools["capability_call"].execute("call-2", opened)

    handed_over, returned = outcome.content
    assert handed_over.text.startswith("The browser tools follow, one definition per line.")
    assert BUILTIN_GROUP_GUIDANCE["browser"] in handed_over.text
    assert returned.text == "PAGE-START the page"
    assert host.gateway._grant(token).loaded_groups == {"browser"}


async def test_revoked_token_stops_working(server, hosts, tmp_path):
    _weather(server)
    host = make_host(tmp_path, server)
    hosts.append(host)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, candidate_plugin_ids=["weather"]))
    await client.connect()

    host.gateway.revoke(commission.id)

    with pytest.raises(GatewayError, match="401"):
        await client.call("plugin__weather__today", {"city": "Lyon"})
    assert server.calls == []


async def test_revoking_a_registered_desktop_call_stops_its_worker_and_releases_its_keys(server, hosts, tmp_path):
    from nekopower.builtin.desktop import Desktop, DesktopStopped
    from nekopower.builtin.devices import DesktopDeviceProvider
    from nekopower.builtin.provider import BuiltinToolProvider

    driver = create_autospec(Desktop, instance=True)
    started = asyncio.Event()
    stopped = threading.Event()
    loop = asyncio.get_running_loop()

    def screenshot(action, arguments, cancelled):
        assert action == "screenshot"
        loop.call_soon_threadsafe(started.set)
        assert cancelled.wait(timeout=10)
        stopped.set()
        raise DesktopStopped()

    driver.act.side_effect = screenshot
    registration = create_autospec(DesktopDeviceProvider, instance=True)
    registration.tools.return_value = DesktopDeviceProvider().tools()
    registration.open_driver.return_value = driver
    devices = BuiltinToolProvider(state=lambda group: (True, ""), desktop_provider=registration)
    host = make_host(tmp_path, server, builtins=devices)
    hosts.append(host)
    host.permissions.set_asker(_allow_once)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, supports_images=True))
    await client.connect()
    registration.open_driver.assert_not_called()
    calling = asyncio.create_task(client.call("capability_call", {"name": "computer", "arguments": {"action": "screenshot"}}))
    try:
        await asyncio.wait_for(started.wait(), 10)
        registration.open_driver.assert_called_once_with()
        host.gateway.revoke(commission.id)
        with pytest.raises(GatewayError, match="499"):
            await calling
        assert stopped.is_set()
        assert host.leases.release(commission.id) == [BUILTIN_GROUP_KEYBOARD_MOUSE]
        await host.leases.settle()
        driver.release_held.assert_called_once_with()
    finally:
        calling.cancel()
        await asyncio.gather(calling, return_exceptions=True)


async def test_dropping_a_call_cancels_the_plugin_run(server, hosts, tmp_path):
    started = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.Event().wait()
        return plugin_finish({"reply": "never"})

    _weather(server, slow)
    host = make_host(tmp_path, server)
    hosts.append(host)
    url = await host.gateway.start()
    commission = await _working_commission(host)
    client = GatewayClient(url, host.gateway.issue(commission.id, candidate_plugin_ids=["weather"]))
    await client.connect()

    calling = asyncio.ensure_future(client.call("plugin__weather__today", {"city": "Lyon"}))
    await asyncio.wait_for(started.wait(), 10)
    (run,) = server.runs()
    calling.cancel()
    await asyncio.gather(calling, return_exceptions=True)

    # The task agent gave up on the call; the run is cancelled on the plugin server.
    await wait_until(lambda: server.cancelled == [("weather", run.run_id)], what="the run being cancelled")


# ---------------------------------------------------------------------------
# A task agent using the gateway
# ---------------------------------------------------------------------------


def _task_agent_host(hosts: list[Any], tmp_path: Any, server: FakePluginServer, llm: ScriptedLLM, **kwargs: Any) -> Any:
    host = make_host(
        tmp_path,
        server,
        task_agent_model=fake_model,
        # The fine selection hands the task to a task agent.
        decision_llm=FakeDecisionLLM(fine=[{"route": "task_agent", "reason": "several steps"}]),
        runtime_factory=scripted_runtime(lambda spec: llm),
        **kwargs,
    )
    hosts.append(host)
    return host


async def test_task_agent_calls_a_plugin_entry_through_the_gateway(server, hosts, tmp_path):
    _weather(server)
    server.add_plugin(plugin("lamp", "Controls the desk lamp", [entry("switch", "Turn the lamp on or off")]))
    llm = ScriptedLLM(
        [
            [
                call("capability_call", {"name": "plugin__weather__today", "arguments": {"city": "Lyon"}}),
                finish("tool_calls"),
            ],
            [call("report", {"status": "ready", "summary": "Lyon is sunny; pack light"}, "c2"), finish("tool_calls")],
        ]
    )
    host = _task_agent_host(hosts, tmp_path, server, llm)
    assert not host.gateway.started

    receipt = await host.dispatch(
        "check the weather in Lyon and write packing advice", lanlan_name="Lan", user_text="what should I pack for Lyon", lang="en"
    )

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.route == "task_agent"
    assert host.gateway.started
    # The gateway's two tools are offered next to the built-in ones, and no entry by
    # its own name: the tools of a session are the same whatever was picked for a commission.
    offered = [tool["function"]["name"] for tool in llm.overrides[0]["tools"]]
    assert {"capability_search", "capability_call", "read", "report"} <= set(offered)
    assert not any(name.startswith(("plugin__", "mcp__")) for name in offered)
    assert "capability_call" in llm.requests[0][0]["content"]
    # What was picked for the commission is told in the message that opens it:
    # each entry with its name, what it does and its arguments.
    opening = llm.requests[0][-1]["content"]
    picked = [json.loads(line) for line in opening.splitlines() if line.startswith("{")]
    assert {item["name"] for item in picked} == {"plugin__weather__today", "plugin__lamp__switch"}
    assert all(set(item) == {"name", "description", "inputSchema"} for item in picked)
    assert "Call one with capability_call" in opening
    # The call reached the plugin as a normal run under this commission.
    (request,) = server.run_requests
    assert (request["task_id"], request["plugin_id"], request["entry_id"]) == (receipt.commission_id, "weather", "today")
    assert request["args"]["_ctx"]["latest_user_request"] == "what should I pack for Lyon"
    assert llm.requests[1][-1]["content"] == "sunny in Lyon"
    # The entry's result went to the task agent only; she gets the task agent's report.
    reports = [item for item in await host.ledger.outbox_pending() if item.kind == "task_result"]
    assert [report.payload["summary"] for report in reports] == ["Lyon is sunny; pack light"]
    assert reports[0].payload["channel"] == "task_agent"
    # The token died with the commission.
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")
    assert host.gateway._by_commission == {}


async def test_stopping_the_commission_cancels_the_run_its_task_agent_started(server, hosts, tmp_path):
    started = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.Event().wait()
        return plugin_finish({"reply": "never"})

    _weather(server, slow)
    llm = ScriptedLLM(
        [
            [
                call("capability_call", {"name": "plugin__weather__today", "arguments": {"city": "Lyon"}}),
                finish("tool_calls"),
            ]
        ]
    )
    host = _task_agent_host(hosts, tmp_path, server, llm)
    receipt = await host.dispatch("check the weather in Lyon and write packing advice", lanlan_name="Lan", lang="en")
    await asyncio.wait_for(started.wait(), 15)
    (run,) = server.runs()

    await host.abort(receipt.commission_id)

    assert (await host.ledger.get(receipt.commission_id)).status == "cancelled"
    assert server.cancelled == [("weather", run.run_id)]
    await wait_until(lambda: host.task_agents.running == [], what="the session being closed")


async def test_mcp_tool_asks_the_user_through_the_commission(server, hosts, tmp_path):
    async def search(args: dict[str, Any]) -> dict[str, Any]:
        return plugin_finish({"summary": "3 notes about Lyon"})

    server.add_plugin(
        plugin(
            "mcp_adapter",
            "MCP Adapter",
            [entry("mcp_notes_search", "Search the notes", name="[notes] search", llm_result_fields=["summary"])],
        ),
        mcp_notes_search=search,
    )
    llm = ScriptedLLM(
        [
            [call("capability_call", {"name": "mcp__notes__search"}), finish("tool_calls")],
            [call("report", {"status": "ready", "summary": "found 3 notes"}, "c2"), finish("tool_calls")],
        ]
    )
    host = _task_agent_host(hosts, tmp_path, server, llm)

    receipt = await host.dispatch("look through my notes about Lyon and summarise them", lanlan_name="Lan", lang="en")

    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    assert (question["kind"], question["category"], question["key"]) == ("permission", "mcp_server", "notes")
    assert server.calls == []

    answered = await host.dispatch("yes, always", lanlan_name="Lan", lang="en")

    # Typed, "always" allows this call: the setting stays as it is, and she is told the buttons do more.
    assert (answered.kind, answered.narrowed) == ("answered", True)
    await wait_status(host, receipt.commission_id, "done")
    assert llm.requests[1][-1]["content"] == "3 notes about Lyon"
    assert await host.permission_store.mode("mcp_server", "notes") == "first_ask"


# ---------------------------------------------------------------------------
# A task agent using the built-in tools
# ---------------------------------------------------------------------------


def _guidance(group: str) -> str:
    """How a group of built-in tools is used, as it is handed over when the group is loaded."""
    return BUILTIN_GROUP_GUIDANCE[group]


def _offered(llm: ScriptedLLM) -> dict[str, dict[str, Any]]:
    """The tools the model was offered with its first request, by name."""
    return {tool["function"]["name"]: tool["function"] for tool in llm.overrides[0]["tools"]}


def _tool_result(request: list[dict[str, Any]], call_id: str) -> str:
    """The text of one tool result in a model request."""
    content = next(message for message in request if message.get("tool_call_id") == call_id)["content"]
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if part.get("type") == "text")


def _pictures(request: list[dict[str, Any]]) -> list[str]:
    """The pictures one model request carries, as their data URLs."""
    return [
        part["image_url"]["url"]
        for message in request
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if part.get("type") == "image_url"
    ]


async def test_task_agent_works_the_desktop_step_by_step_and_lets_go_of_it_when_its_run_is_over(
    server, hosts, tmp_path, monkeypatch
):
    import config.nekopower_settings as settings

    # One screenshot stays in the conversation, so the second step shows the first one going.
    monkeypatch.setattr(settings, "TASK_AGENT_SCREENSHOTS_KEPT", 1)
    llm = ScriptedLLM(
        [
            [call("capability_search", {"group": "desktop"}), finish("tool_calls")],
            [
                call("capability_call", {"name": "computer", "arguments": {"action": "screenshot"}}, "c2"),
                finish("tool_calls"),
            ],
            [
                call("capability_call", {"name": "computer", "arguments": {"action": "click"}}, "c3"),
                finish("tool_calls"),
            ],
            [call("report", {"status": "ready", "summary": "pressed the button"}, "c4"), finish("tool_calls")],
        ]
    )
    desk = Desk()
    heard: list[tuple[str, str, str]] = []
    host = _task_agent_host(
        hosts, tmp_path, server, llm, builtins=desk, on_builtin_activity=lambda *event: heard.append(event)
    )
    desk.observe = host.leases.occupied

    receipt = await host.dispatch("press the big button on the screen", lanlan_name="Lan", lang="en")
    commission_id = receipt.commission_id

    # Loading the group asked nobody anything. Asked before the first step,
    # with nothing touched and nothing occupied yet.
    waiting = await wait_status(host, commission_id, "waiting_user")
    question = waiting.question()
    assert (question["kind"], question["category"], question["detail"]["tool"]) == (
        "permission",
        "keyboard_mouse",
        "computer",
    )
    assert desk.calls == [] and host.leases.occupied() == {} and heard == []

    assert (await host.dispatch("yes, go ahead", lanlan_name="Lan", lang="en")).kind == "answered"
    await wait_status(host, commission_id, "done")

    # Both steps ran for the commission with the desktop occupied by it, and
    # the second one without the user being asked again.
    assert desk.calls == [
        ("computer", commission_id, {"action": "screenshot"}),
        ("computer", commission_id, {"action": "click"}),
    ]
    assert desk.observed == [{"keyboard_mouse": commission_id}, {"keyboard_mouse": commission_id}]
    statuses = [event.payload["to"] for event in await host.ledger.events(commission_id) if event.type == "status"]
    assert statuses == ["working", "waiting_user", "working", "done"]
    # The model was offered neither group's tools, only the two they are
    # loaded and called through, and one line about each group.
    offered = _offered(llm)
    assert {"capability_search", "capability_call"} <= set(offered)
    assert "computer" not in offered and "browser_take_snapshot" not in offered
    assert "- browser:" in offered["capability_search"]["description"]
    assert "- desktop:" in offered["capability_search"]["description"]
    # How a group is used came with the group it loaded, and with that one
    # only: it is in no request's system prompt.
    system = llm.requests[0][0]["content"]
    assert _guidance("keyboard_mouse") not in system and _guidance("browser") not in system
    assert all(request[0]["content"] == system for request in llm.requests)
    loaded = _tool_result(llm.requests[1], "call-1")
    assert _guidance("keyboard_mouse") in loaded and '"name": "computer"' in loaded
    assert all(_guidance("browser") not in str(request) for request in llm.requests)
    # It saw each step's screenshot after the step's text, and only the newest one stayed.
    assert llm.requests[2][-2] == {"role": "tool", "tool_call_id": "c2", "content": "did screenshot"}
    assert _pictures(llm.requests[2]) == ["data:image/jpeg;base64,QUJD"]
    assert len(_pictures(llm.requests[3])) == 1
    earlier = next(message for message in llm.requests[3] if message.get("tool_call_id") == "c2")
    assert earlier["content"] == f"did screenshot{texts.IMAGE_OMITTED_PLACEHOLDER}"
    # With the run over the desktop is free, the provider was told, and the
    # next run has to be allowed again.
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")
    await host.leases.settle()
    assert host.leases.occupied() == {}
    assert heard == [("keyboard_mouse", "started", commission_id), ("keyboard_mouse", "ended", commission_id)]
    assert desk.released_groups == [("keyboard_mouse", commission_id)]
    assert host.permissions.run_grants(commission_id) == frozenset()


async def test_task_agent_whose_model_takes_no_pictures_gets_the_browser_but_not_the_desktop(
    server, hosts, tmp_path
):
    llm = ScriptedLLM(
        [
            [call("capability_search", {"group": "browser"}), finish("tool_calls")],
            [call("capability_call", {"name": "browser_take_snapshot", "arguments": {}}, "c2"), finish("tool_calls")],
            [call("report", {"status": "ready", "summary": "open nine to five"}, "c3"), finish("tool_calls")],
        ]
    )
    desk = Desk()
    host = _task_agent_host(hosts, tmp_path, server, llm, builtins=desk)
    # What an earlier task agent's refused screenshot left behind.
    await host.model_capabilities.note_images_refused(None, "fake-model")
    await host.permission_store.set_mode("browser", "allow")

    receipt = await host.dispatch("read the opening hours off the page", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "done")

    offered = _offered(llm)
    # It is told of the browser, and not of the group that works from
    # screenshots; nor has it the runtime's own picture tool.
    description = offered["capability_search"]["description"]
    assert "- browser:" in description and "- desktop:" not in description
    assert "enum" not in offered["capability_search"]["parameters"]["properties"]["group"]
    assert "read_image" not in offered
    system = llm.requests[0][0]["content"]
    assert _guidance("browser") not in system and _guidance("keyboard_mouse") not in system
    loaded = _tool_result(llm.requests[1], "call-1")
    assert _guidance("browser") in loaded and '"name": "browser_take_snapshot"' in loaded
    assert desk.calls == [("browser_take_snapshot", receipt.commission_id, {})]
    assert llm.requests[2][-1] == {"role": "tool", "tool_call_id": "c2", "content": "heading: Opening hours"}


async def test_task_agent_that_starts_with_the_first_call_of_a_group_gets_the_group_with_its_result(
    server, hosts, tmp_path
):
    llm = ScriptedLLM(
        [
            # The call the line about the desktop names, with nothing loaded before it.
            [
                call("capability_call", {"name": "computer", "arguments": {"action": "screenshot"}}),
                finish("tool_calls"),
            ],
            [
                call("capability_call", {"name": "computer", "arguments": {"action": "click"}}, "c2"),
                finish("tool_calls"),
            ],
            [call("report", {"status": "ready", "summary": "pressed the button"}, "c3"), finish("tool_calls")],
        ]
    )
    desk = Desk()
    host = _task_agent_host(hosts, tmp_path, server, llm, builtins=desk)
    await host.permission_store.set_mode("keyboard_mouse", "allow")

    receipt = await host.dispatch("press the big button on the screen", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "done")

    # No request went on loading: three requests, one a step. The first step
    # was carried out, and its answer brought the group, then what the step
    # returned, then its screenshot.
    assert len(llm.requests) == 3
    first = _tool_result(llm.requests[1], "call-1")
    assert first.startswith("The desktop tools follow, one definition per line.")
    assert _guidance("keyboard_mouse") in first and '"name": "computer"' in first
    assert first.endswith("This first call returned:\ndid screenshot")
    assert _pictures(llm.requests[1]) == ["data:image/jpeg;base64,QUJD"]
    # The next step came back as itself.
    assert _tool_result(llm.requests[2], "c2") == "did click"
    assert desk.calls == [
        ("computer", receipt.commission_id, {"action": "screenshot"}),
        ("computer", receipt.commission_id, {"action": "click"}),
    ]


async def test_task_agent_that_calls_a_tool_before_loading_its_group_is_handed_the_group_and_goes_on(
    server, hosts, tmp_path
):
    snapshot = {"name": "browser_take_snapshot", "arguments": {}}
    llm = ScriptedLLM(
        [
            # Straight to the tool, by a name it was never given a definition for.
            [call("capability_call", snapshot), finish("tool_calls")],
            [call("capability_call", snapshot, "c2"), finish("tool_calls")],
            [call("report", {"status": "ready", "summary": "open nine to five"}, "c3"), finish("tool_calls")],
        ]
    )
    desk = Desk()
    host = _task_agent_host(hosts, tmp_path, server, llm, builtins=desk)
    await host.permission_store.set_mode("browser", "allow")

    receipt = await host.dispatch("find the opening hours", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "done")
    assert "browser_take_snapshot" not in _offered(llm)

    # The first call did nothing and came back with the group: how it is
    # used and the definition the call was written without.
    refused = _tool_result(llm.requests[1], "call-1")
    assert "Nothing was done: browser_take_snapshot is one of the browser tools, which were not loaded yet." in refused
    assert _guidance("browser") in refused and '"name": "browser_take_snapshot"' in refused
    # The same call again went through, once.
    assert desk.calls == [("browser_take_snapshot", receipt.commission_id, {})]
    assert llm.requests[2][-1] == {"role": "tool", "tool_call_id": "c2", "content": "heading: Opening hours"}


async def test_task_agent_whose_reply_holds_two_calls_to_a_group_it_has_not_read_gets_neither_carried_out(
    server, hosts, tmp_path
):
    snapshot = {"name": "browser_take_snapshot", "arguments": {}}
    verbose = {"name": "browser_take_snapshot", "arguments": {"verbose": True}}
    llm = ScriptedLLM(
        [
            # Two calls in one reply, both written without the group.
            [
                call("capability_call", snapshot, "c1"),
                call("capability_call", verbose, "c2", index=1),
                finish("tool_calls"),
            ],
            # The second of them again, now that the group was read.
            [call("capability_call", verbose, "c3"), finish("tool_calls")],
            [call("report", {"status": "ready", "summary": "open nine to five"}, "c4"), finish("tool_calls")],
        ]
    )
    desk = Desk()
    host = _task_agent_host(hosts, tmp_path, server, llm, builtins=desk)
    await host.permission_store.set_mode("browser", "allow")

    receipt = await host.dispatch("find the opening hours", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "done")
    assert "browser_take_snapshot" not in _offered(llm)

    # The first came back with the group. The second was written before
    # that answer could be read: it was not carried out either, and was
    # told so in a line, without the group a second time.
    first, second = _tool_result(llm.requests[1], "c1"), _tool_result(llm.requests[1], "c2")
    assert "which were not loaded yet" in first and _guidance("browser") in first
    assert second.endswith(
        "Nothing was done: browser_take_snapshot is one of the browser tools, which reached you with an earlier "
        "result of this same turn, after this call was written. Read how they are used there, then call it again."
    )
    assert _guidance("browser") not in second
    # In the reply after, it went through.
    assert desk.calls == [("browser_take_snapshot", receipt.commission_id, {"verbose": True})]
    assert llm.requests[2][-1] == {"role": "tool", "tool_call_id": "c3", "content": "heading: Opening hours"}


async def test_a_session_opened_when_nothing_could_be_called_reaches_a_plugin_installed_since(server, hosts, tmp_path):
    llm = ScriptedLLM(
        [
            [call("report", {"status": "ready", "summary": "export added"}), finish("tool_calls")],
            [
                call("capability_call", {"name": "plugin__weather__today", "arguments": {"city": "Lyon"}}),
                finish("tool_calls"),
            ],
            [call("report", {"status": "ready", "summary": "weather column added"}, "c2"), finish("tool_calls")],
        ]
    )
    host = _task_agent_host(hosts, tmp_path, server, llm)
    await host.space.touch_project("Budget app")

    # No plugin, no built-in tool: nothing the gateway could serve.
    first = await host.dispatch("add a CSV export to the budget app", lanlan_name="Lan", lang="en")
    await wait_status(host, first.commission_id, "done")
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")
    await wait_until(lambda: host.task_agents._held_by == {}, what="the session being let go")
    offered = [tool["function"]["name"] for tool in llm.overrides[0]["tools"]]
    assert {"capability_search", "capability_call"} <= set(offered)

    _weather(server)
    host.registry.invalidate()
    second = await host.dispatch(
        "add a column with the weather in Lyon to the budget app", lanlan_name="Lan", lang="en"
    )

    done = await wait_status(host, second.commission_id, "done")
    # The same session, opened again with the tools it was told of the first time: the head
    # of its requests is what it was, and the plugin that came since is called through it.
    assert done.session_id == first.commission_id
    assert llm.overrides[1]["tools"] == llm.overrides[0]["tools"]
    assert llm.requests[1][0] == llm.requests[0][0]
    (request,) = server.run_requests
    assert (request["task_id"], request["plugin_id"], request["entry_id"]) == (second.commission_id, "weather", "today")
    assert llm.requests[2][-1]["content"] == "sunny in Lyon"
