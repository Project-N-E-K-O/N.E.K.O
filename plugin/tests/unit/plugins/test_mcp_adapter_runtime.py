from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest
import aiohttp

from plugin.plugins.mcp_adapter import (
    _CHAT_TOOL_UNREGISTER_TIMEOUT_S,
    MCPAdapterPlugin,
    MCPClient,
    MCPServerConfig,
    MCPTool,
)
from plugin.plugins.mcp_adapter.invoker import MCPPluginInvoker
from plugin.plugins.mcp_adapter.normalizer import MCPRequestNormalizer
from plugin.plugins.mcp_adapter.router import MCPRouteEngine
from plugin.plugins.mcp_adapter.serializer import MCPResponseSerializer
from plugin.sdk.adapter import Err, GatewayAction, GatewayError, GatewayRequest, Ok, RouteDecision, RouteMode
from plugin.sdk.adapter.gateway_models import ExternalRequest


class _Logger:
    def info(self, *args, **kwargs):
        return None

    def warning(self, *args, **kwargs):
        return None

    def error(self, *args, **kwargs):
        return None

    def debug(self, *args, **kwargs):
        return None

    def exception(self, *args, **kwargs):
        return None


class _Ctx:
    plugin_id = "mcp_adapter"
    metadata = {}
    bus = None

    def __init__(self) -> None:
        self.logger = _Logger()
        self.config_path = Path(tempfile.mkdtemp()) / "plugin.toml"
        self._effective_config = {
            "plugin": {"store": {"enabled": True}, "database": {"enabled": False}},
            "plugin_state": {"backend": "memory"},
        }

    async def trigger_plugin_event(self, **kwargs):
        return {"ok": True, "kwargs": kwargs}

    async def get_own_config(self, timeout: float = 5.0):
        return {"config": self._effective_config}

    async def update_own_config(self, updates, timeout: float = 10.0):
        merged = dict(self._effective_config)
        if "mcp_servers" in updates and isinstance(updates["mcp_servers"], dict):
            current_servers = dict(merged.get("mcp_servers", {}))
            for name, value in updates["mcp_servers"].items():
                if value == "__DELETE__":
                    current_servers.pop(name, None)
                else:
                    current_servers[name] = value
            merged["mcp_servers"] = current_servers
        self._effective_config = merged
        return {"config": merged}


class _AsyncLineStream:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if self._lines:
            return self._lines.pop(0)
        return b""


class _Response:
    def __init__(
        self,
        *,
        status: int,
        payload: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
        lines: list[bytes] | None = None,
    ) -> None:
        self.status = status
        self._payload = payload or {}
        self.headers = headers or {}
        self.content = _AsyncLineStream(lines or [])

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def json(self):
        return self._payload

    async def text(self):
        return str(self._payload)

    def release(self) -> None:
        return None


@pytest.mark.asyncio
async def test_mcp_normalizer_returns_result_and_preserves_plugin_target() -> None:
    normalizer = MCPRequestNormalizer()
    normalized = await normalizer.normalize(
        ExternalRequest(
            protocol="mcp",
            connection_id="conn",
            request_id="req-1",
            action="tool_call",
            payload={
                "name": "demo_tool",
                "arguments": {"a": 1},
                "target_plugin_id": "demo.plugin",
                "timeout_s": 12,
            },
        )
    )
    assert isinstance(normalized, Ok)
    assert normalized.value.target_entry_id == "demo_tool"
    assert normalized.value.target_plugin_id == "demo.plugin"
    assert normalized.value.timeout_s == 12.0


@pytest.mark.asyncio
async def test_mcp_normalizer_rejects_non_numeric_timeout() -> None:
    normalizer = MCPRequestNormalizer()
    normalized = await normalizer.normalize(
        ExternalRequest(
            protocol="mcp",
            connection_id="conn",
            request_id="req-1",
            action="tool_call",
            payload={
                "name": "demo_tool",
                "arguments": {"a": 1},
                "timeout_s": "12",
            },
        )
    )

    assert isinstance(normalized, Err)
    assert "timeout_s" in str(normalized.error)
    assert "must be number" in str(normalized.error)


@pytest.mark.asyncio
async def test_mcp_normalizer_falls_back_to_legacy_timeout_when_timeout_s_is_none() -> None:
    normalizer = MCPRequestNormalizer()
    normalized = await normalizer.normalize(
        ExternalRequest(
            protocol="mcp",
            connection_id="conn",
            request_id="req-1",
            action="tool_call",
            payload={
                "name": "demo_tool",
                "arguments": {"a": 1},
                "timeout_s": None,
                "timeout": 9,
            },
        )
    )

    assert isinstance(normalized, Ok)
    assert normalized.value.timeout_s == 9.0


@pytest.mark.asyncio
async def test_mcp_router_returns_result() -> None:
    logger = _Logger()
    engine = MCPRouteEngine(mcp_clients={}, logger=logger)
    decision = await engine.decide(
        GatewayRequest(
            request_id="r",
            protocol="mcp",
            action=GatewayAction.TOOL_CALL,
            source_app="src",
            trace_id="t",
            params={},
            target_plugin_id="plugin.x",
            target_entry_id="entry.y",
        )
    )
    assert isinstance(decision, Ok)
    assert decision.value.mode is RouteMode.PLUGIN


@pytest.mark.asyncio
async def test_mcp_router_register_server_tools_skips_tool_when_callback_rejects() -> None:
    logger = _Logger()

    class _Tool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.description = ""
            self.input_schema = {}

    client = type("Client", (), {"tools": [_Tool("demo_tool")]})()
    engine = MCPRouteEngine(
        mcp_clients={},
        logger=logger,
        on_tool_register=lambda *args, **kwargs: _reject_register(),
    )

    async def _reject_register() -> bool:
        return False

    count = await engine.register_server_tools("srv", client)

    assert count == 0
    assert engine.get_tool_server("mcp_srv_demo_tool") is None


@pytest.mark.asyncio
async def test_mcp_router_unregister_server_tools_keeps_index_when_callback_rejects() -> None:
    logger = _Logger()

    class _Tool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.description = ""
            self.input_schema = {}

    client = type("Client", (), {"tools": [_Tool("demo_tool")]})()

    async def _accept_register(*args, **kwargs) -> bool:
        return True

    async def _reject_unregister(*args, **kwargs) -> bool:
        return False

    engine = MCPRouteEngine(
        mcp_clients={},
        logger=logger,
        on_tool_register=_accept_register,
        on_tool_unregister=_reject_unregister,
    )

    count = await engine.register_server_tools("srv", client)
    assert count == 1

    removed = await engine.unregister_server_tools("srv")

    assert removed == 0
    assert engine.get_tool_server("mcp_srv_demo_tool") == "srv"


