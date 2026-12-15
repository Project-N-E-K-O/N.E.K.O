from __future__ import annotations

import pytest
from httpx import AsyncClient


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

