"""Verify all migrated Market bridge endpoints accept Authorization: Bearer without ?token=."""
from __future__ import annotations

from fastapi import FastAPI
import httpx2 as httpx
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("GET", "/market/download-preferences", None),
        (
            "PUT",
            "/market/download-preferences",
            {"mode": "direct", "specified_source_id": "gh-proxy-com", "initialize_only": True},
        ),
        ("POST", "/market/download-history/reset", None),
        (
            "POST",
            "/market/override-confirmation",
            {"plugin_id": "missing_plugin", "package_url": "https://example.test/p.zip", "package_sha256": "a" * 64, "version": "1.0.0", "mode": "override_builtin"},
        ),
        (
            "POST",
            "/market/takeover-confirmation",
            {"plugin_id": "missing_plugin", "package_url": "https://example.test/p.zip", "package_sha256": "a" * 64, "version": "1.0.0", "mode": "upgrade"},
        ),
        (
            "POST",
            "/market/install",
            {"plugin_id": "missing_plugin", "package_url": "https://example.test/p.zip", "package_sha256": "a" * 64, "version": "1.0.0", "mode": "install"},
        ),
        ("GET", "/market/tasks/nonexistent-task", None),
        ("POST", "/market/tasks/nonexistent-task/cancel", None),
        ("GET", "/market/installed", None),
    ],
)
async def test_market_bridge_endpoints_accept_authorization_bearer_header(
    monkeypatch, tmp_path, method: str, path: str, json_body: dict | None,
) -> None:
    from plugin.server.routes import market_bridge

    monkeypatch.setattr(
        market_bridge,
        "load_preferences",
        lambda: (market_bridge.DownloadPreferences(mode="direct", specified_source_id="gh-proxy-com"), False),
    )
    monkeypatch.setattr(market_bridge, "save_preferences", lambda _prefs: None)

    async def _noop_reset():
        return None

    monkeypatch.setattr(market_bridge, "reset_transfer_history", _noop_reset)
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: None)

    app = FastAPI()
    app.include_router(market_bridge.router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        ok_resp = await client.request(
            method,
            path,
            json=json_body,
            headers={"Authorization": f"Bearer {market_bridge._BRIDGE_TOKEN}"},
        )
        # Authentication passed (must not fail FastAPI query validation 422 or token check 403).
        assert ok_resp.status_code not in (403, 422)

        bad_resp = await client.request(
            method,
            path,
            json=json_body,
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert bad_resp.status_code == 403
