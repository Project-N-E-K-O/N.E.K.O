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

"""Unit tests for binary artifact streaming and MIME safety in ``console_proxy``."""

from __future__ import annotations

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from plugin.server.routes import console_proxy


def _build_proxy_app() -> FastAPI:
    app = FastAPI()
    app.include_router(console_proxy.router)
    app.dependency_overrides[console_proxy.require_plugin_token_bootstrap_access] = lambda: None
    return app


@pytest.mark.asyncio
async def test_console_proxy_streams_raster_artifact_with_nosniff(monkeypatch: pytest.MonkeyPatch) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png"
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            content=png_bytes,
            headers={
                "Content-Type": "image/png",
                "Content-Disposition": 'inline; filename="shot.png"',
            },
        )

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-deadbeef/content")
        assert res.status_code == 200
        assert res.content == png_bytes
        assert res.headers["content-type"].startswith("image/png")
        assert res.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in res.headers.get("content-security-policy", "")
        assert len(captured) == 1
        assert captured[0].headers[console_proxy.TOKEN_HEADER] == "csrf-ok"
    finally:
        await upstream.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_mime", ["image/svg+xml", "text/html; charset=utf-8", "application/javascript"])
async def test_console_proxy_blocks_scriptable_mime_types(monkeypatch: pytest.MonkeyPatch, bad_mime: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<svg onload=alert(1)></svg>", headers={"Content-Type": bad_mime})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-svg/content")
        assert res.status_code == 502
        assert res.json()["detail"]["code"] == "unsupported_media_type"
    finally:
        await upstream.aclose()


@pytest.mark.asyncio
async def test_console_proxy_forwards_404_json_for_missing_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": {"code": "no_artifact"}})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-missing/content")
        assert res.status_code == 404
        assert res.json()["detail"]["code"] == "no_artifact"
    finally:
        await upstream.aclose()