@pytest.mark.asyncio
async def test_mcp_invoker_returns_err_for_drop() -> None:
    invoker = MCPPluginInvoker(mcp_clients={}, plugin_call_fn=None, logger=_Logger())
    result = await invoker.invoke(
        GatewayRequest(
            request_id="r",
            protocol="mcp",
            action=GatewayAction.TOOL_CALL,
            source_app="src",
            trace_id="t",
            params={},
        ),
        RouteDecision(mode=RouteMode.DROP, reason="missing"),
    )
    assert isinstance(result, Err)


@pytest.mark.asyncio
async def test_mcp_serializer_implements_gateway_contract() -> None:
    serializer = MCPResponseSerializer()
    request = GatewayRequest(
        request_id="r",
        protocol="mcp",
        action=GatewayAction.TOOL_CALL,
        source_app="src",
        trace_id="t",
        params={},
    )
    success = await serializer.build_success_response(request, {"ok": True}, 1.0)
    failure = await serializer.build_error_response(request, GatewayError(code="E", message="boom"), 2.0)
    assert isinstance(success, Ok)
    assert isinstance(failure, Ok)
    assert success.value.success is True
    assert failure.value.success is False


@pytest.mark.asyncio
async def test_mcp_gateway_invoke_uses_handle_request() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    class _Gateway:
        async def handle_request(self, incoming):
            assert incoming.payload["name"] == "demo_tool"
            return Ok(type("Resp", (), {"request_id": "r1", "success": True, "data": {"content": [{"type": "text", "text": "hello from mcp"}]}, "latency_ms": 3.0, "error": None})())

    plugin._gateway_core = _Gateway()
    result = await plugin.gateway_invoke(tool_name="demo_tool", arguments={"x": 1})
    assert isinstance(result, Ok)
    assert result.value["result"] == {"content": [{"type": "text", "text": "hello from mcp"}]}
    assert result.value["summary"] == "hello from mcp"


@pytest.mark.asyncio
async def test_mcp_http_response_reader_supports_sse_payload() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )

    class _Response:
        headers = {"Content-Type": "text/event-stream"}
        content = _AsyncLineStream([
            b"event: message\n",
            b"data: {\"jsonrpc\":\"2.0\",\"id\":9,\"result\":{\"ok\":true}}\n",
            b"\n",
        ])

    payload = await client._read_http_response_payload(_Response(), expected_id=9)

    assert payload == {"jsonrpc": "2.0", "id": 9, "result": {"ok": True}}


@pytest.mark.asyncio
async def test_mcp_tool_register_uses_extended_dynamic_entry_timeout() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._tool_timeout = 60.0
    plugin._clients["fetch"] = type("Client", (), {})()

    captured: dict[str, object] = {}

    def _register_dynamic_entry(**kwargs):
        captured.update(kwargs)
        return True

    plugin.register_dynamic_entry = _register_dynamic_entry  # type: ignore[method-assign]

    ok = await plugin._on_tool_register(
        "mcp_fetch_fetch",
        "[fetch] fetch",
        "Fetch URL",
        {"type": "object"},
        "fetch",
        "fetch",
    )

    assert ok is True
    assert captured["timeout"] == 65.0


@pytest.mark.asyncio
async def test_mcp_tool_register_handler_returns_finish_envelope_with_summary() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._tool_timeout = 60.0

    class _Client:
        async def call_tool(self, tool_name, arguments, timeout):
            assert tool_name == "fetch"
            assert arguments == {"url": "https://example.com"}
            assert timeout == 60.0
            return {"result": {"content": [{"type": "text", "text": "page title"}]}}

    plugin._clients["fetch"] = _Client()

    captured: dict[str, object] = {}

    def _register_dynamic_entry(**kwargs):
        captured.update(kwargs)
        return True

    plugin.register_dynamic_entry = _register_dynamic_entry  # type: ignore[method-assign]

    ok = await plugin._on_tool_register(
        "mcp_fetch_fetch",
        "[fetch] fetch",
        "Fetch URL",
        {"type": "object"},
        "fetch",
        "fetch",
    )

    assert ok is True
    assert captured["llm_result_fields"] == ["summary"]
    handler = captured["handler"]
    response = await handler(url="https://example.com")
    assert response["data"]["summary"] == "page title"
    assert response["data"]["result"] == {"content": [{"type": "text", "text": "page title"}]}


@pytest.mark.asyncio
async def test_mcp_call_tool_returns_summary_for_llm() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    class _Client:
        async def call_tool(self, tool_name, arguments, timeout):
            assert tool_name == "demo_tool"
            assert arguments == {"x": 1}
            return {"result": {"content": [{"type": "text", "text": "tool output"}]}}

    plugin._clients["srv"] = _Client()
    result = await plugin.call_tool(server_name="srv", tool_name="demo_tool", arguments={"x": 1})

    assert isinstance(result, Ok)
    assert result.value["summary"] == "tool output"
    assert result.value["result"] == {"content": [{"type": "text", "text": "tool output"}]}
@pytest.mark.asyncio
async def test_mcp_http_call_tool_passes_timeout_to_http_request() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )
    client.connected = True

    observed: dict[str, object] = {}

    async def _send_request(method: str, params, *, timeout: float = 60.0):
        observed["method"] = method
        observed["params"] = params
        observed["timeout"] = timeout
        return {"result": {"ok": True}}

    client._send_request = _send_request  # type: ignore[method-assign]

    result = await client.call_tool("demo_tool", {"q": 1}, timeout=12.5)

    assert result == {"result": {"ok": True}}
    assert observed == {
        "method": "tools/call",
        "params": {"name": "demo_tool", "arguments": {"q": 1}},
        "timeout": 12.5,
    }


@pytest.mark.asyncio
async def test_mcp_call_tool_treats_is_error_payload_as_error() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )
    client.connected = True

    async def _send_request(method: str, params, *, timeout: float = 60.0):
        return {
            "result": {
                "content": [
                    {"type": "text", "text": "Input validation error: '' should be non-empty"}
                ],
                "isError": True,
            }
        }

    client._send_request = _send_request  # type: ignore[method-assign]

    result = await client.call_tool("demo_tool", {"q": ""}, timeout=12.5)

    assert result["error"] == "Input validation error: '' should be non-empty"
    assert result["result"]["isError"] is True


