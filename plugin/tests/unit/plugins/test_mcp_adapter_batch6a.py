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

"""Unit tests for MCP adapter initialize.instructions capture and connecting short wait."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from plugin.plugins.mcp_adapter import MCPAdapterPlugin, MCPClient, MCPServerConfig, MCPTool, Ok


def test_mcp_client_captures_and_bounds_initialize_instructions():
    client = MCPClient(MCPServerConfig(name="docs", transport="stdio", command="echo"))
    client._capture_initialize_instructions({"result": {"instructions": "  Always pass project_id.  "}})
    assert client.server_instructions == "Always pass project_id."

    # Oversized instructions are bounded cleanly.
    long_text = "x" * 5000
    client._capture_initialize_instructions({"result": {"instructions": long_text}})
    assert len(client.server_instructions) == MCPClient._MAX_SERVER_INSTRUCTIONS_CHARS

    # Missing or blank instructions clear the field.
    client._capture_initialize_instructions({"result": {"instructions": "   "}})
    assert client.server_instructions == ""


@pytest.mark.asyncio
async def test_mcp_adapter_wait_if_connecting_and_list_tools_exposes_instructions():
    plugin = object.__new__(MCPAdapterPlugin)
    plugin._clients = {}
    plugin._connect_tasks = {}
    plugin._reconnect_tasks = {}

    class _FakeClient:
        connected = True
        server_instructions = "Use ISO dates for queries."
        tools = [MCPTool(name="search", description="Search docs", input_schema={"type": "object"}, server_name="docs")]

        async def call_tool(self, tool_name, arguments, timeout=60.0):
            return {"result": {"content": [{"type": "text", "text": f"ok:{tool_name}"}]}}

    async def _finish_connect():
        await asyncio.sleep(0.05)
        plugin._clients["docs"] = _FakeClient()

    plugin._connect_tasks["docs"] = asyncio.create_task(_finish_connect())

    async def _dump():
        return {"mcp_adapter": {"tool_timeout": 10}}

    plugin.config = SimpleNamespace(dump=_dump)
    plugin._coerce_timeout = lambda val, default: float(val or default)
    plugin._build_mcp_tool_payload = lambda *, result, server_name, tool_name: {
        "server": server_name,
        "tool": tool_name,
        "result": result,
    }

    res = await MCPAdapterPlugin.call_tool(plugin, "docs", "search", {"q": "hello"})
    assert isinstance(res, Ok)
    assert res.value["tool"] == "search"

    listed = await MCPAdapterPlugin.list_tools(plugin)
    assert isinstance(listed, Ok)
    assert listed.value["server_instructions"] == {"docs": "Use ISO dates for queries."}


@pytest.mark.asyncio
async def test_mcp_client_reinitialize_http_session_updates_and_clears_instructions():
    client = MCPClient(MCPServerConfig(name="docs", transport="http", url="http://127.0.0.1:9999/mcp"))
    client.server_instructions = "Old instructions A"

    responses = [
        {"result": {"instructions": "New instructions B"}},
        {"result": {}},
    ]

    class _FakeResp:
        def __init__(self, payload):
            self.status = 200
            self.headers = {"mcp-session-id": "sid-2"}
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def text(self):
            return ""

    class _FakeSession:
        def post(self, _url, *, json, headers, timeout):
            if json.get("method") == "initialize":
                return _FakeResp(responses.pop(0))
            return _FakeResp({})

    async def _read_payload(resp, expected_id=None):
        return resp._payload

    client._read_http_response_payload = _read_payload  # type: ignore[method-assign]

    await client._reinitialize_http_session(_FakeSession(), timeout=5.0)
    assert client.server_instructions == "New instructions B"

    await client._reinitialize_http_session(_FakeSession(), timeout=5.0)
    assert client.server_instructions == ""

