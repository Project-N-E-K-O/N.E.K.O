"""Main side of public knowledge: the HTTP tool and the management proxy.

Main never imports the ``knowledge`` package; these tests stand in for the
Memory Server with an ``httpx.MockTransport``.
"""

from __future__ import annotations

import json

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_logic import public_knowledge
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.tool_calling import ToolRegistry
from main_routers import public_knowledge_router
from main_routers.system_router import _shared as system_router_shared


pytestmark = pytest.mark.unit

_AUTH = {"Origin": "http://testserver", "X-CSRF-Token": "test-csrf-token"}


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch):
    public_knowledge.reset_for_tests()
    # Treat the flag as fresh so registration never schedules a real request.
    monkeypatch.setattr(public_knowledge, "_next_check_at", float("inf"))
    monkeypatch.setattr(system_router_shared, "AUTOSTART_CSRF_TOKEN", "test-csrf-token")
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    yield
    public_knowledge.reset_for_tests()


class _Client:
    """Stand-in for the shared internal client, backed by a handler."""

    def __init__(self, handler):
        self.requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            request.read()
            self.requests.append(request)
            return handler(request)

        self._client = httpx.AsyncClient(transport=httpx.MockTransport(record))

    async def get(self, url, **kwargs):
        return await self._client.get(url, **kwargs)

    async def post(self, url, **kwargs):
        return await self._client.post(url, **kwargs)


@pytest.fixture
def memory_server(monkeypatch):
    def install(handler):
        client = _Client(handler)
        monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: client)
        return client

    return install


def _manager() -> ToolCallingMixin:
    manager = object.__new__(ToolCallingMixin)
    manager.user_language = "zh"
    manager.memory_server_port = 48912
    manager.tool_registry = ToolRegistry()
    manager.fired: list = []
    manager._fire_task = lambda coro: (manager.fired.append(coro), coro.close())
    return manager


# ── tool registration ───────────────────────────────────────────────


def test_tool_is_registered_only_while_knowledge_is_available():
    manager = _manager()
    manager._register_builtin_tools()
    assert manager.tool_registry.get("recall_memory") is not None
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is None

    public_knowledge.note_availability({"tool_available": True})
    tool = manager.tool_registry.get(public_knowledge.TOOL_NAME)
    assert tool is not None
    assert "本地公共知识包" in tool.description
    assert len(manager.fired) == 1  # pushed to live sessions

    public_knowledge.note_availability({"tool_available": False})
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is None
    assert len(manager.fired) == 2


def test_first_chat_can_request_context_before_the_availability_refresh():
    assert public_knowledge.should_request_turn_context()
    public_knowledge.note_availability({"ready": False, "tool_available": False})
    assert public_knowledge.should_request_turn_context()
    assert not public_knowledge.tool_available()
    public_knowledge.note_availability({"ready": True, "tool_available": False})
    assert not public_knowledge.should_request_turn_context()
    public_knowledge.note_availability({"ready": True, "tool_available": True})
    assert public_knowledge.should_request_turn_context()


@pytest.mark.parametrize("status", [200, 503])
async def test_startup_refresh_keeps_in_flight_first_turn(memory_server, monkeypatch, status):
    import time

    from main_logic import turn_context

    # A cold start can happen long after the machine booted.
    monkeypatch.setattr(public_knowledge, "AVAILABILITY_EXPIRY_SECONDS", -1.0)
    memory_server(lambda request: httpx.Response(
        status, json={"ok": True, "ready": False, "tool_available": False},
    ))

    async def query(_url, payload, *, deadline):
        await public_knowledge._refresh_availability(48912)
        assert not public_knowledge.tool_available()
        return {"ok": True, "tool_available": True,
                "knowledge": {"context": "guide body", "card_ids": ["guide/entry"]}}

    monkeypatch.setattr(turn_context, "_post_json", query)
    assert public_knowledge.should_request_turn_context()
    result = await turn_context._fetch_knowledge(48912, "guide", [], "en", time.monotonic() + 3)
    context = turn_context.build_turn_context({"knowledge": result}, "en")
    assert context and context.resident_ids == ("guide/entry",)
    public_knowledge.note_availability({"ready": True, "tool_available": False})
    assert not context.resident_valid()


