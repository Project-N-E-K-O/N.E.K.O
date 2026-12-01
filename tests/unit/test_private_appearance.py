import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.templating import Jinja2Templates

from app.main_server import appearance_runtime
from main_routers import pages_router
from plugin.core.rpc import RpcContext, RpcRemoteError
from plugin.server.application.install_source.models import SourceDetailImported
from plugin.server.messaging.handlers import appearance
from plugin.server.messaging.handlers.registry import build_request_handlers

pytestmark = pytest.mark.unit

_PLUGIN = "neko_theme_studio"
_APPROVAL = "NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256"
_DIGEST = "a" * 64
_SNAPSHOT = {"version": 1, "light": {"accent": "#1155aa", "panel_opacity": 0.8}, "dark": {"tint": "#aa663355"}}
_INTERNAL_ROUTE = "/_internal/appearance/snapshot"
_HOST_ROUTE = "/api/appearance/theme.json"


def _caller(plugin_id):
    return RpcContext(plugin_id, "request", time.monotonic() + 10, "trace", 0)


@pytest.fixture(autouse=True)
def _clear_state(monkeypatch):
    monkeypatch.setattr(appearance, "_publication", None)
    monkeypatch.delenv(_APPROVAL, raising=False)


@pytest.fixture
def approved_install(monkeypatch, tmp_path):
    manifest = tmp_path / "theme" / "plugin.toml"
    entry = SimpleNamespace(
        plugin_id=_PLUGIN,
        root_id="user",
        removed=False,
        channel="imported",
        source_detail=SourceDetailImported("theme.neko-plugin", _DIGEST),
    )
    manager = SimpleNamespace(
        is_degraded=False,
        entry_for_directory=lambda path, **_: entry if path == manifest.parent else None,
    )
    monkeypatch.setattr(appearance, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(appearance, "_resolve_registered_plugin_config_path", lambda _: manifest)
    monkeypatch.setenv(_APPROVAL, _DIGEST)
    return entry


@pytest.mark.asyncio
async def test_rpc_uses_transport_identity_and_requires_a_reviewed_install(approved_install, monkeypatch):
    publish = build_request_handlers()["PRIVATE_APPEARANCE_PUBLISH"]
    request = {"from_plugin": _PLUGIN, "snapshot": _SNAPSHOT}
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller("other_plugin"), request)
    assert denied.value.code == "PERMISSION_DENIED"

    monkeypatch.delenv(_APPROVAL)
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"

    monkeypatch.setenv(_APPROVAL, "b" * 64)
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"
    assert appearance._publication is None

    monkeypatch.setenv(_APPROVAL, _DIGEST)
    assert await publish(_caller(_PLUGIN), request) == {"ok": True}
    monkeypatch.setattr(appearance, "_resolve_registered_plugin_config_path", lambda _: Path("unapproved/plugin.toml"))
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
@pytest.mark.parametrize("palette", [
    {"accent": "url(https://example.invalid/resource)"},
    {"style": ".message { display: none; }"},
    {"panel_opacity": 1.1},
    {"blur_px": 25},
    {"background_image_id": "../file.png"},
    {"background_image_id": "f" * 64},
])
async def test_rpc_rejects_untyped_or_unknown_theme_data(approved_install, palette):
    await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    previous = appearance._publication
    snapshot = {"version": 1, "light": palette, "dark": {}}
    with pytest.raises(RpcRemoteError) as rejected:
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": snapshot})
    assert rejected.value.code == "INVALID_ARGUMENT"
    assert appearance._publication is previous


@pytest.mark.asyncio
async def test_host_receives_only_active_private_snapshots(approved_install, monkeypatch):
    plugin_server = FastAPI()
    plugin_server.include_router(appearance.router)
    host = FastAPI()
    host.include_router(appearance_runtime.router)
    loopback = ("127.0.0.1", 40000)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=plugin_server, client=loopback),
                          base_url="http://127.0.0.1") as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=host, client=loopback),
                          base_url="http://127.0.0.1") as viewer,
    ):
        monkeypatch.setattr(appearance_runtime, "get_internal_http_client", lambda: upstream)
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204
        assert _INTERNAL_ROUTE not in plugin_server.openapi()["paths"]
        assert _HOST_ROUTE not in host.openapi()["paths"]
        assert (await viewer.get("/api/appearance/renderer")).status_code == 404
        assert (await viewer.post("/api/appearance/run/loader_report", json={})).status_code == 404
        assert (await upstream.post(_INTERNAL_ROUTE, json={})).status_code == 405

        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
        response = await viewer.get(_HOST_ROUTE)
        assert response.status_code == 200
        assert response.headers["X-Neko-Appearance-Version"] == "1"
        assert response.json() == _SNAPSHOT
        assert (await upstream.get(_INTERNAL_ROUTE, headers={"Sec-Fetch-Site": "same-origin"})).status_code == 404

        approved_install.removed = True
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204
        approved_install.removed = False
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
        now = time.monotonic()
        monkeypatch.setattr(appearance, "time", SimpleNamespace(monotonic=lambda: now + appearance._LEASE_SECONDS))
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204

        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": None})
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("clear", [False, True])
async def test_snapshot_read_observes_publication_changed_during_approval(approved_install, monkeypatch, clear):
    publish = appearance.handle_private_appearance
    await publish(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    latest = {**_SNAPSHOT, "light": {"accent": "#654321"}}

    async def approve_while_updating(check, plugin_id):
        digest = await asyncio.to_thread(check, plugin_id)
        monkeypatch.setattr(appearance, "asyncio", asyncio)
        await publish(_caller(_PLUGIN), {"snapshot": None if clear else latest})
        return digest

    monkeypatch.setattr(appearance, "asyncio", SimpleNamespace(to_thread=approve_while_updating))
    server = FastAPI()
    server.include_router(appearance.router)
    transport = httpx.ASGITransport(app=server, client=("127.0.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get(_INTERNAL_ROUTE)

    assert response.status_code == (204 if clear else 200)
    if not clear:
        assert response.json() == latest


def test_only_local_pet_and_chat_pages_load_host_renderer(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    templates = Jinja2Templates(directory=root)
    monkeypatch.setattr(pages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(pages_router.router)
    asset = "/static/js/host-appearance.js"
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        assert asset not in client.get("/").text
        monkeypatch.setenv(_APPROVAL, _DIGEST)
        for endpoint in ("/", "/chat", "/chat_full"):
            response = client.get(endpoint)
            assert response.status_code == 200
            assert asset in response.text
        for name in ("api_key_settings", "memory_browser", "cloudsave_manager", "voice_clone", "voice_identity"):
            assert asset not in (root / "templates" / f"{name}.html").read_text(encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.3", 40000)) as client:
        assert asset not in client.get("/chat").text