@pytest.mark.asyncio
async def test_mcp_call_tool_treats_error_tag_in_success_payload_as_error() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="demo",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )
    client.connected = True

    async def _send_request(method: str, params, *, timeout: float = 60.0):
        return {
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": "Contents of https://example.com:\n<error>Page failed to be simplified from HTML</error>",
                    }
                ],
                "isError": False,
            }
        }

    client._send_request = _send_request  # type: ignore[method-assign]

    result = await client.call_tool("demo_tool", {"url": "https://example.com"}, timeout=12.5)

    assert result["error"] == "Page failed to be simplified from HTML"
    assert result["result"]["isError"] is False


@pytest.mark.asyncio
async def test_mcp_call_tool_recovers_html_via_generic_raw_mode_support() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="demo",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )
    client.connected = True
    client.tools = [
        type(
            "Tool",
            (),
            {
                "name": "demo_tool",
                "description": "",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "raw": {"type": "boolean"},
                    },
                },
                "server_name": "demo",
            },
        )()
    ]

    seen_arguments: list[dict[str, object]] = []

    async def _send_request(method: str, params, *, timeout: float = 60.0):
        seen_arguments.append(dict(params["arguments"]))
        if len(seen_arguments) == 1:
            return {
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Contents of https://example.com:\n<error>Page failed to be simplified from HTML</error>",
                        }
                    ],
                    "isError": False,
                }
            }
        return {
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": "Content type text/html cannot be simplified to markdown, but here is the raw content:\nContents of https://example.com:\n\n<!DOCTYPE html><html><body><main><h1>Example</h1><p>Hello world</p></main></body></html>",
                    }
                ],
                "isError": False,
            }
        }

    client._send_request = _send_request  # type: ignore[method-assign]

    result = await client.call_tool("demo_tool", {"url": "https://example.com"}, timeout=12.5)

    assert result["result"]["isError"] is False
    rendered = result["result"]["content"][0]["text"]
    assert "Contents of https://example.com:" in rendered
    assert "# Example" in rendered
    assert "Hello world" in rendered
    assert seen_arguments == [
        {"url": "https://example.com"},
        {"url": "https://example.com", "raw": True},
    ]


@pytest.mark.asyncio
async def test_mcp_call_tool_retries_raw_mode_when_raw_false_was_explicitly_passed() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="demo",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )
    client.connected = True
    client.tools = [
        type(
            "Tool",
            (),
            {
                "name": "demo_tool",
                "description": "",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        "raw": {"type": "boolean"},
                    },
                },
                "server_name": "demo",
            },
        )()
    ]

    seen_arguments: list[dict[str, object]] = []

    async def _send_request(method: str, params, *, timeout: float = 60.0):
        seen_arguments.append(dict(params["arguments"]))
        if len(seen_arguments) == 1:
            return {
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Page failed to be simplified from HTML",
                        }
                    ],
                    "isError": True,
                }
            }
        return {
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": "<main><h1>Example</h1><p>Hello world</p></main>",
                    }
                ],
                "isError": False,
            }
        }

    client._send_request = _send_request  # type: ignore[method-assign]

    result = await client.call_tool("demo_tool", {"url": "https://example.com", "raw": False}, timeout=12.5)

    assert result["result"]["isError"] is False
    rendered = result["result"]["content"][0]["text"]
    assert "# Example" in rendered
    assert "Hello world" in rendered
    assert seen_arguments == [
        {"url": "https://example.com", "raw": False},
        {"url": "https://example.com", "raw": True},
    ]


@pytest.mark.asyncio
async def test_mcp_connect_http_rejects_tools_list_jsonrpc_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="streamable-http",
            url="https://example.com/mcp",
        ),
        logger=_Logger(),
    )

    class _Session:
        def __init__(self, *args, **kwargs):
            self._responses = [
                _Response(status=200, payload={"result": {}}, headers={"mcp-session-id": "sid"}),
                _Response(status=200, payload={}),
                _Response(status=200, payload={"error": {"message": "tools unavailable"}}),
            ]

        def post(self, *args, **kwargs):
            return self._responses.pop(0)

        async def close(self):
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)

    ok = await client.connect(timeout=5.0)

    assert ok is False
    assert client.connected is False
    assert client.tools == []


@pytest.mark.asyncio
async def test_mcp_connect_sse_uses_endpoint_event_and_loads_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="sse",
            url="https://example.com/sse",
        ),
        logger=_Logger(),
    )

    class _Session:
        def __init__(self, *args, **kwargs):
            self.posts: list[str] = []

        async def get(self, *args, **kwargs):
            return _Response(
                status=200,
                headers={"Content-Type": "text/event-stream"},
                lines=[
                    b"event: endpoint\n",
                    b"data: /messages\n",
                    b"\n",
                ],
            )

        def post(self, url, *args, **kwargs):
            self.posts.append(url)
            payload = kwargs["json"]
            if payload.get("method") == "initialize":
                return _Response(status=200, payload={"jsonrpc": "2.0", "id": payload["id"], "result": {}})
            if payload.get("method") == "notifications/initialized":
                return _Response(status=202, payload={})
            return _Response(
                status=200,
                payload={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "fetch",
                                "description": "Fetch URL",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                },
            )

        async def close(self):
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)

    ok = await client.connect(timeout=5.0)

    assert ok is True
    assert client.connected is True
    assert client._sse_message_url == "https://example.com/messages"
    assert [tool.name for tool in client.tools] == ["fetch"]

    await client.disconnect()


