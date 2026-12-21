"""Verify clickjacking frame headers on chat-toolbar host pages and plugin deep-link normalization."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from tests.static_app_parts import resolve_migrated_part_path
from main_routers import pages_router

ROOT = Path(__file__).resolve().parents[2]


def _make_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a minimal FastAPI client mounting only pages_router with a stub template renderer."""
    stub_templates = MagicMock()

    def _template_response(request, name, context, status_code=200, headers=None, **kwargs):
        return HTMLResponse(f"<!-- {name} -->", status_code=status_code, headers=headers)

    stub_templates.TemplateResponse.side_effect = _template_response
    monkeypatch.setattr(pages_router, "get_templates", lambda: stub_templates)
    monkeypatch.setattr(pages_router, "_vrm_defaults_ctx", lambda: {})
    monkeypatch.setattr(pages_router, "_static_assets_ctx", lambda: {})
    monkeypatch.setattr(pages_router, "_react_chat_assets_ctx", lambda: {})

    app = FastAPI()
    app.include_router(pages_router.router)
    return TestClient(app)


@pytest.mark.parametrize(
    "path",
    ["/", "/chat", "/chat_full", "/web_chat_compact", "/Xiao8"],
)
def test_chat_host_pages_emit_sameorigin_frame_headers(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    """Every page hosting interactive chat-toolbar controls must block cross-origin framing."""
    client = _make_client(monkeypatch)
    resp = client.get(path)
    assert resp.status_code == 200
    assert resp.headers.get("x-frame-options") == "SAMEORIGIN"
    assert resp.headers.get("content-security-policy") == "frame-ancestors 'self'"


def test_app_chat_adapter_preserves_plugin_power_detail_ref() -> None:
    """Hosted chat adapter must allow `{page: 'plugin', plugin}` through normalizePowerDetailRef."""
    src = resolve_migrated_part_path(ROOT / "static" / "app" / "app-chat-adapter.js").read_text(encoding="utf-8")
    assert "raw.page === 'plugin'" in src
    assert "SAFE_POWER_PLUGIN_ID_RE" in src
    assert "if (page === 'plugin' && !out.plugin) return null;" in src
