"""Consolidated integration tests for core plugin server HTTP routes."""

import pytest

pytestmark = [pytest.mark.plugin_integration, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Merged from test_health_routes.py
# ---------------------------------------------------------------------------

from httpx2 import AsyncClient


@pytest.mark.plugin_integration
@pytest.mark.asyncio
async def test_health_ok(plugin_async_client: AsyncClient) -> None:
    response = await plugin_async_client.get("/health")
    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert isinstance(payload.get("time"), str)
    assert "market_matches" not in payload


@pytest.mark.plugin_integration
@pytest.mark.asyncio
async def test_market_health_checks_exact_configured_origin(plugin_async_client: AsyncClient, monkeypatch) -> None:
    from plugin.server.routes import health

    origin = "http://127.0.0.1:5186"
    monkeypatch.setattr(health, "MARKET_API_URL", origin + "/")
    for value in (origin, "https://market.project-neko.cn", origin + "0", "", origin + "/other"):
        response = await plugin_async_client.get("/health", params={"market_origin": value})
        assert response.status_code == 200
        assert response.json()["market_matches"] is (value == origin)
        assert origin not in response.text


# ---------------------------------------------------------------------------
# Merged from test_metrics_routes.py
# ---------------------------------------------------------------------------



@pytest.mark.plugin_integration
@pytest.mark.asyncio
async def test_metrics_history_invalid_start_time_returns_400(plugin_async_client: AsyncClient) -> None:
    response = await plugin_async_client.get(
        "/plugin/metrics/demo/history",
        params={"start_time": "not-a-time", "limit": 10},
    )

    assert response.status_code == 400
    payload = response.json()
    assert isinstance(payload.get("detail"), str)


# ---------------------------------------------------------------------------
# Merged from test_runs_upload_route.py
# ---------------------------------------------------------------------------


from plugin.server.routes import runs as runs_route_module


@pytest.mark.plugin_integration
@pytest.mark.asyncio
async def test_runs_create_upload_uses_relative_base_url(plugin_async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def _fake_create_upload_session(*, run_id: str, base_url: str, body: dict[str, object] | None) -> dict[str, object]:
        captured["run_id"] = run_id
        captured["base_url"] = base_url
        captured["body"] = body
        return {
            "upload_id": "u1",
            "blob_id": "b1",
            "upload_url": "/uploads/u1",
            "blob_url": f"/runs/{run_id}/blobs/b1",
        }

    monkeypatch.setattr(runs_route_module.run_service, "create_upload_session", _fake_create_upload_session)

    response = await plugin_async_client.post(
        "/runs/run-123/uploads",
        # Originless loopback calls are the native/internal compatibility path.
        # Use a loopback Host so the mutation guard does not classify this as a
        # remote request while still exercising the relative URL contract.
        headers={"host": "127.0.0.1:48916"},
        json={"filename": "hello.bin", "max_bytes": 1024},
    )
    assert response.status_code == 200
    assert response.json()["upload_url"].startswith("/")
    assert captured["run_id"] == "run-123"
    assert captured["base_url"] == ""