@pytest.mark.asyncio
async def test_mcp_send_sse_request_reads_direct_sse_post_response() -> None:
    client = MCPClient(
        MCPServerConfig(
            name="fetch",
            transport="sse",
            url="https://example.com/sse",
        ),
        logger=_Logger(),
    )

    class _Session:
        def post(self, *args, **kwargs):
            request_id = kwargs["json"]["id"]
            return _Response(
                status=200,
                headers={"Content-Type": "text/event-stream"},
                lines=[
                    b"event: message\n",
                    f"data: {{\"jsonrpc\":\"2.0\",\"id\":{request_id},\"result\":{{\"ok\":true}}}}\n".encode(),
                    b"\n",
                ],
            )

    client._http_session = _Session()
    client._sse_message_url = "https://example.com/messages"

    payload = await client._send_sse_request("tools/list", {}, timeout=5.0)

    assert payload == {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    assert client._pending_requests == {}


@pytest.mark.asyncio
async def test_mcp_add_server_persists_via_runtime_config_update() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    saved: dict[str, object] = {}

    async def _update_own_config(updates, timeout: float = 10.0):
        saved["updates"] = updates
        return {"config": {"mcp_servers": {"fetch": updates["mcp_servers"]["fetch"]}}}

    plugin.ctx.update_own_config = _update_own_config  # type: ignore[method-assign]

    result = await plugin.add_server(
        name="fetch",
        transport="streamable-http",
        url="https://example.com/mcp",
        auto_connect=False,
    )

    assert isinstance(result, Ok)
    assert saved["updates"] == {
        "mcp_servers": {
            "fetch": {
                "transport": "streamable-http",
                "enabled": True,
                "inject_to_chat": False,
                "url": "https://example.com/mcp",
            }
        }
    }


@pytest.mark.asyncio
async def test_mcp_add_server_is_idempotent_for_identical_config() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    async def _dump(*, timeout: float = 5.0):
        return {
            "mcp_servers": {
                "fetch": {
                    "transport": "streamable-http",
                    "enabled": True,
                    "url": "https://example.com/mcp",
                }
            }
        }

    plugin.config.dump = _dump  # type: ignore[method-assign]

    result = await plugin.add_server(
        name="fetch",
        transport="streamable-http",
        url="https://example.com/mcp",
        auto_connect=False,
    )

    assert isinstance(result, Ok)
    assert result.value["already_exists"] is True
    assert result.value["connected"] is False


@pytest.mark.asyncio
async def test_mcp_add_server_rejects_duplicate_name_with_different_config() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    async def _dump(*, timeout: float = 5.0):
        return {
            "mcp_servers": {
                "fetch": {
                    "transport": "streamable-http",
                    "enabled": True,
                    "url": "https://example.com/old",
                }
            }
        }

    plugin.config.dump = _dump  # type: ignore[method-assign]

    result = await plugin.add_server(
        name="fetch",
        transport="streamable-http",
        url="https://example.com/new",
        auto_connect=False,
    )

    assert isinstance(result, Err)
    assert "different config" in str(result.error)


@pytest.mark.asyncio
async def test_mcp_remove_servers_persists_delete_marker_patch() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._servers_config = {
        "fetch": {"transport": "streamable-http", "url": "https://example.com"}
    }

    saved: dict[str, object] = {}

    async def _dump(*, timeout: float = 5.0):
        return {"mcp_servers": {"fetch": {"transport": "streamable-http", "url": "https://example.com"}}}

    plugin.config.dump = _dump  # type: ignore[method-assign]

    async def _update_own_config(updates, timeout: float = 10.0):
        saved["updates"] = updates
        return {"config": {"mcp_servers": {}}}

    plugin.ctx.update_own_config = _update_own_config  # type: ignore[method-assign]

    result = await plugin.remove_servers(["fetch"])

    assert isinstance(result, Ok)
    assert saved["updates"] == {"mcp_servers": {"fetch": "__DELETE__"}}


@pytest.mark.asyncio
async def test_mcp_reconnect_server_cleans_task_slot_on_early_return() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._reconnect_tasks["missing"] = asyncio.current_task()

    await plugin._reconnect_server("missing")

    assert "missing" not in plugin._reconnect_tasks


@pytest.mark.asyncio
async def test_mcp_disconnect_server_cancels_pending_reconnect_task() -> None:
    plugin = MCPAdapterPlugin(_Ctx())

    async def _sleep_forever():
        await asyncio.sleep(3600)

    task = asyncio.create_task(_sleep_forever())
    plugin._reconnect_tasks["fetch"] = task
    plugin._clients["fetch"] = type("Client", (), {"disconnect": lambda self: asyncio.sleep(0)})()

    async def _unregister_mcp_tools(server_name: str) -> None:
        return None

    plugin._unregister_mcp_tools = _unregister_mcp_tools  # type: ignore[method-assign]

    result = await plugin.disconnect_server("fetch")

    assert isinstance(result, Ok)
    assert "fetch" not in plugin._reconnect_tasks
    await asyncio.sleep(0)
    assert task.cancelled() is True


@pytest.mark.asyncio
async def test_mcp_remove_servers_cancels_pending_reconnect_task() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._servers_config = {
        "fetch": {"transport": "streamable-http", "url": "https://example.com"}
    }

    async def _sleep_forever():
        await asyncio.sleep(3600)

    task = asyncio.create_task(_sleep_forever())
    plugin._reconnect_tasks["fetch"] = task

    async def _dump(*, timeout: float = 5.0):
        return {"mcp_servers": {"fetch": {"transport": "streamable-http", "url": "https://example.com"}}}

    async def _update_own_config(updates, timeout: float = 10.0):
        return {"config": {"mcp_servers": {}}}

    plugin.config.dump = _dump  # type: ignore[method-assign]
    plugin.ctx.update_own_config = _update_own_config  # type: ignore[method-assign]

    result = await plugin.remove_servers(["fetch"])

    assert isinstance(result, Ok)
    assert "fetch" not in plugin._reconnect_tasks
    await asyncio.sleep(0)
    assert task.cancelled() is True


@pytest.mark.asyncio
async def test_mcp_connect_server_coerces_string_flags_and_rolls_back_on_tool_register_failure() -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._route_engine = object()
    plugin._servers_config = {
        "fetch": {
            "transport": "streamable-http",
            "url": "https://example.com/mcp",
            "enabled": "false",
        }
    }

    observed: dict[str, object] = {}

    class _Client:
        def __init__(self, config, logger=None):
            observed["enabled"] = config.enabled
            self.config = config
            self.tools = []

        def set_disconnect_callback(self, callback):
            self._callback = callback

        async def connect(self, timeout: float = 30.0) -> bool:
            observed["timeout"] = timeout
            return True

        async def disconnect(self) -> None:
            observed["disconnected"] = True

    async def _register_mcp_tools(server_name: str, client) -> None:
        raise RuntimeError("register failed")

    plugin._register_mcp_tools = _register_mcp_tools  # type: ignore[method-assign]

    from plugin.plugins import mcp_adapter as module

    original_client_cls = module.MCPClient
    try:
        module.MCPClient = _Client
        ok = await plugin._connect_server(
            "fetch",
            {
                "transport": "streamable-http",
                "url": "https://example.com/mcp",
                "enabled": "false",
            },
            timeout="12.5",  # type: ignore[arg-type]
        )
    finally:
        module.MCPClient = original_client_cls

    assert ok is False
    assert observed["enabled"] is False
    assert observed["timeout"] == 12.5
    assert observed["disconnected"] is True
    assert "fetch" not in plugin._clients


@pytest.mark.asyncio
async def test_chat_disable_cleans_removed_and_pending_tools(monkeypatch):
    from types import SimpleNamespace
    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": True}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(tools=[])
    plugin._chat_tools["removed"] = {"server_name": "example", "llm_name": "old"}
    plugin._pending_chat_tools["pending"] = {"server_name": "example", "llm_name": "pending"}
    cleaned = []

    async def remote(name):
        cleaned.append(name)
        return "removed"

    monkeypatch.setattr(plugin, "_remote_unregister_llm_tool", remote)
    monkeypatch.setattr(plugin, "unregister_llm_tool", lambda name: None)
    result = await plugin.set_chat_injection("example", False)
    assert isinstance(result, Ok)
    assert cleaned == ["old", "pending"]
    assert not plugin._chat_tools and not plugin._pending_chat_tools


@pytest.mark.asyncio
async def test_remove_batch_keeps_servers_when_chat_cleanup_fails(monkeypatch):
    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {name: {"transport": "stdio", "command": "demo"} for name in ("first", "second")}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._pending_chat_tools["second_tool"] = {"server_name": "second", "llm_name": "pending"}

    async def remote(name):
        return "failed"

    monkeypatch.setattr(plugin, "_remote_unregister_llm_tool", remote)
    result = await plugin.remove_servers(["first", "second"])
    assert isinstance(result, Err)
    assert set(plugin._servers_config) == {"first", "second"}
    assert "second_tool" in plugin._pending_chat_tools


@pytest.mark.asyncio
async def test_chat_poll_transport_error_cancels_run_and_preserves_mcp_timeout(monkeypatch):
    import httpx2 as httpx
    import plugin.plugins.mcp_adapter as module
    plugin = MCPAdapterPlugin(_Ctx())
    captured = []
    canceled = []

    def respond(request):
        if request.method == "POST":
            import json
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"run_id": "run-1"})
        raise httpx.ReadError("connection lost", request=request)

    original = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(respond)))

    async def cancel(base, run_id, tool_name):
        canceled.append(run_id)

    monkeypatch.setattr(plugin, "_cancel_run_best_effort", cancel)
    result = await plugin._execute_chat_tool_via_run(entry_id="tool", server_name="example", tool_name="tool", arguments={})
    assert result["success"] is False
    assert canceled == ["run-1"]
    assert captured[0]["args"]["_ctx"]["entry_timeout"] == 60


