"""``/market/knowledge/*``: same-origin bridge from the manager page to Main."""

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugin.server.routes import knowledge_bridge
from plugin.server.routes.market_bridge import get_bridge_token


pytestmark = pytest.mark.plugin_unit


@pytest.fixture
def bridge(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "path": request.url.path})

    clients: list[httpx.AsyncClient] = []

    def shared_client():
        # One client for the whole test, like the shared loopback client.
        if not clients:
            clients.append(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return clients[0]

    monkeypatch.setattr(knowledge_bridge, "_client", shared_client)
    app = FastAPI()
    app.include_router(knowledge_bridge.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        yield client, seen


def test_requires_the_bridge_token(bridge):
    client, seen = bridge
    assert client.get("/market/knowledge/status", params={"token": "wrong"}).status_code == 403
    assert seen == []


def test_only_allowlisted_paths_are_forwarded(bridge):
    client, seen = bridge
    token = get_bridge_token()
    assert client.get("/market/knowledge/query", params={"token": token}).status_code == 404
    assert client.post("/market/knowledge/status", params={"token": token}, json={}).status_code == 404
    assert seen == []


def test_reads_drop_the_token_and_reach_main(bridge):
    client, seen = bridge
    response = client.get("/market/knowledge/entries", params={"token": get_bridge_token(), "query": "private legacy query"}, headers={"X-Knowledge-Query": "%E7%8C%AB"})
    assert response.json() == {"ok": True, "path": "/api/public-knowledge/entries"}
    assert "token" not in seen[0].url.params
    assert "query" not in seen[0].url.params
    assert seen[0].headers["x-knowledge-query"] == "%E7%8C%AB"


@pytest.mark.parametrize("path, body", [
    ("packs/import", b'{"schema_version": 1}'),
    ("packs/exports/delete", b'{"job_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'),
])
def test_writes_carry_main_csrf_and_stream_the_body(bridge, monkeypatch, path, body):
    import config

    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN", "csrf-for-test", raising=False)
    client, seen = bridge
    response = client.post(
        "/market/knowledge/" + path,
        params={"token": get_bridge_token()},
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200
    forwarded = seen[0]
    assert forwarded.url.path == "/api/public-knowledge/" + path
    assert "token" not in forwarded.url.params
    assert forwarded.headers["X-CSRF-Token"] == "csrf-for-test"
    assert forwarded.headers["Origin"].startswith("http://127.0.0.1:")
    assert forwarded.content == body


def test_oversized_bodies_are_refused(bridge, monkeypatch):
    client, seen = bridge
    monkeypatch.setitem(knowledge_bridge.WRITE_PATHS, "packs/remove", 8)
    response = client.post(
        "/market/knowledge/packs/remove", params={"token": get_bridge_token()}, content=b"x" * 64
    )
    assert response.status_code == 413
    assert seen == []


def test_subscription_writes_are_not_reachable_from_the_browser_bridge(bridge):
    """Only the plugin server's own routes install and remove market artifacts, via Main."""
    client, seen = bridge
    response = client.post(
        "/market/knowledge/subscriptions/apply",
        params={"token": get_bridge_token()},
        files={"pack": ("p.json", b"{}", "application/json")},
    )
    assert response.status_code == 404
    response = client.post(
        "/market/knowledge/subscriptions/remove",
        params={"token": get_bridge_token()},
        json={"pack_id": "market-memes"},
    )
    assert response.status_code == 404
    assert seen == []
