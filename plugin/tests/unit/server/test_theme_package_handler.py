from __future__ import annotations

import base64
import hashlib
import types

import pytest

from plugin.server.messaging.handlers import theme_package


class _Response:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _Client:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def post(self, url, **kwargs):
        self.request = {"url": url, **kwargs}
        return self.response


@pytest.mark.asyncio
async def test_theme_package_handler_installs_authorized_package(monkeypatch) -> None:
    payload = b"native-theme-zip"
    digest = hashlib.sha256(payload).hexdigest()
    client = _Client(_Response(200, {"ok": True, "active": {"id": "theme"}}))

    async def _allow(_request):
        return "neko_theme_studio"

    async def _httpx():
        return types.SimpleNamespace(AsyncClient=lambda **_kwargs: client)

    monkeypatch.setattr(theme_package, "_require_theme_permission", _allow)
    monkeypatch.setattr(theme_package, "ensure_httpx", _httpx)
    monkeypatch.setattr(theme_package.tool_registration_credential, "headers", lambda: {"X-Test": "1"})

    result = await theme_package.handle_theme_package_install_and_activate(
        None,
        {
            "from_plugin": "neko_theme_studio",
            "package_base64": base64.b64encode(payload).decode("ascii"),
            "sha256": digest,
            "effects_enabled": True,
        },
    )

    assert result == {"ok": True, "active": {"id": "theme"}}
    assert client.request["content"] == payload
    assert client.request["params"] == {"sha256": digest, "effects_enabled": "true"}
    assert client.request["headers"]["X-Test"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", (ValueError("bad json"), ["not", "a", "dict"]))
async def test_theme_package_handler_rejects_invalid_success_response(monkeypatch, payload) -> None:
    client = _Client(_Response(200, payload))

    async def _allow(_request):
        return "neko_theme_studio"

    async def _httpx():
        return types.SimpleNamespace(AsyncClient=lambda **_kwargs: client)

    monkeypatch.setattr(theme_package, "_require_theme_permission", _allow)
    monkeypatch.setattr(theme_package, "ensure_httpx", _httpx)
    monkeypatch.setattr(theme_package.tool_registration_credential, "headers", lambda: {})

    result = await theme_package.handle_theme_package_install_and_activate(
        None,
        {"package_base64": base64.b64encode(b"zip").decode("ascii")},
    )

    assert result == {"ok": False, "error": "invalid_response"}