@pytest.mark.asyncio
async def test_add_server_waits_for_toggle_config_transaction(monkeypatch):
    import copy
    plugin = MCPAdapterPlugin(_Ctx())
    plugin.ctx._effective_config["mcp_servers"] = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": True}}
    plugin._servers_config = copy.deepcopy(plugin.ctx._effective_config["mcp_servers"])
    entered = asyncio.Event()
    resume = asyncio.Event()
    original = plugin.ctx.update_own_config

    async def update(updates, timeout=10.0):
        if "new" not in updates["mcp_servers"]:
            entered.set()
            await resume.wait()
        return await original(updates, timeout)

    monkeypatch.setattr(plugin.ctx, "update_own_config", update)
    toggle = asyncio.create_task(plugin.set_chat_injection("example", False))
    await entered.wait()
    add = asyncio.create_task(plugin.add_server(name="new", transport="stdio", command="demo", auto_connect=False))
    await asyncio.sleep(0)
    assert not add.done()
    resume.set()
    results = await asyncio.gather(toggle, add)
    assert all(isinstance(result, Ok) for result in results)
    assert set(plugin.ctx._effective_config["mcp_servers"]) == {"example", "new"}
    assert plugin.ctx._effective_config["mcp_servers"]["example"]["inject_to_chat"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed, cleanup_fails", [(0, False), (1, False), (1, True)])
async def test_failed_enable_reports_error_and_rolls_back_partial_injection(monkeypatch, confirmed, cleanup_fails):
    from types import SimpleNamespace
    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": False}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(tools=[
        SimpleNamespace(name=name, description="demo", input_schema={}) for name in ("a", "b")
    ])
    plugin._route_engine = SimpleNamespace(get_tool_server=lambda tid: "example")

    async def register(**kwargs):
        tid = kwargs["tool_id"]
        plugin._pending_chat_tools[tid] = {"server_name": "example", "llm_name": tid}

    async def confirm(server_name):
        for index, (tid, info) in enumerate(list(plugin._pending_chat_tools.items())):
            if index < confirmed:
                plugin._chat_tools[tid] = info
        plugin._pending_chat_tools.clear()
        return confirmed

    async def remote(name):
        return "failed" if cleanup_fails else "removed"

    monkeypatch.setattr(plugin, "_register_chat_tool_local_locked", register)
    monkeypatch.setattr(plugin, "_confirm_pending_chat_tools_locked", confirm)
    monkeypatch.setattr(plugin, "_remote_unregister_llm_tool", remote)
    monkeypatch.setattr(plugin, "unregister_llm_tool", lambda name: None)
    result = await plugin.set_chat_injection("example", True)
    assert isinstance(result, Err)
    assert plugin.ctx._effective_config["mcp_servers"]["example"]["inject_to_chat"] is cleanup_fails
    assert bool(plugin._chat_tools) is cleanup_fails


@pytest.mark.asyncio
async def test_set_chat_injection_skips_incompatible_schema_tools_and_keeps_compatible_ones(monkeypatch):
    """F0284: incompatible tool schema returns False and is excluded from expected_tool_ids."""
    from types import SimpleNamespace

    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": False}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(
        tools=[
            SimpleNamespace(
                name="good_tool",
                description="good",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            ),
            SimpleNamespace(
                name="bad_tool",
                description="bad",
                input_schema={"type": "object", "properties": {"x": {"type": ["string", "null"]}}},
            ),
        ]
    )
    plugin._route_engine = SimpleNamespace(get_tool_server=lambda _tid: "example")
    monkeypatch.setattr(plugin, "register_llm_tool", lambda **_kw: None)
    monkeypatch.setattr(plugin, "unregister_llm_tool", lambda _name: None)

    async def no_foreign():
        return set()

    async def fake_confirm(server_name):
        moved = 0
        for tid, info in list(plugin._pending_chat_tools.items()):
            if info.get("server_name") == server_name:
                plugin._chat_tools[tid] = plugin._pending_chat_tools.pop(tid)
                moved += 1
        return moved

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "_confirm_pending_chat_tools_locked", fake_confirm)

    result = await plugin.set_chat_injection("example", True)
    assert isinstance(result, Ok)
    assert result.value["applied"] == 1
    assert "mcp_example_good_tool" in plugin._chat_tools
    assert "mcp_example_bad_tool" not in plugin._chat_tools
    assert plugin.ctx._effective_config["mcp_servers"]["example"]["inject_to_chat"] is True


