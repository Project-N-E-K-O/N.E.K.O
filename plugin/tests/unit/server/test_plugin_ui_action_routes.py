from __future__ import annotations

import asyncio
import json
import mimetypes
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from plugin.server.routes import plugin_ui


pytestmark = pytest.mark.unit


def test_plugin_server_stylesheets_override_host_mime(tmp_path, monkeypatch):
    from plugin.server.http_app import build_plugin_server_app
    from plugin.server.routes import frontend

    manager_assets = tmp_path / "manager" / "assets"
    plugin_assets = tmp_path / "plugin"
    manager_assets.mkdir(parents=True)
    plugin_assets.mkdir()
    css = "body { color: red; }"
    (manager_assets / "index-build.css").write_text(css, encoding="utf-8")
    (plugin_assets / "style.css").write_text(css, encoding="utf-8")
    monkeypatch.setattr(frontend, "_FRONTEND_ROOT_DIR", manager_assets.parent)
    monkeypatch.setattr(plugin_ui, "_get_plugin_static_dir", AsyncMock(return_value=plugin_assets))
    monkeypatch.setattr(plugin_ui, "_get_static_ui_config", AsyncMock(return_value=None))
    if not mimetypes.inited:
        mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, ".css", "application/x-css")

    client = TestClient(
        build_plugin_server_app(),
        base_url="http://127.0.0.1:48916",
        client=("127.0.0.1", 50000),
    )
    for url in ("/ui/assets/index-build.css", "/plugin/demo/ui/style.css"):
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/css; charset=utf-8"
        assert response.text == css


@pytest.mark.parametrize("bundled", [False, True])
def test_static_display_sdk_is_served_without_a_running_plugin(bundled, tmp_path, monkeypatch):
    if bundled:
        source = Path(plugin_ui.__file__).resolve().parents[3] / "static" / "plugin-ui-sdk" / "display.js"
        target = tmp_path / "static" / "plugin-ui-sdk" / "display.js"
        target.parent.mkdir(parents=True)
        target.write_bytes(source.read_bytes())
        monkeypatch.setattr(plugin_ui, "__file__", str(tmp_path / "plugin" / "server" / "routes" / "plugin_ui.py"))
    app = FastAPI()
    app.include_router(plugin_ui.router)
    with TestClient(app) as client:
        response = client.get("/plugin-ui-sdk/display.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert "NekoPluginDisplay" in response.text
    assert "display.requestMode" in response.text


@pytest.mark.parametrize("forwarded", [False, True])
def test_native_push_rejects_loopback_proxy_but_preserves_direct_backend_calls(forwarded):
    app = FastAPI()
    # Test the push boundary independently of the mutation router's CSRF gate.
    app.add_api_route("/push", plugin_ui.plugin_ui_push, methods=["POST"])
    queue = asyncio.Queue()
    plugin_ui._sse_clients["proxy-test"] = [queue]
    try:
        with TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"),
                        client=("127.0.0.1", 50000)) as client:
            headers = {"X-Forwarded-For": "127.0.0.1"} if forwarded else {}
            response = client.post("/push?plugin_id=proxy-test", headers=headers, json={"text": "test"})
        assert response.status_code == (403 if forwarded else 200)
        assert queue.qsize() == (0 if forwarded else 1)
    finally:
        plugin_ui._sse_clients.pop("proxy-test", None)


def test_hosted_action_cancels_plugin_call_after_client_disconnect(
    monkeypatch,
) -> None:
    async def run() -> bool:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def call_surface_action(*_args, **_kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        class DisconnectAfterStart:
            async def is_disconnected(self) -> bool:
                await started.wait()
                return True

        monkeypatch.setattr(
            plugin_ui.plugin_ui_query_service,
            "call_surface_action",
            call_surface_action,
        )

        with pytest.raises(HTTPException) as raised:
            await plugin_ui.plugin_hosted_ui_action(
                "demo",
                "slow",
                DisconnectAfterStart(),
                plugin_ui.HostedUiActionRequest(),
            )

        assert raised.value.status_code == 499
        return cancelled.is_set()

    assert asyncio.run(run())


def test_hosted_action_returns_normally_before_client_disconnect(
    monkeypatch,
) -> None:
    async def run():
        never_disconnected = asyncio.Event()

        async def call_surface_action(*_args, **_kwargs):
            return {
                "plugin_id": "demo",
                "action_id": "status",
                "result": {"ok": True},
            }

        class ConnectedRequest:
            async def is_disconnected(self) -> bool:
                await never_disconnected.wait()
                return False

        monkeypatch.setattr(
            plugin_ui.plugin_ui_query_service,
            "call_surface_action",
            call_surface_action,
        )

        return await plugin_ui.plugin_hosted_ui_action(
            "demo",
            "status",
            ConnectedRequest(),
            plugin_ui.HostedUiActionRequest(),
        )

    response = asyncio.run(run())

    assert response.status_code == 200
    assert json.loads(response.body) == {
        "plugin_id": "demo",
        "action_id": "status",
        "result": {"ok": True},
    }


def test_hosted_context_route_reports_sdk_data_dir(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from plugin.core.state import state
    from plugin.core.ui_manifest import normalize_plugin_ui_manifest
    from plugin.sdk.shared.core.base_runtime import resolve_plugin_data_dir

    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "storage"))
    plugin_dir = tmp_path / "demo_plugin"
    plugin_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8")
    plugin_ui_manifest = normalize_plugin_ui_manifest(
        {"plugin": {"ui": {"panel": [{"id": "main", "entry": "ui/panel.tsx"}]}}},
        plugin_id="demo",
    )
    with state.acquire_plugins_write_lock():
        previous = state.plugins.get("demo")
        state.plugins["demo"] = {
            "id": "demo",
            "config_path": str(config_path),
            "plugin_ui": plugin_ui_manifest,
            "entries": [],
        }
    try:
        app = FastAPI()
        app.include_router(plugin_ui.router)
        with TestClient(app) as client:
            response = client.get("/plugin/demo/hosted-ui/context?kind=panel&id=main")
    finally:
        with state.acquire_plugins_write_lock():
            if previous is None:
                state.plugins.pop("demo", None)
            else:
                state.plugins["demo"] = previous

    assert response.status_code == 200
    paths = response.json()["paths"]
    # Same helper the plugin's own data_path() uses.
    assert paths["data_dir"] == str(resolve_plugin_data_dir(SimpleNamespace(plugin_id="demo")))
    assert paths["plugin_dir"] == str(plugin_dir.resolve())


def test_hosted_ui_context_sanitizes_non_finite_floats_instead_of_500(monkeypatch) -> None:
    async def _fake_context(*_args, **_kwargs):
        return {
            "plugin_id": "demo",
            "kind": "panel",
            "surface_id": "main",
            "state": {"bad_nan": float("nan"), "bad_inf": float("inf"), "ok": 42.0},
            "config": {"value": {"threshold": float("-inf")}},
            "actions": [],
            "warnings": [],
        }

    monkeypatch.setattr(
        plugin_ui.plugin_ui_query_service,
        "get_surface_context",
        _fake_context,
    )
    app = FastAPI()
    app.include_router(plugin_ui.router)
    with TestClient(app) as client:
        response = client.get("/plugin/demo/hosted-ui/context")

    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] == {"bad_nan": None, "bad_inf": None, "ok": 42.0}
    assert payload["config"] == {"value": {"threshold": None}}
    assert any(w.get("code") == "ui_context_failed" for w in payload["warnings"])
