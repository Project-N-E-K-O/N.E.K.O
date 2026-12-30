"""The optional theater is available only in the app and its compact desktop chat."""

import asyncio
from pathlib import Path

import pytest
from starlette.requests import Request
from starlette.templating import Jinja2Templates

from main_routers import pages_router


@pytest.mark.parametrize("bundled", [False, True])
def test_optional_encounter_templates(monkeypatch, tmp_path, bundled):
    root = Path(__file__).resolve().parents[2]
    templates = Jinja2Templates(directory=str(root))
    monkeypatch.setattr(pages_router, "get_templates", lambda: templates)
    monkeypatch.setattr(pages_router, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(pages_router, "_static_assets_ctx", lambda: {"static_asset_version": "sample"})
    monkeypatch.setattr(pages_router, "_react_chat_assets_ctx", lambda: {"react_chat_asset_version": "sample"})
    if bundled:
        stage = tmp_path / "static/tutorial/encounter/stage.html"
        stage.parent.mkdir(parents=True)
        stage.write_text("<!doctype html>", encoding="utf-8")

    for route, handler in (
        ("/", pages_router.get_default_index),
        ("/chat", pages_router.get_chat_page),
        ("/chat_full", pages_router.get_chat_full_page),
    ):
        request = Request({"type": "http", "method": "GET", "path": route, "headers": []})
        response = asyncio.run(handler(request))
        html = response.body.decode()
        enabled = bundled and route != "/chat_full"
        assert html.count("/static/tutorial/encounter-host.js?v=sample") == int(enabled)
        assert html.count("/static/tutorial/encounter-host.css?v=sample") == int(enabled and route == "/")
        assert "/static/tutorial/encounter/stage.html" not in html
        assert "/api/icebreaker/tutorial-theater/" not in html
        assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