@pytest.mark.asyncio
async def test_set_chat_injection_all_incompatible_tools_succeeds_with_zero_applied(monkeypatch):
    """F0284: when every tool schema is rejected, enable does not fail with unconfirmed error."""
    from types import SimpleNamespace

    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": False}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(
        tools=[
            SimpleNamespace(
                name="bad_tool",
                description="bad",
                input_schema={"type": "object", "oneOf": [{"properties": {"a": {"type": "string"}}}]},
            ),
        ]
    )
    plugin._route_engine = SimpleNamespace(get_tool_server=lambda _tid: "example")
    monkeypatch.setattr(plugin, "register_llm_tool", lambda **_kw: None)

    async def no_foreign():
        return set()

    async def fake_confirm(_server_name):
        return 0

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "_confirm_pending_chat_tools_locked", fake_confirm)

    result = await plugin.set_chat_injection("example", True)
    assert isinstance(result, Ok)
    assert result.value["applied"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_enabled", ["false", "0", "off", "no", False, 0, 0.0, None])
async def test_add_server_and_startup_coerce_disabled_string_booleans(
    monkeypatch,
    raw_enabled: object,
) -> None:
    """F0285: string 'false'/'0'/'off'/'no', 0, and None for enabled coerce to False and never auto-connect."""
    plugin = MCPAdapterPlugin(_Ctx())
    scheduled: list[str] = []
    monkeypatch.setattr(
        plugin,
        "_schedule_connect_server",
        lambda name, _cfg, _timeout: scheduled.append(name) or True,
    )

    result = await plugin.add_server(
        name="disabled_srv",
        transport="stdio",
        command="echo",
        enabled=raw_enabled,  # type: ignore[arg-type]
        auto_connect="true",  # type: ignore[arg-type]
    )
    assert isinstance(result, Ok)
    assert scheduled == []
    assert plugin._servers_config["disabled_srv"]["enabled"] is False
    assert plugin.ctx._effective_config["mcp_servers"]["disabled_srv"]["enabled"] is False

    plugin._pending_auto_connect.clear()
    plugin.ctx._effective_config["mcp_servers"]["disabled_srv"]["enabled"] = raw_enabled
    await plugin.on_startup()
    assert "disabled_srv" not in plugin._pending_auto_connect


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_truthy", [1, 1.0])
async def test_add_server_and_startup_coerce_numeric_truthy_booleans(
    monkeypatch,
    raw_truthy: object,
) -> None:
    plugin = MCPAdapterPlugin(_Ctx())
    scheduled: list[str] = []
    monkeypatch.setattr(
        plugin,
        "_schedule_connect_server",
        lambda name, _cfg, _timeout: scheduled.append(name) or True,
    )

    result = await plugin.add_server(
        name="enabled_srv",
        transport="stdio",
        command="echo",
        enabled=raw_truthy,  # type: ignore[arg-type]
        inject_to_chat=raw_truthy,  # type: ignore[arg-type]
        auto_connect=0,  # type: ignore[arg-type]
    )
    assert isinstance(result, Ok)
    assert scheduled == []
    assert plugin._servers_config["enabled_srv"]["enabled"] is True
    assert plugin._servers_config["enabled_srv"]["inject_to_chat"] is True

    plugin._pending_auto_connect.clear()
    plugin.ctx._effective_config["mcp_servers"]["enabled_srv"]["enabled"] = raw_truthy
    await plugin.on_startup()
    assert "enabled_srv" in plugin._pending_auto_connect


@pytest.mark.asyncio
async def test_set_chat_injection_fails_and_rolls_back_when_register_llm_tool_raises(monkeypatch) -> None:
    """SDK registration errors must stay expected and roll back partial enable state to Err."""
    from types import SimpleNamespace

    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": False}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(
        tools=[
            SimpleNamespace(
                name="good_tool",
                description="good",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            ),
            SimpleNamespace(
                name="boom_tool",
                description="boom",
                input_schema={"type": "object", "properties": {"x": {"type": "string"}}},
            ),
        ]
    )
    plugin._route_engine = SimpleNamespace(get_tool_server=lambda _tid: "example")

    def fake_register(**kwargs):
        if "boom_tool" in kwargs["name"]:
            raise RuntimeError("host rpc down")

    unregistered: list[str] = []

    async def no_foreign():
        return set()

    async def fake_confirm(server_name):
        moved = 0
        for tid, info in list(plugin._pending_chat_tools.items()):
            if info.get("server_name") == server_name:
                plugin._chat_tools[tid] = plugin._pending_chat_tools.pop(tid)
                moved += 1
        return moved

    async def fake_remote_unregister(llm_name):
        unregistered.append(llm_name)
        return "removed"

    monkeypatch.setattr(plugin, "register_llm_tool", fake_register)
    monkeypatch.setattr(plugin, "unregister_llm_tool", lambda _name: None)
    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "_confirm_pending_chat_tools_locked", fake_confirm)
    monkeypatch.setattr(plugin, "_remote_unregister_llm_tool", fake_remote_unregister)

    result = await plugin.set_chat_injection("example", True)
    assert isinstance(result, Err)
    assert plugin.ctx._effective_config["mcp_servers"]["example"]["inject_to_chat"] is False
    assert plugin._chat_tools == {}
    assert plugin._pending_chat_tools == {}
    assert unregistered


@pytest.mark.asyncio
async def test_set_chat_injection_fails_and_rolls_back_when_no_free_llm_tool_name(monkeypatch) -> None:
    """Name-allocation exhaustion must stay expected and return Err instead of silent Ok."""
    from types import SimpleNamespace

    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"example": {"transport": "stdio", "command": "demo", "inject_to_chat": False}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._clients["example"] = SimpleNamespace(
        tools=[
            SimpleNamespace(
                name="good_tool",
                description="good",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            ),
        ]
    )
    plugin._route_engine = SimpleNamespace(get_tool_server=lambda _tid: "example")

    async def no_foreign():
        return set()

    async def fake_confirm(_server_name):
        return 0

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "_alloc_llm_tool_name", lambda *_args, **_kw: None)
    monkeypatch.setattr(plugin, "_confirm_pending_chat_tools_locked", fake_confirm)

    result = await plugin.set_chat_injection("example", True)
    assert isinstance(result, Err)
    assert plugin.ctx._effective_config["mcp_servers"]["example"]["inject_to_chat"] is False
    assert plugin._chat_tools == {}
    assert plugin._pending_chat_tools == {}


