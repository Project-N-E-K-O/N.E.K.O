from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes import llm_tools as llm_tools_module

pytestmark = pytest.mark.plugin_unit


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(llm_tools_module.router)
    return app


def _client(app: FastAPI, *, headers: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
        headers=headers or {},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/llm-tools/callback/demo/tool_a",
        "/api/llm-tools/reply-completed/demo/entry_a",
    ],
)
@pytest.mark.parametrize(
    "bad_headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "http://localhost:3000"},
        {"Origin": "http://127.0.0.1:48911"},
        {"Sec-Fetch-Site": "same-origin"},
        {"Referer": "http://127.0.0.1:48911/"},
        {"X-Forwarded-For": "1.2.3.4"},
    ],
)
async def test_llm_tools_routes_reject_browser_or_forwarded_requests_pre_body(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    bad_headers: dict[str, str],
) -> None:
    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        llm_tools_module,
        "state",
        SimpleNamespace(
            acquire_plugin_hosts_read_lock=nullcontext,
            plugin_hosts={"demo": SimpleNamespace(trigger=trigger, is_alive=lambda: True)},
        ),
    )
    monkeypatch.setattr(llm_tools_module, "has_plugin_tool", lambda *_: True)

    async with _client(
        app,
        headers={**bad_headers, "Content-Type": "application/json"},
    ) as client:
        response = await client.post(path, content=b"not-valid-json")

    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "csrf_validation_failed"
    trigger.assert_not_awaited()


@pytest.mark.asyncio
async def test_llm_tools_callback_allows_originless_loopback_and_strips_ctx(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        llm_tools_module,
        "state",
        SimpleNamespace(
            acquire_plugin_hosts_read_lock=nullcontext,
            plugin_hosts={"demo": SimpleNamespace(trigger=trigger, is_alive=lambda: True)},
        ),
    )
    monkeypatch.setattr(llm_tools_module, "has_plugin_tool", lambda *_: True)
    monkeypatch.setattr(llm_tools_module, "get_plugin_tool_timeout", lambda *_: 10.0)

    async with _client(app) as client:
        response = await client.post(
            "/api/llm-tools/callback/demo/tool_a",
            json={
                "arguments": {
                    "q": "hello",
                    "_ctx": {"lanlan_name": "spoofed", "run_id": "spoofed-run"},
                },
                "call_id": "c1",
            },
        )

    assert response.status_code == 200
    assert response.json()["is_error"] is False
    assert trigger.await_args.args[1] == {"q": "hello", "_ctx": {"channel": "chat_tool"}}


@pytest.mark.asyncio
async def test_llm_tools_routes_accept_valid_csrf_headers(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        llm_tools_module,
        "state",
        SimpleNamespace(
            acquire_plugin_hosts_read_lock=nullcontext,
            plugin_hosts={"demo": SimpleNamespace(trigger=trigger, is_alive=lambda: True)},
        ),
    )
    monkeypatch.setattr(llm_tools_module, "has_plugin_tool", lambda *_: True)
    monkeypatch.setattr(llm_tools_module, "get_plugin_tool_timeout", lambda *_: 10.0)

    headers = {
        "Origin": f"http://127.0.0.1:{mutation_auth.MAIN_SERVER_PORT}",
        "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN,
    }
    async with _client(app, headers=headers) as client:
        response = await client.post(
            "/api/llm-tools/callback/demo/tool_a",
            json={"arguments": {"q": "ok"}, "call_id": "c2"},
        )

    assert response.status_code == 200
    assert response.json()["is_error"] is False
