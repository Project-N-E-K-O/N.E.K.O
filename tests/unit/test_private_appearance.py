import asyncio
import json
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
from plugin.server.application.plugins import permission_service
from plugin.server.infrastructure.plugin_permissions import PluginPermissionStore
from plugin.server.messaging.handlers import appearance
from plugin.server.messaging.handlers.registry import build_request_handlers

pytestmark = pytest.mark.unit

_PLUGIN = "theme_provider"
_OTHER_PLUGIN = "other_provider"
_PERMISSION = "plugin_sdk.appearance:publish"
_DIGEST = "a" * 64
_SNAPSHOT = {"version": 1, "light": {"accent": "#1155aa", "panel_opacity": 0.8}, "dark": {"tint": "#aa663355"}}
_INTERNAL_ROUTE = "/_internal/appearance/snapshot"
_HOST_ROUTE = "/api/appearance/theme.json"


def _caller(plugin_id):
    return RpcContext(plugin_id, "request", time.monotonic() + 10, "trace", 0)


@pytest.fixture(autouse=True)
def _clear_state(monkeypatch):
    monkeypatch.setattr(appearance, "_publication", None)


@pytest.fixture
def permission_store(monkeypatch, tmp_path):
    manager = SimpleNamespace(
        get_runtime_config_path=lambda name: tmp_path / name,
        save_json_config=lambda name, value: (tmp_path / name).write_text(json.dumps(value), encoding="utf-8"),
    )
    store = PluginPermissionStore(manager)
    monkeypatch.setattr(permission_service, "permission_store", store)
    return store


def _grant(store, entry, *, state="granted", condition="anytime"):
    store.decide(entry.plugin_id, _PERMISSION, state, condition=condition,
                 source=permission_service.install_permission_source(entry))


@pytest.fixture
def approved_install(monkeypatch, tmp_path, permission_store):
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
    _grant(permission_store, entry)
    return entry


@pytest.fixture
def market_install(approved_install, permission_store):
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
    _grant(permission_store, approved_install)
    return approved_install


@pytest.mark.asyncio
async def test_rpc_requires_a_source_bound_anytime_grant_for_the_transport_identity(
    approved_install, permission_store, monkeypatch,
):
    publish = build_request_handlers()["PRIVATE_APPEARANCE_PUBLISH"]
    request = {"from_plugin": _PLUGIN, "snapshot": _SNAPSHOT}
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_OTHER_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"

    for state, condition in (("denied", "anytime"), ("granted", "in_use")):
        _grant(permission_store, approved_install, state=state, condition=condition)
        with pytest.raises(RpcRemoteError) as denied:
            await publish(_caller(_PLUGIN), request)
        assert denied.value.code == "PERMISSION_DENIED"
    assert appearance._publication is None

    permission_store.decide(_OTHER_PLUGIN, _PERMISSION, "granted", condition="anytime")
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_OTHER_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"

    _grant(permission_store, approved_install)
    assert await publish(_caller(_PLUGIN), request) == {"ok": True}
    monkeypatch.setattr(appearance, "_resolve_registered_plugin_config_path", lambda _: Path("unapproved/plugin.toml"))
    with pytest.raises(RpcRemoteError) as denied:
        await publish(_caller(_PLUGIN), request)
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
@pytest.mark.parametrize(("listing_id", "digest"), [("43", _DIGEST), ("42", "")])
async def test_market_grant_requires_the_same_listing_and_a_package_digest(market_install, listing_id, digest):
    market_install.source_detail = replace(market_install.source_detail, plugin_market_id=listing_id, package_sha256=digest)
    with pytest.raises(RpcRemoteError) as denied:
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_imported_grant_cannot_be_reused_by_a_replacement_package(approved_install):
    approved_install.source_detail = replace(approved_install.source_detail, package_sha256="b" * 64)
    with pytest.raises(RpcRemoteError) as denied:
        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    assert denied.value.code == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_snapshot_read_retries_if_another_authorized_plugin_publishes(
    approved_install, permission_store, monkeypatch,
):
    other = SimpleNamespace(**{**vars(approved_install), "plugin_id": _OTHER_PLUGIN})
    entries = {_PLUGIN: approved_install, _OTHER_PLUGIN: other}
    _grant(permission_store, other)
    manager = SimpleNamespace(
        is_degraded=False,
        entry_for_directory=lambda path, **_: entries[path.name],
    )
    monkeypatch.setattr(appearance, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        appearance, "_resolve_registered_plugin_config_path", lambda plugin_id: Path(plugin_id) / "plugin.toml",
    )
    publish = appearance.handle_private_appearance
    await publish(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
    latest = {**_SNAPSHOT, "light": {"accent": "#654321"}}

    async def switch_provider(check, plugin_id):
        digest = await asyncio.to_thread(check, plugin_id)
        monkeypatch.setattr(appearance, "asyncio", asyncio)
        await publish(_caller(_OTHER_PLUGIN), {"snapshot": latest})
        await publish(_caller(_PLUGIN), {"snapshot": None})
        return digest

    monkeypatch.setattr(appearance, "asyncio", SimpleNamespace(to_thread=switch_provider))
    server = FastAPI()
    server.include_router(appearance.router)
    transport = httpx.ASGITransport(app=server, client=("127.0.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        assert (await client.get(_INTERNAL_ROUTE)).status_code == 503
        assert (await client.get(_INTERNAL_ROUTE)).json() == latest
        _grant(permission_store, other, state="denied")
        assert (await client.get(_INTERNAL_ROUTE)).status_code == 204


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
async def test_host_receives_only_active_private_snapshots(approved_install, permission_store, monkeypatch):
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

        _grant(permission_store, approved_install, state="denied")
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204
        _grant(permission_store, approved_install)
        assert (await viewer.get(_HOST_ROUTE)).status_code == 204

        await appearance.handle_private_appearance(_caller(_PLUGIN), {"snapshot": _SNAPSHOT})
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


def test_only_local_pet_and_chat_pages_load_host_renderer(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    templates = Jinja2Templates(directory=root)
    monkeypatch.setattr(pages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(pages_router.router)
    asset = "/static/js/host-appearance.js"
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        for endpoint in ("/", "/chat", "/chat_full"):
            response = client.get(endpoint)
            assert response.status_code == 200
            assert asset in response.text
        for name in ("api_key_settings", "memory_browser", "cloudsave_manager", "voice_clone", "voice_identity"):
            assert asset not in (root / "templates" / f"{name}.html").read_text(encoding="utf-8")

    with TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.3", 40000)) as client:
        assert asset not in client.get("/chat").text