@pytest.mark.asyncio
async def test_mcp_disconnect_server_blocks_queued_list_changed_reregistration() -> None:
    """A queued ``list_changed`` refresh must not re-register tools after ``disconnect_server``."""
    plugin = MCPAdapterPlugin(_Ctx())
    tool = MCPTool(name="ping", description="v1", input_schema={"type": "object"}, server_name="srv")
    unreg_started = asyncio.Event()
    allow_unreg_finish = asyncio.Event()
    registered: set[str] = {"mcp_srv_ping"}

    class _FakeClient:
        connected = True
        tools = [tool]

        async def disconnect(self) -> None:
            self.connected = False

    class _FakeRouteEngine:
        async def unregister_server_tools(self, server_name: str) -> int:
            unreg_started.set()
            await allow_unreg_finish.wait()
            registered.clear()
            return 1

        async def sync_server_tools(self, server_name: str, client) -> int:
            for item in client.tools:
                registered.add(f"mcp_{server_name}_{item.name}")
            return len(client.tools)

    client = _FakeClient()
    plugin._clients["srv"] = client  # type: ignore[assignment]
    plugin._route_engine = _FakeRouteEngine()  # type: ignore[assignment]

    disconnect_task = asyncio.create_task(plugin.disconnect_server("srv"))
    await unreg_started.wait()
    refresh_task = asyncio.create_task(plugin._on_server_tools_changed("srv", client))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    allow_unreg_finish.set()

    result = await disconnect_task
    await refresh_task

    assert isinstance(result, Ok)
    assert "srv" not in plugin._clients
    assert registered == set()
    assert plugin._server_states["srv"]["connected"] is False


@pytest.mark.asyncio
async def test_mcp_disconnect_server_closes_detached_client_when_cancelled() -> None:
    """Cancelling ``disconnect_server`` during tool unregister must still disconnect the popped client."""
    plugin = MCPAdapterPlugin(_Ctx())
    unreg_started = asyncio.Event()
    disconnected = asyncio.Event()

    class _FakeClient:
        connected = True
        tools = []

        async def disconnect(self) -> None:
            self.connected = False
            disconnected.set()

    class _HangingRouteEngine:
        async def unregister_server_tools(self, server_name: str) -> int:
            unreg_started.set()
            await asyncio.sleep(3600)
            return 0

    client = _FakeClient()
    plugin._clients["srv"] = client  # type: ignore[assignment]
    plugin._route_engine = _HangingRouteEngine()  # type: ignore[assignment]

    task = asyncio.create_task(plugin.disconnect_server("srv"))
    await unreg_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert disconnected.is_set()
    assert client.connected is False
    assert "srv" not in plugin._clients


def _unregister_result(**overrides):
    result = {
        "ok": True, "removed": True, "affected_roles": ["chat"], "failed_roles": [],
        "refused_roles": [], "error": None, "message": None,
    }
    result.update(overrides)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sdk_result,expected",
    [
        (_unregister_result(), "removed"),
        (_unregister_result(removed=False, affected_roles=[]), "removed"),
        (_unregister_result(ok=False, removed=False, error="not_registered"), "removed"),
        (_unregister_result(removed=False, refused_roles=[{"role": "chat", "owned_by": "plugin:other"}]), "refused"),
        (
            _unregister_result(refused_roles=[
                {"role": "chat", "owned_by": "plugin:mcp_adapter", "reason": "different registration"},
            ]),
            "removed",
        ),
        (_unregister_result(ok=False, error="partial_failure", failed_roles=[{"role": "chat"}]), "failed"),
        (_unregister_result(ok=False, removed=False, error="timeout"), "failed"),
        (_unregister_result(ok=False, removed=False, error="main_server_error"), "failed"),
        (_unregister_result(ok=False, removed=False, error="host_unavailable"), "failed"),
        (_unregister_result(ok=False, removed=False, error="busy"), "failed"),
        (
            _unregister_result(
                ok=False, removed=False, error="not_registered",
                refused_roles=[{"role": "chat", "owned_by": "plugin:other"}],
            ),
            "refused",
        ),
    ],
    ids=[
        "removed", "already-absent", "not-registered", "owned-by-other-source",
        "own-stale-registration", "partial-failure", "timeout", "main-server-error", "host-unavailable",
        "busy", "not-registered-owned-by-other-source",
    ],
)
async def test_chat_tool_remote_unregister_goes_through_the_sdk(monkeypatch, sdk_result, expected):
    plugin = MCPAdapterPlugin(_Ctx())
    calls = []

    async def unregister_async(name, *, request_timeout):
        calls.append((name, request_timeout))
        return sdk_result

    monkeypatch.setattr(plugin, "unregister_llm_tool_async", unregister_async)

    assert await plugin._remote_unregister_llm_tool("mcp_demo_tool") == expected
    assert calls == [("mcp_demo_tool", _CHAT_TOOL_UNREGISTER_TIMEOUT_S)]


@pytest.mark.asyncio
async def test_chat_tool_removal_keeps_mapping_until_the_sdk_confirms(monkeypatch):
    plugin = MCPAdapterPlugin(_Ctx())
    plugin._chat_tools["srv:tool"] = {"server_name": "srv", "llm_name": "mcp_demo_tool", "tool_name": "tool"}
    answers = [
        _unregister_result(ok=False, removed=False, error="main_server_unavailable"),
        _unregister_result(),
    ]

    async def unregister_async(name, *, request_timeout):
        return answers.pop(0)

    monkeypatch.setattr(plugin, "unregister_llm_tool_async", unregister_async)

    assert await plugin._unregister_chat_tool_locked("srv:tool") == "failed"
    assert "srv:tool" in plugin._chat_tools
    assert await plugin._unregister_chat_tool_locked("srv:tool") == "removed"
    assert "srv:tool" not in plugin._chat_tools


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [True, False], ids=["pending", "confirmed"])
async def test_chat_tool_removal_queues_sync_unregister_only_for_pending(monkeypatch, pending):
    plugin = MCPAdapterPlugin(_Ctx())
    mapping = {"server_name": "srv", "llm_name": "mcp_demo_tool", "tool_name": "tool"}
    (plugin._pending_chat_tools if pending else plugin._chat_tools)["srv:tool"] = mapping
    order = []

    async def unregister_async(name, *, request_timeout):
        order.append(("async", name))
        return _unregister_result()

    monkeypatch.setattr(plugin, "unregister_llm_tool", lambda name: order.append(("sync", name)))
    monkeypatch.setattr(plugin, "unregister_llm_tool_async", unregister_async)

    assert await plugin._unregister_chat_tool_locked("srv:tool") == "removed"
    expected = [("async", "mcp_demo_tool"), ("sync", "mcp_demo_tool")]
    if pending:
        expected.insert(0, ("sync", "mcp_demo_tool"))
    assert order == expected