def test_unknown_startup_expires_even_with_repeated_unready_replies(monkeypatch):
    from types import SimpleNamespace

    now = 1000.0
    monkeypatch.setattr(public_knowledge, "time", SimpleNamespace(monotonic=lambda: now))
    public_knowledge.reset_for_tests()
    now += 5 * public_knowledge.AVAILABILITY_RETRY_SECONDS
    assert public_knowledge.should_request_turn_context()
    for _ in range(3):
        now += public_knowledge.AVAILABILITY_RETRY_SECONDS
        public_knowledge.note_availability({"ready": False, "tool_available": False})
        assert not public_knowledge.should_request_turn_context()
    public_knowledge.note_availability({"ready": True, "tool_available": True})
    assert public_knowledge.should_request_turn_context()


def test_unchanged_availability_does_not_resync():
    manager = _manager()
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": False})
    public_knowledge.note_availability({"no": "flag"})
    assert manager.fired == []


# ── tool handler ────────────────────────────────────────────────────


async def test_tool_returns_the_fenced_context_on_a_match(memory_server):
    client = memory_server(
        lambda request: httpx.Response(
            200,
            json={"ok": True, "result": "matched", "context": "BLOCK", "hits": [{}], "tool_available": True},
        )
    )
    output = await public_knowledge.query_public_knowledge(
        {"query": "  kotatsu ", "limit": 9, "material_type": "bogus"},
        memory_server_port=48912,
        language="en",
    )
    assert output == "BLOCK"
    sent = json.loads(client.requests[0].content)
    assert sent == {
        "query": "kotatsu",
        "mode": "lookup",
        "material_type": "auto",
        "limit": 3,
        "budget_ms": public_knowledge.QUERY_BUDGET_MS,
        "language": "en",
    }
    assert str(client.requests[0].url).endswith("/internal/knowledge/query")


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(200, json={"ok": True, "result": "timeout", "context": ""}),
        lambda request: httpx.Response(503, json={"ok": False}),
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("down")),
    ],
)
async def test_tool_failures_read_as_no_result(memory_server, handler):
    memory_server(handler)
    output = await public_knowledge.query_public_knowledge(
        {"query": "kotatsu"}, memory_server_port=48912, language="zh"
    )
    assert output == "本地公共知识库里没有找到相关资料。"


async def test_empty_query_never_calls_the_memory_server(memory_server):
    client = memory_server(lambda request: httpx.Response(500))
    output = await public_knowledge.query_public_knowledge({}, memory_server_port=1, language="en")
    assert output.startswith("No relevant material")
    assert client.requests == []


# ── management proxy ────────────────────────────────────────────────


@pytest.fixture
async def proxy():
    app = FastAPI()
    app.include_router(public_knowledge_router.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        yield http


async def test_reads_are_forwarded_and_refresh_the_tool_flag(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True, "items": [], "tool_available": True}))
    response = await proxy.get("/api/public-knowledge/entries", params={"limit": 5, "query": "private legacy query"}, headers={"X-Knowledge-Query": "%E7%8C%AB"})
    assert response.status_code == 200
    forwarded = client.requests[0]
    assert forwarded.url.path == "/internal/knowledge/entries"
    assert "query" not in forwarded.url.params
    assert forwarded.headers["x-knowledge-query"] == "%E7%8C%AB"
    assert public_knowledge.tool_available() is True


async def test_unknown_paths_are_not_forwarded(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={}))
    assert (await proxy.get("/api/public-knowledge/query")).status_code == 404
    assert (await proxy.post("/api/public-knowledge/query", headers=_AUTH, json={})).status_code == 404
    assert (await proxy.get("/api/public-knowledge/../availability")).status_code == 404
    assert client.requests == []


async def test_writes_require_csrf_and_origin(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True}))
    no_token = await proxy.post(
        "/api/public-knowledge/packs/remove", headers={"Origin": "http://testserver"}, json={"pack_id": "a"}
    )
    foreign = await proxy.post(
        "/api/public-knowledge/packs/remove",
        headers={"Origin": "http://evil.example", "X-CSRF-Token": "test-csrf-token"},
        json={"pack_id": "a"},
    )
    assert no_token.status_code == 403
    assert foreign.status_code == 403
    assert client.requests == []


async def test_write_bodies_are_streamed_through_unparsed(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True, "job_id": "j"}))
    files = {"pack": ("pack.json", b'{"schema_version": 1}', "application/json")}
    response = await proxy.post("/api/public-knowledge/packs/import", headers=_AUTH, files=files)
    assert response.json() == {"ok": True, "job_id": "j"}
    forwarded = client.requests[0]
    assert forwarded.url.path == "/internal/knowledge/packs/import"
    assert forwarded.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'{"schema_version": 1}' in forwarded.content


