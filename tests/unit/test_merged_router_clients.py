"""Dedicated router clients must select the same transport as shared clients."""

import asyncio
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from starlette.responses import JSONResponse

import config
from utils.http import internal_client
from utils.merged_runtime import bind_merged_runtime


@pytest.mark.unit
@pytest.mark.asyncio
async def test_router_clients_follow_merged_readiness_and_keep_network_probes(monkeypatch):
    from main_routers import agent_router
    from main_routers.characters_router import notify
    from main_routers.config_router import subscriptions

    calls = []

    async def mark_request(request):
        request.headers["x-test-hook"] = "ran"

    async def network(_transport, request):
        calls.append(("http", request.url.path, request.headers.get("x-test-hook")))
        return httpx.Response(200, json={"via": "http"})

    async def service(scope, receive, send):
        calls.append((scope["server"][1], scope["path"], dict(scope["headers"]).get(b"x-test-hook")))
        await JSONResponse({"status": "success", "via": "app"})(scope, receive, send)

    for name in ("NEKO_MEMORY_TRANSPORT", "NEKO_INTERNAL_HTTP_TRANSPORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "TOOL_SERVER_PORT", 49813)
    monkeypatch.setattr(notify, "MEMORY_SERVER_PORT", 49812)
    monkeypatch.setattr(agent_router, "TOOL_SERVER_BASE", "http://127.0.0.1:49813")
    monkeypatch.setattr(agent_router, "_HTTP_CLIENT", None)
    monkeypatch.setattr(internal_client, "attach_internal_service_proof", mark_request)
    # Intercept only sockets. Leave the client, routing transport and ASGI entry intact.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", network)

    apps = [(service, 49813, "Agent"), (service, 49812, "Memory")]
    servers = {
        name: SimpleNamespace(started=True, server_state=SimpleNamespace(tasks=set()))
        for _, _, name in apps
    }
    try:
        with bind_merged_runtime(apps, servers, stopping=lambda: False) as runtime:
            assert await agent_router.proxy_tasks() == {"via": "http"}
            runtime.mark_ready({name: asyncio.current_task() for name in servers})
            assert await agent_router.proxy_tasks() == {"status": "success", "via": "app"}
            await subscriptions._notify_agent_server()
            assert await notify.notify_memory_server_reload()
            assert (await agent_router.agent_health())["tool"] == {"via": "http"}
            client = agent_router._get_http_client()
            await client.get("http://127.0.0.1:49816/available")
        assert await agent_router.proxy_tasks() == {"via": "http"}
    finally:
        await agent_router._close_http_client()

    assert calls == [
        ("http", "/tasks", "ran"),
        (49813, "/tasks", b"ran"),
        (49813, "/notify_config_changed", b"ran"),
        (49812, "/reload", b"ran"),
        ("http", "/health", "ran"),
        ("http", "/available", "ran"),
        ("http", "/tasks", "ran"),
    ]