@pytest.mark.asyncio
async def test_pending_tool_whose_removal_failed_is_registered_again_on_enable(monkeypatch):
    plugin = MCPAdapterPlugin(_Ctx())
    queued = []
    monkeypatch.setattr(plugin, "_notify_llm_tool_registered", lambda *a, **k: queued.append("register"))
    monkeypatch.setattr(plugin, "_notify_llm_tool_unregistered", lambda *a, **k: queued.append("unregister"))

    async def no_foreign():
        return frozenset()

    async def failed(name, *, request_timeout):
        return _unregister_result(ok=False, removed=False, error="partial_failure", failed_roles=[{"role": "chat"}])

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "unregister_llm_tool_async", failed)

    async def register():
        return await plugin._register_chat_tool_local_locked(
            tool_id="mcp_srv_tool", server_name="srv", tool_name="tool", description="d", schema=None,
        )

    assert await register() == "registered"
    llm_name = plugin._pending_chat_tools["mcp_srv_tool"]["llm_name"]
    assert plugin._holds_llm_tool_locally(llm_name)

    # Disabled while pending: the queued unregister releases the handler; the remote
    # removal fails, so the mapping stays for a retry.
    assert await plugin._unregister_chat_tool_locked("mcp_srv_tool") == "failed"
    assert "mcp_srv_tool" in plugin._pending_chat_tools
    assert not plugin._holds_llm_tool_locally(llm_name)
    assert not plugin._chat_tool_injected("mcp_srv_tool")

    # Enabled again: registered locally again under the same name.
    assert await register() == "registered"
    assert plugin._pending_chat_tools["mcp_srv_tool"]["llm_name"] == llm_name
    assert plugin._holds_llm_tool_locally(llm_name)
    assert plugin._chat_tool_injected("mcp_srv_tool")


@pytest.mark.asyncio
async def test_confirm_never_moves_a_mapping_without_a_local_handler(monkeypatch):
    import httpx2 as httpx

    plugin = MCPAdapterPlugin(_Ctx())
    cfg = {"srv": {"transport": "stdio", "command": "demo", "inject_to_chat": True}}
    plugin.ctx._effective_config["mcp_servers"] = cfg
    plugin._servers_config = cfg
    plugin._pending_chat_tools["mcp_srv_tool"] = {"server_name": "srv", "llm_name": "mcp_srv_tool", "tool_name": "tool"}
    own = f"plugin:{plugin.plugin_id}"

    def respond(request):
        return httpx.Response(200, json={"tools_by_role": {"chat": [{"name": "mcp_srv_tool", "source": own}]}})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        "plugin.plugins.mcp_adapter.httpx.AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(respond)),
    )

    warnings = []
    monkeypatch.setattr(plugin.ctx.logger, "warning", lambda message, *a, **k: warnings.append(message))

    assert await plugin._confirm_pending_chat_tools_locked("srv") == 0
    assert "mcp_srv_tool" not in plugin._chat_tools
    assert "mcp_srv_tool" in plugin._pending_chat_tools
    assert len(warnings) == 1
    assert "rolled back 0" in warnings[0] and "kept 1 pending" in warnings[0]


@pytest.mark.asyncio
async def test_a_name_kept_by_a_failed_pending_removal_stays_reserved_for_its_tool(monkeypatch):
    plugin = MCPAdapterPlugin(_Ctx())
    monkeypatch.setattr(plugin, "_notify_llm_tool_registered", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "_notify_llm_tool_unregistered", lambda *a, **k: None)

    async def no_foreign():
        return frozenset()

    async def failed(name, *, request_timeout):
        return _unregister_result(ok=False, removed=False, error="timeout")

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    monkeypatch.setattr(plugin, "unregister_llm_tool_async", failed)

    async def register(tool_id):
        return await plugin._register_chat_tool_local_locked(
            tool_id=tool_id, server_name="srv", tool_name=tool_id, description="d", schema=None,
        )

    # Both ids normalize to the same LLM tool name.
    first, second = "mcp_srv_a.b", "mcp_srv_a b"
    assert await register(first) == "registered"
    kept = plugin._pending_chat_tools[first]["llm_name"]
    assert await plugin._unregister_chat_tool_locked(first) == "failed"
    assert not plugin._holds_llm_tool_locally(kept)

    # Another tool does not take the name the failed removal still holds.
    assert await register(second) == "registered"
    other = plugin._pending_chat_tools[second]["llm_name"]
    assert other != kept

    # The original tool gets its own name back, with its own handler.
    assert await register(first) == "registered"
    assert plugin._pending_chat_tools[first]["llm_name"] == kept
    assert plugin._holds_llm_tool_locally(kept) and plugin._holds_llm_tool_locally(other)


@pytest.mark.asyncio
async def test_a_tool_registered_again_reuses_its_kept_suffixed_name(monkeypatch):
    plugin = MCPAdapterPlugin(_Ctx())
    monkeypatch.setattr(plugin, "_notify_llm_tool_registered", lambda *a, **k: None)

    async def no_foreign():
        return frozenset()

    monkeypatch.setattr(plugin, "_fetch_foreign_llm_tool_names", no_foreign)
    # Kept after a failed removal; it got a suffix when it was first registered.
    plugin._pending_chat_tools["mcp_srv_tool"] = {
        "server_name": "srv", "llm_name": "mcp_srv_tool_2", "tool_name": "tool",
    }
    assert await plugin._register_chat_tool_local_locked(
        tool_id="mcp_srv_tool", server_name="srv", tool_name="tool", description="d", schema=None,
    ) == "registered"
    assert plugin._pending_chat_tools["mcp_srv_tool"]["llm_name"] == "mcp_srv_tool_2"
    assert plugin._holds_llm_tool_locally("mcp_srv_tool_2")


# ---------------------------------------------------------------------------
# Merged from test_mcp_adapter_batch6a.py
# ---------------------------------------------------------------------------

# Unit tests for MCP adapter initialize.instructions capture and connecting short wait.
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