async def test_export_delete_reaches_memory_with_the_existing_write_protection(proxy, memory_server):
    """Export cleanup must traverse the same authenticated proxy as imports."""
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True, "artifact_retained": False}))
    body = {"job_id": "a" * 32}
    refused = await proxy.post("/api/public-knowledge/packs/exports/delete", json=body)
    assert refused.status_code == 403 and not client.requests
    response = await proxy.post("/api/public-knowledge/packs/exports/delete", headers=_AUTH, json=body)
    assert response.json() == {"ok": True, "artifact_retained": False}
    assert client.requests[0].url.path == "/internal/knowledge/packs/exports/delete"
    assert json.loads(client.requests[0].content) == body


async def test_oversized_bodies_are_refused(proxy, memory_server, monkeypatch):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True}))
    monkeypatch.setitem(public_knowledge_router.WRITE_PATHS, "packs/remove", 16)
    declared = await proxy.post("/api/public-knowledge/packs/remove", headers=_AUTH, content=b"x" * 32)
    assert declared.status_code == 413

    async def chunks():
        yield b"x" * 10
        yield b"x" * 10

    streamed = await proxy.post("/api/public-knowledge/packs/remove", headers=_AUTH, content=chunks())
    assert streamed.status_code == 413
    assert client.requests == []


@pytest.mark.parametrize(
    ("error", "status", "reason"),
    [
        (httpx.ConnectError("down"), 503, "knowledge_unavailable"),
        (httpx.ReadTimeout("slow"), 504, "knowledge_timeout"),
    ],
)
async def test_memory_server_failures_map_to_stable_reasons(proxy, memory_server, error, status, reason):
    def fail(request):
        raise error

    memory_server(fail)
    response = await proxy.get("/api/public-knowledge/status")
    assert response.status_code == status
    assert response.json() == {"ok": False, "reason": reason}


async def test_availability_check_retries_until_the_runtime_is_ready(memory_server, monkeypatch):
    import asyncio

    monkeypatch.setattr(public_knowledge, "AVAILABILITY_RETRY_SECONDS", 0.02)
    replies = iter([
        httpx.Response(503, json={"ok": False}),
        httpx.Response(200, json={"ok": True, "ready": False, "tool_available": False}),
        httpx.Response(200, json={"ok": True, "ready": True, "tool_available": True}),
    ])
    client = memory_server(lambda request: next(replies))
    public_knowledge.schedule_availability_refresh(48912, force=True)
    for _ in range(100):
        if public_knowledge.tool_available():
            break
        await asyncio.sleep(0.01)
    assert public_knowledge.tool_available() is True
    assert len(client.requests) == 3


async def test_availability_keeps_refreshing_after_ready(memory_server, monkeypatch):
    """A pack that finishes importing later must still reach running sessions."""
    import asyncio

    monkeypatch.setattr(public_knowledge, "AVAILABILITY_TTL_SECONDS", 0.02)
    replies = iter([
        httpx.Response(200, json={"ok": True, "ready": True, "tool_available": False}),
        httpx.Response(200, json={"ok": True, "ready": True, "tool_available": True}),
    ] + [httpx.Response(200, json={"ok": True, "ready": True, "tool_available": True})] * 50)
    memory_server(lambda request: next(replies))
    public_knowledge.schedule_availability_refresh(48912, force=True)
    for _ in range(100):
        if public_knowledge.tool_available():
            break
        await asyncio.sleep(0.01)
    assert public_knowledge.tool_available() is True


def test_a_plugin_tool_with_the_same_name_is_left_alone():
    from main_logic.tool_calling import ToolDefinition

    manager = _manager()
    plugin_tool = ToolDefinition(
        name=public_knowledge.TOOL_NAME, description="plugin", handler=None,
        metadata={"source": "plugin:other"},
    )
    manager.tool_registry.register(plugin_tool)
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": True})
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is plugin_tool
    public_knowledge.note_availability({"tool_available": False})
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is plugin_tool


