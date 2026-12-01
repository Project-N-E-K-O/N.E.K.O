import asyncio
import time
from dataclasses import replace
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
from plugin.server.application.install_source.models import SourceDetailImported, SourceDetailMarket
from plugin.server.messaging.handlers import appearance
from plugin.server.messaging.handlers.registry import build_request_handlers

pytestmark = pytest.mark.unit

_PLUGIN = "neko_theme_studio"
_APPROVAL = "NEKO_THEME_STUDIO_APPROVED_PACKAGE_SHA256"
_MARKET_APPROVAL = "NEKO_THEME_STUDIO_APPROVED_MARKET_ID"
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
    monkeypatch.delenv(_MARKET_APPROVAL, raising=False)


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


@pytest.fixture
def market_install(approved_install, monkeypatch):
    monkeypatch.delenv(_APPROVAL)
    monkeypatch.setenv(_MARKET_APPROVAL, "42")
    approved_install.channel = "market"
    approved_install.source_detail = SourceDetailMarket(
        plugin_market_id="42",
        version="1.0.0",
        package_url="https://example.invalid/theme.neko-plugin",
        package_sha256=_DIGEST,
        payload_hash=None,
        channel="stable",
        published_at="2026-01-01T00:00:00Z",
    )
    return approved_install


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

    monkeypatch.setenv(_MARKET_APPROVAL, "42")
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"

    monkeypatch.setenv(_APPROVAL, _DIGEST)
    assert await publish(_caller(_PLUGIN), request) == {"ok": True}
    monkeypatch.setattr(appearance, "_resolve_registered_plugin_config_path", lambda _: Path("unapproved/plugin.toml"))
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
@pytest.mark.parametrize(("listing_id", "digest"), [("43", _DIGEST), ("42", "")])
async def test_market_approval_requires_the_approved_listing_and_a_package_digest(market_install, listing_id, digest):
    market_install.source_detail = replace(market_install.source_detail, plugin_market_id=listing_id, package_sha256=digest)
    with pytest.raises(RpcRemoteError) as denied:
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.parametrize(("listing_id", "package_pin", "expected"), [
    ("42", "b" * 64, _DIGEST),
    ("43", _DIGEST, _DIGEST),
    ("43", "b" * 64, None),
])
def test_market_install_can_match_either_configured_approval(market_install, monkeypatch, listing_id, package_pin, expected):
    market_install.source_detail = replace(market_install.source_detail, plugin_market_id=listing_id)
    monkeypatch.setenv(_APPROVAL, package_pin)

    assert appearance._approved_digest(_PLUGIN) == expected


@pytest.mark.asyncio
async def test_market_approval_survives_an_upgrade_without_serving_the_old_snapshot(market_install, monkeypatch):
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
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
        assert (await viewer.get(_HOST_ROUTE)).json() == _SNAPSHOT

        market_install.source_detail = replace(market_install.source_detail, version="1.1.0", package_sha256="b" * 64)
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204

        latest = {**_SNAPSHOT, "light": {"accent": "#654321"}}
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": latest})
        assert (await viewer.get(_HOST_ROUTE)).json() == latest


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
@pytest.mark.parametrize("failure", [TimeoutError, httpx.ReadTimeout, httpx.ConnectError, None])
async def test_host_distinguishes_temporary_snapshot_failure_from_revocation(approved_install, monkeypatch, failure):
    def unreachable(_request):
        if failure is not None:
            raise failure("Snapshot host unavailable")
        return httpx.Response(500)

    host = FastAPI()
    host.include_router(appearance_runtime.router)
    transport = httpx.ASGITransport(app=host, client=("127.0.0.1", 40000))
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(unreachable)) as upstream,
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as viewer,
    ):
        monkeypatch.setattr(appearance_runtime, "get_internal_http_client", lambda: upstream)
        response = await viewer.get(_HOST_ROUTE)

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"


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


@pytest.mark.parametrize(("approval", "value"), [(_APPROVAL, _DIGEST), (_MARKET_APPROVAL, "42")])
def test_only_local_pet_and_chat_pages_load_host_renderer(monkeypatch, approval, value):
    root = Path(__file__).resolve().parents[2]
    templates = Jinja2Templates(directory=root)
    monkeypatch.setattr(pages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(pages_router.router)
    asset = "/static/js/host-appearance.js"
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        assert asset not in client.get("/").text
        monkeypatch.setenv(approval, value)
        for endpoint in ("/", "/chat", "/chat_full"):
            response = client.get(endpoint)
            assert response.status_code == 200
            assert asset in response.text
        for name in ("api_key_settings", "memory_browser", "cloudsave_manager", "voice_clone", "voice_identity"):
            assert asset not in (root / "templates" / f"{name}.html").read_text(encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.3", 40000)) as client:
        assert asset not in client.get("/chat").text