def test_the_builtin_returns_when_a_colliding_plugin_tool_is_removed():
    from main_logic.tool_calling import ToolDefinition

    manager = _manager()
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": True})
    plugin_tool = ToolDefinition(
        name=public_knowledge.TOOL_NAME, description="plugin", handler=None,
        metadata={"source": "plugin:other"},
    )
    manager.register_tool(plugin_tool)
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is plugin_tool
    assert manager.unregister_tool(public_knowledge.TOOL_NAME) is True
    restored = manager.tool_registry.get(public_knowledge.TOOL_NAME)
    assert restored is not None and public_knowledge.is_builtin_definition(restored)

    manager.register_tool(plugin_tool)
    assert manager.clear_tools(source="plugin:other") == 1
    restored = manager.tool_registry.get(public_knowledge.TOOL_NAME)
    assert restored is not None and public_knowledge.is_builtin_definition(restored)


def test_evicting_a_dead_plugin_gives_the_name_back_to_the_builtin(monkeypatch):
    from main_logic.tool_calling import ToolDefinition
    from main_routers import tool_router

    manager = _manager()
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": True})
    manager.tool_registry.register(ToolDefinition(
        name=public_knowledge.TOOL_NAME, description="plugin", handler=None,
        metadata={"source": "plugin:dead", "callback_url": "http://127.0.0.1:9/cb"},
    ))
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: {"Alpha": manager})
    tool_router._evict_dead_callback_origin("plugin:dead", "http://127.0.0.1:9")
    restored = manager.tool_registry.get(public_knowledge.TOOL_NAME)
    assert restored is not None and public_knowledge.is_builtin_definition(restored)


async def test_a_fresh_flag_still_gets_a_refresh_timer(monkeypatch):
    import time

    # A management reply noted the flag before any session asked for it.
    monkeypatch.setattr(public_knowledge, "_next_check_at", time.monotonic() + 30)
    assert public_knowledge._refresh_timer is None
    public_knowledge.schedule_availability_refresh(48912)
    assert public_knowledge._refresh_timer is not None
    assert public_knowledge._timer_due > time.monotonic()


def test_clearing_the_builtin_source_removes_the_builtin_for_good():
    manager = _manager()
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": True})
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is not None
    assert manager.clear_tools(source="builtin") >= 1
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is None
    manager._register_builtin_tools()  # put back for the next case
    assert manager.unregister_tool(public_knowledge.TOOL_NAME) is True
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is None


async def test_availability_expires_after_prolonged_refresh_failures(memory_server, monkeypatch):
    import asyncio

    manager = _manager()
    manager._register_builtin_tools()
    public_knowledge.note_availability({"tool_available": True})
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is not None
    monkeypatch.setattr(public_knowledge, "AVAILABILITY_EXPIRY_SECONDS", -1.0)
    monkeypatch.setattr(public_knowledge, "AVAILABILITY_RETRY_SECONDS", 60.0)
    memory_server(lambda request: httpx.Response(503, json={"ok": False}))
    public_knowledge.schedule_availability_refresh(48912, force=True)
    for _ in range(100):
        if not public_knowledge.tool_available():
            break
        await asyncio.sleep(0.01)
    assert public_knowledge.tool_available() is False
    assert manager.tool_registry.get(public_knowledge.TOOL_NAME) is None


async def test_subscription_apply_is_forwarded_like_any_write(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True, "job_id": "j"}))
    files = {"pack": ("pack.neko-knowledge.json", b'{"schema_version": 1}', "application/json")}
    data = {"protocol_version": "1", "subscription": "{}"}
    refused = await proxy.post("/api/public-knowledge/subscriptions/apply", data=data, files=files)
    assert refused.status_code == 403
    response = await proxy.post("/api/public-knowledge/subscriptions/apply", headers=_AUTH, data=data, files=files)
    assert response.json() == {"ok": True, "job_id": "j"}
    assert client.requests[0].url.path == "/internal/knowledge/subscriptions/apply"


async def test_subscription_remove_is_forwarded_like_any_write(proxy, memory_server):
    client = memory_server(lambda request: httpx.Response(200, json={"ok": True, "removed": True}))
    body = {"protocol_version": 1, "pack_id": "market-memes"}
    refused = await proxy.post("/api/public-knowledge/subscriptions/remove", json=body)
    assert refused.status_code == 403
    response = await proxy.post("/api/public-knowledge/subscriptions/remove", headers=_AUTH, json=body)
    assert response.json() == {"ok": True, "removed": True}
    assert client.requests[0].url.path == "/internal/knowledge/subscriptions/remove"
